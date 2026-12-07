"""Ask the book (Phase 91): a question about the open book or PDF, answered from its own pages, with the pages it
came from – so you can check it.

1. **Find** – the book's text in passages of about 120 words (with their page), ranked for the question by BM25
   (the ranking search engines use: rare words of the question count more, a passage stuffed with one word
   doesn't win), words matched by their stem ("running" finds "run"). Instant, offline, needs no AI – without
   one, the best passages are the answer, each with its page.
2. **Answer** – the best passages (about 2,000 words) go to an AI with the question and the rule to answer only
   from them and to name the pages: the model on this PC (llama.cpp – the AI reader's Qwen, nothing leaves the
   PC) or Google Gemini with your free key (the passages are sent to Google – only after you agreed). The answer
   arrives word by word, so nothing waits in silence.

The page numbers in an answer ("p. 12") are links in the Reader.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field

PASSAGE_WORDS = 120
CONTEXT_WORDS = 2000
STOP = set("""a an the and or but if then so of to in on at by for with from as is are was were be been being it its
this that these those there here he she they we you i me my our your their his her them us not no do does did done
have has had will would can could should may might must shall what which who whom whose when where why how all any
each some such than too very just also into out up down over under about after before again more most other own
same only both few nor off once s t don about tell me please book chapter page""".split())


@dataclass
class Passage:
    page: int
    text: str
    terms: Counter = field(default_factory=Counter)
    score: float = 0.0


def stem(w: str) -> str:
    """A light English stem: running → run, studies → study, cities → city, walked → walk."""
    w = w.lower()
    for suf in ("ational", "ization", "fulness", "ousness", "iveness", "ments", "ment", "ness", "ings", "ing",
                "edly", "ies", "ied", "ers", "est", "ed", "es", "ly", "er", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)] + ("y" if suf in ("ies", "ied") else "")
            if suf in ("ing", "ed", "ings") and len(w) > 3 and w[-1] == w[-2] and w[-1] not in "lsz":
                w = w[:-1]                                       # (running → runn → run)
            break
    return w


def terms(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[^\W_]+", text.lower()) if w not in STOP and len(w) > 1]


def passages(pages: list[str]) -> list[Passage]:
    """The book in passages of about PASSAGE_WORDS words, cut at sentence ends where it can, each on its page."""
    out = []
    for pno, text in enumerate(pages):
        sents = re.split(r"(?<=[.!?।])\s+", " ".join(text.split()))
        cur = []
        for s in sents:
            cur.append(s)
            if sum(len(x.split()) for x in cur) >= PASSAGE_WORDS:
                out.append(Passage(pno, " ".join(cur)))
                cur = []
        if cur:
            if out and out[-1].page == pno and sum(len(x.split()) for x in cur) < PASSAGE_WORDS // 3:
                out[-1].text += " " + " ".join(cur)
            else:
                out.append(Passage(pno, " ".join(cur)))
    for p in out:
        p.terms = Counter(terms(p.text))
    return out


class Index:
    """BM25 over a book's passages (made once per book – a 500-page book in about a second)."""

    K1, B = 1.4, 0.75

    def __init__(self, pages: list[str]):
        self.items = passages(pages)
        self.n = len(self.items)
        self.avg = sum(sum(p.terms.values()) for p in self.items) / max(1, self.n)
        df = Counter()
        for p in self.items:
            df.update(p.terms.keys())
        self.idf = {t: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, question: str, k: int = 6) -> list[Passage]:
        q = Counter(terms(question))
        if not q or not self.items:
            return []
        scored = []
        for p in self.items:
            ln = sum(p.terms.values()) or 1
            s = 0.0
            for t, qn in q.items():
                f = p.terms.get(t, 0)
                if f:
                    s += self.idf.get(t, 0) * f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * ln / self.avg))
            if s > 0:
                scored.append((s, p))
        scored.sort(key=lambda x: -x[0])
        best = []
        for s, p in scored[:k]:
            p.score = s
            best.append(p)
        return best


def context(found: list[Passage], limit: int = CONTEXT_WORDS) -> list[Passage]:
    """The best passages up to about `limit` words, in the book's order (an AI reads them more easily so)."""
    keep, words = [], 0
    for p in found:
        n = len(p.text.split())
        if keep and words + n > limit:
            break
        keep.append(p)
        words += n
    return sorted(keep, key=lambda p: (p.page, found.index(p)))


def prompt(question: str, found: list[Passage], title: str = "") -> str:
    parts = "\n\n".join(f"[page {p.page + 1}]\n{p.text}" for p in found)
    return ("You answer questions about a book using only the passages from it below. "
            "Answer in the language of the question, in a few clear sentences. After each fact name its page like "
            "(p. 12). If the passages don't contain the answer, say so plainly – don't guess and don't use outside "
            "knowledge.\n\n"
            f"Book: {title or 'the open book'}\n\nPassages:\n{parts}\n\nQuestion: {question}\nAnswer:")


PAGE_REF = re.compile(r"\(?\b(?:p|pp|page|pages)\.?\s*(\d{1,5})(?:\s*[-–,]\s*(\d{1,5}))?\)?", re.I)


def pages_cited(answer: str) -> list[int]:
    """The pages an answer names (1-based, as written)."""
    out = []
    for m in PAGE_REF.finditer(answer):
        for g in m.groups():
            if g and int(g) not in out:
                out.append(int(g))
    return out


# ------------------------------------------------------------------ the AIs (streamed – word by word)
def ask_local(server, text: str, on_text, stop=None, max_tokens: int = 700) -> str:
    """The model on this PC (a running vlm.Server); on_text(piece) as it comes. Returns the whole answer."""
    import httpx
    body = {"messages": [{"role": "user", "content": text}], "temperature": 0.2, "max_tokens": max_tokens,
            "stream": True, "chat_template_kwargs": {"enable_thinking": False}}
    headers = {"Authorization": f"Bearer {server.key_}"} if server.key_ else None
    out = []
    with httpx.stream("POST", server.url + "/v1/chat/completions", json=body, timeout=600, trust_env=False,
                      headers=headers) as r:
        if r.status_code != 200:
            raise RuntimeError(f"the AI on this PC refused ({r.status_code})")
        for line in r.iter_lines():
            if stop is not None and stop.is_set():
                break
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                piece = json.loads(data)["choices"][0]["delta"].get("content") or ""
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            if piece:
                out.append(piece)
                on_text(piece)
    return "".join(out)


def ask_gemini(key: str, model: str, text: str, on_text, stop=None) -> str:
    """Google Gemini with the user's free key (streamed)."""
    import httpx
    from .ai_reader import DEFAULT_GEMINI, GEMINI_URL
    model = (model or DEFAULT_GEMINI).removeprefix("models/")
    url = f"{GEMINI_URL}/models/{model}:streamGenerateContent?alt=sse"
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900}}
    out = []
    with httpx.stream("POST", url, json=body, timeout=120, headers={"x-goog-api-key": key}) as r:
        if r.status_code != 200:
            r.read()
            from .ai_reader import _err_text
            raise RuntimeError(_err_text(r))
        for line in r.iter_lines():
            if stop is not None and stop.is_set():
                break
            if not line.startswith("data:"):
                continue
            try:
                cand = json.loads(line[5:])["candidates"][0]
                piece = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            if piece:
                out.append(piece)
                on_text(piece)
    return "".join(out)
