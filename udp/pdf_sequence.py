"""Phase 112: one-click sequences (the "Action Wizard").

A sequence is a named list of the PDF actions the Batch tool already knows (`pdf_batch.ACTIONS`) – for example
*Make searchable (OCR)* → *Compress* – saved once and run on one file or a whole folder with one click. Each file goes
through every step in turn; the steps hand each other a temporary file, only the last result is written to the output
folder (under its real name only when it is whole – the same `.part` rule as the Batch tool). A file that fails at a
step is reported with the step's name and the batch goes on.

No passwords are ever saved: a *Password protect* step asks for its password when the sequence is run (`secrets`),
and the password of the files themselves is the Batch tool's one "Password" field. *Sign digitally* is not offered –
a signature needs the certificate's own pass phrase at the moment of signing.

The list lives in `sequences.json` in the app's data folder (`path()`); `BUILTIN` are starters that can't be changed
(*Save a copy* makes one that can). No window code here – `udp/gui/pdf_sequence_ui.py` is the screen.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile

from . import pdf_batch as pb
from .pdf_tools import PdfError

MAX_STEPS = 12
FIRST_ONLY = {"to_pdf"}                                   # takes pictures / Word / web pages: only the first step
LAST_ONLY = {"to_word", "to_text", "to_images",           # the result is no PDF any more: only the last step
             "protect"}                                    # a locked PDF can't be changed by a later step
EXCLUDED = {"sign"}                                       # needs the certificate's pass phrase – not saved
ASK_AT_RUN = {"protect": ("open_password",)}              # options that are never saved and asked when it runs

# the actions a sequence can use, in the order the screen offers them
STEP_ACTIONS = [k for k in pb.ACTIONS if k not in EXCLUDED]

# a step's saved options: key → default (None: taken from pdf_tools when needed). Anything else is dropped.
def _defaults(action: str) -> dict:
    from . import pdf_tools as pt
    return {
        "compress": {"level": "balanced", "grayscale": False},
        "protect": {"allow_print": True, "allow_copy": False, "allow_edit": False},
        "numbers": {"where": next(iter(pt.NUMBER_SPOTS)), "fmt": next(iter(pt.NUMBER_FORMATS)), "start": 1,
                    "size": 10.0, "skip_first": False},
        "watermark": {"text": "DRAFT", "size": 60.0, "color": "#c0392b", "opacity": 0.25, "angle": 45.0},
        "rotate": {"angle": 90},
        "booklet": {"paper": "same", "sheets_per_booklet": 0},
        "ocr": {"languages": ["eng"]},
        "to_images": {"dpi": 150},
    }.get(action, {})


def label(action: str) -> str:
    return pb.ACTIONS[action][0]


def clean_options(action: str, options: dict | None) -> dict:
    """The options a step keeps: only the known keys, each of the default's type, never a password."""
    base = _defaults(action)
    out = dict(base)
    for k, v in (options or {}).items():
        if k not in base:
            continue
        d = base[k]
        try:
            if isinstance(d, bool):
                out[k] = bool(v)
            elif isinstance(d, int):
                out[k] = int(v)
            elif isinstance(d, float):
                out[k] = float(v)
            elif isinstance(d, list):
                items = [str(x).strip() for x in (v if isinstance(v, list) else re.split(r"[+,\s]+", str(v))) if str(x).strip()]
                out[k] = items or d
            else:
                out[k] = str(v)
        except (TypeError, ValueError):
            pass
    if action == "compress":
        from . import pdf_tools as pt
        if out["level"] not in pt.COMPRESS_LEVELS:
            out["level"] = "balanced"
    for k in ASK_AT_RUN.get(action, ()):
        out.pop(k, None)
    return out


def step(action: str, **options) -> dict:
    return {"action": action, "options": clean_options(action, options)}


def validate(steps: list[dict]) -> list[str]:
    """What is wrong with this list of steps – empty when it can run."""
    if not steps:
        return ["Add at least one step."]
    errs: list[str] = []
    if len(steps) > MAX_STEPS:
        errs.append(f"Too many steps (at most {MAX_STEPS}).")
    for i, s in enumerate(steps):
        a = s.get("action") if isinstance(s, dict) else None
        if a not in pb.ACTIONS or a in EXCLUDED:
            errs.append(f"Step {i + 1}: “{a}” isn't a step a sequence can do.")
            continue
        if a in FIRST_ONLY and i != 0:
            errs.append(f"“{label(a)}” can only be the first step (it turns other files into PDFs).")
        if a in LAST_ONLY and i != len(steps) - 1:
            errs.append(f"“{label(a)}” can only be the last step "
                        + ("(a locked PDF can't be changed by a later step)." if a == "protect"
                           else "(its result isn't a PDF any more)."))
    return errs


def describe(steps: list[dict]) -> str:
    """"Make searchable (OCR) → Compress (smaller files)" """
    return " → ".join(label(s["action"]) for s in steps if s.get("action") in pb.ACTIONS)


def changes_pdf(steps: list[dict]) -> bool:
    """Does the first step change the PDF itself (so a digitally signed file would lose its signature)?"""
    return bool(steps) and steps[0].get("action") in pb.ACTIONS and pb.ACTIONS[steps[0]["action"]][3]


def needs_secrets(steps: list[dict]) -> list[tuple[int, str, str]]:
    """What the user is asked when the sequence runs: [(step number, option key, step label)]."""
    return [(i, k, label(s["action"])) for i, s in enumerate(steps) for k in ASK_AT_RUN.get(s.get("action"), ())]


# ------------------------------------------------------------------ the starters
BUILTIN = [
    {"name": "Scan → searchable and smaller", "builtin": True,
     "steps": [step("ocr"), step("compress", level="balanced")]},
    {"name": "Tidy up to send", "builtin": True, "steps": [step("flatten"), step("compress", level="balanced")]},
    {"name": "Draft copy: watermark and page numbers", "builtin": True,
     "steps": [step("watermark", text="DRAFT"), step("numbers", fmt="Page {n} of {total}")]},
    {"name": "Smallest for e-mail", "builtin": True, "steps": [step("compress", level="strong")]},
]


# ------------------------------------------------------------------ the saved list
def path() -> str:
    from . import paths
    return str(paths.data_dir() / "sequences.json")


def _norm(entry) -> dict | None:
    if not isinstance(entry, dict) or not str(entry.get("name", "")).strip():
        return None
    steps = []
    for s in entry.get("steps") or []:
        if isinstance(s, dict) and s.get("action") in STEP_ACTIONS:
            steps.append(step(s["action"], **(s.get("options") or {})))
    if not steps:
        return None
    return {"name": str(entry["name"]).strip()[:80], "steps": steps}


def load() -> list[dict]:
    """The user's own sequences (damaged entries are left out; a damaged file reads as an empty list)."""
    try:
        with open(path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    items = data.get("sequences") if isinstance(data, dict) else data
    out, seen = [], set()
    for e in items if isinstance(items, list) else []:
        n = _norm(e)
        if n and n["name"].lower() not in seen:
            seen.add(n["name"].lower())
            out.append(n)
    return out


def save(sequences: list[dict]) -> None:
    """Write the list (whole or not at all)."""
    clean = [n for n in (_norm(e) for e in sequences) if n]
    p = path()
    tmp = p + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"sequences": clean}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def all_sequences() -> list[dict]:
    """The starters, then the user's own (a user's own with a starter's name wins)."""
    mine = load()
    names = {m["name"].lower() for m in mine}
    return [dict(b) for b in BUILTIN if b["name"].lower() not in names] + [dict(m, builtin=False) for m in mine]


def find(name: str) -> dict | None:
    return next((s for s in all_sequences() if s["name"].lower() == name.strip().lower()), None)


def upsert(name: str, steps: list[dict]) -> dict:
    """Save a sequence under `name` (replacing the user's own of that name). Raises PdfError if it can't run."""
    name = re.sub(r"\s+", " ", name or "").strip()
    if not name:
        raise PdfError("Give the sequence a name.")
    errs = validate(steps)
    if errs:
        raise PdfError(errs[0])
    entry = {"name": name[:80], "steps": [step(s["action"], **(s.get("options") or {})) for s in steps]}
    mine = [m for m in load() if m["name"].lower() != entry["name"].lower()]
    mine.append(entry)
    save(mine)
    return entry


def delete(name: str) -> bool:
    mine = load()
    keep = [m for m in mine if m["name"].lower() != name.strip().lower()]
    if len(keep) == len(mine):
        return False
    save(keep)
    return True


# ------------------------------------------------------------------ running
def default_out_dir(folder: str, name: str) -> str:
    """Next to the folder: "Invoices – Scan → searchable and smaller" (characters Windows doesn't allow dropped)."""
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .") or "Sequence"
    base = os.path.abspath(folder).rstrip("\\/")
    parent, leaf = os.path.split(base)
    return os.path.join(parent, f"{leaf} – {safe}") if leaf else os.path.join(base, safe)


def plan(sources: list[str], steps: list[dict], out_dir: str, subfolders: bool = True,
         skip_done: bool = True) -> list[pb.Item]:
    """Every file to do – the first step decides which files are taken, the last decides the result's kind."""
    errs = validate(steps)
    if errs:
        raise PdfError(errs[0])
    first, last = steps[0]["action"], steps[-1]["action"]
    ext = pb.EXT[pb.ACTIONS[last][2]]
    out_dir = os.path.abspath(out_dir)
    items, taken = [], set()
    for it in pb.plan(sources, first, out_dir, subfolders, skip_done=False):
        stem = os.path.splitext(it.rel)[0] + pb.SUFFIX[last]
        out = os.path.join(out_dir, stem + ext)
        n = 2
        while out.lower() in taken:
            out = os.path.join(out_dir, f"{stem} ({n}){ext}")
            n += 1
        taken.add(out.lower())
        new = pb.Item(it.src, out, it.rel)
        if os.path.abspath(out) == os.path.abspath(it.src):
            new.status, new.message = "skipped", "the result would replace the file itself – choose another folder"
        elif skip_done and os.path.exists(out):
            new.status, new.message = "skipped", "already done (the result is there)"
        items.append(new)
    return items


def run_one(steps: list[dict], src: str, out: str, options: dict | None = None, secrets: dict | None = None,
            progress=None) -> dict:
    """One file through every step (run in the PDF helper process, like `pdf_batch.process_one`).

    `options`: {"password": the files' own password, "allow_signed": bool, "out_root": the output folder}.
    `secrets`: {step number: {option: value}} – the answers to `needs_secrets` (never written anywhere).
    Returns {"outputs", "before", "after", "note"} of the last step."""
    errs = validate(steps)
    if errs:
        raise PdfError(errs[0])
    o = dict(options or {})
    secrets = {int(k): v for k, v in (secrets or {}).items()}
    n = len(steps)
    for i, k, lab in needs_secrets(steps):
        if not (secrets.get(i) or {}).get(k):
            raise PdfError(f"step {i + 1} ({lab}): the password to lock the file with wasn't given")
    work = tempfile.mkdtemp(prefix="udp_seq_")
    notes: list[str] = []
    cur, pw = src, o.get("password", "") or ""
    before = os.path.getsize(src)
    try:
        for i, s in enumerate(steps):
            a = s["action"]
            last = i == n - 1
            opts = clean_options(a, s.get("options"))
            opts.update(secrets.get(i) or {})
            if pw:
                opts["password"] = pw
            if i == 0 and o.get("allow_signed"):
                opts["allow_signed"] = True
            if last:
                target = out
                if o.get("out_root"):
                    opts["out_root"] = o["out_root"]
            else:
                target = os.path.join(work, f"step{i + 1}.pdf")

            def sub(frac, label_="", i=i):
                if progress:
                    progress((i + max(0.0, min(1.0, float(frac)))) / n)
            try:
                r = pb.process_one(a, cur, target, opts, progress=sub)
            except InterruptedError:
                raise
            except Exception as e:  # noqa: BLE001
                raise PdfError(f"step {i + 1} ({label(a)}): {str(e) or e.__class__.__name__}") from e
            if r.get("note"):
                notes.append(f"{label(a).split(' (')[0]}: {r['note']}")
            if progress:
                progress((i + 1) / n)
            if a == "protect":
                pw = opts.get("open_password", "")
            elif a == "unprotect":
                pw = ""
            elif i == 0 and a == "to_pdf":
                pw = ""
            cur = target
        return {"outputs": r["outputs"], "before": before, "after": r["after"], "note": "; ".join(notes)}
    finally:
        shutil.rmtree(work, ignore_errors=True)
