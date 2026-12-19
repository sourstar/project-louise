"""Under the reader's SPEED a collection is reranked by the stand-in
platform.toml `[ask] speed_rerank` names for its reranker (05 §5.6). By
default it names none: Speed reranks as Quality does (operator, 2026-12-13,
B, after bge was measured against Nemotron-1B on the node; the morning's
"use bge reranker in speed mode" had made bge the default). The tests of
the mechanism name the mapping themselves. A model the table does not name
keeps its own, a collection with no reranker gets none, and the rerank queue's
threads see the request's choice (`cancel.carry`: before 2026-12-13 they
read every Speed list as Quality's)."""
from __future__ import annotations

import dataclasses
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.ask import cancel, language_plan, reading, retrieval
from app.store import platform_config
from app.engines import collections as collections_mod
from tests.test_rerank_per_collection import _col, _hits, _server, _stub_pipeline

NEMO = collections_mod.RerankRecipe(url="http://gpu:30447/v1/rerank", api="jina",
                                    model="louise-rerank-nemotron-1b", window=3000)
MEDCPT = collections_mod.RerankRecipe(url="http://gpu:30447/v1/rerank", api="jina", model="louise-rerank-medcpt")
CAL = collections_mod.Calibration(a=1.0, b=0.0, rerank_model="louise-rerank-nemotron-1b")


@pytest.fixture
def mapped(monkeypatch):
    """A node whose platform.toml maps Nemotron-1B to bge under Speed."""
    pc = dataclasses.replace(platform_config.PlatformConfig(), ask=platform_config.AskConfig(
        speed_rerank=(("louise-rerank-nemotron-1b", "louise-rerank-bge"),)))
    monkeypatch.setattr(platform_config, "seen", lambda: pc)


def test_by_default_speed_reranks_as_quality_does(isolated_config, tmp_path):
    """Operator, 2026-12-13, B: no stand-in unless the node names one."""
    assert platform_config.AskConfig().speed_rerank == ()
    c = _col(tmp_path, "gutenberg", NEMO)
    assert collections_mod.reranker_used(c, speed=True) is c.reranker
    with reading.quality(False):
        assert collections_mod.reranker_used(c) is c.reranker


def test_speed_reranks_a_nemotron_collection_with_bge_on_the_same_server(mapped, isolated_config, tmp_path):
    c = _col(tmp_path, "gutenberg", dataclasses.replace(NEMO, calibration=CAL))
    assert collections_mod.reranker_used(c, speed=False) is c.reranker, "Quality: its own"
    got = collections_mod.reranker_used(c, speed=True)
    assert (got.url, got.api, got.model) == (NEMO.url, "jina", "louise-rerank-bge")
    assert got.window == 2048, "bge's own window, not Nemotron's (counted in Nemotron's tokens)"
    assert got.calibration is CAL, "kept: it names Nemotron, so the merge withholds it and says why"


def test_a_model_the_table_does_not_name_keeps_its_own_and_none_stays_none(mapped, isolated_config, tmp_path):
    pubmed = _col(tmp_path, "pubmed", MEDCPT)
    assert collections_mod.reranker_used(pubmed, speed=True) is MEDCPT, "MedCPT is lighter than bge already"
    bare = _col(tmp_path, "bare")
    assert collections_mod.reranker_used(bare, speed=True) is None, "Speed never adds a reranker"


def test_the_request_s_choice_decides_where_none_is_passed(mapped, isolated_config, tmp_path):
    c = _col(tmp_path, "gutenberg", NEMO)
    assert collections_mod.reranker_used(c).model == NEMO.model, "no choice: the Ask path's default, Quality"
    with reading.quality(False):
        assert collections_mod.reranker_used(c).model == "louise-rerank-bge"
    with reading.quality(True):
        assert collections_mod.reranker_used(c).model == NEMO.model


def test_a_model_container_url_names_the_stand_in(mapped, isolated_config, tmp_path):
    own = collections_mod.RerankRecipe(url="http://nas:8080/upstream/louise-rerank-nemotron-1b/v1/rerank",
                                       api="jina", model="louise-rerank-nemotron-1b")
    got = collections_mod.reranker_used(_col(tmp_path, "c", own), speed=True)
    assert got.url == "http://nas:8080/upstream/louise-rerank-bge/v1/rerank"


def test_platform_toml_names_the_stand_ins(tmp_path):
    p = tmp_path / "platform.toml"
    p.write_text("", encoding="utf-8")
    assert platform_config._load_one(p).ask.speed_stand_in("louise-rerank-nemotron-1b") is None, "none by default"
    p.write_text('[ask.speed_rerank]\n"louise-rerank-lamar" = "louise-rerank-bge"\n', encoding="utf-8")
    ask = platform_config._load_one(p).ask
    assert ask.speed_stand_in("louise-rerank-lamar") == "louise-rerank-bge"
    assert ask.speed_stand_in("louise-rerank-nemotron-1b") is None, "only what the file's table names"
    p.write_text("[ask]\nspeed_rerank = {}\n", encoding="utf-8")
    assert platform_config._load_one(p).ask.speed_stand_in("louise-rerank-nemotron-1b") is None, "{} swaps nothing"
    p.write_text('[ask]\nspeed_rerank = "louise-rerank-bge"\n', encoding="utf-8")
    with pytest.raises(Exception, match="speed_rerank"):
        platform_config._load_one(p)


def test_a_pool_thread_sees_the_request_s_speed_and_quick():
    with reading.quality(False), language_plan.quick(True), ThreadPoolExecutor(1) as ex:
        seen = ex.submit(cancel.carry(lambda: (reading.quality_on(), language_plan.quick_on()))).result()
    assert seen == (False, True)
    with ThreadPoolExecutor(1) as ex:
        assert ex.submit(cancel.carry(lambda: (reading.quality_on(), language_plan.quick_on()))).result() \
            == (True, False), "and Quality's where the request chose nothing"


def test_a_federated_speed_search_asks_bge_and_merges_by_rank(mapped, isolated_config, monkeypatch, tmp_path):
    a = _col(tmp_path, "a", dataclasses.replace(NEMO, url="http://a/v1/rerank", calibration=CAL))
    b = _col(tmp_path, "b", dataclasses.replace(NEMO, url="http://b/v1/rerank", calibration=CAL))
    _stub_pipeline(monkeypatch, {"a": _hits("a", 4), "b": _hits("b", 4)})

    calls = _server(monkeypatch)
    out = retrieval.federated_search([a, b], "q", k=4)
    assert {c["json"]["model"] for c in calls} == {"louise-rerank-nemotron-1b"}
    assert out["merged_by"] == "relevance", "Quality: both calibrated for the model that scored them"

    calls = _server(monkeypatch)
    with reading.quality(False):
        out = retrieval.federated_search([a, b], "q", k=4)
    assert {c["json"]["model"] for c in calls} == {"louise-rerank-bge"}, \
        "every list, though each is reranked on the rerank queue's own thread"
    assert out["reranked"] == {"a": True, "b": True}
    assert out["merged_by"] == "rank"
    assert {w["reason"] for w in out["merge_withheld"]} == \
        {"calibrated for louise-rerank-nemotron-1b, its reranker is louise-rerank-bge"}


def test_the_answer_loads_speed_s_reranker_ahead(mapped, isolated_config, monkeypatch, tmp_path):
    from app.store import config
    from app.ask import question_card
    monkeypatch.setattr(config, "CHAT_URL", "")
    monkeypatch.setattr(config, "TRANSLATE_URL", "")
    monkeypatch.setattr(question_card, "_tts", lambda: None)
    cols = [_col(tmp_path, "gutenberg", NEMO), _col(tmp_path, "pubmed", MEDCPT)]
    models = lambda speed: [key[1] for role, key, _w in question_card._answer_models(cols, speed=speed)
                            if role == "reranker"]
    assert models(False) == ["louise-rerank-nemotron-1b", "louise-rerank-medcpt"]
    assert models(True) == ["louise-rerank-bge", "louise-rerank-medcpt"]


def test_the_config_views_say_speed_s_reranker(mapped, isolated_config, tmp_path):
    from app.hold import effective_config
    from app.surfaces import web
    c = _col(tmp_path, "gutenberg", NEMO)
    shown = effective_config._reranker(c)
    assert shown["value"]["rerank_model"] == NEMO.model
    assert shown["speed"]["rerank_model"] == "louise-rerank-bge"
    assert "speed" not in effective_config._reranker(_col(tmp_path, "pubmed", MEDCPT))
    label = web._reranker_label(NEMO, collections_mod.reranker_used(c, speed=True))
    assert label.endswith("; under Speed louise-rerank-bge")
    assert "Speed" not in web._reranker_label(MEDCPT, MEDCPT)
