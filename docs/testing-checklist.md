# Testing checklist

Things the automated tests can't cover, to check by hand on a real computer. Written for
Fedora with KDE Plasma; the names of connections and folders are examples.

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

Other features:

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
28. Unplug the NFS link: within a few seconds the shares unmount and Dolphin doesn't freeze;
    plug back in and they mount again. Then shut down the NAS itself: the same within about
    20 seconds, the app shows Off, and they mount again once it's back. `journalctl -u
    saddle-up-nfs-<name>` shows both. Same for the computer behind an SSH and an SMB mount.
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
34. On Plasma, with a mount inside an indexed folder: right-click the mount and tick **Keep out
    of KDE's file search**. No password is asked, Options says "not in file search", System
    Settings → File Search lists the folder as not indexed, and `balooctl6 status <a file in
    it>` says it isn't indexed. Untick: the folder is off the list again. The same for a whole
    connection from the list on the left, then add a mount to it: that one is left out too.
    The boxes in **Edit mount…** and the connection's **Edit** show the same, and saving the
    connection with only that box changed asks for no password.
