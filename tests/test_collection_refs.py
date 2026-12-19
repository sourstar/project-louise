"""What names a collection from outside its folder: the table held to the
code (app/collection_refs.toml, app/collection_refs.py;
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

from app import collection_refs as refs
from app import users

ROOT = Path(refs.__file__).parent.parent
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
#: app/collection_refs.py and imports none (app/layout.toml).
BY_NAME = {
    ("collection file", "naming_under"): "app.hold.deposit:files_naming",
    ("hide lists", "naming"): "app.users:hides_naming",
    ("hide lists", "follower"): "app.users:follow",
    ("hide lists", "at"): "app.users:path",
    ("quarantine list", "naming"): "app.platform_config:quarantine_naming",
}


def test_the_calls_by_name_are_these_and_each_resolves():
    got = {(r.name, k): getattr(r, k) for r in ROWS for k in ("naming", "naming_under", "follower", "at")
           if getattr(r, k)}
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
            assert r.word("id_change").how == ("app.collection_refs:follow",), r.name
            assert r.word("successor").does == "carry", r.name
            assert r.naming and r.at, f"{r.name}: a followed row is read before it is written, and says where"


def test_no_custody_module_names_the_users_tab_itself():
    """`hold` asks the table (`collection_refs.naming`, `follow`): a module of
    app/hold/ importing app.users is the upward import the table is for."""
    said = []
    for p in sorted((ROOT / "app" / "hold").rglob("*.py")):
        if re.search(r"^\s*(from app import (\w+, )*users\b|import app\.users|from app\.users import|"
                     r"from \.\. import (\w+, )*users\b)", p.read_text(encoding="utf-8"), re.M):
            said.append(p.relative_to(ROOT).as_posix())
    assert said == []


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
    from app import platform_config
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
    from app import collection_file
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

