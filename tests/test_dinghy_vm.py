"""dinghy/vm.py against real VMs: the "done when" lists of issues 4 and 5, apart from SIGTERM (the server's tests).

Needs KVM and the files from setup/fetch.py. Without them the tests are skipped, unless DINGHY_REQUIRE_VM is set.
DINGHY_ROUNDS sets how often the repeated checks repeat: a few by default, 100 for the real check.
"""
import copy
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from leftovers import leftovers

from dinghy.vm import (
    LINE_LIMIT,
    MIB,
    VM,
    Lost,
    NotDelivered,
    SaveFailed,
    Unanswered,
    VMError,
    WakeFailed,
    build_guest,
    claim,
    ready,
)

pytestmark = pytest.mark.skipif(not ready() and not os.environ.get("DINGHY_REQUIRE_VM"),
                                reason="not ready for VMs: see setup/check.py")

REPO = Path(__file__).resolve().parents[1]
ROUNDS = int(os.environ.get("DINGHY_ROUNDS", "3"))
MEM = 128  # enough for the tiny guest, and it keeps snapshots small


@pytest.fixture(scope="module")
def work():
    # Under .scratch, which is on disk. tmp_path is in /tmp, which is RAM: snapshots there would use up memory.
    (REPO / ".scratch").mkdir(exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="test-vm-", dir=REPO / ".scratch"))
    yield path
    shutil.rmtree(path)


@pytest.fixture(scope="module")
def guest(work):
    return build_guest(work)


@pytest.fixture
def run(work):
    with claim(work / "run") as folder:
        yield folder
    assert leftovers(work / "run") == []


@pytest.fixture
def machine(run, guest):
    vm = VM.boot(run, guest, MEM)
    yield vm
    vm.remove()


def alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()  # a zombie still has its entry


def cached(path: Path) -> int:
    """Bytes of the file that are in the host's page cache."""
    out = subprocess.run(["fincore", "--bytes", "--raw", "--noheadings", "-o", "RES", path],
                         capture_output=True, text=True, check=True).stdout
    return int(out)


# Step 1: start, ask, remove


def test_rounds_of_start_request_remove_leave_nothing(run, guest):
    for i in range(ROUNDS):
        vm = VM.boot(run, guest, MEM)
        pid = vm.pid
        assert vm.ask(f"add {i}") == str(i), i
        vm.remove()
        vm.remove()  # safe to repeat
        assert (vm.state, vm.pid) == ("removed", None)
        assert not alive(pid)
        assert leftovers(run) == [], i


def test_a_failed_boot_leaves_nothing_but_says_why(run, guest, work):
    with pytest.raises(VMError, match="(?i)memory"):
        VM.boot(run, guest, 0)
    broken = work / "broken.cpio"
    broken.write_bytes(b"not a filesystem")
    with pytest.raises(VMError, match="Kernel panic"):  # the guest's own words, from the console
        VM.boot(run, broken, MEM)
    assert leftovers(run) == []


def test_socket_paths_over_107_bytes_work(work, guest):
    folder = work / ("long-" + "x" * 120)
    with claim(folder):
        vm = VM.boot(folder, guest, MEM)
        assert len(str(vm.dir / "vsock")) > 107
        vm.sleep()
        vm.wake()
        assert vm.ask("add 2") == "2"
        vm.remove()
    assert leftovers(folder) == []


def test_a_second_claim_is_refused_and_touches_nothing(run, guest, machine):
    with pytest.raises(VMError, match="another controller"), claim(run):
        pass
    assert machine.ask("add 1") == "1"


KILLED_CONTROLLER = """
import sys, time
from pathlib import Path
from dinghy.vm import VM, claim
with claim(Path(sys.argv[1])) as folder:
    vms = [VM.boot(folder, Path(sys.argv[2]), int(sys.argv[3])) for _ in range(2)]
    vms[1].sleep()
    print(vms[0].pid, flush=True)
    time.sleep(600)
"""


def test_the_next_controller_clears_what_a_killed_one_left(work, guest):
    folder = work / "killed"
    controller = subprocess.Popen([sys.executable, "-c", KILLED_CONTROLLER, folder, guest, str(MEM)], cwd=REPO,
                                  stdout=subprocess.PIPE, text=True)
    pid = 0
    try:
        pid = int(controller.stdout.readline())
        controller.kill()
        controller.wait()
        assert alive(pid)  # nothing stopped the VM
        (folder / "notes.txt").write_text("not Dinghy's")
        with claim(folder):
            assert not alive(pid) or Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] == "Z"
            assert leftovers(folder) == ["file notes.txt"]  # only what Dinghy made is deleted
    finally:
        controller.kill()
        controller.wait()
        if pid and alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_claiming_a_folder_spares_files_that_are_not_ours(work):
    folder = work / "shared"
    (folder / "vm-images").mkdir(parents=True)
    for name in ("vm-images/disk.img", "guest.cpio", "control"):
        (folder / name).write_text("not Dinghy's")
    with socket.socket(socket.AF_UNIX) as other:
        fd = os.open(folder, os.O_PATH)
        other.bind(f"/proc/self/fd/{fd}/agent.sock")
        os.close(fd)
        before = sorted(folder.rglob("*"))
        with claim(folder):
            pass
        assert sorted(folder.rglob("*")) == before


def test_claiming_a_folder_spares_vms_in_folders_below_it(work, guest):
    with claim(work / "outer" / "inner") as inner:
        vm = VM.boot(inner, guest, MEM)
        with claim(work / "outer"):
            assert vm.ask("add 1") == "1"
        vm.remove()


# Requests


def test_requests_from_many_threads_each_run_once(machine):
    with ThreadPoolExecutor(8) as pool:
        totals = list(pool.map(lambda _: int(machine.ask("add 1")), range(20)))
    assert sorted(totals) == list(range(1, 21))


def test_a_request_that_times_out_has_run_once_and_is_not_sent_again(machine):
    for i in range(ROUNDS):
        busy = threading.Thread(target=machine.ask, args=("slow 400",))
        busy.start()
        time.sleep(0.1)
        with pytest.raises(Unanswered):
            machine.ask("add 1", timeout=0.1)  # sent, but the guest is still busy
        busy.join()
        assert machine.ask("add 0") == str(i + 1)


def test_requests_that_were_never_sent_say_so(machine):
    for bad in ("add 1\nadd 1", "add " + "0" * LINE_LIMIT + "1"):
        with pytest.raises(NotDelivered):
            machine.ask(bad)
    machine.sleep()
    with pytest.raises(NotDelivered):
        machine.ask("add 1")
    machine.wake()
    assert machine.ask("add 0") == "0"


def test_a_dead_process_is_noticed(run, guest):
    for during_a_request in (False, True):
        vm = VM.boot(run, guest, MEM)
        killer = threading.Timer(0.3, os.kill, (vm.pid, signal.SIGKILL))
        killer.start()
        if during_a_request:
            with pytest.raises(Unanswered):
                vm.ask("slow 5000")
        killer.join()
        deadline = time.monotonic() + 5
        while vm.state == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (vm.state, vm.pid) == ("lost", None)
        with pytest.raises(Lost):
            vm.ask("count")
        with pytest.raises(Lost):
            vm.sleep()
        with pytest.raises(Lost):
            vm.wake()
        vm.remove()
        assert leftovers(run) == []


# Step 2: sleep and wake


def test_the_counter_carries_on_through_sleeps_in_a_new_process(machine):
    before = int(machine.ask("count"))
    previous = None
    for i in range(max(10, ROUNDS)):
        pid = machine.pid
        machine.sleep()
        assert (machine.state, machine.pid) == ("asleep", None)
        assert not alive(pid), i
        saved = machine.snapshot
        assert (saved / "memory").stat().st_size == MEM * MIB
        assert saved != previous  # never over the file the last process was mapped from
        assert previous is None or not previous.exists()
        machine.wake()
        assert machine.state == "running" and machine.pid != pid
        after = int(machine.ask("count"))
        assert after >= before, i
        time.sleep(0.25)
        before = int(machine.ask("count"))
        assert before > after, i
        assert machine.ask("add 1") == str(i + 1)
        previous = saved


def differing_pages(a: Path, b: Path) -> set[int]:
    with open(a, "rb") as one, open(b, "rb") as two:
        return {page for page in range(MEM * MIB // 4096) if one.read(4096) != two.read(4096)}


def test_a_save_of_changed_pages_equals_a_full_one(machine, monkeypatch):
    """Take both while the VM is paused, and compare every page. This holds after a boot, wakes and a failed save.

    Every snapshot itself writes to the guest, to tell it that its connections were reset. So two full saves in a row
    differ in that page too, and it is the only one allowed to.
    """
    real, kinds, wrong = VM._api, [], []

    def api(vm, method, path, body, **kwargs):
        if path == "/snapshot/load":  # without it Firecracker guesses, and misses pages that are in swap
            assert body["track_dirty_pages"]
        real(vm, method, path, body, **kwargs)
        if path == "/snapshot/create":
            kinds.append(body["snapshot_type"])
            if len(kinds) == 3:
                raise VMError("forced: failed after KVM's record of written pages was cleared")
            for name in ("full-1", "full-2"):
                real(vm, method, path, {"snapshot_type": "Full", "snapshot_path": f"{name}-state",
                                        "mem_file_path": name}, **kwargs)
            by_snapshot = differing_pages(vm.dir / "full-1", vm.dir / "full-2")
            assert len(by_snapshot) <= 1
            wrong.append(differing_pages(vm.dir / body["mem_file_path"], vm.dir / "full-1") - by_snapshot)

    monkeypatch.setattr(VM, "_api", api)
    for i in range(5 + ROUNDS):
        machine.ask(f"touch {8 + i % 3 * 8}" if i % 4 else "free")
        if len(kinds) == 2:
            with pytest.raises(SaveFailed):
                machine.sleep()
            machine.ask("touch 4")
        machine.sleep()
        machine.wake()
    assert kinds[:5] == ["Diff", "Diff", "Diff", "Full", "Diff"]
    assert wrong == [set()] * (5 + ROUNDS)


def test_a_first_save_leaves_untouched_memory_out_of_the_file(machine):
    machine.sleep()
    assert (machine.snapshot / "memory").stat().st_blocks * 512 < MEM * MIB / 2


def test_the_guest_clock_catches_up_on_wake(machine):
    def behind() -> float:
        return time.time() * 1000 - int(machine.ask("time"))

    start = behind()
    machine.sleep()
    time.sleep(3)
    machine.wake()
    assert abs(behind() - start) < 1000  # without the catch-up it would be over 3000


def test_a_snapshot_is_resumed_only_once(machine):
    machine.sleep()
    other = copy.copy(machine)  # a second object that believes the same snapshot is waiting
    machine.wake()
    with pytest.raises(Lost, match="already"):
        other.wake()
    assert (other.state, other.pid) == ("lost", None)
    assert machine.ask("add 1") == "1"  # the refusal did not disturb the VM that is running
    with pytest.raises(VMError):
        machine.wake()


def test_a_failed_load_can_be_tried_again(machine):
    machine.ask("add 7")
    machine.sleep()
    memory = machine.snapshot / "memory"
    for _ in range(ROUNDS):
        memory.rename(memory.with_name("hidden"))
        with pytest.raises(WakeFailed):
            machine.wake()
        assert (machine.state, machine.pid) == ("asleep", None)
        memory.with_name("hidden").rename(memory)
    machine.wake()
    assert machine.ask("add 0") == "7"


def test_a_guest_still_busy_after_a_wake_is_not_lost(machine, monkeypatch):
    """A request that outlived its time limit goes on running, through a sleep too."""
    real = VM._wait_for_guest
    monkeypatch.setattr(VM, "_wait_for_guest", lambda vm, timeout=None: real(vm, 0.2))  # so the request can be short
    machine.ask("add 7")
    with pytest.raises(Unanswered):
        machine.ask("slow 5000", timeout=0.3)
    machine.sleep()
    machine.wake()
    assert machine.state == "running"
    assert machine.ask("add 0") == "7"


def full_disk(vm, body):
    (vm.dir / body["mem_file_path"]).unlink(missing_ok=True)
    (vm.dir / body["mem_file_path"]).symlink_to("/dev/full")  # every write fails with "no space left"


def unwritable(vm, body):
    (vm.dir / body["mem_file_path"]).touch()
    (vm.dir / body["mem_file_path"]).chmod(0o400)


def cannot_pause(vm, body):
    raise VMError("forced: the VM was never paused")


@pytest.mark.parametrize("sabotage", [full_disk, unwritable, cannot_pause])
def test_a_failed_save_leaves_the_vm_running(machine, monkeypatch, sabotage):
    machine.sleep()
    machine.wake()  # so there is a used snapshot that a failed save must not remove
    used, pid, real = machine.snapshot, machine.pid, VM._api

    def api(vm, method, path, body, **kwargs):
        if path == ("/vm" if sabotage is cannot_pause else "/snapshot/create") and body != {"state": "Resumed"}:
            sabotage(vm, body)
        real(vm, method, path, body, **kwargs)

    for i in range(ROUNDS):
        with monkeypatch.context() as patch:
            patch.setattr(VM, "_api", api)
            with pytest.raises(SaveFailed):
                machine.sleep()
        assert (machine.state, machine.pid, machine.snapshot) == ("running", pid, used)
        assert machine.ask("add 1") == str(i + 1)
        assert sorted(machine.dir.glob("snap-*")) == [used]  # nothing half-written is left
    machine.sleep()
    machine.wake()
    assert machine.ask("add 0") == str(ROUNDS)


def test_a_resume_that_fails_at_first_is_tried_again(machine, monkeypatch):
    real, failures = VM._api, []

    def api(vm, method, path, body, **kwargs):
        if path == "/vm" and len(failures) < 3:  # the pause, then two resumes
            failures.append(body)
            raise OSError("forced")
        real(vm, method, path, body, **kwargs)

    monkeypatch.setattr(VM, "_api", api)
    with pytest.raises(SaveFailed):
        machine.sleep()
    assert len(failures) == 3
    assert machine.ask("add 1") == "1"


def test_a_short_snapshot_is_not_trusted(machine, monkeypatch):
    real = VM._api

    def api(vm, method, path, body, **kwargs):
        real(vm, method, path, body, **kwargs)
        if path == "/snapshot/create":
            os.truncate(vm.dir / body["mem_file_path"], MIB)

    monkeypatch.setattr(VM, "_api", api)
    with pytest.raises(SaveFailed, match="incomplete"):
        machine.sleep()
    assert machine.ask("add 1") == "1"


@pytest.mark.parametrize("step", ["save", "load"])
def test_a_failed_resume_loses_the_vm_and_says_so(machine, monkeypatch, step):
    real = VM._api

    def api(vm, method, path, body, **kwargs):
        if body == {"state": "Resumed"} or (step == "save" and path == "/snapshot/create"):
            raise VMError("forced")
        real(vm, method, path, body, **kwargs)

    if step == "load":
        machine.sleep()
    monkeypatch.setattr(VM, "_api", api)
    monkeypatch.setattr("dinghy.vm.RESUME_S", 0.2)
    pid = machine.pid
    with pytest.raises(Lost):
        machine.sleep() if step == "save" else machine.wake()
    assert (machine.state, machine.pid) == ("lost", None)
    assert pid is None or not alive(pid)
    with pytest.raises(Lost):
        machine.ask("count")


def test_evict_drops_the_snapshot_from_the_page_cache(machine):
    machine.ask("touch 32")
    machine.sleep(evict=True)
    assert cached(machine.snapshot / "memory") == 0
    machine.wake()
    assert machine.ask("add 1") == "1"


def test_remove_works_from_asleep(run, guest):
    vm = VM.boot(run, guest, MEM)
    vm.sleep()
    vm.remove()
    assert (vm.state, vm.snapshot) == ("removed", None)
    assert leftovers(run) == []
    with pytest.raises(NotDelivered):
        vm.ask("count")


# Your own program in the guest

APP = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(void) {
    char line[5000];
    int seen = 0;
    while (fgets(line, sizeof line, stdin)) {
        seen++;
        if (!strncmp(line, "die", 3)) return 3;
        if (!strncmp(line, "chatty", 6)) printf("one\ntwo\nthree\n");
        else if (!strncmp(line, "long ", 5)) { for (int i = atoi(line + 5); i; i--) putchar('x'); putchar('\n'); }
        else if (!strncmp(line, "length", 6)) printf("%zu\n", strlen(line) - 1);
        else printf("%d\n", seen);
        fflush(stdout);
    }
}
"""


@pytest.fixture(scope="module")
def app(work):
    path = work / "app-under-test"
    subprocess.run(["gcc", "-static", "-x", "c", "-", "-o", path], input=APP, text=True, check=True)
    return path


@pytest.fixture
def own(run, work, app):
    vm = VM.boot(run, build_guest(work / "own", app), MEM)
    yield vm
    vm.remove()


def test_your_program_keeps_its_memory_through_sleeps(own):
    for i in range(1, ROUNDS + 1):
        assert own.ask("hello") == str(i)
        own.sleep()
        own.wake()


def test_answers_stay_matched_to_requests(own):
    assert own.ask("chatty") == "one"
    time.sleep(0.2)  # let the extra lines arrive
    assert own.ask("hello") == "2"  # not "two"
    assert own.ask("long 300000") == "x" * 300000
    assert own.ask("length".ljust(LINE_LIMIT, ".")) == str(LINE_LIMIT)
    assert own.ask("hello") == "5"


def test_a_program_that_ends_takes_the_vm_with_it(own):
    with pytest.raises(Unanswered):
        own.ask("die")
    deadline = time.monotonic() + 10
    while own.state != "lost" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert own.state == "lost"
    assert "/app ended (exit status 3" in (own.dir / "console.log").read_text(errors="replace")


def test_a_folder_becomes_the_filesystem(run, work, app):
    root = work / "a root"
    (root / "data").mkdir(parents=True)
    (root / "data/greeting with spaces").write_text("from the folder\n")
    shutil.copy(app, root / "app")
    image = build_guest(work / "folder", root)
    listed = subprocess.run(["cpio", "-it", "--quiet"], input=image.read_bytes(), capture_output=True,
                            check=True).stdout.decode().splitlines()
    assert {"app", "data", "data/greeting with spaces", "dinghy-init"} <= set(listed)
    vm = VM.boot(run, image, MEM)
    assert vm.ask("hello") == "1"
    vm.remove()


def test_an_app_that_cannot_run_is_refused(work):
    text = work / "not-a-program"
    text.write_text("hello")
    for bad in (text, work, work / "missing"):
        with pytest.raises(VMError, match="executable"):
            build_guest(work / "bad", bad)
