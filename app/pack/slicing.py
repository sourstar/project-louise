"""Slicing — pack-format.md §2: how a corpus is split into SLICES (the
human-facing part a peer can take alone: a language, a period) and, inside
a slice, SHARDS (the transfer/lease unit, records in id order, closed once
published).

A slice key must be known from the record alone (never from a vector) —
or from the record and a map its Codex pins (2026-10-24, wikidata's
families) — stable for the life of the record, and meaningful to a person.
The scheme is declared per plugin here and recorded in the manifest, so the
split is a fact of the collection rather than a convention.
"""
import dataclasses
import re
from dataclasses import dataclass
from typing import Callable

from ..plugins.base import CanonicalDoc


@dataclass(frozen=True)
class SliceScheme:
    keys: tuple[str, ...]
    records_per_shard: int
    describe: dict                      # what goes in the manifest's `slicing`
    slice_of: Callable[[CanonicalDoc, int], str]
    #: the slice of a manifest row without parsing it (`slice_hint`), where
    #: the locator or the manifest says enough; None = parse
    hint_of: Callable[..., "str | None"] | None = None


_YEAR = re.compile(r"(\d{4})")


def _year_of(doc: CanonicalDoc) -> int | None:
    for candidate in (doc.date, (doc.extra or {}).get("date")):
        if candidate:
            m = _YEAR.search(str(candidate))
            if m:
                return int(m.group(1))
    return None


def pubmed_slice(doc: CanonicalDoc, native_id: int) -> str:
    """Publication year: 5-year bins before 2000, one year after, one bin
    for everything before 1950 (sparse) and one for records with no date."""
    year = _year_of(doc)
    if year is None:
        return "year=unknown"
    if year < 1950:
        return "year=pre1950"
    if year < 2000:
        lo = year - (year - 1950) % 5
        return f"year={lo}-{lo + 4}"
    return f"year={year}"


_PAGE_BIN = 1_000_000


def _pages_bin(page_id: int) -> str:
    k = page_id // _PAGE_BIN
    return f"pages={k}M"


def wikipedia_slice(doc: CanonicalDoc, native_id: int) -> str:
    """Language and a page-id range: page ids are stable and monotonic in
    creation time, the honest proxy for "created before ~2010" (creation
    dates are not in the dumps). The native id carries the language and
    the page id (wikipedia parser 4); the bin is over the page id."""
    from ..plugins.wikipedia.source import decode_native_id
    try:
        lang, page, _ = decode_native_id(int(native_id))
    except (KeyError, ValueError):
        return f"lang={doc.language or 'und'}/pages=unknown"
    return f"lang={lang}/{_pages_bin(page)}"


def embedded_slice(doc: CanonicalDoc, native_id: int) -> str:
    """The pre-embedded Wikipedia: native ids encode (language ordinal,
    article id); the article id is the page id."""
    from ..plugins.embedded.source import decode_native_id
    try:
        lang, article = decode_native_id(int(native_id))
    except (KeyError, ValueError):
        return f"lang={doc.language or 'und'}/pages=unknown"
    return f"lang={lang}/{_pages_bin(article)}"


def gutenberg_slice(doc: CanonicalDoc, native_id: int) -> str:
    return f"lang={doc.language or 'und'}"


def wikisource_slice(doc: CanonicalDoc, native_id: int) -> str:
    """The wiki's language, then the record's kind: a language's works and
    its authors are slices a node holds or not (docs/notes/
    wikisource-design.md §3). The native id carries the language."""
    from ..plugins.wikisource.source import decode_native_id
    try:
        lang, _page = decode_native_id(int(native_id))
    except (IndexError, ValueError):
        lang = doc.language or "und"
    kind = (doc.extra or {}).get("kind") or "work"
    return f"lang={lang}/kind={'authors' if kind == 'author' else 'works'}"


#: the Wikidata id range a part holds: 10⁷ ids (docs/notes/wikidata-build-plan.md
#: §2 "Slicing and parts"); every property in one range of its own
_WD_RANGE = 10_000_000
_WD_PROPERTY_RANGE = 100


def wikidata_slice(doc: CanonicalDoc, native_id: int) -> str:
    """`range=<native_id // 10⁷>` for an item, `range=100` for a property
    (ids.PROPERTY_BASE and above): a pure function of the native id, so
    `slice_hint` answers it without the record."""
    from ..plugins.wikidata.ids import PROPERTY_BASE
    if int(native_id) >= PROPERTY_BASE:
        return f"range={_WD_PROPERTY_RANGE}"
    return f"range={int(native_id) // _WD_RANGE}"


def single_slice(doc: CanonicalDoc, native_id: int) -> str:
    return "all"


# ---- wikidata by family (pack-format.md §2, amended 2026-10-24) ---------------------------------
#
# A collection created on or after 2026-10-24 is sliced `family=<f>/range=<n>`
# by a family MAP pinned at its creation (app/plugins/wikidata/families.py):
# its sha256 in the Codex's slicing block, its bytes the SHARD member
# `slicing/<sha256 hex>.json`. The family is the one key here that a record
# alone does not give — it needs the map — so it is read through a CONTEXT
# the build takes once from the collection (`context_for`); a Codex sliced by
# id range alone (the wikidata of 2026-10-20) keeps `wikidata_slice`.

FAMILY_RULE = "wikidata-families"


def family_block(map_sha: str, records_per_shard: int = 20_000) -> dict:
    """The Codex's slicing block for wikidata by family (09 §9.3), its parts
    cut by content (`content_parts`)."""
    from ..plugins.wikidata import families
    return {"keys": ["family", "range"],
            "family": {"field": "extra.claims", "rule": FAMILY_RULE, "map": map_sha},
            "range": {"field": "id", "bin": families.RANGE},
            "parts": content_parts(records_per_shard),
            "unknown": "family=unknown", "shard_records": records_per_shard, "order": "numeric"}


# ---- parts cut by content (02 §2.2, amended 2026-10-24) ----------------------------------------
#
# Operator, 2026-10-24: a daughter must reuse every vector and record of its
# mother and be "functionally equivalent to a new collection created from
# scratch". So the part layout is a PURE FUNCTION of each slice's records:
# within a slice, in order, a record ENDS its part when the part holds at
# least `min` records and the fingerprint of the record's uid hits the
# pattern (`fingerprint % (shard_records - min) == 0`), or when it holds
# `max`. Content-defined chunking — LBFS (Muthitacharoen et al., 2001),
# FastCDC's min/max bounds (Xia et al., 2016), as rsync, restic, borg and
# IPFS cut files — with the record as the unit, so the fingerprint is the
# record's own and needs no rolling window. Keyed on the uid, not the text:
# an edited record moves no boundary. Expected part: `shard_records`
# records; a change re-issues its own part and, at worst, the parts up to
# the next natural boundary.
#
# THE STANDARD ALTERNATIVE in full: a Merkle search tree / prolly tree (the
# same idea applied recursively, as Dolt and Noms index their tables) —
# pays when parts themselves must be addressed by key ranges across
# versions; parts listed in a snapshot do not need it.

PARTS_RULE = "content"


def content_parts(records_per_shard: int) -> dict:
    """`{rule: "content", min, max}`: at least half, at most twice the
    expected part — about 5 % of parts end at `max`."""
    return {"rule": PARTS_RULE, "min": records_per_shard // 2, "max": records_per_shard * 2}


def parts_rule_of(block: dict | None) -> tuple[int, int, int] | None:
    """`(min, max, shard_records)` when the slicing cuts parts by content,
    else None (parts cut by count, closed parts kept where they ended)."""
    parts = (block or {}).get("parts") if isinstance(block, dict) else None
    if not isinstance(parts, dict) or parts.get("rule") != PARTS_RULE:
        return None
    return int(parts["min"]), int(parts["max"]), int(block["shard_records"])


def fingerprint(uid: str) -> int:
    """The first 8 bytes of SHA-256 over the uid's UTF-8, big-endian."""
    import hashlib
    return int.from_bytes(hashlib.sha256(uid.encode("utf-8")).digest()[:8], "big")


def ends_part(uid: str, count: int, rule: tuple[int, int, int]) -> bool:
    """Whether the record that brings its part to `count` records ends it."""
    lo, hi, avg = rule
    return count >= hi or (count >= lo and fingerprint(uid) % (avg - lo) == 0)


def family_map_of(block: dict | None) -> str | None:
    """The sha256 of the family map a slicing block names, or None."""
    fam = (block or {}).get("family") if isinstance(block, dict) else None
    if isinstance(fam, dict) and fam.get("rule") == FAMILY_RULE and isinstance(fam.get("map"), str):
        return fam["map"]
    return None


def map_member(map_sha: str) -> str:
    """`slicing/<sha256 hex>.json` — the SHARD member that carries the map
    (09 §9.4, amended 2026-10-24), named by its hash."""
    algo, _, hexd = str(map_sha).partition(":")
    if algo != "sha256" or len(hexd) != 64 or any(c not in "0123456789abcdef" for c in hexd):
        raise ValueError(f"a family map is named by its sha256, not {map_sha!r}")
    return f"slicing/{hexd}.json"


@dataclass(frozen=True)
class FamilyContext:
    """What the family key needs beyond the record: the pinned map, the
    dump the collection reads, and the classes newer than the map walked
    over that dump's links."""
    fmap: object
    dump: object
    walked: dict


class ContextUnavailable(RuntimeError):
    """The collection's slicing needs something this node does not have yet."""


def context_for(collection, *, log=print, stop=None) -> FamilyContext | None:
    """The context a collection's slicing needs, or None (every scheme but
    wikidata by family). For wikidata by family: the map the Codex names,
    read from the SHARD member and checked against its sha256, and the
    pack's family codes under it — computed here when missing (a pass over
    the pack's lines, resumable; done at the pack's own upgrade when the
    collection was created on this dump)."""
    if getattr(collection, "plugin", None) != "wikidata":
        return None
    from pathlib import Path
    from ..hold import codex as cx
    shard = Path(collection.manifest_path).parent.parent / "shard"
    try:
        codex = cx.loads((shard / "codex.json").read_bytes())
    except OSError:
        return None                       # no Codex: the plugin's own scheme
    sha = family_map_of(codex.slicing)
    if sha is None:
        return None
    import hashlib
    from ..plugins.wikidata import families, pack, source as wd
    member = shard / map_member(sha)
    try:
        raw = member.read_bytes()
    except OSError as e:
        raise ContextUnavailable(f"{collection.name}: the Codex slices by the family map {sha} and the SHARD "
                                 f"holds no {map_member(sha)} ({e})") from None
    if "sha256:" + hashlib.sha256(raw).hexdigest() != sha:
        raise ContextUnavailable(f"{collection.name}: {map_member(sha)} does not hash to the {sha} the Codex names")
    fmap = families.load_map(raw)
    dumps = wd.find_dumps(collection.corpus_dir, getattr(collection, "snapshot", None))
    if not dumps:
        raise ContextUnavailable(f"{collection.name}: no wikidata dump under {collection.corpus_dir}")
    dump = dumps[0]
    from app.store import derived
    try:
        done = pack.ensure_codes(dump, raw, log=log, stop=(stop.is_set if stop is not None else None))
    except (derived.Busy, pack.NotYet) as e:
        # the pack's other writer, or a part of the pack its own pass has not
        # written yet (a pack pass stopped before its class tree): this waits
        # for the next scan, a deferral and never an error
        raise ContextUnavailable(f"{collection.name}: {e}") from None
    if not done:
        raise ContextUnavailable(f"{collection.name}: the family codes of {dump.name} under {sha[:23]}… "
                                 f"stopped before the end; the next build resumes them")
    import sqlite3

    from app.format.chunking import PlatformMissing
    try:
        con = sqlite3.connect(pack.labels_uri(dump) + "?mode=ro", uri=True)   # the label table where this node keeps it
    except PlatformMissing as e:
        raise ContextUnavailable(f"{collection.name}: {e}") from None
    try:
        rows = con.execute("SELECT id, parent FROM subclass WHERE id > ?", (fmap.max_item,)).fetchall()
    finally:
        con.close()
    return FamilyContext(fmap, dump, families.walk((r[0] for r in rows), (r[1] for r in rows), fmap))


#: ONE VECTOR TABLE PER VALUE OF A SEARCH KEY (operator, 2026-11-01;
#: docs/notes/vector-tables-split.md §2): plugin → the slice key a search
#: narrows by, whose every value gets a vector table of its own
#: (app/store/vector_parts.py). A plugin not listed keeps one table.
TABLE_KEYS: dict[str, str] = {}


def table_key_for(collection) -> str | None:
    """The table key the collection's plugin declares for it. Wikidata's
    `family` only where its Codex slices by a family map: without one its
    slices have no family to route by."""
    key = TABLE_KEYS.get(getattr(collection, "plugin", None) or "")
    if key == "family" and router_context(collection) is None:
        return None
    return key


_router_contexts: dict[str, tuple[int, "FamilyContext | None"]] = {}


def router_context(collection) -> "FamilyContext | None":
    """What `slice_hint` needs to name a document's slice for ROUTING its
    vectors: for wikidata by family, the map the Codex pins and the dump —
    read, never computed (no codes pass, no walk: `walked` is empty, which
    `slice_hint` does not use). None for every other scheme, or while the
    node lacks the map or the dump. Cached on the Codex file's identity
    (its path and mtime), never on a name."""
    if getattr(collection, "plugin", None) != "wikidata":
        return None
    from pathlib import Path
    codex_path = Path(collection.manifest_path).parent.parent / "shard" / "codex.json"
    try:
        mtime = codex_path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _router_contexts.get(str(codex_path))
    if hit is not None and hit[0] == mtime:
        return hit[1]
    ctx = None
    try:
        from ..hold import codex as cx
        from ..plugins.wikidata import families, source as wd
        codex = cx.loads(codex_path.read_bytes())
        sha = family_map_of(codex.slicing)
        if sha is not None:
            fmap = families.load_map((codex_path.parent / map_member(sha)).read_bytes())
            dumps = wd.find_dumps(collection.corpus_dir, getattr(collection, "snapshot", None))
            if dumps:
                ctx = FamilyContext(fmap, dumps[0], {})
    except (OSError, ValueError):
        ctx = None
    _router_contexts[str(codex_path)] = (mtime, ctx)
    return ctx


def describe_for(collection, scheme: "SliceScheme") -> dict:
    """What a pack manifest says of the slicing: the Codex's own family
    block where it names a map, the scheme's description otherwise."""
    from pathlib import Path
    try:
        from ..hold import codex as cx
        codex = cx.loads((Path(collection.manifest_path).parent.parent / "shard" / "codex.json").read_bytes())
    except (OSError, ValueError, AttributeError):
        return dict(scheme.describe)
    if family_map_of(codex.slicing) is None:
        return dict(scheme.describe)
    return {k: v for k, v in codex.slicing.items() if k in ("keys", "family", "range")}


def slice_of(scheme: "SliceScheme", doc: CanonicalDoc, native_id: int, context: FamilyContext | None = None) -> str:
    """The slice of a parsed record: by the context's map where there is one."""
    if isinstance(context, FamilyContext):
        from ..plugins.wikidata import families
        x = doc.extra or {}
        return families.slice_name(families.family_code(x, context.fmap, context.walked), str(x.get("id") or ""),
                                   context.fmap.families)
    return scheme.slice_of(doc, native_id)


_SLICE_TOKEN = re.compile(r"[^A-Za-z0-9_\-]+")


def _normattiva_type(member_dir: str) -> str:
    """`LEGGE COSTITUZIONALE_19480226_3` → `LEGGE_COSTITUZIONALE`: the act
    type the origin files the member under, as a safe slice segment."""
    from ..plugins.normattiva.source import member_dir_type
    tok = _SLICE_TOKEN.sub("_", member_dir_type(member_dir)).strip("_")
    return tok or "unknown"


def normattiva_slice(doc: CanonicalDoc, native_id: int) -> str:
    """normattiva-multivigenza-review.md §3.7: the act type the origin files
    the member under, and the year the version came into force — the id's
    high digits (02 §2.2's monotonic prefix), so `slice_hint` answers from
    the manifest row alone and agrees with this by construction."""
    x = doc.extra or {}
    year = str(x.get("vigenza_from") or "")[:4]
    return (f"type={_normattiva_type(str(x.get('member_dir') or ''))}"
            f"/vig={year if year.isdigit() else 'unknown'}")


def legi_kind_of_member(member: str) -> str:
    """The kind of a LEGI file from its place in the origin's tree:
    `…/article/…`, `…/section_ta/…`, `…/texte/version/…`, `…/texte/struct/…`."""
    for folder, kind in (("/texte/version/", "texte_version"), ("/texte/struct/", "textelr"),
                         ("/section_ta/", "section_ta"), ("/article/", "article")):
        if folder in "/" + member:
            return kind
    return "unknown"


def legi_slice(doc: CanonicalDoc, native_id: int) -> str:
    """The file's kind (an article version, a text's version, a section, a
    text's structure) and the year its id sorts under — the id's high bits
    (02 §2.2's monotonic prefix), so `slice_hint` answers from the manifest
    row alone and agrees with this by construction."""
    from ..plugins import eli
    from ..plugins.legi.source import kind_of
    return f"kind={kind_of(doc.extra or {}) or 'unknown'}/year={eli.id_day(int(native_id)) // 10000:04d}"
def neuris_slice(doc: CanonicalDoc, native_id: int) -> str:
    """legal-fr-de-eu.md §7 step 4 (Germany by year): the year of the
    expression's point in time — the id's high digits (02 §2.2), so
    `slice_hint` answers from the manifest row alone and agrees with this by
    construction (plugins/neuris: the id sorts by the point in time)."""
    year = str((doc.extra or {}).get("point_in_time") or "")[:4]
    return f"year={year if year.isdigit() else 'unknown'}"
def eurlex_slice(doc: CanonicalDoc, native_id: int) -> str:
    """legal-collections-nemotron.md, "EU languages": the language — each a
    slice a node fetches and embeds on its own — then the CELEX type and
    the year of the id's day (an original's OJ publication, a
    consolidation's date). Read from the record's own `language` and
    `celex` and from the id, so `slice_hint` (the unit's path and the id)
    agrees by construction (app/plugins/eurlex/source.py `slice_name`)."""
    from ..plugins.eurlex.source import slice_name
    x = doc.extra or {}
    return slice_name(str(x.get("language") or doc.language or "und"), str(x.get("celex") or ""),
                      int(native_id), bool(x.get("history")))


SCHEMES: dict[str, SliceScheme] = {
    "pubmed": SliceScheme(
        keys=("year",), records_per_shard=30_000,
        describe={"keys": ["year"], "year": {"field": "date", "bins": ["pre1950", "5y<2000", "1y"]}},
        slice_of=pubmed_slice),
    "wikipedia": SliceScheme(
        keys=("lang", "pages"), records_per_shard=2_000,
        describe={"keys": ["lang", "pages"], "pages": {"field": "page_id", "bin": _PAGE_BIN}},
        slice_of=wikipedia_slice),
    "wikisource": SliceScheme(
        keys=("lang", "kind"), records_per_shard=2_000,
        describe={"keys": ["lang", "kind"], "kind": {"field": "extra.kind", "values": ["works", "authors"]}},
        slice_of=wikisource_slice),
    "embedded": SliceScheme(
        keys=("lang", "pages"), records_per_shard=2_000,
        describe={"keys": ["lang", "pages"], "pages": {"field": "article_id", "bin": _PAGE_BIN}},
        slice_of=embedded_slice),
    "wikidata": SliceScheme(
        keys=("range",), records_per_shard=20_000,
        describe={"keys": ["range"], "range": {"field": "native_id", "bin": _WD_RANGE,
                                                "properties": _WD_PROPERTY_RANGE}},
        slice_of=wikidata_slice),
    "gutenberg": SliceScheme(
        keys=("lang",), records_per_shard=50,
        describe={"keys": ["lang"]},
        slice_of=gutenberg_slice),
    # one record per Expression, parts of about 50 versions: the codes run
    # to 400 articles a version and a royal decree to four, so the 7,000-chunk
    # target of 02 §2.3 is met in the middle and missed at both ends — one
    # `shard_records` per collection is the format's (review §3.7, §7)
    "normattiva": SliceScheme(
        keys=("type", "vig"), records_per_shard=50,
        describe={"keys": ["type", "vig"],
                  "type": {"field": "extra.member_dir", "rule": "the act type the origin files the member under"},
                  "vig": {"field": "extra.vigenza_from", "bin": "year"}},
        slice_of=normattiva_slice),
    # one record per expression, parts of about 50, as Normattiva's
    "neuris": SliceScheme(
        keys=("year",), records_per_shard=50,
        describe={"keys": ["year"], "year": {"field": "extra.point_in_time", "bin": "year"}},
        slice_of=neuris_slice),
    # one version of one act in one language; parts of about 50 versions,
    # Normattiva's measure for the same grain (review §3.7)
    "eurlex": SliceScheme(
        keys=("lang", "type", "year"), records_per_shard=50,
        describe={"keys": ["lang", "type", "year"],
                  "lang": {"field": "extra.language", "rule": "the language the Formex text states (LG.DOC)"},
                  "type": {"field": "extra.celex", "rule": "the CELEX type letters after sector and year"},
                  "year": {"field": "native_id", "bin": "the year of the id's day"},
                  # parser 4 (operator, 2026-11-15: "Add history as a download and
                  # embedding option"): the slice names open with `history/`
                  "history": {"field": "extra.history",
                              "rule": "what the Data Dump does not hold, as the unit was first "
                                      "held: a consolidated version, or an act its tree did not "
                                      "state in force; under history/, never moved"}},
        slice_of=eurlex_slice),
}

# one record per origin FILE (app/plugins/legi): by kind, then by the year
# its id sorts under; an article is about one chunk, so a part of 5,000
# records is about 02 §2.3's 7,000-chunk target. PARTS CUT BY CONTENT: the
# origin adds versions to past years (a back-filled 1889 version, a new
# section of an old code at the fallback day), and a part cut by count
# refuses a record that sorts between closed parts; cut by content, a
# slice's parts are a pure function of its records and an insertion
# re-issues its own part (02 §2.2, amended 2026-10-24)
SCHEMES["legi"] = SliceScheme(
    keys=("kind", "year"), records_per_shard=5_000,
    describe={"keys": ["kind", "year"],
              "kind": {"field": "extra", "rule": "the LEGI file's kind: article, texte_version, "
                                                 "section_ta or textelr"},
              "year": {"field": "native_id", "bin": "year of the day the id sorts under"},
              "parts": content_parts(5_000)},
    slice_of=legi_slice)


def internetculturale_slice(doc: CanonicalDoc, native_id: int) -> str:
    """The catalogue card's kind (plugins/internetculturale/card.py KINDS): a
    book, a newspaper's issue, a map. What a reader chooses to hold and embed;
    the libraries and collections are filters."""
    return f"kind={(doc.extra or {}).get('kind') or 'not-stated'}"


# a catalogue entry is one chunk; the native id is a hash, so an entry added
# sorts anywhere: PARTS CUT BY CONTENT, as legi's, and it re-issues its own part
SCHEMES["internetculturale"] = SliceScheme(
    keys=("kind",), records_per_shard=5_000,
    describe={"keys": ["kind"],
              "kind": {"field": "extra", "rule": "the catalogue card's kind: periodicals, articles, books, images, "
                                                 "maps, manuscripts, sheet-music, sound or not-stated"},
              "parts": content_parts(5_000)},
    slice_of=internetculturale_slice,
    # the kind the parse wrote on the row (the plugin's `shelf_of`); none before it
    hint_of=lambda row, context=None: f"kind={row['bookshelves']}" if row["rdf_done"] and row["bookshelves"] else None)


def _single_hint(row, context=None) -> str:
    """One slice for every record: the row says it without the document
    (München, 2026-12-02: met.next's plan fetched and parsed each object —
    reading every image whole, twice — to learn the slice "all")."""
    return single_slice(None, 0)



def step_slice(doc: CanonicalDoc, native_id: int) -> str:
    """A step-sister's reading: the slice the read run wrote in its
    `source` (her source plugin's `read_slices`: the Met's view, department
    and photo, the operator, 2026-11-30), `all` where her source names none."""
    src = (doc.extra or {}).get("source") or {}
    return str(src.get("slice") or "all")


# parts of 10,000 readings, as before her slices (DEFAULT_SCHEME)
SCHEMES["step"] = SliceScheme(
    keys=("view", "department", "photo"), records_per_shard=10_000,
    describe={"keys": ["view", "department", "photo"],
              "view": {"field": "extra.source.slice",
                       "rule": "the source plugin's read_slices: on (the Met's GalleryNumber stated) or off"},
              "department": {"field": "extra.source.slice", "rule": "not on view only: the source's department"},
              "photo": {"field": "extra.source.slice", "rule": "first: the record's first figure read; more: the rest"}},
    slice_of=step_slice)

DEFAULT_SCHEME = SliceScheme(keys=(), records_per_shard=10_000,
                             describe={"keys": []}, slice_of=single_slice, hint_of=_single_hint)


# ---- slice hints: a scheme's own, never a branch per plugin here ----
#
# The slice of a manifest row WITHOUT parsing the document, where the
# plugin's locator or the manifest already says enough — the planning pass
# over 36M PubMed rows or 6M Wikipedia pages must not cost a full parse each.
# Each is the SliceScheme's `hint_of` (2026-11-08, operator: "The rag engine
# must be common … No per exception spaghetti code"): until then
# `slice_hint` was one if-branch per plugin name. None = parse the document
# and use the scheme.

def _wikipedia_hint(row, context=None) -> str | None:
    from ..plugins.wikipedia.source import decode_native_id
    lang, page, _ = decode_native_id(int(row["native_id"]))
    return f"lang={lang}/{_pages_bin(page)}"


def _embedded_hint(row, context=None) -> str | None:
    from ..plugins.embedded.source import decode_native_id
    lang, article = decode_native_id(int(row["native_id"]))
    return f"lang={lang}/{_pages_bin(article)}"


def _gutenberg_hint(row, context=None) -> str | None:
    lang = row["lang"] if "lang" in row.keys() else None
    return f"lang={lang}" if lang else None


def _wikidata_hint(row, context=None) -> str | None:
    if isinstance(context, FamilyContext):
        # wikidata by family: the byte the pack keeps for the entity
        from ..plugins.wikidata import families, ids, pack
        from ..plugins.wikidata.source import split_locator
        dump, index = split_locator(row["path"])
        code = pack.family_code_at(dump, context.fmap.sha256, index)
        if code is None:
            return None
        return families.slice_name(code, ids.entity_id_of(int(row["native_id"])), context.fmap.families)
    return wikidata_slice(None, int(row["native_id"]))


def _normattiva_hint(row, context=None) -> str | None:
    from ..plugins import eli
    from ..plugins.normattiva.source import split_locator
    _, member = split_locator(row["path"])
    year = eli.id_day(int(row["native_id"])) // 10000
    return f"type={_normattiva_type(member.split('/', 1)[0])}/vig={year:04d}"


def _legi_hint(row, context=None) -> str | None:
    from ..plugins import eli
    from ..plugins.legi.source import split_locator as legi_locator
    _, member = legi_locator(row["path"])
    return (f"kind={legi_kind_of_member(member)}"
            f"/year={eli.id_day(int(row['native_id'])) // 10000:04d}")


def _neuris_hint(row, context=None) -> str | None:
    from ..plugins import eli
    return f"year={eli.id_day(int(row['native_id'])) // 10000:04d}"


def _eurlex_hint(row, context=None) -> str | None:
    from pathlib import PurePath

    from ..plugins.eurlex.source import slice_name
    from ..plugins.eurlex.source import HISTORY
    unit = PurePath(str(row["path"]))
    lang = unit.parent.parent.name.partition("=")[2]
    return slice_name(lang, unit.name, int(row["native_id"]),
                      unit.parent.parent.parent.name == HISTORY) if lang else None


def _pubmed_hint(row, context=None) -> str | None:
    from ..plugins.pubmed import pack as pubmed_pack
    from ..plugins.pubmed.source import split_locator
    container, index = split_locator(row["path"])
    if index is None:
        return None
    date = pubmed_pack.record_dates(container).get(index)
    m = _YEAR.search(str(date or ""))
    if not m:
        return "year=unknown"
    year = int(m.group(1))
    if year < 1950:
        return "year=pre1950"
    if year < 2000:
        lo = year - (year - 1950) % 5
        return f"year={lo}-{lo + 4}"
    return f"year={year}"


_HINTS = {"wikipedia": _wikipedia_hint, "embedded": _embedded_hint, "gutenberg": _gutenberg_hint,
          "wikidata": _wikidata_hint, "normattiva": _normattiva_hint, "legi": _legi_hint,
          "neuris": _neuris_hint, "eurlex": _eurlex_hint, "pubmed": _pubmed_hint}
for _name, _hint in _HINTS.items():
    SCHEMES[_name] = dataclasses.replace(SCHEMES[_name], hint_of=_hint)
del _name, _hint


def slice_hint(plugin_name: str, row, context: FamilyContext | None = None) -> str | None:
    """The scheme's own hint for the row (`SliceScheme.hint_of`); None where
    it has none, or where reading the row raised (a hint is an optimisation,
    never a verdict). A FamilyContext is wikidata's family map, which only
    a wikidata row can carry."""
    if isinstance(context, FamilyContext):
        plugin_name = "wikidata"
    hint = getattr(scheme_for(plugin_name), "hint_of", None)
    if hint is None:
        return None
    try:
        return hint(row, context)
    except Exception:   # noqa: BLE001 — a hint is an optimisation, never a verdict
        return None


_SEGMENT = r"[A-Za-z0-9=_\-][A-Za-z0-9=_.\-]*"      # no leading dot: never "." / ".." / hidden
_SAFE = re.compile(rf"^{_SEGMENT}(/{_SEGMENT})*$")


def scheme_for(plugin: str) -> SliceScheme:
    return SCHEMES.get(plugin, DEFAULT_SCHEME)


def check_slice_name(name: str) -> str:
    """A slice is a relative POSIX path of safe segments (it becomes a
    directory under records/)."""
    if not _SAFE.match(name):
        raise ValueError(f"unsafe slice name {name!r}")
    return name


def shard_name(n: int) -> str:
    return f"{n:05d}"
