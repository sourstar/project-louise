"""ONE STEADY CLIENT PER ORIGIN (München, 2026-12-01, the operator's "A"):
the Met's API refused after ~600-900 objects a round at 1.03 req/s; every
file opened a client of its own. One client per scheme and host, its
connections reused and its cookies kept; a refusal logged with the cookie
names it sets and whether it reads as a protection's challenge."""
from __future__ import annotations

import httpx
import pytest

from app.acquire import transport_https as th
from app.acquire.spec import Endpoint, RemoteFile, Transport, TransportError

URL = "https://collectionapi.example"


@pytest.fixture
def origin(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/refuse"):
            return httpx.Response(403, headers=[("set-cookie", "visid_incap_1=a; path=/"),
                                                ("set-cookie", "incap_ses_2=b; path=/"),
                                                ("x-cdn", "Imperva")],
                                  content=b"<html>Request unsuccessful. Incapsula incident ID</html>")
        return httpx.Response(200, headers=[("set-cookie", "incap_ses_9=kept; path=/")], content=b"{}")
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True,
                          headers={"User-Agent": th._USER_AGENT})
    monkeypatch.setattr(th, "_clients", {URL: client})
    return seen


def _fetch(tmp_path, path):
    ep = Endpoint(transport=Transport.HTTPS, url=URL)
    return th.HttpsTransport().fetch_one(ep, RemoteFile(rel_path=path, remote=path), tmp_path / path, 0)


def test_one_client_for_the_origin_its_cookies_sent_back(origin, tmp_path):
    _fetch(tmp_path, "objects/1")
    _fetch(tmp_path, "objects/2")
    assert th._client_for(f"{URL}/x") is th._client_for(f"{URL.upper()}/y"), "one per scheme and host"
    assert "cookie" not in origin[0].headers
    assert origin[1].headers["cookie"] == "incap_ses_9=kept", "what the origin set, sent back"
    assert all(r.headers["user-agent"] == th._USER_AGENT for r in origin)


def test_a_refusal_is_logged_with_its_cookie_names_and_marker_never_its_body(origin, tmp_path, capsys):
    with pytest.raises(TransportError, match="403"):
        _fetch(tmp_path, "refuse")
    out = capsys.readouterr().out
    assert "[collectionapi.example refused] 403: sets cookie(s) incap_ses_2, visid_incap_1" in out
    assert "a protection's challenge" in out and "incident ID" not in out


def test_a_plain_refusal_says_no_marker():
    r = httpx.Response(403, request=httpx.Request("GET", "https://o.example/a"))
    assert th.say_refused("https://o.example/a", r, b"Forbidden").endswith("sets cookie(s) none; no challenge marker")
