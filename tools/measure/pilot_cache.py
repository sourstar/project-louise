"""THE PILOT'S SEARCH CACHE (the operator, 2026-12-02, "9. Do it but monitor
the effort", piece a): a search's answer kept under the key of everything it
depends on — the query (its surface, its description), the kind of search
(an item, a property), the searched collection's VERSION (each vector
part's Lance table version and its names index state) and its ENCODER (the
query model and instruction) — so the same item met again, in the next
chunk, the next book or the next run, costs a read, never an encoder call
and two index searches. A write to the collection meanwhile (a new Lance
version, a names index commit) changes the version: every entry misses, and
nothing stale is read.

It is a measurement tool's derived, re-creatable data (invariant 6): under
the fast cache (`app/store/derived.py`, kind `pilot-search`, keyed on the
collection's vector directory) when the node names one, else beside the
run (`<out>/search-cache.sqlite`), or where `--cache` puts it. It is
never held as information, published or shared.

What it saves is counted as it goes: hits and misses, and the seconds the
hits' first answers took (`saved_s`), with the file's size — the operator's
"calls saved, seconds saved, disk used".

The standard, written down: an HTTP cache (RFC 9111) keyed on the request
with the collection's version as its validator would be the same thing
behind the search service; SQLite is used because the pilot calls the
search in process and one file is all a run needs.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: bumped when what a search returns changes shape (every entry misses)
CACHE_VERSION = 2          # 2: a by-name candidate carries `name_words` (the lookup's whole name)
KIND = "pilot-search"
FILE = "search-cache.sqlite"


class SearchCache:
    """One SQLite file, `get_or(kind, query, description, compute)`: the
    stored answer, or `compute()`'s, stored with the seconds it took."""

    def __init__(self, path: Path, version: str):
        self.path, self.version = Path(path), version
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("CREATE TABLE IF NOT EXISTS search (key TEXT PRIMARY KEY, kind TEXT, answer TEXT, "
                          "seconds REAL, at REAL)")
        self._lock = threading.Lock()
        self.hits = self.misses = 0
        self.saved_s = 0.0

    def key(self, kind: str, query: str, description: str | None) -> str:
        return hashlib.sha256(json.dumps([CACHE_VERSION, self.version, kind, query, description],
                                         ensure_ascii=False).encode("utf-8")).hexdigest()

    def get_or(self, kind: str, query: str, description: str | None, compute: Callable[[], Any]) -> Any:
        k = self.key(kind, query, description)
        with self._lock:
            row = self._con.execute("SELECT answer, seconds FROM search WHERE key=?", (k,)).fetchone()
            if row is not None:
                self.hits += 1
                self.saved_s += float(row[1] or 0.0)
                return json.loads(row[0])
        t0 = time.monotonic()
        got = compute()                  # outside the lock: searches run in threads
        took = time.monotonic() - t0
        with self._lock:
            self.misses += 1
            self._con.execute("INSERT OR REPLACE INTO search VALUES (?,?,?,?,?)",
                              (k, kind, json.dumps(got, ensure_ascii=False), took, time.time()))
        return got

    def stats(self) -> dict:
        size = sum(p.stat().st_size for p in self.path.parent.glob(self.path.name + "*") if p.is_file())
        return {"hits": self.hits, "misses": self.misses, "saved_s": round(self.saved_s, 1), "bytes": size,
                "path": str(self.path)}

    def close(self) -> None:
        self._con.close()


def items(cache: SearchCache, search: Callable[..., list[dict]]) -> Callable[..., list[dict]]:
    """An item search, `search(surface, description=None)`, through the cache."""
    def cached(surface: str, description: str | None = None) -> list[dict]:
        return cache.get_or("item", surface, description, lambda: search(surface, description))
    return cached


class Properties:
    """B's property search through the cache; its core read as before."""

    def __init__(self, cache: SearchCache, find_props):
        self._cache, self._find = cache, find_props

    def __call__(self, phrase: str) -> list[dict]:
        return self._cache.get_or("property", phrase, None, lambda: self._find(phrase))

    def core(self) -> list[dict]:
        return list(getattr(self._find, "core", lambda: [])())


def version_of(collection) -> str:
    """The searched collection's version: each vector part's Lance table
    version, its names index state (each tantivy commit's meta.json, by
    size and time), and its query encoder."""
    from app.engines import collections as collections_mod, embeddings
    from app.store import vector_parts
    parts = vector_parts.views(collection) if vector_parts.is_split(collection) else [collection]
    lance = []
    for part in parts:
        db = embeddings._conn(part)
        lance.append(db.open_table(embeddings.TABLE).version if embeddings.TABLE in db.table_names() else None)
    fts_dir = Path(collection.fts_dir)
    names = sorted((str(p.relative_to(fts_dir)), p.stat().st_mtime_ns, p.stat().st_size)
                   for p in fts_dir.rglob("meta.json")) if fts_dir.is_dir() else []
    recipe = collections_mod.recipe_for(collection)
    return json.dumps({"lance": lance, "names": names,
                       "encoder": [recipe.query_model or recipe.model, recipe.query_instruction]})


def place(collection, out: Path, given: Path | None = None) -> Path:
    """Where the cache file lives: `given`, else the fast cache, else beside the run."""
    if given is not None:
        return Path(given)
    from app.store import derived
    at = derived.place(KIND, Path(collection.lance_dir))
    return (at / FILE) if at is not None else Path(out) / FILE
