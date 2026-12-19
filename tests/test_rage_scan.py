"""RAGE's scan: the discovery gate's stamp, the racy rule, the cursor's word
and the carry (app/rage/scan.py, app/engines/discovery.py; operator 2026-12-09
"A+B+C", docs/notes/rage-scan.md §3 A).

The stamp decides WHEN to look; the content decides WHETHER a document
changed (CLAUDE.md, "A FILE'S CHANGE IS JUDGED BY ITS CONTENT, NEVER BY ITS
SIZE AND TICK"). Before RAGE's gate, a unit rewritten within the second its
stamp was recorded in, at the same size, was never looked at again."""
from __future__ import annotations

import hashlib
import os
from dataclasses import replace

import pytest

from app.engines import collections as collections_mod, discovery
from app.store import db
from app.plugins.base import DocRef, RawDoc
from app.rage import scan

KEYS = ("seen", "added", "changed", "missing", "container_errors", "relocated", "resigned", "retired",
        "superseded", "withdrawn")
T0 = 1_800_000_000          # a settled second, far behind every clock the tests set


class _Plugin:
    """Bytes by locator; every fetch counted."""
    source_id = "t"

    def __init__(self):
        self.bytes: dict[str, bytes] = {}
        self.fetched: list[str] = []

    def fetch(self, ref: DocRef) -> RawDoc:
        self.fetched.append(ref.native_id)
        return RawDoc(ref=ref, raw_hash=hashlib.sha256(self.bytes[ref.locator]).hexdigest())


@pytest.fixture
def con(tmp_path, isolated_config):
    c = collections_mod.Collection(
        name="t", plugin="deposit", profile=None, embed_mode_default=None, corpus_dir=tmp_path / "corpus",
        manifest_path=tmp_path / "t" / "manifest.db", fts_dir=tmp_path / "t" / "fts",
        lance_dir=tmp_path / "t" / "lancedb")
    con = db.connect(c)
    yield con
    con.close()


def _apply(con, plugin, refs, monkeypatch, now: int) -> dict:
    monkeypatch.setattr(discovery.time, "time", lambda: now + 0.5)
    counts = {k: 0 for k in KEYS}
    assert discovery._apply_batch(con, plugin, list(refs), counts, None, wait=True,
                                  withdraw=None, collection=None)
    return counts


def _row(con, uid="t:1"):
    return con.execute("SELECT path, mtime, size, txt_hash, rdf_done FROM documents WHERE uid=?",
                       (uid,)).fetchone()


def _held_by_the_old_gate(con, mtime, size=5, path="/c/1"):
    """A row as the gate before RAGE's wrote it: met's sum of mtimes lies far
    in the future, which today's racy rule would never record."""
    con.execute("INSERT INTO documents(uid,source,native_id,path,mtime,size,rdf_done,updated_at) "
                "VALUES('t:1','t','1',?,?,?,1,0)", (path, mtime, size))
    con.commit()


def _ref(mtime, size=5, locator="/c/1", **kw) -> DocRef:
    return DocRef(source_id="t", native_id="1", locator=locator, mtime=mtime, size=size, **kw)


# ── the stamp ────────────────────────────────────────────────────────────

def test_the_stamp_is_the_newest_whole_second_and_the_total_size(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"12345")
    b.write_bytes(b"123")
    os.utime(a, (T0, T0 + 0.9))
    os.utime(b, (T0, T0 + 7.2))
    assert scan.stamp(a, b) == (T0 + 7, 8)
    assert scan.stamp(a) == (int(a.stat().st_mtime), 5)
    assert scan.of_stats([a.stat(), b.stat()]) == scan.stamp(b, a)
    with pytest.raises(ValueError):
        scan.of_stats([])


def test_a_stamp_is_recorded_only_once_settled():
    assert scan.recorded(T0, T0 + scan.RACY_S + 1) == T0
    for now in (T0, T0 + 1, T0 + scan.RACY_S):
        assert scan.recorded(T0, now) is None, now
    assert scan.recorded(T0 + 5, T0) is None, "a stamp from the future is not settled"
    assert scan.recorded(None, T0) is None


# ── the racy rule ────────────────────────────────────────────────────────

def test_a_unit_rewritten_in_its_recorded_second_at_the_same_size_is_found(con, monkeypatch):
    """THE DEFECT: scanned in the second it was written, rewritten in that
    same second at the same size. The old gate recorded the stamp and never
    looked again; the racy rule records none, so the next scan looks."""
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    _apply(con, p, [_ref(T0)], monkeypatch, now=T0)
    row = _row(con)
    assert row["mtime"] is None, "a racy stamp is not recorded"
    assert row["txt_hash"] == hashlib.sha256(b"first").hexdigest(), "its hash goes with its NULL stamp"
    p.bytes["/c/1"] = b"secnd"                      # same size, same second
    p.fetched.clear()
    counts = _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 10)
    assert p.fetched == ["1"] and counts["changed"] == 1
    row = _row(con)
    assert row["mtime"] == T0 and row["txt_hash"] == hashlib.sha256(b"secnd").hexdigest()


def test_a_racy_unit_that_did_not_change_keeps_its_stages(con, monkeypatch):
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    assert _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 1)["added"] == 1
    con.execute("UPDATE documents SET rdf_done=1")
    con.commit()
    counts = _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 1)
    assert counts["changed"] == 0 and _row(con)["mtime"] is None, "still racy: still unrecorded"
    counts = _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 10)
    row = _row(con)
    assert counts["changed"] == 0 and row["mtime"] == T0 and row["rdf_done"] == 1
    p.fetched.clear()
    _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 20)
    assert p.fetched == [], "settled and recorded: the stamp says when, and it says not now"


def test_a_settled_stamp_is_recorded_at_once_and_not_fetched(con, monkeypatch):
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 100)
    assert p.fetched == [], "a new settled unit costs no fetch, as before"
    assert _row(con)["mtime"] == T0 and _row(con)["txt_hash"] is None


# ── the cursor's word ────────────────────────────────────────────────────

@pytest.mark.parametrize("moved", [True, False])
def test_the_cursors_word_makes_the_gate_look_under_an_unchanged_stamp(con, monkeypatch, moved):
    """A container plugin's refs carry the CONTAINER's stat: bytes that moved
    under it (64e2ff86's digests) were seen by the cursor and dropped by the
    gate. `look` carries the cursor's word to the gate."""
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 100)
    con.execute("UPDATE documents SET txt_hash=?, rdf_done=1", (hashlib.sha256(b"first").hexdigest(),))
    con.commit()
    _apply(con, p, [_ref(T0)], monkeypatch, now=T0 + 200)
    assert p.fetched == []
    if moved:
        p.bytes["/c/1"] = b"secnd"
    counts = _apply(con, p, [_ref(T0, look=True)], monkeypatch, now=T0 + 300)
    assert p.fetched == ["1"]
    assert counts["changed"] == (1 if moved else 0)
    assert _row(con)["rdf_done"] == (0 if moved else 1)


# ── the carry ────────────────────────────────────────────────────────────

def test_a_row_holding_the_plugins_old_stamp_is_restamped_without_a_fetch(con, monkeypatch):
    """RULE 1: a plugin whose stamp formula changed (met's sum of mtimes)
    re-reads nothing on deploy — today's gate would have skipped the row."""
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    _held_by_the_old_gate(con, 3 * T0)                              # the old formula's value
    counts = _apply(con, p, [_ref(T0, carried_from=(3 * T0, 5))], monkeypatch, now=T0 + 200)
    row = _row(con)
    assert p.fetched == [] and counts["changed"] == 0
    assert row["mtime"] == T0 and row["rdf_done"] == 1


@pytest.mark.parametrize("why", ["look", "other-stamp", "racy"])
def test_the_carry_gives_way(con, monkeypatch, why):
    p = _Plugin()
    p.bytes["/c/1"] = b"first"
    _held_by_the_old_gate(con, 3 * T0)
    ref = _ref(T0, carried_from=(3 * T0, 5))
    now = T0 + 200
    if why == "look":
        ref = replace(ref, look=True)
    elif why == "other-stamp":
        ref = replace(ref, carried_from=(3 * T0 - 1, 5))
    else:
        now = T0 + 1
    _apply(con, p, [ref], monkeypatch, now=now)
    assert p.fetched == ["1"], why


def test_a_carried_row_somewhere_else_is_relocated_without_a_fetch(con, monkeypatch):
    p = _Plugin()
    p.bytes["/c/1"] = p.bytes["/d/1"] = b"first"
    _held_by_the_old_gate(con, 3 * T0)
    con.execute("UPDATE documents SET error='x'")
    con.commit()
    counts = _apply(con, p, [_ref(T0, locator="/d/1", carried_from=(3 * T0, 5))], monkeypatch,
                    now=T0 + 200)
    row = con.execute("SELECT path, mtime, error, rdf_done FROM documents").fetchone()
    assert p.fetched == [] and counts["relocated"] == 1
    assert tuple(row) == ("/d/1", T0, None, 1)


# ── a ref with no stamp (wikidata, 2026-12-18) ───────────────────────────

def _unstamped_row(con, path="/dump1#7", txt_hash=None):
    """A row as wikidata's first scan writes it: no stamp, no hash, parsed."""
    con.execute("INSERT INTO documents(uid,source,native_id,path,txt_hash,rdf_done,updated_at) "
                "VALUES('t:1','t','1',?,?,1,0)", (path, txt_hash))
    con.commit()


class _MovesAlone(_Plugin):
    ORIGIN_MOVES_ALONE = True


@pytest.mark.parametrize("held_hash", [False, True])
def test_a_changed_unit_of_the_next_dump_with_no_stamp_is_hashed_and_changed(con, monkeypatch, held_hash):
    """Wikidata's refs carry no (mtime, size) and a dump the cursor never saw
    gives no word: every entity of the 2026-11 dump read as RELOCATED, its
    path moved and its marks kept, never hashed — the update then built
    from the previous dump's lines."""
    p = _MovesAlone()
    p.bytes["/dump1#7"] = b'{"id":"Q1","claims":{}}'
    p.bytes["/dump2#9"] = b'{"id":"Q1","claims":{"P31":[5]}}'
    _unstamped_row(con, txt_hash=hashlib.sha256(p.bytes["/dump1#7"]).hexdigest() if held_hash else None)
    ref = DocRef(source_id="t", native_id="1", locator="/dump2#9")
    counts = _apply(con, p, [ref], monkeypatch, now=T0 + 200)
    row = _row(con)
    assert counts["changed"] == 1 and counts["relocated"] == 0, counts
    assert row["path"] == "/dump2#9" and row["rdf_done"] == 0
    assert row["txt_hash"] == hashlib.sha256(p.bytes["/dump2#9"]).hexdigest()


def test_an_unchanged_unit_of_the_next_dump_with_no_stamp_keeps_its_stages(con, monkeypatch):
    """The same bytes at the next dump's locator: hashed against the line the
    row still names (`_held_hash`), relocated, every mark kept (RULE 1)."""
    p = _MovesAlone()
    p.bytes["/dump1#7"] = p.bytes["/dump2#9"] = b'{"id":"Q1"}'
    _unstamped_row(con)
    counts = _apply(con, p, [DocRef(source_id="t", native_id="1", locator="/dump2#9")], monkeypatch,
                    now=T0 + 200)
    row = _row(con)
    assert counts["relocated"] == 1 and counts["changed"] == 0, counts
    assert row["path"] == "/dump2#9" and row["rdf_done"] == 1
    assert row["txt_hash"] == hashlib.sha256(b'{"id":"Q1"}').hexdigest()


def test_a_ref_with_no_stamp_at_its_own_locator_is_not_fetched(con, monkeypatch):
    p = _MovesAlone()
    p.bytes["/dump1#7"] = b'{"id":"Q1"}'
    _unstamped_row(con)
    _apply(con, p, [DocRef(source_id="t", native_id="1", locator="/dump1#7")], monkeypatch, now=T0 + 200)
    assert p.fetched == []


def test_wikidata_compares_the_next_dump_with_the_line_the_row_names():
    from app.plugins.wikidata.source import WikidataSource
    assert WikidataSource.ORIGIN_MOVES_ALONE is True


def test_a_batch_times_its_write_phase(con, monkeypatch):
    # the scan's progress line splits a batch's write phase (München,
    # 2026-12-18): lock wait, statements, commit — accumulated across batches
    plugin = _Plugin()
    plugin.bytes["/c/1"] = b"hello"
    monkeypatch.setattr(discovery.time, "time", lambda: T0 + 0.5)
    timing: dict = {}
    for _ in range(2):
        counts = {k: 0 for k in KEYS}
        assert discovery._apply_batch(con, plugin, [_ref(T0 - 10)], counts, None, wait=True,
                                      withdraw=None, collection=None, timing=timing)
    assert timing["statements"] >= 1
    assert all(timing[k] >= 0.0 for k in ("lock_s", "write_s", "commit_s"))
