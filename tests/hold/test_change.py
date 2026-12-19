"""hold.change (stage 4, docs/notes/architecture-layout.md §5.2): what a change
of a collection's id in place does with each file that names it is ONE
answer — the files table's (app/collection_files.toml `id_change`) — and the
two verbs that change an id in place, the refit and the pinned run, are held
to it here: each may REFUSE where the table says to act, and each such
refusal is pinned by name with its reason; neither may act otherwise.

The verbs' own tests (tests/hold/test_refit_offline.py, test_pin_run.py,
test_reweigh.py) say what each does on a real collection; this file says
that what they do is what the table says."""
from __future__ import annotations

import json
import re

import pytest

from app.store import collection_files as cf
from app.hold import change, pin_run, refit
from app.hold import shard as shard_mod

OLD = "sha256:" + "ab" * 32
HEX = "ab" * 32
SID = "2026-11"

ROWS = [r for r in cf.rows() if r.id_change is not None]
BY_WORD = {w: sorted(r.path for r in ROWS if r.id_change == w) for w in cf.ID_CHANGES}

#: a path a row claims, as a verb would meet it: the pinned run knows ONE
#: snapshot and its published marker (the first, alone), and both verbs take
#: an attestation under the old id's own folder
_SAMPLE = {"shard/snapshots/": f"shard/{shard_mod.snapshot_path(SID)}",
           "state/published/": f"state/published/{SID}.json",
           "state/attestations/": f"state/attestations/{HEX}/x.json"}


def _sample(path: str) -> str:
    if path in _SAMPLE:
        return _SAMPLE[path]
    p = path + "x.json" if path.endswith("/") else path
    return re.sub(r"<[^>]+>", "x", p)


# ---- the column ------------------------------------------------------------------------------

def test_every_row_naming_the_id_says_what_a_change_of_id_does_with_it_and_no_other_row_does():
    for r in cf.rows():
        assert ("id" in r.names) == (r.id_change is not None), (
            f"{r.path}: names {list(r.names)}, id_change {r.id_change!r} — a row that names the id says what a "
            f"change of id does with it, and a row that does not has nothing to say")
        if r.id_change is not None:
            assert r.id_change in cf.ID_CHANGES, f"{r.path}: {r.id_change!r}"
            assert r.id_change_why and len(r.id_change_why) >= 20, f"{r.path}: why, in words"
    assert len(ROWS) >= 45 and all(BY_WORD[w] for w in cf.ID_CHANGES), BY_WORD


#: the rows nobody decided, 2026-12-19. Each verb refuses a collection in
#: which one names the id. A row leaves this list when somebody decides it —
#: with its word in the table and a test of what a verb then does — and none
#: is added: a new row that names the id gets its word with it.
UNDECIDED = {
    "index/", "shard/relations/", "state/bundle-export-job<n>-<x>/", "state/bundles.moved-<time>/",
    "state/frozen/", "state/gate-carried.json", "state/method.json", "state/staging/", "state/text-index.json",
}


def test_the_rows_nobody_decided_are_named_and_only_go_down():
    assert set(BY_WORD["unknown"]) == UNDECIDED, (
        f"decided since: {sorted(UNDECIDED - set(BY_WORD['unknown']))} (take it off UNDECIDED); "
        f"new and undecided: {sorted(set(BY_WORD['unknown']) - UNDECIDED)} (give it its word)")


def test_the_answer_for_a_path_is_its_row_s():
    assert change.word("state/carry.json")[0] == change.REKEY
    assert change.word(f"state/calibration/{HEX}.json")[0] == change.RETIRE
    assert change.word(f"state/.replaced/{HEX}/codex.json")[0] == change.PAST
    assert change.word(f"state/bundles/.replaced/{HEX}/b.json")[0] == change.PAST, "the longer row wins"
    assert change.word("state/bundles/b.json")[0] == change.RETIRE
    assert change.word("state/gate-batching.json") == (None, ""), "a row that names no id has no answer"
    assert change.word("state/never-heard-of.json") == (None, ""), "nor has a path no row claims"
    assert change.by_design("state/refit.json") and not change.by_design("state/carry.json")
    why = change.word("shard/seals/x.json")[1]
    assert len(why) >= 20


# ---- the two verbs, held to it -----------------------------------------------------------------

#: what each verb calls what the table's word asks for
REFIT_SAYS = {"rewrite": {refit.REWRITTEN, refit.SET_ASIDE},   # the old one aside, the new one written
              "rekey": {refit.REKEYED}, "resign": {refit.RESIGNED}, "keep": {refit.KEPT},
              "retire": {refit.SET_ASIDE}}
PIN_SAYS = {"rewrite": {"rewritten", "written again", "replaced"}, "rekey": {"re-pointed"},
            "resign": {pin_run.RESIGNED}, "keep": {pin_run.KEPT},
            "retire": {pin_run.REMOVED, "written again"}}       # its one published marker: written over

#: WHERE A VERB REFUSES THOUGH THE TABLE SAYS TO ACT — it does not know the
#: file. Pinned with the reason; a verb that learns one takes it off.
REFIT_CANNOT = {
    "shard/seals/": "a seal states the collection_id and its snapshot lists it: only the weights refit writes "
                    "one again (app/hold/reweigh.py); a layers refit refuses a collection that holds one",
}
PIN_CANNOT = {
    "shard/seals/": "sealed means published: the pinned run takes an unpublished collection alone",
    "state/manifest.sqlite": "not swept as text: its cursors are re-pointed by the pass's own step "
                             "(`_repoint_manifest`), its served and coverage rows refuse the pin",
    "state/woken.json": "an annotations collection's: the pinned run takes a collection whose origin "
                        "publishes dated dumps, and refuses one another Codex names",
    "state/bundles/": "what a shared collection leaves: the pinned run refuses a collection that may be held "
                      "elsewhere (01 promise 8)",
    "state/refused-bundles/": "what an exchange with a peer leaves: such a collection may be held elsewhere",
    "state/share/": "the seeder's served tree: a collection the seeder served is refused whole",
    "state/chain/": "the chain of a collection fetched from a peer: it is held elsewhere, refused whole",
}
#: where the answer is in the FILE — whose key signed it, which terms it
#: acknowledges, how far an update went: read, and refused on a doubt. On an
#: empty folder each is a doubt.
READ_FIRST = {"shard/rage-settings/", "state/ack.json", "state/update.json"}


def _acting():
    return [r for r in ROWS if r.id_change != "past"]


def _refit_answers(tmp_path, row) -> tuple[str, str]:
    (tmp_path / "c" / "state").mkdir(parents=True, exist_ok=True)
    try:
        return "acts", refit.disposition(tmp_path, "c", _sample(row.path), OLD, key=None)[0]
    except Exception as e:   # noqa: BLE001 — every refusal is the answer here
        return ("ignorant" if "does not know what to do with it" in str(e) else "doubts"), str(e)


@pytest.mark.parametrize("row", _acting(), ids=lambda r: r.path)
def test_the_refit_does_what_the_table_says_or_refuses(tmp_path, row):
    how, said = _refit_answers(tmp_path, row)
    undecided = row.id_change in ("unknown", "refuse")
    if how == "acts":
        assert not undecided, f"{row.path}: the table says {row.id_change} and the refit {said}"
        assert said in REFIT_SAYS[row.id_change], f"{row.path}: the table says {row.id_change}, the refit {said!r}"
        assert row.path not in REFIT_CANNOT, f"{row.path}: the refit knows it now — take it off REFIT_CANNOT"
    elif how == "ignorant":
        assert undecided or row.path in REFIT_CANNOT, (
            f"{row.path}: the table says {row.id_change} and the refit does not know the file: {said}")
    else:
        assert row.path in READ_FIRST and (row.path != "shard/rage-settings/" or row.id_change == "resign"), (
            f"{row.path}: refused on a doubt, and it is not a file whose content decides: {said}")


def _pin_answers(tmp_path, row) -> tuple[str, str]:
    (tmp_path / "c" / "state").mkdir(parents=True, exist_ok=True)
    try:
        got = pin_run._known(tmp_path, "c", _sample(row.path), OLD, SID)
    except pin_run.PinRefused as e:
        return "doubts", str(e)
    return ("ignorant", "") if got is None else ("acts", got.split(":")[0])


@pytest.mark.parametrize("row", _acting(), ids=lambda r: r.path)
def test_the_pinned_run_does_what_the_table_says_or_refuses(tmp_path, row):
    how, said = _pin_answers(tmp_path, row)
    undecided = row.id_change in ("unknown", "refuse")
    if how == "acts":
        assert not undecided, f"{row.path}: the table says {row.id_change} and the pinned run {said}"
        assert said.startswith(tuple(PIN_SAYS[row.id_change])), (
            f"{row.path}: the table says {row.id_change}, the pinned run {said!r}")
        assert row.path not in PIN_CANNOT, f"{row.path}: the pinned run knows it now — take it off PIN_CANNOT"
    elif how == "ignorant":
        assert undecided or row.path in PIN_CANNOT, (
            f"{row.path}: the table says {row.id_change} and the pinned run does not know the file")
    else:
        assert row.path == "state/update.json", f"{row.path}: {said}"


def test_the_refusals_pinned_here_are_of_rows_the_table_says_to_act_on():
    acting = {r.path for r in ROWS if r.id_change in REFIT_SAYS}
    for name, pinned in (("REFIT_CANNOT", REFIT_CANNOT), ("PIN_CANNOT", PIN_CANNOT)):
        assert set(pinned) <= acting, f"{name}: {sorted(set(pinned) - acting)} is no row the table says to act on"
        assert all(len(why) >= 40 for why in pinned.values()), f"{name}: each with its reason"
    assert READ_FIRST <= acting


@pytest.mark.parametrize("row", [r for r in ROWS if r.id_change == "past"], ids=lambda r: r.path)
def test_what_names_an_id_the_collection_had_is_passed_over_by_both(tmp_path, row):
    """A verb's own journal, what it set aside, the admitted predecessors:
    never swept, never changed. Until stage 4 each verb had its own list of
    them — and the pinned run's had none: it refused a collection once refit
    for `state/refit.json`, which names the id the refit GAVE."""
    rel = _sample(row.path)
    assert refit._skipped(rel, HEX)
    assert pin_run._known(tmp_path, "c", rel, OLD, SID).startswith(pin_run.KEPT)


# ---- the post-condition ------------------------------------------------------------------------

def _folder(tmp_path):
    """Not under a `collections/`: the suite's own walk is not asked."""
    c = tmp_path / "made" / "c"
    for rel in ("state/refit.json", "state/ack.json", "state/calibration.json", f"state/.replaced/{HEX}/codex.json",
                "state/carry.json", "shard/codex.json"):
        p = c / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"names": OLD if rel != "shard/codex.json" else "sha256:" + "cd" * 32}))
    return c.parent


def test_nothing_names_the_old_id_after_but_what_names_it_by_design(tmp_path):
    root = _folder(tmp_path)
    assert change.left(root, "c", OLD) == ["state/ack.json", "state/calibration.json", "state/carry.json"], (
        "the journal and what was set aside name it by design; the rest is a change not whole")
    assert change.left(root, "c", OLD, kept={"state/ack.json"}) == ["state/calibration.json", "state/carry.json"], (
        "an acknowledgement the verb established it may keep")
    assert "state/calibration.json" in change.left(root, "c", OLD, kept={"state/calibration.json"}), (
        "a verb keeps what the table says to keep, nothing else")
    for rel in ("state/calibration.json", "state/carry.json", "state/ack.json"):
        (root / "c" / rel).unlink()
    assert change.left(root, "c", OLD) == []


# ---- the space is an identity too ---------------------------------------------------------------

SPACE = "sha256:" + "5c" * 32
SPACE_ROWS = [r for r in cf.rows() if "space" in r.names]


def test_a_row_naming_the_space_answers_for_a_change_of_space_once():
    """A row that names the id and the space answers with the id's word (a
    change of space is a change of id); a row that names the space alone has
    no other answer and says it; `space_change` is written only where it is
    not the id's word."""
    assert len(SPACE_ROWS) >= 20
    for r in cf.rows():
        if r.space_change is not None:
            assert "space" in r.names, f"{r.path}: space_change on a row that names no space"
            assert r.space_change in cf.ID_CHANGES, f"{r.path}: {r.space_change!r}"
            assert r.space_change != r.id_change, f"{r.path}: the id's word, said twice"
            assert r.space_change_why and len(r.space_change_why) >= 20, f"{r.path}: why, in words"
        if "space" in r.names:
            assert r.space_change is not None or r.id_change is not None, (
                f"{r.path} names the space and no id and does not say what a change of space does with it")
            word, why = change.space_word(_sample(r.path))
            assert word == (r.space_change or r.id_change) and why, r.path
    assert sorted(r.path for r in SPACE_ROWS if r.space_change) == ["lance/", "shard/calibration/"], (
        "the rows that name the space and no id; a new one says its word with it")
    assert change.space_word("state/published/2026-11.json") == (None, ""), "a row that names no space"
    assert change.space_word("state/nobody-wrote-this.json") == (None, "")


def _spaced(tmp_path):
    c = tmp_path / "made" / "c"
    both = json.dumps({"id": OLD, "space_id": SPACE})
    for rel, body in (
            ("shard/codex.json", json.dumps({"id": "sha256:" + "cd" * 32})),
            ("shard/calibration/x.sig.json", json.dumps({"space_id": SPACE})),      # keep: made for that space
            ("state/calibration/document-5a.json", json.dumps({"space_id": SPACE})),   # retire
            ("state/calibration.json", json.dumps({"space_id": SPACE})),            # retire
            (f"state/.replaced/{HEX}/state/calibration.json", both),               # past
            ("state/refit.json", both),                                            # past
            ("state/carry.json", json.dumps({"id": OLD})),                         # the id alone
            ("shard/records/part.jsonl.zst", SPACE),                               # not read
            ("state/manifest.sqlite", both)):                                      # not read
        p = c / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    return c.parent


def test_the_sweep_reads_each_file_once_for_every_identity_asked(tmp_path, monkeypatch):
    root = _spaced(tmp_path)
    opened: list[str] = []
    real = open

    def counting(path, mode="r", *a, **k):
        if "b" in mode and str(path).startswith(str(root)):
            opened.append(str(path))
        return real(path, mode, *a, **k)
    monkeypatch.setattr("builtins.open", counting)
    hits, skipped = change.naming(root, "c", [OLD, SPACE], with_skipped=True)
    monkeypatch.undo()
    assert hits[OLD] == [f"state/.replaced/{HEX}/state/calibration.json", "state/carry.json", "state/refit.json"]
    assert hits[SPACE] == ["shard/calibration/x.sig.json", f"state/.replaced/{HEX}/state/calibration.json",
                           "state/calibration.json", "state/calibration/document-5a.json", "state/refit.json"]
    assert len(opened) == len(set(opened)) == 7, "one read a file, whatever the number of identities"
    assert skipped == {"SQLite databases (the manifest's control and coverage read apart)": 1,
                       "record parts and figures containers": 1}
    assert change.naming(root, "c", []) == {} and change.naming(root, "absent", [OLD]) == {OLD: []}


def test_a_match_across_two_pieces_is_found_for_each_identity(tmp_path, monkeypatch):
    root = _spaced(tmp_path)
    monkeypatch.setattr(change, "PIECE", 7)          # every identity straddles pieces
    hits = change.naming(root, "c", [OLD, SPACE])
    assert "state/refit.json" in hits[OLD] and "state/refit.json" in hits[SPACE]
    assert hits[SPACE].count("state/calibration.json") == 1


def test_a_file_that_cannot_be_read_is_never_nothing_names_it(tmp_path, monkeypatch):
    from app.hold.codex import CodexError
    root = _spaced(tmp_path)
    real = open

    def failing(path, mode="r", *a, **k):
        if str(path).endswith("state/calibration.json") and "b" in mode:
            raise PermissionError(13, "denied")
        return real(path, mode, *a, **k)
    monkeypatch.setattr("builtins.open", failing)
    with pytest.raises(change.Unreadable) as e:
        change.naming(root, "c", [SPACE])
    assert isinstance(e.value, CodexError) and "could not be read" in str(e.value) \
        and "is not known" in str(e.value) and e.value.path.name == "calibration.json"
    with pytest.raises(pin_run.PinRefused, match="could not be read"):
        pin_run._sweep(root, "c", SPACE)             # the pinned run says it in its own words


def test_nothing_names_the_old_space_after_but_what_names_it_by_design_or_was_made_for_it(tmp_path):
    root = _spaced(tmp_path)
    assert change.left_space(root, "c", SPACE) == ["state/calibration.json", "state/calibration/document-5a.json"], (
        "the signed calibration statement names the space it was made for, the journal and what was set aside "
        "name it by design; a gate statement of the old space is a change not whole")
    assert change.whole(root, "c", old_id=OLD, old_space=SPACE) == {
        OLD: ["state/carry.json"], SPACE: ["state/calibration.json", "state/calibration/document-5a.json"]}
    assert change.whole(root, "c", old_id=OLD) == {OLD: ["state/carry.json"]}, "a change that keeps the space"
    for rel in ("state/calibration.json", "state/calibration/document-5a.json", "state/carry.json"):
        (root / "c" / rel).unlink()
    assert change.left_space(root, "c", SPACE) == []
    assert change.whole(root, "c", old_id=OLD, old_space=SPACE) == {OLD: [], SPACE: []}


def test_the_refit_answers_for_the_space_as_the_table_says_or_refuses():
    """`refit.space_disposition` on every row that names the space: a `keep`
    row kept, a `retire` row set aside, a directory set aside whole as for
    the id, anything else refused in words — never acted on otherwise."""
    for r in SPACE_ROWS:
        rel = _sample(r.path)
        if rel.split("/")[0] not in ("shard", "state"):
            continue                                 # never swept: the vector table, the text index
        word = change.space_word(rel)[0]
        try:
            what, said = refit.space_disposition(rel, SPACE)
        except refit.RefitRefused as e:
            assert word not in (change.KEEP, change.RETIRE) and refit._whole_of(rel) is None, (r.path, str(e))
            assert "names the old space" in str(e) and "does not know what to do with it" in str(e)
            continue
        if refit._whole_of(rel):
            assert what == refit.SET_ASIDE
        else:
            assert (word, what) in ((change.KEEP, refit.KEPT), (change.RETIRE, refit.SET_ASIDE)), (r.path, what)
        assert said


# ---- two changes at once -----------------------------------------------------------------------

def test_a_change_begun_and_not_finished_is_said_to_every_other_verb(tmp_path):
    root = _folder(tmp_path)
    state = root / "c" / "state"
    (state / "refit.json").write_text(json.dumps({"done": True, "to": OLD, "steps": {}}))
    assert change.under_way(root, "c") == [], "a refit done is no change under way"
    (state / "refit.json").write_text(json.dumps({"to": OLD, "steps": {}}))
    said = change.under_way(root, "c")
    assert len(said) == 1 and "a refit is under way" in said[0]
    assert change.under_way(root, "c", but="refit") == [], "its own journal is the refit's to resume"
    (state / "refit.json").write_text(json.dumps({"done": True, "to": OLD, "steps": {}}))
    (state / "rename.json").write_text("[]")
    said = change.under_way(root, "c")
    assert len(said) == 1 and "a rename is under way" in said[0]
    assert change.under_way(root, "c", but="rename") == []
    (state / "refit-target.json").write_text("{}")
    assert len(change.under_way(root, "c", but="rename")) == 1, "its target's refit, for an annotations collection"
