"""`hold collection new --re-create`: case F of the collection workflow, a
RE-CREATION (docs/notes/new-collection.md; CLAUDE.md RULE 1). Normattiva,
2026-11-07: its Codex names an engine whose files are lost, and the operator
chose to re-create it with a Codex naming the archived current engine, its
vectors carried over unchanged.

The fixture is that case in small: a built, snapshotted gutenberg collection
`old` with a vector per chunk (fake_embed of its text, stored in f16), and a
recipe making the same records and the same space on another ENGINE. The
card, the CPU twin, the CPU reference and the gate are stood in for, as in
test_collection_new.py; the carry, the seeding, the sample, the digests and
the swap are the real ones."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from app.store import db
from app.engines import embeddings, run_check
from app.surfaces import louise
from app.node import node_create
from app.hold import held_file
from app.hold import calibrate as calib, carry as carry_mod, codex as cx, collection as col, \
    forget as forget_mod, land, records as rec, recreate, snapshot as sn, workflow as wf
from app.pack import records as pack_records
from tests.hold.conftest import KEY, NOW, PLATFORM, WEIGHTS, fake_embed, fake_query_embed
from tests.hold.test_template import ENGINE_TABLE, SPACE, recipe

quiet = lambda *_a, **_k: None                       # noqa: E731
URL = "http://localai:8080"
#: a symmetric space (case B is not F's)
OLD_SPACE = {**SPACE, "query": {"encoder": None, "instruction": None}}
#: the archived current engine: another build of the same weights
NEW_ENGINE = {**ENGINE_TABLE, "build": "b20000", "image": "sha256:" + "d1" * 32}
CARD_RUN = "sha256:run-card"



#: case F waiting at its swap: its own exit code, never a refusal's 2
SWAP_WAITS = 4

def _new_recipe(tmp_path, **space_over) -> str:
    """The re-creation's recipe: the predecessor's, its engine the new one,
    no tolerance stated (it is measured)."""
    space = {k: v for k, v in OLD_SPACE.items() if k != "tolerance"}
    space["encoder"] = {**OLD_SPACE["encoder"], "engine": NEW_ENGINE}
    space.update(space_over.pop("space", {}))
    p = tmp_path / "recipe.json"
    p.write_text(json.dumps(recipe(space=space, **space_over)), encoding="utf-8")
    return str(p)


@pytest.fixture
def held(isolated_config, tmp_path, corpus_dir, monkeypatch):
    """`old`: built, frozen as 2026-08, a vector per chunk, its file naming
    its encoder, shared and embedding everything."""
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    monkeypatch.delenv("LOUISE_PLATFORM_IMAGE", raising=False)
    root = tmp_path / "collections"
    old = col.create_from_recipe(root, "gutenberg", recipe(space=dict(OLD_SPACE)), platform_image=PLATFORM,
                                 embed=fake_embed, embed_query=fake_query_embed, name="old", key=KEY, now=NOW)
    held_file._write_held_file(root, old, URL, api="vega", embed_model="vega-m", share=True, embed="all")
    rec.build(root, "old", corpus_dir=corpus_dir, records_per_shard=2, log=quiet)
    rec.write_validation(root, "old")
    snap = sn.create(root, "old", snapshot_id="2026-08", log=quiet)
    coll = rec._local_collection(root, "old", old)
    con = db.connect(coll)
    try:
        con.execute("INSERT INTO space(id, space_id, dim, pinned_at) VALUES(1, ?, ?, 0)",
                    (old.space_id, old.space.dim))
    finally:
        con.close()
    rows = []
    for s in snap.shards:
        for cid, e in land.cut(old, list(pack_records.iter_records(root / "old" / "shard" / s.path))).items():
            rows.append({"id": cid, "book_id": e["book_id"], "lang": e["lang"], "seq": e["seq"],
                         "chapter": e["chapter"], "text": e["text"], "vector": fake_embed([e["text"]])[0]})
    embeddings.upsert_chunks(rows, collection=coll, dtype=old.space.dtype)
    return root, old, len(rows)


class Counting:
    """The new engine's run: every text it is asked, counted."""

    def __init__(self, fn):
        self.fn, self.calls, self.texts, self.runs = fn, 0, 0, set()

    def __call__(self, texts):
        self.calls += 1
        self.texts += len(texts)
        self.runs = {CARD_RUN}
        return self.fn(texts)


@pytest.fixture
def steps(held, monkeypatch):
    """The card, the twin, calibrate, the CPU reference and the gate stood
    in for; `create` and everything after it real, on the fake encoder."""
    root, _old, _n = held
    seen: dict = {"order": [], "encoder": Counting(fake_embed)}

    def stated_run(recipe_, probe_item=None):
        if recipe_.model.endswith("-cpu"):
            return SimpleNamespace(driver="cpu", weights=WEIGHTS, engine=dict(NEW_ENGINE), run_id="sha256:twin")
        return SimpleNamespace(driver="sycl", weights=WEIGHTS, engine=dict(NEW_ENGINE), run_id=CARD_RUN)
    monkeypatch.setattr(run_check, "stated_run", stated_run)
    monkeypatch.setattr(calib, "http_embed", lambda ctx, **kw: (lambda ep, texts: None))

    def measure(reference, against, *, set_id, texts, embed):
        seen["order"].append("calibrate")
        return {"tolerance": "0.999", "set": set_id, "reference": {"runs": [CARD_RUN]}}
    monkeypatch.setattr(calib, "measure", measure)

    def create_from(root_, plugin, recipe_, *, platform_image=None, encoder=None, name=None, api=None,
                    embed_model=None, **_kw):
        seen["order"].append("create")
        codex = col.create_from_recipe(root_, plugin, recipe_,
                                       platform_image=node_create.preflight_create(recipe_, platform_image),
                                       embed=fake_embed, embed_query=fake_query_embed, name=name, key=KEY,
                                       now=NOW)
        return codex, held_file._write_held_file(root_, codex, encoder, api=api, embed_model=embed_model)
    monkeypatch.setattr(node_create, "create_from", create_from)

    @contextmanager
    def sample_embed(root_, name, codex):
        seen["order"].append("sample")
        yield seen["encoder"]
    monkeypatch.setattr(louise, "_carry_sample_embed", sample_embed)

    real_carry = carry_mod.carry

    def carry(*a, **kw):
        seen["order"].append("carry")
        return real_carry(*a, **kw)
    monkeypatch.setattr(carry_mod, "carry", carry)

    def cpu_reference(a):
        seen["order"].append("cpu-reference")
        return seen.get("cpu_rc", 0)
    monkeypatch.setattr(louise, "cmd_embedder_cpu_reference", cpu_reference)

    def gate(a):
        # as the real gate does: its collection's write lock, held until the
        # command ends (normattiva's swap, 2026-11-07, refused by it)
        from app.hold import collection as col_
        louise._take_write_lock(a.root, col_.resolve(a.root, a.collection)[0], "hold embedder check")
        seen["order"].append("gate")
        return seen.get("gate_rc", 0)
    monkeypatch.setattr(louise, "cmd_embedder_check", gate)
    return seen


def _new(root, recipe_path, *extra):
    return louise.main(["hold", "collection", "new", "gutenberg", "--root", str(root), "--recipe", recipe_path,
                        "--name", "old", "--re-create", "--cpu-model", "vega-m-cpu", "--sample", "4", *extra])


def test_a_re_creation_carries_the_vectors_and_stops_before_the_swap_deleting_nothing(
        held, steps, tmp_path, capsys):
    root, old, chunks = held
    assert chunks > 4, "the fixture holds more chunks than the sample re-encodes"
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "the swap waits for the operator's forget"
    assert steps["order"] == ["calibrate", "create", "sample", "carry", "cpu-reference", "gate"]
    assert steps["encoder"].texts == 4, "the sample alone reached the encoder: N, never the corpus"
    new = col.read(root, "old.next")
    assert new.space_id == old.space_id and new.collection_id != old.collection_id
    assert new.space.encoder.engine.engine_id == cx.engine_from_dict(NEW_ENGINE, "e").engine_id
    assert old.space.encoder.engine.engine_id == cx.engine_from_dict(ENGINE_TABLE, "e").engine_id
    assert recreate.counts(root, "old.next") == recreate.counts(root, "old") == \
        {"documents": recreate.counts(root, "old")["documents"], "vectors": chunks}
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]
    assert kept["sample"]["checked"] == 4 and kept["sample"]["exact"] == 4 and kept["sample"]["verdict"] == "pass"
    assert kept["lance"]["sha256"] == recreate.tree_digest(root / "old" / "lance")["sha256"]
    assert kept["counts"]["to"]["vectors"] == chunks
    err = capsys.readouterr().err
    assert "louise hold collection forget old --yes" in err and "freed" in err
    # nothing deleted: the predecessor whole, held, with its vectors
    assert (root / "old.toml").is_file() and (root / "old" / "lance").is_dir()
    assert col.read(root, "old").collection_id == old.collection_id
    assert recreate.counts(root, "old")["vectors"] == chunks


def test_after_the_operators_forget_the_swap_takes_the_name_and_the_file(held, steps, tmp_path, capsys):
    from app.store import node_state
    root, old, chunks = held
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    made = col.read(root, "old.next")
    assert recreate.predecessor_of(root / "old.next" / "state") == old.collection_id, \
        "the family link (app/rage/family.py) is written at the make, before the forget"
    forget_mod.forget(root, "old")                     # the operator's, in the session that deletes
    steps["order"].clear()
    capsys.readouterr()
    assert _new(root, recipe_path, "--dry-run") == 0, "the runbook's step 5 reads its dry run first"
    said = capsys.readouterr().out
    assert f"kept from the earlier run: {recreate.counts(root, 'old.next')['documents']:,} documents, " \
           f"{chunks:,} vector rows" in said
    assert all(f"{k:<13} kept from an earlier run" in said
               for k in ("calibrate", "tolerance", "make", "carry"))
    assert all(f"{k:<13} runs again (on every run)" in said for k in ("cpu-reference", "gate")), \
        "the dry run says what the run does: the gate against the run that answers now"
    assert steps["order"] == []
    assert _new(root, recipe_path) == 0, "the swap is not refused by the gate of its own run"
    assert "carry" not in steps["order"] and steps["encoder"].texts == 4, "carried once"
    assert steps["order"][-2:] == ["cpu-reference", "gate"]
    name, codex = col.resolve(root, "old")
    assert (name, codex.collection_id) == ("old", made.collection_id)
    assert not (root / "old.next").exists()
    assert recreate.counts(root, "old")["vectors"] == chunks
    import tomllib
    file = tomllib.loads((root / "old.toml").read_text())
    assert file["codex"] == made.collection_id and file["embed"] == "off" and file["share"] is True
    assert file["encoder"]["url"] == URL
    err = capsys.readouterr().err
    assert "louise hold config apply old --set embed=all" in err
    assert "old" not in node_state.paused_collections(), \
        "case F's pause waited for the swap, and ends with it (München, 2026-12-17)"
    assert "old resumed: the pause that waited for the swap ends with it" in err
    assert _new(root, recipe_path) == 0, "done is done: every step kept"
    # THE FAMILY (operator, 2026-11-28): an annotation of the predecessor, forgotten,
    # still applies to the collection that re-created it — the link moved with its folder
    from app.rage import family
    assert recreate.predecessor_of(root / "old" / "state") == old.collection_id
    assert set(family.family(root, made.collection_id, [SimpleNamespace(name="old", codex=col.read(root, "old"))])) == \
        {made.collection_id, old.collection_id}


def test_a_re_creation_of_a_hidden_collection_is_hidden_from_its_make_to_after_the_swap(held, steps, tmp_path,
                                                                                       capsys):
    """HIDDEN IS WHAT A READER MAY SEE, AND A RE-CREATION IS THE SAME
    COLLECTION TO ITS READERS (found 2026-12-19). The interim was created
    with a file of its own — no `hidden = true` (07 §7.8), and an id the
    users tab's lists (07 §7.4, by id) did not name — so the re-creation of a
    hidden collection was shown to every reader from its make, and by the
    users tab still after the swap. It is hidden from the file it is created
    with, the lists name both ids while both are held, and its own alone
    after the swap."""
    import tomllib

    from app.ask import auth, users
    from app.engines import collections as collections_mod
    root, old, _chunks = held
    bea = auth.Viewer("bea", "user")
    users.add("bea")
    users.set_profile("bea", hide_collections=[old.collection_id])
    text = (root / "old.toml").read_text(encoding="utf-8")
    (root / "old.toml").write_text(text.replace("\n", "\nhidden = true\n", 1), encoding="utf-8")
    assert tomllib.loads((root / "old.toml").read_text())["hidden"] is True, "after its codex line"
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    made = col.read(root, "old.next")
    assert tomllib.loads((root / "old.next.toml").read_text())["hidden"] is True, "by its file, from the create"
    users._cache = None
    assert users.hidden_ids(bea) == {old.collection_id, made.collection_id}, "by the tab: both, while both are held"
    assert "old.next: hidden from bea as the collection it re-creates is" in capsys.readouterr().err
    forget_mod.forget(root, "old")
    assert _new(root, recipe_path) == 0
    users._cache = None
    assert users.hidden_ids(bea) == {made.collection_id}, "the forgotten id is gone from the lists"
    assert tomllib.loads((root / "old.toml").read_text())["hidden"] is True
    assert collections_mod.hidden_from(bea, SimpleNamespace(codex=col.read(root, "old"), hidden=False))


def test_a_stop_after_the_carry_resumes_without_carrying_again(held, steps, tmp_path):
    root, _old, _n = held
    steps["cpu_rc"] = 1
    assert _new(root, _new_recipe(tmp_path)) == 1
    assert steps["order"] == ["calibrate", "create", "sample", "carry", "cpu-reference"]
    steps["order"].clear()
    steps["cpu_rc"] = 0
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert steps["order"] == ["cpu-reference", "gate"], "calibrate, make and carry checked, not redone"
    assert steps["encoder"].calls == 1, "the sample was not re-encoded"


def test_a_sample_worse_than_the_tolerance_refuses_and_carries_nothing(held, steps, tmp_path, capsys):
    root, _old, chunks = held
    steps["encoder"].fn = lambda texts: fake_embed(texts, tag=b"another function")
    assert _new(root, _new_recipe(tmp_path)) == 1
    assert "carry" not in steps["order"] and "cpu-reference" not in steps["order"]
    first = capsys.readouterr().err
    assert "below tolerance 0.999" in first
    assert _new(root, _new_recipe(tmp_path)) == 1
    seed_of = lambda err: err.split("(seed ", 1)[1].split(";", 1)[0].split(")", 1)[0]  # noqa: E731
    assert seed_of(capsys.readouterr().err) == seed_of(first), \
        "the same request on the same run draws the same chunks: a failure is not drawn away"
    assert not (root / "old.next" / "lance").exists(), "not a vector copied"
    assert recreate.counts(root, "old.next")["documents"] in (None, 0)
    assert recreate.counts(root, "old")["vectors"] == chunks
    assert "carry" not in json.loads(wf.progress_path("old").read_text())["steps"]


def test_a_re_creation_keeps_the_space_and_the_records_and_changes_something(held, steps, tmp_path, capsys):
    root, _old, _n = held
    for over, says in (({"space": {"dim": 384}}, "space is not old's"),
                       ({"parser": {"id": "gutenberg", "version": 99}}, "records are not old's"),
                       ({"space": {"encoder": {**OLD_SPACE["encoder"]}}}, "nothing to re-create")):
        steps["order"].clear()
        assert _new(root, _new_recipe(tmp_path, **over)) == 2, over
        assert steps["order"] == [], "refused before anything is measured"
        assert says in capsys.readouterr().err, over
    assert not (root / "old.next").exists()


def test_the_carry_asks_for_the_predecessors_pause_while_the_worker_holds_it(held, steps, tmp_path, capsys):
    """RULE 1: a tool that needs the worker's writers asks for a stop."""
    from app.hold import lock as lock_mod
    root, _old, _n = held
    worker = lock_mod.take(lock_mod.state_dir(root, "old"), "old", "the worker")
    try:
        assert _new(root, _new_recipe(tmp_path)) == 3
    finally:
        worker.release()
    assert "louise node pause old" in capsys.readouterr().err
    assert "carry" not in steps["order"] and steps["encoder"].calls == 0
    steps["order"].clear()
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "resumed at the carry once it is let go"
    assert steps["order"] == ["sample", "carry", "cpu-reference", "gate"]


def test_the_new_one_s_manifest_held_open_refuses_the_carry_before_a_part_is_seeded(
        held, steps, tmp_path, monkeypatch, capsys):
    """München, 2026-12-16 (wikipedia-nemo, case J; the same carry here): a
    manifest made for the new collection after its make and held open by
    another process refused the carry at its removal, after the parts were
    seeded and the sample re-encoded. Refused now right after the carry's
    locks: nothing seeded, nothing sampled; once let go, the rerun carries."""
    root, _old, chunks = held
    made = node_create.create_from
    stray: list = []

    def create_from(root_, plugin, recipe_, **kw):
        out = made(root_, plugin, recipe_, **kw)
        stray.append(db.connect(rec._local_collection(root_, "old.next", out[0])))   # kept open
        return out
    monkeypatch.setattr(node_create, "create_from", create_from)
    seeded: list = []
    real_seed = recreate.seed_parts
    monkeypatch.setattr(recreate, "seed_parts", lambda *a, **k: seeded.append(a) or real_seed(*a, **k))
    try:
        assert _new(root, _new_recipe(tmp_path)) not in (0, SWAP_WAITS)
        err = capsys.readouterr().err
        assert "held open by another process" in err and "louise node stop" in err, err
        assert seeded == [] and "sample" not in steps["order"] and steps["encoder"].calls == 0
    finally:
        for con in stray:
            con.close()
    steps["order"].clear()
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "resumed at the carry once it is let go"
    assert steps["order"] == ["sample", "carry", "cpu-reference", "gate"]
    assert len(seeded) == 1 and recreate.counts(root, "old.next")["vectors"] == chunks


def test_a_copy_with_no_room_is_refused_before_a_byte_moves(held, steps, tmp_path, monkeypatch, capsys):
    root, _old, _n = held
    monkeypatch.setattr(recreate, "room", lambda *a, **k: (10 << 30, 1 << 30))
    assert _new(root, _new_recipe(tmp_path)) == 2
    assert "needs 10.0 GiB and 1.0 GiB is free" in capsys.readouterr().err
    assert "carry" not in steps["order"] and not (root / "old.next" / "lance").exists()


def test_a_flag_that_moves_the_endpoint_is_refused(held, steps, tmp_path, capsys):
    root, _old, _n = held
    assert _new(root, _new_recipe(tmp_path), "--encoder", "http://elsewhere:9") == 2
    assert "keeps the predecessor's endpoint" in capsys.readouterr().err and steps["order"] == []


def test_nothing_held_under_the_name_is_nothing_to_re_create(held, steps, tmp_path, capsys):
    root, _old, _n = held
    assert louise.main(["hold", "collection", "new", "gutenberg", "--root", str(root), "--recipe",
                        _new_recipe(tmp_path), "--name", "nothing", "--re-create", "--cpu-model", "m-cpu"]) == 2
    assert "nothing held under 'nothing'" in capsys.readouterr().err


def test_the_steps_are_case_fs_numbered_in_its_order(held, steps, tmp_path, capsys):
    root, _old, _n = held
    _new(root, _new_recipe(tmp_path))
    said = [line.split()[1] for line in capsys.readouterr().err.splitlines()
            if line[:2] in {f"{i}/" for i in range(1, 10)}]
    assert list(dict.fromkeys(said)) == list(wf.ordered(wf.case("F")))


# ---- the dry run (the pilot rule: München reads a dry run before every whole run) ----

def _louise_error(err: str) -> str:
    """The refusal `main` printed: its last `louise: ` line."""
    return [line for line in err.splitlines() if line.startswith("louise: ")][-1]


def test_a_dry_run_writes_nothing_and_says_what_the_run_would_do(held, steps, tmp_path, capsys):
    root, old, chunks = held
    recipe_path = _new_recipe(tmp_path)
    before = recreate.tree_digest(tmp_path)
    assert _new(root, recipe_path, "--dry-run") == 0
    assert recreate.tree_digest(tmp_path) == before, "not a byte written under the node's roots"
    assert steps["order"] == [] and steps["encoder"].calls == 0, "stopped before calibrate"
    said = capsys.readouterr().out
    documents = recreate.counts(root, "old")["documents"]
    assert "space.encoder.engine (the engine alone, as expected)" in said
    assert f"space_id    {old.space_id} kept (old's)" in said
    assert f"{documents:,} documents, {chunks:,} vector rows" in said and "counted from old at " in said
    assert "free where old.next is made: enough" in said
    assert "louise node pause old" in said
    plan = [line.split()[1] for line in said.splitlines() if line.startswith("    ") and "/" in line.split()[0]]
    assert plan == list(wf.ordered(wf.case("F")))
    assert "1/9 resolve       ran in this dry run" in said and "3/9 calibrate     would run" in said
    seed = said.split("seed ", 1)[1].split()[0]
    # the whole run, after it, draws with the seed the dry run printed
    assert _new(root, recipe_path) == SWAP_WAITS
    assert json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]["sample"]["seed"] == seed


def test_a_dry_run_takes_no_lock(held, steps, tmp_path, capsys):
    """While the worker holds the predecessor's write lock the whole run
    stops at the carry (exit 3); the dry run reads, and is not stopped."""
    from app.hold import lock as lock_mod
    root, _old, _n = held
    recipe_path = _new_recipe(tmp_path)
    worker = lock_mod.take(lock_mod.state_dir(root, "old"), "old", "the worker")
    try:
        before = recreate.tree_digest(tmp_path)
        assert _new(root, recipe_path, "--dry-run") == 0
        assert recreate.tree_digest(tmp_path) == before
    finally:
        worker.release()


@pytest.mark.parametrize("over, extra, name, says", [
    ({"space": {"dim": 384}}, (), "old", "space is not old's"),
    ({"parser": {"id": "gutenberg", "version": 99}}, (), "old", "records are not old's"),
    ({"space": {"encoder": {**OLD_SPACE["encoder"]}}}, (), "old", "nothing to re-create"),
    ({}, ("--encoder", "http://elsewhere:9"), "old", "keeps the predecessor's endpoint"),
    ({}, (), "nothing", "nothing held under 'nothing'"),
    ({}, (), "old", "needs 10.0 GiB and 1.0 GiB is free"),
], ids=["space", "records", "itself", "endpoint", "no-predecessor", "no-room"])
def test_a_dry_run_refuses_what_the_run_refuses(held, steps, tmp_path, monkeypatch, capsys,
                                                 over, extra, name, says):
    root, _old, _n = held
    if says.startswith("needs"):
        monkeypatch.setattr(recreate, "room", lambda *a, **k: (10 << 30, 1 << 30))
    recipe_path = _new_recipe(tmp_path, **over)

    def new(*more):
        return louise.main(["hold", "collection", "new", "gutenberg", "--root", str(root), "--recipe",
                            recipe_path, "--name", name, "--re-create", "--cpu-model", "vega-m-cpu",
                            "--sample", "4", *extra, *more])
    before = recreate.tree_digest(tmp_path)
    dry_rc = new("--dry-run")
    dry = _louise_error(capsys.readouterr().err)
    assert recreate.tree_digest(tmp_path) == before, "a refused dry run writes nothing either"
    assert steps["order"] == []
    rc = new()
    assert (dry_rc, dry) == (rc, _louise_error(capsys.readouterr().err)), "the same exit, the same sentence"
    assert rc == 2 and says in dry


def test_a_toml_recipe_with_no_variant_runs_as_its_dry_run_said(held, steps, tmp_path, capsys):
    """München, 2026-11-07: the recipe is TOML, which has no null, so its
    engine table carries no `variant`; the dry run passed and the run stopped
    at calibrate on "missing field(s) variant" — the engine went to
    engine_from_dict raw. Both now read it through the recipe reader
    (`variant` absent is null) at resolve, and the run gets as far as its
    dry run said."""
    root, _old, _n = held
    no_variant = {k: v for k, v in NEW_ENGINE.items() if k != "variant"}
    space = {k: v for k, v in OLD_SPACE.items() if k != "tolerance"}
    space["encoder"] = {**OLD_SPACE["encoder"], "engine": no_variant}
    recipe_path = _new_recipe(tmp_path, space=space)
    assert _new(root, recipe_path, "--dry-run") == 0
    capsys.readouterr()
    assert _new(root, recipe_path) == SWAP_WAITS, "the run stops at the swap, as a re-creation does"
    assert "missing field" not in capsys.readouterr().err
    assert "carry" in steps["order"] and "gate" in steps["order"]


def test_a_malformed_engine_is_refused_by_the_dry_run_as_by_the_run(held, steps, tmp_path, capsys):
    """The dry run builds both engines, so an engine the run cannot use is
    refused before calibrate, with the run's own sentence and exit."""
    root, _old, _n = held
    bad = {**NEW_ENGINE, "args": "llama-server"}
    space = {k: v for k, v in OLD_SPACE.items() if k != "tolerance"}
    space["encoder"] = {**OLD_SPACE["encoder"], "engine": bad}
    recipe_path = _new_recipe(tmp_path, space=space)
    before = recreate.tree_digest(tmp_path)
    dry_rc = _new(root, recipe_path, "--dry-run")
    dry = _louise_error(capsys.readouterr().err)
    assert recreate.tree_digest(tmp_path) == before and steps["order"] == []
    rc = _new(root, recipe_path)
    assert (dry_rc, dry) == (rc, _louise_error(capsys.readouterr().err)) and rc == 2
    assert "args is a list of strings" in dry


# ---- the pieces ---------------------------------------------------------------

def test_the_carried_file_is_the_predecessors_but_its_codex_and_embed():
    text = ('codex = "sha256:aa"\ntitle = "N"\nslices = "all"\nkinds = ["records", "vectors"]\n'
            'embed = "p2p"\nshare = true\n\n[encoder]\nurl = "http://x"\napi = "vega"\n'
            'embed_model = "m"\nquery_model = "m"\nbatch = 16\n')
    out, mode = recreate.carried_file(text, "sha256:bb")
    import tomllib
    a, b = tomllib.loads(text), tomllib.loads(out)
    assert mode == "p2p" and b["codex"] == "sha256:bb" and b["embed"] == "off"
    assert {k: v for k, v in b.items() if k not in ("codex", "embed")} == \
        {k: v for k, v in a.items() if k not in ("codex", "embed")}
    with pytest.raises(cx.CodexError):
        recreate.carried_file('title = "no codex"\n', "sha256:bb")


def test_a_tree_digest_sees_one_byte(tmp_path):
    a = tmp_path / "a"
    (a / "d").mkdir(parents=True)
    (a / "d" / "f").write_bytes(b"x" * 1000)
    (a / "g").write_bytes(b"y")
    b = tmp_path / "b"
    import shutil
    shutil.copytree(a, b)
    assert recreate.tree_digest(a) == recreate.tree_digest(b)
    (b / "d" / "f").write_bytes(b"x" * 999 + b"z")
    assert recreate.tree_digest(a)["sha256"] != recreate.tree_digest(b)["sha256"]
    assert recreate.tree_digest(tmp_path / "none") == {"files": 0, "bytes": 0, "sha256": None}


@pytest.mark.own_files("a", "shard/parts/", "vectors")
def test_the_forget_plan_names_the_shared_folders_and_frees_only_what_is_not_linked(tmp_path, monkeypatch):
    """`forget --dry-run` named the directory alone and under-said the SHARD,
    origin and bundles folders its links point at; the size counts a part
    the re-created collection hard-linked as kept."""
    root, shards, origins = tmp_path / "collections", tmp_path / "shards", tmp_path / "origins"
    monkeypatch.setenv("SHARDS_ROOT", str(shards))
    monkeypatch.setenv("ORIGINS_ROOT", str(origins))
    for d in (root / "p", root / "p.next", shards / "p" / "parts", origins / "p"):
        d.mkdir(parents=True)
    (root / "p" / "shard").symlink_to(shards / "p", target_is_directory=True)
    (root / "p" / "origin").symlink_to(origins / "p", target_is_directory=True)
    (root / "p.next" / "origin").symlink_to(origins / "p", target_is_directory=True)
    (shards / "p" / "parts" / "a").write_bytes(b"a" * 4096)
    (root / "p" / "vectors").write_bytes(b"v" * 1024)
    os.link(shards / "p" / "parts" / "a", root / "p.next" / "a")      # seeded: one inode, two names
    (root / "p.toml").write_text('codex = "sha256:00"\n')
    plan = recreate.forget_plan(root, "p")
    assert str(shards / "p") in plan["would_remove"] and str(origins / "p") in plan["kept"]
    assert plan["bytes"] >= 4096 + 1024 and plan["freed"] == plan["bytes"] - 4096


# ---- the build area (storage-tiering.md §8, operator 2026-11-07) ----

def _the_nodes_own(root, monkeypatch) -> None:
    """`root` made the node's own (`<LOUISE_ROOT>/collections`): the build
    area places only there; its collection files then live in CONFIG_DIR."""
    from app.engines import collections as collections_mod
    monkeypatch.setenv("LOUISE_ROOT", str(root.parent))
    dst = collections_mod.config_toml_path("old")
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(root / "old.toml", dst)


def test_with_a_build_area_the_copy_is_built_there_and_the_swap_moves_it_to_the_data_pool(
        held, steps, tmp_path, monkeypatch, capsys):
    """Case F: `<name>.next`'s table is carried onto the build area, proven
    byte for byte there; at the swap, after the operator's forget, it moves
    to the data pool under the name — the same bytes, the build area
    emptied."""
    from app.store import config, node_state, vector_place
    root, _old, chunks = held
    _the_nodes_own(root, monkeypatch)
    build = tmp_path / "ssd3"
    build.mkdir()
    monkeypatch.setattr(config, "BUILD_DIR", build)
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path, "--dry-run") == 0
    said = capsys.readouterr().out
    assert f"vectors     built in the build area, {build / 'lance' / 'old.next'}; moved to the data pool " \
           f"at the swap" in said
    assert "free where old.next is made: enough" in said, "one filesystem here: one line"
    assert _new(root, recipe_path) == SWAP_WAITS
    link = root / "old.next" / "lance"
    assert link.is_symlink() and vector_place.physical(link) == build / "lance" / "old.next"
    digest = recreate.tree_digest(root / "old" / "lance")
    assert recreate.tree_digest(link) == digest, "carried onto the build area, byte for byte"
    assert recreate.counts(root, "old.next")["vectors"] == chunks
    forget_mod.forget(root, "old")
    capsys.readouterr()
    assert _new(root, recipe_path) == 0
    lance = root / "old" / "lance"
    assert lance.is_dir() and not lance.is_symlink(), "the swap moved the table to the data pool"
    assert recreate.tree_digest(lance) == digest
    assert recreate.counts(root, "old")["vectors"] == chunks
    assert not any((build / "lance").iterdir()), "nothing left in the build area"
    assert "old" not in node_state.paused_collections()
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["swap"]["result"]
    assert kept["vectors"]["tier"] == "hot" and kept["vectors"]["rows"] == chunks


def test_a_swap_whose_move_is_refused_is_not_done_and_resumes(held, steps, tmp_path, monkeypatch, capsys):
    from app.store import config, vector_place
    root, _old, chunks = held
    _the_nodes_own(root, monkeypatch)
    build = tmp_path / "ssd3"
    build.mkdir()
    monkeypatch.setattr(config, "BUILD_DIR", build)
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    forget_mod.forget(root, "old")
    real = vector_place._free
    monkeypatch.setattr(vector_place, "_free", lambda path: (1024, 0))
    assert _new(root, recipe_path) == 2
    assert "nothing was copied" in capsys.readouterr().err
    link = root / "old" / "lance"
    assert link.is_symlink() and recreate.counts(root, "old")["vectors"] == chunks, \
        "renamed, searched from the build area meanwhile"
    assert not (json.loads(wf.progress_path("old").read_text())["steps"].get("swap") or {}).get("result", {}).get("done")
    from app.store import node_state
    assert "old" in node_state.paused_collections(), "the swap is not done: its pause stands"
    monkeypatch.setattr(vector_place, "_free", real)
    assert _new(root, recipe_path) == 0
    assert not link.is_symlink() and recreate.counts(root, "old")["vectors"] == chunks
    assert "old" not in node_state.paused_collections(), \
        "the resumed swap still knows the pause the rename carried was case F's own"


def test_the_swap_ends_case_fs_pause_only_never_an_operators(held, steps, tmp_path, capsys):
    from app.store import node_state
    root, _old, _chunks = held
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    assert "(case F: paused until the swap)" in (node_state.pause_of("old.next") or {}).get("by", "")
    node_state.set_paused("old.next", True, by="louise node pause old.next")     # the operator's own
    forget_mod.forget(root, "old")
    assert _new(root, recipe_path) == 0
    assert "old" in node_state.paused_collections(), "an operator's pause stands through the swap"
    assert "resumed" not in capsys.readouterr().err


def test_only_the_swap_waits_with_its_own_exit_and_a_refused_run_is_never_mistaken_for_it(
        held, steps, tmp_path, monkeypatch, capsys):
    """legi, 2026-11-12 19:30Z: a re-creation REFUSED (exit 2: its recipe's
    engine was not the live run's) was read by a script as "the swap waits",
    and the predecessor was forgotten with nothing to take its place. The swap
    has its own exit code; a refusal never returns it."""
    from app.surfaces import louise
    root, _old, _chunks = held
    assert louise.EXIT_SWAP_WAITS == SWAP_WAITS != 2
    assert _new(root, _new_recipe(tmp_path), "--encoder", "http://elsewhere:9") == 2, \
        "a refusal is 2"
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "the swap alone is 4"
    assert (root / "old").is_dir(), "nothing deleted by either"


def _drop_vectors(root, name: str, *, marked: bool = False) -> None:
    """The predecessor's vector table gone (legi, 2026-11-12: lost with the
    forget), every embed mark reset — or, `marked`, one left set."""
    import shutil

    from app.store import vector_place
    shutil.rmtree(vector_place.physical(vector_place.table_dir(root, name)), ignore_errors=True)
    con = sqlite3.connect(root / name / "state" / "manifest.sqlite")
    try:
        con.execute("UPDATE documents SET embed_done=0")
        if marked:
            con.execute("UPDATE documents SET embed_done=1 WHERE rowid=(SELECT MIN(rowid) FROM documents)")
        con.commit()
    finally:
        con.close()


def test_a_predecessor_holding_no_vector_is_carried_without_a_sample_and_embeds_from_zero(
        held, steps, tmp_path, capsys):
    """legi, 2026-11-13: her table lost, her marks reset, case F stopped at
    the carry ("not one drawn chunk is held with a vector"). A carry vouches
    for the vectors it TAKES; taking none, it has none to reproduce. Proven
    as A1h proves it: no row, no document marked embedded."""
    root, _old, _chunks = held
    _drop_vectors(root, "old")
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert "sample" not in steps["order"] and steps["encoder"].calls == 0, "nothing re-encoded"
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]
    assert kept["sample"]["verdict"] == "vacuous" and kept["counts"]["to"]["vectors"] == 0
    assert kept["counts"]["to"]["documents"] == kept["counts"]["from"]["documents"] > 0
    assert "holds no vector" in capsys.readouterr().err
    forget_mod.forget(root, "old")
    assert _new(root, _new_recipe(tmp_path)) == 0, "the swap takes the name, with no table to move"
    assert recreate.counts(root, "old") == {"documents": kept["counts"]["to"]["documents"], "vectors": 0}


def test_a_predecessor_with_a_document_marked_embedded_but_no_table_still_fails_its_sample(
        held, steps, tmp_path):
    """Not proven empty: a mark says a vector was written. The sample runs
    and finds none held, which is not a pass, as before."""
    root, _old, _chunks = held
    _drop_vectors(root, "old", marked=True)
    assert _new(root, _new_recipe(tmp_path)) == 1
    assert "carry" not in (json.loads(wf.progress_path("old").read_text())["steps"] or {}) or \
        not json.loads(wf.progress_path("old").read_text())["steps"]["carry"].get("result")


def test_the_dry_run_says_a_vector_free_predecessor_has_no_sample_and_writes_nothing(
        held, steps, tmp_path, capsys):
    """The dry run says what the run does (#600's carry): none drawn, not a
    sample of N with a seed; one mark left, the sample is said as before."""
    root, _old, _chunks = held
    _drop_vectors(root, "old")
    recipe_path = _new_recipe(tmp_path)
    before = recreate.tree_digest(tmp_path)
    assert _new(root, recipe_path, "--dry-run") == 0
    assert recreate.tree_digest(tmp_path) == before, "not a byte written"
    said = capsys.readouterr().out
    assert "sample      none: old holds no vector (no row, no document marked embedded)" in said
    _drop_vectors(root, "old", marked=True)
    assert _new(root, recipe_path, "--dry-run") == 0
    assert "sample      4 chunk(s), seed " in capsys.readouterr().out


def test_a_re_creation_that_changes_facets_carries_index_and_proves_it(held, steps, tmp_path):
    """legi F, 2026-11-13: the carry drops the copied facet marker when the
    facets differ (596fd18: the target counts its own), and its proof of
    index/ then counted that very file — 242 files against 241, exit 1. The
    proof leaves out exactly what the carry took out, and nothing else."""
    from app.ask import facets as ask_facets
    root, old, _chunks = held
    index_dir = root / "old" / "index"
    (index_dir / "segments").mkdir(parents=True, exist_ok=True)
    (index_dir / "segments" / "a.bin").write_bytes(b"x" * 64)
    ask_facets.write_marker(index_dir, "2026-08", "sha256:aa", facets=ask_facets.facets_digest(old))
    recipe_path = _new_recipe(tmp_path, facets=[{"field": "lang", "kind": "flat", "separator": None,
                                                 "authority": None}])
    assert _new(root, recipe_path) == SWAP_WAITS, "carried and proven: the swap waits for the forget"
    new = col.read(root, "old.next")
    assert [f.to_dict() for f in new.facets] != [f.to_dict() for f in old.facets]
    assert not ask_facets.marker_path(root / "old.next" / "index").exists(), "the target counts its own"
    assert ask_facets.marker_path(index_dir).exists(), "the predecessor's is left as it was"
    assert (root / "old.next" / "index" / "segments" / "a.bin").read_bytes() == b"x" * 64
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]
    assert kept["carried"]["dropped"] == ["index/facets/snapshot.json"]
    assert kept["index"]["files"] == recreate.tree_digest(index_dir)["files"] - 1


def test_the_proof_still_sees_any_other_difference_in_index(held, tmp_path):
    """Only the file the carry names is left out: one byte elsewhere is a
    refused copy, as before."""
    import shutil
    from app.ask import facets as ask_facets
    root, old, _chunks = held
    src, dst = root / "old" / "index", root / "copy" / "index"
    (src / "segments").mkdir(parents=True, exist_ok=True)
    (src / "segments" / "a.bin").write_bytes(b"x" * 64)
    ask_facets.write_marker(src, "2026-08", "sha256:aa", facets=ask_facets.facets_digest(old))
    shutil.copytree(src, dst)
    ask_facets.marker_path(dst).unlink()
    dropped = ["index/facets/snapshot.json"]
    assert recreate.tree_digest(src, exclude=["facets/snapshot.json"]) == recreate.tree_digest(dst)
    (dst / "segments" / "a.bin").write_bytes(b"y" * 64)
    assert recreate.tree_digest(src, exclude=[d.split("/", 1)[1] for d in dropped]) != \
        recreate.tree_digest(dst, exclude=[d.split("/", 1)[1] for d in dropped])


# ---- new records where the predecessor holds no vector (the operator, 2026-12-02, "A") ----

def test_new_records_are_refused_while_the_predecessor_holds_vectors(held, steps, tmp_path, capsys):
    root, _old, _n = held
    assert _new(root, _new_recipe(tmp_path, parser={"id": "gutenberg", "version": 99})) == 2
    err = capsys.readouterr().err
    assert "records are not old's" in err and "only where old holds no vector" in err
    assert steps["order"] == [] and not (root / "old.next").exists()


def test_new_records_where_the_predecessor_holds_no_vector_carry_nothing_and_keep_the_corpus(
        held, steps, tmp_path, monkeypatch, capsys):
    """The Met: 8,811 records at record_line 2, not one vector, re-created at
    line 3. Nothing of its records is carried; the new collection reads the
    same origin, so the corpus is never fetched again — and the predecessor's
    forget keeps it, the new collection's origin linking it."""
    root, _old, _n = held
    origins = tmp_path / "origins"
    (origins / "old").mkdir(parents=True)
    (origins / "old" / "MetObjects.csv").write_text("id\n1\n", encoding="utf-8")
    monkeypatch.setenv("ORIGINS_ROOT", str(origins))
    import shutil
    if (root / "old" / "origin").exists() and not (root / "old" / "origin").is_symlink():
        shutil.rmtree(root / "old" / "origin")
    (root / "old" / "origin").symlink_to(origins / "old", target_is_directory=True)
    _drop_vectors(root, "old")
    recipe_path = _new_recipe(tmp_path, parser={"id": "gutenberg", "version": 99})

    before = recreate.tree_digest(tmp_path)
    assert _new(root, recipe_path, "--dry-run") == 0
    assert recreate.tree_digest(tmp_path) == before, "the dry run writes nothing"
    said = capsys.readouterr().out
    assert "to carry    nothing: the records are new (parser) and old holds no vector" in said

    assert _new(root, recipe_path) == SWAP_WAITS
    assert "sample" not in steps["order"] and "carry" not in steps["order"], "nothing carried, none re-encoded"
    kept = json.loads(wf.progress_path("old").read_text())["steps"]
    assert kept["check"]["result"]["rebuilt"] == ["parser"]
    carried = kept["carry"]["result"]
    assert carried["rebuilt"] == ["parser"] and carried["parts"] == {"seeded": "none: the records are new"}
    assert not carried["counts"]["to"]["documents"], "the new collection builds its own records"
    assert os.readlink(root / "old.next" / "origin") == str(origins / "old"), "the same corpus, read where it lies"

    plan = forget_mod.forget(root, "old", dry_run=True)
    assert str(origins / "old") not in plan["would_remove"], "the corpus another collection reads is kept"
    forget_mod.forget(root, "old")
    assert (origins / "old" / "MetObjects.csv").is_file(), "the forget kept the corpus"
    assert _new(root, recipe_path) == 0, "the swap takes the name"
    assert os.readlink(root / "old" / "origin") == str(origins / "old")


def test_a_predecessor_that_gains_a_vector_after_the_check_is_refused_at_the_carry(
        held, steps, tmp_path, monkeypatch):
    root, _old, _n = held
    _drop_vectors(root, "old")
    real = recreate.vectorless

    def after_the_check(root_, name):
        return "1 document marked embedded" if name == "old" else real(root_, name)
    monkeypatch.setattr(recreate, "vectorless", after_the_check)
    assert _new(root, _new_recipe(tmp_path, parser={"id": "gutenberg", "version": 99})) == 2
    done = (json.loads(wf.progress_path("old").read_text())["steps"].get("carry") or {}).get("result")
    assert not done, "nothing was carried"


def test_a_recipe_with_no_space_takes_the_default_and_is_held_to_the_predecessors_space(
        held, steps, tmp_path, monkeypatch, capsys):
    """Case F takes the default where the recipe states no space (amended
    2026-12-15, D7: gutenberg-nemo re-created with its figures side and
    nothing typed), and is refused in words unless the default IS the
    predecessor's space: `old` is not Nemotron's, so it is refused, says
    why, and nothing is measured."""
    from app.hold import default_space
    root, _old, _n = held
    p = tmp_path / "bare.json"
    p.write_text(json.dumps({k: v for k, v in recipe().items() if k != "space"}), encoding="utf-8")

    #: a backend engine (09 §9.3): the default space cuts by tokens, in VeGa's wrapper
    backend = {**NEW_ENGINE, "args": ["${BACKEND}/run.sh", "--addr", "127.0.0.1:${PORT}"],
               "options": {"Model": "${WEIGHTS}", "Embeddings": True}}

    def stated_run(recipe_, probe_item=None):
        return SimpleNamespace(driver="cpu" if recipe_.model.endswith("-cpu") else "sycl",
                               weights=default_space.SPACE["encoder"]["weights"], engine=dict(backend),
                               run_id=CARD_RUN)
    monkeypatch.setattr(run_check, "stated_run", stated_run)
    assert _new(root, str(p)) == 2
    err = capsys.readouterr().err
    assert "space: the platform's default encoder" in err, "the default is said"
    said = _louise_error(err)
    assert "the recipe's space is not old's" in said and "encoder.weights" in said
    assert "states no [space], so it took the platform's default (Nemotron): state old's own [space]" in said
    assert steps["order"] == [] and not (root / "old.next").exists()


def test_the_licence_ack_is_carried_before_the_parts_are_seeded(held, steps, tmp_path, monkeypatch):
    """München, 2026-12-16: louvre.next (yellow-class) refused at 6/9 —
    seeding its parts builds its snapshot, which refuses a collection with no
    ack (invariant 9), and louvre's own ack of the very terms was carried only
    after. Carried first now; again after the copy, which writes the new one's
    state, and the run keeps what the first said when the second finds it
    present."""
    root, _old, _chunks = held
    order: list = []
    real_seed = recreate.seed_parts
    monkeypatch.setattr(recreate, "seed_parts", lambda *a, **k: order.append("seed") or real_seed(*a, **k))
    said = iter(["carried", "present"])
    monkeypatch.setattr(recreate, "carry_ack", lambda *a, **k: order.append("ack") or next(said))
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert order == ["ack", "seed", "ack"]
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]
    assert kept["ack"] == "carried"


def test_the_swap_pauses_a_fetching_predecessor_and_waits_for_its_fetch(held, steps, tmp_path, monkeypatch, capsys):
    """München, 2026-12-17: louvre.next's gate passed and step 9 was refused,
    louvre's own fetch still running (forget's guard). The swap pauses the
    predecessor itself, waits for its fetch, and plans its forget."""
    from app.store import node_state
    from app.acquire import claim as claim_mod
    root, old, _ = held
    seen = iter(["a process holding its acquire.lock", "a process holding its acquire.lock"])
    monkeypatch.setattr(claim_mod, "held_elsewhere", lambda m: next(seen, None))
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "the swap waits for the forget, never refused"
    assert "old" in node_state.paused_collections(), "paused here, as it is forgotten next"
    assert "old paused here" in capsys.readouterr().err
    forget_mod.forget(root, "old")
    assert "old" not in node_state.paused_collections(), "its forget ends the pause"


def test_a_fetch_that_outlives_the_wait_defers_the_swap(held, steps, tmp_path, monkeypatch):
    from app.acquire import claim as claim_mod
    root, old, _ = held
    monkeypatch.setattr(claim_mod, "held_elsewhere", lambda m: "a process holding its acquire.lock")
    monkeypatch.setattr(louise, "SWAP_FETCH_WAIT_S", 0.0)
    assert _new(root, _new_recipe(tmp_path)) == 3, "a deferral: run again, it resumes at the swap"
    assert (root / "old.toml").is_file(), "nothing deleted"
    monkeypatch.setattr(claim_mod, "held_elsewhere", lambda m: None)
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS, "resumed at the swap"


class _Kill(Exception):
    """The process dies here."""


def test_a_swap_whose_rename_was_cut_after_the_folder_moved_finishes_the_rename(held, steps, tmp_path, monkeypatch,
                                                                                capsys):
    """The swap finds the re-created collection BY ITS ID, which is by its
    folder: once the rename has moved the folder, a rerun finds it under the
    name already and renamed nothing — the rename's plan stayed, with what
    comes after the folder in it: the manifest's paths (every document's,
    still under the interim's name: a 44 min walk on wikipedia, the window
    this is cut in), the pause, the collection file. The swap said done over
    a collection whose documents point at a folder that is gone. The plan
    left there is the swap's own to finish."""
    import sqlite3

    from app.hold import rename as rename_mod
    root, _old, chunks = held
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    forget_mod.forget(root, "old")
    real = rename_mod._rewrite_paths

    def dies(*a, **k):
        raise _Kill()
    monkeypatch.setattr(rename_mod, "_rewrite_paths", dies)
    with pytest.raises(_Kill):
        _new(root, recipe_path)
    monkeypatch.setattr(rename_mod, "_rewrite_paths", real)
    plan = root / "old" / "state" / rename_mod.MARKER
    assert plan.is_file() and not (root / "old.next").exists(), "cut after the folder moved: its plan is there"
    capsys.readouterr()
    assert _new(root, recipe_path) == 0
    assert not plan.exists(), "the rename is finished by the swap that began it"
    assert not (root / "old.next.toml").exists() and (root / "old.toml").is_file()
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    try:
        paths = [r[0] for r in con.execute("SELECT path FROM documents")]
    finally:
        con.close()
    assert paths and not [p for p in paths if "old.next" in p], "no document points under the interim's name"
    assert recreate.counts(root, "old")["vectors"] == chunks


# ---- a predecessor that READS a sister's text index (app/hold/text_index.py) -------------------

@pytest.fixture
def reader(held):
    """`old` reads `w`'s text index, as gutenberg-nemo read gutenberg's: the
    language groups under `w/index`, `old`'s own `index/` a catalogue, its
    documents marked indexed."""
    from app.hold import text_index
    root, _old, _chunks = held
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE documents SET rdf_done=1, fts_done=1, chunks=3")
    con.commit()
    (root / "w" / "state").mkdir(parents=True)
    hers = sqlite3.connect(root / "w" / "state" / "manifest.sqlite")
    con.backup(hers)                                 # `w` marks the same documents: it wrote the index
    hers.close()
    con.close()
    for lang in ("en", "fr"):
        g = root / "w" / "index" / lang
        g.mkdir(parents=True)
        (g / "meta.json").write_text("{}", encoding="utf-8")
        (g / "seg.store").write_bytes(b"the words")
    (root / "old" / "index" / "_catalog").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "_catalog" / "c.store").write_bytes(b"cat")
    text_index.write_placement(root, "old", "w/index", "id1", writer="w")
    text_index.invalidate()
    return root


def test_a_reader_s_copy_that_holds_the_groups_itself_is_proven_as_each_reads_it(reader, steps, tmp_path, monkeypatch):
    """Identities unknown or different, the successor holds a copy of the
    groups (ecbcd9c4): its own folder then holds what its predecessor's
    never did. The proof compared the two folders and refused this copy
    ("index/ (1 files … against 5 files)"); it is of the index AS EACH ONE
    READS IT."""
    from app.hold import text_index
    root = reader
    monkeypatch.setattr(carry_mod, "_identities", lambda r, a, b: ("one", "another"))
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert text_index.placement(root, "old.next") is None
    assert {g.name for g in text_index.group_dirs(root / "old.next" / "index")} == {"en", "fr"}
    assert text_index.index_digest(root, "old.next") == text_index.index_digest(root, "old")
    kept = json.loads(wf.progress_path("old").read_text())["steps"]["carry"]["result"]
    assert kept["index"] == text_index.index_digest(root, "old.next")


def test_a_reader_s_copy_that_joins_the_same_index_is_proven_by_its_own_folder(reader, steps, tmp_path, monkeypatch):
    from app.hold import text_index
    root = reader
    monkeypatch.setattr(carry_mod, "_identities", lambda r, a, b: ("id1", "id1"))
    assert _new(root, _new_recipe(tmp_path)) == SWAP_WAITS
    assert text_index.placement(root, "old.next")["dir"] == "w/index"
    assert not text_index.group_dirs(root / "old.next" / "index"), "the same files: nothing to hash twice"


def test_a_copy_that_does_not_read_what_its_predecessor_read_is_refused_by_the_proof(
        reader, steps, tmp_path, monkeypatch, capsys):
    """gutenberg-nemo, 2026-12-17, as the carry was then: the two folders
    are byte for byte the same — a catalogue and no group — and the copy
    searches nothing. The proof refuses it, and nothing is recorded: the
    swap cannot follow."""
    root = reader
    monkeypatch.setattr(carry_mod, "_reader_join", lambda r, a, b: (False, None))
    # the carry's own end says it first (app/hold/change.py `held_to`,
    # tests/hold/test_reads_elsewhere.py); the proof is the second net, alone here
    from app.hold import change
    monkeypatch.setattr(change, "held_to", lambda *a, **k: None)
    capsys.readouterr()
    assert _new(root, _new_recipe(tmp_path)) not in (0, SWAP_WAITS)
    err = capsys.readouterr().err
    assert "old.next is not old's copy" in err and "index/" in err
    assert recreate.tree_digest(root / "old" / "index") == recreate.tree_digest(root / "old.next" / "index"), \
        "the folders are the same: it is what they READ that differs"
    assert "carry" not in json.loads(wf.progress_path("old").read_text())["steps"]


def test_a_swap_that_leaves_the_predecessor_s_id_named_outside_ends_in_words_and_resumes(held, steps, tmp_path,
                                                                                         monkeypatch, capsys):
    """THE ONE STEP's post-condition for a successor (app/hold/step.py;
    app/collection_refs.toml, the rows that say `carry`): what named the
    predecessor's id from outside the folders names it no more. A swap whose
    hide lists were not followed — here the follower doing nothing — said
    done, and the reader's list named an id nothing holds beside the new one.
    It ends in words, the step not done, and the rerun mends and ends it."""
    from app.ask import auth, users
    root, old, _chunks = held
    users.add("bea")
    users.set_profile("bea", hide_collections=[old.collection_id])
    recipe_path = _new_recipe(tmp_path)
    assert _new(root, recipe_path) == SWAP_WAITS
    forget_mod.forget(root, "old")
    capsys.readouterr()
    with monkeypatch.context() as m:
        m.setattr(recreate, "hides_after_swap", lambda *a, **k: None)
        assert _new(root, recipe_path) == 2
    err = capsys.readouterr().err
    assert "swap: old.next takes the name old: every act is done, and outside the collections' folders the old " \
           "id is still named" in err and "users.toml" in err, err
    assert not (json.loads(wf.progress_path("old").read_text())["steps"].get("swap") or {}).get("result", {}).get(
        "done"), "not done: the run resumes at the swap"
    assert _new(root, recipe_path) == 0
    users._cache = None
    assert users.hidden_ids(auth.Viewer("bea", "user")) == {col.read(root, "old").collection_id}
