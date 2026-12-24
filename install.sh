#!/usr/bin/env bash
set -euo pipefail

# Installs Saddle Up on Fedora (regular or Atomic/Kinoite), Debian, Ubuntu or FreeBSD.
#
#   sudo bash install.sh
#   sudo bash install.sh --cli-only     # no desktop: just saddle-up-cli, no PySide6
#
# Puts the app in /usr/local/libexec/saddle-up (root-owned, because pkexec runs
# its helper as root), a launcher in /usr/local/bin and a menu entry in
# /usr/local/share/applications. /usr/local is writable on Atomic Fedora too.
# FreeBSD needs bash for this script: pkg install bash

DEST="/usr/local/libexec/saddle-up"
BIN_LINK="/usr/local/bin/saddle-up"
DESKTOP="/usr/local/share/applications/saddle-up.desktop"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log_info()  { echo -e "\e[34m[INFO]\e[0m  $1"; }
log_succ()  { echo -e "\e[32m[OK]\e[0m    $1"; }
log_warn()  { echo -e "\e[33m[WARN]\e[0m  $1"; }
log_err()   { echo -e "\e[31m[ERROR]\e[0m $1"; }

CLI_ONLY=no
[[ "${1:-}" == "--cli-only" ]] && CLI_ONLY=yes
OS="$(uname -s)"
# Debian, Ubuntu and what's built on them (Mint, ...)
[[ "$OS" == Linux && -e /etc/debian_version ]] && OS=Debian

# The RPM (Fedora COPR) puts the app in /usr; a second copy in /usr/local would shadow it
if command -v rpm >/dev/null && rpm -q saddle-up-cli >/dev/null 2>&1; then
    echo "Saddle Up is installed as a package; update it with Discover or dnf instead."
    exit 1
fi

if [[ $EUID -ne 0 ]]; then
    log_err "Run this with sudo: sudo bash install.sh"
    exit 1
fi

# =========================
# DEPENDENCIES
# =========================
NEED=()
if [[ "$OS" == FreeBSD ]]; then
    # FUSE is the base system's fusefs module (the mounts' rc.d scripts load it)
    if ! command -v python3 >/dev/null; then
        log_info "Installing: python3"
        pkg install -y python3
    fi
    PYPKG="$(python3 -c 'import sys; print("py%d%d" % sys.version_info[:2])')"
    if [[ "$CLI_ONLY" == no ]]; then
        python3 -c 'import PySide6' 2>/dev/null || NEED+=("$PYPKG-pyside6")
        command -v pkexec >/dev/null || NEED+=(polkit)
    fi
    command -v rclone >/dev/null || NEED+=(rclone)
    command -v sudo >/dev/null || NEED+=(sudo)
    command -v gpg >/dev/null || NEED+=(gnupg)
elif [[ "$OS" == Debian ]]; then
    if [[ "$CLI_ONLY" == no ]]; then
        # PySide6 is split up here, one package per Qt module
        python3 -c 'from PySide6 import QtCore, QtGui, QtWidgets' 2>/dev/null \
            || NEED+=(python3-pyside6.qtcore python3-pyside6.qtgui python3-pyside6.qtwidgets)
        # Icons, Wayland windows, and GNOME's own file picker
        for p in qt6-svg-plugins qt6-wayland qt6-xdgdesktopportal-platformtheme; do
            dpkg -s "$p" >/dev/null 2>&1 || NEED+=("$p")
        done
        command -v pkexec >/dev/null || NEED+=(pkexec)
        # SSH password prompts on Plasma; elsewhere the app uses its own window
        if command -v plasmashell >/dev/null && ! command -v ksshaskpass >/dev/null; then
            NEED+=(ksshaskpass)
        fi
    fi
    # rclone comes later, from rclone.org: Debian's own hangs on SSH mounts
    [[ -e /etc/ssl/certs/ca-certificates.crt ]] || NEED+=(ca-certificates)
    command -v fusermount3 >/dev/null || NEED+=(fuse3)
    command -v sudo >/dev/null || NEED+=(sudo)
    command -v ssh >/dev/null || NEED+=(openssh-client)
    command -v gpg >/dev/null || NEED+=(gnupg)
else
    if [[ "$CLI_ONLY" == no ]]; then
        python3 -c 'import PySide6' 2>/dev/null || NEED+=(python3-pyside6)
    fi
    command -v rclone >/dev/null || NEED+=(rclone)
    command -v fusermount3 >/dev/null || NEED+=(fuse3)
    command -v pkexec >/dev/null || NEED+=(polkit)
    command -v gpg >/dev/null || NEED+=(gnupg2)
fi

if [[ ${#NEED[@]} -gt 0 ]]; then
    log_info "Installing: ${NEED[*]}"
    if [[ "$OS" == FreeBSD ]]; then
        pkg install -y "${NEED[@]}"
    elif [[ "$OS" == Debian ]]; then
        apt-get update -q || log_warn "Couldn't refresh the package lists; trying anyway"
        if [[ " ${NEED[*]} " == *" python3-pyside6.qtwidgets "* ]] \
                && ! apt-cache show python3-pyside6.qtwidgets >/dev/null 2>&1; then
            log_err "This release has no PySide6 packages, which the window needs (Debian 13 and"
            log_err "Ubuntu 26.04 do). The terminal version works: sudo bash install.sh --cli-only"
            exit 1
        fi
        DEBIAN_FRONTEND=noninteractive apt-get install -y "${NEED[@]}"
    elif [[ -e /run/ostree-booted ]]; then
        # --apply-live makes the packages usable now, without a reboot
        rpm-ostree install -y --idempotent --apply-live "${NEED[@]}"
    elif command -v dnf >/dev/null; then
        dnf install -y "${NEED[@]}"
    else
        log_err "Install these with your package manager, then rerun: ${NEED[*]}"
        exit 1
    fi
fi
if [[ "$CLI_ONLY" == no ]]; then
    python3 -c 'from PySide6 import QtCore, QtGui, QtWidgets' || { log_err "PySide6 still can't be imported."; exit 1; }
fi
log_succ "Dependencies are in place"

# =========================
# FILES
# =========================
log_info "Installing to $DEST"
install -d -m 755 -o 0 -g 0 "$DEST" "$DEST/saddleup" "$DEST/saddleup/gui"
# Remove files left over from an older version (only inside $DEST)
find "$DEST" -mindepth 1 \( -name '*.py' -o -name '*.pyc' -o -name '__pycache__' \) -prune \
    -exec rm -rf -- {} +
for f in "$SRC"/saddleup/*.py; do install -m 644 -o 0 -g 0 "$f" "$DEST/saddleup/"; done
for f in "$SRC"/saddleup/gui/*.py; do install -m 644 -o 0 -g 0 "$f" "$DEST/saddleup/gui/"; done
install -m 755 -o 0 -g 0 "$SRC/bin/saddle-up-helper" "$DEST/saddle-up-helper"
install -m 755 -o 0 -g 0 "$SRC/bin/saddle-up" "$DEST/saddle-up"
install -m 755 -o 0 -g 0 "$SRC/bin/saddle-up-askpass" "$DEST/saddle-up-askpass"
install -m 755 -o 0 -g 0 "$SRC/bin/saddle-up-cli" "$DEST/saddle-up-cli"
# Point the scripts at this computer's Python (FreeBSD's is in /usr/local/bin)
PY="$(command -v python3)"
for f in saddle-up saddle-up-askpass saddle-up-cli saddle-up-helper; do
    "$PY" - "$DEST/$f" "$PY" <<'PYEOF'
import sys
path, py = sys.argv[1], sys.argv[2]
with open(path) as f:
    first, rest = f.readline(), f.read()
flags = first.split()[1:] if first.startswith("#!") else []
with open(path, "w") as f:
    f.write("#!" + " ".join([py, *flags]) + "\n" + rest)
PYEOF
done
# The version for About and saddle-up-cli --version, with the commit when it's a git clone
VER="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/saddleup/__init__.py")"
HASH="$(git -C "$SRC" -c safe.directory='*' rev-parse --short HEAD 2>/dev/null || true)"
echo "VERSION = \"$VER${HASH:+ (source, git $HASH)}\"" > "$DEST/saddleup/_build.py"
chmod 644 "$DEST/saddleup/_build.py"
python3 -m compileall -q "$DEST/saddleup" >/dev/null
install -d -m 755 "$DEST/docs"
install -m 644 -o 0 -g 0 "$SRC/docs/google-client-id.md" "$DEST/docs/google-client-id.md"

# Icon: in the app folder (the window falls back to it) and in the system icon theme
ICONS=/usr/local/share/icons/hicolor
for d in "$SRC"/icons/hicolor/*/; do
    size="$(basename "$d")"
    install -d -m 755 "$DEST/icons/hicolor/$size/apps" "$ICONS/$size/apps"
    install -m 644 -o 0 -g 0 "$d/apps/saddle-up.png" "$DEST/icons/hicolor/$size/apps/saddle-up.png"
    install -m 644 -o 0 -g 0 "$d/apps/saddle-up.png" "$ICONS/$size/apps/saddle-up.png"
done

install -d -m 755 /usr/local/bin /usr/local/share/applications
ln -sfn "$DEST/saddle-up-cli" /usr/local/bin/saddle-up-cli
if [[ "$CLI_ONLY" == yes ]]; then
    log_succ "Installed saddle-up-cli (no window or menu entry: --cli-only)"
else
ln -sfn "$DEST/saddle-up" "$BIN_LINK"

install -m 644 -o 0 -g 0 "$SRC/data/saddle-up.desktop" "$DESKTOP"
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/local/share/applications || true
log_succ "Installed the app, the launchers ($BIN_LINK, saddle-up-cli) and the menu entry"
fi

# Remove the app under its old name (rclone Mount Manager); connections aren't touched
OLD="/usr/local/libexec/rclone-mount-manager"
if [[ -e "$OLD" || -L /usr/local/bin/rclone-mount-manager \
      || -e /usr/local/share/applications/rclone-mount-manager.desktop ]]; then
    rm -f /usr/local/bin/rclone-mount-manager \
          /usr/local/share/applications/rclone-mount-manager.desktop
    [[ -d "$OLD" ]] && rm -rf -- "$OLD"
    command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/local/share/applications || true
    log_succ "Removed the old 'rclone Mount Manager' install"
fi

# =========================
# SYSTEM SETUP
# =========================
if [[ "$OS" == Debian ]]; then
    log_info "Checking rclone (Debian's and Ubuntu's old version is replaced with rclone.org's)"
    if ! RESULT="$("$DEST/saddle-up-helper" ensure-deps)"; then
        log_err "rclone isn't ready: $RESULT"
        exit 1
    fi
    if [[ "$RESULT" == *'"rclone"]'* ]]; then
        log_succ "Installed $(rclone version | head -n 1) from rclone.org"
        log_warn "Mounts made before this keep using the old rclone until you restart the computer"
    fi
fi

# Regular Fedora, Debian and Ubuntu mount through the mount.rclone helper (read-only /usr on Atomic,
# where the app uses one service per mount instead)
if [[ "$OS" != FreeBSD && ! -e /run/ostree-booted && ! -e /usr/sbin/mount.rclone ]]; then
    ln -s "$(command -v rclone)" /usr/sbin/mount.rclone
    log_succ "Created mount helper /usr/sbin/mount.rclone"
fi

# Let the app read connections made earlier by the terminal installer
"$DEST/saddle-up-helper" fix-permissions >/dev/null && log_succ "Existing connections are readable by the app"

echo
log_succ "Done! Open 'Saddle Up!' from the app menu, or run: saddle-up"
