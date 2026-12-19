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

    {"source": {"uid", "content_hash", "snapshot"[, "slice"]},
     "figure_sha256": <64 hex>,
     "figure_origin_hash": <BLAKE2b-128 of the figure's bytes, 32 hex>,
     "text": <the method's output, byte-exact>,
     "consistency": {"input_sha256", "output_sha256"},
     "unread": null | "refused" | "empty",
     "carry_key": <describer.carry_key>,
     "check": null | {"version", "read", "disagreed", "corrected", "correction",
                      "still", "cut"},          # where her method has a check
     "read_key": <describer.read_key>}          # the same

`text` is what she holds; under an attribution check (app/hold/attribution.py)
it is the first text where the record agreed with it, else the model's
correction, minus any sentence that still disagreed, the first text kept in
`check.read`.

The record (09 §9.5, "A step-sister's record") carries `extra` `{source,
consistency, unread}` and NAMES NO RUN: her method is the Codex's
(`step_of.method.config`, option B). Its `origin` is `<source uid>#figure=<hex>`
(`origin_of`) and its `origin_hash` the figure's BLAKE2b-128, written by the
read run, which holds the figure's bytes; `hold check`'s consistency compares
both with the held figure.

A refusal or an empty answer is a RESULT (Architecture, item 2): under greedy
decoding it comes back the same on every re-run, so it is a record with
`sections` `[]` and `extra.unread` saying which, its output's sha256 in
`extra.consistency`, and is not retried until the method changes.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the plugin
(06 §6.4). Her origin is her method's run, and the form is THE READING FILE
AS THE READ RUN WROTE IT: the method's text byte-exact, with the source
record and figure it was read from, the consistency hashes and the run. No
public origin reproduces it, as for an annotations collection. Her record's
origin is the FIGURE it read (09 §9.5): `origin_hash` is the figure's
BLAKE2b-128. The figure itself stays the SOURCE's (its `figures-<slice>`
member), never copied here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from app.format import chunking
from app.hold.codex import canonical_json
from app.engines.backend import OriginForm, Template
from app.rage import scan
from ..base import (PROTOCOL_VERSION, heard_stop, CanonicalDoc, DiscoverState, DocRef, Erasure,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc,
                    UnindexableDocument)

#: the plugin and uid prefix (app/hold/codex.py STEP_PLUGIN)
SOURCE_ID = "step"
#: `extra`'s keys, fixed for the collection's life (09 §9.5)
EXTRA_KEYS = ("source", "consistency", "unread")
#: ... and hers where her method has an attribution check
#: (`step_of.method.check`, operator 2026-12-06, "B"): every reading then
#: carries `check` (null where nothing disagreed), a collection made without
#: one never does
CHECK_EXTRA_KEYS = EXTRA_KEYS + ("check",)
#: the corpus directory the read run writes under
READINGS = "readings"
#: what a reading's `unread` may say (Architecture, item 2)
UNREAD = ("refused", "empty")

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
#: the native id is the first 63 bits of the identity's BLAKE2b-64: a positive
#: integer, as the text index, the vector table and `_CHUNK_ID` require
_ID_BITS = 63


class StepIdCollision(ValueError):
    """Two identities gave one native id: refused at build (Architecture,
    item 1), never resolved by renumbering."""


def native_id(source_uid: str, figure_sha256: str) -> int:
    """The step-sister record's native id, byte for byte as 09 §9.5 fixes it:
    BLAKE2b with digest_size 8, no key, no salt, over §9.1's one concatenation
    (the canonical JSON of `[<source uid>, "sha256:<figure hex>"]`), the 8
    bytes read as an unsigned big-endian integer and shifted right by one bit.
    A 0 is refused as a collision is."""
    if not isinstance(source_uid, str) or not source_uid or "\x00" in source_uid:
        raise ValueError(f"a source uid is a non-empty string without NUL, got {source_uid!r}")
    if not isinstance(figure_sha256, str) or not _HEX64.match(figure_sha256):
        raise ValueError(f"a figure's sha256 is 64 lowercase hex digits, got {figure_sha256!r}")
    h = hashlib.blake2b(canonical_json([source_uid, f"sha256:{figure_sha256}"]),
                        digest_size=8).digest()
    n = int.from_bytes(h, "big") >> (64 - _ID_BITS)
    if n == 0:
        raise StepIdCollision(f"({source_uid}, {figure_sha256}) gives step:0; refused at build")
    return n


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


#: A PRUNED READING'S MARK (read_run.prune): `<n>.gone` where `<n>.json` was.
#: Discovery yields it as a deletion, so the document leaves every index and
#: her next snapshot tombstones it `withdrawn` (09 §9.4) — a reading whose
#: file merely vanished stayed in the manifest as "origin missing" (27 of
#: met-described's, 2026-12-09).
GONE_SUFFIX = ".gone"
GONE_ERROR = "withdrawn: her source's snapshot no longer holds the figure it read (pruned)"


def gone_path(n: int) -> str:
    """A pruned reading's mark, relative to the corpus root."""
    return f"{READINGS}/{int(n) // 1000:04d}/{int(n)}{GONE_SUFFIX}"


def reading_path(n: int) -> str:
    """A reading's path, relative to the corpus root."""
    return f"{READINGS}/{int(n) // 1000:04d}/{int(n)}.json"


def origin_hash(figure: bytes) -> str:
    """09 §9.5's `origin_hash`: BLAKE2b-128 of the FIGURE's bytes (what the
    read run writes as the reading's `figure_origin_hash`)."""
    return hashlib.blake2b(figure, digest_size=16).hexdigest()


def origin(source_uid: str, figure_sha256: str) -> str:
    """09 §9.5's `origin` of a step-sister's record."""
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
    #: 1 (2026-11-29): the first; no step-sister made yet.
    PARSER_VERSION = 1
    ISSUES: dict[str, str] = {}
    EXTRA_KEYS = EXTRA_KEYS
    #: her class is the STRICTER of her source's and her model's
    #: (app/engines/licensing.py `stricter`), stated in her Codex at create; the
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
        """Every reading the read run wrote, in native-id order — an `unread`
        one (refused, empty) too: it is a record (09 §9.5)."""
        root = Path(state.corpus_root) / READINGS
        if not root.is_dir():
            return
        found: dict[int, Path] = {}
        gone: dict[int, Path] = {}
        for bucket in root.iterdir():
            heard_stop(state)       # the scan's stop, heard per bucket walked (DiscoverState.stopped)
            if not (bucket.is_dir() and bucket.name.isdigit()):
                continue
            for f in bucket.iterdir():
                for suffix, into in ((".json", found), (GONE_SUFFIX, gone)):
                    stem = f.name.removesuffix(suffix)
                    if f.name.endswith(suffix) and stem.isdigit() and int(stem) // 1000 == int(bucket.name):
                        into[int(stem)] = f
        for n in sorted(set(found) | set(gone)):
            path = found.get(n)
            if path is None:
                # pruned (GONE_SUFFIX): a deletion — a reading written again
                # later is its `.json`, which wins
                mark = gone[n]
                stp = scan.stamp(mark)
                yield DocRef(source_id=self.source_id, native_id=str(n), locator=str(mark),
                             mtime=stp.mtime, size=stp.size, error=GONE_ERROR, deleted=True)
                continue
            stp = scan.stamp(path)
            yield DocRef(source_id=self.source_id, native_id=str(n), locator=str(path),
                         mtime=stp.mtime, size=stp.size)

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
        read, `<source uid>#figure=<hex>`, never the reading file's path."""
        r = _reading(Path(locator).read_bytes(), str(native_id))
        return origin((r.get("source") or {}).get("uid"), r.get("figure_sha256"))

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        r = _reading(raw.data, raw.ref.native_id)
        src, fig = r.get("source"), r.get("figure_sha256")
        if not (isinstance(src, dict) and isinstance(src.get("uid"), str)):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: names no source record")
        try:
            n = native_id(src["uid"], fig)
        except (ValueError, StepIdCollision) as e:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: {e}") from e
        if str(n) != str(raw.ref.native_id):
            raise UnindexableDocument(f"reading {raw.ref.native_id}: its identity gives step:{n}")
        unread = r.get("unread")
        if unread is not None and unread not in UNREAD:
            raise UnindexableDocument(f"reading {raw.ref.native_id}: unread is one of {UNREAD} "
                                      f"or null, got {unread!r}")
        text = r.get("text")
        if not isinstance(text, str):
            text = ""
        if unread is None and not text.strip():
            raise UnindexableDocument(f"reading {raw.ref.native_id}: no text and not marked unread")
        cons = r.get("consistency") or {}
        if cons.get("output_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest():
            raise UnindexableDocument(f"reading {raw.ref.native_id}: its text is not the one its "
                                      f"consistency names")
        source = {k: src.get(k) for k in ("uid", "content_hash", "snapshot")}
        if src.get("slice") is not None:
            # HER SLICE (the operator, 2026-11-30): the source plugin's
            # `read_slices`, written by the read run — her records' slicing
            # (app/pack/slicing.py `step_slice`), a 09 §9.3 slice name
            from app.pack import slicing
            try:
                source["slice"] = slicing.check_slice_name(str(src["slice"]))
            except ValueError as e:
                raise UnindexableDocument(f"reading {raw.ref.native_id}: {e}") from e
        extra = {"source": source,
                 "consistency": {k: cons.get(k) for k in ("input_sha256", "output_sha256")},
                 "unread": unread}
        if "check" in r:
            # what the attribution check found and did, the first text with
            # it (invariant 11: nothing of the reading file is dropped)
            chk = r["check"]
            if chk is not None and not (isinstance(chk, dict) and isinstance(chk.get("read"), str)):
                raise UnindexableDocument(f"reading {raw.ref.native_id}: its check is an object "
                                          f"naming the first text, or null")
            extra["check"] = chk
        # `title` "" — the hit names the source record at ask time, by key
        # (Architecture, Q2): a step-sister shows no fact of her source's
        return CanonicalDoc(uid=f"{self.source_id}:{n}", title="", creators=[], language="und",
                            date=None, subjects=[], keys=[], extra=extra,
                            sections=[] if unread else [("", text)], raw_hash=raw.raw_hash)
