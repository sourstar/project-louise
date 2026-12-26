"""AN ENCODER THAT ANSWERS NOBODY IS SAID ON ITS COLLECTIONS' CARDS
(app/engines/encoder_silence.py; docs/notes/backend-recovery.md R4).

2026-12-23: Nemotron's backend died 8 times and its 9th load hung; every
document was deferred, as it must be, and nothing said anything for 74 min."""
from __future__ import annotations

import time
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest

from app.engines import collections as collections_mod, encoder_silence
from app.hold import status
from app.node import worker, worker_deferrals
from app.store import db, node_state, platform_config

from tests.test_deferral_matrix import _discovered

EP = ("http://localai:8080", "louise-embed-nemotron")


@pytest.fixture(autouse=True)
def _fresh():
    encoder_silence.reset()
    yield
    encoder_silence.reset()


def test_the_silence_starts_at_the_first_unanswered_request_and_is_said_once_past_the_alarm(monkeypatch):
    monkeypatch.setattr(encoder_silence, "alarm_s", lambda: 600.0)
    assert encoder_silence.unanswered(EP, now=1000.0) is None
    assert encoder_silence.unanswered(EP, now=1500.0) is None, "under the alarm"
    assert encoder_silence.unanswered(EP, now=1600.0) == 600.0
    assert encoder_silence.unanswered(EP, now=1700.0) is None, "said once per silence"
    assert encoder_silence.snapshot() == {encoder_silence.key_of(EP): 1000.0}


def test_an_answer_to_anyone_ends_it_and_the_next_silence_is_said_again(monkeypatch):
    monkeypatch.setattr(encoder_silence, "alarm_s", lambda: 600.0)
    encoder_silence.unanswered(EP, now=0.0)
    assert encoder_silence.unanswered(EP, now=700.0) == 700.0
    encoder_silence.answered(EP)
    assert encoder_silence.snapshot() == {} and not encoder_silence.any_silent()
    encoder_silence.unanswered(EP, now=800.0)
    assert encoder_silence.unanswered(EP, now=1400.0) == 600.0


def _collection():
    return SimpleNamespace(name="wikipedia-nemo")


def _published(isolated_config, monkeypatch, since: float, at: float | None = None):
    monkeypatch.setattr(collections_mod, "recipe_for", lambda c: SimpleNamespace(url=EP[0], model=EP[1]))
    with closing(node_state.connect()) as c:
        db._publish_sample(c, encoder_silence.KEY, {encoder_silence.key_of(EP): since})
        if at is not None:
            import json
            db.set_control(c, encoder_silence.KEY, json.dumps({"at": at, "payload": {encoder_silence.key_of(EP): since}}))


def test_the_card_says_it_past_the_alarm_and_lifts_by_itself(isolated_config, data_dir, monkeypatch):
    _published(isolated_config, monkeypatch, since=time.time() - 1800)
    with closing(node_state.connect()) as c:
        found = [h for h in status.holds("wikipedia-nemo", "embed", collection=_collection(), node_con=c)
                 if h.what == "encoder"]
    assert len(found) == 1 and found[0].kind == status.HELD
    assert "louise-embed-nemotron has answered nothing for 30 min" in found[0].says
    assert "none is blamed" in found[0].says


def test_under_the_alarm_nothing_is_said(isolated_config, data_dir, monkeypatch):
    _published(isolated_config, monkeypatch, since=time.time() - 60)
    with closing(node_state.connect()) as c:
        assert not [h for h in status.holds("x", "embed", collection=_collection(), node_con=c)
                    if h.what == "encoder"]


def test_a_dead_workers_sample_is_never_read_as_a_silent_encoder(isolated_config, data_dir, monkeypatch):
    _published(isolated_config, monkeypatch, since=time.time() - 7200, at=time.time() - 3600)
    with closing(node_state.connect()) as c:
        assert status.encoder_says(_collection(), c) == ""


def test_the_alarm_is_a_setting(tmp_path):
    p = tmp_path / "platform.toml"
    p.write_text("[models]\nencoder_silent_alarm_s = 900\n")
    assert platform_config._load_one(p).models.encoder_silent_alarm_s == 900
    assert platform_config.ModelsConfig().encoder_silent_alarm_s == 600


def test_the_step_keeps_the_silence_says_it_once_and_blames_no_document(tmp_path, monkeypatch):
    c, con = _discovered(tmp_path)
    monkeypatch.setattr(collections_mod, "recipe_for", lambda col: SimpleNamespace(url=EP[0], model=EP[1]))
    monkeypatch.setattr(encoder_silence, "alarm_s", lambda: 0.0)
    rows = con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 2").fetchall()

    def away(con_, row_, collection_):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setitem(worker.STAGES, "embed", away)
    for row in rows:
        assert worker._execute_step(con, c, "embed", row) is False
    said = [r[0] for r in con.execute("SELECT message FROM events WHERE message LIKE '%answered nothing%'")]
    assert len(said) == 1 and "louise-embed-nemotron" in said[0]
    assert not con.execute("SELECT 1 FROM documents WHERE error IS NOT NULL").fetchone()
    assert encoder_silence.any_silent()
    worker_deferrals._endpoint_answered(con, c)
    assert not encoder_silence.any_silent(), "the first answer ends it"


def test_a_request_that_stood_aside_for_a_person_is_not_silence(monkeypatch):
    from app.engines import run_check
    monkeypatch.setattr(run_check, "for_a_person", lambda e: True)
    worker_deferrals._endpoint_silent(None, SimpleNamespace(name="x"), EP, RuntimeError("stood aside"))
    assert not encoder_silence.any_silent()


def test_both_embed_paths_keep_it():
    import inspect
    from app.node import worker_embed
    assert "_endpoint_silent" in inspect.getsource(worker_embed._embed_parallel)
    assert "_endpoint_silent" in inspect.getsource(worker._run_step)


def test_a_stream_that_rolls_over_ends_the_silence_at_its_first_answer(isolated_config, monkeypatch):
    """München, 2026-12-26: a silence kept at 06:39Z (the figures load failed to load) stayed
    on gutenberg-nemo's card for 102 min while the encoder answered every request. The stream
    rolls over its deadline for hours and cleared the silence only when it ended."""
    import threading as _threading
    from app.node import worker_embed
    from tests.test_embed_continuous_stream import _setup
    c, con, recipe, _state, _said = _setup(monkeypatch, 150)
    endpoint = (recipe.url, recipe.model)
    encoder_silence.unanswered(endpoint, now=time.time() - 6000)
    seen: list[bool] = []
    lock = _threading.Lock()

    def answering(native_id, lang, chunks, collection, lock_con=None, **kw):
        kw["counts"].embedded += 1
        time.sleep(0.01)
        with lock:
            seen.append(encoder_silence.any_silent())
        return 1
    monkeypatch.setattr(worker_embed.embeddings, "upsert_book", answering)
    ended = []
    assert worker_embed._embed_parallel(con, c, recipe, may_go_on=lambda: (ended.append(1), True)[1])
    assert len(ended) >= 1, "the stream rolled over"
    assert seen[0] is True and seen[-1] is False, "still silent before the first answer, not after it"
    assert seen.index(False) <= recipe.concurrency, "cleared at the first answer, not at the stream's end"
