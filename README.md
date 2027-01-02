# Saddle Up

**Network drives that show up as ordinary folders**, on KDE Plasma and GNOME, for Fedora,
Debian, Ubuntu and FreeBSD.

Pick a folder on another computer, a NAS or a cloud account, choose where it should appear,
and Saddle Up keeps it mounted for you. There's a terminal version too, `saddle-up-cli`.

![Main window](docs/screenshots/main-window.png)

**[Install](#install)** · **[Getting started](#getting-started)** · **[Guide](docs/guide.md)**

## What it connects to

- **Computers and NAS:** SSH / SFTP, NFS, SMB (Windows shares), WebDAV and Nextcloud
- **Cloud storage:** Google Drive, OneDrive, Dropbox, S3-compatible storage, Backblaze B2

## Features

- **Browse and pick** remote folders; no config files to write.
- **See what's happening:** live status, logs and a connection test for every mount.
- **Copes with lost connections:** mounts let go when a server or network disappears, so
  your file manager doesn't stay frozen, and come back by themselves.
- **Your choice per mount:** read-only, cache size, mount at startup, unmount when idle,
  kept out of KDE's file search.
- **Encrypted folders:** open rclone-encrypted folders, such as TrueNAS Cloud Sync backups.
- **Backups:** save your setup on a schedule, with passwords and keys locked by a passcode.
- **Easy to move:** export your connections and import them on another computer.

The [guide](docs/guide.md) explains each one. Some options depend on the system.

## Install

Each of these installs the desktop app and `saddle-up-cli`.

<a name="install-from-copr-fedora-updates-through-discover"></a>

### Fedora

```bash
sudo dnf copr enable bizeemark/saddle-up
```

```bash
sudo dnf install saddle-up
```

Updates arrive through Discover, GNOME Software or `dnf`.

### Atomic Fedora (Kinoite, Silverblue)

```bash
sudo curl -fLo /etc/yum.repos.d/saddle-up.repo "https://copr.fedorainfracloud.org/coprs/bizeemark/saddle-up/repo/fedora-$(rpm -E %fedora)/bizeemark-saddle-up-fedora-$(rpm -E %fedora).repo"
```

```bash
sudo rpm-ostree install --apply-live saddle-up
```

Updates arrive with the system updates.

### Debian and Ubuntu

Needs Debian 13 or Ubuntu 26.04, or newer. Older releases get only the
[terminal version](#other-ways).

1. Install git. On Debian, your account must be allowed to use `sudo` (if it isn't, run
   `/usr/sbin/adduser yourname sudo` as root, then restart).

   ```bash
   sudo apt install git
   ```

2. Download Saddle Up and keep the folder:

   ```bash
   git clone https://github.com/bizeemark/saddle-up.git ~/saddle-up
   ```

3. Install it:

   ```bash
   cd ~/saddle-up && sudo bash install.sh
   ```

To update later:

```bash
cd ~/saddle-up && git pull && sudo bash install.sh
```

The installer also replaces Debian's and Ubuntu's old rclone with the current one from
[rclone.org](https://rclone.org), because theirs can freeze SSH mounts. NFS shares need
`sudo apt install nfs-common` too.

### FreeBSD

Works with KDE Plasma and GNOME.

1. As root, install the tools the installer needs. Your account must
   be allowed to use `sudo` (if it isn't, `visudo` and add `yourname ALL=(ALL:ALL) ALL`).

   ```bash
   pkg install -y git bash sudo
   ```

2. As yourself, download Saddle Up and keep the folder:

   ```bash
   git clone https://github.com/bizeemark/saddle-up.git ~/saddle-up
   ```

3. Install it:

   ```bash
   cd ~/saddle-up && sudo bash install.sh
   ```

To update later:

```bash
cd ~/saddle-up && git pull && sudo bash install.sh
```

<a name="other-ways"></a>

<details>
<summary><b>Other ways to install</b>: without a desktop, or from source on Fedora</summary>

**Without a desktop** (just `saddle-up-cli`): on Fedora, install the package `saddle-up-cli`
instead of `saddle-up`. On Debian, Ubuntu and FreeBSD, add `--cli-only` after `install.sh`,
for updates too.

**From source on Fedora:** follow steps 2 and 3 for FreeBSD. The installer won't run while
the package is installed. To switch from source to the package, run
`sudo bash uninstall.sh` in the folder first; your connections and mounts stay.

Other Linux distributions haven't been tried.

</details>

## Getting started

1. Open **Saddle Up!** from the app menu.
2. Click **New connection**, choose the type and fill in the address or sign in.
3. Click **Add mount…**, pick a remote folder and where it should appear.
4. Click **Apply changes**. Your folder is ready to open in the file manager.

Google Drive needs a [client ID of your own](docs/google-client-id.md) first (about 10
minutes). To look around without changing anything, run `saddle-up --demo`.

## Uninstall

Your mounts keep working without Saddle Up. To remove them too, remove the connections in
the app first. Scheduled backups stop, but the backups you have are kept.

**Fedora** (`--no-autoremove` keeps rclone, which the mounts use):

```bash
sudo dnf remove --no-autoremove saddle-up saddle-up-cli
```

**Atomic Fedora:**

```bash
sudo rpm-ostree uninstall saddle-up --install rclone
```

**Debian, Ubuntu, FreeBSD, or from source:**

```bash
cd ~/saddle-up && sudo bash uninstall.sh
```

If you install it again, open **More → Backups…** and click **Save** to restart scheduled
backups.

## More

- [Guide](docs/guide.md): every feature in detail
- [How it works, and development](docs/development.md)
- License: BSD 3-Clause, see [LICENSE](LICENSE). Mounts use [rclone](https://rclone.org), or
  the system's own client for NFS. The icon was generated with Google Gemini.
