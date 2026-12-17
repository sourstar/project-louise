"""Dense layer — embeddings via Ollama, vectors in LanceDB.

The container never touches the GPU itself: all model work goes through the
Ollama HTTP API at EMBED_URL (optionally a dedicated instance with parallel
slots). EMBED_CONCURRENCY sub-batches are kept in flight to saturate those
slots; order is preserved. Vectors are stored float16 when EMBED_DTYPE=f16
(half the disk, no practical retrieval-quality cost).
"""
import contextvars
import hashlib
import logging
import math
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import httpx
import lancedb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from . import collections as collections_mod
from . import config, httpc, model_load, vector_parts
from .rage import dispatch
from .rage import keep as rage_keep
from . import layers as layers_mod
from .hold import runs as hold_runs
from .vega import client as vclient
from .vega import tag as vtag

TABLE = "chunks"
#: How every vector table is CREATED (Lance's own feature, lancedb's storage
#: option; "do not reinvent the wheel"): STABLE ROW IDS. Without them a
#: compaction that moves indexed rows — after any delete, and every write is
#: delete-then-insert (invariant 2) — re-maps the whole vector index and the
#: book_id index into NEW files: wikipedia's twins repair (2026-10-30) left
#: eight full IVF_PQ generations, 142 GiB, written in four hours (München,
#: docs/notes/scheduling-log.md). With them the index stays where it is and a
#: deleted row is masked (measured 2026-10-31, pylance 9.0.1: one index
#: directory before and after a compaction of deleted rows, the search
#: excluding them; tests/test_lance_stable_row_ids.py). A table created
#: before keeps re-mapping until it is rewritten (the validity-columns
#: rebuild below creates its new table with this option).
NEW_TABLE_STORAGE = {"new_table_enable_stable_row_ids": "true"}
_SAFE_LANG = re.compile(r"[A-Za-z0-9_-]{1,16}")
_dbs: dict[str, "lancedb.DBConnection"] = {}

#: THE VECTOR STORE'S CACHES, BY ROLE (config.WORKER_LANCE_CACHE_BYTES,
#: SEARCH_LANCE_CACHE_BYTES; LANCE_INDEX_CACHE_BYTES / LANCE_METADATA_CACHE_BYTES
#: replace the role's figures when set). Lance's own `Session` — index and
#: metadata caches, byte-bounded — is the library's way to bound them
#: ("Sessions … can also be re-used across multiple connections to share the
#: same cache state"). A connection opened without one got a Session of its
#: own at Lance's defaults, 6 GiB of index and 1 GiB of metadata, and the
#: metadata cache holds a manifest per version opened, so it grew with every
#: write (2026-11-08: the worker at ~16.8 GB anon RSS, OOM-killed every 3–6
#: min; through this module's own write path, 380 → 1,665 MB over 1,500
#: batches on three tables, flat with the bound — docs/notes/STATUS.md).
#:   - the WORKER (`use_worker_caches`, called at its start): ONE Session for
#:     every connection of the process;
#:   - the WEB (`use_web_caches`, at its start; operator, 2026-11-22: the web
#:     "should be less than 1GB"): ONE Session too, at its own smaller budget;
#:   - any other process (a command's search): a Session PER CONNECTION, as
#:     before, at the library's index cache, its metadata cache bounded (a
#:     reader grows by the versions it opens: 544 MiB after 1,200).
_session: "lancedb.Session | None" = None
_session_budget = 0                  # the bytes `_session` was made with, both caches
_session_lock = threading.Lock()
#: the role whose budget this process's ONE Session takes ("worker", "web"),
#: or None: a Session per connection
_shared: str | None = None


def use_worker_caches() -> None:
    """This process is the worker: its connections share ONE bounded Session.
    Called by `worker.run_forever` before any vector table is opened."""
    global _shared
    _shared = "worker"


def use_web_caches() -> None:
    """This process is the web: its connections share ONE Session at the
    web's budget (`config.WEB_LANCE_CACHE_BYTES`). Called at the web's start,
    before any vector table is opened. München, 2026-11-22, the live image,
    8 collections x 3 queries warm, with MALLOC_ARENA_MAX=2: 983 MiB anon with
    a Session per connection, 559 MiB with one shared, the same speed."""
    global _shared
    _shared = "web"


def _shared_budget() -> tuple[int, int]:
    return config.WEB_LANCE_CACHE_BYTES if _shared == "web" else config.WORKER_LANCE_CACHE_BYTES


def _budget(role: tuple[int, int]) -> tuple[int, int]:
    index, metadata = role
    return (int(config.LANCE_INDEX_CACHE_BYTES or index),
            int(config.LANCE_METADATA_CACHE_BYTES or metadata))


def lance_session() -> "lancedb.Session":
    """The Session a new connection takes: the process's one (the worker's,
    the web's), made on first use; elsewhere a new one each call (one per
    connection)."""
    global _session, _session_budget
    if _shared is None:
        index, metadata = _budget(config.SEARCH_LANCE_CACHE_BYTES)
        return lancedb.Session(index_cache_size_bytes=index, metadata_cache_size_bytes=metadata)
    with _session_lock:
        if _session is None:
            index, metadata = _budget(_shared_budget())
            _session = lancedb.Session(index_cache_size_bytes=index, metadata_cache_size_bytes=metadata)
            _session_budget = index + metadata
        return _session


def lance_cache_stats() -> dict | None:
    """What the process's one Session holds (the worker's, the web's) —
    `{"bytes", "items", "budget"}` — or None before any connection made it,
    or with a Session per connection. For a periodic reporter."""
    with _session_lock:
        s, budget = _session, _session_budget
    if s is None:
        return None
    return {"bytes": int(s.size_bytes), "items": int(s.approx_num_items), "budget": budget}


def _conn(collection=None):
    if collection is None:
        collection = collections_mod.default_collection()
    # Keyed on the physical path, not collection.name — see fts.py's
    # get_index() for why a name-keyed cache is unsafe.
    key = str(collection.lance_dir)
    if key not in _dbs:
        _dbs[key] = lancedb.connect(str(collection.lance_dir), session=lance_session())
    return _dbs[key]

def forget(collection) -> None:
    """Drop the LanceDB connection on this collection's vector store — for a
    collection that left the node (fts.forget, 2026-10-13) — and on each of
    its parts when it is split (app/vector_parts.py)."""
    root = str(collection.lance_dir)
    _dbs.pop(root, None)
    for key in [k for k in _dbs if k.startswith(root + os.sep)]:
        _dbs.pop(key, None)
    vector_parts.forget(collection)


def _coll(collection):
    return collections_mod.default_collection() if collection is None else collection


def _holds(part, books) -> set[int]:
    """`vector_parts.route`'s probe: the books of `books` this part holds."""
    return books_with_vectors(books, part)


def table_of_book(collection, book_id: int):
    """The LanceDB table holding (or that would hold) one document's rows:
    the single table, or its part's; None while that table does not exist.
    For tools that read a document's rows by hand."""
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        routed = vector_parts.route(collection, [book_id], probe=_holds)
        if not routed:
            return None
        collection = vector_parts.view(collection, next(iter(routed)))
    return _committed_table(_conn(collection))


def _check_part_rows(collection, value: str, rows) -> None:
    """Under a `lang` table key, the part IS the language: a search narrowed
    by it reads the part without a row filter, so a row whose `lang` says
    otherwise would answer for the wrong language. Refused, never moved."""
    if vector_parts.key_of(collection) != "lang":
        return
    bad = sorted({str(r.get("lang")) for r in rows if r.get("lang") and r.get("lang") != value})
    if bad:
        raise vector_parts.Unrouted(f"{collection.name}: rows of language {bad} routed to the part "
                                    f"lang={value} — the document's slice and its language disagree")


def _part_for_write(collection, book_id: int, lang: str | None = None):
    """The part one document's vectors are written to (Unrouted when the
    router cannot name it: a write is never guessed)."""
    (value,) = vector_parts.route(collection, [book_id])
    _check_part_rows(collection, value, [{"lang": lang}])
    return vector_parts.view(collection, value)

#: docs/09-formats.md §9.12: the run an endpoint states with every answer (an
#: `api = "vega"` encoder's receipts name it instead, `_request_vouched`)
RUN_HEADER = "Louise-Run"


def _note_run(response, runs: set | None) -> None:
    """Remember which run gave this answer (03 §3.3): the header's value, or
    None for an answer that stated none. The caller checks the set BEFORE it
    writes what the answers carried (app/hold/runs.py)."""
    if runs is not None:
        headers = getattr(response, "headers", None) or {}
        runs.add(headers.get(RUN_HEADER) or None)


class RunsMixed(hold_runs.RunRefused):
    """More than one run is named for ONE input's kept answer. Every input is
    answered by exactly one request, so this is a defect of this module, never
    of an engine: nothing is written (the run column would be a guess), and it
    surfaces as a refused run does — the document deferred untouched, the
    collection's embedding paused with this reason."""


class RunsOf(set):
    """The runs a call's answers named AND which input each answered: what the
    vector table's `run` column records (09 §9.6, amended 2026-12-17; operator:
    "Build the run column with the full run id"). The set itself is the union
    every check reads (`run_check.check_write`, `gate_answers.record`): the run
    of an attempt whose answer was not kept — a NaN asked again — stays in it,
    held to the check as before. `of[i]` holds the run of the answer kept for
    input i: one, by construction (`run_of`).

    A request's header names one run for its whole batch (`add`); VeGa's
    receipts name one per input (`each`); a call that splits its inputs gives
    each part its own `RunsOf` (`_part_runs`) and places it back where the part
    came from (`_placed`) — only once the part's answer is kept."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.of: list[set] = [set() for _ in range(n)]

    def add(self, run) -> None:
        super().add(run)
        for got in self.of:
            got.add(run)

    def update(self, *others) -> None:
        runs = set().union(*others)
        super().update(runs)
        for got in self.of:
            got.update(runs)

    def __ior__(self, other):
        self.update(other)
        return self

    def each(self, per_input) -> None:
        """One run per input, in order (VeGa's receipts)."""
        per_input = list(per_input)
        if len(per_input) != len(self.of):
            raise RunsMixed(f"{len(per_input)} runs named for {len(self.of)} inputs")
        super().update(per_input)
        for got, run in zip(self.of, per_input):
            got.add(run)

    def seen(self, other) -> None:
        """Runs whose answers were NOT kept: the union only."""
        super().update(other)

    def place(self, at, sub) -> None:
        """A part's answers, kept: its inputs are ours at `at` (an offset, or
        the positions in order)."""
        super().update(sub)
        parts = getattr(sub, "of", None)
        if parts is None:
            raise RunsMixed("a part's runs were kept without saying which input each answered")
        where = range(at, at + len(parts)) if isinstance(at, int) else list(at)
        if len(where) != len(parts) or (where and max(where) >= len(self.of)):
            raise RunsMixed(f"{len(parts)} inputs placed at {len(where)} of {len(self.of)}")
        for k, got in zip(where, parts):
            self.of[k] |= got

    def put(self, i: int, union, own) -> None:
        """Input i's own run(s) `own`, from a request whose runs were `union`."""
        super().update(union)
        self.of[i] |= set(own)

    def run_of(self, i: int) -> str | None:
        """The run of input i's vector: None where its answer named none (an
        endpoint that states no run, a node not by run)."""
        got = self.of[i]
        if len(got) > 1:
            raise RunsMixed(f"input {i}: {len(got)} runs named for one answer "
                            f"({', '.join(sorted(str(r) for r in got))})")
        return next(iter(got), None)


def _part_runs(runs: set | None, n: int) -> set | None:
    """The runs a part of `n` inputs collects into: its own `RunsOf` where the
    caller keeps them per input, the caller's own set (or None) otherwise."""
    return RunsOf(n) if isinstance(runs, RunsOf) else runs


def _placed(runs: set | None, at, part: set | None) -> None:
    """A part's kept answers back into the caller's runs (`RunsOf.place`)."""
    if runs is None or part is None or part is runs:
        return
    if isinstance(runs, RunsOf):
        runs.place(at, part)
    else:
        runs.update(part)


def _seen(runs: set | None, part: set | None) -> None:
    """A part whose answers were NOT kept: its runs held to the check only."""
    if runs is None or part is None or part is runs:
        return
    if isinstance(runs, RunsOf):
        runs.seen(part)
    else:
        runs.update(part)


class Answered(list):
    """Vectors as a hold pass's `embed` callable returns them, carrying the
    run of each (`runs[i]`, the run column's value; None where unknown)."""

    def __init__(self, vectors, runs) -> None:
        super().__init__(vectors)
        self.runs: list[str | None] = list(runs)


def with_runs(vectors, runs: "RunsOf") -> "Answered":
    """`vectors` with the run of each, from the `RunsOf` they were asked with."""
    return Answered(vectors, [runs.run_of(i) for i in range(len(vectors))])


#: One encoder input: a text, or a tokenizer text pair (09 §9.3's `pair`
#: form, amended 2026-10-08 — docs/notes/input-forms.md).
Item = str | tuple[str, str]


class InputFormError(ValueError):
    """A chunk cannot be fed in its layer's form: a pair layer's chunk that
    carries no `fields`, or a pair asked of an endpoint whose API has no way
    to say one. Refused, never flattened into a string — the same weights fed
    another form are another function (02 §2.4)."""


#: `api = "vega"` in a collection's `[encoder]` (docs/notes/vega.md): an
#: OpenAI-style embeddings endpoint — LocalAI's — whose model is a `vega-`
#: one, every answer vouched for by receipts read from VEGA_URL. Declared,
#: never guessed from a model's name.
VEGA = "vega"
#: a space's cut that sends a VeGa encoder whole inputs with `ctx` as the
#: window (`EmbedRecipe.cut`); every other cut is the platform's characters
TOKEN_CUT = "tokens"
#: The APIs whose body can say a text pair: `input_pairs` (openai), the
#: tagged pair (vega).
PAIR_APIS = ("openai", VEGA)
#: The bound on one receipts read. VeGa answers from memory.
RECEIPTS_TIMEOUT_S = 10.0


class ReceiptDeferred(vclient.Deferral, ConnectionError):
    """VeGa cannot vouch for an answer YET: VEGA_URL unset, VeGa unreachable,
    a receipt missing, or the wrapper saying it could not deliver one. A
    DEFERRAL, never an error on a document — and a ConnectionError, so every
    path that reads an unreachable encoder as "not now"
    (`worker.endpoint_unavailable`, a search falling back to its text leg)
    reads this one the same way."""


class ReceiptRefused(vclient.Refusal, hold_runs.RunRefused):
    """An answer that is not what a run produced for what was sent — an input
    or a vector changed on the way, a receipt that does not fit, a body that
    is not an embeddings list. Nothing from it is written (03 §3.3), and it
    surfaces as the run check's refusal does: the worker defers the document
    untouched and its next look at the endpoint pauses the collection's
    embedding with the reason; a search withholds its vector leg and says
    why."""


class EndpointDeferred(ConnectionError, RuntimeError):
    """The encoder ENDPOINT answered in a way that says nothing about the
    input: the batch is not taken, and nothing is wrong with its documents.
    A ConnectionError, so every path that reads an unreachable encoder as
    "not now" (`worker.endpoint_unavailable`, a search's dense leg) reads
    this one the same way; still a RuntimeError, as the client's HTTP
    failures always were, for a caller that only reports them. Never an
    error on a document, which would take
    it out of every selection (CLAUDE.md: deferral is not failure). Seen on
    the node 2026-10-09: gutenberg's `url` named `…/v1/embeddings`, the
    client appended it again, LocalAI answered 404 to every request, and
    4,295 documents were errored for the endpoint's fault."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class EndpointBusy(EndpointDeferred):
    """408, 429, a 5xx that is not one of the input's own refusals
    (`_over_budget`, `_numeric_failure`): the endpoint heals by waiting —
    loading its weights, overloaded, a proxy that lost it."""


#: What VeGa's wrapper answers a load it states no run for (vega_wrapper
#: `_refuse_load`: "VeGa: no run can be stated: <why>"), carried to us in the
#: runner's error. It does not heal by waiting: the run is refused until the
#: model's tree or YAML changes (CLAUDE.md invariant 12).
VEGA_NO_RUN = model_load.VEGA_NO_RUN


class EndpointRunRefused(EndpointBusy):
    """The model platform refused to state a run for this model (VeGa's
    `VEGA_NO_RUN`). For the worker it stays a deferral like any busy answer —
    no document is touched, and the stage asks again — but a command run by
    hand or under `deploy/supervise-pass.sh` exits 2, refused: nothing it can
    retry will change it (München, 2026-11-02: pubmed's CPU twin on an
    unmeasured OpenVINO tree, retried every minute). Behind LocalAI's later
    "load is in cooldown" 503 the reason is hidden; it shows again on the
    next load the runner attempts, and is recognised then."""


class EndpointNoRoom(EndpointBusy):
    """The card has no room now (503 `no_room_on_device`, `httpc.no_room`):
    a deferral like any busy answer for a document; a QUESTION's query
    vector makes room once and asks again (`embed_query`)."""


class EndpointTimedOut(EndpointBusy):
    """The encoder took the request and did not answer within its bound (a
    read or write timeout). The ENDPOINT's state by default — seen on the node
    2026-10-09: a LocalAI backend came back hung after a crash, and three
    gutenberg documents were errored for it. A deferral like any busy answer;
    the worker holds the endpoint as busy, and blames a document only when it
    alone keeps timing out while the endpoint answers others
    (app/encoder_timeouts.py). A search withholds its vector leg and says why."""


#: the encoder-use row is rewritten at most this often per (server, model)
#: in this process: a search's query embed and a worker's batches are
#: seconds apart, and the sweep reads it once a minute
_TOUCH_EVERY_S = 5.0
_touched: dict[tuple[str, str], float] = {}
_touched_lock = threading.Lock()


def _touch(recipe: "collections_mod.EmbedRecipe") -> None:
    """The model just answered: say so in the node's store (node_state
    `encoder_use`), so the worker's sweep of idle embedders — in another
    process — knows what is in use. Best effort, never raises, never
    creates the store (a node with none has no sweep to inform)."""
    model = getattr(recipe, "model", None)
    if not model:
        return
    from . import model_load, model_use, node_state, query_trace
    if not model_use.counts():
        return              # a check's, a gate's, a calibration's: no use (app/model_use.py)
    query_trace.answered(recipe.url, model)         # an admin's question, traced
    try:
        key = (model_load.server_of(recipe.url), model)
        now = time.time()
        with _touched_lock:
            last = _touched.get(key, 0.0)
            if now - last < _TOUCH_EVERY_S:
                return
            _touched[key] = now
        if not node_state.path().is_file():
            return
        node_state.touch_encoder(key[0], key[1], now=now)
    except Exception:   # noqa: BLE001 — bookkeeping for the sweep, not the embed
        pass


def reload_model(recipe: "collections_mod.EmbedRecipe", *, query: bool = False,
                 timeout: float = 120.0) -> None:
    """Asks the model runner to stop the model, so its next request loads it
    afresh: LocalAI's `POST /backend/shutdown` (the multi-load gate,
    docs/notes/near-exact-runs.md §3). The caller waits for the load."""
    base = (recipe.query_url or recipe.url) if query else recipe.url
    model = (recipe.query_model or recipe.model) if query else recipe.model
    r = httpc.post(f"{base.rstrip('/')}/backend/shutdown", json={"model": model},
                   timeout=timeout)
    # 404: the runner holds no load of it (measured on the node 2026-11-12,
    # the gate twin unloaded meanwhile) — stopped already, and its next
    # request loads it afresh, which is all this call is for
    if r.status_code >= 400 and r.status_code != 404:
        raise RuntimeError(f"{base}: the model runner refused to stop {model}: "
                           f"HTTP {r.status_code}")
    # Louise's own stop, said where every process reads it (app/own_unloads.py):
    # a gate's reload of a shared load is not a reclaimer's eviction to the
    # keeper, nor a failed return to another gate's park cycles
    model_load._note_own(model_load.server_of(base), model, "stopped for a gate's fresh load")


def _post(recipe: "collections_mod.EmbedRecipe", url: str, *, timeout: float, **kw):
    """One request to the encoder; a timeout reading or sending it is
    `EndpointTimedOut`, never a bare httpx error a caller could put on a
    document. (A connect timeout already reads as the endpoint's.) An
    answer, whatever its status, marks the model used (`_touch`)."""
    try:
        response = httpc.post(url, timeout=timeout, **kw)
    except (httpx.ReadTimeout, httpx.WriteTimeout) as e:
        raise EndpointTimedOut(
            f"the encoder at {recipe.url} did not answer within {timeout:.0f} s "
            f"({type(e).__name__}) — held as busy; the batch is deferred and its "
            f"documents are untouched") from e
    _touch(recipe)
    return response


class EndpointMisconfigured(EndpointDeferred):
    """404, 405, 401, 403 — and any other answer that is neither the input's
    nor a busy server's (a redirect, a 200 whose body is not an embeddings
    list): the endpoint is the WRONG one, or refuses us, and waiting does not
    heal it. The worker pauses the collection's embedding with this as its
    reason until the collection's `[encoder]` changes or the endpoint answers
    again (`worker._pause_embedding`); a search withholds its vector leg and
    says why."""


#: how the engine words the refusal of a request whose newly created context
#: did not reproduce its canary (the staged P11, docs/notes/idle-context-brief.md
#: §10 "The canary"), as it arrives through LocalAI: `rpc error: code =
#: Internal desc = context canary failed: …`
CANARY_FAILED = "context canary failed"


class EndpointCanaryFailed(EndpointBusy):
    """The engine created a context for this request, the context did not
    give the output the load's context gave for the same input, and it was
    discarded. For the request, a busy endpoint: deferred, asked again, no
    document at fault. For the RUN, the engine's own word that it does not
    reproduce itself on a new context (invariant 12): it goes back to the
    gate before anything more is written by it (run_check.canary_failed;
    operator, 2026-11-11: "Wire the canary failure to the gate")."""


class InputRefused(RuntimeError):
    """400, 413, 422 for ONE input, after the batch was split down to it and
    an over-long one cut to the floor: the input's own fault, recorded on its
    document as it always was."""


#: Statuses that can be about the INPUT. Everything else is the endpoint's.
INPUT_STATUS = frozenset({400, 413, 422})
#: Statuses that heal by waiting (and every 5xx, `_endpoint_error`).
BUSY_STATUS = frozenset({408, 429})


#: llama.cpp's server when it cannot encode an image on a crowded card (München,
#: 2026-12-17: the figures load beside a resident 18.6 GB chat model, card 28.8/34.2 GB,
#: HTTP 500 "failed to process mtmd chunk"; the same image passed on a freed card).
#: The card's memory refused under another name: room is made as for `no_room_on_device`
MTMD_FAILED = "failed to process mtmd chunk"


def _endpoint_error(recipe: "collections_mod.EmbedRecipe", response) -> EndpointDeferred:
    status = response.status_code
    body = getattr(response, "text", "") or ""
    detail = body[:200].replace("\n", " ")
    if status >= 500 and VEGA_NO_RUN in body:
        at = body.index(VEGA_NO_RUN)
        return EndpointRunRefused(
            f"{body[at:at + 400].strip()} — the model platform behind {recipe.url} refuses "
            f"to state a run for this model; nothing is written, and waiting does not change "
            f"it: the model's tree or YAML must (CLAUDE.md invariant 12)", status)
    if status >= 500 and CANARY_FAILED in body:
        from . import run_check                  # it imports this module
        run_check.canary_failed(recipe.url, recipe.model)
        at = body.index(CANARY_FAILED)
        return EndpointCanaryFailed(
            f"embed server HTTP {status}: {body[at:at + 200].strip()} — the engine behind "
            f"{recipe.url} discarded a context that did not reproduce its canary; the batch "
            f"is deferred, its documents untouched, and the run is gated again before "
            f"anything more is written by it", status)
    if status >= 500 and MTMD_FAILED in body:
        return EndpointNoRoom(
            f"embed server HTTP {status}: {detail} — the card behind {recipe.url} could not "
            f"encode an image (its memory, on a crowded card); the batch is deferred, its "
            f"figures untouched", status)
    if httpc.no_room(response) is not None:
        return EndpointNoRoom(
            f"embed server HTTP {status}: {detail} — the card behind {recipe.url} has no room "
            f"now; the batch is deferred, its documents untouched", status)
    if status in BUSY_STATUS or status >= 500:
        return EndpointBusy(
            f"embed server HTTP {status}: {detail} — the endpoint {recipe.url} is "
            f"busy or failing; the batch is deferred, its documents untouched", status)
    return EndpointMisconfigured(
        f"embed server HTTP {status}: {detail} — the endpoint {recipe.url} is wrong "
        f"or refuses us (its `url` is the SERVER: the client appends "
        f"{'/api/embed' if recipe.api == 'ollama' else '/v1/embeddings'}); "
        f"nothing is written and no document is at fault", status)


def _parsed(response, recipe: "collections_mod.EmbedRecipe", read):
    """The answer's vectors, or `EndpointMisconfigured` when a 2xx body is
    not an embeddings response — a web page, another API's JSON: the URL
    names something that is not an encoder."""
    try:
        return read(response)
    except (ValueError, KeyError, TypeError, IndexError) as e:
        detail = (getattr(response, "text", "") or "")[:200].replace("\n", " ")
        raise EndpointMisconfigured(
            f"{recipe.url} answered HTTP {getattr(response, 'status_code', '?')} with a "
            f"body that is not an embeddings response ({type(e).__name__}: {detail}); "
            f"nothing is written and no document is at fault") from e


def _request_vectors(batch: list[Item], timeout: float,
                     recipe: "collections_mod.EmbedRecipe",
                     runs: set | None = None) -> list[list[float]]:
    """One request to the encoder — or, inside a gate of a run another
    space's gate already measured exact, that run's kept answer to the same
    request (THE GATE IS PER EMBEDDER, app/hold/gate_answers.py): what an
    exact run answered is what it answers again, so the card is not asked
    twice for one embedder. Every answer a gate gets is kept for the next."""
    from .hold import gate_answers
    if isinstance(runs, RunsOf) and len(runs.of) != len(batch):
        # every request is handed the runs of ITS inputs (`_part_runs`): a
        # mismatch is a path of this module that forgot to, never an engine's
        raise RunsMixed(f"a request of {len(batch)} inputs was handed the runs of "
                        f"{len(runs.of)}")
    s = gate_answers.current()
    if s is None:
        return _request_sent(batch, timeout, recipe, runs)
    window = (recipe.ctx or None) if (recipe.api == VEGA and recipe.cut == TOKEN_CUT) else None
    got = s.lookup(batch, api=recipe.api, window=window, model=recipe.model or "")
    if got is not None:
        if runs is not None:
            runs.add(s.run_id)
        return got
    mine = RunsOf(len(batch))
    vecs = _request_sent(batch, timeout, recipe, mine)
    _placed(runs, 0, mine)
    s.record(batch, vecs, mine, api=recipe.api, window=window, model=recipe.model or "")
    return vecs


def _request_sent(batch: list[Item], timeout: float,
                  recipe: "collections_mod.EmbedRecipe",
                  runs: set | None = None) -> list[list[float]]:
    # Every request passes its server's gate (app/rage/dispatch.py): at most the
    # server's concurrency at a time, the highest level first. The wait is
    # bounded by this request's own timeout.
    g = dispatch.gate(recipe.url, recipe.concurrency)
    # when this request could have gone: what stands between here and the send
    # — standing aside, a load, the gate — is not the stream's own rhythm, and
    # an expiry it causes does not move the stream's keep (app/rage/keep.py)
    ready = time.monotonic()
    # the caller's level, for the model container's clock (09 §9.12): CORPUS
    # from the worker, QUERY from a search — whatever this thread works as
    level = dispatch.level_headers()
    # corpus work stands aside on the whole card while a person's query runs
    # (app/rage/dispatch.py, operator 2026-10-25) — its warm, which may LOAD a
    # model beside the query's, included; the gate checks again at admission
    dispatch.stand_aside(recipe.url, timeout)
    # the model's LOAD is not this request's: warmed first, under its own
    # bound, when the runner says it is not loaded (app/model_load.py)
    _warm_first(batch, recipe, level)
    if recipe.api == VEGA:
        return _request_vouched(batch, timeout, recipe, runs, g, level, ready)
    with g.admit(timeout=timeout):
        if recipe.api == "openai":
            # a model loaded with `context_on_demand` is told how long to keep
            # its context after this answer (app/rage/keep.py); any other is
            # sent nothing more than before
            with rage_keep.request(recipe.url, recipe.model, ready) as kept:
                r = _post(recipe, f"{recipe.url}/v1/embeddings",
                          json={**_body(recipe, batch), **kept.body},
                          timeout=timeout, headers=level)
                httpc.raise_for_status(r)
            data = _parsed(r, recipe, lambda x: sorted(x.json()["data"],
                                                       key=lambda d: d["index"]))
            _note_run(r, runs)
            return _parsed(r, recipe, lambda x: [d["embedding"] for d in data])
        r = _post(recipe, f"{recipe.url}/api/embed", json=_body(recipe, batch),
                  timeout=timeout, headers=level)
        httpc.raise_for_status(r)
        vectors = _parsed(r, recipe, lambda x: x.json()["embeddings"])
        _note_run(r, runs)
        return vectors


def _warm_first(batch: list[Item], recipe: "collections_mod.EmbedRecipe",
                level: dict) -> None:
    """Load the side's model before the request when the runner says it is
    not loaded (operator, 2026-10-09: "Timeouts shall not include cold
    start"). The warm is ONE input of the batch's form — a text, or a pair
    for a pair layer — tagged on a `vega` endpoint (the wrapper refuses an
    untagged one); its vector is thrown away and its receipt never read.
    A load past its bound raises `model_load.LoadTimeout`, a deferral."""
    if recipe.api not in PAIR_APIS or not recipe.model:
        return
    first = batch[0] if batch else None
    pair = isinstance(first, tuple)
    # A FIGURE WARMS WITH A FIGURE (München, 2026-12-17: the -figures load's cold-start warm sent
    # the pair ("warm", "warm") — any item not a text was taken for a pair — and failed HTTP 500
    # every time, while the figures themselves embedded 571 of 571): the batch's first item, its
    # vector thrown away as any warm's
    figure = first if first is not None and not isinstance(first, (str, tuple)) else None
    model_load.ensure_loaded(recipe.url, recipe.model, _warm_request(recipe, pair, level, figure),
                             caller=_warm_caller())


def _warm_request(recipe: "collections_mod.EmbedRecipe", pair: bool, level: dict,
                  item: "vtag.Image | None" = None):
    """The warm itself: one minimal request of the model's input form, or
    `item` itself where the form is neither a text nor a pair (a figure)."""
    def warm(bound_s: float):
        probe: list[Item] = [item] if item is not None else [("warm", "warm")] if pair else ["warm"]
        if recipe.api == VEGA:
            body: dict = {"input": list(vclient.tag_batch(probe).inputs),
                          "encoding_format": "base64", "model": recipe.model}
        else:
            body = _body(recipe, probe)
        # the warm's own context is given back at once (app/rage/keep.py
        # `warm_body`): a request that carries no keep leaves it loaded
        return httpc.post(f"{recipe.url}/v1/embeddings", json={**body, **rage_keep.warm_body()},
                          timeout=bound_s, headers=level)
    return warm


def _warm_caller() -> str:
    lvl, plugin = dispatch.current()
    return f"{lvl.name.lower()} embedding" + (f" ({plugin})" if plugin else "")


def warm_behind(collection, recipe: "collections_mod.EmbedRecipe | None" = None) -> bool:
    """For a caller with other work to do while its encoder loads: True when
    the collection's model may be asked now — loaded, a runner that cannot
    say, or a model whose load behind the caller has just ended (the request
    then meets its own fate, bounded, as before); False while the model is
    LOADING on a daemon thread (`model_load.warm_behind`), and the caller
    does something else meanwhile and asks again on its next turn.

    WHY (München, 2026-11-07): wikipedia's archive pass runs on the
    collection's pipeline thread, and its same-function proof asks the
    encoder sixteen texts. wikipedia does not embed (`embed = "off"`), so its
    encoder is unloaded between passes and every pass loaded it — 21.7 % of
    the pipeline thread waited in this module's warm, inside the proof, while
    the text stages behind it had work (docs/notes/scheduling.md §3 rule 2).
    Here the load starts behind the thread and the pass waits its turn."""
    recipe = recipe or collections_mod.recipe_for(collection)
    if recipe.api not in PAIR_APIS or not recipe.model:
        return True
    forms = {layer.form for layer in layers_mod.layers_for(collection)}
    warm = _warm_request(recipe, forms == {"pair"}, dispatch.level_headers())

    def standing_aside(bound_s: float):
        # corpus work stands aside on the card while a person's query runs,
        # its warm included (`_request_vectors`), on whichever thread it is
        dispatch.stand_aside(recipe.url, bound_s)
        return warm(bound_s)
    return model_load.warm_behind(recipe.url, recipe.model, standing_aside, caller=_warm_caller())


def warm_side(collection, *, query: bool, recipe: "collections_mod.EmbedRecipe | None" = None,
              caller: str | None = None) -> float | None:
    """Load one side's model — the document encoder, or the query encoder
    a search asks (`_side`) — when its runner says it is not loaded: the
    resident keeper's preload (app/resident.py; operator, 2026-11-08: "If
    embedding is set on all or on demand preload the model"). The same
    warm a request sends first (`_warm_request`, one input of the side's
    form; a query is one text in every space), standing aside while a
    person's query runs, bounded by the model's load bound
    (`model_load.ensure_loaded`, which raises its LoadTimeout past it).
    Returns the seconds waited for the load, or None."""
    recipe = recipe or collections_mod.recipe_for(collection)
    side = _side(recipe, query)
    if recipe.api not in PAIR_APIS or not side.model:
        return None
    pair = not query and {layer.form for layer in layers_mod.layers_for(collection)} == {"pair"}
    warm = _warm_request(side, pair, dispatch.level_headers())

    def standing_aside(bound_s: float):
        dispatch.stand_aside(side.url, bound_s)
        return warm(bound_s)
    who = caller or f"resident {'query ' if query else ''}encoder"
    return model_load.ensure_loaded(side.url, side.model, standing_aside,
                                    caller=f"{who} ({getattr(collection, 'name', '?')})")


def _request_vouched(batch: list[Item], timeout: float,
                     recipe: "collections_mod.EmbedRecipe", runs: set | None,
                     g, level: dict, ready: float | None = None) -> list[list[float]]:
    """`api = "vega"`: two requests, the embedding and its receipts, and the
    vectors only if both agree (docs/notes/vega.md §2).

    Every input is TAGGED (app/vega/tag.py): a text in the `text` form, a
    pair in the `pair` form — never as `input_pairs`, the tag says the form.
    The vectors are asked as base64, the float32 bytes the backend produced;
    a body that is not base64 is read by `vclient.parse_response`, never by
    `response.json()`, which loses `-0` and two float32 values. A vector that
    is not finite is handed back UNVERIFIED, for `_embed_batch` to ask again
    (its NaN retry, which never returns one): no digest is asked to carry a
    NaN. Then the batch's receipts, from VEGA_URL and after the dispatch gate
    is left (they cost VeGa, not the encoder): every id present, the input
    digest equal, the vector digest recomputed from the bytes returned equal.

    THE RUN EACH RECEIPT NAMES IS THE ANSWER'S RUN, in place of `Louise-Run`:
    collected in `runs`, it meets the check before a write (and before a
    query vector is used) that the header path's runs meet — two runs in one
    batch are two runs, each held to it."""
    if not config.VEGA_URL:
        raise ReceiptDeferred(
            f"{recipe.url}: the encoder is declared api = \"vega\" and VEGA_URL is "
            f"unset, so no receipt can be read and nothing is embedded through it "
            f"(docs/notes/vega.md)")
    window = (recipe.ctx or None) if recipe.cut == TOKEN_CUT else None
    # ONE runner call per request, not one per text (VEGA/2, operator's "W",
    # docs/notes/vega-batch.md), unless this endpoint's wrapper predates it
    batched = recipe.url not in _VEGA1_ONLY
    for _try in range(2):
        tagged = vclient.tag_batch(batch, window=window, batched=batched)
        body: dict = {"input": list(tagged.inputs), "encoding_format": "base64"}
        if recipe.model:
            body["model"] = recipe.model
        with g.admit(timeout=timeout):
            # the keep rides the request's `metadata`, outside the tag: no part of
            # the input's digest nor of the receipt (09 §9.12 fixes the tagged
            # inputs and `encoding_format` in this body, nothing else)
            with rage_keep.request(recipe.url, recipe.model,
                                   time.monotonic() if ready is None else ready) as kept:
                r = _post(recipe, f"{recipe.url}/v1/embeddings", json={**body, **kept.body},
                          timeout=timeout, headers=level)
                if r.status_code >= 400:
                    kept.fail()
        if batched and vclient.is_old_wrapper(r.status_code, r.text):
            _VEGA1_ONLY.add(recipe.url)
            log.warning("%s: its VeGa wrapper predates VEGA/2 batches; asked one input a "
                        "call (VEGA/1) from now on", recipe.url)
            batched = False
            continue
        break
    if httpc.no_room(r) is not None:
        raise _endpoint_error(recipe, r)          # the card's, before VeGa's: EndpointNoRoom
    if r.status_code >= 500 and vclient.is_deferral(r.status_code, r.text):
        raise ReceiptDeferred(
            f"{recipe.url}: VeGa's wrapper could not deliver a receipt (HTTP "
            f"{r.status_code}); the answer is not taken")
    httpc.raise_for_status(r)
    try:
        vectors = vclient.unpack(tagged, vclient.parse_response(r.content))
        floats = [vclient.as_floats(v) for v in vectors]
    except vclient.Refusal as e:
        raise ReceiptRefused(f"{recipe.url}: {e}") from None
    except ValueError as e:     # bytes that are not whole float32, a value beyond one
        raise ReceiptRefused(f"{recipe.url}: a vector is not float32: {e}") from None
    if any(_invalid(v) for v in floats):
        return floats
    try:
        receipts = vclient.fetch_receipts(config.VEGA_URL, tagged.ids,
                                          timeout=min(timeout, RECEIPTS_TIMEOUT_S),
                                          get=httpc.get)
        each_run = vclient.verify_each(tagged, vectors, receipts)
    except vclient.Deferral as e:
        raise ReceiptDeferred(f"{recipe.url}: {e}") from None
    except vclient.Refusal as e:
        raise ReceiptRefused(f"{recipe.url}: {e}") from None
    if isinstance(runs, RunsOf):
        runs.each(each_run)               # the run of EACH vector (09 §9.6's `run`)
    elif runs is not None:
        runs.update(each_run)
    return floats


log = logging.getLogger(__name__)

#: endpoints whose VeGa wrapper refused a VEGA/2 batch (it predates it): asked
#: VEGA/1 for the life of this process (`_request_vouched`)
_VEGA1_ONLY: set[str] = set()


def _invalid(v) -> bool:
    return not v or any(x is None or not math.isfinite(x) for x in v)


#: `_dense_script`'s ranges, for a reader that needs them as data (carry's
#: recut, A1e); tests/hold/test_carry.py holds the two to each other
DENSE_RANGES = ((0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF),
                (0xF900, 0xFAFF), (0x20000, 0x2FA1F))


def _dense_script(ch: str) -> bool:
    """Characters that cost roughly one token each rather than amortising
    over four: CJK ideographs, kana and hangul. Measured at 1.02 chars per
    token against Qwen3-Embedding-8B, versus 5.70 for Latin prose."""
    o = ord(ch)
    return (0x3040 <= o <= 0x30FF or          # hiragana, katakana
            0x3400 <= o <= 0x4DBF or          # CJK extension A
            0x4E00 <= o <= 0x9FFF or          # CJK unified
            0xAC00 <= o <= 0xD7AF or          # hangul syllables
            0xF900 <= o <= 0xFAFF or          # CJK compatibility
            0x20000 <= o <= 0x2FA1F)          # CJK extension B+

def _over_budget(response) -> bool:
    """Did the server refuse an input for being longer than it will take?

    Three spellings of one answer: 400 (older llama-server), 413 (TEI), and
    500 with "too large to process" (llama-server now: "input (774 tokens)
    is too large to process. increase the physical batch size"). Seen live
    2026-09-15 serving MedCPT as GGUF — a 500 the client did not recognise
    ended the request instead of shrinking the cut, where TEI's 413 for the
    same text had always shrunk it. Any OTHER 500 is a real failure and
    still surfaces with the server's message."""
    if response.status_code in (400, 413):
        return True
    # LocalAI says it a fourth way, for an input over the model's context
    # (rather than its batch): 500 "request (11187 tokens) exceeds the
    # available context size (8192 tokens)". Seen at the cut-over to LocalAI
    # (node, 2026-10-05), on Qwen3-Embedding-4B with gutenberg's calibration.
    return response.status_code == 500 and (
        "too large to process" in response.text
        or "exceeds the available context size" in response.text)


def _numeric_failure(response) -> bool:
    """Did the server fail to SEND a vector because it held a NaN or an Inf?

    llama-server writes such a vector as nulls, which `_invalid` catches and
    the loop below retries. LocalAI cannot encode it at all and fails the
    whole request: 500 "json: error calling MarshalJSON for type schema.Item:
    json: unsupported value: NaN". Seen on the node 2026-10-04 (migration step
    15c), in two of three passes of wikipedia's gate over bge-m3 on the B70,
    and never in the same texts when they were asked for again. The same fault
    as the nulls, in another spelling, so the same remedy: retry."""
    return response.status_code == 500 and any(
        f"unsupported value: {v}" in response.text for v in ("NaN", "+Inf", "-Inf"))


def _flat(item: Item) -> str:
    """The characters an input sends, for the budget's estimate (a figure's:
    its text, the instruction before it; its pixels are not characters)."""
    if isinstance(item, vtag.Image):
        return item.text
    return item if isinstance(item, str) else item[0] + item[1]


def _cut(item: Item, budget: int) -> Item:
    """An input truncated to `budget` characters, as a chunk always was. A
    pair keeps its first segment and gives the second what is left — the
    title is short and whole, the abstract is what runs long."""
    if isinstance(item, str):
        return item[:budget]
    if isinstance(item, vtag.Image):
        return item                  # never cut: its tokens are fixed by its size
    first, second = item
    return (first[:budget], second[:max(0, budget - len(first))])


#: set inside `unhealed`
_unhealed: contextvars.ContextVar[bool] = contextvars.ContextVar("embeddings_unhealed", default=False)


@contextmanager
def unhealed() -> Iterator[None]:
    """Inside, a RAW answer is handed as the engine gave it: a null or NaN
    vector is NOT asked again (`_embed_batch`'s first self-healing). For the
    gate's park cycles (app/hold/embedder.py `park_cycles`): the first answer
    computed on weights that came back from host memory is the one judged,
    and a retry would hide exactly the answer that says the return went
    wrong. This thread only; nothing a collection stores goes through it."""
    token = _unhealed.set(True)
    try:
        yield
    finally:
        _unhealed.reset(token)


def _embed_batch(batch: list[Item], timeout: float,
                 recipe: "collections_mod.EmbedRecipe", *,
                 raw: bool = False, runs: set | None = None) -> list[list[float]]:
    """Request embeddings with two self-healing behaviours:
    - null/NaN vectors (intermittent SYCL corruption) -> plain retry; also
      when the server could not send them at all (`_numeric_failure`, LocalAI)
    - HTTP 400 (sequence exceeds the server's per-slot budget; char-based
      truncation underestimates tokens for CJK/dense scripts) -> shrink the
      char budget and retry until it fits.
    An answer that can be about the input (400, 413, 422) is split down to
    the single input first; for that one input it raises `InputRefused`
    with the server's message. Every other HTTP error is the ENDPOINT's:
    `EndpointBusy` (408, 429, 5xx) or `EndpointMisconfigured` (404, 405,
    401, 403, …) — deferrals, never an error on a document. A request that
    times out is `EndpointTimedOut`, busy too (`_post`), for the whole batch:
    it is never split, since a hung endpoint would answer no half either.

    `raw`: the vectors as the endpoint returned them, not unit-normalised —
    what 09 §9.12's fingerprint is taken over (`_embed_one_at_a_time`).
    `runs`: a set that collects the run each answer named (`_note_run`)."""
    budget = recipe.ctx * 4
    n_bad = 0
    # The FIRST guess is script-aware; the loop below is what makes it
    # correct. Measured 2026-09-09 over the 512 calibration texts against
    # Qwen3-Embedding-8B, chars per real token ran 1.02 to 5.70 — so a flat
    # `ctx * 4` is four times too generous for CJK, which then costs three
    # or four refused round-trips before the 20 % steps find the length.
    # Counting dense scripts at about a token each spends the first attempt
    # near the right size instead.
    #
    # It is an ESTIMATE and cannot be made a bound: fitted over the same
    # 512 texts, `ctx * 4` under-counts 284 of them (worst 4.04x) and the
    # best character rule tried still under-counts 65 (worst 2.38x) while
    # throwing away 37 % of every Latin window. Tokenization follows a
    # vocabulary, not a script, and the platform holds no tokenizer
    # (invariant 7). Shrink-on-refusal is therefore the mechanism that fits
    # every case, and this only decides how often it has to run.
    dense = sum(1 for t in batch for ch in _flat(t) if _dense_script(ch))
    chars = sum(len(_flat(t)) for t in batch)
    if dense and chars:
        per_char = (dense / 1.0 + (chars - dense) / 4.0) / chars
        budget = max(256, int(recipe.ctx / per_char))
    still_refused: httpx.HTTPStatusError | None = None
    # A SPACE THAT CUTS BY TOKENS sends a VeGa encoder the input WHOLE
    # (operator, 2026-10-18; docs/notes/char-cut-truncation.md): the tag names
    # `ctx` and the encoder cuts there with the model's own tokenizer, as 09
    # §9.3 says. Every other space keeps the character cut below, the one its
    # calibration reference was made with: the cut is part of the function, and
    # changing it under a Codex made gutenberg's re-check fail on the node.
    vouched = recipe.api == VEGA and recipe.cut == TOKEN_CUT
    if recipe.api != VEGA and any(isinstance(t, vtag.Image) for t in batch):
        # A FIGURE travels only as VeGa's `image` tag (09 §9.12; figure-
        # embeddings.md D4): the wrapper checks the PNG against its digest and
        # vouches for the answer; no other api carries one
        raise EndpointMisconfigured(
            f"{recipe.url}: a figure is embedded through VeGa (`api = \"vega\"`, 09 §9.12), "
            f"and this `[encoder]` names api {recipe.api!r}; nothing is embedded through it")
    if recipe.cut == TOKEN_CUT and not vouched:
        # the cut a token space names is the ENCODER's (VeGa's wrapper); any
        # other endpoint would get the character cut below, a vector of
        # another function that passes every check — never sent (09 §9.3)
        raise EndpointMisconfigured(
            f"{recipe.url}: this space cuts by tokens, which the encoder does behind "
            f"VeGa (`api = \"vega\"`, 09 §9.3), and its `[encoder]` names api "
            f"{recipe.api!r}; nothing is embedded through it")
    for attempt in range(10):
        cut = list(batch) if vouched else [_cut(t, budget) for t in batch]
        # each attempt its own runs: the run of an answer asked again (a NaN)
        # is held to the check, and never named as a kept vector's (`RunsOf`)
        got = _part_runs(runs, len(cut))
        try:
            # `runs` only where asked for: a test's stand-in for this function
            # takes the three arguments it always took
            vecs = (_request_vectors(cut, timeout, recipe) if runs is None
                    else _request_vectors(cut, timeout, recipe, got))
        except httpx.HTTPStatusError as e:
            _seen(runs, got)
            # 400: llama-server's over-budget answer. 413: TEI's (BERT-class
            # servers enforce their 512-token window and do not auto-truncate
            # unless started with --auto-truncate). Same remedy either way:
            # a SMALLER cut, in 20 % steps — halving threw away half of a
            # PubMed abstract for a 5 % overshoot (measured on the MedCPT
            # tokenizer: 3.8–6.2 chars/token, so ctx*4 chars is 410–530
            # tokens; the dense tail case needs ~10 % less, not 50 %).
            #
            # AN ANSWER THAT CAN BE ABOUT THE INPUT (400, 413, 422, a 500 that
            # says "too large") is first SPLIT down to the one input it is
            # about (amended 2026-10-09): neighbours never share a refusal or
            # a cut, so one bad input errors only its own document and every
            # input is cut as if it had been sent alone.
            refused_input = _over_budget(e.response) or \
                e.response.status_code in INPUT_STATUS or \
                vclient.is_input_refusal(e.response.status_code, e.response.text)
            if refused_input and len(batch) > 1:
                return _split(batch, timeout, recipe, raw=raw, runs=runs)
            if _over_budget(e.response) and budget > 256 and not vouched:
                budget = max(256, int(budget * 0.8))
                still_refused = e
                continue
            if _numeric_failure(e.response):
                n_bad = len(batch)
                still_refused = None
                time.sleep(0.3 * (attempt + 1))
                continue
            if refused_input:
                detail = e.response.text[:200].replace("\n", " ")
                raise InputRefused(
                    f"embed server HTTP {e.response.status_code}: {detail}") from e
            # anything else is the ENDPOINT's: busy (a deferral) or wrong (a
            # deferral that pauses the collection's embedding) — never the
            # documents' (CLAUDE.md: deferral is not failure)
            raise _endpoint_error(recipe, e.response) from e
        if recipe.keep is not None:
            # A DERIVED SPACE (02 §2.7): the answer, vouched as the encoder gave
            # it, cut to the space's width — raw ones too, so every vector this
            # recipe yields is the space's (`EmbedRecipe.keep`)
            vecs = [cut_to(v, recipe.keep) for v in vecs]
        n_bad = sum(1 for v in vecs if _invalid(v))
        if raw and _unhealed.get() and len(vecs) == len(batch):
            _placed(runs, 0, got)
            return vecs                  # as the engine gave them, a NaN among them (`unhealed`)
        if n_bad == 0 and len(vecs) == len(batch):
            _placed(runs, 0, got)
            if raw:
                return vecs
            out = []
            for v in vecs:
                n = math.sqrt(sum(x * x for x in v)) or 1.0
                out.append([x / n for x in v])
            return out
        _seen(runs, got)
        still_refused = None
        time.sleep(0.3 * (attempt + 1))
    if still_refused is not None:
        # the attempts ran out while the input was still refused as too long:
        # the input's own refusal, said as such (it read as "null/NaN vectors")
        detail = still_refused.response.text[:200].replace("\n", " ")
        raise InputRefused(
            f"embed server HTTP {still_refused.response.status_code}: {detail} "
            f"(still refused at a {budget}-character cut)") from still_refused
    raise RuntimeError(
        f"embedding server returned {n_bad} null/NaN vectors even after "
        f"retries (upstream numeric failure — check backend flags)")

def cut_to(v, keep: int):
    """09 §9.3's truncation, before the space's normalisation: the first
    `keep` dimensions of an encoder's answer. An answer narrower than `keep`
    is the endpoint's fault (another model answered), never cut: it is
    returned as it came and fails every width check after."""
    if v is None or len(v) < keep:
        return v
    return list(v[:keep])


def _split(batch: list[Item], timeout: float, recipe: "collections_mod.EmbedRecipe",
           *, raw: bool, runs: set | None) -> list[list[float]]:
    """A refused batch in two halves, each asked on its own (and split again
    if refused again), so the refusal lands on the one input it is about."""
    mid = len(batch) // 2
    if raw or runs is not None:
        first, second = _part_runs(runs, mid), _part_runs(runs, len(batch) - mid)
        out = (_embed_batch(batch[:mid], timeout, recipe, raw=raw, runs=first)
               + _embed_batch(batch[mid:], timeout, recipe, raw=raw, runs=second))
        _placed(runs, 0, first)
        _placed(runs, mid, second)
        return out
    return (_embed_batch(batch[:mid], timeout, recipe)
            + _embed_batch(batch[mid:], timeout, recipe))


def _body(recipe: "collections_mod.EmbedRecipe", batch: list[Item]) -> dict:
    """The request: the texts, and the model's name where the side has one.

    PAIRS travel as `input_pairs: [[first, second], …]` in place of `input`
    (docs/notes/input-forms.md): a list of two strings already means two
    texts in the OpenAI style, so a separate field is the unambiguous one.
    Only the OpenAI-style body has it; a batch is all texts or all pairs."""
    model = {"model": recipe.model} if recipe.model else {}
    if batch and not isinstance(batch[0], str):
        if recipe.api != "openai" or any(isinstance(t, str) for t in batch):
            raise InputFormError(
                f"a text pair is sent only as the OpenAI-style `input_pairs`, never "
                f"mixed with texts; the endpoint's api is {recipe.api!r}")
        return {"input_pairs": [[a, b] for a, b in batch], **model}
    return {"input": batch, **model}


def batch_size(recipe) -> int:
    """Chunks a request carries: the collection's `[encoder] batch`, else the
    node's EMBED_BATCH (2026-10-31)."""
    return max(1, int(getattr(recipe, "batch", 0) or 0) or int(config.EMBED_BATCH))


#: the figure load of an encoder is served under the encoder's name with this
#: suffix (vega-nemotron-3-embed-1b-figures): the text file and the space's
#: projector (docs/notes/figure-embeddings.md D8), as the CPU twin is `-cpu`
FIGURES_SUFFIX = "-figures"


#: figure requests in flight at once where the file states no
#: `figures_concurrency` (operator, 2026-12-17, "A"): with one, the figure load
#: kept the card busy about a third of the time, one host thread decoding and
#: preparing each image before its graph ran (München's per-process reading).
#: The load serves them with `parallel: 3`; the gate measures the run at these
#: lanes before an answer so asked is written (`run_check.contributing`)
FIGURES_LANES = 3


def figures_model_of(recipe: "collections_mod.EmbedRecipe") -> str:
    """The model that embeds the figures: the file's `figures_model`, else
    the encoder's name with FIGURES_SUFFIX (RULE 2: determined, not asked)."""
    if recipe.figures_model:
        return recipe.figures_model
    if not recipe.model:
        raise collections_mod.NoEncoder(
            f"{recipe.url}: the encoder names no model, so its figure load cannot be named")
    return recipe.model if recipe.model.endswith(FIGURES_SUFFIX) else f"{recipe.model}{FIGURES_SUFFIX}"


def figures_side(recipe: "collections_mod.EmbedRecipe") -> "collections_mod.EmbedRecipe":
    """The recipe a FIGURE is embedded with (09 §9.3 `space.figures`): the
    document side's in every field — its url, instruction, cut, exactness —
    but the figure load's model (`figures_model_of`), and no query side: a
    figure is a document. Its batch is one figure a request unless the file
    states another, `figures_concurrency` of them in flight at once
    (FIGURES_LANES where the file states none; the load's `parallel`). The
    side spends what the document side spends: its lanes say nothing of the
    device (`EmbedRecipe.spends` infers one from `concurrency`)."""
    model = figures_model_of(recipe)
    batch = recipe.batch if "batch" in recipe.stated else 1
    lanes = int(getattr(recipe, "figures_concurrency", None) or FIGURES_LANES)
    return replace(recipe, model=model, query_url=None, query_model=model,
                   figures_model=model, batch=batch, concurrency=lanes,
                   device=recipe.spends)


def _side(recipe: "collections_mod.EmbedRecipe", query: bool) -> "collections_mod.EmbedRecipe":
    """The recipe of the side that is asked: the query encoder's when the
    collection declares one and a query is being embedded, else the recipe.

    THE QUERY SIDE NAMES THE MODEL ITS URL NAMES, never the document
    encoder's. It used to send `recipe.model` — the DOCUMENT encoder's name —
    to the query encoder's URL. llama-swap ignored the field; a runner that
    picks the model from the body (LocalAI, Ollama) would embed a MedCPT query
    with the article encoder, a coherent-looking wrong neighbourhood
    (operator, 2026-10-03). On the model container the URL says which model
    (`…/upstream/<model>`, 07 §7.8); elsewhere the side names none, so an
    endpoint that needs a name refuses rather than guessing the wrong one.

    Every other field is carried as it is (`replace`): a field rebuilt by
    hand and forgotten is a field silently dropped.

    SINCE 2026-10-08 THE FILE NAMES BOTH SIDES (07 §7.8): `query_model` is
    what a question is embedded with — on the query URL when there is one,
    and on the document URL otherwise (LocalAI picks the model from the
    body, so one URL can serve two models). The loader holds it equal to
    the model a model-container URL names. A recipe built by hand without
    one keeps the old rule: the query URL's own model, else none."""
    if not query:
        return recipe
    if recipe.query_url:
        model = recipe.query_model or collections_mod.model_named_by(recipe.query_url) or ""
        return replace(recipe, url=recipe.query_url, query_url=None,
                       model=model, query_model=model)
    if recipe.query_model is not None and recipe.query_model != recipe.model:
        return replace(recipe, model=recipe.query_model)
    return recipe


def _asked(texts: list[str], recipe: "collections_mod.EmbedRecipe",
           query: bool) -> list[str]:
    """The texts as the QUERY SIDE must receive them: the Codex's
    `space.query.instruction` prepended (02 §2.4), exactly as calibration
    and the gate prepend it (`f"{instruction}{t}"`, hold/calibration.py and
    hold/embedder.py) — no separator added or trimmed, so the function a
    search runs is byte for byte the one the gate passed.

    The one place it is applied on the serving side, so that "a query
    embedding" means the same thing on every path — search, a run's
    fingerprint, a calibration probe. An instruction applied on one path and
    not another puts two kinds of query vector in one collection and nothing
    reports it: both are honest vectors of the right width.

    Documents never get the QUERY instruction: a query prefix that leaked
    onto the document side would move every vector in the collection
    together, so retrieval would still look reasonable while no longer
    matching the space the Codex pins. A document gets the space's own
    DOCUMENT instruction where it declares one (`_documents`)."""
    if not (query and recipe.query_instruction):
        return texts
    return [f"{recipe.query_instruction}{t}" for t in texts]


def _documents(texts: list[Item], recipe: "collections_mod.EmbedRecipe") -> list[Item]:
    """The texts as the DOCUMENT side must receive them: the Codex's
    `space.document.instruction` prepended (09 §9.3, Codex version 11) —
    Nemotron's "passage: " — exactly as `_asked` prepends a query's, no
    separator added or trimmed. Nothing where the space declares none, which
    is every space before 2026-11-02.

    Applied HERE ONLY, to every document input whatever path it came by —
    a collection's chunks, the calibration set at `create`, the gate's and
    the re-check's texts, a probe — so the reference, the gate and the
    vectors written are one function. Nobody else prefixes a document, and
    `asked` (the query side's "already prefixed") does not skip it: the
    gate's document answers are asked with it set (run_check.answers).

    A pair is refused: its documents are pairs (09 §9.3, input forms), and a
    prefix on one half is a function no space names (`validate` refuses such
    a Codex).

    A FIGURE (`vega.tag.Image`, 09 §9.3 `space.figures`, amended 2026-12-13)
    is a document too: the instruction is the text before its image, so a
    figure's input is `"passage: "` + the image, as the figure reference was
    made (09 §9.12)."""
    instruction = getattr(recipe, "document_instruction", None)
    if not instruction:
        return texts
    from app.vega import tag as vtag
    if any(not isinstance(t, (str, vtag.Image)) for t in texts):
        raise InputFormError("a document instruction prefixes a text or a figure; a pair "
                             "is a document of a pair layer (09 §9.3, input forms)")
    return [vtag.Image(text=f"{instruction}{t.text}", png=t.png) if isinstance(t, vtag.Image)
            else f"{instruction}{t}" for t in texts]


def _sent(texts: list[Item], recipe: "collections_mod.EmbedRecipe", query: bool,
          asked: bool) -> list[Item]:
    """What the encoder receives: a query with the space's query instruction
    unless the caller `asked` it already, a document with the space's
    document instruction always (`_asked`, `_documents`)."""
    if query:
        return texts if asked else _asked(texts, recipe, True)
    return _documents(texts, recipe)


def _embed_one_at_a_time(texts: list[Item], *, recipe: "collections_mod.EmbedRecipe",
                         query: bool = False, timeout: float = 300,
                         runs: set | None = None, asked: bool = False) -> list[list[float]]:
    """Each text ALONE in its request, in order, truncated as a chunk is, and
    the vectors AS THE ENDPOINT RETURNED THEM — not unit-normalised.

    This is how docs/09-formats.md §9.12 takes a run's fingerprint: "embedded
    one at a time … each as the endpoint returned it". It is also what
    tools/endpoint_vectors.py@c572c3b records before a model changes hands, so that
    what answers afterwards can be held to it bit for bit. No batching, no
    concurrency: neither EMBED_BATCH nor EMBED_CONCURRENCY applies here, on
    purpose — the gate sets this beside the way the peer really contributes
    to measure batch invariance (03 §3.3)."""
    side = _side(recipe, query)
    out = []
    for i, text in enumerate(_sent(texts, side, query, asked)):
        one = _part_runs(runs, 1)
        out.append(_embed_batch([text], timeout, side, raw=True, runs=one)[0])
        _placed(runs, i, one)
    return out


def _embed_texts(texts: list[Item], timeout: float = 300, *,
                 recipe: "collections_mod.EmbedRecipe | None" = None,
                 query: bool = False, runs: set | None = None,
                 raw: bool = False, asked: bool = False) -> list[list[float]]:
    """EMBED_CONCURRENCY sub-batches in flight; result order matches input.

    `recipe` is the collection's encoder (collections.recipe_for()), and it
    is required: there is no default encoder to fall back on (operator,
    2026-09-18). `query=True` routes through
    the recipe's query encoder when one is declared — bi-encoder pairs like
    MedCPT embed documents and queries with DIFFERENT models, and a query
    embedded with the article encoder would search a coherent-looking wrong
    neighborhood. EMBED_BATCH/EMBED_CONCURRENCY stay node-level throughput
    knobs, deliberately not part of the recipe (they change no vector)."""
    if recipe is None:
        raise collections_mod.NoEncoder(
            "_embed_texts: no encoder recipe — a collection names its own, and "
            "there is no default")
    recipe = _side(recipe, query)
    texts = _sent(texts, recipe, query, asked)
    co = _coalescing.get()
    if co is not None and not query and co.serves(recipe):
        # the texts join other documents' in requests of the gated batch
        # (`Coalescer`): one stream's documents, one encoder
        return co.embed(texts, raw=raw, runs=runs, timeout=timeout)
    return _send_texts(texts, timeout, recipe, runs=runs, raw=raw)


def _send_texts(texts: list[Item], timeout: float, recipe: "collections_mod.EmbedRecipe", *,
                runs: set | None = None, raw: bool = False) -> list[list[float]]:
    """`texts` (already as their side receives them) in requests of the
    gated batch, EMBED_CONCURRENCY of them at once; vectors in order."""
    def one(b: list[Item], part: set | None) -> list[list[float]]:
        # the two keywords only where asked for: a test's stand-in for
        # `_embed_batch` takes the three arguments it always took
        if raw or part is not None:
            return _embed_batch(b, timeout, recipe, raw=raw, runs=part)
        return _embed_batch(b, timeout, recipe)

    size = batch_size(recipe)
    batches = [texts[i:i + size] for i in range(0, len(texts), size)]
    parts = [_part_runs(runs, len(b)) for b in batches]
    workers = min(config.EMBED_CONCURRENCY, len(batches))
    if workers > 1:
        # a pool thread starts with an EMPTY context: without handing over
        # the caller's, its requests would reach the gate at the process
        # default level instead of the caller's (one copy per task — a
        # Context cannot be entered by two threads at once)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(contextvars.copy_context().run, one, b, part)
                       for b, part in zip(batches, parts)]
            results = [f.result() for f in futures]
    else:
        results = [one(b, part) for b, part in zip(batches, parts)]
    for k, part in enumerate(parts):
        _placed(runs, k * size, part)
    return [v for part in results for v in part]


# ---- requests filled across documents (dynamic batching) -----------------------
#
# gpu-saturation-plan.md, step 1 lever 2. A request carried ONE document's
# chunks, so wikidata (1.04 chunks a document) sent ~76 requests a second of
# ~1 text each and the card computed 82 % of the time, the rest lost to each
# request's turnaround, with the gated batch of 16 never filled (München,
# 2026-11-01). A `Coalescer` lets the texts of every document in flight join
# requests of up to the gated batch, `lanes` requests at once — the dynamic
# batching of inference servers (Triton's dynamic batcher, TEI's batching),
# here on the client's side because the model server is a plain one (base
# rule: the engine is Louise's). Without a linger: a lane sends what waits
# the moment it is free, so under load the requests fill and an idle stream
# adds no latency.
#
# It is what the gate validates already: its "contribute" pass sends batches
# of `[encoder] batch` texts with the collection's concurrency of requests
# (run_check.answers), whichever texts share a request. A document writes
# only when all of its vectors are back (invariant 2: unchanged, upsert_book
# waits). A request that fails for its INPUT is sent again per document, so
# a refused text stays its own document's error; one that fails for the
# ENDPOINT (busy, misconfigured, a receipt late) is every document's
# deferral, never multiplied into one request per document. A TIMEOUT of a
# shared request is the endpoint's until one document proves it its own
# (app/encoder_timeouts.py's rule): a one-word probe asks whether the
# endpoint answers; if it does, each document is asked again alone — the
# slow text times out on its own and the others are answered — and if it
# does not, the timeout is everyone's, as a hung endpoint's always was.
# Without this, one pathological text would put a timeout on each of its
# batch-mates, and after BLAME_AFTER of them an error on innocent documents.

#: the probe's text and bound
ALIVE_PROBE = "louise"
ALIVE_TIMEOUT_S = 30.0

#: the coalescer this thread's embeddings go through (`coalescing`)
_coalescing: contextvars.ContextVar["Coalescer | None"] = contextvars.ContextVar(
    "embeddings_coalescing", default=None)


@contextmanager
def coalescing(co: "Coalescer | None"):
    token = _coalescing.set(co)
    try:
        yield
    finally:
        _coalescing.reset(token)


@dataclass
class _Ask:
    items: list
    raw: bool
    runs: set | None
    vectors: list
    left: int
    done: threading.Event
    error: BaseException | None = None


def _endpoint_fault(exc: BaseException) -> bool:
    """The endpoint's state, the same for every input it was asked: never
    sent again per document."""
    return isinstance(exc, (EndpointDeferred, ConnectionError, vclient.Deferral,
                            httpx.TransportError, hold_runs.RunUnvalidated,
                            hold_runs.RunRefused))


class Coalescer:
    """One stream's requests to one encoder, filled across its documents:
    up to `size` texts a request, `lanes` requests at once, first come first
    served. `embed` blocks its caller (a document's thread) until its texts
    are back, bounded; `close` ends it, what waits deferred."""

    def __init__(self, recipe: "collections_mod.EmbedRecipe", *, size: int, lanes: int,
                 name: str = "", timeout: float = 300) -> None:
        self.recipe = recipe
        self.size = max(1, int(size))
        self.lanes = max(1, int(lanes))
        self.timeout = timeout
        self._waiting: list[tuple[_Ask, int]] = []      # (ask, index of one of its items)
        self._cv = threading.Condition()
        self._closed = False
        self.requests = 0                                 # sent, for the tests and the log
        self.texts = 0
        # each lane works in the creator's context: its level and collection
        # reach the gate as the documents' would (dispatch.working_as)
        self._threads = [threading.Thread(
            target=contextvars.copy_context().run, args=(self._lane,),
            name=f"coalesce-{name}-{i}", daemon=True) for i in range(self.lanes)]
        for t in self._threads:
            t.start()

    def serves(self, recipe) -> bool:
        return recipe == self.recipe

    def embed(self, items: list, *, raw: bool = False, runs: set | None = None,
              timeout: float = 300) -> list[list[float]]:
        if not items:
            return []
        ask = _Ask(items=list(items), raw=raw, runs=runs, vectors=[None] * len(items),
                   left=len(items), done=threading.Event())
        with self._cv:
            if self._closed:
                raise EndpointBusy("the stream's requests are closed: deferred")
            self._waiting.extend((ask, i) for i in range(len(items)))
            self._cv.notify_all()
        # bounded: every request this ask needs, one after another at worst,
        # behind a full queue of others'; past it, a deferral
        bound = timeout * (2 + -(-len(items) // self.size))
        if not ask.done.wait(bound):
            late = EndpointTimedOut(f"{self.recipe.url}: the stream's requests did not "
                                    f"answer within {bound:.0f} s; deferred")
            self._fail([ask], late)           # what of it still waits is not sent
            raise late
        if ask.error is not None:
            raise ask.error
        return ask.vectors

    def _take(self) -> list[tuple[_Ask, int]] | None:
        with self._cv:
            while not self._waiting and not self._closed:
                self._cv.wait(1.0)
            if not self._waiting:
                return None
            head = self._waiting[0][0]
            kind = (head.raw, isinstance(head.items[self._waiting[0][1]], str))
            took, rest = [], []
            for entry in self._waiting:
                ask, i = entry
                if len(took) < self.size and (ask.raw, isinstance(ask.items[i], str)) == kind:
                    took.append(entry)
                else:
                    rest.append(entry)
            self._waiting = rest
            return took

    def _lane(self) -> None:
        while True:
            took = self._take()
            if took is None:
                return
            self._send(took)

    def _send(self, took: list[tuple[_Ask, int]]) -> None:
        raw = took[0][0].raw
        seen = RunsOf(len(took))
        try:
            vectors = _send_texts([a.items[i] for a, i in took], self.timeout, self.recipe,
                                  runs=seen, raw=raw)
        except BaseException as e:   # noqa: BLE001 — handed to the documents it concerns
            shared = len({id(a) for a, _ in took}) > 1
            if isinstance(e, EndpointTimedOut) and shared and self._answers():
                self._alone(took, raw)       # alive: the slow text proves itself alone
            elif _endpoint_fault(e):
                self._fail({id(a): a for a, _ in took}.values(), e)
            else:
                self._alone(took, raw)
            return
        with self._cv:
            self.requests += 1
            self.texts += len(took)
        for j, ((ask, i), v) in enumerate(zip(took, vectors)):
            self._deliver(ask, i, v, seen, j)

    def _answers(self) -> bool:
        """Does the endpoint answer at all, now? One word, a short bound."""
        try:
            _send_texts([ALIVE_PROBE], ALIVE_TIMEOUT_S, self.recipe, runs=set(), raw=True)
            return True
        except BaseException:   # noqa: BLE001 — not answering, whatever the way
            return False

    def _alone(self, took: list[tuple[_Ask, int]], raw: bool) -> None:
        """The request failed for an input: each document's part again on
        its own, so the error lands on the document whose text it was."""
        parts: dict[int, tuple[_Ask, list[int]]] = {}
        for ask, i in took:
            parts.setdefault(id(ask), (ask, []))[1].append(i)
        for ask, idx in parts.values():
            seen = RunsOf(len(idx))
            try:
                vectors = _send_texts([ask.items[i] for i in idx], self.timeout, self.recipe,
                                      runs=seen, raw=raw)
            except BaseException as e:   # noqa: BLE001
                self._fail([ask], e)
                continue
            for j, (i, v) in enumerate(zip(idx, vectors)):
                self._deliver(ask, i, v, seen, j)

    def _deliver(self, ask: _Ask, i: int, vector, seen: "RunsOf", j: int) -> None:
        """`vector` is ask's input i, the request's input j: the request's runs
        are the check's, j's own is i's (`RunsOf`)."""
        with self._cv:
            if ask.done.is_set():
                return
            ask.vectors[i] = vector
            if isinstance(ask.runs, RunsOf):
                ask.runs.put(i, seen, seen.of[j])
            elif ask.runs is not None:
                ask.runs |= seen
            ask.left -= 1
            if ask.left == 0:
                ask.done.set()

    def _fail(self, asks, exc: BaseException) -> None:
        with self._cv:
            for ask in asks:
                if not ask.done.is_set():
                    ask.error = exc
                    ask.done.set()
            # what else of a failed ask still waits is not sent
            failed = {id(a) for a in asks}
            self._waiting = [(a, i) for a, i in self._waiting if id(a) not in failed]

    def close(self, wait_s: float = 60.0) -> None:
        """No new texts; what waits is deferred; the requests in flight
        finish (bounded by `wait_s`)."""
        with self._cv:
            self._closed = True
            waiting = {id(a): a for a, _ in self._waiting}.values()
            self._waiting = []
            self._cv.notify_all()
        self._fail(list(waiting), EndpointBusy("the stream ended before these were sent: deferred"))
        deadline = time.monotonic() + wait_s
        for t in self._threads:
            t.join(max(0.0, deadline - time.monotonic()))


# ---- the public entry points ------------------------------------------------
#
# docs/notes/input-forms.md (operator, 2026-10-08): ONE entry point builds the
# encoder's input for a chunk from its layer's form, and the client above is
# private to this module — tests/test_invariant_guards.py fails on any other
# caller. The two helpers after it are for what is NOT a chunk by design: a
# query, and the texts a calibration, a gate or a probe embeds.

#: A chunk as `embed_chunks` takes it: the dict its chunker yields, or its
#: text alone where only the text is held (a stored chunk being re-embedded),
#: or — in a pair space only — a `(first, second)` pair already built: an
#: item of the space's calibration set that a check embeds the way it embeds
#: the collection's chunks (the export's challenge, `hold check calibration`;
#: 09 §9.12, amended 2026-10-08).
ChunkLike = dict | str | tuple


#: `layers.chunk_input`, here too: what a caller of `embed_chunks` hands it.
chunk_input = layers_mod.chunk_input


def _kw(timeout: float, runs: set | None, raw: bool) -> dict:
    """The keywords for `_embed_texts`, only where they differ from its
    defaults — a test's stand-in takes the ones it always took."""
    kw: dict = {}
    if timeout != 300:
        kw["timeout"] = timeout
    if runs is not None:
        kw["runs"] = runs
    if raw:
        kw["raw"] = True
    return kw


def _inputs(collection, chunks: list[ChunkLike]) -> list[Item]:
    """Each chunk's encoder input, by its layer's form (09 §9.3).

    A collection with no `pair` layer feeds every chunk its text — every
    collection before version 5, and every text one after. With one, a chunk
    carrying `fields` is the pair layer's: only the `abstract` chunker yields
    them, a pair is admitted only on `abstract`, and a Codex has one chunker
    per layer. A chunk WITHOUT them is refused when the pair layer is the
    only layer, and when it is a bare text: neither can be split back into
    the record's sections, and feeding it as text would put another form's
    vector under the space's id. In a collection of several layers a chunk
    dict without them is another layer's, which is text."""
    layers = layers_mod.layers_for(collection)
    if not any(l.form == "pair" for l in layers):
        if any(isinstance(c, tuple) for c in chunks):
            raise InputFormError(
                f"{getattr(collection, 'name', 'the collection')}: a text pair was "
                f"given, and no layer of this collection feeds the encoder pairs "
                f"(09 §9.3, input forms)")
        return [c if isinstance(c, str) else c["text"] for c in chunks]
    out: list[Item] = []
    for c in chunks:
        if isinstance(c, tuple):
            # a pair already built: a calibration item, not a record's chunk
            first, second = c
            out.append((str(first), str(second)))
            continue
        fields = None if isinstance(c, str) else c.get("fields")
        if fields is not None:
            first, second = fields
            out.append((str(first), str(second)))
        elif isinstance(c, str) or len(layers) == 1:
            raise InputFormError(
                f"{getattr(collection, 'name', 'the collection')}: a chunk of a pair "
                f"layer carries its `fields` (the record's first section, the rest), "
                f"and this one {'is its text alone' if isinstance(c, str) else 'has none'} "
                f"— it cannot be fed in its layer's form (09 §9.3, input forms)")
        else:
            out.append(c["text"])
    return out


def _pin(recipe, *, collection: str | None = None):
    """PROCESSING PINS ITS ENCODER (operator, 2026-10-23: "model eviction
    during processing shall be forbidden"): every chunk and calibration
    embed holds the model in LocalAI for this process, its state before
    restored once the process ends or goes idle (app/model_pins.py). A
    search's query (`embed_query`) does not: a slowdown is acceptable there.
    Never raises; a failed pin call is reported there and the embed goes on.
    A context around the call: in flight, the holder is never idle."""
    from contextlib import nullcontext
    from app import model_pins
    try:
        return model_pins.using(getattr(recipe, "url", None),
                                getattr(recipe, "model", None), "embed",
                                collection=collection)
    except Exception:   # noqa: BLE001 — a safeguard, never a gate
        return nullcontext()


def embed_chunks(collection, chunks: list[ChunkLike], *,
                 recipe: "collections_mod.EmbedRecipe | None" = None,
                 timeout: float = 300, runs: set | None = None,
                 raw: bool = False) -> list[list[float]]:
    """THE way a chunk reaches the encoder: its input built from its layer's
    form (09 §9.3, docs/notes/input-forms.md) — the text for a `text` layer,
    `(first, second)` sent as `input_pairs` for a `pair` one (as the tagged
    pair on a `vega` endpoint). One vector per chunk, in order.

    `collection` is anything `layers.layers_for` reads: a live collection or
    a Codex. `recipe` is its encoder, `collections.recipe_for(collection)`
    unless the caller holds another for the same space (an endpoint under
    test, a recipe built from a Codex). `runs` collects the run each answer
    named (03 §3.3); `raw` returns vectors as the endpoint sent them.

    A pair layer on an endpoint whose api is neither `openai` nor `vega` is
    refused: no other body this client speaks can say a pair."""
    if not chunks:
        return []
    if collection is None:                 # the node's default, as `_conn` reads it
        collection = collections_mod.default_collection()
    if recipe is None:
        recipe = collections_mod.recipe_for(collection)
    with _pin(recipe, collection=getattr(collection, "name", None)):
        return _embed_chunks(collection, chunks, recipe=recipe, timeout=timeout,
                             runs=runs, raw=raw)


def _embed_chunks(collection, chunks, *, recipe, timeout, runs, raw) -> list[list[float]]:
    items = _inputs(collection, list(chunks))
    pairs_at = [i for i, x in enumerate(items) if not isinstance(x, str)]
    if pairs_at and recipe.api not in PAIR_APIS:
        raise InputFormError(
            f"{getattr(collection, 'name', 'the collection')}: a pair layer is fed "
            f"as `input_pairs` in the OpenAI-style body, and this encoder's api is "
            f"{recipe.api!r}")
    if not pairs_at:
        return _embed_texts(items, recipe=recipe, **_kw(timeout, runs, raw))
    out: list = [None] * len(items)
    texts_at = [i for i, x in enumerate(items) if isinstance(x, str)]
    for group in (pairs_at, texts_at):     # never one batch of both (`_body`)
        if group:
            part = _part_runs(runs, len(group))
            vectors = _embed_texts([items[i] for i in group], recipe=recipe,
                                   **_kw(timeout, part, raw))
            for i, v in zip(group, vectors):
                out[i] = v
            _placed(runs, group, part)
    return out


def embed_query(collection, text: str, *,
                recipe: "collections_mod.EmbedRecipe | None" = None,
                timeout: float = 300, runs: set | None = None) -> list[float]:
    """A search's query vector: ONE text through the query side — the query
    encoder where the collection declares one, `space.query.instruction`
    prepended (`_asked`). Queries stay single text in every space: MedCPT's
    query encoder takes one text, and no form a layer declares is a query's."""
    if recipe is None:
        recipe = collections_mod.recipe_for(collection)
    from . import query_trace
    side = _side(recipe, True)
    query_trace.asking(side.url, side.model)         # an admin's question, traced
    kw = _kw(timeout, runs, False)
    try:
        return _embed_texts([text], recipe=recipe, query=True, **kw)[0]
    except EndpointNoRoom:
        # THE CARD REFUSED THE QUESTION'S ENCODER MEMORY (operator, 2026-11-29,
        # "B"): room made by unloading the least recently used idle model —
        # never this question's own — and the query asked ONCE more
        if not _room_made_for(collection, recipe):
            raise
        return _embed_texts([text], recipe=recipe, query=True, **kw)[0]


def _room_made_for(collection, recipe: "collections_mod.EmbedRecipe") -> bool:
    """Room on the query encoder's card after a refusal (model_evict
    `room_for_refused`), the question's other models kept: the mode's chat
    model, the translator, the collection's reranker. Never raises."""
    from . import model_evict
    try:
        side = _side(recipe, True)
        keep = [(model_load.server_of(u), m) for u, m in (
            (config.CHAT_URL, config.CHAT_MODEL), (config.TRANSLATE_URL, config.TRANSLATE_MODEL)) if u and m]
        rr = collections_mod.reranker_used(collection)      # the one this request reranks with
        if rr is not None and rr.url and rr.model:
            keep.append((model_load.server_of(rr.url), rr.model))
        return bool(model_evict.room_for_refused(side.url, side.model, protect=keep).fits)
    except Exception:   # noqa: BLE001 — no room made: the refusal stands
        return False


def embed_calibration(recipe: "collections_mod.EmbedRecipe", texts: list[Item], *,
                      query: bool = False, timeout: float = 300,
                      runs: set | None = None, raw: bool = False,
                      one_at_a_time: bool = False, asked: bool = False) -> list[list[float]]:
    """Inputs that are NOT a collection's chunks, by design: the calibration
    set (09 §9.12) and its query vectors, the gate's batches and fingerprint,
    a backend's probes, a tool's sample. There is no layer to read a form
    from — the encoder is often not yet any collection's — so the caller hands
    each input in the space's form: a text, or for a pair space a
    `(first, second)` pair, sent as `input_pairs` (09 §9.12, amended
    2026-10-08). A batch is all texts or all pairs.

    `query` routes through the query side as a search does, and a query is
    one text in every space: a pair is refused there. `one_at_a_time` sends
    each input alone and returns it as the endpoint did (the fingerprint,
    09 §9.12); `raw` skips unit normalisation.

    `asked`: the texts are ALREADY as the query side receives them — the
    gate and the re-check prefix `space.query.instruction` themselves
    (hold/embedder.run_gate, hold/runs.recheck), as calibration built the
    reference — so it is not prepended again. Until 2026-10-21 it was: every
    query run was gated and re-checked on `instruction + instruction + text`,
    a function no search runs (Perugia: the gate's worst 0.993243 against
    0.997380 over all 512 texts sent once)."""
    if query and any(not isinstance(t, str) for t in texts):
        raise InputFormError("the query side embeds one text in every space; a "
                             "text pair is a document's form (09 §9.3, input forms)")
    from . import model_use
    # NONE OF THIS IS A MODEL'S USE (operator, 2026-11-16; app/model_use.py):
    # the eviction must not take a gate's or a re-check's texts for work
    with model_use.not_work(), _pin(_side(recipe, query)):
        if one_at_a_time:
            return _embed_one_at_a_time(texts, recipe=recipe, query=query,
                                        timeout=timeout, runs=runs, asked=asked)
        kw = _kw(timeout, runs, raw)
        if query:
            kw["query"] = True
            if asked:
                kw["asked"] = True
        return _embed_texts(texts, recipe=recipe, **kw)

def embed_figures(images: list[Item], *, recipe: "collections_mod.EmbedRecipe",
                  runs: set | None = None, timeout: float = 300) -> list[list[float]]:
    """A collection's FIGURES, embedded by its figure side (09 §9.3
    `space.figures`; app/hold/figure_embed.py): each a `vega.tag.Image` with
    no text, the space's document instruction put before it here
    (`_documents`), as the figure reference and the gate made theirs.
    `recipe` is the figure side (`figures_side`); unit-normalised as a
    chunk's vector is. Work, not a check: the model's use counts it."""
    if any(not isinstance(t, vtag.Image) for t in images):
        raise InputFormError("embed_figures embeds figures (vega.tag.Image), nothing else")
    part = _part_runs(runs, len(images))
    try:
        vectors = _embed_texts(list(images), timeout, recipe=recipe, runs=part)
    except EndpointNoRoom:
        # THE CARD REFUSED THE FIGURES MEMORY (München, 2026-12-17: the pass deferred
        # with the card full of idle models; `ask_once_more`'s rule, operator 2026-11-29
        # "B"): room made by unloading the least recently used idle model — a question's
        # own kept — and the group asked ONCE more; no room made, the deferral stands
        if not _room_made_for_figures(recipe):
            raise
        _seen(runs, part)
        part = _part_runs(runs, len(images))     # the answers asked again: their own runs
        vectors = _embed_texts(list(images), timeout, recipe=recipe, runs=part)
    _placed(runs, 0, part)
    return vectors


def _room_made_for_figures(recipe: "collections_mod.EmbedRecipe") -> bool:
    """Room on the figure side's card after a refusal. Never raises."""
    from . import model_evict
    try:
        return bool(model_evict.room_for_refused(recipe.url, recipe.model,
                                                 protect=model_evict.question_models()).fits)
    except Exception:   # noqa: BLE001 — no room made: the refusal stands
        return False


# A document with more chunks than this is not resumed by reading its text
# back — the read would cost more than the re-embedding it saves.
_RESUME_SCAN_MAX = 200_000


class EmbedInterrupted(RuntimeError):
    """Shutdown arrived between slices of one document. Not an error on the
    document: what was written is durable, nothing is marked done, and the
    next run continues from there."""


def _committed_table(db):
    """The vector table, or None while it does not exist yet — including
    while another writer is creating it. `table_names()` lists a table as
    soon as create_table has made its directory, and `open_table()` refuses
    it ("Table 'chunks' was not found") until its first version commits.
    Seen on the node 2026-09-15: on a fresh collection the parallel embed
    stage's first writers raced, and the refusal was recorded as an error on
    a healthy document. Only a reader OUTSIDE the write lock can meet that
    state — inside it the creator has committed. Any other failure to open
    still raises."""
    if TABLE not in db.table_names():
        return None
    try:
        return db.open_table(TABLE)
    except ValueError as e:
        if "was not found" not in str(e):
            raise
        return None

def _np_dtype_of_table(tbl):
    try:
        vt = tbl.schema.field("vector").type.value_type
        if pa.types.is_float16(vt):
            return np.float16
    except Exception:
        pass
    return np.float32

def _np_dtype_of_recipe(recipe):
    return np.float16 if recipe.dtype == "f16" else np.float32

#: a versioned collection's three columns (app/validity.py), int64 beside
#: the vectors: `valid_from`, `valid_to` (YYYYMMDD, OPEN while in force)
#: and `shown`
VALIDITY_COLUMNS = ("valid_from", "valid_to", "shown")


#: 09 §9.6 (amended 2026-11-07, operator: A; docs/notes/pubmed-updatefiles.md
#: §10): the `content_hash` (09 §9.5) of the record a row's vector was computed
#: or admitted for, 16 raw bytes, written in the same commit as the vector;
#: NULL where the writer could not know it, and NULL never matches. LOCAL: no
#: digest, root, signature, attestation or bundle byte reads it — a bundle's
#: `possession.json` already carries the same hash per record (§9.7). It lets a
#: PAIR layer's stored vector be kept for a record whose title and sections did
#: not change (`upsert_book`); a text layer keeps its vectors by text, as before.
SOURCE_COLUMN = "source_hash"
SOURCE_TYPE = pa.binary(16)
#: A LEGACY-format (0.1) table cannot hold a NULL of this type: Lance writes
#: 16 zero bytes in its place, and `IS NOT NULL` counts them (measured
#: 2026-11-07, pylance 9.0.1; formats 2.x keep the NULL). Pubmed's table is
#: legacy, so 16 zero bytes READ AS NULL everywhere (`_sources_of`,
#: `source_bytes`, `SOURCE_PRESENT`): no record's `content_hash` is all zeros,
#: and "NULL never matches" stays true in either format.
NO_SOURCE = bytes(16)
SOURCE_PRESENT = f"{SOURCE_COLUMN} IS NOT NULL AND {SOURCE_COLUMN} != X'{NO_SOURCE.hex()}'"

#: 09 §9.6 (amended 2026-12-17; operator: "Build the run column with the full
#: run id"): the run (03 §3.3, `sha256:` + 64 hex) whose answer computed the
#: row's vector — the `Louise-Run` header's, or the VeGa receipt's for that
#: very input — and, for a vector carried by its text (06 §6.3; a recut, a
#: truncated sister, a figure moved), the run of the row it was carried from.
#: NULL where no run is known: a vector admitted from a peer's bundle or a
#: published archive (its producer's run is its attestation's, 03 §3.5), a row
#: written before the column, a collection not held by run (`_by_run`). LOCAL,
#: as `source_hash`: no digest, root, signature, attestation or bundle byte
#: reads it. What it answers (Legal, 2026-12-17): which engine wrote a stored
#: vector — eurlex5-nemo-1024's 25 of 1,455 chunks one ulp off their sister's
#: could not be traced to a run. A table written before it gains it on its
#: next write (`_writable`).
RUN_COLUMN = "run"
RUN_TYPE = pa.string()
#: the columns a row carries for this node alone, filled or dropped to fit a
#: table written before them (`_conform`, `fit_source`)
LOCAL_COLUMNS = (SOURCE_COLUMN, RUN_COLUMN)


def add_source_column(collection, keys, vals, *, lock_con=None, checkpoint=None,
                      batch_size: int | None = None) -> int:
    """`SOURCE_COLUMN` onto a table written before it, filled by `book_id`
    from `keys` (sorted native ids, int64) -> `vals` (their 16-byte hashes,
    uint8 rows); NULL for every other row. Lance's own schema evolution
    (`LanceDataset.add_columns` with a batch function): new column files per
    fragment, the vectors and every other column untouched, one commit — a
    kill before it leaves the table at its version (measured, pylance
    9.0.1), and `checkpoint` keeps the fragments done for the rerun.
    `batch_size`: the rows read at a time, longer than any fragment's deleted
    head (`vector_index.merge_batch_rows`), else Lance refuses. The rows
    given a source. `hold vectors source-hashes` (app/vector_sources.py)
    is the caller."""
    import lance

    @lance.batch_udf(output_schema=pa.schema([pa.field(SOURCE_COLUMN, SOURCE_TYPE)]),
                     checkpoint_file=str(checkpoint) if checkpoint is not None else None)
    def fill(batch: pa.RecordBatch) -> pa.RecordBatch:
        b = batch.column(BOOK_COLUMN_NAME).to_numpy(zero_copy_only=False)
        n = len(b)
        if len(keys) == 0:
            out = pa.nulls(n, SOURCE_TYPE)
        else:
            j = np.minimum(np.searchsorted(keys, b), len(keys) - 1)
            ok = keys[j] == b
            out = pa.FixedSizeBinaryArray.from_buffers(
                SOURCE_TYPE, n, [None, pa.py_buffer(np.ascontiguousarray(vals[j]).tobytes())])
            if not ok.all():
                out = pc.if_else(pa.array(ok), out, pa.nulls(n, SOURCE_TYPE))
        return pa.RecordBatch.from_arrays([out], names=[SOURCE_COLUMN])

    db = _conn(collection)
    tbl = db.open_table(TABLE)
    # through the writer registration, as every vector write: a compaction
    # waits for this commit
    with _write_lock(lock_con, collection):
        tbl.to_lance().add_columns(fill, read_columns=[BOOK_COLUMN_NAME], batch_size=batch_size)
    if checkpoint is not None:
        Path(checkpoint).unlink(missing_ok=True)
    return db.open_table(TABLE).count_rows(SOURCE_PRESENT)


def fit_source(tbl, rows: list[dict]) -> "list[dict] | pa.Table":
    """Rows for THIS table as to its LOCAL columns (`source_hash`, `run`)
    alone: a key dropped for a table written before its column, NULL where a
    row lacks it — for the writers that add rows of their own shape (genesis,
    the bundle importer); `_conform` does the same within its wider work."""
    return fit_source_for(tbl.schema, rows)


def fit_source_for(schema, rows: list[dict]) -> "list[dict] | pa.Table":
    """`fit_source` against a schema (a table about to be created)."""
    names = set(schema.names)
    fill = [c for c in LOCAL_COLUMNS if c in names]
    if fill:
        rows = [r if all(c in r for c in fill) else dict(r, **{c: None for c in fill if c not in r})
                for r in rows]
    drop = [c for c in LOCAL_COLUMNS if c not in names and rows and c in rows[0]]
    return _without_source(rows, drop) if drop else rows


def _without_source(rows: list[dict], drop=(SOURCE_COLUMN,)) -> "pa.Table":
    """Rows that carry `source_hash` (or `run`), for a table without it, as the Arrow
    table `tbl.add` would make of them, the column dropped: lancedb 0.40
    converts a list of dicts with `pa.Table.from_pylist(rows)` (no schema;
    `_into_pyarrow_reader`) and casts to the table's schema, and an Arrow
    table goes to the same cast. The conversion is done once, here instead
    of there, and the drop is zero-copy: the old-schema write pays no
    per-row copy for the column (measured, 2026-11-07: a dict copy per row
    was +0.8 ms a 1,024-row commit). Keys from the first row, as
    `from_pylist` takes them."""
    return pa.Table.from_pylist(rows).drop_columns(list(drop))


def source_bytes(content_hash) -> bytes | None:
    """A record's `content_hash` (32 hex, as the manifest and the record line
    hold it) as the column's 16 bytes; None for anything else — 16 zero
    bytes included, which a legacy-format table stores for NULL (`NO_SOURCE`)."""
    if isinstance(content_hash, (bytes, bytearray)):
        got = bytes(content_hash) if len(content_hash) == 16 else None
    elif not isinstance(content_hash, str) or len(content_hash) != 32:
        return None
    else:
        try:
            got = bytes.fromhex(content_hash)
        except ValueError:
            return None
    return None if got == NO_SOURCE else got


class ValidityColumnsMissing(RuntimeError):
    """The vector table was written before the collection's validity
    columns existed: it cannot be filtered by validity until rebuilt."""


def _create_table(db, rows):
    """The vector table, created with its first rows; the vector type and
    width are the rows' own. A versioned collection's rows carry its two
    columns, and the table is created with them."""
    dim = len(rows[0]["vector"])
    vt = pa.float16() if rows[0]["vector"].dtype == np.float16 else pa.float32()
    fields = [
        pa.field("id", pa.string()), pa.field("book_id", pa.int64()),
        pa.field("lang", pa.string()), pa.field("seq", pa.int64()),
        pa.field("chapter", pa.string()), pa.field("text", pa.string()),
        pa.field("vector", pa.list_(vt, dim)),
    ]
    if all(c in rows[0] for c in VALIDITY_COLUMNS):
        fields += [pa.field(c, pa.int64()) for c in VALIDITY_COLUMNS]
    # every table made from now on carries `source_hash` (NULL where the
    # writer could not know it); one written before has none and is read and
    # written as before (`_conform`, `_sources_of`)
    fields.append(pa.field(SOURCE_COLUMN, SOURCE_TYPE))
    # and `run` (09 §9.6, amended 2026-12-17), NULL where no run is known
    fields.append(pa.field(RUN_COLUMN, RUN_TYPE))
    rows = [r if all(c in r for c in LOCAL_COLUMNS)
            else dict(r, **{c: None for c in LOCAL_COLUMNS if c not in r}) for r in rows]
    return db.create_table(TABLE, data=rows, schema=pa.schema(fields),
                           storage_options=NEW_TABLE_STORAGE)


def _writable(db, tbl, table: str = TABLE):
    """`tbl`, with `run` (09 §9.6, amended 2026-12-17) if it was written
    before the column: called under the write lock, before the write that
    follows it. Lance's own schema evolution (`LanceDataset.add_columns`):
    on formats 2.x a column with no data file, NULL for every row (~2 ms
    whatever the size); a legacy (0.1) table cannot hold an all-null column
    without data, so there each fragment gets a file of NULLs (measured
    2026-12-17, pylance 9.0.1: 0.06–0.07 s a million rows, pubmed's table).
    No vector, index or other column is touched; the commit is a version of
    its own, logged as this process's and naming no document
    (`_note_own_versions`), so no writer reads it as another's write. The
    table is opened again: a Table opened before the add does not see the
    column and refuses rows that carry it."""
    if RUN_COLUMN in tbl.schema.names:
        return tbl
    before = tbl.version
    ds = tbl.to_lance()
    if str(getattr(ds, "data_storage_version", "0.1")) == "0.1":
        ds.add_columns({RUN_COLUMN: "CAST(NULL AS STRING)"})
    else:
        ds.add_columns(pa.field(RUN_COLUMN, RUN_TYPE))
    tbl = db.open_table(table)
    if table == TABLE:
        _note_own_versions(db.uri, before + 1, tbl.version, ())
    log.info("vector table %s/%s: the `run` column added (version %d -> %d)",
             db.uri, table, before, tbl.version)
    return tbl


def _conform(tbl, rows: list[dict]) -> "list[dict] | pa.Table":
    """Rows shaped for THIS table: a column the table has and a row lacks is
    filled as "current" until synced (app/validity.py). A row that CARRIES the
    validity columns for a table that lacks them is refused
    (ValidityColumnsMissing): the collection declares validity and the table
    was written without it — stripping the columns silently is how
    Normattiva's table grew 40,000 rows no date could filter (2026-10-13);
    the writer defers the document, and `hold vectors validity-columns`
    rebuilds the table with the columns, every vector kept. Rows that carry
    `source_hash` for a table written before it go as one Arrow table with
    the column dropped (`_without_source`): decided once for the batch, no
    copy per row — the hot path of every collection not backfilled."""
    names = set(tbl.schema.names)
    have = set(rows[0]) if rows else set()
    if have <= names and all(c in have for c in VALIDITY_COLUMNS if c in names) \
            and all(c in have for c in LOCAL_COLUMNS if c in names):
        return rows
    if rows and all(c in have for c in VALIDITY_COLUMNS) and not all(c in names for c in VALIDITY_COLUMNS):
        raise ValidityColumnsMissing(_COLUMNS_MISSING)
    validity_missing = [c for c in VALIDITY_COLUMNS if c in names and c not in have]
    extra = have - names
    if extra and extra <= set(LOCAL_COLUMNS) and not validity_missing \
            and all(c in have for c in LOCAL_COLUMNS if c in names):
        # a table written before `source_hash` (every collection's but those
        # backfilled) or `run`: the one difference, decided once for the batch
        return _without_source(rows, sorted(extra))
    from app import validity as validity_mod
    out = []
    for r in rows:
        # `source_hash` is dropped for a table written before it (an old
        # node's, a peer's import): that table keeps no source, and a pair
        # chunk's vector is then never kept — never a wrong one
        r2 = {k: v for k, v in r.items() if k in names}
        if validity_missing:
            defaults = validity_mod.current_columns(int(r["book_id"]))
            for c in validity_missing:
                if c not in r2:
                    r2[c] = defaults[c]
        for c in LOCAL_COLUMNS:
            if c in names and c not in r2:
                r2[c] = None
        out.append(r2)
    return out


_COLUMNS_MISSING = ("the vector table carries no validity columns (written before the collection "
                    "declared validity, or by a writer that passed none): run `hold vectors "
                    "validity-columns <collection>` to add them — nothing is re-embedded")


def sync_columns(book_id: int, columns: dict, collection=None, lock_con=None, *,
                 refuse: bool = False) -> bool:
    """A document's validity columns updated IN PLACE (app/validity.py): the
    embed stage calls it for a document whose every vector was reused and
    so rewrote no row, the maintainer for rows no stage rewrites. False
    when there is no table, or one without the columns — or, with `refuse`
    (the embed stage's way), ValidityColumnsMissing for the latter: a
    document whose rows cannot carry the columns is deferred, never marked
    done over a table no date can filter (2026-10-13)."""
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        for value in vector_parts.route(collection, [book_id], probe=_holds):
            return sync_columns(book_id, columns, vector_parts.view(collection, value), lock_con,
                                refuse=refuse)
        return False
    db = _conn(collection)
    if TABLE not in db.table_names():
        return False
    with _write_lock(lock_con, collection):
        tbl = db.open_table(TABLE)
        if not set(columns) <= set(tbl.schema.names):
            if refuse:
                raise ValidityColumnsMissing(_COLUMNS_MISSING)
            return False
        before = tbl.version
        tbl.update(where=_book_filter(book_id), values={k: int(v) for k, v in columns.items()})
        _note_own_versions(db.uri, before + 1, tbl.version, book_id)
    return True


def add_validity_columns(collection, con, *, lock_con=None, batch_rows: int = 50_000,
                         log=None) -> dict:
    """The repair for a vector table written without the validity columns
    its collection declares (2026-10-13: Normattiva's first 40,112 rows, by
    the batched embed path): the table is rebuilt row for row with the three
    columns read from the manifest's version table, EVERY VECTOR KEPT — RULE
    1, nothing re-embedded — and swapped in under the write lock. The vector
    index, if any, is not carried: `index vector build` recreates it.
    Returns `{rows, documents, versions}`; a table that already carries the
    columns is left alone (`{"rows": n, "unchanged": True}`)."""
    import pyarrow as pa
    from app import validity as validity_mod
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        # each part rebuilt on its own, as one table would be
        outs = [add_validity_columns(v, con, lock_con=lock_con, batch_rows=batch_rows, log=log)
                for v in vector_parts.views(collection)]
        if all(o.get("unchanged") for o in outs):
            return {"rows": sum(o["rows"] for o in outs), "unchanged": True}
        return {"rows": sum(o["rows"] for o in outs), "documents": sum(o.get("documents", 0) for o in outs),
                "versions": max((o.get("versions", 0) for o in outs), default=0), "parts": len(outs)}
    lance_dir = Path(collection.lance_dir)
    tmp = f"{TABLE}__validity"
    live, built, aside = (lance_dir / f"{TABLE}.lance", lance_dir / f"{tmp}.lance",
                          lance_dir / f"{TABLE}.lance.validity-replaced")
    # THE SWAP SETS THE OLD TABLE ASIDE, never drops it before the new one is
    # in (2026-11-07): drop-then-rename left NO table under the collection's
    # name if a stop fell between them — every embedded document with nothing
    # to search — and the next run, finding none, answered "unchanged". A run
    # finds what a stopped one left: the old aside and the rebuilt one built
    # (the first rename happens only once it is complete) — the swap is
    # finished; both in place — the old one goes
    if aside.exists():
        with _write_lock(lock_con, collection):
            if not live.exists() and built.exists():
                os.replace(built, live)
            if live.exists():
                shutil.rmtree(aside)
            else:
                os.replace(aside, live)                 # nothing rebuilt: the old table back
            _dbs.pop(str(collection.lance_dir), None)
    db = _conn(collection)
    if TABLE not in db.table_names():
        return {"rows": 0, "unchanged": True}
    tbl = db.open_table(TABLE)
    if set(VALIDITY_COLUMNS) <= set(tbl.schema.names):
        return {"rows": tbl.count_rows(), "unchanged": True}
    say = log or (lambda _m: None)
    with _write_lock(lock_con, collection):
        if tmp in db.table_names():
            db.drop_table(tmp)
        schema = pa.schema(list(tbl.schema) + [pa.field(c, pa.int64()) for c in VALIDITY_COLUMNS])
        new = None
        rows = 0
        seen: set[int] = set()
        for part in tbl.to_lance().to_batches(batch_size=batch_rows):
            books = part.column("book_id").to_pylist()
            cols = validity_mod.index_columns(con, set(books))
            arrays = {c: pa.array([cols[int(b)][c] for b in books], pa.int64()) for c in VALIDITY_COLUMNS}
            full = pa.RecordBatch.from_arrays(
                list(part.columns) + [arrays[c] for c in VALIDITY_COLUMNS],
                schema=schema)
            if new is None:
                new = db.create_table(tmp, data=pa.Table.from_batches([full]), schema=schema,
                                      storage_options=NEW_TABLE_STORAGE)
            else:
                new.add(pa.Table.from_batches([full]))
            rows += part.num_rows
            seen.update(int(b) for b in books)
            say(f"validity columns: {rows} rows rewritten")
        if new is None:                              # an empty table: recreated with the columns
            new = db.create_table(tmp, schema=schema, storage_options=NEW_TABLE_STORAGE)
        versions = tbl.version
        os.replace(live, aside)                         # aside, not dropped (above)
        os.replace(built, live)
        _dbs.pop(str(collection.lance_dir), None)       # the connection re-reads the directory
        shutil.rmtree(aside)
    return {"rows": rows, "documents": len(seen), "versions": versions}

def _book_filter(book_id) -> str:
    """Build a Lance filter for one document.

    Lance filters are strings, not parameterized statements, so the ONLY safe
    construction is to force the value through int() first. Locally this is
    belt-and-braces (book_id comes from int(row["native_id"])), but the bundle
    import path derives it from a uid inside an attacker-supplied header, and a
    filter string is the wrong place to discover that.
    """
    return f"book_id = {int(book_id)}"

def chunk_text_hash(text: str) -> bytes:
    """The chunk hash of 06 §6.3 — BLAKE2b-128 of the chunk's text.

    The SAME digest `hold/records.chunks_root` folds into the snapshot, so
    "the hashes of the chunks it already holds" means one thing on this
    node whichever side asks.
    """
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()


def _written_chunks(db, book_id: int) -> dict[str, dict]:
    """id -> {"text", "vector"} for the vectors this document already has.

    Reading the TEXT back is what makes a resume exact: chunk ids are
    positional (`{uid}:{seq}:{version}`, chunking.py), so an id alone
    cannot say whether the vector behind it still belongs to the current
    text. Reading the VECTOR back is what makes 06 §6.3's carry-over
    possible: a chunk whose text survived an edit keeps its vector under
    whatever id it now has, and never reaches the encoder again.
    """
    if TABLE not in db.table_names():
        return {}
    try:
        tbl = db.open_table(TABLE)
        cols = ["id", "text", "vector"] + _local_select(tbl)
        at = (tbl.search().where(_book_filter(book_id))
              .select(cols).limit(_RESUME_SCAN_MAX).to_arrow())
        return {i: {"text": t, "vector": v, SOURCE_COLUMN: src, RUN_COLUMN: run}
                for (i, t, v), src, run in zip(_held_columns(at), _sources_of(at), _runs_of(at))}
    except Exception:   # noqa: BLE001 — a resume is an optimisation
        return {}


def _source_select(tbl) -> list[str]:
    """`[SOURCE_COLUMN]` for a table that has it, `[]` for one written
    before it. One `tbl.schema` call (measured 2026-11-07, an old table at
    300 fragments: +0.15 ms median on a 28 ms read of one document). Read
    without a projection instead, the column's presence would come free
    with the answer, but the read was +4.8 ms; a memo per table would go
    stale across `hold vectors source-hashes`, which runs in another
    process."""
    return [SOURCE_COLUMN] if SOURCE_COLUMN in tbl.schema.names else []


def _local_select(tbl) -> list[str]:
    """`_source_select` for every LOCAL column the table has (`source_hash`,
    `run`), in one `tbl.schema` call."""
    names = tbl.schema.names
    return [c for c in LOCAL_COLUMNS if c in names]


def _runs_of(at: "pa.Table") -> list:
    """Each row's `run` of a read; all None for a read of a table without
    the column."""
    if RUN_COLUMN not in at.schema.names:
        return [None] * at.num_rows
    return [r or None for r in at.column(RUN_COLUMN).to_pylist()]


def _sources_of(at: "pa.Table") -> list:
    """Each row's `source_hash` (16 bytes or None) of a read; all None for a
    read of a table without the column. 16 zero bytes, a legacy-format
    table's NULL, read as None (`NO_SOURCE`)."""
    if SOURCE_COLUMN not in at.schema.names:
        return [None] * at.num_rows
    return [None if v == NO_SOURCE else v for v in at.column(SOURCE_COLUMN).to_pylist()]


def record_chunk_hashes(con, book_id: int, chunks) -> None:
    """The hash of every chunk text this document holds a vector for, in the
    manifest's `chunk_hashes` (06 §6.3, amended 2026-10-12): what lets a
    later version of the same Work carry those vectors instead of embedding
    the same articles again (`cross_carry`). One holder per hash is enough,
    so a text two documents share names whichever wrote last."""
    rows = [(chunk_text_hash(c["text"]), c["id"], int(book_id))
            for c in chunks if _reusable(c)]
    con.execute("DELETE FROM chunk_hashes WHERE native_id=?", (int(book_id),))
    if rows:
        con.executemany("INSERT OR REPLACE INTO chunk_hashes(text_hash, chunk_id, native_id) "
                        "VALUES(?,?,?)", rows)


def cross_carry(con, collection, chunks, carry: dict, *, exclude_book: int,
                runs: dict | None = None) -> int:
    """06 §6.3 (amended 2026-10-12, RULE 1): in a versioned collection a
    chunk whose TEXT another record already holds a vector for is carried
    under its new id, never embedded again — a space is a function from
    cleaned text to vectors (02 §2.4), so the same text has one vector.
    Extends `carry` (hash -> vector) and returns how many it added; `runs`,
    when given, gets hash -> the run of each vector carried (09 §9.6's
    `run`, the holder's row's). The
    lookup is the manifest's hash table, then `vectors_by_chunk_id`, which
    reads by `book_id`: bounded by this document's chunks, never by the
    corpus."""
    want: dict[bytes, dict] = {}
    for c in chunks:
        if not _reusable(c):
            continue
        h = chunk_text_hash(c["text"])
        if h not in carry:
            want[h] = c
    if not want:
        return 0
    found: dict[bytes, str] = {}
    hashes = list(want)
    for i in range(0, len(hashes), 500):
        part = hashes[i:i + 500]
        marks = ",".join("?" for _ in part)
        for r in con.execute(f"SELECT text_hash, chunk_id FROM chunk_hashes "
                             f"WHERE text_hash IN ({marks}) AND native_id<>?",
                             [*part, int(exclude_book)]):
            found[bytes(r[0])] = r[1]
    if found:
        current = _current_holders(con, found.values())
        found = {h: cid for h, cid in found.items() if _uid_of_chunk(cid) in current}
    if not found:
        return 0
    held = _by_chunk_id(list(found.values()), collection, with_text=True,
                        with_run=runs is not None)
    n = 0
    for h, cid in found.items():
        got = held.get(cid)
        if got is not None and chunk_text_hash(got[0]) == h:
            carry[h] = got[1]
            if runs is not None:
                runs[h] = got[2]
            n += 1
    return n


def _uid_of_chunk(chunk_id: str) -> str:
    """`{uid}:{seq}:{version}` -> `uid` (app/chunking.py)."""
    return chunk_id.rsplit(":", 2)[0]


def _current_holders(con, chunk_ids) -> set[str]:
    """Of the documents holding these chunks, the uids whose own vectors are
    current — the ones `may_reuse` would let keep them (amended 2026-10-21).
    `chunk_hashes` names whichever document wrote a text last and says
    nothing of the run that made its vector: after `hold vectors reembed`,
    or an EMBED_VERSION bump, every holder still points at a vector being
    replaced, and carrying one would mark a document re-embedded with the
    old run's bytes. By uid, the manifest's primary key: bounded by this
    document's chunks."""
    uids = sorted({_uid_of_chunk(c) for c in chunk_ids})
    out: set[str] = set()
    for i in range(0, len(uids), 500):
        part = uids[i:i + 500]
        marks = ",".join("?" for _ in part)
        for uid, version in con.execute(
                f"SELECT uid, embed_version FROM documents WHERE uid IN ({marks})", part):
            if may_reuse({"embed_version": version}):
                out.add(uid)
    return out


def _held_columns(at: "pa.Table"):
    """(id, text, vector) per row of a read, the vector a numpy row of the
    table's own type — never a Python list. Measured on 128 documents of 130
    chunks at dim 1024 (2026-10-09): `to_list()` took 4,485 ms, nearly all
    of it boxing 17 million floats one by one; the same read without the
    vector column, 27 ms. A kept vector's bytes are the stored bytes either
    way (`_rows_for` casts it to the table's dtype)."""
    if at.num_rows == 0:
        return zip((), (), ())
    col = at.column("vector").combine_chunks()
    vectors = col.flatten().to_numpy(zero_copy_only=False).reshape(
        at.num_rows, col.type.list_size)
    return zip(at.column("id").to_pylist(), at.column("text").to_pylist(), vectors)


def vectors_by_chunk_id(chunk_ids, collection=None) -> dict[str, list]:
    """The stored vectors for these chunk ids, keyed on the id.

    FILTERED ON `book_id`, NOT ON `id`, and the difference is the whole
    reason this is a function rather than a one-liner at the call site.
    `book_id` carries the BTREE index every write already depends on
    (`vector_index.build_scalar`); `id` carries none, so an `id IN (…)`
    over a 91-million-row table is a full scan that reads like a filter.
    The ids asked for are narrowed in Python afterwards, over the rows of
    a handful of documents rather than of a corpus.

    A chunk id is `{uid}:{seq}:{version}` and `uid` is
    `{source}:{native_id}` (app/chunking.py), so the document a chunk
    belongs to is two fields off the right — no manifest lookup needed,
    which also means this works for a chunk whose document row has since
    been deleted.
    """
    return _by_chunk_id(chunk_ids, collection)


def _by_chunk_id(chunk_ids, collection=None, *, with_text: bool = False,
                 with_run: bool = False) -> dict:
    """`vectors_by_chunk_id`'s read: id -> vector, or, `with_text`, id ->
    (text, vector) — what `cross_carry` needs to see that a holder's row
    still holds the text its hash was recorded for — and, `with_run` too,
    id -> (text, vector, run): the run the carried vector keeps."""
    ids = list(chunk_ids)
    if not ids:
        return {}
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        by_book: dict[int, list[str]] = {}
        for cid in ids:
            b = vector_parts.book_of_chunk(cid)
            if b is not None:
                by_book.setdefault(b, []).append(cid)
        out: dict = {}
        for value, books_ in vector_parts.route(collection, by_book, probe=_holds).items():
            out.update(_by_chunk_id([c for b in books_ for c in by_book.get(b, ())],
                                    vector_parts.view(collection, value), with_text=with_text,
                                    with_run=with_run))
        return out
    books: set[int] = set()
    for cid in ids:
        parts = cid.rsplit(":", 2)
        if len(parts) != 3:
            continue
        try:
            books.add(int(parts[0].rsplit(":", 1)[-1]))
        except ValueError:
            continue
    if not books:
        return {}
    db = _conn(collection)
    if TABLE not in db.table_names():
        return {}
    want = set(ids)
    wanted = pa.array(sorted(want), type=pa.string())
    out: dict = {}
    tbl = db.open_table(TABLE)
    columns = ["id", "text", "vector"] if with_text else ["id", "vector"]
    if with_run:
        columns += [c for c in _local_select(tbl) if c == RUN_COLUMN]
    # In batches: the predicate is a literal string, so a very large IN
    # list is a very large query, and Lance parses it per call.
    books_list = sorted(books)
    for i in range(0, len(books_list), 500):
        chunk = ",".join(str(b) for b in books_list[i:i + 500])
        try:
            rows = (tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({chunk})",
                                       prefilter=True)
                    .select(columns).limit(_RESUME_SCAN_MAX).to_arrow())
        except Exception:                       # noqa: BLE001
            return out
        # The ids are kept in Arrow before any row becomes Python: the
        # filter returns every chunk of 500 books (gutenberg's: ~65,000
        # rows of 2,560 floats), and turned into lists first they took
        # 8 GB to give back a few (the bakeoff's pool, 2026-11-02, OOM).
        rows = rows.filter(pc.is_in(rows.column("id"), value_set=wanted))
        for r in rows.to_pylist():
            v = list(r["vector"])
            if with_run:
                out[r["id"]] = (r["text"], v, r.get(RUN_COLUMN) or None)
            else:
                out[r["id"]] = (r["text"], v) if with_text else v
    return out


#: The column `vectors_by_chunk_id` filters on. Named here rather than
#: imported from `vector_index` so this module keeps no dependency on it.
BOOK_COLUMN_NAME = "book_id"


def books_with_vectors(native_ids, collection=None, *, strict: bool = False,
                       batch: int = 200) -> set[int]:
    """Of these documents (their `book_id`s), the ones with at least one
    vector here — the indexed `book_id` filter, the `book_id` column alone,
    no chunk id derived. The holder pass asks this BEFORE it chunks a
    part's documents: chunking whole books in pure Python to learn that
    nothing of them is held cost Perugia 9.5 minutes a pass (2026-10-19).

    `strict` (2026-11-07), for a caller that WRITES on a "holds nothing"
    answer — the version reset of a document whose vectors are gone
    (`hold.carry`, `louise dev superseded-repair`): a store that cannot
    answer RAISES, never reads as empty. The holder pass's wrong "nothing"
    costs a part bundled again; theirs would zero the version of a
    document that still holds vectors, and `may_reuse` would then keep
    them. `batch`: book ids per `book_id IN (…)` query. The answer is read
    as Arrow, the one column, never as a dict a row."""
    books = sorted({int(b) for b in native_ids})
    if not books:
        return set()
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        found: set[int] = set()
        placed = vector_parts.values_of_books(collection, books)
        lost = [b for b, v in placed.items() if v is None]
        groups: dict[str, list[int]] = {}
        for b, v in placed.items():
            if v is not None:
                groups.setdefault(v, []).append(b)
        for value in vector_parts.values(collection):
            part = vector_parts.view(collection, value)
            ask = groups.get(value, []) + lost      # an unplaced book may be in any part
            if ask:
                found |= books_with_vectors(ask, part, strict=strict, batch=batch)
        return found
    db = _conn(collection)
    if TABLE not in db.table_names():
        return set()
    tbl = db.open_table(TABLE)
    out: set[int] = set()

    def _ask(part: list[int]) -> None:
        if not part:
            return
        try:
            got = (tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({','.join(str(b) for b in part)})",
                                      prefilter=True)
                   .select([BOOK_COLUMN_NAME]).limit(_RESUME_SCAN_MAX).to_arrow())
        except Exception:                       # noqa: BLE001 — a store that cannot answer holds nothing
            if strict:
                raise
            return
        found = {int(b) for b in got.column(BOOK_COLUMN_NAME).unique().to_pylist()}
        if got.num_rows >= _RESUME_SCAN_MAX and len(part) > 1:
            # the answer was cut: ask in halves until every book is seen
            _ask(part[:len(part) // 2])
            _ask(part[len(part) // 2:])
            return
        out.update(found)
    step = max(1, int(batch))
    for i in range(0, len(books), step):
        _ask(books[i:i + step])
    return out


@dataclass
class EmbedCounts:
    """What one write took from the encoder and what it kept (RULE 1).
    `embedded` chunks went to the encoder; `reused` kept a stored vector —
    by (id, text) or, on a recut, by text hash (06 §6.3); `chars` are the
    embedded chunks' only, so a throughput figure never counts a reused
    chunk as encoder work (the reason `stats.record_fetch` skips adopted
    files)."""
    embedded: int = 0
    reused: int = 0
    #: of `reused`, those carried from ANOTHER record's vector (06 §6.3,
    #: amended 2026-10-12)
    crossed: int = 0
    chars: int = 0

    def add(self, other: "EmbedCounts") -> None:
        self.embedded += other.embedded
        self.reused += other.reused
        self.chars += other.chars


def may_reuse(row) -> bool:
    """May this document keep the vectors it already holds? Only when they
    were made at the CURRENT `EMBED_VERSION`: a document last embedded at
    another version is selected precisely so that its vectors are made
    again, and reusing them by (id, text) would mark it current having
    computed nothing. 0 is a document never completed — what it holds is an
    interrupted embedding's slices, which the resume exists to keep. A row
    that does not carry the column cannot show its version: no reuse."""
    try:
        version = row["embed_version"]
    except (KeyError, IndexError):
        return False
    return not version or int(version) == config.EMBED_VERSION


#: The `embed_version` of a document whose vectors must be made again by the
#: encoder that serves its collection now (`hold vectors reembed`): below
#: every real version, so the embed stage's version walk (`embed_version<?`)
#: selects it and `may_reuse` keeps nothing of it — and not 0, which
#: `may_reuse` reads as "never completed" and resumes.
REPLACED_VERSION = -1


def mark_for_reembed(con, *, window: int = 50_000) -> int:
    """Every embedded document of this manifest marked REPLACED_VERSION;
    returns how many. In rowid windows, one BEGIN IMMEDIATE each, so the
    worker's writes interleave — a 40M-row manifest is never one long
    write. The vectors keep serving search until each document's are
    replaced; marking again starts the re-embed over."""
    top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
    n = 0
    for start in range(0, top, window):
        con.execute("BEGIN IMMEDIATE")
        try:
            cur = con.execute("UPDATE documents SET embed_version=? "
                              "WHERE rowid>? AND rowid<=? AND embed_done=1",
                              (REPLACED_VERSION, start, start + window))
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        n += cur.rowcount
    return n


def _reusable(chunk: dict) -> bool:
    """Can a stored row stand for this chunk BY ITS TEXT? Only a TEXT-form
    chunk: the stored row keeps its text, and a pair layer's vector is made
    from its `fields`, which the row does not keep and the text does not
    determine — `chunk_abstract` joins the sections' bodies, so ("A",
    "B\\n\\nC") and ("A\\n\\nB", "C") cut to one text and two pairs (09 §9.3).
    A pair chunk is kept by its record instead (`_kept`)."""
    return chunk.get("fields") is None


def chunk_source(chunks) -> bytes | None:
    """The `source_hash` of a document's chunks: the record's `content_hash`
    the loader put on each (`layers.with_source`), when every chunk carries
    the same one; None otherwise."""
    got = {c.get("source") for c in chunks}
    if len(got) != 1:
        return None
    return source_bytes(next(iter(got)))


def _kept(chunk: dict, stored: dict, source: bytes | None) -> bool:
    """May the stored row stand for this chunk? Its text is the chunk's, and
    for a PAIR chunk (`fields`) the row was made for this very record: its
    `source_hash` is the current record's `content_hash` (06 §6.3's reuse,
    amended 2026-11-07, operator: A). Equal `content_hash` means equal title
    and sections, so equal fields; a NULL on either side never matches."""
    if stored.get("text") != chunk["text"]:
        return False
    if _reusable(chunk):
        return True
    return source is not None and stored.get(SOURCE_COLUMN) == source


def upsert_book(book_id: int, lang: str, chunks: list[dict], collection=None,
                lock_con=None, stop=None, *, held: "HeldRead | None" = None,
                sink: "PendingWrites | None" = None, reuse: bool = True,
                counts: "EmbedCounts | None" = None, columns: dict | None = None,
                given: dict | None = None) -> int:
    """Write one document's vectors, delete-then-insert (invariant 2),
    INCREMENTALLY and resumably.

    Why not in one shot, as this used to do. A document is one unit of work,
    but a document is not a bounded amount of work: measured live, gutenberg
    4656 is a 21 MB book that chunks into 5,335 pieces, and at this
    endpoint's ~3.6 s per chunk that is 5.3 HOURS inside a single call. The
    old shape embedded every chunk into memory and wrote once at the end, so
    every restart in those 5.3 hours threw the whole thing away — four
    restarts in one afternoon meant the GPU produced nothing that survived,
    while `embed_done` never moved and every rate on the Stats page read
    zero. It also broke invariant 2's promise that SIGTERM finishes the
    current unit in bounded time, and CLAUDE.md's own rule that the unit is
    "a document where that is possible, smaller where it is not".

    So the vectors land in slices of EMBED_SLICE_CHUNKS, and a re-run
    reuses what is already there. The resume is exact rather than
    optimistic: a stored chunk counts as done only when its text is
    byte-identical to what the chunker produces now. If anything already
    stored does NOT match the current chunking — the document changed, or
    it shrank — the whole document's rows are deleted and it is rebuilt,
    which is the old behaviour and the safe one.

    `embed_done` is still marked by the caller, only after this returns, so
    a partially embedded document simply runs again (invariant 2).

    `lock_con`, when given, is a manifest connection used to serialize the
    delete+add pair against other processes — see app/bundles/writer_lock.py.
    It is optional so existing single-writer callers are unaffected, but the
    worker passes it, because a lock only the importer respects protects
    nothing. The lock is now taken per SLICE, so it is also held for far
    shorter stretches than before.

    `stop`, when given, is checked between slices: the work already written
    stays written and the document resumes on the next run.

    `held` and `sink` are the parallel embed stage's, and exist for what a
    SMALL document costs. Measured on pubmed (2026-09-15): reading what one
    abstract already held took 503 ms, its commit 37 ms, the encoder 32 ms;
    and each one-document commit left a fragment every later read scans.
    `held` is that read made once for a group of documents (`held_chunks`);
    with `sink`, a document that fits one slice leaves its rows there and
    the caller commits a batch of them at once (`write_pending`), marking
    them done only after. A longer document still writes its own slices.

    REUSE (RULE 1). A document whose file changed and whose chunks did not
    — Project Gutenberg regenerates its files: 23,718 books reset on
    2026-10-09 — finds every chunk here by (id, text) and returns without
    an encoder call or a write. `reuse=False` (the caller's `may_reuse`:
    the stored vectors are another EMBED_VERSION's) keeps nothing: the
    stored rows go and every chunk is embedded. A pair layer's chunk is
    never reused (`_reusable`). `counts`, when given, is told how many
    chunks were embedded and how many kept.
    """
    if not chunks:
        return 0
    collection = _coll(collection)
    if vector_parts.ensure_split(collection):
        part = _part_for_write(collection, book_id, lang)
        return upsert_book(book_id, lang, chunks, part, lock_con, stop, held=held, sink=sink,
                           reuse=reuse, counts=counts, columns=columns, given=given)
    recipe = collections_mod.recipe_for(collection)
    db = _conn(collection)
    if held is None:
        existing = _committed_table(db)
        dtype = (_np_dtype_of_table(existing) if existing is not None
                 else _np_dtype_of_recipe(recipe))
        # The version the read below is judged against, taken BEFORE it: a
        # commit between the two is only checked when it need not have been.
        seen = existing.version if existing is not None else 0
        have = _written_chunks(db, book_id)
    else:
        dtype = held.dtype if held.dtype is not None else _np_dtype_of_recipe(recipe)
        seen = held.seen_of(book_id)
        have = held.of(book_id)
    source = chunk_source(chunks)
    wanted = {c["id"]: c for c in chunks} if reuse else {}
    done = {i for i, r in have.items() if i in wanted and _kept(wanted[i], r, source)}
    # Anything stored that is not a byte-exact chunk of the CURRENT document
    # means the document changed under us: the stored rows are positional and
    # now stale, so they go. What does NOT have to go is the WORK behind
    # them.
    rebuild = bool(set(have) - done)
    carry: dict[bytes, object] = {}
    # the run of each carried vector, by the same hash (09 §9.6's `run`):
    # a vector carried by its text keeps the run that computed it
    carry_runs: dict[bytes, str | None] = {}
    if rebuild:
        # 06 §6.3: "its vectors are carried over BY CHUNK HASH, never by
        # chunk id: the peer maps the hashes of the chunks it already holds
        # for that record to their vectors, and every recut chunk whose
        # hash is in that map keeps its vector under whatever id it now
        # has." The map is local and rebuilt from what this peer holds, so
        # nothing new travels.
        #
        # Matching by id could not work and the spec says why: `seq` is a
        # position, so inserting one paragraph at the top of an article
        # shifts the id of every chunk after it while changing the text of
        # none of them. Measured on a 71-chunk article: an inserted
        # paragraph left 70 texts byte-identical and 0 (id, text) pairs
        # intact, so every chunk was re-embedded to learn what it already
        # knew — 73 encoder calls where 3 were needed.
        if reuse:
            for r in have.values():
                h = chunk_text_hash(r["text"])
                carry[h] = r["vector"]
                carry_runs[h] = r.get(RUN_COLUMN)
        done = set()
    if given:
        # `given`: chunk_id -> vector from an accepted bundle held here that
        # holds this record as it is now (app/share/possession.py
        # `held_vectors`): carried like a held text, never sent to the encoder
        # (Perugia, 2026-10-23: 12,921 such chunks embedded again)
        for c in chunks:
            v = given.get(c["id"])
            if v is not None and _reusable(c):
                carry.setdefault(chunk_text_hash(c["text"]), v)
    todo = [c for c in chunks if c["id"] not in done]
    if counts is not None:
        counts.reused += len(done)
    from app import validity as validity_mod
    versioned = lock_con is not None and validity_mod.declared(collection) is not None
    if not todo:
        if versioned:
            record_chunk_hashes(lock_con, book_id, chunks)
        return len(chunks)          # already complete; nothing to embed
    if versioned:
        # 06 §6.3 (amended 2026-10-12): the articles this version shares with
        # another version of its Work keep their vectors — also when this
        # document may not keep its OWN (amended 2026-10-21, a re-embed):
        # `cross_carry` takes a text only from a holder whose vectors are
        # current, so what it carries is what the encoder would make now
        crossed = cross_carry(lock_con, collection, todo, carry, exclude_book=int(book_id),
                              runs=carry_runs)
        if counts is not None and crossed:
            counts.crossed += crossed
    if sink is not None and len(todo) <= config.EMBED_SLICE_CHUNKS:
        # one slice: embedded here, committed with the rest of its batch
        sink.put(PendingDoc(int(book_id),
                            _rows_for(book_id, lang, todo, recipe, carry, dtype,
                                      collection, counts, columns, source=source,
                                      carry_runs=carry_runs),
                            purge=rebuild, seen=seen))
        if versioned:
            record_chunk_hashes(lock_con, book_id, chunks)
        return len(todo) + len(done)

    written = 0
    purge = rebuild
    for start in range(0, len(todo), config.EMBED_SLICE_CHUNKS):
        part = todo[start:start + config.EMBED_SLICE_CHUNKS]
        rows = _rows_for(book_id, lang, part, recipe, carry, dtype, collection, counts, columns,
                         source=source, carry_runs=carry_runs)

        with _write_lock(lock_con, collection):
            # existence re-checked INSIDE the lock: the pre-lock check picked
            # the dtype, but two concurrent FIRST writers (the parallel embed
            # stage on a fresh collection) would otherwise both see "missing"
            # and race create_table — caught by test_worker_parallel_embed
            # before it could happen live
            if TABLE in db.table_names():
                tbl = _writable(db, db.open_table(TABLE))
                before = tbl.version
                if purge:
                    # once, and only when the document must be rebuilt: the
                    # slices that follow are additions to a document whose
                    # remaining rows were verified byte-identical above
                    tbl.delete(_book_filter(book_id))
                    purge = False
                elif _unexplained_since(db.uri, seen, before, book_id):
                    # the read above is stale: something this process cannot
                    # account for may have written this document since
                    _drop_clashing(tbl, book_id, [r["id"] for r in rows])
                tbl.add(_conform(tbl, rows))
                seen = tbl.version
                _note_own_versions(db.uri, before + 1, seen, book_id)
            else:
                try:
                    tbl = _create_table(db, rows)
                    purge = False
                    before = 0
                except ValueError:
                    # lost a create race despite the lock (a writer without
                    # lock_con, or a cross-process writer between our check
                    # and create) — converge on the append path; that writer
                    # is by definition one this process cannot account for
                    tbl = _writable(db, db.open_table(TABLE))
                    before = tbl.version
                    if purge:
                        tbl.delete(_book_filter(book_id))
                        purge = False
                    else:
                        _drop_clashing(tbl, book_id, [r["id"] for r in rows])
                    tbl.add(_conform(tbl, rows))
                seen = tbl.version
                _note_own_versions(db.uri, before + 1, seen, book_id)
        written += len(rows)
        if stop is not None and stop.is_set() and start + len(part) < len(todo):
            # SIGTERM between slices. The slices already written STAY
            # written, but this document is not finished — and returning
            # normally here would let the caller mark it embed_done, which
            # is the one outcome that loses data. Raising is what keeps
            # invariant 2 honest: the caller treats it as a deferral, the
            # document keeps embed_done=0, and the next run resumes from the
            # vectors on disk.
            raise EmbedInterrupted(
                f"stopped after {written} of {len(todo)} chunks; "
                f"the document resumes from what is already written")
    if versioned:
        record_chunk_hashes(lock_con, book_id, chunks)
    return written + len(done)


def _by_run(collection) -> bool:
    """Is this a collection whose writes are held to a validated run (03
    §3.3)? From Codex version 3; every older collection is untouched."""
    codex = getattr(collection, "codex", None)
    if codex is None:
        return False                   # the common case: no import, no lookup
    from .hold.codex import ENGINE_VERSION
    return getattr(codex, "version", 0) >= ENGINE_VERSION


def _rows_for(book_id: int, lang: str, part: list[dict], recipe, carry: dict,
              dtype, collection=None, counts: "EmbedCounts | None" = None,
              columns: dict | None = None, *, source: bytes | None = None,
              carry_runs: dict | None = None) -> list[dict]:
    """One slice's rows. Embedding happens OUTSIDE the lock: it is the slow
    part, it touches the network, and holding a cross-process write lock
    across it would serialize every writer on the slowest endpoint call.
    Only the chunks whose TEXT this peer does not already hold reach the
    encoder. The rest are carried at their new ids for free.

    A VERSION-3 COLLECTION'S ROWS LEAVE HERE ONLY IF EVERY ANSWER NAMED A
    VALIDATED RUN (03 §3.3: "checked on every answer, before the write").
    Here, because every write of the worker's — a slice of a long document,
    a small one left in the sink — is made of rows built here, so there is
    no second path to forget. The check is a lookup, inside no lock and no
    transaction; it raises, and the caller defers the document untouched.

    EACH ROW NAMES ITS RUN (09 §9.6 `run`, amended 2026-12-17): the run of
    the answer that computed its vector (`RunsOf`), or, carried by its text,
    the run of the row it was carried from (`carry_runs`); None where no run
    is known — a collection not held by run asks for none."""
    # a pair chunk is never carried: its vector is its fields', not its text's
    fresh = [c for c in part
             if not _reusable(c) or chunk_text_hash(c["text"]) not in carry]
    runs_of: dict[str, str | None] = {}
    if fresh and _by_run(collection):
        from . import run_check                  # it imports this module
        seen = RunsOf(len(fresh))
        try:
            vectors = embed_chunks(collection, fresh, recipe=recipe, runs=seen)
        except ReceiptRefused:
            # refused before its run could be checked (VeGa): forgotten as
            # `check_write` forgets a refusal, so the endpoint is asked again
            run_check.forget(collection)
            raise
        run_check.check_write(collection, recipe, seen)
        runs_of = {c["id"]: seen.run_of(j) for j, c in enumerate(fresh)}
    else:
        vectors = embed_chunks(collection, fresh, recipe=recipe) if fresh else []
    embedded = {c["id"]: vectors[j] for j, c in enumerate(fresh)}
    carry_runs = carry_runs or {}
    if counts is not None:                   # after the answers, never before
        counts.embedded += len(fresh)
        counts.reused += len(part) - len(fresh)
        counts.chars += sum(len(c["text"]) for c in fresh)
    return [{
        "id": c["id"], "book_id": book_id, "lang": lang or "und",
        "seq": c["seq"], "chapter": c["chapter"] or "",
        "text": c["text"],
        "vector": np.asarray(
            embedded[c["id"]] if c["id"] in embedded
            else carry[chunk_text_hash(c["text"])], dtype=dtype),
        # the record this vector was made (or, carried by its text, kept) for
        SOURCE_COLUMN: source,
        # the run that computed it, here or where it was carried from
        RUN_COLUMN: (runs_of.get(c["id"]) if c["id"] in embedded
                     else carry_runs.get(chunk_text_hash(c["text"]))),
        **({k: int(v) for k, v in columns.items()} if columns else {}),
    } for c in part]


@dataclass(frozen=True)
class HeldRead:
    """What a group of documents already holds in the vector table, read
    once for the group (`held_chunks`). `seen` is the table version the
    read is judged against, and `dtype` the table's vector type, None while
    there is no table."""
    by_book: dict
    seen: int
    dtype: object = None
    #: a split collection's read: each document's PART version (its own
    #: table's), which `seen` cannot be for documents in several parts
    seen_by_book: dict | None = None

    def of(self, book_id) -> dict:
        return self.by_book.get(int(book_id), {})

    def seen_of(self, book_id) -> int:
        if self.seen_by_book is not None:
            return self.seen_by_book.get(int(book_id), 0)
        return self.seen


def held_chunks(collection, book_ids) -> HeldRead:
    """`_written_chunks` for a whole group of documents, in one read.

    It costs about the same for a hundred documents as for one: the time
    goes on the fragments the book_id index does not cover yet, which a
    read scans whatever it asks for (pubmed, 2026-09-15: 697 ms at 3,559
    fragments, 918 ms at 3,972). Raises when the table cannot be read, or
    when the group holds more rows than one read returns: an incomplete
    answer would read as "not written yet" and store chunks twice."""
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        by_book: dict = {}
        seen_by_book: dict[int, int] = {}
        dtype = None
        for value, books in vector_parts.route(collection, book_ids).items():
            got = held_chunks(vector_parts.view(collection, value), books)
            by_book.update(got.by_book)
            seen_by_book.update({int(b): got.seen for b in books})
            dtype = dtype if dtype is not None else got.dtype
        return HeldRead(by_book, 0, dtype, seen_by_book)
    db = _conn(collection)
    tbl = _committed_table(db)
    if tbl is None:
        return HeldRead({}, 0, None)
    seen = tbl.version
    by_book: dict[int, dict[str, dict]] = {}
    ids = sorted({int(b) for b in book_ids})
    cols = ["id", "book_id", "text", "vector"] + _local_select(tbl)     # once a call
    for i in range(0, len(ids), 500):
        part = ",".join(str(b) for b in ids[i:i + 500])
        at = (tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({part})", prefilter=True)
              .select(cols)
              .limit(_RESUME_SCAN_MAX).to_arrow())
        if at.num_rows >= _RESUME_SCAN_MAX:
            raise RuntimeError(f"{at.num_rows} stored rows for {len(ids[i:i + 500])} "
                               f"documents: more than one read returns")
        books = at.column("book_id").to_pylist() if at.num_rows else []
        for book, (cid, text, vector), src, run in zip(books, _held_columns(at), _sources_of(at),
                                                       _runs_of(at)):
            by_book.setdefault(int(book), {})[cid] = {"text": text, "vector": vector,
                                                      SOURCE_COLUMN: src, RUN_COLUMN: run}
    return HeldRead(by_book, seen, _np_dtype_of_table(tbl))


@dataclass
class PendingDoc:
    """One document's rows, embedded and not yet written."""
    book_id: int
    rows: list
    purge: bool       # rebuilt: its stored rows go first
    seen: int         # the version its read of held rows was judged against


class PendingWrites:
    """Where `upsert_book(..., sink=)` leaves a one-slice document's rows;
    `write_pending` commits a batch of them. The parallel stage's workers
    put, its main thread takes."""

    def __init__(self):
        self._docs: dict[int, PendingDoc] = {}
        self._lock = threading.Lock()

    def put(self, doc: PendingDoc) -> None:
        with self._lock:
            self._docs[doc.book_id] = doc

    def holds(self, book_id) -> bool:
        with self._lock:
            return int(book_id) in self._docs

    def take(self, book_ids) -> list[PendingDoc]:
        with self._lock:
            return [self._docs.pop(int(b)) for b in book_ids if int(b) in self._docs]


def write_pending(docs: list[PendingDoc], collection=None, lock_con=None,
                  on_written=None) -> None:
    """Commit a batch of documents, delete-then-insert per document
    (invariant 2), in at most three Lance commits whatever its size: the
    rebuilt documents' deletes, the chunks another writer stored since a
    document's read, and ONE add. `upsert_book` makes one or more commits
    per document.

    `on_written` runs inside the write lock after the add. With `lock_con`
    the caller's manifest connection, the documents are marked done in the
    transaction that serialised the write, and never before it is durable.
    A failure anywhere rolls that transaction back and marks nothing. A
    batch whose add landed and whose mark did not is read back as complete
    next time, and marked without reaching the encoder again."""
    docs = [d for d in docs if d.rows]
    if not docs:
        return
    collection = _coll(collection)
    if vector_parts.ensure_split(collection):
        # one manifest lock over every part the batch touches, a commit set
        # per part, and the documents marked after the last (invariant 2)
        groups = vector_parts.route(collection, [d.book_id for d in docs])
        by_book = {int(d.book_id): d for d in docs}
        parts = {v: vector_parts.view(collection, v) for v in groups}
        for v, books in groups.items():
            _check_part_rows(collection, v, [r for b in books for r in by_book[int(b)].rows])
        with _write_lock(lock_con, parts=list(parts.values())):
            for v, books in groups.items():
                write_pending([by_book[int(b)] for b in books], parts[v])
            if on_written is not None:
                on_written()
        return
    db = _conn(collection)
    rows = [r for d in docs for r in d.rows]
    purge = [d.book_id for d in docs if d.purge]
    with _write_lock(lock_con, collection):
        if TABLE in db.table_names():
            tbl = _writable(db, db.open_table(TABLE))
            before = tbl.version
            _purge_books(tbl, purge)
            stale = {d.book_id: [r["id"] for r in d.rows] for d in docs
                     if not d.purge and _unexplained_since(db.uri, d.seen, before, d.book_id)}
            if stale:
                _drop_clashing_many(tbl, stale)
            tbl.add(_conform(tbl, rows))
        else:
            try:
                tbl = _create_table(db, rows)
                before = 0
            except ValueError:
                # lost a create race despite the lock: converge on the
                # append path; that writer is one this process cannot
                # account for, so every document is checked
                tbl = _writable(db, db.open_table(TABLE))
                before = tbl.version
                _purge_books(tbl, purge)
                _drop_clashing_many(tbl, {d.book_id: [r["id"] for r in d.rows]
                                          for d in docs if not d.purge})
                tbl.add(_conform(tbl, rows))
        _note_own_versions(db.uri, before + 1, tbl.version, [d.book_id for d in docs])
        if on_written is not None:
            on_written()


def _purge_books(tbl, book_ids) -> None:
    books = sorted({int(b) for b in book_ids})
    for i in range(0, len(books), 500):
        tbl.delete(f"{BOOK_COLUMN_NAME} IN ({','.join(str(b) for b in books[i:i + 500])})")

#: A chunk id is `{uid}:{seq}:{version}` and a uid is `{source}:{native_id}`
#: (app/chunking.py, 09 §9.5). Lance filters are strings and not
#: parameterised statements, so an id that reaches one is checked against
#: the shape FIRST: `upsert_chunks` derives these from a bundle written by
#: a stranger, and a filter string is the wrong place to discover a quote.
_CHUNK_ID = re.compile(r"\A[A-Za-z0-9_.+-]+:[0-9]+:[0-9]+:[0-9]+\Z")


#: The versions of each vector table that THIS process's upsert_book
#: committed, keyed on the table's location (a path, never a name) and
#: mapped to the document each one wrote. Under the write lock a writer
#: compares the table's version with the one it saw before its read; a gap
#: this log explains entirely — its siblings in the parallel embed stage
#: writing OTHER documents — cannot have touched its document and costs no
#: read. Anything else (an import, another process, index maintenance, its
#: own document) is checked by `_drop_clashing`, which measured 0.55–0.65 s
#: on pubmed (35.4M rows, 7,967 fragments, 2026-09-15) whatever its shape:
#: paid per document inside the lock, it would serialise every writer.
_own_versions: dict[str, dict[int, frozenset]] = {}
_own_versions_lock = threading.Lock()
_OWN_VERSIONS_KEPT = 10_000
#: A batched commit names up to EMBED_BATCH_DOCS documents, so the log is
#: bounded by the documents it names as well as by its versions.
_OWN_IDS_KEPT = 200_000
_own_ids: dict[str, int] = {}


def _note_own_versions(where: str, first: int, last: int, book_ids) -> None:
    """Versions first..last of the table at `where` are this process's
    write of `book_ids` (one document, or a batch) — called under the write
    lock, so nothing else committed in between."""
    ids = frozenset([int(book_ids)] if isinstance(book_ids, int)
                    else (int(b) for b in book_ids))
    with _own_versions_lock:
        log = _own_versions.setdefault(where, {})
        total = _own_ids.get(where, 0)
        for v in range(first, last + 1):
            total += len(ids) - len(log.get(v, ()))
            log[v] = ids
        if len(log) > _OWN_VERSIONS_KEPT or total > _OWN_IDS_KEPT:
            for v in sorted(log):
                if len(log) <= _OWN_VERSIONS_KEPT * 0.9 and total <= _OWN_IDS_KEPT * 0.9:
                    break
                total -= len(log.pop(v))
        _own_ids[where] = total


def _unexplained_since(where: str, seen: int, current: int, book_id: int) -> bool:
    """Could a commit after version `seen` have written `book_id`'s rows?
    Only a version this process logged for OTHER documents says no."""
    if current == seen:
        return False
    if current < seen or current - seen > _OWN_VERSIONS_KEPT:
        return True                  # the table was replaced, or the log cannot say
    with _own_versions_lock:
        log = _own_versions.get(where, {})
        for v in range(seen + 1, current + 1):
            ids = log.get(v)
            if ids is None or book_id in ids:
                return True
        return False


def _drop_clashing(tbl, book_id: int, ids: list[str]) -> None:
    """Delete-then-insert keyed on the chunk id (invariant 2), for
    upsert_book's append, whose caller holds the write lock — run only when
    `_unexplained_since` cannot rule a foreign write out.

    upsert_book reads what a document holds BEFORE the lock, to embed only
    what is missing, and that read is stale by the time the lock is held:
    an import in another process (the CLI, the web) may have written the
    same document since, and appending on top of it stored every chunk
    twice — tests/bundles/test_import.py's concurrent test, 24 rows for 12
    ids, in a node suite run on 2026-09-15. Narrowed on `book_id`, the
    BTREE every write depends on, and deleting only on a clash, as
    upsert_chunks does."""
    _drop_clashing_many(tbl, {int(book_id): ids})


def _drop_clashing_many(tbl, ids_by_book: dict) -> None:
    """`_drop_clashing` for several documents, one read per 500 of them —
    `write_pending`'s, for the documents of a batch whose read another
    writer may have overtaken."""
    books = sorted(int(b) for b in ids_by_book)
    want = {c for ids in ids_by_book.values() for c in ids}
    for i in range(0, len(books), 500):
        part = ",".join(str(b) for b in books[i:i + 500])
        have = [x["id"] for x in
                tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({part})", prefilter=True)
                .select(["id"]).limit(_RESUME_SCAN_MAX).to_list()
                if x["id"] in want]
        for cid in have:
            if not _CHUNK_ID.match(cid):
                raise ValueError(
                    f"{cid!r} is not `<source>:<native_id>:<seq>:<version>` "
                    f"(09 §9.5); no filter is built from it")
        for j in range(0, len(have), 500):
            quoted = ",".join(f"'{c}'" for c in have[j:j + 500])
            tbl.delete(f"{BOOK_COLUMN_NAME} IN ({part}) AND id IN ({quoted})")


def upsert_chunks(rows: list[dict], collection=None, lock_con=None, *,
                  dtype: str | None = None) -> int:
    """Write vectors that came from ELSEWHERE, keyed on the chunk id.

    `upsert_book` is the local build: it embeds text and owns a whole
    document, so it deletes the document. This is the import — the
    vectors already exist, they arrived for a subset of chunk ids, and
    the same document may hold rows this peer embedded itself. Deleting
    the document would throw away exactly the rows a partial bundle does
    not carry, so the key is the chunk id (invariant 2 names both).

    The delete is narrowed on `book_id` before `id`, for the reason
    `vectors_by_chunk_id` gives at length: `book_id` carries the BTREE
    index every write already depends on and `id` carries none, so an
    `id IN (…)` alone is a full scan over the corpus that reads like a
    filter — a per-bundle cost that would scale with the table.

    `dtype` is the SPACE's (`"f16"`/`"f32"`), which the importer reads
    from the Codex where it is one of the fields inside `space_id`
    (invariant 1). It beats the node's own recipe, which is a deployment
    detail — but an existing table still wins over both, because a column
    is a fixed width and a bundle does not get to change it.
    """
    if not rows:
        return 0
    for r in rows:
        if not _CHUNK_ID.match(r["id"]):
            raise ValueError(
                f"{r['id']!r} is not `<source>:<native_id>:<seq>:<version>` "
                f"(09 §9.5); it is not written and no filter is built from it")

    collection = _coll(collection)
    if vector_parts.ensure_split(collection):
        by_book: dict[int, list[dict]] = {}
        for r in rows:
            by_book.setdefault(int(r["book_id"]), []).append(r)
        groups = vector_parts.route(collection, by_book)
        parts = {v: vector_parts.view(collection, v) for v in groups}
        for v, books in groups.items():
            _check_part_rows(collection, v, [r for b in books for r in by_book[b]])
        n = 0
        with _write_lock(lock_con, parts=list(parts.values())):
            for v, books in groups.items():
                n += upsert_chunks([r for b in books for r in by_book[b]], parts[v], dtype=dtype)
        return n
    db = _conn(collection)
    existing = _committed_table(db)
    if existing is not None:
        np_dtype = _np_dtype_of_table(existing)
    elif dtype is not None:
        np_dtype = np.float16 if dtype == "f16" else np.float32
    else:
        np_dtype = _np_dtype_of_recipe(collections_mod.recipe_for(collection))
    out = [dict(r, vector=np.asarray(r["vector"], dtype=np_dtype)) for r in rows]

    with _write_lock(lock_con, collection):
        if TABLE in db.table_names():
            tbl = _writable(db, db.open_table(TABLE))
            books = sorted({int(r["book_id"]) for r in out})
            ids = {r["id"] for r in out}
            for i in range(0, len(books), 500):
                part = ",".join(str(b) for b in books[i:i + 500])
                have = [x["id"] for x in
                        tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({part})",
                                           prefilter=True)
                        .select(["id"]).limit(_RESUME_SCAN_MAX).to_list()
                        if x["id"] in ids]
                for j in range(0, len(have), 500):
                    quoted = ",".join(f"'{c}'" for c in have[j:j + 500])
                    tbl.delete(f"{BOOK_COLUMN_NAME} IN ({part}) AND "
                               f"id IN ({quoted})")
            tbl.add(_conform(tbl, out))
        else:
            from app import validity as validity_mod
            if validity_mod.declared(collection) is not None:
                # imported vectors of a versioned collection: the columns are
                # "current" until the maintainer syncs them (app/validity.py)
                out = [dict(r, **validity_mod.current_columns(int(r["book_id"]))) for r in out]
            _create_table(db, out)
    return len(out)


#: chunk ids per Lance delete: each delete is a table version. 5,000 rows in
#: one delete took 48–57 ms against 163–252 ms in ten of 500 (lancedb 0.40,
#: pylance 9.0.1, 2 M rows in 100 fragments, BTree on book_id; 2026-12-15,
#: wikipedia.next's reconcile: 433 k documents' vectors to delete)
DELETE_IDS = 5_000


def delete_chunks(chunk_ids, collection=None, lock_con=None) -> int:
    """Empty specific rows — 02 §2.4's remedy for a vector that no longer
    reproduces (`hold vectors check --drop`).

    Same narrowing and the same id check as `upsert_chunks`, for the same
    reasons. Returns how many of the ids were actually present.
    """
    ids = [str(c) for c in chunk_ids]
    if not ids:
        return 0
    for cid in ids:
        if not _CHUNK_ID.match(cid):
            raise ValueError(
                f"{cid!r} is not `<source>:<native_id>:<seq>:<version>` "
                f"(09 §9.5); nothing is deleted and no filter is built from it")
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        by_book: dict[int, list[str]] = {}
        for cid in ids:
            by_book.setdefault(int(cid.rsplit(":", 3)[1]), []).append(cid)
        groups = vector_parts.route(collection, by_book, probe=_holds)
        parts = {v: vector_parts.view(collection, v) for v in groups}
        gone = 0
        with _write_lock(lock_con, parts=list(parts.values())):
            for v, books in groups.items():
                gone += delete_chunks([c for b in books for c in by_book[b]], parts[v])
        return gone
    db = _conn(collection)
    if TABLE not in db.table_names():
        return 0
    books = sorted({int(c.rsplit(":", 3)[1]) for c in ids})
    want = set(ids)
    gone = 0
    with _write_lock(lock_con, collection):
        tbl = db.open_table(TABLE)
        for i in range(0, len(books), 500):
            part = ",".join(str(b) for b in books[i:i + 500])
            have = [x["id"] for x in
                    tbl.search().where(f"{BOOK_COLUMN_NAME} IN ({part})",
                                       prefilter=True)
                    .select(["id"]).limit(_RESUME_SCAN_MAX).to_list()
                    if x["id"] in want]
            for j in range(0, len(have), DELETE_IDS):
                quoted = ",".join(f"'{c}'" for c in have[j:j + DELETE_IDS])
                tbl.delete(f"{BOOK_COLUMN_NAME} IN ({part}) AND id IN ({quoted})")
            gone += len(have)
    return gone


def chunk_ids_of_books(book_ids, collection=None) -> list[str]:
    """The chunk ids the vector table holds for these documents, one id per
    row (a duplicated row appears twice). Narrowed on `book_id`, the indexed
    column, as `delete_chunks` is; counted first, so a long document is never
    cut at a read limit. `hold.carry.keep_producer` walks a manifest with it."""
    books = sorted({int(b) for b in book_ids})
    collection = _coll(collection)
    if books and vector_parts.is_split(collection):
        return [cid for v, part_books in vector_parts.route(collection, books, probe=_holds).items()
                for cid in chunk_ids_of_books(part_books, vector_parts.view(collection, v))]
    db = _conn(collection)
    if not books or TABLE not in db.table_names():
        return []
    tbl = db.open_table(TABLE)
    out: list[str] = []
    for i in range(0, len(books), 500):
        where = f"{BOOK_COLUMN_NAME} IN ({','.join(str(b) for b in books[i:i + 500])})"
        n = tbl.count_rows(where)
        if n:
            out += [x["id"] for x in tbl.search().where(where, prefilter=True)
                    .select(["id"]).limit(n).to_list()]
    return out


#: the Lance directories whose `vector_index.writing` this thread holds
_registered = threading.local()


@contextmanager
def _write_lock(lock_con, collection=None, *, parts=()):
    """Every commit to a vector table goes through here.

    The manifest's vector write lock, when a connection is supplied (callers
    that predate the bundle importer pass none). And, with `collection`, the
    table's in-process writer registration (`vector_index.writing`): a
    compaction waits for the writes in flight and holds new ones off, which
    a check at the START of the embed stage could not do — normattiva's
    compaction lost all 13 of its commits from 10-21 to 10-23 to embed
    batches committing underneath it (München, 2026-10-23). Refused, a write
    raises a "retryable commit conflict", which the worker already takes for
    a deferral (`worker.vector_store_contended`).

    `parts`: a split collection's write registers for every part it touches
    BEFORE the manifest lock, as a single table's does — a wait for a
    compaction never happens with the manifest lock held. A registration
    this thread already holds is not taken twice (the per-part calls under
    a split write): nested, it would wait on a compaction that waits on it."""
    from contextlib import ExitStack
    with ExitStack() as stack:
        mine = getattr(_registered, "keys", None)
        if mine is None:
            mine = _registered.keys = set()
        targets = list(parts) if parts else ([collection] if collection is not None else [])
        if targets:
            from . import vector_index
        for c in targets:
            key = str(c.lance_dir)
            if key in mine:
                continue
            stack.enter_context(vector_index.writing(c))
            mine.add(key)
            stack.callback(mine.discard, key)
        if lock_con is not None:
            from .bundles.writer_lock import vector_write_lock
            stack.enter_context(vector_write_lock(lock_con))
        yield

def delete_book(book_id: int, collection=None, lock_con=None):
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        delete_books([book_id], collection, lock_con)
        return
    db = _conn(collection)
    if TABLE in db.table_names():
        with _write_lock(lock_con, collection):
            db.open_table(TABLE).delete(_book_filter(book_id))


def delete_books(book_ids, collection=None, lock_con=None) -> None:
    """`delete_book` for many documents, under one hold of the write lock;
    a Lance delete's filter costs memory per value per fragment, so they go
    500 to a filter (`_purge_books`)."""
    books = sorted({int(b) for b in book_ids})
    collection = _coll(collection)
    if books and vector_parts.is_split(collection):
        groups = vector_parts.route(collection, books, probe=_holds)
        parts = {v: vector_parts.view(collection, v) for v in groups}
        with _write_lock(lock_con, parts=list(parts.values())):
            for v, part_books in groups.items():
                delete_books(part_books, parts[v])
        return
    db = _conn(collection)
    if books and TABLE in db.table_names():
        with _write_lock(lock_con, collection):
            _purge_books(db.open_table(TABLE), books)

def search(query: str, k: int = 20, langs: list[str] | None = None, collection=None,
           book_ids: list[int] | None = None, validity: dict | None = None,
           parts: list[str] | None = None, vector=None, kept: dict | None = None) -> list[dict]:
    """book_ids, when given, is a hard prefilter — see fts.search()'s
    docstring for the same note on why retrieval.search() doesn't use it by
    default.

    A SPLIT collection (app/vector_parts.py): the query is embedded once and
    asked of every part the filter selects, in threads; the answers merge
    on distance, then chunk id. Under a `lang` table key `langs` selects the
    parts and is no row filter inside them (a part IS its language); `parts`
    names values of the table key directly (`family:` for wikidata). The
    merge is exact: one space, one metric, and the index's refine pass
    returns exact distances, so the union's top k is one exact search's.
    `book_ids` narrows the parts to theirs. `vector`: the query's vector
    already embedded (and its run already checked) by an earlier ask of
    this search — asked again deeper, never embedded again; `kept`, when
    given, receives it as `kept["vector"]` (app/retrieval.py, the search's
    kind: architecture's read of a5971abf, C)."""
    collection = _coll(collection)
    split = vector_parts.is_split(collection)
    if split:
        key = vector_parts.key_of(collection)
        only: set[str] | None = None
        if parts:
            only = {str(p) for p in parts}
        if key == "lang" and langs:
            safe = {l for l in langs if l and _SAFE_LANG.fullmatch(l)}
            if safe:
                only = safe if only is None else only & safe
            langs = None              # the parts are the filter
        if book_ids:
            placed = vector_parts.values_of_books(collection, book_ids).values()
            if None not in placed:         # an unplaced book may be in any part
                held = set(placed)
                only = held if only is None else only & held
        targets = vector_parts.views(collection, only)
    else:
        db = _conn(collection)
        targets = [collection] if TABLE in db.table_names() else []
    if not targets:
        return []
    recipe = collections_mod.recipe_for(collection)
    if vector is not None:
        pass                       # embedded and checked by this search's first ask
    elif _by_run(collection):
        # 03 §3.3, searching: "the same runs, validated the same way". The
        # answer's run is checked BEFORE its vector is used; one not yet
        # tested answers no query, one that failed withholds this leg. It
        # raises, and retrieval.search degrades to the text leg and says so.
        from . import run_check
        seen: set = set()
        vector = embed_query(collection, query, recipe=recipe, runs=seen)
        run_check.check_query(collection, recipe, seen)
    else:
        vector = embed_query(collection, query, recipe=recipe)
    if kept is not None:
        kept["vector"] = vector
    ask = lambda part: _search_table(part, vector, k, langs, book_ids, validity)  # noqa: E731
    # (a measurement may stand another table in for each part's: TABLE_FOR,
    # tools/legal_pilot.py `--dense-dims`; None — the node's own, always)
    if not split:
        rows = ask(targets[0])
    else:
        if len(targets) == 1:
            found = [ask(targets[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(len(targets), SEARCH_THREADS),
                                    thread_name_prefix="vsearch") as pool:
                found = list(pool.map(ask, targets))
        rows = sorted((r for rs in found for r in rs),
                      key=lambda r: (float(r.get("_distance", 0.0)), r["id"]))[:k]
    out = []
    for row in rows:
        out.append({
            "score": 1.0 - float(row.get("_distance", 0.0)) / 2.0,
            "book_id": int(row["book_id"]),
            "chunk_id": row["id"],
            "chapter": row["chapter"],
            "lang": row["lang"],
            "text": row["text"],
            "source": "dense",
        })
    return out


#: the parts of a split collection one search asks at once
SEARCH_THREADS = 16


#: A MEASUREMENT'S STAND-IN (tools/legal_pilot.py `--dense-dims N`, operator
#: 2026-11-28: "repeat it halfening the nemo vectors for comparison"): a
#: function (collection) -> (table, vector -> vector) | None, consulted by
#: `_search_table` before it opens the collection's own. None on the node,
#: always: the app never sets it
TABLE_FOR = None


def _search_table(collection, vector, k: int, langs, book_ids, validity) -> list[dict]:
    """One table's top k for an embedded query, its rows as Lance returns
    them (`_distance` included): the single table, or one part."""
    stand_in = TABLE_FOR(collection) if TABLE_FOR is not None else None
    if stand_in is not None:
        tbl, cut = stand_in
        vector = cut(vector)
    else:
        db = _conn(collection)
        if TABLE not in db.table_names():
            return []
        tbl = db.open_table(TABLE)
    qvec = np.asarray(vector, dtype=_np_dtype_of_table(tbl))
    from . import vector_index
    # probe the local IVF index when the collection has one (nprobes /
    # refine), else the flat scan it always was — vector_index.query decides
    # a stand-in table is searched flat and exact: the node's index
    # parameters are its own table's
    q = (tbl.search(qvec) if stand_in is not None else vector_index.query(tbl.search(qvec), collection)).limit(k)
    if langs:
        # Lance filters are strings, so a lang containing a quote would break
        # out of the literal. Language codes come from the local manifest today,
        # but restricting to an alphanumeric allowlist costs nothing and means
        # no future caller can turn this into an injection.
        safe = [l for l in langs if l and _SAFE_LANG.fullmatch(l)]
        if safe:
            quoted = ",".join(f"'{l}'" for l in safe)
            q = q.where(f"lang IN ({quoted})", prefilter=True)
    if book_ids:
        ids = ",".join(str(int(i)) for i in book_ids)
        q = q.where(f"book_id IN ({ids})", prefilter=True)
    if validity:
        # one version per Work, by key (app/validity.py): a column range,
        # never an id list; a table without the columns says so
        if not set(VALIDITY_COLUMNS) <= set(tbl.schema.names):
            raise ValidityColumnsMissing(
                "the vector table carries no validity columns (written before the "
                "collection declared validity, or by a writer that passed none): "
                "`hold vectors validity-columns <collection>` adds them to every row, "
                "nothing re-embedded; until then no search as of a date")
        from app import validity as validity_mod
        q = q.where(validity_mod.lance_where(validity), prefilter=True)
    hits = q.to_list()
    # a hit is what it was before the LOCAL columns: `source_hash` and `run`
    # are this node's bookkeeping, never part of an answer (and bytes in a
    # hit would reach the JSON of every caller that returns one)
    for h in hits:
        for c in LOCAL_COLUMNS:
            h.pop(c, None)
    return hits

def search_records(query: str, depth: int, langs: list[str] | None = None, collection=None,
                   vector=None, kept: dict | None = None, **restrict) -> list[dict]:
    """`search`, deep enough to hold the leg's top `depth` RECORDS (05 §5.1,
    amended 2026-10-10; app/leg_depth.py). It asks for twice the depth in
    chunks, which held 50 records on every query measured (a median 59
    chunks needed, at most 82), so the query is embedded once; a list still
    short asks again at twice that, bounded."""
    from . import leg_depth
    return leg_depth.to_records(
        # a search that asks nothing of the vector calls `search` as before
        lambda n: search(query, k=n, langs=langs, collection=collection,
                         **({"vector": vector} if vector is not None else {}),
                         **({"kept": kept} if kept is not None else {}), **restrict),
        depth, first=2 * depth)


def scan_columns(collection, columns, batch_size: int = 65_536):
    """The vector table's `columns`, a record batch at a time: ONE read of
    the table, for a pass that must see every row (carry's recut, A1e) —
    where a lookup per window of documents cost pubmed ~16 h (carry.py)."""
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        for part in vector_parts.views(collection):
            yield from scan_columns(part, columns, batch_size)
        return
    db = _conn(collection)
    if TABLE not in db.table_names():
        return
    yield from db.open_table(TABLE).to_lance().to_batches(columns=list(columns),
                                                          batch_size=batch_size)


def fragment_count(collection) -> int:
    """The vector table's fragments (0 with no table): a Lance delete's filter
    costs memory per value per fragment (carry._delete_batch). A split
    collection's: its largest part's, the most one routed delete meets."""
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        return max((fragment_count(p) for p in vector_parts.views(collection)), default=0)
    db = _conn(collection)
    if TABLE not in db.table_names():
        return 0
    return len(db.open_table(TABLE).to_lance().get_fragments())


def stats(collection=None) -> dict:
    collection = _coll(collection)
    if vector_parts.is_split(collection):
        return {"vectors": sum(stats(p)["vectors"] for p in vector_parts.views(collection))}
    db = _conn(collection)
    if TABLE not in db.table_names():
        return {"vectors": 0}
    return {"vectors": db.open_table(TABLE).count_rows()}
