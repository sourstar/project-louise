"""The new web interface's Ask page in a real browser (gui/; 07 §7.4 "Every route
is public"), against a node that answers what the app itself answered here:
gui_ask.js, a question from its asking to its PDF; gui_translation.js, the same
page in another language; gui_voice.js, the voice's scripts on it.
tests/browser/gui_node.js is that node, and fails on
any request outside the API. The last test runs the page on the app itself."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import APP_DIR
from app.ask import ask_pdf, users
from app.surfaces.api import app
from tests import browser_support
from tests.test_debug_log_browser import served
from tests.test_public_api import _hit, _searches

GUI = APP_DIR / "static" / "gui"
BROWSER = Path(__file__).parent / "browser"

pytestmark = [
    pytest.mark.own_refs("*.json", "*.json#*"),     # the answers handed to the page's node
    pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON),
    pytest.mark.skipif(not (GUI / "index.html").is_file(),
                       reason="the web interface is not built here (gui/: npm ci && npm run build; the dev image has it)")]

HASH = "sha256:" + "a" * 64
#: what one result can say of itself, all of it on one (05 §5.3)
EVERYTHING = dict(
    authors="Melville, Herman", chapter="Chapter one", first_published=1851, genre="literature",
    work={"kind": "a literary work", "basis": "by its subject headings"}, sources=["dense", "fts:en"],
    moved_by=[{"weight": "catalog_first", "from": 3, "to": 1}], origin_url="https://example.org/1",
    verification="verified", verification_cosine=0.9991, producer="k" * 40,
    editions=[{"uid": "gutenberg:9", "lang": "de", "title": "Moby Dick, deutsch", "held": True, "chunk_id": "gutenberg:9:0:1", "rank": 4}])
PLACED = dict(
    annotations=[{"claim": "c1", "type": "translation-of", "relation": "work", "state": "stale", "method": {"id": "a-matcher"},
                  "record": {"uid": "gutenberg:7", "title": "Another", "lang": "fr", "held": True}}],
    plates=[{"kind": "img", "hash": HASH, "caption": "The ship"}, {"kind": "link", "href": "https://example.org/p", "caption": "", "why": "not held"},
            {"kind": "none", "caption": "", "why": "no page"}],
    described={"by": "a-model", "title": "The Whale", "accuracy": {"text": "91 %", "measured": True, "scored": "2026-12-01", "stratum": {"kind": "print"}},
               "stale": True},
    found_by=["record", "described"], attribution={"by": "A Museum", "updated": "2026-01-01", "link": "https://example.org/a"},
    pictures={"preview": {"url": f"/api/ask/figure?collection=gutenberg&uid=gutenberg%3A1&hash={HASH}&view=1", "hash": HASH, "by": "view", "credit": "A. Painter"},
              "downloads": [{"url": "/api/ask/figure?download=1", "media_type": "image/tiff"}], "link": "https://example.org/o", "away": True},
    matched_figure={"hash": HASH, "seq": 0, "url": f"/api/ask/figure?collection=gutenberg&uid=gutenberg%3A1&hash={HASH}"},
    merged=[{"chunk_id": "gutenberg:1:0:9", "collection": "gutenberg", "text": "her words", "described": {"by": "a-model"}}])


def _passage(n: int) -> str:
    return " ".join(f"<{n}.{i}> The whale of the {n}th book rose beside the ship and the men were silent." for i in range(24))


@pytest.fixture
def answers(isolated_config, monkeypatch, tmp_path):
    """What this app answers, as files: the page's node gives them back."""
    _searches(monkeypatch, [_hit(n, title=f"Title {n}", lang="it", text=_passage(n), **(EVERYTHING if n == 1 else {})) for n in range(1, 13)],
              facts=[{"entity_id": "E1", "label": "A fact", "kind": "gene", "via": {"from": "X", "link": "l", "on": "o"}, "fields": {"k": [1]}}],
              catalog=[{"title": "A catalogue title", "lang": "en"}], legs_withheld=[{"collection": "gutenberg", "leg": "vector", "reason": "not gated"}],
              rerank_withheld=[{"collection": "gutenberg", "reason": "the load outlasted its bound"}], translations={"it": ["x"], "de": ["y"]},
              withheld=[{"collection": "other", "collection_id": "x", "reason": "terms not acknowledged"}],
              language={"only": ["de"], "scope": "main", "by": "translator", "every": False}, timings={"total": 1, "per_collection": {"gutenberg": 1}},
              kind_applied="facts", kind_by="the question", left_out={"count": 2, "by_basis": {"by its subject headings": 2}, "not_applied": []})
    with TestClient(app) as c:
        got = {"me": c.get("/api/me"), "options": c.get("/api/ask/options"),
               "search": c.post("/api/ask/search", json={"query": "whales"}, headers={"X-Louise-Client": "test"})}
    for name, r in got.items():
        assert r.status_code == 200, (name, r.text)
    found = got["search"].json()
    hits = [h for lst in found["lists"] for h in lst["hits"]]
    next(h for h in hits if h["place"] == 1).update(PLACED)
    found["versions"] = {"limit": 1, "timeout_s": 5.0, "fetches": [{"status": "limit", "version": "2020-01-01"}]}
    chunks = [{"seq": i, "chunk_id": f"gutenberg:{hits[0]['uid'][10:]}:{i}", "text": f"Paragraph {i}. " + "Il mare era calmo. " * 12,
               "chapter": f"Capitolo {i // 20}"} for i in range(120)]
    for h in hits:                          # whichever entry is opened, its passage is in the document
        chunks[60] |= {"chunk_id": h["chunk_id"]}
    document = {"collection": "gutenberg", "label": "gutenberg", "source": "Gutenberg", "highlights": [chunks[60]["chunk_id"]],
                "header": {"uid": "gutenberg:1", "title": "Title 1", "lang": "it", "reference": "ref", "origin_url": None, "text_from": "lexical index"},
                "chunks": chunks}
    # a second collection, so that one can be put out of the scope
    options = got["options"].json()
    options["image_search"] = True
    options["collections"].append({**options["collections"][0], "name": "other", "label": "other"})
    for name, body in {**{k: r.json() for k, r in got.items()}, "options": options, "search": found, "document": document}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    return tmp_path


def _run(script: str, *args: object) -> None:
    run = subprocess.run([browser_support.NODE, str(BROWSER / script), *map(str, args)], capture_output=True, text=True,
                         timeout=180, env=browser_support.env())
    report = run.stdout + run.stderr
    assert run.returncode == 0 and "ALL PASSED" in run.stdout and "FAIL" not in run.stdout, report


def test_a_question_from_its_asking_to_its_pdf(answers):
    _run("gui_ask.js", answers, GUI)
    # what the page sends for the PDF is what the API lays out
    body = json.loads((answers / "pdf_body.json").read_text(encoding="utf-8"))
    doc = ask_pdf.from_given(body["question"], body["answer"], body["references"], paper=body["paper"], tz=body["tz"])
    first = doc.references[0]
    assert (first.n, first.title, first.first_published, first.work) == (1, "Title 1", "1851", "a literary work · by its subject headings")
    assert first.passage == _passage(1) and first.moved_by == ["catalogue match: moved from #3 to #1"]
    assert [p.kind for p in first.plates] == ["img", "link", "none", "img", "img", "link"]
    assert first.plates[0].uid == "gutenberg:1" and first.plates[2].note == "no page"


def test_the_page_in_another_language_is_translated_in_the_order_it_is_read(answers):
    _run("gui_translation.js", answers, GUI)


def test_the_voice_works_on_the_page(answers):
    _run("gui_voice.js", answers, GUI)


def test_the_page_on_the_app_itself(isolated_config, monkeypatch):
    _searches(monkeypatch, [_hit(1), _hit(2)])
    _, token = users.add("ada")
    with served(monkeypatch) as address:
        _run("gui_real.js", address, token)
