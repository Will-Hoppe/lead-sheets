# Lead Sheets

Your own sheet-music app: read, edit, play, loop and organize music on your computer, phone and tablet, and share songs with friends.

Everything runs on your computer. Your songs, password and AI plan are yours. Songs you send travel inside the link itself, so nobody else keeps a copy.

## Install

On a Mac with macOS 13 or newer (or on Linux), open **Terminal**, paste this and press Return:

```sh
curl -fsSL https://raw.githubusercontent.com/Will-Hoppe/lead-sheets/main/install.sh | sh
```

Nothing else is needed first: no GitHub account and no developer tools. If it says it could not reach or resolve an address, check the internet connection, turn off any VPN, and paste it again. That is always safe.

It asks which AI plan you have (Claude, ChatGPT or neither). If you pick one, it downloads that company's own program when it is missing, and you sign in to your account in the browser. Claude needs a paid plan. Without AI you can still read, write, play, organize and send music. Then a page opens where you choose your name and password. After that it starts with your computer. Windows is not supported yet.

If your Mac asks whether to allow incoming connections, choose **Allow**. That is what lets your phone reach it.

## On your phone or tablet

Your songs can live on your phone too, so you can play and edit them anywhere, also without a connection.

1. On the computer, open the gear and choose **Connect a phone or tablet**. Point the phone's camera at the code and open the page.
2. In Safari, tap Share, then **Add to Home Screen**. Open Lead Sheets from there.
3. In that app, tap the gear, choose **Scan the code**, and point it at the computer again.

When both are on the same Wi-Fi and the computer is on, they sync by themselves while the app is open. They talk to each other directly; there is no server in between. If you changed the same song on both, you keep both versions.

You can ask for new songs from the phone. The request goes to your computer, which makes the lead sheet and sends it back. Away from home the request waits on the phone until both are on the same Wi-Fi with the app open. Other AI editing happens on the computer.

The phone keeps songs only as long as the app stays on it. Syncing puts them on your computer too. Without a computer, use **Save a backup** under the gear now and then.

## Get music in

- **PDF or photo:** the upload button. With an AI plan connected, open it and choose "Create editable copy" to turn it into real notation.
- **From scratch:** the + button.
- **Just by name:** tap **+** and write which songs you want, one or many. Your computer finds each recording, listens to it twice and writes the lead sheet, one song after another, and the list shows how far each one is. With Claude or ChatGPT connected you can also describe the songs, and each one is checked against online sources. This needs a Mac with an Apple chip (M1 or newer) and macOS 14 or newer; the app offers the one download it needs, about 1 GB.
- **A song somebody sent you:** the upload button takes `.leadsheet` files.

## Send songs

Open the ⋯ menu on a song and choose **Send to someone**. You get a link to text or email. When the other person taps it, the song opens and is saved in their library as their own copy. What either of you changes afterwards stays with you; send it again if they should have the new one.

The song is inside the link, so the link is long and keeps working. Send it on its own, all of it, and only to people who should have the song. PDFs, photos and very long songs do not fit; the same menu sends those as a file, which the other person adds with the upload button.

On an iPhone or iPad a tapped link opens in the browser. Press **Copy the song** on that page, open Lead Sheets from the Home Screen and tap the paste button at the top of Lead Sheets.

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
