"""Buttons are spaced the same both ways, and hidden means hidden (operator,
2026-12-10: "the buttons' vertical spacing shall be equal to the horizontal
spacing between buttons"), with the page's own stylesheet in a real browser
(tests/browser/button_spacing.js)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests import browser_support

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = Path(__file__).parent / "browser" / "button_spacing.js"


@pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)
def test_buttons_keep_one_gap_both_ways_and_a_hidden_one_is_not_drawn(tmp_path):
    shutil.copy(ROOT / "app" / "static" / "admin.css", tmp_path / "admin.css")
    run = subprocess.run([browser_support.NODE, str(SCRIPT), str(tmp_path)], capture_output=True,
                         text=True, timeout=120, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout, report
