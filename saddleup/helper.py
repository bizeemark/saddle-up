"""Root helper for Saddle Up.

Run as root through pkexec (or sudo). Every command reads JSON on stdin where it needs
input, and prints one JSON object on stdout: {"ok": true, ...} or {"ok": false, "error": ...}.

    saddle-up-helper prepare-connection   < {"name","host","port","user","host_keys":[...]}
    saddle-up-helper prepare-drive        < {"name","client_id","client_secret","token"?,
                                             "source","team_drive"?,"source_name"?,"docs"?}
    saddle-up-helper prepare-remote       < {"name","kind","values":{...},"token"?}
                                            (SMB, WebDAV, OneDrive, Dropbox, S3, B2)
    saddle-up-helper apply                < {"name","mounts":[{"dir","remote","read_only",
                                                               "refresh","cache"}]}
    saddle-up-helper test NAME
    saddle-up-helper adopt-legacy         (move the NAS installer's mounts in)
    saddle-up-helper remove-connection NAME
    saddle-up-helper ensure-deps
    saddle-up-helper fix-permissions
    saddle-up-helper logs NAME DIR

It never trusts its input: every name, path and option is validated here, and the
local user who owns the mounts is the one who called pkexec (PKEXEC_UID) or sudo.
The files it writes match the terminal script installer-rclone-sftp-mount.sh.
"""

from __future__ import annotations

import base64
import json
import os
import pwd
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile

from . import common as c
from .common import Mount, Paths, ValidationError

KEY_TYPES = {
    "ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
}


class HelperError(Exception):
    pass


# ---------------------------------------------------------------- small utilities

def run(cmd: list[str], timeout: int = 60, check: bool = False,
        input_text: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              check=check, input=input_text)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {timeout}s")


def systemctl(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return run(["systemctl", *args], timeout=timeout)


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


def local_user(data: dict) -> pwd.struct_passwd:
    """The account that owns the mounted files: whoever started pkexec or sudo."""
    if "PKEXEC_UID" in os.environ:
        return pwd.getpwuid(int(os.environ["PKEXEC_UID"]))
    if os.environ.get("SUDO_USER"):
        return pwd.getpwnam(os.environ["SUDO_USER"])
    if os.geteuid() != 0:                     # tests run unprivileged
        name = data.get("local_user")
        return pwd.getpwnam(name) if name else pwd.getpwuid(os.geteuid())
    raise HelperError("Run this through pkexec or sudo, so it knows whose files these are.")


def is_mounted(path: str) -> bool:
    out = run(["findmnt", "-rn", "-M", path], timeout=10)
    return out.returncode == 0 and bool(out.stdout.strip())


def require_connection(paths: Paths, name: str) -> None:
    if not os.path.exists(paths.conf(name)) or not (
            os.path.exists(paths.key(name)) or c.has_info(paths, name)):
        raise HelperError(f"There's no connection named '{name}'. Set it up first.")


def validate_token(raw) -> str:
    """The OAuth token from `rclone authorize`, re-encoded as one line of JSON."""
    try:
        token = json.loads(raw) if isinstance(raw, str) else None
    except json.JSONDecodeError:
        token = None
    if not isinstance(token, dict) or not all(
            isinstance(token.get(k), str) and token.get(k)
            for k in ("access_token", "refresh_token")):
        raise ValidationError("The sign-in didn't return a usable token. Sign in again.")
    keep = {k: v for k, v in token.items()
            if k in ("access_token", "token_type", "refresh_token", "expiry", "expires_in")
            and isinstance(v, (str, int))}
    return json.dumps(keep, separators=(",", ":"))


# ---------------------------------------------------------------- host keys

def validate_host_keys(lines: list[str], host: str, port: int) -> list[str]:
    """known_hosts lines for exactly this host, with real-looking keys."""
    if not isinstance(lines, list) or not lines:
        raise ValidationError("No host key was given for the remote.")
    hostspec = host if port == 22 else f"[{host}]:{port}"
    good = []
    for raw in lines:
        line = str(raw).strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 3 or "\n" in line:
            raise ValidationError("A host key line isn't in known_hosts format.")
        hosts, keytype, blob = fields[0], fields[1], fields[2]
        if keytype not in KEY_TYPES:
            raise ValidationError(f"Unknown host key type '{keytype}'.")
        try:
            base64.b64decode(blob, validate=True)
        except ValueError:
            raise ValidationError("A host key isn't valid base64.") from None
        if not hosts.startswith("|1|") and hostspec not in hosts.split(","):
            raise ValidationError(f"A host key line is for '{hosts}', not {hostspec}.")
        good.append(" ".join(fields[:3]))
    if not good:
        raise ValidationError("No usable host key was given for the remote.")
    return good


# ---------------------------------------------------------------- unit text

def exclude_file(paths: Paths, name: str, m: Mount) -> str:
    return f"{paths.rclone_dir}/{c.crypt_section(name, m.dir)}.exclude"


def rclone_flags(user: pwd.struct_passwd, paths: Paths, name: str, m: Mount,
                 docs: str | None = None, hidden: list[str] | None = None) -> list[str]:
    flags = [
        "allow_other",
        f"uid={user.pw_uid}", f"gid={user.pw_gid}", "umask=022",
        f"config={paths.conf(name)}", f"cache_dir={paths.cache_dir(name)}",
        "vfs_cache_mode=full", f"vfs_cache_max_size={m.cache}", "vfs_cache_max_age=24h",
        f"dir_cache_time={m.refresh}", "timeout=30s", "contimeout=10s",
    ]
    if m.read_only:
        flags.append("read_only")
    if hidden:
        flags.append(f"exclude_from={exclude_file(paths, name, m)}")
    if docs:
        # Drive only: Docs as browser links, hidden, or rclone's default Office exports
        option = c.DOCS_FORMATS[docs][0]
        if option:
            flags.append(option)
    return flags


def helper_options(flags: list[str]) -> str:
    return "rw,_netdev,args2env,syslog," + ",".join(flags)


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


def mount_unit_text(name: str, m: Mount, options: str, label: str = "SFTP") -> str:
    spec = mount_spec(name, m)
    return f"""[Unit]
Description=rclone {label} Mount: {name} {m.remote}
After=network-online.target
Wants=network-online.target

[Mount]
What={spec}
Where={m.dir}
Type=rclone
Options={options}
TimeoutSec=20
"""


def nfs_mount_unit_text(name: str, m: Mount, details: dict) -> str:
    what = c.nfs_what(details.get("host", ""), m.remote).replace("%", "%%")
    return f"""[Unit]
Description={c.NFS_UNIT_MARK}: {name} {m.remote}
After=network-online.target
Wants=network-online.target

[Mount]
What={what}
Where={m.dir}
Type=nfs
Options={c.nfs_options(details, m.read_only)}
TimeoutSec=20
"""


def automount_unit_text(name: str, m: Mount, idle: str = c.IDLE_TIMEOUT) -> str:
    return f"""[Unit]
Description=Automount: {name} {m.remote}
ConditionPathExists={m.dir}

[Automount]
Where={m.dir}
TimeoutIdleSec={idle}

[Install]
WantedBy=multi-user.target
"""


def service_unit_text(name: str, m: Mount, rclone_bin: str, flags: str,
                      label: str = "SFTP") -> str:
    spec = mount_spec(name, m)
    return f"""[Unit]
Description=rclone {label} Mount: {name} {m.remote}
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
ExecStart={rclone_bin} mount "{spec}" {m.dir} {flags}
ExecStop=/usr/bin/fusermount3 -uz {m.dir}
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
"""


def dispatcher_text(name: str, host: str, port: int, dirs: list[str],
                    start_units: list[str], stop_units: list[str],
                    fstypes: str = "fuse.rclone") -> str:
    def arr(items: list[str]) -> str:
        return "(" + " ".join(shlex.quote(i) for i in items) + ")"

    return f"""#!/usr/bin/env bash
# Generated by Saddle Up for connection '{name}'
HOST={shlex.quote(host)}
PORT={shlex.quote(str(port))}
DIRS={arr(dirs)}
START_UNITS={arr(start_units)}
STOP_UNITS={arr(stop_units)}
FSTYPES={shlex.quote(fstypes)}
""" + r"""
case "$2" in
    up|down|pre-down|vpn-up|vpn-down|connectivity-change|dhcp4-change|dhcp6-change) ;;
    *) exit 0 ;;
esac

if timeout 3 bash -c "</dev/tcp/$HOST/$PORT" 2>/dev/null; then
    systemctl start --no-block "${START_UNITS[@]}"
else
    timeout 20 systemctl stop "${STOP_UNITS[@]}" || true
    for d in "${DIRS[@]}"; do
        # Lazy (and for NFS forced): a hard NFS mount to a server that's gone would
        # otherwise freeze whatever touches it
        if findmnt -rn -t "$FSTYPES" -M "$d" >/dev/null; then
            umount -f -l "$d" 2>/dev/null || umount -l "$d" || true
        fi
    done
    systemctl stop "${START_UNITS[@]}" || true
fi
"""


# ---------------------------------------------------------------- mount removal

def remove_mount_units(paths: Paths, mount_dir: str) -> None:
    mu, au, su = c.mount_unit(mount_dir), c.automount_unit(mount_dir), c.service_unit(mount_dir)
    systemctl("disable", "--now", au, su)
    systemctl("stop", mu, timeout=20)
    out = run(["findmnt", "-rn", "-t", "fuse.rclone,nfs,nfs4", "-M", mount_dir], timeout=10)
    if out.returncode == 0 and out.stdout.strip():
        run(["umount", "-l", mount_dir], timeout=20)
    for unit in (au, mu, su):
        remove_file(os.path.join(paths.systemd_dir, unit))
    try:
        os.rmdir(mount_dir)
    except OSError:
        pass


# ---------------------------------------------------------------- commands

def crypt_sections(paths: Paths, name: str) -> dict[str, dict[str, str]]:
    """This connection's crypt remotes ([<name>--xxxxxxxx]) in its conf."""
    if not os.path.exists(paths.conf(name)):
        return {}
    return {k: v for k, v in _sections(paths.conf(name)).items()
            if k.startswith(name + "--") and v.get("type") == "crypt"}


def keep_crypt(paths: Paths, name: str, text: str) -> str:
    """A rewritten conf keeps the encrypted mounts' crypt remotes."""
    extra = crypt_sections(paths, name)
    return text + "".join("\n" + f"[{k}]\n" + "".join(f"{a} = {b}\n" for a, b in v.items())
                          for k, v in extra.items())


def cmd_prepare_connection(data: dict) -> dict:
    paths = Paths()
    name = c.validate_name(data.get("name"))
    host = c.validate_host(data.get("host"))
    port = c.validate_port(data.get("port", 22))
    user = c.validate_user(data.get("user"))
    keys = validate_host_keys(data.get("host_keys"), host, port)
    if c.has_info(paths, name):
        raise HelperError(f"'{name}' is already a {c.KIND_LABELS[c.info_kind(paths, name)]} "
                          "connection.")

    os.makedirs(paths.rclone_dir, exist_ok=True)
    os.chmod(paths.rclone_dir, 0o755)
    os.makedirs(paths.cache_dir(name), mode=0o700, exist_ok=True)

    key = paths.key(name)
    if not os.path.exists(key):
        comment = f"rclone-{name}@{socket.gethostname().split('.')[0]}"
        out = run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", key])
        if out.returncode != 0:
            raise HelperError("Couldn't create the SSH key: " + out.stderr.strip())
    os.chmod(key, 0o600)

    write_file(paths.known_hosts(name), "\n".join(keys) + "\n", 0o644)
    write_file(paths.conf(name), f"""[{name}]
type = sftp
host = {host}
port = {port}
user = {user}
key_file = {key}
known_hosts_file = {paths.known_hosts(name)}
shell_type = unix
disable_hashcheck = true
""", 0o644)

    rclone_bin = shutil.which("rclone")
    if rclone_bin and paths.mode() == "automount" and not os.path.lexists(paths.mount_helper):
        os.symlink(rclone_bin, paths.mount_helper)

    with open(key + ".pub", encoding="utf-8") as f:
        pub = f.read().strip()
    return {"name": name, "pubkey": "restrict " + pub, "mode": paths.mode(),
            "rclone_installed": bool(rclone_bin)}


def cmd_prepare_drive(data: dict) -> dict:
    paths = Paths()
    name = c.validate_name(data.get("name"))
    if os.path.exists(paths.key(name)):
        raise HelperError(f"'{name}' is already an SSH connection.")
    client_id = c.validate_client_id(data.get("client_id"))
    secret = c.validate_client_secret(data.get("client_secret"))
    source, team_drive = c.validate_drive_source(data.get("source"), data.get("team_drive", ""))
    source_name = c.clean_label(data.get("source_name", "")) if team_drive else ""
    docs = c.validate_docs(data.get("docs"))

    if data.get("token"):
        token = validate_token(data.get("token"))
    else:
        # Editing: keep the existing sign-in, which only works with the same client ID
        old = c.read_conf(paths.conf(name)) if os.path.exists(paths.conf(name)) else {}
        if not old.get("token"):
            raise HelperError("Sign in with Google first.")
        if old.get("client_id") != client_id:
            raise HelperError("The client ID changed, so sign in with Google again.")
        token = validate_token(old["token"])

    os.makedirs(paths.rclone_dir, exist_ok=True)
    os.chmod(paths.rclone_dir, 0o755)
    os.makedirs(paths.cache_dir(name), mode=0o700, exist_ok=True)
    write_file(paths.conf(name), keep_crypt(
        paths, name, c.drive_conf_text(name, client_id, secret, token, source, team_drive)),
        0o600)
    write_file(paths.info(name), f"""kind = drive
source = {source}
team_drive = {team_drive}
source_name = {source_name}
client_id = {client_id}
docs = {docs}
""", 0o644)

    rclone_bin = shutil.which("rclone")
    if rclone_bin and paths.mode() == "automount" and not os.path.lexists(paths.mount_helper):
        os.symlink(rclone_bin, paths.mount_helper)
    return {"name": name, "mode": paths.mode(), "rclone_installed": bool(rclone_bin),
            "signed_in": remote_works(paths, name) if rclone_bin else None}


def cmd_prepare_remote(data: dict) -> dict:
    """SMB, WebDAV, OneDrive, Dropbox, S3 or B2: root-only conf plus public info.

    Editing: an empty password keeps the saved one, and OAuth types keep the saved
    sign-in unless a new token comes. Returns the conf text, which the app keeps as
    its own copy for browsing (the caller typed or signed in with all of it)."""
    paths = Paths()
    name = c.validate_name(data.get("name"))
    kind = data.get("kind")
    if kind not in c.STORAGE_TYPES:
        raise ValidationError(f"Unknown connection type '{kind}'.")
    st = c.STORAGE_TYPES[kind]
    if os.path.exists(paths.key(name)):
        raise HelperError(f"'{name}' is already an SSH connection.")
    if c.has_info(paths, name) and c.info_kind(paths, name) != kind:
        raise HelperError(f"'{name}' is already a "
                          f"{c.KIND_LABELS[c.info_kind(paths, name)]} connection.")
    old = c.read_conf(paths.conf(name)) if os.path.exists(paths.conf(name)) else {}
    old_info = c.read_conf(paths.info(name)) if c.has_info(paths, name) else {}
    raw = data.get("values") or {}
    if not isinstance(raw, dict):
        raise ValidationError("values must be an object.")

    values = {}
    for f in st.fields:
        given = raw.get(f.key)
        if f.secret and not given and old.get(f.key):
            values[f.key] = old[f.key]                      # keep (already obscured)
            continue
        if f.hidden and not given:
            given = old_info.get(f.key, old.get(f.key))
        value = f.clean(given)
        if f.obscure and value:
            value = c.obscure(value)
        values[f.key] = value

    token = ""
    if st.oauth:
        if data.get("token"):
            token = validate_token(data.get("token"))
        elif old.get("token"):
            if old.get("client_id", "") != values.get("client_id", ""):
                raise HelperError("The client ID changed, so sign in again.")
            token = validate_token(old["token"])
        else:
            raise HelperError("Sign in first.")

    text = st.conf_text(name, values, token)
    os.makedirs(paths.rclone_dir, exist_ok=True)
    os.chmod(paths.rclone_dir, 0o755)
    os.makedirs(paths.cache_dir(name), mode=0o700, exist_ok=True)
    write_file(paths.conf(name), keep_crypt(paths, name, text), 0o600)
    public = "".join(f"{f.key} = {values[f.key]}\n" for f in st.fields if not f.secret)
    write_file(paths.info(name), f"kind = {kind}\n{public}", 0o644)

    rclone_bin = shutil.which("rclone")
    if rclone_bin and paths.mode() == "automount" and not os.path.lexists(paths.mount_helper):
        os.symlink(rclone_bin, paths.mount_helper)
    if kind == "nfs":
        return {"name": name, "mode": paths.mode(), "rclone_installed": True,
                "signed_in": nfs_reachable(values["host"]), "user_conf": text,
                "nfs_utils": bool(shutil.which("mount.nfs")
                                  or os.path.exists(paths.root + "/usr/sbin/mount.nfs"))}
    return {"name": name, "mode": paths.mode(), "rclone_installed": bool(rclone_bin),
            "signed_in": remote_works(paths, name) if rclone_bin else None,
            "user_conf": text}


def nfs_reachable(host: str, timeout: float = 5) -> bool:
    """Does the NFS server answer on port 2049?"""
    import socket
    try:
        with socket.create_connection((host, 2049), timeout=timeout):
            return True
    except OSError:
        return False


def nfs_listable(mount_dir: str) -> bool:
    """Can the mounted share be listed (with a time limit: a hard mount can hang)?"""
    return run(["timeout", "15", "ls", "-A", mount_dir], timeout=30).returncode == 0


def remote_works(paths: Paths, name: str) -> bool:
    rclone_bin = shutil.which("rclone") or "rclone"
    out = run([rclone_bin, "--config", paths.conf(name), "lsf", "--dirs-only",
               "--max-depth", "1", f"{name}:"], timeout=60)
    return out.returncode == 0


def connection_works(paths: Paths, name: str) -> bool:
    if c.info_kind(paths, name) == "nfs":
        return nfs_reachable(c.read_connection(paths, name).host)
    return remote_works(paths, name) if c.has_info(paths, name) else key_works(paths, name)


def key_works(paths: Paths, name: str) -> bool:
    conf = c.read_conf(paths.conf(name))
    out = run(["ssh", "-i", paths.key(name), "-p", conf.get("port", "22"),
               "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", f"UserKnownHostsFile={paths.known_hosts(name)}",
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
               f"{conf.get('user')}@{conf.get('host')}", "true"], timeout=30)
    return out.returncode == 0


def cmd_apply(data: dict, adopt_dirs: frozenset = frozenset()) -> dict:
    """adopt_dirs (move-in only, not from the caller's JSON): folders whose existing
    units this connection takes over."""
    paths = Paths()
    name = c.validate_name(data.get("name"))
    require_connection(paths, name)
    user = local_user(data)
    mode = paths.mode()
    kind = c.info_kind(paths, name)
    label = c.KIND_LABELS[kind] if kind != "sftp" else "SFTP"
    docs = None
    details: dict = {}
    if kind != "sftp":
        conn = c.read_connection(paths, name)
        details = conn.details
        host, port = conn.host, conn.port
        if kind == "drive":
            docs = conn.docs
    else:
        conf = c.read_conf(paths.conf(name))
        host, port = conf.get("host", ""), int(conf.get("port", "22") or 22)

    wanted: list[Mount] = []
    seen = set()
    for raw in data.get("mounts", []):
        m = Mount(dir=c.validate_mount_dir(raw.get("dir")),
                  remote=c.validate_remote_path(raw.get("remote")),
                  read_only=bool(raw.get("read_only", False)),
                  refresh=c.validate_refresh(raw.get("refresh") or c.DEFAULT_REFRESH),
                  cache=c.validate_cache(raw.get("cache") or c.CACHE_MAX),
                  crypt=c.validate_crypt(raw.get("crypt") or ""),
                  hide_crypt=bool(raw.get("hide_crypt", False)))
        if m.crypt and kind == "sftp":
            raise ValidationError("Encrypted folders work on cloud and network storage "
                                  "connections, not SSH ones.")
        if kind == "nfs":
            if m.crypt:
                raise ValidationError("Encrypted folders need rclone, so they don't work "
                                      "on NFS connections.")
            m.hide_crypt = False
        if m.dir in seen:
            raise ValidationError(f"{m.dir} is listed twice.")
        seen.add(m.dir)
        wanted.append(m)

    old, _ = c.read_mounts(paths, name)
    old_dirs = {m.dir for m in old}

    # Encrypted mounts: one crypt remote each, in the connection's (root-only) conf. A
    # new password and salt are obscured; none given keeps the saved ones.
    crypt_text = ""
    if kind != "sftp":
        saved = crypt_sections(paths, name)
        secrets = {r.get("dir"): r for r in data.get("mounts", []) if isinstance(r, dict)}
        for m in wanted:
            if not m.crypt:
                continue
            section = c.crypt_section(name, m.dir)
            given = secrets.get(m.dir, {})
            if given.get("crypt_password"):
                password = c.obscure(c.Field("p", "The encryption password",
                                             "password").clean(given["crypt_password"]))
                salt_raw = given.get("crypt_salt") or ""
                salt = c.obscure(salt_raw) if salt_raw else ""
            elif section in saved and saved[section].get("password"):
                password = saved[section]["password"]
                salt = saved[section].get("password2", "")
            elif given.get("crypt_copy_from") and saved.get(c.crypt_section(
                    name, c.validate_mount_dir(given["crypt_copy_from"])), {}).get("password"):
                # A cloned mount: the same password and salt as the one it was cloned from
                source = saved[c.crypt_section(name, given["crypt_copy_from"])]
                password, salt = source["password"], source.get("password2", "")
            else:
                raise ValidationError(f"{m.dir} is encrypted: give its password and salt.")
            crypt_text += "\n" + c.crypt_conf_text(section, name, m.remote, m.crypt,
                                                   password, salt)
    # A folder new to this connection must not belong to anything else
    for m in wanted:
        if m.dir in old_dirs or m.dir in adopt_dirs:
            continue
        taken = c.units_for(paths, m.dir)
        if taken:
            raise HelperError(f"{m.dir} is already used by another mount ({taken[0]}).")
        if is_mounted(m.dir):
            raise HelperError(f"Something is already mounted at {m.dir}.")

    removed = []
    for m in old:
        if m.dir not in seen:
            remove_mount_units(paths, m.dir)
            remove_file(exclude_file(paths, name, m))
            removed.append(m.dir)

    rclone_bin = shutil.which("rclone") or "/usr/bin/rclone"
    start_units, stop_units = [], []
    for m in wanted:
        mu, au, su = c.mount_unit(m.dir), c.automount_unit(m.dir), c.service_unit(m.dir)
        hidden = c.hidden_paths(m, wanted)
        efile = exclude_file(paths, name, m)
        if hidden:
            # The folder itself and everything in it
            write_file(efile, "".join(f"{c.glob_escape(h)}/\n{c.glob_escape(h)}/**\n"
                                      for h in hidden), 0o644)
        else:
            remove_file(efile)
        flags = rclone_flags(user, paths, name, m, docs, hidden)
        os.makedirs(m.dir, exist_ok=True)
        if kind == "nfs":
            # Linux mounts NFS itself, so plain units work on Atomic Fedora too
            if os.path.exists(os.path.join(paths.systemd_dir, su)):
                systemctl("disable", "--now", su)
                remove_file(os.path.join(paths.systemd_dir, su))
            if m.dir in adopt_dirs:
                systemctl("disable", mu)        # the old unit mounted at boot by itself
            write_file(os.path.join(paths.systemd_dir, mu), nfs_mount_unit_text(name, m, details))
            write_file(os.path.join(paths.systemd_dir, au), automount_unit_text(name, m, "0"))
            start_units.append(au)
            stop_units.append(mu)
        elif mode == "automount":
            if os.path.exists(os.path.join(paths.systemd_dir, su)):
                systemctl("disable", "--now", su)
                remove_file(os.path.join(paths.systemd_dir, su))
            write_file(os.path.join(paths.systemd_dir, mu),
                       mount_unit_text(name, m, helper_options(flags), label))
            write_file(os.path.join(paths.systemd_dir, au), automount_unit_text(name, m))
            start_units.append(au)
            stop_units.append(mu)
        else:
            for unit in (au, mu):
                if os.path.exists(os.path.join(paths.systemd_dir, unit)):
                    systemctl("disable", "--now", unit)
                    remove_file(os.path.join(paths.systemd_dir, unit))
            write_file(os.path.join(paths.systemd_dir, su),
                       service_unit_text(name, m, rclone_bin, cli_flags(flags), label))
            start_units.append(su)
            stop_units.append(su)

    if kind != "sftp" and (crypt_text or crypt_sections(paths, name)):
        sections = {k: v for k, v in _sections(paths.conf(name)).items()
                    if not (k.startswith(name + "--") and v.get("type") == "crypt")}
        base = "\n".join(f"[{k}]\n" + "".join(f"{a} = {b}\n" for a, b in v.items())
                         for k, v in sections.items())
        write_file(paths.conf(name), base + crypt_text, 0o600)
    write_file(paths.mounts_file(name), "".join(
        f"{m.dir}\t{m.remote}\t{'yes' if m.read_only else 'no'}\t{m.refresh}\t{m.cache}"
        + (f"\t{m.crypt}\t{'hide' if m.hide_crypt else ''}".rstrip("\t")
           if (m.crypt or m.hide_crypt) else "") + "\n"
        for m in wanted), 0o644)
    systemctl("daemon-reload")

    busy = []
    for m, start, stop in zip(wanted, start_units, stop_units):
        systemctl("enable", start)
        was_mounted = is_mounted(m.dir)
        systemctl("stop", stop, timeout=20)
        if was_mounted and is_mounted(m.dir):
            # A file or folder in it is open: it keeps the old settings until unmounted
            busy.append(m.dir)
        if mode == "automount" or kind == "nfs":
            systemctl("restart", start)
        else:
            systemctl("start", "--no-block", start)

    if wanted:
        os.makedirs(paths.dispatch_dir, exist_ok=True)
        write_file(paths.dispatcher(name),
                   dispatcher_text(name, host, port, [m.dir for m in wanted],
                                   start_units, stop_units,
                                   "nfs,nfs4" if kind == "nfs" else "fuse.rclone"), 0o755)
    else:
        remove_file(paths.dispatcher(name))
    systemctl("restart", "NetworkManager-dispatcher.service")
    systemctl("reset-failed")

    result = {"name": name, "mode": mode, "mounts": [m.to_dict() for m in wanted],
              "removed": removed, "busy": busy, "kind": kind,
              "key_ok": connection_works(paths, name), "readable": None}
    if wanted and result["key_ok"] and kind == "nfs":
        result["readable"] = nfs_listable(wanted[0].dir)
    elif wanted and result["key_ok"]:
        out = run([rclone_bin, "--config", paths.conf(name), "lsf", "--max-depth", "1",
                   f"{name}:{wanted[0].remote}"], timeout=30)
        result["readable"] = out.returncode == 0
    return result


def cmd_remove_connection(name: str) -> dict:
    paths = Paths()
    name = c.validate_name(name)
    mounts, _ = c.read_mounts(paths, name)
    remove_file(paths.dispatcher(name))
    for m in mounts:
        remove_mount_units(paths, m.dir)
        remove_file(exclude_file(paths, name, m))
    systemctl("daemon-reload")
    systemctl("reset-failed")
    pub = ""
    if os.path.exists(paths.key(name) + ".pub"):
        with open(paths.key(name) + ".pub", encoding="utf-8") as f:
            pub = " ".join(f.read().split()[:2])
    for p in (paths.conf(name), paths.key(name), paths.key(name) + ".pub",
              paths.known_hosts(name), paths.mounts_file(name), paths.info(name)):
        remove_file(p)
    shutil.rmtree(paths.cache_dir(name), ignore_errors=True)
    return {"name": name, "removed_mounts": [m.dir for m in mounts], "pubkey": pub}


def cmd_rename(data: dict) -> dict:
    """Rename a connection: its files, key, rclone remote (and encrypted mounts'
    remotes), cache and network script move to the new name, then its mounts are
    rewritten in place (same folders). The key itself doesn't change, so the remote
    side needs nothing."""
    paths = Paths()
    old = c.validate_name(data.get("old"))
    new = c.validate_name(data.get("new"))
    if old == new:
        raise ValidationError("That's already its name.")
    require_connection(paths, old)
    if any(os.path.exists(p) for p in (paths.conf(new), paths.key(new), paths.info(new),
                                       paths.mounts_file(new))):
        raise HelperError(f"There's already a connection named '{new}'.")
    kind = c.info_kind(paths, old)
    mounts, imported = c.read_mounts(paths, old)

    # The conf: [old] -> [new], [old--xxxx] crypt remotes -> [new--xxxx] over new:,
    # an SSH conf's key and known_hosts paths
    sections = _sections(paths.conf(old))
    renamed: dict[str, dict[str, str]] = {}
    for section, values in sections.items():
        values = dict(values)
        if section == old:
            section = new
            if kind == "sftp":
                values["key_file"] = paths.key(new)
                values["known_hosts_file"] = paths.known_hosts(new)
        elif section.startswith(old + "--") and values.get("type") == "crypt":
            section = new + section[len(old):]
            remote = values.get("remote", "")
            if remote.startswith(old + ":"):
                values["remote"] = new + remote[len(old):]
        renamed[section] = values
    conf_mode = 0o644 if kind == "sftp" else 0o600
    if renamed:
        write_file(paths.conf(new), "\n".join(
            f"[{k}]\n" + "".join(f"{a} = {b}\n" for a, b in v.items())
            for k, v in renamed.items()), conf_mode)
    else:                                   # NFS: a comment, no remote
        shutil.copyfile(paths.conf(old), paths.conf(new))
        os.chmod(paths.conf(new), conf_mode)

    for src, dst in ((paths.key(old), paths.key(new)),
                     (paths.key(old) + ".pub", paths.key(new) + ".pub"),
                     (paths.known_hosts(old), paths.known_hosts(new)),
                     (paths.info(old), paths.info(new)),
                     (paths.mounts_file(old), paths.mounts_file(new))):
        if os.path.exists(src):
            os.replace(src, dst)
    if os.path.isdir(paths.cache_dir(old)) and not os.path.exists(paths.cache_dir(new)):
        os.replace(paths.cache_dir(old), paths.cache_dir(new))
    for m in mounts:
        remove_file(exclude_file(paths, old, m))
    remove_file(paths.dispatcher(old))
    remove_file(paths.conf(old))

    result = {"old": old, "new": new, "mounts": [], "busy": []}
    if mounts:
        applied = cmd_apply({"name": new, "mounts": [m.to_dict() for m in mounts],
                             "local_user": data.get("local_user")},
                            adopt_dirs=frozenset(m.dir for m in mounts) if imported
                            else frozenset())
        result.update(mounts=applied["mounts"], busy=applied["busy"])
    else:
        systemctl("restart", "NetworkManager-dispatcher.service")
    return result


def cmd_ensure_deps() -> dict:
    paths = Paths()
    installed = []
    if not shutil.which("rclone"):
        if paths.mode() == "service":
            cmd = ["rpm-ostree", "install", "-y", "--idempotent", "--apply-live",
                   "rclone", "fuse3"]
        elif shutil.which("dnf"):
            cmd = ["dnf", "install", "-y", "rclone", "fuse3"]
        elif shutil.which("apt-get"):
            cmd = ["apt-get", "install", "-y", "rclone", "fuse3"]
        else:
            raise HelperError("Install rclone and fuse3 with your package manager first.")
        out = run(cmd, timeout=900)
        if out.returncode != 0:
            raise HelperError("Installing rclone failed: " + (out.stderr or out.stdout)[-500:])
        installed = ["rclone", "fuse3"]
    rclone_bin = shutil.which("rclone")
    if rclone_bin and paths.mode() == "automount" and not os.path.lexists(paths.mount_helper):
        os.symlink(rclone_bin, paths.mount_helper)
    return {"installed": installed, "rclone": rclone_bin, "mode": paths.mode()}


def cmd_make_dir(data: dict) -> dict:
    """Create the user's default folder for new mounts (Preferences), after they agreed."""
    path = c.validate_mount_base(data.get("path", ""))
    if os.path.lexists(path) and not os.path.isdir(path):
        raise HelperError(f"{path} exists but isn't a folder.")
    try:
        os.makedirs(path, mode=0o755, exist_ok=True)
    except OSError as e:
        if e.errno == 30:                # EROFS: / is read-only on Atomic Fedora
            raise HelperError(f"Can't create {path}: that part of the system is read-only "
                              "(on Atomic Fedora, use a folder under /var, such as "
                              f"/var{path}).") from None
        raise
    return {"path": path}


def cmd_fix_permissions() -> dict:
    """Make the non-secret files readable again after the terminal installer ran."""
    paths = Paths()
    if not os.path.isdir(paths.rclone_dir):
        return {"fixed": []}
    os.chmod(paths.rclone_dir, 0o755)
    fixed = []
    for name in c.connection_names(paths):
        if c.has_info(paths, name):
            for p in (paths.info(name), paths.mounts_file(name)):
                if os.path.exists(p):
                    os.chmod(p, 0o644)
                    fixed.append(p)
            if os.path.exists(paths.conf(name)):
                os.chmod(paths.conf(name), 0o600)       # holds a password or token
            continue
        for p in (paths.conf(name), paths.mounts_file(name), paths.known_hosts(name),
                  paths.key(name) + ".pub"):
            if os.path.exists(p):
                os.chmod(p, 0o644)
                fixed.append(p)
        os.chmod(paths.key(name), 0o600)
    return {"fixed": fixed}


def _sections(path: str) -> dict[str, dict[str, str]]:
    """An rclone.conf with several remotes: {section: {key: value}}."""
    out: dict[str, dict[str, str]] = {}
    current = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1].strip()
                out[current] = {}
            elif current is not None and "=" in line and not line.startswith(("#", ";")):
                key, _, value = line.partition("=")
                out[current][key.strip()] = value.strip()
    return out


def _write_sections(path: str, sections: dict[str, dict[str, str]]) -> None:
    text = "\n".join(f"[{name}]\n" + "".join(f"{k} = {v}\n" for k, v in values.items())
                     for name, values in sections.items())
    write_file(path, text, 0o600)


def cmd_adopt_legacy(data: dict) -> dict:
    """Turn the NAS installer's remotes (one shared /etc/rclone/rclone.conf, its own key
    and known_hosts, no mounts list) into ordinary connections, then rewrite their units
    with this app's settings. The key itself is kept, so the NAS still accepts it."""
    paths = Paths()
    shared = os.path.join(paths.rclone_dir, "rclone.conf")
    legacy = c.legacy_remotes(paths)
    if not legacy or not os.path.exists(shared):
        raise HelperError("There are no NAS installer mounts to move.")
    sections = _sections(shared)
    adopted, results = [], []
    old_files: set[str] = set()         # the moved remotes' old key and known_hosts
    for name, mounts in legacy.items():
        conf = sections.get(name)
        if not conf or conf.get("type") != "sftp":
            continue
        if os.path.exists(paths.conf(name)):
            raise HelperError(f"There's already a connection named '{name}'.")
        host = c.validate_host(conf.get("host", ""))
        port = c.validate_port(conf.get("port", "22") or 22)
        user = c.validate_user(conf.get("user", ""))
        old_key = conf.get("key_file", "")
        if not old_key or not os.path.exists(old_key):
            raise HelperError(f"'{name}' has no key file at {old_key or '(none)'}.")
        os.makedirs(paths.rclone_dir, exist_ok=True)
        os.chmod(paths.rclone_dir, 0o755)
        os.makedirs(paths.cache_dir(name), mode=0o700, exist_ok=True)
        shutil.copyfile(old_key, paths.key(name))
        os.chmod(paths.key(name), 0o600)
        if os.path.exists(old_key + ".pub"):
            shutil.copyfile(old_key + ".pub", paths.key(name) + ".pub")
        else:
            out = run(["ssh-keygen", "-y", "-f", paths.key(name)])
            write_file(paths.key(name) + ".pub", out.stdout, 0o644)
        os.chmod(paths.key(name) + ".pub", 0o644)
        old_known = conf.get("known_hosts_file", "")
        if old_known and os.path.exists(old_known):
            with open(old_known, encoding="utf-8") as f:
                known = f.read()
        else:
            known = ""
        write_file(paths.known_hosts(name), known, 0o644)
        write_file(paths.conf(name), f"""[{name}]
type = sftp
host = {host}
port = {port}
user = {user}
key_file = {paths.key(name)}
known_hosts_file = {paths.known_hosts(name)}
shell_type = unix
disable_hashcheck = true
""", 0o644)
        # No .mounts file yet, so apply treats the old units' folders as this
        # connection's own and rewrites them in place
        results.append(cmd_apply({"name": name, "mounts": [m.to_dict() for m in mounts],
                                  "local_user": data.get("local_user")}))
        adopted.append(name)
        sections.pop(name)
        old_files.update(p for p in (old_key, old_known)
                         if p and os.path.dirname(p) == paths.rclone_dir
                         and p not in (paths.key(name), paths.known_hosts(name)))

    if not adopted:
        raise HelperError("The NAS installer's settings file has none of those remotes.")
    # Tidy up what only the moved remotes used
    still_used = {v.get(k) for v in sections.values() for k in ("key_file", "known_hosts_file")}
    for path in old_files - still_used:
        remove_file(path)
        if os.path.basename(path).startswith("id_"):
            remove_file(path + ".pub")
    if sections:
        _write_sections(shared, sections)
    else:
        remove_file(shared)
        remove_file(os.path.join(paths.dispatch_dir, "99-rclone-automount"))
        shutil.rmtree(os.path.join(paths.cache_base, "rclone"), ignore_errors=True)
        systemctl("restart", "NetworkManager-dispatcher.service")
    return {"adopted": adopted, "mounts": sum(len(r["mounts"]) for r in results),
            "busy": [d for r in results for d in r.get("busy", [])]}


def cmd_test(name: str) -> dict:
    """Does the connection work with the mounts' own credentials, and can each mount's
    remote folder be read? (Runs as root, like the mounts.)"""
    paths = Paths()
    name = c.validate_name(name)
    require_connection(paths, name)
    if c.info_kind(paths, name) == "nfs":
        return nfs_test(paths, name)
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        raise HelperError("rclone isn't installed yet.")
    mounts, _ = c.read_mounts(paths, name)
    first = run([rclone_bin, "--config", paths.conf(name), "--contimeout", "10s",
                 "--timeout", "30s", "lsf", "--dirs-only", "--max-depth", "1", f"{name}:"],
                timeout=90)
    tail = (first.stderr.strip().splitlines() or [""])[-1][:300]
    works = first.returncode == 0
    folders = []
    for m in mounts:
        if not works:
            folders.append({"dir": m.dir, "remote": m.remote, "ok": None})
            continue
        out = run([rclone_bin, "--config", paths.conf(name), "--contimeout", "10s",
                   "--timeout", "30s", "lsf", "--max-depth", "1", f"{name}:{m.remote}"],
                  timeout=90)
        folders.append({"dir": m.dir, "remote": m.remote, "ok": out.returncode == 0,
                        "error": (out.stderr.strip().splitlines() or [""])[-1][:300]})
    if c.info_kind(paths, name) == "sftp":
        key_ok = key_works(paths, name)
        if not key_ok and not tail:
            tail = "The remote doesn't accept this connection's key."
    return {"name": name, "works": works, "error": "" if works else tail, "folders": folders}


def nfs_test(paths: Paths, name: str) -> dict:
    """NFS: is the server there, and does each share mount and list? Opening the
    folder sets off its automount."""
    conn = c.read_connection(paths, name)
    works = nfs_reachable(conn.host)
    folders = []
    for m in conn.mounts:
        if not works:
            folders.append({"dir": m.dir, "remote": m.remote, "ok": None})
            continue
        ok = nfs_listable(m.dir) and is_mounted(m.dir)
        error = ""
        if not ok:
            log = run(["journalctl", "--no-pager", "-n", "5", "-o", "cat",
                       "-u", c.mount_unit(m.dir)], timeout=20).stdout.strip().splitlines()
            error = (log or ["It didn't mount."])[-1][:300]
        folders.append({"dir": m.dir, "remote": m.remote, "ok": ok, "error": error})
    return {"name": name, "works": works, "folders": folders,
            "error": "" if works else f"Nothing answers on {conn.host} port 2049 (NFS)."}


def cmd_adopt_nfs(data: dict) -> dict:
    """Take over NFS mounts made outside Saddle Up (one server's units): make an NFS
    connection with their options, rewrite the units in this app's format and drop
    the old installer's dispatcher once nothing of it is left."""
    paths = Paths()
    host = c.Field("host", "Server address", "nfshost").clean(data.get("host"))
    name = c.validate_name(data.get("name"))
    group = c.legacy_nfs(paths).get(host)
    if not group:
        raise HelperError(f"There are no outside NFS mounts from {host} to move in.")
    if os.path.exists(paths.conf(name)) or os.path.exists(paths.key(name)):
        raise HelperError(f"There's already a connection named '{name}'.")
    # Mounts here already listed by a connection stay theirs
    owned = {m.dir for conn in c.read_all(paths) for m in conn.mounts}
    mounts = [m for m in group["mounts"] if m.dir not in owned]
    cmd_prepare_remote({"name": name, "kind": "nfs",
                        "values": {"host": host, "options": group["options"]}})
    result = cmd_apply({"name": name, "mounts": [m.to_dict() for m in mounts],
                        "local_user": data.get("local_user")},
                       adopt_dirs=frozenset(m.dir for m in mounts))
    old_dispatcher = os.path.join(paths.dispatch_dir, "99-nfs-automount")
    dropped = False
    if not c.legacy_nfs(paths) and os.path.exists(old_dispatcher):
        remove_file(old_dispatcher)
        systemctl("restart", "NetworkManager-dispatcher.service")
        dropped = True
    return {"name": name, "mounts": len(result["mounts"]), "busy": result["busy"],
            "key_ok": result["key_ok"], "dropped_dispatcher": dropped}


def cmd_logs(name: str, mount_dir: str) -> dict:
    c.validate_name(name)
    mount_dir = c.validate_mount_dir(mount_dir)
    units = [c.mount_unit(mount_dir), c.automount_unit(mount_dir), c.service_unit(mount_dir)]
    args = ["journalctl", "--no-pager", "-n", "80", "-o", "short-iso"]
    for u in units:
        args += ["-u", u]
    out = run(args, timeout=30)
    return {"log": out.stdout}


# ---------------------------------------------------------------- entry point

def read_input() -> dict:
    text = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not text.strip():
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValidationError("Input must be a JSON object.")
    return data


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    os.umask(0o022)
    try:
        if not argv:
            raise HelperError("No command given.")
        cmd, args = argv[0], argv[1:]
        if cmd == "prepare-connection":
            result = cmd_prepare_connection(read_input())
        elif cmd == "prepare-drive":
            result = cmd_prepare_drive(read_input())
        elif cmd == "prepare-remote":
            result = cmd_prepare_remote(read_input())
        elif cmd == "rename":
            result = cmd_rename(read_input())
        elif cmd == "adopt-nfs":
            result = cmd_adopt_nfs(read_input())
        elif cmd == "adopt-legacy":
            result = cmd_adopt_legacy(read_input())
        elif cmd == "test" and len(args) == 1:
            result = cmd_test(args[0])
        elif cmd == "apply":
            result = cmd_apply(read_input())
        elif cmd == "remove-connection" and len(args) == 1:
            result = cmd_remove_connection(args[0])
        elif cmd == "ensure-deps":
            result = cmd_ensure_deps()
        elif cmd == "make-dir":
            result = cmd_make_dir(read_input())
        elif cmd == "fix-permissions":
            result = cmd_fix_permissions()
        elif cmd == "logs" and len(args) == 2:
            result = cmd_logs(args[0], args[1])
        else:
            raise HelperError(f"Unknown command: {' '.join(argv)}")
    except (HelperError, ValidationError, c.StateLocked, OSError, json.JSONDecodeError,
            KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
