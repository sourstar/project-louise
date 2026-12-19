"""THE GATE IS PER EMBEDDER (operator, 2026-12-05, verbatim: "The gate is per
embedder, not per collection"; 2026-12-06, after an engine swap gated the
same Nemotron run once per collection again: "you delete any trace of the
per collection gating"). 03 §3.3.

A gate asks the RUN — one set of weights on one engine, card and driver (09
§9.12) — and an EXACT run gives back its own bytes for the same request,
across loads, contexts and orders: that is what its exact statement says,
measured (invariant 12). So what a run answered to a request is what it
answers to that request again, whichever collection asks. This module keeps
those answers on the node, per run, keyed by the request as it is sent: the
inputs as cut (with their instruction, where the space prefixes one), the
model they are sent to, the window a token cut names, the endpoint's api. Everything a space does after
the answer — the cut to its width (`keep`), its normalisation, its reference,
its tolerance, its sample, its CPU comparison — is arithmetic, done by its
own gate on the same bytes.

The first gate of a run on the node measures it in full and RECORDS every
answer. Every other space's gate of that run SERVES them (`session(serve=
True)`), as `runs.carrier` allows: another collection's exact statement of the
same run and role, on the same set, over a window at least as long. A request
the run never answered — a form no gated space sends — goes to the encoder,
and is recorded in turn. What is never served:
  - a request with several inputs, unless the run's statement says it is
    batch-invariant (`batches`): only then is a batch's answer each input's;
  - the park cycles' asks (`live`): their point is what the model answers
    after a park, now;
  - a request from another thread (the batching's lanes): concurrency is
    measured as it is contributed, never served.

DERIVED DATA (invariant 6): re-creatable by asking the run again, kept under
`LOUISE_CACHE_DIR` when the node names one (`app/store/derived.py`, kind
`gate-answers`), else beside the collections. Never exchanged: a peer's run
is its own. A run's answers are a few MB (512 vectors and the probes).

STANDARD, WRITTEN DOWN (CLAUDE.md, do not reinvent the wheel): this is a
content-addressed memo of a pure function (the exact run), the pattern of
HTTP's own cache keyed on the request (RFC 9111 §2) — kept here as files named
by the request's digest, since the requests are POSTs no HTTP cache stores
and the key is the run, which the request does not carry.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import math
import os
import struct
import threading
from array import array
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.store import derived

KIND = "gate-answers"
_MAGIC = b"LGA1"


def where(root: Path) -> Path:
    """The node's kept answers: the fast cache's when one is named, else
    beside the collections (`derived.BESIDE`, which no collection walk enters)."""
    placed = derived.place(KIND, Path(root))
    return placed if placed is not None else Path(root) / derived.BESIDE / KIND


def request_key(inputs: Sequence[Any], *, api: str, window: int | None, model: str = "") -> str:
    """The request as it is sent, hashed: its inputs (a text, or a pair as a
    two-item list), the model it names, the api that frames them, and the
    window a token cut names. The model is the EMBEDDER the request is sent
    to: every collection on it sends the same name, so its answers are
    shared; a document and a query side that name two models on one run are
    never answered with each other's vectors."""
    body = {"api": api, "window": window, "model": model or "",
            "inputs": [_input_form(t) for t in inputs]}
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _input_form(t: Any) -> Any:
    """An input as the key names it: a text as itself, a pair as a two-item
    list (both byte-identical to the keys kept before figures), a figure
    (`vega.tag.Image`) as its text and the sha256 of its PNG bytes."""
    if isinstance(t, str):
        return t
    png = getattr(t, "png", None)
    if isinstance(png, (bytes, bytearray)):
        return {"text": getattr(t, "text", ""),
                "png": "sha256:" + hashlib.sha256(bytes(png)).hexdigest()}
    return list(t)


def _run_dir(root: Path, run_id: str) -> Path:
    return where(root) / run_id.split(":", 1)[-1][:32]


def _pack(vectors: Sequence[Sequence[float]]) -> bytes:
    dim = len(vectors[0]) if vectors else 0
    flat = array("d")
    for v in vectors:
        flat.extend(float(x) for x in v)
    return _MAGIC + struct.pack("<II", len(vectors), dim) + flat.tobytes()


def _unpack(raw: bytes) -> list[list[float]] | None:
    if raw[:4] != _MAGIC or len(raw) < 12:
        return None
    n, dim = struct.unpack("<II", raw[4:12])
    flat = array("d")
    flat.frombytes(raw[12:])
    if len(flat) != n * dim:
        return None
    return [list(flat[i * dim:(i + 1) * dim]) for i in range(n)]


def read(root: Path, run_id: str, key: str) -> list[list[float]] | None:
    try:
        return _unpack((_run_dir(root, run_id) / f"{key}.bin").read_bytes())
    except OSError:
        return None


def write(root: Path, run_id: str, key: str, vectors: Sequence[Sequence[float]]) -> None:
    """The first answer kept wins: an exact run's later answers are the same
    bytes, and a run that is not exact is never served from here."""
    d = _run_dir(root, run_id)
    p = d / f"{key}.bin"
    if p.exists():
        return
    d.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}")
    tmp.write_bytes(_pack(vectors))
    os.replace(tmp, p)


@dataclass
class Session:
    """One gate's use of the kept answers, for one run."""
    root: Path
    run_id: str
    serve: bool                 # answers may be taken from here (`runs.carrier` found the run exact)
    batches: bool = False       # a several-input request too (its statement: batch-invariant)
    thread: int = field(default_factory=threading.get_ident)
    served: int = 0
    asked: int = 0
    suspended: int = 0
    #: this thread's answers that found one already kept for the same request:
    #: byte for byte the same, or not (a check's tripwire, `run_check.check_answers`)
    same: int = 0
    differed: int = 0

    def lookup(self, inputs: Sequence[Any], *, api: str, window: int | None,
               model: str = "") -> list[list[float]] | None:
        if (not self.serve or self.suspended or threading.get_ident() != self.thread
                or (len(inputs) > 1 and not self.batches)):
            return None
        got = read(self.root, self.run_id, request_key(inputs, api=api, window=window, model=model))
        if got is None or len(got) != len(inputs):
            return None
        self.served += 1
        return got

    def record(self, inputs: Sequence[Any], vectors: Sequence[Sequence[float]], runs: set, *,
               api: str, window: int | None, model: str = "") -> None:
        """Kept only when this request's every answer came from the session's
        run, whole and finite. One that finds an answer already kept for the
        same request is compared with it, byte for byte (`same`, `differed`):
        the first kept still wins."""
        mine = threading.get_ident() == self.thread
        if mine:
            self.asked += 1
        if (runs != {self.run_id} or len(vectors) != len(inputs)
                or any(not v or not all(math.isfinite(x) for x in v) for v in vectors)):
            return
        key = request_key(inputs, api=api, window=window, model=model)
        if mine:
            try:
                before = (_run_dir(self.root, self.run_id) / f"{key}.bin").read_bytes()
            except OSError:
                before = None
            if before is not None:
                if before == _pack(vectors):
                    self.same += 1
                else:
                    self.differed += 1
                return
        try:
            write(self.root, self.run_id, key, vectors)
        except OSError:          # an answer not kept is asked again: never a gate's failure
            pass


_current: contextvars.ContextVar[Session | None] = contextvars.ContextVar("gate_answers", default=None)


def current() -> Session | None:
    return _current.get()


@contextlib.contextmanager
def session(root: Path, run_id: str, *, serve: bool, batches: bool = False) -> Iterator[Session]:
    s = Session(root=Path(root), run_id=run_id, serve=serve, batches=batches)
    token = _current.set(s)
    try:
        yield s
    finally:
        _current.reset(token)


@contextlib.contextmanager
def live() -> Iterator[None]:
    """Nothing served inside: what is asked here is asked of the model now
    (the park cycles). Still recorded."""
    s = _current.get()
    if s is None:
        yield
        return
    s.suspended += 1
    try:
        yield
    finally:
        s.suspended -= 1
