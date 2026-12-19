"""docs/notes/met-recipe.toml passes `new` as it is (München, 2026-11-29: the
dry run on the node refused a planned check with no sample size). It states
no [space] (2026-12-15): `new` gives the default and, its records carrying
figures, the figures side (default_space.apply, D8). The engines are read on
the node and `new` measures the tolerance, so this test supplies those and
nothing else."""
from __future__ import annotations

import tomllib
from pathlib import Path

from app.hold import codex as cx, default_space, template as tpl
from tests.hold.conftest import PLATFORM
from tests.hold.test_backend_engine import _backend_recipe

RECIPE = Path(__file__).resolve().parent.parent / "docs" / "notes" / "met-recipe.toml"


#: what `create` computes and the node reads: the reference vectors' hashes
#: (text, envelope, query — none in a symmetric space — and the figures')
CALIBRATION = ("sha256:" + "1" * 64, "sha256:" + "2" * 64, None, "sha256:" + "3" * 64)


def defaulted(recipe_path: Path = RECIPE) -> dict:
    """The recipe as `new` holds it before it measures: the default space and
    its figures side given (`default_space.apply`), the engines the node's
    runs state, the tolerance `new` measures."""
    from tests.hold.test_calibration_figures import FIGURE_ENGINE
    r = tomllib.loads(recipe_path.read_text(encoding="utf-8"))
    assert "space" not in r, "the recipe states no space: the default is given"
    line = default_space.apply(r)
    assert line and "figures side" in line
    r["space"]["encoder"]["engine"] = _backend_recipe()["space"]["encoder"]["engine"]
    r["space"]["figures"]["engine"] = dict(FIGURE_ENGINE)
    r["space"]["tolerance"] = "0.999995"
    return r


def test_the_met_recipe_builds_and_validates_with_only_the_nodes_engines_added():
    r = defaulted()
    assert default_space.is_default(r["space"]) and r["space"]["figures"]["projector"] == \
        default_space.FIGURES["projector"]
    c = tpl.from_recipe("met", r, platform_image=PLATFORM, calibration=CALIBRATION)
    cx.validate(c)
    assert c.record_line == 3 and c.license.cls == "green" and c.plugin == "met"
    assert "figures" in c.validation.checks
    assert c.version == cx.FIGURES_VERSION and c.space.figures is not None


def test_a_met_file_holding_every_slice_reads_full_on_the_card_and_hand_populated_without(isolated_config):
    """Operator, 2026-12-03: "The met collection, profile in full, not
    (hand-populated)". Architecture's review: no fallback — the loader's own
    resolution (`codex_defaults`, invariant 10) gives "full" for `slices =
    "all"` and the worker fetches it; with `slices = []` the worker fetches
    nothing, and the card says so."""
    from types import SimpleNamespace

    from app.engines import collections as collections_mod
    from app.surfaces import web
    from app.node import collection_card
    codex = tpl.from_recipe("met", defaulted(), platform_image=PLATFORM, calibration=CALIBRATION)
    for slices, label, fetches in (("all", "full", True), ([], "(hand-populated)", False)):
        d = collections_mod.codex_defaults(codex, "met", slices, ("records", "vectors"))
        assert d["profile"] == (None if label.startswith("(") else label) and d["acquire_enabled"] is fetches
        c = SimpleNamespace(plugin="met", profile=d["profile"], slices=slices)
        assert collection_card._profile_label(c) == label, slices
