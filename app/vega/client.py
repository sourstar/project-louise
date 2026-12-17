"""Louise's side of VeGa (docs/notes/vega.md §2): two requests, the embedding
and the receipts, and the vectors are accepted only if she gets both and they
agree.

    batch = tag_batch(items)                 # send batch.inputs as `input`
    body = <LocalAI's /v1/embeddings answer, its raw bytes>
    vectors, run_ids = verify_response(batch, body, base_url=<VeGa>)
    # then: every run in run_ids validated for the space (03 §3.3), or write nothing

THREE OUTCOMES, and the caller tells them apart by type:
- the vectors and the run(s) that produced them;
- `Deferral`: VeGa unreachable, or a receipt missing (expired, never written,
  or LocalAI answered from a backend without the wrapper). Try again later;
  NEVER an error on a document (CLAUDE.md: deferral is not failure);
- `Refusal`: an answer that is not what the run produced for what was sent —
  an input or a vector changed on the way, a receipt that does not fit. Write
  nothing; it names the input and the rule.

READ THE BODY HERE, NOT WITH `response.json()`. LocalAI writes a float32 as
Go's shortest decimal and negative zero as `-0`, which Python's json reads as
the INTEGER 0: the sign is gone and the vector digest no longer matches the
backend's bytes, a refusal of a correct vector. `parse_response` keeps it.
With `encoding_format: "base64"` in the request LocalAI sends the float32
bytes themselves, and no decimal is read at all.

CHECK FINITENESS FIRST. A NaN vector is the intermittent SYCL corruption the
embedding client retries (`embeddings._numeric_failure`); it is never
verified, since a NaN's payload is not something a digest should be asked to
carry across two languages.

Wired into app/embeddings.py for an encoder declared `api = "vega"`
(`_request_vouched`), which reads receipts from `VEGA_URL`.
"""
from __future__ import annotations

import base64
import json
import struct
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from . import tag as vtag

#: what VeGa's wrapper puts in the error LocalAI passes on when the receipt
#: could not be delivered (deploy/vega/vega_wrapper.py): a deferral
UNAVAILABLE_MARK = "VeGa unavailable"
#: and when THIS input cannot be embedded as asked (it cannot be cut at the
#: window exactly): the input's own refusal, an error on its document
INPUT_MARK = vtag.INPUT_MARK
#: what a wrapper from before VEGA/2 answers a batch input (it reads no tag
#: at its start): the endpoint is asked VEGA/1 from then on
OLD_WRAPPER_MARK = "an input without a VeGa tag"


class Refusal(RuntimeError):
    """The answer is not what a run produced for what Louise sent: write
    nothing (03 §3.3)."""


class Deferral(RuntimeError):
    """VeGa cannot vouch for the answer yet — unreachable, or a receipt is
    missing. Not a failure of any document: try again later."""


@dataclass(frozen=True)
class TaggedBatch:
    ids: tuple[str, ...]
    inputs: tuple[str, ...]          # what goes in the request's `input`, in order
    input_digests: tuple[str, ...]
    #: how many items each input carries, in order: all 1 for VEGA/1; a VEGA/2
    #: input carries up to `vtag.MAX_ITEMS` (docs/notes/vega-batch.md)
    groups: tuple[int, ...] = ()
    batched: bool = False


def tag_batch(items: Sequence[vtag.Item], *, window: int | None = None,
              batched: bool = False) -> TaggedBatch:
    """Each item tagged with a fresh id: a text as `text`, a (first, second)
    tuple as `pair` (09 §9.3's input forms), a `vtag.Image` as `image` (a
    figure, docs/notes/figure-embeddings.md D4) — and `window`, the space's
    `ctx`, for the encoder to cut a text or a pair to
    (docs/notes/char-cut-truncation.md).

    `batched`: the items go as VEGA/2 batches, one input per `vtag.MAX_ITEMS`,
    so LocalAI calls the wrapper once per batch, not once per item; the ids,
    the input digests and the receipts are the items' own, as in VEGA/1."""
    ids, inputs, digests, groups = [], [], [], []
    shaped = []
    for item in items:
        if isinstance(item, vtag.Image):
            # an image has no window: its tokens are fixed by its size
            form, w = vtag.IMAGE, None
        else:
            form, w = (vtag.TEXT if isinstance(item, str) else vtag.PAIR), window
        shaped.append((form, item, w))
        digests.append(vtag.input_digest(form, item, w))
    if not batched:
        for form, item, w in shaped:
            tid, tagged = vtag.tag(form, item, window=w)
            ids.append(tid)
            inputs.append(tagged)
            groups.append(1)
    else:
        for part in _parts(shaped):
            tids, tagged = vtag.tag_batch(part)
            ids.extend(tids)
            inputs.append(tagged)
            groups.append(len(part))
    return TaggedBatch(tuple(ids), tuple(inputs), tuple(digests), tuple(groups), batched)


#: most bytes one VEGA/2 input carries: under both hops' 50 MB message bound
#: (`MAX_MESSAGE`), which a batch of figures reaches long before MAX_ITEMS
MAX_BATCH_BYTES = 40 * 1024 * 1024


def _weight(item: tuple[str, Any, int | None]) -> int:
    """About how many bytes an item takes in its batch: an image's base64."""
    form, content, _ = item
    if form == vtag.IMAGE:
        return (len(content.png) + 2) // 3 * 4 + len(content.text.encode("utf-8")) + 160
    parts = (content,) if form == vtag.TEXT else content
    return sum(len(p.encode("utf-8", "surrogatepass")) for p in parts) + 96


def _parts(shaped: list[tuple[str, Any, int | None]]) -> list[list[tuple[str, Any, int | None]]]:
    """The items in VEGA/2 inputs of at most MAX_ITEMS items and about
    MAX_BATCH_BYTES bytes each, in order (one item alone may be larger)."""
    out: list[list[tuple[str, Any, int | None]]] = []
    part: list[tuple[str, Any, int | None]] = []
    size = 0
    for it in shaped:
        n = _weight(it)
        if part and (len(part) == vtag.MAX_ITEMS or size + n > MAX_BATCH_BYTES):
            out.append(part)
            part, size = [], 0
        part.append(it)
        size += n
    if part:
        out.append(part)
    return out


def unpack(batch: TaggedBatch, vectors: Sequence[list[float] | bytes]) -> list[list[float] | bytes]:
    """One vector per ITEM, in order: a VEGA/2 input's answer is its items'
    vectors concatenated, split here into equal parts (the wrapper refuses a
    batch whose vectors differ in length). A VEGA/1 batch passes as it is.
    An answer that does not split is a Refusal."""
    if not batch.batched:
        return list(vectors)
    if len(vectors) != len(batch.groups):
        raise Refusal(f"{len(batch.groups)} batch input(s) were sent and {len(vectors)} "
                      f"vectors came back")
    out: list[list[float] | bytes] = []
    for k, (n, v) in enumerate(zip(batch.groups, vectors)):
        try:
            raw = vtag.f32_bytes(v)
        except ValueError as e:
            raise Refusal(f"batch {k}: {e}") from None
        if not raw or len(raw) % (4 * n):
            raise Refusal(f"batch {k}: {len(raw)} bytes are not {n} equal float32 vectors")
        size = len(raw) // n
        out.extend(raw[j * size:(j + 1) * size] for j in range(n))
    return out


def _number(text: str) -> int | float:
    # "-0" is negative zero to Go, which wrote it (tools/vega_f32_json.go)
    return -0.0 if text == "-0" else int(text)


def parse_response(body: bytes | str) -> list[list[float] | bytes]:
    """LocalAI's `/v1/embeddings` answer as its vectors in input order: a list
    of numbers each, with `-0` kept negative, or the float32 bytes of a
    base64 `embedding`. A body that is not that shape is a Refusal."""
    try:
        doc = json.loads(body, parse_int=_number)
        data = sorted(doc["data"], key=lambda d: d["index"])
    except (ValueError, KeyError, TypeError) as e:
        raise Refusal(f"LocalAI's answer is not an embeddings list: {type(e).__name__}") \
            from None
    if [d.get("index") for d in data] != list(range(len(data))):
        raise Refusal("LocalAI's answer does not index its vectors 0…n-1")
    out: list[list[float] | bytes] = []
    for d in data:
        v = d.get("embedding")
        if isinstance(v, str):
            try:
                out.append(base64.b64decode(v, validate=True))
            except ValueError:
                raise Refusal(f"vector {d['index']} is not base64") from None
        elif isinstance(v, list) and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                         for x in v):
            out.append(v)
        else:
            raise Refusal(f"vector {d['index']} is neither numbers nor base64")
    return out


def as_floats(vector: list[float] | bytes) -> list[float]:
    """The vector as the float32 values its digest was taken over — the ones
    the backend produced, not the doubles a decimal read gives."""
    raw = vtag.f32_bytes(vector)
    return list(struct.unpack(f"<{len(raw) // 4}f", raw))


def stale_connection(e: BaseException) -> bool:
    """The pooled connection the request went out on had been closed by the
    server while it sat idle: the request never reached it, and a GET is
    asked again ONCE, on a fresh connection (RFC 9110 §9.2.2: an idempotent
    request may be retried automatically; RFC 9112 §9.3.1). urllib3 does the
    same for its stale pooled connections; httpx's `retries` covers only a
    failed connect, so it is done here.

    Seen live (2026-12-12, the Louvre's calibration, 25 min in): "VeGa is
    unreachable: RemoteProtocolError". The receipts service is uvicorn, whose
    idle keep-alive was its default 5 s, under the client's 120 s: a read
    sent as the server closed the connection met its FIN. Reproduced against
    uvicorn at gaps on the server's bound (tests/vega/test_keepalive.py)."""
    try:
        import httpx
    except ImportError:                                  # the wrapper's side has none
        return False
    return isinstance(e, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError))


#: Most ids one read asks for: the receipts service's own bound
#: (`service.MAX_IDS`, held equal by a test). A longer batch is read in parts.
READ_IDS = 1024


def fetch_receipts(base_url: str, ids: Sequence[str], *, timeout: float = 10.0,
                   get: Callable[..., Any] | None = None) -> dict[str, dict[str, str]]:
    """The receipts VeGa holds for these ids, by id. Unreachable, or an
    answer that is not one, is a Deferral."""
    if get is None:
        from .. import httpc
        get = httpc.get
    out: dict[str, dict[str, str]] = {}
    for i in range(0, len(ids), READ_IDS):
        part = list(ids[i:i + READ_IDS])
        for attempt in (1, 2):
            try:
                r = get(f"{base_url.rstrip('/')}/vega/receipts",
                        params={"ids": ",".join(part)}, timeout=timeout)
                break
            except Exception as e:                     # noqa: BLE001 — any transport failure
                if attempt == 1 and stale_connection(e):
                    continue
                raise Deferral(f"VeGa is unreachable: {type(e).__name__}") from None
        if r.status_code >= 500:
            raise Deferral(f"VeGa answered HTTP {r.status_code}")
        if r.status_code != 200:
            raise Refusal(f"VeGa refused the receipts request: HTTP {r.status_code}")
        try:
            out.update({x["id"]: x for x in r.json()["receipts"]})
        except (ValueError, KeyError, TypeError):
            raise Deferral("VeGa's answer is not a receipts list") from None
    return out


def verify(batch: TaggedBatch, vectors: Sequence[list[float] | bytes],
           receipts: dict[str, dict[str, str]]) -> set[str]:
    """The run(s) that produced these vectors, or a Refusal / Deferral. Pure:
    `vectors` as `parse_response` gives them, `receipts` by id."""
    return set(verify_each(batch, vectors, receipts))


def verify_each(batch: TaggedBatch, vectors: Sequence[list[float] | bytes],
                receipts: dict[str, dict[str, str]]) -> list[str]:
    """`verify`, the run of EACH vector in order: what the vector table's
    `run` column records (09 §9.6, amended 2026-12-17)."""
    if len(vectors) != len(batch.ids):
        raise Refusal(f"{len(batch.ids)} inputs were sent and {len(vectors)} vectors came "
                      f"back")
    missing = [i for i, tid in enumerate(batch.ids) if tid not in receipts]
    if missing:
        raise Deferral(f"no receipt for {len(missing)} of {len(batch.ids)} inputs (first: "
                       f"input {missing[0]}): expired, never written, or answered by a "
                       f"backend without VeGa's wrapper")
    run_ids: list[str] = []
    for i, (tid, want, vector) in enumerate(zip(batch.ids, batch.input_digests, vectors)):
        r = receipts[tid]
        if (r.get("id") != tid or not all(isinstance(r.get(k), str) and vtag.DIGEST.fullmatch(r[k])
                                          for k in ("run_id", "input_digest", "vector_digest"))):
            raise Refusal(f"input {i}: VeGa's receipt is not well formed")
        if r["input_digest"] != want:
            raise Refusal(f"input {i}: the backend received another input than Louise sent "
                          f"(input digest {r['input_digest']} ≠ {want})")
        try:
            got = vtag.vector_digest(vector)
        except ValueError as e:
            raise Refusal(f"input {i}: {e}") from None
        if r["vector_digest"] != got:
            raise Refusal(f"input {i}: the vector LocalAI returned is not the one the backend "
                          f"produced (vector digest {got} ≠ {r['vector_digest']})")
        run_ids.append(r["run_id"])
    return run_ids


def verify_response(batch: TaggedBatch, body: bytes | str, *, base_url: str,
                    timeout: float = 10.0, get: Callable[..., Any] | None = None
                    ) -> tuple[list[list[float]], set[str]]:
    """LocalAI's answer to `batch.inputs`, checked against VeGa's receipts:
    `(vectors as floats, in input order, the run ids)`."""
    vectors = unpack(batch, parse_response(body))
    if len(vectors) != len(batch.ids):
        raise Refusal(f"{len(batch.ids)} inputs were sent and {len(vectors)} vectors came "
                      f"back")
    runs = verify(batch, vectors, fetch_receipts(base_url, batch.ids, timeout=timeout,
                                                 get=get))
    return [as_floats(v) for v in vectors], runs


def is_deferral(status: int, text: str) -> bool:
    """Whether LocalAI's error answer is VeGa saying it could not deliver a
    receipt (the wrapper failed the call UNAVAILABLE): a deferral."""
    return status >= 500 and UNAVAILABLE_MARK in text


def is_old_wrapper(status: int, text: str) -> bool:
    """Whether LocalAI's error answer is a wrapper from before VEGA/2 refusing
    a batch input: the endpoint is asked VEGA/1."""
    return status >= 400 and OLD_WRAPPER_MARK in text


def is_input_refusal(status: int, text: str) -> bool:
    """Whether LocalAI's error answer is VeGa refusing the input itself."""
    return status >= 400 and INPUT_MARK in text
