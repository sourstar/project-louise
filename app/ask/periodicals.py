"""A PERIODICAL IS ONE HIT, WITH ITS ISSUES BY DATE (operator, 2026-12-26:
"Decision 2 A"; docs/notes/internetculturale-collection.md §6; 05 §5.3
`issues`).

One issue of each title carries the title's text (app/store/one_text.py), so
the legs find a title once. Here the hit is told what it stands for: how many
issues this node holds, from when to when, and the first of them by date —
from the first year the question names, where it names one. An issue is
reached by its title and its date, through these lists, never by a text of
its own.

PHOTOGRAPHS OF ONE DESCRIPTION are held the same way (`one_text.alike`): one
hit, the others beneath it, and `alike` says that they are no issues. One
alone is an ordinary hit.

Two hits of one title can still meet: an issue embedded before the choice was
made keeps its vector. The better ranked stays.

A FILTER ADMITS ISSUES; the legs hold the titles' texts. So the set a filter
admits is given each admitted issue's title's carrier (`with_carriers`), and
the hit lists the issues the filter admitted.

COST: indexed reads by key and by the titles' range (`one_text.INDEX`),
bounded by the hits; the count of a title's issues reads that title's range
(20,000 for a daily of sixty years)."""
from __future__ import annotations

import re
from typing import Any, Iterable

from ..engines import embed_select
from ..store import one_text

#: how many issues a hit lists; the reader's page lists them all, year by year
LISTED = 12
#: at most this many issues of one title on a reader's page of one year
A_YEAR = 1_000
_YEAR = re.compile(r"\b(1[4-9]\d\d|20\d\d)\b")


def grouped(collection) -> bool:
    return embed_select.one_text(collection)


def _works(con, collection, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """What each of these records' rows says of the title it is an issue of."""
    ids, out = [str(i) for i in ids], {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for nid, work in con.execute(one_text.WORKS_BY_NATIVE.format(marks=",".join("?" * len(part))), [collection.plugin, *part]):
            said = one_text.read(work)
            if said:
                out[int(nid)] = said
    return out


def one_hit_per_title(con, collection, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`hits` in their order, a title's second hit left out."""
    if not grouped(collection) or not hits:
        return hits
    of = _works(con, collection, dict.fromkeys(int(h["book_id"]) for h in hits))
    seen: set[str] = set()
    out = []
    for h in hits:
        title = (of.get(int(h["book_id"])) or {}).get("title")
        if title is not None and title in seen:
            continue
        if title is not None:
            seen.add(title)
        out.append(h)
    return out


def with_carriers(con, collection, ids: set[int] | None) -> set[int] | None:
    """The records a filter admits, and with an issue among them the one that
    carries its title's text: what the legs may return under the filter."""
    if not ids or not grouped(collection):
        return ids
    out = set(ids)
    for title in {w["title"] for w in _works(con, collection, ids).values()}:
        got = con.execute(one_text.CARRIER_SQL, one_text.span(title)).fetchone()
        if got is not None:
            out.add(int(got["native_id"]))
    return out


def _issue(row) -> dict[str, Any]:
    said = one_text.read(row["work"]) or {}
    return {"uid": row["uid"], "native_id": int(row["native_id"]), "date": said.get("date") or None,
            "issue": said.get("issue") or None}


def _count(con, title: str) -> dict[str, Any]:
    r = con.execute(one_text.COUNT_SQL, one_text.span(title)).fetchone()
    dated = con.execute(one_text.ISSUES_SQL, (*one_text.span(title, "0"), 1)).fetchone()   # an undated one sorts first
    ends = [(one_text.read(w) or {}).get("date") or None for w in (dated["work"] if dated else None, r["last"])]
    return {"count": int(r["n"]), "first": ends[0], "last": ends[1]}


def attach(con, collection, hits: list[dict[str, Any]], query: str = "", among: set[int] | None = None) -> None:
    """`issues` on each hit that is a periodical's: `{count, first, last,
    listed: [{uid, native_id, date, issue}]}`; under a filter (`among`) also
    `admitted`, how many of the issues it admitted, and those are listed."""
    if not grouped(collection) or not hits:
        return
    of = _works(con, collection, dict.fromkeys(int(h["book_id"]) for h in hits))
    under: dict[str, set[int]] = {}
    if among:
        for nid, w in _works(con, collection, among).items():
            under.setdefault(w["title"], set()).add(nid)
    named = _YEAR.search(query or "")
    for h in hits:
        said = of.get(int(h["book_id"]))
        if said is None:
            continue
        title = said["title"]
        issues = _count(con, title)
        if title.startswith(one_text.ALIKE):
            if issues["count"] < 2:
                continue
            issues["alike"] = True
        only = under.get(title)
        if only is not None:
            rows = [r for r in con.execute(one_text.ISSUES_SQL, (*one_text.span(title), -1))
                    if int(r["native_id"]) in only]
            issues["admitted"] = len(rows)
        else:
            rows = con.execute(one_text.ISSUES_SQL, (*one_text.span(title, named[1] if named else ""),
                                                     LISTED)).fetchall()
            if not rows:                                # the year named is after its last issue
                rows = con.execute(one_text.ISSUES_SQL, (*one_text.span(title), LISTED)).fetchall()
        issues["listed"] = [_issue(r) for r in rows[:LISTED]]
        h["issues"] = issues


def carrier_of(con, work: str | None):
    """The row that carries the text of a held-back issue's title, or None."""
    said = one_text.read(work)
    return con.execute(one_text.CARRIER_SQL, one_text.span(said["title"])).fetchone() if said else None


def for_reader(con, work: str | None, year: str = "") -> dict[str, Any] | None:
    """A title's issues for the reader's page of one of them: the years with
    their counts, and the issues of `year` — the issue's own, unless the page
    asks for another."""
    said = one_text.read(work)
    if said is None:
        return None
    years: dict[str, int] = {}
    for r in con.execute(one_text.ISSUES_SQL, (*one_text.span(said["title"]), -1)):
        y = one_text.year_of((one_text.read(r["work"]) or {}).get("date"))
        years[y] = years.get(y, 0) + 1
    alike = said["title"].startswith(one_text.ALIKE)
    if alike and sum(years.values()) < 2:
        return None
    year = "" if year == "none" else year or None
    shown = year if year in years else one_text.year_of(said.get("date"))
    rows = [_issue(r) for r in con.execute(one_text.ISSUES_SQL, (*one_text.span(said["title"], shown), A_YEAR))]
    return {"date": said.get("date") or None, "issue": said.get("issue") or None, "count": sum(years.values()),
            **({"alike": True} if alike else {}),
            "years": sorted(years.items()), "year": shown,
            "listed": [i for i in rows if one_text.year_of(i["date"]) == shown]}
