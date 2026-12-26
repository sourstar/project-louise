"""Which runs this peer has validated, and the check that guards a write —
docs/03-checking.md §3.3 (dd9bef4); docs/09-formats.md §9.12.

    Validate once; then every answer says which run gave it.

A pass validates a RUN: one engine as it was actually launched — the image
by its running digest, the weights, the exact arguments and environment, the
device, its driver. The endpoint states that identity with every answer:
in a `Louise-Run` header (09 §9.12), or, for an `api = "vega"` encoder, in
the receipt VeGa's wrapper computes from what LocalAI launched. So
what keeps later work honest is not a test repeated during the work:

  - a vector is written ONLY if the answer that carried it names a run with
    a passing statement for the space — checked on every answer, before the
    write. Nothing unvalidated is ever stored, so stored vectors carry no
    mark of their run;
  - an answer from a run not yet validated is not written — a DEFERRAL,
    never an error on a document — and the gate runs against that run at
    once; if it passes, work resumes under it;
  - an endpoint that states no run identity cannot be held to a validated
    run: a peer may search with it and writes nothing through it.

THIS APPLIES FROM CODEX VERSION 3 (`applies`). A version-2 collection's
statement names an image, not a run (09 §9.12, version 1 of the body), and
every collection the node held when this landed is version 2 or legacy: they
keep the single `state/calibration.json` they have, and nothing here touches
them.

ONE STATEMENT PER RUN AND ROLE, under `state/calibration/` (07 §7.3: "keeps
its signed statement in `state/calibration/`, one per run. A failure is kept
too, so the run is not retried against the same set"). Read through
`embedder.read_statement`, which VERIFIES the envelope: the whole value of
the gate is that it cannot be satisfied by writing a file that says pass.

A SIGNATURE IS NOT ENOUGH: IT MUST BE THIS NODE'S (operator, 2026-09-28).
An envelope verifies under the key written inside it, so a file signed by
any key at all verifies. A statement counts only when its `key` is the
`signer` the caller names — this node's own public key, the one that signs
its statements when a gate passes. Any other is ignored, and named by
`foreign`, so that a validation cannot be planted in `state/` with a key
made for the purpose.

A KEPT STATEMENT IS RE-CHECKED ONCE PER PROCESS (`recheck`): the first time
it is relied on after start, the sixteen texts it says it sampled are
embedded again by the run it names and compared with the reference, as the
gate compared them. A statement that fails is `set_aside` and the run is
gated from scratch. Validations stay valid across restarts; this re-checks
the evidence they carry, it does not repeat the gate.

Like the rest of `app/hold/`, this module does no embedding: the callers
inject it. It does one HTTP GET, to ask the platform what a run stands for.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

from . import embedder as emb
from .codex import ENGINE_VERSION, Codex, CodexError, canonical_json, digest

RUN_HEADER = "Louise-Run"
ROLES = emb.ROLES          # document, query, and figures (09 §9.12, 2026-12-13)


class RunRefused(CodexError):
    """The endpoint states no run: nothing is written through it (03 §3.3).
    A refusal — exit 2 — and never a deferral: waiting does not change what
    the endpoint is."""


class CarryRefused(Exception):
    """A gate that carried the run's measurements (`carrier`) found its
    own answers not the run's bytes — the sixteen reversed, or a batch within
    the near-exact bound — so nothing carried describes them. Nothing is
    kept; the caller measures the run in full for this collection."""


class RunUnvalidated(CodexError):
    """An answer named a run with no passing statement for this space. A
    DEFERRAL: nothing is written, the gate runs against that run, and work
    resumes under it if it passes. `run_id` is the run; `failed` says the
    gate has already run against it and it did not pass."""

    def __init__(self, message: str, run_id: str, *, failed: bool = False) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.failed = failed


def applies(codex: Codex) -> bool:
    return codex.version >= ENGINE_VERSION


# ---- the statements kept ------------------------------------------------------

def directory(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / "calibration"


def path_for(root: Path, name: str, run_id: str, role: str = "document") -> Path:
    if role not in ROLES:
        raise CodexError(f"role is one of {', '.join(ROLES)}, got {role!r}")
    return directory(root, name) / f"{role}-{run_id.split(':', 1)[-1][:16]}.json"


def _batching_file(root: Path, name: str) -> Path:
    return directory(root, name).parent / "gate-batching.json"


def record_batching(root: Path, name: str, role: str, run_id: str, measured: dict[str, int]) -> None:
    """The batching the gate's `contribute` pass measured `run_id` at — the
    node's EMBED_BATCH, EMBED_CONCURRENCY and the recipe's lanes. LOCAL, not
    in the statement (no wire change): a statement's `batch_invariant` says
    only "as this peer contributed then", and on a node at EMBED_BATCH=1 that
    was one text a request — no evidence for a batch (2026-10-30)."""
    _record(_batching_file(root, name), f"{role}:{run_id}", {k: int(v) for k, v in measured.items()})


def batching_measured(root: Path, name: str, role: str, run_id: str) -> dict[str, int] | None:
    try:
        got = json.loads(_batching_file(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got.get(f"{role}:{run_id}")


def _covers(measured: dict[str, int] | None, contributes: dict[str, int]) -> bool:
    return measured is not None and all(int(measured.get(k, 0)) >= int(v)
                                        for k, v in contributes.items())


def batching_for_space(root: Path, name: str, codex: Codex, role: str, run_id: str,
                       contributes: dict[str, int], *, signer: str | None) -> dict[str, int] | None:
    """The batching `run_id` was gated at, for THIS SPACE: this collection's
    own record, else the record of another collection of the space on this
    peer that holds a statement for the run and was gated at a batching that
    covers `contributes` — copied into this collection's own record, as its
    statement is (`statements_for_space`: one borrowed is one kept).

    THE GATE RUNS ONCE PER (space, run) — the batching record too (2026-11-12,
    the operator: "Leggi encoder is the same normattiva nemo encoding"):
    legi's statement was borrowed from normattiva-nemo's, but its batching
    was read from legi's own file alone, found missing, and the full gate ran
    again for 11 minutes on a run that space had validated the day before."""
    own = batching_measured(root, name, role, run_id)
    if _covers(own, contributes):
        return own
    for other in _others(root, name):
        theirs = batching_measured(root, other, role, run_id)
        if not _covers(theirs, contributes):
            continue
        if run_id not in statements(root, other, codex, role, signer=signer):
            continue                    # a record without the space's statement for the run
        record_batching(root, name, role, run_id, theirs)
        return theirs
    return own


def _contexts_file(root: Path, name: str) -> Path:
    return directory(root, name).parent / "gate-contexts.json"


def record_contexts(root: Path, name: str, role: str, run_id: str, *, contexts: int,
                    closest: float, at: str, origin: dict[str, Any] | None = None) -> None:
    """THE FRESH-CONTEXT PASS, COUNTED (München, 2026-11-11: "I can't confirm
    that the 300-fresh-context pass ran"). How many contexts of their own the
    gate's probes were asked on — every one the engine's own count of a
    creation (`embedder.fresh_contexts`) — and the closest an answer came to
    the same text's first (1.0: every one the same bytes), for a run that
    creates its context per request. LOCAL, as the batching is (no wire
    change): the statement says only how far apart the run's answers came,
    loads and contexts together (`load_variation`). Read by `hold embedder
    check`'s report and `contexts_measured`. `/vega/keeps` cannot answer it
    afterwards: its counts start again at every load, and the gate reloads.
    `origin`: the collection whose gate counted them, when they were carried
    (`carrier`)."""
    _record(_contexts_file(root, name), f"{role}:{run_id}",
            {"contexts": int(contexts), "closest": float(closest), "at": at,
             **({} if origin is None else {"from": origin})})


def contexts_measured(root: Path, name: str, role: str, run_id: str) -> dict[str, Any] | None:
    """The fresh-context pass of `run_id`'s last gate on `role`, or None (the
    run creates no context per request, or was gated before this record)."""
    try:
        got = json.loads(_contexts_file(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return got.get(f"{role}:{run_id}")


def _parks_file(root: Path, name: str) -> Path:
    return directory(root, name).parent / "gate-parks.json"


#: one writer at a time in this process: `check` runs on the embed stage's
#: threads, and several borrow a sibling's record in the same moment
_records_lock = threading.Lock()


def _record(p: Path, key: str, value: dict[str, Any]) -> None:
    """One key of a gate record file set, the file replaced whole — under a
    lock and through a temporary name of this thread's own (eight threads of
    `check_write` shared one name per pid: `FileNotFoundError` on the first
    round, the review of 2026-11-26)."""
    with _records_lock:
        try:
            got = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            got = {}
        got[key] = value
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)


def record_load(at: Path, server: str, model: str, run_id: str) -> None:
    """The run the gate last stated for one LOAD (a server's model, by its
    name, its `--gate` twin as the main load), kept in the file `at` (the
    node's, `run_check.gate_loads_file()`): what `text_load` holds a load's
    statements to before it chooses it (docs/notes/one-nemotron-load.md V1).
    A run id is the load's whatever the collection, so one file for the
    node. The caller names the file: below the node layer nothing reads the
    ambient root (architecture-layout.md §5.4)."""
    _record(at, f"{server}|{model}", {"run": run_id})


def load_run(at: Path, server: str, model: str) -> str | None:
    try:
        got = json.loads(at.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    v = got.get(f"{server}|{model}")
    return v.get("run") if isinstance(v, dict) else None


def _same_file(root: Path, name: str) -> Path:
    return directory(root, name).parent / "gate-same.json"


def record_same(root: Path, name: str, *, space_id: str, role: str, run_id: str, as_run: str,
                fingerprint: str, at: str) -> None:
    """THE FIGURES LOAD'S TEXT IS THE TEXT RUN'S (docs/notes/one-nemotron-load.md
    V4; operator, 2026-12-25): run `run_id` gave back, byte for byte, the
    sixteen fingerprint answers of `as_run`'s passing statement for this space
    and role, in both orders; its text answers are held to that statement."""
    _record(_same_file(root, name), f"{space_id}|{role}|{run_id}",
            {"as": as_run, "fingerprint": fingerprint, "at": at})


def _drop_same(root: Path, name: str, key: str) -> None:
    p = _same_file(root, name)
    with _records_lock:
        try:
            got = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(got, dict) or key not in got:
            return
        aside = p.parent / "calibration" / "set-aside" / "gate-same.json"
        try:
            kept = json.loads(aside.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = {}
        kept[key] = got.pop(key)
        aside.parent.mkdir(parents=True, exist_ok=True)
        aside.write_text(json.dumps(kept, sort_keys=True), encoding="utf-8")
        tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)


def _same_records(root: Path, name: str) -> dict[str, Any]:
    try:
        got = json.loads(_same_file(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _same_as(root: Path, names: list[str], codex: Codex, role: str,
             out: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """run id -> the statement of the run it was proven the same as (V4), for
    runs with no statement of their own: the record of this collection first,
    then a sibling's (copied here, as a statement is). Only where the other
    run's statement is held, passes, and has the very fingerprint recorded."""
    prefix = f"{codex.space_id}|{role}|"
    found: dict[str, dict[str, Any]] = {}
    for i, n in enumerate(names):
        for k, v in _same_records(root, n).items():
            if not k.startswith(prefix) or not isinstance(v, dict):
                continue
            run_id = k[len(prefix):]
            if run_id in out or run_id in found:
                continue
            body = out.get(v.get("as"))
            if (body is None or not body.get("fingerprint")
                    or body.get("fingerprint") != v.get("fingerprint") or not passing(body, codex)):
                continue
            found[run_id] = dict(body, same_as={"run": run_id, "fingerprint": v["fingerprint"],
                                                "at": v.get("at")})
            if i:
                try:
                    _record(_same_file(root, names[0]), k, v)
                except OSError:   # a copy is insurance; the record still counts from where it is
                    pass
    return found


def statement_digest(body: dict[str, Any]) -> str:
    """What names ONE statement's body among all a run may get: its bytes,
    keys sorted (its seed and time are inside)."""
    return "sha256:" + hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def record_parks(root: Path, name: str, role: str, run_id: str, *, cycles: int, closest: float,
                 park_s: float | None, return_s: float | None, at: str, statement: str,
                 origin: dict[str, Any] | None = None) -> None:
    """THE PARK CYCLES, COUNTED (`embedder.park_cycles`): how many
    park-and-return cycles the gate asked `run_id` after, each one the
    engine's own count, the closest an answer after a return came to the same
    text's first (1.0: the same bytes), and the median seconds of a park and
    of a return as the gate met them. LOCAL, as the batching and the contexts
    are (no wire change): the statement says only how far apart the run's
    answers came (`load_variation`).

    BOUND TO THE STATEMENT OF THE SAME PASS (`statement`: its body's digest).
    The record is evidence for that verdict and no other: a pass whose
    answers after a return differed keeps a FAILING statement and 64 counted
    cycles, and counted alone they would admit the run on a statement another
    pass made — its own older one, or a sibling collection's (the review of
    2026-11-26, both reproduced). Read by `check` — a model that parks NOW is
    written from only where the statement it is admitted by is the one its
    cycles were counted for — and by `hold embedder check`'s report.

    `origin`: the collection whose gate counted them, when they were carried
    into this statement (`carrier`): such a record lends to no sibling, and
    a refusal of the run marks it with its origin's (`refuse_parks`)."""
    _record(_parks_file(root, name), f"{role}:{run_id}",
            {"cycles": int(cycles), "closest": float(closest), "at": at,
             "park_s": park_s, "return_s": return_s, "statement": statement,
             **({} if origin is None else {"from": origin})})


def parks_measured(root: Path, name: str, role: str, run_id: str) -> dict[str, Any] | None:
    """The park cycles of `run_id`'s last gate on `role`, or None (it did not
    park when it was gated)."""
    try:
        got = json.loads(_parks_file(root, name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    got = got.get(f"{role}:{run_id}")
    return got if isinstance(got, dict) else None


def _parks_counted(measured: dict[str, Any] | None, body: dict[str, Any]) -> bool:
    """PARK_CYCLES counted cycles, for THIS statement, not since refused."""
    try:
        return (measured is not None and int(measured.get("cycles", 0)) >= emb.PARK_CYCLES
                and not measured.get("refused")
                and measured.get("statement") == statement_digest(body))
    except (TypeError, ValueError):
        return False


def refuse_parks(root: Path, name: str, codex: Codex, role: str, run_id: str, *, why: str, at: str,
                 signer: str | None) -> list[str]:
    """A GATE REFUSED THE RUN AS ONE THAT PARKS (`embedder.ParkRefused`): every
    park record of that run and role in the space — this collection's and its
    siblings', counted or borrowed — is marked refused, and neither counts
    nor lends from here on. Returns the collections marked.

    The newest evidence about the run is then a bad return, and an OLDER
    record of 64 good cycles would otherwise keep it written from, and lent
    (the fourth read of 2026-11-26, reproduced: a statement with its cycles,
    then the same run refused by a later gate, and `check` still admitted
    it). "Nothing is written from the run while its model parks" must hold
    wherever a record stands. A later gate that counts its cycles writes a
    fresh record over the mark."""
    marked = []
    key = f"{role}:{run_id}"
    for who in [name, *_others(root, name)]:
        got = parks_measured(root, who, role, run_id)
        if got is None or got.get("refused"):
            continue
        if who != name and run_id not in statements(root, who, codex, role, signer=signer):
            continue                    # another space's record of a run with the same id: not ours to mark
        _record(_parks_file(root, who), key, {**got, "refused": {"at": at, "why": str(why)[:300]}})
        marked.append(who)
    # ...and every record CARRIED from a marked one into another space's statement
    # (`carrier`, the gate per embedder): its cycles were those, and the run that
    # returned wrong is the same run there
    grew = True
    while grew:
        grew = False
        for who in [name, *_others(root, name)]:
            got = parks_measured(root, who, role, run_id)
            src = (got or {}).get("from") or {}
            if (who in marked or got is None or got.get("refused") or not src.get("carried")
                    or src.get("collection") not in marked):
                continue
            _record(_parks_file(root, who), key, {**got, "refused": {"at": at, "why": str(why)[:300]}})
            marked.append(who)
            grew = True
    return marked


def parks_for_space(root: Path, name: str, codex: Codex, role: str, run_id: str,
                    body: dict[str, Any], *, signer: str | None) -> dict[str, Any] | None:
    """The park cycles that count for the statement `body` of `run_id`, for
    THIS SPACE: this collection's own record where it is this statement's;
    else a sibling's EXACT cycles.

    WHAT A SIBLING LENDS, AND WHAT IT NEVER DOES. THE GATE RUNS ONCE PER
    (space, run) for the cycles too — when `park: true` lands on a model, the
    first collection's gate counts them and the others of the space do not
    each gate in full. What passes between them is the EVIDENCE ABOUT THE
    RUN, never a verdict: 64 counted cycles whose every answer was the same
    bytes (`closest` 1.0), under a PASSING statement of that run the sibling
    still holds and the record names. That a run's weights come back to the
    same bytes is a fact of the run on this card, whichever collection asked.
    This collection's own statement stays the one it is admitted by — its
    sample, its batching, its CPU comparison untouched — and its own record
    is written for it, saying where the cycles were counted.

    A sibling's statement is NOT taken (it was, for a day of reviews:
    `adopt_parked` copied it over this collection's own, and with it a
    verdict made at one text a request was read against this collection's
    own, stale, batching record — batched writes admitted on a statement that
    never measured a batch, the fault of the 714 books; and a sibling whose
    batches differed locked a healthy collection out for ever). Nor are
    cycles that were not byte-exact lent to another statement: what a
    near-exact run's returns differ by is in the statement of the pass that
    measured them, and no other says it — a collection holding a byte copy of
    that same statement takes them. A record a later gate refused
    (`refuse_parks`) lends nothing."""
    own = parks_measured(root, name, role, run_id)
    if _parks_counted(own, body):
        return own
    for other in _others(root, name):
        theirs = parks_measured(root, other, role, run_id)
        try:
            lends = (theirs is not None and int(theirs.get("cycles", 0)) >= emb.PARK_CYCLES
                     and not theirs.get("from") and not theirs.get("refused")
                     # byte-exact cycles are the run's; any others are their statement's alone —
                     # and lent to a holder of that SAME statement (a byte copy of it)
                     and (float(theirs.get("closest", 0.0)) == 1.0
                          or theirs.get("statement") == statement_digest(body)))
        except (TypeError, ValueError):
            lends = False
        if not lends:
            continue
        held = statements(root, other, codex, role, signer=signer).get(run_id)
        if held is None or not passing(held, codex) or statement_digest(held) != theirs.get("statement"):
            continue                    # cycles without the passing statement they were counted under
        mine = {**theirs, "statement": statement_digest(body),
                "from": {"collection": other, "statement": theirs.get("statement")}}
        _record(_parks_file(root, name), f"{role}:{run_id}", mine)
        return mine
    return own


def parks_counted(root: Path, name: str, codex: Codex, role: str, run_id: str,
                  body: dict[str, Any], *, signer: str | None) -> bool:
    """Were PARK_CYCLES park cycles counted for this statement of the run —
    here, or byte-exact under a sibling's passing statement of it?"""
    return _parks_counted(parks_for_space(root, name, codex, role, run_id, body, signer=signer), body)


# ---- the gate per embedder: the run's own measurements, carried across spaces ----

#: THE GATE IS PER EMBEDDER, NOT PER COLLECTION (operator, 2026-12-05,
#: verbatim: "The gate is per embedder, not per collection"; 03 §3.3 as
#: amended that day). A gate's time goes almost all to what it asks of the RUN
#: — the fresh loads and their sweep, the fresh contexts, the park cycles —
#: and those answer the same whichever collection asks: one run (its weights,
#: engine, options and driver, 09 §9.12) on one card. An engine swap gated
#: them in full once per collection on the run: the same Nemotron run five
#: times or more, the truncated sisters included, whose vectors are the full
#: run's, cut. So they are measured ONCE per run and role on this node and
#: CARRIED into every other collection's statement of that run. What each
#: collection measures itself is unchanged and cheap: the set once against its
#: own reference (its sample at its own tolerance, its CPU comparison over all
#: 512), the sixteen one at a time and reversed, and its own batching — the
#: same split `parks_for_space` makes within a space ("the EVIDENCE ABOUT THE
#: RUN, never a verdict").
#:
#: WHAT IS CARRIED, AND FROM WHAT (`carrier`): another collection's statement
#: of the same run and role, signed by this node, PASSING in its own space; on
#: the same calibration set; over a window (`max_input_tokens`) at least this
#: space's, so the sweep reached every length this space asks; and EXACT —
#: every fresh load, fresh context and park return the same bytes. Only bytes
#: are carried: a cut of byte-equal answers is byte-equal (a truncated sister,
#: 02 §2.7), a cut of answers within a near-exact bound is not that bound. A
#: near-exact run is gated in full per collection, as before. A park record is
#: carried only where it was COUNTED for that statement (not lent, not since
#: refused); a refusal of the run later marks the carried records too
#: (`refuse_parks`). `hold embedder check --remeasure` carries nothing.
#:
#: LOCAL, like the batching, contexts and parks records (no wire change): the
#: statement has the fields it always had, and `gate-carried.json` beside it
#: says where its run's measurements were made.
CARRIED_FILE = "gate-carried.json"


@dataclass(frozen=True)
class Carried:
    """The run's own measurements made under another collection's statement."""
    collection: str                     # where the run was measured in full
    statement: str                      # that statement's digest (`statement_digest`)
    loads: int
    contexts: int
    parks: dict[str, Any] | None        # its counted park record, or None: this gate asks them
    batch_invariant: bool = False       # its batches answer as one text at a time
    tokens_per_s: int = 0               # the run's throughput, measured there

    def apply(self, run: emb.Run) -> emb.Run:
        """This space's Run with the run's measurements carried in. Every
        carried one is bytes (1.0): the pass's own variation stands as it is.
        The throughput is the run's, measured where it was asked: this pass's
        answers came from the kept ones (app/hold/gate_answers.py)."""
        out = replace(run, loads=self.loads, contexts=self.contexts,
                      context_variation=1.0 if self.contexts else run.context_variation,
                      tokens_per_s=self.tokens_per_s or run.tokens_per_s)
        if self.parks is not None:
            out = replace(out, park_cycles=int(self.parks["cycles"]), park_variation=1.0,
                          park_s=self.parks.get("park_s"), return_s=self.parks.get("return_s"))
        return out


def carrier(root: Path, name: str, codex: Codex, role: str, run_id: str, *,
            signer: str | Callable[[], str | None] | None, loads_wanted: int,
            mine: bool = False) -> Carried | None:
    """The run's measurements this collection's gate may carry (see
    CARRIED_FILE), or None: the gate measures them itself. `loads_wanted`:
    the fresh loads this collection's own gate would make (NEAR_LOADS where
    its runner can reload the model, else 1). One with counted park cycles is
    preferred. `signer` may be a callable, asked only once a statement of
    the run is found in another collection. `mine`: this collection's own
    statement counts too, first — a CHECK's calibration (`run_check.
    check_answers`) asks the run its gate measured, never a new one."""
    if signer is None:
        return None
    who: list[str | None] = []

    def key() -> str | None:
        if not who:
            who.append(signer() if callable(signer) else signer)
        return who[0]
    found: list[Carried] = []
    for other in ([name] if mine else []) + _others(root, name):
        p = path_for(root, other, run_id, role)
        if not p.is_file():
            continue
        try:
            body = emb.read_statement(json.loads(p.read_bytes()))
            if (key() is None or body.get("key") != key() or body.get("run") != run_id
                    or body.get("role", "document") != role or int(body.get("version", 1)) < 5
                    or body.get("set") != emb.gate_set(codex, role)
                    or int(body["max_input_tokens"]) < int(codex.space.ctx)
                    or body.get("exactness") != emb.EXACT
                    or Decimal(body["load_variation"]) != 1
                    or int(body["loads"]) < loads_wanted):
                continue
            contexts = int(body.get("contexts") or 0)
            if emb.on_demand(body.get("engine")) and (
                    int(body["version"]) < emb.CONTEXTS_VERSION or contexts < emb.FRESH_CONTEXTS
                    or Decimal(body["context_variation"]) != 1):
                continue
            # ITS VERDICT IS ITS SPACE'S, NOT THE RUN'S: a statement that failed
            # against its own reference measured the run's loads, contexts and
            # parks all the same, and exact — this space judges its own answers
            if not isinstance(body.get("batch_invariant"), bool):
                continue
        except (OSError, ValueError, KeyError, TypeError, InvalidOperation):  # not one to carry from
            continue
        digest = statement_digest(body)
        parks = parks_measured(root, other, role, run_id)
        counted = (parks is not None and _parks_counted(parks, body) and not parks.get("from")
                   and float(parks.get("closest", 0.0)) == 1.0)
        found.append(Carried(collection=other, statement=digest, loads=int(body["loads"]),
                             contexts=contexts, parks=parks if counted else None,
                             batch_invariant=body["batch_invariant"] is True,
                             tokens_per_s=int(body.get("tokens_per_s") or 0)))
    return next((c for c in found if c.parks is not None), found[0] if found else None)


def carried_measured(root: Path, name: str, role: str, run_id: str) -> dict[str, Any] | None:
    """Where `run_id`'s measurements in this collection's last gate on `role`
    were made, when they were carried; None when it measured them itself."""
    try:
        got = json.loads((directory(root, name).parent / CARRIED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    got = got.get(f"{role}:{run_id}")
    return got if isinstance(got, dict) else None


def keep(root: Path, name: str, statement: dict[str, Any], *,
         refuse: Callable[[], str | None] | None = None) -> Path:
    """Write a statement, pass or fail, where its run and role put it.

    `refuse`: asked just before the write, for each side — the worker's look
    (app/engines/run_check.py `_keep_refused`) says there that its collection was
    paused, forgotten or renamed while the gate measured: then nothing is
    kept (`GateDeferred`), and the run is gated when the collection runs
    again. A collection whose directory is gone is refused here too."""
    body = statement["body"]
    why = refuse() if refuse is not None else None
    if why:
        raise emb.GateDeferred(f"{name}: {why}; the statement is not kept, and the run is gated "
                               f"again when the collection runs")
    if not (Path(root) / name).is_dir():
        raise CodexError(f"{Path(root) / name}: no such collection here (renamed or forgotten while its run "
                         f"was tested); the statement is not kept, and the run is tested again")
    out = path_for(root, name, body["run"], body.get("role", "document"))
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_bytes(canonical_json(statement))
    os.replace(tmp, out)
    return out


def requires_exact(codex) -> bool:
    """Does the collection's Codex require bit-exact runs (09 §9.3
    `space.exactness`, EXACTNESS_VERSION)? Absent: the near-exact rule
    (CLAUDE.md invariant 12)."""
    from .codex import EXACT_REQUIRED
    space = getattr(codex, "space", None)
    return getattr(space, "exactness", None) == EXACT_REQUIRED


def passing(body: dict[str, Any], codex: Codex) -> bool:
    """03 §3.3, both conjuncts, from the numbers the statement carries — so
    anyone holding it can recheck the verdict.

    FROM VERSION 5, HOW EXACT THE RUN IS AND HOW IT STANDS AGAINST THE STORED
    CPU REFERENCE ARE PART OF THE VERDICT (docs/notes/near-exact-runs.md):
    an exact run's two single-text passes are byte-equal (`load_variation`
    "1"); a near-exact one measured several loads, varies by no more than
    NEAR_VARIATION, and reaches CPU_NEAR_LINE against a stored CPU reference;
    any run falls below its review line against one and fails
    (`embedder.cpu_review_line`: 0.995 for full precision, 0.991 for a 4-bit
    level (operator, 2026-11-08), each other quantization level its measured
    line, an unmeasured level none). Before version
    5 the gate's own-bytes verdict was never in the statement, so a run that
    did not give back its own bytes was admitted to write anyway (found
    2026-10-31 building this)."""
    try:
        ok = (int(body["passed"]) >= codex.space.calibration.min_pass
              and Decimal(body["median"]) >= Decimal(codex.space.tolerance))
        if not ok or int(body.get("version", 1)) < 5:
            return ok
        cpu = body["cpu_reference"]
        line = emb.cpu_review_line(body.get("engine"))      # the weights' level's own line
        if cpu is not None and (line is None or Decimal(cpu["worst"]) < Decimal(str(line))):
            return False
        if int(body.get("version", 1)) >= emb.CONTEXTS_VERSION and emb.on_demand(body.get("engine")):
            # FROM VERSION 6 the fresh contexts are part of the verdict: a run
            # that creates its context per request was asked on FRESH_CONTEXTS
            # of them, each counted by the engine (operator, 2026-11-11: B)
            if int(body["contexts"]) < emb.FRESH_CONTEXTS:
                return False
        variation = Decimal(body["load_variation"])
        if body["exactness"] == emb.EXACT:
            return variation == 1
        if requires_exact(codex):
            # the space requires bit-exact runs (09 §9.3, EXACTNESS_VERSION):
            # a near-exact run, however close, contributes nothing to it
            return False
        return (body["exactness"] == emb.NEAR and int(body["loads"]) >= emb.NEAR_LOADS
                and variation >= Decimal(str(emb.NEAR_VARIATION)) and cpu is not None
                and Decimal(cpu["worst"]) >= Decimal(str(emb.CPU_NEAR_LINE)))
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return False


#: (directory, role, space) -> (what the directory held, the statements read
#: from it). THE CHECK BEFORE A WRITE IS A DICTIONARY LOOKUP (migration plan,
#: 13e): it runs once per answer, and verifying a signature per answer would
#: be a per-item cost that grows with the statements kept. Keyed on the
#: directory's PATH, never the collection's name (CLAUDE.md), and redone
#: whenever a file in it appears, goes or changes.
_read: dict[tuple[str, str, str], tuple[tuple, dict[str, dict[str, Any]]]] = {}


def _listing(d: Path, role: str) -> tuple:
    try:
        with os.scandir(d) as it:
            return tuple(sorted(
                (e.name, e.stat().st_mtime_ns, e.stat().st_size) for e in it
                if e.name.startswith(f"{role}-") and e.name.endswith(".json")))
    except OSError:
        return ()


#: (directory, role) -> the files the last read IGNORED because another key
#: signed them. Reported by `foreign`; never read as statements.
_foreign: dict[tuple[str, str], tuple[str, ...]] = {}


def statements(root: Path, name: str, codex: Codex, role: str = "document", *,
               signer: str | None) -> dict[str, dict[str, Any]]:
    """run id -> verified body, for THIS space and role, signed by `signer`
    — this node's public key as an envelope spells it. A file that does not
    verify, speaks of another space, or was signed by any other key is not a
    statement this node made. `signer` None (a peer with no key) holds none."""
    d = directory(root, name)
    if signer is None:
        return {}
    held = _listing(d, role)
    key = (str(d), role, codex.space_id, signer)
    cached = _read.get(key)
    if cached is not None and cached[0] == held:
        return cached[1]
    out: dict[str, dict[str, Any]] = {}
    strangers: list[str] = []
    for fname, _, _ in held:
        try:
            body = emb.read_statement(json.loads((d / fname).read_bytes()))
        except Exception:                               # noqa: BLE001
            continue
        if body.get("key") != signer:
            strangers.append(fname)
            continue
        if (body.get("version", 1) >= 2 and body.get("space_id") == codex.space_id
                and body.get("role", "document") == role and body.get("run")):
            out[body["run"]] = body
    _read[key] = (held, out)
    _foreign[(str(d), role)] = tuple(strangers)
    return out


def foreign(root: Path, name: str, role: str = "document") -> tuple[str, ...]:
    """The files of this collection's `state/calibration/` that the last read
    ignored because another key signed them — for the caller to report."""
    return _foreign.get((str(directory(root, name)), role), ())


def statements_for_space(root: Path, name: str, codex: Codex, role: str = "document", *,
                         signer: str | None) -> dict[str, dict[str, Any]]:
    """run id -> statement, for this SPACE. A pass validates a run FOR THE
    SPACE (03 §3.3), so one kept under another collection of the same space
    on this peer counts here — which is what makes the gate run once per
    (space, run) and not once per collection, and what lets every collection
    of a space leave quarantine together (03 §3.6). This collection's own
    come first.

    ONE BORROWED IS ONE KEPT (2026-10-12): a statement found under another
    collection is copied, byte for byte, into this collection's own
    directory. The validation is the space's, but the file was the other
    collection's, and deleting a retired collection of the same space took
    gutenberg's statements with it and sent it back to quarantine.

    THE ONE THAT HELD THE RUN TO ITS CPU REFERENCE WINS (2026-11-12): a
    passing statement of another collection that compared the run with a
    stored CPU reference replaces this collection's own that did not
    (`lacks_cpu_comparison`), copied over it — so a run the space has gated
    against its reference once is not gated again for each collection."""
    out = dict(statements(root, name, codex, role, signer=signer))
    for other in _others(root, name):
        for run_id, body in statements(root, other, codex, role, signer=signer).items():
            have = out.get(run_id)
            replaces = (have is not None and lacks_cpu_comparison(have)
                        and not lacks_cpu_comparison(body) and passing(body, codex))
            if have is not None and not replaces:
                continue
            out[run_id] = body
            src, dst = path_for(root, other, run_id, role), path_for(root, name, run_id, role)
            try:
                if replaces or not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dst.with_suffix(".json.tmp")
                    tmp.write_bytes(src.read_bytes())
                    os.replace(tmp, dst)
            except OSError:   # a copy is insurance; the statement still counts from where it is
                pass
    out.update(_same_as(root, [name, *_others(root, name)], codex, role, out))
    return out


def lacks_cpu_comparison(body: dict[str, Any]) -> bool:
    """A card run's statement that holds no comparison with a stored CPU
    reference: one made before version 5, or when none was stored. A CPU
    run is the reference's own kind and lacks nothing."""
    if body.get("driver") == "cpu":
        return False
    return int(body.get("version", 1)) < 5 or body.get("cpu_reference") is None


def _canary_file(root: Path, name: str) -> Path:
    return directory(root, name).parent / "gate-canary.json"


def canary_history(root: Path, name: str, role: str, run_id: str) -> list[str]:
    """When `run_id` was sent back to the gate because a context of it did not
    reproduce its canary (`record_canary`), oldest first; [] for a run that
    never was."""
    try:
        got = json.loads(_canary_file(root, name).read_text(encoding="utf-8"))
        times = got.get(f"{role}:{run_id}", [])
    except (OSError, ValueError, AttributeError):
        return []
    return [str(t) for t in times] if isinstance(times, list) else []


def record_canary(root: Path, name: str, role: str, run_id: str, at: str) -> list[str]:
    """A context of `run_id` did not reproduce its engine's canary and the run
    was sent back to the gate (app/engines/run_check.py `canary_failed`; docs/notes/
    idle-context-brief.md §10). Its history on this peer, this time last.
    LOCAL, like `record_batching` — no statement carries it, no wire change —
    and KEPT: a gate that passes again does not erase it, so a second failure
    of the same run is known for a repeat (the review of 2026-11-11)."""
    p = _canary_file(root, name)
    try:
        got = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(got, dict):
            got = {}
    except (OSError, ValueError):
        got = {}
    key = f"{role}:{run_id}"
    times = [str(t) for t in got.get(key, [])] if isinstance(got.get(key), list) else []
    got[key] = times + [at]
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(got, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)
    return got[key]


def _others(root: Path, name: str) -> list[str]:
    try:
        return sorted(p.name for p in Path(root).iterdir() if p.name != name
                      and (p / "state" / "calibration").is_dir())
    except OSError:
        return []


# ---- the re-check of a kept statement ----------------------------------------------

def recheck(codex: Codex, body: dict[str, Any], *, reference, embed,
            role: str = "document", items=None) -> tuple[bool, int, float]:
    """(does it still pass, how many reached tolerance, their median): the
    statement's own `sampled` texts embedded again by `embed` and compared
    with `reference`, exactly as the gate compared them (03 §3.3, both
    conjuncts). A statement whose sample is not the space's quorum — a
    malformed or planted one — does not pass. Embedding is the caller's.

    `items`: the space's set as its encoder is fed it (`calibration.items`);
    a pair space's travels in its member and is given, as to the gate."""
    from . import calibration as cal
    if items is None and role == emb.FIGURES:
        items = cal.verify_images(emb.gate_set(codex, role))
    if items is None:
        if cal.form(codex) != "text":
            raise emb.GateError("a pair space's calibration set travels in its member "
                                "(09 §9.12); the re-check is given it, and was not")
        items = cal.verify(codex.modality, codex.space.calibration.set)
    texts = list(items)
    if role == emb.FIGURES:
        # the figure set's bytes, prepared as the gate prepared them
        texts = emb.figure_items(codex, texts)
    if role == "query":
        texts = [cal.query_text(t) for t in texts]
        if codex.space.query.instruction:
            texts = [f"{codex.space.query.instruction}{t}" for t in texts]
    sampled = body.get("sampled")
    if (not isinstance(sampled, list) or len(sampled) != codex.space.calibration.n
            or len(reference) != len(texts)
            or not all(isinstance(i, int) and not isinstance(i, bool)
                       and 0 <= i < len(texts) for i in sampled)):
        return False, 0, 0.0
    got = embed([texts[i] for i in sampled])
    if len(got) != len(sampled) or any(len(v) != codex.space.dim for v in got):
        return False, 0, 0.0
    import statistics
    cosines = [emb.cosine(got[k], reference[i]) for k, i in enumerate(sampled)]
    tolerance = float(codex.space.tolerance)
    passed = sum(1 for c in cosines if c >= tolerance)
    median = statistics.median(cosines)
    ok = (passed >= codex.space.calibration.min_pass
          and Decimal(f"{median:.6f}") >= Decimal(codex.space.tolerance))
    return ok, passed, median


def set_aside(root: Path, name: str, codex: Codex, run_id: str,
              role: str = "document") -> list[Path]:
    """Move every statement this peer keeps for (`run_id`, `role`) in this
    space — under this collection or another of the space — into its
    directory's `set-aside/`. Kept, not deleted: it is the evidence of what
    failed. Returns where each went."""
    moved: list[Path] = []
    for who in [name, *_others(root, name)]:
        # a run held to another's statement by its bytes (V4) that did not
        # hold: the record goes with it, kept beside the set-aside statements
        _drop_same(root, who, f"{codex.space_id}|{role}|{run_id}")
        src = path_for(root, who, run_id, role)
        if not src.is_file():
            continue
        try:
            body = json.loads(src.read_bytes()).get("body", {})
        except (OSError, ValueError):
            body = {}
        if body.get("space_id") not in (None, codex.space_id):
            continue
        dest_dir = src.parent / "set-aside"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{src.stem}.{n}{src.suffix}"
            n += 1
        os.replace(src, dest)
        moved.append(dest)
    return moved


# ---- what a run stands for ------------------------------------------------------

def base_url(encoder_url: str, fallback: str = "") -> str | None:
    """The platform behind a model's URL: everything before `/upstream/`
    (07 §7.8: `http://<node>:<port>/upstream/<model>`), else `fallback`."""
    head, sep, _ = encoder_url.partition("/upstream/")
    if sep:
        return head.rstrip("/")
    return fallback.rstrip("/") or None


def describe(encoder_url: str, run_id: str, *, get: Callable[..., Any],
             fallback: str = "", timeout: float = 10.0,
             at: str | None = None) -> emb.StatedRun:
    """`GET /louise/runs/<run_id>` → what the identity stands for, VERIFIED:
    09 §9.12 defines `run_id` as `H` of that very object, so a description
    that does not hash to the id it was asked for is not that run's.

    `at`: the description's URL where the platform is not found from the
    encoder's — VeGa's `<VEGA_URL>/vega/runs/<run_id>` (docs/notes/vega.md)."""
    if at is None:
        base = base_url(encoder_url, fallback)
        if base is None:
            raise RunRefused(
                f"{encoder_url} names a run ({run_id[:23]}…) and nothing says where to ask "
                f"what it stands for: the URL is not `…/upstream/<model>` and the encoder "
                f"is not behind VeGa (07 §7.8)")
        at = f"{base}/louise/runs/{run_id}"
    else:
        base = at.rsplit("/", 1)[0]
    r = get(at, timeout=timeout)
    r.raise_for_status()
    obj = r.json()
    if not isinstance(obj, dict) or set(obj) != {"driver", "engine", "weights"}:
        raise RunRefused(f"{base} describes run {run_id[:23]}… as something other than "
                         f"09 §9.12's object {{driver, engine, weights}}")
    if digest(canonical_json(obj)) != run_id:
        raise RunRefused(
            f"{base} describes run {run_id[:23]}… with an object that does not hash to "
            f"it. `run_id` IS the hash of its description (09 §9.12); a platform whose "
            f"two answers disagree states no run that can be held to anything")
    return emb.StatedRun(run_id=run_id, engine=obj["engine"], weights=obj["weights"],
                         driver=obj["driver"])


# ---- the check before a write ------------------------------------------------------

def check(root: Path, name: str, codex: Codex, answered: set, *,
          signer: str | None, role: str = "document", batched: bool = True,
          contributes: dict[str, int] | None = None, parks: bool = False) -> None:
    """May vectors from answers naming `answered` be written? Silent when
    they may. `answered` is the set of `Louise-Run` values seen on the
    answers that carried them — or, for an `api = "vega"` encoder, the runs
    their receipts named (docs/notes/vega.md); `None` in it is an answer that
    stated none.

    `batched`: the vectors came the way this peer contributes — several
    texts a request, or several requests at once — and not strictly one text
    at a time. A run whose gate found it NOT batch-invariant is validated
    for single-text work only (03 §3.3): the fault that silently corrupted
    714 books was exactly a run that answered differently in a batch.

    `parks`: this peer's runner says the model PARKS now (its weights leave
    the card for host memory and come back, `run_check.parks_now`). Its run
    is then written from only where the gate counted its park cycles
    (`parks_for_space`); a run gated while it did not park is gated again."""
    if not applies(codex):
        return
    if not answered or None in answered:
        raise RunRefused(
            f"{name}: the encoder states no run identity (no `{RUN_HEADER}` on its "
            f"answers), so nothing is written through it (03 §3.3). Searching with it "
            f"works. Writing needs an encoder that states the run of every answer: "
            f"`api = \"vega\"`, whose receipts name it (docs/notes/vega.md)")
    # THE COMMON CASE IS ONE LOOKUP: the run is one this collection has a
    # statement for. Only a run it has none for sends the check to the other
    # collections of the space on this peer.
    known = statements(root, name, codex, role, signer=signer)
    for run_id in sorted(answered):
        body = known.get(run_id)
        if body is None:
            known = statements_for_space(root, name, codex, role, signer=signer)
            body = known.get(run_id)
        if body is None:
            raise RunUnvalidated(
                f"{name}: run {run_id[:23]}… answered and this peer has not tested it "
                f"for space {codex.space_id[:23]}…; nothing from it is written until "
                f"the gate has passed against it (03 §3.3)", run_id)
        # a run proven the same as another's bytes (V4) is held to that run's
        # evidence: its park cycles and batching were counted under its id
        evidence = str(body["run"]) if body.get("same_as") and body.get("run") else run_id
        if not passing(body, codex):
            raise RunUnvalidated(
                f"{name}: run {run_id[:23]}… FAILED the gate for this space "
                f"({body.get('passed')} of the sample, median {body.get('median')}, "
                f"tolerance {codex.space.tolerance}); its vectors are not this space's "
                f"function", run_id, failed=True)
        if int(body.get("version", 1)) < emb.CONTEXTS_VERSION and emb.on_demand(body.get("engine")):
            # GATED BEFORE THE COUNT WAS SIGNED (operator, 2026-11-11: B). Not
            # a failure: the gate runs again (`run_check._look`) and its
            # statement, at version 6, says how many fresh contexts it counted
            raise RunUnvalidated(
                f"{name}: run {run_id[:23]}… creates its context per request and its statement "
                f"(version {body.get('version')}) does not say how many fresh contexts the gate "
                f"counted; nothing from it is written until the gate has run again (03 §3.3, "
                f"09 §9.12 version {emb.CONTEXTS_VERSION})", run_id)
        if parks and emb.can_park(body.get("engine")) is not False \
                and not parks_counted(root, name, codex, role, evidence, body, signer=signer):
            # A MODEL THAT PARKS NOW, GATED WHILE IT DID NOT (its file gained
            # `park: true`, or the runner its patch, under the same run): a
            # return is an upload of the weights again, which that gate never
            # saw. Not a failure: the gate runs again (`run_check._look`) and
            # counts its park cycles — unless a sibling of the space counted
            # them byte-exact already (`parks_for_space`). A run whose stated
            # engine cannot park (`emb.can_park`) never parks, and is held to
            # nothing
            raise RunUnvalidated(
                f"{name}: run {run_id[:23]}… parks now (its weights leave the card for host memory "
                f"and come back) and its gate counted no park cycles; nothing from it is written "
                f"until the gate has run again and counted {emb.PARK_CYCLES} of them (03 §3.3, "
                f"docs/notes/parking-keeper.md)", run_id)
        if batched and body.get("batch_invariant") is False:
            raise RunUnvalidated(
                f"{name}: run {run_id[:23]}… is validated for single-text work only — "
                f"its gate found that a batch does not answer as one text at a time "
                f"does. Embed one text a request (batch 1, concurrency 1), or "
                f"fix the engine's batching and let the gate run again", run_id,
                failed=True)
        if batched and contributes is not None:
            # INVARIANT AT THE BATCHING THIS PEER USES NOW: a verdict measured
            # one text a request (EMBED_BATCH=1, as the node ran until
            # 2026-10-30) is no evidence for a batch. Not a failure: the gate
            # runs again at this setting (`run_check._look`), and only then
            # is a batched answer written
            measured = batching_for_space(root, name, codex, role, evidence, contributes,
                                          signer=signer)
            if not _covers(measured, contributes):
                raise RunUnvalidated(
                    f"{name}: run {run_id[:23]}… was gated at "
                    f"{measured or 'an unrecorded batching (one text a request)'}; this peer now "
                    f"contributes at {contributes}: nothing batched is written from it until the "
                    f"gate has run at this setting (03 §3.3)", run_id)


class Answers:
    """An embed function that remembers which runs answered its last call.

        embed = Answers(lambda texts, runs: embeddings.embed_calibration(recipe, texts, runs=runs))
        vectors = embed(texts);  runs.check(…, embed.runs)

    `runs` is fresh per call, so a check is about THESE vectors and no others.
    Every call is a check's (the gate, the re-check at start, a sample), never
    a model's use: its requests write no use row (app/engines/model_use.py, operator
    2026-11-16)."""

    def __init__(self, fn: Callable[[list[str], set], list[list[float]]]) -> None:
        self._fn = fn
        self.runs: set = set()

    def __call__(self, texts: list[str]) -> list[list[float]]:
        from app.engines import model_use
        self.runs = set()
        with model_use.not_work():
            return self._fn(texts, self.runs)


def validate(root: Path, name: str, codex: Codex, *, role: str, reference,
             embed, embed_one, contribute, stated: emb.StatedRun, key,
             now: str, items=None,
             on_run: Callable[[emb.Run], None] | None = None,
             cpu_reference=None, reload=None, exactness: str = emb.EXACT,
             fresh=None, park=None,
             refuse: Callable[[], str | None] | None = None,
             carried: Carried | None = None) -> dict[str, Any]:
    """Run the gate against one stated run and KEEP the statement — pass or
    fail: "a failure is kept too, so the run is not retried against the same
    set" (07 §7.3). Returns the statement's body. Embedding is the caller's:
    `embed` for the whole set, `embed_one` and `contribute` for the
    fingerprint and batch invariance (embedder.run_gate). `items`: the set as
    the space's encoder is fed it (a pair space's, from its member).
    `on_run` is given the pass itself once its statement is kept — the
    cosines of all 512 texts, which the statement does not carry (the
    operator's cross-vendor reference reads them, approved-encoders.md).

    `carried`: the run's fresh loads, fresh contexts and park cycles measured
    under another collection's statement of it (`carrier`, the gate per
    embedder): the caller asks this pass none of them, and they are put in
    its Run before it is signed. Where they were made is recorded beside the
    statement (CARRIED_FILE), its contexts and parks records naming it too."""
    run = emb.run_gate(codex, reference=reference, embed=embed, role=role,
                       stated=stated, embed_one=embed_one, contribute=contribute,
                       items=items, cpu_reference=cpu_reference, reload=reload,
                       exactness=exactness, fresh=fresh, park=park)
    # THE PASS IS ABOUT ONE RUN. If the model was relaunched while the 512
    # texts were going through — another flag, another image — some answers
    # came from another run, and the numbers describe neither. 03 §3.3: "An
    # answer that names another makes the check inconclusive": no statement,
    # and it is tried again.
    for fn in (embed, embed_one, contribute, fresh, park):
        seen = getattr(fn, "runs", None)
        if seen is not None and seen != {stated.run_id}:
            others = sorted(str(r)[:23] for r in seen if r != stated.run_id)
            raise emb.GateDeferred(
                f"{name}: the pass was for run {stated.run_id[:23]}… and answers came "
                f"from {others or 'an endpoint that stated none'} too; it is "
                f"inconclusive, nothing is kept, and it is tried again")
    if carried is not None:
        if run.reproducible is False or run.load_variation < 1.0:
            raise CarryRefused(
                f"run {stated.run_id[:23]}…: its answers to this space's sixteen were not one byte "
                f"string each (closest {run.load_variation:.7f}), while {carried.collection}'s full "
                f"measurement carried was bytes")
        run = carried.apply(run)
    statement = emb.statement(run, codex, key, now=now)
    keep(root, name, statement, refuse=refuse)
    origin = (None if carried is None else
              {"collection": carried.collection, "statement": carried.statement, "carried": True})
    if run.contexts:
        record_contexts(root, name, role, stated.run_id, contexts=run.contexts,
                        closest=run.context_variation, at=now, origin=origin)
    if run.park_cycles:
        # for THIS statement: what `check` holds the record to (a pass that
        # could not count its cycles kept no statement at all, `ParkRefused`)
        record_parks(root, name, role, stated.run_id, cycles=run.park_cycles,
                     closest=run.park_variation, park_s=run.park_s, return_s=run.return_s, at=now,
                     statement=statement_digest(statement["body"]),
                     origin=origin if carried is not None and carried.parks is not None else None)
    if carried is not None:
        _record(directory(root, name).parent / CARRIED_FILE, f"{role}:{stated.run_id}",
                {"from": carried.collection, "statement": carried.statement, "loads": carried.loads,
                 "contexts": carried.contexts,
                 "parks": None if carried.parks is None else int(carried.parks["cycles"]), "at": now})
    elif carried_measured(root, name, role, stated.run_id):
        # measured here this time: an earlier carry of the same run no longer describes the statement
        _record(directory(root, name).parent / CARRIED_FILE, f"{role}:{stated.run_id}", {})
    if on_run is not None:
        on_run(run)
    return statement["body"]
