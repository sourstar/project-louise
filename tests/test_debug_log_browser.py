"""The debug log in a real browser, against the real app (app/ask/debug_log.py,
static/debug.js): the switch, the page's own times joined to the node's, a
drawing measured, the deletion confirmed. tests/browser/debug_log.js drives it."""
from __future__ import annotations

import contextlib
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app.ask import debug_log, users
from app.engines import spaces
from app.surfaces import web
from app.surfaces.api import app
from tests import browser_support
from tests.test_public_api import _hit, _searches

SCRIPT = Path(__file__).parent / "browser" / "debug_log.js"

pytestmark = pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)


@contextlib.contextmanager
def served(monkeypatch):
    """The app on a port of its own: its address."""
    import uvicorn
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=2))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not server.started:
        assert time.monotonic() < deadline, "the app did not start"
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)


def test_a_reader_records_a_question_and_reads_its_times(isolated_config, monkeypatch):
    _searches(monkeypatch, [_hit(1)])
    _, token = users.add("ada")
    users.set_profile("ada", debug=True)
    with served(monkeypatch) as address:
        run = subprocess.run([browser_support.NODE, str(SCRIPT), address, token],
                             capture_output=True, text=True, timeout=120, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout, report
    assert "FAIL" not in run.stdout, report
    assert debug_log.recording(web.debug_home(), "ada"), "deleting the log does not stop recording"
