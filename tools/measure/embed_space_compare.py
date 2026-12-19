"""MEASUREMENT (not product code): do two encoders put the same text at the same
place? Nemotron-3-Embed-1B against Nemotron-3.5-Embed-1B's text tower, on the
card, through LocalAI (operator, 2026-12-13: "Beyond the vision part, is the
text embedding space equivalent?", then "Measure in the card").

The two checkpoints share 145 of 146 text tensors byte for byte; 3.5's token
table is 3's scaled by ~0.9925 (docs/notes/nemotron-embed.md, "Nemotron-3.5-
Embed-1B"). On the CPU in float32 the two models' vectors of a text are at
cosine 0.99998-0.999999. This runs the same 24 texts (three passages from one
Gutenberg book in each of eight languages, and a sentence of each as its query:
tools/measure/nemotron_embed_35_texts.jsonl, with the CPU cosines beside them)
through model A and model B, each text alone and tagged as Louise tags it, in
two shuffled passes per model, and reports:

- per text, the cosine between A's and B's vector (passage and query), next to
  the CPU's;
- the query-to-passage scores: the largest gap between A's and B's queries on
  A's passages (B's queries searching an A index) and between B on B and A on A;
- the top-1 passage of each query among the 24 in the three cases (A on A, B on
  B, B's queries on A's passages), and how many full orders of the 24 are the same;
- whether each model gave back its own bytes in both passes (invariant 12).

    python -m tools.measure.embed_space_compare --url http://localai:8080 \\
        --a vega-nemotron-3-embed-1b --b <the 3.5 twin> [--out out.json]

Plain HTTP, no GPU import (invariant 7). Exit 0 when measured (whatever the
numbers), 2 when NOT MEASURED (a refusal, a model that never loaded).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.vega import client  # noqa: E402

TEXTS = Path(__file__).resolve().parent / "nemotron_embed_35_texts.jsonl"
#: the sentence-transformers prompts both checkpoints declare (and the space's
#: query and document instructions)
PROMPTS = {"query": "query: ", "passage": "passage: "}


def unit(vector: list[float] | bytes) -> list[float]:
    v = client.as_floats(vector)
    n = math.sqrt(math.fsum(x * x for x in v))
    return [x / n for x in v]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b))


def spread(values: list[float]) -> dict[str, float]:
    return {"min": min(values), "median": statistics.median(values), "max": max(values)}


def _top1(scores: list[list[float]]) -> int:
    """Queries whose own passage (the same index) scores first."""
    return sum(max(range(len(row)), key=row.__getitem__) == i for i, row in enumerate(scores))


def _order(row: list[float]) -> list[int]:
    return sorted(range(len(row)), key=lambda j: -row[j])


def compare(qa: list[list[float]], qb: list[list[float]],
            pa: list[list[float]], pb: list[list[float]]) -> dict[str, Any]:
    """The statistics of the module docstring, from unit vectors: queries and
    passages of A and of B, query i belonging to passage i."""
    aa = [[dot(q, p) for p in pa] for q in qa]
    bb = [[dot(q, p) for p in pb] for q in qb]
    ba = [[dot(q, p) for p in pa] for q in qb]
    n = len(qa)

    def same_orders(x: list[list[float]]) -> int:
        return sum(_order(x[i]) == _order(aa[i]) for i in range(n))

    return {
        "n": n,
        "cos_passages": [dot(a, b) for a, b in zip(pa, pb)],
        "cos_queries": [dot(a, b) for a, b in zip(qa, qb)],
        "score_gap_b_on_a_vs_a_max": max(abs(x - y) for r, s in zip(ba, aa) for x, y in zip(r, s)),
        "score_gap_b_vs_a_max": max(abs(x - y) for r, s in zip(bb, aa) for x, y in zip(r, s)),
        "top1": {"a_on_a": _top1(aa), "b_on_b": _top1(bb), "b_on_a": _top1(ba)},
        "same_top1_as_a": {"b_on_b": sum(_order(bb[i])[0] == _order(aa[i])[0] for i in range(n)),
                           "b_on_a": sum(_order(ba[i])[0] == _order(aa[i])[0] for i in range(n))},
        "same_full_order_as_a": {"b_on_b": same_orders(bb), "b_on_a": same_orders(ba)},
    }


def embed_all(texts: list[str], *, url: str, model: str, post: Callable[..., Any],
              passes: int = 2, seed: int = 0,
              sleep: Callable[[float], None] | None = None,
              clock: Callable[[], float] | None = None) -> dict[str, Any]:
    """{vectors: [bytes], differ: [index]}: every text alone, tagged as Louise
    tags it, in `passes` shuffled orders; `differ` lists the texts that came
    back as more than one byte string."""
    from tools.vega_repro_check import _embed
    import time
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    base = url.rstrip("/")
    seen: list[list[bytes]] = [[] for _ in texts]
    for k in range(passes):
        order = list(range(len(texts)))
        random.Random(seed + k).shuffle(order)
        for i in order:
            batch = client.tag_batch([texts[i]])
            r = _embed(post, base, model, list(batch.inputs), i, sleep=sleep, clock=clock)
            (vector,) = client.parse_response(r.content)
            if not isinstance(vector, bytes):
                raise RuntimeError(f"text {i}: the answer is numbers, not float32 bytes (base64)")
            seen[i].append(vector)
    return {"vectors": [s[0] for s in seen], "differ": [i for i, s in enumerate(seen) if len(set(s)) > 1]}


def load_rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def inputs(rows: list[dict[str, Any]]) -> list[str]:
    """The queries then the passages, each with its prompt."""
    return ([PROMPTS["query"] + r["query"] for r in rows]
            + [PROMPTS["passage"] + r["passage"] for r in rows])


def measure(rows: list[dict[str, Any]], *, url: str, a: str, b: str,
            post: Callable[..., Any], **kw: Any) -> dict[str, Any]:
    texts = inputs(rows)
    n = len(rows)
    out: dict[str, Any] = {"a": a, "b": b}
    unit_vectors = {}
    for name, model in (("a", a), ("b", b)):
        got = embed_all(texts, url=url, model=model, post=post, **kw)
        out[f"{name}_differ"] = got["differ"]
        unit_vectors[name] = [unit(v) for v in got["vectors"]]
    va, vb = unit_vectors["a"], unit_vectors["b"]
    out.update(compare(va[:n], vb[:n], va[n:], vb[n:]))
    out["cpu_cos_passages"] = [r.get("cpu_cos_passage") for r in rows]
    out["cpu_cos_queries"] = [r.get("cpu_cos_query") for r in rows]
    out["langs"] = [r["lang"] for r in rows]
    return out


def report(out: dict[str, Any]) -> str:
    lines = [f"A = {out['a']}, B = {out['b']}, {out['n']} queries and passages"]
    for kind in ("passages", "queries"):
        card, cpu = out[f"cos_{kind}"], [c for c in out[f"cpu_cos_{kind}"] if c is not None]
        s = spread(card)
        lines.append(f"cosine A vs B, {kind}: card min {s['min']:.7f} median {s['median']:.7f} "
                     f"max {s['max']:.7f}" + (f"; CPU min {min(cpu):.7f} median "
                                              f"{statistics.median(cpu):.7f}" if cpu else ""))
    lines.append(f"largest score gap: B's queries on A's passages {out['score_gap_b_on_a_vs_a_max']:.5f}, "
                 f"B on B {out['score_gap_b_vs_a_max']:.5f} (against A on A)")
    t = out["top1"]
    lines.append(f"own passage first: A on A {t['a_on_a']}, B on B {t['b_on_b']}, "
                 f"B's queries on A's passages {t['b_on_a']} (of {out['n']})")
    lines.append(f"top-1 as A's: B on B {out['same_top1_as_a']['b_on_b']}, B on A "
                 f"{out['same_top1_as_a']['b_on_a']}; full order as A's: B on B "
                 f"{out['same_full_order_as_a']['b_on_b']}, B on A {out['same_full_order_as_a']['b_on_a']}")
    for name in ("a", "b"):
        d = out[f"{name}_differ"]
        lines.append(f"{out[name]}: {'own bytes in both passes' if not d else f'NOT REPRODUCIBLE: {d}'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tools.measure.embed_space_compare")
    p.add_argument("--url", required=True, help="LocalAI's base URL")
    p.add_argument("--a", required=True, help="the first vega- model (the live one)")
    p.add_argument("--b", required=True, help="the second vega- model")
    p.add_argument("--texts", type=Path, default=TEXTS)
    p.add_argument("--passes", type=int, default=2)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    import contextlib
    from types import SimpleNamespace
    import httpx
    from app.engines import encoder_use
    rows = load_rows(args.texts)
    try:
        with contextlib.ExitStack() as stack:
            for model in (args.a, args.b):     # leased: the worker unloads unnamed vega- models
                stack.enter_context(encoder_use.held(
                    SimpleNamespace(model=model, url=args.url),
                    holder=encoder_use.holder("embed_space_compare")))
            out = measure(rows, url=args.url, a=args.a, b=args.b, post=httpx.post,
                          passes=args.passes)
    except Exception as e:                       # noqa: BLE001 — said, and not measured
        print(f"NOT MEASURED: {type(e).__name__}: {e}")
        return 2
    print(report(out))
    if args.out:
        args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
