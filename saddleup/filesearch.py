"""Keeping mounts out of KDE's file search (Baloo).

Baloo indexes your home folder and any folder added in System Settings. It leaves out the
network shares it recognizes, but rclone's mounts don't look like those, so a mount inside
an indexed folder gets read from end to end over the network.

This is a setting of the user's desktop, not of the mount, so it needs no root and no
remount. The choice is in settings.json, under "file_search_out":

    {"connections": [names], "mounts": [folders], "added": [folders]}

"connections" covers all of a connection's mounts, later ones too. "added" are the folders
this app put in Baloo's own list (baloofilerc), so that only those are taken out again.

The list is edited here and not with balooctl, which looks inside the folder first (that
can hang when the server is off) and drops other folders from the list as it saves it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

from . import common as c
from .common import Connection

KEY = "file_search_out"
GROUP = "[General]"
_LINE = re.compile(r"^\s*(?P<key>[^=\[]+?)\s*(?P<flags>(\[[^\]]*\])*)\s*=(?P<value>.*)$")


class SearchError(Exception):
    pass


def rc_path() -> str:
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(config_home, "baloofilerc")


def available() -> bool:
    return bool(shutil.which("balooctl6") or shutil.which("balooctl"))


# ---------------------------------------------------------------- baloofilerc

def _split(value: str) -> list[str]:
    """A KConfig list as written in the file, items left as they are. In the file a comma
    inside an item has an odd number of escaped backslashes (two characters each) before it."""
    items, start = [], 0
    for m in re.finditer(r"(\\*),", value):
        if (len(m.group(1)) // 2) % 2 == 0:
            items.append(value[start:m.end() - 1])
            start = m.end()
    items.append(value[start:])
    return [i for i in items if i.strip()]


def _folder(item: str) -> str:
    """The folder an item stands for, without a trailing slash."""
    text = item.strip().replace("\\\\", "\\").replace("\\,", ",")
    text = re.sub(r"\$(HOME\b|\{HOME\})", lambda _m: os.path.expanduser("~"), text)
    return os.path.normpath(text) if text.startswith("/") else text


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class BalooConfig:
    """baloofilerc, with everything but the excluded folders kept as it is."""

    def __init__(self, path: str | None = None):
        self.path = os.path.realpath(path or rc_path())
        self.lines = self._read(self.path)
        # The distribution's own settings, most important first: a list in the user's
        # file replaces theirs, so a new one has to start from it
        dirs = (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":")
        self.defaults = [self._read(os.path.join(d, "baloofilerc")) for d in dirs if d]

    @staticmethod
    def _read(path: str) -> list[str]:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    @staticmethod
    def _find_in(lines: list[str], key: str) -> tuple[int | None, str, str]:
        """(line number, flags, value) of a key in [General]; the last one counts."""
        found, group = (None, "", ""), ""
        for i, line in enumerate(lines):
            if line.strip().startswith("["):
                group = line.strip()
                continue
            m = _LINE.match(line)
            if group == GROUP and m and m["key"] == key:
                found = (i, m["flags"], m["value"])
        return found

    def _default(self, key: str) -> tuple[int | None, str, str]:
        for lines in self.defaults:
            found = self._find_in(lines, key)
            if found[0] is not None:
                return found
        return None, "", ""

    def _find(self, key: str) -> tuple[int | None, str, str]:
        """As _find_in, falling back to the distribution's."""
        own = self._find_in(self.lines, key)
        return own if own[0] is not None else self._default(key)

    def excluded(self) -> list[str]:
        return [_folder(i) for i in _split(self._find("exclude folders")[2])]

    def included(self) -> list[str]:
        line, _flags, value = self._find("folders")
        return [_folder(i) for i in _split(value)] if line is not None \
            else [os.path.expanduser("~")]

    def change(self, add: list[str], remove: list[str]) -> bool:
        """Put folders in the excluded list and take others out. False: nothing to do."""
        line = self._find_in(self.lines, "exclude folders")[0]
        _line, flags, value = self._find("exclude folders")
        locked = "i" in flags + self._default("exclude folders")[1]
        old = _split(value)
        gone = set(remove)
        items = [i for i in old if _folder(i) not in gone]
        have = {_folder(i) for i in items}
        items += [d + "/" for d in dict.fromkeys(add) if d not in have]
        if items == old:
            return False
        if locked:
            raise SearchError("KDE's file search settings are locked on this computer.")
        text = f"exclude folders{flags or '[$e]'}=" + ",".join(items)
        if line is not None:
            self.lines[line:line + 1] = [text] if items or self._default("exclude folders")[2] else []
        elif GROUP in (x.strip() for x in self.lines):
            at = [x.strip() for x in self.lines].index(GROUP)
            self.lines.insert(at + 1, text)
        else:
            self.lines += ([""] if self.lines else []) + [GROUP, text]
        self._save()
        return True

    def _save(self) -> None:
        folder = os.path.dirname(self.path)
        os.makedirs(folder, exist_ok=True)
        mode = os.stat(self.path).st_mode & 0o777 if os.path.exists(self.path) else 0o600
        fd, tmp = tempfile.mkstemp(prefix=".baloofilerc.", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(self.lines) + "\n")
            os.chmod(tmp, mode)
            os.replace(tmp, self.path)
        except BaseException:
            os.unlink(tmp)
            raise


def reload_indexer() -> None:
    """Have a running indexer read its settings again (it also drops what it had indexed
    in the folders now left out). Not running: it reads them when it starts."""
    def call(*args: str) -> str:
        return subprocess.run(["dbus-send", "--session", "--print-reply",
                               "--reply-timeout=3000", *args],
                              capture_output=True, text=True, timeout=5).stdout
    try:
        if "true" in call("--dest=org.freedesktop.DBus", "/org/freedesktop/DBus",
                          "org.freedesktop.DBus.NameHasOwner", "string:org.kde.baloo"):
            call("--dest=org.kde.baloo", "/", "org.kde.baloo.main.updateConfig")
    except (OSError, subprocess.TimeoutExpired):
        pass


# ---------------------------------------------------------------- the user's choice

def load_state() -> dict:
    raw = c.load_settings().get(KEY)
    raw = raw if isinstance(raw, dict) else {}
    return {k: [x for x in raw[k] if isinstance(x, str)] if isinstance(raw.get(k), list)
            else [] for k in ("connections", "mounts", "added")}


def save_state(state: dict) -> None:
    settings = c.load_settings()
    state = {k: sorted(set(v)) for k, v in state.items() if v}
    if settings.get(KEY, {}) == state:
        return
    if state:
        settings[KEY] = state
    else:
        settings.pop(KEY, None)
    c.save_settings(settings)


def is_out(state: dict, name: str, mount_dir: str) -> bool:
    return name in state["connections"] or mount_dir in state["mounts"]


def choose(state: dict, conn: Connection, mount_dir: str | None, out: bool) -> dict:
    """The state after choosing for one mount, or (mount_dir None) a whole connection."""
    names, dirs = set(state["connections"]), set(state["mounts"])
    own = {m.dir for m in conn.mounts}
    if mount_dir is None:
        dirs -= own
        names = names | {conn.name} if out else names - {conn.name}
    elif out:
        dirs.add(mount_dir)
    else:
        if conn.name in names:              # all but this one from now on
            names.discard(conn.name)
            dirs |= own
        dirs.discard(mount_dir)
    return {**state, "connections": sorted(names), "mounts": sorted(dirs)}


def rename(old: str, new: str) -> None:
    state = load_state()
    if old in state["connections"]:
        state["connections"] = [new if n == old else n for n in state["connections"]]
        save_state(state)


def copy(old_dir: str, new_dir: str) -> None:
    """A mount moved or cloned to another folder keeps the choice made for the old one.
    Takes effect once the new mount is set up."""
    state = load_state()
    if old_dir in state["mounts"] and new_dir not in state["mounts"]:
        state["mounts"].append(new_dir)
        save_state(state)


def forget(name: str) -> None:
    state = load_state()
    if name in state["connections"]:
        state["connections"].remove(name)
        save_state(state)


def sync(conns: list[Connection], state: dict | None = None) -> bool:
    """Make Baloo's list match the choice. Folders the user left out in System Settings
    aren't touched. Returns whether the list changed."""
    state = load_state() if state is None else state
    wanted = {m.dir for x in conns for m in x.mounts if is_out(state, x.name, m.dir)}
    added = set(state["added"])
    if not wanted and not added:
        save_state(state)
        return False
    conf = BalooConfig()
    have = set(conf.excluded())
    changed = conf.change(sorted(wanted - have), sorted(added - wanted))
    # Saved after the list, and only folders this app itself put there
    save_state({**state, "added": sorted((added & wanted) | (wanted - have))})
    if changed:
        reload_indexer()
    return changed


def note(dirs: list[str], out: bool) -> str:
    """What to add when telling the user the choice was made."""
    conf = BalooConfig()
    roots, excluded = conf.included(), conf.excluded()
    if out:
        if dirs and not any(_inside(d, r) for d in dirs for r in roots):
            return ("KDE wasn't indexing there anyway: it only searches "
                    + ", ".join(roots) + ".")
        return ""
    still = [d for d in dirs if any(_inside(d, e) for e in excluded)]
    return ("Still left out by KDE's own File Search settings: " + ", ".join(still) + "."
            if still else "")
