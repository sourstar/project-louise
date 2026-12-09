"""The follow-up on the Ask page, in a real browser (docs/notes/hands-free-voice.md
§6 Decision 4A, §10.1; operator, 2026-12-09: "A").

tests/browser/ask_followup.js drives the real page against a scripted node:
the first question carries nothing before it; a follow-up's search and answer
carry the questions and answers before it; an aborted answer never joins;
six turns at most, the last ones; a reload keeps the conversation; "new
conversation" ends it."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import web
from app.api import app
from tests import browser_support

SCRIPT = Path(__file__).parent / "browser" / "ask_followup.js"

pytestmark = pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)


def test_the_ask_page_keeps_and_sends_its_conversation(isolated_config, tmp_path):
    (tmp_path / "ask.html").write_text(TestClient(app).get("/ask").text, encoding="utf-8")
    hits = [{"chunk_id": "c:1:0:1", "book_id": 1, "source_collection": "c", "lang": "it",
             "title": "Title 1", "authors": "", "chapter": "Chapter 1",
             "text": "Napoleone nacque ad Ajaccio.", "origin_url": None}]
    (tmp_path / "results.html").write_text(web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": hits, "timings": {"fts": 1}}), encoding="utf-8")
    run = subprocess.run([browser_support.NODE, str(SCRIPT), str(tmp_path)], capture_output=True,
                         text=True, timeout=300, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout, report
    assert "FAIL" not in run.stdout, report
