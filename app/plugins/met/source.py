"""MetSource — CorpusSource over The Metropolitan Museum of Art's Open Access:
every object the Met's collection API lists, its record and its images
(docs/notes/image-collections.md §8–§12; operator, 2026-11-28: "Met Open
Access", "The collection carry only the metadata and the images").

ONE RECORD PER OBJECT, `met:<objectID>`, `record_line` 3: the object's
metadata is the record, its images are its figures (09 §9.5), carried as the
Met's own bytes and named by sha256. Nothing in the record is written by
anyone but the Met (CLAUDE.md, the fundamental rule): no description, no
caption made here. An image the Met names and does not serve is the record's
`origin_gaps` "absent", its unit degraded (app/rage/degraded.py). A description of the images is another collection's
claim (an annotations collection), never this one's.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin, because a verifier needs it to reproduce our records. The Met serves
two forms, both probed 2026-11-28:

  * THE API JSON PER OBJECT (`/public/collection/v1/objects/<id>`), kept
    WHOLE as served, is the origin unit every record is parsed from and
    `origin_hash` covers. It holds every column the Open Access CSV holds
    and more: the constituents as a list (role, ULAN, Wikidata, gender), the
    structured `measurements`, the tags with their AAT and Wikidata URLs,
    `primaryImage` and `additionalImages` (the image files), `objectURL`.
    Holding the CSV alone would hold less than the origin gives (invariant
    11), and would hold no image at all. The operator chose the JSON for
    EVERY object, those without images too (2026-11-28, "1st option": their
    structured measurements are in no other form).
  * THE OPEN ACCESS CSV (`MetObjects.csv`, metmuseum/openaccess, CC0,
    341,135,952 B on 2026-11-28) is the bulk. It is fetched FIRST and held
    in the corpus beside the objects (app/acquire/met.py), and no record is
    parsed from it: one row per object, several artists joined by `|`, no
    image URLs, no structured measurements.
  * THE IMAGES are EVERY file the JSON names: `primaryImage` and
    `additionalImages`, the originals, AND `primaryImageSmall`, the Met's
    600-pixel rendition of the primary image (operator, 2026-11-29: "We get
    all the source provides, it is NOT a matter of choice; we can only
    choose the form that suits us better when there are equivalent
    alternatives" — a smaller rendition is not equivalent, it is more of
    what the Met gives). Each lands under its own file name beside the
    JSON (the small one, sharing the original's name, as `2-<name>`) and is
    a figure: the primary, the additional ones, then the small one LAST
    (acquire/met.py `IMAGE_KEYS`). `renditions` says which figure is a
    smaller size of another, so a method reads each picture once.

WHAT `origin_hash` COVERS: the JSON's bytes as served. The images are not in
it: each is named in the record by its own sha256 and verified by it (09
§9.5's figures), and the JSON names each image's URL, so a re-fetch of the
unit (`records-vs-origin`) reproduces both.

WHAT IS KEPT: every key of the JSON. `title` is §9.5's `title`; the
constituents' names are `creators`, in the JSON's order; the tags' terms are
`subjects`; `objectBeginDate` gives `date` where it is a year 1–9999 (a date
BCE is no `YYYY`: then `date` is null and the object's dates stay in
`extra`). Every other key is `extra.<its own name>`, as the API names it,
the ones mapped above included (the full constituents, the tags with their
URLs, `objectBeginDate`). A key the API adds later is kept in
`extra.unlisted` and said as an Issue, never dropped: `extra`'s keys are
fixed for a collection's life (09 §9.5).
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from app import chunking
from app.acquire import met as acquire_met
from app.acquire import unit_images
from app.rage import degraded
from app.backend import OriginForm, Template
from app.rage import scan
from ..base import (PROTOCOL_VERSION, heard_stop, CanonicalDoc, DiscoverState, DocRef, Erasure, Figure, Issue,
                    LicenseClass, Modality, Mutability, PrivacyClass, RawDoc, UnindexableDocument)

#: every key the API's object answer carries (probed 2026-11-28, object
#: 436535), except `objectID` (the native id) and `title` (§9.5's own key)
API_KEYS = (
    "GalleryNumber", "accessionNumber", "accessionYear", "additionalImages", "artistAlphaSort",
    "artistBeginDate", "artistDisplayBio", "artistDisplayName", "artistEndDate", "artistGender",
    "artistNationality", "artistPrefix", "artistRole", "artistSuffix", "artistULAN_URL",
    "artistWikidata_URL", "city", "classification", "constituents", "country", "county",
    "creditLine", "culture", "department", "dimensions", "dynasty", "excavation", "geographyType",
    "isHighlight", "isPublicDomain", "isTimelineWork", "linkResource", "locale", "locus",
    "measurements", "medium", "metadataDate", "objectBeginDate", "objectDate", "objectEndDate",
    "objectName", "objectURL", "objectWikidata_URL", "period", "portfolio", "primaryImage",
    "primaryImageSmall", "region", "reign", "repository", "rightsAndReproduction", "river", "state",
    "subregion", "tags",
)
#: 09 §9.5: `extra`'s keys, fixed for the collection's life — the API's, and
#: `unlisted` for a key it adds later
EXTRA_KEYS = API_KEYS + ("unlisted",)
_MAPPED = {"objectID", "title"}

ISSUES = {
    "unlisted-field": "the object's JSON carries a key this parser does not list; kept in extra.unlisted",
    "no-title": "the object's JSON states no title",
    "degraded": "an image the JSON names the Met does not serve (404/410): the unit is kept, "
                "marked degraded (app/rage/degraded.py), the image in origin_gaps",
}

#: the labelled fields the record's one section is written from, in order:
#: what the text index and the encoder see. The Met's own words only.
_TEXT_FIELDS = (
    ("Object", "objectName"), ("Artist", "artistDisplayName"), ("Artist's life", "artistDisplayBio"),
    ("Date", "objectDate"), ("Culture", "culture"), ("Period", "period"), ("Dynasty", "dynasty"),
    ("Reign", "reign"), ("Medium", "medium"), ("Dimensions", "dimensions"),
    ("Classification", "classification"), ("Department", "department"), ("Portfolio", "portfolio"),
    ("Geography", "geographyType"), ("City", "city"), ("State", "state"), ("County", "county"),
    ("Country", "country"), ("Region", "region"), ("Subregion", "subregion"), ("Locale", "locale"),
    ("Locus", "locus"), ("Excavation", "excavation"), ("River", "river"),
    ("Credit line", "creditLine"),
)

_MAGIC = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"),
          (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"),
          (b"II*\x00", "image/tiff"), (b"MM\x00*", "image/tiff"))


@dataclass(frozen=True)
class MetRaw(RawDoc):
    """fetch's unit with what it learnt reading each image: `{name: (media
    type, sha256, bytes)}`, so parse names the figures without reading the
    images a second time (München, 2026-12-02: met.next's records build read
    every image whole, at ~20 MB/s from tank, once per read)."""
    images: dict = field(default_factory=dict)


def media_type_of(data: bytes) -> str:
    """The file's own type, from its first bytes — never from the URL."""
    for magic, mt in _MAGIC:
        if data.startswith(magic):
            return mt
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def _clean(value) -> str:
    """09 §9.5's text: NFC, LF newlines, no trailing whitespace on a line."""
    text = unicodedata.normalize("NFC", str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def section_text(obj: dict) -> str:
    """The record's one section: the title, then `Label: value` per stated
    field, then the tags. A pure function of the JSON."""
    lines = []
    title = _clean(obj.get("title"))
    if title:
        lines.append(title)
    for label, key in _TEXT_FIELDS:
        v = _clean(obj.get(key))
        if v:
            lines.append(f"{label}: {v}")
    terms = [_clean(t.get("term")) for t in (obj.get("tags") or []) if isinstance(t, dict)]
    terms = [t for t in terms if t]
    if terms:
        lines.append("Tags: " + ", ".join(terms))
    return "\n".join(lines)


def creators_of(obj: dict) -> list[str]:
    names: list[str] = []
    for c in obj.get("constituents") or []:
        n = _clean(c.get("name")) if isinstance(c, dict) else ""
        if n and n not in names:
            names.append(n)
    return names


def date_of(obj: dict) -> str | None:
    y = obj.get("objectBeginDate")
    return f"{y:04d}" if isinstance(y, int) and 1 <= y <= 9999 else None


def slice_token(value) -> str:
    """A department as a slice segment (09 §9.3's safe characters): its
    words joined by `_`, accents folded, anything else dropped —
    "Arts of Africa, Oceania, and the Americas" is
    `Arts_of_Africa_Oceania_and_the_Americas`; none stated is `unknown`."""
    s = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    words = "".join(c if c.isalnum() else " " for c in s).split()
    return "_".join(words) or "unknown"


def origin_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


class MetSource:
    source_id = "met"
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-11-28): the first; no collection made from it yet.
    PARSER_VERSION = 1
    ISSUES = ISSUES
    EXTRA_KEYS = EXTRA_KEYS
    #: CC0: the Open Access data and the public-domain images; each object's
    #: own `isPublicDomain` and `rightsAndReproduction` stay in its record
    license_class = LicenseClass.GREEN
    corpus_provider = "The Metropolitan Museum of Art"
    corpus_license = "CC0-1.0"
    corpus_attribution = "The Metropolitan Museum of Art, Open Access (CC0)"
    privacy_class = PrivacyClass.PUBLIC
    #: a short record: one chunk per object (the `abstract` chunker)
    chunking_profile = chunking.ABSTRACT
    #: the Met revises its records and re-photographs its objects
    mutability = Mutability.MUTABLE
    backend = (OriginForm("each object's API JSON and its image files", Template.MEMBER),)
    #: 06 §6.2: the API serves the current record only
    origin_versions = "replaces"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # an object the Met no longer lists
    native_id_order = "numeric"            # the Met's objectID
    #: what a step-sister's attribution check reads of a record (operator,
    #: 2026-12-06, "B"; app/hold/attribution.py): every constituent and the
    #: Met's artist as it displays and sorts it; its begin and end years and
    #: its own display of the date
    attribution_fields = {"makers": ["creators", "extra.artistDisplayName", "extra.artistAlphaSort"],
                          "begin": "extra.objectBeginDate", "end": "extra.objectEndDate",
                          "date": "extra.objectDate",
                          # version 2 (operator, 2026-12-07, "A"): what the Met names the
                          # object and its medium (app/hold/object_check.py)
                          "object": ["extra.objectName", "title", "extra.classification"],
                          "medium": "extra.medium"}
    #: the prompt a step-sister's describer reads each of its figures with
    #: (operator, 2026-12-07: "each source supplies its own prompt"; 09 §9.3
    #: step_of.method.prompt): the platform's text. WRITING IS NAMED, NEVER
    #: READ (operator, 2026-12-17: "In general, in the description just
    #: mention that there is an inscription, without deciphering it. The
    #: reliability is too low": of 574 papyrus readings whose record names
    #: the script, 123 named another; two looped to max_tokens quoting
    #: hieratic and demotic). Labels and scale bars too (the operator, the
    #: same day, "A": the tested prompt still quoted "30 cm", "E 20418")
    describe_prompt = ("Describe what is visible in this image, plainly and completely: the object or scene, its "
                       "materials, colours, shapes, figures and their actions, and its condition. Where there is "
                       "writing of any kind (an inscription, a signature, a mark, a label, a number), say only that "
                       "it is there, where it is and how it was made (written in ink, incised, painted, stamped, "
                       "printed): do not read, transcribe, quote or translate it, and do not name its script or "
                       "language. This includes museum labels, stickers, inventory numbers and scale bars: say only "
                       "that they are there. Do not name the work, the artist, a person, a place or a date.")
    default_facets = [
        {"field": "date", "kind": "range", "separator": None, "authority": None},
        {"field": "extra.classification", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.culture", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.department", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.isPublicDomain", "kind": "flat", "separator": None, "authority": None},
    ]

    # -- the corpus ----------------------------------------------------------

    def discover(self, state: DiscoverState):
        """Every object whose JSON has landed (the unit's completion mark,
        landed after its images), in objectID order."""
        root = Path(state.corpus_root) / "objects"
        if not root.is_dir():
            return
        found: dict[int, Path] = {}
        for bucket in root.iterdir():
            heard_stop(state)       # the scan's stop, heard per bucket walked (DiscoverState.stopped)
            if not (bucket.is_dir() and bucket.name.isdigit()):
                continue
            for d in bucket.iterdir():
                mark = d / acquire_met.MARK
                if d.name.isdigit() and mark.is_file() and int(d.name) // 1000 == int(bucket.name):
                    found[int(d.name)] = mark
        for oid in sorted(found):
            # THE UNIT'S signature, its images included: parse reads them for
            # the figures, so a replaced image must move the document's
            # signature (tests/origin_coverage.py), not only a new JSON. Not
            # the acquisition's own files (`unit_images.signed`): a staged
            # image, the ETag ledger, which no record byte comes from
            files = [f for f in found[oid].parent.iterdir()
                     if f.is_file() and unit_images.signed(found[oid], f)]
            stats = [f.stat() for f in files]
            # RAGE's stamp (app/rage/scan.py): the newest mtime and the total
            # size, a time the racy rule can judge. Until 2026-12-09 the SUM of
            # the files' mtimes (an older image touched beside a newer file,
            # 2026-11-29): a sum is no time, so it would read as racy for ever;
            # an older file touched is the cursor's to see by content (B,
            # docs/notes/rage-scan.md). A row holding the old sum is carried.
            stp = scan.of_stats(stats)
            yield DocRef(source_id=self.source_id, native_id=str(oid), locator=str(found[oid]),
                         mtime=stp.mtime, size=stp.size,
                         carried_from=(int(sum(st.st_mtime for st in stats)), stp.size))

    def fetch(self, ref: DocRef) -> RawDoc:
        """The unit: its JSON, hashed as `origin_hash`, and every image the
        JSON names, read so that parse reads nothing fetch did not (each
        image is verified by the sha256 its figure names, 09 §9.5) — ONCE:
        its media type, sha256 and size are kept for parse (`MetRaw`)."""
        path = Path(ref.locator)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise UnindexableDocument(f"{path.name}: {type(e).__name__}: {e}") from e
        try:
            obj = json.loads(data)
        except ValueError:
            obj = None                      # parse says what is wrong with it
        images: dict[str, tuple[str, str, int]] = {}
        if isinstance(obj, dict):
            lacks = degraded.lacking(degraded.get(path))
            for url, name in acquire_met.image_names(obj):
                if name in lacks:
                    continue                # the Met did not serve it: a degraded unit (app/rage/degraded.py)
                try:
                    image = (path.parent / name).read_bytes()
                except OSError as e:
                    raise UnindexableDocument(f"object {ref.native_id}: image {name} not held "
                                              f"({type(e).__name__})") from e
                images[name] = (media_type_of(image), hashlib.sha256(image).hexdigest(), len(image))
        return MetRaw(ref=ref, raw_hash=origin_hash(data), path=path, data=data, images=images)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        try:
            obj = json.loads(raw.data)
        except ValueError as e:
            raise UnindexableDocument(f"object {raw.ref.native_id}: not JSON ({e})") from e
        if not isinstance(obj, dict) or str(obj.get("objectID")) != str(raw.ref.native_id):
            raise UnindexableDocument(f"object {raw.ref.native_id}: the JSON is another object's")
        issues: list[Issue] = []
        extra = {k: obj.get(k) for k in API_KEYS}
        unlisted = {k: obj[k] for k in sorted(obj) if k not in API_KEYS and k not in _MAPPED}
        extra["unlisted"] = unlisted
        if unlisted:
            issues.append(Issue("unlisted-field", ", ".join(unlisted)))
        title = _clean(obj.get("title"))
        if not title:
            issues.append(Issue("no-title"))
        text = section_text(obj)
        mark = degraded.get(Path(raw.ref.locator))
        if mark:
            issues.append(Issue("degraded", "; ".join(sorted(degraded.lacking(mark)))))
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=title,
            creators=creators_of(obj),
            language="und",
            date=date_of(obj),
            subjects=[_clean(t.get("term")) for t in (obj.get("tags") or [])
                      if isinstance(t, dict) and _clean(t.get("term"))],
            keys=[],
            extra=extra,
            sections=[("", text)] if text else [],
            raw_hash=raw.raw_hash,
            figures=self._figures(Path(raw.ref.locator).parent, obj, getattr(raw, "images", None) or {}),
            # what the Met did not give (app/rage/degraded.py), 09 §9.5, record_line 3
            origin_gaps=degraded.gaps(degraded.read(Path(raw.ref.locator))),
            issues=issues,
        )

    def _figures(self, unit: Path, obj: dict, read: dict | None = None) -> list[Figure]:
        """One figure per image file the JSON names, in its order. The unit
        landed whole (its JSON last), so an image missing here is a damaged
        corpus, refused — never a record naming a plate it cannot carry.
        An image fetch read (`read`, `MetRaw.images`) is named from what it
        learnt; another is read here."""
        out: list[Figure] = []
        lacks = degraded.lacking(degraded.get(unit / acquire_met.MARK))
        for seq, (_url, name) in enumerate(acquire_met.image_names(obj)):
            if name in lacks:
                continue           # the Met answered 404/410 for it: an origin gap, its seq kept free
            if read and name in read:
                media, digest, size = read[name]
            else:
                p = unit / name
                try:
                    data = p.read_bytes()
                except OSError as e:
                    raise UnindexableDocument(f"object {obj.get('objectID')}: image {name} not held "
                                              f"({type(e).__name__})") from e
                media, digest, size = media_type_of(data), hashlib.sha256(data).hexdigest(), len(data)
            out.append(Figure(href=name, media_type=media, sha256=digest, bytes=size, caption="", seq=seq))
        return out

    #: the records build reads this many plates at once (app/pack/build.py
    #: `_spool_in_threads`): each image is a file of its own, on a pool of
    #: disks that serves several streams
    PLATE_READERS = 8
    #: the parse keeps each image it read for the container (app/pack/plate_cache.py):
    #: read once from the corpus's disks, not twice
    PLATE_CACHE = True

    def renditions(self, record: dict) -> set[int]:
        """The `seq` of each figure of a record line that is a SMALLER SIZE
        of another figure of the same record (the primary image's
        `primaryImageSmall`): held and shown like any figure, but a method
        reading pictures (a step-sister's describer) reads the whole one only.
        Read from the record's own `extra`, which keeps every key the API
        gave."""
        i = acquire_met.small_rendition_index(record.get("extra") or {})
        return set() if i is None else {i}

    def read_slices(self, record: dict) -> dict[int, str]:
        """WHAT A STEP-SISTER READS, BY SLICE (the operator, 2026-11-30: her
        grow options are the objects on view, one photo each or all of them,
        and those not on view by department, the same two ways): `{seq:
        slice}` of every figure a describer reads of this record (its
        renditions left out, as `renditions` says), each in exactly one slice

            view=on/photo=first                       on view, its first photo
            view=on/photo=more                        on view, its other photos
            view=off/department=<dept>/photo=first    not on view, by department
            view=off/department=<dept>/photo=more

        ON VIEW is the record's own `GalleryNumber` (the Met names a gallery
        for an object it shows: 36 of 37 objects its on-view search listed,
        3 of 80 it did not, measured 2026-11-30 — those three most likely on
        view, the search's listing being cut at 10,000 a query). The
        department is the record's own `department`, as a slice segment
        (`slice_token`); none stated is `unknown`. "First" is the first
        figure read, in the record's order: the primary image where the Met
        served it. Read from the record's `extra` alone, so the same record
        gives the same slices on every node."""
        x = record.get("extra") or {}
        small = self.renditions(record)
        seqs = sorted(f["seq"] for f in (record.get("figures") or [])
                      if f.get("carried", True) and f.get("seq") not in small)
        if not seqs:
            return {}
        if str(x.get("GalleryNumber") or "").strip():
            base = "view=on"
        else:
            base = f"view=off/department={slice_token(x.get('department'))}"
        return {s: f"{base}/photo={'first' if i == 0 else 'more'}" for i, s in enumerate(seqs)}

    def read_figures(self, path: Path, native_id: int, hrefs: dict[str, str]) -> dict[str, bytes]:
        """`{sha256: href}` -> `{sha256: bytes}` for one object (plugin_io)."""
        unit = Path(path).parent if Path(path).name == acquire_met.MARK else Path(path)
        out: dict[str, bytes] = {}
        for digest, href in hrefs.items():
            data = (unit / href).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"object {native_id}: {href} is not the image the record names")
            out[digest] = data
        return out
