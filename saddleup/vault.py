"""The passcode-locked vault that holds a backup's secrets. Standard library only: the
root helper uses it.

It's GnuPG with a key pair made for backups. The public half locks: it's kept in
/etc/rclone, so the scheduled backup (root, nobody at the keyboard) can lock each new
backup's secrets without the passcode. The secret half unlocks, and is itself encrypted
with the passcode the user picked; every backup carries a copy of it, so one backup file
and the passcode are all a restore needs, on any computer.

The keys are RSA, and the secret half is an ordinary passcode-encrypted message. Until
2026-12-24 (still read here) it was a curve key with GnuPG's own passphrase on it. GnuPG
2.4.8 can't always use such a key after importing it: it refused the right passphrase for a
few keys in a thousand, and on one Ubuntu VM for every one.

Every GnuPG call gets its own throwaway home folder, so nothing touches the user's or
root's own keyrings. Without Saddle Up, a vault opens with plain gpg: decrypt the "key"
block with the passcode, import what comes out, then decrypt the "data" block.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import time

from .common import ValidationError

KIND = "gnupg"
USER_ID = "Saddle Up backups"
MIN_PASSCODE = 8
KEY_TRIES = 5
MAX_KEY = 64 * 1024                 # an armored key block is about 1 KB
PUBLIC_BEGIN = "-----BEGIN PGP PUBLIC KEY BLOCK-----"
SECRET_BEGIN = "-----BEGIN PGP PRIVATE KEY BLOCK-----"
MESSAGE_BEGIN = "-----BEGIN PGP MESSAGE-----"

NO_GPG = ("GnuPG (gpg) isn't installed, and it locks the secrets in backups. Install it "
          "(Fedora: sudo dnf install gnupg2; Debian and Ubuntu: sudo apt install "
          "gnupg; FreeBSD: pkg install gnupg).")


class WrongPasscode(ValidationError):
    pass


def gpg_bin() -> str | None:
    return shutil.which("gpg") or shutil.which("gpg2")


def available() -> bool:
    return gpg_bin() is not None


def validate_passcode(passcode) -> str:
    if not isinstance(passcode, str) or len(passcode) < MIN_PASSCODE:
        raise ValidationError(f"The passcode needs at least {MIN_PASSCODE} characters.")
    if any(ch in passcode for ch in "\n\r\0"):
        raise ValidationError("The passcode can't contain line breaks.")
    return passcode


@contextlib.contextmanager
def _home():
    """A throwaway GnuPG home folder (short path: GnuPG puts its sockets in it). In
    memory where the login session has a folder for that: a bare key passes through it."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    try:
        own = os.path.isabs(runtime) and os.stat(runtime).st_uid == os.geteuid() \
            and os.access(runtime, os.W_OK)
    except OSError:
        own = False
    home = tempfile.mkdtemp(prefix="saddle-up-gpg-", dir=runtime if own else
                            "/tmp" if os.path.isdir("/tmp") else None)
    try:
        os.chmod(home, 0o700)
        yield home
    finally:
        gpgconf = shutil.which("gpgconf")
        if gpgconf:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run([gpgconf, "--homedir", home, "--kill", "all"],
                               capture_output=True, timeout=30)
        shutil.rmtree(home, ignore_errors=True)


def _gpg(home: str, args: list[str], data: bytes = b"", passcode: str | None = None,
         timeout: int = 120) -> bytes:
    gpg = gpg_bin()
    if not gpg:
        raise ValidationError(NO_GPG)
    cmd = [gpg, "--homedir", home, "--batch", "--no-tty", "--quiet", "--no-permission-warning"]
    fds: tuple[int, ...] = ()
    if passcode is not None:
        # Through a pipe of its own, so it's never on a command line or in a file
        r, w = os.pipe()
        os.write(w, passcode.encode("utf-8"))
        os.close(w)
        fds = (r,)
        cmd += ["--pinentry-mode", "loopback", "--passphrase-fd", str(r)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GPG_")}
    env["LC_ALL"] = "C"             # English messages, to tell a wrong passcode apart
    try:
        out = subprocess.run(cmd + args, input=data, capture_output=True, pass_fds=fds,
                             timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise ValidationError("GnuPG took too long to answer.") from None
    finally:
        for fd in fds:
            os.close(fd)
    if out.returncode != 0:
        err = out.stderr.decode("utf-8", "replace")
        if any(text in err for text in ("Bad passphrase", "No passphrase given",
                                        "Bad session key")):
            raise WrongPasscode("That passcode doesn't unlock these secrets.")
        lines = [ln.removeprefix("gpg: ") for ln in err.strip().splitlines()]
        raise ValidationError("GnuPG failed: " + ("; ".join(lines[-2:]) or
                                                  f"exit code {out.returncode}"))
    return out.stdout


def _key_info(home: str, block: str) -> tuple[str, str]:
    """(kind, fingerprint) of one armored key block: kind is 'pub' or 'sec'."""
    listing = _gpg(home, ["--with-colons", "--show-keys"], block.encode("ascii")).decode()
    kind, fpr = "", ""
    for line in listing.splitlines():
        parts = line.split(":")
        if parts[0] in ("pub", "sec") and not kind:
            kind = parts[0]
        elif parts[0] == "fpr" and not fpr:
            fpr = parts[9]
    if not kind or not re.fullmatch(r"[0-9A-F]{40,64}", fpr):
        raise ValidationError("That isn't a usable key.")
    return kind, fpr


def make_key(passcode: str) -> dict:
    """A new key pair for backups, its secret half protected by passcode:
    {"public", "secret", "fingerprint", "made"}. Takes a few seconds.

    Each one is tried first, the way a restore would, and replaced if it fails: a backup
    that can't be opened again is worse than none."""
    passcode = validate_passcode(passcode)
    probe = b"Saddle Up"
    for _ in range(KEY_TRIES):
        key = _make_key(passcode)
        try:
            if unlock(lock(key, probe), passcode) == probe:
                return key
            problem = "it gave back something else"
        except ValidationError as e:
            problem = str(e)
    raise ValidationError(f"GnuPG made {KEY_TRIES} keys here that your passcode can't open "
                          f"again ({problem}), so nothing was saved: backups locked with them "
                          "couldn't be restored.")


def _make_key(passcode: str) -> dict:
    with _home() as home:
        # No passphrase of its own ("" also keeps GnuPG from asking for one)
        # and RSA, not GnuPG's default curves: those can fail to import (see above)
        _gpg(home, ["--quick-generate-key", USER_ID, "rsa3072", "cert,encr", "never"],
             passcode="")
        listing = _gpg(home, ["--with-colons", "--list-secret-keys"]).decode()
        fpr = next(ln.split(":")[9] for ln in listing.splitlines() if ln.startswith("fpr:"))
        public = _gpg(home, ["--armor", "--export", fpr]).decode("ascii")
        bare = _gpg(home, ["--armor", "--export-secret-keys", fpr], passcode="")
        secret = _gpg(home, ["--armor", "--symmetric", "--cipher-algo", "AES256",
                             "--s2k-mode", "3", "--s2k-digest-algo", "SHA512",
                             "--s2k-count", "65011712"], bare, passcode=passcode).decode("ascii")
    return {"public": public, "secret": secret, "fingerprint": fpr,
            "made": time.strftime("%Y-%m-%d")}


def check_key(key) -> dict:
    """A key pair sent to the helper: both halves there, armored, and belonging together.
    Returns it cleaned up. Raises ValidationError."""
    if not isinstance(key, dict):
        raise ValidationError("No passcode key was given.")
    public, secret = key.get("public"), key.get("secret")
    for block, begins in ((public, PUBLIC_BEGIN), (secret, (MESSAGE_BEGIN, SECRET_BEGIN))):
        if (not isinstance(block, str) or len(block) > MAX_KEY or not block.isascii()
                or not block.lstrip().startswith(begins)):
            raise ValidationError("The passcode key is damaged: set the passcode again.")
    with _home() as home:
        kinds = [_key_info(home, public)]
        # A passcode-encrypted half can't be looked into here: make_key tried it
        kinds.append(("sec", kinds[0][1]) if secret.lstrip().startswith(MESSAGE_BEGIN)
                     else _key_info(home, secret))
    if [k for k, _ in kinds] != ["pub", "sec"] or kinds[0][1] != kinds[1][1]:
        raise ValidationError("The passcode key's two halves don't match: set the "
                              "passcode again.")
    made = key.get("made") if isinstance(key.get("made"), str) and \
        re.fullmatch(r"\d{4}-\d{2}-\d{2}", key.get("made", "")) else time.strftime("%Y-%m-%d")
    return {"public": public, "secret": secret, "fingerprint": kinds[0][1], "made": made}


def lock(key: dict, plain: bytes) -> dict:
    """plain locked with the key's public half: the vault a backup file carries."""
    with _home() as home:
        recipient = os.path.join(home, "backup-key.asc")
        with open(recipient, "w", encoding="ascii") as f:
            f.write(key["public"])
        data = _gpg(home, ["--trust-model", "always", "--armor", "--encrypt",
                           "--recipient-file", recipient], plain).decode("ascii")
    return {"kind": KIND, "fingerprint": key["fingerprint"], "made": key.get("made", ""),
            "key": key["secret"], "data": data}


def check_vault(vault) -> dict:
    if (not isinstance(vault, dict) or vault.get("kind") != KIND
            or not isinstance(vault.get("key"), str)
            or not vault["key"].lstrip().startswith((MESSAGE_BEGIN, SECRET_BEGIN))
            or not isinstance(vault.get("data"), str)
            or not vault["data"].lstrip().startswith(MESSAGE_BEGIN)):
        raise ValidationError("The backup's locked secrets are damaged.")
    return vault


def unlock(vault: dict, passcode: str) -> bytes:
    """What lock() locked, with the passcode. Raises WrongPasscode or ValidationError."""
    vault = check_vault(vault)
    if not isinstance(passcode, str) or not passcode:
        raise WrongPasscode("Type the passcode the backup's secrets were locked with.")
    with _home() as home:
        key = vault["key"].encode("ascii")
        if vault["key"].lstrip().startswith(MESSAGE_BEGIN):
            key, passcode = _gpg(home, ["--decrypt"], key, passcode=passcode), ""
        _gpg(home, ["--import"], key, passcode=passcode)
        return _gpg(home, ["--decrypt"], vault["data"].encode("ascii"), passcode=passcode)
