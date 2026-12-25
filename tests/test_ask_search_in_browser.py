"""Text, images or both sits above Quality / Speed (operator, 2026-12-25;
docs/notes/text-image-search.md), measured in a real browser
(tests/browser/ask_search_in.js): directly above it in one column on a
desktop and on a phone, Text by default, the reader's choice remembered."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.surfaces import web
from app.surfaces.api import app
from tests import browser_support

SCRIPT = Path(__file__).parent / "browser" / "ask_search_in.js"
STATIC = Path(__file__).resolve().parent.parent / "app" / "static"

pytestmark = pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)


def test_the_switch_sits_above_quality_or_speed_and_is_remembered(isolated_config, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "_image_search_offered", lambda public: True)
    (tmp_path / "ask.html").write_text(TestClient(app).get("/ask").text, encoding="utf-8")
    run = subprocess.run([browser_support.NODE, str(SCRIPT), str(tmp_path), str(STATIC)], capture_output=True,
                         text=True, timeout=300, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout, report
