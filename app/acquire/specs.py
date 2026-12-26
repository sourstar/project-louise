"""Per-source AcquisitionSpecs. Real endpoints match architecture-v2.md
§5.1's "Per-source current best forms" table; demo profiles are small
enough to complete in well under 2 minutes even against a real, reachable
mirror. Tests point an equivalent HTTPS spec at a local mock server instead
(see tests/acquire/) — never at these real endpoints (non-goal: real origin
traffic in tests).
"""
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from app.store import fetch_identity

from ..plugins.base import LicenseClass
from . import cellar, git, louvre, met
from .oai_pmh import OaiHarvest
from .spec import (AcquisitionSpec, ChecksumSource, DeltaSpec, Endpoint, Filter, RateLimit,
                   RemoteFile, Transport)

GUTENBERG_SPEC = AcquisitionSpec(
    source_id="gutenberg",
    transport=Transport.RSYNC,
    # ADMISSION RULE: a mirror joins this list only if it serves EXACTLY the
    # official cache/epub layout (probe_file enforces it per benchmark, and
    # every candidate below was probed live from the reference node,
    # 2026-08-24):
    #   ftp.ibiblio.org        — structure OK, distinct host (152.19.134.42),
    #                            fastest measured (1.74 s vs 2.2 s on the probe);
    #                            mirrors-first etiquette spares the master
    #   aleph.gutenberg.org    — the PG master (69.55.231.8);
    #                            gutenberg.pglaf.org / aleph.pglaf.org are the
    #                            SAME host under other names — fake diversity,
    #                            not listed
    #   rsync.mirrorservice.org — REMOVED: its gutenberg.org module no longer
    #                            carries cache/epub (legacy tree only, rc 23) —
    #                            it was this spec's first endpoint, dead weight
    #   mirrors.xmission.com / csclub.uwaterloo / dotsrc — no gutenberg-epub
    #                            module (legacy tree layouts): excluded
    endpoints=(
        Endpoint(transport=Transport.RSYNC, url="ftp.ibiblio.org::gutenberg-epub"),
        Endpoint(transport=Transport.RSYNC, url="aleph.gutenberg.org::gutenberg-epub"),
    ),
    layout="one-dir-per-doc",
    # THE EPUB IS NOW PART OF THE CORPUS, not an optional extra beside it
    # (operator, 2026-09-11). The plates are only in the epub, and the
    # collection reads the epub where it exists — so a sync that fetched
    # only `*.txt*` left 38% of the books, measured on the mirror, with no
    # illustrated edition to read. The origin publishes one: all four
    # txt-only books sampled had `pg<id>-images.epub` upstream.
    #
    # `-images` is the edition that carries plates, and the plain `.epub`
    # is kept as the fallback for the handful published without one. The
    # `.txt` and `.rdf` stay: the reading rule is epub, then txt, then rdf,
    # so the later forms are not leftovers — they are what a book without
    # an epub is read from.
    #
    # `.mobi`/`.kf8` remain excluded: they are re-renderings of the same
    # text in formats nothing here reads.
    filters=("*.txt*", "*.rdf", "*.epub", "!*mbt-*", "!*.mobi", "!*.kf8*"),
    checksums=ChecksumSource(kind="none"),   # PG publishes no sidecar; blake2 always applies
    delta=DeltaSpec(mode="full-resync"),
    # small, stable, and part of the official layout — the structure probe
    # and benchmark unit (app/acquire/mirrors.py)
    probe_file="1/pg1.rdf",
    # No extras. `epub` was one — `include=("*.epub",),
    # exclude=("*images*",)` — which excluded precisely the illustrated
    # editions this collection now exists to read. That was right while the
    # epub was a local convenience beside the text and wrong the moment it
    # became the form the corpus is parsed from, so it moves into `filters`
    # above rather than staying an opt-in that contradicts them.
    extras={},
    profiles={
        "demo": Filter(include=("1/**", "2/**", "3/**"), max_files=3, max_bytes=5_000_000),
        "starter": Filter(max_files=500, max_bytes=2_000_000_000),
        "recent": Filter(max_files=5000),
        "full": Filter(),
    },
    estimated_bytes={
        "demo": 2_000_000, "starter": 2_000_000_000,
        "recent": 20_000_000_000, "full": 80_000_000_000,
    },
    license_class=LicenseClass.GREEN,
)

PUBMED_SPEC = AcquisitionSpec(
    source_id="pubmed",
    transport=Transport.FTP,
    endpoints=(
        Endpoint(transport=Transport.FTP, url="ftp.ncbi.nlm.nih.gov/pubmed/baseline"),
    ),
    layout="container-files",
    filters=("*.xml.gz", "*.xml.gz.md5"),
    checksums=ChecksumSource(kind="sidecar", sidecar_suffix=".md5", sidecar_algo="md5"),
    delta=DeltaSpec(mode="updatefiles-dir", updatefiles_subdir="updatefiles"),
    profiles={
        # one baseline container + its .md5 sidecar; real baseline files run
        # 9-30 MB (the original 10 MB cap couldn't admit a single one)
        "demo": Filter(max_files=2, max_bytes=40_000_000),
        "starter": Filter(max_files=50),
        "recent": Filter(max_files=200),
        "full": Filter(),
    },
    estimated_bytes={
        "demo": 40_000_000, "starter": 500_000_000,
        "recent": 5_000_000_000, "full": 150_000_000_000,
    },
    license_class=LicenseClass.YELLOW,   # publisher copyright on text; raw is pointer-only (§8)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "pubmed" / "TERMS.txt",
)

#: wikivec's languages — the collection holds them all (operator,
#: 2026-09-14) — one dump each. Bytes: the latest multistream dump plus its
#: index, as dumps.wikimedia.org answered a HEAD on 2026-09-14.
_WIKI_DUMP_BYTES: dict[str, int] = {
    "en": 27_081_871_176, "de": 8_313_373_480, "fr": 7_313_571_295,
    "ru": 6_251_105_573, "es": 5_430_508_793, "it": 4_480_650_780,
    "ja": 4_884_253_000, "pt": 2_879_266_237, "zh": 3_625_051_601,
    "fa": 1_590_148_993, "tr": 1_145_175_844,
}
WIKIS = tuple(f"{lang}wiki" for lang in _WIKI_DUMP_BYTES)
#: each run's `page_props` table (wikipedia parser 5: the QIDs, from the
#: source), as dumps.wikimedia.org answered a HEAD for 20260801 on 2026-10-18
_WIKI_PROPS_BYTES: dict[str, int] = {
    "en": 458_205_292, "de": 102_496_830, "fr": 103_768_704, "ru": 62_653_053,
    "es": 60_733_218, "it": 61_981_816, "ja": 59_626_394, "pt": 41_806_943,
    "zh": 53_185_451, "fa": 38_020_402, "tr": 22_010_094,
}
_SNAPSHOT_RE = re.compile(r"^\d{8}$")


def _wiki_files(wiki: str, snapshot: str = "latest") -> tuple[RemoteFile, ...]:
    """The multistream dump + its index, and the run's `page_props` table:
    the three files the plugin reads (parser 5 takes each page's Wikidata item
    and properties from the same run as its text).

    `snapshot` is a dump date ("20260801") or the literal "latest".

    A DATED path is immutable: the same URL serves the same bytes forever,
    which is what makes the corpus torrentable, cacheable, adoptable, and
    comparable with a peer's. "latest" is the opposite — the same URL serves
    different bytes every few weeks, so a collection on it cannot say which
    dump it holds and every refresh is a full re-download. It remains the
    default only because changing it under an existing collection would
    orphan a 27 GB corpus; see Collection.snapshot.

    rel_path is nested (it is also the corpus-relative destination), so
    multiple wikis — and multiple snapshots — coexist in one corpus.
    """
    base = f"{wiki}/{snapshot}/{wiki}-{snapshot}-pages-articles-multistream"
    return (RemoteFile(rel_path=f"{base}.xml.bz2"),
            RemoteFile(rel_path=f"{base}-index.txt.bz2"),
            RemoteFile(rel_path=f"{wiki}/{snapshot}/{wiki}-{snapshot}-page_props.sql.gz"))


def _wikipedia_snapshot_files(snapshot: str) -> tuple[RemoteFile, ...]:
    files: tuple[RemoteFile, ...] = ()
    for wiki in WIKIS:
        files += _wiki_files(wiki, snapshot)
    return files


def wikipedia_snapshots(wiki: str = "enwiki", timeout: float = 30.0) -> tuple[str, ...]:
    """Dump dates the origin currently offers, NEWEST FIRST.

    Wikimedia keeps only the last few dumps online, so this is also the
    honest answer to "can I still get the snapshot I am pinned to?" — a date
    that has fallen off the end is gone, and a collection pinned to it can
    no longer be rebuilt from the origin (which is exactly the case a peer
    swarm is for).

    Parsed from the directory index because there is no listing API. Only
    8-digit names are accepted, so no amount of unexpected HTML can turn
    into a fetch URL.
    """
    import httpx

    from . import budget
    url = f"https://dumps.wikimedia.org/{wiki}/"
    headers = {"User-Agent": _wiki_user_agent()}
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        response = client.get(url, headers=headers)
        budget.acquire_bytes(len(response.content))      # invariant 5: a listing moves bytes
        response.raise_for_status()
    found = {m for m in re.findall(r'href="(\d{8})/"', response.text)
             if _SNAPSHOT_RE.match(m)}
    return tuple(sorted(found, reverse=True))


# Wikimedia returns 403 to generic library user agents (learned the hard
# way against the dumps host); the listing endpoint is under the same
# policy as the files.
def _wiki_user_agent() -> str:
    return fetch_identity.user_agent("httpx")


WIKIPEDIA_SPEC = AcquisitionSpec(
    source_id="wikipedia",
    transport=Transport.HTTPS,
    endpoints=(
        Endpoint(transport=Transport.HTTPS, url="https://dumps.wikimedia.org",
                 max_conns=2,   # dumps.wikimedia.org etiquette: max 2 connections
                 static_files=sum((_wiki_files(w) for w in WIKIS), ())),
    ),
    layout="container-files",
    filters=("*multistream.xml.bz2", "*multistream-index.txt.bz2", "*-page_props.sql.gz"),
    checksums=ChecksumSource(kind="none"),
    # Dated dumps, once a collection pins one: each is a complete, immutable
    # snapshot, which is what a delta chain and a torrent both need.
    delta=DeltaSpec(mode="dated-dumps"),
    snapshot_files=_wikipedia_snapshot_files,
    snapshot_index=wikipedia_snapshots,
    profiles={
        # A LANGUAGE per profile, and they combine: the native id carries
        # the language (wikipedia parser 4), so any set of wikis coexists —
        # the pre-embedded corpus's own shape. simplewiki is not among them:
        # it is not one of wikivec's languages, and it used to pass as "en"
        # and share enwiki's page ids (the old collection held 19.4M
        # documents mixed that way).
        "demo": Filter(include=("trwiki/*",)),      # the smallest dump, 1.1 GB
        **{lang: Filter(include=(f"{lang}wiki/*",)) for lang in _WIKI_DUMP_BYTES},
        "all": Filter(),
    },
    profile_mode="additive",
    # a language's dump holds every `lang=<code>/pages=…` slice of it: the
    # slices the origin delivers whole (07 §7.3 `records fetch --slice`)
    slice_profiles={f"lang={lang}": lang for lang in _WIKI_DUMP_BYTES},
    estimated_bytes={"demo": _WIKI_DUMP_BYTES["tr"] + _WIKI_PROPS_BYTES["tr"],
                     **{lang: n + _WIKI_PROPS_BYTES[lang] for lang, n in _WIKI_DUMP_BYTES.items()},
                     "all": sum(_WIKI_DUMP_BYTES.values()) + sum(_WIKI_PROPS_BYTES.values())},
    license_class=LicenseClass.YELLOW,          # CC BY-SA (§8)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "wikipedia" / "TERMS.txt",
)


#: WIKISOURCE (docs/notes/wikisource-design.md §2: bulk first): each
#: language's multistream dump and its index of a pinned run, and the same
#: run's categorylinks, linktarget and page_props tables — every file its
#: records read (app/plugins/wikisource/tables.py). The compressed text dumps'
#: sizes as the planning session measured them (2026-11-19).
_WIKISOURCE_DUMP_BYTES: dict[str, int] = {
    "it": 450_000_000, "en": 3_440_000_000, "fr": 2_600_000_000, "de": 580_000_000, "es": 250_000_000,
}
#: the three tables of a run together (categorylinks + linktarget +
#: page_props), as dumps.wikimedia.org's 20261101 listings state them
#: (2026-11-23)
_WIKISOURCE_TABLE_BYTES: dict[str, int] = {
    "it": 45_100_000, "en": 194_800_000, "fr": 164_100_000, "de": 38_400_000, "es": 20_500_000,
}
WIKISOURCES = tuple(f"{lang}wikisource" for lang in _WIKISOURCE_DUMP_BYTES)
#: a run's tables a Wikisource record reads beside its pages
WIKISOURCE_TABLES = ("categorylinks", "linktarget", "page_props")


def _wikisource_files(wiki: str, snapshot: str = "latest") -> tuple[RemoteFile, ...]:
    """A Wikisource run's multistream dump and its index, then its tables,
    dated, as `_wiki_files` names Wikipedia's (an immutable URL per run)."""
    base = f"{wiki}/{snapshot}/{wiki}-{snapshot}-pages-articles-multistream"
    return (RemoteFile(rel_path=f"{base}.xml.bz2"), RemoteFile(rel_path=f"{base}-index.txt.bz2"),
            *(RemoteFile(rel_path=f"{wiki}/{snapshot}/{wiki}-{snapshot}-{t}.sql.gz") for t in WIKISOURCE_TABLES))


def _wikisource_snapshot_files(snapshot: str) -> tuple[RemoteFile, ...]:
    return sum((_wikisource_files(w, snapshot) for w in WIKISOURCES), ())


def wikisource_snapshots(timeout: float = 30.0) -> tuple[str, ...]:
    """The runs dumps.wikimedia.org offers for it.wikisource, newest first."""
    return wikipedia_snapshots("itwikisource", timeout=timeout)


WIKISOURCE_SPEC = AcquisitionSpec(
    source_id="wikisource",
    transport=Transport.HTTPS,
    endpoints=(
        Endpoint(transport=Transport.HTTPS, url="https://dumps.wikimedia.org",
                 max_conns=2,   # dumps.wikimedia.org etiquette: max 2 connections
                 static_files=sum((_wikisource_files(w) for w in WIKISOURCES), ())),
    ),
    layout="container-files",
    filters=("*multistream.xml.bz2", "*multistream-index.txt.bz2",
             *(f"*-{t}.sql.gz" for t in WIKISOURCE_TABLES)),
    checksums=ChecksumSource(kind="none"),
    delta=DeltaSpec(mode="dated-dumps"),
    snapshot_files=_wikisource_snapshot_files,
    snapshot_index=wikisource_snapshots,
    profiles={
        # a language per profile, combining: the native id carries the language
        **{lang: Filter(include=(f"{lang}wikisource/*",)) for lang in _WIKISOURCE_DUMP_BYTES},
        "all": Filter(),
    },
    profile_mode="additive",
    slice_profiles={f"lang={lang}": lang for lang in _WIKISOURCE_DUMP_BYTES},
    estimated_bytes={**{lang: n + _WIKISOURCE_TABLE_BYTES[lang] for lang, n in _WIKISOURCE_DUMP_BYTES.items()},
                     "all": sum(_WIKISOURCE_DUMP_BYTES.values()) + sum(_WIKISOURCE_TABLE_BYTES.values())},
    license_class=LicenseClass.YELLOW,          # CC BY-SA (design note §5)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "wikisource" / "TERMS.txt",
)


# ~4.4 KB per row (633 GB / 144M rows, dataset card); per-language row
# counts from the card. Profiles select a LANGUAGE — each is a complete,
# self-contained corpus, and the pre-embedded vectors make even "en" a
# disk-bound import rather than a GPU-month.
_EMBEDDED_LANG_BYTES = {
    "tr": 9_200_000_000, "fa": 11_500_000_000, "zh": 13_000_000_000,
    "pt": 26_000_000_000, "ja": 35_000_000_000, "it": 44_000_000_000,
    "es": 57_000_000_000, "ru": 62_000_000_000, "fr": 79_000_000_000,
    "de": 88_000_000_000, "en": 207_000_000_000,
}

EMBEDDED_SPEC = AcquisitionSpec(
    source_id="embedded",
    transport=Transport.HF_HUB,
    endpoints=(
        Endpoint(transport=Transport.HF_HUB,
                 url="datasets/Upstash/wikipedia-2024-06-bge-m3",
                 max_conns=2),   # no static_files: the transport lists the
                                 # repo tree dynamically (~1,450 shards)
    ),
    layout="container-files",
    filters=("data/*/*.parquet",),
    checksums=ChecksumSource(kind="none"),   # frozen dataset; blake2 applies
    delta=DeltaSpec(mode="full-resync"),
    profiles={
        # demo = the smallest complete language (Turkish, ~2M chunks)
        "demo": Filter(include=("data/tr/*",)),
        **{lang: Filter(include=(f"data/{lang}/*",))
           for lang in _EMBEDDED_LANG_BYTES},
        "all": Filter(),
    },
    # languages COMBINE: each is an independent slice of the same repo, and
    # the plugin encodes the language into native_id, so "tr,it,en" is a
    # perfectly coherent corpus. Growing adds a language rather than
    # replacing one.
    profile_mode="additive",
    slice_profiles={f"lang={lang}": lang for lang in _EMBEDDED_LANG_BYTES},
    estimated_bytes={
        "demo": _EMBEDDED_LANG_BYTES["tr"],
        **_EMBEDDED_LANG_BYTES,
        "all": 633_000_000_000,
    },
    license_class=LicenseClass.YELLOW,       # content is Wikipedia CC BY-SA
    terms_text_path=Path(__file__).parent.parent / "plugins" / "embedded" / "TERMS.txt",
)


# Normattiva's precompiled collections (dati.normattiva.it): the MULTIVIGENTE
# zip of each of the 22 collections that serve one, and the ORIGINALE zip of
# the repealed acts, which the origin publishes in no other form (a
# repealed act has no consolidation to produce). One record per Expression
# (docs/notes/normattiva-multivigenza-review.md §3, operator 2026-10-12):
# the M zip holds every act's ORIGINALE and every VIGENZA, so no V or O
# duplicate is fetched beside it. (name, form, members, bytes), measured on
# 2026-10-12 from each zip's central directory and its Content-Range total;
# the listing (`collection-predefinite`) advertises M for only 15 of the 22
# and is not a statement of availability — availability is probed. The
# bytes seed `estimated_bytes` only.
#
# The files declare NO size, deliberately. The origin rebuilds every zip
# daily (its `dataCreazione` is today on nearly every row, so it is no
# change signal either), and a stale declared size would let a segmented
# download cut the rebuilt, longer zip at the old length and record it
# complete. An unknown size is honest; a wrong one is a corrupt corpus that
# passes. The engine re-fetches a zip whose size moved and adopts one whose
# size did not; the central-directory delta of the review's §3.10 replaces
# both with a per-member comparison.
_NORMATTIVA: tuple[tuple[str, str, int, int], ...] = (
    ("Leggi costituzionali", "M", 95, 910_258),
    ("Codici", "M", 3_321, 1_205_370_292),
    ("Testi Unici", "M", 5_344, 528_440_671),
    ("Atti di attuazione Regolamenti UE", "M", 68, 1_607_938),
    ("Atti di recepimento direttive UE", "M", 4_136, 234_775_427),
    ("DL decaduti", "M", 5_779, 28_771_802),
    ("DL e leggi di conversione", "M", 14_459, 53_845_923),
    ("DL proroghe", "M", 633, 30_132_098),
    ("DPCM", "M", 603, 12_907_463),
    ("DPR", "M", 57_640, 762_252_068),
    ("Decreti Legislativi", "M", 13_813, 1_274_638_021),
    ("Decreti legislativi luogotenenziali", "M", 3_276, 14_333_101),
    ("Leggi contenenti deleghe", "M", 277, 11_708_478),
    ("Leggi delega e relativi provvedimenti delegati", "M", 5_906, 619_041_562),
    ("Leggi di delegazione europea", "M", 160, 10_918_324),
    ("Leggi di ratifica", "M", 2_879, 41_806_800),
    ("Leggi finanziarie e di bilancio", "M", 3_027, 562_583_354),
    ("Regi decreti", "M", 201_929, 1_695_365_828),
    ("Regi decreti legislativi", "M", 295, 1_449_876),
    ("Regolamenti di delegificazione", "M", 911, 51_066_114),
    ("Regolamenti governativi", "M", 4_062, 133_899_158),
    ("Regolamenti ministeriali", "M", 2_836, 51_314_559),
    ("Atti normativi abrogati (in originale)", "O", 123_868, 476_602_139),
)


def _normattiva_rel(name: str, form: str) -> str:
    """"Atti normativi abrogati (in originale)", "O" →
    "akn/O/atti-normativi-abrogati-in-originale.zip"."""
    return f"akn/{form}/{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}.zip"


_NORMATTIVA_STARTER = ("Leggi costituzionali", "Codici", "Testi Unici")

#: THE ACTS OUTSIDE THE 23 COLLECTIONS (docs/notes/normattiva-full-corpus.md,
#: 2026-10-13): the pre-packaged collections are thematic and hold 85 % of
#: the state's acts since 1948 — no collection of ordinary laws exists. The
#: origin's asynchronous export (app/acquire/export_job.py) builds a zip
#: per request, ONE version per job: `O`, the originals, and `V`, the
#: versions in force on the day of the pass. One job per year and form,
#: under `akn/E/<form>/<year>.zip` — the directory letter is what the
#: plugin ranks a copy by (M before V before O), so a version the M zips
#: hold is kept from them. The `full` profile keeps to the 23 collections,
#: which is the live collection's scope; `archive` adds the exports.
EXPORT_FIRST_YEAR = 1861


def _export_years() -> range:
    import time as _time
    return range(EXPORT_FIRST_YEAR, _time.gmtime().tm_year + 1)


def _normattiva_exports() -> tuple[RemoteFile, ...]:
    from . import export_job
    return tuple(
        RemoteFile(rel_path=f"akn/E/{form}/{year}.zip",
                   remote=export_job.encode({"year": year, "form": form}))
        for year in _export_years() for form in ("O", "V"))

NORMATTIVA_SPEC = AcquisitionSpec(
    source_id="normattiva",
    transport=Transport.HTTPS,
    endpoints=(
        # no auth and no rate limit documented (API PDF rev 10, probed
        # 2026-09-14); the download answers 302 to a tokenised file that
        # serves Range
        Endpoint(transport=Transport.HTTPS,
                 url="https://api.normattiva.it/t/normattiva.api/bff-opendata/"
                     "v1/api/v1/collections/download",
                 max_conns=2,          # a public service: etiquette
                 static_files=tuple(
                     RemoteFile(rel_path=_normattiva_rel(name, form),
                                remote="collection-preconfezionata?" + urlencode(
                                    {"nome": name, "formato": "AKN",
                                     "formatoRichiesta": form}, quote_via=quote))
                     for name, form, _, _ in _NORMATTIVA) + _normattiva_exports()),
    ),
    layout="container-files",
    filters=("*.zip",),
    checksums=ChecksumSource(kind="none"),     # none published (API PDF §6)
    # the zips are rebuilt daily and their listing names no size or date:
    # each pass reads each zip's central directory by Range and fetches the
    # changed members (app/acquire/zipdelta.py; review §3.10, decision 5)
    delta=DeltaSpec(mode="zip-directory"),
    profiles={
        "demo": Filter(include=(_normattiva_rel("Leggi costituzionali", "M"),)),
        "starter": Filter(include=tuple(_normattiva_rel(n, "M")
                                        for n in _NORMATTIVA_STARTER)),
        # the 23 pre-packaged collections: the live collection's scope
        # (STATUS 2026-10-13, operator) — named explicitly now that the
        # exports exist, so its passes keep fetching exactly what they did
        "full": Filter(include=("akn/M/*", "akn/O/*")),
        # the 23 collections and the yearly exports of every act: the full
        # body of state law, for a new collection
        "archive": Filter(),
    },
    all_profile="full",
    estimated_bytes={
        "demo": 910_258,
        "starter": sum(b for n, f, _, b in _NORMATTIVA if n in _NORMATTIVA_STARTER),
        "full": sum(b for _, _, _, b in _NORMATTIVA),
    },
    profile_labels={
        "demo": "the constitutional laws, every version (Leggi costituzionali)",
        "starter": "constitutional laws, codes and consolidated texts, every version",
        "full": "every precompiled collection, every version; the repealed acts in original",
        "archive": "the whole body of state law: the 23 collections and every act's yearly "
                   "export (the normattiva-archive collection's)",
    },
    license_class=LicenseClass.YELLOW,          # CC BY 4.0, after an NC window (TERMS.txt)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "normattiva" / "TERMS.txt",
)


# ---- Wikidata (docs/notes/wikidata-build-plan.md D1; app/plugins/wikidata) ----

#: the full entity dump of 20261012 as dumps.wikimedia.org listed it on
#: 2026-10-19 (München's probe): 103.4 GB bz2; the checksum files beside it
_WIKIDATA_DUMP_BYTES = 103_409_622_204
_WIKIDATA_CHECKSUM_BYTES = 401 + 449
_WIKIDATA_DIR = "wikidatawiki/entities"
#: the families of the map a collection is created on (app/plugins/wikidata/
#: families.py FAMILIES, lexemes excepted: they join later, option 3); the
#: glosses are what the Library shows beside each
_WIKIDATA_FAMILIES = ("person", "work", "place", "organization", "event", "heritage", "built",
                      "scholarly", "property", "taxon", "astronomy", "molecular", "internal",
                      "other")
_WIKIDATA_FAMILY_LABELS = {
    "person": "people", "work": "creative and scholarly works", "place": "places",
    "organization": "organizations", "event": "events", "heritage": "heritage sites",
    "built": "buildings and structures", "scholarly": "scholarly articles",
    "property": "Wikidata's properties", "taxon": "living things (taxa)",
    "astronomy": "astronomical objects", "molecular": "genes, proteins, chemicals",
    "internal": "Wikimedia pages (categories, templates, lists)",
    "other": "everything no family claims",
}


def _wikidata_files(snapshot: str) -> tuple[RemoteFile, ...]:
    """The dated directory's full JSON dump and its two checksum files
    (`wikidata-<date>-md5sums.txt`, `-sha1sums.txt`: every file of the run
    with its digest — the acquisition verifies the dump against them). A
    dated path is immutable: the same URL serves the same bytes, which is
    what pins a snapshot (D1); `latest-all.json.bz2` is the opposite and is
    never fetched."""
    base = f"{_WIKIDATA_DIR}/{snapshot}/wikidata-{snapshot}"
    return (RemoteFile(rel_path=f"{base}-all.json.bz2"),
            RemoteFile(rel_path=f"{base}-md5sums.txt"),
            RemoteFile(rel_path=f"{base}-sha1sums.txt"))


def wikidata_snapshots(timeout: float = 30.0, *, probe: int = 6) -> tuple[str, ...]:
    """The dump dates that hold, or are WRITING, a full JSON dump, newest
    first. Not every dated directory does: 20261014 held lexemes and the
    truthy RDF, 20261016 lexemes only (München, 2026-10-19), so the newest
    directory is not the newest dump — each of the newest `probe` directories
    is listed and kept where `wikidata-<date>-all.json.bz2` or `.gz` is among
    its files, or where none of the run's files is there yet (a run just
    begun, which may be writing it). A directory listing the run's files and
    no full dump is dropped. Kept, a run still being written is WAITED for by the
    update (its md5sums say when it is complete, app/plugins/wikidata/
    completion.py), never passed over for the one before it (operator,
    2026-11-17: "if the current dump fails, don't use an old dump")."""
    import httpx

    from . import budget
    headers = {"User-Agent": _wiki_user_agent()}
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(f"https://dumps.wikimedia.org/{_WIKIDATA_DIR}/", headers=headers)
        budget.acquire_bytes(len(r.content))             # invariant 5: a listing moves bytes
        r.raise_for_status()
        dates = sorted({m for m in re.findall(r'href="(\d{8})/"', r.text) if _SNAPSHOT_RE.match(m)}, reverse=True)
        out = []
        for date in dates[:probe]:
            listing = client.get(f"https://dumps.wikimedia.org/{_WIKIDATA_DIR}/{date}/", headers=headers)
            budget.acquire_bytes(len(listing.content))
            if listing.status_code != 200:
                continue
            full = any(f"wikidata-{date}-all.json.{z}" in listing.text for z in ("bz2", "gz"))
            if full or f"wikidata-{date}-" not in listing.text:
                out.append(date)
    return tuple(out)


WIKIDATA_SPEC = AcquisitionSpec(
    source_id="wikidata",
    transport=Transport.HTTPS,
    endpoints=(
        Endpoint(transport=Transport.HTTPS, url="https://dumps.wikimedia.org",
                 max_conns=2,   # dumps.wikimedia.org etiquette: max 2 connections
                 static_files=()),  # dated only: a collection pins a snapshot (D1)
    ),
    # one file holds every entity; documents are counted as the pack is built
    layout="single-file",
    filters=("*-all.json.bz2", "*-md5sums.txt", "*-sha1sums.txt"),
    # the run's own checksum files travel with the dump (`-md5sums.txt`); the
    # engine's sidecar check wants `<file>.md5`, which this origin does not
    # publish — the pack build verifies the dump against the listed md5 instead
    checksums=ChecksumSource(kind="none"),
    delta=DeltaSpec(mode="dated-dumps"),
    snapshot_files=_wikidata_files,
    snapshot_index=wikidata_snapshots,
    # A FAMILY IS A PROFILE (operator, 2026-10-31: "As for other collections
    # the grow profile should drive what's fetched and processed"). Each
    # fetches the one dump — every family is in it — and what differs is
    # what the node PROCESSES: the collection file's slices narrow in_scope
    # (app/engines/slice_scope.py). Additive, as Wikipedia's languages: the Library
    # grows a collection by a family. `all` first: it is the everything
    # profile (`everything_profile` takes the first unfiltered one).
    profiles={"all": Filter(), **{f: Filter() for f in _WIKIDATA_FAMILIES}},
    all_profile="all",
    profile_mode="additive",
    slice_profiles={f"family={f}": f for f in _WIKIDATA_FAMILIES},
    profile_labels=_WIKIDATA_FAMILY_LABELS,
    estimated_bytes={"all": _WIKIDATA_DUMP_BYTES + _WIKIDATA_CHECKSUM_BYTES},
    license_class=LicenseClass.GREEN,            # CC0: no terms to acknowledge
)


# ---- LEGI (docs/notes/legal-fr-de-eu.md §2.1, §7.1; app/plugins/legi) ----

def _legi_inventory():
    from .transport_https import HtmlIndex
    return HtmlIndex(pattern=r"(?:Freemium_legi_global|LEGI)_\d{8}-\d{6}\.tar\.gz")

#: the baseline as the node's probe read it (2026-10-28 23:48): its HEAD's
#: length; an estimate for the disk preflight, the listing's bytes are the truth
_LEGI_BASELINE_BYTES = 1_171_027_316

LEGI_SPEC = AcquisitionSpec(
    source_id="legi",
    transport=Transport.HTTPS,
    endpoints=(
        # no authentication; the directory's own index page is the listing
        # (481 files on 2026-10-28: the baseline and one increment per working
        # day since it), read by transport_https.list_index — its exact form
        # is OWED from the node, the reader takes Apache's and nginx's
        Endpoint(transport=Transport.HTTPS,
                 url="https://echanges.dila.gouv.fr/OPENDATA/LEGI/",
                 max_conns=2),                      # a public service: etiquette
    ),
    inventory=_legi_inventory(),
    layout="container-files",
    filters=("*.tar.gz",),
    checksums=ChecksumSource(kind="none"),          # none published beside the tarballs
    # each file is published once under a dated name and never rewritten: a
    # pass fetches the names it has not got (the listing against fetch_files),
    # resuming a `.part` by Range; one already fetched is never moved again
    delta=DeltaSpec(mode="full-resync"),
    etiquette=RateLimit(max_conns=2),
    profiles={
        # one increment (the first the listing names): a few MB, the pipeline end to end
        "demo": Filter(include=("LEGI_*.tar.gz",), max_files=1),
        "full": Filter(),
    },
    estimated_bytes={"full": _LEGI_BASELINE_BYTES + 481 * 5_000_000},
    profile_labels={
        "demo": "one daily increment of LEGI (a few MB)",
        "full": "the LEGI baseline and every daily increment since it: every version of the "
                "consolidated French law DILA publishes",
    },
    # YELLOW (operator, 2026-11-08, A): Licence Ouverte 2.0 is open WITH a
    # condition, attribution (the source and the date of its last update),
    # and 04 §4.4 puts such a licence in yellow, as normattiva's CC BY 4.0
    license_class=LicenseClass.YELLOW,               # Licence Ouverte 2.0 (app/plugins/legi/TERMS.txt)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "legi" / "TERMS.txt",
)


# ---- NeuRIS, German federal law (app/plugins/neuris; legal-fr-de-eu.md §3, §7.1) ----

def _neuris_listing():
    from .neuris_listing import NeurisListing
    return NeurisListing()


def _neuris_snapshot():
    from .neuris_snapshot import SNAPSHOT
    return SNAPSHOT


#: The API's host. ONLY the test phase answers (probed from the node,
#: 2026-10-28: the production host has no DNS record); production is this
#: one line. A path the listing gives is relative to it.
NEURIS_URL = "https://testphase.rechtsinformationen.bund.de"

NEURIS_SPEC = AcquisitionSpec(
    source_id="neuris",
    transport=Transport.HTTPS,
    endpoints=(
        # no key; 600 requests a minute per IP, 503 past it (the API's
        # rate-limiting guide): two connections at most, as for Normattiva
        Endpoint(transport=Transport.HTTPS, url=NEURIS_URL, max_conns=2),
    ),
    inventory=_neuris_listing(),
    # bulk first (06 §6.2): the daily snapshot writes a pass's manifestation
    # zips when the pass has enough of them to fetch; the JSON, and any zip
    # it does not hold at the listing's generation date, per law; and
    # records-vs-origin per law from the API (app/acquire/neuris_snapshot.py)
    unit_fetcher=_neuris_snapshot(),
    # a manifestation zip and the expression's JSON, side by side under the
    # expression's ELI (app/acquire/neuris_listing.py)
    layout="container-files",
    # ...so a document is that directory: the Library counts fetched documents
    docs_by_leaf_dir=True,
    filters=("eli/*.zip", "eli/*.json"),
    checksums=ChecksumSource(kind="none"),       # none published
    # the delta is the listing compared with what is held, by path; the
    # changelog's `changed` stamps a held path for a fetch again
    delta=DeltaSpec(mode="full-resync"),
    etiquette=RateLimit(max_conns=2),
    profiles={
        # the acts of one recent year of the Gazette: a few hundred files
        "demo": Filter(include=("eli/bund/bgbl-1/2024/*",)),
        "full": Filter(),
    },
    profile_labels={
        "demo": "the federal acts of the Bundesgesetzblatt I of 2024, every expression NeuRIS lists",
        "full": "every expression of federal law NeuRIS lists, each with its annexes",
    },
    # § 5 UrhG: laws and ordinances are official works without copyright;
    # NeuRIS states no data licence (legal-fr-de-eu.md §3.6). No terms text
    # to acknowledge — the plugin's docstring says what is owed.
    license_class=LicenseClass.GREEN,
)


# ---- EUR-Lex (docs/notes/legal-fr-de-eu.md §4, §7.1; app/plugins/eurlex) ----

#: the 24 official languages, each a slice the origin delivers whole: its
#: own profile, so a node fetches only the languages its file lists in
#: `slices` (legal-collections-nemotron.md, "EU languages")
_EURLEX_LANGUAGES = ("bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr", "ga", "hr", "hu",
                     "it", "lt", "lv", "mt", "nl", "pl", "pt", "ro", "sk", "sl", "sv")


EURLEX_SPEC = AcquisitionSpec(
    source_id="eurlex",
    transport=Transport.HTTPS,
    endpoints=(
        # Cellar: no authentication, no published limit; fewer than five in
        # flight and backing off on 429/503 is the practice reported (§4.1):
        # four, paced by the transfer manager (2026-11-16: two gave 582 units
        # an hour on EUR-Lex4's 10,246 the dump lacks whole, ~17.6 h, at
        # 0.1 MB/s — the requests' latency, not the bandwidth)
        Endpoint(transport=Transport.HTTPS, url="https://publications.europa.eu", max_conns=4),
    ),
    # one listed file — the unit's notice, its completion mark — is one
    # document: a version of an act in one language
    layout="one-file-per-doc",
    # parser 4: the history slice's units are under `history/lang=<l>/`
    filters=("lang=*", "history/lang=*"),
    checksums=ChecksumSource(kind="none"),      # none published; blake2 always applies
    # the SPARQL inventory compared with what is held, by each work's last
    # modification (app/acquire/cellar.py)
    delta=DeltaSpec(mode="full-resync"),
    etiquette=RateLimit(max_conns=4),
    profiles={
        **{lang: Filter(include=(f"lang={lang}/*",)) for lang in _EURLEX_LANGUAGES},
        # parser 4 (operator, 2026-11-15: "Add history as a download and
        # embedding option"): a language's history, held or not
        **{f"history-{lang}": Filter(include=(f"history/lang={lang}/*",)) for lang in _EURLEX_LANGUAGES},
        "all": Filter(),
    },
    profile_mode="additive",
    slice_profiles={**{f"lang={lang}": lang for lang in _EURLEX_LANGUAGES},
                    **{f"history/lang={lang}": f"history-{lang}" for lang in _EURLEX_LANGUAGES}},
    inventory=cellar.INVENTORY,
    unit_fetcher=cellar.UNITS,
    profile_labels={**{lang: f"every act and consolidated version in Formex, language {lang}"
                       for lang in _EURLEX_LANGUAGES},
                    **{f"history-{lang}": f"the history of language {lang}: consolidated versions and "
                                          f"acts not in force (parser 4)" for lang in _EURLEX_LANGUAGES},
                    "all": "every language"},
    # YELLOW (operator, 2026-11-08, A): CC BY 4.0's attribution is a condition
    # (04 §4.4); the terms are the legal notice verbatim (app/plugins/eurlex/TERMS.txt)
    license_class=LicenseClass.YELLOW,    # CC BY 4.0 content, CC0 metadata (Decision 2011/833/EU)
    terms_text_path=Path(__file__).parent.parent / "plugins" / "eurlex" / "TERMS.txt",
)


# ---- The Met's Open Access (docs/notes/image-collections.md §8–§12; app/plugins/met) ----

MET_SPEC = AcquisitionSpec(
    source_id="met",
    transport=Transport.HTTPS,
    endpoints=(
        # the collection API: no key; "Please limit request rate to 80
        # requests per second" (metmuseum.github.io). The rate between unit
        # starts is FOUND by AIMD (etiquette below), from 4 a second
        Endpoint(transport=Transport.HTTPS, url=met.API_URL, max_conns=80),
    ),
    # the bulk (MetObjects.csv) first, then every object the API lists
    inventory=met.LISTING,
    # an object = its API JSON (the completion mark, last) and its images
    unit_fetcher=met.UNITS,
    layout="one-file-per-doc",
    filters=(met.CSV_PATH, "objects/*"),
    checksums=ChecksumSource(kind="none"),       # none published; IIS's ETag is no content hash
    delta=DeltaSpec(mode="full-resync"),
    # GENTLE (München, 2026-11-30): at 4 connections and 0.05 s the API saw
    # ~20 object GETs a second, and Imperva refused the node outright within
    # minutes (43,796 units). Two connections, a unit started every 0.25 s:
    # at most 4 object GETs a second, a twentieth of the Met's own 80. A 403
    # or 429 is the origin REFUSING US: the unit deferred, the endpoint
    # cooled down 30 minutes (or its Retry-After), never an error (spec.py)
    # THE RATE FOUND, not guessed (Architecture, 2026-11-30; app/acquire/
    # aimd.py): 4 a second to start, +1 a second every 10 minutes without a
    # refusal, halved on one, never above the Met's own 80, kept across
    # passes. Eight connections, so the found rate and not the sockets bounds
    # it; the images ride inside each unit, under the bandwidth budget.
    # MEASURED (München, 2026-12-01): every pass from 4 a second met a 403
    # after 600-900 objects (~0.8 a second on average, then a 30-minute
    # cool-down); one steady client at 0.5 a second, 600 GETs then 60 s, ran
    # 2,400 of 2,400 answered 200 in 80 minutes. The rate is pinned there,
    # start and ceiling both, until a faster one is measured the same way.
    # DECIDED (operator, 2026-12-14, "A. Keep and do not ask anymore, it is
    # the best rate achievable with The Met"): 0.5 a second stands; a faster
    # Met rate is never proposed again
    # CONNECTIONS (operator, 2026-12-04: "increase the number of connections
    # so to have 45 requests per second (30 connections?)"): the Met states a
    # rate, 80 a second, and no connection count, so the origin's bound is
    # one socket per request a second it allows. Without a collection's
    # `[fetch] connections` the node's per_endpoint (4) stands, as before;
    # with one, the file's — as a `trial` first (fetch_settings.py), the
    # first refusal reverting to the 0.5 below
    etiquette=RateLimit(max_conns=80, origin_max_rps=80.0,
                        refusal_statuses=(403, 429), refusal_cool_s=1800.0,
                        # a refusal retried in 10 s, doubling to 5 minutes, then every
                        # 5 minutes; the pace never below 0.5 (operator, 2026-12-01)
                        refusal_backoff_base_s=10.0, refusal_backoff_cap_s=300.0, aimd_min_rps=0.5,
                        aimd_start_rps=0.5, aimd_max_rps=0.5, aimd_step_rps=1.0,
                        aimd_every_s=600.0),
    profiles={
        # the first thousand object ids: a few hundred images
        "demo": Filter(include=(met.CSV_PATH, "objects/0000/*")),
        "full": Filter(),
    },
    profile_labels={
        "demo": "the Open Access CSV and the objects numbered below 1,000, with their images",
        "full": "every object the Met's API lists, with every image it names, the small ones too "
                "(~0.86 TB: 0.84 TB of originals counted 2026-11-28, ~21 GB of primaryImageSmall)",
    },
    # 843 GB of originals (counted 2026-11-28) + the small renditions: 79,416 B
    # on average over the read set's 16 (their bytes ARE primaryImageSmall),
    # × ~261,810 objects with a primary image (52 % of 503,480) ≈ 20.8 GB
    estimated_bytes={"full": 864_000_000_000},
    # CC0: the data (the CSV's LICENSE) and the public-domain images
    # (metmuseum.org's Open Access policy); each object's own
    # `isPublicDomain` and `rightsAndReproduction` are kept in its record
    license_class=LicenseClass.GREEN,
)

# ---- The Louvre's collections (docs/notes/louvre.md; app/plugins/louvre) ----

LOUVRE_SPEC = AcquisitionSpec(
    source_id="louvre",
    transport=Transport.HTTPS,
    endpoints=(Endpoint(transport=Transport.HTTPS, url=louvre.SITE, max_conns=4),),
    # the sitemap's 26 parts, in full every pass (no bulk: the CSV export is
    # barred by robots.txt); one unit per object, its lastmod the gate
    inventory=louvre.LISTING,
    unit_fetcher=louvre.UNITS,
    layout="one-file-per-doc",
    filters=("objects/*",),
    checksums=ChecksumSource(kind="none"),        # none published
    delta=DeltaSpec(mode="full-resync"),
    # THE LOUVRE STATES NO RATE (robots.txt: no Crawl-delay; measured
    # 2026-12-11: ~1.1 s an object JSON, cache-control public max-age=3600).
    # The rate is FOUND (app/acquire/aimd.py) from one object a second, +0.5
    # every 10 minutes without a refusal, halved on one, never above 4; a
    # 403 or 429 is the origin refusing us: deferred, its Retry-After honoured,
    # retried in 10 s doubling to 5 minutes (as the Met's)
    etiquette=RateLimit(max_conns=4, refusal_statuses=(403, 429), refusal_cool_s=1800.0,
                        refusal_backoff_base_s=10.0, refusal_backoff_cap_s=300.0,
                        aimd_min_rps=0.5, aimd_start_rps=1.0, aimd_max_rps=4.0, aimd_step_rps=0.5,
                        aimd_every_s=600.0),
    profiles={
        # the first thousand arks: cl010000000 … cl010000999
        "demo": Filter(include=("objects/cl010000/*",)),
        "full": Filter(),
    },
    # MEASURED 2026-12-11 on the demo (tools/measure/louvre_demo_pass.py, the
    # real unit, cl010000000…999): 710 notices served (287 not, 3 deferred),
    # 2,734,259 B of notices; 1,355 pictures and 1,352 thumbnails named,
    # 1,329 + 1,326 held, 316,659,278 + 37,900,471 B; 52 withheld (a
    # protected work), none over 1500 px, none absent. 503,230 B an object,
    # × ~520,000 listed ≈ 262 GB: EXTRAPOLATED from those 710, the earliest
    # arks — a figure to replace with the first full pass's count
    profile_labels={
        "demo": "the first thousand objects the Louvre numbers (cl010000…): 710 notices and the "
                "Louvre's own pictures of them, ~357 MB (measured)",
        "full": "every object the Louvre's sitemap lists (~520,000), its notice and the Louvre's own "
                "pictures of the works out of copyright (~262 GB, extrapolated from the demo)",
    },
    estimated_bytes={"demo": 357_294_008, "full": 262_000_000_000},
    # YELLOW: the notices are Licence Ouverte 2.0, whose attribution is a
    # condition (04 §4.4); the pictures are under the CGU and origin-only.
    # TERMS.txt carries both texts under one acknowledgement
    license_class=LicenseClass.YELLOW,
    terms_text_path=Path(__file__).parent.parent / "plugins" / "louvre" / "TERMS.txt",
)

#: a repository's tree at a commit (docs/06 §6.8). The plugin names no
#: repository: each collection's Codex does (`origin.spec.url`, `filters` the
#: ref it follows), and `git.LISTING.for_collection` puts them in the spec
GIT_SPEC = AcquisitionSpec(
    source_id="git",
    transport=Transport.HTTPS,
    endpoints=(Endpoint(transport=Transport.HTTPS, url=git.API, max_conns=1),),
    inventory=git.LISTING,
    unit_fetcher=git.UNITS,
    layout="single-file",
    filters=("refs/heads/main",),
    # git's own objects verify themselves: every object's id is its hash
    checksums=ChecksumSource(kind="none"),
    delta=DeltaSpec(mode="git-commits"),
    etiquette=RateLimit(max_conns=1),
    profiles={"full": Filter()},
    profile_labels={"full": "the repository's objects: the followed ref's commit, its tree and its "
                            "whole history"},
    # yellow whatever the licence (06 §6.8); the terms are each repository's
    # own LICENSE, which the recipe names (`license.terms_path`, landed by
    # `git.land_terms`), so the plugin ships none
    license_class=LicenseClass.YELLOW,
)


# ---- Internet Culturale (docs/notes/internetculturale-collection.md) ----

#: ICCU's OAI-PMH repository: every record of the portal, in both of its
#: formats (operator, 2026-12-26: "Harvest both formats"). MEASURED that day:
#: 1,278,645 records, 100 a page, so 12,787 pages a format; the resumption
#: token states its offset, and offsets up to the last page answered. The
#: token's third field is the set, "." for all of them
INTERNETCULTURALE_OAI = OaiHarvest(
    prefixes=("mag", "pico"),
    token_form="{from_}!9999-12-31T23:59:59Z!.!{offset}!{prefix}",
    since_always="0001-01-01T00:00:00Z")

INTERNETCULTURALE_SPEC = AcquisitionSpec(
    source_id="internetculturale",
    transport=Transport.HTTPS,
    endpoints=(Endpoint(transport=Transport.HTTPS,
                        url="https://www.internetculturale.it/metaoaicat/OAIHandler", max_conns=3),),
    inventory=INTERNETCULTURALE_OAI,
    unit_fetcher=INTERNETCULTURALE_OAI,
    layout="container-files",
    filters=("oai/*",),
    checksums=ChecksumSource(kind="none"),        # none published
    delta=DeltaSpec(mode="full-resync"),
    # ICCU STATES NO RATE (robots.txt: no Crawl-delay; `/metaoaicat` not
    # barred). Asked as fast as three connections go, it answered 75 to 120
    # pages and then reset every new connection for one to three minutes, three
    # times over (2026-12-26, the first full harvest): a steady pace instead
    etiquette=RateLimit(max_conns=3, min_interval_s=1.5,
                        refusal_statuses=(403, 429), refusal_cool_s=1800.0,
                        refusal_backoff_base_s=10.0, refusal_backoff_cap_s=300.0),
    profiles={
        # the first ten pages of each format; a harvest of these alone is
        # never complete, and its pages are the full harvest's own
        "demo": Filter(include=("oai/*/*/00000???.xml.zst",), exclude=("oai/*/*/*/*",)),
        "full": Filter(),
    },
    profile_labels={
        "demo": "the first 1,000 records of the portal, in both of its formats (~15 MB)",
        "full": "every record of the portal, 1.28 million, in both of its formats (~1.7 GB on disk, "
                "estimated from 24 pages; ~26 GB as the origin writes them)",
    },
    # ESTIMATED from 12 pages of each format (2026-12-26): zstd 9, 1.12 GB of
    # `mag` pages and 0.14 GB of `pico` over 12,787 each, and ~0.4 GB of ledger. To be replaced by the first full pass's count
    estimated_bytes={"demo": 20_000_000, "full": 1_700_000_000},
    # YELLOW: BY-NC-SA 3.0 IT, non-commercial (operator, 2026-12-26), stricter
    # than the CC0 the origin gives its metadata; TERMS.txt carries both texts
    license_class=LicenseClass.YELLOW,
    terms_text_path=Path(__file__).parent.parent / "plugins" / "internetculturale" / "TERMS.txt",
)


ACQUIRE_REGISTRY: dict[str, AcquisitionSpec] = {
    "embedded": EMBEDDED_SPEC,
    "eurlex": EURLEX_SPEC,
    "git": GIT_SPEC,
    "gutenberg": GUTENBERG_SPEC,
    "internetculturale": INTERNETCULTURALE_SPEC,
    "legi": LEGI_SPEC,
    "louvre": LOUVRE_SPEC,
    "met": MET_SPEC,
    "neuris": NEURIS_SPEC,
    "normattiva": NORMATTIVA_SPEC,
    "pubmed": PUBMED_SPEC,
    "wikidata": WIKIDATA_SPEC,
    "wikipedia": WIKIPEDIA_SPEC,
    "wikisource": WIKISOURCE_SPEC,
}
