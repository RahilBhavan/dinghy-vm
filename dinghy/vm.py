"""One Firecracker VM: start it, talk to it, save it, load it, remove it. No disk, no network.

A run folder belongs to one controller at a time (`claim`). Each VM gets a `dinghy-vm-*` folder inside it, holding
Firecracker's two sockets, `console.log` (guest console and Firecracker output) and the snapshots.
Firecracker runs with that folder as its working folder, so it is given short relative names, and a later
controller can tell which processes are ours.

`VM` is not thread-safe for sleep, wake and remove: the caller runs one at a time, with no `ask` in flight.
`ask` may be called from several threads at once.
"""
from __future__ import annotations

import contextlib
import fcntl
import http.client
import json
import os
import select
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRECRACKER = HERE.parent / "vendor/firecracker/v1.18.0/firecracker-v1.18.0-x86_64"
KERNEL = HERE.parent / "images/ci/vmlinux-6.1.155"
MIB = 1 << 20
LINE_LIMIT = 4095  # bytes in a request, without its newline; the size of `line` in guest/init.c
SOCKET = "control"  # where the server listens in the run folder; named here so that `_sweep` can remove it
RESUME_S = 5.0  # how long to keep trying to resume a VM whose save failed


class VMError(RuntimeError):
    pass


class NotDelivered(VMError):
    """The request never reached the guest."""


class Unanswered(VMError):
    """The request was sent but no full answer came back. It may have run. Never resend it."""


class SaveFailed(VMError):
    """sleep() failed. The VM is running again."""


class WakeFailed(VMError):
    """wake() failed. The VM is still asleep, the snapshot is intact, and waking may be tried again."""


class Lost(VMError):
    """The VM cannot be recovered. Only remove() is useful now."""


def ready() -> bool:
    return (os.access("/dev/kvm", os.R_OK | os.W_OK) and FIRECRACKER.exists() and KERNEL.exists()
            and all(map(shutil.which, ("gcc", "cpio"))))


def build_guest(folder: Path, app: Path | None = None) -> Path:
    """Compile the guest's process 1 and pack it as the VM's whole filesystem, which lives in the guest's memory.

    `app` is your own program: a file that needs nothing else, such as a static binary, or a folder that becomes the
    root of the filesystem, with an executable called `app` in it.
    """
    if app and not os.access(app / "app" if app.is_dir() else app, os.X_OK):
        raise VMError(f"{app} is not an executable file, or a folder with an executable called app in it")
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    image = folder / "dinghy-guest.cpio"
    with tempfile.TemporaryDirectory(prefix="dinghy-build-", dir=folder) as root:
        if app and app.is_dir():
            shutil.copytree(app, root, symlinks=True, dirs_exist_ok=True)
        elif app:
            shutil.copy(app, Path(root) / "app")
        subprocess.run(["gcc", "-static", "-O2", "-Wall", "-pthread", "-o", Path(root) / "dinghy-init",
                        HERE / "guest/init.c"], check=True)
        # Paths relative to the root, folders before what is in them.
        names = sorted(os.path.relpath(Path(top) / name, root) for top, folders, files in os.walk(root)
                       for name in folders + files)
        with open(image, "wb") as out:
            subprocess.run(["cpio", "-o", "-0", "-H", "newc", "-R", "0:0", "--quiet"], cwd=root, stdout=out, check=True,
                           input=b"\0".join(map(os.fsencode, names)))
    return image


@contextlib.contextmanager
def claim(folder: Path) -> Iterator[Path]:
    """Own a run folder: lock it, clear what a killed controller left, and leave it clean on the way out."""
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    # The lock is on the folder itself, so there is no lock file. The kernel drops it when we die, however we die.
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise VMError(f"another controller is using {folder}") from None
        _sweep(folder)
        try:
            yield folder
        finally:
            _sweep(folder)
    finally:
        os.close(fd)


def _sweep(folder: Path) -> None:
    """Remove what Dinghy made in `folder`: processes first, so nothing writes while we delete."""
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            # A pidfd keeps meaning the same process, even if the number is reused while we look.
            pidfd = os.pidfd_open(int(proc.name))
        except OSError:
            continue
        try:
            cwd = Path(os.readlink(proc / "cwd").removesuffix(" (deleted)"))
            # Only a Firecracker working in one of this folder's own VM folders. Not one in a folder further down.
            if (cwd.parent == folder and cwd.name.startswith("dinghy-vm-")
                    and (proc / "comm").read_text().startswith("firecracker")):
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                select.select([pidfd], [], [])  # readable once it has ended
                with contextlib.suppress(ChildProcessError):
                    os.waitpid(int(proc.name), 0)  # reap it, if it happens to be our own child
        except OSError:
            continue  # it ended, or it is another user's
        finally:
            os.close(pidfd)
    # Delete only names Dinghy makes, so that pointing --folder at the wrong place destroys nothing.
    for path in folder.iterdir():
        if path.name.startswith(("dinghy-vm-", "dinghy-build-")) and path.is_dir():
            shutil.rmtree(path)
        elif path.name == "dinghy-guest.cpio" or (path.name == SOCKET and stat.S_ISSOCK(path.lstat().st_mode)):
            path.unlink()


class VM:
    """One guest, and the Firecracker process that is running it when there is one."""

    def __init__(self, folder: Path, mem_mib: int):
        """Makes the VM's folder only. Use `VM.boot`."""
        self.dir = Path(tempfile.mkdtemp(prefix="dinghy-vm-", dir=Path(folder).resolve()))
        self.mem_mib = mem_mib
        self.snapshot: Path | None = None
        self._proc: subprocess.Popen | None = None
        self._state = "booting"
        self._saves = 0
        self._save_all = False  # the next save must write every page

    @classmethod
    def boot(cls, folder: Path, guest: Path, mem_mib: int = 512) -> VM:
        """Start a VM and return once its guest answers."""
        vm = cls(folder, mem_mib)
        try:
            vm._spawn()
            vm._api("PUT", "/boot-source", {"kernel_image_path": str(KERNEL), "initrd_path": str(Path(guest).resolve()),
                                            "boot_args": "console=ttyS0 reboot=k panic=1 pci=off quiet rdinit=/dinghy-init "
                                                         # or clock_realtime on wake does not reach the guest
                                                         "clocksource=kvm-clock"})
            vm._api("PUT", "/machine-config", {"vcpu_count": 1, "mem_size_mib": mem_mib,
                                               "track_dirty_pages": True})  # see `sleep`
            vm._api("PUT", "/vsock", {"guest_cid": 3, "uds_path": "vsock"})
            vm._api("PUT", "/actions", {"action_type": "InstanceStart"})
            vm._wait_for_guest()
        except BaseException as error:
            tail = vm._console_tail()  # read it before the folder goes
            vm.remove()
            if not isinstance(error, Exception):
                raise
            raise VMError(f"boot failed: {error}\n--- end of console.log ---\n{tail}") from error
        vm._state = "running"
        return vm

    @property
    def state(self) -> str:
        """One of: running, asleep, lost, removed."""
        # Only reads, so another thread may ask at any time. Where we end a process ourselves, _state changes first.
        proc = self._proc
        if self._state == "running" and proc and proc.poll() is not None:
            return "lost"  # Firecracker ended on its own: crash, guest reboot, or someone killed it
        return self._state

    @property
    def pid(self) -> int | None:
        proc = self._proc
        return proc.pid if proc and proc.poll() is None else None

    def ask(self, request: str, timeout: float = 30.0) -> str:
        """Send one line to the guest and return its answer. The line is delivered at most once."""
        state = self.state
        if state == "lost":
            raise Lost("the VM is gone")
        if state != "running":
            raise NotDelivered(f"the VM is {state}")
        if "\n" in request or len(request.encode()) > LINE_LIMIT:
            raise NotDelivered(f"a request is one line of at most {LINE_LIMIT} bytes")
        return self._request(request, timeout)

    def sleep(self, evict: bool = False) -> None:
        """Save the whole VM to a new folder, then end its process. `evict` also drops the files from the page cache."""
        if self.state == "lost":
            raise Lost("the VM is gone")
        if self._state != "running":
            raise VMError(f"cannot sleep: the VM is {self.state}")
        # A new folder every time: a woken VM still reads its memory from the old file.
        self._saves += 1
        new = self.dir / f"snap-{self._saves}"
        # KVM records which pages the guest writes, so a save can skip the rest. After a boot the skipped pages are zero,
        # and holes in the file. After a wake they are as in the file the VM was loaded from, so start from a copy of it.
        kind = "Full" if self._save_all else "Diff"
        # Reading KVM's record clears it. Until this save is known to be good, only a full one could follow it.
        self._save_all = True
        try:
            new.mkdir()
            if self.snapshot and kind == "Diff":
                # On Btrfs the copy shares its blocks with the original. Elsewhere it is a real copy of the used parts.
                subprocess.run(["cp", "--reflink=auto", "--sparse=always", self.snapshot / "memory", new / "memory"],
                               check=True, capture_output=True)
            self._api("PATCH", "/vm", {"state": "Paused"})
            # Firecracker 1.18 fsyncs both files before it answers, unless told not to.
            self._api("PUT", "/snapshot/create", {"snapshot_type": kind, "snapshot_path": f"{new.name}/state",
                                                  "mem_file_path": f"{new.name}/memory"}, timeout=600)
            sizes = (new / "memory").stat().st_size, (new / "state").stat().st_size
            if sizes[0] != self.mem_mib * MIB or not sizes[1]:
                raise VMError(f"the snapshot is incomplete: memory and state are {sizes} bytes")
        except BaseException as error:
            # The process still holds the only good copy of the VM, so it must not be killed.
            shutil.rmtree(new, ignore_errors=True)
            try:
                self._resume()
            except (VMError, OSError, http.client.HTTPException) as resume_error:
                self._state = "lost"
                self._kill()  # a VM stuck paused is of no use to anyone
                if isinstance(error, Exception):
                    raise Lost(f"save failed ({error}), and so did resume ({resume_error})") from error
            if not isinstance(error, Exception):
                raise
            raise SaveFailed(f"save failed, the VM is running again: {error}") from error
        old, self.snapshot, self._state = self.snapshot, new, "asleep"
        self._save_all = False
        self._kill()
        if old:
            shutil.rmtree(old, ignore_errors=True)  # nothing maps it now
        if evict:
            # The VM is safely asleep by now, so a failure here only means less memory came back.
            for name in ("memory", "state"):
                with contextlib.suppress(OSError), open(new / name, "rb") as file:
                    os.fsync(file.fileno())  # only clean pages can be dropped
                    os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)

    def wake(self) -> None:
        """Load the snapshot into a new process. A snapshot is resumed at most once."""
        if self.state == "lost":
            raise Lost("the VM is gone")
        if self._state != "asleep":
            raise VMError(f"cannot wake: the VM is {self.state}")
        # Two copies of one snapshot would share random numbers and IDs. Look before touching the sockets,
        # which a VM already woken from this snapshot would be using.
        used = self.snapshot / "used"
        if used.exists():
            self._state = "lost"
            raise Lost(f"{self.snapshot.name} has already been resumed once")
        marked = False
        try:
            self._spawn()
            name = self.snapshot.name
            # clock_realtime moves the guest's clock on by the time spent asleep.
            self._api("PUT", "/snapshot/load", {"snapshot_path": f"{name}/state", "resume_vm": False,
                                                "mem_backend": {"backend_type": "File",
                                                                "backend_path": f"{name}/memory"},
                                                "clock_realtime": True, "track_dirty_pages": True})
            # Loaded but not yet run. Mark first, then resume: a crash in between loses the VM but never runs it twice.
            # "x" fails if the file exists, so only one can win. No fsync: after a host crash `claim` deletes it all.
            open(used, "x").close()
            marked = True
            self._api("PATCH", "/vm", {"state": "Resumed"})
            # A guest still busy with an earlier request can't answer yet, but it is running, so it is not lost.
            with contextlib.suppress(NotDelivered, Unanswered):
                self._wait_for_guest(2.0)
            if self._proc.poll() is not None:
                raise VMError(f"Firecracker ended with status {self._proc.returncode}")
        except BaseException as error:
            lost = marked or isinstance(error, FileExistsError)
            if lost:
                self._state = "lost"
            self._kill()
            if not isinstance(error, Exception):
                raise
            kind = Lost if lost else WakeFailed
            raise kind(f"wake failed: {error}\n--- end of console.log ---\n{self._console_tail()}") from error
        self._state = "running"

    def remove(self) -> None:
        """End the process and delete the folder. Safe from any state, and safe to repeat."""
        self._state = "removed"
        self._kill()
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(self.dir)
        self.snapshot = None

    def _resume(self) -> None:
        """After a failed save. Whatever broke the save may pass, and giving up costs the VM, so try for a while."""
        deadline = time.monotonic() + RESUME_S
        while True:
            try:
                return self._api("PATCH", "/vm", {"state": "Resumed"})
            except (VMError, OSError, http.client.HTTPException):
                if self._proc.poll() is not None or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    def _spawn(self) -> None:
        for name in ("api", "vsock"):  # Firecracker does not remove its sockets, and cannot bind over them
            (self.dir / name).unlink(missing_ok=True)
        with open(self.dir / "console.log", "ab") as log:
            self._proc = subprocess.Popen([FIRECRACKER, "--api-sock", "api"], cwd=self.dir, stdin=subprocess.DEVNULL,
                                          stdout=log, stderr=log)

    def _kill(self) -> None:
        if self._proc:
            self._proc.kill()
            self._proc.wait()
            self._proc = None

    def _console_tail(self) -> str:
        try:
            return (self.dir / "console.log").read_bytes()[-3000:].decode(errors="replace")
        except OSError:
            return ""

    def _connect(self, name: str, timeout: float) -> socket.socket:
        # A socket path may be at most 107 bytes, so reach it through a short /proc path.
        folder = os.open(self.dir, os.O_PATH)
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.settimeout(timeout)
            sock.connect(f"/proc/self/fd/{folder}/{name}")
            return sock
        except BaseException:
            sock.close()
            raise
        finally:
            os.close(folder)

    def _api(self, method: str, path: str, body: dict, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + 10
        while True:
            try:
                sock = self._connect("api", timeout)
                break
            except (FileNotFoundError, ConnectionRefusedError):  # a new process has not bound it yet
                if self._proc.poll() is not None or time.monotonic() > deadline:
                    raise VMError(f"{method} {path}: no API socket (exit status {self._proc.poll()})") from None
                time.sleep(0.0005)
        conn = http.client.HTTPConnection("localhost")
        conn.sock = sock
        with contextlib.closing(conn):
            conn.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            reply = conn.getresponse()
            if reply.status >= 300:
                raise VMError(f"{method} {path}: {reply.status} {reply.read().decode(errors='replace')}")

    def _wait_for_guest(self, timeout: float = 20.0) -> None:
        """After a boot or a wake. Port 53 answers "up" even while the guest is busy, and may be asked again."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                self._request("up?", 1.0, port=53)
                return
            except (NotDelivered, Unanswered):
                if time.monotonic() > deadline:
                    raise

    def _request(self, request: str, timeout: float, port: int = 52) -> str:
        deadline = time.monotonic() + timeout
        with self._open_guest(deadline, port) as sock:
            # From the first byte sent, the guest may act on the request, so every failure is Unanswered.
            answer, cause = b"", None
            try:
                sock.settimeout(_left(deadline))
                sock.sendall(request.encode() + b"\n")
                answer = _read_line(sock, deadline)
            except TimeoutError:
                raise Unanswered(f"no answer to {request!r} within {timeout} s") from None
            except OSError as error:
                cause = error
        if answer.endswith(b"\n"):
            return answer.decode(errors="replace").strip()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._proc.wait(0.2)  # a dying process closes its sockets before it can be reaped, so `state` sees it
        raise Unanswered(f"the connection closed before the answer to {request!r}") from cause

    def _open_guest(self, deadline: float, port: int) -> socket.socket:
        """A connection to the guest program. Trying again is safe here: no request has been sent."""
        while True:
            if self._proc.poll() is not None:
                raise Lost(f"Firecracker ended with status {self._proc.returncode}")
            sock = None
            try:
                attempt = min(deadline, time.monotonic() + 1.0)
                sock = self._connect("vsock", _left(attempt))
                sock.sendall(f"CONNECT {port}\n".encode())
                if _read_line(sock, attempt).startswith(b"OK "):
                    return sock
            except OSError:
                pass
            except BaseException:
                if sock:
                    sock.close()
                raise
            if sock:
                sock.close()
            if time.monotonic() > deadline:
                raise NotDelivered("the guest did not accept a connection in time")
            time.sleep(0.001)


def _left(deadline: float) -> float:
    return max(deadline - time.monotonic(), 0.001)  # a timeout of 0 would mean "do not block"


def _read_line(sock: socket.socket, deadline: float) -> bytes:
    """Up to the newline, or less if the other end closes first."""
    line = b""
    while not line.endswith(b"\n"):
        sock.settimeout(_left(deadline))
        chunk = sock.recv(4096)
        if not chunk:
            break
        line += chunk
    return line
