# Build status

The numbered "README checklist" steps mentioned below are now in
[docs/testing-checklist.md](docs/testing-checklist.md), with the same numbers.
The README is now short; the details it used to hold are in [docs/guide.md](docs/guide.md) and
[docs/development.md](docs/development.md).

## Keeping mounts out of KDE's file search (2027-01-01)

Per mount and per connection, in the right-click menus and `saddle-up-cli file-search`. Works at
once, as the user: nothing goes through the helper and no mount restarts
(`saddleup/filesearch.py`). `balooctl6 config add` isn't used because it dropped an earlier folder
from the list when it added the next one.

Tried with the real indexer (Plasma 6) in a throwaway home: a file already indexed left the index
at once, its neighbour stayed. Not tried yet: the app's menus in a real Plasma session with a
busy indexer (checklist step 34).

## NFS server shut down, on Linux (2026-12-28)

The user shut down the NAS: its NFS mounts still showed Mounted and Dolphin froze. The
NetworkManager script only runs when this computer's own network changes. NFS connections now
also have `saddle-up-nfs-<name>.service`, which runs the same script with `watch` (check every
5 s, let go after 3 misses). Found on the way: `umount -f -l` frees the folder at once but
stays up to 20 s to sign off from the server, so the script waits for the folders, not for
umount, before it stops the automounts. `/run/saddle-up-nfs-<name>.off` tells the loop to mount
again, also after the NetworkManager script let go in a short blip.

Tested in a Fedora 44 VM (SELinux enforcing) with a real NFS server that stopped answering,
six `hard` mounts: frozen programs let go after 20 s, all mounted again 2 s after the server was
back, a program writing with fsync lost nothing. Before the change: still frozen after 40 s.
Not tried yet: the desktop itself with Dolphin (checklist step 28). Existing connections need
one Apply.

**SSH and SMB too (same day).** One script for all three (`watch_dispatcher_text`), units
`saddle-up-ssh-<name>` / `saddle-up-smb-<name>`. A ping every 5 s; a server that ignores pings is
asked on its port every 15 s (SMB) or with a real login every 60 s while mounted (SSH, as on
FreeBSD). The script reads `/proc/self/mounts` instead of `findmnt`, which looks at the folder.
In the same VM, with real sshd and Samba servers cut off:
- before: both still frozen after 40 s; now both let go after 26 to 30 s, no rclone left
  running, back within 8 s. The same in service mode (`/run/ostree-booted` faked).
- pings ignored: SMB let go after 30 s, SSH after 76 s.
- a file copied in just after the cut was uploaded intact once the server was back.

Cloud and WebDAV mounts on Linux still notice only this computer's network changes.

## Where we left off (2026-12-24, picking up next on the desktop)

Everything is pushed; the last code change is `8076b5e`. The dated notes further down have the
details of each point.

**Waiting for the user to try (first thing to ask about):** `8076b5e`, SSH, SMB and cloud
mounts on FreeBSD letting go when the server disappears. On the FreeBSD GNOME VM:
1. `cd ~/saddle-up && git pull && sudo bash install.sh`, with Saddle Up closed.
2. Edit each existing SSH/SMB/cloud connection, save unchanged, Apply (or restart the VM if a
   mount is busy): only then do they get the new service.
3. Open an SSH mount in Files, then tick Disconnect on the VM's network device in Proxmox.
   Expected: Connecting within about a minute (about two if the server ignores pings), and
   Files stops loading, perhaps only in a new window.
4. Reconnect: Mounted again within about a minute.

If it fails, ask for the newest lines of Show log. It was only run on Linux, with real rclone
and a frozen sshd; FreeBSD's own `daemon`, `ping`, `nc` and `umount -f` weren't part of that.

**Confirmed by the user on 2026-12-24:**
- FreeBSD: NFS (open, write, file owners, after a restart, and letting go when the network is
  cut), SMB, and scheduled backups on both VMs.
- Ubuntu 26.04 GNOME VM: NFS, SMB, SSH, Google Drive, and backup and restore with a passcode.

**Not checked yet:**
- FreeBSD: NFS mounting again once the network is back; a wrong NFS folder showing Failed;
  Unmount / Mount now and a busy mount on Apply with NFS; the app's SSH password window on GNOME.
- Ubuntu: losing the network, a scheduled backup, GNOME's file picker, uninstall.
- Debian 13, and `--cli-only` on older Debian and Ubuntu: not tried at all.
- COPR builds of the 2026-12-24 commits: not looked at.

**Ideas, not promised:** a .deb with an apt repository; a FreeBSD port/pkg.

**Working rules:** commit on master and push right after each commit (each push starts a COPR
build). The repo is public, so no real names, addresses or host names in it. On GitHub, don't
say that one system's version is newer than another's. Run `tests/test_*.py` in parallel, plus
`tests/smoke_gui.py` with `QT_QPA_PLATFORM=offscreen`, then
`git checkout -- docs/screenshots/add-mount.png` (the smoke test redraws it).

## Earlier: where we left off (2026-12-22)

Built on the laptop today (all pushed, COPR builds green up to 1.0.0-21 or later):

- **GNOME support:** the app's own SSH askpass (`saddle-up-askpass`), Adwaita icon
  fallbacks with recoloured symbolic icons, GNOME's file picker via the
  xdg-desktop-portal theme (GNOME only), README + package summary say Plasma and GNOME,
  `Recommends: (ksshaskpass if plasma-workspace)`.
- **More → Preferences:** default folder for new mounts (`~/.config/saddle-up/settings.json`),
  created through the helper (`make-dir`) after asking. **Mount folder** box per connection
  overrides it (kept on rename, cleared on remove, not exported).
- **Mount systems (step 1 toward FreeBSD):** systemd moved behind `saddleup/mountsys.py` /
  `systemd_mounts.py`; `tests/test_golden_systemd.py` pins Linux output byte for byte.
- **Folder cleanup:** unticked checkbox on Remove connection and on Apply after Remove
  mount deletes the empty folders above the mount folder (protected and kept folders
  excepted, rmdir only); busy mount folders are retried and leftovers reported.

Confirmed on the laptop (package): Test passes on `server` after the refactor; the
Preferences folder (`/data`) and the Mount folder box work. A leftover empty
`/data/projects` from a test connection there: `sudo rmdir /data/projects` (the bug that
left it is fixed in the cleanup commit).

**Later on 2026-12-22, on the desktop:** moved from install.sh to the COPR package
(regular Fedora, not Atomic: `uninstall.sh` from GitHub raw, `dnf copr enable` with
vendor-change option 1, `dnf install saddle-up`). Existing connections and mounts kept
working with no Apply needed, because units and dispatchers don't name the helper's path.
Confirmed: a new mount at `/var/mnt/sutest/Public` mounted and showed the remote files;
Remove mount → Apply with the folder box ticked removed both `Public` and `sutest`.

Also confirmed on the desktop: Unmount / Mount now, Show log (shows the selected
connection), Edit mount → Apply (old mount stopped, automount set up again, remounted on
access), status column. Remove connection with both boxes ticked, tried with two keys
from the desktop on the same remote: only that connection's `rclone-<name>@<host>` line
left `authorized_keys`, and the other key, the other lines and a blank line stayed. Its
Mount folder (`/var/mnt/sutest2`) was offered and deleted, since it belonged to the
connection being removed.

Notes from these tests:
- OneDrive logs `IO error: couldn't list files: invalidRequest: invalidResourceId:
  ObjectHandle is Invalid` whenever something looks inside **Personal Vault** (Dolphin
  does it to count items). rclone can't open the vault; harmless. Possible option: an
  `--exclude "/Personal Vault/**"` for OneDrive connections (not built).
- SFTP mounts log `Discarding closed SSH connection ... i/o timeout` about a minute
  after last use: rclone closing idle connections. Harmless.

**FreeBSD step 2 (built 2026-12-22 on the dev VM, confirmed on real FreeBSD since, see below):**
`saddleup/rcd_mounts.py`, picked by `mountsys.current()` when `sys.platform` is FreeBSD.
- One always-on rc.d service per mount, `/usr/local/etc/rc.d/saddleup_<folder>_<hash>`,
  running `rclone mount` under `daemon(8)` (since 2026-12-24 through the script's own
  `watch` loop, see "Losing the server on FreeBSD" below).
  The script enables itself (`: ${..._enable:=YES}`), so `/etc/rc.conf` is never edited,
  and `required_modules=fusefs` loads FUSE. rclone's output goes to
  `/var/log/saddle-up/<service>.log` (0644), which is what Show log and status read.
- Mode is always `service`. There's no network hook: the loop looks after rclone.
- Status without root: mounted (`mount -p`), connecting (an `rclone mount … <folder> --`
  process exists), failed (`Fatal error` at the end of the log), otherwise off. Mount
  now / Unmount run `pkexec service <svc> onestart|onestop`.
- A busy mount on Apply: `umount` (not forced) fails, so it keeps running with its old
  settings and is reported busy, as on Linux.
- NFS connections were refused on FreeBSD until 2026-12-24. Config stays in `/etc/rclone`, same
  file formats. Installing rclone from the app uses `pkg install -y rclone`.
- Shared pieces moved to `sysutil` (portable `is_mounted`, `remove_mount_folder` with
  `umount -f` on FreeBSD, `cli_flag_list`, `remote_spec`). `tests/test_golden_systemd.py`
  is unchanged; `tests/test_golden_rcd.py` + `tests/golden/rcd.json` pin the FreeBSD
  output by running the real helper with `SADDLEUP_PLATFORM=freebsd` (honoured only
  with `SADDLEUP_ROOT`, never for root).
- The app's "service" line now says "always on: mounted at startup, reconnects by
  itself" instead of naming Atomic Fedora.

**First run on a FreeBSD VM (2026-12-22):** install.sh --cli-only worked; an SSH
connection to the dev VM and `saddle-up-cli add-mount devbox /home/alex /var/mnt/devbox`
mounted, and the files list. So rclone mount with --allow-other/--uid/--gid/--umask works
on fusefs, and the rc.d service starts it. Found: browsing and the automatic key install
use the user's own SSH login, so on a computer without one they fail (the key had to be
added by hand; add-mount with the remote folder given skips browsing).
Then confirmed there: `list` shows Mounted, logs work (empty when all is well), and
after two fixes (sudo instead of pkexec in saddle-up-cli; `daemon -f` so `service start`
returns at once) unmount / mount now are quick: Off (stopped), then Connecting…, then
mounted. After a reboot (FreeBSD 15.2) the mount came back by itself.

**The window on FreeBSD (2026-12-23, FreeBSD 15.2 VM on Proxmox, Plasma 6.7.5 on X11):**
install.sh without --cli-only worked. Confirmed: the window opens with Plasma's theme and
the icons; connections, storage line and Mounted status show; Unmount and Mount now work
with the desktop's password prompt (pkexec + polkit); a Google Drive connection mounts
and a PDF opens from it; after a reboot all the mounts came back by themselves.

Setting up Plasma in that VM (UEFI, Proxmox Display = Default/Standard VGA):
- Packages: `xorg xf86-video-scfb sddm plasma6-plasma plasma6-kwin-x11 konsole`; user in
  the `video` group; `dbus_enable` and `sddm_enable` set to YES; pick Plasma (X11).
- No login screen at first: Xorg tried modesetting before scfb and quit with "Cannot run
  in framebuffer mode. Please specify busIDs". Fixed by
  `/usr/local/etc/X11/xorg.conf.d/driver-scfb.conf`, a `Section "Device"` with an
  `Identifier` and `Driver "scfb"`. The GNOME VM was given the same file.
- Plasma 6.8 (already in the `latest` packages) has no X11 session, and
  `plasma6-kwin-x11` is due for removal after 2026-12-31, so don't `pkg upgrade` this VM.

**GNOME on FreeBSD (2026-12-23, separate VM, same base, `gnome-lite` 47 with GDM):** the
window opens and the existing mounts show Mounted; a new SSH connection made in the
window (key set up, mount added and applied) mounted, and its folder shows in Files. The
user reports everything tried so far works.
- VM setup: `xorg xf86-video-scfb mesa-dri gnome-lite`, the scfb file above, `/proc` in
  fstab, `WaylandEnable=false` in `/usr/local/etc/gdm/custom.conf`, `dbus_enable` and
  `gdm_enable` set to YES. The first login screen takes a while; GDM's
  `g_dbus_proxy_new_for_bus_sync` assertion on the console did no harm.
- Found: toolbar and button icons were a mix of old full-colour and plain ones, because
  FreeBSD's `adwaita-icon-theme` always installs `adwaita-icon-theme-legacy`, and
  `theme_icon()` took any full-colour match first. Now, on GNOME only, it tries the
  symbolic versions first, and dialog buttons (OK, Cancel) have no icons, like GNOME's own
  (`use_desktop_style`). Confirmed on the GNOME VM.
- Found: browsing a TrueNAS folder failed with `zsh:1: no matches found: .*`. The remote
  scripts ran in the user's login shell, and zsh stops when a pattern matches nothing.
  Listing folders, storage used and editing `authorized_keys` now send their script to
  `sh` on the remote (`_ssh_script`), so zsh, csh and fish logins work too. Tested with
  those shells through a stand-in ssh; browsing the TrueNAS confirmed from the GNOME VM.
- Found: GNOME's dark mode only darkened the title bar. Qt reports the dark scheme but
  keeps the light GTK colours (same with Qt 6.12 on Linux, so not only FreeBSD).
  `saddleup/gui/desktop.py` now sets dark colours itself on GNOME when Qt hasn't, reading
  `gsettings`, and follows a switch while open. Status colours have lighter versions for
  any dark background, KDE's too. Tested on a virtual display with a mock settings
  portal; confirmed on the GNOME VM, switching both ways too.

Also confirmed on the GNOME VM: Browse… (file picker), adding and removing mounts in the
window (the connection's other mount stays up), a busy mount on Apply, More → Backups…
with Back up now, More → Restore from backup…, Remove connection, and the storage line,
which can take a while to appear.

Automatic backups confirmed on the GNOME VM (reported by the user 2026-12-24). Cron doesn't
catch up on runs missed while the computer was off. Confirmed on
the Plasma VM too (2026-12-24): the 6-hourly run wrote its file at 12:10:00.

Not checked on FreeBSD yet: the app's own SSH password window on GNOME, and
the rest of NFS (see below). Open idea: a browsing fallback for computers without the user's own
SSH login.

**Unmount when idle (built 2026-12-23):** Dolphin on Fedora sometimes shows "Loading
canceled" on a mounted folder until refreshed. The journal showed its opening the folder
set off the automount, which was ready a second later, so it probably gives up while the
folder mounts (not proven). Each mount now has a choice of 10, 20, 30, 60, 90 minutes or
never (`Mount.idle`, eighth column in `.mounts`, `TimeoutIdleSec`); new mounts get never,
existing ones keep 10. Never also mounts at startup and after a reconnect: the
NetworkManager script starts those `.mount` units once the server answers (`MOUNT_UNITS`;
on up, vpn-up and connectivity-change, not on address renewals), and Apply does it too.
The golden files gained only `"idle": 10` in the answers. Tested in
the sandbox and offscreen; not yet on a real Fedora, nor whether it cures Dolphin. To
check on Fedora: after a reboot, Never mounts show Mounted before anything opens them.

**Mount at startup for NFS (2026-12-23):** NFS mounts are automount units too (when
opened, never unmounted), so they now get the checkbox (regular and Atomic Fedora;
`c.has_startup(mode, kind)`), and the helper puts ticked ones in MOUNT_UNITS. Existing NFS
mounts made by the GUI with idle 0 and no startup column read as startup on (the idle
default), so after an Apply they mount at startup. Connection right-click menu: Mount all
/ none at startup (`c.set_startup`, then Apply); CLI `startup NAME on|off`. The README had
wrongly said NFS mounts were always mounted from startup. To check on retromod: truenas →
Mount all at startup → Apply, reboot, every share shows Mounted before opening.

**Backups written as their owner (2026-12-23):** on retromod, a backup with secrets in
an NFS-backed folder came out `nobody:nobody 0600` (root_squash maps the root helper to
nobody, and the fchown was refused and ignored), so restore failed with Permission
denied. The helper now reads the secrets as root but writes and prunes the file in a
forked child that drops to the owner (`helper.as_user`: setgroups, setgid, setuid).
Restore explains an unreadable file (`bk.read_file`). The drop is unit-tested with
mocked calls only (no root in the sandbox). Confirmed on retromod (2026-12-23,
1.0.0-56): Back up now into the NFS folder gave a file owned by the user, and restoring
it with the passcode worked. The old nobody-owned file needs
a chown on the NFS server, or deleting.

**Passcode-locked secrets in backups (built 2026-12-23):** `saddleup/vault.py`
(GnuPG, a throwaway --homedir per call, passcode through a pipe fd). Setting a passcode
makes a key pair in the app (user side, ~3 s), sends both armored halves to
`backup-settings` as `key`; the helper checks they match and keeps them in
/etc/rclone/saddle-up-backup-key.json (0600), plus fingerprint/date as `vault` in the
settings. Each backup with secrets (format version 2) has `vault: {kind, fingerprint,
made, key (passcode-protected secret half), data (the files, encrypted)}` and no
`files`. Restore unlocks in the app (`bk.unlock`) and sends the helper the unlocked
backup as before; the helper refuses a locked one. Plain secrets are no longer written;
old files with `files` still restore. Settings saved with secrets but no key make the
run fail, saying to run `backup passcode`. GUI: passcode row + PasscodeDialog in
Backups, unlock prompt (with Restore without secrets) on restore. CLI: `backup passcode`,
prompt on `backup set --secrets` and `restore`. Spec: Requires/BuildRequires gnupg2.
Tested in the sandbox with real gpg 2.4 and offscreen; not yet on Fedora (README 32-33).

**Mount at startup (built 2026-12-23):** its own choice per mount, no longer tied to
Unmount when idle = Never. `Mount.startup` (None on construction means what idle implies:
on for Never), a checkbox under Unmount when idle in the mount dialog, `--startup` /
`--no-startup` and an interactive question in the CLI, `"startup"` in the helper's JSON and
exports, tenth `.mounts` column (`yes`/`no`, empty when it matches the idle default, so old
files read the same). The NetworkManager script's MOUNT_UNITS and Apply's mount_soon now
follow `startup`. Golden files gained only `"startup": false` in the answers. Tested in the
sandbox and offscreen; not yet on a real Fedora. To check: a Never mount with the box
unticked shows Ready (not Mounted) after a reboot, and a timed one ticked shows Mounted.

**Disable and enable (built 2026-12-23):** a mount or a whole connection can be switched
off and kept. `Mount.disabled` and `Mount.server_disabled` (set on all of a connection's
mounts) are separate, so enabling a connection leaves mounts disabled one by one; ninth
column in `.mounts` (`mount`, `server` or `mount+server`), left out when unused, so the
golden files didn't change. Apply takes a disabled mount off the system the way removing
does, keeps its folder, `.mounts` line and crypt section, and leaves it out of the
NetworkManager script. With everything disabled the server isn't contacted. Tested in the
sandbox on all three mount setups and offscreen. Confirmed on the Fedora
desktop (2026-12-23): disabling and enabling a mount, and disabling a whole
connection. The connection's switch was only in
the right-click menu and got missed, so it's in the toolbar too. Still to check:
that it stays off after a reboot, and FreeBSD.

**Uninstalling and scheduled backups (2026-12-24):** mounts don't need Saddle Up, but the
backup timer / cron entry runs its helper. `uninstall.sh` and the cli package's `%preun`
(removal only, not upgrades) now remove the schedule, each only if it runs their own copy.
rpm-ostree doesn't run `%preun` on the system, so the service also has
`ConditionPathExists` and is skipped (units saved from now on). After reinstalling, the
Backups window and `backup show` say to save the settings again. The README explains
keeping rclone (`dnf remove --no-autoremove`). Tested in the sandbox only; to check: a real
`dnf remove`, `uninstall.sh` on FreeBSD, and the Atomic command in the README.

**NFS on FreeBSD (built 2026-12-24):** `rcd_mounts.nfs_script_text`. One rc.d
script per share; daemon(8) runs the script's own `watch` loop, which probes port 2049 with
`nc` every 10 s, runs `mount_nfs` (retrycnt=1; refused: again after 30 s, logged once) and
after 3 misses `umount -N`. Nothing in it needs Saddle Up. Options stay in Linux's words in
the connection and are translated by `freebsd_nfs_options`. From FreeBSD 15's source:
`mount -p` and `-v` ask each file system for fresh numbers (MNT_WAIT) and hang on a gone
server, so `is_mounted` now reads plain `mount` (for rclone mounts too); `nconnect` is refused
below 4.1; `soft` with version 4 needs `nolockd`. The loop is tested for real under sh with
stand-in tools (`NfsWatchTests`). Confirmed on the Plasma VM (2026-12-24): a TrueNAS share
with the default options shows Mounted, and its folders list and files open in Dolphin.
Also confirmed on FreeBSD (reported by the user 2026-12-24): writing to the share, and the
mount comes back by itself after a reboot. On both VMs a new file belongs to the user
who made it, and can be deleted; on the GNOME VM the share mounts after a reboot too.
The VMs came from the same base with the same `/etc/hostid`; the GNOME one got its own
(docs/guide.md, "Cloned virtual machines"), still there after a reboot.
Still to check on a FreeBSD VM:
- a wrong folder shows Failed with the reason in Show log;
- mounting again by itself when the server is back; Unmount / Mount now, and a busy mount
  on Apply;
- the status of rclone mounts still shows Mounted;

**Losing the server on FreeBSD (built 2026-12-24):** with the GNOME VM's network cut, NFS let
go and showed Connecting, but SSH mounts stayed Mounted and Files loaded forever: rclone keeps
the folder mounted, and nothing on FreeBSD did what Linux's NetworkManager script does. The
rclone services now run a `watch` loop too (`rc_script_text`, shares `SH_BASE`/`SH_RUN` with
NFS): ping every 10 s; without an answer to that, `rclone lsf` for SSH (a real login, so
servers don't log or block silent connections) or `nc` for the rest, then every 60 s. Three
misses: rclone is stopped (killed after 10 s) and the folder unmounted by force; it's mounted
again when the server answers. Tested with stand-ins (`RcloneWatchTests`) and, on Linux with
real rclone and a frozen sshd, a stuck `ls` was let go and the mount came back. Existing mounts
need an Apply. To check on a FreeBSD VM: cut the network again with SSH and SMB mounts.

**SMB mounts failing after a pause (fixed 2026-12-24, all systems):** on the Plasma VM an SMB
mount showed `Dir.Stat error: ... i/o timeout`. rclone keeps idle SMB connections for a minute
and reuses them unchecked, but our `timeout=30s` kills any connection silent for that long, so
the first looks after a 30 s pause failed, one per dead connection. SMB mounts now get
`timeout=2m` and `smb_idle_timeout=10s`. Reproduced and fixed against real Samba 4.23 with
rclone 1.76.1 (`serve http`, 38 s idle: 500 500 200 200 before, all 200 after). SFTP discards
dead connections itself. Existing SMB mounts need an Apply to get it. That share had also
been refusing the VM's address on the TrueNAS. Confirmed on the Plasma VM (reported by the
user 2026-12-24): the TrueNAS SMB share works on FreeBSD.

**Debian and Ubuntu (built 2026-12-24; installed on an Ubuntu 26.04 GNOME VM the same day):** `install.sh` and
the helper's `ensure-deps` use apt when `/etc/debian_version` exists; messages name
`nfs-common`. The mounts are the same systemd units as on Fedora. The window needs PySide6
packages: Debian 13 and Ubuntu 26.04 have them, Debian 12 and Ubuntu 24.04 don't
(`--cli-only` there). Checked on an Ubuntu 26.04 dev machine without installing anything: the
window's modules load with Ubuntu's PySide6 6.10; Debian/Ubuntu's rclone 1.60.1 accepts our
mount options, mounts, reads and writes, and works over SMB to Samba 4.23, also after a
pause. Still to test on a VM: losing the network, a scheduled
backup, GNOME's file picker and uninstall. Later, if
wanted: a .deb with an apt repository.
- On the VM: NFS works (user). SMB failed with `fusermount: mount failed: Permission denied`:
  Ubuntu's AppArmor profile `/etc/apparmor.d/fusermount3` allows FUSE mounts only in /mnt,
  /media, /tmp and home folders. `SystemdMounts.allow_fuse` now adds rules for exactly our
  rclone mount folders to `/etc/apparmor.d/local/fusermount3` and reloads the profile (on
  apply, remove, and `fix-permissions`, which install.sh runs). Confirmed on
  the VM (reported by the user 2026-12-24): the SMB mount works after the update.
- SSH on the VM: the mount came up but Files hung on "Loading…" after a pause. Debian's and
  Ubuntu's rclone 1.60.1 deadlocks: built with pkg/sftp 1.13.9, whose `File.Close` waits for
  the lock `WriteTo` holds, while rclone 1.60 closes the file before its pipe. Reproduced with
  a local sshd (read some files, 34 s idle, open the folder: 1.60 hangs, 1.76.1 takes 0.05 s;
  stack dump confirms). No setting avoids it, so install.sh and `ensure-deps` now install
  rclone.org's 1.76.1 .deb there (pinned SHA-256 in helper.py: bump `RCLONE_DEB` and the
  checksums together). apt won't update it by itself. Confirmed on the VM (reported by the user
  2026-12-24): SSH and Google Drive mounts work after the update and a restart.
- Backups on the VM: the right passcode was refused when restoring, for every key (the user's
  retry 2026-12-24 failed 5 new keys in a row). GnuPG 2.4.8 there can't use its default curve
  keys after exporting and importing them; here it happened to a few keys in a thousand, and
  the exported keys were sound when decrypted by hand. Not the CPU, S2K count, libgcrypt
  version or passcode; bare curve keys failed 14 of 14 in /tmp and 0 of 14 in
  /run/user, cause not found. `vault.py` now makes RSA-3072 keys and encrypts the secret half with
  the passcode as a plain message, so gpg-agent never handles the passcode; `make_key` tries
  each new key like a restore would. Old backups still open as before. Also "Show passcode"
  boxes, and closing Backups asks before dropping an unsaved new passcode. Confirmed on the
  VM (reported by the user 2026-12-24): backup and restore with a passcode work.
- Add mount: a local folder ending in `/` now means "inside here": the remote folder's name
  is added and follows the selection.

Next:

1. FreeBSD: the unchecked items above; then a port/pkg, if wanted.
2. Try the scheduled backups for real: checklist 31 confirmed on the desktop
   (2026-12-22: weekly, keep 3, no secrets, folder on an NFS share through a symlinked
   path with a space; Back up now wrote the file and Last backup showed it; the timer's
   service started by hand as root wrote one too. A new Persistent timer shows its
   start time as LAST before it has ever run). Still to
   try: 32 (with secrets) and 33 (restore).

**Scheduled backups (built 2026-12-22 on the dev VM, untested on real systems):**
`saddleup/backup.py`, helper commands `backup-settings`, `backup-run`, `restore`, More →
Backups… and More → Restore from backup…, `saddle-up-cli backup show|set|now` and
`restore FILE`.
- Settings in `/etc/rclone/saddle-up-backup.json` (no secrets, with the owner's account
  name); last result in `/var/lib/saddle-up/backup-state.json` (`/var/db/saddle-up` on
  FreeBSD). A root `saddle-up-backup.timer` (OnCalendar, Persistent, 10 min random delay)
  or a FreeBSD cron entry runs `saddle-up-helper backup-run`.
- A backup is one JSON file in the export format plus, with secrets, each connection's
  files from /etc/rclone (base64). Secrets: file 0600 owned by the user; without: 0644.
  Named `saddle-up-backup-<computer>-<YYYYmmdd-HHMMSS>[-n].json`; only this computer's
  oldest beyond "keep" are deleted.
- The user chose: an "Include secrets" checkbox with a warning (shown under the box,
  again as a confirmation on Save, plus a note when the folder is inside a mount).
- Restore with secrets writes only the connection's own file names (key_file and
  known_hosts_file repointed to this computer), then applies its mounts whose folders
  are free; existing connection names are skipped. The app writes its own browsing copy
  of cloud remotes from the backup. Without secrets, restore goes through Import.
- Not handled: the timer's command names the helper's path when saved, so moving the
  install (install.sh → package) needs the settings saved again. NFS with root_squash as a backup folder: fixed 2026-12-23, see "Backups written as their owner".

## Earlier: where we left off (2026-12-21, picking up next on the desktop)

Done and confirmed on the laptop: Saddle Up installed (old "rclone Mount Manager" install
removed), icon showing, SSH connections working (devbox, server), folder browsing,
replacing a mount at the same folder, and authorized_keys cleanup.

Built but not yet tried for real:

1. **Google Drive** (commit 80d32a1). First make a Desktop-app client ID
   (docs/google-client-id.md; an existing Cloud Console project can be reused). Then
   reinstall on the laptop and run README checklist steps 10-15.
2. **desktop** (Fedora 45, possibly Atomic/Kinoite): Saddle Up has never run there.
   - First the NFS fix from earlier: disable/stop and delete
     `var-mnt-\x20projects.{automount,mount}` from /etc/systemd/system, run
     `rmdir "/var/mnt/ projects"`, then rerun
     the old NFS install script.
   - Then copy the saddle-up folder over and run `sudo bash install.sh`. On Atomic it
     installs packages with `rpm-ostree --apply-live` and uses one always-on service per
     mount, not automounts (README: "From source: Atomic Fedora / Kinoite").
   - Add a `devbox` connection (192.168.1.20, user alex) in the app. This replaces running
     `scripts/installer-rclone-sftp-mount.sh` there.

**Update later on 2026-12-21, on the desktop:** Saddle Up installed from a git clone, and a
Google Drive connection (`gdrive`, My Drive, reusing an existing client ID) works: browsing,
creating and deleting files. Then added the **Google Docs** connection setting (browser
links by default; also web-page links, Office files or hidden), because Docs didn't open from the
mount. To try it: `git pull`, `sudo bash install.sh`, Edit `gdrive` and save (that restarts
its mounts with the new option), then README checklist step 15. Confirmed on real Drive: browser links and Hide them. Office files and web-page links not tried. Later the user confirmed everything works on the desktop: devbox, gdrive and server (192.168.1.22, /home) connections, mounts in automount mode.

## Round 3 (2026-12-21, built on the dev VM; not yet tried on a real system)

Asked for: ideas 3-6 plus a headless mode, and the NAS mounts editable (not read-only),
and the terminal script on the app's permissions (that answers both old questions).

- **Storage types:** SMB, WebDAV/Nextcloud, OneDrive, Dropbox, S3-compatible, Backblaze B2
  (`common.STORAGE_TYPES`; helper `prepare-remote`). The app's browse copies moved from
  `~/.config/saddle-up/drive/` to `remotes/` (moved automatically on first use).
- **Per mount:** cache size (5th column of `<name>.mounts`), Edit mount dialog.
- **Test** (helper `test NAME`), storage used/free in the header.
- **More menu:** Flatpak access, export/import (no secrets), move the NAS mounts in
  (helper `adopt-legacy`, plus a blue banner when they're found).
- **saddle-up-cli:** menus with no arguments, commands otherwise; uses sudo.
  `install.sh --cli-only` for machines without a desktop.
- **Terminal scripts** (backups of the old versions were in this session's
  scratchpad only):
  - `installer-rclone-sftp-mount.sh`: app permissions (dir 755, conf/known_hosts/pub/mounts
    644, key 600), cache column (asks for it), refuses non-SSH connections.
  - The NAS installer script: rewritten to write the app's layout as connection
    `fileserver`, moving the old key over; keeps mounts added in the app. Tried in a sandbox
    with stub commands (migration, permissions, rerun keeps app edits), not on the laptop.

Tests: 63 unit tests (CLI included) and the GUI smoke test pass. Untested for real: every
new storage type against a real server or account, OneDrive's drive lookup, `rclone about`
output, the Flatpak override, the CLI over sudo, both scripts as root. README checklist
steps 17-24 cover these.

**Encrypted folders** (later the same day): OneDrive sign-in confirmed working on the desktop.
Then added per-mount rclone crypt for TrueNAS Cloud Sync's Remote Encryption: Mount.crypt
("standard"/"off", 6th column of `<name>.mounts`), one `[<name>--xxxxxxxx]` crypt remote
per mount in the root-only conf (kept when the connection is edited), read-only by default
with a warning to make it writable, a Check button (runs as the user on the app's copy).
Not for SSH connections. The terminal scripts' 5-column format ignores the 6th column
(they only touch SSH connections, which can't be encrypted). Untested against TrueNAS's
real encrypted folders: README checklist step 25.

Encrypted mount confirmed working on the desktop. Then added Mount.hide_crypt (7th column
"hide"): a plain mount can hide folders that have their own encrypted mount, via an
exclude-from file per mount. Off by default (the user's choice). Confirmed working on the desktop.

**NFS** (same day): new connection type `nfs` (STORAGE_TYPES entry with no rclone
type; conf is a comment). Plain Type=nfs .mount + .automount (idle 0) units in every mode,
Description "Saddle Up NFS Mount: …" marks them as ours. Dispatcher checks port 2049 and
`umount -f -l`s nfs/nfs4 when the server's gone. Test: port + `timeout ls` of each mount.
Browse: showmount export tree, real folders inside mounted shares. Move-in:
`legacy_nfs()` finds unmarked Type=nfs units (grouped by server), `adopt-nfs` makes the
connection, rewrites the units (disables the old boot enable), drops `99-nfs-automount`
once none are left. Untested on real NFS: README checklist 27–28.

**Rename + title** (same day): edit-mount browse fixed and confirmed on the desktop. New
helper `rename` (moves conf/key/known_hosts/info/mounts/cache, renames [old] and crypt
[old--xxxx] sections and SSH key paths, drops the old dispatcher, rewrites units via
cmd_apply). Edit dialog's name is editable; name-only edits just rename. Window title
"Saddle Up! — network drive mount manager" (launcher Name "Saddle Up!" too).

**Generic examples + option picker** (same day): placeholders no longer use the
user's own names/addresses. NFS options: NFS_OPTION_SPECS (parse/build round trip,
unknown options kept as "other"), NfsOptionsDialog (checkbox + value box per option,
presets, ? per option, preview). Field.help and FORM_HELP explain every form; GUI "What do
these mean?" buttons, CLI "?" at prompts. Demo/screenshot data made generic too (laptop, nas, office-pc,
alex, 192.168.1.x).

**Clone mount** (same day, after the options picker was confirmed working on the
desktop): AddMountDialog(template=…) copies a mount's settings, opens its parent folder
with it selected; Clone mount… button and a right-click menu on the mount list; an
encrypted clone sends crypt_copy_from so the helper copies the password and salt. CLI
clone-mount / menu p.

**GitHub** (same day, after Clone mount was confirmed on the desktop): pushed to the private
repo github.com/bizeemark/saddle-up (origin, branch master). The desktop's clone now
pulls from GitHub too (gh auth login, remote switched).

**Copy key** (2026-12-22): for remotes that only take keys, where the app can't add its key
by logging in with yours. GUI: TextDialog takes an optional `copy` line, and the "Add the
key yourself" and "Removed" dialogs get a **Copy key** button that copies only the
`restrict ssh-ed25519 …` line (563998a). CLI: after printing the line, `offer_copy` asks
"Copy the key to the clipboard?" (only at a terminal); `copy_to_clipboard` tries wl-copy,
then xclip/xsel, then an OSC 52 request to the terminal, which also works over SSH where the
terminal allows it (225e0aa). Tested offscreen (GUI, PySide6 in a scratch venv) and with
stand-in clipboard tools (6 new CLI tests, 86 in all, plus the smoke test). Not yet tried on
a real desktop clipboard or over SSH.

**Going public + COPR packaging** (2026-12-22): the plan is
a public GitHub repo with fresh history (the old 37 commits held personal paths, addresses
and hostnames; full backup in `../saddle-up-history-2026-12-22.bundle`, next to this
folder on the dev machine) and a Fedora COPR repo so Discover/dnf/rpm-ostree deliver
updates. Done locally: BRIEF.md dropped, personal references made generic, BSD-3-Clause
LICENSE (holder "bizeemark"; icon credited to Gemini in the README), version 1.0.0
(`saddleup/__init__.py`, must match `saddle-up.spec`). `saddle-up.spec` makes two noarch
packages: `saddle-up-cli` (helper, CLI, shared code in /usr/libexec/saddle-up) and
`saddle-up` (window, menu entry, icons; needs python3-pyside6). `.copr/Makefile` builds
the SRPM from the commit, Release = commit count + hash, so each push is a newer package.
The app now runs the helper from its own install (`backend.default_helper()`: /usr/libexec
for the RPM, /usr/local for install.sh); install.sh refuses to run when the package is
installed; the menu entry moved to `data/saddle-up.desktop`. Test-built with rpm 6 on
the dev VM (SRPM via the Makefile, both RPMs, %check ran all 86 tests). Not yet built in
real COPR/mock or installed on Fedora.

**Published 2026-12-22:** github.com/bizeemark/saddle-up is now a new public repo whose
history starts at one commit ("Saddle Up 1.0.0"). The old private repo was renamed
`bizeemark/saddle-up-history` (still private, full history), so none of the old commits
can be reached from the public one. Other clones (the desktop) have the old history:
re-clone, or `git fetch && git reset --hard origin/master` with no local changes.

**COPR set up 2026-12-22:** project bizeemark/saddle-up (fedora-44, fedora-45 and rawhide
x86_64, follows Fedora branching), package from SCM with make_srpm and auto-rebuild, and a
GitHub push webhook. First build 11577429 (1.0.0-2.git20b724b) succeeded in all three.

**Laptop moved to the package 2026-12-22:** old /usr/local install removed with the
downloaded uninstall.sh, `dnf copr enable bizeemark/saddle-up` (vendor change: option 1,
none), `dnf install saddle-up`. Confirmed: the window opens, connections show, Unmount /
Mount now work, and an Apply (Edit mount, save) runs the helper from /usr/libexec. The
desktop is still on the install.sh copy.

**AppStream** (2026-12-22): Discover didn't list Saddle Up (search, Installed) because the
package had no AppStream metadata. Added `data/io.github.bizeemark.SaddleUp.metainfo.xml`
(description, 4 screenshots from docs/screenshots via raw.githubusercontent, release 1.0.0;
`appstreamcli validate` passes, also in %check), installed to /usr/share/metainfo. COPR's
"Generate AppStream metadata" project setting is on, but COPR now serves repos from Pulp
(packages.redhat.com/api/pulp-content/public-copr/...), and Pulp doesn't generate AppStream
data yet (pulp/pulp_rpm#2432, open), so the repo has no appstream entry and Discover can't
find Saddle Up before it's installed. Nothing to fix on our side; updates still arrive as
package updates. Keep the setting on for when Pulp supports it.
Workaround being tried: the RPM ships its own catalog (`appstreamcli compose` in %install,
then `data/catalog-fixup.py` adds `<pkgname>saddle-up</pkgname>` and origin) as
/usr/share/swcatalog/xml/saddle-up.xml plus cached icons, so Discover may list the
installed app. **Confirmed on the laptop 2026-12-22 with 1.0.0-9:** Discover lists
Saddle Up! (icon, summary) under Installed and in search. It appeared only after
`pkcon refresh force` (PackageKit's own cache; also `appstreamcli refresh-cache --force`
and restarting Discover). It still can't help search before installing.
**Discover update test passed 2026-12-22:** with 1.0.0-9 installed, Discover's Updates
page offered saddle-up and saddle-up-cli 1.0.0-10.git7362599 (plain package entries under
Fedora's grouped "System upgrade", as all RPM updates are). It showed only after
`pkcon refresh force`: Discover's Refresh keeps a repo index it considers fresh, so a
build made shortly after the last refresh can take a while to appear on its own. When a
release is worth announcing, add a <release> entry there as well.

**Version shown** (2026-12-22): More → **About Saddle Up!** and `saddle-up-cli --version`
show `c.app_version()`: the RPM writes `saddleup/_build.py` with the full version-release
(e.g. 1.0.0-7.git1234abc.fc45); install.sh writes "1.0.0 (source, git <hash>)"; a bare
source tree shows `__version__`. From a terminal: `rpm -q saddle-up saddle-up-cli`.

Was still to do: (2) the user creates the COPR project `saddle-up` (Fedora account, then
copr.fedorainfracloud.org: chroots fedora-45 x86_64 etc., package from SCM, clone URL
the GitHub repo, build method "make srpm", GitHub webhook for builds on push);
(3) on the laptop and desktop: `sudo bash uninstall.sh`, then install the package
(README "Install from COPR").

Old questions, now answered: the NAS mounts become an editable `fileserver` connection
(Move them in), and the terminal scripts use the app's permissions.


Built 2026-12-21 on the dev VM in one run (started late morning, not 9 PM; finished at about 7% of
the 5-hour usage limit). See BRIEF.md for the plan. **All five build steps are done.**

## Done
- Step 1: project setup (git, .gitignore, venv with PySide6).
- Step 2: root helper (`saddleup/helper.py`, entry `bin/saddle-up-helper`) and shared state code
  (`saddleup/common.py`). 26 unit tests pass (`python3 -m unittest discover -s tests`),
  run unprivileged with stub systemctl/ssh/rclone/findmnt: prepare, apply/remove/re-apply,
  conflicts, validation, old-unit import, Atomic service mode, dispatcher, remove-connection,
  fix-permissions, logs.

- Step 3: GUI (`saddleup/gui/app.py`, `saddleup/gui/backend.py`, launcher `bin/saddle-up`,
  `--demo` shows sample data and changes nothing). Main window with connections, mounts table
  and live status (refreshed every 5 s), add-mount folder browser, new/edit connection
  setup (reachability → host key check → rclone install if missing → helper → key on the
  remote), apply/discard, mount/unmount, log viewer, remove connection, unlock banner.
  2 more unit tests drive the real backend through the helper (28 total).
- Offscreen smoke test (`tests/smoke_gui.py`) passes and saves screenshots to
  `docs/screenshots/`. (Icons are blank there because the dev VM has no icon theme; KDE's Breeze
  fills them in.)

- Step 4: `install.sh` (deps via dnf, or rpm-ostree --apply-live on Atomic; root-owned copy in
  /usr/local/libexec/saddle-up; launcher; menu entry; mount.rclone helper;
  fix-permissions for existing connections), `uninstall.sh`, `README.md` with install steps
  and a testing checklist for the laptop. Both scripts pass `bash -n`; neither has been run
  (they need root on Fedora).

- Step 5: smoke test and screenshots (see step 3). Final review: editing a connection now
  re-applies its mounts so they pick up a changed address; pyflakes is clean; 28 unit tests
  and the smoke test pass.

## Next (for the user, on the laptop)
1. Copy or clone this folder to the laptop and run `sudo bash install.sh`.
2. Work through the "Testing checklist for the laptop" in README.md.
3. Report anything that fails; the likeliest problems are in the Untested list below.

## Design decisions made during the build
- **Mount systems** (2026-12-22, step 1 toward FreeBSD): the helper and the app no longer
  call systemd directly. `saddleup/mountsys.py` documents the methods a mount system has
  and picks one (`current()`, only systemd so far); `saddleup/systemd_mounts.py` holds
  the unit/dispatcher code moved unchanged; `saddleup/sysutil.py` the shared root-side
  tools. `tests/test_golden_systemd.py` pins everything Linux gets (files written,
  systemctl calls, answers) to `tests/golden/systemd.json`, taken before the move.
  Still Linux-only outside the mount system: `is_mounted` (findmnt), the mount.rclone
  symlink, rpm-ostree/dnf in ensure-deps, and reading/adopting older systemd units in
  common.py (a BSD mount system would simply not offer those).
- **Non-secret files are world-readable** (`/etc/rclone` 755; `.conf`, `.mounts`,
  `known_hosts_*`, `.pub` 644; private keys stay 600), so the GUI can show connections
  without asking for a password. The terminal installer still makes them root-only, so the
  GUI shows an "Unlock" button (`saddle-up-helper fix-permissions`) when that has happened.
- Browsing remote folders and installing the key run **as the user** over their own SSH
  access, not through the helper. SSH password prompts use ksshaskpass when it's there,
  else the app's own window (`saddle-up-askpass`, `saddleup/gui/askpass.py`, added
  2026-12-22) so desktops without an askpass (stock GNOME) can still install a key.
- Mount/unmount buttons use plain `systemctl start/stop`, which asks for the password through
  KDE's own polkit prompt and remembers it for a few minutes.
- The helper refuses mount folders inside /etc, /usr, /boot, /run etc. (stricter than the
  script, which only refuses the top-level folders themselves).

## Untested (needs real Fedora / root)
- Folder cleanup on Remove connection / Remove mount (at Apply) / CLI `--clean-folders`
  (common.cleanup_plan; helper rmdir only; busy mount folders retried, leftovers
  reported). Tested in the sandbox and offscreen; not yet with real mounts and pkexec.
- More → Preferences (default folder for new mounts, `~/.config/saddle-up/settings.json`;
  helper `make-dir` creates a missing one after the user agrees). Tested offscreen with the
  demo backend and unit tests; not yet with pkexec on a real system or on Atomic (where
  top-level folders can't be made and the helper suggests /var/...).
- Per-connection Mount folder (connection dialog; `connection_bases` in settings.json,
  moved on rename, dropped on remove, also used by saddle-up-cli). Offscreen/demo only.
- Icons on a real GNOME desktop (checked only offscreen with the Adwaita theme, light and
  dark): `saddleup/gui/icons.py` maps names Adwaita lacks to its equivalents and recolours
  its -symbolic icons to the text colour. KDE/Breeze is unchanged (exact names win).
- On GNOME only (XDG_CURRENT_DESKTOP), the app and its askpass start Qt with the
  xdg-desktop-portal platform theme so file dialogs are GNOME's picker; skipped when
  QT_QPA_PLATFORMTHEME is set or the plugin is missing. Checked offscreen (plugin loads);
  on real GNOME, check Add mount's folder picker, Import/Export, and that colours/dark
  mode still look right.
- install.sh / uninstall.sh (need root on Fedora). The Fedora package name
  `python3-pyside6` is assumed.
- pkexec prompts, the KDE polkit prompt for Mount now/Unmount, ksshaskpass for key install.
- The built-in askpass on a real desktop (tested only offscreen): key install with a
  password on GNOME, or on KDE with ksshaskpass removed. A separate process, so check it
  comes to the front rather than only flashing in the taskbar.
- Real mounts, status changes, the dispatcher on Wi-Fi changes, Atomic service mode.
- Reading the journal as the user (falls back to the helper if not allowed).
- The README's testing checklist covers all of these.

## Questions
- Should the app also show the NAS installer's mounts (`/etc/rclone/rclone.conf`, remote
  `fileserver`) read-only, so everything is in one place? Right now it ignores them, and only
  refuses to reuse their folders.
- Should the terminal installer also switch to the world-readable permissions above, so the
  two never disagree? (Left untouched for now, as the brief says.)

## Google Drive (added 2026-12-21)

- Connections have a type: SSH or Google Drive. Drive connections: `<name>.conf` (root-only,
  holds the token; written by `saddle-up-helper prepare-drive`) and a public `<name>.info`.
  The app browses with its own copy in `~/.config/saddle-up/drive/<name>.conf` (0600), so
  rclone's hourly token refresh on the root copy can't lock the app out.
- Sign-in runs `rclone authorize drive ID SECRET` as the user (browser flow, Cancel kills it)
  and reads the token JSON between rclone's paste markers.
- The user's own client ID is required (rclone's shared one is being retired in 2026);
  walkthrough in docs/google-client-id.md, also shown in the app.
- One connection = one source (My Drive, Shared with me, or one shared drive).
- Untested on real Google: the sign-in, `rclone backend drives`, and real Drive mounts.
  Tests use an rclone stand-in. See README checklist steps 10-15.
