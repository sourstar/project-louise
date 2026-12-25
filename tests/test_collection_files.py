"""What a collection's folder holds: the table and its walk
(app/collection_files.toml, app/store/collection_files.py; docs/07 §7.8;
docs/notes/architecture-layout.md §5.1).

THREE NETS, each catching what the others cannot:
  - the walk of every test's collection folders (tests/conftest.py): what
    the code WRITES when it runs;
  - the scan here of every name the code joins to a `state` or a `shard`
    folder: what it NAMES, written in a test or not;
  - the lists the verbs already keep (the pinned run's, the refit's): what
    somebody once READ from the code.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.store import collection_files as cf
from tools import stages

APP = Path(cf.__file__).parents[1]
ROOT = APP.parent
ROWS = cf.rows()


def _example(path: str) -> str:
    return re.sub(r"<[^>]+>", "x", path.rstrip("/"))


def _fixed(path: str) -> str:
    """The longest fixed piece of a row's own name: what its writer must name."""
    last = path.rstrip("/").split("/")[-1]
    return max(re.split(r"<[^>]+>", last), key=len).strip("._-") or last


def _source(writer: str) -> str | None:
    base = APP / writer.replace(".", "/")
    for f in (base.with_suffix(".py"), base / "__init__.py"):
        if f.is_file():
            return f.read_text(encoding="utf-8")
    return None


# ---- the table ---------------------------------------------------------------------------

def test_every_row_is_whole_and_no_path_is_said_twice():
    assert ROWS, "the table reads"
    for r in ROWS:
        assert r.what.strip() and r.writer.strip(), r.path
        assert r.kind in cf.KINDS, f"{r.path}: kind {r.kind!r} is none of {cf.KINDS}"
        assert set(r.names) <= set(cf.NAMES), f"{r.path}: names {r.names}"
        assert not r.path.startswith("/") and ".." not in r.path.split("/"), r.path
    paths = [r.path for r in ROWS]
    assert len(paths) == len(set(paths)), sorted(p for p in paths if paths.count(p) > 1)


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.path)
def test_a_row_claims_its_own_path_and_no_other_row_does(row):
    """Two rows whose patterns meet would make `row_for` a matter of order."""
    assert cf.row_for(_example(row.path)) is row
    if row.whole and not cf._rows_below(row.path):
        assert cf.row_for(_example(row.path) + "/in/it.json") is row


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.path)
def test_the_writer_is_a_module_that_names_the_thing(row):
    """A row's `writer` is where a reader goes to learn the file. It is held
    to the code: the module exists and its source holds the file's own name."""
    src = _source(row.writer)
    assert src is not None, f"{row.path}: no module app/{row.writer.replace('.', '/')}.py"
    name = _fixed(row.path)
    # a lock named after its file (`p.with_suffix(".json.lock")`) is named by the two
    named = name in src or (name.endswith(".lock") and name[:-len(".lock")] in src and ".lock" in src)
    assert named, f"{row.path}: app/{row.writer.replace('.', '/')}.py never names {name!r}"


def test_only_the_copy_travels_and_it_is_the_shard():
    """02 §2.6: the SHARD is what `share` serves, and nothing else. What a
    verb set aside inside it is not the copy."""
    for r in ROWS:
        if r.kind == "copy":
            assert r.path.startswith("shard/"), r.path
        elif r.path.startswith("shard/"):
            assert r.kind == "aside", f"{r.path}: in the SHARD's folder, and neither the copy nor set aside"


# ---- what the document names ---------------------------------------------------------------

#: 07 §7.8's tree, "The state directory": its word for each thing -> the path
THE_DOCUMENT_NAMES = {
    "shard/": "shard/codex.json", "index/": "index", "lance/": "lance", "origin/": "origin",
    "manifest.sqlite": "state/manifest.sqlite", "cursor": "state/x_scan_cursor.json",
    "ack.json": "state/ack.json", "attestations/": "state/attestations", "bundles/": "state/bundles",
    "lock": "state/lock", "frozen/": "state/frozen",
}


def test_what_07_names_is_in_the_table_and_07_points_at_it():
    doc = (ROOT / "docs" / "07-commands.md").read_text(encoding="utf-8")
    tree = doc[doc.index("**The state directory.**"):]
    tree = tree[:tree.index("└── keys/")]
    for word, path in THE_DOCUMENT_NAMES.items():
        assert word in tree, f"07 §7.8's tree no longer says {word!r}: correct THE_DOCUMENT_NAMES"
        row = cf.row_for(path)
        assert row is not None and row.spec, f"{path}: 07 §7.8 names it, and its row names no document"
        assert "07 §7.8" in row.spec or path.startswith("shard/"), f"{path}: 07 §7.8 names it (the SHARD is 02 §2.6's)"
    assert "app/collection_files.toml" in doc, "07 §7.8 says where the whole list is"


# ---- what the code names -------------------------------------------------------------------

#: THE NODE'S OWN state directory, `<LOUISE_ROOT>/state/` — not a collection's.
#: 07 §7.8 names two of these (node.sqlite, trust.json); the rest are in no
#: document. They are outside this table, which is of a COLLECTION's folder:
#: a row for them when a verb needs one (architecture-layout.md, "Stage 2").
THE_NODE_S_OWN = {
    "node.sqlite", "trust.json", "web-sources-ack.json", "users-seen.json", "voiceprints", "openai",
    "query-traces", "history-requests", "shelf", "new", "card", "gate-twin", "heard.json", "rechecked.json",
    "model-pins.json", "model-unloads.json", "hand-loads.json", "memory-ring.jsonl", "resident-budget.json",
}


def _joined(folder: str) -> dict[str, set[str]]:
    """Every literal name app/ joins to a folder called `folder`:
    `"state" / "x.json"` and `"state/x.json"`."""
    found: dict[str, set[str]] = {}
    for py in sorted(APP.rglob("*.py")):
        if py.name == "collection_files.py":
            continue
        src = py.read_text(encoding="utf-8")
        for pat in (rf'''["']{folder}["']\s*/\s*f?["']([^"'{{}}]+)["']''', rf'''["']{folder}/([A-Za-z0-9_.\-/]+)["']'''):
            for m in re.finditer(pat, src):
                found.setdefault(m.group(1), set()).add(py.relative_to(ROOT).as_posix())
    return found


@pytest.mark.parametrize("folder", ["state", "shard"])
def test_every_name_the_code_joins_to_a_collection_s_folder_is_a_row(folder):
    """The walk sees only what a test makes the code write. This sees what
    the code NAMES: 2026-12-18 it found `state/annotations-build/`, which no
    test left behind."""
    loose = {name: where for name, where in _joined(folder).items()
             if cf.row_for(f"{folder}/{name}") is None and not (folder == "state" and name in THE_NODE_S_OWN)}
    assert not loose, (f"named under a `{folder}` folder by the code and claimed by no row of "
                       f"app/collection_files.toml (a row; or, for the node's own state, "
                       f"THE_NODE_S_OWN): {loose}")
    if folder == "state":
        assert len(_joined(folder)) > 30, "the scan reads the code"
        gone = THE_NODE_S_OWN - set(_joined(folder))
        assert not gone, f"no longer named by the code: delete from THE_NODE_S_OWN {sorted(gone)}"


def test_every_cache_of_a_part_is_a_row():
    """`PartCache(kind)` keeps its files under `state/<kind>/` where no fast
    drive is named (app/ask/part_cache.py, invariant 6)."""
    kinds: set[str] = set()
    for py in sorted(APP.rglob("*.py")):
        src = py.read_text(encoding="utf-8")
        for arg in re.findall(r"\bPartCache\(\s*([\"']?[\w-]+[\"']?)", src):
            if arg[0] in "\"'":
                kinds.add(arg.strip("\"'"))
            else:
                named = re.search(rf'''^{arg}\s*=\s*["']([\w-]+)["']''', src, re.M)
                if named:
                    kinds.add(named.group(1))
    assert len(kinds) >= 4, kinds
    for kind in sorted(kinds):
        row = cf.row_for(f"state/{kind}/v1-en-0-abc.json")
        assert row is not None and row.kind == "derived", f"state/{kind}/: a part cache with no derived row"


# ---- paths joined by hand: a count that only goes down -------------------------------------

#: a collection's folder joined to one of its five by a literal:
#: `d / "state" / …`, `"shard/codex.json"`
_BY_HAND = re.compile(r'''/\s*["'](?:state|shard|index|lance|origin)["']|["'](?:state|shard)/[A-Za-z0-9_.\-/]+["']''')
#: ... but a path handed to the table itself: `cf.at(folder, "state/x.json")`
_THROUGH_THE_TABLE = re.compile(r'''\b(?:cf|collection_files)\.at\([^()]*(?:\([^()]*\)[^()]*)*\)''')
#: 2026-12-18: 311 places in 88 modules (architecture-layout.md §3 counted 258
#: with a looser pattern, and the same 89 modules); 310 since the refit's list
#: of what is set aside is the table's (stage 4); 307 since the rename is one
#: step (app/hold/step.py) and names its plan and its manifest by the table;
#: 305 since the acknowledgement is one module (app/hold/ack.py)
PLACES_BY_HAND, MODULES_BY_HAND = 305, 88


def test_the_places_that_join_a_collection_s_folder_by_hand_only_go_down():
    """New code asks `collection_files.at(folder, "state/x.json")`, which
    refuses a path with no row. The joins written before it are a debt: the
    two numbers are lowered as the verbs come onto the table (stage 4) and
    never raised."""
    places, modules = 0, set()
    for py in sorted(APP.rglob("*.py")):
        if py.name == "collection_files.py":
            continue                       # its examples
        n = len(_BY_HAND.findall(_THROUGH_THE_TABLE.sub("", py.read_text(encoding="utf-8"))))
        places += n
        if n:
            modules.add(_one_worker(py))
    assert places <= PLACES_BY_HAND and len(modules) <= MODULES_BY_HAND, (
        f"{places} places in {len(modules)} modules join a collection's folder by hand "
        f"({PLACES_BY_HAND} in {MODULES_BY_HAND} allowed): name the file with collection_files.at()")
    assert (places, len(modules)) == (PLACES_BY_HAND, MODULES_BY_HAND), (
        f"fewer now ({places} in {len(modules)}): lower PLACES_BY_HAND and MODULES_BY_HAND to hold the gain")


def _one_worker(py: Path) -> str:
    """The worker's module was divided into its parts by script (stage 6c,
    2026-12-19), and its six joins lie in two of them: the worker is counted
    as the one module it was, or a move that changed no join would have
    raised a number that only goes down."""
    dotted = ".".join(py.relative_to(APP).with_suffix("").parts)
    return stages.WORKER if dotted in stages.worker_modules() else dotted


def test_the_worker_s_parts_are_one_module_of_that_count():
    parts = stages.worker_modules()
    assert len(parts) > 10 and stages.WORKER in parts
    assert {_one_worker(APP / (m.replace(".", "/") + ".py")) for m in parts} == {stages.WORKER}
    assert _one_worker(APP / "node" / "worker_guard.py") == "node.worker_guard"
    assert _one_worker(APP / "hold" / "step.py") == "hold.step"


def test_new_code_names_a_file_through_the_table(tmp_path):
    assert cf.at(tmp_path, "state/ack.json") == tmp_path / "state" / "ack.json"
    assert cf.at(tmp_path, "state/attestations/ab/roots.json").name == "roots.json"
    with pytest.raises(KeyError, match="gets its row first"):
        cf.at(tmp_path, "state/brand-new.json")


# ---- what the verbs' own lists say ---------------------------------------------------------

def test_the_table_knows_every_file_the_verbs_know_names_the_id():
    """The pinned run's inventory (app/hold/pin_run.py, "EVERY WRITER … THAT
    WRITES ITS collection_id OR ITS HEX") and the refit's (`WHOLE`, `ACK`)
    are each somebody's reading of the code. Whatever they say names the id,
    the table says too — it is what they will read (stage 4)."""
    from app.hold import pin_run, refit
    block = pin_run.__doc__
    block = block[block.index("EVERY WRITER UNDER"):block.index("Names no id")]
    said = {re.sub(r"<[^>]+>", "x", t.rstrip(",/")) for t in re.findall(r"(?:shard|state)/[\w<.][^\s,`]*", block)
            if "{" not in t}
    assert len(said) >= 15, sorted(said)
    said |= set(refit.WHOLE) | {refit.ACK}
    for path in sorted(said):
        row = cf.row_for(path)
        assert row is not None, f"{path}: a verb's list knows it and no row claims it"
        assert "id" in row.names, f"{path}: a verb's list says it names the collection's id; its row does not"


# ---- the walk ------------------------------------------------------------------------------

def _made(tmp_path: Path) -> Path:
    """A folder with one of each case. Not under a `collections/`: the
    suite's own walk (tests/conftest.py) is not asked about it."""
    c = tmp_path / "made" / "pm"
    for d in ("state/build/records", "state/attestations/ab12", "state/odd/deep", "elsewhere/snapshots",
              "index/text", "corpus"):
        (c / d).mkdir(parents=True)
    for f in ("state/manifest.sqlite", "state/manifest.sqlite-wal", "state/manifest.sqlite-shm", "state/lock",
              "state/build/.codex.json", "state/build/records/p0.jsonl", "state/attestations/ab12/roots.json",
              "state/pubmed_scan_cursor.json", "state/odd/deep/x.json", "state/stray.json", "stray-at-the-top",
              "elsewhere/codex.json", "elsewhere/snapshots/2026-12.json", "elsewhere/unknown.bin",
              "index/text/a", "corpus/a.xml"):
        (c / f).write_text("{}", encoding="utf-8")
    (c / "shard").symlink_to(c / "elsewhere")          # the SHARD, placed elsewhere
    (c / "origin").symlink_to(c / "corpus")            # the corpus, by its path
    return c


def test_the_walk_gives_every_path_its_row_and_names_what_has_none(tmp_path):
    c = _made(tmp_path)
    got = {rel: (row.path if row else None) for rel, row in cf.walk(c)}
    assert got["state/manifest.sqlite"] == got["state/manifest.sqlite-wal"] == got["state/manifest.sqlite-shm"] \
        == "state/manifest.sqlite", "SQLite's companions are their database's"
    assert got["state/pubmed_scan_cursor.json"] == "state/<plugin>_scan_cursor.json"
    assert got["state/build/"] == "state/build/" and got["state/build/.codex.json"] == "state/build/.codex.json", \
        "a longer row inside a folder claimed whole is told apart"
    assert "state/build/records/p0.jsonl" not in got and "state/attestations/ab12/roots.json" not in got, \
        "a folder claimed whole is one answer"
    assert got["origin"] == "origin/" and "origin/a.xml" not in got, "a link at a row's path is that row's thing"
    assert got["shard/codex.json"] == "shard/codex.json" and got["shard/snapshots/"] == "shard/snapshots/", \
        "the SHARD is walked where it lies"
    assert cf.unclaimed(c) == ["corpus/", "elsewhere/", "shard/unknown.bin", "state/odd/", "state/stray.json",
                               "stray-at-the-top"], "and a folder no row claims is one answer, not its contents"


def test_a_file_holding_an_id_its_row_does_not_name_is_found(tmp_path):
    c = tmp_path / "made" / "pm"
    (c / "state" / "cpu-reference").mkdir(parents=True)
    cid, sid = "sha256:" + "c1" * 32, "sha256:" + "5a" * 32
    (c / "state" / "gate-batching.json").write_text(f'{{"batch": 8, "for": "{cid}"}}')   # names = []
    (c / "state" / "carry.json").write_text(f'{{"from": "{cid}"}}')         # names = ["id"]
    (c / "state" / "woken.json").write_text(f'{{"for": "{cid}"}}')          # names = ["id"] (stage 4: a refit re-keys it)
    (c / "state" / "cpu-reference" / f"{sid.split(':')[1][:20]}.npy").write_bytes(b"\x00" * 8)   # by its NAME
    (c / "state" / "cpu-reference" / "big.npy").write_bytes(b"\x00" * (cf.READ_UP_TO + 1) + sid.encode())
    assert cf.misnamed(c, {"id": cid, "space": sid}) == [
        (f"state/cpu-reference/{sid.split(':')[1][:20]}.npy", "space"), ("state/gate-batching.json", "id")]
    assert cf.misnamed(c, {"id": None, "space": None}) == []


def test_the_command_walks_folders_and_writes_nothing(tmp_path, capsys):
    c = _made(tmp_path)
    before = sorted(p.as_posix() for p in c.rglob("*"))
    assert cf.main([str(c)]) == 1
    out = capsys.readouterr().out
    assert "6 path(s) no row" in out and "  state/stray.json" in out
    for rel in ("state/stray.json", "stray-at-the-top", "elsewhere/unknown.bin"):
        (c / rel).unlink()
    import shutil
    shutil.rmtree(c / "state" / "odd")
    (c / "origin").unlink(); shutil.rmtree(c / "corpus")
    (c / "shard").unlink(); (c / "elsewhere").rename(c / "shard")
    assert cf.main([str(c)]) == 0
    assert cf.main([]) == 2
    assert sorted(p.as_posix() for p in c.rglob("*")) != before     # the test's own removals, nothing else
    assert not any(p.name.endswith((".tmp", ".lock")) for p in c.rglob("*"))


# ---- the suite's walk ----------------------------------------------------------------------

def test_the_suite_s_walk_finds_a_collection_s_folders_from_the_top(tmp_path):
    from tests import conftest
    (tmp_path / "louise" / "collections" / "pm" / "state").mkdir(parents=True)
    (tmp_path / "louise" / "collections" / "pm" / "origin" / "collections" / "deep" / "state").mkdir(parents=True)
    (tmp_path / "config" / "collections").mkdir(parents=True)
    (tmp_path / "config" / "collections" / "pm.toml").write_text("")
    (tmp_path / "louise" / "collections" / "empty").mkdir()
    assert [p.relative_to(tmp_path).as_posix() for p in conftest._collection_folders(tmp_path)] \
        == ["louise/collections/pm"], "never from inside a collection, and only folders that hold one"
