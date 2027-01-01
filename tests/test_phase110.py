"""Phase 110 – Reader comfort: one calm toolbar (View, read-aloud speed and auto-scroll in small pop-ups), the voice
speed shown as 1.0×, focus mode (F11 / Esc), the side menu folding in the Reader, Ink darken for faded scans, the
offline dictionary (WordNet, read from its own text files), notes & highlights exported to Markdown or Word."""
from __future__ import annotations

import io
import os
import tarfile

import pymupdf
import pytest

from udp import app_keys, config, reader_comfort as rcm, reader_core as rc, wordnet_lite as wnl
from udp.library import Library


# ------------------------------------------------------------------ helpers
def faded_pdf(path, pages=3):
    d = pymupdf.open()
    for i in range(pages):
        pg = d.new_page(width=420, height=300)
        pg.insert_textbox(pymupdf.Rect(30, 30, 390, 270), f"Page {i + 1}. A faded old scan of printed words. " * 6,
                          fontsize=14, color=(0.62, 0.62, 0.62))
    d.save(str(path))
    return str(path)


def mean_gray(pix: pymupdf.Pixmap) -> float:
    import numpy as np
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * pix.n]
    return float(a.mean())


# ------------------------------------------------------------------ Ink darken
def test_ink_darken_makes_faded_writing_dark_and_keeps_the_paper_white(tmp_path):
    d = rc.open_document(faded_pdf(tmp_path / "f.pdf"))
    plain = rc.render_page(d, 0, 1.5, "Normal")
    dark = rc.render_page(d, 0, 1.5, "Normal", ink_darken=True)
    assert (dark.width, dark.height) == (plain.width, plain.height)
    assert mean_gray(dark) < mean_gray(plain) - 3                      # more ink
    import numpy as np
    a = np.frombuffer(dark.samples, dtype=np.uint8).reshape(dark.height, dark.stride)[:, :dark.width * 3]
    b = np.frombuffer(plain.samples, dtype=np.uint8).reshape(plain.height, plain.stride)[:, :plain.width * 3]
    assert int(a.min()) < 60 and int(b.min()) > 100                    # faded to begin with, near black now
    assert (a == 255).mean() > 0.6                                     # the paper is still white
    d.close()


def test_ink_darken_leaves_dark_pages_and_blank_pages_alone():
    dark = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    dark.set_rect(dark.irect, (20, 20, 20))
    assert rcm.ink_darken(dark) is dark
    white = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    white.set_rect(white.irect, (255, 255, 255))
    assert rcm.ink_darken(white) is white                              # no range to stretch


def test_ink_darken_works_with_every_reading_theme(tmp_path):
    d = rc.open_document(faded_pdf(tmp_path / "f.pdf", 1))
    for name in rc.THEMES:
        pix = rc.render_page(d, 0, 1.0, name, ink_darken=True)
        assert pix.n == 3 and pix.width > 0
    d.close()


# ------------------------------------------------------------------ the voice speed
def test_voice_speed_is_shown_as_a_multiple():
    assert [rcm.speed_text(v) for v in (-1, 0, 0.2, 1)] == ["0.5×", "1.0×", "1.1×", "1.5×"]
    assert rcm.speed_value("1.2×") == pytest.approx(0.4) and rcm.speed_value("1,5x") == 1.0
    assert rcm.speed_value("0.2") == -1.0 and rcm.speed_value("9") == 1.0     # kept inside the range
    assert rcm.speed_value("fast") is None and rcm.speed_value("") is None


# ------------------------------------------------------------------ notes and highlights
def noted_doc(tmp_path):
    d = rc.open_document(faded_pdf(tmp_path / "n.pdf", 2))
    words = rc.page_words(d, 0)[:4]
    rc.add_markup_words(d, 0, words, "highlight")
    rc.add_note(d, 1, 60, 60, "Check this later – *really*")
    return d


def test_notes_are_collected_in_page_order(tmp_path):
    d = noted_doc(tmp_path)
    notes = rcm.collect_notes(d.doc)
    assert [(n["page"], n["kind"]) for n in notes] == [(1, "Highlight"), (2, "Note")]
    assert notes[0]["text"].startswith("Page 1.") and notes[1]["note"].startswith("Check this later")
    assert rcm.collect_notes(None) == []
    d.close()


def test_notes_markdown_and_word_files(tmp_path):
    d = noted_doc(tmp_path)
    md = tmp_path / "n.md"
    assert rcm.export_notes(d.doc, str(md), "My book") == str(md)
    text = md.read_text(encoding="utf-8")
    assert text.startswith("# My book") and "## Page 1" in text and "## Page 2" in text
    assert "> Page 1." in text and "**Highlight**" in text and "Check this later" in text
    assert "\\*really\\*" in text                                          # Markdown characters are escaped
    out = tmp_path / "n.docx"
    rcm.export_notes(d.doc, str(out))
    import docx
    body = "\n".join(p.text for p in docx.Document(str(out)).paragraphs)
    assert "Page 1" in body and "Check this later" in body and "Highlight" in body
    d.close()


def test_an_empty_notes_file_says_so(tmp_path):
    d = rc.open_document(faded_pdf(tmp_path / "e.pdf", 1))
    out = tmp_path / "e.md"
    rcm.export_notes(d.doc, str(out), "Empty")
    assert "Nothing is highlighted or noted" in out.read_text(encoding="utf-8")
    d.close()


# ------------------------------------------------------------------ the look-up window's text
def test_lookup_text_shows_offline_at_once_and_online_when_it_comes():
    assert "Looking up" in rcm.lookup_text(None, None, looking=True)
    t = rcm.lookup_text(["(noun) a <b>dog</b>"], None, looking=True)
    assert "Offline dictionary" in t and "&lt;b&gt;" in t and "Online" not in t         # escaped, not shown as markup
    both = rcm.lookup_text(["(noun) a"], ["(noun) b"])
    assert "Offline dictionary" in both and "<b>Online</b>" in both
    assert "needs internet" in rcm.lookup_text(["(noun) a"], None, error="timeout")     # offline answer is kept
    assert "offline dictionary below" in rcm.lookup_text(None, None, error="x")
    assert "No offline answer" in rcm.lookup_text(None, None, error="x", have_offline=True)
    assert rcm.lookup_text([], [], "") == "No English definition found."


# ------------------------------------------------------------------ WordNet from its text files
HEADER = ("  1 This software and database is being provided to you, the LICENSEE, by Princeton University\n"
          "  2 under the following license.\n")


def _data(rows):
    """data.* text with the byte offsets filled in: rows = [(ss_type, [words], gloss)] -> (text, [offsets])."""
    out, offs, pos = [HEADER], [], len(HEADER.encode())
    for ss, words, gloss in rows:
        ws = " ".join(f"{w} 0" for w in words)
        stub = f"{{off:08d}} 03 {ss} {len(words):02x} {ws} 000 | {gloss}\n"
        line = stub.format(off=pos)
        offs.append(pos)
        out.append(line)
        pos += len(line.encode())
    return "".join(out), offs


def mini_wordnet(d):
    d.mkdir(parents=True, exist_ok=True)
    noun, no = _data([("n", ["dog", "domestic_dog"], 'a member of the genus Canis; "the dog barked all night"'),
                      ("n", ["dog"], "informal term for a man"),
                      ("n", ["mouse"], "any of numerous small rodents"),
                      ("n", ["box"], "a container; with a lid")])
    verb, vo = _data([("v", ["run"], "move fast by using one's feet"), ("v", ["walk"], "use one's feet to advance")])
    adj, ao = _data([("a", ["good"], "having desirable qualities")])
    adv, _ = _data([])
    idx = HEADER
    files = {
        "index.noun": idx + f"box n 1 0 1 0 {no[3]:08d}\ndog n 2 1 @ 2 1 {no[0]:08d} {no[1]:08d}\n"
                            f"mouse n 1 0 1 0 {no[2]:08d}\n",
        "index.verb": idx + f"run v 1 0 1 0 {vo[0]:08d}\nwalk v 1 0 1 0 {vo[1]:08d}\n",
        "index.adj": idx + f"good a 1 0 1 0 {ao[0]:08d}\n",
        "index.adv": idx,
        "data.noun": noun, "data.verb": verb, "data.adj": adj, "data.adv": adv,
        "noun.exc": "mice mouse\n", "verb.exc": "running run\n", "adj.exc": "better good\nbest good\n", "adv.exc": "\n",
    }
    for name, text in files.items():
        # (newline="\n": WordNet's files have Unix line ends and the offsets above count them as one byte;
        #  Windows text mode wrote "\r\n" and every offset after the first line pointed mid-line)
        (d / name).write_text(text, encoding="utf-8", newline="\n")
    return d


def test_wordnet_defines_words_and_their_forms(tmp_path):
    wn = wnl.WordNet(mini_wordnet(tmp_path / "dict"))
    dog = wn.define("dog")
    assert dog[0].startswith("(noun) a member of the genus Canis") and "also: domestic dog" in dog[0]
    assert "“the dog barked all night”" in dog[0] and dog[1] == "(noun) informal term for a man"
    assert wn.define("Dogs")[0] == dog[0]                                # a plural, any case (suffix rule)
    assert wn.define("mice")[0].startswith("(noun) any of numerous small rodents")      # the exception list
    assert wn.define("running")[0].startswith("(verb) move fast")                        # an irregular form
    assert wn.define("walking")[0].startswith("(verb) use one's feet")                   # "-ing" rule
    assert wn.define("boxes")[0].startswith("(noun) a container; with a lid")            # "-es" rule, ";" kept
    assert wn.define("better")[0].startswith("(adjective) having desirable qualities")
    assert wn.define("zzzz") == [] and wn.define("") == [] and wn.define("aaa") == []


def test_a_word_with_two_kinds_lists_both(tmp_path):
    d = mini_wordnet(tmp_path / "dict")
    run_line = (d / "index.verb").read_text().split("run v 1 0 1 0 ")[1].split()[0]      # (the synset of "run")
    (d / "index.verb").write_text(HEADER + f"dog v 1 0 1 0 {run_line}\nrun v 1 0 1 0 {run_line}\n", encoding="utf-8",
                                   newline="\n")
    kinds = [x.split(")")[0] for x in wnl.WordNet(d).define("dog")]
    assert kinds[0] == "(noun" and "(verb" in kinds


def test_wordnet_install_takes_only_the_dictionary_files(tmp_path):
    src = mini_wordnet(tmp_path / "src")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for f in sorted(src.iterdir()):
            t.add(str(f), arcname=f"WordNet-3.0/dict/{f.name}")
        evil = tmp_path / "evil.txt"
        evil.write_text("x")
        t.add(str(evil), arcname="../../escaped.txt")
        t.add(str(evil), arcname="WordNet-3.0/dict/../../escaped2.txt")
        t.add(str(evil), arcname="WordNet-3.0/src/index.noun")            # not in a "dict" folder: ignored
    buf.seek(0)
    dest = tmp_path / "data" / "dict"
    assert wnl.install_from_tar(buf, dest) == len(wnl._NEEDED)
    assert wnl.installed(dest) and not (tmp_path / "escaped.txt").exists() and not (tmp_path / "data" / "escaped2.txt").exists()
    assert wnl.WordNet(dest).define("dog")
    assert not list(dest.glob("*.part"))


def test_a_wrong_archive_is_refused(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        f = tmp_path / "readme.txt"
        f.write_text("hello")
        t.add(str(f), arcname="WordNet-3.0/dict/index.noun")
    buf.seek(0)
    with pytest.raises(ValueError):
        wnl.install_from_tar(buf, tmp_path / "d")
    assert not wnl.installed(tmp_path / "d")


def test_the_shared_dictionary_follows_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.setattr(wnl, "_default", None)
    assert wnl.get() is None and wnl.define("dog") == []                  # not downloaded: nothing, no error
    mini_wordnet(wnl.dict_dir())
    assert wnl.installed() and wnl.define("dog")


# ------------------------------------------------------------------ keys and settings
def test_focus_key_and_new_settings():
    assert app_keys.DEFAULTS["reader.focus"] == ["F11"] and "reader.focus" in app_keys.CHANGEABLE
    assert app_keys.clash(app_keys.DEFAULTS, "reader.focus", "F11") == ""
    s = config.Settings()
    assert s.reader_ink_darken is False and s.reader_fold_nav is True


# ------------------------------------------------------------------ the Reader window
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a, "Paper")
    yield a
    theme.apply(a, "Dark")


@pytest.fixture()
def lib(tmp_path, settings):
    lb = Library(tmp_path / "lib.db")
    yield lb
    lb.close()


@pytest.fixture()
def reader(app, lib, tmp_path, settings):
    from udp.gui.library_page import ReaderView
    b = lib.add(faded_pdf(tmp_path / "b.pdf", 6))
    r = ReaderView(lib, settings)
    r.resize(1300, 860)
    r.show()
    assert r.open_book(lib.get(b.id))
    app.processEvents()
    yield r
    r.close_book()


def test_one_toolbar_with_the_rare_choices_in_pop_ups(reader):
    from PySide6.QtWidgets import QHBoxLayout
    lay = reader.bars.layout()
    assert lay.count() == 1 and isinstance(lay.itemAt(0), type(lay.itemAt(0))) and isinstance(lay.itemAt(0).layout(), QHBoxLayout)
    for w in (reader.mode_box, reader.effect_box, reader.fit_box, reader.theme_box, reader.font_plus, reader.font_minus,
              reader.reflow_b, reader.ink_box, reader.focus_btn):
        assert not reader.bars.isAncestorOf(w) and reader.view_b.menu().actions()[0].defaultWidget().isAncestorOf(w)
    assert reader.speed_b.menu().actions()[0].defaultWidget().isAncestorOf(reader.tts_rate)
    scroll = reader.scroll_b.menu().actions()[0].defaultWidget()
    assert scroll.isAncestorOf(reader.auto_box) and scroll.isAncestorOf(reader.auto_speed)
    for b in (reader.view_b, reader.speed_b, reader.scroll_b):
        assert len(b.toolTip()) <= 45
    assert reader.bars.minimumSizeHint().width() <= 1366 - 64 - 48        # fits 1366 px beside the folded menu


def test_the_choices_in_the_pop_ups_still_work(app, reader, settings):
    r = reader
    r.theme_box.setCurrentIndex(r.theme_box.findData("Sepia"))
    assert r.theme == "Sepia"
    r.mode_box.setCurrentIndex(r.mode_box.findData("scroll"))
    assert r.mode == "scroll" and settings.reader_mode == "scroll"
    r.auto_box.setCurrentIndex(r.auto_box.findData("smooth"))
    assert r.auto_timer.isActive()
    r.auto_box.setCurrentIndex(0)
    assert not r.auto_timer.isActive()
    assert [a.text() for a in r.tts_b.menu().actions()]                       # the voice menu is still on its arrow


def test_voice_speed_shows_as_a_multiple_and_keeps_its_value(app, reader):
    r = reader
    assert r.tts_rate.text() == "1.0×" and r.speed_b.text() == "1.0×" and r._speed() == 1.0
    r.tts_rate.setValue(0.4)
    assert r.tts_rate.text() == "1.2×" and r.speed_b.text() == "1.2×" and r._speed() == pytest.approx(1.2)
    r.tts_rate.lineEdit().setText("0.8×")
    r.tts_rate.interpretText()
    assert r.tts_rate.value() == pytest.approx(-0.4) and r._speed() == pytest.approx(0.8)
    r.tts_rate.stepBy(1)
    assert r.tts_rate.value() == pytest.approx(-0.2) and r.speed_b.text() == "0.9×"


def _f11(r):
    from PySide6.QtGui import QShortcut
    return [s for s in r.findChildren(QShortcut) if s.key().toString() == "F11"]


def test_focus_mode_shows_only_the_page_and_comes_back(app, reader):
    r = reader
    seen = []
    r.focus_changed.connect(seen.append)
    r.side_b.setChecked(True)
    r._toggle_side()
    assert r.side.isVisible() and r.bars.isVisible()
    assert r.set_focus(True) is True and r._focus
    app.processEvents()
    assert r.bars.isHidden() and r.side.isHidden() and seen == [True]
    assert r._esc_focus.isEnabled()
    assert r.set_focus(True) is True and seen == [True]                      # again: nothing more happens
    r.set_focus(False)
    app.processEvents()
    assert not r._focus and r.bars.isVisible() and r.side.isVisible() and seen == [True, False]
    assert not r._esc_focus.isEnabled()


def test_f11_and_esc_toggle_focus_mode(app, reader):
    r = reader
    f11 = _f11(r)
    assert f11
    f11[0].activated.emit()
    assert r._focus
    r._esc_focus.activated.emit()
    assert not r._focus
    f11[0].activated.emit()
    f11[0].activated.emit()
    assert not r._focus


def test_focus_mode_needs_a_book_and_ends_with_it(app, lib, reader, settings):
    from udp.gui.library_page import ReaderView
    empty = ReaderView(lib, settings)
    assert empty.set_focus(True) is False and not empty._focus
    r = reader
    seen = []
    r.focus_changed.connect(seen.append)
    r.set_focus(True)
    assert r.close_book() and not r._focus and seen == [True, False]         # a closed book never leaves focus mode


def test_focus_mode_keeps_a_notice_that_was_showing(app, reader):
    r = reader
    r.voice_bar.show()
    r.set_focus(True)
    assert r.voice_bar.isHidden()
    r.set_focus(False)
    assert not r.voice_bar.isHidden()


def test_ink_darken_toggle_changes_the_page_and_is_remembered(app, reader, settings):
    r = reader
    before = r.canvas.pixmap(0, 1.0).toImage()
    r.ink_box.setChecked(True)
    assert r.ink and settings.reader_ink_darken is True and not r.canvas.cache
    after = r.canvas.pixmap(0, 1.0).toImage()

    def mean(img):
        import numpy as np
        ptr = img.constBits()
        a = np.frombuffer(ptr, dtype=np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        return float(a.mean())
    assert mean(after) < mean(before) - 3
    r.ink_box.setChecked(False)
    assert not r.ink and settings.reader_ink_darken is False


def test_export_notes_from_the_annotate_menu(app, reader, tmp_path, monkeypatch):
    from udp.gui import library_page as lp
    r = reader
    texts = [a.text() for a in r.tool_b.menu().actions()]
    assert any("Export notes" in t for t in texts)
    shown = []
    monkeypatch.setattr(lp, "_tell", lambda _w, text: shown.append(text))    # (since 30 Dec 2026 it stands in the window's bottom line)
    r._export_notes()                                                       # nothing marked yet: it says so
    assert shown and "Nothing is highlighted" in shown[-1] and not hasattr(r, "notes_exported")
    rc.add_markup_words(r.doc, 0, rc.page_words(r.doc, 0)[:3], "highlight")
    out = tmp_path / "out.md"
    monkeypatch.setattr(lp.QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), "Markdown (*.md)"))
    r._export_notes()
    assert r.notes_exported == str(out) and "## Page 1" in out.read_text(encoding="utf-8")
    docx_out = tmp_path / "out2"
    monkeypatch.setattr(lp.QFileDialog, "getSaveFileName", lambda *a, **k: (str(docx_out), "Word document (*.docx)"))
    r._export_notes()
    assert os.path.exists(str(docx_out) + ".docx")


# ------------------------------------------------------------------ the library page and the window
def test_library_page_forwards_the_reader_signals(app, lib, tmp_path, settings):
    from udp.gui.library_page import LibraryPage
    b = lib.add(faded_pdf(tmp_path / "l.pdf", 3))
    page = LibraryPage(settings, lib)
    changed, focus = [], []
    page.view_changed.connect(lambda: changed.append(page.reader_open()))
    page.reader_focus.connect(focus.append)
    assert not page.reader_open()
    assert page.reader.open_book(lib.get(b.id))
    page.stack.setCurrentWidget(page.reader)
    assert changed[-1] is True and page.reader_open()
    page.reader.set_focus(True)
    page.reader.close_book()
    assert focus == [True, False]
    page.stack.setCurrentIndex(0)
    assert changed[-1] is False
    page.release_files([])


def test_the_side_menu_folds_while_a_book_is_open():
    from unittest.mock import MagicMock

    from udp.gui.main_window import MainWindow
    fake = MagicMock()
    fake.layouts = None
    fake.page_widgets = {}
    fake.current_page.return_value = "library"
    assert MainWindow.fold_place(fake, "library") == ""                     # the page isn't built yet
    fake.page_widgets["library"] = MagicMock(reader_open=lambda: False)
    assert MainWindow.fold_place(fake, "library") == ""
    fake.page_widgets["library"] = MagicMock(reader_open=lambda: True)
    assert MainWindow.fold_place(fake, "library") == "reader"
    assert MainWindow._fold_setting(fake, "reader") == "reader_fold_nav"
    assert MainWindow.fold_place(fake, "pdf") == "pdf"                       # the others as before


def test_the_window_hides_its_menu_and_fills_the_screen_in_focus_mode():
    from unittest.mock import MagicMock

    from udp.gui.main_window import PAGE_MARGINS, MainWindow
    fake = MagicMock()
    fake.layouts = None
    fake.headers = {"library": MagicMock()}
    fake.pages = {"library": MagicMock()}
    fake._reader_fullscreen = False
    fake.isFullScreen.return_value = False
    fake.isMaximized.return_value = True
    MainWindow._reader_focus(fake, True)
    fake.side_nav.setVisible.assert_called_with(False)
    fake.statusBar().setVisible.assert_called_with(False)
    fake.headers["library"].setVisible.assert_called_with(False)
    fake.pages["library"].layout().setContentsMargins.assert_called_with(0, 0, 0, 0)
    fake.showFullScreen.assert_called_once()
    fake.isFullScreen.return_value = True
    MainWindow._reader_focus(fake, False)
    fake.side_nav.setVisible.assert_called_with(True)
    fake.headers["library"].setVisible.assert_called_with(True)
    fake.pages["library"].layout().setContentsMargins.assert_called_with(*PAGE_MARGINS)
    fake.showMaximized.assert_called_once()
