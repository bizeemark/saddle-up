# Making your own Google client ID for Saddle Up

Saddle Up signs in to Google Drive with a client ID and secret that belong to you. rclone's
shared client ID is being retired during 2026, and it was slow anyway because everyone
shares it. Making your own takes about 10 minutes and is free.

If you already have a Google Cloud project (for example one made for TrueNAS Cloud Sync),
you can reuse it and just add a new **Desktop app** client for Saddle Up (steps 6 and 7).
A client made for TrueNAS is often a "Web application" type, which won't work here.

## Steps

1. Open <https://console.cloud.google.com/> and sign in with the Google account whose
   Drive you want to mount.
2. **Pick a project:** use the project selector at the top. Choose your existing one, or
   **New project** (name it e.g. `Saddle Up`).
3. **Turn on the Drive API:** go to **APIs & Services → Library**, search for
   **Google Drive API**, open it and click **Enable**. If it says **Manage**, it's
   already on.
4. **Set up the consent screen** (skip if your project already has one): go to
   **Google Auth Platform** (it's called **OAuth consent screen** in older menus) and
   click **Get started**.
   - App name: `Saddle Up`. Support email: your address.
   - Audience: **External**.
   - Contact email: your address. Agree and click **Create**.
5. **Add the Drive permission:** under **Data Access**, click **Add or remove scopes** and
   tick `.../auth/drive` (See, edit, create and delete all of your Google Drive files).
   Click **Update**, then **Save**.
6. **Make the client:** under **Clients**, click **Create client**.
   - Application type: **Desktop app**.
   - Name: `Saddle Up on my laptop` (or similar). Click **Create**.
7. **Copy the Client ID and Client secret** from the window that opens (the secret starts
   with `GOCSPX-`). You can see them again later under **Clients**.
8. **Publish the app**, so the sign-in doesn't expire after 7 days: under **Audience**,
   click **Publish app** and confirm. If the project was already published (for TrueNAS, say),
   there's nothing to do. You don't need Google's verification for personal use.

## In Saddle Up

1. **New connection → Google Drive.** Name it, for example `gdrive`.
2. Paste the **Client ID** and **Client secret**.
3. Click **Sign in with Google**. Your browser opens. Pick your account.
   - Google warns **"Google hasn't verified this app"**. That's expected, because the app
     is your own. Click **Advanced → Go to Saddle Up (unsafe)**, then **Continue**.
   - When the browser says *Success*, go back to Saddle Up.
4. Choose what to show: **My Drive**, **Shared with me**, or one of your shared drives.
5. Click **Set up**, then add mounts as usual.

## Good to know

- **Where the sign-in is kept:** as a root-only file for the mounts
  (`/etc/rclone/<name>.conf`), plus a private copy in your home folder
  (`~/.config/saddle-up/drive/<name>.conf`) that the app uses for browsing.
- **Removing access:** removing the connection in Saddle Up deletes both copies. To also
  revoke it on Google's side, go to <https://myaccount.google.com/connections>.
- **Google Docs, Sheets and Slides** appear as `.docx`, `.xlsx` and `.pptx` copies. You
  can open them, but edits don't go back into the Google document. Ordinary files (3MF,
  STL, PDF and so on) work normally.
- **"Sign-in expired" after a week:** the app is still in Testing. Do step 8 and sign in
  again (Edit → Sign in with Google).
