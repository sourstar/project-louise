"""PAGE INSTEAD OF UNLOAD (operator, 2026-11-24: "Extend page instead of
unload to the dense models"; app/engines/model_evict.py, platform.toml `[models]
make_room`, 07 §7.8).

Measured on the B70 that morning: a card overcommitted by 3.5 GiB kept every
model loaded, the driver paging the idle ones — 0.2–0.4 s more on a small
model's next request against 7.5–8.7 s after an unload. The rule here: a
load WORK waits on unloads nothing while the host can hold what the card
cannot; the keeper's own preloads, a host under its floor and a model whose
paged load failed keep the unload of 2026-11-16; off by default, and
LocalAI's reclaimer off with it."""
from __future__ import annotations

import re
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from app.engines import model_evict, model_load, model_use, resident
from app.store import platform_config
import tests.test_model_evict as _evict_tests
from tests.test_model_evict import MIB, NOW, H, S, Runner, _used, card  # noqa: F401 — `card` is a fixture
from tests.test_resident import node  # noqa: F401 — `card` builds on it


@pytest.fixture(autouse=True)
def _now_is_taken_when_the_test_starts():
    """NOW is the TEST's moment here too (test_model_evict.py's fixture of
    the same name, which applies to its own module only): this module bound
    NOW at import, `_used` reads test_model_evict's, and the 30-minute line
    of embed mode is read against the real clock — in the staged full suite
    of 6d3ab6b4 (72 min) a model "used 12 minutes ago" read as 40 minutes old
    and was unloaded where it should page (three embed-mode tests)."""
    global NOW
    NOW = _evict_tests.NOW = time.time()


GIB = 1 << 30
ROOT = Path(__file__).resolve().parents[1]
ScheduleError = platform_config.schedule_mod.ScheduleError


@pytest.fixture
def paging(card, config_dir, monkeypatch):
    """The node's file says "page", floor 12 GiB; the host has 40 GiB
    available unless the test says otherwise."""
    (config_dir / "platform.toml").write_text('[models]\nmake_room = "page"\n', encoding="utf-8")
    host = {"available": 40 * GIB}
    monkeypatch.setattr(model_evict, "host_available", lambda: host["available"])
    model_evict.reset()
    card.host = host
    yield card
    model_evict.reset()


def _full(card) -> Runner:
    """A card with 3 GiB free under the line and two idle models on it."""
    r = card({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=21_250)
    _used(vega_qwen3_embedding_4b=9, omnivoice_cpp=5)
    return r


# ---- the setting -------------------------------------------------------------

def test_the_rule_is_the_files_and_unload_unless_it_says_page(isolated_config, config_dir):
    assert platform_config.load().models.make_room == "unload" and model_evict.rule() == ("unload", 12 * GIB, 3 * GIB)
    (config_dir / "platform.toml").write_text('[models]\nmake_room = "page"\npage_floor_gib = 20\npage_over_gib = 5\n',
                                           encoding="utf-8")
    assert model_evict.rule() == ("page", 20 * GIB, 5 * GIB)
    for bad, says in (('make_room = "swap"', 'models.make_room is "unload" or "page"'),
                      ("make_room = true", 'models.make_room is "unload" or "page"'),
                      ('make_room = "page"\npage_floor_gib = 0', "page_floor_gib: must be >= 1"),
                      ('make_room = "page"\npage_over_gib = "all"', "page_over_gib: expected an integer")):
        (config_dir / "platform.toml").write_text(f"[models]\n{bad}\n", encoding="utf-8")
        with pytest.raises(ScheduleError, match=re.escape(says)):
            platform_config.load()
        assert model_evict.rule() == ("unload", 0, 0), "a file that does not load changes nothing"


# ---- the rule ----------------------------------------------------------------

def test_off_by_default_a_load_that_does_not_fit_unloads_as_before(card):
    r = _full(card)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], "the oldest real use"


def test_work_that_does_not_fit_unloads_nothing_while_the_host_can_hold_the_difference(paging):
    r = _full(paging)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and r.unloaded == [] and r.calls["shutdown"] == 0
    free = int(0.95 * 32_656 * MIB) - (5_000 + 1_700 + 21_250) * MIB
    assert out.paged == 6_000 * MIB - free and out.why == "paged"
    assert r.calls["system"] == 1, "one read, to count what the card is committed to; no victim is chosen"
    said = [s for s in paging.said if "nothing unloaded for louise-translate-madlad" in s]
    assert len(said) == 1 and "the driver pages" in said[0] and "floor 12,288" in said[0]


def test_a_load_that_fits_is_not_paged_and_says_nothing(paging):
    r = paging({"omnivoice-cpp": 1_700})
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="m", exclude=("m",), page=True)
    assert out.fits and out.paged == 0 and paging.said == [] and r.unloaded == []


def test_the_keepers_preload_keeps_the_unload_whatever_the_file_says(paging):
    """The architecture session's review: a preload is never urgent, and
    must not push what is in use off the card. Only the caller that says
    `page` — work — is let over the line."""
    r = _full(paging)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of m", exclude=("m",))
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"]
    assert not [s for s in paging.said if "pages" in s]


def test_only_counted_work_asks_to_page(paging, monkeypatch):
    asked: list[bool] = []
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 6_000 * MIB)
    monkeypatch.setattr(model_evict, "make_room",
                        lambda server, **kw: asked.append(kw["page"]) or model_evict.Outcome(True))
    paging({})
    model_evict.before_load(S, "louise-translate-madlad")
    with model_use.not_work():
        model_evict.before_load(S, "louise-translate-madlad")
    assert asked == [True, False], "a request's load, then Louise's own (a warm, a check, a gate)"


def test_never_further_over_the_card_than_was_measured(paging):
    """The architecture session's blocking point: a model whose context is
    made on demand reserves it from the card at each request, and a refused
    reservation kills its backend. The driver fills the card before it
    pages, so the reserve cannot be kept free; the measured envelope can be
    kept — 3 GiB over the card at most (S5 held 3.5, a 1.9 GiB context made
    on demand in it)."""
    r = paging({"louise-chat": 20_000, "vega-qwen3-embedding-4b": 9_000})
    _used(louise_chat=1, vega_qwen3_embedding_4b=9)
    kw = dict(horizon=NOW, for_what="louise-translate-madlad", exclude=("louise-translate-madlad",), page=True)
    # 29,000 + 6,700 − 32,656 = 3,044 MiB over: inside the 3 GiB
    assert model_evict.make_room(S, need=6_700 * MIB, **kw).paged and r.unloaded == []
    # 29,000 + 6,800 − 32,656 = 3,144 MiB over: past it — the oldest real use is unloaded instead
    out = model_evict.make_room(S, need=6_800 * MIB, **kw)
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"]
    said = [s for s in paging.said if "is not paged" in s]
    assert len(said) == 1 and "3,144 MiB over its size, past the 3,072 MiB that were measured to hold" in said[0]


def test_a_model_paged_out_or_idle_on_demand_counts_at_the_largest_it_was_seen(paging, monkeypatch):
    """A paged-out model reads small on the card, and a model whose context
    is made on demand holds it only while it works: the commitment is what
    they COULD take back, not what they hold this second."""
    r = paging({"louise-chat": 20_000, "vega-qwen3-embedding-4b": 2_700})
    monkeypatch.setattr(model_load, "size_vram",
                        lambda server, model: 5_685 * MIB if model == "vega-qwen3-embedding-4b" else None)
    assert model_evict.committed(S) == (20_000 + 5_685) * MIB
    assert r.unloaded == []


def test_the_host_keeps_its_floor_and_a_contexts_worth_above_it(paging):
    """A context made on a full card pushes as much of something else to
    the host: the keeper's working-memory reserve is kept there too."""
    _full(paging)
    free = int(0.95 * 32_656 * MIB) - (5_000 + 1_700 + 21_250) * MIB
    short = 6_000 * MIB - free
    enough = 12 * GIB + short + resident.CONTEXT_RESERVE
    kw = dict(need=6_000 * MIB, horizon=NOW, for_what="m", exclude=("m",), page=True)
    paging.host["available"] = enough
    assert model_evict.make_room(S, **kw).paged
    paging.host["available"] = enough - 1
    assert model_evict.make_room(S, **kw).paged == 0
    assert any("plus a context's 3,262" in s for s in paging.said)


@pytest.mark.parametrize("available_gib, why", [(14, "would be under its floor"), (None, "cannot be read")])
def test_a_host_that_cannot_hold_it_or_cannot_be_read_unloads_as_before(paging, available_gib, why):
    r = _full(paging)
    paging.host["available"] = None if available_gib is None else available_gib * GIB
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"]
    said = [s for s in paging.said if "is not paged" in s]
    assert len(said) == 1 and why in said[0] and "by unloading, as before" in said[0]


def test_a_model_whose_paged_load_failed_gets_its_room_by_unloading_the_next_time(paging, monkeypatch):
    """An llama.cpp model without the engine's switch refuses an allocation
    the card cannot hold: let over the line it would fail at every attempt."""
    r = _full(paging)
    kw = dict(need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
              exclude=("louise-translate-madlad",), page=True)
    assert model_evict.make_room(S, **kw).paged and r.unloaded == []
    model_evict.load_ended(S, "louise-translate-madlad", False)
    warned = [s for s in paging.said if "did not load over the line" in s]
    assert len(warned) == 1 and "GGML_SYCL_BMG_VRAM_CHECK=0" in warned[0]
    out = model_evict.make_room(S, **kw)
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], "unloaded for, this time"
    # another model is still paged, and this one again once the hour is over
    other = dict(kw, for_what="louise-rerank-nemotron-1b", exclude=("louise-rerank-nemotron-1b",))
    assert model_evict.make_room(S, **dict(other, need=9_000 * MIB)).paged
    monkeypatch.setattr(model_evict, "PAGE_AGAIN_S", 0.0)
    assert model_evict.make_room(S, **dict(kw, need=9_000 * MIB)).paged


def test_a_paged_load_that_succeeds_is_forgotten_and_an_unpaged_ones_failure_says_nothing(paging):
    _full(paging)
    kw = dict(need=6_000 * MIB, horizon=NOW, for_what="m", exclude=("m",), page=True)
    assert model_evict.make_room(S, **kw).paged
    model_evict.load_ended(S, "m", True)
    model_evict.load_ended(S, "m", False)          # no paged load is pending: nothing to learn
    model_evict.load_ended(S, "never-paged", False)
    assert not [s for s in paging.said if "did not load" in s] and model_evict.make_room(S, **kw).paged


def test_the_cold_load_tells_the_outcome(paging, monkeypatch):
    told: list[tuple[str, bool]] = []
    monkeypatch.setattr(model_evict, "load_ended", lambda server, model, ok: told.append((model, ok)))
    monkeypatch.setattr(model_load, "_make_room", lambda server, model: None)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s: set())
    paging({})

    class Answer:
        def __init__(self, status):
            self.status_code, self.text = status, ""
    model_load.ensure_loaded(S, "m-ok", lambda bound: Answer(200), caller="test")
    model_load.ensure_loaded(S, "m-refused", lambda bound: Answer(500), caller="test")
    assert told == [("m-ok", True), ("m-refused", False)]


# ---- what the operator sees, and LocalAI's reclaimer -------------------------

def test_show_says_the_rule_and_what_it_stands_on(paging, monkeypatch):
    from app.engines import httpc
    r = paging({})
    assert resident._make_room_shown([])["rule"] == "page"
    shown = resident._make_room_shown([])
    assert shown["host_floor_mib"] == 12 * 1024 and shown["host_available_mib"] == 40 * 1024 and "notes" not in shown
    assert shown["over_the_card_at_most_mib"] == 3 * 1024 and shown["context_reserve_mib"] == 3_262
    paging.host["available"] = 14 * GIB
    assert "under its floor plus a context's reserve now" in resident._make_room_shown([])["notes"][0]
    want = [resident.Resident(S, "m", ("chat",), ())]
    notes = resident._make_room_shown(want)["notes"]
    assert any("memory reclaimer is not readable" in n or "memory reclaimer is ON" in n for n in notes), \
        "the Runner's settings carry no memory_reclaimer_enabled: said, never assumed off"
    monkeypatch.setattr(httpc, "get", lambda url, **kw: type("R", (), {
        "status_code": 200, "json": staticmethod(lambda: {"memory_reclaimer_enabled": False})})())
    assert not any("reclaimer" in n for n in resident._make_room_shown(want).get("notes", []))
    assert r.unloaded == []


def test_show_in_unload_says_how_to_page(card):
    card({})
    shown = resident._make_room_shown([])
    assert shown["rule"] == "unload" and 'make_room = "page"' in shown["says"]


def test_localais_reclaimer_follows_the_nodes_file(tmp_path):
    sys.path.insert(0, str(ROOT / "deploy" / "vega" / "stage"))
    try:
        import localai_settings as settings
    finally:
        sys.path.pop(0)
    live = dict(settings.DESIRED)
    assert settings.make_room_of(None) == "unload" and not settings.drift(live)
    f = tmp_path / "platform.toml"
    f.write_text('[node]\nname = "nas"\n', encoding="utf-8")
    assert settings.make_room_of(str(f)) == "unload"
    f.write_text('[models]\nmake_room = "page"\n', encoding="utf-8")
    assert settings.make_room_of(str(f)) == "page"
    # A FRESH LocalAI (it says nothing of its reclaimer yet): the file decides
    fresh = {k: v for k, v in live.items() if k != "memory_reclaimer_enabled"}
    want = settings.desired_for(fresh, "page")
    assert want["memory_reclaimer_enabled"] is False, "a card paging idle models reads full at every tick"
    assert want["memory_reclaimer_threshold"] == settings.DESIRED["memory_reclaimer_threshold"], \
        "the keeper reads the line with the reclaimer off"
    assert settings.merged(fresh, want)["memory_reclaimer_enabled"] is False
    assert settings.desired_for(fresh, "unload")["memory_reclaimer_enabled"] is True
    # ONCE IT SAYS ON OR OFF, THE SWITCH IS THE KEEPER'S (2026-11-25, the deploy of bcdf0dc: the keeper
    # turned it off in query mode, this script put it on from the file's "unload", the next beat off again)
    for held in (True, False):
        now = {**fresh, "memory_reclaimer_enabled": held}
        for rule in ("unload", "page"):
            want = settings.desired_for(now, rule)
            assert "memory_reclaimer_enabled" not in want, "neither written"
            assert settings.drift(now, want) == {}, "nor counted as drift"
            assert settings.merged(now, want)["memory_reclaimer_enabled"] is held, "left as the keeper set it"
    said = settings._said({**fresh, "memory_reclaimer_enabled": False})
    assert said["memory_reclaimer_enabled"] is False and "keeper" in said["the_reclaimers_switch_is"]
    f.write_text('[models]\nmake_room = "swap"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="make_room"):
        settings.make_room_of(str(f))
    deploy = (ROOT / "deploy" / "16f" / "deploy-louise-madlad-t5.sh").read_text(encoding="utf-8")
    assert deploy.count('localai_settings.py" $PLATFORM_ARG') == 2, "applied AND checked with the node's file"


# ---- QUERY MODE PAGES (operator, 2026-11-25: "A for paging") -----------------
#
# The node that day, in query mode: about 45 GiB of models on a 32 GiB card,
# 13.3–14.9 GiB in the driver's gtt, the 35B at the speed of an unloaded card,
# a query encoder wholly in host memory back in 0.2–0.3 s against 5–24 s for
# a cold start. His choice: in query mode nothing is unloaded to make room
# while system memory allows.

@pytest.fixture
def query(card, config_dir, monkeypatch):
    """The node in query mode, its file saying nothing of `make_room` (the
    node's own: "unload"); the host has 28 GiB available, as it had."""
    from app.store import node_mode
    node_mode.switch("query", by="test")
    host = {"available": 28 * GIB}
    monkeypatch.setattr(model_evict, "host_available", lambda: host["available"])
    model_evict.reset()
    card.host = host
    yield card
    model_evict.reset()


def test_in_query_mode_the_rule_is_page_whatever_the_file_says_and_the_files_in_any_other(isolated_config, config_dir):
    from app.store import node_mode
    assert model_evict.rule() == ("unload", 12 * GIB, 3 * GIB), "custom mode: the file's"
    node_mode.switch("query", by="test")
    assert model_evict.rule() == ("page", 12 * GIB, None), "no bound over the card but the host's floor"
    (config_dir / "platform.toml").write_text('[models]\nmake_room = "unload"\npage_floor_gib = 16\n', encoding="utf-8")
    assert model_evict.rule() == ("page", 16 * GIB, None), "the file's floor, the mode's rule"
    node_mode.switch("embed", by="test")
    assert model_evict.rule() == ("page", 16 * GIB, 3 * GIB), \
        "embed mode pages what the 30-minute line leaves short (2026-12-02), within the measured 3 GiB"


def test_in_query_mode_no_load_unloads_anything_while_the_host_has_memory(query):
    r = _full(query)
    # a question's load, and the keeper's own preload — which says no `page`: both page here
    for for_what, page in (("louise-rerank-nemotron-1b", True), ("the preload of louise-chat", False)):
        out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what=for_what, exclude=("m",), page=page)
        assert out.fits and out.why == "paged" and out.paged > 0, for_what
    assert r.unloaded == [] and r.calls["shutdown"] == 0
    said = [s for s in query.said if "nothing unloaded for" in s]
    assert len(said) == 2 and all("query mode: nothing is unloaded while the host has memory" in s for s in said)


def test_in_query_mode_the_card_may_be_committed_far_over_its_size(query):
    # the day's own state: the card's counter at its brim (a card never counts more than it has), the
    # models reading what is LEFT of them on it, and 43 GiB of them when each is whole — committed 15 GiB
    # over the card with this load, five times the 3 GiB measured for embedding
    from tests.test_resident import _known
    r = query({"louise-chat-35b": 21_169, "louise-translate-madlad": 3_590, "vega-dar-legal-it": 1,
               "vega-qwen3-embedding-4b": 2_429}, extra_mib=5_200)
    _known(louise_chat_35b=21_449, louise_translate_madlad=8_005, vega_dar_legal_it=8_237,
           vega_qwen3_embedding_4b=5_685)
    _used(louise_chat_35b=1, louise_translate_madlad=2, vega_dar_legal_it=9, vega_qwen3_embedding_4b=3)
    assert model_evict.committed(S) == (21_449 + 8_005 + 8_237 + 5_685) * MIB
    out = model_evict.make_room(S, need=4_404 * MIB, horizon=NOW, for_what="vega-nemotron-3-embed-1b",
                                exclude=("vega-nemotron-3-embed-1b",))
    assert out.fits and out.why == "paged" and r.unloaded == []


def test_in_query_mode_a_host_under_its_floor_unloads_as_before(query):
    r = _full(query)
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB    # a load 3 GiB over would cross it
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",))
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], \
        "while system memory allows — and not past it: the oldest real use goes"
    assert [s for s in query.said if "is not paged" in s and "under its floor" in s]


def test_resident_show_says_query_modes_rule(query):
    query({})
    shown = resident._make_room_shown([])
    assert shown["rule"] == "page" and shown["over_the_card_at_most_mib"] is None
    assert shown["says"].startswith("QUERY MODE (operator, 2026-11-25): no load unloads anything")


def test_in_query_mode_nothing_pages_beside_work_and_a_refusal_is_said_once_a_reason(query, monkeypatch):
    """NOTHING PAGES BESIDE WORK (operator, 2026-11-30, "D+A"). The second read
    of 2026-11-26 let a load page beside pinned encoders: the first fix had
    refused it on an UNMEASURED premise. The premise is measured now: on the
    B70, 2026-11-30, a load paged beside two encoders at work and two pools
    grew past the margin together, and the GuC timed out their running jobs,
    reset the engine, and the processes computing died. So a model at work —
    pinned by its batch, or busy — keeps the load from paging: idle models are
    unloaded for it where that makes the room, else it waits (`before_load`).
    Beside idle models the operator's paging stands. A refusal is said once a
    minute for one reason, and another reason is said at once."""
    from app.engines import model_pins
    r = _full(query)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-qwen3-embedding-4b", "worker embed wikipedia") is True
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="chat-35b",
                                exclude=("chat-35b",), page=True)
    assert out.paged == 0 and out.deferred and out.working == ("vega-qwen3-embedding-4b",)
    assert r.unloaded == [], "the idle one alone would not make the room: nothing is unloaded, the load waits"
    assert "works on the card, so nothing pages beside it: the load waits" in out.why
    model_pins.release("worker embed wikipedia")
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="chat-35b",
                                exclude=("chat-35b",), page=True)
    assert out.why == "paged" and not out.working, "beside idle models only, the operator's paging stands"
    model_evict.reset()
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB   # under its floor
    kept = ((S, "vega-qwen3-embedding-4b"),)         # a question's own, idle: kept, not at work
    for _ in range(3):
        model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="chat-35b", exclude=("chat-35b",),
                              page=True, protect=kept)
    floor = [s for s in query.said if "chat-35b is" in s and "not paged" in s]
    assert len(floor) == 1 and "would be under its floor" in floor[0], "once a minute"
    query.host["available"] = None
    model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="chat-35b", exclude=("chat-35b",), page=True,
                          protect=kept)
    said = [s for s in query.said if "chat-35b is" in s and "not paged" in s]
    assert len(said) == 2 and "the host's memory cannot be read" in said[1], "another reason: said"



def test_a_paged_room_asked_again_is_said_once_and_one_no_load_uses_is_forgotten(paging):
    """THE MODE SWITCH'S SEVENTH READ, run: a switch waiting for a call asks the
    room at each poll — seven "the driver pages" lines for seven asks, nothing
    paged yet; and a room the switch then did not use stayed marked as paged,
    so the first question's load, failing, was told it went over the line by
    paging and lost paging for an hour."""
    _full(paging)
    for _ in range(3):
        out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="chat-35b",
                                    exclude=("chat-35b",), page=True)
        assert out.why == "paged"
    said = [s for s in paging.said if "nothing unloaded for chat-35b" in s]
    assert len(said) == 1, said
    key = (model_load.server_of(S), "chat-35b")
    assert key in model_evict._paged
    model_evict.room_unused(S, "chat-35b")
    assert key not in model_evict._paged
    model_evict.load_ended(S, "chat-35b", False)
    assert key not in model_evict._no_page, "a load the room was not made for keeps paging"


# ---- nothing pages beside work (operator, 2026-11-30, "D+A") ---------------------------

def test_a_busy_model_keeps_a_load_from_paging_and_an_idle_card_still_pages(paging):
    """A model at work is one its backend shows busy (a SYCL backend waiting on
    its card spins a core) as well as one pinned by its batch."""
    r = _full(paging)
    r.cpu["vega-qwen3-embedding-4b"] = 97.0
    kw = dict(horizon=NOW, for_what="louise-describe", exclude=("louise-describe",), page=True)
    out = model_evict.make_room(S, need=6_000 * MIB, **kw)
    assert out.paged == 0 and out.deferred and out.working == ("vega-qwen3-embedding-4b",)
    assert r.unloaded == [], "the idle one alone would not make the room"
    r.cpu["vega-qwen3-embedding-4b"] = 0.0
    model_load.reset()                               # the next /system answer is read, not the cached one
    assert model_evict.make_room(S, need=6_000 * MIB, **kw).why == "paged"


def test_beside_work_idle_models_are_unloaded_where_that_makes_the_room(paging):
    """Unloading frees memory and moves nothing of a running job: beside work it
    is the room's only maker."""
    r = paging({"vega-nemotron": 4_400, "omnivoice-cpp": 1_700, "louise-translate-madlad": 4_850},
               extra_mib=18_900, cpu={"vega-nemotron": 99.0})
    _used(vega_nemotron=0.01, omnivoice_cpp=5, louise_translate_madlad=9)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-describe",
                                exclude=("louise-describe",), page=True)
    assert out.fits and out.paged == 0 and r.unloaded == ["louise-translate-madlad"]
    assert "vega-nemotron" not in r.unloaded, "the model at work is never a victim"


def test_a_deferred_load_is_never_sent_and_every_caller_waiting_on_it_is_told(paging, monkeypatch):
    """The cold-load path: the room would page beside work that did not end, so
    the warm is not sent; LoadDeferred is a LoadTimeout — "not now" to every
    caller (the worker defers, a search withholds the leg, a pass asks later)."""
    _full(paging)
    sent: list[str] = []
    got = model_evict.Outcome(False, 6_000 * MIB, 0, why="x needs 6,000 MiB — vega-nemotron works on the card",
                              working=("vega-nemotron",))
    monkeypatch.setattr(model_evict, "before_load", lambda server, model: got)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset())
    with pytest.raises(model_load.LoadDeferred) as e:
        model_load.ensure_loaded(S, "louise-describe", lambda bound: sent.append("warm"), caller="describer")
    assert sent == [] and isinstance(e.value, model_load.LoadTimeout)
    assert "louise-describe: not loaded now — x needs 6,000 MiB — vega-nemotron works on the card" in str(e.value)
    assert ("louise-describe" not in [k[1] for k in model_load._flights]), "the flight ended: the next caller asks again"


# ---- NOTHING PAGES PAST THE HOST'S FLOOR (München, 2026-11-30 22:04Z) ----
# A 35B loaded beside six resident models in embed mode: the card's overflow went
# to the driver's GTT (2.8 GB to 23.4 GB in two minutes) and, with the processes'
# 31.4 GB, filled the host's 61 GB: the kernel's global OOM killer. Where no room
# could be made on the card, the load went "as before" with nothing counted against
# the host — `_page` refused to page for the host's sake, and the load paged anyway.

def _short_card(paging):
    """3 GiB free under the line, the idle models on it newer than the load's
    horizon: nothing may give way to a 6,000 MiB load."""
    r = _full(paging)
    _used(vega_qwen3_embedding_4b=0.01, omnivoice_cpp=0.01)
    return r


def test_a_load_no_room_was_made_for_waits_where_its_overflow_would_page_past_the_hosts_floor(paging):
    r = _short_card(paging)
    free = int(0.95 * 32_656 * MIB) - (5_000 + 1_700 + 21_250) * MIB
    short = 6_000 * MIB - free
    paging.host["available"] = 12 * GIB + short + resident.CONTEXT_RESERVE - 1
    kw = dict(need=6_000 * MIB, horizon=NOW - H, for_what="louise-describe", exclude=("louise-describe",))
    out = model_evict.make_room(S, **kw)
    assert out.fits is False and out.deferred and not out.working and r.unloaded == []
    assert "would page to a host with" in out.host and "under its floor of 12,288 MiB" in out.why
    assert "the load waits" in out.why
    paging.host["available"] += 1
    out = model_evict.make_room(S, **kw)
    assert out.fits is False and not out.deferred, "a host that can take the overflow: the load goes as before"


def test_an_unread_host_refuses_nothing(paging):
    _short_card(paging)
    paging.host["available"] = None
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW - H, for_what="louise-describe",
                                exclude=("louise-describe",))
    assert out.fits is False and not out.deferred and out.host == ""


def test_the_cold_load_past_the_hosts_floor_is_never_sent_and_says_why(paging, monkeypatch):
    _short_card(paging)
    paging.host["available"] = 2 * GIB
    sent: list[str] = []
    clock = iter(float(i) for i in range(1_000))
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 6_000 * MIB)
    monkeypatch.setattr(model_evict, "horizon_for", lambda server, model: NOW - H)
    real = model_evict.before_load
    monkeypatch.setattr(model_evict, "before_load",
                        lambda server, model: real(server, model, sleep=lambda s: None, clock=lambda: next(clock)))
    with pytest.raises(model_load.LoadDeferred) as e:
        model_load.ensure_loaded(S, "louise-describe", lambda bound: sent.append("warm"), caller="describer")
    assert sent == [] and "would page to a host with 2,048 MiB available" in str(e.value)
    said = [s for s in paging.said if "is deferred" in s]
    assert len(said) == 1 and "nothing pages past the host's floor" in said[0]


def test_the_record_of_a_deferred_load_keeps_the_reason_s_tail(paging, monkeypatch):
    """München, 2026-12-10 15:26Z: the cold-start record cut the reason at 200
    characters, after "… pinned by work in flight" and before the part that
    said WHICH bound held the load — "under its floor of 12,288 MiB …: the load
    waits". That reason is now kept whole; a longer one keeps both ends."""
    _full(paging)
    head = ("vega-qwen3-embedding-4b needs 5,685 MiB, 0 MiB free under the 0.98 line, and the models that "
            "may give way to it hold 1 MiB — silero-vad, louise-tts-omnivoice, parakeet-b70 pinned by work "
            "in flight")
    tail = ("the 5,705 MiB it is over the card would page to a host with 17,088 MiB available, under its "
            "floor of 12,288 MiB plus a context's 3,262: the load waits")
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset())
    records: list[model_load.ColdStart] = []
    monkeypatch.setattr(model_load, "_record", records.append)
    for why in (f"{head} — and {tail}", f"{head}{', another-model' * 40} — and {tail}"):
        got = model_evict.Outcome(False, 5_685 * MIB, 0, why=why, host=tail)
        monkeypatch.setattr(model_evict, "before_load", lambda server, model, got=got: got)
        with pytest.raises(model_load.LoadDeferred):
            model_load.ensure_loaded(S, "vega-qwen3-embedding-4b", lambda bound: None, caller="search")
    whole, cut = (r.outcome for r in records)
    assert whole == f"deferred: vega-qwen3-embedding-4b: not loaded now — {head} — and {tail}", "kept whole"
    assert cut.startswith("deferred: vega-qwen3-embedding-4b: not loaded now — vega-qwen3") and " … " in cut
    assert cut.endswith("plus a context's 3,262: the load waits"), "the tail names the bound"
    assert len(cut) <= len("deferred: ") + 2 * model_load.REASON_END + 3


# ---- EMBED MODE: UNLOAD PAST 30 MINUTES, PAGE OTHERWISE ----------------------
#
# The operator, 2026-12-02: "C but unload upon need if the model has not been
# used in the last 30 minutes, page it otherwise" — the card for the embedders;
# idle models off it, recently used ones paged to the host.

@pytest.fixture
def embed(card, config_dir, monkeypatch):
    from app.store import node_mode
    node_mode.switch("embed", by="test")
    host = {"available": 40 * GIB}
    monkeypatch.setattr(model_evict, "host_available", lambda: host["available"])
    model_evict.reset()
    card.host = host
    yield card
    model_evict.reset()


def test_in_embed_mode_a_model_idle_past_30_minutes_is_unloaded_first(embed):
    r = _full(embed)                                  # the 4B 9 h idle, omnivoice 5 h
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], "the oldest real use"


def test_in_embed_mode_an_embedder_used_in_the_last_30_minutes_is_paged_not_unloaded(embed):
    r = embed({"vega-qwen3-embedding-4b": 5_000, "vega-bge-m3": 1_700}, extra_mib=21_250)
    _used(vega_qwen3_embedding_4b=0.2, vega_bge_m3=0.1)              # 12 and 6 minutes ago
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and out.why == "paged" and out.paged > 0 and r.unloaded == []


def test_in_embed_mode_the_30_minutes_keep_only_an_embedder(embed):
    """The operator, 2026-12-17: "In embed mode the embedders have the
    priority": an idle model that is not an embedder gives way to a load
    whenever it was last used before it — omnivoice used 6 minutes ago is
    unloaded where an embedder used 12 minutes ago stays and pages."""
    r = embed({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=21_250)
    _used(vega_qwen3_embedding_4b=0.2, omnivoice_cpp=0.1)            # 12 and 6 minutes ago
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="vega-nemotron",
                                exclude=("vega-nemotron",), page=True)
    assert out.fits and r.unloaded == ["omnivoice-cpp"], "not an embedder: it gives way, used or not"
    assert "vega-qwen3-embedding-4b" not in r.unloaded and out.why == "paged", "the embedder stays, paged"


def test_in_embed_mode_a_question_pre_empts_nothing(embed, monkeypatch):
    """A busy embedder is never taken by a question's load in embed mode
    (operator, 2026-12-17): the load waits for the work, as any load."""
    r = embed({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=21_250,
              cpu={"vega-qwen3-embedding-4b": 95.0})
    _used(vega_qwen3_embedding_4b=0.0, omnivoice_cpp=0.1)
    out = model_evict.make_room(S, need=9_000 * MIB, horizon=NOW, for_what="louise-chat",
                                exclude=("louise-chat",), preempt=True, question=True)
    assert "vega-qwen3-embedding-4b" not in r.unloaded, "the busy embedder stays"
    assert out.fits is False and out.deferred and out.working == ("vega-qwen3-embedding-4b",), "the load waits"
    from app.store import node_mode
    node_mode.switch("query", by="test")
    r = embed({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=21_250,
              cpu={"vega-qwen3-embedding-4b": 95.0})
    model_load.reset()
    model_evict.make_room(S, need=9_000 * MIB, horizon=NOW, for_what="louise-chat",
                          exclude=("louise-chat",), preempt=True, question=True, unload=True)
    assert "vega-qwen3-embedding-4b" in r.unloaded, "outside embed mode the question still pre-empts"


def test_in_embed_mode_the_idle_go_first_and_only_what_is_still_short_pages(embed):
    r = embed({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=22_800)
    _used(vega_qwen3_embedding_4b=0.2, omnivoice_cpp=2)              # the 4B in use, omnivoice 2 h idle
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",))
    assert r.unloaded == ["omnivoice-cpp"], "idle past the line: unloaded, even for the keeper's own load"
    assert out.fits and out.why == "paged" and out.paged > 0, "what it left short pages; the 4B stays"


def test_in_embed_mode_nothing_pages_beside_work(embed, monkeypatch):
    r = embed({"vega-qwen3-embedding-4b": 5_000, "omnivoice-cpp": 1_700}, extra_mib=21_250)
    _used(vega_qwen3_embedding_4b=0.2, omnivoice_cpp=0.1)
    monkeypatch.setattr(model_evict, "working_beside", lambda server, loading=(): ("vega-bge-m3",))
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits is False and out.deferred and r.unloaded == [], "the load waits (2026-11-30, D+A)"


# ---- page only: the keeper's preload over the card (operator, 2026-12-08) -------

def test_a_page_only_room_pages_in_query_mode_and_unloads_nothing(query):
    r = _full(query)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page_only=True)
    assert out.fits and out.why == "paged" and out.paged > 0 and r.unloaded == []


def test_a_page_only_room_under_the_hosts_floor_is_refused_and_unloads_nothing(query):
    r = _full(query)
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB    # 3 GiB over would cross it
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page_only=True)
    assert out.fits is False and out.deferred and "under its floor" in out.host
    assert r.unloaded == [] and r.calls["shutdown"] == 0, "the oldest real use does NOT go for it"
    assert "made only by paging" in out.why and "stays unloaded until it can be paged" in out.why
    said = [s for s in query.said if "is not paged" in s]
    assert len(said) == 1 and said[0].endswith("it stays unloaded until it can be paged")


def test_a_page_only_room_beside_work_waits_and_unloads_nothing(query, monkeypatch):
    from app.engines import model_pins
    r = _full(query)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-qwen3-embedding-4b", "worker embed wikipedia") is True
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of m", exclude=("m",),
                                page_only=True)
    assert out.fits is False and out.deferred and out.working == ("vega-qwen3-embedding-4b",)
    assert r.unloaded == [] and "nothing pages beside work" in out.why
    model_pins.release("worker embed wikipedia")


def test_a_page_only_room_where_the_rule_unloads_is_refused(card):
    r = _full(card)
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of m", exclude=("m",),
                                page_only=True)
    assert out.fits is False and r.unloaded == [], "outside a paging rule nothing pages, and nothing gives way"


# ---- A PERSON'S QUESTION'S LOAD PAGES AS ANY LOAD OF ITS MODE (operator, 2026-12-10) -------
# The question of 15:25Z (München): in query mode a question's load never paged; gutenberg's
# query encoder and the reranker were each refused by the host's floor, waited 30 s, and were
# dropped. The operator: "2 … yes" — a question's loads page like any query-mode load, and a
# step still short is dropped AT ONCE, never after 30 s. München's review of 685e20b5 (NOT
# READY): it unloaded models and then dropped the step all the same, paged beside a pin's work
# and its own, and let the plan's room page. Rule A stands for a question as for any load:
# nothing pages beside work (operator, 2026-11-30, "D+A").

def _question(r, **kw) -> model_evict.Outcome:
    return model_evict.make_room(S, horizon=NOW, page=True, preempt=True, question=True, **kw)


def test_a_question_s_load_pages_first_where_nothing_works_and_unloads_nothing(query):
    r = query({"louise-chat-35b": 21_000, "louise-translate-madlad": 5_000}, extra_mib=4_000)
    _used(louise_chat_35b=0.001, louise_translate_madlad=0.01)
    mine = {(S, "louise-chat-35b"), (S, "louise-translate-madlad")}
    out = _question(r, need=5_685 * MIB, for_what="vega-qwen3-embedding-4b", exclude=("vega-qwen3-embedding-4b",),
                    protect=mine)
    assert out.fits and out.why == "paged" and out.paged > 0, out.why
    assert r.unloaded == [] and r.calls["shutdown"] == 0


def test_a_question_s_load_never_pages_beside_its_own_work_and_waits_for_it(query, monkeypatch):
    """München's review, 3: the answer being written is work too — the GuC does not ask whose
    job's buffers it moved. The load waits for it as any load (a leg's query: a second), and
    pages once it has ended: a step with a fallback is no exception, since this wait ends."""
    from app.rage import dispatch
    r = query({"louise-chat-35b": 21_000, "louise-translate-madlad": 5_000}, extra_mib=4_000,
              cpu={"louise-chat-35b": 95.0})
    _used(louise_chat_35b=0.001, louise_translate_madlad=0.01)
    mine = {(S, "louise-chat-35b"), (S, "louise-translate-madlad")}
    out = _question(r, need=5_685 * MIB, for_what="vega-qwen3-embedding-4b", exclude=("vega-qwen3-embedding-4b",),
                    protect=mine)
    assert out.fits is False and out.deferred and out.paged == 0 and out.working == ("louise-chat-35b",)
    assert out.host == "" and r.unloaded == [] and "the load waits" in out.why
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 5_685 * MIB)
    monkeypatch.setattr(model_evict, "horizon_for", lambda server, model: NOW)
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        r.cpu["louise-chat-35b"] = 0.0                  # the answer's sentence is written
        model_load.reset()
    clock = iter(float(i) for i in range(1_000))
    with dispatch.searching(), model_evict.step_goes_on_without():
        for m in ("louise-chat-35b", "louise-translate-madlad"):
            model_evict.question_asked(S, m)
        got = model_evict.before_load(S, "vega-qwen3-embedding-4b", sleep=sleep, clock=lambda: next(clock))
    assert got is not None and got.fits and got.why == "paged" and not got.dropped
    assert slept == [model_evict.WORK_POLL_S] and r.unloaded == []


def test_a_question_s_load_never_pages_beside_a_pins_work(query, monkeypatch):
    """München's repro of 685e20b5: a gate's pin, and the question's load said "paged"."""
    from app.engines import model_pins
    r = _full(query)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-qwen3-embedding-4b", "worker gate x") is True
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits is False and out.deferred and out.paged == 0 and out.why != "paged"
    assert out.working == ("vega-qwen3-embedding-4b",) and r.unloaded == []
    model_pins.release("worker gate x")


def test_a_question_s_load_stops_the_busy_model_it_does_not_use_and_pages_the_rest(query):
    """The busy describer goes (a question pre-empts, 2026-12-07) and nothing then works beside
    the load: what is short pages. The idle model that cannot park stays, and is paged — the
    fewest stops (München's review: 685e20b5 stopped it too)."""
    r = query({"louise-chat-35b": 21_000, "vega-dar-legal-it": 2_000, "louise-describe-35b": 3_000},
              extra_mib=4_000, cpu={"louise-describe-35b": 95.0})
    _used(louise_chat_35b=0.001, vega_dar_legal_it=5, louise_describe_35b=0.01)
    out = _question(r, need=8_000 * MIB, for_what="louise-rerank-nemotron-1b",
                    exclude=("louise-rerank-nemotron-1b",), protect={(S, "louise-chat-35b")})
    assert r.unloaded == ["louise-describe-35b"], "the busy one it does not use; dar-legal stays"
    assert out.fits and out.why == "paged" and 0 < out.paged < 8_000 * MIB


def test_a_question_s_load_the_host_cannot_take_stops_nothing(query):
    """München's repro of 685e20b5: the describer was stopped AND the step deferred. What the
    giving way would leave short is checked against the host BEFORE anything gives way."""
    r = query({"louise-chat-35b": 21_000, "louise-describe-35b": 1_000}, extra_mib=9_000,
              cpu={"louise-describe-35b": 95.0})
    _used(louise_chat_35b=0.001, louise_describe_35b=0.01)
    query.host["available"] = 2 * GIB
    out = _question(r, need=8_000 * MIB, for_what="m", exclude=("m",), protect={(S, "louise-chat-35b")})
    assert out.fits is False and out.deferred and out.working == () and "under its floor" in out.host
    assert r.unloaded == [] and r.calls["shutdown"] == 0
    assert "the load waits" not in out.why, "nothing waits for the host (München's review, 5)"


def test_a_question_s_load_unloads_nothing_on_a_host_it_cannot_read(query):
    """München's review, 4: an unread host let the load page. A question unloads nothing on a
    promise it cannot check; unloads that make the WHOLE room need no host, and are made."""
    r = _full(query)
    query.host["available"] = None
    out = _question(r, need=12_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits is False and out.deferred and out.host == "the host's memory cannot be read"
    assert r.unloaded == []
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], \
        "the oldest use gives the whole room: nothing pages"


def test_the_plans_room_unloads_all_it_is_asked_or_nothing_and_never_pages(query):
    """München's review, 2: `question_card._lru_room` asks `preempt` without `question` — the room
    a question's PLAN needs, which `load_ahead` relies on making all or nothing. It never pages."""
    r = _full(query)
    out = model_evict.make_room(S, need=12_000 * MIB, horizon=NOW, for_what="the plan", preempt=True)
    assert out.fits is False and out.paged == 0 and r.unloaded == [], "cannot give all: gives nothing"
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the plan", preempt=True)
    assert out.fits and out.paged == 0 and out.why != "paged" and r.unloaded == ["vega-qwen3-embedding-4b"]


def test_two_loads_paging_at_once_never_cross_the_hosts_floor_together(query):
    """München's review, 4: two legs read MemAvailable before either paged. A page PROMISES its
    bytes under the lock it read the host with; the next one reads with them counted out, until
    the first load has ended and the host says what it holds."""
    _full(query)
    free = int(0.95 * 32_656 * MIB) - (5_000 + 1_700 + 21_250) * MIB
    short = 6_000 * MIB - free
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + short + 1_000 * MIB
    kw = {"need": 6_000 * MIB, "horizon": NOW - 100 * H, "page": True}
    assert model_evict.make_room(S, for_what="a", exclude=("a",), **kw).why == "paged"
    out = model_evict.make_room(S, for_what="b", exclude=("b",), **kw)
    assert out.fits is False and out.deferred and "promised to loads paging now" in out.why
    model_evict.load_ended(S, "a", True)
    assert model_evict.make_room(S, for_what="b", exclude=("b",), **kw).why == "paged"


def test_a_room_made_outside_a_load_ends_its_promise_with_the_block(query, monkeypatch):
    """München's review of dc32926a, B: the keeper's preload and the mode switch page a room and
    then warm; a warm that ends no load (the model found loaded, a runner unread, a raise before
    the load) told nobody, and the promise refused every other page for PAGING_HELD_S. The block
    the warm runs in ends it — but not while a load of the model is in flight: its end does."""
    _full(query)
    free = int(0.95 * 32_656 * MIB) - (5_000 + 1_700 + 21_250) * MIB
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + (6_000 * MIB - free) + 1_000 * MIB
    kw = {"need": 6_000 * MIB, "horizon": NOW - 100 * H, "page": True}
    assert model_evict.make_room(S, for_what="a", exclude=("a",), **kw).why == "paged"
    with model_evict.room_made(S, "a"):
        pass                                            # the warm found it loaded: no load ended
    assert model_evict.make_room(S, for_what="b", exclude=("b",), **kw).why == "paged"
    monkeypatch.setattr(model_load, "in_flight", lambda server, model: True)
    with model_evict.room_made(S, "b"):
        pass
    out = model_evict.make_room(S, for_what="c", exclude=("c",), **kw)
    assert out.deferred and "promised to loads paging now" in out.why, "b's load still runs: its promise stands"


def test_in_embed_mode_a_question_s_load_never_pages_beside_a_pins_work(embed, monkeypatch):
    """München's review of dc32926a, C: a question pre-empts, which cleared `working`, and embed
    mode's own page then went beside the pin of an embed batch — "paged". Embed mode is where the
    batches' pins are (the 11-30 DEVICE_LOST). It waits for the work, as any load."""
    from app.engines import model_pins
    # two EMBEDDERS, 12 and 6 minutes ago: none unloaded (only an embedder is kept by the 30 minutes, 2026-12-17)
    r = embed({"vega-qwen3-embedding-4b": 5_000, "vega-bge-m3": 1_700}, extra_mib=21_250)
    _used(vega_qwen3_embedding_4b=0.2, vega_bge_m3=0.1)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-qwen3-embedding-4b", "worker embed x") is True
    try:
        out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
        assert out.fits is False and out.deferred and out.paged == 0 and out.why != "paged"
        assert out.working == ("vega-qwen3-embedding-4b",) and r.unloaded == []
        assert "nothing pages beside it: the load waits" in out.why
    finally:
        model_pins.release("worker embed x")
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits and out.why == "paged" and r.unloaded == [], "the batch ended: the rest pages"


def test_a_question_s_plan_counts_a_park_at_what_it_took_off_the_card(query, monkeypatch):
    """München's review of dc32926a, E: a park gives back only the weights (bge-m3: 603 of
    939 MB). Counted whole, the plan parked one model alone, `_page` refused the rest and the
    step was dropped all the same. At what its last park took, the plan takes the other too."""
    r = query({"p": 3_000, "q": 2_000}, extra_mib=26_000)
    _used(p=5, q=9)
    monkeypatch.setattr(model_load, "parks", lambda server: frozenset({"p"}))
    monkeypatch.setattr(model_evict, "_may_park", lambda server, model: True)
    given: list[str] = []

    def give_back(server, v):
        given.append(v.model)
        return (model_evict.PARKED, 1_000 * MIB) if v.model == "p" else (model_evict.UNLOADED, v.size)
    monkeypatch.setattr(model_evict, "give_back", give_back)
    model_evict._park_gave[(model_load.server_of(S), "p")] = 1_000 * MIB
    short = 6_000 * MIB - (int(0.95 * 32_656 * MIB) - 31_000 * MIB)
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + short - 3_000 * MIB + 500 * MIB
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert given == ["p", "q"], ("p at the 1,000 MiB its park takes: the host could not take the rest alone; "
                                 "a park before a stop (docs/notes/room-order.md §4.3)")
    assert out.fits and out.why == "paged", out.why


def test_a_question_s_own_models_go_last_the_one_needed_furthest_first():
    """Belady's MIN (1966): the chain makes the future known (operator, 2026-12-10)."""
    L = model_evict.Loaded
    loaded = [L("b", 1, NOW - H), L("c", 1, NOW - H), L("a", 1, NOW - 2 * H), L("d", 1, NOW - 3 * H, busy=True)]
    from app.engines import room_order

    def order(**kw):
        return [v.model for v in room_order.plan(S, model_evict.eligible(loaded, NOW, preempt=True), question=True,
                                                 query=True, series=[], current=[], mode="query", scope=set(),
                                                 **kw).order]
    # the order is the room's (docs/notes/room-order.md §4.3): a chain's models are needed soon, after the rest;
    # between equal costs, the one needed furthest ahead first (Bélády)
    assert order(next_use={"b": 1, "c": 3}.get) == ["a", "d", "c", "b"], \
        "those no question needs first (idle before busy), then the furthest"
    assert order() == ["a", "b", "c", "d"], "without a chain: H, then idle before busy"


def test_a_question_s_own_model_gives_way_only_by_parking_while_the_host_can_take_a_page(query):
    """"Both: parked where possible, else paged" (operator, 2026-12-10): the translator the
    chain needs again cannot park, so it stays and is paged — stopped only where the host's
    floor refuses the page."""
    def run(available_mib: int) -> list[str]:
        model_evict.reset()
        model_load.reset()                              # the next /system answer is this card's
        r = query({"louise-translate-madlad": 5_000, "omnivoice-cpp": 1_700, "louise-describe-35b": 3_000},
                  extra_mib=21_000, cpu={"louise-describe-35b": 95.0})
        _used(louise_translate_madlad=9, omnivoice_cpp=5, louise_describe_35b=0.01)
        query.host["available"] = available_mib * MIB
        out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",),
                        next_use=lambda k: {"louise-translate-madlad": 2}.get(k[1]))
        assert out.fits, out.why
        return r.unloaded
    floor = 12 * 1_024 + resident.CONTEXT_RESERVE // MIB
    assert run(28 * 1_024) == ["louise-describe-35b"], "the busy one goes, the rest pages"
    assert run(floor + 500) == ["omnivoice-cpp", "louise-describe-35b", "louise-translate-madlad"], \
        "the host takes no page: its own goes too, after every other"


def test_a_question_s_step_with_a_fallback_is_dropped_at_once_and_the_answer_keeps_its_wait(query, monkeypatch):
    from app.rage import dispatch
    _full(query)
    query.host["available"] = 2 * GIB
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 6_000 * MIB)
    slept: list[float] = []
    clock = iter(float(i) for i in range(1_000))
    kw = {"sleep": slept.append, "clock": lambda: next(clock)}
    with dispatch.searching():
        for m in ("vega-qwen3-embedding-4b", "omnivoice-cpp"):        # the question's own: nothing gives way
            model_evict.question_asked(S, m)
        with model_evict.step_goes_on_without():                     # the dense leg: the text leg goes on
            got = model_evict.before_load(S, "vega-nemotron-3-embed-1b", **kw)
        assert got is not None and got.deferred and got.question and got.dropped and slept == []
        assert "would page to a host with 2,048 MiB available" in got.why
        said = [s for s in query.said if "not loaded for the question" in s]
        assert len(said) == 1 and "dropped at once" in said[0]
        got = model_evict.before_load(S, "louise-chat-35b", **kw)    # the answer: no fallback
        assert got is not None and got.deferred and not got.dropped and slept, "it keeps its bounded wait"
        slept.clear()
        with model_use.not_work(), model_evict.step_goes_on_without():   # Louise's own load keeps its wait
            got = model_evict.before_load(S, "vega-nemotron-3-embed-1b", **kw)
        assert got is not None and got.deferred and not got.question and not got.dropped and slept


def test_a_dropped_load_is_deferred_with_no_wait_in_its_bound(query, monkeypatch):
    """München's review, 5: the LoadDeferred of a dropped step said a 30 s bound nothing waited."""
    got = model_evict.Outcome(False, 6_000 * MIB, 0, why="m needs 6,000 MiB — the host", host="short",
                              question=True, dropped=True)
    monkeypatch.setattr(model_evict, "before_load", lambda server, model: got)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset())
    with pytest.raises(model_load.LoadDeferred) as e:
        model_load.ensure_loaded(S, "m", lambda bound: None, caller="query")
    assert e.value.bound_s == 0.0
    monkeypatch.setattr(model_evict, "before_load", lambda server, model: replace(got, dropped=False))
    with pytest.raises(model_load.LoadDeferred) as e:
        model_load.ensure_loaded(S, "m", lambda bound: None, caller="query")
    assert e.value.bound_s == model_evict.WORK_WAIT_S


def test_a_question_s_load_unloads_as_before_where_the_rule_does_not_page(card):
    """Custom mode, the file's "unload": no page is planned that `_page` would refuse."""
    r = _full(card)
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"]


def test_a_question_s_load_whose_paged_load_failed_gets_its_room_by_unloading(query):
    r = _full(query)
    assert _question(r, need=6_000 * MIB, for_what="m", exclude=("m",)).why == "paged"
    model_evict.load_ended(S, "m", False)                # it did not load over the line
    out = _question(r, need=6_000 * MIB, for_what="m", exclude=("m",))
    assert out.fits and out.paged == 0 and r.unloaded == ["vega-qwen3-embedding-4b"], out.why


# ---- in embed mode the card goes back to the embedders after a question --------

def _over(embed, **kw) -> Runner:
    """A card 3,376 MiB over its line after a question: the chat model and
    the translator paged in beside an embedder, omnivoice idle for hours."""
    r = embed({"louise-chat": 9_700, "louise-translate-madlad": 8_000, "vega-qwen3-embedding-4b": 5_000,
               "omnivoice-cpp": 1_700}, extra_mib=10_000, **kw)
    _used(louise_chat=0.1, louise_translate_madlad=0.05, vega_qwen3_embedding_4b=9, omnivoice_cpp=5)
    return r


def test_in_embed_mode_the_idle_non_embedders_give_the_card_back_in_the_room_s_order(embed):
    """The B70's hang: "a full card in embed mode with a 9.7 GB non-encoder"
    (2026-12-14, 12-15). The embedder, idle for 9 h, is never touched. In embed mode none of
    them is needed soon: they go by GreedyDual-Size, the cheapest to bring back per GiB first
    (docs/notes/room-order.md §4.3), until the room is covered."""
    r = _over(embed)
    gone = model_evict.give_back_to_embedders(S, why="corpus work resumes after a question")
    assert gone == ("louise-translate-madlad",) and r.unloaded == ["louise-translate-madlad"], \
        "MADLAD alone covers the 3,376 MiB, at the lowest cost per GiB"
    assert "vega-qwen3-embedding-4b" in r.models and "louise-chat" in r.models and "omnivoice-cpp" in r.models
    said = [s for s in embed.said if "gave the embedders their card back" in s]
    assert len(said) == 1 and "3,376 MiB over its 0.95 line" in said[0] and "operator, 2026-12-17" in said[0]
    assert model_evict.give_back_to_embedders(S, why="again") == (), "under the line: nothing"


def test_the_card_is_given_back_only_in_embed_mode_and_never_under_a_question(embed, monkeypatch):
    r = _over(embed)
    monkeypatch.setattr(resident, "_question_now", lambda: True)
    assert model_evict.give_back_to_embedders(S, why="t") == () and r.unloaded == [], "a person's question"
    monkeypatch.setattr(resident, "_question_now", lambda: False)
    monkeypatch.setattr(model_evict, "embed_mode", lambda: False)
    assert model_evict.give_back_to_embedders(S, why="t") == () and r.unloaded == [], "query/custom mode"


def test_a_busy_or_pinned_non_embedder_keeps_its_place(embed):
    r = _over(embed, cpu={"omnivoice-cpp": 95.0}, pinned=("louise-chat",))
    assert model_evict.give_back_to_embedders(S, why="t") == ("louise-translate-madlad",)
    assert r.unloaded == ["louise-translate-madlad"], "what is left to give, still short: said, never forced"


# ---- a question's load may be late in embed mode (operator, 2026-12-17) --------

def test_in_embed_mode_a_question_s_load_waits_late_beside_the_embedders_work(embed, monkeypatch):
    """"a late load of chat and query related models shall be absolutely
    tollerated"; "Query timeouts shall be set accordingly" — 30 s + 120 s."""
    got = model_evict.Outcome(False, 6_000 * MIB, 0, why="m needs 6,000 MiB — work beside it", question=True,
                              working=("vega-qwen3-embedding-4b",))
    monkeypatch.setattr(model_evict, "room_before_load", lambda server, model: got)
    t = [0.0]
    kw = dict(sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    assert model_evict.late_s() == model_evict.EMBED_MODE_LATE_S == 120.0
    model_evict.before_load(S, "louise-chat", **kw)
    assert t[0] >= model_evict.WORK_WAIT_S + model_evict.EMBED_MODE_LATE_S
    t[0] = 0.0
    monkeypatch.setattr(model_evict, "room_before_load", lambda server, model: replace(got, question=False))
    model_evict.before_load(S, "louise-chat", **kw)
    assert model_evict.WORK_WAIT_S <= t[0] < model_evict.WORK_WAIT_S + 2, "work's own load: as before"
    t[0] = 0.0
    monkeypatch.setattr(model_evict, "room_before_load", lambda server, model: got)
    monkeypatch.setattr(model_evict, "embed_mode", lambda: False)
    assert model_evict.late_s() == 0.0
    model_evict.before_load(S, "louise-chat", **kw)
    assert model_evict.WORK_WAIT_S <= t[0] < model_evict.WORK_WAIT_S + 2, "query/custom mode: as before"


def test_in_embed_mode_a_question_s_deferral_and_load_bound_say_the_late_wait(embed, monkeypatch):
    got = model_evict.Outcome(False, 6_000 * MIB, 0, why="m — work beside it", question=True,
                              working=("vega-qwen3-embedding-4b",))
    monkeypatch.setattr(model_evict, "before_load", lambda server, model: got)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset())
    with pytest.raises(model_load.LoadDeferred) as e:
        model_load.ensure_loaded(S, "louise-chat", lambda bound: None, caller="query")
    assert e.value.bound_s == model_evict.WORK_WAIT_S + model_evict.EMBED_MODE_LATE_S == 150.0
    monkeypatch.setattr(model_evict, "before_load", lambda server, model: None)
    bounds: list[float] = []
    monkeypatch.setattr(model_evict, "question_asked", lambda server, model: frozenset({(S, "louise-chat")}))
    model_load.ensure_loaded(S, "louise-chat", lambda bound: bounds.append(bound), caller="query")
    monkeypatch.setattr(model_evict, "question_asked", lambda server, model: None)
    model_load.reset()
    model_load.ensure_loaded(S, "louise-chat", lambda bound: bounds.append(bound), caller="worker")
    base = model_load.load_timeout_s("louise-chat")
    assert bounds == [base + model_evict.EMBED_MODE_LATE_S, base], "a question's load only"


# ---- B3: A CONVERSATION'S MODELS ARE NOT UNLOADED FOR A LOAD THAT IS NOT A QUESTION'S ----------------
# (docs/notes/voice-first.md §10.1; 2026-12-17 19:52:32: a translation load that was no question's,
# the host's floor refusing the page, unloaded the 35B "last used 0 min ago")

def _conversation(query) -> Runner:
    """A full card in query mode: the chat model used a minute ago, an
    encoder used two hours ago; the host under its floor, so nothing pages."""
    r = query({"louise-chat-35b": 21_000, "vega-qwen3-embedding-4b": 5_000}, extra_mib=1_250)
    _used(louise_chat_35b=1 / 60, vega_qwen3_embedding_4b=2)
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    return r


def test_a_load_that_is_no_questions_never_unloads_a_model_the_conversation_used(query):
    r = _conversation(query)
    out = model_evict.make_room(S, need=8_000 * MIB, horizon=time.time(), for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",))
    assert "louise-chat-35b" not in r.unloaded, "used a minute ago: the conversation's"
    assert r.unloaded == ["vega-qwen3-embedding-4b"] or not out.fits


def test_what_the_conversation_used_alone_cannot_give_way_and_the_load_is_not_made(query):
    r = query({"louise-chat-35b": 26_000}, extra_mib=1_250)
    _used(louise_chat_35b=1 / 60)
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    out = model_evict.make_room(S, need=8_000 * MIB, horizon=time.time(), for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",))
    assert not out.fits and r.unloaded == [] and r.calls["shutdown"] == 0


def test_past_the_conversation_the_oldest_real_use_goes_as_before(query):
    r = query({"louise-chat-35b": 26_000}, extra_mib=1_250)
    _used(louise_chat_35b=(model_evict.CONVERSATION_S + 60) / H)
    with resident._lock:                     # MADLAD is the node's translation model: tier 1, as the chat (B2)
        resident._last = {(S, "louise-translate-madlad"): resident.Resident(S, "louise-translate-madlad",
                                                                            ("translation",))}
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    out = model_evict.make_room(S, need=8_000 * MIB, horizon=time.time(), for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",))
    assert out.fits and r.unloaded == ["louise-chat-35b"]
    said = [s for s in query.said if "card: unloaded louise-chat-35b" in s]
    assert len(said) == 1 and "asked by work outside a question" in said[0] and "thread " in said[0], \
        "every unload names who asked for the room"


def test_in_embed_mode_the_conversation_rule_does_not_apply(card):
    r = card({"louise-chat-35b": 26_000}, extra_mib=1_250)
    _used(louise_chat_35b=1 / 60)
    out = model_evict.make_room(S, need=8_000 * MIB, horizon=time.time(), for_what="m", exclude=("m",))
    assert out.fits and r.unloaded == ["louise-chat-35b"], "custom mode: the 2026-11-16 rule, unchanged"


# ---- one chat model at a time: the load's own room (2026-12-21) ----------------------------------

CHAT_9B, CHAT_35B = "louise-chat-qwen3.5-9b-q4-p0", "louise-chat-qwen3.6-35b-a3b"


def _the_card_of_13_23(query, **kw) -> Runner:
    """The B70 at 13:23Z, 2026-12-21, query mode: the 9B chat model of embed mode
    still loaded (9.7 GB), an idle embedder, the voices of the question, ~1.5 GB
    free under the line; the host 26 GB available."""
    r = query({CHAT_9B: 9_749, "vega-qwen3-embedding-4b": 4_852, "louise-tts-omnivoice": 2_741,
               "louise-speech-b70": 2_522}, extra_mib=9_659, **kw)
    _used(vega_qwen3_embedding_4b=1)
    query.host["available"] = 26_023 * MIB
    return r


def _the_questions_load(**kw):
    own = {(S, CHAT_9B), (S, "louise-tts-omnivoice"), (S, "louise-speech-b70")}
    return model_evict.make_room(S, need=24_339 * MIB, horizon=NOW, for_what=CHAT_35B, exclude=(CHAT_35B,),
                                 page=True, preempt=True, question=True, protect=own, **kw)


def test_the_chat_model_a_chat_load_replaces_gives_its_room(query):
    """ONE CHAT MODEL AT A TIME is LocalAI's `concurrency_groups` (app/engines/
    chat_group.py): loading the 35B evicts the 9B first, whoever protects it.
    The room counted the 9B as staying: what was left would have paged past
    the host's floor, the load waited its 30 s and the follow-ups were dropped
    (München, 13:23Z). Its 9.7 GB are the load's room; Louise unloads nothing
    of it — LocalAI does, with the load."""
    r = _the_card_of_13_23(query)
    out = _the_questions_load()
    assert out.fits and not out.deferred and not out.host, out.why
    assert CHAT_9B not in r.unloaded, "LocalAI's group unloads it with the load, not Louise"
    assert model_evict.group_mates(S, (CHAT_35B,), model_load.held_sizes(S), {}, (), (), ()) == \
        {CHAT_9B: 9_749 * MIB}


def test_a_busy_chat_model_is_work_beside_the_load_and_gives_no_room(query):
    """LocalAI's group WAITS for a busy one (its loader retries): until it ends
    its memory is held, and it is work beside the load — nothing pages beside it."""
    r = _the_card_of_13_23(query, cpu={CHAT_9B: 90.0})
    out = _the_questions_load()
    assert out.fits is False and CHAT_9B not in r.unloaded
    assert f"{CHAT_9B}'s" not in out.why, "a busy one is not counted as given"


def test_only_a_chat_load_counts_its_group_mates_and_never_a_pinned_parked_or_elsewhere_one():
    held = {CHAT_9B: (1, 9_000), "louise-describe-x": (2, 5_000), "vega-bge-m3": (3, 1_000),
            "louise-sum-y": (4, 2_000), "louise-chat-z": (5, 3_000), "louise-chat-w": (6, 0)}
    got = model_evict.group_mates(S, (CHAT_35B,), held, {"louise-chat-z": 50.0},
                                  pins={(S, "louise-sum-y")}, elsewhere=set(), parked=set())
    assert got == {CHAT_9B: 9_000, "louise-describe-x": 5_000}, "busy, pinned and empty ones are not given"
    assert model_evict.group_mates(S, ("vega-bge-m3",), held, {}, (), (), ()) == {}, "an encoder evicts no chat model"
    assert model_evict.group_mates(S, (CHAT_35B,), held, {}, (), {(S, CHAT_9B)}, {"louise-describe-x"}) == \
        {"louise-sum-y": 2_000, "louise-chat-z": 3_000}, "on another card or parked: not this load's room"


# ---- A LOAD WHOSE FILE SAYS IT CANNOT PAGE (2026-12-23, the mic's speech model) ------------
# 19:53:24Z, query mode: louise-speech-b70 (GGML_SYCL_PARKABLE=1, `park: true`) was let over the
# card; "the device refused memory for a parkable buffer (0 of 1310 MiB committed)", the mic's
# transcription failed and nothing was unloaded. A parkable buffer is physical memory committed
# into a reserved range: it needs real free VRAM, and the driver pages no one for it. Whether a
# load can page is in the model's own file, known BEFORE the load.

OURS = "louise-sycl-f16-llama-cpp-2e4a80fb0fc3-stack-7c301a7ba437"


def test_a_models_room_class_is_read_from_its_own_file():
    c = model_load.classify
    P, K, N = model_load.PAGEABLE, model_load.PARKABLE, model_load.NEITHER
    assert c({"backend": OURS}) == P and c({"backend": "vega-louise-llama-cpp", "env": {"GGML_SYCL_ENABLE_DNN": "0"}}) == P
    assert c({"backend": "vega-llama-cpp", "env": ["GGML_SYCL_ENABLE_DNN=0"]}) == P, "a list of NAME=value too"
    speech = {"backend": OURS, "park": True, "env": {"GGML_SYCL_PARKABLE": "1", "GGML_SYCL_PARK_VERIFY": "1"}}
    assert c(speech) == K, "the mic's speech model of 19:53Z"
    assert c({**speech, "park": False}) == N, "a parkable pool LocalAI is not told it may park"
    assert c({"backend": OURS, "env": {"GGML_SYCL_PARKABLE": "0"}}) == P
    assert c({"backend": OURS, "env": {"GGML_SYCL_BMG_VRAM_CHECK": "1"}}) == N, "refuses what the card cannot hold"
    assert c({"backend": OURS, "env": {"GGML_SYCL_BMG_VRAM_CHECK": "0"}}) == P, "engine 0019's default"
    for cpu in ("vega-louise-llama-cpp-cpu", "louise-cpu-llama-cpp-b0e3c81ba3cd"):
        assert c({"backend": cpu}) == P, "a CPU build's weights are host memory, which the kernel pages"
    assert model_load.PAGEABLE_BACKENDS.index("vega-louise-llama-cpp-cpu") < \
        model_load.PAGEABLE_BACKENDS.index("vega-louise-llama-cpp"), "named for itself, not caught by the card's prefix"
    for other in ("llama-cpp", "vega-louise-openvino", "vega-louise-python-20261220", "speaker-recognition"):
        assert c({"backend": other}) == N, other
    assert c({}) is None and c({"backend": " "}) is None, "no backend named: not known, today's rule"


def test_room_class_reads_the_runners_config_without_loading_and_says_none_when_unread(card, monkeypatch):
    from types import SimpleNamespace
    from app.engines import httpc
    answers = {"speech": {"name": "speech", "backend": OURS, "park": True, "env": {"GGML_SYCL_PARKABLE": "1"}},
               "madlad": {"name": "madlad", "backend": OURS}}
    asked = []

    def get(url, **_kw):
        asked.append(url)
        m = url.rsplit("/", 1)[1]
        if m not in answers:
            raise OSError("unreachable")
        return SimpleNamespace(status_code=200, json=lambda: answers[m])
    monkeypatch.setattr(httpc, "get", get)
    model_load.reset()
    assert model_load.room_class(S, "speech") == "parkable" and model_load.room_class(S, "madlad") == "pageable"
    assert model_load.room_class(S, "gone") is None, "not known: the caller keeps today's rule"
    n = len(asked)
    assert model_load.room_class(S, "speech") == "parkable" and len(asked) == n, "read once per CONFIG_TTL_S"
    assert all("/api/models/config-json/" in u for u in asked)


def test_a_model_that_is_neither_is_refused_unless_the_operator_permits_it(isolated_config, config_dir, monkeypatch):
    classes = {"rerank-ov": "neither", "madlad": "pageable", "speech": "parkable", "unread": None}
    monkeypatch.setattr(model_load, "room_class", lambda url, m, max_age_s=None: classes[m])
    got = model_load.unpermitted(S, "rerank-ov")
    assert isinstance(got, model_load.LoadRefused) and "neither pageable nor parkable" in str(got)
    assert "permitted_unpageable" in str(got)
    for m in ("madlad", "speech", "unread"):
        assert model_load.unpermitted(S, m) is None, m
    (config_dir / "platform.toml").write_text('[models]\npermitted_unpageable = ["rerank-ov"]\n', encoding="utf-8")
    assert model_load.unpermitted(S, "rerank-ov") is None, "the operator's permission"
    (config_dir / "platform.toml").write_text('[models]\n', encoding="utf-8")
    assert model_load.unpermitted(S, "rerank-ov") is not None, "the file's list replaces, the default names only the four"
    (config_dir / "platform.toml").write_text('[models]\npermitted_unpageable = "rerank-ov"\n', encoding="utf-8")
    with pytest.raises(ScheduleError, match="a list of model names"):
        platform_config.load()


def test_the_operators_four_are_permitted_by_default(isolated_config):
    """2026-12-23: "Those four models are allowed" — the models the project uses that
    are neither pageable nor parkable: PubMed's reranker and encoder, the legal encoder."""
    assert set(platform_config.load().models.permitted_unpageable) == {
        "louise-rerank-medcpt", "vega-medcpt-article-ov", "vega-medcpt-article-ov--gate",
        "vega-dar-legal-it", "vega-dar-legal-it--gate", "vega-dar-legal-it-cpu"}


def test_a_refused_model_is_never_sent_a_load_and_no_room_is_made_for_it(monkeypatch):
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: set())
    monkeypatch.setattr(model_load, "parked", lambda server: set())
    monkeypatch.setattr(model_load, "unpermitted", lambda url, m: model_load.LoadRefused("no", model=m))
    made, warmed = [], []
    monkeypatch.setattr(model_load, "_make_room", lambda server, m: made.append(m))
    with pytest.raises(model_load.LoadRefused):
        model_load.ensure_loaded(S, "rerank-ov", lambda b: warmed.append(b), caller="test", max_age_s=0)
    assert made == [] and warmed == []


def _cannot_page(monkeypatch, *models: str) -> None:
    monkeypatch.setattr(model_load, "room_class",
                        lambda url, m, max_age_s=None: "parkable" if m in models else "pageable")


def test_in_query_mode_a_load_that_cannot_page_gets_its_room_by_the_room_order(query, monkeypatch):
    r = _full(query)
    _cannot_page(monkeypatch, "louise-speech-b70")
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-speech-b70",
                                exclude=("louise-speech-b70",), page=True)
    assert out.fits and out.paged == 0 and out.why != "paged", out.why
    assert r.unloaded, "a model gave its room: the load was never let over the card"
    said = [s for s in query.said if "louise-speech-b70 is not let over the card" in s]
    assert len(said) == 1 and "its file makes it parkable, not pageable" in said[0]


def test_in_query_mode_a_load_that_can_page_still_pages(query, monkeypatch):
    r = _full(query)
    _cannot_page(monkeypatch, "louise-speech-b70")
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="louise-translate-madlad",
                                exclude=("louise-translate-madlad",), page=True)
    assert out.fits and out.why == "paged" and r.unloaded == []


def test_a_question_s_load_that_cannot_page_unloads_instead_of_paging(query, monkeypatch):
    r = query({"louise-chat-35b": 21_000, "louise-translate-madlad": 5_000}, extra_mib=4_000)
    _used(louise_chat_35b=0.001, louise_translate_madlad=0.01)
    _cannot_page(monkeypatch, "louise-speech-b70")
    out = _question(r, need=5_685 * MIB, for_what="louise-speech-b70", exclude=("louise-speech-b70",),
                    protect={(S, "louise-chat-35b")})
    assert out.fits and out.paged == 0 and r.unloaded == ["louise-translate-madlad"], (out.why, r.unloaded)


def test_a_page_only_preload_that_cannot_page_stays_unloaded_and_unloads_nothing(query, monkeypatch):
    r = _full(query)
    _cannot_page(monkeypatch, "m")
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW, for_what="the preload of m", exclude=("m",),
                                page_only=True)
    assert out.fits is False and r.unloaded == [] and "stays unloaded until it can be paged" in out.why


# ---- B2 OVER THE HORIZON: in query mode a lower tier gives way whatever its last use --------------------
# (docs/notes/room-order.md §9; München, 2026-12-25: the 35B's preload deferred 70 min at the switch,
# every encoder and reranker touched since the 35B's own last use "used more recently … from the horizon")

def _tiers(**roles: tuple[str, ...]) -> None:
    with resident._lock:
        resident._last = {(S, m.replace("_", "-")): resident.Resident(S, m.replace("_", "-"), r)
                          for m, r in roles.items()}


def _switch_card(query) -> Runner:
    """The card at the switch: an encoder and a reranker used a minute ago, the
    35B last used hours ago; the host 1 GB over its floor, so a page covers
    little of the 20 GB the 35B needs."""
    r = query({"vega-nemotron-3-embed-1b": 9_000, "louise-rerank-nemotron-1b": 3_000,
               "louise-translate-madlad": 8_000}, extra_mib=1_250)
    _used(vega_nemotron_3_embed_1b=1 / 60, louise_rerank_nemotron_1b=1 / 60,
          louise_translate_madlad=1 / 60, louise_chat_35b=5)
    _tiers(vega_nemotron_3_embed_1b=("encoder", "query encoder"), louise_rerank_nemotron_1b=("reranker",),
           louise_translate_madlad=("translation",), louise_chat_35b=("chat",))
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    return r


def test_the_chat_models_preload_takes_the_lower_tiers_whatever_their_last_use(query):
    r = _switch_card(query)
    old = time.time() - 5 * H
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=old, for_what="the preload of louise-chat-35b",
                                exclude=("louise-chat-35b",))
    assert out.fits, out.why
    assert "louise-translate-madlad" not in r.unloaded, "MADLAD is tier 1, the chat model's own: K13 and B3 bind"
    assert set(r.unloaded) <= {"vega-nemotron-3-embed-1b", "louise-rerank-nemotron-1b"} and r.unloaded


def test_with_only_its_own_tier_left_the_chat_models_preload_is_deferred(query):
    r = query({"louise-translate-madlad": 26_000}, extra_mib=1_250)
    _used(louise_translate_madlad=1 / 60, louise_chat_35b=5)
    _tiers(louise_translate_madlad=("translation",), louise_chat_35b=("chat",))
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=time.time() - 5 * H,
                                for_what="the preload of louise-chat-35b", exclude=("louise-chat-35b",))
    assert not out.fits and r.unloaded == []


def test_a_never_used_chat_model_still_takes_only_the_lower_tiers(query):
    r = _switch_card(query)
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=None, for_what="the preload of louise-chat-35b",
                                exclude=("louise-chat-35b",))
    assert out.fits and "louise-translate-madlad" not in r.unloaded and r.unloaded


def test_a_busy_lower_tier_model_still_stays(query, monkeypatch):
    r = query({"vega-nemotron-3-embed-1b": 26_000}, extra_mib=1_250)
    _used(vega_nemotron_3_embed_1b=1 / 60, louise_chat_35b=5)
    _tiers(vega_nemotron_3_embed_1b=("encoder",), louise_chat_35b=("chat",))
    r.cpu["vega-nemotron-3-embed-1b"] = 100.0
    query.host["available"] = 12 * GIB + resident.CONTEXT_RESERVE + 1_000 * MIB
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=time.time() - 5 * H,
                                for_what="the preload of louise-chat-35b", exclude=("louise-chat-35b",))
    assert not out.fits and r.unloaded == [], "K3: a busy model goes only to a person's question"


def test_a_lower_tier_load_still_takes_nothing_used_since_from_a_higher_tier_or_its_own(query):
    r = _switch_card(query)
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=time.time() - 5 * H,
                                for_what="the preload of vega-bge-m3", exclude=("vega-bge-m3",))
    assert r.unloaded == [] and not out.fits


def test_in_custom_mode_the_horizon_binds_every_tier(card):
    r = card({"vega-nemotron-3-embed-1b": 26_000}, extra_mib=1_250)
    _used(vega_nemotron_3_embed_1b=1 / 60, louise_chat_35b=5)
    _tiers(vega_nemotron_3_embed_1b=("encoder",), louise_chat_35b=("chat",))
    out = model_evict.make_room(S, need=20_000 * MIB, horizon=time.time() - 5 * H, for_what="louise-chat-35b",
                                exclude=("louise-chat-35b",))
    assert r.unloaded == [] and not out.fits, "custom mode: the 2026-11-16 horizon, unchanged"
