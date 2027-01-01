# Rangvo

**The all-in-one offline toolkit for Windows: PDFs and scans, photos for forms, downloads, videos and books, in one free app.**

Made for students, offices and everyday Windows users. Rangvo runs on your own PC: no account, no subscription, no adverts, no
watermark, and your files stay with you.

### [⬇ Download the setup file](https://github.com/rangvo/rangvo/releases/download/v0.9.1-preview/Rangvo-0.9.1-preview-setup.exe)

Windows 10 / 11, 64 bit · free and open source (AGPL-3.0) · [all versions and the zip](https://github.com/rangvo/rangvo/releases) · [what Windows asks at the first start](#install)

> **Preview.** Rangvo is young: it is good for trying out, and not yet for the only copy of something important. Keep your original
> file, and look at the result before you hand it in. If something goes wrong, please [tell us](https://github.com/rangvo/rangvo/issues).

| Change a word in a scanned page | Make a photo fit a form |
|---|---|
| <img src="screenshots/edit_scan.gif" width="460" alt="A word in a scanned letter is changed and keeps the look of the print"> | <img src="screenshots/photo_form.gif" width="300" alt="A large photo becomes 3.5 by 4.5 cm and smaller than 50 KB"> |

## What people use it for

- **Make pictures the size a form asks for** ("not bigger than 50 KB", "3.5 × 4.5 cm")
- **Correct the text of your own scanned page or PDF**, in English, Hindi or Bengali, so that it still looks like the page
- **Clean up a scan**: straighten it, move its parts, take away marks, and keep clean paper behind them
- **Turn a photo of a table into a real table**, and a PDF into a Word file
- **Download** videos, files, playlists and torrents, and find free, legal books and papers
- **Fix a video in one click**, or cut it on a multi-track timeline with captions
- **Read** books, PDFs and comics, or have them read aloud

## Show only the tools you need

Rangvo has many tools, but you don't have to look at all of them. Choose them when you install, or any time later in
**Settings → Features & engines**. The pages you don't tick leave the menu.

<img src="screenshots/choose_tools.png" width="820" alt="Rangvo's menu with everything, with Reader and PDF, with Media, and with a choice of one's own">

| Start from | Pages in the menu |
|---|---|
| **Everything** | all eight |
| **Reader & PDF** | PDF Tools, Library & Reader |
| **Media** or **Creator** | Downloads, Link Grabber, Find Files, Video & Audio, Images, Player |
| **Your own choice** | tick Downloader, Player, Reader, PDF Tools, Converter and Video editor as you like |

- A hidden tool is not lost: tick it again and its page comes back, with everything you made.
- It still works when a file needs it. A song opens in the Player even if the Player is not in your menu.
- **What it does not do:** it doesn't make the download or the space on your disk smaller. Every tool comes with the program.

## What is in it

| Page | What you can do | Works offline |
|---|---|---|
| **Downloads** | Files, videos, playlists, torrents; pause and resume, queues, scheduler, speed limits. Repairs itself when a website has changed | needs the internet |
| **Link Grabber** | Collect links from a page, a website, a playlist or copied text; *Take exactly this* – point at one thing in your browser | needs the internet |
| **Find Files** | Search open libraries and public-domain collections in many languages; choose your own sources | needs the internet |
| **Video & Audio** | *Quick edit*: one-click fixes. *Editor*: tracks, captions that follow the speech, colour page, sound mix, transitions, proxies. *Convert*: many files at once, compress, trim, merge, GIF, burn in subtitles | yes |
| **Images** | Convert, resize, crop, watermark, adjust many at once; *Enhance* for old, small or blurred photos | yes ¹ |
| **PDF Tools** | See the list below | yes ¹ |
| **Player** | Video, music, DVDs, streams and TV lists; continue watching, two subtitles, subtitles from the speech, chapters, equaliser, casting | yes ¹ |
| **Library & Reader** | PDF, EPUB, comics, Word and more: highlight, notes, dictionary, read aloud, a shelf with reading goals | yes ¹ |
| **Copy text from the screen** | **Ctrl + Alt + T** anywhere in Windows, drag a box, the text is copied | yes ¹ |

¹ *Some extras are fetched once when you first want them (a language for reading scans, a voice, an enhancement model) and work
offline from then on.*

### PDF Tools

- **Edit**: text in its own font, size and colour; text **on a scan** in the look of the print; pictures, drawings, stamps and seals as
  objects you can move, turn, copy or delete; find and replace; spelling as you type; crop the page
- **Pages**: reorder, merge, split, rotate, extract, number, headers and footers, Bates numbers, booklets
- **Read scans (OCR)**: printed English, Hindi, Bengali and more; make a scan searchable
- **Convert**: to and from Word, Excel, PowerPoint, pictures, HTML; PDF/A
- **Fill, comment, sign**: forms, comments, drawn and digital signatures
- **Protect**: password, redact (the words are really gone), compare two versions, compress
- **Scan** from your scanner and straighten, clean and crop what you scanned

Three looks (Clean, Dark, Paper), keyboard shortcuts for everything – `Ctrl + 1` … `Ctrl + 8` open the pages in the menu's order,
`Ctrl + K` finds any tool – and a layout that fits a 1366 × 768 screen.

## How it looks

These are pictures of the app itself, with made-up files.

| | |
|---|---|
| ![Changing a line of a scanned letter in Rangvo's PDF editor](screenshots/pdf_edit.png) **Change the text of a scan.** The words you don't touch keep their own print. | ![Rangvo's video editor with three clips and a sound track](screenshots/editor.png) **Video editor** with several tracks, colour, sound and captions. |
| ![Rangvo's download list with speed and time left](screenshots/downloads.png) **Downloads** from websites, files and torrents, in one list. | ![An e-book open as a double page in Rangvo's reader](screenshots/reader.png) **Reader and library** for PDFs, e-books and comics. |
| ![Enhancing a photographed letter in Rangvo](screenshots/enhance.png) **Enhance** old, small or blurred pictures on your own PC. | ![Quick edit: a finished video in a few clicks](screenshots/quick.png) **Quick edit:** a finished video in a few clicks. |

## Install

1. Download the **[setup file](https://github.com/rangvo/rangvo/releases/download/v0.9.1-preview/Rangvo-0.9.1-preview-setup.exe)** (about 370 MB) and open it. It needs no
   administrator rights and is removed again like any other program (Windows Settings → Apps).
2. Windows may say *"Windows protected your PC"*. It says this about new programs that are not code-signed, and Rangvo isn't signed yet.
   Click *More info* → *Run anyway* only if the file came from this page.
3. Start **Rangvo** from the Start menu.

**Without installing:** take the file that ends in **`-windows.zip`** from [Releases](https://github.com/rangvo/rangvo/releases) (about 500 MB), unzip the **whole** file
(right-click → *Extract All*) and start `Rangvo.exe` in the `Rangvo` folder. It doesn't work without the files beside it.

*For the careful:* the SHA-256 of both files is in the release notes.

**What your PC needs:** Windows 10 or 11 (64 bit), 8 GB of memory is a good size, and about 2 GB of free disk space. No
graphics card is needed; one makes video quicker.

## Update

Settings → Updates & health → **Check for a new Rangvo** → **Update**. Only what has changed is downloaded. Every file is checked with a
signature, and if a new version doesn't start, the old one comes back by itself. Rangvo never looks for updates without you.
*(The very first version, 0.9 of 9 December 2026, can't do this yet: download the newest one by hand once.)*

## Privacy

There is no account, no telemetry and no server of ours. Rangvo connects to the internet only for what you ask it to do. Everything it can
contact is listed in [PRIVACY.md](PRIVACY.md).

## What Rangvo does not have yet, and who has it

We would rather tell you now than let you find out later.

| Not in Rangvo | Where you find it |
|---|---|
| Versions for Mac, Linux or phones | [VLC](https://www.videolan.org/), [Free Download Manager](https://www.freedownloadmanager.org/), [calibre](https://calibre-ebook.com/), [Stirling PDF](https://www.stirling.com/), [Kdenlive](https://kdenlive.org/) run on several systems |
| A chat that answers questions about any PDF and edits it by request | [Adobe Acrobat](https://www.adobe.com/acrobat.html), [Foxit PDF Editor](https://www.foxit.com/), [PDFgear](https://www.pdfgear.com/) |
| Sending a document to others for signature and following it | [Adobe Acrobat](https://www.adobe.com/acrobat.html) |
| PDF tools on your own server for a team | [Stirling PDF](https://www.stirling.com/) |
| Plug-ins for file hosters with waiting times and captchas | [JDownloader](https://jdownloader.org/) |
| Sending books to an e-reader over the cable, news as an e-book | [calibre](https://calibre-ebook.com/) |
| Node-based effects, film-grade colour tools, working as a team on one film | [DaVinci Resolve](https://www.blackmagicdesign.com/products/davinciresolve) |
| Ready-made templates, stickers and music | [CapCut](https://www.capcut.com/) |
| 3D and 360° video | [PotPlayer](https://potplayer.daum.net/) |
| Hundreds of rare picture formats | [XnConvert](https://www.xnview.com/en/xnconvert/) |
| Dolby Vision and HDR10+ kept when converting | [HandBrake](https://handbrake.fr/) |

*Looked up in December 2026. If something here is no longer right, please open an issue.*

## Known problems

- Handwriting, and blurred Hindi or Bengali print, can be read wrongly. Look at what was read before you rely on it.
- The first start on a slow disk can take a while.
- The download is big, because every engine is inside.

## Run it from the source

1. Install **Python 3.13** from [python.org](https://www.python.org/downloads/) and tick **"Add python.exe to PATH"**.
2. Double-click **`setup.bat`** once. It installs the tested package versions from `constraints.txt` and downloads FFmpeg and the mpv player
   engine into `bin\` (they are not stored in this repository).
3. Double-click **`run.bat`**. To update, fetch the new source (`git pull`) and run `setup.bat` again.

Tests: `run_tests.bat` (close Rangvo first). A few need files that are not in this repository and are skipped without them.

## Questions

**Is Rangvo really free?** Yes. No paid version, no trial, no watermark, no adverts.
**Does it send my files anywhere?** No. PDFs, scans, photos and videos are worked on inside your PC.
**Can it edit a scanned PDF?** Yes: open it in PDF Tools → Edit, make the text editable and type.
**Does it work without internet?** Everything except downloading, searching and streaming.
**Which languages can it read from a scan?** English, Hindi and Bengali are looked after most; many others can be added.

## Use it responsibly

Rangvo is a tool. Change only documents that are yours to change; never use it to alter a certificate, an official paper or somebody
else's signature. Download, record and convert only what you have the right to: content that is yours, freely licensed, in the public
domain, or that the owner allows you to save. Respect each website's terms of use and the copyright laws of your country.

## Licence

Copyright © 2026–2027 Tanmoy Khatua.

Rangvo is free software under the **GNU Affero General Public License, version 3 or (at your option) any later version**. See
[LICENSE](LICENSE) and [NOTICE](NOTICE). You may use, study, change and share it; copies and changed versions must stay under the same
licence and come with their source code.

Rangvo is built with many excellent free projects, including Qt / PySide6, PyMuPDF, FFmpeg, mpv, yt-dlp, libtorrent, OpenCV and Pillow.
Their licences are in the [`legal`](legal) folder and in the app under **About → Licences**. All product names mentioned in this project
belong to their owners.

## Reporting problems

Use [GitHub Issues](https://github.com/rangvo/rangvo/issues): what you did, what you expected, what happened, and your version (**About**).
For a security problem, see [SECURITY.md](SECURITY.md).
