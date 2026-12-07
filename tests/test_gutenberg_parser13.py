"""PARSER 13 (B1, for Architecture and the operator; not deployed): the
marks the parser's walk keeps (tests/test_gutenberg_marks.py) stored in the
record as `extra.marks` — a 09 §9.5 change, so a new parser version, with
parser 12 kept for what was built by it."""
from __future__ import annotations

from pathlib import Path

from app.plugins.base import DocRef
from app.plugins.gutenberg.source import GutenbergSource
from tests.test_gutenberg_marks import BOOK
from tests.test_plugins_gutenberg_epub import build, page


def _book(tmp_path: Path, n: int) -> Path:
    d = tmp_path / str(n)
    d.mkdir()
    build(d / f"pg{n}-images.epub", [("a.xhtml", page(BOOK))])
    return d


def test_the_record_carries_the_marks_and_parser_12_does_not(tmp_path: Path):
    d = _book(tmp_path, 7)
    src = GutenbergSource()
    ref = DocRef(source_id="gutenberg", native_id="7", locator=str(d))
    doc = src.parse(src.fetch(ref))
    assert src.PARSER_VERSION == 13
    assert [len(r) for r in doc.extra["marks"]] == [3, 1, 1, 3]
    v12 = src.at_parser_version(12)
    old = v12.parse(v12.fetch(ref))
    assert "marks" not in old.extra and old.sections == doc.sections
    assert {k: v for k, v in doc.extra.items() if k != "marks"} == old.extra
    assert src.at_parser_version(13) is src and src.at_parser_version(11) is None
