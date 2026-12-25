"""A DEFERRAL WRITES NO ERROR ON A DOCUMENT — over every stage, every kind
of deferral and both embed paths (scheduling.md §3 rule 8; CLAUDE.md,
"Deferral is not failure": "An error removes the document from every
selection until a human intervenes").

The rule was tested where each incident happened: a locked manifest in
rdf (tests/test_worker_lock_deferral.py), an encoder away in embed
(tests/test_embed_deferral.py), the large lane (tests/
test_worker_memory_deferral.py). It lives in TWO places — the ladder of
`worker._run_step`, which every single-document stage goes through, and
`worker_deferrals.transient_failure`, which the embed stream asks
(`_embed_parallel`) — and the two had come apart: the stream deferred a
vector table without its validity columns (2026-10-13) and the step wrote
it on the document as an error. Found 2026-12-18 by writing this table
(docs/notes/architecture-layout.md §5.6: one test per rule, over every
row), not by an incident.

So here is the table: every kind of deferral, which stages can meet it,
and the name the code knows it by. The tests are:

- over every stage and every kind it can meet, the step DEFERS — it
  returns False, the document's row is byte for byte what it was, and the
  log says so;
- every kind the stream can meet is a `transient_failure`, or one of the
  two it handles before asking;
- THE TABLE NAMES EVERYTHING THE CODE DOES: every test of `_run_step`'s
  ladder that ends in a deferral, and every term of `transient_failure`,
  is a row here. A kind added to the code without its row fails.
"""
import ast
import errno
import inspect
import shutil
import sqlite3
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx
import pytest

from app.store import catalog, db
from app.format import chunking
from app.engines import collections as collections_mod, discovery, embeddings, parallel
from app.node import worker
from app.node import worker_embed
from app.node import worker_deferrals
from app.bundles.writer_lock import VectorWriteBusy
from app.hold import runs as hold_runs

FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
ALL = ("rdf", "fts", "embed")


def _status(code: int) -> Exception:
    request = httpx.Request("POST", "http://encoder.invalid/v1/embeddings")
    cause = httpx.HTTPStatusError(f"{code}", request=request, response=httpx.Response(code, request=request))
    wrapped = RuntimeError(f"the encoder answered {code}")
    wrapped.__cause__ = cause
    return wrapped


@dataclass(frozen=True)
class Kind:
    name: str
    make: Callable[[], BaseException]
    stages: tuple[str, ...]
    #: the names the code knows it by: a predicate, or the exception's class
    known_as: tuple[str, ...]


DEFERRALS = [
    Kind("the manifest held by another writer", lambda: sqlite3.OperationalError("database is locked"),
         ALL, ("manifest_contended",)),
    Kind("the vector table held by another process", lambda: VectorWriteBusy("held past the busy timeout"),
         ("embed",), ("manifest_contended",)),
    Kind("the vector store's commit conflict", lambda: RuntimeError("Commit conflict for version 7"),
         ("embed",), ("vector_store_contended",)),
    Kind("the encoder unreachable", lambda: httpx.ConnectError("connection refused"),
         ALL, ("endpoint_unavailable",)),
    Kind("the encoder busy (503)", lambda: _status(503), ("embed",), ("endpoint_unavailable",)),
    Kind("the encoder has no room for the model", lambda: embeddings.EndpointNoRoom("no room on the card"),
         ("embed",), ("endpoint_unavailable",)),
    Kind("the encoder timed out, the first times", lambda: embeddings.EndpointTimedOut("no answer in 600 s"),
         ("embed",), ("endpoint_timed_out", "EndpointTimedOut")),
    Kind("the backend died under the request, the first time alone", lambda: embeddings.EndpointDied(
             "embed server HTTP 500: rpc error: code = Unavailable desc = Stream removed (recvmsg:Connection "
             "reset by peer (104))"), ("embed",), ("endpoint_died", "EndpointDied")),
    Kind("the endpoint is the wrong one (404)", lambda: embeddings.EndpointMisconfigured("404 at /v1/v1/embeddings"),
         ("embed",), ("endpoint_misconfigured",)),
    Kind("an answer from a run not validated", lambda: hold_runs.RunUnvalidated("the answer named run r9", "r9"),
         ("embed",), ("run_not_validated",)),
    Kind("a file the platform must carry is missing", lambda: chunking.PlatformMissing("no tokenizer for xx"),
         ALL, ("platform_missing",)),
    Kind("the process out of open files", lambda: OSError(errno.EMFILE, "Too many open files"),
         ALL, ("resources_exhausted",)),
    Kind("the disk out of space", lambda: OSError(errno.ENOSPC, "No space left on device"),
         ALL, ("resources_exhausted",)),
    Kind("too large to parse beside what runs now", lambda: parallel.MemoryWait("the large lane is taken"),
         ALL, ("MemoryWait",)),
    Kind("its batch stopped at a part boundary", lambda: parallel.Stopped("the node is stopping"),
         ("rdf", "fts"), ("Stopped",)),
    Kind("stopped between two slices of it", lambda: embeddings.EmbedInterrupted("SIGTERM"),
         ("embed",), ("EmbedInterrupted",)),
    Kind("the catalog index cannot take the batch", lambda: catalog.CatalogUnavailable("its writer is held"),
         ("rdf",), ("CatalogUnavailable",)),
    Kind("the vector table lacks its validity columns",
         lambda: embeddings.ValidityColumnsMissing(embeddings._COLUMNS_MISSING),
         ("embed",), ("ValidityColumnsMissing",)),
]
CASES = [pytest.param(stage, kind, id=f"{stage}: {kind.name}") for kind in DEFERRALS for stage in kind.stages]

#: what the stream decides before it asks `transient_failure` (`_embed_parallel.work`)
STREAM_OWN = {"EmbedInterrupted", "endpoint_timed_out", "EndpointTimedOut", "endpoint_died", "EndpointDied"}


def _discovered(tmp_path, name="alpha"):
    corpus = tmp_path / f"corpus_{name}"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    c = collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / name / "manifest.db",
        fts_dir=tmp_path / name / "fts", lance_dir=tmp_path / name / "lancedb")
    con = db.connect(c)
    discovery.sync_collection(con, c)
    return c, con


@pytest.mark.parametrize("stage, kind", CASES)
def test_a_deferral_leaves_the_document_as_it_was_and_says_so(stage, kind, tmp_path, monkeypatch):
    c, con = _discovered(tmp_path)
    before = dict(con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 1").fetchone())
    row = con.execute("SELECT * FROM documents WHERE uid=?", (before["uid"],)).fetchone()
    said = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def meets_it(con_, row_, collection_):
        raise kind.make()

    monkeypatch.setitem(worker.STAGES, stage, meets_it)
    monkeypatch.setattr(worker_deferrals, "_exhausted_said", [0.0])       # said once a minute, per process
    assert worker._execute_step(con, c, stage, row) is False, "a deferral does not count as work done"

    after = dict(con.execute("SELECT * FROM documents WHERE uid=?", (before["uid"],)).fetchone())
    assert after["error"] is None and after["retries"] == before["retries"]
    assert after == before, "nothing of the document moved"
    lines = [r[0] for r in con.execute("SELECT message FROM events ORDER BY rowid").fetchall()][said:]
    assert lines, "a deferral that says nothing reads as a stall"
    # an error may be said of the COLLECTION (a wrong endpoint pauses its
    # embedding, at level error); none is said of the document
    assert not con.execute("SELECT 1 FROM events WHERE level='error' AND doc_uid=?", (before["uid"],)).fetchone()


@pytest.mark.parametrize("kind", [k for k in DEFERRALS if "embed" in k.stages], ids=lambda k: k.name)
def test_the_stream_defers_what_the_step_defers(kind):
    """`_embed_parallel` asks `transient_failure` for everything but the two
    it decides first: an interruption, and a timeout (which may be the
    document's own after BLAME_AFTER)."""
    if set(kind.known_as) & STREAM_OWN:
        source = inspect.getsource(worker_embed._embed_parallel)
        assert "except embeddings.EmbedInterrupted" in source and "endpoint_timed_out(e)" in source \
            and "endpoint_died(e)" in source
        return
    assert worker_deferrals.transient_failure(kind.make())


def test_a_document_that_keeps_timing_out_alone_is_blamed(tmp_path, monkeypatch):
    """The one deferral that can become the document's own: BLAME_AFTER
    timeouts while the endpoint answered others (app/engines/encoder_timeouts.py)."""
    from app.engines import encoder_timeouts
    c, con = _discovered(tmp_path)
    row = con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 1").fetchone()
    monkeypatch.setattr(encoder_timeouts, "timed_out", lambda *a, **k: encoder_timeouts.BLAME_AFTER)

    def times_out(con_, row_, collection_):
        raise embeddings.EndpointTimedOut("no answer in 600 s")

    monkeypatch.setitem(worker.STAGES, "embed", times_out)
    assert worker._execute_step(con, c, "embed", row) is True
    assert "timed out" in con.execute("SELECT error FROM documents WHERE uid=?", (row["uid"],)).fetchone()[0]


def test_a_document_that_kills_its_backend_alone_is_blamed(tmp_path, monkeypatch):
    """The other deferral that can become the document's own: KILLS_TO_BLAME
    lone deaths of the backend while it answered others (R5)."""
    from app.engines import encoder_timeouts
    c, con = _discovered(tmp_path)
    row = con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 1").fetchone()
    monkeypatch.setattr(encoder_timeouts, "died", lambda *a, **k: encoder_timeouts.KILLS_TO_BLAME)

    def kills(con_, row_, collection_):
        raise embeddings.EndpointDied("embed server HTTP 500: Stream removed")

    monkeypatch.setitem(worker.STAGES, "embed", kills)
    assert worker._execute_step(con, c, "embed", row) is True
    assert "EndpointDied" in con.execute("SELECT error FROM documents WHERE uid=?", (row["uid"],)).fetchone()[0]


def test_what_is_the_documents_own_is_still_written_on_it(tmp_path, monkeypatch):
    c, con = _discovered(tmp_path)
    row = con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 1").fetchone()

    def broken(con_, row_, collection_):
        raise ValueError("the record's date is not a date")

    monkeypatch.setitem(worker.STAGES, "rdf", broken)
    assert worker._execute_step(con, c, "rdf", row) is True
    got = con.execute("SELECT error, retries FROM documents WHERE uid=?", (row["uid"],)).fetchone()
    assert got["error"].startswith("rdf: ") and got["retries"] == 1


# ── the table names everything the code does ───────────────────────────────
def _names(test: ast.expr) -> set[str]:
    """The predicate a test calls, or the class it asks `isinstance` for."""
    out = set()
    for node in ast.walk(test):
        if isinstance(node, ast.Call):
            f = node.func
            called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if called == "isinstance":
                classes = node.args[1].elts if isinstance(node.args[1], ast.Tuple) else [node.args[1]]
                out |= {c.attr if isinstance(c, ast.Attribute) else c.id for c in classes}
            elif called:
                out.add(called)
    return out


def _defers(body: list[ast.stmt]) -> bool:
    """Does this branch end by deferring — `return False` at its own level,
    or inside a condition of its own?"""
    for node in body:
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant) and node.value.value is False:
            return True
        if isinstance(node, (ast.If, ast.Try)) and _defers(node.body):
            return True
    return False


def _function(module, name: str) -> ast.FunctionDef:
    """`name` of the worker's own module (the step's ladder) or of its classifiers' (worker_deferrals)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(module, name))))
    return tree.body[0]


#: names in the ladder's tests that are not a kind of deferral
NOT_A_KIND = {"getattr", "path_of", "for_a_person", "role_of"}


def test_the_table_names_every_deferral_of_the_step():
    handler = next(n for n in ast.walk(_function(worker, "_run_step")) if isinstance(n, ast.ExceptHandler)
                   and isinstance(n.type, ast.Name) and n.type.id == "Exception")
    in_code: set[str] = set()
    assigned: dict[str, set[str]] = {}          # `timeout = endpoint_timed_out(e) …`: the name stands for the test
    for node in handler.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            assigned[node.targets[0].id] = _names(node.value)
        if isinstance(node, ast.If) and _defers(node.body):
            used = _names(node.test)
            for name in ast.walk(node.test):
                if isinstance(name, ast.Name) and name.id in assigned:
                    used |= assigned[name.id]
            in_code |= used - NOT_A_KIND
    in_table = {n for k in DEFERRALS for n in k.known_as}
    assert "transient_failure" in in_code, "the step asks the stream's rule last"
    in_code.discard("transient_failure")
    assert in_code - in_table == set(), "a deferral of the step with no row in DEFERRALS"
    assert {"manifest_contended", "endpoint_unavailable", "MemoryWait", "CatalogUnavailable"} <= in_code, \
        "the walk read the ladder"


def test_the_table_names_every_term_of_the_streams_rule():
    fn = _function(worker_deferrals, "transient_failure")
    returned = next(n for n in ast.walk(fn) if isinstance(n, ast.Return))
    in_code = _names(returned.value)
    in_table = {n for k in DEFERRALS for n in k.known_as}
    assert in_code - in_table == set(), "a term of transient_failure with no row in DEFERRALS"
    assert len(in_code) >= 9
