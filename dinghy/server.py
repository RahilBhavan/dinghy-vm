"""The controller behind a Unix socket in the run folder. One connection is one line in and one line out.

    ask LINE    send LINE to the guest          sleep, wake, status, stop    control the VM itself

Everything for the guest starts with "ask ", so no guest request can be taken for a control command.
The reply is "ok ANSWER" or "error KIND: MESSAGE".
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from dinghy import vm
from dinghy.controller import Controller
from dinghy.vm import SOCKET

MAX_LINE = 8192  # bytes, newline included: more than the guest takes, so that it is the VM that says so
CLIENT_S = 10.0  # how long a client may take to send its line or to read the reply


@contextlib.contextmanager
def address(folder: Path) -> Iterator[str]:
    """The socket's path. A socket path may be at most 107 bytes, so reach it through a short /proc path."""
    fd = os.open(folder, os.O_PATH | os.O_DIRECTORY)
    try:
        yield f"/proc/self/fd/{fd}/{SOCKET}"
    finally:
        os.close(fd)


def call(folder: Path, line: str) -> str:
    """Send one line to the server in `folder` and return its reply line."""
    if "\n" in line:
        raise ValueError("a request is one line")
    with socket.socket(socket.AF_UNIX) as sock:
        with address(folder) as path:
            sock.connect(path)
        sock.sendall(line.encode() + b"\n")
        with sock.makefile("rb") as stream:
            reply = stream.readline()
    if not reply.endswith(b"\n"):
        raise ConnectionError("the server closed without answering; a request it had may have run")
    return reply.decode().rstrip("\n")


def log(event: dict) -> None:
    sys.stderr.write(json.dumps(event) + "\n")
    sys.stderr.flush()


class Server:
    def __init__(self):
        self.stopping = False  # a plain flag: a signal handler must not take a lock or raise
        self.removed = threading.Event()  # set once the VM is gone, so that `stop` can answer then

    def stop(self, *signal_args) -> None:
        self.stopping = True

    def run(self, folder: Path, controller: Controller) -> None:
        """Accept clients until told to stop, then remove the VM and give the clients their last replies."""
        clients: dict[threading.Thread, socket.socket] = {}
        listener = socket.socket(socket.AF_UNIX)
        try:
            with address(folder) as path:
                Path(path).unlink(missing_ok=True)
                listener.bind(path)
            listener.listen(64)
            listener.settimeout(0.05)  # how often the flag is looked at
            if not self.stopping:
                log({"t": time.monotonic(), "event": "ready", "socket": str(folder / SOCKET)})
            while not self.stopping:
                try:
                    conn, _ = listener.accept()
                except TimeoutError:
                    continue
                except OSError as error:  # such as too many open files: clients leave, and the VM must outlive that
                    log({"t": time.monotonic(), "event": "accept_failed", "error": str(error)})
                    time.sleep(0.1)
                    continue
                thread = threading.Thread(target=self.answer, args=(conn, controller), daemon=True)
                clients = {t: c for t, c in clients.items() if t.is_alive()}
                try:
                    thread.start()
                except RuntimeError:  # no more threads: turn this client away, not all of them
                    conn.close()
                    continue
                clients[thread] = conn
        finally:
            listener.close()
            (folder / SOCKET).unlink(missing_ok=True)
            try:
                controller.close()  # wakes every request that is waiting
            finally:
                self.removed.set()
                for conn in clients.values():
                    with contextlib.suppress(OSError):  # already closed
                        conn.shutdown(socket.SHUT_RD)  # ends the wait for a client that never sent its line
                deadline = time.monotonic() + CLIENT_S
                for thread in clients:
                    thread.join(max(0.0, deadline - time.monotonic()))

    def answer(self, conn: socket.socket, controller: Controller) -> None:
        with conn:
            conn.settimeout(CLIENT_S)
            try:
                with conn.makefile("rb") as stream:
                    raw = stream.readline(MAX_LINE + 1)
                if len(raw) > MAX_LINE or not raw.endswith(b"\n"):
                    raise ValueError(f"a request is one line of at most {MAX_LINE} bytes")
                reply = f"ok {self.command(raw[:-1].decode(), controller)}"
            except Exception as error:  # noqa: BLE001, every failure goes back to the client as a line
                reply = f"error {type(error).__name__}: {' '.join(str(error).split())}"
            with contextlib.suppress(OSError):  # the client has gone
                conn.sendall(reply.encode() + b"\n")

    def command(self, line: str, controller: Controller) -> str:
        verb, space, rest = line.partition(" ")
        if verb == "ask":
            return controller.request(rest)
        if not space:
            if verb == "sleep":
                controller.sleep()
                return "asleep"
            if verb == "wake":
                controller.wake()
                return "awake"
            if verb == "status":
                return json.dumps(controller.status())
            if verb == "stop":
                self.stop()
                self.removed.wait()
                return "stopped"
        raise ValueError(f"unknown command: {line!r}")


def serve(folder: Path, idle_s: float = 5.0, mem_mib: int = 512, evict: bool = False,
          app: Path | None = None) -> None:
    """Boot one VM in `folder` and serve it until SIGTERM, SIGINT or `stop`."""
    server = Server()
    # The handler only sets a flag, so a signal never breaks into Popen or a boot and loses track of the process.
    # The boot finishes, and then everything is removed in the ordinary way.
    signal.signal(signal.SIGTERM, server.stop)
    signal.signal(signal.SIGINT, server.stop)
    with vm.claim(folder) as run_folder:
        try:
            guest = vm.build_guest(run_folder, app)
            if server.stopping:
                return
            machine = vm.VM.boot(run_folder, guest, mem_mib)
        except Exception:
            if server.stopping:  # Ctrl-C also reaches gcc and Firecracker, so the build or boot fails under us
                return
            raise
        try:
            controller = Controller(machine, idle_s, evict, log)
            server.run(run_folder, controller)
        finally:
            machine.remove()  # does nothing if the controller already removed it
