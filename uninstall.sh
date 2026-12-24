#!/usr/bin/env bash
set -euo pipefail

# Removes the Saddle Up app itself.
#
#   sudo bash uninstall.sh
#
# Your connections and mounts keep working: they're ordinary systemd units and files in
# /etc/rclone. To remove those too, remove each connection in the app first, or use
# installer-rclone-sftp-mount.sh --remove NAME.
#
# Scheduled backups stop: they run this app's helper, so their timer (a cron entry on
# FreeBSD) is removed. Their settings and the backups already made are kept.

DEST="/usr/local/libexec/saddle-up"

if [[ $EUID -ne 0 ]]; then
    echo "Run this with sudo: sudo bash uninstall.sh"
    exit 1
fi

# Only a schedule that runs this copy: the package's own is left alone. (No leading /usr:
# on Atomic Fedora /usr/local is really /var/usrlocal.)
UNITS=/etc/systemd/system
CRON=/usr/local/etc/cron.d/saddle-up-backup
RUNS_THIS="local/libexec/saddle-up/saddle-up-helper"
BACKUPS_OFF=no
if grep -qs "$RUNS_THIS" "$UNITS/saddle-up-backup.service"; then
    systemctl disable --now saddle-up-backup.timer >/dev/null 2>&1 || true
    rm -f "$UNITS/saddle-up-backup.timer" "$UNITS/saddle-up-backup.service"
    systemctl daemon-reload || true
    BACKUPS_OFF=yes
fi
if grep -qs "$RUNS_THIS" "$CRON"; then
    rm -f "$CRON"
    BACKUPS_OFF=yes
fi

rm -f /usr/local/bin/saddle-up /usr/local/bin/saddle-up-cli
rm -f /usr/local/share/applications/saddle-up.desktop
rm -f /usr/local/share/icons/hicolor/*/apps/saddle-up.png
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/local/share/applications || true
if [[ -d "$DEST" && "$DEST" == /usr/local/libexec/saddle-up ]]; then
    rm -rf -- "$DEST"
fi
echo "Removed Saddle Up. Existing mounts were left in place."
if [[ "$BACKUPS_OFF" == yes ]]; then
    echo "Scheduled backups are off. After installing Saddle Up again, save the settings in"
    echo "More > Backups to turn them back on. Backups already made were kept."
fi
