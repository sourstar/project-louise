"""docs/notes/met-recipe.toml passes `new` as it is (München, 2026-11-29: the
dry run on the node refused a planned check with no sample size). The engine
is read on the node (`hold embedder run`), and `new` measures the tolerance,
so this test supplies both and nothing else."""
from __future__ import annotations

import tomllib
from pathlib import Path

from app.hold import codex as cx, template as tpl
from tests.hold.conftest import PLATFORM
from tests.hold.test_backend_engine import _backend_recipe

RECIPE = Path(__file__).resolve().parent.parent / "docs" / "notes" / "met-recipe.toml"


def test_the_met_recipe_builds_and_validates_with_only_the_nodes_engine_added():
    r = tomllib.loads(RECIPE.read_text(encoding="utf-8"))
    sp = r["space"]
    assert sp["ctx"] > 0 and sp["calibration"]["set"] and sp["encoder"]["weights"], \
        "`new` measures with ctx, the set and the weights the recipe states"
    assert "engine" not in sp["encoder"], "the engine is read on the node"
    sp["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    sp["tolerance"] = "0.999995"
    c = tpl.from_recipe("met", r, platform_image=PLATFORM,
                        calibration=("sha256:" + "1" * 64, "sha256:" + "2" * 64, None))
    cx.validate(c)
    assert c.record_line == 2 and c.license.cls == "green" and c.plugin == "met"
    assert "figures" in c.validation.checks
