# 6. Plugins

*(vocabulary amended 2026-10-08: SHARD, parts)*

A plugin is how a source enters Louise. It says where the source's
files are and how to fetch them, how to turn a file into documents, and
what may be done with the result. It does not embed, index, share or
check anything: those are the platform's, the same for every source.
A plugin is code in the platform, reviewed like any code, and named by
the Codex through the platform image's digest (§2.1).

## 6.1 What a source declares

```python
class CorpusSource(Protocol):
    source_id: str                 # "pubmed" — the Codex's `plugin`, and the uid prefix
    protocol_version: int          # the version of this protocol the plugin implements (§7.4)
    PARSER_VERSION: int            # bumped when and only when parse() output changes for some input
    license_class: LicenseClass    # green | yellow | red                  (§4.4)
    corpus_provider: str           # whom the TEXT is from — "Wikipedia contributors" (02 §2.7)
    corpus_attribution: str        # the credit line for them, byte-exact  (02 §2.7)
    privacy_class: PrivacyClass    # public | restricted | never-share     (§4.4)
    modality: Modality             # text | dna — what the bytes are        (§2.4)
    erasure: Erasure               # append-only | retractable | erasable   (§4.4)
    mutability: Mutability         # immutable | mutable                    (§6.3)
    backend: tuple[OriginForm, ...] # each origin form read, and its template (below)
    native_id_order: str           # "bytes" | "numeric" — how this source's ids sort (§2.2)
    default_layers: list[Layer]    # what `hold collection create` writes unless the recipe says otherwise (§6.3)
    default_slicing: dict          # likewise (§2.2)
    default_facets: list[Facet]    # likewise: which fields are filterable and listable (05 §5.7)

    def discover(self, state: DiscoverState) -> Iterator[DocRef]: ...
    def fetch(self, ref: DocRef) -> RawDoc: ...
    def parse(self, raw: RawDoc) -> CanonicalDoc: ...
    # optional (added 2026-10-07, 05 §5.3 freshness): the record as the origin
    # serves it NOW, for `parse` to read unchanged; raises NoCurrentForm when
    # the origin has no per-record current form (a static archive). A plugin
    # without it leaves every result of its collection `unavailable`.
    def current(self, ref: DocRef, *, client, workdir: Path) -> RawDoc: ...

    # optional; the default yields nothing and the collection has no
    # relations member. Called once per parsed document, so an edge is
    # discovered where its source document is.
    def relations(self, doc: CanonicalDoc) -> Iterator[Edge]: ...

    # optional, for a collection whose profile declares a validity axis
    # (05 §5.1): what THIS version states ends ANOTHER Work's validity —
    # `(key, day)` pairs, the Work by one of its canonical ids (05 §5.2)
    # and the ISO day it is no longer in force from. The node applies them
    # by key, in either order of arrival, to the end of that Work's chain
    # (docs/notes/normattiva-multivigenza-review.md §3.2, case 2).
    def closures(self, doc: CanonicalDoc) -> Iterator[tuple[str, str]]: ...

    # ---- adopted from the EUR-Lex5 review (*amended 2026-11-23*, architecture;
    # docs/notes/rag-engine-handoff-2026-11-21.md §1). Each read with a default:
    # a plugin without it behaves as before.

    # optional: the ids this unit was HELD UNDER before, where its id derives
    # from something that can change (a form, a day). Discovery retires a
    # row held under one of them at the same locator — out of every index,
    # its validity forgotten, KEPT AND DEGRADED, never an error (one unit,
    # one document; *amended 2026-11-29*, operator: "Keep the newer and mark
    # it as degraded": `in_scope` 3, its reason in the manifest's `degraded`
    # table, `by` the document in use; app/engines/discovery.py, `louise dev
    # retire-superseded`)
    def superseded_ids(self, ref: DocRef) -> list[str]: ...

    # optional: the bytes a parse of this row reads, where the row's `size`
    # misleads (a zip's members unpacked, from its central directory) — the
    # parse pool's memory admission (app/engines/plugin_io.py `parse_size`). None:
    # the row's size
    def parse_size(self, row) -> int | None: ...

    # optional class attribute, for a validity axis whose base holds
    # ORIGINALS, not every version: a held amendment ends the text it
    # replaced (05 §5.1, chain rule 2; app/engines/validity.py). Kept in the manifest
    # (`validity_changes_end`); a collection whose origin dates every version
    # leaves it False and keeps the origin's word
    VALIDITY_ENDS_AT_AMENDMENT: bool = False
```

An acquisition's `UnitFetcher.prepare` may raise `spec.HeldBack` (*amended
2026-11-23*): a bulk the pass must use first is there and cannot be used,
so the pass ends for that collection, deferred and said, and the origin's
per-unit API is never asked (CLAUDE.md, bulk first). A legal reference
source's `ArticleNotes.changed` gives the words for a text amended since
its held version (app/ask/articles.py).

**The backend template** (*amended 2026-10-30*, operator: "All collections
must share the same kind of backend … any collection must fall in a
'template'. Depending on the future needs we can add cases to the
backend"). For each origin form it reads, a source names the template the
form falls in (`app/engines/backend.py`):
- **member**: each record is addressed in the origin itself and read where it lies;
- **container-pack**: one Parquet pack per container, built in one pass by one builder;
- **dump-pack**: a pack directory built by resumable passes under one writer.

Each template's machinery is one implementation shared by every source in
it, and the derived data it builds lives where 07 §7.8 puts it. A source
whose origin fits no template is not given a private variant: a template
is added. docs/notes/collection-backend.md has the contracts and which
collection falls in which.

`Edge` is `{to: str, type: str}` — the uid the edge points at and the
plugin's own name for the kind of edge. The platform supplies the other
two fields 09 §9.14 requires: `from`, which is the document's own uid,
and `snapshot`, the snapshot in which the edge is first listed, which
the plugin cannot know. An edge may point at a uid this collection does
not hold; a dangling edge is data, not an error (05 §5.5).

`protocol_version` is a class attribute the plugin declares; the
platform refuses to load a plugin whose version it does not implement,
and the version is part of the image the Codex names by digest (§7.4).
`PARSER_VERSION` is bumped when and only when `parse()` produces
different output for some input. A bump is never a new snapshot of the
same collection: the Codex names `parser.version`, so the collection
that carries the new parser is a daughter (§2.7, `continues`) unless
`records-vs-origin` under the new image proves it equivalent (§3.4), in
which case nothing changes. While nothing official has been published
from the collection, it is re-created instead, carrying what is
identical (RULE 1, 02 §2.4 A1c; operator, 2026-10-24).

The classes are the plugin's **defaults**, because they are properties
of the source: `hold collection create` copies them into the Codex, and
the Codex is authoritative from then on — `license.class`, `privacy`,
`modality` and `erasure` are read from the Codex and never from the
plugin (§2.1). A recipe (§6.6) may tighten a class the plugin declares
— yellow to red, public to never-share — and never loosen it: a
hand-populated folder under a plugin may hold material its author never
saw. What each licence and privacy class permits is the table in §4.4.

`corpus_provider` and `corpus_attribution` are declared beside the
classes and for the same reason — they are properties of the source,
not of a creator's judgement — and `create` copies them into the
`kind: "corpus"` entry of `credits` (02 §2.7). They are NOT tightenable
and not overridable: a recipe may make a collection stricter about what
it shares, and may not restate whom the text is from. Every plugin
declares them, GREEN ONES INCLUDED: a public-domain corpus compels no
attribution and gets one anyway, because a provider that asks nothing is
still the provider, and a rule with an exception is a rule someone will
land on the wrong side of.
`modality` decides which encoders and rerankers are eligible: a Codex
whose encoder declares another modality than the plugin is refused at
`create` and at boot, the same class of error as a space mismatch
(§2.4). `erasure: erasable` requires `privacy: never-share`, and `hold
records build` refuses the pair — erasable with any privacy that lets a
part travel — because sharing cannot un-publish: once a part is
served, no later snapshot reaches the peers holding it (§4.4; §1,
promise 7). An erasable collection is built and searched like any
other; what it may not do is leave the peer.

### The types

The three shapes the methods exchange are these; 09 §9.17 carries their
exact fields.

```
DocRef        {source_id, native_id, locator, extra, deleted}
RawDoc        {ref, bytes, origin_hash}
DiscoverState {corpus_root, cursor, committed(uid)}
```

*Discover* enumerates documents cheaply, without reading them. It reads
only the local corpus directory that acquisition populated
(`DiscoverState.corpus_root`); a plugin never opens a network
connection — every byte that arrives on a peer arrives through the
acquisition spec (§6.2) and the budget (§4.3). A `DocRef` names one
document: `native_id`, a `locator` — the origin locator of §6.4, the
path of the document's origin bytes relative to the origin base plus,
where it is a member of a container, the member offset — and `extra`,
discovery-time hints the
platform consumes and discards. Discovery keeps a **cursor** in the
collection's state directory so that a scan that is interrupted
continues, never restarts. The cursor is the platform's, written
through `DiscoverState`: a container is staged when its last ref has
been yielded and promoted into the saved cursor only when
`committed(uid)` says the manifest has durably committed that ref. The
cursor therefore never runs ahead of the manifest: after an
interruption the next scan skips exactly the containers whose rows are
committed and re-enumerates the one in flight. A container modified
during the scan is not staged. A plugin writes cursor state by no
other route.

`fetch()` and `parse()` may be called long after discovery with a
`DocRef` rebuilt from the manifest, carrying `source_id`, `native_id`
and `locator` and nothing else. Everything `parse()` needs beyond the
bytes is encoded in the locator or derived from the bytes; nothing is
carried in `extra`.

### The uid rule

`uid = "<plugin>:<native_id>"` — exactly that, computed by the platform
from the `DocRef`, and what `parse()` returns as `uid` must equal it.
`native_id` is a **string**: the origin's own identifier, unique within
the plugin and stable for the life of the document — a PMID, a
Gutenberg ebook number, a Wikipedia page id, an ELI work key. The
platform never parses it, with one exception: parts sort records by
native_id (§2.2), and the plugin declares `native_id_order` — `numeric`
when every id is a decimal integer and integer order is the natural one,
`bytes` otherwise (UTF-8 byte order) — which `hold collection create`
writes as `slicing.order`. Where an origin's unique key is not usable as
an id, the plugin derives one by a pure function of that key, records
the rule beside itself, refuses a collision at discovery rather than
trusting it, and keeps the origin's own identifiers in `keys`. A plugin
has one `source_id`, equal to the Codex's `plugin`; a collection built
over a SHARD keeps the origin's `source_id`, so its uids and chunk ids
are the origin's.

### Fetch, and the error contract

*Fetch* returns the raw bytes of one document as a `RawDoc`, with
`origin_hash` = BLAKE2b-128 of that document's own origin bytes (§6.4).
Three things can go wrong, and the plugin says which:

| the plugin | means | the platform |
|---|---|---|
| raises `Deferred` | a transient condition: a locked file, a container still being written, a resource not yet there | retries later; records nothing on the document |
| raises `Unavailable` | the origin cannot supply this document — no text form exists, the entry is withdrawn | records it on the document, unprefixed; the document leaves every selection until a human intervenes or a later scan clears it |
| raises anything else | the plugin is broken | halts the stage for this collection and names the exception; no document is marked |

A plugin never converts a transient failure into `Unavailable`, and
never converts a corpus fact into an ordinary exception: the first hides
a hole in the collection behind a permanent mark, the second makes a
fact about the origin read as a blocked pipeline. Deferral is not
failure, and a container that cannot be enumerated is reported by
`discover()` as `Deferred` for its documents, never as documents with
an error.

### The deletion signal

A document the origin retracted — PubMed's `DeleteCitation`, a deleted
Wikipedia page — is reported by `discover()` as a `DocRef` with
`deleted: true` and the origin's reason in `extra.reason`. The record
keeps its row, leaves every stage, and `hold records build` writes the
tombstone into the next snapshot's `delta.tombstoned` (§2.2). Deletion
is never expressed as an error, and never as absence: a document the
scan does not report is unchanged. Under `erasure: append-only` a
removal still needs a tombstone with a reason; amendment and repeal are
metadata — `in_force` in the record's `extra`, the relation in the
relations member (§5.5) — never a tombstone.
The document leaves every index the peer holds it in before its
tombstone is written (*amended 2026-11-07*,
docs/notes/pubmed-updatefiles.md). Where a later unit of the origin
supersedes an earlier one's document (PubMed's update files), the plugin
gives each locator its place in the origin's order, and discovery applies
a document's refs by that order, never by arrival: a ref from an earlier
unit than the one held changes nothing.

### Parse

*Parse* turns the bytes into the one shape every source produces:

```python
@dataclass(frozen=True)
class CanonicalDoc:
    uid: str                        # "pubmed:38112034" — equal to "<plugin>:<native_id>"
    title: str
    creators: list[str]
    language: str                   # ISO 639-1 (639-3 where no two-letter code exists); "und" when unknown
    date: str | None                # ISO 8601, "YYYY", "YYYY-MM" or "YYYY-MM-DD"
    subjects: list[str]
    keys: list[str]                 # canonical entity ids this document is about: "<namespace>:<id>" (§5.2)
    extra: dict[str, Any]           # plugin-defined, fixed keys; origin_url for a red source
    sections: list[tuple[str, str]] # (heading, text), in order
    figures: list[Figure]           # the plates, in order of first appearance; [] when none
    origin_hash: str                # BLAKE2b-128 of this document's own origin bytes (§6.4)
```

```python
@dataclass(frozen=True)
class Figure:
    hash: str                       # H over `data` — SHA-256, not BLAKE2b (09 §9.5)
    media_type: str                 # the origin's type, whatever it is — every plate is
                                    # carried; 08 §8.7's closed list binds display only
                                    # (amended 2026-10-25, "Every plate")
    bytes: int                      # len(data)
    seq: int                        # order of first appearance in the text, from 0
    data: bytes                     # the plate itself; the only field that does not
                                    # reach the record line — it goes to the container
```

A plugin whose source carries no plates returns `[]` and is done: the
protocol is what the platform may CALL, not what a source happens to
hold. A plugin that DOES yield figures leaves the caption in `sections`
where the text is — a caption is text, it is what a search matches, and
a reader holding no plates still wants it — so a figure appears twice, in
two different roles, and that is deliberate.

Everything downstream — chunking, records, indexes, vectors — works on
`CanonicalDoc` and never on a source's native form. The platform, not
the plugin, **cleans** the sections between the parser and the record
(§6.3): the `sections` written into the record are the cleaned text —
UTF-8, NFC, LF newlines, no trailing whitespace — and `content_hash`
covers exactly that (§2.3, 09 §9.5). A document with no sections is
still a record, with zero chunks; only `Unavailable` removes a document.
A red-class source sets `extra.origin_url`, the page a reader shows in
place of the text; its records travel as pointer records, `sections`
empty, and the text stays on the peers that fetched it (§4.4).

A plugin may add cheaper accessors for its own stages — `prepare(row)`
and `prepare_key(row)` build a per-container cache once, ahead of the
stage that reads it; `read_metadata`, `read_chapters` and `read_text`
read one part of a document — but the platform never *requires* them:
every stage falls back to `fetch` and `parse`, and any other method is
ignored.

### Issues: the origin's inconsistencies

*Amended 2026-10-25 (operator: "Add any inconsistency found in the
corpora in a report. Make the parsers such that on a regular basis any
inconsistency is logged and flagged"; the report is
`notes/corpus-inconsistencies.md`).* An origin is not always consistent
with itself: a book without its catalogue entry, an epub naming an image
it does not hold, a citation with no date of any kind. Where `parse`
meets one and works around it — reads the next form, drops the broken
reference, leaves a field null — it says so, as data:

```python
@dataclass(frozen=True)
class Issue:
    code: str                       # one the plugin declares in ISSUES
    detail: str                     # which file, element or value, in plain words

CanonicalDoc.issues: list[Issue]    # [] when the parse met none
ISSUES: dict[str, str]              # the plugin's codes, each with a one-line meaning
```

An issue is never part of the record. No record line, `content_hash`,
`origin_hash` or chunk carries it, so a parser that reports one more or
one fewer changes no byte any peer holds: it is not output in
`PARSER_VERSION`'s sense, and reporting it bumps nothing. A code a plugin
does not declare is refused when recorded. The platform has codes of its
own for what it checks itself: `cutoff-undated`, a record without the
date its `cutoff_rule` reads (§6.2).

Whoever runs the parse records what it met in the collection's state
database (07 §7.8) — `hold records build` for every record it parses,
on every build, the cutoff check included; the node's metadata stage for
every document it extracts, for the codes that stage's read examines —
keyed (uid, code): per document the codes the parse checked are deleted,
then what it met is inserted, so a re-parse replaces them and an origin
that was fixed clears them. Each issue is logged once, when it is first
recorded, and once when it clears, with the collection's name. They are
FLAGGED, never errors: the document is parsed, kept and served; `hold
collection show`, `node health` and the Library's card count them per
code, and `hold issues list` lists them (07 §7.3). Where an origin
cannot supply a document at all, that is still `Unavailable` (above),
not an issue.

### The terms text

A yellow or red source ships its terms as published, byte-exact, at a
path the acquisition spec names (`terms_text_path`; the repository marks
the file binary so no checkout converts its line endings). `hold
collection create` hashes it into `license.terms_sha256`; `hold records
build` copies it into the SHARD as `LICENSE-TERMS`; the acknowledgement
of §4.4 is a timestamp and that hash (09 §9.13). A green source ships
none and its Codex carries `terms_sha256: null`.

## 6.2 Acquisition

**The origin's dumps held in the corpus** (*amended 2026-11-17*, operator:
"Delete the monthly snapshots once used, the peers can reasonably check the
compliancy"). An origin of dated dumps whose provider serves its runs for a
window only (Wikimedia): the previous run's files are deleted from the
corpus once the snapshot built from the next run is published and the
annotations cascade it triggers has started, never before
(docs/notes/collection-updates.md §3). This is about the origin's files in
the corpus; Louise's own snapshots and parts follow 02 §2.3. Compliance
stays checkable by re-fetching from the origin while it serves the run.
When it no longer does, the snapshots built from it are reproducible only
from peers (02 §2.2, `origin_reachable_until`).

**Whether the origin keeps its versions** (*amended 2026-10-25*,
operator: "what really matters in the end is the verifiability"). A plugin
declares `origin_versions`: `"history"` when the origin keeps earlier
versions a verifier can still fetch (Wikipedia and Wikidata by revision
id, Normattiva by the version in force), `"replaces"` when it overwrites
in place (Project Gutenberg rewrites a book under the same number). A
superseded part version is kept only under `"history"` (02 §2.3, 01
promise 7). A plugin that declares nothing keeps (`"history"`). A third
value, `"history-until-baseline"` (*amended 2026-11-07*, operator: C,
docs/notes/pubmed-updatefiles.md §5), is an origin that keeps its history
for one period of its own and removes it when the next begins: the plugin
declares `origin_period(origin)`, the period of the unit a record's
`origin` names, later periods larger. A superseded version is kept as
under `"history"` while the origin keeps the units that verify it, and is
dropped once every record of it names a period before the one its part's
current version names — by the producer when it freezes the snapshot that
re-issues the part, by a peer when it promotes the new version. The
current version is never dropped, nor a version with a record the plugin
cannot place. pubmed declares it: NLM keeps the baseline and every update
file of a baseline year at their paths until it publishes the next
baseline, and removes them then; its period is the year in the container's
name (`pubmed26n1401.xml.gz`: 26). deposit and embedded declare
nothing until their origins are checked. The
declaration is the plugin's and outside the Codex: it decides what a node
keeps, never a byte that is hashed.

A plugin that fetches its own corpus ships an **acquisition spec**:
transport (HTTPS, rsync, a model hub, a torrent), base URL, how the
origin lists its files, how it checksums them, how it publishes updates
(a directory of update files, dated dumps, a full resync), and the
etiquette the origin asks for — connections, bandwidth, hours. Secrets
are referenced by file path, never by value.

Where an origin asks a client to declare who it is — an HTTP User-Agent,
a request parameter (NCBI's `tool`) — the node declares **its peer id**
(its public key, 09 §9.2), or **the name its operator sets** in
platform.toml `[node] fetch_identity` (07 §7.8; `louise node identity
set`, or the Network tab), or "Project Louise" on a node with no key; with
the project's contact URL and the client library where the origin's
policy asks for them, and never a person's name or address unless the
operator writes it (*amended 2026-12-08*, operator: "the fetch workers
shall identify themselves as 'Project Louise' in case the fetching
requires them to declare a user identity; in production this shall be
changed to the peer id by default or customizable", and the same day:
"Implement the default peer id identity and the customized identity and
set my customized identity to 'Project Louise'"). It is read at every
request, so a change needs no restart (a torrent session's trackers hear
it at the session's next start). One module writes it
(`app/store/fetch_identity.py`); a fetch that declares nothing stays as it is.

The spec has two halves, and 09 §9.17 lists which field is in which.
What **identifies** the origin enters the Codex as `origin.spec`,
serialised in the canonical form of 09 §9.1, and is therefore part of
the collection's identity: the transport, the origin's own URL (never a
mirror), the layout and how the complete listing is enumerated, the
checksum scheme, the update form, and for a dated-dump origin the FIRST
run it was built from (*amended 2026-11-17*: later runs are named by each
snapshot, 09 §9.4 `origin_run`, never by the Codex). A record of such an
origin locates its unit by the origin's own key, resolved in the snapshot's
run (§6.4, amended the same day, "Choice B"), so a new run re-issues only
the parts whose documents changed. What is **local** stays out of it: mirrors, etiquette, the
profiles and their estimated sizes, the probe file, and every path,
including the terms file and any key or token. Two peers that create
the same collection from the same plugin write the same `origin` block
byte for byte.

Beside the spec, the Codex `origin` block records four things the
plugin declares and a snapshot cannot be computed without (§2.2):

- `clock` — the IANA zone of the origin's own clock, in which the
  cutoff instant is 00:00:00 on `update.day` (`America/New_York` for
  PubMed, `UTC` for the Wikimedia dumps);
- `cutoff_rule` — how the origin's state at an instant is enumerated,
  so a peer fetching days after the cutoff reproduces the snapshot the
  cutoff names: for an origin of dated dumps, the last dump published
  before the instant (Wikipedia); for an origin of update files, the
  files published before it (PubMed); for a listing with a per-record
  date, the records whose date is at or before it (Gutenberg, by the
  release date). A record without the date the rule needs is excluded
  and counted, never kept — and never silently: it is a defect to fix,
  recorded on every build as the issue `cutoff-undated` (§6.1) whether
  or not the build has a cutoff, and named in the build's log when one
  excludes it (*amended 2026-10-25*, operator, "Dateless records, choice
  A": "A record a dated snapshot cannot place is a defect to fix, never a
  silent exclusion"). *Amended 2026-12-12* (operator, "B, build the fixes
  and the weekly snapshots"): where the origin REPLACES a record in place
  and dates it by its LAST CHANGE (the Met's `metadataDate`, the Louvre's
  `modified`), a record dated after the cutoff is not the record at the
  cutoff, and its state then is gone: the build to that period REFUSES it
  rather than leave it out. Such an origin's fetch is held from the cutoff
  until that period's snapshot is made, a week at most; a period whose
  build still meets one is recorded missed, and the next period's
  snapshot follows. Between two periods, a snapshot within the period (09
  §9.4) is made every week where records changed (app/hold/update.py,
  the live chain; app/acquire/cutoff_hold.py);
- `unit` — how a record's origin bytes are reached (§6.4);
- `form` — which origin form was taken, and why (§6.4).

A **profile** — `demo`, `starter`, `full`, a language — is a named
selection of the collection's slices and nothing else; it decides which
members a peer holds, never what a snapshot contains. A capped selection
(three books of Gutenberg) is a fetch that does not complete, and `hold
snapshot create` refuses while the fetch for its cutoff is incomplete
(§2.2). The listing is enumerated in full whatever the profile.

The spec's one contract: **the origin's complete listing is enumerated
per pass and recorded**. Every progress figure and every estimate a
peer shows depends on knowing the denominator, and a partial listing
makes them lie.

The platform runs the spec. It resumes at byte granularity, draws from
the peer's single bandwidth budget (§4.3), and does not move a byte of a
yellow or red source before the acknowledgement of §4.4 is recorded. A
spec with several endpoints names a **probe file**, a small file at its
official relative path; a mirror that cannot serve it has another layout
and is not used. A destination file already present at the origin's
declared size is checksummed and adopted, never re-fetched. An origin
that is an API is still a spec: its listing is the API's catalogue and
its files are the per-document responses, fetched by the platform at
the cutoff into the corpus directory — the plugin's `discover()` and
`fetch()` then read them there like any other origin.

**Bulk first** (*amended 2026-11-14*, operator: "every time there is a
bulk download that saves a relevant amount of single requests to the
source, we start from the bulk download first"). Where the origin also
publishes a BULK form of what the per-unit origin serves — a dump, an
archive, an export — the acquisition reads from the bulk first and asks
the per-unit origin only for what the bulk cannot give: what it lacks,
and what changed after its date. The bulk is a TRANSPORT, never the
origin. It is local, like a mirror, outside `origin.spec` and the Codex,
and the collection's identity and `origin.form` stay the per-unit
origin's: a peer fed from the bulk and one fed unit by unit write the
same Codex and the same bytes, and `records-vs-origin` re-fetches from the
per-unit origin, never the bulk. A byte is taken from a bulk only when
it is provably the origin's: by a checksum the origin publishes, or,
where it publishes none, by the name and size the origin's own listing
states for that unit, and nothing modified since the bulk's date by the
origin's own dates — or by PROVENANCE (*amended 2026-11-14*, NeuRIS): a
bulk the origin itself publishes and names from its own API is the origin's
bytes as of its build, taken only for the unit the listing names now (the
same identifier and the same version date in the member's path), each
member's own integrity check holding, and with `records-vs-origin` still
re-fetching per unit from the API, never from the bulk
(app/acquire/neuris_snapshot.py). A bulk read through a declared mapping is exempt from
the probe file's same-layout rule above. "Relevant" is counted by the
acquisition's dry run as the share of requests the bulk would answer;
a bulk that answers none is not configured. The worked case is EUR-Lex:
the Data Dump answers the items of acts in force and each work's tree
(app/acquire/datadump.py, work_trees.py; measured on Italian, 33 % of the
units, about 20 % of the requests and 43 % of the bytes; the operator,
2026-11-14: "Assume that cellar always updates the date when a file is
changed").

## 6.3 Chunking, per layer

A collection declares its **layers** once, at creation: one chunker per
layer, and a rule that puts every document in exactly one layer. The
common case is one layer, and then the layer simply is the collection's
chunker. Layers exist for corpora whose documents come in kinds that
should be cut differently — abstracts and full papers — while staying in
one space.

The chunkers are platform code, registered by id; a new chunker is a
reviewed addition to the platform with its own version, never a global
setting. Every input a chunker takes other than the cleaned text is a
parameter in its layer block, so the layer — id, version and params — is
what `space_id` hashes (§2.4); a chunker reads no node configuration.

| id | cuts | params | overlap |
|---|---|---|---|
| `fixed` | windows of `tokens` with `overlap` between neighbours, paragraph-aligned; a paragraph larger than the window is split hard | `{tokens, overlap}` | by construction |
| `cdc` | content-defined boundaries from a rolling hash over the text, per section, between `min` and `max` characters and concentrated near `target`; an edit moves only its own neighbourhood | `{target, min, max}` | none |
| `abstract` | one chunk per record: title and sections joined | none | none |
| `verbatim` | one chunk per section, exactly as the plugin emitted it — the chunking a pre-embedded archive delivered, preserved so its vectors map one to one | none | none |
| `wikidata-text` | per section — one per language of a Wikidata entity's textified form (the parser's, §6.4) — windows of at most `max_tokens` tokens of the tokenizer `tokenizer` names by sha256, split at the textifier's own statement boundaries as Wikimedia's `chunk_item_text` splits them (code vendored at pinned commits), so a chunk of ours is a chunk of theirs for the same text; no overlap. *Added 2026-10-19, docs/notes/wikidata-build-plan.md* | `{max_tokens, tokenizer}` | none |

```
layers: [{chunker: {id: "verbatim", version: 1, params: {}},     rule: "archive:upstash-wikipedia-2024-06"},
         {chunker: {id: "cdc", version: 1, params: {target: 4000, min: 1000, max: 8000}}, rule: "default"}]
```

A layer's **rule** is one of three forms: `default`, every document;
`archive:<archive id>`, the documents a pre-embedded archive covers —
read from that archive's `coverage` in the Codex's `credits` (02 §2.7),
so the rule is computable from the record and the Codex alone, and a
platform build cannot move a document between layers. Only the
`kind: "archive"` entries are read here: the corpus and community
entries carry `coverage: "all"` because they are owed for everything,
and a layer rule that read them would put every document in the first
layer;
`field:<name>=<value>`, the documents whose record field (a top-level
field, or `extra.<key>`) has that value. Rules are
evaluated in list order and the first match wins; the last layer's rule
is `default` and no other layer's is.

A **chunk id** is `<uid>:<seq>:<chunker version>`, `seq` counting from 0
over the document's chunks in section order; the chunker id is implied
by the document's layer, which is derived from the Codex's rules and
the record's own fields — never stored in the record (02 §2.3), so
there is one answer to which chunker cut a document and it is always
the current one. A chunk's hash is BLAKE2b-128 of its text. The
overlap that T1 measures (§3.5) holds by construction for `fixed`
layers only; the band applies to those and is skipped for the others.

**What a changed record costs.** When a record's `content_hash` changes
it is recut, and its vectors are carried over **by chunk hash, never by
chunk id**: the peer maps the hashes of the chunks it already holds for
that record to their vectors, and every recut chunk whose hash is in
that map keeps its vector under whatever id it now has. Only a chunk
whose text is new is embedded, and a vector whose hash no longer appears
is dropped. The map is local — a peer rebuilds it from the records and
vectors it already holds — so nothing new travels and no format carries
it.

Matching on the hash and not the id is what makes the rule worth having.
`seq` is a position, so inserting one paragraph at the top of an article
shifts the id of every chunk after it while changing the text of none of
them; matched by id, correcting one word would re-embed the whole
document — the very cost `cdc` exists to avoid, returning through the
index instead of the character offset. Matched by hash, an inserted
paragraph costs one chunk in every family: `cdc` and `verbatim` because
their boundaries follow the text, `fixed` because the unchanged prefix
before the edit still hashes the same and only the tail is re-embedded.

*Amended 2026-10-12 (RULE 1; docs/notes/normattiva-multivigenza-review.md
§3.5):* in a VERSIONED collection — one whose Codex `profile` declares a
validity axis (09 §9.3) — the map crosses records. A chunk whose text
another record of the collection already holds a vector for is carried
under its new id and never embedded again, because a space is a function
from cleaned text to vectors (02 §2.4) and the same text has one vector;
each version of an act shares most of its articles with the one before.
Measured on the constitutional laws' 95 versions, every version together
holds 1.32× the distinct article texts of the latest ones, not 6×. The
map stays local — the peer keeps the hash of every chunk text it holds a
vector for — so nothing new travels.

*Amended 2026-10-21 (invariant 12, RULE 1):* a holder stands for a text
only while its own vectors are current — made at the current embed
version, not marked for replacement — and only while the row under its
chunk id still holds that text. The hash table names whichever record
wrote a text last and says nothing of the run that made its vector;
when a collection's vectors are made again (`hold vectors reembed`,
07 §7.3) every holder still points at a vector being replaced, and
carrying one would mark a record re-embedded with the old run's bytes.
So a re-embed crosses records too: a text shared by versions is encoded
once, by the first version re-embedded, and carried from it to the rest.

Chunking is a pure function of the cleaned text and the layer's chunker
version. Two peers with the same platform image cut the same document
into the same chunks with the same ids, or a check fails and names the
document. Any change to chunking or cleaning bumps the version of the
thing that changed, explicitly. A chunker id and version once named by
a published Codex stay callable in every later platform image; a
release that removes one names the collections it orphans.

**Cleaning is the platform's**, not the plugin's: it runs between
`parse()` and the record, the same code for every source, and the
record's `sections` are its output (§6.1). `cleaning_version` is a
property of the platform image, read from the Codex and from nowhere
else — a node has no global chunk or cleaning version.

A cleaning change re-derives every record, so it is not a sister: a
sister inherits the corpus, and there is no corpus to inherit when the
cleaned text has moved (02 §2.7). It is a new collection over the same
origin — and not a corrective sister either, however much better the
new cleaning is, because cleaning that merely drops what a reader
wanted fails no check: the records still reproduce, the chunks still
recompute (03 §3.4, §3.6). A cleaner that is non-deterministic is a
different matter, and a defect like any other. The re-derivation is
the price of a record that means one thing, and `cleaning_version` is
in `space_id` so that no vector outlives the text it was computed
from.

The source's declared **mutability** decides the chunker a plugin puts
in its `default_layers`: an immutable source —
documents are final once published, growth is append-only — takes
`fixed` chunks with overlap: simpler, better recall, nothing is ever
re-cut. A mutable source — documents are revised indefinitely — takes
`cdc` chunks that cut on the text itself, so one edited paragraph
disturbs only its own neighbourhood instead of shifting every boundary
after it and re-embedding a document for a typo. The switch is about the
cost of re-chunking, not the frequency of change: Gutenberg adds books
daily and is immutable. The layer's `chunker.id` is always what counts:
a plugin over a mutable origin may declare `abstract` or a
structure-aware chunker contributed to the registry, and a Codex naming
it is valid for either mutability.

## 6.4 Fidelity to the origin

**A PLUGIN KEEPS EVERYTHING THE ORIGIN SAYS ABOUT ITS ENTITY** (01,
promise 9). What it may prune is content that is not about the entity,
and that is a closed list of four:

  (a) wrapping and markup — XML tags, wikitext syntax;
  (b) common headers and boilerplate — a licence header on every text,
      a dump's page chrome, a provider's banner;
  (c) the date the entity entered our corpus — a date about the ENTITY
      is the entity's own and stays;
  (d) what the provider wrapped around the entity — the formats it
      offers for download, download counts, mirror bookkeeping.

Everything else goes into the record: ids, dates, authors and their
identifiers, subjects and categories and keywords, classifications,
publication details, language, structure. A §9.5 top-level key where
there is a natural home, `extra` otherwise.

So "we have no use for it" does not license a drop, and `extra` is where
a plugin puts what §9.5 has no key for. `extra`'s keys are fixed for the
collection's life, so the question "should this field be in the record?"
is answered ONCE, before `hold collection create`, and answering it
wrongly costs a new collection rather than a patch. A field whose
category is genuinely unclear — (d) or the entity's own — goes to the
operator; §6.1's plugin note is where the answer is recorded, beside the
FORM choice.

Within those four a plugin drops what it must — the ePub when the plain
text is the form kept, markup, a dump's index files. Nothing else is
**pruned** unless a rule is written in the plugin's guidelines and in its
Codex form before the collection is created (wikidata's scholarly
articles are the case; CLAUDE.md invariant 11, operator 2026-10-24:
"nothing is pruned unless written"); cost is answered by what is
embedded, never by leaving entities out of the records. And nothing may
alter a record in a way that prevents reproducing it from the origin. Concretely: every record's
`origin_hash` is the hash of the bytes it was parsed from, and the Codex
names the acquisition spec and parser version that produced it, so a
verifier can re-fetch a sample and re-parse it (§3.2). A record with no
`origin_hash` is refused at build.

"The bytes it was parsed from" are this document's own origin bytes —
a Gutenberg book's `.txt`; one PubMed article's XML; one Wikipedia
page's as the multistream index extracts it — and `origin_hash` is
BLAKE2b-128 of them, 32 lowercase hex, no prefix (09 §9.1).

**The unit of verification is the unit a query returns.** A book for
Gutenberg, an article for PubMed, a page for Wikipedia: one record, one
`origin_hash`, one thing anyone can check. What the origin happens to
ship them in does not change what a reader asked for, and so must not
change what can be verified. A container-wide hash would answer a
question nobody asks — "do these thirty thousand abstracts verify?" —
and would leave the one that is asked unanswerable without fetching all
of them. It would also break the red class outright (04 §4.4): every
peer holding PubMed fetches article text from the origin one article at
a time, and could not check a single one of them against a hash that
covers a container.

Two guarantees are separate and stay separate. The ORIGIN's own
checksums — PubMed's `.md5` beside each container — verify that a FETCH
arrived intact; the acquisition spec declares them and the platform
applies them (§6.2). `origin_hash` verifies that a RECORD is faithful
to the document it was parsed from. Conflating the two buys the first's
provenance at the cost of the second's granularity, which is the wrong
trade: the fetch is checked once, the record is checked forever.

**A parser whose text depends on other units of the same origin**
(*amended 2026-10-19*, docs/notes/wikidata-build-plan.md §2). A Wikidata
entity's text names the labels of the entities its statements point at —
other lines of the same dump. The plugin builds a derived table of the
PINNED origin (the label table: id → label per language) in its first
pass over it and reads it in `parse()`; `origin.form` says which part of
the text comes from it. `origin_hash` keeps covering the document's own
bytes — the unit a query returns — and a verifier reproduces the record
from the same dump, whose identity the Codex pins (`origin.spec.files`),
rebuilding the table the same way. The table is local and derived, never
a member. A parser runs NO service beside it (*amended 2026-10-19*, the
operator's D4): what a text needs formatted — a date by its precision and
calendar, a coordinate, a quantity — the parser formats in code of its
own, so the text is a function of the origin and the platform image
alone, and a verifier needs nothing running to reproduce it.

Where the document is a member of a container, how it is extracted is
part of the parser, pinned by the platform image, and a change to it
bumps `PARSER_VERSION` — so two peers on one image cut the same bytes
and hash the same value. Every record carries `origin`: the locator of
its own bytes — a URL, or a path relative to the origin base followed
by the member the plugin extracted — so `records-vs-origin` knows what
to re-fetch without the producer's manifest. The locator is the
`DocRef.locator` discovery produced (§6.1); an absolute path never
enters a record.

**A unit located by the origin's own key** (*amended 2026-11-17*,
operator: "Choice B"; 09 §9.5). An origin of dated dumps places each
document elsewhere in every run, so a locator naming the place moves every
line at every run. Such a plugin may name each unit by a key the origin
keeps across runs, in the run-free name of its file, and resolve it in the
run the snapshot names. The origin's own index of that run answers where
the unit is: Wikimedia's multistream index for a page. Where the origin
publishes no index, the node builds one from the run in one pass, on the
parse pool. Either way the key's table is DERIVED data, placed by
app/store/derived.py and keyed on the index's or the dump's physical identity
(07 §7.8). It is rebuilt when that file changes, never exchanged, and
answers a lookup without reading the index. The plugin declares this
(`origin_key`, app/engines/keyed_origin.py) from the parser version that writes
the form. A collection whose Codex names an earlier parser keeps writing
and reading the earlier locator until it is re-created (§6.1
`PARSER_VERSION`). The manifest's locator stays the node's own, the bytes'
place in this node's copy, and only the record's `origin` changes form.
Wikipedia's form is 09 §9.5's.

**A record whose text a credited archive supplies is located in that
archive.** A layer may be drawn from a pre-embedded archive's own text
rather than from the origin the acquisition spec names — Wikipedia's
first layer is Upstash's paragraphs, read verbatim so that the
archive's vectors attach one to one (§6.3). Such a record's `origin` is
a URL into the archive — its rows, under the archive's base as the
platform's registry declares it — and its `origin_hash` covers those
rows' bytes as the plugin extracts them. The archive must be one the
Codex credits (`kind: "archive"`, 02 §2.7): a record located in an
archive the credits do not name is refused at build, for the reason an
uncredited archive's vectors are refused at import (§6.6). An archive
that supplies vectors only — MedCPT for PubMed — locates nothing, and
its records stay where the acquisition spec says. `origin.spec` remains
the collection's own acquisition spec and locates every other record;
its shape does not change.

Where several origin forms exist for the same document, the plugin
chooses one and **records the choice with its reason** in the Codex, as
`origin.form`, at creation; the note beside the plugin explains the
choice and binds nothing. A different form is a different Codex. The
rule for a new plugin: prefer the form the origin itself versions and
checksums, at the lowest level of processing the parser can consume —
that is the form a verifier can re-fetch and reproduce byte for byte.
For a certified source the sealed form wins even when a structured form
would parse more robustly, because the seal covers what was parsed and
authenticity is the point; the parser's fragility is then pinned by the
platform image's digest and caught by `records-vs-origin`.

**Where only one form carries the figures, that form wins, and the cost
is named rather than discovered.** Gutenberg is the worked case: the
plates are in the epub and in nothing else the project holds, so a
collection that carries them takes the epub as its `origin.form` and
says so. The cost is that the two forms do not clean to the same text —
the plain-text edition is hard-wrapped and an epub's text is reflowable,
so `sections` differ, `content_hash` differs, and no vector computed
against the other form is admissible (09 §9.7). That is a corpus to
re-embed, and it is a decision to take with the number in hand, not a
surprise to meet during a build. It is also why the two are separate
collections rather than one amended: a Codex is never edited, and a
collection whose records gain plates is a new collection (02 §2.7).

## 6.5 Reference sources

Not everything should be embedded. Gene symbols, variant frequencies,
norm identifiers are lookup tables, and the right answer to a key is the
row, not a semantic neighbour. A **reference source** declares tables
with typed columns and a primary key, and typed **links** between tables
— variant → gene — that the query plan may follow (§5.2). It syncs from
its origin like a corpus source, and its rows enter answers as placed
facts, never as ranked results.

A reference source is **not a collection** in this version. It has no
Codex, no snapshots and no members; it is a set of node-local tables
that every peer syncs from the origin, and a query answers from what
this peer has synced. Sharing a reference source as a SHARD is a later
amendment.

```python
class ReferenceSource(Protocol):
    source_id: str
    protocol_version: int
    ref_version: int               # bumped when the schema or the derivation of rows from the origin changes
    license_class: LicenseClass    # the same gate as §6.1: no sync before the acknowledgement
    namespaces: list[str]          # the canonical-id namespaces this source owns: "hgnc", "rs", "eli"

    def schema(self) -> RefSchema: ...
    def sync(self, state: RefSyncState) -> Iterator[RefRecordBatch]: ...
```

A `RefSchema` names tables; a table names its columns, each typed
`TEXT`, `INTEGER` or `REAL`, and its primary key; a link names its
source table and column and its target table and column, and is
declared by the referencing table — the referenced source need not know
it exists (09 §9.17). `sync()` yields batches that each name one table;
the platform upserts rows by the table's primary key, so a sync is
idempotent and resumable; keys the schema does not declare are ignored,
a declared column missing from a row is an error. A yellow or red
reference source is not synced before its acknowledgement is recorded,
by the resolution of §4.4 and nothing re-implemented beside it.

Canonical ids are `<namespace>:<id>`, species- or
jurisdiction-qualified from the start (`hgnc:11998`, `rs:80359351`,
`eli:it:…`, `pmid:38112034`), and a namespace is owned by the reference
source that registers it. *Amended 2026-11-08* (legal-fr-de-eu.md §5.2):
`eli` is owned by `eli-refs` (app/refs/eli.py), which holds nothing and
routes a key by its jurisdiction to the one source declaring it
(`eli_jurisdiction`); a source finds a key in a column that is not its
table's primary key through `key_lookup(canonical) → (table, column,
value)`, on a column the table declares in `indexes`. A reference source may ship the **resolver**
§5.2 describes — `resolve(query) → entities`, `expand(entity) →
entities` — as a pure function of the query text and the tables' current
content; a resolver never returns a bare symbol.

*Amended 2026-11-18* (architecture's ruling; docs/notes/historical-languages.md):
**readings** of historical forms are reference sources, one per origin —
`wikisource-readings` (green: spellings and their modern forms, both
attested in it.wikisource's proofread scan pages dated by print year) and
`tlio` (red: TLIO's forms before 1400 with their lemma and definition,
synced only once its terms are acknowledged). A table row is a pair in
TEI P5's `<orig>`/`<reg>` vocabulary (app/refs/readings.py): `orig`, `reg`
where a modern form is attested, `kind` `replace` or `gloss`, `lemma`,
`gloss`, `lang`, `period_from`..`period_to`, `method`. No Codex: its
version is `ref_version` and a digest of the synced table. A form that is
itself a 1900s word gives no row. Applied at ask time only, to the copies
the reranker (05 §5.6) and the chat model read, by the record's own year.

*Amended 2026-12-26* (operator: "add the streets from OpenStreetMap";
docs/notes/client-interfaces.md §9): **the street map** (app/refs/streets.py) is
reference data held as the origin's own file and not as a table: Protomaps'
daily basemap, the first ~70 GB of its archive (levels 0 to 14 of the whole
world; the module says why), under `<LOUISE_ROOT>/streets/`. Its key is a tile's
number, which a position gives. Yellow, under the ODbL 1.0: nothing is fetched
or shown before its acknowledgement, and `© OpenStreetMap` is written wherever
it is drawn. It never enters a ranking or a prompt, and no peer is given it.

*Amended 2026-12-26* (operator: "yes, build the route to a destination with
BRouter"): **the roads** (app/refs/roads.py) are held the same way and under the
same licence, `<LOUISE_ROOT>/roads/`: BRouter's segments of the whole world,
~10 GB, and the words they are written in. A route is found on them by BRouter
itself, a program in the image, run on the node.

## 6.6 From a plugin to a collection

1. The plugin is added to the platform and released; the release image
   has a digest.
2. `hold collection create <plugin> --recipe FILE` writes the Codex and
   prints its id. The recipe is a TOML file carrying every Codex field
   the plugin does not default — the encoder and the rest of the `space`
   block (none, for a collection in the default encoder's space: a
   recipe that states no `space` block, and copies none with
   `--space-from`, takes Nemotron's, which `hold collection new`
   measures — 02 §2.4, *amended 2026-11-29* — and, where its records
   carry figures (`record_line` 2 or 3), the platform's figures side
   with it, its engine the node's figure load — docs/notes/
   figure-embeddings.md D8, *amended 2026-12-15*), the descriptive block, the work parameter, the validation
   plan, the publication kind, and the archives this collection will
   draw vectors from, by id, which `create` expands into `credits` from
   the platform's registry (02 §2.7) — and any default it tightens; the
   plugin supplies
   `plugin`, `origin`, `parser`, `layers`, `slicing`, the classes, the
   cadence and the CORPUS PROVIDER, and the platform supplies the
   toolchain digests. `credits` is assembled from all three and from
   nothing a creator writes: the corpus entry from the plugin's declared
   provider and attribution, the archive entries from the recipe's
   `archives` expanded through the registry, and the community entry
   from `embedding` — present when it is `"open"` or `"endorsed"`,
   absent when it is `"certifier-only"`. A recipe that tried to name a
   corpus or community credit is refused: those are facts about the
   plugin and the collection's own policy, and a creator free to phrase
   them could phrase them away. The
   calibration comes first and needs no record: the calibration set is
   a corpus-independent file shipped with the platform, `create` embeds
   it with the named encoder — at the endpoint `--encoder` gives, on its
   `--api`, asking for the model its URL names or `--embed-model` names
   (`--query-model` for the query side), never the space's label, and
   refused before anything is written where neither names one (07 §7.8,
   *amended 2026-10-09*) — running the engine the recipe declares,
   which the Codex freezes beside the vectors it produced (§2.4), and in
   an asymmetric space with the query encoder too —
   writes the reference vectors' hashes into
   `space.calibration` and their envelope into `space.envelope`, and
   stores the vectors as the SHARD member `calibration/<set>.safetensors`
   (§2.4, 09 §9.12). Where no `--encoder` is given — the Library gives
   none — the node determines all of it (*amended 2026-10-25*, RULE 2):
   its model server, and on it the model whose stated run loads exactly
   the recipe's `space.encoder.weights` (the query side's its own), a
   model's name never deciding (07 §7.4); where none does, the refusal
   names the encoder to install and nothing is written. The recipe
   itself, for a create that names only a plugin and a local name, is
   the node's `recipes/<plugin>.toml` (07 §7.8). A pair space's set is the exception: 512 pairs drawn
   beforehand from the collection's records by a fixed rule, given to
   `create` as a file and carried in the member (09 §9.12, *amended
   2026-10-08*). The Codex's hash is the collection's identity.
3. `hold collection ack` prints the terms and records the
   acknowledgement (§4.4). For a yellow or red collection nothing below
   runs before it.
4. `hold records fetch` runs the acquisition spec to the cutoff; `hold
   records build` parses, cleans, slices, cuts into parts and hashes; `hold
   snapshot create` freezes the first snapshot.
5. `hold vectors build` embeds — all of it, some of it, or none; the
   collection's TOML says which (`off`, `on-demand`, `all`, §7.8), and
   the coverage map says how much. Vectors computed on demand by a
   compliant encoder are bundled and shared like any other. A
   pre-embedded public archive is imported through the same ladder as a
   peer's bundle, with the archive named as producer. An archive whose
   entry is not already among the Codex's `kind: "archive"` credits is
   REFUSED, not
   credited late: the Codex is written once and never edited (02 §2.1),
   so an archive a collection means to draw on is named in the recipe at
   step 2 and hashed into the identity there. The platform's registry is
   where an archive is declared — its id, coverage, producer, the
   licence its vectors carry and the attribution that licence requires —
   and `create` copies that entry into the Codex whole. So an importer
   neither composes the acknowledgement nor is free to omit it, no later
   build can alter it, and a collection cannot acquire a debt it never
   declared. The registry ALSO holds, per archive, the SET OF KEYS that
   archive's bundles are signed with, and `create` does not copy those
   into the Codex. They are what 03 §3.5's refusal resolves a
   `producer_pubkey` through, and they are the one part of an archive's
   entry that legitimately changes: a key is lost and reissued, and an
   archive that published nothing signed may start. A collection's
   credit is a permanent statement about whom it stands on; the keys are
   how a peer recognises that archive's work this year. The first is
   hashed into the identity, the second ships in a platform release and
   may be updated by one. An archive that publishes no signed bundles at
   all — a directory of `.npy` files, a dataset on a model hub — has an
   empty key set: it is credited and imported exactly as any other, and
   §3.5's refusal simply never fires for it, because no bundle can carry
   a key nobody has. What a peer converts from such an archive it signs
   with its own key, and those bundles are its own work under its own
   name (01, promise 3); the archive is credited in the Codex, which is
   where the licence's attribution clause is satisfied.
6. `hold check` runs the validation plan.
7. `share` makes the result available and announces it; for a
   `privacy: public` collection it follows a completed fetch on its own
   unless the collection's TOML says otherwise.

From then on the platform's monthly cycle — fetch the delta by the
cutoff rule, build the changed parts, embed the changed chunks — needs
nothing from the plugin that the first pass did not.

## 6.7 The deposit plugin

*Operator, 2026-09-29; `notes/deposit-collections.md`.* The plugin of
every deposit collection (02 §2.9). It is platform code like any
plugin, and its origin is the client: what arrives over HTTP (07 §7.4)
is written byte-exact to the collection's `origin/` (07 §7.8), and that
is the corpus `discover` lists and `fetch` reads. Like every `origin/`
it is never a member; unlike most, no other copy of it exists anywhere.

| declaration | value |
|---|---|
| `license_class` | green — nothing is taken from a third party by the plugin itself; a URL source is §4.4's |
| `privacy_class`, `erasure` | never-share, erasable — fixed: a recipe may not change them |
| `modality` | text |
| `mutability` | immutable — a deposit is replaced whole, never edited |
| `native_id_order` | numeric — the node-wide deposit number (02 §2.9) |
| `corpus_provider`, `corpus_attribution` | "the depositor", "Deposited by a client of this node." |
| `default_layers` | one layer, `fixed`, its window sized to the encoder's context |

**Parse.** Three forms are accepted and nothing else:

- `.txt` and `.md`: UTF-8, cut into sections at Markdown headings, one
  untitled section when there are none;
- `.pdf`: text extracted with PDFium (the `pypdfium2` binding, pinned
  in the platform image, because extraction must give the same text
  every time for a re-embed to cut the same chunks), one section per
  page that has text, titled `page N`, under a timeout. What the PDF says about itself — title,
  author, subject, keywords, creation and modification dates — is kept
  (§6.4): `title` and `creators` where they belong, `extra` otherwise.

Anything else, text that is not valid UTF-8, and a PDF that yields no
text (a scan: there is no OCR) are refused when they arrive, and never
stored. `origin_hash` is BLAKE2b-128 of the bytes as deposited, and the
record's `origin` is their path under `origin/`. `extra` carries `key`
(the name the client gave), `deposited_at`, `url` for a source's deposit,
the `pdf_*` keys — what a PDF says about itself, and its page count —
and, from parser 3 (amended 2026-10-25), the `html_*` keys of a source's
page (below), every one present on every deposit, null where it does not
apply, because a collection's `extra` keys are fixed for its life (09 §9.5).

**URL sources.** A deposit collection may be subscribed to URLs, each
with a refresh interval in minutes (default 60). The subscription is
desired state, in the collection's file (07 §7.8). *Amended 2026-12-18:* a
source is fetched where the node's mode fetches and parses, the
collection is not paused (07 §7.3), and — for a refresh — it is not
frozen; a source added to a frozen collection is fetched once, the
subscription being a person's own act (docs/notes/collection-freeze.md
§1). Each is read before each source. Each source is ONE
deposit, whose key is `source-<collection>-<sanitised url>.txt`: the
URL lower-cased, each of `://` `/` `?` `&` `=` `#` `@` `:` `.` `+` and
space replaced by `-`, runs of `-` collapsed to one, leading and
trailing `-` removed, cut at 255 bytes. What it holds depends on the
URL:

- ending `.git`: the repository shallow-cloned at HEAD, its text files
  concatenated;
- ending `sitemap.xml`: every page the sitemap lists, fetched and their
  texts joined;
- anything else: the one page, **kept as fetched** — its bytes are the
  deposit — and its record parsed from them (below).

*Amended 2026-10-25, operator: "Keep all".* A page is the origin unit
of its deposit: the response's bytes are written byte-exact under the
source's key, the sidecar saying `form: "html"`, so `origin_hash` is
BLAKE2b-128 of the page and the record's `origin` locates it. The record
is parsed from those bytes: the text is the page's HTML converted to
text exactly as before (decoded as UTF-8, an undecodable byte replaced;
scripts and styles left out), so an unchanged page cuts the same
chunks, and `show` answers that text as it did. What the page says about
itself is kept (invariant 11, §6.4): its `<title>` (else `og:title`)
as `title`, `<meta name=author>` in `creators`, the published date
(`article:published_time`, `datePublished`, `dcterms.created`, …) as
`date`, `<meta name=keywords>` in `subjects`, the primary subtag of
`<html lang>` as `lang`; and in `extra` the values as the page wrote them
— `html_lang`, `html_description`, `html_keywords`, `html_author`,
`html_published`, `html_modified`, `html_canonical` — with every
`<meta>` (Open Graph's `og:*` among them) and every `<link>`, all their
attributes as written, in `html_meta` and `html_links`, and every JSON-LD
block in `html_jsonld`. These are parser 3's keys, null on every other
deposit. A collection keeps the record shape its Codex's parser names
for its life (09 §9.5): one created at parser 2 keeps its pages as
fetched too, but its records keep parser 2's shape. A refetch that
returns the same bytes, from the same URL, writes nothing; a changed page
replaces the deposit whole. A source deposited as text before the
amendment is replaced by its page at its next refresh. What is kept is
the response's body, not its HTTP headers — WARC (ISO 28500) is the
standard form for keeping both, should a header be wanted. A sitemap's
pages and a repository's files are still kept as the text they give.

A source is fetched when it is added, then again whenever its interval
has passed — by the worker's sources thread, and only where the node's
mode runs both downloading and parsing (07 §7.8): a paused, seeding-only
or downloading-only node lets its due sources wait. The deposit is
replaced whole each time, and a fetch that fails or returns nothing keeps
the previous one. A repository's files are those LocalRecall counts as
text (by extension), each after a `--- File: <path> ---` line; a page's
HTML is read as text with its scripts and styles left out (and the page
itself kept, above); a page is at
most 50 MB and 30 s, a clone 2 GiB and 10 minutes. A streamed page draws
from the budget per chunk; a clone, which no rate cap reaches, draws as it
lands: its `.git` is measured every half second and git's process group
paused while each increment is drawn, so an exhausted budget pauses the
transfer (*amended 2026-10-25*: it was charged once it had landed). Removing the source
erases its deposit (02 §2.9). Every fetch draws from the transfer
budget, and none happens before §4.4's rule for web sources is met: a
git repository over SSH with this node's key (`GIT_PRIVATE_KEY_FILE`,
07 §7.8) needs nothing more; every other URL needs the web-sources
disclaimer.

This is the behaviour of LocalAGI's knowledge base, whose clients Louise
serves (07 §7.4), reproduced so that they cannot tell the difference;
the budget, the disclaimer and the key held by path are the only
additions.


## 6.8 The git plugin

*Amended 2026-11-29* (operator, through the "Project documentation
collection" session: "I agree with all the points" of
docs/notes/code-collections.md). The plugin of a collection that
documents a software project: its records are the files and the Python
symbols of ONE repository at ONE commit and every commit of its history, its relations are the
project's dependency graph, and it is asked about the project as any
text collection is asked (05). The first is Louise's own repository.

| declaration | value |
|---|---|
| `source_id` | `git` |
| `license_class` | yellow — any licence the repository states, OSI ones included: green is public domain and CC0 alone (§4.4). A repository with no `LICENSE` file at the commit is red |
| `privacy_class` | public for a public repository; never-share for a private one, whatever its licence (a recipe tightens it, §6.1). Louise's own is never-share |
| `erasure`, `mutability` | append-only, immutable — a commit never changes |
| `modality` | text — code is text to the encoder and the reranker; a `code` modality waits for a measurement showing text encoders fail on it |
| `native_id_order` | numeric (09 §9.5, "A git collection's record") |
| `origin_versions` | `"history"` — git keeps every commit, so a superseded part stays verifiable and is kept (§6.2) |
| `corpus_provider`, `corpus_attribution` | the repository's owner, and the credit line its `LICENSE` asks for, byte-exact |
| `default_layers` | one `fixed` layer, its window sized to the encoder's context, as the deposit's (§6.7) — *amended 2026-11-29* (stage b): a record is already one symbol or one file, and Markdown is already cut at its headings into sections, so the two layers first written here would differ in nothing a chunker of §6.3 does (§6.3 has no Markdown chunker) |

**The origin form, and why** (*amended 2026-11-29*, operator: "1A",
replacing the tarball). GIT'S OWN OBJECTS, fetched over git's smart HTTP
protocol by dulwich — the pure-Python git implementation, a standard
library for it — into a bare repository in the corpus: every blob, tree
and commit exactly as git stores them, the whole history the followed ref
reaches. Every byte dulwich reads from the forge is drawn from the transfer
budget (invariant 5: its one HTTP request method is wrapped), and a later
run fetches only the objects the repository lacks. The forge's tarball is
NOT the form: it is `git archive`'s rendition, which drops `export-ignore`
files, applies `export-subst`, eol and filter attributes and leaves
submodules out — less than the source gives (invariant 11: "we get all the
source provides"). A `git clone` subprocess moves bytes outside the budget;
the forge's per-file API is a request per file and the forge's alone.
`origin_hash` is over each unit's bytes as git stores them, and
`extra.git_blob` (`extra.commit` for a commit) is git's own id of them —
SHA-1 over the object's type, a space, its length in decimal, a NUL byte
and its bytes, git's object format — so a verifier checks a record with
`git cat-file` in any clone. Issues, pull requests and reviews are not in a
repository: they are another origin (the forge's API) and, on the
operator's word, a collection of their own later.

**Runs and snapshots.** A run is a commit (09 §9.17's `git-commits`
delta, `cutoff_rule` `dated-dumps`), and each snapshot names its own in
`origin_run` (09 §9.4). The run held now is the TIP of the runs landed
that descend from the last snapshot's — the one whose history holds
every other — by git's own ancestry, never by ids or file times; a
landed run off that history (a branch rewritten by a force-push), two
descendants on separate lines, or a run whose objects the corpus lacks is
refused until the operator decides (*amended
2026-11-29*, app/hold/origin_run.py). Once a day the node asks the forge where the
followed ref points — one small request; when it has not moved, nothing
else is fetched and no snapshot is cut. When it has, the objects of the
new commit's history the repository lacks are fetched. A record locates its unit by the repository's own
key — the path and, for a symbol, its qualified name — resolved in the
snapshot's run (§6.4), so an unchanged file writes byte-identical
lines and a new commit re-issues only the parts whose files changed;
an unchanged symbol in a changed file keeps its `content_hash` and is
not re-embedded.

**What a record is** (09 §9.5 fixes the bytes):

- **a Python file** (`*.py` that `ast` parses) gives one record per
  top-level function and class, one per method, and one for the module
  itself. Each line of the file is in exactly ONE of them: a function's
  or method's record holds its decorators, signature, docstring, body
  and the comments inside it (a nested function stays in its parent); a
  class's record holds its header, docstring and class-level statements
  but not its methods; the module's record holds everything else — its
  docstring, imports, constants, module-level code and the comments
  between symbols. The parser is Python's own `ast` (stdlib, exact, the
  interpreter's grammar). *Standard alternative, written down:*
  tree-sitter, one grammar per language, when a second language matters
  (the shell scripts, the templates' JavaScript); adopting it is a new
  parser version, a daughter.
- **a Python file `ast` refuses**, and **every other text file**
  (Markdown, TOML, YAML, shell, HTML): one record, the whole file;
  Markdown is cut into sections at its headings, as a deposit is (§6.7).
- **a binary file** (not valid UTF-8, or holding a NUL byte): one
  record with `sections` `[]` and its size and blob id in `extra`. It
  is not embedded, and nothing the origin gave is dropped: its bytes
  are verifiable through `extra.git_blob`.
- **a symbolic link**: one record, its target as its text (what git
  stores for it); **a submodule**: one record with `sections` `[]`, the
  commit it pins in `extra.git_blob` — its contents are another
  repository, another origin. Every record of a tree entry carries git's
  `mode`.
- **a commit** — EVERY commit the run's commit reaches, merges' parents
  included (*amended 2026-11-29*, operator: "2A"): one record, its
  message as its text, its author as `creators`, the author's day as
  `date`, and in `extra` the commit id, tree and parents, the author and
  committer (identity, time, zone as git writes them), its encoding,
  EVERY header of the object as stored (signatures and merge tags
  included), and what it changed against its first parent — git's own
  letters, a rename a deletion and an addition, no similarity guessed.
- **a tag** — EVERY tag of the repository (*amended 2026-11-29*,
  operator: "Both recommend options"), fetched with the followed ref:
  one record, its name as `title`; an annotated tag's message as its
  text, its tagger as `creators` and the tagger's day as `date`, every
  header of the tag object as stored; a lightweight tag the object it
  names. The commits a tag reaches are records too, as the followed
  ref's are, whether or not a branch reaches them.
- **a Git LFS pointer** (git-lfs's own pointer format) is its LFS
  OBJECT (*amended the same day*): fetched with the run through the LFS
  Batch API (git-lfs's protocol, the `basic` transfer), drawn from the
  budget, landed only when its sha256 and size are the pointer's, kept
  in git-lfs's own layout (`lfs/objects/<oid[0:2]>/<oid[2:4]>/<oid>`).
  The record reads the object as any file is read, `origin_hash` covers
  it and `extra.lfs` names it; `extra.git_blob` stays the pointer's id.
  An object the LFS server says it does not hold is said, never guessed:
  the record is the pointer, and `extra.lfs.held` is false.

Comments and docstrings are not extracted apart from their code: they
are fetched WITH the code they belong to, in the record that holds it.

**Tags the source states** are record fields (`extra`): the module
path, decorators and base classes as written, the signature with its
type hints, `__all__`. Tags a model assigns are NOT: they are claims,
an annotations collection over this one with a `model` method, shown
"by <model>" (02 §2.10) — a collection holds only what its corpus
contains. That collection, and a step-sister of per-module summaries,
come later and only on the operator's word; summaries are made at ask
time first (05).

**Relations** (09 §9.14) are the dependency graph, one edge per
statement the source makes; the peer indexes them both ways (05 §5.5),
so "who calls X" is X's inbound edges:

- `code:imports` — from a module's record to what an `import` or `from
  … import` names;
- `code:calls` — from a function's or method's record to the callee AS
  WRITTEN at the call site;
- `code:member-of` — from a method to its class, from a top-level
  function or class to its module;
- `code:parent` — from a commit to each of its parents;
- `code:tags` — from a tag to the commit it names.

An edge's `to` is the target's uid where the source makes it
deterministic — an import of a module of the same tree at the same
commit, a call to a name that module's imports or definitions bind —
and the canonical id `py:<dotted name>` otherwise, left unresolved
(§9.14 allows it). A dynamic call (`getattr`, a callback) or a call on
a local value or an argument makes no edge; a builtin is
`py:builtins.<name>`. *Amended 2026-11-29* (stage b): the edges are
read from the record's own `extra.imports` and `extra.calls` (09 §9.5),
the pairs of the name as written and its `to`, because `relations()`
reads the record line alone (09 §9.14) and the `to` of a call needs the
file's imports and the tree's modules, which the line does not hold.
A module's `to` changes when the tree gains or loses the module it
names: the record states the tree at its run, as `extra.lines` does. The prefix is the plugin's own: CodeOntology is the standard
alternative, written down, and is Java-centred; adopting it is a parser
version.

**The terms.** The repository's `LICENSE` at the first commit is the
terms text, byte-exact (§6.1, "The terms text"): `hold collection
create` fetches that one file before anything else and the
acknowledgement of §4.4 precedes the first byte of the corpus. A later
commit whose `LICENSE` bytes differ from the Codex's `terms_sha256` is
not built: the node says so, and the changed terms make a daughter
(02 §2.7).

**A private repository** is read with a token held BY PATH
(`GITHUB_TOKEN_FILE`, 07 §7.8; invariant 8), sent only to the forge and
never logged.

This plugin is not the deposit's `.git` URL source (§6.7): that one is
a single deposit of a repository's concatenated text, never shared;
this one is a collection with records per symbol, relations and
snapshots.
