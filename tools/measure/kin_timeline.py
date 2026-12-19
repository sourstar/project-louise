"""Kin search, step 2: do Wikidata's dated statements answer TIMELINE questions
that today's search does not? (docs/notes/kin-search.md §6; the operator,
2026-12-13: "Are there some kind of queries that will highlight the advantage
of a data step-sister? Like for instance reconstruct the timeline of a
government, or a person, or a city"; "Run next test".)

A coarse estimate, like kin_coarse.py, and measurement code, not product code.

THE GOLD is Wikipedia's, never Wikidata's (a gold read off the statements the
walk reads would be circular): the holders and years hand-written from
Wikipedia's own list articles (`tools/measure/kin_timeline.json`), each
holder's QID resolved on the node from the HELD English Wikipedia article's
own page_props (`extra.wikidata`, `wikipedia.source.item_of`), each surname
and year checked present in the held list article (`gold`, read-only).

TWO ARMS per query:
  A  today: `retrieval.federated_search` over wikipedia + wikidata, the
     final list's first k passages — what an answer is built from. A gold
     row is COVERED where a passage names the holder (folded surname), DATED
     where one passage names it and its start year.
  G  a walk along dated statements, from the query's anchor entity, in the
     held Wikidata records only:
       office  the office's P1308 officeholders, then each holder's P39 =
               office statement (its P580/P582) and its P1365/P1366
               (replaces / replaced by) qualifiers, followed; seeded also by
               A's entities that hold the office (the query's own hits);
       city    the city's P6 head of government, plus the office walk;
       person  the person's own P39 statements and their labels.
     A row is COVERED where the walk reaches the holder (by QID; a person's
     position by its label), DATED where its start year is the gold's.
The walk reads only outgoing statements: no reverse index exists (who has
P39 = X); that is §5's graph capability, and what G misses without it is
part of the estimate.

Verbs:
  gold SPEC OUT                     (node, read-only) resolve and check the gold
  capture GOLD OUT [--k 20]         (node, read-only) A and G per query; resumable
  score CAPTURE                     (offline) the table, A split by collection
  probe GOLD IDS                    (node, read-only) why the walk reached what it did
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.measure import kin_coarse as kc  # noqa: E402

K = 20
MAX_READ = 300            # entities the walk may read per query
OFFICE, HOLDER, REPLACES, REPLACED_BY, HEAD = "P39", "P1308", "P1365", "P1366", "P6"
START, END = "P580", "P582"
OFFICE_OF_HEAD = "P1313"  # a city's "office held by head of government"
KINDS = ("office", "city", "person")
_SUFFIX = {"jr.", "jr", "sr.", "sr", "ii", "iii"}


# --------------------------------------------------------------------------
# names and years

def fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def surname(name: str) -> str:
    """The token a passage must name: the last word, less a suffix and a
    trailing comma ("Robert F. Wagner Jr." → "wagner", "U Thant" → "thant")."""
    words = [w.strip(",") for w in name.split()]
    while len(words) > 1 and words[-1].lower() in _SUFFIX:
        words.pop()
    return fold(words[-1])


def year_of(snak: dict | None) -> int | None:
    """A time snak's year ("+1953-01-20T00:00:00Z" → 1953); None otherwise."""
    v = (((snak or {}).get("datavalue") or {}).get("value") or {})
    t = v.get("time") if isinstance(v, dict) else None
    m = re.match(r"^([+-])(\d+)-", t or "")
    if not m:
        return None
    y = int(m.group(2))
    return -y if m.group(1) == "-" else y


def item_id(snak: dict | None) -> str | None:
    v = (((snak or {}).get("datavalue") or {}).get("value") or {})
    i = v.get("id") if isinstance(v, dict) else None
    return i if isinstance(i, str) and i.startswith("Q") else None


def statements(obj: dict, prop: str) -> list[dict]:
    """`{value, start, end, quals}` per statement of `prop` (deprecated rank left out)."""
    out = []
    for st in ((obj or {}).get("claims") or {}).get(prop) or ():
        if (st or {}).get("rank") == "deprecated":
            continue
        q = st.get("qualifiers") or {}
        out.append({"value": item_id(st.get("mainsnak")),
                    "start": next((y for y in map(year_of, q.get(START) or ()) if y is not None), None),
                    "end": next((y for y in map(year_of, q.get(END) or ()) if y is not None), None),
                    "replaces": [i for i in map(item_id, q.get(REPLACES) or ()) if i],
                    "replaced_by": [i for i in map(item_id, q.get(REPLACED_BY) or ()) if i]})
    return out


#: a list article's "is a list of" (its qualifiers name the position)
IS_LIST_OF = "P360"
#: a position item's own links that make it the anchor's office: subclass
#: of, part of, said to be the same as, instance of
SAME_OFFICE = ("P279", "P361", "P460", "P31")


def qualifier_items(obj: dict, prop: str) -> list[str]:
    """Every item the qualifiers of `prop`'s statements name."""
    out = []
    for st in ((obj or {}).get("claims") or {}).get(prop) or ():
        for snaks in ((st or {}).get("qualifiers") or {}).values():
            out += [i for i in map(item_id, snaks or ()) if i]
    return list(dict.fromkeys(out))


class Bounded:
    """`read`, cached, reading at most `budget` distinct entities: a QID past
    the budget reads as absent."""
    def __init__(self, read: "Read", budget: int) -> None:
        self.read, self.budget, self.got = read, budget, {}
        self.asked: set[str] = set()

    def __call__(self, qids: Iterable[str]) -> dict[str, dict]:
        new = [q for q in dict.fromkeys(qids) if q not in self.asked]
        new = new[: max(0, self.budget - len(self.asked))]
        self.asked.update(new)
        if new:
            self.got.update(self.read(new))
        return {q: self.got[q] for q in qids if q in self.got}


def offices_of(anchor: str, anchor_obj: dict, read: "Read", seeds: list[str]) -> set[str]:
    """The positions that ARE the anchor's office, reading outgoing statements
    only (2026-12-13, München's probe: Wikipedia's "Governor of Delaware"
    maps to the list article Q887210 and "Chancellor of Germany" to Q56022,
    while the holders' P39 name Q20801656 and Q4970706): the anchor; what
    its "is a list of" qualifiers name; and every position the seeds hold
    whose own P279 / P361 / P460 / P31 names one of those."""
    offices = {anchor, *qualifier_items(anchor_obj, IS_LIST_OF)}
    held = read([q for q in seeds if q.startswith("Q")])
    cand = list(dict.fromkeys(v for obj in held.values() for st in statements(obj, OFFICE)
                              if (v := st["value"]) and v not in offices))
    for c, obj in read(cand).items():
        links = {st["value"] for prop in SAME_OFFICE for st in statements(obj, prop) if st["value"]}
        if links & offices:
            offices.add(c)
    return offices


def in_window(start: int | None, window: list[int]) -> bool:
    return start is not None and window[0] <= start <= window[1]


# --------------------------------------------------------------------------
# arm G: the walk (pure over `read(qids) -> {qid: entity json}`)

Read = Callable[[Iterable[str]], dict[str, dict]]


def walk_office(office: str, read: Read, seeds: Iterable[str] = (), budget: int = MAX_READ) -> list[dict]:
    """Every (holder, start, end) the office's own P1308 and its holders' P39
    statements give, for the anchor's offices (`offices_of`), following
    replaces / replaced by, within `budget` entities read. Rows dedup on
    (holder, start); `via` says where each was read, `office` which position."""
    read = read if isinstance(read, Bounded) else Bounded(read, budget)
    rows: dict[tuple[str, int | None], dict] = {}
    off = read([office]).get(office) or {}
    seeds = [q for q in seeds if q.startswith("Q")]
    offices = offices_of(office, off, read, seeds)
    frontier: list[str] = []
    for st in statements(off, HOLDER):
        if st["value"]:
            rows.setdefault((st["value"], st["start"]), {"qid": st["value"], "start": st["start"],
                                                         "end": st["end"], "via": "office P1308", "office": office})
            frontier.append(st["value"])
    frontier += seeds
    walked: set[str] = set()
    while frontier:
        batch = [q for q in dict.fromkeys(frontier) if q not in walked]
        frontier = []
        if not batch:
            break
        walked.update(batch)
        for q, obj in read(batch).items():
            for st in statements(obj, OFFICE):
                if st["value"] not in offices:
                    continue
                key = (q, st["start"])
                row = rows.get(key)
                if row is None or row["via"] != "holder P39":
                    rows[key] = {"qid": q, "start": st["start"], "end": st["end"], "via": "holder P39",
                                 "office": st["value"]}
                frontier += st["replaces"] + st["replaced_by"]
    return sorted(rows.values(), key=lambda r: (r["start"] is None, r["start"] or 0, r["qid"]))


def walk_city(city: str, office: str | None, read: Read, seeds: Iterable[str] = (),
              budget: int = MAX_READ) -> list[dict]:
    obj = read([city]).get(city) or {}
    rows = [{"qid": st["value"], "start": st["start"], "end": st["end"], "via": "city P6"}
            for st in statements(obj, HEAD) if st["value"]]
    offices = [office] if office else []
    offices += [st["value"] for st in statements(obj, OFFICE_OF_HEAD) if st["value"] and st["value"] not in offices]
    for o in offices:
        rows += walk_office(o, read, seeds, budget)
    best: dict[tuple[str, int | None], dict] = {}
    for r in rows:
        best.setdefault((r["qid"], r["start"]), r)
    return sorted(best.values(), key=lambda r: (r["start"] is None, r["start"] or 0, r["qid"]))


def walk_person(person: str, read: Read, labels: Callable[[list[str]], dict[str, str]]) -> list[dict]:
    obj = read([person]).get(person) or {}
    sts = [st for st in statements(obj, OFFICE) if st["value"]]
    names = labels(sorted({st["value"] for st in sts}))
    return [{"qid": st["value"], "label": names.get(st["value"]), "start": st["start"], "end": st["end"],
             "via": "person P39"} for st in sts]


# --------------------------------------------------------------------------
# scoring (pure)

def cover_a(query: dict, passages: list[str]) -> list[dict]:
    """Per gold row: {covered, dated} by the passages' text."""
    texts = [fold(p or "") for p in passages]
    out = []
    for g in query["gold"]:
        key = fold(g["name"]) if query["kind"] == "person" else surname(g["name"])
        hits = [t for t in texts if key in t]
        out.append({"covered": bool(hits), "dated": any(str(g["start"]) in t for t in hits)})
    return out


def cover_g(query: dict, rows: list[dict]) -> list[dict]:
    out = []
    for g in query["gold"]:
        if query["kind"] == "person":
            mine = [r for r in rows if fold(g["name"]) in fold(r.get("label") or "")]
        else:
            mine = [r for r in rows if r["qid"] == g.get("qid")]
        out.append({"covered": bool(mine), "dated": any(r["start"] == g["start"] for r in mine)})
    return out


def extra_g(query: dict, rows: list[dict]) -> int:
    """G's rows in the window that no gold row names (acting holders, a
    wrong date, another office): the walk's noise."""
    if query["kind"] == "person":
        return 0
    gold = {(g.get("qid"), g["start"]) for g in query["gold"]}
    return sum(1 for r in rows if in_window(r["start"], query["window"]) and (r["qid"], r["start"]) not in gold)


def passages_of(row: dict, prefix: str) -> list[str]:
    """A's passages whose record's uid starts with `prefix` ("wikipedia:",
    "wikidata:"): `passages` and `final` are the same hits, in order."""
    final = row.get("final") or []
    return [t for t, f in zip(row.get("passages") or [], final) if (f.get("uid") or "").startswith(prefix)]


def score_row(row: dict) -> dict:
    a, g = cover_a(row, row.get("passages") or []), cover_g(row, row.get("walk") or [])
    wp, wd = cover_a(row, passages_of(row, "wikipedia:")), cover_a(row, passages_of(row, "wikidata:"))
    n = len(row["gold"])
    both = [{"covered": x["covered"] or y["covered"], "dated": x["dated"] or y["dated"]} for x, y in zip(a, g)]

    def share(rows: list[dict], key: str) -> float:
        return sum(r[key] for r in rows) / n if n else 0.0
    return {"id": row["id"], "kind": row["kind"], "n": n,
            "A_cov": share(a, "covered"), "A_dated": share(a, "dated"),
            "Awp_dated": share(wp, "dated"), "Awd_dated": share(wd, "dated"),
            "wp_passages": len(passages_of(row, "wikipedia:")), "wd_passages": len(passages_of(row, "wikidata:")),
            "G_cov": share(g, "covered"), "G_dated": share(g, "dated"),
            "AG_dated": share(both, "dated"), "G_extra": extra_g(row, row.get("walk") or [])}


COLUMNS = ("A_cov", "A_dated", "Awp_dated", "Awd_dated", "G_cov", "G_dated", "AG_dated")


def table(rows: list[dict]) -> str:
    scored = [score_row(r) for r in rows]
    lines = ["| query | kind | rows | " + " | ".join(COLUMNS) + " | G extra | passages wp/wd |",
             "|---|---|---:|" + "---:|" * (len(COLUMNS) + 2)]
    for s in scored:
        lines.append(f"| {s['id']} | {s['kind']} | {s['n']} | "
                     + " | ".join(f"{s[c]:.2f}" for c in COLUMNS)
                     + f" | {s['G_extra']} | {s['wp_passages']}/{s['wd_passages']} |")
    by: dict[str, list[dict]] = defaultdict(list)
    for s in scored:
        by[s["kind"]].append(s)
        by["all"].append(s)
    for kind in (*KINDS, "all"):
        ss = by.get(kind)
        if not ss:
            continue
        lines.append(f"| **{kind}** (mean) | | {sum(s['n'] for s in ss)} | "
                     + " | ".join(f"{sum(s[c] for s in ss) / len(ss):.2f}" for c in COLUMNS)
                     + f" | {sum(s['G_extra'] for s in ss)} | "
                     + f"{sum(s['wp_passages'] for s in ss)}/{sum(s['wd_passages'] for s in ss)} |")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# on the node

def _collections(names: list[str]) -> tuple[Any, Any]:
    from app.engines import collections as collections_mod
    cs = [collections_mod.by_name(x) for x in names]
    if any(c is None for c in cs):
        raise SystemExit(f"not held here: {[x for x, c in zip(names, cs) if c is None]}")
    by_role = {kc.role_of(c): c for c in cs}
    wp, wd = by_role.get("wikipedia"), by_role.get("wikidata")
    if wp is None or wd is None:
        raise SystemExit("needs a wikipedia and a wikidata collection")
    return wp, wd


def _held_titles(wp: Any, titles: list[str]) -> dict[str, Any]:
    """title -> the held English row, redirects followed once."""
    from app.plugins.wikipedia import source as wps
    con = kc._ro(wp)
    try:
        def look(ts: list[str]) -> dict[str, Any]:
            if not ts:
                return {}
            rows = con.execute(f"SELECT uid, native_id, path, title FROM documents WHERE lang = 'en' "
                               f"AND error IS NULL AND title IN ({','.join('?' * len(ts))})", ts).fetchall()
            # a title held in both layers: the dump's page (the archive's
            # text is wikivec's, docs/notes/wikipedia-two-layers.md)
            out: dict[str, Any] = {}
            for r in sorted(rows, key=lambda r: layer_of(r["native_id"]) == "dump"):
                out[r["title"]] = r
            return out
        got = look(titles)
        targets = {}
        for t, r in got.items():
            try:
                to = wps.redirect_of(r["path"], int(r["native_id"]))
            except Exception:   # noqa: BLE001 — read as an article
                to = None
            if to:
                targets[t] = to
        followed = look(sorted(set(targets.values())))
        for t, to in targets.items():
            if to in followed:
                got[t] = followed[to]
        return got
    finally:
        con.close()


def layer_of(native_id: Any) -> str:
    from app.plugins.wikipedia import ids
    return "archive" if ids.decode_native_id(int(native_id))[2] else "dump"


def held_check(text: str, name: str, start: int, person: bool) -> str | None:
    """None where the held list article names the row's holder and its year;
    else what it lacks: "name", "year" or "name and year"."""
    key = fold(name) if person else surname(name)
    lacks = [w for w, ok in (("name", key in text), ("year", str(start) in text)) if not ok]
    return " and ".join(lacks) or None


def _article_text(wp: Any, row: Any) -> str:
    from app.plugins.base import DocRef
    raw = wp.plugin_instance().fetch(DocRef(source_id=wp.plugin, native_id=row["native_id"],
                                            locator=row["path"], extra={}))
    data = raw.data if raw.data is not None else Path(raw.path).read_bytes()
    return data.decode("utf-8", "replace")


def gold(spec: list[dict], out: Path, names: list[str], *, lists_unchecked: bool = False) -> int:
    """`lists_unchecked`: a row the held list article cannot confirm is kept
    with `checked: false` and its reason, and does not fail the step — for a
    Wikipedia whose held list articles lack their tables (2026-12-13: every
    one of the ten is an archive-layer row, wikivec's prose, 0 tables). A
    title or an item that does not resolve still fails."""
    from app.plugins.wikipedia import source as wps
    wp, _ = _collections(names)
    titles = sorted({g["name"] for q in spec if q["kind"] != "person" for g in q["gold"]}
                    | {v for q in spec for v in (q.get("anchor_names") or {}).values()}
                    | {q["list"] for q in spec})
    held = _held_titles(wp, titles)

    def qid(title: str) -> str | None:
        r = held.get(title)
        if r is None:
            return None
        try:
            return wps.item_of(r["path"], int(r["native_id"]))
        except Exception:   # noqa: BLE001
            return None
    problems, result = [], []
    for q in spec:
        lr = held.get(q["list"])
        text = fold(html.unescape(_article_text(wp, lr))) if lr is not None else ""
        if lr is None:
            problems.append(f"{q['id']}: list article {q['list']!r} not held")
        else:
            years = sum(str(g["start"]) in text for g in q["gold"])
            print(f"gold: {q['id']}: list {q['list']!r} held as {lr['title']!r} {lr['uid']} "
                  f"({layer_of(lr['native_id'])}), {len(text)} chars, wikitext tables {text.count('{|')}, "
                  f"{years}/{len(q['gold'])} gold years present; starts {text[:160]!r}", file=sys.stderr)
        item = {k: q[k] for k in ("id", "kind", "text", "window")}
        item["anchor"] = {k: qid(v) for k, v in (q.get("anchor_names") or {}).items()}
        item["anchor_names"] = dict(q.get("anchor_names") or {})
        item["gold_from"] = {"article": q["list"], "uid": lr["uid"] if lr is not None else None}
        item["gold"] = []
        for g in q["gold"]:
            row = {"name": g["name"], "start": g["start"]}
            lacks = held_check(text, g["name"], g["start"], q["kind"] == "person") if text else "the article"
            row["checked"] = lacks is None
            if lacks:
                why = f"the held {q['list']!r} lacks the {lacks}"
                if lists_unchecked:
                    row["unchecked"] = why
                else:
                    problems.append(f"{q['id']}: {g['name']} {g['start']}: {why}")
            if q["kind"] != "person":
                row["qid"] = qid(g["name"])
                if row["qid"] is None:
                    problems.append(f"{q['id']}: {g['name']!r} has no held article with an item")
            item["gold"].append(row)
        for k, v in item["anchor"].items():
            if v is None:
                problems.append(f"{q['id']}: anchor {k} {item['anchor_names'][k]!r} has no held article with an item")
        result.append(item)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for p in problems:
        print("gold:", p, file=sys.stderr)
    return 2 if problems else 0


def capture(queries: list[dict], out: Path, names: list[str], *, k: int) -> int:
    from app.ask import query_service, retrieval
    wp, wd = _collections(names)
    done = {r["id"] for r in kc.read_jsonl(out)}

    def read(qids: Iterable[str]) -> dict[str, dict]:
        return kc.entities(wd, qids)

    def labels(qids: list[str]) -> dict[str, str]:
        return kc._labels(wd, qids)
    for n, q in enumerate(queries, 1):
        if q["id"] in done:
            continue
        participants = query_service.resolve_collections(names)
        result = retrieval.federated_search(participants, q["text"], k=k, keep_lists=True)
        why = kc.withheld(result, participants, names)
        if why:
            print(f"[{n}] {q['id']}: {why}; nothing written, stop (measuring.md §13)", file=sys.stderr)
            return 3
        by_name = {c.name: c for c in participants}
        hits = (result.get("hits") or [])[:k]
        final = []
        for h in hits:
            name, uid = h.get("source_collection"), retrieval.record_of(h)
            c = by_name.get(name)
            e = kc.entity_of(kc.role_of(c), uid, kc.infos(c, [uid]).get(uid)) if c is not None else uid
            final.append({"collection": name, "uid": uid, "entity": e})
        seeds = [f["entity"] for f in final if f["entity"].startswith("Q")]
        a = q["anchor"]
        if q["kind"] == "person":
            walk = walk_person(a["person"], read, labels)
        elif q["kind"] == "city":
            walk = walk_city(a["city"], a.get("office"), read, seeds)
        else:
            walk = walk_office(a["office"], read, seeds)
        row = {**q, "k": k, "passages": [h.get("text") or "" for h in hits], "final": final,
               "walk": walk, "merged_by": result.get("merged_by"),
               "total_ms": (result.get("timings") or {}).get("total")}
        kc.append_jsonl(out, row)
        print(f"[{n}/{len(queries)}] {q['id']}: {len(hits)} passages, {len(walk)} walked rows, "
              f"{row['total_ms']} ms", file=sys.stderr)
    return 0


def probe(queries: list[dict], ids: list[str], names: list[str]) -> int:
    """Why the walk reached what it did (read-only): per query, the anchor's
    P31 and P1308 count, and per gold holder its P39 values, labelled, with
    whether one is the anchor."""
    _, wd = _collections(names)
    for q in queries:
        if q["id"] not in ids:
            continue
        anchor = q["anchor"].get("office") or q["anchor"].get("person")
        holders = [g["qid"] for g in q["gold"] if g.get("qid")]
        objs = kc.entities(wd, [anchor, *holders])
        a = objs.get(anchor) or {}
        p31 = [st["value"] for st in statements(a, "P31")]
        seen = sorted({st["value"] for h in holders for st in statements(objs.get(h) or {}, OFFICE) if st["value"]})
        labels = kc._labels(wd, sorted(set(p31 + seen + [anchor])))
        print(f"{q['id']}: anchor {anchor} {labels.get(anchor)!r} held={anchor in objs} "
              f"P31={[labels.get(x, x) for x in p31]} P1308={len(statements(a, HOLDER))}")
        for g in q["gold"]:
            h = g.get("qid")
            vals = [st for st in statements(objs.get(h) or {}, OFFICE) if st["value"]]
            print(f"  {g['name']} {h} held={h in objs}: " + "; ".join(
                f"{st['value']} {labels.get(st['value'])!r} {st['start']}-{st['end']}"
                + (" = anchor" if st["value"] == anchor else "") for st in vals[:12]))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kin_timeline", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    g = sub.add_parser("gold")
    g.add_argument("spec", type=Path)
    g.add_argument("out", type=Path)
    g.add_argument("--collections", default="wikipedia,wikidata")
    g.add_argument("--lists-unchecked", action="store_true",
                   help="keep a row the held list article cannot confirm, marked checked: false")
    c = sub.add_parser("capture")
    c.add_argument("gold", type=Path)
    c.add_argument("out", type=Path)
    c.add_argument("--k", type=int, default=K)
    c.add_argument("--collections", default="wikipedia,wikidata")
    pr = sub.add_parser("probe")
    pr.add_argument("gold", type=Path)
    pr.add_argument("ids", help="query ids, comma-separated")
    pr.add_argument("--collections", default="wikipedia,wikidata")
    s = sub.add_parser("score")
    s.add_argument("capture", type=Path)
    a = ap.parse_args(argv)
    if a.verb == "gold":
        return gold(json.loads(a.spec.read_text(encoding="utf-8")), a.out, a.collections.split(","),
                    lists_unchecked=a.lists_unchecked)
    if a.verb == "capture":
        return capture(json.loads(a.gold.read_text(encoding="utf-8")), a.out, a.collections.split(","), k=a.k)
    if a.verb == "probe":
        return probe(json.loads(a.gold.read_text(encoding="utf-8")), a.ids.split(","), a.collections.split(","))
    print(table(kc.read_jsonl(a.capture)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
