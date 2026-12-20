"""AN UPDATE'S SISTERS PARSE ONCE (W6 of docs/notes/sisters-share-the-work.md;
operator, 2026-12-20: "se ci sono lavori in corso da fare, questo viene fatto
una sola volta"; app/hold/update.py `_records_from`, app/hold/parse_share.py
`update_group`). Two wikipedia sisters — one lineage, two spaces — follow
the origin's next run: the group's writer builds the records of the run, and
her sister takes them, parsing nothing; before the writer has, the sister
waits (bounded), and a sister's records of another run are never taken."""
from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from app.engines import collections as collections_mod
from app.engines import discovery
from app.hold import parse_share
from app.hold import records as rec
from app.hold import snapshot as sn
from app.hold import update, update_state
from app.pack import build as pack_build
from app.pack import records as pack_records
from app.plugins.wikipedia import archive
from app.plugins.wikipedia import source as wsrc
from app.store import db, node_state
from tests.hold import test_template, wiki_runs
from tests.hold.test_update_pass import FIRST_PAGES, NEW, NEW_PAGES, NOW, RUNS, Node, uid
from tests.acquire.mock_http_server import MockServer
from tests.hold.conftest import PLATFORM

SISTER = "wikipedia-nemo"


def _hold(root, name: str, corpus) -> None:
    """Her 2026-10, built from the Codex's first run, as the node holds it."""
    wiki_runs.dump(corpus, wiki_runs.FIRST, FIRST_PAGES)
    c = collections_mod.by_name(name)
    con = db.connect(c)
    try:
        discovery.sync_collection(con, c)
    finally:
        con.close()
    rec.build(root, name, corpus_dir=corpus, snapshot_id="2026-10", log=lambda *_: None)
    sn.create(root, name, snapshot_id="2026-10", log=lambda *_: None)


@pytest.fixture
def sisters(isolated_config, data_dir, config_dir, monkeypatch, tmp_path):
    for cache in (wsrc._stream_cache, archive._groups, archive._layouts):
        cache.clear()
    parse_share.invalidate()
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", PLATFORM)
    from app.acquire import specs
    from app.acquire.spec import Endpoint, Transport
    origin = MockServer(tmp_path / "wikimedia")
    real = specs.ACQUIRE_REGISTRY["wikipedia"]
    monkeypatch.setitem(specs.ACQUIRE_REGISTRY, "wikipedia", dataclasses.replace(
        real, endpoints=(Endpoint(transport=Transport.HTTPS, url=origin.base_url, max_conns=2),),
        snapshot_index=lambda: RUNS, estimated_bytes={**real.estimated_bytes, "tr": 50_000}))
    root, _ = wiki_runs.node_collection(data_dir, config_dir)
    # her sister: the same records, read into another space (another encoder)
    space = test_template.SPACE
    monkeypatch.setattr(test_template, "SPACE", {
        **space, "encoder": {**space["encoder"], "weights": "sha256:" + "e3" * 32}})
    _, cx_b = wiki_runs.node_collection(data_dir, config_dir, SISTER)
    a = Node(root, root / "wikipedia" / "origin", origin)
    b = Node(root, root / SISTER / "origin", origin)
    _hold(root, "wikipedia", a.corpus)
    _hold(root, SISTER, b.corpus)
    a.publish(NEW, NEW_PAGES)
    yield a, b
    parse_share.invalidate()
    origin.shutdown()


def _pass(root, name: str, **kw) -> update.Outcome:
    # each pass runs in a process of its own on the node (`update.run_child`):
    # nothing a sister's pass read before is cached in it
    pack_records.reset_caches()
    kw.setdefault("now", NOW)
    kw.setdefault("fetch_runs", lambda spec: RUNS)
    kw.setdefault("log", lambda m: None)
    return update.run(root, name, **kw)


def _lines(root, name: str, sid: str) -> dict[str, bytes]:
    snap = sn.load(root / name / "shard" / "snapshots" / f"{sid}.json")
    out = {}
    for s in snap.shards:
        for r in pack_records.iter_records(root / name / "shard" / s.path):
            out[r["uid"]] = pack_records.canonical_line(r)
    return out


@pytest.fixture
def parsed(monkeypatch):
    got: list[str] = []
    real = pack_build._record_of
    monkeypatch.setattr(pack_build, "_record_of", lambda c, p, row: got.append(row["uid"]) or real(c, p, row))
    return got


def test_the_two_are_one_update_group_and_the_first_by_name_builds(sisters):
    a, _b = sisters
    g = parse_share.update_group(collections_mod.by_name(SISTER))
    assert g.writer == "wikipedia" and g.names == ("wikipedia",)
    assert parse_share.update_group(collections_mod.by_name("wikipedia")).writer == "wikipedia"


def test_the_second_sister_parses_nothing_and_ends_with_the_same_records(sisters, parsed):
    a, b = sisters
    said: list[str] = []
    got = _pass(a.root, "wikipedia")
    assert got.step == "old-run", got.says
    assert sorted(set(parsed)) == sorted({uid(20), uid(22)}), "the writer parses the changed units"
    parsed.clear()
    got = _pass(b.root, SISTER, log=said.append)
    assert got.step == "old-run", got.says
    assert parsed == [], ("her sister built the run's records: none is parsed again", said)
    assert any("are wikipedia's, who built them: taken, none parsed" in m for m in said)
    mk = update_state.read(b.root, SISTER)
    assert mk["steps"]["records"]["counts"]["taken_from"] == "wikipedia" and "sister_wait" not in mk
    assert _lines(b.root, SISTER, "2026-11") == _lines(a.root, "wikipedia", "2026-11")
    assert sn.load(b.root / SISTER / "shard" / "snapshots" / "2026-11.json").origin_run == NEW


def test_before_the_writer_has_built_the_run_her_sister_waits_and_counts_nothing(sisters, parsed):
    a, b = sisters
    got = _pass(b.root, SISTER)
    assert got.state == "waiting" and got.exit == update.EXIT_WAITING and got.step == "records"
    assert "waits for wikipedia's records of run 20261101" in got.says
    mk = update_state.read(b.root, SISTER)
    assert mk["sister_wait"]["writer"] == "wikipedia" and not mk.get("failure")
    assert parsed == []
    # the writer builds; at the next beat the sister takes hers
    _pass(a.root, "wikipedia")
    parsed.clear()
    got = _pass(b.root, SISTER, now=NOW + timedelta(hours=1))
    assert got.step == "old-run" and parsed == []


def test_a_sister_s_records_of_another_run_are_never_taken(sisters, parsed):
    """The writer has not moved (her newest snapshot is of the first run):
    past the bound, her sister builds her own — her changed units parsed,
    her unchanged ones from her own snapshot, none from the writer's."""
    a, b = sisters
    assert _pass(b.root, SISTER).state == "waiting"
    said: list[str] = []
    got = _pass(b.root, SISTER, now=NOW + update.SISTER_WAIT, log=said.append)
    assert got.step == "old-run", got.says
    assert any("builds its own records of run 20261101: wikipedia's were not built within 36 h" in m
               for m in said)
    assert sorted(set(parsed)) == sorted({uid(20), uid(22)})
    assert "taken_from" not in update_state.read(b.root, SISTER)["steps"]["records"]["counts"]
    b_lines = _lines(b.root, SISTER, "2026-11")
    assert b_lines[uid(20)] != _lines(a.root, "wikipedia", "2026-10")[uid(20)], "the new run's page"
    ctx = update._Ctx(root=b.root, name=SISTER, codex=collections_mod.by_name(SISTER).codex, spec=None,
                      hook=None, collection=collections_mod.by_name(SISTER), now=NOW, stop=None,
                      log=lambda m: None, fetch_records=None, fetch_runs=None)
    assert update._sister_not_taken(ctx, "wikipedia", NEW) == \
        f"her newest snapshot was read in run {wiki_runs.FIRST}"


def test_a_writer_paused_by_the_operator_leaves_the_build_to_her_sister(sisters, parsed):
    """The scheduled-update rules: a sister whose update does not run (here
    paused by the operator) is not waited for; the keeper's own pause is."""
    a, b = sisters
    node_state.set_paused("wikipedia", True, by="the operator")
    parse_share.invalidate()
    assert parse_share.update_group(collections_mod.by_name(SISTER)).writer == SISTER
    got = _pass(b.root, SISTER)
    assert got.step == "old-run", got.says
    assert sorted(set(parsed)) == sorted({uid(20), uid(22)})
    node_state.set_paused("wikipedia", True, by=update.KEEPER_PAUSE_BY)
    assert parse_share.update_group(collections_mod.by_name(SISTER)).writer == "wikipedia"
