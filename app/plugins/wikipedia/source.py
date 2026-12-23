"""WikipediaSource — CorpusSource over MediaWiki multistream dumps.

The multistream format is why this is tractable at 22 GB: the dump is a
concatenation of independent bz2 streams (~100 pages each), and the sidecar
index (`...-multistream-index.txt.bz2`, lines `offset:page_id:title`) maps
every page to its stream's byte offset. discover() reads ONLY the index;
fetch() decompresses ONLY the one stream a page lives in.

Locator format (plugin-opaque per §2, survives the manifest like pubmed's):
    "<dump path>::<stream start>::<stream end>"    end == 0 → EOF.
and, since parser 5, when the dump run's `page_props` holds rows for the
page, a last segment naming them (page_props.py):
    "…|<page_props path>::<start>::<end>"          decompressed bytes.
That is THIS NODE's locator, in the manifest. A RECORD's `origin` (09 §9.5)
names the page, never its bytes, since parser 6 (locate.py; operator,
2026-11-17, "Choice B"): `<wiki>/pages-articles-multistream.xml.bz2#<page
id>|<wiki>/page_props.sql.gz#<page id>`, read in the run its snapshot names
through the run's own multistream index (stream_index.py) and page_props
table. Parser 5's records named the dated file and the byte range, and
every monthly run moved every line; a collection whose Codex names 5 keeps
reading and writing that form (`WikipediaSourceV5`) until it is re-created.

ONE COLLECTION, WIKIVEC'S LANGUAGES, TWO LAYERS (operator, 2026-09-10 and
2026-09-14; docs/notes/wikipedia-two-layers.md). The native id carries the
language, in wikivec's own numbering, so every wiki of the collection
coexists and a document the pre-embedded archive covers keeps the id its
vectors are keyed by. A page read from a DUMP is numbered above the
archive's whole range, which makes the layer a pure function of the id.

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin (06 §6.4). Wikimedia publishes each wiki as XML dumps (plain and
multistream), Cirrus search dumps, HTML dumps and the live API. Taken:

  * the dated MULTISTREAM `pages-articles-multistream.xml.bz2` with its
    index, and the run's `page_props.sql.gz` (parser 5: the QIDs) — the
    wikitext the origin versions by run; the index makes the dump seekable
    per page, so a record is re-derived from its one stream without
    re-reading the dump. Cirrus and HTML dumps are pre-rendered and lossy
    for our purposes; the API has no dated form a verifier can re-fetch;
  * a record's unit is located BY ITS PAGE (parser 6, 2026-11-17, the
    operator's "Choice B"): its `origin` names the page id in the run-free
    name of each job's file, `<wiki>/pages-articles-multistream.xml.bz2#<id>`
    and `<wiki>/page_props.sql.gz#<id>`, and is read in the run the
    snapshot names (09 §9.4 `origin_run`) through the origin's OWN index of
    that run — the multistream index's `offset:page_id:title` for the
    article's stream, the table's primary key (pp_page) for its rows. The
    page id is the key both are keyed on and the one a page keeps when it
    is moved; the run is the snapshot's to state. So a monthly run changes
    the line of a page that changed and no other, where the dated file and
    byte range (parser 5) changed every line, and re-issued every part, at
    every run (docs/notes/collection-updates.md §6);
  * where the credited pre-embedded archive (wikivec's parquet, layer 1)
    covers an article, its text is read from the archive instead, and
    `extra.source` says per record which of the two it came from
    (`"archive"` or `"dump"`; docs/notes/wikipedia-two-layers.md);
  * figures: Commons' PNG rendition at a fixed width, not the `.svg` (08
    §8.7 refuses SVG; the record's `origin` still locates the `.svg`).

The full reasoning: docs/notes/pack-format.md, "Which origin form, and
why".
"""
import bz2
import hashlib
from array import array
import ipaddress
import json
import os
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from ...format import chunking
from .. import cursor
from app.engines.container_pack import UNREAD
from app.rage import scan
from app.store import derived
from app.engines.backend import OriginForm, Template
from app.engines.keyed_origin import KeyedOrigin
from ..base import (CanonicalDoc, DiscoverState, DocRef, Erasure, LicenseClass,
                    Modality, Mutability, PROTOCOL_VERSION, PrivacyClass, RawDoc)
from . import archive, locate, page_props, wikitext
from . import completion as completion_mod
from .ids import DUMP_BASE, LANG_ORDINAL, decode_native_id, native_id_of  # noqa: F401

_LOCATOR_SEP = "::"
#: what joins a page's own bytes and its page_props unit in a RawDoc, before
#: the unit's length (8 bytes, big-endian) — gutenberg's form for its
#: catalogue entry. Neither an XML page nor the archive's JSON holds a NUL.
#: A page with no unit is its bytes alone: parser 4's `origin_hash`.
_PROPS_MARK = b"\0page_props\0"
# canonical-namespace pages only; everything else is navigation/meta. The
# FALLBACK for a dump whose header names no namespaces: English names only,
# so it let every other wiki's categories and templates through (see
# `namespace_prefixes`, which is what discovery reads)
_SKIP_TITLE = re.compile(
    r"^(File|Image|Category|Template|Wikipedia|Help|Portal|Draft|Module|"
    r"MediaWiki|Special|Talk|User|User talk|Wikipedia talk|Category talk|"
    r"Template talk|File talk|Help talk|Portal talk|Module talk|TimedText|"
    r"Gadget|Topic|Book):")
_DUMP_SUFFIX = "-pages-articles-multistream.xml.bz2"
_INDEX_SUFFIX = "-pages-articles-multistream-index.txt.bz2"
#: index lines of the run before, looked up against this run's pages at once
_GONE_BATCH = 100_000
#: `<namespace key="14" case="first-letter">Kategorie</namespace>` (or the
#: articles' own, `<namespace key="0" … />`) in a dump's <siteinfo>
_NAMESPACE = re.compile(r'<namespace key="(-?\d+)"[^>]*?(?:/>|>([^<]*)</namespace>)')
#: Namespaces besides 0 whose pages ARE articles, per wiki, by KEY (a key
#: never changes; a name can). eswiki's 104, `Anexo`: encyclopedic lists —
#: what enwiki keeps as namespace-0 "List of…" articles (operator,
#: 2026-09-15; 93,184 pages).
_CONTENT_NAMESPACES = {"es": frozenset({"104"})}


def namespace_prefixes(dump: Path, index: Path) -> tuple[str, ...] | None:
    """`"Name:"` for every namespace of this wiki but the articles' (key
    0, and `_CONTENT_NAMESPACES`), in the wiki's OWN names, read from the
    dump's <siteinfo> header —
    the bytes before the first page stream, whose offset the index's first
    line gives. None when there is no such header to read.

    `pages-articles` carries categories, templates, files, portals and
    modules beside the articles, and only the title's prefix says which —
    in the wiki's language. The English list this replaces let
    `Kategorie:`, `Catégorie:`, `Категория:`, `رده:`… through on ten of
    the eleven wikis: 25 % of 440 sampled dump pages (2026-09-15), about
    9 M documents that are not articles."""
    try:
        with bz2.open(index, "rt", encoding="utf-8", errors="replace") as f:
            first = f.readline().split(":", 1)[0]
        if not first.isdigit() or int(first) == 0:
            return None
        with open(dump, "rb") as f:
            head = bz2.decompress(f.read(int(first))).decode("utf-8", errors="replace")
    except (OSError, EOFError, ValueError):
        return None
    articles = {"0"} | _CONTENT_NAMESPACES.get(_lang_of(dump.name), frozenset())
    names = tuple(f"{name}:" for key, name in _NAMESPACE.findall(head)
                  if key not in articles and name)
    return names or None

def is_article(title: str, skip: tuple[str, ...] | None) -> bool:
    """THE ARTICLE RULE, one function for every reader of a run's index: the
    dump pass (`discover`), the deletion signal (`_gone_since`) and parser
    7's `_superseded`, through the stream index's `article` column
    (stream_index.py). A title outside every non-article namespace of its
    wiki (`skip`, `namespace_prefixes`), else outside the English fallback.

    One function because two copies drifted (2026-12-14): `_superseded` asked
    only whether the index listed a page, the dump pass also whether it was an
    article, and 586 archive articles moved since into `Wikipedia:` or
    `Portal:` were degraded for a dump twin no scan would ever list."""
    return not (title.startswith(skip) if skip else _SKIP_TITLE.match(title))


#: the archive layer 1 is read from — its credit, its layer rule, its URLs
ARCHIVE_ID = "upstash-wikipedia-2024-06"


def _archive_prefix() -> str:
    """`<base>/resolve/<revision>/` of the archive, from the platform's
    registry (06 §6.4, §6.6): an address is a changeable fact and lives
    there, beside the keys. Imported lazily — a parse child pays it once."""
    from ...bundles.genesis import ARCHIVES
    a = ARCHIVES[ARCHIVE_ID]
    if not a.revision:
        raise ValueError(f"{ARCHIVE_ID}: the registry pins no revision, and a "
                         f"record cannot be located in a moving `main`")
    return f"{a.base_url}/resolve/{a.revision}/"


def props_segment(locator: str) -> tuple[str, tuple[Path, int, int] | None]:
    """`(the locator without its page_props segment, that segment as
    (file, start, end))` — the segment is None when the page has none."""
    head, sep, last = str(locator).rpartition(archive.SEG_SEP)
    if sep and page_props.is_props_locator(last):
        path, _, tail = last.rpartition(_LOCATOR_SEP)
        path2, _, start = path.rpartition(_LOCATOR_SEP)
        return head, (Path(path2), int(start), int(tail))
    return str(locator), None


def split_locator(locator: str) -> tuple[Path, int, int]:
    """A dump page's (dump, stream start, stream end)."""
    path, _, tail = props_segment(locator)[0].rpartition(_LOCATOR_SEP)
    path2, _, start = path.rpartition(_LOCATOR_SEP)
    return Path(path2), int(start), int(tail)


def _with_props(locator: str, props: Path | None, unit) -> str:
    if props is None or unit is None:
        return locator
    return (f"{locator}{archive.SEG_SEP}{props}{_LOCATOR_SEP}{unit[0]}"
            f"{_LOCATOR_SEP}{unit[1]}")


def _split_raw(data: bytes) -> tuple[bytes, bytes | None]:
    """A RawDoc's bytes back into the page's own and its page_props unit."""
    i = data.find(_PROPS_MARK)
    if i < 0:
        return data, None
    at = i + len(_PROPS_MARK)
    n = int.from_bytes(data[at:at + 8], "big")
    unit = data[at + 8:]
    if len(unit) != n:
        raise ValueError(f"page_props unit of {len(unit)} bytes, {n} declared")
    return data[:i], unit


class _PropsAware:
    """The archive's discovery cursor, answering for each shard's language's
    page_props file as well: a shard is unchanged only while that file is,
    so a new page_props re-signs every article of its language."""

    def __init__(self, progress, root: Path, props_of: dict[str, Path]):
        self.progress, self.root, self.props_of = progress, root, props_of
        self._shard_same: tuple[Path, bool] | None = None
        self._verified: set[Path] = set()     # page_props tables verified this scan

    def _props(self, shard: Path) -> Path | None:
        lang = archive.lang_of_shard(shard.relative_to(self.root))
        return self.props_of.get(lang) if lang else None

    def unchanged(self, shard: Path) -> bool:
        props = self._props(shard)
        same = self.progress.unchanged(shard)
        self._shard_same = (shard, same)
        return same and (props is None or self.progress.unchanged(props))

    def moved(self, shard: Path) -> bool:
        """The cursor's word (`Progress.moved`) for the shard OR its
        page_props file, whichever `unchanged` found moved: a shard whose own
        bytes were found the same is not reported for its table's sake."""
        props = self._props(shard)
        shard_moved = self._shard_same != (shard, True) and self.progress.moved(shard)
        props_moved = props is not None and self.progress.moved(props)
        if props_moved and props not in self._verified:
            # the table the articles' rows are read with, verified against
            # the bytes that moved before any is fetched (app/engines/container_pack.py,
            # "THE CONTENT RULE"); once a scan, not once a shard
            page_props.ensure(props, self.progress.content(props) or UNREAD)
            self._verified.add(props)
        return shard_moved or props_moved

    def __getattr__(self, name):
        return getattr(self.progress, name)         # stage, flush: the cursor's own


# One-slot stream cache. A multistream chunk holds ~100 pages, and every
# stage walks pages in dump order (discovery order = index order = stream
# order; `pack build` orders by page id, which follows it closely), so the
# next fetch is almost always in the stream just decompressed. Without
# this every page paid its stream's decompression + parse (~1 MB, tens of
# ms) — 100x the work. Keyed on the exact byte range; locked because the
# parallel embed stage fetches from threads.
import threading

#: what to assume a dump's LAST multistream chunk costs: its locator
#: gives end == 0 (runs to end of file), so its size cannot be read off the
#: locator. A chunk is ~1 MB compressed; this only has to be the right
#: ORDER for the balance, never exact.
_LAST_CHUNK_BYTES = 1 << 20

_stream_lock = threading.Lock()
_stream_cache: dict = {}        # (dump, start, end) -> {page_id: the page Element}
_STREAM_SLOTS = 2


def _stream_pages(dump: Path, start: int, end: int) -> "dict[str, ET.Element]":
    # the dump is read stream by stream at random offsets, and the whole of it
    # over a pass: read from its copy on the files cache (ssd3), made once by
    # one sequential copy, not by seeks on tank's spinning disks (app/store/derived.py
    # `staged`; operator 2026-11-15, and 2026-11-17: "use ssd3 for caching
    # wikipedia and wikidata corpus while rebuilding"). The origin itself when
    # the node names no files cache or the cache has no room. The archive's
    # parquet is not staged: a fetch reads only its text columns, a fraction
    # of each file (the vectors' column is most of it), in row-group order.
    dump = derived.staged(Path(dump), log=print)
    # keyed on the file's PHYSICAL identity too (CLAUDE.md: caches key on it):
    # a run deleted from the corpus, or a dump replaced at its path, is never
    # answered from what was read of it before (a stat; a missing file raises)
    st = os.stat(dump)
    key = (str(dump), start, end, st.st_ino, st.st_size, st.st_mtime_ns)
    with _stream_lock:
        hit = _stream_cache.get(key)
        if hit is not None:
            return hit
    with open(dump, "rb") as f:
        f.seek(start)
        blob = f.read((end - start) if end else -1)
    xml = bz2.decompress(blob).decode("utf-8", errors="replace")
    # A stream is a sequence of <page> elements with no root — except the
    # LAST, which the index gives as running to the end of the file: that
    # read takes Wikimedia's separate `</mediawiki>` footer stream too
    # (bz2.decompress joins concatenated streams), and `<pages>…</mediawiki>
    # </pages>` does not parse — every page of the final stream failed
    # (parser 3). Nothing after the last </page> is a page.
    last = xml.rfind("</page>")
    if last != -1:
        xml = xml[: last + len("</page>")]
    root = ET.fromstring(f"<pages>{xml}</pages>")
    # THE ELEMENT, NOT ITS BYTES. A stream holds ~100 pages and a caller wants
    # ONE of them, but this used to serialise every page it held — and
    # `ET.tostring` is the one step of this function with no C accelerator
    # behind it (xml.etree parses in C and serialises in Python), so ~99% of
    # the work was thrown away. The bytes are produced in `page_bytes` for the
    # page actually asked for, by the identical call, so `raw_hash` and
    # `origin_hash` are unchanged — the same move pubmed's reader already made
    # (app/plugins/pubmed/source.py: "byte-identical to the former
    # ET.tostring(root[index]) — pinned by tests"), pinned here the same way.
    pages: dict[str, ET.Element] = {}
    for page in root:
        pid = page.findtext("id")
        if pid:
            pages[pid] = page
    with _stream_lock:
        # TWO slots, the oldest out: streams are read sequentially, and the
        # scan of a new dump run reads each page's stream in the new run and
        # in the run before it (discovery `_held_hash`) — one slot would
        # decompress both streams again for every page
        while len(_stream_cache) >= _STREAM_SLOTS:
            _stream_cache.pop(next(iter(_stream_cache)))
        _stream_cache[key] = pages
    return pages


def page_bytes(page: ET.Element) -> bytes:
    """One page as ElementTree re-writes it — what `origin_hash` is over."""
    return ET.tostring(page, encoding="unicode").encode("utf-8")


def item_of(locator: str, native_id: int) -> str | None:
    """The page's Wikidata item AS ITS RECORD HOLDS IT (`extra.wikidata`,
    page_props' `wikibase_item`; parser 5), read from the page_props unit its
    manifest locator names — the bytes `fetch` appends — without reading the
    page: None when the locator names no unit or the unit no item. A unit
    that is not where the locator says raises, as `fetch` does (2026-11-17:
    the `gutenberg-editions` method, app/hold/gutenberg_editions.py)."""
    _, seg = props_segment(locator)
    if seg is None:
        return None
    props, start, end = seg
    page_id = decode_native_id(int(native_id))[1]
    unit = page_props.unit_of(props, page_id)
    if unit is None or (unit[0], unit[1]) != (start, end):
        raise RuntimeError(f"page {page_id}: {props.name} holds "
                           f"{'no rows' if unit is None else f'[{unit[0]}, {unit[1]})'} for it, the "
                           f"locator [{start}, {end})")
    return page_props.fields_of(unit[2]).get("wikidata")


def redirect_of(locator: str, native_id: int) -> str | None:
    """The title a REDIRECT page points at, as its record holds it — the
    dump's `<redirect title>` (`extra.redirect_to`), else its wikitext's
    target (`redirect_target`) less the `#fragment` — read from the page's
    own stream in the local dump; None for an article, and for an archive
    row (layer 1 holds articles only). The `parse` rule: a page is a
    redirect when its text says `#REDIRECT` or the dump marks it."""
    body, _ = props_segment(locator)
    if archive.is_archive_locator(body):
        return None
    page_id = decode_native_id(int(native_id))[1]
    dump, start, end = split_locator(body)
    page = _stream_pages(dump, start, end).get(str(page_id))
    if page is None:
        raise RuntimeError(f"page {native_id} not found in its stream ({locator})")
    text = page.findtext("revision/text") or ""
    mark = page.find("redirect")
    if mark is None and not wikitext.is_redirect(text):
        return None
    to = (mark.get("title") or "") if mark is not None else ""
    if not to.strip():
        m = re.search(r"\[\[([^\]|]+)", text)
        to = m.group(1).split("#", 1)[0] if m else ""
    return to.strip() or None


_NOT_AVAILABLE = "not available"


def _editor(rev) -> dict | str:
    """The revision's contributor: `{username, id}` when disclosed, "not
    available" when the edit is anonymous (an <ip>) or the contributor is
    suppressed (`deleted="deleted"`). The IP is read by nothing."""
    c = rev.find("contributor") if rev is not None else None
    if c is None or c.get("deleted") or c.find("ip") is not None:
        return _NOT_AVAILABLE
    name = (c.findtext("username") or "").strip()
    if not name:
        return _NOT_AVAILABLE
    uid = (c.findtext("id") or "").strip()
    return {"username": name, **({"id": uid} if uid else {})}


#: a run of the characters an IPv4 or IPv6 address is written with;
#: `ipaddress` decides whether it is one ("12:30" and "added" are not)
_IP_RUN = re.compile(r"[0-9A-Fa-f.:]{3,}")


def _redact_ips(text: str) -> str:
    """Every IP address in `text` → "not available". A run is tried whole
    and with a leading `:` / trailing `.` trimmed: `[[User talk:212.…|talk]]`
    runs the namespace's colon into the address."""
    def one(m: re.Match) -> str:
        tok = m.group(0)
        if "." not in tok and ":" not in tok:
            return tok
        for lead in (0, len(tok) - len(tok.lstrip(".:"))):
            for trail in (len(tok), len(tok.rstrip(".:"))):
                try:
                    ipaddress.ip_address(tok[lead:trail])
                except ValueError:
                    continue
                return tok[:lead] + _NOT_AVAILABLE + tok[trail:]
        return tok
    return _IP_RUN.sub(one, text)


def _comment(rev) -> str:
    """The edit summary, or "not available" when it was suppressed. An IP
    address IN it is discarded too: a revert's summary names the anonymous
    editor it reverted to ("…to last version by <IP>", simplewiki sample)
    — the operator's rule is that an anonymous editor's IP is not kept,
    wherever the dump writes it."""
    el = rev.find("comment") if rev is not None else None
    if el is None:
        return ""
    if el.get("deleted"):
        return _NOT_AVAILABLE
    return _redact_ips((el.text or "").strip())


def _lang_of(dump_name: str) -> str:
    """"enwiki-latest-…" → "en". "simplewiki-…" → "simple", which is not
    one of the collection's languages and is refused at discovery (it used
    to read as "en" and collide with enwiki's page ids)."""
    wiki = dump_name.split("-")[0]
    return wiki[:-4] if wiki.endswith("wiki") else wiki


#: the id scheme (language, page, source) lives in `ids.py`; the archive's
#: reading in `archive.py` — docs/notes/wikipedia-two-layers.md


class WikipediaSource:
    source_id = "wikipedia"
    license_class = LicenseClass.YELLOW     # CC BY-SA: attribution + share-alike
    # 06 §6.1's corpus credit — and here the licence does compel it. The
    # authors are the contributors, not the Wikimedia Foundation, which
    # hosts rather than writes.
    corpus_provider = "Wikipedia contributors"
    corpus_license = "CC-BY-SA-4.0"
    corpus_attribution = "Wikipedia contributors, CC BY-SA 4.0"
    privacy_class = PrivacyClass.PUBLIC
    chunking_profile = "wiki"
    #: the parse pool's estimate of a part, per row, by kind
    #: (app/engines/parallel.py `peak_per_row`): a row's `size` is its shard's,
    #: so no PARSE_PEAK_PER_BYTE reads off it, and every part reserved
    #: UNDECLARED_PART_PEAK_BYTES, 1.1 GiB — two parts fitted beside the
    #: worker, five of seven children idle (München, 2026-12-23). MEASURED the
    #: same day (München, tools/measure/parse_peak, each in a 4 GiB container
    #: of its own): `metadata` of the three largest of 487,941 pending pages
    #: (253,706 / 238,815 / 209,595 bytes) and two median ones rose the
    #: process's VmHWM by 0, 651,264, 0, 0 and 0 bytes over a plugin-loaded
    #: child's 90-98 MB — the largest, rounded up to 1 MiB. A part adds the
    #: read cache its reads may fill (`row_part_peak`). The other kinds are
    #: not measured: they reserve the undeclared figure
    PARSE_PEAK_PER_ROW = {"metadata": 1 << 20}
    # The one source here that revises in place, indefinitely, and
    # the reason content-defined chunking exists in this codebase.
    mutability = Mutability.MUTABLE
    #: app/engines/backend.py: a page is a bz2 stream of the multistream dump or a row
    #: range of the archive's shards; page_props is a SQL dump read from its pack
    backend = (OriginForm("the pages-articles multistream dump", Template.MEMBER),
               OriginForm("the page_props SQL dump", Template.CONTAINER_PACK, ("wikipedia-page-props",)),
               # parser 6: a page's origin is read in a run through the run's own
               # index, a bz2 text no lookup can seek — its table (stream_index.py)
               OriginForm("the multistream index", Template.CONTAINER_PACK, ("wikipedia-stream-index",)),
               OriginForm("the pre-embedded archive's Parquet shards", Template.MEMBER))
    protocol_version = PROTOCOL_VERSION
    #: 2 since 2026-09-12: promise 9. Version 1 published the prose and
    #: nothing else, so an article's categories, citations, infobox,
    #: short description and apparatus were all discarded by
    #: `strip_code`. Invariant 3 — bumped explicitly. Free to take: this
    #: is not a configured collection on any node, so no records exist to
    #: fork. See docs/notes/origin-fidelity-audit.md.
    #: 3 since 2026-09-14: the operator's decisions (`date` = the revision's
    #: date, the full timestamp kept; a disclosed contributor kept, an
    #: anonymous one "not available" with its IP discarded; everything else
    #: the dump carries kept), the field map over 3,052 real pages, and three
    #: defects: `lang` lost through the pipeline's DocRef, the dump's last
    #: stream unparseable, and the prose leaking image options, categories,
    #: interlanguage links and magic words while dropping quotations, math
    #: and the value of inline templates. Still free: no collection exists.
    #: 4 the same evening: the native id carries the language (wikivec's
    #: numbering) so the collection holds all of wikivec's languages, and
    #: `extra.page_id` keeps the Wikipedia page id the id no longer is.
    #: 5 since 2026-10-18 (operator: the QIDs, from the source): every
    #: record, of either layer, holds its page's rows of the dump run's
    #: `page_props` — the Wikidata item in `extra.wikidata`, every other
    #: property in `extra.page_props` — and `origin_hash` covers them beside
    #: the page, as gutenberg's covers its catalogue entry. Title and
    #: sections do not move, so neither does a chunk (02 §2.4 A1d;
    #: docs/notes/wikipedia-qids.md).
    #: 6 since 2026-11-17 (operator: "Choice B"): a record's `origin` names its
    #: PAGE, `<wiki>/pages-articles-multistream.xml.bz2#<page id>` and
    #: `<wiki>/page_props.sql.gz#<page id>`, resolved in the snapshot's run
    #: through the run's own index (locate.py; 09 §9.5 amended), where 5's named
    #: the dated file and byte range. Nothing else in a line moves: title,
    #: sections, extra and both hashes are 5's byte for byte, so a 5 line is
    #: carried with its `origin` rewritten (`carried_origin`; 02 §2.4 A1c;
    #: app/hold/line_carry.py). Parser 5 is kept (`WikipediaSourceV5`) for a
    #: collection whose Codex names it, until it is re-created.
    #: 7 since 2026-12-13 (operator: "Third form", then "Update wikipedia
    #: parser and proceed"; docs/notes/wikipedia-archive-refresh.md). Two
    #: changes, both in what a record holds:
    #:   * a TABLE is written one line per row, each cell named by its column
    #:     ("No.: 61; Governor: J. Caleb Boggs; Took office: 1953"), where 6
    #:     ran every cell together (wikitext.py `_render_rows`); a page with
    #:     no table has 6's bytes (tests/test_wikitext_identity.py);
    #:   * an ARCHIVE article whose page the collection's dump run holds is
    #:     read from that dump, as a layer-2 page (`cdc`, every extra the dump
    #:     gives: infobox, categories, references, revision). The archive's
    #:     June 2024 paragraphs lack all of that, and its tables (invariant 11,
    #:     "we get all the source provides"); its vectors cannot carry, since
    #:     an archive chunk is "<title>\n<paragraph>". Layer 1 keeps only the
    #:     archive articles the run no longer holds (`archive_superseded`).
    #: 6 is kept (`WikipediaSourceV6`) for a collection whose Codex names it.
    PARSER_VERSION = 7
    #: parser 7's tables (wikitext.parse_all `tables`); False is 6's prose
    TABLES = True
    #: parser 7: an archive article whose page the language's dump run holds
    #: is read from the dump, not the archive (`_superseded`)
    ARCHIVE_SUPERSEDED = True
    #: 06 §6.2: the origin keeps its history — every page's earlier revisions stay fetchable by revision id —
    #: so a superseded part version stays checkable and is kept (02 §2.3).
    origin_versions = "history"
    #: 09 §9.5's `origin` is `<dump>#<start>::<end>`: the member is the
    #: stream's byte range, TWO fields (plugin_io.origin_locator). Without
    #: these the record carried the raw `::` locator, which the reparse
    #: could not find, so records-vs-origin reparsed no wikipedia record.
    LOCATOR_SEP = _LOCATOR_SEP
    LOCATOR_MEMBER_FIELDS = 2
    #: a page of the next dump run whose bytes did not change has its stream
    #: and page_props rows elsewhere: its LOCATOR moves and nothing else. The
    #: scan of a new run reads it so (app/engines/discovery.py `_held_hash`: a row
    #: that never recorded a hash is compared by the unit it still names).
    #: Since parser 6 the record line does not move with it — its `origin`
    #: names the page, not the bytes — so the records build takes the held
    #: line as it is, and no longer rewrites an `origin` (02 §2.7, amended
    #: 2026-11-17)
    ORIGIN_MOVES_ALONE = True

    def unit_files(self, locator: str) -> list[str] | None:
        """THE FILES A PAGE IS READ FROM: every segment's (the dump, or the
        archive's parquet, and the page_props unit) — for the held unit's
        ledger (app/engines/scan_share.py `held_hash`), which keys a hash on
        their stat. None where a segment names no absolute file."""
        out = []
        for seg in str(locator).split(archive.SEG_SEP):
            head = seg.rpartition(_LOCATOR_SEP)[0]
            path = head.rpartition(_LOCATOR_SEP)[0]
            if not path or not os.path.isabs(path):
                return None
            out.append(path)
        return out or None

    #: parser 5's records named the run's dated file and byte range, so a
    #: new run re-issued every part; parser 6's name the page (locate.py) and
    #: the update by cadence runs (app/hold/update.py `origin_names_run`:
    #: True on `WikipediaSourceV5`, refused until re-created at 6)
    origin_names_run = False
    #: 09 §9.5 (amended 2026-11-17): from parser 6 a record's `origin` names its
    #: page by the page id, read in the snapshot's run through the run's own
    #: indexes — the origin publishes them, nothing is built but their tables
    #: (app/engines/keyed_origin.py; locate.py, stream_index.py)
    origin_key = KeyedOrigin(key="page id", built=False, since=6,
                             index="the run's multistream index (offset:page_id:title) and its page_props "
                                   "table (pp_page), Wikimedia's own")
    #: THE UPDATE BY CADENCE (app/hold/update.py; docs/notes/collection-updates.md
    #: §1): the origin's own record that the run a cutoff names is complete —
    #: Wikimedia's dumpstatus.json of each held wiki, `articlesmultistreamdump`
    #: and `pagepropstable` at "done" (completion.py). A plugin that declares
    #: none is not updated by the pass, and the pass says so
    update_completion = completion_mod.DumpStatus()
    #: an archive article that straddles two shards is two pieces, each in
    #: its own file: `origin` locates both, joined the same way
    LOCATOR_SEGMENT_SEP = archive.SEG_SEP
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE        # pages are deleted; the tombstone stays
    native_id_order = "numeric"          # page_id, issued ascending
    default_facets = [
        {"field": "lang", "kind": "flat", "separator": None, "authority": None},
    ]
    #: ONE collection, two layers (docs/notes/wikipedia-two-layers.md, 06
    #: §6.3): the archive's articles in the archive's own cut, so its
    #: vectors attach one to one; every dump-read page by content-defined
    #: chunks. Which is which is the archive's coverage in the Codex, over
    #: the id. Versions are the chunkers' own, never literals here.
    default_layers = [
        {"chunker": {"id": chunking.VERBATIM,
                     "version": chunking.chunk_version_for(chunking.VERBATIM), "params": {}},
         "rule": "archive:upstash-wikipedia-2024-06"},
        # 06 §6.3's own Wikipedia example; a piece longer than the space's
        # `ctx` is truncated to it (09 §9.3), never re-cut
        {"chunker": {"id": chunking.CDC,
                     "version": chunking.chunk_version_for(chunking.CDC),
                     "params": {"target": 4000, "min": 1000, "max": 8000}},
         "rule": "default"},
    ]

    def discover(self, state: DiscoverState):
        root = state.corpus_root
        if not root.is_dir():
            return
        from .. import walk
        dumps = walk.files(root, f"*{_DUMP_SUFFIX}")   # through links (walk.py)
        # THE CURRENT RUN ONLY. Dated dumps coexist in one corpus by design
        # (acquire/specs.py `_wiki_files`), and the node keeps the legacy
        # `latest/` beside them: two dumps of one wiki mint the same ids, and
        # every scan would flip each page between them. A collection reads
        # `<wiki>/<run>/` of the run it holds now and nothing else — the
        # Codex's first run, then each later one an update moves it to
        # (`state.snapshot` is app/hold/origin_run.py's `current_run`; 02
        # §2.7, amended 2026-11-17)
        pin = getattr(state, "snapshot", None)
        if pin:
            dumps = [d for d in dumps if d.parent.name == pin]
        # EACH LANGUAGE'S page_props, the dump run's own (parser 5): what both
        # layers' records take their QIDs from. A language with two dumps (an
        # unpinned corpus) names none — the dump pass refuses its second.
        runs: dict[str, list[Path]] = {}
        for d in dumps:
            runs.setdefault(_lang_of(d.name), []).append(page_props.props_path_of(d))
        props_of = {lang: ps[0] for lang, ps in runs.items() if len(ps) == 1}
        if pin:
            # an archive language whose pinned dump is not on disk still has its
            # run's page_props where acquisition puts it
            for lang in LANG_ORDINAL:
                if lang not in runs:
                    w = f"{lang}wiki"
                    props_of[lang] = root / w / pin / f"{w}-{pin}{page_props.SUFFIX}"
        # LAYER 1's SOURCE FIRST: the pre-embedded archive's articles, under
        # its own ids. `covered` is every page the archive holds, whatever
        # the scan cursor skips, so the dump pass below never mints a second
        # document for one of them.
        covered = archive.covered_articles(root, state.state_dir)
        # A language whose page_props is not on disk waits — deferred, never an
        # error on its documents: its records cannot be made whole yet
        for lang in sorted(covered):
            if not (lang in props_of and props_of[lang].is_file()):
                want = props_of.get(lang)
                yield DocRef(source_id=self.source_id, native_id=f"{lang}-page_props",
                             locator=str(want or root), scope="container",
                             error=(f"the archive's {lang} articles wait for their dump run's "
                                    f"page_props ({want.name if want else 'no single dump run'})"))
        ready = {lang for lang, p in props_of.items() if p.is_file()}
        readers: dict[str, object] = {}

        superseded = self._superseded(dumps)

        def make_ref(pending: dict, lang: str) -> DocRef | None:
            if superseded(lang, pending.get("article")):
                return None         # parser 7: read from the dump, below
            if lang not in readers:
                readers[lang] = page_props.reader(props_of[lang])
            return self._archive_ref(pending, lang, props_of[lang], readers[lang])
        a_progress = cursor.Progress(state, f"{self.source_id}-archive")
        yield from archive.discover_articles(
            state, self.source_id, _PropsAware(a_progress, root, props_of), make_ref,
            ready=lambda lang: lang in ready)
        for lang in sorted(ready & set(covered)):
            a_progress.stage(props_of[lang])
        a_progress.flush()
        readers.clear()
        # THE SCAN UNIT, and its bound: a dump's streams, by position (`resume_at`, cursor.POSITION_EVERY refs); an archive shard (above), one parquet file
        progress = cursor.Progress(state, self.source_id)
        seen_wikis: set[str] = set()
        # EVERY WIKI OF THE COLLECTION, apart by id (06 §6.1: refuse a
        # collision rather than trust it). A page id is unique only within
        # its wiki, and the native id now carries the wiki's language
        # (`native_id_of`), so two dumps can no longer share a uid — the
        # refusal of a second language that stood here (a page-id-only id
        # let the second overwrite the first, silently) is no longer needed.
        # A wiki outside the collection's languages — simplewiki included,
        # which used to pass as "en" — has no number, and is reported.
        for dump in dumps:
            if _lang_of(dump.name) not in LANG_ORDINAL:
                yield DocRef(source_id=self.source_id, native_id=dump.name,
                             locator=str(dump), scope="container",
                             error=(f"{dump.name}: {_lang_of(dump.name)!r} is not "
                                    f"one of the collection's languages "
                                    f"({', '.join(LANG_ORDINAL)})"))
                continue
            wiki = dump.name.split("-")[0]
            if wiki in seen_wikis:
                # 06 §6.1: refuse a collision rather than trust it — an
                # unpinned corpus holding two dumps of one wiki
                yield DocRef(source_id=self.source_id, native_id=dump.name,
                             locator=str(dump), scope="container",
                             error=(f"{dump.name}: a second {wiki} dump in the corpus; "
                                    f"pin one snapshot (the collection's `snapshot`)"))
                continue
            seen_wikis.add(wiki)
            index = dump.with_name(dump.name.replace(_DUMP_SUFFIX, _INDEX_SUFFIX))
            if not index.is_file():
                yield DocRef(source_id=self.source_id, native_id=dump.name,
                             locator=str(dump), scope="container",
                             error=f"multistream index missing for {dump.name}")
                continue
            props = page_props.props_path_of(dump)
            if not props.is_file():
                yield DocRef(source_id=self.source_id, native_id=dump.name,
                             locator=str(dump), scope="container",
                             error=f"{props.name} missing: {dump.name}'s pages wait for it")
                continue
            if progress.unchanged(dump) and progress.unchanged(index) \
                    and progress.unchanged(props):
                continue     # already enumerated at this (mtime, size)
            # THE SIGNATURE COVERS THE page_props FILE TOO: a record holds its
            # rows, so a new table must rebuild it (tests/origin_coverage.py)
            sig = tuple(scan.stamp(dump, props))
            # the cursor's word to the gate (DocRef.look): any of the three
            # files the dump's records are read from
            props_moved = progress.moved(props)
            look = progress.moved(dump) or progress.moved(index) or props_moved
            # a page_props table built before the bytes that moved is not
            # read (app/engines/container_pack.py, "THE CONTENT RULE")
            unit_of = page_props.reader(
                props, (progress.content(props) or UNREAD) if props_moved else None)
            lang = _lang_of(dump.name)
            # articles only, by THIS wiki's own namespace names
            skip = namespace_prefixes(dump, index)
            # group index lines by stream offset so each page knows its
            # stream's end (= the next distinct offset)
            pending: list[tuple[int, str, str]] = []
            last_offset = -1
            # the pages this run holds, for the ones the run before it held
            # and this one does not (`_gone_since`); a run's own pages only
            held = array("q") if pin else None
            # THE SCAN UNIT (cursor.Progress.resume_at): a dump is one
            # language, millions of pages, and an interrupted walk began it
            # again at its first page (operator, 2026-12-09, choice A). The
            # walk resumes at the first stream not committed — the index is
            # still read whole, for `held`, and yields nothing before it
            resume = progress.resume_at(dump, index, props)
            try:
                with bz2.open(index, "rt", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        offset_s, _, rest = line.rstrip("\n").partition(":")
                        page_id, _, title = rest.partition(":")
                        if not offset_s.isdigit() or not page_id.isdigit():
                            continue
                        offset = int(offset_s)
                        if offset != last_offset and pending:
                            yield from self._flush(pending, offset, dump, sig, lang, covered, props, unit_of, look)
                            pending = []
                            # every page of a stream before `offset` is out
                            progress.stage_position(dump, offset)
                        last_offset = offset
                        if not is_article(title, skip):
                            continue
                        if held is not None:
                            held.append(int(page_id))
                        if resume is not None and offset < resume:
                            continue        # committed before the interruption
                        pending.append((offset, page_id, title))
            except Exception as e:  # noqa: BLE001 — truncated/corrupt index: one
                # error ref, never a dead scan (same rule as pubmed containers)
                yield DocRef(source_id=self.source_id, native_id=dump.name,
                             locator=str(dump), scope="container",
                             error=f"unreadable index for {dump.name}: "
                                    f"{type(e).__name__}: {e}"[:200])
                continue
            if pending:
                yield from self._flush(pending, 0, dump, sig, lang, covered, props, unit_of, look)
            if held is not None:
                yield from self._gone_since(dump, pin, lang, held, covered, skip)
            # both files staged together, recorded once the dump's refs are
            # committed (cursor.Progress) — an interrupted scan resumes here
            progress.stage(dump)
            progress.stage(index)
            progress.stage(props)
        progress.flush()

    def _gone_since(self, dump: Path, run: str, lang: str, held, covered, skip):
        """06 §6.1's DELETION SIGNAL for a dated-dump origin: every article
        the run BEFORE this one held and this run does not (deleted on the
        wiki, or moved out of its articles' namespaces), as a `deleted` ref,
        reason `withdrawn` (09 §9.4: "the origin no longer supplies it"). The
        collection follows its runs (02 §2.7, amended 2026-11-17), so a page
        the new run lacks leaves every index and the next snapshot — it is
        never built again from the old run's files, which go once that
        snapshot is published (06 §6.2). The run before is the newest
        `<wiki>/<YYYYMMDD>/` older than `run` whose index is on disk; none
        (a collection's first run, or the old run already deleted): no
        signal. Its index is read once, when this run's dump is enumerated
        (the scan cursor skips it after)."""
        import numpy as np

        from app.rage import gone as rage_gone      # RAGE's deletion signal (app/rage/gone.py)
        wiki = dump.name.split("-")[0]
        prev = rage_gone.previous_run(dump.parent.parent, run,
                                      lambda r: (dump.parent.parent / r / f"{wiki}-{r}{_INDEX_SUFFIX}").is_file())
        if prev is None:
            return
        prev_index = dump.parent.parent / prev / f"{wiki}-{prev}{_INDEX_SUFFIX}"
        locator = str(prev_index.parent / f"{wiki}-{prev}{_DUMP_SUFFIX}")
        now = np.unique(np.frombuffer(held, dtype=np.int64)) if len(held) else np.zeros(0, np.int64)

        def gone(batch: list[tuple[int, str]]):
            # one vectorised lookup per batch: a Python call per index line
            # was most of the pass (enwiki's index is ~23 M lines)
            ids = np.fromiter((p for p, _ in batch), dtype=np.int64, count=len(batch))
            at = np.searchsorted(now, ids)
            there = (at < len(now)) & (now[np.minimum(at, max(len(now) - 1, 0))] == ids) \
                if len(now) else np.zeros(len(ids), dtype=bool)
            for k in np.flatnonzero(~there):
                pid, title = batch[int(k)]
                if self._covered_here(covered, lang, pid):
                    continue
                yield rage_gone.withdrawn(self.source_id, str(native_id_of(lang, pid)), locator, origin=wiki,
                                          run=run, before=prev, what=f"page {pid}",
                                          extra={"lang": lang, "title": title})
        try:
            batch: list[tuple[int, str]] = []
            with bz2.open(prev_index, "rt", encoding="utf-8", errors="replace") as f:
                for line in f:
                    _offset, _, rest = line.rstrip("\n").partition(":")
                    page_id, _, title = rest.partition(":")
                    if not page_id.isdigit():
                        continue
                    if not is_article(title, skip):
                        continue
                    batch.append((int(page_id), title))
                    if len(batch) >= _GONE_BATCH:
                        yield from gone(batch)
                        batch = []
            if batch:
                yield from gone(batch)
        except (OSError, EOFError, ValueError) as e:
            # the old run's index unreadable: nothing is withdrawn on its word
            yield rage_gone.unreadable(self.source_id, prev_index.name, str(prev_index), run=run, units="pages",
                                       e=e)

    def _superseded(self, dumps):
        """`(lang, page id) -> bool`: parser 7's rule, True for an archive
        article whose page the language's dump run lists AS AN ARTICLE — the
        page the dump pass reads, so it is read from that dump. The run's own
        multistream index answers, through its lookup table (stream_index.py,
        derived data, built once a run) and its `article` column, which is
        `is_article` on the index's title: the dump pass's own rule, so a page
        is superseded exactly when the dump pass lists its twin. A page the
        run moved out of the articles (`Wikipedia:`, `Portal:`, `Draft:`) is
        one the run no longer holds as an article: it stays in layer 1. False
        always at parser 6, and for a language with no single dump here."""
        if not self.ARCHIVE_SUPERSEDED:
            return lambda lang, page: False
        from . import stream_index
        index_of: dict[str, Path] = {}
        twice: set[str] = set()
        for d in dumps:
            lang = _lang_of(d.name)
            if lang in index_of:
                twice.add(lang)     # an unpinned corpus: the dump pass refuses it
            index_of[lang] = d.with_name(d.name.replace(_DUMP_SUFFIX, _INDEX_SUFFIX))
        packs: dict[str, Path | None] = {}
        # asked from several threads (tools/wikipedia_supersede.py reads its
        # windows in parallel): a language's pack is ensured once, by the
        # first to ask; the others wait for it, other languages do not
        locks = {lang: threading.Lock() for lang in index_of}

        def superseded(lang: str, page) -> bool:
            if lang in twice or lang not in index_of:
                return False
            try:
                page_id = int(page)
            except (TypeError, ValueError):
                return False
            if lang not in packs:
                with locks[lang]:
                    if lang not in packs:
                        index = index_of[lang]
                        packs[lang] = stream_index.ensure(index) if index.is_file() else None
            pack = packs[lang]
            return pack is not None and stream_index.article(pack, page_id)
        return superseded

    def _covered_here(self, covered, lang: str, page_id: int) -> bool:
        """A dump page the archive's layer reads instead (parser 6); never at
        parser 7, where every page of a dump run is read from it."""
        return not self.ARCHIVE_SUPERSEDED and archive.covers(covered, lang, page_id)

    def _flush(self, pending, end_offset, dump, sig, lang, covered, props, unit_of, look=False):
        for offset, page_id, title in pending:
            if self._covered_here(covered, lang, int(page_id)):
                continue            # layer 1: read from the archive, not here
            locator = f"{dump}{_LOCATOR_SEP}{offset}{_LOCATOR_SEP}{end_offset}"
            yield DocRef(
                source_id=self.source_id, native_id=str(native_id_of(lang, int(page_id))),
                locator=_with_props(locator, props, unit_of(int(page_id))),
                mtime=sig[0], size=sig[1], look=look,
                extra={"title": title, "lang": lang, "page_id": page_id})

    def origin_url_of(self, rel_path: str) -> str | None:
        """06 §6.4 (main 8068727): an archive row is located IN the archive,
        by URL at the revision the registry pins — never by this node's
        path. None for a dump page, which stays relative to `origin.spec`'s
        base. Read by plugin_io through getattr, like LOCATOR_SEP."""
        if not (rel_path.startswith("data/") and rel_path.endswith(".parquet")):
            return None
        return _archive_prefix() + rel_path

    def local_rel_of(self, url: str) -> str | None:
        """`origin_url_of` read back: the archive file's corpus-relative path."""
        prefix = _archive_prefix()
        return url[len(prefix):] if url.startswith(prefix) else None

    # ---- the record's origin, by page (parser 6; locate.py) ------------------

    def origin_of(self, locator: str, native_id, base) -> str:
        """09 §9.5's `origin` for a manifest locator (plugin_io.origin_locator):
        the platform's reading, then each dated piece named by the page —
        a pure function of the two and the document's page id."""
        from app.engines import plugin_io
        if native_id is None:
            raise ValueError("a wikipedia origin names its page (parser 6): the record's native id is "
                             "needed beside its locator")
        return locate.page_origin(plugin_io.origin_locator(self, locator, base),
                                  decode_native_id(int(native_id))[1])

    def local_of(self, origin: str, base, run: str | None) -> tuple[Path, str]:
        """`origin` read back as a manifest locator under `base` (plugin_io.
        local_locator): a page-form piece through `run`'s index or page_props
        table, parser 5's byte range and an archive's rows as the platform
        reads them — so BOTH forms resolve, whichever parser this is."""
        from app.engines import plugin_io
        located = locate.resolve(origin, Path(base), run,
                                 lambda piece: plugin_io.generic_local(self, piece, base)[1])
        return Path(located.split(archive.SEG_SEP, 1)[0].split(_LOCATOR_SEP, 1)[0]), located

    def origin_files(self, origin: str, base, run: str | None) -> list[Path]:
        """The files `origin`'s pieces are read from in `run`, no index read
        (plugin_io.origin_unit, the records-vs-origin bound)."""
        from app.engines import plugin_io
        return locate.files(origin, Path(base), run, lambda piece: plugin_io.generic_local(self, piece, base)[0])

    def carry_state(self, corpus: Path, src_state: Path, dst_state: Path, *, apply: bool) -> dict:
        """What of a collection's derived state its successor reading the same
        corpus takes (app/hold/carry.py `derived_state`): the archive's ids
        cache, by each shard's physical identity (archive.carry_ids)."""
        return {archive.IDS_DIR: archive.carry_ids(corpus, src_state, dst_state, apply=apply)}

    def origin_weigher(self, base: Path, run: str | None):
        """`origin -> what a verifier reads for it` for one check (plugin_io.
        origin_weigher, the records-vs-origin bound; weigh.py): a page's
        stream by Range, its run's index and page_props shared, an archive
        article's row groups beside its file's footer."""
        from app.engines import plugin_io

        from . import weigh
        return weigh.weigher(base, run, lambda piece: plugin_io.generic_local(self, piece, base)[0])

    def run_of_locator(self, locator: str) -> str | None:
        """The dump run a manifest locator reads (app/hold/record_source.py: a
        record naming its page is the row's unit only when built from the
        run the row names)."""
        return locate.run_of_locator(locator)

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        """The `origin` this parser writes for a record parser `version` wrote
        with `origin`, where the two parsers' lines differ in `origin` ALONE
        (02 §2.4 A1c; app/hold/line_carry.py, app/pack/build.py): from 5, the
        page form of the same pieces. None for a version whose lines differ
        otherwise — such a line is parsed."""
        # 7's lines differ from 6's in a table's section and in which layer an
        # archive-covered page is read from: no earlier line is carried
        return origin if int(version) == self.PARSER_VERSION else None

    def at_parser_version(self, version: int) -> "WikipediaSource | None":
        """This plugin parsing at `version`, for a collection whose Codex names
        it (`collections.plugin_at`): 7 is this one, 6 parser 6's prose and
        layers (`WikipediaSourceV6`), 5 the byte-range origin
        (`WikipediaSourceV5`); None for any other."""
        if int(version) == self.PARSER_VERSION:
            return self
        return {7: _V7, 6: _V6, 5: _V5}.get(int(version))

    def _archive_ref(self, pending: dict, lang: str, props: Path, unit_of) -> DocRef:
        """An archive article's ref: wikivec's own id, so the archive's
        vectors attach to it one to one, and its page's page_props unit from
        the collection's dump run (the page id is Wikipedia's, and stable).
        Size is the article's ROW COUNT plus the page_props file's bytes —
        the change gate is (mtime, size), and a shard's size says nothing
        about one article in it (the legacy plugin's lesson)."""
        try:
            page_id = int(pending["article"])
        except (KeyError, ValueError):
            return DocRef(source_id=self.source_id, native_id=str(pending.get("article")),
                          locator=archive.join_segments(pending["segments"]),
                          error=f"malformed article id {pending.get('article')!r}")
        pstp = scan.stamp(props)
        return DocRef(
            source_id=self.source_id,
            native_id=str(native_id_of(lang, page_id, archive=True)),
            locator=_with_props(archive.join_segments(pending["segments"]), props,
                                unit_of(page_id)),
            mtime=max(pending["mtime"], pstp.mtime), size=pending["rows"] + pstp.size,
            extra={"title": pending["title"], "lang": lang, "page_id": str(page_id),
                   "source": "archive"})

    def _fetch_archive(self, ref: DocRef, locator: str) -> bytes:
        """The article's rows, as the legacy plugin fetched them — the same
        bytes, so (with no page_props unit) the same `origin_hash`."""
        rows: list[dict] = []
        for path, start, end in archive.split_locator(locator):
            rows.extend(archive.read_rows(path, start, end))
        return json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")

    def _parse_archive(self, raw: RawDoc, lang: str, page_id: int) -> CanonicalDoc:
        """LAYER 1: the archive's own text in the archive's own cut — one
        row, one section, each as its producer embedded it (`embed_input`)
        — so `verbatim` makes exactly the chunks its vectors were computed
        from. Everything the archive gives about the article is here: its
        rows' id, url, title and text (the vectors enter by the archive
        route)."""
        own, unit = _split_raw(raw.data)
        rows = json.loads(own.decode("utf-8"))
        rows.sort(key=lambda r: archive.split_row_id(r["id"])[1])
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=rows[0]["title"] if rows else "",
            creators=[],
            language=lang,
            date=None,            # the archive carries no revision date
            subjects=[],
            keys=[],
            extra={k: v for k, v in {
                "page_id": str(page_id),
                "wiki": f"{lang}wiki",
                "source": "archive",
                "archive": "upstash-wikipedia-2024-06",
                "url": rows[0]["url"] if rows else "",
                # the page's rows of the dump run's page_props (parser 5)
                **page_props.fields_of(unit),
            }.items() if v},
            sections=[("", archive.embed_input(r["title"], r["text"])) for r in rows],
            raw_hash=raw.raw_hash,
        )

    def work_span(self, row) -> tuple[str, int] | None:
        """The multistream CHUNK this page lives in, and its compressed
        size — `plugin_io.work_span` for the parse pool.

        A chunk holds ~100 pages and `_stream_pages` caches one per
        process, so the chunk is what a child actually does work on: the
        pool must keep a chunk's pages together (splitting it decompresses
        it twice) and must weigh a part by chunk bytes, not by page count.

        Cheap on purpose — it runs once per row while a batch is being cut,
        and reads only the locator already in the manifest row. An archive
        locator names parquet segments instead; its first segment is the
        shared unit for the same reason. Anything unparseable returns None
        and simply falls back to the plain cut.
        """
        locator = str(row.get("path") or "")
        if not locator:
            return None
        try:
            if archive.is_archive_locator(locator):
                path, start, end = archive.split_locator(locator)[0]
                return f"a:{path}|{start}", max(1, int(end) - int(start))
            dump, start, end = split_locator(locator)
            # the LAST chunk of a dump is indexed as running to the end of
            # the file (end == 0); it is one chunk like any other, and its
            # size is not knowable from the locator alone
            size = int(end) - int(start) if end else _LAST_CHUNK_BYTES
            return f"{dump}|{start}", max(1, size)
        except (ValueError, IndexError):
            return None

    def stale_unit(self, row, collection=None) -> str | None:
        """A locator with no page_props segment for a page its run's
        page_props HAS rows for: a locator from before parser 5, whose
        record would lack the page's QID (München, 2026-10-31: the 10-28
        archive-layer records). None when the segment is there, the page
        has no rows, or the run's table is not on disk (discovery then
        defers the language itself)."""
        body, seg = props_segment(str(row["path"]))
        if seg is not None:
            return None
        lang, page_id, _ = decode_native_id(int(row["native_id"]))
        if archive.is_archive_locator(body):
            pin = getattr(collection, "snapshot", None)
            root = getattr(collection, "corpus_dir", None)
            if not pin or root is None:
                return None
            w = f"{lang}wiki"
            props = Path(root) / w / pin / f"{w}-{pin}{page_props.SUFFIX}"
        else:
            props = page_props.props_path_of(Path(split_locator(body)[0]))
        if not props.is_file() or page_props.unit_of(props, page_id) is None:
            return None
        return (f"page {page_id} ({lang}) has rows in {props.name} that its locator does not "
                f"name — a locator from before parser 5; a scan re-locates it")

    def fetch(self, ref: DocRef) -> RawDoc:
        """The page's bytes AS ELEMENTTREE RE-WRITES THEM, and `origin_hash`
        is their hash — not the dump's bytes, which differ on every page
        (06 §6.4: how a unit is extracted is part of the parser). A
        verifier reproduces this serialisation to check a record.

        Since parser 5 the page's page_props unit follows, after
        `_PROPS_MARK` and its length, when the locator names one — the
        bytes of the decompressed table its segment's range names, which
        the pack holds; `origin_hash` is over both."""
        body, seg = props_segment(ref.locator)
        page_id = decode_native_id(int(ref.native_id))[1]
        if archive.is_archive_locator(body):
            data = self._fetch_archive(ref, body)
        else:
            dump, start, end = split_locator(body)
            pages = _stream_pages(dump, start, end)
            page = pages.get(str(page_id))
            if page is None:
                raise RuntimeError(f"page {ref.native_id} not found in its stream "
                                    f"({ref.locator})")
            data = page_bytes(page)
        if seg is not None:
            props, start, end = seg
            unit = page_props.unit_of(props, page_id)
            if unit is None or (unit[0], unit[1]) != (start, end):
                raise RuntimeError(f"page {page_id}: {props.name} holds "
                                   f"{'no rows' if unit is None else f'[{unit[0]}, {unit[1]})'} "
                                   f"for it, the locator [{start}, {end}) — discovery has not "
                                   f"seen this table yet")
            data += _PROPS_MARK + len(unit[2]).to_bytes(8, "big") + unit[2]
        return RawDoc(ref=ref, raw_hash=hashlib.blake2b(data, digest_size=16).hexdigest(),
                      data=data)

    API_URL = "https://{lang}.wikipedia.org/w/api.php"

    def current(self, ref: DocRef, *, client, workdir) -> RawDoc:
        """05 §5.3's freshness: the page as the origin exports it now — the
        export API writes the same `<page>` element the dumps do, so
        `parse` reads it unchanged once the export namespace is dropped.
        A record read from the archive (layer 1) has no live form: its
        origin is the archive, and the live page is another form."""
        from app.plugins.base import NoCurrentForm
        lang, page_id, from_archive = decode_native_id(int(ref.native_id))
        if from_archive:
            raise NoCurrentForm("the record's origin is a static archive (wikivec); its current version is "
                                "the archive's, and the live page is another form")
        r = client.get(self.API_URL.format(lang=lang), params={"action": "query", "pageids": str(page_id),
                                                               "export": "1", "exportnowrap": "1",
                                                               "format": "xml"})
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for el in root.iter():
            if isinstance(el.tag, str) and "}" in el.tag:
                el.tag = el.tag.split("}", 1)[1]
        page = root.find("page")
        if page is None:
            raise RuntimeError(f"page {page_id} ({lang}): the origin serves no page for it now")
        data = page_bytes(page)
        return RawDoc(ref=ref, raw_hash=hashlib.blake2b(data, digest_size=16).hexdigest(), data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        lang_of_id, page_of_id, from_archive = decode_native_id(int(raw.ref.native_id))
        if from_archive:
            return self._parse_archive(raw, lang_of_id, page_of_id)
        own, unit = _split_raw(raw.data)
        page = ET.fromstring(own.decode("utf-8"))
        title = page.findtext("title") or ""
        text = page.findtext("revision/text") or ""
        # THE DUMP'S OWN NAME, not `ref.extra`: the pipeline rebuilds the
        # DocRef from the manifest row without `extra`
        # (plugin_io.canonical_doc), so every page parsed there read "en" —
        # an itwiki page included (parser 3).
        dump_name = split_locator(raw.ref.locator)[0].name
        lang, page_id, _from_archive = decode_native_id(int(raw.ref.native_id))
        parsed: dict = {}
        rev = page.find("revision")
        stamp = (page.findtext("revision/timestamp") or "").strip()
        if wikitext.is_redirect(text) or page.find("redirect") is not None:
            sections: list[tuple[str, str]] = []
            parsed = wikitext.redirect_info(text)
        else:
            # PROMISE 9. `to_sections` alone discarded most of what an
            # article asserts — categories on 93% of enwiki pages,
            # citations on 89.6%, infoboxes on 51.4% — because
            # `strip_code` removes every template and tag, and none of
            # that is wrapping, boilerplate, our corpus-add date or the
            # provider's packaging.
            parsed = wikitext.parse_all(text, tables=self.TABLES)
            sections = parsed["sections"]
        return CanonicalDoc(
            uid=f"{self.source_id}:{raw.ref.native_id}",
            title=title,
            creators=[],
            language=lang,
            # THE DATE OF THE REVISION WE HOLD (operator, 2026-09-14): the
            # only date a pages-articles dump gives, and that revision is
            # the work in hand. The full instant is in extra.revised.
            date=stamp[:10] or None,
            #: the article's own categories, verbatim and in the origin's
            #: order (operator, 2026-09-12). The sortkey after a "|" is a
            #: collation hint for the category page, not a second subject.
            subjects=parsed.get("categories", []),
            keys=[],
            # EVERYTHING ELSE THE PAGE SAYS. Kept, not embedded: a
            # bibliography or an infobox chunked into the vector space
            # would compete with the prose it annotates, and promise 9
            # requires holding what the origin said, not chunking it.
            extra={k: v for k, v in {
                # the revision's timestamp, WHOLE (it was cut to [:10]).
                # Wikipedia's --until is the dump date (pack/cutoff.py
                # returns None for it), so nothing downstream compares this
                "revised": stamp or None,
                # which encyclopedia: simplewiki and enwiki are both
                # `language` "en", and they are not the same work
                "wiki": dump_name.split("-")[0],
                # the Wikipedia page id — the native id carries it inside the
                # language's block now, and is no longer it (parser 4)
                "page_id": str(page_id),
                # which source this record was read from: the dump, or (layer
                # 1) the pre-embedded archive — invariant 11's form, per record
                "source": "dump",
                "revision": (page.findtext("revision/id") or "").strip(),
                "parent_revision": (page.findtext("revision/parentid") or "").strip(),
                "revision_origin": (page.findtext("revision/origin") or "").strip(),
                "minor_edit": rev is not None and rev.find("minor") is not None,
                "comment": _comment(rev),
                "revision_sha1": (page.findtext("revision/sha1") or "").strip(),
                "text_bytes": ((rev.find("text").get("bytes") or "").strip()
                               if rev is not None and rev.find("text") is not None else ""),
                "namespace": (page.findtext("ns") or "").strip(),
                # THE LAST EDITOR — a pages-articles dump holds one revision,
                # so this is not the article's author, and it is not in
                # `creators`. Disclosed: kept. Anonymous: "not available",
                # and the IP address is never written (operator, 2026-09-14).
                "last_editor": _editor(rev),
                "redirect_to": (page.find("redirect").get("title")
                                if page.find("redirect") is not None else ""),
                "redirect_target": parsed.get("redirect_target", ""),
                "section_levels": parsed.get("section_levels", []),
                "category_sortkeys": parsed.get("category_sortkeys", {}),
                "defaultsort": parsed.get("defaultsort", ""),
                "images": parsed.get("images", []),
                "interlanguage": parsed.get("interlanguage", []),
                "hatnotes": parsed.get("hatnotes", []),
                # THE PAGE AS THE ORIGIN WROTE IT. Every template, link
                # target, sort key, table, comment and maintenance tag the
                # structured fields above do not name is in here — the
                # operator's rule, "keep the same relevant information
                # present in the original corpus", taken literally.
                "wikitext": text,
                "short_description": parsed.get("short_description", ""),
                "infoboxes": parsed.get("infoboxes", []),
                "references": parsed.get("references", []),
                "external_links": parsed.get("external_links", []),
                "coordinates": parsed.get("coordinates", []),
                # References/External links/See also: out of the CHUNKS,
                # where they are citation noise, but not out of the record
                "apparatus": parsed.get("apparatus", {}),
                # presence only: the identifiers live in Wikidata, and 573
                # of 574 sampled templates carry no parameters at all
                "has_authority_control": parsed.get("has_authority_control", False),
                # THE PAGE'S ROWS OF THE DUMP RUN'S page_props (parser 5): its
                # Wikidata item, the one key into Wikidata the dump gives, and
                # every other property MediaWiki holds for the page
                **page_props.fields_of(unit),
            }.items() if v not in ("", None, [], {}, False)},
            sections=sections,
            raw_hash=raw.raw_hash,
        )


class WikipediaSourceV6(WikipediaSource):
    """PARSER 6, KEPT for the collections whose Codex names it (invariant 3:
    the same parser id and version give the same records): a table's cells
    run together in the prose (`wikitext.parse_all(tables=False)`), and
    every page the archive covers is read from the archive (layer 1),
    never from the dump. Removed once no Codex on a node names 6."""
    PARSER_VERSION = 6
    TABLES = False
    ARCHIVE_SUPERSEDED = False

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        """From 5, the page form of the same pieces (02 §2.4 A1c)."""
        if int(version) == self.PARSER_VERSION:
            return origin
        if int(version) != 5:
            return None
        return locate.page_origin(origin, decode_native_id(int(native_id))[1])


class WikipediaSourceV5(WikipediaSourceV6):
    """PARSER 5, KEPT for the collections whose Codex names it (invariant 3:
    the same parser id and version give the same records). Its record's
    `origin` names the run's dated file and the stream's byte range, so a
    new run moves every line: the update by cadence refuses such a
    collection (`origin_names_run`) until it is re-created at parser 6,
    whose lines are these with `origin` alone rewritten (`carried_origin`).
    It reads a page-form origin too (`local_of`, inherited): both forms
    resolve. Removed once no Codex on a node names 5."""
    PARSER_VERSION = 5
    origin_names_run = True

    def origin_of(self, locator: str, native_id, base) -> str:
        from app.engines import plugin_io
        return plugin_io.origin_locator(self, locator, base)

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        return origin if int(version) == self.PARSER_VERSION else None


_V5 = WikipediaSourceV5()
_V6 = WikipediaSourceV6()
_V7 = WikipediaSource()
