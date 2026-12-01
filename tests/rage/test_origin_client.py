"""RAGE'S ORIGIN CLIENT (app/rage/origin_client.py; München, 2026-12-01, the
operator's "A", then "Do it, as part of RAGE API"):
the Met's API refused after ~600-900 objects a round at 1.03 req/s; every
file opened a client of its own. One client per scheme and host, its
connections reused and its cookies kept; a refusal logged with the cookie
names it sets and whether it reads as a protection's challenge."""
from __future__ import annotations

import httpx
import pytest

from app.acquire import transport_https as th
from app.rage import origin_client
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
    monkeypatch.setattr(origin_client, "_clients", {URL: client})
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


def test_a_new_client_speaks_http2_where_offered_and_is_the_transports(monkeypatch):
    monkeypatch.setattr(origin_client, "_clients", {})
    c = origin_client.client_for("https://new.example/a")
    assert c._transport._pool._http2 is True, "h2 installed: HTTP/2 offered (ALPN)"
    assert c.headers["user-agent"] == origin_client.USER_AGENT == th._USER_AGENT
    assert th._client_for("https://new.example/b") is c


def test_the_mets_listing_shares_the_objects_client(monkeypatch):
    from app.acquire import met
    monkeypatch.setattr(origin_client, "_clients", {})
    with met.MetListing()._client_factory() as client:
        assert client is origin_client.client_for(met.API_URL)
    assert not client.is_closed, "the listing never closes the origin's client"


def test_a_bulk_transfer_rides_http1_on_a_twin_that_shares_the_cookie_jar(monkeypatch):
    """HTTP/2 puts every request to a host on one connection, framed by the
    pure-Python h2: the engine's Range segments would fold into one. A
    bulk transfer keeps HTTP/1.1; the origin's cookies stay one jar."""
    monkeypatch.setattr(origin_client, "_clients", {})
    monkeypatch.setattr(origin_client, "_jars", {})
    small = origin_client.client_for("https://dumps.example/listing")
    bulk = origin_client.client_for("https://dumps.example/big.zip", bulk=True)
    assert small is not bulk and bulk is origin_client.client_for("https://DUMPS.example/x", bulk=True)
    assert small._transport._pool._http2 is True and bulk._transport._pool._http2 is False
    small.cookies.set("incap_ses_1", "a", domain="dumps.example")
    assert bulk.cookies.get("incap_ses_1", domain="dumps.example") == "a", "one jar for the origin"


@pytest.mark.parametrize("size, resume, bulk", [(None, 0, False), (1024, 0, False),
                                                (origin_client.BULK_BYTES, 0, True), (None, 5, True)])
def test_fetch_one_takes_the_bulk_client_for_a_large_or_resumed_file(monkeypatch, tmp_path, size, resume, bulk):
    asked = []

    def handler(request):
        return httpx.Response(200, content=b"x")
    mock = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(th, "_client_for", lambda url, bulk=False: asked.append(bulk) or mock)
    ep = Endpoint(transport=Transport.HTTPS, url=URL)
    if resume:
        (tmp_path / "f.part").write_bytes(b"12345")
    th.HttpsTransport().fetch_one(ep, RemoteFile(rel_path="f", remote="f", size=size), tmp_path / "f", resume)
    assert asked == [bulk]


def test_the_range_segments_take_the_bulk_client():
    import inspect
    for fn in (th._stream_range, th._fetch_range):
        assert "_client_for(url, bulk=True)" in inspect.getsource(fn), fn.__name__
