"""The live engine's paging bounded by the host (München, 2026-11-30 22:04Z;
docs/notes/paging-bounded.md, "The live engine"): `engine-host.series` is the
live `engine-memory` line for line plus 0038 as written for the upstream chain,
and its name is held; the note says what happened and what the card checks."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "paging-bounded.md").read_text(encoding="utf-8").split())
NAME = "ab5574b6d386"


def _lines(p: Path) -> list[str]:
    return [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def test_the_live_engine_plus_0038_and_its_name_are_held():
    assert _lines(STAGED / "engine-host.series") == _lines(STAGED / "engine-memory.series") + [
        "staged/0038-llama-cpp-sycl-paging-bounded-by-the-host.patch"]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          env=dict(os.environ, SERIES_FILE=str(STAGED / "engine-host.series"), NAME_ONLY="1"),
                          cwd=ROOT, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    "global_oom", "18.5 GB at 22:03, 23.4 GB at 22:04:14", "GGML_SYCL_HOST_FLOOR` occurs 0 times", NAME, "applies cleanly",
    "went as before", "the same load with the host held under the floor is refused with 503",
    "all three PASS", "keeps 61440 MiB (the host's floor)", "pid unchanged (2352170)", "no load-failure cooldown",
    "A twin for a paging check carries no group", "Open after step 5", "the same 375/379 as on `2730aa92d06d`",
])
def test_the_note_says_what_happened_and_what_the_card_checks(said):
    assert said in NOTE, said
