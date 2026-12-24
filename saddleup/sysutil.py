"""Small root-side tools shared by the helper and the mount systems: running commands,
writing files atomically, and the rclone command-line pieces every mount system uses."""

from __future__ import annotations

import errno
import os
import re
import subprocess
import tempfile
import time

from . import common as c
from .common import Mount


def run(cmd: list[str], timeout: int = 60, check: bool = False,
        input_text: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              check=check, input=input_text)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s")


def write_file(path: str, text: str, mode: int = 0o644) -> None:
    """Write atomically, so a half-written unit file never exists."""
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".saddle-up-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def remove_file(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def is_mounted(path: str) -> bool:
    if c.system() == "freebsd":
        # mount_nfs records the folder with links resolved. Only the parent is resolved
        # here: looking at the folder itself would hang while its NFS server is gone
        parent, base = os.path.split(path.rstrip("/"))
        points = freebsd_mount_points()
        return path in points or os.path.join(os.path.realpath(parent), base) in points
    out = run(["findmnt", "-rn", "-M", path], timeout=10)
    return out.returncode == 0 and bool(out.stdout.strip())


def freebsd_mount_points() -> set[str]:
    """Mount points from FreeBSD's plain `mount` ("what on /folder (type, options)").
    Not `mount -p` or `-v`: those ask every file system for fresh numbers, which hangs
    while an NFS server is gone."""
    out = run(["mount"], timeout=10)
    found = (re.match(r".* on (/.*) \([^()]*\)$", line) for line in out.stdout.splitlines())
    return {m.group(1) for m in found if m}


def lazy_umount_args() -> list[str]:
    """Detach a busy mount: Linux unmounts lazily; FreeBSD has only a forced unmount."""
    return ["umount", "-f"] if c.system() == "freebsd" else ["umount", "-l"]


def remove_mount_folder(mount_dir: str, tries: int = 6, wait: float = 0.5) -> str:
    """rmdir a former mount folder. Something still mounted there (a window open in it
    while its automount was being stopped can leave systemd's autofs placeholder) is
    unmounted and the rmdir tried again for a few seconds. Returns why it's still
    there, or "" when it's gone."""
    for attempt in range(tries):
        try:
            os.rmdir(mount_dir)
            return ""
        except FileNotFoundError:
            return ""
        except OSError as e:
            if e.errno in (errno.ENOTEMPTY, errno.EEXIST):
                return "it isn't empty"
            if e.errno != errno.EBUSY:
                return e.strerror or str(e)
        if is_mounted(mount_dir):
            run([*lazy_umount_args(), mount_dir], timeout=20)
        if attempt < tries - 1:
            time.sleep(wait)
    return "it's still in use"


# ---------------------------------------------------------------- rclone arguments

def cli_flag_list(flags: list[str]) -> list[str]:
    """Mount options (key=value) as rclone command-line arguments."""
    out = []
    for f in flags:
        key, sep, value = f.partition("=")
        out.append("--" + key.replace("_", "-"))
        if sep:
            out.append(value)
    return out


def cli_flags(flags: list[str]) -> str:
    return " ".join(cli_flag_list(flags))


def remote_spec(name: str, m: Mount) -> str:
    """What rclone mounts: the folder, or the root of its decrypting crypt remote."""
    return f"{c.crypt_section(name, m.dir)}:" if m.crypt else f"{name}:{m.remote}"


def mount_spec(name: str, m: Mount) -> str:
    """remote_spec for a systemd unit, where % starts a specifier."""
    return remote_spec(name, m).replace("%", "%%")
