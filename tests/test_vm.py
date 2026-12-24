"""Boots a real VM, so it needs KVM and the files from setup/fetch.py.

Without them the tests are skipped, unless DINGHY_REQUIRE_VM is set, as in CI's `vm` job: then they run and fail.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from leftovers import leftovers

from demos import vm
from demos.vm import MIB, memory, ready, sleep

pytestmark = pytest.mark.skipif(not ready() and not os.environ.get("DINGHY_REQUIRE_VM"),
                                reason="not ready for VMs: see setup/check.py")


def test_host_pays_for_touched_memory_and_does_not_get_it_back():
    row = memory(sizes=(256,), settle_s=1.5)[0]
    assert row["host_after_boot"] < 128 * MIB
    assert row["host_after_touch"] - row["host_after_boot"] > 25 * MIB
    assert row["guest_free_after_free"] - row["guest_free_after_touch"] > 25 * MIB
    assert row["host_after_free"] >= row["host_after_touch"] - 2 * MIB


def test_a_copy_continues_from_the_snapshot():
    r = sleep(size=256, touch_mib=8, asleep_s=1.0)
    assert r["first_process"] not in (r["process_a"], r["process_b"])
    for name in ("a", "b"):
        assert r["count_before"] <= r[f"count_{name}"] < r["count_before"] + 30
        assert r[f"count_{name}_a_second_later"] > r[f"count_{name}"]
        assert r[f"clock_behind_{name}_ms"] > 900
    assert r["program_random_a"] == r["program_random_b"]
    assert r["kernel_random_a"] != r["kernel_random_b"]


def test_a_vm_leaves_nothing_behind_even_when_its_boot_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(vm, "SCRATCH", tmp_path)
    with vm.workspace() as (work, guest):
        running = vm.boot(work, guest, 128)
        try:
            assert f"process {running.proc.pid}" in leftovers(tmp_path)
        finally:
            running.stop()
        with pytest.raises(RuntimeError, match="memory size"):
            vm.boot(work, guest, 0)
    assert leftovers(tmp_path) == []
