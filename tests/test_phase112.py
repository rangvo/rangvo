"""Phase 112 – one-click sequences (the Action Wizard): a saved list of the Batch tool's actions – watermark → page
numbers → compress … – run on one file or a whole folder with one click. No passwords are saved."""
import json
import os

import pymupdf as fitz
import pytest

from udp import pdf_batch as pb
from udp import pdf_jobs
from udp import pdf_sequence as sq
from udp.pdf_tools import PdfError


def make_pdf(path, pages=3, text="Page"):
    d = fitz.open()
    for i in range(pages):
        d.new_page().insert_text((72, 72), f"{text} {i + 1} is here", fontsize=14)
    d.save(str(path))
    d.close()
    return str(path)


def text_of(path, password=""):
    d = fitz.open(path)
    try:
        if d.needs_pass:
            assert d.authenticate(password)
        return "\n".join(p.get_text() for p in d)
    finally:
        d.close()


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "appdata"))


# ------------------------------------------------------------------ the rules
def test_a_sequence_is_checked_before_it_runs():
    ok = [sq.step("watermark"), sq.step("numbers"), sq.step("compress")]
    assert sq.validate(ok) == []
    assert sq.validate([]) == ["Add at least one step."]
    assert "can only be the last" in sq.validate([sq.step("to_word"), sq.step("compress")])[0]
    assert "can only be the first" in sq.validate([sq.step("compress"), sq.step("to_pdf")])[0]
    assert sq.validate([sq.step("to_pdf"), sq.step("compress"), sq.step("to_text")]) == []
    assert "isn't a step" in sq.validate([{"action": "sign", "options": {}}])[0]          # needs the pass phrase
    assert "isn't a step" in sq.validate([{"action": "nope"}])[0]
    assert "Too many" in sq.validate([sq.step("rotate")] * 13)[0]
    assert "sign" not in sq.STEP_ACTIONS and "compress" in sq.STEP_ACTIONS


def test_step_options_are_cleaned_and_never_hold_a_password():
    s = sq.step("protect", open_password="secret", allow_print=0, evil="x")
    assert s["options"] == {"allow_print": False, "allow_copy": False, "allow_edit": False}
    c = sq.clean_options("compress", {"level": "gigantic", "grayscale": 1, "junk": 5})
    assert c == {"level": "balanced", "grayscale": True}
    w = sq.clean_options("watermark", {"text": "COPY", "size": "80", "opacity": "x"})
    assert w["text"] == "COPY" and w["size"] == 80.0 and w["opacity"] == 0.25
    assert sq.clean_options("ocr", {"languages": "ben, hin"})["languages"] == ["ben", "hin"]
    assert sq.clean_options("ocr", {"languages": []})["languages"] == ["eng"]
    assert sq.needs_secrets([sq.step("compress"), sq.step("protect")]) == [(1, "open_password",
                                                                            "Password protect")]
    assert "last step" in sq.validate([sq.step("protect"), sq.step("compress")])[0]
    assert sq.describe([sq.step("ocr"), sq.step("compress")]).count("→") == 1
    assert sq.changes_pdf([sq.step("compress")]) and not sq.changes_pdf([sq.step("to_text")])


# ------------------------------------------------------------------ the saved list
def test_sequences_are_saved_replaced_and_deleted():
    assert sq.load() == [] and [b["name"] for b in sq.all_sequences()] == [b["name"] for b in sq.BUILTIN]
    sq.upsert("  My  weekly ", [sq.step("rotate", angle=180), sq.step("compress")])
    sq.upsert("Other", [sq.step("flatten")])
    assert [s["name"] for s in sq.load()] == ["My weekly", "Other"]
    sq.upsert("my weekly", [sq.step("rotate", angle=270)])                      # the same name: replaced
    mine = sq.load()
    assert len(mine) == 2 and sq.find("MY WEEKLY")["steps"][0]["options"]["angle"] == 270
    assert not sq.find("My weekly")["builtin"] if "builtin" in sq.find("My weekly") else True
    assert sq.delete("Other") and not sq.delete("Other") and [s["name"] for s in sq.load()] == ["my weekly"]
    with pytest.raises(PdfError):
        sq.upsert("", [sq.step("compress")])
    with pytest.raises(PdfError):
        sq.upsert("bad", [sq.step("to_word"), sq.step("compress")])
    with open(sq.path(), encoding="utf-8") as f:
        assert "secret" not in f.read()


def test_the_starters_are_valid_and_a_copy_of_one_can_be_changed():
    for b in sq.BUILTIN:
        assert sq.validate(b["steps"]) == [] and b["builtin"]
    name = sq.BUILTIN[0]["name"]
    sq.upsert(name, [sq.step("compress", level="light")])                       # your own with the starter's name wins
    got = sq.all_sequences()
    assert [s["name"] for s in got].count(name) == 1
    assert sq.find(name)["steps"][0]["options"]["level"] == "light"


def test_a_damaged_file_reads_as_an_empty_list_and_bad_entries_are_dropped():
    p = sq.path()
    open(p, "w").write("{ not json")
    assert sq.load() == []
    json.dump({"sequences": [{"name": "ok", "steps": [{"action": "rotate", "options": {"angle": "90"}}]},
                             {"name": "", "steps": []}, {"name": "x", "steps": [{"action": "sign"}]}, 5]},
              open(p, "w"))
    assert [s["name"] for s in sq.load()] == ["ok"]


# ------------------------------------------------------------------ running
def test_one_file_goes_through_every_step(tmp_path):
    src = make_pdf(tmp_path / "in.pdf", 3)
    out = str(tmp_path / "out" / "in.pdf")
    steps = [sq.step("watermark", text="DRAFT"), sq.step("numbers", fmt="Page {n} of {total}"), sq.step("rotate", angle=90)]
    seen = []
    r = sq.run_one(steps, src, out, {"out_root": str(tmp_path / "out")}, progress=lambda f, *a: seen.append(f))
    assert r["outputs"] == [out] and r["before"] == os.path.getsize(src) and r["after"] == os.path.getsize(out)
    t = text_of(out)
    assert "DRAFT" in t and "Page 1 of 3" in t and "Page 3 of 3" in t
    d = fitz.open(out)
    assert d[0].rotation == 90
    d.close()
    assert seen == sorted(seen) and seen[-1] == 1.0
    assert os.path.exists(os.path.join(tmp_path / "out", pb.MARKER))              # the output folder is marked
    assert os.listdir(tmp_path / "out") and not [f for f in os.listdir(tmp_path / "out") if ".part" in f]
    import tempfile
    assert not [d for d in os.listdir(tempfile.gettempdir()) if d.startswith("udp_seq_")]   # the work folder is gone


def test_the_last_step_decides_the_kind_of_result(tmp_path):
    src = make_pdf(tmp_path / "in.pdf", 2)
    txt = str(tmp_path / "a.txt")
    sq.run_one([sq.step("compress"), sq.step("to_text")], src, txt)
    assert "Page 1 is here" in open(txt, encoding="utf-8").read()
    pics = str(tmp_path / "pics")
    r = sq.run_one([sq.step("rotate"), sq.step("to_images", dpi=60)], src, pics)
    assert len(r["outputs"]) == 2 and all(p.endswith(".png") for p in r["outputs"])


def test_protect_asks_for_its_password_at_the_run_and_later_steps_use_it(tmp_path):
    src = make_pdf(tmp_path / "in.pdf", 2)
    out = str(tmp_path / "locked.pdf")
    steps = [sq.step("watermark", text="SECRET COPY"), sq.step("compress"), sq.step("protect")]
    sq.run_one(steps, src, out, secrets={2: {"open_password": "pw123"}})
    d = fitz.open(out)
    assert d.needs_pass
    d.close()
    assert "SECRET COPY" in text_of(out, "pw123")
    with pytest.raises(PdfError) as e:
        sq.run_one(steps, src, str(tmp_path / "x.pdf"))                               # no password given
    assert "step 3" in str(e.value)


def test_the_files_own_password_is_used_and_unprotect_clears_it(tmp_path):
    plain = make_pdf(tmp_path / "plain.pdf", 2)
    locked = str(tmp_path / "locked.pdf")
    from udp import pdf_tools as pt
    pt.protect(plain, locked, open_password="abc", owner_password="", allow_print=True, allow_copy=True,
               allow_edit=True)
    out = str(tmp_path / "open.pdf")
    sq.run_one([sq.step("unprotect"), sq.step("rotate")], locked, out, {"password": "abc"})
    d = fitz.open(out)
    assert not d.needs_pass and d[0].rotation == 90
    d.close()


def test_a_step_that_fails_is_named(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf at all")
    with pytest.raises(PdfError) as e:
        sq.run_one([sq.step("rotate"), sq.step("compress")], str(bad), str(tmp_path / "o.pdf"))
    assert str(e.value).startswith("step 1 (Rotate pages)")
    assert not os.path.exists(tmp_path / "o.pdf")                                     # nothing half-made


def test_a_signed_file_is_not_changed_unless_asked(tmp_path, monkeypatch):
    src = make_pdf(tmp_path / "s.pdf", 1)
    monkeypatch.setattr(pb, "_signed", lambda p: True)
    with pytest.raises(PdfError) as e:
        sq.run_one([sq.step("rotate")], src, str(tmp_path / "o.pdf"))
    assert "digitally signed" in str(e.value)
    sq.run_one([sq.step("rotate")], src, str(tmp_path / "o.pdf"), {"allow_signed": True})
    assert os.path.exists(tmp_path / "o.pdf")


def test_the_plan_takes_files_by_the_first_step_and_names_them_by_the_last(tmp_path):
    folder = tmp_path / "Invoices"
    (folder / "sub").mkdir(parents=True)
    make_pdf(folder / "a.pdf")
    make_pdf(folder / "sub" / "b.pdf")
    (folder / "pic.png").write_bytes(b"x")
    out = sq.default_out_dir(str(folder), 'Scan → "small"?')
    assert os.path.basename(out) == "Invoices – Scan → small"
    items = sq.plan([str(folder)], [sq.step("rotate"), sq.step("to_text")], out)
    assert [i.rel for i in items] == ["a.pdf", os.path.join("sub", "b.pdf")]
    assert items[0].out == os.path.join(os.path.abspath(out), "a.txt")
    anyk = sq.plan([str(folder)], [sq.step("to_pdf"), sq.step("compress")], out)
    assert [i.rel for i in anyk] == ["pic.png"] and anyk[0].out.endswith("pic.pdf")
    os.makedirs(out)
    open(items[0].out, "w").close()
    again = sq.plan([str(folder)], [sq.step("rotate"), sq.step("to_text")], out)
    assert again[0].status == "skipped" and again[1].status == "waiting"
    same = sq.plan([str(folder)], [sq.step("rotate")], str(folder))
    assert all(i.status == "skipped" and "replace the file itself" in i.message for i in same)
    with pytest.raises(PdfError):
        sq.plan([str(folder)], [sq.step("to_word"), sq.step("rotate")], out)


def test_it_runs_in_the_pdf_helper_process_like_the_batch_actions(tmp_path):
    assert pdf_jobs.JOBS["sequence_one"] == "udp.pdf_sequence:run_one" and "sequence_one" in pdf_jobs.WITH_PROGRESS
    src = make_pdf(tmp_path / "in.pdf", 2)
    out = str(tmp_path / "res" / "in.pdf")
    seen = []
    r = pdf_jobs.run("sequence_one", progress=lambda f, *a: seen.append(f), steps=[sq.step("watermark"), sq.step("compress")],
                     src=src, out=out, options={"out_root": str(tmp_path / "res")}, secrets={})
    assert r["outputs"] == [out] and "DRAFT" in text_of(out) and seen


# ================================================================== the screen
import time  # noqa: E402

from PySide6.QtWidgets import QInputDialog, QMessageBox  # noqa: E402

from .test_phase85 import qapp_85  # noqa: E402,F401  (the Qt app)


@pytest.fixture()
def page(qapp_85, settings, monkeypatch):  # noqa: F811
    from udp import config
    from udp.gui.pdf_page import PdfToolsPage
    monkeypatch.setattr(config, "save", lambda *a, **k: None)
    pg = PdfToolsPage(settings)
    pg.resize(1366, 768)
    pg.show()
    qapp_85.processEvents()
    yield pg
    pg.close()


def wait_until(app, cond, seconds=60):
    end = time.time() + seconds
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.05)
    return cond()


def test_the_batch_tool_offers_sequences_and_goes_back_to_one_action(qapp_85, page, tmp_path):  # noqa: F811
    bt = page.show_tool("batch")
    assert bt.sequence is None and bt.seq_b.isVisible() and bt.action.isVisible() and not bt.seq_note.isVisible()
    bt._fill_seq_menu()
    texts = [a.text() for a in bt.seq_m.actions() if a.text()]
    assert texts[0] == sq.BUILTIN[0]["name"] and "Make or change sequences…" in texts and "Back to one action" in texts
    assert not bt.seq_m.actions()[-1].isEnabled()
    folder = tmp_path / "Scans"
    folder.mkdir()
    bt.open_path(str(folder))
    bt.use_sequence(sq.BUILTIN[2])
    qapp_85.processEvents()
    assert bt.sequence["name"] == sq.BUILTIN[2]["name"] and not bt.action.isVisible() and not bt.opts.isVisible()
    assert bt.seq_note.isVisible() and "watermark" in bt.seq_note.text().lower()
    assert bt.seq_b.text() == sq.BUILTIN[2]["name"] and bt.signed_too.isVisible()
    assert os.path.basename(bt.out.path).startswith("Scans – Draft copy")
    bt.use_sequence(None)
    qapp_85.processEvents()
    assert bt.sequence is None and bt.action.isVisible() and bt.opts.isVisible() and bt.seq_b.text() == "Sequences"
    assert os.path.basename(bt.out.path) == "Scans – Compressed"


def test_a_sequence_runs_on_a_folder_with_one_click(qapp_85, page, tmp_path):  # noqa: F811
    folder = tmp_path / "Invoices"
    (folder / "sub").mkdir(parents=True)
    make_pdf(folder / "a.pdf", 2)
    make_pdf(folder / "sub" / "b.pdf", 3)
    bt = page.show_tool("batch")
    bt.open_path(str(folder))
    bt.use_sequence({"name": "Mine", "steps": [sq.step("watermark", text="DRAFT"), sq.step("compress")]})
    out = bt.out.path
    bt.go.click()
    assert wait_until(qapp_85, lambda: bt.go.isEnabled() and bool(bt.items) and all(i.status != "waiting" for i in bt.items), 120)
    assert [i.status for i in bt.items] == ["done", "done"], [(i.status, i.message) for i in bt.items]
    assert "DRAFT" in text_of(os.path.join(out, "a.pdf")) and "DRAFT" in text_of(os.path.join(out, "sub", "b.pdf"))
    assert "2 done" in bt.result.msg.text() and "→" in bt.result.msg.text()               # (compress: the sizes)
    bt.go.click()                                                                        # again: nothing to do
    qapp_85.processEvents()
    assert "Nothing to do" in bt.result.msg.text()


def test_a_sequence_with_a_lock_asks_for_the_password_when_it_runs(qapp_85, page, tmp_path, monkeypatch):  # noqa: F811
    src = make_pdf(tmp_path / "one.pdf", 1)
    bt = page.show_tool("batch")
    bt.open_path(str(tmp_path))
    bt.files = [src]
    bt.src.clear()
    bt.out.set(str(tmp_path / "locked"), emit=False)
    bt.use_sequence({"name": "Lock", "steps": [sq.step("rotate"), sq.step("protect")]})
    bt.out.set(str(tmp_path / "locked"), emit=False)
    answers = iter([("pw1", True), ("pw1", True)])
    asked = []
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: asked.append(a[1]) or next(answers)))
    bt.go.click()
    assert wait_until(qapp_85, lambda: bt.go.isEnabled() and bool(bt.items) and bt.items[0].status != "waiting", 120)
    assert bt.items[0].status == "done" and asked[0].startswith("Step 2") and len(asked) == 2      # (typed twice)
    assert text_of(bt.items[0].out, "pw1")
    with open(sq.path(), "a+", encoding="utf-8") as f:
        f.seek(0)
        assert "pw1" not in f.read()
    # cancelled: nothing starts
    bt.items = []
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))
    bt.out.set(str(tmp_path / "locked2"), emit=False)
    bt.go.click()
    assert bt.items == [] and bt.go.isEnabled()


def test_the_dialog_makes_changes_copies_and_deletes_sequences(qapp_85, settings, monkeypatch):  # noqa: F811
    from udp.gui.pdf_sequence_ui import SequenceDialog, read_options, write_options
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warned.append(a[2])))
    dlg = SequenceDialog(None, settings)
    assert dlg.seq_list.count() == len(sq.BUILTIN) and "(starter)" in dlg.seq_list.item(0).text()
    assert not dlg.save_b.isEnabled() and not dlg.del_b.isEnabled() and dlg.copy_b.isEnabled()    # a starter: look only
    dlg.copy_b.click()
    assert dlg.seq_list.count() == len(sq.BUILTIN) + 1 and dlg.name.text().endswith("(copy)")
    assert dlg.save_b.isEnabled() and dlg.del_b.isEnabled() and dlg.step_list.count() == 2
    # change the second step (compress) to the smallest, add a rotate step, move it first
    dlg.step_list.setCurrentRow(1)
    dlg._form.c["level"].setCurrentIndex(dlg._form.c["level"].findData("strong"))
    dlg._add("rotate")
    assert [s["action"] for s in dlg.steps] == ["ocr", "compress", "rotate"]
    dlg._move(-1)
    dlg._move(-1)
    dlg._move(-1)
    assert [s["action"] for s in dlg.steps][0] == "rotate" and dlg.step_list.currentRow() == 0
    dlg.name.setText("Mine")
    assert dlg.save_b.click() is None
    saved = sq.find("Mine")
    assert [s["action"] for s in saved["steps"]] == ["rotate", "ocr", "compress"] and saved["steps"][2]["options"]["level"] == "strong"
    # a rule broken: said, not saved
    dlg._add("to_word")
    assert "last step" in dlg.note.text()
    dlg.save_b.click()
    assert warned and "last step" in warned[-1] and len(sq.find("Mine")["steps"]) == 3
    # use it
    dlg._remove()
    dlg.use_b.click()
    assert dlg.chosen["name"] == "Mine" and len(dlg.chosen["steps"]) == 3
    dlg2 = SequenceDialog(None, settings, "Mine")
    assert dlg2.name.text() == "Mine" and dlg2.del_b.isEnabled()
    dlg2.del_b.click()
    assert sq.find("Mine") is None
    dlg2._new()
    assert dlg2.name.text() == "" and not dlg2.steps and dlg2.save_b.isEnabled() and not dlg2.use_b.isEnabled()
    dlg2.save_b.click()                                                                 # no name: said
    assert "name" in warned[-1].lower()
    # the forms and the saved options agree for every step a sequence can have
    from types import SimpleNamespace

    from udp.gui.pdf_extras import BatchTool
    for k in sq.STEP_ACTIONS:
        if k == "protect":
            continue
        w = BatchTool._options(SimpleNamespace(s=settings), k)
        write_options(k, w.c, sq.clean_options(k, {}))
        assert read_options(k, w.c) == sq.clean_options(k, {}), k
    w = BatchTool._options(SimpleNamespace(s=settings), "watermark")
    write_options("watermark", w.c, {"text": "COPY", "angle": 0, "opacity": 0.5, "size": 80, "color": "#2c5aa0"})
    assert read_options("watermark", w.c) == sq.clean_options(
        "watermark", {"text": "COPY", "angle": 0, "opacity": 0.5, "size": 80, "color": "#2c5aa0"})
