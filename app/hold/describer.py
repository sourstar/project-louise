"""THE DESCRIBER: a step-sister's method, run (stage (c); 02 §2.7, 03 §3.2
`read-gate`, 09 §9.3 `step_of.method`, 09 §9.5 "A step-sister's record";
docs/notes/derived-reading-amendment.md §4 and §8).

Four things, each a pure function of what it is given, so the gate and the
read run are tested without a card:

- `prepare`: the figure's deterministic resize, byte for byte as 09 §9.3
  fixes `step_of.method.input`, and `input_sha256` over the RGB8 PIXELS (not
  the encoded file, so an encoder's version cannot move it);
- `Describer`: one reading of one prepared figure by the node's describer, an
  OpenAI-compatible chat call with the image as a data URI, greedy and seeded;
- `read_gate`: invariant 12 applied to a generative method — the read set's
  16 figures read one at a time, again in reverse order, over three fresh
  loads, and at the producer's slots; every reading must give back its own
  BYTES, or the run FAILS;
- `read_batch`: the read run's unit. OPTION B (operator, 2026-11-29: "I now
  coose B Louise knows what's the fucking model"): the describer's model file
  is hashed before the batch and after it, and the batch is written only if
  both equal the pin the gate passed (`step_of.method.config`); and the load
  in force (VeGa's `/vega/loads`, Architecture the same day) is read before
  and after, the same run both times, with the Codex's weights and engine.
  Otherwise it DEFERS, never as an error. A record names no run: its method
  is the Codex's.

Where the describer's model file is read from is injected (`config_digest`):
the node fact is München's to give (docs/notes/derived-reading-amendment.md
§8), and the gate and the run are the same whichever it is.

STANDARD, WRITTEN DOWN (CLAUDE.md, "do not reinvent the wheel"): the call is
the OpenAI chat-completions image input (`image_url` with a `data:` URI),
which LocalAI's llama.cpp backend serves with its `mmproj`; the resize is
Pillow's own filter, LANCZOS for a reading and the image embedder's own for a
figure vector (`fitted`, app/hold/image_embedders.py), pinned by version in
`resizer`; the reading files are
written write-then-rename (POSIX `rename(2)` is atomic on one filesystem), as
every other corpus file here. A signed per-answer receipt (VeGa's, for an
Embedding) would replace the config pin once VeGa issues one for a
generative answer; it does not (Tensor, 2026-11-29).
"""
from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import re
import io
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from app.plugins.step import source as step_source

from . import attribution

#: the filters a figure's resize may name (09 §9.3 `input.resizer`): Pillow's
#: own, by the name its `Image.Resampling` gives them. A reading's input is
#: LANCZOS; a figure vector's is its image embedder's (BICUBIC for Nemotron's
#: projector, app/hold/image_embedders.py — the filter the engine itself
#: resamples with, so it is asked to resample nothing more)
FILTERS = ("lanczos", "bicubic")


#: the resampler this platform pins (requirements.txt `pillow==`), as
#: `step_of.method.input.resizer` and `space.figures.input.resizer` name it
def resizer_name(filter: str = "lanczos") -> str:
    import PIL
    if filter not in FILTERS:
        raise ValueError(f"a figure's resize filter is one of {', '.join(FILTERS)}, got {filter!r}")
    return f"pillow-{PIL.__version__}/{filter}"


def rule_filter(rule: dict[str, Any]) -> str:
    """The filter `rule`'s `resizer` names, where it is this platform's Pillow
    — ValueError otherwise: another Pillow may round a pixel otherwise, and
    other pixels are other inputs (09 §9.3 `figures.input`)."""
    named = rule.get("resizer")
    filter = str(named).rpartition("/")[2] if isinstance(named, str) else ""
    if filter not in FILTERS or named != resizer_name(filter):
        raise ValueError(
            f"the space prepares its figures with {named!r} and this platform resizes with "
            f"{resizer_name(filter if filter in FILTERS else 'lanczos')!r}: other pixels are "
            f"other inputs (09 §9.3 `figures.input`)")
    return filter


#: the fresh loads of the read gate (03 §3.2: "over three fresh loads")
FRESH_LOADS = 3
#: how long one reading may take: a 35B model on a large figure, bounded
#: (CLAUDE.md: a pipeline thread never waits without a bound)
CALL_TIMEOUT_S = 600.0
#: how often a streamed reading asks whether a question came (R1); the claim
#: it reads is memoised for GATE_POLL_S (0.1 s) in app/rage/dispatch.py
CANCEL_POLL_S = 0.1


class DescribeError(Exception):
    """The describer could not be asked (unreachable, crashed): the figure
    DEFERS — a deferral, never an error on a document (CLAUDE.md)."""


class ConfigMoved(DescribeError):
    """The describer's model file is not the one the gate passed, before or
    after a batch: the batch is not written and DEFERS (option B)."""


class ReadCancelled(Exception):
    """A person's question took the card while a figure was being read (the
    read stage's R1, docs/notes/step-read-stage.md §1): the answer's stream
    was closed, nothing of it is written, and the figure is read again later
    (a reading is idempotent: greedy, the same carry key). Not a deferral and
    never an error."""


class GateFailed(Exception):
    """The read gate's verdict: the method does not reproduce its own bytes."""


# --------------------------------------------------------------------------
# the input: 09 §9.3 `step_of.method.input`, byte for byte

@dataclass(frozen=True)
class Prepared:
    """A figure as the engine receives it."""
    encoded: bytes          # the pixels encoded as `input.format`
    input_sha256: str       # SHA-256 over the RGB8 pixels, rows top to bottom
    size: tuple[int, int]   # (width, height) after the rule


def scaled(width: int, height: int, max_side: int) -> tuple[int, int]:
    """The size 09 §9.3's rule gives: the longer side L to `max_side` when it
    exceeds it, the other S to max(1, round(S × max_side / L)), ROUND HALF TO
    EVEN computed exactly (a Fraction, never a float); never enlarged."""
    if width < 1 or height < 1 or max_side < 1:
        raise ValueError(f"a figure and max_side are positive, got {width}×{height}, {max_side}")
    long_ = max(width, height)
    if long_ <= max_side:
        return width, height
    short = min(width, height)
    other = max(1, round(Fraction(short * max_side, long_)))   # Fraction rounds half to even
    return (max_side, other) if width >= height else (other, max_side)


def fitted(width: int, height: int, max_side: int, grid: int) -> tuple[int, int]:
    """The size 09 §9.3's rule gives where the input names a `grid` — THE
    ENGINE'S OWN RULE (operator, 2026-12-15: "Match the model: bicubic at
    1120"): llama.cpp's `mtmd_image_preprocessor_longest_edge` (tools/mtmd,
    7c02357, the Pixtral projector Nemotron's is). Where the longer side L
    exceeds `max_side`, each side becomes floor(side / (L / max_side)), in
    IEEE-754 doubles as the engine computes it (Python's floats are those
    doubles, so the same quotients floor the same way); then each side is
    rounded UP to a multiple of `grid` (the projector's patch × its merge, 28).
    An image so prepared is one the engine copies as it is: its sides are on
    the grid and within `max_side`, so its own resize has nothing to do, and
    the pixels the model sees are the ones `input_sha256` covers.

    NEVER ENLARGED (operator, the same day: "If the original image is smaller
    it shall not be upscaled since no new details can be generated"): a figure
    within `max_side` keeps its size but for the grid's rounding, at most
    grid − 1 pixels a side, which the engine applies to every image whatever
    it is sent."""
    if width < 1 or height < 1 or max_side < 1 or grid < 1:
        raise ValueError(f"a figure, max_side and grid are positive, got {width}×{height}, "
                         f"{max_side}, {grid}")
    long_ = max(width, height)
    if long_ > max_side:
        ratio = long_ / max_side                  # double(max(w, h)) / longest_edge
        width, height = math.floor(width / ratio), math.floor(height / ratio)
        if width < 1 or height < 1:
            # the engine refuses it too: "image dimensions must be positive after resizing"
            raise ValueError(f"a {long_}-pixel side brings the other below one pixel at {max_side}")
    return -(-width // grid) * grid, -(-height // grid) * grid


def prepare_by_rule(figure: bytes, rule: dict[str, Any]) -> Prepared:
    """`figure` prepared by an input rule as the Codex holds it (09 §9.3
    `space.figures.input`, `step_of.method.input`): its `max_side`, `format`,
    the filter its `resizer` names — refused (ValueError) where that is not
    this platform's Pillow — and its `grid` where it names one."""
    return prepare(figure, max_side=int(rule["max_side"]), format=rule.get("format", "png"),
                   filter=rule_filter(rule), grid=rule.get("grid"))


def prepare(figure: bytes, *, max_side: int, format: str = "png", filter: str = "lanczos",
            grid: int | None = None) -> Prepared:
    """The figure decoded, its EXIF orientation applied, an alpha channel
    composited over white, converted to 8-bit RGB with NO colour profile
    applied, sized by `scaled` — or by `fitted` where the rule names a
    `grid` — and resampled ONCE from those pixels with Pillow's `filter`
    (LANCZOS for a reading), encoded as `format`."""
    from PIL import Image, ImageOps
    if format != "png":
        raise ValueError(f"input.format is 'png' (09 §9.3), got {format!r}")
    if filter not in FILTERS:
        raise ValueError(f"input.resizer's filter is one of {', '.join(FILTERS)}, got {filter!r}")
    with Image.open(io.BytesIO(figure)) as im:
        im.load()
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            im = Image.alpha_composite(white, rgba)
        rgb = im.convert("RGB")
    size = (scaled(rgb.width, rgb.height, max_side) if grid is None
            else fitted(rgb.width, rgb.height, max_side, int(grid)))
    if size != rgb.size:
        rgb = rgb.resize(size, Image.Resampling.BICUBIC if filter == "bicubic"
                         else Image.Resampling.LANCZOS)
    pixels = rgb.tobytes()
    assert len(pixels) == size[0] * size[1] * 3
    out = io.BytesIO()
    rgb.save(out, format="PNG", optimize=False)      # no text chunks, no profile
    return Prepared(encoded=out.getvalue(), input_sha256=hashlib.sha256(pixels).hexdigest(),
                    size=size)


# --------------------------------------------------------------------------
# one reading

@dataclass(frozen=True)
class Reading:
    """What the method answered for one figure: its text byte-exact, and
    `unread` "refused" or "empty" where it gave none (a RESULT: under greedy
    decoding it comes back the same, 09 §9.5)."""
    text: str
    unread: str | None
    #: the answer stopped at `max_tokens` (`finish_reason` "length"): its text
    #: is a FRAGMENT, never written as a reading (`read_batch` records it as a
    #: fault). Not part of the reading file: a cut reading is never one.
    cut: bool = False
    #: what the attribution check found and did (`checked`): None where the
    #: method has no check or the reading agreed with the record
    check: dict[str, Any] | None = field(default=None, compare=False)

    @property
    def output_sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def reading_of(answer: dict[str, Any]) -> Reading:
    """An OpenAI chat-completions answer read as a Reading. A refusal is what
    the API says is one (`message.refusal`), never guessed from the words."""
    try:
        choice = answer["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise DescribeError(f"the describer's answer has no message: {str(answer)[:200]}") from e
    # CUT AT THE LIMIT (the operator, 2026-11-30, on two masterpieces ending
    # mid-sentence at 512): the OpenAI API's own word for it, never guessed
    cut = isinstance(choice, dict) and choice.get("finish_reason") == "length"
    refusal = msg.get("refusal")
    if isinstance(refusal, str) and refusal:
        return Reading(text="", unread="refused")
    text = msg.get("content")
    if not isinstance(text, str):
        text = ""
    if not text.strip():
        return Reading(text="", unread="empty", cut=cut)
    return Reading(text=text, unread=None, cut=cut)


def warm_through_room(server: str, model: str, post: Callable[..., Any], *,
                      ensure: Callable[..., Any] | None = None) -> None:
    """THE DESCRIBER'S LOAD GOES THROUGH LOUISE'S ROOM (München, 2026-11-30
    22:04Z: the 35B loaded inside LocalAI by a plain request beside six
    resident models, no room made, nothing counted against the host; the
    card's overflow went to the driver's GTT and filled the host into the
    kernel's global OOM). A cold describer is loaded by
    `model_load.ensure_loaded` (`ensure`), with one minimal request: room made
    for it first, and the load deferred where it would page beside work or
    past the host's floor (`model_evict.make_room`): `model_load.LoadDeferred`
    is raised, never sent. Loaded already, or a runner that cannot say:
    nothing is done here."""
    if ensure is None:
        from app.engines import model_load
        ensure = model_load.ensure_loaded
    url = f"{server.rstrip('/')}/v1/chat/completions"

    def send(bound_s: float) -> Any:
        return post(url, json={"model": model, "stream": False, "temperature": 0, "max_tokens": 1,
                               "messages": [{"role": "user", "content": "OK"}]}, timeout=bound_s)
    ensure(server, model, send, caller="describer")


@dataclass
class Describer:
    """The node's describer, asked through its OpenAI-compatible endpoint
    (`server` is the model server's base URL, `model` the describer's name
    there). `method` is the Codex's `step_of.method`."""
    server: str
    model: str
    method: dict[str, Any]
    post: Callable[..., Any] | None = None       # injected in tests; app.engines.httpc.post otherwise
    #: the cold load's hook, `model_load.ensure_loaded`'s signature; with a
    #: `post` injected and none given, a test's endpoint with no runner to ask
    ensure: Callable[..., Any] | None = None
    #: the streamed call, `(url, body, timeout) -> context manager of a
    #: response` (`read_stream`); injected in tests, the process's client otherwise
    stream: Callable[..., Any] | None = None

    def warm(self, post: Callable[..., Any]) -> None:
        """The describer loaded through Louise's room before its request
        (`warm_through_room`)."""
        if self.ensure is None and self.post is not None:
            return
        warm_through_room(self.server, self.model, post, ensure=self.ensure)

    def body(self, prepared: Prepared) -> dict[str, Any]:
        d = self.method["decoding"]
        image = "data:image/png;base64," + base64.b64encode(prepared.encoded).decode("ascii")
        return {"model": self.model, "stream": False,
                "temperature": 0, "top_k": 1, "seed": int(d["seed"]),
                "max_tokens": int(d["max_tokens"]), "cache_prompt": False,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": self.method["prompt"]["text"]},
                    {"type": "image_url", "image_url": {"url": image}}]}]}

    def correction_body(self, prepared: Prepared, first: str, prompt: str) -> dict[str, Any]:
        """The attribution check's correction (`checked`): the reading's own
        exchange — the method's prompt with the figure, the model's text —
        and then the correction prompt, with the same decoding."""
        b = self.body(prepared)
        b["messages"] = b["messages"] + [{"role": "assistant", "content": first},
                                         {"role": "user", "content": prompt}]
        return b

    def read(self, prepared: Prepared, *, body: dict[str, Any] | None = None) -> Reading:
        post = self.post
        if post is None:
            from app.engines import httpc
            post = httpc.post
        try:
            self.warm(post)
            # the card refused the describer its memory (its vision encode's pool at 11:54Z,
            # 2026-11-30): the oldest idle model unloaded, asked once more
            from app.engines import model_evict
            r = model_evict.ask_once_more(self.server, self.model, lambda: post(
                f"{self.server.rstrip('/')}/v1/chat/completions", json=body or self.body(prepared),
                timeout=CALL_TIMEOUT_S))
        except Exception as e:                           # noqa: BLE001 — unreachable: a deferral
            raise DescribeError(f"the describer could not be asked: {type(e).__name__}: {e}") from e
        if r.status_code != 200:
            raise DescribeError(f"the describer answered HTTP {r.status_code}: {r.text[:200]}")
        _used(self.server, self.model)
        return reading_of(r.json())

    def read_stream(self, prepared: Prepared, cancelled: Callable[[], bool], *,
                    poll_s: float = CANCEL_POLL_S, body: dict[str, Any] | None = None) -> Reading:
        """The same reading, STREAMED, so that it can be given up (the read
        stage's R1): while it runs, `cancelled()` is asked every `poll_s`, and
        where it says so the answer's stream is CLOSED — the model server sees
        its client go and llama.cpp stops the slot — and `ReadCancelled` is
        raised: nothing is written. Asked before the first token too, where
        the image's prompt is processed and no chunk arrives to look between.

        The text is the concatenation of the stream's `delta.content`, which
        under greedy decoding is the non-streamed answer's: the read gate
        reads in this mode and holds it to one non-streamed reading
        (`read_gate`'s `stream` check, app/hold/read_run.py). A 503
        `no_room_on_device` before the stream makes room once and asks once
        more (`model_evict.ask_once_more`'s rule, streamed).

        STANDARD, WRITTEN DOWN: OpenAI's chat-completions streaming, server-sent
        events (`data: {chunk}` lines, `data: [DONE]` last), as LocalAI serves
        it; the close is HTTP's own (the connection dropped)."""
        post = self.post
        if post is None:
            from app.engines import httpc
            post = httpc.post
        stream = self.stream or _httpx_stream
        url = f"{self.server.rstrip('/')}/v1/chat/completions"
        body = (body or self.body(prepared)) | {"stream": True}
        try:
            self.warm(post)
        except Exception as e:                           # noqa: BLE001 — unreachable: a deferral
            raise DescribeError(f"the describer could not be asked: {type(e).__name__}: {e}") from e
        for attempt in (1, 2):
            if cancelled():
                raise ReadCancelled("a question came before the figure was sent")
            try:
                with stream(url, body, CALL_TIMEOUT_S) as r:
                    if r.status_code != 200:
                        r.read()
                        if attempt == 1 and _room_made(self.server, self.model, r):
                            continue
                        raise DescribeError(f"the describer answered HTTP {r.status_code}: "
                                            f"{r.text[:200]}")
                    got = _consume(r, cancelled, poll_s)
                    _used(self.server, self.model)
                    return got
            except (DescribeError, ReadCancelled):
                raise
            except Exception as e:                       # noqa: BLE001 — unreachable: a deferral
                raise DescribeError(f"the describer could not be asked: {type(e).__name__}: {e}") from e
        raise DescribeError("the describer was refused memory twice")   # pragma: no cover — the loop returns



@contextlib.contextmanager
def _httpx_stream(url: str, body: dict[str, Any], timeout: float):
    """The process's client (app/engines/httpc.py), streamed."""
    from app.engines import httpc
    with httpc.client().stream("POST", url, json=body, timeout=timeout) as r:
        yield r


def _used(server: str, model: str) -> None:
    """A FIGURE DESCRIBED: the describer's real use, in the one table every
    role writes (app/engines/model_use.py) — a gate's readings write nothing
    (`model_use.not_work`, app/hold/read_run.py `gate`). Unwritten (#228,
    2026-12-15), the describer was a model "loaded by hand" to the eviction,
    its use read off its CPU at whichever process's reading: a refused
    re-check at 13:03:22Z found it "used more recently, +1 s from the
    horizon" and gutenberg's vector leg stayed withheld."""
    from app.engines import model_use
    model_use.touch(server, model)


def _room_made(server: str, model: str, r: Any) -> bool:
    """A 503 `no_room_on_device` answered by unloading the oldest idle model
    (`model_evict.room_for_refused`, the question's models kept): True where
    room was made and the figure may be sent once more."""
    from app.engines import httpc, model_evict
    if httpc.no_room(r) is None:
        return False
    try:
        return bool(model_evict.room_for_refused(server, model,
                                                 protect=model_evict.question_models()).fits)
    except Exception:                                    # noqa: BLE001 — no room: the refusal stands
        return False


def _consume(r: Any, cancelled: Callable[[], bool], poll_s: float) -> Reading:
    """A streamed answer read to its end, or closed where `cancelled()` says
    so (a watcher thread: a blocked read is woken only by the close)."""
    done = threading.Event()
    gave_up = threading.Event()

    def watch() -> None:
        while not done.wait(poll_s):
            if cancelled():
                gave_up.set()
                try:
                    r.close()
                except Exception:                        # noqa: BLE001 — closed or not, the reader stops
                    pass
                return
    watcher = threading.Thread(target=watch, name="read-cancel", daemon=True)
    watcher.start()
    text: list[str] = []
    finish = None
    refusal = ""
    try:
        for line in r.iter_lines():
            if gave_up.is_set():
                break
            if not line or not line.startswith("data:"):
                continue                                 # a comment, an event name, a blank
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error") is not None:
                err = obj["error"]
                raise DescribeError(f"the describer's stream ended in an error: "
                                    f"{str(err.get('message') if isinstance(err, dict) else err)[:200]}")
            choice = (obj.get("choices") or [{}])[0]
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or {}
            if isinstance(delta.get("content"), str):
                text.append(delta["content"])
            if isinstance(delta.get("refusal"), str):
                refusal += delta["refusal"]
            finish = choice.get("finish_reason") or finish
    except DescribeError:
        raise
    except Exception as e:                               # noqa: BLE001 — closed under us, or cut off
        if gave_up.is_set():
            raise ReadCancelled("a question came while the figure was read: its stream was "
                                "closed") from e
        raise DescribeError(f"the describer's stream broke: {type(e).__name__}: {e}") from e
    finally:
        done.set()
    if gave_up.is_set():
        raise ReadCancelled("a question came while the figure was read: its stream was closed")
    if finish is None:
        raise DescribeError("the describer's stream ended before its last chunk (no finish_reason)")
    return reading_of({"choices": [{"finish_reason": finish,
                                    "message": {"content": "".join(text), "refusal": refusal or None}}]})


# --------------------------------------------------------------------------
# the read gate (03 §3.2 `read-gate`)

@dataclass
class GateVerdict:
    """What the read gate measured. `passed` only if EVERY reading gave back
    the first reading's bytes for its figure."""
    passed: bool
    readings: int
    figures: int
    slots: int
    mismatches: list[dict[str, Any]] = field(default_factory=list)
    texts: dict[str, str] = field(default_factory=dict)   # figure sha256 → output sha256
    #: the readings were STREAMED, as the read stage reads (`Describer.read_stream`),
    #: and one unstreamed reading gave the same bytes
    stream: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "readings": self.readings, "figures": self.figures,
                "slots": self.slots, "mismatches": self.mismatches, "outputs": self.texts,
                "stream": self.stream}


def read_gate(figures: Sequence[tuple[str, Prepared]], read: Callable[[Prepared], Reading],
              reload: Callable[[], None], *, slots: int = 1,
              loads: int = FRESH_LOADS,
              unstreamed: Callable[[Prepared], Reading] | None = None) -> GateVerdict:
    """The read set's figures `(figure sha256, prepared)` read one at a time,
    again in reverse order, over `loads` fresh loads (`reload` before each),
    and then all at once over `slots` concurrent requests where the producer
    runs more than one. Every reading must equal the first reading of its
    figure, byte for byte. Where `read` streams (the read stage's mode),
    `unstreamed` reads the first figure once more without a stream: its bytes
    must be the streamed ones too, so the mode is part of what passed."""
    if not figures:
        raise ValueError("the read gate reads its set's figures; none were given")
    first: dict[str, str] = {}
    mismatches: list[dict[str, Any]] = []
    count = 0

    def note(sha: str, r: Reading, how: str) -> None:
        nonlocal count
        count += 1
        out = f"{r.unread or ''}:{r.output_sha256}"
        if sha not in first:
            first[sha] = out
        elif first[sha] != out:
            mismatches.append({"figure": sha, "how": how, "first": first[sha], "again": out})

    for load in range(loads):
        reload()
        for sha, p in figures:
            note(sha, read(p), f"load {load + 1}, in order")
        for sha, p in reversed(figures):
            note(sha, read(p), f"load {load + 1}, reversed")
    if slots > 1:
        with ThreadPoolExecutor(max_workers=slots) as pool:
            for (sha, _), r in zip(figures, pool.map(lambda fp: read(fp[1]), figures)):
                note(sha, r, f"{slots} slots at once")
    if unstreamed is not None:
        sha, p = figures[0]
        note(sha, unstreamed(p), "once unstreamed")
    return GateVerdict(passed=not mismatches, readings=count, figures=len(figures), slots=slots,
                       mismatches=mismatches, texts=dict(first), stream=unstreamed is not None)


# --------------------------------------------------------------------------
# the read run's unit

@dataclass(frozen=True)
class Figure:
    """One figure of a source record, as the read run is given it."""
    source_uid: str
    content_hash: str       # the source record's, in the snapshot read
    snapshot: str           # the source snapshot read (step_of.snapshot)
    figure_sha256: str      # as the source record's figure names it
    load: Callable[[], bytes]
    #: the record fields the method reads, `(name, value)` pairs: part of what
    #: a reading is a function of, so of the carry key (Architecture,
    #: 2026-11-29). The prompt quotes none; the attribution check reads the
    #: record's maker and date (`attribution.as_fields`, operator 2026-12-06,
    #: "B"), empty where the method has no check
    fields: tuple = ()
    #: her SLICE for this reading (the source plugin's `read_slices`: the
    #: Met's view, department and photo; the operator, 2026-11-30), written
    #: in the reading's `source` — "" where the source plugin names none
    slice: str = ""


def source_of(fig: "Figure") -> dict[str, Any]:
    """A reading's `source`: the record and snapshot it was read against,
    and her slice where the source plugin names one."""
    src = {"uid": fig.source_uid, "content_hash": fig.content_hash, "snapshot": fig.snapshot}
    if fig.slice:
        src["slice"] = fig.slice
    return src


def carry_key(fig: "Figure", method: dict[str, Any]) -> str:
    """EVERYTHING A READ TAKES, hashed (Architecture, 2026-11-29): the figure's
    bytes (by its sha256), the whole method (weights, engine, prompt,
    decoding and input rules) and exactly the record fields the
    prompt reads. A reading is carried only under the same key."""
    from .codex import canonical_json
    return hashlib.sha256(canonical_json([
        fig.figure_sha256,
        hashlib.sha256(canonical_json(method)).hexdigest(),
        hashlib.sha256(canonical_json(sorted([list(kv) for kv in fig.fields]))).hexdigest(),
    ])).hexdigest()


def read_key(fig: "Figure", method: dict[str, Any]) -> str:
    """What the FIRST reading of a figure is a function of: its bytes and the
    method without its attribution check. A reading whose record's maker or
    date moved keeps it, and only the check runs again (`carry`, RULE 1)."""
    from .codex import canonical_json
    m = {k: v for k, v in method.items() if k != "check"}
    return hashlib.sha256(canonical_json([
        fig.figure_sha256, hashlib.sha256(canonical_json(m)).hexdigest()])).hexdigest()


def checked(method: dict[str, Any], fig: "Figure", r: Reading,
            correct: Callable[[str], Reading]) -> Reading:
    """THE ATTRIBUTION CHECK (operator, 2026-12-06, "B"; app/hold/attribution.py):
    the reading's maker and date against the source record's (`fig.fields`).
    Where they disagree, the model is asked once to correct its text
    (`correct(prompt)`: the correction prompt in the reading's own exchange,
    `Describer.correction_body`); what still disagrees after it — or all of
    it, where the correction was refused, empty or cut — is CUT, sentence by
    sentence. The reading returned carries `check`: the first text, what
    disagreed, the correction, what still did and the sentences cut. A
    method with no check, an unread reading and a fragment pass unchanged."""
    c = method.get("check")
    if not c or r.unread is not None or r.cut:
        return r
    a = attribution.of_fields(fig.fields)
    ds = attribution.disagreements(r.text, a)
    if not ds:
        return r
    fixed = correct(attribution.correction_prompt(c["prompt"]["text"], a, ds))
    usable = fixed.unread is None and not fixed.cut
    base = fixed.text if usable else r.text
    still = attribution.disagreements(base, a)
    text, removed = attribution.cut(base, still)
    record = {"version": int(c["version"]), "read": r.text,
              "disagreed": [d.as_dict() for d in ds],
              "corrected": fixed.text if usable else None,
              "correction": None if usable else ("cut" if fixed.cut else fixed.unread),
              "still": [d.as_dict() for d in still], "cut": removed}
    if not text.strip():
        return Reading(text="", unread="empty", check=record)
    return Reading(text=text, unread=None, check=record)


def figure_origin_hash(data: bytes) -> str:
    """09 §9.5's `origin_hash` of a step-sister's record: the figure's BLAKE2b-128."""
    return step_source.origin_hash(data)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def reading_file(fig: Figure, data: bytes, prepared: Prepared, r: Reading,
                 method: dict[str, Any] | None = None) -> bytes:
    """A reading file's bytes (app/plugins/step/source.py): canonical, so an
    unchanged reading re-written is the same bytes."""
    body = {"source": source_of(fig),
            "figure_sha256": fig.figure_sha256, "figure_origin_hash": figure_origin_hash(data),
            "text": r.text,
            "consistency": {"input_sha256": prepared.input_sha256, "output_sha256": r.output_sha256},
            "unread": r.unread,
            "carry_key": carry_key(fig, method) if method is not None else None}
    if method is not None and method.get("check"):
        # only under a method with a check, so a reading of a method without
        # one is the bytes it always was
        body["check"] = r.check
        body["read_key"] = read_key(fig, method)
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def held(corpus_root: Path, fig: Figure, method: dict[str, Any] | None = None) -> bool:
    """A reading already written for this figure of this record CONTENT,
    under the same carry key where `method` is given (`content_hash` covers
    the title and text, not a field in `extra` the prompt may read): not
    read again (RULE 1, invariant 2)."""
    p = Path(corpus_root) / step_source.reading_path(step_source.native_id(fig.source_uid,
                                                                           fig.figure_sha256))
    try:
        r = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return False
    src = r.get("source") or {}
    return (r.get("figure_sha256") == fig.figure_sha256
            and src.get("content_hash") == fig.content_hash
            # a record whose content held still while its slice moved (the
            # object went on view: GalleryNumber is in `extra`, which
            # content_hash does not cover) is CARRIED to its new slice
            and (src.get("slice") or "") == fig.slice
            and (method is None or r.get("carry_key") == carry_key(fig, method)))


def _dumps(r: dict[str, Any]) -> bytes:
    return json.dumps(r, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def carry(corpus_root: Path, fig: Figure, method: dict[str, Any]) -> bool:
    """THE READING CARRIED (RULE 1; the cascade, stage (d)): a reading of the
    SAME figure bytes (its native id is a function of the record's uid and the
    figure's sha256) whose record's metadata moved since — another
    `content_hash`, another source snapshot. Its text and input are a
    function of the figure and the method alone, so they are provably the
    same: only `source` is rewritten, and the model is not asked. False where
    there is nothing to carry: no reading, or one under another CARRY KEY
    (`carry_key`: another method, or another value of a field the prompt
    reads — then the figure is read again, Architecture, 2026-11-29)."""
    p = Path(corpus_root) / step_source.reading_path(step_source.native_id(fig.source_uid,
                                                                           fig.figure_sha256))
    try:
        r = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return False
    got = _carried(r, fig, method)
    if got is None:
        return False
    if got != r:
        _write(p, _dumps(got))
    return True


def _carried(r: Any, fig: Figure, method: dict[str, Any]) -> dict[str, Any] | None:
    """`carry`'s answer for a reading file's body `r`: the body this figure's
    reading has under `method` — `r` itself where nothing moved — or None
    where `r` cannot be carried and the figure is read again. `r` is never
    changed."""
    if not isinstance(r, dict) or r.get("figure_sha256") != fig.figure_sha256:
        return None
    r = dict(r)
    src = source_of(fig)
    key = carry_key(fig, method)
    if r.get("carry_key") != key:
        # THE FIRST READING KEPT (RULE 1): the same figure under the same
        # method but for its check, whose record's maker or date moved (or
        # the check itself changed). The first text is a function of the
        # figure and the method without the check, so it is kept; the check
        # runs again on it. Where it agrees with the record now, the reading
        # is rewritten with no model asked; where it disagrees, the model
        # must correct it, so it is read again (False).
        if not method.get("check") or r.get("read_key") != read_key(fig, method):
            return None
        first = (r.get("check") or {}).get("read", r.get("text"))
        if not isinstance(first, str):
            return None
        if r.get("unread") is None or r.get("check"):
            if attribution.disagreements(first, attribution.of_fields(fig.fields)):
                return None
            r["text"], r["unread"], r["check"] = first, None, None
            r["consistency"] = dict(r.get("consistency") or {},
                                    output_sha256=hashlib.sha256(first.encode("utf-8")).hexdigest())
        r["carry_key"] = key
    r["source"] = src
    return r


@dataclass(frozen=True)
class Sister:
    """Another step-sister held on this node, as a reading is carried from
    her (`carry_across`): her name, her corpus and her `step_of.method`."""
    name: str
    corpus_root: Path
    method: dict[str, Any]


def same_author(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two methods whose readings have ONE AUTHOR (CLAUDE.md, "every
    machine-made content names its author"; `reliability.author_of`: the
    model and every prompt it answers) and one first reading of a figure
    (`read_key`: the method but for its check). Only then is a reading made
    under one the reading the other would make. A method naming no author
    has none to share."""
    from . import reliability
    from .codex import CodexError
    try:
        if reliability.author_of(a) != reliability.author_of(b):
            return False
    except CodexError:
        return False
    return {k: v for k, v in a.items() if k != "check"} == {k: v for k, v in b.items() if k != "check"}


def carry_across(corpus_root: Path, fig: Figure, method: dict[str, Any],
                 sisters: Sequence[Sister]) -> str | None:
    """A READING MADE ONCE ON THE NODE (W7 of docs/notes/sisters-share-the-work.md;
    operator, 2026-12-20: "se ci sono lavori in corso da fare, questo viene
    fatto una sola volta"): the reading of this figure another step-sister
    holds, under a method of the SAME AUTHOR and the same `read_key`
    (`same_author`), written as this one's — her source and carry key, her
    attribution check run again on the first text without the model, as
    `carry` does for her own (`_carried`). The author travels with it: it is
    the reading this method's author makes, and nothing else is carried —
    another model, prompt or decoding is another author's reading, read
    again. The sister it came from, or None (nothing to carry: then she
    reads it). Her reading file is the bytes a reading of her own would be:
    nothing in it names the sister (step/source.py's form is fixed)."""
    rel = step_source.reading_path(step_source.native_id(fig.source_uid, fig.figure_sha256))
    mine = read_key(fig, method)
    for s in sisters:
        if not same_author(method, s.method) or read_key(fig, s.method) != mine:
            continue
        try:
            r = json.loads((Path(s.corpus_root) / rel).read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict) or r.get("figure_sha256") != fig.figure_sha256:
            continue
        # HERS, made under her method as it is now: the read key her check
        # writes, or — with no check — the carry key of the figure alone
        made = (r.get("read_key") == mine if s.method.get("check")
                else r.get("carry_key") == carry_key(dataclasses.replace(fig, fields=()), s.method))
        if not made:
            continue
        if method.get("check"):
            r = dict(r, read_key=mine)
        got = _carried(r, fig, method)
        if got is None:
            continue
        _write(Path(corpus_root) / rel, _dumps(got))
        return s.name
    return None


@dataclass
class BatchResult:
    written: int = 0
    carried: int = 0
    deferred: int = 0
    why: str | None = None
    #: figures the source does not hold yet: skipped, read by a later pass
    waiting: int = 0
    #: figures whose held bytes are not their sha256 (or do not decode): a
    #: FAULT recorded as that figure's error, kept out of later batches
    errors: int = 0


def figure_key(fig: "Figure") -> str:
    """A figure's key in the errors file: its record's origin (09 §9.5)."""
    return step_source.origin(fig.source_uid, fig.figure_sha256)


def read_errors(path: Path | None) -> dict[str, dict[str, Any]]:
    """The figures recorded as faults (`record_error`), by `figure_key`."""
    if path is None:
        return {}
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def is_cut(entry: dict[str, Any]) -> bool:
    """A fault that is a reading cut at max_tokens (not a fact about bytes)."""
    return "max_tokens" in str(entry.get("error") or "")


def stands(entry: dict[str, Any], run_id: str | None) -> bool:
    """Whether a recorded fault still keeps its figure out under `run_id`.
    A fault about BYTES (a sha256, a decode) always does. A CUT is a fact
    about the bytes AND the run that read them: under greedy decoding the
    same run cuts it again, another run may not (2026-12-17: 3 of 5 cut
    figures read whole after the engine moved from bec12474 to 3f11fb92;
    the 2 hieratic and demotic loops did not). So a cut stands only under
    the run it was recorded on; one recorded with no run (before this rule)
    is read once more, and records its run then."""
    if not is_cut(entry):
        return True
    return run_id is not None and entry.get("run_id") == run_id


def record_errors(path: Path | None, new: dict[str, dict[str, Any]],
                  cleared: Iterable[str] = ()) -> None:
    """Add `new` faults; drop the `cleared` keys (figures read again and
    written: `read_batch(again=True)`)."""
    cleared = set(cleared)
    if path is None or not (new or cleared):
        return
    held_ = {k: v for k, v in read_errors(path).items() if k not in cleared} | new
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps(held_, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _load_matches(load: Any, method: dict[str, Any]) -> str | None:
    """None where the load in force has the Codex's method's WEIGHTS; else
    what differs, in words.

    NOT THE ENGINE (the operator, 2026-12-06: the step-sister "is only tied
    to the model that embeds the description, not to the model that makes
    it"; and 2026-12-14, "fix the Met described and the Louvre described",
    met-described refusing every llama.cpp build after the one she was made
    on). As for an encoder (invariant 1: "any engine may contribute once its
    RUN passes the calibration gate"), a new engine is a new RUN, and no
    figure is read under a run until the read gate has passed on that very
    run (`read_run.gate_passed`, keyed on `run_id`). The Codex's `engine`
    stays the build she was made on."""
    if load.weights != method["model"]["weights"]:
        return f"the load in force has weights {load.weights}, not the Codex's"
    return None


#: how much of a cut reading's end its fault keeps
FRAGMENT_TAIL = 400


def fragment_of(text: str) -> dict[str, Any]:
    """WHAT A CUT READING WAS (the operator, 2026-12-17: "Check if the result
    is a long description or an error"): its length, its end, and whether it
    was LOOPING — the end's last 80 characters met three times or more in it,
    greedy decoding repeating itself — or a long description still going.
    Kept in the fault only (a fragment is never a reading, never published)."""
    tail = text[-80:]
    loops = len(tail) >= 40 and text.count(tail) >= 3
    out = {"chars": len(text), "words": len(text.split()), "looping": loops,
           "kind": "a loop: greedy decoding repeating itself" if loops else "a long description, still going",
           "head": text[:FRAGMENT_TAIL], "tail": text[-FRAGMENT_TAIL:]}
    if loops:
        # WHERE IT BEGAN to loop (2026-12-17, "figure out why"): the first
        # place the repeated unit occurs, and the description before it
        out["loop_from"] = _loop_start(text)
        out["before_loop"] = text[max(0, out["loop_from"] - FRAGMENT_TAIL):out["loop_from"]]
    return out


def _loop_start(text: str) -> int:
    """Where `text`'s closing repetition begins: its shortest repeating unit
    at the end (up to 200 characters), walked back while it repeats."""
    n = len(text)
    for size in range(1, min(200, n // 3) + 1):
        unit = text[n - size:]
        if text[n - 2 * size:n - size] == unit and text[n - 3 * size:n - 2 * size] == unit:
            i = n - size
            while i - size >= 0 and text[i - size:i] == unit:
                i -= size
            return i
    return max(0, text.find(text[-80:]))


def read_batch(corpus_root: Path, figures: Iterable[Figure], describer: Describer, *,
               pin: str, config_digest: Callable[[], str],
               load_of: Callable[[], Any], errors_path: Path | None = None,
               now: Callable[[], str] | None = None, again: bool = False,
               sisters: Sequence[Sister] = ()) -> BatchResult:
    """`again`: a faulted figure among them is read once more (`hold
    collection read --only FILE`), its fault replaced by what it
    gives now — a reading, or the fault again with what the reading was.
    `sisters`: the step-sisters whose readings of the same author are carried
    here before any figure is read (`carry_across`).

    Read one batch of figures and write their readings — only if, BEFORE
    the batch and AFTER it, the describer's model file hashes to `pin`
    (option B) AND the load in force (`load_of`: VeGa's `/vega/loads`, a
    StatedRun) is the same run both times, with the Codex's weights and engine
    (Architecture, 2026-11-29: the engine can change behind an unchanged
    YAML). A moved file or load, or an unreachable describer or VeGa, DEFERS
    the WHOLE batch: nothing of it is written, nothing errors.

    ONE FIGURE NEVER STALLS THE OTHERS (Architecture, 2026-11-29): a figure
    the source does not hold yet is skipped and counted `waiting`; one whose
    held bytes are not its sha256, or do not decode, is a FAULT, recorded in
    `errors_path` by `figure_key` (`hold collection show` names it) and kept
    out of every later batch until a human clears it — the rest are read."""
    out = BatchResult()
    todo = [f for f in figures]
    faulted = read_errors(errors_path)
    if not again:      # a cut is judged against the run once it is known (`stands`)
        todo = [f for f in todo if figure_key(f) not in faulted or is_cut(faulted[figure_key(f)])]
    pending = [f for f in todo
               if not held(corpus_root, f, describer.method)
               and not carry(corpus_root, f, describer.method)
               and carry_across(corpus_root, f, describer.method, sisters) is None]
    out.carried = len(todo) - len(pending)
    if not pending:
        return out
    want = pin.removeprefix("sha256:")
    try:
        before = config_digest().removeprefix("sha256:")
    except Exception as e:                               # noqa: BLE001 — the file unreadable: defer
        return BatchResult(carried=out.carried, deferred=len(pending),
                           why=f"the describer's model file could not be read: {e}")
    if before != want:
        return BatchResult(carried=out.carried, deferred=len(pending),
                           why=f"the describer's model file is sha256:{before}, not the pin {pin}")
    try:
        load_before = load_of()
    except Exception as e:                               # noqa: BLE001 — VeGa away: defer
        return BatchResult(carried=out.carried, deferred=len(pending),
                           why=f"the describer's load in force could not be read: {e}")
    differs = _load_matches(load_before, describer.method)
    if differs:
        return BatchResult(carried=out.carried, deferred=len(pending), why=differs)
    if not again:
        pending = [f for f in pending if figure_key(f) not in faulted
                   or not stands(faulted[figure_key(f)], load_before.run_id)]
    m = describer.method
    staged: list[tuple[Path, bytes]] = []
    read_keys: list[str] = []
    new_errors: dict[str, dict[str, Any]] = {}
    stamp = now or (lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    try:
        for f in pending:
            try:
                data = f.load()
            except Exception:                            # noqa: BLE001 — not held yet: waiting
                out.waiting += 1
                continue
            got = hashlib.sha256(data).hexdigest()
            fault = None
            if got != f.figure_sha256:
                fault = f"the held figure's bytes are sha256:{got}, not the sha256 its record names"
            else:
                try:
                    p = prepare(data, max_side=int(m["input"]["max_side"]), format=m["input"]["format"])
                except Exception as e:                   # noqa: BLE001 — undecodable bytes: a fault
                    fault = f"the figure does not decode: {type(e).__name__}: {e}"
            if fault:
                new_errors[figure_key(f)] = {"source": f.source_uid, "figure_sha256": f.figure_sha256,
                                             "snapshot": f.snapshot, "error": fault, "at": stamp()}
                continue
            r = describer.read(p)
            if r.cut:
                # a fragment is not a reading: under greedy decoding it comes
                # back cut every time, so it is a FAULT (kept out until a human
                # raises the method's max_tokens), never a deferral, never written
                new_errors[figure_key(f)] = {
                    "source": f.source_uid, "figure_sha256": f.figure_sha256, "snapshot": f.snapshot,
                    "error": f"the reading stopped at the method's max_tokens "
                             f"({int(m['decoding']['max_tokens'])}): a fragment, not written",
                    "fragment": fragment_of(r.text), "run_id": load_before.run_id, "at": stamp()}
                continue
            first = r
            r = checked(m, f, r, lambda prompt, p=p, first=first: describer.read(
                p, body=describer.correction_body(p, first.text, prompt)))
            n = step_source.native_id(f.source_uid, f.figure_sha256)
            staged.append((Path(corpus_root) / step_source.reading_path(n),
                           reading_file(f, data, p, r, m)))
            read_keys.append(figure_key(f))
        after = config_digest().removeprefix("sha256:")
        load_after = load_of()
    except Exception as e:                               # noqa: BLE001 — a deferral, whatever failed
        record_errors(errors_path, new_errors)           # a fault is a fact about bytes: kept
        return BatchResult(carried=out.carried, deferred=len(pending) - out.waiting - len(new_errors),
                           why=str(e), waiting=out.waiting, errors=len(new_errors))
    record_errors(errors_path, new_errors)
    out.errors = len(new_errors)
    deferred_here = len(staged)
    if after != want:
        return BatchResult(carried=out.carried, deferred=deferred_here, waiting=out.waiting,
                           errors=out.errors,
                           why=f"the describer's model file moved during the batch "
                               f"(sha256:{after}, the pin {pin})")
    if load_after.run_id != load_before.run_id:
        return BatchResult(carried=out.carried, deferred=deferred_here, waiting=out.waiting,
                           errors=out.errors,
                           why=f"the describer was reloaded during the batch "
                               f"({load_before.run_id[:23]}… then {load_after.run_id[:23]}…)")
    for path, data in staged:
        _write(path, data)
    # a figure read whole now (`again`, or a cut read under another run): its fault cleared
    record_errors(errors_path, {}, cleared=[k for k in read_keys if k in faulted])
    out.written = len(staged)
    return out


def served_yaml(answer: dict[str, Any]) -> bytes:
    """The model file's bytes from LocalAI's `GET /api/models/edit/<model>`
    answer, `{"name", "config": "<the YAML text>"}`. Measured on the node
    (München, 2026-11-29): `config` UTF-8-encoded is the file byte for byte
    (the describer's 826 bytes, sha256 56e0d6c1…; Nemotron's too). It is a UI
    endpoint, not a documented API, so an answer without `config` RAISES
    rather than hashing something else."""
    config = answer.get("config") if isinstance(answer, dict) else None
    if not isinstance(config, str):
        raise DescribeError("the model server's /api/models/edit answer carries no `config` text: "
                            "its behaviour changed, and the describer's file cannot be pinned")
    return config.encode("utf-8")


#: `parallel:<n>` in a model file's options, a JSON string or a YAML scalar
_PARALLEL = re.compile(r"(?<![\w-])parallel:\d+")


def slots_neutral(text: bytes) -> bytes:
    """THE SLOTS ARE THE RUN'S, NOT THE METHOD'S (operator, 2026-12-14: "Make
    the describer read several figures at once"; amendment to 09 §9.3
    `step_of.method.config`, docs/notes/describer-slots.md): the model file is
    pinned with its `parallel:<n>` read as `parallel:1`, so a held Codex pinned
    at one slot stays pinned, byte for byte, when the file runs more. Whether
    the readings are the same at n slots is not assumed: the read gate
    measures it at the run's own slots (03 §3.2 `read-gate`, "at the
    producer's own batch and slots"), and the stage asks no more at once than
    the passing gate measured."""
    return _PARALLEL.sub("parallel:1", text.decode("utf-8")).encode("utf-8")


def served_digest(server: str, model: str, *, get: Callable[..., Any] | None = None
                  ) -> Callable[[], str]:
    """`config_digest` over the describer's model file AS THE NODE SERVES IT
    (09 §9.3 `step_of.method.config`): LocalAI's `/api/models/edit/<model>`."""
    def digest() -> str:
        g = get
        if g is None:
            from app.engines import httpc
            g = httpc.get
        try:
            r = g(f"{server.rstrip('/')}/api/models/edit/{model}", timeout=30.0)
        except Exception as e:                           # noqa: BLE001 — unreachable: a deferral
            raise DescribeError(f"the model server could not be asked: {type(e).__name__}: {e}") from e
        if r.status_code != 200:
            raise DescribeError(f"the model server answered HTTP {r.status_code} for {model}'s file")
        return "sha256:" + hashlib.sha256(slots_neutral(served_yaml(r.json()))).hexdigest()
    return digest


def file_digest(path: Path) -> Callable[[], str]:
    """`config_digest` over a file the worker can read: its bytes' sha256."""
    def digest() -> str:
        return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return digest
