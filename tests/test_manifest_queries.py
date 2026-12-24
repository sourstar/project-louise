"""THE MANIFEST'S NAMED QUERIES, HELD TO THEIR TABLE
(docs/notes/architecture-layout.md §5.7, stage 6b; `app/manifest_queries.toml`).

CLAUDE.md: "A per-round cost scales with the work available, never with the
size of a list or the corpus", and "Selection queries are plan-checked in
tests ... And a plan check is not enough". Until here that was applied query
by query, by whoever remembered: 37 plan checks beside the worker's
selections, and nothing for a statement written after them.

Every module-level name in app/ bound to SQL on `documents` has a row, and
each row is RUN on a family of manifests that differ only in how much is
already done, in error, or waiting for embedding (`tools/sql_cost.py`). What
is compared is SQLite's own count of the instructions the statement ran —
the same number on a busy machine as on a quiet one — so this is a cost test
that cannot flake on load:

  a named statement with no row, a row with no statement     here
  the count follows what the row says, and nothing else       here, per row
  no TEMP B-TREE, no LIST SUBQUERY, no walk of the documents  here, per row
  a round never pays for the corpus or for the backlog        here
  a list of keys is planned at a size the code sends          here
  what nothing runs is named by no code                       here
  the debts, as numbers that only go down                     here

WHAT THIS DOES NOT TEST: the time on a real manifest. A count says what a
cost FOLLOWS, never how many milliseconds it is on PubMed's forty million
rows — that is `python -m tools.sched_report --queries <collection>`, which
times every statement a round runs and reads with, from this same table.
"""
from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from tools import layout, sql_cost, stages

ROWS = sql_cost.load()
BY_NAME = {q.sql: q for q in ROWS}

#: the plan words a row must be allowed, with its reason
PLAN_WORDS = ("TEMP B-TREE", "LIST SUBQUERY", "SCAN")

# ── the debts: each number only goes down ──────────────────────────────────
#: statements a ROUND runs whose count grows with the documents in error or
#: out of retries at their stage. Eleven until 2026-12-23, when the operator
#: chose the index that ends the walk (A): `db.LIVE_INDEX`, the scope index
#: without the documents in error.
ROUND_ERRORS_TODAY = 0
#: statements a PAGE runs whose count grows with the corpus
PAGE_CORPUS_TODAY = 1
#: modules outside the store layer that run SQL on `documents` (§5.7's own
#: test), and the statements written inside a function, which no row names.
#: THE WORKER COUNTS AS THE ONE MODULE IT WAS (`_outside`): its parts hold the
#: statements it held, and dividing a module adds none — six files of it
#: have SQL where one had, and the debt is not six times the worker's.
OUTSIDE_THE_STORE_TODAY = 61
UNNAMED_TODAY = 210


@pytest.fixture(scope="module")
def manifests(tmp_path_factory):
    family = sql_cost.family(tmp_path_factory.mktemp("sql-cost"))
    yield family
    for con in family.values():
        con.close()


# ── the table and the code ─────────────────────────────────────────────────
def test_every_named_statement_has_a_row_and_every_row_a_statement():
    named = sql_cost.named()
    rows = Counter(q.sql for q in ROWS)
    assert not [n for n, k in rows.items() if k > 1], "a statement has one row"
    assert sorted(set(named) - set(rows)) == [], (
        "a module-level name bound to SQL on `documents` has a row in app/manifest_queries.toml: "
        "who runs it, and what its cost follows")
    assert sorted(set(rows) - set(named)) == [], "a row names a statement that is in the code"


def test_a_row_says_who_runs_it_what_its_cost_follows_and_why_its_plan_is_allowed():
    for q in ROWS:
        assert q.runs in sql_cost.RUNS, q.sql
        assert q.cost in sql_cost.COSTS, q.sql
        assert set(q.plan) <= set(PLAN_WORDS), q.sql
        if q.plan or q.cost in ("corpus", "backlog") or q.runs == "nothing":
            assert q.why.strip(), (f"{q.sql}: an allowed plan word, a cost that follows the corpus or the "
                                   "backlog, and a statement nothing runs each have their reason")
        if q.cost == "window":
            assert {"$lo", "$hi"} <= set(q.params), f"{q.sql}: a windowed statement is handed its window"


# ── the cost, counted ──────────────────────────────────────────────────────
@pytest.mark.parametrize("q", ROWS, ids=lambda q: q.sql)
def test_the_count_follows_what_the_row_says(q, manifests):
    """The statement, as the code fills it, on the eight manifests. `work`
    and `window`: the same count whatever is done, in error or waiting.
    The others: the count grows with what the row names — and the test fails
    in that direction too, on a row that says a statement costs more than it
    does, so that the table stays the record of what is true."""
    counts = sql_cost.measured(q, manifests)
    said = "work" if q.cost == "window" else q.cost
    assert sql_cost.cost_of(counts) == said, (
        f"{q.sql}: instructions on base/corpus/errors/backlog {counts} — "
        f"the table says its cost follows `{q.cost}`")


@pytest.mark.parametrize("q", ROWS, ids=lambda q: q.sql)
def test_the_plan_sorts_nothing_lists_nothing_and_walks_no_documents(q, manifests):
    """EXPLAIN QUERY PLAN on a manifest with work waiting. A sort (TEMP
    B-TREE), a materialised list (LIST SUBQUERY) or a walk of the documents
    table is in the plan only of a row that allows the word and says why —
    or, for the walk, of a row that says its cost is the corpus. A word a
    row allows and its plan no longer shows is taken out of the row."""
    sql, params = sql_cost.text_of(q), sql_cost.bound(q)
    text = sql_cost.plan(manifests[("base", sql_cost.WORK)], sql, params)
    shown = {w for w in ("TEMP B-TREE", "LIST SUBQUERY") if w in text}
    if sql_cost.walks(sql, text) and q.cost != "corpus":
        shown.add("SCAN")
    assert shown == set(q.plan) - ({"SCAN"} if q.cost == "corpus" else set()), f"{q.sql}: {text}"


def test_a_round_pays_for_the_work_and_never_for_the_corpus_or_the_backlog():
    paid = {q.sql: q.cost for q in ROWS if q.runs == "round" and q.cost in ("corpus", "backlog")}
    assert paid == {}, "a per-round cost scales with the work available (CLAUDE.md)"


def test_a_list_of_keys_is_planned_at_a_size_the_code_sends():
    """Pitfall 20 (docs/notes/scheduling.md): from about 50 keys up SQLite,
    with no statistics, prefers the scope index's equalities to the primary
    key. A row whose list is shorter proves nothing about the statement the
    code runs."""
    lists = {q.sql: sql_cost.listed(q) for q in ROWS if sql_cost.listed(q)}
    assert len(lists) >= 13
    assert {n: k for n, k in lists.items() if k < sql_cost.LIST_MIN} == {}


def test_what_the_table_says_nothing_runs_is_named_by_no_code():
    kept = [q.sql for q in ROWS if q.runs == "nothing"]
    assert kept, "the rows kept as the record of what is not run"
    assert {n: sql_cost.users(n) for n in kept if sql_cost.users(n)} == {}
    # and the helper sees a user where there is one
    assert sql_cost.users("node.worker_shared:_RDF_PENDING") == ["node.worker_acquire", "node.worker_embed"]
    assert "surfaces.louise" in sql_cost.users("node.worker_embed:_RESIDUAL_SQL") \
        or sql_cost.users("node.worker_embed:_RESIDUAL_SQL") == ["node.worker_embed"]


# ── the debts ──────────────────────────────────────────────────────────────
def _outside(modules: set[str]) -> list[str]:
    """The modules outside the store layer among `modules`, the worker's parts
    (tools/stages.py `worker_modules`) as the worker's one name."""
    table, parts = layout.load(), set(stages.worker_modules())
    return sorted({stages.WORKER if m in parts else m for m in modules if table.owner(m).name != "store"})


def test_the_worker_s_parts_are_counted_and_as_one():
    """The fold hides nothing: more than one of the worker's parts runs SQL on
    `documents` (so the fold is doing something), each is a module the
    layout knows, and none is in the store's layer."""
    modules = set(sql_cost.unnamed()) | {n.split(":")[0] for n in sql_cost.named()}
    parts = modules & set(stages.worker_modules())
    assert len(parts) > 1 and stages.WORKER in _outside(modules)
    assert len(_outside(modules)) == len(_outside(modules - parts)) + 1


def test_the_debts_only_go_down():
    by = Counter((q.runs, q.cost) for q in ROWS)
    assert by[("round", "errors")] <= ROUND_ERRORS_TODAY
    assert by[("page", "corpus")] <= PAGE_CORPUS_TODAY
    unnamed = sql_cost.unnamed()
    modules = set(unnamed) | {n.split(":")[0] for n in sql_cost.named()}
    outside = _outside(modules)
    assert len(outside) <= OUTSIDE_THE_STORE_TODAY, outside
    assert sum(unnamed.values()) <= UNNAMED_TODAY, (
        "SQL on `documents` written inside a function has no row and no cost test: bind it to a "
        "module-level name and give it a row")


def test_the_debts_are_todays_numbers():
    """A debt that went down is written down: the pin follows it, or the
    next statement added takes the room it left."""
    by = Counter((q.runs, q.cost) for q in ROWS)
    unnamed = sql_cost.unnamed()
    modules = set(unnamed) | {n.split(":")[0] for n in sql_cost.named()}
    assert (by[("round", "errors")], by[("page", "corpus")],
            len(_outside(modules)), sum(unnamed.values())) == (
        ROUND_ERRORS_TODAY, PAGE_CORPUS_TODAY, OUTSIDE_THE_STORE_TODAY, UNNAMED_TODAY)


# ── the measure itself ─────────────────────────────────────────────────────
def test_the_count_tells_the_four_costs_apart(manifests):
    """The measure, on statements whose cost is known: a count that could
    not tell them apart would hold every row to nothing."""
    by_key = "SELECT * FROM documents WHERE uid=?"
    assert sql_cost.cost_of(sql_cost.counted(by_key, ("u00000000",), manifests)) == "work"
    everything = "SELECT COUNT(*) FROM documents WHERE in_scope=1"
    assert sql_cost.cost_of(sql_cost.counted(everything, (), manifests)) == "corpus"
    # the selections as they were until 2026-12-23: on the scope index, which
    # holds the documents in error
    past_the_errors = ("SELECT uid FROM documents INDEXED BY idx_documents_scope WHERE in_scope=1 AND rdf_done=0 "
                       "AND fts_done=0 AND embed_done=0 AND error IS NULL AND retries<9 LIMIT 1")
    assert sql_cost.cost_of(sql_cost.counted(past_the_errors, (), manifests)) == "errors"
    # and as they are: the index without them
    assert sql_cost.cost_of(sql_cost.counted(past_the_errors.replace(
        "INDEXED BY idx_documents_scope ", ""), (), manifests)) == "work"
    a_batch_yet = ("SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=1 "
                   "AND embed_done=0 AND error IS NULL LIMIT 500)")
    assert sql_cost.cost_of(sql_cost.counted(a_batch_yet, (), manifests)) == "batch"
    every_one_waiting = a_batch_yet.replace(" LIMIT 500", "")
    assert sql_cost.cost_of(sql_cost.counted(every_one_waiting, (), manifests)) == "backlog"
    # the residuals lookup as it was until 2026-12-19 (key-lists-keep-their-key):
    # documented "by primary key", planned through the scope index — every
    # document waiting for embedding read for each call
    marks = ",".join("?" * 500)
    was = (f"SELECT rowid AS rid, * FROM documents WHERE uid IN ({marks}) AND in_scope=1 AND rdf_done=1 "
           "AND fts_done=1 AND embed_done=0 AND error IS NULL AND retries<?")
    keys = tuple(f"u{k:08d}" for k in range(500))
    assert sql_cost.cost_of(sql_cost.counted(was, (*keys, 5), manifests)) == "backlog"


def test_a_walk_of_the_documents_is_seen_whatever_the_statement_calls_them():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE documents(uid TEXT PRIMARY KEY, lang TEXT)")
    con.execute("CREATE TABLE other(uid TEXT)")
    for sql, walked in (("SELECT * FROM documents WHERE lang='en'", True),
                        ("SELECT * FROM documents d WHERE d.lang='en'", True),
                        ("SELECT * FROM documents AS d WHERE d.lang='en'", True),
                        ("SELECT * FROM documents WHERE uid='x'", False),
                        ("SELECT d.uid FROM other o JOIN documents d ON d.uid=o.uid", False)):
        assert sql_cost.walks(sql, sql_cost.plan(con, sql)) is walked, sql


# ── the node's harness reads the same table ────────────────────────────────
def test_the_nodes_harness_times_every_statement_a_round_reads_with():
    """`python -m tools.sched_report --queries` kept its list by hand, and
    the list lacked most of what a round runs. It now adds every `round` row
    of the table it does not already time — the ones that read: a statement
    that writes is never run against a node's manifest from a report."""
    import tools.sched_report as sr
    added = sr._table_rows([("rdf selection", BY_NAME["node.worker_shared:_RDF_PENDING"] and sql_cost.text_of(
        BY_NAME["node.worker_shared:_RDF_PENDING"]), ())])
    labels = {label.split(" ")[0] for label, *_ in added}
    reads = {q.sql for q in ROWS if q.runs == "round"
             and sql_cost.text_of(q).lstrip().upper().startswith("SELECT")}
    assert labels == reads - {"node.worker_shared:_RDF_PENDING"}, "all of them, but the one already timed"
    assert all(sql.lstrip().upper().startswith("SELECT") for _, sql, *_ in added)
    assert {"node.worker_embed:_RESIDUAL_SQL", "node.worker_fts:_FTS_NEXT", "node.worker_embed:_QUEUE_ELIGIBLE", "hold.text_index:_R_WALK",
            "store.catalog:_WINDOW_SQL", "engines.embed_select:_LENGTH_PENDING"} <= labels
    allowed = {label.split(" ")[0]: words for label, _, _, words in added}
    assert allowed["node.worker_embed:_QUEUE_ELIGIBLE"] == ("TEMP B-TREE",)
