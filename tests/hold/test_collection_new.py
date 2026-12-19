"""`hold collection new`: a new collection, one workflow, every input from
the recipe (operator, 2026-11-06: "A mess up in a collection embedding is
the most severe flaw we can have, this is not acceptable. I expected that a
clear workflow for the creation of a new collection had been implemented").

The steps' own machinery is tested where it lives (calibrate, create,
cpu-reference, the gate); here, that `new` feeds them the recipe's inputs
and nothing else, holds each step to the one before, and stops at the
first that fails."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.surfaces import louise
from app.engines import run_check
from app.node import node_create
from app.hold import calibrate as calib
from app.hold import collection as col
from app.hold import workflow as wf

WEIGHTS = "sha256:" + "ab" * 32
SET = "sha256:" + "5e" * 32
ENGINE = {"name": "localai/llama-cpp", "image": "sha256:" + "11" * 32}


def _recipe(tmp_path, **space_over) -> str:
    space = {"encoder": {"weights": WEIGHTS, "engine": ENGINE}, "ctx": 8191, "cut": "tokens",
             "document": {"instruction": "passage: "}, "calibration": {"set": SET},
             "query": {"instruction": "query: "}}
    space.update(space_over)
    p = tmp_path / "recipe.json"
    p.write_text(json.dumps({"space": space}), encoding="utf-8")
    return str(p)


@pytest.fixture
def steps(monkeypatch, tmp_path):
    """Every step stood in for, recording what it was given."""
    seen: dict = {"order": []}

    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "9a" * 32)
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    monkeypatch.setattr(col, "dry_codex", lambda plugin, recipe, **kw: _codex(**recipe["space"]))
    monkeypatch.setattr(calib, "load_set", lambda set_id: (set_id, ["t1", "t2"]))
    monkeypatch.setattr(louise.cx, "engine_from_dict", lambda d, where: SimpleNamespace(engine_id="e", **d)
                        if isinstance(d, dict) else d)

    def stated_run(recipe, probe_item=None):
        if recipe.model.endswith("-cpu"):
            seen["twin"] = recipe
            return SimpleNamespace(driver=seen.get("driver", "cpu"), weights=seen.get("twin_weights", WEIGHTS),
                                   engine=dict(ENGINE), run_id="sha256:run-twin")
        seen["card"] = recipe
        return SimpleNamespace(driver="sycl", weights=seen.get("card_weights", WEIGHTS), engine=dict(ENGINE),
                               run_id=seen.get("card_run", "sha256:run-card"))
    monkeypatch.setattr(run_check, "stated_run", stated_run)

    def http_embed(ctx, *, document_instruction=None, set_id=None, cut="characters"):
        seen["calibrate"] = {"ctx": ctx, "instruction": document_instruction, "set": set_id, "cut": cut}
        return lambda ep, texts: None
    monkeypatch.setattr(calib, "http_embed", http_embed)

    def measure(reference, against, *, set_id, texts, embed):
        seen["order"].append("calibrate")
        seen["endpoints"] = (reference, against)
        return {"tolerance": seen.get("measured", "0.999995"), "set": set_id,
                "reference": {"runs": [seen.get("card_run", "sha256:run-card")]}}
    monkeypatch.setattr(calib, "measure", measure)

    def create_from(root, plugin, recipe, **kw):
        seen["order"].append("create")
        seen["created"] = (plugin, recipe, kw)
        (root / "wd" / "state").mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(collection_id="sha256:" + "cc" * 32), root / "wd.toml"
    monkeypatch.setattr(node_create, "create_from", create_from)
    monkeypatch.setattr(col, "name_of", lambda root, ref: "wd")

    def cpu_reference(a):
        seen["order"].append("cpu-reference")
        seen["cpu_args"] = a
        return seen.get("cpu_rc", 0)
    monkeypatch.setattr(louise, "cmd_embedder_cpu_reference", cpu_reference)

    def gate(a):
        seen["order"].append("gate")
        return seen.get("gate_rc", 0)
    monkeypatch.setattr(louise, "cmd_embedder_check", gate)
    return seen


def _codex(*, encoder=None, ctx=8191, cut="characters", document=None, calibration=None, tolerance=None,
           layers="one", **_):
    """A Codex as `new` reads it: its space, and a `space_id` that moves with
    what is inside it (02 §2.4) and not with the tolerance or calibration."""
    encoder = encoder or {"weights": WEIGHTS, "engine": ENGINE}
    engine = SimpleNamespace(engine_id="engine:" + json.dumps(encoder["engine"], sort_keys=True))
    sp = SimpleNamespace(ctx=ctx, cut=cut, document_instruction=(document or {}).get("instruction"),
                         calibration=SimpleNamespace(set=(calibration or {}).get("set", SET)),
                         tolerance=tolerance, encoder=SimpleNamespace(weights=encoder["weights"], engine=engine))
    sid = "sha256:" + json.dumps([encoder["weights"], ctx, cut, sp.document_instruction, layers])
    return SimpleNamespace(space=sp, space_id=sid, collection_id="sha256:" + "dd" * 32)


def _new(tmp_path, recipe, *extra):
    """`new` with the test's recipe; `--name wd` unless `extra` gives the name."""
    return louise.main(["hold", "collection", "new", "wikidata", "--root", str(tmp_path), "--recipe", recipe,
                        "--encoder", "http://localai:8080", "--api", "vega", "--embed-model", "vega-nemo",
                        "--cpu-model", "vega-nemo-cpu", *(extra or ("--name", "wd"))])


def test_every_input_comes_from_the_recipe_and_the_steps_run_in_order(tmp_path, steps):
    """The calibration is measured at the recipe's ctx, cut, document
    instruction and set: the inputs the gate sends (2026-11-06: by
    characters, for a space that cuts by tokens)."""
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert steps["calibrate"] == {"ctx": 8191, "instruction": "passage: ", "set": SET, "cut": "tokens"}
    assert (steps["twin"].model, steps["twin"].cut, steps["twin"].ctx) == ("vega-nemo-cpu", "tokens", 8191)
    reference, against = steps["endpoints"]
    assert (reference.model, reference.weights, against[0].model) == ("vega-nemo", WEIGHTS, "vega-nemo-cpu")
    assert steps["order"] == ["calibrate", "create", "cpu-reference", "gate"]
    assert steps["created"][1]["space"]["tolerance"] == "0.999995", "the measured tolerance, into create"
    assert steps["cpu_args"].model == "vega-nemo-cpu" and not steps["cpu_args"].again, \
        "the node's reference, inherited where held (the command resolves it), never recomputed"
    kept = json.loads((tmp_path / "wd" / "state" / "calibration.json").read_text())
    assert (kept["tolerance"], kept["ctx"], kept["cut"], kept["instruction"]) == ("0.999995", 8191, "tokens",
                                                                                  "passage: ")


def test_a_tolerance_the_recipe_states_must_be_the_measured_one(tmp_path, steps):
    assert _new(tmp_path, _recipe(tmp_path, tolerance="0.9999")) == 2
    assert "create" not in steps["order"], "refused before anything is made"
    assert _new(tmp_path, _recipe(tmp_path, tolerance="0.999995")) == 0


def test_a_twin_that_is_not_the_cpu_or_not_the_weights_is_refused(tmp_path, steps):
    for key, value in (("driver", "sycl"), ("twin_weights", "sha256:" + "cd" * 32)):
        steps.pop("driver", None), steps.pop("twin_weights", None)
        steps[key] = value
        assert _new(tmp_path, _recipe(tmp_path)) == 2
        assert "calibrate" not in steps["order"]


def test_a_failed_step_stops_the_workflow_and_the_gate_decides_the_exit(tmp_path, steps):
    steps["cpu_rc"] = 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1
    assert "gate" not in steps["order"]
    steps["order"].clear()
    steps["cpu_rc"], steps["gate_rc"] = 0, 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1


def test_a_collection_already_made_is_held_to_the_recipe_by_space_id(tmp_path, steps, monkeypatch, capsys):
    """By `space_id`, its engine and its calibration set — not five fields
    (the review of 2026-11-06: engine, dim, dtype, pooling and the layers
    went unchecked)."""
    held = {"document": {"instruction": "passage: "}, "tolerance": "0.999995"}
    monkeypatch.setattr(col, "resolve", lambda root, name: ("wd", _codex(cut="characters", **held)))
    assert _new(tmp_path, _recipe(tmp_path), "--name", "wd") == 2
    assert steps["order"] == [], "refused before any measurement"
    assert "cut 'characters', the recipe's 'tokens'" in capsys.readouterr().err
    monkeypatch.setattr(col, "resolve", lambda root, name: ("wd", _codex(cut="tokens", **held)))
    assert _new(tmp_path, _recipe(tmp_path), "--name", "wd") == 0
    assert steps["order"] == ["calibrate", "cpu-reference", "gate"], "kept, not created again"
    for other, says in (({"encoder": {"weights": "sha256:" + "ef" * 32, "engine": ENGINE}}, "encoder weights"),
                        ({"encoder": {"weights": WEIGHTS, "engine": {**ENGINE, "image": "sha256:" + "22" * 32}}},
                         "engine"),
                        ({"layers": "two"}, "its layers or cleaning"),
                        ({"calibration": {"set": "sha256:" + "77" * 32}}, "calibration set")):
        monkeypatch.setattr(col, "resolve", lambda root, name, other=other: ("wd", _codex(cut="tokens", **held, **other)))
        steps["order"].clear()
        assert _new(tmp_path, _recipe(tmp_path), "--name", "wd") == 2, other
        assert steps["order"] == [] and says in capsys.readouterr().err, other


def test_an_existing_collection_of_another_tolerance_is_refused_after_the_measurement(tmp_path, steps,
                                                                                     monkeypatch):
    monkeypatch.setattr(col, "resolve", lambda root, name: ("wd", _codex(
        cut="tokens", document={"instruction": "passage: "}, tolerance="0.99999")))
    assert _new(tmp_path, _recipe(tmp_path)) == 2
    assert steps["order"] == ["calibrate"], "measured, then refused: not changed in place"


def test_a_question_encoder_is_case_b_and_refused_before_anything_is_asked(tmp_path, steps, capsys):
    """Any `space.query.encoder`, its weights the document side's or not:
    `create` would need the question side's reference, after the card had
    measured (the review of 2026-11-06). Case B is phase 3."""
    for weights in (WEIGHTS, "sha256:" + "ef" * 32):
        recipe = _recipe(tmp_path, query={"instruction": "query: ", "encoder": {"weights": weights}})
        assert _new(tmp_path, recipe) == 2
        assert "case B" in capsys.readouterr().err
    assert steps["order"] == [] and "twin" not in steps, "not even the twin was asked"


def test_a_stopped_run_resumes_and_a_done_calibration_is_checked_not_redone(tmp_path, steps):
    steps["cpu_rc"] = 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1
    kept = json.loads(wf.progress_path("wd").read_text())
    assert kept["case"] == "A" and set(kept["steps"]) == {"calibrate", "tolerance", "make"}, \
        "kept after each step's own effect; cpu-reference failed, not kept"
    steps["order"].clear()
    steps["cpu_rc"] = 0
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert steps["order"] == ["create", "cpu-reference", "gate"], "the card states the calibrated run: kept"
    assert steps["card"].model == "vega-nemo" and steps["card"].cut == "tokens"
    steps["order"].clear()
    steps["card_run"] = "sha256:another-run"
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert steps["order"][0] == "calibrate", "another run on the card: measured again"


def test_another_request_under_the_same_name_starts_afresh(tmp_path, steps, capsys):
    steps["cpu_rc"] = 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1
    steps["order"].clear()
    assert _new(tmp_path, _recipe(tmp_path, ctx=4096)) == 1
    assert steps["order"][0] == "calibrate" and "started afresh" in capsys.readouterr().err


def test_a_passed_gate_says_what_would_still_stop_embedding(tmp_path, steps, capsys):
    """RULE 2 (2026-11-06): wikidata was turned on after `new` ended on "the
    gate PASSED" and sat paused on its own for hours, carried over by a
    rename; nothing had said so."""
    from app.store import node_state
    node_state.set_worker_state("running")
    node_state.set_paused("wd", True, by="rename wikidata -> wd")
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    err = capsys.readouterr().err
    assert "wd: the gate PASSED; embedding stays off until the operator turns it on" in err
    assert "wd: turned on, it still embeds nothing until this is lifted:\n" \
           '  wd is paused on its own, by "rename wikidata -> wd"' in err, err
    assert "`louise node resume wd`" in err
    assert 'embed setting is "off"' not in err, "the line above says it"
    steps["gate_rc"] = 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1
    assert "still embeds nothing" not in capsys.readouterr().err, "a failed gate embeds nothing anyway"
    steps["gate_rc"] = 0
    node_state.set_paused("wd", False, by="louise node resume wd")
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert "still embeds nothing" not in capsys.readouterr().err, "nothing stands: nothing said"


def test_the_steps_are_the_workflows_numbered_in_case_as_order(tmp_path, steps, capsys):
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    said = [line.split()[1] for line in capsys.readouterr().err.splitlines() if line[:2] in
            {f"{i}/" for i in range(1, 10)}]
    assert said == list(wf.ordered(wf.case("A")))


def test_a_dry_run_stops_before_calibrate_writes_nothing_and_refuses_as_the_run(tmp_path, steps, capsys):
    """`new --dry-run` (the pilot rule: a dry run before every whole run)."""
    from app.hold import recreate
    recipe = _recipe(tmp_path)
    before = recreate.tree_digest(tmp_path)
    assert _new(tmp_path, recipe, "--name", "wd", "--dry-run") == 0
    assert recreate.tree_digest(tmp_path) == before, "no progress file, no collection directory"
    assert steps["order"] == []
    said = capsys.readouterr().out
    assert f"space_id    {_codex(**json.loads(open(recipe).read())['space']).space_id} (new)" in said
    plan = [line.split()[1] for line in said.splitlines() if line.startswith("    ")]
    assert plan == list(wf.ordered(wf.case("A")))
    assert "3/7 calibrate     would run" in said
    case_b = _recipe(tmp_path, query={"instruction": "query: ", "encoder": {"weights": WEIGHTS}})
    assert _new(tmp_path, case_b, "--name", "wd", "--dry-run") == _new(tmp_path, case_b) == 2
    err = [line for line in capsys.readouterr().err.splitlines() if line.startswith("louise: ")]
    assert len(err) == 2 and err[0] == err[1] and "case B" in err[0]


def test_the_dry_codex_is_the_space_create_makes(tmp_path):
    """`col.dry_codex`, which `new` holds an existing collection to, gives
    the `space_id` and the engine `create` writes."""
    from tests.hold.conftest import KEY, NOW, PLATFORM, fake_embed, fake_query_embed
    from tests.hold.test_template import recipe
    root = tmp_path / "collections"
    root.mkdir()
    made = col.create_from_recipe(root, "gutenberg", recipe(), platform_image=PLATFORM, embed=fake_embed,
                                  embed_query=fake_query_embed, name="g", key=KEY, now=NOW)
    dry = col.dry_codex("gutenberg", recipe(), platform_image=PLATFORM)
    assert dry.space_id == made.space_id
    assert dry.space.encoder.engine.engine_id == made.space.encoder.engine.engine_id
    assert louise._differs_from(made, dry) == []


def test_the_name_is_the_operators_and_is_asked_for(tmp_path, steps):
    """RULE 2: the local name is the one thing only the operator knows."""
    with pytest.raises(SystemExit):
        louise.main(["hold", "collection", "new", "wikidata", "--root", str(tmp_path),
                     "--recipe", _recipe(tmp_path), "--encoder", "http://localai:8080",
                     "--cpu-model", "vega-nemo-cpu"])
    assert steps["order"] == []


# ---- the build area (storage-tiering.md §8, operator 2026-11-07) ----

def _new_at(root, recipe, *extra):
    return louise.main(["hold", "collection", "new", "wikidata", "--root", str(root), "--recipe", recipe,
                        "--encoder", "http://localai:8080", "--api", "vega", "--embed-model", "vega-nemo",
                        "--cpu-model", "vega-nemo-cpu", "--name", "wd", *extra])


def test_with_a_build_area_the_new_collections_table_is_built_there(tmp_path, steps, monkeypatch, capsys):
    """Case A: the table is placed in the build area before the collection's
    file exists, and `new` says how it moves when it takes over."""
    from app.store import config, vector_place
    root = tmp_path / "louise" / "collections"          # the node's own root (LOUISE_ROOT)
    root.mkdir(parents=True)
    build = tmp_path / "ssd3"
    build.mkdir()
    monkeypatch.setattr(config, "BUILD_DIR", build)
    assert _new_at(root, _recipe(tmp_path), "--dry-run") == 0
    assert f"vectors     built in the build area, {build / 'lance' / 'wd'}" in capsys.readouterr().out
    assert not (root / "wd").exists(), "the dry run made nothing"
    assert _new_at(root, _recipe(tmp_path)) == 0
    link = root / "wd" / "lance"
    assert link.is_symlink() and vector_place.physical(link) == build / "lance" / "wd"
    assert "louise hold vectors move wd --to hot" in capsys.readouterr().err


def test_without_a_build_area_the_table_is_beside_the_collection(tmp_path, steps, capsys):
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    assert _new_at(root, _recipe(tmp_path), "--dry-run") == 0
    assert f"vectors     built beside the collection, {root / 'wd' / 'lance'}" in capsys.readouterr().out
    assert _new_at(root, _recipe(tmp_path)) == 0
    assert not (root / "wd" / "lance").is_symlink()


def test_with_a_lance_root_and_no_build_area_the_table_is_made_in_the_root(tmp_path, steps, monkeypatch, capsys):
    """storage-tiering.md §12 (operator, 2026-11-23: "A"): the link into
    the Lance root is placed before the collection's file exists, as the
    build area's is."""
    from app.store import config, vector_place
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    lr = tmp_path / "ssd4-lance"
    lr.mkdir()
    monkeypatch.setattr(config, "LANCE_ROOT", lr)
    assert _new_at(root, _recipe(tmp_path), "--dry-run") == 0
    assert f"vectors     built in the Lance root, {lr / 'wd'}" in capsys.readouterr().out
    assert not (root / "wd").exists() and not (lr / "wd").exists(), "the dry run made nothing"
    assert _new_at(root, _recipe(tmp_path)) == 0
    link = root / "wd" / "lance"
    assert link.is_symlink() and vector_place.physical(link) == lr / "wd"
    assert vector_place.tier(link) == vector_place.HOT, "searched from there: nothing to move"


def test_a_create_that_fails_takes_its_lance_root_placement_back(tmp_path, steps, monkeypatch):
    from app.store import config
    from app.hold.codex import CodexError
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    lr = tmp_path / "ssd4-lance"
    lr.mkdir()
    monkeypatch.setattr(config, "LANCE_ROOT", lr)

    def refused(*a, **k):
        raise CodexError("refused by create")
    monkeypatch.setattr(node_create, "create_from", refused)
    assert _new_at(root, _recipe(tmp_path)) == 2
    assert not (root / "wd").exists() and not (lr / "wd").exists()


def test_a_create_that_fails_takes_its_placement_back(tmp_path, steps, monkeypatch):
    from app.store import config
    from app.hold.codex import CodexError
    root = tmp_path / "louise" / "collections"
    root.mkdir(parents=True)
    build = tmp_path / "ssd3"
    build.mkdir()
    monkeypatch.setattr(config, "BUILD_DIR", build)

    def refused(*a, **k):
        raise CodexError("refused by create")
    monkeypatch.setattr(node_create, "create_from", refused)
    assert _new_at(root, _recipe(tmp_path)) == 2
    assert not (root / "wd").exists() and not (build / "lance" / "wd").exists()


# ---- held off the worker (München, 2026-11-08: legi's gate lost her writer to the worker) ----

def test_the_new_collection_is_paused_from_before_her_file_until_her_gate(tmp_path, steps, monkeypatch):
    from app.store import node_state
    seen = []
    made = node_create.create_from

    def create(root, plugin, recipe, **kw):
        seen.append(("create", "wd" in node_state.paused_collections()))
        return made(root, plugin, recipe, **kw)

    def gate(a):
        seen.append(("gate", "wd" in node_state.paused_collections()))
        return 0
    monkeypatch.setattr(node_create, "create_from", create)
    monkeypatch.setattr(louise, "cmd_embedder_check", gate)
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert seen == [("create", True), ("gate", True)], "no round of the worker can take her writer"
    assert "wd" not in node_state.paused_collections(), "resumed after her gate"


def test_a_failed_gate_resumes_her_too_and_an_operators_pause_stands(tmp_path, steps):
    from app.store import node_state
    steps["gate_rc"] = 1
    assert _new(tmp_path, _recipe(tmp_path)) == 1
    assert "wd" not in node_state.paused_collections()
    node_state.set_paused("wd", True, by="the operator")
    steps["gate_rc"] = 0
    assert _new(tmp_path, _recipe(tmp_path)) == 0
    assert "wd" in node_state.paused_collections(), "a pause `new` did not set is not lifted"


def test_the_worker_holding_her_writer_is_waited_for_a_bounded_time(tmp_path, monkeypatch):
    import time
    from app.store import node_state
    from app.hold import lock as lock_mod
    monkeypatch.setenv("LOUISE_ROOT", str(tmp_path / "louise"))
    root = tmp_path / "collections"
    (root / "wd").mkdir(parents=True)                # its maker made its folder: a lock makes none
    held = lock_mod.take(lock_mod.state_dir(root, "wd"), "wd", "the node (worker)")
    try:
        t0 = time.monotonic()
        assert louise._hold_off_worker(root, "wd", "test", wait_s=0.3) is True
        assert 0.3 <= time.monotonic() - t0 < 5, "waited, and no longer than the bound"
        assert "wd" in node_state.paused_collections()
    finally:
        held.release()
    (root / "x").mkdir()
    other = lock_mod.take(lock_mod.state_dir(root, "x"), "x", "louise hold records build")
    try:
        t0 = time.monotonic()
        louise._hold_off_worker(root, "x", "test", wait_s=30)
        assert time.monotonic() - t0 < 5, "only the worker is waited for: another writer is the gate's refusal"
    finally:
        other.release()


# ---- the default encoder (02 §2.4, amended 2026-11-29) ------------------------

def test_a_recipe_stating_no_space_is_made_in_the_default_one(tmp_path, steps):
    """The operator: "Nemotron is the default embedder now" (choice A). Case A
    measures at its window, cut and document prefix, and its engine is the one
    the card's run of its weights states — determined, never typed."""
    from app.hold import default_space
    nemo = default_space.SPACE["encoder"]["weights"]
    steps.update(card_weights=nemo, twin_weights=nemo)
    p = tmp_path / "bare.json"
    p.write_text("{}", encoding="utf-8")
    assert _new(tmp_path, str(p)) == 0
    assert steps["calibrate"] == {"ctx": 8191, "instruction": "passage: ", "set": default_space.SPACE[
        "calibration"]["set"], "cut": "tokens"}
    made = steps["created"][1]["space"]
    assert made["encoder"]["weights"] == nemo and made["encoder"]["engine"] == ENGINE, "the card's run's engine"
    assert made["tolerance"] == "0.999995", "measured, as any case A"
    assert default_space.is_default(made)


def test_a_default_space_on_a_card_running_other_weights_is_refused(tmp_path, steps):
    from app.hold import default_space
    steps["twin_weights"] = default_space.SPACE["encoder"]["weights"]      # the card is the one that differs
    p = tmp_path / "bare.json"
    p.write_text("{}", encoding="utf-8")
    assert _new(tmp_path, str(p)) == 2
    assert steps["order"] == [], "refused before anything is measured or made"
