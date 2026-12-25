# Lead Sheets

Your own sheet-music app: read, edit, play, loop and organize music on your computer, phone and tablet, and share songs with friends.

Everything runs on your computer. Your songs, password and AI plan are yours. Only songs you send as links pass through the maker's server, locked so that it cannot read them.

## Install

On a Mac with macOS 13 or newer (or on Linux), open **Terminal**, paste this and press Return:

```sh
curl -fsSL https://raw.githubusercontent.com/Will-Hoppe/lead-sheets/main/install.sh | sh
```

Nothing else is needed first: no GitHub account and no developer tools. If it says it could not reach or resolve an address, check the internet connection, turn off any VPN, and paste it again. That is always safe.

It asks which AI plan you have (Claude, ChatGPT or neither). If you pick one, it downloads that company's own program when it is missing, and you sign in to your account in the browser. Claude needs a paid plan. Without AI you can still read, write, play, organize and send music. Then a page opens where you choose your name and password. After that it starts with your computer. Windows is not supported yet.

If your Mac asks whether to allow incoming connections, choose **Allow**. That is what lets your phone reach it.

## On your phone or tablet

On the same Wi-Fi, open the address shown under the gear in the app and sign in. In Safari, use Share, then Add to Home Screen. Your computer has to be on.

## Get music in

- **PDF or photo:** the upload button. With an AI plan connected, open it and choose "Create editable copy" to turn it into real notation.
- **From scratch:** the + button.
- **From a recording:** on a Mac with an Apple chip (M1 or newer) and macOS 14 or newer, run `lead-sheets add-songs-setup` once. It checks your Mac first, then downloads about 1 GB. Afterwards ask Claude Code or Codex on that Mac for a song by name.
- **A song somebody sent you:** the upload button takes `.leadsheet` files.

## Send songs

Open the ⋯ menu on a song and choose **Send to someone**. You get a link to text or email. When the other person taps it, the song opens and is saved in their library as their own copy. What either of you changes afterwards stays with you; send it again if they should have the new one.

A link works for 30 days. The song is locked before it leaves your computer, and only the link can unlock it, so send links only to people who should have the song. If links are not working, the same menu can send the song as a file, which the other person adds with the upload button.

On a phone or tablet, open the app once in the browser and sign in before tapping your first link. Links open while you are on the same Wi-Fi as your computer; away from home, tap the link again when you are back.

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
