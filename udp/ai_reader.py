"""Reading handwriting with a vision AI model – free options only.

Why: the offline engine (PP-OCR) reads letter shapes; it can't use the sentence to work out an unclear word,
so fast Indian cursive (court petitions, notes) comes out as "Petision is made fimatide". A vision-language
model reads the way a person does – words in context – and also reads Hindi and Bengali handwriting.

Two free ways, chosen by the user (nothing is paid, no graphics-card setup):
  * "local"  – a small open model (Apache-2.0) run on this PC by llama.cpp (see vlm.py): downloaded once,
               then offline and private – the page never leaves the PC. A graphics card is used if there is
               one (any make, through its normal driver); otherwise the CPU.
  * "gemini" – Google Gemini with the user's own free API key from Google AI Studio (no card needed).
               The most accurate free option. The page picture is sent to Google; on the free tier Google
               may use it to improve its products – the app says so and asks before the first use.

The offline engine still runs first: it finds *where* each line is (needed for the searchable PDF and the
check window) and its rough reading helps the AI keep the same line breaks. The AI's lines are then
matched to those places (align()), or – reading line by line – each line is cut out and read on its own.
Words the AI isn't sure of are marked {{word}} (Gemini says so itself; for the model on this PC its own
token probabilities decide) and are shown for checking – everything else is trusted.

The exact prompts are in PROMPT / HINT / LINE_PROMPT below and documented in PROMPTS.md.
"""
from __future__ import annotations

import base64
import difflib
import json
import os
import re
import time

LANGUAGES = {
    "English": "in English",
    "Hindi": "in Hindi (Devanagari script)",
    "Bengali": "in Bengali (Bangla script)",
    "Mixed": "in English mixed with Hindi and/or Bengali",
}

PROMPT = """You are an expert at reading handwriting. The picture is a scanned page of handwritten notes {lang}.
Transcribe it exactly as written, line by line from top to bottom.

Rules:
- One entry per written line, in the same order as on the page. Keep the writer's line breaks: don't join or split lines.
- Read every word in the context of its sentence. When letters are unclear, choose the word that makes sense there (legal, technical and Indian names and terms included).
- Keep the writer's own words, names, numbers, dates, abbreviations and punctuation (for example "Sec. 5(2)" or "Rs. 1,500/-"). Don't translate, summarise, correct grammar or add anything that isn't written.
- Include headings, numbering, dates and margin notes. Leave out words that are crossed out.
- Write Hindi in Devanagari and Bengali in Bengali script, exactly as written; a line that mixes languages stays mixed.
- If, even with the context, you are not sure of a word, write your best guess inside double curly brackets, like {{{{word}}}}. Write a word you can't read at all as {{{{?}}}}.

Answer with JSON only, in this form: {{"lines": ["first line", "second line"]}}"""

HINT = """A basic OCR program found {n} lines on this page. Its rough reading is below. It is often wrong – use it only to see where each line starts and ends, never to copy its mistakes:
{draft}"""

HINT_COUNT = "A basic OCR program found about {n} written lines on this page."

LINE_PROMPT = """This picture is one line cut out of a handwritten page {lang}. Transcribe the handwriting exactly as written: the same words, spelling, numbers, abbreviations and punctuation. Read each word in the context of the sentence; when letters are unclear, choose the word that makes sense there. Keep the original script and don't translate. Ignore bits of letters cut off at the top or bottom edge – they belong to the lines above and below."""


UNMATCHED = 0.0             # (a word not found among the tokens: shown for checking)
LOCAL_DOUBT = 0.7          # a word the model on this PC wrote with a lower probability is shown for checking
#                            (measured with Qwen 3.5 4B: marks 83 % of its wrong words, and 24 % of the right ones)

LOCAL_SIDE = 1600          # pixels on the long side sent to a model on this PC (more = much slower on a CPU)
ONLINE_SIDE = 3000

LINES_SCHEMA = {"type": "object", "properties": {"lines": {"type": "array", "items": {"type": "string"}}},
                "required": ["lines"]}
DEFAULT_GEMINI = "gemini-flash-latest"   # Google's alias for its current Flash model (free tier)
GEMINI_URL = os.environ.get("UDP_GEMINI_URL") or "https://generativelanguage.googleapis.com/v1beta"  # (tests)


class AiReaderError(RuntimeError):
    """A problem the user has to fix (no key, model not downloaded…) – reading stops."""


class AiPageError(RuntimeError):
    """This page couldn't be read by the AI (network hiccup, odd answer) – the offline reading is kept."""


# ====================================================================== prompt
def build_prompt(language: str, draft: list[str]) -> str:
    text = PROMPT.format(lang=LANGUAGES.get(language, LANGUAGES["English"]))
    draft = [d for d in draft if d.strip()]
    if draft and language == "English":
        hint = HINT.format(n=len(draft), draft="\n".join(f"{i}. {d}" for i, d in enumerate(draft, 1)))
    elif draft:
        hint = HINT_COUNT.format(n=len(draft))     # (its Latin-letter guesses at Hindi/Bengali only mislead)
    else:
        hint = ""
    return text + ("\n\n" + hint if hint else "")


def parse_lines(answer: str) -> list[str]:
    """The model's answer -> lines. JSON is asked for; a plain-text answer is taken line by line."""
    t = (answer or "").strip()
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S).strip()          # (a "thinking" model's notes)
    m = re.search(r"```(?:json)?\s*(.*?)```", t, flags=re.S)
    if m:
        t = m.group(1).strip()
    data = None
    try:
        data = json.loads(t)
    except ValueError:
        i, j = t.find("{"), t.rfind("}")
        if 0 <= i < j:
            try:
                data = json.loads(t[i:j + 1])
            except ValueError:
                data = None
    if data is None and re.search(r'"lines"\s*:\s*\[', t):   # (an answer cut off at the length limit:
        body = t[re.search(r'"lines"\s*:\s*\[', t).end():]   #  keep every line that was complete)
        data = []
        for m2 in re.finditer(r'"((?:[^"\\]|\\.)*)"\s*(?=[,\]])', body):
            try:
                data.append(json.loads('"' + m2.group(1) + '"'))
            except ValueError:
                pass
    if isinstance(data, dict):
        data = data.get("lines", data.get("text"))
    if isinstance(data, str):
        data = data.splitlines()
    if isinstance(data, list):
        lines = [str(x.get("text", "") if isinstance(x, dict) else x) for x in data]
    else:
        lines = [ln for ln in t.splitlines() if not ln.strip().startswith(("{", "}", "[", "]"))]
    return [" ".join(ln.split()) for ln in lines if ln and ln.strip()]


def split_marks(line: str) -> list[tuple[str, bool]]:
    """'is made {{bonafide}}, and' -> [(is, False), (made, False), (bonafide,, True), (and, False)].
    Words are what the spaces separate (punctuation stays with its word); a word with any part marked is
    doubtful; a mark may cover several words ("{{two words}}")."""
    out = []
    inside = False
    for piece in line.split():
        doubt = inside or "{{" in piece
        opens, closes = piece.rfind("{{"), piece.rfind("}}")
        if opens > closes:
            inside = True
        elif closes >= 0:
            inside = False
        word = piece.replace("{{", "").replace("}}", "")
        if word:
            out.append((word, doubt))
    return out


# ====================================================================== sending a picture
def _jpeg(img, max_side: int) -> bytes:
    import cv2
    h, w = img.shape[:2]
    if max(h, w) > max_side:
        k = max_side / max(h, w)
        img = cv2.resize(img, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise AiPageError("couldn't prepare the page picture")
    return buf.tobytes()


def _client(timeout: float):
    import ssl

    import httpx
    # Windows' certificate store (as for the model downloads): antivirus programs that check HTTPS add theirs there
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0), trust_env=True,
                        verify=ssl.create_default_context())


# ---------------------------------------------------------------------- the AI on this PC (llama.cpp)
def ask_local(server, png: bytes, prompt: str, max_tokens: int = 3072, schema: bool = True):
    """Ask the model running on this PC. Returns (answer text, [(token, probability), …])."""
    from .vlm import VlmError
    fmt = {"type": "json_schema", "json_schema": {"name": "lines", "schema": LINES_SCHEMA}} if schema else None
    try:
        return server.ask(png, prompt, max_tokens=max_tokens, response_format=fmt)
    except VlmError as e:
        raise AiPageError(str(e)) from None


# ---------------------------------------------------------------------- Google Gemini (free key)
def _err_text(r) -> str:
    try:
        j = r.json()
        e = j.get("error")
        if isinstance(e, dict):
            return str(e.get("message", ""))[:300]
        return str(e or j)[:300]
    except ValueError:
        return r.text[:300]


def _retry_delay(r) -> float:
    try:
        for d in r.json()["error"].get("details", []):
            if "retryDelay" in d:
                return float(str(d["retryDelay"]).rstrip("s"))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return 0.0


def gemini_models(key: str) -> list[str]:
    """Models this key may use for reading pictures (Gemini ones that can generate content)."""
    import httpx
    if not key:
        raise AiReaderError("Enter your free Gemini API key first.")
    try:
        with _client(20) as c:
            r = c.get(GEMINI_URL + "/models", headers={"x-goog-api-key": key}, params={"pageSize": 200})
    except httpx.HTTPError as e:
        raise AiReaderError(f"Couldn't reach Google ({e.__class__.__name__}) – check the internet connection.") \
            from None
    if r.status_code in (400, 401, 403):
        raise AiReaderError("Google didn't accept this API key: " + _err_text(r))
    if r.status_code >= 400:
        raise AiReaderError("Google: " + _err_text(r))
    names = []
    for m in r.json().get("models", []):
        n = str(m.get("name", "")).removeprefix("models/")
        if "generateContent" in m.get("supportedGenerationMethods", []) and n.startswith("gemini") \
                and not re.search(r"embedding|tts|image-generation|native-audio|live", n):
            names.append(n)
    return names


def ask_gemini(key: str, model: str, jpeg: bytes, prompt: str, timeout: float = 300, stop=None,
               sleep=time.sleep) -> str:
    import httpx
    if not key:
        raise AiReaderError("Enter your free Gemini API key in AI reader settings.")
    model = (model or DEFAULT_GEMINI).removeprefix("models/")
    gen = {"responseMimeType": "application/json",
           "responseSchema": {"type": "OBJECT", "properties": {"lines": {"type": "ARRAY", "items": {"type": "STRING"}}},
                              "required": ["lines"]},
           "mediaResolution": "MEDIA_RESOLUTION_HIGH"}
    body = {"contents": [{"role": "user", "parts": [
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
        {"text": prompt}]}], "generationConfig": gen}
    url = f"{GEMINI_URL}/models/{model}:generateContent"
    waits = 0
    for attempt in range(6):
        try:
            with _client(timeout) as c:
                r = c.post(url, headers={"x-goog-api-key": key}, json=body)
        except httpx.TimeoutException:
            raise AiPageError("Google took too long to answer for this page") from None
        except httpx.HTTPError as e:
            if attempt < 2:
                sleep(3)
                continue
            raise AiPageError(f"couldn't reach Google ({e.__class__.__name__})") from None
        if r.status_code == 200:
            return _gemini_text(r)
        msg = _err_text(r)
        low = msg.lower()
        if r.status_code == 400 and "mediaresolution" in low.replace("_", "").replace(" ", "") \
                and "mediaResolution" in gen:
            gen.pop("mediaResolution")                # (a model that doesn't take this setting)
            continue
        if r.status_code in (400, 401, 403) and ("api key" in low or "api_key" in low or "permission" in low
                                                  or r.status_code in (401, 403)):
            raise AiReaderError("Google didn't accept the API key: " + msg)
        if r.status_code == 400 and "location" in low:
            raise AiReaderError("Google: " + msg)
        if r.status_code == 404:
            raise AiReaderError(f"Google doesn't offer the model “{model}” to this key – pick another one in "
                                "AI reader settings (List models).")
        if r.status_code == 429:
            if "per day" in low or "perday" in r.text.lower() or "daily" in low:
                raise AiReaderError("Today's free Gemini limit is used up – it resets tomorrow (Pacific time). "
                                    "Meanwhile use the AI on this PC or the offline reader.")
            delay = min(65.0, _retry_delay(r) or 20.0)
            waits += 1
            if waits > 3:
                raise AiReaderError("Google keeps saying “too many requests” – the free limit is reached for now. "
                                    "Try again later.")
            _sleep_or_stop(delay + 1, stop, sleep)
            continue
        if r.status_code >= 500 and attempt < 4:
            _sleep_or_stop(4 * (attempt + 1), stop, sleep)
            continue
        raise AiPageError(f"Google: {msg or r.status_code}")
    raise AiPageError("Google didn't answer properly after several tries")


def _sleep_or_stop(seconds: float, stop, sleep):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        sleep(min(1.0, max(0.0, end - time.monotonic())))
        if sleep is not time.sleep:                    # (tests: no real waiting)
            return


def _gemini_text(r) -> str:
    try:
        j = r.json()
    except ValueError:
        raise AiPageError("Google gave an answer the app couldn't read") from None
    fb = j.get("promptFeedback") or {}
    if fb.get("blockReason"):
        raise AiPageError(f"Google refused this page ({fb['blockReason']})")
    cands = j.get("candidates") or []
    if not cands:
        raise AiPageError("Google gave no answer for this page")
    c0 = cands[0]
    parts = (c0.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise AiPageError(f"Google gave an empty answer ({c0.get('finishReason', '?')})")
    return text


# ====================================================================== putting the lines in their places
def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", t.lower())


def _match_order(ai: list[str], det: list, latin: bool) -> list:
    """For each AI line the index of the detected line it belongs to (or None). Keeps the order."""
    m, n = len(ai), len(det)
    if not m:
        return []
    if m == n and not latin:
        return list(range(m))                      # (no letters to compare: trust the order)
    if not n:
        return [None] * m
    maxw = max((d.box[2] - d.box[0]) for d in det) or 1.0
    maxl = max(len(a) for a in ai) or 1

    def sim(i, j):
        if latin:
            a, b = _norm(ai[i]), _norm(det[j].text)
            s = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0
        else:
            s = 0.0
        la, lb = len(ai[i]) / maxl, (det[j].box[2] - det[j].box[0]) / maxw
        shape = min(la, lb) / max(la, lb, 1e-6)
        place = 1 - min(1.0, abs((i + 0.5) / m - (j + 0.5) / n) * 3)
        # a pairing has to earn its place: below 0.3 alike, the AI line is better put between its neighbours
        return ((0.7 * s + 0.15 * shape + 0.15 * place) if latin else (0.5 * shape + 0.5 * place)) - 0.3
    # best order-keeping pairing (like lining up two lists of sentences)
    score = [[0.0] * (n + 1) for _ in range(m + 1)]
    move = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            options = (score[i - 1][j - 1] + sim(i - 1, j - 1), score[i - 1][j], score[i][j - 1])
            k = max(range(3), key=lambda x: options[x])
            score[i][j], move[i][j] = options[k], k
        move[i][0] = 1
    for j in range(1, n + 1):
        move[0][j] = 2
    out: list = [None] * m
    i, j = m, n
    while i > 0 and j > 0:
        k = move[i][j]
        if k == 0:
            out[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif k == 1:
            i -= 1
        else:
            j -= 1
    return out


def align(ai_lines: list[str], det: list, img_w: int, img_h: int, latin: bool = True) -> list:
    """The AI's lines (text) placed where the offline engine found the writing (boxes) -> handwriting.Line list.
    Words the AI marked {{like this}} are the doubtful ones."""
    from .handwriting import Line, Word
    order = _match_order(ai_lines, det, latin)
    left = min((d.box[0] for d in det), default=img_w * 0.05)
    right = max((d.box[2] for d in det), default=img_w * 0.95)
    boxes: list = []
    for i, j in enumerate(order):
        if j is not None:
            boxes.append(tuple(det[j].box))
            continue
        # a line the engine didn't find: between the lines around it
        prev = next((det[order[k]].box for k in range(i - 1, -1, -1) if order[k] is not None), None)
        nxt = next((det[order[k]].box for k in range(i + 1, len(order)) if order[k] is not None), None)
        hgt = ((prev[3] - prev[1]) if prev else (nxt[3] - nxt[1]) if nxt else img_h / max(25, len(ai_lines) * 2))
        y0 = prev[3] + 2 if prev else (max(0.0, nxt[1] - hgt - 2) if nxt else img_h * 0.05 + i * hgt * 1.5)
        boxes.append((left, y0, right, min(img_h, y0 + hgt)))
    out = []
    for i, text in enumerate(ai_lines):
        marks = split_marks(text)
        if not marks:
            continue
        box = boxes[i]
        j = order[i]
        dwords = det[j].words if j is not None else []
        if len(dwords) == len(marks) and all(w.box for w in dwords):
            wboxes = [tuple(w.box) for w in dwords]
        else:                                          # spread the words over the line by their length
            total = sum(len(w) + 1 for w, _d in marks)
            x, wboxes = box[0], []
            for w, _d in marks:
                x1 = x + (box[2] - box[0]) * (len(w) + 1) / total
                wboxes.append((x, box[1], x1 - (box[2] - box[0]) / total * 0.6, box[3]))
                x = x1
        words = [Word(w, 0.5 if d else 0.99, b) for (w, d), b in zip(marks, wboxes)]
        out.append(Line(" ".join(w for w, _d in marks), min(w.score for w in words), box, words))
    return out


# ====================================================================== how sure the model on this PC was
def word_probs(tokens: list, lines: list[str], start_after: str = "") -> list[list[float]]:
    """For each line, each word's probability = the lowest of the tokens that wrote it (llama.cpp gives the
    probability of every token it chose). Tokens are (bytes or text, probability): the exact bytes matter – a
    Hindi or Bengali letter is often split between two tokens. A word that can't be found counts as unsure."""
    if not tokens:
        return [[1.0] * len(split_marks(line)) for line in lines]   # (no probabilities at all: nothing to go by)
    blobs = [t if isinstance(t, (bytes, bytearray)) else str(t).encode() for t, _p in tokens]
    data = b"".join(blobs)
    raw = data.decode("utf-8", "replace")
    # byte offset -> text offset
    starts, pos = [], 0
    for ch in raw:
        starts.append(pos)
        pos += len(ch.encode("utf-8")) if ch != "\ufffd" else 1
    import bisect
    spans, b = [], 0
    for blob, (_t, p) in zip(blobs, tokens):
        a0 = bisect.bisect_right(starts, b) - 1
        a1 = bisect.bisect_left(starts, b + len(blob))
        spans.append((max(0, a0), a1, p))
        b += len(blob)
    cursor = raw.find(start_after) + len(start_after) if start_after and start_after in raw else 0
    out = []
    for line in lines:
        probs = []
        for w, _d in split_marks(line):
            i, n = _find_word(raw, w, cursor)
            if i < 0:
                probs.append(UNMATCHED)           # (can't tell how sure it was: better shown for checking)
                continue
            cursor = i + n
            probs.append(min([p for a, z, p in spans if a < i + n and i < z] or [1.0]))
        out.append(probs)
    return out


def _wordch(c: str) -> bool:
    import unicodedata
    return c.isalnum() or unicodedata.category(c).startswith("M")    # (Indian vowel signs are marks)


def _find_word(raw: str, w: str, start: int) -> tuple[int, int]:
    """Where `w` stands as a whole word in `raw` (not inside another word), from `start`: (index, length);
    (-1, 0) if nowhere. Also finds it written with JSON escapes (\\" or \\uXXXX)."""
    forms = [w]
    esc = json.dumps(w)[1:-1]
    if esc != w:
        forms.append(esc)
    asc = json.dumps(w, ensure_ascii=True)[1:-1]
    if asc not in forms:
        forms.append(asc)
    best = (-1, 0)
    for f in forms:
        i = raw.find(f, start)
        while i >= 0:
            before = raw[i - 1] if i > 0 else " "
            after = raw[i + len(f)] if i + len(f) < len(raw) else " "
            if not (_wordch(before) or _wordch(after)) or not _wordch(f[0]):
                if best[0] < 0 or i < best[0]:
                    best = (i, len(f))
                break
            i = raw.find(f, i + 1)
    return best


def _mark_unsure(lines: list[str], probs: list[list[float]], limit: float) -> list[str]:
    """Words the model wrote with low probability get the same {{…}} mark as words it said it wasn't sure of."""
    out = []
    for line, ps in zip(lines, probs):
        parts = []
        for (w, d), p in zip(split_marks(line), ps):
            parts.append("{{" + w + "}}" if d or p < limit else w)
        out.append(" ".join(parts))
    return out


# ====================================================================== one page
def _crop(img, box, pad_v: float = 0.15, pad_h: float = 0.6):
    h, w = img.shape[:2]
    x0, y0, x1, y1 = box
    lh = max(8.0, y1 - y0)
    a, b = int(max(0, x0 - pad_h * lh)), int(max(0, y0 - pad_v * lh))
    c, d = int(min(w, x1 + pad_h * lh)), int(min(h, y1 + pad_v * lh))
    return img[b:d, a:c]


def _png(img, max_h: int = 160, max_w: int = 2400) -> bytes:
    import cv2
    h, w = img.shape[:2]
    k = min(1.0, max_h / max(1, h), max_w / max(1, w))
    if k < 1.0:
        img = cv2.resize(img, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise AiPageError("couldn't prepare the line picture")
    return buf.tobytes()


def line_prompt(language: str) -> str:
    # (no "text before this line" as context: measured on real pages, small models then repeated earlier lines)
    return LINE_PROMPT.format(lang=LANGUAGES.get(language, LANGUAGES["English"])) + \
        "\nAnswer with the text of this line only."


def read_lines_one_by_one(img, det: list, language: str, server, stop=None, progress=None) -> list[str]:
    """Each line the offline engine found, cut out and read on its own."""
    from .vlm import clean
    out = []
    for i, d in enumerate(det):
        if stop is not None and stop.is_set():
            raise InterruptedError("Stopped")
        crop = _crop(img, d.box)
        if crop.size == 0:
            out.append("")
            continue
        prompt = "OCR:" if _paddle(server) else line_prompt(language)
        text, toks = ask_local(server, _png(crop), prompt, max_tokens=320, schema=False)
        text = " ".join(clean(text).split())
        probs = word_probs(toks, [text])[0]
        marked = _mark_unsure([text], [probs], LOCAL_DOUBT)[0]
        if getattr(server, "last_finish", "") == "length" and marked:
            marked = "{{" + text + "}}"                 # (cut off at the length limit: check it)
        out.append(marked)
        if progress:
            progress((i + 1) / max(1, len(det)))
    return out


def _copied_the_hint(lines: list[str], draft: list[str], language: str) -> bool:
    """A small model sometimes hands back the offline engine's rough reading (sent as a hint) unchanged – seen in
    the test with Qwen 3.5 2B. That is not a reading."""
    if language != "English" or not draft:
        return False
    a = _norm(" ".join(lines).replace("{{", "").replace("}}", ""))
    b = _norm(" ".join(draft))
    return bool(a and b) and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.97   # (nearly the same)


def _paddle(server) -> bool:
    from .vlm import MODELS
    m = MODELS.get(getattr(server, "key", ""))
    return bool(m and m.style == "paddle")


def read_page(img, det: list, reader: str, language: str = "English", *, server=None, mode: str = "page",
              gemini_model: str = "", api_key: str = "", stop=None, progress=None) -> list:
    """img: the page picture (as the offline engine read it, already turned upright); det: its lines.
    reader "local" = the model on this PC (server: a running vlm.Server); mode "page" = the whole page at once,
    "lines" = line by line. Returns lines (handwriting.Line). Raises AiReaderError (stop everything) or
    AiPageError (keep the offline reading for this page)."""
    h, w = img.shape[:2]
    latin = language == "English"
    if reader == "local":
        if server is None:
            raise AiReaderError("The AI on this PC isn't running")
        if mode == "lines" and det:
            texts = read_lines_one_by_one(img, det, language, server, stop, progress)
            return [ln for ln in _place_one_by_one(texts, det)]
        if _paddle(server):                       # (this model knows only its own task word)
            answer, toks = ask_local(server, _jpeg(img, LOCAL_SIDE), "OCR:", schema=False)
            lines = [" ".join(ln.split()) for ln in answer.splitlines() if ln.strip()]
        else:
            answer, toks = ask_local(server, _jpeg(img, LOCAL_SIDE), build_prompt(language, [d.text for d in det]))
            lines = parse_lines(answer)
            if _copied_the_hint(lines, [d.text for d in det], language):
                raise AiPageError("the AI only repeated the rough reading instead of reading the page")
        lines = _mark_unsure(lines, word_probs(toks, lines, start_after="[" if not _paddle(server) else ""),
                             LOCAL_DOUBT)
        if getattr(server, "last_finish", "") == "length" and lines:
            lines[-1] = "{{" + lines[-1].replace("{{", "").replace("}}", "") + "}}"   # (cut off: check it)
    elif reader == "gemini":
        answer = ask_gemini(api_key, gemini_model or DEFAULT_GEMINI, _jpeg(img, ONLINE_SIDE),
                            build_prompt(language, [d.text for d in det]), stop=stop)
        lines = parse_lines(answer)
    else:
        raise AiReaderError(f"unknown reader {reader}")
    if not lines:
        if det:
            raise AiPageError("the AI found no writing on this page")
        return []
    return align(lines, det, w, h, latin=latin)


def _place_one_by_one(texts: list[str], det: list) -> list:
    """Line-by-line reading: each text belongs to the line it was cut from."""
    from .handwriting import Line, Word
    out = []
    for text, d in zip(texts, det):
        marks = split_marks(text)
        if not marks:
            continue
        box = tuple(d.box)
        if len(d.words) == len(marks) and all(x.box for x in d.words):
            wboxes = [tuple(x.box) for x in d.words]
        else:
            total = sum(len(m) + 1 for m, _d in marks)
            x, wboxes = box[0], []
            for m, _d in marks:
                x1 = x + (box[2] - box[0]) * (len(m) + 1) / total
                wboxes.append((x, box[1], x1 - (box[2] - box[0]) / total * 0.6, box[3]))
                x = x1
        words = [Word(m, 0.5 if dd else 0.99, b) for (m, dd), b in zip(marks, wboxes)]
        out.append(Line(" ".join(m for m, _d in marks), min(x.score for x in words), box, words))
    return out
