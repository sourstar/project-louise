"""The GPU governor (app/engines/gpu_governor.py, docs/notes/scheduling.md §12).

Measured live (2026-09-20): alone on the card, a chat call took 87 s at a
mean of 990 MHz, and 64 s with the card's min_freq held at its maximum. The
governor holds it while the node's interactive claim is live. Absent, the
System tab says so; nothing else breaks.
"""
import threading
import time

import pytest

from app.store import config, node_state
from app.engines import gpu, gpu_clock, gpu_governor
from app.rage import dispatch


def _card(tmp_path, *, min_mhz=400, max_mhz=2800, floor=400):
    d = tmp_path / "freq0"
    d.mkdir()
    (d / "min_freq").write_text(f"{min_mhz}\n")
    (d / "rp0_freq").write_text(f"{max_mhz}\n")
    (d / "rpn_freq").write_text(f"{floor}\n")
    return d


def _min(d):
    """The fake card's floor, or None while it is being written. The holder
    writes it as sysfs takes it (`write_text`: truncate, then write); the
    kernel never shows half of that, a file in tmp does — a reader in
    another thread sees it EMPTY in between (2026-12-19: the whole suite's
    one failure, `int('')` in the loop test's poll; 53,636 of 62,940 reads
    of a file rewritten in a loop were empty). Empty is "not yet", never a
    value: every poll below compares, so None reads as not there yet."""
    text = (d / "min_freq").read_text().strip()
    return int(text) if text else None


@pytest.fixture
def store(isolated_config):
    node_state.connect().close()       # the worker makes it at boot
    dispatch.reset()
    return node_state.path()


def test_the_clock_is_held_for_the_claim_and_let_go_after(tmp_path, store):
    d = _card(tmp_path)
    g = gpu_governor.Governor(d)
    assert g.step(False) is False and _min(d) == 400
    # HALF the card's own maximum, not the maximum (operator, 2026-09-23):
    # the sag was what cost time, not the peak, and holding the top left the
    # card at full clock through every gap between batches.
    assert g.step(True) is True and _min(d) == 1400
    assert g.step(True) is False, "already held: nothing to write"
    assert g.step(False) is True and _min(d) == 400


def test_a_governor_that_died_holding_the_clock_rests_at_the_floor(tmp_path, store):
    """Killed while pinning, it leaves min_freq at the maximum; the next one
    must not take that for the rest value, or the card would stay pinned
    for good."""
    d = _card(tmp_path, min_mhz=1400)      # left at what WE would write
    g = gpu_governor.Governor(d)
    assert g.rest == 400
    g.step(True)
    g.step(False)
    assert _min(d) == 400


def test_a_clock_it_cannot_write_is_reported_not_fatal(tmp_path, store, monkeypatch):
    d = _card(tmp_path)
    g = gpu_governor.Governor(d)

    def refuse(mhz):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(g, "_set_min", refuse)
    assert g.step(True) is False
    assert g.status()["error"].startswith("cannot write min_freq")
    assert g.pinned is False


def test_a_floor_read_while_it_is_written_is_not_a_value(tmp_path):
    d = _card(tmp_path)
    assert _min(d) == 400
    (d / "min_freq").write_text("")          # between the holder's truncate and its write
    assert _min(d) is None


def test_the_loop_follows_the_claim_and_restores_on_stop(tmp_path, store, monkeypatch):
    monkeypatch.setattr(config, "GOVERNOR_POLL_S", 0.02)
    monkeypatch.setattr(config, "GATE_POLL_S", 0.0)
    d = _card(tmp_path)
    stop = threading.Event()
    t = threading.Thread(target=gpu_governor.run, args=(stop, d), daemon=True)
    t.start()

    def until(pred, what):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pred():
                return
            time.sleep(0.02)
        raise AssertionError(what)
    # THE THREAD IS STOPPED WHATEVER FAILS (2026-11-23): a wait that timed out
    # under load left it running past the test, writing heartbeats into the
    # REAL node store once isolated_config was gone, and every later test
    # that guards the store failed with it
    try:
        until(lambda: gpu.governor()["state"] == "running", "the governor never said it runs")
        with dispatch.interactive(dispatch.Level.CHAT):
            until(lambda: _min(d) == 1400, "the clock was not held while a chat ran")
            until(lambda: gpu.governor().get("pinned") is True, "the tab did not see it held")
        until(lambda: _min(d) == 400, "the clock was not let go after the chat")
        with dispatch.interactive(dispatch.Level.QUERY):
            until(lambda: _min(d) == 1400, "held again")
            stop.set()
            t.join(5)
    finally:
        stop.set()
        t.join(5)
    assert not t.is_alive(), "the governor's thread ended"
    assert _min(d) == 400, "a stopping governor gives the clock back"
    assert gpu.governor()["state"] == "absent", "a stopped governor is not running"


def test_missing_frequency_files_are_an_error_the_tab_shows(tmp_path, store, monkeypatch):
    monkeypatch.setattr(config, "GOVERNOR_HEARTBEAT_S", 0.05)
    stop = threading.Event()
    t = threading.Thread(target=gpu_governor.run, args=(stop, tmp_path / "nowhere"),
                         daemon=True)
    t.start()
    deadline = time.monotonic() + 5
    while gpu.governor()["state"] != "error" and time.monotonic() < deadline:
        time.sleep(0.02)
    state = gpu.governor()
    stop.set()
    t.join(5)
    assert state["state"] == "error" and "no frequency files" in state["error"], state


def test_no_heartbeat_reads_as_absent(tmp_path, store, monkeypatch):
    assert gpu.governor() == {"state": "absent"}
    gpu_governor._publish({"pinned": False, "rest_mhz": 400, "max_mhz": 2800, "error": None})
    assert gpu.governor()["state"] == "running"
    monkeypatch.setattr(config, "GOVERNOR_STALE_S", -1.0)
    assert gpu.governor() == {"state": "absent"}, "a stale heartbeat is not a governor"


def test_the_system_tab_says_when_the_governor_is_absent(tmp_path, isolated_config):
    """The operator (2026-09-20): if the governor is not available, say so in
    the System tab — it costs only performance."""
    from app.surfaces import web
    body = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="unset", url="", governor={"state": "absent"})
    assert "GPU governor not running" in body and "87 s against 64 s" in body
    body = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="unset", url="", governor={"state": "running", "pinned": True,
                                         "rest_mhz": 400, "max_mhz": 2800})
    assert "clock held at 2800 MHz" in body
    body = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="unset", url="", governor={"state": "error", "error": "cannot write min_freq: x"})
    assert "cannot set the clock" in body and "cannot write min_freq" in body


def test_the_hold_is_a_fraction_of_the_card_not_a_frequency(tmp_path, store):
    """VENDOR INDEPENDENCE (operator, 2026-09-20). The hold is
    computed from what the card itself reports, so the same rule carries to
    any GPU and no vendor's clock range is written down anywhere."""
    for top, floor in ((2800, 400), (1550, 200), (900, 300)):
        d = tmp_path / f"c{top}"
        d.mkdir()
        (d / "min_freq").write_text(f"{floor}\n")
        (d / "rp0_freq").write_text(f"{top}\n")
        (d / "rpn_freq").write_text(f"{floor}\n")
        g = gpu_governor.Governor(d)
        assert g.hold == max(floor, int(top * gpu_clock.HOLD_FRACTION))
        assert floor <= g.hold <= top, "never below the floor, never above the top"
        g.step(True)
        assert _min(d) == g.hold
        assert g.status()["hold_mhz"] == g.hold


def test_a_card_whose_floor_is_above_half_its_top_gets_the_floor(tmp_path, store):
    """A narrow range must not produce a min_freq the driver would refuse."""
    d = tmp_path / "narrow"
    d.mkdir()
    (d / "min_freq").write_text("1000\n")
    (d / "rp0_freq").write_text("1200\n")
    (d / "rpn_freq").write_text("1000\n")     # floor above half the top
    g = gpu_governor.Governor(d)
    assert g.hold == 1000
    g.step(True)
    assert _min(d) == 1000
