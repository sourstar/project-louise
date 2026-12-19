"""tests/test_localai_desktop_watchdog.py — the dev PC's LocalAI stops a backend
that stays busy, with no agent (CLAUDE.md: "Louise survives a crash without an
agent"). On Perugia's RX 9060 XT (ROCm 7.2, WSL2) a llama backend hung four
times on 2026-12-18 with the card idle: its main thread spun in a libhsa
signal wait, SIGTERM was ignored, and LocalAI said "model is still busy"
until an agent SIGKILLed it. LocalAI's own busy watchdog is the recovery,
which saves writing one. VeGa's stop SIGKILLs a child that outlives GRACE_S."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "localai-desktop" / "compose.yaml"


def _seconds(v: str) -> float:
    m = re.fullmatch(r"(\d+)([smh])", str(v).strip())
    assert m, f"{v!r} is not a Go duration of one unit"
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]


def test_localai_busy_watchdog_is_on_with_a_bounded_timeout():
    env = yaml.safe_load(COMPOSE.read_text())["services"]["localai"]["environment"]
    assert str(env.get("LOCALAI_WATCHDOG_BUSY")).lower() == "true"
    # long enough for a chat reply from the model served beside the encoders,
    # short enough that a hang does not stop a collection for long
    assert 60 <= _seconds(env["LOCALAI_WATCHDOG_BUSY_TIMEOUT"]) <= 900


def test_vega_stop_kills_a_child_that_ignores_sigterm():
    src = (ROOT / "deploy" / "vega" / "vega_wrapper.py").read_text()
    stop = src[src.index("    def stop(self, grace"):]
    stop = stop[:stop.index("\n\n")]
    assert "self.proc.terminate()" in stop and "self.proc.kill()" in stop
