"""Phase 59: exchange with other editors (OpenTimelineIO in and out, Final Cut Pro XML in and out, FCPXML and CMX 3600
EDL in), finding missing files, a copy of a project with all its files, project templates (built-in and your own) and
your saved presets (sound chains, colour looks, title styles, motion) – the model and the screen."""
import json
import os
import subprocess
import time
import xml.etree.ElementTree as ET

import pytest

from udp import vaudio
from udp import vcomp
from udp import vedit as ve
from udp import vexchange as vx
from udp import vtemplates as vt
from udp.tools import ffmpeg_exe

pytestmark = [pytest.mark.skipif(not ffmpeg_exe(), reason="needs FFmpeg"),
              pytest.mark.skipif(not vcomp.available(), reason="needs PyAV")]


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("m59")
    _ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=6", "-f", "lavfi", "-i", "sine=f=440:d=6", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "a.mp4"))
    _ff("-f", "lavfi", "-i", "testsrc=s=640x360:r=25:d=5", "-f", "lavfi", "-i", "sine=f=660:d=5", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "b.mp4"))
    _ff("-f", "lavfi", "-i", "sine=f=220:d=8", str(d / "music.wav"))
    (d / "look.cube").write_text("LUT_3D_SIZE 2\n0 0 0\n1 0 0\n0 1 0\n1 1 0\n0 0 1\n1 0 1\n0 1 1\n1 1 1\n")
    return {k: str(d / f) for k, f in (("a", "a.mp4"), ("b", "b.mp4"), ("music", "music.wav"),
                                       ("lut", "look.cube"))} | {"dir": str(d)}


@pytest.fixture(autouse=True)
def base(tmp_path):
    old = vt.BASE
    vt.BASE = str(tmp_path / "vtbase")
    yield
    vt.BASE = old


def _rich(media):
    """A project with a bit of everything."""
    p = ve.Project.new()
    p.width, p.height, p.fps = 640, 360, 25.0
    ma, mb, mm = (p.add_media(media[k]) for k in ("a", "b", "music"))
    v1, v2 = p.tracks_of("video")[-1], p.tracks_of("video")[0]
    a = p.place(ma.id, v1.id, 0.0, inp=1.0, dur=3.0)
    b = p.place(mb.id, v1.id, 3.0, inp=0.5, dur=2.0)
    p.set_transition([b[0]], {"type": "wipe", "dur": 1.0, "dir": "up"})
    p.set_props([b[0]], {"scale": 0.8, "x": 0.1})
    p.set_grade([a[0]], {"saturation": 0.4, "lut": media["lut"]})
    p.set_speed([a[0]], speed=0.5)
    a2 = p.tracks_of("audio")[1]
    mu = p.place(mm.id, a2.id, 0.0, dur=8.0)[0]
    p.set_vol_key(mu, 2.0, -12.0)
    p.set_afx([mu], vaudio.preset("under"))
    p.set_track_sound(a2.id, volume_db=-4, pan=0.2, fx=[{"type": "comp"}])
    p.set_master(volume_db=-1, fx=vaudio.preset("master"))
    p.add_generated("title", {"text": "Hello"}, v2.id, 1.0, 2.0)
    return p


def _shape(p):
    """The timeline without ids: what is where, with every setting."""
    out = []
    for c in p.clips:
        d = {k: v for k, v in c.__dict__.items() if k not in ("id", "media", "track", "link")}
        d["file"] = os.path.basename(p.media_of(c).path) if not p.media_of(c).generated else p.media_of(c).kind
        d["track"] = p.track(c.track).name
        d["linked"] = bool(c.link)
        out.append(json.dumps(d, sort_keys=True, default=str))
    return sorted(out)


# ------------------------------------------------------------------ OpenTimelineIO
def test_otio_out_and_back_in_keeps_everything(media, tmp_path):
    p = _rich(media)
    path = ve.save_otio(p, str(tmp_path / "t.otio"))
    q, notes = vx.import_otio(path)
    assert notes == []
    assert _shape(q) == _shape(p)
    assert (q.width, q.height, q.fps) == (640, 360, 25.0)
    assert q.master_db == -1 and q.master_fx == p.master_fx
    a2 = q.tracks_of("audio")[1]
    assert a2.volume_db == -4 and a2.pan == 0.2 and a2.fx[0]["type"] == "comp"
    assert [t.name for t in q.tracks] == [t.name for t in p.tracks]


def test_otio_from_another_editor(media, tmp_path):
    url = "file:///" + media["a"].replace("\\", "/").lstrip("/")

    def rt(v, rate=25):
        return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": v}

    def rng(s, d):
        return {"OTIO_SCHEMA": "TimeRange.1", "start_time": rt(s), "duration": rt(d)}

    clip = {"OTIO_SCHEMA": "Clip.1", "name": "a", "source_range": rng(25, 50),
            "media_reference": {"OTIO_SCHEMA": "ExternalReference.1", "target_url": url,
                                "available_range": rng(0, 150)},
            "effects": [{"OTIO_SCHEMA": "LinearTimeWarp.1", "time_scalar": 2.0},
                        {"OTIO_SCHEMA": "Effect.1", "effect_name": "Gaussian Blur"}]}
    gone = {"OTIO_SCHEMA": "Clip.1", "name": "lost.mov", "source_range": rng(0, 25),
            "media_reference": {"OTIO_SCHEMA": "ExternalReference.1", "target_url": "file:///nowhere/lost.mov"}}
    tl = {"OTIO_SCHEMA": "Timeline.1", "name": "R", "tracks": {"OTIO_SCHEMA": "Stack.1", "children": [
        {"OTIO_SCHEMA": "Track.1", "kind": "Video", "name": "Video 1", "children": [
            {"OTIO_SCHEMA": "Gap.1", "source_range": rng(0, 25)}, clip,
            {"OTIO_SCHEMA": "Transition.1", "in_offset": rt(5), "out_offset": rt(5)}, gone,
            {"OTIO_SCHEMA": "Stack.1", "source_range": rng(0, 10), "children": []}]},
        {"OTIO_SCHEMA": "Track.1", "kind": "Audio", "name": "Audio 1", "children": [
            {"OTIO_SCHEMA": "Gap.1", "source_range": rng(0, 25)}, dict(clip, effects=[])]}]}}
    path = tmp_path / "r.otio"
    path.write_text(json.dumps(tl))
    p, notes = vx.import_otio(str(path))
    vids = sorted((c for c in p.clips if p.track(c.track).kind == "video"), key=lambda c: c.start)
    assert [(c.start, c.inp, c.dur) for c in vids] == [(1.0, 1.0, 2.0), (3.0, 0.0, 1.0)]
    assert vids[0].speed == 2.0 and vids[1].trans["type"] == "dissolve" and vids[1].trans["dur"] == 0.4
    assert any("Gaussian Blur" in n for n in notes) and any("nested" in n for n in notes)
    assert any("lost.mov" in n for n in notes) and [os.path.basename(m.path) for m in p.missing()] == ["lost.mov"]
    snd = next(c for c in p.clips if p.track(c.track).kind == "audio")
    assert snd.link and snd.link == vids[0].link                      # (same file, place and length: linked)
    assert p.tracks_of("video")[0].name == "Video 1"
    assert vx.url_to_path("file://localhost/C%3a/My%20Videos/x.mp4").replace("\\", "/") in (
        "C:/My Videos/x.mp4", "C:/My Videos/x.mp4".replace("/", os.sep))


# ------------------------------------------------------------------ Final Cut Pro XML
def test_final_cut_xml_out_and_in(media, tmp_path):
    p = _rich(media)
    out = str(tmp_path / "t.xml")
    notes = vx.export_xmeml(p, out, "My film")
    assert any("Titles" in n for n in notes) and any("cross dissolves" in n for n in notes)
    root = ET.parse(out).getroot()
    assert root.tag == "xmeml" and root.find("sequence/name").text == "My film"
    items = root.findall(".//clipitem")
    assert len(items) == 5                                            # (the title stays here)
    paths = {x.text for x in root.iter("pathurl")}
    assert len(paths) == 3 and all(u.startswith("file://localhost/") for u in paths)
    assert any(x.find("link") is not None for x in items)
    assert root.find(".//transitionitem/effect/name").text == "Cross Dissolve"
    q, notes2 = vx.import_xmeml(out)
    assert notes2 == []
    def where(pp):
        return sorted((pp.track(c.track).kind, round(c.start, 2), round(c.dur, 2), round(c.speed, 2),
                       os.path.basename(pp.media_of(c).path)) for c in pp.clips if not pp.media_of(c).generated)
    assert where(q) == where(p)
    mus = next(c for c in q.clips if q.media_of(c).path == media["music"])
    assert mus.gain_db == 0.0
    b_v = next(c for c in q.clips if q.media_of(c).path == media["b"] and q.track(c.track).kind == "video")
    assert b_v.trans["type"] == "dissolve" and b_v.link


def test_a_premiere_xml(media, tmp_path):
    url = vx.path_to_url(media["b"])
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4"><sequence id="s1"><name>Seq</name><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
<media><video><format><samplecharacteristics><width>1280</width><height>720</height></samplecharacteristics></format>
<track>
 <clipitem id="c1"><name>b</name><rate><timebase>30</timebase><ntsc>TRUE</ntsc></rate>
  <start>0</start><end>-1</end><in>0</in><out>75</out>
  <file id="f1"><name>b.mp4</name><pathurl>{url}</pathurl><duration>150</duration></file>
  <link><linkclipref>c1</linkclipref></link><link><linkclipref>c3</linkclipref></link></clipitem>
 <transitionitem><start>45</start><end>75</end><alignment>center</alignment><effect><name>Dip to Black</name></effect></transitionitem>
 <clipitem id="c2"><name>b</name><start>-1</start><end>120</end><in>15</in><out>90</out><file id="f1"/>
  <filter><effect><name>Time Remap</name><effectid>timeremap</effectid>
   <parameter><parameterid>speed</parameterid><value>50</value></parameter></effect></filter>
  <filter><effect><name>Basic Motion</name><effectid>basic</effectid></effect></filter></clipitem>
</track></video>
<audio><track><clipitem id="c3"><name>b</name><start>0</start><end>60</end><in>0</in><out>60</out><file id="f1"/>
 <filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><parameter><value>0.5</value></parameter>
 </effect></filter><link><linkclipref>c1</linkclipref></link><link><linkclipref>c3</linkclipref></link></clipitem>
</track></audio></media></sequence></xmeml>"""
    path = tmp_path / "prem.xml"
    path.write_text(xml)
    p, notes = vx.import_timeline(str(path))
    assert abs(p.fps - 29.97) < 0.01 and (p.width, p.height) == (1280, 720)
    v = sorted((c for c in p.clips if p.track(c.track).kind == "video"), key=lambda c: c.start)
    fps = 30000 / 1001
    assert abs(v[0].dur - 60 / fps) < 0.04 and abs(v[1].start - 60 / fps) < 0.04       # (cut at the middle)
    assert v[1].trans["type"] == "dip_black" and abs(v[1].trans["dur"] - 30 / fps) < 0.04
    assert v[1].speed == 0.5 and abs(v[1].inp - 30 / fps) < 0.04
    a = next(c for c in p.clips if p.track(c.track).kind == "audio")
    assert abs(a.gain_db - (-6.02)) < 0.05 and a.link == v[0].link
    assert any("motion" in n.lower() for n in notes)
    with pytest.raises(vx.ExchangeError):
        bad = tmp_path / "bad.xml"
        bad.write_text("<html></html>")
        vx.import_timeline(str(bad))


# ------------------------------------------------------------------ FCPXML and EDL
def test_fcpxml(media, tmp_path):
    fx = f"""<?xml version="1.0"?><fcpxml version="1.9"><resources>
<format id="r1" frameDuration="1/25s" width="640" height="360"/>
<asset id="r2" name="a" start="0s" duration="6s" hasVideo="1" hasAudio="1"><media-rep kind="original-media"
 src="{vx.path_to_url(media['a'])}"/></asset>
<asset id="r3" name="b" start="0s" duration="5s" hasVideo="1" hasAudio="1" src="{vx.path_to_url(media['b'])}"/>
<asset id="r4" name="m" start="0s" duration="8s" hasVideo="0" hasAudio="1" src="{vx.path_to_url(media['music'])}"/>
</resources><library><event><project name="P"><sequence format="r1" duration="5s"><spine>
<asset-clip ref="r2" offset="0s" start="1s" duration="3s" name="a">
 <asset-clip ref="r3" lane="1" offset="2s" start="0s" duration="1s" name="b"/>
 <asset-clip ref="r4" lane="-1" offset="1s" start="0s" duration="4s" name="m"><adjust-volume amount="-9dB"/></asset-clip>
 <title ref="x" lane="2" offset="1s" duration="2s" name="T"><text><text-style>Hi there</text-style></text></title>
</asset-clip>
<transition offset="2.5s" duration="1s" name="Cross Dissolve"/>
<asset-clip ref="r3" offset="3s" start="1/2s" duration="2s" name="b"><timeMap/></asset-clip>
</spine></sequence></project></event></library></fcpxml>"""
    path = tmp_path / "t.fcpxml"
    path.write_text(fx)
    p, notes = vx.import_timeline(str(path))
    got = sorted((p.track(c.track).name, c.start, c.inp, c.dur, os.path.basename(p.media_of(c).path)
                  if not p.media_of(c).generated else "title") for c in p.clips)
    assert got == [("A1", 0.0, 1.0, 3.0, "a.mp4"), ("A1", 3.0, 0.5, 2.0, "b.mp4"), ("A2", 0.0, 0.0, 4.0, "music.wav"),
                   ("A3", 1.0, 0.0, 1.0, "b.mp4"),                   # (the connected clip's own sound)
                   ("V1", 0.0, 1.0, 3.0, "a.mp4"), ("V1", 3.0, 0.5, 2.0, "b.mp4"), ("V2", 1.0, 0.0, 1.0, "b.mp4"),
                   ("V3", 0.0, 0.0, 2.0, "title")]
    mus = next(c for c in p.clips if p.media_of(c).path == media["music"])
    assert mus.gain_db == -9.0
    title = next(c for c in p.clips if p.media_of(c).generated)
    assert title.gen["text"] == "Hi there"
    assert any("time maps" in n for n in notes)


def test_edl(media, tmp_path):
    edl = tmp_path / "cut.edl"
    edl.write_text("""TITLE: cut
FCM: NON-DROP FRAME

001  AX       AA/V  C        00:00:01:00 00:00:04:00 01:00:00:00 01:00:03:00
* FROM CLIP NAME: a.mp4
002  AX       V     D    025 00:00:00:12 00:00:02:12 01:00:03:00 01:00:05:00
* FROM CLIP NAME: b.mp4
003  BL       V     C        00:00:00:00 00:00:01:00 01:00:05:00 01:00:06:00
004  AX       A2    C        00:00:00:00 00:00:02:00 01:00:00:00 01:00:02:00
* FROM CLIP NAME: nothere.wav
""")
    p, notes = vx.import_edl(str(edl), folders=[media["dir"]])
    assert p.fps == 25.0
    got = sorted((p.track(c.track).name, c.start, c.inp, c.dur, os.path.basename(p.media_of(c).path))
                 for c in p.clips)
    assert got == [("A1", 0.0, 1.0, 3.0, "a.mp4"), ("A2", 0.0, 0.0, 2.0, "nothere.wav"),
                   ("V1", 0.0, 1.0, 3.0, "a.mp4"), ("V1", 3.0, 0.48, 2.0, "b.mp4")]
    b = next(c for c in p.clips if p.media_of(c).path == media["b"])
    assert b.trans["type"] == "dissolve" and b.trans["dur"] == 1.0
    assert any("nothere.wav" in n for n in notes)
    assert vx._tc("00:01:00;02", 30000 / 1001) == pytest.approx(1800 / (30000 / 1001))   # (drop-frame)
    with pytest.raises(vx.ExchangeError):
        bad = tmp_path / "x.edl"
        bad.write_text("hello")
        vx.import_edl(str(bad))


# ------------------------------------------------------------------ missing files, packing
def test_a_copy_with_its_files_and_finding_moved_ones(media, tmp_path):
    p = _rich(media)
    path, notes = vx.archive(p, str(tmp_path / "pack"), "My film")
    assert notes == [] and os.path.basename(path) == "My film.udpvideo"
    assert sorted(os.listdir(tmp_path / "pack" / "Media")) == ["a.mp4", "b.mp4", "music.wav"]
    assert os.listdir(tmp_path / "pack" / "LUTs") == ["look.cube"]
    q = ve.load(path)
    assert not q.missing() and all(m.path.startswith(str(tmp_path / "pack")) for m in q.media.values()
                                   if not m.generated)
    lut = next(c.grade["lut"] for c in q.clips if c.grade.get("lut"))
    assert lut.startswith(str(tmp_path / "pack" / "LUTs"))
    # the folder moved to another PC: it opens from its new place (paths kept relative)
    moved = tmp_path / "elsewhere"
    os.rename(tmp_path / "pack", moved)
    r = ve.load(str(moved / "My film.udpvideo"))
    assert not r.missing()
    # a file moved away: found again by its name in a folder below
    os.makedirs(moved / "deep" / "er")
    os.rename(moved / "Media" / "b.mp4", moved / "deep" / "er" / "b.mp4")
    r = ve.load(str(moved / "My film.udpvideo"))
    assert [os.path.basename(m.path) for m in r.missing()] == ["b.mp4"]
    found = vx.find_missing(r, str(moved))
    assert list(found.values()) == [str(moved / "deep" / "er" / "b.mp4")]
    assert vx.relink(r, found) == 1 and not r.missing()
    # stopping leaves nothing half copied
    import threading
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        vx.archive(p, str(tmp_path / "stopped"), "x", None, stop)
    left = [f for _r, _d, fs in os.walk(tmp_path / "stopped") for f in fs]
    assert not any(f.endswith(".part") for f in left)


# ------------------------------------------------------------------ templates and presets
def test_templates(media, tmp_path):
    for key in vt.BUILTIN:
        p = vt.builtin(key)
        assert ve.Project.from_dict(p.to_dict()).to_dict() == p.to_dict()
        assert p.tracks_of("video") and p.tracks_of("audio") and p.profile_set
    s = vt.builtin("shorts")
    assert (s.width, s.height) == (1080, 1920) and s.subtitles_track() is not None
    assert vt.builtin("intro").clips and vt.builtin("podcast").tracks_of("audio")[0].fx
    p = _rich(media)
    path = vt.save_template(p, "My channel", keep_clips=False)
    assert vt.list_templates() == [("My channel", path)]
    t = vt.load_template(path)
    assert not t.clips and t.path == "" and t.master_fx == p.master_fx and (t.width, t.height) == (640, 360)
    vt.save_template(p, "With clips")
    assert len(vt.load_template(vt.list_templates()[1][1]).clips) == len(p.clips)
    vt.delete_template(path)
    assert [n for n, _p in vt.list_templates()] == ["With clips"]
    with pytest.raises(ValueError):
        vt.save_template(p, "   ")


def test_presets(tmp_path):
    vt.save_preset("sound", "My voice", [{"type": "eq", "hp": 90}, {"type": "bogus"}])
    vt.save_preset("colour", "Warm-ish", {"temperature": 3.0, "lift": [0, 0.1, 0, 0], "bad": 1})
    vt.save_preset("title", "Yellow", {"kind": "title", "look": {"color": "#ffff00", "text": "no", "size": 0.1}})
    vt.save_preset("motion", "Corner", {"fit": "fill", "props": {"scale": 0.5, "nope": 1},
                                        "keys": {"x": [[0.0, 0.1, "smooth"], [1.0, 0.3, "weird"]]}})
    d = vt.load_presets()
    assert [e["type"] for e in d["sound"]["My voice"]] == ["eq"]
    assert d["colour"]["Warm-ish"] == {"temperature": 1.0, "lift": [0.0, 0.1, 0.0, 0.0]}
    assert d["title"]["Yellow"] == {"kind": "title", "look": {"color": "#ffff00", "size": 0.1}}
    assert d["motion"]["Corner"]["keys"]["x"][1][2] == "linear" and "nope" not in d["motion"]["Corner"]["props"]
    out = str(tmp_path / "share.json")
    assert vt.export_presets(out) == 4
    vt.delete_preset("sound", "My voice")
    assert "My voice" not in vt.load_presets()["sound"]
    assert vt.import_presets(out) == 4 and "My voice" in vt.load_presets()["sound"]
    (tmp_path / "junk.json").write_text('{"x": 1}')
    with pytest.raises(ValueError):
        vt.import_presets(str(tmp_path / "junk.json"))
    with open(vt.presets_file(), "w") as f:
        f.write("{broken")
    assert vt.load_presets() == {k: {} for k in vt.KINDS}


# ------------------------------------------------------------------ the screen
@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from udp.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _pump(app, secs=0.2):
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _until(app, cond, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        _pump(app, 0.05)
    return cond()


@pytest.fixture()
def editor(qapp, settings, monkeypatch):
    monkeypatch.setenv("UDP_NO_DIALOGS", "1")
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    ed.resize(1400, 900)
    ed.show()
    _pump(qapp, 0.2)
    yield ed
    ed._autosave_timer.stop()
    ed._preview_timer.stop()
    ed._clear_autosave()
    ed.dirty = False
    ed.monitor.shutdown()
    ed.close()
    ed.deleteLater()


def test_the_screen(qapp, editor, media, tmp_path):
    from udp.gui.video_editor import cache_dir
    ed = editor
    assert vt.BASE == cache_dir()
    labels = [a.text() for a in ed.new_b.menu().actions()]
    assert "Empty project" in labels and vt.BUILTIN["shorts"][0] in labels
    assert ed.otio_b.text() == "Exchange"
    ex = [a.text() for a in ed.otio_b.menu().actions() if a.text()]
    assert any("Import a timeline" in t for t in ex) and any("Final Cut Pro XML" in t for t in ex)
    # a new project from a template, and this one saved as yours
    assert ed.new_from_template(builtin="shorts")
    assert (ed.project.width, ed.project.height) == (1080, 1920) and ed.project.subtitles_track() is not None
    ed.apply(lambda p: p.place(p.add_media(media["a"]).id, p.tracks_of("video")[-1].id, 0.0), "a")
    path = ed.save_template("Vertical vlog", keep_clips=False)
    assert os.path.exists(path) and ("Vertical vlog", path) in vt.list_templates()
    ed.dirty = False
    assert ed.new_from_template(path=path) and not ed.project.clips and ed.project.height == 1920
    # a timeline from Premiere / Resolve
    p = _rich(media)
    xml = str(tmp_path / "in.xml")
    vx.export_xmeml(p, xml)
    ed.dirty = False
    assert ed.import_timeline(xml)
    assert _until(qapp, lambda: len(ed.project.clips) == 5, 30)
    assert ed.dirty and "Imported in.xml" in ed.status.text()
    out = ed.export_xml(str(tmp_path / "out.xml"))
    assert out and ET.parse(out).getroot().tag == "xmeml"
    # a copy with all its files
    assert ed.archive_project(str(tmp_path / "packed"))
    assert _until(qapp, lambda: getattr(ed, "_archive_out", None), 30)
    assert os.path.exists(ed._archive_out) and len(os.listdir(tmp_path / "packed" / "Media")) == 3
    # missing files found again
    ed.dirty = False
    ed.open_project(ed._archive_out)
    os.makedirs(tmp_path / "packed" / "moved")
    os.rename(tmp_path / "packed" / "Media" / "a.mp4", tmp_path / "packed" / "moved" / "a.mp4")
    ed.apply(lambda q: None, "x")
    assert ed.project.missing()
    assert ed.find_missing(str(tmp_path / "packed")) == 1
    assert _until(qapp, lambda: not ed.project.missing(), 30) and "Found 1 of 1" in ed.status.text()
    # presets in the boxes: colour, motion, title, sound
    v = next(c for c in ed.project.clips if ed.project.track(c.track).kind == "video" and
             not ed.project.media_of(c).generated)
    ed.timeline.set_selection({v.id})
    _pump(qapp, 0.1)
    ed.apply(lambda q: q.set_grade([v.id], {"saturation": 0.2, "temperature": 0.3}), "g")
    assert ed.save_colour_preset("Cold") == "Cold"
    ed.apply(lambda q: q.set_grade([v.id], None), "reset")
    ed.apply_colour_preset("Cold", vt.load_presets()["colour"]["Cold"])
    assert ed.project.clip(v.id).grade.get("saturation") == 0.2
    ed.apply(lambda q: q.set_props([v.id], {"scale": 0.5}), "m")
    assert ed.save_motion_preset("Half") == "Half"
    ed.apply(lambda q: q.reset_motion([v.id]), "r")
    ed.apply_motion_preset("Half", vt.load_presets()["motion"]["Half"])
    assert _until(qapp, lambda: ed.project.clip(v.id).props.get("scale") == 0.5, 5)
    ed.apply(lambda q: q.add_generated("title", {"text": "Hello"}, None, 0.0, 2.0), "title")
    tid = next(c.id for c in ed.project.clips if ed.project.media_of(c).generated)
    ed.timeline.set_selection({tid})
    ed.apply(lambda q: q.set_gen([tid], {"color": "#00ff00"}), "t")
    assert ed.save_title_preset("Green") == "Green"
    ed.apply(lambda q: q.set_gen([tid], {"color": "#ffffff"}), "t2")
    ed.apply_title_preset("Green", vt.load_presets()["title"]["Green"])
    assert ed.project.clip(tid).gen["color"] == "#00ff00" and ed.project.clip(tid).gen.get("text") == "Hello"
    snd = next(c for c in ed.project.clips if ed.project.media_of(c).path.endswith("music.wav"))
    ed.timeline.set_selection({snd.id})
    _pump(qapp, 0.1)
    assert ed.save_sound_preset(ed.a_rack, "Empty") == ""            # (nothing to save yet)
    ed.a_rack.add_preset("under")
    assert ed.save_sound_preset(ed.a_rack, "Music bed") == "Music bed"
    ed.a_rack._fill_mine()
    assert "Music bed" in [a.text() for a in ed.a_rack.mine.actions()]
    n = len(ed.a_rack.fx)
    ed.a_rack.add_chain(vt.load_presets()["sound"]["Music bed"])
    assert len(ed.a_rack.fx) == 2 * n
    # presets out and in
    assert ed.export_presets(str(tmp_path / "p.json")) == 4
    assert ed.import_presets(str(tmp_path / "p.json")) == 4
    d = os.environ.get("UDP_SHOTS")
    if d:
        os.makedirs(d, exist_ok=True)
        ed.grab().save(os.path.join(d, "59_editor.png"))
