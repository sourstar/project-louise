"""The node's identity to an origin (operator, 2026-12-08): "Project Louise"
wherever a fetch must declare one, written in ONE module (app/fetch_identity.py)
so production's peer id is one change there."""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from app import fetch_identity

APP = Path(__file__).resolve().parents[1] / "app"

#: a declared identity written as a literal anywhere but app/fetch_identity.py
_LITERAL = [
    re.compile(r"""["']User-Agent["']\s*:\s*f?["']"""),          # {"User-Agent": "..."}
    re.compile(r"""["']user_agent["']\s*:\s*f?["']"""),          # libtorrent's setting
    re.compile(r"""\bUSER_AGENT\s*=\s*\(?\s*f?["']"""),          # USER_AGENT = "..."
    re.compile(r"""["']tool["']\s*:\s*["']louise["']"""),       # NCBI's `tool`, as it was
]


def test_the_user_agent_is_the_name_the_contact_and_the_library():
    assert fetch_identity.user_agent(f"httpx/{httpx.__version__}") == \
        f"Project Louise (+https://github.com/sourstar/project-louise) httpx/{httpx.__version__}"
    assert fetch_identity.user_agent() == "Project Louise (+https://github.com/sourstar/project-louise)"


def test_ncbis_tool_has_no_internal_spaces():
    assert fetch_identity.tool() == "Project_Louise" and " " not in fetch_identity.tool()


def test_every_declared_identity_comes_from_the_one_module():
    found = []
    for p in sorted(APP.rglob("*.py")):
        if p.name == "fetch_identity.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if any(r.search(line) for r in _LITERAL):
                found.append(f"{p.relative_to(APP.parent)}:{i}: {line.strip()}")
    assert not found, "an identity written outside app/fetch_identity.py:\n" + "\n".join(found)


def test_the_fetchers_declare_it():
    from app.acquire import cellar, git, specs, transport_https
    from app.ask import freshness
    from app.hold import sources
    from app.rage import origin_client
    for ua in (origin_client.USER_AGENT, transport_https._USER_AGENT, cellar._USER_AGENT,
               specs._WIKI_USER_AGENT, git._USER_AGENT, sources._USER_AGENT, freshness.USER_AGENT):
        assert ua.startswith("Project Louise (+https://"), ua
