"""`python -m dinghy serve` with a real VM, driven through its socket. Needs KVM and the files from setup/fetch.py.

DINGHY_ROUNDS sets how often each thing is repeated: 3 by default, 100 for the real check of build step 3.
Without a way to run VMs the tests are skipped, unless DINGHY_REQUIRE_VM is set: then they run and fail.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from leftovers import leftovers

from dinghy.server import call
from dinghy.vm import claim, ready

pytestmark = pytest.mark.skipif(not ready() and not os.environ.get("DINGHY_REQUIRE_VM"),
                                reason="not ready for VMs: see setup/check.py")

REPO = Path(__file__).resolve().parents[1]
SCRATCH = REPO / ".scratch"  # not tmp_path: /tmp is RAM, and snapshots are the size of the guest's memory
ROUNDS = int(os.environ.get("DINGHY_ROUNDS", "3"))
NEVER = 600  # an idle time the timer can't reach during a test
MEM_MIB = 128


class Served:
    """One `serve` process, its run folder and its event log."""

    def __init__(self, folder: Path, idle_s: float):
        self.folder, self.log = folder, folder.parent / "log"
        with open(self.log, "wb") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "dinghy", "serve", "--folder", folder, "--idle", str(idle_s),
                 "--mem", str(MEM_MIB)], cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
                start_new_session=True)  # so that a test can signal the whole group, as Ctrl-C does

    def events(self, name: str) -> list[dict]:
        lines = self.log.read_text().split("\n")[:-1]  # the last piece is empty or half written
        return [event for line in lines if line.startswith("{") and (event := json.loads(line))["event"] == name]

    def until(self, condition, what: str) -> None:
        deadline = time.monotonic() + 120  # a save waits for the disk, and on a busy one 30 s was not enough
        while not condition():
            assert self.proc.poll() is None, f"serve ended while waiting for {what}:\n{self.log.read_text()}"
            assert time.monotonic() < deadline, f"timed out waiting for {what}:\n{self.log.read_text()}"
            time.sleep(0.002)

    def wait_for(self, name: str, count: int = 1) -> None:
        self.until(lambda: len(self.events(name)) >= count, f"{count} of {name}")

    def ok(self, line: str) -> str:
        status, _, answer = call(self.folder, line).partition(" ")
        assert status == "ok", answer
        return answer

    def status(self) -> dict:
        return json.loads(self.ok("status"))

    def ends(self, how: int | None = None) -> None:
        """Signal it (or not, after `stop`), and check that it left nothing."""
        if how is not None:
            self.proc.send_signal(how)
        assert self.proc.wait(60) == 0, self.log.read_text()
        assert leftovers(self.folder) == [], self.log.read_text()


@pytest.fixture
def serve():
    SCRATCH.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="serve-test-", dir=SCRATCH))
    started: list[Served] = []

    def serve(idle_s: float = NEVER, wait: bool = True) -> Served:
        served = Served(work / "run", idle_s)
        started.append(served)
        if wait:
            served.wait_for("ready")
        return served

    yield serve
    for served in started:
        served.proc.kill()
        served.proc.wait()
    with claim(work / "run"):  # removes what a failed test left running
        pass
    shutil.rmtree(work)


def test_requests_to_a_sleeping_vm_are_answered_with_one_load(serve):
    server = serve()
    total = 0  # the guest's tally: it equals this only if every request ran exactly once
    with ThreadPoolExecutor(2) as pool:
        for _ in range(ROUNDS):
            assert server.ok("sleep") == "asleep"
            assert server.status() | {"sleeps": 0, "wakes": 0} == {"state": "asleep", "pid": None, "in_flight": 0,
                                                                   "sleeps": 0, "wakes": 0}
            total += 1
            assert server.ok("ask add 1") == str(total)
            server.ok("sleep")
            loads = len(server.events("wake_start"))
            answers = pool.map(server.ok, ["ask add 1", "ask add 1"])
            assert sorted(map(int, answers)) == [total + 1, total + 2]
            total += 2
            assert len(server.events("wake_start")) == loads + 1
    assert len(server.events("wake_done")) == 2 * ROUNDS
    server.ok("stop")
    server.ends()


def test_requests_sent_during_a_save_wait_for_it_then_cause_one_load(serve):
    server = serve()
    total = 0
    with ThreadPoolExecutor(3) as pool:
        for round_ in range(ROUNDS):
            saving = pool.submit(server.ok, "sleep")
            server.wait_for("sleep_start", round_ + 1)
            answers = [pool.submit(server.ok, "ask add 1") for _ in range(2)]
            status = server.status()
            while status["in_flight"] < 2 and status["state"] == "saving":
                status = server.status()
            assert (status["state"], status["in_flight"]) == ("saving", 2), "the save ended before they arrived"
            assert saving.result() == "asleep"
            assert sorted(int(answer.result()) for answer in answers) == [total + 1, total + 2]
            total += 2
            assert len(server.events("wake_start")) == round_ + 1
    server.ok("stop")
    server.ends()


def test_it_sleeps_on_its_own_and_every_request_runs_once(serve):
    server = serve(idle_s=0.2)
    for total in range(1, ROUNDS + 1):
        server.wait_for("sleep_done", total)
        assert server.ok("ask add 1") == str(total)
    assert len(server.events("wake_done")) == ROUNDS
    server.ends(signal.SIGTERM)


def test_requests_that_race_the_idle_timer_each_run_once(serve):
    server = serve(idle_s=0.05)

    requests = max(ROUNDS, 12)  # enough to go through every gap below

    def client(_) -> list[int]:
        totals = []
        for i in range(requests):
            time.sleep(0.02 * (i % 6))  # before the timer fires, as it fires, and after
            totals.append(int(server.ok("ask add 1")))
        return totals

    with ThreadPoolExecutor(3) as pool:
        totals = [total for result in pool.map(client, range(3)) for total in result]
    assert sorted(totals) == list(range(1, 3 * requests + 1))
    assert server.events("wake_done"), "no request ever found it asleep"
    server.ends(signal.SIGTERM)


def test_a_long_quiet_request_is_not_put_to_sleep(serve):
    server = serve(idle_s=0.3)
    for _ in range(ROUNDS):
        sent = time.monotonic()  # the same clock as the server's log
        assert server.ok("ask slow 1000") == "ok"
        answered = time.monotonic()
        assert answered - sent >= 1.0
        assert [e for e in server.events("sleep_start") if sent + 0.15 < e["t"] < answered] == []
    server.ends(signal.SIGTERM)


def background(function, *args) -> threading.Thread:
    """A client whose server is about to be stopped: an answer or an error is fine, hanging is not."""

    def run():
        try:
            function(*args)
        except OSError:
            pass

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


@pytest.mark.parametrize("when", ["booting", "awake", "in a request", "saving", "asleep", "waking"])
def test_sigterm_in_any_state_leaves_nothing(serve, when):
    for round_ in range(ROUNDS):
        clients = []
        if when == "booting":
            server = serve(wait=False)
            server.until(server.folder.exists, "the run folder")  # the signal handlers are in place by then
            time.sleep(0.05 * (round_ % 12))  # spread over the build of the guest and the boot
        else:
            server = serve()
        if when == "in a request":
            clients.append(background(call, server.folder, "ask slow 500"))
            server.until(lambda s=server: s.status()["in_flight"] == 1, "the request")
        elif when == "saving":
            clients.append(background(call, server.folder, "sleep"))
            server.wait_for("sleep_start")
        elif when == "asleep":
            server.ok("sleep")
        elif when == "waking":
            server.ok("sleep")
            clients += [background(call, server.folder, "ask count") for _ in range(2)]
            server.wait_for("wake_start")
        server.ends(signal.SIGTERM)
        for client in clients:
            client.join(10)
            assert not client.is_alive(), "a client was left hanging"
        server.folder.rmdir()


def test_ctrl_c_leaves_nothing(serve):
    """Ctrl-C sends SIGINT to the whole group, so Firecracker gets it as well as the server."""
    for _ in range(ROUNDS):
        server = serve()
        os.killpg(server.proc.pid, signal.SIGINT)
        server.ends()


@pytest.mark.parametrize("when", ["awake", "asleep"])
def test_the_next_serve_cleans_up_after_sigkill(serve, when):
    for _ in range(ROUNDS):
        first = serve()
        assert first.ok("ask add 1") == "1"
        if when == "asleep":
            first.ok("sleep")
        first.proc.kill()
        first.proc.wait()
        left = leftovers(first.folder)
        assert left, "SIGKILL should leave files behind"
        assert any(item.startswith("process") for item in left) == (when == "awake")
        second = serve()
        assert second.ok("ask add 1") == "1"  # a new VM
        assert len([item for item in leftovers(second.folder) if item.startswith("process")]) == 1
        second.ends(signal.SIGTERM)


def test_a_second_serve_in_the_same_folder_is_refused(serve):
    first = serve()
    log = first.folder.parent / "second.log"
    with open(log, "wb") as out:
        second = subprocess.run([sys.executable, "-m", "dinghy", "serve", "--folder", first.folder], cwd=REPO,
                                stderr=out, timeout=60, check=False)
    assert second.returncode == 1
    assert "another controller" in log.read_text()
    assert first.ok("ask add 1") == "1"
    first.ends(signal.SIGINT)


def test_the_command_line_exits_non_zero_on_errors(serve):
    server = serve()

    def run(*args) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "dinghy", *args, "--folder", server.folder], cwd=REPO,
                              capture_output=True, text=True, timeout=60, check=False)

    assert (run("sleep").returncode, run("ask", "add 2").stdout) == (0, "2\n")
    too_long = run("ask", "x" * 5000)
    assert (too_long.returncode, too_long.stdout) == (1, "")
    assert "NotDelivered" in too_long.stderr
    assert json.loads(run("status").stdout)["state"] == "awake"
    assert run("stop").returncode == 0
    server.ends()
    assert run("status").returncode == 1  # no server there any more
