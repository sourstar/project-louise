"""The calibration gate — is this peer's encoder the same function as the
space's? docs/03-checking.md §3.3; docs/09-formats.md §9.12.

    hold embedder check       the gate, and the statement it produces
    hold embedder benchmark   tokens per second, from the same run
    hold embedder calibrate   the tolerance a space can bear, before a
                              collection exists

WHAT THE GATE IS NOT. It is not trust on first use, and it is not a
constant. 03 §3.1: "No number in this paragraph is a threshold:
`tolerance` comes from calibration and from nowhere else." An encoder is
admitted only by reaching the space's tolerance against the publisher's
reference vectors — never by being the first one this peer happened to
see, which would admit anything.

THE WHOLE SET IS EMBEDDED, and the quorum is drawn from it afterwards
(02 §2.4): "the statement it produces reports over all of it, and because
T0's envelope and T1's probe set are the whole set too". One pass serves
three purposes, so sampling the embedding step would leave the three
disagreeing about what was measured.
"""
from __future__ import annotations

import math
import os
import re
import statistics
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from . import calibration as cal, envelope as env
from .codex import (BACKEND_PLACEHOLDER, ENGINE_VERSION, Codex, CodexError,
                    engine_from_dict, is_backend_args, sample)

#: 03 §3.1's third outcome. An unreachable encoder is not a failure: it is
#: a deferral, and CLAUDE.md forbids waiting on it without a bound.
DEFERRED = "inconclusive"


class GateError(CodexError):
    """The gate could not run, or the encoder is not compliant."""


class ParkRefused(GateError):
    """The run is NOT ADMITTED AS A RUN THAT PARKS (`park_cycles`): its
    return failed, its answer after one differed, its cycles could not be
    counted. NO statement is kept and none is touched: nothing is written
    from the run while its model parks, so nothing wrong was written, and
    with `park: true` out of the model's file it does not park and is the
    run it was — the verdict it had stands. A rule in the way (exit 2), not a
    deferral: it does not pass by waiting."""


class GateDeferred(GateError):
    """03 §3.1: the check could not run — the encoder was unreachable or
    past its bounded wait. Neither a failure nor a pass: no attestation, no
    flag, reported with its reason, and retried. Exit 3 (07 §7.7)."""


@dataclass(frozen=True)
class StatedRun:
    """The run the platform said gave the answers (09 §9.12): its identity,
    from the `Louise-Run` header, and what that identity stands for, from
    `GET /louise/runs/<run_id>` — the engine as launched, the weights
    actually loaded, the device's driver. VeGa's wrapper computes all of it
    from what LocalAI launched; nothing here is this peer's declaration."""
    run_id: str
    engine: dict[str, Any]
    weights: str
    driver: str


#: THE CROSS-DEVICE BAR (approved-encoders.md, operator 2026-10-18): a run
#: whose answer to any calibration item is below this cosine to the stored
#: CPU reference fails — "sends that engine to further review"
CPU_REVIEW_LINE = 0.995
#: THE REVIEW LINE PER QUANTIZATION LEVEL (operator, 2026-11-01: "calculate a
#: reasonable threshold per quantization level, do not just assume it is the
#: same as the full precision"). Why a level moves the card from its CPU twin:
#: for every QUANTISED weight type llama.cpp's CPU path rounds the activations
#: to 8 bits before the dot product (Q8_K for the k-quants, Q8_0/Q8_1 for the
#: others — `vec_dot_type`), where the card's path does not round them the
#: same way. So Q8_0 is no closer to "full precision" here than Q4_K_M is: each
#: level is measured, card against its CPU twin over the calibration set
#: (`tools/cross_vendor_check measure --twin`), and its line computed by ONE
#: rule fixed before the data — `cpu_line_from`: 50 % headroom over the worst
#: cosine measured, rounded down to 0.001, never stricter than the operator's
#: 0.995. A broken engine stays far below any of them (NaN, 0.0865, 0.126).
CPU_LINE_MARGIN = 1.5
#: the worst card-vs-CPU-twin cosine measured per level, over the calibration
#: set's texts (the lowest across the model families measured). A level not
#: here has NO line: a run of it is not judged against a CPU reference until
#: it is measured (its statement says so), never lent another level's line.
MEASURED_CPU_WORST: dict[str, float] = {
    # gutenberg, Qwen3-Embedding-4B Q4_K_M, run 0a80405f against our CPU
    # engine's twin, 512 texts one a request: worst 0.989292 (a 39-token
    # text), p1 0.996898, median 0.998358 (München, m6, 2026-11-01)
    "Q4_K_M": 0.989292,
    # 16-bit (operator, 2026-11-02: "Lift the cap for 16-bit as recommended"):
    # the worst across EVERY vendor measured, so a peer's card is judged by
    # what cards of its kind were seen to do. bge-m3 F16 on AMD ROCm 7.2,
    # RX 9060 XT (Perugia, 2026-10-18) against its CPU twin, 512 texts:
    # 0.998362. On the node's Arc B70: 0.999930 (wikipedia's gate, 11-01);
    # pubmed's MedCPT-Query f16: 0.999951. Line 0.997
    "F16": 0.998362,
}
#: THE 4-BIT LINE (operator, 2026-11-08: "For 4bit quantization the threshold
#: is 0.991; for quantization below (less quantized) the old threshold
#: stays"). Every 4-bit level — Q4_0, Q4_1, Q4_K_S, Q4_K_M, IQ4_NL, IQ4_XS,
#: MXFP4 — is held to it, measured or not; it replaces Q4_K_M's computed
#: 0.983 (MEASURED_CPU_WORST stays as the record). Measured against it: gutenberg's
#: Qwen3-Embedding-4B Q4_K_M, worst 0.991184 on engine ea2417d and 0.991228
#: on 11c (München, 2026-11-08). Levels less quantized (5-, 6-, 8-bit, 16-
#: and 32-bit) keep the rule above; more quantized ones (3-, 2-bit) too.
FOUR_BIT_LINE = 0.991
_FOUR_BIT = re.compile(r"^(?:I?Q4(?:_|$)|MXFP4$)")
#: weights with no rounding of their own. Their line is the operator's 0.995
#: (2026-10-18) as a FLOOR since 2026-11-02: as strict as the level's
#: cross-vendor measurement allows, never looser than 0.995
FULL_PRECISION = frozenset({"F32", "FP32", "F16", "FP16", "BF16"})
#: the spellings of one 16- or 32-bit level, as MEASURED_CPU_WORST keys them
_FULL_LEVEL = {"F32": "F32", "FP32": "F32", "F16": "F16", "FP16": "F16", "BF16": "BF16"}
#: llama.cpp's GGUF type tags, as a weights file is named after them
_LEVEL = re.compile(
    r"(?i)(?:^|[-_.])((?:I?Q[1-8](?:_[A-Z0-9]+)*)|MXFP4|BF16|FP?16|FP?32)(?=[-_.]|$)")
#: what a NEAR-EXACT run must reach against it (operator, 2026-10-31)
CPU_NEAR_LINE = 0.999


def quant_level(engine: Any) -> str | None:
    """The weights' quantization level, upper-case (`Q4_K_M`, `Q8_0`, `F16`
    …): the type tag of the weights FILE LocalAI loaded, as its load options
    name it (`options.Model`, kept by app/vega/loadopts.py, in the stated run
    and so in its statement). None when no file is named or it carries no tag
    (a Python backend's weights: full precision).

    A name, not the file's own header: VeGa states the weights by digest, and
    the wrapper — whose code is part of every run — would have to read GGUF's
    `general.file_type` and state it, a new run for every model. That is the
    standard way, written down to be taken at the wrapper's next change; a
    file renamed against its type would get the wrong line until then."""
    options = (engine or {}).get("options") if isinstance(engine, dict) else None
    model = (options or {}).get("Model") if isinstance(options, dict) else None
    if not isinstance(model, str) or not model:
        return None
    stem = os.path.basename(model)
    for ext in (".gguf", ".bin"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
    found = _LEVEL.findall(stem)
    return found[-1].upper() if found else None


def cpu_line_from(worst: float, *, full_precision: bool = False) -> float:
    """THE RULE: a level's review line from the worst card-vs-CPU-twin
    cosine measured for it — CPU_LINE_MARGIN times its distance from 1 below
    1, rounded DOWN to 0.001. A quantised level's is never above
    CPU_REVIEW_LINE; a 16- or 32-bit level's never below it (operator,
    2026-11-02: the cap lifted for 16-bit, whose rounding gap is small)."""
    line = 1.0 - CPU_LINE_MARGIN * (1.0 - float(worst))
    # rounded first to 1e-9: 1 - 1.5 x 0.05 is 0.92499999… in binary floating point
    line = math.floor(round(line, 9) * 1000) / 1000
    return max(CPU_REVIEW_LINE, line) if full_precision else min(CPU_REVIEW_LINE, line)


def is_four_bit(level: str | None) -> bool:
    """A 4-bit level (`FOUR_BIT_LINE`): Q4_*, IQ4_*, MXFP4."""
    return bool(level) and bool(_FOUR_BIT.match(level))


def cpu_review_line(engine: Any) -> float | None:
    """The CPU review line a run is held to: CPU_REVIEW_LINE for full
    precision (no tag, or F16/BF16/F32); FOUR_BIT_LINE for a 4-bit level
    (operator, 2026-11-08); for another quantised level, the line computed
    from its measurement (`MEASURED_CPU_WORST`, `cpu_line_from`); None for
    one not yet measured."""
    level = quant_level(engine)
    if level is None:
        return CPU_REVIEW_LINE
    if level in FULL_PRECISION:
        worst = MEASURED_CPU_WORST.get(_FULL_LEVEL[level])
        return CPU_REVIEW_LINE if worst is None else cpu_line_from(worst, full_precision=True)
    if is_four_bit(level):
        return FOUR_BIT_LINE
    worst = MEASURED_CPU_WORST.get(level)
    return None if worst is None else cpu_line_from(worst)


EXACT, NEAR = "exact", "near"
#: THE MULTI-LOAD GATE (operator, 2026-10-31: "the gate may include multiple
#: runs to ensure that the tolerance is not just a lucky run"): fresh loads
#: measured, and the prefixes of the set's longest item added to the sixteen
#: so every length band is asked (a shape-dependent kernel is found only by an
#: input of that shape, 2026-10-30)
NEAR_LOADS = 3
SWEEP = 32
#: the set's longest texts the batch check sends besides the sixteen
#: (2026-11-02, gutenberg): a batch of window-long texts is where batching
#: went wrong, and the sixteen fingerprint texts are short
LONG_PROBE = 16
#: how far apart a near-exact run's answers to one text may be
NEAR_VARIATION = 0.99999
#: A MODEL THAT CREATES ITS CONTEXT PER REQUEST (llama.cpp's
#: `context_on_demand`, docs/notes/idle-context-brief.md §1.4): every creation
#: is a first pass after a load, and production makes thousands a day where
#: the fresh loads above are three. So the gate asks its probes on this many
#: contexts of their own (`fresh_contexts`). A fault at rate p a creation is
#: caught by n clean ones with probability 1 − (1 − p)ⁿ: ten catch p = 5 %
#: four times in ten; 299 catch p = 1 % ninety-five times in a hundred.
FRESH_CONTEXTS = 300
#: A MODEL THAT PARKS (operator, 2026-11-25: "Do parking."; docs/notes/
#: parking-keeper.md, parking-step-2.md §3.3 and §10): its weights leave the
#: card for host memory and come back at the next request — an upload of the
#: weights again, which the gate has never seen. So the gate parks it and
#: asks a fingerprint text, this many times (`park_cycles`): four rounds of
#: the sixteen. A fault at rate p a return is caught by n clean ones with
#: probability 1 − (1 − p)ⁿ: 64 catch p = 5 % ninety-six times in a hundred,
#: p = 1 % forty-seven. Fewer than the 300 fresh contexts because every
#: production return is checked again where the model's file asks the engine
#: to read the card's bytes back (`GGML_SYCL_PARK_VERIFY=1`, the operator's
#: choice, 2026-11-26: "On but monitor if it creates overhead"), and each
#: cycle costs a second of idleness the server asks before a park.
PARK_CYCLES = 64


@dataclass(frozen=True)
class Run:
    """What one pass of the gate found. `passed`, `worst` and `median` are
    over the SAMPLED texts, not all 512, so the statement carries the very
    numbers its verdict was decided by (03 §3.3, 09 §9.12)."""
    space_id: str
    collection_id: str
    set_id: str
    seed: bytes
    sampled: tuple[int, ...]
    cosines: tuple[float, ...]        # over `sampled`, in `sampled` order
    all_cosines: tuple[float, ...]    # over all 512, for the operator's eye
    tolerance: float
    min_pass: int
    max_input_tokens: int
    tokens_per_s: int
    # What a version-2 statement adds (dd9bef4). `stated`: the run that
    # answered, None where the endpoint states none — and then nothing can be
    # held to it (03 §3.3). `fingerprint`: H over the sixteen vectors taken
    # one at a time, as evidence. `batch_invariant`: whether the same sixteen,
    # embedded the way this peer contributes, came back bit for bit.
    stated: StatedRun | None = None
    fingerprint: str | None = None
    batch_invariant: bool | None = None
    role: str = "document"            # "document" | "query" | "figures"
    # CLAUDE.md invariant 12 (operator, 2026-10-18; measured by the gate since
    # 2026-10-25, the operator's choice A): the sixteen embedded one at a
    # time a second time, in reverse order, came back byte for byte. False
    # fails the run whatever its cosines: a vector its own run cannot
    # reproduce cannot be checked by anyone. None where no single-text pass
    # was asked for.
    reproducible: bool | None = None
    # THE STORED CPU REFERENCE (operator, 2026-10-31; docs/notes/near-exact-
    # runs.md §2): the CPU twin's run that made it, and every one of the 512
    # answers' cosine to it. None where none is stored for the run's weights.
    cpu_run: str | None = None
    cpu_cosines: tuple[float, ...] | None = None
    # how exact the run is (§3): "exact", one load, until the multi-load gate
    exactness: str = EXACT
    loads: int = 1
    load_variation: float = 1.0
    # A MODEL THAT CREATES ITS CONTEXT PER REQUEST (`FRESH_CONTEXTS`): how
    # many contexts of their own the probes were asked on, and the closest
    # one of those answers came to the same text's first (1.0: every one the
    # same bytes). 0 contexts for every other model. `load_variation` is
    # never above it: the statement's one number covers both (09 §9.12 has no
    # field of its own for this, and a run admitted by its statement must not
    # be more exact there than the gate found it).
    contexts: int = 0
    context_variation: float = 1.0
    # A MODEL THAT PARKS (`PARK_CYCLES`): how many park-and-return cycles the
    # fingerprint texts were asked after, EACH COUNTED BY THE ENGINE, and the
    # closest an answer after a return came to the same text's first (1.0:
    # the same bytes). 0 cycles for a model that does not park. As for the
    # contexts, `load_variation` is never above `park_variation`: the
    # statement has no field of its own for this (09 §9.12; whether it gets
    # one is the operator's, not decided), and a run admitted by its statement
    # must not be more exact there than the gate found it.
    park_cycles: int = 0
    park_variation: float = 1.0
    #: the median seconds of a park and of the request that brought the
    #: weights back, as the gate met them (None: no cycle) — what the byte
    #: check at each return costs is read here against a run without it
    park_s: float | None = None
    return_s: float | None = None
    #: the CPU review line this run is held to (`cpu_review_line`); None for
    #: a quantization level not yet measured
    cpu_line: float | None = CPU_REVIEW_LINE
    #: its level, for the reason given (`quant_level`)
    quant: str | None = None
    #: WHICH ANSWER MISSED FIRST (operator, 2026-12-19), in words: the pass,
    #: the item (its index in the calibration set, or a sweep prefix's
    #: words) and the load. Named in the reason, never in the statement (09
    #: §9.12 has no field for it). None: nothing missed, or not measured
    first_miss: str | None = None

    @property
    def cpu_worst(self) -> float | None:
        return min(self.cpu_cosines) if self.cpu_cosines else None

    @property
    def cpu_median(self) -> float | None:
        return statistics.median(self.cpu_cosines) if self.cpu_cosines else None

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cosines if c >= self.tolerance)

    @property
    def worst(self) -> float:
        return min(self.cosines)

    @property
    def median(self) -> float:
        return statistics.median(self.cosines)

    @property
    def ok(self) -> bool:
        """03 §3.3, both conjuncts, both over the drawn n: "at least
        `min_pass` reach cosine >= `tolerance` … and the median of those n
        does too"; and how exact the run is (`runs.passing` reads the same
        from the statement)."""
        if not (self.passed >= self.min_pass and self.median >= self.tolerance):
            return False
        if self.cpu_worst is not None and (self.cpu_line is None
                                           or self.cpu_worst < self.cpu_line):
            return False
        if self.exactness == EXACT:
            return self.reproducible is not False and self.load_variation >= 1.0
        return (self.loads >= NEAR_LOADS and self.load_variation >= NEAR_VARIATION
                and self.cpu_worst is not None and self.cpu_worst >= CPU_NEAR_LINE)

    def parks_said(self) -> str:
        """The park cycles in words: how many, how close, what they cost."""
        close = ("the same bytes after every return" if self.park_variation >= 1.0 else
                 f"the closest answer after a return {self.park_variation:.7f} of the same text's first")
        took = ("" if self.park_s is None or self.return_s is None else
                f" (a park {self.park_s:.2f} s, a return {self.return_s:.2f} s at the median, as this "
                f"node's client met them)")
        return f"{self.park_cycles} park cycles, each counted by the engine, {close}{took}"

    def why(self) -> str:
        if self.ok:
            return (f"{self.passed}/{len(self.cosines)} reached {self.tolerance}, "
                    f"median {self.median:.4f}"
                    + ("" if not self.park_cycles else f"; {self.parks_said()}"))
        parts = []
        if self.passed < self.min_pass:
            parts.append(f"only {self.passed} of {len(self.cosines)} reached "
                         f"{self.tolerance} (needs {self.min_pass})")
        if self.median < self.tolerance:
            parts.append(f"median {self.median:.4f} is below {self.tolerance}")
        if self.exactness == NEAR:
            if self.loads < NEAR_LOADS or self.load_variation < NEAR_VARIATION:
                parts.append(f"near-exact: over {self.loads} fresh load(s) its answers to one "
                             f"text came within {self.load_variation:.9f}, and a near-exact run "
                             f"needs {NEAR_LOADS} loads within {NEAR_VARIATION}")
            if self.cpu_worst is None or self.cpu_worst < CPU_NEAR_LINE:
                parts.append(f"near-exact: needs a stored CPU reference reached at "
                             f"{CPU_NEAR_LINE} ({'none is stored' if self.cpu_worst is None else f'worst {self.cpu_worst:.6f}'}; "
                             f"`louise hold embedder cpu-reference`)")
        elif self.load_variation < 1.0 and self.reproducible is not False:
            if self.contexts and self.context_variation <= self.load_variation:
                parts.append(f"the run did not give back its own bytes on a context created "
                             f"for the request: over {self.contexts} fresh contexts the closest "
                             f"an answer came to the same text's first is "
                             f"{self.context_variation:.9f} (the model is loaded with "
                             f"`context_on_demand`, docs/notes/idle-context-brief.md §1.4), and "
                             f"its collection asks `exactness = \"exact\"`: bytes or nothing")
            else:
                parts.append(f"the run did not give back its own bytes across {self.loads} fresh "
                             f"loads (closest {self.load_variation:.9f}), and its collection asks "
                             f"`exactness = \"exact\"`: bytes or nothing. Without that key a run "
                             f"is held to the near-exact bound (CLAUDE.md invariant 12, operator "
                             f"2026-11-01; docs/notes/near-exact-runs.md)")
        if self.reproducible is False and self.exactness == EXACT:
            parts.append("the run did not give back its own bytes: the sixteen fingerprint texts, "
                         "embedded one at a time again in reverse order, came back different, "
                         "and its collection asks `exactness = \"exact\"` (CLAUDE.md invariant "
                         "12; set the vendor's reproducibility mode and one request at a time, "
                         "docs/notes/approved-encoders.md)")
        if self.cpu_worst is not None and self.cpu_line is None:
            parts.append(f"its weights are quantised at {self.quant}, a level whose card-vs-CPU "
                         f"line is not measured yet (MEASURED_CPU_WORST): it is not judged "
                         f"against the CPU reference on another level's line — measure it "
                         f"with `tools/cross_vendor_check measure --twin` "
                         f"(docs/notes/near-exact-runs.md §2)")
        elif self.cpu_worst is not None and self.cpu_worst < self.cpu_line:
            parts.append(f"against the stored CPU reference the worst of the 512 is "
                         f"{self.cpu_worst:.6f}, below the review line {self.cpu_line} "
                         f"({'full precision: 0.995, the operator (2026-10-18)' if self.quant is None else (f'{self.quant}: its cross-vendor measurement, never looser than 0.995 (operator 2026-11-02)' if self.quant in FULL_PRECISION else (f'{self.quant}: 4-bit, the operator (2026-11-08)' if is_four_bit(self.quant) else f'{self.quant}, computed from its measurement'))}): "
                         f"nothing is written from this run until a person has reviewed "
                         f"it (docs/notes/near-exact-runs.md)")
        if self.first_miss:
            parts.append(f"the first answer that missed: {self.first_miss}")
        return "; ".join(parts)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """03 §3.1: "A cosine is computed in f32: both vectors are upcast from
    the space's `dtype`, re-normalised, and multiplied in f32; there is no
    other precision and no storage penalty anywhere."."""
    import numpy as np
    x = np.asarray(a, dtype=np.float32)
    y = np.asarray(b, dtype=np.float32)
    nx, ny = np.linalg.norm(x), np.linalg.norm(y)
    if nx == 0 or ny == 0:
        return 0.0
    return float(np.dot(x / nx, y / ny))


#: what f32 rounding alone moves a cosine of two unit vectors by, so two
#: answers whose cosines differ by less are the same answer to the gate
COSINE_ROUNDING = 1e-6


def batch_invariant(single: Sequence[Sequence[float]], batched: Sequence[Sequence[float]]) -> bool:
    """03 §3.3's batch check (*amended 2026-10-25*, operator's choice A,
    CLAUDE.md invariant 12): the batched answers are the single-text ones
    byte for byte, or the run is validated for one-at-a-time work only. The
    band of 2026-10-12 (batched answers within the single-text passes'
    own variation) is gone: under invariant 12 a run's single-text passes
    are equal, so the only band left was f32 rounding, and a batched vector
    that a checker embedding one text cannot reproduce is not admitted."""
    # the fingerprint's own bytes (each vector little-endian f32, 09 §9.12),
    # compared directly: the check carries the set's longest texts besides
    # the sixteen (LONG_PROBE), and a fingerprint is over sixteen alone
    import numpy as np
    if len(batched) != len(single):
        return False
    a, b = np.asarray(single, dtype="<f4"), np.asarray(batched, dtype="<f4")
    return a.shape == b.shape and a.tobytes() == b.tobytes()


def reproduces(single: Sequence[Sequence[float]], again: Sequence[Sequence[float]]) -> bool:
    """Invariant 12 measured: the same texts one at a time, a second pass
    (the caller sends it in reverse order), give the same bytes."""
    from . import fingerprint
    return len(again) == len(single) and fingerprint.of(again) == fingerprint.of(single)


def longest(texts: Sequence, count: int) -> list:
    """The `count` longest items of the set (a pair by its two segments),
    longest first; ties in set order. What the batch check sends together."""
    if count <= 0:
        return []
    size = [cal.item_size(t) if not isinstance(t, (str, tuple)) else
            (len(t[0]) + len(t[1])) if isinstance(t, tuple) else len(t) for t in texts]
    order = sorted(range(len(texts)), key=lambda i: (-size[i], i))
    return [texts[i] for i in order[:count]]


def sweep(texts: Sequence, count: int, window: int | None) -> list:
    """`count` prefixes of the longest item (a pair's second segment, its
    first kept whole), from one word up to `window` words, spread evenly:
    every length band, as tools/vega_repro_check's `--sweep` asks."""
    if count <= 0 or not texts:
        return []
    longest = max(texts, key=lambda t: len(t[1]) if isinstance(t, tuple) else len(t))
    first, body = longest if isinstance(longest, tuple) else (None, longest)
    words = body.split()
    top = min(len(words), window) if window else len(words)
    if top <= 0:
        return []
    n = min(count, top)
    sizes = sorted({1 + (k * (top - 1)) // max(1, n - 1) for k in range(n)})
    return [(first, " ".join(words[:m])) if first is not None else " ".join(words[:m])
            for m in sizes]


def fresh_loads(texts: Sequence, embed_one, reload: Callable[[], None],
                seed: bytes, loads: int = NEAR_LOADS, *,
                stop_below: float | None = None,
                missed: list | None = None) -> tuple[int, float]:
    """(loads, the closest two answers of any one text — 1.0 when every text
    came back as one byte string). Each load is fresh (`reload`) and asks the
    texts one at a time in its own order.

    STOPS AT THE FIRST MISSED REPRODUCTION (operator, 2026-12-19: "It shall
    stop at the first missed reproduction"): with `stop_below`, the pass
    ends at the first answer that comes back further than that from one the
    same text gave before — any other bytes for 1.0 (an exact collection),
    below NEAR_VARIATION for a near one — since no later answer can admit
    the run; the loads it made so far are what it reports. `missed`, given,
    gets (the text's index in `texts`, the load) of the first answer that was
    not one byte string with an earlier one."""
    import random
    import numpy as np
    answers: list[dict[bytes, list[float]]] = [{} for _ in texts]
    rng = random.Random(seed)
    closest = 1.0
    for load in range(1, loads + 1):
        reload()
        order = list(range(len(texts)))
        rng.shuffle(order)
        for k in order:
            v = embed_one([texts[k]])[0]
            arr = np.asarray(v, dtype="<f4")
            if not np.all(np.isfinite(arr)):
                # A NaN is a wrong answer, not a variation: the run cannot be
                # exact or near, however often it comes back the same (P5 with
                # FA on gave one, 2026-10-31)
                return load, 0.0
            raw = arr.tobytes()
            if raw not in answers[k]:
                if answers[k] and missed is not None and not missed:
                    missed.append((k, load))
                for seen in answers[k].values():
                    closest = min(closest, min(cosine(seen, v), 1.0 - 1e-12))
                answers[k][raw] = list(v)
            if stop_below is not None and closest < stop_below:
                return load, closest
    return loads, closest


def fresh_contexts(texts: Sequence, embed_fresh, first: Sequence[Sequence[float]],
                   seed: bytes, creations: int = FRESH_CONTEXTS, *,
                   counted=None, retry=None, stop_below: float | None = None,
                   missed: list | None = None) -> tuple[int, float]:
    """(contexts, the closest an answer on a context of its own came to the
    same text's `first` answer — 1.0 when every one is the same byte string).
    `embed_fresh` embeds each text alone, its keep fixed at 0 (app/rage/keep.py
    `fixed`); the texts go round, in a new order each round, until `creations`
    contexts were made. A non-finite answer is a wrong answer, not a
    variation: 0.0, as `fresh_loads` has it.

    COUNTED, NEVER ASSUMED (invariant 12; the review of 2026-11-12): a keep of
    0 frees the context only if no other request holds it longer — the engine
    keeps it for the longest keep asked (P11) — so another collection embedding
    on the same model, or the stream's own last keep, would answer every probe
    on ONE context and the pass would certify 300 creations nobody made.
    `counted()` is the engine's own count of its creations (an int); every
    round must have made exactly one context per text, or the pass is not
    measured (GateDeferred: ask again when nothing else holds the model). No
    count to read is a refusal (GateError): such a model is not admitted on
    creations the gate could not see.

    A READING MAY BE THE PAIR `(calls, creations)` — every call the run
    answered, and those it created a context for (the VeGa wrapper's count of
    the backend's own word, app/engines/run_check.py). Then the round is held to BOTH:
    as many calls as texts, a context created for each. The creations alone
    can add up wrongly: another collection's request has a context created in
    the round while one of the pass's own rides a kept one — the same number
    made, and one answer not from a context of its own. With the calls, any
    other request the run answered meanwhile defers the pass.

    With `stop_below` the pass ends after the first round whose answers came
    further than that from the texts' first ones (`fresh_loads`: the first
    missed reproduction ends the pass), reporting the contexts made so far;
    `missed`, given, gets (the text's index in `texts`, the context's number)
    of the first answer that was not its first's bytes.

    A ROUND THAT SOMETHING ELSE TOUCHED IS ASKED AGAIN, NOT COUNTED, where
    the caller says so: `retry(tries)` is called after the `tries`-th such
    round of the same texts and returns True once it has waited for the
    model to be left to the pass (app/engines/run_check.py: the other collections on
    the model stand aside while its gate runs), False to defer the pass. Its
    answers are not examined — they were not given on contexts of their own,
    which is all this pass measures — and the same texts are asked again in
    the same order. Without `retry` the first such round defers the pass
    (München, 2026-11-11: two spaces on one model deferred each other's pass
    every time, ~16 minutes an attempt)."""
    if counted is None:
        raise GateError("this engine creates its context per request, and the gate can count "
                        "none of its creations: it is not admitted until they are counted "
                        "(docs/notes/idle-context-brief.md §10, the wrapper's count)")
    import random
    import numpy as np
    if not texts or len(first) != len(texts):
        raise GateError(f"the fresh-context pass has {len(texts)} text(s) and "
                        f"{len(first)} first answer(s) to hold them to")
    want = [np.asarray(v, dtype="<f4").tobytes() for v in first]
    rng = random.Random(seed + b"/contexts")
    made = 0
    closest = 1.0
    while made < creations:
        order = list(range(len(texts)))
        rng.shuffle(order)
        order = order[:creations - made]
        tries = 0
        while True:
            before = counted()
            got = embed_fresh([texts[k] for k in order])
            after = counted()
            if len(got) != len(order):
                raise GateError(f"the encoder returned {len(got)} vectors for {len(order)} texts")
            calls, contexts = _round_counts(before, after, len(order))
            if contexts == len(order) and calls == len(order):
                break
            tries += 1
            if retry is not None and retry(tries):
                continue
            raise GateDeferred(
                f"the fresh-context pass: {len(order)} requests with a keep of 0 made "
                f"{'an unknown number of' if contexts is None else contexts} "
                f"context(s)" + ("" if calls in (None, len(order)) else
                                 f" while the run answered {calls} call(s)") +
                ("" if retry is None else f" (the round was asked {tries} time(s))") +
                f" — another request held the context, or the count was not read; "
                f"asked again when nothing else uses the model")
        for k, v in zip(order, got):
            arr = np.asarray(v, dtype="<f4")
            if not np.all(np.isfinite(arr)):
                return made + len(order), 0.0
            if arr.tobytes() != want[k]:
                if missed is not None and not missed:
                    missed.append((k, made + order.index(k) + 1))
                closest = min(closest, min(cosine(v, first[k]), 1.0 - 1e-12))
        made += len(order)
        if stop_below is not None and closest < stop_below:
            break
    return made, closest


#: THE ENGINE'S OWN SWITCH, in the run's stated `engine.env` (the engine as
#: launched, VeGa's wrapper's word): only an engine started with it can move
#: its weights off the card. LocalAI lists `"parks": true` on the FILE's word
#: alone; without the switch the park is 412 `cannot_park`, the model stays
#: loaded and the evictor stops it as before (Tensor, parking-step-2.md §12)
PARK_SWITCH = {"GGML_SYCL_PARKABLE": "1"}


def can_park(engine: Any) -> bool | None:
    """Whether the stated engine was started so that its weights can leave
    the card; None where the statement lists no environment (the runner is
    asked instead). A run whose engine cannot park never parks, whatever its
    model's file says: it is asked no park cycle and held to none."""
    env = engine.get("env") if isinstance(engine, dict) else None
    if not isinstance(env, dict):
        return None

    def on(value: Any) -> bool:
        # AS THE ENGINE READS IT: any value but nothing and zero switches it
        # on ("2", "01", " 1" park as "1" does — the third read of
        # 2026-11-26). A value that is no number is taken as ON: a run asked
        # for cycles it cannot count is refused, which errs the safe way
        text = str(value).strip() if value is not None else ""
        if not text:
            return False
        try:
            return int(text) != 0
        except ValueError:
            return True
    return any(on(env.get(k)) for k in PARK_SWITCH)


#: `parker.park()`'s answers besides a refusal's own word
PARKED, PARK_BUSY = "parked", "busy"
#: a refusal's word (LocalAI's error `type`) that REFUSES the run, and those
#: that defer the pass at once; any other answer is asked again, bounded
PARK_NEVER = "cannot_park"
PARK_BROKE = "model_stopped"
PARK_LATER = {
    "host_memory_floor": "the host has no room above its floor to hold this model's weights now",
    "parking_off": "parking is off at the runner (its host floor reads 0) though the gate set it",
}


def park_cycles(texts: Sequence, ask, first: Sequence[Sequence[float]], seed: bytes, parker,
                cycles: int = PARK_CYCLES, *,
                exactness: str = EXACT) -> tuple[int, float, float | None, float | None]:
    """(cycles counted, the closest an answer after a return came to the same
    text's `first` answer — 1.0 when every one is the same byte string, the
    median seconds of a park, of a return). `ask(text)` embeds one text
    alone, and is itself the request that brings the weights back.
    (0, 1.0, None, None) for a model that does not park (`parker.parks()`
    False, asked now that the model is loaded): the gate asks nothing.

    ONE CYCLE, COUNTED, NEVER ASSUMED (invariant 12; Tensor's steps,
    parking-step-2.md §10, each shown on the card and behind the wrapper,
    2026-11-26). The engine's own counts are read (`parker.counts()`: parks,
    returns, parked — of weights that left and that came back, never of
    attempts); the model is left a second without a request and parked; the
    counts must read one park more, and parked; the next text asked IS the
    return; the counts must read one return more, and not parked. Then the
    answer is held to the same text's first, as a fresh context's is.

      - NOT A CYCLE, and it proves nothing either way: a park refused because
        the model works (`PARK_BUSY`), counts that moved by more or less than
        the cycle's own, a model the runner no longer holds — the keeper, a
        question, another collection parked, woke or stopped the model
        meanwhile. The text is asked (which loads or returns the model), the
        cycle is asked again (`parker.retry`), and past its bound the pass is
        DEFERRED with the last reason, never passed.
      - A RETURN THE CARD REFUSES for want of room is the asker's to wait
        out: `ask` raises its own deferral.
      - COUNTS THAT STARTED AGAIN BETWEEN THE PARK AND THE ANSWER are a
        return that FAILED and a load that answered in its place: HTTP 200,
        the same vectors, a new process under the SAME run id with valid
        receipts — nothing a caller sees says it was not a cycle (Tensor's
        junction run; its own tool took it for one). The run is REFUSED AS A
        RUN THAT PARKS — `ParkRefused`, and NO statement: nothing is written
        from a run before its cycles are counted, so nothing wrong was
        written, and a FAIL kept for the run would stop its collection even
        with `park: true` taken out again. Without that line the model does
        not park, its statement stands and the run is the run it was.
        Unless Louise itself stopped the parked model in that moment
        (`parker.stopped_by_node()`: a question took the card, another gate
        reloaded the shared load) — its own doing, noted where every process
        reads it, and not a cycle.
      - A PARK THAT BROKE ITS BACKEND (`model_stopped`: LocalAI stopped the
        model in the park's place) refuses the run the same way.
      - A PARK THE RUNNER WILL NEVER MAKE (`cannot_park`: the file says
        `park: true` and the engine was not started so that its weights can
        leave the card) refuses it with that word; a host with no room above
        its floor at this moment defers it.
      - NO COUNTS TO READ: the clause cannot be checked, and a model that
        parks is not admitted on cycles nobody counted.
      - AN ANSWER AFTER A RETURN THAT IS NOT THE TEXT'S FIRST refuses the run
        the same way, for the same reason: a NaN (the asker hands the answer
        as the engine gave it, not after the client's retry —
        `embeddings.unhealed`), other bytes where the collection asks
        `exactness = "exact"`, or further than NEAR_VARIATION where it asks
        "near". Within that bound a near collection's run is admitted, and
        what its returns differ by is in the statement's `load_variation`.
        THE PASS NEVER MAKES A FAILING STATEMENT: a run that parks badly is
        the run it was once it no longer parks (the second read of
        2026-11-26: an inexact return kept a FAIL that outlived `park: true`)."""
    if not parker.parks():
        return 0, 1.0, None, None
    import random
    import statistics as stats
    import time
    import numpy as np
    if not texts or len(first) != len(texts):
        raise GateError(f"the park-cycles pass has {len(texts)} text(s) and {len(first)} first answer(s) "
                        f"to hold them to")
    unread = 0
    while parker.counts() is None:
        unread += 1
        if unread > 2 or not parker.retry(unread):
            # LocalAI lists `"parks": true` on the FILE's word; an engine that
            # cannot park answers its status "Unimplemented", and the route 500
            # (Tensor, parking-step-2.md §12, measured 2026-11-26)
            raise ParkRefused(_not_admitted_to_park(
                "this model's file says `park: true`, and the gate can read none of the engine's counts of "
                f"its parks and returns (LocalAI's /backend/monitor, asked {unread} time(s)): a park cycle "
                "nobody counted is not a cycle", ""))
    parker.prepare()
    want = [np.asarray(v, dtype="<f4").tobytes() for v in first]
    rng = random.Random(seed + b"/parks")
    done, closest = 0, 1.0
    parks_s: list[float] = []
    returns_s: list[float] = []
    order: list[int] = []
    while done < cycles:
        if not order:
            order = list(range(len(texts)))
            rng.shuffle(order)
        k = order.pop()
        tries = 0
        while True:
            not_one = ""                     # why this was not a cycle
            v, park_s, return_s = None, 0.0, 0.0
            before = parker.counts()
            if before is None:
                not_one = "the engine's counts could not be read (the runner did not hold the model)"
            elif before[2]:
                not_one = "the model was found parked before the cycle began"
            else:
                parker.idle()
                t0 = time.monotonic()
                how = parker.park()
                park_s = time.monotonic() - t0
                if how == PARK_NEVER:
                    raise ParkRefused(_not_admitted_to_park(
                        "the model's file says `park: true` and the runner will not park it (cannot_park: "
                        "its engine does not move its weights off the card)", ""))
                if how == PARK_BROKE:
                    raise ParkRefused(_not_admitted_to_park(
                        f"park cycle {done + 1}: the park broke the model's backend and LocalAI stopped it "
                        f"(model_stopped)", ""))
                if how in PARK_LATER:
                    raise GateDeferred(f"the park-cycles pass, cycle {done + 1} of {cycles}: "
                                       f"{PARK_LATER[how]} — nothing is certified, and it is tried again")
                if how != PARKED:
                    not_one = ("the model was busy and was not parked (another request reached it)"
                               if how == PARK_BUSY else f"the runner did not park the model ({how})")
                else:
                    due = (before[0] + 1, before[1], 1)
                    mid = parker.counts()
                    if mid != due:
                        not_one = (f"after the park the engine counts {mid} where {due} was due (parks, "
                                   f"returns, parked): something else parked, woke or restarted the model")
                    else:
                        t0 = time.monotonic()
                        v = ask(texts[k])
                        return_s = time.monotonic() - t0
                        due = (mid[0], mid[1] + 1, 0)
                        after = parker.counts()
                        if after is not None and (after[0] < mid[0] or after[1] < mid[1]):
                            if not parker.stopped_by_node():
                                raise ParkRefused(_not_admitted_to_park(
                                    f"park cycle {done + 1}: the weights did not come back from host "
                                    f"memory — the engine's counts STARTED AGAIN between the park and the "
                                    f"answer ({mid} then {after}: parks, returns, parked) and a load "
                                    f"answered in their place",
                                    " Nothing else says so: HTTP 200, the same vectors, the same run id, "
                                    "valid receipts."))
                            not_one = ("Louise itself stopped the parked model before it was asked (a "
                                       "question took the card, a load its room, another gate its load)")
                        elif after != due:
                            not_one = (f"after the return the engine counts {after} where {due} was due: "
                                       f"something else parked or woke the model")
                        else:
                            break
            # NOT A CYCLE. Whatever state the model is in — parked by another,
            # stopped, never loaded — one text puts it back on the card for
            # the next try; its answer is not counted and not judged
            if v is None:
                ask(texts[k])
            tries += 1
            if not parker.retry(tries):
                raise GateDeferred(
                    f"the park-cycles pass, cycle {done + 1} of {cycles}: {not_one} ({tries} time(s)) — "
                    f"not a cycle, and nothing is certified on it; tried again when nothing else uses "
                    f"the model")
        arr = np.asarray(v, dtype="<f4")
        done += 1
        if not np.all(np.isfinite(arr)):
            raise ParkRefused(_not_admitted_to_park(
                f"park cycle {done}: the first answer after the weights came back from host memory is not "
                f"a number (a NaN, as the engine gave it)", ""))
        if arr.tobytes() != want[k]:
            apart = min(cosine(v, first[k]), 1.0 - 1e-12)
            if exactness == EXACT or apart < NEAR_VARIATION:
                raise ParkRefused(_not_admitted_to_park(
                    f"park cycle {done}: the answer after the weights came back from host memory is not "
                    f"the same text's first answer (cosine {apart:.7f}; "
                    + ("its collection asks `exactness = \"exact\"`: bytes or nothing)" if exactness == EXACT
                       else f"under the near-exact bound {NEAR_VARIATION})"), ""))
            closest = min(closest, apart)
        parks_s.append(park_s)
        returns_s.append(return_s)
    return done, closest, stats.median(parks_s), stats.median(returns_s)


def _not_admitted_to_park(what: str, more: str) -> str:
    """The refusal, WITH ITS WAY OUT IN THE FIRST 400 CHARACTERS: the worker's
    event is cut at 500 and its control row at 400 (`run_check.embed_allowed`)."""
    return (f"{what}. NOT ADMITTED AS A RUN THAT PARKS, and no statement is kept. Take `park: true` out of "
            f"the model's file and it is the run it was (its statement stands), or fix the engine: the "
            f"gate runs again for another run of the model, or within the hour for this one.{more}")


def _round_counts(before, after, asked: int) -> tuple[int | None, int | None]:
    """`(calls, contexts)` a round made, between two readings of the engine's
    count (`fresh_contexts`): an int is its creations — the calls are then
    taken as asked — a pair is `(calls, creations)`. `(None, None)` where a
    reading is missing or the two are not of one kind."""
    pair = isinstance(before, tuple)
    if before is None or after is None or pair != isinstance(after, tuple):
        return None, None
    if pair:
        return after[0] - before[0], after[1] - before[1]
    return asked, after - before


#: the runs a space's gate validates (03 §3.3): its documents, its queries in
#: an asymmetric space, and its figures where it embeds them (`space.figures`,
#: amended 2026-12-13) — one statement per run and role
DOCUMENT, QUERY, FIGURES = "document", "query", "figures"
ROLES = (DOCUMENT, QUERY, FIGURES)


def gate_set(codex: Codex, role: str) -> str:
    """The id of the set `role` is gated on: the figure set for figures
    (`space.figures.calibration.set`), the space's set otherwise."""
    if role == FIGURES:
        if codex.space.figures is None:
            raise GateError("this space embeds no figures: it has no figure run to gate "
                            "(09 §9.3 space.figures)")
        return codex.space.figures.calibration["set"]
    return codex.space.calibration.set


def figures_of(codex: Codex):
    """`space.figures`, or GateError where the space embeds none."""
    fi = getattr(codex.space, "figures", None)
    if fi is None:
        raise GateError("this space embeds no figures: it has no figure run to gate "
                        "(09 §9.3 space.figures)")
    return fi


def figure_items(codex: Codex, figures: Sequence[bytes] | None = None) -> list:
    """The figure set as the gate sends it: each figure prepared by the
    space's `figures.input` (`calibration.figure_inputs`, the stage's own
    rule) as an image input with no text — the client puts
    `space.document.instruction` before it, as before every document
    (app/engines/embeddings.py `_documents`), so the reference, the gate and the
    vectors written are one function."""
    from app.vega import tag as vtag
    fi = codex.space.figures
    if fi is None:
        raise GateError("this space embeds no figures (09 §9.3 space.figures)")
    raws = list(figures) if figures is not None else cal.verify_images(fi.calibration["set"])
    return [vtag.Image(text="", png=p.encoded) for p in cal.figure_inputs(raws, fi.input)]


def gate_texts(codex: Codex, role: str, items: Sequence | None = None) -> list:
    """The items as the gate sends them for `role`: the space's set (a
    pair space's from its member, `items`); on the query side each as one
    text, with the space's instruction before it; on the figures side the
    figure set's 32, prepared (`figure_items`; `items` the figures' bytes,
    where the caller holds them). One definition, so the stored CPU
    reference is made of exactly what the gate compares."""
    if role not in ROLES:
        raise GateError(f"role is one of {', '.join(ROLES)}, got {role!r}")
    if role == FIGURES:
        return figure_items(codex, items)
    if items is None:
        if cal.form(codex) != "text":
            raise GateError("a pair space's calibration set travels in its member "
                            "(09 §9.12); the gate is given it, and was not")
        items = cal.verify(codex.modality, codex.space.calibration.set)
    texts = list(items)
    if role == "query":
        if codex.space.query.encoder is None:
            raise GateError("this space is symmetric: it has no query run to gate — "
                            "queries and documents come from one run (03 §3.3)")
        texts = [cal.query_text(t) for t in texts]
        instruction = codex.space.query.instruction
        if instruction:
            texts = [f"{instruction}{t}" for t in texts]
    return texts


def run_gate(codex: Codex, *, reference: Sequence[Sequence[float]],
             embed, seed: bytes | None = None,
             collection_id: str | None = None,
             role: str = "document",
             stated: StatedRun | None = None,
             embed_one=None, contribute=None,
             items: Sequence[cal.Item] | None = None,
             cpu_reference: tuple[str, Sequence[Sequence[float]]] | None = None,
             reload: Callable[[], None] | None = None,
             exactness: str = EXACT,
             fresh=None, park=None) -> Run:
    """One pass: embed all 512, draw the quorum, compare.

    `park`: the model's parker (app/engines/run_check.py `Parker`), asked whether
    the model parks once it is loaded; where it does, the sixteen are asked
    again after PARK_CYCLES park-and-return cycles, each counted by the
    engine (`park_cycles`).

    `cpu_reference`: (the CPU twin's run, its 512 vectors) — the stored CPU
    reference (docs/notes/near-exact-runs.md §2): every answer's cosine to it
    is kept, and a worst below CPU_REVIEW_LINE fails the run.

    `reload`: loads the model afresh. Given it, the fresh-load half of
    invariant 12 is measured here (§3): NEAR_LOADS loads, each asking the
    sixteen and SWEEP prefixes of the longest item one at a time in its own
    order. Every text one byte string: exact. Otherwise the closest two
    answers of a text are `load_variation`, and the run is near-exact only
    where `exactness` is NEAR — never downgraded unasked.

    `fresh`: for a model that creates its context per request
    (`context_on_demand`), embeds each text alone on a context of its own. The
    sixteen and the longest texts are then asked on FRESH_CONTEXTS of them
    and held to their first answers (`fresh_contexts`); what they differ by
    counts toward the run's variation exactly as its loads' does — exact
    means bytes there too. None for every other model: nothing is asked.

    `embed(texts) -> list[list[float]]` is injected rather than imported so
    the gate stays a pure function of what the endpoint returned — the
    caller owns the HTTP client, its timeout and its bounded wait
    (CLAUDE.md: a pipeline thread never waits without a bound on an
    optional subsystem).

    `role="query"` gates an asymmetric space's QUERY run: the same texts
    with `space.query.instruction` prefixed, against the member's
    `query_vectors` (09 §9.12) — the caller passes those as `reference` and
    the query encoder as `embed`.

    WHAT THE ANSWERS DEPEND ON BESIDES THE RUN (03 §3.3). `embed_one` embeds
    the sixteen fingerprint texts one at a time, as the endpoint returned
    them: their hash is the run's FINGERPRINT, evidence in the statement and
    never a check the worker repeats (dd9bef4). `contribute` embeds the same
    sixteen the way this peer really contributes — its batching, its
    concurrency; equal bytes mean the run is batch-invariant at those
    settings, and a run that is not is validated for single-text work only.
    The batching fault that silently corrupted 714 books (2026-07) is a
    property of a run's settings: measured here, never assumed.

    THE FORM THE PIPELINE WRITES (09 §9.12, amended 2026-10-08). `items` is
    the space's set as its encoder is fed it (`calibration.items`): a text
    space's texts, read from the platform when not given; a PAIR space's
    pairs, which travel in its member, so the caller that holds the member
    passes them. On the document side a pair is embedded as a pair — every
    pass, the fingerprint and the batches alike — and the query side gets
    each item as one text (`calibration.query_text`).
    """
    texts = gate_texts(codex, role, items)
    # 512 texts, or the figure set's 32 (09 §9.12): every pass below is over
    # the set's own size
    size = cal.IMAGE_SIZE if role == FIGURES else cal.SIZE
    if len(texts) != size:
        raise GateError(f"the {role} set holds {len(texts)} items, 09 §9.12 fixes {size}")
    if len(reference) != size:
        raise GateError(f"the calibration member carries {len(reference)} "
                        f"reference vectors, the set has {size}")

    seed = seed if seed is not None else os.urandom(32)
    universe = [str(i) for i in range(size)]
    drawn = sample(seed, codex.space.calibration.n, universe)
    sampled = tuple(int(i) for i in drawn)

    # The benchmark is measured on the same pass (03 §3.3). `tokens` is the
    # encoder's own count where the endpoint reports one; absent that, the
    # honest denominator is the set's own token estimate, so this is a
    # LOWER bound on throughput rather than an invented number.
    tokens = sum(max(1, cal.item_chars(t) // 4) for t in texts)

    taken = invariant = reproducible = None
    first_miss: str | None = None
    variation = 1.0
    loads = 1
    contexts, across_contexts = 0, 1.0
    parks, across_parks, park_s, return_s = 0, 1.0, None, None
    if embed_one is not None:
        from . import fingerprint
        sixteen = [texts[i] for i in fingerprint.indices(texts)]
        single = embed_one(sixteen)
        taken = fingerprint.of(single)
        # invariant 12, in another order (the fresh-load half stays the
        # measurement harness's: llama-intel-arc-b70 capture.py)
        again = list(reversed(embed_one(list(reversed(sixteen)))))
        reproducible = reproduces(single, again)
        # how far apart the two passes are: 1 when byte-equal; carried in the
        # statement, which is what a write is admitted by (`runs.passing`)
        variation = 1.0 if reproducible else min(
            (cosine(a, b) for a, b in zip(single, again)), default=0.0)
        if park is not None:
            # A MODEL THAT PARKS, and before the passes that cost minutes: a
            # pass that is refused or deferred here has spent the set and the
            # sixteen, not the fresh loads and the 300 contexts behind them
            parks, across_parks, park_s, return_s = park_cycles(
                sixteen, getattr(park, "ask", None) or (lambda t: embed_one([t])[0]),
                list(single), seed or b"", park, exactness=exactness)
            variation = min(variation, across_parks)
        # THE FIRST MISSED REPRODUCTION ENDS THE MEASURING (operator,
        # 2026-12-19): past the bound its collection holds it to, no later
        # pass can admit the run — the 300 contexts and the fresh loads are
        # skipped, or stop at their own first miss
        bound = 1.0 if exactness == EXACT else NEAR_VARIATION

        def item(t) -> str:
            """An item in words: its index in the calibration set, or the
            sweep prefix's length."""
            if t in texts:
                return f"item {texts.index(t)} of the set"
            body = t[1] if isinstance(t, tuple) else t
            return f"a prefix of the longest item, {len(str(body).split())} words"
        # WHAT FAILED BEFORE IS ASKED FIRST (operator, 2026-12-19): the fresh
        # contexts, then the batches, then the fresh loads; the whole set last
        if fresh is not None and variation >= bound and reproducible is not False:
            # short and long, each on a context of its own, held to what the
            # same text answered at the head of this pass
            long = longest(texts, LONG_PROBE)
            probes = sixteen + long
            first = single if len(single) == len(probes) else \
                list(single[:len(sixteen)]) + (embed_one(long) if long else [])
            missed: list = []
            contexts, across_contexts = fresh_contexts(probes, fresh, first, seed or b"",
                                                       counted=getattr(fresh, "creations", None),
                                                       retry=getattr(fresh, "retry", None),
                                                       stop_below=bound, missed=missed)
            variation = min(variation, across_contexts)
            if missed and first_miss is None:
                k, n = missed[0]
                first_miss = f"the fresh contexts: {item(probes[k])}, on context {n}"

        if contribute is not None:
            # THE LONG TEXTS TOO (2026-11-02, München's gut-diag): gutenberg's
            # batch 16 answered the five longest texts of the set wrong (cosine
            # 0.91–0.99 to the member) while each alone was right, and this
            # check — the sixteen fingerprint texts, all short — said "as one
            # text at a time". So the batches also carry the set's longest
            # texts, cut where the space cuts them, together in one request.
            # The fault was the old engine's (c0fd786 + P5): on 16acc89 the
            # 16 longest in one request are byte-equal to one at a time
            # (approved-encoders.md); the check stays, per run.
            long = longest(texts, LONG_PROBE)
            single = single + (embed_one(long) if long else [])
            batched = contribute(sixteen + long)
            invariant = batch_invariant(single, batched)
            if not invariant and exactness == NEAR and len(batched) == len(single):
                # BATCHES HELD TO THE RUN'S OWN BOUND (operator, 2026-11-01,
                # choice B): a near-exact run's batched answers may differ in
                # their last bits from its single-text ones, as its loads may;
                # within NEAR_VARIATION they are the same run's answers, and
                # the difference counts toward the run's variation. Further
                # apart, the batching is refused as before — and the run stays
                # what its single-text answers make it, for one text a request
                apart = min((cosine(a, b) for a, b in zip(single, batched)), default=0.0)
                invariant = apart >= NEAR_VARIATION
                if invariant:
                    variation = min(variation, apart)
        if reload is not None and variation >= bound and reproducible is not False:
            # the sweep cuts the longest TEXT into prefixes; a figure has no
            # prefix, and the figure set already spans its sizes
            swept = [] if role == FIGURES else sweep(texts, SWEEP, codex.space.ctx)
            missed = []
            asked = sixteen + swept
            loads, across = fresh_loads(asked, embed_one, reload, seed or b"",
                                        stop_below=bound, missed=missed)
            variation = min(variation, across)
            if missed and first_miss is None:
                k, n = missed[0]
                first_miss = f"the fresh loads: {item(asked[k])}, on load {n}"

    # THE WHOLE SET LAST (operator, 2026-12-19: what failed first, what passed
    # last): tolerance, the CPU reference and the benchmark
    started = time.monotonic()
    got = embed(texts)
    elapsed = max(time.monotonic() - started, 1e-9)

    if len(got) != size:
        raise GateError(f"the encoder returned {len(got)} vectors for "
                        f"{size} items")
    for i, v in enumerate(got):
        if len(v) != codex.space.dim:
            raise GateError(f"item {i}: the encoder returned {len(v)} "
                            f"dimensions, the space is {codex.space.dim}")
    if cal.ignored_inputs(texts, got):
        raise GateError(f"the run answered the {size} {role} items with one vector: it "
                        f"did not read them (for figures, an engine without the image "
                        f"path, v520/engine/0060)")

    all_cos = tuple(cosine(got[i], reference[i]) for i in range(size))
    cpu_run = cpu_cos = None
    if cpu_reference is not None:
        cpu_run, cpu_vectors = cpu_reference
        if len(cpu_vectors) != size:
            raise GateError(f"the stored CPU reference holds {len(cpu_vectors)} vectors, "
                            f"the set has {size}")
        cpu_cos = tuple(cosine(got[i], cpu_vectors[i]) for i in range(size))

    return Run(
        space_id=codex.space_id,
        collection_id=collection_id or codex.collection_id,
        set_id=gate_set(codex, role),
        seed=seed, sampled=sampled,
        cosines=tuple(all_cos[i] for i in sampled),
        all_cosines=all_cos,
        tolerance=float(codex.space.tolerance),
        min_pass=codex.space.calibration.min_pass,
        max_input_tokens=codex.space.ctx,
        tokens_per_s=int(tokens / elapsed),
        stated=stated, fingerprint=taken, batch_invariant=invariant, role=role,
        reproducible=reproducible, cpu_run=cpu_run, cpu_cosines=cpu_cos,
        load_variation=variation, loads=loads,
        contexts=contexts, context_variation=across_contexts,
        park_cycles=parks, park_variation=across_parks,
        park_s=park_s, return_s=return_s,
        exactness=NEAR if (exactness == NEAR and variation < 1.0) else EXACT,
        cpu_line=cpu_review_line(stated.engine if stated is not None else None),
        quant=quant_level(stated.engine if stated is not None else None),
        first_miss=first_miss,
    )


def statement(run: Run, codex: Codex, key, *, now: str) -> dict[str, Any]:
    """09 §9.12's *peer's calibration statement* — an envelope under
    `louise/calibration/v1`, kept in `state/` and published in this peer's
    digest. This is what every other document means by "a compliant
    encoder"; the space author's calibration MEMBER is a different object
    defined in the same section."""
    if codex.version >= ENGINE_VERSION:
        return _statement_run(run, key, now=now)
    body = {
        "kind": "louise-calibration-run", "version": 1,
        "space_id": run.space_id,
        "collection_id": run.collection_id,
        "set": run.set_id,
        "encoder_image": codex.space.encoder.image,
        "encoder_weights": codex.space.encoder.weights,
        "seed": run.seed.hex(),
        "sampled": list(run.sampled),
        "passed": run.passed,
        "worst": f"{run.worst:.6f}",
        "median": f"{run.median:.6f}",
        "max_input_tokens": run.max_input_tokens,
        "tokens_per_s": run.tokens_per_s,
        "key": env.key_text(key.verify_key),
        "time": now,
    }
    return env.sign(env.CALIBRATION, body, key)


#: 09 §9.12's statement versions: what is WRITTEN, and what is READ. Version
#: 3 is the options amendment's (operator, 2026-10-03): its `engine` may carry
#: `options`. "A version-2 statement stays valid as written and is read
#: beside version 3: its run is unchanged, and gating it again would
#: recompute a verdict already held" — so 2 is read for ever, and 1 with it.
STATEMENT_VERSION = 3
#: Version 4 is the VeGa amendment's (2026-10-08; 09 §9.12, §9.18): "a
#: backend engine's run; every other run is stated at 3". No key was added;
#: a backend engine is told by `${BACKEND}/` in its program (09 §9.3), and
#: a reader of version 3 would take its tree digest for an image.
BACKEND_STATEMENT_VERSION = 4
#: Version 5 (2026-10-31, operator's choice C; docs/notes/near-exact-runs.md
#: §4): every run's statement — a backend engine's or not, told as before by
#: `${BACKEND}/` in its program — with `exactness`, `loads`, `load_variation`
#: and `cpu_reference`. Versions 3 and 4 stay read: "exact, one load, no CPU
#: reference".
NEAR_EXACT_VERSION = 5
NEAR_EXACT_KEYS = ("exactness", "loads", "load_variation", "cpu_reference")
#: Version 6 (2026-11-11, operator's choice B: "the signed proof says how many
#: fresh contexts the run was tested on"): a version-5 body with `contexts` —
#: the contexts of their own the gate's probes were asked on, each counted by
#: the engine as created — and `context_variation`, the closest an answer on
#: one came to the same text's first ("1": the same bytes). Written for a run
#: that creates its context per request (`context_on_demand`) ALONE, as
#: version 4 was for a backend engine's run: no other statement moves.
CONTEXTS_VERSION = 6
CONTEXTS_KEYS = ("contexts", "context_variation")
STATEMENT_VERSIONS = (1, 2, 3, 4, 5, 6)


def on_demand(engine: Any) -> bool:
    """Does the stated engine create its context per request — its load
    options list `context_on_demand` (app/engines/model_load.py, the one reading)?"""
    from app.engines import model_load
    options = engine.get("options") if isinstance(engine, dict) else None
    return isinstance(options, dict) and model_load.options_on_demand(options)


def statement_version(engine: Any, contexts: int = 0) -> int:
    """The version a statement is written at: 6 for a run that creates its
    context per request (its engine says so, or the gate asked it on fresh
    contexts), 5 for every other since 2026-10-31 (NEAR_EXACT_VERSION: how
    exact it is and how it stands against the stored CPU reference are part
    of every verdict). Before it, 4 for a backend engine's run and 3 for
    every other; those stay read as written."""
    return CONTEXTS_VERSION if contexts or on_demand(engine) else NEAR_EXACT_VERSION


def _statement_run(run: Run, key, *, now: str) -> dict[str, Any]:
    """09 §9.12's body at version 3 — at 4 for a backend engine's run
    (`statement_version`): "this RUN, on this peer, is compliant
    with this space" (dd9bef4). A peer keeps one per run it has validated,
    and a vector is written only from an answer naming a run with a passing
    one. Version 2 is this body with an engine that cannot carry `options`;
    "Version 1 of this body carried `encoder_image` … in place of the run,
    and had no fingerprint."

    THE ENGINE IS CHECKED BEFORE IT IS SIGNED, by the rules a Codex holds
    an engine to (09 §9.3): a statement is published, and a peer that
    adopted one naming a malformed engine — `options` naming a file no
    weights digest covers, say — could not repair it.

    IT NEEDS A RUN TO NAME. 03 §3.3: "An endpoint that states no run
    identity cannot be held to a validated run: a peer may search with it
    and writes nothing through it" — so for such an endpoint the gate's
    verdict is reported and no statement is kept, because there is nothing
    a later answer could be matched against."""
    if run.stated is None:
        raise GateError(
            "the endpoint states no run identity (no `Louise-Run` on its answers), "
            "so this pass cannot be kept: a calibration statement says WHICH run "
            "is compliant, and a vector is written only from an answer naming a "
            "validated one (03 §3.3). Search works through such an endpoint; "
            "writing needs an encoder that states the run of every answer: "
            "`api = \"vega\"`, whose receipts name it (docs/notes/vega.md)")
    if run.fingerprint is None or run.batch_invariant is None:
        raise GateError("a version-2 statement carries the run's fingerprint and "
                        "whether it is batch-invariant; this pass measured neither")
    if run.role not in ROLES:
        raise GateError(f"role is one of {', '.join(ROLES)}, got {run.role!r}")
    try:
        _validate_stated_engine(run.stated.engine)
    except CodexError as e:
        raise GateError(f"the run's engine cannot be signed into a statement: {e}") from e
    body = {
        "kind": "louise-calibration-run",
        "version": statement_version(run.stated.engine, run.contexts),
        "space_id": run.space_id,
        "collection_id": run.collection_id,
        "set": run.set_id,
        "role": run.role,
        "run": run.stated.run_id,
        "engine": run.stated.engine,
        "encoder_weights": run.stated.weights,
        "driver": run.stated.driver,
        "fingerprint": run.fingerprint,
        "batch_invariant": run.batch_invariant,
        "seed": run.seed.hex(),
        "sampled": list(run.sampled),
        "passed": run.passed,
        "worst": f"{run.worst:.6f}",
        "median": f"{run.median:.6f}",
        "max_input_tokens": run.max_input_tokens,
        "tokens_per_s": run.tokens_per_s,
        "key": env.key_text(key.verify_key),
        "time": now,
    }
    if body["version"] >= 5:
        # how exact the run is, and how it stands against the stored CPU
        # reference (docs/notes/near-exact-runs.md §4)
        body["exactness"] = run.exactness
        body["loads"] = run.loads
        body["load_variation"] = _decimal(run.load_variation)
        body["cpu_reference"] = (None if run.cpu_run is None else
                                 {"run": run.cpu_run, "worst": f"{run.cpu_worst:.6f}",
                                  "median": f"{run.cpu_median:.6f}"})
    if body["version"] >= CONTEXTS_VERSION:
        # the fresh contexts, counted, in the signed proof (operator, 2026-11-11: B)
        body["contexts"] = run.contexts
        body["context_variation"] = _decimal(run.context_variation)
    return env.sign(env.CALIBRATION, body, key)


def _decimal(x: float) -> str:
    """A load variation as 09 §9.1's decimal string: "1" when the answers
    were byte-equal, and never a string that reads as 1 when they were not
    (0.99999999 is not exact, and rounded to six places it would say so)."""
    if x >= 1.0:
        return "1"
    out = f"{x:.9f}"
    return "0.999999999" if out.startswith("1") else out


def _validate_stated_engine(engine: Any) -> None:
    from .codex import _validate_engine
    _validate_engine(engine_from_dict(engine, "engine"), "engine")


def read_statement(envelope_: dict[str, Any]) -> dict[str, Any]:
    """The body of a calibration statement, verified. A statement that does
    not verify under `louise/calibration/v1` is not one, and a version this
    build does not implement is refused, never half-read (09 §9.18)."""
    body = env.verify(env.CALIBRATION, envelope_)
    if body.get("kind") != "louise-calibration-run":
        raise GateError(f"not a calibration statement: kind="
                        f"{body.get('kind')!r}")
    version = body.get("version")
    if isinstance(version, bool) or version not in STATEMENT_VERSIONS:
        raise GateError(f"calibration statement version {version!r}; this build reads "
                        f"{', '.join(str(v) for v in STATEMENT_VERSIONS)} (09 §9.18)")
    if version == 2 and isinstance(body.get("engine"), dict) and "options" in body["engine"]:
        raise GateError("a version-2 calibration statement names an engine without "
                        "`options`; one that carries them is a version-3 body (09 §9.12)")
    if version >= 2:
        # 09 §9.12, §9.18 (the VeGa amendment): version 4 is written for a
        # backend engine's run ALONE, and a backend engine is admitted from
        # it — below it `${BACKEND}` is a placeholder the schema does not know
        engine = body.get("engine")
        args = engine.get("args") if isinstance(engine, dict) else None
        backend = is_backend_args(args)
        carries = isinstance(args, list) and any(
            isinstance(a, str) and BACKEND_PLACEHOLDER in a for a in args)
        if version < BACKEND_STATEMENT_VERSION and carries:
            raise GateError(
                f"a version-{version} calibration statement names an engine carrying "
                f"{BACKEND_PLACEHOLDER}; a backend engine's run is stated at version "
                f"{BACKEND_STATEMENT_VERSION} or later (09 §9.3, §9.12)")
        if version == BACKEND_STATEMENT_VERSION and not backend:
            raise GateError(
                f"a version {version} calibration statement is written for a backend "
                f"engine's run alone ({BACKEND_PLACEHOLDER}/ in its program); every "
                f"other run is stated at {STATEMENT_VERSION} (09 §9.12, §9.18)")
        missing = [k for k in NEAR_EXACT_KEYS if k not in body]
        if version >= 5 and missing:
            raise GateError(f"a version-5 calibration statement carries "
                            f"{', '.join(NEAR_EXACT_KEYS)}; this one lacks {', '.join(missing)}")
        if version >= 5 and body.get("exactness") not in (EXACT, NEAR):
            raise GateError(f"exactness is {EXACT!r} or {NEAR!r}, got {body.get('exactness')!r}")
        if version >= CONTEXTS_VERSION:
            missing = [k for k in CONTEXTS_KEYS if k not in body]
            if missing:
                raise GateError(f"a version-{CONTEXTS_VERSION} calibration statement carries "
                                f"{', '.join(CONTEXTS_KEYS)}; this one lacks {', '.join(missing)}")
            n = body["contexts"]
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                raise GateError(f"contexts is a whole number, got {n!r}")
    return body


def benchmarks_entry(body: dict[str, Any]) -> dict[str, Any]:
    """The digest's `benchmarks` row (09 §9.9), keyed by `space_id`.

    Keyed by space because that is how 04 §4.5 reads it: "a peer with no
    such entry being unscored here, since a rate measured on another
    encoder says nothing about this one"."""
    if body.get("version", 1) >= 2:
        # §9.9 version 2: the engine of "the validated run this peer
        # contributes with", by its id
        from .codex import canonical_json, digest
        return {"space_id": body["space_id"],
                "encoder_engine": digest(canonical_json(body["engine"])),
                "encoder_weights": body["encoder_weights"],
                "tokens_per_s": body["tokens_per_s"]}
    return {"space_id": body["space_id"],
            "encoder_image": body["encoder_image"],
            "encoder_weights": body["encoder_weights"],
            "tokens_per_s": body["tokens_per_s"]}
