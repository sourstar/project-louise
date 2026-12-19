"""RAGE's scan, B/1: the cursor's word reaches the discovery gate
(docs/notes/rage-scan.md §3 B; operator 2026-12-09 "A+B+C").

A container plugin's refs carry the container's stamp. Bytes that moved
under an unchanged whole-second mtime and size were walked by the cursor
and then dropped by the gate, which saw the same stamp. `Progress.moved`
is the cursor's word (`DocRef.look`), and a cache DERIVED from the
container — pubmed's pack, wikipedia's page_props table — is verified
against the bytes the cursor read before any record is fetched out of it
(app/engines/container_pack.py, "THE CONTENT RULE"): a look that read the old
bytes out of a pack keyed on (size, mtime) would find nothing changed."""
from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import shutil
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.engines import collections as collections_mod
from app.store import config, db
from app.engines import container_pack, discovery, licensing
from app.plugins import cursor
from app.plugins.base import DiscoverState, DocRef
from app.plugins.pubmed import SOURCE, pack
from app.plugins.pubmed.source import DELETE_MARKER

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "pubmed-mini"


class _Coarse:
    """A stat whose ctime_ns is the one the coarse clock gave."""
    def __init__(self, st, ctime_ns: int):
        self._st, self.st_ctime_ns = st, ctime_ns

    def __getattr__(self, name):
        return getattr(self._st, name)


@pytest.fixture(autouse=True, params=["fine", "coarse"])
def ctime_clock(request, monkeypatch):
    """Every test on the two ctimes a node meets, at the production RACY_NS
    (tests/test_scan_cursor_content.py's clock). "coarse" is ZFS's (München,
    2026-12-09: a file rewritten in place right after its write kept its
    ctime_ns 20 times in 20; deploy 4aa91d33's staging): an inode's ctime
    stays the one first seen while the real one is within a 1 s tick of it,
    so a test's rewrite keeps the whole stamp and only the racy rule sees it.
    A step that needs a settled read (a digest reused, a pack's digest
    recorded) sets the window to 0 AFTER the cursor has looked."""
    if request.param == "coarse":
        seen: dict[int, int] = {}
        real = Path.stat

        def stat(self, *, follow_symlinks=True):
            st = real(self, follow_symlinks=follow_symlinks)
            first = seen.setdefault(st.st_ino, st.st_ctime_ns)
            if st.st_ctime_ns - first >= 1_000_000_000:
                first = seen[st.st_ino] = st.st_ctime_ns
            return _Coarse(st, first)
        monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(cursor, "RACY_NS", 2_000_000_000)
    return request.param


def _settled(monkeypatch) -> None:
    """The bytes the cursor read count as settled from here on (the racy
    window passed): the read is reused, a pack records its digest."""
    monkeypatch.setattr(cursor, "RACY_NS", 0)


def _state(root: Path, sd: Path) -> DiscoverState:
    return DiscoverState(corpus_root=root, state_dir=sd)


def _old(path: Path, seconds: int = 3600) -> None:
    t = time.time_ns() - seconds * 10**9
    os.utime(path, ns=(t, t))


def _scan_once(root: Path, sd: Path, *paths: Path) -> None:
    p = cursor.Progress(_state(root, sd), "fake")
    p.started_ns = time.time_ns() + 10**12
    for path in paths:
        p.stage(path, complete_at=0)
    p.flush()


def _rewrite_in_place(f: Path, data: bytes) -> None:
    """New bytes, the same size, the old mtime put back: a fine ctime moves
    the stamp; a coarse one (ZFS) keeps it, and the racy rule sees it."""
    st = f.stat()
    assert len(data) == st.st_size
    f.write_bytes(data)
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))


@pytest.fixture
def held(tmp_path):
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"
    f.write_bytes(b"x" * 100)
    _old(f)
    _scan_once(root, sd, f)
    return root, sd, f


# ── the cursor's word ────────────────────────────────────────────────────

def test_a_container_never_recorded_is_not_reported_moved(tmp_path):
    """Its refs are new, or judged by their own stamps (a cleared cursor)."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x"); _old(f)
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False
    assert p.moved(f) is False


def test_bytes_rewritten_under_the_same_mtime_and_size_are_reported_moved(held):
    root, sd, f = held
    _rewrite_in_place(f, b"y" * 100)
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False
    assert p.moved(f) is True


def test_the_same_bytes_still_being_written_are_not_reported_moved(held, monkeypatch):
    """Its stat moved and it is racy, so the cursor looks again next scan;
    the bytes this scan read are the recorded ones: nothing for the gate."""
    root, sd, f = held
    monkeypatch.setattr(cursor, "RACY_NS", 10 * 10**9)
    os.utime(f)                                         # mtime: now, bytes the same
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False, "still being written: looked at next scan"
    assert p.moved(f) is False


def test_an_entry_with_no_digest_yet_leaves_the_gate_to_the_stamps(tmp_path):
    """A cursor from before digests has no word about the bytes: a container
    copied to another drive (a new inode, the same mtime and size) is walked
    by the cursor, and its refs are judged by their own stamps as before —
    a look would read every row that never recorded a hash as changed."""
    root, sd = tmp_path / "c", tmp_path / "s"
    root.mkdir(); sd.mkdir()
    f = root / "a.bin"; f.write_bytes(b"x" * 100); _old(f)
    legacy = {}
    cursor.mark(legacy, f, root)
    cursor.save(sd, "fake", legacy)
    st = f.stat()
    moved_to = root / "a.tmp"
    moved_to.write_bytes(f.read_bytes())
    os.replace(moved_to, f)                             # another inode
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
    p = cursor.Progress(_state(root, sd), "fake")
    p.digests["a.bin"] = {"stat": [st.st_ino, st.st_ctime_ns], "at": time.time_ns()}
    assert p.unchanged(f) is False, "its stamp moved: walked"
    assert p.moved(f) is False


def test_an_entry_recorded_before_members_is_not_reported_moved(tmp_path):
    """Re-examined for the cursor's own shape: its digest names members the
    entry no longer lists, so nothing was compared."""
    root, sd = tmp_path / "c", tmp_path / "s"
    book = root / "1"; book.mkdir(parents=True); sd.mkdir()
    (book / "pg1.txt").write_bytes(b"x" * 100); _old(book / "pg1.txt"); _old(book)
    p = cursor.Progress(_state(root, sd), "fake", members=True)
    p.started_ns = time.time_ns() + 10**12
    p.stage(book, complete_at=0, members=["pg1.txt"]); p.flush()
    cursor.save(sd, "fake", {k: v[:2] for k, v in cursor.load(sd, "fake").items()})
    p = cursor.Progress(_state(root, sd), "fake", members=True)
    assert p.unchanged(book) is False
    assert p.moved(book) is False


def test_what_the_scrub_found_is_reported_moved(held):
    """The scrub found other bytes under the recorded stamp: the entry is
    dropped before the scan begins, and its refs are still looked at."""
    root, sd, f = held
    d = cursor.load_digests(sd, "fake")["a.bin"]
    with cursor._scrub_lock:
        cursor._scrub_found[(str(sd), "fake")] = {"a.bin": ("0" * 64, d["stat"], time.time_ns())}
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False
    assert p.moved(f) is True


def test_content_is_what_the_scan_read_with_no_second_read(held, monkeypatch):
    root, sd, f = held
    _rewrite_in_place(f, b"y" * 100)
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False
    _settled(monkeypatch)
    reads = []
    real = cursor.content_digest
    monkeypatch.setattr(cursor, "content_digest", lambda *a, **k: reads.append(a) or real(*a, **k))
    got = p.content(f)
    assert got[0] == hashlib.sha256(b"y" * 100).hexdigest()
    assert got[1] == cursor.full_stat(f)
    assert reads == [], "reused: the bytes were read once, by `unchanged`"


# ── a derived pack follows the content ───────────────────────────────────

def _pack_of(tmp_path):
    cp = container_pack.ContainerPack("test pack", "rows", b"test.version")
    schema = pa.schema([("data", pa.binary())])
    built: list[bytes] = []

    def build(origin, dest):
        data = Path(origin).read_bytes()
        built.append(data)
        return cp.write(origin, dest, schema, [pa.table({"data": [data]}, schema=schema)], 1)

    place = tmp_path / "packs" / "a.pack"
    ready: list[Path] = []

    def ensure(origin, content=None, inst=None):
        return (inst or cp).ensure(origin, lambda: [place], version=1, build=build,
                                   ready=ready.append, content=content)
    return cp, ensure, built, ready, place


def _held_bytes(place: Path) -> bytes:
    return pq.read_table(place).column("data").to_pylist()[0]


def test_a_pack_built_before_the_bytes_moved_is_rebuilt_on_the_cursors_word(held, tmp_path, monkeypatch):
    root, sd, f = held
    cp, ensure, built, _ready, place = _pack_of(tmp_path)
    ensure(f)
    assert built == [b"x" * 100]
    _rewrite_in_place(f, b"y" * 100)
    cp.fresh.clear()
    ensure(f)
    assert len(built) == 1 and _held_bytes(place) == b"x" * 100, \
        "by its size and mtime the old pack still answers: they only say WHEN to look"
    p = cursor.Progress(_state(root, sd), "fake")
    assert p.unchanged(f) is False and p.moved(f) is True
    _settled(monkeypatch)
    content = p.content(f)
    ensure(f, content)
    assert built[-1] == b"y" * 100 and _held_bytes(place) == b"y" * 100
    assert pq.read_metadata(place).metadata[container_pack.DIGEST_KEY] == content[0].encode(), \
        "the new pack records the bytes it was built from"
    n = len(built)
    ensure(f, content)
    cp.fresh.clear()
    ensure(f, content)
    assert len(built) == n, "a pack recording those bytes is verified, not rebuilt (an interrupted scan)"


def test_a_pack_that_cannot_be_verified_is_built_again(held, tmp_path):
    """UNREAD (the cursor could not read the bytes): no pack answers for
    them; the one built records nothing."""
    _root, _sd, f = held
    _cp, ensure, built, _ready, place = _pack_of(tmp_path)
    ensure(f)
    ensure(f, container_pack.UNREAD)
    assert len(built) == 2
    assert container_pack.DIGEST_KEY not in (pq.read_metadata(place).metadata or {})


def test_a_digest_is_recorded_only_for_the_bytes_hashed(held, tmp_path):
    """Written after the cursor hashed it: the build read other bytes than
    the digest names, so the pack records none. On a coarse ctime the second
    rewrite keeps the whole stat, and the racy rule alone refuses it."""
    root, sd, f = held
    _rewrite_in_place(f, b"y" * 100)
    p = cursor.Progress(_state(root, sd), "fake")
    p.unchanged(f)
    content = p.content(f)
    _rewrite_in_place(f, b"z" * 100)
    _cp, ensure, built, _ready, place = _pack_of(tmp_path)
    ensure(f, content)
    assert built == [b"z" * 100]
    assert container_pack.DIGEST_KEY not in (pq.read_metadata(place).metadata or {})


def test_a_pack_another_process_replaced_is_noticed(held, tmp_path):
    """One memo per process: another one's rebuild shows by the pack's own
    identity, and the plugin's caches of the old pack are told to go."""
    root, sd, f = held
    _cp, ensure, _built, ready, place = _pack_of(tmp_path)
    ensure(f)
    assert ready == [place]
    other = container_pack.ContainerPack("test pack", "rows", b"test.version")
    _rewrite_in_place(f, b"y" * 100)
    p = cursor.Progress(_state(root, sd), "fake")
    p.unchanged(f)
    ensure(f, p.content(f), inst=other)                  # "another process" rebuilds
    ready.clear()
    assert _held_bytes(ensure(f)) == b"y" * 100          # this one's memo held the old pack
    assert ready == [place], "the replaced pack is confirmed again, its caches dropped"
    ready.clear()
    ensure(f)
    assert ready == [], "then the memo answers"


# ── end to end: pubmed ───────────────────────────────────────────────────

def _collection(tmp_path):
    d = tmp_path / "pubmed"
    corpus = d / "corpus"
    corpus.mkdir(parents=True)
    for src in sorted(FIXTURE.glob("pubmed25n000*.xml")):
        shutil.copy(src, corpus / src.name)
        shutil.copy(src.with_name(src.name + ".md5"), corpus / (src.name + ".md5"))
        _old(corpus / src.name)
    c = collections_mod.Collection(
        name="pubmed", plugin="pubmed", profile="full", embed_mode_default=None,
        corpus_dir=corpus, manifest_path=d / "state" / "manifest.db",
        fts_dir=d / "fts", lance_dir=d / "lancedb", acquire_enabled=True, license_ack=None)
    return dataclasses.replace(c, license_ack=licensing.make_ack(c))


def test_an_article_rewritten_under_its_containers_mtime_and_size_is_found(tmp_path, monkeypatch):
    """THE DEFECT B/1 closes: NLM re-lands a container whose bytes differ at
    the same size, under the same Last-Modified (#1268 lands the origin's
    time). The cursor walks it; the gate, seeing the article's unchanged
    stamp, fetched nothing — and a fetch would have read the old pack."""
    monkeypatch.setattr(config, "PUBMED_PACK_DIR", None)
    pack.reset_caches()
    c = _collection(tmp_path)
    con = db.connect(c)
    try:
        first = discovery.sync_collection(con, c)
        assert first["added"] > 0
        # held as the pipeline leaves them: fetched (their hash) and processed
        held = con.execute("SELECT uid, native_id, path FROM documents WHERE error IS NULL").fetchall()
        con.executemany(
            "UPDATE documents SET txt_hash=?, rdf_done=1, fts_done=1, embed_done=1 WHERE uid=?",
            [(SOURCE.fetch(DocRef(source_id="pubmed", native_id=r["native_id"],
                                  locator=r["path"])).raw_hash, r["uid"]) for r in held])
        con.commit()
        container = c.corpus_dir / "pubmed25n0001.xml"
        old = container.read_bytes()
        new = old.replace(b"about widget durability", b"about gidget durability")
        assert new != old and len(new) == len(old)
        _rewrite_in_place(container, new)
        (c.corpus_dir / "pubmed25n0001.xml.md5").write_text(
            f"MD5(pubmed25n0001.xml)= {hashlib.md5(new).hexdigest()}\n")
        before = {r["uid"]: r["txt_hash"] for r in con.execute("SELECT uid, txt_hash FROM documents")}
        again = discovery.sync_collection(con, c)
        assert again["changed"] == 1, again
        after = {r["uid"]: r["txt_hash"] for r in con.execute("SELECT uid, txt_hash FROM documents")}
        moved = [u for u in before if before[u] != after[u]]
        assert len(moved) == 1
        reopened = [r["uid"] for r in con.execute("SELECT uid FROM documents WHERE error IS NULL "
                                                    "AND embed_done=0")]
        assert reopened == moved, "the changed article alone is processed again"
        doc = SOURCE.parse(SOURCE.fetch(DocRef(source_id="pubmed", native_id=moved[0].split(":")[1],
                                               locator=con.execute("SELECT path FROM documents "
                                                                   "WHERE uid=?", (moved[0],))
                                               .fetchone()["path"])))
        assert "gidget" in doc.title, "read from the new bytes, not the old pack"
        assert again["superseded"] == 3, "30000001 by its revision, the two retracted"
        gone = {r["uid"]: r["error"] for r in con.execute(
            "SELECT uid, error FROM documents WHERE uid IN ('pubmed:30000002','pubmed:30000003')")}
        assert gone == {u: DELETE_MARKER for u in gone} and len(gone) == 2, \
            "an article a later file retracted stays retracted when its own file is walked again"
        quiet = discovery.sync_collection(con, c)
        assert (quiet["changed"], quiet["seen"]) == (0, 0), "recorded: the next scan skips it"
    finally:
        con.close()
        pack.reset_caches()


def test_a_retraction_is_not_undone_when_the_retracted_records_file_moves(tmp_path, monkeypatch):
    """The same defect without the cursor's word: a baseline file whose stamp
    moved (re-landed, a new Last-Modified) is walked again, and its articles
    a later update file retracted read as changed against their tombstones'
    empty hash — revived, the retraction lost. Only a LATER unit re-adds."""
    monkeypatch.setattr(config, "PUBMED_PACK_DIR", None)
    pack.reset_caches()
    c = _collection(tmp_path)
    con = db.connect(c)
    try:
        discovery.sync_collection(con, c)
        container = c.corpus_dir / "pubmed25n0001.xml"
        container.write_bytes(container.read_bytes().replace(b"about widget durability",
                                                             b"about the widget's durability"))
        _old(container, 600)                                # re-landed: a new stamp, new bytes
        (c.corpus_dir / "pubmed25n0001.xml.md5").write_text(
            f"MD5(pubmed25n0001.xml)= {hashlib.md5(container.read_bytes()).hexdigest()}\n")
        again = discovery.sync_collection(con, c)
        assert again.get("superseded") == 3, again
        errors = {r["uid"]: r["error"] for r in con.execute(
            "SELECT uid, error FROM documents WHERE uid IN ('pubmed:30000002','pubmed:30000003')")}
        assert errors == {"pubmed:30000002": DELETE_MARKER, "pubmed:30000003": DELETE_MARKER}
    finally:
        con.close()
        pack.reset_caches()


# ── wikipedia's archive: a shard's word, and its page_props table's ──────

def test_the_archive_reports_a_shard_or_its_table_moved_and_verifies_the_table_once(tmp_path, monkeypatch):
    from app.plugins.wikipedia import page_props
    from app.plugins.wikipedia import source as wsource
    root = tmp_path / "corpus"
    props = tmp_path / "enwiki-page_props.sql.gz"
    s1, s2 = root / "en" / "a.parquet", root / "en" / "b.parquet"

    class _Progress:
        def __init__(self):
            self.same, self.moving = {}, set()

        def unchanged(self, p):
            return self.same.get(p, False)

        def moved(self, p):
            return p in self.moving

        def content(self, p):
            return ("d" * 64, (1, 2, 3, 4), 5)

    pr = _Progress()
    monkeypatch.setattr(wsource.archive, "lang_of_shard", lambda rel: "en")
    asked = []
    monkeypatch.setattr(page_props, "ensure", lambda p, content=None: asked.append((p, content)))
    aware = wsource._PropsAware(pr, root, {"en": props})
    # the shard's own bytes found the same: not reported for its sake
    pr.same[s1], pr.moving = True, {s1}
    aware.unchanged(s1)
    assert aware.moved(s1) is False and asked == []
    # the shard moved
    pr.same[s1] = False
    aware.unchanged(s1)
    assert aware.moved(s1) is True and asked == []
    # its table moved: reported, and the table verified once a scan
    pr.same, pr.moving = {s1: True, s2: True}, {props}
    for shard in (s1, s2):
        aware.unchanged(shard)
        assert aware.moved(shard) is True
    assert asked == [(props, ("d" * 64, (1, 2, 3, 4), 5))]


# ── the guard: every cursor plugin gives the gate its word ───────────────

#: a module that builds a Progress and hands it on, to the function that asks it
HANDED_ON = {"app/plugins/embedded/source.py": "_archive.discover_articles("}


def test_every_plugin_with_a_cursor_passes_its_word_to_the_gate():
    offenders = []
    for path in sorted((ROOT / "app" / "plugins").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel == "app/plugins/cursor.py":
            continue
        src = path.read_text(encoding="utf-8")
        if not re.search(r"\bProgress\(", src):
            continue
        if ".moved(" in src or (rel in HANDED_ON and HANDED_ON[rel] in src):
            continue
        offenders.append(rel)
    assert offenders == [], (
        "a plugin walking with the scan cursor gives its refs `look=progress.moved(...)` "
        f"(docs/notes/rage-scan.md, B/1): {offenders}")
