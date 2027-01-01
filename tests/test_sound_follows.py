"""30 Dec 2026 – a speaker switched on while a film plays is heard at once (found by the owner: nothing was heard until he
stopped and played again). With a real sound server where there is one (Linux), else with stand-ins."""
import os
import shutil
import subprocess
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QObject, Signal  # noqa: E402

from tests.test_phase85 import media, qapp_85  # noqa: E402,F401
from udp import mpv_setup  # noqa: E402
from udp.gui import sound_out  # noqa: E402


class _Dev:
    def __init__(self, name):
        self.name = name

    def id(self):
        return self.name.encode()


class _Devices(QObject):
    audioOutputsChanged = Signal()
    audioInputsChanged = Signal()

    def __init__(self):
        super().__init__()
        self.outs, self.ins, self.first = [], [], ""

    def audioOutputs(self):
        return [_Dev(n) for n in self.outs]

    def audioInputs(self):
        return [_Dev(n) for n in self.ins]

    def defaultAudioOutput(self):
        return _Dev(self.first)


class _Player:
    handle, core_shutdown = 1, False

    def __init__(self, ao="null"):
        self.ao, self.asked = ao, 0

    def _get_property(self, name):
        return self.ao if name == "current-ao" else None

    def command(self, what):
        assert what == "ao-reload"
        self.asked += 1


@pytest.fixture
def follower(qapp_85, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sound_out, "SETTLE", 30)
    monkeypatch.setattr(sound_out, "AGAIN", (60, 60, 120))
    monkeypatch.setattr(mpv_setup, "_LIVE", type(mpv_setup._LIVE)())
    dev = _Devices()
    return dev, lambda: sound_out.SoundOut(devices=dev)


def _run(app, s):
    end = time.time() + s
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def test_a_speaker_that_comes_is_used_by_every_player(qapp_85, follower):  # noqa: F811
    dev, make = follower
    a, b, quiet = mpv_setup.track(_Player()), mpv_setup.track(_Player("wasapi")), mpv_setup.track(_Player(), silent=True)
    out, told = make(), []
    out.changed.connect(lambda: told.append(1))
    _run(qapp_85, 0.3)
    assert a.asked == b.asked == 0                                # (no sound card in the PC: nothing is tried)
    dev.outs, dev.first = ["speaker"], "speaker"
    for _ in range(4):
        dev.audioOutputsChanged.emit()                            # (Windows says it several times)
    _run(qapp_85, 0.05)
    a.ao = "wasapi"
    _run(qapp_85, 0.4)
    assert a.asked == b.asked == 1 and told == [1] and quiet.asked == 0
    dev.outs = ["speaker", "camera"]                              # (another device, Windows' choice stays: no gap in the sound)
    dev.audioOutputsChanged.emit()
    _run(qapp_85, 0.2)
    assert a.asked == 1 and told == [1]
    dev.first = "headphones"
    dev.outs.append("headphones")
    dev.audioOutputsChanged.emit()
    _run(qapp_85, 0.2)
    assert a.asked == 2 and told == [1, 1]


def test_one_that_is_not_ready_yet_is_tried_again(qapp_85, follower):  # noqa: F811
    dev, make = follower
    p = mpv_setup.track(_Player())
    out = make()
    dev.outs, dev.first = ["bluetooth"], "bluetooth"
    dev.audioOutputsChanged.emit()
    _run(qapp_85, 0.5)
    assert p.asked >= 3                                           # (still without sound: again and again)
    p.ao = "wasapi"
    n = p.asked
    _run(qapp_85, 0.4)
    assert p.asked == n and out.tries == 0


def test_the_reading_voice_goes_on_with_the_words_not_heard_yet(qapp_85):  # noqa: F811
    from udp.gui.voice_player import VoicePlayer

    class Sink:
        ok = True

        def __init__(self, _parent):
            self.got, self.open, self.held = b"", True, 0

        def free(self):
            return 10 ** 6

        def write(self, d):
            self.got += d
            return len(d)

        def queued(self):
            return self.held

        def pause(self, on):
            self.paused = on

        def close(self):
            self.open = False

    from udp import reading_voice as rv
    v = VoicePlayer(sink_factory=Sink)
    v.sink, v.reading = Sink(None), object()
    v._sent = bytes(range(200)) * 400
    v._written, v._buf = len(v._sent), b"next"
    v.sink.held = 0.5
    old = v.sink
    v.other_card()
    left = rv.RATE // 2 * 2
    assert v.sink is not old and not old.open
    assert v._buf == (bytes(range(200)) * 400)[-left:] + b"next" and v._written == 80000 - left
    v.reading = None


def test_every_player_keeps_its_sound(qapp_85):  # noqa: F811
    import inspect

    from udp.gui import player_page, video_editor
    assert mpv_setup.KEEP_SOUND == {"audio_fallback_to_null": "yes"}
    assert "KEEP_SOUND" in inspect.getsource(player_page.MpvEngine.__init__)
    src = inspect.getsource(video_editor)
    assert src.count("mpv_setup.KEEP_SOUND") == 2 and src.count("sound_out.follow()") == 2


@pytest.mark.skipif(not shutil.which("pulseaudio") or os.name == "nt", reason="needs a sound server that can be switched on")
def test_a_real_film_a_real_speaker(qapp_85, media, tmp_path, monkeypatch):  # noqa: F811
    mod = mpv_setup.load()
    if mod is None:
        pytest.skip("no mpv here")
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PULSE_SERVER", f"unix:{run}/pulse/native")
    monkeypatch.setattr(mpv_setup, "_LIVE", type(mpv_setup._LIVE)())
    monkeypatch.setattr(sound_out, "AGAIN", (300, 300))
    dev = _Devices()
    out = sound_out.SoundOut(devices=dev)
    p = mpv_setup.track(mod.MPV(vo="null", ao="pulse", config=False, ytdl=False, idle="yes", loop="inf", **mpv_setup.KEEP_SOUND))
    server = None
    try:
        p.loadfile(str(next(f for f in (media if isinstance(media, dict) else {}).values()
                            if str(f).endswith("talk.mp4"))) if isinstance(media, dict) else os.path.join(str(media), "talk.mp4"))
        _run(qapp_85, 1.5)
        assert p._get_property("current-ao") == "null" and p._get_property("aid") not in (False, None, "no")
        server = subprocess.Popen(["pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1", "-L", "module-null-sink",
                                   "-L", "module-native-protocol-unix"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        dev.outs, dev.first = ["speaker"], "speaker"
        dev.audioOutputsChanged.emit()                            # (told before the speaker is ready, as Bluetooth does)
        _run(qapp_85, 4)
        assert p._get_property("current-ao") == "pulse", "still silent"
        assert not p._get_property("pause") and out.tries == 0
    finally:
        mpv_setup.stop(p)
        if server is not None:
            server.terminate()
            server.wait(10)


def test_everything_that_plays_or_records_listens(qapp_85, settings, monkeypatch):  # noqa: F811  # noqa: F811
    """Each of them made for real (a wrong connection was found only by the reader's own test)."""
    from udp.gui import player_page, sound_studio, voice_player
    dev = _Devices()
    one = sound_out.SoundOut(devices=dev)
    monkeypatch.setattr(sound_out, "_one", one)
    v = voice_player.VoicePlayer()
    q = player_page.QtEngine(settings)
    from udp.gui.video_editor import EditorTab
    ed = EditorTab(settings)
    d = sound_studio.VoiceOverDialog(ed)
    if not d.dev.count():
        assert not d.rec_b.isEnabled() and "at once" in d.status.text()
    seen = []
    q.audio.setDevice = lambda x: seen.append(x)
    one.changed.emit()
    one.mics.emit()
    assert len(seen) == 1 and v.sink is None
    for w in (d, ed):
        w.close()
