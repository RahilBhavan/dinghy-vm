"""Check the ideas, not the speeds: timings differ between machines."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from demos import pages
from demos.pages import MIB, PAGE, cow, life, restore, share, touch


def test_memory_is_used_only_when_touched():
    r = touch(size=256 * MIB, touched_pages=4_096)
    assert r["rss_after_asking"] < 2 * MIB
    assert r["touched_bytes"] * 0.9 < r["rss_after_touching"] < 256 * MIB / 2


def test_reading_is_free_but_writing_needs_real_memory():
    r = life(size=64 * MIB, pages=4_096)
    used = 4_096 * PAGE
    assert r["every_byte_read_was_zero"]
    assert r["rss_after_read"] < 2 * MIB
    assert used * 0.9 < r["rss_after_write"] < used * 1.2
    assert r["write_again_faults"] < 100
    assert r["rss_after_give_back"] < 2 * MIB


def test_mapping_a_file_leaves_no_files_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(pages, "SCRATCH", tmp_path)
    r = restore(size=16 * MIB, touched_pages=100)
    assert r["touched_pages"] == 100
    assert not list(tmp_path.iterdir())


def test_private_writes_copy_only_the_written_pages():
    r = cow(size=16 * MIB, written_pages=100)
    assert r["writer_sees_change"] and r["other_map_unchanged"] and r["file_unchanged"]
    assert 100 * PAGE <= r["new_private_bytes"] < 4 * MIB


def test_ten_processes_share_what_they_only_read():
    size = 16 * MIB
    r = share(size=size, processes=4, written_pages=256)
    assert r["rss_added_read_bytes"] > 3.5 * size  # each process appears to hold the whole file
    assert r["pss_added_read_bytes"] < 1.5 * size  # together they hold about one copy
    grew = r["pss_added_written_bytes"] - r["pss_added_read_bytes"]
    assert 0.5 * 4 * 256 * PAGE < grew < 2 * 4 * 256 * PAGE
