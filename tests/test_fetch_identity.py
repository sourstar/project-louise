"""Who the node says it is to an origin that asks (operator, 2026-12-08):
the operator's own name (platform.toml `[node] fetch_identity`), else the
peer id, else "Project Louise"; resolved at every request, written in ONE
module (app/store/fetch_identity.py)."""
from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from app.store import fetch_identity, platform_config

APP = Path(__file__).resolve().parents[1] / "app"

#: a declared identity written as a literal anywhere but app/store/fetch_identity.py
_LITERAL = [
    re.compile(r"""["']User-Agent["']\s*:\s*f?["']"""),          # {"User-Agent": "..."}
    re.compile(r"""["']user_agent["']\s*:\s*f?["']"""),          # libtorrent's setting
    re.compile(r"""\bUSER_AGENT\s*=\s*\(?\s*f?["']"""),          # USER_AGENT = "..."
    re.compile(r"""["']tool["']\s*:\s*["']louise["']"""),       # NCBI's `tool`, as it was
]


@pytest.fixture
def node(monkeypatch, tmp_path):
    """A node whose platform.toml is in tmp_path, with no key unless a test
    gives it one (`node.peer = ...`)."""
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(platform_config, "_SEEN", (None, None))

    class Node:
        peer: str | None = None
        path = platform_config.platform_path()
    n = Node()
    monkeypatch.setattr(fetch_identity, "peer_id", lambda: n.peer)
    return n


PEER = "ed25519:" + "ab" * 32


def test_no_key_and_no_name_is_the_projects(node):
    assert fetch_identity.resolved() == ("Project Louise", fetch_identity.NO_KEY)
    assert fetch_identity.user_agent(f"httpx/{httpx.__version__}") == \
        f"Project Louise (+https://github.com/sourstar/project-louise) httpx/{httpx.__version__}"
    assert fetch_identity.user_agent() == "Project Louise (+https://github.com/sourstar/project-louise)"
    assert fetch_identity.tool() == "Project_Louise"


def test_the_peer_id_by_default(node):
    node.peer = PEER
    assert fetch_identity.resolved() == (PEER, fetch_identity.PEER)
    assert fetch_identity.user_agent("libtorrent") == f"{PEER} (+{fetch_identity.CONTACT}) libtorrent"


def test_the_operators_name_over_the_peer_id_then_reset_to_it(node):
    node.peer = PEER
    out = fetch_identity.write("Project Louise")
    assert out["identity"] == "Project Louise" and out["from"] == fetch_identity.CUSTOM and out["changed"]
    assert 'fetch_identity = "Project Louise"' in node.path.read_text()
    assert fetch_identity.tool() == "Project_Louise", "NCBI's tool: no internal spaces"
    assert fetch_identity.write("Project Louise")["changed"] is False, "the same name again changes nothing"
    out = fetch_identity.write(None)
    assert out["identity"] == PEER and out["from"] == fetch_identity.PEER and out["changed"]
    assert "fetch_identity" not in node.path.read_text()


def test_writing_keeps_the_rest_of_the_file(node):
    node.path.write_text('# mine\n[node]\ntitle = "Casa"   # the header\n', encoding="utf-8")
    fetch_identity.write("Casa Rossi archive")
    text = node.path.read_text()
    assert text.startswith('# mine\n[node]\ntitle = "Casa"   # the header\n')
    assert platform_config.load().fetch_identity == "Casa Rossi archive"


@pytest.mark.parametrize("bad", ["", " ", "two\nlines", "caf\u00e9", "x" * 101, " padded"])
def test_a_name_that_cannot_travel_in_a_header_is_refused_and_nothing_written(node, bad):
    if bad.strip() and bad == " padded":
        assert fetch_identity.write(bad)["identity"] == "padded", "surrounding spaces are trimmed"
        return
    with pytest.raises(ValueError, match="printable ASCII"):
        fetch_identity.write(bad)
    assert not node.path.exists()


def test_a_file_written_by_hand_with_a_bad_name_does_not_load(node):
    node.path.write_text('[node]\nfetch_identity = "caf\u00e9"\n', encoding="utf-8")
    with pytest.raises(platform_config.schedule_mod.ScheduleError, match="fetch_identity"):
        platform_config.load()
    assert fetch_identity.name() == "Project Louise", "a fetch is never refused for its name"


def test_a_file_broken_later_keeps_the_last_name_that_loaded(node):
    fetch_identity.write("Biblioteca Rossi")
    assert fetch_identity.name() == "Biblioteca Rossi"
    node.path.write_text('[node]\nfetch_identity = "two\\nlines"\n', encoding="utf-8")
    assert fetch_identity.name() == "Biblioteca Rossi", "the last name that loaded, never a refused fetch"


def test_a_changed_name_is_in_force_at_the_next_request_without_restart(node, monkeypatch):
    from app.rage import origin_client
    monkeypatch.setattr(origin_client, "_clients", {})
    c = origin_client.client_for("https://o.example/a")
    assert c.headers["user-agent"].startswith("Project Louise (+")
    fetch_identity.write("Biblioteca Rossi")
    assert origin_client.client_for("https://o.example/b") is c, "the same client, its cookies kept"
    assert c.headers["user-agent"].startswith("Biblioteca Rossi (+")


def test_every_declared_identity_comes_from_the_one_module():
    found = []
    for p in sorted(APP.rglob("*.py")):
        if p.name == "fetch_identity.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if any(r.search(line) for r in _LITERAL):
                found.append(f"{p.relative_to(APP.parent)}:{i}: {line.strip()}")
    assert not found, "an identity written outside app/store/fetch_identity.py:\n" + "\n".join(found)


def test_the_fetchers_declare_it(node):
    from app.acquire import git, specs, transport_https
    from app.ask import freshness
    from app.rage import origin_client
    fetch_identity.write("Biblioteca Rossi")
    for ua in (origin_client.user_agent(), transport_https._user_agent(), specs._wiki_user_agent(),
               git._user_agent(), freshness.user_agent()):
        assert ua.startswith("Biblioteca Rossi (+https://"), ua
    from app.acquire import cellar
    assert cellar._headers()["User-Agent"].startswith("Biblioteca Rossi (+https://")


def test_the_command_shows_sets_and_resets(node, capsys):
    import json
    from app.surfaces import louise
    node.peer = PEER
    assert louise.main(["node", "identity", "set", "Project Louise"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["identity"] == "Project Louise" and out["from"] == fetch_identity.CUSTOM
    assert louise.main(["node", "identity", "show"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["user_agent"].startswith("Project Louise (+") and out["peer_id"] == PEER
    assert louise.main(["node", "identity", "reset"]) == 0
    assert json.loads(capsys.readouterr().out)["identity"] == PEER
    assert louise.main(["node", "identity", "set", "café"]) == 2
    assert "printable ASCII" in capsys.readouterr().err


def test_the_network_tab_shows_sets_and_resets_it_for_an_admin_only(isolated_config, node, monkeypatch):
    from fastapi.testclient import TestClient

    from app.store import config
    from app.engines import model_pins
    from app.surfaces.api import app
    said = []
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    monkeypatch.setattr(model_pins, "node_event", lambda level, text: said.append(text))
    node.peer = PEER
    admin = {"X-Admin-Token": "sekrit"}
    with TestClient(app) as c:
        page = c.get("/admin/network", headers=admin).text
        assert "Identity to origins" in page and f"{PEER} (+{fetch_identity.CONTACT})" in page
        assert c.post("/admin/network/identity", json={"identity": "Project Louise"}).status_code in (401, 403)
        r = c.post("/admin/network/identity", json={"identity": " Project Louise "}, headers=admin)
        assert r.status_code == 200 and r.json()["identity"] == "Project Louise" and r.json()["custom"]
        assert said == [f"identity to origins set from the Network tab: Project Louise ({fetch_identity.CUSTOM})"]
        assert 'value="Project Louise"' in c.get("/admin/network", headers=admin).text
        assert c.get("/admin/network/identity", headers=admin).json()["user_agent"].startswith("Project Louise (+")
        r = c.post("/admin/network/identity", json={"identity": "two\nlines"}, headers=admin)
        assert r.status_code == 400 and "printable ASCII" in r.json()["detail"]
        r = c.post("/admin/network/identity", json={"identity": None}, headers=admin)
        assert r.json()["identity"] == PEER and r.json()["from"] == fetch_identity.PEER and not r.json()["custom"]
