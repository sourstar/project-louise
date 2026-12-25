"""THE MAINTAINER'S PASSES, ONCE PER PARSE GROUP (operator, 2026-12-20: "le
sorelle condividono tutto il materiale che possono condividere, e se ci sono
lavori in corso da fare, questo viene fatto una sola volta"; 02 §2.7;
docs/notes/sisters-share-the-work.md W4).

What the index maintainer (app/node/worker_maintain.py `_maintain_one`)
takes from a sister instead of computing it, each by the key its result is
keyed on:

- the AMENDMENTS' re-derivation (`copy_amendments`): a version's rows, for
  the same record version (`text_index.same_record`), from a sister whose
  table is already at validity.AMENDMENTS_VERSION — nothing parsed, no part
  read;
- the ANCHOR document (`adopt_anchor`): the same URL fetched once a day;
- the edges and the facets read out of the record parts, and the content
  hashes of a part: by the part's pieces root, in app/ask/traverse.py,
  app/ask/ranges.py, app/ask/fieldvalues.py and app/share/possession.py
  (`sisters=` / `also=`): the same bytes give the same rows.

What is HER OWN, by rule, stays hers (app/hold/sister_work.py says why).

Standardized alternative: content addressing (the pieces root, BitTorrent
v2's) is the standard the part-keyed copies stand on; the record-keyed copy
is `same_record`'s, the parse copy's (app/hold/parse_share.py).
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

from app.store import sister_queries as _sq

from . import parse_share, text_index

#: the uid after which a copying sister's amendments copy resumes
AMENDMENTS_COPY_KEY = "validity_amendments_copy_cursor"
#: versions a transaction of the copy
COPY_WINDOW = 500

_W_REC = _sq.RECORD_ROW
_W_AMENDS = ("SELECT target, article, amending, day, kind FROM validity_amendments WHERE stated_by=? "
             "ORDER BY target, article, amending, day, kind")


def amendments_source(collection) -> Path | None:
    """The first sister of her parse group (the writer first) whose
    `validity_amendments` is at this build's version: where her re-derivation
    is copied from. None where none is yet (her writer re-derives first)."""
    from ..engines import validity
    for p in parse_share.group(collection).sources:
        try:
            with text_index.writer_reading(Path(p)) as wcon:     # one check, closed after it
                current = validity.amendments_current(wcon)
            if current:
                return Path(p)
        except sqlite3.Error:
            continue                      # a sister's manifest that cannot be read gives nothing
    return None


def _candidates(con, cursor: str, stale_only: bool, stale: set[str]) -> tuple[list[str], str | None]:
    """The next window of versions to rewrite after `cursor`, and where the
    cursor moves to (None: nothing is left): every version held, or from
    AMENDMENTS_STALE_ONLY_FROM only those still in the old labelled form (as
    the writer's own pass, worker_maintain). A stale stating uid with no
    version row is passed over, and left to the end (`orphans`)."""
    if not stale_only:
        uids = [r[0] for r in con.execute("SELECT uid FROM validity WHERE uid > ? ORDER BY uid LIMIT ?",
                                          (cursor, COPY_WINDOW))]
        return uids, (uids[-1] if uids else None)
    ahead = [u for u in sorted(stale) if u > cursor][:COPY_WINDOW]
    if not ahead:
        return [], None
    held = {r[0] for r in con.execute(
        f"SELECT uid FROM validity WHERE uid IN ({','.join('?' * len(ahead))})", ahead)}
    return [u for u in ahead if u in held], ahead[-1]


def copy_amendments(con, collection, source: Path, *,
                    should_stop: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """Her `validity_amendments` brought to AMENDMENTS_VERSION from her
    sister's: each version's rows copied where the sister holds the same
    record version parsed without error — the rows her own re-derivation
    would write, since the parse key pins the plugin and its hook. A version
    the sister does not hold the same is treated as the writer's pass treats
    a version no readable part holds: left as it is, its rdf stage reset only
    where it still holds a row of the old labelled form (the parse copy then
    brings its statements, `worker_rdf.copy_round`).

    Windows of COPY_WINDOW versions from a cursor, each in one `BEGIN
    IMMEDIATE` with the cursor (invariant 2; the sister read outside it, and
    her own row read again inside, so a copy never lands on a version
    re-parsed meanwhile); the version marked last. `{copied, reset, windows, done}`."""
    from ..engines import validity
    from ..store import db
    stale_only = validity.amendments_version(con) >= validity.AMENDMENTS_STALE_ONLY_FROM
    stale = validity.stale_versions(con)
    day = validity.today(collection)
    copied = reset = windows = 0
    while not should_stop():
        cursor = str(db.get_control(con, AMENDMENTS_COPY_KEY, "") or "")
        uids, last = _candidates(con, cursor, stale_only, stale)
        if last is None:
            con.execute("BEGIN IMMEDIATE")
            try:
                orphans = sorted({r[0] for r in con.execute(
                    f"SELECT DISTINCT stated_by FROM validity_amendments a WHERE {validity.STALE_LABELLED} "
                    f"AND NOT EXISTS (SELECT 1 FROM validity v WHERE v.uid = a.stated_by)")})
                reset += _reset(con, orphans)
                validity.mark_amendments_current(con)
                con.execute("DELETE FROM control WHERE key=?", (AMENDMENTS_COPY_KEY,))
                con.execute("COMMIT")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
            return {"copied": copied, "reset": reset, "windows": windows, "done": True}
        mine = _rows(con, uids)
        plan: dict[str, tuple[tuple, list]] = {}
        # one window, one connection on the sister's manifest, closed with it
        # (`text_index.writer_reading`: nothing of hers stays open between units)
        with text_index.writer_reading(Path(source)) as wcon:
            wcon.execute("BEGIN")         # one read state of the sister: a row and its statements together
            try:
                for u in uids:
                    m = mine.get(u)
                    w = wcon.execute(_W_REC, (u,)).fetchone()
                    if m is None or w is None or not w["rdf_done"] or w["error"] is not None \
                            or not text_index.same_record(m, w):
                        continue
                    plan[u] = (tuple(m), [tuple(r) for r in wcon.execute(_W_AMENDS, (u,))])
            finally:
                wcon.commit()
        con.execute("BEGIN IMMEDIATE")
        try:
            now = _rows(con, list(plan))
            pairs = [(u, rows) for u, (seen, rows) in plan.items()
                     if u in now and tuple(now[u]) == seen]
            done = {u for u, _rows_ in pairs}
            validity.write_amendments(con, pairs, day=day)
            reset += _reset(con, [u for u in uids if u in stale and u not in done])
            db.set_control(con, AMENDMENTS_COPY_KEY, last)
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        copied += len(pairs)
        windows += 1
    return {"copied": copied, "reset": reset, "windows": windows, "done": False}


def _rows(con, uids: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for i in range(0, len(uids), 500):
        part = uids[i:i + 500]
        for r in con.execute(_sq.RECORDS_BY_UIDS.format(marks=",".join("?" * len(part))), part):
            out[r["uid"]] = r
    return out


def _reset(con, uids: list[str]) -> int:
    n = 0
    for i in range(0, len(uids), 500):
        part = uids[i:i + 500]
        n += con.execute(_sq.RESET_RDF_BY_UIDS.format(marks=",".join("?" * len(part))),
                         part).rowcount
    return n


# ---- the certifier's anchor: one fetch a day per URL -----------------------------

def adopt_anchor(root: Path, collection, *, now: float | None = None) -> str | None:
    """A sister's anchor document fetched from the same URL since her own
    last one, and less than a refresh period ago, recorded as hers at the
    time it was fetched (a document travels with the time it was true):
    the name of the sister, or None — then she fetches it herself (the
    first due of the group does, the others take it)."""
    from . import anchor as anchor_mod
    codex = getattr(collection, "codex", None)
    cert = getattr(codex, "certifier", None)
    if cert is None:
        return None
    now = time.time() if now is None else now
    mine = (anchor_mod.read_state(root, collection.name, codex) or {}).get("fetched_at")
    best: tuple[float, str, dict] | None = None
    for s in parse_share.sisters(collection):
        sc = getattr(s, "codex", None)
        scert = getattr(sc, "certifier", None)
        if scert is None or scert.anchor != cert.anchor:
            continue
        st = anchor_mod.read_state(root, s.name, sc) or {}
        at, doc = st.get("fetched_at"), st.get("document")
        if not doc or at is None or now - float(at) >= anchor_mod.REFRESH_S:
            continue
        if mine is not None and float(at) <= float(mine):
            continue
        if best is None or float(at) > best[0]:
            best = (float(at), s.name, doc)
    if best is None:
        return None
    anchor_mod.record(root, collection.name, codex, document=best[2], now=best[0])
    return best[1]
