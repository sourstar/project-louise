"""THE DEFAULT ENCODER (02 §2.4, 06 §6.6, 07 §7.8; amended 2026-11-29).

The operator: "Nemotron is the default embedder now", choice A: every new
collection that names no encoder gets Nemotron, with the recipe as
Normattiva runs it, its document prefix included. A creation default only:
a collection file naming no `[encoder]` is still refused at load
(tests/test_no_default_encoder.py)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import tomllib

from app.hold import default_space
from app.hold.codex import CodexError

ROOT = Path(__file__).resolve().parents[2]
ENGINE = {"name": "llama.cpp", "build": "b1", "variant": "sycl", "image": "sha256:" + "11" * 32,
          "args": ["llama-server"], "env": {"GGML_SYCL_ENABLE_DNN": "0"}, "device": "B70"}


@pytest.mark.parametrize("recipe", ["legi-recipe.toml", "eurlex5-recipe.toml", "neuris-recipe.toml"])
def test_the_default_is_the_space_the_legal_collections_run(recipe):
    """Normattiva was made into legi_F's space (`--space-from legi`, case J),
    as NeuRIS and EUR-Lex5 were; met took the same block (and from
    2026-12-15 states none: the default is given it, with its figures side —
    `test_the_museum_recipes_state_no_space`). The default is that block byte
    for byte, the tolerance aside (measured by `new`, never typed)."""
    with open(ROOT / "docs" / "notes" / recipe, "rb") as f:
        space = tomllib.load(f)["space"]
    assert default_space.is_default(space), recipe
    assert default_space.SPACE["document"] == {"instruction": "passage: "}, "its document prefix included"
    assert default_space.SPACE["query"] == {"instruction": "query: "}


def test_the_figures_side_is_the_default_only_as_the_platform_gives_it():
    """D8 (docs/notes/figure-embeddings.md): a space whose records carry
    figures is the default with the platform's figures side, its engine aside
    (the node's figure load); another projector or size is not."""
    import copy as _copy
    block = default_space.space()
    block["figures"] = dict(_copy.deepcopy(default_space.FIGURES), engine=ENGINE)
    assert default_space.is_default(block)
    for key, value in (("projector", "sha256:" + "9e" * 32), ("input", {"max_side": 560})):
        other = _copy.deepcopy(block)
        other["figures"][key] = value
        assert not default_space.is_default(other), key
    assert not default_space.is_default(dict(block, figures="x"))


def test_a_recipe_stating_no_space_takes_it_and_says_so():
    recipe: dict = {"descriptive": {"title": "t"}}
    note = default_space.apply(recipe)
    assert note and "Nemotron" in note and "2026-11-29" in note and "'passage: '" in note
    assert default_space.is_default(recipe["space"])
    recipe["space"]["encoder"]["engine"] = ENGINE
    recipe["space"]["ctx"] = 1
    assert default_space.SPACE["ctx"] == 8191 and "engine" not in default_space.SPACE["encoder"], \
        "a copy: one collection's engine never reaches the next one's default"


def test_a_recipe_space_or_a_copied_space_is_never_replaced_or_merged():
    own = {"space": {"dim": 768}}
    assert default_space.apply(own) is None and own == {"space": {"dim": 768}}, \
        "half a space under another encoder's weights would be neither"
    copied: dict = {}
    assert default_space.apply(copied, space_from="legi_F") is None and "space" not in copied


def test_the_engine_is_the_one_the_nodes_run_of_those_weights_states():
    space = default_space.space()
    stated = SimpleNamespace(weights=space["encoder"]["weights"], engine=ENGINE)
    assert default_space.engine_from_run(space, stated, endpoint="http://enc") is True
    assert space["encoder"]["engine"] == ENGINE
    assert default_space.engine_from_run(space, SimpleNamespace(weights="x", engine={}), endpoint="e") is False, \
        "an engine already there is not replaced"


def test_a_run_of_other_weights_is_refused():
    space = default_space.space()
    stated = SimpleNamespace(weights="sha256:" + "4b" * 32, engine=ENGINE)
    with pytest.raises(CodexError, match="runs weights sha256:4b.*Nemotron"):
        default_space.engine_from_run(space, stated, endpoint="http://enc (vega-bge-m3)")
    assert "engine" not in space["encoder"]


def test_plain_create_refuses_the_default_naming_the_workflow_that_measures_it():
    with pytest.raises(CodexError, match="default encoder, Nemotron.*louise hold collection new"):
        default_space.refuse_create({"descriptive": {}})
    default_space.refuse_create({"space": {"dim": 768}})          # the recipe's own: create's to judge
    default_space.refuse_create({}, space_from="legi_F")           # a copy: case E's


def test_the_command_refuses_it_before_anything_is_asked_or_written(tmp_path, monkeypatch):
    from app.node import node_create
    monkeypatch.setenv("LOUISE_PLATFORM_IMAGE", "sha256:" + "9a" * 32)
    monkeypatch.setattr(node_create, "_embed_for_recipe", lambda *a, **k: pytest.fail("nothing is embedded"))
    with pytest.raises(CodexError, match="default encoder, Nemotron"):
        node_create.create_from(tmp_path, "gutenberg", {"descriptive": {}}, encoder="http://enc:1/upstream/m")
    assert not any(tmp_path.iterdir()), "nothing written"


# ---- D8: the figures side where the records carry figures -------------------

def test_records_without_figures_take_the_text_space_alone():
    for recipe in ({}, {"record_line": 1}):
        note = default_space.apply(recipe)
        assert note and "figures" not in note
        assert recipe["space"] == default_space.SPACE, "byte-identical for a plugin carrying no figures"


@pytest.mark.parametrize("line", [2, 3])
def test_records_carrying_figures_take_the_platforms_figures_side_and_say_so(line):
    """D8 (docs/notes/figure-embeddings.md): `new` gives a line-2 or line-3
    recipe stating no [space] the default AND the platform's figures side —
    nothing to type (RULE 2), and the line it says names the side."""
    recipe: dict = {"record_line": line}
    note = default_space.apply(recipe)
    assert note and "figures side" in note and default_space.FIGURES["projector"][:23] in note
    assert recipe["space"]["figures"] == default_space.FIGURES
    assert default_space.is_default(recipe["space"]), "still the default (D8)"
    recipe["space"]["figures"]["engine"] = ENGINE
    recipe["space"]["figures"]["calibration"]["set"] = "x"
    assert "engine" not in default_space.FIGURES and default_space.FIGURES["calibration"]["set"] != "x", \
        "a copy: one collection's figure engine never reaches the next one's default"


def test_a_recipe_stating_its_space_gets_no_figures_side_added():
    own = {"record_line": 3, "space": {"dim": 768}}
    assert default_space.apply(own) is None and own["space"] == {"dim": 768}
    copied: dict = {"record_line": 3}
    assert default_space.apply(copied, space_from="met") is None and "space" not in copied


@pytest.mark.parametrize("recipe", ["met-recipe.toml", "louvre-recipe.toml"])
def test_the_museum_recipes_state_no_space_and_take_the_default_with_its_figures_side(recipe):
    """Their records carry figures (line 3) and they state no [space]: `new`
    gives each the default and the platform's figures side, typed nowhere
    (RULE 2, D8)."""
    with open(ROOT / "docs" / "notes" / recipe, "rb") as f:
        r = tomllib.load(f)
    assert "space" not in r and r["record_line"] == 3
    assert "figures side" in (default_space.apply(r) or "")
    assert r["space"]["figures"] == default_space.FIGURES and default_space.is_default(r["space"])


def test_an_own_nemotron_space_whose_records_carry_figures_gets_the_figures_side():
    """The operator, 2026-12-17: "it shall be part of the collections'
    default template" — EUR-Lex's recipe states its own space (the legal
    one, Nemotron's weights) and carries figures."""
    from app.hold import default_space
    own = {"record_line": 3, "space": default_space.space()}
    line = default_space.add_figures(own)
    assert line and "figures side added" in line
    assert own["space"]["figures"] == default_space.FIGURES
    stated = {"record_line": 3, "space": {**default_space.space(), "figures": {"projector": "x"}}}
    assert default_space.add_figures(stated) is None and stated["space"]["figures"] == {"projector": "x"}
    other = {"record_line": 2, "space": {**default_space.space(), "encoder": {"weights": "sha256:qwen"}}}
    assert default_space.add_figures(other) is None and "figures" not in other["space"]
    plain = {"record_line": 1, "space": default_space.space()}
    assert default_space.add_figures(plain) is None and "figures" not in plain["space"]
    assert default_space.add_figures({"record_line": 3}) is None


def test_new_gives_an_own_space_the_figures_side_without_calling_it_defaulted():
    from app.surfaces import louise
    from app.hold import default_space
    said = []
    own = {"record_line": 3, "space": default_space.space()}
    assert louise._default_space(own, say=said.append) is False, \
        "its text engine is the recipe's own: only the figures engine is determined"
    assert "figures" in own["space"] and said and "figures side added" in said[0]
