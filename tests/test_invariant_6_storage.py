"""Invariant 6 (storage), mechanically.

- NOTHING VACUUMs A MANIFEST. Implicit rowids are load-bearing (the
  catalog index, app/store/catalog.py, is keyed on `documents.rowid`) and VACUUM
  may renumber them. No SQL string in app/, tools/ or deploy/ says VACUUM
  (`auto_vacuum` / `incremental_vacuum` move pages, not rowids, and are
  not matched).
- MANIFESTS OPEN IN WAL. A function that opens a manifest for writing
  sets `journal_mode=WAL` itself (`db.wal`), because the mode is the
  file's and the first opener of a fresh file decides it: a rollback-
  journal manifest blocks every reader while anyone writes. Read-only
  opens (`mode=ro`) are exempt — they cannot create the file.
- LOUISE_BUILD_DIR (the build area, operator 2026-11-07) is resolved by
  app/store/vector_place.py alone, and holds vector tables only: with it set, a
  node's manifests, indexes, corpora and state land outside it, and an
  existing collection's table stays where it is until it is moved.
- THE ARCHIVE AND THE AUTHORITATIVE STATE ARE NEVER UNDER LOUISE_CACHE_DIR.
  `config.CACHE_DIR` is read by app/store/derived.py alone (app/engines/parallel.py
  hands the knob to its children, app/store/config.py defines it); everything
  else reaches the fast drive through `derived.place`, which only
  plugins' derived packs call. And by behaviour: with a cache dir set, a
  node's collection paths and its manifest land outside it.
"""
import ast
import io
import re
import sqlite3
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"

_VACUUM = re.compile(r"\bVACUUM\b", re.IGNORECASE)


def vacuum_strings(source: str) -> list[str]:
    """Every string literal of the code that says VACUUM — strings only, so
    a comment explaining why nothing vacuums is not one."""
    return [tok.string for tok in tokenize.generate_tokens(io.StringIO(source).readline)
            if tok.type == tokenize.STRING and _VACUUM.search(tok.string)
            and not tok.string.lstrip("rbuRBU").startswith(('"""', "'''"))]


def test_nothing_vacuums_a_manifest():
    files = [*APP.rglob("*.py"), *(ROOT / "tools").rglob("*.py"),
             *(ROOT / "deploy").rglob("*.py"), *(ROOT / "deploy").rglob("*.sh"),
             *(ROOT / "tools").rglob("*.sh")]
    offenders = []
    for p in files:
        src = p.read_text(encoding="utf-8", errors="replace")
        if p.suffix == ".sh":
            hits = [line for line in src.splitlines()
                    if _VACUUM.search(line) and not line.lstrip().startswith("#")]
        else:
            hits = vacuum_strings(src)
        if hits:
            offenders.append(f"{p.relative_to(ROOT).as_posix()}: {hits}")
    assert offenders == [], (
        "invariant 6: nothing VACUUMs a manifest — VACUUM may renumber implicit rowids, "
        f"and the catalog index is keyed on documents.rowid: {offenders}")


def test_the_vacuum_guard_sees_sql_and_not_prose():
    assert vacuum_strings('con.execute("VACUUM")\n') == ['"VACUUM"']
    assert vacuum_strings("con.execute('vacuum into ?', (p,))\n") == ["'vacuum into ?'"]
    assert vacuum_strings("# nothing VACUUMs a manifest\nx = 1\n") == []
    assert vacuum_strings('def f():\n    """Nothing will VACUUM here."""\n') == []
    assert vacuum_strings('con.execute("PRAGMA auto_vacuum=NONE")\n') == []


# ---------------- manifests open in WAL ----------------

def _is_sqlite_connect(call: ast.Call) -> bool:
    f = call.func
    return isinstance(f, ast.Attribute) and f.attr == "connect" \
        and isinstance(f.value, ast.Name) and f.value.id == "sqlite3"


def _read_only(call: ast.Call) -> bool:
    return any("mode=ro" in ast.unparse(a) for a in [*call.args, *(k.value for k in call.keywords)])


class _Opens(ast.NodeVisitor):
    """For each function: does it open a manifest for writing, and does it
    set WAL. Nested functions are judged on their own."""

    def __init__(self, source: str):
        self.source = source
        self.found: list[tuple[str, int, bool]] = []    # (function, line, sets WAL)

    def _visit_fn(self, node):
        body_src = ast.get_source_segment(self.source, node) or ""
        writes = []
        for sub in self._own_nodes(node):
            if isinstance(sub, ast.Call) and _is_sqlite_connect(sub) and not _read_only(sub):
                writes.append(sub.lineno)
        if writes and "manifest" in body_src:
            sets_wal = bool(re.search(r"\bwal\(|journal_mode\s*=\s*WAL", body_src, re.IGNORECASE))
            self.found.extend((node.name, line, sets_wal) for line in writes)
        self.generic_visit(node)

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_fn

    @staticmethod
    def _own_nodes(fn):
        stack = list(ast.iter_child_nodes(fn))
        while stack:
            n = stack.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            yield n
            stack.extend(ast.iter_child_nodes(n))


def manifest_opens(source: str) -> list[tuple[str, int, bool]]:
    v = _Opens(source)
    v.visit(ast.parse(source))
    return v.found


def test_every_write_open_of_a_manifest_sets_wal():
    seen, offenders = [], []
    for p in sorted(APP.rglob("*.py")):
        for fn, line, sets_wal in manifest_opens(p.read_text(encoding="utf-8")):
            where = f"{p.relative_to(ROOT).as_posix()}:{line} ({fn})"
            seen.append(where)
            if not sets_wal:
                offenders.append(where)
    assert any("app/store/db.py" in s and "(connect)" in s for s in seen), \
        f"db.connect was not seen opening a manifest — the guard is wrong: {seen}"
    assert offenders == [], (
        "invariant 6: these open a manifest for writing without setting WAL (db.wal(con)); "
        f"the first opener of a fresh file decides its journal mode: {offenders}")


def test_the_wal_guard_tells_the_cases_apart():
    ok = "def f(manifest):\n    con = sqlite3.connect(manifest)\n    db.wal(con)\n"
    bad = "def f(manifest):\n    con = sqlite3.connect(manifest)\n"
    ro = "def f(manifest):\n    con = sqlite3.connect(f'file:{manifest}?mode=ro', uri=True)\n"
    other = "def f(p):\n    con = sqlite3.connect(p / 'labels.sqlite')\n"
    assert manifest_opens(ok) == [("f", 2, True)]
    assert manifest_opens(bad) == [("f", 2, False)]
    assert manifest_opens(ro) == [] and manifest_opens(other) == []


def test_a_manifest_opened_by_the_node_is_in_wal(isolated_config):
    from app.engines import collections as collections_mod
    from app.store import db
    con = db.connect(collections_mod.default_collection())
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_the_coverage_map_s_opener_makes_a_fresh_manifest_in_wal(tmp_path):
    """share/coverage.manifest() may be the FIRST to open a collection's
    manifest (the web reads the map before the worker's first beat)."""
    from app.share import coverage
    con = coverage.manifest(tmp_path, "fresh")
    con.close()
    p = tmp_path / "fresh" / "state" / "manifest.sqlite"
    with sqlite3.connect(p) as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


# ---------------- LOUISE_CACHE_DIR holds derived data only ----------------

_CACHE_READERS = {
    "app/store/config.py": "defines it (identity tier, 07 §7.8)",
    "app/store/derived.py": "the one place that resolves it: `derived.place(kind, origin)`",
    "app/engines/parallel.py": "hands the knob to the parse pool's children unchanged",
}


def _names(path: Path) -> set[str]:
    src = path.read_text(encoding="utf-8")
    return {tok.string for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type == tokenize.NAME}


@pytest.mark.parametrize("name", ["CACHE_DIR", "FILES_CACHE_DIR"])
def test_only_derived_resolves_the_cache_dir(name):
    """Both caches (operator, 2026-11-14: "You need 2 caches"): the fast one,
    LOUISE_CACHE_DIR, and the files one, LOUISE_FILES_CACHE_DIR."""
    readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py") if name in _names(p)}
    env_readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
                   if re.search(rf"""getenv\(\s*["']LOUISE_{name}""", p.read_text(encoding="utf-8"))}
    assert env_readers == {"app/store/config.py"}, f"LOUISE_{name} read from the env by {env_readers}"
    assert readers - set(_CACHE_READERS) == set(), (
        f"invariant 6: only app/store/derived.py resolves LOUISE_{name} (config.{name}); "
        f"these read it too: {sorted(readers - set(_CACHE_READERS))}")
    assert "app/store/derived.py" in readers, "the guard is wrong: derived.py was not seen"


#: Who puts something on the fast drive, and what: each is DERIVED,
#: re-creatable from what the node holds elsewhere, never exchanged.
_DERIVED_WRITERS = {
    "app/plugins/pubmed/pack.py": "the per-container pack, rebuilt from the gz XML",
    "app/plugins/wikipedia/page_props.py": "the page-props pack, rebuilt from the dump's SQL",
    "app/plugins/wikipedia/stream_index.py": "a run's page id → stream table, rebuilt from the multistream index",
    "app/plugins/wikisource/index.py": "a run's works index (every page by namespace and title, its stream), "
                                       "rebuilt from the dump in one pass",
    "app/plugins/wikisource/tables.py": "a run's categorylinks, linktarget and page_props packs (a page's rows, "
                                        "a category's title), rebuilt from the run's SQL dumps",
    "app/plugins/wikidata/pack.py": "the pack and label table, rebuilt from the dump",
    "app/plugins/legi/pack.py": "the per-tarball pack and the scan's facts, rebuilt from the tarballs",
    "app/ask/part_cache.py": "per-part search facts, rebuilt from the part on a miss",
    "app/ask/preview.py": "a PNG preview of a plate the page cannot show (a TIFF), rendered again from the "
                          "plate held on a miss",
    "app/ask/unpublished.py": "a plate of a record newer than the snapshot, in a container written from "
                              "the origin unit on a miss, never published",
    "app/ask/speech.py": "synthesized sentences, made again by the speech model on a miss",
    "app/ask/fillers.py": "the phrases that cover the wait, per voice and language, made again by the speech model "
                      "when a pool is short",
    "app/hold/claim_index.py": "a large annotations snapshot's claim index, rebuilt from its held parts",
    "app/hold/place_index.py": "where a collection's records are, rebuilt from its held parts",
    "app/hold/snapshot.py": "a later snapshot's delta in buckets (scratch), cleared at the delta's start and end",
    "app/acquire/work_trees.py": "eurlex's whole tree per work, fetched again from Cellar on a miss",
    "app/plugins/eurlex/source.py": "eurlex's unit days by the units' physical identity and the deriving "
                                    "code, derived again from the corpus on a miss",
    "app/acquire/cellar_listing.py": "Cellar's listing windows kept between passes, paged again on a miss",
    "app/acquire/neuris_snapshot.py": "NeuRIS's daily snapshot, a transport downloaded again from the API's link",
    "app/engines/bz2_blocks.py": "a one-stream bz2 file's block index, rebuilt from the file (records-vs-origin's blocks)",
    "app/pack/plate_cache.py": "a records build's plates, kept by the parse for its shards' containers, read "
                               "again from the origin on a miss and removed by the build",
    "app/engines/scan_share.py": "the held unit's hash per old-run unit, keyed on its files' stat, "
                                 "hashed again from the origin on a miss (W1)",
    "app/hold/gate_answers.py": "an exact run's answers to a gate's requests (the gate per embedder), asked "
                                "of the run again on a miss",
}


def test_the_cache_dir_holds_named_derived_data_only():
    """`derived.place` is called for the derived data named above and by
    nothing that holds the archive or the authoritative state."""
    callers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
               # `place_kept` is `place`, kept per process: a caller all the same
               if p.name != "derived.py" and re.search(r"\bderived\.place(_kept)?\(",
                                                       p.read_text(encoding="utf-8"))}
    assert callers, "the guard is wrong: nothing calls derived.place"
    assert callers - set(_DERIVED_WRITERS) == set(), (
        "invariant 6: LOUISE_CACHE_DIR is for derived, re-creatable data; a new writer is "
        f"named here with what it puts there: {sorted(callers - set(_DERIVED_WRITERS))}")
    assert set(_DERIVED_WRITERS) - callers == set(), \
        f"stale entries: {sorted(set(_DERIVED_WRITERS) - callers)}"


def test_with_a_cache_dir_set_the_archive_and_state_land_outside_it(isolated_config, tmp_path,
                                                                    monkeypatch):
    from app.engines import collections as collections_mod
    from app.store import config, db, derived, node_state
    cache, files = tmp_path / "fast-drive", tmp_path / "files-drive"
    cache.mkdir(), files.mkdir()
    monkeypatch.setattr(config, "CACHE_DIR", cache)
    monkeypatch.setattr(config, "FILES_CACHE_DIR", files)
    collections = collections_mod.load_all()
    assert collections, "no collection loaded — the fixture is wrong"
    for c in collections:
        for p in (c.manifest_path, c.fts_dir, c.lance_dir, c.corpus_dir):
            for d, what in ((cache, "LOUISE_CACHE_DIR"), (files, "LOUISE_FILES_CACHE_DIR")):
                assert d not in Path(p).resolve().parents, f"{c.name}: {p} is under {what}"
        db.connect(c).close()
    node_state.connect().close()
    assert sorted(cache.rglob("*")) == [], "something authoritative was written to the cache dir"
    assert sorted(files.rglob("*")) == [], "something authoritative was written to the files cache dir"
    # and the one thing that does go there, goes there
    assert derived.place("pack", tmp_path / "origin") .parent.parent == cache
    assert derived.place("pubmed-pack", tmp_path / "origin").parent.parent == files


# ---------------- LOUISE_BUILD_DIR: vector tables only, one resolver ----------------

_BUILD_READERS = {
    "app/store/config.py": "defines it (identity tier, 07 §7.8)",
    "app/store/vector_place.py": "the one place that resolves it: `vector_place.area()`",
}


def resolves_build_dir(source: str) -> bool:
    """`config.BUILD_DIR` read (an attribute of a name that says config), or
    imported from the config module — not any other module's BUILD_DIR
    (app/pack/build.py has its own, the pack's `.build/`)."""
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Attribute) and n.attr == "BUILD_DIR" and isinstance(n.value, ast.Name) \
                and "config" in n.value.id:
            return True
        if isinstance(n, ast.ImportFrom) and (n.module or "").endswith("config") \
                and any(a.name == "BUILD_DIR" for a in n.names):
            return True
    return False


def test_only_vector_place_resolves_the_build_dir():
    readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
               if resolves_build_dir(p.read_text(encoding="utf-8"))}
    env_readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
                   if re.search(r"""(getenv\(|environ(\.get\(|\[))\s*["']LOUISE_BUILD_DIR""",
                                p.read_text(encoding="utf-8"))}
    assert env_readers == {"app/store/config.py"}, f"LOUISE_BUILD_DIR read from the env by {env_readers}"
    assert readers - set(_BUILD_READERS) == set(), (
        "invariant 6: only app/store/vector_place.py resolves LOUISE_BUILD_DIR (config.BUILD_DIR); "
        f"these read it too: {sorted(readers - set(_BUILD_READERS))}")
    assert "app/store/vector_place.py" in readers, "the guard is wrong: vector_place.py was not seen"


def test_the_build_dir_guard_tells_the_cases_apart():
    assert resolves_build_dir("from app import config\nx = config.BUILD_DIR\n")
    assert resolves_build_dir("from app import config as _config\nx = _config.BUILD_DIR\n")
    assert resolves_build_dir("from app.store.config import BUILD_DIR\n")
    assert not resolves_build_dir("BUILD_DIR = '.build'\nx = pack_build.BUILD_DIR\n")


def test_with_a_build_dir_set_only_vector_tables_go_there(isolated_config, tmp_path, monkeypatch):
    """Set, nothing moves by itself: every collection's manifest, index,
    corpus and table stay where they are, and the node writes nothing in
    the build area; what goes there is a table `new` places or a move."""
    from app.engines import collections as collections_mod
    from app.store import config, db, node_state, vector_place
    build = tmp_path / "build-area"
    build.mkdir()
    monkeypatch.setattr(config, "BUILD_DIR", build)
    collections = collections_mod.load_all()
    assert collections, "no collection loaded — the fixture is wrong"
    for c in collections:
        for p in (c.manifest_path, c.fts_dir, c.lance_dir, c.corpus_dir):
            assert build not in Path(p).resolve().parents, f"{c.name}: {p} is under LOUISE_BUILD_DIR"
        assert not Path(c.lance_dir).is_symlink(), "an existing table is not moved by the setting"
        db.connect(c).close()
    node_state.connect().close()
    assert sorted(build.rglob("*")) == [], "something was written to the build area"
    root = config.louise_root() / "collections"
    placed = vector_place.place_new(root, "new-one")
    assert placed.parent.parent == build and sorted(p.name for p in build.rglob("*")) == ["lance", "new-one"]


# ---------------- LOUISE_LANCE_ROOT: searched vector tables only, one resolver ----------------
# (operator, 2026-11-22: "Ssd4 is for lancedb only"; 2026-11-23: "A",
# docs/notes/storage-tiering.md §12)

def test_only_vector_place_resolves_the_lance_root():
    readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
               if re.search(r"\bLANCE_ROOT\b", p.read_text(encoding="utf-8"))}
    env_readers = {p.relative_to(ROOT).as_posix() for p in APP.rglob("*.py")
                   if re.search(r"""(getenv\(|environ(\.get\(|\[))\s*["']LOUISE_LANCE_ROOT""",
                                p.read_text(encoding="utf-8"))}
    assert env_readers == {"app/store/config.py"}, f"LOUISE_LANCE_ROOT read from the env by {env_readers}"
    assert readers == {"app/store/config.py", "app/store/vector_place.py"}, (
        "invariant 6: only app/store/vector_place.py resolves LOUISE_LANCE_ROOT (config.LANCE_ROOT); "
        f"these read it too: {sorted(readers - {'app/store/config.py', 'app/store/vector_place.py'})}")


def test_with_a_lance_root_set_nothing_moves_and_only_tables_go_there(isolated_config, tmp_path, monkeypatch):
    """Set, every collection's manifest, index and corpus stay where they
    are, and a table that exists stays where it is until it is adopted or
    moved (`hold vectors move --to hot`); what goes there is a table made
    since — a new collection's, or the first of one that had none — and
    nothing else."""
    from app.engines import collections as collections_mod
    from app.store import config, db, node_state, vector_place
    lr = tmp_path / "lance-root"
    lr.mkdir()
    collections = collections_mod.load_all()
    assert collections, "no collection loaded — the fixture is wrong"
    had = {c.name for c in collections if Path(c.lance_dir).is_dir()}
    monkeypatch.setattr(config, "LANCE_ROOT", lr)
    collections = collections_mod.load_all()
    for c in collections:
        for p in (c.manifest_path, c.fts_dir, c.corpus_dir):
            assert lr not in Path(p).resolve().parents, f"{c.name}: {p} is under LOUISE_LANCE_ROOT"
        db.connect(c).close()
        lance = Path(c.lance_dir)
        if c.name in had:
            assert lance.is_dir() and not lance.is_symlink(), f"{c.name}: an existing table moved by the setting"
        else:
            assert lance.is_symlink() and vector_place.physical(lance) == lr / c.name, \
                f"{c.name}: its first table is made in the Lance root"
    node_state.connect().close()
    made = {c.name for c in collections} - had
    assert sorted(p.name for p in lr.iterdir()) == sorted(made), "only tables in the Lance root"
    assert all(not any(p.iterdir()) for p in lr.iterdir()), "an empty folder each: a table made, no file"
    root = config.louise_root() / "collections"
    link = vector_place.table_dir(root, "new-one")
    vector_place.ensure(link)
    assert link.is_symlink() and "new-one" in {p.name for p in lr.iterdir()}
