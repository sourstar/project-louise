"""Validity — one record per Expression, and the version in force at a date
chosen BY KEY, never by similarity (docs/notes/normattiva-multivigenza-review.md
§3.2–§3.3; 05 §5.1 and 07 §7.3 as amended 2026-10-12; invariant 4).

A collection whose Codex `profile` declares a validity axis —

    {"validity": {"kind": "versions-per-work",
                  "from": "extra.vigenza_from", "work": "extra.eli_work"}}

— holds every version of every Work as its own record. The record carries
the START of its validity (origin information). Its END is not in the
record: no form of the origin states it, it is the next version's start,
and 02 §2.3 says a record carries nothing that can be computed from it. So
the end is DERIVED here, node-locally, into the manifest's `validity`
table and from there into three columns of the text index and the vector
table — `valid_from` (an integer YYYYMMDD, the record's own start),
`valid_to` (the same form, `OPEN` while in force) and `shown` (1 on the
Work's version shown TODAY, `shown_index`) — so that a search filters by a
column range and never by a list of ids (05 §5.2's filter takes at most
20,000; the law holds 190,000 acts).

THE VERSION SHOWN IS THE ONE IN FORCE TODAY (operator, 2026-11-16, "It
should", amending 05 §5.1's "the latest text": 147 Normattiva laws showed
a text that takes effect only later — L. 232/2016 its 2027-01-01 version).
Of the Work's versions that have text, `shown` is on:
  * the one in force today (`valid_from <= today < valid_to`);
  * else the latest that started before today — a repealed or expired act
    in the last text it had, labelled (eli-legal-plugins.md §5.7), and a
    text suspended today by a version without text in the last one before;
  * else, every version still to come, the EARLIEST: the text that will
    first apply (a law in its vacatio legis is found, labelled with its
    start, never hidden until it applies).
"Today" is the collection's clock (its Codex's `origin.clock`; UTC without
one). It moves, so the flag is ROLLED once a day (`roll`, the index
maintainer): the Works whose text version starts in the days since the
last roll are recomputed, their moved rows' stages reset as the rdf stage
resets them — a handful a day; nothing is re-embedded (sync_columns). The
flag stays stored, and the filter `shown = 1`, rather than resolved at
read time: a read-time filter needs a second per-row bit (the Work's first
version) whose first setting re-indexes nearly every record's text, where
the roll moves only the Works whose version today differs.

What a search does for such a collection (05 §5.1, amended):
  * without `--as-of`: `shown = 1` — one record per Work, the version shown
    today (above);
  * with `--as-of D`: `valid_from <= D < valid_to`, both bounds columns.
    The id's high digits are NOT the lower bound: they sort by the date
    the member NAME carries, which for an original is its publication,
    while its validity starts at its entry into force, up to fifteen days
    later (normattiva `original_start`; a query in that fortnight must
    not return it). Versions of one Work are contiguous, so exactly one
    is admitted per Work: no two versions ever meet in a leg or in RRF.
  * the snapshot chain's as-of (app/ask/asof.py) does not apply: the chain
    is transaction time, when the origin's state was held; validity is
    valid time. [R6]/[R7] of the review.

How the columns stay current: the rdf stage records a version and
recomputes its Work's chain (`record`); a neighbour whose (valid_to,
shown) moved gets `fts_done=0, embed_done=0`, so its own stages rewrite
its index rows (the fts stage re-adds its chunks with the new fields; the
embed stage reuses every vector and `sync_columns` updates the two
columns in place) — no new selection, no new stage. `synced = 0` marks a
row whose index columns may still lag, for a peer on which those stages
do not run (embed off, an import-only copy): the index maintainer drains
it (`sync_vectors`).

What ends a chain from OUTSIDE it (review §3.2, case 2): a version of
another Work may state that this Work is repealed in full from a day —
the plugin's optional `closures(doc)` yields `(key, day)` pairs, the Work
by one of its canonical ids. The rdf stage records them in
`validity_closures` keyed on the stating uid (delete-then-insert, so a
re-parse that no longer states a repeal withdraws it), each version's
`keys` in `validity_works`, and `recompute` closes the LAST version of a
Work that still has text at the earliest closure later than its start —
whichever of the two records arrived first. A closure earlier than the
last version's start is contradicted by that version and ignored; a Work
whose last word is a repeal state is closed by it already (case 1).

`OPEN` is an INDEX sentinel and never reaches a record: 09 §9.5's record
has no end-of-validity key at all.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

from ..plugins import eli

OPEN = 99_999_999          # "still in force", in the index columns only
#: the day an id sorts under is read back by the layout's own decoder
#: (app/plugins/eli.py `id_day`): never arithmetic on the id here
COLUMNS = ("valid_from", "valid_to", "shown")


def current_columns(native_id: int) -> dict[str, int]:
    """The three columns of a record the table does not know (none recorded
    yet, or imported vectors): "current", starting at the date in the id's
    high digits, until its own rdf stage or the maintainer says otherwise."""
    return {"valid_from": eli.id_day(int(native_id)), "valid_to": OPEN, "shown": 1}


@dataclass(frozen=True)
class Validity:
    from_key: str          # "extra.vigenza_from": the record field holding the start of validity
    work_key: str          # "extra.eli_work": the record field naming the Work
    kind: str = "versions-per-work"


def _validity_block(profile) -> Validity | None:
    if not isinstance(profile, dict):
        return None
    v = profile.get("validity")
    if not isinstance(v, dict) or not v.get("from") or not v.get("work"):
        return None
    return Validity(from_key=str(v["from"]), work_key=str(v["work"]),
                    kind=str(v.get("kind") or "versions-per-work"))


def from_plugin(plugin) -> Validity | None:
    """What the plugin declares as its default profile (the template copies
    it into the Codex at `create`)."""
    return _validity_block(getattr(plugin, "default_profile", None))


def declared(collection) -> Validity | None:
    """The Codex's declaration where there is a Codex; a collection without
    one (a test's, a pre-Codex manifest) falls back to its plugin's default,
    which is what `create` would have written."""
    if collection is None:
        return None
    codex = getattr(collection, "codex", None)
    if codex is not None:
        return _validity_block(getattr(codex, "profile", None))
    plugin = None
    get = getattr(collection, "plugin_instance", None)
    if callable(get):
        try:
            plugin = get()
        except Exception:   # noqa: BLE001 — no plugin, no declaration
            plugin = None
    return from_plugin(plugin) if plugin is not None else None


def day_int(text: str | date) -> int:
    """`2001-02-01` → 20010201, the form the id's high digits and the
    columns use (07 §7.3: a date is YYYY-MM-DD and nothing shorter)."""
    if isinstance(text, date):
        return text.year * 10000 + text.month * 100 + text.day
    s = str(text)
    if len(s) != 10 or s[4] != "-" or s[7] != "-" or not (s[:4] + s[5:7] + s[8:]).isdigit():
        raise ValueError(f"not a YYYY-MM-DD date: {text!r}")
    return int(s[:4] + s[5:7] + s[8:])


def day_text(n: int | None) -> str | None:
    if n is None or n == OPEN:
        return None
    s = f"{int(n):08d}"
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def _field(doc, key: str):
    if key.startswith("extra."):
        return (doc.extra or {}).get(key[len("extra."):])
    return getattr(doc, key, None)


def of_doc(doc, v: Validity, plugin=None) -> dict[str, Any] | None:
    """What the rdf stage records about one parsed document, or None when
    the document names no start of validity or no Work (then it is not a
    version of anything and takes no part in the filter). With the plugin:
    the Work's canonical ids and the closures this version states."""
    start, work = _field(doc, v.from_key), _field(doc, v.work_key)
    if not start or not work:
        return None
    try:
        start_i = day_int(str(start))
    except ValueError:
        return None
    in_force = (doc.extra or {}).get("in_force")
    # a start the origin did not state, and why it was taken (NeuRIS's test
    # phase, parser 4): said on every result that shows it (`describe`)
    basis = (doc.extra or {}).get("valid_from_provisional")
    out: dict[str, Any] = {
        "from": start_i, "work": str(work), "start_basis": str(basis) if basis else None,
        "has_text": any((body or "").strip() for _, body in (doc.sections or [])),
        "in_force": None if in_force is None else int(bool(in_force)),
        "keys": [str(k) for k in (doc.keys or [])], "closes": []}
    fn = getattr(plugin, "closures", None) if plugin is not None else None
    if fn is not None:
        for key, day in fn(doc):
            try:
                out["closes"].append((str(key), day_int(str(day))))
            except ValueError:
                continue       # a day the origin wrote unreadably closes nothing
    if plugin is not None:
        out["amends"] = amendments_of_doc(doc, plugin)
        out["changes_end"] = ends_at_amendment(plugin)
    return out


# ---- what changed what (piece 3, operator 2026-11-08) -------------------------
#
# SAT-Graph RAG (de Martim 2025) makes the amending ACTION a first-class node:
# "what changed art. X, when, by which act" is answered by traversal, never by
# similarity. Here it is one derived table, `validity_amendments`, filled from
# what each version states — ONE mechanism for every legal plugin:
#   * by default from its `relations()` edges: `eli:amends` / `eli:repeals`
#     (this version changes the edge's target) and `eli:amended_by` /
#     `eli:repealed_by` (the target changed this version's own work);
#   * where the plugin knows more, its optional `amendments(doc)` hook: the
#     article inside the target and the day it applies (Normattiva's
#     modifications name both).
# THE STANDARD, NOT ADOPTED WHOLE: the ELI ontology's `eli:amends` /
# `eli:amended_by` and Akoma Ntoso's `activeModifications` are what each
# statement is read from; a triple store (SPARQL over ELI) would answer the
# same questions and is a second database for one table.

ACTIVE = {"eli:amends": "amends", "eli:repeals": "repeals"}
PASSIVE = {"eli:amended_by": "amended_by", "eli:repealed_by": "repealed_by"}


@dataclass(frozen=True)
class Amendment:
    """One amendment a version states. Active (`amending` empty): this
    version changes `target`. Passive: `amending` changed `target`, this
    version's own work."""
    target: str
    kind: str
    article: str = ""
    amending: str = ""
    day: str | None = None
    #: the annex of `target` the article is held under, where the origin
    #: names one (Normattiva's "CODICE CIVILE-art. 2441"); "" for none
    annex: str = ""


_ARTICLE_WORD = re.compile(r"^(?:art(?:icolo|icle|ikel|\.)?|§+|para(?:graph)?)\s*", re.I)


def article_token(text: str | None) -> str:
    """One spelling of an article across the four systems, for matching a
    citation with a statement: lower case, the word for "article" and the
    spaces gone — "Art. 5-bis" → "5bis", "art5" → "5", "§ 823" → "823",
    "L. 121-1" → "l121-1", "Article 5" → "5"."""
    t = _ARTICLE_WORD.sub("", str(text or "").strip())
    t = re.sub(r"[\s._]+", "", t).lower()
    return re.sub(r"(?<=\d)-(?=[a-z])", "", t)


def annex_key(name: str | None) -> str:
    """One spelling of an annex's name, for matching a statement, a chunk
    label and the codes table: whitespace normalised, case AS HELD — an
    exact, case-sensitive match on every side (architecture session,
    2026-11-12: München counted every labelled fragment aimed at the 8 annex
    codes on the node, each the held section label exactly, case included,
    no case-only variant)."""
    return " ".join(str(name or "").split())


#: between an annex and its article in `validity_amendments.article`
ANNEX_SEP = "|"


def stored_article(annex: str | None, article: str | None) -> str:
    """The `article` column's ONE token (architecture session, 2026-11-12):
    `<annex_key>|<token>` where the destination names its annex
    (`CODICE CIVILE|2441`, the annex as held, case kept), the bare token otherwise (a structured code, a
    decree's own article, an AKN `~art_N`, a bare `#1`), '' for the whole
    act. The table's key is unchanged; nothing to migrate but the rows."""
    tok = article_token(article)
    key = annex_key(annex)
    return f"{key}{ANNEX_SEP}{tok}" if key and tok else tok


def amendments_of_doc(doc, plugin) -> list[tuple]:
    """`(target, article, amending, day int|None, kind)` for each amendment
    the document states — `article` as `stored_article` writes it: the
    plugin's hook where it has one, else its edges. Deterministic, sorted,
    each once."""
    hook = getattr(plugin, "amendments", None)
    found: list[Amendment] = []
    if hook is not None:
        found = list(hook(doc))
    else:
        rel = getattr(plugin, "relations", None)
        own = next(iter(sorted(doc.keys or [])), "")
        for e in (rel(doc) if rel is not None else ()):
            t = str(getattr(e, "type", "") or "")
            if t in ACTIVE:
                found.append(Amendment(target=str(e.to), kind=ACTIVE[t]))
            elif t in PASSIVE and own:
                found.append(Amendment(target=own, kind=PASSIVE[t], amending=str(e.to)))
    out = set()
    for a in found:
        day = None
        if a.day:
            try:
                day = day_int(str(a.day))
            except ValueError:
                day = None
        out.add((str(a.target), stored_article(a.annex, a.article), str(a.amending or ""), day, str(a.kind)))
    return sorted(out, key=lambda r: (r[0], r[1], r[2], r[3] or 0, r[4]))


def _record_amendments(con, by_uid: str, rows) -> set[str]:
    """This version's statements replace what it stated before (delete-then-
    insert on the stating uid). Returns the Works keyed by any target it
    states now or stated before: an amendment may end a Work's last version
    (`first_change`), so their chains are recomputed by the caller."""
    rows = list(rows)
    old = {r[0] for r in con.execute("SELECT target FROM validity_amendments WHERE stated_by=?", (by_uid,))}
    con.execute("DELETE FROM validity_amendments WHERE stated_by=?", (by_uid,))
    con.executemany("INSERT OR IGNORE INTO validity_amendments(stated_by, target, article, amending, day, kind) "
                    "VALUES(?,?,?,?,?,?)", [(by_uid, *r) for r in rows])
    keys = sorted(old | {str(r[0]) for r in rows})
    out: set[str] = set()
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        out |= {r[0] for r in con.execute(
            f"SELECT work FROM validity_works WHERE key IN ({','.join('?' for _ in part)})", part)}
    return out


#: the statements that do NOT change a Work's text from a day
#: (`first_change`): a repeal of the WHOLE act (`article` '') ends it through
#: `closures` (review §3.2 case 2), never here — the edges' kinds and the
#: origin's own (Normattiva's `repeal`). Every other kind is a change: the
#: edges' `amends` / `amended_by`, the origin's `substitution`, `insertion`,
#: a `repeal` of one article, …
WHOLE_REPEALS = ("repeals", "repealed_by", "repeal")


#: THE CHAIN RULE 2 IS A PLUGIN'S DECLARATION (München's second count,
#: 2026-11-21): Normattiva, LEGI and NeuRIS publish EVERY version with its
#: own start and end (vigenza, DATE_FIN, the expressions) — the origin's own
#: word on which text is in force, which a statement in another act must
#: not override (Normattiva's 20,365 "insertion" ends: the salva-leggi lists
#: and pre-1946 conversions; legi_F's 14,382). EUR-Lex's base holds an act's
#: ORIGINAL and its consolidations only as a slice fetched on request: there
#: nothing says the original's text is current, and a held amendment is the
#: corpus's word that it is not (76,922). A plugin declares it with
#: `VALIDITY_ENDS_AT_AMENDMENT = True`; the manifest keeps the declaration
#: (`declare_changes_end`), so a chain recomputed without the plugin at hand
#: follows it.
CHANGES_END_KEY = "validity_changes_end"


def ends_at_amendment(plugin) -> bool:
    return bool(getattr(plugin, "VALIDITY_ENDS_AT_AMENDMENT", False))


def declare_changes_end(con, on: bool) -> bool:
    """The manifest's declaration set to `on`, inside the caller's
    transaction; True when it moved (its chains then need `rechain`)."""
    from app.store import db
    was = changes_end(con)
    if was != bool(on):
        db.set_control(con, CHANGES_END_KEY, "1" if on else "0")
        return True
    return False


def changes_end(con) -> bool:
    """Whether a held amendment ends a Work's last version in this manifest
    (one primary-key read)."""
    from app.store import db
    return str(db.get_control(con, CHANGES_END_KEY, "0") or "0") == "1"


#: a day from which nothing is dated: LEGI's DATE_DEBUT/DATE_FIN for "a date
#: still to be fixed" (2999-01-01), the CDM's open end (9999-12-31). A
#: statement on or after it names no day (`first_change`)
UNDATED_FROM = 29_990_101


#: a Work's statements of change (`first_change_detail`), plan-checked
CHANGES_SQL = (
    "SELECT a.stated_by, a.target, a.article, a.amending, a.day, a.kind, s.work, s.valid_from "
    "FROM validity_works k JOIN validity_amendments a ON a.target = k.key "
    "LEFT JOIN validity s ON s.uid = a.stated_by "
    f"WHERE k.work = ? AND (a.kind NOT IN ({','.join('?' for _ in WHOLE_REPEALS)}) OR a.article != '')")


#: one key's statements of change (`first_change_detail` with a cache): the
#: Works of one target share its keys — EUR-Lex: 24 language Works on one
#: `celex:` key — so a batch reads each key's statements once
KEY_CHANGES_SQL = (
    "SELECT a.stated_by, a.target, a.article, a.amending, a.day, a.kind, s.work, s.valid_from "
    "FROM validity_amendments a LEFT JOIN validity s ON s.uid = a.stated_by "
    f"WHERE a.target = ? AND (a.kind NOT IN ({','.join('?' for _ in WHOLE_REPEALS)}) OR a.article != '')")


def _statements(con, work: str, cache: dict | None) -> list:
    """The Work's statements of change: by one query (CHANGES_SQL) without a
    cache; with one, each of its keys' statements read once for the cache's
    life (KEY_CHANGES_SQL), which the caller bounds to a span in which no
    statement is written (`recompute_many`)."""
    if cache is None:
        return con.execute(CHANGES_SQL, (work, *WHOLE_REPEALS)).fetchall()
    out: list = []
    for (key,) in con.execute("SELECT key FROM validity_works WHERE work=?", (work,)):
        if key not in cache:
            cache[key] = con.execute(KEY_CHANGES_SQL, (key, *WHOLE_REPEALS)).fetchall()
        out += cache[key]
    return out


def first_change_detail(con, work: str, after: int, cache: dict | None = None) -> tuple[int, dict] | None:
    """`(day, statement)` of the earliest change after `after` that a held
    statement says the Work's text underwent (2026-11-21, the EUR-Lex5
    review's V3/V4): an amending act's own statement on any of the Work's
    canonical ids — from the day it names, else the day its own validity
    starts — or a version of the Work naming the act that amended it and
    the day. That day the NEXT version starts, whether or not this
    collection holds it: the text held before it is not the text in force
    after it.

    A STATEMENT IS DATED BY ITS FIRST VERSION (München's measurement,
    2026-11-21: legi_F 161,627 Works and Normattiva 28,418 read as ended
    where both hold every version). An amending act's later versions repeat
    the statements of its first — LEGI's links on every version of the
    amending article, Normattiva's day falling back to each version's own
    start — so the day of a statement is the EARLIEST the amending Work
    gives it, per (amending Work, target, article, kind); a repetition is
    not a change. A day on or after UNDATED_FROM names none. An act's
    statement on itself (a version of the same Work) is not a change from
    outside. Indexed: the Work's keys (idx_validity_works_work), their
    statements (the amendments' target index), each stating version by its
    uid; grouped here (a Work's statements: tens, a code's thousands)."""
    rows = _statements(con, work, cache)
    first: dict[tuple, tuple[int, dict]] = {}
    for stated_by, target, article, amending, day, kind, s_work, s_from in rows:
        if amending:                                   # passive: the Work's own version names its amender
            key, d = ("by", str(amending), target, article, kind), day
        else:
            if s_work is not None and str(s_work) == work:
                continue                               # the act on itself
            key = ("act", str(s_work) if s_work is not None else str(stated_by), target, article, kind)
            d = day if day is not None else s_from
        if d is None or int(d) >= UNDATED_FROM:
            continue
        d = int(d)
        if key not in first or d < first[key][0]:
            first[key] = (d, {"stated_by": stated_by, "target": target, "article": article,
                              "amending": amending or s_work or stated_by, "kind": kind,
                              "day": day, "stating_from": s_from})
    later = [v for v in first.values() if v[0] > int(after)]
    return min(later, key=lambda v: (v[0], str(v[1]["stated_by"]))) if later else None


def first_change(con, work: str, after: int, cache: dict | None = None) -> int | None:
    """The day of `first_change_detail`, or None."""
    got = first_change_detail(con, work, after, cache)
    return got[0] if got is not None else None


def changed_at(con, work: str, version: dict) -> int | None:
    """The day the Work's text changed after `version`, where that is what
    ended it: its last version, ended by a held amendment (`first_change`)
    and not by a repeal on or before that day. None otherwise."""
    end = version.get("valid_to")
    if end is None or not changes_end(con):
        return None
    later = con.execute("SELECT 1 FROM validity WHERE work=? AND valid_from > ? LIMIT 1",
                        (work, int(version["valid_from"]))).fetchone()
    if later is not None:
        return None
    if first_change(con, work, int(version["valid_from"])) != int(end):
        return None
    closed = closed_at(con, work)
    return None if closed is not None and closed <= int(end) else int(end)


def amendments_of(con, keys: Iterable[str], article: str | None = None, *, limit: int = 200,
                  annexes: Iterable[str] = ()) -> list[dict]:
    """What changed the work keyed by any of `keys` (its canonical ids) —
    the article named by `article` and the whole act, or every statement
    about the work when `article` is None — each with the version that
    states it, the amending act (its key, or the stating version itself),
    the day, the kind and the annex (`annex_key`, None for none); in day
    order. Indexed (idx_validity_amendments_target: `article IN (…)`).

    `annexes` (a code held after its decree's own articles, app/refs/
    normattiva_codes.json): `<annex>|<token>` for each, and the bare token,
    which names NO annex (`#1`, AKN `~art_N`) and is returned `unlabelled`
    for the caller to hold to the version's own labels (app/ask/articles.py
    `_changes`). No `annexes` (a structured code, the decree itself): the
    bare token, exactly as before — an annex's labelled statement never
    reaches it. A statement on the WHOLE act ('') stays either way."""
    ks = sorted({str(k) for k in keys if k})
    if not ks:
        return []
    marks = ",".join("?" for _ in ks)
    sql = (f"SELECT a.stated_by, a.target, a.article, a.amending, a.day, a.kind, d.title "
           f"FROM validity_amendments a LEFT JOIN documents d ON d.uid = a.stated_by "
           f"WHERE a.target IN ({marks})")
    params: list = list(ks)
    if article is not None:
        tok = article_token(article)
        wanted = [tok, ""] + sorted({f"{annex_key(a)}{ANNEX_SEP}{tok}" for a in annexes if annex_key(a)})
        sql += f" AND a.article IN ({','.join('?' for _ in wanted)})"
        params.extend(wanted)
    sql += " ORDER BY COALESCE(a.day, 0), a.stated_by LIMIT ?"
    params.append(int(limit))
    out = []
    for r in con.execute(sql, params):
        annex, sep, tok = str(r[2]).rpartition(ANNEX_SEP)
        out.append({"stated_by": r[0], "target": r[1], "article": tok, "amending": r[3] or r[0],
                    "amending_is_stating": not r[3], "day": day_text(r[4]), "kind": r[5],
                    "stating_title": r[6], "annex": annex if sep else None,
                    "unlabelled": bool(tok) and not sep})
    return out


# ---- re-deriving the table once (2026-11-12: the annex) -----------------------
#
# The table is derived local state. Its rows change MEANING when the hook
# reads more of what a version states (AMENDMENTS_VERSION, below): the
# version is held in the manifest's `control`, and a manifest below it
# re-derives its rows ONCE (app/node/worker.py `_rederive_amendments`, the index
# maintainer's turn). From the records this peer already holds: a version's
# statements are in its record line (`extra.active_modifications` for
# Normattiva), so the hook is called on the line's `extra` and NOTHING IS
# RE-PARSED. A version no readable held part carries is re-parsed by its
# rdf stage only where it still holds a row of the old labelled form
# (`STALE_LABELLED`); every other row it holds means today what it meant.

#: 1: the article only (2026-11-08); 2: `<annex>|<token>` (2026-11-12);
#: 3: the same, an annex's article a word too (`Allegato B|xi`,
#: `Regolamento|transitorio`; 2026-11-12). From 2, only the versions that
#: still hold a row of the old labelled form are rewritten: every other row
#: version 2 wrote is version 3's byte for byte (RULE 1)
AMENDMENTS_VERSION = 3
#: the version from which only `stale_versions` differ
AMENDMENTS_STALE_ONLY_FROM = 2
AMENDMENTS_VERSION_KEY = "validity_amendments_version"
#: a row version 1 wrote from a labelled fragment: "CODICE CIVILE-art. 2441"
#: became `codicecivile-art2441` (article_token keeps the hyphen before
#: "art"); version 2 never writes one ("|" splits the annex off)
STALE_LABELLED = "article LIKE '%-art%'"


def stale_versions(con) -> set[str]:
    """The versions that still hold a row of the old labelled form."""
    return {r[0] for r in con.execute(
        f"SELECT DISTINCT stated_by FROM validity_amendments WHERE {STALE_LABELLED}")}


def amendments_current(con) -> bool:
    from app.store import db
    try:
        return int(db.get_control(con, AMENDMENTS_VERSION_KEY, 0) or 0) >= AMENDMENTS_VERSION
    except (TypeError, ValueError):
        return False


def amendments_version(con) -> int:
    """The version the manifest's `validity_amendments` was derived at."""
    from app.store import db
    try:
        return int(db.get_control(con, AMENDMENTS_VERSION_KEY, 0) or 0)
    except (TypeError, ValueError):
        return 0


def mark_amendments_current(con) -> None:
    from app.store import db
    db.set_control(con, AMENDMENTS_VERSION_KEY, str(AMENDMENTS_VERSION))


class _Line:
    """What `amendments_of_doc` reads of a record line: its `extra` and its
    `keys` (Normattiva's hook reads `extra` only; a plugin without the hook
    is not re-derived — its edges name no annex, its rows keep their
    meaning)."""
    __slots__ = ("extra", "keys")

    def __init__(self, record: dict):
        self.extra = record.get("extra") or {}
        self.keys = record.get("keys") or []


def amendments_of_records(plugin, records: Iterable[dict]) -> list[tuple[str, list]]:
    """`(uid, rows)` for each record, from its line alone — no transaction,
    no parse."""
    return [(str(rec.get("uid") or ""), amendments_of_doc(_Line(rec), plugin)) for rec in records]


def amendments_of_part(collection, path: str) -> tuple[bool, Any]:
    """One held part's `(uid, rows)`, or `(False, why)` where the part
    cannot be read: what a parse-pool child computes (app/engines/parallel.py — the
    JSON of each record's `extra` holds the GIL) and the in-process
    fallback. Never raises: an unreadable part costs itself, never the pass."""
    from pathlib import Path
    from app.pack import records as pack_records
    try:
        plugin = collection.plugin_instance()
        return True, amendments_of_records(
            plugin, pack_records.iter_fields(Path(path), ("uid", "extra", "keys")))
    except Exception as e:   # noqa: BLE001 — the caller logs it once and moves on
        return False, f"{type(e).__name__}: {e}"[:300]


def write_amendments(con, pairs: Iterable[tuple[str, list]], *, day: int | None = None) -> int:
    """Each version's rows replaced by `rows`, inside the caller's
    transaction (delete-then-insert on the stating uid, invariant 2)."""
    n = 0
    touched: set[str] = set()
    for uid, rows in pairs:
        touched |= _record_amendments(con, uid, rows)
        n += 1
    if changes_end(con):
        recompute_many(con, touched, day=day)   # a statement may end a Work's last version
    return n


# ---- the manifest's version table -------------------------------------------

def record(con, uid: str, native_id: int, meta: dict[str, Any], *, day: int | None = None,
           targets: set[str] | None = None) -> list[str]:
    """Upsert one version and recompute its Work's chain, inside the caller's
    transaction (the rdf stage's). Returns the uids of the OTHER versions
    whose (valid_to, shown) moved; their stage marks are reset here so
    their own stages rewrite their index rows.

    Cost: one indexed read of the Work's versions (idx_validity_work) and
    one update per version that moved — at most the versions of one act
    (the codes: about 400), typically one.

    `targets`: the OTHER Works this version's statements and closures touch
    are added to it, for the caller to recompute ONCE each at its batch's
    end (`recompute_many`), never here (2026-11-23, architecture's review of
    #799: each recorded version recomputed every Work of each target, each
    re-reading every statement on the target — quadratic per target inside
    rdf's transaction: 40 amending acts in 24 languages, 27 s; ~200, minutes).
    Without it, they are recomputed here, as before."""
    work = str(meta["work"])
    # A VERSION THAT MOVES TO ANOTHER WORK (2026-11-21, the review's V2: a
    # re-parse giving a consolidation another base act) leaves its old
    # Work's chain to recompute too, or that Work keeps a closure by a
    # version it no longer holds and shows none
    was = con.execute("SELECT work FROM validity WHERE uid=?", (uid,)).fetchone()
    left = str(was[0]) if was is not None and str(was[0]) != work else None
    con.execute(
        "INSERT INTO validity(uid, native_id, work, valid_from, valid_to, has_text, in_force, shown, synced, "
        "start_basis) VALUES(?,?,?,?,NULL,?,?,0,0,?) "
        "ON CONFLICT(uid) DO UPDATE SET native_id=excluded.native_id, work=excluded.work, "
        "valid_from=excluded.valid_from, has_text=excluded.has_text, in_force=excluded.in_force, "
        "start_basis=excluded.start_basis, synced=0",
        (uid, int(native_id), work, int(meta["from"]), int(bool(meta["has_text"])), meta.get("in_force"),
         meta.get("start_basis")))
    con.executemany("INSERT OR IGNORE INTO validity_works(key, work) VALUES(?,?)",
                    [(str(k), work) for k in meta.get("keys") or []])
    if "changes_end" in meta:
        declare_changes_end(con, bool(meta["changes_end"]))
    touched = _record_closures(con, uid, meta.get("closes") or [])
    if "amends" in meta:
        stated = _record_amendments(con, uid, meta.get("amends") or [])
        if changes_end(con):
            touched |= stated        # an amendment ends a target's last version (rule 2)
    moved = recompute(con, work, except_uid=uid, day=day)
    others = (touched | ({left} if left else set())) - {work}
    if targets is not None:
        targets |= others
        return moved
    for other in sorted(others):
        moved += recompute(con, other, day=day)
    return moved


def recompute_many(con, works: Iterable[str], *, day: int | None = None) -> list[str]:
    """Each Work's chain once, the statements of each key read once for all
    of them (`_statements`' cache, alive for this call: the caller writes no
    statement during it). Returns the versions that moved."""
    cache: dict = {}
    moved: list[str] = []
    for work in sorted(set(works)):
        moved += recompute(con, work, day=day, cache=cache)
    return moved


def forget(con, uid: str, *, day: int | None = None, chain: bool = True) -> list[str]:
    """One version out of the table — a re-parse that no longer states a
    start (2026-11-19: the A1c re-derive; `record` only ever upserted, so a
    version a new parser dates no more kept the old one's row) — with the
    closures and amendments it stated, inside the caller's transaction; its
    Work's chain recomputed. Returns the uids of the other versions that
    moved (their stage marks reset by `recompute`). Nothing when it holds no
    row: one primary-key read. ALWAYS the chain (2026-11-21, the review's
    V1: `chain=False` left it to a `record` that writing the version again
    would bring — a re-parse stating no start, or one refused, never brings
    it, and the predecessor kept a `valid_to` at a successor gone, the Work
    out of the in-force filter); `chain` is accepted and ignored."""
    row = con.execute("SELECT work FROM validity WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return []
    touched = _record_closures(con, uid, [])         # its closures go; the Works they keyed
    con.execute("DELETE FROM validity WHERE uid=?", (uid,))
    targets = _record_amendments(con, uid, [])
    if changes_end(con):
        touched |= targets
    moved = recompute(con, str(row[0]), day=day)
    for other in sorted(touched - {str(row[0])}):
        moved += recompute(con, other, day=day)
    return moved


def forget_many(con, uids, *, day: int | None = None) -> list[str]:
    """`forget` for many versions in the caller's one transaction: every row
    out first, then each Work they leave or targeted its chain ONCE, the
    statements of each key read once (`recompute_many`'s cache). The final
    chains are `forget`'s one after another: a recompute reads only the table,
    and every Work a later deletion moves is in the set. Fewer marks reset,
    as no Work is recomputed at a state that a later deletion of the same
    batch moves again.

    WHY (2026-11-25, München, py-spy of EUR-Lex5.next's scan): discovery
    retired its re-formed units' rows one `forget` each — thousands, a
    language's versions of one act each recomputing the same Work, about 900
    rows a minute after a 17-minute walk."""
    works: set[str] = set()
    ends = changes_end(con)
    for uid in dict.fromkeys(uids):
        row = con.execute("SELECT work FROM validity WHERE uid=?", (uid,)).fetchone()
        if row is None:
            continue
        touched = _record_closures(con, uid, [])
        con.execute("DELETE FROM validity WHERE uid=?", (uid,))
        targets = _record_amendments(con, uid, [])
        if ends:
            touched |= targets
        works.add(str(row[0]))
        works |= touched
    return recompute_many(con, works, day=day) if works else []


#: the chain's rule (`recompute`): 1, ends from the next version and a
#: repeal; 2 (2026-11-21, the EUR-Lex5 review's V3/V4), and a held
#: amendment's day (`first_change`). A manifest below it has every Work's
#: chain recomputed ONCE (`rechain`, the index maintainer) — from the tables
#: it holds, nothing parsed; only the Works whose ends move are re-indexed
CHAIN_VERSION = 2
CHAIN_VERSION_KEY = "validity_chain_version"
CHAIN_CURSOR_KEY = "validity_chain_cursor"


def chain_current(con) -> bool:
    from app.store import db
    try:
        return int(db.get_control(con, CHAIN_VERSION_KEY, 1) or 1) >= CHAIN_VERSION
    except (TypeError, ValueError):
        return False


def rechain(con, *, day: int | None = None, window: int = 2000, should_stop=lambda: False,
            ends_at_amendment_: bool | None = None) -> tuple[int, int, bool]:
    """Every Work's chain recomputed under CHAIN_VERSION: the Works walked in
    order from a cursor (idx_validity_work, a covering range — never the
    table at once), a window a transaction (BEGIN IMMEDIATE: a writer that
    reads first) with the cursor in it, so a stop between windows resumes
    after the last one committed (invariant 2); the version marked in the
    last. Returns (Works recomputed, versions moved, done)."""
    from app.store import db
    works_n = moved_n = 0
    if chain_current(con):
        return 0, 0, True
    if ends_at_amendment_ is not None or not changes_end(con):
        con.execute("BEGIN IMMEDIATE")
        try:
            if ends_at_amendment_ is not None:
                declare_changes_end(con, ends_at_amendment_)
            if not changes_end(con):
                # rule 2 does not apply here: no chain moves, nothing to walk
                db.set_control(con, CHAIN_VERSION_KEY, str(CHAIN_VERSION))
                con.execute("COMMIT")
                return 0, 0, True
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
    while not should_stop():
        con.execute("BEGIN IMMEDIATE")
        try:
            cursor = str(db.get_control(con, CHAIN_CURSOR_KEY, "") or "")
            works = sorted({r[0] for r in con.execute(
                "SELECT work FROM validity WHERE work > ? ORDER BY work LIMIT ?", (cursor, int(window)))})
            if not works:
                db.set_control(con, CHAIN_VERSION_KEY, str(CHAIN_VERSION))
                con.execute("DELETE FROM control WHERE key=?", (CHAIN_CURSOR_KEY,))
                con.execute("COMMIT")
                return works_n, moved_n, True
            moved_n += len(recompute_many(con, works, day=day))     # a window's keys read once
            db.set_control(con, CHAIN_CURSOR_KEY, works[-1])
            con.execute("COMMIT")
            works_n += len(works)
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
    return works_n, moved_n, False


#: the control row holding the day `shown` was last rolled to (`roll`)
ROLLED = "validity_shown_day"


def roll(con, collection, *, now=None) -> int:
    """`shown` to TODAY, once a day (the index maintainer, every round; a
    day already rolled costs one control read). The Works recomputed are
    those with a version that has text starting after the last roll and by
    today — the only ones whose version shown can move: an end alone never
    moves it (the version ended stays shown until a later one starts). The
    first roll of a manifest, from "the latest text": every Work with a
    version still to come. One transaction (BEGIN IMMEDIATE: a writer that
    reads first). Returns the Works recomputed."""
    if declared(collection) is None:
        return 0
    day = today(collection, now=now)
    last = get_rolled(con)
    if last == day:
        return 0
    # no DISTINCT: it plans as a walk of idx_validity_work; the range on
    # idx_validity_from returns the few versions starting, deduplicated here
    if last is None:
        q, params = ("SELECT work FROM validity WHERE valid_from > ? AND has_text=1", [day])
    else:
        lo, hi = min(last, day), max(last, day)
        q, params = ("SELECT work FROM validity WHERE valid_from > ? AND valid_from <= ? "
                     "AND has_text=1", [lo, hi])
    own = not con.in_transaction
    if own:
        con.execute("BEGIN IMMEDIATE")
    try:
        works = sorted({r[0] for r in con.execute(q, params)})
        recompute_many(con, works, day=day)
        con.execute("INSERT INTO control(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                    "value=excluded.value", (ROLLED, str(day)))
        if own:
            con.execute("COMMIT")
    except BaseException:
        if own and con.in_transaction:
            con.execute("ROLLBACK")
        raise
    return len(works)


def get_rolled(con) -> int | None:
    r = con.execute("SELECT value FROM control WHERE key=?", (ROLLED,)).fetchone()
    try:
        return int(r[0]) if r else None
    except (TypeError, ValueError):
        return None


def _record_closures(con, by_uid: str, closes) -> set[str]:
    """This version's closures replace what it stated before (delete-then-
    insert, keyed on the stating uid). Returns the Works whose chain may
    have changed: those keyed by any id it states now or stated before."""
    old = {r[0] for r in con.execute("SELECT key FROM validity_closures WHERE by_uid=?", (by_uid,))}
    new: dict[str, int] = {}
    for key, day in closes:
        new[str(key)] = min(int(day), new.get(str(key), int(day)))
    con.execute("DELETE FROM validity_closures WHERE by_uid=?", (by_uid,))
    con.executemany("INSERT INTO validity_closures(key, by_uid, closed_at) VALUES(?,?,?)",
                    [(k, by_uid, d) for k, d in new.items()])
    keys = sorted(old | set(new))
    if not keys:
        return set()
    marks = ",".join("?" for _ in keys)
    return {r[0] for r in con.execute(
        f"SELECT work FROM validity_works WHERE key IN ({marks})", keys)}


def closed_at(con, work: str) -> int | None:
    """The earliest day a held version states the Work is no longer in force
    (review §3.2, case 2), by any of its canonical ids; None where none
    does. Indexed on both sides (idx_validity_works_work, the closures'
    key)."""
    r = con.execute("SELECT MIN(c.closed_at) FROM validity_works k "
                    "JOIN validity_closures c ON c.key = k.key WHERE k.work=?", (work,)).fetchone()
    return None if r is None or r[0] is None else int(r[0])


def today(collection=None, *, now=None) -> int:
    """Today as YYYYMMDD on the collection's clock (its Codex's
    `origin.clock`, an IANA zone; UTC without one). `now`: an aware
    datetime, for tests."""
    from datetime import datetime, timezone
    tz = timezone.utc
    clock = getattr(getattr(getattr(collection, "codex", None), "origin", None), "clock", None)
    if clock:
        try:
            from zoneinfo import ZoneInfo
            tz = ZoneInfo(str(clock))
        except Exception:   # noqa: BLE001 — an unknown zone reads UTC
            tz = timezone.utc
    return day_int((now or datetime.now(timezone.utc)).astimezone(tz).date())


def shown_index(starts: list[int], ends: list[int | None], has_text: list[bool], day: int) -> int | None:
    """Of a Work's versions in chain order, the one shown on `day` (module
    docstring): in force that day, else the latest started before it, else
    the earliest; versions without text never."""
    text = [i for i, t in enumerate(has_text) if t]
    live = [i for i in text if starts[i] <= day and (ends[i] is None or day < ends[i])]
    if live:
        return live[-1]
    began = [i for i in text if starts[i] <= day]
    if began:
        return began[-1]
    return text[0] if text else None


def recompute(con, work: str, *, except_uid: str | None = None, day: int | None = None,
              cache: dict | None = None) -> list[str]:
    """The chain of one Work: versions in order of (valid_from, native_id);
    each ends where the next starts, the last where another Work's version
    states it is repealed (`closed_at`, if later than its start and it has
    text) or, where the plugin declares it (`changes_end`), where a held
    statement says its text changed (`first_change`: the next version starts
    that day, held or not — 2026-11-21, the review's V3/V4), whichever is
    first, or else open; `shown` is the version shown
    on `day` (`shown_index`; today's UTC day when not given)."""
    rows = con.execute(
        "SELECT uid, native_id, valid_from, valid_to, has_text, shown FROM validity "
        "WHERE work=? ORDER BY valid_from, native_id", (work,)).fetchall()
    moved: list[str] = []
    closed = closed_at(con, work) if rows else None
    by_change = bool(rows) and changes_end(con)
    ends: list[int | None] = []
    for i, r in enumerate(rows):
        to = int(rows[i + 1]["valid_from"]) if i + 1 < len(rows) else None
        if to is None and r["has_text"]:
            start = int(r["valid_from"])
            # review §3.2 case 2: ended from outside its chain — a repeal, or
            # a change whose text this collection does not hold (yet)
            change = first_change(con, work, start, cache) if by_change else None
            outside = [d for d in (closed, change) if d is not None and d > start]
            to = min(outside) if outside else None
        ends.append(to)
    day = int(day) if day is not None else today()
    pick = shown_index([int(r["valid_from"]) for r in rows], ends, [bool(r["has_text"]) for r in rows], day)
    for i, r in enumerate(rows):
        to = ends[i]
        shown = 1 if i == pick else 0
        if r["valid_to"] == to and int(r["shown"]) == shown:
            continue
        con.execute("UPDATE validity SET valid_to=?, shown=?, synced=0 WHERE uid=?", (to, shown, r["uid"]))
        if r["uid"] != except_uid:
            # its index rows carry the old columns: its own stages rewrite them
            con.execute("UPDATE documents SET fts_done=0, embed_done=0 WHERE uid=? AND rdf_done=1",
                        (r["uid"],))
            moved.append(r["uid"])
    return moved


def index_columns(con, native_ids: Iterable[int]) -> dict[int, dict[str, int]]:
    """The three index columns per record, as the table has them now. A
    record the table does not know (none recorded yet) reads as current
    (`current_columns`) until its own rdf stage says otherwise."""
    ids = sorted({int(i) for i in native_ids})
    out = {i: current_columns(i) for i in ids}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" for _ in part)
        for r in con.execute(f"SELECT native_id, valid_from, valid_to, shown FROM validity "
                             f"WHERE native_id IN ({marks})", part):
            out[int(r["native_id"])] = {"valid_from": int(r["valid_from"]),
                                        "valid_to": OPEN if r["valid_to"] is None else int(r["valid_to"]),
                                        "shown": int(r["shown"])}
    return out


def columns_for(con, collection, native_ids: Iterable[int]) -> dict[int, dict[str, int]]:
    """`index_columns` for a validity collection, `{}` for any other."""
    if declared(collection) is None:
        return {}
    return index_columns(con, native_ids)


# A MARK WRITTEN FROM THE COLUMNS READ (2026-11-21, V6 of the EUR-Lex review).
# The fts and embed stages read a record's three columns, write its index rows
# with them — long work, outside any transaction — and then mark it done. The
# daily `roll` (the maintainer's thread) and a neighbour's `record` (the rdf
# stage) reset `fts_done`/`embed_done` when the columns move, and a mark
# written after that reset, from the columns read before it, made the reset
# lost: the index and the vectors kept the old `shown`. So a mark is written
# only where the version table still holds the columns the rows were written
# with; otherwise the row stays reset and its stage runs again. A
# compare-and-set on the columns themselves (optimistic concurrency, the
# columns read as the version), so no schema change.

def moved_since(con, read: dict[int, dict[str, int]]) -> set[int]:
    """The records of `read` (native id -> the columns their rows were
    written with, `index_columns`'s) whose columns are not those now. Inside
    the caller's write transaction, nothing moves them between this read and
    its marks."""
    if not read:
        return set()
    now = index_columns(con, read.keys())
    return {nid for nid, cols in read.items() if now.get(nid) != cols}


#: the condition of a mark written from a record's columns: the version table
#: holds them still (a record without a version row reads as its id's
#: default, `current_columns`, and is marked)
_STILL = ("NOT EXISTS (SELECT 1 FROM validity v WHERE v.uid=? AND NOT (v.valid_from=? AND "
          f"COALESCE(v.valid_to, {OPEN})=? AND v.shown=?))")


def still(uid: str, cols: dict[str, int]) -> tuple[str, tuple]:
    """`(SQL condition, its parameters)` for one mark (`moved_since` in one
    statement, for a writer outside a transaction: the embed stage)."""
    return _STILL, (str(uid), int(cols["valid_from"]), int(cols["valid_to"]), int(cols["shown"]))


def mark_synced_if(con, uid: str, cols: dict[str, int]) -> bool:
    """`synced = 1` for one version, only while its columns are still `cols`
    (the ones its vectors were just written with). Whether it was marked."""
    return con.execute(
        f"UPDATE validity SET synced=1 WHERE uid=? AND valid_from=? AND COALESCE(valid_to, {OPEN})=? "
        "AND shown=?", (str(uid), int(cols["valid_from"]), int(cols["valid_to"]), int(cols["shown"]))
    ).rowcount > 0


def mark_synced(con, native_ids: Iterable[int]) -> None:
    ids = [int(i) for i in native_ids]
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        con.execute(f"UPDATE validity SET synced=1 WHERE native_id IN ({','.join('?' for _ in part)})", part)


def sync_vectors(con, collection, *, limit: int = 500, lock_con=None) -> int:
    """The index maintainer's drain: the vector table's columns of up to
    `limit` rows whose columns moved since they were written, for
    a peer whose embed stage does not run (05 §5.7: the index is local and
    derived; the maintainer keeps it current per snapshot). Returns how
    many it updated; rows the table does not hold are marked synced too."""
    if declared(collection) is None:
        return 0
    from app.engines import embeddings
    rows = con.execute("SELECT native_id, valid_from, valid_to, shown FROM validity WHERE synced=0 "
                       "ORDER BY native_id LIMIT ?", (int(limit),)).fetchall()
    done, n = [], 0
    for r in rows:
        cols = {"valid_from": int(r["valid_from"]),
                "valid_to": OPEN if r["valid_to"] is None else int(r["valid_to"]), "shown": int(r["shown"])}
        if embeddings.sync_columns(int(r["native_id"]), cols, collection, lock_con=lock_con):
            n += 1
        done.append(int(r["native_id"]))
    if done:
        mark_synced(con, done)
    return n


# ---- the search's window ------------------------------------------------------

def window(collection, as_of: int | None) -> dict[str, Any] | None:
    """What the legs filter on for this collection: None for a collection
    that declares no validity; `{"shown": True}` for the default view;
    `{"day": D}` as of D."""
    if declared(collection) is None:
        return None
    if as_of is None:
        return {"shown": True}
    return {"day": int(as_of)}


def lance_where(w: dict[str, Any]) -> str:
    if w.get("shown"):
        return "shown = 1"
    return f"valid_from <= {int(w['day'])} AND valid_to > {int(w['day'])}"


def fts_filters(schema, w: dict[str, Any]) -> list:
    """The tantivy queries ANDed to the text query (fast-field ranges)."""
    import tantivy
    if w.get("shown"):
        return [tantivy.Query.term_query(schema, "shown", 1)]
    return [tantivy.Query.range_query(schema, "valid_from", tantivy.FieldType.Integer,
                                      0, int(w["day"]), True, True),
            tantivy.Query.range_query(schema, "valid_to", tantivy.FieldType.Integer,
                                      int(w["day"]), OPEN, False, True)]


def admit(con, w: dict[str, Any], native_ids: Iterable[int]) -> set[int]:
    """Of `native_ids`, those the window admits — for the catalog leg, whose
    index carries no validity columns (bounded by the leg's hits)."""
    ids = sorted({int(i) for i in native_ids})
    out: set[int] = set()
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" for _ in part)
        if w.get("shown"):
            q = f"SELECT native_id FROM validity WHERE native_id IN ({marks}) AND shown=1"
            params: list = part
        else:
            q = (f"SELECT native_id FROM validity WHERE native_id IN ({marks}) AND valid_from<=? "
                 f"AND (valid_to IS NULL OR valid_to>?)")
            params = [*part, int(w["day"]), int(w["day"])]
        out |= {int(r[0]) for r in con.execute(q, params)}
    return out


def describe(con, native_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """05 §5.3's `validity` on a result: when the version came into force,
    when the next one did (null while in force), and the origin's force
    status where it stated one; `provisional` where the start is not one
    the origin stated (its basis: `publication`, `signing`)."""
    ids = sorted({int(i) for i in native_ids})
    out: dict[int, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" for _ in part)
        for r in con.execute(f"SELECT native_id, valid_from, valid_to, in_force, shown, start_basis "
                             f"FROM validity WHERE native_id IN ({marks})", part):
            out[int(r["native_id"])] = {
                "from": day_text(r["valid_from"]), "to": day_text(r["valid_to"]),
                "in_force": None if r["in_force"] is None else bool(r["in_force"]),
                "current": bool(r["shown"]),
                **({"provisional": r["start_basis"]} if r["start_basis"] else {})}
    return out
