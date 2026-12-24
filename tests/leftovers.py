"""What did a run leave behind? Step 1 of docs/design.md is done when the answer is "nothing" after 100 rounds."""
from __future__ import annotations

import os
from pathlib import Path


def leftovers(folder: Path) -> list[str]:
    """Firecracker processes that work in `folder` or name it, our own unreaped children, and files in `folder`."""
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            name, state, parent = (proc / "comm").read_text(), *(proc / "stat").read_text().rsplit(") ", 1)[1].split()[:2]
            if not name.startswith("firecracker"):
                continue
            if state == "Z":
                ours = int(parent) == os.getpid()
            else:  # a deleted working folder still reads as "<path> (deleted)"
                ours = f"{folder}/" in f"{os.readlink(proc / 'cwd')}/ {(proc / 'cmdline').read_text()}"
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue  # it ended while we looked, or it belongs to another user
        if ours:
            found.append(f"process {proc.name}{' (zombie)' if state == 'Z' else ''}")
    return found + sorted(f"file {path.relative_to(folder)}" for path in folder.rglob("*"))
