"""An unreachable encoder must not be recorded as a broken document.

Why it matters more than it looks: the backfill query requires
`error IS NULL`, so an errored document drops out of embedding even with
retries left, and only returns when a human presses "clear errors & retry".
Observed live — three documents accumulated across one morning of restarts,
each one a connection refused against an encoder that was simply being
restarted, and none of them would ever have retried on their own.

The acquire path already draws this line: a manifest busy past its timeout
is a deferral, logged and retried, never a failure.
"""
import errno

import httpx
import pytest

from app.engines import collections as collections_mod
from app.store import config, db
from app.node import worker
from app.node import worker_embed
from app.node import worker_deferrals


@pytest.fixture
def collection(isolated_config):
    return collections_mod.default_collection()


def _doc(con, uid="g:1", **cols):
    fields = {"uid": uid, "source": "g", "native_id": uid.split(":")[1],
              "path": "/x", "in_scope": 1, "rdf_done": 1, "fts_done": 1,
              "embed_done": 0, "chunks": 3, **cols}
    keys = ",".join(fields)
    marks = ",".join("?" * len(fields))
    con.execute(f"INSERT INTO documents({keys}) VALUES({marks})",
                tuple(fields.values()))
    return con.execute("SELECT * FROM documents WHERE uid=?", (uid,)).fetchone()


# ---------------- the predicate ----------------

@pytest.mark.parametrize("exc", [
    httpx.ConnectError("[Errno 111] Connection refused"),
    httpx.ConnectTimeout("timed out establishing a connection"),
    ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"),
    OSError(errno.EHOSTUNREACH, "No route to host"),
    OSError(errno.ENETUNREACH, "Network is unreachable"),
])
def test_connection_failures_are_the_endpoints_fault(exc):
    assert worker_deferrals.endpoint_unavailable(exc) is True


@pytest.mark.parametrize("exc", [
    RuntimeError("embed server HTTP 500: internal error"),
    ValueError("chunk is not text"),
    httpx.ReadTimeout("timed out reading the response"),
    OSError(errno.ENOSPC, "No space left on device"),
])
def test_everything_else_is_still_the_documents_problem(exc):
    """Deliberately narrow. A READ timeout is excluded because an oversized
    document can genuinely cause one, and calling that a deferral would
    retry it forever instead of surfacing it."""
    assert worker_deferrals.endpoint_unavailable(exc) is False


def _wrapped(status):
    """The embed client's shape: the server's answer wrapped in a
    RuntimeError (`raise … from e`)."""
    req = httpx.Request("POST", "http://gpu:30443/v1/embeddings")
    try:
        try:
            raise httpx.HTTPStatusError("answer", request=req,
                                        response=httpx.Response(status, request=req))
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"embed server HTTP {status}: ...") from e
    except RuntimeError as outer:
        return outer


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_a_server_that_says_not_now_is_the_endpoints_fault(status):
    """llama.cpp answers 503 "Loading model" while it starts: 41 pubmed
    documents were blocked by it across two app restarts (2026-09-15)."""
    assert worker_deferrals.endpoint_unavailable(_wrapped(status)) is True


def test_a_500_is_still_the_documents_problem():
    assert worker_deferrals.endpoint_unavailable(_wrapped(500)) is False


def test_a_vector_lock_timeout_is_contention_not_the_document():
    from app.bundles.writer_lock import VectorWriteBusy
    e = VectorWriteBusy("could not acquire the vector write lock: database is locked")
    assert worker_deferrals.manifest_contended(e) is True
    assert worker_deferrals.transient_failure(e) is True


# ---------------- the serial path ----------------

def test_a_dead_encoder_leaves_the_document_untouched(collection, monkeypatch):
    con = db.connect(collection)
    row = _doc(con)

    def refuse(*a, **k):
        raise httpx.ConnectError("[Errno 111] Connection refused")

    monkeypatch.setitem(worker.STAGES, "embed", refuse)
    assert worker._execute_step(con, collection, "embed", row) is False, \
        "a deferral is not work"

    after = con.execute("SELECT * FROM documents WHERE uid='g:1'").fetchone()
    assert after["error"] is None, "no error may be written"
    assert after["retries"] == 0, "no retry may be burned"
    assert after["embed_done"] == 0

    events = [r["message"] for r in
              con.execute("SELECT message FROM events WHERE level='warn'")]
    assert any("deferred" in m for m in events), events


def test_a_context_that_failed_its_canary_leaves_the_document_untouched(collection, monkeypatch):
    """The engine discarded a context that did not reproduce its canary and
    refused the request (operator, 2026-11-11: "Add the canary"; docs/notes/
    idle-context-brief.md §10): HTTP 500 through LocalAI, which the embedding
    client makes a deferral (`embeddings._endpoint_error`) — and the document
    it was embedding carries no error, burns no retry, and is embedded at the
    next attempt, on a context that reproduced it."""
    from app.engines import embeddings
    con = db.connect(collection)
    row = _doc(con)
    recipe = collections_mod.EmbedRecipe(url="http://localai:8080", api="openai",
                                         model="vega-nemotron-3-embed-1b", dtype="f32", ctx=512)
    refusal = httpx.Response(500, request=httpx.Request("POST", recipe.url), json={"error": {
        "message": "rpc error: code = Internal desc = context canary failed: the context created "
                   "for this request did not reproduce the output of the load's for the same "
                   "input and was discarded: try again"}})
    assert embeddings._over_budget(refusal) is False and embeddings._numeric_failure(refusal) is False
    deferral = embeddings._endpoint_error(recipe, refusal)
    assert isinstance(deferral, embeddings.EndpointBusy) and not isinstance(deferral, embeddings.InputRefused)
    attempts = []

    def embed(*a, **k):
        attempts.append(1)
        if len(attempts) == 1:
            raise deferral
        return None

    monkeypatch.setitem(worker.STAGES, "embed", embed)
    assert worker._execute_step(con, collection, "embed", row) is False, "a deferral is not work"
    after = con.execute("SELECT * FROM documents WHERE uid='g:1'").fetchone()
    assert after["error"] is None, "no error may be written"
    assert after["retries"] == 0, "no retry may be burned"
    assert after["embed_done"] == 0, "and it stays to be embedded"
    events = [r["message"] for r in con.execute("SELECT message FROM events WHERE level='warn'")]
    assert any("deferred" in m and "context canary failed" in m for m in events), events
    # asked again: the same document, taken this time
    assert worker._execute_step(con, collection, "embed", after) is True and len(attempts) == 2
    assert con.execute("SELECT error, retries FROM documents WHERE uid='g:1'").fetchone()[:] == (None, 0)


def test_a_real_document_failure_is_still_recorded(collection, monkeypatch):
    """The distinction has to cut both ways, or a genuinely broken document
    would retry forever and never be surfaced."""
    con = db.connect(collection)
    row = _doc(con)

    def broken(*a, **k):
        raise ValueError("this document is malformed")

    monkeypatch.setitem(worker.STAGES, "embed", broken)
    assert worker._execute_step(con, collection, "embed", row) is True

    after = con.execute("SELECT * FROM documents WHERE uid='g:1'").fetchone()
    assert after["retries"] == 1
    assert after["error"].startswith("embed: ")


def test_a_deferral_stops_the_round_rather_than_walking_the_corpus(
        collection, monkeypatch):
    """Without this the loop marches through every remaining document
    against a dead encoder, deferring each one."""
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    for i in range(5):
        _doc(con, uid=f"g:{i}")

    monkeypatch.setitem(
        worker.STAGES, "embed",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("refused")))
    assert worker._run_one_step(con, collection, {}, pipeline_active=True) is False


# ---------------- the parallel path ----------------

def test_the_parallel_path_defers_too(collection, monkeypatch):
    """Every CPU encoder takes this path, and it records errors in its own
    code — so the distinction has to exist in both places."""
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    for i in range(4):
        _doc(con, uid=f"g:{i}")

    recipe = collections_mod.EmbedRecipe(
        url="http://down", api="openai", model="m", dtype="f16", ctx=512,
        concurrency=2)
    monkeypatch.setattr(worker_embed, "_load_chunks",
                        lambda row, c: [{"text": "x", "tokens": 1}])
    monkeypatch.setattr(
        worker.embeddings, "upsert_book",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("refused")))

    assert worker_embed._embed_parallel(con, collection, recipe) is False, \
        "nothing embedded and everything deferred is not work"
    rows = con.execute("SELECT error, retries FROM documents").fetchall()
    assert all(r["error"] is None and r["retries"] == 0 for r in rows), \
        [dict(r) for r in rows]


def test_the_parallel_path_still_records_a_real_failure(collection, monkeypatch):
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    for i in range(4):
        _doc(con, uid=f"g:{i}")

    recipe = collections_mod.EmbedRecipe(
        url="http://x", api="openai", model="m", dtype="f16", ctx=512,
        concurrency=2)
    monkeypatch.setattr(worker_embed, "_load_chunks",
                        lambda row, c: [{"text": "x", "tokens": 1}])
    monkeypatch.setattr(
        worker.embeddings, "upsert_book",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("malformed")))

    worker_embed._embed_parallel(con, collection, recipe)
    rows = con.execute("SELECT error, retries FROM documents").fetchall()
    assert all(r["error"] and r["retries"] == 1 for r in rows), [dict(r) for r in rows]


def test_a_deferred_document_stays_eligible_for_backfill(collection, monkeypatch):
    """The consequence that made this worth fixing: the backfill query
    requires error IS NULL, so a recorded error removes the document from
    embedding entirely until a human intervenes."""
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    row = _doc(con)

    monkeypatch.setitem(
        worker.STAGES, "embed",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("refused")))
    worker._execute_step(con, collection, "embed", row)

    stage, picked = worker_embed._next_embed(con, db.get_scope(con))
    assert stage == "embed" and picked["uid"] == "g:1", \
        "a deferred document must still be selectable next round"


# ---------------- a platform file missing: deferred, never the document's ----------------

def test_a_missing_platform_file_defers_every_document_and_says_it_once(collection, monkeypatch):
    """wikidata, 2026-10-20: the pinned tokenizer was not in the image (no
    Dockerfile step fetched it) and the fts stage wrote an error on 506
    documents, each out of every selection until a human cleared it. A file
    or package the PLATFORM must carry is the platform's fault: the
    document is untouched, the stage defers, and one line says why."""
    from app.plugins.wikidata import chunker as wd
    worker_deferrals._platform_said.clear()
    missing = wd.TokenizerMissing("tokenizer sha256:f599… is not in /opt/louise/tokenizers")
    assert worker_deferrals.platform_missing(missing) and worker_deferrals.transient_failure(missing)
    try:
        try:
            raise missing
        except wd.TokenizerMissing as inner:
            raise RuntimeError("the parse pool's child failed") from inner
    except RuntimeError as wrapped:
        assert worker_deferrals.platform_missing(wrapped), "anywhere in the chain"
    assert not worker_deferrals.platform_missing(wd.ChunkerError("max_tokens must be positive")), \
        "a layer's own fault stays the document's"
    con = db.connect(collection)
    row = _doc(con, fts_done=0)
    row2 = _doc(con, uid="g:2", fts_done=0)

    def fails(*a, **k):
        raise missing
    monkeypatch.setitem(worker.STAGES, "fts", fails)
    assert worker._execute_step(con, collection, "fts", row) is False
    assert worker._execute_step(con, collection, "fts", row2) is False
    for uid in ("g:1", "g:2"):
        after = con.execute("SELECT error, retries, fts_done FROM documents WHERE uid=?", (uid,)).fetchone()
        assert (after["error"], after["retries"], after["fts_done"]) == (None, 0, 0)
    said = [r["message"] for r in con.execute("SELECT message FROM events WHERE level='warn' AND stage='fts'")]
    assert len(said) == 1 and "platform is missing" in said[0], said
    worker_deferrals._platform_said.clear()


def test_the_parallel_path_embeds_the_rest_while_some_wait_for_the_platform(collection, monkeypatch):
    """wikidata, 2026-11-14/15: its pack gone from the cache, half of every
    group raised PlatformMissing before any request. The parallel path called
    it a deferral, stopped refilling at the first, and logged "encoder
    unreachable" every 10 s for 22 hours with "0 texts in 0 request(s)": the
    other half, which needed no pack, was never embedded. A document waiting
    for a platform file says nothing about the encoder: it stays untouched,
    the others are embedded, and one line names the missing file."""
    from app.format.chunking import PlatformMissing
    worker_deferrals._platform_said.clear()
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    for i in range(8):
        _doc(con, uid=f"g:{i}")
    recipe = collections_mod.EmbedRecipe(url="http://x", api="openai", model="m", dtype="f16",
                                         ctx=512, concurrency=2)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, c: [{"text": "x", "tokens": 1}])
    embedded = []

    def upsert(nid, *a, **k):
        if int(nid) % 2 == 0:
            raise PlatformMissing("the wikidata pack of d.json.bz2 is not ready for parser 2")
        embedded.append(int(nid))
        return 1
    monkeypatch.setattr(worker.embeddings, "upsert_book", upsert)
    monkeypatch.setattr(worker.embeddings, "may_reuse", lambda row: False)
    monkeypatch.setattr(worker_embed, "_given", lambda *a, **k: {})

    assert worker_embed._embed_parallel(con, collection, recipe) is True, "the others are work"
    assert sorted(embedded) == [1, 3, 5, 7], embedded
    rows = {r["uid"]: r for r in con.execute("SELECT uid, error, retries, embed_done FROM documents")}
    for i in range(8):
        r = rows[f"g:{i}"]
        assert r["error"] is None and r["retries"] == 0, dict(r)
        assert r["embed_done"] == (i % 2), dict(r)
    warns = [r["message"] for r in con.execute("SELECT message FROM events WHERE level='warn' AND stage='embed'")]
    assert any("platform is missing" in m and "wikidata pack" in m for m in warns), warns
    assert not any("encoder unreachable" in m for m in warns), warns
    worker_deferrals._platform_said.clear()


def test_the_parallel_path_stops_when_every_document_waits_for_the_platform(collection, monkeypatch):
    """...and when nothing can be embedded, the round is not work, and the
    corpus is not walked past a group's worth."""
    from app.format.chunking import PlatformMissing
    worker_deferrals._platform_said.clear()
    con = db.connect(collection)
    db.set_scope(con, {"embed_mode": "all"})
    for i in range(6):
        _doc(con, uid=f"g:{i}")
    recipe = collections_mod.EmbedRecipe(url="http://x", api="openai", model="m", dtype="f16",
                                         ctx=512, concurrency=2)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, c: [{"text": "x", "tokens": 1}])
    monkeypatch.setattr(worker.embeddings, "upsert_book",
                        lambda *a, **k: (_ for _ in ()).throw(PlatformMissing("no pack")))
    assert worker_embed._embed_parallel(con, collection, recipe) is False
    rows = con.execute("SELECT error, retries, embed_done FROM documents").fetchall()
    assert all(r["error"] is None and r["retries"] == 0 and r["embed_done"] == 0 for r in rows)
    worker_deferrals._platform_said.clear()
