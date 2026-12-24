# Lead Sheets

Your own sheet-music app: read, edit, play, loop and organize music on your computer, phone and tablet, and share songs with friends.

Everything runs on your computer. Your songs, password and AI plan are yours, and nothing goes through anybody else's server.

## Install

On a Mac (or Linux), open **Terminal**, paste this and press Return:

```sh
curl -fsSL https://raw.githubusercontent.com/Will-Hoppe/lead-sheets/main/install.sh | sh
```

It asks which AI plan you have (Claude, ChatGPT or neither), then opens a page where you choose your name and password. After that it starts with your computer. Windows is not supported yet.

If your Mac asks whether to allow incoming connections, choose **Allow**. That is what lets your phone reach it.

## On your phone or tablet

On the same Wi-Fi, open the address shown under the gear in the app and sign in. In Safari, use Share, then Add to Home Screen. Your computer has to be on.

## Get music in

- **PDF or photo:** the upload button. With an AI plan connected, open it and choose "Create editable copy" to turn it into real notation.
- **From scratch:** the + button.
- **A song somebody sent you:** the upload button takes `.leadsheet` files.

## Share songs

**Everybody gets it.** One of you makes a folder in iCloud Drive, Dropbox or Google Drive and invites the others. Each of you picks that folder under the gear, in "Share songs with others". From then on, any song you move into the **Shared** folder in your library shows up for everyone, and so do your later edits. If someone changes their own copy, theirs is left alone.

**Just one person.** Open the ⋯ menu on a song and choose "Send to someone".

## Updates

A dot on the gear means there is a new version. Press **Update now**. Your songs are backed up first, and if the new version does not start, the app goes back by itself.

## If something goes wrong

Run these in a new Terminal window:

| Command | What it does |
| --- | --- |
| `lead-sheets open` | opens the app |
| `lead-sheets reset-password` | lets you choose a new password; songs stay |
| `lead-sheets connect claude` or `connect chatgpt` | connects your AI plan |
| `lead-sheets update` | installs the newest version |
| `lead-sheets backup` | copies all your songs to a dated folder |
| `lead-sheets status` | shows the version and what is connected |
| `lead-sheets uninstall` | stops the app; songs stay in `~/.lead-sheets/data` |

Running the install command again repairs the app and keeps your songs.

The app is reachable by anyone on your Wi-Fi who has the password, over an ordinary unencrypted connection. Use a password you don't use elsewhere, and don't open it to the internet.
