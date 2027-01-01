"""User settings, stored as JSON in the app-data folder."""
from __future__ import annotations

import json
import os
import logging
import threading
import time
from dataclasses import asdict, dataclass, field, fields

from . import paths, secret_store

# stored encrypted in settings.json (Windows DPAPI) – plain in memory
SECRET_FIELDS = ("webdav_password", "opensubtitles_password", "remote_pin", "gemini_api_key", "api_token",
                 "finder_s2_key", "finder_core_key", "google_books_key")

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


@dataclass
class Scheduler:
    enabled: bool = False
    start_time: str = "02:00"          # HH:MM - start the queue
    stop_time: str = ""                # HH:MM - pause everything ("" = never)
    days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])  # Mon=0
    after_queue_done: str = "none"     # none | exit | sleep | shutdown


@dataclass
class Settings:
    download_dir: str = str(paths.default_download_dir())
    use_categories: bool = True        # Video/, Music/, Documents/ ... sub-folders
    max_parallel: int = 3              # downloads running at the same time
    connections: int = 8               # connections per download (segments)
    speed_limit_kbps: int = 0          # global limit, 0 = unlimited
    max_retries: int = 10
    timeout: int = 30
    user_agent: str = DEFAULT_UA
    proxy: str = ""                    # e.g. http://127.0.0.1:8080 or socks5://...
    verify_ssl: bool = True
    clipboard_monitor: bool = True
    minimize_to_tray: bool = True
    notify_on_complete: bool = True
    start_minimized: bool = False
    start_with_windows: bool = False
    # media (yt-dlp)
    media_format: str = "best"         # key of media_engine.FORMAT_PRESETS
    article_format: str = "pdf"        # Phase 37: saved news articles – "pdf" or "epub" (udp/article.py)
    media_subtitles: bool = False
    cookies_from_browser: str = ""     # "", chrome, edge, firefox, brave, opera
    # post-processing
    auto_extract: bool = False
    delete_archive_after_extract: bool = False
    archive_passwords: list[str] = field(default_factory=list)
    # after-download rules (udp/rules.py): where finished files go, and what to convert
    folder_rules: list = field(default_factory=list)
    convert_rules: list = field(default_factory=list)   # empty = the (switched off) examples from rules.py
    # converter
    converter_output_dir: str = ""     # "" = next to source file
    use_gpu: bool = True
    # speed limit by time of day: [{"start": "09:00", "end": "18:00", "kbps": 500, "days": [0..6]}]
    speed_rules: list[dict] = field(default_factory=list)
    # clipboard: "grabber" = collect links quietly in the Link Grabber, "dialog" = ask each time (Add download)
    clipboard_target: str = "grabber"
    # remote control from phone/tablet on the same Wi-Fi
    remote_enabled: bool = False
    remote_port: int = 47124
    remote_pin: str = ""
    # DLNA media server: the download folder (or another) for TVs on the home network – read-only, off by default
    dlna_server: bool = False
    dlna_port: int = 47125
    dlna_folder: str = ""                # "" = the download folder
    dlna_uuid: str = ""                  # (made once, so TVs recognise the server again)
    # reader / library
    library_sync_folder: str = ""        # e.g. a folder inside OneDrive/Dropbox/Google Drive
    webdav_url: str = ""
    webdav_user: str = ""
    webdav_password: str = ""
    add_downloads_to_library: bool = True
    # torrents
    torrent_seed_ratio: float = 0.0      # keep seeding after download until this ratio (0 = stop)
    torrent_upload_limit_kbps: int = 0   # 0 = unlimited
    torrent_port: int = 0                # 0 = random
    torrent_choose_files: bool = True    # Phase 51: ask which files to download when a torrent has several
    # look
    find_recent: list = field(default_factory=list)   # Phase 87: the tools last chosen in Find anything
    skin: str = "Clean"                  # Clean (Phase 67, the default), Dark, Paper (Phase 46) – Phase 88 kept these
    #                                      three; Light, Midnight blue, AMOLED black, Graphite green, Sunset retired
    look_version: int = 67               # Phase 67: settings from before it are moved once to the new "Clean" look
    remember_layout: bool = True         # window size/position, last page, pages in their own windows / panels
    window_layout: dict = field(default_factory=dict)   # (written by gui/layout.py – Phase 25)
    # player
    player_hwdec: bool = True            # hardware (GPU) video decoding
    player_sub_lang: str = "en"          # subtitle language for online search (and preferred track)
    player_audio_lang: str = ""          # preferred audio track language, e.g. "hin,eng"
    player_snapshot_dir: str = ""        # "" = <download folder>/Snapshots
    player_volume: int = 80
    player_max_volume: int = 150         # like VLC's 125-200 % boost
    player_keys: dict = field(default_factory=dict)   # action -> keys, only the ones changed from the defaults
    app_keys: dict = field(default_factory=dict)      # Phase 63: the other shortcuts (udp/app_keys.py) – changes only
    player_jump_short: int = 10          # seconds (Alt+← / Alt+→)
    player_jump_medium: int = 60         # seconds (Ctrl+← / Ctrl+→)
    player_fs_osc: bool = False          # full screen: mpv's own small control bar instead of the app's
    player_resume: bool = True           # Phase 64: files and web videos continue where you stopped
    player_next_episode: bool = True     # Phase 145b: the next part of a series starts by itself (8 s, Cancel)
    iptv_sources: list = field(default_factory=list)  # [{name, kind: m3u|xtream, url, user, password, epg}]
    iptv_favorites: list = field(default_factory=list)  # channel keys
    iptv_recent: list = field(default_factory=list)
    iptv_record_dir: str = ""            # "" = <download folder>/TV recordings
    # previews
    grabber_preview: bool = True
    grabber_presets: list = field(default_factory=list)   # [{name, type, images, min_w, min_h, fmt, text, max_mb}]
    images_preview: bool = True
    opensubtitles_key: str = ""          # free API key from opensubtitles.com
    opensubtitles_user: str = ""
    opensubtitles_password: str = ""
    # PDF tools
    ocr_languages: list = field(default_factory=lambda: ["eng"])
    scan_languages: list = field(default_factory=list)   # Phase 129: Edit's "Languages…" for scans; [] = found by itself
    ocr_quality: str = "fast"            # fast | best (bigger language files, a bit more accurate)
    ocr_writing: str = "printed"         # printed (Tesseract) | handwriting (PP-OCR)
    ocr_engine: str = "auto"             # Phase 75: printed text – auto (Tesseract, PaddleOCR when it reads badly) |
    #                                      tesseract | paddle
    screen_text_langs: list = field(default_factory=lambda: ["auto"])  # Phase 75: Copy text from the screen
    screen_text_auto_v96: bool = False   # Phase 96: the old default "English" turned into "Automatic" once
    screen_text_hotkey: bool = True      # Phase 75: Ctrl+Alt+T anywhere in Windows starts it
    ocr_review: bool = True              # check the doubtful words before saving (handwriting)
    ocr_spell: bool = True               # handwriting: words not in the English dictionary count as doubtful
    ocr_straighten: bool = True          # Phase 91: crooked / turned scans are also set straight in the result
    spell_check: bool = True             # Phase 91: misspelt words underlined as you type (PDF text, notes)
    reader_voice: str = "af_heart"       # Phase 91: the natural reading voice (Kokoro) – "system": the PC's own
    reader_dialogue_voice: str = ""      # Phase 91: words in quotes in another voice ("" = the same voice)
    ask_gemini_consent: bool = False     # Phase 91: the user agreed that Ask sends the question + passages to Google
    prebuild_pages: bool = True          # Phase 92: the heavy pages are made in idle time (they open at once)
    next_steps: bool = True              # Phase 93: a finished download / recording offers the usual next steps
    downloads_after_add: bool = False    # 30 Dec 2026: adding links opens the Downloads page (False: you stay where you are)
    welcome_shown: bool = False          # Phase 93: the first-run card was shown
    rights_note_seen: bool = False       # Phase 93: the one-line "download only what you may" note was shown
    # handwriting: which reader, and the free AI options (see udp/ai_reader.py)
    hw_reader: str = "local"             # local (AI model on this PC, recommended) | ppocr (offline engine) | gemini
    hw_language: str = "English"         # English | Hindi | Bengali | Mixed
    ai_model: str = "qwen3.5-4b"         # the model on this PC (udp/vlm.py MODELS), downloaded once
    ai_gpu: bool = True                  # use the graphics card for it, if there is one
    gemini_api_key: str = ""             # free key from Google AI Studio – encrypted on disk
    gemini_model: str = "gemini-flash-latest"
    gemini_consent: bool = False         # the user agreed that pages are sent to Google
    # browser integration
    server_port: int = 47123             # local HTTP port – only used when http_api is on
    http_api: bool = False               # open the HTTP port for older extension versions; the extension itself
    #                                      uses native messaging since Phase 23
    api_enabled: bool = False            # automation API on the same port: /api/v1/… with the token (API.md)
    api_token: str = ""                  # personal token for it – encrypted on disk
    # named queues besides the main one: [{"name", "max_parallel", "stopped", "start", "stop"}] (start/stop "HH:MM")
    queues: list = field(default_factory=list)
    # hold downloads back while the PC is busy (udp/busy.py)
    busy_enabled: bool = False
    busy_fullscreen: bool = True         # a full-screen program (game, film, presentation)
    busy_programs: list = field(default_factory=list)   # program names, e.g. ["valorant.exe", "obs64.exe"]
    busy_action: str = "pause"           # pause | slow
    busy_kbps: int = 100                 # the speed limit while busy, for "slow"
    browser_logins: bool = True          # links added in the app: ask the browser extension for that site's
    #                                      cookies when the download starts (memory only – udp/browser_link.py)
    auto_retry: bool = True              # Phase 134: a short problem (connection, busy server) is tried again by itself
    open_check_pages: bool = True        # Phase 134: a page with a "are you a person?" check opens in the browser
    mark_of_web: bool = True             # Phase 26: mark downloaded files "from the internet" like a browser does,
    #                                      so Windows SmartScreen / Office Protected View warn before they run
    lan_allow_public: bool = False       # Phase 26: also run the phone remote / DLNA server on networks Windows
    #                                      calls "Public" (cafés, hotels, college Wi-Fi) – off: home networks only
    lan_trusted: list = field(default_factory=list)   # Phase 95: networks (by Windows' name) trusted for the phone
    #                                      remote / DLNA although Windows calls them Public – "This is my home network"
    # Find files (Phase 29, udp/finder.py)
    finder_sources: list = field(default_factory=lambda: ["archive", "openlibrary", "commons", "openverse",
                                                          "openalex", "unpaywall", "semanticscholar", "core",
                                                          "europepmc", "oapen", "arxiv", "zenodo", "gutenberg",
                                                          "standardebooks"])              # ticked ("my:<id>" = yours)
    finder_known: list = field(default_factory=list)   # built-in sources already shown (new ones start ticked)
    finder_searx_url: str = ""           # Phase 29 only – moved into finder_custom when the page opens (Phase 30)
    finder_kind: str = "any"             # the file type chosen last time
    finder_language: str = ""            # Phase 61: Find Files – only books in this language ("" = any)
    finder_custom: list = field(default_factory=list)  # Phase 30: your own sources [{id, name, kind, url, lan, on}]
    finder_found: list = field(default_factory=list)   # Phase 30: sources found automatically (same form, auto)
    finder_checked: float = 0.0          # when the app last looked for new sources
    finder_auto: bool = True             # look for new sources once a week (signed list + public SearXNG servers)
    finder_catalog_url: str = ""         # where your signed source list is published (empty = only the built-in one)
    finder_contact: str = ""             # optional contact (e-mail / website) sent to the services, which ask for it
    finder_weak: bool = False            # also show results that match the words only weakly
    finder_previews: bool = True         # Phase 31: a picture of every result (covers; front pages of PDFs)
    finder_s2_key: str = ""              # Phase 33: your free Semantic Scholar key (stored encrypted) – own quota
    finder_core_key: str = ""            # Phase 41: your free CORE key (stored encrypted) – sent only to CORE
    finder_translit: bool = True         # Phase 40: also search the English/other-Indic spelling of Bengali/Hindi words
    finder_scan_programs: bool = True    # Phase 40: scan finished program downloads with Windows Defender
    display_name: str = ""               # Phase 46: what the Library greets you as (only on this PC; "" = no name)
    name_asked: bool = False             # Phase 46: the Library asked once ("What should we call you?")
    reading_goal_min: int = 0            # Phase 46: daily reading goal in minutes (0 = none)
    library_popular: bool = True         # Phase 47: Library → Popular Now (Open Library's trending list)
    library_news: bool = True            # Phase 47: Library → Book World news (public book-news feeds)
    library_stories: bool = True         # Phase 47: Library → Behind your books (sends your books' titles to Wikipedia)
    library_online_noted: bool = False   # Phase 47: the one-time note about the online parts was seen
    popular_period: str = "daily"        # Phase 47: daily | weekly | monthly
    library_not_same: list = field(default_factory=list)   # Phase 107: author pairs you said are two people
    library_skip_small: bool = True      # Phase 107: finished PDF downloads under 20 pages / web pages saved as PDF stay off the shelf
    library_google_news: bool = True     # Phase 107: Behind your books also from Google News (sends the titles to Google)
    library_popular_seen: list = field(default_factory=list)  # Phase 107: Popular now – today's batches already shown
    library_details_online: bool = True  # Phase 48: fill in missing book descriptions / details from Open Library
    #                                      (and Wikipedia; Google Books with your key) – sends a book's title + author
    library_details_noted: bool = False  # Phase 48: the note about it was seen
    google_books_key: str = ""           # Phase 48: optional free Google Books API key (stored encrypted)
    reader_mode: str = "single"          # Phase 48: single | dual | scroll – remembered ("book" = dual + curl)
    reader_page_turn: bool = True        # Phase 48: animate page turns (Phase 49: False = "instant")
    reader_page_effect: str = "curl"     # Phase 49: how a page turns – curl | slide | none
    reader_book_depth: bool = True       # Phase 50: the open book shows how far you are (real page blocks, bow)
    reader_paper: str = "offset"         # Phase 50: white | offset | glossy | cream | recycled (Normal theme)
    reader_ink_darken: bool = False      # Phase 110: faded scans – darker writing, cleaner paper (the page picture only)
    check_download_content: bool = True  # Phase 45: fail a direct download that is really a web page, or a program
    #                                      disguised as a document/picture/media file (udp/content_check.py)
    finder_history_on: bool = False      # Phase 40: remember recent Find Files searches (off = keeps the privacy promise)
    finder_history: list = field(default_factory=list)   # Phase 40: recent searches [{q, kind, at}] when the above is on
    finder_cache_on: bool = True         # Phase 105: keep found files 7 days on this PC – a repeat search shows them at once
    finder_check_visible: bool = True    # Phase 105: look at the first 2 KB of the results you can see (real file? size?)
    scan_presets: dict = field(default_factory=dict)   # Phase 33: Scan & enhance – your saved option sets by name
    scan_last: dict = field(default_factory=dict)      # Phase 96: the scan window's last choices (opened with them)
    pdf_page_panel: bool = True     # Phase 34: Edit text & pictures shows the page thumbnails beside the page
    pdf_layers_open: bool = False   # 31 Dec 2026: Edit text & pictures shows the "On this page" list (closed until you open it once;
    #                                 it was `pdf_objects_list`, open for everybody)
    pdf_groups_open: bool = True    # Phase 71: PDF Tools' tool groups stay open (False: one group at a time)
    pdf_last_dir: str = ""          # Phase 60: the PDF tools' and Scan & enhance's "open" windows start here
    sign_with: str = ""             # Phase 65: the last certificate used – a .pfx path, or "token:<driver>|<token>|<id>"
    sign_reason: str = ""           # Phase 65: Sign digitally – the last reason / place / signature picture typed
    sign_location: str = ""
    review_author: str = ""         # Phase 76: Comment & mark up – the name shown with your comments
    review_colour: str = "Yellow"   # Phase 76: the colour of new comments (pdf_review.COLORS)
    fill_colour: str = "Blue ink"   # Phase 76: Fill & sign – Blue ink | Black
    sign_picture: str = ""
    record_clicks: bool = False     # Phase 66: rings where the mouse is clicked
    rec_pill_pos: list = field(default_factory=list)   # Phase 99: where you dragged the REC pill ([x, y]; [] = bottom-centre)
    rec_pill_hidden: bool = True    # Phase 99: the REC pill kept out of the recording (Windows 10 2004 and later)
    burn_style: dict = field(default_factory=dict)   # Phase 66: Burn in subtitles – the last look chosen
    editor_gpu_decode: bool = False  # Phase 58: the video editor's monitor decodes with the graphics card
    editor_auto_render: bool = False  # Phase 58: the editor renders heavy parts by itself while idle
    editor_colour_place: str = "right"   # 30 Dec 2026: the colour controls "right" of the picture or "below" it
    editor_fold_nav: bool = True    # Phase 89: the side menu folds to its icons while the Editor is open
    pdf_fold_nav: bool = True       # Phase 99: … and while PDF Tools is open (its three columns need the room)
    reader_fold_nav: bool = True    # Phase 110: … and while a book is open in the Reader
    downloads_sort: list = field(default_factory=list)   # Phase 139: the Downloads list's order: [column, down]
    small_fold_nav: bool = True     # Phase 138: … and while the window is too small for the menu and a page
    menu_hidden: bool = False       # Phase 138: the side menu hidden (Ctrl+\) – the left edge slides it in
    pdf_note_open: bool = False     # Phase 100: the Edit tool's font note shown in full (else its one line)
    pdf_background_open: bool = False   # Phase 100: the objects list's "Background boxes" group open
    open_finished_in: str = "rangvo"   # Phase 102: a finished download opens in "rangvo" (Player, Reader…) or "windows"
    pdf_open_as: str = ""            # Phase 102: a PDF from outside: "read" / "edit" / "" (ask once)
    tidy_names: bool = True          # Phase 102: video names without view / reaction counts, page names, hashtag rows
    continue_hidden: dict = field(default_factory=dict)   # Phase 102: book id -> when it was taken off Continue reading
    packs: list = field(default_factory=list)   # Phase 74: the chosen feature packs (packs.py) – empty = everything
    packs_asked: bool = False       # Phase 74: the first-run question (or the installer's choice) is done
    engine_updates: str = "notify"  # Phase 74: newer engine versions – auto | notify | manual (engines.POLICIES)
    engine_checked_at: float = 0.0  # Phase 74: the last online check for newer yt-dlp / gallery-dl (once a day)
    heavy_in_helper: bool = True    # Phase 74: speech to text runs in the helper process (a crash can't close the app)
    scheduler: Scheduler = field(default_factory=Scheduler)

    # ------------------------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        known = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in known and k != "scheduler"}
        _secrets(clean, secret_store.unprotect)
        _repair_test_leftovers(cls, clean)
        if int(clean.get("look_version") or 0) < 67 and "skin" in clean:
            clean["skin"], clean["look_version"] = "Clean", 67      # (Phase 67: everyone gets the new look once)
        retired = {"Light": "Clean", "Midnight blue": "Dark", "AMOLED black": "Dark", "Graphite green": "Dark",
                   "Sunset": "Dark"}                                # (Phase 88: the nearest skin kept)
        if clean.get("skin") in retired:
            clean["skin"] = retired[clean["skin"]]
        s = cls(**_checked(cls, clean))
        sch = data.get("scheduler") or {}
        sknown = {f.name for f in fields(Scheduler)}
        s.scheduler = Scheduler(**_checked(Scheduler, {k: v for k, v in sch.items() if k in sknown}
                                           if isinstance(sch, dict) else {}))
        return s

    def to_dict(self) -> dict:
        return asdict(self)

    def to_disk(self) -> dict:
        """What goes into settings.json: like to_dict, with passwords and keys encrypted."""
        d = self.to_dict()
        _secrets(d, secret_store.protect)
        return d


log = logging.getLogger(__name__)


def _checked(cls, values: dict) -> dict:
    """Phase 26: a value of the wrong type in settings.json (edited by hand, an old version…) is converted when
    that is safe ("8" -> 8) and otherwise dropped, so the default is used – instead of crashing somewhere later."""
    defaults = cls()
    out = {}
    for k, v in values.items():
        want = type(getattr(defaults, k))
        if v is None or isinstance(v, want) and not (want is int and isinstance(v, bool)):
            out[k] = v if v is not None else getattr(defaults, k)
            continue
        try:
            if want is bool and isinstance(v, (int, str)):
                out[k] = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
            elif want in (int, float) and isinstance(v, (int, float, str)) and not isinstance(v, bool):
                out[k] = want(float(v)) if want is int else want(v)
            elif want is str and isinstance(v, (int, float)):
                out[k] = str(v)
            else:
                raise TypeError
        except (TypeError, ValueError):
            log.warning("settings: ignoring %s=%r (expected %s)", k, v, want.__name__)
    return out


repaired: list[str] = []          # Phase 61: settings put right when loading (shown once by the main window)


def _repair_test_leftovers(cls, values: dict) -> None:
    """Phase 61: folders that point into a test run's temporary folder (left in settings.json by test runs before
    Phase 61 – the download folder, Scan & enhance's folder …) go back to their defaults."""
    defaults = cls()

    def walk(v):
        if isinstance(v, str):
            return "" if paths.is_test_leftover(v) else v
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v if not (isinstance(x, str) and paths.is_test_leftover(x))]
        return v
    for k, v in list(values.items()):
        if isinstance(v, str) and paths.is_test_leftover(v):
            values[k] = getattr(defaults, k, "")
            repaired.append(k)
        elif isinstance(v, (dict, list)) and paths.is_test_leftover(json.dumps(v)):
            values[k] = walk(v)
            repaired.append(k)
    if repaired:
        log.warning("settings: %s pointed into a test run's temporary folder – set back", ", ".join(repaired))


def _secrets(d: dict, fn) -> None:
    for k in SECRET_FIELDS:
        if isinstance(d.get(k), str):
            d[k] = fn(d[k])
    if isinstance(d.get("archive_passwords"), list):
        d["archive_passwords"] = [fn(p) if isinstance(p, str) else p for p in d["archive_passwords"]]
    if isinstance(d.get("iptv_sources"), list):
        d["iptv_sources"] = [dict(src, password=fn(src["password"]))
                             if isinstance(src, dict) and isinstance(src.get("password"), str) else src
                             for src in d["iptv_sources"]]


_lock = threading.Lock()
_current: Settings | None = None


def _backup_file():
    return paths.settings_file().with_suffix(".json.bak")


def load() -> Settings:
    """settings.json – or, when it is damaged, the backup made by the last save (Phase 26). A damaged file is kept
    as settings.damaged-<time>.json instead of being overwritten, so nothing is lost silently."""
    global _current
    with _lock:
        if _current is None:
            f = paths.settings_file()
            for candidate in (f, _backup_file()):
                try:
                    _current = Settings.from_dict(json.loads(candidate.read_text(encoding="utf-8")))
                    if candidate != f:
                        log.warning("settings.json was damaged – restored the backup")
                    break
                except FileNotFoundError:
                    continue
                except Exception:  # noqa: BLE001
                    log.exception("settings file %s can't be read", candidate.name)
                    if candidate == f:
                        try:
                            f.replace(f.with_name(f"settings.damaged-{time.strftime('%Y%m%d-%H%M%S')}.json"))
                        except OSError:
                            pass
            if _current is None:
                _current = Settings()
        return _current


def last_folder() -> str:
    """Phase 60: the folder the PDF tools' / Scan & enhance's open-file windows start in – the last one used (or ""
    when it is gone)."""
    try:
        d = load().pdf_last_dir
        return d if d and os.path.isdir(d) else ""
    except Exception:  # noqa: BLE001
        return ""


def remember_folder(path) -> None:
    """Phase 60: remember the folder of a file (or a list of files) just chosen, for the next open-file window."""
    if isinstance(path, (list, tuple)):
        path = path[0] if path else ""
    if not path:
        return
    d = path if os.path.isdir(path) else os.path.dirname(path)
    try:
        s = load()
        if d and d != s.pdf_last_dir:
            s.pdf_last_dir = d
            save(s)
    except Exception:  # noqa: BLE001
        pass


def save(s: Settings | None = None) -> None:
    global _current
    with _lock:
        if s is not None:
            _current = s
        if _current is None:
            return
        f = paths.settings_file()
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(_current.to_disk(), indent=2), encoding="utf-8")
        if f.exists():                                   # (the last good file is the backup – Phase 26)
            try:
                json.loads(f.read_text(encoding="utf-8"))
                f.replace(_backup_file())
            except (OSError, ValueError):
                pass
        tmp.replace(f)


def reset_cache() -> None:
    """Tests only."""
    global _current
    with _lock:
        _current = None
