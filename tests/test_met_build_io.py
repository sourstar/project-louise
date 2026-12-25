"""met.next's records build read every image FIVE times, one reader at a time
(München, 2026-12-02: "planned 15000 documents" in 29 min, 1.9 % CPU, ~20 MB/s
from tank): the plan fetched and parsed each object (two reads) to learn its
slice, "all"; the build's fetch read each image only to see it was there, and
parse read it again; the container pass read the plates one at a time.

Now: the plan answers a one-slice scheme from the row (no fetch, no parse);
parse names the figures from what fetch learnt reading them (one read, the
origin-coverage rule kept); the container pass reads a plugin's separate
plate files PLATE_READERS at a time, one plate a read."""
from __future__ import annotations

import hashlib
import shutil
import threading
import time
from pathlib import Path

import pytest

from app.pack import build as pack_build
from app.pack import slicing
from app.plugins.met import SOURCE
from tests.origin_coverage import files_read

CORPUS = Path(__file__).parent / "fixtures" / "met" / "corpus"


def _refs(root):
    from app.plugins.base import DiscoverState
    return {int(r.native_id): r for r in SOURCE.discover(DiscoverState(corpus_root=root))}


def test_a_one_slice_scheme_is_planned_from_the_row_alone():
    row = {"native_id": "436535", "path": "/x/objects/0436/436535/object.json", "lang": None}
    assert slicing.slice_hint("met", row) == "all"
    assert slicing.slice_hint("a-plugin-with-no-scheme", row) == slicing.scheme_for("met").slice_of(None, 1)
    assert slicing.slice_hint("wikisource", row) is None, "a scheme that slices by the record still parses"


def test_the_plan_never_fetches_a_one_slice_plugin(monkeypatch):
    from app.engines import plugin_io
    monkeypatch.setattr(plugin_io, "canonical_doc", lambda *a: pytest.fail("the plan parsed a document"))
    page = [{"uid": "met:1", "native_id": "1", "path": "p", "lang": None, "in_scope": 1, "error": None}]
    rows, skipped = pack_build._plan_rows(page, SOURCE, "met", slicing.scheme_for("met"), None)
    assert rows == [("met:1", "all", 1)] and skipped == []


def test_parse_names_the_figures_from_what_fetch_read(tmp_path):
    root = tmp_path / "c"
    shutil.copytree(CORPUS, root)
    for ref in _refs(root).values():
        raw, fetched = files_read(SOURCE.fetch, ref)
        doc, parsed = files_read(SOURCE.parse, raw)
        unit = Path(ref.locator).parent.resolve()
        assert not [p for p in parsed if unit in p.parents], "parse read an image fetch had read"
        # a RawDoc made elsewhere (records-vs-origin, a test) still gets its figures, read
        from app.plugins.base import RawDoc
        plain = SOURCE.parse(RawDoc(ref=raw.ref, raw_hash=raw.raw_hash, path=raw.path, data=raw.data))
        assert plain.figures == doc.figures
        for f in doc.figures:
            data = (unit / f.href).read_bytes()
            assert (f.sha256, f.bytes) == (hashlib.sha256(data).hexdigest(), len(data))


class _Plates:
    """A plugin whose plates are separate files, each read slowly."""
    source_id = "fake"
    PLATE_READERS = 4

    def __init__(self, data: dict[str, bytes], fail: str | None = None):
        self.data, self.fail = data, fail
        self.lock, self.now, self.most, self.calls = threading.Lock(), 0, 0, []

    def read_figures(self, path, native_id, hrefs):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.calls.append(dict(hrefs))
        time.sleep(0.02)
        with self.lock:
            self.now -= 1
        if self.fail in hrefs.values():
            raise OSError("unreadable")
        return {h: self.data[href] for h, href in hrefs.items()}


def _plates(n_records=6, per=3):
    data, plates = {}, {}
    for r in range(n_records):
        row = {"uid": f"fake:{r}", "path": f"/u/{r}", "native_id": str(r)}
        for k in range(per):
            raw = f"plate {r}.{k}".encode() * 50
            href = f"{r}-{k}.jpg"
            data[href] = raw
            plates[hashlib.sha256(raw).hexdigest()] = (row, href)
    return data, plates


def test_the_plates_are_read_in_threads_one_plate_a_read_and_land_whole(tmp_path):
    from app.hold import figures as fig_mod
    data, plates = _plates()
    plugin = _Plates(data)
    pack_build._write_figures(plugin, tmp_path / "pack", "all", 1, plates, lambda *_: None)
    container = fig_mod.path_for(tmp_path / "pack", "all", 1)
    assert fig_mod.verify(container) == (len(plates), [])
    for h, (_row, href) in plates.items():
        assert fig_mod.read_figure(container, h) == data[href]
    assert 1 < plugin.most <= plugin.PLATE_READERS, "several at once, never more than declared"
    assert all(len(c) == 1 for c in plugin.calls), "one plate a read: never a whole record held"


def test_a_plate_that_cannot_be_read_names_its_record(tmp_path):
    data, plates = _plates()
    with pytest.raises(ValueError, match=r"^fake:4: the record names 3 plate\(s\)"):
        pack_build._write_figures(_Plates(data, fail="4-1.jpg"), tmp_path / "pack", "all", 1, plates,
                                  lambda *_: None)
    assert not [p for p in (tmp_path / "pack").rglob("*") if p.is_file()], "nothing left behind"


def test_a_plugin_that_says_nothing_stays_serial(tmp_path):
    data, plates = _plates(n_records=3)
    plugin = _Plates(data)
    plugin.PLATE_READERS = 1
    pack_build._write_figures(plugin, tmp_path / "pack", "all", 1, plates, lambda *_: None)
    assert plugin.most == 1 and [len(c) for c in plugin.calls] == [3, 3, 3], "one read a record, as before"


def test_a_build_line_says_when(capsys):
    import re

    from app.hold import records as rec
    rec._say("[pack build] all: shard 1 written")
    out = capsys.readouterr().out
    assert re.fullmatch(r"\d\d:\d\d:\d\dZ \[pack build\] all: shard 1 written\n", out), out


# ---- the plates read once (app/pack/plate_cache.py) -------------------------

@pytest.fixture(autouse=True)
def _room(monkeypatch):
    """Any free space will do here: the floor (FREE of the drive) is the
    node's, and a test machine's disk may sit below it."""
    from app.pack import plate_cache
    monkeypatch.setattr(plate_cache, "FREE", 0.0)


def test_a_plate_is_not_kept_without_room(tmp_path, monkeypatch):
    from app.pack import plate_cache
    monkeypatch.setattr(plate_cache, "FREE", 1.0)
    assert plate_cache.put(tmp_path / "kept", "ab" * 32, b"x") is False

def test_a_kept_plate_is_given_back_only_whole(tmp_path):
    from app.pack import plate_cache
    d = tmp_path / "kept"
    data = b"plate" * 100
    h = hashlib.sha256(data).hexdigest()
    assert plate_cache.get(d, h) is None
    assert plate_cache.put(d, h, data) and plate_cache.get(d, h) == data
    assert plate_cache.get(d, "sha256:" + h) == data, "a prefixed name is the same plate"
    (d / h[:2] / h).write_bytes(b"damaged")
    assert plate_cache.get(d, h) is None, "bytes that are not the plate are never given"
    plate_cache.drop(d, [h])
    assert not (d / h[:2] / h).exists()
    plate_cache.put(d, h, data)
    plate_cache.clear(d)
    assert not d.exists()
    assert plate_cache.get(None, h) is None and plate_cache.keep_record(None, {}, {h: "x"}, None) == 0


def test_the_parse_keeps_a_records_plates_one_read_each(tmp_path):
    from app.pack import plate_cache
    data, plates = _plates(n_records=1, per=3)
    plugin = _Plates(data)
    plugin.PLATE_CACHE = True
    (row, _href), = {v[0]["uid"]: v for v in plates.values()}.values()
    wanted = {h: href for h, (_r, href) in plates.items()}
    d = tmp_path / "kept"
    assert plate_cache.keep_record(plugin, row, wanted, d) == 3
    assert [len(c) for c in plugin.calls] == [1, 1, 1], "one plate a read, never a record's at once"
    assert plate_cache.keep_record(plugin, row, wanted, d) == 3 and len(plugin.calls) == 3, "kept: not read again"
    plugin.PLATE_CACHE = False
    assert plate_cache.keep_record(plugin, row, wanted, tmp_path / "other") == 0, "a plugin that does not ask"


@pytest.mark.parametrize("readers", [1, 4])
def test_the_container_is_written_from_the_kept_plates_and_they_go(tmp_path, readers):
    from app.hold import figures as fig_mod
    from app.pack import plate_cache
    data, plates = _plates(n_records=3, per=2)
    d = tmp_path / "kept"
    hashes = sorted(plates)
    for h in hashes[1:]:
        plate_cache.put(d, h, data[plates[h][1]])
    (d / hashes[1][:2] / hashes[1]).write_bytes(b"damaged")       # read from the origin instead
    plugin = _Plates(data)
    plugin.PLATE_READERS = readers
    pack_build._write_figures(plugin, tmp_path / "pack", "all", 1, plates, lambda *_: None, d)
    container = fig_mod.path_for(tmp_path / "pack", "all", 1)
    assert fig_mod.verify(container) == (len(plates), [])
    read = {h for c in plugin.calls for h in c}
    assert read == {hashes[0], hashes[1]}, "only the plates not kept whole are read from the origin"
    assert not [p for p in d.rglob("*") if p.is_file()], "the container holds them: the kept ones go"


def test_met_asks_for_its_plates_kept():
    assert SOURCE.PLATE_CACHE is True and SOURCE.PLATE_READERS > 1


def test_the_readers_hash_and_compress_and_the_container_is_the_serial_ones_bytes(tmp_path):
    """München, 2026-12-24 (the Louvre's update): the plates were read in eight
    threads but hashed and compressed on one, 0.15 of a core. Now each reader
    verifies and compresses its own plate (`figures.frame_of`); the container
    is byte for byte the serial path's."""
    from app.hold import figures as fig_mod
    data, plates = _plates()
    on = set()

    real = fig_mod.frame_of

    def frame_of(key, plate):
        on.add(threading.current_thread().name)
        return real(key, plate)
    threaded = _Plates(data)
    import unittest.mock as um
    with um.patch.object(fig_mod, "frame_of", frame_of):
        pack_build._write_figures(threaded, tmp_path / "t", "all", 1, plates, lambda *_: None)
    assert on and all(n.startswith("plate-read") for n in on), on
    serial = _Plates(data)
    serial.PLATE_READERS = 1
    pack_build._write_figures(serial, tmp_path / "s", "all", 1, plates, lambda *_: None)
    assert fig_mod.path_for(tmp_path / "t", "all", 1).read_bytes() == \
        fig_mod.path_for(tmp_path / "s", "all", 1).read_bytes()


def test_a_reader_refuses_a_plate_that_is_not_the_one_named(tmp_path):
    from app.hold import figures as fig_mod
    with pytest.raises(fig_mod.FigureError, match="disagree"):
        fig_mod.frame_of("0" * 64, b"not it")


def test_two_parts_write_their_containers_at_once_by_default(monkeypatch):
    from app.store import config
    assert pack_build.figure_writers() == 2
    monkeypatch.setattr(config, "FIGURE_WRITERS", 0)
    assert pack_build.figure_writers() == 1


def test_the_spool_lives_on_the_fast_cache_where_it_has_room(tmp_path, monkeypatch):
    """München, 2026-12-25 (the Met's update): origin, spool and container on
    one vdev at 88 % util while the fast cache sat idle. The spool goes under
    the build's plate cache where that drive keeps the reserve free above the
    plates' floor; else beside the pack, as before. The container's bytes do
    not depend on where it was spooled."""
    import shutil as sh
    from app.hold import figures as fig_mod
    from app.pack import plate_cache
    from app.store import config
    data, plates = _plates()
    where = []
    real = fig_mod.FrameSpool.__init__

    def init(self, directory):
        where.append(Path(directory))
        real(self, directory)
    monkeypatch.setattr(fig_mod.FrameSpool, "__init__", init)
    d = tmp_path / "kept"
    monkeypatch.setattr(config, "FIGURE_SPOOL_RESERVE_GIB", 0.0)
    pack_build._write_figures(_Plates(data), tmp_path / "a", "all", 1, plates, lambda *_: None, d)
    assert where[-1] == d / plate_cache.SPOOL
    total = sh.disk_usage(tmp_path).total
    monkeypatch.setattr(config, "FIGURE_SPOOL_RESERVE_GIB", total / 2 ** 30)   # never that much free
    pack_build._write_figures(_Plates(data), tmp_path / "b", "all", 1, plates, lambda *_: None, d)
    assert where[-1] == fig_mod.container_dir(tmp_path / "b", "all")
    pack_build._write_figures(_Plates(data), tmp_path / "c", "all", 1, plates, lambda *_: None, None)
    assert where[-1] == fig_mod.container_dir(tmp_path / "c", "all"), "no plate cache: beside the pack"
    a, b = (fig_mod.path_for(tmp_path / x, "all", 1).read_bytes() for x in "ab")
    assert a == b
    assert not [p for p in (d / plate_cache.SPOOL).rglob("*") if p.is_file()], "nothing left behind"
