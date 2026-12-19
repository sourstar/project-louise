"""An origin's bulk file read from the files cache (app/store/derived.py `staged`).

Operator, 2026-11-15: "Whatever reading is actively ongoing on bulk, you can
use ssd3 as cache", then "Make this kind of ssd3 caching the norm". A file a
pass reads at random — EUR-Lex's Data Dump zips, a seek per member — is read
from a copy in the files cache, made upon need, current only while its size
and time are the origin's, and gone when idle like every files-cache unit;
without a files cache, or without room, the reader stays on the origin."""
from __future__ import annotations

import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import pytest

from app.store import config, derived
from app.acquire import datadump


@pytest.fixture
def caches(tmp_path, monkeypatch):
    fast, files = tmp_path / "ssd5", tmp_path / "ssd3"
    monkeypatch.setattr(config, "CACHE_DIR", fast)
    monkeypatch.setattr(config, "FILES_CACHE_DIR", files)
    monkeypatch.setattr(config, "PUBMED_PACK_DIR", None, raising=False)
    # the files cache's room is the test's, never the machine's: under
    # STAGE_FREE free the copy is declined (as it should be), and every test
    # but the no-room one asserts a copy (2026-11-23: red at 7.3 % free)
    roomy = shutil._ntuple_diskusage(total=1000, used=100, free=900)
    monkeypatch.setattr(derived.shutil, "disk_usage", lambda p: roomy)
    derived._touched.clear()
    return files


def _origin(tmp_path: Path, data: bytes = b"PK-bytes") -> Path:
    o = tmp_path / "tank" / "datadump-it" / "LEG_MTD.zip"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_bytes(data)
    return o


def test_a_bulk_file_is_read_from_its_copy_in_the_files_cache(caches, tmp_path):
    o = _origin(tmp_path)
    said: list[str] = []
    got = derived.staged(o, log=said.append)
    assert got == derived.place(derived.ORIGIN_COPY, o) / o.name
    assert str(got).startswith(str(caches)), "under the files cache, keyed on the origin's identity"
    assert got.read_bytes() == o.read_bytes() and int(got.stat().st_mtime) == int(o.stat().st_mtime)
    assert any("staged in" in s for s in said), said
    said.clear()
    assert derived.staged(o, log=said.append) == got and said == [], "current: no second copy"
    assert not [p for p in got.parent.iterdir() if p.name.endswith(".tmp")]


def test_a_changed_origin_is_copied_again(caches, tmp_path):
    o = _origin(tmp_path)
    first = derived.staged(o)
    o.write_bytes(b"PK-other-and-longer")
    t = time.time() + 5
    os.utime(o, (t, t))
    again = derived.staged(o)
    assert again == first and again.read_bytes() == b"PK-other-and-longer"


def test_no_files_cache_or_no_room_leaves_the_reader_on_the_origin(caches, tmp_path, monkeypatch):
    o = _origin(tmp_path)
    monkeypatch.setattr(config, "FILES_CACHE_DIR", None)
    assert derived.staged(o) == o
    monkeypatch.setattr(config, "FILES_CACHE_DIR", caches)
    full = shutil._ntuple_diskusage(total=1000, used=995, free=5)
    monkeypatch.setattr(derived.shutil, "disk_usage", lambda p: full)
    said: list[str] = []
    assert derived.staged(o, log=said.append) == o
    assert any("not staged" in s and "read from its origin" in s for s in said), said
    assert not (derived.place(derived.ORIGIN_COPY, o) / o.name).exists()


def test_a_missing_origin_or_a_file_already_in_a_cache_is_not_staged(caches, tmp_path):
    gone = tmp_path / "tank" / "nothing.zip"
    assert derived.staged(gone) == gone
    inside = caches / "neuris-snapshot" / "x" / "legislation.zip"
    inside.parent.mkdir(parents=True)
    inside.write_bytes(b"z")
    assert derived.staged(inside) == inside


def test_an_idle_copy_goes_like_every_files_cache_unit(caches, tmp_path):
    o = _origin(tmp_path)
    copy = derived.staged(o)
    unit = copy.parent
    assert (derived.ORIGIN_COPY, unit) in derived.units()
    old = time.time() - derived.IDLE_S - 60
    for p in (unit, copy, derived.stamp_of(unit)):
        if p.exists():
            os.utime(p, (old, old))
    gone = derived.evict_idle()
    assert [g["kind"] for g in gone] == [derived.ORIGIN_COPY] and not unit.exists()
    assert o.exists(), "the origin is never touched"
    assert derived.staged(o).read_bytes() == o.read_bytes(), "made again upon need"


def test_the_data_dump_reads_its_zips_from_the_files_cache(caches, tmp_path):
    folder = tmp_path / "tank" / "datadump-it"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "LEG_IT_FMX.zip", "w") as z:
        z.writestr("u/fmx4/a.xml", b"<a/>")
    with zipfile.ZipFile(folder / "LEG_MTD.zip", "w") as z:
        z.writestr("u/tree_non_inferred.rdf", b"not rdf")
    (folder / datadump.STATEMENT).write_text(json.dumps({"language": "it",
                                                          "created": "2026-11-08T01:00:00+01:00"}))
    dumps = datadump.Dumps(tmp_path / "tank", log=lambda *_: None)
    dump = dumps.for_language("it")
    assert dump is not None and len(dump.zips) == 2
    assert all(Path(z.filename).parent.parent == caches / derived.ORIGIN_COPY for z in dump.zips), \
        [z.filename for z in dump.zips]
    dumps.mtd_tree("u")
    assert all(str(z.filename).startswith(str(caches)) for z in dumps._mtd)


# ---- the copy is never made inside a pool child, and a killed copy resumes -------------
#
# München, 2026-12-08: wikipedia's isolated parts (app/engines/parallel.py `_isolated`,
# a 130 s bound each) each began the whole 27 GB copy of enwiki's dump, were
# killed at ~7.5 GB, and the next began from zero — the build never ended.


@pytest.fixture
def room(monkeypatch):
    big = shutil._ntuple_diskusage(total=1 << 40, used=1 << 30, free=(1 << 40) - (1 << 30))
    monkeypatch.setattr(derived.shutil, "disk_usage", lambda p: big)


def kw_is_file(f) -> bool:
    return hasattr(f, "name") and str(f.name).endswith(".copier.log")


def test_a_pool_child_starts_a_copier_and_reads_the_origin(caches, tmp_path, monkeypatch):
    o = _origin(tmp_path)
    monkeypatch.setattr(derived, "_in_pool_child", lambda: True)
    started: list[list[str]] = []
    outs: list = []
    import subprocess
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: (started.append(args), outs.append(kw["stdout"])))
    derived._copiers.clear()
    assert derived.staged(o) == o, "the child reads the origin, never copies"
    assert outs[0] not in (subprocess.DEVNULL, None) and kw_is_file(outs[0])
    assert derived.staged(o) == o
    assert len(started) == 1 and started[0][-3:] == ["app.store.derived", "stage", str(o)][-3:], started
    copy = derived.place(derived.ORIGIN_COPY, o) / o.name
    assert derived.copier_log(copy).exists(), "its lines go to a file beside the copy"
    assert not (derived.place(derived.ORIGIN_COPY, o) / o.name).exists()


def test_a_pool_child_starts_no_copier_while_one_holds_the_lock(caches, tmp_path, monkeypatch):
    import fcntl
    import subprocess
    o = _origin(tmp_path)
    monkeypatch.setattr(derived, "_in_pool_child", lambda: True)
    started: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: started.append(args))
    derived._copiers.clear()
    copy = derived.place(derived.ORIGIN_COPY, o) / o.name
    copy.parent.mkdir(parents=True, exist_ok=True)
    with open(copy.with_name(copy.name + ".lock"), "a+b") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert derived.staged(o) == o and started == []


def test_a_pool_child_reads_a_current_copy(caches, tmp_path, monkeypatch):
    o = _origin(tmp_path)
    copy = derived.staged(o)
    monkeypatch.setattr(derived, "_in_pool_child", lambda: True)
    assert derived.staged(o) == copy


def test_a_killed_copy_resumes_from_its_bytes(caches, room, tmp_path):
    data = os.urandom(3 * 1024 * 1024 + 17)
    o = _origin(tmp_path, data)
    copy = derived.place(derived.ORIGIN_COPY, o) / o.name
    copy.parent.mkdir(parents=True, exist_ok=True)
    partial = copy.with_name(copy.name + derived.PARTIAL)
    partial.write_bytes(data[:2 * 1024 * 1024])
    partial.with_name(partial.name + ".json").write_text(
        json.dumps(derived._identity(o.stat())))
    said: list[str] = []
    assert derived.staged(o, log=said.append) == copy
    assert copy.read_bytes() == data and int(copy.stat().st_mtime) == int(o.stat().st_mtime)
    assert any("resumed" in s for s in said), said
    assert not partial.exists() and not partial.with_name(partial.name + ".json").exists()


@pytest.mark.parametrize("why", ["other-version", "wrong-bytes"])
def test_a_partial_of_another_version_or_wrong_bytes_starts_again(caches, room, tmp_path, why):
    data = os.urandom(2 * 1024 * 1024)
    o = _origin(tmp_path, data)
    copy = derived.place(derived.ORIGIN_COPY, o) / o.name
    copy.parent.mkdir(parents=True, exist_ok=True)
    partial = copy.with_name(copy.name + derived.PARTIAL)
    meta = derived._identity(o.stat())
    if why == "other-version":
        partial.write_bytes(data[:1024 * 1024])
        meta["mtime_ns"] += 1
    else:
        partial.write_bytes(b"x" * (1024 * 1024))
    partial.with_name(partial.name + ".json").write_text(json.dumps(meta))
    said: list[str] = []
    assert derived.staged(o, log=said.append) == copy and copy.read_bytes() == data
    assert not any("resumed" in s for s in said), said


def test_the_detached_copier_makes_the_copy(caches, room, tmp_path, monkeypatch):
    # its entry point, run as `python -m app.derived stage <origin>` runs it
    # (in-process: the files cache's room is the test's, never the machine's)
    import runpy
    import sys
    import warnings
    o = _origin(tmp_path, b"bulk" * 1000)
    assert derived.COPIER[:2] == ("-m", "app.derived")
    monkeypatch.setattr(sys, "argv", ["app/store/derived.py", *derived.COPIER[2:], str(o)])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)     # app.store.derived is already imported
        runpy.run_module("app.store.derived", run_name="__main__")
    copy = derived.place(derived.ORIGIN_COPY, o) / o.name
    assert copy.read_bytes() == o.read_bytes()


# ---- a copy is current by the origin's identity, not size + whole second ----------------
# (architecture's review, 2026-12-09, under CLAUDE.md "a file's change is judged by
# its content": `_current` compared size and int(mtime))


def test_an_origin_rewritten_within_the_same_second_at_the_same_size_is_copied_again(caches, tmp_path):
    o = _origin(tmp_path, b"version-A")
    t = int(time.time()) - 100
    os.utime(o, ns=(t * 10**9 + 100, t * 10**9 + 100))
    first = derived.staged(o)
    assert derived._identity_file(first).exists(), "its origin's identity recorded beside it"
    o.write_bytes(b"version-B")                                  # same size
    os.utime(o, ns=(t * 10**9 + 900, t * 10**9 + 900))           # same whole second
    assert derived.staged(o).read_bytes() == b"version-B"


def test_a_copy_without_its_identity_record_is_copied_again(caches, tmp_path):
    o = _origin(tmp_path, b"bulk")
    copy = derived.staged(o)
    derived._identity_file(copy).unlink()          # a copy made before the record
    copy.write_bytes(b"BULK")                      # same size, same time: undecidable
    os.utime(copy, ns=(o.stat().st_atime_ns, o.stat().st_mtime_ns))
    said: list[str] = []
    assert derived.staged(o, log=said.append) == copy and copy.read_bytes() == b"bulk"
    assert any("staged in" in s for s in said), said
