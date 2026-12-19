"""A wikidata pack pass that stops says why, is asked again, and is no error
(München's reading, 2026-12-03 17:26:28Z).

The pass ran 16 minutes. In that time the scan said only "still walking; 0
units taken so far", because the scan gave the pack no log, so every line
it wrote was dropped. It then stopped "before the end" with nothing naming
why: no room within its bound, or its pool failed.

The slice scope that followed raised "the pack ... has no class tree yet"
as a plain PackError, and the scan logged "scan failed" with a traceback:
a deferral written as an error.

Nothing asked for the rest of the pass before the scan interval came
round, 360 minutes later.
"""
from __future__ import annotations

import hashlib
import shutil
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.engines import discovery
from app.node import worker_scan
from app.node import worker_acquire
from app.node import worker_shared
from app.pack import slicing
from app.plugins.base import DiscoverState
from app.plugins.wikidata import pack
from app.plugins.wikidata import source as wd_source
from tests.test_plugins_wikidata_families import CLASSES, _line
from tests.test_plugins_wikidata_source import a_dump, entity_lines

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"


@pytest.fixture(autouse=True)
def fresh():
    pack.reset_caches()
    yield
    pack.reset_caches()
    worker_scan._take_owed_scans()
    worker_acquire._scan_owed_why.clear()


def _dump(root: Path) -> Path:
    return a_dump(root, lines=entity_lines() + [_line(o) for o in CLASSES])


def _said(con) -> list[str]:
    return [r["message"] for r in con.execute("SELECT message FROM events ORDER BY id")]


# ---- a pack not built yet is a deferral -----------------------------------------------------

def _family_collection(tmp_path: Path):
    from app.hold.codex import License, Parser
    from tests.hold.conftest import pubmed
    corpus = tmp_path / "corpus"
    dump = _dump(corpus)
    meta = pack.build(dump, languages=("en",), chunk=4, workers=1)
    raw = pack.creation_map(dump)
    sha = "sha256:" + hashlib.sha256(raw).hexdigest()
    d = tmp_path / "wikidata"
    (d / "shard" / "slicing").mkdir(parents=True)
    codex = pubmed(plugin="wikidata", parser=Parser("wikidata", 2), license=License("green", None),
                   slicing=slicing.family_block(sha))
    (d / "shard" / "codex.json").write_bytes(codex.canonical())
    (d / "shard" / slicing.map_member(sha)).write_bytes(raw)
    (d / "state").mkdir()
    c = collections_mod.Collection(name="wikidata", plugin="wikidata", profile=None, embed_mode_default=None,
                                   corpus_dir=corpus, manifest_path=d / "state" / "manifest.sqlite",
                                   fts_dir=d / "index", lance_dir=d / "lance")
    return c, dump, meta


def test_a_pack_stopped_before_its_class_tree_defers_the_slicing_and_raises_no_error(isolated_config,
                                                                                    tmp_path):
    c, dump, meta = _family_collection(tmp_path)
    raw = pack.creation_map(dump)
    # as the pass left it at 17:26:28Z: its chunks, no class tree, no codes
    pack._write_meta(pack.pack_dir(dump), {**meta, "subclass_done": False, "families_done": False,
                                           "families_codes": {}})
    pack.reset_caches()
    with pytest.raises(pack.NotYet, match="no class tree yet"):
        pack.ensure_codes(dump, raw, workers=1)
    assert issubclass(pack.NotYet, pack.PackError), "every caller that refuses on a PackError still does"
    with pytest.raises(slicing.ContextUnavailable, match="no class tree yet"):
        slicing.context_for(c)
    # the slice scope waits on it as on any deferral: the stages wait, no traceback
    from app.engines import slice_scope
    con = db.connect(c)
    try:
        out = slice_scope.apply(con, replace(c, slices=("family=place",)))
        assert "no class tree yet" in out.get("deferred", ""), out
    finally:
        con.close()


def test_the_pack_s_own_families_pass_running_is_a_deferral_too(isolated_config, tmp_path):
    c, dump, meta = _family_collection(tmp_path)
    pack._write_meta(pack.pack_dir(dump), {**meta, "families_done": False, "families_codes": {}})
    pack.reset_caches()
    with pytest.raises(slicing.ContextUnavailable, match="being computed by the pack's pass"):
        slicing.context_for(c)


# ---- the pack's lines reach the collection's log --------------------------------------------

def test_where_the_pass_is_keeps_the_scan_s_pace_and_why_it_stops_is_said_every_time():
    said, logged = [], []
    line = wd_source._pack_lines(DiscoverState(corpus_root=Path("."), say=said.append, log=logged.append))
    line(pack.Position("[wikidata] pack: d: 300000 entities, 3 chunk file(s), 40 s"))
    line("[wikidata] pack: d: no room for a child in 600 s: the pass stops here, resumable at its chunk")
    assert said == ["[wikidata] pack: d: 300000 entities, 3 chunk file(s), 40 s"]
    assert logged == [("[wikidata] pack: d: no room for a child in 600 s: the pass stops here, "
                       "resumable at its chunk")]
    only_say: list = []
    wd_source._pack_lines(DiscoverState(corpus_root=Path("."), say=only_say.append))("why")
    assert only_say == ["why"], "a state with no `log` still hears it"
    assert wd_source._pack_lines(DiscoverState(corpus_root=Path("."))) is None


def test_the_always_line_is_written_inside_a_period_and_quiets_the_heartbeat(isolated_config, tmp_path):
    corpus = tmp_path / "corpus_a"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    c = collections_mod.Collection(name="alpha", plugin="gutenberg", profile=None, embed_mode_default=None,
                                   corpus_dir=corpus, manifest_path=tmp_path / "m.db",
                                   fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lance")
    con = db.connect(c)
    p = discovery._Progress(con, every_s=3600.0)
    p.last -= 7200.0                         # a period overdue: the heartbeat would speak
    p.always("[wikidata] pack: d: the pool failed (TimeoutError)")
    assert any(m.startswith("corpus scan: [wikidata] pack: d: the pool failed") for m in _said(con))
    assert not p._due(), "counted as said: no 'still walking' right behind it"


def _stopping_build(lines: list, stop_it: threading.Event | None = None):
    def build(dump, *, languages, log=None, stop=None):
        lines.append(log)
        log(pack.Position(f"[wikidata] pack: {dump.name}: 100000 entities, 1 chunk file(s), 5 s"))
        log(f"[wikidata] pack: {dump.name}: no room for a child in 600 s: the pass stops here")
        if stop_it is not None:
            stop_it.set()
        return {"complete": False}
    return build


def test_a_pack_pass_that_stops_on_its_own_says_why_and_asks_to_be_walked_again(tmp_path, monkeypatch):
    dump = _dump(tmp_path / "corpus")
    said, logged = [], []
    builds: list = []
    monkeypatch.setattr(pack, "build", _stopping_build(builds))
    state = DiscoverState(corpus_root=tmp_path / "corpus", state_dir=tmp_path / "state",
                          stop=threading.Event(), say=said.append, log=logged.append)
    (tmp_path / "state").mkdir()
    refs = list(wd_source.WikidataSource().discover(state))
    assert builds and builds[0] is not None, "the scan hands the pack a log"
    assert [r.scope for r in refs] == ["container"] and "stopped before the end" in refs[0].error
    assert any("no room for a child in 600 s" in m for m in logged), "why it stopped, said"
    assert any("1 chunk file(s)" in m for m in said), "where it was, at the scan's pace"
    assert state.again and dump.name in state.again


def test_a_pack_pass_the_scan_s_stop_ended_asks_nothing(tmp_path, monkeypatch):
    _dump(tmp_path / "corpus")
    stop = threading.Event()
    monkeypatch.setattr(pack, "build", _stopping_build([], stop_it=stop))
    state = DiscoverState(corpus_root=tmp_path / "corpus", state_dir=tmp_path / "state", stop=stop,
                          say=lambda m: None, log=lambda m: None)
    (tmp_path / "state").mkdir()
    list(wd_source.WikidataSource().discover(state))
    assert state.again is None, "the stop's own lines say it, and its owner asks again or not"


# ---- the scan carries it, the worker asks it again ------------------------------------------

@pytest.fixture
def gutenberg(isolated_config, tmp_path):
    corpus = tmp_path / "corpus_a"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    return collections_mod.Collection(
        name="alpha", plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / "m.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lance")


def test_the_scan_hands_the_source_log_and_returns_its_again(gutenberg, monkeypatch):
    con = db.connect(gutenberg)
    plugin = gutenberg.plugin_instance()
    real = type(plugin).discover

    def short(self, state):
        state.log("the pack pass stops here: no room in 600 s")
        state.again = "the pack build of d stopped before the end on its own"
        yield from real(self, state)
    monkeypatch.setattr(type(plugin), "discover", short)
    stats = discovery.sync_collection(con, gutenberg)
    assert stats["again"] == "the pack build of d stopped before the end on its own"
    assert any(m.startswith("corpus scan: the pack pass stops here") for m in _said(con)), \
        "said at once, a scan shorter than a period notwithstanding"


def test_a_walk_ended_short_on_its_own_is_asked_again_at_the_next_round(gutenberg, monkeypatch):
    con = db.connect(gutenberg)
    monkeypatch.setattr(discovery, "sync_collection",
                        lambda c, coll, stop=None: {"seen": 0, "again": "the pack build of d stopped"})
    worker_acquire._scan_only(con, gutenberg, "interval", stop=worker_shared._AnyStop(worker_shared._stop, threading.Event()))
    assert worker_scan._request_owed_scans([gutenberg], {"alpha"}, True, {"alpha": con}, {}) == ["alpha"]
    reason, acquire = worker_acquire._take_discovery_request("alpha")
    assert reason.startswith("asked again: the pack build of d stopped") and acquire is False
    assert worker_scan._request_owed_scans([gutenberg], {"alpha"}, True, {"alpha": con}, {}) == [], "asked once"


def test_a_walk_its_stop_ended_is_not_asked_again_as_one_that_ended_on_its_own(gutenberg, monkeypatch):
    con = db.connect(gutenberg)
    stopping = threading.Event()
    monkeypatch.setattr(worker_shared, "_stop", stopping)

    def scan(c, coll, stop=None):
        stopping.set()                       # the node stops under it
        assert stop.is_set()
        return {"interrupted": True, "again": "x"}
    monkeypatch.setattr(discovery, "sync_collection", scan)
    worker_acquire._scan_only(con, gutenberg, "interval", stop=worker_shared._AnyStop(stopping, threading.Event()))
    assert worker_scan._take_owed_scans() == set(), "a stopping node owes nothing: the next start scans"


# ---- a pack another process writes: busy, not again (architecture's review of fbedb53) ----

def test_a_pack_another_process_writes_says_busy_and_not_again(tmp_path, monkeypatch):
    from app.store import derived
    _dump(tmp_path / "corpus")

    def held(*a, **k):
        raise derived.Busy(tmp_path / "pack" / "lock", {"what": "a records build writes it"})
    monkeypatch.setattr(pack, "build", held)
    state = DiscoverState(corpus_root=tmp_path / "corpus", state_dir=tmp_path / "state",
                          stop=threading.Event(), say=lambda m: None, log=lambda m: None)
    (tmp_path / "state").mkdir()
    refs = list(wd_source.WikidataSource().discover(state))
    assert [r.scope for r in refs] == ["container"] and "deferred" in refs[0].error
    assert state.busy and "a records build writes it" in state.busy
    assert state.again is None, "the worker's round re-asks on `again` only"


def test_the_scan_carries_busy_and_the_worker_does_not_ask_again_on_it(gutenberg, monkeypatch):
    con = db.connect(gutenberg)
    plugin = gutenberg.plugin_instance()
    real = type(plugin).discover

    def busy(self, state):
        state.busy = "pack build deferred: another process writes it"
        yield from real(self, state)
    monkeypatch.setattr(type(plugin), "discover", busy)
    stats = discovery.sync_collection(con, gutenberg)
    assert stats["busy"] == "pack build deferred: another process writes it" and "again" not in stats
    monkeypatch.setattr(discovery, "sync_collection", lambda c, coll, stop=None: {"seen": 0, "busy": "x"})
    worker_acquire._scan_only(con, gutenberg, "interval", stop=worker_shared._AnyStop(worker_shared._stop, threading.Event()))
    assert worker_scan._request_owed_scans([gutenberg], {"alpha"}, True, {"alpha": con}, {}) == [], \
        "busy waits for the interval: no re-scan each round"
