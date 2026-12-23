"""Saddle Up's own SSH askpass: a small Qt window that ssh runs to ask for a password.

ssh runs the program named in SSH_ASKPASS with the prompt as its only argument and reads
the answer from its standard output; exit status 0 means "answered", anything else means
cancelled. SSH_ASKPASS_PROMPT=confirm asks for a yes/no answer (exit status only) and
SSH_ASKPASS_PROMPT=none just shows a notice, which ssh closes itself.

Desktops without an askpass of their own (stock GNOME has none) use this one, so the app
can still ask for an SSH password, for example when it installs a key on a server.
"""

from __future__ import annotations

import os
import sys

# How to ask, from the prompt and SSH_ASKPASS_PROMPT
SECRET, TEXT, CONFIRM, NOTICE = "secret", "text", "confirm", "notice"


def kind_of(prompt: str, hint: str | None) -> str:
    hint = (hint or "").strip().lower()
    if hint == "confirm":
        return CONFIRM
    if hint == "none":
        return NOTICE
    # Questions that want a typed answer rather than a secret (host key: yes/no/fingerprint)
    if "(yes/no" in prompt.lower():
        return TEXT
    return SECRET


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    prompt = argv[0] if argv else "Password:"
    kind = kind_of(prompt, os.environ.get("SSH_ASKPASS_PROMPT"))

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox

    from .app import APP_NAME, app_icon, portal_theme_args
    from .desktop import use_desktop_style

    qapp = QApplication([sys.argv[0] if sys.argv else "saddle-up-askpass",
                         *portal_theme_args([])])
    use_desktop_style(qapp)
    qapp.setApplicationName(APP_NAME)
    qapp.setDesktopFileName("saddle-up")
    qapp.setWindowIcon(app_icon())
    title = APP_NAME
    text = prompt.strip()

    if kind == CONFIRM:
        box = QMessageBox(QMessageBox.Icon.Question, title, text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        return 0 if box.exec() == QMessageBox.StandardButton.Yes else 1
    if kind == NOTICE:
        box = QMessageBox(QMessageBox.Icon.Information, title, text,
                          QMessageBox.StandardButton.Close)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        box.exec()
        return 0

    dialog = QInputDialog()
    dialog.setWindowTitle(title)
    dialog.setLabelText(text)
    dialog.setTextEchoMode(QLineEdit.EchoMode.Password if kind == SECRET
                           else QLineEdit.EchoMode.Normal)
    dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    dialog.resize(max(dialog.sizeHint().width(), 420), dialog.sizeHint().height())
    if dialog.exec() != QInputDialog.DialogCode.Accepted:
        return 1
    sys.stdout.write(dialog.textValue() + "\n")
    sys.stdout.flush()
    return 0
