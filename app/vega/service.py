"""VeGa's receipts service (docs/notes/vega.md §2): it takes receipts and run
descriptions from the wrappers, and Louise reads them.

    intake   a unix socket on a dataset both containers mount (LocalAI's,
             where the wrappers run, and louise-vega's, where this runs).
             One JSON object a line each way, canonical JSON (09 §9.1):
               → {"kind": "run", "run_id": …, "run": {driver, engine, weights}}
               → {"kind": "receipt", "id", "run_id", "input_digest", "vector_digest"}
               → {"kind": "receipts", "run_id", "receipts": [{"id", "input_digest",
                  "vector_digest"}, …]}  a VEGA/2 batch's, all held or none
               → {"kind": "tree", "image": …, "tree": {<path>: <entry>, …}}
               → {"kind": "passes", "run_id": …, "ubatch": n, "inputs": n,
                  "over": n, "longest": n, "buckets": {"256": n, …, "more": n}}
               → {"kind": "keeps", "run_id": …, "on_demand": bool, "calls": n,
                  "keyed": n, "busy": n, "failed": n, "canary_failed": n,
                  "told": n, "created": n, "created_ms": n,
                  "gaps": {"1": n, …, "more": n}}
               → {"kind": "load", "model": …, "run_id": …, "pid": n, "since": ms}
                  the load in force, at the load and every LOAD_EVERY_S after
               ← {"ok": true}  or  {"ok": false, "code": …, "error": …}
             A receipt is acknowledged only once it is stored: the wrapper
             returns its vector only after that answer.
    HTTP     read-only:
               GET /vega/receipts?ids=a,b,…   the receipts found; a missing
                                              one is simply absent
               GET /vega/runs/<run_id>        09 §9.12's run object
               GET /vega/trees/<image>        the per-file list that engine
                                              image is the digest of
               GET /vega/passes               each run's input lengths against
                                              its ubatch (below)
               GET /vega/keeps                each run's calls against its
                                              context's keep (below)
               GET /vega/loads?model=<name>   the load in force of a model
                                              (LocalAI's model name),
                                              told within LOAD_FRESH_S; 404
                                              when none is (below)

A RUN IS ACCEPTED ONLY UNDER ITS OWN NAME: `run_id` must be `H` of the
description's canonical JSON (app/vega/runs.py, the one definition), so a run
read here is the run a receipt names. Runs are kept across restarts
(app/vega/store.py's table, VeGa's own file): a calibration statement may be
written long after the answer that named its run (09 §9.12). A receipt naming
a run this service has never been told is refused with `unknown-run`; the
wrapper tells it the run and sends the receipt again.

A TREE IS KEPT UNDER ITS OWN DIGEST, THE SAME WAY: `image` must be `H` of the
list's canonical JSON — the wrapper's `tree_manifest`, what a backend
engine's `image` hashes (09 §9.3) — so the list read back is the one the run
names, and two runs whose `image` differs can be diffed file by file
(vega.md §12: a tree digest once moved with no file changed, and the list it
was computed from no longer existed). One row per distinct tree, megabytes
each, told once per tree by a wrapper; `MAX_LINE` is sized for it.

RECEIPTS ARE KEPT A BOUNDED TIME IN A BOUNDED STORE (`RECEIPT_TTL_S`,
`MAX_RECEIPTS`), in memory: a receipt is read once, seconds after its answer.
One that is gone when Louise asks is a deferral on her side — she embeds
again — never an error on a document. An id is ONE-TIME: the first receipt
for it stands; the same receipt again is acknowledged (a wrapper resending
after a lost answer), a different one for the same id is refused.

AN INPUT COMPUTED IN MORE THAN ONE PASS IS SAID (operator, 2026-11-12: "for
future trimming improvements we should gracefully log when a text is
splitted"). llama.cpp computes an input in passes of its `ubatch`: a causal
model with last-token pooling runs a longer one in several, a non-causal one
refuses it. The wrapper counts every answer's tokens (the backend's own
`prompt_tokens`) against the load's ubatch and tells this service the
totals since the load, in the background — the first input over it at once,
then at most every ten minutes — never in a vector's way. Each message is
the whole count, so a lost one loses nothing. The log says a run's count
only when the inputs over its ubatch grew; `GET /vega/passes` gives every
run's lengths in powers of two, what the next trim is decided on. Kept in
memory: counts since the wrapper's load, not a record.

A CALL THAT MET AN EXPIRED KEEP IS SAID (operator, 2026-11-10: "we can log
expired stay warms for improvement"; docs/notes/idle-context-brief.md §1.3).
A model loaded with `context_on_demand` frees its context once a request's
keep has run out and creates it for the next, and its backend says beside
each Embedding answer whether the context was created for that call. The
wrapper counts, per load: the calls it forwarded (`calls`), those that
carried a keep (`keyed`), those the backend spoke for (`told`) and those it
created the context for (`created`, the backend's own word, with the time
the creations took, `created_ms`); how long the backend had been idle when a
call was sent (`gaps`, by powers of two of a millisecond — LocalAI sends one
text a call, so these are the gaps between two texts) and the calls sent
while it worked (`busy`). And `canary_failed`: the calls refused because the
context created for them did not reproduce the backend's canary — the output
its load's context gave for a fixed input — and was discarded (operator,
2026-11-11: "Add the canary; it must be possible to disable it once we have
the confidence that the architecture is sound"): the count that confidence
is read from, told at once and said in the log every time it grows. It tells
this service the totals since the load,
each message the whole count: BEFORE THE VECTOR GOES OUT for a load's first
call, a call its context was created for and a call that asked for a keep
of 0 — the calls the calibration gate counts its fresh contexts on, so the
count it reads after such an answer is the count as of that answer
(app/engines/run_check.py) — and in the background otherwise, at most every minute
while the count moves. The log says a run's count only when its created
contexts grew; `GET /vega/keeps` gives every run's count. Kept in memory.
Nothing reads it to choose a keep: the keep is RAGE's (app/rage/keep.py).

Nothing here is a secret (invariant 8): receipts are digests and random ids,
runs are what a Codex publishes. The log names runs and refusals, not inputs.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from fastapi import APIRouter, FastAPI, HTTPException, Query

from ..hold.codex import CodexError, canonical_json, digest
from . import runs as runs_mod
from .store import RunStore
from .tag import DIGEST

#: How long a receipt is kept. Louise reads a batch's receipts right after
#: LocalAI answers it — milliseconds to seconds; ten minutes covers a worker
#: that stalls between the two requests, and is short enough that an unread
#: receipt does not linger.
RECEIPT_TTL_S = 600.0
#: How many receipts at most, oldest dropped first. One is about 650 bytes in
#: memory, so this is about 65 MB at worst. The node embeds tens of inputs a
#: second (bge-m3 on the card, 10,700 tokens/s, model-pool-over-localai.md@c572c3b §12), about
#: 21,000 in ten minutes: five times that headroom.
MAX_RECEIPTS = 100_000
#: Longest intake line: a run description is about 2 KB, a receipt 300 bytes,
#: a tree's per-file list megabytes (DAR-legal-it's backend: 44,710 entries,
#: 8.7 MB on 2026-10-12). The socket is the dataset's two containers' alone.
MAX_LINE = 64 << 20
#: What a tree's entry may be (deploy/vega/vega_wrapper.py engine_manifest):
#: a `setting` is the one of vega.json that changes what is embedded (`cuts`)
TREE_TYPES = ("file", "dir", "link", "setting")
#: Most ids one read may ask for: a batch is at most a few hundred inputs.
MAX_IDS = 1024
#: The socket's mode. The access control is the dataset: only LocalAI's
#: container and louise-vega's mount it. Open within it, so the wrappers
#: connect whatever user LocalAI's container runs them as.
SOCKET_MODE = 0o666

_ID = re.compile(r"[0-9a-f]{32}")
RECEIPT_KEYS = ("id", "run_id", "input_digest", "vector_digest")
#: a run's input lengths, in tokens, by the powers of two a ubatch is set to
#: (`passes`): each bucket counts the inputs up to its bound, "more" the rest
PASS_BUCKETS = ("256", "512", "1024", "2048", "4096", "8192", "16384", "32768", "more")
PASSES_KEYS = ("run_id", "ubatch", "inputs", "over", "longest", "buckets")
#: the runs whose counts are kept, the least recently told dropped first
MAX_PASS_RUNS = 256
#: a run's calls by how long its backend had been idle when each was sent
#: (`keeps`): each bucket counts the gaps UNDER its bound in milliseconds,
#: "more" the rest — the scale of app/rage/keep.py's own count
GAP_BUCKETS = tuple(str(2 ** k) for k in range(17)) + ("more",)
KEEPS_COUNTS = ("calls", "keyed", "busy", "failed", "canary_failed", "told", "created",
                "created_ms")
KEEPS_KEYS = ("run_id", "on_demand", *KEEPS_COUNTS, "gaps")
RUN_KEYS = ("driver", "engine", "weights")
#: A LOAD IN FORCE, as its wrapper tells it (docs/09 §9.12, the loads, amended
#: 2026-11-29): the model's NAME, its configuration's `name:` as LocalAI's
#: server gives it to the backend (unique on the node; not its file, which two
#: models with other options can share),
#: the run it was stated under, the backend's process, and when the load was
#: stated (milliseconds since the epoch, the wrapper's clock). Told at the
#: load and every LOAD_EVERY_S while it is in force; SERVED ONLY WHILE FRESH,
#: told within LOAD_FRESH_S, so that a wrapper gone, or one that cannot reach
#: VeGa, leaves no load standing: a reader that finds the same load before
#: and after a batch knows the batch ran under it, and one that finds none
#: defers. In memory: a restarted service knows a load again within
#: LOAD_EVERY_S.
LOAD_KEYS = ("model", "run_id", "pid", "since")
LOAD_EVERY_S = 5.0
LOAD_FRESH_S = 15.0
MAX_LOADS = 1024
UNKNOWN_RUN, CONFLICT, INVALID = "unknown-run", "conflict", "invalid"


class Refused(ValueError):
    """The intake will not take this message. `code` is what the wrapper
    acts on; the message says which rule."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---- the receipts ----------------------------------------------------------------

class ReceiptStore:
    """Receipts by id, each for `ttl_s`, at most `max_receipts`. Every
    receipt lives the same time, so insertion order is expiry order: expiry
    and the bound both drop from the front, O(1) each."""

    def __init__(self, ttl_s: float = RECEIPT_TTL_S, max_receipts: int = MAX_RECEIPTS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s, self.max_receipts, self.clock = ttl_s, max_receipts, clock
        self._items: OrderedDict[str, tuple[float, dict[str, str]]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            self._expire(self.clock())
            return len(self._items)

    def _expire(self, now: float) -> None:
        while self._items:
            expires, _ = next(iter(self._items.values()))
            if expires > now:
                return
            self._items.popitem(last=False)

    def put(self, receipt: Mapping[str, str]) -> bool:
        """True for a new receipt, False for the same one again; Refused
        (`conflict`) for another receipt under an id already taken."""
        r = {k: receipt[k] for k in RECEIPT_KEYS}
        with self._lock:
            now = self.clock()
            self._expire(now)
            held = self._items.get(r["id"])
            if held is not None:
                if held[1] == r:
                    return False
                raise Refused(CONFLICT, "another receipt holds this id: an id is one-time")
            while len(self._items) >= self.max_receipts:
                self._items.popitem(last=False)
            self._items[r["id"]] = (now + self.ttl_s, r)
            return True

    def put_many(self, receipts: Sequence[Mapping[str, str]]) -> int:
        """A VEGA/2 batch's receipts, ALL OR NONE (docs/notes/vega-batch.md):
        every id checked first — the same receipt again is fine, another one
        under a held id, or two of one id in the batch, refuses the whole
        line and stores nothing. Returns how many were new."""
        rs = [{k: r[k] for k in RECEIPT_KEYS} for r in receipts]
        with self._lock:
            now = self.clock()
            self._expire(now)
            seen: dict[str, dict[str, str]] = {}
            for r in rs:
                if r["id"] in seen and seen[r["id"]] != r:
                    raise Refused(CONFLICT, "two receipts of the batch hold one id: an id is "
                                            "one-time")
                seen[r["id"]] = r
                held = self._items.get(r["id"])
                if held is not None and held[1] != r:
                    raise Refused(CONFLICT, "another receipt holds this id: an id is one-time")
            new = 0
            for i, r in seen.items():
                if i in self._items:
                    continue
                while len(self._items) >= self.max_receipts:
                    self._items.popitem(last=False)
                self._items[i] = (now + self.ttl_s, r)
                new += 1
            return new

    def get(self, ids: Iterable[str]) -> list[dict[str, str]]:
        with self._lock:
            self._expire(self.clock())
            found = (self._items.get(i) for i in ids)
            return [dict(item[1]) for item in found if item is not None]


# ---- the runs --------------------------------------------------------------------

class Runs:
    """The run descriptions, kept across restarts in VeGa's own file."""

    def __init__(self, store: RunStore) -> None:
        self.store = store
        self._known: set[str] = set()
        self._lock = threading.Lock()

    def put(self, run_id: Any, run: Any) -> None:
        if not isinstance(run, dict) or set(run) != set(RUN_KEYS):
            raise Refused(INVALID, f"a run is an object of exactly {', '.join(RUN_KEYS)}")
        if not isinstance(run["engine"], dict) or not isinstance(run["driver"], str):
            raise Refused(INVALID, "a run's engine is an object and its driver a string")
        if not isinstance(run["weights"], str) or not DIGEST.fullmatch(run["weights"]):
            raise Refused(INVALID, "a run's weights are a digest, sha256:<64 hex>")
        try:
            computed = runs_mod.run_id(run)
        except (CodexError, UnicodeEncodeError, TypeError) as e:
            raise Refused(INVALID, f"the run has no canonical form: {e}") from None
        if run_id != computed:
            raise Refused(INVALID, "run_id is not H of the run's canonical JSON (09 §9.12)")
        self.store.put(computed, run)
        with self._lock:
            self._known.add(computed)

    def known(self, run_id: str) -> bool:
        with self._lock:
            if run_id in self._known:
                return True
        if self.store.get(run_id) is None:
            return False
        with self._lock:
            self._known.add(run_id)
        return True

    def get(self, run_id: str) -> dict[str, Any] | None:
        return self.store.get(run_id)

    def put_tree(self, image: Any, tree: Any) -> None:
        """The per-file list `image` is the digest of, taken only under its own
        digest: `image` must be `H` of the list's canonical JSON, the one
        definition the wrapper's `tree_digest` uses (09 §9.3)."""
        if not isinstance(image, str) or not DIGEST.fullmatch(image):
            raise Refused(INVALID, "a tree's image is a digest, sha256:<64 hex>")
        if not isinstance(tree, dict) or not tree:
            raise Refused(INVALID, "a tree is a non-empty object of path: entry")
        for path, entry in tree.items():
            if not isinstance(entry, dict) or entry.get("type") not in TREE_TYPES:
                raise Refused(INVALID, f"a tree entry is an object whose type is one of "
                                       f"{', '.join(TREE_TYPES)} ({path!r} is not)")
        try:
            computed = digest(canonical_json(tree))
        except (CodexError, UnicodeEncodeError, TypeError) as e:
            raise Refused(INVALID, f"the tree has no canonical form: {e}") from None
        if image != computed:
            raise Refused(INVALID, "image is not H of the tree's canonical JSON: this is not "
                                   "the list that digest names (09 §9.3)")
        self.store.put_tree(computed, canonical_json(tree))

    def get_tree(self, image: str) -> dict[str, Any] | None:
        raw = self.store.get_tree(image)
        return json.loads(raw) if raw is not None else None


# ---- the input lengths, against each run's ubatch ---------------------------------

class Passes:
    """Each run's input lengths since its wrapper loaded it (the module's
    "AN INPUT COMPUTED IN MORE THAN ONE PASS"), the latest count per run."""

    def __init__(self, max_runs: int = MAX_PASS_RUNS, clock: Callable[[], float] = time.time) -> None:
        self.max_runs, self.clock = max_runs, clock
        self._runs: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._lock = threading.Lock()

    def put(self, msg: Mapping[str, Any]) -> str | None:
        """Takes a count; returns the line to log where the inputs over the
        ubatch grew, else None."""
        if set(msg) != {"kind", *PASSES_KEYS}:
            raise Refused(INVALID, f"a passes message is exactly kind, {', '.join(PASSES_KEYS)}")
        if not isinstance(msg["run_id"], str) or not DIGEST.fullmatch(msg["run_id"]):
            raise Refused(INVALID, "a passes message's run_id is a digest, sha256:<64 hex>")
        for k in ("ubatch", "inputs", "over", "longest"):
            v = msg[k]
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise Refused(INVALID, f"a passes message's {k} is a whole number")
        b = msg["buckets"]
        if (not isinstance(b, dict) or set(b) != set(PASS_BUCKETS)
                or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in b.values())):
            raise Refused(INVALID, f"a passes message's buckets are exactly {', '.join(PASS_BUCKETS)}, "
                                   f"whole numbers")
        if msg["over"] > msg["inputs"] or sum(b.values()) != msg["inputs"]:
            raise Refused(INVALID, "a passes message's buckets add up to its inputs, and over is "
                                   "at most its inputs")
        row = {k: msg[k] for k in PASSES_KEYS} | {"buckets": dict(b), "at": int(self.clock())}
        with self._lock:
            before = self._runs.pop(row["run_id"], None)
            self._runs[row["run_id"]] = row
            while len(self._runs) > self.max_runs:
                self._runs.popitem(last=False)
        # a count below the last is a new load of the same run: counted afresh
        grew = row["over"] - (before["over"] if before and before["inputs"] <= row["inputs"] else 0)
        if grew <= 0:
            return None
        u = row["ubatch"]
        passes = -(-row["longest"] // u) if u else 0
        return (f"[vega] run {row['run_id'][7:19]}…: {row['over']:,} of {row['inputs']:,} input(s) "
                f"since its load over its ubatch of {u:,} tokens, computed in more than one pass "
                f"(+{grew:,}; the longest {row['longest']:,} tokens, {passes} passes) — GET /vega/passes")

    def get(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in reversed(self._runs.values())]


# ---- the calls against each run's keep ----------------------------------------------

class Keeps:
    """Each run's Embedding calls against its context's keep since its wrapper
    loaded it (the module's "A CALL THAT MET AN EXPIRED KEEP"), the latest
    count per run."""

    def __init__(self, max_runs: int = MAX_PASS_RUNS, clock: Callable[[], float] = time.time) -> None:
        self.max_runs, self.clock = max_runs, clock
        self._runs: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._lock = threading.Lock()

    def put(self, msg: Mapping[str, Any]) -> str | None:
        """Takes a count; returns the line to log where the calls whose
        context was created for them grew, else None."""
        if set(msg) != {"kind", *KEEPS_KEYS}:
            raise Refused(INVALID, f"a keeps message is exactly kind, {', '.join(KEEPS_KEYS)}")
        if not isinstance(msg["run_id"], str) or not DIGEST.fullmatch(msg["run_id"]):
            raise Refused(INVALID, "a keeps message's run_id is a digest, sha256:<64 hex>")
        if not isinstance(msg["on_demand"], bool):
            raise Refused(INVALID, "a keeps message's on_demand is true or false")
        for k in KEEPS_COUNTS:
            v = msg[k]
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise Refused(INVALID, f"a keeps message's {k} is a whole number")
        g = msg["gaps"]
        if (not isinstance(g, dict) or set(g) != set(GAP_BUCKETS)
                or any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in g.values())):
            raise Refused(INVALID, f"a keeps message's gaps are exactly {', '.join(GAP_BUCKETS)}, "
                                   f"whole numbers")
        if (msg["busy"] + sum(g.values()) != msg["calls"] or msg["keyed"] > msg["calls"]
                or not msg["created"] <= msg["told"] <= msg["calls"]
                or (msg["created_ms"] and not msg["created"])
                or msg["canary_failed"] > msg["failed"]):
            raise Refused(INVALID, "a keeps message's gaps and busy calls add up to its calls, "
                                   "its keyed and told calls are at most its calls, its "
                                   "created ones at most its told ones, and its canary "
                                   "failures at most its failed calls")
        row = {k: msg[k] for k in KEEPS_KEYS} | {"gaps": dict(g), "at": int(self.clock())}
        with self._lock:
            before = self._runs.pop(row["run_id"], None)
            self._runs[row["run_id"]] = row
            while len(self._runs) > self.max_runs:
                self._runs.popitem(last=False)
        # a count below the last is a new load of the same run: counted afresh
        same_load = bool(before) and before["calls"] <= row["calls"] and \
            before["failed"] <= row["failed"]
        notes = []
        discarded = row["canary_failed"] - (before["canary_failed"] if same_load else 0)
        if discarded > 0:
            notes.append(
                f"[vega] run {row['run_id'][7:19]}…: A CONTEXT DID NOT REPRODUCE ITS CANARY — "
                f"{row['canary_failed']:,} discarded since its load (+{discarded:,}), against "
                f"{row['created']:,} created and used; each call was refused and can be asked "
                f"again. An engine that does this does not reproduce itself on a new context "
                f"(invariant 12) — GET /vega/keeps")
        grew = row["created"] - (before["created"] if same_load else 0)
        if grew > 0:
            notes.append(
                f"[vega] run {row['run_id'][7:19]}…: {row['created']:,} of {row['calls']:,} call(s) "
                f"since its load met an expired keep: the context was created for each "
                f"(+{grew:,}; {row['created_ms'] / row['created']:,.0f} ms a creation on average; "
                f"{row['busy']:,} call(s) sent while the backend worked) — GET /vega/keeps")
        return "\n".join(notes) or None

    def get(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) | {"gaps": dict(r["gaps"])} for r in reversed(self._runs.values())]


# ---- the loads in force -------------------------------------------------------------

class Loads:
    """Each model's load in force, the last told, served while fresh."""

    def __init__(self, fresh_s: float = LOAD_FRESH_S, max_loads: int = MAX_LOADS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.fresh_s, self.max_loads, self.clock = fresh_s, max_loads, clock
        self._loads: "OrderedDict[str, tuple[float, dict[str, Any]]]" = OrderedDict()
        self._lock = threading.Lock()

    def put(self, msg: Mapping[str, Any]) -> None:
        if set(msg) != {"kind", *LOAD_KEYS}:
            raise Refused(INVALID, f"a load message is exactly kind, {', '.join(LOAD_KEYS)}")
        model = msg["model"]
        if not isinstance(model, str) or not model or len(model) > 4096:
            raise Refused(INVALID, "a load's model is the model's name in LocalAI, 1 to 4096 characters")
        if not isinstance(msg["run_id"], str) or not DIGEST.fullmatch(msg["run_id"]):
            raise Refused(INVALID, "a load's run_id is a digest, sha256:<64 hex>")
        for k in ("pid", "since"):
            v = msg[k]
            if not isinstance(v, int) or isinstance(v, bool) or v < (1 if k == "pid" else 0):
                raise Refused(INVALID, f"a load's {k} is a whole number{' above 0' if k == 'pid' else ''}")
        row = {k: msg[k] for k in LOAD_KEYS}
        with self._lock:
            self._loads.pop(model, None)
            self._loads[model] = (self.clock(), row)
            while len(self._loads) > self.max_loads:
                self._loads.popitem(last=False)

    def get(self, model: str) -> dict[str, Any] | None:
        with self._lock:
            held = self._loads.get(model)
            if held is None or self.clock() - held[0] > self.fresh_s:
                return None
            return dict(held[1])


# ---- the intake -----------------------------------------------------------------

def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise Refused(INVALID, f"the message repeats the key {k!r}")
        out[k] = v
    return out


def _no_float(text: str) -> Any:
    raise Refused(INVALID, "a number that is not an integer (09 §9.1)")


def _receipt(msg: dict[str, Any]) -> dict[str, str]:
    if set(msg) != {"kind", *RECEIPT_KEYS}:
        raise Refused(INVALID, f"a receipt is exactly kind, {', '.join(RECEIPT_KEYS)}")
    if not isinstance(msg["id"], str) or not _ID.fullmatch(msg["id"]):
        raise Refused(INVALID, "a receipt's id is 32 lowercase hexadecimal digits")
    for k in ("run_id", "input_digest", "vector_digest"):
        if not isinstance(msg[k], str) or not DIGEST.fullmatch(msg[k]):
            raise Refused(INVALID, f"a receipt's {k} is a digest, sha256:<64 hex>")
    return {k: msg[k] for k in RECEIPT_KEYS}


#: a VEGA/2 batch's receipts line: one run, at most this many receipts (the
#: tag's own bound, app/vega/tag.py MAX_ITEMS; a test holds the two equal)
MAX_BATCH_RECEIPTS = 1024
BATCH_RECEIPT_KEYS = ("id", "input_digest", "vector_digest")


def _receipts(msg: dict[str, Any]) -> list[dict[str, str]]:
    """The receipts of a `receipts` line, each with the line's run."""
    if set(msg) != {"kind", "run_id", "receipts"}:
        raise Refused(INVALID, "a receipts line is exactly kind, run_id, receipts")
    if not isinstance(msg["run_id"], str) or not DIGEST.fullmatch(msg["run_id"]):
        raise Refused(INVALID, "a receipts line's run_id is a digest, sha256:<64 hex>")
    items = msg["receipts"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH_RECEIPTS:
        raise Refused(INVALID, f"a receipts line carries 1 to {MAX_BATCH_RECEIPTS} receipts")
    out = []
    for r in items:
        if not isinstance(r, dict) or set(r) != set(BATCH_RECEIPT_KEYS):
            raise Refused(INVALID, f"a batch receipt is exactly {', '.join(BATCH_RECEIPT_KEYS)}")
        out.append(_receipt({"kind": "receipt", "run_id": msg["run_id"], **r}))
    return out


def handle(line: bytes, receipts: ReceiptStore, runs: Runs, passes: Passes | None = None,
           notes: list[str] | None = None, keeps: Keeps | None = None,
           loads: Loads | None = None) -> dict[str, Any]:
    """One intake message, one answer. The answer to a receipt is `ok` only
    once it is stored. `notes` collects what a message has the log say."""
    try:
        try:
            msg = json.loads(line, object_pairs_hook=_no_duplicates, parse_float=_no_float,
                             parse_constant=_no_float)
        except UnicodeDecodeError:
            raise Refused(INVALID, "the message is not UTF-8") from None
        except Refused:
            raise
        except ValueError as e:
            raise Refused(INVALID, f"the message is not JSON: {e}") from None
        if not isinstance(msg, dict):
            raise Refused(INVALID, "a message is a JSON object")
        kind = msg.get("kind")
        if kind == "run":
            if set(msg) != {"kind", "run_id", "run"}:
                raise Refused(INVALID, "a run message is exactly kind, run_id, run")
            runs.put(msg["run_id"], msg["run"])
        elif kind == "receipt":
            r = _receipt(msg)
            if not runs.known(r["run_id"]):
                raise Refused(UNKNOWN_RUN, "the receipt names a run this service was never "
                                           "told: send the run first")
            receipts.put(r)
        elif kind == "receipts":
            rs = _receipts(msg)
            if not runs.known(msg["run_id"]):
                raise Refused(UNKNOWN_RUN, "the receipts name a run this service was never "
                                           "told: send the run first")
            receipts.put_many(rs)
        elif kind == "tree":
            if set(msg) != {"kind", "image", "tree"}:
                raise Refused(INVALID, "a tree message is exactly kind, image, tree")
            runs.put_tree(msg["image"], msg["tree"])
        elif kind == "passes" and passes is not None:
            if not runs.known(str(msg.get("run_id"))):
                raise Refused(UNKNOWN_RUN, "the count names a run this service was never told: "
                                           "send the run first")
            note = passes.put(msg)
            if note and notes is not None:
                notes.append(note)
        elif kind == "keeps" and keeps is not None:
            if not runs.known(str(msg.get("run_id"))):
                raise Refused(UNKNOWN_RUN, "the count names a run this service was never told: "
                                           "send the run first")
            note = keeps.put(msg)
            if note and notes is not None:
                notes.append(note)
        elif kind == "load" and loads is not None:
            if not runs.known(str(msg.get("run_id"))):
                raise Refused(UNKNOWN_RUN, "the load names a run this service was never told: "
                                           "send the run first")
            loads.put(msg)
        else:
            # the wrapper reads "kind is run, receipt" as a service that does
            # not take a count (or a load), and stops sending it
            raise Refused(INVALID, "a message's kind is run, receipt, receipts, tree, passes, keeps "
                                   "or load")
    except Refused as e:
        return {"ok": False, "code": e.code, "error": str(e)}
    return {"ok": True}


def answer_line(reply: Mapping[str, Any]) -> bytes:
    return canonical_json(dict(reply)) + b"\n"


def say(line: str) -> None:
    """A log line, written NOW (München, 2026-11-11). The service's stdout
    is a pipe, so a plain `print` is block-buffered: `docker logs -t`
    stamped a gate's last ~35 "met an expired keep" lines with the time the
    next gate filled the buffer, and legi's window seemed to stop at 265
    creations of its 300. The log read as a time series is the first
    benchmark (CLAUDE.md): every line carries the time it was said."""
    print(line, flush=True)


class Intake:
    """The unix socket the wrappers write to. A stale socket file from a
    previous run is replaced; any other file at the path is refused."""

    def __init__(self, path: Path, receipts: ReceiptStore, runs: Runs, *,
                 log: Callable[[str], None] = say, passes: Passes | None = None,
                 keeps: Keeps | None = None, loads: Loads | None = None) -> None:
        self.path, self.receipts, self.runs, self.log = Path(path), receipts, runs, log
        self.passes, self.keeps, self.loads = passes, keeps, loads
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            mode = self.path.lstat().st_mode
        except FileNotFoundError:
            mode = None
        if mode is not None:
            if not stat.S_ISSOCK(mode):
                raise RuntimeError(f"{self.path} exists and is not a socket; VeGa will not "
                                   f"replace it")
            self.path.unlink()
        self._server = await asyncio.start_unix_server(self._client, path=str(self.path),
                                                       limit=MAX_LINE)
        os.chmod(self.path, SOCKET_MODE)
        self.log(f"[vega] intake on {self.path}")

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        try:
            if stat.S_ISSOCK(self.path.lstat().st_mode):
                self.path.unlink()
        except OSError:
            pass

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    writer.write(answer_line({"ok": False, "code": INVALID,
                                              "error": f"a line is at most {MAX_LINE} bytes"}))
                    await writer.drain()
                    return
                if not line:
                    return
                notes: list[str] = []
                reply = handle(line, self.receipts, self.runs, self.passes, notes, self.keeps,
                               self.loads)
                for note in notes:
                    self.log(note)
                if not reply["ok"]:
                    self.log(f"[vega] intake refused a message ({reply['code']}): "
                             f"{reply['error']}")
                writer.write(answer_line(reply))
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()


# ---- the read-only HTTP API ------------------------------------------------------

def router(receipts: ReceiptStore, runs: Runs, passes: Passes | None = None,
           keeps: Keeps | None = None, loads: Loads | None = None) -> APIRouter:
    api = APIRouter()

    @api.get("/vega/loads")
    def read_load(model: str = Query("")) -> dict[str, Any]:
        if not model:
            raise HTTPException(400, "model is the model's name in LocalAI (its configuration's name:)")
        load = loads.get(model) if loads is not None else None
        if load is None:
            raise HTTPException(404, f"no load of this model was told in the last "
                                     f"{LOAD_FRESH_S:g} s")
        return load

    @api.get("/vega/keeps")
    def read_keeps() -> dict[str, Any]:
        return {"buckets": list(GAP_BUCKETS), "runs": keeps.get() if keeps is not None else []}

    @api.get("/vega/passes")
    def read_passes() -> dict[str, Any]:
        return {"buckets": list(PASS_BUCKETS), "runs": passes.get() if passes is not None else []}

    @api.get("/vega/receipts")
    def read_receipts(ids: str = Query("")) -> dict[str, Any]:
        wanted = [i for i in ids.split(",") if i]
        if not wanted or len(wanted) > MAX_IDS:
            raise HTTPException(400, f"ids is a comma-separated list of 1 to {MAX_IDS} ids")
        bad = sum(1 for i in wanted if not _ID.fullmatch(i))
        if bad:
            raise HTTPException(400, f"{bad} of the ids are not 32 lowercase hexadecimal "
                                     f"digits")
        return {"receipts": receipts.get(wanted)}

    @api.get("/vega/runs/{run_id}")
    def read_run(run_id: str) -> dict[str, Any]:
        run = runs.get(run_id) if DIGEST.fullmatch(run_id) else None
        if run is None:
            raise HTTPException(404, "VeGa was never told this run")
        return run

    @api.get("/vega/trees/{image}")
    def read_tree(image: str) -> dict[str, Any]:
        tree = runs.get_tree(image) if DIGEST.fullmatch(image) else None
        if tree is None:
            raise HTTPException(404, "VeGa was never told this tree's file list")
        return tree

    return api


def create_app(receipts: ReceiptStore, runs: Runs, intake: Intake | None,
               passes: Passes | None = None, keeps: Keeps | None = None,
               loads: Loads | None = None) -> FastAPI:
    """The service on its own (`python -m app.vega`); louise-vega mounts
    `router` and starts an `Intake` in its own app instead."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if intake is not None:
            await intake.start()
        try:
            yield
        finally:
            if intake is not None:
                await intake.close()

    app = FastAPI(title="VeGa", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.include_router(router(receipts, runs, passes if passes is not None else
                              (intake.passes if intake is not None else None),
                              keeps if keeps is not None else
                              (intake.keeps if intake is not None else None),
                              loads if loads is not None else
                              (intake.loads if intake is not None else None)))

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "receipts": len(receipts)}

    return app
