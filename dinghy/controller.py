"""Decides when the VM sleeps and wakes: it sleeps after `idle_s` seconds with no request, and a request wakes it.

There is one state, under one condition variable:

    awake --save--> saving --> asleep --load--> waking --> awake        (and lost, removing, closed)

The thread that sets "saving" or "waking" is the only one that touches the VM until it sets another state, and it does
the slow work with the lock released. A save starts only from "awake" with no request pending, so no request is ever
in flight during a save or a load.
"""
from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable

from dinghy.vm import Lost, VMError, WakeFailed


class Closed(VMError):
    """The controller is shutting down. The request did not run."""


STATE_OF = {"running": "awake", "asleep": "asleep"}  # anything else the VM says means it is lost


class Controller:
    def __init__(self, vm, idle_s: float, evict: bool = False, log: Callable[[dict], None] = lambda event: None):
        if not idle_s > 0:
            raise ValueError("idle_s must be more than 0")
        self.vm, self.idle_s, self.evict, self.log = vm, idle_s, evict, log
        self._changed = threading.Condition()
        self._state = STATE_OF.get(vm.state, "lost")
        self._pending = 0  # requests that have arrived and have no answer yet, waiting ones included
        self._asking = 0  # of those, the ones inside vm.ask
        self._quiet_since = time.monotonic()
        self._sleeps = self._wakes = 0
        self._failed_wakes, self._wake_error = 0, ""
        self._closing = False
        self._timer = threading.Thread(target=self._watch_idle, daemon=True)
        self._timer.start()

    def request(self, line: str) -> str:
        with self._changed:
            # Counted from arrival, so the timer can't put the VM back to sleep while a woken request waits its turn.
            self._pending += 1
            try:
                self._wait_until_awake()
                self._asking += 1
                self._changed.release()
                try:
                    return self.vm.ask(line)  # sent at most once: never retried here
                finally:
                    self._changed.acquire()
                    self._asking -= 1
                    if self.vm.state == "lost":
                        self._state = "lost"
            finally:
                self._pending -= 1
                self._quiet_since = time.monotonic()
                self._changed.notify_all()

    def sleep(self) -> None:
        """Save now, once the requests in flight have their answers."""
        with self._changed:
            while True:
                self._check_usable()
                if self._state == "asleep":
                    return
                if self._state == "awake" and not self._pending:
                    break
                self._changed.wait()
            self._save()

    def wake(self) -> None:
        with self._changed:
            self._wait_until_awake()
            self._quiet_since = time.monotonic()
            self._changed.notify_all()

    def status(self) -> dict:
        with self._changed:
            self._notice_loss()
            return {"state": self._state, "pid": self.vm.pid, "in_flight": self._pending,
                    "sleeps": self._sleeps, "wakes": self._wakes}

    def close(self) -> None:
        """Wake every waiter with an error, let the save, load or request in progress finish, and remove the VM."""
        with self._changed:
            self._closing = True
            self._changed.notify_all()
            while self._state in ("saving", "waking", "removing") or self._asking:
                self._changed.wait()
            if self._state == "closed":
                return
            self._state = "removing"
            self._changed.release()
            try:
                self.vm.remove()
            finally:
                self._changed.acquire()
                self._state = "closed"
                self._changed.notify_all()
        self._timer.join()

    # Everything below is called with the lock held.

    def _notice_loss(self) -> None:
        if self._state == "awake" and self.vm.state == "lost":  # its process ended while nobody was asking
            self._state = "lost"

    def _check_usable(self) -> None:
        self._notice_loss()
        if self._closing:
            raise Closed("the controller is shutting down")
        if self._state == "lost":
            raise Lost("the VM is lost")

    def _wait_until_awake(self) -> None:
        failures_before = self._failed_wakes
        while True:
            self._check_usable()
            if self._state == "awake":
                return
            if self._failed_wakes != failures_before:
                # The load we were waiting for failed. Give up now; a later request may try again.
                raise WakeFailed(self._wake_error)
            if self._state == "asleep":
                self._change("waking", "wake", self.vm.wake)
            else:
                self._changed.wait()

    def _save(self) -> None:
        self._change("saving", "sleep", lambda: self.vm.sleep(evict=self.evict))

    def _change(self, busy: str, name: str, action: Callable[[], None]) -> None:
        """Run one save or load with the lock released, then take the new state from the VM."""
        self._state = busy
        self._changed.release()
        start = time.monotonic()
        failure = None
        try:
            self._event(f"{name}_start")
            action()
        except BaseException as error:
            failure = error
            raise
        finally:
            if failure:
                self._event(f"{name}_failed", error=f"{type(failure).__name__}: {failure}")
            else:
                self._event(f"{name}_done", seconds=time.monotonic() - start)
            self._changed.acquire()
            self._state = STATE_OF.get(self.vm.state, "lost")
            self._quiet_since = time.monotonic()  # after a failed save this is what spaces out the next try
            if name == "wake":
                if failure:
                    self._failed_wakes, self._wake_error = self._failed_wakes + 1, str(failure)
                else:
                    self._wakes += 1
            elif not failure:
                self._sleeps += 1
            self._changed.notify_all()

    def _event(self, event: str, **details) -> None:
        # A log that can't be written must not stop a save or a load half way through its bookkeeping.
        with contextlib.suppress(Exception):
            self.log({"t": time.monotonic(), "event": event, **details})

    def _watch_idle(self) -> None:
        with self._changed:
            while not self._closing:
                if self._state != "awake" or self._pending:
                    self._changed.wait()
                    continue
                left = self._quiet_since + self.idle_s - time.monotonic()
                if left > 0:
                    self._changed.wait(left)
                    continue
                with contextlib.suppress(Exception):  # already logged, and the state says what to do next
                    self._save()
