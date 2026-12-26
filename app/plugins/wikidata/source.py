"""The Wikidata plugin (docs/notes/wikidata-build-plan.md; 06 §6.1): the
official JSON entity dump (D1) read through its pack (pack.py), one entity
one record, the text per language by the vendored textifier over the
dump's own label table (textify.py, format.py; D4 revised), scholarly
articles pruned, everything else the dump states kept (invariant 11).

Ids (ids.py): an item's native id is its number, a property's is
`PROPERTY_BASE + n`; `uid = wikidata:<native_id>`; the canonical id
`wikidata:Q42` goes in `keys` with the ids of its `P31`/`P279` values.
The manifest's locator is `<dump path>#<entity index>`, the line's ordinal
in this node's pack. A RECORD's `origin` names the ENTITY since parser 3
(operator, 2026-11-17: "Choice B", "Do the wikidata step as well"; 09 §9.5
amended): `wikidatawiki/entities/all.json.bz2#Q42`, read in the run its
snapshot names through the entity table the node builds of that run's pack
(entities.py). Parser 2's records named the dated dump and the ordinal,
which a new run moves for every entity; a collection whose Codex names 2
keeps that form (`WikidataSourceV2`) until it is re-created. `origin_hash`
covers the entity's own line bytes (the unit a query returns); a verifier
needs the same dump's label table, rebuilt from the dump (06 §6.4).

THE ORIGIN FORM, and why — invariant 11 wants it recorded beside the
plugin (06 §6.4; decision D1, docs/notes/wikidata-implementation.md).
Wikidata is offered as the official JSON entity dump, the RDF dumps (all
and truthy), the live API, and third-party corpora built from the dump
(the Hugging Face `philippesaade/wikidata`). Taken: the official JSON
dump, the dated run the snapshot names (`wikidata-<date>-all.json.bz2`,
items and properties, with the run's own md5/sha1 sums), read entity by
entity — the form the origin versions and checksums, and the complete
one. Not the Hugging Face corpus, whose cleaner drops `snaktype`,
statement ids, a property's `datatype`, sitelink badges, `modified` and
`lastrevid` (invariant 11: we may not hold less than the origin gives);
not the truthy RDF, which keeps the best rank only; not the API, which
has no dated form a verifier can re-fetch. The Codex's `origin.form`
says the same (docs/notes/wikidata-recipe.toml). The lexeme dump is a
separate file and a later slice (STATUS, 2026-10-24).

A record's unit is located BY ITS ENTITY ID (parser 3, 2026-11-17, the
operator's "Choice B"): its `origin` is the run-free name of the job's file
under Wikimedia's directory with the entity id as the member,
`wikidatawiki/entities/all.json.bz2#Q42`, and it is read in the run the
snapshot names (09 §9.4 `origin_run`) as `wikidatawiki/entities/<run>/
wikidata-<run>-all.json.bz2`. The entity id is the dump's own key, the one
an entity keeps for its life; its ordinal (parser 2's member) moves with
every entity created or deleted before it. Wikimedia publishes no index of
the JSON dump, so the node builds the entity table of each run from the
run's pack in one pass (entities.py) — derived, keyed on the dump's
physical identity, never exchanged — and a verifier builds the same one.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Iterator

import numpy as np

from app.rage.gone import tombstone_reason as _rage_tombstone_reason

from app.store import derived
from app.plugins import cursor
from app.engines.backend import OriginForm, Template
from app.plugins.base import (CanonicalDoc, DiscoverState, DocRef, Erasure, LicenseClass, Modality, Mutability,
                              PROTOCOL_VERSION, PrivacyClass, RawDoc, UnindexableDocument)
from app.engines.keyed_origin import KeyedOrigin
from app.plugins.wikidata import completion as completion_mod
from app.plugins.wikidata import dump as dump_mod, entities, ids, names, pack, textify

_LOCATOR_SEP = "#"
_DUMP_RE = re.compile(r"^wikidata-(\d{8})-all\.json\.(bz2|gz)$")
#: Wikimedia's directory of the entity dumps, under the origin's base (acquire/specs.py)
ENTITIES_DIR = "wikidatawiki/entities"
#: parser 2's origin: the dated dump and the entity's ordinal in it
_DATED = re.compile(r"^(?:(?P<dir>.*)/)?wikidata-(?P<run>\d{8})-all\.json\.(?P<z>bz2|gz)#(?P<index>\d+)$")
#: parser 3's: the run-free name of the job's file, the entity id
_KEYED = re.compile(r"^wikidatawiki/entities/all\.json\.(?P<z>bz2|gz)#(?P<eid>[QP][1-9]\d*)$")


class EntityNotInRun(LookupError):
    """The run an origin is resolved in does not hold the entity."""


def entity_origin(origin: str, native_id) -> str:
    """Parser 3's `origin` for a record parser 2 wrote with `origin`: the
    entity named by its id in the run-free name — a pure function of the
    line's own `origin` and its native id. Parser 3's form is kept, if it
    names this entity."""
    eid = ids.entity_id_of(native_id)
    m = _DATED.match(str(origin))
    if m is not None:
        return f"{ENTITIES_DIR}/all.json.{m['z']}#{eid}"
    m = _KEYED.match(str(origin))
    if m is not None:
        if m["eid"] != eid:
            raise ValueError(f"{origin}: names {m['eid']}, the record is {eid}")
        return str(origin)
    raise ValueError(f"{origin!r}: not a wikidata origin (a dated dump's entity, or an entity by its id)")


def run_dump(base: Path, run: str, z: str = "bz2") -> Path:
    """Wikimedia's path of a run's entity dump under the origin base — or,
    on a corpus laid out otherwise, the one dump of that run it holds."""
    p = Path(base) / ENTITIES_DIR / run / f"wikidata-{run}-all.json.{z}"
    if p.is_file():
        return p
    found = find_dumps(Path(base), run)
    if len(found) == 1:
        return found[0]
    if found:
        raise ValueError(f"{len(found)} dumps of run {run} under {base}: which one an origin names is not "
                         f"known")
    raise FileNotFoundError(str(p))
#: what `keys` names besides the entity itself: what it is an instance or a subclass of
_KEY_PROPERTIES = ("P31", "P279")


def history_heading(lang: str) -> str:
    """The heading of a language's history section: `en:history` — the
    language first, so the word index files it with that language's text
    (fts.by_section_language)."""
    return f"{lang}:{textify.HISTORY}"


def split_locator(locator: str) -> tuple[Path, int]:
    path, sep, index = locator.rpartition(_LOCATOR_SEP)
    if not sep or not index.isdigit():
        raise ValueError(f"wikidata locator carries no entity index: {locator!r}")
    return Path(path), int(index)


#: the guideline that prunes an entity, as a withdrawal's note names it
#: (`gone.pruned`): wikidata's D1, scholarly articles (pack.PRUNED_CLASSES)
PRUNING_RULE = "D1 (scholarly articles: " + ", ".join(sorted(pack.PRUNED_CLASSES)) + ")"


def previous_run_dump(dump: Path) -> Path | None:
    """The newest dated run before `dump`'s whose pack is complete, by name
    (the dump file itself may be gone: the update's old-run deletes it, a
    pack can stay), or None (RAGE's `gone.previous_run`)."""
    from app.rage import gone
    m = _DUMP_RE.match(Path(dump).name)
    if m is None:
        return None
    entities_dir = Path(dump).parent.parent

    def complete(run: str) -> Path | None:
        for z in ("bz2", "gz"):
            prev = entities_dir / run / f"wikidata-{run}-all.json.{z}"
            if (pack.read_meta(prev) or {}).get("complete"):
                return prev
        return None
    run = gone.previous_run(entities_dir, m.group(1), lambda r: complete(r) is not None)
    return None if run is None else complete(run)


def find_dumps(corpus_root: Path, snapshot: str | None = None) -> list[Path]:
    """The entity dumps under the corpus, newest first by date; the pinned
    `snapshot` (a dump date, `YYYYMMDD`) alone when given."""
    root = Path(corpus_root)
    found = []
    from .. import walk
    for p in walk.files(root, "wikidata-*-all.json.*"):   # through links (walk.py)
        # A DUMP IS A FILE, and never one inside a pack (2026-10-21): the pack
        # beside a dump is a directory named after it (`.pack/<dump name>`),
        # and taken for the newest dump it was opened as a bz2 stream, read
        # nothing and said "the dump ended before its closing bracket
        # (truncated download?)" — discovery stopped listing the collection
        if not p.is_file() or pack.PACK_DIRNAME in p.relative_to(root).parts:
            continue
        m = _DUMP_RE.match(p.name)
        if m and (snapshot is None or m.group(1) == snapshot):
            found.append((m.group(1), p))
    found.sort(key=lambda t: t[0], reverse=True)
    return [p for _, p in found]


def _pack_lines(state):
    """The pack pass's lines into the collection's log: where it is at the
    scan's pace (`DiscoverState.say`, one a minute: `pack.Position`), why it
    waits or stops every time (`DiscoverState.log`). None where the state
    has neither. Until 2026-12-03 the scan gave the pack no log at all: a
    16-minute pass said only "still walking; 0 units taken", and its stop
    at 17:26:28Z — no room in its bound, or its pool failed — named
    nothing (München's reading)."""
    say, log = getattr(state, "say", None), getattr(state, "log", None)
    if say is None and log is None:
        return None

    def line(message: str) -> None:
        if isinstance(message, pack.Position) and say is not None:
            say(message)
        elif log is not None:
            log(message)
        else:
            say(message)
    return line


class WikidataSource:
    source_id = "wikidata"
    license_class = LicenseClass.GREEN          # CC0
    corpus_provider = "Wikidata contributors (Wikimedia Foundation)"
    corpus_license = "CC0-1.0"
    corpus_attribution = "Wikidata, Wikimedia Foundation and contributors, CC0 1.0"
    privacy_class = PrivacyClass.PUBLIC
    chunking_profile = "wikidata"
    #: entities change between dumps; a dated dump is immutable (D1)
    mutability = Mutability.MUTABLE
    #: an entity of the next dump is at another locator (the dump, its
    #: index): discovery hashes it (`_looks`: a ref with no stamp at another
    #: locator) and, where the row never recorded a hash, compares it with the
    #: line the row still names while that dump is on disk (`_held_hash`) —
    #: an unchanged entity keeps its record, a changed one is parsed again
    #: (2026-12-18: the 2026-11 update kept every entity's previous line)
    ORIGIN_MOVES_ALONE = True

    def unit_files(self, locator: str) -> list[str] | None:
        """THE FILE AN ENTITY IS READ FROM: its dated dump — for the held
        unit's ledger (app/engines/scan_share.py `held_hash`). None for a
        locator that names no absolute dump (parser 3's keyed origin)."""
        try:
            dump, _index = split_locator(str(locator))
        except ValueError:
            return None
        return [str(dump)] if dump.is_absolute() else None

    #: 09 §9.4's reason of a deletion the manifest holds: `pruned` for an
    #: entity D1 now prunes (RAGE's deletion signal, app/rage/gone.py)
    tombstone_reason = staticmethod(_rage_tombstone_reason)
    #: app/engines/backend.py: a record is a line of the JSON dump, read from the pack's chunk files
    backend = (OriginForm("the JSON entity dump", Template.DUMP_PACK, ("wikidata-pack",)),)
    protocol_version = PROTOCOL_VERSION
    #: 1: the first parser (2026-10-19) — the dump's entity kept whole in
    #: `extra`, one text section per language of `languages` (textify.py,
    #: format.py), scholarly articles pruned (pack.PRUNED_CLASSES).
    #: 2 (2026-10-24): a referenced entity's label falls back to `mul` before
    #: the fallback language, as upstream's — parser 1 wrote its id instead;
    #: and no id where a name exists (operator): the title, the entity's own
    #: name in its text and a referenced entity's name follow names.py; and
    #: what the text dropped or misread: "no value" / "unknown value" with
    #: their qualifiers, a lexeme value's id, a quantity's ± (textify.py,
    #: format.py); and the HISTORY SECTION (operator: "Go with family slices
    #: and the history section now"): after each language's text, what the
    #: best-rank filter drops, headed `<lang>:history` (textify.history_text)
    #: 3 (2026-11-17, operator: "Choice B"): a record's `origin` names its
    #: ENTITY, `wikidatawiki/entities/all.json.bz2#Q42`, resolved in the
    #: snapshot's run through the run's entity table (entities.py; 09 §9.5
    #: amended), where 2 named the dated dump and the ordinal. Nothing else in
    #: a line moves, so a 2 line is carried with its origin alone rewritten
    #: (`carried_origin`; app/hold/line_carry.py). Parser 2 is kept
    #: (`WikidataSourceV2`) for a Codex that names it, until it is re-created.
    #: 4 (2026-12-12, operator: "B", docs/notes/collection-fields.md D1):
    #: `keys` SORTED BY BYTES, as 09 §9.5 says every record's are — 3 wrote
    #: the entity's own id first, then its P31/P279 targets in statement
    #: order. Nothing else in a line moves, and `keys` is outside
    #: `content_hash`, so no chunk, vector or claim pin moves either: a 3 (or
    #: 2) line is carried with its keys sorted (`carried_keys`) and its origin
    #: carried (`carried_origin`). Parser 3 is kept (`WikidataSourceV3`).
    PARSER_VERSION = 4
    #: 09 §9.5: `keys` sorted by bytes (parser 4); the kept parsers write
    #: their own order, byte for byte (invariant 3)
    keys_sorted = True
    #: parser 2's origin named the run (the dated dump); 3's names the entity
    #: (app/hold/update.py `origin_names_run`: True on `WikidataSourceV2`)
    origin_names_run = False
    #: 09 §9.5 (amended 2026-11-17): the entity id, read in the snapshot's run
    #: through a table the node BUILDS (the dump publishes no index)
    origin_key = KeyedOrigin(key="entity id", built=True, since=3,
                             index="the run's entity table, built by the node from the run's pack in one "
                                   "pass (entity id -> the line's ordinal)")
    #: THE UPDATE BY CADENCE (app/hold/update.py; collection-updates.md §6):
    #: the origin's own word that a run is complete — the run's md5sums listing
    #: `wikidata-<R>-all.json.bz2`, a run carrying no full dump passed over, and
    #: the fetched dump held to that line (completion.py; probed 2026-11-17)
    update_completion = completion_mod.Md5Sums()
    #: 06 §6.2: the origin keeps its history — every entity's earlier revisions stay fetchable by revision id —
    #: so a superseded part version stays checkable and is kept (02 §2.3).
    origin_versions = "history"
    LOCATOR_SEP = _LOCATOR_SEP
    LOCATOR_MEMBER_FIELDS = 1
    #: RECORDS-VS-ORIGIN BY THE DUMP'S BLOCKS (2026-11-18, operator: "A";
    #: app/acquire/block_origin.py): the dump is one bzip2 stream framed as
    #: dump.py reads it — `[`, one entity a line opening with `{`, `]` — so
    #: a manifest locator's ordinal is the dump's unit line of that ordinal,
    #: and the copy's block index (app/engines/bz2_blocks.py) says which blocks hold
    #: it. The index holds the file to this framing before an ordinal is
    #: placed in it.
    origin_lines = dump_mod.LINES

    # ---- the record's origin, by entity (parser 3; app/engines/keyed_origin.py) ----------

    def origin_of(self, locator: str, native_id, base) -> str:
        """09 §9.5's `origin` for a manifest row: the platform's reading, then
        the entity by its id (plugin_io.record_origin)."""
        from app.engines import plugin_io
        if native_id is None:
            raise ValueError("a wikidata origin names its entity (parser 3): the record's native id is "
                             "needed beside its locator")
        return entity_origin(plugin_io.origin_locator(self, locator, base), native_id)

    def local_of(self, origin: str, base, run: str | None) -> tuple[Path, str]:
        """`origin` read back as a manifest locator under `base`: an entity id
        through `run`'s entity table, parser 2's ordinal as the platform reads
        it — both forms resolve, whichever parser this is."""
        from app.engines import plugin_io
        m = _KEYED.match(str(origin))
        if m is None:
            return plugin_io.generic_local(self, origin, base)
        if not run:
            raise ValueError(f"{origin}: an origin naming an entity is read in a run (09 §9.4 `origin_run`, "
                             f"else the Codex's), and none was given")
        dump = run_dump(Path(base), run, m["z"])
        index = entities.index_of(dump, ids.native_id_of(m["eid"]))
        if index is None:
            raise EntityNotInRun(f"{origin}: run {run}'s pack holds no {m['eid']}")
        return dump, f"{dump}{_LOCATOR_SEP}{index}"

    def origin_ordinals(self, dump: Path):
        """`origin -> the ordinal of its line in dump`, for one check of the
        block origin (app/acquire/block_origin.py), which asks it of every
        sampled record twice (~3.8 M on the node): `local_of` without its
        three stats and its paths a record (76 µs measured, the run's dump
        and table found again each time) — the table ensured once here, an
        entity's ordinal one lookup in it. None for an origin of another
        form (parser 2's, read by `local_of`) or another suffix."""
        table = entities.ensure(Path(dump))
        z = Path(dump).name.rsplit(".", 1)[-1]

        def ordinal(origin: str) -> int | None:
            m = _KEYED.match(str(origin))
            if m is None or m["z"] != z:
                return None
            got = entities.TABLE.lookup(table, ids.native_id_of(m["eid"]))
            if got is None:
                raise EntityNotInRun(f"{origin}: {Path(dump).name}'s pack holds no {m['eid']}")
            return int(got[0])
        return ordinal

    def origin_files(self, origin: str, base, run: str | None) -> list[Path]:
        """The file `origin` is read from in `run`, no table read."""
        from app.engines import plugin_io
        m = _KEYED.match(str(origin))
        if m is None:
            return [plugin_io.generic_local(self, origin, base)[0]]
        if not run:
            raise ValueError(f"{origin}: an origin naming an entity is read in a run, and none was given")
        try:
            return [run_dump(Path(base), run, m["z"])]
        except FileNotFoundError:
            return [Path(base) / ENTITIES_DIR / run / f"wikidata-{run}-all.json.{m['z']}"]

    def run_of_locator(self, locator: str) -> str | None:
        """The run a manifest locator reads: its dump's date."""
        m = _DUMP_RE.match(Path(str(locator).rpartition(_LOCATOR_SEP)[0]).name)
        return m.group(1) if m else None

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        """The `origin` this parser writes for a record parser `version` wrote:
        from 3, the same; from 2, the entity by its id (a pure function of the
        line); None for a version whose lines differ otherwise."""
        if int(version) in (self.PARSER_VERSION, 3):
            return origin
        if int(version) != 2:
            return None
        return entity_origin(origin, native_id)

    def carried_keys(self, keys: list[str], version: int) -> list[str] | None:
        """The `keys` this parser writes for a record parser `version` wrote:
        sorted by bytes (09 §9.5; parser 4) — 2 and 3 wrote the same keys in
        statement order. None for a version not carried."""
        if int(version) not in (self.PARSER_VERSION, 3, 2):
            return None
        return sorted_keys(keys) if self.keys_sorted else list(keys)

    def at_parser_version(self, version: int) -> WikidataSource | None:
        """This plugin parsing at `version` (`collections.plugin_at`): 4 is
        this one, 3 the keys in statement order (`WikidataSourceV3`), 2 the
        dated-ordinal origin as well (`WikidataSourceV2`)."""
        if int(version) == self.PARSER_VERSION:
            return self
        return {3: _V3, 2: _V2}.get(int(version))
    modality = Modality.TEXT
    erasure = Erasure.RETRACTABLE              # entities are deleted; the tombstone stays
    native_id_order = "numeric"
    default_facets: list = []
    #: THE LANGUAGE LIST (D3): one section per language, in this order; the
    #: first with a label gives `title`. A language added is a daughter
    #: collection (02 §2.7). The chunker `wikidata-text` carries the same
    #: list as a parameter; both come from here until the Codex binds them.
    languages: tuple[str, ...] = ("en",)
    fallback_language = "en"
    #: 06 §6.3: the layer's chunker and its parameters enter `space_id`. The
    #: tokenizer is named by the sha256 of its tokenizer.json, which only a
    #: recipe can state (the plugin pins no file): a recipe for this plugin
    #: carries `[[layers]]` with `params.tokenizer`; `create` refuses without.
    default_layers = [
        {"chunker": {"id": "wikidata-text", "version": 1, "params": {"max_tokens": 1024}},
         "rule": "default"},
    ]
    #: THE SLICING (pack-format.md §2, amended 2026-10-24, operator: "Go with
    #: A"): by family under a map pinned at creation, then by id range —
    #: `creation_slicing` gives `create` the block and the map; a collection
    #: created before keeps its id ranges (app/pack/slicing.py)

    def creation_slicing(self, name: str) -> tuple[dict, bytes]:
        """The slicing block a new wikidata collection is created with, and
        the bytes of the family map it pins: the map of the dump the
        collection reads, from that dump's pack (pack.creation_map). The
        corpus and the pinned dump (`snapshot`) are the held collection's of
        that name; else — a collection created again, its predecessor
        renamed first (München's sequence, 2026-10-24: `wikidata` →
        `wikidata-p1`, then `create`) — the one held wikidata collection's;
        else the name's own origin folder. Several dumps and none pinned,
        or several held wikidata collections reading different dumps, are
        refused in plain words — the choice is the operator's, never
        guessed."""
        import hashlib
        from app.engines import collections as collections_mod
        from app.pack import slicing
        corpus, snapshot = self._corpus_for(name)
        dumps = find_dumps(corpus, snapshot)
        if not dumps:
            raise pack.PackError(f"no wikidata dump{' of ' + snapshot if snapshot else ''} under {corpus}: the "
                                 f"collection is sliced by the family map of the dump it reads, so the dump "
                                 f"and its pack come first (`hold records fetch {name}`)")
        if snapshot is None and len(dumps) > 1:
            raise pack.PackError(f"{len(dumps)} wikidata dumps under {corpus} "
                                 f"({', '.join(d.name for d in dumps)}) and no `snapshot` in {name}'s file to "
                                 f"say which one the collection reads: its family map is that dump's")
        raw = pack.creation_map(dumps[0])
        return slicing.family_block("sha256:" + hashlib.sha256(raw).hexdigest()), raw

    def _corpus_for(self, name: str) -> tuple[Path, str | None]:
        from app.engines import collections as collections_mod
        held = collections_mod.by_name(name)
        if held is not None:
            return Path(held.corpus_dir), getattr(held, "snapshot", None)
        served, _unreadable = collections_mod.load_all(skip_unreadable=True)
        # a LOCKED one holds its dump all the same: a new collection reads it
        # rather than downloading it again (07 §7.8 `locked`)
        reads = sorted({(str(c.corpus_dir), getattr(c, "snapshot", None) or "")
                        for c in [*served, *collections_mod.load_locked()]
                        if getattr(c, "plugin", None) == self.source_id})
        if len(reads) > 1:
            raise pack.PackError(f"no collection is named {name} yet and the held wikidata collections read "
                                 f"different dumps ({'; '.join(f'{c} {s or chr(8212)}' for c, s in reads)}): the "
                                 f"new one's family map is the map of the dump it reads — name that collection's "
                                 f"file `{name}` first, or keep one")
        if reads:
            return Path(reads[0][0]), reads[0][1] or None
        return collections_mod.origin_dir(name), None

    def __init__(self, languages: tuple[str, ...] | None = None):
        if languages:
            self.languages = tuple(languages)

    # ---- discover ---------------------------------------------------------------------------

    def discover(self, state: DiscoverState) -> Iterator[DocRef]:
        """Every entity of the pinned dump (or the newest held) that is not
        pruned, from the pack's index columns; the pack is built first when
        it is not complete for this dump — the one streaming pass, resumable
        at a chunk (pack.py). A dump whose pack cannot be built is one
        container-scope error, never a document."""
        dumps = find_dumps(state.corpus_root, state.snapshot)
        if state.snapshot is None and len(dumps) > 1:
            dumps = dumps[:1]                     # one dump at a time: two dumps mint the same ids
        # THE SCAN UNIT, and its bound: one pack chunk (pack.CHUNK entities, `chunks` below); the dump is recorded whole at the end
        progress = cursor.Progress(state, self.source_id)
        # THE WALK RESUMES BY PACK CHUNK (München's py-spy, 2026-12-09:
        # scan-wikidata 18.9 % of the worker's GIL, "corpus scan: still
        # walking", the per-ref manifest read of an unchanged dump). The dump
        # was the cursor's only unit: ~110 M refs, so a scan interrupted
        # anywhere (a deploy, a stop) began again at the first ref. Each chunk
        # file is now staged once its refs are committed, keyed in the cache
        # it lives in, and an unchanged chunk is not walked again; the dump is
        # staged whole at the end, as before
        chunks = cursor.Progress(state, f"{self.source_id}-chunks", root=derived.root("wikidata-pack"))
        for dump in dumps:
            # a dump seen whole needs no pass — unless a reader asked for its
            # pack, evicted while idle (pack.want; operator 2026-11-14: the
            # caches "only upon need"): then the pack is built, nothing new
            # discovered
            unchanged = progress.unchanged(dump)
            if unchanged and not pack.wanted(dump):
                continue
            try:
                if not pack.is_complete(dump, self.languages):
                    stop = getattr(state, "stop", None)
                    meta = pack.build(dump, languages=self.languages, log=_pack_lines(state),
                                      stop=stop.is_set if stop is not None else None)
                    if not meta.get("complete"):
                        if stop is None or not stop.is_set():
                            # ENDED ON ITS OWN (no room in its bound, its
                            # pool failed — its line says which): asked again
                            # at the worker's next round, not the interval's
                            state.again = f"the pack build of {dump.name} stopped before the end on its own"
                        yield DocRef(source_id=self.source_id, native_id=dump.name, locator=str(dump),
                                     scope="container", error="pack build stopped before the end; resumes next scan")
                        continue
            except derived.Busy as e:
                # another process writes the pack (a records build's codes, a
                # regroup, another collection's scan of the same dump): deferred
                state.busy = f"pack build deferred: {e}"[:200]
                yield DocRef(source_id=self.source_id, native_id=dump.name, locator=str(dump),
                             scope="container", error=f"pack build deferred: {e}; resumes next scan"[:300])
                continue
            except Exception as e:   # noqa: BLE001 — a truncated download, a corrupt stream
                yield DocRef(source_id=self.source_id, native_id=dump.name, locator=str(dump), scope="container",
                             error=f"wikidata dump not usable: {type(e).__name__}: {e}"[:300])
                continue
            if unchanged:
                continue                    # built again for a reader; nothing new in the dump
            # the cursor's word to the gate (DocRef.look): the DUMP's bytes, the
            # origin's — a chunk file is derived, and a pack rebuilt over the
            # same dump moves no entity
            look = progress.moved(dump)
            last_index = -1
            say = getattr(state, "say", None)
            files = pack.chunk_files(dump)
            for i, path in enumerate(files):
                if chunks.unchanged(path):
                    continue
                if say is not None:
                    # WHERE THE WALK IS (München, 2026-12-18: "the source has not
                    # said where it is" over a 100 h rescan): the platform keeps
                    # one line a minute
                    say(f"{dump.name}: chunk file {i + 1} of {len(files)}")
                t = pack.index_columns(path)
                for index, native_id, pruned, modified in zip(t.column("index").to_pylist(),
                                                               t.column("native_id").to_pylist(),
                                                               t.column("pruned").to_pylist(),
                                                               t.column("modified").to_pylist()):
                    last_index = index
                    if pruned:
                        continue
                    yield DocRef(source_id=self.source_id, native_id=native_id,
                                 locator=f"{dump}{_LOCATOR_SEP}{index}", look=look,
                                 extra={"modified": modified})
                chunks.stage(path, complete_at=state.received)
            yield from self._gone_since(dump)
            progress.stage(dump, complete_at=state.received)
        chunks.flush()
        progress.flush()

    def _gone_since(self, dump: Path) -> Iterator[DocRef]:
        """06 §6.1's DELETION SIGNAL (RAGE's, app/rage/gone.py): every entity
        the run before held unpruned and this run does not hold at all —
        deleted, merged or redirected on Wikidata — withdrawn. Until
        2026-12-18 wikidata had none: 29,459 entities 20261123 no longer
        lists stayed live rows on the 20261012 lines and went into the
        2026-11 snapshot. The run before is read from its PACK (its dump file
        may be gone). An entity this run holds PRUNED that the run before
        held as a record (reclassified a scholarly article on Wikidata: 799
        between 20261012 and 20261123) is withdrawn too, its note naming D1
        (`gone.pruned`, tombstone reason `pruned`; operator, 2026-12-18,
        choice B)."""
        from app.rage import gone
        prev = previous_run_dump(dump)
        if prev is None:
            return
        run = _DUMP_RE.match(dump.name).group(1)
        before = _DUMP_RE.match(prev.name).group(1)
        try:
            held = gone.IdBitmap((0, ids.PROPERTY_BASE))           # this run's records
            now_pruned = gone.IdBitmap((0, ids.PROPERTY_BASE))     # this run's, pruned by D1
            for path in pack.chunk_files(dump):
                t = pack.index_columns(path)
                nids = pack.native_ids(path, table=t)
                p = t.column("pruned").fill_null(False).to_numpy(zero_copy_only=False).astype(bool)
                held.add(nids[~p])
                now_pruned.add(nids[p])
            for path in pack.chunk_files(prev):
                t = pack.index_columns(path)
                nids = pack.native_ids(path, table=t)
                # a null `pruned` reads as not pruned (München's review: an
                # object array would make `~pruned` raise TypeError at the
                # walk's end, outside the except below)
                pruned = t.column("pruned").fill_null(False).to_numpy(zero_copy_only=False).astype(bool)
                index = t.column("index").to_numpy()
                eids = t.column("id").to_pylist()
                gone_now = ~held.has(nids) & ~pruned
                moved = now_pruned.has(nids)
                for k in np.flatnonzero(gone_now):
                    where = f"{prev}{_LOCATOR_SEP}{int(index[k])}"
                    if moved[k]:
                        yield gone.pruned(self.source_id, str(int(nids[k])), where, origin="wikidata", run=run,
                                          before=before, what=eids[k], rule=PRUNING_RULE)
                    else:
                        yield gone.withdrawn(self.source_id, str(int(nids[k])), where,
                                             origin="wikidata", run=run, before=before, what=eids[k])
        except (OSError, ValueError, pack.PackError) as e:
            # a pack unreadable: nothing is withdrawn on its word
            yield gone.unreadable(self.source_id, prev.name, str(prev), run=run, units="entities", e=e)

    # ---- fetch / parse ----------------------------------------------------------------------

    def work_span(self, row) -> tuple[str, int] | None:
        """The pack ROW GROUP an entity's line lives in — `plugin_io.work_span`
        for the parse pool, as wikipedia's multistream chunk: whoever reads
        one line of a group decompresses the group (1,000 lines), and each
        process caches a few. Keeping a group's entities in one part reads it
        once per page instead of once per child (München's py-spy of the
        records build, 2026-10-30: ~29 % of a child in row-group reads).
        Equal cost per group; None when the locator does not parse."""
        try:
            dump, index = split_locator(str(row.get("path") or ""))
        except (ValueError, AttributeError):
            return None
        from .pack import ROW_GROUP
        return f"{dump}|{index // ROW_GROUP}", ROW_GROUP

    def fetch(self, ref: DocRef) -> RawDoc:
        dump, index = split_locator(ref.locator)
        try:
            data = pack.line(dump, index)
        except pack.PackError as e:
            raise UnindexableDocument(f"entity {index} of {dump.name} not in its pack: {e}") from e
        except OSError as e:
            # the pack's FILE is not where it is read from — a cache being
            # carried, a drive not mounted: the node's condition, never the
            # entity's (2026-10-20). Deferred, not marked (CLAUDE.md)
            raise pack._missing(dump, f"the pack of {dump.name} cannot be read at {pack.pack_dir(dump)}: {e}") from e
        return RawDoc(ref=ref, raw_hash=hashlib.blake2b(data, digest_size=16).hexdigest(), data=data)

    def parse(self, raw: RawDoc) -> CanonicalDoc:
        dump, _index = split_locator(raw.ref.locator)
        obj = json.loads(raw.data)
        eid = str(obj.get("id") or "")
        if not ids.is_entity_id(eid):
            raise UnindexableDocument(f"not an item or property: {eid!r}")
        labels = pack.labels(dump)
        codes = pack.language_codes(dump)       # a pack not ready defers the document
        sections = []
        for lang in self.languages:
            sections.append((lang, textify.entity_text(obj, lang, labels, fallback=self.fallback_language,
                                                       codes=codes)))
            # parser 2 (operator, 2026-10-24): what the best-rank filter drops,
            # as a section of its own after the language's text, headed
            # `<lang>:history` — the text before it stays byte for byte
            history = textify.history_text(obj, lang, labels, fallback=self.fallback_language, codes=codes)
            if history:
                sections.append((history_heading(lang), history))
        title = next((obj["labels"][lang]["value"] for lang in (*self.languages, "mul", self.fallback_language)
                      if isinstance((obj.get("labels") or {}).get(lang), dict)
                      and (obj["labels"][lang] or {}).get("value")), None)
        if title is None:
            # parser 2 (operator, 2026-10-24): "showing an id is meaningless for
            # humans" — the name by names.py's order; the id only for an entity
            # with no label and no name statement at all
            named = names.display_name(obj, codes)
            title = named[1] if named else eid
        keys = [ids.canonical(eid)]
        for prop in _KEY_PROPERTIES:
            for st in (obj.get("claims") or {}).get(prop) or ():
                dv = (((st or {}).get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(dv, dict) and ids.is_entity_id(dv.get("id")):
                    key = ids.canonical(dv["id"])
                    if key not in keys:
                        keys.append(key)
        if self.keys_sorted:
            keys = sorted_keys(keys)
        # EVERYTHING THE DUMP STATES (invariant 11), minus nothing: the text
        # in `sections` is derived from these and from other entities' labels
        extra = {k: v for k, v in obj.items() if v not in (None, "", [], {})}
        return CanonicalDoc(
            uid=f"{self.source_id}:{ids.native_id_of(eid)}",
            title=title,
            creators=[],
            language="mul",
            date=None,
            subjects=[],
            keys=keys,
            extra=extra,
            sections=sections,
            raw_hash=raw.raw_hash,
        )


#: per entity, the names indexed at most (an entity's aliases can run long)
INDEX_NAMES_MAX = 2000


def index_names(extra: dict) -> tuple[list[tuple[str, str]], int]:
    """What the text index finds an entity BY NAME (operator, 2026-10-24:
    "names only"): every label and alias the dump gives it, in EVERY
    language, as `(language, name)`, and its popularity — how many wiki
    pages link it (`sitelinks`), Wikidata's own tie-break between entities
    of one name (WikibaseCirrusSearch rescores by sitelinks). A pure
    function of the record's `extra`, which keeps the whole entity
    (invariant 11), so a peer that fetched the records indexes the same
    names; nothing here enters `sections`, `content_hash` or a vector."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(lang, value) -> None:
        if isinstance(lang, str) and isinstance(value, str) and value.strip():
            key = (lang, value.strip())
            if key not in seen and len(out) < INDEX_NAMES_MAX:
                seen.add(key)
                out.append(key)
    for lang, v in sorted((extra.get("labels") or {}).items()):
        add(lang, (v or {}).get("value") if isinstance(v, dict) else None)
    for lang, vs in sorted((extra.get("aliases") or {}).items()):
        for v in vs or ():
            add(lang, (v or {}).get("value") if isinstance(v, dict) else None)
    sitelinks = extra.get("sitelinks")
    return out, len(sitelinks) if isinstance(sitelinks, dict) else 0


WikidataSource.index_names = staticmethod(index_names)

#: the Earth: a crater of the Moon has coordinates too
_EARTH = "Q2"


def _best(statements) -> list[dict]:
    """The best-ranked statements, as Wikidata's own "truthy" data takes them:
    the preferred ones, else the normal ones; never a deprecated one, nor one
    whose `end time` (P582) says it is over."""
    live = [s for s in statements or () if isinstance(s, dict) and "P582" not in (s.get("qualifiers") or {})
            and (s.get("mainsnak") or {}).get("snaktype", "value") == "value"]
    return [s for s in live if s.get("rank") == "preferred"] or [s for s in live if s.get("rank", "normal") == "normal"]


def _value(statement: dict) -> dict:
    v = ((statement.get("mainsnak") or {}).get("datavalue") or {}).get("value")
    return v if isinstance(v, dict) else {}


def index_place(extra: dict) -> tuple | None:
    """`(key, latitude, longitude, sitelinks, names, inside)` of an entity that
    has a place on Earth (P625) and an article somewhere — what a place index
    is made of (app/hold/place_index.py). `names`: its labels, those that only
    repeat the English or the `mul` one left out; `inside`: the keys of what
    it lies in (P131), else its country's (P17). A pure function of `extra`."""
    links = len(extra.get("sitelinks") or {})
    claims = extra.get("claims") or {}
    spots = [_value(s) for s in _best(claims.get("P625"))]
    spots = [v for v in spots if str(v.get("globe") or _EARTH).rsplit("/", 1)[-1] == _EARTH]
    if not links or not spots or not ids.is_entity_id(extra.get("id")):
        return None
    try:
        lat, lon = float(spots[0]["latitude"]), float(spots[0]["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    labels = {lang: v.get("value") for lang, v in (extra.get("labels") or {}).items() if isinstance(v, dict) and v.get("value")}
    usual = labels.get("en") or labels.get("mul")
    names = {lang: v for lang, v in sorted(labels.items()) if lang in ("en", "mul") or v != usual}
    if not names:
        return None
    inside = [v["id"] for v in map(_value, _best(claims.get("P131")) or _best(claims.get("P17"))) if ids.is_entity_id(v.get("id"))]
    return ids.canonical(extra["id"]), lat, lon, links, names, [ids.canonical(i) for i in inside]


WikidataSource.index_place = staticmethod(index_place)
#: a record's line without these bytes has no place: never decoded
WikidataSource.PLACE_MARK = b'"P625"'


def sorted_keys(keys: list[str]) -> list[str]:
    """09 §9.5's order for `keys`: by their UTF-8 bytes (a str's code points
    sort as its UTF-8 bytes do)."""
    return sorted(keys, key=lambda k: k.encode("utf-8"))


class WikidataSourceV3(WikidataSource):
    """PARSER 3, KEPT for a collection whose Codex names it (invariant 3):
    `keys` in statement order, the entity's own id first. Its lines are 4's
    with the keys sorted (`carried_keys`, app/hold/line_carry.py). Removed
    once no Codex names 3."""
    PARSER_VERSION = 3
    keys_sorted = False

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        if int(version) == self.PARSER_VERSION:
            return origin
        return entity_origin(origin, native_id) if int(version) == 2 else None

    def carried_keys(self, keys: list[str], version: int) -> list[str] | None:
        return list(keys) if int(version) in (self.PARSER_VERSION, 2) else None


class WikidataSourceV2(WikidataSourceV3):
    """PARSER 2, KEPT for a collection whose Codex names it (invariant 3).
    Its record's `origin` names the dated dump and the entity's ordinal, so a
    new run moves every line: the update by cadence refuses it
    (`origin_names_run`) until it is re-created, whose lines are these
    with `origin` rewritten (`carried_origin`) and, from 4, `keys` sorted
    (`carried_keys`). It reads an entity-id origin too (`local_of`,
    inherited). Removed once no Codex names 2."""
    PARSER_VERSION = 2
    origin_names_run = True

    def origin_of(self, locator: str, native_id, base) -> str:
        from app.engines import plugin_io
        return plugin_io.origin_locator(self, locator, base)

    def carried_origin(self, origin: str, native_id, version: int) -> str | None:
        return origin if int(version) == self.PARSER_VERSION else None

    def carried_keys(self, keys: list[str], version: int) -> list[str] | None:
        return list(keys) if int(version) == self.PARSER_VERSION else None


_V2 = WikidataSourceV2()
_V3 = WikidataSourceV3()

SOURCE = WikidataSource()
