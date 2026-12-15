"""MEASUREMENT (not product code): Nemotron-3.5-Embed-1B's image encoder on
OUR text model — the "transplant" — against 3.5 whole (operator, 2026-12-13:
"Can we add the images to our embedder? A sort of transplant? Or use the 3.5
with our weights?", then "A. Measure").

In llama.cpp an image encoder is a file of its own (`--mmproj`) beside the
text model. 3.5's text tower is the live Nemotron-3-Embed-1B's but for its
token table, scaled by ~0.9925 (docs/notes/nemotron-embed.md). So:
  A = 3.5's text GGUF + 3.5's mmproj   (NVIDIA's model, as converted)
  B = the LIVE text GGUF + 3.5's mmproj (the transplant: text vectors are the
      live ones by construction; only the text tokens AROUND an image carry
      the unscaled table)
Two llama-servers (`--embeddings --pooling mean`, the same flags and env,
the vendor's reproducibility mode: invariant 12), each spoken to directly:
LocalAI's embedding path takes text only.

Each manifest row is an illustration and its caption (taken from the book,
the corpus's own text). For every row, on A and on B, in two shuffled passes:
  image          "passage: " + the image
  image+caption  "passage: " + the image + " " + the caption
  caption        "passage: " + the caption           (text only: the baseline
                 A-vs-B gap of the text tower, nemotron-embed.md)
  query          "query: " + the caption              (searches the images)
The same form for A and B: this compares the two models, it is not parity
with NVIDIA's code (a separate check).

Reported: per input kind the cosine between A's and B's vector (min, median,
max); whether each model gave back its own bytes in both passes; each
caption-query's own image among all the images (R@1, R@5, MRR) under A and B,
and how many queries have the same first image under both; the prompt tokens
of an image where the server says them.

    python -m tools.measure.embed_image_transplant --a http://127.0.0.1:8091 \\
        --b http://127.0.0.1:8092 --manifest images.jsonl [--passes 2] [--out out.json]

Manifest: JSON lines {"id": ..., "image": PATH, "caption": TEXT, "lang": ...}.
Plain HTTP, no GPU import (invariant 7). Exit 0 when measured (whatever the
numbers), 2 when NOT MEASURED.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import mimetypes
import random
import statistics
import struct
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

KINDS = ("image", "image+caption", "caption", "query")
PASSAGE, QUERY = "passage: ", "query: "

#: (server, content) -> (vector, prompt tokens or None)
Post = Callable[[str, list[dict[str, Any]]], tuple[list[float], int | None]]


def content_for(kind: str, row: dict[str, Any], image_url: str) -> list[dict[str, Any]]:
    image = {"type": "image_url", "image_url": {"url": image_url}}
    if kind == "image":
        return [{"type": "text", "text": PASSAGE}, image]
    if kind == "image+caption":
        return [{"type": "text", "text": PASSAGE}, image, {"type": "text", "text": " " + row["caption"]}]
    if kind == "caption":
        return [{"type": "text", "text": PASSAGE + row["caption"]}]
    if kind == "query":
        return [{"type": "text", "text": QUERY + row["caption"]}]
    raise ValueError(kind)


def data_url(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def http_post(server: str, content: list[dict[str, Any]], timeout: float = 600.0) -> tuple[list[float], int | None]:
    """llama-server's /embeddings with one multimodal input (a bare top-level
    `content` is refused: the input list carries it)."""
    import urllib.request
    body = json.dumps({"input": [{"content": content}], "encoding_format": "base64"}).encode()
    req = urllib.request.Request(server.rstrip("/") + "/embeddings", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        doc = json.loads(r.read())
    return parse(doc)


def parse(doc: Any) -> tuple[list[float], int | None]:
    item = doc[0] if isinstance(doc, list) else doc["data"][0]
    e = item["embedding"]
    if isinstance(e, list) and e and isinstance(e[0], list):      # per-token shape: pooled is the one row
        e = e[0]
    if isinstance(e, str):
        raw = base64.b64decode(e)
        e = list(struct.unpack(f"<{len(raw) // 4}f", raw))
    tokens = (doc.get("usage") or {}).get("prompt_tokens") if isinstance(doc, dict) else None
    return [float(x) for x in e], tokens


def unit(v: Sequence[float]) -> list[float]:
    n = math.sqrt(math.fsum(x * x for x in v))
    if not n or not all(math.isfinite(x) for x in v):
        raise ValueError("a vector that is zero or not finite")
    return [x / n for x in v]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b))


def spread(values: list[float]) -> dict[str, float]:
    return {"min": min(values), "median": statistics.median(values), "max": max(values)}


def embed_all(server: str, rows: list[dict[str, Any]], urls: list[str], *, post: Post,
              passes: int = 2, seed: int = 0) -> dict[str, Any]:
    """{vectors: {kind: [vector]}, differ: {kind: [row]}, tokens: {kind: [n]}}:
    every (row, kind) alone, in `passes` shuffled orders."""
    jobs = [(i, k) for i in range(len(rows)) for k in KINDS]
    seen: dict[tuple[int, str], list[list[float]]] = {j: [] for j in jobs}
    tokens: dict[tuple[int, str], int | None] = {}
    for p in range(passes):
        order = list(jobs)
        random.Random(seed + p).shuffle(order)
        for i, k in order:
            v, n = post(server, content_for(k, rows[i], urls[i]))
            seen[(i, k)].append(v)
            tokens.setdefault((i, k), n)
    return {"vectors": {k: [seen[(i, k)][0] for i in range(len(rows))] for k in KINDS},
            "differ": {k: [i for i in range(len(rows)) if any(v != seen[(i, k)][0] for v in seen[(i, k)])]
                       for k in KINDS},
            "tokens": {k: [tokens[(i, k)] for i in range(len(rows))] for k in KINDS}}


def retrieval(queries: list[list[float]], images: list[list[float]]) -> dict[str, Any]:
    """Each query's own image (the same index) among all: R@1, R@5, MRR, and
    each query's first image."""
    ranks, first = [], []
    for i, q in enumerate(queries):
        order = sorted(range(len(images)), key=lambda j: (-dot(q, images[j]), j))
        ranks.append(order.index(i) + 1)
        first.append(order[0])
    n = len(ranks)
    return {"r@1": sum(r == 1 for r in ranks) / n, "r@5": sum(r <= 5 for r in ranks) / n,
            "mrr": sum(1 / r for r in ranks) / n, "first": first}


def measure(rows: list[dict[str, Any]], urls: list[str], *, a: str, b: str, post: Post,
            passes: int = 2) -> dict[str, Any]:
    got = {name: embed_all(server, rows, urls, post=post, passes=passes) for name, server in (("a", a), ("b", b))}
    u = {name: {k: [unit(v) for v in g["vectors"][k]] for k in KINDS} for name, g in got.items()}
    out: dict[str, Any] = {"a": a, "b": b, "n": len(rows),
                           "langs": sorted({r.get("lang") or "" for r in rows})}
    out["cos"] = {k: [dot(x, y) for x, y in zip(u["a"][k], u["b"][k])] for k in KINDS}
    out["differ"] = {name: g["differ"] for name, g in got.items()}
    out["image_tokens"] = [t for t in got["a"]["tokens"]["image"] if t is not None]
    ra = retrieval(u["a"]["query"], u["a"]["image"])
    rb = retrieval(u["b"]["query"], u["b"]["image"])
    out["retrieval"] = {"a": {k: v for k, v in ra.items() if k != "first"},
                        "b": {k: v for k, v in rb.items() if k != "first"},
                        "same_first": sum(x == y for x, y in zip(ra["first"], rb["first"]))}
    return out


def report(out: dict[str, Any]) -> str:
    lines = [f"A = {out['a']} (3.5 whole), B = {out['b']} (live text + 3.5 image encoder), "
             f"{out['n']} images, languages {', '.join(out['langs'])}"]
    for k in KINDS:
        s = spread(out["cos"][k])
        lines.append(f"cosine A vs B, {k}: min {s['min']:.7f} median {s['median']:.7f} max {s['max']:.7f}")
    for name in ("a", "b"):
        d = {k: v for k, v in out["differ"][name].items() if v}
        lines.append(f"{name.upper()}: " + ("own bytes in both passes" if not d else f"NOT REPRODUCIBLE: {d}"))
    r = out["retrieval"]
    for name in ("a", "b"):
        x = r[name]
        lines.append(f"caption -> own image, {name.upper()}: R@1 {x['r@1']:.3f} R@5 {x['r@5']:.3f} "
                     f"MRR {x['mrr']:.3f}")
    lines.append(f"same first image under A and B: {r['same_first']} of {out['n']}")
    if out["image_tokens"]:
        s = spread([float(t) for t in out["image_tokens"]])
        lines.append(f"prompt tokens of an image input: min {s['min']:.0f} median {s['median']:.0f} "
                     f"max {s['max']:.0f}")
    return "\n".join(lines)


def load_manifest(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    missing = [r.get("id") for r in rows if not r.get("caption") or not r.get("image")]
    if missing:
        raise ValueError(f"rows without an image or a caption: {missing}")
    return rows, [data_url((path.parent / r["image"]) if not Path(r["image"]).is_absolute()
                           else Path(r["image"])) for r in rows]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tools.measure.embed_image_transplant")
    p.add_argument("--a", required=True, help="llama-server: 3.5's text GGUF + its mmproj")
    p.add_argument("--b", required=True, help="llama-server: the live text GGUF + 3.5's mmproj")
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--passes", type=int, default=2)
    p.add_argument("--out", type=Path)
    args = p.parse_args(argv)
    try:
        rows, urls = load_manifest(args.manifest)
        out = measure(rows, urls, a=args.a, b=args.b, post=http_post, passes=args.passes)
    except Exception as e:                       # noqa: BLE001 — said, and not measured
        print(f"NOT MEASURED: {type(e).__name__}: {e}")
        return 2
    print(report(out))
    if args.out:
        args.out.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
