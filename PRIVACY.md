# Rangvo – privacy

Rangvo (formerly Universal Downloader Pro) is a desktop program. It has **no account, no telemetry, no adverts and
no analytics**: nothing about you or your use of the app is sent to the developer or to anyone else.

## What stays on this PC

* Your downloads, the download list (`udp.db`), the library, reading positions, notes, bookmarks, playlists,
  history, OCR results, signatures and everything you make with the tools.
* The settings (`settings.json`). Passwords, PINs and API keys in it are encrypted with Windows' own protection
  (DPAPI – only your Windows account can read them). Since 2.47.0 they also keep the few tools you last opened with
  Find anything (their names only – never what you typed). Since 2.48.0 a video project made with Quick edit also
  keeps what Quick edit was asked to do (the files' places on this PC, the purpose, the ticked steps and the music
  file), so its choices can be changed later – inside the project file, nowhere else. Since 2.49.0 they also keep
  whether the side menu folds in the Editor (a yes / no).
* The log (`udp.log`) and the **crash reports** (`crash\report-*.txt`, Phase 77). A crash report is written when
  the app crashes or doesn't close normally; it stays in the app's data folder. It is never sent.
* **Phase 107**: Popular now also asks Open Library for books on the subjects your shelves share most (the subject names – "detective and mystery stories" – not your titles) and Gutendex (gutendex.com, Project Gutenberg's free catalogue) for the most downloaded books – nothing about you. *(The choice "also Google News" in Settings → Library does nothing in the public version: that part is left out of it, and no titles are sent to Google News.)* Nothing else is new.
* **Phase 106.1** sends nothing new. Every request now names the app `Rangvo/<version>` (some named it "UniversalDownloaderPro"); your optional contact still goes to Wikimedia only – Wikimedia now refuses apps without one, and the app says so instead of inventing one. Crash reports leave out Windows exceptions a library caught itself. When DuckDuckGo finds nothing, the same search words are sent to it once more to see whether it showed its robot check.
* **Phase 106** sends and keeps nothing new (the status bar reads only what the page on screen shows).
* **Phase 105** (Find Files): the files a search found are kept **7 days** in `finder_cache.db` in the app's data
  folder (titles, addresses, sizes – not the words you typed as such), so a repeat search shows them at once; never
  sent. *Sources… → Forget them* empties it; turning *Keep found files for 7 days* off keeps nothing. *Look at the
  files on screen* asks the websites of the results you can see for their first 2 KB (as the download already did
  before starting). New sources asked when ticked: GitHub (`api.github.com`) and – personal use, not in a public
  release – DuckDuckGo (your search words, through the `ddgs` package), the open folders it finds, and SourceForge.
  *Whole item by torrent* joins the item's torrent like any torrent you add.
* **Phase 104**: *Better fill (LaMa)*, when you add it, downloads one file from OpenCV Zoo (GitHub) once. *Through
  Chrome* in the Link Grabber asks your own browser (through the extension's existing link) to open the page you
  typed in a background tab; the browser's list of links comes back to the app, and its cookies for that page only
  when *Use my browser's logins* is on. Nothing else is sent.
* **Phase 103** sends nothing. The reading history (on this PC, `library.db`) also keeps how many pages of a sitting
  were turned one after another (`read_pages`), for "time left at your pace".
* **Phase 102** stores, in the settings on this PC: where finished files open (`open_finished_in`), whether PDFs
  from outside are read or edited (`pdf_open_as`), whether video names are tidied (`tidy_names`) and which books you
  took off *Continue reading* (`continue_hidden`: the book's id and a time). The Grabber now asks the video's own
  site for its title, length, size and picture when you select a video row (the same request a download makes, to
  the site you grabbed from) – only for the row you select; the answer is kept in memory until the list is cleared.
* **Phase 100** sends nothing. It stores whether the Edit tool's font note and its *Background boxes* group are kept
  open (`pdf_note_open`, `pdf_background_open`) – in the settings, on this PC.
* **Phase 99** sends nothing. It stores where you dragged the REC pill and whether it is kept out of the video
  (`rec_pill_pos`, `rec_pill_hidden`), whether the menu folds in PDF Tools (`pdf_fold_nav`) – in the settings, on
  this PC – and the app's display name for Windows (*Rangvo* and its icon) in the registry for this user, removed
  when the app is uninstalled. Web requests now name the app *Rangvo* instead of *UniversalDownloaderPro*.
* **Phase 98** sends nothing and stores nothing new (the signed-PDF check reads only the open file; Space + drag and
  the style buttons keep nothing).
* **Phase 97** sends nothing and stores nothing new (the Edit tool's changes stay in the open file, as before).
* **Phase 96** keeps the scan window's last choices in `settings.json` (`scan_last`: resolution, colour, look,
  format, the folder and name pattern you typed, the scanner's name) so it opens with them; nothing is sent. Hindi
  and Bengali dictionaries, once downloaded, live in `spelling\hi_IN` and `spelling\bn_BD` in the data folder.
* **Phase 95** sends nothing. *Check the remote* asks Windows about this PC's own networks, firewall and addresses
  (nothing leaves the PC); a network you trust in Rangvo is kept by its name in `settings.json` (`lan_trusted`).
  The Reader's Undo copies of a book live in memory only. *Save this page as PDF* opens the page you typed, as
  Link Grabber always did.
* **Phase 94** sends nothing and keeps nothing new: Undo's copies of an open PDF live in memory only, and Word
  export's temporary copy (without the page's shadows) is deleted as soon as Word's file is made.
* **freezes.log** (Phase 92): when the window doesn't answer for 2 seconds, the place in the app's own code where it
  was (no file names of yours, no text). The last 20 are kept; it is never sent.
* **Recovery copies** (Phase 82, `recovery\` in the data folder): while a PDF has unsaved changes in PDF Tools (or,
  Phase 92, highlights and notes not saved in the Reader), a
  copy is kept here every few seconds so a crash or a power cut can't lose them. It is removed when you save,
  close or discard, and when the app closes normally; a copy left behind is offered back at the next start and
  removed after 30 days. A password-protected PDF's copy keeps its password. Copies are never sent – and never put
  in the report for the developer.
* **Quick edit** (2.45.0, `quick_edit\` in the data folder): steadied copies of the videos you steady there – or with
  the Editor's **Steady** button (2.46.0) –, so a second try is quick. They hold only your own video; removed after
  30 days unused (opening or saving a project that uses one counts as using it), or delete the folder any time.
  Nothing is sent.
* **Pasted pictures and text** (2.43.1, `pasted\` in the data folder): when you press Paste (Ctrl+V) in
  PDF Tools → Convert to PDF, a picture or text from the clipboard is saved there as a file so it can become a PDF.
  Removed after 7 days. Nothing is sent – the clipboard is read only when you press Paste.
* The speech-to-text, OCR, handwriting and AI-reader models run on this PC. Your pages, photos and recordings are
  not uploaded to read them.

The data folder: Settings → Updates & health → *Where the space goes* (double-click a row to open it).

## What connects to the internet

Almost all of it happens only when you use that tool. Two things start by themselves, and both can be switched off:

* **A look for newer engines** (yt-dlp, gallery-dl): at a start of Rangvo, at most once a day. Settings → Features & engines → *Only when I ask*
  stops it. Nothing about you is sent.
* **The online parts of the Library**: when you open the Library, popular books and book news are loaded, and the **titles and authors of
  books on your shelf** are looked up at Open Library and Wikipedia. Rangvo says so the first time; Settings → Library → *Online parts of the
  Library* switches each of them off.


| What | Where it connects | Why |
|---|---|---|
| Downloads, the link grabber, torrents | the sites and peers *you* add | that is the download |
| Video and gallery sites | through yt-dlp / gallery-dl, to the site you pasted | to find the file |
| Free books, papers and media (Finder) | open libraries: Internet Archive, Project Gutenberg, Standard Ebooks, Open Library, arXiv, OpenAlex, Europe PMC, OAPEN, Openverse, Wikimedia, Wikisource (and its WS Export service), LibriVox, NASA … | to search them when you search |
| **Rangvo itself** (only when you press *Check for a new Rangvo*) | GitHub (`api.github.com`, `github.com`, `*.githubusercontent.com`) | the list of releases, and – when you press *Update* – the files that are new. Nothing about you or your PC is sent beyond what every download shows (your internet address, "Rangvo" and its version) |
| Engine and pack updates | PyPI (`pypi.org`) and GitHub release pages | to see whether yt-dlp, gallery-dl and the engines have a new version, and to download it when you agree – or automatically, as set in Settings → Features & engines |
| The player engine, 7-Zip helper | GitHub (mpv builds), 7-zip.org | the first time the player needs them |
| Fonts for PDF editing | the Google Fonts collection on GitHub | when an edited PDF uses a free font you don't have |
| AI reader models | Hugging Face | only when you choose to download a model |
| Subtitles | opensubtitles.com, with *your* free key | only when you search for subtitles |
| AI reader online (optional) | Google Gemini, with *your* own key | only if you enter a key and choose it; the page you read is sent to Google then – the app says so |
| Ask the book with Gemini (optional, Phase 91) | Google Gemini, with *your* own key | only if you choose Gemini in the Reader's Ask tab and say yes once: your question and the passages of the book found for it are sent. The AI on this PC and "Just find the passages" send nothing |
| The natural reading voice (Phase 91) | GitHub (the kokoro-onnx model files) | once, when you choose to get it (354 MB) – reading aloud itself happens on this PC |
| Hindi and Bengali dictionaries (Phase 96) | GitHub (LibreOffice's dictionaries) | once, the first time Hindi or Bengali is read (Hindi 5 MB, Bengali 2.4 MB) – the words are checked on this PC; nothing of your pages is sent |
| Better spelling suggestions (Phase 91) | GitHub (SymSpell's word lists) | once, when you choose it in a right-click menu (6 MB); checking happens on this PC, nothing you type is sent |
| WebDAV / cloud folder (optional) | the server *you* enter | to copy files there |

Logins from your browser (cookies) are used only for the site you are downloading from, and only when you allow it.

## On your home network (off unless you turn it on)

* **Media server (DLNA)** – TVs on your network can play your downloads.
* **Remote control / phone link** – a phone on the same Wi-Fi, let in by your **Allow** on the PC (Phase 92 – the
  phone and the PC show the same code) or with the PIN. The QR code holds only the PC's address.
* **Browser extension** – talks to the app on this PC only (`127.0.0.1` and a private channel), never over the
  network.

The media server and the phone remote don't start on a network Windows calls *Public* (café, hotel, college
Wi-Fi) unless you allow that in Settings → Remote.

## The report for the developer (testers)

Settings → Updates & health → **Make a report for the developer…** makes one zip on your Desktop: the version,
a one-line summary of this PC (memory, cores, graphics), the settings *with every key, password, PIN, user name and
e-mail left out*, `udp.log`, the crash reports and `freezes.log`. Your Windows user name in folder paths is written as `~`.
**Nothing is sent** – look inside the zip and send it yourself if you want to.

Note: `udp.log` lists the files and links you downloaded. If that is private, remove those lines before sending.

## Removing everything

Uninstalling removes the program and the app's registry entries. Your downloads are never removed. The data folder
(settings, list, log, crash reports) can be deleted by hand – its place is shown in Settings → Updates & health.
