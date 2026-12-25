"""The Library's "acknowledge license…" (invariant 9; 04 §4.4, 09 §9.13).

From 2026-09-13 to 2026-12-25 the button showed the terms and its route
always answered 400, naming the command: it could never succeed. It now
records what `louise hold collection ack` records, through the same function
(app/hold/ack.py), and only of the text the page showed.
"""
import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.engines import collections as collections_mod, licensing, spaces
from app.hold import ack, codex as cx, collection as col
from app.store import config
from app.surfaces import louise, web
from app.surfaces.api import app
from tests import browser_support
from tests.hold.conftest import pubmed

# longer than the 8,000 characters the page once cut it at, CRLF kept, markup inert
TERMS = b"TERMS <b>of</b> use\r\n" + b"a clause of the terms.\n" * 600 + b"THE LAST CLAUSE\n"
ROUTE = "/admin/library/pubmed"


def _sha(b: bytes) -> str:
    return "sha256:" + hashlib.sha256(b).hexdigest()


@pytest.fixture
def held(isolated_config):
    """`pubmed`, red-class, held and served, its terms not acknowledged."""
    root = collections_mod.louise_root() / "collections"
    codex = replace(pubmed(), license=cx.License("red", _sha(TERMS)))
    col.create(root, codex)
    terms = root / "pubmed" / "shard" / "LICENSE-TERMS"
    terms.parent.mkdir(parents=True, exist_ok=True)
    terms.write_bytes(TERMS)
    collections_mod.config_toml_path("pubmed").write_text(f'codex = "{codex.collection_id}"\n', encoding="utf-8")
    licensing.reset_peer_acks()
    yield root, codex, terms
    licensing.reset_peer_acks()


@pytest.fixture
def client(held, monkeypatch):
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("abc123", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    with TestClient(app) as c:
        c.headers["X-Admin-Token"] = "sekrit"
        yield c


def _state() -> str:
    return licensing.state_for(collections_mod.by_name("pubmed"))


def test_the_button_records_what_the_command_records(client, held):
    root, codex, _ = held
    assert _state() == licensing.MISSING
    page = client.get("/admin/library").text
    assert "onclick=\"ackLicense('pubmed')\"" in page

    shown = client.get(f"{ROUTE}/terms").json()
    assert shown["license_class"] == "red"
    assert [t["member"] for t in shown["texts"]] == ["LICENSE-TERMS"]
    assert shown["texts"][0]["text"].encode() == TERMS, "whole, never cut"

    r = client.post(f"{ROUTE}/ack", json={"terms_sha256": shown["terms_sha256"]})
    assert r.status_code == 200, r.text
    path = root / "pubmed" / "state" / "ack.json"
    by_button = json.loads(path.read_bytes())
    assert _state() == licensing.ACKNOWLEDGED, "in force at once, in this process"
    assert "onclick=\"ackLicense('pubmed')\"" not in client.get("/admin/library").text
    assert not list(path.parent.glob("ack.json.*")), "nothing half-written left"

    path.unlink()
    assert louise.main(["hold", "collection", "ack", "pubmed", "--root", str(root), "--yes"]) == 0
    by_command = json.loads(path.read_bytes())
    assert by_button.pop("time").endswith("Z") and by_command.pop("time").endswith("Z")
    assert by_button == by_command


def test_an_acknowledgement_of_another_text_is_refused(client, held):
    root, _, _ = held
    r = client.post(f"{ROUTE}/ack", json={"terms_sha256": _sha(b"what it said before\n")})
    assert r.status_code == 409 and "read them again" in r.json()["detail"]
    assert client.post(f"{ROUTE}/ack", json={}).status_code == 422, "which text was read is always said"
    assert not (root / "pubmed" / "state" / "ack.json").exists()
    assert _state() == licensing.MISSING


@pytest.mark.parametrize("spoil,says", [
    (lambda p: p.write_bytes(TERMS.replace(b"\r\n", b"\n")), "byte-exact"),
    (lambda p: p.unlink(), "no shard/LICENSE-TERMS")])
def test_terms_that_are_not_the_pinned_ones_are_neither_shown_nor_acknowledged(client, held, spoil, says):
    root, codex, terms = held
    spoil(terms)
    for r in (client.get(f"{ROUTE}/terms"),
              client.post(f"{ROUTE}/ack", json={"terms_sha256": codex.license.terms_sha256})):
        assert r.status_code == 409 and says in r.json()["detail"]
    assert not (root / "pubmed" / "state" / "ack.json").exists()


def test_only_an_admin_acknowledges(client, held):
    root, codex, _ = held
    r = client.post(f"{ROUTE}/ack", json={"terms_sha256": codex.license.terms_sha256},
                    headers={"X-Admin-Token": "wrong"})
    assert r.status_code == 401
    assert not (root / "pubmed" / "state" / "ack.json").exists()


def test_a_step_sisters_two_texts_are_both_shown(tmp_path, monkeypatch):
    """Each against its own pin (09 §9.13); one missing or changed refuses."""
    from types import SimpleNamespace
    src, own = b"her source's terms\n", b"her own licence\n"
    combined = "sha256:" + licensing.combined_terms_sha256(_sha(src), _sha(own))
    codex = SimpleNamespace(collection_id="sha256:" + "c" * 64, license=SimpleNamespace(
        cls="yellow", terms_sha256=combined,
        terms=[{"of": "source", "sha256": _sha(src)}, {"of": "own", "sha256": _sha(own)}]))
    shard = tmp_path / "s" / "shard"
    shard.mkdir(parents=True)
    (shard / "LICENSE-TERMS").write_bytes(src)
    with pytest.raises(cx.CodexError, match="no shard/LICENSE-TERMS-OWN"):
        ack.record(tmp_path, "s", codex, read=combined, now="2026-12-25T00:00:00Z")
    (shard / "LICENSE-TERMS-OWN").write_bytes(own)
    assert ack.texts(tmp_path, "s", codex) == [("LICENSE-TERMS", src), ("LICENSE-TERMS-OWN", own)]
    out = ack.record(tmp_path, "s", codex, read=combined, now="2026-12-25T00:00:00Z")
    assert json.loads(out.read_bytes())["terms_sha256"] == combined


@pytest.mark.skipif(not browser_support.available(), reason=browser_support.REASON)
def test_the_click_shows_the_whole_text_and_acknowledges_it(client, held, tmp_path):
    """The rendered page in a real browser, its request then sent to the real route."""
    out = tmp_path / "page"
    out.mkdir()
    (out / "library.html").write_text(client.get("/admin/library").text, encoding="utf-8")
    (out / "terms.json").write_text(client.get(f"{ROUTE}/terms").text, encoding="utf-8")
    here = Path(__file__).resolve().parent
    run = subprocess.run([browser_support.NODE, str(here / "browser" / "library_ack.js"), str(out),
                          str(here.parent / "app" / "static")],
                         capture_output=True, text=True, timeout=120, env=browser_support.env())
    assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
    got = json.loads(run.stdout.strip().splitlines()[-1])
    assert len(got["texts"]) == 1 and got["texts"][0].endswith("THE LAST CLAUSE\n")
    assert got["texts"][0].startswith("TERMS <b>of</b> use"), "shown as text, never as markup"
    assert got["before"] == 0, "reading posts nothing"
    assert [p["path"] for p in got["posts"]] == [f"{ROUTE}/ack"]
    r = client.post(got["posts"][0]["path"], content=got["posts"][0]["body"],
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    assert _state() == licensing.ACKNOWLEDGED
