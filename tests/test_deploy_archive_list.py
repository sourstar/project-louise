"""What the deploy's archive holds (München, 2026-12-26: 93f77b8b stopped on
a test that reads .gitattributes, which was not in it; the phone app's
folder, which tests/test_phone.py reads, was not either; nor, for 0a8d577,
CLAUDE.md, which tests/test_moe_record_replay.py reads, and pytest.ini)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = (REPO / "deploy/16f/deploy-louise-madlad-t5.sh").read_text(encoding="utf-8")
#: at the top of the repository, and why no deploy needs it
NOT_SENT = {".env.example", ".scratch_probe.py", "LICENSE", "README.md", "calibration.live.json",
            "docker-compose.yaml", "tests_campaign"}


def _list(name: str) -> set[str]:
    return set(re.search(rf'^{name}="([^"]+)"', SCRIPT, re.M).group(1).split())


def test_the_command_written_on_top_sends_what_is_promoted():
    said = re.search(r"git archive <sha> (.+?) \(native/", SCRIPT, re.S).group(1).replace("\n#", " ").split()
    assert set(said) == _list("TREE") | _list("FILES") | {"deploy"}


def test_what_is_at_the_top_is_sent_or_said_not_to_be():
    git = subprocess.run(["git", "ls-tree", "--name-only", "HEAD"], cwd=REPO, capture_output=True, text=True)
    if git.returncode:
        pytest.skip("no repository here (the deploy's own tree)")
    assert set(git.stdout.split()) - NOT_SENT == _list("TREE") | _list("FILES") | {"deploy"}
