"""What does a fresh HTTP client per request cost a wave of model requests?

THE QUESTION IT ANSWERS. `httpx.post(url, …)` builds a whole `Client` for one
request and throws it away: a TLS context that parses the system CA bundle,
and a new connection (app/engines/httpc.py, measured for the encoders on 2026-09-22:
16 % of the worker's CPU). A module that still sends that way pays it per
request; where the requests go out as a wave on threads — a question's
translation, one segment a thread (app/engines/translate.py `_t5_translate`) — the
threads build their clients beside each other. This says how much of the
wave's time that is, on the machine it runs on.

WHAT IT DOES. A server on the loopback answers every POST after `--model-ms`
(a model's own time for a request, MODELLED: no model runs). The same
`--requests` are sent on `--workers` threads twice: by `httpx.post`, and by
the process's pooled client (`httpc.post`). It reports the wall time and the
process's CPU time of each wave, the median of `--rounds`, and what one
client costs built alone.

    python -m tools.measure.client_per_request [--requests 40] [--workers 7] \\
        [--model-ms 50] [--rounds 5] [--json]

WHAT IT IS NOT. Not a measurement of the translator: the model's time is a
sleep, and the node's CPU is not this machine's. What a question's
translation gains on the node is read from the node — the web log's
`info:translate` lines and tools/measure/translation_waits.py over the query
traces, before and after (docs/notes/measuring.md §6: modelled is said to be
modelled).

Run it with nothing else at work on the machine (measuring.md §6): the cost
measured is CPU, and a second job's threads are in the wall time.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.engines import httpc  # noqa: E402


def _server(model_s: float) -> ThreadingHTTPServer:
    answer = json.dumps({"choices": [{"text": "ok"}]}).encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # ONE SEND AN ANSWER, NO NAGLE — as Go's net/http, which LocalAI is,
        # answers. `http.server` writes the headers and the body apart by
        # default: on a kept connection the second write then waits for the
        # client's delayed ACK, ~40 ms a request that no model server costs
        # (measured here, 2026-12-18: 94 ms a request for a 50 ms answer)
        wbufsize = 65536
        disable_nagle_algorithm = True

        def do_POST(self) -> None:   # noqa: N802 — http.server's name
            self.rfile.read(int(self.headers.get("content-length", 0)))
            time.sleep(model_s)
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *a: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wave(post: Callable[..., httpx.Response], url: str, requests: int, workers: int) -> tuple[float, float]:
    """One wave: (wall ms, this process's CPU ms)."""
    body = {"prompt": "<2it> " + "a segment of a question's translation " * 6}
    wall, cpu = time.perf_counter(), time.process_time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        codes = list(pool.map(lambda _: post(url, json=body, timeout=30).status_code, range(requests)))
    assert codes == [200] * requests, codes
    return (time.perf_counter() - wall) * 1000.0, (time.process_time() - cpu) * 1000.0


def one_client_ms(rounds: int = 30) -> float:
    """A client built alone, on one thread: the median of `rounds`."""
    took = []
    for _ in range(rounds):
        t = time.perf_counter()
        client = httpx.Client(timeout=5)
        took.append((time.perf_counter() - t) * 1000.0)
        client.close()
    return statistics.median(took)


def measure(requests: int, workers: int, model_ms: float, rounds: int) -> dict[str, Any]:
    server = _server(model_ms / 1000.0)
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/completions"
    try:
        httpc.post(url, json={}, timeout=30)             # the pool's client and its connection exist
        fresh = [wave(httpx.post, url, requests, workers) for _ in range(rounds)]
        pooled = [wave(httpc.post, url, requests, workers) for _ in range(rounds)]
    finally:
        server.shutdown()
        httpc.reset()
    med = lambda rows, i: round(statistics.median(r[i] for r in rows), 1)   # noqa: E731
    return {"requests": requests, "workers": workers, "model_ms": model_ms, "rounds": rounds,
            "httpx": httpx.__version__, "one_client_ms": round(one_client_ms(), 1),
            "fresh": {"wall_ms": med(fresh, 0), "cpu_ms": med(fresh, 1)},
            "pooled": {"wall_ms": med(pooled, 0), "cpu_ms": med(pooled, 1)}}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--requests", type=int, default=40)
    p.add_argument("--workers", type=int, default=7)
    p.add_argument("--model-ms", type=float, default=50.0)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    got = measure(a.requests, a.workers, a.model_ms, a.rounds)
    if a.json:
        print(json.dumps(got, indent=2))
        return 0
    print(f"{got['requests']} requests on {got['workers']} threads, each answered after {got['model_ms']:.0f} ms "
          f"(modelled), httpx {got['httpx']}, median of {got['rounds']} waves")
    print(f"  a client built alone:        {got['one_client_ms']:8.1f} ms")
    for name, label in (("fresh", "a client per request"), ("pooled", "the process's client")):
        print(f"  {label + ':':28} {got[name]['wall_ms']:8.1f} ms wall, {got[name]['cpu_ms']:8.1f} ms of CPU")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
