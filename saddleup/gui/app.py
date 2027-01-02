"""Saddle Up: the main window and dialogs (PySide6 / Qt Widgets)."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import socket
import sys
import time
import traceback
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
    QProgressDialog, QPushButton, QStackedWidget, QSpinBox, QSplitter, QTableWidget,
    QTableWidgetItem, QTextBrowser, QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from .. import backup as bk
from .. import vault
from .. import common as c
from .. import filesearch
from ..common import Connection, Mount
from .backend import Backend, BackendError, Cancelled, FakeBackend
from .desktop import is_dark, is_gnome, use_desktop_style
from .icons import theme_icon

APP_NAME = "Saddle Up!"
APP_SUBTITLE = "network drive mount manager"
STATUS_COLOURS = {"mounted": "#2e7d32", "ready": "#1565c0", "connecting": "#ef6c00",
                  "off": "#757575", "failed": "#c62828", "not-applied": "#6a1b9a"}
# The same colours, light enough to read on a dark background
STATUS_COLOURS_DARK = {"mounted": "#81c784", "ready": "#64b5f6", "connecting": "#ffb74d",
                       "off": "#b0b0b0", "failed": "#ef9a9a", "not-applied": "#ce93d8"}


def status_colour(state: str) -> str:
    dark = is_dark(QApplication.palette())
    return (STATUS_COLOURS_DARK if dark else STATUS_COLOURS).get(
        state, "#b0b0b0" if dark else "#757575")


# ---------------------------------------------------------------- background work

class _Signals(QObject):
    done = Signal(object)
    failed = Signal(object)


class _Job(QRunnable):
    def __init__(self, fn: Callable, signals: _Signals):
        super().__init__()
        self.fn, self.signals = fn, signals

    def run(self):
        try:
            result = self.fn()
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.signals.failed.emit(e)
        else:
            self.signals.done.emit(result)


class Async:
    """Run blocking backend calls off the GUI thread; callbacks run on the GUI thread."""

    def __init__(self, parent: QWidget):
        self.parent = parent
        self.pool = QThreadPool.globalInstance()
        self._keep: set[_Signals] = set()

    def run(self, fn: Callable, on_done: Callable | None = None,
            on_error: Callable | None = None, busy: str | None = None):
        signals = _Signals()
        self._keep.add(signals)
        win = self.parent.window()
        if busy and isinstance(win, QMainWindow):
            win.statusBar().showMessage(busy)
            QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)

        def finish():
            self._keep.discard(signals)
            if busy and isinstance(win, QMainWindow):
                win.statusBar().clearMessage()
                QApplication.restoreOverrideCursor()

        def ok(result):
            finish()
            if on_done:
                on_done(result)

        def bad(err):
            finish()
            if on_error:
                on_error(err)
            elif not isinstance(err, Cancelled):
                show_error(self.parent, err)

        signals.done.connect(ok)
        signals.failed.connect(bad)
        self.pool.start(_Job(fn, signals))


def human_size(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} PB"


def show_error(parent: QWidget, err: Exception | str, title: str = "Something went wrong"):
    text = str(err)
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=parent)
    if isinstance(err, Exception) and not isinstance(err, (BackendError, c.ValidationError)):
        box.setDetailedText("".join(traceback.format_exception(err)))
    box.exec()


# ---------------------------------------------------------------- dialogs

def guide_text() -> str:
    """docs/google-client-id.md from the app folder (installed or the project)."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        with open(os.path.join(root, "docs", "google-client-id.md"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ("Create a Desktop app OAuth client in Google Cloud Console "
                "(console.cloud.google.com) with the Google Drive API enabled, then paste "
                "its client ID and secret here. See https://rclone.org/drive/ "
                "(Making your own client_id).")


def show_help(parent: QWidget, title: str, rows: list[tuple[str, str]], intro: str = ""):
    """A window explaining each setting: (setting, explanation) rows."""
    from html import escape
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    view = QTextBrowser()
    view.setOpenExternalLinks(True)
    body = (f"<p>{escape(intro)}</p>" if intro else "") + "<table cellspacing='0' " \
        "cellpadding='6'>" + "".join(
            f"<tr><td valign='top' style='white-space:nowrap'><b>{escape(k)}</b></td>"
            f"<td valign='top'>{escape(v)}</td></tr>" for k, v in rows) + "</table>"
    view.setHtml(body)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dlg.reject)
    layout = QVBoxLayout(dlg)
    layout.addWidget(view)
    layout.addWidget(buttons)
    dlg.resize(680, min(560, 130 + 58 * len(rows) + (40 if intro else 0)))
    parent._help_window = dlg                    # for the smoke test
    dlg.show()
    return dlg


def help_buttons(buttons: QDialogButtonBox, slot) -> None:
    """Add a "What do these mean?" button to a dialog's button row."""
    b = buttons.addButton(QDialogButtonBox.StandardButton.Help)
    b.setText("What do these mean?")
    buttons.helpRequested.connect(slot)


class NfsOptionsDialog(QDialog):
    """NFS options as checkboxes, each with its own value box where it takes one."""

    def __init__(self, parent: QWidget, text: str):
        super().__init__(parent)
        self.setWindowTitle("NFS options")
        known, extra = c.parse_nfs_options(text)
        self.rows: dict[str, tuple[QCheckBox, QWidget | None]] = {}
        self.extra = QLineEdit(",".join(extra))
        self.preview = QLabel()
        grid = QFormLayout()
        for o in c.nfs_option_specs():
            box = QCheckBox(o.label)
            box.setToolTip(o.help)
            value: QWidget | None = None
            if o.kind == "number":
                value = QSpinBox()
                value.setRange(o.low, o.high)
                value.setValue(int(known.get(o.key) or o.default))
                if o.unit:
                    value.setSuffix(f"  {o.unit}")
            elif o.kind in ("choice", "either"):
                value = QComboBox()
                value.addItems(list(o.choices))
                current = known.get(o.key) or o.default
                if value.findText(current) < 0:
                    value.addItem(current)
                value.setCurrentText(current)
            info = QToolButton()
            info.setText("?")
            info.setAutoRaise(True)
            info.setToolTip(o.help)
            info.clicked.connect(lambda _=False, o=o: QMessageBox.information(
                self, o.label, o.help))
            row = QHBoxLayout()
            if value is not None:
                value.setToolTip(o.help)
                value.setMinimumWidth(150)
                row.addWidget(value)
                box.toggled.connect(value.setEnabled)
                value.setEnabled(False)
                for sig in ("valueChanged", "currentTextChanged"):
                    if hasattr(value, sig):
                        getattr(value, sig).connect(self._update)
            row.addStretch()
            row.addWidget(info)
            box.toggled.connect(self._update)
            box.setChecked(o.key in known)
            label = o.key if o.kind != "either" else "hard / soft"
            box.setText(f"{o.label}  ({label})")
            grid.addRow(box, row)
            self.rows[o.key] = (box, value)
        self.extra.setPlaceholderText("anything else, comma-separated")
        self.extra.textChanged.connect(self._update)
        grid.addRow("Other options:", self.extra)
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        presets = QHBoxLayout()
        for label, opts in (("Fast, always-on server (default)", c.NFS_DEFAULT_OPTS),
                            ("Tolerant (soft, gives up)", c.NFS_TOLERANT_OPTS)):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, opts=opts: self.set_text(opts))
            presets.addWidget(b)
        presets.addStretch()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        help_buttons(buttons, lambda: show_help(
            self, "NFS options", [(f"{o.label} ({o.key if o.kind != 'either' else 'hard / soft'})",
                                   o.help) for o in c.nfs_option_specs()],
            "Ticked options are used; the ones Saddle Up manages itself (_netdev, ro, the "
            "x-systemd ones) are left out. Hover over any option for the same help."
            + (" They're saved in Linux's words, so exports and backups work on both, and "
               "turned into FreeBSD's when mounting; Linux-only ones are skipped."
               if c.system() == "freebsd" else "")))
        layout = QVBoxLayout(self)
        layout.addLayout(presets)
        layout.addLayout(grid)
        layout.addWidget(QLabel("<b>Options used:</b>"))
        layout.addWidget(self.preview)
        layout.addWidget(buttons)
        self.result_text = text
        self._update()

    def set_text(self, text: str):
        known, extra = c.parse_nfs_options(text)
        for key, (box, value) in self.rows.items():
            box.setChecked(key in known)
            if key in known and isinstance(value, QSpinBox):
                value.setValue(int(known[key]))
            elif key in known and isinstance(value, QComboBox):
                value.setCurrentText(str(known[key]))
        self.extra.setText(",".join(extra))

    def text(self) -> str:
        known = {}
        for key, (box, value) in self.rows.items():
            if not box.isChecked():
                continue
            if value is None:
                known[key] = True
            elif isinstance(value, QSpinBox):
                known[key] = str(value.value())
            else:
                known[key] = value.currentText()
        return c.build_nfs_options(known, [o for o in self.extra.text().split(",") if o.strip()])

    def _update(self, *_):
        try:
            self.preview.setText(f"<tt>{self.text() or '(the defaults)'}</tt>")
        except c.ValidationError as e:
            self.preview.setText(f"<span style='color:{status_colour("failed")}'>{e}</span>")

    def _accept(self):
        try:
            self.result_text = self.text()
        except c.ValidationError as e:
            show_error(self, e, "NFS options")
            return
        self.accept()


KIND_ICONS = {"sftp": "network-server", "drive": "folder-gdrive", "smb": "network-workgroup",
              "webdav": "folder-cloud", "onedrive": "folder-cloud", "dropbox": "folder-dropbox",
              "s3": "folder-cloud", "b2": "folder-cloud", "nfs": "folder-network"}
REVOKE_PAGES = {"drive": "https://myaccount.google.com/connections",
                "onedrive": "https://account.live.com/consent/Manage",
                "dropbox": "https://www.dropbox.com/account/connected_apps"}


def ensure_folder(parent: QWidget, backend: Backend | None, jobs: "Async", path: str,
                  on_ready: Callable[[], None], on_fail: Callable[[], None] | None = None):
    """Call on_ready once path is a folder. A missing one is created through the helper
    (password prompt) only if the user agrees; otherwise on_fail."""
    if os.path.lexists(path) and not os.path.isdir(path):
        show_error(parent, f"{path} exists but isn't a folder.", "Check the folder")
        if on_fail:
            on_fail()
        return
    if os.path.isdir(path) or backend is None:
        on_ready()
        return
    answer = QMessageBox.question(
        parent, "Create the folder?",
        f"{path} doesn't exist yet.\n\nCreate it now? Saddle Up asks for your password "
        "to make it.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes)
    if answer != QMessageBox.StandardButton.Yes:
        if on_fail:
            on_fail()
        return

    def failed(err):
        if not isinstance(err, Cancelled):
            show_error(parent, err, "Couldn't create the folder")
        if on_fail:
            on_fail()

    jobs.run(lambda: backend.make_dir(path), lambda _r: on_ready(), failed)


def ask_with_checks(parent: QWidget, title: str, text: str,
                    checks: list[tuple[str, bool]], note: str = "",
                    yes: str = "Yes") -> list[bool] | None:
    """A yes/no question with checkboxes under it (and a grey note). Returns each box's
    state, or None for No."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    label = QLabel(text)
    label.setWordWrap(True)
    boxes = []
    layout = QVBoxLayout(dlg)
    layout.addWidget(label)
    for text_, checked in checks:
        box = QCheckBox(text_)
        box.setChecked(checked)
        boxes.append(box)
        layout.addWidget(box)
    if note:
        n = QLabel(note)
        n.setWordWrap(True)
        n.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(n)
    buttons = QDialogButtonBox()
    ok = buttons.addButton(yes, QDialogButtonBox.ButtonRole.AcceptRole)
    buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
    ok.setDefault(True)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)
    dlg.resize(max(480, dlg.sizeHint().width()), dlg.sizeHint().height())
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return [b.isChecked() for b in boxes]


def folders_check(removable: list[str], kept: list[tuple[str, str]]
                  ) -> tuple[list[tuple[str, bool]], str]:
    """The "also delete the empty folders" checkbox (unticked) and the note on kept ones."""
    checks = []
    if removable:
        checks.append(("Also delete these empty folders above the mount folders: "
                       + ", ".join(removable), False))
    note = "\n".join(f"{d} is kept: {why}." for d, why in kept)
    return checks, note


def left_dirs_text(result: dict) -> str:
    left = result.get("left_dirs") or []
    if not left:
        return ""
    return ("These folders couldn't be removed:\n    "
            + "\n    ".join(f"{x['dir']} ({x['why']})" for x in left)
            + "\n\nClose anything open in them, then delete them with: sudo rmdir FOLDER")


def kind_icon(kind: str) -> QIcon:
    return theme_icon(KIND_ICONS.get(kind, "folder-cloud"), "folder-cloud")


class ConnectionDialog(QDialog):
    """A new or existing connection: SSH (address, port, user), Google Drive (client ID
    and secret, sign-in, and which part of Drive), or another storage type (a form made
    from its fields, plus a browser sign-in for OneDrive and Dropbox).

    prefill: a connection from an export file, to set up here (new, so editable)."""

    def __init__(self, parent: QWidget, existing: Connection | None, local_user: str,
                 taken_names: set[str], backend: Backend | None = None,
                 prefill: Connection | None = None):
        super().__init__(parent)
        self.taken = taken_names
        self.existing = existing
        self.backend = backend
        self.jobs = Async(self)
        self.token: str | None = None              # a new sign-in, if any
        self.oauth_extra: dict = {}                # OneDrive's drive, found after sign-in
        self.setWindowTitle("Edit connection" if existing else
                            f"Set up '{prefill.name}'" if prefill else "New connection")
        source = existing or prefill

        top = QFormLayout()
        self.kind = QComboBox()
        self.kind.addItem("SSH: another computer", "sftp")
        self.kind.addItem("Google Drive", "drive")
        for key, st in c.STORAGE_TYPES.items():
            self.kind.addItem(kind_icon(key), st.label, key)
        if source:
            self.kind.setCurrentIndex(max(0, self.kind.findData(source.kind)))
            self.kind.setEnabled(False)
        self.name = QLineEdit(source.name if source else "")
        self.name.setPlaceholderText("e.g. nas, laptop or cloud")
        if existing is not None:
            self.name.setToolTip("Renaming moves its settings files and rewrites its mounts "
                                 "(same folders); the remote side needs no change.")
        top.addRow("Type:", self.kind)
        top.addRow("Connection name:", self.name)
        # Its own folder for new mounts (this computer only); empty = Preferences' folder
        default_base = backend.mount_base() if backend else c.LOCAL_BASE
        own = backend.connection_base_override(existing.name) if backend and existing else None
        self.mount_base = QLineEdit(own or "")
        self.mount_base.setPlaceholderText(f"{default_base} (the default from Preferences)")
        self.mount_base.setClearButtonEnabled(True)
        self.mount_base.setToolTip("Where Add mount… suggests this connection's new mounts. "
                                   "Leave it empty to use the default folder from More → "
                                   "Preferences. Mounts it already has don't move.")
        browse_base = QPushButton(theme_icon("folder"), "Browse…")
        browse_base.clicked.connect(self._browse_base)
        base_row = QHBoxLayout()
        base_row.addWidget(self.mount_base, 1)
        base_row.addWidget(browse_base)
        top.addRow("Mount folder:", base_row)
        # KDE's file search: this user's own setting, for every mount of the connection
        self.search_out = QCheckBox("Keep all its mounts out of KDE's file search")
        self.search_out.setToolTip("Mounts added later are kept out too. Half ticked: only "
                                   "some are kept out now, and saving leaves that as it is.")
        self.has_search = bool(backend and backend.search_available())
        if self.has_search:
            if existing:
                state = backend.search_state()
                outs = {filesearch.is_out(state, existing.name, m.dir)
                        for m in existing.mounts} or {existing.name in state["connections"]}
                if len(outs) == 2:
                    self.search_out.setTristate(True)
                    self.search_out.setCheckState(Qt.CheckState.PartiallyChecked)
                else:
                    self.search_out.setChecked(outs == {True})
            top.addRow("", self.search_out)
        self._search_was = self.search_out.checkState()

        # SSH page
        ssh = source if source and source.is_ssh else None
        ssh_page = QWidget()
        form = QFormLayout(ssh_page)
        form.setContentsMargins(0, 0, 0, 0)
        self.host = QLineEdit(ssh.host if ssh else "")
        self.host.setPlaceholderText("IP address or hostname, e.g. 192.168.1.20 or nas.local")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(ssh.port if ssh else 22)
        self.user = QLineEdit(ssh.user if ssh else local_user)
        form.addRow("Remote address:", self.host)
        form.addRow("SSH port:", self.port)
        form.addRow("Remote user:", self.user)
        form.addRow(self._note("The app makes an SSH key just for this connection and adds "
                               "it on the remote, logging in once with your usual SSH key "
                               "or password."))

        # Google Drive page
        drive = source if source and source.is_drive else None
        saved = (backend.read_user_conf(drive.name)
                 if (drive and existing and backend) else {})
        self.saved_signin = bool(saved.get("token"))
        drive_page = QWidget()
        dform = QFormLayout(drive_page)
        dform.setContentsMargins(0, 0, 0, 0)
        self.client_id = QLineEdit(drive.client_id if drive else "")
        self.client_id.setPlaceholderText("….apps.googleusercontent.com")
        self.secret = QLineEdit(saved.get("client_secret", ""))
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setPlaceholderText("GOCSPX-…")
        how = QPushButton("How do I get these?")
        how.clicked.connect(lambda: TextDialog(self, "Your own Google client ID",
                                               guide_text()).exec())
        id_row = QHBoxLayout()
        id_row.addWidget(self.client_id, 1)
        id_row.addWidget(how)
        self.sign_in = QPushButton(theme_icon("im-google", "dialog-password"),
                                   "Sign in with Google" if not self.saved_signin
                                   else "Sign in again")
        self.sign_in.clicked.connect(self._sign_in)
        self.sign_status = QLabel("Signed in (saved on this computer)" if self.saved_signin
                                  else "Not signed in yet")
        sign_row = QHBoxLayout()
        sign_row.addWidget(self.sign_in)
        sign_row.addWidget(self.sign_status, 1)
        self.source = QComboBox()
        for key in ("my-drive", "shared-with-me"):
            self.source.addItem(c.DRIVE_SOURCES[key], (key, "", ""))
        if drive and drive.source == "shared-drive":
            self.source.addItem(f"Shared drive: {drive.source_name or drive.team_drive}",
                                ("shared-drive", drive.team_drive, drive.source_name))
        if drive:
            for i in range(self.source.count()):
                src, team, _ = self.source.itemData(i)
                if src == drive.source and team == drive.team_drive:
                    self.source.setCurrentIndex(i)
        dform.addRow("Client ID:", id_row)
        dform.addRow("Client secret:", self.secret)
        dform.addRow("", sign_row)
        dform.addRow("Show:", self.source)
        self.docs = QComboBox()
        for key, (_fmt, label) in c.DOCS_FORMATS.items():
            self.docs.addItem(label, key)
        self.docs.setCurrentIndex(max(0, self.docs.findData(drive.docs if drive
                                                            else c.DEFAULT_DOCS)))
        self.docs.setToolTip("Browser links open Google Docs, Sheets and Slides in your web "
                             "browser. Office files can be opened in LibreOffice, but Google "
                             "Docs in a mount sometimes show up empty that way. Hide them leaves Docs, "
                             "Sheets and Slides out of the mount.\n"
                             "You can change this at any time: the mounts restart with it.")
        dform.addRow("Google Docs:", self.docs)
        dform.addRow(self._note("Your browser opens so you can let Saddle Up use your Drive. "
                                "Google warns that the app isn't verified: it's your own "
                                "client ID, so choose Advanced → Go to (unsafe). Shared drives "
                                "appear under Show once you're signed in."))

        # Other storage types: one form, rebuilt for the chosen type
        self.other_saved = (backend.read_user_conf(existing.name)
                            if (existing and backend and existing.kind in c.STORAGE_TYPES)
                            else {})
        self.other_source = source if source and source.kind in c.STORAGE_TYPES else None
        self.other_page = QWidget()
        self.other_form = QFormLayout(self.other_page)
        self.other_form.setContentsMargins(0, 0, 0, 0)
        self.inputs: dict[str, QWidget] = {}
        self.other_sign_status: QLabel | None = None

        self.pages = QStackedWidget()
        self.pages.addWidget(ssh_page)
        self.pages.addWidget(drive_page)
        self.pages.addWidget(self.other_page)
        self.kind.currentIndexChanged.connect(self._kind_changed)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        help_buttons(buttons, lambda: show_help(
            self, f"{c.KIND_LABELS.get(self.kind_key(), '')} settings",
            [("Connection name", "A short name for it, used for its files and the list "
              "here, e.g. nas or cloud: lowercase letters, digits, - and _. It can be "
              "changed later."),
             ("Mount folder", "Where Add mount… suggests this connection's new mounts, on "
              "this computer only (not exported). Leave it empty to use the default folder "
              "from More → Preferences. If it doesn't exist yet, Saddle Up offers to create "
              "it. Mounts it already has don't move.")]
            + ([c.SEARCH_HELP] if self.has_search else []) + c.form_help(self.kind_key())))
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.pages)
        layout.addStretch()
        layout.addWidget(buttons)
        self._kind_changed()
        self.resize(560, self.sizeHint().height())
        if drive and self.saved_signin and drive.client_id and saved.get("client_secret"):
            self._load_shared_drives(None)

    def _browse_base(self):
        start = self.mount_base.text().strip() or self.mount_base.placeholderText().split()[0]
        while start and not os.path.isdir(start):
            start = os.path.dirname(start.rstrip("/"))
        chosen = QFileDialog.getExistingDirectory(self, "Folder for this connection's mounts",
                                                  start or "/")
        if chosen:
            self.mount_base.setText(chosen)

    def search_choice(self) -> bool | None:
        """Keep all its mounts out of KDE's file search? None: leave it as it was."""
        now = self.search_out.checkState()
        if now in (self._search_was, Qt.CheckState.PartiallyChecked):
            return None
        return now == Qt.CheckState.Checked

    def mount_base_value(self) -> str | None:
        """The connection's own folder for new mounts (validated in _check), or None."""
        text = self.mount_base.text().strip()
        return c.validate_mount_base(text) if text else None

    @staticmethod
    def _note(text: str) -> QLabel:
        note = QLabel(text)
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        return note

    def is_drive(self) -> bool:
        return self.kind.currentData() == "drive"

    def kind_key(self) -> str:
        return self.kind.currentData()

    def _kind_changed(self, *_):
        kind = self.kind_key()
        self.pages.setCurrentIndex(0 if kind == "sftp" else 1 if kind == "drive" else 2)
        if kind in c.STORAGE_TYPES:
            self._build_other(kind)
        self.ok.setText("Save and connect" if self.existing else "Set up")
        self.adjustSize()
        self.resize(max(self.width(), 600), self.height())

    def _build_other(self, kind: str):
        while self.other_form.rowCount():
            self.other_form.removeRow(0)
        self.inputs = {}
        self.token = None
        st = c.STORAGE_TYPES[kind]
        values = dict(self.other_source.details) if self.other_source else {}
        for f in st.fields:
            if f.hidden:
                continue
            if f.type == "choice":
                w = QComboBox()
                for value, label in f.choices:
                    w.addItem(label, value)
                w.setCurrentIndex(max(0, w.findData(values.get(f.key) or f.default)))
            else:
                w = QLineEdit(values.get(f.key, "") if not f.secret else "")
                if f.secret:
                    w.setEchoMode(QLineEdit.EchoMode.Password)
                    if self.existing:
                        w.setPlaceholderText("unchanged (leave empty to keep it)")
                elif f.placeholder:
                    w.setPlaceholderText(f.placeholder)
                elif f.default:
                    w.setPlaceholderText(f.default)
                if f.type == "nfsopts" and not w.text():
                    w.setText(f.default)             # to see and change, not just a hint
            self.inputs[f.key] = w
            if f.help:
                w.setToolTip(f.help)
            if f.type == "nfsopts":
                choose = QPushButton("Choose…")
                choose.setToolTip("Pick the options from a list, with what each one does")
                choose.clicked.connect(lambda _=False, w=w: self._choose_nfs(w))
                row = QHBoxLayout()
                row.addWidget(w, 1)
                row.addWidget(choose)
                self.other_form.addRow(f.label + ":", row)
                continue
            self.other_form.addRow(f.label + ":", w)
        if st.oauth:
            saved = bool(self.other_saved.get("token"))
            button = QPushButton(theme_icon("dialog-password"),
                                 "Sign in again" if saved else "Sign in")
            button.clicked.connect(self._sign_in_other)
            self.other_sign_status = QLabel("Signed in (saved on this computer)" if saved
                                            else "Not signed in yet")
            row = QHBoxLayout()
            row.addWidget(button)
            row.addWidget(self.other_sign_status, 1)
            self.other_form.addRow("", row)
        if st.note:
            self.other_form.addRow(self._note(st.note))

    def _choose_nfs(self, w: QLineEdit):
        try:
            dlg = NfsOptionsDialog(self, w.text())
        except c.ValidationError as e:
            show_error(self, e, "NFS options")
            return
        self._nfs_dialog = dlg                       # for the smoke test
        if dlg.exec():
            w.setText(dlg.result_text)

    def other_values(self) -> dict:
        values = {}
        for key, w in self.inputs.items():
            values[key] = w.currentData() if isinstance(w, QComboBox) else w.text()
        values.update(self.oauth_extra)
        return values

    def _sign_in_other(self):
        kind = self.kind_key()
        st = c.STORAGE_TYPES[kind]
        vals = self.other_values()
        try:
            client_id = st.fields[0].clean(vals.get("client_id"))
            secret = st.fields[1].clean(vals.get("client_secret"))
        except c.ValidationError as e:
            show_error(self, e, "Check the details")
            return
        if self.backend is None or not self._have_rclone(self._sign_in_other):
            return
        wait = self._wait_dialog(st.label)

        def work():
            token = self.backend.authorize(client_id, secret, kind)
            extra = self.backend.onedrive_drive(token) if kind == "onedrive" else {}
            return token, extra

        def done(result):
            wait.close()
            self.token, self.oauth_extra = result
            label = self.oauth_extra.get("drive_label", "")
            self.other_sign_status.setText("Signed in ✓" + (f" ({label})" if label else ""))

        def failed(err):
            wait.close()
            if not isinstance(err, Cancelled):
                show_error(self, err, "Sign-in")

        self.jobs.run(work, done, failed)

    def _have_rclone(self, retry: Callable) -> bool:
        if self.backend.rclone_installed():
            return True
        answer = QMessageBox.question(self, "Install rclone?", "Signing in needs rclone. "
                                      "Install rclone and fuse3 now? (asks for your password)")
        if answer == QMessageBox.StandardButton.Yes:
            self.jobs.run(self.backend.ensure_deps, lambda _r: retry())
        return False

    def _wait_dialog(self, what: str) -> QProgressDialog:
        wait = QProgressDialog("Finish signing in in your browser…\n\nThis window closes "
                               "by itself when the browser says Success.", "Cancel", 0, 0, self)
        wait.setWindowTitle(f"Signing in to {what}")
        wait.setMinimumDuration(0)
        wait.setAutoClose(False)
        wait.setAutoReset(False)
        wait.canceled.connect(self.backend.cancel_authorize)
        wait.show()
        return wait

    # Google sign-in
    def _sign_in(self):
        try:
            client_id = c.validate_client_id(self.client_id.text())
            secret = c.validate_client_secret(self.secret.text())
        except c.ValidationError as e:
            show_error(self, e, "Check the client ID")
            return
        if self.backend is None or not self._have_rclone(self._sign_in):
            return
        wait = self._wait_dialog("Google")

        def done(token):
            wait.close()
            self.token = token
            self.sign_status.setText("Signed in ✓")
            self.sign_in.setText("Sign in again")
            self._load_shared_drives(token)

        def failed(err):
            wait.close()
            if not isinstance(err, Cancelled):
                show_error(self, err, "Google sign-in")

        self.jobs.run(lambda: self.backend.authorize(client_id, secret), done, failed)

    def _load_shared_drives(self, token: str | None):
        client_id, secret = self.client_id.text().strip(), self.secret.text().strip()
        name = self.existing.name if self.existing else None

        def done(drives):
            current = self.source.currentData()
            while self.source.count() > 2:
                self.source.removeItem(2)
            for team_id, team_name in drives:
                self.source.addItem(f"Shared drive: {team_name}",
                                    ("shared-drive", team_id, team_name))
            for i in range(self.source.count()):
                if self.source.itemData(i)[:2] == current[:2]:
                    self.source.setCurrentIndex(i)

        self.jobs.run(lambda: self.backend.shared_drives(client_id, secret, token, name), done,
                      lambda _e: None)

    def _check(self):
        try:
            name = c.validate_name(self.name.text().strip())
            if name in self.taken:
                raise c.ValidationError(f"There's already a connection named '{name}'.")
            if self.is_drive():
                client_id = c.validate_client_id(self.client_id.text())
                c.validate_client_secret(self.secret.text())
                if self.token is None:
                    if not self.saved_signin:
                        raise c.ValidationError("Sign in with Google first.")
                    if self.existing and client_id != self.existing.client_id:
                        raise c.ValidationError("The client ID changed: sign in with Google "
                                                "again.")
            elif self.kind_key() in c.STORAGE_TYPES:
                st = c.STORAGE_TYPES[self.kind_key()]
                vals = self.other_values()
                for f in st.fields:
                    if f.hidden or (f.secret and self.existing and not vals.get(f.key)):
                        continue
                    f.clean(vals.get(f.key))
                if st.oauth and self.token is None and not self.other_saved.get("token"):
                    raise c.ValidationError("Sign in first.")
            else:
                c.validate_host(self.host.text().strip())
                c.validate_user(self.user.text().strip())
            base = self.mount_base_value()
        except c.ValidationError as e:
            show_error(self, e, "Check the details")
            return
        if base is None:
            self.accept()
            return
        self.ok.setEnabled(False)
        ensure_folder(self, self.backend, self.jobs, base, self.accept,
                      lambda: self.ok.setEnabled(True))

    def values(self) -> tuple[str, str, int, str]:
        return (self.name.text().strip(), self.host.text().strip(), self.port.value(),
                self.user.text().strip())

    def remote_values(self) -> dict:
        return {"name": self.name.text().strip(), "kind": self.kind_key(),
                "values": self.other_values(), "token": self.token}

    def changed_besides_name(self, conn: Connection) -> bool:
        """Did anything but the name change (so the connection must be saved again)?"""
        kind = self.kind_key()
        if kind == "sftp":
            _n, host, port, user = self.values()
            return (host, port, user) != (conn.host, conn.port, conn.user)
        if kind == "drive":
            v = self.drive_values()
            return bool(v["secret"] or v["token"]) or (
                v["client_id"], v["source"], v["team_drive"], v["docs"]) != (
                conn.client_id, conn.source or "my-drive", conn.team_drive, conn.docs)
        v = self.remote_values()
        st = c.STORAGE_TYPES[kind]
        if v["token"]:
            return True
        for f in st.fields:
            given = str(v["values"].get(f.key) or "").strip()
            if f.secret:
                if given:
                    return True
            elif not f.hidden:
                try:
                    if f.clean(given) != (conn.details.get(f.key) or f.default):
                        return True
                except c.ValidationError:
                    return True
        return False

    def drive_values(self) -> dict:
        source, team, team_name = self.source.currentData()
        return {"name": self.name.text().strip(), "client_id": self.client_id.text().strip(),
                "secret": self.secret.text().strip(), "token": self.token, "source": source,
                "team_drive": team, "source_name": team_name, "docs": self.docs.currentData()}


class AddMountDialog(QDialog):
    """Browse the remote's folders, pick one, and choose where it mounts locally."""

    def __init__(self, parent: QWidget, backend: Backend, conn: Connection,
                 taken_dirs: Callable[[str], str | None],
                 own_mount: Callable[[str], Mount | None] = lambda _p: None,
                 existing: Mount | None = None, template: Mount | None = None):
        """existing: edit that mount. template: a new mount starting as a copy of it
        (Clone), opened in its parent folder so a sibling is one click away."""
        super().__init__(parent)
        self.backend, self.conn, self.taken_dirs = backend, conn, taken_dirs
        self.own_mount = own_mount
        self.existing = existing
        self.template = None if existing else template
        self.result_copy_from: str | None = None   # clone of an encrypted mount
        self.jobs = Async(self)
        self.home: str | None = None
        self.current = "/"
        self.listed_once = False
        self.all_dirs: list[str] = []
        self.local_edited = existing is not None
        self.result_mount: Mount | None = None
        self.setWindowTitle(f"Edit the mount at {existing.dir}" if existing
                            else f"Clone the mount at {template.dir}" if template
                            else f"Add a mount from {conn.name}")

        # Remote side
        self.path = QLineEdit()
        self.path.returnPressed.connect(lambda: self.open_path(self.path.text().strip()))
        up = QPushButton("Up")
        up.clicked.connect(self.go_up)
        home = QPushButton("Home")
        home.clicked.connect(lambda: self.open_path(self.home or "/"))
        self.hidden = QCheckBox("Show hidden folders")
        self.hidden.toggled.connect(self._fill)
        self.folders = QListWidget()
        self.folders.itemActivated.connect(lambda it: self.open_path(
            (self.current.rstrip("/") + "/" + it.text())))
        self.folders.currentItemChanged.connect(lambda *_: self._target_changed())
        self.target_label = QLabel()
        self.target_label.setTextFormat(Qt.TextFormat.RichText)
        self.message = QLabel()
        self.message.setStyleSheet("color: palette(placeholder-text);")

        nav = QHBoxLayout()
        nav.addWidget(QLabel("Remote folder:"))
        nav.addWidget(self.path, 1)
        nav.addWidget(up)
        nav.addWidget(home)

        # Local side
        self.local = QLineEdit()
        self.local_parent = None        # a folder the user chose to put the mount inside
        self.local.textEdited.connect(self._local_typed)
        self.local.editingFinished.connect(self._fill_leaf)
        self.local.setToolTip("End it with / to put the mount inside that folder, under the "
                              "remote folder's name.")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.pick_local)
        self.read_only = QCheckBox("Read-only (nothing on this computer can change the files)")
        self.refresh = QComboBox()
        self.refresh.setEditable(True)
        self.refresh.addItems(["10s", "30s", "1m", "5m"])
        self.refresh.setCurrentText(c.DEFAULT_REFRESH)
        self.cache = QComboBox()
        self.cache.setEditable(True)
        self.cache.addItems(["500M", "1G", "2G", "5G", "10G", "20G"])
        self.cache.setCurrentText(c.CACHE_MAX)
        self.cache.setToolTip("Files you open are kept in a cache on this computer "
                              "(/var/cache) so they open quickly again. This is the most "
                              "space it may use.")
        self.idle = QComboBox()
        for minutes in c.IDLE_CHOICES:
            self.idle.addItem(c.idle_label(minutes), minutes)
        self.idle.setToolTip("A mount nobody uses for this long is unmounted, and mounts "
                             "again when it's opened. Never: once mounted, it stays mounted.")
        self.startup = QCheckBox("Mount at startup")
        self.startup.setToolTip("Mounted in the background at startup and after a reconnect, "
                                "so it's ready before anything opens it. Unticked, it's "
                                "mounted when something opens the folder.")
        # Only mounts made on demand by rclone: NFS and always-on ones stay mounted
        self.has_idle = backend.mode() == "automount" and not conn.is_nfs
        self.has_startup = c.has_startup(backend.mode(), conn.kind)
        if existing:
            self.local.setText(existing.dir)
        src = existing or self.template
        self.idle.setCurrentIndex(self.idle.findData(src.idle if src else c.IDLE_NEW))
        self.startup.setChecked(src.startup if src else c.startup_default(c.IDLE_NEW))
        if src:
            self.read_only.setChecked(src.read_only)
            self.refresh.setCurrentText(src.refresh)
            self.cache.setCurrentText(src.cache)
        local_row = QHBoxLayout()
        local_row.addWidget(self.local, 1)
        local_row.addWidget(browse)
        form = QFormLayout()
        form.addRow("Mount it at:", local_row)
        form.addRow("", self.read_only)
        if not conn.is_nfs:
            form.addRow("New remote files show up within:", self.refresh)
            form.addRow("Cache on this computer up to:", self.cache)
        if self.has_idle:
            form.addRow("Unmount when idle:", self.idle)
        if self.has_startup:
            form.addRow("", self.startup)
        # Not part of the mount: this user's own setting, kept apart from it
        self.search_out = QCheckBox("Keep out of KDE's file search")
        self.search_out.setToolTip("KDE's indexer then doesn't read through the files here. "
                                   "Works as soon as you save, without Apply changes.")
        self.has_search = backend.search_available()
        if self.has_search:
            state = backend.search_state()
            self.search_out.setChecked(filesearch.is_out(state, conn.name,
                                                         src.dir if src else ""))
            form.addRow("", self.search_out)

        # Encrypted folders (TrueNAS Cloud Sync's Remote Encryption is rclone crypt)
        self.result_secret: tuple[str, str] | None = None
        self.crypt = QCheckBox("This folder is encrypted (TrueNAS Cloud Sync Remote "
                               "Encryption / rclone crypt)")
        self.crypt_names = QComboBox()
        for key, label in c.CRYPT_MODES.items():
            self.crypt_names.addItem(label, key)
        self.crypt_password = QLineEdit()
        self.crypt_salt = QLineEdit()
        for w, what in ((self.crypt_password, "password"), (self.crypt_salt, "salt")):
            w.setEchoMode(QLineEdit.EchoMode.Password)
            w.setPlaceholderText("unchanged (leave empty to keep it)"
                                 if existing and existing.crypt else
                                 f"same as {self.template.dir} (leave empty)"
                                 if self.template and self.template.crypt else
                                 f"the encryption {what} from TrueNAS")
        check = QPushButton("Check")
        check.setToolTip("Decrypt the folder's listing and a little of one file")
        check.clicked.connect(self._crypt_check)
        self.crypt_status = QLabel()
        self.crypt_status.setWordWrap(True)
        pw_row = QHBoxLayout()
        pw_row.addWidget(self.crypt_password, 1)
        pw_row.addWidget(check)
        self.crypt_box = QWidget()
        cform = QFormLayout(self.crypt_box)
        cform.setContentsMargins(20, 0, 0, 0)
        cform.addRow("Encryption password:", pw_row)
        cform.addRow("Encryption salt:", self.crypt_salt)
        cform.addRow("Encrypted:", self.crypt_names)
        cform.addRow("", self.crypt_status)
        self.crypt_box.setVisible(False)
        self.hide_crypt = QCheckBox("Hide folders in it that have their own encrypted mount")
        self.hide_crypt.setToolTip("For example, mounting all of Drive and decrypting "
                                   "/Backups at /var/mnt/backups: this mount then "
                                   "doesn't show the scrambled copy. Nothing in the storage "
                                   "changes.")
        if src:
            self.hide_crypt.setChecked(src.hide_crypt)
        if conn.can_encrypt:
            form.addRow("", self.crypt)
            form.addRow(self.crypt_box)
            form.addRow("", self.hide_crypt)
        self.crypt.toggled.connect(self._crypt_toggled)
        self.read_only.toggled.connect(self._ro_toggled)
        if src and src.crypt:
            self.crypt_names.setCurrentIndex(max(0, self.crypt_names.findData(src.crypt)))
            self.crypt.setChecked(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Save" if existing else "Mount this folder")
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        help_buttons(buttons, lambda: show_help(self, "Mount settings", [
            r for r in c.form_help("mount")
            if not (conn.is_nfs and r[0] in ("New remote files show up within",
                                             "Cache on this computer", "Encrypted folder",
                                             "Hide encrypted folders"))
            and (self.has_idle or r[0] != "Unmount when idle")
            and (self.has_startup or r[0] != "Mount at startup")
            and (self.has_search or r != c.SEARCH_HELP)
            and not (conn.is_ssh and r[0] in ("Encrypted folder", "Hide encrypted folders"))]))

        layout = QVBoxLayout(self)
        layout.addLayout(nav)
        layout.addWidget(self.folders, 1)
        row = QHBoxLayout()
        row.addWidget(self.hidden)
        row.addStretch()
        row.addWidget(self.message)
        layout.addLayout(row)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(line)
        layout.addWidget(self.target_label)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.resize(640, 580)
        if not conn.is_ssh:
            self.hidden.setChecked(True)
            self.hidden.hide()
            home.setText("Top")

        self.message.setText("Connecting…")
        self.jobs.run(lambda: backend.remote_home(conn), self._got_home, self._browse_failed)

    # encrypted folders
    def _crypt_toggled(self, on: bool):
        self.crypt_box.setVisible(on)
        self.hide_crypt.setEnabled(not on)
        if on and not ((self.existing and self.existing.crypt)
                       or (self.template and self.template.crypt)):
            # TrueNAS's sync task overwrites the Drive copy, so don't write by default
            self.read_only.blockSignals(True)
            self.read_only.setChecked(True)
            self.read_only.blockSignals(False)

    def _ro_toggled(self, on: bool):
        if on or not self.crypt.isChecked():
            return
        answer = QMessageBox.warning(
            self, "Make it writable?",
            "If TrueNAS fills this folder with a Cloud Sync task in SYNC mode, anything you "
            "add or change here is deleted or overwritten at its next run.\n\nFiles written "
            "here are encrypted with the same password and salt, so TrueNAS can read them "
            "(for example with a PULL task or Restore).\n\nMake the mount writable?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            self.read_only.blockSignals(True)
            self.read_only.setChecked(True)
            self.read_only.blockSignals(False)

    def _crypt_check(self):
        password = self.crypt_password.text()
        if not password:
            show_error(self, "Type the encryption password (and salt) to check them.",
                       "Check")
            return
        remote = self.target()
        mode = self.crypt_names.currentData()
        self.crypt_status.setText("Checking…")

        def done(names):
            shown = ", ".join(n.rstrip("/") for n in names[:5]) or "(the folder is empty)"
            self.crypt_status.setText(f"✓ Decrypts: {shown}")

        def failed(err):
            self.crypt_status.setText("✗ " + str(err).split("\n")[0])

        self.jobs.run(lambda: self.backend.crypt_check(self.conn, remote, mode, password,
                                                       self.crypt_salt.text()), done, failed)

    # remote browsing
    def _got_home(self, home: str):
        self.home = home
        if self.template:
            parent = self.template.remote.rstrip("/").rsplit("/", 1)[0] or "/"
            self.select_after = self.template.remote.rstrip("/").rsplit("/", 1)[-1]
            self.open_path(parent)
            return
        self.open_path(self.existing.remote if self.existing else home)

    def _browse_failed(self, err):
        self.message.setText("")
        if self.existing:                       # keep the mount's folder as the target
            self.current = self.existing.remote
            self.path.setText(self.current)
            self._target_changed()
        if not isinstance(err, Cancelled):
            show_error(self, err, "Can't browse the remote")

    def go_up(self):
        if self.current != "/":
            self.open_path(self.current.rsplit("/", 1)[0] or "/")

    def open_path(self, path: str):
        try:
            path = c.validate_remote_path(path or "/")
        except c.ValidationError as e:
            show_error(self, e)
            return
        self.message.setText("Loading…")
        self.folders.setEnabled(False)
        self.jobs.run(lambda: self.backend.list_dirs(self.conn, path),
                      lambda dirs: self._listed(path, dirs),
                      lambda err: self._list_failed(err, path))

    def _list_failed(self, err, path: str):
        self.folders.setEnabled(True)
        self.message.setText("")
        if not self.listed_once:
            # The first folder (the mount's own, when editing) couldn't be listed: keep
            # it as the target, so Save doesn't quietly change the mount to /
            self.current = path
            self.path.setText(path)
            self.folders.clear()
            self._target_changed()
        show_error(self, err, "Can't open that folder")

    def _listed(self, path: str, dirs: list[str]):
        self.listed_once = True
        self.current = path
        self.all_dirs = dirs
        self.path.setText(path)
        self.folders.setEnabled(True)
        self._fill()
        pick = getattr(self, "select_after", None)
        if pick:
            self.select_after = None
            found = self.folders.findItems(pick, Qt.MatchFlag.MatchExactly)
            if found:
                self.folders.setCurrentItem(found[0])
                found[0].setSelected(True)
        self._target_changed()

    def target(self) -> str:
        """The folder that will be mounted: the selected subfolder, else the open one."""
        item = self.folders.currentItem()
        if item is not None and item.isSelected():
            return self.current.rstrip("/") + "/" + item.text()
        return self.current

    def _target_changed(self):
        target = self.target()
        self.target_label.setText(f"Will mount: <b>{self.conn.name}:{target}</b>")
        if not self.local_edited:
            self.local.setText(c.default_mount_dir(
                self.conn.name, target, self.home,
                self.local_parent or self.backend.mount_base_for(self.conn.name)))

    def _local_typed(self, _text: str):
        self.local_edited, self.local_parent = True, None

    def _fill_leaf(self):
        """A local folder ending in / is where the mount goes, not the mount itself: add
        the remote folder's name, and keep it in step with what's picked."""
        text = self.local.text().strip()
        if self.local_edited and text.startswith("/") and text.rstrip("/") \
                and text.endswith("/"):
            self.local_edited, self.local_parent = False, text.rstrip("/")
            self._target_changed()

    def _fill(self):
        self.folders.clear()
        icon = theme_icon("folder")
        shown = [d for d in self.all_dirs if self.hidden.isChecked() or not d.startswith(".")]
        for d in shown:
            QListWidgetItem(icon, d, self.folders)
        hidden = len(self.all_dirs) - len(shown)
        self.message.setText(
            ("No subfolders" if not shown else f"{len(shown)} folders")
            + (f" ({hidden} hidden)" if hidden else "")
            + " · double-click to open")

    # local side
    def pick_local(self):
        start = self.local.text().strip() or self.backend.mount_base_for(self.conn.name)
        chosen = QFileDialog.getExistingDirectory(self, "Choose the local folder", start)
        if chosen:
            # Mounts go inside the default folder, never on it
            inside = chosen == self.backend.mount_base_for(self.conn.name)
            self.local.setText(chosen + "/" if inside else chosen)
            self.local_edited, self.local_parent = True, None
            self._fill_leaf()

    def _check(self):
        self._fill_leaf()
        try:
            local = c.validate_mount_dir(self.local.text().strip())
            refresh = c.validate_refresh(self.refresh.currentText().strip())
            cache = c.validate_cache(self.cache.currentText())
            remote = c.validate_remote_path(self.target())
            old = self.own_mount(local)
            if self.existing and local != self.existing.dir and old:
                raise c.ValidationError(f"{local} already has another mount.")
            crypt = self.crypt_names.currentData() if self.crypt.isChecked() else ""
            keeps = bool(self.existing and self.existing.crypt and self.existing.dir == local
                         and self.existing.remote == remote)
            copies = bool(self.template and self.template.crypt)
            if crypt and not self.crypt_password.text() and not keeps and not copies:
                raise c.ValidationError("Give the encryption password (and salt) for the "
                                        "encrypted folder.")
            why = None if old else self.taken_dirs(local)
            if why:
                raise c.ValidationError(f"{local} can't be used: {why}.")
        except c.ValidationError as e:
            show_error(self, e, "Check the mount")
            return
        if old and not (self.existing and old.dir == self.existing.dir):
            answer = QMessageBox.question(
                self, "Replace the mount?",
                f"{local} already mounts {self.conn.name}:{old.remote}.\n\n"
                f"Replace it with {self.conn.name}:{remote}?\n\n"
                "Nothing changes until you click Apply changes.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.result_mount = Mount(local, remote, self.read_only.isChecked(), refresh, cache,
                                  crypt, bool(self.hide_crypt.isChecked() and not crypt),
                                  self.idle.currentData(), startup=self.startup.isChecked())
        if crypt and self.crypt_password.text():
            self.result_secret = (self.crypt_password.text(), self.crypt_salt.text())
        elif crypt and self.template and self.template.crypt:
            self.result_copy_from = self.template.dir
        self.accept()


class TextDialog(QDialog):
    """Read-only text. copy: a line (such as a public key) that a Copy button puts
    on the clipboard by itself, without the explanation around it."""

    def __init__(self, parent: QWidget, title: str, text: str, copy: str | None = None,
                 copy_label: str = "Copy"):
        super().__init__(parent)
        self.setWindowTitle(title)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setFont(QFont("monospace"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        if copy:
            btn = buttons.addButton(copy_label, QDialogButtonBox.ButtonRole.ActionRole)
            btn.setIcon(theme_icon("edit-copy"))

            def do_copy():
                QApplication.clipboard().setText(copy)
                btn.setText("Copied")
            btn.clicked.connect(do_copy)
            btn.setDefault(True)
        layout = QVBoxLayout(self)
        layout.addWidget(view)
        layout.addWidget(buttons)
        self.resize(820, 420)


class PreferencesDialog(QDialog):
    """More → Preferences: the folder new mounts go in by default. A folder that doesn't
    exist yet is created (through the helper, so it asks for a password) only after the
    user agrees."""

    def __init__(self, parent: QWidget, backend: Backend):
        super().__init__(parent)
        self.backend = backend
        self.jobs = Async(self)
        self.setWindowTitle(f"{APP_NAME} preferences")
        self.base = QLineEdit(backend.mount_base())
        self.base.setPlaceholderText(c.LOCAL_BASE)
        self.base.setClearButtonEnabled(True)
        browse = QPushButton(theme_icon("folder"), "Browse…")
        browse.clicked.connect(self.browse)
        reset = QPushButton(f"Use {c.LOCAL_BASE}")
        reset.setToolTip("Go back to the standard folder")
        reset.clicked.connect(lambda: self.base.setText(c.LOCAL_BASE))
        row = QHBoxLayout()
        row.addWidget(self.base, 1)
        row.addWidget(browse)
        row.addWidget(reset)
        note = QLabel("Add mount… suggests a folder inside this one for each new mount "
                      f"(for example {c.LOCAL_BASE}/devbox). Mounts you already have stay "
                      "where they are. If the folder doesn't exist yet, Saddle Up offers "
                      "to create it.")
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        form = QFormLayout()
        form.addRow("Default folder for new mounts:", row)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.buttons)
        self.resize(620, self.sizeHint().height())

    def browse(self):
        start = self.base.text().strip()
        while start and not os.path.isdir(start):
            start = os.path.dirname(start.rstrip("/"))
        chosen = QFileDialog.getExistingDirectory(self, "Default folder for new mounts",
                                                  start or "/")
        if chosen:
            self.base.setText(chosen)

    def save(self):
        try:
            path = c.validate_mount_base(self.base.text().strip() or c.LOCAL_BASE)
        except c.ValidationError as e:
            show_error(self, e, "Preferences")
            return
        self.buttons.setEnabled(False)
        ensure_folder(self, self.backend, self.jobs, path, lambda: self._store(path),
                      lambda: self.buttons.setEnabled(True))

    def _store(self, path: str):
        try:
            self.backend.set_mount_base(path)
        except (c.ValidationError, OSError) as e:
            self.buttons.setEnabled(True)
            show_error(self, e, "Preferences")
            return
        self.accept()


def fit_wrapped(dlg: QDialog, width: int):
    """Give a dialog with word-wrapped labels the height they need at this width. Qt
    sizes a window before its labels know their width, so their last lines get cut off
    when the system font is bigger than Qt's guess. Done again once the window is up,
    when the desktop's style and font have been applied."""
    def fit(shown: bool):
        layout = dlg.layout()
        layout.activate()
        height = max(layout.heightForWidth(width), dlg.sizeHint().height())
        dlg.setMinimumSize(width, height)
        dlg.resize(max(width, dlg.width()) if shown else width, height)
    fit(False)
    QTimer.singleShot(0, dlg, lambda: fit(True))


def show_box(*edits: QLineEdit) -> QCheckBox:
    """A box that shows what was typed in password fields."""
    box = QCheckBox("Show passcode")
    box.toggled.connect(lambda on: [e.setEchoMode(
        QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password) for e in edits])
    return box


class PasscodeDialog(QDialog):
    """A new passcode for the backups' secrets, typed twice."""

    def __init__(self, parent: QWidget, changing: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Change the passcode" if changing else "Set a passcode")
        intro = QLabel(
            "The secrets in each backup are locked with this passcode, and a restore asks "
            "for it. Nobody can get it back if it's forgotten, so keep it somewhere safe, "
            "such as your password manager. Long is better than clever: a few unrelated "
            f"words make a good one. At least {vault.MIN_PASSCODE} characters."
            + ("\n\nBackups made until now keep the passcode they were made with."
               if changing else ""))
        intro.setWordWrap(True)
        self.first, self.second = QLineEdit(), QLineEdit()
        for edit in (self.first, self.second):
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.textChanged.connect(self._check)
        self.problem = QLabel()
        self.problem.setStyleSheet("color: palette(placeholder-text);")
        form = QFormLayout()
        form.addRow("Passcode:", self.first)
        form.addRow("Again:", self.second)
        form.addRow("", show_box(self.first, self.second))
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(self.buttons)
        self._check()
        fit_wrapped(self, 480)

    def _check(self, *_):
        first, second = self.first.text(), self.second.text()
        try:
            vault.validate_passcode(first)
            problem = "" if first == second else "The two don't match yet."
        except c.ValidationError as e:
            problem = str(e)
        self.problem.setText(problem)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not problem)

    def passcode(self) -> str:
        return self.first.text()


def ask_backup_passcode(parent: QWidget, data: dict, problem: str = "") -> str | None:
    """The passcode to unlock a backup's secrets, or None (cancelled). "" = restore
    without them."""
    box = QDialog(parent)
    box.setWindowTitle("Unlock the backup")
    v = data.get("vault") or {}
    intro = QLabel("This backup's keys, passwords and sign-ins are locked with a passcode"
                   + (f" (set on {v['made']})" if v.get("made") else "") + ". Type it to "
                   "restore them. Without it, the connections can still be set up again "
                   "like an import, asking for each password and sign-in.")
    intro.setWordWrap(True)
    edit = QLineEdit()
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    note = QLabel(problem)
    note.setStyleSheet("color: palette(placeholder-text);")
    note.setVisible(bool(problem))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    unlock = buttons.addButton("Unlock", QDialogButtonBox.ButtonRole.AcceptRole)
    plain = buttons.addButton("Restore without secrets", QDialogButtonBox.ButtonRole.ActionRole)
    chosen = {"plain": False}
    plain.clicked.connect(lambda: (chosen.update(plain=True), box.accept()))
    unlock.clicked.connect(box.accept)
    buttons.rejected.connect(box.reject)
    unlock.setEnabled(False)
    edit.textChanged.connect(lambda t: unlock.setEnabled(bool(t)))
    form = QFormLayout()
    form.addRow("Passcode:", edit)
    form.addRow("", show_box(edit))
    layout = QVBoxLayout(box)
    layout.addWidget(intro)
    layout.addLayout(form)
    layout.addWidget(note)
    layout.addWidget(buttons)
    fit_wrapped(box, 520)
    if not box.exec():
        return None
    return "" if chosen["plain"] else edit.text()


class BackupDialog(QDialog):
    """More → Backups: where scheduled backups go, how often, how many to keep, and
    whether they hold secrets (with a warning to keep those somewhere safe)."""

    def __init__(self, parent: QWidget, backend: Backend, mounts: dict[str, list[Mount]],
                 connections: list[Connection]):
        super().__init__(parent)
        self.backend = backend
        self.mounts = mounts
        self.connections = {x.name: x for x in connections}
        self.jobs = Async(self)
        self.setWindowTitle("Backups")
        saved = backend.backup_settings() or {}
        self.saved_secrets = bool(saved.get("secrets"))
        self.vault_info = saved.get("vault")    # {"fingerprint", "made"} once a passcode's set
        self.new_passcode: str | None = None

        self.folder = QLineEdit(saved.get("dir") or os.path.join(
            os.path.expanduser("~"), "Backups", "saddle-up"))
        self.folder.textChanged.connect(self.update_warnings)
        browse = QPushButton(theme_icon("folder"), "Browse…")
        browse.clicked.connect(self.browse)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        self.every = QComboBox()
        for key, (label, _cal, _cron) in bk.EVERY.items():
            self.every.addItem(label, key)
        self.every.setCurrentIndex(max(0, self.every.findData(saved.get("every",
                                                                         bk.DEFAULT_EVERY))))
        self.keep = QSpinBox()
        self.keep.setRange(1, bk.MAX_KEEP)
        self.keep.setValue(int(saved.get("keep", bk.DEFAULT_KEEP)))
        self.keep.setSuffix(" backups")
        self.keep.setToolTip("Older backups from this computer are deleted after each new "
                             "one. Other computers' backups in the same folder are left alone.")
        self.enabled = QCheckBox("Back up automatically")
        self.enabled.setChecked(bool(saved.get("enabled", True)))
        self.enabled.toggled.connect(lambda on: (self.every.setEnabled(on)))
        self.every.setEnabled(self.enabled.isChecked())
        self.secrets = QCheckBox("Include secrets (SSH keys, passwords and sign-ins)")
        self.secrets.setChecked(self.saved_secrets)
        self.secrets.toggled.connect(self.update_warnings)
        self.passcode_state = QLabel()
        self.passcode_button = QPushButton(theme_icon("dialog-password"), "Set passcode…")
        self.passcode_button.clicked.connect(self.change_passcode)
        self.passcode_row = QWidget()
        prow = QHBoxLayout(self.passcode_row)
        prow.setContentsMargins(0, 0, 0, 0)
        prow.addWidget(self.passcode_state, 1)
        prow.addWidget(self.passcode_button)

        self.plain_note = QLabel(
            "Without secrets, a restore sets the connections and mounts up again and asks "
            "for each password or sign-in; SSH connections get a new key.")
        self.secret_note = QLabel()
        for label in (self.plain_note, self.secret_note):
            label.setWordWrap(True)
        self.plain_note.setStyleSheet("color: palette(placeholder-text);")
        self.secret_box = QFrame()
        self.secret_box.setFrameShape(QFrame.Shape.StyledPanel)
        self.secret_box.setStyleSheet(
            "QFrame { background: rgba(230, 126, 34, 0.15); border: 1px solid "
            "rgba(230, 126, 34, 0.6); border-radius: 4px; }"
            "QLabel { background: transparent; border: none; }")
        icon = QLabel()
        icon.setPixmap(theme_icon("dialog-warning").pixmap(32, 32))
        icon.setAlignment(Qt.AlignmentFlag.AlignTop)
        box_row = QHBoxLayout(self.secret_box)
        box_row.addWidget(icon)
        box_row.addWidget(self.secret_note, 1)

        self.last = QLabel(self.last_text())
        self.last.setWordWrap(True)
        self.last.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        form = QFormLayout()
        form.addRow("Save backups in:", folder_row)
        form.addRow("", self.enabled)
        form.addRow("How often:", self.every)
        form.addRow("Keep the newest:", self.keep)
        form.addRow("", self.secrets)
        form.addRow("", self.passcode_row)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                        | QDialogButtonBox.StandardButton.Close)
        self.now_button = self.buttons.addButton("Back up now",
                                                 QDialogButtonBox.ButtonRole.ActionRole)
        self.now_button.setIcon(theme_icon("document-save"))
        self.now_button.setToolTip("Save these settings and make a backup right away")
        self.now_button.clicked.connect(lambda: self.save(run_now=True))
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.plain_note)
        layout.addWidget(self.secret_box)
        layout.addWidget(self.last)
        layout.addWidget(self.buttons)
        self.setMinimumWidth(640)
        self.resize(640, self.sizeHint().height())
        self.update_warnings()

    def reject(self):
        if self.new_passcode is not None and QMessageBox.question(
                self, "Passcode not saved", "The new passcode isn't saved, so backups keep "
                "using the old one. Close without saving it?") \
                != QMessageBox.StandardButton.Yes:
            return
        super().reject()

    def last_text(self) -> str:
        saved = self.backend.backup_settings() or {}
        if saved.get("enabled") and not self.backend.backup_scheduled():
            # Saddle Up was uninstalled and installed again
            return ("Automatic backups are OFF since Saddle Up was reinstalled: click Save "
                    "to turn them back on.\n" + self.last_backup_text())
        return self.last_backup_text()

    def last_backup_text(self) -> str:
        state = self.backend.backup_state()
        if not state:
            return "No backup has been made yet."
        when = str(state.get("time", "")).replace("T", " ")[:16]
        if state.get("ok"):
            return (f"Last backup: {when}, {state.get('connections', 0)} connection(s)"
                    + (", with secrets" if state.get("secrets") else "")
                    + f"\n{state.get('file', '')}")
        return f"Last backup FAILED at {when}: {state.get('error', 'unknown error')}"

    def inside_mount(self, folder: str) -> str | None:
        folder = folder.rstrip("/")
        for name, mounts in self.mounts.items():
            for m in mounts:
                if folder == m.dir or folder.startswith(m.dir + "/"):
                    conn = self.connections.get(name)
                    return f"'{name}'" + (f" ({conn.describe()})" if conn else "")
        return None

    def passcode_text(self) -> str:
        if self.new_passcode is not None:
            return "New passcode: it's used from the next backup once you save."
        if self.vault_info:
            made = self.vault_info.get("made")
            return "Locked with your passcode" + (f" (set on {made})." if made else ".")
        return "No passcode yet: you'll set one when you save."

    def change_passcode(self) -> bool:
        dlg = PasscodeDialog(self, changing=bool(self.vault_info or self.new_passcode))
        if not dlg.exec():
            return False
        self.new_passcode = dlg.passcode()
        self.update_warnings()
        return True

    def update_warnings(self, *_):
        on = self.secrets.isChecked()
        self.plain_note.setVisible(not on)
        self.secret_box.setVisible(on)
        self.passcode_row.setVisible(on)
        self.passcode_state.setText(self.passcode_text())
        self.passcode_button.setText("Change passcode…" if self.vault_info or self.new_passcode
                                     else "Set passcode…")
        text = bk.SECRETS_WARNING
        where = self.inside_mount(self.folder.text().strip())
        if where:
            text += (f"\n\nThis folder is inside a mount of {where}: the backups, keys and "
                     "passwords included, would be stored there.")
        self.secret_note.setText(text)
        # Wrapped text in a frame next to an icon: give it the height it needs at this
        # width, then fit the dialog's height (keeping its width)
        width = max(self.width(), 640)
        self.secret_note.setMinimumHeight(self.secret_note.heightForWidth(width - 110))
        self.layout().activate()
        self.resize(width, self.sizeHint().height())

    def browse(self):
        start = self.folder.text().strip()
        while start and not os.path.isdir(start):
            start = os.path.dirname(start.rstrip("/"))
        chosen = QFileDialog.getExistingDirectory(self, "Save backups in",
                                                  start or os.path.expanduser("~"))
        if chosen:
            self.folder.setText(chosen)

    def settings(self) -> dict:
        return {"dir": self.folder.text().strip(), "every": self.every.currentData(),
                "keep": self.keep.value(), "secrets": self.secrets.isChecked(),
                "enabled": self.enabled.isChecked()}

    def save(self, run_now: bool = False):
        try:
            settings = bk.validate_settings(self.settings())
        except c.ValidationError as e:
            show_error(self, e, "Backups")
            return
        if settings["secrets"] and not self.saved_secrets:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Include secrets?")
            box.setText("Include keys, passwords and sign-ins in the backups?")
            box.setInformativeText(bk.SECRETS_WARNING)
            yes = box.addButton("Include secrets", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() is not yes:
                return
        if settings["secrets"] and not self.vault_info and self.new_passcode is None:
            if not vault.available():
                show_error(self, vault.NO_GPG, "Backups")
                return
            if not self.change_passcode():
                return
        passcode = self.new_passcode if settings["secrets"] else None
        self.buttons.setEnabled(False)

        def done(result):
            self.buttons.setEnabled(True)
            self.saved_secrets = settings["secrets"]
            if passcode is not None:
                self.new_passcode = None
            self.vault_info = (result.get("settings") or {}).get("vault") or self.vault_info
            self.update_warnings()
            self.last.setText(self.last_text())
            if run_now:
                b = result.get("backup", {})
                QMessageBox.information(self, "Backed up", f"Saved {b.get('file', '')}"
                                        + (f"\n\nDeleted {b['pruned']} older backup(s)."
                                           if b.get("pruned") else ""))
            else:
                self.accept()

        def failed(err):
            self.buttons.setEnabled(True)
            self.last.setText(self.last_text())
            if not isinstance(err, Cancelled):
                show_error(self, err, "Backups")

        self.jobs.run(lambda: self.backend.save_backup_settings(settings, run_now, passcode),
                      done, failed)


# ---------------------------------------------------------------- main window

def app_icon() -> QIcon:
    """The Saddle Up icon: from the icon theme once installed, else the bundled PNGs."""
    icon = QIcon.fromTheme("saddle-up")
    if not icon.isNull():
        return icon
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "icons", "hicolor")
    icon = QIcon()
    if os.path.isdir(root):
        for size in sorted(os.listdir(root)):
            png = os.path.join(root, size, "apps", "saddle-up.png")
            if os.path.exists(png):
                icon.addFile(png)
    return icon if not icon.isNull() else theme_icon("folder-network")


class MainWindow(QMainWindow):
    def __init__(self, backend: Backend):
        super().__init__()
        self.backend = backend
        self.jobs = Async(self)
        self.connections: list[Connection] = []
        self.saved: dict[str, list[Mount]] = {}      # what's applied
        self.desired: dict[str, list[Mount]] = {}    # what's shown, with unapplied edits
        self.statuses: dict[str, object] = {}
        self.usage: dict[str, tuple[float, dict | None]] = {}   # name -> (when, about)
        # New encryption passwords not applied yet: {connection: {mount dir: (pw, salt)}}
        self.crypt_secrets: dict[str, dict[str, tuple[str, str]]] = {}
        self.setWindowTitle(f"{APP_NAME} — {APP_SUBTITLE}")
        self.setWindowIcon(app_icon())
        self._build()
        self.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(5000)

    # ---------------------------------------------------------- layout
    def _build(self):
        bar = QToolBar("Main")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(bar)

        def action(text, icon, slot, shortcut=None):
            a = QAction(theme_icon(icon), text, self)
            a.triggered.connect(slot)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            bar.addAction(a)
            return a

        self.act_new = action("New connection", "list-add", self.new_connection, "Ctrl+N")
        self.act_edit = action("Edit", "document-edit", self.edit_connection)
        self.act_disable_conn = action("Disable connection", "media-playback-pause",
                                       self.disable_connection)
        self.act_remove_conn = action("Remove connection", "list-remove", self.remove_connection)
        # Right-click menu only: every mount of the connection at once (NFS servers tend
        # to have many shares)
        self.act_startup_conn = QAction(theme_icon("system-run"), "Mount all at startup", self)
        self.act_startup_conn.triggered.connect(self.startup_connection)
        # Right-click menus only too; these work at once, without Apply
        self.act_search_conn = QAction("Keep all out of KDE's file search", self)
        self.act_search_mount = QAction("Keep out of KDE's file search", self)
        for act, slot in ((self.act_search_conn, self.search_connection),
                          (self.act_search_mount, self.search_mount)):
            act.setCheckable(True)
            act.triggered.connect(slot)
        self.act_test = action("Test", "network-connect", self.test_connection)
        self.act_test.setToolTip("Check the connection and every mount's folder, with the "
                                 "mounts' own key, password or sign-in")
        bar.addSeparator()
        action("Refresh", "view-refresh", self.reload, "F5")
        more = QMenu(self)
        more.addAction(theme_icon("document-import"), "Import connections…",
                       self.import_connections)
        more.addAction(theme_icon("document-export"), "Export connections…",
                       self.export_connections)
        more.addSeparator()
        more.addAction(theme_icon("document-save", "backup"), "Backups…", self.backups)
        more.addAction(theme_icon("document-revert", "edit-undo"), "Restore from backup…",
                       self.restore_backup)
        more.addSeparator()
        self.act_flatpak = more.addAction(theme_icon("flatpak-discover", "package-x-generic"),
                                          "Let Flatpak apps use the mounts…",
                                          self.flatpak_access)
        # Hidden without Flatpak (FreeBSD has none); checked again each time the menu opens
        self.act_flatpak.setVisible(self.backend.flatpak_installed())
        more.aboutToShow.connect(
            lambda: self.act_flatpak.setVisible(self.backend.flatpak_installed()))
        self.act_adopt = more.addAction(theme_icon("go-next"),
                                        "Move outside mounts in…", self.adopt)
        more.addSeparator()
        more.addAction(theme_icon("preferences-system", "preferences-other"), "Preferences…",
                       self.preferences)
        more.addAction(theme_icon("help-about"), f"About {APP_NAME}", self.about)
        more_button = QToolButton()
        more_button.setText("More")
        more_button.setIcon(theme_icon("application-menu", "open-menu"))
        more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more_button.setMenu(more)
        bar.addWidget(more_button)

        # Banner for root-only files
        self.banner = QFrame()
        self.banner.setStyleSheet("QFrame { background: #fff3cd; color: #5c4400; "
                                  "border-radius: 4px; }")
        bl = QHBoxLayout(self.banner)
        self.banner_text = QLabel(
            "The connection settings were changed by the terminal installer and are now "
            "readable by root only.")
        self.banner_text.setWordWrap(True)
        unlock = QPushButton("Unlock")
        unlock.clicked.connect(self.unlock)
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(unlock)
        self.banner.hide()

        # Banner for the NAS installer's mounts, until they're moved in
        self.nas_banner = QFrame()
        self.nas_banner.setStyleSheet("QFrame { background: #e3f2fd; color: #0d3c61; "
                                      "border-radius: 4px; }")
        nl = QHBoxLayout(self.nas_banner)
        self.nas_text = QLabel()
        self.nas_text.setWordWrap(True)
        move_in = QPushButton("Move them in…")
        move_in.clicked.connect(self.adopt)
        nl.addWidget(self.nas_text, 1)
        nl.addWidget(move_in)
        self.nas_banner.hide()

        # Left: connections
        self.conn_list = QListWidget()
        self.conn_list.currentRowChanged.connect(self.show_connection)
        self.conn_list.itemDoubleClicked.connect(lambda _i: self.edit_connection())
        self.conn_list.setMinimumWidth(200)
        self.conn_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.conn_list.customContextMenuRequested.connect(self._connection_menu)

        # Right: one connection
        self.header = QLabel()
        self.header.setTextFormat(Qt.TextFormat.RichText)
        # Long lines (NFS options, Drive settings) wrap instead of widening the window
        self.header.setWordWrap(True)
        self.header.setMinimumWidth(1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Local folder", "Remote folder", "Options", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.doubleClicked.connect(lambda _i: self.edit_mount())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._mount_menu)

        def button(text, icon, slot):
            b = QPushButton(theme_icon(icon), text)
            b.clicked.connect(slot)
            return b

        self.btn_add = button("Add mount…", "list-add", self.add_mount)
        self.btn_edit = button("Edit mount…", "document-edit", self.edit_mount)
        self.btn_clone = button("Clone mount…", "edit-copy", self.clone_mount)
        self.btn_clone.setToolTip("A new mount that starts as a copy of the selected one, "
                                  "to change into another folder")
        self.btn_remove = button("Remove mount", "list-remove", self.remove_mount)
        self.btn_disable = button("Disable mount", "media-playback-pause", self.disable_mount)
        self.btn_start = button("Mount now", "media-playback-start", lambda: self.toggle(True))
        self.btn_stop = button("Unmount", "media-eject", lambda: self.toggle(False))
        self.btn_log = button("Show log", "view-list-text", self.show_log)
        row = QHBoxLayout()
        for b in (self.btn_add, self.btn_edit, self.btn_clone, self.btn_remove,
                  self.btn_disable):
            row.addWidget(b)
        row.addStretch()
        for b in (self.btn_start, self.btn_stop, self.btn_log):
            row.addWidget(b)

        self.pending = QLabel()
        self.btn_discard = button("Discard changes", "edit-undo", self.discard)
        self.btn_apply = button("Apply changes", "dialog-ok-apply", self.apply)
        self.btn_apply.setDefault(True)
        apply_row = QHBoxLayout()
        apply_row.addWidget(self.pending, 1)
        apply_row.addWidget(self.btn_discard)
        apply_row.addWidget(self.btn_apply)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.addWidget(self.header)
        rl.addWidget(self.table, 1)
        rl.addLayout(row)
        rl.addLayout(apply_row)

        self.empty = QLabel("No connections yet.\n\nClick “New connection” to set one up.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.right_stack = QWidget()
        sl = QVBoxLayout(self.right_stack)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(right)
        sl.addWidget(self.empty)
        self.right_panel = right

        split = QSplitter()
        split.addWidget(self.conn_list)
        split.addWidget(self.right_stack)
        split.setStretchFactor(1, 1)
        split.setSizes([220, 760])

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.addWidget(self.banner)
        cl.addWidget(self.nas_banner)
        cl.addWidget(split, 1)
        self.setCentralWidget(central)
        self.statusBar()
        self.resize(1040, 560)

    # ---------------------------------------------------------- state
    def current(self) -> Connection | None:
        row = self.conn_list.currentRow()
        return self.connections[row] if 0 <= row < len(self.connections) else None

    def selected_mount(self) -> Mount | None:
        conn = self.current()
        rows = self.table.selectionModel().selectedRows() if conn else []
        if not rows:
            return None
        mounts = self.desired.get(conn.name, [])
        r = rows[0].row()
        return mounts[r] if r < len(mounts) else None

    def reload(self, select: str | None = None):
        keep = select or (self.current().name if self.current() else None)
        try:
            conns = self.backend.load()
            self.banner.hide()
            self.backend.sync_search()      # KDE's own settings page can drop entries
        except c.StateLocked:
            self.banner.show()
            conns = []
        pending = {n: m for n, m in self.desired.items() if m != self.saved.get(n)}
        self.connections = conns
        self.saved = {x.name: list(x.mounts) for x in conns}
        self.desired = {x.name: list(pending.get(x.name, x.mounts)) for x in conns}
        self.conn_list.blockSignals(True)
        self.conn_list.clear()
        for x in conns:
            item = QListWidgetItem(kind_icon(x.kind), f"{x.name}\n{x.describe()}")
            self.conn_list.addItem(item)
        self.conn_list.blockSignals(False)
        names = [x.name for x in conns]
        self.conn_list.setCurrentRow(names.index(keep) if keep in names else (0 if conns else -1))
        legacy = c.legacy_remotes(self.backend.paths)
        nfs = self.outside_nfs()
        self.nas_banner.setVisible(bool(legacy or nfs))
        self.act_adopt.setVisible(bool(legacy or nfs))
        texts = []
        if legacy:
            texts.append("The NAS installer's mounts (" + ", ".join(
                f"{n}: {len(ms)} mounts" for n, ms in legacy.items())
                + ") aren't in Saddle Up yet.")
        for host, group in nfs.items():
            texts.append(f"{len(group['mounts'])} NFS shares from {host} were set up "
                         "outside Saddle Up.")
        if texts:
            self.nas_text.setText(" ".join(texts) + " Move them in to change them here.")
        self.show_connection()
        self.refresh_status()

    def show_connection(self, *_):
        conn = self.current()
        self.right_panel.setVisible(conn is not None)
        self.empty.setVisible(conn is None)
        self.act_edit.setEnabled(conn is not None)
        self.act_remove_conn.setEnabled(conn is not None)
        self.act_test.setEnabled(conn is not None)
        self._update_disable_action()
        if not conn:
            return
        mode = ("always on: mounted at startup, reconnects by itself"
                if self.backend.mode() == "service"
                else self.idle_text(conn))
        if conn.is_nfs:
            starts = {m.startup for m in self.desired.get(conn.name, [])}
            when = ("at startup" if starts == {True} else "at startup or when opened"
                    if True in starts else "when opened")
            who = "Linux"
            if not c.has_startup(self.backend.mode(), conn.kind):
                who, when = "FreeBSD", "at startup"
            mode = (f"mounted by {who} {when}, stays mounted while {conn.host} can be "
                    "reached; options "
                    # A space after each comma, so the option list can wrap too
                    + ", ".join((conn.details.get("options") or c.NFS_DEFAULT_OPTS).split(",")))
        extra = ("<br><i>These mounts were made by an earlier installer. Applying any change "
                 "moves them into this app's list.</i>" if conn.imported else "")
        if conn.is_drive:
            mode += {"office": "; Google Docs as Office files",
                     "hide": "; Google Docs hidden"}.get(conn.docs,
                                                         "; Google Docs open in the browser")
        if c.connection_disabled(self.desired.get(conn.name, [])):
            mode = "disabled: nothing is mounted until you enable the connection"
        usage = self.usage_text(conn)
        self.header.setText(f"<b style='font-size:14pt'>{conn.name}</b>&nbsp;&nbsp;"
                            f"{conn.describe()}<br>"
                            f"<span style='color:gray'>{mode}</span>"
                            + (f"<br><span style='color:gray'>{usage}</span>" if usage else "")
                            + extra)
        self._fill_table()
        self.load_usage(conn)

    def idle_text(self, conn: Connection) -> str:
        """What the header says about when mounts are made and unmounted."""
        mounts = self.desired.get(conn.name, [])
        idles = {m.idle for m in mounts}
        startups = {m.startup for m in mounts}
        if len(idles) > 1 or len(startups) > 1:  # differs per mount: the Options column says it
            return ("mounts at startup or when opened" if True in startups
                    else "mounts when opened" + (", unmounts when idle"
                                                 if any(idles) else ""))
        minutes = idles.pop() if idles else c.IDLE_NEW
        startup = startups.pop() if startups else c.startup_default(minutes)
        when = "mounts at startup" if startup else "mounts when opened"
        return (f"{when}, unmounts after {minutes} idle minutes" if minutes
                else f"{when} and stays mounted")

    # ---------------------------------------------------------- storage use
    def usage_text(self, conn: Connection) -> str:
        _when, about = self.usage.get(conn.name, (0, None))
        if not about:
            return ""
        used, free, total = about.get("used"), about.get("free"), about.get("total")
        parts = []
        if used is not None:
            parts.append(f"{human_size(used)} used" + (f" of {human_size(total)}"
                                                       if total else ""))
        if free is not None:
            parts.append(f"{human_size(free)} free")
        return "Storage: " + ", ".join(parts) if parts else ""

    def load_usage(self, conn: Connection):
        """Ask the storage how full it is, at most every 5 minutes per connection."""
        when, _about = self.usage.get(conn.name, (0, None))
        if time.monotonic() - when < 300 or (conn.is_ssh and not conn.mounts) \
                or c.connection_disabled(conn.mounts):
            return
        self.usage[conn.name] = (time.monotonic(), None)
        name = conn.name

        def done(about):
            self.usage[name] = (time.monotonic(), about)
            if about and self.current() and self.current().name == name:
                self.show_connection()

        self.jobs.run(lambda: self.backend.about(conn), done, on_error=lambda _e: None)

    # ---------------------------------------------------------- test
    def test_connection(self):
        conn = self.current()
        if not conn:
            return

        def done(result):
            lines = []
            if result.get("works"):
                lines.append(f"✓ '{conn.name}' connects ({conn.describe()}).")
            else:
                lines.append(f"✗ '{conn.name}' can't connect.")
                if result.get("error"):
                    lines.append("    " + result["error"])
            for f in result.get("folders", []):
                if f["ok"] is None:
                    lines.append(f"–  {f['dir']}  ←  {f['remote']}  (not checked)")
                elif f["ok"]:
                    lines.append(f"✓  {f['dir']}  ←  {f['remote']}")
                else:
                    lines.append(f"✗  {f['dir']}  ←  {f['remote']}: "
                                 f"{f.get('error') or 'can’t be read'}")
            if not result.get("folders"):
                lines.append("(No mounts yet.)")
            TextDialog(self, f"Test: {conn.name}", "\n".join(lines)).exec()

        self.jobs.run(lambda: self.backend.test(conn.name), done,
                      busy=f"Testing '{conn.name}' (asks for your password)…")

    def _fill_table(self):
        conn = self.current()
        mounts = self.desired.get(conn.name, []) if conn else []
        selected = self.selected_mount()
        self.table.setRowCount(len(mounts))
        saved_dirs = {m.dir for m in self.saved.get(conn.name, [])} if conn else set()
        on_demand = bool(conn and not conn.is_nfs and self.backend.mode() == "automount")
        search = self.backend.search_state()
        for r, m in enumerate(mounts):
            opts = ", ".join(filter(None, ["read-only" if m.read_only else "read/write"] + (
                [] if conn.is_nfs else [f"refresh {m.refresh}", f"cache {m.cache}"]) + [
                                           c.idle_note(m) if on_demand else
                                           c.startup_note(m) if conn.is_nfs and c.has_startup(
                                               self.backend.mode(), conn.kind) else "",
                                           "encrypted" if m.crypt else "",
                                           "hides encrypted" if m.hide_crypt else "",
                                           "not in file search" if filesearch.is_out(
                                               search, conn.name, m.dir) else ""]))
            status = self.statuses.get(m.dir)
            if m.dir not in saved_dirs or m not in self.saved.get(conn.name, []):
                state, text = "not-applied", ("Not applied yet" if m.active
                                              else "Disabled (not applied yet)")
            elif not m.active:
                state, text = "disabled", "Disabled"
            elif status is not None:
                state, text = status.state, status.text
            else:
                state, text = "off", "…"
            cells = [m.dir, m.remote, opts, "● " + text]
            for col, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if col == 3:
                    item.setForeground(QColor(status_colour(state)))
                elif not m.active:
                    item.setForeground(QColor(status_colour("disabled")))
                self.table.setItem(r, col, item)
            if selected and m.dir == selected.dir:
                self.table.selectRow(r)
        self._mark_connections()
        self._update_disable_action()
        self._update_buttons()

    def _update_disable_action(self):
        """The toolbar's (and right-click menu's) Disable/Enable connection."""
        conn = self.current()
        mounts = self.desired.get(conn.name, []) if conn else []
        off = c.connection_disabled(mounts)
        self.act_disable_conn.setEnabled(bool(mounts))
        self.act_disable_conn.setText("Enable connection" if off else "Disable connection")
        self.act_disable_conn.setIcon(
            theme_icon("media-playback-start" if off else "media-playback-pause"))
        self.act_disable_conn.setToolTip(
            "Turn this connection's mounts back on, with the settings they had" if off else
            "Turn off all of this connection's mounts, keeping it and its settings")

    def _mark_connections(self):
        """Disabled connections are grey in the list and say so."""
        for row, x in enumerate(self.connections):
            item = self.conn_list.item(row)
            if item is None:
                continue
            off = c.connection_disabled(self.desired.get(x.name, []))
            item.setText(f"{x.name}{' (disabled)' if off else ''}\n{x.describe()}")
            item.setData(Qt.ItemDataRole.ForegroundRole,
                         QColor(status_colour("disabled")) if off else None)

    def _update_buttons(self):
        conn = self.current()
        m = self.selected_mount()
        applied = bool(conn and m and m in self.saved.get(conn.name, []))
        status = self.statuses.get(m.dir) if m else None
        self.btn_remove.setEnabled(m is not None)
        self.btn_edit.setEnabled(m is not None)
        self.btn_clone.setEnabled(m is not None)
        # With the whole connection disabled, enabling one of its mounts does nothing
        self.btn_disable.setEnabled(m is not None and not m.server_disabled)
        self.btn_disable.setText("Enable mount" if m and m.disabled else "Disable mount")
        self.btn_disable.setToolTip(
            "The whole connection is disabled: press Enable connection above"
            if m and m.server_disabled else
            "Mount it again, with the settings it had" if m and m.disabled else
            "Keep this mount and its settings, but don't mount it until you enable it")
        self.btn_start.setEnabled(applied and m.active and getattr(status, "state", "") != "mounted")
        self.btn_stop.setEnabled(applied and m.active and getattr(status, "state", "") in ("mounted", "connecting"))
        self.btn_log.setEnabled(applied)
        changed = [n for n in self.desired if self.desired[n] != self.saved.get(n)]
        here = bool(conn and conn.name in changed)
        self.btn_apply.setEnabled(here)
        self.btn_discard.setEnabled(here)
        if here:
            self.pending.setText("<b>Unsaved changes</b>: click Apply to set them up "
                                 "(asks for your password).")
        elif changed:
            self.pending.setText("Unsaved changes on: " + ", ".join(changed))
        else:
            self.pending.setText("")

    def refresh_status(self):
        dirs = [m for x in self.connections for m in self.saved.get(x.name, [])]

        def work():
            return {m.dir: self.backend.status(m) for m in dirs}

        def done(result):
            self.statuses = result
            if self.current():
                self._fill_table()

        self.jobs.run(work, done, on_error=lambda _e: None)

    # ---------------------------------------------------------- connections
    def new_connection(self, prefill: Connection | None = None,
                       then: Callable[[str], None] | None = None):
        dlg = ConnectionDialog(self, None, self.backend.user, {x.name for x in self.connections},
                               self.backend, prefill=prefill)
        if dlg.exec():
            self._save_mount_base(dlg.name.text().strip(), dlg)
            self._save_conn_search(dlg.name.text().strip(), dlg)
            self._setup_from(dlg, new=True, then=then)
        elif then:
            then("")                                   # skipped: go on with the next one

    def edit_connection(self):
        conn = self.current()
        if not conn:
            return
        others = {x.name for x in self.connections if x.name != conn.name}
        dlg = ConnectionDialog(self, conn, self.backend.user, others, self.backend)
        if not dlg.exec():
            return
        new_name = dlg.name.text().strip()
        if new_name == conn.name:
            self._save_mount_base(conn.name, dlg)
            if dlg.search_choice() is not None:
                self._save_conn_search(conn.name, dlg)
                if not dlg.changed_besides_name(conn):
                    return                  # nothing for the helper: no password to ask
            self._setup_from(dlg, new=False)
            return
        other_changes = dlg.changed_besides_name(conn)
        if self.desired.get(conn.name) != self.saved.get(conn.name):
            show_error(self, "This connection has mount changes that aren't applied yet. "
                       "Apply or discard them, then rename it.", "Rename")
            return

        def done(result):
            self.backend.rename_connection_base(conn.name, new_name)
            self._save_mount_base(new_name, dlg)
            self.usage.pop(conn.name, None)
            self.desired.pop(conn.name, None)
            self.saved.pop(conn.name, None)
            self.reload(select=new_name)
            self._save_conn_search(new_name, dlg)
            if result.get("busy"):
                QMessageBox.information(
                    self, "Renamed", "These were in use and switch over once they're "
                    "unmounted:\n" + "\n".join(result["busy"]))
            # Then save any other changes from the dialog, as for an ordinary edit
            if other_changes:
                self._setup_from(dlg, new=False)
            else:
                self.statusBar().showMessage(f"Renamed to '{new_name}'.", 5000)

        self.jobs.run(lambda: self.backend.rename(conn.name, new_name), done,
                      busy=f"Renaming '{conn.name}' to '{new_name}' (asks for your password)…")

    def _save_mount_base(self, name: str, dlg: ConnectionDialog):
        try:
            self.backend.set_connection_base(name, dlg.mount_base_value())
        except (c.ValidationError, OSError) as e:
            show_error(self, e, "Mount folder")

    def _setup_from(self, dlg: ConnectionDialog, new: bool,
                    then: Callable[[str], None] | None = None):
        kind = dlg.kind_key()
        if kind == "drive":
            self.setup_drive(dlg.drive_values(), new=new, then=then)
        elif kind in c.STORAGE_TYPES:
            self.setup_remote(dlg.remote_values(), new=new, then=then)
        else:
            self.setup_connection(*dlg.values(), new=new, then=then)

    def _ready(self, name: str, new: bool, then: Callable[[str], None] | None):
        """After a connection is saved: add a mount (new), or restart its mounts with the
        changed settings (edit)."""
        self.reload(select=name)
        self.statusBar().showMessage(f"'{name}' is ready.", 5000)
        if then:
            then(name)
        elif new:
            self.add_mount()
        elif self.saved.get(name):
            mounts = list(self.saved[name])
            self.jobs.run(lambda: self.backend.apply(name, mounts),
                          lambda r: self.applied(name, mounts, r),
                          busy="Updating the mounts (asks for your password)…")

    def setup_drive(self, v: dict, new: bool, then: Callable[[str], None] | None = None):
        """Save the Drive connection (root copy via the helper, plus the app's copy)."""
        b, name = self.backend, v["name"]

        def done(result):
            if result.get("signed_in") is False:
                self.reload(select=name)
                show_error(self, "The connection was saved, but Google didn't accept the "
                           "sign-in. Use Edit → Sign in again.", "Google sign-in")
                if then:
                    then(name)
                return
            self._ready(name, new, then)

        self.jobs.run(lambda: b.prepare_drive(name, v["client_id"], v["secret"], v["token"],
                                              v["source"], v["team_drive"], v["source_name"],
                                              v["docs"]),
                      done, busy="Saving the connection (asks for your password)…")

    def setup_remote(self, v: dict, new: bool, then: Callable[[str], None] | None = None):
        """SMB, WebDAV, OneDrive, Dropbox, S3 or B2."""
        b, name = self.backend, v["name"]
        label = c.KIND_LABELS[v["kind"]]

        def save():
            if v["kind"] != "nfs" and not b.rclone_installed():
                b.ensure_deps()                # the helper needs rclone to store passwords
            return b.prepare_remote(name, v["kind"], v["values"], v["token"])

        def done(result):
            if result.get("nfs_utils") is False:
                show_error(self, "This computer has no NFS tools (mount.nfs). Install the "
                           f"{c.nfs_package()} package, then Apply.", "NFS")
            if result.get("signed_in") is False and v["kind"] == "nfs":
                self.reload(select=name)
                show_error(self, f"The connection was saved, but nothing answers on "
                           f"{v['values'].get('host', '')} port 2049 (NFS) right now. Its "
                           "mounts start once the server can be reached.", "Server not found")
                if then:
                    then(name)
                return
            if result.get("signed_in") is False:
                self.reload(select=name)
                show_error(self, f"The connection was saved, but {label} didn't accept it. "
                           "Check the address, user name and password (or sign in again) "
                           "with Edit.", "Couldn't connect")
                if then:
                    then(name)
                return
            self._ready(name, new, then)

        self.jobs.run(save, done, busy="Saving the connection (asks for your password)…")

    def setup_connection(self, name: str, host: str, port: int, user: str, new: bool,
                         then: Callable[[str], None] | None = None):
        """Reachability → host key → rclone → helper prepare → key on the remote."""
        b = self.backend

        def step_reach():
            self.jobs.run(lambda: b.reachable(host, port), step_hostkey_lookup,
                          busy=f"Checking {host}:{port}…")

        def step_hostkey_lookup(ok):
            if not ok:
                show_error(self, f"Can't reach {host} on port {port} from here. "
                                 "Check the address and the firewall.", "Not reachable")
                return
            self.jobs.run(lambda: b.known_host_lines(host, port), step_hostkey_check)

        def step_hostkey_check(lines):
            if lines:
                step_deps(lines)
                return
            self.jobs.run(lambda: (lambda l: (l, b.fingerprints(l)))(b.keyscan(host, port)),
                          lambda r: confirm_fingerprints(*r), busy="Fetching the host key…")

        def confirm_fingerprints(lines, prints):
            text = (f"You haven't connected to {b.hostspec(host, port)} before. Its host key "
                    "fingerprints are:\n\n" + "\n".join(prints) + "\n\nCheck they match the "
                    "remote machine (run 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub' "
                    "there). Trust this machine?")
            answer = QMessageBox.question(self, "New host key", text,
                                          QMessageBox.StandardButton.Yes
                                          | QMessageBox.StandardButton.No,
                                          QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                step_deps(lines)

        def step_deps(lines):
            if b.rclone_installed():
                step_prepare(lines)
                return
            answer = QMessageBox.question(
                self, "Install rclone?", "rclone isn't installed yet. Install rclone and "
                "fuse3 now? (asks for your password)")
            if answer == QMessageBox.StandardButton.Yes:
                self.jobs.run(b.ensure_deps, lambda _r: step_prepare(lines),
                              busy="Installing rclone…")

        def step_prepare(lines):
            self.jobs.run(lambda: b.prepare(name, host, port, user, lines), step_key,
                          busy="Saving the connection (asks for your password)…")

        def step_key(result):
            conn = Connection(name, host, port, user)
            self.jobs.run(lambda: b.install_pubkey(conn, result["pubkey"]),
                          lambda _r: finished(result), lambda e: key_failed(e, result),
                          busy=f"Adding the key on {host}…")

        def key_failed(err, result):
            self.reload(select=name)
            if then:
                then(name)
            dlg = TextDialog(self, "Add the key yourself",
                             f"The key couldn't be added automatically:\n{err}\n\n"
                             "Once your own SSH login works, Edit → Save and connect adds "
                             "the connection's key (key 2) for you.\n\nOr add key 2 by hand: "
                             f"put this line in {user}@{host}:~/.ssh/authorized_keys, then "
                             f"use Test:\n\n{result['pubkey']}\n",
                             copy=result["pubkey"], copy_label="Copy key")
            dlg.exec()

        def finished(_result):
            # Edits rewrite the units and dispatcher so they use the new address/port
            self._ready(name, new, then)

        step_reach()

    def remove_connection(self):
        conn = self.current()
        if not conn:
            return
        saved = self.saved.get(conn.name, [])
        publine = self.backend.local_pubkey(conn.name)
        checks = []
        if publine and conn.host:
            checks.append((f"Also remove its key from {conn.user}@{conn.host}", True))
        removable, kept = self.backend.cleanup_plan([m.dir for m in saved], exclude=conn.name)
        folder_checks, note = folders_check(removable, kept)
        answers = ask_with_checks(
            self, "Remove connection",
            f"Remove '{conn.name}' and unmount its {len(saved)} mount(s)? Their empty "
            "mount folders are deleted too. Files on the remote aren't touched.",
            checks + folder_checks, note, yes="Remove")
        if answers is None:
            return
        drop_key = bool(checks) and answers[0]
        clean = bool(folder_checks) and answers[-1]
        key_error: list[str] = []

        def work():
            if drop_key:
                try:
                    self.backend.remove_pubkey(conn, publine)
                except BackendError as e:
                    key_error.append(str(e))
            return self.backend.remove_connection(conn.name, clean=clean)

        def done(result):
            self.desired.pop(conn.name, None)
            self.backend.set_connection_base(conn.name, None)
            self.reload()
            if left_dirs_text(result):
                show_error(self, left_dirs_text(result), "Removed, with a leftover")
            pub = result.get("pubkey")
            if conn.kind in REVOKE_PAGES:
                QMessageBox.information(
                    self, "Removed", f"'{conn.name}' and its saved sign-in were removed "
                    f"from this computer.\n\nTo also revoke its access on {conn.type_label}'s "
                    f"side, open {REVOKE_PAGES[conn.kind]}")
            elif not conn.is_ssh:
                self.statusBar().showMessage(f"'{conn.name}' and its saved password were "
                                             "removed from this computer.", 5000)
            elif drop_key and not key_error:
                self.statusBar().showMessage(f"'{conn.name}' and its key on {conn.host} "
                                             "were removed.", 5000)
            elif pub:
                why = (f"The key couldn't be removed automatically:\n{key_error[0]}\n\n"
                       if key_error else "")
                TextDialog(self, "Removed", f"'{conn.name}' was removed.\n\n{why}You can "
                           f"delete its key from {conn.user}@{conn.host}:~/.ssh/authorized_keys:"
                           f"\n\n{pub}\n", copy=pub, copy_label="Copy key").exec()

        self.jobs.run(work, done, busy="Removing (asks for your password)…")

    def unlock(self):
        self.jobs.run(self.backend.fix_permissions, lambda _r: self.reload(),
                      busy="Unlocking (asks for your password)…")

    def preferences(self):
        dlg = PreferencesDialog(self, self.backend)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.statusBar().showMessage(
                f"New mounts now go in {self.backend.mount_base()} by default.", 8000)

    def about(self):
        QMessageBox.about(
            self, f"About {APP_NAME}",
            f"<h3>{APP_NAME}</h3><p>{APP_SUBTITLE.capitalize()}</p>"
            f"<p>Version <b>{c.app_version()}</b></p>"
            "<p><a href='https://github.com/bizeemark/saddle-up'>"
            "github.com/bizeemark/saddle-up</a></p>"
            "<p>BSD 3-Clause License</p>")

    # ---------------------------------------------------------- export / import
    def export_connections(self):
        if not self.connections:
            show_error(self, "There are no connections to export yet.", "Export")
            return
        default = os.path.join(os.path.expanduser("~"),
                               f"saddle-up-{socket.gethostname().split('.')[0]}.json")
        path, _ = QFileDialog.getSaveFileName(self, "Export connections", default,
                                              "Saddle Up exports (*.json)")
        if not path:
            return
        conns = [Connection(**{**x.__dict__, "mounts": list(self.saved.get(x.name, []))})
                 for x in self.connections]
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.backend.export_data(conns), f, indent=2)
                f.write("\n")
        except OSError as e:
            show_error(self, e, "Export")
            return
        QMessageBox.information(
            self, "Exported", f"Saved {len(conns)} connection(s) to {path}.\n\nKeys, "
            "passwords and sign-ins aren't in the file: importing on another computer makes "
            "a new key for each SSH connection and asks for the passwords and sign-ins again.")

    def import_connections(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import connections",
                                              os.path.expanduser("~"),
                                              "Saddle Up exports (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                conns = self.backend.import_data(json.load(f))
        except (OSError, json.JSONDecodeError, BackendError) as e:
            show_error(self, e, "Import")
            return
        self.import_from(conns)

    def import_from(self, conns: list[Connection]):
        here = {x.name for x in self.connections}
        dlg = QDialog(self)
        dlg.setWindowTitle("Import connections")
        items = QListWidget()
        for conn in conns:
            item = QListWidgetItem(kind_icon(conn.kind),
                                   f"{conn.name}  ·  {conn.describe()}  ·  "
                                   f"{len(conn.mounts)} mount(s)"
                                   + ("  (already here)" if conn.name in here else ""))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked if conn.name in here
                               else Qt.CheckState.Checked)
            items.addItem(item)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Set them up")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("Each one opens in the connection window, so you can check "
                                "it and add its password or sign-in. Its mounts are then "
                                "listed for you to apply."))
        layout.addWidget(items)
        layout.addWidget(buttons)
        dlg.resize(620, 360)
        if not dlg.exec():
            return
        queue = [conn for i, conn in enumerate(conns)
                 if items.item(i).checkState() == Qt.CheckState.Checked]
        done: list[str] = []

        def next_one(name: str = ""):
            if name:
                done.append(name)
                src = current_src[0]
                self.desired[name] = [m for m in src.mounts
                                      if not self.taken_reason_any(m.dir)]
                self.reload(select=name)
            if not queue:
                if done:
                    QMessageBox.information(
                        self, "Imported", "Set up: " + ", ".join(done) + ".\n\nTheir mounts "
                        "are listed but not applied yet. Check each one and click Apply "
                        "changes.")
                return
            current_src[0] = queue.pop(0)
            self.new_connection(prefill=current_src[0], then=next_one)

        current_src: list[Connection] = [conns[0]]
        next_one()

    def taken_reason_any(self, path: str) -> str | None:
        for x in self.connections:
            if any(m.dir == path for m in self.desired.get(x.name, [])):
                return x.name
        return None

    # ---------------------------------------------------------- backups
    def backups(self):
        BackupDialog(self, self.backend, self.saved, self.connections).exec()

    def restore_backup(self):
        settings = self.backend.backup_settings() or {}
        start = settings.get("dir") if os.path.isdir(settings.get("dir", "")) \
            else os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, "Restore from backup", start,
                                              "Saddle Up backups (*.json)")
        if not path:
            return
        try:
            data = bk.read_file(path)
            conns = self.backend.import_data(data)
        except (OSError, json.JSONDecodeError, c.ValidationError, BackendError) as e:
            show_error(self, e, "Restore")
            return
        if not bk.has_secrets(data):
            QMessageBox.information(
                self, "Restore", "This backup has no keys, passwords or sign-ins in it, so "
                "each connection is set up again like an import: you'll be asked for "
                "passwords and sign-ins, and SSH connections get a new key.")
            self.import_from(conns)
            return
        if bk.locked(data):
            self._unlock_backup(data, conns)
            return
        self._restore_unlocked(data, conns)

    def _unlock_backup(self, data: dict, conns: list[Connection], problem: str = ""):
        passcode = ask_backup_passcode(self, data, problem)
        if passcode is None:
            return
        if passcode == "":
            self.import_from(conns)
            return

        def failed(err):
            if isinstance(err, vault.WrongPasscode):
                self._unlock_backup(data, conns, str(err) + " Try again.")
            else:
                show_error(self, err, "Restore")

        self.jobs.run(lambda: self.backend.unlock_backup(data, passcode),
                      lambda unlocked: self._restore_unlocked(unlocked, conns), failed,
                      busy="Unlocking the backup…")

    def _restore_unlocked(self, data: dict, conns: list[Connection]):
        here = {x.name for x in self.connections}
        dlg = QDialog(self)
        dlg.setWindowTitle("Restore from backup")
        items = QListWidget()
        for conn in conns:
            item = QListWidgetItem(kind_icon(conn.kind),
                                   f"{conn.name}  ·  {conn.describe()}  ·  "
                                   f"{len(conn.mounts)} mount(s)"
                                   + ("  (already here: skipped)" if conn.name in here else ""))
            if conn.name in here:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
            items.addItem(item)
        when = str(data.get("created", "")).replace("T", " ")[:16]
        intro = QLabel(f"Backup of {data.get('from', '?')} from {when}, with keys, passwords "
                       "and sign-ins. The ticked connections come back exactly as they "
                       "were, and their mounts are set up again. SSH connections reuse "
                       "their old key, so the remote must still accept it.")
        intro.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Restore")
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout = QVBoxLayout(dlg)
        layout.addWidget(intro)
        layout.addWidget(items)
        layout.addWidget(buttons)
        dlg.resize(640, 380)
        if not dlg.exec():
            return
        names = [conn.name for i, conn in enumerate(conns)
                 if conn.name not in here and items.item(i).checkState() == Qt.CheckState.Checked]
        if not names:
            return

        def done(result):
            self.reload()
            lines = []
            if result.get("restored"):
                lines.append("Restored: " + ", ".join(result["restored"]) + ".")
            for name, why in (result.get("skipped") or {}).items():
                lines.append(f"Skipped {name}: {why}.")
            for name, why in (result.get("mount_problems") or {}).items():
                lines.append(f"{name}: {why}")
            QMessageBox.information(self, "Restore", "\n".join(lines) or "Nothing restored.")

        self.jobs.run(lambda: self.backend.restore(data, names), done,
                      busy="Restoring (asks for your password)…")

    # ---------------------------------------------------------- Flatpak
    def flatpak_access(self):
        b = self.backend
        if not b.flatpak_installed():
            show_error(self, "Flatpak isn't installed on this computer.", "Flatpak")
            return
        dirs = b.flatpak_dirs(self.connections)
        granted = set(b.flatpak_granted())
        missing = [d for d in dirs if d not in granted]
        box = QMessageBox(self)
        box.setWindowTitle("Flatpak apps")
        box.setIcon(QMessageBox.Icon.Question)
        listing = "\n".join(f"    {d}  {'✓' if d in granted else ''}" for d in dirs)
        if missing:
            box.setText("Flatpak apps can't see the mounts "
                        "unless they're allowed to. Allow every Flatpak app of yours to use "
                        f"these folders?\n\n{listing}\n\nThis runs "
                        "'flatpak override --user --filesystem=…'. Restart open Flatpak apps "
                        "afterwards.")
            allow = box.addButton("Allow", QMessageBox.ButtonRole.AcceptRole)
        else:
            box.setText(f"Flatpak apps can already use the mounts:\n\n{listing}")
            allow = None
        revoke = (box.addButton("Take it back", QMessageBox.ButtonRole.DestructiveRole)
                  if granted & set(dirs) else None)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        clicked = box.clickedButton()
        try:
            if allow is not None and clicked is allow:
                b.flatpak_grant(missing)
                self.statusBar().showMessage("Flatpak apps can now use the mounts (restart "
                                             "open ones).", 8000)
            elif revoke is not None and clicked is revoke:
                b.flatpak_revoke(dirs)
                self.statusBar().showMessage("Flatpak apps can no longer use the mounts.", 8000)
        except (BackendError, OSError) as e:
            show_error(self, e, "Flatpak")

    # ---------------------------------------------------------- NAS installer mounts
    def outside_nfs(self) -> dict:
        """NFS units Saddle Up didn't write, minus folders a connection already lists."""
        owned = {m.dir for x in self.connections for m in x.mounts}
        out = {}
        for host, group in c.legacy_nfs(self.backend.paths).items():
            mounts = [m for m in group["mounts"] if m.dir not in owned]
            if mounts:
                out[host] = {**group, "mounts": mounts}
        return out

    def adopt(self):
        legacy = c.legacy_remotes(self.backend.paths)
        if not legacy:
            nfs = self.outside_nfs()
            if nfs:
                self.adopt_nfs(*next(iter(nfs.items())))
            return
        listing = "\n".join(f"    {name}: {len(ms)} mounts" for name, ms in legacy.items())
        answer = QMessageBox.question(
            self, "Move the NAS installer's mounts in?",
            "These mounts were made by the NAS installer:\n\n" + listing + "\n\nMove them "
            "into Saddle Up, so you can change them here? Each becomes an ordinary "
            "connection with its own settings files; the same SSH key is kept, so the NAS "
            "needs no change. The mounts restart once (asks for your password).")
        if answer != QMessageBox.StandardButton.Yes:
            return

        def done(result):
            self.reload(select=(result.get("adopted") or [None])[0])
            msg = (f"Moved in: {', '.join(result.get('adopted', []))} "
                   f"({result.get('mounts', 0)} mounts).")
            if result.get("busy"):
                msg += ("\n\nThese were in use and keep the old settings until unmounted:\n"
                        + "\n".join(result["busy"]))
            QMessageBox.information(self, "Moved in", msg)

        self.jobs.run(self.backend.adopt_legacy, done,
                      busy="Moving the mounts in (asks for your password)…")

    def adopt_nfs(self, host: str, group: dict):
        taken = {x.name for x in self.connections}
        default = next(n for n in ["nfs"] + [f"nfs{i}" for i in range(2, 100)]
                       if n not in taken)
        listing = "\n".join(f"    {m.dir}  ←  {m.remote}" + ("  (read-only)" if m.read_only
                                                              else "")
                            for m in group["mounts"][:12])
        if len(group["mounts"]) > 12:
            listing += f"\n    … and {len(group['mounts']) - 12} more"
        dlg = QDialog(self)
        dlg.setWindowTitle("Move the NFS shares in?")
        lay = QVBoxLayout(dlg)
        text = QLabel(f"These NFS shares from <b>{host}</b> were set up outside Saddle Up:"
                      f"<pre>{listing}</pre>They become one NFS connection with the same "
                      f"folders and options:<br><tt>{group['options']}</tt><br><br>Saddle Up "
                      "rewrites their units and takes over the network check (the old "
                      "<tt>99-nfs-automount</tt> script goes once nothing else uses it). "
                      "Shares in use switch over once they're free.")
        text.setWordWrap(True)
        lay.addWidget(text)
        form = QFormLayout()
        name_edit = QLineEdit(default)
        form.addRow("Connection name:", name_edit)
        lay.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Move them in")
        lay.addWidget(buttons)

        def accept():
            try:
                c.validate_name(name_edit.text().strip())
            except c.ValidationError as e:
                show_error(dlg, e, "Name")
                return
            if name_edit.text().strip() in taken:
                show_error(dlg, "There's already a connection with that name.", "Name")
                return
            dlg.accept()

        buttons.accepted.connect(accept)
        buttons.rejected.connect(dlg.reject)
        self._nfs_dialog = dlg                      # for the smoke test
        if not dlg.exec():
            return
        name = name_edit.text().strip()

        def done(result):
            self.reload(select=name)
            msg = f"Moved in: {result.get('mounts', 0)} NFS shares as '{name}'."
            if result.get("busy"):
                msg += ("\n\nThese were in use and keep the old settings until unmounted:\n"
                        + "\n".join(result["busy"]))
            if result.get("key_ok") is False:
                msg += f"\n\n{host} doesn't answer right now; the shares mount once it does."
            QMessageBox.information(self, "Moved in", msg)

        self.jobs.run(lambda: self.backend.adopt_nfs(host, name), done,
                      busy="Moving the NFS shares in (asks for your password)…")

    # ---------------------------------------------------------- mounts
    def own_mount(self, conn: Connection, path: str) -> Mount | None:
        """The mount of this connection at path, which a new mount may replace."""
        return next((m for m in self.desired.get(conn.name, []) if m.dir == path), None)

    def taken_reason(self, conn: Connection, path: str) -> str | None:
        for x in self.connections:
            for m in self.desired.get(x.name, []):
                if m.dir == path:
                    return (f"it's already used by '{x.name}'. Remove that mount there "
                            "and apply first")
        own = {m.dir for m in self.saved.get(conn.name, [])}
        if path not in own and self.backend.mounts.in_use(path):
            return "another mount already uses it (maybe the NAS installer)"
        return None

    def add_mount(self):
        conn = self.current()
        if not conn:
            return
        dlg = AddMountDialog(self, self.backend, conn, lambda p: self.taken_reason(conn, p),
                             lambda p: self.own_mount(conn, p))
        if dlg.exec() and dlg.result_mount:
            mounts = self.desired.setdefault(conn.name, [])
            new = c.join_connection(dlg.result_mount, mounts)
            mounts[:] = [m for m in mounts if m.dir != new.dir] + [new]
            self._keep_secret(conn.name, new.dir, dlg.result_secret)
            self._fill_table()
            self._save_mount_search(dlg, new.dir)

    def _mount_menu(self, pos):
        if self.table.itemAt(pos) is None:
            return
        menu = QMenu(self)
        for b in (self.btn_edit, self.btn_clone, self.btn_disable, self.btn_remove, None,
                  self.btn_start, self.btn_stop, self.btn_log):
            if b is None:
                menu.addSeparator()
                continue
            act = menu.addAction(b.icon(), b.text(), b.click)
            act.setEnabled(b.isEnabled())
        if self._search_action(self.act_search_mount, self.selected_mount()):
            menu.addSeparator()
            menu.addAction(self.act_search_mount)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ---------------------------------------------------------- KDE's file search
    def _saved_connection(self) -> Connection | None:
        """The current connection as it's set up now, without changes not applied yet."""
        conn = self.current()
        return next((x for x in self.connections if conn and x.name == conn.name), None)

    def _search_action(self, act: QAction, mount: Mount | None = None) -> bool:
        """Tick the menu entry as things are now; False when it doesn't belong there."""
        conn = self._saved_connection()
        if not (conn and self.backend.search_available()):
            return False
        state = self.backend.search_state()
        if act is self.act_search_conn:
            dirs = [m.dir for m in conn.mounts]
            act.setChecked(bool(dirs) and all(filesearch.is_out(state, conn.name, d)
                                              for d in dirs))
            return bool(dirs)
        if mount is None or mount.dir not in {m.dir for m in conn.mounts}:
            return False                            # not applied yet
        act.setChecked(filesearch.is_out(state, conn.name, mount.dir))
        return True

    def search_connection(self, out: bool):
        self._set_search(None, out)

    def search_mount(self, out: bool):
        m = self.selected_mount()
        if m:
            self._set_search(m.dir, out)

    def _save_mount_search(self, dlg: AddMountDialog, mount_dir: str):
        """The mount dialog's choice, when it isn't how things are already."""
        out = dlg.search_out.isChecked()
        if dlg.has_search and out != filesearch.is_out(self.backend.search_state(),
                                                       dlg.conn.name, mount_dir):
            self._set_search(mount_dir, out)

    def _save_conn_search(self, name: str, dlg: ConnectionDialog):
        out = dlg.search_choice()
        if out is not None:
            self._set_search(None, out, name)

    def _set_search(self, mount_dir: str | None, out: bool, name: str | None = None):
        """name: a connection other than the current one, maybe not set up yet."""
        if name is None:
            conn = self._saved_connection()
        else:
            conn = next((x for x in self.connections if x.name == name),
                        Connection(name, "", 0, ""))
        if not conn:
            return
        # With the mounts that aren't applied yet, which have a choice too
        saved = {m.dir for m in conn.mounts}
        conn = dataclasses.replace(conn, mounts=conn.mounts + [
            m for m in self.desired.get(conn.name, []) if m.dir not in saved])
        try:
            note = self.backend.set_search_out(conn, mount_dir, out)
        except BackendError as e:
            show_error(self, e, "KDE's file search")
            return
        self._fill_table()
        what = mount_dir or f"All mounts of '{conn.name}'"
        self.statusBar().showMessage(
            (f"{what}: kept out of KDE's file search. " if out
             else f"{what}: KDE's file search may look there again. ") + note, 10000)

    def clone_mount(self):
        """A new mount that starts as a copy of the selected one (like cloning a rule)."""
        conn, m = self.current(), self.selected_mount()
        if not (conn and m):
            return
        dlg = AddMountDialog(self, self.backend, conn, lambda p: self.taken_reason(conn, p),
                             lambda p: self.own_mount(conn, p), template=m)
        if dlg.exec() and dlg.result_mount:
            mounts = self.desired.setdefault(conn.name, [])
            new = c.join_connection(dlg.result_mount, mounts)
            mounts[:] = [x for x in mounts if x.dir != new.dir] + [new]
            if dlg.result_secret:
                self._keep_secret(conn.name, new.dir, dlg.result_secret)
            elif dlg.result_copy_from:
                # Same password and salt: the clone's own unapplied one, else the saved one
                pending = self.crypt_secrets.get(conn.name, {}).get(dlg.result_copy_from)
                self._keep_secret(conn.name, new.dir,
                                  pending or ("", "", dlg.result_copy_from))
            self._fill_table()
            self._save_mount_search(dlg, new.dir)
            self.statusBar().showMessage(f"Cloned to {new.dir}: Apply changes to mount it.",
                                         6000)

    def _keep_secret(self, name: str, mount_dir: str, secret):
        if secret:
            self.crypt_secrets.setdefault(name, {})[mount_dir] = secret

    def edit_mount(self):
        conn, m = self.current(), self.selected_mount()
        if not (conn and m):
            return
        dlg = AddMountDialog(self, self.backend, conn, lambda p: self.taken_reason(conn, p),
                             lambda p: self.own_mount(conn, p), existing=m)
        if dlg.exec() and dlg.result_mount:
            new = dlg.result_mount
            new.disabled, new.server_disabled = m.disabled, m.server_disabled
            mounts = self.desired.setdefault(conn.name, [])
            mounts[:] = [new if x.dir == m.dir else x for x in mounts]
            self._save_mount_search(dlg, new.dir)
            self._keep_secret(conn.name, new.dir, dlg.result_secret)
            self._fill_table()

    def remove_mount(self):
        conn, m = self.current(), self.selected_mount()
        if conn and m:
            self.desired[conn.name] = [x for x in self.desired[conn.name] if x.dir != m.dir]
            self._fill_table()

    def disable_mount(self):
        """Switch the selected mount off (or on again), keeping its settings."""
        conn, m = self.current(), self.selected_mount()
        if conn and m:
            self._set_disabled(conn, not m.disabled, m.dir)

    def disable_connection(self):
        """Switch the whole connection off (or on again), keeping its settings."""
        conn = self.current()
        if conn:
            self._set_disabled(conn, not c.connection_disabled(
                self.desired.get(conn.name, [])))

    def _set_disabled(self, conn: Connection, off: bool, mount_dir: str | None = None):
        """One mount, or (mount_dir None) the whole connection; done by Apply changes."""
        self.desired[conn.name] = c.set_disabled(self.desired.get(conn.name, []), off,
                                                 mount_dir)
        self.show_connection()

    def startup_connection(self):
        """Mount at startup on for every mount of the connection, or off when all have
        it; done by Apply changes."""
        conn = self.current()
        if conn:
            mounts = self.desired.get(conn.name, [])
            self.desired[conn.name] = c.set_startup(mounts, not all(m.startup for m in mounts))
            self.show_connection()

    def _connection_menu(self, pos):
        item = self.conn_list.itemAt(pos)
        if item is None:
            return
        self.conn_list.setCurrentItem(item)
        self.connection_menu().exec(self.conn_list.viewport().mapToGlobal(pos))

    def connection_menu(self) -> QMenu:
        menu = QMenu(self)
        for act in (self.act_edit, self.act_test, self.act_disable_conn):
            menu.addAction(act)
        conn = self.current()
        mounts = self.desired.get(conn.name, []) if conn else []
        if mounts and c.has_startup(self.backend.mode(), conn.kind):
            self.act_startup_conn.setText("Mount none at startup" if all(m.startup for m in mounts)
                                          else "Mount all at startup")
            menu.addAction(self.act_startup_conn)
        if self._search_action(self.act_search_conn):
            menu.addAction(self.act_search_conn)
        menu.addSeparator()
        menu.addAction(self.act_remove_conn)
        return menu

    def discard(self):
        conn = self.current()
        if conn:
            self.desired[conn.name] = list(self.saved.get(conn.name, []))
            self.crypt_secrets.pop(conn.name, None)
            self.show_connection()

    def apply(self):
        conn = self.current()
        if not conn:
            return
        mounts = list(self.desired.get(conn.name, []))
        secrets = dict(self.crypt_secrets.get(conn.name, {}))
        blocked = c.files_in_the_way(self.saved.get(conn.name, []), mounts)
        if blocked:
            show_error(self, c.files_in_the_way_text(blocked), "Apply changes")
            return
        # Removed mounts: offer to delete the empty folders above their mount folders
        keep_dirs = {m.dir for m in mounts}
        gone = [m.dir for m in self.saved.get(conn.name, []) if m.dir not in keep_dirs]
        clean_dirs: list[str] = []
        if gone:
            removable, kept = self.backend.cleanup_plan(gone)
            checks, note = folders_check(removable, kept)
            if checks or note:
                answers = ask_with_checks(
                    self, "Apply changes",
                    f"Apply the changes to '{conn.name}'? This removes "
                    + ", ".join(gone) + " (the empty mount folder is deleted too).",
                    checks, note, yes="Apply")
                if answers is None:
                    return
                if checks and answers[0]:
                    clean_dirs = gone

        def done(result):
            self.crypt_secrets.pop(conn.name, None)
            self.applied(conn.name, mounts, result)

        self.jobs.run(lambda: self.backend.apply(conn.name, mounts, secrets, clean_dirs),
                      done, busy="Applying (asks for your password)…")

    def applied(self, name: str, mounts: list, result: dict):
        """After apply: reload, then say what didn't work."""
        self.reload(select=name)
        conn = next((x for x in self.connections if x.name == name), None)
        host = conn.host if conn else "The server"
        problems = []
        if result.get("key_ok") is False and result.get("kind") == "drive":
            problems.append("Google didn't accept this connection's sign-in, so the mounts "
                            "can't connect. Use Edit → Sign in again.")
        elif result.get("key_ok") is False and result.get("kind") not in (None, "sftp"):
            problems.append(f"{c.KIND_LABELS.get(result['kind'], 'The storage')} didn't "
                            "accept this connection's password or sign-in, so the mounts "
                            "can't connect. Check it with Edit.")
        elif result.get("key_ok") is False:
            problems.append(f"{host} doesn't accept the key Saddle Up made for this "
                            "connection yet (not your own SSH key), so the mounts can't connect. Use Edit → Save and connect to add it.")
        elif result.get("readable") is False:
            problems.append("The key works, but rclone couldn't read the first remote "
                            "folder. Check that it exists.")
        if left_dirs_text(result):
            problems.append(left_dirs_text(result))
        if result.get("busy"):
            problems.append("These folders are in use (a file or window is open in "
                            "them), so they couldn't restart and still use the old "
                            "settings:\n    " + "\n    ".join(result["busy"]) +
                            "\n\nClose what's open there, then press Unmount and "
                            "Mount now.")
        if problems:
            show_error(self, "\n\n".join(problems), "Applied, with a problem")
        else:
            self.statusBar().showMessage(f"Applied {len(mounts)} mount(s) for "
                                         f"'{name}'.", 5000)

    def toggle(self, on: bool):
        m = self.selected_mount()
        if not m:
            return
        fn = self.backend.start if on else self.backend.stop
        self.jobs.run(lambda: fn(m), lambda _r: self.refresh_status(),
                      busy="Mounting…" if on else "Unmounting…")

    def show_log(self):
        conn, m = self.current(), self.selected_mount()
        if not (conn and m and m in self.saved.get(conn.name, [])):
            return
        self.jobs.run(lambda: self.backend.logs(conn, m),
                      lambda text: TextDialog(self, f"Log for {m.dir}", text).exec(),
                      busy="Reading the log…")

    def changeEvent(self, event):
        super().changeEvent(event)
        # Light/dark switched: the status colours are set per cell (timer: set up last)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "timer"):
            self._fill_table()

    def closeEvent(self, event):
        changed = [n for n in self.desired if self.desired[n] != self.saved.get(n)]
        if changed:
            answer = QMessageBox.question(
                self, "Unsaved changes",
                "Some changes haven't been applied (" + ", ".join(changed) + "). Quit anyway?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        event.accept()


PORTAL_THEME = "xdgdesktopportal"


def portal_theme_args(qt_args: list[str], environ=os.environ,
                      available: bool | None = None) -> list[str]:
    """On GNOME, Qt's arguments for the xdg-desktop-portal platform theme, so file dialogs
    are GNOME's own picker. Nothing anywhere else (KDE keeps its own Qt integration), when
    QT_QPA_PLATFORMTHEME or -platformtheme already chooses, or when Qt lacks the plugin."""
    if not is_gnome(environ) or "QT_QPA_PLATFORMTHEME" in environ:
        return []
    if any(a in ("-platformtheme", "--platformtheme") or a.startswith("-platformtheme=")
           for a in qt_args):
        return []
    if available is None:
        from PySide6.QtCore import QLibraryInfo
        folder = os.path.join(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath),
                              "platformthemes")
        available = os.path.isdir(folder) and any(
            f.startswith(f"libq{PORTAL_THEME}.") for f in os.listdir(folder))
    return ["-platformtheme", PORTAL_THEME] if available else []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="saddle-up")
    parser.add_argument("--demo", action="store_true",
                        help="show sample connections; change nothing")
    args, qt_args = parser.parse_known_args(argv if argv is not None else sys.argv[1:])
    app = QApplication([sys.argv[0], *portal_theme_args(qt_args), *qt_args])
    use_desktop_style(app)
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName("saddle-up")
    app.setWindowIcon(app_icon())
    win = MainWindow(FakeBackend() if args.demo else Backend())
    if args.demo:
        win.setWindowTitle(f"{APP_NAME} — {APP_SUBTITLE} (demo: nothing is changed)")
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
