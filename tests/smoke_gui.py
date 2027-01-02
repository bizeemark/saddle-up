"""Offscreen smoke test: open every window with the demo backend and save screenshots.

    QT_QPA_PLATFORM=offscreen .venv/bin/python tests/smoke_gui.py

Checks that the windows build, that the demo data shows up, that the folder browser
lists folders, and that adding/removing a mount marks changes as unsaved. Screenshots
go to docs/screenshots/.
"""

import os
import sys
import json
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
SHOTS = os.path.join(PROJECT, "docs", "screenshots")

from PySide6.QtWidgets import QApplication  # noqa: E402

from saddleup import common as c  # noqa: E402
from saddleup.common import Connection, Mount  # noqa: E402
from saddleup.gui import app as gui  # noqa: E402
from saddleup.gui.backend import FakeBackend  # noqa: E402


def wait(qapp, seconds=0.6):
    end = time.time() + seconds
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.02)
    gui.QThreadPool.globalInstance().waitForDone(2000)
    qapp.processEvents()


def shot(widget, name):
    os.makedirs(SHOTS, exist_ok=True)
    path = os.path.join(SHOTS, name)
    assert widget.grab().save(path), path
    print("saved", os.path.relpath(path, PROJECT))


def main():
    qapp = QApplication([sys.argv[0]])
    backend = FakeBackend()
    win = gui.MainWindow(backend)
    win.show()
    wait(qapp)

    assert win.conn_list.count() == 4, win.conn_list.count()
    assert win.table.rowCount() == 2
    assert "Mounted" in win.table.item(0, 3).text(), win.table.item(0, 3).text()
    assert "cache 2G" in win.table.item(0, 2).text(), win.table.item(0, 2).text()
    assert "Storage: 10.0 GB used of 17.2 GB" in win.header.text(), win.header.text()
    shot(win, "main-window.png")

    # More menu: the Flatpak entry follows whether Flatpak is installed
    more = win.act_flatpak.associatedObjects()[0]
    for installed in (True, False):
        backend.flatpak_installed = lambda: installed
        more.aboutToShow.emit()
        assert win.act_flatpak.isVisible() == installed, installed
    del backend.flatpak_installed

    # Edit mount: opens on the mount's own folder with its settings
    win.table.selectRow(1)
    m = win.selected_mount()
    edit = gui.AddMountDialog(win, backend, win.current(), lambda p: None,
                              lambda p: win.own_mount(win.current(), p), existing=m)
    edit.show()
    wait(qapp)
    assert edit.current == m.remote and edit.local.text() == m.dir, (edit.current, m)
    assert edit.read_only.isChecked() and edit.cache.currentText() == "2G"
    edit.cache.setCurrentText("5G")
    edit.folders.clearSelection()
    edit.folders.setCurrentRow(-1)
    edit._check()
    assert edit.result_mount and edit.result_mount.cache == "5G", edit.result_mount
    assert edit.result_mount.remote == m.remote
    edit.close()

    # Folder browser
    conn = win.current()
    dlg = gui.AddMountDialog(win, backend, conn, lambda p: win.taken_reason(conn, p))
    dlg.show()
    wait(qapp)
    dlg.open_path("/home/alex/projects/notes")
    wait(qapp)
    names = [dlg.folders.item(i).text() for i in range(dlg.folders.count())]
    assert "recipes" in names, names
    assert dlg.local.text() == "/var/mnt/notes", dlg.local.text()
    assert win.taken_reason(conn, "/var/mnt/notes"), "duplicate folder not caught"
    dlg.open_path("/home/alex")
    wait(qapp)
    assert dlg.local.text() == "/var/mnt/laptop", dlg.local.text()
    assert dlg.folders.count() == 4, "hidden folders should be hidden by default"
    dlg.hidden.setChecked(True)
    assert dlg.folders.count() == 6
    dlg.hidden.setChecked(False)
    dlg.open_path("/home/alex/projects")
    wait(qapp)
    assert dlg.target() == "/home/alex/projects"
    dlg.folders.setCurrentRow(1)            # select "scripts" without opening it
    assert dlg.target() == "/home/alex/projects/scripts", dlg.target()
    assert dlg.local.text() == "/var/mnt/scripts", dlg.local.text()
    assert "scripts" in dlg.target_label.text()
    shot(dlg, "add-mount.png")
    # A typed folder ending in / is where the mount goes: the remote's name is added
    dlg.local.setText("/srv/laptop/")
    dlg.local.textEdited.emit("/srv/laptop/")
    dlg.local.editingFinished.emit()
    assert dlg.local.text() == "/srv/laptop/scripts", dlg.local.text()
    dlg.folders.setCurrentRow(0)
    first = dlg.folders.item(0).text()
    assert dlg.local.text() == f"/srv/laptop/{first}", dlg.local.text()
    # Without the slash it's the mount's own folder, and stays as typed
    dlg.local.setText("/srv/other")
    dlg.local.textEdited.emit("/srv/other")
    dlg.local.editingFinished.emit()
    dlg.folders.setCurrentRow(1)
    assert dlg.local.text() == "/srv/other", dlg.local.text()
    dlg.close()

    # Unsaved changes flow
    win.desired["laptop"].append(Mount("/var/mnt/projects", "/home/alex/projects"))
    win._fill_table()
    assert win.btn_apply.isEnabled()
    assert "Not applied" in win.table.item(2, 3).text()
    shot(win, "main-window-unsaved.png")
    win.discard()
    assert not win.btn_apply.isEnabled()

    # New connection dialog
    cdlg = gui.ConnectionDialog(win, None, "alex", {"laptop", "nas"}, backend)
    cdlg.host.setText("192.168.1.30")
    cdlg.name.setText("desktop")
    cdlg.show()
    wait(qapp, 0.2)
    shot(cdlg, "new-connection.png")
    cdlg.close()

    # Google Drive: list entry, browsing, connection dialogs
    win.conn_list.setCurrentRow(1)
    wait(qapp)
    gconn = win.current()
    assert gconn.is_drive and gconn.name == "gdrive", gconn
    assert "Google Drive · My Drive" in win.conn_list.item(1).text()
    assert "Google Drive" in win.header.text()
    shot(win, "main-window-drive.png")
    gdlg = gui.AddMountDialog(win, backend, gconn, lambda p: win.taken_reason(gconn, p))
    gdlg.show()
    wait(qapp)
    names = [gdlg.folders.item(i).text() for i in range(gdlg.folders.count())]
    assert names == ["3D Prints", "Documents", "Photos", "Taxes"], names
    assert not gdlg.hidden.isVisible()
    gdlg.folders.setCurrentRow(1)
    assert gdlg.target() == "/Documents" and gdlg.local.text() == "/var/mnt/Documents"
    shot(gdlg, "add-mount-drive.png")
    # Encrypted folder: read-only by default, Check decrypts a sample
    assert not gdlg.read_only.isChecked()
    gdlg.crypt.setChecked(True)
    assert gdlg.read_only.isChecked() and gdlg.crypt_box.isVisibleTo(gdlg)
    gdlg.crypt_password.setText("pw")
    gdlg._crypt_check()
    wait(qapp)
    assert "Decrypts: Taxes 2025" in gdlg.crypt_status.text(), gdlg.crypt_status.text()
    gdlg._check()
    assert gdlg.result_mount.crypt == "standard" and gdlg.result_secret == ("pw", "")
    assert gdlg.result_mount.read_only
    gdlg.resize(640, 760)
    shot(gdlg, "add-mount-encrypted.png")
    gdlg.close()

    ndlg = gui.ConnectionDialog(win, None, "alex", {"laptop", "gdrive", "nas"}, backend)
    ndlg.kind.setCurrentIndex(1)
    ndlg.name.setText("gdrive2")
    ndlg.client_id.setText("123456789-abcdef.apps.googleusercontent.com")
    ndlg.secret.setText("GOCSPX-demo-secret")
    ndlg.show()
    wait(qapp, 0.2)
    assert ndlg.pages.currentIndex() == 1 and ndlg.is_drive()
    shot(ndlg, "new-connection-drive.png")
    ndlg._load_shared_drives("{}")
    wait(qapp)
    items = [ndlg.source.itemText(i) for i in range(ndlg.source.count())]
    assert items == ["My Drive", "Shared with me", "Shared drive: Family"], items
    ndlg.source.setCurrentIndex(2)
    v = ndlg.drive_values()
    assert v["source"] == "shared-drive" and v["team_drive"] == "0AbCdEfGhIjKlMnOpQ", v
    ndlg.close()

    edlg = gui.ConnectionDialog(win, gconn, "alex", set(), backend)
    assert not edlg.kind.isEnabled() and edlg.is_drive()
    assert edlg.client_id.text() == gconn.client_id
    edlg.close()

    # Other storage types: SMB in the list, its edit form, a new WebDAV and OneDrive form
    win.conn_list.setCurrentRow(3)
    wait(qapp)
    sconn = win.current()
    assert sconn.kind == "smb" and "SMB · alex@192.168.1.50" in win.conn_list.item(3).text()
    shot(win, "main-window-smb.png")
    sdlg = gui.ConnectionDialog(win, sconn, "alex", set(), backend)
    assert sdlg.pages.currentIndex() == 2 and sdlg.inputs["host"].text() == "192.168.1.50"
    assert sdlg.inputs["pass"].text() == "" and "unchanged" in sdlg.inputs["pass"].placeholderText()
    assert sdlg.other_values()["user"] == "alex"
    # Renaming: the name can be edited; nothing else changed means no re-save
    assert not sdlg.name.isReadOnly() and not sdlg.changed_besides_name(sconn)
    sdlg.inputs["user"].setText("someone")
    assert sdlg.changed_besides_name(sconn)
    sdlg.close()
    for x in backend.connections:
        xd = gui.ConnectionDialog(win, x, "alex", set(), backend)
        xd.name.setText(x.name + "2")
        assert not xd.changed_besides_name(x), x.name
        xd.close()
    wdlg = gui.ConnectionDialog(win, None, "alex", set(), backend)
    wdlg.kind.setCurrentIndex(wdlg.kind.findData("webdav"))
    wdlg.name.setText("nextcloud")
    wdlg.inputs["url"].setText("https://cloud.example.com/remote.php/dav/files/alex/")
    wdlg.inputs["user"].setText("alex")
    wdlg.show()
    wait(qapp, 0.2)
    shot(wdlg, "new-connection-webdav.png")
    assert wdlg.other_values()["vendor"] == "nextcloud"
    wdlg.close()
    odlg = gui.ConnectionDialog(win, None, "alex", set(), backend)
    odlg.kind.setCurrentIndex(odlg.kind.findData("onedrive"))
    assert odlg.other_sign_status is not None and "drive_id" not in odlg.inputs
    odlg.close()

    # NFS: its form, a mount dialog without cache/refresh/encryption, the outside banner
    ndlg2 = gui.ConnectionDialog(win, None, "alex", set(), backend)
    ndlg2.kind.setCurrentIndex(ndlg2.kind.findData("nfs"))
    ndlg2.name.setText("nas")
    ndlg2.inputs["host"].setText("[fd00::10]")
    ndlg2.show()
    wait(qapp, 0.2)
    shot(ndlg2, "new-connection-nfs.png")
    # The options picker: same text back, ticking and values change it
    from PySide6.QtWidgets import QPushButton
    helpb = [b for b in ndlg2.findChildren(QPushButton) if b.text() == "What do these mean?"]
    assert helpb, "help button"
    helpb[0].click()
    wait(qapp, 0.2)
    shot(ndlg2._help_window, "help-nfs-connection.png")
    ndlg2._help_window.close()
    odlg2 = gui.NfsOptionsDialog(ndlg2, c.NFS_DEFAULT_OPTS + ",fsc")
    assert odlg2.text() == c.NFS_DEFAULT_OPTS + ",fsc", odlg2.text()
    odlg2.rows["noatime"][0].setChecked(True)
    odlg2.rows["timeo"][1].setValue(150)
    assert "timeo=150" in odlg2.text() and "noatime" in odlg2.text(), odlg2.text()
    assert not odlg2.rows["actimeo"][1].isEnabled()
    real_system = c.system
    c.system = lambda: "freebsd"                       # Linux-only options left out, but kept
    fdlg = gui.NfsOptionsDialog(ndlg2, c.NFS_DEFAULT_OPTS + ",lookupcache=all")
    assert "lookupcache" not in fdlg.rows and "nodev" not in fdlg.rows
    assert fdlg.text() == c.NFS_DEFAULT_OPTS + ",lookupcache=all", fdlg.text()
    c.system = real_system
    odlg2.set_text(c.NFS_TOLERANT_OPTS)
    assert odlg2.text() == c.NFS_TOLERANT_OPTS, odlg2.text()
    odlg2.set_text(c.NFS_DEFAULT_OPTS + ",noatime")
    odlg2.show()
    wait(qapp, 0.2)
    shot(odlg2, "nfs-options.png")
    odlg2.close()
    v = ndlg2.other_values()
    assert v["host"] == "[fd00::10]" and v["options"] == c.NFS_DEFAULT_OPTS, v
    ndlg2.close()
    nconn = Connection("nas", "fd00::10", 2049, "", [
        Mount("/var/mnt/documents", "/mnt/data/documents")], kind="nfs",
        details={"host": "fd00::10", "options": c.NFS_DEFAULT_OPTS})
    mdlg = gui.AddMountDialog(win, backend, nconn, lambda p: None)
    wait(qapp)
    assert not mdlg.refresh.isVisibleTo(mdlg) and not mdlg.crypt.isVisibleTo(mdlg)
    assert not mdlg.has_idle and not mdlg.idle.isVisibleTo(mdlg)
    assert mdlg.startup.isVisibleTo(mdlg)              # NFS mounts can mount at startup
    mdlg.folders.clear()
    mdlg.close()
    # Editing: a listing that fails keeps the mount's own folder (Save mustn't make it /)
    real_list, real_error = backend.list_dirs, gui.show_error
    backend.list_dirs = lambda _c, _p: (_ for _ in ()).throw(gui.BackendError("no list"))
    errors = []
    gui.show_error = lambda *a, **k: errors.append(a[1])
    edlg = gui.AddMountDialog(win, backend, nconn, lambda p: None,
                              existing=nconn.mounts[0])
    wait(qapp)
    assert errors and edlg.target() == "/mnt/data/documents", (errors, edlg.target())
    edlg._check()
    assert edlg.result_mount.remote == "/mnt/data/documents", edlg.result_mount
    edlg.close()
    backend.list_dirs, gui.show_error = real_list, real_error
    assert backend.list_dirs(nconn, "/mnt") == ["data", "media"]
    real_legacy = c.legacy_nfs
    c.legacy_nfs = lambda _p: {"fd00::10": {
        "options": c.NFS_DEFAULT_OPTS, "mounts": [
            Mount("/var/mnt/camera", "/mnt/data/camera"), Mount("/var/mnt/tv", "/mnt/media/tv"),
            Mount("/var/mnt/music", "/mnt/media/music", True)]}}
    win.reload()
    wait(qapp)
    # /var/mnt/camera is already the nas connection's, so 2 are outside
    assert win.nas_banner.isVisibleTo(win), "NFS banner"
    assert "2 NFS shares from fd00::10" in win.nas_text.text(), win.nas_text.text()
    shot(win, "main-window-nfs-banner.png")
    c.legacy_nfs = real_legacy
    win.reload()
    wait(qapp)
    assert not win.nas_banner.isVisibleTo(win)

    # Clone: opens the template's parent with it selected; options copied; local follows
    lconn = next(x for x in backend.connections if x.name == "laptop")
    tmpl = next(m for m in lconn.mounts if m.dir == "/var/mnt/notes")
    kdlg = gui.AddMountDialog(win, backend, lconn, lambda p: win.taken_reason(lconn, p),
                              template=tmpl)
    wait(qapp)
    assert kdlg.current == "/home/alex/projects" and kdlg.target() == tmpl.remote, kdlg.target()
    assert kdlg.read_only.isChecked() == tmpl.read_only and "Clone" in kdlg.windowTitle()
    row = kdlg.folders.findItems("scripts", gui.Qt.MatchFlag.MatchExactly)[0]
    kdlg.folders.setCurrentItem(row)
    assert kdlg.local.text() == "/var/mnt/scripts", kdlg.local.text()
    kdlg.show()
    wait(qapp, 0.2)
    shot(kdlg, "clone-mount.png")
    kdlg._check()
    r = kdlg.result_mount
    assert (r.remote, r.dir, r.read_only, r.refresh) == (
        "/home/alex/projects/scripts", "/var/mnt/scripts", tmpl.read_only, tmpl.refresh), r
    # Unmount when idle: a clone keeps it, it can be changed, and new mounts start at never
    assert kdlg.has_idle and kdlg.idle.isVisibleTo(kdlg) and r.idle == tmpl.idle == 10, r
    assert [kdlg.idle.itemData(i) for i in range(kdlg.idle.count())] == [10, 20, 30, 60, 90, 0]
    # Mount at startup: its own box, kept by a clone (tmpl from before the setting: off)
    assert kdlg.startup.isVisibleTo(kdlg) and not kdlg.startup.isChecked() and not r.startup
    kdlg.idle.setCurrentIndex(kdlg.idle.findData(60))
    kdlg.startup.setChecked(True)
    kdlg._check()
    assert (kdlg.result_mount.idle, kdlg.result_mount.startup) == (60, True), kdlg.result_mount
    kdlg.close()
    adlg = gui.AddMountDialog(win, backend, kdlg.conn, lambda p: None)
    wait(qapp)
    assert adlg.idle.currentData() == 0 and adlg.idle.currentText() == "Never"
    assert adlg.startup.isChecked()                    # new mounts: at startup
    adlg.close()
    idles = lambda *v: win.idle_text(Connection("t")) if win.desired.update(
        t=[Mount("/m", "/r", idle=i) for i in v]) is None else ""
    assert idles(0, 0) == "mounts at startup and stays mounted"
    assert idles(20) == "mounts when opened, unmounts after 20 idle minutes"
    assert idles(20, 0) == "mounts at startup or when opened"
    starts = lambda *v: win.idle_text(Connection("t")) if win.desired.update(
        t=[Mount("/m", "/r", idle=i, startup=s) for i, s in v]) is None else ""
    assert starts((0, False)) == "mounts when opened and stays mounted"
    assert starts((20, True)) == "mounts at startup, unmounts after 20 idle minutes"
    assert starts((0, False), (20, False)) == "mounts when opened, unmounts when idle"
    assert c.idle_note(Mount("/m", "/r", idle=0, startup=False)) == "stays mounted once opened"
    win.desired.pop("t")
    assert win.btn_clone.text() == "Clone mount…"

    # Disable: one mount, then its whole connection; discard puts it back
    row = [x.name for x in win.connections].index("laptop")
    win.conn_list.setCurrentRow(row)
    win.table.selectRow(0)
    assert win.btn_disable.isEnabled() and win.btn_disable.text() == "Disable mount"
    win.btn_disable.click()
    m = win.desired["laptop"][0]
    assert m.disabled and not win.saved["laptop"][0].disabled and win.btn_apply.isEnabled()
    assert win.btn_disable.text() == "Enable mount" and not win.btn_start.isEnabled()
    assert "Disabled" in win.table.item(0, 3).text(), win.table.item(0, 3).text()
    toggle = lambda: next(x for x in win.connection_menu().actions() if "able conn" in x.text())
    assert toggle() is win.act_disable_conn and toggle().text() == "Disable connection"
    toggle().trigger()
    assert not any(x.active for x in win.desired["laptop"])
    assert "(disabled)" in win.conn_list.item(row).text() and "disabled" in win.header.text()
    assert not win.btn_disable.isEnabled() and toggle().text() == "Enable connection"
    wait(qapp, 0.2)
    shot(win, "disabled.png")
    toggle().trigger()
    assert [x.active for x in win.desired["laptop"]] == [False, True]
    win.discard()
    assert win.desired == win.saved and "(disabled)" not in win.conn_list.item(row).text()

    # Mount all / none at startup, from the connection's right-click menu
    starter = lambda: next(x for x in win.connection_menu().actions() if "at startup" in x.text())
    first = starter().text()
    starter().trigger()
    assert all(x.startup for x in win.desired["laptop"]) and win.btn_apply.isEnabled()
    assert starter().text() == "Mount none at startup", first
    starter().trigger()
    assert not any(x.startup for x in win.desired["laptop"])
    win.discard()
    nas_row = [x.name for x in win.connections].index("nas")
    win.conn_list.setCurrentRow(nas_row)
    assert any("at startup" in x.text() for x in win.connection_menu().actions())
    win.conn_list.setCurrentRow(row)

    # KDE's file search: at once for a connection or a mount, nothing left to apply
    searcher = lambda: next(x for x in win.connection_menu().actions() if "file search" in x.text())
    assert searcher().isCheckable() and not searcher().isChecked()
    searcher().trigger()
    assert searcher().isChecked() and win.desired == win.saved
    assert all("not in file search" in win.table.item(r, 2).text() for r in range(2))
    win.table.selectRow(0)
    assert win._search_action(win.act_search_mount, win.selected_mount())
    assert win.act_search_mount.isChecked()
    win.act_search_mount.trigger()                     # one mount out of the whole
    assert not searcher().isChecked()
    assert ["not in file search" in win.table.item(r, 2).text() for r in range(2)] == [False, True]
    win.act_search_mount.trigger()
    searcher().trigger()
    assert not searcher().isChecked() and "file search" not in win.table.item(1, 2).text()

    # The same choice as boxes in the mount and connection dialogs
    lap = win.current()
    opts = lambda: ["not in file search" in win.table.item(r, 2).text() for r in range(2)]
    jobs = []
    real_exec, real_run = gui.QDialog.exec, win.jobs.run

    def accept(change):
        def run(dlg):
            wait(qapp, 0.2)                            # the folder list
            change(dlg)
            dlg._check()
            return dlg.result()
        gui.AddMountDialog.exec = gui.ConnectionDialog.exec = run
    win.jobs.run = lambda *a, **k: jobs.append(k.get("busy"))
    try:
        win.table.selectRow(0)
        accept(lambda d: d.search_out.setChecked(True))
        win.edit_mount()
        assert opts() == [True, False] and win.desired == win.saved, (opts(), win.desired)
        seen = []
        accept(lambda d: seen.append((d.search_out.checkState(), d.search_choice())))
        win.edit_connection()                          # mixed, untouched: an ordinary save
        assert seen == [(gui.Qt.CheckState.PartiallyChecked, None)], seen
        assert opts() == [True, False] and len(jobs) == 1, jobs
        accept(lambda d: d.search_out.setCheckState(gui.Qt.CheckState.Checked))
        win.edit_connection()                          # only the box: nothing else to save
        assert opts() == [True, True] and len(jobs) == 1, jobs
        fresh = gui.AddMountDialog(win, backend, lap, lambda p: None)
        assert fresh.search_out.isChecked()            # a new mount of a kept-out connection
        fresh.close()
        accept(lambda d: d.search_out.setChecked(False))
        win.edit_connection()
        assert opts() == [False, False] and len(jobs) == 1, jobs
        backend.search_available = lambda: False       # no KDE indexer: no box
        for d in (gui.AddMountDialog(win, backend, lap, lambda p: None),
                  gui.ConnectionDialog(win, lap, "alex", set(), backend)):
            assert not d.has_search and not d.search_out.isVisibleTo(d)
            d.close()
        del backend.search_available
    finally:
        gui.AddMountDialog.exec = gui.ConnectionDialog.exec = real_exec
        win.jobs.run = real_run
    win.statusBar().clearMessage()

    # Import: prefilled dialog for an exported SSH connection
    data = backend.export_data(backend.connections)
    assert all("pass" not in json.dumps(d) for d in data["connections"])
    back = backend.import_data(json.loads(json.dumps(data)))
    assert [x.name for x in back] == ["laptop", "gdrive", "nas", "office-pc"], back
    pdlg = gui.ConnectionDialog(win, None, "alex", set(), backend, prefill=back[0])
    assert pdlg.host.text() == "192.168.1.20" and not pdlg.name.isReadOnly()
    pdlg.close()

    # Locked banner
    win.banner.show()
    wait(qapp, 0.2)
    shot(win, "main-window-locked.png")

    # Empty state
    backend.connections = []
    win.banner.hide()
    win.reload()
    wait(qapp)
    assert win.empty.isVisible()
    shot(win, "main-window-empty.png")

    # Backups: the passcode row shows with secrets, and a passcode is typed twice
    backend.backup_settings = lambda: {"dir": "/home/alex/Backups/saddle-up", "every": "1d",
                                       "keep": 5, "secrets": True, "enabled": True,
                                       "vault": {"fingerprint": "AB" * 20, "made": "2026-12-23"}}
    backend.backup_scheduled = lambda: False    # reinstalled: the schedule is gone
    assert "are OFF" in gui.BackupDialog(win, backend, {}, []).last.text()
    backend.backup_scheduled = lambda: True
    bdlg = gui.BackupDialog(win, backend, {}, [])
    assert "OFF" not in bdlg.last.text()
    bdlg.show()
    wait(qapp)
    assert bdlg.passcode_row.isVisible() and "2026-12-23" in bdlg.passcode_state.text()
    assert bdlg.passcode_button.text() == "Change passcode…"
    shot(bdlg, "backups.png")
    bdlg.secrets.setChecked(False)
    assert not bdlg.passcode_row.isVisible()
    # A new passcode isn't dropped without asking
    asked, question = [], gui.QMessageBox.question
    answer = [gui.QMessageBox.StandardButton.No]
    gui.QMessageBox.question = lambda *a, **_k: asked.append(a[1]) or answer[0]
    bdlg.new_passcode = "correct horse battery"
    bdlg.reject()
    assert asked == ["Passcode not saved"] and bdlg.isVisible()
    answer[0] = gui.QMessageBox.StandardButton.Yes
    bdlg.reject()
    assert not bdlg.isVisible()
    gui.QMessageBox.question = question
    pdlg = gui.PasscodeDialog(win)
    ok_button = pdlg.buttons.button(gui.QDialogButtonBox.StandardButton.Ok)
    pdlg.first.setText("short")
    assert not ok_button.isEnabled() and "at least" in pdlg.problem.text()
    pdlg.first.setText("correct horse battery")
    pdlg.second.setText("correct horse")
    assert not ok_button.isEnabled() and "match" in pdlg.problem.text()
    pdlg.second.setText("correct horse battery")
    assert ok_button.isEnabled() and pdlg.passcode() == "correct horse battery"
    show = pdlg.findChild(gui.QCheckBox)
    assert pdlg.first.echoMode() == gui.QLineEdit.EchoMode.Password
    show.setChecked(True)
    assert pdlg.first.echoMode() == gui.QLineEdit.EchoMode.Normal
    pdlg.close()
    del backend.backup_settings, backend.backup_scheduled

    win.desired.clear()
    win.close()
    print("smoke test passed")


if __name__ == "__main__":
    main()
