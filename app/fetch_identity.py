"""WHO THE NODE SAYS IT IS to an origin that asks a client to declare itself
(operator, 2026-12-08: "the fetch workers shall identify themselves as
'Project Louise' in case the fetching requires them to declare a user
identity; in production this shall be changed to the peer id by default or
customizable"; docs/06 §6.2).

The ONE place the identity is written. Every fetch that declares one — an
HTTP User-Agent (Wikimedia's User-Agent policy, the Met's Imperva, GitHub's
API, EUR-Lex's Cellar, a BitTorrent tracker's announce) or a request
parameter (NCBI E-utilities' `tool`) — takes it from here; a fetch that
declares nothing (httpx's own default) is left as it is
(tests/test_fetch_identity.py guards that no other module writes one).

The User-Agent keeps the form the policies ask for (RFC 9110 §10.1.5;
meta.wikimedia.org/wiki/Policy:User-Agent_policy): the name, a contact URL
in the comment, then the library — "a descriptive product string with a
contact URL and the library under it", which Wikimedia's dumps host and the
Met's protection answered 403 without (2026-10, 2026-11-30). No personal
details, ever: no person's name or address goes to an origin.

PRODUCTION (not built: there is no production network yet, CLAUDE.md RULE
1): the name becomes the node's peer id by default, or a value the operator
sets — `NAME` is then resolved where it is read here, and no caller changes.
"""
from __future__ import annotations

#: the name the node declares (operator, 2026-12-08)
NAME = "Project Louise"
#: where an origin's operator can read who is asking (the policies' contact)
CONTACT = "https://github.com/sourstar/project-louise"


def user_agent(library: str = "") -> str:
    """The HTTP User-Agent: the name, the contact, then `library` (the
    client underneath: "httpx/0.28.1", "libtorrent", "git plugin")."""
    return f"{NAME} (+{CONTACT})" + (f" {library}" if library else "")


def tool() -> str:
    """The name where a parameter takes no spaces (NCBI E-utilities' `tool`:
    "a string with no internal spaces")."""
    return NAME.replace(" ", "_")
