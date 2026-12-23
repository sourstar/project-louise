"""The very same feed, alone: a recorded production feed replayed with nothing
else on the machine, and the two compared (operator, 2026-12-21: "the only
comparison that makes sense is … 1. Run the real embedding, recording what
has been processed 2. Run the stand alone embedding of the very same feed";
docs/notes/measuring.md §15).

    louise dev feed-record eurlex5-nemo-1024 --minutes 30     # 1. on the live node
    louise node pause                                          # nothing else on the card
    python -m tools.measure.feed_replay FEED.jsonl             # 2. through the same door
    python -m tools.measure.feed_replay FEED.jsonl --raw http://engine:8080 --model M

WHAT IS COMPARED. The production rate is the feed's stated tokens over the
span from its first send to its last answer, as the worker lived it. The
replay sends the same requests, in the same order, with the same number of
lanes (the threads that sent them; `--lanes` to change it), and is timed the
same way. Through the same door (the recorded URL: VeGa's wrapper, its
tagged bodies byte for byte) the difference is what the production path
adds around the requests: the time between a lane's answer and its next
send, printed per lane, and what else held the card. `--raw` sends the
untagged texts straight to an engine (the OpenAI embeddings API), so a
second replay splits the wrapper's share from the app's.

TWO PROCESSES OF ONE ENGINE (2026-12-23, the operator's sweep item 3).
`--model A --model B` sends lane k's requests to model id k mod 2: two
LocalAI model ids on the same weights and YAML are two backend processes on
the card. Through the recorded door, each request is the RECORDED body, its
tagged inputs byte for byte, with only `model` replaced: a vega- model
refuses an untagged input (München's first try, 2026-12-23: every request
answered 500 under `--raw`). With `--raw`, the plain texts go to the ids,
for an engine that takes them. The report then gives each id's requests
and seconds in the engine (`per_model`). The lanes are the same as one id
alone, so the only difference is how many processes take the requests.

WHAT IT REFUSES. A feed with holes (lines the recorder dropped: its last
line says how many) unless `--allow-holes`, since the replay would not be
the same feed. A feed whose answers stated no tokens is compared in texts
and characters, and says so. It never writes anything but its report
(`--json`).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

#: the recorder's last line (app/engines/feed_record.py)
END = "end"


def read(path: Path) -> tuple[list[dict], dict | None]:
    lines: list[dict] = []
    end = None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            if not raw.strip():
                continue
            d = json.loads(raw)
            if END in d:
                end = d
            else:
                lines.append(d)
    lines.sort(key=lambda d: d["sent"])
    return lines, end


def _tokens(lines: list[dict]) -> int | None:
    if not lines or any(d.get("tokens") is None for d in lines):
        return None
    return sum(int(d["tokens"]) for d in lines)


def production(lines: list[dict]) -> dict[str, Any]:
    """The feed as the worker lived it: its span, rates, and per lane the
    encoder's time against the time between an answer and the next send."""
    if not lines:
        return {"requests": 0}
    first = min(d["sent"] for d in lines)
    last = max(d["sent"] + d["took"] for d in lines)
    span = last - first
    by_lane: dict[str, list[dict]] = defaultdict(list)
    for d in lines:
        by_lane[d["lane"]].append(d)
    lanes = {}
    for lane, ds in sorted(by_lane.items()):
        ds.sort(key=lambda d: d["sent"])
        gaps = [b["sent"] - (a["sent"] + a["took"]) for a, b in zip(ds, ds[1:])]
        lanes[lane] = {"requests": len(ds), "in_encoder_s": round(sum(d["took"] for d in ds), 3),
                       "between_s": round(sum(g for g in gaps if g > 0), 3),
                       "between_median_ms": round(1000 * statistics.median(gaps), 2) if gaps else None}
    return {**_rates(lines, span), "lanes": len(by_lane), "per_lane": lanes,
            "encoder_busy_share": round(sum(d["took"] for d in lines) / span / max(1, len(by_lane)), 4)
            if span > 0 else None}


def _rates(lines: list[dict], span: float) -> dict[str, Any]:
    tokens = _tokens(lines)
    texts = sum(int(d["texts"]) for d in lines)
    chars = sum(len(t) for d in lines for t in d.get("plain") or [])
    out = {"requests": len(lines), "texts": texts, "characters": chars, "span_s": round(span, 3),
           "tokens": tokens}
    if span > 0:
        out["texts_per_s"] = round(texts / span, 2)
        out["characters_per_s"] = round(chars / span, 1)
        out["tokens_per_s"] = round(tokens / span, 1) if tokens is not None else None
    return out


def _request_of(d: dict, raw: str | None, model: str | None) -> tuple[str, dict]:
    if raw is None:
        # the recorded body; `model` alone replaced where an id is named
        return d["url"], (d["body"] if not model else {**d["body"], "model": model})
    body: dict[str, Any] = {"input": d["plain"], "encoding_format": "base64"}
    if model or d["body"].get("model"):
        body["model"] = model or d["body"]["model"]
    return raw.rstrip("/") + "/v1/embeddings", body


def replay(lines: list[dict], *, lanes: int, raw: str | None = None, model: str | None = None,
           post=None, timeout: float = 600.0, models: list[str] | None = None) -> dict[str, Any]:
    """The same requests in the same order on `lanes` threads, each taking the
    next as soon as it is free; timed from the first send to the last answer.
    `post(url, json)` -> (status, answer dict) is the transport (httpx by
    default). `models`: lane k sends to models[k % len] (through the
    recorded door, the recorded body with only `model` replaced)."""
    ids = list(models) if models else [model]
    if post is None:
        import httpx
        client = httpx.Client(timeout=timeout)

        def post(url, body):   # noqa: F811
            r = client.post(url, json=body)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, {}
    todo = list(lines)
    lock = threading.Lock()
    done: list[dict] = []
    failed: list[tuple[int, int]] = []

    def lane(k: int) -> None:
        mine = ids[k % len(ids)]
        while True:
            with lock:
                if not todo:
                    return
                i = len(lines) - len(todo)
                d = todo.pop(0)
            url, body = _request_of(d, raw, mine)
            sent = time.time()
            began = time.monotonic()
            status, answer = post(url, body)
            took = time.monotonic() - began
            usage = answer.get("usage") if isinstance(answer, dict) else None
            stated = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            row = {**d, "sent": sent, "took": took, "status": status,
                   "tokens": stated if isinstance(stated, int) and stated > 0 else None,
                   "lane": threading.current_thread().name, "to_model": mine}
            with lock:
                done.append(row)
                if status >= 400:
                    failed.append((i, status))

    threads = [threading.Thread(target=lane, args=(k,), name=f"replay-{k}") for k in range(max(1, lanes))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    first = min(d["sent"] for d in done)
    last = max(d["sent"] + d["took"] for d in done)
    out = _rates(done, last - first)
    out["lanes"] = max(1, lanes)
    out["failed"] = len(failed)
    if failed:
        out["failed_first"] = failed[:5]
    out["to"] = "engine (raw)" if raw else "the recorded door"
    if len(ids) > 1:
        out["per_model"] = {m: {"requests": sum(1 for d in done if d["to_model"] == m),
                                "in_engine_s": round(sum(d["took"] for d in done if d["to_model"] == m), 3)}
                            for m in ids}
    return out


def compare(prod: dict, rep: dict) -> dict[str, Any]:
    unit = "tokens_per_s" if prod.get("tokens_per_s") and rep.get("tokens_per_s") else "characters_per_s"
    p, r = prod.get(unit), rep.get(unit)
    return {"unit": unit, "production": p, "replay": r,
            "production_share_of_replay": round(p / r, 4) if p and r else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("feed", type=Path)
    ap.add_argument("--lanes", type=int, default=None, help="default: the feed's own number of lanes")
    ap.add_argument("--raw", default=None, help="an engine's base URL: the untagged texts sent straight to it")
    ap.add_argument("--model", action="append", default=None,
                    help="the model id (default the recorded one); twice: lanes alternate between the two "
                         "ids, the recorded body with only `model` replaced (with --raw: the plain texts)")
    ap.add_argument("--allow-holes", action="store_true", dest="allow_holes")
    ap.add_argument("--json", type=Path, default=None, help="the report written here too")
    a = ap.parse_args(argv)
    lines, end = read(a.feed)
    if not lines:
        print(f"{a.feed}: no requests recorded", file=sys.stderr)
        return 2
    if end is None:
        print(f"{a.feed}: no end line (the worker stopped before the recording ended): "
              f"its holes are unknown", file=sys.stderr)
    elif end.get("dropped") and not a.allow_holes:
        print(f"{a.feed}: the recorder dropped {end['dropped']} request(s): not the same feed "
              f"(--allow-holes to replay it anyway)", file=sys.stderr)
        return 2
    prod = production(lines)
    many = a.model if a.model and len(a.model) > 1 else None
    rep = replay(lines, lanes=a.lanes or prod["lanes"], raw=a.raw,
                 model=a.model[0] if a.model and not many else None, models=many)
    report = {"feed": str(a.feed), "end": end, "production": prod, "replay": rep, "compared": compare(prod, rep)}
    text = json.dumps(report, indent=2)
    print(text)
    if a.json:
        a.json.write_text(text + "\n", encoding="utf-8")
    return 0 if not rep["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
