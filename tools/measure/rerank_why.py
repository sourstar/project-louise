"""MEASUREMENT (not product code): WHY one reranker arm loses to another on a
captured set (docs/notes/reranker-survey-2026-12.md, "The full A3 lists":
Nemotron-3.5-Rerank-1B −0.119 MRR on gutenberg, +0.043 on jurifindit).

It reads only rerank_bench's files (the capture and the two arms' runs) and
asks no model. For arm B against arm A, on per-query MRR@10:

- ORDERS. The difference as shipped (rerank_bench `score`'s order), without
  CATALOG_FIRST (raw), and with the languages kept apart ("slots",
  retrieval._by_language_slots: each language's records ordered among
  themselves, in the places the fused order gave that language). Gutenberg
  judges each record against the question in the record's language and
  orders records of different languages by the raw score
  (RERANK_LANGUAGE_ORDER = "score"); jurifindit's lists are one language. If
  B's loss goes away under slots, B's scores are not comparable across
  languages and the loss is the ordering's, not B's reading of a passage.
- SPLITS. The difference by kind, by the query's language, by how many
  record languages the list holds, by how many query variants were sent, by
  the length of the first relevant chunk, and by whether the window cut any
  text of the list.
- SCALE BY LANGUAGE. For each arm, each record language's median score
  among the NOT relevant records of lists with two languages or more,
  minus the list's median, in units of the arm's spread (the median
  absolute deviation of all those offsets): an arm whose languages sit at
  different heights for passages that answer nothing compares languages
  unfairly.
- DISPLACED BY. Where B puts the first relevant record lower than A: of the
  records B puts above it, the share in another language than that record.
- SEPARATION BY LENGTH AND LANGUAGE. For each arm, the within-list AUC:
  of the pairs (relevant chunk, not-relevant chunk) of one list, the share
  the arm scores the relevant one higher (ties half) — scale-free, so two
  models' scores compare. Split by the relevant chunk's length in
  characters and by its record's language. An arm whose AUC falls to 0.5
  for long chunks no longer reads them.
- THE WORST. The `worst` queries B lost most on, each arm's first records
  with their language, score and judgement, to be read (measuring.md §12).

    python -m tools.measure.rerank_why SET.jsonl --a L16 --b N35 [--runs DIR] [--worst 8] [--out PREFIX]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.measure import rerank_bench as rb  # noqa: E402
from tools.measure.fusion_calibration import read_jsonl  # noqa: E402

#: the length buckets of the first relevant chunk, in characters
LENGTHS = ((0, 1000, "<1k chars"), (1000, 3000, "1k-3k chars"), (3000, 10 ** 9, ">=3k chars"))
ORDERS = ("shipped", "raw", "slots")


def _settings(base: dict[str, Any], order: str) -> dict[str, Any]:
    s = dict(base)
    if order == "slots":
        s["language_order"] = "slots"
    return s


def first_relevant(row: dict[str, Any], order: Sequence[tuple[int, int, float | None]],
                   relevant: int) -> tuple[int | None, int | None]:
    """(1-based place, candidate) of the first relevant record in the top 10."""
    for p, (i, j, _s) in enumerate(order[:rb.TOP], 1):
        g = row["candidates"][i]["chunks"][j].get("grade")
        if g is not None and g >= relevant:
            return p, i
    return None, None


def _rel_len(row: dict[str, Any], relevant: int) -> int | None:
    lens = [len(ch.get("text") or "") for c in row["candidates"] for ch in c["chunks"]
            if ch.get("grade") is not None and ch["grade"] >= relevant]
    return max(lens) if lens else None


def _bucket(n: int | None) -> str:
    if n is None:
        return "no relevant chunk"
    return next(name for lo, hi, name in LENGTHS if lo <= n < hi)


def _langs(row: dict[str, Any]) -> int:
    return len({(c.get("lang") or "").lower() for c in row["candidates"]})


def _best(arm_row: dict[str, Any]) -> list[float]:
    return [max(s) for s in arm_row["scores"]]


def language_scale(rows: dict[str, dict[str, Any]], arm: dict[str, dict[str, Any]],
                   relevant: int) -> dict[str, Any]:
    """{lang: {n, offset}} plus `spread`: each language's median offset from
    its list's median score among the not-relevant records of lists with two
    languages or more, in units of the median absolute offset."""
    offsets: dict[str, list[float]] = {}
    every: list[float] = []
    for k, row in rows.items():
        if _langs(row) < 2:
            continue
        best = _best(arm[k])
        mid = statistics.median(best)
        for i, c in enumerate(row["candidates"]):
            if any(ch.get("grade") is not None and ch["grade"] >= relevant for ch in c["chunks"]):
                continue
            d = best[i] - mid
            offsets.setdefault((c.get("lang") or "und").lower(), []).append(d)
            every.append(d)
    if not every:
        return {"langs": {}, "spread": None}
    unit = statistics.median(abs(d) for d in every) or 1.0
    langs = {lang: {"n": len(v), "offset": round(statistics.median(v) / unit, 3)}
             for lang, v in sorted(offsets.items()) if len(v) >= 20}
    vals = [v["offset"] for v in langs.values()]
    return {"langs": langs, "spread": round(max(vals) - min(vals), 3) if len(vals) > 1 else None}


def _top(row: dict[str, Any], order: Sequence[tuple[int, int, float | None]], relevant: int,
         n: int) -> list[dict[str, Any]]:
    out = []
    for i, j, sc in order[:n]:
        c, ch = row["candidates"][i], row["candidates"][i]["chunks"][j]
        out.append({"uid": c.get("uid"), "lang": c.get("lang"), "score": None if sc is None else round(sc, 4),
                    "relevant": ch.get("grade") is not None and ch["grade"] >= relevant,
                    "text": " ".join((ch.get("text") or "").split())[:160]})
    return out


#: the chunk-length buckets of the separation, in characters
SEP_LENGTHS = ((0, 1000, "<1k"), (1000, 2000, "1k-2k"), (2000, 3000, "2k-3k"), (3000, 4500, "3k-4.5k"),
               (4500, 10 ** 9, ">=4.5k"))


def separation(rows: dict[str, dict[str, Any]], arm: dict[str, dict[str, Any]],
               relevant: int) -> dict[str, dict[str, Any]]:
    """{"length": {bucket: {pairs, auc}}, "lang": {lang: {pairs, auc}}}: the
    within-list AUC of relevant against not-relevant chunks."""
    acc: dict[str, dict[str, list[float]]] = {"length": {}, "lang": {}}
    for k, row in rows.items():
        sc = arm[k]["scores"]
        rel, other = [], []
        for i, c in enumerate(row["candidates"]):
            for j, ch in enumerate(c["chunks"]):
                is_rel = ch.get("grade") is not None and ch["grade"] >= relevant
                (rel if is_rel else other).append((sc[i][j], len(ch.get("text") or ""),
                                                   (c.get("lang") or "und").lower()))
        for s_rel, n, lang in rel:
            wins = sum(1.0 if s_rel > s_o else 0.5 if s_rel == s_o else 0.0 for s_o, _n, _l in other)
            for key, label in (("length", next(name for lo, hi, name in SEP_LENGTHS if lo <= n < hi)),
                               ("lang", lang)):
                cell = acc[key].setdefault(label, [0.0, 0.0])
                cell[0] += wins
                cell[1] += len(other)
    order = {name: i for i, (_lo, _hi, name) in enumerate(SEP_LENGTHS)}
    return {key: {label: {"pairs": int(v[1]), "auc": round(v[0] / v[1], 3) if v[1] else None}
                  for label, v in sorted(d.items(), key=lambda kv: (order.get(kv[0], 99), kv[0]))}
            for key, d in acc.items()}


def why(capture: Path, a: str, b: str, *, runs: Path | None = None, worst: int = 0) -> dict[str, Any]:
    head = rb.header_of(capture)
    relevant = head["relevant"]
    rows = {r["key"]: r for r in read_jsonl(capture) if "header" not in r}
    runs = runs or capture.parent
    arms = {x: {r["key"]: r for r in read_jsonl(rb.arm_path(runs, capture, x)) if "header" not in r}
            for x in (a, b)}
    keys = [k for k in rows if k in arms[a] and k in arms[b]]
    base = head["retrieval"]

    def mrr(x: str, k: str, order: str) -> float:
        o = rb.ranked(rows[k], arms[x][k], _settings(base, order), raw=(order == "raw"))
        return rb.query_metrics(rows[k], o, relevant)["mrr@10"]

    per = {o: {x: {k: mrr(x, k, o) for k in keys} for x in (a, b)} for o in ORDERS}

    def block(subset: list[str], order: str = "shipped") -> dict[str, Any]:
        if not subset:
            return {"n": 0}
        va = [per[order][a][k] for k in subset]
        vb = [per[order][b][k] for k in subset]
        out = {"n": len(subset), a: round(sum(va) / len(va), 4), b: round(sum(vb) / len(vb), 4)}
        if len(subset) >= 2:
            out["vs"] = rb.versus(vb, va)
        else:
            out["vs"] = {"delta": round(vb[0] - va[0], 4)}
        return out

    def split(label: Callable[[str], str]) -> dict[str, Any]:
        groups: dict[str, list[str]] = {}
        for k in keys:
            groups.setdefault(label(k), []).append(k)
        return {g: block(v) for g, v in sorted(groups.items())}

    displaced = {"queries": 0, "above": 0, "other_lang": 0}
    for k in keys:
        row = rows[k]
        pa, _ = first_relevant(row, rb.ranked(row, arms[a][k], base), relevant)
        ob = rb.ranked(row, arms[b][k], base)
        pb, ib = first_relevant(row, ob, relevant)
        if pa is None or (pb is not None and pb <= pa):
            continue
        displaced["queries"] += 1
        stop = (pb - 1) if pb is not None else rb.TOP
        lang = (row["candidates"][ib]["lang"] if ib is not None else None)
        if lang is None:   # B lost it from the top 10: A's first relevant record's language
            _p, ia = first_relevant(row, rb.ranked(row, arms[a][k], base), relevant)
            lang = row["candidates"][ia].get("lang")
        for i, _j, _s in ob[:stop]:
            displaced["above"] += 1
            displaced["other_lang"] += int((row["candidates"][i].get("lang") or "").lower() != (lang or "").lower())

    losers = sorted(keys, key=lambda k: (per["shipped"][b][k] - per["shipped"][a][k], k))[:worst]
    worst_rows = [{"key": k, "kind": rows[k].get("kind"), "lang": rows[k].get("lang"), "query": rows[k].get("query"),
                   "sent": sorted({c["query"] for c in arms[b][k]["calls"]}),
                   a: _top(rows[k], rb.ranked(rows[k], arms[a][k], base), relevant, 3),
                   b: _top(rows[k], rb.ranked(rows[k], arms[b][k], base), relevant, 5)}
                  for k in losers if per["shipped"][b][k] < per["shipped"][a][k]]
    return {
        "set": head["set"], "a": a, "b": b, "queries": len(keys), "worst": worst_rows,
        "orders": {o: block(keys, o) for o in ORDERS},
        "by_kind": split(lambda k: rows[k].get("kind") or ""),
        "by_query_lang": split(lambda k: (rows[k].get("lang") or (rows[k].get("plan") or {}).get("query_lang")
                                          or "und").lower()),
        "by_list_langs": split(lambda k: "one language" if _langs(rows[k]) == 1 else "two or more"),
        "by_variants": split(lambda k: "one query sent" if len({c["query"] for c in arms[b][k]["calls"]}) == 1
                             else "several (translations)"),
        "by_relevant_length": split(lambda k: _bucket(_rel_len(rows[k], relevant))),
        "by_cut": split(lambda k: "window cut a text" if (arms[a][k].get("cut") or arms[b][k].get("cut"))
                        else "nothing cut"),
        "scale": {x: language_scale({k: rows[k] for k in keys}, arms[x], relevant) for x in (a, b)},
        "separation": {x: separation({k: rows[k] for k in keys}, arms[x], relevant) for x in (a, b)},
        "displaced": displaced,
    }


def markdown(r: dict[str, Any]) -> str:
    a, b = r["a"], r["b"]

    def line(name: str, s: dict[str, Any]) -> str:
        if not s.get("n"):
            return f"| {name} | 0 | | | |"
        v = s["vs"]
        ci = f" [{v['interval95'][0]:+.3f}, {v['interval95'][1]:+.3f}], p {v['p']}" if "p" in v else ""
        return f"| {name} | {s['n']} | {s[a]:.3f} | {s[b]:.3f} | {v['delta']:+.3f}{ci} |"

    out = [f"# Why {b} differs from {a} on {r['set']} ({r['queries']} queries)", "",
           f"| | n | MRR {a} | MRR {b} | {b} − {a} |", "|---|---|---|---|---|"]
    out += [line(f"order: {o}", s) for o, s in r["orders"].items()]
    for title, key in (("kind", "by_kind"), ("query language", "by_query_lang"), ("list", "by_list_langs"),
                       ("queries sent", "by_variants"), ("first relevant chunk", "by_relevant_length"),
                       ("window", "by_cut")):
        out += [line(f"{title}: {g}", s) for g, s in r[key].items()]
    out += ["", "Scale by language (not-relevant records, offset from the list median in units of the arm's "
                "median absolute offset; lists with two languages or more):", ""]
    for x in (a, b):
        s = r["scale"][x]
        langs = ", ".join(f"{lang} {v['offset']:+.2f} (n {v['n']})" for lang, v in s["langs"].items())
        out.append(f"- {x}: spread {s['spread']}; {langs}")
    sep = r.get("separation")
    if sep:
        out += ["", "Separation (within-list AUC, relevant against not-relevant chunks; 0.5 = no separation):", "",
                f"| relevant chunk | pairs | AUC {a} | AUC {b} |", "|---|---|---|---|"]
        for key, title in (("length", "length"), ("lang", "language")):
            for label, v in sep[a][key].items():
                w = sep[b][key].get(label, {})
                out.append(f"| {title} {label} | {v['pairs']} | {v['auc']} | {w.get('auc')} |")
    d = r["displaced"]
    share = f"{d['other_lang'] / d['above']:.0%}" if d["above"] else "-"
    out += ["", f"Displaced by: in {d['queries']} queries {b} put the first relevant record lower; of the "
                f"{d['above']} records it put above, {d['other_lang']} ({share}) are in another language."]
    for w in r.get("worst") or []:
        out += ["", f"## [{w['kind']}] {w['key']} ({w['lang']}): {w['query']}", f"sent: {w['sent']}"]
        for x in (a, b):
            out.append(f"**{x}**")
            out += [f"    {p}. {'REL ' if t['relevant'] else '    '}{t['uid']} [{t['lang']}] {t['score']} {t['text']}"
                    for p, t in enumerate(w[x], 1)]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tools.measure.rerank_why")
    p.add_argument("capture", type=Path)
    p.add_argument("--a", required=True, help="the base arm (the live reranker)")
    p.add_argument("--b", required=True, help="the arm that lost")
    p.add_argument("--runs", type=Path)
    p.add_argument("--worst", type=int, default=8, help="the queries B lost most on, to read")
    p.add_argument("--out", help="PREFIX: writes PREFIX.md and PREFIX.json")
    args = p.parse_args(argv)
    r = why(args.capture, args.a, args.b, runs=args.runs, worst=args.worst)
    text = markdown(r)
    print(text)
    if args.out:
        Path(args.out + ".md").write_text(text + "\n", encoding="utf-8")
        Path(args.out + ".json").write_text(json.dumps(r, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
