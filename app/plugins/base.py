"""Plugin capability protocols — the extension points every corpus/reference
source implements. See docs/notes/architecture-v2.md §2.

No I/O and no manifest/SQLite imports live here: this module must stay generic
across every current and future CorpusSource / ReferenceSource / EntityResolver.
"""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Literal, Protocol


class LicenseClass(str, Enum):
    """Gates P2P sharing per plane (architecture-v2.md §8)."""
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


class PrivacyClass(str, Enum):
    """architecture-v2.md §9."""
    PUBLIC = "public"
    RESTRICTED = "restricted"
    NEVER_SHARE = "never-share"


class Mutability(str, Enum):
    """Does this source REVISE what it has already published?

    Not a statement about how often it changes — Project Gutenberg adds
    books constantly — but about whether existing documents are edited in
    place. That is the only case where a chunk boundary moving matters, and
    it is therefore what decides how the text is chunked:

      IMMUTABLE  a document, once published, is final; growth is
                 append-only. Fixed-width chunking is right — simpler, it
                 overlaps for recall, and nothing is ever re-chunked.

      MUTABLE    documents are revised indefinitely. Fixed-width boundaries
                 are counted from the start of the text, so inserting one
                 paragraph shifts every boundary after it and re-embeds a
                 whole document for a typo. Content-defined chunking cuts on
                 the content itself, so an edit disturbs only its own
                 neighbourhood (app/format/chunking.py::chunk_cdc).

    A source that is mostly-immutable-but-occasionally-revised belongs in
    IMMUTABLE: this switch is about the COST of re-chunking, not about the
    fact of change. Revisit per source if one ever proves otherwise.
    """
    IMMUTABLE = "immutable"
    MUTABLE = "mutable"


class Modality(str, Enum):
    """What the bytes are (docs/02 §2.4, docs/06 §6.1). It decides encoder
    and reranker eligibility: a text encoder is not offered a DNA
    collection, and a DNA space's tolerance means nothing to a text one."""
    TEXT = "text"
    DNA = "dna"


class Erasure(str, Enum):
    """How content may leave a collection (docs/04 §4.4).

      APPEND_ONLY  nothing leaves without a trace; a removal is a
                   tombstone with a reason.
      RETRACTABLE  the publisher may retract a record, and the tombstone
                   stays.
      ERASABLE     removal may be mandatory and must leave no trace.

    Sharing cannot un-publish: once a shard is served, no later snapshot
    reaches the peers who hold it. So ERASABLE requires
    `privacy: never-share`, and a SHARD build refuses the pair otherwise.
    Every collection that travels is APPEND_ONLY or RETRACTABLE.
    """
    APPEND_ONLY = "append-only"
    RETRACTABLE = "retractable"
    ERASABLE = "erasable"


#: How a source's `native_id` sorts within a slice (docs/02 §2.2, docs/09
#: §9.3). "numeric" is integer order of the id; "bytes" is UTF-8 byte order.
#: It is what makes shard ranges a partition, so `hold records build`
#: refuses a record that sorts before the open shard's `first_id`.
NativeIdOrder = Literal["bytes", "numeric"]

#: The plugin protocol version this platform implements (docs/06 §6.1,
#: docs/09 §9.17). The platform refuses to load a plugin whose version it
#: does not implement, and the version is part of the image the Codex names
#: by digest.
PROTOCOL_VERSION = 1
#: `origin_versions` (06 §6.2): the origin keeps its history / replaces in place.
ORIGIN_HISTORY, ORIGIN_REPLACES = "history", "replaces"
#: ... / keeps its history for one period of its own and removes it when the
#: next begins (*amended 2026-11-07*, operator: C — PubMed, whose baseline
#: year's files NLM removes when it publishes the next baseline;
#: docs/notes/pubmed-updatefiles.md §5). A plugin declaring it declares
#: `origin_period(origin) -> int | None` too: the period of the origin unit a
#: record's `origin` names, later periods larger (app/hold/shard.py
#: `drop_past_period`). A plugin attribute read where present, like
#: `origin_order`, not a protocol method.
ORIGIN_HISTORY_UNTIL_BASELINE = "history-until-baseline"
ORIGIN_VERSIONS = (ORIGIN_HISTORY, ORIGIN_REPLACES, ORIGIN_HISTORY_UNTIL_BASELINE)


def origin_versions(plugin) -> str:
    """A plugin's `origin_versions`; ORIGIN_HISTORY — keep — when it says
    nothing, or says `history-until-baseline` without the `origin_period`
    that rule needs (keeping is the side that loses nothing)."""
    v = getattr(plugin, "origin_versions", ORIGIN_HISTORY)
    if v == ORIGIN_HISTORY_UNTIL_BASELINE and not callable(getattr(plugin, "origin_period", None)):
        return ORIGIN_HISTORY
    return v if v in ORIGIN_VERSIONS else ORIGIN_HISTORY


@dataclass(frozen=True)
class Edge:
    """One typed edge out of a document, yielded by the optional
    `relations()` (docs/06 §6.1; docs/09 §9.14). `to` is the uid the edge
    points at — which this collection need not hold, a dangling edge being
    data rather than an error — and `type` is the plugin's own name for the
    kind of edge. The platform supplies `from` (the document's own uid) and
    `snapshot` (the one in which the edge is first listed), which the plugin
    cannot know."""
    to: str
    type: str


@dataclass(frozen=True)
class DocRef:
    """One discoverable document — cheap to enumerate, no content read yet.

    `locator` is opaque outside the owning plugin (a filesystem path today; a
    container-file byte range for a future container-based source). `error`
    is set when a document is discoverable but not usable (e.g. no text file
    found) — the orchestrator records the error without calling fetch().

    `scope` separates the two things an errored ref can mean:

      "document"  — this IS a document, and it is broken. It belongs in the
                    manifest carrying its error (a book whose .txt is
                    missing stays a real, countable, retryable document).
      "container" — this is a SCAN REPORT: a container file could not be
                    enumerated at all (a truncated download, a corrupt
                    archive, a dump missing its index). It is not a
                    document and must never become one.

    Why the distinction is load-bearing: container failures used to be
    stored as documents keyed on the FILENAME, and nothing ever removed
    them. Observed live on PubMed — 264 orphan rows, 116 of them for
    containers that had since enumerated perfectly — and once an operator
    pressed "clear errors & retry" every one became eligible for the rdf
    stage, where fetch() can only refuse: the locator has no record index.
    A container-scope ref is logged instead, so a later clean scan heals it
    by simply not reporting it again.
    """
    source_id: str
    native_id: str
    locator: str
    mtime: int | None = None
    size: int | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    scope: Literal["document", "container"] = "document"
    #: 06 §6.1's DELETION SIGNAL (09 §9.17 `deleted`): the origin retracted
    #: this document — PubMed's `DeleteCitation` — with its reason in
    #: `extra["reason"]` (09 §9.4: `retracted`, `withdrawn` or `pruned`). It travels
    #: with an `error` too, the marker every stage's `error IS NULL` gate
    #: already keeps out; `deleted` is what tells discovery the document
    #: must also leave every index it is in (app/engines/unindexable.py), which an
    #: ordinary error does not ask for.
    deleted: bool = False
    #: THE CURSOR'S WORD (app/rage/scan.py): this ref's container changed by
    #: CONTENT under an unchanged stat, so the gate looks at it — fetches and
    #: hashes — whatever its (mtime, size) say
    look: bool = False
    #: the (mtime, size) this plugin recorded before `rage.scan.stamp` made
    #: its stamp: a row holding exactly that is re-stamped without a fetch
    #: (RULE 1 — the gate would have skipped it; nothing is re-read)
    carried_from: tuple[int, int] | None = None


class NoCurrentForm(Exception):
    """A plugin's `current()` saying there is no per-record current version
    of this record at the origin to ask for (05 §5.3's `unavailable`): a
    record read from a static archive, a form the origin does not serve
    one record at a time."""


@dataclass(frozen=True)
class RawDoc:
    """Result of fetch(): bytes are available locally and hashed."""
    ref: DocRef
    raw_hash: str
    path: Path | None = None
    data: bytes | None = None


@dataclass(frozen=True)
class Figure:
    """One plate, as 09 §9.5 names it in a record line.

    A figure is NOT text and NOT derived: it travels as the origin's own
    bytes under `figures/<slice>/`, addressed by `sha256`, while its
    CAPTION stays in `sections` and stays indexed. So `content_hash` —
    which is over title and sections — never covers a figure, and a
    collection that gains plates re-uses every text vector it had.

    One entry per APPEARANCE, in reading order, so `figures[N]` is the Nth
    marker in the text. A plate used twice is two entries with one hash:
    the container stores the bytes once. Deduplicating would break the
    alignment from the first repeat onward, and 39% of Gutenberg's
    illustrated books repeat a plate.

    `carried` is True for every image the origin has (operator, 2026-10-25:
    "Every plate", 08 §8.7 amended): a type outside 08 §8.7's closed list
    or a figure over its caps is carried as opaque bytes like any other,
    and only DISPLAY refuses it. False remains in the format for records
    written before the amendment (gutenberg parser ≤ 10), which named an
    SVG without carrying it; a reader must still tell "not here yet" from
    "not here ever" for those.
    """
    href: str
    media_type: str
    sha256: str
    bytes: int
    caption: str
    seq: int
    carried: bool = True

    def as_record(self) -> dict:
        """The record line's shape: 09 §9.5's "exactly these keys in this
        order" — `hash`, `media_type`, `bytes`, `seq`, `carried`.

        `hash` there, `sha256` here. The record line mixes two functions on
        one line — `content_hash` and `origin_hash` are BLAKE2b-128, a
        figure's hash is SHA-256 — so the Python field says WHICH, where
        the wire format has a table beside it that does. `href` and
        `caption` are ours alone: the first locates the bytes inside the
        origin unit for the container pass, the second is already in
        `sections`, and §9.18 refuses an unknown key on write.
        """
        return {"hash": self.sha256, "media_type": self.media_type,
                "bytes": self.bytes, "seq": self.seq, "carried": self.carried}


@dataclass(frozen=True)
class Issue:
    """An INCONSISTENCY IN THE ORIGIN that a parse met (06 §6.1, amended
    2026-10-25, operator: "any inconsistency is logged and flagged"): a
    catalogue entry missing or damaged, an image the epub references and
    does not hold, a record with no date of any kind. Not an error — the
    document parses and its record is written — and not part of the
    record: it never reaches a record line, `content_hash`, `origin_hash`
    or a chunk, so reporting one more or one fewer moves no byte any peer
    holds and bumps no PARSER_VERSION. Whoever runs the parse records it in
    the collection's local state (app/store/issues.py), keyed (uid, code).

    `code` is one the plugin declares in its `ISSUES` (or a platform code,
    app/store/issues.py `PLATFORM`); `detail` says which file, element or value,
    in plain words."""
    code: str
    detail: str = ""


@dataclass(frozen=True)
class CanonicalDoc:
    """architecture-v2.md §2 — the source-agnostic document shape every
    plugin's parse() produces."""
    uid: str
    title: str
    creators: list[str]
    language: str
    date: str | None
    subjects: list[str]
    keys: list[str]
    extra: dict[str, Any]
    sections: list[tuple[str, str]]
    raw_hash: str
    #: 09 §9.5's plates, for a `record_line` 2 collection. Empty for every
    #: plugin that yields none, which is what keeps a figureless
    #: collection's record line byte-identical to `record_line` 1.
    figures: list[Figure] = field(default_factory=list)
    #: 09 §9.5's `origin_gaps`, for a `record_line` 3 collection: what the
    #: origin did not give for this record, `{"part", "why"}` each (absent,
    #: unreadable, another's: <key>). Empty for a record given whole, and for
    #: every plugin that reports none.
    origin_gaps: list[dict] = field(default_factory=list)
    #: the origin's inconsistencies this parse met (`Issue`), OUTSIDE the
    #: record: `pack/build.py` writes the line from the fields above and
    #: never reads this one. Empty for a plugin that reports none.
    issues: list[Issue] = field(default_factory=list)


@dataclass
class DiscoverState:       # not frozen: received/committed advance during the scan
    """Whatever a CorpusSource needs to enumerate its documents. The
    orchestrator constructs and supplies this; Gutenberg only reads
    `corpus_root`. `state_dir` (the collection's data directory, beside its
    manifest) is where an incremental source keeps its scan cursor — the
    "PubMed baseline+updatefiles cursor" this field was reserved for; None
    means stateless full scans (tests, ad-hoc calls).

    The last three fields are the orchestrator's durability signal back to
    the plugin, so a scan cursor can be saved INCREMENTALLY without ever
    getting ahead of the manifest (app/plugins/cursor.py `Progress`):
    `received` is the count of refs the orchestrator has taken from
    discover() so far, `committed` the count it has durably written, and
    `on_commit` is called after every commit (including the last). A
    container is safe to remember as done only once `committed` covers its
    last ref — otherwise an interrupted scan would skip a container whose
    rows died with the transaction.

    `snapshot` is the collection's pinned dated snapshot of its origin
    (`Collection.snapshot`), or None. Acquisition fetches only that
    snapshot, but dated snapshots coexist in one corpus by design, so a
    source whose origin publishes several reads the pinned one alone —
    otherwise two dumps of one wiki mint the same ids and every scan flips
    between them. An optional input the platform supplies; sources that
    have no snapshots ignore it."""
    corpus_root: Path
    state_dir: Path | None = None
    received: int = 0
    committed: int = 0
    on_commit: list = field(default_factory=list)
    snapshot: str | None = None
    #: the scan's stop (an event: SIGTERM, the node's mode, the collection's
    #: removal), or None. A source whose discover runs long work of its own
    #: (wikidata's pack pass) ends it at its unit when this is set, and the
    #: node profile's pause in that work waits on it (app/store/cpu_limit.py)
    stop: Any = None
    #: `say("at lang=fr/2010, 412,000 units walked")`: one line into the
    #: collection's own log, saying where the scan is. For a source whose
    #: discover works long before it yields — it sorts its ids, it reads a
    #: dump first — and would otherwise walk in silence (EUR-Lex5.next,
    #: 2026-11-25: 28 to 55 minutes between "corpus scan" and "discovery
    #: done", its position read with a debugger). Call it as often as is
    #: convenient: the platform keeps one line a minute
    #: (`discovery.SAY_EVERY_S`) and says "still walking" by itself for a
    #: source that never calls it. None: nothing is said (tests, ad-hoc calls).
    say: Any = None
    #: `log("no room for a child in 600 s: the pass stops here")`: a line
    #: the platform writes EVERY time, beside `say`'s one a minute — why a
    #: source's own long work waits or stops, which a minute's pace would
    #: drop. None: nothing is said.
    log: Any = None
    #: the reason, set by a source whose walk ended SHORT OF ITS OWN ACCORD —
    #: its own bounded wait ran out, its pool failed — and not by `stop`: the
    #: worker asks the scan again at its next round, where the interval
    #: (DISCOVER_INTERVAL_MIN, 360 min) would leave the rest for hours.
    again: str | None = None
    #: the reason, set by a source that deferred a container to ANOTHER
    #: process writing it (wikidata's pack under derived.Busy): a passing
    #: condition, like a locked manifest — an update's run step waits on it
    #: (app/hold/update.py) and spends no try. The worker's round does NOT
    #: read it: the interval asks again, never a re-scan each round.
    busy: str | None = None

    def stopped(self) -> None:
        """Raises `ScanStopped` once the scan's `stop` is set. A source's walk
        that goes long between two refs (EUR-Lex's units, sorted before the
        first; a corpus whose containers are all unchanged) calls it per
        unit walked, since the orchestrator hears the stop only at a ref."""
        stop = self.stop
        if stop is not None and stop.is_set():
            raise ScanStopped()


def heard_stop(state) -> None:
    """`state.stopped()` where the state has one (a test's stand-in may not):
    the per-unit check of a walk that goes long between refs."""
    stopped = getattr(state, "stopped", None)
    if callable(stopped):
        stopped()


class ScanStopped(BaseException):
    """The scan's stop, heard INSIDE a source's walk (`DiscoverState.stopped`,
    cursor.Progress). discovery.sync_collection catches it as it catches a
    stop at a ref: the batch so far is committed and the scan is
    `interrupted`, resumed next time.

    A BaseException, as asyncio.CancelledError is since Python 3.8 and for
    the same reason: a source's `except Exception` around a container (a
    corrupt dump, an unreadable unit) turns what it catches into an error
    ref, and an error removes a document from every selection. A stop is not
    the container's fault and must pass through such a handler untouched.

    Written for the worker SIGKILLed at its stop (München, 2026-12-12):
    gutenberg's, gutenberg-nemo's and eurlex5-nemo-1024's scans walked on for
    90 s and more after SIGTERM, "0 units taken so far", no ref to hear it at."""


class UnindexableDocument(RuntimeError):
    """The CORPUS cannot supply this document's content — no text file in
    the mirror, a retracted entry — as opposed to a stage failing at its
    own work. A plugin raises this from fetch()/read paths so the worker
    records the corpus fact UNPREFIXED (the Library's 'not indexable'
    bucket: retrying cannot change it, the next scan re-applies it) instead
    of a stage-prefixed error that reads as a blocked pipeline. Subclasses
    RuntimeError so pre-existing broad handlers keep working."""


class CorpusSource(Protocol):
    """documents → chunks → vectors. architecture-v2.md §2.

    A new plugin that also fetches its corpus ships an AcquisitionSpec
    (app/acquire/spec.py) — read its docstring's LISTING CONTRACT
    (amendment 33): the origin's complete listing is enumerated per pass
    and recorded, and every UI denominator and ETA depends on it.

    What a source declares is docs/06 §6.1. It is what `hold collection
    create` writes into a Codex unless the recipe says otherwise — the
    plugin supplies `plugin`, `origin`, `parser`, `layers`, `slicing`, the
    classes and the cadence, and the recipe supplies what only a creator
    knows: the space, the work parameter, the descriptive block, the
    validation plan and the archives to draw on (docs/06 §6.6).
    `app/hold/template.py` is where the two meet."""
    source_id: str
    protocol_version: int          # the version of this protocol implemented (06 §6.1)
    PARSER_VERSION: int            # bumped when and only when parse() output changes
    license_class: LicenseClass
    #: 06 §6.1: whom the TEXT is from, and the credit line for them.
    #: `create` copies both into the `kind: "corpus"` entry of `credits`
    #: (02 §2.7), which every collection carries — green ones included,
    #: because a provider that asks for nothing is still the provider.
    #: Not tightenable and not overridable by a recipe: a creator free to
    #: phrase an attribution is a creator free to phrase it away.
    corpus_provider: str
    corpus_attribution: str
    corpus_license: str | None
    privacy_class: PrivacyClass
    modality: Modality
    erasure: Erasure
    chunking_profile: str
    mutability: Mutability
    #: 06 §6.1 (amended 2026-10-30): each origin form read and its template
    #: (app/engines/backend.py — tuple[backend.OriginForm, ...]); refused when missing
    #: (tests/test_backend_templates.py)
    backend: tuple
    native_id_order: NativeIdOrder
    #: 06 §6.2 (amended 2026-10-25, operator: "what really matters in the
    #: end is the verifiability"): does the origin keep earlier versions a
    #: verifier can still fetch (`ORIGIN_HISTORY`, the default when a plugin
    #: says nothing), overwrite them in place (`ORIGIN_REPLACES`), or keep
    #: them for one period of their own (`ORIGIN_HISTORY_UNTIL_BASELINE`,
    #: with `origin_period`)? A superseded part version is kept only while it
    #: can still be checked against its origin (01 promise 7, 02 §2.3;
    #: app/hold/shard.py).
    #: Outside the Codex: it decides what a node keeps, never a byte.
    origin_versions: str

    # 06 §6.1's `default_layers`, `default_slicing` and `default_facets`, as
    # plain dicts: this module stays free of app.hold so that it can be
    # imported by anything. `app/hold/template.py` materialises them into
    # the Codex's Layer, slicing and Facet objects, and derives the first
    # two from `chunking_profile`/`mutability` and app/pack/slicing.py
    # where a plugin does not override them — a plugin declares its cut
    # once, not twice.
    default_layers: list           # [{chunker: {id, version, params}, rule}]
    default_slicing: dict          # 09 §9.3's slicing block
    default_facets: list           # [{field, kind, separator, authority}] — 05 §5.7
    # Optional (06 §6.1, amended 2026-10-25): {code: one-line meaning} for
    # every `Issue` this plugin's parse may report; a plugin without it
    # reports none. A code outside it is refused when recorded.
    ISSUES: dict[str, str]

    def discover(self, state: DiscoverState) -> Iterator[DocRef]: ...
    def fetch(self, ref: DocRef) -> RawDoc: ...
    def parse(self, raw: RawDoc) -> CanonicalDoc: ...

    # Optional. The default yields nothing and the collection has no
    # relations member. Called once per parsed document, so an edge is
    # discovered where its source document is (06 §6.1; 09 §9.14).
    def relations(self, doc: CanonicalDoc) -> Iterator[Edge]: ...

    # Optional, for a collection whose profile declares a validity axis
    # (app/engines/validity.py; 05 §5.1): what THIS version states ends ANOTHER
    # Work's validity — `(key, day)` pairs, the Work by one of its canonical
    # ids (05 §5.2) and the ISO day it is no longer in force from. Read at
    # the rdf stage and applied by key, in either order of arrival (06 §6.1;
    # docs/notes/normattiva-multivigenza-review.md §3.2, case 2).
    def closures(self, doc: CanonicalDoc) -> Iterator[tuple[str, str]]: ...

    # ---- adopted as engine API from the EUR-Lex5 review (2026-11-23; 06
    # §6.1; docs/notes/rag-engine-handoff-2026-11-21.md §1). Each is read with
    # a default (`getattr`), so a plugin without it behaves as before.

    # Optional: the ids this unit was held under before (a form or a day its
    # id derives from moved): discovery retires those rows at this locator,
    # out of every index, tombstoned (app/engines/discovery.py `_apply_batch`).
    def superseded_ids(self, ref: DocRef) -> list[str]: ...

    # Optional: the bytes a parse of this row reads where `size` misleads (a
    # zip's members unpacked): the parse pool's admission (app/engines/plugin_io.py).
    def parse_size(self, row) -> int | None: ...

    # Optional: the validity base holds originals, so a held amendment ends
    # the text it replaced (05 §5.1 chain rule 2; app/engines/validity.py).
    VALIDITY_ENDS_AT_AMENDMENT: bool


@dataclass(frozen=True)
class RefColumn:
    """One column of a RefTable. `type` is a SQLite storage class:
    TEXT | INTEGER | REAL."""
    name: str
    type: str


@dataclass(frozen=True)
class RefTable:
    name: str
    columns: tuple[RefColumn, ...]
    primary_key: str   # column name; sync() upserts are keyed on this
    #: columns a lookup reads by value besides the primary key — a second
    #: canonical id the table holds (`atto.akn`, `atto.eli`): indexed by
    #: `ensure_schema`, so a lookup by it is a SEARCH, never a scan
    indexes: tuple[str, ...] = ()


@dataclass(frozen=True)
class RefLink:
    """A declared, typed traversal edge expand() may follow (§4) — e.g.
    variant→gene. Declared by the "child" table (the one referencing another
    source's table); the referenced source needs no knowledge of the link."""
    name: str
    from_table: str
    from_column: str
    to_table: str
    to_column: str


@dataclass(frozen=True)
class RefSchema:
    source_id: str
    tables: tuple[RefTable, ...]
    links: tuple[RefLink, ...] = ()


@dataclass(frozen=True)
class RefRecordBatch:
    """What sync() yields — table-scoped rows, applied idempotently by that
    table's declared primary key (never a raw dump the caller must interpret)."""
    table: str
    rows: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class RefSyncState:
    """Parallels DiscoverState for CorpusSource. Real HTTPS-dump acquisition
    is P0.4's AcquisitionSpec job; for now a ReferenceSource just reads
    fixture/operator-supplied files under ref_root.

    A SOURCE THAT READS A PLUGIN'S CORPUS FINDS IT BY THE COLLECTIONS HELD
    (2026-11-13, München: the operator renamed legi → legi_F and neuris →
    NeuRIS, and a rename moves a collection's origin with its name, so the
    sources' `<ref_root>/legi` and `<ref_root>/neuris` no longer found them —
    a lookup by name; CLAUDE.md keys bookkeeping on physical identity):
    `corpora`, plugin → the origin directories of the collections of that
    plugin held here, each once by its physical identity
    (refs/store.py `held_corpora`). A plugin no held collection carries
    falls back to the folder `<ref_root>/<plugin>`, the layout before."""
    ref_root: Path
    corpora: dict[str, tuple[Path, ...]] | None = None

    def corpus_roots(self, plugin: str) -> tuple[Path, ...]:
        """Where `plugin`'s corpus is read from, in a fixed order."""
        held = (self.corpora or {}).get(plugin)
        if held:
            return tuple(held)
        legacy = Path(self.ref_root) / plugin
        return (legacy,) if legacy.is_dir() else ()


@dataclass(frozen=True)
class Entity:
    """A resolved/expanded entity — species-qualified id per §4
    (e.g. "hgnc:1101"). `kind` names the owning RefTable ("hgnc_gene") so
    expand()/fact-lookup can dispatch without re-parsing the id string."""
    entity_id: str
    kind: str
    source_id: str
    label: str | None = None


class RefLookup(Protocol):
    """Minimal read interface EntityResolver needs, implemented by
    app/refs/store.py's RefStore. Declared here (not importing app.refs) so
    this module stays free of SQLite/manifest imports, per its own docstring
    rule — the same reasoning DiscoverState follows for CorpusSource."""
    def rows(self, table: str, where: dict[str, Any] | None = None, *,
             order_by: str | None = None, limit: int | None = None) -> list[dict[str, Any]]: ...
    def count(self, table: str, where: dict[str, Any] | None = None) -> int: ...
    def columns(self, table: str) -> set[str]: ...
    def get(self, table: str, pk_value: Any) -> dict[str, Any] | None: ...
    def links_for(self, table: str) -> list[RefLink]: ...
    def pk_of(self, table: str) -> str: ...
    def owner_of(self, table: str) -> str: ...


class ReferenceSource(Protocol):
    """Lookup tables — no chunking, no vectors. architecture-v2.md §2/§4."""
    source_id: str
    ref_version: int

    def schema(self) -> RefSchema: ...
    def sync(self, state: RefSyncState) -> Iterator[RefRecordBatch]: ...


@dataclass(frozen=True)
class ArticleCitation:
    """One ARTICLE a query cites, in a legal reference source's own grammar
    (docs/notes/legal-chunking-retrieval.md R1; app/ask/articles.py pins it
    as a fact, never a ranking — invariant 4).

    `keys`: the Work's canonical ids, in order of preference; in a held
    collection the FIRST its `validity_works` holds names the Work.
    `also`: tried only when none of `keys` is held, and every one held is
    taken (Normattiva: the acts the query's pinned `atto` facts resolved).
    `article`: the article as the source's `article_of_label` reads a
    chunk's label ("8", "5-bis", "l121-1", "823"); `label`: the article as
    the fact names it ("art. 8", "article L121-1", "§ 823", "Article 5").
    `annexes`: where the Work holds other articles of the same number before
    the cited ones (Normattiva's annex codes: the approving decree's "Art.
    1.", the preleggi, c.p.a.'s other Allegati), the names its chunk labels
    carry before "-art. N" — only a chunk whose annex name starts with one
    of them is the article; empty = any chunk whose label reads `article`.
    `annex`: an annex the QUERY names, as it names it ("allegato B": "art. XI
    dell'allegato B del r.d. …"), resolved against the held version's own
    labels when the article is read — every annex there whose name begins
    with those words, case folded ("Allegato B", "ALLEGATO B - Regolamento");
    none there, the article is not pinned (never the decree's own art. N in
    its place). Empty = no annex named."""
    keys: tuple[str, ...]
    article: str
    label: str
    also: tuple[str, ...] = ()
    annexes: tuple[str, ...] = ()
    annex: str = ""


@dataclass(frozen=True)
class ArticleNotes:
    """The words a pinned article's label ends with, in the source's own
    language (docs/notes/legal-chunking-retrieval.md R1, follow-up d): the
    text in force, the text at a date (`{day}` = YYYY-MM-DD), the last text
    a repealed article had, and the text an amendment held here replaced
    from `{day}` while the amended text is not held (2026-11-21, the
    EUR-Lex5 review's V3: an amended original was "text in force"). The
    default is English, EUR-Lex's."""
    in_force: str = "text in force"
    as_of: str = "text as of {day}"
    last: str = "last text in force"
    changed: str = "text until {day}; amended since, the amended text is not held"


class LegalReferenceSource(Protocol):
    """A reference source whose collections hold articles under a validity
    axis (normattiva, legi, neuris, eurlex). Optional on a ReferenceSource:
    absent = no citations. `refs` is the refs store, or None when the
    caller has none (a grammar that needs it then cites nothing); `facts`
    the query's pinned facts.

    Optional too (app/ask/articles.py reads them with a default):
    `article_repealed(text) -> bool`, whether an article's chunk says it is
    repealed in place (absent = never: Normattiva's "ARTICOLO ABROGATO");
    `article_notes`, an `ArticleNotes` (absent = the English default);
    `language_preference`, the languages a Work held in several is pinned
    in when the query's is not held, first first (absent = name order)."""

    def article_citations(self, query: str, refs: "RefLookup | None",
                          facts: Any = ()) -> list[ArticleCitation]: ...
    def article_of_label(self, label: str | None) -> str | None: ...


class EntityResolver(Protocol):
    """Query text → entity keys. architecture-v2.md §2/§4."""

    def resolve(self, query: str, refs: RefLookup) -> list[Entity]: ...
    def expand(self, entity: Entity, refs: RefLookup) -> list[Entity]: ...
