"""ONE PARSE: a stage reads the document's FRESH RECORD instead of parsing
its origin (operator, 2026-10-31: "a general rule for any collection that
can benefit from it … one 'backend' for all the collections";
docs/notes/one-parse.md).

The records are the parsed form, built once by `hold records build`. A
record is FRESH for a manifest row when the current snapshot holds its uid,
its `origin_hash` is the row's `txt_hash` (the same origin bytes) and the
plugin's PARSER_VERSION is the Codex's parser version (the same parser):
its sections are then what a parse would give, and the chunks cut from
them by `layers.chunks_for_document` are the same (invariants 1 and 3).

Anything else parses as before: no records, a row newer than the
snapshot, a different parser, a collection whose check found a mismatch.

KEPT HONEST: one row in SAMPLE_EVERY (by uid, so every process samples the
same rows) is parsed anyway and compared section by section. A mismatch
writes MARK under the collection's state directory and every process stops
using records for that collection until a person removes it; the parse is
what the stage gets meanwhile (`sections` returns None).

Per process, cached: the context (CONTEXT_TTL_S), and each part's index
and frames through THE records reader's own caches (`pack.records.
cached_index` / `read_record`, byte-budgeted in `backend.GroupCache`; the
collection backend's S2, docs/notes/collection-backend.md) — the rows a
child gets are contiguous (`parallel._partition`), so neighbouring rows
share a frame.
"""
from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

#: one row in this many (by uid) is parsed anyway and compared
SAMPLE_EVERY = 1000
MARK = "record-source-mismatch.json"

_lock = threading.Lock()
_stats = {"record": 0, "parsed": 0, "sampled": 0, "mismatch": 0, "sampled_by_a_sister": 0}

#: SAMPLED RECORDS ALREADY FOUND EQUAL TO THEIR PARSE, per process (W5,
#: docs/notes/sisters-share-the-work.md): sisters hold one record — the same
#: uid, origin bytes (`origin_hash`), content (`content_hash`) and parser —
#: and read one origin (`recreate.share_origin`), so its sampled parse gives
#: one answer; the second sister takes the first's instead of parsing again.
#: The key is CONTENT identity, never a path or a stat: `origin_hash` is the
#: hash of the origin bytes the parse reads, `content_hash` of the record's
#: title and sections (09 §9.5). Only a MATCH is kept: a mismatch stops its
#: own collection, and a sister finds hers by her own parse. Bounded, oldest out.
_verified: "OrderedDict[tuple, None]" = OrderedDict()
_VERIFIED_MAX = 65_536


def _verdict_key(collection, rec: dict) -> tuple | None:
    """What decides the sampled parse's answer for this record: None where
    the record or the Codex does not say all of it (then it is parsed)."""
    codex = getattr(collection, "codex", None)
    parser = getattr(codex, "parser", None)
    got = (getattr(parser, "id", None), getattr(parser, "version", None),
           getattr(codex, "cleaning_version", None), getattr(codex, "plugin", None),
           rec.get("uid"), rec.get("origin_hash"), rec.get("content_hash"))
    return None if any(v is None for v in got) else got


def _already_verified(collection, rec: dict) -> bool:
    key = _verdict_key(collection, rec)
    if key is None:
        return False
    with _lock:
        if key in _verified:
            _verified.move_to_end(key)
            _stats["sampled_by_a_sister"] += 1
            return True
    return False


def _remember_match(collection, rec: dict) -> None:
    key = _verdict_key(collection, rec)
    if key is None:
        return
    with _lock:
        _verified[key] = None
        while len(_verified) > _VERIFIED_MAX:
            _verified.popitem(last=False)


def stats() -> dict:
    with _lock:
        return dict(_stats)


def _count(key: str) -> None:
    with _lock:
        _stats[key] += 1


def _mark_path(collection) -> Path:
    return Path(collection.manifest_path).parent / MARK


def stopped(collection) -> bool:
    """A mismatch was found for this collection: records are not used."""
    try:
        return _mark_path(collection).exists()
    except (OSError, TypeError, AttributeError):
        return True


#: how long a process keeps a collection's context before looking again
#: (a new snapshot, a mark): the lookup is a directory listing, not per row
CONTEXT_TTL_S = 60.0
_contexts: dict[str, tuple[float, Any]] = {}


def _context(collection) -> tuple[Path, Any, Any] | None:
    """(the SHARD tree, the current snapshot, the Codex) — or None when the
    collection has no records this process can use. Cached CONTEXT_TTL_S."""
    import time
    key = str(getattr(collection, "manifest_path", ""))
    now = time.monotonic()
    with _lock:
        got = _contexts.get(key)
    if got is not None and now - got[0] < CONTEXT_TTL_S:
        return got[1]
    ctx = _context_now(collection)
    with _lock:
        _contexts[key] = (now, ctx)
    return ctx


def _context_now(collection) -> tuple[Path, Any, Any] | None:
    codex = getattr(collection, "codex", None)
    if codex is None or getattr(collection, "source", "origin") != "origin":
        return None
    try:
        plugin = collection.plugin_instance()
    except Exception:   # noqa: BLE001 — no plugin, no comparison: parse
        return None
    if int(getattr(plugin, "PARSER_VERSION", -1)) != int(getattr(codex.parser, "version", -2)):
        return None
    from ..engines import collections as collections_mod
    from . import collection as col
    from ..share import possession
    root = collections_mod.louise_root() / "collections"
    snap = possession.current_snapshot(root, collection.name)
    if snap is None:
        return None
    return col.shard_dir_of(root, collection.name), snap, codex


def record_for(collection, row) -> dict | None:
    """The row's FRESH record, or None."""
    return lookup(collection, row)[0]


def lookup(collection, row) -> tuple[dict | None, str]:
    """(the row's fresh record or None, why): "fresh", "stopped" (a mark),
    "no-records" (no Codex, another parser, a fetched copy, no snapshot),
    "no-origin-hash", "not-in-snapshot", "origin-differs"."""
    if stopped(collection):
        return None, "stopped"
    ctx = _context(collection)
    if ctx is None:
        return None, "no-records"
    tree, snap, codex = ctx
    uid = row["uid"]
    want = row["txt_hash"] if "txt_hash" in row.keys() else None
    from ..pack import records as pack_records
    order = (getattr(codex, "slicing", None) or {}).get("order", "bytes")
    # narrowest range first: the true part before the straddling ones
    # (Snapshot.lookup_order — 166 index reads a wikipedia lookup before)
    for shard in snap.lookup_order(str(row["native_id"]), order):
        path = Path(tree) / shard.path
        try:
            rec = pack_records.read_record(path, uid)
        except KeyError:
            continue                         # not in this slice's part
        except (OSError, ValueError, IndexError):
            continue
        if rec.get("uid") != uid:
            continue
        if want:
            if rec.get("origin_hash") != want:
                return None, "origin-differs"   # not the same origin bytes: parse
            return rec, "fresh"
        # NO txt_hash (a re-discovered row, 2026-10-31: all 30.9 M of
        # wikipedia's dump layer): the same unit when the record's `origin`
        # locates exactly the row's own — a dated dump's byte range, the
        # same bytes, so the same hash. The sampled byte check stands behind it
        loc = _locator(collection, row)
        if loc is not None and rec.get("origin") == loc and _same_run(collection, row, snap):
            return rec, "fresh"
        return None, "no-origin-hash"
    return None, "not-in-snapshot"


def _locator(collection, row) -> str | None:
    """09 §9.5's `origin` for the row's own locator, as the records build
    writes it (`plugin_io.origin_locator`), or None."""
    from ..engines import plugin_io
    try:
        return plugin_io.record_origin(collection.plugin_instance(), str(row["path"]),
                                       collection.corpus_dir, row["native_id"])
    except Exception:   # noqa: BLE001 — no locator, no proof: parse
        return None


def _same_run(collection, row, snap) -> bool:
    """An origin that names its unit by the origin's own key (wikipedia's
    page, parser 6; 09 §9.5 amended 2026-11-17) says the same PAGE in every
    run, not the same bytes: equal origins are the row's own unit only where
    the row reads the run the record was built from (09 §9.4 `origin_run`,
    else the Codex's). A plugin that does not say which run a locator reads
    (`run_of_locator`) names its bytes, and equal origins suffice, as before."""
    try:
        run_of = getattr(collection.plugin_instance(), "run_of_locator", None)
    except Exception:   # noqa: BLE001 — no plugin to say a run: the origins' equality, as before
        return True
    if run_of is None:
        return True
    here = run_of(str(row["path"]))
    if here is None:
        return True                  # no dated piece: an archive's rows, pinned by revision
    from . import origin_run
    return here == origin_run.run_of(getattr(collection, "codex", None), snap)


def _sampled(uid: str) -> bool:
    return int(hashlib.blake2b(uid.encode(), digest_size=8).hexdigest(), 16) % SAMPLE_EVERY == 0


def sections(collection, row, parse) -> list[tuple]:
    """The row's sections: from its fresh record where there is one, else
    `parse()` (the plugin's, as before). A sampled row is parsed as well and
    compared; a mismatch stops the shortcut for the collection."""
    return sections_and_source(collection, row, lambda: (parse(), None))[0]


def sections_and_source(collection, row, parse) -> tuple[list[tuple], str | None]:
    """`sections`, with the record's 09 §9.5 `content_hash` beside them — the
    `source_hash` the embed stage writes with the vectors cut from them
    (app/engines/embeddings.py, amended 2026-11-07, operator: A). `parse()` returns
    `(sections, content_hash or None)`. The fresh record's own hash where
    the record is used: its sections ARE that record's; the parse's
    otherwise, None where the parse cannot give one."""
    rec = record_for(collection, row)
    if rec is None:
        _count("parsed")
        return parse()
    got = [tuple(s) for s in rec.get("sections") or []]
    if _sampled(row["uid"]) and not _already_verified(collection, rec):
        _count("sampled")
        parsed, source = parse()
        parsed = [tuple(s) for s in parsed]
        if parsed != got:
            _count("mismatch")
            _stop(collection, row["uid"], got, parsed)
            return parsed, source
        _remember_match(collection, rec)
    _count("record")
    return got, rec.get("content_hash")


def title_sections_and_source(collection, row, plugin, *, pair: bool
                              ) -> tuple[str | None, list[tuple], str | None]:
    """`sections_and_source` with the record's TITLE beside them: what a
    chunker cuts is `[title, sections]` (invariant 3), and a `legal_article`
    layer writes the title into its chunks (app/format/chunking_legal.py). The
    fresh record's title where the record is used, the parse's otherwise;
    None from a plugin that reads its chapters without a document
    (gutenberg), whose chunkers take no title."""
    from ..format import layers
    from ..engines import plugin_io
    if not layers.wants_title(collection, row):
        # every collection whose layer writes no title: exactly as before
        sections, source = sections_and_source(
            collection, row, lambda: parsed_with_source(plugin, row, pair=pair))
        return None, sections, source

    def parse() -> tuple[str | None, list[tuple], str | None]:
        if hasattr(plugin, "read_chapters"):
            return None, plugin_io.sections(plugin, row), None
        doc = plugin_io.canonical_doc(plugin, row)
        source = None
        if pair:
            from . import records as hold_records
            source = hold_records.content_hash(
                doc.title or "", [[name or "", body or ""] for name, body in doc.sections])
        return doc.title, doc.sections, source

    rec = record_for(collection, row)
    if rec is None:
        _count("parsed")
        return parse()
    got = [tuple(s) for s in rec.get("sections") or []]
    if _sampled(row["uid"]) and not _already_verified(collection, rec):
        _count("sampled")
        title, parsed, source = parse()
        parsed = [tuple(s) for s in parsed]
        if parsed != got:
            _count("mismatch")
            _stop(collection, row["uid"], got, parsed)
            return title, parsed, source
        _remember_match(collection, rec)
    _count("record")
    return rec.get("title"), got, rec.get("content_hash")


def parsed_with_source(plugin, row, *, pair: bool) -> tuple[list[tuple], str | None]:
    """The plugin's parse as `(sections, content_hash)`. For a collection
    whose layer feeds the encoder PAIRS — the one kind whose stored vector
    is kept by its record (embeddings `_kept`) — the canonical document's
    title and sections, hashed as the records build hashes them (09 §9.5),
    one parse for both. Any other parse is exactly what it was
    (`plugin_io.sections`), with no hash: its vectors are kept by their text,
    and a plugin that reads its chapters without a document (gutenberg)
    gives no title to hash."""
    from ..engines import plugin_io
    if not pair or hasattr(plugin, "read_chapters"):
        return plugin_io.sections(plugin, row), None
    from . import records as hold_records
    doc = plugin_io.canonical_doc(plugin, row)
    return doc.sections, hold_records.content_hash(
        doc.title or "", [[name or "", body or ""] for name, body in doc.sections])


def _stop(collection, uid: str, from_record, from_parse) -> None:
    """Write the mark (first writer wins) and log: a stale record or a
    parser changed without its version — a defect to fix before records
    are trusted again."""
    path = _mark_path(collection)
    body = {"uid": uid, "record_sections": len(from_record), "parsed_sections": len(from_parse),
            "first_difference": next((i for i, (a, b) in enumerate(zip(from_record, from_parse))
                                      if a != b), min(len(from_record), len(from_parse))),
            "why": "a sampled record's sections differ from the parse: records are not used "
                   "for this collection until a person has looked and removed this file "
                   "(docs/notes/one-parse.md)"}
    try:
        with open(path, "x", encoding="utf-8") as f:
            json.dump(body, f, indent=1)
    except FileExistsError:
        pass
    except OSError:
        pass
    import sys
    print(f"[record-source] {getattr(collection, 'name', '?')}: {uid}: the record's sections differ "
          f"from the parse; records stop for this collection ({path})", file=sys.stderr, flush=True)
