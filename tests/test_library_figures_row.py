"""The card's figures row (operator, 2026-12-17: "The met, louvre and
gutenberg are not showing the new image entries in the progress bar")."""
from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

from app import web
from app.hold import figure_embed as fe


def _card(**kw):
    d = defaultdict(lambda: 0)
    d.update(name="met", stage_etas=defaultdict(int), stage_eta_why=defaultdict(int),
             stage_targets=defaultdict(int), stage_rates=defaultdict(int),
             license=defaultdict(int))
    d.update(kw)
    return d


def _render(c) -> str:
    return web.TEMPLATES.env.get_template("_fragments/collection_card_top.html").render(
        c=c, label=lambda n: n, readonly=True, mode_fetches=True)


def test_a_figures_side_draws_its_row_held_against_the_counted_target():
    html = _render(_card(figures={"done": 571, "target": 186775, "faulted": 0,
                                  "counted_at": 1.0}))
    assert "data-figures" in html and "images embedded" in html
    assert "571" in html and "186" in html


def test_before_any_pass_counted_the_row_says_so_in_plain_words():
    html = _render(_card(figures={"done": 12, "target": None, "faulted": 0,
                                  "counted_at": None}))
    assert "images embedded" in html and "not counted yet" in html


def test_a_collection_without_figures_draws_no_row():
    assert "data-figures" not in _render(_card(figures=None))


def test_progress_round_trips_with_the_time_it_was_true(tmp_path):
    assert fe.read_progress(tmp_path, "met") is None
    fe.write_progress(tmp_path, "met", target=186775, faulted=3, at=1234.5)
    assert fe.read_progress(tmp_path, "met") == {"target": 186775, "faulted": 3,
                                                 "counted_at": 1234.5}
    fe.progress_path(tmp_path, "met").write_text("not json", encoding="utf-8")
    assert fe.read_progress(tmp_path, "met") is None


def test_the_view_is_none_without_a_figures_side_and_live_with_one(tmp_path, monkeypatch):
    from app import figure_vectors as fv
    from app.ask import results as ask_results
    monkeypatch.setattr(ask_results, "_root", lambda: tmp_path)
    monkeypatch.setattr(fv, "count", lambda c: 40)
    plain = SimpleNamespace(name="wiki", codex=SimpleNamespace(space=SimpleNamespace(figures=None)))
    assert web._figures_view(plain) is None
    assert web._figures_view(SimpleNamespace(name="old")) is None
    met = SimpleNamespace(name="met", codex=SimpleNamespace(space=SimpleNamespace(figures=object())))
    assert web._figures_view(met) == {"done": 40, "target": None, "faulted": 0, "counted_at": None}
    fe.write_progress(tmp_path, "met", target=100, faulted=2, at=9.0)
    assert web._figures_view(met) == {"done": 40, "target": 100, "faulted": 2, "counted_at": 9.0}


def test_only_a_whole_pass_over_the_latest_snapshot_counts_the_target(monkeypatch):
    """München's review of 5f4677f3: `--shard all/00001` would have set the
    Met's target to that part's 15,030 against 186,775 held."""
    from app import louise
    latest = SimpleNamespace(snapshot_id="2026-12")
    older = SimpleNamespace(snapshot_id="2026-11")
    monkeypatch.setattr(louise, "_latest_snapshot", lambda root, name, sid=None: latest)

    def a(**kw):
        base = dict(root="/r", collection="met", shard=None, slice=None, snapshot=None)
        return SimpleNamespace(**{**base, **kw})
    whole = louise._figures_pass_is_whole
    assert whole(a(), "met", latest)
    assert not whole(a(shard="all/00001"), "met", latest)
    assert not whole(a(slice=["all"]), "met", latest)
    assert whole(a(snapshot="2026-12"), "met", latest)
    assert not whole(a(snapshot="2026-11"), "met", older)


def test_the_pass_writes_the_target_only_behind_the_whole_pass_check():
    """The write in cmd_figures_embed is guarded by the check above."""
    import inspect
    from app import louise
    src = inspect.getsource(louise.cmd_figures_embed)
    guard = src.index("_figures_pass_is_whole(a, name, snapshot)")
    assert guard < src.index("fe.write_progress(")
    assert src.count("fe.write_progress(") == 1
