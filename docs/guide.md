# Saddle Up guide

How each feature works, in detail. To install Saddle Up, see the [README](../README.md#install).

- **Connections and mounts:** [SSH connections and mounts](#ssh-connections-and-mounts) · [SMB, WebDAV and cloud storage](#smb-webdav-and-cloud-storage) · [Google Drive](#google-drive) · [NFS shares](#nfs-shares) · [Encrypted folders](#encrypted-folders)
- **Managing mounts:** [Startup and idle](#startup-and-idle) · [KDE's file search](#kdes-file-search) · [Disabling a mount or a connection](#disabling-a-mount-or-a-connection) · [Cloning a mount](#cloning-a-mount) · [Renaming a connection](#renaming-a-connection) · [Default folder for new mounts](#default-folder-for-new-mounts)
- **Backups and moving computers:** [Backups](#backups) · [Copying connections to another computer](#copying-connections-to-another-computer)
- **Everything else:** [Terminal version](#terminal-version) · [Flatpak apps](#flatpak-apps) · [KDE Plasma and GNOME](#kde-plasma-and-gnome) · ["Settings are readable by root only"](#settings-are-readable-by-root-only) · [Help in the app](#help-in-the-app)

## Connections and mounts

### SSH connections and mounts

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

### When a server disappears on Linux

SSH, SMB and NFS connections each have a small service (`saddle-up-ssh-<name>.service`, or
`-smb-` / `-nfs-`) that checks every 5 seconds that the server is still there: with a ping, or
for NFS on port 2049. After three misses in a row (about 20 to 30 seconds) the folders are
unmounted by force, so file managers don't stay frozen, and mounted again when the server is
back. Losing this computer's own network does the same at once.

- **Servers that don't answer pings** (Windows doesn't by default) are asked on their own port
  instead, every 15 seconds for SMB. For SSH it's a quick login once a minute, and only while
  something is mounted, so it can take a minute or two to notice.
- **Files being written:** over SSH and SMB, files not uploaded yet stay in rclone's cache and
  are sent when the server is back. Over NFS, a program in the middle of writing usually waits
  and carries on. Either way, a file being written at that moment can be cut short.
- **Cloud storage and WebDAV** mounts notice only changes in this computer's own network.
- **Connections from before this was added** get the service when their mounts are next
  applied: edit the connection and save it unchanged.

### SMB, WebDAV and cloud storage

**New connection** → pick the Type. SMB, WebDAV/Nextcloud, S3 and Backblaze B2 ask for an
address and a user name, password or key; OneDrive and Dropbox open your browser to sign
in (rclone's own app is used unless you give a client ID). The top level of an SMB server
lists its shares, and S3/B2 list buckets. Passwords and sign-ins are kept root-only in
`/etc/rclone/<name>.conf`, plus a copy in `~/.config/saddle-up/remotes/` (yours, 0600) that
the app browses with. When editing, an empty password field keeps the saved one.

### Google Drive

1. Make your own Google client ID first: [Google client ID steps](google-client-id.md)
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
`~/.config/saddle-up/remotes/<name>.conf` (yours, used to browse). Removing the connection
deletes both. Revoke it on Google's side at <https://myaccount.google.com/connections>.

### NFS shares

**New connection → NFS share** mounts NFS exports with the system's own NFS client (no
rclone): give the server address (IPv6 with or without brackets) and the NFS options.
The default is `vers=4.2,hard,timeo=600,retrans=2,nconnect=8,rsize=131072,wsize=131072`
(`proto=tcp6` is added for IPv6 addresses); Saddle Up adds `_netdev`, `ro` and the systemd
parts itself. On Linux, each mount is a plain `.mount` + `.automount` unit (on Atomic Fedora too)
that mounts when opened and stays mounted. **Browse** lists the server's exports
(`showmount`); inside a mounted share it shows the real folders. No cache size, refresh
time or encryption (those are rclone's), and no storage line in the header.

**Choosing NFS options:** **Choose…** next to the options box lists every common option
as a checkbox (with a box for its value where it takes one: version, timeout, retries,
connections, block sizes, cache times…), presets for *Fast, always-on server* and
*Tolerant*, a box for anything else, and the resulting options. Hover over an option or
press its **?** for what it does; **What do these mean?** explains them all.

#### When a server disappears on FreeBSD

Every mount's service checks every 10 seconds that its server is still there. SSH, SMB and
cloud mounts use a ping; a server that doesn't answer pings is asked in another way, once a
minute (for SSH, with a quick login). After three misses in a row the folder is unmounted, so
programs that look in it don't stay frozen, and mounted again when the server is back. Files
rclone hadn't finished uploading stay in its cache and are sent after that.

#### NFS on FreeBSD

Each share is an rc.d service, mounted at startup with FreeBSD's `mount_nfs`. The service
checks every 10 seconds that the server answers on port 2049. After three misses in a row
(about half a minute) it unmounts the share by force, so programs that look in the folder
don't stay frozen, and mounts it again when the server is back. As on Linux, anything
still being written when the server disappears can be lost.

- **Options** are kept in Linux's words, so exports and backups work on both systems, and
  turned into FreeBSD's when mounting (`vers=4.2` becomes `nfsv4,minorversion=2`, `timeo`
  becomes `timeout`). Linux-only ones, such as `lookupcache`, are skipped.
- **File locks** aren't shared with other computers when you use `soft` or NFS version 3.
- **Cloned virtual machines:** NFS version 4 tells computers apart by `/etc/hostid`, so two
  FreeBSD machines with the same one can disturb each other's mounts. To give a clone its
  own, as root: `uuidgen > /etc/hostid`, then restart.

**Moving existing NFS mounts in (Linux):** if this computer already has NFS shares set up as
systemd `.mount` units in `/etc/systemd/system`, a blue banner offers **Move them in…**. That
makes one NFS connection per server, with the same folders and read-only settings and the
most common options. Nothing of theirs is touched until then. In a terminal:
`saddle-up-cli adopt [--nfs-name nas]`.

### Encrypted folders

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

## Managing mounts

### Startup and idle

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

### KDE's file search

On Plasma, KDE's file search (Baloo) reads every file in your home folder, and in any folder
you added in System Settings, to index it. It leaves out the network shares it recognizes,
but rclone's mounts don't look like those, so a mount inside an indexed folder is read over
the network from end to end. To keep it out:

- **One mount:** right-click it and tick **Keep out of KDE's file search**.
- **A whole connection:** right-click it in the list on the left and tick **Keep all out of
  KDE's file search**. Mounts you add to it later are kept out too.

The same boxes are in **Edit mount…**, **Add mount…** and the connection's **Edit**. There the
connection's box is half ticked when only some of its mounts are kept out; saving it like that
changes nothing.

It works at once: no password, no Apply changes, and nothing is unmounted. Anything already
indexed there is dropped. The Options column says "not in file search". Untick it to let KDE
look there again; folders you left out yourself in System Settings stay left out. It's your
own setting, so other users of the computer choose for themselves, and it isn't part of
backups or exports.

If a mount is somewhere KDE doesn't index, such as `/var/mnt` with KDE's own defaults, Saddle
Up says so. Then something else is keeping the indexer busy (`balooctl6 monitor` shows what
it's reading), but ticking the box does no harm.

In a terminal: `saddle-up-cli file-search nas off`, a mount's folder in place of `nas` for
just that one, or `all` for every connection; `on` lets KDE in again.

### Disabling a mount or a connection

To stop using something for a while without setting it up again later, disable it:

- **One mount:** select it and press **Disable mount** (also in its right-click menu).
- **A whole connection:** select it and press **Disable connection** in the toolbar (also in
  its right-click menu in the list on the left).

Then **Apply changes**. Everything is kept: the key, passwords and sign-ins, encryption
settings and every option. Nothing is mounted, at startup or when the folder is opened,
until you press **Enable mount** (or **Enable connection**) and apply again. Mounts you disabled
one by one stay disabled when their connection is enabled again.

![A disabled connection, before Apply changes](screenshots/disabled.png)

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

### Renaming a connection

In **Edit**, change **Connection name** and save. Its settings files, key, cache, network
script and encrypted-mount settings move to the new name and its mounts are rewritten
in place (same local folders). The SSH key itself doesn't change, so the remote side
needs nothing. If only the name changed, that's all it does (one password prompt);
other changes are saved after. Apply or discard unapplied mount changes first. In a
terminal: `saddle-up-cli rename OLD NEW`, or change the name in `saddle-up-cli edit`.

### Default folder for new mounts

In **Add mount…**, end the local folder with `/` to put the mount inside it: the remote
folder's name is added for you, and changes as you pick another folder.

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

## Backups and moving computers

### Backups

**More → Backups…** saves the configuration on a schedule: pick a folder, how often (every
6 or 12 hours, day, week or month) and how many backups to keep. **Back up now** makes
one at once, and the window shows the last backup (or why it failed). A root timer runs
the backups (`saddle-up-backup.timer`), so they happen without the app and catch up after
the computer was off. FreeBSD uses a cron entry instead, which skips backups that were due
while the computer was off. Each file is named after the computer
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
`vault.data` values to files, then run `gpg --decrypt key.asc | gpg --import` (it asks for
the passcode) and `gpg --decrypt data.asc`. In backups from before December 24, 2026, use
`gpg --import key.asc` for the first step. Backups made before the passcode, with their
secrets unlocked, still restore.

**More → Restore from backup…** picks a backup file. One with secrets restores the ticked
connections exactly (SSH connections reuse their old key, so the remote must still accept
it) and sets their mounts up again, skipping folders already in use. One without secrets
is set up like an import, asking for passwords and sign-ins. In a terminal:
`saddle-up-cli backup show`, `backup set --dir FOLDER --every 1d --keep 10 [--secrets]`,
`backup passcode` (set or change it), `backup now` and `restore FILE` (asks for the
passcode).

### Copying connections to another computer

**More → Export connections…** saves connections and mounts to a file without keys,
passwords or sign-ins. **Import connections…** on the other computer opens each one in the
connection window to check and finish (a new SSH key is made and added; passwords and
sign-ins are asked for again), then lists its mounts for you to apply.

## Everything else

### Terminal version

`saddle-up-cli` with no arguments shows menus. With a command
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

### Flatpak apps

Flatpak apps can't see `/var/mnt` by default. **More → Let Flatpak apps use the mounts…**
allows it for all your Flatpak apps (`flatpak override --user --filesystem=/var/mnt`, or
your own default folder from Preferences, plus any mount kept elsewhere), and can take it
back. The option only shows when Flatpak is installed, so not on FreeBSD.

### KDE Plasma and GNOME

Saddle Up is a Qt app, made on KDE Plasma, and works the same on GNOME:

- **Plasma:** it fits in like any KDE app, with your Breeze colours, icons and fonts, KDE's
  file dialogs, and `ksshaskpass` for SSH password prompts (the package brings it along
  on Plasma; it can keep the password in KWallet).
- **GNOME:** it uses GNOME's file picker (through xdg-desktop-portal), finds its icons in
  GNOME's Adwaita theme (the plain ones, drawn in the text colour, so they show in dark
  mode too), and asks for SSH passwords in its own small window, since GNOME has no
  askpass program. It follows GNOME's light or dark setting. It still looks like a Qt app
  rather than a GTK one.
- **Both:** mounting and unmounting ask for your password through the desktop's own polkit
  prompt. On Fedora, Discover or GNOME Software lists the app and offers its updates.

Other desktops should work too (the app's own password window covers SSH), but haven't
been tried. Setting `QT_QPA_PLATFORMTHEME` yourself overrides the GNOME file-picker choice.

### "Settings are readable by root only"

The app keeps the non-secret connection files (`/etc/rclone/*.conf`, `*.mounts`,
`known_hosts_*`) readable by everyone, so it can show them without asking for your
password. Private keys and sign-ins stay root-only. If
something else makes those files root-only, the app shows a yellow bar: click **Unlock** to
fix it.

### Help in the app

Every connection form and the mount dialog have a **What do these mean?** button that
explains each setting; the other types' fields also explain themselves on hover. In the
terminal, type `?` at a prompt.
