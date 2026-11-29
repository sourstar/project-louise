"""StepSource — the plugin of every step-sister (02 §2.7 as amended;
docs/notes/derived-reading-amendment.md, reviewed by Architecture 2026-11-29).

A STEP-SISTER's corpus is her METHOD's output over another collection's
records: for the Met, the text a frozen model wrote on reading each figure.
Her Codex names the source and the method (`step_of`, Codex version 13,
app/hold/codex.py `_validate_step`). She has no acquisition: her readings are
written by the read run (stage (c), not built here) under the collection's
corpus directory, one file per figure read:

    readings/<n // 1000, 4 digits>/<n>.json

where `n` is the record's native id, a FUNCTION of its identity (`native_id`
below), never a counter, so a re-run, a recovered build or a second producer
never renumbers and `records_root` stays put. A reading file is:

    {"source": {"uid", "content_hash", "snapshot"},
     "figure_sha256": <64 hex>,
     "text": <the method's output, byte-exact>,
     "consistency": {"input_sha256", "output_sha256"},
     "run": <run_id of the load that answered>,
     "unread": null | "refused" | "empty"}

A refusal or an empty answer is a RESULT (Architecture, item 2): under greedy
decoding it comes back the same on every re-run, so it is recorded as
`unread` and is not retried until the method changes. It yields no record:
discovery skips it, and the snapshot names it as unread.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the plugin
(06 §6.4). Her origin is her method's run, and the form is THE READING FILE
AS THE READ RUN WROTE IT: the method's text byte-exact, with the source
record and figure it was read from, the consistency hashes and the run. No
public origin reproduces it, as for an annotations collection. Her
`origin_hash` is the BLAKE2b-128 of the reading file's bytes. The figure
itself stays the SOURCE's (its `figures-<slice>` member), never copied here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from app import chunking
from app.backend import OriginForm, Template
from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Erasure,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc,
                    UnindexableDocument)

#: the plugin and uid prefix (app/hold/codex.py STEP_PLUGIN)
SOURCE_ID = "step"
#: `extra`'s keys, fixed for the collection's life (09 §9.5)
EXTRA_KEYS = ("source", "figure_sha256", "consistency", "run")
#: the corpus directory the read run writes under
READINGS = "readings"
#: what a reading's `unread` may say (Architecture, item 2)
UNREAD = ("refused", "empty")

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
#: the native id is the first 63 bits of the identity's BLAKE2b-64: a positive
#: integer, as the text index, the vector table and `_CHUNK_ID` require
_ID_BITS = 63


class StepIdCollision(ValueError):
    """Two identities gave one native id: refused at build (Architecture,
    item 1), never resolved by renumbering."""


def native_id(source_uid: str, figure_sha256: str) -> int:
    """The step-sister record's native id: the first 63 bits of
    BLAKE2b-64(source uid ‖ figure sha256). The separator is a NUL byte, which
    neither a uid nor a hex digest contains, so two identities cannot meet by
    concatenation."""
    if not isinstance(source_uid, str) or not source_uid or "\x00" in source_uid:
        raise ValueError(f"a source uid is a non-empty string without NUL, got {source_uid!r}")
    if not isinstance(figure_sha256, str) or not _HEX64.match(figure_sha256):
        raise ValueError(f"a figure's sha256 is 64 lowercase hex digits, got {figure_sha256!r}")
    h = hashlib.blake2b(f"{source_uid}\x00{figure_sha256}".encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(h, "big") >> (64 - _ID_BITS)


def uid(source_uid: str, figure_sha256: str) -> str:
    """`step:<n>`, the record's uid."""
    return f"{SOURCE_ID}:{native_id(source_uid, figure_sha256)}"


def check_unique(identities) -> dict[int, tuple[str, str]]:
    """The native id of every `(source uid, figure sha256)` pair, with a
    collision REFUSED (`StepIdCollision`). The same pair twice is the same
    record, not a collision."""
    seen: dict[int, tuple[str, str]] = {}
    for pair in identities:
        n = native_id(*pair)
        held = seen.get(n)
        if held is not None and held != tuple(pair):
            raise StepIdCollision(f"step:{n} is the id of both {held} and {tuple(pair)}; "
                                  f"refused at build (a counter is never the answer)")
        seen[n] = tuple(pair)
    return seen


def reading_path(n: int) -> str:
    """A reading's path, relative to the corpus root."""
    return f"{READINGS}/{int(n) // 1000:04d}/{int(n)}.json"


def origin_hash(data: bytes) -> str:
    """09 §9.5's `origin_hash`: BLAKE2b-128 of the reading file's bytes."""
    return hashlib.blake2b(data, digest_size=16).hexdigest()


class StepSource:
    source_id = SOURCE_ID
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-11-29): the first; no step-sister made yet.
    PARSER_VERSION = 1
    ISSUES: dict[str, str] = {}
    EXTRA_KEYS = EXTRA_KEYS
    #: her class is the STRICTER of her source's and her model's
    #: (app/licensing.py `stricter`), stated in her Codex at create; the
    #: plugin's own default is the most open, and create raises it
    license_class = LicenseClass.GREEN
    corpus_provider = "the step-sister's method"
    corpus_license = None
    corpus_attribution = "text written by the method her Codex names (step_of.method)"
    privacy_class = PrivacyClass.PUBLIC
    #: one short text per figure: one chunk each (`abstract`)
    chunking_profile = chunking.ABSTRACT
    #: re-read when her source moves on (the cascade)
    mutability = Mutability.MUTABLE
    backend = (OriginForm("the read run's reading files", Template.MEMBER),)
    #: a re-reading replaces the reading in place
    origin_versions = "replaces"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # a figure her source tombstoned
    native_id_order = "numeric"
    default_facets: list = []

    def discover(self, state: DiscoverState):
        """Every reading the read run wrote, in native-id order; an `unread`
        one (refused, empty) yields no record."""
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
            try:
                if json.loads(path.read_bytes()).get("unread") is not None:
                    continue
            except (OSError, ValueError):
                pass                       # parse says what is wrong with it
            st = path.stat()
            yield DocRef(source_id=self.source_id, native_id=str(n), locator=str(path),
                         mtime=int(st.st_mtime), size=st.st_size)

    def fetch(self, ref: DocRef) -> RawDoc:
        path = Path(ref.locator)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise UnindexableDocument(f"{path.name}: {type(e).__name__}: {e}") from e
        return RawDoc(ref=ref, raw_hash=origin_hash(data), path=path, data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        try:
            r = json.loads(raw.data)
        except ValueError as e:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: not JSON ({e})") from e
        if not isinstance(r, dict):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: not an object")
        src, fig = r.get("source"), r.get("figure_sha256")
        if not (isinstance(src, dict) and isinstance(src.get("uid"), str)):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: names no source record")
        try:
            n = native_id(src["uid"], fig)
        except ValueError as e:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: {e}") from e
        if str(n) != str(raw.ref.native_id):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: its identity gives step:{n}")
        if r.get("unread") is not None:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: unread ({r['unread']}), no record")
        text = r.get("text")
        if not isinstance(text, str) or not text.strip():
            raise UnindexableDocument(f"reading {raw.ref.native_id}: no text")
        cons = r.get("consistency") or {}
        if cons.get("output_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest():
            raise UnindexableDocument(f"reading {raw.ref.native_id}: its text is not the one its "
                                      f"consistency names")
        extra = {"source": {k: src.get(k) for k in ("uid", "content_hash", "snapshot")},
                 "figure_sha256": fig, "consistency": {k: cons.get(k) for k in
                                                       ("input_sha256", "output_sha256")},
                 "run": r.get("run")}
        # `title` "" — the hit names the source record at ask time, by key
        # (Architecture, Q2): a step-sister shows no fact of her source's
        return CanonicalDoc(uid=f"{self.source_id}:{n}", title="", creators=[], language="und",
                            date=None, subjects=[], keys=[], extra=extra,
                            sections=[("", text)], raw_hash=raw.raw_hash)
