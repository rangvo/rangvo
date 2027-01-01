"""Find anything (Phase 87): every tool and action in the app, with the words people use for them, and the search
that finds them – type "compress", "sign", "subtitles", "make pdf smaller", "mp3", "steady" and go straight there.

`COMMANDS` is plain data – (id, title, where, icon, target, words, tip):
  title   what it is called on screen
  where   where it lives ("PDF Tools", "Video & Audio → Convert") – shown under the title
  target  where it takes you; the window turns it into the clicks (MainWindow.go):
            page:<key>            a page                       pdf:<tool>          a PDF tool
            video:quick|editor|convert                          convert:<operation> a converter operation
            quick:<purpose|step>  Quick edit with it chosen
            preset:<preset>       Convert with that format     smart:<mode>        an editor Smart tool
            sound:<tool>          an editor Sound tool          images:<tab>        an Images tab
            settings:<section>    a Settings section            player:<tab>        a Player side tab
            action:<name>         add links, moved files, screen text, files …
  words   other words for it (synonyms, what people type, a few Hindi / Bengali words in Latin letters)
`search(query)` ranks them – every word must match a title, a word or the place (or be a little word like "to"); a
typo is forgiven ("compres", "subtitels")."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from . import extra_tab

_TAB = extra_tab.tab()                       # (31 Dec 2026: a page only some copies have)


@dataclass
class Command:
    id: str
    title: str
    where: str
    icon: str
    target: str
    words: str = ""
    tip: str = ""
    score: float = 0.0
    tokens: list = field(default_factory=list, repr=False)


_C = [
    # ------------------------------------------------------------------ downloads
    ("add_links", "Add links to download", "Downloads", "plus-circle", "action:add_links",
     "download url link paste youtube video save from internet get file grab magnet new",
     "Paste one or more links – videos, files, playlists, magnets (Ctrl+N)."),
    ("downloads", "Downloads", "Page", "download", "page:downloads",
     "download list history progress pause resume queue",
     "Everything you download – pause, resume, schedule."),
    ("torrent", "Download a torrent or magnet link", "Downloads", "magnet", "action:add_links",
     "torrent magnet bittorrent seed peers",
     "Paste a magnet link or open a .torrent file."),
    ("playlist", "Download a playlist or a whole channel", "Link Grabber", "playlist-play", "page:grabber",
     "playlist channel many videos all videos album series",
     "Paste the playlist's link – pick the videos you want."),
    ("grabber", "Link Grabber – files on a page or website", "Page", "link-variant", "page:grabber",
     "grab links website page images all pictures crawl spider batch list of links",
     "Find files, videos and images on a page, a whole website or a list of links."),
    ("findfiles", "Find free files to download", "Find Files", "file-search-outline", "page:search",
     "free books ebooks music public domain legal open library search internet",
     "Type a few words – free, legal files from open libraries."),
    ("moved", "Find moved files (a renamed folder)", "Downloads → More", "folder-search-outline", "action:moved",
     "renamed moved folder file deleted missing relocate lost",
     "Downloads say “File deleted” after you moved or renamed the folder? Show where they are now."),
    ("schedule", "Schedule downloads", "Settings → Scheduler", "calendar-clock", "settings:Scheduler",
     "schedule timer night start later stop shut down time",
     "Start and stop downloads at set times; shut down when done."),
    ("speed", "Limit the download speed", "Downloads", "speedometer", "action:speed",
     "speed limit slow bandwidth throttle kbps",
     "The speed limit at the bottom right of the window."),
    ("browser", "Browser extension and logins", "Settings → Browser", "web", "settings:Browser",
     "browser chrome edge firefox extension catch downloads cookies login",
     "Catch downloads from your browser; use its logins."),
    ("rules", "Download rules – folders by type", "Settings → Rules", "folder-cog-outline", "settings:Rules",
     "rules folder category sort automatic where to save",
     "Where each kind of file goes, and what happens after it downloads."),
    ("after", "After a download finishes…", "Settings → After download", "check-decagram", "settings:After download",
     "after finish convert automatically unzip extract scan virus",
     "Convert, unzip or check files when they finish."),
    ("sites", "Video sites – quality, subtitles, logins", "Settings → Video sites", "youtube",
     "settings:Video sites", "youtube quality 4k 1080p resolution sites cookies subtitles download",
     "The quality and the subtitles you get from video sites."),
    # ------------------------------------------------------------------ video & audio
    ("quick", "Quick edit – one-click video", "Video & Audio", "wand-sparkles", "video:quick",
     "quick edit one click video reel short youtube auto edit make my video easy fix video enhance improve",
     "Drop a video, pick what it is for, Make my video."),
    ("editor", "Video editor (timeline)", "Video & Audio → Editor", "movie-open-edit-outline", "video:editor",
     "edit video timeline cut trim join arrange titles text transitions music editor",
     "Cut, arrange, titles, transitions, sound – and one-click fixes on a clip."),
    ("reel", "Make a Reel / Short (9:16)", "Video & Audio → Quick edit", "crop-portrait", "quick:short",
     "reel short shorts tiktok instagram vertical 9:16 portrait tall",
     "Quick edit → Reel / Short: tall, captions, the speaker followed."),
    ("colour", "Fix colour & light", "Video & Audio → Quick edit", "palette-outline", "quick:colour",
     "colour color correction grade light dark bright washed brightness contrast fix",
     "One click: even out the colour and light (also on a clip in the Editor)."),
    ("steady", "Steady a shaking video (stabilise)", "Video & Audio → Quick edit", "video-stabilization",
     "quick:steady", "stabilise stabilize steady shake shaky stabilizer gimbal smooth",
     "One click in Quick edit, or the Steady button on a clip in the Editor."),
    ("handheld", "Handheld camera feel", "Video & Audio → Quick edit", "vibrate", "quick:handheld",
     "handheld shake camera movement sway breathing walking action",
     "A natural camera sway – Breathing, Walking or Action."),
    ("voice", "Clear voice – remove noise and hum", "Video & Audio → Quick edit", "microphone-outline",
     "quick:voice", "noise remove noise denoise hum hiss voice clean audio clear sound background noise",
     "Clean the voice in a video: rumble, hum, noise, harsh “s”."),
    ("pauses", "Cut pauses and silences", "Video & Audio → Quick edit", "content-cut", "quick:cut",
     "pause silence silent jump cut dead air remove gaps",
     "Cut the quiet parts out of a talk."),
    ("captions", "Captions from speech (subtitles)", "Video & Audio → Editor → Smart", "subtitles-outline",
     "smart:captions", "captions subtitles subtitle srt speech to text transcribe auto captions words",
     "Word-by-word captions made from the speech, on this PC."),
    ("subs_file", "Subtitles file (SRT) from speech", "Video & Audio → Editor → Smart", "text-box-outline",
     "smart:subtitles", "srt vtt subtitle file transcript transcription speech to text",
     "An SRT / VTT file from what is said."),
    ("burn_subs", "Burn subtitles into a video", "Video & Audio → Convert", "subtitles",
     "convert:subtitles", "burn hardcode subtitles srt add subtitles permanent",
     "Put an .srt file's subtitles into the picture."),
    ("fillers", "Remove “um”s and “uh”s", "Video & Audio → Editor → Smart", "comment-remove-outline",
     "smart:fillers", "um uh filler words ums remove stutter",
     "Find the filler words in the speech and cut them."),
    ("short", "Turn a talking video into a Short", "Video & Audio → Editor → Smart", "crop-portrait",
     "smart:short", "short reel highlight vertical talking head clip podcast",
     "9:16, pauses and “um”s cut, captions, the speaker followed."),
    ("montage", "Music montage from clips and photos", "Video & Audio → Editor → Smart", "music",
     "smart:montage", "montage slideshow photos to video beat music video memories",
     "Your clips and pictures cut to the music's beat."),
    ("scenes", "Split a video at scene changes", "Video & Audio → Editor → Smart", "movie-open-outline",
     "smart:scenes", "scene detect split scenes shots",
     "Cut a clip wherever the scene changes."),
    ("mix", "Mix the sound in one click", "Video & Audio → Editor → Sound", "auto-fix",
     "sound:mix", "mix audio sound one click balance voice music loudness master level auto",
     "Voices clear and equal, music under them, the right loudness."),
    ("duck", "Turn the music down under speech", "Video & Audio → Editor → Sound", "music-note-off-outline",
     "sound:duck", "duck ducking music lower background music voice over",
     "The music dips while someone speaks."),
    ("loudness", "Loudness – even volume (−14 LUFS)", "Video & Audio → Editor → Sound", "gauge",
     "sound:loudness", "loudness volume louder quieter normalize normalise lufs level even volume",
     "Measure and set the video's loudness for YouTube and others."),
    ("convert_video", "Convert a video (MP4, MKV, WebM…)", "Video & Audio → Convert", "swap-horizontal-bold",
     "convert:convert", "convert format mp4 mkv webm mov avi change format video converter",
     "Many files at once."),
    ("compress_video", "Compress a video (make it smaller)", "Video & Audio → Convert", "zip-box-outline",
     "convert:compress", "compress smaller reduce size shrink video size mb email whatsapp",
     "Smaller files, the quality you choose."),
    ("whatsapp", "Video for WhatsApp / Telegram", "Video & Audio → Convert", "whatsapp",
     "preset:whatsapp", "whatsapp telegram share send phone small",
     "720p and small enough to send."),
    ("mp3", "Video to MP3 (extract the audio)", "Video & Audio → Convert", "music-note-outline",
     "convert:extract_audio", "mp3 audio extract sound music from video song m4a wav",
     "Save the sound of a video as MP3, M4A, WAV…"),
    ("trim", "Trim / cut a video", "Video & Audio → Convert", "content-cut",
     "convert:trim", "trim cut start end shorten clip part",
     "Keep the part you want (or use the Editor)."),
    ("merge_video", "Join videos into one", "Video & Audio → Convert", "set-merge",
     "convert:merge", "merge join combine videos append concatenate",
     "Put several videos one after another."),
    ("gif", "Make a GIF from a video", "Video & Audio → Convert", "file-gif-box",
     "convert:gif", "gif animated animation",
     "An animated GIF from a part of a video."),
    ("rotate_video", "Rotate, crop, speed up a video", "Video & Audio → Convert", "rotate-right",
     "convert:edit", "rotate crop speed slow motion fast watermark flip video filters",
     "Crop, rotate, speed, watermark, filters – many files at once."),
    ("resize_video", "Resize a video (720p, 1080p…)", "Video & Audio → Convert", "resize",
     "convert:resize", "resize resolution 720p 1080p 4k scale smaller dimension",
     "A smaller or bigger picture."),
    ("mute", "Remove the sound from a video", "Video & Audio → Convert", "volume-off",
     "convert:mute", "mute remove audio silent no sound",
     "The same video without sound."),
    ("youtube_upload", "Video for a YouTube upload", "Video & Audio → Convert", "youtube",
     "preset:youtube_1080", "youtube upload 1080p high quality",
     "1080p, high quality."),
    # ------------------------------------------------------------------ images
    ("images", "Images – convert, resize, crop", "Page", "image-edit-outline", "page:images",
     "image picture photo jpg png webp heic convert many photos batch",
     "Many images at once."),
    ("img_convert", "Convert pictures (JPG, PNG, WebP, HEIC…)", "Images → Format & size", "image-outline",
     "images:Format & size", "convert jpg jpeg png webp heic photo format picture to jpg",
     "Change the format of many pictures."),
    ("img_compress", "Compress pictures (smaller photos)", "Images → Format & size", "zip-box-outline",
     "images:Format & size", "compress smaller reduce photo size quality kb",
     "Lower the quality or the size to make them smaller."),
    ("img_resize", "Resize pictures", "Images → Format & size", "resize",
     "images:Format & size", "resize scale smaller bigger width height pixels",
     "Many pictures to one size."),
    ("img_crop", "Crop, rotate, black & white", "Images → Edit", "crop-rotate",
     "images:Edit", "crop rotate flip black white sepia brightness adjust levels",
     "Edit many pictures at once."),
    ("img_watermark", "Watermark pictures", "Images → Watermark", "watermark",
     "images:Watermark", "watermark logo text copyright stamp",
     "Your text or logo on every picture."),
    ("img_pdf", "Pictures into one PDF", "Images → Format & size", "file-pdf-box",
     "images:Format & size", "images to pdf photos to pdf jpg to pdf scan pictures pdf",
     "Choose PDF and “put all images into one PDF”."),
    # ------------------------------------------------------------------ pdf
    ("pdf", "PDF Tools", "Page", "file-pdf-box", "page:pdf", "pdf tools",
     "Edit, organise, merge, compress, convert, sign…"),
    ("pdf_edit", "Edit a PDF – text and pictures", "PDF Tools", "file-document-edit-outline", "pdf:edit",
     "edit pdf change text typo font replace picture modify",
     "Fix typos, change fonts, move pictures."),
    ("pdf_pages", "Organise PDF pages – reorder, delete, rotate", "PDF Tools", "file-multiple-outline",
     "pdf:pages", "pages reorder delete page rotate insert extract duplicate move pages order",
     "Drag pages, rotate, delete, insert."),
    ("pdf_merge", "Merge PDFs into one", "PDF Tools", "set-merge", "pdf:merge",
     "merge combine join pdfs append one pdf",
     "Join PDFs, pictures, Word, Excel… into one PDF."),
    ("pdf_split", "Split a PDF", "PDF Tools", "call-split", "pdf:split",
     "split separate pages extract every page divide",
     "By page ranges, every N pages, bookmarks or size."),
    ("pdf_compress", "Compress a PDF (make it smaller)", "PDF Tools", "zip-box-outline", "pdf:compress",
     "compress smaller reduce pdf size shrink email whatsapp mb kb",
     "Make a PDF smaller for email and WhatsApp."),
    ("pdf_word", "PDF to Word, Excel or PowerPoint", "PDF Tools", "file-export-outline", "pdf:from",
     "pdf to word docx excel xlsx powerpoint ppt convert pdf editable text",
     "Editable Word, Excel tables, slides, pictures or text."),
    ("to_pdf", "Convert to PDF (Word, pictures, web page…)", "PDF Tools", "file-import-outline", "pdf:to",
     "word to pdf docx to pdf excel to pdf jpg to pdf html to pdf make pdf create pdf convert to pdf",
     "Pictures, Word, Excel, PowerPoint, web pages → PDF."),
    ("scan", "Scan a document", "PDF Tools → Scan & enhance", "scanner", "pdf:scan",
     "scan scanner scanning photo of paper document camera enhance",
     "Scan, or clean up photos of papers."),
    ("ocr", "OCR – make a scan searchable / copy its text", "PDF Tools", "text-recognition", "pdf:ocr",
     "ocr text recognition scanned searchable extract text image to text hindi bengali",
     "Make scans searchable or editable."),
    ("protect", "Password-protect a PDF (or unlock)", "PDF Tools", "lock-outline", "pdf:protect",
     "password protect lock encrypt unlock remove password secure",
     "Lock with a password, or unlock."),
    ("redact", "Redact – black out private text", "PDF Tools", "marker", "pdf:redact",
     "redact black out hide private remove sensitive censor",
     "Permanently remove private text and pictures."),
    ("crop_page", "Crop page – A4, Letter, photo sizes", "PDF Tools → Edit (right-click)", "crop", "pdf:edit",
     "crop page frame a3 a4 a5 a6 b5 letter legal foolscap passport paper size cut trim picture photo",
     "Open the PDF or photo, right-click the page, Crop page."),
    ("crop_pdf", "Crop or resize PDF pages", "PDF Tools", "crop", "pdf:pagesetup",
     "crop margins page size a4 letter resize pages white border",
     "Crop, change the paper size, page labels."),
    ("numbers", "Page numbers, headers, watermark", "PDF Tools", "file-certificate-outline", "pdf:stamps",
     "page numbers header footer watermark bates stamp number pages",
     "Headers, footers, page numbers, watermark."),
    ("pdfa", "PDF/A archive & accessibility check", "PDF Tools", "archive-outline", "pdf:standards",
     "pdf/a pdfa archive accessibility screen reader",
     "Check and make an archive copy."),
    ("compare", "Compare two PDFs", "PDF Tools", "compare-horizontal", "pdf:compare",
     "compare difference diff changes versions",
     "See what was added, deleted or changed."),
    ("annotate", "Comment, highlight, mark up a PDF", "PDF Tools", "comment-text-outline", "pdf:review",
     "comment highlight annotate underline note markup pen draw",
     "Highlights, notes, shapes, stamps."),
    ("fill_sign", "Fill & sign a PDF (your signature)", "PDF Tools", "draw-pen", "pdf:fillsign",
     "sign signature fill form type initials esign sign pdf",
     "Type on any PDF and add your signature."),
    ("digital_sign", "Sign digitally (certificate, DSC token)", "PDF Tools", "certificate-outline", "pdf:sign",
     "digital signature certificate dsc token pfx verify signature",
     "Sign with a certificate, check signatures."),
    ("forms", "PDF forms – fill in or make fillable", "PDF Tools", "form-textbox", "pdf:forms",
     "form fillable fields fill form create form",
     "Fill a form, make any PDF fillable."),
    ("bookmarks", "Bookmarks, links, attachments", "PDF Tools", "bookmark-multiple-outline", "pdf:docinfo",
     "bookmarks links attachments properties title author outline",
     "And the document's properties."),
    ("pdf_batch", "Batch – a whole folder of PDFs", "PDF Tools", "folder-multiple-outline", "pdf:batch",
     "batch folder many pdfs bulk all files",
     "Compress, protect, OCR… every file in a folder."),
    ("screen_text", "Copy text from the screen", "Anywhere", "text-recognition", "action:screen_text",
     "copy text screen screenshot text ocr capture grab text",
     "Drag a box around text anywhere on the screen."),
    # ------------------------------------------------------------------ record, watch, read
    *([_TAB.COMMAND] if _TAB else []),
    ("player", "Play a video or music", "Player", "play-circle-outline", "page:player",
     "play player watch video music mp4 mkv media",
     "Play files, links and TV."),
    ("tv", "Watch TV channels (IPTV)", "Player → TV", "television-classic", "player:TV",
     "tv iptv channels live m3u",
     "Free TV channel lists."),
    ("player_subs", "Subtitles while watching", "Player → Tracks", "subtitles-outline", "player:Tracks",
     "subtitles player tracks audio track language load srt",
     "Choose or load subtitles and audio tracks."),
    ("equalizer", "Equalizer and sound while playing", "Player → Audio", "equalizer-outline", "player:Audio",
     "equalizer bass treble volume boost audio player",
     "Bass, treble, volume boost."),
    ("library", "Library & Reader – books, PDFs, comics", "Library & Reader", "bookshelf", "page:library",
     "library read reader book ebook epub comic novel read aloud",
     "Read, annotate, listen."),
    ("files", "Find one of your files", "Your downloads and Library", "file-search-outline", "action:files",
     "my files find file search downloaded file where is",
     "Type its name below – your downloads and your books show here too."),
    # ------------------------------------------------------------------ app
    ("settings", "Settings", "Settings", "cog-outline", "settings:General",
     "settings options preferences configure",
     "All the app's settings."),
    ("skin", "Colours of the app (skins, dark)", "Settings → General", "palette-outline", "settings:General",
     "skin theme dark mode light colours colors look appearance night",
     "Eight skins – light and dark ones."),
    ("folder", "Where downloads are saved", "Settings → General", "folder-outline", "settings:General",
     "download folder save location path where saved change folder",
     "The download folder (and its category folders)."),
    ("help", "Help & tips – how to use each tool", "Settings → Help & tips", "help-circle-outline",
     "settings:Help & tips", "help how to use guide tips manual explain instructions learn question",
     "How every page and tool works, searchable – the ? on each page opens its part."),
    ("keys", "Keyboard shortcuts", "Settings → Help & tips", "keyboard-outline", "settings:Help & tips",
     "keyboard shortcuts keys hotkeys",
     "See and change the keys."),
    ("features", "Features & engines – choose parts of the app", "Settings → Features & engines",
     "puzzle-outline", "settings:Features & engines", "features packs engines disk space install parts",
     "Switch parts of the app on or off."),
    ("updates", "Updates & health check", "Settings → Updates & health", "update",
     "settings:Updates & health", "update upgrade check updates health problems fix repair version",
     "Check for updates and that everything works."),
    ("remote", "Use from your phone (remote)", "Settings → Remote", "cellphone-link", "settings:Remote",
     "phone remote mobile control from phone dlna tv cast",
     "Control downloads from your phone; share to a TV."),
    ("connection", "Connection – proxy, speed, connections", "Settings → Connection", "lan",
     "settings:Connection", "proxy vpn connection network connections per download",
     "Proxy, connections per download."),
    ("torrent_settings", "Torrent settings – seeding, ports", "Settings → Torrents", "magnet",
     "settings:Torrents", "torrent seeding seed ratio port upload",
     "Seeding, ports, limits."),
]

COMMANDS: list[Command] = [Command(*c) for c in _C]

# little words that may be typed but don't have to match ("pdf to word": "to" helps the order, not the match)
STOP = {"a", "an", "the", "to", "into", "in", "of", "for", "my", "me", "i", "and", "or", "from", "with", "how",
        "want", "do", "can", "please", "make", "it", "this", "that", "is", "on", "file", "files", "kaise", "kare",
        "karna", "kivabe", "korbo", "ko", "ka", "ki", "ke", "se", "mein"}

# a few words in Hindi / Bengali (in Latin letters) people type for the common jobs
ALIASES = {"chota": "smaller", "choto": "smaller", "chhota": "smaller", "kam": "smaller", "jodo": "merge",
           "jodna": "merge", "jora": "merge", "alag": "split", "bhag": "split", "kato": "trim", "kaato": "trim",
           "katun": "trim", "awaz": "voice", "awaaz": "voice", "aawaz": "voice", "sabd": "voice",
           "gaana": "song", "gaan": "song", "chhobi": "photo", "chobi": "photo", "tasveer": "photo",
           "photo": "photo", "dastakhat": "signature", "sohi": "signature", "shoi": "signature",
           "talash": "find", "khojo": "find", "khuje": "find", "rang": "colour", "ronge": "colour",
           "saaf": "clean", "saf": "clean", "sundor": "colour", "kapo": "trim", "bhidiyo": "video",
           "color": "colour", "stabilize": "stabilise", "normalize": "normalise"}

# what most people mean by a short word – a small lift, so "sign" shows Fill & sign first, "youtube" Add links
LIFT = {"fill_sign": 1.5, "add_links": 1.5, "captions": 1.2, "pdf_compress": 0.6, "quick": 0.6, "pdf_merge": 0.5,
        "to_pdf": 0.3, "pdf_word": 0.3, "burn_subs": 0.4}

_WORD = re.compile(r"[a-z0-9.+#/:]+")


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower().replace("“", " ").replace("”", " ").replace("–", " "))


def _prepare() -> None:
    for c in COMMANDS:
        if not c.tokens:
            c.tokens = sorted(set(_words(f"{c.title} {c.words} {c.where}")))


def _match(q: str, tokens: list[str]) -> float:
    """How well one typed word matches a command: whole word 3, the start of a word 2.4, inside one 1.2, a typo
    1.0 – 0 when nothing."""
    best = 0.0
    for t in tokens:
        if t == q:
            return 3.0
        if len(q) >= 2 and t.startswith(q):
            best = max(best, 2.4)
        elif len(t) >= 4 and q.startswith(t) and len(q) - len(t) <= 5:     # ("compression", "signature" → the word)
            best = max(best, 2.0)
        elif len(q) >= 3 and q in t:
            best = max(best, 1.2)
        elif len(q) >= 4 and abs(len(t) - len(q)) <= 2 and difflib.SequenceMatcher(None, q, t).ratio() >= 0.8:
            best = max(best, 1.0)
    return best


def search(query: str, limit: int = 12, recent: list | None = None) -> list[Command]:
    """The commands for what was typed, best first. Every word that isn't a little word must match; the title
    counts more than the other words; the words typed together as in the title count more; recently used ones a
    little more."""
    _prepare()
    words = [ALIASES.get(w, w) for w in _words(query)]
    if not words:
        return []
    needed = [w for w in words if w not in STOP] or words
    recent = list(recent or [])
    phrase = " ".join(_words(query))
    out = []
    for c in COMMANDS:
        total = 0.0
        ok = True
        for w in needed:
            s = _match(w, c.tokens)
            if not s:
                ok = False
                break
            total += s
        if not ok:
            continue
        title = " ".join(_words(c.title))
        if title.startswith(phrase):
            total += 3.0
        elif phrase and phrase in title:
            total += 2.0
        elif phrase and phrase in " ".join(_words(c.words)):
            total += 1.5
        total += sum(0.6 for w in needed if any(t == w or t.startswith(w) for t in _words(c.title)))
        total += LIFT.get(c.id, 0.0)
        if c.id in recent:
            total += 0.8 - 0.1 * recent.index(c.id)
        c.score = round(total, 2)
        out.append(c)
    out.sort(key=lambda c: (-c.score, len(c.title)))
    return out[:limit]


def by_id(cid: str) -> Command | None:
    return next((c for c in COMMANDS if c.id == cid), None)


# shown before anything is typed
SUGGEST = ["quick", "pdf_compress", "pdf_merge", "fill_sign", "captions", "mp3", "add_links", "record"]
