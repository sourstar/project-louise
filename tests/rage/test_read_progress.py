"""RAGE's read progress (app/rage/read_progress.py; operator, 2026-12-14: a
step-sister's card shows her source's number of figures, "part of RAGE")."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.hold import codex as cx, collection as col, read_run, seed
from app.rage import read_progress


@pytest.fixture
def her(monkeypatch, tmp_path):
    monkeypatch.setattr(cx, "is_step", lambda codex: codex == "step")
    monkeypatch.setattr(col, "name_of", lambda root, cid: "met")
    monkeypatch.setattr(seed, "snapshot_ids", lambda root, name: ["2026-12"])
    started: list[str] = []
    monkeypatch.setattr(read_progress, "_count_job", lambda root, name: started.append(name))
    read_progress._counting.clear()
    c = SimpleNamespace(name="met-described", codex="step", slices="all")
    c.codex_obj = None
    return SimpleNamespace(root=tmp_path, c=c, started=started, monkeypatch=monkeypatch)


def _codex(c):
    return SimpleNamespace(name=c.name, codex=SimpleNamespace(step_of={"collection_id": "x"}), slices=c.slices)


def test_the_row_is_her_described_figures_against_her_sources(her, monkeypatch):
    monkeypatch.setattr(cx, "is_step", lambda codex: True)
    counted = {"snapshot": "2026-12", "version": read_run.COUNT_VERSION,
               "slices": {"view=on/photo=first": {"figures": 10, "records": 10},
                          "view=on/photo=more": {"figures": 30, "records": 0},
                          "view=off/department=X/photo=first": {"figures": 5, "records": 5}}}
    monkeypatch.setattr(read_run, "counted_slices", lambda root, name: counted)
    r = read_progress.row(her.root, _codex(her.c), 12)
    assert (r["done"], r["remote_total"], r["records"], r["counting"], r["complete"]) == (12, 45, 15, False, False)
    assert r["label"] == "described (figures of met)" and her.started == []
    held = _codex(her.c)
    held.slices = ["view=on"]
    assert read_progress.row(her.root, held, 40)["remote_total"] == 40
    assert read_progress.row(her.root, held, 40)["complete"]


def test_no_count_or_an_older_one_counts_in_the_background_and_says_so(her, monkeypatch):
    monkeypatch.setattr(cx, "is_step", lambda codex: True)
    monkeypatch.setattr(read_run, "counted_slices",
                        lambda root, name: {"snapshot": "2026-12", "version": 1, "slices": {}})
    r = read_progress.row(her.root, _codex(her.c), 3)
    assert r["counting"] and r["done"] == 3


def test_any_other_collection_has_no_row(her, monkeypatch):
    monkeypatch.setattr(cx, "is_step", lambda codex: False)
    assert read_progress.row(her.root, _codex(her.c), 3) is None


def test_the_card_draws_her_row_with_its_own_label_and_her_source_s_total():
    from app.surfaces import web
    fetched = {"label": "described (figures of met)", "source": "met", "done": 647,
               "total": 186775, "remote_total": 186775, "records": 470000,
               "docs_done": None, "docs_total": None, "containers": False, "active": False,
               "complete": False, "has_extras": False, "extra_done": 0, "extra_total": 0,
               "counting": False, "no_snapshot": False}
    from collections import defaultdict

    def zeros(**kw):
        d = defaultdict(lambda: 0)
        d.update(kw)
        return d
    c = zeros(name="met-described", fetched=fetched, stage_etas=zeros(), stage_eta_why=zeros(),
              stage_targets=zeros(), stage_rates=zeros(), license=zeros())
    html = web.TEMPLATES.env.get_template("_fragments/collection_card_top.html").render(
        c=c, label=lambda n: n, readonly=True, mode_fetches=True)
    assert "described (figures of met)" in html and "fetched (" not in html
    assert "186" in html and "647" in html and "objects" in html


def test_her_parsed_indexed_and_embedded_rows_count_up_to_her_source_s_figures():
    """The operator, 2026-12-15: the described collection's total matches the
    total she has to read — 788 / 186,775, never 788 / 788."""
    from app.hold import status
    counts = {"in_scope": 788, "unindexable": 0, "declined": 0, "rdf_done": 788,
              "fts_done": 788, "embed_done": 780}
    got = status.from_counts(counts, fetched={"done": 788, "remote_total": 186775, "expected": 186775})
    assert {k: got[k].target for k in ("rdf", "fts", "embed")} == {k: 186775 for k in ("rdf", "fts", "embed")}
    assert got["rdf"].done == 788
    plain = status.from_counts(counts, fetched={"done": 3, "remote_total": 9})
    assert plain["rdf"].target == 788, "any other collection: its documents, as before"


def test_the_show_carries_her_read_row_and_her_targets(monkeypatch):
    """München, 2026-12-17: `hold collection show met-described` had no read
    line and her own count as targets, while the card had her source's."""
    from types import SimpleNamespace
    from app.hold import status
    from app.hold import codex as cx
    from app.rage import read_progress
    monkeypatch.setattr(cx, "is_step", lambda c: True)
    monkeypatch.setattr(read_progress, "row", lambda root, c, done: {
        "label": "described (figures of met)", "done": done, "total": 186775, "records": 72954,
        "expected": 186775, "counting": False, "no_snapshot": False})
    stages = {k: status.StageStatus(k, target=2659, done=2659) for k in status.DOC_STAGES}
    read = status._read_row(SimpleNamespace(name="met-described", codex=object()), stages)
    assert read["target"] == 186775 and read["done"] == 2659 and read["objects"] == 72954
    assert {k: stages[k].target for k in status.DOC_STAGES} == {k: 186775 for k in status.DOC_STAGES}
    monkeypatch.setattr(cx, "is_step", lambda c: False)
    assert status._read_row(SimpleNamespace(name="met", codex=object()), stages) is None
