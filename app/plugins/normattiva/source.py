"""NormattivaSource — CorpusSource over Normattiva's precompiled Akoma Ntoso
collections (dati.normattiva.it), on the generic ELI layer (../eli.py).

ONE RECORD PER EXPRESSION (docs/notes/normattiva-multivigenza-review.md §3,
operator's decision 2026-10-12). Every member of the multivigente zips is a
record: the act as originally published (`ORIGINALE`) and each consolidated
text (`VIGENZA_<date>`). A question about the law in force on a date is
answered by validity — `vigenza_from` on the record, its end derived from
the next version's start by the version table the index keeps — never by
similarity between versions (invariant 4) and never by the snapshot chain,
which stays what 02 §2.2 says it is: when we held what the origin had
published.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin, because a verifier needs it to reproduce our records:

  * AKN, not XML-NIR, JSON, HTML, PDF or the "URI" export. It is the only
    form that carries the structure (partitions, articles, commi, lettere,
    annexes) and the metadata (FRBR identifiers, URN:NIR, ELI, lifecycle,
    modifications, references) together. The JSON export was measured
    (review §1): it adds `abrogato: si|no` and nothing on validity ends.
  * MULTIVIGENTE wherever the origin serves it — 22 of its 23 collections,
    7.3 GB, 331,449 members on 2026-10-12 — because it holds every version
    and includes every act's ORIGINALE. ORIGINALE only for the repealed
    acts (`Atti normativi abrogati`), which the origin publishes in no
    other form: a repealed act has no consolidation to produce. Repeal is
    metadata, never deletion (eli-legal-plugins.md §5.7).
  * The precompiled zip, not the per-article API: one GET per collection.

THE VERSION KEY is the origin's own identifier of the Expression, read from
the member name and agreeing with the member's ELI alias (`…/ORIGINAL`,
`…/CONSOLIDATED/20010201`) — NOT its `FRBRExpression` date, which the
review found stale on a real member (`ita@1993-10-10` on the 2001-02-01
version), and never the member's `V<n>`, a per-zip sequence. The id sorts
by the START OF VALIDITY, which is what keeps arrival monotonic (02 §2.2):
a version the origin publishes next month starts next month. An
ORIGINALE's id sorts by its publication date (the member name carries no
other date, and nothing enters into force before it is published, so
arrival stays monotonic); its VALIDITY starts at the Expression date the
member states — `original_start`, the rule review §7 measured on 220
originals of the 22 collections — which the index carries as its own
column beside the id (app/engines/validity.py). The entry into force the origin
states in the preface note is kept beside it as `entry_into_force`; the
Expression date is in `extra.frbr` with the rest of the identification.

A REPEAL STATE is a version like any other: the origin's last word on a
repealed act, every article reading "((PROVVEDIMENTO ABROGATO DAL …))",
dated the day the repeal took effect. It yields no chunk, closes the
version before it, and carries `in_force: false` and the repealing act's
words. 87,798 members of the archive are repeal states (review §1).

NO FLOOR (parser 8, operator 2026-10-13: "I want everything"). Parser 7
dropped every version whose validity ended on or before 1948-01-01 ("from
the Constitution onwards"); a query for article 12 of the 1919 emigration
consolidated text, repealed in 1930, found the act and none of the words
the article had while in force. Every version the origin carries since
1861 is discovered now: 341,959 against 318,349.

ONE COPY PER EXPRESSION: the repealed acts' originals sit in their own zip
and in `Regi decreti`'s (79,922 acts), and 4,142 acts sit in two live
collections. The copy is chosen deterministically — the M zip before V
before O, then path, then member — and `origin` names the one taken.

Normattiva's own notice, surfaced rather than buried: its texts are NOT
OFFICIAL — the printed Gazzetta Ufficiale prevails (TERMS.txt).

Locator: `<zip>::<member>` — one member is one record. `origin` is therefore
`<zip>#<member>` (plugin_io.origin_locator); the member's bytes as stored
are what `origin_hash` covers, base64 included.
"""
import calendar
import hashlib
import re
import threading
import zipfile
from pathlib import Path

from .. import eli
from app.engines.backend import OriginForm, Template
from ..base import (CanonicalDoc, DiscoverState, DocRef, Edge, Erasure, Issue, LicenseClass,
                    Modality, Mutability, PROTOCOL_VERSION, PrivacyClass, RawDoc,
                    UnindexableDocument)
from . import akn, rendition

_LOCATOR_SEP = "::"

#: `<TIPO>_<YYYYMMDD>_<N>/<dataGU>_<codiceRedazionale>_<VIGENZA_<date>|ORIGINALE>_V<n>.xml`
#: — the (publication date, codice redazionale) pair is the act's unique
#: key (ELI Italy p.9: codice alone repeats across dates, p.8); the form and
#: the date name the Expression; `V<n>` is a per-zip sequence and is not used.
_MEMBER = re.compile(
    r"^(?P<dir>[^/]+)/(?P<gu>\d{4}-\d{2}-\d{2})_(?P<codice>[^_/]+)_"
    r"(?P<form>VIGENZA|ORIGINALE)(?:_(?P<vig>\d{4}-\d{2}-\d{2}))?_V(?P<v>\d+)\.xml$")
_FORMS = {"VIGENZA": "vigente", "ORIGINALE": "originale"}
#: which zip's copy of one Expression is held: the zip's form is the
#: directory the acquisition spec lands it in (`akn/<M|V|O>/…`)
_ZIP_FORM_RANK = {"M": 0, "V": 1, "O": 2}

#: Parser 7's floor, gone in parser 8 (above): no version is left undiscovered
#: for its age. None, so a reader of the old name learns the rule changed.
VALIDITY_FLOOR = None

#: "Entrata in vigore del provvedimento: 17/03/1861" — the preface note the
#: origin writes on most acts; kept as `entry_into_force`.
_ENTRY_INTO_FORCE = re.compile(r"Entrata in vigore[^:]*:\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})")

#: Italy's ELI implementation (ELI_implementation_in_Italy.pdf, 2018): the
#: by-id form is the unique one, the by-type form an alias.
PROFILE = eli.Profile(
    jurisdiction="IT", authority="stato", base="http://www.normattiva.it/",
    uri_template=("http://www.normattiva.it/eli/id/{yyyy}/{mm}/{dd}/"
                  "{codiceRedazionale}/{tipoVersione}"),
    work_key=("date_publication", "id_local"))


def split_locator(locator: str) -> tuple[Path, str]:
    path, _, member = str(locator).rpartition(_LOCATOR_SEP)
    return Path(path), member


def version_key(form: str, vig: str | None) -> str:
    """The origin's identifier of the Expression, from the member name: the
    tail of its ELI alias — `ORIGINAL`, or `CONSOLIDATED/<yyyymmdd>`."""
    if form == "ORIGINALE" or not vig:
        return "ORIGINAL"
    return f"CONSOLIDATED/{vig.replace('-', '')}"


def member_dir_type(member_dir: str) -> str:
    """`LEGGE COSTITUZIONALE_19480226_3` → `LEGGE COSTITUZIONALE`: the act
    type the origin files the member under (the slice's type, pack/slicing)."""
    parts = member_dir.split("_")
    return "_".join(parts[:-2]).strip() if len(parts) >= 3 else member_dir.strip()


_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def akn_key(work_uri: str) -> str | None:
    """`/akn/it/act/legge/stato/2003-10-31/306[/!main]` → the canonical id
    `akn:it/act/legge/stato/2003-10-31/306` — the act's Akoma Ntoso work
    path, the identifier the archive's own `<ref>`s and modification
    targets use (registered by app/refs/normattiva.py); None otherwise."""
    path = str(work_uri or "").split("/!", 1)[0].strip("/")
    return "akn:" + path[len("akn/"):] if path.startswith("akn/") and len(path) > 4 else None


def modification_target(mod: dict) -> tuple[str, str | None, bool] | None:
    """What an active modification points at: `(key, applies_from, whole)`.
    The destination act by the canonical id its href uses — `urn:nir:…` on
    the older exports, an Akoma Ntoso path on the codes' recent members,
    whose `ita@YYYY-MM-DD` is the Expression the modification creates, that
    is the day it applies from (measured on the Codici, 2026-10-12: 152
    repeals typed as such, every one an AKN path with its date); and whether
    it names the whole act rather than a part (`#art5`, `/!main/~art_2`).
    None for any other href."""
    href = str(mod.get("destination") or "").strip()
    if href.startswith("urn:"):
        key, _, frag = href.partition("#")
        return key.strip(), None, not frag
    path = href.lstrip("/")
    if not path.startswith("akn/"):
        return None
    work, sep, rest = path.partition("/!")
    date = None
    head, at, expr = work.rpartition("/ita@")
    if at:
        work, date = head, (expr if _ISO_DAY.fullmatch(expr) else None)
    whole = not sep or ("~" not in rest and "#" not in rest)
    key = akn_key(work)
    return (key, date, whole) if key else None


def destination_part(mod: dict) -> str:
    """The part of the destination act a modification names, as written —
    the fragment of a URN:NIR href (`…;28#5` → `5`, `…#Allegato III`) or
    of an Akoma Ntoso one (`…/!main~art_2__para_1` → `art_2__para_1`,
    `#art5`); "" for the whole act."""
    href = str(mod.get("destination") or "").strip()
    if href.startswith("urn:"):
        return href.partition("#")[2].strip()
    _work, _sep, rest = href.partition("/!")
    for mark in ("~", "#"):
        if mark in rest:
            return rest.split(mark, 1)[1].strip()
    return ""


#: the article inside a destination part: `5`, `5bis`, `art5`, `art_2__para_1`
_PART_ARTICLE = re.compile(r"^(?:art(?:icolo)?[_ .]?)?(\d+(?:[-_ ]?[a-z]+)?)(?=$|__|[-_ ]?(?:com|para|let|num))", re.I)
#: the older exports' LABELLED fragment, "<annex>-art. N" — the annex label
#: the code's articles are held under (`#CODICE CIVILE-art. 2441`,
#: `#Allegato 1 Codice del processo amministrativo-art. 120`, `#Norme-art.
#: 227`), whitespace around the hyphen as written (`abrogazioni -art. 1`).
#: Measured on normattiva's records, 2026-11-12: c.c. 8,921 of 9,213
#: destinations, c.p.a. 575 of 655, disp. att. c.p.p. 2,680 of 3,364. The
#: same shape as a chunk label's annex (app/ask/articles.py `_ANNEX`).
#: The article is a number OR a word (München, 2026-11-12, 433 rows of 62
#: versions left in the old form on both manifests): `-art. XI` (a Roman
#: numeral), `-articolo transitorio`, `-Articolo unico`, `-art. finale`,
#: `-art. addizionale`. A word is taken only after `art.` or `articolo` as a
#: word (or `art` and a space), so an annex named `…-artigianato` is not split.
_LABELLED = re.compile(r"^(?P<annex>.*?\S)\s*-\s*(?:art(?:icolo)?\.?\s*(?=\d)|art\.|articolo\b|art\s)"
                       r"\s*(?P<article>\S.*)$", re.I)


def split_part(part: str) -> tuple[str, str]:
    """`(annex, article part)` of a destination part: the labelled form gives
    its annex, whitespace normalised (`"CODICE CIVILE-art. 2441"` →
    `("CODICE CIVILE", "2441")`); every other form — the AKN `art_145__para_1`,
    a bare URN `12` — no annex (`""`) and the part as written."""
    m = _LABELLED.match(part or "")
    if m is None:
        return "", part
    return " ".join(m["annex"].split()), m["article"].strip()


def destination_annex(mod: dict) -> str:
    """The annex a modification's destination names (`CODICE CIVILE`), ""
    where its part carries none."""
    return split_part(destination_part(mod))[0]


def destination_article(mod: dict) -> str:
    """The article a modification's destination names (`5`, `5-bis`, the
    `2441` of `CODICE CIVILE-art. 2441`), the part as written where it is
    not an article (`Allegato III`), "" for the whole act."""
    part = split_part(destination_part(mod))[1]
    m = _PART_ARTICLE.match(part)
    return m.group(1) if m else part


def _is_repeal(mod: dict) -> bool:
    return str(mod.get("type") or "").strip().lower() == "repeal"


def original_start(expression_date: str | None, entry_into_force: str | None, gu: str) -> str:
    """An ORIGINALE's start of validity (review §7, measured 2026-10-12 on
    220 originals, ten per collection): the Expression date the member
    states IS its entry into force — equal to the preface's "Entrata in
    vigore" note on 151 of the 154 members carrying one, and on the pattern
    of the vacatio (publication + 15, + 1, + 0) where the note is absent.
    The two disagreements favour the Expression date (an entry into force
    postponed after the note was written; a note dated to the wrong
    century). The one member whose Expression date PRECEDES publication (a
    typo at the origin, 1989-02-16 for 1989-03-16) takes the note, which
    agrees with the first consolidation; without a note, the publication
    date. Nothing enters into force before it is published."""
    if expression_date and expression_date >= gu:
        return expression_date
    if entry_into_force and entry_into_force >= gu:
        return entry_into_force
    return gu


def _entry_into_force(notes: list[str]) -> str | None:
    for note in notes:
        m = _ENTRY_INTO_FORCE.search(note)
        if m:
            d, mo, y = m.groups()
            return f"{y}-{int(mo):02d}-{int(d):02d}"
    return None


# Open zips, by physical identity. A fetch in native-id order (date order)
# walks acts across every collection, so a one-slot cache would reopen a
# 1.7 GB central directory per document; there are ~23 zips in all.
_zip_lock = threading.Lock()
_zip_cache: dict[tuple, zipfile.ZipFile] = {}


def _read_member(path: Path, member: str) -> bytes:
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _zip_lock:
        zf = _zip_cache.get(key)
        if zf is None:
            for old_key in [k for k in _zip_cache if k[0] == key[0]]:
                _zip_cache.pop(old_key).close()      # the same path, rebuilt
            zf = _zip_cache[key] = zipfile.ZipFile(path)
        return zf.read(member)


def _member_mtime(info: zipfile.ZipInfo) -> int:
    return calendar.timegm(tuple(info.date_time) + (0, 0, 0))


def _zip_rank(zpath: Path) -> int:
    return _ZIP_FORM_RANK.get(zpath.parent.name, len(_ZIP_FORM_RANK))


#: The origin's inconsistencies this plugin's parse reports (06 §6.1,
#: amended 2026-10-25; app/store/issues.py), from the multivigenza review.
ISSUES = {
    "expression-before-publication": "an ORIGINALE's FRBRExpression date precedes its Gazzetta "
                                     "publication (a typo at the origin); validity starts at the "
                                     "entry-into-force note or the publication date",
    "frbr-expression-stale": "a consolidated version's FRBRExpression date is not the version date "
                             "its member name and ELI alias carry; the name is read",
}


class NormattivaSource:
    #: THE LEGAL TEMPLATE'S REFRESH (operator, 2026-12-22): its source is
    #: asked weekly once the collection is made; a peer's `[fetch] refresh`
    #: wins (app/acquire/fetch_settings.py `refresh_of`)
    REFRESH = "weekly"
    #: its figures are described with the legal collections' prompt (eli.py)
    describe_prompt = eli.DESCRIBE_PROMPT
    source_id = "normattiva"
    #: NO publication-year fields: the historical reader (app/ask/reading.py)
    #: never reads an act (operator, 2026-11-18: "Only Gutenberg, normattiva
    #: language is too recent")
    publication_year_fields: tuple[str, ...] = ()
    ISSUES = ISSUES
    LOCATOR_SEP = _LOCATOR_SEP
    ELI_PROFILE = PROFILE
    VALIDITY_FLOOR = VALIDITY_FLOOR
    #: 09 §9.3's `profile`, copied into the Codex at `create`: the ELI
    #: implementation (eli-legal-plugins.md §5.3) and the validity axis of
    #: one record per Expression (app/engines/validity.py; review §4.2)
    default_profile = {
        "eli": {"jurisdiction": PROFILE.jurisdiction, "authority": PROFILE.authority,
                "uri_template": PROFILE.uri_template, "work_key": list(PROFILE.work_key)},
        "validity": {"kind": "versions-per-work", "from": "extra.vigenza_from",
                     "work": "extra.eli_work"},
    }
    license_class = LicenseClass.YELLOW    # CC BY 4.0, and an NC window before it (TERMS.txt)
    corpus_provider = ("Normattiva — Presidenza del Consiglio dei Ministri and "
                       "Istituto Poligrafico e Zecca dello Stato")
    corpus_license = "CC-BY-4.0"
    corpus_attribution = ("Normattiva (www.normattiva.it), CC BY 4.0 — testo non "
                          "ufficiale: fa fede la Gazzetta Ufficiale")
    privacy_class = PrivacyClass.PUBLIC
    chunking_profile = "akn_article"
    # The origin revises a published version in place when it corrects it.
    mutability = Mutability.MUTABLE
    #: app/engines/backend.py: a record is a member of an AKN zip, read from its directory
    backend = (OriginForm("the AKN zips", Template.MEMBER),)
    protocol_version = PROTOCOL_VERSION
    #: 1 since 2026-09-14. 2 the same evening: `keys` empty — 1 wrote
    #: unregistered `eli:`/`urn:` ids, which 05 §5.2 forbids. 3 on
    #: 2026-10-12: one record per Expression (the id, `vigenza_from`,
    #: `version_key`, `member_dir`, the repeal state, `entry_into_force`),
    #: and `in_force` where 2 wrote `eli_in_force` (09 §9.5's key). Free: no
    #: collection was ever created from 1 or 2.
    #: 4 the same day: `keys` carry the act's URN:NIR and ELI, registered
    #: by app/refs/normattiva.py (05 §5.2); free for the same reason. 5 the
    #: same evening: an ORIGINALE's `vigenza_from` is its Expression date
    #: (`original_start`, measured); free for the same reason. 6 the same
    #: evening: `keys` gain the act's Akoma Ntoso work path (`akn:`), the id
    #: the archive's cross-references and modification targets use,
    #: registered by app/refs/normattiva.py; free. 7 on 2026-10-13: the id's
    #: layout (eli.py) — the first discovery of the whole archive collided
    #: three times on 2010-12-16 under nine decimal digits of hash; the
    #: collection is re-created, nothing was built. 8 on 2026-10-13: the floor
    #: is gone (operator: "I want everything") — every version since 1861 is
    #: discovered, 23,610 more than parser 7 (341,959 against 318,349,
    #: measured on the node from the zips' directories). Records parser 7
    #: wrote are unchanged; a parser-8 collection is created and carried from
    #: the parser-7 one by `dev carry --rebuilt` and `--reconcile` (A1c, RULE 1).
    #: 9 on 2026-11-14: an article INSERTED by an amending act, whose whole text
    #: Normattiva writes inside <heading> between "((…))" (389 distinct articles
    #: across the 23 zips, München's scan), is labelled by its number and
    #: rubric only; its text stays once, in the body (rendition.label_line).
    #: Parser 8 put it in the label too, and the layer's header repeated it in
    #: every piece. Parser 8 is kept for a collection whose Codex names it
    #: (`at_parser_version`); a build from parser-8 lines parses again only the
    #: lines this parser writes otherwise (`line_moved_since`, RULE 1).
    #: 10 on 2026-11-15: an article whose `<heading>` is the export's literal
    #: "null" (3,083 articles in 2,022 records, München) has no heading: parser
    #: 9 wrote "Art. 1. — null" in its label and in every piece's header
    #: (rendition.heading_of). Parser 9 kept for a Codex naming it.
    PARSER_VERSION = 10
    #: 06 §6.2: the origin keeps its history — Normattiva serves every act in each version that was in force (multivigente) —
    #: so a superseded part version stays checkable and is kept (02 §2.3).
    origin_versions = "history"
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE          # an act withdrawn from the database
    native_id_order = "numeric"            # eli.expression_native_id: start of validity first
    #: 05 §5.7 (legal-chunking-retrieval.md §4 R2, operator's default A,
    #: 2026-11-12): FILTERS a reader asks for, never a weight (invariant 4),
    #: on the record's own fields. Status: `in_force` — `false` on the
    #: origin's word (a repeal state, the repealed-acts zip), absent where it
    #: says nothing; "not yet in force" is a date, answered by `--as-of`
    #: (app/engines/validity.py). Act type: `doc_type`, the preface's (DECRETO,
    #: LEGGE, REGIO DECRETO …), on every record where `eli_type_document`
    #: is not. Collection: the origin's zip (codici, regi-decreti …). Year:
    #: `date`, the act's own.
    default_facets = [
        {"field": "date", "kind": "range", "separator": None, "authority": None},
        {"field": "extra.collection", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.doc_type", "kind": "flat", "separator": None, "authority": None},
        {"field": "extra.in_force", "kind": "flat", "separator": None, "authority": None},
    ]

    def discover(self, state: DiscoverState):
        """Every zip is enumerated in full each scan — a central directory
        is cheap to read, and the choice between two copies of one Expression
        needs every member at once. Refs
        come out in native-id order, which is validity order."""
        root = state.corpus_root
        if not root.is_dir():
            return
        guard = eli.CollisionGuard()
        held: dict[int, tuple] = {}            # nid -> (rank, zpath, member, mtime, size)
        from .. import walk
        for zpath in walk.files(root, "*.zip"):        # through links (walk.py)
            try:
                with zipfile.ZipFile(zpath) as zf:
                    infos = zf.infolist()
            except (zipfile.BadZipFile, OSError) as e:
                yield DocRef(source_id=self.source_id, native_id=zpath.name,
                             locator=str(zpath), scope="container",
                             error=f"unreadable zip {zpath.name}: "
                                   f"{type(e).__name__}: {e}"[:200])
                continue
            zrank = _zip_rank(zpath)
            for info in infos:
                if info.is_dir():
                    continue
                m = _MEMBER.match(info.filename)
                if m is None:
                    if info.filename.lower().endswith(".xml"):
                        yield DocRef(source_id=self.source_id, native_id=info.filename,
                                     locator=f"{zpath}{_LOCATOR_SEP}{info.filename}",
                                     scope="container",
                                     error=(f"{zpath.name}: member name not in the "
                                            f"origin's pattern: {info.filename}")[:200])
                    continue
                gu, codice, form, vig = m["gu"], m["codice"], m["form"], m["vig"]
                valid_from = vig or gu
                expr = version_key(form, vig)
                nid = eli.expression_native_id(valid_from, (gu, codice), expr)
                other = guard.check(nid, (gu, codice, expr))
                if other is not None:
                    # eli-legal-plugins.md §5.2: fail loudly, never trust
                    # the arithmetic. The first holder keeps the id.
                    yield DocRef(source_id=self.source_id, native_id=str(nid),
                                 locator=f"{zpath}{_LOCATOR_SEP}{info.filename}",
                                 scope="container",
                                 error=(f"native id {nid} collides: {other[0]} "
                                        f"{other[1]} {other[2]} and {gu} {codice} {expr}"))
                    continue
                rank = (zrank, str(zpath), info.filename)
                cand = (rank, str(zpath), info.filename, _member_mtime(info), info.file_size)
                prior = held.get(nid)
                if prior is None or rank < prior[0]:
                    held[nid] = cand
        for nid in sorted(held):
            _rank, zpath, member, mtime, size = held[nid]
            yield DocRef(source_id=self.source_id, native_id=str(nid),
                         locator=f"{zpath}{_LOCATOR_SEP}{member}",
                         mtime=mtime, size=size)

    def fetch(self, ref: DocRef) -> RawDoc:
        zpath, member = split_locator(ref.locator)
        try:
            data = _read_member(zpath, member)
        except KeyError as e:
            raise UnindexableDocument(f"{member}: not in {zpath.name}") from e
        except (zipfile.BadZipFile, OSError) as e:
            raise UnindexableDocument(f"{zpath.name}: {type(e).__name__}: {e}") from e
        digest = hashlib.blake2b(data, digest_size=16).hexdigest()
        return RawDoc(ref=ref, raw_hash=digest, data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        zpath, member = split_locator(raw.ref.locator)
        m = _MEMBER.match(member)
        if m is None:
            raise UnindexableDocument(f"member name not in the origin's pattern: {member}")
        try:
            xml, stored = akn.decode_member(raw.data)
            act = akn.parse(xml)
        except akn.AknError as e:
            raise UnindexableDocument(f"{member}: {e}") from e

        gu, codice, form, vig = m["gu"], m["codice"], m["form"], m["vig"]
        by_id = f"id/{gu[:4]}/{gu[5:7]}/{gu[8:]}/{codice}"
        aliases = act.frbr.get("work", {}).get("aliases", {})
        returned = aliases.get("eli", "")
        version, version_date = eli.version_of(returned)
        spans = {p: v for p, v in (act.rdfa.get("work", {}).get("spans") or [])}
        type_resource = spans.get("eli:type_document", "")
        urn = aliases.get("urn:nir", "")
        denomination = rendition.denomination(act)

        # the repeal state: every article that has text is a repeal statement,
        # and no annex has text — the origin's last word on a repealed act
        with_text = [a for a in act.articles if any(b.text.strip() for b in a.blocks)]
        repealed_in_full = bool(with_text) and all(rendition.is_repealed(a) for a in with_text) \
            and not any(b.text.strip() for t in act.attachments for b in t.blocks)
        repealed_by = ""
        if repealed_in_full:
            first = next(b.text for b in with_text[0].blocks if b.text.strip())
            repealed_by = rendition.plain(first).strip()
        in_force = False if (repealed_in_full or "abrogati" in zpath.name) else None
        entry_into_force = _entry_into_force(act.preface_notes)
        expression_date = act.frbr.get("expression", {}).get("date") or None
        # the origin's inconsistencies (06 §6.1, amended 2026-10-25), each
        # one the parser already worked around in silence (review §1, §7)
        found = []
        if form == "ORIGINALE" and expression_date and expression_date < gu:
            found.append(Issue("expression-before-publication",
                               f"FRBRExpression date {expression_date} precedes the publication "
                               f"{gu}; validity starts at {original_start(expression_date, entry_into_force, gu)}"))
        if form == "VIGENZA" and vig and expression_date and expression_date != vig:
            found.append(Issue("frbr-expression-stale",
                               f"FRBRExpression date {expression_date}, the member name's version "
                               f"date {vig}; the version is read from the name"))

        extra = {
            # ELI rule 5: the fixed keys (eli.EXTRA_KEYS)
            "eli_jurisdiction": PROFILE.jurisdiction,
            "eli_work": PROFILE.absolute("eli/" + by_id),
            "eli_expression": PROFILE.absolute(returned) if returned else None,
            "eli_type_document": type_resource.rsplit("#", 1)[-1] if type_resource else None,
            "eli_number": act.doc_number,
            "eli_date_document": act.doc_date,
            "eli_date_publication": act.publication.get("date") or gu,
            "eli_version": version,
            "eli_version_date": version_date,
            "eli_id_local": spans.get("eli:id_local") or codice,
            "eli_title": (spans.get("eli:title") or "").strip(),
            "eli_uri_schema": spans.get("eli:uri_schema"),
            "eli_cites": act.cites,
            # 09 §9.5's force status, on the origin's word only
            eli.IN_FORCE: in_force,
            # the Expression this record is (review §3.1), from the member name
            "version_key": version_key(form, vig),
            "vigenza_from": vig or original_start(expression_date, entry_into_force, gu),
            "form": _FORMS[form],
            "vigenza": vig,
            "member_version": int(m["v"]),
            "member_dir": m["dir"],
            "collection": zpath.stem,
            "repealed_in_full": repealed_in_full,
            "repealed_by_text": repealed_by,
            "entry_into_force": entry_into_force,
            # Normattiva's
            "codice_redazionale": codice,
            "urn_nir": urn,
            "denomination": denomination,
            "doc_type": act.doc_type,
            "doc_date_text": act.doc_date_text,
            "doc_title": act.doc_title,
            "publication": act.publication,
            "member_encoding": stored if stored != "xml" else None,
            "act_name": act.act_name,
            "frbr": act.frbr,
            "rdfa": act.rdfa,
            "lifecycle": act.lifecycle,
            "workflow": act.workflow,
            "references": act.references,
            "active_modifications": act.active_modifications,
            "passive_modifications": act.passive_modifications,
            "preface_notes": act.preface_notes,
            "preamble": act.preamble,
            "conclusions": act.conclusions,
            "article_notes": [{"article": a.eid or a.num, "notes": a.notes}
                              for a in act.articles if a.notes],
            "repealed_articles": [{"article": a.eid or a.num,
                                   "text": "\n".join(b.text for b in a.blocks if b.text)}
                                  for a in act.articles if rendition.is_repealed(a)],
            "attachments": [{"name": t.name, "frbr_this": t.frbr_this,
                             "has_text": bool(t.blocks),
                             **({"notes": t.notes} if t.notes else {})}
                            for t in act.attachments],
            "meta_other": act.meta_other,
        }
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=" — ".join(x for x in (denomination, act.doc_title) if x),
            creators=[],
            language="it",
            date=act.doc_date or None,           # the act's own date (date_document)
            subjects=[],
            # 05 §5.2: only ids a reference source registers — `urn`, `eli`
            # and `akn` are, since app/refs/normattiva.py (parsers 4, 6): the
            # act's URN:NIR verbatim (its scheme is the namespace) as the
            # resolver emits it, the unique ELI by-id form (eli rule 1), and
            # the Akoma Ntoso work path its cross-references and modification
            # targets use; sorted by bytes (09 §9.5)
            keys=sorted({k for k in (urn, PROFILE.key(by_id),
                                     akn_key(act.frbr.get("work", {}).get("uri")
                                             or act.frbr.get("work", {}).get("this", ""))) if k}),
            extra={k: v for k, v in extra.items() if v not in (None, "", [], {})},
            sections=rendition.sections(act, self.PARSER_VERSION),
            raw_hash=raw.raw_hash,
            issues=found,
        )

    def relations(self, doc: CanonicalDoc):
        """06 §6.1's typed edges, named after ELI properties
        (eli-legal-plugins.md §5.4, 09 §9.14): what THIS version's own
        metadata states. `eli:repeals` for each act an active modification typed `repeal`
        strikes as a whole, `eli:amends` for each act its other
        modifications touch (a repeal of a part amends the act), by the id
        the modification uses (`modification_target`); `eli:cites` for each
        act its references point at, by its AKN work path. `to` is a
        canonical id left unresolved (05 §5.5): `urn:nir:…`, `akn:it/act/…`;
        the article a statement names is in the record's
        `active_modifications` and `eli_cites`, the edge is between acts.
        One edge per (type, act)."""
        x = doc.extra or {}
        seen: set[tuple[str, str]] = set()
        for mod in x.get("active_modifications") or []:
            target = modification_target(mod)
            if target is None:
                continue
            key, _, whole = target
            kind = "eli:repeals" if whole and _is_repeal(mod) else "eli:amends"
            if (kind, key) in seen:
                continue
            seen.add((kind, key))
            yield Edge(to=key, type=kind)
        for href in x.get("eli_cites") or []:
            path = str(href).split("#", 1)[0].split("/!", 1)[0].strip("/")
            if not path.startswith("akn/"):
                continue
            target = "akn:" + path[len("akn/"):]
            if ("eli:cites", target) in seen:
                continue
            seen.add(("eli:cites", target))
            yield Edge(to=target, type="eli:cites")

    def amendments(self, doc: CanonicalDoc):
        """app/engines/validity.py's amending-actions hook (piece 3, operator
        2026-11-08): what THIS version's active modifications change — the
        destination act by the id its href uses, the article it names
        (`destination_article`) and the annex it is held under where the
        destination is labelled (`destination_annex`), the day the
        destination's `ita@` date names
        or else this version's own start, and the kind as the origin types it
        (`substitution`, `repeal`, `insertion`, …). The passive side is not
        read: the origin writes it as notes inserted with no source act."""
        from app.engines import validity as validity_mod
        x = doc.extra or {}
        start = str(x.get("vigenza_from") or "") or None
        for mod in x.get("active_modifications") or []:
            target = modification_target(mod)
            if target is None:
                continue
            key, date, whole = target
            yield validity_mod.Amendment(target=key, kind=str(mod.get("type") or "modification").strip().lower(),
                                         article="" if whole else destination_article(mod), day=date or start,
                                         annex="" if whole else destination_annex(mod))

    def closures(self, doc: CanonicalDoc):
        """app/engines/validity.py's hook (06 §6.1; review §3.2, case 2): the acts
        THIS version states it repeals in full — an active modification
        typed `repeal` whose destination is a whole act — each from the day
        its href states (the `ita@` Expression date of the destination the
        repeal creates) or, where the href carries none, from this version's
        own start of validity. A modification typed otherwise, or aimed at a
        part, closes nothing however its text reads: under-closing is
        labelled (case 3), over-closing would mis-date an act silently."""
        x = doc.extra or {}
        start = str(x.get("vigenza_from") or "")
        seen: set[str] = set()
        for mod in x.get("active_modifications") or []:
            target = modification_target(mod)
            if target is None or not target[2] or not _is_repeal(mod):
                continue
            key, date, _ = target
            day = date or start
            if not day or key in seen:
                continue
            seen.add(key)
            yield key, day

    def line_moved_since(self, line: dict, version: int) -> bool:
        """Would THIS parser write a record line that parser `version` wrote
        differently? (`records build --records-from`, RULE 1: only the lines
        this says moved are parsed again, the rest are taken byte for byte.)
        From 9: an article line ending " — null" (parser 10, the export's null
        heading). From 8: that, or an article whose heading is its body
        (rendition.heading_is_body); the line's labels are plain — the "(("
        marker is gone — so that rule errs toward parsing again: a section
        whose label ends with its body's first line (the article line) where
        that line is longer than HEADING_BODY_CHARS or is the whole body."""
        if int(version) >= self.PARSER_VERSION:
            return False
        if int(version) not in (8, 9):
            return True                 # not a version this rule knows: parse it
        if self._null_heading_in(line):
            return True
        if int(version) == 9:
            return False
        for label, body in line.get("sections") or []:
            lines = str(body or "").split("\n")
            first = lines[0].strip()
            if not first or not str(label or "").rstrip().endswith(first):
                continue
            if len(first) > rendition.HEADING_BODY_CHARS or not any(x.strip() for x in lines[1:]):
                return True
        return False

    @staticmethod
    def _null_heading_in(line: dict) -> bool:
        """A section of the line whose article line ends with the export's
        literal null heading ("Art. 1. — null"), in its label or its body."""
        tail = f" — {rendition.NULL_HEADING}"
        for label, body in line.get("sections") or []:
            first = str(body or "").split("\n", 1)[0].rstrip()
            if str(label or "").rstrip().endswith(tail) or first.endswith(tail):
                return True
        return False

    def at_parser_version(self, version: int) -> "NormattivaSource | None":
        """This plugin parsing at `version`, for a collection whose Codex names
        it (`collections.plugin_at`): 10 is this one, 9 the parser before the
        null headings (`NormattivaSourceV9`), 8 the one before the
        inserted-article labels (`NormattivaSourceV8`); None for any other.""" 
        if int(version) == int(self.PARSER_VERSION):
            return self
        return {9: _V9, 8: _V8}.get(int(version))


class NormattivaSourceV9(NormattivaSource):
    """PARSER 9, KEPT for a collection whose Codex names it: an article whose
    heading is the export's "null" keeps it in its label and body line."""
    PARSER_VERSION = 9


_V9 = NormattivaSourceV9()


class NormattivaSourceV8(NormattivaSource):
    """PARSER 8, KEPT for the collections whose Codex names it (invariant 3:
    the same parser id and version give the same records): an inserted
    article's heading stays in its label whole. Removed once no Codex on a
    node names 8."""
    PARSER_VERSION = 8


_V8 = NormattivaSourceV8()
