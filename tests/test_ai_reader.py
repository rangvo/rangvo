"""AI handwriting reader: the free model on this PC (llama.cpp's llama-server) and Gemini (free key) readers,
against local stand-ins that answer like the real services (their documented request / answer formats).

The real models can't be reached from the build machine, so these tests check everything around them: what is
sent (picture, prompt, settings), how answers and errors are handled, and how the lines are put in place."""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf as fitz
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from udp import ai_reader as ai  # noqa: E402
from udp import handwriting as hw  # noqa: E402

DATA = Path(__file__).parent / "data" / "handwriting"
needs_engine = pytest.mark.skipif(not hw.available(), reason="rapidocr / onnxruntime not installed")
TRUE_1 = ["This is a handwritten text recognition", "pipeline that operates on scanned pages",
          "and applies the following {{operations:}}", "Detect words", "Read words"]


class Fake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen: list = []
    script: dict = {}          # path-key -> list of (status, body) to answer in turn (last one repeats)
    files: dict = {}           # name -> bytes served under /files/

    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _file(self, name):
        data = Fake.files.get(name)
        if data is None:
            return self._send(404, {"error": "no such file"})
        rng = self.headers.get("Range")
        start = int(rng.split("=")[1].split("-")[0]) if rng else 0
        part = data[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(part)))
        self.end_headers()
        self.wfile.write(part)

    def _next(self, key, default):
        q = Fake.script.get(key)
        if not q:
            return default
        return q.pop(0) if len(q) > 1 else q[0]

    def do_GET(self):
        Fake.seen.append(("GET", self.path, dict(self.headers), None))
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if self.path.startswith("/files/"):                         # downloads (llama.cpp, models)
            return self._file(self.path[len("/files/"):])
        if self.path.startswith("/v1beta/models?") or self.path == "/v1beta/models":
            if self.headers.get("x-goog-api-key") != "good-key":
                return self._send(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid "
                                                  "API key.", "status": "INVALID_ARGUMENT"}})
            return self._send(200, {"models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.seen.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/v1/chat/completions":
            st, ans = self._next("llama", (None, None))
            if st is not None and st != 200:
                return self._send(st, ans)
            if ans is None:                                           # page: JSON lines; one line: plain text
                ans = {"lines": TRUE_1} if body.get("response_format") else "Detect words"
            text = (ans if isinstance(ans, str) else json.dumps(ans)).replace("{{", "").replace("}}", "")
            low = [(m.start(), m.end()) for m in __import__("re").finditer(r"operations", text)]
            pieces = [(m.start(), m.group()) for m in __import__("re").finditer(r"\s*[^\s\"]+|\s*\"", text)]
            toks = [{"token": t, "logprob": -2.0 if any(a < i + len(t) and i < b for a, b in low) else -0.01}
                    for i, t in pieces]                               # word "tokens"; "operations" unsure
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": text},
                                                 "logprobs": {"content": toks}}]})
        if self.path.startswith("/v1beta/models/") and self.path.endswith(":generateContent"):
            if self.headers.get("x-goog-api-key") != "good-key":
                return self._send(400, {"error": {"code": 400, "message": "API key not valid. Please pass a valid "
                                                  "API key.", "status": "INVALID_ARGUMENT"}})
            st, ans = self._next("gemini", (200, {"lines": TRUE_1}))
            if st != 200:
                return self._send(st, ans)
            return self._send(200, {"candidates": [{"content": {"role": "model", "parts": [
                {"text": "thinking about it", "thought": True}, {"text": json.dumps(ans)}]},
                "finishReason": "STOP"}]})
        return self._send(404, {"error": "not found"})


@pytest.fixture(scope="module")
def fake():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    old = ai.GEMINI_URL
    ai.GEMINI_URL = url + "/v1beta"
    os.environ["UDP_GEMINI_URL"] = url + "/v1beta"              # (for the helper process too)
    yield url
    ai.GEMINI_URL = old
    os.environ.pop("UDP_GEMINI_URL", None)
    srv.shutdown()


@pytest.fixture(autouse=True)
def _clean():
    Fake.seen.clear()
    Fake.script.clear()


# ---------------------------------------------------------------------- the prompt and the answer
def test_prompt_asks_for_context_reading_and_marks():
    p = ai.build_prompt("English", ["H.2hos Petision is made", "", "graciourhy be fleased"])
    assert "context" in p and "{{word}}" in p and "{{?}}" in p and '{"lines": [' in p
    assert "1. H.2hos Petision is made" in p and "2. graciourhy be fleased" in p and "found 2 lines" in p
    h = ai.build_prompt("Hindi", ["junk ltrs"])
    assert "Devanagari" in h and "junk" not in h and "about 1 written lines" in h
    assert "Bangla" in ai.build_prompt("Bengali", [])


@pytest.mark.parametrize("answer", [
    '{"lines": ["a b", "c"]}',
    '```json\n{"lines": ["a b", "c"]}\n```',
    'Here you go: {"lines": ["a  b", "c"]} hope it helps',
    '<think>hmm</think>{"lines": [{"text": "a b"}, {"text": "c"}]}',
    '{"text": "a b\\nc"}',
    'a b\nc',
])
def test_answers_in_any_usual_shape_are_understood(answer):
    assert ai.parse_lines(answer) == ["a b", "c"]


def test_doubt_marks():
    assert ai.split_marks("is made {{bonafide}} and {{two words}} {{?}}") == [
        ("is", False), ("made", False), ("bonafide", True), ("and", False), ("two", True), ("words", True),
        ("?", True)]
    # punctuation stays with its word; a mark inside a word makes the whole word doubtful
    assert ai.split_marks("is made {{bonafide}}, and") == [("is", False), ("made", False), ("bonafide,", True),
                                                            ("and", False)]
    assert ai.split_marks("(Sec. {{5(2)}}) bona{{fide}}") == [("(Sec.", False), ("5(2))", True), ("bonafide", True)]
    assert ai.split_marks("{{प्रार्थना}}।") == [("प्रार्थना।", True)]


def test_an_answer_cut_off_at_the_length_limit_keeps_its_complete_lines():
    assert ai.parse_lines('{"lines": ["a b", "c \\"d\\"", "cut of') == ["a b", 'c "d"']


# ---------------------------------------------------------------------- putting lines in place
def _det(rows):
    return [hw.Line(t, 0.9, box, [hw.Word(w, 0.9, (box[0] + i * 50, box[1], box[0] + i * 50 + 40, box[3]))
                                  for i, w in enumerate(t.split())]) for t, box in rows]


def test_lines_go_to_the_matching_places_even_when_counts_differ():
    det = _det([("H.2hos Petision is made fimatide", (10, 10, 600, 40)),
                ("~~", (500, 45, 520, 55)),                                 # a speck the engine took for text
                ("Itis mhere fove Prayid thars", (10, 60, 560, 90)),
                ("graciourhy be fleased to direet", (10, 110, 580, 140))])
    lines = ai.align(["H. 2. This Petition is made bonafide", "It is therefore prayed that",
                      "a line the engine missed", "graciously be pleased to direct"], det, 700, 300)
    assert [ln.box[1] for ln in lines[:2]] == [10, 60] and lines[3].box[1] == 110
    assert 90 <= lines[2].box[1] < 110 and lines[2].box[3] <= 300                 # in the gap between
    one = ai.align(["It is {{therefore}} prayed that"], det[2:3], 700, 300)[0]
    assert [w.box for w in one.words] == [w.box for w in det[2].words]          # same word count: exact places
    assert one.doubtful and [w.doubtful for w in one.words] == [False, False, True, False, False]
    hi = ai.align(["यह याचिका", "दूसरी पंक्ति लंबी है"], _det([("ab", (0, 0, 200, 30)), ("abcd ef", (0, 50, 500, 80))]),
                  600, 200, latin=False)
    assert [ln.box[1] for ln in hi] == [0, 50] and hi[0].text == "यह याचिका"
    assert ai.align(["only text"], [], 600, 800)[0].box[2] <= 600              # nothing detected: still placed


# ---------------------------------------------------------------------- the model on this PC (llama.cpp)
def _ready_model(key="qwen3.5-4b"):
    from udp import vlm
    for f in vlm.model_files(key):
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "wb") as fh:
            fh.write(b"GGUF" + b"\0" * 1_100_000)


def test_downloads_resume_and_runtime_unpacks(fake, settings, monkeypatch, tmp_path):
    import io
    import sys
    import tarfile
    import zipfile
    from udp import vlm
    monkeypatch.setattr(vlm, "_GH", fake + "/files/{name}")
    monkeypatch.setattr(vlm, "_HF", fake + "/files/{file}")
    monkeypatch.delenv("UDP_LLAMA_SERVER", raising=False)
    name = vlm._runtime_asset()
    buf = io.BytesIO()
    exe = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    if name.endswith(".zip"):
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(exe, b"MZ fake")
    else:
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            info = tarfile.TarInfo(f"llama-{vlm.RUNTIME_TAG}/{exe}")
            info.size = 7
            t.addfile(info, io.BytesIO(b"#!fake\n"))
    Fake.files[name] = buf.getvalue()
    assert not vlm.runtime_ready()
    got = []
    path = vlm.get_runtime(progress=lambda d, t: got.append((d, t)))
    assert os.path.basename(path) == exe and vlm.runtime_ready() and got[-1][0] == got[-1][1]
    m = vlm.MODELS["qwen3.5-2b"]
    Fake.files[m.file] = b"G" * 3_000_000
    Fake.files[m.mmproj] = b"P" * 1_500_000
    gguf, proj = vlm.model_files("qwen3.5-2b")
    os.makedirs(os.path.dirname(gguf), exist_ok=True)
    with open(gguf + ".part", "wb") as f:                     # an earlier download that was cut off
        f.write(b"G" * 1_000_000)
    seen = []
    vlm.get_model("qwen3.5-2b", progress=lambda d, t: seen.append((d, t)))
    assert os.path.getsize(gguf) == 3_000_000 and os.path.getsize(proj) == 1_500_000
    assert open(gguf, "rb").read() == b"G" * 3_000_000             # continued, not doubled
    assert vlm.model_ready("qwen3.5-2b") and "qwen3.5-2b" in vlm.installed_models()
    assert seen[-1][0] == seen[-1][1] == 4_500_000
    reqs = [x for x in Fake.seen if x[1] == "/files/" + m.file]
    assert reqs[-1][2].get("Range") == "bytes=1000000-"
    import threading
    stop = threading.Event()
    stop.set()
    Fake.files["Qwen3.5-4B-Q4_K_M.gguf"] = b"x" * 3_000_000
    with pytest.raises(InterruptedError):
        vlm.get_model("qwen3.5-4b", stop=stop)
    # a damaged download (checksum doesn't match) is deleted, not used
    Fake.files["mmproj-F16.gguf"] = b"Q" * 1_500_000
    with pytest.raises(vlm.VlmError, match="damaged"):
        vlm._download(fake + "/files/mmproj-F16.gguf", str(tmp_path / "x.gguf"), sha256="0" * 64)
    assert not os.path.exists(tmp_path / "x.gguf")
    import hashlib
    vlm._download(fake + "/files/mmproj-F16.gguf", str(tmp_path / "y.gguf"),
                  sha256=hashlib.sha256(b"Q" * 1_500_000).hexdigest())
    # the same file can't be downloaded twice at once (both would write into one .part file)
    vlm._busy.add(str(tmp_path / "z.gguf"))
    with pytest.raises(vlm.VlmError, match="already being downloaded"):
        vlm._download(fake + "/files/mmproj-F16.gguf", str(tmp_path / "z.gguf"))
    vlm._busy.clear()
    vlm.remove_model("qwen3.5-2b")
    assert not vlm.model_ready("qwen3.5-2b")
    with pytest.raises(vlm.VlmError, match="Download failed"):
        vlm.get_model("paddleocr-vl-1.6")


FAKE_SERVER = r"""#!{py}
import json, sys, http.server
a = sys.argv
if "--fail" in open({flag!r}).read():
    print("error: failed to load model: out of memory", flush=True); sys.exit(1)
port = int(a[a.index("--port") + 1])
print("load_tensors: offloaded 33/33 layers to GPU", flush=True)
open({args!r}, "w").write(json.dumps(a[1:]))
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *x): pass
    def _ok(self, obj):
        d = json.dumps(obj).encode(); self.send_response(200); self.send_header("Content-Length", str(len(d)))
        self.end_headers(); self.wfile.write(d)
    def do_GET(self): self._ok({{"status": "ok"}})
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        import os
        key = os.environ["LLAMA_API_KEY"]
        if self.headers.get("Authorization") != "Bearer " + key:
            self.send_response(401); self.send_header("Content-Length", "0"); self.end_headers(); return
        self._ok({{"choices": [{{"message": {{"content": "Read words"}}, "logprobs": {{"content": [
            {{"token": "Read", "logprob": -0.01}}, {{"token": " words", "logprob": -0.01}}]}}}}]}})
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="the stand-in server is a script")
def test_server_starts_answers_and_stops(settings, monkeypatch, tmp_path):
    import sys
    from udp import vlm
    flag, args = tmp_path / "flag.txt", tmp_path / "args.json"
    flag.write_text("")
    exe = tmp_path / "llama-server"
    exe.write_text(FAKE_SERVER.format(py=sys.executable, flag=str(flag), args=str(args)))
    exe.chmod(0o755)
    monkeypatch.setenv("UDP_LLAMA_SERVER", str(exe))
    with pytest.raises(vlm.VlmError, match="isn't downloaded"):
        vlm.Server("qwen3.5-4b").start()
    _ready_model()
    with vlm.Server("qwen3.5-4b", gpu=False) as srv:
        assert srv.url.startswith("http://127.0.0.1:") and "graphics card" in srv.device
        text, toks = srv.ask(b"\x89PNG....", "read")
        assert text == "Read words" and toks[0][0] == b"Read" and toks[0][1] > 0.98
        a = json.loads(args.read_text())
        assert a[a.index("--host") + 1] == "127.0.0.1"                      # only this PC can reach it
        assert "--api-key" not in a and len(srv.key_) >= 20                 # …and only this app may use it
        srv.key_ = "wrong"
        with pytest.raises(vlm.VlmError, match="401"):
            srv.ask(b"x", "read")
        assert "-ngl" in a and a[a.index("-ngl") + 1] == "0" and "--no-webui" in a
        proc = srv.proc
    assert srv.proc is None and proc.poll() is not None                     # stopped
    flag.write_text("--fail")
    with pytest.raises(vlm.VlmError, match="out of memory"):
        vlm.Server("qwen3.5-4b").start(timeout=20)


def test_local_request_page_and_line_by_line(fake):
    import cv2
    from udp import vlm
    img = cv2.imread(str(DATA / "sample_1.png"))
    det = [hw.Line(t, 0.9, (10, 10 + 40 * i, 600, 40 + 40 * i), []) for i, t in
           enumerate(["This is a handwrtten", "pipeline that", "and applies the following operstions", "Detect", "Read"])]
    srv = vlm.Server("qwen3.5-4b", url=fake)
    lines = ai.read_page(img, det, "local", "English", server=srv, mode="page")
    assert [ln.text for ln in lines] == [t.replace("{{", "").replace("}}", "") for t in TRUE_1]
    assert [ln.doubtful for ln in lines] == [False, False, True, False, False]       # (from its probabilities)
    assert [w.text for w in lines[2].words if w.doubtful] == ["operations:"]
    req = [x for x in Fake.seen if x[1] == "/v1/chat/completions"][-1][3]
    assert req["temperature"] == 0 and req["logprobs"] is True
    assert req["response_format"]["json_schema"]["schema"]["properties"]["lines"]["type"] == "array"
    parts = req["messages"][0]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "handwrtten" in parts[1]["text"] and "context" in parts[1]["text"]     # the rough reading as a hint
    # line by line: each line cut out and read on its own
    Fake.seen.clear()
    Fake.script["llama"] = [(200, "This is a handwritten"), (200, "pipeline that"),
                            (200, "and applies the following operations"), (200, "Detect"), (200, "Read")]
    lines = ai.read_page(img, det, "local", "English", server=srv, mode="lines")
    assert [ln.text for ln in lines][:2] == ["This is a handwritten", "pipeline that"]
    assert [ln.box for ln in lines] == [d.box for d in det] and lines[2].doubtful and not lines[0].doubtful
    reqs = [x[3] for x in Fake.seen if x[1] == "/v1/chat/completions"]
    assert len(reqs) == 5 and "response_format" not in reqs[0]
    assert reqs[0]["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "This is a handwritten" not in reqs[2]["messages"][0]["content"][1]["text"]   # (no earlier lines: they
    #                                                                                     got repeated by the model)
    # Hindi: the prompt asks for Devanagari, the rough Latin guesses aren't sent
    Fake.seen.clear()
    Fake.script["llama"] = [(200, {"lines": ["यह याचिका"]})]
    hi = ai.read_page(img, det[:1], "local", "Hindi", server=srv, mode="page")
    assert hi[0].text == "यह याचिका"
    p = [x[3] for x in Fake.seen if x[1] == "/v1/chat/completions"][-1]["messages"][0]["content"][1]["text"]
    assert "Devanagari" in p and "handwrtten" not in p
    # PaddleOCR-VL knows only its task word
    Fake.seen.clear()
    Fake.script["llama"] = [(200, "Detect words")]
    ai.read_page(img, det[:1], "local", "English", server=vlm.Server("paddleocr-vl-1.6", url=fake), mode="lines")
    assert [x[3] for x in Fake.seen if x[1] == "/v1/chat/completions"][-1]["messages"][0]["content"][1]["text"] \
        == "OCR:"
    # a small model that just hands back the rough reading it was given as a hint: not taken as a reading
    Fake.script["llama"] = [(200, {"lines": [d.text for d in det]})]
    with pytest.raises(ai.AiPageError, match="only repeated"):
        ai.read_page(img, det, "local", "English", server=srv, mode="page")
    Fake.script["llama"] = [(500, {"error": {"message": "failed to process image"}})]
    with pytest.raises(ai.AiPageError, match="failed to process image"):
        ai.read_page(img, det, "local", server=srv)
    Fake.script["llama"] = [(200, {"lines": []})]
    with pytest.raises(ai.AiPageError, match="no writing"):
        ai.read_page(img, det, "local", server=srv)
    Fake.script["llama"] = [(201, {"weird": True})]                     # an answer of an unexpected shape
    with pytest.raises(ai.AiPageError):
        ai.read_page(img, det, "local", server=srv)
    Fake.script["llama"] = [(200, {"lines": []})]
    with pytest.raises(ai.AiPageError, match="no writing"):
        ai.read_page(img, det, "local", server=srv)
    with pytest.raises(ai.AiReaderError, match="isn't running"):
        ai.read_page(img, det, "local")


def test_word_probabilities():
    toks = [('{"lines":["', 1.0), ("It", 0.99), (" is", 0.98), (" ther", 0.4), ("efore", 0.9), ('","', 1),
            ("gra", 0.6), ("ci", 0.2), ("ously", 0.9), (" a", 0.3), (" b", 0.99), ('"]}', 1)]
    lines = ["It is therefore", "graciously a b"]
    p = ai.word_probs(toks, lines)
    assert p == [[0.99, 0.98, 0.4], [0.2, 0.3, 0.99]]                 # ("a" isn't found inside "graciously")
    assert ai._mark_unsure(lines, p, 0.5) == ["It is {{therefore}}", "{{graciously}} {{a}} b"]
    assert ai.word_probs([], ["x y"]) == [[1.0, 1.0]]
    assert ai.word_probs([("abc", 0.99)], ["xyz"]) == [[ai.UNMATCHED]]            # can't tell: to be checked
    # a Bengali letter split between two tokens (llama.cpp's exact bytes are used)
    b = "আমি ভাত খাই".encode()
    assert ai.word_probs([(b[:4], 0.99), (b[4:8], 0.97), (b[8:15], 0.9), (b[15:], 0.95)], ["আমি ভাত খাই"]) == \
        [[0.9, 0.9, 0.95]]
    # quotes and \\u escapes inside the JSON answer; the "lines" key isn't taken for a word
    assert ai.word_probs([('{"lines":["', 1), ('He said \\"stop\\"', 0.9), (" now", 0.3), ('"]}', 1)],
                         ['He said "stop" now'], start_after="[") == [[0.9, 0.9, 0.9, 0.3]]
    assert ai.word_probs([('{"lines":["\\u092f\\u0939', 0.7), (" \\u092f\\u093e", 0.4), ('"]}', 1)], ["यह या"],
                         start_after="[") == [[0.7, 0.4]]
    assert ai.word_probs([('{"lines":["lines', 0.3), (" here", 0.9), ('"]}', 1)], ["lines here"],
                         start_after="[") == [[0.3, 0.9]]
    assert ai.word_probs([("भारत", 0.9), (" में", 0.4)], ["भारत में"]) == [[0.9, 0.4]]


# ---------------------------------------------------------------------- Gemini (free key)
def test_gemini_models_request_and_errors(fake):
    assert ai.gemini_models("good-key") == ["gemini-2.5-flash", "gemini-flash-latest"]
    with pytest.raises(ai.AiReaderError, match="didn't accept"):
        ai.gemini_models("bad")
    with pytest.raises(ai.AiReaderError, match="Enter your free"):
        ai.gemini_models("")
    jpeg = ai._jpeg(__import__("numpy").full((5000, 400, 3), 255, "uint8"), ai.ONLINE_SIDE)
    import cv2
    import numpy as np
    assert max(cv2.imdecode(np.frombuffer(jpeg, np.uint8), 1).shape[:2]) == ai.ONLINE_SIDE
    out = ai.ask_gemini("good-key", "gemini-flash-latest", jpeg, "read it")
    assert ai.parse_lines(out) == [t for t in TRUE_1]                        # (the "thought" part is skipped)
    method, path, headers, body = [s for s in Fake.seen if s[1].endswith(":generateContent")][-1]
    assert path == "/v1beta/models/gemini-flash-latest:generateContent"
    assert headers.get("x-goog-api-key") == "good-key" and "key=" not in path   # the key isn't in the address
    parts = body["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/jpeg" and parts[1]["text"] == "read it"
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    # a model that doesn't take mediaResolution -> asked again without it
    Fake.script["gemini"] = [(400, {"error": {"code": 400, "message": "Unknown name \"mediaResolution\"",
                                              "status": "INVALID_ARGUMENT"}}), (200, {"lines": ["ok"]})]
    assert ai.parse_lines(ai.ask_gemini("good-key", "m", jpeg, "p")) == ["ok"]
    assert "mediaResolution" not in [s for s in Fake.seen if s[1].endswith(":generateContent")][-1][3][
        "generationConfig"]
    # busy for a moment -> waits (as told) and tries again
    Fake.script["gemini"] = [(429, {"error": {"code": 429, "message": "Resource has been exhausted",
                                              "status": "RESOURCE_EXHAUSTED", "details": [
                                                  {"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                   "retryDelay": "7s"}]}}), (200, {"lines": ["after wait"]})]
    slept = []
    assert ai.parse_lines(ai.ask_gemini("good-key", "m", jpeg, "p", sleep=slept.append)) == ["after wait"]
    assert slept and slept[0] <= 8
    # today's free limit used up -> a clear message, no endless retrying
    Fake.script["gemini"] = [(429, {"error": {"code": 429, "message": "You exceeded your current quota. Quota "
                                              "exceeded for metric: generate_content_free_tier_requests",
                                              "status": "RESOURCE_EXHAUSTED", "details": [
                                                  {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                                   "violations": [{"quotaId":
                                                                   "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]
                                                   }]}})]
    with pytest.raises(ai.AiReaderError, match="free Gemini limit"):
        ai.ask_gemini("good-key", "m", jpeg, "p", sleep=slept.append)
    Fake.script["gemini"] = [(503, {"error": {"code": 503, "message": "The model is overloaded."}})]
    with pytest.raises(ai.AiPageError, match="overloaded"):
        ai.ask_gemini("good-key", "m", jpeg, "p", sleep=slept.append)
    with pytest.raises(ai.AiReaderError, match="didn't accept"):
        ai.ask_gemini("bad", "m", jpeg, "p")


# ---------------------------------------------------------------------- whole files
@needs_engine
def test_read_with_ai_then_searchable_pdf_and_word(fake, tmp_path, settings):
    from docx import Document
    from udp import pdf_jobs
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png")], str(tmp_path / "notes.pdf"))
    data = pdf_jobs.run("hw_read", path=src, reader="gemini", language="English", gemini_model="gemini-flash-latest",
                        api_key="good-key")
    pg = data["pages"][0]
    assert pg["reader"] == "gemini" and "note" not in pg
    assert [ln["text"] for ln in pg["lines"]][:2] == TRUE_1[:2]
    assert hw.stats(data) == (5, 1)
    out = hw.write_pdf(src, str(tmp_path / "s.pdf"), data)
    page = fitz.open(out)[0]
    hit = page.search_for("recognition")
    assert hit and hit[0].y0 < page.rect.height * 0.25                        # on the first written line
    d = Document(hw.write_docx(str(tmp_path / "n.docx"), data))
    marked = [r.text.strip() for p in d.paragraphs for r in p.runs if r.font.highlight_color]
    assert marked == ["operations:"]
    # the key went to the helper only through its environment, never into the job file
    assert all("good-key" not in json.dumps(s[3] or {}) for s in Fake.seen)


@needs_engine
def test_a_page_the_ai_fails_keeps_the_offline_reading_and_says_so(fake, tmp_path, settings, monkeypatch):
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png"), str(DATA / "line.png")], str(tmp_path / "two.pdf"))
    monkeypatch.setenv("UDP_VLM_URL", fake)
    Fake.script["llama"] = [(200, {"lines": TRUE_1}), (500, {"error": "out of memory"})]
    data = hw.read(src, reader="local", ai_model="qwen3.5-4b", ai_mode="page")
    p1, p2 = data["pages"]
    assert p1["reader"] == "local" and p2["reader"] == "ppocr" and "out of memory" in p2["note"]
    assert p2["lines"] and all(hw.line_doubtful(ln) for ln in p2["lines"])      # all of it to be checked
    assert "seconds" in p1
    with pytest.raises(ai.AiReaderError, match="Hindi and Bengali"):
        hw.read(src, reader="ppocr", language="Hindi")
    monkeypatch.delenv("UDP_VLM_URL")
    monkeypatch.setenv("UDP_LLAMA_SERVER", "/nonexistent")
    with pytest.raises(ai.AiReaderError, match="isn't set up yet|isn't downloaded"):
        hw.read(src, reader="local", ai_model="qwen3.5-2b")


@needs_engine
def test_ai_reading_flags_words_missing_from_the_dictionary_but_keeps_them(fake, tmp_path, settings, monkeypatch):
    pytest.importorskip("spellchecker")
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png")], str(tmp_path / "one.pdf"))
    monkeypatch.setenv("UDP_VLM_URL", fake)
    Fake.script["llama"] = [(200, {"lines": ["4. That Petition is made bonafide and for ends of justice"]})]
    data = hw.read(src, reader="local", ai_model="qwen3.5-4b", ai_mode="page")
    words = {w["text"]: w for ln in data["pages"][0]["lines"] for w in ln["words"]}
    assert words["Petition"]["known"] and words["bonafide"]["text"] == "bonafide"   # the AI's word is kept…
    assert not words["bonafide"]["known"]                                        # …but flagged for a look


@needs_engine
def test_ocr_tool_with_the_ai_on_this_pc(app, fake, settings, tmp_path, monkeypatch):
    from docx import Document
    from udp.gui import pdf_page
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png")], str(tmp_path / "pipeline.pdf"))
    monkeypatch.setenv("UDP_VLM_URL", fake)
    monkeypatch.setenv("UDP_LLAMA_SERVER", __import__("sys").executable)          # (counts as "downloaded")
    settings.ai_model = "qwen3.5-4b"
    page = pdf_page.PdfToolsPage(settings)
    oc = page.show_tool("ocr")
    oc.open_path(src)
    oc.writing.setCurrentIndex(oc.writing.findData("handwriting"))
    oc.reader.setCurrentIndex(oc.reader.findData("local"))
    assert not oc.reader_row.isHidden() and oc.spell.isHidden() and "Not downloaded yet" in oc.hw_note.text()
    _ready_model()
    oc._writing_changed()
    assert "Not downloaded" not in oc.hw_note.text() and "never leaves" in oc.hw_note.text()
    oc.hw_lang.setCurrentIndex(oc.hw_lang.findData("Bengali"))
    oc.reader.setCurrentIndex(oc.reader.findData("ppocr"))
    assert "need an AI reader" in oc.hw_note.text()
    oc._run()
    assert "need an AI reader" in oc.result.msg.text()
    oc.hw_lang.setCurrentIndex(oc.hw_lang.findData("English"))
    oc.reader.setCurrentIndex(oc.reader.findData("local"))
    oc.out_kind.setCurrentIndex(oc.out_kind.findData("docx"))
    seen = {}

    def fake_exec(dlg):
        seen["rows"] = len(dlg.edits)
        return True
    monkeypatch.setattr(pdf_page.HandwritingReview, "exec", fake_exec)
    oc._run()
    end = time.time() + 120
    while time.time() < end and not oc.result.paths:
        app.processEvents()
        time.sleep(0.05)
    assert oc.result.paths, oc.result.msg.text()
    assert seen["rows"] >= 1 and settings.hw_reader == "local"
    assert "AI read it in" in oc.result.msg.text()
    text = " ".join(p.text for p in Document(oc.result.paths[0]).paragraphs)
    assert "handwritten text recognition pipeline that operates" in text
    page.close()


def test_gemini_needs_key_and_consent_and_settings_dialog(app, fake, settings, monkeypatch):
    from udp import config
    from udp.gui import pdf_page
    page = pdf_page.PdfToolsPage(settings)
    oc = page.show_tool("ocr")
    oc.writing.setCurrentIndex(oc.writing.findData("handwriting"))
    oc.reader.setCurrentIndex(oc.reader.findData("gemini"))
    assert "Needs your free key" in oc.hw_note.text() and "sent to Google" in oc.hw_note.text()
    from udp import vlm
    monkeypatch.setattr(vlm, "_GH", fake + "/files/{name}")
    monkeypatch.setattr(vlm, "_HF", fake + "/files/{file}")
    monkeypatch.setenv("UDP_LLAMA_SERVER", __import__("sys").executable)
    m = vlm.MODELS["paddleocr-vl-1.6"]
    Fake.files[m.file], Fake.files[m.mmproj] = b"g" * 2_000_000, b"p" * 1_200_000
    dlg = pdf_page.AiReaderSettings(oc, settings)
    assert dlg.m_combo.count() == len(vlm.MODELS) and "recommended" in dlg.m_combo.itemText(0)
    dlg.m_combo.setCurrentIndex(dlg.m_combo.findData("paddleocr-vl-1.6"))
    assert "Not downloaded yet" in dlg.m_status.text() and not dlg.m_get.isHidden()
    dlg._download()
    end = time.time() + 20
    while time.time() < end and "Ready" not in dlg.m_status.text():
        app.processEvents()
        time.sleep(0.02)
    assert "Ready" in dlg.m_status.text() and "downloaded" in dlg.m_combo.currentText()
    assert not dlg.m_del.isHidden() and dlg.m_get.isHidden()
    monkeypatch.setattr(pdf_page.QMessageBox, "question", lambda *a, **k: pdf_page.QMessageBox.Yes)
    dlg._remove()
    assert not vlm.model_ready("paddleocr-vl-1.6") and "Not downloaded" in dlg.m_status.text()
    dlg.gpu.setChecked(False)
    dlg.g_key.setText("good-key")
    dlg._list_gemini()
    end = time.time() + 10
    while time.time() < end and "key works" not in dlg.g_status.text():
        app.processEvents()
        time.sleep(0.02)
    assert "2 model(s)" in dlg.g_status.text()
    dlg.g_ok.setChecked(True)
    dlg.accept()
    assert settings.gemini_api_key == "good-key" and settings.gemini_consent
    assert settings.ai_model == "paddleocr-vl-1.6" and settings.ai_gpu is False
    oc._writing_changed()
    assert "Needs your free key" not in oc.hw_note.text()
    saved = json.loads(Path(os.environ["UDP_DATA_DIR"], "settings.json").read_text(encoding="utf-8")) \
        if os.environ.get("UDP_DATA_DIR") else None
    if saved is not None:
        assert config.Settings.from_dict(saved).gemini_api_key == "good-key"    # (plain on Linux; DPAPI on Windows)
    config.reset_cache()
    page.close()


def test_secrets_are_encrypted_on_disk_only(monkeypatch):
    from udp import config, secret_store

    class Rot:                                                   # stands in for Windows DPAPI
        def encrypt(self, b):
            return bytes(x ^ 0x5A for x in b)

        def decrypt(self, b):
            return bytes(x ^ 0x5A for x in b)
    monkeypatch.setattr(secret_store, "_backend", Rot())
    s = config.Settings(gemini_api_key="AIza-secret", webdav_password="pw", archive_passwords=["a1"])
    disk = s.to_disk()
    assert disk["gemini_api_key"].startswith("dpapi:") and "AIza" not in json.dumps(disk)
    back = config.Settings.from_dict(disk)
    assert (back.gemini_api_key, back.webdav_password, back.archive_passwords) == ("AIza-secret", "pw", ["a1"])
    assert config.Settings.from_dict({"gemini_api_key": "plain-old"}).gemini_api_key == "plain-old"
    assert config.Settings.from_dict({"gemini_api_key": "dpapi:!!notbase64"}).gemini_api_key == ""


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def test_hindi_and_bengali_text_is_searchable_in_the_pdf(tmp_path):
    import cv2
    import numpy as np
    from udp.pdf_convert import images_to_pdf
    p = tmp_path / "w.png"
    cv2.imwrite(str(p), np.full((400, 800, 3), 255, np.uint8))
    src = images_to_pdf([str(p)], str(tmp_path / "w.pdf"))
    lines = [{"text": t, "score": 0.99, "box": (50, 50 + 80 * i, 600, 100 + 80 * i), "words": []}
             for i, t in enumerate(["यह याचिका सद्भावना से", "আমি ভাত খাই", "4. That Petition"])]
    data = {"pages": [{"pno": 0, "dpi": 72, "turn": 0, "img_w": 800, "img_h": 400, "lines": lines}]}
    out = hw.write_pdf(src, str(tmp_path / "s.pdf"), data)
    page = fitz.open(out)[0]
    text = page.get_text()
    assert "यह याचिका सद्भावना से" in text and "আমি ভাত খাই" in text and "\x00" not in text
    assert page.search_for("याचिका") and page.search_for("ভাত")
    assert os.path.getsize(out) < 300_000                       # (fonts cut down to the letters used)


@needs_engine
def test_when_the_ai_has_to_stop_the_pages_read_so_far_are_kept(fake, tmp_path, settings, monkeypatch):
    from udp.pdf_convert import images_to_pdf
    src = images_to_pdf([str(DATA / "sample_1.png"), str(DATA / "line.png")], str(tmp_path / "two.pdf"))
    monkeypatch.setenv("UDP_GEMINI_URL", fake + "/v1beta")
    Fake.script["gemini"] = [(200, {"lines": TRUE_1}), (429, {"error": {"code": 429, "message": "Quota exceeded "
                                                                     "per day", "status": "RESOURCE_EXHAUSTED"}})]
    data = hw.read(src, reader="gemini", api_key="good-key")
    assert len(data["pages"]) == 1 and data["pages"][0]["reader"] == "gemini"
    assert "free Gemini limit" in data["stopped"]
    Fake.script["gemini"] = [(429, {"error": {"code": 429, "message": "Quota exceeded per day"}})]
    with pytest.raises(ai.AiReaderError, match="free Gemini limit"):           # nothing read at all: an error
        hw.read(src, reader="gemini", api_key="good-key")


def test_a_download_is_checked_before_it_gets_its_name(fake, tmp_path, monkeypatch):
    import threading
    from udp import vlm
    Fake.files["big.bin"] = b"Z" * 2_000_000
    stop = threading.Event()
    real = vlm._sha256

    def stop_while_hashing(path, s=None):
        stop.set()
        return real(path, stop)
    monkeypatch.setattr(vlm, "_sha256", stop_while_hashing)
    dest = tmp_path / "big.gguf"
    with pytest.raises(InterruptedError):
        vlm._download(fake + "/files/big.bin", str(dest), stop=stop, sha256="1" * 64)
    assert not dest.exists()                                    # never used unchecked
