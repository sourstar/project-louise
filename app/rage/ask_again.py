"""WHAT THE ORIGIN DID NOT GIVE, ASKED AGAIN ON REQUEST (operator,
2026-12-10, verbatim: "If not already, add to RAGE a manual trigger to
force the check of the entries that it has not been possible to fetch from
source and that have been held back. Add it to the collection's options.").

A fetch pass (app/acquire/engine.py) HOLDS BACK, for every collection:

  * a DEGRADED unit (app/rage/degraded.py): kept with the parts its origin
    did not give, asked again only when the origin shows a change;
  * a unit the origin said it DOES NOT SERVE (spec.UnitFetcher `unserved`:
    the Met's objects its API answers 404 for), asked again only when its
    bulk shows it changed;
  * a file whose last attempt FAILED, waiting out its backoff
    (engine.RETRY_BACKOFF_S, up to two hours).

ASK AGAIN (`request`; the Library's Options › "ask the origin again",
`louise hold collection ask-again <collection>`) makes the collection's
NEXT fetch pass ask every one of them once, whatever those rules say, and
the worker starts that pass at once (or as soon as the pass running ends).
Two rules still hold, because they protect the node, not the units: the
endpoint's cool-down after the origin REFUSED us (a 429, a 403: asked
again, we would be blocked), and bulk first (the pass's `prepare` runs
first, as in every pass; CLAUDE.md, "THE BULK FIRST").

What is asked again and what it gave is said in the pass's planning line
and in one line at its end. The request is a one-shot: recorded in the
collection's own manifest (its physical identity, never its name), read by
the pass's planning, and cleared when a pass that took it RUNS TO ITS END.
A pass stopped, held back or ended by a busy manifest leaves it for the
next pass, which asks what is still held back AND was not asked under the
same request: ONCE PER PRESS, however many passes it takes. A pass that
stops records the units it asked (`record_asked`, beside the request under
its own key, so the request a card reads stays small), and the next pass
leaves them to their usual rule (`asked_under`; review of 44a0ec9c, 3: the
Met's passes are stopped for days, and each restart re-asked its whole
unserved ledger). A newer press starts a new record. A unit the pass could not ask — the
origin refused us, the day's request cap, a unit that waits for its
listing — is counted in the end line and goes back to its usual rule:
never asked again pass after pass on one press.

THE PASS'S SET (`begin`/`asked`/`end`): the units this pass asks again,
by their completion mark's path, for a unit fetcher that would otherwise
answer a held unit from disk (Cellar's TreeUnits: a degraded unit whose
origin shows no change; the Met: a held object re-fetched whole). Process-
local, as the engine's `_revised_in_pass` is: the pass and its fetcher run
in one process.

The standard alternative is a job queue with per-item retry policies
(Celery's `retry`, Sidekiq's dead set with "retry now"): what the engine's
own ledgers already are, per kind. Adopting one would pay where a second
engine fetched beside ours; there is one.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import degraded

#: the request, in the collection's manifest `control` table
KEY = "rage_ask_again"
#: the units asked under it by passes that stopped before their end
ASKED_KEY = "rage_ask_again_asked"
#: how many threads look for degraded marks among the held units (a stat
#: each: I/O, so threads — CLAUDE.md "Multi-threading is a must")
LOOK_THREADS = 16
#: units a thread looks at in one go
LOOK_CHUNK = 2048
#: how long the request waits for a busy manifest before it says so
ASK_BUSY_MS = 10_000


def request(con, *, by: str) -> dict:
    """The next pass asks again everything held back. Recorded in the
    collection's manifest (`con`), replacing a request not yet taken (one
    request is one pass's worth: two presses ask once). Returns it."""
    entry = {"id": uuid.uuid4().hex, "by": by or "unnamed",
             "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    con.execute("INSERT INTO control(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (KEY, json.dumps(entry)))
    return entry


def pending(con) -> dict | None:
    """The request not yet satisfied, or None."""
    row = con.execute("SELECT value FROM control WHERE key=?", (KEY,)).fetchone()
    raw = row[0] if row else None
    if not raw:
        return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return got if isinstance(got, dict) and got.get("id") else None


def settle(con, entry: dict) -> bool:
    """`entry` satisfied: cleared, unless a newer request replaced it
    meanwhile (that one is the next pass's). A read, then a write: BEGIN
    IMMEDIATE (CLAUDE.md: under WAL a deferred read fails its upgrade)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        now = pending(con)
        cleared = now is not None and now.get("id") == entry.get("id")
        if cleared:
            con.execute("UPDATE control SET value='' WHERE key IN (?,?)", (KEY, ASKED_KEY))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return cleared


def asked_under(con, entry: dict | None) -> set[str]:
    """The units passes under `entry` asked already (`record_asked`): left to
    their usual rule by the next pass. Empty for another request's record."""
    if not entry:
        return set()
    row = con.execute("SELECT value FROM control WHERE key=?", (ASKED_KEY,)).fetchone()
    try:
        got = json.loads(row[0]) if row and row[0] else None
    except (TypeError, ValueError):
        return set()
    if not isinstance(got, dict) or got.get("id") != entry.get("id"):
        return set()
    return {str(r) for r in got.get("asked") or ()}


def record_asked(con, entry: dict, rel_paths) -> bool:
    """A pass under `entry` that stopped before its end asked these units:
    added to the record, where `entry` is still the request (a newer press
    starts its own). BEGIN IMMEDIATE: a read, then a write."""
    con.execute("BEGIN IMMEDIATE")
    try:
        now = pending(con)
        kept = now is not None and now.get("id") == entry.get("id")
        if kept:
            asked = sorted(asked_under(con, entry) | {str(r) for r in rel_paths})
            con.execute("INSERT INTO control(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (ASKED_KEY, json.dumps({"id": entry.get("id"), "asked": asked})))
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return kept


def degraded_among(corpus_dir: Path, rel_paths: list[str], *,
                   threads: int = LOOK_THREADS) -> set[str]:
    """Of the units `rel_paths` (completion marks under `corpus_dir`), the
    ones RAGE marked degraded: a stat of each one's mark, on `threads`
    threads. Only a re-check pays it, once."""
    corpus = Path(corpus_dir)
    rels = list(rel_paths)
    if not rels:
        return set()

    def look(chunk: list[str]) -> list[str]:
        # a mark naming only withheld parts is not degraded (degraded.py)
        return [r for r in chunk if degraded.path_of(corpus / r).is_file() and degraded.is_degraded(corpus / r)]

    chunks = [rels[i:i + LOOK_CHUNK] for i in range(0, len(rels), LOOK_CHUNK)]
    found: set[str] = set()
    with ThreadPoolExecutor(max_workers=max(1, min(threads, len(chunks))),
                            thread_name_prefix="rage-held-back") as pool:
        for got in pool.map(look, chunks):
            found.update(got)
    return found


def refusal(collection) -> tuple[str, str] | None:
    """Why `collection`'s origin cannot be asked again by this node — its kind
    ("not-fetched", "fetch-off", "licence") and the reason in plain words —
    or None where it can: it is fetched by this node (a spec for its plugin,
    its fetch on) and its licence is acknowledged (invariant 9,
    `licensing.require_ack`, THE resolution)."""
    from ..acquire.specs import ACQUIRE_REGISTRY
    from ..acquire.spec import LicenseAckRequiredError
    from ..engines import licensing
    if ACQUIRE_REGISTRY.get(collection.plugin) is None:
        return ("not-fetched", f"{collection.name} is not fetched from an origin by this node: "
                               f"there is nothing held back to ask again")
    if not collection.acquire_enabled:
        return ("fetch-off", f"{collection.name}'s fetch is off on this node: turn it on "
                             f"(acquire_enabled) to ask its origin again")
    try:
        licensing.require_ack(collection, use="its origin is asked")
    except LicenseAckRequiredError as e:
        return ("licence", str(e))
    return None


def ask(collection, *, by: str) -> dict:
    """The whole request, as the Library's Options and the CLI make it:
    recorded in the collection's manifest, said in its log, and the worker
    woken (node_state `request_ask_again`), which starts the fetch now — or
    as soon as the one running ends. Call `refusal` first."""
    from ..store import db, node_state
    con = db.connect(collection)
    try:
        con.execute(f"PRAGMA busy_timeout={ASK_BUSY_MS}")    # a page's request: a bounded wait
        entry = request(con, by=by)
        db.log_event(con, "info", "acquire",
                     f"the origin will be asked again for what it held back ({said(entry)}): the degraded "
                     f"units, those it said it does not serve and those waiting out a backoff, once each, "
                     f"in the next fetch pass")
    finally:
        con.close()
    node_state.request_ask_again(collection.name)
    return {"collection": collection.name, "asked": entry,
            "says": f"{collection.name}: its origin is asked again for what it held back — its fetch starts "
                    f"now, or as soon as the one running ends; the collection's log says what it gave"}


_lock = threading.Lock()
#: corpus dir (as named by the pass) -> the completion marks' paths the pass
#: asks again, as strings
_asked: dict[str, frozenset[str]] = {}


def begin(corpus_dir: Path, rel_paths) -> None:
    """The pass over `corpus_dir` asks these units again."""
    base = Path(corpus_dir)
    with _lock:
        _asked[str(base)] = frozenset(str(base / r) for r in rel_paths)


def end(corpus_dir: Path) -> None:
    with _lock:
        _asked.pop(str(Path(corpus_dir)), None)


def asked(dest: Path) -> bool:
    """Is the unit whose completion mark is `dest` asked again in a pass
    running now? A fetcher asks it before answering a held unit from disk."""
    key = str(Path(dest))
    with _lock:
        return any(key in s for s in _asked.values())


def said(entry: dict) -> str:
    """The request in words, for a log line."""
    return f"asked {entry.get('at', '?')} by {entry.get('by', '?')}"


__all__ = ["KEY", "ASKED_KEY", "request", "pending", "settle", "asked_under", "record_asked", "refusal",
           "ask", "degraded_among", "begin", "end", "asked", "said"]
