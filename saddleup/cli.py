"""saddle-up-cli: Saddle Up in a terminal, for SSH sessions and machines without a desktop.

Run it with no arguments for menus, like the original installer script, or give it a
command (see --help) for scripts. Changes apply at once; root steps go through sudo.
Same files, same helper and the same checks as the window.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import shutil
import subprocess
import sys
import textwrap

from . import backup as bk
from . import common as c
from . import filesearch
from . import vault
from .common import Connection, Mount
from .gui.backend import Backend, BackendError, Cancelled

TYPE_NAMES = {"ssh": "sftp", **{k: k for k in c.KIND_LABELS if k != "sftp"}}
STATUS_MARKS = {"mounted": "●", "ready": "○", "connecting": "…", "off": "-", "failed": "✗",
                "not-applied": "?", "disabled": "x"}


class Quit(Exception):
    """The user asked to stop (q, Ctrl+C or Ctrl+D)."""


# ---------------------------------------------------------------- prompts

def say(text: str = "") -> None:
    print(text, flush=True)


def ok(text: str) -> None:
    say(f"\033[32m✓\033[0m {text}" if sys.stdout.isatty() else f"OK: {text}")


def warn(text: str) -> None:
    say(f"\033[33m!\033[0m {text}" if sys.stdout.isatty() else f"WARNING: {text}")


def ask(question: str, default: str = "", secret: bool = False) -> str:
    hint = f" [{default}]" if default and not secret else ""
    prompt = "> " if question == ">" else f"{question}{hint}: "
    try:
        reply = getpass.getpass(prompt) if secret else input(prompt)
    except (EOFError, KeyboardInterrupt):
        say()
        raise Quit() from None
    if secret:
        return reply or default
    return reply.strip() or default


def copy_to_clipboard(text: str) -> str | None:
    """Puts text on the desktop clipboard. Returns how ("wl-copy", "xclip", "xsel", or
    "terminal" for an OSC 52 request), or None when there's no way to."""
    tools = []
    if os.environ.get("WAYLAND_DISPLAY"):
        tools.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        tools += [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
    for cmd in tools:
        if not shutil.which(cmd[0]):
            continue
        try:
            # These fork to keep serving the clipboard, so no pipes for them to hold open
            out = subprocess.run(cmd, input=text.encode(), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out.returncode == 0:
            return cmd[0]
    if sys.stdout.isatty():
        # Over SSH or on a bare console: ask the terminal itself (OSC 52)
        sys.stdout.write(f"\033]52;c;{base64.b64encode(text.encode()).decode()}\a")
        sys.stdout.flush()
        return "terminal"
    return None


def offer_copy(text: str, what: str = "the key") -> None:
    """Asks whether to copy text to the clipboard (only when someone's at the terminal)."""
    if not sys.stdin.isatty() or not yes_no(f"Copy {what} to the clipboard?", True):
        return
    how = copy_to_clipboard(text)
    if how == "terminal":
        say(f"Asked your terminal to copy {what}. If pasting doesn't work, your terminal "
            "doesn't allow that: select the line above and copy it.")
    elif how:
        ok(f"Copied {what}")
    else:
        warn("Couldn't reach a clipboard. Select the line above and copy it.")


def yes_no(question: str, default: bool = False) -> bool:
    reply = ask(f"{question} [{'Y/n' if default else 'y/N'}]")
    return default if not reply else reply.lower().startswith("y")


def choose(question: str, options: list[tuple[str, str]], default: str | None = None) -> str:
    """Numbered choice; returns the option's value."""
    say(question)
    for i, (_value, label) in enumerate(options, 1):
        say(f"  {i}) {label}")
    values = [v for v, _ in options]
    dflt = str(values.index(default) + 1) if default in values else ""
    while True:
        reply = ask("Number", dflt)
        if reply.isdigit() and 1 <= int(reply) <= len(options):
            return values[int(reply) - 1]
        say("  Pick one of the numbers.")


def ask_valid(question: str, check, default: str = "", secret: bool = False,
              explain: str = ""):
    """explain: shown when the reply is ? (not for secrets, where ? could be typed)."""
    if explain and not secret:
        question += " (? explains)"
    while True:
        reply = ask(question, default, secret)
        if explain and not secret and reply.strip() == "?":
            say(textwrap.indent(explain, "  "))
            continue
        try:
            return check(reply)
        except c.ValidationError as e:
            say(f"  {e}")


def form_help(kind: str, label: str) -> str:
    return next((text for name, text in c.form_help(kind) if name == label), "")


# ---------------------------------------------------------------- the CLI

class CLI:
    def __init__(self, backend: Backend | None = None):
        self.b = backend or Backend()
        self.b.elevate = "sudo"
        self.b.terminal = True

    # ---------------------------------------------------------- state
    def connections(self) -> list[Connection]:
        try:
            return self.b.load()
        except c.StateLocked:
            warn("The settings in /etc/rclone are readable by root only (changed by a "
                 "terminal installer). Unlocking them…")
            self.b.fix_permissions()
            return self.b.load()

    def find(self, name: str) -> Connection:
        for conn in self.connections():
            if conn.name == name:
                return conn
        raise BackendError(f"There's no connection named '{name}'. "
                           "See 'saddle-up-cli list'.")

    def find_mount(self, local: str) -> tuple[Connection, Mount]:
        local = local.rstrip("/") or "/"
        for conn in self.connections():
            for m in conn.mounts:
                if m.dir == local:
                    return conn, m
        raise BackendError(f"No connection mounts anything at {local}.")

    def taken(self, conn: Connection, path: str) -> str | None:
        for x in self.connections():
            if x.name != conn.name and any(m.dir == path for m in x.mounts):
                return f"it's used by '{x.name}'"
        own = {m.dir for m in conn.mounts}
        if path not in own and self.b.mounts.in_use(path):
            return "another mount already uses it"
        return None

    # ---------------------------------------------------------- list / status
    def cmd_list(self) -> None:
        conns = self.connections()
        if not conns:
            say("No connections yet. Add one with 'saddle-up-cli add'.")
        mode = self.b.mode()
        search = self.b.search_state()
        for conn in conns:
            say(f"{conn.name}  ({conn.describe()})"
                + ("  DISABLED" if c.connection_disabled(conn.mounts) else ""))
            if not conn.mounts:
                say("    (no mounts)")
            for m in conn.mounts:
                st = self.b.status(m)
                opts = ", ".join(["read-only" if m.read_only else "read/write"]
                                 + ([] if conn.is_nfs else
                                    [f"refresh {m.refresh}", f"cache {m.cache}"])
                                 + ([c.idle_note(m)] if self.has_idle(conn) else
                                    [c.startup_note(m)] if conn.is_nfs and m.startup
                                    and self.has_startup(conn) else [])
                                 + (["encrypted"] if m.crypt else [])
                                 + (["hides encrypted"] if m.hide_crypt else [])
                                 + (["not in file search"] if filesearch.is_out(
                                     search, conn.name, m.dir) else []))
                say(f"    {STATUS_MARKS.get(st.state, ' ')} {m.dir:<28} ← {m.remote}"
                    f"   [{st.text}; {opts}]")
        legacy = c.legacy_remotes(self.b.paths)
        if legacy:
            warn("The NAS installer's mounts (" + ", ".join(legacy) + ") aren't in Saddle Up "
                 "yet: 'saddle-up-cli adopt' moves them in.")
        for host, group in self.outside_nfs().items():
            warn(f"{len(group['mounts'])} NFS shares from {host} were set up outside Saddle "
                 "Up: 'saddle-up-cli adopt' moves them in.")
        if conns:
            say("\n● mounted  ○ mounts when opened  - off  ✗ failed  x disabled  ? not applied"
                + ("  (always-on services)" if mode == "service" else ""))

    # ---------------------------------------------------------- connections
    def cmd_add(self, kind: str | None = None) -> None:
        names = {x.name for x in self.connections()}
        if kind is None:
            kind = choose("What kind of storage?", [
                ("sftp", "SSH: another computer"), ("drive", "Google Drive"),
                *[(k, t.label) for k, t in c.STORAGE_TYPES.items()]], "sftp")
        name = ask_valid("Connection name, e.g. nas or cloud (lowercase letters, digits, - or _)",
                         lambda v: self._new_name(v, names))
        self.setup(kind, name, None)

    @staticmethod
    def _new_name(value: str, names: set[str]) -> str:
        name = c.validate_name(value)
        if name in names:
            raise c.ValidationError(f"There's already a connection named '{name}'.")
        return name

    def cmd_rename(self, old: str, new: str) -> Connection:
        conn = self.find(old)
        new = c.validate_name(new)
        if new != conn.name and any(x.name == new for x in self.connections()):
            raise c.ValidationError(f"There's already a connection named '{new}'.")
        say(f"Renaming '{conn.name}' to '{new}' (sudo)…")
        result = self.b.rename(conn.name, new)
        self.b.rename_connection_base(conn.name, new)
        ok(f"Renamed to '{new}'" + (f"; {len(result['mounts'])} mounts rewritten"
                                     if result.get("mounts") else ""))
        for d in result.get("busy") or []:
            warn(f"{d} is in use and switches over once it's unmounted.")
        return self.find(new)

    def cmd_edit(self, name: str) -> None:
        conn = self.find(name)
        if sys.stdin.isatty():
            others = {x.name for x in self.connections() if x.name != conn.name}

            def check(value: str) -> str:
                value = c.validate_name(value)
                if value in others:
                    raise c.ValidationError(f"There's already a connection named '{value}'.")
                return value

            new = ask_valid("Connection name", check, conn.name)
            if new != conn.name:
                conn = self.cmd_rename(conn.name, new)
                if not yes_no("Change its other settings too?", False):
                    return
        self.setup(conn.kind, conn.name, conn)
        if conn.mounts:
            self.apply(conn.name, conn.mounts, "Restarting its mounts with the new settings")

    def setup(self, kind: str, name: str, existing: Connection | None,
              prefill: Connection | None = None) -> None:
        source = existing or prefill
        if kind == "sftp":
            self.setup_ssh(name, source)
        elif kind == "drive":
            self.setup_drive(name, source, existing is not None)
        else:
            self.setup_remote(kind, name, source, existing is not None)

    def ensure_rclone(self) -> None:
        if not self.b.rclone_installed():
            say("rclone isn't installed yet; installing rclone and fuse3 (sudo)…")
            self.b.ensure_deps()

    def setup_ssh(self, name: str, old: Connection | None) -> None:
        host = ask_valid("Remote address (IP or hostname)", c.validate_host,
                         explain=form_help("sftp", "Remote address"), default=
                         old.host if old else "")
        port = ask_valid("SSH port", c.validate_port, str(old.port if old else 22),
                         explain=form_help("sftp", "SSH port"))
        user = ask_valid("Remote user", c.validate_user, old.user if old else self.b.user,
                         explain=form_help("sftp", "Remote user") + "\n"
                         + form_help("sftp", "SSH key"))
        if not self.b.reachable(host, port):
            raise BackendError(f"Can't reach {host} on port {port} from here.")
        lines = self.b.known_host_lines(host, port)
        if lines:
            ok(f"Using the host key you already trust for {self.b.hostspec(host, port)}")
        else:
            lines = self.b.keyscan(host, port)
            say(f"\nYou haven't connected to {self.b.hostspec(host, port)} before. "
                "Its host key fingerprints are:")
            for line in self.b.fingerprints(lines):
                say("    " + line)
            if not yes_no("Do these match the remote machine (check with 'ssh-keygen -lf "
                          "/etc/ssh/ssh_host_ed25519_key.pub' there)?"):
                raise Quit()
        self.ensure_rclone()
        result = self.b.prepare(name, host, port, user, lines)
        conn = Connection(name, host, port, user)
        say(f"Adding this connection's key on {host} (logs in with your usual key or "
            "password)…")
        try:
            dropped = self.b.install_pubkey(conn, result["pubkey"])
            ok(f"'{name}' is ready" + (f" (replaced {dropped} older key)" if dropped else ""))
        except BackendError as e:
            warn(f"The key couldn't be added: {e}")
            say(f"\nOnce your own SSH login works, 'saddle-up-cli edit {name}' adds the "
                "connection's key (key 2) for you.\nOr add key 2 by hand: put this line in "
                f"{user}@{host}:~/.ssh/authorized_keys, then check it with "
                f"'saddle-up-cli test {name}':\n\n{result['pubkey']}\n")
            offer_copy(result["pubkey"])

    def sign_in(self, kind: str, client_id: str, secret: str) -> str:
        """A browser sign-in here, or a token pasted from another computer."""
        label = c.KIND_LABELS[kind]
        here = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        how = choose(f"Sign in to {label}:", [
            ("here", "In a browser on this computer"),
            ("paste", "On another computer with a browser, then paste the result")],
            "here" if here else "paste")
        if how == "here":
            self.ensure_rclone()
            say("Your browser opens; finish signing in there…")
            return self.b.authorize(client_id, secret, kind)
        args = f'"{kind}"' + (f' "{client_id}" "{secret}"' if client_id else "")
        say(f"\nOn a computer with rclone and a browser, run:\n\n    rclone authorize {args}\n\n"
            "When it finishes, paste everything it printed between the ---> and <--- "
            "lines (one line of JSON), then press Enter.")
        raw = ask("Token")
        token = None
        try:
            from .gui.backend import parse_authorize_output
            token = parse_authorize_output(raw) or (raw if json.loads(raw) else None)
        except (json.JSONDecodeError, ImportError):
            token = None
        if not token:
            raise BackendError("That doesn't look like rclone's token.")
        return token

    def setup_drive(self, name: str, old: Connection | None, editing: bool) -> None:
        saved = self.b.read_user_conf(name) if editing else {}
        say("Google Drive needs your own client ID (see docs/google-client-id.md, or "
            "https://rclone.org/drive/#making-your-own-client-id).")
        client_id = ask_valid("Client ID", c.validate_client_id, old.client_id if old else "",
                              explain=form_help("drive", "Client ID and secret"))
        secret = ask_valid("Client secret" + (" (Enter keeps the saved one)"
                                              if saved.get("client_secret") else ""),
                           c.validate_client_secret, saved.get("client_secret", ""),
                           secret=True)
        token = None
        if not saved.get("token") or client_id != (old.client_id if old else "") \
                or yes_no("Sign in with Google again?"):
            token = self.sign_in("drive", client_id, secret)
        options = [("my-drive", "My Drive"), ("shared-with-me", "Shared with me")]
        try:
            for team_id, team_name in self.b.shared_drives(client_id, secret, token, name):
                options.append((f"shared-drive:{team_id}:{team_name}",
                                f"Shared drive: {team_name}"))
        except BackendError as e:
            warn(str(e))
        current = old.source if old and old.source != "shared-drive" else (
            f"shared-drive:{old.team_drive}:{old.source_name}" if old else "my-drive")
        pick = choose("Which part of Drive?", options, current)
        source, team, team_name = (pick.split(":", 2) + ["", ""])[:3] \
            if pick.startswith("shared-drive") else (pick, "", "")
        docs = choose("Google Docs, Sheets and Slides appear as:",
                      [(k, label) for k, (_o, label) in c.DOCS_FORMATS.items()],
                      old.docs if old else c.DEFAULT_DOCS)
        result = self.b.prepare_drive(name, client_id, secret, token, source, team,
                                      team_name, docs)
        if result.get("signed_in") is False:
            warn("Saved, but Google didn't accept the sign-in. Run "
                 f"'saddle-up-cli edit {name}' and sign in again.")
        else:
            ok(f"'{name}' is ready")

    def setup_remote(self, kind: str, name: str, old: Connection | None,
                     editing: bool) -> None:
        st = c.STORAGE_TYPES[kind]
        saved = self.b.read_user_conf(name) if editing else {}
        if st.note:
            say(st.note)
        values: dict[str, str] = {}
        current = dict(old.details) if old else {}
        for f in st.fields:
            if f.hidden:
                continue
            if f.type == "choice":
                values[f.key] = choose(f.label + ":", list(f.choices),
                                       current.get(f.key) or f.default)
            elif f.secret:
                keep = editing and saved.get(f.key)
                values[f.key] = ask_valid(
                    f.label + (" (Enter keeps the saved one)" if keep else ""),
                    lambda v, f=f, keep=keep: "" if (keep and not v) else f.clean(v),
                    secret=True)
            else:
                explain = f.help
                if f.type == "nfsopts":
                    explain = (f.help.replace("Choose… lists them with checkboxes; anything "
                                              "else can be typed here.",
                                              "Comma-separated, e.g. the default:")
                               + "\n" + c.NFS_DEFAULT_OPTS + "\n\n" + c.nfs_help_text())
                values[f.key] = ask_valid(f.label, f.clean,
                                          current.get(f.key) or f.default, explain=explain)
        token = None
        if st.oauth and (not saved.get("token") or yes_no("Sign in again?")):
            token = self.sign_in(kind, values.get("client_id", ""),
                                 values.get("client_secret", ""))
            if kind == "onedrive":
                values.update(self.b.onedrive_drive(token))
        if kind != "nfs":
            self.ensure_rclone()
        result = self.b.prepare_remote(name, kind, values, token)
        if result.get("nfs_utils") is False:
            warn("This computer has no NFS tools (mount.nfs): install "
                 f"{c.nfs_package()}.")
        if kind == "nfs" and result.get("signed_in") is False:
            warn(f"Saved, but nothing answers on {values.get('host')} port 2049 right now; "
                 "its mounts start once it does.")
        elif result.get("signed_in") is False:
            warn(f"Saved, but {c.KIND_LABELS[kind]} didn't accept it. Check the details "
                 f"with 'saddle-up-cli edit {name}'.")
        else:
            ok(f"'{name}' is ready")

    def ask_clean(self, dirs: list[str], clean: bool, exclude: str | None = None) -> bool:
        """Should the empty folders above these (removed) mount folders go too? Asked when
        there's a terminal and --clean-folders wasn't given; kept folders are explained."""
        removable, kept = self.b.cleanup_plan(dirs, exclude)
        for d, why in kept:
            say(f"  {d} is kept: {why}.")
        if not removable or clean or not sys.stdin.isatty():
            return clean and bool(removable)
        return yes_no("Also delete these empty folders above the mount folders: "
                      + ", ".join(removable) + "?", False)

    def report_left(self, result: dict) -> None:
        for x in result.get("left_dirs") or []:
            warn(f"Couldn't remove {x['dir']} ({x['why']}); delete it later with "
                 f"'sudo rmdir {x['dir']}'.")
        for d in result.get("removed_dirs") or []:
            ok(f"Removed the empty folder {d}")

    def cmd_remove(self, name: str, keep_key: bool = False, clean: bool = False) -> None:
        conn = self.find(name)
        if sys.stdin.isatty() and not yes_no(
                f"Remove '{name}' and unmount its {len(conn.mounts)} mount(s)? Their empty "
                "mount folders are deleted too. Files on the remote aren't touched."):
            return
        clean = self.ask_clean([m.dir for m in conn.mounts], clean, exclude=name)
        publine = self.b.local_pubkey(name)
        if publine and conn.is_ssh and not keep_key:
            try:
                self.b.remove_pubkey(conn, publine)
                ok(f"Removed its key from {conn.user}@{conn.host}")
            except BackendError as e:
                warn(str(e))
                say(f"To remove key 2 by hand, delete this line from {conn.user}@{conn.host}:"
                    f"~/.ssh/authorized_keys:\n\n{publine}\n")
        result = self.b.remove_connection(name, clean=clean)
        self.b.set_connection_base(name, None)
        ok(f"Removed '{name}'")
        self.report_left(result)

    # ---------------------------------------------------------- mounts
    def apply(self, name: str, mounts: list[Mount], doing: str = "Applying",
              secrets: dict | None = None, clean_dirs: list[str] | None = None) -> None:
        old = next((x.mounts for x in self.connections() if x.name == name), [])
        blocked = c.files_in_the_way(old, mounts)
        if blocked:
            raise BackendError(c.files_in_the_way_text(blocked))
        say(f"{doing} (sudo)…")
        result = self.b.apply(name, mounts, secrets, clean_dirs)
        self.report_left(result)
        if result.get("key_ok") is False and result.get("kind") in (None, "sftp"):
            warn(f"The remote doesn't accept the key Saddle Up made for '{name}' (not your "
                 "own SSH key), so the mounts can't connect. Add it with "
                 f"'saddle-up-cli edit {name}'.")
        elif result.get("key_ok") is False:
            warn("The connection's key, password or sign-in isn't accepted, so the mounts "
                 f"can't connect. Check it with 'saddle-up-cli edit {name}'.")
        elif result.get("readable") is False:
            warn("rclone couldn't read the first remote folder. Check that it exists.")
        for d in result.get("busy") or []:
            warn(f"{d} is in use, so it keeps its old settings until it's unmounted.")
        off = sum(not m.active for m in mounts)
        ok(f"{len(mounts) - off} mount(s) set up for '{name}'"
           + (f", {off} disabled" if off else ""))

    def browse(self, conn: Connection, start: str | None = None) -> str | None:
        """Pick a remote folder interactively. None if cancelled."""
        home = self.b.remote_home(conn)
        path = c.validate_remote_path(start or home)
        while True:
            try:
                dirs = self.b.list_dirs(conn, path)
            except BackendError as e:
                say(f"  {e}")
                path = home
                dirs = self.b.list_dirs(conn, path)
            shown = [d for d in dirs if not d.startswith(".")] if conn.is_ssh else dirs
            say(f"\n{conn.name}:{path}")
            for i, d in enumerate(shown, 1):
                say(f"  {i:>3}) {d}/")
            if not shown:
                say("      (no subfolders)")
            say("  Number = open it   Enter = mount this folder   .. = up   "
                "/path = go there   q = cancel")
            reply = ask(">")
            if reply == "":
                return path
            if reply == "q":
                return None
            if reply == "..":
                path = path.rsplit("/", 1)[0] or "/"
            elif reply.startswith("/"):
                try:
                    path = c.validate_remote_path(reply)
                except c.ValidationError as e:
                    say(f"  {e}")
            elif reply.isdigit() and 1 <= int(reply) <= len(shown):
                path = path.rstrip("/") + "/" + shown[int(reply) - 1]
            else:
                say("  Not an option.")

    def ask_crypt(self, conn: Connection, remote: str, mode: str | None,
                  keep: bool) -> tuple[str, tuple[str, str] | None]:
        """(crypt mode, (password, salt) or None to keep the saved ones)."""
        if mode is None:
            if not conn.can_encrypt or not yes_no("Is this folder encrypted (TrueNAS Cloud Sync "
                                         "Remote Encryption / rclone crypt)?", keep):
                return "", None
            mode = choose("What's encrypted?", list(c.CRYPT_MODES.items()), "standard")
        if not mode:
            return "", None
        if not conn.can_encrypt:
            raise c.ValidationError("Encrypted folders work on rclone cloud and network "
                                    "storage connections, not SSH or NFS ones.")
        while True:
            password = ask("Encryption password" + (" (Enter keeps the saved one)"
                                                    if keep else ""), secret=True)
            if not password and keep:
                return mode, None
            if not password:
                say("  The password is needed.")
                continue
            salt = ask("Encryption salt (Enter if there's none)", secret=True)
            try:
                names = self.b.crypt_check(conn, remote, mode, password, salt)
                ok("It decrypts: " + (", ".join(n.rstrip("/") for n in names[:5])
                                      or "(empty folder)"))
                return mode, (password, salt)
            except BackendError as e:
                warn(str(e).split("\n")[0])
                if not yes_no("Try again?", True):
                    raise Quit() from None

    def has_idle(self, conn: Connection) -> bool:
        """Only mounts made on demand by rclone: NFS and always-on ones stay mounted."""
        return self.b.mode() == "automount" and not conn.is_nfs

    def ask_idle(self, default: int) -> int:
        choices = ", ".join(str(i) for i in c.IDLE_CHOICES if i)
        return int(ask_valid(f"Unmount when idle, in minutes ({choices} or never)",
                             lambda v: str(c.validate_idle(v)), str(default or "never"),
                             explain=form_help("mount", "Unmount when idle")))

    def has_startup(self, conn: Connection) -> bool:
        return c.has_startup(self.b.mode(), conn.kind)

    def ask_startup(self, default: bool) -> bool:
        def check(reply: str) -> bool:
            if reply.strip().lower() in ("y", "yes", "n", "no"):
                return reply.strip().lower().startswith("y")
            raise c.ValidationError("Answer y or n.")
        return ask_valid("Mount it at startup, before anything opens it? (y/n)", check,
                         "y" if default else "n",
                         explain=form_help("mount", "Mount at startup"))

    def cmd_add_mount(self, name: str, remote: str | None, local: str | None,
                      read_only: bool | None, refresh: str | None, cache: str | None,
                      encrypted: str | None = None, hide_crypt: bool | None = None,
                      idle: str | None = None, startup: bool | None = None) -> None:
        conn = self.find(name)
        interactive = remote is None
        if interactive:
            remote = self.browse(conn)
            if remote is None:
                return
        remote = c.validate_remote_path(remote)
        home = self.b.remote_home(conn) if conn.is_ssh and interactive else None
        default = c.default_mount_dir(conn.name, remote, home, c.connection_base(conn.name))

        def check_local(value: str) -> str:
            d = c.validate_mount_dir(value)
            why = self.taken(conn, d)
            if why:
                raise c.ValidationError(f"{d} can't be used: {why}.")
            return d

        if local is None and interactive:
            local = ask_valid(f"Local folder to mount {remote} at", check_local, default)
        local = check_local(local or default)
        if encrypted is None and not interactive:
            encrypted = ""                     # a plain command: not encrypted unless asked
        crypt, secret = self.ask_crypt(conn, remote, encrypted, False)
        if read_only is None:
            read_only = yes_no("Read-only? (recommended for folders TrueNAS syncs to)",
                               bool(crypt)) if interactive else bool(crypt)
        if refresh is None:
            refresh = (ask_valid("How soon new remote files show up", c.validate_refresh,
                                 c.DEFAULT_REFRESH, explain=form_help(
                                     "mount", "New remote files show up within"))
                       if interactive and not conn.is_nfs
                       else c.DEFAULT_REFRESH)
        if cache is None:
            cache = (ask_valid("Most disk space its local cache may use", c.validate_cache,
                               c.CACHE_MAX, explain=form_help("mount", "Cache on this computer"))
                     if interactive and not conn.is_nfs
                     else c.CACHE_MAX)
        if idle is None:
            idle = (self.ask_idle(c.IDLE_NEW) if interactive and self.has_idle(conn)
                    else c.IDLE_NEW)
        idle = c.validate_idle(idle)
        if startup is None:
            startup = (self.ask_startup(c.startup_default(idle))
                       if interactive and self.has_startup(conn) else c.startup_default(idle))
        if hide_crypt is None:
            hide_crypt = (not crypt and any(x.crypt for x in conn.mounts) and yes_no(
                "Hide folders in it that have their own encrypted mount?")) \
                if interactive else False
        new = Mount(local, remote, read_only, c.validate_refresh(refresh),
                    c.validate_cache(cache), crypt, bool(hide_crypt and not crypt),
                    idle, startup=startup)
        replaced = any(m.dir == local for m in conn.mounts)
        if replaced and interactive and not yes_no(f"{local} already has a mount. Replace it?"):
            return
        c.join_connection(new, conn.mounts)
        mounts = [m for m in conn.mounts if m.dir != local] + [new]
        self.apply(conn.name, mounts, secrets={local: secret} if secret else None)

    def cmd_clone_mount(self, local: str, remote: str | None = None,
                        new_local: str | None = None) -> None:
        """A new mount with the same settings as an existing one, for another folder.
        An encrypted one keeps the same password and salt."""
        conn, m = self.find_mount(local)
        interactive = remote is None
        if interactive:
            parent = m.remote.rstrip("/").rsplit("/", 1)[0] or "/"
            say(f"Cloning {m.dir} ← {conn.name}:{m.remote}. Pick the folder for the copy:")
            remote = self.browse(conn, start=parent)
            if remote is None:
                return
        remote = c.validate_remote_path(remote)
        default = c.default_mount_dir(conn.name, remote, None, c.connection_base(conn.name))

        def check_local(value: str) -> str:
            d = c.validate_mount_dir(value)
            why = self.taken(conn, d)
            if why:
                raise c.ValidationError(f"{d} can't be used: {why}.")
            if any(x.dir == d for x in conn.mounts):
                raise c.ValidationError(f"{d} already has a mount.")
            return d

        if new_local is None and interactive:
            new_local = ask_valid(f"Local folder to mount {remote} at", check_local, default)
        new_local = check_local(new_local or default)
        new = Mount(new_local, remote, m.read_only, m.refresh, m.cache, m.crypt, m.hide_crypt,
                    m.idle, startup=m.startup)
        c.join_connection(new, conn.mounts)
        secrets = {new_local: ("", "", m.dir)} if m.crypt else None
        self.b.copy_search(m.dir, new_local)
        self.apply(conn.name, conn.mounts + [new], secrets=secrets)

    def cmd_edit_mount(self, local: str, remote: str | None, read_only: bool | None,
                       refresh: str | None, cache: str | None,
                       encrypted: str | None = None, hide_crypt: bool | None = None,
                       idle: str | None = None, startup: bool | None = None) -> None:
        conn, m = self.find_mount(local)
        interactive = all(v is None for v in (remote, read_only, refresh, cache, encrypted,
                                              hide_crypt, idle, startup))
        crypt, secret = m.crypt, None
        if interactive and conn.can_encrypt:
            crypt, secret = self.ask_crypt(conn, remote or m.remote, None, bool(m.crypt))
        elif encrypted is not None:
            crypt, secret = self.ask_crypt(conn, remote or m.remote, encrypted,
                                           bool(m.crypt) and encrypted == m.crypt)
        if interactive:
            if yes_no(f"Change the remote folder ({m.remote})?"):
                remote = self.browse(conn, m.remote) or m.remote
            read_only = yes_no("Read-only?", m.read_only)
            refresh = ask_valid("How soon new remote files show up", c.validate_refresh,
                                m.refresh)
            cache = ask_valid("Most disk space its local cache may use", c.validate_cache,
                              m.cache)
            if self.has_idle(conn):
                idle = self.ask_idle(m.idle)
            if self.has_startup(conn):
                startup = self.ask_startup(m.startup)
        new = Mount(m.dir, c.validate_remote_path(remote or m.remote),
                    m.read_only if read_only is None else read_only,
                    c.validate_refresh(refresh or m.refresh),
                    c.validate_cache(cache or m.cache), crypt,
                    idle=m.idle if idle is None else c.validate_idle(idle),
                    disabled=m.disabled, server_disabled=m.server_disabled,
                    startup=m.startup if startup is None else startup)
        if hide_crypt is None and interactive and not crypt and conn.can_encrypt:
            hide_crypt = yes_no("Hide folders in it that have their own encrypted mount?",
                                m.hide_crypt)
        new.hide_crypt = bool((m.hide_crypt if hide_crypt is None else hide_crypt)
                              and not crypt)
        self.apply(conn.name, [new if x.dir == m.dir else x for x in conn.mounts],
                   secrets={m.dir: secret} if secret else None)

    def cmd_remove_mount(self, local: str, clean: bool = False) -> None:
        conn, m = self.find_mount(local)
        clean = self.ask_clean([m.dir], clean)
        self.apply(conn.name, [x for x in conn.mounts if x.dir != m.dir],
                   f"Removing {m.dir}", clean_dirs=[m.dir] if clean else None)

    def cmd_toggle(self, local: str, on: bool) -> None:
        conn, m = self.find_mount(local)
        if not m.active:
            target = conn.name if m.server_disabled else m.dir
            raise BackendError(f"{m.dir} is disabled. 'saddle-up-cli enable {target}' "
                               "turns it back on.")
        (self.b.start if on else self.b.stop)(m)
        ok(f"{m.dir}: {self.b.status(m).text}")

    def cmd_disable(self, target: str, off: bool) -> None:
        """Switch a mount (its folder) or a whole connection (its name) off or on again,
        keeping all its settings."""
        if target.startswith("/"):
            conn, m = self.find_mount(target)
            if m.server_disabled and not off:
                raise BackendError(f"The whole connection is disabled: 'saddle-up-cli enable "
                                   f"{conn.name}' turns it back on.")
            what, already, only = m.dir, m.disabled == off, m.dir
        else:
            conn = self.find(target)
            if not conn.mounts:
                raise BackendError(f"'{conn.name}' has no mounts, so there's nothing to "
                                   + ("disable." if off else "enable."))
            what, only = f"'{conn.name}'", None
            already = c.connection_disabled(conn.mounts) == off
        if already:
            say(f"{what} is already {'disabled' if off else 'enabled'}.")
            return
        self.apply(conn.name, c.set_disabled(conn.mounts, off, only),
                   f"{'Disabling' if off else 'Enabling'} {what}")

    def cmd_startup(self, name: str, on: bool) -> None:
        """Mount at startup on or off for every mount of a connection."""
        conn = self.find(name)
        if not self.has_startup(conn):
            raise BackendError(f"'{conn.name}' mounts are always on here, so they're "
                               "mounted at startup anyway.")
        if not conn.mounts:
            raise BackendError(f"'{conn.name}' has no mounts.")
        if all(m.startup == on for m in conn.mounts):
            say(f"Every mount of '{conn.name}' is already "
                + ("mounted at startup." if on else "left until opened."))
            return
        self.apply(conn.name, c.set_startup(conn.mounts, on),
                   f"Setting Mount at startup {'on' if on else 'off'} for '{conn.name}'")

    def cmd_file_search(self, target: str, on: bool) -> None:
        """KDE's file search on or off for a mount (its folder), a connection (its name)
        or 'all' connections. The user's own setting: no sudo, and nothing remounts."""
        if not self.b.search_available():
            raise BackendError("KDE's file search (Baloo) isn't installed on this computer.")
        if target.startswith("/"):
            conn, m = self.find_mount(target)
            picks = [(conn, m.dir, m.dir)]
        elif target == "all" and "all" not in {x.name for x in self.connections()}:
            picks = [(x, None, f"'{x.name}'") for x in self.connections()]
        else:
            conn = self.find(target)
            picks = [(conn, None, f"'{conn.name}'")]
        for conn, only, what in picks:
            note = self.b.set_search_out(conn, only, not on)
            ok(f"{what}: " + ("KDE's file search may look there again" if on
                              else "kept out of KDE's file search"))
            if note:
                say(f"  {note}")

    def cmd_logs(self, local: str) -> None:
        conn, m = self.find_mount(local)
        say(self.b.logs(conn, m))

    def cmd_browse(self, name: str, path: str | None) -> None:
        conn = self.find(name)
        path = c.validate_remote_path(path or self.b.remote_home(conn))
        for d in self.b.list_dirs(conn, path):
            say(f"{path.rstrip('/')}/{d}/")

    def cmd_test(self, name: str) -> int:
        conn = self.find(name)
        say(f"Testing '{name}' with the mounts' own credentials (sudo)…")
        result = self.b.test(name)
        if result.get("works"):
            ok(f"'{name}' connects ({conn.describe()})")
        else:
            warn(f"'{name}' can't connect" + (f": {result['error']}" if result.get("error")
                                              else ""))
        bad = 0
        for f in result.get("folders", []):
            if f["ok"]:
                ok(f"{f['dir']} ← {f['remote']}")
            elif f["ok"] is None:
                say(f"- {f['dir']} ← {f['remote']} (not checked)")
            else:
                bad += 1
                warn(f"{f['dir']} ← {f['remote']}: {f.get('error') or 'can’t be read'}")
        about = self.b.about(conn)
        if about and about.get("free") is not None:
            say(f"Storage: {_size(about.get('used'))} used, {_size(about.get('free'))} free")
        return 0 if result.get("works") and not bad else 1

    # ---------------------------------------------------------- export / import
    def cmd_export(self, path: str) -> None:
        conns = self.connections()
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.b.export_data(conns), f, indent=2)
            f.write("\n")
        ok(f"Saved {len(conns)} connection(s) to {path} (no keys, passwords or sign-ins)")

    def cmd_import(self, path: str) -> None:
        with open(path, encoding="utf-8") as f:
            conns = self.b.import_data(json.load(f))
        here = {x.name for x in self.connections()}
        for conn in conns:
            say(f"\n{conn.name}  ({conn.describe()}, {len(conn.mounts)} mount(s))")
            if conn.name in here:
                say("  Already here: skipped.")
                continue
            if not yes_no("Set it up here?", True):
                continue
            self.setup(conn.kind, conn.name, None, prefill=conn)
            if conn.name not in {x.name for x in self.connections()}:
                continue
            target = self.find(conn.name)
            mounts = [m for m in conn.mounts if not self.taken(target, m.dir)]
            for m in conn.mounts:
                if m not in mounts:
                    warn(f"Skipped {m.dir}: {self.taken(target, m.dir)}")
            if mounts and yes_no(f"Set up its {len(mounts)} mount(s) now?", True):
                self.apply(conn.name, mounts)

    # ---------------------------------------------------------- Flatpak, NAS, unlock
    def cmd_flatpak(self, action: str) -> None:
        if not self.b.flatpak_installed():
            raise BackendError("Flatpak isn't installed on this computer.")
        dirs = self.b.flatpak_dirs(self.connections())
        granted = set(self.b.flatpak_granted())
        if action == "on":
            self.b.flatpak_grant([d for d in dirs if d not in granted])
            ok("Flatpak apps can use: " + ", ".join(dirs) + " (restart open ones)")
        elif action == "off":
            self.b.flatpak_revoke(dirs)
            ok("Flatpak apps can no longer use the mounts")
        else:
            for d in dirs:
                say(f"{'✓' if d in granted else '✗'} {d}")
            if not granted.issuperset(dirs):
                say("Allow them with 'saddle-up-cli flatpak on'.")

    # ---------------------------------------------------------- backups
    def cmd_backup_show(self) -> None:
        settings = self.b.backup_settings()
        if not settings:
            say("Backups aren't set up. Set them up with 'saddle-up-cli backup set --dir FOLDER'.")
            return
        say(f"Folder:   {settings['dir']}")
        say(f"Schedule: {bk.EVERY[settings['every']][0] if settings['enabled'] else 'off'}"
            + ("" if self.b.backup_scheduled() or not settings["enabled"]
               else "  (not scheduled: save the settings again)"))
        say(f"Keep:     the newest {settings['keep']}")
        v = settings.get("vault") or {}
        say("Secrets:  " + ("included (keys, passwords, sign-ins), locked with your passcode"
                            + (f" set on {v['made']}" if v.get("made") else "")
                            if settings["secrets"] and v else
                            "included, but no passcode is set: run 'saddle-up-cli backup "
                            "passcode'" if settings["secrets"] else "not included"))
        state = self.b.backup_state()
        if state.get("ok"):
            say(f"Last:     {state.get('time', '')}  {state.get('file', '')}")
        elif state:
            warn(f"Last backup failed at {state.get('time', '')}: {state.get('error', '')}")

    def ask_new_passcode(self, changing: bool) -> str:
        say(f"The secrets in each backup are locked with a passcode, and a restore asks for "
            f"it. Nobody can get it back if it's forgotten: keep it somewhere safe. At least "
            f"{vault.MIN_PASSCODE} characters; a few unrelated words make a good one."
            + (" Backups made until now keep their old passcode." if changing else ""))
        if not sys.stdin.isatty():
            raise c.ValidationError("Setting a passcode needs someone at the terminal.")
        while True:
            first = ask_valid("New passcode", vault.validate_passcode, secret=True)
            if ask("Again", secret=True) == first:
                return first
            warn("The two didn't match. Once more.")

    def cmd_backup_passcode(self) -> None:
        old = self.b.backup_settings()
        if not old:
            raise c.ValidationError("Backups aren't set up yet: 'saddle-up-cli backup set'.")
        if not vault.available():
            raise c.ValidationError(vault.NO_GPG)
        passcode = self.ask_new_passcode(bool(old.get("vault")))
        say("Making the key (a few seconds; sudo)…")
        settings = {k: old[k] for k in ("dir", "every", "keep", "secrets", "enabled")}
        self.b.save_backup_settings(settings, False, passcode)
        ok("Passcode set" + ("" if settings["secrets"] else
                             ". Secrets aren't included yet: 'saddle-up-cli backup set "
                             "--secrets'."))

    def cmd_backup_set(self, folder: str | None, every: str | None, keep: int | None,
                       secrets: bool | None, enabled: bool | None, now: bool = False) -> None:
        old = self.b.backup_settings() or {}
        settings = {"dir": os.path.abspath(os.path.expanduser(folder)) if folder
                    else old.get("dir"),
                    "every": every or old.get("every", bk.DEFAULT_EVERY),
                    "keep": keep if keep is not None else old.get("keep", bk.DEFAULT_KEEP),
                    "secrets": old.get("secrets", False) if secrets is None else secrets,
                    "enabled": old.get("enabled", True) if enabled is None else enabled}
        if not settings["dir"]:
            settings["dir"] = os.path.abspath(os.path.expanduser(
                ask("Save backups in", os.path.expanduser("~/Backups/saddle-up"))))
        settings = bk.validate_settings(settings)
        if settings["secrets"] and not old.get("secrets"):
            warn(bk.SECRETS_WARNING)
            if not yes_no("Include secrets in the backups?", False):
                settings["secrets"] = False
        passcode = None
        if settings["secrets"] and not old.get("vault"):
            if not vault.available():
                raise c.ValidationError(vault.NO_GPG)
            passcode = self.ask_new_passcode(False)
            say("Making the key (a few seconds)…")
        result = self.b.save_backup_settings(settings, now, passcode)
        ok(f"Backups: {settings['dir']}, "
           + (bk.EVERY[settings['every']][0].lower() if settings["enabled"] else "not scheduled")
           + f", keeping {settings['keep']}"
           + (", with secrets" if settings["secrets"] else ", no secrets"))
        if result.get("backup"):
            ok(f"Saved {result['backup'].get('file', '')}")

    def cmd_backup_now(self) -> None:
        result = self.b.backup_now()
        b = result.get("backup", {})
        ok(f"Saved {b.get('file', '')}"
           + (f" (deleted {b['pruned']} older)" if b.get("pruned") else ""))

    def cmd_restore(self, path: str) -> None:
        data = bk.read_file(path)
        if not bk.has_secrets(data):
            say("This backup has no keys, passwords or sign-ins: each connection is set "
                "up again like an import.")
            self.cmd_import(path)
            return
        conns = self.b.import_data(data)
        if bk.locked(data):
            say("This backup's keys, passwords and sign-ins are locked with a passcode. "
                "Leave it empty to set the connections up again like an import instead.")
            while True:
                passcode = ask("Passcode", secret=True)
                if not passcode:
                    self.cmd_import(path)
                    return
                try:
                    data = self.b.unlock_backup(data, passcode)
                    break
                except vault.WrongPasscode as e:
                    warn(str(e))
        here = {x.name for x in self.connections()}
        say(f"Backup of {data.get('from', '?')} from {data.get('created', '?')}, with secrets.")
        names = []
        for conn in conns:
            say(f"\n{conn.name}  ({conn.describe()}, {len(conn.mounts)} mount(s))")
            if conn.name in here:
                say("  Already here: skipped.")
            elif yes_no("Restore it?", True):
                names.append(conn.name)
        if not names:
            return
        result = self.b.restore(data, names)
        if result.get("restored"):
            ok("Restored: " + ", ".join(result["restored"]))
        for name, why in (result.get("skipped") or {}).items():
            warn(f"Skipped {name}: {why}")
        for name, why in (result.get("mount_problems") or {}).items():
            warn(f"{name}: {why}")

    def outside_nfs(self) -> dict:
        owned = {m.dir for x in self.connections() for m in x.mounts}
        out = {}
        for host, group in c.legacy_nfs(self.b.paths).items():
            mounts = [m for m in group["mounts"] if m.dir not in owned]
            if mounts:
                out[host] = {**group, "mounts": mounts}
        return out

    def cmd_adopt(self, nfs_name: str | None = None) -> None:
        legacy = c.legacy_remotes(self.b.paths)
        nfs = self.outside_nfs()
        if not legacy and not nfs:
            say("There are no outside mounts to move in.")
            return
        taken = {x.name for x in self.connections()}
        for host, group in nfs.items():
            say(f"NFS shares from {host} (options {group['options']}):")
            for m in group["mounts"]:
                say(f"    {m.dir:<28} ← {m.remote}" + ("  (read-only)" if m.read_only else ""))
            default = nfs_name or next(n for n in ["nfs"] + [f"nfs{i}" for i in range(2, 100)]
                                       if n not in taken)

            def check(value: str) -> str:
                value = c.validate_name(value)
                if value in taken:
                    raise c.ValidationError("There's already a connection with that name.")
                return value

            if sys.stdin.isatty():
                if not yes_no("Move them into Saddle Up as one NFS connection?", True):
                    continue
                name = ask_valid("Connection name", check, default)
            else:
                name = check(default)
            say("Moving them in (sudo)…")
            result = self.b.adopt_nfs(host, name)
            taken.add(name)
            ok(f"Moved in: {result['mounts']} NFS shares as '{name}'")
            for d in result.get("busy") or []:
                warn(f"{d} is in use and keeps its old settings until it's unmounted.")
            if result.get("key_ok") is False:
                warn(f"{host} doesn't answer right now; the shares mount once it does.")
        if not legacy:
            return
        for name, mounts in legacy.items():
            say(f"{name}: {len(mounts)} mounts")
        if sys.stdin.isatty() and not yes_no(
                "Move them into Saddle Up (same SSH key; the mounts restart once)?", True):
            return
        result = self.b.adopt_legacy()
        ok(f"Moved in: {', '.join(result['adopted'])} ({result['mounts']} mounts)")
        for d in result.get("busy") or []:
            warn(f"{d} is in use and keeps its old settings until it's unmounted.")

    def cmd_unlock(self) -> None:
        self.b.fix_permissions()
        ok("The settings in /etc/rclone are readable again")

    # ---------------------------------------------------------- menus
    def menu(self) -> None:
        say("Saddle Up! — network drive mount manager (terminal). Ctrl+C or q quits.")
        while True:
            say()
            self.cmd_list()
            conns = self.connections()
            say("\n  a) add a connection     e) edit a connection     x) remove a connection\n"
                "  m) add a mount          c) change a mount        r) remove a mount\n"
                "  p) clone a mount (same settings, another folder)\n"
                "  u) mount now            d) unmount               t) test a connection\n"
                "  s) disable or enable a mount or a whole connection (keeps the settings)\n"
                "  l) show a mount's log   o) more (import, export, backups)   q) quit")
            choice = ask(">").lower()
            try:
                if choice == "q":
                    return
                elif choice == "a":
                    self.cmd_add()
                elif choice in ("e", "x", "m", "t") and conns:
                    name = choose("Which connection?",
                                  [(x.name, f"{x.name} ({x.describe()})") for x in conns])
                    {"e": self.cmd_edit, "x": self.cmd_remove,
                     "t": self.cmd_test}.get(choice, lambda n: self.cmd_add_mount(
                         n, None, None, None, None, None))(name)
                elif choice in ("c", "r", "u", "d", "l", "p"):
                    all_mounts = [(m.dir, f"{m.dir} ← {x.name}:{m.remote}")
                                  for x in conns for m in x.mounts]
                    if not all_mounts:
                        say("There are no mounts yet.")
                        continue
                    local = choose("Which mount?", all_mounts)
                    if choice == "c":
                        self.cmd_edit_mount(local, None, None, None, None)
                    elif choice == "p":
                        self.cmd_clone_mount(local)
                    elif choice == "r":
                        self.cmd_remove_mount(local)
                    elif choice == "l":
                        self.cmd_logs(local)
                    else:
                        self.cmd_toggle(local, choice == "u")
                elif choice == "s" and conns:
                    self.menu_disable(conns)
                elif choice == "o":
                    self.more_menu()
                elif choice in ("e", "x", "m", "t", "s"):
                    say("There are no connections yet.")
                else:
                    say("Not an option.")
            except Quit:
                say("Cancelled.")
            except (BackendError, c.ValidationError, OSError) as e:
                warn(str(e))

    def menu_disable(self, conns: list[Connection]) -> None:
        state = {}
        options = []
        for x in conns:
            if not x.mounts:
                continue
            state[x.name] = off = c.connection_disabled(x.mounts)
            options.append((x.name, f"{'Enable' if off else 'Disable'} {x.name}, all its mounts"))
            for m in x.mounts:
                if not off:             # else only the connection as a whole
                    state[m.dir] = m.disabled
                    options.append((m.dir, f"    {'Enable' if m.disabled else 'Disable'} {m.dir}"))
        if not options:
            say("There are no mounts yet.")
            return
        target = choose("Which one?", options)
        self.cmd_disable(target, not state[target])

    def more_menu(self) -> None:
        flatpak = [("flatpak", "Let Flatpak apps use the mounts"),
                   ("noflatpak", "Stop Flatpak apps using the mounts")]
        if not self.b.flatpak_installed():
            flatpak = []
        what = choose("More:", [("import", "Import connections from a file"),
                                ("export", "Export connections to a file"),
                                ("backup", "Backups: show, change or back up now"),
                                ("restore", "Restore from a backup"),
                                *flatpak,
                                ("adopt", "Move outside mounts in (NAS installer, NFS script)"),
                                ("back", "Back")], "back")
        if what == "import":
            self.cmd_import(os.path.expanduser(ask("File to import")))
        elif what == "export":
            self.cmd_export(os.path.expanduser(ask(
                "Save to", os.path.expanduser("~/saddle-up-connections.json"))))
        elif what == "backup":
            self.cmd_backup_show()
            todo = choose("Backups:", [("now", "Back up now"), ("set", "Change the settings"),
                                       ("passcode", "Set or change the secrets' passcode"),
                                       ("back", "Back")], "back")
            if todo == "now":
                self.cmd_backup_now()
            elif todo == "passcode":
                self.cmd_backup_passcode()
            elif todo == "set":
                old = self.b.backup_settings() or {}
                folder = ask("Save backups in", old.get("dir")
                             or os.path.expanduser("~/Backups/saddle-up"))
                every = choose("How often?", [(k, v[0]) for k, v in bk.EVERY.items()],
                               old.get("every", bk.DEFAULT_EVERY))
                keep = int(ask("Keep the newest", str(old.get("keep", bk.DEFAULT_KEEP))))
                secrets = yes_no("Include secrets (SSH keys, passwords and sign-ins)?",
                                 bool(old.get("secrets")))
                self.cmd_backup_set(folder, every, keep, secrets, True)
        elif what == "restore":
            self.cmd_restore(os.path.expanduser(ask("Backup file to restore")))
        elif what in ("flatpak", "noflatpak"):
            self.cmd_flatpak("on" if what == "flatpak" else "off")
        elif what == "adopt":
            self.cmd_adopt()


def _size(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} PB"


# ---------------------------------------------------------------- arguments

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="saddle-up-cli",
        description="Saddle Up in a terminal. With no command it shows menus.",
        epilog="Root steps run through sudo. Types: " + ", ".join(TYPE_NAMES) + ".")
    p.add_argument("--version", action="version", version=f"saddle-up-cli {c.app_version()}")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    sub.add_parser("list", help="connections, mounts and their status")
    a = sub.add_parser("add", help="add a connection (asks for the details)")
    a.add_argument("type", nargs="?", choices=list(TYPE_NAMES))
    sub.add_parser("edit", help="change a connection's details (and name)").add_argument("name")
    rn = sub.add_parser("rename", help="rename a connection (its mounts stay where they are)")
    rn.add_argument("name")
    rn.add_argument("new_name")
    r = sub.add_parser("remove", help="remove a connection and its mounts")
    r.add_argument("name")
    r.add_argument("--keep-key", action="store_true",
                   help="leave its key in the remote's authorized_keys")
    r.add_argument("--clean-folders", action="store_true",
                   help="also delete the empty folders above its mount folders")

    def mount_opts(sp, ro_flags=True):
        if ro_flags:
            g = sp.add_mutually_exclusive_group()
            g.add_argument("--read-only", dest="read_only", action="store_true", default=None)
            g.add_argument("--read-write", dest="read_only", action="store_false")
        sp.add_argument("--refresh", help="how soon new remote files show up (e.g. 30s, 5m)")
        sp.add_argument("--cache", help="most local cache space (e.g. 500M, 2G)")
        sp.add_argument("--idle", metavar="MINUTES",
                        help="unmount after this long without use: "
                             + ", ".join(str(i) for i in c.IDLE_CHOICES if i) + " or never "
                             "(new mounts: never; no effect on NFS or always-on mounts)")
        st = sp.add_mutually_exclusive_group()
        st.add_argument("--startup", dest="startup", action="store_true", default=None,
                        help="mount it at startup and after a reconnect, not only when "
                             "opened (new mounts: on with --idle never, else off; no effect "
                             "on NFS or always-on mounts)")
        st.add_argument("--no-startup", dest="startup", action="store_false",
                        help="mount it only when something opens it")
        sp.add_argument("--encrypted", choices=["standard", "off", ""], default=None,
                        help="the folder is rclone crypt / TrueNAS encrypted: 'standard' "
                             "(names encrypted too) or 'off' (contents only); '' turns it "
                             "off. Asks for the password and salt")
        h = sp.add_mutually_exclusive_group()
        h.add_argument("--hide-encrypted", dest="hide_crypt", action="store_true", default=None,
                       help="hide folders in it that have their own encrypted mount")
        h.add_argument("--show-encrypted", dest="hide_crypt", action="store_false")

    m = sub.add_parser("add-mount", help="mount a remote folder (browses if REMOTE is left out)")
    m.add_argument("name")
    m.add_argument("remote", nargs="?")
    m.add_argument("local", nargs="?")
    mount_opts(m)
    e = sub.add_parser("edit-mount", help="change a mount (asks if no options are given)")
    e.add_argument("local")
    e.add_argument("--remote")
    mount_opts(e)
    cl = sub.add_parser("clone-mount", help="a new mount with the same settings as LOCAL, "
                        "for another remote folder (browses if REMOTE is left out)")
    cl.add_argument("local")
    cl.add_argument("remote", nargs="?")
    cl.add_argument("new_local", nargs="?")
    rm = sub.add_parser("remove-mount", help="remove a mount")
    rm.add_argument("local")
    rm.add_argument("--clean-folders", action="store_true",
                    help="also delete the empty folders above its mount folder")
    sub.add_parser("mount", help="mount now").add_argument("local")
    sub.add_parser("unmount", help="unmount now").add_argument("local")
    for verb, text in (("disable", "keep a mount or a whole connection, but don't mount it "
                        "until it's enabled again"),
                       ("enable", "turn a disabled mount or connection back on")):
        sub.add_parser(verb, help=text).add_argument(
            "target", help="a mount's local folder, or a connection's name")
    st = sub.add_parser("startup", help="Mount at startup on or off for every mount of a "
                        "connection")
    st.add_argument("name")
    st.add_argument("state", choices=["on", "off"])
    fs = sub.add_parser("file-search", help="let KDE's file search look in a mount or a "
                        "whole connection (on), or keep it out (off)")
    fs.add_argument("target", help="a mount's local folder, a connection's name, or 'all'")
    fs.add_argument("state", choices=["on", "off"])
    sub.add_parser("logs", help="a mount's log").add_argument("local")
    b = sub.add_parser("browse", help="list a remote folder's subfolders")
    b.add_argument("name")
    b.add_argument("path", nargs="?")
    sub.add_parser("test", help="check a connection and its mounts' folders").add_argument("name")
    sub.add_parser("export", help="save connections to a file (no secrets)").add_argument("file")
    sub.add_parser("import", help="set up connections from an export file").add_argument("file")
    bp = sub.add_parser("backup", help="scheduled configuration backups")
    bsub = bp.add_subparsers(dest="backup_cmd")
    bsub.add_parser("show", help="the settings and the last backup")
    bs = bsub.add_parser("set", help="change where, how often and what to back up")
    bs.add_argument("--dir", help="folder to save backups in")
    bs.add_argument("--every", choices=list(bk.EVERY), help="how often (default 1d)")
    bs.add_argument("--keep", type=int, help="how many of this computer's backups to keep")
    sec = bs.add_mutually_exclusive_group()
    sec.add_argument("--secrets", dest="secrets", action="store_true", default=None,
                     help="include SSH keys, passwords and sign-ins, locked with a passcode "
                          "(asked for the first time)")
    sec.add_argument("--no-secrets", dest="secrets", action="store_false")
    sch = bs.add_mutually_exclusive_group()
    sch.add_argument("--on", dest="enabled", action="store_true", default=None,
                     help="back up on the schedule (default)")
    sch.add_argument("--off", dest="enabled", action="store_false",
                     help="keep the settings but stop scheduled backups")
    bs.add_argument("--now", action="store_true", help="also make a backup right away")
    bsub.add_parser("now", help="make a backup now")
    bsub.add_parser("passcode", help="set or change the passcode that locks the secrets")
    sub.add_parser("restore", help="restore connections from a backup").add_argument("file")
    f = sub.add_parser("flatpak", help="let Flatpak apps use the mounts")
    f.add_argument("action", nargs="?", choices=["on", "off", "status"], default="status")
    sp = sub.add_parser("adopt", help="move outside mounts into Saddle Up: the NAS "
                        "installer's rclone mounts and NFS units from other scripts")
    sp.add_argument("--nfs-name", help="name for the NFS connection (default: nfs)")
    sub.add_parser("unlock", help="make /etc/rclone readable again after the terminal script")
    return p


def main(argv: list[str] | None = None, backend: Backend | None = None) -> int:
    args = parser().parse_args(argv)
    cli = CLI(backend)
    try:
        if not args.cmd:
            cli.menu()
            return 0
        cmd = args.cmd
        if cmd == "list":
            cli.cmd_list()
        elif cmd == "add":
            cli.cmd_add(TYPE_NAMES[args.type] if args.type else None)
        elif cmd == "edit":
            cli.cmd_edit(args.name)
        elif cmd == "rename":
            cli.cmd_rename(args.name, args.new_name)
        elif cmd == "remove":
            cli.cmd_remove(args.name, args.keep_key, args.clean_folders)
        elif cmd == "add-mount":
            cli.cmd_add_mount(args.name, args.remote, args.local, args.read_only,
                              args.refresh, args.cache, args.encrypted, args.hide_crypt,
                              args.idle, args.startup)
        elif cmd == "edit-mount":
            cli.cmd_edit_mount(args.local, args.remote, args.read_only, args.refresh,
                               args.cache, args.encrypted, args.hide_crypt, args.idle,
                               args.startup)
        elif cmd == "clone-mount":
            cli.cmd_clone_mount(args.local, args.remote, args.new_local)
        elif cmd == "remove-mount":
            cli.cmd_remove_mount(args.local, args.clean_folders)
        elif cmd in ("mount", "unmount"):
            cli.cmd_toggle(args.local, cmd == "mount")
        elif cmd == "startup":
            cli.cmd_startup(args.name, args.state == "on")
        elif cmd == "file-search":
            cli.cmd_file_search(args.target, args.state == "on")
        elif cmd in ("disable", "enable"):
            cli.cmd_disable(args.target, cmd == "disable")
        elif cmd == "logs":
            cli.cmd_logs(args.local)
        elif cmd == "browse":
            cli.cmd_browse(args.name, args.path)
        elif cmd == "test":
            return cli.cmd_test(args.name)
        elif cmd == "export":
            cli.cmd_export(args.file)
        elif cmd == "import":
            cli.cmd_import(args.file)
        elif cmd == "backup":
            if args.backup_cmd == "set":
                cli.cmd_backup_set(args.dir, args.every, args.keep, args.secrets,
                                   args.enabled, args.now)
            elif args.backup_cmd == "now":
                cli.cmd_backup_now()
            elif args.backup_cmd == "passcode":
                cli.cmd_backup_passcode()
            else:
                cli.cmd_backup_show()
        elif cmd == "restore":
            cli.cmd_restore(args.file)
        elif cmd == "flatpak":
            cli.cmd_flatpak(args.action)
        elif cmd == "adopt":
            cli.cmd_adopt(args.nfs_name)
        elif cmd == "unlock":
            cli.cmd_unlock()
    except Quit:
        say("Stopped.")
        return 130
    except Cancelled as e:
        warn(str(e))
        return 1
    except (BackendError, c.ValidationError, OSError, json.JSONDecodeError) as e:
        warn(str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
