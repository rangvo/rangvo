"""Phase 66: subtitles burned into a copy of a video (a file, a track inside it – text or DVD pictures – or the speech,
any script shaped properly), from the Converter and the Player; the screen recorder's click rings."""
import os
import subprocess
import time

import pytest

from .test_phase34 import app, pump, wait  # noqa: F401  (app: the shared Qt fixture)

pytestmark = pytest.mark.skipif(not __import__("udp.vsubs", fromlist=["x"]).can_burn(),
                                reason="needs an FFmpeg with libass")


def _ff():
    from udp.tools import ffmpeg_exe
    return ffmpeg_exe()


def _video(path, secs=3, colour="0x335577", size="640x360"):
    subprocess.run([_ff(), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}:d={secs}:r=25",
                    "-f", "lavfi", "-i", f"sine=d={secs}", "-shortest", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    return str(path)


def _frame(video, t, out):
    subprocess.run([_ff(), "-v", "error", "-y", "-ss", str(t), "-i", str(video), "-frames:v", "1", str(out)],
                   check=True)
    from PIL import Image
    return Image.open(out).convert("RGB")


def _bright(img, box) -> int:
    """How many light pixels (text) a part of a frame has."""
    crop = img.crop(box)
    data = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
    return sum(1 for p in data if sum(p) > 600)


SRT = "1\n00:00:00,500 --> 00:00:02,500\nআমার <b>সোনার</b> বাংলা – Hello\n\n2\n00:00:02,600 --> 00:00:02,900\nदो\n"


# ================================================================== reading subtitle files
def test_subtitle_files_are_read_cleaned_and_shifted(tmp_path):
    from udp import vsubs
    (tmp_path / "Film.mkv").write_bytes(b"x")
    for n in ("Film.srt", "Film.en.srt", "Film.bn.ass", "Other.srt", "Film.txt"):
        (tmp_path / n).write_text("x")
    assert [os.path.basename(p) for p in vsubs.sidecar_files(str(tmp_path / "Film.mkv"))] == [
        "Film.bn.ass", "Film.en.srt", "Film.srt"]
    (tmp_path / "w.srt").write_bytes("1\n00:00:01,000 --> 00:00:02,000\nCafé\n".encode("cp1252"))
    copy, text = vsubs.prepare_file(str(tmp_path / "w.srt"), str(tmp_path), shift=1.5)
    assert "Café" in text and "00:00:02,500 --> 00:00:03,500" in text
    assert open(copy, encoding="utf-8").read() == text
    (tmp_path / "v.vtt").write_text("WEBVTT\n\nintro\n00:01.000 --> 00:02.500 align:start\n<v Ana>Hello</v>\n\n"
                                    "01:00:00.000 --> 01:00:01.000\nLate\n", encoding="utf-8")
    _c, vt = vsubs.prepare_file(str(tmp_path / "v.vtt"), str(tmp_path))
    assert "1\n00:00:01,000 --> 00:00:02,500\nHello" in vt and "01:00:00,000" in vt
    ass = "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hi\n"
    assert "0:00:00.50,0:00:01.50" in vsubs.shift_ass(ass, -0.5)
    (tmp_path / "empty.srt").write_text("nothing here")
    with pytest.raises(vsubs.SubError, match="no subtitles"):
        vsubs.prepare_file(str(tmp_path / "empty.srt"), str(tmp_path))
    with pytest.raises(vsubs.SubError):
        vsubs.prepare_file(str(tmp_path / "Film.txt"), str(tmp_path))
    a = vsubs.srt_to_ass(SRT, {"size": "large", "colour": "yellow", "box": True, "position": "top"})
    assert "{\\b1}সোনার{\\b0}" in a and "Dialogue: 0,0:00:00.50,0:00:02.50" in a
    style = next(ln for ln in a.splitlines() if ln.startswith("Style:"))
    assert ",26,&H0000E6FF," in style and ",3," in style and style.split(",")[18] == "8"   # size, colour, box, top
    restyled = vsubs.restyle_ass("Style: Main,Arial,40,&H00FFFFFF\nDialogue: x", {"size": "small"})
    assert restyled.startswith("Style: Main,") and ",16," in restyled


# ================================================================== burning in
def test_burn_a_file_a_track_and_dvd_pictures(tmp_path):
    from udp import converter as cv
    from udp import vsubs
    from udp.config import Settings
    s = Settings()
    s.use_gpu = False
    v = _video(tmp_path / "talk.mp4")
    (tmp_path / "talk.srt").write_text(SRT, encoding="utf-8")
    plain = _frame(v, 1.5, tmp_path / "plain.png")
    # the file next to the video, at the top, in a box
    job = cv.ConvertJob([v], "subtitles", options={"sub_source": "sidecar", "position": "top", "box": True},
                        output_dir=str(tmp_path))
    out = cv.run_job(job, s)
    assert out.endswith("talk_subtitled.mp4") and cv.probe_media(out).has_audio
    img = _frame(out, 1.5, tmp_path / "a.png")
    assert _bright(img, (0, 0, 640, 90)) > 150 and _bright(img, (0, 270, 640, 360)) < 20
    assert _bright(plain, (0, 0, 640, 90)) == 0
    assert _bright(_frame(out, 0.2, tmp_path / "early.png"), (0, 0, 640, 360)) < 10       # before the first line
    # a text track inside the video, bottom, yellow
    mkv = str(tmp_path / "with track.mkv")
    subprocess.run([_ff(), "-v", "error", "-y", "-i", v, "-i", str(tmp_path / "talk.srt"), "-map", "0", "-map", "1",
                    "-c", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=ben", mkv], check=True)
    tr = vsubs.tracks(mkv)
    assert tr == [{"index": 0, "codec": "subrip", "language": "ben", "title": "", "picture": False}]
    assert "ben" in vsubs.track_label(tr[0])
    out2 = cv.run_job(cv.ConvertJob([mkv], "subtitles", options={"sub_source": "track", "track": 0,
                                                                  "colour": "yellow"}, output_dir=str(tmp_path)), s)
    assert out2.endswith(".mkv")
    img2 = _frame(out2, 1.5, tmp_path / "b.png")
    part = img2.crop((0, 270, 640, 360))
    data = part.get_flattened_data() if hasattr(part, "get_flattened_data") else part.getdata()
    yellow = sum(1 for p in data if p[0] > 200 and p[1] > 180 and p[2] < 90)
    assert yellow > 80
    assert not vsubs.tracks(out2)                                      # (the track itself is not copied)
    # DVD / Blu-ray picture subtitles are laid over the picture (FFmpeg can't make such a track to test with,
    # so the command is checked)
    vf, complex_ = vsubs.filter_for({"track": 1, "picture": True})
    assert complex_ and vf == "[0:v][0:s:1]overlay=(W-w)/2:(H-h)"
    job = cv.ConvertJob([v], "subtitles", options={"_burn": {"track": 1, "picture": True}})
    cmd = cv.build_commands(job, cv.probe_media(v), str(tmp_path / "o.mp4"), s)[0]
    i = cmd.index("-filter_complex")
    assert cmd[i + 1].startswith("[0:v][0:s:1]overlay") and cmd[cmd.index("-map") + 1] == "[vout]"
    # nothing next to the video: said plainly
    lone = _video(tmp_path / "lone.mp4", 1)
    with pytest.raises(ValueError, match="No subtitle file next to lone.mp4"):
        cv.run_job(cv.ConvertJob([lone], "subtitles", options={"sub_source": "sidecar"},
                                 output_dir=str(tmp_path)), s)
    assert not [f for f in os.listdir(tmp_path) if ".udp-part" in f]


def test_subtitles_from_the_speech(tmp_path, monkeypatch):
    from udp import converter as cv
    from udp import vsmart
    from udp.config import Settings
    s = Settings()
    s.use_gpu = False
    v = _video(tmp_path / "lecture.mp4")
    (tmp_path / "lecture.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nmine\n")   # already there: kept
    monkeypatch.setattr(vsmart, "available", lambda: True)
    monkeypatch.setattr(vsmart, "have_model", lambda k: True)
    monkeypatch.setattr(vsmart, "read_sound", lambda p, a, b: [0.0] * 16000)
    seen = {}

    def fake(audio, key, lang, translate, progress, stop):
        seen.update(key=key, lang=lang)
        progress(1.0)
        return [{"start": 0.4, "end": 2.4, "text": "নমস্কার, আজকের পাঠ",
                 "words": [(0.4, 1.0, " নমস্কার,"), (1.1, 1.6, " আজকের"), (1.7, 2.4, " পাঠ")]}], "bn"
    monkeypatch.setattr(vsmart, "transcribe", fake)
    steps = []
    job = cv.ConvertJob([v], "subtitles", options={"sub_source": "speech", "speech_lang": "bn",
                                                   "speech_model": "tiny"}, output_dir=str(tmp_path))
    out = cv.run_job(job, s, on_progress=steps.append)
    assert seen == {"key": "tiny", "lang": "bn"} and steps[-1] == 100.0 and max(steps[:-1]) <= 100
    made = job.options["made_srt"]
    assert os.path.basename(made) == "lecture (speech).srt" and "নমস্কার" in open(made, encoding="utf-8").read()
    assert open(tmp_path / "lecture.srt").read().endswith("mine\n")
    assert _bright(_frame(out, 1.5, tmp_path / "s.png"), (0, 270, 640, 360)) > 80
    monkeypatch.setattr(vsmart, "transcribe", lambda *a, **k: ([], "bn"))
    with pytest.raises(Exception, match="No speech"):
        cv.run_job(cv.ConvertJob([v], "subtitles", options={"sub_source": "speech"}, output_dir=str(tmp_path)), s)


def test_converter_tab_and_player_send_it(app, tmp_path):  # noqa: F811
    from udp.config import Settings
    from udp.converter import ConverterQueue
    from udp.gui.converter_tab import ConverterTab
    s = Settings()
    q = ConverterQueue.__new__(ConverterQueue)
    added = []
    q.add_batch = lambda files, op, preset, opts, out: added.append((files, op, opts))
    q.list_jobs = lambda: []
    q.subscribe = lambda fn: None
    tab = ConverterTab(q, s)
    v = _video(tmp_path / "clip.mkv", 1)
    mkv = str(tmp_path / "t.mkv")
    (tmp_path / "t.srt").write_text(SRT, encoding="utf-8")
    subprocess.run([_ff(), "-v", "error", "-y", "-i", v, "-i", str(tmp_path / "t.srt"), "-map", "0", "-map", "1",
                    "-c", "copy", "-c:s", "srt", mkv], check=True)
    tab.add_files([mkv])
    tab.preset_burn("")
    assert tab.op.currentData() == "subtitles" and tab.sb_side.isChecked()
    assert wait(app, lambda: tab.sb_tracks.count() and tab.sb_tracks.itemData(0) == 0, 20)
    tab.sb_tracks.setCurrentIndex(0)
    tab.sb_track.setChecked(True)
    tab.sb_size.setCurrentIndex(tab.sb_size.findData("large"))
    tab.sb_back.setCurrentIndex(tab.sb_back.findData("box"))
    tab.sb_shift.setValue(-0.5)
    tab._start()
    files, op, opts = added[-1]
    assert op == "subtitles" and opts["sub_source"] == "track" and opts["track"] == 0
    assert opts["size"] == "large" and opts["box"] and not opts["outline"] and opts["shift"] == -0.5
    assert s.burn_style["size"] == "large"                              # (remembered)
    tab.add_files([v])
    tab.preset_burn(str(tmp_path / "t.srt"))
    assert tab.sb_file.isChecked() and tab._options("subtitles")["sub_file"].endswith("t.srt")
    tab.sb_path.setText(str(tmp_path / "missing.srt"))
    with pytest.raises(ValueError, match="Choose the subtitle file"):
        tab._options("subtitles")
    # the Player's Tools menu sends the video and the subtitle file shown
    from udp.gui.player_page import PlayerPage
    pl = PlayerPage(s)
    got = []
    pl.burn_subs_requested.connect(lambda a, b: got.append((a, b)))
    pl._current_file = lambda: v
    pl._need_file = lambda: True
    pl.engine.tracks = lambda: [{"type": "sub", "selected": True, "external-filename": "x.srt"}]
    pl._burn_subs()
    assert got == [(v, "x.srt")]
    pl.shutdown()


# ================================================================== click rings
def test_click_rings(tmp_path):
    from PIL import Image
    from udp import vsubs
    ass = vsubs.clicks_ass([(0.5, 320, 180, "left"), (1.0, 100, 100, "right"), (1.2, 900, 50, "left"),
                            (-1, 5, 5, "left")], 640, 360)
    assert ass.count("Dialogue:") == 4                                    # two per click on the picture
    assert "PlayResX: 640" in ass and "&H0000C4FF" in ass and "&H00FF8C4F" in ass        # yellow left, blue right
    p = tmp_path / "c.ass"
    p.write_text(vsubs.clicks_ass([(0.0, 320, 180, "left")], 640, 360, duration=2.0))
    subprocess.run([_ff(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=1:r=25", "-vf",
                    f"ass={vsubs._esc(str(p))}", "-frames:v", "5", str(tmp_path / "f%d.png")], check=True)
    im = Image.open(tmp_path / "f5.png").convert("RGB")
    xs = [x for x in range(240, 400) if im.getpixel((x, 180))[2] < 100]       # yellow ring across the middle
    ys = [y for y in range(100, 260) if im.getpixel((320, y))[2] < 100]
    assert xs and ys and abs((xs[0] + xs[-1]) / 2 - 320) <= 2 and abs((ys[0] + ys[-1]) / 2 - 180) <= 2


def test_recorder_adds_click_rings_and_keeps_the_recording(tmp_path, monkeypatch):
    from PIL import Image
    from udp import recorder as rc
    from udp.config import Settings
    s = Settings()
    s.use_gpu = False
    src = ["-f", "lavfi", "-i", "color=c=gray:s=640x360:r=25"]
    r = rc.Recorder(rc.RecordOptions(output_dir=str(tmp_path), click_highlights=True, test_source=src), s)
    r.start()
    time.sleep(2.2)
    r.clicks = [(1.0, 320, 180, "left"), (1.5, 100, 300, "right")]
    steps = []
    out = r.stop(steps.append)
    assert out.endswith(".mp4") and steps and not r.note
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".mkv")]
    subprocess.run([_ff(), "-v", "error", "-y", "-ss", "1.15", "-i", out, "-frames:v", "1",
                    str(tmp_path / "r.png")], check=True)
    im = Image.open(tmp_path / "r.png").convert("RGB")
    assert any(im.getpixel((x, 180))[2] < 100 and im.getpixel((x, 180))[0] > 150 for x in range(300, 320))
    # the rings fail: the recording is kept, said so
    r2 = rc.Recorder(rc.RecordOptions(output_dir=str(tmp_path / "b"), click_highlights=True, test_source=src), s)
    r2.start()
    time.sleep(1.5)
    r2.clicks = [(0.5, 10, 10, "left")]
    monkeypatch.setattr(rc.Recorder, "_with_rings", lambda self, progress=None: (_ for _ in ()).throw(
        RuntimeError("no libass")))
    out2 = r2.stop()
    assert os.path.exists(out2) and out2.endswith(".mp4") and "couldn't be added" in r2.note
    # without clicks: no extra pass (plain copy)
    r3 = rc.Recorder(rc.RecordOptions(output_dir=str(tmp_path / "c"), click_highlights=True, test_source=src), s)
    r3.start()
    time.sleep(1.2)
    called = []
    monkeypatch.setattr(rc.Recorder, "_with_rings", lambda self, progress=None: called.append(1))
    assert r3.stop().endswith(".mp4") and not called


def test_recorder_page_option(app, tmp_path):  # noqa: F811
    from udp.config import Settings
    from udp.gui.recorder_page import RecorderPage
    s = Settings()
    s.record_clicks = True
    page = RecorderPage(s)
    assert page.clicks.isChecked() and page.options().click_highlights
    page.clicks.setChecked(False)
    assert not page.options().click_highlights
    assert "click highlights are not included" not in " ".join(
        w.text() for w in page.findChildren(__import__("PySide6.QtWidgets", fromlist=["QLabel"]).QLabel))
    page.close()
