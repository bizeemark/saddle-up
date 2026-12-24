# Saddle Up

*network drive mount manager*

A desktop app for KDE Plasma and GNOME (and a terminal version, `saddle-up-cli`) for mounting folders with
rclone: from other machines (another PC, a NAS, anything you can SSH into) over SFTP, from
**SMB shares** and **WebDAV / Nextcloud**, and from **Google Drive**, **OneDrive**,
**Dropbox**, **S3-compatible** storage and **Backblaze B2**. For SSH it does what
`scripts/installer-rclone-sftp-mount.sh` does, in a window:

- **Connections:** one per remote machine, each with its own SSH key, set up once. Or a
  storage account (a Google Drive with My Drive, Shared with me or a shared drive; an SMB
  server; a Nextcloud; a OneDrive...), signed in or given its password once.
- **Mounts:** browse the remote's folders, pick as many as you like, and choose where each
  one appears on this computer (default `/var/mnt/<folder>`, or your own folder: see
  [Preferences](#preferences-default-folder-for-new-mounts)).
- **Live status** for every mount, **Mount now / Unmount** buttons and the **log** for each,
  how full the storage is, and **Test**, which checks the connection and every mount's
  folder with the mounts' own key, password or sign-in.
- **Per mount:** read-only, how soon new files show up, and how much disk its local cache
  may use (**Edit mount…** changes them later).
- **More menu:** export and import connections (to set up another computer), scheduled
  backups and restore, let Flatpak apps use the mounts, and move the NAS installer's
  mounts in.
- The same Wi-Fi-safe behaviour as the script: mounts start when opened, give up quickly
  when the remote is unreachable, and switch off when you leave the network, so the file
  manager (Dolphin, Files) doesn't hang.

![Main window](docs/screenshots/main-window.png)

The app and the terminal installer use the same files, so a connection made with one can
be changed with the other.

## Desktops: KDE Plasma and GNOME

Saddle Up is a Qt app, made on KDE Plasma, and works the same on GNOME:

- **Plasma:** it fits in like any KDE app, with your Breeze colours, icons and fonts, KDE's
  file dialogs, and `ksshaskpass` for SSH password prompts (the package brings it along
  on Plasma; it can keep the password in KWallet).
- **GNOME:** it uses GNOME's file picker (through xdg-desktop-portal), finds its icons in
  GNOME's Adwaita theme (the plain ones, drawn in the text colour, so they show in dark
  mode too), and asks
  for SSH passwords in its own small window, since GNOME has no askpass program. It follows GNOME's light or
  dark setting. It still
  looks like a Qt app rather than a GTK one.
- **Both:** mounting and unmounting ask for your password through the desktop's own polkit
  prompt, and Discover or GNOME Software lists the app and offers its updates.

Other desktops should work too (the app's own password window covers SSH), but haven't
been tried. Setting `QT_QPA_PLATFORMTHEME` yourself overrides the GNOME file-picker choice.

## Install from COPR (Fedora; updates through Discover or GNOME Software)

Saddle Up is packaged in the Fedora COPR repository `bizeemark/saddle-up`. Every push to
`master` builds a new package, and Discover, GNOME Software or `dnf upgrade` offers it like
any other update.

Regular Fedora:

```bash
sudo dnf copr enable bizeemark/saddle-up
```

```bash
sudo dnf install saddle-up
```

On a machine with no desktop, install `saddle-up-cli` instead (no PySide6, no menu entry).

Atomic Fedora (Kinoite, Silverblue): add the repo file, then layer the package:

```bash
sudo curl -fLo /etc/yum.repos.d/saddle-up.repo "https://copr.fedorainfracloud.org/coprs/bizeemark/saddle-up/repo/fedora-$(rpm -E %fedora)/bizeemark-saddle-up-fedora-$(rpm -E %fedora).repo"
```

```bash
sudo rpm-ostree install --apply-live saddle-up
```

After that its updates come with the system updates in Discover or GNOME Software.

**Moving from an `install.sh` install:** run `sudo bash uninstall.sh` from the old folder
first (connections and mounts stay), then install the package. `install.sh` refuses to
run once the package is installed, so the two never shadow each other.

## Install from source

```bash
git clone https://github.com/bizeemark/saddle-up && cd saddle-up
```

Later updates: `git pull`, then `sudo bash install.sh` again.

### From source: regular Fedora

From this folder:

```bash
sudo bash install.sh
```

It installs any missing packages (`python3-pyside6`, `rclone`, `fuse3`), copies the app to
`/usr/local/libexec/saddle-up`, and adds **Saddle Up** to the app
menu. You can also start it from a terminal with `saddle-up`.

On a machine with no desktop, `sudo bash install.sh --cli-only` installs just
`saddle-up-cli` (no PySide6, no menu entry).

### From source: Atomic Fedora (Kinoite, Silverblue)

The same command works:

```bash
sudo bash install.sh
```

On Atomic, packages are added with `rpm-ostree --apply-live`, so there's no reboot. The
app notices Atomic and uses one always-on service per mount instead of on-demand mounting,
because Atomic's `/usr` is read-only.

### From source: FreeBSD (early, being tested)

Mounts are always-on rc.d services (`/usr/local/etc/rc.d/saddleup_*`), started at boot
and restarted if rclone stops; NFS connections aren't supported on FreeBSD yet.

```bash
pkg install -y git bash
```

```bash
git clone https://github.com/bizeemark/saddle-up.git && cd saddle-up
```

```bash
sudo bash install.sh --cli-only
```

Leave out `--cli-only` on a desktop to get the window too (it installs PySide6 and
polkit). Then `saddle-up-cli` (menus) or `saddle-up`.

## Using it

1. **New connection:** enter a name (e.g. `devbox`), the address, the port and the remote user.
   The app then:
   - checks that the machine can be reached,
   - uses the host key you already trust, or shows you its fingerprints to confirm,
   - asks for your password once, to save the connection and create its SSH key,
   - adds the key on the remote, logging in with your usual SSH key, or asking for your
     password or key passphrase (KDE's prompt on Plasma, the app's own window elsewhere).
2. **Add mount…:** browse the remote folders (double-click to open; single-click to select
   a subfolder). Check the "Will mount" line, pick the local folder, and choose read-only
   and how quickly new files should show up.
   Picking a local folder this connection already mounts offers to replace that mount
   (for example, to switch `/var/mnt/server` from `/home/alex` to `/home`).
3. **Apply changes:** nothing changes until you click this. It asks for your password and
   sets all the mounts up together. Rows show "Not applied yet" until then.
4. **Mount now / Unmount / Show log** work on the selected mount. Mount and unmount use
   the desktop's own password prompt, which remembers your password for a few minutes.

Rerun **Edit → Save and connect** if the remote ever stops accepting the key, for
example after you've cleaned up its `authorized_keys`.

**Two keys per SSH connection:** the remote user's `authorized_keys` needs both.

1. **Your own SSH key** (or password, if the remote takes one) logs in as you, to browse
   folders and to add or remove key 2.
2. **The connection's key**, made by Saddle Up, is used only by the mounts.

If the remote takes keys only (TrueNAS often does), add your own public key there first.
Without it, key 2 can still be added by hand and
`saddle-up-cli add-mount NAME /remote/folder` works, but browsing doesn't.

**Keys on the remote:** setting up a connection adds its key to the remote user's
`~/.ssh/authorized_keys` and drops older keys this app made for the same connection on
this computer (`restrict` lines ending `rclone-<name>@<this computer>`), so re-creating a
connection doesn't pile up keys. **Remove connection** offers to remove the key too.
Other keys in the file are never touched.

**Folders left behind:** removing a mount (or a whole connection) deletes its empty mount
folder. A checkbox, unticked by default, also deletes the empty folders above it: with
`/data/backups/nas` removed, `/data/backups` and `/data` go too if nothing else is in them.
It stops at the first folder holding anything else, never touches system folders,
`/var/mnt`, `/mnt`, `/media`, `/srv` or home folders, and keeps your default folder for new
mounts and connections' own Mount folders (saying so). It only ever deletes empty folders.
For **Remove mount** the question comes when you click **Apply changes**; in the terminal,
`saddle-up-cli remove` and `remove-mount` ask, or take `--clean-folders`. A folder that's
still in use (a window open in it) is retried for a few seconds, and if it still can't be
deleted the app tells you which one and why.

### Other storage

**New connection** → pick the Type. SMB, WebDAV/Nextcloud, S3 and Backblaze B2 ask for an
address and a user name, password or key; OneDrive and Dropbox open your browser to sign
in (rclone's own app is used unless you give a client ID). The top level of an SMB server
lists its shares, and S3/B2 list buckets. Passwords and sign-ins are kept root-only in
`/etc/rclone/<name>.conf`, plus a copy in `~/.config/saddle-up/remotes/` (yours, 0600) that
the app browses with. When editing, an empty password field keeps the saved one.

### Encrypted folders (TrueNAS Cloud Sync Remote Encryption)

TrueNAS's Remote Encryption is rclone crypt. In **Add mount…** (or **Edit mount…**) on a
cloud or network storage connection, pick the encrypted folder as it appears in the
storage (e.g. `/Backups/nas`), tick **This folder is encrypted**, and enter the same
**Encryption password** and **Encryption salt** as the TrueNAS task. "Encrypted:" is *File
names encrypted too* when the task has Filename Encryption ticked, else *Only the contents
encrypted*. **Check** decrypts the listing and a little of one file before you save.

These mounts are **read-only by default**: a Cloud Sync task in SYNC mode makes the storage
match the NAS, so anything added there is deleted at its next run. Unticking Read-only
asks first; files written then are encrypted with the same password and salt. The
password and salt are kept only in the root-only `/etc/rclone/<name>.conf` (obscured the
way rclone stores passwords), never in export files. Not for SSH connections.

In a terminal: `saddle-up-cli add-mount gdrive /Backups/nas /var/mnt/backups
--encrypted standard` (asks for the password and salt).

rclone can't decrypt only *some* folders of one mount, so mount the whole Drive and the
encrypted folder separately (both from the same connection). To keep the scrambled copy
out of the whole-Drive mount, edit that mount and tick **Hide folders in it that have
their own encrypted mount** (off by default; `--hide-encrypted` in the terminal). It's an
rclone exclude rule in `/etc/rclone/<name>--xxxxxxxx.exclude`; nothing in Drive changes.

### Preferences: default folder for new mounts

New mounts are suggested inside `/var/mnt` (for example `/var/mnt/devbox`). To use another
folder, such as `/data/backups`, open **More → Preferences…** and set **Default folder for
new mounts**. If it doesn't exist yet, Saddle Up asks whether to create it (with your
password). Mounts you already have stay where they are, and **Use /var/mnt** goes back to
the standard folder. `saddle-up-cli` suggests the same folder.

A single connection can use its own folder instead: fill in **Mount folder** when adding or
editing it (leave it empty to follow Preferences). It's offered for creation the same way,
follows the connection if you rename it, and isn't included in exports, since it's about
this computer.

On Atomic Fedora (Kinoite, Silverblue) new top-level folders can't be made, so pick one
under `/var` (such as `/var/data/backups`) or your home folder.

Both settings are kept in `~/.config/saddle-up/settings.json`.

### Unmounting when idle

Each mount has an **Unmount when idle** choice (**Edit mount…**): after 10, 20, 30, 60 or
90 minutes without use, or never. It mounts again when you open it. New mounts start at
**Never**; mounts made before this setting keep their 10 minutes until you change them.
Opening a folder that has to mount first takes a moment, and Dolphin can answer "Loading
canceled" (refresh, and it's there), so pick Never for folders you use a lot.

**Mount at startup** (the box under it) mounts the folder in the background at startup,
once the network is up and the remote answers, and again after a reconnect; startup doesn't
wait for it. If the remote is off, the folder mounts when you open it, as before. Unticked,
it mounts only when something opens the folder. The two go together any way: Never with
the box ticked is ready from startup and stays mounted; a time with the box ticked is
mounted at startup and unmounted once unused. New mounts start ticked; mounts made before
this setting keep what they did (ticked if set to Never, unticked otherwise).
**Unmount** on a mount made at startup lasts until the next reconnect, restart, or until
something opens the folder. Once a folder stays mounted, programs that look in it can pause
for up to half a minute when the remote is offline. NFS mounts are mounted by Linux when
opened and stay mounted, so they have no idle setting, but they do have **Mount at
startup** (Atomic Fedora too). rclone mounts on Atomic Fedora and all mounts on FreeBSD
are always on, mounted at startup, so they have neither. To set it for every mount of a
connection at once (an NFS server with many shares), right-click the connection: **Mount
all at startup** or **Mount none at startup**, then **Apply changes**. In a terminal:
`saddle-up-cli edit-mount /var/mnt/projects --idle never` and `--startup` or
`--no-startup`, or `saddle-up-cli startup truenas on` for a whole connection.

### Disabling a mount or a connection

To stop using something for a while without setting it up again later, disable it:

- **One mount:** select it and press **Disable mount** (also in its right-click menu).
- **A whole connection:** select it and press **Disable connection** in the toolbar (also in
  its right-click menu in the list on the left).

Then **Apply changes**. Everything is kept: the key, passwords and sign-ins, encryption
settings and every option. Nothing is mounted, at startup or when the folder is opened,
until you press **Enable mount** (or **Enable connection**) and apply again. Mounts you disabled
one by one stay disabled when their connection is enabled again.

![A disabled connection, before Apply changes](docs/screenshots/disabled.png)

Disabling unmounts even if a file is open there, like removing does, so close things first.
The local folder stays, empty. Files saved in it meanwhile are on this computer, and
mounting would hide them, so Saddle Up asks you to move them before it enables the mount.

In a terminal: `saddle-up-cli disable nas` or `saddle-up-cli disable /var/mnt/projects`, and
`enable` for the reverse. Backups and exports keep what's disabled.

### Cloning a mount

Select a mount and click **Clone mount…** (or right-click it). The mount dialog opens with
the same settings (read-only, refresh, cache, idle time, encryption) and starts in the mount's parent
folder with its folder selected, so you just pick the sibling you want, e.g. `movies5`
next to `movies4`; the local folder follows the pick (`/var/mnt/movies5`). Change anything,
then **Mount this folder** and **Apply changes**. A clone of an encrypted mount uses the
same password and salt unless you type new ones. Right-clicking a mount also offers Edit,
Remove, Mount now, Unmount and Show log. In a terminal: `saddle-up-cli clone-mount
/var/mnt/movies4 /mnt/media/movies5` (browses if the remote folder is left out), or `p`
in the menus.

### What do these mean?

Every connection form and the mount dialog have a **What do these mean?** button that
explains each setting; the other types' fields also explain themselves on hover. In the
terminal, type `?` at a prompt.

### Renaming a connection

In **Edit**, change **Connection name** and save. Its settings files, key, cache, network
script and encrypted-mount settings move to the new name and its mounts are rewritten
in place (same local folders). The SSH key itself doesn't change, so the remote side
needs nothing. If only the name changed, that's all it does (one password prompt);
other changes are saved after. Apply or discard unapplied mount changes first. In a
terminal: `saddle-up-cli rename OLD NEW`, or change the name in `saddle-up-cli edit`.

### NFS shares

**New connection → NFS share** mounts NFS exports with Linux's own NFS client (no
rclone): give the server address (IPv6 with or without brackets) and the NFS options.
The default is `vers=4.2,hard,timeo=600,retrans=2,nconnect=8,rsize=131072,wsize=131072`
(`proto=tcp6` is added for IPv6 addresses); Saddle Up adds `_netdev`, `ro` and the systemd
parts itself. Each mount is a plain `.mount` + `.automount` unit (on Atomic Fedora too)
that mounts when opened and stays mounted. The network check mounts the shares while the
server answers on port 2049 and force-unmounts them when it doesn't, so a `hard` mount to
a server that's gone doesn't freeze file managers. **Browse** lists the server's exports
(`showmount`); inside a mounted share it shows the real folders. No cache size, refresh
time or encryption (those are rclone's), and no storage line in the header.

**Choosing NFS options:** **Choose…** next to the options box lists every common option
as a checkbox (with a box for its value where it takes one: version, timeout, retries,
connections, block sizes, cache times…), presets for *Fast, always-on server* and
*Tolerant*, a box for anything else, and the resulting options. Hover over an option or
press its **?** for what it does; **What do these mean?** explains them all.

**Moving NFS script mounts in:** NFS `.mount` units that Saddle Up didn't write (e.g. from
`installer-nfs-mounts-install-and-network-setup-ipv6-p2p.sh`) show a blue banner, "N NFS
shares from … were set up outside Saddle Up". **Move them in…** asks for a connection name
(default `nfs`) and makes one NFS connection per server with the same folders, remote
paths, read-only settings and the most common options. Their units are rewritten (the old
boot-time enable is undone), and the script's `99-nfs-automount` dispatcher is removed
once no outside NFS units are left. Until then nothing of theirs is touched. In a
terminal: `saddle-up-cli adopt [--nfs-name nas]`. Don't rerun the NFS script afterwards.

### Moving the NAS installer's mounts in (the laptop)

If the old NAS installer's mounts are found, a blue banner offers **Move them in…**. That
turns them into an ordinary `fileserver` connection (same SSH key, so TrueNAS needs no
change), rewrites the units with this app's settings, and removes the old `rclone.conf`,
`id_ed25519_nas`, `known_hosts` and dispatcher. The NAS installer itself now writes this
same layout, so rerunning it later is fine: it keeps mounts you added or changed here.

### Another computer

**More → Export connections…** saves connections and mounts to a file without keys,
passwords or sign-ins. **Import connections…** on the other computer opens each one in the
connection window to check and finish (a new SSH key is made and added; passwords and
sign-ins are asked for again), then lists its mounts for you to apply.

### Backups

**More → Backups…** saves the configuration on a schedule: pick a folder, how often (every
6 or 12 hours, day, week or month) and how many backups to keep. **Back up now** makes
one at once, and the window shows the last backup (or why it failed). A root timer runs
the backups (`saddle-up-backup.timer`; a cron entry on FreeBSD), so they happen without
the app and catch up after the computer was off. Each file is named after the computer
(`saddle-up-backup-<computer>-<date>-<time>.json`), and only that computer's oldest
backups are deleted, so several computers can share one folder.

**Include secrets** puts the SSH keys, passwords and sign-in tokens in the backups too,
locked with a passcode you choose (asked for when you first save; **Change passcode…**
makes a new one, and older backups keep the passcode they were made with). Nobody can
get the passcode back if it's forgotten; the connections and mounts still restore
without their secrets. The lock is GnuPG with a key pair made for backups: the locking
half stays on the computer, so scheduled backups run without the passcode, and each
backup carries the unlocking half, sealed by the passcode, so one file and the passcode
restore it anywhere. The passcode itself is never stored and never goes to the root
helper. Anyone with a copy of a backup can still try to guess it, so pick a long one,
and the files are saved readable only by you.

Without Saddle Up, a backup's secrets open with plain `gpg`: save its `vault.key` and
`vault.data` values to files, then `gpg --import key.asc` and `gpg --decrypt data.asc`
(it asks for the passcode). Backups made before the passcode, with their secrets
unlocked, still restore.

**More → Restore from backup…** picks a backup file. One with secrets restores the ticked
connections exactly (SSH connections reuse their old key, so the remote must still accept
it) and sets their mounts up again, skipping folders already in use. One without secrets
is set up like an import, asking for passwords and sign-ins. In a terminal:
`saddle-up-cli backup show`, `backup set --dir FOLDER --every 1d --keep 10 [--secrets]`,
`backup passcode` (set or change it), `backup now` and `restore FILE` (asks for the
passcode).

### Flatpak apps

Flatpak apps can't see `/var/mnt` by default. **More → Let Flatpak apps use the mounts…**
allows it for all your Flatpak apps (`flatpak override --user --filesystem=/var/mnt`, or
your own default folder from Preferences, plus any mount kept elsewhere), and can take it
back. The option only shows when Flatpak is installed, so not on FreeBSD.

### In a terminal: saddle-up-cli

`saddle-up-cli` with no arguments shows menus, like the original script. With a command
it does one thing, for scripts and SSH sessions (`saddle-up-cli --help` lists them):

```bash
saddle-up-cli list
```

```bash
saddle-up-cli add-mount devbox /home/alex/projects /var/mnt/projects --cache 5G
```

Leave out the folders and it browses the remote with you. Changes apply at once; root steps
ask for your password through `sudo`. To sign in to Google Drive, OneDrive or Dropbox on a
machine without a browser, choose "On another computer": it tells you the
`rclone authorize` command to run elsewhere and asks you to paste the result.

### Google Drive

1. Make your own Google client ID first: [docs/google-client-id.md](docs/google-client-id.md)
   (about 10 minutes; also shown in the app under **How do I get these?**). rclone's shared
   client ID is being retired in 2026.
2. **New connection**, Type **Google Drive**. Paste the client ID and secret, click
   **Sign in with Google** and approve it in your browser.
3. Pick **Show**: My Drive, Shared with me, or a shared drive. Then **Set up** and add
   mounts as usual. One connection shows one of these; make another connection for another.

**Google Docs** (in the connection's settings) says how Docs, Sheets and Slides appear:

- **Browser links** (the default): each one is a small link file that opens the document
  in your web browser when you double-click it.
- **Browser links as web pages**: the same, as `.link.html` files, in case a file manager
  won't open the first kind.
- **Office files**: `.docx`/`.xlsx`/`.pptx` copies for LibreOffice. Edits don't go back to
  the Google document, and in a mount they sometimes read as empty (an rclone limitation).
- **Hide them**: Docs, Sheets and Slides are left out of the mount, so there's nothing to
  click by mistake. Open them at drive.google.com.

You can change it any time with **Edit**; the mounts restart with it. A folder that's in
use at that moment keeps the old setting until you unmount it, and the app tells you which.
Everything else is ordinary files with real paths, so Flatpak apps can open them once
they have access to `/var/mnt`.

The sign-in is kept in `/etc/rclone/<name>.conf` (root-only, used by the mounts) and in
`~/.config/saddle-up/drive/<name>.conf` (yours, used to browse). Removing the connection
deletes both. Revoke it on Google's side at <https://myaccount.google.com/connections>.

### "Settings are readable by root only"

The app keeps the non-secret connection files (`/etc/rclone/*.conf`, `*.mounts`,
`known_hosts_*`) readable by everyone, so it can show them without asking for your
password. Private keys and Google sign-ins stay root-only. The terminal installer makes everything root-only,
so after you use it the app shows a yellow bar: click **Unlock** to fix it.

## Testing checklist for the laptop

The app was built and tested on the dev VM, which can't reach the laptop or the desktop. These need
checking on real Fedora:

1. `sudo bash install.sh` finishes, and the app appears in the menu with an icon.
2. Your existing `devbox` connection shows up with `/var/mnt/devbox`, and its status is
   "Ready" or "Mounted".
3. Open `/var/mnt/devbox` in Dolphin: the status turns to "Mounted" within 5 seconds.
4. **Unmount**, then **Mount now** (KDE password prompt), and check the status follows.
5. **Show log** shows rclone/systemd lines.
6. **Add mount…** on `devbox`: the browser lists your folders. Mount something small to a new
   folder, click **Apply changes**, and open it.
7. Remove that test mount, apply, and check the folder is gone from `/var/mnt`.
8. Turn Wi-Fi off: the statuses go to "Off" and Dolphin doesn't hang on `/var/mnt/devbox`.
9. Optional: a test connection to a machine you've never SSHed to, to see the fingerprint
   prompt, then **Remove connection**.

Google Drive (after making your client ID):

10. **New connection → Google Drive**, paste the ID and secret, **Sign in with Google**: the
    browser opens, you approve it, and the dialog says "Signed in ✓". Try **Cancel** once
    too: the wait closes and nothing is saved.
11. **Show** lists your shared drives (if you have any). Pick My Drive and **Set up**.
12. The folder browser lists your Drive's top folders. Mount one, apply, open it in Dolphin,
    and open a file from it in a Flatpak app.
13. Copy a file into the mount and check it appears at drive.google.com.
14. Edit the connection, switch Show to Shared with me, and save: the mount restarts and
    shows shared files.
15. A Google Doc in the mount double-clicks open in the browser. Edit the connection, set
    Google Docs to Office files and save: the mount restarts and the Doc shows as `.docx`.
    Then set it to Hide them: the Docs disappear from the folder and other files stay. Set
    it back to Browser links.
16. Remove the connection: `/etc/rclone/<name>.conf` and
    `~/.config/saddle-up/remotes/<name>.conf` are both gone.

New in the later round (untested on real systems):

17. On the laptop, the blue banner → **Move them in…**: `fileserver` appears with its mounts, they
    still open in Dolphin, and `/etc/rclone/rclone.conf` is gone.
18. **Test** on each connection: every mount shows ✓. The header shows storage used/free.
19. **Edit mount…** → change the cache to 5G, apply: the Options column says `cache 5G`.
20. An SMB or WebDAV connection (if you have one): browse, mount, open a file.
21. **More → Export** on the desktop, **Import** on the laptop (pick a connection the laptop doesn't
    have): it opens prefilled, sets up, and lists the mounts to apply.
22. **More → Let Flatpak apps use the mounts**, restart a Flatpak app, open a file in
    `/var/mnt`.
23. In Konsole: `saddle-up-cli list`, then `saddle-up-cli` (menus) → `t` (test).
24. Rerun `scripts/installer-rclone-sftp-mount.sh` for a connection: the app still
    reads it with no Unlock banner.
25. An encrypted mount of the NAS backups folder on Google Drive: **Check** shows real
    names, the mount opens read-only with real names and contents.
26. Edit the `/var/mnt/gdrive` mount, tick **Hide folders in it that have their own
    encrypted mount**, apply: `Backups/nas` disappears from `/var/mnt/gdrive`, the rest
    of `Backups` stays.
27. On the desktop (NFS script installed): the blue banner lists the NFS shares; **Move them
    in…** → name `nas`; all shares show, `/var/mnt/photos` etc. still open, `ls
    /etc/NetworkManager/dispatcher.d` has `99-rclone-nas` and no `99-nfs-automount`;
    after a reboot the shares mount when opened. **Test** shows each share.
28. Unplug or stop the NFS link (or the NAS): within a few seconds the shares unmount and
    Dolphin doesn't freeze; plug back in and they mount again.
29. Rename `nfs` to another name with **Edit**: one password prompt, the shares stay
    mounted and keep working, `ls /etc/rclone` shows only the new name's files.
30. Select an NFS mount → **Clone mount…**: the dialog opens in its parent folder with the
    same options; pick another folder, apply: it mounts like the original.
31. **More → Backups…**: pick a folder, keep 3, **Back up now**: a
    `saddle-up-backup-<computer>-….json` appears (readable by others, no keys in it), and
    the window shows it as the last backup. `systemctl list-timers saddle-up-backup.timer`
    shows the next run.
32. Tick **Include secrets**: the warning shows; **Save** asks to confirm, then for a
    passcode twice. **Back up now**: the new file is `-rw-------` and owned by you, and
    `grep -c BEGIN.OPENSSH <file>` finds no key in it. Four more backups: only the newest 3
    of this computer's are left.
33. Make a throwaway SSH connection with one mount, back up with secrets, remove the
    connection (keep its key on the remote), then **Restore from backup…** that file: a
    wrong passcode is refused, the right one restores the connection with the same key
    and its mount works, with no password asked for the remote.

`--demo` opens the window with sample data and changes nothing:

```bash
saddle-up --demo
```

## Uninstall

Package install: `sudo dnf remove saddle-up saddle-up-cli` (on Atomic,
`sudo rpm-ostree uninstall saddle-up saddle-up-cli`). Source install:

```bash
sudo bash uninstall.sh
```

Either way this removes the app only. Existing mounts keep working. Remove connections in the app
first if you want those gone too.

## How it works

- `saddleup/gui/`: the window (PySide6). It runs as you, and browses remote folders and
  installs keys over your own SSH access.
- `saddleup/helper.py`, run through `pkexec` as `saddle-up-helper`: the only part that runs as root.
  It writes `/etc/rclone`, the systemd units and the NetworkManager dispatcher scripts, and
  checks every input itself.
- `saddleup/common.py`: the file formats, validation and the storage types
  (`STORAGE_TYPES`: each type is a list of fields), shared by both.
- `saddleup/cli.py` (`saddle-up-cli`): the terminal version, using the same backend.

Files per connection match the terminal installer: `/etc/rclone/<name>.conf`,
`id_ed25519_<name>`, `known_hosts_<name>`, `<name>.mounts`, `/var/cache/rclone-<name>`,
`/etc/NetworkManager/dispatcher.d/99-rclone-<name>`, and systemd units named after each
mount folder. Every other type has `<name>.conf` (root-only, holds the password or
sign-in) and a public `<name>.info` instead of the key and known_hosts files.
`<name>.mounts` has one line per mount: local folder, remote folder, read-only, refresh,
cache size, encryption, hide encrypted, idle minutes, disabled (tab-separated; the last four only
when set).

## Development

**Icon:** `icons/source/saddle-up-horseshoe.webp` is the artwork. `icons/make_icons.py` cuts
the badge out of its white background and writes `icons/hicolor/<N>x<N>/apps/saddle-up.png`
(zooming in a little at 32 px and below so the S stays visible). Rerun it after changing
the artwork:
`QT_QPA_PLATFORM=offscreen .venv/bin/python icons/make_icons.py`


```bash
python3 -m unittest discover -s tests
```

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python tests/smoke_gui.py
```

The unit tests run without root, using stand-in `systemctl`, `ssh`, `rclone` and
`findmnt` commands. The smoke test opens every window with sample data and saves the
screenshots in `docs/screenshots/`.

## License

BSD 3-Clause; see [LICENSE](LICENSE). The icon was generated with Google Gemini.
