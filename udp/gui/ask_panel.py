"""Ask the book (Phase 91) – the Reader's side panel: a question, the passages of the book that answer it (at once,
offline), and an AI's answer from those passages with the pages named (the AI on this PC, or Gemini with your free
key). Page numbers are links. The book's text is gathered a few pages at a time, so reading goes on meanwhile."""
from __future__ import annotations

import html
import re
import threading

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QTextBrowser, QToolButton,
                               QVBoxLayout, QWidget)

from .. import doc_ask
from . import theme
from .bridge import run_in_thread

PAGES_A_TICK = 15
IDLE_STOP_MS = 10 * 60 * 1000          # (the AI on this PC stops after 10 minutes without a question)


class AskPanel(QWidget):
    def __init__(self, reader):
        super().__init__()
        self.r = reader
        self.index: doc_ask.Index | None = None
        self._texts: list[str] = []
        self._doc = None
        self._job: threading.Event | None = None
        self._server = None
        self._answer: list[str] = []
        self._found: list = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        row = QHBoxLayout()
        self.q = QLineEdit(placeholderText="Ask about this book…")
        self.q.returnPressed.connect(self.ask)
        self.go_b = QToolButton(icon=theme.icon("send"))
        self.go_b.setToolTip("Ask (Enter)")
        self.go_b.clicked.connect(self.ask)
        row.addWidget(self.q, 1)
        row.addWidget(self.go_b)
        lay.addLayout(row)
        self.engine = QComboBox()
        self.engine.setToolTip("Who answers")
        self._picked = ""                                  # (what you chose yourself – kept; else the best there is)
        self.engine.activated.connect(lambda _i: setattr(self, "_picked", self.engine.currentData()))
        lay.addWidget(self.engine)
        self.status = QLabel("", objectName="muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.out = QTextBrowser()
        self.out.setOpenLinks(False)
        self.out.anchorClicked.connect(self._link)
        self.out.document().setDefaultStyleSheet(f"a {{ color: {theme.ACCENT}; text-decoration: none; }}")
        lay.addWidget(self.out, 1)
        self.idle = QTimer(self, singleShot=True, interval=IDLE_STOP_MS)
        self.idle.timeout.connect(self.stop_ai)
        self.poll = QTimer(self, interval=120)
        self.poll.timeout.connect(self._show)
        self.fill_engines()

    # ------------------------------------------------------------- who answers
    def fill_engines(self):
        from .. import vlm
        s = self.r.s
        cur = self._picked
        self.engine.clear()
        model = getattr(s, "ai_model", vlm.DEFAULT_MODEL)
        if vlm.runtime_ready() and vlm.model_ready(model):
            self.engine.addItem(theme.icon("laptop"), f"AI on this PC ({vlm.MODELS[model].name})", "local")
        if getattr(s, "gemini_api_key", ""):
            self.engine.addItem(theme.icon("google"), "Google Gemini (your key)", "gemini")
        self.engine.addItem(theme.icon("magnify"), "Just find the passages (instant)", "find")
        i = self.engine.findData(cur)
        self.engine.setCurrentIndex(max(0, i))

    # ------------------------------------------------------------- the book
    def book_changed(self):
        """A new book (or none): its text is gathered again when the first question comes."""
        self.cancel()
        self.index = None
        self._texts = []
        self._doc = None
        self.out.clear()
        self.status.setText("")

    def _gather(self, then):
        """The book's text, PAGES_A_TICK pages at a time (the window keeps answering), then the index in the
        background."""
        d = self.r.doc
        if d is None:
            return
        self._doc = d
        self._texts = []
        from .. import reader_core as rc

        def step():
            if self.r.doc is not d:
                return
            n = d.page_count
            for i in range(len(self._texts), min(n, len(self._texts) + PAGES_A_TICK)):
                try:
                    self._texts.append(rc.page_text(d, i))
                except Exception:  # noqa: BLE001 – a damaged page: no text
                    self._texts.append("")
            self.status.setText(f"Reading the book… {int(100 * len(self._texts) / max(1, n))} %")
            if len(self._texts) < n:
                QTimer.singleShot(0, step)
                return
            texts = list(self._texts)

            def built(ix):
                if self.r.doc is d:
                    self.index = ix
                    then()
            run_in_thread(lambda: doc_ask.Index(texts), built, lambda m: self.status.setText(f"Couldn't read it: {m}"))
        step()

    # ------------------------------------------------------------- asking
    def ask(self, question: str | None = None):
        question = (question if isinstance(question, str) else self.q.text()).strip()
        if not question or self.r.doc is None:
            return
        self.q.setText(question)
        if self.index is None or self._doc is not self.r.doc:
            self._gather(lambda: self.ask(question))
            return
        self.cancel()
        found = self.index.search(question, 8)
        self._found = found
        self._answer = []
        if not self.index.items:
            self.status.setText("This book has no text to search – if it is a scan, use “Make the text selectable” "
                                "first.")
            self.out.clear()
            return
        if not found:
            self.status.setText("Nothing in the book seems to be about that – try other words.")
            self.out.clear()
            return
        kind = self.engine.currentData() or "find"
        if kind == "gemini" and not self._gemini_ok():
            kind = "find"
        self._question = question
        if kind == "find":
            self.status.setText(f"{len(found)} passage(s) found.")
            self._show()
            return
        self._ai_answer(kind, question, found)

    def _gemini_ok(self) -> bool:
        s = self.r.s
        if getattr(s, "ask_gemini_consent", False):
            return True
        r = QMessageBox.question(self, "Ask with Gemini",
                                 "Your question and the passages of the book found for it will be sent to Google "
                                 "(Gemini, with your free key) to be answered.\n\nThe AI on this PC sends nothing "
                                 "anywhere. Send them to Google?")
        if r != QMessageBox.Yes:
            return False
        s.ask_gemini_consent = True
        try:
            from .. import config
            config.save(s)
        except Exception:  # noqa: BLE001
            pass
        return True

    def _ai_answer(self, kind, question, found):
        ctx = doc_ask.context(found)
        text = doc_ask.prompt(question, ctx, getattr(self.r.book, "title", "") if self.r.book else "")
        stop = threading.Event()
        self._job = stop
        got = self._answer
        s = self.r.s
        self.go_b.setIcon(theme.icon("stop"))
        self.go_b.setToolTip("Stop")
        self.status.setText("Starting the AI on this PC…" if kind == "local" and self._server is None
                            else "Thinking…")
        self.poll.start()
        self._show()

        def work():
            if kind == "local":
                from .. import vlm
                if self._server is None:
                    srv = vlm.Server(getattr(s, "ai_model", vlm.DEFAULT_MODEL), gpu=getattr(s, "ai_gpu", True),
                                     url=__import__("os").environ.get("UDP_VLM_URL", ""))
                    srv.start(stop=stop)
                    self._server = srv
                return doc_ask.ask_local(self._server, text, got.append, stop)
            return doc_ask.ask_gemini(s.gemini_api_key, getattr(s, "gemini_model", ""), text, got.append, stop)

        def done(_ans):
            if self._job is stop:
                self._finish("" if got else "The AI gave no answer – the passages are below.")

        def failed(msg):
            if self._job is stop:
                self._finish("Stopped." if "stopped" in msg.lower() else f"The AI couldn't answer ({msg}) – the "
                             "passages it would have used are below.")
        run_in_thread(work, done, failed)

    def _finish(self, note: str):
        self._job = None
        self.poll.stop()
        self.go_b.setIcon(theme.icon("send"))
        self.go_b.setToolTip("Ask (Enter)")
        self.status.setText(note)
        self._show()
        if self._server is not None:
            self.idle.start()

    def cancel(self):
        if self._job is not None:
            self._job.set()
            self._finish("Stopped.")

    def stop_ai(self):
        self.cancel()
        if self._server is not None:
            srv, self._server = self._server, None
            run_in_thread(srv.stop)

    # ------------------------------------------------------------- showing
    def _show(self):
        if self._job is not None and self._answer and self.status.text().startswith(("Starting", "Thinking")):
            self.status.setText("Answering…")
        words = {w for w in doc_ask.terms(getattr(self, "_question", self.q.text()))}
        parts = []
        if self._answer:
            parts.append(f"<p>{linked(''.join(self._answer))}</p>")
        if self._found:
            parts.append("<p style='margin-top:10px'><b>From the book</b></p>")
            for p in self._found[:6]:
                parts.append(f"<p><a href='page:{p.page + 1}'>p. {p.page + 1}</a> – {marked(p.text, words)}</p>")
        self.out.setHtml("".join(parts))

    def _link(self, url: QUrl):
        s = url.toString()
        if s.startswith("page:"):
            self.r.go(int(s[5:]) - 1)


def linked(answer: str) -> str:
    """The answer as HTML, its page numbers ("p. 12") links."""
    out, last = [], 0
    for m in doc_ask.PAGE_REF.finditer(answer):
        out.append(html.escape(answer[last:m.start()]))
        first = next(g for g in m.groups() if g)
        out.append(f"<a href='page:{first}'>{html.escape(m.group())}</a>")
        last = m.end()
    out.append(html.escape(answer[last:]))
    return "".join(out).replace("\n", "<br>")


def marked(text: str, words: set, limit: int = 320) -> str:
    """A passage, shortened around its first match, with the question's words in bold."""
    toks = re.findall(r"\S+|\s+", text)
    first = next((i for i, t in enumerate(toks) if doc_ask.stem(re.sub(r"\W", "", t)) in words), 0)
    start = max(0, first - 30)
    s, n = [], 0
    for t in toks[start:]:
        if n > limit:
            s.append("…")
            break
        n += len(t)
        key = doc_ask.stem(re.sub(r"\W", "", t))
        s.append(f"<b>{html.escape(t)}</b>" if t.strip() and key in words else html.escape(t))
    return ("…" if start else "") + "".join(s)
