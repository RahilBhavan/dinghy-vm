"""Watch lessons 4 to 6 happen to a real virtual machine. It has no disk and no network.

  python demos/vm.py memory   what a VM costs the host: boot, touch 50 MiB, free it again
  python demos/vm.py sleep    save a running VM, end its process, and wake two copies from one snapshot
  python demos/vm.py wake     wake one snapshot many times, with and without the file cache

Needs /dev/kvm, gcc, cpio, fincore and the pinned files: run setup/fetch.py once, and setup/check.py to see what's missing.
This is a demonstration for the lessons. It is not Dinghy, and nothing here decides when to sleep.
"""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import shutil
import socket
import statistics
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = HERE.parent / ".scratch"
FIRECRACKER = HERE.parent / "vendor/firecracker/v1.18.0/firecracker-v1.18.0-x86_64"
KERNEL = HERE.parent / "images/ci/vmlinux-6.1.155"
MIB = 1 << 20


def ready() -> bool:
    return (os.access("/dev/kvm", os.R_OK | os.W_OK) and FIRECRACKER.exists() and KERNEL.exists()
            and all(map(shutil.which, ("gcc", "cpio", "fincore"))))


def build_guest(work: Path) -> Path:
    """Compile the guest program and pack it as the VM's whole filesystem."""
    root = work / "root"
    (root / "proc").mkdir(parents=True)
    subprocess.run(["gcc", "-static", "-O2", "-Wall", "-pthread", "-o", root / "init", HERE / "guest/init.c"], check=True)
    image = work / "guest.cpio"
    with open(image, "wb") as out:
        subprocess.run(["cpio", "-o", "-H", "newc", "-R", "0:0", "--quiet"], cwd=root, input=b"init\nproc\n",
                       stdout=out, check=True)
    return image


class VM:
    """One Firecracker process and the two sockets used to talk to it and to its guest."""

    def __init__(self, work: Path):
        self.dir = Path(tempfile.mkdtemp(dir=work))
        self.proc = subprocess.Popen([FIRECRACKER, "--api-sock", "api"], cwd=self.dir, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def connect(self, name: str) -> socket.socket:
        # A socket path may be at most 107 bytes, so reach it through a short /proc path.
        folder = os.open(self.dir, os.O_PATH)
        sock = socket.socket(socket.AF_UNIX)
        sock.settimeout(20)
        try:
            sock.connect(f"/proc/self/fd/{folder}/{name}")
            return sock
        except BaseException:
            sock.close()
            raise
        finally:
            os.close(folder)

    def retry(self, action):
        deadline = time.monotonic() + 20
        while True:
            try:
                return action()
            except (FileNotFoundError, ConnectionError):
                if self.proc.poll() is not None or time.monotonic() > deadline:
                    raise
                time.sleep(0.0005)

    def api(self, method: str, path: str, body: dict) -> None:
        conn = http.client.HTTPConnection("localhost")
        conn.sock = self.retry(lambda: self.connect("api"))
        with contextlib.closing(conn):
            conn.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            reply = conn.getresponse()
            if reply.status >= 300:
                raise RuntimeError(f"{method} {path}: {reply.status} {reply.read().decode()}")

    def ask(self, request: str) -> str:
        def once() -> str:
            with self.connect("vsock") as sock, sock.makefile("rwb") as stream:
                stream.write(b"CONNECT 52\n")
                stream.flush()
                if not stream.readline().startswith(b"OK"):
                    raise ConnectionError("the guest is not listening yet")
                stream.write(request.encode() + b"\n")
                stream.flush()
                answer = stream.readline()
                if not answer:
                    raise ConnectionError("the guest closed the connection")
                return answer.decode().strip()
        return self.retry(once)

    def memory(self) -> int:
        """Bytes of real memory held by the Firecracker process, which includes the guest's."""
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
        raise RuntimeError("the VM process has gone")

    def stop(self) -> None:
        self.proc.kill()
        self.proc.wait()
        shutil.rmtree(self.dir)


def boot(work: Path, guest: Path, mem_mib: int) -> VM:
    vm = VM(work)
    try:
        vm.api("PUT", "/boot-source", {"kernel_image_path": str(KERNEL), "initrd_path": str(guest),
                                       "boot_args": "reboot=k panic=1 pci=off quiet"})
        vm.api("PUT", "/machine-config", {"vcpu_count": 1, "mem_size_mib": mem_mib})
        vm.api("PUT", "/vsock", {"guest_cid": 3, "uds_path": "vsock"})
        vm.api("PUT", "/actions", {"action_type": "InstanceStart"})
        vm.ask("count")
    except BaseException:
        vm.stop()  # otherwise the process outlives this program and keeps its memory
        raise
    return vm


def save(vm: VM, folder: Path) -> float:
    """Pause the VM and write its state and all of its memory. Returns seconds."""
    start = time.perf_counter()
    vm.api("PATCH", "/vm", {"state": "Paused"})
    vm.api("PUT", "/snapshot/create", {"snapshot_type": "Full", "snapshot_path": str(folder / "state"),
                                       "mem_file_path": str(folder / "memory")})
    return time.perf_counter() - start


def wake(work: Path, folder: Path) -> VM:
    vm = VM(work)
    try:
        vm.api("PUT", "/snapshot/load", {"snapshot_path": str(folder / "state"), "resume_vm": True,
                                         "mem_backend": {"backend_type": "File", "backend_path": str(folder / "memory")}})
    except BaseException:
        vm.stop()
        raise
    return vm


def cached(path: Path) -> int:
    out = subprocess.run(["fincore", "--bytes", "--raw", "--noheadings", "-o", "RES", path],
                         capture_output=True, text=True, check=True).stdout
    return int(out or 0)


def set_cache(paths: list[Path], warm: bool) -> None:
    """Put files in the page cache, or out of it, and check that it worked."""
    for path in paths:
        for _ in range(50):
            if warm:
                path.read_bytes()
            else:
                with open(path, "rb") as f:
                    os.fsync(f.fileno())
                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            if (cached(path) >= path.stat().st_size) if warm else (cached(path) == 0):
                break
            time.sleep(0.02)
        else:
            raise RuntimeError(f"could not set the cache state of {path}")


@contextlib.contextmanager
def workspace() -> Iterator[tuple[Path, Path]]:
    SCRATCH.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SCRATCH) as name:
        yield Path(name), build_guest(Path(name))


def memory(sizes: tuple[int, ...] = (256, 1024, 4096), touch_mib: int = 50, settle_s: float = 2.0) -> list[dict]:
    rows = []
    with workspace() as (work, guest):
        for size in sizes:
            vm = boot(work, guest, size)
            try:
                row = {"given_mib": size, "host_after_boot": vm.memory(), "guest_free_after_boot": int(vm.ask("mem")) * 1024}
                vm.ask(f"touch {touch_mib}")
                row |= {"host_after_touch": vm.memory(), "guest_free_after_touch": int(vm.ask("mem")) * 1024}
                vm.ask("free")
                time.sleep(settle_s)  # the guest updates its own free-memory count about once a second
                row |= {"host_after_free": vm.memory(), "guest_free_after_free": int(vm.ask("mem")) * 1024}
                vm.ask(f"touch {touch_mib}")
                row["host_after_second_touch"] = vm.memory()
                rows.append(row)
            finally:
                vm.stop()
    return rows


def sleep(size: int = 512, touch_mib: int = 50, asleep_s: float = 3.0) -> dict:
    with workspace() as (work, guest):
        vm = boot(work, guest, size)
        try:
            vm.ask(f"touch {touch_mib}")
            time.sleep(1)
            out = {"given_mib": size, "first_process": vm.proc.pid, "host_before": vm.memory(), "count_before": int(vm.ask("count"))}
            out["save_ms"] = save(vm, work) * 1000
        finally:
            vm.stop()
        out["memory_file_bytes"] = (work / "memory").stat().st_size
        out["memory_file_in_cache_bytes"] = cached(work / "memory")
        out["state_file_bytes"] = (work / "state").stat().st_size
        time.sleep(asleep_s)
        copies: list[VM] = []
        try:
            for name in ("a", "b"):
                copy = wake(work, work)
                copies.append(copy)
                out[f"count_{name}"] = int(copy.ask("count"))
                out[f"clock_behind_{name}_ms"] = time.time() * 1000 - int(copy.ask("time"))
                out[f"host_{name}"] = copy.memory()
                out[f"kernel_random_{name}"], out[f"program_random_{name}"] = copy.ask("random").split()
                out[f"process_{name}"] = copy.proc.pid
            time.sleep(1)
            for name, copy in zip(("a", "b"), copies, strict=True):
                out[f"count_{name}_a_second_later"] = int(copy.ask("count"))
        finally:
            for copy in copies:
                copy.stop()
    return out


def wake_many(rounds: int = 40, size: int = 512, touch_mib: int = 50) -> dict:
    out: dict = {"given_mib": size, "rounds": rounds, "save_ms": [], "cached_ms": [], "uncached_ms": []}
    with workspace() as (work, guest):
        for i in range(3):
            folder = work / f"snap{i}"
            folder.mkdir()
            vm = boot(work, guest, size)
            try:
                vm.ask(f"touch {touch_mib}")
                out["save_ms"].append(save(vm, folder) * 1000)
            finally:
                vm.stop()
        files = [folder / "state", folder / "memory"]
        for i in range(rounds * 2):  # alternate, so a busy moment on the laptop hits both kinds
            kind = "cached" if i % 2 else "uncached"
            set_cache(files, warm=kind == "cached")
            start = time.perf_counter()
            vm = wake(work, folder)
            try:
                vm.ask("count")
                out[f"{kind}_ms"].append((time.perf_counter() - start) * 1000)
            finally:
                vm.stop()
    return out


def main() -> None:
    demos = {"memory": memory, "sleep": sleep, "wake": wake_many}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("demo", choices=demos)
    choice = parser.parse_args().demo
    if not ready():
        raise SystemExit("not ready: run `uv run python setup/fetch.py`, then `uv run python setup/check.py`")
    found = demos[choice]()
    for row in found if isinstance(found, list) else [found]:
        for key, value in row.items():
            if key.startswith(("host_", "guest_")) or key.endswith("_bytes"):
                value = f"{value / MIB:.1f} MiB"
            elif isinstance(value, list):
                ordered = sorted(value)
                value = (f"min {ordered[0]:.1f}  middle {statistics.median(ordered):.1f}  max {ordered[-1]:.1f}   all: "
                         + " ".join(f"{v:.1f}" for v in value))
            elif isinstance(value, float):
                value = f"{value:.1f}"
            print(f"{key:26} {value}")
        print()


if __name__ == "__main__":
    main()
