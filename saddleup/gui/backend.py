"""Everything the GUI does outside itself: reading state, the root helper, ssh, and the
mount system (systemd on Linux, rc.d on FreeBSD, through mountsys).

Backend is the real one. FakeBackend serves sample data for the offscreen smoke test,
for screenshots, and for trying the window on a machine with no connections
(`saddle-up --demo`).

All methods may block, so the GUI calls them from worker threads.
"""

from __future__ import annotations

import getpass
import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import urllib.request
from dataclasses import dataclass

from .. import backup as bk
from .. import vault
from .. import common as c
from .. import filesearch
from .. import mountsys
from ..common import Connection, Mount
from ..sysutil import is_mounted

# Where the root-owned app lives: the RPM's place, then install.sh's
INSTALL_DIRS = ("/usr/libexec/saddle-up", "/usr/local/libexec/saddle-up")


def default_helper() -> str:
    """The helper from the same install as this code, so the two always match; from a
    source tree, whichever install exists."""
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    if here in INSTALL_DIRS:
        return os.path.join(here, "saddle-up-helper")
    for d in INSTALL_DIRS:
        if os.path.exists(os.path.join(d, "saddle-up-helper")):
            return os.path.join(d, "saddle-up-helper")
    return os.path.join(INSTALL_DIRS[0], "saddle-up-helper")


class BackendError(Exception):
    pass


class Cancelled(BackendError):
    pass


@dataclass
class Status:
    state: str          # mounted | ready | connecting | off | failed | not-applied | disabled
    text: str


STATUS_TEXT = {
    "mounted": "Mounted",
    "ready": "Ready (mounts when opened)",
    "connecting": "Connecting…",
    "off": "Off (remote not reachable)",
    "failed": "Failed (see log)",
    "not-applied": "Not applied yet",
    "disabled": "Disabled",
}


def _status(state: str) -> Status:
    return Status(state, STATUS_TEXT[state])


def builtin_askpass() -> str | None:
    """The app's own askpass window (saddle-up-askpass), from the same install or source
    tree as this code; None when it isn't there (saddle-up-cli without the desktop app)."""
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
    for path in (os.path.join(here, "saddle-up-askpass"),
                 os.path.join(here, "bin", "saddle-up-askpass")):
        if os.access(path, os.X_OK):
            return path
    return None


def _askpass() -> str | None:
    """KDE's ksshaskpass when it's there (it can keep the password in KWallet), else the
    app's own window, so desktops without one (stock GNOME) can still ask; other askpass
    programs only as a last resort."""
    path = shutil.which("ksshaskpass") or builtin_askpass()
    if path:
        return path
    for prog in ("ssh-askpass", "lxqt-openssh-askpass"):
        path = shutil.which(prog)
        if path:
            return path
    for path in ("/usr/libexec/openssh/ssh-askpass", "/usr/lib/ssh/ssh-askpass"):
        if os.path.exists(path):
            return path
    return None


AUTH_START = "Paste the following into your remote machine --->"
AUTH_END = "<---End paste"


def parse_authorize_output(text: str) -> str | None:
    """The token JSON that `rclone authorize drive ID SECRET` prints between its markers."""
    if AUTH_START not in (text or ""):
        return None
    body = text.split(AUTH_START, 1)[1].split(AUTH_END, 1)[0].strip()
    try:
        token = json.loads(body)
    except json.JSONDecodeError:
        return None
    if isinstance(token, dict) and token.get("refresh_token") and token.get("access_token"):
        return json.dumps(token, separators=(",", ":"))
    return None


def _one_line_token(token: str) -> str:
    try:
        data = json.loads(token)
    except (TypeError, json.JSONDecodeError):
        raise BackendError("The saved Google sign-in is damaged. Sign in again.") from None
    if not isinstance(data, dict) or not data.get("refresh_token"):
        raise BackendError("The saved Google sign-in is damaged. Sign in again.")
    return json.dumps(data, separators=(",", ":"))


class Backend:
    def __init__(self, helper: str | None = None, paths: c.Paths | None = None):
        self.helper = helper or os.environ.get("SADDLEUP_HELPER") or default_helper()
        self.paths = paths or c.Paths()
        self.mounts = mountsys.current(self.paths)
        self.user = getpass.getuser()
        self.control_dir = os.path.join(
            os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "saddle-up-ssh")
        config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        # The app's own copies of non-SSH remotes, for browsing (drive/ is the old name)
        self.drive_dir = os.path.join(config_home, "saddle-up", "remotes")
        self.old_drive_dir = os.path.join(config_home, "saddle-up", "drive")
        self.elevate = "pkexec"          # the terminal version uses sudo
        self.terminal = False            # True: ssh and sign-in prompts go to the terminal
        self._auth_proc: subprocess.Popen | None = None
        self._auth_lock = threading.Lock()

    # ---------------------------------------------------------- state
    def mode(self) -> str:
        return self.paths.mode()

    def load(self) -> list[Connection]:
        """Raises common.StateLocked if the files are root-only."""
        return c.read_all(self.paths)

    def rclone_installed(self) -> bool:
        return shutil.which("rclone") is not None

    def status(self, mount: Mount) -> Status:
        if not mount.active:
            return _status("disabled")
        state = self.mounts.status(mount.dir)
        text = getattr(self.mounts, "status_text", {}).get(state)
        return Status(state, text) if text else _status(state)

    # ---------------------------------------------------------- root helper
    def run_helper(self, *args: str, data: dict | None = None, timeout: int = 900) -> dict:
        cmd = [self.helper, *args]
        if os.geteuid() != 0 and not os.environ.get("SADDLEUP_NO_PKEXEC"):
            cmd = [self.elevate, *cmd]
        try:
            out = subprocess.run(cmd, input=json.dumps(data or {}), capture_output=True,
                                 text=True, timeout=timeout)
        except FileNotFoundError as e:
            raise BackendError(f"Can't run {cmd[0]}: is the app installed?") from e
        except subprocess.TimeoutExpired as e:
            raise BackendError("The helper took too long and was stopped.") from e
        if cmd[0] in ("pkexec", "sudo") and out.returncode in (1, 126, 127) \
                and not out.stdout.strip():
            raise Cancelled("The password prompt was cancelled."
                            + (f"\n{out.stderr.strip()}" if out.stderr.strip() else ""))
        try:
            result = json.loads(out.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            raise BackendError((out.stderr or out.stdout or "The helper failed.").strip()) from None
        if not result.get("ok"):
            raise BackendError(result.get("error", "The helper failed."))
        return result

    def ensure_deps(self) -> dict:
        return self.run_helper("ensure-deps")

    def fix_permissions(self) -> dict:
        return self.run_helper("fix-permissions")

    # ---------------------------------------------------------- preferences
    def mount_base(self) -> str:
        return c.mount_base()

    def set_mount_base(self, path: str) -> str:
        path = c.validate_mount_base(path)
        settings = c.load_settings()
        if path == c.LOCAL_BASE:
            settings.pop("mount_base", None)
        else:
            settings["mount_base"] = path
        c.save_settings(settings)
        return path

    def make_dir(self, path: str) -> dict:
        return self.run_helper("make-dir", data={"path": path})

    def connection_base_override(self, name: str) -> str | None:
        return c.connection_base_override(name)

    def mount_base_for(self, name: str) -> str:
        """Where this connection's new mounts go: its own folder, else Preferences'."""
        return self.connection_base_override(name) or self.mount_base()

    def set_connection_base(self, name: str, path: str | None) -> None:
        """Set (or with an empty path, clear) a connection's own folder for new mounts."""
        settings = c.load_settings()
        new = c.set_connection_base(settings, name, path)
        if new != settings:
            c.save_settings(new)

    def connection_bases(self) -> dict[str, str]:
        """Every connection's own folder for new mounts: {name: folder}."""
        bases = c.load_settings().get("connection_bases")
        out = {}
        for name in bases if isinstance(bases, dict) else {}:
            folder = c.connection_base_override(name, {"connection_bases": bases})
            if folder:
                out[name] = folder
        return out

    def cleanup_keep(self, exclude: str | None = None) -> dict[str, str]:
        """Folders folder cleanup keeps, with why: the default folder for new mounts and
        each connection's own one (except exclude's, when that connection is going)."""
        keep = {self.mount_base(): c.MOUNT_BASE_KEEP_REASON}
        for name, folder in self.connection_bases().items():
            if name != exclude:
                keep.setdefault(folder, f"it's the Mount folder for '{name}'")
        return keep

    def cleanup_plan(self, dirs: list[str], exclude: str | None = None):
        """(empty folders above dirs that would go, [(folder, why it's kept)])."""
        return c.cleanup_plan(dirs, self.cleanup_keep(exclude))

    def rename_connection_base(self, old: str, new: str) -> None:
        override = self.connection_base_override(old)
        self.set_connection_base(old, None)
        if override:
            self.set_connection_base(new, override)

    def prepare(self, name: str, host: str, port: int, user: str, host_keys: list[str]) -> dict:
        return self.run_helper("prepare-connection", data={
            "name": name, "host": host, "port": port, "user": user, "host_keys": host_keys})

    def apply(self, name: str, mounts: list[Mount],
              crypt_secrets: dict[str, tuple[str, str]] | None = None,
              clean_dirs: list[str] | None = None) -> dict:
        """crypt_secrets: {mount dir: (password, salt)} for encrypted mounts whose
        password is new or changed; others keep the saved one. clean_dirs: removed mount
        folders whose empty parent folders go too."""
        rows = []
        for m in mounts:
            d = m.to_dict()
            if m.crypt and crypt_secrets and m.dir in crypt_secrets:
                secret = crypt_secrets[m.dir]
                if len(secret) == 3:            # a clone: the same as that mount's
                    d["crypt_copy_from"] = secret[2]
                else:
                    d["crypt_password"], d["crypt_salt"] = secret
            rows.append(d)
        data: dict = {"name": name, "mounts": rows}
        if clean_dirs:
            data.update(clean_parents=list(clean_dirs), keep=self.cleanup_keep())
        result = self.run_helper("apply", data=data)
        self.sync_search()
        return result

    def crypt_check(self, conn: Connection, remote: str, mode: str, password: str,
                    salt: str) -> list[str]:
        """Decrypt a folder's listing (and a few bytes of one file) with the app's own
        copy of the connection. Returns some decrypted names; raises if it doesn't work."""
        base = self.user_drive_conf(conn.name)
        if not os.path.exists(base):
            raise BackendError("This computer has no saved copy of the connection to "
                               "check with. Use Edit and save it again.")
        with open(base, encoding="utf-8") as f:
            text = f.read()
        text += "\n" + c.crypt_conf_text("check", conn.name, c.validate_remote_path(remote),
                                         c.validate_crypt(mode), c.obscure(password),
                                         c.obscure(salt) if salt else "")
        out = self._rclone_with(text, None, ["lsf", "-R", "--max-depth", "2", "check:"],
                                timeout=90)
        err = out.stderr.lower()
        names = [n for n in out.stdout.splitlines() if n]
        if out.returncode != 0 or "decrypt" in err or "illegal" in err or "bad" in err \
                or (mode == "standard" and not names):
            raise BackendError("The folder couldn't be decrypted with that password and "
                               "salt (or the file name setting is different)."
                               + (f"\n\n{out.stderr.strip().splitlines()[-1]}"
                                  if out.stderr.strip() else ""))
        files = [n for n in names if not n.endswith("/")]
        if files:
            cat = self._rclone_with(text, None, ["cat", "--count", "64", f"check:{files[0]}"],
                                    timeout=90)
            if cat.returncode != 0:
                raise BackendError("The names decrypt, but the file contents don't: check "
                                   "the password and salt.\n\n"
                                   + (cat.stderr.strip().splitlines() or [""])[-1])
        return names[:8]

    def remove_connection(self, name: str, clean: bool = False) -> dict:
        """clean: also remove the empty folders above its mount folders."""
        data = {"clean_parents": True, "keep": self.cleanup_keep(exclude=name)} if clean else {}
        result = self.run_helper("remove-connection", name, data=data)
        try:
            os.unlink(self.user_drive_conf(name))
        except FileNotFoundError:
            pass
        filesearch.forget(name)
        self.sync_search()
        return result

    # ---------------------------------------------------------- KDE's file search
    def search_available(self) -> bool:
        return filesearch.available()

    def search_state(self) -> dict:
        return filesearch.load_state()

    def set_search_out(self, conn: Connection, mount_dir: str | None, out: bool) -> str:
        """Keep one mount, or (mount_dir None) the whole connection, out of KDE's file
        search, or let it in again. At once, without root. Returns a note, maybe empty."""
        state = filesearch.choose(filesearch.load_state(), conn, mount_dir, out)
        try:
            filesearch.sync(self.load(), state)
            return filesearch.note([mount_dir] if mount_dir else [m.dir for m in conn.mounts],
                                   out)
        except (filesearch.SearchError, OSError, UnicodeDecodeError) as e:
            raise BackendError(f"KDE's file search settings couldn't be changed: {e}") from e

    def copy_search(self, old_dir: str, new_dir: str) -> None:
        """For the terminal's clone; the window's dialog has its own box."""
        filesearch.copy(old_dir, new_dir)

    def sync_search(self) -> None:
        """After mounts changed. Never in the way of the change itself."""
        try:
            filesearch.sync(self.load())
        except (filesearch.SearchError, c.StateLocked, OSError, UnicodeDecodeError):
            pass

    def prepare_drive(self, name: str, client_id: str, secret: str, token: str | None,
                      source: str, team_drive: str = "", source_name: str = "",
                      docs: str = c.DEFAULT_DOCS) -> dict:
        """Saves the root copy (via the helper), then the app's own copy for browsing."""
        if token is None:
            token = self.read_user_conf(name).get("token")
            if not token:
                raise BackendError("Sign in with Google again: this computer has no saved "
                                   "sign-in for the app to browse with.")
        result = self.run_helper("prepare-drive", data={
            "name": name, "client_id": client_id, "client_secret": secret, "token": token,
            "source": source, "team_drive": team_drive, "source_name": source_name,
            "docs": docs})
        self.write_user_conf(name, client_id, secret, token, source, team_drive)
        return result

    def prepare_remote(self, name: str, kind: str, values: dict,
                       token: str | None = None) -> dict:
        """SMB, WebDAV, OneDrive, Dropbox, S3 or B2: root copy via the helper, then the
        app's own copy (the conf text the helper returns)."""
        data = {"name": name, "kind": kind, "values": values}
        if token:
            data["token"] = token
        result = self.run_helper("prepare-remote", data=data)
        self._write_user_text(name, result.get("user_conf", ""))
        return result

    def test(self, name: str) -> dict:
        return self.run_helper("test", name, timeout=600)

    def about(self, conn: Connection) -> dict | None:
        """Storage used/free: {"used","free","total"} in bytes (any may be None), or None
        if the storage can't say. SSH asks df over the user's own ssh."""
        if conn.is_nfs:
            return None             # shares may sit on different pools: no one answer
        if conn.is_ssh:
            path = conn.mounts[0].remote if conn.mounts else "."
            out = self._ssh_script(conn, f"df -Pk -- {shlex.quote(path)} | tail -n 1\n",
                                   interactive=False, timeout=20)
            fields = out.stdout.split()
            if out.returncode != 0 or len(fields) < 4 or not fields[1].isdigit():
                return None
            return {"total": int(fields[1]) * 1024, "used": int(fields[2]) * 1024,
                    "free": int(fields[3]) * 1024}
        conf = self.user_drive_conf(conn.name)
        if not os.path.exists(conf):
            return None
        out = self._rclone_with(None, conf, ["about", "--json", f"{conn.name}:"], timeout=30)
        if out.returncode != 0:
            return None
        try:
            data = json.loads(out.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        return {k: data.get(k) if isinstance(data.get(k), int) else None
                for k in ("total", "used", "free")}

    def adopt_legacy(self) -> dict:
        return self.run_helper("adopt-legacy", timeout=1200)

    def rename(self, old: str, new: str) -> dict:
        result = self.run_helper("rename", data={"old": old, "new": new}, timeout=1200)
        # The app's own browse copy: same remote, new section name
        src = self.user_drive_conf(old)
        if os.path.exists(src):
            with open(src, encoding="utf-8") as f:
                text = f.read()
            text = re.sub(rf"^\[{re.escape(old)}\]$", f"[{new}]", text, flags=re.M)
            self._write_user_text(new, text)
            os.remove(src)
        filesearch.rename(old, new)
        return result

    def adopt_nfs(self, host: str, name: str) -> dict:
        return self.run_helper("adopt-nfs", data={"host": host, "name": name}, timeout=1200)

    @staticmethod
    def nfs_exports(host: str) -> list[str]:
        """The server's export list (showmount; NFSv4-only servers may not answer)."""
        try:
            # FreeBSD's has no --no-headers; the header line is skipped below either way
            quiet = [] if c.system() == "freebsd" else ["--no-headers"]
            out = subprocess.run(["showmount", "-e", *quiet, host],
                                 capture_output=True, text=True, timeout=20)
        except FileNotFoundError:
            raise BackendError(f"showmount isn't installed (it comes with {c.nfs_package()}), so "
                               "type the folder path, e.g. /mnt/pool/share.") from None
        except subprocess.TimeoutExpired:
            raise BackendError(f"{host} didn't answer for its share list.") from None
        if out.returncode != 0:
            raise BackendError("The server didn't list its shares (it may be NFSv4 only), "
                               "so type the folder path, e.g. /mnt/pool/share.")
        return sorted({line.split()[0] for line in out.stdout.splitlines()
                       if line.strip().startswith("/")})

    def _nfs_list(self, conn: Connection, path: str) -> list[str]:
        """Inside one of the connection's shares: its real subfolders (opening it mounts
        it). Above them: the way to the exports, from the server's list and the
        connection's own mounts (TrueNAS often doesn't answer showmount, e.g. over IPv6
        or NFSv4 only)."""
        path = "/" + path.strip("/")
        for m in conn.mounts:
            if not m.active:
                continue
            base = m.remote.rstrip("/") or "/"
            if path == base or path.startswith(base.rstrip("/") + "/"):
                if not self._mounted(m.dir) and not self.reachable(conn.host, 2049):
                    raise BackendError(f"{conn.host} doesn't answer (NFS), so its "
                                       "folders can't be listed now.")
                local = os.path.join(m.dir, os.path.relpath(path, base))
                try:
                    return sorted((e.name for e in os.scandir(local) if e.is_dir()),
                                  key=str.lower)
                except OSError as e:
                    raise BackendError(f"Couldn't open {path}: {e.strerror or e}") from None
        known = {m.remote.rstrip("/") for m in conn.mounts}
        try:
            known |= set(self.nfs_exports(conn.host))
        except BackendError:
            if not known:
                raise
        prefix = path.rstrip("/") + "/"
        names = {e[len(prefix):].split("/")[0] for e in known
                 if e.startswith(prefix) and len(e) > len(prefix)}
        return sorted(names, key=str.lower)

    @staticmethod
    def _mounted(path: str) -> bool:
        """Is something mounted there now (from /proc, without setting off an automount)?"""
        if c.system() == "freebsd":
            return is_mounted(path)
        try:
            with open("/proc/self/mounts", encoding="utf-8") as f:
                return any(line.split()[1] == path and line.split()[2] != "autofs"
                           for line in f if len(line.split()) > 2)
        except OSError:
            return False

    # ---------------------------------------------------------- export / import
    EXPORT_FORMAT = "saddle-up-connections"

    def export_data(self, conns: list[Connection]) -> dict:
        """Connections and mounts, without keys, passwords or sign-ins."""
        out = []
        for conn in conns:
            d = conn.to_dict()
            d.pop("imported", None)
            out.append(d)
        return {"format": self.EXPORT_FORMAT, "version": 1,
                "from": socket.gethostname().split(".")[0], "connections": out}

    def import_data(self, data) -> list[Connection]:
        """Connections from an export file, or from a backup (its secrets are ignored)."""
        try:
            bk.load(data)
        except c.ValidationError as e:
            raise BackendError(str(e)) from None
        conns, problems = [], []
        for d in data.get("connections") or []:
            try:
                conns.append(Connection.from_dict(d if isinstance(d, dict) else {}))
            except (c.ValidationError, KeyError, TypeError, AttributeError) as e:
                problems.append(f"{(d or {}).get('name', '?')}: {e}")
        if problems and not conns:
            raise BackendError("Nothing in the file could be used:\n" + "\n".join(problems))
        return conns

    # ---------------------------------------------------------- backups
    def backup_settings(self) -> dict | None:
        return bk.read_settings(self.paths)

    def backup_state(self) -> dict:
        return bk.read_state(self.paths)

    def backup_scheduled(self) -> bool:
        return self.mounts.backup_scheduled()

    def save_backup_settings(self, settings: dict, run_now: bool = False,
                             passcode: str | None = None) -> dict:
        """passcode: a new one for the secrets. The key pair is made here, as the user,
        so the passcode itself never goes to the root helper."""
        data = {**settings, "run_now": run_now}
        if passcode is not None:
            data["key"] = vault.make_key(passcode)
        return self.run_helper("backup-settings", data=data)

    @staticmethod
    def unlock_backup(data: dict, passcode: str) -> dict:
        return bk.unlock(data, passcode)

    def backup_now(self) -> dict:
        return self.run_helper("backup-run")

    def restore(self, data: dict, names: list[str]) -> dict:
        """Restore connections from a backup with secrets (root), then give the app its
        own copy of each restored cloud or network-storage remote, for browsing."""
        result = self.run_helper("restore", data={"backup": data, "names": names},
                                 timeout=1800)
        kinds = {d.get("name"): d.get("kind", "sftp") for d in data.get("connections", [])
                 if isinstance(d, dict)}
        for name in result.get("restored", []):
            if kinds.get(name, "sftp") == "sftp":
                continue
            conf = bk.files_for(data, name).get(f"{name}.conf", b"").decode("utf-8", "replace")
            self._write_user_text(name, bk.conf_section(conf, name))
        self.sync_search()
        return result

    # ---------------------------------------------------------- Flatpak access
    def _flatpak_global(self) -> str:
        data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(data_home, "flatpak", "overrides", "global")

    @staticmethod
    def flatpak_installed() -> bool:
        return shutil.which("flatpak") is not None

    def flatpak_dirs(self, conns: list[Connection]) -> list[str]:
        """Folders Flatpak apps need: the default mount folder, plus mounts kept anywhere
        else."""
        dirs = [self.mount_base()]
        for conn in conns:
            own = self.connection_base_override(conn.name)
            for d in ([own] if own else []) + [m.dir for m in conn.mounts]:
                if d not in dirs and not any((d + "/").startswith(x + "/") for x in dirs):
                    dirs.append(d)
        return dirs

    def flatpak_granted(self) -> list[str]:
        """Folders every Flatpak app of this user may already use (user-wide override)."""
        try:
            with open(self._flatpak_global(), encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            return []
        section = ""
        for line in lines:
            line = line.strip()
            if line.startswith("["):
                section = line
            elif section == "[Context]" and line.startswith("filesystems="):
                return [x.split(":")[0] for x in line.split("=", 1)[1].split(";")
                        if x and not x.startswith("!")]
        return []

    def flatpak_grant(self, dirs: list[str]) -> None:
        for d in dirs:
            out = subprocess.run(["flatpak", "override", "--user", f"--filesystem={d}"],
                                 capture_output=True, text=True, timeout=60)
            if out.returncode != 0:
                raise BackendError("flatpak override failed: " + out.stderr.strip())

    def flatpak_revoke(self, dirs: list[str]) -> None:
        """Take the folders back out of the user-wide override (flatpak itself can only
        add a 'deny' entry, so the file is edited)."""
        path = self._flatpak_global()
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return
        section, out = "", []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("["):
                section = stripped
            elif section == "[Context]" and stripped.startswith("filesystems="):
                keep = [x for x in stripped.split("=", 1)[1].split(";")
                        if x and x.split(":")[0] not in dirs]
                if not keep:
                    continue
                line = "filesystems=" + ";".join(keep) + ";"
            out.append(line)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".saddle-up-")
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(out) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)

    # ---------------------------------------------------------- the app's remote copies
    def user_drive_conf(self, name: str) -> str:
        name = c.validate_name(name)
        path = os.path.join(self.drive_dir, name + ".conf")
        old = os.path.join(self.old_drive_dir, name + ".conf")
        if not os.path.exists(path) and os.path.exists(old):
            try:
                os.makedirs(self.drive_dir, mode=0o700, exist_ok=True)
                os.replace(old, path)
            except OSError:
                return old
        return path

    def _write_user_text(self, name: str, text: str) -> None:
        if not text:
            return
        os.makedirs(self.drive_dir, mode=0o700, exist_ok=True)
        os.chmod(self.drive_dir, 0o700)
        fd, tmp = tempfile.mkstemp(dir=self.drive_dir, prefix=".tmp-")
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, os.path.join(self.drive_dir, c.validate_name(name) + ".conf"))

    def write_user_conf(self, name: str, client_id: str, secret: str, token: str,
                        source: str, team_drive: str = "") -> None:
        text = c.drive_conf_text(name, c.validate_client_id(client_id),
                                 c.validate_client_secret(secret), _one_line_token(token),
                                 *c.validate_drive_source(source, team_drive))
        self._write_user_text(name, text)          # mkstemp files are 0600 already

    def read_user_conf(self, name: str) -> dict[str, str]:
        try:
            return c.read_conf(self.user_drive_conf(name))
        except OSError:
            return {}

    def authorize(self, client_id: str, secret: str, kind: str = "drive") -> str:
        """Sign-in in the browser (rclone authorize). Returns the token JSON.

        Google Drive needs the user's own client ID; OneDrive and Dropbox may use
        rclone's own when none is given."""
        if kind == "drive":
            cmd = ["rclone", "authorize", "drive", c.validate_client_id(client_id),
                   c.validate_client_secret(secret)]
        elif kind in ("onedrive", "dropbox"):
            cmd = ["rclone", "authorize", kind]
            if client_id:
                st = c.STORAGE_TYPES[kind]
                cmd += [st.fields[0].clean(client_id), st.fields[1].clean(secret)]
        else:
            raise BackendError(f"{kind} has no browser sign-in.")
        try:
            with self._auth_lock:
                self._auth_proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL,
                    stderr=None if self.terminal else subprocess.PIPE)
            try:
                out, err = self._auth_proc.communicate(timeout=600)
            except subprocess.TimeoutExpired:
                self._auth_proc.kill()
                self._auth_proc.communicate()
                raise BackendError("Signing in took too long and was stopped.") from None
            code = self._auth_proc.returncode
        except FileNotFoundError as e:
            raise BackendError("rclone isn't installed yet.") from e
        finally:
            with self._auth_lock:
                self._auth_proc = None
        if code < 0:
            raise Cancelled("Signing in was cancelled.")
        token = parse_authorize_output(out)
        if not token:
            tail = (err or out).strip().splitlines()[-3:]
            raise BackendError("The sign-in didn't finish." + ("\n\n" + "\n".join(tail)
                                                                if tail else ""))
        return token

    @staticmethod
    def onedrive_drive(token: str) -> dict:
        """The signed-in account's own OneDrive: {"drive_id","drive_type","drive_label"}."""
        try:
            access = json.loads(token)["access_token"]
        except (json.JSONDecodeError, KeyError, TypeError):
            raise BackendError("The OneDrive sign-in didn't return a usable token.") from None
        req = urllib.request.Request("https://graph.microsoft.com/v1.0/me/drive",
                                     headers={"Authorization": f"Bearer {access}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except (OSError, json.JSONDecodeError) as e:
            raise BackendError(f"Couldn't look up your OneDrive: {e}") from None
        kind = data.get("driveType", "personal")
        owner = ((data.get("owner") or {}).get("user") or {}).get("displayName", "")
        label = c.clean_label(f"{'Business' if kind == 'business' else 'Personal'}"
                              + (f" ({owner})" if owner else ""))
        return {"drive_id": str(data.get("id", "")), "drive_type": kind, "drive_label": label}

    def cancel_authorize(self) -> None:
        with self._auth_lock:
            if self._auth_proc and self._auth_proc.poll() is None:
                self._auth_proc.terminate()

    def _rclone_with(self, conf_text: str | None, conf_path: str | None,
                     args: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
        """Runs rclone as the user with a conf: the app's saved copy, or a temporary one."""
        tmp = None
        try:
            if conf_text is not None:
                fd, tmp = tempfile.mkstemp(prefix="saddle-up-", suffix=".conf",
                                           dir=os.environ.get("XDG_RUNTIME_DIR") or None)
                with os.fdopen(fd, "w") as f:
                    f.write(conf_text)
                conf_path = tmp
            try:
                return subprocess.run(["rclone", "--config", conf_path, *args],
                                      capture_output=True, text=True, timeout=timeout,
                                      stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired as e:
                raise BackendError("The storage didn't answer in time.") from e
            except FileNotFoundError as e:
                raise BackendError("rclone isn't installed yet.") from e
        finally:
            if tmp:
                os.unlink(tmp)

    def shared_drives(self, client_id: str, secret: str, token: str | None,
                      name: str | None = None) -> list[tuple[str, str]]:
        """(id, name) of the shared drives the account can see, using a new sign-in
        token or (token None) the connection's saved copy."""
        remote = "sharedrives"
        if token is None:
            saved = self.read_user_conf(name or "")
            token = saved.get("token")
            if not token:
                return []
        text = c.drive_conf_text(remote, c.validate_client_id(client_id),
                                 c.validate_client_secret(secret), _one_line_token(token),
                                 "my-drive")
        out = self._rclone_with(text, None, ["backend", "drives", remote + ":"])
        if out.returncode != 0:
            raise BackendError("Couldn't list the shared drives: "
                               + (out.stderr.strip().splitlines() or ["rclone failed"])[-1])
        try:
            drives = json.loads(out.stdout or "[]")
        except json.JSONDecodeError:
            return []
        return [(d["id"], d.get("name") or d["id"]) for d in drives
                if isinstance(d, dict) and c.TEAM_DRIVE_RE.match(str(d.get("id", "")))]

    def _drive_list(self, conn: Connection, path: str) -> list[str]:
        conf = self.user_drive_conf(conn.name)
        if not os.path.exists(conf):
            raise BackendError("This computer has no saved copy of the settings for "
                               f"'{conn.name}' to browse with. Use Edit and save it again "
                               "(with its password or sign-in).")
        out = self._rclone_with(None, conf, ["lsf", "--dirs-only", "--max-depth", "1",
                                             f"{conn.name}:{path}"])
        if out.returncode != 0:
            last = (out.stderr.strip().splitlines() or ["rclone failed"])[-1]
            if "directory not found" in last:
                raise BackendError(f"{path} doesn't exist or can't be opened.")
            raise BackendError("Couldn't list the folder: " + last)
        return sorted((d.rstrip("/") for d in out.stdout.splitlines() if d.strip("/")),
                      key=str.lower)

    # ---------------------------------------------------------- host keys
    @staticmethod
    def reachable(host: str, port: int, timeout: float = 3.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    @staticmethod
    def hostspec(host: str, port: int) -> str:
        return host if port == 22 else f"[{host}]:{port}"

    def known_host_lines(self, host: str, port: int) -> list[str]:
        """Host key lines the user already trusts for this host ([] if none)."""
        known = os.path.expanduser("~/.ssh/known_hosts")
        if not os.path.exists(known):
            return []
        out = subprocess.run(["ssh-keygen", "-F", self.hostspec(host, port), "-f", known],
                             capture_output=True, text=True, timeout=10)
        return [l for l in out.stdout.splitlines() if l and not l.startswith("#")]

    def keyscan(self, host: str, port: int) -> list[str]:
        out = subprocess.run(["ssh-keyscan", "-p", str(port), host], capture_output=True,
                             text=True, timeout=30)
        lines = [l for l in out.stdout.splitlines() if l and not l.startswith("#")]
        if not lines:
            raise BackendError(f"Couldn't fetch the host key from {self.hostspec(host, port)}.")
        return lines

    @staticmethod
    def fingerprints(lines: list[str]) -> list[str]:
        with tempfile.NamedTemporaryFile("w", suffix=".keys") as f:
            f.write("\n".join(lines) + "\n")
            f.flush()
            out = subprocess.run(["ssh-keygen", "-lf", f.name], capture_output=True,
                                 text=True, timeout=10)
        return [l for l in out.stdout.splitlines() if l]

    # ---------------------------------------------------------- ssh as the user
    def _ssh(self, conn: Connection, command: str, input_text: str | None = None,
             timeout: int = 60, interactive: bool = True) -> subprocess.CompletedProcess:
        """ssh as the user, sharing one connection so a password is asked only once."""
        os.makedirs(self.control_dir, mode=0o700, exist_ok=True)
        env = dict(os.environ)
        askpass = None if self.terminal else _askpass()
        opts = ["-o", f"UserKnownHostsFile={self.paths.known_hosts(conn.name)}",
                "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
                "-o", "ControlMaster=auto", "-o", f"ControlPath={self.control_dir}/%C",
                "-o", "ControlPersist=120"]
        if interactive and askpass:
            env.update(SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force")
        elif interactive and self.terminal:
            pass                         # ssh asks on the terminal (/dev/tty)
        else:
            opts += ["-o", "BatchMode=yes"]
        cmd = ["ssh", *opts, "-p", str(conn.port), f"{conn.user}@{conn.host}", command]
        try:
            return subprocess.run(cmd, input=input_text, capture_output=True, text=True,
                                  timeout=timeout, env=env, stdin=None if input_text else
                                  subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise BackendError(f"{conn.host} didn't answer in time.") from e

    def _ssh_script(self, conn: Connection, script: str, **kw) -> subprocess.CompletedProcess:
        """Runs a POSIX sh script on the remote. It's sent to sh's input, because the
        user's login shell there may not be sh-like: zsh (TrueNAS) stops when a pattern
        like .* matches nothing, and csh and fish have a syntax of their own."""
        return self._ssh(conn, "sh", input_text=script, **kw)

    def _login_error(self, conn: Connection, what: str, stderr: str, use: str) -> str:
        """The message for a failed ssh as the user. When the remote refused the login, it
        says which of the two keys that was, since the connection's own key can be fine.
        use: "browse", "add" or "remove"."""
        err = stderr.strip()
        text = f"{what}: {err or 'ssh failed'}"
        refused = re.search(r"Permission denied \(([^)]*)\)", err)
        if not refused and "Too many authentication failures" not in err:
            return text
        login = f"{conn.user}@{conn.host}"
        text += ("\n\nSSH connections use two keys, each added on the remote separately:\n"
                 f"  1. Your own SSH key, to log in as {login}. Used to browse folders and to "
                 "add or remove key 2. This is the one that was refused.\n"
                 f"  2. The key Saddle Up made for '{conn.name}'. Used only by the mounts.")
        if use == "remove":
            return text
        if refused and "password" not in refused[1] and "keyboard" not in refused[1]:
            text += f"\n\n{conn.host} doesn't take passwords here, so key 1 has to be added first."
        pubs = sorted(glob.glob(os.path.expanduser("~/.ssh/*.pub")))
        if pubs:
            text += ("\n\nTo fix key 1, add your public key as its own line in "
                     f"{login}:~/.ssh/authorized_keys (on a NAS, in that user's settings), "
                     "keeping the lines already there. Public keys on this computer:\n"
                     + "\n".join(f"    {p}" for p in pubs))
        else:
            text += ("\n\nTo fix key 1, make a key with 'ssh-keygen -t ed25519' (there's none "
                     "in ~/.ssh on this computer), then add its .pub line to "
                     f"{login}:~/.ssh/authorized_keys (on a NAS, in that user's settings), "
                     "keeping the lines already there.")
        port = "" if conn.port == 22 else f"-p {conn.port} "
        text += f"\nCheck it with: ssh {port}{login}"
        if use == "browse":
            text += ("\n\nOr skip browsing, which needs only key 2: "
                     + (f"saddle-up-cli add-mount {conn.name} /remote/folder" if self.terminal
                        else "type the remote folder's path and press Enter. It's "
                        "kept even though it can't be listed."))
        return text

    # Edits ~/.ssh/authorized_keys on the remote. The key line is filled in quoted. Lines holding
    # the same key, and older keys this app made for the same connection on this computer
    # ("restrict ... rclone-<name>@<host>" with the same comment), are dropped; in "add"
    # mode the key line is then appended. The file is rewritten in place (cat >) so its
    # owner, mode and SELinux label stay. Prints the number of dropped lines.
    AUTH_KEYS_SCRIPT = r"""umask 077; mode=%s; f="$HOME/.ssh/authorized_keys"; L=%s
if [ ! -f "$f" ]; then [ "$mode" = add ] || { echo 0; exit 0; }; mkdir -p "$HOME/.ssh"; : > "$f"; fi
t="$f.saddle-up-$$"
L="$L" awk -v out="$t" 'BEGIN { n = split(ENVIRON["L"], k, " ")
    for (i = 1; i < n; i++) if (k[i] ~ /^(ssh-|ecdsa-|sk-)/) { blob = k[i + 1]; break }
    cmt = k[n]; if (cmt !~ /^rclone-[A-Za-z0-9_.-]+@/) cmt = "" }
  { drop = 0
    for (i = 1; i <= NF; i++) if (blob != "" && $i == blob) drop = 1
    if (cmt != "" && $NF == cmt && $1 ~ /^restrict/) drop = 1
    if (drop) d++; else print > out }
  END { close(out); print d + 0 }' "$f" || { rm -f "$t"; exit 1; }
[ -f "$t" ] || : > "$t"
[ "$mode" = add ] && printf '%%s\n' "$L" >> "$t"
cat "$t" > "$f" && rm -f "$t"
"""

    def _auth_keys(self, conn: Connection, publine: str, mode: str, what: str) -> int:
        out = self._ssh_script(conn, self.AUTH_KEYS_SCRIPT % (mode, shlex.quote(publine.strip())),
                               timeout=180)
        if out.returncode != 0:
            raise BackendError(self._login_error(
                conn, f"Couldn't {what} the key on the remote",
                out.stderr.strip() or f"ssh exited with code {out.returncode}", mode))
        try:
            return int(out.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 0

    def install_pubkey(self, conn: Connection, publine: str) -> int:
        """Add the key, replacing older keys of this connection. Returns how many went."""
        return self._auth_keys(conn, publine, "add", "add")

    def remove_pubkey(self, conn: Connection, publine: str) -> int:
        """Remove the key (and older ones of this connection). Returns how many went."""
        return self._auth_keys(conn, publine, "remove", "remove")

    def local_pubkey(self, name: str) -> str | None:
        try:
            with open(self.paths.key(name) + ".pub") as f:
                return f.read().strip() or None
        except OSError:
            return None

    def remote_home(self, conn: Connection) -> str:
        if not conn.is_ssh:
            return "/"
        out = self._ssh(conn, "pwd")
        if out.returncode != 0:
            raise BackendError(self._login_error(conn, "Couldn't log in to browse",
                                                 out.stderr, "browse"))
        return out.stdout.strip() or "/"

    def list_dirs(self, conn: Connection, path: str) -> list[str]:
        """Subfolder names of a remote folder (hidden ones included), sorted."""
        if conn.is_nfs:
            return self._nfs_list(conn, path)
        if not conn.is_ssh:
            return self._drive_list(conn, path)
        script = (f"cd -- {shlex.quote(path)} || exit 3\nfor d in * .*; do "
                  'case "$d" in .|..) continue;; esac; [ -d "$d" ] && printf "%s\\n" "$d"; done\n'
                  "exit 0\n")
        out = self._ssh_script(conn, script)
        if out.returncode == 3:
            raise BackendError(f"{path} doesn't exist or can't be opened.")
        if out.returncode != 0:
            raise BackendError(self._login_error(
                conn, "Couldn't list the folder",
                out.stderr.strip() or f"ssh exited with code {out.returncode}", "browse"))
        return sorted((d for d in out.stdout.splitlines() if d), key=str.lower)

    # ---------------------------------------------------------- mounts
    def start(self, mount: Mount) -> None:
        # Mount systems that need root for this (rc.d) ask the way the app does:
        # pkexec in the window, sudo in saddle-up-cli
        self.mounts.elevate = self.elevate
        try:
            self.mounts.start(mount.dir)
        except (RuntimeError, OSError) as e:
            raise BackendError(str(e)) from None

    def stop(self, mount: Mount) -> None:
        self.mounts.elevate = self.elevate
        try:
            self.mounts.stop(mount.dir)
        except (RuntimeError, OSError) as e:
            raise BackendError(str(e)) from None

    def logs(self, conn: Connection, mount: Mount) -> str:
        text = self.mounts.user_logs(mount.dir)
        if text:
            return text
        # The user may not be allowed to read the system log: ask the helper
        return self.run_helper("logs", conn.name, mount.dir)["log"] or "(no log entries)"


class FakeBackend(Backend):
    """Sample data, no system access. Used by --demo and the smoke test."""

    TREE = {
        "/home/alex": ["Documents", "Downloads", "projects", "screenshots", ".cache", ".config"],
        "/home/alex/projects": ["notes", "scripts"],
        "/home/alex/projects/notes": ["drafts", "ideas", "recipes"],
        "/mnt": ["data", "media"],
        "/mnt/data": ["camera", "documents", "images", "projects"],
        "/mnt/media": ["movies", "music", "tv"],
    }
    DRIVE_TREE = {
        "/": ["3D Prints", "Documents", "Photos", "Taxes"],
        "/3D Prints": ["Benchy tests", "Enclosure", "Printer upgrades"],
    }

    def __init__(self):
        super().__init__(helper="/nonexistent", paths=c.Paths(root="/nonexistent"))
        self.user = "alex"                   # not the real account, for screenshots
        self.connections = [
            Connection("laptop", "192.168.1.20", 22, "alex", [
                Mount("/var/mnt/laptop", "/home/alex", False, "10s"),
                Mount("/var/mnt/notes", "/home/alex/projects/notes", True, "30s"),
            ]),
            Connection("gdrive", c.GOOGLE_HOST, c.GOOGLE_PORT, "", [
                Mount("/var/mnt/3D-Prints", "/3D Prints", False, "1m"),
            ], kind="drive", source="my-drive",
                client_id="123456789-demo.apps.googleusercontent.com"),
            Connection("nas", "192.168.1.10", 22, "alex", [
                Mount("/var/mnt/camera", "/mnt/data/camera", False, "30s"),
                Mount("/var/mnt/movies", "/mnt/media/movies", True, "5m"),
            ]),
            Connection("office-pc", "192.168.1.50", 445, "", [
                Mount("/var/mnt/scans", "/scans", False, "30s", "1G"),
            ], kind="smb", details={"host": "192.168.1.50", "port": "445", "user": "alex",
                                    "domain": "WORKGROUP"}),
        ]
        self.states = {"/var/mnt/3D-Prints": "mounted", "/var/mnt/laptop": "mounted", "/var/mnt/notes": "ready",
                       "/var/mnt/camera": "off", "/var/mnt/movies": "failed",
                       "/var/mnt/scans": "ready"}

    def mode(self):
        return "automount"

    def load(self):
        out = []
        for x in self.connections:
            d = x.to_dict()
            d["mounts"] = [Mount(**m) for m in d["mounts"]]
            out.append(Connection(**d))
        return out

    def rclone_installed(self):
        return True

    _demo_search: dict = {"connections": [], "mounts": [], "added": []}

    def search_available(self):
        return True

    def search_state(self):
        return self._demo_search

    def set_search_out(self, conn, mount_dir, out):
        self._demo_search = filesearch.choose(self._demo_search, conn, mount_dir, out)
        return ""

    def sync_search(self):
        pass

    def status(self, mount):
        return _status(self.states.get(mount.dir, "not-applied") if mount.active
                       else "disabled")

    def run_helper(self, *args, data=None, timeout=900):
        raise BackendError("Demo mode: nothing is changed.")

    # Preferences stay in memory: the demo doesn't touch the real settings file
    _demo_base = c.LOCAL_BASE

    def mount_base(self):
        return self._demo_base

    def set_mount_base(self, path):
        self._demo_base = c.validate_mount_base(path)
        return self._demo_base

    def make_dir(self, path):
        return {"path": c.validate_mount_base(path)}

    _demo_bases: dict = {}

    def connection_base_override(self, name):
        return self._demo_bases.get(name)

    def connection_bases(self):
        return dict(self._demo_bases)

    def set_connection_base(self, name, path):
        self._demo_bases = dict(c.set_connection_base(
            {"connection_bases": self._demo_bases}, name, path).get("connection_bases", {}))

    def reachable(self, host, port, timeout=3.0):
        return True

    def known_host_lines(self, host, port):
        return [f"{host} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"]

    def remote_home(self, conn):
        if not conn.is_ssh:
            return "/"
        return "/home/alex" if conn.name == "laptop" else "/mnt"

    def list_dirs(self, conn, path):
        if conn.kind == "nfs":
            return {"/": ["mnt"], "/mnt": ["data", "media"], "/mnt/data": ["camera", "documents"],
                    "/mnt/media": ["movies", "tv"]}.get(path.rstrip("/") or "/", [])
        if conn.kind == "smb":
            return {"/": ["media", "scans"]}.get(path.rstrip("/") or "/", [])
        if not conn.is_ssh:
            return self.DRIVE_TREE.get(path.rstrip("/") or "/", [])
        return self.TREE.get(path.rstrip("/") or "/", [])

    def read_user_conf(self, name):
        return {}

    def shared_drives(self, client_id, secret, token, name=None):
        return [("0AbCdEfGhIjKlMnOpQ", "Family")]

    def authorize(self, client_id, secret, kind="drive"):
        raise BackendError("Demo mode: nothing is changed.")

    def crypt_check(self, conn, remote, mode, password, salt):
        return ["Taxes 2025/", "Photos/", "notes.txt"]

    def adopt_nfs(self, host, name):
        raise BackendError("Demo mode: nothing is changed.")

    def about(self, conn):
        if conn.is_nfs:
            return None
        return {"total": 16 * 1024 ** 3, "used": 9 * 1024 ** 3 + 300 * 1024 ** 2,
                "free": 6 * 1024 ** 3 + 700 * 1024 ** 2}

    def test(self, name):
        conn = next(x for x in self.connections if x.name == name)
        return {"name": name, "works": True, "error": "",
                "folders": [{"dir": m.dir, "remote": m.remote, "ok": True, "error": ""}
                            for m in conn.mounts]}

    def install_pubkey(self, conn, publine):
        raise BackendError("Demo mode: nothing is changed.")

    remove_pubkey = install_pubkey

    def start(self, mount):
        self.states[mount.dir] = "mounted"

    def stop(self, mount):
        self.states[mount.dir] = "ready"

    def logs(self, conn, mount):
        return ("2026-12-21T21:14:02 desktop systemd[1]: Mounting rclone SFTP Mount…\n"
                "2026-12-21T21:14:03 desktop rclone[4121]: NOTICE: mounted\n")
