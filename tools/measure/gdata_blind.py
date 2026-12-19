"""THE BLIND TEST of two (or more) gutenberg-data runs (the operator,
2026-12-07: "Compare qwen3 6 vs qwen4 then, make the test not biased by the
previous fixes and keep it short, I want an understanding of what is the
confidence level. For this kind of collection it is better to find less but
correct than find more but mostly wrong").

WHAT REMOVES THE BIAS:
- the books: a new `--seed` pick with the tuned book `--exclude`d, so no fix
  was made by reading these passages (the pilot's options);
- the facts judged: a random sample of what each run KEEPS (not dropped by
  A), the same number per run, drawn by a fixed seed — never the 35B's own
  earlier statements, as the scorecard was;
- the judge: the rows of all runs are shuffled together and say nothing of
  the model that made them. The key that maps a row back stays apart.
What it cannot remove: the prompts were written while reading the 35B.

THE MEASURE is precision: the share of kept facts that are right, with its
95 % interval (Wilson), and the gap between runs with its own (Newcombe's
hybrid score interval) — the operator's "less but correct". The yield
(right facts per chunk) is shown beside it, never instead.

A fact is RIGHT only when all four hold: the passage states it; the subject
is the item meant (or, unlinked, the right words); the property says what
the passage says, in its direction; the object or value is the one meant.
Otherwise WRONG, with the first part that fails: stated | subject | property
| object. UNSURE is allowed and counts for neither side.

Each verdict becomes a CHECK of the fact (tools/measure/gdata_reliability.py),
written to OUT/checks.jsonl, so the judging raises the facts' reliability.
A second verdicts file (a person checking part of the rows) gives the
judges' agreement (Cohen's kappa), which is the confidence in the judge.

    python -m tools.measure.gdata_blind sheet --runs A,B --n 100 --out DIR [--root …]
    python -m tools.measure.gdata_blind score --out DIR --verdicts V1.jsonl [V2.jsonl …]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from tools.measure import gdata_reliability as rel

SEED = "gdata-blind-1"
N = 100
PARTS = ("stated", "subject", "property", "object")
#: THE RUBRIC, the judge's instructions byte for byte: the reliability index
#: carries it (09 §9.3 `reliability.rubric`, its text and sha256)
RUBRIC = ("Judge each fact against its passage only. RIGHT when all four hold: the passage states it; the "
          "subject is the item meant; the property says what the passage says, in its direction; the object "
          "or value is the one meant. Otherwise WRONG, with the first part that fails "
          f"({' | '.join(PARTS)}). UNSURE counts for neither side.\n\n"
          'Answer one JSON line per row: {"id": …, "verdict": "right|wrong|unsure", "part": …, '
          '"by": {"kind": "model|person", "id": …}}')
#: the passage shown around a fact: its sentences, and at most this many characters
PASSAGE_CHARS = 900
Z = 1.959963984540054


# ---- the population and the sample ---------------------------------------------

def kept(book: dict) -> list[tuple[int, dict, dict, dict]]:
    """A run's kept facts: (statement index, chunk, statement, items), every
    statement not dropped by A and not left open (an "unknown value")."""
    out = []
    for ch in book.get("chunks") or []:
        items = {it["id"]: it for it in ch.get("items") or []}
        for i, st in enumerate(ch.get("statements") or []):
            v = st.get("constraints") or {}
            if v.get("verdict") == "dropped" or st.get("somevalue"):
                continue
            if str(st.get("subject")) not in items:
                continue
            out.append((i, ch, st, items))
    return out


def _order(seed: str, *parts: object) -> str:
    return hashlib.sha256(json.dumps([seed, *parts], ensure_ascii=False).encode()).hexdigest()


def sample(runs: dict[str, list[dict]], n: int, seed: str = SEED) -> list[dict]:
    """`n` kept facts of each run (all of them where it has fewer), drawn by
    `seed`, then every run's rows shuffled together. Each row:
    {id, run, uid, index, statement, key, chunk, st, items}."""
    rows = []
    for run, books in runs.items():
        pool = [(b, i, ch, st, items) for b in books for i, ch, st, items in kept(b)]
        pool.sort(key=lambda x: _order(seed, run, x[0]["uid"], x[2].get("index"), x[1]))
        for b, i, ch, st, items in pool[:n]:
            rid = _order(seed, "id", run, b["uid"], ch.get("index"), i)[:10]
            rows.append({"id": rid, "run": run, "uid": b["uid"], "index": ch.get("index"), "statement": i,
                         "key": rel.statement_key(ch, st, items), "chunk": ch, "st": st, "items": items,
                         "extractor": b.get("model")})
    rows.sort(key=lambda r: _order(seed, "shuffle", r["id"]))
    return rows


# ---- what the judge sees --------------------------------------------------------

def passage(text: str, starts: Iterable[int | None], sentence: Callable[[str, int], list[int]]) -> str:
    """The sentences of `text` holding the fact's ends, with the one before
    (a pronoun's referent), PASSAGE_CHARS at most; the chunk's start where no
    end has an offset."""
    at = [s for s in starts if isinstance(s, int)]
    if not at:
        return text[:PASSAGE_CHARS] + ("…" if len(text) > PASSAGE_CHARS else "")
    lo = min(sentence(text, a)[0] for a in at)
    hi = max(sentence(text, a)[1] for a in at)
    if lo > 0:
        lo = sentence(text, max(0, lo - 2))[0]
    got = text[lo:hi].strip()
    return got if len(got) <= PASSAGE_CHARS else got[:PASSAGE_CHARS] + "…"


def _end(ref, items: dict, entity: Callable[[str], dict | None]) -> dict | None:
    from tools.measure import wikidata_constraints as wc
    it = items.get(str(ref)) if ref is not None else None
    if it is None:
        return None
    got = {"words": it.get("surface")}
    q = it.get("qid")
    if q:
        e = entity(q)
        desc = ((e or {}).get("descriptions") or {})
        got.update(item=q, label=wc._label(e),
                   description=next((d.get("value") for lg in ("en", "it", *sorted(desc))
                                     if isinstance(d := desc.get(lg), dict) and d.get("value")), None))
    else:
        got["item"] = "none (a new entity, named by these words)"
    return got


def blind_row(row: dict, text: str, entity: Callable[[str], dict | None],
              sentence: Callable[[str, int], list[int]]) -> dict:
    """The row as the judge sees it: no run, no model, no book id."""
    from tools.measure import wikidata_constraints as wc
    st, items = row["st"], row["items"]
    subj, obj = items.get(str(st["subject"])), items.get(str(st.get("object")))
    pid = st.get("property_resolved") or (st.get("property") if not st.get("new_relationship") else None)
    prop = ({"id": pid, "label": wc._label(entity(pid)) or st.get("property_label")} if pid
            else {"relation": st.get("relation") or st.get("property_label")})
    out = {"id": row["id"], "passage": passage(text, [(subj or {}).get("start"), (obj or {}).get("start")], sentence),
           "subject": _end(st["subject"], items, entity), "property": prop}
    if st.get("object") is not None and obj is not None:
        out["object"] = _end(st["object"], items, entity)
    else:
        out["value"] = st.get("value")
    if st.get("qualifiers"):
        out["qualifiers"] = st["qualifiers"]
    return out


def write_sheet(rows: list[dict], blind: list[dict], out: Path, populations: dict[str, dict],
                sample_id: str | None = None) -> None:
    """OUT/sheet.jsonl (the judge's rows), OUT/sheet.md (the same, to read),
    OUT/key.json (row → run, book, chunk, statement, fact key: never shown to
    the judge)."""
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "sheet.jsonl", "w", encoding="utf-8") as f:
        for b in blind:
            f.write(json.dumps(b, ensure_ascii=False) + "\n")
    lines = ["# gutenberg-data blind sheet", "", RUBRIC, ""]
    for b in blind:
        def said(e):
            if e is None:
                return "—"
            return (f"«{e.get('words')}» → {e.get('item')}"
                    + (f" {e['label']}" if e.get("label") else "")
                    + (f" ({e['description']})" if e.get("description") else ""))
        p = b["property"]
        lines += [f"## {b['id']}", "", f"> {b['passage']}", "",
                  f"- subject: {said(b['subject'])}",
                  f"- property: {p['id'] + ' ' + str(p.get('label')) if p.get('id') else 'relation: ' + str(p.get('relation'))}",
                  f"- object: {said(b['object'])}" if "object" in b else f"- value: {b.get('value')!r}",
                  *([f"- qualifiers: {json.dumps(b['qualifiers'], ensure_ascii=False)}"] if b.get("qualifiers") else []),
                  ""]
    (out / "sheet.md").write_text("\n".join(lines), encoding="utf-8")
    key = {r["id"]: {"run": r["run"], "uid": r["uid"], "index": r["index"], "statement": r["statement"],
                     "key": r["key"], "extractor": r["extractor"], "stratum": r.get("stratum"),
                     "auto_ok": ((r["st"].get("constraints") or {}).get("verdict") == "ok")} for r in rows}
    (out / "key.json").write_text(json.dumps({"rows": key, "populations": populations,
                                              **({"sample": sample_id} if sample_id else {})}, ensure_ascii=False,
                                             indent=1), encoding="utf-8")


# ---- the scores ---------------------------------------------------------------------

def wilson(k: int, n: int, z: float = Z) -> tuple[float, float]:
    """The Wilson score interval of k successes in n (Wilson 1927)."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def newcombe(k1: int, n1: int, k2: int, n2: int) -> tuple[float, float, float]:
    """p1 − p2 with its 95 % interval, Newcombe's hybrid score method (1998, method 10)."""
    p1, p2 = (k1 / n1 if n1 else 0.0), (k2 / n2 if n2 else 0.0)
    l1, u1 = wilson(k1, n1)
    l2, u2 = wilson(k2, n2)
    d = p1 - p2
    return d, d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2), d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)


def kappa(a: dict[str, str], b: dict[str, str]) -> tuple[int, float | None, float | None]:
    """(rows both judged right or wrong, their agreement, Cohen's kappa)."""
    common = [i for i in a if i in b and a[i] in ("right", "wrong") and b[i] in ("right", "wrong")]
    n = len(common)
    if not n:
        return 0, None, None
    agree = sum(a[i] == b[i] for i in common) / n
    pa = sum(a[i] == "right" for i in common) / n
    pb = sum(b[i] == "right" for i in common) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return n, agree, (None if pe == 1 else (agree - pe) / (1 - pe))


def read_verdicts(path: Path) -> list[dict]:
    got = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            v = json.loads(line)
            if v.get("id") and v.get("verdict") in rel.VERDICTS:
                got.append(v)
    return got


def score(out: Path, verdict_files: list[Path], at: str = "") -> dict:
    """Precision per run from the FIRST verdicts file, the gaps between runs,
    the yield, the judges' agreement from the others, the error parts, and
    every verdict appended as a check (OUT/checks.jsonl) with each run's
    reliability levels after it. OUT/score.json and OUT/score.md."""
    doc = json.loads((out / "key.json").read_text(encoding="utf-8"))
    keyed, pops = doc["rows"], doc["populations"]
    files = [read_verdicts(p) for p in verdict_files]
    first = {v["id"]: v for v in files[0] if v["id"] in keyed}
    runs = sorted(pops)
    res: dict = {"runs": {}, "gaps": [], "agreement": [], "unknown_ids": sorted(
        {v["id"] for f in files for v in f if v["id"] not in keyed})}
    for run in runs:
        vs = [v for i, v in first.items() if keyed[i]["run"] == run]
        k = sum(v["verdict"] == "right" for v in vs)
        n = sum(v["verdict"] in ("right", "wrong") for v in vs)
        lo, hi = wilson(k, n)
        pop = pops[run]
        per_chunk = pop["kept"] / pop["chunks"] if pop["chunks"] else 0.0
        res["runs"][run] = {
            "model": pop.get("model"), "chunks": pop["chunks"], "kept": pop["kept"], "sampled": pop["sampled"],
            "judged": n, "right": k, "unsure": sum(v["verdict"] == "unsure" for v in vs),
            "precision": (k / n if n else None), "ci95": [lo, hi],
            "right_per_chunk": [per_chunk * (k / n if n else 0.0), per_chunk * lo, per_chunk * hi],
            "wrong_parts": {p: sum(1 for v in vs if v["verdict"] == "wrong" and v.get("part") == p)
                            for p in (*PARTS, None)}}
    for i, a in enumerate(runs):
        for b in runs[i + 1:]:
            ra, rb = res["runs"][a], res["runs"][b]
            d, lo, hi = newcombe(ra["right"], ra["judged"], rb["right"], rb["judged"])
            res["gaps"].append({"a": a, "b": b, "diff": d, "ci95": [lo, hi],
                                "settled": lo > 0 or hi < 0})
    base = {v["id"]: v["verdict"] for v in files[0]}
    for f in files[1:]:
        other = {v["id"]: v["verdict"] for v in f}
        n, agree, kap = kappa(base, other)
        res["agreement"].append({"by": (f[0].get("by") if f else None), "rows": n, "agreement": agree,
                                 "kappa": kap})
    # every verdict a check of its fact, once
    cf = out / "checks.jsonl"
    have = set()
    if cf.is_file():
        have = {(c["key"], json.dumps(c["by"], sort_keys=True), c["verdict"], c.get("at", ""))
                for c in (json.loads(x) for x in cf.read_text(encoding="utf-8").splitlines() if x.strip())}
    with open(cf, "a", encoding="utf-8") as fh:
        for f in files:
            for v in f:
                if v["id"] not in keyed or not rel.valid(v):
                    continue
                c = {"key": keyed[v["id"]]["key"], "by": v["by"], "verdict": v["verdict"],
                     **({"part": v["part"]} if v.get("part") else {}), "at": v.get("at", at)}
                sig = (c["key"], json.dumps(c["by"], sort_keys=True), c["verdict"], c["at"])
                if sig not in have:
                    have.add(sig)
                    fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    checks = rel.read_checks(cf)
    for run in runs:
        levels: dict[str, int] = {}
        for row in (r for r in keyed.values() if r["run"] == run):
            t = rel.reliability(row["auto_ok"], checks.get(row["key"], []), row.get("extractor")).tag
            levels[t] = levels.get(t, 0) + 1
        res["runs"][run]["reliability"] = dict(sorted(levels.items()))
    # THE RELIABILITY INDEX (tools/measure/gdata_index.py): the deciding judge's
    # verdicts counted per (method, stratum), beside the score
    from tools.measure import gdata_index
    in_order = [first[i] for i in keyed if i in first]          # the sample's order
    idx = gdata_index.index(keyed, in_order, {run: pops[run].get("method") for run in runs},
                            sample={"id": str(doc.get("sample") or out.name), "seed": None}, rubric=RUBRIC,
                            scored=(at or time.strftime("%Y-%m-%d"))[:10])
    gdata_index.write(out, idx)
    res["index"] = {run: {"method_digest": v["method_digest"],
                          "strata": {gdata_index.said(x["stratum"]): x["R"] for x in v["shown"]}}
                    for run, v in idx.items()}
    (out / "score.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "score.md").write_text("\n".join(report(res)), encoding="utf-8")
    return res


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.0f} %"


def report(res: dict) -> list[str]:
    lines = ["# gutenberg-data blind test", "",
             "| run | model | chunks | kept facts | judged | right | precision (95 % CI) | right facts per chunk (95 % CI) |",
             "|---|---|---|---|---|---|---|---|"]
    for run, r in res["runs"].items():
        y = r["right_per_chunk"]
        lines.append(f"| {run} | {r['model']} | {r['chunks']} | {r['kept']} | {r['judged']} | {r['right']} | "
                     f"{_pct(r['precision'])} ({_pct(r['ci95'][0])}–{_pct(r['ci95'][1])}) | "
                     f"{y[0]:.1f} ({y[1]:.1f}–{y[2]:.1f}) |")
    lines += ["", "| gap | difference (95 % CI) | settled? |", "|---|---|---|"]
    for g in res["gaps"]:
        lines.append(f"| {g['a']} − {g['b']} | {100 * g['diff']:+.0f} points ({100 * g['ci95'][0]:+.0f} to "
                     f"{100 * g['ci95'][1]:+.0f}) | {'yes' if g['settled'] else 'no: the interval holds 0'} |")
    lines += ["", "Wrong facts by the first part that fails:", ""]
    for run, r in res["runs"].items():
        lines.append(f"- {run}: " + ", ".join(f"{p or 'not said'} {n}" for p, n in r["wrong_parts"].items() if n))
    if res["agreement"]:
        lines += ["", "Judges' agreement with the first verdicts:", ""]
        for a in res["agreement"]:
            kap = "—" if a["kappa"] is None else f"{a['kappa']:.2f}"
            lines.append(f"- {json.dumps(a['by'])}: {a['rows']} rows, agreement {_pct(a['agreement'])}, kappa {kap}")
    lines += ["", "Reliability of the sampled facts after the checks:", ""]
    for run, r in res["runs"].items():
        lines.append(f"- {run}: " + ", ".join(f"{t} {n}" for t, n in r["reliability"].items()))
    return lines


# ---- on the node --------------------------------------------------------------------

def sheet_on_node(run_dirs: dict[str, Path], n: int, out: Path, root: Path, name: str = "gutenberg",
                  seed: str = SEED) -> list[dict]:
    """The sheet of these runs: each chunk's text cut again from the
    collection and checked against the hash the run saved (a chunk that no
    longer matches is left out and said); the labels from the node's wikidata."""
    from app.engines.embeddings import chunk_text_hash
    from app.hold import annotations
    from app.hold import collection as col
    from app.pack import records as pack_records
    from tools.measure import gutenberg_data_pilot as pilot
    codex = col.read(root, name)
    checker = pilot._checker(root)
    runs = {run: [json.loads(p.read_text(encoding="utf-8")) for p in pilot._book_paths(d)]
            for run, d in run_dirs.items()}
    from tools.measure import gdata_index as gindex
    parts: dict[str, str] = {}
    strata: dict[str, str] = {}
    texts: dict[tuple[str, int], str] = {}
    for books in runs.values():
        for b in books:
            if b["uid"] not in parts:
                parts[b["uid"]] = _part_of(root, name, b["uid"])
            rec = pack_records.read_fields(Path(parts[b["uid"]]), b["uid"],
                                           ("uid", "native_id", "sections", "lang", "title", "date", "creators",
                                            "extra"))
            strata[b["uid"]] = gindex.stratum(rec)
            cut = list(annotations.chunks_of(codex, rec).items())
            for ch in b["chunks"]:
                i = ch.get("index")
                if isinstance(i, int) and i < len(cut) and chunk_text_hash(cut[i][1]).hex() == ch.get("text_hash"):
                    texts[(b["uid"], i)] = cut[i][1]
                else:
                    print(f"{b['uid']} chunk {i}: not the cut's own any more, left out")
                    ch["statements"] = []
    rows = [{**r, "stratum": strata.get(r["uid"])} for r in sample(runs, n, seed)]
    blind = [blind_row(r, texts[(r["uid"], r["index"])], checker.entity, pilot._sentence) for r in rows]
    pops = {run: {"model": (books[0].get("model") if books else None),
                  # the run's method, where every book states the same one (gdata_index's key)
                  "method": (books[0].get("method") if books and all(b.get("method") == books[0].get("method")
                                                                      for b in books) else None),
                  "chunks": sum(len(b["chunks"]) for b in books),
                  "kept": sum(len(kept(b)) for b in books),
                  "sampled": sum(1 for r in rows if r["run"] == run)} for run, books in runs.items()}
    write_sheet(rows, blind, out, pops, sample_id=f"{seed} n={n}")
    return rows


def _part_of(root: Path, name: str, uid: str) -> str:
    """The record part holding `uid` in the current snapshot."""
    from app.hold import collection as col
    from app.pack import records as pack_records
    from app.share import seeder
    tree = col.shard_dir_of(root, name)
    snap = seeder.current_snapshot(tree)
    for s in snap.shards:
        part = Path(tree) / s.path
        if part.is_file() and uid in pack_records.cached_index(part).uids:
            return str(part)
    raise SystemExit(f"{uid}: no part of {name}'s current snapshot holds it")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet", help="sample each run's kept facts into one blind sheet")
    s.add_argument("--runs", required=True, metavar="DIR,DIR", help="the runs' --out directories")
    s.add_argument("--n", type=int, default=N, help=f"facts sampled per run (default {N})")
    s.add_argument("--seed", default=SEED)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--root", type=Path, default=None)
    s.add_argument("--collection", default="gutenberg")
    c = sub.add_parser("score", help="precision, gaps, agreement and reliability from the verdicts")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--verdicts", type=Path, nargs="+", required=True,
                   help="the first file decides the precision; the others give the judges' agreement")
    a = p.parse_args(argv)
    if a.cmd == "sheet":
        from app.node.node_create import _default_root
        dirs = {Path(x).name: Path(x) for x in a.runs.split(",") if x.strip()}
        rows = sheet_on_node(dirs, a.n, a.out, a.root or _default_root(), a.collection, a.seed)
        print(f"{len(rows)} rows: {a.out / 'sheet.md'} (the key apart: {a.out / 'key.json'})")
        return 0
    print("\n".join(report(score(a.out, a.verdicts))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
