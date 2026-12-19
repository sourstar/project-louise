"""Lexical layer — one Tantivy index per (collection, language group).

Languages with a snowball stemmer get their own analyzer; CJK is indexed as
character bigrams; everything else shares a generic lowercase analyzer.
Writes are idempotent: delete_documents(book_id) then re-add.
"""
import re
import threading
import tantivy
from ..engines import collections as collections_mod
from . import config
from ..format import stemming
from ..hold import text_index

_lock = threading.Lock()
_indexes: dict[tuple[str, str], tantivy.Index] = {}
#: ONE LOCK PER INDEX BEING OPENED (`get_index`). An open reads the index's
#: segments — their footers, term dictionaries and fast fields — from the
#: drive: seconds for a large one that is not in the cache (gutenberg's text
#: index is 54 GB in 21 language groups on a SATA drive). Under the module's
#: ONE lock, as it was, the open of one group held up the open of every other
#: group of every collection: the legs of a first search, run side by side,
#: opened their indexes one after the other
_opening: dict[tuple[str, str], threading.Lock] = {}
#: how many indexes `open_all` opens at once: I/O, not CPU
OPEN_THREADS = 8
#: base directory -> how many times its handles were forgotten (`forget`,
#: `forget_missing`). An open that began before a forget does not store its
#: handle after it (`get_index`): the forget waits for the opens it can see
#: (`_opens_settled`), and one that registered while it waited is caught here
_forgotten: dict[str, int] = {}
#: the same key -> (the one writer for that index, its lock). See `_writer`.
_writers: dict = {}


def base_of(collection=None):
    """Where this collection's language-group indexes are: its own
    `fts_dir`, or the shared directory its placement names (sisters share
    one text index, app/hold/text_index.py)."""
    if collection is None:
        collection = collections_mod.default_collection()
    return text_index.base(collection.fts_dir)


class ReaderWrite(RuntimeError):
    """A sister that READS a shared text index was asked to write it: its
    writer indexes (app/hold/text_index.py). Never reached by the worker, whose
    reader copies marks instead; a guard against any other path."""

def group_for(lang: str) -> str:
    lang = (lang or "und").split("-")[0]
    if lang in config.STEMMER_LANGS:
        return lang
    if lang in config.CJK_LANGS:
        return "cjk"
    return "other"

def pystem_algorithm(group: str) -> str | None:
    """The PyStemmer algorithm for a group, or None when tantivy stems it
    (see config.PYSTEM_LANGS for why the split exists)."""
    if group in config.PYSTEM_LANGS and group in config.STEMMER_LANGS:
        return config.STEMMER_LANGS[group]
    return None

def _schema(group: str, validity: bool = False, names: bool = False) -> tantivy.Schema:
    """Per GROUP, deliberately: adding a field changes the schema, and
    tantivy refuses to open an index whose on-disk schema differs. Scoping
    body_stem to the groups that use it means adopting PyStemmer for one
    language rebuilds ONE index instead of every index on the node.
    `validity`: a versioned collection's three columns (app/engines/validity.py),
    fast fields a search ranges over; only such a collection's indexes
    carry them, so every other index keeps its schema. `names`: the exact
    names a record is found by and its popularity (`index_names_of`), only
    in a collection whose plugin gives them (wikidata), for the same reason."""
    b = tantivy.SchemaBuilder()
    b.add_integer_field("book_id", stored=True, indexed=True, fast=True)
    if validity:
        for col in ("valid_from", "valid_to", "shown"):
            b.add_integer_field(col, stored=True, indexed=True, fast=True)
    b.add_text_field("chunk_id", stored=True, tokenizer_name="raw")
    b.add_text_field("chapter", stored=True, tokenizer_name="default")
    b.add_text_field("lang", stored=True, tokenizer_name="raw")
    b.add_text_field("body", stored=True, tokenizer_name="lang_tok")
    if HEADING_IN_BODY and not pystem_algorithm(group):
        # the heading folded into the body, indexed only: `body` stays the
        # stored text the reader and the reranker see
        b.add_text_field("body_idx", stored=False, tokenizer_name="lang_tok")
    if pystem_algorithm(group):
        # stems get their own field so `body` keeps the ORIGINAL text for
        # snippets; not stored, because nobody reads stems
        b.add_text_field("body_stem", stored=False, tokenizer_name="stem_tok")
    if names:
        # whole names as keys (`name_key`), matched exactly; doc ids only
        b.add_text_field(NAME_KEYS, stored=False, tokenizer_name="raw", index_option="basic")
        b.add_integer_field(POPULARITY, stored=False, indexed=False, fast=True)
    return b.build()

def _analyzer_for(group: str) -> tantivy.TextAnalyzer:
    if group == "cjk":
        base = tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.ngram(2, 2, False))
    else:
        base = tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple())
    base = base.filter(tantivy.Filter.remove_long(64)).filter(tantivy.Filter.lowercase())
    # PYSTEM_LANGS are stemmed by app/format/stemming.py before they get here, so
    # tantivy must not stem them again — and for Greek it cannot: its
    # stemmer panics (docs/notes/upstream-rust-stemmers-greek.md).
    if group in config.STEMMER_LANGS and not pystem_algorithm(group):
        base = base.filter(tantivy.Filter.stemmer(config.STEMMER_LANGS[group]))
    return base.build()

def _stem_analyzer() -> tantivy.TextAnalyzer:
    """For body_stem, whose content is ALREADY lowercased and stemmed —
    split it and nothing more."""
    base = tantivy.TextAnalyzerBuilder(tantivy.Tokenizer.simple())
    return base.filter(tantivy.Filter.remove_long(64)).build()

def manual_reader(idx: tantivy.Index) -> tantivy.Index:
    """The Index's reader reloads only when asked (tantivy's
    `ReloadPolicy::Manual`), never on its own after a commit.

    tantivy-py opens every Index with a reader on `OnCommitWithDelay`: a
    watcher thread that, on every commit — each fts batch, each merge —
    opens a new searcher over every segment. The worker kept one Index per
    (collection, group) for its life and commits all day, so it re-opened
    pubmed's 40 M-document segments after every batch, for a searcher it
    never reads: every read here calls `idx.reload()` first. The node's
    memray (2026-11-08, pubmed alone, 81 s): 73.45 GB allocated under
    `tantivy.Index(...)` in this module and 6–7.5 GB per rdf commit under
    the catalog's (app/store/catalog.py `_open`), native, beside the worker's
    OOM kills (docs/notes/STATUS.md)."""
    idx.config_reader("Manual", 0)
    return idx


class IndexMissing(RuntimeError):
    """A text index read elsewhere (a placement, app/hold/text_index.py) that is
    not there: refused, never made empty where it should be."""


#: (manifest, group) a get_index found marked and holding no index: refused
#: for this process's life (a writer makes a group's index before it marks)
_marked_groups: set[tuple[str, str]] = set()


def _marked_in(collection, group: str) -> bool:
    """Whether the collection's manifest marks a document of `group`
    indexed (`fts_done=1`): a document of one language marks its language's
    group; a marked multilingual (`mul`) document marks every group its
    sections can be in — each declared section language's and `other`
    (`groups_for_lang`, as `delete_book` deletes it; the fourth read of
    cf91b9ac). Read only where the group's index is missing: never on the
    hot path."""
    import sqlite3
    from pathlib import Path
    manifest = getattr(collection, "manifest_path", None)
    if manifest is None or not Path(manifest).is_file():
        return False
    key = (str(manifest), group)
    if key in _marked_groups:
        return True
    try:
        con = sqlite3.connect(f"file:{manifest}?mode=ro", uri=True, timeout=30)
        try:
            langs = [r[0] for r in con.execute("SELECT DISTINCT lang FROM documents WHERE fts_done=1")]
        finally:
            con.close()
    except sqlite3.Error:
        return False
    hit = any(group in groups_for_lang(collection, l) for l in langs)
    if hit:
        _marked_groups.add(key)
    return hit


def _refuse_missing(collection, root, group: str) -> None:
    """A collection whose placement names an index directory that does not
    exist is refused in words, never given an empty one made there: it
    would answer every search with nothing while its marks say every
    document is indexed (a carry that moved the index it reads, 2026-11-27).
    A group missing INSIDE an existing directory is its writer's to make,
    as it always was."""
    from pathlib import Path
    own = Path(getattr(collection, "fts_dir", root))
    root = Path(root)
    if root == own:
        return
    name = getattr(collection, "name", "?")
    if not root.is_dir():
        raise IndexMissing(f"{name}: its text index is read at {root} (state/text-index.json), which does "
                           f"not exist; nothing is made there: `louise hold collection unshare {name}`")


#: set while a WRITE opens its index (`_for_write`): only a write makes an
#: index where the manifest marks the group indexed. A thread's own flag, so
#: the signature every caller (and every test's stand-in) uses is unchanged
_writing = threading.local()


def _for_write(group: str, collection=None) -> tantivy.Index:
    """`get_index` for a write (`index_books`, `rewrite_without`): it makes
    the group's index where it is missing — the write puts its data there."""
    _writing.on = True
    try:
        return get_index(group, collection)
    finally:
        _writing.on = False


def get_index(group: str, collection=None) -> tantivy.Index:
    """The group's index, opened once per process. A WRITE (`_for_write`:
    `index_books`, `rewrite_without`) makes it where it is missing. A READ
    never makes an empty index where the collection's manifest marks a
    document of the group indexed (third read of 74c95825, 2026-11-27: a
    search while a group is being formed made one, which would answer nothing
    for them): it refuses in words (`IndexMissing`). A delete opens none that
    is missing (`delete_book`, `delete_books`: nothing is held there)."""
    if collection is None:
        collection = collections_mod.default_collection()
    why = text_index.withheld(collection)
    if why:
        # her placement no longer holds (the boot's check, app/hold/text_index.py):
        # her text leg is withheld in words, nothing is read or made
        raise IndexMissing(f"{getattr(collection, 'name', '?')}: {why}")
    # Keyed on the physical path, not collection.name: two different
    # Collection instances can share a name (most concretely, in tests that
    # build ad-hoc Collections) while pointing at different fts_dirs — a
    # name-keyed cache would silently return the wrong index or crash with a
    # stale-lock error when that happens.
    root = base_of(collection)
    key = (str(root), group)
    with _lock:
        if key in _indexes:
            return _indexes[key]
        gate = _opening.setdefault(key, threading.Lock())
        epoch = _forgotten.get(key[0], 0)
    _refuse_missing(collection, root, group)
    # THE OPEN IS OUTSIDE THE MODULE'S LOCK, under this index's own: two
    # callers of one index still open it once, and the open of another index
    # waits for nobody (`_opening`)
    with gate:
        with _lock:
            if key in _indexes:
                return _indexes[key]             # opened while this caller waited
        path = root / group
        if not getattr(_writing, "on", False) and not (path / "meta.json").is_file() \
                and _marked_in(collection, group):
            raise IndexMissing(f"{getattr(collection, 'name', '?')}: its manifest marks documents of the "
                               f"{group!r} text index indexed, and {path} holds no index: none is made "
                               f"empty there (it would answer nothing for them). The worker's boot "
                               f"places the index again (`louise node restart`); a lost one is rebuilt "
                               f"by `louise dev reindex`")
        path.mkdir(parents=True, exist_ok=True)
        from app.engines import validity as validity_mod
        with_validity = validity_mod.declared(collection) is not None
        try:
            idx = tantivy.Index(_schema(group, with_validity, names_capable(collection)), path=str(path))
        except Exception as e:
            raise RuntimeError(_open_failure(path, e)) from None
        idx.register_tokenizer("lang_tok", _analyzer_for(group))
        if pystem_algorithm(group):
            idx.register_tokenizer("stem_tok", _stem_analyzer())
        manual_reader(idx)
        with _lock:
            if _forgotten.get(key[0], 0) == epoch:
                _indexes[key] = idx
                _writers.pop(key, None)     # a new Index object: a writer on the old one is stale
            # else: the collection was forgotten while this opened. The caller
            # keeps its own reference, as a thread that held one always did;
            # the handle is not kept for the next caller, whose collection at
            # this path may be another one
        return idx


def open_all(collection, *, threads: int | None = None) -> tuple[list[str], dict[str, str], float]:
    """EVERY LANGUAGE GROUP OF A COLLECTION'S TEXT INDEX OPENED NOW, several
    at once (I/O), each with its searcher made — what the first search of a
    process otherwise does while a reader waits (app/ask/warmup.py). Returns (the
    groups opened, {group: why it could not be}, the seconds it took). Opens
    for reading only: nothing is written but a group's empty directory, which
    `existing_groups` never lists. Never raises."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.monotonic()
    try:
        groups = existing_groups(collection)
    except Exception as e:   # noqa: BLE001 — a folder that cannot be listed: nothing to open
        return [], {"": f"{type(e).__name__}: {str(e)[:200]}"}, time.monotonic() - t0
    failed: dict[str, str] = {}

    def one(group: str) -> str | None:
        try:
            idx = get_index(group, collection)
            idx.reload()
            idx.searcher()
            return group
        except Exception as e:   # noqa: BLE001 — said, and the others still open
            failed[group] = f"{type(e).__name__}: {str(e)[:200]}"
            return None
    if not groups:
        return [], failed, time.monotonic() - t0
    with ThreadPoolExecutor(max_workers=max(1, min(threads or OPEN_THREADS, len(groups))),
                            thread_name_prefix="fts-open") as ex:
        opened = [g for g in ex.map(one, groups) if g]
    return opened, failed, time.monotonic() - t0

def _open_failure(path, e: Exception) -> str:
    """Why a text index could not be opened, as what to do about it: search()
    swallows exceptions, so without it the only symptom is a language that
    silently returns no hits. Every failure used to be called a schema
    mismatch — "delete the index and re-index" — and a lock that could not
    be taken read as one too (München, 2026-10-21: a read-only mount; that
    advice would have deleted a healthy index)."""
    said = f"{type(e).__name__}: {e}"
    if "Lockfile" in str(e) or "Read-only file system" in str(e):
        return (f"tantivy index at {path} could not be opened: its lock file cannot be "
                f"taken ({said}). tantivy writes it even to read, so the index "
                f"directory must be writable; the index itself is not at fault")
    if "schema does not match" in str(e):
        return (f"tantivy index at {path} was built with a different schema ({said}). "
                f"This happens when a language joins or leaves config.PYSTEM_LANGS. "
                f"Delete {path} and re-index that language's documents "
                f"(UPDATE documents SET fts_done=0 WHERE lang=...)")
    return f"tantivy index at {path} could not be opened ({said})"


def existing_groups(collection=None) -> list[str]:
    root = base_of(collection)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and (p / "meta.json").exists()
                  and not p.name.startswith("_"))   # `_catalog` is app/store/catalog.py's, not a group

#: (meta.json path, its mtime_ns) -> the languages that index holds
_group_langs: dict[tuple[str, int], list[str]] = {}
#: stored `lang` values that name no language to translate into
_NOT_LANGUAGES = {"", "und", "zxx", "mul", "mis"}


def group_languages(group: str, collection=None) -> list[str]:
    """The languages a group's index holds. A one-language group is its own
    language; a MIXED group (cjk, other) holds whatever its documents say,
    read off the `lang` field's term dictionary — gutenberg's `other` holds
    some forty (Latin, Esperanto, Tagalog, Welsh, …). Cached on the index's
    own meta.json, path and mtime: a commit changes it, a name never does."""
    if group not in ("cjk", "other"):
        return [group]
    meta = base_of(collection) / group / "meta.json"
    try:
        key = (str(meta), meta.stat().st_mtime_ns)
    except OSError:
        return []
    hit = _group_langs.get(key)
    if hit is not None:
        return hit
    try:
        idx = get_index(group, collection)
        idx.reload()
        terms = idx.searcher().terms_with_prefix("lang", "")
    except Exception:   # noqa: BLE001 — an unreadable index holds nothing we can name
        return []
    langs = sorted({str(t).split("-")[0].lower() for t, n in terms if n > 0}
                   - _NOT_LANGUAGES)
    if len(_group_langs) > 256:
        _group_langs.clear()
    _group_langs[key] = langs
    return langs


def group_sizes(collection=None) -> dict[str, int]:
    """Chunks indexed per language group, from each index's own searcher —
    what query translation orders its languages by, largest first. An
    unreadable group counts as empty rather than failing the search."""
    sizes: dict[str, int] = {}
    for group in existing_groups(collection):
        try:
            idx = get_index(group, collection)
            idx.reload()
            sizes[group] = int(idx.searcher().num_docs)
        except Exception:   # noqa: BLE001
            sizes[group] = 0
    return sizes


#: (meta.json path, its mtime_ns) -> the documents that index holds
_group_docs: dict[tuple[str, int], int] = {}


def group_documents(collection=None) -> dict[str, int]:
    """DOCUMENTS indexed per language group — what a query's main languages
    are counted in (05 §5.2, amended 2026-10-10; `language_plan.main_of`).
    The distinct `book_id`s of each index, by tantivy's cardinality over the
    fast field: an estimate (HyperLogLog, exact for small indexes, 1.6 % off
    on 2M chunks of 50k books) in 46 ms for 2M chunks, measured. Cached on
    the index's own meta.json, path and mtime, as `group_languages` is. A
    group with no index on disk, or one that cannot be read, holds 0 —
    never created by asking."""
    if collection is None:
        collection = collections_mod.default_collection()
    out: dict[str, int] = {}
    root = base_of(collection)
    for group in existing_groups(collection):
        meta = root / group / "meta.json"
        try:
            key = (str(meta), meta.stat().st_mtime_ns)
        except OSError:
            out[group] = 0
            continue
        hit = _group_docs.get(key)
        if hit is None:
            try:
                idx = get_index(group, collection)
                idx.reload()
                hit = int(idx.searcher().cardinality(tantivy.Query.all_query(), "book_id"))
            except Exception:   # noqa: BLE001 — an unreadable group counts as empty
                hit = 0
            if len(_group_docs) > 1024:
                _group_docs.clear()
            _group_docs[key] = hit
        out[group] = hit
    return out


def _add_one(writer, algorithm, lang: str, book_id: int, chunks: list[dict],
             extra: dict | None = None, names: tuple | None = None):
    writer.delete_documents("book_id", book_id)
    for i, c in enumerate(chunks):
        fields = dict(book_id=book_id, chunk_id=c["id"],
                      chapter=c["chapter"] or "", lang=lang or "und",
                      body=c["text"])
        if extra:
            fields.update(extra)          # a versioned collection's columns
        if names is not None and i == 0:
            # the record's names on its FIRST chunk alone: one hit per record
            fields[NAME_KEYS], fields[POPULARITY] = name_keys(names[0]), int(names[1])
        fields.update(_indexed(algorithm, c["chapter"] or "", c["text"]))
        writer.add_document(tantivy.Document(**fields))


def _indexed(algorithm, heading: str, text: str) -> dict:
    """The indexed-only fields of a chunk: its stems (a PyStemmer group),
    and with HEADING_IN_BODY its heading folded into the one field the query
    reads, k times ahead of the body."""
    folded = (f"{heading} " * HEADING_IN_BODY + text) if HEADING_IN_BODY and heading else text
    if algorithm:
        return {"body_stem": stemming.stem_text(algorithm, folded)}
    return {"body_idx": folded} if HEADING_IN_BODY else {}


def _writer(key, idx):
    """The worker's ONE writer for this index, created on first use and kept
    — the same thing app/store/catalog.py does for the catalog, and for the same
    reason it says there: a writer per batch had to `wait_merging_threads()`
    before it could let go of the directory, and that wait happens inside the
    fts stage's manifest transaction, which every other writer of that
    manifest is queued behind.

    MEASURED, 2026-09-22: a fixed 4.5 s per fts batch, against 35 ms per
    document — a 64 MB heap allocated, a commit, and those merges, none of
    which shrink with the batch. The sizer now amortises a fixed cost over a
    bigger batch (app/node/sizing.py); this removes most of it instead.

    Returns (writer, lock). The lock is the writer's: tantivy allows ONE
    writer per directory, so the search path's deletes and the stage's
    commits take turns rather than racing for it."""
    with _lock:
        got = _writers.get(key)
        if got is None:
            got = _writers[key] = (idx.writer(heap_size=64_000_000), threading.Lock())
        return got


def _opens_settled(wanted) -> None:
    """Wait for the opens in flight of the indexes `wanted(key)` names: a
    handle dropped by `forget` must not be put back by an open that began
    before it (under the module's one lock, as it was, the forget waited for
    that open by construction). Each gate is taken and let go; the module's
    lock is not held meanwhile."""
    with _lock:
        gates = [g for k, g in _opening.items() if wanted(k)]
    for g in gates:
        with g:
            pass


def forget(fts_dir) -> int:
    """Drop this process's handles on the indexes under `fts_dir` — for a
    collection that LEFT the node. The caches are keyed on the path, and a
    collection re-created at the same path would otherwise be written through
    the old Index and writer, whose files are gone: normattiva, 2026-10-13,
    "An index writer was killed … io::Error" on 244 documents. A thread still
    holding one keeps its own reference; nothing is closed here. How many
    handles went."""
    base = str(fts_dir)
    with _lock:
        _forgotten[base] = _forgotten.get(base, 0) + 1     # an open in flight stores nothing after this
    _opens_settled(lambda k: k[0] == base)
    with _lock:
        _forgotten[base] += 1                              # nor one that began while this waited
        keys = [k for k in _indexes if k[0] == base] + [k for k in _writers if k[0] == base]
        for k in keys:
            _indexes.pop(k, None)
            _writers.pop(k, None)
            _opening.pop(k, None)
    return len(set(keys))


def forget_missing() -> int:
    """Drop this process's handles on indexes whose directory is gone — a
    collection's index renamed to a sister at its forget (app/hold/text_index.py
    `hand_over`), whose path a collection made again under the name would
    reuse."""
    from pathlib import Path
    with _lock:
        for b in {k[0] for k in list(_indexes) + list(_writers) + list(_opening)}:
            if not Path(b).is_dir():
                _forgotten[b] = _forgotten.get(b, 0) + 1
    _opens_settled(lambda k: not Path(k[0]).is_dir())
    with _lock:
        for b in {k[0] for k in list(_indexes) + list(_writers) + list(_opening)}:
            if not Path(b).is_dir():
                _forgotten[b] = _forgotten.get(b, 0) + 1
        keys = [k for k in list(_indexes) + list(_writers) if not Path(k[0]).is_dir()]
        for k in keys:
            _indexes.pop(k, None)
            _writers.pop(k, None)
            _opening.pop(k, None)
    return len(set(keys))


def release_under(base) -> int:
    """Let go of this process's writers, and drop its handles, on the
    indexes under `base` — a forget about to rename that folder to the
    sister who reads it (app/hold/text_index.py `hand_over`): the tantivy writer
    lock goes with the writer. How many writers went."""
    b = str(base)
    with _lock:
        held = [(k, v) for k, v in _writers.items() if k[0] == b]
        for k, _ in held:
            _writers.pop(k, None)
        for k in [k for k in _indexes if k[0] == b]:
            _indexes.pop(k, None)
    for _key, (writer, lock) in held:
        with lock:
            writer.wait_merging_threads()      # consumes it: the directory is free
    return len(held)


def close_all() -> None:
    """Let go of every writer this process holds — for tests, whose
    collections come and go. The worker keeps its writers until it exits.
    Each under ITS OWN lock: taking a writer from a thread still inside a
    commit raises "Already borrowed" (app/store/catalog.py learned that live)."""
    with _lock:
        held = list(_writers.items())
        _writers.clear()
    for _key, (writer, lock) in held:
        with lock:
            writer.wait_merging_threads()      # consumes it: the directory is free


def index_books(entries, collection=None) -> None:
    """Index several documents through ONE writer per language group.

    `entries` is an iterable of (lang, book_id, chunks[, columns[, names]]):
    `names` is `index_names_of`'s (pairs, popularity) for a collection whose
    plugin gives them, else None.

    The per-document writer this replaced cost a fresh 64 MB allocation, a
    commit and a merge wait for EVERY document — a fixed cost that does not
    shrink with the document. Measured live: ~30s for a 2 kb genome
    scaffold, the same as for a 23 MB chromosome arm, because the work is in
    the commit and not in the content. The per-BATCH writer that replaced it
    still cost 4.5 s a batch (the node, 2026-09-22, regressing duration on
    batch size over 31 batches, against 35 ms per document), so the writer is
    now KEPT — see `_writer`.

    Still idempotent per document: `delete_documents(book_id)` stays keyed on
    the individual book, so re-running a batch — in whole or in part — cannot
    duplicate anything. The caller must mark the documents done only AFTER
    this returns (see worker_fts.stage_fts): a crash between the commit here and
    that mark simply re-indexes them, which is a no-op by construction.
    """
    if collection is not None and not text_index.writes(collection):
        raise ReaderWrite(f"{collection.name} reads the text index its sister "
                          f"{text_index.role(collection).writer} writes: it never indexes")
    by_group: dict[str, list] = {}
    languages = section_languages(collection)
    mul_groups: list[str] | None = None   # the groups a `mul` record can be in, held on disk
    for entry in entries:
        lang, book_id, chunks = entry[0], entry[1], entry[2]
        extra = entry[3] if len(entry) > 3 else None     # app/engines/validity.py's columns
        names = entry[4] if len(entry) > 4 else None
        parts = by_section_language(lang, chunks, languages)
        reached: set[str] = set()
        for k, (part_lang, part) in enumerate(parts):
            # the names ride on the record's first part (its first chunk)
            reached.add(group_for(part_lang))
            by_group.setdefault(group_for(part_lang), []).append(
                (part_lang, book_id, part, extra, names if k == 0 else None))
        if (lang or "") == MULTILINGUAL and languages:
            # A `mul` RECORD THAT LOST A SECTION LANGUAGE (P6 of the 2026-11-21
            # review), or every chunk: its rows in the groups its new chunks do
            # not reach went nowhere, and stayed. The groups it CAN be in are
            # known — each declared language's and `other` (`groups_for_lang`)
            # — so the record is deleted in each of those its chunks do not
            # reach: a delete by book_id, in the same commit as the batch's
            # writes there; a group with no index on disk holds nothing and is
            # not created. Bounded by the declared languages, never a read of
            # the index (a per-batch read of every group was 2026-11-08's
            # 73 GB pattern)
            if mul_groups is None:
                mul_groups = [g for g in groups_for_lang(collection, MULTILINGUAL)
                              if (base_of(collection) / g / "meta.json").is_file()]
            for g in mul_groups:
                if g not in reached:
                    by_group.setdefault(g, []).append((MULTILINGUAL, book_id, [], None, None))
    for group, items in by_group.items():
        idx = _for_write(group, collection)
        algorithm = pystem_algorithm(group)
        writer, lock = _writer((str(base_of(collection)), group), idx)
        with lock:
            for lang, book_id, chunks, extra, names in items:
                _add_one(writer, algorithm, lang, book_id, chunks, extra, names)
            writer.commit()
        # NOT wait_merging_threads(): the merges run on the writer's own
        # threads and the writer is kept, so nothing here waits for them —
        # which is the whole point, because this runs inside the manifest's
        # write transaction.


#: a record IN SEVERAL LANGUAGES (ISO 639-2 `mul`): wikidata's entity, one
#: section per language, its heading the language's code (09 §9.5;
#: wikidata-build-plan.md "What is a record")
MULTILINGUAL = "mul"


# ---- names (operator, 2026-10-24: wikidata, "names only") -----------------
#
# A collection whose plugin gives `index_names(extra)` (wikidata) is also
# searched BY NAME: every label and alias of a record, in every language,
# indexed as a whole-name key on its first chunk, with its popularity.
# A question finds a record when one of the question's word sequences IS one
# of its names — Wikidata's own "near match" (WikibaseCirrusSearch), ranked
# the way it ranks: the longer name first ("Monaco di Baviera" before
# "Monaco"), then the more linked entity (sitelinks) — so a famous entity is
# not outranked by an obscure one for having more names, as BM25 over a bag
# of every name would rank it (a field's length divides its score). The
# names enter no record, no section and no vector: index only, rebuilt from
# the records like the rest of the text index.
#
# THE STANDARD ALTERNATIVE in full: Elasticsearch with WikibaseCirrusSearch's
# mapping (per-language label fields, `labels_all`, near-match and a
# popularity rescore) — a search service beside tantivy; it pays if names
# need fuzzy or prefix matching, which exact keys do not give.

NAME_KEYS, POPULARITY = "name_keys", "popularity"
#: the longest word sequence of a question tried as a name
NAME_MAX_WORDS = 8
#: a one-word sequence shorter than this (in ASCII) is no name worth a hit
NAME_MIN_CHARS = 3


def names_capable(collection) -> bool:
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(collection, "plugin", None))
    return callable(getattr(plugin, "index_names", None))


def index_names_of(collection, extra: dict | None) -> tuple | None:
    """`(pairs, popularity)` from a record's `extra`, or None."""
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(collection, "plugin", None))
    fn = getattr(plugin, "index_names", None)
    return fn(extra or {}) if callable(fn) else None


def name_key(text: str) -> str:
    """A name as it is matched: NFKC, case-folded, without diacritics, every
    run of what is not a letter or digit one space. The question's word
    sequences are made the same way, so "Pechino", "PECHINO" and "pechino"
    are one key, and "Beyoncé" is "beyonce"."""
    import unicodedata
    t = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text or "").casefold())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return " ".join("".join(ch if ch.isalnum() else " " for ch in t).split())


def name_keys(pairs) -> list[str]:
    """Every name twice: `|<key>` (any language) and `<lang>|<key>` (the
    language's base code: `en-gb` → `en`), for a search limited to
    languages. Sorted, so a record is indexed the same way every time."""
    out: set[str] = set()
    for lang, name in pairs:
        k = name_key(name)
        if k:
            out.add("|" + k)
            out.add(f"{str(lang).split('-')[0].lower()}|{k}")
    return sorted(out)


def _name_grams(query: str) -> dict[int, list[str]]:
    """The question's word sequences by length, longest first."""
    words = name_key(query).split()
    out: dict[int, list[str]] = {}
    for n in range(min(NAME_MAX_WORDS, len(words)), 0, -1):
        grams = sorted({" ".join(words[i:i + n]) for i in range(len(words) - n + 1)})
        if n == 1:
            grams = [g for g in grams if not (g.isascii() and len(g) < NAME_MIN_CHARS)]
        if grams:
            out[n] = grams
    return out


def search_names(collection, query: str, limit: int, langs: list[str] | None = None,
                 book_ids: list[int] | None = None, validity: dict | None = None) -> list[dict]:
    """The records one of whose names IS a word sequence of `query` — in any
    language, or in one of `langs` when the search is limited to languages —
    longest name first, then the most linked, as `search` returns hits (the
    record's first chunk). `[]` for a collection without names."""
    if not names_capable(collection) or limit <= 0:
        return []
    grams = _name_grams(query)
    if not grams:
        return []
    prefixes = [f"{l.split('-')[0].lower()}|" for l in langs] if langs else ["|"]
    out: list[dict] = []
    seen: set[int] = set()
    try:
        for n, gs in grams.items():
            keys = [p + g for p in prefixes for g in gs]
            band: list[dict] = []
            for group in existing_groups(collection):
                idx = get_index(group, collection)
                idx.reload()
                q = tantivy.Query.term_set_query(idx.schema, NAME_KEYS, keys)
                if book_ids:
                    q = tantivy.Query.boolean_query([
                        (tantivy.Occur.Must, q),
                        (tantivy.Occur.Must, tantivy.Query.term_set_query(idx.schema, "book_id", book_ids))])
                if validity:
                    from app.engines import validity as validity_mod
                    for f in validity_mod.fts_filters(idx.schema, validity):
                        q = tantivy.Query.boolean_query([(tantivy.Occur.Must, q), (tantivy.Occur.Must, f)])
                searcher = idx.searcher()
                for pop, addr in searcher.search(q, limit, order_by_field=POPULARITY).hits:
                    doc = searcher.doc(addr)
                    band.append({"book_id": doc["book_id"][0], "chunk_id": doc["chunk_id"][0],
                                 "chapter": doc["chapter"][0] if doc["chapter"] else "",
                                 "lang": doc["lang"][0], "text": doc["body"][0],
                                 "popularity": int(pop), "source": f"names:{group}"})
            # the band in one order on every peer: the most linked, then the record
            band.sort(key=lambda h: (-h["popularity"], tie_key(h["chunk_id"])))
            for h in band:
                if h["book_id"] in seen:
                    continue
                seen.add(h["book_id"])
                h["score"] = float(n) + min(h["popularity"], 999_999) / 1_000_000
                out.append(h)
                if len(out) >= limit:
                    return out
    except Exception:
        return out
    return out


def section_languages(collection) -> tuple[str, ...]:
    """The languages a collection's `mul` records are written in, one section
    each, headed by the code: its plugin's declared `languages` (wikidata:
    `("en",)`; the Codex's list, fixed for the collection's life, 02 §2.7).
    `()` for a plugin that declares none — every other one today. The ONE
    source for the text leg here and for the legs that filter by the record's
    language (`retrieval.limited_langs`)."""
    plugin = collections_mod.PLUGIN_REGISTRY.get(getattr(collection, "plugin", None))
    return tuple(getattr(plugin, "languages", ()) or ())


def by_section_language(lang: str, chunks: list[dict],
                        languages: tuple[str, ...] = ()) -> list[tuple[str, list[dict]]]:
    """A document's chunks as (language, chunks) by the index group they go
    to. A `mul` record's sections are each written in ONE language, named by
    its heading: each is indexed in that language's group, stemmed as that
    language, with that language stored — so "in English" finds a wikidata
    entity's English text, and the English stemmer reads it (2026-10-24: all
    75.9 M of the node's sat in `other`, unstemmed, and every language-limited
    search skipped them).

    ONLY A HEADING THE PLUGIN DECLARES (`languages`, `section_languages`)
    names a language. The first form took any two or three letters for a
    code, and a `mul` record headed otherwise would have been filed under a
    language that is not one: pubmed's structured abstracts carry "AIM",
    gutenberg's chapters "II" and "IV" (caught 2026-10-24, before any node
    ran it). Any other heading keeps the record's `mul`, in `other`, as before.
    Every other record: one part, its own language, as before. The list is
    fixed for the collection's life, so a re-index never leaves a part in a
    group it has left. A heading `<language>:<part>` — wikidata's history
    section, `en:history` (parser 2) — is that language's text too."""
    if (lang or "") != MULTILINGUAL or not languages:
        return [(lang, chunks)]
    parts: dict[str, list[dict]] = {}
    for c in chunks:
        head = (c.get("chapter") or "").strip().split(":", 1)[0]
        parts.setdefault(head if head in languages else MULTILINGUAL, []).append(c)
    return list(parts.items()) or [(lang, chunks)]


def index_book(lang: str, book_id: int, chunks: list[dict], collection=None):
    """One document, one commit — for callers that genuinely have one."""
    index_books([(lang, book_id, chunks)], collection)

def groups_for_lang(collection, lang: str | None) -> list[str]:
    """The groups a document of `lang` sits in: its language's group, and
    for a `mul` record every group its sections can be in (as `delete_book`)."""
    lang = lang or "und"
    if lang == MULTILINGUAL:
        return list(dict.fromkeys([group_for(l) for l in section_languages(collection)] + [group_for(lang)]))
    return [group_for(lang)]


def delete_book(lang: str, book_id: int, collection=None):
    """A `mul` record's sections may be in several groups
    (`by_section_language`): it is deleted from each group its sections can
    be in, and from `other`. A sister that reads a shared index deletes
    nothing: its writer, holding the same records, makes the same deletes."""
    if collection is not None and not text_index.writes(collection):
        return
    base = base_of(collection)
    groups = [group_for(lang)]
    if (lang or "") == MULTILINGUAL:
        groups = list(dict.fromkeys([group_for(l) for l in section_languages(collection)] + groups))
    for group in groups:
        if not (base / group / "meta.json").is_file():
            continue                    # nothing held there, and a delete makes no index
        idx = get_index(group, collection)
        writer, lock = _writer((str(base), group), idx)
        with lock:
            writer.delete_documents("book_id", book_id)
            writer.commit()

def books_held(group: str, book_ids, collection=None) -> int:
    """How many entries this group's index holds for these documents — a
    READ: whether removing them needs the writer at all, which a running
    worker keeps (one writer per directory; tools/wikipedia_drop_twins.py).
    0 for a group with no index on disk, and none is created by asking."""
    if collection is None:
        collection = collections_mod.default_collection()
    ids = sorted({int(b) for b in book_ids})
    if not ids or not (base_of(collection) / group / "meta.json").is_file():
        return 0
    idx = get_index(group, collection)
    idx.reload()
    query = tantivy.Query.term_set_query(idx.schema, "book_id", ids)
    return int(idx.searcher().search(query, limit=1, count=True).count)


def delete_books(group: str, book_ids, collection=None) -> int:
    """`delete_book` for many documents of ONE group, in ONE commit — the
    commit is what costs (`_writer`'s docstring), never the deletes. A `mul`
    record's sections may sit in several groups: those go through
    `delete_book`. Returns how many documents were named."""
    if collection is None:
        collection = collections_mod.default_collection()
    ids = sorted({int(b) for b in book_ids})
    if not ids:
        return 0
    if not text_index.writes(collection):
        return len(ids)             # its writer deletes them (`delete_book`)
    if not (base_of(collection) / group / "meta.json").is_file():
        return len(ids)             # nothing held there, and a delete makes no index
    idx = get_index(group, collection)
    writer, lock = _writer((str(base_of(collection)), group), idx)
    with lock:
        for book_id in ids:
            writer.delete_documents("book_id", book_id)
        writer.commit()
    return len(ids)

def rewrite_without(group: str, collection=None) -> int:
    """Rewrite this group's index from its own live documents, so that what
    was deleted from it is gone from the DISK and not only from search.

    tantivy deletes by marking: a segment keeps a deleted document's bytes
    until a merge rewrites it, and it drops a segment only once every
    document in it is deleted (measured, tantivy 0.26: a document sharing a
    segment with a live one stayed readable in the segment's store after the
    delete, the commit and `garbage_collect_files`). An erasable collection
    must leave no trace (02 §2.9), so after an erase this reads every live
    document's stored fields, deletes everything, adds them back and
    commits: the old segments lose their last live document and go.

    O(the group's documents), which is why only an erasable collection's
    erase calls it — a deposit collection is small (an agent's memory, the
    files one person uploaded). Returns the documents kept."""
    if names_capable(collection):
        # the names are indexed, not stored: a rewrite from the stored fields
        # would drop every one of them, silently. No such collection erases
        # (wikidata keeps its records); one that did rebuilds from its records
        raise RuntimeError(f"{group}: a text index with names (fts.search_names) is rebuilt from "
                           f"its records, never rewritten from its stored fields")
    if collection is not None and not text_index.writes(collection):
        raise ReaderWrite(f"{collection.name} reads a shared text index: its writer rewrites it")
    idx = _for_write(group, collection)
    writer, lock = _writer((str(base_of(collection)), group), idx)
    algorithm = pystem_algorithm(group)
    with lock:
        idx.reload()
        searcher = idx.searcher()
        n = searcher.num_docs
        hits = (searcher.search(tantivy.Query.all_query(), limit=n).hits
                if n else [])
        docs = [searcher.doc(addr).to_dict() for _score, addr in hits]
        writer.delete_all_documents()
        for d in docs:
            body = d["body"][0]
            fields = dict(book_id=int(d["book_id"][0]), chunk_id=d["chunk_id"][0],
                          chapter=(d.get("chapter") or [""])[0],
                          lang=(d.get("lang") or ["und"])[0], body=body)
            for col in ("valid_from", "valid_to", "shown"):     # a versioned collection's columns
                if d.get(col):
                    fields[col] = int(d[col][0])
            fields.update(_indexed(algorithm, fields["chapter"], body))
            writer.add_document(tantivy.Document(**fields))
        writer.commit()
        writer.garbage_collect_files()
    return len(docs)


def book_chunks(group: str, book_id: int, collection=None) -> list[dict]:
    """Every stored chunk of one document — the reader's text source
    (STATUS 5j): a term query on the `book_id` fast field, no text query,
    no corpus file. Order is the caller's (chunk ids carry the seq)."""
    idx = get_index(group, collection)
    idx.reload()
    q = tantivy.Query.term_query(idx.schema, "book_id", int(book_id))
    searcher = idx.searcher()
    out = []
    for _score, addr in searcher.search(q, 100_000).hits:
        doc = searcher.doc(addr)
        out.append({
            "book_id": doc["book_id"][0],
            "chunk_id": doc["chunk_id"][0],
            "chapter": doc["chapter"][0] if doc["chapter"] else "",
            "lang": doc["lang"][0],
            "text": doc["body"][0],
        })
    return out


def chunks_by_id(collection, chunk_ids: list[str]) -> dict[str, str]:
    """{chunk id: stored text} of the chunks named, over every group — a term
    query on the raw `chunk_id` field per id, no text query and no corpus
    file: what a passage's neighbours cost (retrieval._attach_around; a
    record read and cut again measured 300 ms warm, 770 ms cold, on the
    live node, 2026-11-28). An id the index does not hold is absent."""
    return {c: row["text"] for c, row in chunk_rows_by_id(collection, chunk_ids).items()}


def chunk_rows_by_id(collection, chunk_ids: list[str]) -> dict[str, dict]:
    """`chunks_by_id` with each chunk's stored fields as a hit carries them:
    {chunk id: {book_id, chapter, lang, text}} — the figure leg's hits, a
    figure's placing chunk read in one lookup (retrieval._figure_leg)."""
    out: dict[str, dict] = {}
    want = [c for c in dict.fromkeys(chunk_ids) if c]
    if not want:
        return out
    for group in existing_groups(collection):
        idx = get_index(group, collection)
        idx.reload()
        q = tantivy.Query.boolean_query(
            [(tantivy.Occur.Should, tantivy.Query.term_query(idx.schema, "chunk_id", c)) for c in want])
        searcher = idx.searcher()
        for _score, addr in searcher.search(q, len(want)).hits:
            doc = searcher.doc(addr)
            out.setdefault(doc["chunk_id"][0], {
                "book_id": int(doc["book_id"][0]),
                "chapter": doc["chapter"][0] if doc["chapter"] else "",
                "lang": doc["lang"][0] if doc["lang"] else None,
                "text": doc["body"][0]})
        if len(out) == len(want):
            break
    return out


def chunk_counts(collection, book_ids: list[int]) -> dict[int, int]:
    """How many chunks the text index holds for each of `book_ids`, summed
    over every language group (a document's sections can land in several,
    `by_section_language`). One term-set query and tantivy's own `terms`
    aggregation over the `book_id` fast field per group, no stored document
    read: 1.1 µs a document in windows of 2,000, measured on 1.6M chunks
    (2026-10-25, `louise dev index-drift`). A document the index lacks is
    absent from the result. Keep a window under tantivy's bucket limit
    (65,000)."""
    out: dict[int, int] = {}
    if not book_ids:
        return out
    for group in existing_groups(collection):
        idx = get_index(group, collection)
        idx.reload()
        q = tantivy.Query.term_set_query(idx.schema, "book_id", list(book_ids))
        got = idx.searcher().aggregate(q, {"n": {"terms": {"field": "book_id", "size": len(book_ids) + 1}}})
        for b in got["n"]["buckets"]:
            k = int(b["key"])
            out[k] = out.get(k, 0) + int(b["doc_count"])
    return out


def stored_by_group(collection, book_ids: list[int]) -> dict[int, dict[str, list[tuple[str, str, str]]]]:
    """`stored_chunks`, kept apart by group: `{book: {group: [(chunk id,
    heading, text)…]}}` — what each group's index holds of each document
    (app/hold/derived_check.py: the group a document's rows sit in is not
    always the one its language names now)."""
    out: dict[int, dict[str, list[tuple[str, str, str]]]] = {}
    if not book_ids:
        return out
    for group in existing_groups(collection):
        idx = get_index(group, collection)
        idx.reload()
        q = tantivy.Query.term_set_query(idx.schema, "book_id", list(book_ids))
        searcher = idx.searcher()
        total = searcher.search(q, 1, count=True).count
        if not total:
            continue
        for _score, addr in searcher.search(q, total).hits:
            doc = searcher.doc(addr)
            out.setdefault(int(doc["book_id"][0]), {}).setdefault(group, []).append(
                (doc["chunk_id"][0], doc["chapter"][0] if doc["chapter"] else "", doc["body"][0]))
    for groups in out.values():
        for v in groups.values():
            v.sort()
    return out


def stored_chunks(collection, book_ids: list[int]) -> dict[int, list[tuple[str, str, str]]]:
    """Every stored chunk of each of `book_ids` as (chunk id, heading, text),
    over every group, sorted by chunk id — what the text index would give a
    reader, for comparing with a record's own cut. Reads stored documents,
    so it is the costly half of `dev index-drift` and runs on its sample."""
    out: dict[int, list[tuple[str, str, str]]] = {}
    if not book_ids:
        return out
    for group in existing_groups(collection):
        idx = get_index(group, collection)
        idx.reload()
        q = tantivy.Query.term_set_query(idx.schema, "book_id", list(book_ids))
        searcher = idx.searcher()
        total = searcher.search(q, 1, count=True).count
        if not total:
            continue
        for _score, addr in searcher.search(q, total).hits:
            doc = searcher.doc(addr)
            out.setdefault(int(doc["book_id"][0]), []).append(
                (doc["chunk_id"][0], doc["chapter"][0] if doc["chapter"] else "", doc["body"][0]))
    for v in out.values():
        v.sort()
    return out


_QUERY_STRIP = re.compile(r'[\^\[\]{}~/\\:!()"*]')

#: BM25F (Robertson, Zaragoza & Taylor, "Simple BM25 extension to multiple
#: weighted fields", CIKM 2004), the heading's field weight. BM25F weights
#: each field's term frequency and length, sums them, and saturates ONCE with
#: one document frequency; with integer weights that is exactly BM25 over the
#: heading written k times plus the body once — which is what this indexes
#: (tests/test_fts_chapter_boost.py checks tantivy's score against the paper's
#: formula). The weight is tuned on held-out labelled queries, as the BM25F
#: literature does (Pérez-Iglesias et al., arXiv 0911.5046): the campaign.
#: 0 is the pre-BM25F schema: `Should(body) + Should(chapter)`, two
#: separately saturated scores — the sum the paper shows breaks BM25, and why
#: "white whale obsession captain" put Moby-Dick's first chunk #291 below
#: every chunk headed "The White Whale Shoal." (München, 2026-10-23). No knob
#: re-weights that sum (operator, 2026-10-23: do not reinvent the wheel).
#: Not a runtime knob: it decides what an index holds, so a value other than
#: the one an index was built with refuses to open it; a change rebuilds the
#: text indexes under a new FTS_VERSION. THE STANDARD ALTERNATIVE in full:
#: non-integer weights and a per-field b (Zaragoza et al., TREC 2004) need
#: per-field term frequencies at scoring time — Lucene's CombinedFieldQuery,
#: Elasticsearch's `combined_fields`; tantivy 0.26 has neither, and adopting
#: one means a scorer upstream or another engine.
HEADING_IN_BODY = 0

#: a tie group at the cut is read whole up to this many hits beyond `limit`
#: (times `limit`): bounded, so a query whose thousands of chunks score the
#: same costs a bounded read
TIE_READ_FACTOR = 8


def tie_key(chunk_id: str) -> tuple:
    """Equal scores order by the record's uid bytes, then the chunk's place
    in its record — the earliest first — then the id itself. A chunk id is
    `<uid>:<seq>:<version>` (app/format/chunking.py); the string alone put
    `5097:133:` before `5097:1:` and `g:10:` before `g:1:` (München,
    2026-10-20)."""
    text = str(chunk_id)
    parts = text.rsplit(":", 2)
    try:
        return (parts[0].encode("utf-8"), int(parts[1]), text)
    except (IndexError, ValueError):
        return (text.encode("utf-8"), 0, text)

class TextLegError(RuntimeError):
    """A text index that could not be searched (it does not open, its lock
    cannot be taken, a segment does not read): the leg's failure, said, never
    an empty list that reads as "no match" (the operator, 2026-11-23: "A")."""


#: (index path, error kind) already logged by this process: a broken index
#: says so once, not on every question
_logged_failures: set[tuple[str, str]] = set()


def _say_failure(group: str, collection, e: Exception) -> str:
    name = getattr(collection, "name", None) or "?"
    why = f"the text index {group} could not be searched: {type(e).__name__}: {e}"[:300]
    key = (f"{name}/{group}", type(e).__name__)
    if key not in _logged_failures:
        _logged_failures.add(key)
        import sys
        import time
        print(f"{time.strftime('%H:%M:%S')} [{name} warn:text] {why}", file=sys.stderr, flush=True)
    return why


def _elided(idx, clean: str, algorithm: str | None) -> tuple[str, list[str]]:
    """An elided word typed without its apostrophe ("darco" for "d'Arco",
    app/format/elision.py; the operator, 2026-12-17): each query word this index
    holds no document for is read as its elided phrase where one matches.
    Returns the query text with those phrases added (an unstemmed index) or
    the text and the phrases, stemmed, apart (a PyStemmer index, whose query
    is stemmed word by word and would lose the quotes)."""
    from ..format import elision
    fields = ["body_stem"] if algorithm else (["body_idx"] if HEADING_IN_BODY else ["body", "chapter"])
    searcher = idx.searcher()

    def form(text: str) -> str:
        if not algorithm:
            return text
        inner = text.strip('"')
        stem = stemming.stem_text(algorithm, inner)
        return f'"{stem}"' if text.startswith('"') else stem

    def matches(text: str) -> bool:
        q = form(text)
        if not q.strip('" '):
            return False
        return bool(searcher.search(idx.parse_query_lenient(q, fields)[0], 1).hits)
    found = elision.recover(re.findall(r"\w+", clean), matches)
    phrases = [p for ps in found.values() for p in ps]
    if not phrases:
        return clean, []
    if algorithm:
        return clean, [form(p) for p in phrases]
    return " ".join([clean] + phrases), []


def search(group: str, query: str, limit: int = 20, collection=None,
           book_ids: list[int] | None = None, langs: list[str] | None = None,
           validity: dict | None = None, raise_errors: bool = False) -> list[dict]:
    """book_ids, when given, is a hard prefilter (Tantivy term-set query
    ANDed with the text query) — the facet filters' restriction (05 §5.2:
    "a filter restricts; nothing boosts"), and the one a resolved
    identifier's would be.
    `langs` is the same kind of prefilter on the stored `lang`, for the
    mixed groups (cjk, other) when a query is restricted to languages.

    AN INDEX THAT CANNOT BE SEARCHED IS SAID (2026-11-23): with
    `raise_errors` the failure is a `TextLegError` the search names in its
    `legs_withheld` (leg "text"); without it the leg answers [] as before,
    for the callers that only look a record up. Either way it is logged once,
    with the collection. Until then it was an empty list: a copy mounted
    read-only, whose lock tantivy takes to read, answered nothing to every
    question, and a measurement read it as a fast search (München)."""
    try:
        idx = get_index(group, collection)
        idx.reload()
        clean = _QUERY_STRIP.sub(" ", query).strip()
        if not clean:
            return []
        algorithm = pystem_algorithm(group)
        clean, phrases = _elided(idx, clean, algorithm)
        if algorithm:
            # the query must pass through the SAME stemmer the documents
            # did, or a stemmed index answers nothing at all
            stemmed = " ".join([stemming.stem_text(algorithm, clean)] + phrases).strip()
            if not stemmed:
                return []
            q = idx.parse_query_lenient(stemmed, ["body_stem"])[0]
            if not HEADING_IN_BODY:
                # chapter titles are stored unstemmed, so they keep the raw
                # query — dropping them would quietly lose a matching signal
                chapter_q = idx.parse_query_lenient(clean, ["chapter"])[0]
                q = tantivy.Query.boolean_query(
                    [(tantivy.Occur.Should, q), (tantivy.Occur.Should, chapter_q)])
        elif HEADING_IN_BODY:
            # BM25F: the weighted heading is in body_idx already
            q = idx.parse_query_lenient(clean, ["body_idx"])[0]
        else:
            q = idx.parse_query_lenient(clean, ["body", "chapter"])[0]
        if book_ids:
            id_filter = tantivy.Query.term_set_query(idx.schema, "book_id", book_ids)
            q = tantivy.Query.boolean_query([(tantivy.Occur.Must, q), (tantivy.Occur.Must, id_filter)])
        if langs:
            lang_filter = tantivy.Query.term_set_query(idx.schema, "lang", list(langs))
            q = tantivy.Query.boolean_query([(tantivy.Occur.Must, q), (tantivy.Occur.Must, lang_filter)])
        if validity:
            # one version per Work, by key (app/engines/validity.py): a range on the
            # id's validity prefix and on the derived end, both fast fields
            from app.engines import validity as validity_mod
            for f in validity_mod.fts_filters(idx.schema, validity):
                q = tantivy.Query.boolean_query([(tantivy.Occur.Must, q), (tantivy.Occur.Must, f)])
        searcher = idx.searcher()
        # 05 §5.1 (amended 2026-10-20): a leg's list is the same list on
        # every peer with the same members. Tantivy returns the top `limit`
        # in its own order among EQUAL scores, which depends on how the
        # index was built: a tie group straddling the cut was cut
        # arbitrarily (München). One hit past the cut says whether the group
        # straddles it; if so it is read whole (bounded), then sorted, then
        # cut.
        n = limit + 1
        cap = max(limit + 1, limit * TIE_READ_FACTOR)
        while True:
            hits = searcher.search(q, n).hits
            if len(hits) < n or n >= cap or hits[-1][0] < hits[limit - 1][0]:
                break
            n = min(n * 2, cap)
        out = []
        for score, addr in hits:
            doc = searcher.doc(addr)
            out.append({
                "score": float(score),
                "book_id": doc["book_id"][0],
                "chunk_id": doc["chunk_id"][0],
                "chapter": doc["chapter"][0] if doc["chapter"] else "",
                "lang": doc["lang"][0],
                "text": doc["body"][0],
                "source": f"fts:{group}",
            })
        # Tantivy doesn't guarantee stable tie-breaking for exactly-equal
        # BM25 scores across separately-built indexes (observed directly:
        # identical scores, swapped order between runs) — re-sort with a
        # deterministic secondary key so results are reproducible, then cut.
        out.sort(key=lambda h: (-h["score"], tie_key(h["chunk_id"])))
        return out[:limit]
    except Exception as e:   # noqa: BLE001 — the leg's failure, said (above), never the search's
        why = _say_failure(group, collection, e)
        if raise_errors:
            raise TextLegError(why) from e
        return []


def search_records(group: str, query: str, depth: int, collection=None,
                   langs: list[str] | None = None, **restrict) -> list[dict]:
    """`search`, deep enough to hold the list's top `depth` RECORDS (05 §5.1,
    amended 2026-10-10; app/format/leg_depth.py): it starts at `depth` chunks and
    doubles while a book's many chunks crowd the list, bounded."""
    from ..format import leg_depth
    return leg_depth.to_records(
        lambda n: search(group, query, limit=n, collection=collection, langs=langs, **restrict),
        depth)
