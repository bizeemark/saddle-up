"""Mount systems: how this computer's service manager is told about Saddle Up's mounts.

The helper and the app describe mounts (folder, remote, options); a mount system turns
them into whatever the platform uses to mount, start, stop, watch and log them. Linux
uses systemd (systemd_mounts.SystemdMounts): .mount/.automount units, or one .service per
rclone mount on Atomic Fedora, plus a NetworkManager dispatcher script per connection.
FreeBSD uses rc.d (rcd_mounts.RcdMounts): one always-on service per mount.

A mount system for another platform provides the same methods:

  Root side (the helper):
    mode()                     "automount" (mounts on first use) or "service" (always on)
    supports(kind)             whether it can mount this kind of connection
    in_use(dir)                names of what already mounts dir, empty when it's free
    install(name, mount, kind, mode, label, flags, details, rclone_bin, adopted)
                               write the config for one mount; returns (start, stop)
                               handles that activate() and the network hook use
    remove(dir)                stop and delete everything for one mount, folder included;
                               returns why the folder is still there ("" when gone)
    allow_fuse()               let rclone mount in our folders where security rules (Ubuntu's
                               AppArmor) limit that; follows the saved mounts
    reload()                   allow_fuse(), then make the service manager read the
                               changed config
    activate(kind, mode, [(mount, (start, stop))]) -> list of folders still busy
    set_network_hook(name, host, port, dirs, starts, stops, kind, eager)
                               eager: folders to mount as soon as the server answers
    mount_soon(dirs)           mount these now, in the background
    clear_network_hook(name)   and clear_named_hook(file) for older installers' hooks
    reload_network_hooks()
    finish()                   tidy up after a batch of changes
    logs(dir, lines)           recent log lines for one mount (root can read them all)
    set_backup_schedule(calendar, cron, command), clear_backup_schedule(),
    backup_scheduled()         run command as root on a schedule (systemd OnCalendar
                               value or cron fields, whichever the platform uses)

  User side (the app, without root):
    status(dir) -> "not-applied", "mounted", "connecting", "ready", "off" or "failed"
    start(dir), stop(dir)      (the platform's own password prompt where needed)
    user_logs(dir)             the log, or "" when the user may not read it
"""

from __future__ import annotations

from .common import Paths


def current(paths: Paths | None = None):
    """The mount system for this computer: rc.d on FreeBSD, systemd elsewhere."""
    from .common import system
    if system() == "freebsd":
        from .rcd_mounts import RcdMounts
        return RcdMounts(paths or Paths())
    from .systemd_mounts import SystemdMounts
    return SystemdMounts(paths or Paths())
