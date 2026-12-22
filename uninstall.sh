#!/usr/bin/env bash
set -euo pipefail

# Removes the Saddle Up app itself.
#
#   sudo bash uninstall.sh
#
# Your connections and mounts keep working: they're ordinary systemd units and files in
# /etc/rclone. To remove those too, remove each connection in the app first, or use
# installer-rclone-sftp-mount.sh --remove NAME.

DEST="/usr/local/libexec/saddle-up"

if [[ $EUID -ne 0 ]]; then
    echo "Run this with sudo: sudo bash uninstall.sh"
    exit 1
fi

rm -f /usr/local/bin/saddle-up /usr/local/bin/saddle-up-cli
rm -f /usr/local/share/applications/saddle-up.desktop
rm -f /usr/local/share/icons/hicolor/*/apps/saddle-up.png
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/local/share/applications || true
if [[ -d "$DEST" && "$DEST" == /usr/local/libexec/saddle-up ]]; then
    rm -rf -- "$DEST"
fi
echo "Removed Saddle Up. Existing mounts were left in place."
