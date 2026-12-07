"""Phase 37: a web page's article saved as a PDF or EPUB (udp/article.py), as one entry of the download list.

The page comes either from the browser extension ("Save this article": the page as the browser showed it, kept in
`item.snapshot` until it is saved) or is read by the app (`item.url`, with your login to that site when the
extension shares it). Pictures are fetched like any download (the speed limit doesn't apply – they are small)."""
from __future__ import annotations

import os
import threading

from .. import article
from ..config import Settings
from ..models import DownloadItem
from ..utils import category_for
from .http_engine import DownloadError, DownloadStopped
from .ratelimit import TokenBucket


def snapshot_dir() -> str:
    from .. import paths
    d = paths.data_dir() / "articles"
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def forget_snapshot(item: DownloadItem) -> None:
    """The page from the browser is only kept until the article is saved (or the entry removed)."""
    if item.snapshot:
        p = os.path.abspath(item.snapshot)
        if os.path.dirname(p) == os.path.abspath(snapshot_dir()):     # (only the app's own files)
            try:
                os.remove(p)
            except OSError:
                pass
        item.snapshot = ""


class ArticleDownloader:
    def __init__(self, item: DownloadItem, settings: Settings,
                 global_limiter: TokenBucket | None = None,
                 stop_event: threading.Event | None = None):
        self.item = item
        self.settings = settings
        self.stop_event = stop_event or threading.Event()

    def snapshot_segments(self) -> list[dict]:
        return []

    def _print_page(self, page: str, s, why: str) -> str:
        """Phase 95: no article text in the page as it is sent (it is built by scripts in the browser) – the page is
        printed by Edge / Chrome, scripts and all, as its own "Save as PDF" does; a "verify you are human" page that
        comes instead is said plainly, not saved."""
        from ..pdf_convert import web_to_pdf
        item = self.item
        item.note = "The page builds its text in the browser – printing it as the browser shows it…"
        if not item.save_dir:
            base = s.download_dir
            item.save_dir = os.path.join(base, category_for("x.pdf")) if s.use_categories else base
        os.makedirs(item.save_dir, exist_ok=True)
        name = article.page_file_name(page)
        out = os.path.join(item.save_dir, name)
        root, ext = os.path.splitext(out)
        n = 2
        while os.path.exists(out):
            out = f"{root} ({n}){ext}"
            n += 1
        try:
            web_to_pdf(page, out)
        except Exception as e:  # noqa: BLE001
            raise DownloadError(f"{why} Printing the page didn't work either: {e}") from None
        if self.stop_event.is_set():
            raise DownloadStopped()
        if article.printed_wall(out):
            try:
                os.remove(out)
            except OSError:
                pass
            raise DownloadError(article.BOT_WALL_MESSAGE)
        size = os.path.getsize(out)
        item.size = item.downloaded = size
        item.note = "Saved as the browser shows the page"
        forget_snapshot(item)
        return out

    def run(self) -> str:
        item, s = self.item, self.settings
        fmt = item.article_format or s.article_format or "pdf"
        page = item.page_url or item.url
        try:
            if item.snapshot and os.path.isfile(item.snapshot):
                item.note = "Reading the page you saw…"
                with open(item.snapshot, encoding="utf-8", errors="replace") as f:
                    art = article.from_html(f.read(), page, as_seen=True)
            else:
                item.note = "Reading the page…"
                try:
                    art = article.fetch(page, s, item)
                except article.ArticleError as e:
                    if fmt != "pdf" or not article.worth_printing(str(e)):
                        raise
                    return self._print_page(page, s, str(e))
            if self.stop_event.is_set():
                raise DownloadStopped()
            name = item.filename if item.filename_locked and item.filename else ""
            if name and os.path.splitext(name)[1].lower() != article.FORMATS[fmt if fmt in article.FORMATS else "pdf"][1]:
                name = os.path.splitext(name)[0] + article.FORMATS[fmt if fmt in article.FORMATS else "pdf"][1]
            if not item.save_dir:
                base = s.download_dir
                if s.use_categories:
                    base = os.path.join(base, category_for(article.file_name(art, fmt)))
                item.save_dir = base
            item.note = "Fetching the pictures…"
            path = article.save(art, item.save_dir, fmt, s, item, self.stop_event, name=name)
        except article.ArticleError as e:
            raise DownloadError(str(e)) from None
        except InterruptedError:
            raise DownloadStopped() from None
        if self.stop_event.is_set():
            raise DownloadStopped()
        size = os.path.getsize(path)
        item.size = item.downloaded = size
        item.media_title = art.title
        bits = [f"{art.words:,} words", f"{len(art.images)} picture(s)"]
        item.note = " · ".join(bits)
        if art.held_back:
            item.error = art.held_back
        forget_snapshot(item)
        return path
