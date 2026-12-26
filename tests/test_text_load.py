"""One load serves text and figures (operator, 2026-12-25, through München;
docs/notes/one-nemotron-load.md): the selection, gated before it is chosen,
one encoder at a time, and every reader on the one resolution."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.engines import collections as collections_mod
from app.engines import text_load
from app.engines.collections import EmbedRecipe
from app.hold import runs as runs_mod

URL = "http://localai:8080"
NEMO = "vega-nemotron-3-embed-1b"
FIG = NEMO + "-figures"


def _c(name, *, model=NEMO, figures=False, box=None, mode="all", query=True):
    space = SimpleNamespace(figures=SimpleNamespace() if figures else None,
                            query=SimpleNamespace(encoder=object() if query else None))
    return SimpleNamespace(
        name=name, embed=EmbedRecipe(url=URL, api="vega", model=model, dtype="f16", ctx=8192),
        codex=SimpleNamespace(space=space), embed_mode_default=mode, embed_figures=box)


@pytest.fixture
def gates(monkeypatch, tmp_path):
    """{(collection, role): True | False | None} — a statement that passes,
    fails, or is absent for the figures load's recorded run."""
    state: dict = {}
    run = {"id": "sha256:fig"}
    monkeypatch.setattr(runs_mod, "applies", lambda codex: True)
    monkeypatch.setattr(runs_mod, "load_run",
                        lambda at, server, model: run["id"] if model == FIG else None)

    def statements(root, name, codex, role, *, signer):
        v = state.get((name, role))
        return {} if v is None else {run["id"]: {"ok": v}}
    monkeypatch.setattr(runs_mod, "statements_for_space", statements)
    monkeypatch.setattr(runs_mod, "passing", lambda body, codex: body["ok"])
    from app.engines import run_check
    monkeypatch.setattr(run_check, "_root", lambda: tmp_path)
    monkeypatch.setattr(run_check, "signer", lambda key=None: "me")
    text_load.reset()
    return state, run


def _pass(state, *names):
    for n in names:
        state[(n, "document")] = state[(n, "query")] = True


def test_no_collection_embedding_images_keeps_the_text_only_load(gates):
    state, _ = gates
    _pass(state, "met", "wikidata")
    got = text_load.decide([_c("met", figures=True, box=False), _c("wikidata")])
    assert got[(URL, NEMO)].model == NEMO and not got[(URL, NEMO)].figures
    assert "no collection" in got[(URL, NEMO)].why


def test_images_in_use_and_gated_move_every_collection_of_the_encoder(gates):
    state, _ = gates
    _pass(state, "met", "wikidata")
    got = text_load.decide([_c("met", figures=True), _c("wikidata")])
    assert got[(URL, NEMO)] == text_load.Choice(FIG, True, got[(URL, NEMO)].why)
    assert "met embeds images" in got[(URL, NEMO)].why


def test_not_gated_for_one_space_keeps_them_all_on_the_text_only_load(gates):
    """V1: gated before chosen; never one collection on each load."""
    state, _ = gates
    _pass(state, "met")
    state[("wikidata", "document")] = True          # its query side never gated
    got = text_load.decide([_c("met", figures=True), _c("wikidata")])
    ch = got[(URL, NEMO)]
    assert ch.model == NEMO and "wikidata's query side" in ch.why


def test_a_failed_gate_keeps_them_all_on_the_text_only_load(gates):
    """V2."""
    state, _ = gates
    _pass(state, "met", "wikidata")
    state[("wikidata", "document")] = False
    ch = text_load.decide([_c("met", figures=True), _c("wikidata")])[(URL, NEMO)]
    assert ch.model == NEMO and "FAILED wikidata's document gate" in ch.why


def test_no_run_recorded_for_the_figures_load_keeps_the_text_only_load(gates):
    state, run = gates
    _pass(state, "met")
    run["id"] = None
    ch = text_load.decide([_c("met", figures=True)])[(URL, NEMO)]
    assert ch.model == NEMO and "not been gated for text" in ch.why


def test_embed_mode_off_is_not_in_use(gates):
    state, _ = gates
    _pass(state, "met")
    assert text_load.decide([_c("met", figures=True, mode="off")])[(URL, NEMO)].model == NEMO


def test_another_encoder_is_never_moved(gates):
    state, _ = gates
    _pass(state, "met", "pubmed")
    got = text_load.decide([_c("met", figures=True), _c("pubmed", model="vega-medcpt")])
    assert got[(URL, NEMO)].model == FIG
    assert got[(URL, "vega-medcpt")].model == "vega-medcpt"


def test_a_role_the_space_does_not_gate_is_not_asked(gates):
    state, _ = gates
    state[("met", "document")] = True
    assert text_load.decide([_c("met", figures=True, query=False)])[(URL, NEMO)].model == FIG


def test_apply_moves_the_document_and_the_same_query_model(monkeypatch):
    ch = {(URL, NEMO): text_load.Choice(FIG, True, "why")}
    monkeypatch.setattr(text_load, "selection", lambda: ch)
    r = EmbedRecipe(url=URL, api="vega", model=NEMO, dtype="f16", ctx=8192, query_model=NEMO)
    got = text_load.apply(r)
    assert (got.model, got.query_model) == (FIG, FIG)
    assert text_load.apply(got) is got                         # applied twice, the same
    other = EmbedRecipe(url=URL, api="vega", model="vega-medcpt", dtype="f16", ctx=512)
    assert text_load.apply(other) is other
    ch[(URL, NEMO)] = text_load.Choice(NEMO, False, "why")
    assert text_load.apply(r) is r


def test_recipe_for_is_the_one_resolution(monkeypatch):
    """Every reader asks `recipe_for`: it returns the chosen load."""
    monkeypatch.setattr(text_load, "selection", lambda: {(URL, NEMO): text_load.Choice(FIG, True, "w")})
    c = _c("wikidata")
    assert collections_mod.recipe_for(c).model == FIG


def test_the_selection_is_read_again_only_after_its_look(monkeypatch, gates):
    from app.store import config
    calls = []
    monkeypatch.setattr(collections_mod, "load_all", lambda: calls.append(1) or [])
    monkeypatch.setattr(config, "TEXT_LOAD_LOOK_S", 3600.0)
    text_load.selection(); text_load.selection()
    assert calls == [1]
    monkeypatch.setattr(config, "TEXT_LOAD_LOOK_S", 0.0)
    text_load.selection()
    assert calls == [1, 1]


def test_an_unreadable_listing_keeps_the_text_only_loads(monkeypatch, gates):
    def boom():
        raise ValueError("bad toml")
    monkeypatch.setattr(collections_mod, "load_all", boom)
    assert text_load.selection() == {}


def test_the_gate_records_the_run_it_stated_for_a_load(tmp_path, monkeypatch):
    from app.engines import run_check
    from app.store import config
    monkeypatch.setattr(config, "louise_root", lambda: tmp_path)
    at = run_check.gate_loads_file()
    assert at == tmp_path / "state" / "gate-twin" / "loads.json"
    assert runs_mod.load_run(at, URL, FIG) is None
    runs_mod.record_load(at, URL, FIG, "sha256:a")
    runs_mod.record_load(at, URL, NEMO, "sha256:b")
    assert (runs_mod.load_run(at, URL, FIG), runs_mod.load_run(at, URL, NEMO)) == ("sha256:a", "sha256:b")
