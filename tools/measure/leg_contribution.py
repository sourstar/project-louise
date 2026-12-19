"""MEASUREMENT (not product code): how much each search leg contributes to the
final result (operator, 2026-11-30: "Can you find out, statistically speaking,
how much each search leg contributes to the final result?").

Two measures, on a judged query set — each query with the WORK it is looking
for (any of its books counts), the one_language set's format:

1. ATTRIBUTION — in the full search's top `k`, which legs found each hit
   (`leg_ranks`: text, vector, catalog): the share found by one leg alone, and
   by more than one; and for the hits that ARE the judged work, the same.
   What each leg brings to what the reader sees.
2. LEAVE-ONE-IN (an ablation by the search's own modes) — the same queries
   searched `hybrid` (every leg), `fts` (text and catalogue variant), `dense`
   (vector alone) and `catalog` (catalogue alone): MRR, recall@1/5/10 of the
   judged work. What each leg is worth in quality. The reranker runs in each,
   as it does on the page.

Runs THE PRODUCT CODE (`query_service.run_search`), read-only: a search writes
only the lazy-embed queue, as any search does.

  run     QUERIES.tsv WORKS.json OUT.jsonl [--collections gutenberg] [--k 10]
          [--modes hybrid,fts,dense,catalog] [--limit N]
  report  OUT.jsonl

QUERIES.tsv: `<work>\\t<lang>\\t<text>` (tools/measure/one_language_queries.tsv,
one_language_titles.tsv: "WQ480#T" is work WQ480). WORKS.json: the
one_language set's works, `[{"work": "WQ480", "books": ["gutenberg:996", …]}]`
(tools/measure/out/onelang/works.json on the node).
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable

MODES = ("hybrid", "fts", "dense", "catalog")
LEGS = ("text", "vector", "catalog")


def load_queries(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            work, lang, text = line.split("\t", 2)
            out.append({"qid": f"{work}-{lang}", "work": work.split("#")[0], "lang": lang, "text": text})
    return out


def load_works(path: Path) -> dict[str, set[str]]:
    """{work: {uid, …}} — any of a work's books is the answer."""
    return {w["work"]: set(w["books"]) for w in json.loads(path.read_text(encoding="utf-8"))}


def legs_of(hit: dict) -> tuple[str, ...]:
    """The legs that ranked a hit (`leg_ranks`, 05 §5.3 `legs`), in LEGS' order."""
    ranks = hit.get("leg_ranks") or hit.get("legs") or {}
    return tuple(leg for leg in LEGS if isinstance(ranks, dict) and ranks.get(leg))


def uid_of(hit: dict) -> str:
    return str(hit.get("uid") or f"{hit.get('source_collection') or 'gutenberg'}:{hit.get('book_id')}")


def rank_of(hits: list[dict], books: set[str]) -> int | None:
    for n, h in enumerate(hits, 1):
        if uid_of(h) in books or any(e.get("uid") in books for e in h.get("editions") or [] if isinstance(e, dict)):
            return n
    return None


class LegWithheld(RuntimeError):
    """A leg the measurement scores did not answer (`legs_withheld`)."""


def run(queries: list[dict], works: dict[str, set[str]], out: Path, *, collections: list[str],
        k: int, modes: tuple[str, ...], search: Callable[..., dict] | None = None,
        strict: bool = True) -> None:
    """Each query in each mode, one line per (query, mode): the judged work's
    rank, the legs withheld, and in hybrid each top-k hit's legs. `strict`:
    stop at the first leg withheld — its zero would read as "found nothing"."""
    if search is None:
        from app.ask import query_service
        search = query_service.run_search
    with out.open("a", encoding="utf-8") as f:
        for q in queries:
            books = works.get(q["work"])
            if not books:
                continue
            for mode in modes:
                row: dict[str, Any] = {"qid": q["qid"], "work": q["work"], "lang": q["lang"], "mode": mode}
                try:
                    res = search(collections, q["text"], k, mode, True, kind="all")
                    # THE CATALOGUE ALONE answers in `catalog`, never in `hits`:
                    # its ranked list is fused only beside the text leg
                    # (retrieval.search_one, the `mode in ("hybrid", "fts")` block)
                    hits = (res.get("catalog" if mode == "catalog" else "hits") or [])[:k]
                    row["rank"] = rank_of(hits, books)
                    withheld = res.get("legs_withheld") or []
                    if withheld:
                        row["withheld"] = [f"{w.get('leg')}: {w.get('reason')}"[:300] for w in withheld]
                    if mode == "dense" and not hits:
                        # an encoder that did not answer (503 no_room_on_device)
                        # is a deferral, not a withheld leg: the search says
                        # nothing, and a whole collection's vectors always give k
                        withheld = [{"leg": "vector", "reason": "no hit at all: the query "
                                     "encoder did not answer (the log's 'dense search failed')"}]
                        row["withheld"] = [f"vector: {withheld[0]['reason']}"]
                    if strict and withheld:
                        # A LEG THAT DID NOT ANSWER IS NOT A LEG THAT FOUND NOTHING
                        # (2026-11-30: dense and catalog scored 0.0 on 100 queries,
                        # never asked): the run stops on the first one, saying why
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                        raise LegWithheld(f"{q['qid']} {mode}: " + "; ".join(row["withheld"]))
                    if mode == "hybrid":
                        row["hits"] = [{"uid": uid_of(h), "legs": list(legs_of(h)),
                                        "judged": uid_of(h) in books} for h in hits]
                except LegWithheld:
                    raise
                except Exception as e:   # noqa: BLE001 — said in the file, the run goes on
                    row["error"] = f"{type(e).__name__}: {e}"[:300]
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
            print(f"{q['qid']}: done", file=sys.stderr)


def metrics(ranks: list[int | None]) -> dict:
    n = len(ranks)
    if not n:
        return {"n": 0}
    return {"n": n, "mrr": round(sum(1 / r for r in ranks if r) / n, 3),
            "r1": round(sum(1 for r in ranks if r and r <= 1) / n, 3),
            "r5": round(sum(1 for r in ranks if r and r <= 5) / n, 3),
            "r10": round(sum(1 for r in ranks if r and r <= 10) / n, 3)}


def report(rows: list[dict]) -> dict:
    """{quality: {mode: metrics}, attribution: {all: {legs: share}, judged: {legs: share}},
    alone: {leg: share of judged hits found ONLY by that leg}, errors}."""
    ok = [r for r in rows if "error" not in r]
    by_mode: dict[str, list] = {}
    for r in ok:
        by_mode.setdefault(r["mode"], []).append(r.get("rank"))
    hits = [h for r in ok if r["mode"] == "hybrid" for h in r.get("hits") or []]
    judged = [h for h in hits if h.get("judged")]

    def shares(hs: list[dict]) -> dict:
        c = Counter("+".join(h["legs"]) or "none" for h in hs)
        n = sum(c.values()) or 1
        return {k: round(v / n, 3) for k, v in c.most_common()}
    alone = {leg: round(sum(1 for h in judged if h["legs"] == [leg]) / (len(judged) or 1), 3) for leg in LEGS}
    found_by = {leg: round(sum(1 for h in hits if leg in h["legs"]) / (len(hits) or 1), 3) for leg in LEGS}
    return {"quality": {m: metrics(v) for m, v in by_mode.items()},
            "attribution": {"all_hits": shares(hits), "judged_hits": shares(judged),
                            "found_by_leg": found_by},
            "judged_found_by_one_leg_alone": alone,
            "n_hits": len(hits), "n_judged_hits": len(judged),
            "errors": len(rows) - len(ok),
            "withheld": dict(Counter(w for r in rows for w in r.get("withheld") or []))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("queries", type=Path)
    r.add_argument("works", type=Path)
    r.add_argument("out", type=Path)
    r.add_argument("--collections", nargs="*", default=["gutenberg"])
    r.add_argument("--k", type=int, default=10)
    r.add_argument("--modes", default=",".join(MODES))
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--allow-withheld", action="store_true",
                   help="go on when a leg is withheld (it is recorded, and counted by report)")
    p = sub.add_parser("report")
    p.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        qs = load_queries(a.queries)
        run(qs[:a.limit] if a.limit else qs, load_works(a.works), a.out, collections=a.collections,
            k=a.k, modes=tuple(m for m in a.modes.split(",") if m), strict=not a.allow_withheld)
        return 0
    rows = [json.loads(line) for line in a.out.read_text(encoding="utf-8").splitlines() if line.strip()]
    print(json.dumps(report(rows), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
