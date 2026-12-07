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
    assert c.record_line == 3 and c.license.cls == "green" and c.plugin == "met"
    assert "figures" in c.validation.checks


def test_a_met_file_holding_every_slice_reads_full_on_the_card_and_hand_populated_without(isolated_config):
    """Operator, 2026-12-03: "The met collection, profile in full, not
    (hand-populated)". Architecture's review: no fallback — the loader's own
    resolution (`codex_defaults`, invariant 10) gives "full" for `slices =
    "all"` and the worker fetches it; with `slices = []` the worker fetches
    nothing, and the card says so."""
    from types import SimpleNamespace

    from app import collections as collections_mod, web
    r = tomllib.loads(RECIPE.read_text(encoding="utf-8"))
    r["space"]["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    r["space"]["tolerance"] = "0.999995"
    codex = tpl.from_recipe("met", r, platform_image=PLATFORM,
                            calibration=("sha256:" + "1" * 64, "sha256:" + "2" * 64, None))
    for slices, label, fetches in (("all", "full", True), ([], "(hand-populated)", False)):
        d = collections_mod.codex_defaults(codex, "met", slices, ("records", "vectors"))
        assert d["profile"] == (None if label.startswith("(") else label) and d["acquire_enabled"] is fetches
        c = SimpleNamespace(plugin="met", profile=d["profile"], slices=slices)
        assert web._profile_label(c) == label, slices
