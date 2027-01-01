"""Phase 36: the multi-track video editor – the project model and its edits, the live preview cut lists, the export
render and the OpenTimelineIO interchange (the screen is tested further down)."""
import json
import os
import shutil
import subprocess
import time

import pytest

from udp import vedit as ve
from udp.tools import ffmpeg_exe

pytestmark = pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg")


def _make(path, colour="red", seconds=4, size="320x240", rate=25, tone=440, audio=True):
    args = [ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s={size}:r={rate}:d={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}", "-shortest", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True)
    return str(path)


def _tone(path, tone=220, seconds=6):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}",
                    str(path)], check=True)
    return str(path)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    from PIL import Image
    Image.new("RGB", (640, 480), (0, 200, 0)).save(d / "green.png")
    return {"red": _make(d / "red.mp4", "red", 4, "640x360", 25, 440),
            "blue": _make(d / "blue.mp4", "blue", 3, "1280x720", 30, 880),
            "mute": _make(d / "mute.mp4", "yellow", 2, audio=False),
            "music": _tone(d / "music.wav"), "green": str(d / "green.png"), "dir": str(d)}


def _project(media):
    p = ve.Project.new()
    red = p.add_media(media["red"])
    blue = p.add_media(media["blue"])
    v1 = p.tracks_of("video")[-1]
    a = p.place(red.id, v1.id, 0)
    b = p.place(blue.id, v1.id, 4)
    return p, red, blue, v1, a, b


# ------------------------------------------------------------------ model and edits
def test_media_and_placing(media):
    p = ve.Project.new()
    assert [t.name for t in p.tracks] == ["V2", "V1", "A1", "A2"]
    red = p.add_media(media["red"])
    assert red.kind == "video" and red.has_audio and abs(red.duration - 4) < 0.1 and red.width == 640
    assert (p.width, p.height, p.fps) == (640, 360, 25)                   # the first video sets the project
    assert p.add_media(media["red"]) is red                                # (the same file only once)
    blue = p.add_media(media["blue"])
    assert (p.width, p.fps) == (640, 25)                                   # (only the first one)
    pic = p.add_media(media["green"])
    assert pic.kind == "image" and pic.duration == 0
    song = p.add_media(media["music"])
    assert song.kind == "audio" and not song.has_video
    mute = p.add_media(media["mute"])
    v1, v2 = p.tracks_of("video")[1], p.tracks_of("video")[0]
    a1 = p.tracks_of("audio")[0]
    ids = p.place(red.id, v1.id, 0)
    assert len(ids) == 2                                                   # picture + its sound, linked
    c, s = p.clip(ids[0]), p.clip(ids[1])
    assert c.link and c.link == s.link and p.track(s.track).name == "A1" and c.dur == 4.0
    with pytest.raises(ve.EditError):
        p.place(blue.id, v1.id, 2)                                         # on top of another clip: refused
    assert len(p.place(mute.id, v1.id, 4)) == 1                            # no sound: no audio clip
    with pytest.raises(ve.EditError):
        p.place(song.id, v1.id, 10)                                        # sound on a video track
    with pytest.raises(ve.EditError):
        p.place(pic.id, a1.id, 10)                                         # a picture on an audio track
    img = p.place(pic.id, v2.id, 1)
    assert p.clip(img[0]).dur == ve.IMAGE_SECONDS
    two = p.place(blue.id, v1.id, 6)                                       # A1 busy until 4 – 6..9 is free there
    assert p.track(p.clip(two[1]).track).name == "A1"
    p.place(song.id, a1.id, 10)
    three = p.place(blue.id, v1.id, 10)                                    # A1 busy at 10: its sound goes to A2
    assert p.track(p.clip(three[1]).track).name == "A2"
    four = p.place(red.id, v1.id, 17)                                      # A1 free again after the music (10..16)
    assert len(p.tracks_of("audio")) == 2 and p.track(p.clip(four[1]).track).name == "A1"


def test_move_trim_split_delete_ripple_gap_undoable(media):
    p, red, blue, v1, a, b = _project(media)
    before = json.dumps(p.to_dict())
    p.move([a[0]], 10)                                                     # the sound goes along
    assert p.clip(a[0]).start == 10 and p.clip(a[1]).start == 10
    with pytest.raises(ve.EditError):
        p.move([a[0]], -7)                                                 # onto the blue clip: nothing moves
    assert p.clip(a[0]).start == 10 and p.clip(a[1]).start == 10
    p.move([a[0]], 0, dtrack=-1)                                           # V1 → V2; its sound stays on A1
    assert p.track(p.clip(a[0]).track).name == "V2" and p.track(p.clip(a[1]).track).name == "A1"
    with pytest.raises(ve.EditError):
        p.move([a[0]], 0, dtrack=-1)                                       # nothing above V2
    p = ve.Project.from_dict(json.loads(before))                           # (Undo = a snapshot)
    assert p.clip(a[0]).start == 0
    # trim: not past the file's end, not into the neighbour, linked sound trimmed along
    p.trim(a[0], "out", 3)
    assert p.clip(a[0]).dur == 3 and p.clip(a[1]).dur == 3
    p.trim(a[0], "out", 20)
    assert p.clip(a[0]).dur == 4                                           # (the file is 4 s – and blue at 4)
    p.trim(b[0], "in", 2)
    assert p.clip(b[0]).start == 4                                         # (not before the file's beginning)
    p.trim(b[0], "in", 5)
    assert p.clip(b[0]).start == 5 and p.clip(b[0]).inp == 1 and p.clip(b[0]).dur == 2
    assert p.clip(b[1]).start == 5 and p.clip(b[1]).inp == 1
    p.trim(b[0], "in", 3)
    assert p.clip(b[0]).start == 4 and p.clip(b[0]).inp == 0               # (stops at the red clip)
    # split at the playhead: every clip under it, linked pieces stay linked
    new = p.split(2)
    assert len(new) == 2
    right_v, right_a = p.clip(new[0]), p.clip(new[1])
    assert right_v.start == 2 and right_v.inp == 2 and right_v.dur == 2 and right_v.link == right_a.link
    assert p.clip(a[0]).dur == 2 and right_v.link != p.clip(a[0]).link
    # ripple delete: the rest closes the gap
    p.delete([new[0]], ripple=True)
    assert p.clip(b[0]).start == 2 and p.clip(b[1]).start == 2
    assert p.duration() == 5
    # a gap closed
    p.move([b[0]], 3)
    assert p.remove_gap(v1.id, 3) == 3 and p.clip(b[0]).start == 2
    with pytest.raises(ve.EditError):
        p.remove_gap(v1.id, 1)                                             # (that's a clip, not a gap)
    # locked tracks refuse changes
    v1t = p.track(v1.id)
    v1t.locked = True
    with pytest.raises(ve.EditError):
        p.move([b[0]], 1)
    v1t.locked = False
    # unlink: the picture moves alone
    p.unlink([b[0]])
    p.move([b[0]], 1)
    assert p.clip(b[0]).start == 3 and p.clip(b[1]).start == 2
    assert p.edit_points()[:3] == [0.0, 2.0, 3.0]


def test_picture_plan_takes_the_highest_visible_track(media):
    p, red, blue, v1, a, b = _project(media)
    v2 = p.tracks_of("video")[0]
    pic = p.add_media(media["green"])
    p.place(pic.id, v2.id, 3, dur=2)                                       # green covers 3..5 above V1
    plan = [(round(s["t"], 3), round(s["dur"], 3), p.media_of(s["clip"]).kind if s["clip"] else None)
            for s in p.video_plan()]
    assert plan == [(0, 3, "video"), (3, 2, "image"), (5, 2, "video")]
    v2.muted = True                                                        # hidden track: not seen
    assert [s["dur"] for s in p.video_plan()] == [4, 3]
    v2.muted = False
    p.move([b[0]], 2)                                                      # a gap 7..9? no: blue 6..9, gap 5..6
    kinds = [None if s["clip"] is None else p.media_of(s["clip"]).kind for s in p.video_plan()]
    assert kinds == ["video", "image", None, "video"]


def test_save_and_open_with_moved_files(media, tmp_path):
    p, red, blue, v1, a, b = _project(media)
    p.set_gain([a[1]], -6)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    for k in ("red", "blue"):
        shutil.copy(media[k], proj_dir)
    q = ve.Project.new()
    for k in ("red", "blue"):
        q.add_media(str(proj_dir / os.path.basename(media[k])))
    q.place(next(iter(q.media)), q.tracks_of("video")[-1].id, 0)
    out = ve.save(q, str(proj_dir / "my.udpvideo"))
    moved = tmp_path / "elsewhere"
    shutil.move(str(proj_dir), str(moved))                                 # the folder moved with the project
    r = ve.load(str(moved / "my.udpvideo"))
    assert not r.missing() and len(r.clips) == 2 and r.path.endswith("my.udpvideo")
    assert json.load(open(moved / "my.udpvideo"))["format"] == "udp-video-project"
    with pytest.raises(ValueError):
        ve.Project.from_dict({"format": "something else"})
    assert out


# ------------------------------------------------------------------ preview
def test_preview_cut_lists_play_in_mpv(media, tmp_path):
    p, red, blue, v1, a, b = _project(media)
    music = p.add_media(media["music"])
    p.place(music.id, p.tracks_of("audio")[1].id, 1)
    p.set_gain([a[1]], -6)
    pic = p.add_media(media["green"])
    p.place(pic.id, p.tracks_of("video")[0].id, 2, dur=1)
    prev = ve.build_preview(p, str(tmp_path / "cache"))
    lines = open(prev.main, encoding="utf-8").read().splitlines()
    assert lines[0] == "# mpv EDL v0" and len(lines) == 5 and "still_" in lines[2]   # red, green, red, blue
    assert len(prev.audio) == 2 and "volume=-6.00dB" in prev.audio[0][2] and "between(t,0.0000,4.0000)" in \
        prev.audio[0][2]
    f = ve.mix_filter(prev, {prev.audio[0][0]: 2, prev.audio[1][0]: 3}, 640, 360, 25)
    assert "[aid2]" in f and "[aid3]" in f and "amix=inputs=2" in f and f.endswith("[vo]")
    try:
        import mpv
        player = mpv.MPV(vo="null", ao="null", keep_open="yes", idle="yes")
    except Exception:  # noqa: BLE001
        pytest.skip("no mpv here")
    try:
        player.audio_files = [x[0] for x in prev.audio]
        player.loadfile(prev.main)
        player.pause = True
        end = time.time() + 10
        while not player.track_list and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.3)
        ids = {t["external-filename"]: t["id"] for t in player.track_list
               if t["type"] == "audio" and t.get("external")}
        player.lavfi_complex = ve.mix_filter(prev, ids, 640, 360, 25)
        player.seek(5, "absolute", "exact")
        player.pause = False
        end = time.time() + 15
        while not player.eof_reached and time.time() < end:
            time.sleep(0.1)
        assert player.eof_reached and abs(player.time_pos - prev.duration) < 0.3
    finally:
        player.terminate()
    assert ve.build_preview(ve.Project.new(), str(tmp_path / "cache")) is None


# ------------------------------------------------------------------ export
def _frame_colour(path, t):
    import numpy as np
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-vf", "scale=32:18",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.uint8).reshape(18, 32, 3)[9, 16].tolist()


def _loudness_at(path, t, length=0.5):
    import numpy as np
    r = subprocess.run([ffmpeg_exe(), "-v", "error", "-ss", str(t), "-t", str(length), "-i", path, "-ac", "1", "-ar",
                        "8000", "-f", "s16le", "-"], capture_output=True, check=True)
    d = np.frombuffer(r.stdout, np.int16).astype(float)
    return float(np.sqrt((d ** 2).mean())) if len(d) else 0.0


def test_export_renders_the_timeline(media, tmp_path):
    p, red, blue, v1, a, b = _project(media)
    pic = p.add_media(media["green"])
    p.place(pic.id, p.tracks_of("video")[0].id, 1, dur=1)                  # green over red 1..2
    p.move([b[0]], 1)                                                      # blue 5..8, black 4..5
    music = p.add_media(media["music"])
    p.place(music.id, p.tracks_of("audio")[1].id, 0, dur=2)                # music 0..2 on A2
    p.set_gain([b[1]], -60)                                                # blue's sound almost off
    seen = []
    out = ve.export(p, str(tmp_path / "out.mp4"), progress=seen.append, preset="mp4_h264", quality="small")
    info = json.loads(subprocess.run([ve.ffprobe_exe(), "-v", "error", "-print_format", "json", "-show_streams",
                                      "-show_format", out], capture_output=True, text=True).stdout)
    assert abs(float(info["format"]["duration"]) - 8) < 0.15
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (640, 360) and seen and seen[-1] > 0.9
    red_px, green_px, black_px, blue_px = (_frame_colour(out, t) for t in (0.5, 1.5, 4.5, 6.5))
    assert red_px[0] > 180 and red_px[2] < 80
    assert green_px[1] > 150 and green_px[0] < 80
    assert max(black_px) < 30
    assert blue_px[2] > 180 and blue_px[0] < 80
    assert _loudness_at(out, 0.5) > _loudness_at(out, 3.0) * 1.2         # red's tone + music, then red's alone
    assert _loudness_at(out, 6.0) < 200                                     # blue's sound at −60 dB
    assert not os.path.exists(str(tmp_path / "out.rendering.mp4"))
    # the zone only, sound only
    p.zone = [5, 7]
    wav = ve.export(p, str(tmp_path / "zone.wav"), preset="wav", zone=tuple(p.zone))
    d = json.loads(subprocess.run([ve.ffprobe_exe(), "-v", "error", "-print_format", "json", "-show_format", wav],
                                  capture_output=True, text=True).stdout)
    assert abs(float(d["format"]["duration"]) - 2) < 0.1
    with pytest.raises(ve.EditError):
        ve.export_plan(ve.Project.new(), str(tmp_path / "x.mp4"))


def test_opentimelineio_export_reads_back(media, tmp_path):
    otio = pytest.importorskip("opentimelineio")
    p, red, blue, v1, a, b = _project(media)
    p.move([b[0]], 1)
    path = ve.save_otio(p, str(tmp_path / "cut.otio"))
    tl = otio.adapters.read_from_file(path)
    kinds = [t.kind for t in tl.tracks]
    assert kinds == ["Video", "Video", "Audio", "Audio"]
    v1t = tl.tracks[0]                                                      # (OTIO: bottom track first = V1)
    items = list(v1t)
    assert [type(i).__name__ for i in items] == ["Clip", "Gap", "Clip"]
    assert items[2].source_range.duration.to_seconds() == pytest.approx(3, abs=0.05)
    url = items[0].media_reference.target_url                           # a plain path, as Kdenlive reads it
    assert not url.startswith("file:") and os.path.samefile(url, media["red"]) and "\\" not in url
    assert tl.duration().to_seconds() == pytest.approx(8, abs=0.05)


def test_timecode_and_peaks(media, tmp_path):
    assert ve.timecode(61.5, 25) == "00:01:01:12"
    pk = ve.peaks(media["red"], str(tmp_path))
    assert 380 < len(pk) < 420 and pk.max() > 0.1                         # 100 a second (FFmpeg's sine: 1/8 loud)
    assert len(ve.peaks(media["red"], str(tmp_path))) == len(pk)            # (from the cache)
    assert ve.thumbnail(media["red"], 1.0)[:4] == b"\x89PNG"


# ------------------------------------------------------------------ the screen (offscreen, driven like a user)
@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def until(app, cond, secs=20):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        pump(app, 0.05)
    return cond()


def shot(w, name):
    d = os.environ.get("UDP_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        w.grab().save(os.path.join(d, f"{name}.png"))


def _editor(app, settings):
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 860)
    ed.show()
    pump(app, 0.2)
    return ed


def _centre(tl, clip, frac=0.5):
    from PySide6.QtCore import QPoint
    r = tl.clip_rect(clip)
    return QPoint(int(r.left() + r.width() * frac), int(r.center().y()))


def test_editor_screen_edits_with_the_mouse_and_keys(app, settings, media, tmp_path, monkeypatch):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox
    ed = _editor(app, settings)
    tl = ed.timeline
    ed.import_files([media["red"], media["blue"], media["music"], media["green"]])
    assert until(app, lambda: ed.bin.count() == 4)
    p = ed.project
    assert (p.width, p.height, p.fps) == (640, 360, 25)                   # set by the first video
    red = next(m for m in p.media.values() if m.path == media["red"])
    blue = next(m for m in p.media.values() if m.path == media["blue"])
    v1 = p.tracks_of("video")[-1]
    ed.place_media([red.id], None, None)                                  # double-click in the bin: at the playhead
    ed.place_media([blue.id], v1.id, 6)                                   # (a drop at 6 s)
    p = ed.project
    assert len(p.clips) == 4 and ed.undo_b.isEnabled()
    tl.fit()
    pump(app, 0.3)
    # the preview opens in mpv and follows the playhead
    assert until(app, lambda: ed.monitor._prev is not None and ed.monitor.p is not None, 30), ed.monitor.error
    assert abs(ed.monitor._prev.duration - 9) < 0.05
    ed.set_playhead(2.0)
    assert until(app, lambda: ed.monitor._ready and abs(ed.monitor.pos() - 2.0) < 0.1, 10)
    shot(ed, "36_editor")

    # drag blue left by about one second (snapping off), on the screen
    ed.snap_b.click()
    assert not tl.snap
    b = next(c for c in ed.project.clips if c.media == blue.id and ed.project.track(c.track).kind == "video")
    start = _centre(tl, b)
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, start)
    for i in range(1, 11):
        QTest.mouseMove(tl.viewport(), start - QPoint(int(tl.pps * i / 10), 0))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, start - QPoint(int(tl.pps), 0))
    b2 = ed.project.clip(b.id)
    assert 4.8 < b2.start < 5.2
    partner = next(c for c in ed.project.clips if c.link == b2.link and c.id != b2.id)
    assert partner.start == b2.start                                      # its sound came along
    # a move onto red is refused, nothing changes
    n = len(ed.undo_stack)
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, _centre(tl, b2))
    QTest.mouseMove(tl.viewport(), _centre(tl, b2) - QPoint(int(tl.pps * 3), 0))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, _centre(tl, b2) - QPoint(int(tl.pps * 3), 0))
    assert len(ed.undo_stack) == n and ed.project.clip(b.id).start == b2.start
    assert "color" in ed.status.styleSheet()                               # (said why, in red)

    # trim red's end by dragging its right edge half a second left
    r = next(c for c in ed.project.clips if c.media == red.id and ed.project.track(c.track).kind == "video")
    rect = tl.clip_rect(r)
    edge = QPoint(int(rect.right()) - 2, int(rect.center().y()))
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, edge)
    QTest.mouseMove(tl.viewport(), edge - QPoint(int(tl.pps * 0.25), 0))
    QTest.mouseMove(tl.viewport(), edge - QPoint(int(tl.pps * 0.5), 0))
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, edge - QPoint(int(tl.pps * 0.5), 0))
    r2 = ed.project.clip(r.id)
    assert 3.4 < r2.dur < 3.6
    assert all(abs(c.dur - r2.dur) < 1e-6 for c in ed.project.clips if c.link == r2.link)

    # razor: X, then a click cuts red (and its sound) there
    tl.setFocus()
    QTest.keyClick(tl, Qt.Key_X)
    assert tl.tool == "razor"
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, _centre(tl, r2, 0.5))
    assert len(ed.project.clips) == 6
    QTest.keyClick(tl, Qt.Key_S)
    assert tl.tool == "select"

    # Shift+R cuts at the playhead; Ctrl+Z puts it back; Ctrl+Y again
    ed.set_playhead(5.5)
    tl.set_selection(set())
    QTest.keyClick(tl, Qt.Key_R, Qt.ShiftModifier)
    assert len(ed.project.clips) == 8
    QTest.keyClick(tl, Qt.Key_Z, Qt.ControlModifier)
    assert len(ed.project.clips) == 6
    QTest.keyClick(tl, Qt.Key_Y, Qt.ControlModifier)
    assert len(ed.project.clips) == 8
    QTest.keyClick(tl, Qt.Key_Z, Qt.ControlModifier)

    # click selects the clip with its sound; Shift+Del closes the gap it leaves
    first = min((c for c in ed.project.clips if ed.project.track(c.track).kind == "video"), key=lambda c: c.start)
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, _centre(tl, first))
    assert len(tl.selected) == 2 and ed.props.currentIndex() == 1
    length = ed.project.duration()
    QTest.keyClick(tl, Qt.Key_Delete, Qt.ShiftModifier)
    assert ed.project.duration() == pytest.approx(length - first.dur, abs=0.05)
    assert min(c.start for c in ed.project.clips) == 0

    # Ctrl+C / Ctrl+V (the main window's "paste a link" doesn't take it here)
    later = max(ed.project.clips, key=lambda c: c.start)
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, _centre(tl, later))
    QTest.keyClick(tl, Qt.Key_C, Qt.ControlModifier)
    ed.set_playhead(ed.project.duration() + 1)
    QTest.keyClick(tl, Qt.Key_V, Qt.ControlModifier)
    assert len(tl.selected) == 2 and min(ed.project.clip(i).start for i in tl.selected) == pytest.approx(
        ed.playhead, abs=0.05)

    # the clip's volume, from the panel
    ed.c_gain.setValue(-6)
    ed._gain_set()
    assert all(ed.project.clip(i).gain_db == -6 for i in tl.selected if ed.project.track(
        ed.project.clip(i).track).kind == "audio")

    # a box selects; Delete deletes
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(tl.HEADER + 2, tl.RULER + 3))
    assert not tl.selected
    tl_end = QPoint(int(tl.x(1.0)), tl.RULER + tl.VH * 2 + tl.AH)
    QTest.mousePress(tl.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(int(tl.x(0.01)), tl.RULER + 2))
    QTest.mouseMove(tl.viewport(), tl_end)
    QTest.mouseRelease(tl.viewport(), Qt.LeftButton, Qt.NoModifier, tl_end)
    assert tl.selected
    k = len(ed.project.clips)
    QTest.keyClick(tl, Qt.Key_Delete)
    assert len(ed.project.clips) < k

    # the zone, a track hidden and locked from its header
    ed.set_playhead(1.0)
    QTest.keyClick(tl, Qt.Key_I)
    ed.set_playhead(2.0)
    QTest.keyClick(tl, Qt.Key_O)
    assert ed.project.zone == [1.0, 2.0]
    tr, top, th = next(x for x in tl.rows() if x[0].id == v1.id)
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, tl._header_buttons(tr, top, th)["lock"].center())
    assert ed.project.track(v1.id).locked
    QTest.mouseClick(tl.viewport(), Qt.LeftButton, Qt.NoModifier, tl._header_buttons(tr, top, th)["lock"].center())
    assert not ed.project.track(v1.id).locked

    # Ctrl+wheel zooms, the wheel scrolls
    z = tl.pps
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    ev = QWheelEvent(QPointF(400, 80), QPointF(400, 80), QPoint(), QPoint(0, 240), Qt.NoButton,
                     Qt.ControlModifier, Qt.NoScrollPhase, False)
    app.sendEvent(tl.viewport(), ev)
    assert tl.pps > z * 1.3
    shot(ed, "36_editor_edited")

    # save, keep editing, crash … the autosave is offered back
    path = str(tmp_path / "cut.udpvideo")
    monkeypatch.setattr("udp.gui.video_editor.QFileDialog.getSaveFileName", lambda *a, **k: (path, ""))
    assert ed.save_project() and os.path.exists(path) and not ed.dirty
    ed.set_playhead(0)
    ed.apply(lambda q: q.add_track("audio"), "x")
    ed._autosave()
    auto = os.path.join(ve_cache(), "autosave.udpvideo")
    assert os.path.exists(auto)
    ed2 = _editor(app, settings)
    monkeypatch.setattr("udp.gui.video_editor.QMessageBox.question", lambda *a, **k: QMessageBox.Yes)
    ed2.offer_restore()
    assert len(ed2.project.tracks) == len(ed.project.tracks) and ed2.project.path == path and ed2.dirty
    # opening the saved file: Discard the restored changes
    monkeypatch.setattr("udp.gui.video_editor.QMessageBox.question", lambda *a, **k: QMessageBox.Discard)
    ed2.open_project(path)
    assert len(ed2.project.tracks) == len(ed.project.tracks) - 1 and not ed2.dirty
    ed2.monitor.shutdown()
    ed.dirty = False
    assert ed.shutdown()


def ve_cache():
    from udp.gui.video_editor import cache_dir
    return cache_dir()


def test_editor_exports_from_the_screen(app, settings, media, tmp_path):
    ed = _editor(app, settings)
    ed.import_files([media["red"], media["music"]], place=None)
    assert until(app, lambda: ed.bin.count() == 2)
    red = next(m for m in ed.project.media.values() if m.path == media["red"])
    ed.place_media([red.id], None, None)
    from udp.gui.video_editor import ExportDialog
    dlg = ExportDialog(ed)
    dlg.preset.setCurrentIndex(dlg.preset.findData("wav"))
    assert not dlg.size.isEnabled() and not dlg.gpu.isEnabled()
    dlg.preset.setCurrentIndex(dlg.preset.findData("mp4_h264"))
    assert dlg.size.isEnabled()
    o = dlg.options()
    out = str(tmp_path / "film.mp4")
    ed.start_export(out, o)
    assert until(app, lambda: ed.ex_open.isVisible() or "failed" in ed.ex_label.text(), 120), ed.ex_label.text()
    assert "Exported" in ed.ex_label.text() and os.path.getsize(out) > 1000
    shot(ed, "36_editor_exported")
    # a stopped export leaves no half file
    out2 = str(tmp_path / "stopped.mp4")
    ed.start_export(out2, o)
    ed.ex_stop.click()
    assert until(app, lambda: ed.ex_stop.isHidden(), 60)
    assert not os.path.exists(out2) and not os.path.exists(str(tmp_path / "stopped.rendering.mp4"))
    otio_out = str(tmp_path / "film.otio")
    ve.save_otio(ed.project, otio_out)
    assert json.load(open(otio_out))["OTIO_SCHEMA"].startswith("Timeline")
    ed.dirty = False
    assert ed.shutdown()


def test_video_page_in_the_main_window(app, settings, tmp_path, sample_video):
    from udp.converter import ConverterQueue
    from udp.db import Database
    from udp.gui.bridge import Bridge
    from udp.gui.main_window import MainWindow
    from udp.gui.video_editor import VideoPage
    from udp.manager import DownloadManager
    db = Database(tmp_path / "w.db")
    m = DownloadManager(settings, db)
    win = MainWindow(m, ConverterQueue(settings, db), Bridge())
    win.resize(1400, 900)
    win.show()
    win.show_page("video")
    pump(app, 0.3)
    page = win.page("video")
    assert isinstance(page, VideoPage) and page.tabs.currentWidget() is page.quick   # (Phase 85: Quick edit first)
    assert page.tabs.count() == 3 and page.tabs.widget(1) is page.editor_box and page.editor.parent() is page.editor_box
    shot(win, "36_video_page")
    win.open_converter_with([str(sample_video)])                           # (from the player / downloads)
    assert page.tabs.currentWidget() is win.converter_tab and win.converter_tab.files.count() == 1
    win.open_file_in_app(str(sample_video), "edit")                        # (Phase 140: "Edit video…" is Quick edit)
    assert page.tabs.currentWidget() is page.quick and page.quick.files == [str(sample_video)]
    page.show_editor()
    assert page.editor_shown()
    assert win.quit_app()
    m.shutdown()
    pump(app)


def test_missing_files_play_and_export_as_black(media, tmp_path):
    src = shutil.copy(media["red"], tmp_path / "gone.mp4")
    p, red, blue, v1, a, b = _project(media)
    g = p.add_media(str(src))
    p.place(g.id, v1.id, 7)                                                  # 7 … 11 s, after blue
    os.remove(src)
    assert [m.id for m in p.missing()] == [g.id]
    prev = ve.build_preview(p, str(tmp_path / "pv"))
    assert abs(prev.duration - 11) < 0.05 and "gone.mp4" not in open(prev.main).read()
    out = ve.export(p, str(tmp_path / "rest.mp4"), preset="mp4_h264", quality="small")
    d = json.loads(subprocess.run([ve.ffprobe_exe(), "-v", "error", "-print_format", "json", "-show_format", out],
                                  capture_output=True, text=True).stdout)
    assert abs(float(d["format"]["duration"]) - 11) < 0.15
