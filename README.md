# Rangvo

**An offline, open-source creator studio for Windows. Download, play, read, convert and create, all in one app.**

Rangvo runs on your own PC. It needs no account, no subscription and no server, and your files never leave your
computer unless you send them somewhere yourself.

> **Status: 0.9 Preview.** Rangvo is usable every day, but it is still young. The video **Editor** is marked
> **Beta**: it works, but parts of it are still being finished, so save your projects often. If something goes
> wrong, please [open an issue](https://github.com/rangvo/rangvo/issues).

## What it does

| Area | What you can do |
|---|---|
| **Downloads** | Download files, videos and playlists; pause and resume; queues and a scheduler; torrents |
| **Link Grabber** | Collect links from a page, a whole website, a playlist or copied text, filter them and pick what to download |
| **Find Files** | Search free, legal sources (open libraries, public-domain and open-access collections) and download in one click |
| **Video & Audio** | Quick one-click fixes, a multi-track Editor (Beta), and batch convert, compress, trim, merge and GIF tools |
| **Images** | Convert, resize, crop, watermark and adjust many images at once |
| **PDF Tools** | Edit text and pictures, organise pages, merge, split, compress, convert, scan, OCR, protect, redact and compare |
| **Screen Recorder** | Record the screen, an area or a window, with sound and webcam |
| **Player** | Play video, music, DVDs, streams and IPTV, with an equaliser, subtitles and casting to a TV |
| **Library & Reader** | Your PDFs, eBooks and comics: read, annotate, fill forms, listen aloud and keep your place |

Three skins (Clean, Dark, Paper), keyboard shortcuts for everything, and a layout that fits a 1366 × 768 screen.

## Run it from the source (Windows 10 / 11)

1. Install **Python 3.13** from [python.org](https://www.python.org/downloads/) and tick
   **"Add python.exe to PATH"**.
2. Double-click **`setup.bat`** once. It installs the tested package versions from `constraints.txt` and downloads
   FFmpeg and the mpv player engine into `bin\` (they are not stored in this repository).
3. Double-click **`run.bat`** to start Rangvo.

To run the tests: `run_tests.bat` (close Rangvo first). A few tests need files that are not part of this
repository and are skipped or fail without them.

## Privacy

Rangvo works offline. It only connects to the internet for what you ask it to do (a download, a search, an update
check you start). Details are in [PRIVACY.md](PRIVACY.md).

## Use it responsibly

Rangvo is a tool. Download, record and convert only what you have the right to: content that is yours, freely
licensed, in the public domain, or that the owner allows you to save. Respect each website's terms of use and the
copyright laws of your country. Find Files only searches free and legal sources.

## Licence

Copyright © 2026 Tanmoy Khatua.

Rangvo is free software under the **GNU Affero General Public License, version 3 or (at your option) any later
version**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). You may use, study, change and share it; copies and changed
versions must stay under the same licence and come with their source code.

Rangvo is built with many excellent free projects, including Qt / PySide6, PyMuPDF, FFmpeg, mpv, yt-dlp, libtorrent,
OpenCV and Pillow. Their licences are listed in the [`legal`](legal) folder and in the app under
**About → Licences**. All product names mentioned anywhere in this project belong to their owners.

## Reporting problems

Please use [GitHub Issues](https://github.com/rangvo/rangvo/issues): say what you did, what you expected and what
happened, and add your Rangvo version from **About**. For a security problem, see [SECURITY.md](SECURITY.md).

<img width="1920" height="1032" alt="image" src="https://github.com/user-attachments/assets/01744e33-416b-47c6-8dde-ebec993dbe11" />

<img width="1920" height="1032" alt="image" src="https://github.com/user-attachments/assets/6f71ae1d-1091-4143-a0b8-4019fe005ff9" />

<img width="1920" height="1032" alt="image" src="https://github.com/user-attachments/assets/a6368a5c-7c49-42ac-91ec-69f892a7ffa1" />






