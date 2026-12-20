"""`schedule-report --shares` READS THE NODE'S OWN LOG (2026-12-20).

The worker has written its `sched` lines to state/node.sqlite since
2026-11-28 (`db.control()`; `db.NODE_STAGES`). `--shares` went on reading
each collection's manifest: on a node that publishes its shares every ten
minutes it said "nothing logged yet" (München, the night the layout
landed) — or lines of November, where a manifest still held some. It was
the third reader that move left behind; `node show` and a question's
trace were found on 2026-12-18 (`db.node_lines`' own text), and this one
had no test at all.

The last test is the rule: nothing in app/ or tools/ asks a table of
events for a node stage's lines by its own SQL — `db.node_lines` is the
reader.
"""
from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path

from app.engines import collections as collections_mod
from app.store import db, node_state
from tools import sched_report as sr

ROOT = Path(__file__).resolve().parents[1]


def _worker_writes(*lines: str, stage: str = "sched") -> None:
    """As the worker's publisher does: through the node's own connection."""
    with closing(db.control()) as con:
        for line in lines:
            db.log_event(con, "info", stage, line)


def _shares(capsys, names=()) -> list[str]:
    capsys.readouterr()                    # the writer's lines went to stdout too
    sr.shares(list(names))
    return capsys.readouterr().out.splitlines()


def test_the_lines_printed_are_the_ones_the_worker_wrote(isolated_config, capsys):
    for c in collections_mod.load_all():
        with closing(db.connect(c)) as con:
            db.log_event(con, "info", "sched", f"a line of November, left in {c.name}'s manifest")
    _worker_writes("embed (since start) — gutenberg: 62% in 40 turns; wikidata: 38% in 25 turns",
                   "gate http://localai:8080 — corpus: 900 admitted, waited 12s, served 3100s")
    _worker_writes("a cold start of the chat model", stage="models")
    out = _shares(capsys)
    assert out[0].startswith("=== shares")
    said = [line.split("] ", 1)[1] for line in out[1:]]
    assert said == ["gate http://localai:8080 — corpus: 900 admitted, waited 12s, served 3100s",
                    "embed (since start) — gutenberg: 62% in 40 turns; wikidata: 38% in 25 turns"], \
        "the node's sched lines, newest first: no manifest's, no other stage's"


def test_a_node_that_logged_nothing_says_so_and_reading_makes_no_file(isolated_config, capsys):
    for c in collections_mod.load_all():
        with closing(db.connect(c)) as con:
            db.log_event(con, "info", "sched", "a line left in a manifest is not the node's")
    assert not node_state.path().exists()
    out = _shares(capsys)
    assert len(out) >= 2 and "nothing logged yet" in out[1]
    assert not node_state.path().exists(), "a report makes no file by reading"


def test_the_newest_twelve_are_printed(isolated_config, capsys):
    _worker_writes(*(f"round {i}" for i in range(30)))
    said = [line.split("] ", 1)[1] for line in _shares(capsys)[1:]]
    assert said == [f"round {i}" for i in range(29, 17, -1)]


def test_a_named_collection_keeps_the_lines_that_name_it(isolated_config, capsys):
    """Its lines are a few of each publication's dozen: the report reads
    further back than twelve to find them."""
    for i in range(20):
        _worker_writes(f"embed — gutenberg: 60% in {i} turns; wikidata: 40%",
                       *(f"gate url-{j} — corpus: {i} admitted" for j in range(11)))
    said = [line.split("] ", 1)[1] for line in _shares(capsys, ["gutenberg"])[1:]]
    assert said == [f"embed — gutenberg: 60% in {i} turns; wikidata: 40%" for i in range(19, 7, -1)]
    assert "nothing logged yet" in _shares(capsys, ["pubmed"])[1]


def test_the_command_prints_them(isolated_config, capsys):
    _worker_writes("parse pool — 4 in flight")
    capsys.readouterr()
    assert sr.main(["--shares"]) == 0
    assert "parse pool — 4 in flight" in capsys.readouterr().out


def test_no_reader_asks_a_table_of_events_for_a_node_stage_by_its_own_sql():
    """`stage='sched'` written into a query reads whichever file the query
    is run on, and three readers ran it on a manifest. The node's lines have
    one reader, `db.node_lines`, which takes the stage as an argument."""
    asked = re.compile(r"""stage\s*=\s*\\?['"](%s)\\?['"]""" % "|".join(sorted(db.NODE_STAGES)))
    found = []
    for top in ("app", "tools", "deploy"):
        for p in sorted((ROOT / top).rglob("*.py")):
            for n, line in enumerate(p.read_text().splitlines(), 1):
                if asked.search(line) and "SELECT" in line.upper():
                    found.append(f"{p.relative_to(ROOT).as_posix()}:{n}")
    assert found == []


def test_the_rule_finds_what_it_is_for():
    asked = re.compile(r"""stage\s*=\s*\\?['"](%s)\\?['"]""" % "|".join(sorted(db.NODE_STAGES)))
    assert asked.search('''"SELECT ts, message FROM events WHERE stage='sched' "''')
    assert asked.search('''"SELECT 1 FROM events WHERE stage = \\"models\\""''')
    assert not asked.search('''"SELECT ts FROM events WHERE stage='discover' ORDER BY id"''')
    assert {"sched", "share", "models", "chat"} <= set(db.NODE_STAGES)
