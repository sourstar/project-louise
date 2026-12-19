"""A unit that is a directory (EUR-Lex's tree units) weighs the bytes of its
files, never the directory's own st_size, which ZFS reports as its count of
entries (eurlex5-nemo-1024's kept-copy check, 2026-12-17: 9,234 units
weighed at 47,988 "bytes", so the 256 MiB bound took them all)."""
from __future__ import annotations

from types import SimpleNamespace

from app.engines import plugin_io


def test_a_directory_unit_weighs_its_files(tmp_path):
    unit = tmp_path / "lang=it" / "2004" / "32004R0001"
    (unit / "figs").mkdir(parents=True)
    (unit / "tree.json").write_bytes(b"x" * 1000)
    (unit / "32004R0001.fmx4.xml").write_bytes(b"y" * 70_000)
    (unit / "figs" / "a.tif").write_bytes(b"z" * 5_000)
    plugin = SimpleNamespace()
    name, size = plugin_io.origin_unit(plugin, "lang=it/2004/32004R0001", tmp_path)
    assert name == "lang=it/2004/32004R0001"
    assert size == 76_000


def test_a_file_unit_and_a_missing_one_are_as_before(tmp_path):
    (tmp_path / "a.xml").write_bytes(b"x" * 123)
    plugin = SimpleNamespace()
    assert plugin_io.origin_unit(plugin, "a.xml#m1", tmp_path) == ("a.xml", 123)
    assert plugin_io.origin_unit(plugin, "gone.xml", tmp_path) == ("gone.xml", None)
