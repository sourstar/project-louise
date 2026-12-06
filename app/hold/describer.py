"""THE DESCRIBER: the platform's model that describes a step-sister's figures
(02 §2.7, 09 §9.5 "A step-sister's record"; docs/notes/derived-reading-amendment.md,
amended by docs/notes/step-sister-authors-amendment.md, the operator, 2026-12-06).

Three things, each a pure function of what it is given, so the read pass is
tested without a card:

- `prepare`: the figure's deterministic resize — decoded, its EXIF
  orientation applied, alpha over white, 8-bit RGB, the longer side to
  `max_side` with Pillow's LANCZOS — and `input_sha256` over the RGB8 PIXELS;
- `Describer`: one description of one prepared figure by the node's
  describer, an OpenAI-compatible chat call with the image as a data URI. Its
  settings are the platform's DEFAULTS (`describe/method.json`), UNCHECKED
  (step-sister-authors-amendment.md §3): greedy decoding with a seed, the
  prompt cache off, and in its model file `parallel:1` and its vendor's mode.
  They keep its own re-reads stable, so a refusal comes back the same and is
  recorded, not retried; nothing refuses a run that lacks them;
- `read_batch`: the read pass's unit. Each description is written with its
  AUTHOR's two tags (`extra.method`, app/plugins/step/source.py), taken from
  the LOAD IN FORCE (VeGa's `/vega/loads`: its weights digest, the projector
  a member) and the model file's label: the load is read before the batch
  and after it, the same run both times and the tags' weights; otherwise it
  DEFERS, never as an error, so no description names an author that did not
  write it. THE READ GATE IS GONE (16 figures, three loads, the bytes
  compared) and so is the model-file pin: the gate is the embedder's, as for
  any collection (invariant 12; "The embeddings are numerically measurable
  and only on those the gating shall be made", the operator, 2026-12-06).

STANDARD, WRITTEN DOWN (CLAUDE.md, "do not reinvent the wheel"): the call is
the OpenAI chat-completions image input (`image_url` with a `data:` URI),
which LocalAI's llama.cpp backend serves with its `mmproj`; the resize is
Pillow's own LANCZOS; the reading files are written write-then-rename (POSIX
`rename(2)` is atomic on one filesystem), as every other corpus file here.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Iterable

from app.plugins.step import source as step_source

#: how long one reading may take: a 35B model on a large figure, bounded
#: (CLAUDE.md: a pipeline thread never waits without a bound)
CALL_TIMEOUT_S = 600.0
#: how often a streamed reading asks whether a question came (R1); the claim
#: it reads is memoised for GATE_POLL_S (0.1 s) in app/rage/dispatch.py
CANCEL_POLL_S = 0.1


class DescribeError(Exception):
    """The describer could not be asked (unreachable, crashed): the figure
    DEFERS — a deferral, never an error on a document (CLAUDE.md)."""


class ReadCancelled(Exception):
    """A person's question took the card while a figure was being read (the
    read stage's R1, docs/notes/step-read-stage.md §1): the answer's stream
    was closed, nothing of it is written, and the figure is read again later
    (a reading is idempotent: greedy, the same carry key). Not a deferral and
    never an error."""


# --------------------------------------------------------------------------
# the input: the figure as the describer receives it

@dataclass(frozen=True)
class Prepared:
    """A figure as the engine receives it."""
    encoded: bytes          # the pixels encoded as `input.format`
    input_sha256: str       # SHA-256 over the RGB8 pixels, rows top to bottom
    size: tuple[int, int]   # (width, height) after the rule


def scaled(width: int, height: int, max_side: int) -> tuple[int, int]:
    """The size the resize rule gives: the longer side L to `max_side` when it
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


def prepare(figure: bytes, *, max_side: int, format: str = "png") -> Prepared:
    """The figure decoded, its EXIF orientation applied, an alpha channel
    composited over white, converted to 8-bit RGB with NO colour profile
    applied, scaled by `scaled` with Pillow's LANCZOS, encoded as `format`."""
    from PIL import Image, ImageOps
    if format != "png":
        raise ValueError(f"input.format is 'png' (describe/method.json), got {format!r}")
    with Image.open(io.BytesIO(figure)) as im:
        im.load()
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            rgba = im.convert("RGBA")
            white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            im = Image.alpha_composite(white, rgba)
        rgb = im.convert("RGB")
    size = scaled(rgb.width, rgb.height, max_side)
    if size != rgb.size:
        rgb = rgb.resize(size, Image.Resampling.LANCZOS)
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
    """What the describer answered for one figure: its text byte-exact, and
    `unread` "refused" or "empty" where it gave none (a RESULT: under greedy
    decoding it comes back the same, 09 §9.5)."""
    text: str
    unread: str | None
    #: the answer stopped at `max_tokens` (`finish_reason` "length"): its text
    #: is a FRAGMENT, never written as a reading (`read_batch` records it as a
    #: fault). Not part of the reading file: a cut reading is never one.
    cut: bool = False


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
        from app import model_load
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
    there). `settings` are the platform's defaults, `describe/method.json`
    (`step_create.defaults`): `prompt`, `decoding` `{seed, max_tokens}`,
    `input` `{max_side, format}`."""
    server: str
    model: str
    settings: dict[str, Any]
    post: Callable[..., Any] | None = None       # injected in tests; app.httpc.post otherwise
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
        d = self.settings["decoding"]
        image = "data:image/png;base64," + base64.b64encode(prepared.encoded).decode("ascii")
        return {"model": self.model, "stream": False,
                "temperature": 0, "top_k": 1, "seed": int(d["seed"]),
                "max_tokens": int(d["max_tokens"]), "cache_prompt": False,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": self.settings["prompt"]},
                    {"type": "image_url", "image_url": {"url": image}}]}]}

    def read(self, prepared: Prepared) -> Reading:
        post = self.post
        if post is None:
            from app import httpc
            post = httpc.post
        try:
            self.warm(post)
            # the card refused the describer its memory (its vision encode's pool at 11:54Z,
            # 2026-11-30): the oldest idle model unloaded, asked once more
            from app import model_evict
            r = model_evict.ask_once_more(self.server, self.model, lambda: post(
                f"{self.server.rstrip('/')}/v1/chat/completions", json=self.body(prepared),
                timeout=CALL_TIMEOUT_S))
        except Exception as e:                           # noqa: BLE001 — unreachable: a deferral
            raise DescribeError(f"the describer could not be asked: {type(e).__name__}: {e}") from e
        if r.status_code != 200:
            raise DescribeError(f"the describer answered HTTP {r.status_code}: {r.text[:200]}")
        return reading_of(r.json())

    def read_stream(self, prepared: Prepared, cancelled: Callable[[], bool], *,
                    poll_s: float = CANCEL_POLL_S) -> Reading:
        """The same reading, STREAMED, so that it can be given up (the read
        stage's R1): while it runs, `cancelled()` is asked every `poll_s`, and
        where it says so the answer's stream is CLOSED — the model server sees
        its client go and llama.cpp stops the slot — and `ReadCancelled` is
        raised: nothing is written. Asked before the first token too, where
        the image's prompt is processed and no chunk arrives to look between.

        The text is the concatenation of the stream's `delta.content`, which
        under greedy decoding is the non-streamed answer's. A 503
        `no_room_on_device` before the stream makes room once and asks once
        more (`model_evict.ask_once_more`'s rule, streamed).

        STANDARD, WRITTEN DOWN: OpenAI's chat-completions streaming, server-sent
        events (`data: {chunk}` lines, `data: [DONE]` last), as LocalAI serves
        it; the close is HTTP's own (the connection dropped)."""
        post = self.post
        if post is None:
            from app import httpc
            post = httpc.post
        stream = self.stream or _httpx_stream
        url = f"{self.server.rstrip('/')}/v1/chat/completions"
        body = self.body(prepared) | {"stream": True}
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
                    return _consume(r, cancelled, poll_s)
            except (DescribeError, ReadCancelled):
                raise
            except Exception as e:                       # noqa: BLE001 — unreachable: a deferral
                raise DescribeError(f"the describer could not be asked: {type(e).__name__}: {e}") from e
        raise DescribeError("the describer was refused memory twice")   # pragma: no cover — the loop returns



@contextlib.contextmanager
def _httpx_stream(url: str, body: dict[str, Any], timeout: float):
    """The process's client (app/httpc.py), streamed."""
    from app import httpc
    with httpc.client().stream("POST", url, json=body, timeout=timeout) as r:
        yield r


def _room_made(server: str, model: str, r: Any) -> bool:
    """A 503 `no_room_on_device` answered by unloading the oldest idle model
    (`model_evict.room_for_refused`, the question's models kept): True where
    room was made and the figure may be sent once more."""
    from app import httpc, model_evict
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
# the read pass's unit

@dataclass(frozen=True)
class Figure:
    """One figure of a source record, as the read pass is given it."""
    source_uid: str
    content_hash: str       # the source record's, in the snapshot read
    snapshot: str           # the source snapshot read
    figure_sha256: str      # as the source record's figure names it
    load: Callable[[], bytes]


def carry_key(figure_sha256: str, method: dict[str, Any]) -> tuple[str, str]:
    """THE CARRY KEY (step-sister-authors-amendment.md §5): (the figure's
    sha256, `extra.method`). A description is carried — not asked again — only
    for the same figure bytes by the same author: the same label, weights
    digest and prompt, or the same person."""
    from .codex import canonical_json
    return figure_sha256, canonical_json(method).decode("utf-8")


def _path(corpus_root: Path, fig: "Figure", method: dict[str, Any]) -> Path:
    """Where this figure's description by this author lies (one per author)."""
    n = step_source.native_id(fig.source_uid, fig.figure_sha256, method)
    return Path(corpus_root) / step_source.reading_path(n)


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


def reading_file(fig: Figure, data: bytes, r: Reading, method: dict[str, Any]) -> bytes:
    """A reading file's bytes (app/plugins/step/source.py): the description
    with its author's two tags, canonical, so an unchanged reading re-written
    is the same bytes."""
    body = {"source": {"uid": fig.source_uid, "content_hash": fig.content_hash,
                       "snapshot": fig.snapshot},
            "figure_sha256": fig.figure_sha256, "figure_origin_hash": figure_origin_hash(data),
            "method": step_source.check_method(method), "text": r.text, "unread": r.unread}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _same_key(r: dict[str, Any], fig: Figure, method: dict[str, Any]) -> bool:
    try:
        return carry_key(r.get("figure_sha256"), r.get("method")) == carry_key(fig.figure_sha256, method)
    except (TypeError, ValueError):
        return False


def held(corpus_root: Path, fig: Figure, method: dict[str, Any]) -> bool:
    """A description of this figure of this record CONTENT, by this author,
    already written (the carry key, and the same `content_hash`): not asked
    again (RULE 1, invariant 2)."""
    try:
        r = json.loads(_path(corpus_root, fig, method).read_bytes())
    except (OSError, ValueError):
        return False
    return (_same_key(r, fig, method)
            and (r.get("source") or {}).get("content_hash") == fig.content_hash)


def carry(corpus_root: Path, fig: Figure, method: dict[str, Any]) -> bool:
    """THE DESCRIPTION CARRIED (RULE 1; the cascade, stage (d)): one of the
    SAME figure bytes by the SAME author (`carry_key`) whose record's metadata
    moved since — another `content_hash`, another source snapshot. Its text is
    a function of the figure and its author alone, so it is provably the same:
    only `source` is rewritten, and the model is not asked. False where there
    is nothing to carry: no description by this author (another author's is
    another record, and stays as it is)."""
    p = _path(corpus_root, fig, method)
    try:
        r = json.loads(p.read_bytes())
    except (OSError, ValueError):
        return False
    if not _same_key(r, fig, method):
        return False
    src = {"uid": fig.source_uid, "content_hash": fig.content_hash, "snapshot": fig.snapshot}
    if r.get("source") == src:
        return True
    r["source"] = src
    _write(p, json.dumps(r, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return True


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
    """The figures recorded as faults (`record_errors`), by `figure_key`."""
    if path is None:
        return {}
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def record_errors(path: Path | None, new: dict[str, dict[str, Any]]) -> None:
    if path is None or not new:
        return
    held_ = read_errors(path) | new
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(json.dumps(held_, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load_differs(load: Any, method: dict[str, Any]) -> str | None:
    """None where the load in force is the author `method` names (its weights
    digest, the projector a member); else what differs, in words. A
    description is written under its author's tags only while the load that
    answered is that author's."""
    if load.weights != method.get("model"):
        return (f"the describer's load in force has weights {str(load.weights)[:23]}…, not "
                f"{str(method.get('model'))[:23]}… ({method.get('id')}) that her pass writes under")
    return None


def read_batch(corpus_root: Path, figures: Iterable[Figure], describer: Describer, *,
               method: dict[str, Any], load_of: Callable[[], Any], errors_path: Path | None = None,
               now: Callable[[], str] | None = None) -> BatchResult:
    """Read one batch of figures and write their descriptions under `method`,
    their author's two tags (from the load in force and the model file's
    label, `read_run.method_in_force`) — only if, BEFORE the batch and AFTER
    it, the load in force (`load_of`: VeGa's `/vega/loads`, a StatedRun) is
    the same run both times, with the tags' weights. A moved load, or an
    unreachable describer or VeGa, DEFERS the WHOLE batch: nothing of it is
    written, nothing errors.

    ONE FIGURE NEVER STALLS THE OTHERS (Architecture, 2026-11-29): a figure
    the source does not hold yet is skipped and counted `waiting`; one whose
    held bytes are not its sha256, or do not decode, is a FAULT, recorded in
    `errors_path` by `figure_key` (`hold collection show` names it) and kept
    out of every later batch until a human clears it — the rest are read."""
    out = BatchResult()
    faulted = read_errors(errors_path)
    todo = [f for f in figures if figure_key(f) not in faulted]
    pending = [f for f in todo
               if not held(corpus_root, f, method) and not carry(corpus_root, f, method)]
    out.carried = len(todo) - len(pending)
    if not pending:
        return out
    try:
        load_before = load_of()
    except Exception as e:                               # noqa: BLE001 — VeGa away: defer
        return BatchResult(carried=out.carried, deferred=len(pending),
                           why=f"the describer's load in force could not be read: {e}")
    differs = load_differs(load_before, method)
    if differs:
        return BatchResult(carried=out.carried, deferred=len(pending), why=differs)
    inp = describer.settings["input"]
    staged: list[tuple[Path, bytes]] = []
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
                    p = prepare(data, max_side=int(inp["max_side"]), format=inp["format"])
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
                # raises the describer's max_tokens), never a deferral, never written
                new_errors[figure_key(f)] = {
                    "source": f.source_uid, "figure_sha256": f.figure_sha256, "snapshot": f.snapshot,
                    "error": f"the reading stopped at the describer's max_tokens "
                             f"({int(describer.settings['decoding']['max_tokens'])}): a fragment, "
                             f"not written",
                    "at": stamp()}
                continue
            staged.append((_path(corpus_root, f, method), reading_file(f, data, r, method)))
        load_after = load_of()
    except Exception as e:                               # noqa: BLE001 — a deferral, whatever failed
        record_errors(errors_path, new_errors)           # a fault is a fact about bytes: kept
        return BatchResult(carried=out.carried, deferred=len(pending) - out.waiting - len(new_errors),
                           why=str(e), waiting=out.waiting, errors=len(new_errors))
    record_errors(errors_path, new_errors)
    out.errors = len(new_errors)
    if load_after.run_id != load_before.run_id:
        return BatchResult(carried=out.carried, deferred=len(staged), waiting=out.waiting,
                           errors=out.errors,
                           why=f"the describer was reloaded during the batch "
                               f"({load_before.run_id[:23]}… then {load_after.run_id[:23]}…)")
    for path, data in staged:
        _write(path, data)
    out.written = len(staged)
    return out


def served_yaml(answer: dict[str, Any]) -> bytes:
    """The model file's bytes from LocalAI's `GET /api/models/edit/<model>`
    answer, `{"name", "config": "<the YAML text>"}` (app/hold/model_pass.py
    `model_file` reads its weights file and groups from them). Measured on the
    node (München, 2026-11-29): `config` UTF-8-encoded is the file byte for
    byte. It is a UI endpoint, not a documented API, so an answer without
    `config` RAISES rather than reading something else."""
    config = answer.get("config") if isinstance(answer, dict) else None
    if not isinstance(config, str):
        raise DescribeError("the model server's /api/models/edit answer carries no `config` text: "
                            "its behaviour changed, and the model file cannot be read")
    return config.encode("utf-8")
