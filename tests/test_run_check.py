"""tests/test_run_check.py — a vector is written only from an answer that
names a validated run (docs/03-checking.md §3.3; migration plan, step 13e).

    Validate once; then every answer says which run gave it.

What is proved here, against a stand-in endpoint that states a run with
every answer and describes it at `/louise/runs/<id>`:

  - an answer naming a run this peer has not validated writes NO row and
    marks NOTHING: the document is deferred untouched, never errored;
  - the gate runs against that run AT ONCE, once per (space, run) and not
    once per answer, and work resumes under it when it passes;
  - a run that changes mid-document stops the write; what the validated run
    wrote stays, and the document stays selectable;
  - an endpoint that states no run serves a query and refuses a write;
  - a run that fails is kept as a failure, pauses the collection's embedding
    with its reason, and is not gated again;
  - a run whose batches differ from one text at a time is validated for
    single-text work only — the fault that corrupted 714 books (2026-07);
  - a collection older than Codex version 3 is not touched at all.
"""
import json

import httpx
import pytest

from app import model_load, collections as collections_mod, config, db, embeddings, run_check, worker
from app.hold import collection as col, embedder as emb, runs as hold_runs
from app.hold.codex import canonical_json, digest
from app.verify import backend_gate
from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed

from app.hold import envelope as env

#: this node's public key, as a statement names it: the only signer counted
ME = env.key_text(KEY.verify_key)
from tests.hold.test_template import recipe as a_recipe

ENDPOINT = "http://encoder:30437"
DOC_URL = f"{ENDPOINT}/upstream/medcpt-article"
QUERY_URL = f"{ENDPOINT}/upstream/medcpt-query"


def a_run(flag: str = "") -> tuple[str, dict]:
    """A run as an endpoint would state it: its id IS the hash of its description."""
    obj = {"driver": "kernel 6.18.0; xe 9F2C1A; libze-intel-gpu1 26.05.1",
           "engine": {"name": "llama.cpp", "build": "b10630", "variant": "sycl",
                      "image": "sha256:" + "8c" * 32,
                      "args": ["llama-server", "-m", "${WEIGHTS}", "--embedding"]
                              + ([flag] if flag else []),
                      "env": {}, "device": "Intel(R) Arc(TM) Pro B70 Graphics"},
           "weights": "sha256:" + "e2" * 32}
    return digest(canonical_json(obj)), obj


def opening(texts, tag: bytes = b""):
    """The stand-in encoder: a function of a text's OPENING. The client cuts a
    text to the encoder's window before it sends it (`_embed_batch`), so a
    stand-in that hashed the whole text would answer differently for the long
    calibration texts than it did when the collection was created — a
    difference no real encoder has."""
    return fake_embed([t[:120] for t in texts], tag=tag)


def opening_query(texts):
    return opening(texts, tag=b"query")


R1, R1_OBJ = a_run()
R2, R2_OBJ = a_run("--flash-attn")


class Endpoint:
    """The model container, as far as a client sees it: `/v1/embeddings`
    with `Louise-Run` on the answer, and `/louise/runs/<id>`."""

    def __init__(self) -> None:
        self.run: str | None = R1            # what the next answers name
        self.by_url: dict[str, str | None] = {}   # …unless this endpoint has its own
        self.known = {R1: R1_OBJ, R2: R2_OBJ}
        self.tag = b""                       # another function, when set
        self.batches_differ = False
        self.posts = 0
        self.texts = 0
        self.switch_after: int | None = None  # answers until the run changes
        self.levels: list[str | None] = []
        self.canary_fail = 0                 # so many requests meet a context that fails its canary

    def post(self, url, *, json=None, timeout=None, headers=None):   # noqa: A002
        self.posts += 1
        if self.canary_fail > 0:
            # the engine discarded the context it created for this request
            # (P11's canary), as it arrives through LocalAI
            self.canary_fail -= 1
            return httpx.Response(500, request=httpx.Request("POST", url), json={"error": {
                "code": 500, "type": "", "message": "rpc error: code = Internal desc = context "
                "canary failed: the context created for this request did not reproduce the "
                "output of the load's for the same input and was discarded: try again"}})
        texts = json["input"]
        self.texts += len(texts)
        self.levels.append((headers or {}).get("Louise-Level"))
        if self.switch_after is not None:
            if self.switch_after <= 0:
                self.run = R2
            self.switch_after -= 1
        if url.startswith(QUERY_URL):
            vectors = opening_query(texts)
        else:
            vectors = opening(texts, tag=self.tag)
        if self.batches_differ and len(texts) > 1:
            # a direction moved well inside the tolerance (cosine ~0.9998)
            # and far outside last-bit noise: a batching fault to the batch
            # check, never to the cosines. Last-bit noise alone is within
            # the run's own band since amendment (b) of 2026-10-12 (03 §3.3)
            vectors = [[v[0] + 0.02] + list(v[1:]) for v in vectors]
        request = httpx.Request("POST", url)
        run = next((r for u, r in self.by_url.items() if url.startswith(u)), self.run)
        return httpx.Response(
            200, request=request,
            headers={"Louise-Run": run} if run else {},
            json={"data": [{"index": i, "embedding": v} for i, v in enumerate(vectors)]})

    def get(self, url, *, timeout=None):
        request = httpx.Request("GET", url)
        run_id = url.rsplit("/", 1)[-1]
        if not url.startswith(f"{ENDPOINT}/louise/runs/") or run_id not in self.known:
            return httpx.Response(404, request=request)
        return httpx.Response(200, request=request, json=self.known[run_id])


@pytest.fixture
def endpoint(monkeypatch):
    r = Endpoint()
    monkeypatch.setattr(embeddings.httpc, "post", r.post)
    monkeypatch.setattr(run_check.httpx, "get", r.get)
    # the stand-in is no LocalAI: its /system is a 404, so the gate reads "no
    # options" from it rather than "cannot say" (run_check.creates_per_request)
    def no_system(server):
        raise model_load._NoRoute()
    monkeypatch.setattr(model_load, "_fetch_system", no_system)
    model_load.reset()
    return r


@pytest.fixture
def node(tmp_path, monkeypatch, endpoint):
    """A LOUISE_ROOT holding one VERSION-3 collection whose file reaches its
    encoder through the stand-in endpoint."""
    root = tmp_path / "louise"
    (root / "collections").mkdir(parents=True)
    codex = col.create_from_recipe(
        root / "collections", "gutenberg", a_recipe(), platform_image=PLATFORM,
        embed=opening, embed_query=opening_query, name="gutenberg",
        key=KEY, now=NOW)
    assert codex.version >= 3

    cfg = tmp_path / "config" / "collections"
    cfg.mkdir(parents=True)
    (cfg / "gutenberg.toml").write_text(
        f'codex = "{codex.collection_id}"\nembed = "on-demand"\n'
        f'[encoder]\nurl = "{DOC_URL}"\nquery_url = "{QUERY_URL}"\n'
        'embed_model = "medcpt-article"\nquery_model = "medcpt-query"\n', encoding="utf-8")
    monkeypatch.setenv("LOUISE_ROOT", str(root))
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(collections_mod.config, "DATA_DIR", root)
    from app.bundles import keys as node_keys
    monkeypatch.setattr(node_keys, "load_signing_key", lambda path=None: KEY)
    run_check.reset_cache()
    backend_gate.reset_cache()
    hold_runs._read.clear()
    collection = next(c for c in collections_mod.load_all() if c.name == "gutenberg")
    # a node keeps its CPU twin's reference for the weights it gates (invariant
    # 12): without one no card run is gated (`test_no_card_run_is_gated_without_
    # a_stored_cpu_reference`)
    for role in ("document", "query"):
        _cpu_reference(root / "collections", codex, role=role)
    return root / "collections", collection, codex


def chunks(n: int, book: int = 7) -> list[dict]:
    return [{"id": f"g:{book}:{i}", "seq": i, "chapter": "", "text": f"chunk {i} of {book}"}
            for i in range(n)]


def stored(collection) -> int:
    dbh = embeddings._conn(collection)
    if embeddings.TABLE not in dbh.table_names():
        return 0
    return dbh.open_table(embeddings.TABLE).count_rows()


def statements_kept(root, role: str = "document") -> list[dict]:
    """This peer's statements about the DOCUMENT encoder's runs. The space of
    the fixture is asymmetric, so its query encoder is gated too, by itself
    (`test_the_query_encoder_is_a_run_of_its_own`)."""
    d = hold_runs.directory(root, "gutenberg")
    return [emb.read_statement(json.loads(p.read_bytes()))
            for p in sorted(d.glob(f"{role}-*.json"))] if d.is_dir() else []


def _doc(con, uid="g:7"):
    con.execute(
        "INSERT INTO documents(uid,source,native_id,path,in_scope,rdf_done,fts_done,"
        "embed_done,chunks) VALUES(?,?,?,?,1,1,1,0,3)", (uid, "g", uid.split(":")[1], "/x"))
    return con.execute("SELECT * FROM documents WHERE uid=?", (uid,)).fetchone()


# ---- the write is refused, and nothing is marked ---------------------------------

def test_an_unvalidated_run_writes_no_row(node, endpoint):
    root, collection, codex = node
    with pytest.raises(hold_runs.RunUnvalidated) as e:
        embeddings.upsert_book(7, "en", chunks(3), collection)
    assert e.value.run_id == R1 and e.value.failed is False
    assert stored(collection) == 0, "an unvalidated answer reached the table"


def test_the_worker_defers_the_document_and_marks_nothing(node, endpoint, monkeypatch):
    root, collection, codex = node
    con = db.connect(collection)
    row = _doc(con)
    monkeypatch.setattr(worker, "_load_chunks", lambda row, collection: chunks(3))

    assert worker._execute_step(con, collection, "embed", row) is False, \
        "a deferral is not work"
    after = con.execute("SELECT * FROM documents WHERE uid='g:7'").fetchone()
    assert after["error"] is None, "an error takes a document out of every selection"
    assert after["retries"] == 0 and after["embed_done"] == 0
    assert stored(collection) == 0


@pytest.mark.parametrize("exc", [
    hold_runs.RunUnvalidated("new", R1),
    hold_runs.RunUnvalidated("failed", R1, failed=True),
    hold_runs.RunRefused("no run"),
    emb.GateDeferred("unreachable"),
])
def test_the_runs_state_is_never_the_documents_fault(exc):
    assert worker.transient_failure(exc) is True


# ---- the gate: at once, and once ---------------------------------------------------

def test_the_gate_runs_at_once_and_work_resumes_under_the_run(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)

    assert backend_gate.embed_allowed(con, collection) is True
    kept = statements_kept(root)
    assert [b["run"] for b in kept] == [R1]
    body = kept[0]
    assert body["version"] == 5 and body["role"] == "document"
    assert body["space_id"] == codex.space_id
    assert body["engine"] == R1_OBJ["engine"] and body["driver"] == R1_OBJ["driver"]
    assert body["batch_invariant"] is True and body["fingerprint"].startswith("sha256:")

    assert embeddings.upsert_book(7, "en", chunks(3), collection) == 3
    assert stored(collection) == 3


def test_once_per_run_not_once_per_answer(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    gate_cost = endpoint.texts
    assert gate_cost >= 512, "the gate embeds the whole calibration set"

    # cached: asking again costs nothing at all
    assert backend_gate.embed_allowed(con, collection) is True
    assert endpoint.texts == gate_cost

    # twenty documents: twenty answers, no second gate
    for book in range(20):
        embeddings.upsert_book(book, "en", chunks(2, book), collection)
    assert endpoint.texts == gate_cost + 40

    # and a verdict forgotten — as in a new process — costs one tiny request
    # an encoder and the re-check of each kept statement (its sixteen
    # sampled texts), never 512: the statement is what validates the run
    run_check.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is True
    n = codex.space.calibration.n
    assert endpoint.texts == gate_cost + 40 + 2 + 2 * n, \
        "one probe and one re-check each: document, query"

    # the re-check is once per process: asked again, only the probes
    backend_gate.reset_cache()
    run_check._verdicts.clear()
    assert backend_gate.embed_allowed(con, collection) is True
    assert endpoint.texts == gate_cost + 40 + 2 + 2 * n + 2, "a probe each, no re-check"
    assert len(statements_kept(root)) == 1


def test_the_query_encoder_is_a_run_of_its_own(node, endpoint):
    """03 §3.3: "An asymmetric space's query encoder is a run of its own,
    validated against the query reference vectors" — gated at once and by
    itself, from the same place, and never deciding whether documents may be
    embedded."""
    root, collection, codex = node
    con = db.connect(collection)
    endpoint.by_url[QUERY_URL] = R2
    assert backend_gate.embed_allowed(con, collection) is True
    document, = statements_kept(root)
    query, = statements_kept(root, "query")
    assert (document["run"], document["role"]) == (R1, "document")
    assert (query["run"], query["role"]) == (R2, "query")
    assert run_check.answering(collection) == {"document": R1, "query": R2}

    # a query side that states no run pauses nothing: it is only searched with
    endpoint.by_url[QUERY_URL] = None
    run_check.reset_cache()
    endpoint.run = R1
    assert backend_gate.embed_allowed(con, collection) is True


def test_backend_gate_off_does_not_switch_the_run_check_off(node, endpoint, monkeypatch):
    root, collection, codex = node
    monkeypatch.setattr(config, "BACKEND_GATE", "off")
    endpoint.run = None
    assert backend_gate.embed_allowed(db.connect(collection), collection) is False


def test_a_second_caller_does_not_start_a_second_gate(node, endpoint):
    """Two threads of one collection's stage: the one that finds the other
    looking gets False for this round — never a wait, never a second gate."""
    root, collection, codex = node
    con = db.connect(collection)
    lock = run_check._looking.setdefault(run_check._flight(collection),
                                         __import__("threading").Lock())
    assert lock.acquire(blocking=False)
    try:
        assert backend_gate.embed_allowed(con, collection) is False
        assert endpoint.posts == 0, "it asked the endpoint while another was gating"
    finally:
        lock.release()


def test_two_spaces_on_one_model_gate_one_at_a_time(node, endpoint, monkeypatch):
    """ONE GATE PER MODEL, not per space (the node, 2026-11-11): wikidata and
    normattiva-nemo, two spaces on one Nemotron, gated it side by side and
    each deferred the other's fresh-context pass. A collection of ANOTHER
    space on the same encoder gating now: this one waits for the round,
    asks the endpoint nothing. Another model on the same URL has a flight of
    its own."""
    import dataclasses
    import threading
    from types import SimpleNamespace
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    other_space = SimpleNamespace(name="other", codex=SimpleNamespace(
        space_id="sha256:" + "ab" * 32))
    assert other_space.codex.space_id != collection.codex.space_id
    real = collections_mod.recipe_for
    monkeypatch.setattr(collections_mod, "recipe_for",
                        lambda c: recipe if c is other_space else real(c))
    assert run_check._flight(other_space) == run_check._flight(collection)

    lock = run_check._looking.setdefault(run_check._flight(other_space), threading.Lock())
    assert lock.acquire(blocking=False)
    try:
        con = db.connect(collection)
        assert backend_gate.embed_allowed(con, collection) is False
        assert endpoint.posts == 0, "it gated beside another space's gate on its model"
    finally:
        lock.release()

    another_model = SimpleNamespace(name="third", codex=collection.codex)
    monkeypatch.setattr(collections_mod, "recipe_for",
                        lambda c: dataclasses.replace(recipe, model="another-model")
                        if c is another_model else real(c))
    assert run_check._flight(another_model) != run_check._flight(collection)


def test_an_asymmetric_spaces_query_model_has_its_flight_too(node, endpoint):
    """A look gates the query encoder as well (`_look_at_the_query_side`), so
    a gate running on the QUERY model holds this collection's look too; and a
    look that could not take every flight lets go of those it took."""
    import threading
    root, collection, codex = node
    query_key = f"{QUERY_URL} medcpt-query"
    assert run_check._flights(collection) == sorted([f"{DOC_URL} medcpt-article", query_key])
    lock = run_check._looking.setdefault(query_key, threading.Lock())
    assert lock.acquire(blocking=False)
    try:
        assert backend_gate.embed_allowed(db.connect(collection), collection) is False
        assert endpoint.posts == 0, "it asked a model whose gate another look holds"
        assert not run_check._looking[f"{DOC_URL} medcpt-article"].locked()
    finally:
        lock.release()
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True


def test_a_validated_collection_stands_aside_while_another_spaces_gate_runs_on_its_model(
        node, endpoint):
    """THE WIDER POINT (München, 2026-11-11): a collection already validated on
    the model and embedding on it answers from its cached verdict, so the
    flight alone never stops it — and its requests deferred the other space's
    fresh-context pass for as long as it embedded. While another collection's
    gate runs on the model it stands aside, says so once, and asks nothing."""
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True        # validated, cached
    recipe = collections_mod.recipe_for(collection)
    posts = endpoint.posts
    assert run_check.gating_elsewhere(collection) is None
    with run_check._gate_running(recipe, "document", root, "normattiva-nemo"):
        assert run_check.gating_elsewhere(collection) == "normattiva-nemo"
        assert backend_gate.embed_allowed(con, collection) is False
        assert backend_gate.embed_allowed(con, collection) is False
        assert endpoint.posts == posts, "it asked the model while another space's gate ran"
    # its own gate is no reason to stand aside
    with run_check._gate_running(recipe, "document", root, "gutenberg"):
        assert run_check.gating_elsewhere(collection) is None
    assert run_check._gating == {}
    assert backend_gate.embed_allowed(con, collection) is True
    said = [r["message"] for r in con.execute(
        "SELECT message FROM events WHERE stage='run-check' AND message LIKE '%stands aside%'")]
    assert len(said) == 1 and "normattiva-nemo" in said[0], said


def test_a_gate_holds_its_model_for_its_length_and_lets_go_after(node, endpoint, monkeypatch):
    root, collection, codex = node
    seen: dict = {}

    def gate(*a, **k):
        seen.update(run_check._gating)
        raise emb.GateDeferred("the encoder went away")
    monkeypatch.setattr(run_check, "_validate", gate)
    with pytest.raises(emb.GateDeferred):
        run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection))
    assert seen == {(DOC_URL, "medcpt-article"):
                    (str(hold_runs.directory(root, "gutenberg")), "gutenberg")}
    assert run_check._gating == {}, "a deferred gate let go of its model"


# ---- a run that changes under the work ---------------------------------------------

def test_a_run_that_changes_mid_document_stops_the_write(node, endpoint, monkeypatch):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    monkeypatch.setattr(config, "EMBED_SLICE_CHUNKS", 2)

    endpoint.switch_after = 2                  # two more answers from R1, then R2
    with pytest.raises(hold_runs.RunUnvalidated) as e:
        embeddings.upsert_book(7, "en", chunks(6), collection)
    assert e.value.run_id == R2
    assert stored(collection) == 2, "the validated run's slice stays; R2's is not written"

    # the verdict was forgotten with it, so the stage looks again: R2 is
    # gated at once, passes, and the document RESUMES from what is written
    endpoint.switch_after = None
    before = endpoint.texts
    assert backend_gate.embed_allowed(con, collection) is True
    assert sorted(b["run"] for b in statements_kept(root)) == sorted([R1, R2])
    gated = endpoint.texts
    assert gated - before >= 512
    assert embeddings.upsert_book(7, "en", chunks(6), collection) == 6
    assert stored(collection) == 6
    assert endpoint.texts - gated == 4, "the two chunks already written were embedded again"


def test_a_slice_answered_by_two_runs_is_not_written(node, endpoint, monkeypatch):
    """One slice, several requests: every answer counts, not the last one."""
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    endpoint.switch_after = 1
    with pytest.raises(hold_runs.RunUnvalidated):
        embeddings.upsert_book(7, "en", chunks(3), collection)
    assert stored(collection) == 0


# ---- an endpoint that states no run --------------------------------------------------

def test_a_runless_endpoint_serves_a_query_and_refuses_a_write(node, endpoint):
    root, collection, codex = node
    endpoint.run = None
    recipe = collections_mod.recipe_for(collection)

    vector = embeddings._embed_texts(["what is a lighthouse"], recipe=recipe, query=True)
    assert len(vector) == 1 and len(vector[0]) == codex.space.dim

    with pytest.raises(hold_runs.RunRefused, match="states no run identity"):
        embeddings.upsert_book(7, "en", chunks(3), collection)
    assert stored(collection) == 0

    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is False
    state = backend_gate.gate_state(con)
    assert state["allowed"] is False and "no run identity" in state["reason"]
    assert statements_kept(root) == [], "there is no run to make a statement about"


def test_a_description_that_does_not_hash_to_the_run_is_refused(node, endpoint):
    root, collection, codex = node
    endpoint.known[R1] = R2_OBJ                 # the platform's two answers disagree
    with pytest.raises(hold_runs.RunRefused, match="does not hash"):
        run_check.stated_run(collections_mod.recipe_for(collection))
    assert backend_gate.embed_allowed(db.connect(collection), collection) is False
    assert statements_kept(root) == []


def test_the_platform_is_found_before_upstream_or_at_the_model_pools_url():
    assert hold_runs.base_url(DOC_URL) == ENDPOINT
    assert hold_runs.base_url("http://enc:8080", "http://encoder:30437/") == ENDPOINT
    assert hold_runs.base_url("http://enc:8080") is None


# ---- a run that fails, and one that batches differently ---------------------------------

def test_a_failed_run_is_kept_pauses_and_is_not_gated_again(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    endpoint.tag = b"another model"
    assert backend_gate.embed_allowed(con, collection) is False
    kept = statements_kept(root)
    assert len(kept) == 1 and hold_runs.passing(kept[0], codex) is False, \
        "a failure is kept too, so the run is not retried against the same set"
    assert "FAILED the gate" in backend_gate.gate_state(con)["reason"]

    cost = endpoint.texts
    run_check.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is False
    # two probes, and the passing QUERY statement re-checked (its sixteen
    # sampled texts); the failed document run is not gated a second time
    assert endpoint.texts == cost + 2 + codex.space.calibration.n, \
        "the failed run was gated a second time"

    with pytest.raises(hold_runs.RunUnvalidated) as e:
        embeddings.upsert_book(7, "en", chunks(2), collection)
    assert e.value.failed is True and stored(collection) == 0


def test_a_run_whose_batches_differ_is_for_single_text_work_only(node, endpoint, monkeypatch):
    root, collection, codex = node
    monkeypatch.setattr(config, "EMBED_BATCH", 4)
    endpoint.batches_differ = True
    con = db.connect(collection)

    assert backend_gate.embed_allowed(con, collection) is False
    body = statements_kept(root)[0]
    assert hold_runs.passing(body, codex) is True, "every cosine is within tolerance"
    assert body["batch_invariant"] is False
    assert "single-text work only" in backend_gate.gate_state(con)["reason"]

    # the same run, the same statement, contributing one text at a time
    monkeypatch.setattr(config, "EMBED_BATCH", 1)
    run_check.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is True
    assert embeddings.upsert_book(7, "en", chunks(2), collection) == 2


def test_the_gate_contributes_with_the_workers_concurrency(node, endpoint, monkeypatch):
    """`recipe.concurrency` documents in flight is a setting the answers can
    depend on, so the gate's second pass sends that many requests at once."""
    root, collection, codex = node
    from dataclasses import replace
    recipe = replace(collections_mod.recipe_for(collection), concurrency=4)
    assert run_check.batched(recipe) is True
    contribute = run_check.answers(recipe, how="contribute")
    texts = [f"text {i}" for i in range(16)]
    assert contribute(texts) == run_check.answers(recipe, how="one")(texts)
    assert contribute.runs == {R1}


def test_the_whole_set_is_timed_on_the_workers_lanes_in_order(node, endpoint, monkeypatch):
    """The benchmark (the whole set's tokens/s) is measured with as many slices
    in flight as the worker keeps documents (operator, 2026-12-19: "a benchmark
    at 50% GPU usage makes no sense"): the same vectors, in order, with more
    than one request at once."""
    import threading
    import time as _time
    root, collection, codex = node
    from dataclasses import replace
    recipe = replace(collections_mod.recipe_for(collection), concurrency=3)
    texts = [f"text {i}" for i in range(5 * run_check.SLICE + 7)]
    monkeypatch.setattr(config, "EMBED_PLUGIN_SLOTS", 1)
    alone = run_check.answers(replace(recipe, concurrency=1))(texts)
    monkeypatch.setattr(config, "EMBED_PLUGIN_SLOTS", 2)
    real = embeddings.embed_calibration
    state = {"now": 0, "most": 0}
    lock = threading.Lock()

    def counted(*a, **k):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        try:
            _time.sleep(0.02)
            return real(*a, **k)
        finally:
            with lock:
                state["now"] -= 1

    monkeypatch.setattr(embeddings, "embed_calibration", counted)
    assert run_check.answers(recipe)(texts) == alone, "the same vectors, in the set's order"
    assert 1 < state["most"] <= 3, state


# ---- stopping, and a statement nobody signed ------------------------------------------

def test_a_node_that_is_stopping_leaves_the_gate_and_keeps_nothing(node, endpoint):
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    asked = {"n": 0}

    def stop() -> bool:
        asked["n"] += 1
        return asked["n"] > 3

    with pytest.raises(emb.GateDeferred, match="stopping"):
        run_check.validate(root, "gutenberg", codex, recipe, key=KEY, now=NOW, stop=stop)
    assert endpoint.texts < 512, "it went on embedding after it was told to stop"
    assert statements_kept(root) == []


def test_the_pass_itself_is_handed_on_with_all_512_cosines(node, endpoint):
    """The statement keeps the quorum; the operator's cross-vendor reference
    (approved-encoders.md) reads the whole set, which `hold embedder check`
    prints from the pass handed on here — after its statement is kept."""
    root, collection, codex = node
    passes: list = []
    body = run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection),
                              key=KEY, now=NOW, on_run=passes.append)
    (run,) = passes
    assert len(run.all_cosines) == 512 and run.cosines == tuple(run.all_cosines[i] for i in run.sampled)
    assert [b["run"] for b in statements_kept(root)] == [body["run"]]
    assert "all_cosines" not in body, "the signed statement is unchanged (09 §9.12)"


def test_a_pass_whose_answers_came_from_two_runs_is_inconclusive(node, endpoint):
    root, collection, codex = node
    endpoint.switch_after = 100
    with pytest.raises(emb.GateDeferred, match="inconclusive"):
        run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection),
                           key=KEY, now=NOW)
    assert statements_kept(root) == []


def test_a_statement_nobody_signed_validates_nothing(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    path = hold_runs.path_for(root, "gutenberg", R1)
    forged = json.loads(path.read_bytes())
    forged["body"]["run"] = R2
    hold_runs.path_for(root, "gutenberg", R2).write_bytes(canonical_json(forged))

    hold_runs.check(root, "gutenberg", codex, {R1}, signer=ME)
    with pytest.raises(hold_runs.RunUnvalidated):
        hold_runs.check(root, "gutenberg", codex, {R2}, signer=ME)


def test_the_check_is_a_lookup_until_the_directory_changes(node, endpoint, monkeypatch):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    reads = {"n": 0}
    real = emb.read_statement

    def counting(envelope):
        reads["n"] += 1
        return real(envelope)

    monkeypatch.setattr(emb, "read_statement", counting)
    for _ in range(50):
        hold_runs.check(root, "gutenberg", codex, {R1}, signer=ME)
    assert reads["n"] == 0, "a signature was verified per answer"

    hold_runs.path_for(root, "gutenberg", R1).touch()
    path = hold_runs.path_for(root, "gutenberg", R1)
    path.write_bytes(path.read_bytes() + b"\n")
    hold_runs.check(root, "gutenberg", codex, {R1}, signer=ME)
    assert reads["n"] == 1, "a changed directory is read again"


# ---- a planted validation (operator, 2026-09-28) ------------------------------------------

def _forge(root, codex, run_id, key):
    """A statement that says `run_id` passed, signed — validly — by `key`,
    in this collection's `state/calibration/`: what anyone who can write
    there could plant, with a key made for the purpose."""
    path = hold_runs.path_for(root, "gutenberg", R1)
    body = dict(json.loads(path.read_bytes())["body"], run=run_id,
                key=env.key_text(key.verify_key))
    out = hold_runs.path_for(root, "gutenberg", run_id)
    out.write_bytes(canonical_json(env.sign(env.CALIBRATION, body, key)))
    return out


def test_a_statement_signed_by_another_key_validates_nothing(node, endpoint):
    """Layer 1: the signature verifies — under the key written in the file —
    and it counts for nothing, because this node did not make it."""
    from nacl import signing
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    stranger = signing.SigningKey(b"\x07" * 32)
    planted = _forge(root, codex, R2, stranger)
    assert emb.read_statement(json.loads(planted.read_bytes()))["run"] == R2, \
        "the planted file verifies on its own"

    with pytest.raises(hold_runs.RunUnvalidated):
        hold_runs.check(root, "gutenberg", codex, {R2}, signer=ME)
    assert planted.name in hold_runs.foreign(root, "gutenberg")

    # the endpoint now answers from R2: the gate runs, as for any untested run
    endpoint.run = R2
    before = endpoint.texts
    run_check.reset_cache()
    backend_gate.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is True
    assert endpoint.texts - before >= 512, "the planted statement spared R2 the gate"


def test_a_node_with_no_key_counts_no_statement(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    assert hold_runs.statements(root, "gutenberg", codex, signer=None) == {}
    with pytest.raises(hold_runs.RunUnvalidated):
        hold_runs.check(root, "gutenberg", codex, {R1}, signer=None)


def test_a_kept_statement_that_no_longer_holds_is_set_aside_and_gated_again(node, endpoint):
    """Layer 3: the same run id, other answers — a statement the evidence no
    longer supports. The first use after start re-checks it, sets it aside,
    and gates the run from scratch, which fails and is kept."""
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    assert hold_runs.passing(statements_kept(root)[0], codex) is True

    run_check.reset_cache()          # a new process
    backend_gate.reset_cache()
    endpoint.tag = b"another model"
    assert backend_gate.embed_allowed(con, collection) is False
    aside = sorted((hold_runs.directory(root, "gutenberg") / "set-aside").glob("document-*"))
    assert len(aside) == 1, "the statement that did not hold is kept, set aside"
    kept = statements_kept(root)
    assert len(kept) == 1 and hold_runs.passing(kept[0], codex) is False, \
        "the gate ran from scratch and its failure is the statement now"


def test_a_write_waits_for_the_re_check_after_start(node, endpoint):
    """A kept statement is not relied on until it has been re-checked in this
    process: the write is deferred, never an error, and goes ahead once the
    stage's `embed_allowed` has re-checked it."""
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    run_check.reset_cache()
    backend_gate.reset_cache()
    with pytest.raises(hold_runs.RunUnvalidated) as e:
        embeddings.upsert_book(7, "en", chunks(2), collection)
    assert e.value.failed is False and "re-checked" in str(e.value)
    assert stored(collection) == 0
    assert backend_gate.embed_allowed(con, collection) is True
    assert embeddings.upsert_book(7, "en", chunks(2), collection) == 2


def test_a_re_check_answered_by_another_run_decides_nothing(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    run_check.reset_cache()
    endpoint.switch_after = 0            # every answer from now on names R2
    with pytest.raises(emb.GateDeferred, match="inconclusive"):
        run_check.recheck(root, "gutenberg", codex,
                          collections_mod.recipe_for(collection), R1, key=KEY)
    assert not (hold_runs.directory(root, "gutenberg") / "set-aside").exists()


def _refusing(endpoint, monkeypatch, url: str, n: int) -> dict:
    """The card refuses the next `n` requests to `url` memory, as LocalAI
    says it (503 `no_room_on_device`, app/httpc.py `no_room`)."""
    left = {"n": n}

    def post(u, **kw):
        if u.startswith(url) and left["n"] > 0:
            left["n"] -= 1
            return httpx.Response(503, request=httpx.Request("POST", u), json={"error": {
                "code": 503, "type": "no_room_on_device",
                "message": "Compute error: the device had no memory for this computation, "
                           "try again later."}})
        return endpoint.post(u, **kw)
    monkeypatch.setattr(embeddings.httpc, "post", post)
    return left


def _room(monkeypatch, fits: bool) -> list:
    from app import model_evict
    asked: list = []

    def room_for_refused(server, model, *, protect=(), asked_by="a question"):
        asked.append((model, asked_by, sorted(protect)))
        return model_evict.Outcome(fits, unloaded=("louise-describe-qwen3.6-35b-a3b",) if fits else ())
    monkeypatch.setattr(model_evict, "room_for_refused", room_for_refused)
    monkeypatch.setattr(model_evict, "question_models", lambda: [("http://encoder:30437", "chat")])
    return asked


def test_a_re_check_the_card_refused_makes_room_and_asks_once_more(node, endpoint, monkeypatch):
    """2026-12-15, live: gutenberg's query run was re-checked at every settle
    since the worker's start and the card refused it memory every time (503
    `no_room_on_device`, the idle 35B describer on the card); nothing on the
    path made room, and the collection's vector leg was withheld from every
    search for over an hour. The operator's rule for a refusal (2026-11-29,
    "B"): Louise unloads its own least recently used idle model, then asks
    ONCE more — the re-check too."""
    root, collection, codex = node
    endpoint.by_url[QUERY_URL] = R2
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    body, = statements_kept(root, "query")
    run_check.reset_cache()                              # a new process: re-checked again
    left = _refusing(endpoint, monkeypatch, QUERY_URL, 1)
    asked = _room(monkeypatch, True)
    said: list[str] = []
    assert run_check.recheck(root, "gutenberg", codex, collections_mod.recipe_for(collection), R2,
                             role="query", key=KEY, log=said.append) is True
    assert left["n"] == 0, "the card refused the first request"
    assert asked == [("medcpt-query", "a re-check", [])], \
        "room asked once, for the refused side; a re-check has no question's models to keep (#228)"
    assert run_check.rechecked(codex, "query", R2, body), "marked: the web relies on it"
    assert any("room made, its sample asked once more" in m for m in said), said
    assert not (hold_runs.directory(root, "gutenberg") / "set-aside").exists()


@pytest.mark.parametrize("fits, refusals", [(False, 1), (True, 2)])
def test_a_re_check_refused_with_no_room_made_or_twice_is_deferred(node, endpoint, monkeypatch,
                                                                    fits, refusals):
    """No room made, or the card refusing the second asking too: a deferral
    (GateDeferred), nothing set aside and nothing marked, asked again at the
    next settle — as before; never asked a third time."""
    root, collection, codex = node
    endpoint.by_url[QUERY_URL] = R2
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    body, = statements_kept(root, "query")
    run_check.reset_cache()
    left = _refusing(endpoint, monkeypatch, QUERY_URL, refusals)
    asked = _room(monkeypatch, fits)
    with pytest.raises(emb.GateDeferred, match="EndpointNoRoom"):
        run_check.recheck(root, "gutenberg", codex, collections_mod.recipe_for(collection), R2,
                          role="query", key=KEY)
    assert left["n"] == 0 and len(asked) == 1
    assert not run_check.rechecked(codex, "query", R2, body)
    assert not (hold_runs.directory(root, "gutenberg") / "set-aside").exists()


@pytest.mark.parametrize("fits, refusals, answered", [(True, 1, True), (False, 1, False), (True, 2, False)])
def test_every_checks_answers_make_room_once_when_the_card_refuses(node, endpoint, monkeypatch,
                                                                  fits, refusals, answered):
    """2026-12-16, live: the Met's re-creation carry deferred on 503
    `no_room_on_device` every 10 min, an idle 35B chat model holding the
    B70 — its sample's answers made no room (only the re-check did). Every
    check's answers (the gate, a re-check, a carry's sample) now make room
    once and ask once more; no room made, or refused twice: the refusal
    stands."""
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    left = _refusing(endpoint, monkeypatch, QUERY_URL, refusals)
    asked = _room(monkeypatch, fits)
    roomed: list = []
    embed = run_check.answers(recipe, query=True, on_room=lambda: roomed.append(1))
    if answered:
        assert len(embed(["a text"])) == 1 and embed.runs
        assert roomed == [1]
    else:
        with pytest.raises(embeddings.EndpointNoRoom):
            embed(["a text"])
    assert left["n"] == 0 and len(asked) == 1, "never asked a third time"
    assert asked[0][1] == "a check", "the card's line names the caller (Architecture's nit on fe7b2917)"
    left["n"] = 1
    run_check.answers(recipe, query=True, name="met.next", asked_by="met.next's carry sample")(["a text"]) \
        if fits else None
    assert not fits or asked[-1][1] == "met.next's carry sample"


def test_a_statement_whose_sample_is_not_the_quorum_does_not_hold(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    body = dict(statements_kept(root)[0], sampled=[0, 1, 2])
    ok, _, _ = hold_runs.recheck(codex, body, reference=[[0.0]] * 512,
                                 embed=lambda texts: [[1.0]] * len(texts))
    assert ok is False


# ---- the command line -------------------------------------------------------------------

def test_vectors_build_checks_each_batch_before_its_write():
    from app.hold import snapshot as snap, vectors_build as vb
    written: list = []
    calls = {"n": 0}

    def before_write():
        calls["n"] += 1
        if calls["n"] == 2:
            raise hold_runs.RunRefused("no run")

    todo = [{"id": f"c{i}", "book_id": 1, "lang": "en", "seq": i, "chapter": "",
             "text": f"t{i}", "tokens": 1} for i in range(6)]
    shard = snap.Shard.__new__(snap.Shard)
    object.__setattr__(shard, "slice", "en")
    object.__setattr__(shard, "n", 0)
    import unittest.mock as mock
    with mock.patch.object(vb, "pending", lambda codex, records, vectors_for: todo):
        with pytest.raises(hold_runs.RunRefused):
            vb.build(None, shards=[shard], records_for=lambda s: [],
                     vectors_for=lambda ids: {}, embed=lambda t: [[0.0]] * len(t),
                     write=written.append, batch=2, before_write=before_write)
    assert len(written) == 1, "the batch whose answers were refused was written"


def test_the_command_line_gates_a_new_run_inline(node, endpoint):
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    said: list[str] = []
    run_check.guard(root, "gutenberg", codex, recipe, {R1}, key=KEY, log=said.append)
    assert [b["run"] for b in statements_kept(root)] == [R1]
    assert any("new to this peer" in m for m in said)

    cost = endpoint.texts
    run_check.guard(root, "gutenberg", codex, recipe, {R1}, key=KEY)
    assert endpoint.texts == cost, "a validated run was gated again"

    with pytest.raises(hold_runs.RunRefused):
        run_check.guard(root, "gutenberg", codex, recipe, {None}, key=KEY)


# ---- everything older is untouched ---------------------------------------------------------

def test_a_collection_older_than_version_3_is_not_touched(isolated_config, monkeypatch):
    import dataclasses
    from tests.hold.conftest import pubmed_v2
    # a Codex written before the engine amendment (version 2), read for ever
    collection = dataclasses.replace(collections_mod.default_collection(), codex=pubmed_v2())
    assert run_check.applies(collection) is False and embeddings._by_run(collection) is False

    def three_arguments(batch, timeout, recipe):       # the shape it always had
        return [[1.0, 0.0, 0.0, 0.0] for _ in batch]

    monkeypatch.setattr(embeddings, "_embed_batch", three_arguments)
    run_check.check_write(collection, None, {None})     # silent: not its business


# ---- a check runs under a validated run, or is inconclusive ---------------------------------

def test_a_check_runs_under_a_validated_run_or_is_inconclusive(node, endpoint):
    """03 §3.3, checking: "An answer that names another makes the check
    inconclusive, and an inconclusive check yields no attestation." Never a
    verdict: an encoder that is not the space's says nothing about vectors
    that are."""
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    embed = run_check.checking(root, "gutenberg", codex, recipe, key=KEY)

    assert len(embed(["a text"])) == 1, "a new run is gated at once, inline, and answers"
    assert [b["run"] for b in statements_kept(root)] == [R1]

    endpoint.run = None
    with pytest.raises(emb.GateDeferred, match="inconclusive"):
        embed(["a text"])

    endpoint.run, endpoint.tag = R2, b"another model"
    with pytest.raises(emb.GateDeferred, match="inconclusive.*FAILED"):
        embed(["a text"])
    assert hold_runs.passing(next(b for b in statements_kept(root) if b["run"] == R2),
                             codex) is False


def test_an_older_collections_check_embeds_as_it_always_did(monkeypatch):
    from tests.hold.conftest import pubmed_v2
    asked = []
    monkeypatch.setattr(embeddings, "_embed_texts",
                        lambda texts, **kw: asked.append(kw) or [[0.0] for _ in texts])
    embed = run_check.checking("/nowhere", "pubmed", pubmed_v2(), "a recipe")
    assert embed(["x", "y"]) == [[0.0], [0.0]]
    # a check's texts are the collection's chunks: `embed_chunks`, text form
    assert asked == [{"recipe": "a recipe"}], "no run is asked of it"


def test_t3_that_cannot_run_under_a_validated_run_is_skipped_never_failed():
    """A peer with no encoder at all may import (03 §3.5); one whose encoder
    is not a validated run is no worse placed."""
    from app.hold import admit
    from tests.hold.conftest import pubmed

    def not_validated(texts):
        raise emb.GateDeferred("inconclusive — the check did not run under a validated run")

    codex = pubmed()
    accepted = [(f"c{i}", [1.0] + [0.0] * (codex.space.dim - 1)) for i in range(32)]
    tier = admit.tier3(codex, accepted, text_of=lambda cid: "its text",
                       embed=not_validated, seed=b"\x00" * 32)
    assert tier.verdict == admit.SKIPPED and "no compliant encoder" in tier.why


def test_a_deferral_a_command_lets_through_is_exit_3_not_a_refusal(node, monkeypatch, capsys):
    from app import louise
    root, collection, codex = node

    def deferred(*a, **k):
        raise emb.GateDeferred("the encoder could not be asked")

    monkeypatch.setattr(louise.col, "show", deferred)
    assert louise.main(["hold", "collection", "show", "gutenberg", "--root", str(root)]) == 3
    assert "deferred" in capsys.readouterr().err


def test_one_runner_address_serving_two_models_keeps_their_runs_apart():
    """VeGa, 2026-10-09: LocalAI serves every model from one address. Keyed
    on the URL alone, the run deposit-granite last heard was taken for
    gutenberg's document encoder and quarantined its embedding."""
    from types import SimpleNamespace
    from app import run_check
    run_check.reset_cache()
    granite = SimpleNamespace(url="http://localai:30286", query_url=None, model="vega-granite",
                              query_model="vega-granite")
    qwen = SimpleNamespace(url="http://localai:30286", query_url=None, model="vega-qwen3",
                           query_model="vega-qwen3")
    run_check.heard(granite, {"sha256:granite-run"})
    run_check.heard(qwen, {"sha256:qwen-run"})
    assert run_check._answering[(run_check._who(granite, False), "document")] == "sha256:granite-run"
    assert run_check._answering[(run_check._who(qwen, False), "document")] == "sha256:qwen-run"
    # the query side names its own model
    medcpt = SimpleNamespace(url="http://localai:30286", query_url=None, model="vega-medcpt-article",
                             query_model="vega-medcpt-query")
    assert run_check._who(medcpt, True) == ("http://localai:30286", "vega-medcpt-query")
    run_check.reset_cache()


def test_a_statement_borrowed_from_a_sister_collection_is_kept_as_its_own(node, endpoint):
    """A pass validates a run for the SPACE, so a statement under another
    collection of the same space counts — and is copied here: deleting that
    retired collection took gutenberg's statements with it (2026-10-12)."""
    import shutil
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    body = statements_kept(root)[0]
    sister = root / "gutenberg-retired" / "state"
    sister.mkdir(parents=True)
    shutil.move(str(hold_runs.directory(root, "gutenberg")), str(sister / "calibration"))
    hold_runs._read.clear()
    got = hold_runs.statements_for_space(root, "gutenberg", codex, signer=body["key"])
    assert body["run"] in got
    shutil.rmtree(root / "gutenberg-retired")
    hold_runs._read.clear()
    assert [s["run"] for s in statements_kept(root)] == [body["run"]], "kept as its own"


def test_a_second_collection_of_the_space_borrows_the_batching_with_the_statement(
        node, endpoint, monkeypatch):
    """legi, 2026-11-12 (the operator: "Leggi encoder is the same normattiva
    nemo encoding"): the statement was borrowed from normattiva-nemo, the
    batching record was read from legi's own file alone, found missing, and
    the full gate ran again for 11 minutes on a validated run. The record is
    borrowed with the statement now — copied in, one borrowed is one kept —
    and the second collection is admitted with no gate."""
    import shutil
    root, collection, codex = node
    monkeypatch.setattr(config, "EMBED_BATCH", 4)
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    recorded = hold_runs.batching_measured(root, "gutenberg", "document", R1)
    assert recorded and recorded["embed_batch"] == 4
    # the same space under another collection name: its statement and its
    # batching record live under ITS directory; this one holds neither
    sister = root / "gutenberg-sister" / "state"
    sister.mkdir(parents=True)
    for p_ in (hold_runs.directory(root, "gutenberg"), hold_runs._batching_file(root, "gutenberg")):
        shutil.move(str(p_), str(sister / p_.name))
    hold_runs._read.clear()
    run_check.reset_cache()
    assert hold_runs.batching_measured(root, "gutenberg", "document", R1) is None
    before = endpoint.texts
    hold_runs.check(root, "gutenberg", codex, {R1}, signer=run_check.signer(), batched=True,
                    contributes=run_check.contributing(collections_mod.recipe_for(collection)))
    assert endpoint.texts == before, "no gate: no text sent"
    assert hold_runs.batching_measured(root, "gutenberg", "document", R1) == recorded, \
        "the record is copied in with the statement"


def test_a_batching_record_without_the_spaces_statement_is_not_borrowed(node, endpoint, monkeypatch):
    """A record alone is no evidence: the run must hold a statement there too."""
    import shutil
    root, collection, codex = node
    monkeypatch.setattr(config, "EMBED_BATCH", 4)
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    other = root / "elsewhere" / "state"
    (other / "calibration").mkdir(parents=True)
    shutil.copy(hold_runs._batching_file(root, "gutenberg"), other / "gate-batching.json")
    hold_runs._batching_file(root, "gutenberg").unlink()
    with pytest.raises(hold_runs.RunUnvalidated, match="unrecorded batching"):
        hold_runs.check(root, "gutenberg", codex, {R1}, signer=run_check.signer(), batched=True,
                        contributes=run_check.contributing(collections_mod.recipe_for(collection)))


def test_a_verdict_measured_one_text_a_request_does_not_admit_a_batch(node, endpoint, monkeypatch):
    """2026-10-30 (München): every statement on the node read batch_invariant
    True — measured with EMBED_BATCH=1, the gate's `contribute` pass sending
    one text a request, which is no evidence for a batch. Raising EMBED_BATCH
    would have admitted batched answers no gate had measured. Now the
    batching a run was gated at is kept beside the statements, and a run
    gated at less than the node's current batching is gated again at it —
    automatically, before anything batched is written."""
    root, collection, codex = node
    con = db.connect(collection)
    monkeypatch.setattr(config, "EMBED_BATCH", 1)
    assert backend_gate.embed_allowed(con, collection) is True
    assert hold_runs.batching_measured(root, collection.name, "document", R1) is None, \
        "one text a request: nothing to record"
    cost = endpoint.texts

    monkeypatch.setattr(config, "EMBED_BATCH", 4)
    with pytest.raises(hold_runs.RunUnvalidated) as e:
        hold_runs.check(root, collection.name, codex, {R1}, signer=run_check.signer(),
                        batched=True, contributes=run_check.contributing(
                            collections_mod.recipe_for(collection)))
    assert e.value.failed is False and "gated at" in str(e.value)
    run_check.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is True
    assert endpoint.texts > cost, "the gate ran again, at the batching the node uses now"
    assert hold_runs.batching_measured(root, collection.name, "document", R1)["embed_batch"] == 4
    assert embeddings.upsert_book(7, "en", chunks(2), collection) == 2


# ---- the stored CPU reference (operator, 2026-10-31; near-exact-runs.md §2) ------

def _cpu_reference(root, codex, *, worst_row_to=None, role="document"):
    """The CPU twin's reference for the space's inputs, in the NODE's store
    through RAGE's API (app/rage/reference.py): every collection of these
    inputs finds it there, none keeps a copy (operator, 2026-11-22)."""
    from app.rage import reference as rage
    from tests.hold.test_embedder import perturbed
    items = run_check.calibration_items(root, "gutenberg", codex)
    texts = emb.gate_texts(codex, role, items)
    vectors = opening_query(texts) if role == "query" else opening(texts)
    import numpy as np
    vectors = [list(np.asarray(v, dtype="float32") / np.linalg.norm(v)) for v in vectors]
    if worst_row_to is not None:
        import tests.hold.test_embedder as te
        dim = len(vectors[0])
        old, te.DIM = te.DIM, dim
        try:
            vectors = perturbed(vectors, indices=(17,), to=worst_row_to)
        finally:
            te.DIM = old
    rage.put(codex, role, run_id="sha256:" + "c0" * 32,
             run={"driver": "cpu", "engine": {}, "weights": R1_OBJ["weights"]}, vectors=vectors)


def drop_cpu_reference(codex, role="document"):
    """The node's store without the space's reference for the role."""
    import shutil
    from app.rage import reference as rage
    shutil.rmtree(rage.store(codex, role, R1_OBJ["weights"]))


def test_no_card_run_is_gated_without_a_stored_cpu_reference(node, endpoint):
    """Invariant 12: every card run "reaches the stored CPU reference at
    0.999; a run that does not FAILS". With none stored the gate is not run
    at all (a rule in the way, named with the command that makes one), and
    the card is not asked the set; until 2026-11-12 such a run passed without
    that half of the check (new-collection.md, "What the review found")."""
    root, collection, codex = node
    for role in ("document", "query"):      # the space's query side is gated by the same look
        drop_cpu_reference(codex, role)
    con = db.connect(collection)
    before = endpoint.texts
    assert backend_gate.embed_allowed(con, collection) is False
    assert endpoint.texts - before < 16, "the set was never sent to the card (probes only)"
    assert statements_kept(root) == [], "no statement: nothing was measured"
    with pytest.raises(emb.GateError, match="holds no CPU reference.*hold embedder cpu-reference gutenberg`"):
        run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection))
    _cpu_reference(root, codex)
    run_check.reset_cache()
    assert backend_gate.embed_allowed(con, collection) is True, "made: the gate runs by itself"


def test_the_gate_is_published_while_it_runs_and_its_duration_kept_after(node, endpoint, monkeypatch):
    """The worker's gate is in its memory; the Library's card reads the node's
    store: published at the start (its run once stated), cleared at the end,
    and the time it took kept for the next one's expected end."""
    from app import node_state
    root, collection, codex = node
    seen = []

    def watching(url, **kw):
        seen.append(node_state.gates_running())
        return endpoint.post(url, **kw)
    monkeypatch.setattr(embeddings.httpc, "post", watching)
    run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection))
    during = [g for snap in seen for g in snap if g["collection"] == "gutenberg"]
    assert during and {g["role"] for g in during} == {"document"} and during[-1]["run"] == R1
    assert during[-1]["alone"] is True and during[-1]["since"] > 0
    assert node_state.gates_running() == [], "cleared at the end"
    server, model = run_check._who(collections_mod.recipe_for(collection), False)
    assert node_state.gate_duration(server, model) is not None, "kept for the next estimate"


def test_a_cpu_run_is_gated_without_a_reference_it_would_be_its_own(node, endpoint):
    """A run ON the CPU is the reference's own kind: nothing to hold it to."""
    root, collection, codex = node
    drop_cpu_reference(codex)
    cpu_obj = {**R1_OBJ, "driver": "cpu"}
    cpu_run = digest(canonical_json(cpu_obj))
    endpoint.known[cpu_run] = cpu_obj
    endpoint.run = cpu_run
    body = run_check.validate(root, "gutenberg", codex, collections_mod.recipe_for(collection))
    assert body["run"] == cpu_run and hold_runs.passing(body, codex)


def test_the_gate_holds_the_run_to_the_stored_cpu_reference(node, endpoint):
    """Every gate compares its run's 512 answers with the stored CPU twin's,
    found by the run's weights: below the review line (0.995) on any one, the
    run fails and nothing is written from it."""
    root, collection, codex = node
    _cpu_reference(root, codex, worst_row_to=0.98)
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is False
    (body,) = statements_kept(root)
    assert not hold_runs.passing(body, codex)


def test_a_run_at_the_cpu_reference_passes(node, endpoint):
    root, collection, codex = node
    _cpu_reference(root, codex)
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True


def test_a_write_reads_its_own_statements_and_not_every_collections(node, endpoint, monkeypatch):
    """München, 2026-11-01 (py-spy of wikipedia's embed pool): the per-write
    check listed every collection's state/calibration/ for every document —
    87.6 % of upsert_book. A run this collection holds a statement for is
    looked up in its own directory; the space's other collections are read
    only for a run it holds none for."""
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    recipe = collections_mod.recipe_for(collection)
    wide = {"n": 0}
    real = hold_runs.statements_for_space

    def counting(*a, **k):
        wide["n"] += 1
        return real(*a, **k)
    monkeypatch.setattr(run_check.runs_mod, "statements_for_space", counting)
    for _ in range(20):
        run_check.check_write(collection, recipe, {R1})
    assert wide["n"] == 0, "its own statement answered every write"


# ---- a run's load options, from its own statement (München, 2026-11-12) -----------------

ON_DEMAND = {"Model": "m.gguf", "Options": ["ubatch:512", "context_on_demand"]}


def test_a_write_notes_the_load_options_its_run_states(node, endpoint, monkeypatch):
    """The node's LocalAI lists no load options in `/system`: a model that
    creates its context per request is known from the validated statement of
    the run its answers named, and its next request carries a keep."""
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    body = {"run": R1, "engine": {**R1_OBJ["engine"], "options": ON_DEMAND}}
    monkeypatch.setattr(run_check.runs_mod, "check", lambda *a, **k: None)
    monkeypatch.setattr(run_check.runs_mod, "statements", lambda *a, **k: {R1: body})
    monkeypatch.setattr(run_check, "rechecked", lambda *a: True)
    assert model_load.context_on_demand(DOC_URL, "medcpt-article") is False
    run_check.check_write(collection, recipe, {R1})
    assert model_load.context_on_demand(DOC_URL, "medcpt-article") is True
    assert model_load.context_on_demand(QUERY_URL, "medcpt-query") is False, "the document side only"


def test_a_search_reads_a_run_s_options_once(node, endpoint, monkeypatch):
    """Quarantine only reported (the node today): nothing is withheld, and the
    query side's options are still read from its run's statement — once a run
    in the process, not once a query."""
    from app import copy_state
    root, collection, codex = node
    recipe = collections_mod.recipe_for(collection)
    reads = {"n": 0}

    def space_statements(*a, **k):
        reads["n"] += 1
        return {R1: {"run": R1, "engine": {**R1_OBJ["engine"], "options": ON_DEMAND}}}
    monkeypatch.setattr(copy_state, "enforced", lambda: False)
    monkeypatch.setattr(copy_state, "space_statements", space_statements)
    for _ in range(5):
        run_check.check_query(collection, recipe, {R1})
    assert reads["n"] == 1
    assert model_load.context_on_demand(QUERY_URL, "medcpt-query") is True
    run_check.check_query(collection, recipe, {None})     # an answer that states no run: nothing to read
    assert reads["n"] == 1


# ---- the engine's count, for RAGE to read back (run_check.engine_counts) -----------------------

def test_the_engines_count_is_read_for_the_run_each_model_last_named(monkeypatch):
    """The worker's beat hands RAGE the VeGa wrapper's count of each model's
    run (app/rage/keep.py `observe`; docs/notes/idle-context-brief.md §10):
    by the run the endpoint's answers last named, in one read, and nothing —
    never an error — where there is nothing to read."""
    import httpx
    from types import SimpleNamespace
    run_check.reset_cache()
    monkeypatch.setattr(run_check.config, "VEGA_URL", "http://vega:8090")
    nemo = SimpleNamespace(url="http://localai:8080", query_url=None, model="vega-nemotron-3-embed-1b",
                           query_model=None)
    bge = SimpleNamespace(url="http://localai:8080", query_url=None, model="vega-bge-m3", query_model=None)
    r1, r2, r3 = ("sha256:" + c * 64 for c in "abc")
    asked: list[tuple[str, float]] = []
    rows = [{"run_id": r1, "calls": 40, "told": 40, "created": 7, "created_ms": 392, "on_demand": True},
            {"run_id": r3, "calls": 9, "told": 9, "created": 9, "created_ms": 500, "on_demand": True}]

    def get(url, timeout=None):
        asked.append((url, timeout))
        return httpx.Response(200, json={"buckets": [], "runs": rows}, request=httpx.Request("GET", url))
    assert run_check.engine_counts(get=get) == {} and asked == [], "no run heard yet: nothing is asked"
    run_check.heard(nemo, {r1})
    run_check.heard(bge, {r2})                       # a run VeGa holds no count for
    got = run_check.engine_counts(get=get)
    assert got == {("http://localai:8080", "vega-nemotron-3-embed-1b"): rows[0]}
    assert asked == [("http://vega:8090/vega/keeps", run_check.COUNTS_TIMEOUT_S)], "one read, bounded"

    def down(url, timeout=None):
        raise httpx.ConnectError("refused", request=httpx.Request("GET", url))
    assert run_check.engine_counts(get=down) == {}
    assert run_check.engine_counts(get=lambda url, timeout=None: httpx.Response(
        404, request=httpx.Request("GET", url))) == {}, "a VeGa before the count"
    monkeypatch.setattr(run_check.config, "VEGA_URL", "")
    assert run_check.engine_counts(get=get) == {}
    run_check.reset_cache()


# ---- a context that did not reproduce its canary: the run goes back to the gate ----
#      (operator, 2026-11-11: "Wire the canary failure to the gate before deployment")

def _events(con, level: str) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT message FROM events WHERE stage='run-check' AND level=?", (level,))]


def test_a_context_that_fails_its_canary_sends_the_run_back_to_the_gate(node, endpoint):
    """The engine discarded a context that did not reproduce its canary. The
    request is deferred; the RUN is no longer relied on: nothing is written
    under its kept statement, which is set aside, and the gate runs against
    the run from scratch before work resumes."""
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    assert embeddings.upsert_book(7, "en", chunks(3), collection) == 3
    first = statements_kept(root)[0]

    endpoint.canary_fail = 1
    with pytest.raises(embeddings.EndpointCanaryFailed) as e:
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)
    assert isinstance(e.value, embeddings.EndpointBusy) and worker.transient_failure(e.value), \
        "for the request: a deferral, no document at fault"
    assert "is gated again before anything more is written" in str(e.value)

    # the endpoint answers again — and still nothing is written under the old statement
    with pytest.raises(hold_runs.RunUnvalidated, match="did not reproduce its canary"):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)
    assert stored(collection) == 3 and worker.transient_failure(hold_runs.RunUnvalidated("x", R1))

    posts = endpoint.posts
    assert backend_gate.embed_allowed(con, collection) is True, "gated from scratch, and it passed"
    assert endpoint.posts - posts > 500, "the whole gate, not the sixteen texts of a re-check"
    aside = sorted((hold_runs.directory(root, "gutenberg") / "set-aside").glob("document-*"))
    assert len(aside) == 1, "the statement it had is kept, set aside"
    again = statements_kept(root)
    assert len(again) == 1 and hold_runs.passing(again[0], codex) and again[0] != first
    (error,) = [m for m in _events(con, "error") if "CANARY" in m]
    assert "a context of document run" in error and "did not reproduce its canary" in error
    assert "set aside" in error and "A REPEAT" not in error
    assert any("is gated again; running the gate against it" in m for m in _events(con, "info"))

    assert embeddings.upsert_book(8, "en", chunks(3, book=8), collection) == 3
    assert stored(collection) == 6
    # a pass does not erase it: the verdict says the run's history
    state = json.loads(db.get_control(con, backend_gate.GATE_STATE_KEY))
    assert state["allowed"] is True and "gated again after 1 canary failure(s)" in state["reason"]
    assert len(hold_runs.canary_history(root, "gutenberg", "document", R1)) == 1


def test_a_second_failure_of_the_same_run_is_a_repeat_across_restarts(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    for _ in range(2):
        endpoint.canary_fail = 1
        with pytest.raises(embeddings.EndpointCanaryFailed):
            embeddings.upsert_book(8, "en", chunks(3, book=8), collection)
        assert backend_gate.embed_allowed(con, collection) is True
        run_check.reset_cache()          # a new process: the history is on disk
        backend_gate.reset_cache()
        assert backend_gate.embed_allowed(con, collection) is True
    errors = [m for m in _events(con, "error") if "CANARY" in m]
    assert len(errors) == 2 and "A REPEAT" not in errors[0]
    assert "A REPEAT: time 2 for this run" in errors[1]
    assert len(hold_runs.canary_history(root, "gutenberg", "document", R1)) == 2
    assert hold_runs.canary_history(root, "gutenberg", "document", R2) == []
    state = json.loads(db.get_control(con, backend_gate.GATE_STATE_KEY))
    assert "gated again after 2 canary failure(s)" in state["reason"]


def test_a_run_that_fails_the_gate_it_was_sent_back_to_stays_refused(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    endpoint.canary_fail = 1
    with pytest.raises(embeddings.EndpointCanaryFailed):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)
    endpoint.tag = b"another model"      # and the engine no longer answers as it did
    assert backend_gate.embed_allowed(con, collection) is False
    kept = statements_kept(root)
    assert len(kept) == 1 and hold_runs.passing(kept[0], codex) is False, "its failure is the statement now"
    posts = endpoint.posts
    run_check._verdicts.clear()
    assert backend_gate.embed_allowed(con, collection) is False
    assert endpoint.posts - posts < 100, "a failed run is not gated again and again"
    with pytest.raises((hold_runs.RunUnvalidated, hold_runs.RunRefused)):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)


def test_a_gate_that_could_not_finish_is_asked_again_and_written_once(node, endpoint, monkeypatch):
    """The gate deferred (the encoder away mid-pass): the run stays suspect,
    its history holds ONE entry for the episode, and the next look gates it."""
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    endpoint.canary_fail = 1
    with pytest.raises(embeddings.EndpointCanaryFailed):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)

    def away(*a, **k):
        raise emb.GateDeferred("the encoder went away during the pass")
    real = run_check.validate
    monkeypatch.setattr(run_check, "validate", away)
    assert backend_gate.embed_allowed(con, collection) is False
    assert statements_kept(root) == [] and run_check._suspect(collection) is True
    monkeypatch.setattr(run_check, "validate", real)
    run_check._verdicts.clear()
    assert backend_gate.embed_allowed(con, collection) is True
    assert run_check._suspect(collection) is False
    assert len(hold_runs.canary_history(root, "gutenberg", "document", R1)) == 1, "one episode, once"


def test_the_query_side_s_run_is_sent_back_by_its_own_failures(node, endpoint):
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    recipe = collections_mod.recipe_for(collection)
    run_check.canary_failed(*run_check._who(recipe, True))      # as a query's refusal marks it
    assert run_check._suspect(collection) is False and run_check._suspect(collection, "query") is True
    assert backend_gate.embed_allowed(con, collection) is True
    aside = hold_runs.directory(root, "gutenberg") / "set-aside"
    assert len(list(aside.glob("query-*"))) == 1 and list(aside.glob("document-*")) == []
    assert run_check._suspect(collection, "query") is False
    assert len(statements_kept(root, "query")) == 1


def test_the_beat_sends_back_the_run_of_a_failure_nobody_here_was_refused(node, endpoint, monkeypatch):
    """A person's query goes from the web process: its canary failure is in
    the engine's count (VeGa) and in no exception of the worker's. The beat
    reads the count, and the run goes back to the gate all the same."""
    from app.rage import keep as rage_keep
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    rage_keep.reset()
    who = run_check._who(collections_mod.recipe_for(collection), False)
    count = {"run_id": R1, "on_demand": True, "calls": 40, "told": 40, "created": 9,
             "created_ms": 500, "failed": 0, "canary_failed": 0}
    monkeypatch.setattr(run_check, "engine_counts", lambda: {who: dict(count)})

    def beat():
        monkeypatch.setattr(worker, "_last_keeps_read", 0.0)
        worker._read_engine_counts(con)
    beat()
    assert run_check._suspect(collection) is False
    count.update(calls=41, told=41, failed=1, canary_failed=1)
    beat()
    assert run_check._suspect(collection) is True
    assert [r[0] for r in con.execute(
        "SELECT message FROM events WHERE stage='sched' AND level='error'")][0].startswith("CANARY")
    with pytest.raises(hold_runs.RunUnvalidated, match="did not reproduce its canary"):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)
    assert backend_gate.embed_allowed(con, collection) is True, "gated from scratch"
    assert len(list((hold_runs.directory(root, "gutenberg") / "set-aside").glob("document-*"))) == 1
    assert embeddings.upsert_book(8, "en", chunks(3, book=8), collection) == 3
    rage_keep.reset()


# ---- one discard, one failure (gutenberg on the node, 2026-11-25) -----------
#
# The engine counted ONE discarded context; the run's history was written
# twice in fifteen seconds ("A REPEAT: time 2 for this run (before:
# 2026-11-25T09:40:55Z)"), because the refused request counted it and the
# beat's reading of the engine's count counted it again; and the CANARY error
# was written at every asking of a gate deferred for room — fifty lines.

def test_one_discard_is_one_failure_whoever_saw_it():
    run_check.reset_cache()
    who = ("http://e", "m")
    run_check.canary_failed(*who)                      # the request that was refused
    assert run_check._canary[who] == 1, "counted at once: the run stops being relied on that second"
    run_check.canary_failed(*who, by_engine=1)         # the engine's count, read by the beat: the same one
    assert run_check._canary[who] == 1
    run_check.canary_failed(*who, by_engine=1)         # one no request of this process saw (a reader's query)
    assert run_check._canary[who] == 2
    run_check.canary_failed(*who)
    run_check.canary_failed(*who, by_engine=2)         # the request's, and one more
    assert run_check._canary[who] == 4
    run_check.reset_cache()


def test_a_failure_the_engines_count_never_shows_stops_waiting_and_takes_nothing_later(monkeypatch):
    """Never fewer than happened: a request's failure that the engine's count
    did not show in time must not swallow a LATER discard."""
    run_check.reset_cache()
    who = ("http://e", "m")
    t = [1000.0]
    monkeypatch.setattr(run_check.time, "monotonic", lambda: t[0])
    run_check.canary_failed(*who)
    t[0] += run_check.CANARY_CONFIRM_S + 1
    run_check.canary_failed(*who, by_engine=1)         # a later discard, somebody else's
    assert run_check._canary[who] == 2
    run_check.reset_cache()


def test_the_requests_refusal_and_the_beats_reading_write_the_runs_history_once(node, endpoint, monkeypatch):
    from app import worker
    from app.rage import keep as rage_keep
    root, collection, codex = node
    con = db.connect(collection)
    assert backend_gate.embed_allowed(con, collection) is True
    rage_keep.reset()
    who = run_check._who(collections_mod.recipe_for(collection), False)
    count = {"run_id": R1, "on_demand": True, "calls": 40, "told": 40, "created": 9,
             "created_ms": 500, "failed": 0, "canary_failed": 0}
    monkeypatch.setattr(run_check, "engine_counts", lambda: {who: dict(count)})

    def beat():
        monkeypatch.setattr(worker, "_last_keeps_read", 0.0)
        worker._read_engine_counts(con)
    beat()
    endpoint.canary_fail = 1
    with pytest.raises(embeddings.EndpointCanaryFailed):
        embeddings.upsert_book(8, "en", chunks(3, book=8), collection)       # the request counts it
    assert backend_gate.embed_allowed(con, collection) is True               # gated from scratch, passes
    count.update(calls=41, told=41, failed=1, canary_failed=1)
    beat()                                                                   # the engine's count shows the same one
    assert run_check._suspect(collection) is False, "the same discard made the run suspect again after its gate"
    assert backend_gate.embed_allowed(con, collection) is True
    assert len(hold_runs.canary_history(root, "gutenberg", "document", R1)) == 1
    errors = [m for m in _events(con, "error") if "did not reproduce its canary" in m and "A REPEAT" in m]
    assert errors == [], errors
    rage_keep.reset()


def test_a_gate_asked_again_says_the_canary_once(node):
    root, collection, codex = node
    run_check.reset_cache()
    run_check.canary_failed(*run_check._who(collections_mod.recipe_for(collection), False))
    said: list[str] = []
    for _ in range(5):                                  # the gate deferred for room, asked every few seconds
        run_check._send_back(collection, R1, "document", said.append)
    assert len(said) == 1 and said[0].startswith("CANARY") and "A REPEAT" not in said[0], said
    assert len(hold_runs.canary_history(root, "gutenberg", "document", R1)) == 1
    run_check.reset_cache()


def test_the_keeps_canary_line_says_how_many_were_discarded():
    from app.rage import keep as rage_keep
    line = ("CANARY — the engine of vega-qwen3-embedding-4b at http://l:8080 discarded 2 context(s) that did "
            "not reproduce its canary (2 since this worker started, 53 created and used): each request")
    assert rage_keep.discarded_in(line) == 2
    assert rage_keep.discarded_in("the keep of m was raised to 90 s") == 0


def test_each_silent_refusal_names_why_for_the_callers_thread(node, endpoint):
    """2026-12-04, live: after a restart every producer slept at "no work"
    nine minutes, the card at 6 W, and none of `embed_allowed`'s silent
    refusals said which held them. Each now names itself (`why_not`), for
    the caller's thread only; a True leaves no reason behind."""
    import threading
    root, collection, codex = node
    con = db.connect(collection)
    where = run_check._where(collection)
    # another holds the model: no look of this process holds it
    lock = run_check._looking.setdefault(run_check._flight(collection), threading.Lock())
    assert lock.acquire(blocking=False)
    try:
        assert run_check.embed_allowed(con, collection) is False
        assert run_check.why_not().startswith(f"model {run_check._flight(collection)} is being looked at by a gate outside")
        seen: list = []
        t = threading.Thread(target=lambda: seen.append(run_check.why_not()))
        t.start()
        t.join()
        assert seen == [None], "a reason belongs to the thread that was refused"
        # ...and a look of this collection running names its start
        look = run_check._Look(where, collection)
        run_check._in_flight[where] = look
        try:
            assert run_check.embed_allowed(con, collection) is False
            assert run_check.why_not().startswith("a look of this collection runs since ")
        finally:
            run_check._in_flight.pop(where, None)
    finally:
        lock.release()
    # retired
    run_check._retired.add(where)
    try:
        assert run_check.embed_allowed(con, collection) is False
        assert run_check.why_not() == "retired (paused, forgotten or renamed) and not taken again"
    finally:
        run_check._retired.discard(where)
    # validated: no reason left behind
    assert run_check.embed_allowed(con, collection) is True
    assert run_check.why_not() is None
    # a cached refusal names its verdict
    endpoint.run = None
    run_check.reset_cache()
    assert run_check.embed_allowed(con, collection) is False
    reason = run_check.why_not()
    assert reason and (reason.startswith("its run's verdict: ") or "look" in reason), reason


@pytest.mark.parametrize("exc, said, level", [
    (embeddings.EndpointBusy("embed server HTTP 500: VeGa: its tokens could not be counted at load", 500),
     "embedding waits for its encoder: the encoder could not be asked: EndpointBusy", "info"),
    (httpx.ConnectError("connection refused"),
     "embedding waits for its encoder: the encoder could not be asked: ConnectError", "info"),
    (embeddings.EndpointMisconfigured("embed server HTTP 404: model not found", 404),
     "embedding PAUSED: the encoder could not be asked: EndpointMisconfigured", "error"),
])
def test_an_encoder_that_could_not_be_asked_is_a_wait_not_a_pause(node, endpoint, monkeypatch, exc, said, level):
    """2026-12-04, live: "embedding PAUSED: the encoder could not be asked:
    EndpointBusy …" at error on every Nemotron collection, read as a verdict
    that needed a restart, while it was retried every FAIL_TTL_S. Busy,
    timed out or unreachable is a wait, said at info; a wrong endpoint stays
    PAUSED, as the worker's own endpoint pause says it."""
    root, collection, codex = node
    con = db.connect(collection)

    def away(*a, **k):
        raise exc
    monkeypatch.setattr(run_check, "answering_run", away)
    assert run_check.embed_allowed(con, collection) is False
    rows = con.execute("SELECT level, message FROM events WHERE stage='run-check' "
                       "AND message LIKE '%could not be asked%'").fetchall()
    assert [(r[0], r[1].split("] ", 1)[1][:len(said)]) for r in rows] == [(level, said)], rows


# ---- a paused collection is still searched (München, 2026-12-09) -------------------------

def test_a_paused_collection_s_kept_statement_is_re_checked_read_only(node, endpoint):
    """wikidata, paused for its update --retry, kept its vector leg withheld:
    the start's settle skipped paused collections. A paused collection is
    still searched; its kept statements are re-checked, read only."""
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    run_check.reset_cache()                     # a new process
    before = sorted(p.name for p in hold_runs.directory(root, "gutenberg").rglob("*"))
    assert run_check.recheck_paused(collection)["document"] == R1
    body = statements_kept(root)[0]
    assert run_check.rechecked(codex, "document", R1, body), "marked: the web relies on it"
    assert sorted(p.name for p in hold_runs.directory(root, "gutenberg").rglob("*")) == before, \
        "nothing written"


def test_a_paused_collection_s_statement_that_does_not_hold_is_left_where_it_is(node, endpoint):
    root, collection, codex = node
    assert backend_gate.embed_allowed(db.connect(collection), collection) is True
    run_check.reset_cache()
    endpoint.tag = b"another model"
    embedded = endpoint.texts
    verdict = run_check.recheck_paused(collection)
    assert verdict["document"] == R1
    assert not run_check.rechecked(codex, "document", R1, statements_kept(root)[0])
    assert endpoint.texts > embedded
    assert not run_check.paused_verdict_due(collection, verdict), \
        "a verdict that did not hold is not asked again while the same run is heard"
    assert not (hold_runs.directory(root, "gutenberg") / "set-aside").exists(), \
        "a paused collection's statement is not set aside, nor its run gated"
    kept = statements_kept(root)
    assert len(kept) == 1 and hold_runs.passing(kept[0], codex) is True


def test_the_gate_reads_the_lanes_the_worker_runs(monkeypatch):
    """The worker keeps max(EMBED_PLUGIN_SLOTS, concurrency) documents in
    flight (`embeddings.lanes`); the gate measures and records the same — a
    recipe of concurrency 1 on a node of two slots contributes two at once
    (2026-12-19: gutenberg's gate checked one while its worker ran two)."""
    from types import SimpleNamespace
    monkeypatch.setattr(config, "EMBED_PLUGIN_SLOTS", 2)
    monkeypatch.setattr(config, "EMBED_BATCH", 1)
    monkeypatch.setattr(config, "EMBED_CONCURRENCY", 1)
    recipe = SimpleNamespace(concurrency=1, batch=0)
    assert embeddings.lanes(recipe) == 2
    assert run_check.batched(recipe) is True
    assert run_check.contributing(recipe)["lanes"] == 2
    assert embeddings.lanes(SimpleNamespace(concurrency=4, batch=0)) == 4
    monkeypatch.setattr(config, "EMBED_PLUGIN_SLOTS", 1)
    assert run_check.batched(recipe) is False and run_check.contributing(recipe) is None
