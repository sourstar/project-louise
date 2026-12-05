"""`hold embedder check` on a collection of ANOTHER space on a run already
gated in full here carries the run's measurements (the gate per embedder,
operator 2026-12-05) and says so; `--remeasure` measures them itself."""

from app import louise, run_check
from app.hold import collection as col, runs as hold_runs
from tests.hold.conftest import KEY, NOW, PLATFORM
from tests.hold.test_template import SPACE, recipe as a_recipe
from tests.test_check_takes_the_space_statement import _gated_for_the_space
from tests.test_run_check import (DOC_URL, QUERY_URL, _cpu_reference, endpoint, node,  # noqa: F401
                                  opening, opening_query)


def _another_space(root, tmp_path, codex):
    """`legi`: gutenberg's encoder at a shorter window — another space, the same run."""
    made = col.create_from_recipe(root, "gutenberg", a_recipe(space={**SPACE, "ctx": 256}),
                                  platform_image=PLATFORM, embed=opening, embed_query=opening_query,
                                  name="legi", key=KEY, now=NOW)
    assert made.space_id != codex.space_id
    (tmp_path / "config" / "collections" / "legi.toml").write_text(
        f'codex = "{made.collection_id}"\nembed = "on-demand"\n'
        f'[encoder]\nurl = "{DOC_URL}"\nquery_url = "{QUERY_URL}"\n'
        f'embed_model = "medcpt-article"\nquery_model = "medcpt-query"\n', encoding="utf-8")
    for role in ("document", "query"):      # its inputs' CPU twin (another window, another reference)
        _cpu_reference(root, made, role=role)
    return made


def _watched(monkeypatch):
    seen: list[dict] = []
    real = hold_runs.validate

    def validate(*a, **k):
        seen.append({"carried": k.get("carried"), "reload": k.get("reload"), "fresh": k.get("fresh"),
                     "park": k.get("park")})
        return real(*a, **k)
    monkeypatch.setattr(hold_runs, "validate", validate)
    return seen


def test_another_space_on_a_gated_run_carries_its_measurements_and_says_from_where(node, endpoint, tmp_path,
                                                                                  capsys, monkeypatch):
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    made = _another_space(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    assert louise.main(["hold", "embedder", "check", "legi", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    roles = 2 if made.space.query.encoder is not None else 1
    assert len(seen) == roles and all(s["carried"] is not None and s["carried"].collection == "gutenberg"
                                      for s in seen)
    assert all(s["reload"] is None and s["fresh"] is None for s in seen), "nothing of the run asked again"
    assert out.count("PASS") == roles and out.count("from gutenberg's full gate of this run") == roles


def test_remeasure_measures_the_run_here(node, endpoint, tmp_path, capsys, monkeypatch):
    root, collection, codex = node
    _gated_for_the_space(root, collection, codex)
    _another_space(root, tmp_path, codex)
    run_check.reset_cache()
    seen = _watched(monkeypatch)
    assert louise.main(["hold", "embedder", "check", "legi", "--root", str(root), "--remeasure"]) == 0
    assert seen and all(s["carried"] is None for s in seen)
    assert "carried" not in capsys.readouterr().out
