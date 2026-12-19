"""tests/test_plugins_wikidata_source.py — the Wikidata plugin's pack, label
table and source (docs/notes/wikidata-build-plan.md §2): one streaming pass
writes the pack in chunk files and the label table, resumable at a chunk
without re-parsing; discover yields every entity that is not a scholarly
article, fetch returns the entity's own line bytes, parse the record with
one text section per language and the whole entity in `extra`."""
import bz2
import hashlib
import json
from pathlib import Path

import pytest

from app.engines import parallel
from app.plugins.base import DiscoverState
from app.plugins.wikidata import dump as dump_mod, ids, pack, textify
from app.plugins.wikidata.source import WikidataSource, WikidataSourceV3, find_dumps, split_locator


@pytest.fixture(autouse=True)
def _files_cache_floor_not_this_tests(monkeypatch):
    """The files cache's free-space floor (derived.STAGE_FREE, 10 % of the
    disk) is tests/test_derived_staged.py's. Here it read THIS machine's
    disk: a run that filled it past 90 % skipped the copy these tests read
    (2026-11-22, a sandbox at 11 % free). A copy still has to fit."""
    from app.store import derived
    monkeypatch.setattr(derived, "STAGE_FREE", 0.0)

FIXTURES = Path(__file__).parent / "fixtures" / "wikidata-mini"


def entity_lines() -> list[bytes]:
    lines = []
    for name in ("entities.jsonl", "dump-sample.jsonl"):
        for l in (FIXTURES / name).read_bytes().split(b"\n"):
            l = l.strip()
            if l and l not in (b"[", b"]"):
                lines.append(l[:-1] if l.endswith(b",") else l)
    return lines                      # Q42, Q5, Q33010486 (a scholarly article), P31, Q2711, Q3331


def a_dump(root: Path, date: str = "20261012", lines=None) -> Path:
    lines = entity_lines() if lines is None else lines
    d = root / "wikidatawiki" / "entities" / date
    d.mkdir(parents=True, exist_ok=True)
    body = b"[\n" + b",\n".join(lines) + b"\n]\n"
    p = d / f"wikidata-{date}-all.json.bz2"
    p.write_bytes(bz2.compress(body))
    return p


@pytest.fixture(autouse=True)
def _fresh():
    pack.reset_caches()
    yield
    pack.reset_caches()


def test_the_pass_writes_the_pack_in_chunks_and_the_label_table(tmp_path):
    dump = a_dump(tmp_path)
    said = []
    meta = pack.build(dump, languages=("en", "fr"), log=said.append, chunk=4)
    assert meta["complete"] and meta["entities"] == 6 and meta["chunks"] == 2 and meta["pruned"] == 1
    files = pack.chunk_files(dump)
    assert [p.name for p in files] == ["00000.parquet", "00001.parquet"]
    t = pack.index_columns(files[0])
    assert t.column("id").to_pylist() == ["Q42", "Q5", "Q33010486", "P31"]
    assert t.column("kind").to_pylist() == ["item", "item", "item", "property"]
    assert t.column("native_id").to_pylist() == ["42", "5", "33010486", str(ids.PROPERTY_BASE + 31)]
    assert t.column("pruned").to_pylist() == [False, False, True, False], "the scholarly article is pruned"
    assert pack.line(dump, 5) == entity_lines()[5], "the line's own bytes"
    assert pack.line(dump, 0) == entity_lines()[0]
    labels = pack.labels(dump)
    assert labels("Q42", "en") == "Douglas Adams" and labels("P31", "en") == "instance of"
    assert labels("Q3331", "fr") == "tunnel de la Croix-Rousse" and labels("Q3331", "de") is None, \
        "only the languages asked (and mul) are in the table"
    assert labels("Q33010486", "en"), "a pruned entity's label is still there: others name it"
    assert pack.is_complete(dump, ("en", "fr")) and not pack.is_complete(dump, ("en",))
    assert pack.build(dump, languages=("en", "fr"), chunk=4) == meta, "complete: nothing to do"


def test_a_stopped_pass_resumes_at_the_chunk_without_parsing_what_it_has(tmp_path, monkeypatch):
    dump = a_dump(tmp_path)
    calls = {"n": 0}
    meta = pack.build(dump, languages=("en",), chunk=2, stop=lambda: True)
    assert not meta["complete"] and meta["chunks"] == 1 and meta["entities"] == 2
    assert [p.name for p in pack.chunk_files(dump)] == ["00000.parquet"]
    with pytest.raises(pack.PackError, match="same"):
        pack.build(dump, languages=("en",), chunk=3)          # a resume keeps the chunk it started with
    # the resume skips two lines unparsed: count the json loads
    real = json.loads

    def counting(s, *a, **k):
        if isinstance(s, (bytes, bytearray)):          # an entity line; meta.json is read as str
            calls["n"] += 1
        return real(s, *a, **k)
    monkeypatch.setattr(dump_mod.json, "loads", counting)
    real_finish = pack._finish

    def finish(*a, **k):
        # the passes after the chunks (names, class tree, families) parse what
        # they need from the pack's own lines: not the chunk pass counted here
        monkeypatch.setattr(dump_mod.json, "loads", real)
        return real_finish(*a, **k)
    monkeypatch.setattr(pack, "_finish", finish)
    meta = pack.build(dump, languages=("en",), chunk=2)
    assert meta["complete"] and meta["chunks"] == 3 and meta["entities"] == 6
    assert calls["n"] == 4, "the two entities of the complete chunk were skipped, not parsed"
    assert [pack.line(dump, i)[:20] for i in range(6)] == [l[:20] for l in entity_lines()]


def test_a_truncated_dump_builds_no_complete_pack(tmp_path):
    lines = entity_lines()
    d = tmp_path / "wikidatawiki" / "entities" / "20261012"
    d.mkdir(parents=True)
    p = d / "wikidata-20261012-all.json.bz2"
    p.write_bytes(bz2.compress(b"[\n" + b",\n".join(lines[:3]) + b",\n"))      # cut before the end
    with pytest.raises(pack.PackError, match="truncated"):
        pack.build(p, languages=("en",), chunk=2)
    assert not pack.is_complete(p, ("en",))
    assert [q.name for q in pack.chunk_files(p)] == ["00000.parquet"], "the complete chunk is kept for the resume"


# ---- the pass on several processes (the operator, 2026-10-20: "squeeze everything from the cpu") ----

def _pack_bytes(dump: Path) -> dict:
    """Everything a pack is: its meta, each chunk file's bytes, the label rows."""
    import sqlite3
    d = pack.pack_dir(dump)
    meta = json.loads((d / "meta.json").read_text())
    meta.pop("mtime_ns"), meta.pop("size")            # two dumps' own signatures
    con = sqlite3.connect(d / "labels.sqlite")
    labels = con.execute("SELECT id, lang, label FROM label ORDER BY id, lang").fetchall()
    names = con.execute("SELECT id, lang, label FROM name ORDER BY id").fetchall()
    con.close()
    return {"meta": meta, "labels": labels, "names": names,
            "chunks": {p.name: p.read_bytes() for p in sorted(d.glob("*.parquet"))},
            "stray": sorted(p.name for p in d.glob("*.tmp"))}


@pytest.mark.parametrize("chunk", [2, 4, 6, 7])
def test_the_parallel_pass_writes_the_serial_pass_byte_for_byte(tmp_path, chunk):
    serial = a_dump(tmp_path / "serial")
    parallel = a_dump(tmp_path / "parallel")
    m1 = pack.build(serial, languages=("en", "fr"), chunk=chunk, workers=1)
    said = []
    m2 = pack.build(parallel, languages=("en", "fr"), chunk=chunk, workers=3, log=said.append)
    assert m2["complete"] and m2["entities"] == m1["entities"] == 6 and m2["pruned"] == m1["pruned"] == 1
    a, b = _pack_bytes(serial), _pack_bytes(parallel)
    assert a["meta"] == b["meta"] and a["labels"] == b["labels"] and a["names"] == b["names"]
    assert a["chunks"] == b["chunks"], "every chunk file the same bytes"
    assert b["stray"] == [], "no tmp file left"
    assert any("3 processes" in m for m in said), "the chunk pass's last line (the names follow it)"


# ---- the node profile's cores (app/store/cpu_limit.py, operator 2026-10-27) ---------------------------

def _profile(monkeypatch, *cores):
    """node_profile.active scripted: the n-th look answers cores[n] (the last
    for ever after), every look a fresh read, a pause looking every 5 ms."""
    from app.store import cpu_limit, node_profile
    from app.store.node_profile import Active, GpuLevel, Profile
    looks = {"n": 0}

    def active(now=None):
        c = cores[min(looks["n"], len(cores) - 1)]
        looks["n"] += 1
        return Active(Profile("quiet" if c == 0 else "day", c, "full"), GpuLevel("full"), None, None)
    monkeypatch.setattr(node_profile, "active", active)
    monkeypatch.setattr(cpu_limit, "TTL_S", 0.0)
    monkeypatch.setattr(cpu_limit, "PAUSE_TICK_S", 0.005)
    cpu_limit.reset()
    return looks


class _CountingPool:
    """ProcessPoolExecutor's stand-in on threads (a monkeypatch cannot reach
    a spawned child): counts the jobs running at once. The pool's OWN
    initializer runs once in-process; what only a child does is not run in
    the test's process: `parallel.child_start`'s parent watch (a thread that
    lives as long as the process — eight of them spun in every later test
    that made `time.sleep` a no-op, the vega gate 2.7 s → 30 min a test,
    2026-11-18) and the children's nice (+10 on pytest itself, every pool)."""
    import threading as _t
    peak = 0
    #: a job waits (≤ 0.25 s) until this many run at once: a LOWER bound on
    #: the jobs in flight then measures the pool, not whether the next
    #: submission outran a 10 ms sleep on a loaded machine (the node,
    #: 2026-11-01, the same pattern in the parse pool's test)
    hold_until: int | None = None

    def __init__(self, max_workers, mp_context=None, initializer=None, initargs=()):
        from concurrent.futures import ThreadPoolExecutor
        self._ex = ThreadPoolExecutor(max_workers=max_workers)
        self._lock, self._now = self._t.Lock(), 0
        if initializer is parallel.child_start:
            initializer, initargs = initargs[0], initargs[1:]
        if initializer is not None and initializer is not pack._child_nice:
            initializer(*initargs)

    def submit(self, fn, *args):
        def run():
            import time
            with self._lock:
                self._now += 1
                type(self).peak = max(type(self).peak, self._now)
            try:
                if type(self).hold_until is not None:
                    deadline = time.monotonic() + 0.25
                    while type(self).peak < type(self).hold_until and time.monotonic() < deadline:
                        time.sleep(0.001)
                time.sleep(0.01)
                return fn(*args)
            finally:
                with self._lock:
                    self._now -= 1
        return self._ex.submit(run)

    def shutdown(self, wait=True, cancel_futures=False):
        self._ex.shutdown(wait=wait, cancel_futures=cancel_futures)


def test_the_pack_pass_runs_no_more_than_the_profile_s_cores(tmp_path, monkeypatch):
    """Four workers, a profile of one core: one slice, one chunk file at a
    time, in the entity pass and in the passes over the chunk files; the
    pack is the serial one."""
    serial = a_dump(tmp_path / "serial")
    limited = a_dump(tmp_path / "limited")
    pack.build(serial, languages=("en", "fr"), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    monkeypatch.setattr(pack, "ProcessPoolExecutor", _CountingPool)
    # the codes and names initializers nice their child: here, the test
    monkeypatch.setattr(pack, "_child_nice", lambda: None)
    _CountingPool.peak = 0
    _profile(monkeypatch, 1)
    assert pack.build(limited, languages=("en", "fr"), chunk=2, workers=4)["complete"]
    assert _CountingPool.peak == 1
    assert _pack_bytes(limited) == _pack_bytes(serial)
    # unlimited, the same pool runs several at once (the measure measures)
    again = a_dump(tmp_path / "again")
    _CountingPool.peak = 0
    _profile(monkeypatch, None)
    monkeypatch.setattr(_CountingPool, "hold_until", 2)
    pack.build(again, languages=("en", "fr"), chunk=2, workers=4)
    assert _CountingPool.peak > 1


def test_the_pack_pass_under_a_changing_profile_writes_the_serial_bytes(tmp_path, monkeypatch):
    """Real children, the profile going 3 -> 0 (paused) -> 1 -> 2 through the
    pass: every chunk file, label and name the serial pass's."""
    serial = a_dump(tmp_path / "serial")
    changing = a_dump(tmp_path / "changing")
    pack.build(serial, languages=("en", "fr"), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    looks = _profile(monkeypatch, 3, 3, 0, 0, 0, 0, 1, 1, 2)
    said: list[str] = []
    meta = pack.build(changing, languages=("en", "fr"), chunk=2, workers=3, log=said.append)
    assert meta["complete"]
    assert any("paused" in m for m in said) and any(": 1 core" in m for m in said), said
    assert looks["n"] >= 9
    assert _pack_bytes(changing) == _pack_bytes(serial)


def test_a_stop_while_the_profile_pauses_the_pack_resumes_losing_nothing(tmp_path, monkeypatch):
    serial = a_dump(tmp_path / "serial")
    paused = a_dump(tmp_path / "paused")
    pack.build(serial, languages=("en",), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    _profile(monkeypatch, 2, 2, 2, 0)
    import threading
    stop = threading.Event()
    real = pack.cpu_limit.wait_while_paused

    def waiting(s=None, watch=None):
        stop.set()                         # SIGTERM arrives during the pause
        return real(s, watch)
    monkeypatch.setattr(pack.cpu_limit, "wait_while_paused", waiting)
    meta = pack.build(paused, languages=("en",), chunk=2, workers=2, stop=stop.is_set)
    assert not meta["complete"] and 1 <= meta["chunks"] < 3, meta
    assert not list(pack.pack_dir(paused).glob("*.tmp")), "no uncommitted file left"
    monkeypatch.undo()
    from app.store import cpu_limit
    cpu_limit.reset()
    assert pack.build(paused, languages=("en",), chunk=2, workers=2)["complete"]
    assert _pack_bytes(paused) == _pack_bytes(serial)


def test_a_stopped_parallel_pass_resumes_at_its_last_committed_chunk(tmp_path):
    serial = a_dump(tmp_path / "serial")
    parallel = a_dump(tmp_path / "parallel")
    pack.build(serial, languages=("en",), chunk=2, workers=1)
    meta = pack.build(parallel, languages=("en",), chunk=2, workers=2, stop=lambda: True)
    assert not meta["complete"] and meta["chunks"] == 1 and meta["entities"] == 2, \
        "stopped after the first commit, as the serial pass stops"
    assert [p.name for p in pack.chunk_files(parallel)] == ["00000.parquet"]
    assert not list(pack.pack_dir(parallel).glob("*.tmp")), "the uncommitted chunk's tmp is gone"
    meta = pack.build(parallel, languages=("en",), chunk=2, workers=2)
    assert meta["complete"] and meta["chunks"] == 3
    assert _pack_bytes(parallel) == _pack_bytes(serial)



def test_a_resume_s_skip_asks_its_stop_and_ends_there(tmp_path, monkeypatch):
    """2026-12-07: a pack pass resumed after 19,000,000 entities skipped for
    11 min 41 s, and the node's pause waited 7 min for it, since the skip
    asked nothing. Now it is asked every SKIP_STOP_EVERY lines: nothing is
    yielded after it, and the result says it was stopped, not truncated."""
    monkeypatch.setattr(dump_mod, "SKIP_STOP_EVERY", 2)
    dump = a_dump(tmp_path)
    asked = []

    def stop() -> bool:
        asked.append(True)
        return len(asked) >= 2                  # the second look
    for reader in (dump_mod.iter_lines, dump_mod.iter_entities):
        asked.clear()
        result = dump_mod.ReadResult()
        with dump_mod.open_dump(dump) as stream:
            got = list(reader(stream, result=result, skip=5, stop=stop))
        assert got == [] and result.stopped and not result.complete and len(asked) == 2
    # no stop, or one that never asks: the skip is what it was
    result = dump_mod.ReadResult()
    with dump_mod.open_dump(dump) as stream:
        got = list(dump_mod.iter_lines(stream, result=result, skip=4, stop=lambda: False))
    assert [i for i, _ in got] == [4, 5] and result.complete and not result.stopped


@pytest.mark.parametrize("workers", [1, 2])
def test_a_stop_during_the_resume_s_skip_ends_the_pass_before_its_next_chunk(tmp_path, monkeypatch, workers):
    """A pause during the skip ends the pass AT the skip: no chunk is
    parsed after it (the chunk boundary was the first place the stop was
    asked before), nothing is raised, and the next resume builds the same
    pack as an uninterrupted pass."""
    monkeypatch.setattr(dump_mod, "SKIP_STOP_EVERY", 1)
    serial = a_dump(tmp_path / "serial")
    dump = a_dump(tmp_path / "stopped")
    pack.build(serial, languages=("en",), chunk=2, workers=1)
    meta = pack.build(dump, languages=("en",), chunk=2, workers=workers, stop=lambda: True)
    assert meta["chunks"] == 1
    meta = pack.build(dump, languages=("en",), chunk=2, workers=workers, stop=lambda: True)
    assert not meta["complete"] and meta["chunks"] == 1 and meta["entities"] == 2, \
        "stopped in the skip: the second chunk was not parsed"
    assert [p.name for p in pack.chunk_files(dump)] == ["00000.parquet"]
    meta = pack.build(dump, languages=("en",), chunk=2, workers=workers)
    assert meta["complete"] and meta["chunks"] == 3
    assert _pack_bytes(dump) == _pack_bytes(serial)

def test_a_truncated_dump_stops_the_parallel_pass_with_its_complete_chunks_kept(tmp_path):
    lines = entity_lines()
    d = tmp_path / "wikidatawiki" / "entities" / "20261012"
    d.mkdir(parents=True)
    p = d / "wikidata-20261012-all.json.bz2"
    p.write_bytes(bz2.compress(b"[\n" + b",\n".join(lines[:5]) + b",\n"))
    with pytest.raises(pack.PackError, match="truncated"):
        pack.build(p, languages=("en",), chunk=2, workers=2)
    assert not pack.is_complete(p, ("en",))
    assert [q.name for q in pack.chunk_files(p)] == ["00000.parquet", "00001.parquet"]


def test_a_line_that_is_not_json_is_the_dumps_error_on_the_parallel_pass_too(tmp_path):
    lines = entity_lines()
    dump = a_dump(tmp_path, lines=lines[:3] + [b'{"id": "Q9", broken'] + lines[3:])
    with pytest.raises(dump_mod.DumpError, match="entity 3: not JSON"):
        pack.build(dump, languages=("en",), chunk=2, workers=2)
    assert [q.name for q in pack.chunk_files(dump)] == ["00000.parquet"], "the chunks before it committed"


def test_a_chunk_written_whole_before_a_failed_one_is_committed_whatever_the_timing(tmp_path, monkeypatch):
    """The race the deploy's tests met (2026-12-07): chunk 0's file written,
    not yet committed, when chunk 1's slice raised — the error was raised
    first and chunk 0's file deleted with the uncommitted ones. Forced here:
    the reader looks only once chunk 1's writer has failed."""
    import time

    class Inbox:
        def __init__(self, owner):
            self.owner, self.q = owner, __import__("queue").SimpleQueue()

        def put(self, item):
            self.q.put(item)
            if item is pack._END and self.owner.chunk_no == 1:
                until = time.monotonic() + 60
                while not (self.owner.future is not None and self.owner.future.done()):
                    assert time.monotonic() < until, "chunk 1's writer never ended"
                    time.sleep(0.01)

        def get(self, timeout=None):
            return self.q.get(timeout=timeout)

    class Writing(pack._Writing):
        __slots__ = ()

        def __init__(self, chunk_no):
            super().__init__(chunk_no)
            self.inbox = Inbox(self)

    monkeypatch.setattr(pack, "_Writing", Writing)
    lines = entity_lines()
    dump = a_dump(tmp_path, lines=lines[:3] + [b'{"id": "Q9", broken'] + lines[3:])
    with pytest.raises(dump_mod.DumpError, match="entity 3: not JSON"):
        pack.build(dump, languages=("en",), chunk=2, workers=2)
    assert [q.name for q in pack.chunk_files(dump)] == ["00000.parquet"], "chunk 0 was complete: committed"
    assert pack.read_meta(dump)["chunks"] == 1


def test_iter_lines_frames_the_dump_as_iter_entities_does(tmp_path):
    dump = a_dump(tmp_path)
    for skip in (0, 2, 6):
        with dump_mod.open_dump(dump) as f:
            want = [(e.index, e.raw) for e in dump_mod.iter_entities(f, skip=skip)]
        r = dump_mod.ReadResult()
        with dump_mod.open_dump(dump) as f:
            got = list(dump_mod.iter_lines(f, skip=skip, result=r))
        assert got == want and r.complete


def test_lbzip2_on_the_path_decompresses_the_same_bytes(tmp_path, monkeypatch):
    """A stand-in `lbzip2` (python's bz2 behind its flags) on the PATH: the
    pass reads its stdout and writes the same pack as the serial pass."""
    import sys
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    called = tmp_path / "called"
    (bin_dir / "lbzip2").write_text(
        f"#!{sys.executable}\nimport bz2, sys, pathlib\n"
        f"pathlib.Path({str(called)!r}).write_text(' '.join(sys.argv[1:]))\n"
        "sys.stdout.buffer.write(bz2.decompress(open(sys.argv[-1], 'rb').read()))\n")
    (bin_dir / "lbzip2").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{__import__('os').environ['PATH']}")
    serial = a_dump(tmp_path / "serial")
    parallel = a_dump(tmp_path / "parallel")
    pack.build(serial, languages=("en",), chunk=4, workers=1)
    assert pack.build(parallel, languages=("en",), chunk=4, workers=2)["complete"]
    assert called.read_text().startswith("-d -c -n 2 "), "lbzip2 was asked, with the pass's processes"
    assert _pack_bytes(parallel) == _pack_bytes(serial)


def test_slices_are_reassembled_as_one_from_pylist_would_cut_them(tmp_path):
    """A chunk's `line` column past Arrow's 2 GiB binary limit is cut by
    `from_pylist` at the value that would overflow, and the Parquet pages
    follow the cut (node, 2026-10-20: chunk 00000 at row 61,707). The slices'
    table is cut by the same rule; here with a small limit."""
    assert pack._split_points([5, 5, 5], limit=10) == [2], "a value that would pass the limit starts a chunk"
    assert pack._split_points([10, 1], limit=10) == [1], "a value that reaches it exactly stays"
    assert pack._split_points([3] * 4, limit=100) == []
    rows = [{"index": i, "id": f"Q{i}", "kind": "item", "native_id": str(i), "modified": "",
             "lastrevid": i, "pruned": False, "line": b"x" * (3 + i % 4)} for i in range(40)]
    slices = [pack.pa.Table.from_pylist(rows[i:i + 7], schema=pack.SCHEMA) for i in range(0, 40, 7)]
    whole = pack._as_serial_table(slices)
    assert [c.num_chunks for c in whole.columns] == [1] * 8, "under the limit: one chunk a column"
    assert whole.equals(pack.pa.Table.from_pylist(rows, schema=pack.SCHEMA))
    cut = pack._as_serial_table(slices, limit=50)
    lengths = [len(r["line"]) for r in rows]
    want = pack._split_points(lengths, limit=50)
    got = list(__import__("itertools").accumulate(len(c) for c in cut.column("line").chunks))[:-1]
    assert got == want and cut.equals(whole), "cut where the rule cuts, the same content"
    pack._write_chunk(whole, tmp_path / "a.parquet")
    pack._write_slices(slices, tmp_path / "b.parquet")
    assert (tmp_path / "a.parquet").read_bytes() == (tmp_path / "b.parquet").read_bytes()


def test_with_a_cache_the_pack_lives_there_keyed_on_the_dumps_resolved_path(tmp_path, monkeypatch):
    """The operator, 2026-10-20: a cache folder on a fast drive. The pack and
    its label table go to `<CACHE_DIR>/wikidata-pack/<path key>/<dump name>/`;
    unset, beside the dump as before."""
    dump = a_dump(tmp_path / "origin")
    assert pack.pack_dir(dump) == dump.parent / ".pack" / dump.name, "no cache: beside the dump"
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "nvme")
    d = pack.pack_dir(dump)
    assert d.is_relative_to(tmp_path / "nvme" / "wikidata-pack") and d.name == dump.name
    other = a_dump(tmp_path / "elsewhere")
    assert other.name == dump.name and pack.pack_dir(other) != d, "the same name in another place: another pack"
    link = tmp_path / "linked"
    link.symlink_to(dump.parent.parent.parent.parent, target_is_directory=True)
    via = link / dump.relative_to(dump.parent.parent.parent.parent)
    assert pack.pack_dir(via) == d, "the same file through a link: the same pack"
    meta = pack.build(dump, languages=("en",), chunk=4, workers=1)
    assert meta["complete"] and (d / "meta.json").is_file() and (d / "labels.sqlite").is_file()
    assert not (dump.parent / ".pack").exists(), "nothing written beside the dump"
    assert pack.labels(dump)("Q42", "en") == "Douglas Adams"


def test_a_pack_built_beside_the_dump_is_adopted_into_the_cache_and_resumes_there(tmp_path, monkeypatch):
    """The node built a third of the pack beside the dump on tank before the
    cache existed: set the cache, and the next pass copies it over and goes on
    from its last chunk — nothing rebuilt (RULE 1)."""
    dump = a_dump(tmp_path / "origin")
    first = pack.build(dump, languages=("en",), chunk=2, workers=1, stop=lambda: True)
    assert not first["complete"] and first["chunks"] == 1
    beside = dump.parent / ".pack" / dump.name
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "nvme")
    said = []
    calls = {"n": 0}
    real = json.loads

    def counting(s, *a, **k):
        if isinstance(s, (bytes, bytearray)):
            calls["n"] += 1
        return real(s, *a, **k)
    monkeypatch.setattr(dump_mod.json, "loads", counting)
    real_finish = pack._finish

    def finish(*a, **k):
        monkeypatch.setattr(dump_mod.json, "loads", real)     # the passes after the chunks: not counted
        return real_finish(*a, **k)
    monkeypatch.setattr(pack, "_finish", finish)
    meta = pack.build(dump, languages=("en",), chunk=2, workers=1, log=said.append)
    assert meta["complete"] and meta["chunks"] == 3
    assert calls["n"] == 4, "resumed after the adopted chunk: its two entities were not parsed again"
    assert any("adopted into the fast drive" in s for s in said)
    assert (pack.pack_dir(dump) / "00000.parquet").read_bytes() == (beside / "00000.parquet").read_bytes()
    assert (beside / "meta.json").is_file(), "the copy beside the dump is left for the operator"
    assert pack.is_complete(dump, ("en",))


def test_reads_stay_beside_the_dump_until_the_adopted_pack_has_landed(tmp_path, monkeypatch):
    """2026-10-20: the fts stage read the fast drive while the ~100 GB copy
    ran, and two documents were marked "not in its pack". The pack is read
    where it IS: beside the dump until the copy's rename lands, then there;
    a pack file missing where it is read is the node's condition — deferred
    (PlatformMissing), across the parse pool too — never the entity's."""
    from app.engines import parallel
    from app.node import worker_deferrals
    from app.format.chunking import PlatformMissing
    dump = a_dump(tmp_path / "origin")
    pack.build(dump, languages=("en",), chunk=2, workers=1)
    beside = dump.parent / ".pack" / dump.name
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "nvme")
    target = pack._target(dump)
    assert target != beside and pack.pack_dir(dump) == beside, "not adopted yet: read beside"
    target.mkdir(parents=True)                         # a place being filled holds no meta.json
    assert pack.pack_dir(dump) == beside
    target.rmdir()
    assert pack.adopt_beside(dump) and pack.pack_dir(dump) == target, "landed: read there"
    src = WikidataSource(languages=("en",))
    ref = next(iter(src.discover(DiscoverState(corpus_root=tmp_path, state_dir=_state(tmp_path)))))
    (target / "00000.parquet").unlink()               # before any read: a chunk read once is cached
    with pytest.raises(PlatformMissing):
        src.fetch(ref)
    with pytest.raises(PlatformMissing) as crossed:
        parallel.raise_for({"type": "PlatformMissing", "msg": "the pack cannot be read"})
    assert worker_deferrals.platform_missing(crossed.value), "the worker defers what crossed the pool"


def _label_rows(path):
    import sqlite3
    con = sqlite3.connect(path)
    try:
        return {t: con.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall()
                for t in ("label", "language", "name", "subclass")}
    finally:
        con.close()


def test_with_two_caches_the_chunks_go_to_the_files_one_and_the_label_table_to_the_fast_one(tmp_path,
                                                                                             monkeypatch):
    """Operator, 2026-11-14: "2 caches, one for fast mmap operations ... and
    one for ... a decompressed corpus archive to be parsed". The chunk files
    are the decompressed dump a parse streams through; the label table is read
    at random, ~15 lookups a document: the fast cache's."""
    dump = a_dump(tmp_path / "origin")
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "ssd5")
    monkeypatch.setattr(pack.config, "FILES_CACHE_DIR", tmp_path / "ssd3")
    pack.reset_caches()
    meta = pack.build(dump, languages=("en",), chunk=4, workers=1)
    d, labels = pack.pack_dir(dump), pack.labels_path(dump)
    assert meta["complete"] and d.is_relative_to(tmp_path / "ssd3" / "wikidata-pack")
    assert labels.is_relative_to(tmp_path / "ssd5" / "wikidata-labels") and labels.is_file()
    assert not (d / "labels.sqlite").exists(), "one place for the table, never two"
    assert pack.is_complete(dump, ("en",)) and pack.labels(dump)("Q42", "en") == "Douglas Adams"
    assert pack.language_codes(dump) is not None


def test_a_label_table_left_in_the_pack_is_carried_to_the_fast_cache_once(tmp_path, monkeypatch):
    """A pack built before the files cache existed, its folder copied there by
    the operator with its label table inside: the next scan's build carries
    the table to the fast cache — SQLite's backup, the same rows, no pass over
    the dump — and removes the old copy; until then a reader DEFERS."""
    from app.format.chunking import PlatformMissing
    dump = a_dump(tmp_path / "origin")
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "ssd5")
    monkeypatch.setattr(pack.config, "FILES_CACHE_DIR", None)
    pack.reset_caches()
    pack.build(dump, languages=("en",), chunk=2, workers=1)
    old = pack.pack_dir(dump)
    rows = _label_rows(old / "labels.sqlite")
    chunks = {p.name: p.read_bytes() for p in old.glob("*.parquet")}
    import shutil
    shutil.copytree(tmp_path / "ssd5" / "wikidata-pack", tmp_path / "ssd3" / "wikidata-pack")   # the operator's copy
    monkeypatch.setattr(pack.config, "FILES_CACHE_DIR", tmp_path / "ssd3")
    pack.reset_caches()
    moved = pack.pack_dir(dump)
    assert moved.is_relative_to(tmp_path / "ssd3") and (moved / "labels.sqlite").is_file()
    assert not pack.labels_path(dump).exists() and not pack.is_complete(dump, ("en",))
    with pytest.raises(PlatformMissing):
        pack.labels(dump)("Q42", "en")
    pack.reset_caches()
    calls = {"n": 0}
    real = json.loads

    def counting(s, *a, **k):
        if isinstance(s, (bytes, bytearray)):
            calls["n"] += 1
        return real(s, *a, **k)
    monkeypatch.setattr(dump_mod.json, "loads", counting)
    said = []
    meta = pack.build(dump, languages=("en",), chunk=2, workers=1, log=said.append)
    assert meta["complete"] and calls["n"] == 0, "no pass over the dump"
    assert any("label table carried to" in m for m in said)
    assert _label_rows(pack.labels_path(dump)) == rows, "the same rows"
    assert not (moved / "labels.sqlite").exists() and not (moved / "labels.sqlite-wal").exists(), \
        "the old copy gone: no configuration reads a stale one"
    assert {p.name: p.read_bytes() for p in moved.glob("*.parquet")} == chunks
    assert pack.is_complete(dump, ("en",)) and pack.labels(dump)("Q42", "en") == "Douglas Adams"
    assert pack.build(dump, languages=("en",), chunk=2, workers=1, log=said.append) == meta
    assert sum("label table carried" in m for m in said) == 1, "once"


def test_a_pack_with_chunks_and_no_label_table_is_refused_never_written_on(tmp_path, monkeypatch):
    """Writing on would give an empty table to a pack whose first chunks named
    labels — a wrong pack that passes every check; starting over would cost
    the whole pass. Refused in plain words, the pack left as it is."""
    dump = a_dump(tmp_path / "origin")
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "ssd5")
    monkeypatch.setattr(pack.config, "FILES_CACHE_DIR", tmp_path / "ssd3")
    pack.reset_caches()
    first = pack.build(dump, languages=("en",), chunk=2, workers=1, stop=lambda: True)
    assert not first["complete"] and first["chunks"] == 1
    pack.labels_path(dump).unlink()
    with pytest.raises(pack.PackError, match="no label table"):
        pack.build(dump, languages=("en",), chunk=2, workers=1)
    assert (pack.pack_dir(dump) / "00000.parquet").is_file(), "nothing removed"


def test_an_idle_pack_goes_with_its_label_table_and_comes_back_upon_need(tmp_path, monkeypatch):
    """Operator, 2026-11-14: the caches built from the source downloads,
    "only upon need". An idle pack goes whole, its label table with it; a
    reader then defers and asks for it (`want`), the evictor leaves the
    asked-for place alone, and the next scan builds it again although the
    dump is unchanged — discovering nothing new."""
    import time

    from app.store import derived
    from app.format.chunking import PlatformMissing
    dump = a_dump(tmp_path / "origin")
    monkeypatch.setattr(pack.config, "CACHE_DIR", tmp_path / "ssd5")
    monkeypatch.setattr(pack.config, "FILES_CACHE_DIR", tmp_path / "ssd3")
    monkeypatch.setattr(pack.config, "PUBMED_PACK_DIR", None)
    pack.reset_caches()
    src = WikidataSource(languages=("en",))
    state = DiscoverState(corpus_root=tmp_path / "origin", state_dir=_state(tmp_path))
    assert list(src.discover(state)), "the first scan builds the pack and finds every entity"
    assert list(src.discover(state)) == [], "unchanged: nothing"
    d, labels = pack.pack_dir(dump), pack.labels_path(dump)
    rows = _label_rows(labels)
    later = time.time() + 2 * 86400
    gone = derived.evict_idle(now=later)
    assert [r["kind"] for r in gone] == ["wikidata-pack"] and not d.exists() and not labels.exists()
    pack.reset_caches()
    with pytest.raises(PlatformMissing):
        pack.labels(dump)("Q42", "en")
    assert pack.wanted(dump)
    assert derived.evict_idle(now=later + 86400) == [], "asked for: left alone"
    assert list(src.discover(state)) == [], "built again, nothing new discovered"
    assert pack.is_complete(dump, ("en",)) and not pack.wanted(dump)
    assert _label_rows(pack.labels_path(dump)) == rows, "the same table"
    assert pack.labels(dump)("Q42", "en") == "Douglas Adams"


def _state(tmp_path):
    d = tmp_path / "state"
    d.mkdir(exist_ok=True)
    return d


def test_the_pass_follows_the_parse_pools_size(monkeypatch):
    monkeypatch.setattr(pack.config, "PARSE_PROCESSES", 11)
    assert pack.processes() == 11
    monkeypatch.setattr(pack.config, "PARSE_PROCESSES", 1)
    assert pack.processes() == 1, "the test suite's serial path"
    monkeypatch.setattr(pack, "_parallel_failed", True)
    monkeypatch.setattr(pack.config, "PARSE_PROCESSES", 11)
    assert pack.processes() == 1, "after a failed pool, this process goes serial"


def test_the_scan_s_stop_reaches_the_pack_pass(tmp_path, monkeypatch):
    """The pass discover runs is hours on the node: it ends at a chunk on the
    scan's stop (SIGTERM, the node's mode), and so does a profile's pause in it."""
    import threading
    a_dump(tmp_path)
    seen = {}

    def build(dump, **kw):
        seen["stop"] = kw.get("stop")
        return {"complete": False}
    monkeypatch.setattr(pack, "build", build)
    stop = threading.Event()
    state = DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state", stop=stop)
    (tmp_path / "state").mkdir()
    refs = list(WikidataSource(languages=("en",)).discover(state))
    assert refs and refs[0].scope == "container"
    assert seen["stop"] is not None and seen["stop"]() is False
    stop.set()
    assert seen["stop"]() is True


def test_discover_fetch_and_parse_over_the_pack(tmp_path):
    dump = a_dump(tmp_path)
    src = WikidataSource(languages=("en", "fr"))
    state = DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state")
    (tmp_path / "state").mkdir()
    refs = list(src.discover(state))
    assert [r.native_id for r in refs] == ["42", "5", str(ids.PROPERTY_BASE + 31), "2711", "3331"], \
        "every entity but the scholarly article, in dump order"
    assert all(r.scope == "document" and r.error is None for r in refs)
    assert refs[0].locator == f"{dump}#0" and split_locator(refs[-1].locator) == (dump, 5)
    assert refs[-1].extra == {"modified": "2025-08-21T18:18:41Z"}
    raw = src.fetch(refs[-1])
    assert raw.data == entity_lines()[5]
    assert raw.raw_hash == hashlib.blake2b(raw.data, digest_size=16).hexdigest()
    doc = src.parse(raw)
    assert doc.uid == "wikidata:3331" and doc.title == "tunnel de la Croix-Rousse" and doc.language == "mul"
    assert doc.keys == ["wikidata:Q2354973", "wikidata:Q3331"], \
        "itself and what it is an instance of, sorted by bytes (09 §9.5; parser 4)"
    assert WikidataSourceV3(languages=("en", "fr")).parse(raw).keys == ["wikidata:Q3331", "wikidata:Q2354973"], \
        "parser 3, kept: itself, then what it is an instance of"
    assert [lang for lang, _ in doc.sections] == ["en", "fr"]
    labels = pack.labels(dump)
    assert doc.sections[0][1] == textify.entity_text(json.loads(raw.data), "en", labels)
    assert "19 April 1952" not in doc.sections[0][1], "P1619 has no label in this small table: its claim is left out"
    assert doc.sections[0][1].startswith("tunnel de la Croix-Rousse, road tunnel in Lyon. Attributes include:\n- ")
    assert "instance of: Q2354973" in doc.sections[0][1], "a value the table has no label for is its id"
    assert doc.extra["id"] == "Q3331" and doc.extra["claims"]["P625"][0]["mainsnak"]["datavalue"]["value"]["latitude"] == 45.772677777778
    assert doc.extra["sitelinks"]["commonswiki"]["title"] == "Category:Tunnel de la Croix-Rousse", "kept whole (invariant 11)"
    assert doc.date is None and doc.creators == [] and doc.subjects == []
    # a property is a record too
    p31 = src.parse(src.fetch(refs[2]))
    assert p31.uid == f"wikidata:{ids.PROPERTY_BASE + 31}" and p31.keys[0] == "wikidata:P31"
    assert p31.title == "instance of"
    # the second scan skips the unchanged dump by its cursor
    assert list(src.discover(DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state"))) == []


def test_the_pack_beside_a_dump_is_never_taken_for_a_dump(tmp_path):
    """The pack is a directory named after its dump, under `.pack/` beside it
    (the node, 2026-10-21: discovery opened it as the newest dump and said the
    dump was truncated)."""
    from app.plugins.wikidata import pack
    dump = a_dump(tmp_path, "20261012")
    (dump.parent / pack.PACK_DIRNAME / dump.name).mkdir(parents=True)
    (dump.parent / pack.PACK_DIRNAME / dump.name / "meta.json").write_text("{}")
    assert find_dumps(tmp_path) == [dump]
    assert find_dumps(tmp_path, "20261012") == [dump]


def test_the_pinned_snapshot_alone_is_read_and_a_bad_dump_is_one_container_error(tmp_path):
    older = a_dump(tmp_path, "20261001", lines=entity_lines()[:2])
    newer = a_dump(tmp_path, "20261012")
    assert find_dumps(tmp_path) == [newer, older] and find_dumps(tmp_path, "20261001") == [older]
    src = WikidataSource()
    refs = list(src.discover(DiscoverState(corpus_root=tmp_path, snapshot="20261001")))
    assert [r.native_id for r in refs] == ["42", "5"]
    refs = list(src.discover(DiscoverState(corpus_root=tmp_path)))
    assert len(refs) == 5, "unpinned: the newest dump alone"
    broken = tmp_path / "wikidatawiki" / "entities" / "20261020"
    broken.mkdir(parents=True)
    (broken / "wikidata-20261020-all.json.bz2").write_bytes(b"not bz2 at all")
    refs = list(src.discover(DiscoverState(corpus_root=tmp_path, snapshot="20261020")))
    assert len(refs) == 1 and refs[0].scope == "container" and "not usable" in refs[0].error


def test_parse_adds_a_history_section_after_the_language_s_text(tmp_path):
    """Parser 2 (operator, 2026-10-24): what the best-rank filter drops, as a
    section `en:history` after the English text, which stays byte for byte;
    an entity whose filter drops nothing has no such section."""
    extra = [b'{"type":"property","id":"P137","datatype":"wikibase-item","labels":{"en":{"language":"en",'
             b'"value":"operator"}},"claims":{}}',
             b'{"type":"property","id":"P582","datatype":"time","labels":{"en":{"language":"en",'
             b'"value":"end time"},"fr":{"language":"fr","value":"date de fin"}},"claims":{}}',
             b'{"type":"item","id":"Q2874","labels":{"en":{"language":"en","value":"Grand Lyon"}},"claims":{}}']
    dump = a_dump(tmp_path, lines=entity_lines() + extra)
    src = WikidataSource(languages=("en", "fr"))
    (tmp_path / "state").mkdir()
    refs = {r.native_id: r for r in src.discover(DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state"))}
    raw = src.fetch(refs["3331"])
    doc = src.parse(raw)
    assert [h for h, _ in doc.sections] == ["en", "en:history", "fr", "fr:history"]
    labels, obj = pack.labels(dump), json.loads(raw.data)
    assert doc.sections[0][1] == textify.entity_text(obj, "en", labels), "the English text as before"
    assert doc.sections[1][1] == textify.history_text(obj, "en", labels)
    assert doc.sections[1][1].endswith("Other statements include:\n- instance of: Q2354973\n"
                                       "- operator: Grand Lyon (end time: 1 January 2015)")
    assert doc.sections[3][1] == textify.history_text(obj, "fr", labels)
    assert "Les autres déclarations incluent:\n" in doc.sections[3][1], "French: its own connective"
    assert [h for h, _ in src.parse(src.fetch(refs["2711"])).sections] == ["en", "fr"], \
        "nothing dropped by the rank filter: no history section"


# -- THE PACK PASS'S CHILDREN ASK THE WORKER'S MEMORY (2026-12-03, the third worker hold,
# 10:41Z: eleven louise-wd-pack children, 4.04 GiB, beside eleven parse parts the admission
# had granted at the resume; the pass asked nothing of it) -------------------------------------

class _Room:
    """`parallel.reserve` as the pack pass sees it: what it asks, what is
    out, who asked (`_room`'s caller). `refusals`: the first asks refused;
    `grants`: refused once that many were granted; `real`: the admission's
    own call behind the count."""

    def __init__(self, *, refusals: int = 0, grants: int | None = None, real=None):
        import threading as _t
        self.lock = _t.Lock()
        self.refusals, self.grants, self.real = refusals, grants, real
        self.asked: list[int] = []
        self.beside: list[str | None] = []
        self.callers: set[str] = set()
        self.out = self.granted = 0

    def __call__(self, need, *, wait_s=0.0, beside=None, who=None):
        import sys
        import time as _time
        self.callers.add(sys._getframe(2).f_code.co_name)
        self.beside.append(beside)
        with self.lock:
            self.asked.append(need)
            refuse = len(self.asked) <= self.refusals or (self.grants is not None and self.granted >= self.grants)
        real = None
        if not refuse and self.real is not None:
            real = self.real(need, wait_s=wait_s, who=who)
            refuse = real is None
        if refuse:
            _time.sleep(min(wait_s, 0.01))
            return None
        with self.lock:
            self.out += 1
            self.granted += 1
        given = []

        def give(_f=None):
            with self.lock:
                if not given:
                    given.append(True)
                    self.out -= 1
            if real is not None:
                real()
        return give


class _Sending(_CountingPool):
    sent = 0

    def submit(self, fn, *args):
        type(self).sent += 1
        return super().submit(fn, *args)


def test_every_pack_child_reserves_its_memory_from_the_parse_budget_and_gives_it_back(tmp_path, monkeypatch):
    """The entity pass and the passes over the chunk files: each slice or
    file handed to a child holds CHILD_BYTES of the worker's admission until
    it is answered; the pack is the serial one."""
    from app.node import scheduled_checks
    serial = a_dump(tmp_path / "serial")
    pooled = a_dump(tmp_path / "pooled")
    pack.build(serial, languages=("en", "fr"), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    monkeypatch.setattr(pack, "ProcessPoolExecutor", _Sending)
    monkeypatch.setattr(pack, "_child_nice", lambda: None)
    _profile(monkeypatch, None)
    _Sending.sent = 0
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: (24 * 2 ** 30, 6 * 2 ** 30))
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    room = _Room(real=parallel.reserve)
    monkeypatch.setattr(parallel, "reserve", room)
    assert pack.build(pooled, languages=("en", "fr"), chunk=2, workers=4)["complete"]
    assert room.granted == _Sending.sent > 0, "every child's job reserved, and nothing else"
    assert set(room.asked) == {pack.CHILD_BYTES}
    assert {"admit", "fill"} <= room.callers, "the entity pass and the passes over its files"
    assert room.out == 0 and parallel.reserved() == 0, "every reservation given back"
    assert _pack_bytes(pooled) == _pack_bytes(serial)


def test_a_pack_pass_with_no_room_for_a_child_waits_says_so_and_stops_resumable(tmp_path, monkeypatch):
    """Four children fit, then the worker is full: the pass waits for room
    with nothing of it computing — said once, bounded — and ends as a stop
    does, every complete chunk committed first; the next pass completes it
    to the serial bytes."""
    serial = a_dump(tmp_path / "serial")
    held = a_dump(tmp_path / "held")
    pack.build(serial, languages=("en",), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    monkeypatch.setattr(pack, "ROOM_WAIT_S", 0.01)
    monkeypatch.setattr(pack, "ROOM_WAIT_MAX_S", 0.2)
    room = _Room(grants=4)
    monkeypatch.setattr(parallel, "reserve", room)
    said: list[str] = []
    meta = pack.build(held, languages=("en",), chunk=2, workers=2, log=said.append)
    assert not meta["complete"] and meta["chunks"] == 2 and meta["entities"] == 4, meta
    assert sum("waiting for room in the worker's memory for one more child" in m for m in said) == 1, said
    assert any("no room for a child in 0 s: the pass stops here, resumable" in m for m in said), said
    assert {b for b in room.beside if b} == {f"the wikidata pack's child ({held.name})"}, \
        "the waits (nothing computing) ask the parse pool's keep; the asks beside a child computing do not"
    assert room.out == 0
    assert not list(pack.pack_dir(held).glob("*.tmp")), "no uncommitted file left"
    monkeypatch.setattr(parallel, "reserve", _Room())
    assert pack.build(held, languages=("en",), chunk=2, workers=2)["complete"]
    assert _pack_bytes(held) == _pack_bytes(serial)


def test_room_for_a_child_is_asked_once_while_the_pass_computes(monkeypatch):
    """Something of the pass computing: refused at once, nothing said — its
    answer gives room back and the caller waits for that."""
    room = _Room(grants=0)
    monkeypatch.setattr(parallel, "reserve", room)
    said: list[str] = []
    assert pack._room(True, None, said.append, "d") is None
    assert said == [] and len(room.asked) == 1


def test_room_given_back_during_the_wait_lets_the_pass_go_on(monkeypatch):
    monkeypatch.setattr(pack, "ROOM_WAIT_S", 0.01)
    room = _Room(refusals=3)
    monkeypatch.setattr(parallel, "reserve", room)
    said: list[str] = []
    give = pack._room(False, lambda: False, said.append, "d")
    assert give is not None and room.out == 1 and len(room.asked) == 4
    assert len(said) == 1 and "d: waiting for room" in said[0]
    give()
    assert room.out == 0


def test_a_stop_ends_the_wait_for_room(monkeypatch):
    monkeypatch.setattr(pack, "ROOM_WAIT_S", 0.01)
    monkeypatch.setattr(parallel, "reserve", _Room(grants=0))
    stops = iter([False, False, True])
    said: list[str] = []
    assert pack._room(False, lambda: next(stops), said.append, "d") is None
    assert len(said) == 1, "a stop is not a timeout: nothing more said"


def _slice_tables(sizes: list[int], seed: int = 3) -> list:
    import random

    import pyarrow as pa
    rnd = random.Random(seed)
    out, start = [], 0
    for n in sizes:
        out.append(pa.Table.from_pylist(
            [{"index": start + i, "id": f"Q{start + i}", "kind": "item", "native_id": str(start + i),
              "modified": "2026-01-01T00:00:00Z", "lastrevid": 7, "pruned": i % 7 == 0,
              "line": b'{"id":"Q%d"}' % (start + i) * rnd.randint(1, 40)} for i in range(n)], schema=pack.SCHEMA))
        start += n
    return out


def test_a_chunk_is_written_byte_for_byte_without_its_second_copy(tmp_path):
    """The sixth worker kill (2026-12-03): the pack's writer, a thread of the
    main process, copied a whole chunk's `line` column (`_as_serial_table`'s
    combine_chunks) — Arrow 2.2 -> 4.3 GB in one second. `_write_slices`
    hands the one writer a window at a time, and its file is the serial
    pass's, byte for byte: whatever cuts `line` (none, cuts inside windows,
    at their edges), whatever the window, slices of uneven sizes."""
    tables = _slice_tables([500, 333, 1000, 7, 640, 129])
    for limit in (pack._BINARY_LIMIT, 20_000, 5_000, 777):
        cuts = pack._split_points([len(x) for t in tables for x in t.column("line").to_pylist()], limit)
        assert limit == pack._BINARY_LIMIT or len(cuts) > 30
        for window in (pack.ROW_GROUP, pack.ROW_GROUP * 3, pack.WRITE_WINDOW):
            serial, streamed = tmp_path / "serial.parquet", tmp_path / "streamed.parquet"
            pack._write_chunk(pack._as_serial_table(tables, limit), serial)
            pack._write_slices(tables, streamed, limit=limit, window=window)
            assert streamed.read_bytes() == serial.read_bytes(), (limit, window)
    empty = [_slice_tables([0])[0]]
    pack._write_chunk(pack._as_serial_table(empty), tmp_path / "e1")
    pack._write_slices(empty, tmp_path / "e2")
    assert (tmp_path / "e1").read_bytes() == (tmp_path / "e2").read_bytes()


def test_the_writer_holds_one_window_beside_the_chunk_not_a_second_chunk(tmp_path):
    """Measured in a fresh process (Arrow's high-water is per process): 20,000
    rows of 10 KB, ~192 MiB held. The serial table's write peaks at about
    twice that; the streamed one at the chunk and one window.

    The 192 MiB file goes under the test's own tmp_path and is gone as
    soon as it is written (only the memory is measured): in
    `tempfile.mkdtemp()` it outlived every run, 384 MiB a run (2026-12-13:
    386 such directories, 12.7 GB, filled a container's disk mid-suite)."""
    import subprocess
    import sys
    code = """
import os, pathlib, sys
import pyarrow as pa
from app.plugins.wikidata import pack
tables = [pa.Table.from_pylist([{"index": k*1000+i, "id": "Q1", "kind": "item", "native_id": "1", "modified": "x",
          "lastrevid": 7, "pruned": False, "line": os.urandom(10_000)} for i in range(1000)], schema=pack.SCHEMA)
          for k in range(20)]
held = pa.total_allocated_bytes()
out = pathlib.Path(sys.argv[2]) / (sys.argv[1] + ".parquet")
if sys.argv[1] == "serial":
    pack._write_chunk(pack._as_serial_table(tables), out)
else:
    pack._write_slices(tables, out)
out.unlink()
print(held, pa.default_memory_pool().max_memory())
"""
    peaks = {}
    for how in ("serial", "streamed"):
        got = subprocess.run([sys.executable, "-c", code, how, str(tmp_path)], capture_output=True, text=True, timeout=120,
                             cwd=str(Path(__file__).resolve().parents[1]), check=False)
        assert got.returncode == 0, got.stderr
        held, peak = map(int, got.stdout.split())
        peaks[how] = peak - held
    assert peaks["serial"] > 150 * 2 ** 20, peaks
    assert peaks["streamed"] < 64 * 2 ** 20, peaks


def test_what_the_pack_holds_in_the_main_process_is_counted_until_it_is_written(tmp_path, monkeypatch):
    """The sixth worker kill: the main process held a chunk's slices and the
    lines in flight, counted by no reservation. A slice's lines are counted
    from its submission to its child's answer; its table from that answer
    until it is in its chunk's file (`_ChunkStream.add`, 2026-12-07: no
    longer until the chunk's commit); its label and language rows until the
    commit (`parallel.hold`); everything is given back by the pass's end;
    the pack is the serial one."""
    from app.node import scheduled_checks
    serial = a_dump(tmp_path / "serial")
    pooled = a_dump(tmp_path / "pooled")
    pack.build(serial, languages=("en", "fr"), chunk=6, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    monkeypatch.setattr(pack, "ProcessPoolExecutor", _Sending)
    monkeypatch.setattr(pack, "_child_nice", lambda: None)
    _profile(monkeypatch, None)
    _Sending.sent = 0
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: (24 * 2 ** 30, 6 * 2 ** 30))
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    real_hold = parallel.hold
    held: list[int] = []

    def hold(n, who="bytes a pass holds"):
        held.append(n)
        return real_hold(n, who)
    monkeypatch.setattr(parallel, "hold", hold)
    rows: list[int] = []
    real_rows = pack._rows_bytes

    def rows_bytes(labels, codes):
        rows.append(real_rows(labels, codes))
        return rows[-1]
    monkeypatch.setattr(pack, "_rows_bytes", rows_bytes)
    at_add: list[int] = []
    at_close: list[int] = []
    real_add, real_close = pack._ChunkStream.add, pack._ChunkStream.close

    def add(self, table):
        at_add.append(parallel.resident())
        return real_add(self, table)

    def close(self):
        real_close(self)
        at_close.append(parallel.resident())
    monkeypatch.setattr(pack._ChunkStream, "add", add)
    monkeypatch.setattr(pack._ChunkStream, "close", close)
    # one chunk of the six entities: nothing else is in flight at its close
    meta = pack.build(pooled, languages=("en", "fr"), chunk=6, workers=4)
    assert meta["complete"] and meta["entities"] == 6
    assert len(held) == 3 * meta["entities"] and len(rows) == meta["entities"], \
        "each entity slice (SUB = 1: one a line): its lines, its table, its label rows"
    assert len(at_add) == 6 and all(r > 0 for r in at_add), "a slice's table is counted while it goes into its file"
    assert sum(rows) > 0 and at_close == [sum(rows)], \
        "at the chunk's close every table is given back, and only its label rows are still counted"
    assert parallel.reserved() == parallel.resident() == 0, "every count given back"
    assert _pack_bytes(pooled) == _pack_bytes(serial)


def test_a_chunk_streamed_slice_by_slice_is_the_file_written_from_the_whole_chunk(tmp_path):
    """`_ChunkStream` (2026-12-07): slices handed one at a time — uneven,
    smaller and larger than a row group, `line` cut inside a slice, across
    two, at a write's edge — make `_write_slices`'s file of the whole chunk,
    byte for byte, whatever the window."""
    for sizes in ([500, 333, 1000, 7, 640, 129], [1] * 70, [64, 64, 1], [5000 % 64, 3, 200]):
        tables = _slice_tables(sizes)
        for limit in (pack._BINARY_LIMIT, 20_000, 777):
            for window in (pack.ROW_GROUP, pack.ROW_GROUP * 3, pack.WRITE_WINDOW):
                whole, streamed = tmp_path / "whole.parquet", tmp_path / "streamed.parquet"
                pack._write_slices(tables, whole, limit=limit)
                out = pack._ChunkStream(streamed, limit=limit, window=window)
                for t in tables:
                    out.add(t)
                out.close()
                assert streamed.read_bytes() == whole.read_bytes(), (sizes, limit, window)
    empty = _slice_tables([0])
    pack._write_slices(empty, tmp_path / "e1")
    out = pack._ChunkStream(tmp_path / "e2")
    out.add(empty[0])
    out.close()
    assert (tmp_path / "e1").read_bytes() == (tmp_path / "e2").read_bytes(), "no row: the same empty file"
    with pytest.raises(ValueError):
        pack._ChunkStream(tmp_path / "x", window=pack.ROW_GROUP + 1)


def test_a_streamed_slice_is_let_go_once_added_and_an_abandoned_file_is_removed(tmp_path):
    """What `add` keeps of a slice is a copy of fewer than ROW_GROUP rows,
    never the slice's buffers: Arrow's pool falls back by the slice once the
    caller drops it. `abandon` leaves no file."""
    import os

    import pyarrow as pa
    rows = 1000                                            # 1000 % ROW_GROUP rows are kept
    slice_ = pa.Table.from_pylist([{"index": i, "id": f"Q{i}", "kind": "item", "native_id": str(i),
                                    "modified": "x", "lastrevid": 7, "pruned": False,
                                    "line": os.urandom(10_000)} for i in range(rows)], schema=pack.SCHEMA)
    out = pack._ChunkStream(tmp_path / "x.parquet.tmp")
    with_it = pa.total_allocated_bytes()
    out.add(slice_)
    del slice_
    kept = pa.total_allocated_bytes()
    assert with_it > rows * 10_000 and kept < 0.2 * with_it, (with_it, kept)   # measured 10.0 -> 1.1 MB
    assert out._pending_rows == rows % pack.ROW_GROUP
    out.abandon()
    assert not (tmp_path / "x.parquet.tmp").exists()


def test_a_writer_behind_holds_the_reader_at_workers_plus_two_slices(tmp_path, monkeypatch):
    """The answers wait in the main process until they are in their file:
    with the writer stuck, the reader hands out workers + 2 slices and waits
    (`keep_up`), then goes on; the pack is the serial one."""
    import threading
    import time
    serial = a_dump(tmp_path / "serial")
    pooled = a_dump(tmp_path / "pooled")
    pack.build(serial, languages=("en",), chunk=6, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    monkeypatch.setattr(pack, "ProcessPoolExecutor", _Sending)
    monkeypatch.setattr(pack, "_child_nice", lambda: None)
    _profile(monkeypatch, None)
    gate = threading.Event()
    real_add = pack._ChunkStream.add

    def add(self, table):
        gate.wait(10)
        return real_add(self, table)
    monkeypatch.setattr(pack._ChunkStream, "add", add)
    _Sending.sent = 0
    got: list[dict] = []
    run = threading.Thread(target=lambda: got.append(pack.build(pooled, languages=("en",), chunk=6, workers=2)))
    run.start()
    deadline = time.monotonic() + 5
    while _Sending.sent < 4 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.3)
    assert _Sending.sent == 4, "workers + 2 slices out of their file, then the reader waits"
    gate.set()
    run.join(30)
    assert got and got[0]["complete"]
    assert _pack_bytes(pooled) == _pack_bytes(serial)


def test_a_chunk_file_that_cannot_be_written_ends_the_pass_with_its_error_and_no_tmp(tmp_path, monkeypatch):
    serial = a_dump(tmp_path / "serial")
    pooled = a_dump(tmp_path / "pooled")
    pack.build(serial, languages=("en",), chunk=2, workers=1)
    monkeypatch.setattr(pack, "SUB", 1)
    real_add = pack._ChunkStream.add
    calls = {"n": 0}

    def add(self, table):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError(28, "No space left on device")
        return real_add(self, table)
    monkeypatch.setattr(pack._ChunkStream, "add", add)
    with pytest.raises(OSError, match="No space left"):
        pack.build(pooled, languages=("en",), chunk=2, workers=2)
    assert not list(pack.pack_dir(pooled).glob("*.tmp")), "the abandoned chunk's file is gone"
    assert parallel.reserved() == 0
    monkeypatch.setattr(pack._ChunkStream, "add", real_add)
    assert pack.build(pooled, languages=("en",), chunk=2, workers=2)["complete"]
    assert _pack_bytes(pooled) == _pack_bytes(serial)


def test_a_commit_gives_the_freed_heap_back_and_says_so_when_it_counts(monkeypatch):
    said: list[str] = []
    monkeypatch.setattr(parallel, "give_back_heap", lambda: (900 * 2 ** 20, 300 * 2 ** 20, 41.6))
    pack._give_back_heap(said.append, "d")
    assert said == ["[wikidata] pack: d: the committed chunk's freed heap given back, anon 900 -> 300 MiB (42 ms)"]
    monkeypatch.setattr(parallel, "give_back_heap", lambda: (900 * 2 ** 20, 890 * 2 ** 20, 3.0))
    pack._give_back_heap(said.append, "d")
    monkeypatch.setattr(parallel, "give_back_heap", lambda: None)
    pack._give_back_heap(said.append, "d")
    assert len(said) == 1, "under TRIM_SAY_BYTES, or nothing to read: nothing said"


# ---- a resume SEEKS (operator 2026-12-07, "B"): the dump's block index, app/engines/bz2_blocks.py ----

def _many_blocks_dump(root: Path, n: int = 3000) -> Path:
    """A dump of `n` entities in ~45 bzip2 blocks of 100 kB (level 1), some
    of them beginning on a byte: what a seek needs."""
    import random
    rng = random.Random(7)
    words = ["".join(rng.choice("abcdefghijklmnop") for _ in range(rng.randint(2, 9))) for _ in range(4000)]
    lines = []
    for i in range(n):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(20, 300)))
        lines.append(json.dumps({"type": "item", "id": f"Q{1000 + i}",
                                 "labels": {"en": {"language": "en", "value": f"thing {i} {words[i % 4000]}"}},
                                 "descriptions": {"en": {"language": "en", "value": text}},
                                 "claims": {}, "sitelinks": {}}, separators=(",", ":")).encode())
    d = root / "wikidatawiki" / "entities" / "20261012"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "wikidata-20261012-all.json.bz2"
    p.write_bytes(bz2.compress(b"[\n" + b",\n".join(lines) + b"\n]\n", 1))
    return p


def _stop_after(dump: Path, chunks: int):
    return lambda: len(list(pack.pack_dir(dump).glob("*.parquet"))) >= chunks


@pytest.mark.parametrize("workers", [1, 2])
def test_a_resume_seeks_through_the_block_index_and_writes_the_uninterrupted_bytes(tmp_path, workers, monkeypatch):
    """The first resume carries the block index's own pass to its point
    (the decoding a skip would do) and seeks; every later one seeks at
    once. The pack is the uninterrupted pass's, byte for byte."""
    from app.engines import bz2_blocks
    monkeypatch.setattr(pack, "SEEK_SLACK", 50)            # the fixture's 3,000 entities: carry past 50
    whole = _many_blocks_dump(tmp_path / "whole")
    pack.build(whole, languages=("en",), chunk=100, workers=1)
    dump = _many_blocks_dump(tmp_path / "resumed")
    said: list[str] = []
    assert not pack.build(dump, languages=("en",), chunk=100, workers=workers, stop=_stop_after(dump, 9))["complete"]
    done = pack.read_meta(dump)["chunks"]
    assert bz2_blocks.load(dump, dump_mod.LINES) is None and bz2_blocks.progress(dump) is None
    meta = pack.build(dump, languages=("en",), chunk=100, workers=workers, log=said.append,
                      stop=_stop_after(dump, 20))
    assert not meta["complete"]
    placed = [m for m in said if "placing entity" in m]
    seek = [m for m in said if "resuming at entity" in m]
    assert placed and seek, said
    assert bz2_blocks.progress(dump) is not None, "the index's pass kept what it decoded"
    first = int(seek[0].split("resuming at entity ")[1].split(" ")[0].replace(",", ""))
    assert 0 < done * 100 - first <= 400, "within the last blocks before the point"
    said.clear()
    meta = pack.build(dump, languages=("en",), chunk=100, workers=workers, log=said.append)
    assert meta["complete"] and meta["entities"] == 3000
    assert any("resuming at entity" in m for m in said)
    assert _pack_bytes(dump) == _pack_bytes(whole)


def test_a_seek_the_pack_s_rows_do_not_confirm_is_not_trusted(tmp_path, monkeypatch):
    """The block index placing a line one entity off — whatever the cause —
    is caught by the committed chunk's own row, and the resume reads from
    the start: the same bytes, a line that says why."""
    import dataclasses

    from app.engines import bz2_blocks
    whole = _many_blocks_dump(tmp_path / "whole")
    pack.build(whole, languages=("en",), chunk=100, workers=1)
    dump = _many_blocks_dump(tmp_path / "lied")
    pack.build(dump, languages=("en",), chunk=100, workers=1, stop=_stop_after(dump, 12))
    bz2_blocks.build(dump, dump_mod.LINES, threads=1)
    real = bz2_blocks.seek_point
    monkeypatch.setattr(bz2_blocks, "seek_point",
                        lambda *a, **k: dataclasses.replace(real(*a, **k), first=real(*a, **k).first + 1))
    said: list[str] = []
    assert pack.build(dump, languages=("en",), chunk=100, workers=1, log=said.append)["complete"]
    assert any("read from the start" in m for m in said) and not any("resuming at entity" in m for m in said)
    assert _pack_bytes(dump) == _pack_bytes(whole)


def test_a_stop_while_the_index_is_carried_ends_the_pass_with_nothing_read(tmp_path, monkeypatch):
    from app.engines import bz2_blocks
    monkeypatch.setattr(bz2_blocks, "STEP", 1 << 16)
    monkeypatch.setattr(pack, "SEEK_SLACK", 50)
    whole = _many_blocks_dump(tmp_path / "whole")
    pack.build(whole, languages=("en",), chunk=100, workers=1)
    dump = _many_blocks_dump(tmp_path / "stopped")
    pack.build(dump, languages=("en",), chunk=100, workers=1, stop=_stop_after(dump, 25))
    asked = []
    meta = pack.build(dump, languages=("en",), chunk=100, workers=1, stop=lambda: asked.append(1) or len(asked) > 3)
    assert not meta["complete"] and meta["chunks"] == 25, "stopped in the index's pass: no chunk parsed"
    assert bz2_blocks.load(dump, dump_mod.LINES) is None
    assert pack.build(dump, languages=("en",), chunk=100, workers=1)["complete"]
    assert _pack_bytes(dump) == _pack_bytes(whole)


def test_a_short_resume_carries_no_index_and_asks_its_stop_as_the_skip_did(tmp_path):
    """Within SEEK_SLACK of the start, nothing is carried: a pass whose stop
    is always set still parses a chunk per call, as before the seek (a
    caller looping on it — the families pass's test — ends)."""
    from app.engines import bz2_blocks
    dump = _many_blocks_dump(tmp_path, 600)
    for _ in range(200):  # every stop is true: each call takes one step, the names and families passes too
        meta = pack.build(dump, languages=("en",), chunk=100, workers=1, stop=lambda: True)
        if meta.get("complete"):
            break
    assert meta["complete"] and bz2_blocks.progress(dump) is None and bz2_blocks.load(dump, dump_mod.LINES) is None


def test_an_interrupted_scan_resumes_at_the_next_pack_chunk(tmp_path, monkeypatch):
    """München's py-spy, 2026-12-09: scan-wikidata held 18.9 % of the worker's
    GIL re-walking an unchanged dump. The dump (~110 M refs) was the cursor's
    one unit, so a scan interrupted anywhere began again at the first ref. A
    pack chunk whose refs are committed is now not walked again."""
    import os
    dump = a_dump(tmp_path)
    src = WikidataSource(languages=("en", "fr"))
    # the pack as the node holds it: built before the scan (a chunk written
    # during a scan is not remembered, `cursor.Progress.stage`)
    assert pack.build(dump, languages=src.languages, chunk=2).get("complete")
    assert len(pack.chunk_files(dump)) == 3
    for f in pack.chunk_files(dump):
        os.utime(f, ns=(f.stat().st_mtime_ns - 10**10,) * 2)
    (tmp_path / "state").mkdir()
    state = DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state")
    refs = src.discover(state)
    taken = []
    for ref in refs:                     # the orchestrator: take, commit, stop
        if ref.scope != "document":
            continue
        state.received += 1
        taken.append(ref.native_id)
        if len(taken) == 3:              # chunk 1 (two refs) committed, then the stop
            state.committed = 2
            for hook in state.on_commit:
                hook()
            refs.close()
            break
    assert taken == ["42", "5", str(ids.PROPERTY_BASE + 31)]
    again = [r.native_id for r in src.discover(DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state"))
             if r.scope == "document"]
    assert again == [str(ids.PROPERTY_BASE + 31), "2711", "3331"], "from the chunk in flight, not the first ref"
    assert list(src.discover(DiscoverState(corpus_root=tmp_path, state_dir=tmp_path / "state"))) == [], \
        "and a finished walk skips the dump"
