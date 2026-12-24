"""dinghy/report.py: its arithmetic on SYNTHETIC rows (round numbers, chosen by hand), and one small run on real VMs.

The real run is skipped without KVM, unless DINGHY_REQUIRE_VM is set. No test checks a speed.
"""
import json
import os
import signal
import tempfile
from pathlib import Path

import pytest
from leftovers import leftovers

from dinghy import report
from dinghy.report import AWAKE, CONDITIONS, EVICTED, KEPT, MIB, summary
from dinghy.vm import ready

SCRATCH = Path(__file__).resolve().parents[1] / ".scratch"


def synthetic(n, condition, request_ms, anon=100, file=0, cached=0, asleep=0, **more):
    """Not a measurement. Memory in MiB."""
    row = {"round": n, "condition": condition, "request_ms": request_ms, "before_rss": (anon + file) * MIB,
           "before_anon": anon * MIB, "before_file": file * MIB, "before_swap": 0, "before_cached": cached * MIB,
           "cached_before_request": asleep * MIB}
    return row | ({} if condition == AWAKE else {"wake_ms": 7.0, "save_ms": 300.0, "cached_after_save": asleep * MIB}) | more


def synthetic_rows():
    rows = []
    for n, ms in ((1, 9999.0), (2, 1.0), (3, 2.0), (4, 6.0)):
        rows += [synthetic(n, AWAKE, ms),
                 synthetic(n, KEPT, ms + 10, anon=60, file=30, cached=400, asleep=500),
                 synthetic(n, EVICTED, ms + 50, anon=60, file=30, cached=40)]
    return rows


def line(text, start):
    return next(x for x in text.splitlines() if x.startswith(start))


def test_file_backed_pages_are_not_counted_twice():
    assert report.before_total(synthetic(2, KEPT, 1.0, anon=60, file=30, cached=400)) == 460 * MIB


def test_summary_gives_median_slowest_and_count_without_round_1():
    text = summary(synthetic_rows(), 4, 50)
    assert "12 planned, 12 made, none failed" in text
    assert "held 100 MiB" in line(text, "- **awake**")
    assert "median 2.0 ms, slowest 6.0 ms, 3 requests" in line(text, "- **awake**")
    assert "| asleep, evicted | 3 | 52.0 (51.0 to 56.0) | 7.0 (7.0 to 7.0) | 300.0" in text
    assert "9999.0" in line(text, "| awake (round 1) | 1 |")
    assert text.count("9999.0") == 3  # median, fastest and slowest of that one row


def test_summary_says_when_sleeping_holds_more_memory_than_staying_awake():
    text = summary(synthetic_rows(), 4, 50)
    assert "held 500 MiB, 400 MiB MORE than" in line(text, "- **asleep, cache kept**")
    assert "the median is 10.0 ms longer" in line(text, "- **asleep, cache kept**")
    assert "held 0 MiB, 100 MiB less than" in line(text, "- **asleep, evicted**")
    assert "slept: -40.0 (-40.0 to -40.0)" in line(text, "- asleep, cache kept: given back")
    assert "slept: 100.0 (100.0 to 100.0)" in line(text, "- asleep, evicted: given back")


def test_summary_shows_failed_rounds_failed_evictions_and_swap():
    rows = synthetic_rows()
    rows[-1] = {"round": 4, "condition": EVICTED, "error": "RuntimeError: synthetic\nfailure"}
    rows[5]["cached_before_request"] = 9 * MIB
    rows[4]["before_swap"] = 3 * MIB
    text = summary(rows, 4, 50)
    assert "12 planned, 12 made, **1 FAILED**" in text
    assert "- round 4, asleep, evicted: RuntimeError: synthetic failure" in text
    assert "| asleep, evicted | 2 |" in text
    assert "2 of 3 evicted rounds had under 1 MiB" in text
    assert "WARNING: up to 3.0 MiB of a VM was in swap" in text


def test_summary_survives_a_condition_with_no_good_rounds():
    rows = [{"round": n, "condition": c, "error": "synthetic"} for n in (1, 2) for c in CONDITIONS]
    text = summary(rows, 2, 50)
    assert "6 planned, 6 made, **6 FAILED**" in text
    assert text.count("no answer") == 3


def test_a_folder_in_ram_is_refused():
    with pytest.raises(RuntimeError, match="which is RAM"):
        report.filesystem(Path("/dev/shm"))


@pytest.mark.skipif(not ready() and not os.environ.get("DINGHY_REQUIRE_VM"),
                    reason="not ready for VMs: see setup/check.py")
def test_a_real_run_measures_every_condition_and_records_a_vm_that_dies(monkeypatch):
    real_visit, saved = report.visit, []

    def visit(folder, condition, *rest):
        if condition == KEPT and len(saved) >= 3:  # round 2: its VM dies just before
            os.kill(json.loads(report.ask(folder, "status")[0])["pid"], signal.SIGKILL)
        return real_visit(folder, condition, *rest)

    monkeypatch.setattr(report, "visit", visit)
    SCRATCH.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="test-report-", dir=SCRATCH) as parent:
        rows = report.measure(Path(parent) / "work", rounds=2, mem_mib=128, touch_mib=8, asleep_s=0.1, save=saved.append)
        assert leftovers(Path(parent)) == []
    assert rows == saved
    assert sorted((r["round"], r["condition"]) for r in rows) == sorted((n, c) for n in (1, 2) for c in CONDITIONS)
    assert [(r["round"], r["condition"]) for r in rows if "error" in r] == [(2, KEPT)]
    for row in (r for r in rows if "error" not in r):
        assert row["before_anon"] > 8 * MIB
        assert row["request_ms"] > 0
        assert ("wake_ms" in row) == ("save_ms" in row) == (row["condition"] != AWAKE)
        if row["condition"] != KEPT:
            assert row["cached_before_request"] < MIB
    assert "6 planned, 6 made, **1 FAILED**" in summary(rows, 2, 8)
