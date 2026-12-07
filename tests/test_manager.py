import datetime as dt
import os
import time
from pathlib import Path

from udp.db import Database
from udp.manager import DownloadManager
from udp.models import Status

from .conftest import data_for, sha

MB = 1024 * 1024


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def make(settings, tmp_path, **kw):
    db = Database(tmp_path / "t.db")
    return DownloadManager(settings, db, **kw), db


def test_queue_respects_max_parallel_and_completes_all(server, settings, tmp_path):
    settings.max_parallel = 2
    m, _ = make(settings, tmp_path)
    peak = 0
    events = []
    m.subscribe(lambda e, i: events.append(e))
    items = [m.add(f"{server}/q/f{n}.bin?size={2 * MB}&delay=0.005", start_now=False)
             for n in range(5)]
    def done():
        nonlocal peak
        peak = max(peak, m.active_count())
        return all(i.status == Status.COMPLETED.value for i in items)
    assert wait_for(done, 60)
    assert peak <= 2
    for i in items:
        assert sha(Path(i.path).read_bytes()) == sha(data_for(2 * MB))
    assert events.count("completed") == 5
    assert wait_for(lambda: "queue_done" in events, 3)
    m.shutdown()


def test_pause_resume_and_restart_recovery(server, settings, tmp_path):
    m, db = make(settings, tmp_path)
    it = m.add(f"{server}/q/pr.bin?size={6 * MB}&delay=0.01")
    assert wait_for(lambda: it.downloaded > MB)
    m.pause(it.id)
    assert wait_for(lambda: it.status == Status.PAUSED.value)
    got = it.downloaded
    assert 0 < got < 6 * MB
    # "restart the app": new manager from the same DB
    m.shutdown()
    db.close()
    m2, _ = make(settings, tmp_path)
    it2 = m2.get(it.id)
    assert it2.status == Status.PAUSED.value and it2.segments
    m2.start(it2.id)
    assert wait_for(lambda: it2.status == Status.COMPLETED.value, 60)
    assert sha(Path(it2.path).read_bytes()) == sha(data_for(6 * MB))
    m2.shutdown()


def test_running_download_resumes_after_app_close(server, settings, tmp_path):
    m, db = make(settings, tmp_path)
    it = m.add(f"{server}/q/close.bin?size={5 * MB}&delay=0.01")
    assert wait_for(lambda: it.downloaded > MB)
    m.shutdown()           # app closed while downloading
    db.close()
    m2, _ = make(settings, tmp_path)
    it2 = m2.get(it.id)
    assert it2.status in (Status.QUEUED.value, Status.DOWNLOADING.value)   # auto-continues
    assert wait_for(lambda: it2.status == Status.COMPLETED.value, 60)
    assert sha(Path(it2.path).read_bytes()) == sha(data_for(5 * MB))
    m2.shutdown()


def test_remove_deletes_partial_file(server, settings, tmp_path):
    m, _ = make(settings, tmp_path)
    it = m.add(f"{server}/q/rm.bin?size={6 * MB}&delay=0.02")
    assert wait_for(lambda: it.downloaded > 200_000)
    part = it.part_path
    assert os.path.exists(part)
    m.remove(it.id, delete_file=True)
    assert wait_for(lambda: m.get(it.id) is None)
    assert not os.path.exists(part)
    m.shutdown()


def test_failed_then_refresh_link(server, settings, tmp_path):
    m, _ = make(settings, tmp_path)
    it = m.add(f"{server}/status/410")
    assert wait_for(lambda: it.status == Status.FAILED.value)
    assert "expired" in it.error
    m.refresh_link(it.id, f"{server}/q/fresh.bin?size=4000")
    assert wait_for(lambda: it.status == Status.COMPLETED.value)
    m.shutdown()


def test_forced_start_ignores_stopped_queue_and_speed_limit(server, settings, tmp_path):
    m, _ = make(settings, tmp_path)
    m.stop_queue()
    a = m.add(f"{server}/q/a.bin?size=4000", start_now=False)
    time.sleep(1.2)
    assert a.status == Status.QUEUED.value          # queue stopped -> waits
    m.start(a.id)
    assert wait_for(lambda: a.status == Status.COMPLETED.value)
    m.set_speed_limit(200)
    assert m.limiter.rate == 200 * 1024
    m.shutdown()


def test_scheduler_starts_queue(server, settings, tmp_path):
    settings.scheduler.enabled = True
    now = dt.datetime.now()
    settings.scheduler.start_time = now.strftime("%H:%M")
    settings.scheduler.days = [now.weekday()]
    m, _ = make(settings, tmp_path, autostart_loop=False)
    assert not m.queue_running                  # scheduler enabled -> waits
    it = m.add(f"{server}/q/sched.bin?size=3000", start_now=False)
    m._tick()
    assert m.queue_running
    assert wait_for(lambda: it.status in (Status.DOWNLOADING.value, Status.COMPLETED.value), 3)
    m.shutdown()


def test_reorder(settings, tmp_path, server):
    m, _ = make(settings, tmp_path, autostart_loop=False)
    m.stop_queue()
    a = m.add(f"{server}/x/a", start_now=False)
    b = m.add(f"{server}/x/b", start_now=False)
    m.move(b.id, -1)
    assert [i.id for i in m.list_items()] == [b.id, a.id]


def test_speed_rules_by_time_of_day(settings, tmp_path):
    settings.speed_limit_kbps = 0
    settings.speed_rules = [{"start": "09:00", "end": "18:00", "kbps": 500, "days": [0, 1, 2, 3, 4]},
                            {"start": "22:00", "end": "06:00", "kbps": 2000, "days": [0, 1, 2, 3, 4, 5, 6]}]
    m, _ = make(settings, tmp_path, autostart_loop=False)
    mon_noon = dt.datetime(2026, 9, 28, 12, 0)      # Monday
    sat_noon = dt.datetime(2026, 10, 3, 12, 0)      # Saturday
    night = dt.datetime(2026, 10, 3, 2, 30)         # Saturday 02:30 -> Friday-night rule
    assert m.active_speed_rule(mon_noon)["kbps"] == 500
    assert m.active_speed_rule(sat_noon) is None
    assert m.active_speed_rule(night)["kbps"] == 2000
    settings.speed_rules = [{"start": "00:00", "end": "23:59", "kbps": 300}]
    m._tick()
    assert m.limiter.rate == 300 * 1024
    settings.speed_rules = []
    m._tick()
    assert m.limiter.rate == 0
