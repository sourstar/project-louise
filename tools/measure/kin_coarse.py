"""MEASUREMENT (not product code): kin collections searched as ONE entity, a
coarse estimate (operator, 2026-12-13: "the general idea is that sister and
step-sister should be considered as one entity; currently the search finds
results in each one"; "Use only wikipedia/wikidata and The Met and the
described step-sister for the testing … Keep the testing very simple; we need
some coarse estimation before proceeding further"). The reading is in
docs/notes/kin-search.md.

PAIRS, each two collections whose records name one ENTITY:

- met:  The Met and its step-sister The Met described. A reading names the
        Met record it read (`extra.source.uid`), so both map to the Met uid.
- louvre: the Louvre and louvre-described, the same way (the alternative
        while met-described is in quarantine; the operator, 2026-12-13).
- wiki: Wikipedia and Wikidata. An article names its item in its own corpus
        (`extra.wikidata`, page_props; docs/notes/wikipedia-qids.md), so an
        article and the Wikidata record map to the QID.

Four verbs:

  draw    PAIR OUT.jsonl [-n 20] [--seed kin-1] [--collections A,B]
          On the node, read-only: N targets drawn by seed with what a query
          writer needs (met: the record's title, artist, date and one
          description; wiki: the article's title and lead, the item's
          description and a few statements with their labels). The queries
          are written from it by hand into a TSV, `pair \\t target \\t kind
          \\t text` (tools/measure/kin_queries.tsv).
  capture QUERIES.tsv OUT.jsonl [--pairs met,wiki] [--met A,B] [--wiki A,B]
          [--k 20] [--pilot 3]
          On the node: each query through the PRODUCT's
          `retrieval.federated_search(keep_lists=True)` over its pair, as
          fusion_calibration's collect does. It keeps each collection's list
          (rank, legs, reranker score), the merged order the page shows, and
          each record's entity. For wiki it also keeps the item-valued
          statements of every entity in the lists (the graph arm). Resumable.
          A search that withheld a leg, or the reranker of a collection that
          has one, is refused and the run stops with exit 3 (measuring.md
          §13). `--pilot N` stops after the first N queries of each kind
          (§12).
  score   CAPTURE.jsonl
          Anywhere, offline. Four arms, by the target entity's rank:
          A  TODAY: the product's merged order, one hit per entity (the
             collapse of app/ask/pictures.py; for wiki this is GENEROUS to
             today, which never collapses an article with its item).
          B  ENTITY RRF OF THE LEGS: every leg of both collections (text,
             vector, catalogue: each collection's own, so six lists) ranks
             entities, fused by RRF k=60, ties by entity bytes. No reranker.
          R  ENTITY RRF OF THE RERANKED LISTS: each collection's reranked
             order, by entity, fused by RRF.
          Ba, Ra  B and R with each list's RRF vote weighted by its
             collection's ACCURACY (the operator, 2026-12-13: "a reliability
             (or in this case … "accuracy") factor, that shall be considered
             in the final ranking"): a step-sister's measured R (02 §2.10,
             its Codex's pooled entry for her author), 1.0 for what the
             source states. Made only where some list is below 1 and none is
             "not measured" — so for met, not for wiki.
          C  (wiki) R plus a GRAPH leg: seeds are the first SEEDS entities of
             Wikidata's list; an entity scores the number of seeds it links
             to or is linked from by an item-valued statement held in the
             capture. A coarse stand-in for Personalized PageRank (HippoRAG,
             Gutiérrez et al. 2024) with no graph index built.
          Per pair and kind: R@1, R@10 and MRR@10, and B/R/C won–lost–tied
          against A on the reciprocal rank at 10.

What it does NOT measure: the legs only as far as each collection's list
reached (its candidates after its own rerank and grouping, `--k`), and no
reranker reading a record together with its description (that needs a new
rerank call; a later step if this estimate says the idea pays).
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from tools.measure import jsonl

RRF_K = 60
TOP = 10
SEEDS = 5                  # the graph arm's seeds: Wikidata's first entities
LIST_KEEP = 50             # records kept per collection list
LEGS = ("text", "vector", "catalog")
PAIRS = ("met", "louvre", "wiki")
#: louvre: the alternative to met while met-described is in quarantine on the
#: node (the operator, 2026-12-13: "You can use the louvre as alternative");
#: louvre-described is the same describer's, her index re-keyed on it
DEFAULT_COLLECTIONS = {"met": ("met", "met-described"), "louvre": ("louvre", "louvre-described"),
                       "wiki": ("wikipedia", "wikidata")}


# ---------------------------------------------------------------- files


def read_jsonl(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in jsonl.lines(Path(path).read_text(encoding="utf-8"))
            if line.strip()]


def append_jsonl(path: Path, row: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def read_queries(path: Path) -> list[dict]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        pair, target, kind, text = line.split("\t", 3)
        out.append({"pair": pair, "target": target, "kind": kind, "query": text.strip()})
    return out


# ---------------------------------------------------------------- entities (pure)


def wikidata_qid(uid: str) -> str | None:
    """`wikidata:42` → `Q42` (app/plugins/wikidata/ids.py: an item's native id
    is its number, a property's PROPERTY_BASE + n)."""
    from app.plugins.wikidata import ids
    try:
        return ids.entity_id_of(uid.split(":", 1)[1])
    except (IndexError, ValueError):
        return None


def entity_of(role: str, uid: str, info: dict[str, Any] | None) -> str:
    """The entity a record stands for. `role`: `step` (a step-sister: her
    source record's uid), `wikipedia` (the item its own page_props name),
    `wikidata` (its own QID), anything else (its own uid). A record whose
    entity is not known stands for itself."""
    info = info or {}
    if role == "step" and info.get("source_uid"):
        return str(info["source_uid"])
    if role == "wikipedia" and info.get("qid"):
        return str(info["qid"])
    if role == "wikidata":
        return wikidata_qid(uid) or uid
    return uid


def first_each(entities: Iterable[str]) -> list[str]:
    """An order of entities, each at its first place (a list ranks records;
    an entity's rank is its best record's, counted among entities)."""
    seen: set[str] = set()
    out = []
    for e in entities:
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def rrf(lists: list[list[str]], k: int = RRF_K, weights: list[float] | None = None) -> list[str]:
    """Reciprocal rank fusion (05 §5.1): an entity scores the sum over the
    lists that rank it of w / (k + rank), rank from 1 among the list's
    distinct entities, w the list's weight (1 unless given: WEIGHTED RRF, the
    named variant Elasticsearch's and OpenSearch's RRF retrievers offer);
    ties by entity bytes. Nothing is dropped: every entity of every list is
    in the result, whatever its weight (invariant 4 (4))."""
    weights = weights or [1.0] * len(lists)
    score: dict[str, float] = defaultdict(float)
    for lst, w in zip(lists, weights):
        for rank, e in enumerate(first_each(lst), 1):
            score[e] += w / (k + rank)
    return sorted(score, key=lambda e: (-score[e], e.encode("utf-8")))


def accuracy_of(c: Any) -> float | None:
    """The collection's ACCURACY (the operator, 2026-12-13; 02 §2.10's
    reliability index R): a step-sister's pooled entry for her author, Σ good
    / Σ all (app/hold/reliability.py `r`); 1.0 for a collection whose content
    the source states (rule); None where her author has no campaign — "not
    measured", never borrowed."""
    from app.hold import codex as cx, reliability
    codex = getattr(c, "codex", None)
    if not cx.is_step(codex):
        return 1.0
    try:
        keys = reliability.keys_of((codex.step_of or {}).get("method") or {})
    except cx.CodexError:
        return None                       # no author: no campaign can be hers
    for e in getattr(codex, "reliability", None) or ():
        if e.get("method") in keys and not e.get("stratum"):
            got = reliability.r(e)
            return float(got) if got is not None else None
    return None


def leg_lists(hits: list[dict]) -> list[list[str]]:
    """One collection's list split back into its legs: per leg, its records
    in the order of their rank in that leg (`leg_ranks`), as entities."""
    out = []
    for leg in LEGS:
        ranked = sorted(((h["leg_ranks"][leg], i, h["entity"]) for i, h in enumerate(hits)
                         if leg in (h.get("leg_ranks") or {})))
        if ranked:
            out.append(first_each(e for _, _, e in ranked))
    return out


def graph_list(seeds: list[str], pool: Iterable[str], links: dict[str, list[str]],
               order_hint: list[str]) -> list[str]:
    """The coarse graph leg: every entity of `pool` or reached from a seed,
    seeds excepted, scored by the seeds it is adjacent to (an item-valued
    statement in either direction); score 0 is not listed. Ties by the place
    in `order_hint`, then entity bytes."""
    seed_set = set(seeds)
    out_of = {e: set(v) for e, v in links.items()}
    candidates = set(pool)
    for s in seeds:
        candidates |= out_of.get(s, set())
    place = {e: i for i, e in enumerate(order_hint)}
    scored = []
    for e in candidates - seed_set:
        mine = out_of.get(e, set())
        n = sum(1 for s in seeds if s in mine or e in out_of.get(s, set()))
        if n:
            scored.append((-n, place.get(e, len(place)), e.encode("utf-8"), e))
    return [t[3] for t in sorted(scored)]


def rank_of(order: list[str], target: str) -> int | None:
    for i, e in enumerate(order, 1):
        if e == target:
            return i
    return None


def arms(row: dict, accuracy: dict[str, float] | None = None) -> dict[str, list[str]]:
    """The orders of one captured query (the module's docstring). `accuracy`:
    a collection's accuracy where the capture holds none (`score
    --accuracy`). The accuracy-weighted arms Ba and Ra are made only where a
    list's accuracy is below 1 and every list's is known."""
    lists = row["lists"]
    names = sorted(lists)
    out = {"A": first_each(h["entity"] for h in row["final"])}
    per_leg = [(n, lst) for n in names for lst in leg_lists(lists[n]["hits"])]
    out["B"] = rrf([lst for _, lst in per_leg])
    reranked = [first_each(h["entity"] for h in lists[n]["hits"]) for n in names]
    out["R"] = rrf(reranked)
    acc = {n: lists[n].get("accuracy", (accuracy or {}).get(n)) for n in names}
    if all(a is not None for a in acc.values()) and any(a < 1 for a in acc.values()):
        out["Ba"] = rrf([lst for _, lst in per_leg], weights=[acc[n] for n, _ in per_leg])
        out["Ra"] = rrf(reranked, weights=[acc[n] for n in names])
    if row["pair"] == "wiki":
        wd = [n for n in names if lists[n].get("role") == "wikidata"]
        seeds = first_each(h["entity"] for h in lists[wd[0]]["hits"])[:SEEDS] if wd else []
        pool = {e for lst in reranked for e in lst}
        g = graph_list(seeds, pool, row.get("links") or {}, out["R"])
        out["C"] = rrf(reranked + ([g] if g else []))
    return out


ARMS = ("A", "B", "Ba", "R", "Ra", "C")


def summarise(rows: list[dict], accuracy: dict[str, float] | None = None) -> list[dict]:
    """Per pair and kind, per arm: n, R@1, R@10, MRR@10, and won–lost–tied
    against A on the reciprocal rank at 10."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["pair"], r["kind"])].append(r)
        groups[(r["pair"], "all")].append(r)
    out = []
    for (pair, kind), rs in sorted(groups.items()):
        ranked = [{a: rank_of(o, r["target"]) for a, o in arms(r, accuracy).items()} for r in rs]
        for arm in ARMS:
            got = [x[arm] for x in ranked if arm in x]
            if not got:
                continue

            def rr(x: int | None) -> float:
                return 1.0 / x if x is not None and x <= TOP else 0.0
            line = {"pair": pair, "kind": kind, "arm": arm, "n": len(got),
                    "R@1": sum(1 for x in got if x == 1) / len(got),
                    "R@10": sum(1 for x in got if x is not None and x <= TOP) / len(got),
                    "MRR@10": sum(rr(x) for x in got) / len(got)}
            if arm != "A":
                d = [(rr(x[arm]), rr(x["A"])) for x in ranked if arm in x]
                line["wlt"] = (sum(1 for a, b in d if a > b), sum(1 for a, b in d if a < b),
                               sum(1 for a, b in d if a == b))
            out.append(line)
    return out


def table(lines: list[dict]) -> str:
    head = "| pair | kind | arm | n | R@1 | R@10 | MRR@10 | vs A won–lost–tied |\n|---|---|---|---:|---:|---:|---:|---|"
    body = [f"| {x['pair']} | {x['kind']} | {x['arm']} | {x['n']} | {x['R@1']:.2f} | {x['R@10']:.2f} | "
            f"{x['MRR@10']:.3f} | {'–'.join(map(str, x['wlt'])) if 'wlt' in x else ''} |" for x in lines]
    return "\n".join([head, *body])


#: the accuracy comparison (the operator, 2026-12-13: "a ranking comparison
#: considering a 1.0 accuracy for all and the actual accuracy index"): each
#: unweighted arm beside its accuracy-weighted twin
TWINS = (("B", "Ba"), ("R", "Ra"))


def _rr(x: int | None) -> float:
    return 1.0 / x if x is not None and x <= TOP else 0.0


def compare_accuracy(rows: list[dict], accuracy: dict[str, float] | None = None) -> list[dict]:
    """Per pair and kind, per twin: the same arm with every collection at
    accuracy 1.0 and at its actual accuracy, on the same captured lists.
    `wlt` is actual against 1.0 on the reciprocal rank at 10; `changed` the
    queries whose top 10 differs (order or members); `up`/`down` the target's
    mean move in places where it moved (positive: nearer the top), counted on
    the queries where both orders hold it. The accuracies used are shown."""
    groups: dict[tuple[str, str], list[tuple[dict, dict]]] = defaultdict(list)
    for r in rows:
        a = arms(r, accuracy)
        groups[(r["pair"], r["kind"])].append((r, a))
        groups[(r["pair"], "all")].append((r, a))
    out = []
    for (pair, kind), items in sorted(groups.items()):
        for flat, weighted in TWINS:
            both = [(r, a) for r, a in items if weighted in a]
            if not both:
                continue
            ranks = [(rank_of(a[flat], r["target"]), rank_of(a[weighted], r["target"])) for r, a in both]
            moves = [f - w for f, w in ranks if f is not None and w is not None and f != w]
            line = {"pair": pair, "kind": kind, "arm": f"{flat} → {weighted}", "n": len(both)}
            for tag, i in (("1.0", 0), ("actual", 1)):
                got = [t[i] for t in ranks]
                line[f"R@1 {tag}"] = sum(1 for x in got if x == 1) / len(got)
                line[f"R@10 {tag}"] = sum(1 for x in got if x is not None and x <= TOP) / len(got)
                line[f"MRR@10 {tag}"] = sum(_rr(x) for x in got) / len(got)
            d = [(_rr(w), _rr(f)) for f, w in ranks]
            line["wlt"] = (sum(1 for a, b in d if a > b), sum(1 for a, b in d if a < b),
                           sum(1 for a, b in d if a == b))
            line["changed"] = sum(1 for r, a in both if a[flat][:TOP] != a[weighted][:TOP])
            ups, downs = [m for m in moves if m > 0], [m for m in moves if m < 0]
            line["up"] = (len(ups), sum(ups) / len(ups) if ups else 0.0)
            line["down"] = (len(downs), sum(downs) / len(downs) if downs else 0.0)
            used: dict[str, float] = {}
            for r, _ in both:
                for n, li in r["lists"].items():
                    v = li.get("accuracy", (accuracy or {}).get(n))
                    if v is not None:
                        used[n] = v
            line["accuracy"] = used
            out.append(line)
    return out


def compare_table(lines: list[dict]) -> str:
    if not lines:
        return ("No accuracy comparison: no captured pair has a collection measured below 1.0 "
                "(what the source states is 1.0 by rule; a step-sister with no campaign is not measured).")
    head = ("| pair | kind | arm | n | MRR@10 at 1.0 | MRR@10 actual | R@1 at 1.0 | R@1 actual | R@10 at 1.0 | "
            "R@10 actual | actual vs 1.0 won–lost–tied | top 10 changed | target up (n, mean places) | "
            "target down (n, mean places) | accuracy used |\n" + "|---" * 4 + "|---:" * 6 + "|---" * 5 + "|")
    body = []
    for x in lines:
        acc = ", ".join(f"{n} {v:.3f}" for n, v in sorted(x["accuracy"].items()))
        body.append(f"| {x['pair']} | {x['kind']} | {x['arm']} | {x['n']} | {x['MRR@10 1.0']:.3f} | "
                    f"{x['MRR@10 actual']:.3f} | {x['R@1 1.0']:.2f} | {x['R@1 actual']:.2f} | "
                    f"{x['R@10 1.0']:.2f} | {x['R@10 actual']:.2f} | {'–'.join(map(str, x['wlt']))} | "
                    f"{x['changed']}/{x['n']} | {x['up'][0]}, +{x['up'][1]:.1f} | {x['down'][0]}, {x['down'][1]:.1f} | "
                    f"{acc} |")
    return "\n".join([head, *body])


# ---------------------------------------------------------------- the node's side


def role_of(c: Any) -> str:
    from app.hold import codex as cx
    if cx.is_step(getattr(c, "codex", None)):
        return "step"
    return c.plugin if c.plugin in ("wikipedia", "wikidata") else "record"


def _ro(c: Any) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{c.manifest_path}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def _rows(con: sqlite3.Connection, uids: list[str]) -> dict[str, sqlite3.Row]:
    out: dict[str, sqlite3.Row] = {}
    for i in range(0, len(uids), 500):
        batch = uids[i:i + 500]
        for r in con.execute(f"SELECT uid, native_id, path, title, authors, subjects, lang FROM documents "
                             f"WHERE uid IN ({','.join('?' * len(batch))})", batch):
            out[r["uid"]] = r
    return out


def _reading(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def infos(c: Any, uids: list[str]) -> dict[str, dict]:
    """What maps each record to its entity, read from its own collection:
    a reading's source uid; an article's item (`item_of` over its locator)."""
    role = role_of(c)
    if role not in ("step", "wikipedia") or not uids:
        return {}
    con = _ro(c)
    try:
        rows = _rows(con, uids)
    finally:
        con.close()
    out: dict[str, dict] = {}
    for uid, r in rows.items():
        if role == "step":
            src = (_reading(r["path"]).get("source") or {}).get("uid")
            out[uid] = {"source_uid": src} if src else {}
        else:
            from app.plugins.wikipedia import source as wp
            try:
                q = wp.item_of(r["path"], int(r["native_id"]))
            except Exception:   # noqa: BLE001 — an item that cannot be read: the article stands alone
                q = None
            out[uid] = {"qid": q} if q else {}
    return out


def _entity_json(c: Any, row: sqlite3.Row) -> dict | None:
    from app.plugins.wikidata import pack, source as wd
    try:
        dump, index = wd.split_locator(row["path"])
        return json.loads(pack.line(dump, index))
    except Exception:   # noqa: BLE001 — not in the pack: no statements for it
        return None


def item_links(obj: dict) -> list[str]:
    """Every item a Wikidata entity's statements point at (main snaks)."""
    out: set[str] = set()
    for statements in (obj.get("claims") or {}).values():
        for st in statements or ():
            dv = (((st or {}).get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(dv, dict) and isinstance(dv.get("id"), str) and dv["id"].startswith("Q"):
                out.add(dv["id"])
    return sorted(out)


def entities(wikidata: Any, qids: Iterable[str]) -> dict[str, dict]:
    """QID -> the entity's JSON as its pack holds it, for those this
    Wikidata collection holds."""
    from app.plugins.wikidata import ids
    uids = {}
    for q in qids:
        try:
            uids[f"{wikidata.plugin}:{ids.native_id_of(q)}"] = q
        except ValueError:
            continue
    con = _ro(wikidata)
    try:
        rows = _rows(con, sorted(uids))
    finally:
        con.close()
    out = {}
    for uid, r in rows.items():
        obj = _entity_json(wikidata, r)
        if obj is not None:
            out[uids[uid]] = obj
    return out


def links_of(wikidata: Any, qids: Iterable[str]) -> dict[str, list[str]]:
    return {q: item_links(obj) for q, obj in entities(wikidata, qids).items()}


class SearchWithheld(RuntimeError):
    """measuring.md §13: a search that withheld a leg or a reranker is never recorded."""


def withheld(result: dict, participants: list, asked: list[str] | None = None) -> str | None:
    """Why this search may not be recorded (measuring.md §13), or None. A
    pair one of whose collections is not searched at all — not resolved
    (quarantined, hidden), or with no list in the answer — is refused too:
    an absent collection is a withheld one (2026-12-13, met-described in
    quarantine gave met rows with The Met's list alone, exit 0)."""
    from app.engines import collections as collections_mod
    searched = set((result.get("lists") or {}))
    missing = sorted((set(asked or ()) | {c.name for c in participants}) - searched)
    if missing:
        return f"not searched: {missing}"
    if result.get("legs_withheld"):
        return f"legs withheld: {result['legs_withheld']}"
    has = {c.name for c in participants if collections_mod.reranker_for(c) is not None}
    bad = [w for w in result.get("rerank_withheld") or [] if w.get("collection") in has]
    return f"rerank withheld: {bad}" if bad else None


def capture(queries: list[dict], out: Path, pairs: dict[str, list[str]], *, k: int,
            pilot: int | None) -> int:
    from app.ask import query_service, retrieval
    done = {(r["pair"], r["query"]) for r in read_jsonl(out)}
    taken: dict[tuple[str, str], int] = defaultdict(int)
    for n, q in enumerate(queries, 1):
        if q["pair"] not in pairs:
            continue
        taken[(q["pair"], q["kind"])] += 1
        if pilot is not None and taken[(q["pair"], q["kind"])] > pilot:
            continue
        if (q["pair"], q["query"]) in done:
            continue
        participants = query_service.resolve_collections(pairs[q["pair"]])
        result = retrieval.federated_search(participants, q["query"], k=k, keep_lists=True)
        why = withheld(result, participants, pairs[q["pair"]])
        if why:
            print(f"[{n}] {q['query']!r}: {why}; nothing written, stop (measuring.md §13)", file=sys.stderr)
            return 3
        by_name = {c.name: c for c in participants}
        lists: dict[str, dict] = {}
        for name, li in result.get("lists", {}).items():
            c = by_name[name]
            hits = li["hits"][:LIST_KEEP]
            uids = [retrieval.record_of(h) for h in hits]
            info = infos(c, sorted(set(uids)))
            role = role_of(c)
            lists[name] = {"role": role, "accuracy": accuracy_of(c),
                           "reranked": li["reranked"], "rerank_model": li["rerank_model"],
                           "hits": [{"uid": u, "chunk_id": h.get("chunk_id"), "rank": i,
                                     "leg_ranks": h.get("leg_ranks") or {},
                                     "rerank_score": h.get("rerank_score"),
                                     "entity": entity_of(role, u, info.get(u))}
                                    for i, (u, h) in enumerate(zip(uids, hits), 1)]}
        entity_by = {(name, h["uid"]): h["entity"] for name, li in lists.items() for h in li["hits"]}
        final = []
        for h in result.get("hits") or []:
            name, uid = h.get("source_collection"), retrieval.record_of(h)
            e = entity_by.get((name, uid))
            if e is None:
                c = by_name[name]
                e = entity_of(role_of(c), uid, infos(c, [uid]).get(uid))
            final.append({"collection": name, "uid": uid, "entity": e})
        row = {**q, "lists": lists, "final": final, "merged_by": result.get("merged_by"),
               "total_ms": (result.get("timings") or {}).get("total")}
        if q["pair"] == "wiki":
            wd = [by_name[n] for n, li in lists.items() if li["role"] == "wikidata"]
            if wd:
                pool = {h["entity"] for li in lists.values() for h in li["hits"]}
                row["links"] = links_of(wd[0], sorted(e for e in pool if e.startswith("Q")))
        append_jsonl(out, row)
        print(f"[{n}/{len(queries)}] {q['pair']}/{q['kind']}: {sum(len(li['hits']) for li in lists.values())} "
              f"records, {row['total_ms']} ms", file=sys.stderr)
    return 0


def draw(pair: str, names: list[str], out: Path, n: int, seed: str) -> None:
    """N targets by seed, with what a query writer needs. Read-only."""
    from app.engines import collections as collections_mod
    cs = [collections_mod.by_name(x) for x in names]
    if any(c is None for c in cs):
        raise SystemExit(f"not held here: {[x for x, c in zip(names, cs) if c is None]}")
    by_role = {role_of(c): c for c in cs}
    rnd = random.Random(seed)
    if pair != "wiki":                     # a source and her step-sister
        her, met = by_role.get("step"), next((c for c in cs if role_of(c) != "step"), None)
        if her is None or met is None:
            raise SystemExit(f"{pair} needs a step-sister and her source")
        con = _ro(her)
        try:
            rows = con.execute("SELECT uid, path FROM documents WHERE error IS NULL ORDER BY uid").fetchall()
        finally:
            con.close()
        picked: dict[str, dict] = {}
        for r in rnd.sample(rows, len(rows)):
            got = _reading(r["path"])
            src = (got.get("source") or {}).get("uid")
            if not src or got.get("unread") or not (got.get("text") or "").strip() or src in picked:
                continue
            picked[src] = {"description": got["text"]}
            if len(picked) >= n:
                break
        mcon = _ro(met)
        try:
            meta = _rows(mcon, sorted(picked))
        finally:
            mcon.close()
        for src, d in picked.items():
            m = meta.get(src)
            append_jsonl(out, {"pair": pair, "target": src, "title": m["title"] if m else None,
                               "authors": m["authors"] if m else None, "subjects": m["subjects"] if m else None,
                               "description": d["description"]})
        return
    wp, wd = by_role.get("wikipedia"), by_role.get("wikidata")
    if wp is None or wd is None:
        raise SystemExit("wiki needs a wikipedia and a wikidata collection")
    con = _ro(wp)
    try:
        hi = con.execute("SELECT max(rowid) FROM documents").fetchone()[0] or 0
        found = 0
        tries = 0
        while found < n and tries < n * 200:
            tries += 1
            r = con.execute("SELECT uid, native_id, path, title, lang, size FROM documents WHERE rowid = ? "
                            "AND error IS NULL AND lang = 'en'", (rnd.randint(1, hi),)).fetchone()
            if r is None or (r["size"] or 0) < 8000:
                continue
            from app.plugins.wikipedia import source as wps
            try:
                q = wps.item_of(r["path"], int(r["native_id"]))
            except Exception:   # noqa: BLE001
                q = None
            obj = entities(wd, [q]).get(q) if q else None
            if obj is None:
                continue
            labels = _labels(wd, item_links(obj)[:40])
            append_jsonl(out, {"pair": pair, "target": q, "article": r["title"], "article_uid": r["uid"],
                               "description": ((obj.get("descriptions") or {}).get("en") or {}).get("value"),
                               "statements": _statements(obj, labels)})
            found += 1
    finally:
        con.close()


def _labels(wd: Any, qids: list[str]) -> dict[str, str]:
    """QID -> its Wikidata record's title, as this node's manifest holds it."""
    from app.plugins.wikidata import ids
    con = _ro(wd)
    try:
        rows = _rows(con, [f"{wd.plugin}:{ids.native_id_of(q)}" for q in qids if ids.is_entity_id(q)])
    finally:
        con.close()
    return {ids.entity_id_of(r["native_id"]): r["title"] for r in rows.values()}


def _statements(obj: dict, labels: dict[str, str]) -> list[list[str]]:
    out = []
    for prop, sts in sorted((obj.get("claims") or {}).items()):
        for st in sts or ():
            dv = (((st or {}).get("mainsnak") or {}).get("datavalue") or {}).get("value")
            if isinstance(dv, dict) and dv.get("id") in labels:
                out.append([prop, dv["id"], labels[dv["id"]]])
    return out


# ---------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draw")
    d.add_argument("pair", choices=PAIRS)
    d.add_argument("out")
    d.add_argument("-n", type=int, default=20)
    d.add_argument("--seed", default="kin-1")
    d.add_argument("--collections")
    c = sub.add_parser("capture")
    c.add_argument("queries")
    c.add_argument("out")
    c.add_argument("--pairs", default="met,wiki")
    c.add_argument("--met")
    c.add_argument("--louvre")
    c.add_argument("--wiki")
    c.add_argument("--k", type=int, default=20)
    c.add_argument("--pilot", type=int)
    s = sub.add_parser("score")
    s.add_argument("capture")
    s.add_argument("--accuracy", action="append", default=[], metavar="NAME=FRACTION",
                   help="a collection's accuracy where the capture holds none (e.g. met-described=3533/4369)")
    a = ap.parse_args(argv)
    if a.cmd == "draw":
        names = a.collections.split(",") if a.collections else list(DEFAULT_COLLECTIONS[a.pair])
        draw(a.pair, names, Path(a.out), a.n, a.seed)
        return 0
    if a.cmd == "capture":
        pairs = {p: (getattr(a, p).split(",") if getattr(a, p) else list(DEFAULT_COLLECTIONS[p]))
                 for p in a.pairs.split(",")}
        return capture(read_queries(Path(a.queries)), Path(a.out), pairs, k=a.k, pilot=a.pilot)
    from fractions import Fraction
    acc = {n: float(Fraction(v)) for n, v in (x.split("=", 1) for x in a.accuracy)}
    rows = read_jsonl(Path(a.capture))
    print(table(summarise(rows, acc)))
    print()
    print(compare_table(compare_accuracy(rows, acc)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
