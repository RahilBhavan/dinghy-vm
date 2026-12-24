"""Small demonstrations of the memory ideas behind waking a VM quickly.

  python demos/pages.py touch     memory is only used when it is touched
  python demos/pages.py life      ask, read, write, write again, give back: what each step costs
  python demos/pages.py restore   read a whole file, or map it and touch a little
  python demos/pages.py cow       two private maps of one file do not disturb each other
  python demos/pages.py share     ten processes share one file, then each changes a little of it
  python demos/pages.py reflink   copy a file by sharing its blocks, or by writing them all again

Linux only. Uses no VM. Files go in .scratch/ (on disk) and are removed afterwards.
"""
from __future__ import annotations

import argparse
import mmap
import multiprocessing
import os
import resource
import subprocess
import tempfile
import time
from pathlib import Path

PAGE = mmap.PAGESIZE
MIB = 1 << 20
SCRATCH = Path(__file__).resolve().parents[1] / ".scratch"


def rss() -> int:
    """Bytes of physical memory currently mapped by this process."""
    return int(Path("/proc/self/statm").read_text().split()[1]) * PAGE


def faults() -> tuple[int, int]:
    use = resource.getrusage(resource.RUSAGE_SELF)
    return use.ru_minflt, use.ru_majflt


def rollup(field: str, pid: int | str = "self") -> int:
    for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1]) * 1024
    raise RuntimeError(f"no {field} in smaps_rollup")


def private_dirty() -> int:
    return rollup("Private_Dirty")


def make_file(size: int) -> Path:
    """A file of random bytes, so that a compressing filesystem cannot shrink it."""
    SCRATCH.mkdir(exist_ok=True)
    fd, name = tempfile.mkstemp(dir=SCRATCH)
    with os.fdopen(fd, "wb") as out:
        for start in range(0, size, MIB):
            out.write(os.urandom(min(MIB, size - start)))
        out.flush()
        os.fsync(out.fileno())
    return Path(name)


def drop_cache(path: Path) -> None:
    """Ask Linux to forget its cached copy of one file. This is a request, not a guarantee."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def touch(size: int = 1024 * MIB, touched_pages: int = 25_600) -> dict:
    rss0, t0 = rss(), time.perf_counter_ns()
    area = mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    reserve_ns, rss1 = time.perf_counter_ns() - t0, rss()
    minor0 = faults()[0]
    for page in range(touched_pages):
        area[page * PAGE] = 1
    out = {"asked_bytes": size, "reserve_us": reserve_ns / 1e3, "rss_after_asking": rss1 - rss0,
           "touched_bytes": touched_pages * PAGE, "rss_after_touching": rss() - rss0,
           "minor_faults": faults()[0] - minor0}
    area.close()
    return out


def life(size: int = 1024 * MIB, pages: int = 25_600) -> dict:
    """Follow the same pages through every stage. Times include Python's own loop."""
    out: dict = {"asked_bytes": size, "used_bytes": pages * PAGE}
    rss0 = rss()

    def stage(name: str, action) -> None:
        minor0, t0 = faults()[0], time.perf_counter_ns()
        action()
        spent = time.perf_counter_ns() - t0
        out[f"{name}_faults"] = faults()[0] - minor0
        out[f"rss_after_{name}"] = rss() - rss0
        out[f"{name}_ns_per_page"] = spent / pages

    def read() -> None:
        out["every_byte_read_was_zero"] = not any(area[page * PAGE] for page in range(pages))

    def write() -> None:
        for page in range(pages):
            area[page * PAGE] = 1

    area = mmap.mmap(-1, size, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
    out["rss_after_asking"] = rss() - rss0
    stage("read", read)
    stage("write", write)
    stage("write_again", write)
    stage("give_back", lambda: area.madvise(mmap.MADV_DONTNEED, 0, pages * PAGE))
    area.close()
    return out


def restore(size: int = 1024 * MIB, touched_pages: int = 2_000) -> dict:
    path = make_file(size)
    step = size // touched_pages // PAGE * PAGE
    out: dict = {"file_bytes": size, "touched_pages": touched_pages}
    try:
        for cache in ("cold", "warm"):
            if cache == "cold":
                drop_cache(path)
            t0 = time.perf_counter_ns()
            with open(path, "rb", buffering=0) as src:
                buf = bytearray(size)
                view, got = memoryview(buf), 0
                while got < size:
                    got += src.readinto(view[got:])
            out[f"read_all_{cache}_ms"] = (time.perf_counter_ns() - t0) / 1e6
            view.release()
            del buf

            if cache == "cold":
                drop_cache(path)
            major0 = faults()[1]
            t0 = time.perf_counter_ns()
            with open(path, "r+b") as src:
                area = mmap.mmap(src.fileno(), size, flags=mmap.MAP_PRIVATE)
            area.madvise(mmap.MADV_RANDOM)
            out[f"map_{cache}_ms"] = (time.perf_counter_ns() - t0) / 1e6
            t0 = time.perf_counter_ns()
            for i in range(touched_pages):
                area[i * step]
            out[f"touch_{cache}_ms"] = (time.perf_counter_ns() - t0) / 1e6
            out[f"major_faults_{cache}"] = faults()[1] - major0
            area.close()
            if cache == "cold":
                path.read_bytes()  # fill the cache for the warm round
    finally:
        path.unlink()
    return out


def cow(size: int = 256 * MIB, written_pages: int = 1_000) -> dict:
    path = make_file(size)
    try:
        with open(path, "r+b") as src:
            first = src.read(1)[0]
            a = mmap.mmap(src.fileno(), size, flags=mmap.MAP_PRIVATE)
            b = mmap.mmap(src.fileno(), size, flags=mmap.MAP_PRIVATE)
        changed = (first + 1) % 256
        for page in range(size // PAGE):  # both read every page
            a[page * PAGE], b[page * PAGE]
        dirty0 = private_dirty()
        for page in range(written_pages):
            a[page * PAGE] = changed
        out = {"file_bytes": size, "written_bytes": written_pages * PAGE,
               "new_private_bytes": private_dirty() - dirty0, "writer_sees_change": a[0] == changed,
               "other_map_unchanged": b[0] == first, "file_unchanged": path.open("rb").read(1)[0] == first}
        a.close()
        b.close()
        return out
    finally:
        path.unlink()


def _sharer(path: Path, size: int, written_pages: int, pipe) -> None:
    """One process: map the file, read all of it, then write to some of it, stopping after each stage."""
    with open(path, "r+b") as src:
        area = mmap.mmap(src.fileno(), size, flags=mmap.MAP_PRIVATE)
    for stage in ("mapped", "read", "written"):
        if stage == "read":
            for page in range(size // PAGE):
                area[page * PAGE]
        if stage == "written":
            for page in range(written_pages):
                area[page * PAGE] = 1
        pipe.send(stage)
        pipe.recv()


def share(size: int = 256 * MIB, processes: int = 10, written_pages: int = 2_560) -> dict:
    """Rss counts a shared page once for every process. Pss splits it between them, so Pss can be added up."""
    path = make_file(size)
    ctx = multiprocessing.get_context("spawn")
    pairs = [ctx.Pipe() for _ in range(processes)]
    workers = [ctx.Process(target=_sharer, args=(path, size, written_pages, far)) for _, far in pairs]
    out: dict = {"file_bytes": size, "processes": processes, "written_each_bytes": written_pages * PAGE}
    try:
        for worker in workers:
            worker.start()
        for _, far in pairs:
            far.close()
        base = {}
        for stage in ("mapped", "read", "written"):
            for near, _ in pairs:
                near.recv()
            for field in ("Rss", "Pss"):
                total = sum(rollup(field, worker.pid) for worker in workers)
                base.setdefault(field, total)
                out[f"{field.lower()}_added_{stage}_bytes"] = total - base[field]
            for near, _ in pairs:
                near.send("go on")
    finally:
        for worker in workers:
            worker.join(5)
            worker.kill()
        path.unlink()
    return out


def reflink(size: int = 256 * MIB) -> dict:
    path = make_file(size)
    out: dict = {"file_bytes": size}
    try:
        for name, how in (("shared_blocks", "always"), ("full_copy", "never")):
            copy = path.with_name(f"{path.name}-{name}")
            try:
                t0 = time.perf_counter_ns()
                subprocess.run(["cp", f"--reflink={how}", path, copy], check=True)
                with open(copy, "rb") as f:
                    os.fsync(f.fileno())
                out[f"{name}_ms"] = (time.perf_counter_ns() - t0) / 1e6
            finally:
                copy.unlink(missing_ok=True)
    finally:
        path.unlink()
    return out


def main() -> None:
    demos = {"touch": touch, "life": life, "restore": restore, "cow": cow, "share": share, "reflink": reflink}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("demo", choices=demos)
    for key, value in demos[parser.parse_args().demo]().items():
        if key.endswith("bytes") or key.startswith("rss"):
            value = f"{value / MIB:.1f} MiB"
        elif isinstance(value, float):
            value = f"{value:.2f}"
        print(f"{key:22} {value}")


if __name__ == "__main__":
    main()
