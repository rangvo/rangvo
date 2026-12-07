"""Card 109.1 – a crash report carries only the udp.log lines of the run that ended badly.

Before: every report ended with the last 200 lines of udp.log, so the "ValueError: document closed" errors of
25–26 Nov (fixed on 28 Nov, Phase 106.1: PdfView.doc reads a closed PDF as none) were in every report since and
looked like a live bug.
"""
from __future__ import annotations

import json
import time

import pytest

from udp import crash


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("UDP_DATA_DIR", str(tmp_path))
    yield tmp_path
    crash.clean_exit()


def _stamp(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + ",123"


def _old_and_new_log(started: float) -> str:
    old, new = started - 10 * 86400, started + 60
    return (f"{_stamp(old)} ERROR udp: Unexpected error\n"
            "Traceback (most recent call last):\n"
            '  File "pdf_page.py", line 1271, in refresh\n'
            "ValueError: document closed\n"
            f"{_stamp(old + 5)} INFO udp: started in 4.80 s\n"
            f"{_stamp(started)} INFO udp: started in 5.00 s\n"
            f"{_stamp(new)} ERROR udp: Unexpected error\n"
            "Traceback (most recent call last):\n"
            "RuntimeError: the error of this run\n")


def _report(data, started) -> str:
    (crash.crash_dir() / "running.json").write_text(json.dumps({"pid": 1, "started": started, "version": "2.67.0"}))
    r = crash.check_last_run()
    assert r is not None
    return r.read_text(encoding="utf-8")


def test_old_runs_errors_stay_out_of_the_report(data):
    started = time.time() - 3600
    (data / "udp.log").write_text(_old_and_new_log(started), encoding="utf-8")
    text = _report(data, started)
    assert "the error of this run" in text and "started in 5.00 s" in text
    assert "document closed" not in text and "started in 4.80 s" not in text


def test_a_run_that_wrote_nothing_says_so(data):
    started = time.time() - 3600
    (data / "udp.log").write_text(f"{_stamp(started - 86400)} ERROR udp: old\nValueError: document closed\n",
                                  encoding="utf-8")
    text = _report(data, started)
    assert "nothing was written to udp.log during this run" in text and "document closed" not in text


def test_a_rolled_over_log_still_gives_the_whole_run(data):
    """The log rolls over at 2 MB (main.py): the run's first lines can be in udp.log.1."""
    started = time.time() - 3600
    (data / "udp.log.1").write_text(f"{_stamp(started - 86400)} ERROR udp: old document closed\n"
                                    f"{_stamp(started)} INFO udp: first line of this run\n", encoding="utf-8")
    (data / "udp.log").write_text(f"{_stamp(started + 30)} ERROR udp: later in this run\n", encoding="utf-8")
    text = _report(data, started)
    assert "first line of this run" in text and "later in this run" in text and "old document closed" not in text


def test_a_long_run_keeps_its_last_lines(data):
    started = time.time() - 3600
    body = "".join(f"{_stamp(started + i)} INFO udp: line {i}\n" for i in range(300))
    (data / "udp.log").write_text(body, encoding="utf-8")
    text = _report(data, started)
    assert "line 299" in text and "line 99\n" not in text and "100 earlier line(s) of this run left out" in text


def test_without_a_start_time_the_plain_last_lines(data):
    """A marker without "started" (or a log without times) can't be split by run – the old behaviour."""
    (data / "udp.log").write_text("INFO no time here\n", encoding="utf-8")
    text = _report(data, None)
    assert "INFO no time here" in text
    (data / "udp.log").write_text(_old_and_new_log(time.time()), encoding="utf-8")
    (crash.crash_dir() / "running.json").write_text("{}")
    text = crash.check_last_run().read_text(encoding="utf-8")
    assert "document closed" in text and "the error of this run" in text
