"""Small root-side tools shared by the helper and the mount systems: running commands,
writing files atomically, and the rclone command-line pieces every mount system uses."""

from __future__ import annotations

import os
import subprocess
import tempfile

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
    out = run(["findmnt", "-rn", "-M", path], timeout=10)
    return out.returncode == 0 and bool(out.stdout.strip())


# ---------------------------------------------------------------- rclone arguments

def cli_flags(flags: list[str]) -> str:
    out = []
    for f in flags:
        key, sep, value = f.partition("=")
        out.append("--" + key.replace("_", "-"))
        if sep:
            out.append(value)
    return " ".join(out)


def mount_spec(name: str, m: Mount) -> str:
    """What rclone mounts: the folder, or the root of its decrypting crypt remote."""
    spec = f"{c.crypt_section(name, m.dir)}:" if m.crypt else f"{name}:{m.remote}"
    return spec.replace("%", "%%")
