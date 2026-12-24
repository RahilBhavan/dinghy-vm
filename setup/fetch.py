"""Download the pinned Firecracker and guest kernel into vendor/ and images/, and check their checksums.

  python setup/fetch.py    fetches what is missing or wrong; otherwise it only verifies

The URLs and sha256 values are in pins.json. The archive and kernel values came from an earlier project's pins; the
value for the Firecracker binary was computed from that archive after it matched its pin (December 23, 2026).
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import tarfile
import urllib.request
from pathlib import Path
from typing import IO

ROOT = Path(__file__).resolve().parents[1]
PINS = Path(__file__).with_name("pins.json")


def good(path: Path, sha256: str) -> bool:
    if not path.is_file():
        return False
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == sha256


def install(source: IO[bytes], path: Path, sha256: str, mode: int = 0o644) -> None:
    """Copy a stream to a .part file, and give it its real name only if the checksum is right."""
    part = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(part, "wb") as out:
            while chunk := source.read(1 << 20):
                out.write(chunk)
        if not good(part, sha256):
            raise SystemExit(f"{path.name}: wrong sha256, so it was thrown away. Run this again; "
                             "if it repeats, the download is not the pinned file.")
        part.chmod(mode)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def download(pin: dict, root: Path) -> Path:
    path = root / pin["path"]
    if not good(path, pin["sha256"]):
        path.unlink(missing_ok=True)
        print(f"downloading {pin['url']}")
        with urllib.request.urlopen(pin["url"], timeout=60) as reply:
            install(reply, path, pin["sha256"])
    return path


def fetch(pins: dict, root: Path = ROOT) -> None:
    for pin in pins.values():
        path = root / pin["path"]
        if not good(path, pin["sha256"]):
            path.unlink(missing_ok=True)
            if "archive" in pin:
                # Read the one member we want and choose its destination ourselves, so paths in the archive don't matter.
                with tarfile.open(download(pin["archive"], root)) as tar, tar.extractfile(pin["archive"]["member"]) as f:
                    install(f, path, pin["sha256"], 0o755)
            else:
                download(pin, root)
        print(f"ok  {pin['path']}")


def main() -> None:
    try:
        fetch(json.loads(PINS.read_text()))
    except (OSError, http.client.HTTPException) as error:
        raise SystemExit(f"could not fetch: {error}. Check the network and disk space, then run this again.") from error


if __name__ == "__main__":
    main()
