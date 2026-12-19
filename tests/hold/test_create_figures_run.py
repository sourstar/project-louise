"""`create` embeds a figures space's figure set with the figure load, and holds
its runs to `space.figures.engine` and the figure load's weights; `new` reads
that engine from the node's figure load where the recipe states none
(docs/notes/figure-embeddings.md step 7; 09 §9.12; G5 of
docs/notes/v5-migration.md). Before 2026-12-13 a recipe with `[space.figures]`
could not be created by the command at all: no figure run was passed."""
import copy

import pytest

from app.engines import embeddings, run_check
from app.surfaces import louise
from app.node import node_create
from app.bundles import keys as node_keys
from app.hold import codex as cx
from app.hold.codex import CodexError
from tests.hold.conftest import KEY, PLATFORM, WEIGHTS, fake_embed
from tests.hold.test_calibration_figures import FIGURE_ENGINE, PROJECTOR, fake_embed_figures, figure_recipe
from tests.hold.test_create_engine_check import URL, a_run

FIGURE_WEIGHTS = cx.digest(cx.canonical_json({"${WEIGHTS}": WEIGHTS, "${WEIGHTS:MMProj}": PROJECTOR}))


def _recipe() -> dict:
    r = figure_recipe()
    r["space"]["query"] = {"encoder": None, "instruction": None}
    return r


def _create(tmp_path, monkeypatch, text_run, figure_run):
    seen: dict = {}

    def embed_calibration(recipe, texts, *, runs=None, **kw):
        if runs is not None:
            runs.add(text_run.run_id)
        return fake_embed(texts)

    def embed_figures(images, *, recipe, runs=None, **kw):
        seen.setdefault("models", []).append(recipe.model)
        seen.setdefault("count", 0)
        seen["count"] += len(images)
        if runs is not None:
            runs.add(figure_run.run_id)
        # each figure's vector a function of its PNG, as the run's would be
        import hashlib
        import numpy as np
        return [np.random.default_rng(int.from_bytes(hashlib.sha256(i.png).digest()[:8], "little"))
                .standard_normal(768).astype("float32").tolist() for i in images]

    runs = {text_run.run_id: text_run, figure_run.run_id: figure_run}
    monkeypatch.setattr(embeddings, "embed_calibration", embed_calibration)
    monkeypatch.setattr(embeddings, "embed_figures", embed_figures)
    monkeypatch.setattr(run_check, "describe_run", lambda recipe, rid, **kw: runs.get(rid))
    monkeypatch.setattr(node_keys, "load_signing_key", lambda *a, **k: KEY)
    return seen, lambda: node_create.create_from(tmp_path, "gutenberg", _recipe(), platform_image=PLATFORM,
                                            encoder=URL, api="vega", embed_model="vega-m",
                                            name="figured")


def test_create_embeds_the_figure_set_with_the_figure_load(tmp_path, monkeypatch):
    seen, create = _create(tmp_path, monkeypatch, a_run(),
                           a_run(engine=FIGURE_ENGINE, weights=FIGURE_WEIGHTS))
    codex, held = create()
    assert set(seen["models"]) == {"vega-m-figures"} and seen["count"] == 32
    fi = codex.space.figures
    assert codex.version == 16 and fi.projector == PROJECTOR and fi.calibration["vectors"].startswith("sha256:")
    assert held.is_file()


@pytest.mark.parametrize("what,run", [
    ("engine", a_run(engine={**FIGURE_ENGINE, "build": "b1"}, weights=FIGURE_WEIGHTS)),
    ("weights", a_run(engine=FIGURE_ENGINE, weights=WEIGHTS)),
])
def test_a_figure_reference_from_another_run_is_refused_before_anything_is_written(
        tmp_path, monkeypatch, what, run):
    _seen, create = _create(tmp_path, monkeypatch, a_run(), run)
    with pytest.raises(CodexError, match=f"figure set has {what}"):
        create()
    assert not (tmp_path / "figured").exists() and not (tmp_path / "figured.toml").exists()


def test_a_space_without_figures_asks_no_figure_load():
    from tests.hold.test_template import SPACE
    assert node_create._embed_figures_for_recipe(dict(SPACE), URL, "vega-m", api="vega") is None


def test_new_reads_the_figure_engine_from_the_figure_load(monkeypatch):
    space = copy.deepcopy(_recipe()["space"])
    space["figures"].pop("engine")
    asked = []

    def stated(recipe, **kw):
        asked.append(recipe.model)
        return a_run(engine=FIGURE_ENGINE, weights=FIGURE_WEIGHTS)
    monkeypatch.setattr(run_check, "stated_run", stated)
    assert louise._figures_engine(space, URL, "vega", "vega-m") is True
    assert asked == ["vega-m-figures"] and space["figures"]["engine"] == dict(FIGURE_ENGINE)
    assert louise._figures_engine(space, URL, "vega", "vega-m") is False, "a stated engine stands"


def test_new_refuses_a_figure_load_of_other_files(monkeypatch):
    space = copy.deepcopy(_recipe()["space"])
    space["figures"].pop("engine")
    monkeypatch.setattr(run_check, "stated_run", lambda recipe, **kw: a_run(weights=WEIGHTS))
    with pytest.raises(CodexError, match="figure load"):
        louise._figures_engine(space, URL, "vega", "vega-m")
    assert "engine" not in space["figures"]
