"""Say whether this machine can run the VM demos, and how to fix what is missing. It changes nothing.

  python setup/check.py    exit code 0 if ready, 1 if not
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

from fetch import PINS, ROOT, good

# Assumed needs: the README's 2.5 GB of memory, and disk for the three 512 MiB snapshots of `vm.py wake` with room over.
NEED_MEMORY_GIB = 2.5
NEED_DISK_GIB = 2.0
GIB = 1 << 30


def links_static() -> bool:
    if not shutil.which("gcc"):
        return False
    program = "#include <pthread.h>\n#include <stdio.h>\nint main(void) { puts(\"\"); return 0; }\n"
    return subprocess.run(["gcc", "-static", "-pthread", "-x", "c", "-", "-o", "/dev/null"], input=program,
                          text=True, capture_output=True, check=False).returncode == 0


def available_memory() -> int:
    try:
        lines = Path("/proc/meminfo").read_text().splitlines()
    except OSError:
        return 0
    return next((int(line.split()[1]) * 1024 for line in lines if line.startswith("MemAvailable:")), 0)


def checks(root: Path = ROOT, pins: dict | None = None) -> list[tuple[str, bool, str]]:
    """One (what, present, how to fix) row for each thing the VM demos need."""
    pins = pins or json.loads(PINS.read_text())
    memory, disk = available_memory(), shutil.disk_usage(root).free
    rows = [
        ("Linux on x86_64", (platform.system(), platform.machine()) == ("Linux", "x86_64"),
         "use an x86_64 Linux machine; the pinned files run nowhere else"),
        ("read and write access to /dev/kvm", os.access("/dev/kvm", os.R_OK | os.W_OK),
         ("if /dev/kvm is missing, turn on virtualization in the firmware; if it exists, run "
          "`sudo usermod -aG kvm $USER` and log in again")),
        ("gcc", bool(shutil.which("gcc")), "install the gcc package"),
        ("gcc can link a static program", links_static(),
         "install the static C library (Debian and Ubuntu: libc6-dev; Fedora: glibc-static; Arch: glibc)"),
        ("cpio", bool(shutil.which("cpio")), "install the cpio package"),
        ("fincore", bool(shutil.which("fincore")),
         "install util-linux-extra (Debian and Ubuntu) or util-linux (Fedora and Arch)"),
    ]
    rows += [(f"{pin['path']} with the right sha256", good(root / pin["path"], pin["sha256"]),
              "run `uv run python setup/fetch.py`") for pin in pins.values()]
    rows += [
        (f"{NEED_MEMORY_GIB} GiB of free memory (has {memory / GIB:.1f})", memory >= NEED_MEMORY_GIB * GIB,
         "close some programs"),
        (f"{NEED_DISK_GIB} GiB of free disk (has {disk / GIB:.1f})", disk >= NEED_DISK_GIB * GIB,
         "free some space on the disk that holds this repository"),
    ]
    return rows


def main() -> int:
    rows = checks()
    for what, present, fix in rows:
        print(f"ok       {what}" if present else f"MISSING  {what}\n         fix: {fix}")
    ready = all(present for _, present, _ in rows)
    print("Ready." if ready else "Not ready.")
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
