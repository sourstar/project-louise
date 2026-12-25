"""The worker's record of the card, second by second: how busy it was, who
was served, who was waiting.

Instruments I1–I3 of docs/notes/gpu-saturation-plan.md, joined:
- I1, the card: the GPU probe's busy samples (GET /busy, app/engines/gpu_busy.py),
  fetched every FLUSH_S;
- I2, who used it: each encoder gate's seconds held per collection
  (`dispatch.Gate.snapshot()["plugins"]`), the requests still running
  included, sampled every TICK_S — request-seconds: four requests running
  through one second hold four;
- I3, the gaps: whether a collection had work it could send now
  (`stats.Recorder.feeders()`, set by the embed feeders) and whether a
  person's query held the node's claim (`dispatch.interactive_active`);
- the work done: each collection's documents and chunks embedded that
  second and the characters those chunks carried (`stats.Recorder.sent()`),
  so a window's chunks a second come from the same record as its busy
  share (app/rage/bench.py) — and so do its characters a second, the figure
  two windows of other documents are compared by;
- the tokens the encoder said it evaluated (`stats.Recorder.stated()`), per
  server, model and collection, in the second their answer came: the unit
  the speed is shown in, for a collection and for the whole node.

ONE LINE A SECOND, JSON, in `<root>/state/card/<UTC date>.jsonl`:

    {"t": 1730000000, "q": 0,
     "cards": {"0000:03:00.0": 0.82},
     "gates": {"http://localai:8080": {"running": 4, "waiting": 1,
                                       "served": {"wikidata": 0.97},
                                       "tokens": {"nemotron": {"wikidata": [8112, 16, 0.94]}}}},
     "feed": {"wikidata": {"in": 4, "backlog": 1}},
     "done": {"wikidata": [3, 4]},
     "chars": {"wikidata": 5210}}

`cards` is None for a second the probe never answered for (LATE_S). Only
gates and feeders with something to say are written. KEEP_DAYS of files are
kept; at the node's ~300 bytes a line that is about 80 MB at most (the
tokens add some 60 bytes for each collection answered in the second).

`chars` (2026-12-20) is the characters of that second's `done` chunks, its
own key so that `done` reads as it always did; a second written before it
has `done` and no `chars`, and a reader counts the chunks whose characters
it knows apart from the rest (`Window.chars_chunks`) — never a mean over
chunks it has no characters for. WHY CHARACTERS: the night the layout landed
(docs/notes/architecture-layout.md §11) the same pair read 16.4 chunks a
second one afternoon and 9.8 the next night, and the tree in between read
6.4 to 24.6 by ten minutes: chunks a second says how the documents were
cut, not how fast the encoder ran. THE STANDARD THIS STANDS IN FOR is
tokens a second, what every encoder server reports (`usage.prompt_tokens`
of an OpenAI-style embeddings answer). The node's answers carry none: the
backend sets the count on its gRPC result and LocalAI's HTTP layer drops
it (München, 2026-12-20). Characters are what the app can count itself,
and within one collection they follow the tokens closely. Adopting the
standard takes a patch of that layer in the engine series and a fourth
figure here, beside the characters; it pays when collections of different
scripts are compared with each other, which characters do badly.

`tokens` (the same day, operator: "C", tokens a second; then "it is really
advisable, highly advisable to have this measure as a global throughput")
IS THAT STANDARD, ADOPTED. Under its gate, per model and collection:
[tokens, texts, seconds] — the tokens the answers of that second stated
(`usage.prompt_tokens`), the texts those answers embedded and the seconds
their requests took — and a fourth number where there is one, the texts
whose answer stated NO tokens. The fourth is why a reader never mistakes a
part for the whole: a window's tokens are all of its tokens only where no
text went untold, and a rate over the window is given only then; tokens a
text and tokens a request-second are over the answers that stated them and
hold either way. An answer states its tokens where its server does:
LocalAI from 5.3.0 (its #13671 returns the backend's own count, VeGa's
wrapper included), and the node's 5.2.0 series with that commit carried
(deploy/localai/patches/v520). Before it, every text is untold and the
characters stand in, as above. They are counted when the ANSWER comes, the
chunks of `done` when their document is written: over a window both are
the window's, second by second they are not the same chunks. The model is
kept because a token of one encoder is not the work of a token of another:
the whole node's tokens a second says how much text the card took in, and
is read beside which models it was (app/rage/bench.py `whole`).

A GAP is a second the card was idle (busy under IDLE_BELOW) while some
collection had work waiting and no query held the claim: the engine had
work and did not send it. LOST is the card time those seconds left unused
— Σ (1 − busy) over the seconds with work waiting — which counts a card at
60 % with work waiting as 0.4 s lost. Seconds a query held the claim are
counted apart: corpus work stands aside then by design (step 4).

THE STANDARD THIS DOES NOT USE: a metrics time series is what Prometheus
(OpenMetrics exposition, a scrape every second, PromQL for the windows)
does. The node runs no Prometheus, and adopting it means a server, its
storage and its retention for one instrument; this file and
`summarize` are the case solved simply. Exposing the same figures at a
/metrics route would let a Prometheus scrape them unchanged when one exists.

Telemetry, never desired state (invariant 10); its thread is not a
pipeline thread and never touches a manifest.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..store import config, stats
from ..engines import gpu
from . import dispatch

TICK_S = 1.0
#: how often the probe is asked for its samples, and the file appended
FLUSH_S = 15.0
#: a second the probe has not answered for after this is written without
#: its card figure (a probe that is down never stops the record)
LATE_S = 45.0
KEEP_DAYS = 3
#: a card under this share is idle
IDLE_BELOW = 0.05


def directory() -> Path:
    return config.louise_root() / "state" / "card"


def _day(sec: int) -> str:
    return datetime.fromtimestamp(sec, timezone.utc).strftime("%Y-%m-%d")


class CardRecorder:
    """Samples the worker's side every TICK_S, joins the probe's card
    samples every FLUSH_S, appends the joined seconds. Every source is a
    parameter so the tests drive fakes."""

    def __init__(self, probe_url: str, out_dir: Path, *,
                 gates: Callable[[], dict] = dispatch.snapshot,
                 feeders: Callable[[], dict] | None = None,
                 claim: Callable[[], bool] = dispatch.interactive_active,
                 done: Callable[[], dict] | None = None,
                 stated: Callable[[], dict] | None = None,
                 fetch: Callable[[str, float | None], dict] = gpu.busy_since,
                 wall: Callable[[], float] = time.time,
                 keep_days: int = KEEP_DAYS) -> None:
        self.url = probe_url
        self.out_dir = Path(out_dir)
        self._gates = gates
        self._feeders = feeders or (lambda: stats.recorder().feeders())
        self._claim = claim
        self._done = done or (lambda: stats.recorder().sent())
        self._done_was: dict[str, tuple[int, ...]] | None = None
        self._stated = stated or (lambda: stats.recorder().stated())
        self._stated_was: dict[tuple[str, str, str], tuple] | None = None
        self._fetch = fetch
        self._wall = wall
        self._keep_days = keep_days
        self._held: dict[tuple[str, str], float] = {}
        self._pending: dict[int, dict] = {}
        self._cards: dict[int, dict[str, float]] = {}
        self._since: float | None = None
        self._pruned_day: str | None = None
        self.probe_error: str | None = None
        #: the ticking thread and the flushing one share `_pending`
        self._pending_lock = threading.Lock()

    # ---------------------------------------------------------- the worker's side

    def tick(self) -> None:
        sec = int(self._wall())
        gates: dict[str, dict] = {}
        for url, g in self._gates().items():
            served: dict[str, float] = {}
            for plugin, entry in (g.get("plugins") or {}).items():
                held = float(entry.get("held_s", 0.0))
                before = self._held.get((url, plugin))
                self._held[(url, plugin)] = held
                if before is not None and held > before:
                    served[plugin or "-"] = held - before
            if g.get("busy") or g.get("waiting") or served:
                gates[url] = {"running": int(g.get("busy") or 0),
                              "waiting": int(g.get("waiting") or 0), "served": served}
        feed = {name: {"in": int(f.get("in_flight") or 0), "backlog": int(bool(f.get("backlog")))}
                for name, f in self._feeders().items()
                if f.get("in_flight") or f.get("backlog")}
        try:
            query = int(bool(self._claim()))
        except Exception:   # noqa: BLE001 — an unreadable claim holds nothing
            query = 0
        done: dict[str, list[int]] = {}
        chars: dict[str, int] = {}
        try:
            now_done = self._done()
        except Exception:   # noqa: BLE001 — telemetry never ends the worker
            now_done = None
        if now_done is not None:
            was, self._done_was = self._done_was, now_done
            for name, figures in (now_done.items() if was is not None else ()):
                docs, chunks = figures[0], figures[1]
                before = was.get(name, (0, 0, 0))
                d0, c0 = before[0], before[1]
                if docs > d0 or chunks > c0:
                    done[name] = [docs - d0, chunks - c0]
                    # a source that gives no third figure (documents and
                    # chunks alone) writes no characters: unknown, not zero
                    if len(figures) > 2:
                        chars[name] = int(figures[2]) - int(before[2] if len(before) > 2 else 0)
        try:
            now_stated = self._stated()
        except Exception:   # noqa: BLE001 — telemetry never ends the worker
            now_stated = None
        if now_stated is not None:
            told_was, self._stated_was = self._stated_was, now_stated
            for key, told in (now_stated.items() if told_was is not None else ()):
                before = told_was.get(key, (0, 0, 0.0, 0))
                step = [told[0] - before[0], told[1] - before[1],
                        told[2] - before[2], told[3] - before[3]]
                if step[1] > 0 or step[3] > 0:
                    url, model, name = key
                    gate = gates.setdefault(url, {"running": 0, "waiting": 0, "served": {}})
                    gate.setdefault("tokens", {}).setdefault(model or "-", {})[name or "-"] = step
        row = {"t": sec, "q": query, "gates": gates, "feed": feed, "done": done}
        if chars:
            row["chars"] = chars
        with self._pending_lock:
            was = self._pending.get(sec)
            self._pending[sec] = row if was is None else _merge(was, row)

    # ---------------------------------------------------------- the card's side

    def _take_cards(self, now: float) -> None:
        since = self._since if self._since is not None else now - 2 * FLUSH_S
        try:
            answer = self._fetch(self.url, since)
            self.probe_error = None
        except Exception as e:   # noqa: BLE001 — the record goes on without the card
            self.probe_error = f"{type(e).__name__}: {e}"
            return
        for pdev, samples in (answer.get("cards") or {}).items():
            for s in samples:
                t = float(s.get("t", 0.0))
                self._since = t if self._since is None else max(self._since, t)
                if s.get("dt") is None or s.get("busy") is None:
                    continue            # a baseline, or a card the probe cannot see: no figure
                self._cards.setdefault(int(t), {})[pdev] = float(s["busy"])

    def flush(self, *, final: bool = False) -> int:
        """Join and append every second whose card figure is in (or late);
        with `final`, every pending second. Returns the lines written."""
        now = self._wall()
        self._take_cards(now)
        newest = max(self._cards, default=None)
        with self._pending_lock:
            ready = sorted(sec for sec in self._pending
                           if final or (newest is not None and sec <= newest)
                           or now - sec > LATE_S)
            taken = [self._pending.pop(sec) for sec in ready]
            oldest_pending = min(self._pending, default=int(now))
        lines: dict[str, list[str]] = {}
        for row in taken:
            sec = row["t"]
            cards = self._cards.get(sec)
            out = {"t": row["t"], "q": row["q"], "cards": cards}
            if row["gates"]:
                out["gates"] = {u: _written(g) for u, g in row["gates"].items()}
            if row["feed"]:
                out["feed"] = row["feed"]
            if row.get("done"):
                out["done"] = row["done"]
            if row.get("chars"):
                out["chars"] = row["chars"]
            lines.setdefault(_day(sec), []).append(json.dumps(out, separators=(",", ":")))
        oldest_kept = oldest_pending - int(LATE_S) - 1
        for sec in [s for s in self._cards if s < oldest_kept]:
            del self._cards[sec]
        if lines:
            self.out_dir.mkdir(parents=True, exist_ok=True)
            for day, rows in lines.items():
                with open(self.out_dir / f"{day}.jsonl", "a", encoding="utf-8") as fh:
                    fh.write("\n".join(rows) + "\n")
        self._prune(now)
        return sum(len(r) for r in lines.values())

    def _prune(self, now: float) -> None:
        today = _day(int(now))
        if self._pruned_day == today:
            return
        self._pruned_day = today
        cutoff = (datetime.fromtimestamp(now, timezone.utc)
                  - timedelta(days=self._keep_days)).strftime("%Y-%m-%d")
        try:
            files = list(self.out_dir.glob("*.jsonl"))
        except OSError:
            return
        for f in files:
            if f.stem < cutoff:
                try:
                    f.unlink()
                except OSError:
                    pass

    def _flushing(self, stop: threading.Event) -> None:
        while not stop.wait(FLUSH_S):
            try:
                self.flush()
            except Exception:   # noqa: BLE001 — telemetry never ends the worker
                pass

    def run(self, stop: threading.Event) -> None:
        """Tick every TICK_S on a fixed beat; flush every FLUSH_S on a thread
        of its own, and once more on the way out.

        THE FLUSH IS NOT ON THE TICK'S THREAD (2026-12-24): it asks the GPU
        probe over HTTP and appends to the file, and while it did, the beat
        stood still. A late tick skips the seconds it missed, so 04:20-04:30Z
        on the node kept 265 of 600 seconds, with 41 gaps over 5 s, about one
        a flush (München). The throughput report then left out 10 of its
        10 minutes as "short"."""
        flusher = threading.Thread(target=self._flushing, args=(stop,),
                                   name="card-record-flush", daemon=True)
        flusher.start()
        next_t = time.monotonic()
        while not stop.is_set():
            try:
                self.tick()
            except Exception:   # noqa: BLE001 — telemetry never ends the worker
                pass
            next_t += TICK_S
            now = time.monotonic()
            if next_t <= now:
                next_t = now + TICK_S
            stop.wait(next_t - now)
        flusher.join(timeout=FLUSH_S + 30.0)
        try:
            self.flush(final=True)
        except Exception:   # noqa: BLE001
            pass


def _written(gate: dict) -> dict:
    """A gate's entry as its line carries it: the seconds rounded, and of
    its tokens the fourth number (texts untold) only where there is one."""
    out = {**gate, "served": {p: round(v, 3) for p, v in gate["served"].items()}}
    if gate.get("tokens"):
        out["tokens"] = {
            model: {name: [t[0], t[1], round(t[2], 3)] + ([t[3]] if t[3] else [])
                    for name, t in per.items()}
            for model, per in gate["tokens"].items()}
    return out


def _tokens_copy(tokens: dict | None) -> dict:
    return {model: {name: list(t) for name, t in per.items()}
            for model, per in (tokens or {}).items()}


def _merge(a: dict, b: dict) -> dict:
    """Two ticks that fell in one second: served and the tokens add up, the
    rest takes the larger."""
    gates = {u: dict(g, served=dict(g["served"])) for u, g in a["gates"].items()}
    for url, g in gates.items():
        if g.get("tokens"):
            g["tokens"] = _tokens_copy(g["tokens"])
    for url, g in b["gates"].items():
        if url not in gates:
            gates[url] = dict(g, served=dict(g["served"]))
            if g.get("tokens"):
                gates[url]["tokens"] = _tokens_copy(g["tokens"])
            continue
        mine = gates[url]
        mine["running"] = max(mine["running"], g["running"])
        mine["waiting"] = max(mine["waiting"], g["waiting"])
        for p, v in g["served"].items():
            mine["served"][p] = mine["served"].get(p, 0.0) + v
        for model, per in (g.get("tokens") or {}).items():
            for name, t in per.items():
                have = mine.setdefault("tokens", {}).setdefault(model, {}).setdefault(name, [0, 0, 0.0, 0])
                for i, v in enumerate(t):
                    have[i] += v
    feed = {n: dict(f) for n, f in a["feed"].items()}
    for name, f in b["feed"].items():
        mine = feed.setdefault(name, {"in": 0, "backlog": 0})
        mine["in"] = max(mine["in"], f["in"])
        mine["backlog"] = max(mine["backlog"], f["backlog"])
    done = {n: list(v) for n, v in a.get("done", {}).items()}
    for name, (d, c) in b.get("done", {}).items():
        mine = done.setdefault(name, [0, 0])
        mine[0] += d
        mine[1] += c
    out = {"t": a["t"], "q": max(a["q"], b["q"]), "gates": gates, "feed": feed, "done": done}
    chars = dict(a.get("chars") or {})
    for name, n in (b.get("chars") or {}).items():
        chars[name] = chars.get(name, 0) + n
    if chars:
        out["chars"] = chars
    return out


# ------------------------------------------------------------------ reading

def read(since: float, until: float | None = None, out_dir: Path | None = None) -> Iterator[dict]:
    """The recorded seconds in [since, until], oldest first. A torn last
    line (the worker stopped mid-write) is skipped."""
    out_dir = out_dir or directory()
    until = until if until is not None else time.time()
    first, last = _day(int(since)), _day(int(until))
    try:
        files = sorted(f for f in out_dir.glob("*.jsonl") if first <= f.stem <= last)
    except OSError:
        return
    for f in files:
        try:
            fh = open(f, encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if since <= row.get("t", 0) <= until:
                    yield row


@dataclass
class Window:
    """A stretch of seconds, summed."""
    start: int
    seconds: int = 0
    card_seconds: int = 0            # seconds with a card figure
    busy_sum: float = 0.0
    query: int = 0                   # seconds a query held the claim
    waiting: int = 0                 # seconds with work waiting, no query
    gaps: int = 0                    # of those, the card idle
    lost: float = 0.0                # of those, Σ (1 − busy)
    served: dict[str, float] = field(default_factory=dict)   # collection -> seconds held
    docs: dict[str, int] = field(default_factory=dict)       # collection -> documents embedded
    chunks: dict[str, int] = field(default_factory=dict)     # collection -> chunks embedded
    backlog: dict[str, int] = field(default_factory=dict)    # collection -> seconds with work waiting
    chars: dict[str, int] = field(default_factory=dict)      # collection -> characters of its chunks
    #: collection -> the chunks whose characters are recorded: fewer than
    #: `chunks` where the window reaches into a record written before them
    chars_chunks: dict[str, int] = field(default_factory=dict)
    #: collection -> the tokens its answers stated, the texts of those
    #: answers, the seconds their requests took — and the texts whose answer
    #: stated none (`untold`): the tokens are the window's only where it is 0
    tokens: dict[str, int] = field(default_factory=dict)
    token_texts: dict[str, int] = field(default_factory=dict)
    token_seconds: dict[str, float] = field(default_factory=dict)
    untold: dict[str, int] = field(default_factory=dict)
    #: model -> its tokens, and collection -> the models that answered it
    model_tokens: dict[str, int] = field(default_factory=dict)
    models: dict[str, set] = field(default_factory=dict)

    @property
    def busy(self) -> float | None:
        return self.busy_sum / self.card_seconds if self.card_seconds else None


def summarize(rows: Iterable[dict], *, minute: bool = True,
              card: str | None = None) -> list[Window]:
    """Per minute (or one window over everything): the card's mean busy,
    the seconds a query held the claim, the seconds with work waiting and,
    of those, the gaps and the lost card time; each collection's seconds
    held across the encoder gates. `card` picks one card where several
    report (default: the busiest of each second)."""
    out: dict[int, Window] = {}
    for row in rows:
        t = int(row["t"])
        key = t - t % 60 if minute else 0
        w = out.get(key)
        if w is None:
            w = out[key] = Window(start=t - t % 60 if minute else t)
        w.seconds += 1
        cards = row.get("cards")
        busy = None
        if cards:
            busy = cards.get(card) if card is not None else max(cards.values())
        if busy is not None:
            w.card_seconds += 1
            w.busy_sum += busy
        feed = row.get("feed") or {}
        backlog = any(f.get("backlog") for f in feed.values())
        for name, f in feed.items():
            if f.get("backlog"):
                w.backlog[name] = w.backlog.get(name, 0) + 1
        told = row.get("chars") or {}
        for name, (d, c) in (row.get("done") or {}).items():
            w.docs[name] = w.docs.get(name, 0) + d
            w.chunks[name] = w.chunks.get(name, 0) + c
            if name in told:
                w.chars[name] = w.chars.get(name, 0) + int(told[name])
                w.chars_chunks[name] = w.chars_chunks.get(name, 0) + c
        if row.get("q"):
            w.query += 1
        elif backlog:
            w.waiting += 1
            if busy is not None:
                w.gaps += busy < IDLE_BELOW
                w.lost += 1.0 - busy
        for g in (row.get("gates") or {}).values():
            for plugin, s in g.get("served", {}).items():
                w.served[plugin] = w.served.get(plugin, 0.0) + s
            for model, name, told in stated_of(g):
                w.tokens[name] = w.tokens.get(name, 0) + told[0]
                w.token_texts[name] = w.token_texts.get(name, 0) + told[1]
                w.token_seconds[name] = w.token_seconds.get(name, 0.0) + told[2]
                if told[3]:
                    w.untold[name] = w.untold.get(name, 0) + told[3]
                w.model_tokens[model] = w.model_tokens.get(model, 0) + told[0]
                w.models.setdefault(name, set()).add(model)
    return [out[k] for k in sorted(out)]


def stated_of(gate: dict) -> Iterator[tuple[str, str, tuple[int, int, float, int]]]:
    """(model, collection, (tokens, texts, seconds, texts untold)) of every
    entry a gate's `tokens` carries; an entry that is not that shape (a torn
    or foreign line) is passed over."""
    tokens = gate.get("tokens")
    if not isinstance(tokens, dict):
        return
    for model, per in tokens.items():
        if not isinstance(per, dict):
            continue
        for name, t in per.items():
            try:
                yield model, name, (int(t[0]), int(t[1]), float(t[2]),
                                    int(t[3]) if len(t) > 3 else 0)
            except (TypeError, ValueError, IndexError):
                continue


def gpu_time(rows: Iterable[dict], *, card: str | None = None) -> dict[str, list]:
    """Per collection: `[documents embedded, card-seconds spent on them]`
    over the seconds the card's figure was recorded — each second's busy
    share split among the collections a gate served in it, in proportion
    to their request-seconds in that gate; a second a person's query held
    the claim gives the corpus none (it stood aside). What the Library's
    BEST ETA divides by: documents a card-second, so the work left over it
    is the time at the whole card (operator, 2026-11-11). Busy time the
    chat or the reranker spent beside an encoder is charged to the
    encoder's collections, so the speed is, if anything, low."""
    out: dict[str, list] = {}
    for row in rows:
        cards = row.get("cards")
        if not cards:
            continue
        busy = cards.get(card) if card is not None else max(cards.values())
        if busy is None:
            continue
        for name, (d, _c) in (row.get("done") or {}).items():
            out.setdefault(name, [0, 0.0])[0] += int(d)
        if row.get("q"):
            continue
        for g in (row.get("gates") or {}).values():
            served = g.get("served") or {}
            total = sum(served.values())
            if total <= 0:
                continue
            for name, sec in served.items():
                out.setdefault(name, [0, 0.0])[1] += busy * sec / total
    return out
