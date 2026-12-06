"""StepSource — the plugin of every step-sister (02 §2.7 as amended;
docs/notes/derived-reading-amendment.md, reviewed by Architecture 2026-11-29;
docs/notes/step-sister-authors-amendment.md, the operator, 2026-12-06).

A STEP-SISTER's corpus is descriptions of another collection's figures, each
made by a model or by a person: for the Met, what a model wrote on reading
each figure. Her Codex names her source and her mode (`step_of`, Codex
version 13, app/hold/codex.py `_validate_step`), and NO author: "This kind of
step sister is only tied to the model that embeds the description, not to
the model that makes it, since the description can also be human made" (the
operator, 2026-12-06). She has no acquisition: her readings are written by
the read pass (app/hold/read_run.py, app/hold/read_stage.py) under the
collection's corpus directory, one file per figure PER AUTHOR:

    readings/<n // 1000, 4 digits>/<n>.json

where `n` is the record's native id, a FUNCTION of its identity (`native_id`
below: the source record, the figure and the author), never a counter, so a
re-run, a recovered build or a second producer never renumbers and
`records_root` stays put. A person's description of a figure sits beside a
model's, and replaces nothing. A reading file is:

    {"source": {"uid", "content_hash", "snapshot"},
     "figure_sha256": <64 hex>,
     "figure_origin_hash": <BLAKE2b-128 of the figure's bytes, 32 hex>,
     "method": <the two tags, below>,
     "text": <the description, byte-exact>,
     "unread": null | "refused" | "empty"}

`method` carries the operator's TWO TAGS ("We shall add 2 tags per
description: machine/human made, and the id of the model or human that did
it"), in the shape of an annotations claim's `method` (09 §9.5; reused, not
reinvented):

    {"kind": "model", "id": <label>, "model": "sha256:<weights>", "prompt": "sha256:<prompt>"}
    {"kind": "human", "id": <the name the person signs with>}

`kind` is the first tag, `id` the second. A model's `id` is its label (the
weights file its describer loads); `model` is the load's weights digest, the
projector included, which makes the id exact (two files may share a name),
and `prompt` the sha256 of the prompt's text: the same model asked otherwise
is another author.

The record (09 §9.5, "A step-sister's record") carries `extra` `{source,
method, unread}`. Its `origin` is `<source uid>#figure=<hex>` (`origin_of`)
and its `origin_hash` the figure's BLAKE2b-128, written by the read pass,
which holds the figure's bytes. THE TAGS ARE NEVER EMBEDDED: a chunk is cut
from the record's title and sections only (`layers.chunks_for_document`), and
`extra` is neither — an author's name says nothing about the image, and
embedded it would pull every query that names the model.

A refusal or an empty answer is a RESULT (Architecture, item 2): under greedy
decoding it comes back the same on every re-run, so it is a record with
`sections` `[]` and `extra.unread` saying which, and is not retried until
the describer changes.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the plugin
(06 §6.4). Her origin is her authors' descriptions, and the form is THE
READING FILE AS THE READ PASS WROTE IT: the description byte-exact, with the
source record and figure it describes and its author's two tags. No public
origin reproduces it, as for an annotations collection. Her record's origin
is the FIGURE it describes (09 §9.5): `origin_hash` is the figure's
BLAKE2b-128. The figure itself stays the SOURCE's (its `figures-<slice>`
member), never copied here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from app import chunking
from app.hold.codex import canonical_json
from app.backend import OriginForm, Template
from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Erasure,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc,
                    UnindexableDocument)

#: the plugin and uid prefix (app/hold/codex.py STEP_PLUGIN)
SOURCE_ID = "step"
#: `extra`'s keys, fixed for the collection's life (09 §9.5; `consistency`
#: left for `method` 2026-12-06: its input hash is the figure's sha256 in
#: `origin`, its output hash the record's own `content_hash`)
EXTRA_KEYS = ("source", "method", "unread")
#: the corpus directory the read pass writes under
READINGS = "readings"
#: what a reading's `unread` may say (Architecture, item 2)
UNREAD = ("refused", "empty")
#: `extra.method.kind`, the first tag: made by a model or by a person
MODEL, HUMAN = "model", "human"
#: each kind's keys, exactly (09 §9.5)
METHOD_KEYS = {MODEL: ("kind", "id", "model", "prompt"), HUMAN: ("kind", "id")}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
#: the native id is the first 63 bits of the identity's BLAKE2b-64: a positive
#: integer, as the text index, the vector table and `_CHUNK_ID` require
_ID_BITS = 63


class StepIdCollision(ValueError):
    """Two identities gave one native id: refused at build (Architecture,
    item 1), never resolved by renumbering."""


def check_method(method: Any) -> dict[str, Any]:
    """`method` if it is the two tags, in one of the two shapes (09 §9.5,
    amended 2026-12-06); ValueError saying what is wrong otherwise."""
    if not isinstance(method, dict) or method.get("kind") not in METHOD_KEYS:
        raise ValueError(f"a description's method is {{kind: {MODEL!r} | {HUMAN!r}, id, …}}, "
                         f"got {method!r}")
    want = METHOD_KEYS[method["kind"]]
    if set(method) != set(want):
        raise ValueError(f"a {method['kind']}-made description's method is exactly "
                         f"{{{', '.join(want)}}}, got {{{', '.join(sorted(method))}}}")
    who = method["id"]
    if not isinstance(who, str) or not who.strip() or "\n" in who or who != who.strip():
        raise ValueError(f"a description's method.id names its author on one line, got {who!r}")
    if method["kind"] == MODEL:
        for k in ("model", "prompt"):
            if not isinstance(method[k], str) or not _DIGEST.match(method[k]):
                raise ValueError(f"a model-made description's method.{k} is sha256:<64 hex>, "
                                 f"got {method[k]!r}")
    return method


def model_method(label: str, weights: str, prompt: str) -> dict[str, Any]:
    """The two tags of a model-made description: its label, the load's weights
    digest (`sha256:<hex>`, the projector a member) and the prompt's sha256."""
    return check_method({"kind": MODEL, "id": label, "model": weights,
                         "prompt": "sha256:" + hashlib.sha256(prompt.encode("utf-8")).hexdigest()})


def human_method(name: str) -> dict[str, Any]:
    """The two tags of a person's description: the name they sign with (the
    operator, 2026-12-06, "A")."""
    return check_method({"kind": HUMAN, "id": name})


def native_id(source_uid: str, figure_sha256: str, method: dict[str, Any]) -> int:
    """The step-sister record's native id, byte for byte as 09 §9.5 fixes it
    (amended 2026-12-06): BLAKE2b with digest_size 8, no key, no salt, over
    §9.1's one concatenation (the canonical JSON of `[<source uid>,
    "sha256:<figure hex>", <extra.method>]`), the 8 bytes read as an unsigned
    big-endian integer and shifted right by one bit. ONE record per figure PER
    AUTHOR. A 0 is refused as a collision is."""
    if not isinstance(source_uid, str) or not source_uid or "\x00" in source_uid:
        raise ValueError(f"a source uid is a non-empty string without NUL, got {source_uid!r}")
    if not isinstance(figure_sha256, str) or not _HEX64.match(figure_sha256):
        raise ValueError(f"a figure's sha256 is 64 lowercase hex digits, got {figure_sha256!r}")
    h = hashlib.blake2b(canonical_json([source_uid, f"sha256:{figure_sha256}", check_method(method)]),
                        digest_size=8).digest()
    n = int.from_bytes(h, "big") >> (64 - _ID_BITS)
    if n == 0:
        raise StepIdCollision(f"({source_uid}, {figure_sha256}, {method}) gives step:0; refused at build")
    return n


def uid(source_uid: str, figure_sha256: str, method: dict[str, Any]) -> str:
    """`step:<n>`, the record's uid."""
    return f"{SOURCE_ID}:{native_id(source_uid, figure_sha256, method)}"


def check_unique(identities) -> dict[int, tuple[str, str, str]]:
    """The native id of every `(source uid, figure sha256, method)`, with a
    collision REFUSED (`StepIdCollision`). The same identity twice is the same
    record, not a collision; the method is compared by its canonical JSON."""
    seen: dict[int, tuple[str, str, str]] = {}
    for source_uid, figure, method in identities:
        n = native_id(source_uid, figure, method)
        key = (source_uid, figure, canonical_json(method).decode("utf-8"))
        held = seen.get(n)
        if held is not None and held != key:
            raise StepIdCollision(f"step:{n} is the id of both {held} and {key}; "
                                  f"refused at build (a counter is never the answer)")
        seen[n] = key
    return seen


def reading_path(n: int) -> str:
    """A reading's path, relative to the corpus root."""
    return f"{READINGS}/{int(n) // 1000:04d}/{int(n)}.json"


def origin_hash(figure: bytes) -> str:
    """09 §9.5's `origin_hash`: BLAKE2b-128 of the FIGURE's bytes (what the
    read pass writes as the reading's `figure_origin_hash`)."""
    return hashlib.blake2b(figure, digest_size=16).hexdigest()


def origin(source_uid: str, figure_sha256: str) -> str:
    """09 §9.5's `origin` of a step-sister's record: the figure, whoever
    described it."""
    return f"{source_uid}#figure={figure_sha256}"


def _reading(data: bytes, native: str) -> dict:
    try:
        r = json.loads(data)
    except ValueError as e:
        raise UnindexableDocument(f"reading {native}: not JSON ({e})") from e
    if not isinstance(r, dict):
        raise UnindexableDocument(f"reading {native}: not an object")
    return r


class StepSource:
    source_id = SOURCE_ID
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-11-29): the first. REDEFINED IN PLACE 2026-12-06 with the
    #: Codex's version 13 (`extra.method`, the uid over the author; RULE 1: no
    #: step-sister record was ever built anywhere).
    PARSER_VERSION = 1
    ISSUES: dict[str, str] = {}
    EXTRA_KEYS = EXTRA_KEYS
    #: her class is stated in her Codex at create (app/hold/step_create.py);
    #: the plugin's own default is the most open, and create raises it
    license_class = LicenseClass.GREEN
    corpus_provider = "the step-sister's authors"
    corpus_license = None
    corpus_attribution = "each description's author, named on its record (extra.method)"
    privacy_class = PrivacyClass.PUBLIC
    #: one short text per figure: one chunk each (`abstract`)
    chunking_profile = chunking.ABSTRACT
    #: re-read when her source moves on (the cascade)
    mutability = Mutability.MUTABLE
    backend = (OriginForm("the read pass's reading files", Template.MEMBER),)
    #: a re-reading replaces the reading in place
    origin_versions = "replaces"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # a figure her source tombstoned
    native_id_order = "numeric"
    default_facets: list = []

    def discover(self, state: DiscoverState):
        """Every reading the read pass wrote, in native-id order — an `unread`
        one (refused, empty) too: it is a record (09 §9.5)."""
        root = Path(state.corpus_root) / READINGS
        if not root.is_dir():
            return
        found: dict[int, Path] = {}
        for bucket in root.iterdir():
            if not (bucket.is_dir() and bucket.name.isdigit()):
                continue
            for f in bucket.iterdir():
                stem = f.name.removesuffix(".json")
                if f.name.endswith(".json") and stem.isdigit() and int(stem) // 1000 == int(bucket.name):
                    found[int(stem)] = f
        for n in sorted(found):
            path = found[n]
            st = path.stat()
            yield DocRef(source_id=self.source_id, native_id=str(n), locator=str(path),
                         mtime=int(st.st_mtime), size=st.st_size)

    def fetch(self, ref: DocRef) -> RawDoc:
        path = Path(ref.locator)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise UnindexableDocument(f"{path.name}: {type(e).__name__}: {e}") from e
        oh = _reading(data, ref.native_id).get("figure_origin_hash")
        if not (isinstance(oh, str) and _HEX32.match(oh)):
            raise UnindexableDocument(f"reading {ref.native_id}: no figure_origin_hash (the "
                                      f"figure's BLAKE2b-128, 32 hex); a record without its "
                                      f"origin_hash is refused (invariant 11)")
        return RawDoc(ref=ref, raw_hash=oh, path=path, data=data)

    def origin_of(self, locator: str, native_id, base) -> str:
        """The record's `origin` (app/plugin_io.record_origin): the figure it
        describes, `<source uid>#figure=<hex>`, never the reading file's path."""
        r = _reading(Path(locator).read_bytes(), str(native_id))
        return origin((r.get("source") or {}).get("uid"), r.get("figure_sha256"))

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        r = _reading(raw.data, raw.ref.native_id)
        src, fig = r.get("source"), r.get("figure_sha256")
        if not (isinstance(src, dict) and isinstance(src.get("uid"), str)):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: names no source record")
        try:
            method = check_method(r.get("method"))
            n = native_id(src["uid"], fig, method)
        except (ValueError, StepIdCollision) as e:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: {e}") from e
        if str(n) != str(raw.ref.native_id):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: its identity (source, figure, "
                                      f"method) gives step:{n}")
        unread = r.get("unread")
        if unread is not None and unread not in UNREAD:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: unread is one of {UNREAD} "
                                      f"or null, got {unread!r}")
        text = r.get("text")
        if not isinstance(text, str):
            text = ""
        if unread is None and not text.strip():
            raise UnindexableDocument(f"reading {raw.ref.native_id}: no text and not marked unread")
        extra = {"source": {k: src.get(k) for k in ("uid", "content_hash", "snapshot")},
                 "method": dict(method), "unread": unread}
        # `title` "" — the hit names the source record at ask time, by key
        # (Architecture, Q2): a step-sister shows no fact of her source's. The
        # tags are in `extra` alone, so no chunk carries them (09 §9.5)
        return CanonicalDoc(uid=f"{self.source_id}:{n}", title="", creators=[], language="und",
                            date=None, subjects=[], keys=[], extra=extra,
                            sections=[] if unread else [("", text)], raw_hash=raw.raw_hash)
