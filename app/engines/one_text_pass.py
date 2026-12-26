"""WHICH ISSUE CARRIES ITS TITLE'S TEXT (operator, 2026-12-26; docs/notes/
internetculturale-collection.md §6; the rows are app/store/one_text.py's).

A plugin that gives `one_text_of(doc)` — the title an issue is of, its date
and its number — has its issues grouped. This is the third way a document is
DECLINED (`embed_done = -1`), beside `embed_slices` (app/engines/slice_scope.py)
and Wikipedia's smart choice (app/engines/embed_select.py, which asks here for
the plugins of `ONE_TEXT`); unlike those, the held-back issues are out of the
word index and the catalogue too, or one title would fill a page of them.

THE PARSE HOLDS BACK, THE PASS GIVES. The rdf stage writes an issue's row held
back, in the statement that marks it parsed (`at_parse`), so no issue is ever
indexed or embedded before its title's choice is made and the pipeline never
waits for it. Once nothing is left to parse, the pass gives each title's text
to one issue.

THE CHOICE. The issue that carries the text now keeps it; of several, one
embedded already; else the lowest native id. So a node that starts from the
same records chooses the same issue, and an issue added later re-indexes and
re-embeds nothing. When the carrier leaves (withdrawn at the origin, refused,
moved to another title) the next pass chooses again. The issues of one title
have the same text (the plugin writes only the periodical's), so which one is
chosen changes no words a search reads — where the libraries' own
descriptions differ, the chosen one's is what is found.

ITS COST: one walk of the titles' rows in the index's own order, title by
title, resumable from a cursor, after a whole scan or when a parse held
something back; never per round (`ready`: control rows by key, and one
indexed probe only while something is undecided)."""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Iterator

from ..store import db, one_text, sister_queries

KEY = "one_text"
#: counted up by the rdf stage with each batch that held an issue back or let
#: a title's carrier go: what the pass has not seen yet
NEW = "one_text_new"
#: the last whole scan's start (app/node/worker_acquire.py WALK_BEGAN_KEY): a
#: scan may have withdrawn a title's carrier
WALK = "corpus_walk_began"
DECLINED = -1
#: rows read at a time, and moves written in one transaction
WINDOW, MOVES = 20_000, 2_000


def _every(collection) -> bool:
    """`embed_select = "all"`: every issue carries its own text."""
    from . import embed_select
    return embed_select.policy(collection) == "all"


def _slices(collection) -> tuple[str, ...] | None:
    from . import slice_scope
    return slice_scope.embedded_slices(collection)


def _embeds(collection, slices: tuple[str, ...] | None, shelf: str | None) -> bool:
    """Does this node embed the slice a document is in (07 §7.8
    `embed_slices`)? The slice is the scheme's, from the row."""
    if slices is None:
        return True
    from ..pack import slicing
    from . import slice_scope
    return slice_scope.is_held(slicing.slice_hint(collection.plugin, {"bookshelves": shelf, "rdf_done": 1}), slices)


# ---------------------------------------------------------------- at the parse

def at_parse(con, collection, uid: str, said: dict[str, Any] | None, shelf: str | None) -> tuple[str, str, bool]:
    """For the rdf stage, inside its transaction: `(work, the columns its
    UPDATE also sets, is it in the catalogue index)` of a document just
    parsed; `said` is the plugin's word (`one_text_of`), None for a document
    that is no issue. An issue whose row carries its title's text keeps it
    while its title is the same."""
    sets, work, listed = [], "", True
    was = one_text.works_of(con, [uid]).get(uid)
    if said:
        before = one_text.read(was)
        # `said["text"]`: a sister's row, copied with the choice she wrote on it
        text = _every(collection) or bool(said.get("text")) or (one_text.carries(was) and before is not None
                                      and before["title"] == said["title"])
        work, listed = one_text.value(said["title"], said.get("date"), said.get("issue"), text=text), text
        if not text:
            con.execute("INSERT INTO control(key,value) VALUES(?,'1') ON CONFLICT(key) DO UPDATE SET "
                        "value=CAST(value AS INTEGER)+1", (NEW,))
    if one_text.held_back(was) == listed:
        sets.append("fts_done=0")                  # its words enter the index, or leave it
    want = 0 if listed and _embeds(collection, _slices(collection), shelf) else DECLINED
    sets.append(f"embed_done=CASE embed_done WHEN {DECLINED - want} THEN {want} ELSE embed_done END")
    return work, "".join("," + s for s in sets), listed


# ---------------------------------------------------------------- the state

def _state(con) -> dict[str, Any]:
    try:
        return json.loads(db.get_control(con, KEY) or "{}")
    except (TypeError, ValueError):
        return {}


def signature(con, collection) -> dict[str, Any]:
    """What the choice is made for, beside the rows themselves."""
    slices = _slices(collection)
    return {"every": _every(collection), "embed": list(slices) if slices is not None else None,
            "walk": db.get_control(con, WALK)}


def pending(con) -> bool:
    from ..store import config
    return con.execute(one_text.PENDING_SQL, (config.MAX_RETRIES,)).fetchone() is not None


def ready(con, collection) -> bool:
    """Nothing for the pass to do now: it is done for this policy, these
    slices and the last whole scan, and what the parse held back since is
    decided, or waits for the parse to finish."""
    state = _state(con)
    if not state and pending(con):
        return True                   # never run: the parse goes first, and holds back what is not chosen
    if not state.get("done") or state.get("signature") != signature(con, collection):
        return False
    return state.get("seen") == db.get_control(con, NEW) or pending(con)


# ---------------------------------------------------------------- the choice

def choose(issues: list[dict[str, Any]], *, every: bool, parsing: bool) -> tuple[set[int], bool]:
    """`(the rowids that carry the title's text, does the title wait)` of one
    title's rows. A title with no carrier waits while the parse has work left:
    chosen from the issues parsed so far, it would hang on their order."""
    held = [r for r in issues if r["held"]]
    if every:
        return {r["rid"] for r in held}, False
    standing = [r for r in held if one_text.carries(r["work"])]
    pool = standing or [r for r in held if r["rdf_done"]]
    if not pool or (parsing and not standing):
        return set(), parsing and bool(held)
    return {min(pool, key=lambda r: (r["embed_done"] != 1, int(r["native_id"])))["rid"]}, False


def _titles(con, cursor: tuple[str, int], stop=None) -> Iterator[list[dict[str, Any]]]:
    """Each title's rows, whole, in the index's order."""
    group: list[dict[str, Any]] = []
    title = None
    while stop is None or not stop.is_set():
        rows = con.execute(one_text.WALK_SQL, (*cursor, WINDOW)).fetchall()
        for r in rows:
            r = dict(r)
            t = (one_text.read(r["work"]) or {}).get("title")
            if group and t != title:
                yield group
                group = []
            title = t
            group.append(r)
        if len(rows) < WINDOW:
            if group:
                yield group
            return
        cursor = (rows[-1]["work"], int(rows[-1]["rid"]))


def _moves(collection, rows: Iterable[dict[str, Any]], carry: set[int], slices) -> Iterator[tuple]:
    """`(rowid, its word now, its word then, embed_done from, to)` of the rows the choice changes."""
    for r in rows:
        text = r["rid"] in carry
        done = r["embed_done"] or 0
        want = 0 if text and _embeds(collection, slices, r["bookshelves"]) else DECLINED
        moved = text != one_text.carries(r["work"])
        if not moved and (done == want or done == 1 or not r["held"]):
            continue
        yield r["rid"], r["work"], one_text.with_text(r["work"], text) if moved else r["work"], DECLINED - want, want


def decide(con, collection) -> dict[str, int]:
    """The counts the choice gives now, writing nothing."""
    out = {"titles": 0, "issues": 0, "carry_the_text": 0, "held_back": 0, "waiting": 0, "to_move": 0}
    every, slices, parsing = _every(collection), _slices(collection), pending(con)
    for group in _titles(con, (one_text.HEAD, 0)):
        carry, waits = choose(group, every=every, parsing=parsing)
        held = sum(1 for r in group if r["held"])
        out["titles"] += 1
        out["issues"] += held
        out["carry_the_text"] += len(carry)
        out["held_back"] += held - len(carry)
        out["waiting"] += waits
        out["to_move"] += sum(1 for _ in _moves(collection, group, carry, slices))
    return out


def _write(con, collection, moves: list[tuple], state: dict[str, Any]) -> None:
    """One transaction: the rows, their catalogue entries (committed before
    the marks, invariant 2) and the cursor. A row the parse has rewritten since
    it was read keeps what the parse wrote (`+work=?`)."""
    from ..store import catalog
    con.execute("BEGIN IMMEDIATE")
    try:
        given, taken = [], []
        for rid, was, now, frm, to in moves:
            text = was != now
            cur = con.execute(one_text.MOVE_SQL.format(fts=", fts_done=0" if text else ""), (now, frm, to, rid, was))
            if cur.rowcount and text:
                (given if one_text.carries(now) else taken).append(rid)
        for i in range(0, len(given), 500):
            part = given[i:i + 500]
            catalog.write(collection, [tuple(r) for r in con.execute(
                one_text.CATALOG_SQL.format(marks=",".join("?" * len(part))), part)])
        catalog.delete_rows(collection, taken)
        db.set_control(con, KEY, json.dumps(state))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def _apply_slices(con, collection, slices, stop) -> bool:
    """`embed_done` of every parsed document brought in line with the slices
    embedded, in rowid windows; an embedded one keeps its vectors. False when
    stopped (the next pass starts it again: a row already right is not written)."""
    top = int(con.execute(sister_queries.TOP).fetchone()[0] or 0)
    for lo in range(0, top, WINDOW):
        if stop is not None and stop.is_set():
            return False
        writes = []
        for r in con.execute(one_text.SLICE_WALK_SQL, (lo, lo + WINDOW)).fetchall():
            want = 0 if not one_text.held_back(r["work"]) and _embeds(collection, slices, r["bookshelves"]) \
                else DECLINED
            if r["embed_done"] == DECLINED - want:
                writes.append((want, r["rid"], r["embed_done"]))
        if writes:
            con.execute("BEGIN IMMEDIATE")
            try:
                con.executemany(one_text.SLICE_SQL, writes)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
    return True


def apply(con, collection, *, stop=None, log: Callable[[str], None] | None = None,
          force: bool = False) -> dict[str, Any]:
    """Each title's text given to one issue, and what the node embeds by slice
    (`embed_slices`: this pass owns the collection's marks). Resumable."""
    from ..store import catalog
    say = log or (lambda m: None)
    if ready(con, collection) and not force:
        return {"skipped": "up to date"}
    con.execute(one_text.INDEX)
    state, sig, seen = _state(con), signature(con, collection), db.get_control(con, NEW)
    parsing, slices, every = pending(con), _slices(collection), _every(collection)
    before = (state.get("signature") or {}).get("embed")
    run = {"signature": sig, "for": seen, "parsing": parsing}
    going = not force and not state.get("done") and all(state.get(k) == v for k, v in run.items())
    if not going:
        state = {**run, "cursor": [one_text.HEAD, 0], "done": False, "sliced": sig["embed"] == before}
    try:
        if not state["sliced"]:
            if not _apply_slices(con, collection, slices, stop):
                return {"interrupted": True}
            state["sliced"] = True
            db.set_control(con, KEY, json.dumps(state))
        out = {"titles": 0, "issues": 0, "waiting": 0, "moved": 0}
        moves: list[tuple] = []
        for group in _titles(con, (state["cursor"][0], int(state["cursor"][1])), stop):
            carry, waits = choose(group, every=every, parsing=parsing)
            out["titles"] += 1
            out["issues"] += len(group)
            out["waiting"] += waits
            moves += _moves(collection, group, carry, slices)
            # past the whole title: a row's own word sorts later once its text is taken
            state["cursor"] = [one_text.span(one_text.read(group[-1]["work"])["title"])[1], 0]
            if len(moves) >= MOVES:
                _write(con, collection, moves, state)
                out["moved"] += len(moves)
                moves = []
        out["moved"] += len(moves)
        if stop is not None and stop.is_set():
            _write(con, collection, moves, state)
            return {**out, "interrupted": True}
        # what waits is not seen: the first round that finds the parse done asks again
        _write(con, collection, moves, {"signature": sig, "seen": None if out["waiting"] else seen, "done": True})
    except catalog.CatalogUnavailable as e:
        return {"deferred": str(e)}
    if out["moved"] or force:
        say(f"one text per title: {out['titles']:,} titles of {out['issues']:,} issues, {out['moved']:,} rows moved"
            + (f", {out['waiting']:,} titles wait for the parse to finish" if out["waiting"] else ""))
    return out
