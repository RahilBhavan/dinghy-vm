"""Setup must never leave a wrong file under a real name. Everything here is local: file:// URLs and a local server."""
import hashlib
import io
import json
import socket
import sys
import tarfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "setup")]
import check
import fetch

from demos.vm import FIRECRACKER, KERNEL

KERNEL_BYTES, BINARY_BYTES = b"kernel" * 1000, b"binary" * 1000


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def published(tmp_path):
    """A kernel and an archive on "the server", and pins that match them."""
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel").write_bytes(KERNEL_BYTES)
    with tarfile.open(source / "release.tgz", "w:gz") as tar:
        member = tarfile.TarInfo("release/firecracker")
        member.size = len(BINARY_BYTES)
        tar.addfile(member, io.BytesIO(BINARY_BYTES))
    archive = {"path": "vendor/release.tgz", "url": (source / "release.tgz").as_uri(),
               "sha256": digest((source / "release.tgz").read_bytes()), "member": "release/firecracker"}
    return {"firecracker": {"path": "vendor/firecracker", "sha256": digest(BINARY_BYTES), "archive": archive},
            "kernel": {"path": "images/kernel", "sha256": digest(KERNEL_BYTES), "url": (source / "kernel").as_uri()}}


def files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_second_run_downloads_nothing(tmp_path, published):
    root = tmp_path / "repo"
    fetch.fetch(published, root)
    assert (root / "vendor/firecracker").read_bytes() == BINARY_BYTES
    assert (root / "vendor/firecracker").stat().st_mode & 0o111
    assert (root / "images/kernel").read_bytes() == KERNEL_BYTES
    for path in (tmp_path / "source").iterdir():
        path.unlink()  # any download now would fail
    fetch.fetch(published, root)


def test_damaged_files_are_replaced(tmp_path, published):
    root = tmp_path / "repo"
    fetch.fetch(published, root)
    (root / "images/kernel").write_bytes(b"damaged")
    (root / "vendor/firecracker").write_bytes(b"damaged")
    fetch.fetch(published, root)
    assert (root / "images/kernel").read_bytes() == KERNEL_BYTES
    assert (root / "vendor/firecracker").read_bytes() == BINARY_BYTES


def test_wrong_checksum_leaves_nothing(tmp_path, published):
    published["kernel"]["sha256"] = digest(b"something else")
    with pytest.raises(SystemExit, match="wrong sha256"):
        fetch.fetch({"kernel": published["kernel"]}, tmp_path / "repo")
    assert files(tmp_path / "repo") == []


def test_server_that_hangs_up_early_leaves_nothing(tmp_path, published):
    with socket.create_server(("127.0.0.1", 0)) as server:
        def answer() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(KERNEL_BYTES) + KERNEL_BYTES[:100])

        thread = threading.Thread(target=answer)
        thread.start()
        published["kernel"]["url"] = f"http://127.0.0.1:{server.getsockname()[1]}/kernel"
        with pytest.raises(SystemExit, match="wrong sha256"):
            fetch.fetch({"kernel": published["kernel"]}, tmp_path / "repo")
        thread.join()
    assert files(tmp_path / "repo") == []


def test_interrupted_copy_leaves_nothing(tmp_path):
    class Interrupted(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise KeyboardInterrupt
            return super().read(100)

    with pytest.raises(KeyboardInterrupt):
        fetch.install(Interrupted(KERNEL_BYTES), tmp_path / "kernel", digest(KERNEL_BYTES))
    assert files(tmp_path) == []


def test_check_reports_a_missing_or_damaged_file(tmp_path, published):
    def pinned() -> list[bool]:
        return [present for what, present, _ in check.checks(tmp_path, published) if "sha256" in what]

    assert pinned() == [False, False]
    fetch.fetch(published, tmp_path)
    assert pinned() == [True, True]
    (tmp_path / "images/kernel").write_bytes(b"damaged")
    assert pinned() == [True, False]


def test_the_demo_uses_the_pinned_files():
    pins = json.loads(fetch.PINS.read_text())
    assert [FIRECRACKER, KERNEL] == [ROOT / pins[name]["path"] for name in ("firecracker", "kernel")]
