"""LouvreSource — CorpusSource over the Louvre's collections database
(collections.louvre.fr): every object its sitemap lists, its record whole;
its pictures ORIGIN-ONLY (operator, 2026-12-11: "Extend the specs to include
contents that can be downloaded from the source but not re-shared"; 04 §4.4,
09 §9.3 `license.origin_only`, docs/notes/origin-only-content.md,
docs/notes/louvre.md).

ONE RECORD PER OBJECT, `louvre:<ark>`, `record_line` 3, ON THE MET'S TEMPLATE
(Architecture, 2026-12-11, the operator's choice A): the object's notice is
the record, its admitted pictures are its figures (09 §9.5), the Louvre's own
bytes named by sha256, read as the Met's are. A picture the notice names and
this collection does not hold has no figure entry, its `seq` kept free, and
the record's `origin_gaps` says why: "not-admitted" (the admitted rule,
applied by the unit that fetches: app/acquire/louvre.py `picture_names`,
`vet`) or "absent" (the Louvre answered 404/410: a degraded unit). Both come
from RAGE's mark (app/rage/degraded.py). The figure containers are built and
held on this node like the Met's and NEVER published, seeded or served: the
Codex marks figures origin-only (04 §4.4, app/rage/origin_only.py). Nothing in
the record is written by anyone but the Louvre (CLAUDE.md, the fundamental
rule).

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the plugin,
because a verifier needs it to reproduce our records. The Louvre serves:

  * THE JSON PER OBJECT (`/ark:/53355/<ark>.json`, ~4 KB), kept WHOLE as
    served, is the origin unit every record is parsed from and
    `origin_hash` covers. It is the database's own notice: every field the
    object's page shows and more (the structured dates, dimensions,
    acquisition details, the index, the bibliography, each picture's URLs,
    credit, type and position). The text is French only.
  * THE OBJECT'S PAGE (`/ark:/53355/<ark>`, HTML, French and English) shows
    the same notice inside the site's chrome; the English page translates
    the interface, not the notice. Less than the JSON, and wrapped: not used.
  * THE CSV EXPORT of a search (`/search/export`) is barred by robots.txt;
    it is never asked. There is no other bulk, so the bulk-first rule has
    nothing to apply to (app/acquire/louvre.py).
  * THE SITEMAP (`/sitemap.xml`, 26 parts) is the listing: each object's
    page and its `lastmod`. Its `<image:license>` repeats the JSON's credit;
    nothing in it is the object's that the JSON lacks.
  * THE PICTURES each JSON names (`urlImage`, `urlThumbnail`): ORIGIN-ONLY.
    The Louvre's CGU (TERMS.txt) allows downloading its photographs of works
    out of copyright for "toute utilisation non collective dans un cadre
    strictement privé" and a closed list of museographic, scientific and
    educational uses, never their redistribution; photographs credited
    "GrandPalaisRmn" for another institution need that institution's
    agreement, and ADAGP works its own. So a node fetches the admitted ones
    for itself (app/acquire/louvre.py `ADMITTED`, default deny) and hands
    none on. Its robots.txt
    also bars named AI crawlers (GPTBot, ClaudeBot, anthropic-ai, CCBot …)
    from `*.jpg`, `*.png`, `*.webp`; Louise's fetcher is none of them. The admitted pictures
    are fetched with their object, in its unit, beside its object.json (the
    Met's template: app/acquire/unit_images.py; not rows of fetch_files) —
    docs/notes/louvre.md.

WHAT `origin_hash` COVERS: the JSON's bytes as served. The pictures are not in
it: each is named by its own sha256 and verified by it (09 §9.5's figures),
and the JSON names each picture's URL, so a re-fetch of the unit
(`records-vs-origin`) reproduces both — as the Met's.

WHAT IS KEPT: every key of the JSON. `title` is §9.5's `title`; the creators'
labels are `creators`, in the JSON's order; the first stated creation date's
`startYear` gives `date` where it is a year 1–9999. The JSON's `modified `
key (sic: a trailing space, as served on 2026-12-11) is `extra.modified`;
every other key is `extra.<its own name>`. A key the Louvre adds later is
kept in `extra.unlisted` and said as an Issue, never dropped.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from pathlib import Path

from app.format import chunking
from app.acquire import louvre as acquire_louvre
from app.acquire import unit_images
from app.engines.backend import OriginForm, Template
from app.plugins.met.source import MetRaw as UnitRaw, MetSource, media_type_of
from app.rage import degraded, scan
from ..base import (PROTOCOL_VERSION, heard_stop, CanonicalDoc, DiscoverState, DocRef, Erasure, Figure, Issue, LicenseClass,
                    Modality, Mutability, PrivacyClass, RawDoc, UnindexableDocument)

#: every key the JSON carries (probed 2026-12-11, cl010000780, cl010254414,
#: cl010062370), except `title` (§9.5's own key) and `modified ` (as
#: `modified`, below). `arkId` is kept as served: the native id is its number
#: (parser 3, `acquire_louvre.native_id_of`), the ark the origin's own id
API_KEYS = (
    "arkId", "url", "titleComplement", "denominationTitle", "displayDateCreated", "currentLocation", "room",
    "isMuseesNationauxRecuperation", "dateCreated", "creator", "objectNumber", "collection",
    "printsDrawingsEntity", "printsDrawingsCollection", "objectType", "originalObject", "printState",
    "description", "inscriptions", "namesAndTitles", "onomastics", "dimension", "shape",
    "materialsAndTechniques", "placeOfCreation", "dateOfDiscovery", "placeOfDiscovery", "provenance",
    "historicalContext", "objectHistory", "jabachInventory", "napoleonInventory", "previousOwner",
    "acquisitionDetails", "ownedBy", "heldBy", "longTermLoanTo", "index", "bibliography", "exhibition",
    "relatedWork", "image",
)
#: the JSON's own spelling of its update date, and the spelling it may take
MODIFIED_KEYS = ("modified ", "modified")
#: 09 §9.5: `extra`'s keys, fixed for the collection's life
EXTRA_KEYS = API_KEYS + ("modified", "unlisted")
_MAPPED = {"title", *MODIFIED_KEYS}


def _listed(obj: dict) -> dict:
    """The record's `extra` for the keys the API lists, `modified ` (sic)
    as `modified` — what `parse` writes and `extra_at` reads back."""
    extra = {k: obj.get(k) for k in API_KEYS}
    extra["modified"] = next((obj[k] for k in MODIFIED_KEYS if k in obj), None)
    return extra

ISSUES = {
    "unlisted-field": "the object's JSON carries a key this parser does not list; kept in extra.unlisted",
    "no-title": "the object's JSON states no title",
    "degraded": "a picture the JSON names the Louvre does not serve (404/410): the unit is kept, "
                "marked degraded (app/rage/degraded.py), the picture in origin_gaps",
}

#: the labelled fields the record's one section is written from, in order:
#: what the text index and the encoder see. The Louvre's own words only.
_TEXT_FIELDS = (
    ("Complément de titre", "titleComplement"), ("Date", "displayDateCreated"),
    ("Collection", "collection"), ("Type d'objet", "objectType"), ("Description", "description"),
    ("Inscriptions", "inscriptions"), ("Noms et titres", "namesAndTitles"), ("Onomastique", "onomastics"),
    ("Forme", "shape"), ("Matériaux et techniques", "materialsAndTechniques"),
    ("Lieu de création", "placeOfCreation"), ("Date de découverte", "dateOfDiscovery"),
    ("Lieu de découverte", "placeOfDiscovery"), ("Provenance", "provenance"),
    ("Historique", "objectHistory"), ("Localisation", "currentLocation"), ("Salle", "room"),
    ("Propriétaire", "ownedBy"), ("Affectataire", "heldBy"),
)


def _clean(value) -> str:
    """09 §9.5's text: NFC, LF newlines, no trailing whitespace on a line."""
    text = unicodedata.normalize("NFC", str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def section_text(obj: dict) -> str:
    """The record's one section: the title, the creators, then `Label :
    value` per stated field, then the denominations. A pure function of the JSON."""
    lines = []
    title = _clean(obj.get("title"))
    if title:
        lines.append(title)
    names = creators_of(obj)
    if names:
        lines.append("Auteur(s) : " + " ; ".join(names))
    for label, key in _TEXT_FIELDS:
        v = _clean(obj.get(key))
        if v:
            lines.append(f"{label} : {v}")
    dens = [_clean(d.get("value")) for d in (obj.get("denominationTitle") or []) if isinstance(d, dict)]
    dens = [d for d in dens if d]
    if dens:
        lines.append("Dénomination : " + " ; ".join(dict.fromkeys(dens)))
    return "\n".join(lines)


def creators_of(obj: dict) -> list[str]:
    names: list[str] = []
    for c in obj.get("creator") or []:
        n = _clean(c.get("label")) if isinstance(c, dict) else ""
        if n and n not in names:
            names.append(n)
    return names


def date_of(obj: dict) -> str | None:
    for d in obj.get("dateCreated") or []:
        y = d.get("startYear") if isinstance(d, dict) else None
        if isinstance(y, int) and not isinstance(y, bool):
            return f"{y:04d}" if 1 <= y <= 9999 else None
    return None


def origin_hash(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=16).hexdigest()


#: the admitted rule is the unit's (app/acquire/louvre.py), named here for the
#: guidelines and the tests
ADMITTED = acquire_louvre.ADMITTED
admitted = acquire_louvre.admitted
out_of_copyright = acquire_louvre.out_of_copyright
WORK_MADE_BY = acquire_louvre.WORK_MADE_BY
CREATOR_DIED_BY = acquire_louvre.CREATOR_DIED_BY


class LouvreSource:
    source_id = "louvre"
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-12-11): the first; no collection made from it yet.
    #: 2: the pictures admitted only for a work out of copyright (WORK_MADE_BY,
    #: CREATOR_DIED_BY; Architecture's review of #1323, B2)
    #: 3 (2026-12-12): the native id is the ark's number, numeric order, and
    #: `arkId` is `extra.arkId` — the ark refused every row of the first build
    PARSER_VERSION = 3
    ISSUES = ISSUES
    EXTRA_KEYS = EXTRA_KEYS
    #: the notices are Licence Ouverte 2.0 (Etalab), CGU 4.1.2; the pictures
    #: are under the CGU's own terms (4.1.1) and never leave a node
    license_class = LicenseClass.YELLOW
    #: 04 §4.4, 09 §9.3: what each node fetches from the origin itself and
    #: none hands on — the plugin DECLARES it, RAGE enforces it
    #: (app/rage/origin_only.py); written into the Codex by the template
    origin_only = ("figures",)
    corpus_provider = "Musée du Louvre"
    #: a hit's link to the object's page reads "at the Louvre ↗"
    #: (app/ask/pictures.py `of_record`), the page the record's own `url` names
    pictures_at = "the Louvre"
    page_key = "url"
    corpus_license = "Licence Ouverte 2.0 (Etalab)"
    #: CGU 4.1.2: "mentionner la paternité des Informations, leur source (au
    #: minimum en citant le musée du Louvre) et la date de leur dernière mise
    #: à jour" — the date is each record's `extra.modified`
    corpus_attribution = "Musée du Louvre, collections.louvre.fr (Licence Ouverte 2.0)"
    privacy_class = PrivacyClass.PUBLIC
    #: a short record: one chunk per object (the `abstract` chunker)
    chunking_profile = chunking.ABSTRACT
    #: the Louvre revises its notices (`modified `, the sitemap's lastmod)
    mutability = Mutability.MUTABLE
    backend = (OriginForm("each object's JSON notice", Template.MEMBER),)
    #: 06 §6.2: the JSON route serves the current notice only
    origin_versions = "replaces"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # an object the sitemap no longer lists
    native_id_order = "numeric"            # the ark's nine digits (native_id_of)
    #: what a step-sister's attribution check reads of a record (app/hold/
    #: attribution.py; the Met's template): its creators' labels; the least
    #: start and greatest end year of every date it states (`date` holds the
    #: first start year alone, and none before year 1: a range or an antiquity
    #: would be checked wrongly or not at all; 09 §9.3, amended 2026-12-12);
    #: and its own display of the date, for the correction prompt. No
    #: `object` or `medium`: app/hold/object_check.py's vocabularies are
    #: English subsets of the Getty AAT and the Louvre writes French
    #: ("huile sur bois"), so they would check nothing — or a false cognate
    attribution_fields = {"makers": ["creators"],
                          "begin": "extra.dateCreated.startYear", "end": "extra.dateCreated.endYear",
                          "date": "extra.displayDateCreated"}
    default_facets = [
        {"field": "date", "kind": "range", "separator": None, "authority": None},
        {"field": "extra.collection", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.currentLocation", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.ownedBy", "kind": "flat", "separator": None, "authority": None},
    ]

    # -- the corpus: the Met's per-object unit (app/plugins/met/source.py) ----

    def discover(self, state: DiscoverState):
        """Every object whose JSON has landed (the unit's completion mark,
        landed after its pictures), in ark order; signed over every file of
        the unit, its pictures and RAGE's mark included (the Met's rule)."""
        root = Path(state.corpus_root) / "objects"
        if not root.is_dir():
            return
        found: dict[str, Path] = {}
        for bucket in root.iterdir():
            heard_stop(state)       # the scan's stop, heard per bucket walked (DiscoverState.stopped)
            if not bucket.is_dir():
                continue
            for d in bucket.iterdir():
                mark = d / acquire_louvre.MARK
                ark = acquire_louvre.ark_of(f"objects/{bucket.name}/{d.name}/{acquire_louvre.MARK}")
                if ark is not None and mark.is_file():
                    found[ark] = mark
        for ark in sorted(found):
            files = [f for f in found[ark].parent.iterdir()
                     if f.is_file() and unit_images.signed(found[ark], f)]
            stp = scan.of_stats([f.stat() for f in files])
            yield DocRef(source_id=self.source_id, native_id=acquire_louvre.native_id_of(ark),
                         locator=str(found[ark]),
                         mtime=stp.mtime, size=stp.size)

    def fetch(self, ref: DocRef) -> RawDoc:
        """The unit: its JSON, hashed as `origin_hash`, and every picture it
        holds, read ONCE (its type, sha256 and size kept for parse), as the
        Met's `fetch`."""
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
            mark = degraded.read(path)
            away = degraded.lacking(mark) | degraded.withheld(mark)
            for p in acquire_louvre.picture_names(obj):
                if p.name in away:
                    continue
                try:
                    image = (path.parent / p.name).read_bytes()
                except OSError as e:
                    raise UnindexableDocument(f"{ref.native_id}: picture {p.name} not held "
                                              f"({type(e).__name__})") from e
                images[p.name] = (media_type_of(image), hashlib.sha256(image).hexdigest(), len(image))
        return UnitRaw(ref=ref, raw_hash=origin_hash(data), path=path, data=data, images=images)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        try:
            obj = json.loads(raw.data)
        except ValueError as e:
            raise UnindexableDocument(f"{raw.ref.native_id}: not JSON ({e})") from e
        try:
            ark = acquire_louvre.ark_of_native(raw.ref.native_id)
        except ValueError as e:
            raise UnindexableDocument(str(e)) from e
        if not isinstance(obj, dict) or obj.get("arkId") != ark:
            raise UnindexableDocument(f"{raw.ref.native_id}: the JSON is another object's")
        issues: list[Issue] = []
        extra = _listed(obj)
        unlisted = {k: obj[k] for k in sorted(obj) if k not in API_KEYS and k not in _MAPPED}
        extra["unlisted"] = unlisted
        if unlisted:
            issues.append(Issue("unlisted-field", ", ".join(unlisted)))
        title = _clean(obj.get("title"))
        if not title:
            issues.append(Issue("no-title"))
        text = section_text(obj)
        locator = Path(raw.ref.locator)
        bad = degraded.get(locator)
        if bad:
            issues.append(Issue("degraded", "; ".join(sorted(degraded.lacking(bad)))))
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=title,
            creators=creators_of(obj),
            language="fr",
            date=date_of(obj),
            subjects=[],
            keys=[],
            extra=extra,
            sections=[("", text)] if text else [],
            raw_hash=raw.raw_hash,
            figures=self._figures(locator.parent, obj, getattr(raw, "images", None) or {}),
            # what this collection does not hold, and why (RAGE's mark: "absent",
            # "not-admitted"), 09 §9.5, record_line 3
            origin_gaps=degraded.gaps(degraded.read(locator)),
            issues=issues,
        )

    def _figures(self, unit: Path, obj: dict, read: dict | None = None) -> list[Figure]:
        """One figure per picture the unit holds, in `picture_names`' order,
        each at its position (`seq`); a picture not held (withheld or lacking,
        RAGE's mark — read alone: the admitted rule is the acquisition's,
        Architecture's nit on #1329) leaves its seq free (the Met's `_figures`). The unit
        landed whole, so a picture missing otherwise is a damaged corpus,
        refused."""
        out: list[Figure] = []
        mark = degraded.read(unit / acquire_louvre.MARK)
        away = degraded.lacking(mark) | degraded.withheld(mark)
        for seq, p in enumerate(acquire_louvre.picture_names(obj)):
            if p.name in away:
                continue
            if read and p.name in read:
                media, digest, size = read[p.name]
            else:
                try:
                    data = (unit / p.name).read_bytes()
                except OSError as e:
                    raise UnindexableDocument(f"{obj.get('arkId')}: picture {p.name} not held "
                                              f"({type(e).__name__})") from e
                media, digest, size = media_type_of(data), hashlib.sha256(data).hexdigest(), len(data)
            out.append(Figure(href=p.name, media_type=media, sha256=digest, bytes=size, caption="", seq=seq))
        return out

    #: as the Met's (app/plugins/met/source.py): each picture a file of its own
    PLATE_READERS = 8
    PLATE_CACHE = True
    #: THE MAIN PICTURE ONLY IS EMBEDDED (operator, 2026-12-24: "The met and the louvre
    #: collection types: when images are embedded only the main one is"; app/hold/figure_embed.py
    #: `main_only`): every picture is held and shown, the first that is no rendition embedded
    FIGURES_EMBEDDED = "main"

    def held_unit(self, path: Path, line: dict):
        """RAGE's held unit, unchanged (app/rage/unit_parts.py; operator,
        2026-12-24): the line built from this unit is taken where its JSON
        hashes to the line's `origin_hash`, each image it names is held at
        the size the line records, and its degraded mark says the same —
        no image read. `judged(...).plates` names each carried plate."""
        from app.rage import unit_parts
        return unit_parts.judged(line, path, origin_hash=origin_hash,
                                 names=lambda data: {seq: p.name for seq, p in enumerate(acquire_louvre.picture_names(json.loads(data)))})

    def renditions(self, record: dict) -> set[int]:
        """The `seq` of each figure that is a SMALLER SIZE of another: the
        Louvre's `urlThumbnail` of each picture (role "thumbnail"). Shown as
        the preview; a method reading pictures reads the whole one only. Read
        from the record's own `extra`, which keeps the JSON's `image`."""
        x = record.get("extra") or {}
        return {i for i, p in enumerate(acquire_louvre.picture_names(x)) if p.role == "thumbnail"}

    def attribution(self, record: dict) -> dict | None:
        """WHAT THE LICENCE MAKES A CONDITION, on every hit (CGU 4.1.2:
        "mentionner la paternité des Informations, leur source (au minimum en
        citant le musée du Louvre) et la date de leur dernière mise à jour";
        docs/notes/collection-fields.md §1.4, D2; the operator, 2026-12-12,
        "B"): the provider, the notice's `extra.modified` and its permalink
        `extra.url` — the record's own fields, never another source's. A
        notice that states no date shows none (the corpus does not say it)."""
        x = record.get("extra") or {}

        def said(v: object) -> str | None:
            return str(v).strip() or None if v is not None else None
        return {"by": self.corpus_provider, "updated": said(x.get("modified")),
                "link": said(x.get("url")), "license": self.corpus_license}

    def extra_at(self, path: Path) -> dict | None:
        """The record's `extra` as the notice this node indexed gives it —
        the unit's JSON at the manifest's `path` (the discovery's locator) —
        or None where it cannot be read. What a hit's attribution is read
        from first: a notice fetched after the last snapshot has no record
        yet, and one revised since carries its newer date
        (app/ask/pictures.py `attributions`)."""
        try:
            obj = json.loads(Path(path).read_bytes())
        except (OSError, ValueError):
            return None
        return _listed(obj) if isinstance(obj, dict) else None

    def figure_credits(self, record: dict) -> dict[int, str]:
        """`{seq: credit}`: each picture's `copyright` as its notice states it
        (CGU 4.1.1: every use of a picture names its credit and the notice's
        permalink), by the figure's `seq` — `picture_names`' order, the same
        rule `_figures` and `renditions` read. A picture whose notice states
        no credit has none here."""
        x = record.get("extra") or {}
        return {i: p.credit for i, p in enumerate(acquire_louvre.picture_names(x)) if p.credit}

    def read_figures(self, path: Path, native_id: str, hrefs: dict[str, str]) -> dict[str, bytes]:
        """`{sha256: href}` -> `{sha256: bytes}` for one object (plugin_io)."""
        unit = Path(path).parent if Path(path).name == acquire_louvre.MARK else Path(path)
        out: dict[str, bytes] = {}
        for digest, href in hrefs.items():
            data = (unit / href).read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(f"{native_id}: {href} is not the picture the record names")
            out[digest] = data
        return out
