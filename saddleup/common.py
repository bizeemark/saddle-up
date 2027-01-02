"""Shared paths, validation and state reading for Saddle Up.

Standard library only: the root helper imports this module too.

The on-disk layout matches the terminal script installer-rclone-sftp-mount.sh, so
that script and this app manage the same connections:

    /etc/rclone/<name>.conf            rclone remote [<name>] (type sftp)
    /etc/rclone/id_ed25519_<name>      the connection's own SSH key (+ .pub)
    /etc/rclone/known_hosts_<name>     the pinned host key
    /etc/rclone/<name>.mounts          one mount per line: dir, remote, ro, refresh, cache,
                                       encryption, hide, idle minutes, disabled,
                                       at startup (TSV)

Other storage types (Google Drive, SMB, WebDAV, OneDrive, Dropbox, S3, Backblaze B2; made
by this app only) have no key or known_hosts. Their <name>.conf holds a password or
sign-in token, so it's root-only (0600), and a public <name>.info says what the
connection is. The app browses with its own copy of the conf in
~/.config/saddle-up/remotes/<name>.conf (yours, 0600):

    /etc/rclone/<name>.conf            [<name>] type drive/smb/..., password or token
    /etc/rclone/<name>.info            kind, source (my-drive, shared-with-me, shared-drive),
                                       docs (links, web, office, hide)...
    /var/cache/rclone-<name>           rclone's VFS cache
    /etc/NetworkManager/dispatcher.d/99-rclone-<name>
    /etc/systemd/system/saddle-up-<ssh|smb|nfs>-<name>.service
                                       runs that script's watch loop (Linux)
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

LOCAL_BASE = "/var/mnt"
DEFAULT_REFRESH = "30s"
# Minutes without use before an on-demand mount is unmounted; 0 = never
IDLE_CHOICES = (10, 20, 30, 60, 90, 0)
IDLE_OLD = 10                   # mounts saved without the setting keep what they had
IDLE_NEW = 0                    # new mounts: a file manager can cancel its listing while
                                # a folder mounts ("Loading canceled" in Dolphin)
CACHE_MAX = "2G"
CACHE_RE = re.compile(r"^[1-9][0-9]{0,4}[MG]$")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$")
REFRESH_RE = re.compile(r"^[0-9]{1,5}(ms|s|m|h)$")
MOUNT_DIR_RE = re.compile(r"^/[A-Za-z0-9._@+/-]+$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,200}\.apps\.googleusercontent\.com$")
CLIENT_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{8,100}$")
TEAM_DRIVE_RE = re.compile(r"^[A-Za-z0-9_-]{4,100}$")

# Where Drive mounts check the network is up (the dispatcher's reachability test)
GOOGLE_HOST, GOOGLE_PORT = "www.googleapis.com", 443
DRIVE_SOURCES = {"my-drive": "My Drive", "shared-with-me": "Shared with me",
                 "shared-drive": "Shared drive"}
# How Google Docs, Sheets and Slides appear in a Drive mount: (rclone mount option, label)
DOCS_FORMATS = {
    "links": ("drive_export_formats=desktop", "Browser links (open in your web browser)"),
    "web": ("drive_export_formats=link.html", "Browser links as web pages (.link.html)"),
    "office": ("", "Office files (.docx, .xlsx, .pptx)"),
    "hide": ("drive_skip_gdocs", "Hide them (open them at drive.google.com)"),
}
DEFAULT_DOCS = "links"

# Folders that can't be used as a mount point themselves
SYSTEM_DIRS = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/media", "/mnt",
    "/opt", "/proc", "/root", "/run", "/sbin", "/srv", "/sys", "/tmp", "/usr", "/var",
    "/var/mnt", "/var/home", "/var/lib", "/var/log", "/var/cache",
}
# ...and nothing may be mounted anywhere inside these
SYSTEM_TREES = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/run",
                "/sbin", "/sys", "/usr")


class ValidationError(ValueError):
    """Input that the app and the helper refuse."""


# ---------------------------------------------------------------- paths

def app_version() -> str:
    """The version to show: the package's full version-release (saddleup/_build.py,
    written by the RPM build or install.sh), else the plain version from the source."""
    try:
        from . import _build
        return _build.VERSION
    except ImportError:
        from . import __version__
        return __version__


def system() -> str:
    """'freebsd' or 'linux': which mount system and tools this computer has. Test hook:
    SADDLEUP_PLATFORM picks one, only together with SADDLEUP_ROOT and never for root."""
    forced = os.environ.get("SADDLEUP_PLATFORM", "")
    if forced in ("freebsd", "linux") and _root_prefix():
        return forced
    return "freebsd" if sys.platform.startswith("freebsd") else "linux"


def is_debian() -> bool:
    """Debian, Ubuntu and what's built on them: apt, and other package names."""
    return system() == "linux" and os.path.exists(_root_prefix() + "/etc/debian_version")


def nfs_package() -> str:
    """The package with mount.nfs and showmount."""
    return "nfs-common" if is_debian() else "nfs-utils"


def _root_prefix() -> str:
    """Test hook: SADDLEUP_ROOT relocates every system path, but never for root."""
    prefix = os.environ.get("SADDLEUP_ROOT", "")
    if prefix and os.geteuid() != 0:
        return prefix.rstrip("/")
    return ""


class Paths:
    def __init__(self, root: str | None = None):
        r = _root_prefix() if root is None else root
        self.root = r
        self.rclone_dir = r + "/etc/rclone"
        self.systemd_dir = r + "/etc/systemd/system"
        self.dispatch_dir = r + "/etc/NetworkManager/dispatcher.d"
        self.cache_base = r + "/var/cache"
        self.ostree_flag = r + "/run/ostree-booted"
        self.mount_helper = r + "/usr/sbin/mount.rclone"
        # Ubuntu's AppArmor rules for FUSE mounts, and the file it keeps for local additions
        self.fuse_profile = r + "/etc/apparmor.d/fusermount3"
        self.fuse_local = r + "/etc/apparmor.d/local/fusermount3"
        # FreeBSD: one rc.d script per mount, its log, and its supervisor's pid file
        self.rc_dir = r + "/usr/local/etc/rc.d"
        self.log_dir = r + "/var/log/saddle-up"
        self.run_dir = r + "/var/run"
        self.cron_dir = r + "/usr/local/etc/cron.d"
        # Saddle Up's own state (the last backup's result)
        self.state_dir = r + ("/var/db/saddle-up" if system() == "freebsd"
                              else "/var/lib/saddle-up")

    def conf(self, name: str) -> str:
        return f"{self.rclone_dir}/{name}.conf"

    def key(self, name: str) -> str:
        return f"{self.rclone_dir}/id_ed25519_{name}"

    def known_hosts(self, name: str) -> str:
        return f"{self.rclone_dir}/known_hosts_{name}"

    def info(self, name: str) -> str:
        return f"{self.rclone_dir}/{name}.info"

    def mounts_file(self, name: str) -> str:
        return f"{self.rclone_dir}/{name}.mounts"

    def cache_dir(self, name: str) -> str:
        return f"{self.cache_base}/rclone-{name}"

    def dispatcher(self, name: str) -> str:
        return f"{self.dispatch_dir}/99-rclone-{name}"

    def mode(self) -> str:
        """'service' (always on) on FreeBSD and Atomic Fedora (read-only /usr),
        otherwise 'automount'."""
        if system() == "freebsd":
            return "service"
        return "service" if os.path.exists(self.ostree_flag) else "automount"


# ---------------------------------------------------------------- validation

def validate_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValidationError(
            "Connection names use lowercase letters, digits, - and _ (up to 32), "
            "starting with a letter or digit.")
    return name


def validate_host(host: str) -> str:
    if not isinstance(host, str) or not HOST_RE.match(host):
        raise ValidationError("The remote address should be an IP address or hostname.")
    return host


def validate_port(port) -> int:
    try:
        p = int(port)
    except (TypeError, ValueError):
        raise ValidationError("The SSH port must be a number.") from None
    if not 1 <= p <= 65535:
        raise ValidationError("The SSH port must be between 1 and 65535.")
    return p


def validate_user(user: str) -> str:
    if not isinstance(user, str) or not USER_RE.match(user):
        raise ValidationError(f"'{user}' isn't a valid user name.")
    return user


def validate_refresh(refresh: str) -> str:
    if not isinstance(refresh, str) or not REFRESH_RE.match(refresh):
        raise ValidationError(
            "The refresh time looks like 10s, 30s, 1m or 5m.")
    return refresh


def validate_idle(value) -> int:
    """Minutes before an idle mount is unmounted, 0 for never. Takes "never" too."""
    text = str(value).strip().lower()
    minutes = 0 if text == "never" else int(text) if re.fullmatch(r"[0-9]{1,3}", text) else -1
    if minutes not in IDLE_CHOICES:
        raise ValidationError("Unmount when idle is one of "
                              + ", ".join(str(i) for i in IDLE_CHOICES if i)
                              + " (minutes) or never.")
    return minutes


def idle_label(minutes: int) -> str:
    return f"After {minutes} minutes" if minutes else "Never"


def idle_note(m: "Mount") -> str:
    """For a mount's list of options."""
    if m.idle:
        return f"at startup, idle {m.idle}m" if m.startup else f"idle {m.idle}m"
    return "stays mounted" if m.startup else "stays mounted once opened"


def startup_note(m: "Mount") -> str:
    """For an NFS mount's list of options (it has no idle setting)."""
    return "at startup" if m.startup else ""


def has_startup(mode: str, kind: str) -> bool:
    """Whether Mount at startup applies: mounts made when opened, that is rclone ones
    on regular Fedora and NFS ones on any Linux (it mounts NFS itself, Atomic too). On
    FreeBSD every mount is an always-on service."""
    return mode == "automount" or (kind == "nfs" and system() != "freebsd")


def startup_default(idle: int) -> bool:
    """Mounts saved before the Mount at startup setting: those that never unmount when
    idle were made at startup, the others when first opened."""
    return idle == 0


def startup_column(m: "Mount") -> str:
    """The .mounts file's at-startup column: empty when it's what the idle setting
    implies, so files written before the setting read back the same."""
    return "" if m.startup == startup_default(m.idle) else ("yes" if m.startup else "no")


def validate_cache(size: str) -> str:
    if not isinstance(size, str) or not CACHE_RE.match(size.strip().upper()):
        raise ValidationError("The cache size looks like 500M, 2G or 10G.")
    return size.strip().upper()


CRYPT_MODES = {"standard": "File names encrypted too", "off": "Only the contents encrypted"}


def validate_crypt(mode: str) -> str:
    if mode not in ("", *CRYPT_MODES):
        raise ValidationError(f"Unknown encryption setting '{mode}'.")
    return mode


def hidden_paths(m: "Mount", mounts: list["Mount"]) -> list[str]:
    """Remote folders inside m that another of the connection's mounts decrypts,
    relative to m's remote folder (for m.hide_crypt)."""
    if not m.hide_crypt or m.crypt:
        return []
    base = m.remote.rstrip("/")
    out = []
    for other in mounts:
        if other is m or not other.crypt:
            continue
        if other.remote.startswith(base + "/"):
            out.append(other.remote[len(base):])
    return sorted(set(out))


def glob_escape(path: str) -> str:
    """A literal path in an rclone filter rule."""
    return re.sub(r"([\\*?\[\]{}])", r"\\\1", path)


def crypt_section(name: str, mount_dir: str) -> str:
    """The rclone remote that decrypts one mount: <name>--<8 hex of its folder>."""
    import hashlib
    return f"{name}--{hashlib.sha1(mount_dir.encode()).hexdigest()[:8]}"


def crypt_conf_text(section: str, base: str, remote: str, mode: str,
                    password: str, salt: str) -> str:
    """password and salt already obscured; salt may be empty (TrueNAS asks for one)."""
    names = mode == "standard"
    return (f"[{section}]\ntype = crypt\nremote = {base}:{remote}\n"
            f"filename_encryption = {'standard' if names else 'off'}\n"
            f"directory_name_encryption = {'true' if names else 'false'}\n"
            f"password = {password}\n" + (f"password2 = {salt}\n" if salt else ""))


def validate_remote_path(path: str) -> str:
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValidationError("The remote folder must be a full path starting with /.")
    if any(c in path for c in '\t\n\r\0"\\'):
        raise ValidationError("The remote folder can't contain tabs, quotes or backslashes.")
    norm = posixpath.normpath(path)
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def validate_mount_dir(path: str) -> str:
    """A local mount folder: full path, plain characters, no system folders."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValidationError("The local folder must be a full path starting with /.")
    if " " in path:
        raise ValidationError("The local folder can't contain spaces.")
    path = path.rstrip("/") or "/"
    if not MOUNT_DIR_RE.match(path) or posixpath.normpath(path) != path:
        raise ValidationError(
            "The local folder can only use letters, digits and . _ @ + - characters, "
            "with no '..' parts.")
    if path in SYSTEM_DIRS:
        raise ValidationError(f"{path} is a system folder. Pick a folder inside it instead.")
    for tree in SYSTEM_TREES:
        if path.startswith(tree + "/"):
            raise ValidationError(f"Mounts can't go inside {tree}.")
    return path


def validate_client_id(value: str) -> str:
    value = (value or "").strip() if isinstance(value, str) else ""
    if not CLIENT_ID_RE.match(value):
        raise ValidationError("The client ID looks like "
                              "123456789-abc...xyz.apps.googleusercontent.com.")
    return value


def validate_client_secret(value: str) -> str:
    value = (value or "").strip() if isinstance(value, str) else ""
    if not CLIENT_SECRET_RE.match(value):
        raise ValidationError("The client secret should be letters, digits, - and _ "
                              "(it often starts with GOCSPX-).")
    return value


def validate_drive_source(source: str, team_drive: str = "") -> tuple[str, str]:
    if source not in DRIVE_SOURCES:
        raise ValidationError(f"Unknown Google Drive source '{source}'.")
    if source == "shared-drive":
        if not isinstance(team_drive, str) or not TEAM_DRIVE_RE.match(team_drive):
            raise ValidationError("Pick which shared drive to use.")
        return source, team_drive
    return source, ""


def validate_docs(value) -> str:
    if not value:
        return DEFAULT_DOCS
    if value not in DOCS_FORMATS:
        raise ValidationError(f"Unknown Google Docs option '{value}'.")
    return value


def clean_label(text: str, limit: int = 80) -> str:
    """A display name safe for a key=value file: one line, no control characters."""
    text = "".join(ch for ch in str(text or "") if ch.isprintable())
    return text.strip()[:limit]


def drive_conf_text(name: str, client_id: str, secret: str, token: str, source: str,
                    team_drive: str = "") -> str:
    """The rclone remote for a Google Drive connection (validated values only)."""
    extra = ""
    if source == "shared-drive":
        extra = f"team_drive = {team_drive}\n"
    elif source == "shared-with-me":
        extra = "shared_with_me = true\n"
    return (f"[{name}]\ntype = drive\nclient_id = {client_id}\nclient_secret = {secret}\n"
            f"scope = drive\ntoken = {token}\n{extra}")


def default_mount_dir(name: str, remote: str, remote_home: str | None,
                      base: str | None = None) -> str:
    """Same rule as the script: home or / mounts as the connection name. base: the
    folder new mounts go in (the user's preference; LOCAL_BASE when not given)."""
    parent = (base or LOCAL_BASE).rstrip("/")
    remote = remote.rstrip("/") or "/"
    if remote == "/" or (remote_home and remote == remote_home.rstrip("/")):
        # The connection's own folder already has its name: not nas/nas
        return parent if posixpath.basename(parent) == name else f"{parent}/{name}"
    leaf = posixpath.basename(remote)
    leaf = re.sub(r"[^A-Za-z0-9._@+-]", "-", leaf) or name
    return f"{parent}/{leaf}"


# ---------------------------------------------------------------- preferences
#
# ~/.config/saddle-up/settings.json (the user's own): {"mount_base": "/data/backups"}

# System folders that may still hold mounts directly (as the default folder)
MOUNT_BASE_OK = ("/var/mnt", "/mnt", "/media", "/srv")


def validate_mount_base(path: str) -> str:
    """The folder new mounts go in by default: the mount folder rules, except that the
    usual places for mounts (/var/mnt, /mnt, /media, /srv) are allowed themselves."""
    if isinstance(path, str):
        path = path.strip()
        if (path.rstrip("/") or "/") in MOUNT_BASE_OK:
            return path.rstrip("/")
    try:
        return validate_mount_dir(path)
    except ValidationError as e:
        raise ValidationError(str(e).replace("The local folder", "The default folder")) from None


def settings_path() -> str:
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(config_home, "saddle-up", "settings.json")


def load_settings(path: str | None = None) -> dict:
    try:
        with open(path or settings_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(settings: dict, path: str | None = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def mount_base(settings: dict | None = None) -> str:
    """The user's default folder for new mounts; LOCAL_BASE if unset or invalid."""
    settings = load_settings() if settings is None else settings
    try:
        return validate_mount_base(settings.get("mount_base") or LOCAL_BASE)
    except ValidationError:
        return LOCAL_BASE


# ---------------------------------------------------------------- folder cleanup
#
# When mounts are removed, their (empty) mount folders go. On request, so do the empty
# folders above them, up to the first one that holds anything else, is protected, or is
# kept (the default folder for new mounts, or a connection's own one). Only ever rmdir.

MOUNT_BASE_KEEP_REASON = "it's your default folder for new mounts"


def home_dirs() -> set[str]:
    import pwd
    return {p.pw_dir.rstrip("/") for p in pwd.getpwall() if p.pw_dir.startswith("/")}


def is_protected_dir(path: str) -> bool:
    """Folders folder cleanup never removes, even when empty."""
    path = path.rstrip("/") or "/"
    if path in SYSTEM_DIRS or path in MOUNT_BASE_OK or path == "/var/home":
        return True
    if any(path.startswith(tree + "/") for tree in SYSTEM_TREES):
        return True
    return path in home_dirs()


def _parents(path: str) -> list[str]:
    out = []
    path = posixpath.dirname(path.rstrip("/"))
    while path and path != "/":
        out.append(path)
        path = posixpath.dirname(path)
    return out


def cleanup_plan(dirs: list[str], keep: dict[str, str]) -> tuple[list[str], list[tuple[str, str]]]:
    """For mount folders about to be removed: (folders above them that would then be
    empty, deepest first; [(folder, why it's kept)] for ones that would be empty but are
    kept). Folders that can't be listed, hold anything else or are protected end the walk
    up quietly."""
    going = {d.rstrip("/") for d in dirs}
    candidates = sorted({p for d in going for p in _parents(d)},
                        key=lambda p: (-p.count("/"), p))
    removable: list[str] = []
    kept: list[tuple[str, str]] = []
    for p in candidates:
        if p in going or is_protected_dir(p):
            continue
        try:
            entries = os.listdir(p)
        except OSError:
            continue
        if all(posixpath.join(p, e) in going for e in entries):
            if p in keep:
                kept.append((p, keep[p]))
                continue
            going.add(p)
            removable.append(p)
    return removable, kept


def connection_base_override(name: str, settings: dict | None = None) -> str | None:
    """A connection's own folder for new mounts ("connection_bases" in settings.json),
    or None when it uses the default (or the saved one is invalid)."""
    settings = load_settings() if settings is None else settings
    bases = settings.get("connection_bases")
    value = bases.get(name) if isinstance(bases, dict) else None
    if not value:
        return None
    try:
        return validate_mount_base(value)
    except ValidationError:
        return None


def connection_base(name: str, settings: dict | None = None) -> str:
    """Where a connection's new mounts go: its own folder, else the default."""
    settings = load_settings() if settings is None else settings
    return connection_base_override(name, settings) or mount_base(settings)


def set_connection_base(settings: dict, name: str, path: str | None) -> dict:
    """settings with name's own folder set (validated), or removed when path is empty."""
    bases = settings.get("connection_bases")
    bases = dict(bases) if isinstance(bases, dict) else {}
    if path:
        bases[name] = validate_mount_base(path)
    else:
        bases.pop(name, None)
    settings = dict(settings)
    if bases:
        settings["connection_bases"] = bases
    else:
        settings.pop("connection_bases", None)
    return settings


# ---------------------------------------------------------------- other storage types
#
# Each type is a list of fields. Public fields go in <name>.info (and export files);
# secret ones only in the root-only <name>.conf. OAuth types also get a token from
# `rclone authorize <type>`. Google Drive keeps its own code above (client ID, sources).

TEXT_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,300}$")
URL_RE = re.compile(r"^https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+$")
KEY_ID_RE = re.compile(r"^[A-Za-z0-9+/=_.-]{4,200}$")
REGION_RE = re.compile(r"^[a-z0-9-]{2,40}$")


@dataclass
class Field:
    key: str
    label: str
    type: str = "text"            # text, password, host, port, url, choice, keyid, region
    required: bool = True
    default: str = ""
    choices: tuple = ()           # (value, label) pairs for "choice"
    placeholder: str = ""
    obscure: bool = False         # rclone wants this one obscured in the conf
    hidden: bool = False          # filled in by the app, not the user
    in_conf: bool = True          # False: only in <name>.info (a display name)
    help: str = ""                # what it's for, for the form's "?" window

    @property
    def secret(self) -> bool:
        return self.type == "password"

    def clean(self, value) -> str:
        """The validated value ('' for an empty optional field)."""
        value = "" if value is None else str(value)
        if self.type != "password":
            value = value.strip()
        if self.type == "nfshost":
            value = value.strip("[]")                  # [fd77::1] -> fd77::1
        if self.type == "nfsopts":
            value = clean_nfs_options(value)
        if not value:
            if self.required and not self.default:
                raise ValidationError(f"{self.label} is needed.")
            return self.default
        ok = {
            "host": lambda v: HOST_RE.match(v),
            "port": lambda v: v.isdigit() and 1 <= int(v) <= 65535,
            "url": lambda v: URL_RE.match(v),
            "choice": lambda v: v in {c for c, _ in self.choices},
            "keyid": lambda v: KEY_ID_RE.match(v),
            "region": lambda v: REGION_RE.match(v),
            "driveid": lambda v: DRIVE_ID_RE.match(v),
            "label": lambda v: TEXT_RE.match(v) and len(v) <= 80,
            "nfshost": lambda v: HOST_RE.match(v) or _is_ip(v),
            "nfsopts": lambda v: True,
        }.get(self.type, lambda v: TEXT_RE.match(v))(value)
        if not ok:
            raise ValidationError(f"Check {self.label}: '{value[:40]}' doesn't look right."
                                  if self.type != "password" else
                                  f"{self.label} can't contain line breaks.")
        return value


def _is_ip(value: str) -> bool:
    import ipaddress
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _host_of(url: str) -> tuple[str, int]:
    parts = urlsplit(url or "")
    default = 443 if parts.scheme != "http" else 80
    try:
        port = parts.port or default
    except ValueError:
        port = default
    return parts.hostname or "", port


@dataclass
class StorageType:
    key: str
    label: str
    rclone_type: str
    fields: list
    describe: object             # details -> one line for lists
    reach: object                # details -> (host, port) the dispatcher checks
    oauth: bool = False
    note: str = ""

    def clean_public(self, values: dict) -> dict:
        return {f.key: f.clean(values.get(f.key)) for f in self.fields if not f.secret}

    def conf_text(self, name: str, values: dict, token: str = "") -> str:
        """The rclone remote. values: every field, cleaned, passwords already obscured."""
        if not self.rclone_type:
            return f"# {self.label}: mounted by the kernel, no rclone remote\n"
        lines = [f"[{name}]", f"type = {self.rclone_type}"]
        for f in self.fields:
            if f.in_conf and values.get(f.key):
                lines.append(f"{f.key} = {values[f.key]}")
        lines += EXTRA_CONF.get(self.key, [])
        if token:
            lines.append(f"token = {token}")
        return "\n".join(lines) + "\n"


# NFS: mounted by the system itself, no rclone. Saddle Up adds _netdev, ro and the
# x-systemd ones itself, so they're dropped from what the user types. Options are saved
# in Linux's words on every system, so exports and backups work on either; FreeBSD's
# mount system translates them (rcd_mounts.freebsd_nfs_options).
NFS_DEFAULT_OPTS = "vers=4.2,hard,timeo=600,retrans=2,nconnect=8,rsize=131072,wsize=131072"
NFS_TOLERANT_OPTS = "vers=4.2,soft,timeo=30,retrans=1"
NFS_OPT_RE = re.compile(r"^[a-z0-9_]{1,30}(=[A-Za-z0-9._:/+-]{1,100})?$")
NFS_MANAGED = {"_netdev", "ro", "rw", "auto", "noauto", "nofail", "defaults", "user",
               "users", "nouser"}


def clean_nfs_options(text: str) -> str:
    out = []
    for opt in (o.strip() for o in (text or "").split(",")):
        if not opt or opt in NFS_MANAGED or opt.startswith("x-systemd.") \
                or opt.startswith("comment="):
            continue
        if not NFS_OPT_RE.match(opt):
            raise ValidationError(f"Check the NFS options: '{opt[:40]}' doesn't look right.")
        if opt not in out:
            out.append(opt)
    return ",".join(out)


@dataclass
class NfsOption:
    key: str
    label: str
    kind: str             # flag (on/off), number, choice, or "either" (hard / soft)
    default: str = ""     # value when ticked; "" for flags
    on: bool = False      # ticked in the default options
    help: str = ""
    choices: tuple = ()   # choice / either: the values
    low: int = 0          # number: allowed range
    high: int = 0
    unit: str = ""
    linux_only: tuple = ()  # choices FreeBSD doesn't have; ("",) for the whole option


_SIZES = ("32768", "65536", "131072", "262144", "524288", "1048576")
NFS_OPTION_SPECS = [
    NfsOption("vers", "NFS version", "choice", "4.2", True,
              "Which NFS protocol to use. 4.2 is the newest and what TrueNAS and current "
              "Linux servers speak; use 3 only for old servers.", ("4.2", "4.1", "4", "3")),
    NfsOption("mode", "When the server stops answering", "either", "hard", True,
              "hard: programs wait until the server is back, so no file is ever cut short "
              "(safest for writing; Saddle Up unmounts when the server is gone so file "
              "managers don't freeze). soft: give up after the retries below and report an "
              "error, which can leave a file half-written.", ("hard", "soft")),
    NfsOption("timeo", "Wait before retrying", "number", "600", True,
              "How long to wait for an answer before trying again, in tenths of a second "
              "(600 = 60 seconds). Lower notices a gone server sooner.", low=1, high=6000,
              unit="× 0.1 s"),
    NfsOption("retrans", "Retries", "number", "2", True,
              "How many times to retry before a hard mount says 'server not responding' "
              "(and a soft mount gives up).", low=0, high=20),
    NfsOption("nconnect", "Connections to the server", "number", "8", True,
              "How many network connections to use at once. More can be much faster on fast "
              "networks (up to 16); 1 is the plain behaviour.", low=1, high=16),
    NfsOption("rsize", "Read block size", "choice", "131072", True,
              "The most bytes read in one request. Bigger is usually faster; the server may "
              "lower it.", _SIZES, unit="bytes"),
    NfsOption("wsize", "Write block size", "choice", "131072", True,
              "The most bytes written in one request. Bigger is usually faster; the server "
              "may lower it.", _SIZES, unit="bytes"),
    NfsOption("noatime", "Don't record access times", "flag",
              help="Opening a file doesn't update its 'last accessed' time on the server, "
                   "which saves a write for every read."),
    NfsOption("actimeo", "Cache file details for", "number", "30",
              help="How long file sizes and dates are remembered before asking the server "
                   "again, in seconds. Lower shows other computers' changes sooner; higher "
                   "is faster. Unticked: the system decides (3 to 60 seconds).",
              low=0, high=3600, unit="s"),
    NfsOption("lookupcache", "Remember which files exist", "choice", "positive",
              help="all: remember both found and missing files (fastest). positive: forget "
                   "'missing' answers, so files made elsewhere show up at once. none: always "
                   "ask the server.", choices=("all", "positive", "none"), linux_only=("",)),
    NfsOption("nocto", "Skip the open/close check", "flag",
              help="Normally opening a file checks whether another computer changed it. "
                   "Skipping that is faster for files only this computer changes."),
    NfsOption("sync", "Write straight through", "flag",
              help="Every write goes to the server before the program continues. Safer if "
                   "this computer might lose power, but much slower."),
    NfsOption("noexec", "Don't run programs from it", "flag",
              help="Programs and scripts on the share can't be run directly."),
    NfsOption("nosuid", "Ignore set-user-ID", "flag",
              help="Programs on the share can't gain other users' rights (a safety option)."),
    NfsOption("nodev", "Ignore device files", "flag",
              help="Device files on the share don't work (a safety option).",
              linux_only=("",)),
    NfsOption("sec", "Security", "choice", "sys",
              help="sys: the server trusts this computer's user IDs (usual at home). krb5, "
                   "krb5i, krb5p: Kerberos sign-in, with checking (i) or encryption (p); "
                   "needs a Kerberos setup.", choices=("sys", "krb5", "krb5i", "krb5p")),
    NfsOption("proto", "Network protocol", "choice", "tcp",
              help="Unticked: tcp, or tcp6 for IPv6 addresses (added for you). rdma is for "
                   "special high-speed network cards.", choices=("tcp", "tcp6", "rdma"),
              linux_only=("rdma",)),
]


def nfs_option_specs() -> list[NfsOption]:
    """The options this system has. On FreeBSD, Linux-only ones are left out here: in
    saved options they count as "other" ones, so they're kept, and skipped at mounting."""
    if system() != "freebsd":
        return NFS_OPTION_SPECS
    specs = []
    for o in NFS_OPTION_SPECS:
        if o.linux_only == ("",):
            continue
        text = o.help
        if o.key == "mode":
            text += (" On FreeBSD, soft also keeps file locks on this computer, so other "
                     "computers don't see them.")
        elif o.key == "nconnect":
            text += " Used with version 4.1 and 4.2 only."
        elif o.key == "proto":
            text = "Unticked: tcp, or tcp6 for IPv6 addresses (added for you)."
        specs.append(replace(o, help=text, choices=tuple(
            x for x in o.choices if x not in o.linux_only)))
    return specs


def parse_nfs_options(text: str) -> tuple[dict, list[str]]:
    """Options text -> ({spec key: value, or True for flags}, other options)."""
    known: dict = {}
    extra = []
    specs = {o.key: o for o in nfs_option_specs()}
    for opt in clean_nfs_options(text).split(",") if text else []:
        key, sep, value = opt.partition("=")
        if key in ("hard", "soft") and not sep:
            known["mode"] = key
        elif key in specs and key != "mode":
            spec = specs[key]
            if spec.kind == "flag" and not sep:
                known[key] = True
            elif spec.kind != "flag" and sep:
                known[key] = value
            else:
                extra.append(opt)
        else:
            extra.append(opt)
    return known, extra


def build_nfs_options(known: dict, extra: list[str] | None = None) -> str:
    """The reverse of parse_nfs_options, in the list's order, other options last."""
    out = []
    for o in nfs_option_specs():
        if o.key not in known:
            continue
        value = known[o.key]
        if o.kind == "flag":
            out.append(o.key)
        elif o.kind == "either":
            out.append(str(value))
        else:
            out.append(f"{o.key}={value}")
    return clean_nfs_options(",".join(out + list(extra or [])))


def nfs_help_text() -> str:
    """Every option explained, for the terminal."""
    lines = []
    for o in nfs_option_specs():
        name = "hard / soft" if o.kind == "either" else (
            o.key if o.kind == "flag" else f"{o.key}=…")
        lines.append(f"{name:<14} {o.label}. {o.help}")
    return "\n".join(lines)


def nfs_what(host: str, remote: str) -> str:
    """server:/path, with IPv6 addresses in brackets."""
    return (f"[{host}]" if ":" in host else host) + ":" + remote


def nfs_options(details: dict, read_only: bool) -> str:
    opts = details.get("options") or NFS_DEFAULT_OPTS
    host = details.get("host", "")
    if ":" in host and "proto=" not in opts:
        opts += ",proto=tcp6"
    return "_netdev," + opts + (",ro" if read_only else "")


def _fixed(host: str):
    return lambda _d: (host, 443)


STORAGE_TYPES: dict[str, StorageType] = {
    "smb": StorageType(
        "smb", "SMB share (Windows / Samba)", "smb",
        [Field("host", "Server address", "host",
               placeholder="IP address or hostname, e.g. 192.168.1.20 or nas.local",
               help='The Windows PC, NAS or Samba server, by IP address or name.'),
         Field("port", "Port", "port", default="445",
               help='445 unless the server was set up differently.'),
         Field("user", "User name",
               help='Your user name on that server.'),
         Field("pass", "Password", "password", obscure=True,
               help="That user's password. Kept only in the root-only settings file."),
         Field("domain", "Domain", required=False, default="WORKGROUP",
               help='WORKGROUP for most home networks; your company domain at work.')],
        lambda d: f"SMB · {d.get('user', '')}@{d.get('host', '')}",
        lambda d: (d.get("host", ""), int(d.get("port") or 445)),
        note="The top level of an SMB server is its list of shares."),
    "webdav": StorageType(
        "webdav", "WebDAV / Nextcloud", "webdav",
        [Field("url", "Address (URL)", "url",
               placeholder="https://cloud.example.com/remote.php/dav/files/USER/",
               help="The WebDAV address of your files. For Nextcloud it's shown under Files → Settings (bottom left) → WebDAV."),
         Field("vendor", "Server", "choice", default="nextcloud",
               choices=(("nextcloud", "Nextcloud"), ("owncloud", "ownCloud"),
                        ("fastmail", "Fastmail Files"), ("other", "Other WebDAV server")),
               help='Which kind of server it is, so rclone can use its extra features.'),
         Field("user", "User name",
               help='Your user name on that server.'),
         Field("pass", "Password or app password", "password", obscure=True,
               help='Your password, or better an app password made just for this.')],
        lambda d: f"WebDAV · {d.get('user', '')}@{_host_of(d.get('url', ''))[0]}",
        lambda d: _host_of(d.get("url", "")),
        note="For Nextcloud, make an app password under Settings → Security."),
    "onedrive": StorageType(
        "onedrive", "OneDrive", "onedrive",
        [Field("client_id", "Client ID (optional)", required=False,
               placeholder="leave empty to use rclone's",
               help="Only if you made your own app in Microsoft's Azure portal. Empty uses rclone's built-in one, which is fine for personal accounts."),
         Field("client_secret", "Client secret (optional)", "password", required=False,
               help='Goes with your own client ID; empty otherwise.'),
         Field("drive_id", "Drive", "driveid", hidden=True),
         Field("drive_type", "Drive type", "choice", hidden=True, default="personal",
               choices=(("personal", "Personal"), ("business", "Business"),
                        ("documentLibrary", "SharePoint"))),
         Field("drive_label", "Drive name", "label", required=False, hidden=True,
               in_conf=False)],
        lambda d: f"OneDrive · {d.get('drive_label') or 'Personal'}",
        _fixed("graph.microsoft.com"), oauth=True,
        note="Your browser opens so you can let rclone use your OneDrive."),
    "dropbox": StorageType(
        "dropbox", "Dropbox", "dropbox",
        [Field("client_id", "App key (optional)", required=False,
               placeholder="leave empty to use rclone's",
               help="Only if you made your own Dropbox app. Empty uses rclone's built-in one."),
         Field("client_secret", "App secret (optional)", "password", required=False,
               help='Goes with your own app key; empty otherwise.')],
        lambda d: "Dropbox", _fixed("api.dropboxapi.com"), oauth=True,
        note="Your browser opens so you can let rclone use your Dropbox."),
    "s3": StorageType(
        "s3", "S3-compatible (AWS, Cloudflare R2, Wasabi, MinIO…)", "s3",
        [Field("provider", "Provider", "choice", default="AWS",
               choices=(("AWS", "Amazon S3"), ("Cloudflare", "Cloudflare R2"),
                        ("Wasabi", "Wasabi"), ("Minio", "MinIO"), ("Other", "Other")),
               help='Whose S3 storage it is, so rclone talks to it the right way.'),
         Field("endpoint", "Endpoint (empty for Amazon)", "url", required=False,
               placeholder="https://…",
               help="The storage's address. Leave empty for Amazon; R2, Wasabi and MinIO show theirs in their dashboard."),
         Field("region", "Region", "region", required=False, placeholder="e.g. us-east-1",
               help='Where the buckets are, e.g. us-east-1. Often optional outside Amazon (R2 uses auto).'),
         Field("access_key_id", "Access key ID", "keyid",
               help="The public half of the access key you made in the storage's dashboard."),
         Field("secret_access_key", "Secret access key", "password",
               help='The secret half of that key. Kept only in the root-only settings file.')],
        lambda d: f"S3 · {_host_of(d.get('endpoint', ''))[0] or 'Amazon'}",
        lambda d: (_host_of(d.get("endpoint", ""))[0] or "s3.amazonaws.com", 443),
        note="The top level lists your buckets."),
    "nfs": StorageType(
        "nfs", "NFS share (TrueNAS, Linux server)", "",
        [Field("host", "Server address", "nfshost",
               placeholder="IP address or hostname, e.g. 192.168.1.20 (IPv6 needs no brackets)",
               help='The NFS server (TrueNAS, a Linux box), by IP address or name. An IPv6 address works with or without brackets.'),
         Field("options", "NFS options", "nfsopts", required=False, default=NFS_DEFAULT_OPTS,
               help='How this computer talks to the server. Choose… lists them with checkboxes; anything else can be typed here.')],
        lambda d: f"NFS · {d.get('host', '')}",
        lambda d: (d.get("host", ""), 2049),
        note="Mounted by the system itself (no rclone), so there's no cache or refresh time. "
             "The default options suit a fast, always-on server. Choose… lists every "
             "option with what it does, including a tolerant preset."),
    "b2": StorageType(
        "b2", "Backblaze B2", "b2",
        [Field("account", "Key ID", "keyid",
               help='The keyID of an application key (App Keys in your Backblaze account).'),
         Field("key", "Application key", "password",
               help='The applicationKey shown once when you made it. Kept only in the root-only settings file.')],
        lambda d: f"Backblaze B2 · {d.get('account', '')[:12]}",
        _fixed("api.backblazeb2.com"),
        note="Make an application key under App Keys in your Backblaze account. "
             "The top level lists your buckets."),
}
# What each setting of the SSH and Google Drive forms and the mount dialog is for
# (the other types keep theirs on their fields)
SEARCH_HELP = ("Keep out of KDE's file search", "KDE's indexer otherwise reads through every "
               "file in the folders it searches, over the network too. This is your own "
               "setting: it works as soon as you save, and the files stay as they are. On a "
               "connection it covers all its mounts, later ones too.")
FORM_HELP = {
    "sftp": [
        ("Remote address", "The other computer, by IP address or hostname (e.g. "
         "192.168.1.20 or nas.local)."),
        ("SSH port", "22 unless that computer's SSH server listens elsewhere."),
        ("Remote user", "Your user name on that computer. Files are read and written as "
         "that user there."),
        ("SSH key", "Saddle Up makes a key just for this connection and adds it to that "
         "user's authorized_keys, logging in once with your usual key or password. "
         "Removing the connection can take it off again."),
    ],
    "drive": [
        ("Client ID and secret", "Your own OAuth client from Google Cloud Console "
         "(APIs & Services → Credentials, type Desktop app). Google limits rclone's shared "
         "one, so your own is faster and more reliable. Set its consent screen to "
         "'In production', or sign-ins expire after 7 days."),
        ("Sign in", "Your browser opens so you can let this client use your Drive. The "
         "sign-in is kept only in the root-only settings file."),
        ("What to mount", "My Drive, the files others shared with you, or one shared drive "
         "(a Google Workspace team drive)."),
        ("Google Docs", "Docs, Sheets and Slides aren't real files. Browser links open them "
         "at docs.google.com; web links do the same as .html files; Office files are "
         "copies you can open offline (changes don't go back); hidden leaves them out."),
    ],
    "mount": [
        ("Remote folder", "The folder on the other side to show here. Pick it in the list "
         "or type its path."),
        ("Mount it at", "The empty folder on this computer where it appears (under "
         "the default folder from More → Preferences, /var/mnt unless you changed it; "
         "Flatpak apps can be allowed to use it)."),
        ("Read-only", "Nothing on this computer can change, add or delete files there."),
        ("Unmount when idle", "How long a mount may go unused before it's unmounted; it "
         "mounts again when you open it. Opening one that has to mount first takes a moment, "
         "and Dolphin can say \"Loading canceled\" (refresh, and it's there). Never avoids "
         "that once it's mounted: it stays mounted. It costs little, but if the remote goes "
         "offline, programs that look in the folder can pause for up to half a minute."),
        ("Mount at startup", "Mount it in the background at startup and after a "
         "reconnect, once the remote answers, so it's ready before anything opens it. "
         "Startup doesn't wait for it, and if the remote is off it mounts when opened. "
         "Unticked, it mounts only when something opens the folder. Together with an "
         "Unmount when idle time, it's mounted at startup and unmounted once unused."),
        SEARCH_HELP,
        ("New remote files show up within", "How long the folder list is remembered. "
         "Shorter shows files added elsewhere sooner but asks the remote more often. "
         "(Not for NFS, which asks the server itself.)"),
        ("Cache on this computer", "Files you open are kept in /var/cache so they open "
         "quickly again; this is the most space that may use. Old files are dropped after "
         "a day. (Not for NFS.)"),
        ("Encrypted folder", "For folders encrypted by rclone crypt, like TrueNAS Cloud "
         "Sync's Remote Encryption: give the same password and salt to see real names and "
         "contents. Read-only by default, because a sync task would overwrite changes."),
        ("Hide encrypted folders", "On a mount of a whole drive: leaves out folders that "
         "have their own encrypted mount, so you don't see the scrambled copy too."),
    ],
}


def form_help(kind: str) -> list[tuple[str, str]]:
    """(setting, explanation) pairs for a connection type's form."""
    if kind in FORM_HELP:
        return FORM_HELP[kind]
    st = STORAGE_TYPES.get(kind)
    if not st:
        return []
    return [(f.label, f.help) for f in st.fields if f.help and not f.hidden]


# Lines every remote of a type gets (not fields the user fills in)
EXTRA_CONF = {"s3": ["env_auth = false"]}

KIND_LABELS = {"sftp": "SSH", "drive": "Google Drive",
               **{k: t.label for k, t in STORAGE_TYPES.items()}}
DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9!._-]{1,200}$")


def obscure(password: str) -> str:
    """rclone's reversible password scrambling, needed for some conf fields."""
    out = subprocess.run(["rclone", "obscure", "-"], input=password + "\n",
                         capture_output=True, text=True, timeout=30)
    value = out.stdout.strip()
    if out.returncode != 0 or not value:
        raise ValidationError("rclone couldn't store the password: "
                              + (out.stderr.strip() or "is rclone installed?"))
    return value



# ---------------------------------------------------------------- unit names

def systemd_escape_path(path: str) -> str:
    out = subprocess.run(["systemd-escape", "-p", path], capture_output=True,
                         text=True, check=True)
    return out.stdout.strip()


def mount_unit(path: str) -> str:
    return systemd_escape_path(path) + ".mount"


def automount_unit(path: str) -> str:
    return systemd_escape_path(path) + ".automount"


def service_unit(path: str) -> str:
    return "rclone-" + systemd_escape_path(path) + ".service"


# Connections whose server Linux checks all the time, with the word for them in unit names
WATCHED_KINDS = {"sftp": "ssh", "smb": "smb", "nfs": "nfs"}


def watch_unit(name: str, kind: str) -> str:
    """The service that checks a connection's server is still there."""
    return f"saddle-up-{WATCHED_KINDS[kind]}-{name}.service"


# ---------------------------------------------------------------- state

@dataclass
class Mount:
    dir: str
    remote: str
    read_only: bool = False
    refresh: str = DEFAULT_REFRESH
    cache: str = CACHE_MAX          # most disk space rclone's file cache may use
    crypt: str = ""                 # rclone crypt over the folder: "", "standard" or "off"
                                    # (file names encrypted or not; TrueNAS Cloud Sync's
                                    # Remote Encryption). Password and salt: root conf only
    hide_crypt: bool = False        # hide folders inside this one that have their own
                                    # encrypted mount (rclone exclude rules)
    idle: int = IDLE_OLD            # minutes without use before it's unmounted, 0 = never
                                    # (only where mounts are made on demand)
    # Switched off but kept, with all its settings: nothing is set up for it on the
    # system. Two marks, so enabling a connection leaves the ones disabled by themselves
    disabled: bool = False          # this mount was disabled
    server_disabled: bool = False   # its whole connection was disabled
    # Mounted in the background at startup and after a reconnect, not only when opened
    # (only where mounts are made on demand). None: what the idle setting implies
    startup: bool | None = None

    def __post_init__(self):
        if self.startup is None:
            self.startup = startup_default(self.idle)
        else:
            self.startup = bool(self.startup)

    @property
    def active(self) -> bool:
        return not (self.disabled or self.server_disabled)

    def to_dict(self) -> dict:
        return {"dir": self.dir, "remote": self.remote, "read_only": self.read_only,
                "refresh": self.refresh, "cache": self.cache, "crypt": self.crypt,
                "hide_crypt": self.hide_crypt, "idle": self.idle,
                "startup": self.startup,
                **({"disabled": True} if self.disabled else {}),
                **({"server_disabled": True} if self.server_disabled else {})}

    @classmethod
    def from_dict(cls, d: dict) -> "Mount":
        return cls(dir=d["dir"], remote=d["remote"],
                   read_only=bool(d.get("read_only", False)),
                   refresh=d.get("refresh") or DEFAULT_REFRESH,
                   cache=d.get("cache") or CACHE_MAX, crypt=d.get("crypt") or "",
                   hide_crypt=bool(d.get("hide_crypt", False)),
                   idle=int(d.get("idle", IDLE_OLD)),
                   disabled=bool(d.get("disabled", False)),
                   server_disabled=bool(d.get("server_disabled", False)),
                   startup=d.get("startup"))


def connection_disabled(mounts: list[Mount]) -> bool:
    """Whether a connection was disabled as a whole."""
    return bool(mounts) and all(m.server_disabled for m in mounts)


def set_disabled(mounts: list[Mount], off: bool, mount_dir: str | None = None) -> list[Mount]:
    """The mounts with one of them, or (mount_dir None) the whole connection, disabled or
    enabled. New Mount objects, so a saved list isn't changed along."""
    if mount_dir is None:
        return [replace(m, server_disabled=off) for m in mounts]
    return [replace(m, disabled=off) if m.dir == mount_dir else m for m in mounts]


def set_startup(mounts: list[Mount], on: bool) -> list[Mount]:
    """All of a connection's mounts with Mount at startup on or off (new objects)."""
    return [replace(m, startup=on) for m in mounts]


def join_connection(new: Mount, mounts: list[Mount]) -> Mount:
    """A mount added to a connection that's disabled as a whole is off with it."""
    new.server_disabled = connection_disabled(mounts)
    return new


def files_in_the_way(old: list[Mount], new: list[Mount]) -> list[str]:
    """Folders of mounts about to be enabled again that got files of their own meanwhile:
    mounting would hide those."""
    was_off = {m.dir for m in old if not m.active}
    found = []
    for m in new:
        if m.active and m.dir in was_off:
            try:
                if os.listdir(m.dir):
                    found.append(m.dir)
            except OSError:
                pass                    # not there (the usual case), or not ours to read
    return found


def files_in_the_way_text(dirs: list[str]) -> str:
    return ("Files were saved on this computer while the mount was disabled, in:\n    "
            + "\n    ".join(dirs) + "\n\nMounting would hide them. Move them somewhere else "
            "(or delete them), then try again.")


@dataclass
class Connection:
    name: str
    host: str = ""
    port: int = 22
    user: str = ""
    mounts: list[Mount] = field(default_factory=list)
    imported: bool = False      # mounts came from old units, not a .mounts list
    kind: str = "sftp"          # "sftp" or "drive"
    source: str = ""            # drive: my-drive, shared-with-me or shared-drive
    team_drive: str = ""        # drive: the shared drive's ID
    source_name: str = ""       # drive: the shared drive's name, for display
    client_id: str = ""         # drive: the user's own OAuth client ID (not secret)
    docs: str = DEFAULT_DOCS    # drive: how Google Docs appear (a DOCS_FORMATS key)
    details: dict = field(default_factory=dict)   # other types: their non-secret fields

    @property
    def is_drive(self) -> bool:
        return self.kind == "drive"

    @property
    def is_ssh(self) -> bool:
        return self.kind == "sftp"

    @property
    def is_nfs(self) -> bool:
        return self.kind == "nfs"

    @property
    def can_encrypt(self) -> bool:
        """rclone crypt and its hide option: every rclone type but SSH."""
        return self.kind not in ("sftp", "nfs")

    @property
    def type_label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    def describe(self) -> str:
        """One line for lists: user@host, or the storage type and which account."""
        if self.is_drive:
            what = DRIVE_SOURCES.get(self.source, "My Drive")
            if self.source == "shared-drive" and self.source_name:
                what = self.source_name
            return f"Google Drive · {what}"
        if self.kind in STORAGE_TYPES:
            return STORAGE_TYPES[self.kind].describe(self.details)
        port = f":{self.port}" if self.port != 22 else ""
        return f"{self.user}@{self.host}{port}"

    def to_dict(self) -> dict:
        return {"name": self.name, "host": self.host, "port": self.port, "user": self.user,
                "mounts": [m.to_dict() for m in self.mounts], "imported": self.imported,
                "kind": self.kind, "source": self.source, "team_drive": self.team_drive,
                "source_name": self.source_name, "client_id": self.client_id,
                "docs": self.docs, "details": dict(self.details)}

    @classmethod
    def from_dict(cls, d: dict) -> "Connection":
        """From to_dict() (an export file): validated, so a bad file can't sneak in."""
        kind = d.get("kind", "sftp")
        if kind not in KIND_LABELS:
            raise ValidationError(f"Unknown connection type '{kind}'.")
        name = validate_name(d.get("name"))
        mounts = []
        for m in d.get("mounts") or []:
            mounts.append(Mount(dir=validate_mount_dir(m.get("dir")),
                                remote=validate_remote_path(m.get("remote")),
                                read_only=bool(m.get("read_only", False)),
                                refresh=validate_refresh(m.get("refresh") or DEFAULT_REFRESH),
                                cache=validate_cache(m.get("cache") or CACHE_MAX),
                                crypt=validate_crypt(m.get("crypt") or ""),
                                hide_crypt=bool(m.get("hide_crypt", False)),
                                idle=validate_idle(m.get("idle", IDLE_OLD)),
                                disabled=bool(m.get("disabled", False)),
                                server_disabled=bool(m.get("server_disabled", False)),
                                startup=m.get("startup")))
        conn = cls(name=name, kind=kind, mounts=mounts)
        if kind == "sftp":
            conn.host = validate_host(d.get("host"))
            conn.port = validate_port(d.get("port", 22))
            conn.user = validate_user(d.get("user"))
        elif kind == "drive":
            conn.source, conn.team_drive = validate_drive_source(
                d.get("source") or "my-drive", d.get("team_drive", ""))
            conn.source_name = clean_label(d.get("source_name", ""))
            conn.client_id = validate_client_id(d["client_id"]) if d.get("client_id") else ""
            conn.docs = validate_docs(d.get("docs"))
            conn.host, conn.port = GOOGLE_HOST, GOOGLE_PORT
        else:
            conn.details = STORAGE_TYPES[kind].clean_public(d.get("details") or {})
            conn.host, conn.port = STORAGE_TYPES[kind].reach(conn.details)
        return conn


class StateLocked(PermissionError):
    """/etc/rclone (or a file in it) can't be read without root.

    The app keeps the non-secret files world-readable; the terminal installer
    makes them root-only, so this happens after a connection was changed there."""


def read_conf(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith(("#", ";", "[")):
                continue
            key, sep, value = line.partition("=")
            if sep:
                values[key.strip()] = value.strip()
    return values


def connection_names(paths: Paths) -> list[str]:
    """Connections made by the script or the app: <name>.conf plus id_ed25519_<name>
    (SSH) or <name>.info (every other type).

    The NAS installer's /etc/rclone/rclone.conf doesn't match this pattern, so it's
    left alone."""
    try:
        entries = os.listdir(paths.rclone_dir)
    except FileNotFoundError:
        return []
    except PermissionError as e:
        raise StateLocked(paths.rclone_dir) from e
    names = []
    for entry in entries:
        if entry.endswith(".conf"):
            name = entry[:-5]
            if NAME_RE.match(name) and (os.path.exists(paths.key(name))
                                        or os.path.exists(paths.info(name))):
                names.append(name)
    return sorted(names)


def _unit_value(text: str, key: str) -> str:
    for line in text.splitlines():
        if line.startswith(key + "="):
            return line[len(key) + 1:]
    return ""


def import_unit_mounts(paths: Paths, name: str) -> list[Mount]:
    """Mounts made by the earlier single-mount installers (no .mounts file)."""
    found = []
    try:
        entries = sorted(os.listdir(paths.systemd_dir))
    except FileNotFoundError:
        return []
    for entry in entries:
        if not entry.endswith(".mount"):
            continue
        try:
            with open(os.path.join(paths.systemd_dir, entry), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if _unit_value(text, "Type") != "rclone":
            continue
        what = _unit_value(text, "What")
        if not what.startswith(name + ":"):
            continue
        opts = _unit_value(text, "Options").split(",")
        refresh = next((o.split("=", 1)[1] for o in opts if o.startswith("dir_cache_time=")),
                       DEFAULT_REFRESH)
        found.append(Mount(dir=_unit_value(text, "Where"), remote=what[len(name) + 1:],
                           read_only="read_only" in opts, refresh=refresh))
    return found


def legacy_remotes(paths: Paths) -> dict[str, list[Mount]]:
    """Mounts made by the NAS installer (an older terminal installer, before it
    used this layout): units whose rclone config is /etc/rclone/rclone.conf. Read from
    the unit files, which anyone can read. {remote name: mounts}."""
    shared_conf = "/etc/rclone/rclone.conf"
    found: dict[str, list[Mount]] = {}
    try:
        entries = sorted(os.listdir(paths.systemd_dir))
    except OSError:
        return {}
    for entry in entries:
        if not entry.endswith(".mount"):
            continue
        try:
            with open(os.path.join(paths.systemd_dir, entry), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if _unit_value(text, "Type") != "rclone":
            continue
        opts = _unit_value(text, "Options").split(",")
        config = next((o.split("=", 1)[1] for o in opts if o.startswith("config=")), "")
        if not config.endswith(shared_conf):
            continue
        remote, _, path = _unit_value(text, "What").partition(":")
        if not NAME_RE.match(remote):
            continue
        refresh = next((o.split("=", 1)[1] for o in opts if o.startswith("dir_cache_time=")),
                       DEFAULT_REFRESH)
        found.setdefault(remote, []).append(
            Mount(dir=_unit_value(text, "Where"), remote=path or "/",
                  read_only="read_only" in opts, refresh=refresh))
    return found


NFS_UNIT_MARK = "Saddle Up NFS Mount"


def legacy_nfs(paths: Paths) -> dict[str, dict]:
    """NFS mounts set up outside Saddle Up (by hand or by a script): Type=nfs
    .mount units in /etc/systemd/system that Saddle Up didn't write. Grouped by server:
    {host: {"options": the most common options, "mounts": [Mount]}}."""
    found: dict[str, dict] = {}
    try:
        entries = sorted(os.listdir(paths.systemd_dir))
    except OSError:
        return {}
    for entry in entries:
        if not entry.endswith(".mount"):
            continue
        try:
            with open(os.path.join(paths.systemd_dir, entry), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        if _unit_value(text, "Type") not in ("nfs", "nfs4") or NFS_UNIT_MARK in text:
            continue
        what, where = _unit_value(text, "What"), _unit_value(text, "Where")
        host, sep, remote = what.rpartition(":")
        host = host.strip("[]")
        if not sep or not (HOST_RE.match(host) or _is_ip(host)) or not remote.startswith("/"):
            continue
        try:
            where, remote = validate_mount_dir(where), validate_remote_path(remote)
        except ValidationError:
            continue
        raw = _unit_value(text, "Options")
        try:
            opts = clean_nfs_options(raw)
        except ValidationError:
            opts = NFS_DEFAULT_OPTS
        group = found.setdefault(host, {"mounts": [], "_opts": {}})
        group["mounts"].append(Mount(dir=where, remote=remote,
                                     read_only="ro" in raw.split(",")))
        group["_opts"][opts] = group["_opts"].get(opts, 0) + 1
    for group in found.values():
        counts = group.pop("_opts")
        group["options"] = max(counts, key=counts.get)
    return found


def read_mounts(paths: Paths, name: str) -> tuple[list[Mount], bool]:
    """Returns (mounts, imported)."""
    path = paths.mounts_file(name)
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return import_unit_mounts(paths, name), True
    except PermissionError as e:
        raise StateLocked(path) from e
    mounts = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0]:
            continue
        cache = parts[4] if len(parts) > 4 and CACHE_RE.match(parts[4]) else CACHE_MAX
        crypt = parts[5] if len(parts) > 5 and parts[5] in CRYPT_MODES else ""
        try:
            idle = validate_idle(parts[7]) if len(parts) > 7 and parts[7] else IDLE_OLD
        except ValidationError:
            idle = IDLE_OLD
        off = parts[8].split("+") if len(parts) > 8 else []
        startup = {"yes": True, "no": False}.get(parts[9]) if len(parts) > 9 else None
        mounts.append(Mount(dir=parts[0], remote=parts[1], idle=idle, startup=startup,
                            disabled="mount" in off, server_disabled="server" in off,
                            read_only=len(parts) > 2 and parts[2] == "yes",
                            refresh=parts[3] if len(parts) > 3 and parts[3] else DEFAULT_REFRESH,
                            cache=cache, crypt=crypt,
                            hide_crypt=len(parts) > 6 and parts[6] == "hide"))
    return mounts, False


def has_info(paths: Paths, name: str) -> bool:
    """True for every connection type but SSH (they have a public <name>.info)."""
    return os.path.exists(paths.info(name))


def info_kind(paths: Paths, name: str) -> str:
    """The connection's type: sftp, drive, smb, webdav, ..."""
    if not has_info(paths, name):
        return "sftp"
    try:
        kind = read_conf(paths.info(name)).get("kind", "drive")
    except PermissionError as e:
        raise StateLocked(paths.info(name)) from e
    return kind if kind in KIND_LABELS else "drive"


def read_connection(paths: Paths, name: str) -> Connection:
    if has_info(paths, name):
        try:
            info = read_conf(paths.info(name))
        except PermissionError as e:
            raise StateLocked(paths.info(name)) from e
        mounts, imported = read_mounts(paths, name)
        kind = info.get("kind", "drive")
        if kind in STORAGE_TYPES:
            st = STORAGE_TYPES[kind]
            details = {f.key: info.get(f.key, f.default) for f in st.fields if not f.secret}
            host, port = st.reach(details)
            return Connection(name=name, kind=kind, mounts=mounts, imported=imported,
                              host=host, port=port, details=details)
        return Connection(name=name, kind="drive", mounts=mounts, imported=imported,
                          host=GOOGLE_HOST, port=GOOGLE_PORT,
                          source=info.get("source", "my-drive"),
                          team_drive=info.get("team_drive", ""),
                          source_name=info.get("source_name", ""),
                          client_id=info.get("client_id", ""),
                          docs=info.get("docs") if info.get("docs") in DOCS_FORMATS
                          else DEFAULT_DOCS)
    try:
        conf = read_conf(paths.conf(name))
    except PermissionError as e:
        raise StateLocked(paths.conf(name)) from e
    mounts, imported = read_mounts(paths, name)
    return Connection(name=name, host=conf.get("host", ""),
                      port=int(conf.get("port", "22") or 22), user=conf.get("user", ""),
                      mounts=mounts, imported=imported)


def read_all(paths: Paths) -> list[Connection]:
    return [read_connection(paths, n) for n in connection_names(paths)]


def units_for(paths: Paths, mount_dir: str) -> list[str]:
    """Which of this folder's unit files exist (used to spot folders taken by others)."""
    names = [mount_unit(mount_dir), automount_unit(mount_dir), service_unit(mount_dir)]
    return [n for n in names if os.path.exists(os.path.join(paths.systemd_dir, n))]
