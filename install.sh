#!/usr/bin/env bash
set -euo pipefail

# Installs Saddle Up on Fedora (regular or Atomic/Kinoite).
#
#   sudo bash install.sh
#   sudo bash install.sh --cli-only     # no desktop: just saddle-up-cli, no PySide6
#
# Puts the app in /usr/local/libexec/saddle-up (root-owned, because pkexec runs
# its helper as root), a launcher in /usr/local/bin and a menu entry in
# /usr/local/share/applications. /usr/local is writable on Atomic Fedora too.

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
if [[ "$CLI_ONLY" == no ]]; then
    python3 -c 'import PySide6' 2>/dev/null || NEED+=(python3-pyside6)
fi
command -v rclone >/dev/null || NEED+=(rclone)
command -v fusermount3 >/dev/null || NEED+=(fuse3)
command -v pkexec >/dev/null || NEED+=(polkit)

if [[ ${#NEED[@]} -gt 0 ]]; then
    log_info "Installing: ${NEED[*]}"
    if [[ -e /run/ostree-booted ]]; then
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
    python3 -c 'import PySide6' || { log_err "PySide6 still can't be imported."; exit 1; }
fi
log_succ "Dependencies are in place"

# =========================
# FILES
# =========================
log_info "Installing to $DEST"
install -d -m 755 -o root -g root "$DEST" "$DEST/saddleup" "$DEST/saddleup/gui"
# Remove files left over from an older version (only inside $DEST)
find "$DEST" -mindepth 1 \( -name '*.py' -o -name '*.pyc' -o -name '__pycache__' \) -prune \
    -exec rm -rf -- {} +
for f in "$SRC"/saddleup/*.py; do install -m 644 -o root -g root "$f" "$DEST/saddleup/"; done
for f in "$SRC"/saddleup/gui/*.py; do install -m 644 -o root -g root "$f" "$DEST/saddleup/gui/"; done
install -m 755 -o root -g root "$SRC/bin/saddle-up-helper" "$DEST/saddle-up-helper"
install -m 755 -o root -g root "$SRC/bin/saddle-up" "$DEST/saddle-up"
install -m 755 -o root -g root "$SRC/bin/saddle-up-askpass" "$DEST/saddle-up-askpass"
install -m 755 -o root -g root "$SRC/bin/saddle-up-cli" "$DEST/saddle-up-cli"
# The version for About and saddle-up-cli --version, with the commit when it's a git clone
VER="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/saddleup/__init__.py")"
HASH="$(git -C "$SRC" -c safe.directory='*' rev-parse --short HEAD 2>/dev/null || true)"
echo "VERSION = \"$VER${HASH:+ (source, git $HASH)}\"" > "$DEST/saddleup/_build.py"
chmod 644 "$DEST/saddleup/_build.py"
python3 -m compileall -q "$DEST/saddleup" >/dev/null
install -D -m 644 -o root -g root "$SRC/docs/google-client-id.md" "$DEST/docs/google-client-id.md"

# Icon: in the app folder (the window falls back to it) and in the system icon theme
ICONS=/usr/local/share/icons/hicolor
for d in "$SRC"/icons/hicolor/*/; do
    size="$(basename "$d")"
    install -D -m 644 -o root -g root "$d/apps/saddle-up.png" "$DEST/icons/hicolor/$size/apps/saddle-up.png"
    install -D -m 644 -o root -g root "$d/apps/saddle-up.png" "$ICONS/$size/apps/saddle-up.png"
done

install -d -m 755 /usr/local/bin /usr/local/share/applications
ln -sfn "$DEST/saddle-up-cli" /usr/local/bin/saddle-up-cli
if [[ "$CLI_ONLY" == yes ]]; then
    log_succ "Installed saddle-up-cli (no window or menu entry: --cli-only)"
else
ln -sfn "$DEST/saddle-up" "$BIN_LINK"

install -m 644 -o root -g root "$SRC/data/saddle-up.desktop" "$DESKTOP"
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
# Regular Fedora mounts through the mount.rclone helper (read-only /usr on Atomic,
# where the app uses one service per mount instead)
if [[ ! -e /run/ostree-booted && ! -e /usr/sbin/mount.rclone ]]; then
    ln -s "$(command -v rclone)" /usr/sbin/mount.rclone
    log_succ "Created mount helper /usr/sbin/mount.rclone"
fi

# Let the app read connections made earlier by the terminal installer
"$DEST/saddle-up-helper" fix-permissions >/dev/null && log_succ "Existing connections are readable by the app"

echo
log_succ "Done! Open 'Saddle Up!' from the app menu, or run: saddle-up"
