"""A TRUNCATED sister (02 §2.7, "a sister may DERIVE her vectors instead of
embedding them"; Normattiva at 1,024, Legal 2026-12-03): her sister's space
at fewer dimensions, `derivation` naming her sister's space, her reference
her sister's derived, and every encoder answer of hers cut to her width —
documents, questions, the gate's texts — so she stands alone once her sister
is shelved."""
from __future__ import annotations

import json

import numpy as np
import pytest

from app import collections as collections_mod, embeddings
from app.hold import calibration as cal, codex as cx, collection as col, shard as shard_mod
from app.hold.truncate import cut
from app.hold.codex import CodexError
from tests.hold.conftest import KEY, NOW
from tests.hold.test_carry import pair  # noqa: F401  (the fixture)

KEEP = 384


def _member(root, codex):
    member, _ = shard_mod.calibration_paths(codex.space.calibration.set)
    return col.shard_dir_of(root, col.name_of(root, codex.collection_id)) / member


def _cut(v, keep=KEEP):
    v = np.asarray(v, dtype=np.float32)[:, :keep]
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def test_she_is_her_sister_s_space_at_fewer_dimensions_with_a_derived_reference(pair):
    root, old, _ = pair
    half = col.derive(root, old.collection_id, truncate=KEEP, key=KEY, now=NOW, name="half")
    assert half.space.dim == KEEP and half.space_id != old.space_id
    assert half.derivation == cx.Derivation(old.space_id, cx.TRUNCATE, {"keep": KEEP})
    assert half.derived_from == old.collection_id
    assert [(l.chunker, l.rule) for l in half.layers] == [(l.chunker, l.rule) for l in old.layers], \
        "her chunks are her sister's"
    assert collections_mod.derived_keep(half) == KEEP and collections_mod.derived_keep(old) is None
    # her reference is her sister's, derived — read under HER hashes
    src, _ = cal.read_member(_member(root, old), expect_vectors=old.space.calibration.vectors,
                             expect_envelope=old.space.envelope)
    got, _ = cal.read_member(_member(root, half), expect_vectors=half.space.calibration.vectors,
                             expect_envelope=half.space.envelope)
    assert got.shape == (cal.SIZE, KEEP)
    assert np.allclose(got, _cut(src), atol=1e-6), "the first 384 dimensions, re-normalised"
    q_src = cal.read_query_vectors(_member(root, old), expect=old.space.calibration.query_vectors)
    q = cal.read_query_vectors(_member(root, half), expect=half.space.calibration.query_vectors)
    assert np.allclose(q, _cut(q_src), atol=1e-6), "the query side's reference too"
    # the dry run names the Codex she is, to the byte: nothing was embedded to make it
    assert col.derive(root, old.collection_id, truncate=KEEP, plan_only=True) == half
    assert col.resolve(root, "half")[1] == half


@pytest.mark.parametrize("extra", [{"truncate": 0}, {"truncate": 768}, {"truncate": 1024},
                                   {"truncate": KEEP, "layers": ()},
                                   {"truncate": KEEP, "embed": lambda texts: []}])
def test_a_truncation_that_is_no_prefix_or_changes_more_is_refused(pair, extra):
    root, old, _ = pair
    with pytest.raises(CodexError):
        col.derive(root, old.collection_id, key=KEY, now=NOW, name="half", **extra)
    with pytest.raises(CodexError):
        col.resolve(root, "half")


def test_the_cpu_reference_is_one_at_the_encoder_s_width_read_cut_for_her(pair, monkeypatch, tmp_path):
    root, old, _ = pair
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    from app.rage import reference
    half = col.derive(root, old.collection_id, truncate=KEEP, key=KEY, now=NOW, name="half")
    assert reference.key(half, "document", "w") == reference.key(old, "document", "w"), \
        "one key: the store's names no dim"
    rng = np.random.default_rng(7)
    full = rng.standard_normal((cal.SIZE, old.space.dim)).astype(np.float32).tolist()
    reference.put(old, "document", run_id="sha256:" + "c" * 64,
                  run={"driver": "cpu", "engine": {}, "weights": "w"}, vectors=full)
    mine = reference.resolve(old, "document", "w", cal.SIZE)
    hers = reference.resolve(half, "document", "w", cal.SIZE)
    assert len(mine.vectors[0]) == old.space.dim and len(hers.vectors[0]) == KEEP
    assert np.allclose(np.asarray(hers.vectors), np.asarray(full, dtype=np.float32)[:, :KEEP])


def test_every_answer_of_her_encoder_is_cut_before_it_is_normalised(monkeypatch):
    recipe = collections_mod.EmbedRecipe(url="http://enc", api="openai", model="m", dtype="f32",
                                         ctx=512, keep=4)
    answer = [3.0, 4.0, 0.0, 0.0, 100.0, 100.0]
    monkeypatch.setattr(embeddings, "_request_vectors", lambda texts, timeout, recipe, *a: [answer for _ in texts])
    got = embeddings._embed_batch(["a text"], 30, recipe)
    assert got == [[0.6, 0.8, 0.0, 0.0]], "her width, unit length over her width alone"
    raw = embeddings._embed_batch(["a text"], 30, recipe, raw=True)
    assert raw == [[3.0, 4.0, 0.0, 0.0]], "raw answers too: the gate's fingerprint is her function's"
    whole = embeddings._embed_batch(["a text"], 30, collections_mod.EmbedRecipe(
        url="http://enc", api="openai", model="m", dtype="f32", ctx=512), raw=True)
    assert whole == [answer], "a space that is no truncation embeds at the encoder's width"


# ---- case J, `--truncate N`: end to end on real collections -----------------

from app import config, louise, spaces  # noqa: E402
from tests.hold.test_carry import _local, _vectors  # noqa: E402
from tests.hold.test_collection_new_sister import card  # noqa: E402,F401  (the fixture)


def _ready_old(root, old, card, monkeypatch, *, stale: int = 0):
    """`old` embedded (three vectors a document), its text index, its run's
    weights the twin's; `stale` documents embedded at another EMBED_VERSION."""
    import sqlite3

    from app.bundles import keys as node_keys
    monkeypatch.setattr(node_keys, "load_signing_key", lambda: KEY)
    _uids, ids = _vectors(root, old)
    con = sqlite3.connect(root / "old" / "state" / "manifest.sqlite")
    con.execute("UPDATE documents SET embed_done=1, embed_version=?", (config.EMBED_VERSION,))
    if stale:
        con.execute("UPDATE documents SET embed_version=? WHERE rowid IN (SELECT rowid FROM documents "
                    "ORDER BY rowid LIMIT ?)", (config.EMBED_VERSION + 6, stale))
    con.commit()
    con.close()
    (root / "old" / "index").mkdir(parents=True, exist_ok=True)
    (root / "old" / "index" / "words").write_text("the text index")
    card["weights"] = old.space.encoder.weights
    return ids


def _new_half(root, *extra):
    return louise.main(["hold", "collection", "new", "gutenberg", "--root", str(root), "--name", "half",
                        "--sister-of", "old", "--truncate", str(KEEP), "--encoder", "http://localai:8080",
                        "--api", "vega", "--embed-model", "vega-nemo", "--cpu-model", "vega-nemo-cpu", *extra])


def _table(root, name):
    from app import embeddings
    coll = _local(root, name)
    tbl = embeddings._committed_table(embeddings._conn(coll))
    at = tbl.to_arrow().sort_by("id")
    col_ = at.column("vector").combine_chunks()
    return at.column("id").to_pylist(), col_.flatten().to_numpy(zero_copy_only=False).reshape(
        at.num_rows, col_.type.list_size)


def test_her_vectors_are_her_sister_s_cut_her_index_her_own_and_her_sister_untouched(pair, card, monkeypatch):
    import sqlite3

    from app import text_index
    root, old, _ = pair
    ids = _ready_old(root, old, card, monkeypatch)
    before = _table(root, "old")
    assert _new_half(root) == 0
    _name, half = col.resolve(root, "half")
    assert half.derivation.params == {"keep": KEEP} and half.space.dim == KEEP
    got_ids, got = _table(root, "half")
    src_ids, src = before
    assert got_ids == src_ids == sorted(ids), "every chunk of hers, by her sister's chunk ids"
    assert got.shape == (len(ids), KEEP)
    want = cut(src, KEEP, normalise=True, dtype=np.float16)
    assert np.array_equal(got, want), "the first 384 dimensions, re-normalised, at her dtype"
    assert spaces.known_lance_dim(_local(root, "half").lance_dir) == KEEP
    con = sqlite3.connect(root / "half" / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] \
            == con.execute("SELECT COUNT(*) FROM documents").fetchone()[0], "every document embedded"
        assert con.execute("SELECT space_id, dim FROM space").fetchone() == (half.space_id, KEEP)
    finally:
        con.close()
    assert (root / "half" / "index" / "words").read_text() == "the text index"
    assert text_index.placement(root, "half") is None, "her own index: nothing of her sister's is read"
    assert np.array_equal(_table(root, "old")[1], src), "her sister keeps hers, untouched"
    assert card["order"] == [("cpu-reference", "half"), ("gate", "half")]
    # every answer of her encoder is cut to her width: documents, questions, the gate's
    from app import collections as collections_mod
    enc = {"url": "http://localai:8080", "api": "vega", "embed_model": "vega-nemo", "query_model": "vega-nemo"}
    assert collections_mod._codex_encoder(enc, half, "half.toml").keep == KEEP
    assert collections_mod._codex_encoder(enc, old, "old.toml").keep is None
    from app.hold import workflow as wf
    prog = json.loads(wf.progress_path("half").read_text())
    assert prog["steps"]["vectors"]["result"]["rows"] == len(ids)
    card["order"].clear()
    assert _new_half(root) == 0, "run again: every step kept"
    assert card["order"] == [("cpu-reference", "half"), ("gate", "half")]
    assert _table(root, "half")[0] == got_ids


def test_a_document_her_sister_must_embed_again_is_not_carried(pair, card, monkeypatch):
    import sqlite3
    root, old, _ = pair
    ids = _ready_old(root, old, card, monkeypatch, stale=1)
    assert _new_half(root) == 0
    got_ids, _v = _table(root, "half")
    assert len(got_ids) == len(ids) - 3, "the stale document's three rows stay behind"
    con = sqlite3.connect(root / "half" / "state" / "manifest.sqlite")
    try:
        assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=0").fetchone()[0] == 1
    finally:
        con.close()


def test_the_dry_run_names_the_truncation_and_the_copied_index_and_makes_nothing(pair, card, monkeypatch,
                                                                                capsys):
    root, old, _ = pair
    _ready_old(root, old, card, monkeypatch)
    assert _new_half(root, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "derivation  truncate, keep 384" in out and "COPIED, her own" in out and "may be shelved" in out
    with pytest.raises(CodexError):
        col.resolve(root, "half")


@pytest.mark.parametrize("extra", [["--space-from", "new"], ["--encoder-from", "new"],
                                   ["--layer-param", "tokens=4"]])
def test_a_truncation_beside_another_way_is_refused(pair, card, monkeypatch, extra):
    root, old, _ = pair
    _ready_old(root, old, card, monkeypatch)
    assert _new_half(root, *extra) == 2
    with pytest.raises(CodexError):
        col.resolve(root, "half")


def test_a_pass_killed_between_its_write_and_its_cursor_is_undone_and_resumed(pair, card, monkeypatch):
    """Invariant 2: the window's range is committed before its first write;
    a kill before its marks leaves it pending, and the next run deletes what
    it wrote before cutting it again — the table ends with each row once."""
    import threading

    from app import embed_marks
    from app.hold import lock as lock_mod, truncate as tr
    root, old, _ = pair
    ids = _ready_old(root, old, card, monkeypatch)
    # the sister made and carried, her vectors not yet derived: the step is
    # stood in for, then run here by hand
    real_step = louise._truncated_vectors
    monkeypatch.setattr(louise, "_truncated_vectors", lambda *a, **k: None)
    assert _new_half(root) == 0
    monkeypatch.setattr(louise, "_truncated_vectors", real_step)
    assert not _local(root, "half").lance_dir.exists() or not spaces.known_lance_rows(_local(root, "half").lance_dir)
    locks = [lock_mod.take(lock_mod.state_dir(root, n), n, "test") for n in ("half", "old")]
    try:
        real = embed_marks.mark_embedded
        calls = {"n": 0}

        def dies(*a, **k):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt("killed after the second window's write")
            return real(*a, **k)
        monkeypatch.setattr(embed_marks, "mark_embedded", dies)
        with pytest.raises(KeyboardInterrupt):
            tr.derive_vectors(root, "old", "half", window=1, log=lambda m: None)
        monkeypatch.setattr(embed_marks, "mark_embedded", real)
        stop = threading.Event()
        stop.set()
        got = tr.derive_vectors(root, "old", "half", window=1, stop=stop, log=lambda m: None)
        assert got["stopped"] and not got["done"], "a stop at the next window boundary"
        got = tr.derive_vectors(root, "old", "half", window=1, log=lambda m: None)
    finally:
        for lk in locks:
            lk.release()
    assert got["done"] and got["rows"] == len(ids) == got["vectors"]
    assert _table(root, "half")[0] == sorted(ids)


def test_her_ack_is_carried_before_anything_of_hers_is_read_through_the_gate(pair, card, monkeypatch):  # noqa: F811
    """München, 2026-12-04 (eurlex5-nemo-1024, legi_f-nemo-1024): yellow-class
    sisters refused at the carry, "no acknowledgement recorded", with their
    sisters' acks of the very terms they pin held — her parts' seeding read
    her through THE gate (invariant 9, `seed_shards`) before `carry_ack` ran.
    Her ack comes with her origin, before any use of her data."""
    from app.hold import records as rec_mod
    from app.hold import recreate
    root, old, _ = pair
    _ready_old(root, old, card, monkeypatch)
    order: list[tuple[str, str]] = []
    carry_ack, gate = recreate.carry_ack, rec_mod.local_collection
    monkeypatch.setattr(recreate, "carry_ack",
                        lambda r, p, n, c: order.append(("ack", n)) or carry_ack(r, p, n, c))
    monkeypatch.setattr(rec_mod, "local_collection",
                        lambda r, n, c, **kw: order.append(("gate", n)) or gate(r, n, c, **kw))
    assert _new_half(root) == 0
    assert ("gate", "half") in order, "her parts are read through the gate"
    assert order.index(("ack", "half")) < order.index(("gate", "half")), order


def test_a_rerun_keeps_her_paused_for_the_whole_carry(pair, card, monkeypatch):  # noqa: F811
    """München, 2026-12-04 (neuris-nemo-1024): her make pauses her until the
    carry, but a rerun found her as an earlier run (or the operator) left her —
    resumed — and the worker opened her while the carry wrote. The carry runs
    with her paused, a rerun's too; her finish resumes her."""
    from app import node_state
    from app.hold import carry as carry_mod
    from app.hold import recreate
    root, old, _ = pair
    _ready_old(root, old, card, monkeypatch)
    real_room = recreate.room
    monkeypatch.setattr(recreate, "room", lambda *a, **k: (2, 1))
    assert _new_half(root) != 0, "no room: refused at the carry, after her make"
    assert "half" in node_state.paused_collections(), "paused since her make"
    node_state.set_paused("half", False, by="test: resumed by hand")
    monkeypatch.setattr(recreate, "room", real_room)
    seen: list[bool] = []
    real_carry = carry_mod.carry
    monkeypatch.setattr(carry_mod, "carry", lambda *a, **k: seen.append(
        "half" in node_state.paused_collections()) or real_carry(*a, **k))
    assert _new_half(root) == 0
    assert seen == [True], "paused while her manifest is carried in"
    assert "half" not in node_state.paused_collections(), "resumed by her finish"


def test_her_rows_keep_the_run_of_the_row_each_was_cut_from(pair, card, monkeypatch):
    """09 §9.6's `run`: her vector is her sister's cut, so it names the run
    that computed her sister's."""
    root, old, _ = pair
    ids = _ready_old(root, old, card, monkeypatch)
    tbl = embeddings._committed_table(embeddings._conn(_local(root, "old")))
    for i, cid in enumerate(sorted(ids)):
        tbl.update(where=f"id = '{cid}'", values={embeddings.RUN_COLUMN: f"sha256:{i:064x}"})
    assert _new_half(root) == 0
    at = embeddings._committed_table(embeddings._conn(_local(root, "half"))).to_arrow().sort_by("id")
    assert at.column("id").to_pylist() == sorted(ids)
    assert at.column(embeddings.RUN_COLUMN).to_pylist() == \
        [f"sha256:{i:064x}" for i in range(len(ids))]
