"""`louise user hides` (app/ask/hide_lists.py, app/hold/past_ids.py; 2026-12-19).
The users tab hides by collection id (07 §7.4); until that day no change of
id re-pointed the lists, and on the node three readers each hid seven ids
nothing held. What an id of a list is today is read from the collections'
own folders, the lost ones are re-pointed, and nothing is guessed."""
from __future__ import annotations

import json

import pytest

from app.ask import auth, hide_lists, users
from app.surfaces import louise
from app.hold import collection as col, past_ids, pin_run, recreate, refit
from app.hold.codex import Codex
from tests.hold.conftest import pubmed

BEA = auth.Viewer("bea", "user")
OLD = "sha256:" + "0a" * 32
OLDER = "sha256:" + "0b" * 32
GONE = "sha256:" + "0c" * 32


def _held(root, name: str, **over) -> Codex:
    c = pubmed(**over)
    col.create(root, c, name=name)
    return c


@pytest.fixture
def node(isolated_config, tmp_path):
    root = tmp_path / "collections"
    law = _held(root, "law")
    other = _held(root, "other", cleaning_version=pubmed().cleaning_version + 1)
    return root, law, other


def _aside(root, name: str, cid: str, *, sub: str = "state", n: int = 0) -> None:
    folder = cid.split(":", 1)[1] + (f".{n}" if n else "")
    base = (root / name / "state" / refit.ASIDE) if sub == "state" else (col.shard_dir_of(root, name) / refit.ASIDE)
    (base / folder).mkdir(parents=True)


def test_the_ids_a_collection_had_are_read_from_its_own_folder(node):
    root, law, _other = node
    assert past_ids.of(root, "law") == {}
    _aside(root, "law", OLD)
    _aside(root, "law", OLDER, sub="shard", n=1)
    (root / "law" / "state" / refit.ASIDE / "notes").mkdir()                      # no id: not one
    assert set(past_ids.of(root, "law")) == {OLD, OLDER}
    (root / "law" / "state" / pin_run.MARKER).write_text(json.dumps({"from": GONE, "to": "x", "step": "state"}))
    assert GONE not in past_ids.of(root, "law"), "a pin not finished replaced nothing yet"
    (root / "law" / "state" / pin_run.MARKER).write_text(json.dumps({"from": GONE, "to": "x", "step": "done"}))
    assert "a pinned run replaced it" in past_ids.of(root, "law")[GONE]
    recreate.record_predecessor(root, "other", OLDER)
    assert past_ids.of(root, "other") == {OLDER: f"other re-creates it (other/state/{recreate.PREDECESSOR_FILE})"}
    known, ambiguous = past_ids.held(root)
    assert known[OLD][:2] == ("law", law.collection_id) and GONE in known
    assert ambiguous == {OLDER: ["law", "other"]}, "two collections had it: never resolved by a guess"


def test_a_refit_back_to_an_earlier_id_does_not_make_the_id_of_today_a_past_one(node):
    root, law, _other = node
    _aside(root, "law", law.collection_id)
    assert past_ids.held(root) == ({}, {})


def test_the_report_says_what_each_id_is_and_the_repair_re_points_only_what_is_proven(node, capsys):
    root, law, other = node
    _aside(root, "law", OLD)
    users.add("bea")
    users.set_profile("bea", hide_collections=[OLD, other.collection_id, GONE])
    users.set_guest(hide_annotations=[OLD])
    rows = hide_lists.report(root)
    assert [(r["reader"], r["list"], r["state"]) for r in rows] == [
        ("[guest]", "hide_annotations", "was"), ("bea", "hide_collections", "was"),
        ("bea", "hide_collections", "held"), ("bea", "hide_collections", "gone")]
    assert rows[1]["collection"] == "law" and rows[1]["now"] == law.collection_id
    before = users.path().read_bytes()
    assert louise.main(["user", "hides", "--root", str(root)]) == 1, "a list names an id nothing holds"
    out = capsys.readouterr().out
    assert "LOST: was law's" in out and "held: other" in out and "GONE: nothing held ever had it here" in out
    assert users.path().read_bytes() == before, "read-only without --repair"
    assert louise.main(["user", "hides", "--repair", "--root", str(root)]) == 1, "the gone one is still there"
    assert "re-pointed in the lists of: [guest], bea" in capsys.readouterr().out
    users._cache = None
    assert users.hidden_ids(BEA) == {law.collection_id, other.collection_id, GONE}
    assert users.hidden_ids(auth.GUEST) == {law.collection_id}
    assert hide_lists.repair(root)[0] == [], "repeatable"
    users.set_profile("bea", hide_collections=[law.collection_id])
    assert louise.main(["user", "hides", "--json", "--root", str(root)]) == 0
    assert {r["state"] for r in json.loads(capsys.readouterr().out)["hides"]} == {"held"}


def test_an_id_two_collections_had_is_left_and_named(node, capsys):
    root, _law, _other = node
    _aside(root, "law", OLD)
    _aside(root, "other", OLD)
    users.set_guest(hide_collections=[OLD])
    assert hide_lists.repair(root)[0] == []
    assert louise.main(["user", "hides", "--root", str(root)]) == 1
    assert "law, other each had it" in capsys.readouterr().out
    assert users.load_guest().hide_collections == (OLD,)


def test_no_list_and_no_users_file_is_nothing_to_say(node, capsys):
    root, _law, _other = node
    assert hide_lists.report(root) == [] and not users.path().exists()
    assert louise.main(["user", "hides", "--root", str(root)]) == 0
    assert "no reader's list hides anything" in capsys.readouterr().out
