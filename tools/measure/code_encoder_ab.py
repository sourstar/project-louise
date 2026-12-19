"""MEASUREMENT (not product code): which encoder for a `git` collection's space
— Qwen3-Embedding-4B (the node's, gutenberg's) or Nemotron (the legal
collections') — on a JUDGED set of questions about Louise itself
(docs/notes/code-collections.md, stage c; operator 2026-11-29: "I agree with
all the points").

THE SET is tools/measure/code_questions/louise.jsonl: 40 questions in plain
words (how something works, an interface, how to configure something), each
with the records that answer it, `[path, qualname]` (`""` for a file's own
record). A question is answered when ANY of its records ranks; the measure is
MRR@10 over documents (a record's score is its best chunk's), with recall@1
and @10, by kind of question, and a two-sided paired randomization test on
the per-question reciprocal ranks (Smucker, Allan & Carterette 2007; the same
test as tools/measure/fusion_calibration.py). The verdict: MRR@10 first; the
smaller, faster encoder unless the other is better with p < 0.05.

  chunks OUT --corpus ROOT [--commit C] [--ctx 512]
         the tree's records (the git plugin's own discover and parse) cut
         by the collection's `fixed` layer for `ctx` (the deposit's rule,
         06 §6.8), written to OUT/chunks.jsonl; every judged record is
         resolved to its uid and REFUSED if the tree does not hold it
  embed  OUT --encoder NAME --recipe-from COLLECTION
         chunks (document side) and questions (query side) through the
         PRODUCTION client (`embeddings.embed_calibration`) with that
         collection's recipe — its model, prefixes and cut — leased while it
         runs; OUT/vec-NAME.npy, OUT/qvec-NAME.npy, OUT/time-NAME.json
  score  OUT  the table and the verdict, for every encoder embedded

The node runs `embed` (its encoders); `chunks` and `score` run anywhere.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.measure import jsonl  # noqa: E402

QUESTIONS = Path(__file__).parent / "code_questions" / "louise.jsonl"
TOP = 10
PERMUTATIONS = 10000
BLOCK = 256


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    out = [json.loads(line) for line in jsonl.lines(Path(path).read_text(encoding="utf-8"))]
    ids = [q["id"] for q in out]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"{path}: question ids repeat")
    for q in out:
        if not q.get("question") or not q.get("relevant"):
            raise SystemExit(f"{path}: question {q.get('id')} has no text or no relevant record")
    return out


def qrels(questions: list[dict], held: set[str]) -> dict[int, list[str]]:
    """Each question's relevant uids, refused where the tree lacks one."""
    from app.plugins.git import tree
    out: dict[int, list[str]] = {}
    missing = []
    for q in questions:
        uids = [tree.uid(p, n) for p, n in q["relevant"]]
        missing += [(q["id"], p, n) for (p, n), u in zip(q["relevant"], uids) if u not in held]
        out[q["id"]] = uids
    if missing:
        raise SystemExit("the tree does not hold these judged records: "
                         + "; ".join(f"q{i} {p}#{n}" for i, p, n in missing))
    return out


# --------------------------------------------------------------------------
# chunks

def chunks(out: Path, corpus: Path, commit: str | None, ctx: int,
           questions: Path = QUESTIONS) -> dict:
    from app.format import layers
    from app.plugins.base import DiscoverState
    from app.plugins.deposit.source import fixed_layer
    from app.plugins.git import SOURCE
    spec = fixed_layer(ctx)                # 09 §9.3's {chunker: {id, version, params}, rule}
    layer = layers.Layer(chunker=spec["chunker"]["id"], version=spec["chunker"]["version"],
                         rule=spec["rule"], params=dict(spec["chunker"]["params"]))
    cut = layers._chunker_of(layer)
    out.mkdir(parents=True, exist_ok=True)
    held: set[str] = set()
    n = 0
    with open(out / "chunks.jsonl", "w", encoding="utf-8") as fh:
        for ref in SOURCE.discover(DiscoverState(corpus_root=corpus, snapshot=commit)):
            doc = SOURCE.parse(SOURCE.fetch(ref))
            held.add(doc.uid)
            for c in cut(doc.uid, int(ref.native_id), doc.sections, title=doc.title):
                fh.write(json.dumps({"uid": doc.uid, "id": c["id"], "text": c["text"]},
                                    ensure_ascii=False) + "\n")
                n += 1
    rels = qrels(load_questions(questions), held)
    (out / "qrels.json").write_text(json.dumps({str(k): v for k, v in rels.items()}, indent=1))
    (out / "layer.json").write_text(json.dumps(fixed_layer(ctx)))
    return {"records": len(held), "chunks": n, "questions": len(rels)}


# --------------------------------------------------------------------------
# embed (the node)

def _recipe(collection: str):
    from app.engines import collections as collections_mod
    c = collections_mod.by_name(collection)
    if c is None:
        raise SystemExit(f"no collection {collection!r} here: its recipe embeds this encoder")
    return collections_mod.recipe_for(c)


def embed(out: Path, encoder: str, recipe_from: str, *, encode=None) -> dict:
    import contextlib

    import numpy as np
    texts = [json.loads(line)["text"] for line in jsonl.lines((out / "chunks.jsonl").read_text("utf-8"))]
    questions = [q["question"] for q in load_questions()]
    lease = contextlib.nullcontext()
    if encode is None:
        from app.engines import embeddings, encoder_use
        recipe = _recipe(recipe_from)
        lease = encoder_use.held(recipe, holder=encoder_use.holder(f"code_encoder_ab {encoder}"))
        encode = lambda batch, query: embeddings.embed_calibration(   # noqa: E731
            recipe, batch, query=query, asked=False)
    t0 = time.monotonic()
    with lease:
        docs = []
        for i in range(0, len(texts), BLOCK):
            docs.extend(encode(texts[i:i + BLOCK], False))
        t_docs = time.monotonic() - t0
        qv = encode(questions, True)
    np.save(out / f"vec-{encoder}.npy", np.asarray(docs, dtype=np.float32))
    np.save(out / f"qvec-{encoder}.npy", np.asarray(qv, dtype=np.float32))
    timing = {"chunks": len(texts), "seconds": round(t_docs, 2),
              "chunks_per_s": round(len(texts) / t_docs, 2) if t_docs else None,
              "recipe_from": recipe_from}
    (out / f"time-{encoder}.json").write_text(json.dumps(timing))
    return timing


# --------------------------------------------------------------------------
# score

def ranks(doc_vecs, uids: list[str], q_vecs) -> list[list[str]]:
    """Each question's documents, best first: a document scores its best
    chunk's cosine (the vectors are unit-normalised by the client)."""
    import numpy as np
    sims = np.asarray(q_vecs) @ np.asarray(doc_vecs).T
    order_uids = sorted(set(uids))
    col = {u: i for i, u in enumerate(order_uids)}
    idx = np.array([col[u] for u in uids])
    out = []
    for row in sims:
        best = np.full(len(order_uids), -np.inf)
        np.maximum.at(best, idx, row)
        top = np.argsort(-best, kind="stable")[:max(TOP, 100)]
        out.append([order_uids[i] for i in top])
    return out


def rr(ranked: list[str], relevant: set[str], depth: int = TOP) -> float:
    for i, u in enumerate(ranked[:depth], 1):
        if u in relevant:
            return 1.0 / i
    return 0.0


def randomization(d: list[float], n: int = PERMUTATIONS, seed: int = 0) -> float:
    from tools.measure.fusion_calibration import randomization as _r
    return _r(d, n=n, seed=seed)


def score(out: Path) -> dict:
    import numpy as np
    uids = [json.loads(line)["uid"] for line in jsonl.lines((out / "chunks.jsonl").read_text("utf-8"))]
    rels = {int(k): set(v) for k, v in json.loads((out / "qrels.json").read_text()).items()}
    qs = load_questions()
    encoders = sorted(p.name[len("qvec-"):-len(".npy")] for p in out.glob("qvec-*.npy"))
    per: dict[str, dict] = {}
    for enc in encoders:
        ranked = ranks(np.load(out / f"vec-{enc}.npy"), uids, np.load(out / f"qvec-{enc}.npy"))
        rrs = [rr(r, rels[q["id"]]) for r, q in zip(ranked, qs)]
        by_kind: dict[str, list[float]] = {}
        for q, x in zip(qs, rrs):
            by_kind.setdefault(q["kind"], []).append(x)
        per[enc] = {
            "mrr@10": round(sum(rrs) / len(rrs), 4),
            "recall@1": round(sum(1 for r, q in zip(ranked, qs) if rr(r, rels[q["id"]], 1)) / len(qs), 4),
            "recall@10": round(sum(1 for x in rrs if x > 0) / len(qs), 4),
            "by_kind": {k: round(sum(v) / len(v), 4) for k, v in sorted(by_kind.items())},
            "rr": rrs,
        }
        t = out / f"time-{enc}.json"
        if t.exists():
            per[enc]["time"] = json.loads(t.read_text())
    pairs = {}
    for i, a in enumerate(encoders):
        for b in encoders[i + 1:]:
            d = [x - y for x, y in zip(per[a]["rr"], per[b]["rr"])]
            pairs[f"{a} - {b}"] = {"mean": round(sum(d) / len(d), 4), "p": round(randomization(d), 4)}
    return {"questions": len(qs), "encoders": {k: {kk: vv for kk, vv in v.items() if kk != "rr"}
                                               for k, v in per.items()}, "pairs": pairs}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chunks")
    c.add_argument("out", type=Path)
    c.add_argument("--corpus", type=Path, required=True)
    c.add_argument("--commit")
    c.add_argument("--ctx", type=int, default=512)
    e = sub.add_parser("embed")
    e.add_argument("out", type=Path)
    e.add_argument("--encoder", required=True)
    e.add_argument("--recipe-from", required=True)
    s = sub.add_parser("score")
    s.add_argument("out", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "chunks":
        got = chunks(a.out, a.corpus, a.commit, a.ctx)
    elif a.cmd == "embed":
        got = embed(a.out, a.encoder, a.recipe_from)
    else:
        got = score(a.out)
    print(json.dumps(got, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
