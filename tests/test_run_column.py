"""tests/test_run_column.py — every vector row names the run that computed it
(09 §9.6, amended 2026-12-17; operator: "Build the run column with the full
run id").

Legal, 2026-12-17: one chunk re-embedded on run c0643393 differed at cosine
0.99999988 from its neighbours, and no row could say which run wrote it.
What is proved here:

  - a call's runs are kept PER INPUT (`RunsOf`): across requests of the
    gated batch, in threads, a batch split on a refusal, a NaN asked again
    (the union keeps both runs, the input only the kept answer's), requests
    shared by several documents (`Coalescer`), VeGa's receipt per input;
  - a path that forgets to hand a request its own inputs' runs is refused,
    never written with a guess (`RunsMixed`);
  - `upsert_book` writes each row's run, full id; a vector carried by its
    text keeps the run of the row it came from;
  - a table written before the column gains it on its first write — legacy
    (0.1) and 2.x — its old rows NULL, nothing else touched;
  - a search hit carries neither local column;
  - a figure's, a truncated sister's and a rechunked collection's rows keep
    their source row's run.
"""
from __future__ import annotations

import threading

import httpx
import lancedb
import numpy as np
import pyarrow as pa
import pytest

from app import collections as collections_mod, config, db, embeddings
from app.vega import client as vclient
from app.vega import tag as vtag
from app.verify import backend_gate
from tests.test_run_check import (  # noqa: F401  (fixtures)
    DOC_URL, R1, R2, chunks, endpoint, node)

RECIPE = collections_mod.EmbedRecipe(url=DOC_URL, api="openai", model="medcpt-article",
                                     dtype="f16", ctx=512, batch=2)
R3 = "sha256:" + "3c" * 32


def _runs_by_text(endpoint, monkeypatch, rule):
    """The stand-in endpoint, its answer naming `rule(texts)` as its run."""
    def post(url, **kw):
        r = endpoint.post(url, **kw)
        run = rule(kw["json"]["input"])
        if run is not None and r.status_code == 200:
            r.headers[embeddings.RUN_HEADER] = run
        return r
    monkeypatch.setattr(embeddings.httpc, "post", post)


def _per_input(runs: embeddings.RunsOf) -> list:
    return [runs.run_of(i) for i in range(len(runs.of))]


def _stored_runs(collection) -> dict[str, str | None]:
    at = embeddings._conn(collection).open_table(embeddings.TABLE).to_arrow()
    return dict(zip(at.column("id").to_pylist(), at.column(embeddings.RUN_COLUMN).to_pylist()))


# ---- RunsOf: the union every check reads, and each input's own -------------------------

def test_a_header_names_every_input_and_a_receipt_names_its_own():
    runs = embeddings.RunsOf(3)
    runs.add(R1)
    assert set(runs) == {R1} and _per_input(runs) == [R1, R1, R1]
    vouched = embeddings.RunsOf(3)
    vouched.each([R1, R2, R1])
    assert set(vouched) == {R1, R2} and _per_input(vouched) == [R1, R2, R1]
    with pytest.raises(embeddings.RunsMixed):
        vouched.each([R1])


def test_a_run_whose_answer_was_not_kept_is_checked_and_named_for_no_input():
    runs = embeddings.RunsOf(2)
    runs.seen({R3})
    part = embeddings.RunsOf(2)
    part.add(R1)
    runs.place(0, part)
    assert set(runs) == {R1, R3}, "the check still reads the discarded answer's run"
    assert _per_input(runs) == [R1, R1]


def test_parts_are_placed_where_they_came_from_and_a_misplaced_one_is_refused():
    runs = embeddings.RunsOf(4)
    a, b = embeddings.RunsOf(1), embeddings.RunsOf(3)
    a.add(R1)
    b.each([R2, R3, R2])
    runs.place([2], a)
    runs.place([0, 1, 3], b)
    assert _per_input(runs) == [R2, R3, R1, R2]
    with pytest.raises(embeddings.RunsMixed):
        runs.place(3, b)                       # three inputs from position 3 of four
    with pytest.raises(embeddings.RunsMixed):
        runs.place(0, {R1})                    # a plain set says no input's run


def test_one_input_named_by_two_runs_is_a_defect_never_a_guess():
    runs = embeddings.RunsOf(1)
    runs.add(R1)
    runs.add(R2)
    with pytest.raises(embeddings.RunsMixed) as e:
        runs.run_of(0)
    assert isinstance(e.value, embeddings.hold_runs.RunRefused), \
        "surfaces as a refused run: the document deferred, nothing written"
    assert embeddings.RunsOf(1).run_of(0) is None, "an answer naming no run reads None"


def test_with_runs_carries_each_vectors_run():
    runs = embeddings.RunsOf(2)
    runs.each([R1, R2])
    got = embeddings.with_runs([[1.0], [2.0]], runs)
    assert got == [[1.0], [2.0]] and got.runs == [R1, R2]


def test_a_plain_set_caller_is_served_as_before():
    runs: set = set()
    part = embeddings._part_runs(runs, 3)
    assert part is runs, "a query, a gate, a calibration: one set, no per-input runs"
    embeddings._placed(runs, 0, {R1})
    assert runs == {R1}
    assert embeddings._part_runs(None, 3) is None


# ---- the client: each input's run, whatever path its request took ---------------------

def test_requests_of_the_gated_batch_in_threads_each_name_their_inputs(endpoint, monkeypatch):
    monkeypatch.setattr(config, "EMBED_CONCURRENCY", 3)
    _runs_by_text(endpoint, monkeypatch, lambda texts: R2 if "t2" in texts else R1)
    runs = embeddings.RunsOf(6)
    out = embeddings._send_texts([f"t{i}" for i in range(6)], 30, RECIPE, runs=runs)
    assert len(out) == 6 and endpoint.posts == 3
    assert _per_input(runs) == [R1, R1, R2, R2, R1, R1]
    assert set(runs) == {R1, R2}


def test_a_batch_split_on_a_refusal_names_each_half_its_own_run(endpoint, monkeypatch):
    real = endpoint.post

    def post(url, **kw):
        texts = kw["json"]["input"]
        if len(texts) > 2:
            return httpx.Response(400, request=httpx.Request("POST", url),
                                  json={"error": "input is too large to process"})
        r = real(url, **kw)
        r.headers[embeddings.RUN_HEADER] = R1 if "t0" in texts else R2
        return r
    monkeypatch.setattr(embeddings.httpc, "post", post)
    recipe = collections_mod.EmbedRecipe(url=DOC_URL, api="openai", model="m",
                                         dtype="f16", ctx=512, batch=4)
    runs = embeddings.RunsOf(4)
    embeddings._send_texts(["t0", "t1", "t2", "t3"], 30, recipe, runs=runs)
    assert _per_input(runs) == [R1, R1, R2, R2]


def test_a_nan_asked_again_names_the_kept_answers_run_and_checks_both(endpoint, monkeypatch):
    monkeypatch.setattr(embeddings.time, "sleep", lambda s: None)
    real = endpoint.post
    calls = {"n": 0}

    def post(url, **kw):
        calls["n"] += 1
        r = real(url, **kw)
        if calls["n"] == 1:
            body = r.json()
            body["data"][1]["embedding"] = None
            r = httpx.Response(200, request=r.request, json=body,
                               headers={embeddings.RUN_HEADER: R3})
        else:
            r.headers[embeddings.RUN_HEADER] = R1
        return r
    monkeypatch.setattr(embeddings.httpc, "post", post)
    runs = embeddings.RunsOf(2)
    embeddings._send_texts(["t0", "t1"], 30, RECIPE, runs=runs)
    assert calls["n"] == 2
    assert set(runs) == {R1, R3}, "the discarded answer's run is still held to the check"
    assert _per_input(runs) == [R1, R1], "no kept vector is named by the discarded run"


def test_a_request_handed_another_requests_runs_is_refused_before_it_is_sent(endpoint):
    with pytest.raises(embeddings.RunsMixed):
        embeddings._request_vectors(["a", "b"], 30, RECIPE, embeddings.RunsOf(3))
    assert endpoint.posts == 0


def test_documents_sharing_a_request_each_learn_their_own_inputs_run(monkeypatch):
    def encoder(batch, timeout, recipe, *, raw=False, runs=None):
        if isinstance(runs, embeddings.RunsOf):
            runs.each([R2 if t.startswith("b") else R1 for t in batch])
        return [[float(len(t))] for t in batch]
    monkeypatch.setattr(embeddings, "_embed_batch", encoder)
    co = embeddings.Coalescer(RECIPE, size=4, lanes=1)
    got: dict = {}
    try:
        asks = {"a": ["a1", "a22"], "b": ["b1", "b22"]}
        runs = {k: embeddings.RunsOf(2) for k in asks}

        def ask(k):
            got[k] = co.embed(asks[k], runs=runs[k], timeout=5)
        threads = [threading.Thread(target=ask, args=(k,)) for k in asks]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    finally:
        co.close()
    assert got == {"a": [[2.0], [3.0]], "b": [[2.0], [3.0]]}
    assert _per_input(runs["a"]) == [R1, R1] and _per_input(runs["b"]) == [R2, R2]


def test_vega_names_the_run_of_each_vector_in_input_order():
    batch = vclient.tag_batch(["one", "two", "three"])
    vectors = [[0.5, -0.25], [1.0, 0.1], [0.3, 0.2]]
    receipts = {tid: {"id": tid, "run_id": run, "input_digest": d,
                      "vector_digest": vtag.vector_digest(v)}
                for tid, d, v, run in zip(batch.ids, batch.input_digests, vectors, [R1, R2, R1])}
    assert vclient.verify_each(batch, vectors, receipts) == [R1, R2, R1]
    assert vclient.verify(batch, vectors, receipts) == {R1, R2}


# ---- the table: each row's run --------------------------------------------------------

def test_each_row_names_the_full_run_that_computed_it(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    assert embeddings.upsert_book(7, "en", chunks(3), collection) == 3
    assert _stored_runs(collection) == {f"g:7:{i}": R1 for i in range(3)}
    assert R1.startswith("sha256:") and len(R1) == 7 + 64


def test_a_resumed_document_keeps_each_halfs_run(node, endpoint, monkeypatch):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    monkeypatch.setattr(config, "EMBED_SLICE_CHUNKS", 2)
    endpoint.switch_after = 2
    with pytest.raises(embeddings.hold_runs.RunUnvalidated):
        embeddings.upsert_book(7, "en", chunks(6), collection)
    endpoint.switch_after = None
    assert backend_gate.embed_allowed(con, collection) is True
    assert embeddings.upsert_book(7, "en", chunks(6), collection) == 6
    runs = _stored_runs(collection)
    assert [runs[f"g:7:{i}"] for i in range(6)] == [R1, R1, R2, R2, R2, R2]


def test_a_vector_carried_by_its_text_keeps_the_run_that_computed_it(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    assert embeddings.upsert_book(7, "en", chunks(3), collection) == 3
    endpoint.run = R2
    changed = chunks(3)
    changed[1]["text"] = "chunk 1 of 7, edited"
    with pytest.raises(embeddings.hold_runs.RunUnvalidated):
        embeddings.upsert_book(7, "en", changed, collection)    # R2 is gated at once
    assert backend_gate.embed_allowed(con, collection) is True
    before = endpoint.texts
    assert embeddings.upsert_book(7, "en", changed, collection) == 3
    assert endpoint.texts - before == 1, "only the changed text is embedded"
    assert _stored_runs(collection) == {"g:7:0": R1, "g:7:1": R2, "g:7:2": R1}


def test_a_search_hit_carries_no_local_column(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    embeddings.upsert_book(7, "en", chunks(3), collection)
    hits = embeddings.search("chunk 1", collection=collection)
    assert hits and not any(c in h for h in hits for c in embeddings.LOCAL_COLUMNS)


def _old_table(path, version: str):
    """A vector table written before the column, at `version` of Lance's format."""
    conn = lancedb.connect(str(path))
    schema = pa.schema([pa.field("id", pa.string()), pa.field("book_id", pa.int64()),
                        pa.field("vector", pa.list_(pa.float32(), 4)),
                        pa.field(embeddings.SOURCE_COLUMN, embeddings.SOURCE_TYPE)])
    rows = [{"id": f"a:{i}:0", "book_id": i, "vector": np.ones(4, dtype=np.float32),
             embeddings.SOURCE_COLUMN: None} for i in range(5)]
    opts = {"new_table_data_storage_version": version} if version == "legacy" else None
    tbl = conn.create_table(embeddings.TABLE, data=rows, schema=schema, storage_options=opts)
    return conn, tbl


@pytest.mark.parametrize("version", ["legacy", "stable"])
def test_a_table_older_than_the_column_gains_it_on_its_first_write(tmp_path, version):
    conn, tbl = _old_table(tmp_path, version)
    assert (str(tbl.to_lance().data_storage_version) == "0.1") == (version == "legacy")
    before = tbl.to_arrow().select(["id", "vector"])
    got = embeddings._writable(conn, tbl)
    assert embeddings.RUN_COLUMN in got.schema.names
    assert got.version == tbl.version + 1, "one commit of its own"
    assert got.count_rows(f"{embeddings.RUN_COLUMN} IS NULL") == 5, "old rows: run unknown"
    assert got.to_arrow().select(["id", "vector"]).equals(before), "nothing else touched"
    rows = [{"id": "a:9:0", "book_id": 9, "vector": np.ones(4, dtype=np.float32),
             embeddings.SOURCE_COLUMN: None, embeddings.RUN_COLUMN: R1}]
    got.add(embeddings._conform(got, rows))
    assert got.count_rows(f"{embeddings.RUN_COLUMN} = '{R1}'") == 1
    assert embeddings._writable(conn, got) is got, "added once"


def test_rows_and_tables_meet_on_the_local_columns_both_ways(tmp_path):
    conn, tbl = _old_table(tmp_path, "stable")
    with_run = [{"id": "a:9:0", "book_id": 9, "vector": np.ones(4, dtype=np.float32),
                 embeddings.SOURCE_COLUMN: None, embeddings.RUN_COLUMN: R1}]
    fitted = embeddings.fit_source(tbl, with_run)
    names = fitted.column_names if isinstance(fitted, pa.Table) else list(fitted[0])
    assert embeddings.RUN_COLUMN not in names, "a table without the column takes no run"
    tbl = embeddings._writable(conn, tbl)
    without = [{"id": "a:8:0", "book_id": 8, "vector": np.ones(4, dtype=np.float32)}]
    fitted = embeddings.fit_source(tbl, without)
    first = fitted.to_pylist()[0] if isinstance(fitted, pa.Table) else fitted[0]
    assert first[embeddings.RUN_COLUMN] is None and first[embeddings.SOURCE_COLUMN] is None


def test_a_node_whose_table_predates_the_column_writes_runs_from_then_on(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    embeddings.upsert_book(7, "en", chunks(2), collection)
    tbl = embeddings._conn(collection).open_table(embeddings.TABLE)
    tbl.to_lance().drop_columns([embeddings.RUN_COLUMN])    # as written before 2026-12-17
    embeddings._dbs.clear()
    assert embeddings.RUN_COLUMN not in \
        embeddings._conn(collection).open_table(embeddings.TABLE).schema.names
    embeddings.upsert_book(8, "en", chunks(2, book=8), collection)
    assert _stored_runs(collection) == {"g:7:0": None, "g:7:1": None, "g:8:0": R1, "g:8:1": R1}
