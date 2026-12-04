"""The deploy's ONLY_EXTRA switch (operator, 2026-12-01: "only the relevant
tests are run before deployment"): the fixed lists skipped, TESTS_EXTRA alone
— and never with no TESTS_EXTRA. The blocks between their markers are run by
bash, `docker` and `say` stood in for (as tests/test_deploy_tests_extra.py)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "16f" / "deploy-louise-madlad-t5.sh"


def _between(start: str, end: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    return text[text.index(start):text.index(end)]


def _run(tmp_path, block: str, env_extra: dict[str, str]) -> tuple[int, str, list[str]]:
    calls = tmp_path / "docker-calls"
    stub = ('set -euo pipefail\n'
            f'ROOT={tmp_path}\nTEST_CPU_SHARES=8192\nTEST_BOUND=1800\nONLY_EXTRA=${{ONLY_EXTRA:-0}}\n'
            'say() { echo "SAY $*"; }\n'
            f'docker() {{ printf "%s\\n" "$*" >> {calls}; }}\n')
    env = {k: v for k, v in os.environ.items() if k not in ("ONLY_EXTRA", "TESTS_EXTRA")} | env_extra
    r = subprocess.run(["bash", "-c", stub + block], env=env, capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout + r.stderr, calls.read_text().splitlines() if calls.exists() else []


def _fixed() -> str:
    return _between("# >>> FIXED TESTS", "# <<< FIXED TESTS")


def test_the_fixed_lists_run_by_default(tmp_path):
    rc, out, calls = _run(tmp_path, _fixed(), {})
    assert rc == 0, out
    assert sum("-m pytest" in c for c in calls) == 4, "the long list, test_rename, test_codex, vega"


def test_only_extra_skips_them_and_keeps_the_config_read(tmp_path):
    rc, out, calls = _run(tmp_path, _fixed(), {"ONLY_EXTRA": "1"})
    assert rc == 0, out
    assert not any("-m pytest" in c for c in calls)
    assert any("node_profile" in c for c in calls), "the live platform.toml read stays"
    assert "ONLY_EXTRA=1: the fixed lists skipped" in out


@pytest.mark.parametrize("extra, stops", [(None, True), ("tests/test_a.py", False)])
def test_only_extra_without_a_list_stops_before_anything_is_staged(tmp_path, extra, stops):
    block = _between("# >>> ONLY_EXTRA", "# <<< ONLY_EXTRA")
    env = {"ONLY_EXTRA": "1"} | ({"TESTS_EXTRA": extra} if extra else {})
    rc, out, _ = _run(tmp_path, block, env)
    assert (rc != 0) is stops, out
    if stops:
        assert "ONLY_EXTRA=1 needs TESTS_EXTRA" in out


def test_the_pinned_tokenizer_check_stays_outside_the_switch():
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.index("# <<< FIXED TESTS") < text.index("tests/test_chunking_legal_spans.py")
