# How Saddle Up works, and developing it

## How it works

- `saddleup/gui/`: the window (PySide6). It runs as you, and browses remote folders and
  installs keys over your own SSH access.
- `saddleup/helper.py`, run through `pkexec` as `saddle-up-helper`: the only part that runs as root.
  It writes `/etc/rclone`, the systemd units and the NetworkManager dispatcher scripts (rc.d
  scripts on FreeBSD), and checks every input itself.
- `saddleup/common.py`: the file formats, validation and the storage types
  (`STORAGE_TYPES`: each type is a list of fields), shared by both.
- `saddleup/filesearch.py`: keeps mounts out of KDE's file search (Baloo). Runs as the user:
  the choice is in `~/.config/saddle-up/settings.json`, the result in `baloofilerc`.
- `saddleup/cli.py` (`saddle-up-cli`): the terminal version, using the same backend.

Files per connection: `/etc/rclone/<name>.conf`,
`id_ed25519_<name>`, `known_hosts_<name>`, `<name>.mounts`, `/var/cache/rclone-<name>`,
`/etc/NetworkManager/dispatcher.d/99-rclone-<name>`, and systemd units named after each
mount folder (on FreeBSD, rc.d scripts instead of the last two). On Ubuntu, rclone mounts
also get a rule each in `/etc/apparmor.d/local/fusermount3`, since AppArmor allows FUSE
mounts only in a few places there. Every other type
has `<name>.conf` (root-only, holds the password or sign-in) and a public `<name>.info` instead of the key and known_hosts files.
`<name>.mounts` has one line per mount: local folder, remote folder, read-only, refresh,
cache size, encryption, hide encrypted, idle minutes, disabled, mount at startup
(tab-separated; the last five only when set).

## Development

**Icon:** `icons/source/saddle-up-horseshoe.webp` is the artwork. `icons/make_icons.py` cuts
the badge out of its white background and writes `icons/hicolor/<N>x<N>/apps/saddle-up.png`
(zooming in a little at 32 px and below so the S stays visible). Rerun it after changing
the artwork:
`QT_QPA_PLATFORM=offscreen .venv/bin/python icons/make_icons.py`

**Tests:**

```bash
python3 -m unittest discover -s tests
```

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python tests/smoke_gui.py
```

[testing-checklist.md](testing-checklist.md) lists what to check by hand on a real
computer. The unit tests run without root, using stand-in `systemctl`, `ssh`, `rclone` and
`findmnt` commands. The smoke test opens every window with sample data and saves the
screenshots in `docs/screenshots/`.
