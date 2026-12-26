"""The new web interface as files and routes (gui/; 07 §7.4 "Every route is
public"): it calls the public API and nothing else, its shell, and what the API
gained for it. What it does in a browser: tests/test_gui_browser.py."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.ask import ask_pdf
from app.surfaces import web
from tests.test_public_api import _hit, _paths, _searches, client  # noqa: F401 — the fixture

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [*sorted((ROOT / "gui/src").rglob("*.ts*")),
           *(ROOT / "app/static" / f for f in ("voice.js", "voiceprint.js", "debug.js"))]
#: the old pages the menu opens until theirs are built
OLD_PAGES = {"/library", "/admin/library", "/admin/archive", "/admin/network", "/admin/system", "/admin/users",
             "/connect", "/help", "/debug", "/login"}


def _addresses() -> list[tuple[str, str]]:
    return [(f.name, a) for f in SOURCES
            for a in re.findall(r"""(?<!PAGES \+ )['"`](/(?:api|v1|ask|read|admin|library|connect|help|debug|login)\b[^'"`?$\s]*)""",
                                f.read_text(encoding="utf-8"))]


def test_every_address_the_interface_names_is_public_and_in_the_documents():
    paths, spec = _paths(), "".join(p.read_text(encoding="utf-8") for p in (ROOT / "docs").glob("0[57]*.md"))
    found = _addresses()
    assert len({a for _, a in found if a.startswith("/api/")}) >= 20, "the walk found too little"
    for name, address in found:
        if address in OLD_PAGES:
            assert name in ("Shell.tsx", "api.ts", "debug.js"), f"{name}: {address} is an old page"
            continue
        assert re.match(r"/(api|v1)/", address), f"{name}: {address} is no route of the API"
        route = address.rstrip("/")
        assert route in paths or any(p.startswith(route + "/{") for p in paths), f"{name}: {address} is not a route"
        rest = route.removeprefix("/api/ask/")
        assert f"{route}" in spec or f"`{rest}`" in spec or route.startswith("/v1/"), f"{name}: {address} is not in 05 or 07"


def test_one_file_of_the_interface_asks_the_node():
    for f in SOURCES[:-3]:
        text = f.read_text(encoding="utf-8")
        assert f.name == "api.ts" or not re.search(r"\bfetch\(|new EventSource|XMLHttpRequest|sendBeacon", text), f.name
        assert "dangerouslySetInnerHTML" not in text and "innerHTML" not in text, f"{f.name}: no text becomes HTML"


def test_the_packages_are_exact_and_from_the_registry():
    package = json.loads((ROOT / "gui/package.json").read_text(encoding="utf-8"))
    for name, version in {**package["dependencies"], **package["devDependencies"]}.items():
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"{name} {version}"
    lock = json.loads((ROOT / "gui/package-lock.json").read_text(encoding="utf-8"))["packages"]
    assert len(lock) > 50
    for name, p in lock.items():
        if name:
            assert p["resolved"].startswith("https://registry.npmjs.org/") and p["integrity"].startswith("sha512-"), name


def test_the_image_builds_it_and_the_node_gets_the_files_alone():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert docker.count("COPY --from=gui /build/app/static/gui ./app/static/gui") == 2, "the test image and the node's"
    assert "RUN npm ci" in docker
    assert "app/static/gui" in (ROOT / ".dockerignore").read_text(encoding="utf-8"), "never a developer's own build"


def test_the_shell_is_one_file_for_every_address(client, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(web, "APP_DIR", tmp_path)
    r = client.get("/app/ask")
    assert r.status_code == 503 and "not built" in r.text
    (tmp_path / "static/gui").mkdir(parents=True)
    (tmp_path / "static/gui/index.html").write_text("<title>Louise</title>", encoding="utf-8")
    for address in ("/app/ask", "/app/read/gutenberg/1", "/app/"):
        r = client.get(address)
        assert (r.status_code, r.text, r.headers["cache-control"]) == (200, "<title>Louise</title>", "no-cache")


def test_nobody_is_told_the_node_s_title_and_that_a_login_is_needed(client):  # noqa: F811
    from app.ask import users
    title = client.get("/api/me").json()["title"]
    assert title
    users.add("ada")
    got = client.get("/api/me").json()
    assert got["login_required"] and got["title"] == title


def test_a_result_says_which_searches_found_it(client, monkeypatch):  # noqa: F811
    _searches(monkeypatch, [_hit(1, sources=["dense", "fts:it"]), _hit(2)])
    hits = client.post("/api/ask/search", json={"query": "q"}).json()["lists"][0]["hits"]
    assert hits[0]["sources"] == ["dense", "fts:it"] and "sources" not in hits[1]


def test_the_pdf_draws_a_reference_s_plates():
    """`plates` where a reference has them, a picture of another record under its own name."""
    ref = {"collection": "met", "uid": "met:1", "title": "T", "passage": "p", "figures": [{"hash": "sha256:f"}], "plates": [
        {"kind": "img", "hash": "sha256:a", "caption": "The ship"},
        {"kind": "img", "hash": "sha256:b", "collection": "mother", "uid": "mother:9"},
        {"kind": "link", "href": "https://example.org/p"}, {"kind": "download", "why": "not displayable"}, "junk"]}
    plates = ask_pdf.from_given("q", "A [1].", [ref]).references[0].plates
    assert [(p.kind, p.collection, p.uid, p.hash) for p in plates[:2]] == [
        ("img", "met", "met:1", "sha256:a"), ("img", "mother", "mother:9", "sha256:b")]
    assert [p.kind for p in plates[2:]] == ["link", "none"] and plates[3].note == "not displayable"
    no_plates = ask_pdf.from_given("q", "A.", [{k: v for k, v in ref.items() if k != "plates"}]).references[0].plates
    assert len(no_plates) == 1, "its figures, as before"
