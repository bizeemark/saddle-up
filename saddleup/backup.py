"""Scheduled configuration backups. Standard library only: the root helper uses it.

A backup is one JSON file, saddle-up-backup-<computer>-<YYYYmmdd-HHMMSS>.json, holding
the connections and their mounts in the same form as an export file, so a backup
without secrets can be imported like an export. With secrets it also holds each
connection's files from /etc/rclone (rclone config with passwords and tokens, SSH key,
pinned host key), base64-encoded, and is written readable only by its owner.

Settings: /etc/rclone/saddle-up-backup.json (no secrets, anyone can read it). The last
run's result: <state dir>/backup-state.json. The schedule is a systemd timer or a cron
entry (the mount system's set_backup_schedule), which runs `saddle-up-helper backup-run`
as root, so it can read the secrets and works without the app.
"""

from __future__ import annotations

import base64
import json
import os
import posixpath
import re
import socket
import tempfile
import time

from . import common as c
from .common import Paths, ValidationError

FORMAT = "saddle-up-backup"
VERSION = 1

# key: (label, systemd OnCalendar, cron fields)
EVERY = {
    "6h": ("Every 6 hours", "*-*-* 00/6:00:00", "10 */6 * * *"),
    "12h": ("Every 12 hours", "*-*-* 00/12:00:00", "10 */12 * * *"),
    "1d": ("Every day", "daily", "20 3 * * *"),
    "1w": ("Every week", "weekly", "30 3 * * 1"),
    "1m": ("Every month", "monthly", "40 3 1 * *"),
}
DEFAULT_EVERY = "1d"
DEFAULT_KEEP = 10
MAX_KEEP = 365

SECRETS_WARNING = (
    "These backups will hold your SSH keys, passwords and sign-in tokens. Anyone who "
    "gets a copy can reach your servers and cloud storage as you. Keep them in a folder "
    "only you can read, on storage you trust: not a shared or public folder, and "
    "preferably not on the same server or cloud the keys unlock. The files are saved "
    "readable only by you.")

NAME_RE = re.compile(r"^saddle-up-backup-(?P<host>[A-Za-z0-9._-]+?)-(?P<stamp>\d{8}-\d{6})"
                     r"(?:-(?P<n>\d+))?\.json$")


def host_name() -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", socket.gethostname().split(".")[0]) or "computer"


def settings_path(paths: Paths) -> str:
    return os.path.join(paths.rclone_dir, "saddle-up-backup.json")


def state_path(paths: Paths) -> str:
    return os.path.join(paths.state_dir, "backup-state.json")


def validate_dir(path) -> str:
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValidationError("The backup folder must be a full path starting with /.")
    if any(ch in path for ch in "\n\r\t\0"):
        raise ValidationError("The backup folder can't contain control characters.")
    path = posixpath.normpath(path)
    if path in c.SYSTEM_DIRS or path == "/" or any(path == t or path.startswith(t + "/")
                                                   for t in c.SYSTEM_TREES):
        raise ValidationError(f"{path} is a system folder. Pick another folder.")
    return path


def validate_settings(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValidationError("No backup settings were given.")
    every = data.get("every", DEFAULT_EVERY)
    if every not in EVERY:
        raise ValidationError("Pick how often to back up.")
    try:
        keep = int(data.get("keep", DEFAULT_KEEP))
    except (TypeError, ValueError):
        raise ValidationError("How many backups to keep must be a number.") from None
    if not 1 <= keep <= MAX_KEEP:
        raise ValidationError(f"Keep between 1 and {MAX_KEEP} backups.")
    return {"dir": validate_dir(data.get("dir")), "every": every, "keep": keep,
            "secrets": bool(data.get("secrets", False)),
            "enabled": bool(data.get("enabled", True))}


def read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def read_settings(paths: Paths) -> dict | None:
    """The saved settings (with their owner), or None when backups were never set up."""
    data = read_json(settings_path(paths))
    if not data:
        return None
    try:
        out = validate_settings(data)
    except ValidationError:
        return None
    out["owner"] = data.get("owner") if isinstance(data.get("owner"), str) else ""
    return out


def read_state(paths: Paths) -> dict:
    return read_json(state_path(paths)) or {}


# ---------------------------------------------------------------- making a backup

def connection_files(paths: Paths, name: str) -> list[str]:
    """The files of one connection that a backup with secrets carries."""
    return [p for p in (paths.conf(name), paths.key(name), paths.key(name) + ".pub",
                        paths.known_hosts(name), paths.info(name)) if os.path.exists(p)]


def build(paths: Paths, secrets: bool) -> dict:
    conns = []
    files: dict[str, dict] = {}
    for conn in c.read_all(paths):
        d = conn.to_dict()
        d.pop("imported", None)
        conns.append(d)
        if secrets:
            for p in connection_files(paths, conn.name):
                with open(p, "rb") as f:
                    files[os.path.basename(p)] = {
                        "mode": oct(os.stat(p).st_mode & 0o777),
                        "data": base64.b64encode(f.read()).decode("ascii")}
    out = {"format": FORMAT, "version": VERSION, "from": host_name(),
           "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "secrets": secrets,
           "connections": conns}
    if secrets:
        out["files"] = files
    return out


def write(folder: str, data: dict, uid: int, gid: int, now: float | None = None) -> str:
    """Save a backup in folder (made if missing, owned by uid), readable only by its
    owner when it holds secrets. Returns its path."""
    if not os.path.isdir(folder):
        os.makedirs(folder, mode=0o700 if data.get("secrets") else 0o755)
        os.chown(folder, uid, gid)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    base = os.path.join(folder, f"saddle-up-backup-{data.get('from') or host_name()}-{stamp}")
    path, n = base + ".json", 1
    while os.path.exists(path):             # two backups within one second
        path, n = f"{base}-{n}.json", n + 1
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".saddle-up-backup-")
    try:
        os.fchmod(fd, 0o600 if data.get("secrets") else 0o644)
        try:
            os.fchown(fd, uid, gid)
        except PermissionError:
            pass                    # e.g. a network share that maps every file to one user
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def existing(folder: str, host: str) -> list[str]:
    """This computer's backups in folder, oldest first (other computers' are left out)."""
    try:
        entries = os.listdir(folder)
    except OSError:
        return []
    def order(entry: str):
        m = NAME_RE.match(entry)
        return m.group("stamp"), int(m.group("n") or 0)

    mine = [e for e in entries if (m := NAME_RE.match(e)) and m.group("host") == host]
    return [os.path.join(folder, e) for e in sorted(mine, key=order)]


def prune(folder: str, host: str, keep: int) -> list[str]:
    """Delete this computer's oldest backups beyond keep. Returns what was deleted."""
    old = existing(folder, host)
    gone = []
    for path in old[:max(0, len(old) - keep)]:
        try:
            os.unlink(path)
            gone.append(path)
        except OSError:
            pass
    return gone


# ---------------------------------------------------------------- reading one back

def load(data) -> dict:
    """A backup or export file's content, checked. Raises ValidationError."""
    if not isinstance(data, dict) or data.get("format") not in (FORMAT, "saddle-up-connections"):
        raise ValidationError("This isn't a Saddle Up backup or export file.")
    if not isinstance(data.get("connections"), list):
        raise ValidationError("The file has no connections in it.")
    return data


def has_secrets(data: dict) -> bool:
    return bool(data.get("secrets")) and isinstance(data.get("files"), dict)


def allowed_files(name: str) -> dict[str, int]:
    """File names a backup may restore for a connection, with the mode each gets."""
    return {f"{name}.conf": 0o600, f"id_ed25519_{name}": 0o600,
            f"id_ed25519_{name}.pub": 0o644, f"known_hosts_{name}": 0o644,
            f"{name}.info": 0o644}


def files_for(data: dict, name: str) -> dict[str, bytes]:
    """The decoded files a backup holds for one connection (only the allowed names)."""
    allowed = allowed_files(name)
    out = {}
    for fname, entry in (data.get("files") or {}).items():
        if fname in allowed and isinstance(entry, dict) and isinstance(entry.get("data"), str):
            try:
                out[fname] = base64.b64decode(entry["data"], validate=True)
            except ValueError:
                raise ValidationError(f"{fname} in the backup is damaged.") from None
    return out


def conf_section(text: str, section: str) -> str:
    """One [section] of an rclone config (for the app's own copy of a remote)."""
    out, inside = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            inside = stripped[1:-1].strip() == section
        if inside:
            out.append(line)
    return "\n".join(out).strip() + "\n" if out else ""
