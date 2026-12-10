"""A QUESTION'S FINISHED STAGES GIVE WAY (operator, 2026-12-10, "2 and 3 yes",
through München): once a collection's search has its hits, its query encoder
is no longer the question's own — the reranker's and the chat's loads may take
its room like any other model's, oldest use first, parked where its run is
admitted to park, stopped otherwise (app/model_evict.py `QueryLegs`,
`question_asked`; app/retrieval.py `_encoder_legs`).

The trace that asked for it (the operator's spoken question, 15:25Z): the
models that might give way to the reranker held 1 MiB — every model the
question had asked for stayed, its finished query encoders too — and the load
went into the full card, where the driver paged the question's own models."""
from __future__ import annotations

import threading

import pytest

from app import embeddings, model_evict, model_load, retrieval
from app.rage import dispatch
from tests.test_model_evict import (  # noqa: F401 — `card` is a fixture
    NOW,
    S,
    _known,
    _used,
    card,
)
from tests.test_resident import node  # noqa: F401 — `card` needs it
from tests.test_retrieval_federation import (
    _chunk,
    _insert_and_index,
    _synthetic_collection,
)

BGE = (S, "vega-bge-m3")
NEMO = (S, "vega-nemotron-3-embed-1b")
RERANK = (S, "louise-rerank-nemotron-1b")


@pytest.fixture(autouse=True)
def _no_legs_left():
    yield
    with model_evict._asked_lock:
        model_evict._legs.clear()
        model_evict._finished.clear()
        model_evict._asked.clear()


def test_an_encoder_is_the_question_s_own_until_its_search_has_its_hits():
    with dispatch.searching():
        legs = model_evict.QueryLegs([BGE])
        model_evict.question_asked(*BGE)                     # its leg's warm notes it
        model_evict.question_asked(*RERANK)
        assert BGE in model_evict.question_asked(S, None), "its leg still embeds"
        legs.done(BGE)
        asked = model_evict.question_asked(S, None)
        assert BGE not in asked, "the search has its hits: the encoder gives way"
        assert RERANK in asked, "the rest of the question's own stay"
        model_evict.question_asked(*BGE)                     # asked for again: a later search, a load ahead
        assert BGE in model_evict.question_asked(S, None), "asked again, its own again"
        legs.close()


def test_one_encoder_two_collections_stays_until_the_last_has_its_hits():
    with dispatch.searching():
        model_evict.question_asked(*NEMO)
        with model_evict.QueryLegs([NEMO, NEMO, BGE]) as legs:
            model_evict.question_asked(*BGE)
            legs.done(NEMO)
            assert NEMO in model_evict.question_asked(S, None), "the other collection still embeds with it"
            legs.done(NEMO)
            assert NEMO not in model_evict.question_asked(S, None)
            legs.done(NEMO)                                  # told once too often: nothing more happens
            assert BGE in model_evict.question_asked(S, None)
        assert BGE not in model_evict.question_asked(S, None), "the exit releases what was not told"


def test_two_searches_share_an_encoder_until_both_have_their_hits():
    with dispatch.searching():
        model_evict.question_asked(*NEMO)
        first, second = model_evict.QueryLegs([NEMO]), model_evict.QueryLegs([NEMO])
        first.close()
        assert NEMO in model_evict.question_asked(S, None), "the second search still embeds with it"
        second.done(NEMO)
        assert NEMO not in model_evict.question_asked(S, None)


def test_no_question_here_forgets_what_finished():
    with dispatch.searching():
        model_evict.question_asked(*BGE)
        model_evict.QueryLegs([BGE]).close()
    assert model_evict.question_asked(S, None) is None
    assert not model_evict._finished, "forgotten with the question"


def test_a_registry_that_cannot_count_never_raises():
    legs = model_evict.QueryLegs([None, BGE])
    legs.done(None)
    legs.done((S, "never-registered"))
    legs.close()
    legs.close()
    assert BGE not in model_evict._legs


def test_the_reranker_s_load_takes_a_finished_encoder_s_room_not_a_running_one_s(card):  # noqa: F811
    """The 15:25Z case in small: a full card, the question's two encoders and
    nothing else. The encoder whose search has its hits gives way to the
    reranker; the one still embedding stays."""
    r = card({BGE[1]: 2_000, NEMO[1]: 2_600}, extra_mib=25_000)
    _used(vega_bge_m3=0.001, vega_nemotron_3_embed_1b=0.001)
    _known(louise_rerank_nemotron_1b=1_800)
    with dispatch.searching():
        model_evict.question_asked(*BGE)
        model_evict.question_asked(*NEMO)
        legs = model_evict.QueryLegs([BGE, NEMO])
        out = model_evict.before_load(*RERANK)
        assert r.unloaded == [] and out is not None and out.fits is not True, \
            "every search still embeds: nothing of the question's own gives way"
        legs.done(BGE)
        out = model_evict.before_load(*RERANK)
        assert out is not None and out.fits is True
        assert r.unloaded == [BGE[1]], "the finished encoder gave its room; the running one stayed"
        legs.close()


def test_a_finished_encoder_gives_its_room_the_evictor_s_way(card, monkeypatch):  # noqa: F811
    """Parked where its run is admitted to park, stopped otherwise: the
    evictor's own `give_back`, never a stop of its own."""
    r = card({BGE[1]: 2_000}, extra_mib=27_500)
    _used(vega_bge_m3=0.001)
    _known(louise_rerank_nemotron_1b=1_800)
    gave: list[str] = []
    real = model_evict.give_back
    monkeypatch.setattr(model_evict, "give_back", lambda server, v: gave.append(v.model) or real(server, v))
    with dispatch.searching():
        model_evict.question_asked(*BGE)
        model_evict.QueryLegs([BGE]).close()
        assert model_evict.before_load(*RERANK).fits is True
    assert gave == [BGE[1]] and r.unloaded == [BGE[1]]


def test_the_search_names_its_encoders_only_where_it_has_a_vector_leg(monkeypatch):
    a, b = (type("C", (), {"name": n})() for n in ("a", "b"))
    monkeypatch.setattr(embeddings, "query_encoder_key", lambda c: (S, f"enc-{c.name}"))
    assert retrieval._encoder_keys([a, b], "hybrid") == {"a": (S, "enc-a"), "b": (S, "enc-b")}
    assert retrieval._encoder_keys([a], "dense") == {"a": (S, "enc-a")}
    assert retrieval._encoder_keys([a, b], "fts") == {"a": None, "b": None}
    assert retrieval._encoder_keys([a], "catalog") == {"a": None}


def test_query_encoder_key_is_the_key_the_leg_s_warm_notes(monkeypatch):
    from types import SimpleNamespace

    from app import collections as collections_mod
    recipe = SimpleNamespace(url="http://localai:8080/v1", model="vega-nemotron-3-embed-1b-doc",
                             query_url=None, query_model="vega-nemotron-3-embed-1b", api="vega")
    monkeypatch.setattr(collections_mod, "recipe_for", lambda c: recipe)
    monkeypatch.setattr(embeddings, "_side", lambda rec, q: SimpleNamespace(
        url=rec.url, model=rec.query_model if q else rec.model))
    assert embeddings.query_encoder_key(object()) == (model_load.server_of(recipe.url),
                                                     "vega-nemotron-3-embed-1b")
    monkeypatch.setattr(collections_mod, "recipe_for", lambda c: (_ for _ in ()).throw(RuntimeError("x")))
    assert embeddings.query_encoder_key(object()) is None, "never raises"


def test_federated_search_releases_each_collection_s_encoder_when_its_search_returns(tmp_path, monkeypatch):
    """Each list is reranked as soon as its collection's search ends: alpha's
    rerank runs while beta still searches. At that moment alpha's encoder has
    given way and beta's is still the question's own."""
    from app import config
    monkeypatch.setattr(config, "REFS_DB_PATH", tmp_path / "refs.db")
    alpha, beta = _synthetic_collection(tmp_path, "alpha"), _synthetic_collection(tmp_path, "beta")
    _insert_and_index(alpha, [(1, "en", [_chunk("alpha:1", 1, 0, "One", "lighthouse by the sea")])])
    _insert_and_index(beta, [(1, "en", [_chunk("beta:1", 1, 0, "One", "lighthouse lighthouse")])])
    keys = {"alpha": (S, "enc-alpha"), "beta": (S, "enc-beta")}
    monkeypatch.setattr(retrieval, "_encoder_keys", lambda cols, mode: {c.name: keys[c.name] for c in cols})

    alpha_reranked, beta_asked = threading.Event(), threading.Event()
    real_search = retrieval._search_one_collection

    def search_one(con, collection, *a, **kw):
        model_evict.question_asked(*keys[collection.name])     # as its leg's warm does
        if collection.name == "beta":
            beta_asked.set()
            assert alpha_reranked.wait(10), "alpha's rerank never ran while beta searched"
        else:      # alpha ends only once beta embeds: the order is the test's, not the pool's
            assert beta_asked.wait(10), "beta's search never started"
        return real_search(con, collection, *a, **kw)

    seen: dict[str, frozenset] = {}
    real_reranked = retrieval._reranked

    def reranked(query, hits, recipe, *a, **kw):
        name = hits[0]["source_collection"] if hits else "?"
        seen[name] = model_evict.question_asked(S, None) or frozenset()
        if name == "alpha":
            alpha_reranked.set()
        return real_reranked(query, hits, recipe, *a, **kw)

    monkeypatch.setattr(retrieval, "_search_one_collection", search_one)
    monkeypatch.setattr(retrieval, "_reranked", reranked)
    with dispatch.searching():
        got = retrieval.federated_search([alpha, beta], "lighthouse", k=4, mode="fts", translate=False)
        assert got["hits"]
        assert keys["alpha"] not in seen["alpha"], "alpha's search had its hits: its encoder gives way"
        assert keys["beta"] in seen["alpha"], "beta still embeds: its encoder stays"
        after = model_evict.question_asked(S, None)
        assert keys["alpha"] not in after and keys["beta"] not in after, "every search over"
    assert not model_evict._legs, "nothing left registered"
