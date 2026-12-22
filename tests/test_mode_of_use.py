"""The node's two modes of use — EMBED and CHAT (operator, 2026-11-25).

  "1. embed mode, intended for heavy embedding (system RAM mostly consumed by
   embedders) in which the smaller chat model is used  2. chat mode in which
   the 35B model is used (system RAM mostly consumed by chat model and
   embedders paging).  3. In embed mode switch to run all  4. In system tab
   shall be selectable for chat mode a run mode among download/seeding,
   seeding or pause.  5. For both modes a network budged shall be settable
   6. The current chat model setting becomes 2 chat settings, large one and a
   small one  7. The mode shall be selectable through the api as well for
   cron jobs"

One switch moves the chat model, the run mode and the network budget
(app/store/node_mode.py); which mode the node is in is the node's state and
survives a restart, what each mode means is platform.toml's.
"""
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.store import config, db, node_mode, node_state, platform_config
from app.surfaces import louise
from app.node import worker_models
from app.node import worker_shared
from app.transfer import schedule as sched
from app.transfer.clock import FakeClock
from app.transfer.manager import Direction, TransferManager

MB = 1_000_000


@pytest.fixture
def platform(monkeypatch):
    """This test's platform.toml, and config's chat model resolved from it
    (an earlier test's static patch of CHAT_MODEL undone)."""
    for name in ("CHAT_MODEL", "TRANSLATE_MODEL"):
        if name in vars(config):
            monkeypatch.delattr(config, name)
    monkeypatch.setattr(config, "ENV_CHAT_MODEL", "chat-env")
    path = Path(os.environ["CONFIG_DIR"]) / "platform.toml"

    def write(text: str) -> Path:
        path.write_text(text, encoding="utf-8")
        os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
        return path
    return write


# ---------------- platform.toml: [modes] and the two chat settings ----------------

def test_a_file_that_says_nothing_has_both_modes_on_download_and_seed_and_no_budget(platform):
    pc = platform_config.load()
    assert pc.modes.network("embed") == pc.modes.network("query") == "download-seed", \
        "the first of the three the operator named"
    assert pc.modes.network("custom") is None, "custom: its run mode says what the network does"
    assert pc.modes.budget("embed") == (None, None) and pc.modes.budget("query") == (None, None)
    assert pc.modes.budget("custom") == (None, None)
    assert pc.models.chat_large is None and pc.models.chat_small is None


def test_modes_reads_each_modes_network_choice_and_budget(platform):
    # operator: "set for each embed/query mode, a cron job then simply switches that"
    platform('[modes]\nembed_network = "seed"\nquery_network = "none"\nembed_down_max = "400Mbit"\n'
             'embed_up_max = "40Mbit"\nchat_down_max = "20MB"\n')
    m = platform_config.load().modes
    assert (m.network("embed"), m.network("query"), m.network("chat")) == ("seed", "none", "none")
    assert m.budget("embed") == (50 * MB, 5 * MB), "[budget]'s grammar: bits and bytes"
    assert m.budget("query") == m.budget("chat") == (20 * MB, None), \
        "a direction the mode does not set is [budget]'s; query mode's keys keep the first name"
    assert m.written("chat_down_max") == "20MB" and m.written("chat_up_max") == ""


@pytest.mark.parametrize("run, network", [("acquire-only", "download-seed"), ("seed-only", "seed"),
                                          ("paused", "none")])
def test_the_mornings_chat_run_is_read_as_query_modes_network_choice(platform, run, network):
    platform(f'[modes]\nchat_run = "{run}"\n')
    assert platform_config.load().modes.network("query") == network


@pytest.mark.parametrize("text, says", [
    ('[modes]\nchat_run = "running"\n', "chat_run"),            # running everything is embed mode's
    ('[modes]\nchat_run = "paused"\nquery_network = "none"\n', "both chat_run and query_network"),
    ('[modes]\nembed_network = "fast"\n', "embed_network"),
    ('[modes]\nchat_run = "sleep"\n', "chat_run"),
    ('[modes]\nchat_budget = "20MB"\n', "no key chat_budget"),  # a misspelt key is not "no budget"
    ('[modes]\nchat_down_max = "fast"\n', "chat_down_max"),
    ('[modes]\nembed_up_max = true\n', "embed_up_max"),
    ('modes = "chat"\n', "modes must be a table"),
])
def test_a_modes_table_that_does_not_read_is_refused_at_load(platform, text, says):
    platform(text)
    with pytest.raises(sched.ScheduleError, match=says):
        platform_config.load()


def test_each_mode_has_its_chat_model_small_large_and_the_operators_own(platform):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\nchat = "chat-mine"\n')
    assert (config.chat_model_for("query"), config.chat_model_for("embed"), config.chat_model_for("custom")) \
        == ("chat-35b", "chat-9b", "chat-mine")
    assert config.chat_model_for("chat") == "chat-35b", "the first word for query mode"
    assert config.CHAT_MODEL == "chat-mine", "a node never switched is in custom mode: its one chat setting"
    node_mode.switch("query", by="test")
    assert config.CHAT_MODEL == "chat-35b", "every reader of config.CHAT_MODEL follows the switch"
    node_mode.switch("embed", by="test")
    assert config.CHAT_MODEL == "chat-9b"
    node_mode.switch("custom", by="test")
    assert config.CHAT_MODEL == "chat-mine"


def test_the_one_chat_setting_there_was_still_answers_in_both_modes(platform):
    # a platform.toml written before there were two: nothing changes for it
    platform('[models]\nchat = "chat-one"\n')
    assert config.chat_model_for("chat") == config.chat_model_for("embed") == "chat-one"
    platform('[models]\nchat = "chat-one"\nchat_large = "chat-35b"\n')
    assert config.chat_model_for("chat") == "chat-35b" and config.chat_model_for("embed") == "chat-one"
    platform("")
    assert config.chat_model_for("chat") == config.chat_model_for("embed") == "chat-env", \
        "and with neither, the environment's"


# ---------------- the switch ----------------

def test_a_node_never_switched_is_in_custom_mode_the_node_before_modes(platform):
    assert not node_state.path().exists()
    assert node_mode.current() == "custom"
    assert not node_state.path().exists(), "reading the mode creates nothing"
    node_state.set_worker_state("seed-only")
    assert node_mode.current() == "custom" and node_state.worker_state() == "seed-only"
    assert node_mode.network() is None and node_mode.run_of("custom") is None
    assert [node_mode.refuses(s) for s in node_state.MODE_RUNS] == [None] * 4, "every run mode is its own"


def test_a_switch_to_custom_mode_leaves_the_run_mode_alone(platform):
    # operator: "what is currently available in the run mode, basically what we have now"
    node_mode.switch("embed", by="test")
    node_state.set_worker_state("seed-only")
    got = node_mode.switch("custom", by="test")
    assert (got["mode"], got["before"], got["run"], got["run_before"], got["changed"]) == \
        ("custom", "embed", "seed-only", "seed-only", True)
    assert node_state.worker_state() == "seed-only"


def test_a_switch_to_embed_mode_runs_everything(platform):
    # operator: "3. In embed mode switch to run all"
    node_state.set_worker_state("paused")
    got = node_mode.switch("embed", by="test")
    assert got == {"mode": "embed", "before": "custom", "run": "running", "run_before": "paused", "changed": True}
    assert node_state.worker_state() == "running"


@pytest.mark.parametrize("network", platform_config.NETWORKS)
def test_a_switch_to_query_mode_stops_the_processing_whatever_its_network_choice(platform, network):
    platform(f'[modes]\nquery_network = "{network}"\n')
    node_state.set_worker_state("running")
    got = node_mode.switch("query", by="test")
    assert (got["mode"], got["before"], got["run"], got["run_before"]) == \
        ("query", "custom", "acquire-only", "running")
    assert node_mode.current() == "query" and node_state.worker_state() == "acquire-only"
    assert not node_state.mode_runs(node_state.worker_state(), node_state.EMBED), \
        "query mode never embeds: the system is kept unloaded for a question's models"
    from app.engines import resident
    assert node_state.worker_state() in resident.PRELOADING_MODES, \
        "and it is ALWAYS a mode in which the keeper preloads them, whatever the network choice"


def test_chat_the_first_word_for_query_mode_is_still_taken(platform):
    got = node_mode.switch("chat", by="a cron job written this morning")
    assert got["mode"] == "query" and node_mode.current() == "query"
    with node_state.connect() as c:                       # a store written before the rename
        db.set_control(c, node_mode.KEY, "chat")
    node_mode.forget()
    assert node_mode.current() == "query"


def test_the_mode_survives_a_restart_and_who_switched_is_recorded(platform):
    node_mode.switch("query", by="POST /api/mode from 10.0.0.9 (curl)")
    node_mode.forget()                      # a new process remembers nothing
    assert node_mode.current() == "query"
    with node_state.connect() as c:         # the store itself, as the worker reads it
        assert node_mode.current(c) == "query"
    assert [(h["mode"], h["run"], h["by"]) for h in node_mode.history()] == \
        [("query", "acquire-only", "POST /api/mode from 10.0.0.9 (curl)")]
    last = node_state.mode_history()[-1]
    assert last["state"] == "acquire-only" and "query mode" in last["by"], \
        "the run mode's own history says the mode set it"


def test_a_cron_jobs_repeated_call_never_undoes_a_pause_set_by_hand(platform):
    """Operator, 2026-11-25: the run and network choices are personal. A
    switch to the mode the node is ALREADY in writes nothing — `node resume`
    is what goes back to the mode's own run mode."""
    node_mode.switch("embed", by="cron")
    node_state.set_worker_state("paused", by="a deploy")     # the operator's, afterwards
    got = node_mode.switch("embed", by="cron")
    assert got["changed"] is False and got["run"] == "paused"
    assert node_state.worker_state() == "paused"
    assert len(node_mode.history()) == 1, "nothing written, nothing recorded"
    node_mode.switch("query", by="cron")
    assert node_state.worker_state() == "acquire-only", "a real switch sets the mode's run mode"


# ---------------- the network choice, each mode's own ----------------

def test_each_modes_network_choice_holds_fetch_and_seed_and_nothing_else(platform):
    """Operator: "In both embed and query modes you can choose to download
    and seed, seed only, no network". The run gate's third reader."""
    platform('[modes]\nembed_network = "seed"\nquery_network = "none"\n')
    F, S, P, I, E = (node_state.FETCH, node_state.SEED, node_state.PARSE, node_state.INDEX, node_state.EMBED)
    node_mode.switch("embed", by="test")
    st = node_state.worker_state()
    assert [node_state.runs(st, a) for a in (F, S, P, I, E)] == [False, True, True, True, True], \
        "embed mode, seed only: everything is processed, nothing is downloaded"
    node_mode.switch("query", by="cron")                 # "a cron job then simply switches that"
    st = node_state.worker_state()
    assert [node_state.runs(st, a) for a in (F, S, P, I, E)] == [False, False, False, False, False], \
        "query mode, no network: the mode's own choice came with the switch"
    node_mode.switch("embed", by="cron")
    assert node_state.runs(node_state.worker_state(), S) and not node_state.runs(node_state.worker_state(), F)


def test_a_network_choice_changed_in_the_file_is_in_force_at_once(platform):
    node_mode.switch("embed", by="test")
    assert node_state.runs("running", node_state.FETCH)
    platform('[modes]\nembed_network = "none"\n')
    node_mode.forget()
    assert not node_state.runs("running", node_state.FETCH) and not node_state.runs("running", node_state.SEED)
    assert node_state.runs("running", node_state.EMBED), "the embedders keep the card"
    assert "embed mode with its network set to \"no network\"" in node_state.network_says(node_state.FETCH)


def test_custom_mode_has_no_network_choice_the_run_mode_decides_as_before(platform):
    platform('[modes]\nembed_network = "none"\nquery_network = "none"\n')
    assert node_mode.current() == "custom"
    assert node_state.runs("running", node_state.FETCH) and node_state.runs("acquire-only", node_state.SEED)
    assert not node_state.runs("seed-only", node_state.FETCH)


def test_query_mode_refuses_to_run_everything_and_says_where_to_switch(platform):
    # operator: "The API constrain is only for query mode"
    assert node_mode.refuses("running") is None, "custom mode takes every run mode"
    node_mode.switch("embed", by="test")
    assert node_mode.refuses("running") is None, "and so does embed mode"
    node_mode.switch("query", by="test")
    said = node_mode.refuses("running")
    assert said and "embed mode" in said and "louise node mode embed|custom" in said and "/api/mode" in said
    assert [node_mode.refuses(s) for s in platform_config.CHAT_RUNS] == [None, None, None]


def test_a_mode_that_is_not_one_of_the_three_is_refused(platform):
    with pytest.raises(ValueError, match="embed, query or custom"):
        node_mode.switch("turbo")
    assert node_mode.current() == "custom" and node_mode.history() == []


# ---------------- the network budget ----------------

def _manager(down="10MB", up="1MB", schedule_text="", clock=None):
    pc = platform_config.PlatformConfig(bandwidth=platform_config.BandwidthConfig(
        down_max_bps=sched.parse_rate(down), up_max_bps=sched.parse_rate(up),
        schedule=sched.parse_schedule(schedule_text), schedule_text=schedule_text))
    return TransferManager(platform=pc, clock=clock or FakeClock())


def _rates(m):
    return m.bucket(Direction.DOWN).core.rate, m.bucket(Direction.UP).core.rate


def test_a_modes_budget_stands_in_the_budgets_place_and_leaves_what_it_does_not_set():
    # operator: "5. For both modes a network budged shall be settable"
    m = _manager(down="10MB", up="1MB")
    assert m.set_mode_budget(2 * MB, None) is True
    assert _rates(m) == pytest.approx((2 * MB, 1 * MB)), "up: [budget]'s, the mode sets none"
    assert m.set_mode_budget(2 * MB, None) is False, "the same budget again changes nothing"
    assert m.set_mode_budget(50 * MB, 4 * MB) is True
    assert _rates(m) == pytest.approx((50 * MB, 4 * MB)), "a mode may be given MORE than [budget]"
    assert m.set_mode_budget(None, None) is True
    assert _rates(m) == pytest.approx((10 * MB, 1 * MB)), "no mode budget: [budget]'s again"


def test_the_schedule_and_an_override_apply_on_top_of_a_modes_budget():
    clock = FakeClock(start_wall_minutes=13 * 60)             # the 30 % branch
    m = _manager(down="10MB", schedule_text="01:00-07:00 full; else 30%", clock=clock)
    m.set_mode_budget(20 * MB, None)
    assert m.bucket(Direction.DOWN).core.rate == pytest.approx(6 * MB)
    m.set_override(1 * MB)
    assert m.bucket(Direction.DOWN).core.rate == pytest.approx(1 * MB)
    m.set_override(None)
    clock.advance(13 * 3600)                                  # 02:00, the full window
    m.maybe_refresh()
    assert m.bucket(Direction.DOWN).core.rate == pytest.approx(20 * MB)


def test_a_mode_budget_of_zero_moves_nothing():
    m = _manager(down="10MB")
    m.set_mode_budget(0, None)
    assert m.bucket(Direction.DOWN).core.rate == 0


def test_the_budget_in_force_says_whose_each_ceiling_is(platform):
    platform('[budget]\ndown_max = "10MB"\nup_max = "1MB"\n[modes]\nchat_down_max = "2MB"\n')
    pc = platform_config.load()
    assert node_mode.budget("chat", pc) == {"down": 2 * MB, "up": 1 * MB, "down_own": True, "up_own": False}
    assert node_mode.budget("embed", pc) == {"down": 10 * MB, "up": 1 * MB, "down_own": False, "up_own": False}


# ---------------- the worker's round ----------------

def _lines(capsys):
    return [ln for ln in capsys.readouterr().out.splitlines() if "node in " in ln or " mode: " in ln]


def test_the_round_applies_the_modes_budget_and_follows_the_file_without_a_restart(platform, capsys):
    node_mode.switch("embed", by="the test: a node in embed mode")
    platform('[budget]\ndown_max = "10MB"\nup_max = "1MB"\n[models]\nchat_large = "chat-35b"\n'
             'chat_small = "chat-9b"\n[modes]\nembed_down_max = "8MB"\nchat_down_max = "2MB"\nchat_up_max = "500KB"\n')
    m = TransferManager(platform=platform_config.load(), clock=FakeClock())
    started: list = []
    with node_state.connect() as c:
        assert worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a)) == "embed"
        assert _rates(m) == pytest.approx((8 * MB, 1 * MB))
        said = _lines(capsys)
        assert len(said) == 1 and "node in embed mode (read): chat model chat-9b" in said[0]
        assert "down 8.0 MB/s, up 1.0 MB/s ([budget])" in said[0]
        assert started == [], "the first read is not a switch: no model is unloaded at boot"

        worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a))
        assert _lines(capsys) == [], "ONE line: a round that changes nothing says nothing"

        node_mode.switch("query", by="test")
        assert worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a)) == "query"
        assert _rates(m) == pytest.approx((2 * MB, 0.5 * MB))
        assert "node in query mode (embed -> query): chat model chat-35b" in _lines(capsys)[0]
        assert started == [("embed", "query")], "a switch changes the chat model, behind"

        # the page's edit of a budget: the next round has it, no restart
        platform('[budget]\ndown_max = "10MB"\nup_max = "1MB"\n[models]\nchat_large = "chat-35b"\n'
                 'chat_small = "chat-9b"\n[modes]\nchat_down_max = "3MB"\n')
        worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a))
        assert _rates(m) == pytest.approx((3 * MB, 1 * MB))
        assert "node in query mode (budget changed)" in _lines(capsys)[0]
        assert started == [("embed", "query")], "a budget change is not a switch"


def test_a_switch_made_while_the_worker_was_down_still_changes_the_model_when_it_is_back(platform, capsys):
    node_mode.switch("embed", by="the test: a node in embed mode")
    # a cron job's call during a deploy: the worker that comes back reads chat mode for the first
    # time in its life, and the store says the last chat model made the node's was embed mode's
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    m = TransferManager(platform=platform_config.load(), clock=FakeClock())
    started: list = []
    with node_state.connect() as c:
        worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a))     # embed, acted on
        assert node_mode.applied(c) == "embed" and started == []
        node_mode.switch("query", by="cron")
        worker_models._node_mode_seen[:] = [None, None]                                       # a new worker process
        capsys.readouterr()
        worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a))
        assert started == [("embed", "query")] and node_mode.applied(c) == "query"
        assert "embed -> query, switched while the worker was down" in _lines(capsys)[0]
        worker_models._node_mode_seen[:] = [None, None]                                       # and one more restart
        worker_models._apply_node_mode(c, manager=m, start=lambda *a: started.append(a))
        assert started == [("embed", "query")], "a restart in the mode already acted on changes no model"
        assert "(read)" in _lines(capsys)[0]


def test_every_process_that_moves_bytes_follows_the_modes_budget(platform, monkeypatch):
    node_mode.switch("embed", by="the test: a node in embed mode")
    # the web and an operator pass have a manager of their own: get_manager() reads the mode's budget
    from app.transfer import manager as tm
    platform('[budget]\ndown_max = "10MB"\n[modes]\nembed_down_max = "8MB"\nchat_down_max = "2MB"\n')
    tm.set_manager(None)
    try:
        assert tm.get_manager().bucket(Direction.DOWN).core.rate == pytest.approx(8 * MB)
        node_mode.switch("query", by="test")
        assert tm.get_manager().bucket(Direction.DOWN).core.rate == pytest.approx(8 * MB), \
            "re-read at most every MODE_FOLLOW_S: not a store read per transfer"
        monkeypatch.setattr(tm, "_mode_followed", -1e9)                # MODE_FOLLOW_S later
        assert tm.get_manager().bucket(Direction.DOWN).core.rate == pytest.approx(2 * MB)
    finally:
        tm.set_manager(None)


class _Runner:
    """What a switch asks of the model server: the unload and the load."""

    def __init__(self, monkeypatch, loaded=("chat-9b",)):
        from app.engines import llm, model_load
        self.calls: list = []
        self.loaded = set(loaded)
        monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080/v1/chat/completions")
        monkeypatch.setattr(model_load, "unload", self.unload)
        monkeypatch.setattr(llm, "warm", self.warm)

    def unload(self, url, model):
        self.calls.append(("unload", model))
        was = model in self.loaded
        self.loaded.discard(model)
        return was

    def warm(self, *a, **k):
        self.calls.append(("warm", config.CHAT_MODEL))
        self.loaded.add(config.CHAT_MODEL)


def test_a_switch_unloads_the_chat_model_left_and_loads_the_one_entered(platform, monkeypatch, capsys):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    got = worker_models._mode_models("embed", "query", question=lambda: False)
    assert got == {"old": "chat-9b", "new": "chat-35b", "unloaded": True, "loaded": True}
    assert runner.calls == [("unload", "chat-9b"), ("warm", "chat-35b")], \
        "the memory of the model left is given back BEFORE the one entered is loaded"
    assert "query mode: chat-9b unloaded; chat-35b loaded" in capsys.readouterr().out


def test_a_switch_between_modes_that_name_one_model_unloads_nothing(platform, monkeypatch, capsys):
    platform('[models]\nchat = "chat-one"\n')
    runner = _Runner(monkeypatch, loaded=("chat-one",))
    node_mode.switch("query", by="test")
    worker_models._mode_models("embed", "query", question=lambda: False)
    assert runner.calls == [] and runner.loaded == {"chat-one"}
    assert "both modes name chat-one" in capsys.readouterr().out


def test_a_switch_waits_for_the_answer_in_flight_but_not_for_ever(platform, monkeypatch):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked: list = []

    def question():                         # an answer streams for two looks, then ends
        asked.append(len(runner.calls))
        return len(asked) < 3
    worker_models._mode_models("embed", "query", question=question, sleep=lambda s: None)
    assert asked == [0, 0, 0], "nothing was unloaded under the answer"
    assert runner.calls[0] == ("unload", "chat-9b")

    runner.calls.clear()
    worker_models._mode_models("query", "embed", wait_s=0.0, question=lambda: True, sleep=lambda s: None)
    assert ("unload", "chat-35b") in runner.calls, "an answer that never ends does not hold the switch"


def test_a_model_that_does_not_load_at_the_switch_is_said_and_does_not_raise(platform, monkeypatch, capsys):
    from app.engines import llm
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    monkeypatch.setattr(llm, "warm", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("120 s")))
    got = worker_models._mode_models("embed", "query", question=lambda: False)
    assert got["loaded"] is False
    assert "did not load now" in capsys.readouterr().out


# ---------------- the command ----------------

def test_node_mode_reads_and_switches(platform, capsys):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\nchat = "chat-mine"\n'
             '[modes]\nquery_network = "seed"\nchat_down_max = "2MB"\n')
    assert louise.main(["node", "mode"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["mode"] == "custom" and shown["chat_model"] == "chat-mine" and shown["network"] is None
    assert shown["modes"]["query"] == {"chat_model": "chat-35b", "run": "acquire-only", "network": "seed",
                                      "budget": {"down": 2 * MB, "up": None}}
    assert shown["modes"]["embed"]["run"] == "running" and shown["modes"]["embed"]["network"] == "download-seed"
    assert shown["modes"]["custom"]["run"] == "yours" and shown["modes"]["custom"]["network"] is None

    assert louise.main(["node", "mode", "query"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert (got["mode"], got["before"], got["run"], got["chat_model"], got["network"], got["changed"]) == \
        ("query", "custom", "acquire-only", "chat-35b", "seed", True)
    assert node_mode.current() == "query" and "louise node mode query" in node_mode.history()[-1]["by"]
    assert louise.main(["node", "mode", "chat"]) == 0, "the first word for query mode"
    assert json.loads(capsys.readouterr().out)["changed"] is False
    assert louise.main(["node", "mode", "custom"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "custom"


def test_node_resume_goes_back_to_what_the_mode_runs(platform, capsys):
    assert louise.main(["node", "pause"]) == 0 and louise.main(["node", "resume"]) == 0
    assert node_state.worker_state() == "running", "custom mode, a node never switched: everything, as before"
    node_mode.switch("query", by="test")
    assert louise.main(["node", "pause"]) == 0 and node_state.worker_state() == "paused"
    capsys.readouterr()
    assert louise.main(["node", "resume"]) == 0
    assert node_state.worker_state() == "acquire-only", \
        "query mode: resume never starts the embedders under the large chat model"
    assert json.loads(capsys.readouterr().out)["mode"] == "query"
    node_mode.switch("embed", by="test")
    assert louise.main(["node", "pause"]) == 0 and louise.main(["node", "resume"]) == 0
    assert node_state.worker_state() == "running"


# ---------------- the API ----------------

@pytest.fixture
def client(isolated_config, platform, monkeypatch):
    from app.surfaces.api import app
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    with TestClient(app) as c:
        yield c


ADMIN = {"X-Admin-Token": "sekrit"}


def test_the_mode_is_switched_through_the_api_for_a_cron_job(client):
    # operator: "7. The mode shall be selectable through the api as well for cron jobs"
    assert client.post("/api/mode", json={"mode": "query"}).status_code in (401, 403), "the admin's only"
    assert client.get("/api/mode", headers=ADMIN).json()["mode"] == "custom"

    r = client.post("/api/mode", json={"mode": "query"}, headers={**ADMIN, "User-Agent": "cron-curl"})
    assert r.status_code == 200
    got = r.json()
    assert (got["mode"], got["before"], got["run"], got["chat_model"], got["changed"]) == \
        ("query", "custom", "acquire-only", "chat-35b", True)
    again = client.post("/api/mode", json={"mode": "chat"}, headers=ADMIN).json()     # the first word; the same mode
    assert again["mode"] == "query" and again["changed"] is False
    assert node_mode.current() == "query" and node_state.worker_state() == "acquire-only"
    assert "POST /api/mode" in node_mode.history()[-1]["by"] and "cron-curl" in node_mode.history()[-1]["by"]
    assert client.get("/api/status").json()["mode"] == "query"

    r = client.post("/api/mode", json={"mode": "embed"}, headers=ADMIN)
    assert r.json()["mode"] == "embed" and node_state.worker_state() == "running"
    assert client.post("/api/mode", json={"mode": "turbo"}, headers=ADMIN).status_code == 400
    assert node_mode.current() == "embed"


def test_the_control_route_refuses_to_run_everything_in_chat_mode(client):
    node_mode.switch("query", by="test")
    r = client.post("/api/control", json={"state": "running"}, headers=ADMIN)
    assert r.status_code == 409 and "embed mode" in r.json()["detail"]
    assert node_state.worker_state() == "acquire-only", "said, not done"
    assert client.post("/api/control", json={"state": "paused"}, headers=ADMIN).status_code == 200
    assert node_state.worker_state() == "paused"
    node_mode.switch("embed", by="test")
    node_state.set_worker_state("paused")
    assert client.post("/api/control", json={"state": "running"}, headers=ADMIN).status_code == 200


def _rooms(monkeypatch, *fits, why="chat-35b needs 21,715 MiB … — vega-bge-m3 pinned by work in flight",
           unloaded=()):
    """The room the switch is made, one answer an ask (the last one for ever)."""
    from app.engines import model_evict
    asked: list = []

    def room(server, model, *, horizon, protect=(), **kw):
        asked.append(model)
        f = fits[min(len(asked) - 1, len(fits) - 1)]
        return model_evict.Outcome(f, why="" if f else why, unloaded=tuple(unloaded) if f is False else ())
    monkeypatch.setattr(model_evict, "make_room_for", room)
    return asked


class _Clock:
    """A clock the switch's sleeps move (so a bounded wait ends at once)."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_a_switch_makes_the_room_first_and_waits_for_it(platform, monkeypatch, capsys):
    """München, 2026-11-26 (10:44:41Z): the room for the 35B was asked while the
    embed mode's batches pinned their encoders; nothing gave way, the load went
    into the full card and died for device memory 75.2 s later, and the first
    question waited behind it and the reload — 48.9 s to its first word. The
    switch asks again until the room is there, then loads."""
    from app.engines import model_evict
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False, False, True)
    inside = []
    real_warm = runner.warm
    monkeypatch.setattr(__import__("app.engines.llm", fromlist=["warm"]), "warm",
                        lambda *a, **k: (inside.append(model_evict._room_made.get()), real_warm()))
    slept = []
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=slept.append, busy=lambda: False)
    assert asked == ["chat-35b"] * 3 and slept == [worker_models.MODE_ROOM_POLL_S] * 2
    assert got["loaded"] is True and runner.calls == [("unload", "chat-9b"), ("warm", "chat-35b")]
    assert inside == [True], "the room is made: the cold-load hook does not make it again"


def test_a_switch_s_paged_room_ends_its_promise_with_the_warm(platform, monkeypatch):
    """München's review of dc32926a, B: the switch's room promised the host its page, and a warm
    that ended no load of ours (here: a runner whose warm is no `ensure_loaded`; live, a model
    found loaded already, or a warm that raised) left it standing PAGING_HELD_S, refusing every
    other page of the process meanwhile."""
    from app.engines import model_evict, model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")

    def room(server, model, *, horizon, protect=(), **kw):
        with model_evict._paging_lock:
            model_evict._paging[(model_load.server_of(server), model)] = (1 << 30, time.time())
        return model_evict.Outcome(True, why="paged", paged=1 << 30)
    monkeypatch.setattr(model_evict, "make_room_for", room)
    try:
        got = worker_models._mode_models("embed", "query", question=lambda: False, busy=lambda: False)
        assert got["loaded"] is True and model_evict._paging == {}
    finally:
        model_evict.reset()


def test_a_switch_whose_room_never_comes_sends_no_load_the_card_cannot_hold(platform, monkeypatch, capsys):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False)
    clock = _Clock()
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=clock.sleep, clock=clock,
                              busy=lambda: False)
    assert got["loaded"] is False and ("warm", "chat-35b") not in runner.calls
    assert len(asked) == int(worker_models.MODE_ROOM_WAIT_S / worker_models.MODE_ROOM_POLL_S) + 1, "bounded"
    out = capsys.readouterr().out
    assert "chat-35b not loaded now — no room on the card after 240 s" in out and "pinned by work in flight" in out
    assert "it loads when there is room, or at the first question" in out


def test_a_switch_counts_the_room_once_the_driver_shows_the_old_model_gone(platform, monkeypatch):
    """The card's reading lags a process's exit: counted from a reading that
    still holds the 9B, the room would stop models the switch need not stop."""
    from app.engines import model_evict, model_load, resident
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    GIB = 1 << 30
    monkeypatch.setattr(model_load, "held_sizes", lambda server, max_age_s=None: {"chat-9b": (7, 6 * GIB)})
    readings = iter([(32 * GIB, 20 * GIB), (32 * GIB, 20 * GIB), (32 * GIB, 19 * GIB), (32 * GIB, 14 * GIB)])
    seen = []

    def card():
        got = next(readings)
        seen.append(got[1] // GIB)
        return got
    monkeypatch.setattr(resident, "_card", card)
    asked_after = []
    monkeypatch.setattr(model_evict, "make_room_for",
                        lambda s, m, **k: asked_after.append(list(seen)) or model_evict.Outcome(True))
    worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert asked_after == [[20, 20, 19, 14]], "the room asked once the card shows half the 9B given back"


def test_a_switch_waiting_for_room_stops_waiting_when_the_model_is_loaded_meanwhile(platform, monkeypatch):
    """The keeper's beat, or a question, may load it while the switch waits:
    counted then, the model's own bytes would read as a card with no room."""
    from app.engines import model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False)
    monkeypatch.setattr(model_load, "loaded_models",
                        lambda server, *a, **k: {"chat-35b"} if len(asked) >= 2 else set())
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert len(asked) == 2 and got["loaded"] is True, "it stopped waiting once the model was there"


def test_a_switch_asks_no_room_beside_a_call_running_and_never_stops_for_one(platform, monkeypatch):
    """THE READS: a question's load ahead makes its own room, and one made
    beside it could unload what it just loaded — but read off the claim, a
    keeper's warm and a question's linger stopped the switch, and read off marks
    of its own, overlapping questions and every route outside the Ask page
    were missed. The switch asks no room while a call RUNS, and goes on after."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, True)
    calls = iter([True, True, False])                    # a keeper's warm, for two polls
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None,
                              busy=lambda: next(calls, False))
    assert asked == ["chat-35b"] and got["loaded"] is True, "asked once the call ended, and loaded"


def test_a_switch_notices_a_call_s_end_within_a_quarter_second(platform, monkeypatch):
    """No useless idle (operator, 2026-12-20; the 0.25 s check agreed): a switch
    that waits beside a call checks again every MODE_WAKE_S, and asks for the
    room at the first check that finds the call ended — not at the next 5 s."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    clock = _Clock()
    ends_at = 7.1                                        # the call ends 7.1 s into the wait
    asked_at = []
    from app.engines import model_evict
    monkeypatch.setattr(model_evict, "make_room_for",
                        lambda *a, **k: (asked_at.append(clock.t), model_evict.Outcome(True))[1])
    got = worker_models._mode_models("embed", "query", question=lambda: clock.t < ends_at, sleep=clock.sleep,
                                     clock=clock, busy=lambda: clock.t < ends_at)
    assert worker_models.MODE_WAKE_S == 0.25 and got["loaded"] is True
    assert len(asked_at) == 1 and ends_at <= asked_at[0] < ends_at + worker_models.MODE_WAKE_S + 1e-9, asked_at


def test_a_call_that_holds_the_card_for_the_whole_wait_leaves_the_load_to_the_first_question(
        platform, monkeypatch, capsys):
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, True)
    clock = _Clock()
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=clock.sleep, clock=clock,
                              busy=lambda: True)
    assert asked == [] and got["loaded"] is False and ("warm", "chat-35b") not in runner.calls
    assert "a call was still running on the card when the 240 s wait ended" in capsys.readouterr().out


def test_a_call_is_running_while_its_claim_is_refreshed_and_a_linger_is_none(monkeypatch):
    from app.rage import dispatch
    now = time.time()
    for rows, running in (([now + 4.0], True), ([now + 240.0], False), ([now - 1.0], False), ([], False),
                          # THE FIFTH READ, run: the web's linger beside the worker's call running —
                          # one row for both hid the call; one a process, the call is seen
                          ([now + 240.0, now + 4.0], True)):
        monkeypatch.setattr(dispatch, "claims", lambda rows=rows: list(rows))
        assert worker_models._live_call() is running, rows


def test_one_processs_end_never_erases_anothers_claim(isolated_config, monkeypatch):
    """THE FIFTH READ, run (and the third's #76): one claim row written by every
    process — a keeper's warm in the worker ended and wrote 0 over the web's
    question still running. A row a process; every process's is read."""
    from app.store import node_state
    from app.rage import dispatch
    node_state.connect().close()
    monkeypatch.setattr(dispatch, "_claim_key", lambda: "interactive_until:web")
    dispatch._write_claim(time.time() + 4.0)                 # the web's call runs
    monkeypatch.setattr(dispatch, "_claim_key", lambda: "interactive_until:worker")
    dispatch._write_claim(0.0)                               # the worker's warm ends
    dispatch._claim_seen.clear()
    assert dispatch.interactive_active() and worker_models._live_call(), "the web's call is still seen"
    assert len(dispatch.claims()) == 3, "a row a process, and the row of before (the seventh read)"


def test_a_real_interactive_call_pauses_the_switch_and_a_linger_does_not(platform, isolated_config, monkeypatch):
    """The real claim, not a stand-in (the fourth read: every switch test
    stubbed the question)."""
    import threading
    from app.store import node_state
    from app.rage import dispatch
    from app.rage.dispatch import Level
    node_state.connect().close()
    monkeypatch.setattr(dispatch, "_board", dispatch._Board())
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    inside, release = threading.Event(), threading.Event()

    def call():
        with dispatch.interactive(Level.CHAT):
            inside.set()
            release.wait(5)
    t = threading.Thread(target=call, daemon=True)
    t.start()
    assert inside.wait(5)
    try:
        assert worker_models._live_call() is True
    finally:
        release.set()
        t.join(5)
    assert worker_models._live_call() is False, "ended: the claim is let go"
    with dispatch.question(linger=300.0):
        pass
    assert worker_models._live_call() is False, "a question's linger is no call running"


def test_a_switch_back_ends_the_first_switchs_wait(platform, monkeypatch, capsys):
    """THE SECOND READ: thread A (embed→query) kept asking the 35B's room after
    the switch back. A switch back starts a newer thread: A stops."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False)
    gen = worker_models._mode_gen[0]

    def sleep(s):
        worker_models._mode_gen[0] = gen + 1                     # `_start_mode_models` for the switch back
    try:
        got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=sleep, busy=lambda: False,
                                  gen=gen)
    finally:
        worker_models._mode_gen[0] = gen
    assert got["loaded"] is False and len(asked) == 1 and not [c for c in runner.calls if c[0] == "warm"]
    assert "a newer switch owns the models" in capsys.readouterr().out


def test_a_switch_joins_a_load_in_flight_and_asks_no_room_for_it(platform, monkeypatch):
    from app.engines import model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False)
    monkeypatch.setattr(model_load, "in_flight", lambda server, model: model == "chat-35b")
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert asked == [] and got["loaded"] is True, "the keeper's flight: the warm joins it"


def test_a_switch_waits_for_a_load_of_the_old_model_before_it_unloads_it(platform, monkeypatch):
    """THE FOURTH READ, run: switched back during the older switch's 75 s load,
    `unload` found the model not listed and did nothing; the load then ended,
    and both chat models were resident in embed mode."""
    from app.engines import model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch, loaded=("chat-35b",))
    node_mode.switch("embed", by="test")
    _rooms(monkeypatch, True)
    loading = [3]

    def in_flight(server, model):
        if model == "chat-35b" and loading[0] > 0:
            loading[0] -= 1
            return True
        return False
    monkeypatch.setattr(model_load, "in_flight", in_flight)
    slept = []
    worker_models._mode_models("query", "embed", question=lambda: False, sleep=slept.append, busy=lambda: False)
    assert loading[0] == 0 and slept[:3] == [worker_models.MODE_WAKE_S] * 3, "waited for the load to end"
    assert runner.calls[0] == ("unload", "chat-35b"), "then unloaded it"


def test_a_switch_makes_a_partial_room_once(platform, monkeypatch, capsys):
    """THE READ, run: a refusal that unloaded something was asked again every
    5 s — the same models stopped three times in 120 s."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, False, why="chat-35b: 7,023 of 21,715 MiB made", unloaded=("vega-a",))
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert len(asked) == 1 and got["loaded"] is False
    out = capsys.readouterr().out
    assert "chat-35b not loaded now — no room on the card (chat-35b: 7,023 of 21,715 MiB made)" in out


def test_a_parked_chat_model_gets_its_room_asked(platform, monkeypatch):
    from app.engines import model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, True)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, *a, **k: {"chat-35b"})
    monkeypatch.setattr(model_load, "parked", lambda server: {"chat-35b": (1, 2)})
    worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert asked == ["chat-35b"], "parked is not loaded: its return needs its room"


def test_a_switch_back_during_the_answers_wait_unloads_nothing(platform, monkeypatch, capsys):
    """THE SECOND READ, run: switched back while the switch waited for an
    answer, this thread unloaded the chat model the node had gone back to."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    gen = worker_models._mode_gen[0]

    def sleep(s):
        worker_models._mode_gen[0] = gen + 1
    try:
        got = worker_models._mode_models("embed", "query", question=lambda: True, sleep=sleep, busy=lambda: False,
                                  gen=gen)
    finally:
        worker_models._mode_gen[0] = gen
    assert runner.calls == [] and got["unloaded"] is False and got["loaded"] is False
    assert "a newer switch owns the models" in capsys.readouterr().out


def test_the_rounds_own_switch_thread_stops_if_the_node_switched_back_before_it_began(platform, monkeypatch, capsys):
    """THE THIRD READ, run: the round read query mode, the operator switched
    back before the thread's first read — it unloaded the 9B, the mode's own
    again, and said the 35B loaded."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("embed", by="test")                  # already back when the thread starts
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, expect="query",
                              busy=lambda: False)
    assert runner.calls == [] and got["unloaded"] is False and got["loaded"] is False
    assert "the node switched again" in capsys.readouterr().out


def test_a_switch_makes_its_room_in_every_run_mode(platform, monkeypatch):
    """THE FOURTH READ, run: in query mode with its run set to seed-only or
    paused, the cold-load hook makes no room for a preload, and the switch's
    load went into embed mode's encoders unsaid. The switch is the operator's
    own act: its room is made whatever the run mode."""
    from app.store import node_state
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "seed-only")
    asked = _rooms(monkeypatch, True)
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert asked == ["chat-35b"] and got["loaded"] is True


def test_into_a_mode_that_does_not_embed_the_old_modes_idle_pins_go_at_once(platform, monkeypatch):
    """THE SECOND READ: the pins the switch waited for go PIN_IDLE_S after
    their last batch and at the next beat — 120 to 180 s. Into query mode,
    which embeds nothing, they go now (RULE 1)."""
    from app.engines import model_pins, resident
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    monkeypatch.setattr(resident, "node_embeds", lambda state=None: False)
    released = []
    monkeypatch.setattr(model_pins, "release", lambda holder, *a, **k: released.append(holder))
    with worker_shared._pins_lock:
        worker_shared._pins["worker embed wikipedia"] = [0, time.time()]         # idle: its batch just ended
        worker_shared._pins["worker embed pubmed"] = [1, time.time()]            # a batch in flight: kept
    try:
        _rooms(monkeypatch, True)
        worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
        assert released == ["worker embed wikipedia"]
    finally:
        with worker_shared._pins_lock:
            worker_shared._pins.pop("worker embed wikipedia", None)
            worker_shared._pins.pop("worker embed pubmed", None)


def test_a_room_made_before_a_call_is_made_again_after_it(platform, monkeypatch):
    """THE SIXTH READ, run: the room made, then a call began — its own cold load
    took what the room had freed — and when it ended the load went with the
    cold-load hook off, into a card with no room: the incident's own path. A
    call seen after the room was made sends the room round again."""
    from app.engines import model_evict
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    asked = _rooms(monkeypatch, True)
    inside = []
    real_warm = runner.warm
    monkeypatch.setattr(__import__("app.engines.llm", fromlist=["warm"]), "warm",
                        lambda *a, **k: (inside.append(model_evict._room_made.get()), real_warm()))
    # top: idle -> room; re-check: a call -> round again; top: idle -> room; re-check: idle -> load
    calls = iter([False, True, False, False])
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None,
                              busy=lambda: next(calls, False))
    assert asked == ["chat-35b", "chat-35b"], "the room asked again once the call had ended"
    assert got["loaded"] is True and inside == [True]


def test_a_call_begun_after_the_room_at_the_bound_sends_no_load(platform, monkeypatch, capsys):
    """THE SIXTH READ, run: the room came late in the wait, a question began
    while it was made, and the bound passed — the load went beside the call."""
    from app.engines import model_evict
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    clock = _Clock()

    def room(server, model, *, horizon, protect=(), **kw):
        clock.t += worker_models.MODE_ROOM_WAIT_S                 # the room took the rest of the wait
        return model_evict.Outcome(True)
    monkeypatch.setattr(model_evict, "make_room_for", room)
    calls = iter([False, True])                            # idle at the top; a question at the re-check
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=clock.sleep, clock=clock,
                              busy=lambda: next(calls, True))
    assert got["loaded"] is False and ("warm", "chat-35b") not in runner.calls
    assert "a call was still running on the card when the 240 s wait ended" in capsys.readouterr().out


def test_a_load_the_runner_does_not_list_after_the_warm_is_not_loaded(platform, monkeypatch, capsys):
    """The fifth read, run: a load that failed (HTTP 500, out of device memory)
    raises nothing from the warm. Loaded is what the runner lists after it."""
    from app.engines import model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    _rooms(monkeypatch, True)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, *a, **k: set())
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None, busy=lambda: False)
    assert ("warm", "chat-35b") in runner.calls and got["loaded"] is False
    assert "chat-35b not loaded" in capsys.readouterr().out


def test_the_keepers_loads_count_as_a_call_beside_the_room(monkeypatch):
    """The fifth read: the keeper makes its room before it takes the claim, so a
    switch's room made beside one of its loads would count the card twice."""
    from app.engines import resident
    monkeypatch.setattr(worker_models, "_live_call", lambda: False)
    monkeypatch.setattr(resident, "warming", lambda: True)
    assert worker_models._busy_for_room() is True
    monkeypatch.setattr(resident, "warming", lambda: False)
    assert worker_models._busy_for_room() is False


def test_a_misread_of_the_store_is_read_again_before_it_ends_the_switch(platform, monkeypatch):
    """`stale()`: one read off the mode the round read is read once more (a
    misread would end the switch for good); two are a switch back."""
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    _rooms(monkeypatch, True)
    reads = iter(["embed"])                                 # one misread, then the store as it is
    real = node_mode.current
    monkeypatch.setattr(node_mode, "current", lambda *a, **k: next(reads, None) or real(*a, **k))
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None,
                              busy=lambda: False, expect="query")
    assert got["loaded"] is True and ("warm", "chat-35b") in runner.calls

    runner.calls.clear()
    monkeypatch.setattr(node_mode, "current", lambda *a, **k: "embed")    # switched back for real
    got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=lambda s: None,
                              busy=lambda: False, expect="query")
    assert got["loaded"] is False and runner.calls == []


def test_the_claim_rows_are_one_a_process_read_with_the_row_of_before_and_pruned(isolated_config, monkeypatch):
    """THE SIXTH READ, run: the prune's LIKE matched other keys (`_` a wildcard)
    and used no index; the row of before was never pruned; and a person's
    request paid a second write each time. A range on the key; at a process's
    first write and then hourly; the one row of before read and pruned."""
    import sqlite3
    from app.store import node_state
    from app.rage import dispatch
    node_state.connect().close()
    con = sqlite3.connect(node_state.path(), isolation_level=None)
    old = time.time() - dispatch.CLAIM_ROW_GONE_S - 10
    con.executemany("INSERT INTO control(key, value) VALUES(?, ?)",
                    [("interactive_until:99@1", repr(old)),            # a process gone an hour
                     ("interactive_until", repr(time.time() + 3.0)),   # the row of before, a call running
                     ("interactiveXuntil:1", repr(old)),              # another key: never touched
                     ("INTERACTIVE_UNTIL:1", repr(old))])
    dispatch._claim_seen.clear()
    assert dispatch.interactive_active() and worker_models._live_call(), "the row of before is read"

    monkeypatch.setattr(dispatch, "_pruned_at", [])
    monkeypatch.setattr(dispatch, "_claim_key", lambda: "interactive_until:7@5")
    dispatch._write_claim(0.0)
    keys = {k for (k,) in con.execute("SELECT key FROM control")}
    assert "interactive_until:99@1" not in keys, "a gone process's row pruned"
    assert {"interactiveXuntil:1", "INTERACTIVE_UNTIL:1", "interactive_until:7@5"} <= keys
    # (the row of before is written with this process's 0.0 — the code before's
    # one-row reading — and, an hour past, pruned with it: no row is no claim)

    con.execute("UPDATE control SET value=? WHERE key='interactive_until'", (repr(old),))
    con.execute("INSERT INTO control(key, value) VALUES('interactive_until:98@1', ?)", (repr(old),))
    dispatch._write_claim(0.0)                                          # within the hour: one write only
    assert con.execute("SELECT COUNT(*) FROM control WHERE key='interactive_until:98@1'").fetchone()[0] == 1
    dispatch._pruned_at[:] = [time.time() - dispatch.CLAIM_ROW_GONE_S - 1]
    dispatch._write_claim(0.0)                                          # an hour on: pruned, the row of before too
    keys = {k for (k,) in con.execute("SELECT key FROM control")}
    assert "interactive_until:98@1" not in keys and "interactive_until" not in keys
    for sql, args in ((f"SELECT value FROM control WHERE key = ? OR {dispatch._ROWS}",
                       ("interactive_until", *dispatch._ROW_BOUNDS)),):
        plan = " ".join(r[-1] for r in con.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "SCAN control" not in plan, plan
    con.close()


def test_a_process_with_no_pid_namespace_has_a_row_of_its_own(monkeypatch):
    """THE SIXTH READ: with `ns = 0`, web and worker — both pid 7 under
    `init: true` — shared one row, and the one-row fault came back."""
    from app.rage import dispatch

    real_stat = os.stat

    def no_ns(path, *a, **k):
        if str(path) == "/proc/self/ns/pid":
            raise OSError("no /proc")
        return real_stat(path, *a, **k)
    monkeypatch.setattr(dispatch.os, "stat", no_ns)
    key = dispatch._claim_key()
    assert key == f"interactive_until:{os.getpid()}@{dispatch._PROCESS_TOKEN}" and not key.endswith("@0")



def test_a_cold_load_running_in_the_worker_counts_beside_the_room(monkeypatch):
    """THE SEVENTH READ: switching to embed mode, the producers' encoders load
    behind their batches (5–24 s) while the switch counts the 9B's room on a
    card that does not show their bytes yet — both let over the line. A cold
    load in this process is a call beside the room; the chat model's own is not."""
    from app.engines import model_load, resident
    monkeypatch.setattr(worker_models, "_live_call", lambda: False)
    monkeypatch.setattr(resident, "warming", lambda: False)
    monkeypatch.setattr(config, "CHAT_URL", "http://gpu:8080/v1/chat/completions")
    monkeypatch.setattr(model_load, "loading", lambda: [("http://vega:8090", "vega-bge-m3")])
    assert worker_models._busy_for_room() is True
    monkeypatch.setattr(model_load, "loading",
                        lambda: [(model_load.server_of(config.CHAT_URL), config.CHAT_MODEL)])
    assert worker_models._busy_for_room() is False
    monkeypatch.setattr(model_load, "loading", lambda: [])
    assert worker_models._busy_for_room() is False


def test_a_switch_that_sends_no_load_leaves_no_room_marked_as_paged(platform, monkeypatch):
    from app.engines import model_evict, model_load
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch)
    node_mode.switch("query", by="test")
    key = (model_load.server_of(config.CHAT_URL), "chat-35b")

    def paged(server, model, *, horizon, protect=(), **kw):
        model_evict._paged.add(key)
        return model_evict.Outcome(True, why="paged")
    monkeypatch.setattr(model_evict, "make_room_for", paged)
    clock = _Clock()
    calls = iter([False])                                  # idle at the top; a call from the re-check on
    try:
        got = worker_models._mode_models("embed", "query", question=lambda: False, sleep=clock.sleep, clock=clock,
                                  busy=lambda: next(calls, True))
        assert got["loaded"] is False and ("warm", "chat-35b") not in runner.calls
        assert key not in model_evict._paged, "the room no load used is forgotten"
    finally:
        model_evict._paged.discard(key)


def test_the_row_of_before_is_written_for_a_reader_of_the_code_before(isolated_config, monkeypatch):
    """THE SEVENTH READ, run: the GPU governor runs the code before until its
    container is made again (deploy stage 8); it reads the one row alone and
    saw no claim. Both are written in one statement."""
    import sqlite3
    from app.store import node_state
    from app.rage import dispatch
    node_state.connect().close()
    monkeypatch.setattr(dispatch, "_claim_key", lambda: "interactive_until:7@5")
    until = time.time() + 4.0
    dispatch._write_claim(until)
    con = sqlite3.connect(node_state.path())
    try:
        rows = dict(con.execute("SELECT key, value FROM control WHERE key LIKE 'interactive%'").fetchall())
    finally:
        con.close()
    assert float(rows["interactive_until"]) == until and float(rows["interactive_until:7@5"]) == until


def test_into_embed_mode_the_chat_model_is_unloaded_and_nothing_is_preloaded(platform, monkeypatch, capsys):
    """Operator, 2026-12-17: "In embed mode chat related models shall not even be
    preloaded"; 2026-12-21, of OCR: "during OCR we might not even need a chat model
    loaded", "It falls under the embedding kind of activity". The switch into embed
    mode unloaded the large model and then warmed the small one; it now leaves the
    card to the embedders, and the small one loads at the first question."""
    from app.engines import llm
    platform('[models]\nchat_large = "chat-35b"\nchat_small = "chat-9b"\n')
    runner = _Runner(monkeypatch, loaded=("chat-35b",))
    node_mode.switch("embed", by="test")
    asked = _rooms(monkeypatch, True)
    warmed = []
    monkeypatch.setattr(llm, "warm", lambda *a, **k: warmed.append(a))
    got = worker_models._mode_models("query", "embed", question=lambda: False, sleep=lambda s: None,
                                     busy=lambda: False)
    assert runner.calls[0] == ("unload", "chat-35b") and got["unloaded"] is True
    assert warmed == [] and asked == [] and got["loaded"] is False, "no room made, nothing loaded"
    assert "chat-9b is not preloaded — it loads at the first question" in capsys.readouterr().out


def test_a_budget_schedule_edited_in_platform_toml_applies_without_a_restart(tmp_path, monkeypatch):
    """The node, 2026-12-22: `[budget] schedule = "else full"` was read at the
    worker's start alone. The round's `apply_budget` now gives the manager the
    file as it is, by its content: an edit of one size within one tick too."""
    from app.store import node_mode, platform_config
    from app.transfer.manager import TransferManager
    path = tmp_path / "platform.toml"
    monkeypatch.setattr(platform_config, "platform_path", lambda: path)
    monkeypatch.setattr(platform_config, "_SEEN", (None, None))
    path.write_text('[budget]\ndown_max = "8MB"\nschedule = "else 50%"\n')
    manager = TransferManager(platform=platform_config.load())
    node_mode.apply_budget(manager)
    first = manager.platform
    assert first.bandwidth.schedule.factor_at(0) == 0.5
    st = path.stat()
    path.write_text('[budget]\ndown_max = "8MB"\nschedule = "else full"\n')    # one size
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))                         # one tick
    node_mode.apply_budget(manager)
    assert manager.platform is not first and manager.platform.bandwidth.schedule.factor_at(0) == 1.0
    again = manager.platform
    node_mode.apply_budget(manager)
    assert manager.platform is again, "an unchanged file is not applied again"
    given = TransferManager(platform=platform_config.PlatformConfig())
    node_mode.apply_budget(given)
    assert given.platform.bandwidth.down_max_bps is None, "a caller's own platform stands until the file changes"
