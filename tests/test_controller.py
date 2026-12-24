"""The controller and its socket, against a fake VM, so no KVM is needed.

The races are forced: a gate holds a save, a load or a request open for as long as the test wants. The fake records
every call the real VM forbids, and each test ends by checking that there were none.
"""
import errno
import socket
import threading
import time
from concurrent.futures import Future

import pytest

from dinghy.controller import Closed, Controller
from dinghy.server import MAX_LINE, Server, address, call
from dinghy.vm import Lost, SaveFailed, Unanswered, WakeFailed

NEVER = 60.0  # an idle time the timer can't reach during a test


class Gate:
    """Open by default. `shut()` holds the next caller inside until `open()`."""

    def __init__(self):
        self.entered, self._open = threading.Event(), threading.Event()
        self._open.set()

    def shut(self):
        self.entered.clear()
        self._open.clear()

    def open(self):
        self._open.set()

    def pass_through(self):
        self.entered.set()
        assert self._open.wait(10), "the test never opened the gate"


class FakeVM:
    def __init__(self):
        self.state, self.pid = "running", 1
        self.saving, self.loading, self.answering = Gate(), Gate(), Gate()
        self.sent, self.misuse, self.evicts = [], [], []
        self.saves = self.loads = self.removes = self.asking = 0
        self.save_error = self.load_error = self.ask_error = None
        self._lock, self._changing = threading.Lock(), None

    def _begin(self, what: str, needs: str):
        with self._lock:
            if self._changing or self.asking or self.state != needs:
                self.misuse.append(f"{what} while {self.state}, changing={self._changing}, asking={self.asking}")
            self._changing = what

    def ask(self, line: str) -> str:
        with self._lock:
            if self._changing or self.state != "running":
                self.misuse.append(f"ask while {self.state}, changing={self._changing}")
            self.asking += 1
            self.sent.append(line)
        try:
            self.answering.pass_through()
            if self.ask_error:
                error, self.ask_error = self.ask_error, None
                if isinstance(error, Lost):
                    self.state = "lost"
                raise error
            return f"answer to {line}"
        finally:
            with self._lock:
                self.asking -= 1

    def _finish(self, error, success: str, failure: str):
        self._changing = None
        if error:
            self.state = "lost" if isinstance(error, Lost) else failure
            raise error
        self.state = success

    def sleep(self, evict: bool = False):
        self._begin("sleep", "running")
        self.evicts.append(evict)
        self.saves += 1
        self.saving.pass_through()
        self._finish(self.save_error, "asleep", "running")

    def wake(self):
        self._begin("wake", "asleep")
        self.loads += 1
        self.loading.pass_through()
        self._finish(self.load_error, "running", "asleep")

    def remove(self):
        with self._lock:
            if self._changing or self.asking:
                self.misuse.append(f"remove while changing={self._changing}, asking={self.asking}")
        self.removes += 1
        self.state = "removed"


@pytest.fixture
def make():
    made = []

    def make(idle_s: float = NEVER):
        vm, events = FakeVM(), []
        controller = Controller(vm, idle_s, log=events.append)
        made.append((vm, controller))
        return vm, controller, events

    yield make
    for vm, controller in made:
        for gate in (vm.saving, vm.loading, vm.answering):
            gate.open()
        controller.close()
        assert vm.misuse == []


def start(function, *args) -> Future:
    future = Future()

    def run():
        try:
            future.set_result(function(*args))
        except BaseException as error:  # noqa: BLE001, handed to the test through the future
            future.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return future


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "the condition never became true"
        time.sleep(0.001)


def names(events, name):
    return [event for event in events if event["event"] == name]


def test_a_request_to_a_sleeping_vm_wakes_it(make):
    _, controller, events = make()
    controller.sleep()
    assert controller.status()["state"] == "asleep"
    assert controller.request("count") == "answer to count"
    assert [e["event"] for e in events] == ["sleep_start", "sleep_done", "wake_start", "wake_done"]
    assert controller.status() | {"pid": None} == {"state": "awake", "pid": None, "in_flight": 0,
                                                   "sleeps": 1, "wakes": 1}


def test_requests_that_arrive_while_asleep_cause_one_load(make):
    vm, controller, events = make()
    controller.sleep()
    vm.loading.shut()
    answers = [start(controller.request, f"r{i}") for i in range(5)]
    until(lambda: controller.status()["in_flight"] == 5)
    vm.loading.open()
    assert [a.result(5) for a in answers] == [f"answer to r{i}" for i in range(5)]
    assert vm.loads == 1
    assert len(names(events, "wake_start")) == 1
    assert sorted(vm.sent) == [f"r{i}" for i in range(5)]


def test_requests_during_a_save_wait_for_it_then_cause_one_load(make):
    vm, controller, _ = make(idle_s=0.02)
    vm.saving.shut()
    assert vm.saving.entered.wait(5)  # the timer started this save
    answers = [start(controller.request, f"r{i}") for i in range(3)]
    until(lambda: controller.status()["in_flight"] == 3)
    assert vm.sent == []
    controller.idle_s = NEVER
    vm.saving.open()
    assert sorted(a.result(5) for a in answers) == ["answer to r0", "answer to r1", "answer to r2"]
    assert (vm.saves, vm.loads) == (1, 1)


def test_a_long_quiet_request_is_not_put_to_sleep(make):
    vm, controller, _ = make(idle_s=0.02)
    vm.answering.shut()
    answer = start(controller.request, "slow")
    assert vm.answering.entered.wait(5)
    time.sleep(0.2)  # ten idle periods: time enough to get it wrong
    assert (vm.saves, controller.status()["state"]) == (0, "awake")
    vm.answering.open()
    assert answer.result(5) == "answer to slow"


def test_sleep_by_hand_waits_for_the_request_in_flight(make):
    vm, controller, _ = make()
    vm.answering.shut()
    answer = start(controller.request, "slow")
    assert vm.answering.entered.wait(5)
    asleep = start(controller.sleep)
    time.sleep(0.05)
    assert vm.saves == 0 and not asleep.done()
    vm.answering.open()
    asleep.result(5)
    assert answer.result(5) == "answer to slow"
    assert vm.state == "asleep"


def test_the_idle_time_counts_from_the_end_of_the_last_request(make):
    idle_s = 0.2
    vm, controller, events = make(idle_s)
    vm.answering.shut()
    answer = start(controller.request, "slow")
    assert vm.answering.entered.wait(5)
    time.sleep(idle_s * 2)
    ended = time.monotonic()
    vm.answering.open()
    answer.result(5)
    until(lambda: names(events, "sleep_start"))
    assert names(events, "sleep_start")[0]["t"] - ended >= idle_s


def test_requests_that_race_the_idle_timer_are_all_answered(make):
    vm, controller, _ = make(idle_s=0.001)

    def many(client):
        for i in range(50):
            assert controller.request(f"{client}.{i}") == f"answer to {client}.{i}"
            time.sleep(0.0005 * (i % 5))  # sometimes before the timer fires, sometimes after

    for client in [start(many, c) for c in range(4)]:
        client.result(30)
    assert len(vm.sent) == len(set(vm.sent)) == 200
    assert vm.saves > 0


def test_a_failed_save_keeps_the_vm_and_waits_before_trying_again(make):
    idle_s = 0.05
    vm, controller, events = make(idle_s)
    vm.save_error = SaveFailed("disk full")
    until(lambda: len(names(events, "sleep_failed")) >= 3)
    failures, starts = names(events, "sleep_failed"), names(events, "sleep_start")
    for failed, next_try in zip(failures, starts[1:], strict=False):
        assert next_try["t"] - failed["t"] >= idle_s
    assert "disk full" in failures[0]["error"]
    assert controller.request("count") == "answer to count"
    assert vm.loads == 0
    vm.save_error = None
    until(lambda: vm.state == "asleep")


def test_a_failed_wake_fails_every_waiter_and_the_next_request_tries_again(make):
    vm, controller, events = make()
    controller.sleep()
    vm.load_error = WakeFailed("no memory")
    vm.loading.shut()
    answers = [start(controller.request, f"r{i}") for i in range(3)]
    until(lambda: controller.status()["in_flight"] == 3)
    vm.loading.open()
    for answer in answers:
        with pytest.raises(WakeFailed, match="no memory"):
            answer.result(5)
    assert (vm.loads, vm.sent) == (1, [])
    assert len(names(events, "wake_failed")) == 1
    vm.load_error = None
    assert controller.request("again") == "answer to again"
    assert vm.loads == 2


@pytest.mark.parametrize("during", ["load", "save"])
def test_a_lost_vm_gives_clear_errors(make, during):
    vm, controller, _ = make()
    if during == "load":
        controller.sleep()
        vm.load_error = Lost("gone")
    else:
        vm.save_error = Lost("gone")
    gate = vm.loading if during == "load" else vm.saving
    gate.shut()
    first = start(controller.request if during == "load" else controller.sleep, *(["a"] if during == "load" else []))
    assert gate.entered.wait(5)
    second = start(controller.request, "b")
    until(lambda: controller.status()["in_flight"] == (2 if during == "load" else 1))
    gate.open()
    for future in (first, second):
        with pytest.raises(Lost):
            future.result(5)
    with pytest.raises(Lost):
        controller.request("c")
    assert controller.status()["state"] == "lost"
    assert (vm.sent, vm.loads) == ([], 1 if during == "load" else 0)


def test_an_unanswered_request_is_not_sent_again(make):
    vm, controller, _ = make()
    vm.ask_error = Unanswered("no answer")
    with pytest.raises(Unanswered):
        controller.request("add 1")
    assert vm.sent == ["add 1"]
    assert controller.request("count") == "answer to count"


@pytest.mark.parametrize("evict", [False, True])
def test_the_evict_setting_reaches_the_vm(evict):
    vm = FakeVM()
    controller = Controller(vm, NEVER, evict=evict)
    controller.sleep()
    controller.close()
    assert vm.evicts == [evict]


def test_a_vm_that_dies_while_nobody_asks_is_not_called_awake(make):
    vm, controller, _ = make()
    vm.state = "lost"
    assert controller.status()["state"] == "lost"
    vm, controller, _ = make()
    vm.state = "lost"
    with pytest.raises(Lost):
        controller.wake()


def test_a_vm_lost_during_a_request_stays_lost(make):
    vm, controller, _ = make()
    vm.ask_error = Lost("the process died")
    with pytest.raises(Lost):
        controller.request("add 1")
    assert controller.status()["state"] == "lost"


@pytest.mark.parametrize("during", ["load", "save"])
def test_close_during_a_save_or_load_wakes_waiters_and_removes_once_it_ends(make, during):
    vm, controller, _ = make()
    if during == "load":
        controller.sleep()
        gate = vm.loading
        gate.shut()
        changing = start(controller.request, "a")
    else:
        gate = vm.saving
        gate.shut()
        changing = start(controller.sleep)
    assert gate.entered.wait(5)
    waiting = start(controller.request, "b")
    until(lambda: controller.status()["in_flight"] == (2 if during == "load" else 1))
    closing = [start(controller.close), start(controller.close)]
    with pytest.raises(Closed):
        waiting.result(5)  # told at once, not when the save or load ends
    time.sleep(0.05)
    assert vm.removes == 0 and not any(c.done() for c in closing)
    gate.open()
    for c in closing:
        c.result(5)
    if during == "load":
        with pytest.raises(Closed):
            changing.result(5)
    else:
        changing.result(5)
    assert (vm.removes, vm.sent) == (1, [])
    with pytest.raises(Closed):
        controller.request("late")


def test_close_lets_the_request_in_flight_finish(make):
    vm, controller, _ = make()
    vm.answering.shut()
    answer = start(controller.request, "slow")
    assert vm.answering.entered.wait(5)
    closing = start(controller.close)
    time.sleep(0.05)
    assert vm.removes == 0 and not closing.done()
    vm.answering.open()
    closing.result(5)
    assert answer.result(5) == "answer to slow"
    assert vm.removes == 1


# The socket


@pytest.fixture
def served(make, tmp_path):
    folder = tmp_path / ("a-run-folder-with-a-long-name-" * 4)  # more than a socket path's 107 bytes
    folder.mkdir()
    vm, controller, _ = make()
    server = Server()
    running = start(server.run, folder, controller)
    until(lambda: (folder / "control").exists())
    until(lambda: _accepts(folder))
    yield folder, vm, server, running
    vm.answering.open()
    server.stop()
    running.result(20)
    assert list(folder.iterdir()) == [] and vm.removes == 1


def _accepts(folder) -> bool:
    try:
        return call(folder, "status").startswith("ok ")
    except OSError:
        return False


def test_guest_requests_cannot_be_taken_for_control_commands(served):
    folder, vm, server, _ = served
    for line in ("stop", "sleep", "status", "ask stop", ""):
        assert call(folder, f"ask {line}") == f"ok answer to {line}"
    assert vm.sent == ["stop", "sleep", "status", "ask stop", ""]
    assert not server.stopping and vm.saves == 0
    assert call(folder, "sleep") == "ok asleep"
    assert call(folder, "wake") == "ok awake"
    assert (vm.saves, vm.loads) == (1, 1)


def test_bad_lines_get_an_error_reply(served):
    folder, vm, _, _ = served
    for line in ("count", "stop now", "sleep ", ""):
        assert call(folder, line).startswith("error ValueError: ")
    longest = "x" * (MAX_LINE - len("ask \n"))
    assert call(folder, "ask " + longest) == f"ok answer to {longest}"
    assert call(folder, f"ask {longest}x").startswith("error ValueError: ")
    vm.sent.clear()
    vm.ask_error = Unanswered("no\nanswer")
    assert call(folder, "ask add 1") == "error Unanswered: no answer"
    assert vm.sent == ["add 1"]
    with pytest.raises(ValueError):
        call(folder, "ask one\ntwo")


def test_a_stalled_client_blocks_neither_others_nor_stop(served):
    folder, _, _, running = served
    with socket.socket(socket.AF_UNIX) as stalled:
        with address(folder) as path:
            stalled.connect(path)
        stalled.sendall(b"ask never finished")
        assert call(folder, "ask count") == "ok answer to count"
        assert start(call, folder, "stop").result(5) == "ok stopped"
        running.result(5)


def test_running_out_of_open_files_does_not_stop_the_server(served, monkeypatch):
    folder, vm, _, running = served
    real, failures = socket.socket.accept, []

    def accept(sock):
        if len(failures) < 3:
            failures.append(1)
            raise OSError(errno.EMFILE, "too many open files")
        return real(sock)

    monkeypatch.setattr(socket.socket, "accept", accept)
    until(lambda: len(failures) == 3)
    assert call(folder, "ask count") == "ok answer to count"
    assert not running.done() and vm.removes == 0


def test_stop_answers_once_the_vm_is_removed(served):
    folder, vm, _, _ = served
    vm.answering.shut()
    slow = start(call, folder, "ask slow")
    assert vm.answering.entered.wait(5)
    stopped = start(call, folder, "stop")
    time.sleep(0.1)
    assert not stopped.done() and vm.removes == 0
    vm.answering.open()
    assert stopped.result(5) == "ok stopped"
    assert vm.removes == 1
    assert slow.result(5) == "ok answer to slow"
