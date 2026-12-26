"""WHAT A STATEMENT ON THE MANIFEST COSTS, COUNTED
(docs/notes/architecture-layout.md §5.7; the table is app/manifest_queries.toml).

CLAUDE.md: "A per-round cost scales with the work available, never with the
size of a list or the corpus", and "a plan check is not enough: `SEARCH ...
USING INDEX idx_documents_scope (in_scope=?)` reads as indexed while SQLite
filters the rest of the corpus". Timing a query needs a real manifest and a
quiet machine; neither is in a test run. What IS in one is SQLite's own count
of the work a statement did: `sqlite3_progress_handler` is called every N
instructions of the statement's program, whatever the machine is doing
besides. A statement run on two manifests that differ only in how much is
ALREADY DONE, with the same work waiting, did the same number of
instructions — or its cost is the corpus's, and no reading of its plan was
needed to find it.

THE STANDARD ALTERNATIVES, written down (CLAUDE.md, "do not reinvent the
wheel"): `sqlite3_stmt_status(SQLITE_STMTSTATUS_VM_STEP)` is the exact
counter, and `SQLITE_STMTSTATUS_FULLSCAN_STEP` names a scan outright — Python's
`sqlite3` exposes neither (apsw does: a dependency, for one number);
`EXPLAIN QUERY PLAN` is what the tests beside each query already read, and is
read here too (`plan`); `.scanstats` needs a build with
SQLITE_ENABLE_STMT_SCANSTATUS. The progress handler is in the standard
library and counts the same instructions, to the nearest `EVERY`.

Nothing in app/ imports this module.
"""
from __future__ import annotations

import ast
import contextlib
import io
import re
import sqlite3
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "app" / "manifest_queries.toml"

#: a string that is SQL on the documents table
ON_DOCUMENTS = re.compile(r"\b(FROM|JOIN|UPDATE|INTO)\s+documents\b", re.I)

#: instructions between two calls of the handler: the count's grain
EVERY = 4

#: the rowid window a windowed statement is given (`$lo`, `$hi`)
WINDOW = 2000
#: documents already through every stage, and documents in error or out of
#: retries, in the family's base manifest; `TIMES` as many in the larger ones
DONE, ERRORS, TIMES = 8000, 600, 4
#: documents through the text index and WAITING FOR EMBEDDING, in the
#: manifests that have such a backlog: what a collection embedded on demand,
#: or one behind its archive, is made of
WAITING = 2400
#: the smallest list of keys a row may be planned with: "an `IN` list of 500
#: is not planned like one of 2" (docs/notes/scheduling.md, pitfall 20)
LIST_MIN = 50
#: documents waiting at each stage in the manifests that have work
WORK = 3


# ── what is in the code ────────────────────────────────────────────────────
def _strings(node: ast.AST) -> str:
    return "".join(n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str))


def named(app_dir: Path = ROOT / "app") -> dict[str, int]:
    """Every module-level name bound to SQL on `documents`: "module:NAME" ->
    its line. These are the NAMED queries: each has a row in the table."""
    out: dict[str, int] = {}
    for path in sorted(app_dir.rglob("*.py")):
        module = ".".join(path.relative_to(app_dir).with_suffix("").parts)
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target, value = node.target, node.value
            else:
                continue
            if isinstance(target, ast.Name) and ON_DOCUMENTS.search(_strings(value)):
                out[f"{module}:{target.id}"] = node.lineno
    return out


def unnamed(app_dir: Path = ROOT / "app") -> dict[str, int]:
    """SQL on `documents` written INSIDE a function or a class, by module:
    the statements no table names and no one test reads. A count that only
    goes down (tests/test_manifest_queries.py)."""
    out: dict[str, int] = {}
    for path in sorted(app_dir.rglob("*.py")):
        module = ".".join(path.relative_to(app_dir).with_suffix("").parts)
        n = 0
        for top in ast.parse(path.read_text()).body:
            if isinstance(top, (ast.Assign, ast.AnnAssign)):
                continue
            n += sum(1 for node in ast.walk(top)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and ON_DOCUMENTS.search(node.value))
        if n:
            out[module] = n
    return out


def users(name: str, app_dir: Path = ROOT / "app") -> list[str]:
    """The modules whose code NAMES the constant `module:NAME` besides the
    statement that binds it — a row that says nothing runs it is held to this."""
    module, const = name.split(":")
    found = []
    for path in sorted(app_dir.rglob("*.py")):
        here = ".".join(path.relative_to(app_dir).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Name) and node.id == const and isinstance(node.ctx, ast.Load) and here == module:
                found.append(here)
            elif isinstance(node, ast.Attribute) and node.attr == const:
                found.append(here)
    return sorted(set(found))


# ── the table ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Query:
    sql: str                      # "module:NAME"
    runs: str                     # round | pass | page | nothing
    cost: str                     # work | window | batch | errors | backlog | corpus
    params: tuple[Any, ...]
    fill: dict[str, Any]
    plan: tuple[str, ...]         # plan words this row is allowed, each with its reason in `why`
    why: str

    @property
    def id(self) -> str:
        return self.sql


RUNS = ("round", "pass", "page", "nothing")
#: `batch`: reads what waits for embedding up to its LIMIT and no further —
#: "is there a batch yet" (2026-12-23: with the documents in error out of the
#: index, what such a count read was the backlog, bounded by its LIMIT; a
#: backlog of `TIMES` as many costs it the same)
COSTS = ("work", "window", "batch", "errors", "backlog", "corpus")


def load(path: Path = TABLE) -> list[Query]:
    rows = tomllib.loads(path.read_text())["query"]
    return [Query(sql=r["sql"], runs=r["runs"], cost=r["cost"], params=tuple(r.get("params", ())),
                  fill=dict(r.get("fill", {})), plan=tuple(r.get("plan", ())), why=r.get("why", ""))
            for r in rows]


def text_of(q: Query) -> str:
    """The statement as the code would run it: the constant, its template
    fields filled as the row says (a number: that many `?`; a string: itself)."""
    import importlib
    module, const = q.sql.split(":")
    sql = getattr(importlib.import_module(f"app.{module}"), const)
    if q.fill:
        marks = {k: (",".join("?" * v) if isinstance(v, int) else v) for k, v in q.fill.items()}
        positional = [marks.pop("")] if "" in marks else []
        sql = sql.format(*positional, **marks)
    return sql


def listed(q: Query) -> int:
    """How many keys the row's list holds: its first numeric `fill`."""
    return next((v for v in q.fill.values() if isinstance(v, int)), 0)


def bound(q: Query, node: dict[str, Any] | None = None) -> tuple[Any, ...]:
    """The row's parameters, its `$words` given the family's values. `$uids`
    and `$rowids` are a list of keys of the size the row's `fill` states —
    documents the family holds, through every stage. `node`: the words a
    real manifest is asked with instead (the versions the node is at)."""
    from app.store import config
    words = {"$retries": config.MAX_RETRIES, "$uid": "u00000000", "$rowid": 1, "$lo": 0, "$hi": WINDOW,
             "$fts_v": 1, "$entity_v": 1, "$embed_v": 1, "$limit": 8, "$none": None, "$lang": "en",
             "$source": "s", "$native": "5", "$now": 1_766_000_000}
    words.update(node or {})
    out: list[Any] = []
    for p in q.params:
        if p == "$uids":
            out += [f"u{k:08d}" for k in range(listed(q))]
        elif p == "$rowids":
            out += list(range(1, listed(q) + 1))
        else:
            out.append(words[p] if isinstance(p, str) and p.startswith("$") else p)
    return tuple(out)


# ── the family of manifests ────────────────────────────────────────────────
_COLUMNS = ("uid", "source", "native_id", "path", "lang", "title", "in_scope", "rdf_done", "fts_done",
            "fts_version", "entity_version", "embed_done", "embed_version", "error", "retries", "chunks",
            "tokens", "content_hash")


def manifest(root: Path, name: str, *, done: int, errors: int, work: int, waiting: int = 0) -> sqlite3.Connection:
    """A manifest with the real schema (`db.connect`): `done` documents
    through every stage at version 1, a twentieth as many out of scope,
    `errors` documents in error or out of retries spread over the three
    stages, and — LAST, behind all of them in rowid order, where a walk
    reaches them last — `work` documents waiting at each stage. `waiting`
    more wait for embedding between the two: the backlog of a collection
    whose embedding is on demand. Five of the done ones are in the on-demand
    queue, and every tenth has a relation."""
    from app.engines import collections as collections_mod
    from app.store import config, db
    folder = Path(root) / name
    folder.mkdir(parents=True, exist_ok=True)
    c = collections_mod.Collection(
        name=name, plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=folder / "corpus", manifest_path=folder / "manifest.db",
        fts_dir=folder / "fts", lance_dir=folder / "lancedb")
    con = db.connect(c)
    rows: list[tuple] = []

    def add(n: int, **kw: Any) -> None:
        state = dict(in_scope=1, rdf_done=1, fts_done=1, fts_version=1, entity_version=1, embed_done=1,
                     embed_version=1, error=None, retries=0)
        state.update(kw)
        for _ in range(n):
            k = len(rows)
            rows.append((f"u{k:08d}", "s", str(k), f"p/{k}", "en", f"t{k}", state["in_scope"],
                         state["rdf_done"], state["fts_done"], state["fts_version"], state["entity_version"],
                         state["embed_done"], state["embed_version"], state["error"], state["retries"], 3, 100,
                         f"{k:032x}"))

    add(done)
    add(done // 20, in_scope=0, rdf_done=0, fts_done=0, embed_done=0, fts_version=0, entity_version=0,
        embed_version=0)
    each = errors // 6
    for stage in (dict(rdf_done=0, fts_done=0, embed_done=0), dict(fts_done=0, embed_done=0), dict(embed_done=0)):
        add(each, error="boom", **stage)
        # out of retries WITH its error: every write that counts a retry
        # writes the error beside it, and what clears an error resets or
        # lowers the count (tests/test_live_index.py holds the code to it),
        # so a document at MAX_RETRIES with no error is made by no code
        add(each, error="boom", retries=config.MAX_RETRIES, **stage)
    add(waiting, embed_done=0, embed_version=0)
    for stage in (dict(rdf_done=0, fts_done=0, embed_done=0), dict(fts_done=0, embed_done=0),
                  dict(embed_done=0, embed_version=0)):
        add(work, **stage)
    # the first of them are issues of periodicals, ten a title (app/store/one_text.py)
    # — the index on the word is the pass's, made on a manifest that has titles
    from app.store import one_text
    con.execute(one_text.INDEX)
    con.executemany(f"INSERT INTO documents({','.join(_COLUMNS)}) VALUES({','.join('?' * len(_COLUMNS))})", rows)
    con.executemany("UPDATE documents SET work=? WHERE rowid=?",
                    [(one_text.value(f"T{k // 10:07d}", f"1900-01-{k % 10 + 1:02d}", None, text=k % 10 == 0), k + 1)
                     for k in range(done)])
    con.executemany("INSERT OR REPLACE INTO embed_queue(uid,priority,ts) VALUES(?,?,0)",
                    [(f"u{k:08d}", 100) for k in range(5)])
    # the relations a question's walk joins to the documents (made where they
    # are first indexed, app/ask/traverse.py): one edge for every tenth document
    from app.ask import traverse
    for statement in traverse._SCHEMA:
        con.execute(statement)
    con.executemany("INSERT INTO relations(from_uid,to_id,type,snapshot,shard) VALUES(?,?,'t','s','p')",
                    [(f"u{k:08d}", f"u{k + 1:08d}") for k in range(0, done, 10)])
    # the worker builds this one at its start, for every collection, and code
    # asks whether it is there (`reader._row`): the family is a manifest the
    # worker has opened
    with contextlib.redirect_stdout(io.StringIO()):      # its two log lines
        db.ensure_browse_index(con)
        db.ensure_live_index(con)
    con.commit()
    return con


#: the manifests of the family: what each has more of than `base`
WHICH = ("base", "corpus", "errors", "backlog", "more")


def family(root: Path) -> dict[tuple[str, int], sqlite3.Connection]:
    """Eight manifests: (which, work) for which in base, corpus (`TIMES` the
    done documents), errors (`TIMES` the documents in error), backlog
    (`WAITING` documents waiting for embedding, where base has none) and
    work in (0, `WORK`) — nothing at a stage's door, and something there
    behind everything else."""
    out = {}
    for work in (0, WORK):
        out[("base", work)] = manifest(root, f"base{work}", done=DONE, errors=ERRORS, work=work)
        out[("corpus", work)] = manifest(root, f"corpus{work}", done=DONE * TIMES, errors=ERRORS, work=work)
        out[("errors", work)] = manifest(root, f"errors{work}", done=DONE, errors=ERRORS * TIMES, work=work)
        out[("backlog", work)] = manifest(root, f"backlog{work}", done=DONE, errors=ERRORS, work=work,
                                          waiting=WAITING)
        # `TIMES` the backlog: a count that stops at its LIMIT costs it the same
        out[("more", work)] = manifest(root, f"more{work}", done=DONE, errors=ERRORS, work=work,
                                       waiting=WAITING * TIMES)
    return out


# ── the count ──────────────────────────────────────────────────────────────
def steps(con: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    """Instructions SQLite ran for the statement, every row fetched, to the
    nearest `EVERY`. A statement that writes is rolled back."""
    n = [0]

    def tick() -> int:
        n[0] += 1
        return 0

    con.execute("SAVEPOINT sql_cost")
    con.set_progress_handler(tick, EVERY)
    try:
        con.execute(sql, params).fetchall()
    finally:
        con.set_progress_handler(None, 0)
        con.execute("ROLLBACK TO sql_cost")
        con.execute("RELEASE sql_cost")
    return n[0] * EVERY


def plan(con: sqlite3.Connection, sql: str, params: tuple = ()) -> str:
    return " | ".join(str(r[-1]) for r in con.execute("EXPLAIN QUERY PLAN " + sql, params))


#: the names a statement gives the documents table: itself and its aliases
_ALIAS = re.compile(r"\bdocuments\s+(?:AS\s+)?([A-Za-z_]\w*)", re.I)
_NOT_ALIAS = {"where", "set", "on", "cross", "join", "indexed", "using", "order", "group", "limit", "left",
              "inner", "values"}


def walks(sql: str, plan_text: str) -> bool:
    """Whether the plan SCANS the documents table itself: no index, every
    row — which a count on the family can miss, where the row asked for
    happens to be met early."""
    names = {"documents"} | {m.group(1) for m in _ALIAS.finditer(sql) if m.group(1).lower() not in _NOT_ALIAS}
    return any(step.split()[:1] == ["SCAN"] and step.split()[1] in names for step in plan_text.split(" | "))


def grew(small: int, large: int) -> bool:
    """Whether a count followed what was multiplied by `TIMES`: more than
    doubled, by more than a few rows' worth (a b-tree one level deeper is
    not growth)."""
    return large > 2 * small and large - small > 500


def counted(sql: str, params: tuple, manifests: dict[tuple[str, int], sqlite3.Connection]) -> dict[str, int]:
    """A statement's count on each manifest of the family: the larger of
    nothing waiting and something waiting."""
    return {which: max(steps(manifests[(which, work)], sql, params) for work in (0, WORK))
            for which in WHICH}


def measured(q: Query, manifests: dict[tuple[str, int], sqlite3.Connection]) -> dict[str, int]:
    return counted(text_of(q), bound(q), manifests)


def cost_of(counts: dict[str, int]) -> str:
    """What the statement's cost follows: `corpus` (the documents already
    done), `backlog` (the documents waiting for embedding, more than it
    returns), `errors` (the documents in error or out of retries), or `work`
    (none of them: what it was asked for)."""
    if grew(counts["base"], counts["corpus"]):
        return "corpus"
    if grew(counts["base"], counts["backlog"]):
        return "batch" if not grew(counts["backlog"], counts["more"]) else "backlog"
    if grew(counts["base"], counts["errors"]):
        return "errors"
    return "work"


def main() -> int:
    """`python -m tools.sql_cost`: every row's counts, and what they say."""
    import shutil
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="sql-cost-"))
    try:
        manifests = family(root)
        for q in load():
            counts = measured(q, manifests)
            said = cost_of(counts)
            flag = "" if said == ("work" if q.cost == "window" else q.cost) else f"   <- the table says {q.cost}"
            print(f"{q.sql:38s} {q.runs:8s} base {counts['base']:>8} corpus {counts['corpus']:>8} "
                  f"errors {counts['errors']:>8} backlog {counts['backlog']:>8}  {said}{flag}")
        for con in manifests.values():
            con.close()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
