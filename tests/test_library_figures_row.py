"""The card's figures row (operator, 2026-12-17: "The met, louvre and
gutenberg are not showing the new image entries in the progress bar")."""
from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

from app.surfaces import web
from app.node import collection_card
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
    assert "data-figures" in html and "img embedded" in html
    assert "571" in html and "186" in html


def test_before_any_pass_counted_the_row_says_so_in_plain_words():
    html = _render(_card(figures={"done": 12, "target": None, "faulted": 0,
                                  "counted_at": None}))
    assert "img embedded" in html and "not counted yet" in html


def test_a_collection_without_figures_draws_no_row():
    assert "data-figures" not in _render(_card(figures=None))


def test_progress_round_trips_with_the_time_it_was_true(tmp_path):
    assert fe.read_progress(tmp_path, "met") is None
    fe.write_progress(tmp_path, "met", target=186775, faulted=3, at=1234.5)
    assert fe.read_progress(tmp_path, "met") == {"target": 186775, "faulted": 3,
                                                 "counted_at": 1234.5, "held": None}
    fe.write_held(tmp_path, "met", plates=180000, snapshot_id="2026-12", at=99.0)
    got = fe.read_progress(tmp_path, "met")
    assert got["target"] == 186775, "a snapshot's count never overwrites the pass's"
    assert got["held"] == {"plates": 180000, "snapshot_id": "2026-12", "counted_at": 99.0}
    fe.progress_path(tmp_path, "met").write_text("not json", encoding="utf-8")
    assert fe.read_progress(tmp_path, "met") is None


def _codex(figures=None, line=1, weights="sha256:other"):
    return SimpleNamespace(record_line=line, space=SimpleNamespace(
        figures=figures, encoder=SimpleNamespace(weights=weights)))


def test_the_view_is_none_where_the_records_carry_no_figures_and_live_with_a_side(tmp_path, monkeypatch):
    from app.store import figure_vectors as fv
    from app.ask import results as ask_results
    monkeypatch.setattr(ask_results, "_root", lambda: tmp_path)
    monkeypatch.setattr(fv, "count", lambda c: 40)
    assert collection_card._figures_view(SimpleNamespace(name="wiki", codex=_codex())) is None
    assert collection_card._figures_view(SimpleNamespace(name="old")) is None
    met = SimpleNamespace(name="met", codex=_codex(figures=object(), line=3))
    v = collection_card._figures_view(met)
    assert (v["done"], v["target"], v["side"], v["why"]) == (40, None, True, None)
    fe.write_progress(tmp_path, "met", target=100, faulted=2, at=9.0)
    v = collection_card._figures_view(met)
    assert (v["done"], v["target"], v["faulted"], v["counted_at"]) == (40, 100, 2, 9.0)


def test_every_collection_whose_records_carry_figures_has_the_row(tmp_path, monkeypatch):
    """The operator, 2026-12-17: "Gutenberg is not showing the images to be
    embedded, nor do any collection holding images that can be embedded
    (EUR-Lex for instance). It must be an architectural requirement"."""
    from app.ask import results as ask_results
    from app.hold import default_space
    monkeypatch.setattr(ask_results, "_root", lambda: tmp_path)
    nemo = default_space.SPACE["encoder"]["weights"]
    eurlex = SimpleNamespace(name="eurlex", codex=_codex(line=3, weights=nemo))
    v = collection_card._figures_view(eurlex)
    assert v["side"] is False and v["done"] == 0 and v["held"] is None
    assert "re-creation adds it" in v["why"]
    fe.write_held(tmp_path, "eurlex", plates=5421, snapshot_id="2026-12", at=7.0)
    assert collection_card._figures_view(eurlex)["held"] == 5421
    html = _render(_card(figures=collection_card._figures_view(eurlex)))
    assert "data-figures" in html and "5,421" in html.replace(".", ",") and "re-creation adds it" in html
    gutenberg = SimpleNamespace(name="gutenberg", codex=_codex(line=2))
    v = collection_card._figures_view(gutenberg)
    assert "no image side" in v["why"] and default_space.NAME in v["why"]
    html = _render(_card(figures=v))
    assert "0 / not counted yet" in html and "counted by the next snapshot" in html


def test_a_snapshot_of_a_collection_with_figures_counts_its_images(tmp_path):
    from app.hold import snapshot as snap_mod
    said = []
    snap = SimpleNamespace(snapshot_id="2026-12", figures=(SimpleNamespace(figures=3),
                                                           SimpleNamespace(figures=4)))
    snap_mod._count_images(tmp_path, "gutenberg", SimpleNamespace(record_line=2), snap, said.append)
    assert fe.read_progress(tmp_path, "gutenberg")["held"]["plates"] == 7
    snap_mod._count_images(tmp_path, "wiki", SimpleNamespace(record_line=1), snap, said.append)
    assert fe.read_progress(tmp_path, "wiki") is None
    assert said == []


def test_every_snapshot_create_path_counts_its_images():
    import inspect
    from app.hold import snapshot as snap_mod
    assert inspect.getsource(snap_mod.create).count("_count_images(") == 2, \
        "the new snapshot and the identical re-run both count"


def test_only_a_whole_pass_over_the_latest_snapshot_counts_the_target(monkeypatch):
    """München's review of 5f4677f3: `--shard all/00001` would have set the
    Met's target to that part's 15,030 against 186,775 held."""
    from app.surfaces import louise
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
    from app.surfaces import louise
    src = inspect.getsource(louise.cmd_figures_embed)
    guard = src.index("_figures_pass_is_whole(a, name, snapshot)")
    assert guard < src.index("fe.write_progress(")
    assert src.count("fe.write_progress(") == 1


def test_a_dry_run_without_a_figures_side_counts_the_images_held(tmp_path, monkeypatch, capsys):
    """`hold figures embed --dry-run` on gutenberg or EUR-Lex today: nothing
    would embed, and the snapshot's images are counted for the card."""
    import pytest
    from app.surfaces import louise
    from app.hold.codex import CodexError
    snap = SimpleNamespace(snapshot_id="2026-12", figures=(SimpleNamespace(figures=5),))
    monkeypatch.setattr(louise, "_latest_snapshot", lambda root, name, sid=None: snap)
    a = SimpleNamespace(root=tmp_path, collection="gutenberg", shard=None, slice=None, snapshot=None,
                        dry_run=True)
    assert louise._figures_count_only(a, "gutenberg", _codex(line=2)) == 0
    out = capsys.readouterr().out
    assert "0 figure(s) would embed" in out and "no figures side" in out and "5 distinct" in out
    assert fe.read_progress(tmp_path, "gutenberg")["held"]["plates"] == 5
    with pytest.raises(CodexError, match="carry no figures"):
        louise._figures_count_only(a, "wiki", _codex(line=1))
