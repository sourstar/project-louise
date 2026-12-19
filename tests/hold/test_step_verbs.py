"""EVERY KIND OF PLAN AGAINST THE SAME POST-CONDITIONS
(docs/notes/architecture-layout.md §5.2: "every check passes, nothing names
the old id, no file is unclaimed").

THE ONE STEP (app/hold/step.py) asks each verb what the verb HANDS it: a
verb that hands no `Was` and no `ids` is asked nothing by identity. So each
kind of plan is run here to its end and asked again FROM OUTSIDE THE FRAME,
from what was held before it and what is held after — no verb's own list:

  the frame     the verb's plan went through `step.run` and ended
  no journal    no collection it ends with reads as a change under way
                (`change.under_way`): a journal its `close` leaves reading
                as open refuses every later verb
  whole         nothing its marks say is missing (`change.broken`)
  inside        after a change in place, no file of a collection still
                held names an id or a space one of them had and has no
                more — but the rows the table says name one by design, or
                keep (app/collection_files.toml). Every collection: the
                ones that refer to it are re-keyed with it
  outside       nothing names a name that is gone, nor an id that changed
                under a name still held (app/collection_refs.toml)
  unclaimed     the walk at the end of every test (tests/conftest.py)

NOT ONE FIXTURE: the verbs' own preconditions exclude each other — a pinned
run refuses a collection anything was published from, a refit asks for one
with its snapshots, a weights refit for a family on real weight files — so
each runs on the fixture its own tests use. The post-conditions are the one
function below. A verb put on the frame tomorrow fails
`test_every_verb_on_the_frame_is_run_here` until it has its row.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.hold import change, collection as col, step
from tests.hold.conftest import KEY
from tests.hold.test_collection_recreate import SWAP_WAITS, _new, _new_recipe, held, steps  # noqa: F401
from tests.hold.test_refit_offline import FIT, _refit, held_gb, signer, words  # noqa: F401
from tests.hold.test_rename import node  # noqa: F401
from tests.hold.test_reweigh import _refit_weights, nemo  # noqa: F401


def _held(root: Path) -> dict[str, tuple[str, str]]:
    """{name: (id, space)} of every collection under `root`."""
    out = {}
    for d in sorted(Path(root).iterdir()):
        if d.is_dir() and (d / "shard" / "codex.json").exists():
            c = col.read(root, d.name)
            out[d.name] = (c.collection_id, c.space_id)
    return out


@pytest.fixture
def wikidata_keyed(monkeypatch):
    """tests/hold/test_pin_run.py's own setting (`_keyed`, autouse there)."""
    from app.bundles import keys as node_keys
    from app.plugins.wikidata import chunker, entities, pack
    from tests.hold import wikidata_runs as wr
    wr.register_tokenizer()
    monkeypatch.setattr(node_keys, "load_signing_key", lambda *a, **k: KEY)
    monkeypatch.setattr("app.store.config.CACHE_DIR", None)
    pack.reset_caches()
    entities.reset()
    yield
    chunker._tokenizers.pop(wr.TOKENIZER, None)
    pack.reset_caches()
    entities.reset()


# -- each verb on the fixture its own tests use: (root, the verb to its end) --

def _rename(request):
    from app.hold import rename as rn
    _tmp, root, _cfg, _codex = request.getfixturevalue("node")
    return root, lambda: rn.rename(root, "old", "new")


def _forget(request):
    from app.hold import forget as forget_mod
    _tmp, root, _cfg, _codex = request.getfixturevalue("node")
    return root, lambda: forget_mod.forget(root, "old")


def _swap(request):
    from app.hold import forget as forget_mod
    root, _old, _chunks = request.getfixturevalue("held")
    request.getfixturevalue("steps")
    recipe_path = _new_recipe(request.getfixturevalue("tmp_path"))
    assert _new(root, recipe_path) == SWAP_WAITS

    def do():
        forget_mod.forget(root, "old")              # the operator's, between the make and the swap
        assert _new(root, recipe_path) == 0
    return root, do


def _layers(request):
    root, _old, _held_rows, _ed = request.getfixturevalue("held_gb")

    def do():
        assert _refit(root, *FIT) == 0
    return root, do


def _weights(request):
    f = request.getfixturevalue("nemo")

    def do():
        assert _refit_weights(f, "--label", "Nemo 3.5.1") == 0
    return f["root"], do


def _pin(request):
    from app.surfaces import louise
    from tests.hold import test_pin_run as tp
    request.getfixturevalue("wikidata_keyed")
    request.getfixturevalue("isolated_config")
    root, _corpus = tp._recreate(*(request.getfixturevalue(x) for x in ("data_dir", "config_dir", "tmp_path",
                                                                       "monkeypatch", "capsys")), corrected=False)

    def do():
        assert louise.main(["dev", "pin-run", tp.NAME, "--root", str(root), "--yes"]) == 0
    return root, do


#: verb → (its fixture and call, the word its changed ids are read back by outside)
VERBS = {"rename": (_rename, "id_change"), "forget": (_forget, "id_change"), "swap": (_swap, "successor"),
         "refit": (_layers, "id_change"), "refit-weights": (_weights, "id_change"), "pin-run": (_pin, "id_change")}


def _stays(rel: str, old: str, spaces: set[str]) -> bool:
    """May the file at `rel` name `old` after the verb, by its row?"""
    if change.by_design(rel) or change.word(rel)[0] == change.KEEP:
        return True
    return old in spaces and change.space_word(rel)[0] in (change.PAST, change.KEEP)


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_every_kind_of_plan_ends_on_the_same_post_conditions(verb, request, monkeypatch):
    setup, ids_word = VERBS[verb]
    root, do = setup(request)
    ended: list[step.Plan] = []
    real = step.run

    def run(plan, **kw):
        out = real(plan, **kw)
        ended.append(plan)
        return out
    monkeypatch.setattr(step, "run", run)
    before = _held(root)
    broken_before = {kind for n in before for kind in change.broken(root, n, every_group=True)}

    do()

    after = _held(root)
    assert verb in [p.verb for p in ended], f"{verb} never ended a plan of the one step: {[p.verb for p in ended]}"
    assert after != before, "the verb changed what is held"
    # no journal, and whole
    for name in after:
        assert change.under_way(root, name) == [], f"{verb}: {name} still reads as a change under way"
        left = {k: v for k, v in change.broken(root, name, every_group=True).items() if k not in broken_before}
        assert not left, f"{verb}: {name}: {left}"
    # inside: no collection still held names an id or a space one of them HAD and has no more, changed in place
    # (a successor's folder names its predecessor by design: the carry's `from`, state/predecessors.json)
    moved = {before[n][0]: after[n][0] for n in before if n in after and before[n][0] != after[n][0]}
    spaces = {before[n][1] for n in before if n in after and before[n][1] != after[n][1]} - set(moved)
    if ids_word == "id_change":
        for name in after:
            for old, rels in change.naming(root, name, [*sorted(moved), *sorted(spaces)]).items():
                still = [rel for rel in rels if not _stays(rel, old, spaces)]
                assert not still, \
                    f"{verb}: {name} still names {'the space ' if old in spaces else ''}{old[:23]}…: {still}"
    # outside: a name that is gone, an id that changed under a name still held
    for name in set(before) - set(after):
        word = "rename" if before[name][0] in {i for i, _ in after.values()} else "forget"
        assert change.outside_named(root, name, word) == [], f"{verb}: {name} ({word})"
    assert change.outside_left(root, moved, word=ids_word) == [], verb
    assert bool(moved) == (verb not in ("rename", "forget")), "an id changed under a name, or the verb names none"


def test_every_verb_on_the_frame_is_run_here():
    """The verbs that hand `step.run` a plan are the rows above, and nothing
    in app/ goes around the frame to `change.holding`."""
    app = Path(step.__file__).resolve().parents[1]
    found: set[str] = set()
    around: list[str] = []
    for p in sorted(app.rglob("*.py")):
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"step\.Plan\(\s*verb=\"([a-z-]+)\"", text):
            found.add(m.group(1))
        if p.name not in ("step.py", "change.py") and re.search(r"change\.holding\(", text):
            around.append(str(p.relative_to(app)))
    assert found == set(VERBS), f"on the frame {sorted(found)}, run here {sorted(VERBS)}"
    assert set(step.OWN.values()) <= found and set(step.OWN) - {"swap"} <= found | {"target"}
    assert not around, f"`change.holding` asked outside the one step: {around}"
