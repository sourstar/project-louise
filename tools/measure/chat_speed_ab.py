"""Two chat arms, the same workload, timed (the operator, 2026-12-04: "Test them quickly in this way: 1. Paused node
2. Warm load 3. Same workload for each one, keep them busy for 5 min, monitor that the GPU load in both cases is
comparable. 4. Report time to first to token and overall tok/s"; docs/notes/qwen4.md, "The two arms").

    python -m tools.measure.chat_speed_ab record --out DIR [--per-lang 2] [--langs en,it,de,fr,es]
    python -m tools.measure.chat_speed_ab run    --out DIR --models A,B [--seconds 300] [--max-tokens 256]

RECORD (once, any time): Ask's own loop (`app.ask.chat.ask`, its production settings, the node's chat model and
tools) on the first questions of each of the operator's five languages (one_language_queries.tsv), every model
round's messages written to DIR/prompts.jsonl: real production shapes (measuring.md §6) - the system prompt, the
sources, the question, the tool rounds - recorded once and replayed to every arm alike.

RUN, the node PAUSED (refused otherwise): for each arm in turn, pinned for its run (`model_pins.holding`):
- the warm load: one request that pays the load, timed and left out; then one replay, left out;
- the window: the recorded prompts round robin, one request at a time (Ask's `parallel:1`), streamed, greedy
  (temperature 0, seed 0), `max_tokens` with `ignore_eos`, so every arm decodes the same number of tokens for the
  same prompts; `cache_prompt` false (as the describer's), so no prefix the round-robin prompts share is reused
  from the slot and every time to first token is its whole prompt's prefill; the window closes at the first
  request ending after `--seconds`;
- per request: the time to the first streamed token, the output tokens (the server's usage, else the pieces),
  the decode time after the first token;
- the GPU: the probe's busy samples over the window (`GET /busy`, app/gpu_busy.py), averaged per card.
REPORT (DIR/report.json and report.md): per arm, the requests, time to first token (median, p90), overall tok/s
(output tokens over the window's wall time), decode tok/s (median per request), prefill tok/s (median), the GPU's
mean busy share per card - and whether the two arms' busy shares on the busiest card are within `--busy-tol`.
Tools are not sent on replay: a streamed answer with tools offered is parsed differently by LocalAI, and the
prefill is what the tool specs would add to; the recorded messages are the rest of the prompt, unchanged.
"""
from __future__ import annotations

import argparse
import copy
import json
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

QUERIES = Path(__file__).with_name("one_language_queries.tsv")
FIVE = ("en", "it", "de", "fr", "es")
HOLDER = "chat-speed-ab"


def questions(per_lang: int, langs: Sequence[str] = FIVE, path: Path = QUERIES) -> list[tuple[str, str]]:
    """The first `per_lang` questions of each language, in the file's order: a deterministic subset."""
    out: dict[str, list[str]] = {lang: [] for lang in langs}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[1] in out and len(out[parts[1]]) < per_lang:
            out[parts[1]].append(parts[2])
    return [(lang, q) for lang in langs for q in out[lang]]


def record(out: Path, per_lang: int, langs: Sequence[str]) -> int:
    from app import llm
    from app.ask import chat
    rounds: list[dict[str, Any]] = []
    current: dict[str, str] = {}

    def model(messages: list[dict[str, Any]], tools: Any) -> Any:
        rounds.append({**current, "round": sum(1 for r in rounds if r.get("question") == current["question"]),
                       "messages": copy.deepcopy(messages)})
        return llm.chat_tools(messages, tools)

    for lang, q in questions(per_lang, langs):
        current = {"lang": lang, "question": q}
        chat.ask(q, model=model)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "prompts.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rounds)
    print(f"{len(rounds)} model rounds from {len(questions(per_lang, langs))} questions -> {out / 'prompts.jsonl'}")
    return 0


# ------------------------------------------------------------------ one request

def stream_once(client: Any, url: str, model: str, messages: list[dict[str, Any]], max_tokens: int,
                clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """One streamed request: its times and its tokens. The stream is read with Ask's own parser (llm._piece)."""
    from app import llm
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": max_tokens, "ignore_eos": True,
            "temperature": 0, "seed": 0, "cache_prompt": False, "stream_options": {"include_usage": True}}
    t0 = clock()
    first: float | None = None
    pieces = 0
    usage: dict[str, Any] = {}
    with client.stream("POST", url.rstrip("/") + "/v1/chat/completions", json=body) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            p = llm._piece(line)
            if p.error is not None:
                raise RuntimeError(f"{model}: {p.error}")
            if p.usage:
                usage.update(p.usage)
            if p.text:
                pieces += 1
                if first is None:
                    first = clock()
            if p.over:
                break
    t1 = clock()
    if first is None:
        raise RuntimeError(f"{model}: no token streamed")
    tokens = int(usage.get("completion_tokens") or pieces)
    return {"ttft_s": first - t0, "seconds": t1 - t0, "decode_s": t1 - first, "tokens": tokens,
            "prompt_tokens": usage.get("prompt_tokens")}


# ------------------------------------------------------------------ the summary

def _pct(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))]


def summary(rows: Sequence[dict[str, Any]], window_s: float) -> dict[str, Any]:
    ttft = [r["ttft_s"] for r in rows]
    decode = [(r["tokens"] - 1) / r["decode_s"] for r in rows if r["decode_s"] > 0 and r["tokens"] > 1]
    prefill = [r["prompt_tokens"] / r["ttft_s"] for r in rows if r.get("prompt_tokens") and r["ttft_s"] > 0]
    return {
        "requests": len(rows),
        "window_s": round(window_s, 2),
        "ttft_median_s": round(statistics.median(ttft), 3),
        "ttft_p90_s": round(_pct(ttft, 0.9), 3),
        "overall_tok_s": round(sum(r["tokens"] for r in rows) / window_s, 2),
        "decode_tok_s_median": round(statistics.median(decode), 2) if decode else None,
        "prefill_tok_s_median": round(statistics.median(prefill), 1) if prefill else None,
    }


def busy_means(answer: dict[str, Any], start: float, end: float) -> dict[str, float | None]:
    """Each card's mean busy share over [start, end] from the probe's samples (a sample with no figure is left
    out; a card with none in the window has None)."""
    out: dict[str, float | None] = {}
    for pdev, samples in (answer.get("cards") or {}).items():
        vals = [s["busy"] for s in samples if start <= s.get("t", 0) <= end and s.get("busy") is not None]
        out[pdev] = round(sum(vals) / len(vals), 4) if vals else None
    return out


def comparable(busy: dict[str, dict[str, float | None]], tol: float) -> dict[str, Any]:
    """Whether every arm's mean busy share on the busiest card (by the first arm) is within `tol` of the
    others'."""
    arms = list(busy)
    first = {k: v for k, v in busy[arms[0]].items() if v is not None}
    if not first:
        return {"card": None, "comparable": None, "why": "the probe gave no busy figure"}
    card = max(first, key=first.__getitem__)
    vals = [busy[a].get(card) for a in arms]
    if any(v is None for v in vals):
        return {"card": card, "comparable": None, "why": "an arm has no busy figure on that card"}
    spread = max(vals) - min(vals)
    return {"card": card, "busy": dict(zip(arms, vals, strict=True)), "spread": round(spread, 4),
            "comparable": spread <= tol}


# ------------------------------------------------------------------ the run

def run_arm(client: Any, url: str, model: str, prompts: Sequence[list[dict[str, Any]]], seconds: float,
            max_tokens: int, clock: Callable[[], float] = time.monotonic,
            wall: Callable[[], float] = time.time) -> dict[str, Any]:
    t = clock()
    stream_once(client, url, model, [{"role": "user", "content": "Say OK."}], 1, clock)    # pays the load
    load_s = clock() - t
    stream_once(client, url, model, prompts[0], max_tokens, clock)                         # one warm replay
    rows: list[dict[str, Any]] = []
    start_wall, start = wall(), clock()
    i = 0
    while clock() - start < seconds:
        rows.append({"prompt": i % len(prompts), **stream_once(client, url, model, prompts[i % len(prompts)],
                                                                max_tokens, clock)})
        i += 1
    return {"model": model, "load_s": round(load_s, 2), "start": start_wall, "end": wall(),
            "rows": rows, "summary": summary(rows, clock() - start)}


def run(out: Path, models: Sequence[str], seconds: float, max_tokens: int, busy_tol: float,
        allow_running: bool = False) -> int:
    import httpx

    from app import config, gpu, model_load, model_pins, node_state
    state = node_state.peek_worker_state()
    if state != "paused" and not allow_running:
        raise SystemExit(f"the node is {state!r}: pause it first (`louise node pause`), one job on the machine")
    prompts = [json.loads(line)["messages"] for line in (out / "prompts.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip()]
    if not prompts:
        raise SystemExit(f"no prompts in {out / 'prompts.jsonl'}: `record` first")
    url = config.CHAT_URL
    server = model_load.server_of(url)
    arms: dict[str, dict[str, Any]] = {}
    from app import httpc  # LocalAI's key, to LocalAI's origins only (app/localai_key.py)
    with httpx.Client(timeout=600.0, auth=httpc.AUTH) as client:
        for m in models:
            # Each arm alone on the card. A pin keeps a model loaded past its arm, and two large chat models do not
            # fit (the node, 2026-12-04: arm 2's load refused with no_room_on_device while arm 1 was still loaded).
            for other in models:
                if other != m:
                    model_load.unload(url, other)
            beside = sorted((model_load.loaded_models(server, max_age_s=0) or frozenset()) - {m})
            with model_pins.holding(url, m, HOLDER):
                arms[m] = run_arm(client, url, m, prompts, seconds, max_tokens)
            model_load.unload(url, m)
            arms[m]["loaded_beside"] = beside
            arms[m]["busy"] = (busy_means(gpu.busy_since(config.GPU_PROBE_URL, arms[m]["start"]),
                                          arms[m]["start"], arms[m]["end"]) if config.GPU_PROBE_URL else {})
            with open(out / f"{m}.jsonl", "w", encoding="utf-8") as f:
                f.writelines(json.dumps(r) + "\n" for r in arms[m]["rows"])
            print(m, json.dumps(arms[m]["summary"]), "busy", arms[m]["busy"], flush=True)
    report = {"node": state, "seconds": seconds, "max_tokens": max_tokens, "prompts": len(prompts),
              "arms": {m: {k: v for k, v in a.items() if k != "rows"} for m, a in arms.items()},
              "gpu": comparable({m: a["busy"] for m, a in arms.items()}, busy_tol)}
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    (out / "report.md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))
    return 0


def markdown(report: dict[str, Any]) -> str:
    lines = [("| arm | requests | load s | TTFT median s | TTFT p90 s | overall tok/s | decode tok/s | prefill tok/s"
              " | GPU busy |"), "|---|---|---|---|---|---|---|---|---|"]
    card = report["gpu"].get("card")
    for m, a in report["arms"].items():
        s = a["summary"]
        busy = a["busy"].get(card) if card else None
        lines.append(f"| {m} | {s['requests']} | {a['load_s']} | {s['ttft_median_s']} | {s['ttft_p90_s']} | "
                     f"{s['overall_tok_s']} | {s['decode_tok_s_median']} | {s['prefill_tok_s_median']} | "
                     f"{'-' if busy is None else f'{busy:.0%}'} |")
    g = report["gpu"]
    lines.append("")
    lines.append(f"GPU load comparable: {g.get('comparable')} (card {card}, spread {g.get('spread')}"
                 f"{', ' + g['why'] if g.get('why') else ''}). Node: {report['node']}; {report['seconds']} s per arm; "
                 f"{report['max_tokens']} tokens per request (ignore_eos); {report['prompts']} recorded prompts.")
    beside = {m: a.get("loaded_beside") for m, a in report["arms"].items() if a.get("loaded_beside") is not None}
    if beside:
        lines.append("Loaded beside each arm: " + "; ".join(f"{m}: {', '.join(b) or 'nothing'}"
                                                         for m, b in beside.items()) + ".")
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--per-lang", type=int, default=2)
    r.add_argument("--langs", default=",".join(FIVE))
    x = sub.add_parser("run")
    x.add_argument("--out", type=Path, required=True)
    x.add_argument("--models", required=True, help="the arms, comma-separated, run in this order")
    x.add_argument("--seconds", type=float, default=300.0)
    x.add_argument("--max-tokens", type=int, default=256)
    x.add_argument("--busy-tol", type=float, default=0.05)
    x.add_argument("--allow-running", action="store_true", help="not for a result: the node not paused")
    a = ap.parse_args(argv)
    if a.cmd == "record":
        return record(a.out, a.per_lang, a.langs.split(","))
    return run(a.out, a.models.split(","), a.seconds, a.max_tokens, a.busy_tol, a.allow_running)


if __name__ == "__main__":
    sys.exit(main())
