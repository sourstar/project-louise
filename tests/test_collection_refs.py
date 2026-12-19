"""What names a collection from outside its folder: the table held to the
code (app/collection_refs.toml, app/store/collection_refs.py;
docs/notes/architecture-layout.md §5.2, stage 4).

The table is what a rename, a change of id, a re-creation and a forget are
held to. Three things keep it from being prose:
  - every word is one of its verb's, with its why; a word that DOES something
    names the function that does it and tests that exist;
  - the cells nobody decided are named here and only go down;
  - the calls UP the layers it declares are named here, each one."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.store import collection_refs as refs
from app.ask import users

ROOT = Path(refs.__file__).parents[1].parent
ROWS = refs.rows()
CELLS = [(r, v) for r in ROWS for v in refs.VERBS]


def test_every_row_says_how_it_names_the_collection_and_who_owns_it():
    names = [r.name for r in ROWS]
    assert len(names) == len(set(names)), "a row's name is its key"
    for r in ROWS:
        assert set(r.by) <= set(refs.BY), f"{r.name}: `by` is of {refs.BY}"
        assert r.where and r.what, r.name
        assert (ROOT / r.writer).is_file(), f"{r.name}: its writer {r.writer} is a file of app/"
    assert refs.row(refs.HIDE_LISTS).follower, "the row the verbs' words name is in the table"


@pytest.mark.parametrize("r,verb", CELLS, ids=[f"{r.name}/{v}" for r, v in CELLS])
def test_each_verb_has_one_word_its_why_and_what_does_it(r, verb):
    w = r.word(verb)
    assert w.does in refs.WORDS[verb], f"{r.name}: {verb} = {w.does!r} is not one of {refs.WORDS[verb]}"
    if w.does == refs.UNKNOWN:
        assert not (w.why or w.how or w.test), f"{r.name}/{verb}: nobody decided, so nothing is claimed"
        return
    assert w.why, f"{r.name}/{verb}: {w.does} — why?"
    if w.does in refs.DOING:
        assert w.how and w.test, (f"{r.name}/{verb}: `{w.does}` does something — name the function that does "
                                  f"it (`how`) and the tests that fail without it (`test`)")
    for ref in w.how:
        assert callable(refs.resolve(ref)), f"{r.name}/{verb}: {ref} is not a function"
    for t in w.test:
        path, _, name = t.partition("::")
        assert (ROOT / path).is_file(), f"{r.name}/{verb}: no file {path}"
        assert re.search(rf"^def {re.escape(name)}\(", (ROOT / path).read_text(encoding="utf-8"), re.M), (
            f"{r.name}/{verb}: {path} has no test {name}")
    if w.does == "expire":
        assert r.expires, f"{r.name}/{verb}: it expires — within what?"


#: THE CELLS NOBODY DECIDED. Each is a verb that may leave something naming a
#: collection that moved, changed or went. A cell leaves this list when its
#: word is decided, with its why and — where it does something — its test;
#: none is added (a new row decides its four words).
UNDECIDED = [
    ("collection file before a carry", "rename"), ("collection file before a carry", "id_change"),
    ("collection file before a carry", "successor"), ("collection file before a carry", "forget"),
    ("collection file set aside by a removal", "rename"), ("collection file set aside by a removal", "id_change"),
    ("collection file set aside by a removal", "successor"), ("collection file set aside by a removal", "forget"),
    ("quarantine list", "successor"),
    ("deposit space", "rename"), ("deposit space", "successor"), ("deposit space", "forget"),
    ("published attestations", "id_change"),
    ("creation run", "rename"), ("creation run", "id_change"),
    ("vector stores", "rename"), ("vector stores", "successor"), ("vector stores", "forget"),
    ("read-through corpus", "successor"),
    ("derived caches", "successor"), ("derived caches", "forget"),
]


def test_the_cells_nobody_decided_are_named_and_only_go_down():
    assert refs.undecided() == UNDECIDED


#: THE CALLS BY NAME the table declares, each one. The three of `hide lists`
#: go UP the layers (`ask`): `hold` reaches them through
#: app/store/collection_refs.py and imports none (app/layout.toml).
BY_NAME = {
    ("collection file", "naming_under"): "app.hold.deposit:files_naming",
    ("collection file", "named_under"): "app.hold.deposit:file_named",
    ("creation run", "named_under"): "app.hold.forget:run_named",
    ("hide lists", "naming"): "app.ask.users:hides_naming",
    ("hide lists", "follower"): "app.ask.users:follow",
    ("hide lists", "at"): "app.ask.users:path",
    ("quarantine list", "naming"): "app.store.platform_config:quarantine_naming",
    ("begun move of the folder", "named_under"): "app.hold.shelf:named",
    ("shelf mover's word", "named_under"): "app.hold.shelf_mover:named",
}


def test_the_calls_by_name_are_these_and_each_resolves():
    got = {(r.name, k): getattr(r, k) for r in ROWS
           for k in ("naming", "naming_under", "named_under", "follower", "at") if getattr(r, k)}
    assert got == BY_NAME
    for ref in got.values():
        assert callable(refs.resolve(ref))


def test_what_a_change_of_id_follows_or_drops_by_id_can_be_read_back():
    """THE POST-CONDITION OUTSIDE THE FOLDER asks every such row what still
    names the old id (`left`): a row with no reader is a thing a verb may
    forget unseen."""
    for r in ROWS:
        if "id" in r.by and r.word("id_change").does in refs.GONE_AFTER:
            assert r.naming or r.naming_under, f"{r.name}: `{r.word('id_change').does}`, and nobody reads it back"


def test_a_row_followed_by_name_is_followed_by_every_verb_that_changes_an_id():
    """A `follower` is what a change of id calls: the row says `follow`, and
    its re-creation `carry` — a followed thing left behind by one verb is the
    defect of 2026-12-19 again."""
    for r in ROWS:
        if r.follower:
            assert r.word("id_change").does == "follow" and "id" in r.by, r.name
            assert r.word("id_change").how == ("app.store.collection_refs:follow",), r.name
            assert r.word("successor").does == "carry", r.name
            assert r.naming and r.at, f"{r.name}: a followed row is read before it is written, and says where"


def test_no_custody_module_names_the_users_tab_itself():
    """`hold` asks the table (`collection_refs.naming`, `follow`): a module of
    app/hold/ importing app.ask.users is the upward import the table is for."""
    said = []
    for p in sorted((ROOT / "app" / "hold").rglob("*.py")):
        if re.search(r"^\s*(from app import (\w+, )*users\b|import app\.users|from app\.users import|"
                     r"from \.\. import (\w+, )*users\b)", p.read_text(encoding="utf-8"), re.M):
            said.append(p.relative_to(ROOT).as_posix())
    assert said == []


#: WHAT A RENAME OR A FORGET ACTS ON AND NOTHING READS BACK, with why. The
#: by-name post-condition (`left_named`) asks every other such row; a cell
#: leaves this list when its row gets a reader, and none is added.
NOT_READ_BACK = {
    ("shared origin", "forget"): "asked by change.holding: the heir's own link (`change.broken`)",
    ("shared text index", "forget"): "asked by change.holding: the reader's marks against the index it reads",
    ("acknowledgement through another", "forget"): "no reader; the licence gate withholds the heir's data "
                                                   "while it is unacknowledged (invariant 9)",
    ("placed folders", "rename"): "found through the folder's own links, which move with it: afterwards "
                                  "nothing says which folder under a shared root was this collection's",
    ("placed folders", "forget"): "the same; and a corpus stays by design",
    ("derived caches", "rename"): "a cache left behind is made again, and none is read by a stale key",
}


def test_what_a_rename_or_a_forget_acts_on_by_name_can_be_read_back_but_for_these():
    got = {(r.name, verb) for r in ROWS for verb in refs.MOVED
           if r.word(verb).does in refs.MOVED[verb]
           and not ((r.keys and ("name" in r.by or "path" in r.by)) or r.named_under)}
    assert got == set(NOT_READ_BACK)


# ---- the two calls, against a real users file ---------------------------------------------

def test_naming_reads_and_follow_re_points_through_the_owner_s_writer(isolated_config):
    users.add("bea")
    users.set_profile("bea", hide_collections=["sha256:a"], hide_annotations=["sha256:b"])
    users.set_guest(hide_collections=["sha256:a"])
    assert refs.naming({}) == {} and refs.follow({}) == {}
    assert refs.naming({"sha256:zz": "sha256:ZZ"}) == {}
    assert refs.naming({"sha256:a": "sha256:A"}) == {refs.HIDE_LISTS: ["[guest]", "bea"]}
    before = users.path().read_bytes()
    assert refs.naming({"sha256:a": "sha256:A"}) and users.path().read_bytes() == before, "naming writes nothing"
    assert refs.follow({"sha256:a": "sha256:A", "sha256:same": "sha256:same"}) == {
        refs.HIDE_LISTS: ["[guest]", "bea"]}
    users._cache = None
    bea = next(u for u in users.load() if u.name == "bea")
    assert bea.hide_collections == ("sha256:A",) and bea.hide_annotations == ("sha256:b",)
    assert refs.follow({"sha256:a": "sha256:A"}) == {}, "repeatable: nothing names the old id now"
    assert refs.follow({"sha256:b": "sha256:B"}, beside=True) == {refs.HIDE_LISTS: ["bea"]}
    users._cache = None
    assert next(u for u in users.load() if u.name == "bea").hide_annotations == ("sha256:b", "sha256:B")
    assert refs.path_of(refs.HIDE_LISTS) == users.path()


def test_a_file_that_does_not_read_is_never_nothing_names_it(isolated_config):
    users.add("bea")
    users.path().write_text("[[user]\nname = ", encoding="utf-8")
    users._cache = None
    for call in (refs.naming, refs.follow):
        with pytest.raises(refs.Unreadable, match=r"users\.toml does not read") as e:
            call({"sha256:a": "sha256:A"})
        assert e.value.row == refs.HIDE_LISTS


def test_no_file_is_nothing_to_follow_and_none_is_made(isolated_config):
    assert not users.path().exists()
    assert refs.naming({"sha256:a": "sha256:A"}) == {} and refs.follow({"sha256:a": "sha256:A"}) == {}
    assert not users.path().exists()


# ---- the post-condition outside the folder --------------------------------------------------

A, B, K, A2 = (f"sha256:{c * 64}" for c in "abc9")

def test_left_is_what_still_names_an_old_id_in_each_row_that_follows_it(isolated_config, tmp_path):
    from app.store import platform_config
    root = tmp_path / "held"
    for name, cid in (("a", A), ("b", B)):
        (root / name).mkdir(parents=True)
        (root / f"{name}.toml").write_text(f'title = "x"\n  codex = "{cid}"  # its id\n', encoding="utf-8")
    users.add("bea")
    users.set_profile("bea", hide_collections=[A])
    platform_config.platform_path().write_text(f'[node]\nquarantine_in_use_before = ["{A}", "{K}"]\n',
                                               encoding="utf-8")
    ids = {A: A2}
    assert refs.left(ids, root=root) == {"collection file": ["a"], refs.HIDE_LISTS: ["bea"],
                                         "quarantine list": [A]}
    assert refs.left(ids) == {refs.HIDE_LISTS: ["bea"], "quarantine list": [A]}, (
        "no root: the things that lie under one are not asked")
    assert refs.naming(ids, only=refs.HIDE_LISTS, root=root) == {refs.HIDE_LISTS: ["bea"]}
    # each mended by its own writer: nothing is left
    from app.engines import collection_file
    collection_file.recodex(root / "a.toml", A2)
    refs.follow(ids)
    platform_config.set_keys(platform_config.platform_path(), "node",
                             {"quarantine_in_use_before": [A2, K]})
    assert refs.left(ids, root=root) == {}
    assert refs.left({"sha256:nobody": "sha256:N"}, root=root) == {}


def test_a_row_that_does_not_read_is_said_never_passed(isolated_config, tmp_path):
    from app.hold import change
    users.add("bea")
    users.path().write_text("[[user]\nname = ", encoding="utf-8")
    users._cache = None
    (said,) = change.outside_left(tmp_path, {"sha256:a": "sha256:A"})
    assert "users.toml does not read" in said and "not known" in said
    assert change.outside_left(tmp_path, {}) == []


# ---- the post-condition of a rename and of a forget -----------------------------------------

def test_named_is_what_names_a_collection_by_its_name_or_its_path(tmp_path, monkeypatch):
    import json

    from app.store import db, node_state
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    root = tmp_path / "held"
    (root / "old").mkdir(parents=True)
    assert refs.named("old", root=root, path=str(root / "old")) == {}, "no store: nothing, and none is made"
    assert not node_state.path().exists()
    (root / "old.toml").write_text('codex = "sha256:x"\n', encoding="utf-8")
    node_state.set_paused("old", True)
    node_state.set_paused("older", True)
    node_state.set_frozen("old", True)
    with node_state.connect() as c:
        db.set_control(c, "publish:old", "{}")
        db.set_control(c, "publish:older", "{}")
        db.set_control(c, f"fetch_trial:{root}/old/state/manifest.sqlite", "{}")
        db.set_control(c, f"fetch_trial:{root}/older/state/manifest.sqlite", "{}")
        db.set_control(c, "gates_running", json.dumps({"old document": {}}))
    got = refs.named("old", root=root, path=str(root / "old"))
    assert got == {
        "collection file": [str(root / "old.toml")],
        "pause": ["paused_collections"], "freeze": ["frozen_collections"],
        "publisher's record": ["publish:old"],
        "fetch trial": [f"fetch_trial:{root}/old/state/manifest.sqlite"],
        "wake-ups and running gates": ["gates_running"],
    }, "its own, never a sibling's whose name starts with it (history's entries are not read: kept)"
    assert set(refs.left_named("old", "rename", root=root, path=str(root / "old"))) == {
        "collection file", "pause", "freeze", "publisher's record", "fetch trial"}
    assert set(refs.left_named("old", "forget", root=root, path=str(root / "old"))) == {
        "collection file", "pause", "freeze", "publisher's record"}, "a forget keeps the trial's outcome"

