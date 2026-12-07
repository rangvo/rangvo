"""Compare the free AI handwriting readers on real pages – on this PC, with the app's own reading code.

    .venv\\Scripts\\python.exe scripts\\hw_model_test.py [--models qwen3.5-4b,qwen3.5-2b] [--cpu] [--out report.txt]
                                                        [--pages folder]

Pages: tests/data/handwriting/bench/*.png (+ the same name .txt = what is really written), and any pictures /
PDFs in --pages with a .txt next to them (language from the name: *_hi*, *_bn*, otherwise English).
Downloads llama.cpp and each model once (into the app's data folder, where the app uses them later).
Writes a report with: words read correctly, wrong characters, seconds per page, and how well the "check this
word" marks pick out the wrong words.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from udp import ai_reader, handwriting as hw, vlm  # noqa: E402

PUNCT = "\"'“”‘’()[]{}<>.,;:!?*_~`|/\\-–—।॥"


def norm_words(text: str) -> list[str]:
    t = unicodedata.normalize("NFC", text).lower()
    t = t.replace("़", "").replace("়", "")          # nukta: written or not, same word
    t = t.replace("ँ", "ं")                            # chandrabindu ~ anusvara
    t = re.sub(r"[/\-–—]", " ", t)
    return [w for w in (x.strip(PUNCT) for x in t.split()) if w]


def score(ref: str, hyp: str) -> dict:
    r, h = norm_words(ref), norm_words(hyp)
    sm = difflib.SequenceMatcher(None, r, h, autojunk=False)
    right = sum(b.size for b in sm.get_matching_blocks())
    a, b = " ".join(r), " ".join(h)
    cer = 1 - difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    return {"words_right": right / max(1, len(r)), "char_error": cer, "ref_words": len(r), "hyp_words": len(h)}


def doubt_stats(ref: str, words: list[tuple[str, float, bool]]) -> list[tuple[float, bool]]:
    """(probability, was the word right?) for each word read."""
    r = norm_words(ref)
    hyp = [(norm_words(w) or [""])[0] for w, _p, _m in words]
    sm = difflib.SequenceMatcher(None, r, hyp, autojunk=False)
    ok = [False] * len(hyp)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            ok[blk.b + k] = True
    return [(p, ok[i]) for i, (_w, p, _m) in enumerate(words)]


def items(extra: str | None):
    bench = ROOT / "tests" / "data" / "handwriting" / "bench"
    out = []
    folders = [bench] + ([Path(extra)] if extra else [])
    for folder in folders:
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if f.suffix.lower() not in (".png", ".jpg", ".jpeg", ".pdf", ".tif", ".tiff", ".webp"):
                continue
            truth = f.with_suffix(".txt")
            if not truth.exists():
                print(f"  (skipped {f.name}: no {truth.name} with the real text)")
                continue
            name = f.stem.lower()
            lang = "Hindi" if re.search(r"(^|[_\-.])hi([_\-.]|$)|hindi", name) else \
                "Bengali" if re.search(r"(^|[_\-.])bn([_\-.]|$)|bengali|bangla", name) else "English"
            out.append((f, truth.read_text(encoding="utf-8"), lang))
    return out


def bar(done, total):
    if total:
        sys.stdout.write(f"\r    {done / 1e6:8.0f} / {total / 1e6:.0f} MB")
        sys.stdout.flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="paddleocr-vl-1.6,qwen3.5-2b,qwen3.5-4b")
    ap.add_argument("--modes", default="page,lines")
    ap.add_argument("--cpu", action="store_true", help="don't use the graphics card")
    ap.add_argument("--only", default="", help="only pages whose name contains this")
    ap.add_argument("--pages", default=str(ROOT.parent / "test_pages"))
    ap.add_argument("--out", default=str(ROOT.parent / "test_pages" / "model_report.txt"))
    a = ap.parse_args()
    tests = [t for t in items(a.pages) if a.only.lower() in t[0].name.lower()]
    print(f"{len(tests)} test page(s): " + ", ".join(f"{f.name} ({lang})" for f, _t, lang in tests))
    print("Getting the llama.cpp engine…")
    exe = vlm.get_runtime(progress=bar)
    print()
    import subprocess
    r = subprocess.run([exe, "--list-devices"], capture_output=True, text=True, errors="replace",
                       cwd=os.path.dirname(exe))
    print("llama.cpp sees these devices:\n" + (r.stdout + r.stderr).strip()[-1500:])
    print("Graphics cards it can use:", vlm.list_devices() or "none – it will run on the CPU")
    results = []
    captured: list = []
    real_probs = ai_reader.word_probs

    def spy(tokens, lines, **kw):
        probs = real_probs(tokens, lines, **kw)
        captured.append((list(lines), probs))
        return probs
    ai_reader.word_probs = spy

    # the offline engine for comparison (English only)
    for f, truth, lang in tests:
        if lang != "English":
            continue
        t0 = time.monotonic()
        data = hw.read(str(f), reader="ppocr", spell=False)
        text = " ".join(ln["text"] for p in data["pages"] for ln in p["lines"])
        r = {"model": "PP-OCR (now in the app)", "mode": "-", "page": f.name, "language": lang,
             "seconds": round(time.monotonic() - t0, 1), "text": text, **score(truth, text)}
        results.append(r)
        print(f"  PP-OCR  {f.name}: {r['words_right']:.0%} words right")

    for key in [k.strip() for k in a.models.split(",") if k.strip()]:
        m = vlm.MODELS[key]
        print(f"\n=== {m.name}: downloading ~{m.size_gb} GB (once)…")
        vlm.get_model(key, progress=bar)
        print()
        for mode in [x.strip() for x in a.modes.split(",")]:
            for f, truth, lang in tests:
                captured.clear()
                t0 = time.monotonic()
                try:
                    data = hw.read(str(f), reader="local", language=lang, ai_model=key, ai_gpu=not a.cpu,
                                   ai_mode=mode, spell=False)
                except Exception as e:  # noqa: BLE001
                    print(f"  {mode:5} {f.name}: FAILED {e}")
                    results.append({"model": m.name, "mode": mode, "page": f.name, "language": lang,
                                    "error": str(e)})
                    continue
                total = round(time.monotonic() - t0, 1)
                pages = data["pages"]
                text = " ".join(ln["text"] for p in pages for ln in p["lines"])
                notes = [p.get("note") for p in pages if p.get("note")]
                words = []
                for lines, probs in captured:
                    for line, ps in zip(lines, probs):
                        for (w, mark), p in zip(ai_reader.split_marks(line), ps):
                            words.append((w, p, mark))
                r = {"model": m.name, "key": key, "mode": mode, "page": f.name, "language": lang,
                     "seconds": sum(p.get("seconds", 0) for p in pages), "total_seconds": total,
                     "device": data.get("device", ""), "text": text, "notes": notes,
                     "probs": doubt_stats(truth, words), **score(truth, text)}
                results.append(r)
                print(f"  {mode:5} {f.name}: {r['words_right']:.0%} words right, {r['char_error']:.1%} wrong "
                      f"characters, {r['seconds']:.0f} s reading ({total:.0f} s with loading) on {r['device']}"
                      + (f"  NOTE: {notes}" if notes else ""))
                print(f"        read: {text[:160]}")

    write_report(a.out, results)
    print(f"\nReport: {a.out}")
    return 0


def write_report(out: str, results: list) -> None:
    os.makedirs(os.path.dirname(out), exist_ok=True)
    lines = ["Handwriting readers compared on this PC", "=" * 60, ""]
    lines.append(f"{'model':28} {'mode':6} {'page':18} {'words right':>11} {'wrong chars':>11} {'sec/page':>8}")
    for r in results:
        if "error" in r:
            lines.append(f"{r['model']:28} {r['mode']:6} {r['page']:18} FAILED: {r['error'][:80]}")
            continue
        lines.append(f"{r['model']:28} {r['mode']:6} {r['page']:18} {r['words_right']:>11.0%} "
                     f"{r['char_error']:>11.1%} {r['seconds']:>8.0f}")
    lines += ["", "How well low probability marks the wrong words (per model/mode, all pages):"]
    groups: dict = {}
    for r in results:
        if r.get("probs"):
            groups.setdefault((r["model"], r["mode"]), []).extend(r["probs"])
    for (model, mode), ps in groups.items():
        wrong = [p for p, ok in ps if not ok]
        right = [p for p, ok in ps if ok]
        for lim in (0.3, 0.5, 0.7, 0.9):
            caught = sum(p < lim for p in wrong) / max(1, len(wrong))
            false = sum(p < lim for p in right) / max(1, len(right))
            lines.append(f"  {model:22} {mode:6} below {lim:.1f}: marks {caught:.0%} of the {len(wrong)} wrong words, "
                         f"and {false:.0%} of the {len(right)} right ones")
    lines += ["", "What each one read:"]
    for r in results:
        if "text" in r:
            lines.append(f"[{r['model']} / {r['mode']} / {r['page']}] {r['text']}")
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    Path(out).with_suffix(".json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


class _Tee:
    """Everything printed also goes to test_pages/model_test_log.txt (so a closed window loses nothing)."""

    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "a", encoding="utf-8")
        self.out = sys.stdout

    def write(self, t):
        try:
            self.out.write(t)
        except UnicodeEncodeError:
            self.out.write(t.encode("ascii", "replace").decode())
        self.f.write(t)
        self.f.flush()

    def flush(self):
        self.out.flush()


if __name__ == "__main__":
    sys.stdout = _Tee(str(ROOT.parent / "test_pages" / "model_test_log.txt"))
    print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')}")
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        import traceback
        print(traceback.format_exc())
        sys.exit(1)
