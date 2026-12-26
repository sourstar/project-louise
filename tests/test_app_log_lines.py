"""The app's `logging` lines at INFO reach the log (app/format/log_lines.py
`app_lines`; München's reading on live 047d25d, 2026-12-26: the text load
switched to the figures load at 07:03 and the worker's log never said so,
because nothing configured `logging` and Python's default dropped every
`log.info` of app/)."""
from __future__ import annotations

import inspect
import io
import logging
import sys

import pytest

from app.format import log_lines


@pytest.fixture
def app_logger():
    app = logging.getLogger("app")
    handlers, level = list(app.handlers), app.level
    app.handlers[:] = []                         # a test before this one in the process may have started the app
    app.setLevel(logging.NOTSET)
    yield app
    app.handlers[:] = handlers
    app.setLevel(level)


def test_without_it_an_app_info_line_is_lost(app_logger, monkeypatch):
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    logging.getLogger("app.engines.text_load").info("text load: a → b (why)")
    assert err.getvalue() == "", "the default this fixes: INFO dropped"


def test_an_app_info_line_reaches_stderr_as_it_is_when_written(app_logger, monkeypatch):
    assert log_lines.app_lines() is True
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)      # after install: the tee comes the same way
    logging.getLogger("app.engines.text_load").info(
        "text load: %s on %s → %s (%s)", "vega-nemotron-3-embed-1b", "http://h:1",
        "vega-nemotron-3-embed-1b-figures", "gutenberg-nemo embeds images")
    assert err.getvalue() == ("text load: vega-nemotron-3-embed-1b on http://h:1 → "
                              "vega-nemotron-3-embed-1b-figures (gutenberg-nemo embeds images)\n")


def test_a_warning_reads_as_before_and_once(app_logger, monkeypatch):
    log_lines.app_lines()
    assert log_lines.app_lines() is False, "a second call adds no second handler"
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    logging.getLogger("app.engines.run_check").warning("EUR-Lex5: a warning")
    assert err.getvalue() == "EUR-Lex5: a warning\n", "the message alone, as logging.lastResort wrote it"


def test_other_loggers_keep_their_level(app_logger, monkeypatch):
    log_lines.app_lines()
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    logging.getLogger("httpx").info("HTTP Request: POST http://h:1/v1/embeddings")
    assert err.getvalue() == ""


def test_the_worker_and_the_web_put_it_in_place():
    from app.node import worker
    from app.surfaces import web_main
    assert "log_lines.app_lines()" in inspect.getsource(worker.main)
    assert "log_lines.app_lines()" in inspect.getsource(web_main.main)
