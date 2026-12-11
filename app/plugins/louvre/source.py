"""LouvreSource — CorpusSource over the Louvre's collections database
(collections.louvre.fr): every object its sitemap lists, its record whole;
its pictures ORIGIN-ONLY (operator, 2026-12-11: "Extend the specs to include
contents that can be downloaded from the source but not re-shared"; 04 §4.4,
09 §9.3 `license.origin_only`, docs/notes/origin-only-content.md,
docs/notes/louvre.md).

ONE RECORD PER OBJECT, `louvre:<ark>`, `record_line` 3 with `figures: []` on
every line: the pictures are never in a record, a SHARD or a snapshot. Each
node fetches them for itself (`hold records fetch <c> --figures`), into its
own state, through RAGE (app/rage/origin_figures.py); `origin_figures` below
is the plugin's whole part in it: which pictures the record's own `extra.image`
names and which of them may be fetched at all. Nothing in the record is
written by anyone but the Louvre (CLAUDE.md, the fundamental rule).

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
    for itself (`ADMITTED`, default deny) and hands none on. Its robots.txt
    also bars named AI crawlers (GPTBot, ClaudeBot, anthropic-ai, CCBot …)
    from `*.jpg`, `*.png`, `*.webp`; Louise's fetcher is none of them, and its
    pictures are fetched only by an explicit grow choice (docs/notes/louvre.md).

WHAT `origin_hash` COVERS: the JSON's bytes as served.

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
import re
import unicodedata
from pathlib import Path

from app import chunking
from app.acquire import louvre as acquire_louvre
from app.backend import OriginForm, Template
from app.rage import scan
from ..base import (PROTOCOL_VERSION, CanonicalDoc, DiscoverState, DocRef, Erasure, Issue, LicenseClass,
                    Modality, Mutability, PrivacyClass, RawDoc, UnindexableDocument)

#: every key the JSON carries (probed 2026-12-11, cl010000780, cl010254414,
#: cl010062370), except `arkId` (the native id), `title` (§9.5's own key) and
#: `modified ` (as `modified`, below)
API_KEYS = (
    "url", "titleComplement", "denominationTitle", "displayDateCreated", "currentLocation", "room",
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
_MAPPED = {"arkId", "title", *MODIFIED_KEYS}

ISSUES = {
    "unlisted-field": "the object's JSON carries a key this parser does not list; kept in extra.unlisted",
    "no-title": "the object's JSON states no title",
}

#: THE PICTURES A NODE MAY FETCH (default deny; docs/notes/louvre.md, versioned
#: with the parser): the Louvre's own photographs — credited to the Musée du
#: Louvre, or to GrandPalaisRmn FOR the Musée du Louvre, the year and the
#: department or photographer after them as stated. Never a credit naming
#: ADAGP (its works need its own authorisation, CGU 4.1.1.1), never another
#: institution's (CGU 4.1: its prior agreement), never an unknown credit.
ADMITTED = re.compile(
    r"^©\s*(?:\d{4}\s+)?(?:Musée du Louvre(?:\s*,\s*Dist\.\s*GrandPalaisRmn)?"
    r"|GrandPalaisRmn\s*\(musée du Louvre\))\s*(?:/.*)?$", re.IGNORECASE | re.DOTALL)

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


def admitted(credit: str) -> bool:
    """Whether a picture with this credit may be fetched at all (`ADMITTED`)."""
    c = " ".join(str(credit or "").split())
    return bool(c) and "adagp" not in c.lower() and ADMITTED.match(c) is not None


#: THE WORK OUT OF COPYRIGHT, AS THE NOTICE STATES IT (Architecture's review of
#: #1323, B2). CGU 4.1.1.2's free private use covers only "œuvres non protégées
#: au titre du droit d'auteur"; a protected work needs its rights holders'
#: authorisation whatever the photograph's credit (4.1.1.1: Kiefer, Braque,
#: Twombly, Pei …). A picture is admitted only where its credit is AND the
#: notice shows the work free: every `dateCreated` ends by WORK_MADE_BY, or
#: every creator entry states a death year by CREATOR_DIED_BY — 70 years post
#: mortem (CPI L123-1) plus the 30 of L123-10 ("mort pour la France"), with
#: margin. Anything else — no dates, a creator with no death year on a work
#: after WORK_MADE_BY — is denied. Versioned with the parser (PARSER_VERSION).
WORK_MADE_BY = 1850
CREATOR_DIED_BY = 1925
_YEAR = re.compile(r"(?<!\d)-?\d{1,4}(?!\d)")


def _death_year(creator: dict) -> int | None:
    """The latest year a creator entry's "date de mort" states, or None."""
    years: list[int] = []
    for d in creator.get("dates") or ():
        if isinstance(d, dict) and str(d.get("type") or "").strip().lower() == "date de mort":
            years += [int(y) for y in _YEAR.findall(str(d.get("date") or ""))]
    return max(years) if years else None


def out_of_copyright(extra: dict) -> bool:
    """Whether the notice itself shows the work out of copyright (above)."""
    made = [d for d in (extra.get("dateCreated") or ()) if isinstance(d, dict)]
    if made and all(isinstance(d.get("endYear"), int) and not isinstance(d.get("endYear"), bool)
                    and d["endYear"] <= WORK_MADE_BY for d in made):
        return True
    creators = [c for c in (extra.get("creator") or ()) if isinstance(c, dict)]
    if not creators:
        return False
    deaths = [_death_year(c) for c in creators]
    return all(y is not None and y <= CREATOR_DIED_BY for y in deaths)


class LouvreSource:
    source_id = "louvre"
    protocol_version = PROTOCOL_VERSION
    #: 1 (2026-12-11): the first; no collection made from it yet.
    #: 2: the pictures admitted only for a work out of copyright (WORK_MADE_BY,
    #: CREATOR_DIED_BY; Architecture's review of #1323, B2)
    PARSER_VERSION = 2
    #: the longest side a picture may have to be held (app/rage/figure_fetch.py):
    #: CGU 4.1.1.2's free use is of the site's "moyenne définition"; measured,
    #: the `large` renditions are 1500 px on their long side and the
    #: `original` ones 539×768 to 1489×1154 (Architecture, 2026-12-11)
    origin_figures_max_side = 1500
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
    #: how a hit's link to the object's page reads ("at the Louvre ↗")
    pictures_at = "the Louvre"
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
    native_id_order = "bytes"              # the ark name, `cl` and nine digits
    default_facets = [
        {"field": "date", "kind": "range", "separator": None, "authority": None},
        {"field": "extra.collection", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.currentLocation", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.ownedBy", "kind": "flat", "separator": None, "authority": None},
    ]

    # -- the corpus ----------------------------------------------------------

    def discover(self, state: DiscoverState):
        """Every object whose JSON has landed, in ark order."""
        root = Path(state.corpus_root) / "objects"
        if not root.is_dir():
            return
        found: dict[str, Path] = {}
        for bucket in root.iterdir():
            if not bucket.is_dir():
                continue
            for f in bucket.iterdir():
                ark = acquire_louvre.ark_of(f"objects/{bucket.name}/{f.name}")
                if ark is not None and f.is_file():
                    found[ark] = f
        for ark in sorted(found):
            st = found[ark].stat()
            stp = scan.of_stats([st])
            yield DocRef(source_id=self.source_id, native_id=ark, locator=str(found[ark]),
                         mtime=stp.mtime, size=stp.size)

    def fetch(self, ref: DocRef) -> RawDoc:
        path = Path(ref.locator)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise UnindexableDocument(f"{path.name}: {type(e).__name__}: {e}") from e
        return RawDoc(ref=ref, raw_hash=origin_hash(data), path=path, data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        try:
            obj = json.loads(raw.data)
        except ValueError as e:
            raise UnindexableDocument(f"{raw.ref.native_id}: not JSON ({e})") from e
        if not isinstance(obj, dict) or obj.get("arkId") != raw.ref.native_id:
            raise UnindexableDocument(f"{raw.ref.native_id}: the JSON is another object's")
        issues: list[Issue] = []
        extra = {k: obj.get(k) for k in API_KEYS}
        extra["modified"] = next((obj[k] for k in MODIFIED_KEYS if k in obj), None)
        unlisted = {k: obj[k] for k in sorted(obj) if k not in API_KEYS and k not in _MAPPED}
        extra["unlisted"] = unlisted
        if unlisted:
            issues.append(Issue("unlisted-field", ", ".join(unlisted)))
        title = _clean(obj.get("title"))
        if not title:
            issues.append(Issue("no-title"))
        text = section_text(obj)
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
            figures=[],                   # ORIGIN-ONLY: never in a record (09 §9.5, record_line 3)
            origin_gaps=[],
            issues=issues,
        )

    # -- the pictures: origin-only (app/rage/origin_figures.py) ---------------

    def origin_figures(self, record: dict) -> list:
        """The pictures the record's own `extra.image` names, in the Louvre's
        `position` order: each picture's `urlImage`, then its `urlThumbnail`
        (another size of it: roles "image" and "thumbnail"), each with its credit and
        whether it may be fetched at all (`admitted`, the Louvre's own media
        host, and the work out of copyright as the notice states it). Read from the record alone, so the same on every node."""
        from app.rage.origin_figures import OriginFigure
        free = out_of_copyright(record.get("extra") or {})
        images = [im for im in ((record.get("extra") or {}).get("image") or []) if isinstance(im, dict)]
        images.sort(key=lambda im: (im.get("position") if isinstance(im.get("position"), int) else 1 << 30))
        out: list = []
        seen: set[str] = set()
        for im in images:
            credit = _clean(im.get("copyright"))
            for key, role in (("urlImage", "image"), ("urlThumbnail", "thumbnail")):
                url = str(im.get(key) or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                out.append(OriginFigure(seq=len(out), url=url, credit=credit,
                                        admitted=free and admitted(credit) and acquire_louvre.image_host(url),
                                        role=role))
        return out
