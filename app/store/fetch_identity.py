"""WHO THE NODE SAYS IT IS to an origin that asks a client to declare itself
(operator, 2026-12-08: "the fetch workers shall identify themselves as
'Project Louise' in case the fetching requires them to declare a user
identity; in production this shall be changed to the peer id by default or
customizable"; the same day: "Implement the default peer id identity and the
customized identity and set my customized identity to 'Project Louise'; add
it to the network tab"; docs/06 §6.2).

THE NAME (`name()`), resolved at every request, so a change is in force at
the next one with no restart:
  1. the operator's own, platform.toml `[node] fetch_identity` (desired
     state, invariant 10) — written by `louise node identity set` and the
     Network tab (`write`);
  2. else the node's PEER ID, its public key as 09 §9.2 spells it
     (`ed25519:` and 64 hex; 04 §4.2 "Identity is the key"; `identity.own()`);
  3. else, on a node with no key (it cannot sign or share, 07 §7.8),
     "Project Louise".

Every fetch that declares an identity — an HTTP User-Agent (Wikimedia's
User-Agent policy, the Met's Imperva, GitHub's API, EUR-Lex's Cellar, a
BitTorrent tracker's announce) or a request parameter (NCBI E-utilities'
`tool`) — takes it from here; a fetch that declares nothing (httpx's own
default) is left as it is (tests/test_fetch_identity.py guards that no other
module writes one).

The User-Agent keeps the form the policies ask for (RFC 9110 §10.1.5;
meta.wikimedia.org/wiki/Policy:User-Agent_policy): the name, a contact URL
in the comment, then the library — "a descriptive product string with a
contact URL and the library under it", which Wikimedia's dumps host and the
Met's protection answered 403 without (2026-10, 2026-11-30). No personal
details unless the operator writes them: the name is theirs to choose.
"""
from __future__ import annotations

import functools
import re

#: the name on a node with no key, and the operator's own on the reference
#: node (operator, 2026-12-08)
PROJECT = "Project Louise"
#: where an origin's operator can read who is asking (the policies' contact)
CONTACT = "https://github.com/sourstar/project-louise"
#: `[node] fetch_identity`: one line of printable ASCII (an HTTP header's
#: value travels as ISO-8859-1; ASCII is what every origin reads alike)
MAX_CHARS = 100
_VALID = re.compile(r"[\x20-\x7e]{1,%d}" % MAX_CHARS)

CUSTOM, PEER, NO_KEY = "the operator's", "the peer id", "no key: the project's name"


def valid(text: object) -> bool:
    return isinstance(text, str) and bool(_VALID.fullmatch(text)) and text == text.strip()


@functools.cache
def peer_id() -> str | None:
    """This node's public key (`identity.own()`), once per process: the key
    does not change while it runs. None where the node has no key or it
    cannot be read — the fetch is never refused for its name."""
    from app.store import identity
    try:
        return identity.own()
    except Exception:   # noqa: BLE001 — no key, an unreadable key: the fallback name
        return None


def resolved() -> tuple[str, str]:
    """(the name, where it comes from: CUSTOM, PEER or NO_KEY)."""
    from app.store import platform_config
    # `seen()`: re-read only when the file changed (a stat per request, not a
    # parse: this runs on every fetch); a file that does not load keeps the
    # last name that did, and the System page says why
    own = platform_config.seen().fetch_identity
    if own:
        return own, CUSTOM
    peer = peer_id()
    return (peer, PEER) if peer else (PROJECT, NO_KEY)


def name() -> str:
    return resolved()[0]


def user_agent(library: str = "") -> str:
    """The HTTP User-Agent: the name, the contact, then `library` (the
    client underneath: "httpx/0.28.1", "libtorrent", "git plugin")."""
    return f"{name()} (+{CONTACT})" + (f" {library}" if library else "")


def tool() -> str:
    """The name where a parameter takes no spaces (NCBI E-utilities' `tool`:
    "a string with no internal spaces")."""
    return name().replace(" ", "_")


def write(value: str | None) -> dict:
    """Set `[node] fetch_identity` to `value`, or remove it (None: the peer
    id again), in platform.toml — read back as the node reads it before it
    replaces the file (`platform_config.set_keys`). Raises ValueError for a
    name that is not one line of printable ASCII, 1-100 characters."""
    from app.store import platform_config
    if value is not None:
        value = value.strip()
        if not valid(value):
            raise ValueError(f"the identity is one line of printable ASCII, 1-{MAX_CHARS} characters "
                             f"(it travels in an HTTP header), got {value!r}")
    path = platform_config.platform_path()
    changed = platform_config.set_keys(path, "node", {"fetch_identity": value})
    shown, source = resolved()
    return {"identity": shown, "from": source, "user_agent": user_agent(), "changed": bool(changed),
            "file": str(path)}
