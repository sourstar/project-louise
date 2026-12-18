"""THE ADMIN'S QUESTIONS, TRACED (operator, 2026-11-26, verbatim: "Log admin
only queries with timestamps for timing analysis. Include which models are
loaded, system and gpu memory usage, cpu load, load/unload/parking of the
models, together with query and results for a full analysis of both speed
and quality").

ONE JSON LINE PER QUESTION of an admin, in `state/query-traces/<UTC
day>.jsonl`, wherever it is asked: the Ask page's relay (a search, an
answer) and its `/ask/query`, `/v1/chat/completions`, `ask` over HTTP
(`/api/ask/search|chat|pdf|lookup|traverse`) and MCP (`/api/ask/mcp`, and
`ask serve`'s stdio, which only the node's operator can run). Joined by
`search_id` (an answer that reused the page's search names it). A line:

- `kind`, `job`, `who`, `query`, `search_id`, `started` / `ended` (UTC ISO,
  ms) and `ms` (the job's length);
- `marks`: [name, ms from the start] — `search_done`, `first_word`,
  `last_word`, `cut`, `error` — and `timings`, the search's own per stage
  (app/retrieval.py: languages, catalog, fts, dense, rerank, per collection);
- `samples`: the node every `SAMPLE_S` from the start to the end — `ms`,
  CPU busy % since the sample before (/proc/stat; the first is taken
  `FIRST_S` in, so it has an interval), the load average, RAM total /
  available / swap used (/proc/meminfo), and per card its VRAM used and —
  where it changed since the sample before — each process's VRAM, host GTT
  and label (the GPU probe, GPU_PROBE_URL); the first and the last sample
  also carry `models`: per model server (the chat, rerank and translation
  servers and every collection's encoders), what `/system` says is loaded and
  what is parked, from model_load's cache (never a read of its own that a
  question's fresh read would wait behind);
- `model_events`: the node's `models` lines written meanwhile, by the web and
  by the worker (cold starts, loads, evictions, parks and returns, pins:
  db.NODE_STAGES `models`, read from the events table they are written to);
- `models_used`: ONE ENTRY PER MODEL THE QUESTION ASKED (operator,
  2026-12-10, through München: "For moe model paging might be preferable,
  however it's your call, do some logging of only augusto and admin to collect
  some evidence and decide in some days"): when it was first asked
  (`model_load.ensure_loaded`, or the call itself for speech) and first
  answered (`model_use.touch`; for the chat model the first word), the state
  it was met in — `resident`, `paged`, `parked`, `cold` — and how it
  got there (paged: at least the floor of what it holds on the card at rest,
  `rest_bytes`, missing from it — `_state`), and the bytes its process took
  back on the card between the
  sample before the ask and the first after the answer. A load made AHEAD
  of its stage (question_card's loads ahead and after the search,
  model_load's load behind its caller: `ahead`) is the question's first ask
  of the model: the state and the reading "before" are taken there, its
  time is `ahead_ms` beside the stage's own `asked_ms`, and when that load
  returned is `ahead_ready_ms` (null where it raised): what the load cost,
  hidden from the stage. From what is already
  read: model_load's cache and this trace's own samples of the GPU probe —
  no request of its own;
- `room_decisions`: each room the question's loads met before going
  (`model_load` → `model_evict.before_load`): the model, whether the load was
  made ahead of its stage, the seconds waited,
  the outcome's own fields as it gives them (`fits`, `why`, what it unloaded,
  parked, paged, the work beside, the host's reason, deferred), and the host's
  MemAvailable when it was decided;
- `results`: the hits as ranked — collection, id, title, the fused and the
  reranker's score, `moved_by`, language and the first characters of the
  passage — and, for an answer, `answer`: its text as written, and why it
  was cut when it was.

/proc is the host's in a container (loadavg, stat and meminfo are not
namespaced), which is the node's view a timing needs.

WHO WRITES. The question's own thread only marks times (`mark`, a list
append); the sampler — one daemon thread per trace — reads the node and
writes the line once the job ends (CLAUDE.md: telemetry is published by
someone other than the thread doing the work). A trace NEVER RAISES into its
question: every read that fails is recorded as its error and the question
goes on.

KEPT `KEEP_DAYS` days: the oldest files go when a new day's is opened.

THE STANDARD this is not: OpenTelemetry traces (spans with attributes,
exported over OTLP) say the same — a span per stage, resource metrics beside
— and pay once a collector is run (Tempo, Jaeger) and more than one process
is traced end to end. Today it would be a dependency and a service for one
admin's questions; the JSON lines map onto spans one to one if it is adopted.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import json
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from app import config

#: how often the node is sampled while a question runs, and when the first is
SAMPLE_S = 1.0
FIRST_S = 0.1
#: the days of traces kept
KEEP_DAYS = 30
#: the hits of a result kept, and the characters of each passage
HITS_KEPT = 50
TEXT_CHARS = 400
#: a question's text and an answer kept to this many characters (an MCP call's
#: arguments are its query; a runaway answer is no reason to fill the drive)
QUERY_CHARS, ANSWER_CHARS = 2_000, 50_000
#: the traces kept on the drive at most, the oldest days dropped first, beside KEEP_DAYS
MAX_BYTES = 256 << 20
#: a trace that never ends (a job lost) is written after this long
MAX_S = 30 * 60.0

HIT_KEYS = ("source_collection", "collection", "uid", "book_id", "chunk_id", "title", "authors", "lang",
            "rrf", "score", "rerank_score", "moved_by", "chapter", "origin_url")


def is_admin(owner: str | None) -> bool:
    """A relay job's owner (web._relay_owner: "<role>:<name>") is an admin."""
    return bool(owner) and str(owner).split(":", 1)[0] == "admin"


def trace_dir() -> Path:
    return config.louise_root() / "state" / "query-traces"


def _iso(t: float) -> str:
    return _dt.datetime.fromtimestamp(t, _dt.timezone.utc).isoformat(timespec="milliseconds")


# ---- the node, read ---------------------------------------------------------

def _cpu_times(path: Path = Path("/proc/stat")) -> tuple[int, int] | None:
    """(busy, total) jiffies of all CPUs."""
    try:
        first = path.read_text().splitlines()[0].split()
    except (OSError, IndexError):
        return None
    if not first or first[0] != "cpu":
        return None
    nums = [int(x) for x in first[1:]]
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)        # idle + iowait
    return sum(nums) - idle, sum(nums)


def _meminfo(path: Path = Path("/proc/meminfo")) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in path.read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree", "Cached"):
                out[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return out


def _loadavg(path: Path = Path("/proc/loadavg")) -> list[float] | None:
    try:
        return [float(x) for x in path.read_text().split()[:3]]
    except (OSError, ValueError):
        return None


def _gpus() -> list[dict] | dict:
    from app import gpu
    got = gpu.panel(config.GPU_PROBE_URL)
    if got.get("state") != "ok":
        return {"state": got.get("state"), "error": got.get("error")}
    return [{"card": d.card, "name": d.name, "vram_total": d.vram_total, "vram_used": d.vram_used,
             "processes": [{"label": p.label, "container": p.container, "vram": p.vram, "host": p.host,
                            "ram": p.ram, "ns_pid": p.ns_pid, "ns_ancestors": list(p.ns_ancestors)}
                           for p in d.processes]}
            for d in got.get("devices") or ()]


def _changed_only(cards, before: dict[str, Any]) -> Any:
    """Each card's process list only where it differs from the sample before
    (`before`: card -> its last list, updated); else `processes_same`."""
    if not isinstance(cards, list):
        return cards
    out = []
    for c in cards:
        c = dict(c)
        procs = c.get("processes")
        if procs == before.get(c.get("card")):
            c.pop("processes", None)
            c["processes_same"] = True
        else:
            before[c.get("card")] = procs
        out.append(c)
    return out


def _collections() -> list:
    from app import collections as collections_mod
    try:
        return collections_mod.load_all()
    except Exception:   # noqa: BLE001 — the node's own servers still
        return []


def _servers(cols: list | None = None) -> list[str]:
    """The model servers a question meets: chat, rerank, translation, and
    every collection's encoders and reranker (gpu_models.origins)."""
    from app import gpu_models, model_load
    cols = _collections() if cols is None else cols
    out: list[str] = []
    for u in gpu_models.origins(cols, [config.CHAT_URL, config.RERANK_URL, config.TRANSLATE_URL]):
        s = model_load.server_of(u)
        if s not in out:
            out.append(s)
    return out


def _models(servers: list[str] | None = None) -> dict[str, Any]:
    """Per model server: what `/system` last said is loaded, how old that
    reading is (`age_s`; null: never read), and parked. The cache only
    (model_load.cached_models): a fetch would hold the per-server lock a
    question's own fresh read waits behind (0.95 s measured)."""
    from app import model_load
    out: dict[str, Any] = {}
    for s in (_servers() if servers is None else servers):
        try:
            got = model_load.cached_models(s)
            loaded, age = got if got is not None else (None, None)
            out[s] = {"loaded": sorted(loaded) if loaded is not None else None, "age_s": age,
                      "parked": sorted(model_load.parked(s))}
        except Exception as e:   # noqa: BLE001 — recorded, never raised
            out[s] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return out


def _node_log_path() -> Path | None:
    """Where the node's own log is, as THIS thread's root says — asked on
    the question's thread (`Trace.__init__`), because the sampler reads
    after the request has returned."""
    try:
        from app import node_state
        return node_state.path()
    except Exception:   # noqa: BLE001 — a trace never takes its question down
        return None


def _node_log(path: Path | None) -> sqlite3.Connection | None:
    """THE NODE'S OWN LOG, read only: state/node.sqlite (`db.control`), where
    model_load and model_pins write the `models` lines — `db.read_only_control`'s
    open, on a path resolved earlier. None before the file exists.

    Until 2026-12-18 the lines were read from the FIRST collection's
    manifest, where only model_pins still wrote: every trace since
    2026-11-28 held the pins and none of model_load's lines, and a cold
    model's `how` named no eviction."""
    path = _node_log_path() if path is None else path
    if path is None or not path.exists():
        return None
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def _model_events(since: float, until: float, path: Path | None = None) -> list[list]:
    """The node's `models` lines from `since` to `until` (seconds), as
    [UTC ISO, level, message]: the events table of the node's own log
    (`_node_log`; a table bounded at 5,000 rows, db.log_event)."""
    con = _node_log(path)
    if con is None:
        return []
    with closing(con):
        rows = con.execute("SELECT ts, level, message FROM events WHERE stage = 'models' "
                           "AND ts >= ? AND ts <= ? ORDER BY id",
                           (int(since), int(until) + 1)).fetchall()
    return [[_iso(r[0]), r[1], r[2]] for r in rows]


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception as e:   # noqa: BLE001 — a trace never takes its question down
        return {"error": f"{type(e).__name__}: {e}"[:300]}


def hits_of(result: Any) -> list[dict] | dict:
    """The hits as ranked; a result of another shape (ask over HTTP, MCP)
    kept as JSON, cut at RESULT_CHARS. Never raises (`_safe`)."""
    got = _safe(_hits_of, result)
    return got


def kind_of(result: Any) -> dict:
    """The search's kind, how it was decided and what it left out
    (docs/notes/fact-fiction-search.md: "the trace records the kind and the
    left-out count"); {} for a result that carries none."""
    if not isinstance(result, dict) or "kind_applied" not in result:
        return {}
    return {"search_kind": result.get("kind_applied"), "kind_by": result.get("kind_by"),
            **({"left_out": result["left_out"]} if "left_out" in result else {})}


def condensed_of(result: Any) -> dict:
    """A follow-up's standalone form and how it was made (app/condense.py):
    `searched_as` where it differs from the words asked, `condense` ({by, ms})
    wherever a conversation was read; {} otherwise."""
    if not isinstance(result, dict):
        return {}
    return {k: result[k] for k in ("searched_as", "condense") if result.get(k)}


#: a result that is not a hit list, kept to this many characters of JSON
RESULT_CHARS = 20_000


def _hits_of(result: Any) -> list[dict] | dict:
    if not (isinstance(result, dict) and isinstance(result.get("hits"), list)):
        text = json.dumps(result, ensure_ascii=False, default=str)
        return {"json": text[:RESULT_CHARS], "chars": len(text)}
    out = []
    for rank, h in enumerate((result or {}).get("hits") or [], 1):
        if not isinstance(h, dict):
            continue
        row = {"rank": rank, **{k: h[k] for k in HIT_KEYS if h.get(k) not in (None, "", [])}}
        text = h.get("text") or h.get("snippet")
        if text:
            row["text"] = str(text)[:TEXT_CHARS]
        out.append(row)
        if len(out) >= HITS_KEPT:
            break
    return out


# ---- one question -----------------------------------------------------------

class Trace:
    """A question job of an admin, sampled while it runs and written when it
    ends. `mark` and `note` are what the question's thread calls."""

    def __init__(self, kind: str, job: str, who: str, query: str, *, search_id: str | None = None,
                 sample_s: float | None = None) -> None:
        self.kind, self.job, self.who, self.query = kind, job, who, str(query)[:QUERY_CHARS]
        self.search_id = search_id
        self.t0 = time.time()
        self._m0 = time.monotonic()
        self.marks: list[list] = []
        self.data: dict[str, Any] = {}
        self.samples: list[dict] = []
        self._answer: list[str] = []
        self._ended = threading.Event()
        self._t1: float | None = None
        # the directory resolved NOW, on the question's thread: the sampler
        # writes after the request has returned, when a test's LOUISE_ROOT
        # may already be undone (architecture, 2026-11-26: a test's line in /data)
        self._dir = trace_dir()
        # the node's collections and model servers, read here for the same
        # reason: the sampler reads the node after the request has returned
        cols = _collections()
        self._servers = _safe(_servers, cols)
        self._events_of = _node_log_path()
        self._cards: dict[str, Any] = {}
        #: the models this question asked (`model_asked`, `model_answered`),
        #: and every card's processes at each sample — kept for `models_used`,
        #: never written as they are
        self._uses: dict[tuple[str, str], dict[str, Any]] = {}
        self._uses_lock = threading.Lock()
        self._procs: list[tuple[float, list[dict]]] = []
        self._rooms: list[dict] = []
        self._sample_s = SAMPLE_S if sample_s is None else sample_s
        self._cpu = _cpu_times()
        self._thread = threading.Thread(target=self._run, name=f"query-trace-{job}", daemon=True)
        with _live_lock:
            _live.add(self)
        self._thread.start()

    def ms(self) -> float:
        return round(self._at(), 1)

    def _at(self) -> float:
        """The question's time in ms, unrounded: what orders an ask, its
        answer and the card's readings — rounded, three of them can share
        one tick and a reading taken after the answer reads as before the ask."""
        return (time.monotonic() - self._m0) * 1000

    def mark(self, name: str) -> None:
        self.marks.append([name, self.ms()])

    def note(self, **data: Any) -> None:
        """Facts of the question; never raises into it."""
        try:
            self.data.update({k: json.loads(json.dumps(v, default=str)) for k, v in data.items()})
        except Exception as e:   # noqa: BLE001
            self.data.setdefault("note_errors", []).append(f"{type(e).__name__}: {e}"[:200])

    def model_asked(self, url: str, model: str, *, ahead: bool = False) -> None:
        """The question asks `model`: its stage's first ask, or (`ahead`) a
        load made ahead of that stage. The question's FIRST ask of it, either
        kind, takes its state as model_load's cache knows it then (loaded,
        parked, the process LocalAI gave it) and dates the card's reading
        "before". The caches only — never a request."""
        from app import model_load
        server = model_load.server_of(url)
        key = (server, model)
        at = self._at()
        with self._uses_lock:
            u = self._uses.get(key)
            first = u is None
            if first:
                u = self._uses[key] = {"asked": None, "at_asked": None, "ahead": None, "at_first": at,
                                       "t_first": time.time(), "answered": None}
            if ahead:
                if u["ahead"] is None and u["asked"] is None:     # ahead of the stage only
                    u["ahead"] = round(at, 1)
            elif u["asked"] is None:
                u["asked"], u["at_asked"] = round(at, 1), at
        if not first:
            return
        got = model_load.cached_models(server)
        loaded = None if got is None or got[0] is None else model in got[0]
        parked = model_load.parked(server).get(model)
        anchor = model_load._anchor.get(key)
        with self._uses_lock:
            self._uses[key].update(loaded=loaded, cache_age_s=None if got is None else got[1],
                                   parked=parked, pid=anchor[0] if anchor else None)

    def model_ready(self, url: str, model: str) -> None:
        """A load of `model` made ahead of its stage returned (the first only):
        what the stage's wait would have been is from its ask to here."""
        from app import model_load
        key = (model_load.server_of(url), model)
        at = self._at()
        with self._uses_lock:
            u = self._uses.get(key)
            if u is not None and u.get("ahead") is not None and u.get("ahead_ready") is None:
                u["ahead_ready"] = round(at, 1)

    def model_answered(self, url: str, model: str) -> None:
        """`model` gave the question its first useful answer (the first only)."""
        from app import model_load
        key = (model_load.server_of(url), model)
        anchor = model_load._anchor.get(key)
        with self._uses_lock:
            u = self._uses.setdefault(key, {"asked": None, "at_asked": None, "ahead": None, "at_first": None,
                                            "t_first": None, "answered": None})
            if u["answered"] is None:
                at = self._at()
                u["answered"], u["at_answered"] = round(at, 1), at
                # a cold model has its process only now
                u["pid_after"] = anchor[0] if anchor else None

    def model_room(self, url: str, model: str, outcome: Any, waited_s: float, *, ahead: bool = False) -> None:
        """The room `model`'s load met (`model_evict.before_load`'s outcome,
        None: none was made), how long deciding it took, and whether the load
        was made ahead of its stage."""
        import dataclasses

        from app import model_load
        e: dict[str, Any] = {"ms": self.ms(), "server": model_load.server_of(url), "model": model,
                             "waited_s": round(waited_s, 3), "ahead": ahead}
        if outcome is None:
            e["outcome"] = None
        else:
            got = dataclasses.asdict(outcome) if dataclasses.is_dataclass(outcome) else dict(vars(outcome))
            got["deferred"] = bool(getattr(outcome, "deferred", False))
            e["outcome"] = json.loads(json.dumps(got, default=str))
        e["mem_available"] = _meminfo().get("MemAvailable")
        self._rooms.append(e)

    def word(self, text: str) -> None:
        """A delta of the answer: its first and last times, and its text."""
        if not self._answer:
            self.mark("first_word")
        self._answer.append(text)
        self._last_word = self.ms()

    def end(self, error: str | None = None) -> None:
        """The question is over: its end time is now, not when the sampler
        has read the node once more."""
        if self._ended.is_set():
            return
        self._t1 = time.time()
        if self._answer:
            self.marks.append(["last_word", getattr(self, "_last_word", self.ms())])
            answer = "".join(self._answer)
            self.data["answer"] = answer[:ANSWER_CHARS]
            if len(answer) > ANSWER_CHARS:
                self.data["answer_chars"] = len(answer)
        if error:
            self.mark("error")
            self.data["error"] = error[:500]
        self._ended.set()

    # -- the sampler's thread --
    def _sample(self, with_models: bool) -> dict:
        at = self._at()
        s: dict[str, Any] = {"ms": round(at, 1)}
        now = _cpu_times()
        if now and self._cpu and now[1] > self._cpu[1]:
            s["cpu_pct"] = round(100.0 * (now[0] - self._cpu[0]) / (now[1] - self._cpu[1]), 1)
        self._cpu = now or self._cpu
        s["load"] = _loadavg()
        mem = _meminfo()
        if mem:
            s["ram"] = {"total": mem.get("MemTotal"), "available": mem.get("MemAvailable"),
                        "swap_used": (mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) or 0}
        cards = _safe(_gpus)
        if isinstance(cards, list):
            self._procs.append((at, [p for c in cards for p in (c.get("processes") or ())]))
        s["gpus"] = _changed_only(cards, self._cards)
        if with_models:
            s["models"] = (_safe(_models, self._servers) if isinstance(self._servers, list)
                           else {"error": self._servers})
        return s

    def _run(self) -> None:
        self._ended.wait(FIRST_S)              # the first CPU % has an interval
        self.samples.append(self._sample(True))
        deadline = time.monotonic() + MAX_S
        while not self._ended.wait(self._sample_s):
            if time.monotonic() > deadline:
                self.data.setdefault("error", f"the job did not end within {MAX_S / 60:.0f} min")
                break
            self.samples.append(self._sample(False))
        self.samples.append(self._sample(True))
        try:
            write(self.record(), root=self._dir)
        except Exception as e:   # noqa: BLE001 — said, never raised
            # stderr: in `ask serve` stdout is the JSON-RPC channel
            print(f"{time.strftime('%H:%M:%S')} [node warn:ask] query trace of {self.job} not written: {e}",
                  file=sys.stderr, flush=True)
        finally:
            with _live_lock:
                _live.discard(self)

    def record(self) -> dict:
        """The line. A question that never ended (MAX_S) has no end: `ended`
        and `ms` are null, and its error says so."""
        t1 = self._t1
        return {"kind": self.kind, "job": self.job, "who": self.who, "query": self.query,
                "search_id": self.search_id, "started": _iso(self.t0),
                "ended": _iso(t1) if t1 is not None else None,
                "ms": round((t1 - self.t0) * 1000, 1) if t1 is not None else None,
                # in time order: `last_word` is the last delta's time, put in at the end
                "marks": sorted(list(self.marks), key=lambda m: m[1]), **dict(self.data),
                "models_used": _safe(self._models_used), "room_decisions": list(self._rooms),
                "samples": self.samples,
                "model_events": (_safe(_model_events, self.t0 - 1, t1 if t1 is not None else time.time(),
                                       self._events_of) if self._events_of is not None else [])}

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def _models_used(self) -> list[dict]:
        """`models_used`, one entry per model asked (the module's docstring)."""
        with self._uses_lock:
            uses = {k: dict(v) for k, v in self._uses.items()}
        first_word = next((m[1] for m in self.marks if m[0] == "first_word"), None)
        out = []
        for (server, model), u in uses.items():
            asked, answered = u.get("asked"), u.get("answered")
            at_first, at_answered = u.get("at_first"), u.get("at_answered")
            pids = {p for p in (u.get("pid"), u.get("pid_after")) if p is not None}
            before = _reading(self._procs, at_first, before=True) if at_first is not None else None
            after = _reading(self._procs, at_answered, before=False) if at_answered is not None else None
            b, a = _held(before, pids), _held(after, pids)
            rest = _safe(_rest_of, server, model) if b is not None else None
            state = _state(u, b, rest)
            done = first_word if model == config.CHAT_MODEL and first_word is not None else answered
            e = {"server": server, "model": model, "ahead_ms": u.get("ahead"),
                 "ahead_ready_ms": u.get("ahead_ready"), "asked_ms": asked,
                 "answered_ms": answered,
                 "first_output_ms": round(done - asked, 1) if done is not None and asked is not None else None,
                 "state": state, "how": None, "cache_age_s": u.get("cache_age_s")}
            if state == "parked":
                e["how"] = "parked"
                e["parked_bytes"] = (u.get("parked") or (None,))[0]
            elif state == "paged":
                e["how"] = "paged by the driver"
            elif state == "cold" and u.get("t_first") is not None and self._events_of is not None:
                e["how"] = _safe(_last_event_of, model, u["t_first"], self._events_of)
            if before is not None:
                e["reading_before_ms"] = round(before[0], 1)
            if b is not None:
                e["card_bytes_before"], e["host_bytes_before"] = b
                e["rest_bytes"] = rest
            if after is not None:
                e["reading_after_ms"] = round(after[0], 1)
            if a is not None:
                e["card_bytes_after"], e["host_bytes_after"] = a
                e["moved_back_bytes"] = max(0, a[0] - (b[0] if b is not None else 0))
            out.append(e)
        return out


def _reading(procs: list[tuple[float, list[dict]]], ms: float, *, before: bool):
    """The probe's reading last taken at or before `ms` (`before`; the first
    reading where none was) or first taken at or after it."""
    if not procs:
        return None
    if before:
        at = [r for r in procs if r[0] <= ms]
        return at[-1] if at else procs[0]
    return next((r for r in procs if r[0] >= ms), None)


def _held(reading, pids: set) -> tuple[int, int] | None:
    """(bytes on the card, bytes in host memory) of the processes `pids` name
    — LocalAI's pid of a backend, or of the wrapper above it — in `reading`."""
    if reading is None or not pids:
        return None
    mine = [p for p in reading[1]
            if p.get("ns_pid") in pids or pids.intersection(p.get("ns_ancestors") or ())]
    if not mine:
        return None
    return sum(int(p.get("vram") or 0) for p in mine), sum(int(p.get("host") or 0) for p in mine)


def _rest_of(server: str, model: str) -> int | None:
    """What `model` holds on the card AT REST, where this node knows it: the
    figure the eviction judges "in host memory" against
    (`resident.rest_known`, `model_evict.host_leftovers`)."""
    from app import resident
    return resident.rest_known(server, model, resident._memory_now())


def _state(use: dict, held: tuple[int, int] | None, rest: int | None = None) -> str | None:
    """How the question met the model: parked, cold (not loaded), paged,
    resident; None unread.

    PAGED IS WHAT IS MISSING FROM THE CARD, NEVER WHAT IS IN HOST MEMORY
    (München's rows of 2026-12-11). A model holds host buffers by design: the
    9B chat held 680.9 MB there before and after each of three answers, with
    9,993 MB on the card, unmoved: llama.cpp's input layer, kept in the
    card's pinned host buffer type (its token table, Q4_K [4096, 248320],
    545.6 MiB by the GGUF header), and 103.8 MiB more, not read (most
    likely the host-side compute buffer). Judged by its host bytes (at least PUSHED_OUT_FLOOR), every
    resident chat read "paged", and paging's cost bucket held resident answers.
    So, where its rest is known (`rest`), a model is paged when at least the
    floor of it is missing from the card (half its rest for a model smaller
    than twice the floor). Where the rest is unknown, it is paged as the
    panel says a process is pushed out (`gpu.GpuProcess.pushed_out`): more
    of it in host memory than on the card."""
    from app import gpu
    if use.get("parked"):
        return "parked"
    if use.get("loaded") is False:
        return "cold"
    if held is None:
        return None
    card, host = held
    floor = gpu.GpuProcess.PUSHED_OUT_FLOOR
    if rest:
        return "paged" if rest - card >= min(floor, rest // 2) else "resident"
    return "paged" if host >= floor and host > card else "resident"


def _last_event_of(model: str, before: float, path: Path | None = None) -> list | None:
    """The node's last `models` line naming `model` before `before` (epoch
    seconds): what stopped it — the evictor, the reclaimer, a stop. Read
    from the node's own log (`_node_log`)."""
    con = _node_log(path)
    if con is None:
        return None
    with closing(con):
        row = con.execute("SELECT ts, level, message FROM events WHERE stage = 'models' AND ts <= ? "
                          "AND instr(message, ?) > 0 ORDER BY id DESC LIMIT 1",
                          (int(before) + 1, model)).fetchone()
    return [_iso(row[0]), row[1], row[2]] if row else None


#: THE ADMIN'S QUESTION THIS THREAD WORKS FOR (`current`): the models it asks
#: are noted in its line (`asking`, `answered`). A pool thread gets it through
#: app/cancel.py `carry`, as it gets the cancel token.
_current: contextvars.ContextVar[Trace | None] = contextvars.ContextVar("query_trace", default=None)


@contextmanager
def current(trace: Trace | None) -> Iterator[None]:
    """`trace` is the question this block works for (None: none)."""
    token = _current.set(trace)
    try:
        yield
    finally:
        _current.reset(token)


def now() -> Trace | None:
    return _current.get()


def within(trace: Trace | None, fn, /, *args: Any, **kw: Any) -> Any:
    """`fn(*args, **kw)` working for `trace` — for a pool thread's callable."""
    with current(trace):
        return fn(*args, **kw)


#: the block loads AHEAD of the stage that will ask (`ahead`)
_ahead: contextvars.ContextVar[bool] = contextvars.ContextVar("query_trace_ahead", default=False)


def ahead(fn: Callable[..., Any]) -> Callable[..., Any]:
    """`fn` for a thread that loads AHEAD of a stage (question_card's loads
    ahead and after the search, model_load's load behind its caller): it runs
    working for the question current where `ahead` is called, and its asks are
    noted as made ahead. A plain thread does not inherit a ContextVar, so
    without it those loads were never noted, and the stage's own ask then met
    the model resident (architecture, 2026-12-10). `fn` itself where no
    question is traced."""
    trace = _current.get()
    if trace is None:
        return fn

    def carried(*args: Any, **kw: Any) -> Any:
        token = _ahead.set(True)
        try:
            with current(trace):
                return fn(*args, **kw)
        finally:
            _ahead.reset(token)
    return carried


def asking(url: str | None, model: str | None) -> None:
    """The current question asks `model` at `url` (its first ask is kept).
    Nothing without an admin's question; never raises."""
    t = _current.get()
    if t is None or not url or not model:
        return
    try:
        t.model_asked(url, model, ahead=_ahead.get())
    except Exception:   # noqa: BLE001, S110 — a trace never takes its question down
        pass


def room(url: str | None, model: str | None, outcome: Any, waited_s: float) -> None:
    """The current question's load of `model` met this room decision. Nothing
    without an admin's question; never raises."""
    t = _current.get()
    if t is None or not url or not model:
        return
    try:
        t.model_room(url, model, outcome, waited_s, ahead=_ahead.get())
    except Exception:   # noqa: BLE001, S110 — a trace never takes its question down
        pass


def ready(url: str | None, model: str | None) -> None:
    """A load made AHEAD of its stage returned: `model` is ready
    (`ahead_ready_ms`). Nothing outside a load ahead; never raises."""
    t = _current.get()
    if t is None or not url or not model or not _ahead.get():
        return
    try:
        t.model_ready(url, model)
    except Exception:   # noqa: BLE001, S110 — a trace never takes its question down
        pass


def answered(url: str | None, model: str | None) -> None:
    """`model` at `url` answered the current question (its first answer is
    kept). Nothing without an admin's question; never raises."""
    t = _current.get()
    if t is None or not url or not model:
        return
    try:
        t.model_answered(url, model)
    except Exception:   # noqa: BLE001, S110 — a trace never takes its question down
        pass


#: the traces whose line is not written yet: a process that ends (`ask serve`
#: at the end of its input) writes them first (`flush`)
_live: set[Trace] = set()
_live_lock = threading.Lock()


def flush(timeout: float = 5.0) -> None:
    """Every trace still sampling — its question over — written before the
    process exits (its sampler is a daemon thread, which exit would kill)."""
    with _live_lock:
        live = list(_live)
    deadline = time.monotonic() + timeout
    for t in live:
        t.join(max(0.0, deadline - time.monotonic()))


def start(kind: str, job: str, who: str | None, query: str, *, admin: bool | None = None,
          **kw: Any) -> Trace | None:
    """A trace for an admin's question; None for anyone else (nothing is
    read). `admin`: the viewer's own verdict (auth.admin); None reads it from
    a relay owner's role (`is_admin`)."""
    if not (admin if admin is not None else is_admin(who)):
        return None
    try:
        return Trace(kind, job, str(who), query, **kw)
    except Exception:   # noqa: BLE001 — no trace, the question as before
        return None


def viewer_of(request: Any) -> tuple[str, bool]:
    """(who, admin) of an HTTP request (the auth middleware's viewer)."""
    from app import auth
    v = getattr(getattr(request, "state", None), "viewer", None)
    who = f"{v.role}:{v.name}" if v is not None else "nobody"
    return who, auth.admin(v)


def run(kind: str, who: str, admin: bool, query: str, fn, /, *args: Any, **kw: Any) -> Any:
    """`fn(*args, **kw)`, an admin's traced: its result kept (`hits_of`) and
    an exception recorded, then raised as it was."""
    import secrets
    trace = start(kind, secrets.token_hex(6), who, query, admin=admin)
    if trace is None:
        return fn(*args, **kw)
    try:
        out = within(trace, fn, *args, **kw)
    except BaseException as e:
        trace.end(error=f"{type(e).__name__}: {e}")
        raise
    trace.note(results=hits_of(out), **kind_of(out))
    trace.end()
    return out


_write_lock = threading.Lock()


def write(record: dict, root: Path | None = None) -> Path:
    d = root if root is not None else trace_dir()
    d.mkdir(parents=True, exist_ok=True)
    day = record["started"][:10]
    path = d / f"{day}.jsonl"
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
    with _write_lock:
        fresh = not path.exists()
        with path.open("a+b") as f:
            # a line a full disk cut short is ended first, so this one stays whole
            if f.seek(0, 2) > 0:
                f.seek(-1, 2)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write(line.encode("utf-8"))
        if fresh:
            _prune(d, day)
        _cap(d, path)
    return path


def _cap(d: Path, today: Path) -> None:
    """The oldest days dropped while the traces hold more than MAX_BYTES;
    today's file is never dropped (the line just written is in it)."""
    files = sorted(d.glob("*.jsonl"))
    try:
        total = sum(f.stat().st_size for f in files)
    except OSError:
        return
    for f in files:
        if total <= MAX_BYTES or f == today:
            break
        try:
            size = f.stat().st_size
            f.unlink()
            total -= size
        except OSError:
            pass


def _prune(d: Path, today: str) -> None:
    cut = (_dt.date.fromisoformat(today) - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    for f in d.glob("*.jsonl"):
        if f.stem < cut:
            try:
                f.unlink()
            except OSError:
                pass
