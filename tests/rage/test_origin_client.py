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
                          headers={"User-Agent": th._user_agent()})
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
    assert all(r.headers["user-agent"] == th._user_agent() for r in origin)


def test_a_refusal_is_logged_with_its_cookie_names_and_marker_never_its_body(origin, tmp_path, capsys):
    with pytest.raises(TransportError, match="403"):
        _fetch(tmp_path, "refuse")
    out = capsys.readouterr().out
    assert "[collectionapi.example refused] 403: sets cookie(s) incap_ses_2, visid_incap_1" in out
    assert "a protection's challenge" in out and "incident ID" not in out


def test_a_plain_refusal_says_no_marker():
    r = httpx.Response(403, request=httpx.Request("GET", "https://o.example/a"))
    assert th.say_refused("https://o.example/a", r, b"Forbidden").endswith("sets cookie(s) none; no challenge marker")


def test_a_new_client_speaks_http1_with_no_pool_bound_of_its_own_and_is_the_transports(monkeypatch):
    """The operator's "A" (2026-12-04): HTTP/1.1, a kept-alive connection per
    parallel fetch; the engine's endpoint slots are the only bound."""
    import sys
    monkeypatch.setattr(origin_client, "_clients", {})
    c = origin_client.client_for("https://new.example/a")
    pool = c._transport._pool
    assert pool._http1 is True and pool._http2 is False, "HTTP/1.1, never one multiplexed connection"
    assert pool._max_connections == pool._max_keepalive_connections == sys.maxsize, "no hidden cap"
    assert pool._keepalive_expiry == origin_client.KEEPALIVE_S
    assert c.headers["user-agent"] == origin_client.user_agent() == th._user_agent()
    assert th._client_for("https://new.example/b") is c


def test_the_mets_listing_shares_the_objects_client(monkeypatch):
    from app.acquire import met
    monkeypatch.setattr(origin_client, "_clients", {})
    with met.MetListing()._client_factory() as client:
        assert client is origin_client.client_for(met.API_URL)
    assert not client.is_closed, "the listing never closes the origin's client"


def test_a_bulk_transfer_takes_the_same_client_its_cookies_one_jar(monkeypatch):
    """Until 2026-12-04 a large or resumed transfer rode an HTTP/1.1 twin of an
    HTTP/2 client; every transfer is HTTP/1.1 now, on the origin's one client."""
    monkeypatch.setattr(origin_client, "_clients", {})
    small = origin_client.client_for("https://dumps.example/listing")
    assert origin_client.client_for("https://DUMPS.example/big.zip", bulk=True) is small


def test_the_mets_hosts_speak_http2_their_bulk_on_an_http1_twin_one_jar(monkeypatch):
    """The operator, 2026-12-05: "Restore the logic proven to work": the Met's
    API and images host on HTTP/2, as from 12-01 to 12-04 (2,400 of 2,400
    objects answered at 0.5 a second); a bulk transfer on an HTTP/1.1 twin
    sharing the origin's cookie jar. Every other origin stays HTTP/1.1."""
    from app.acquire import met
    monkeypatch.setattr(origin_client, "_clients", {})
    monkeypatch.setattr(origin_client, "_jars", {})
    assert origin_client.HTTP2_ORIGINS == {met.API_URL, f"https://{met.IMAGES_HOST}"}
    for origin in sorted(origin_client.HTTP2_ORIGINS):
        small = origin_client.client_for(origin + "/a")
        bulk = origin_client.client_for(origin.upper().replace("HTTPS", "https") + "/big.tif", bulk=True)
        assert small is not bulk and bulk is origin_client.client_for(origin + "/x", bulk=True)
        assert small is origin_client.client_for(origin + "/b") is th._client_for(origin + "/c")
        assert small._transport._pool._http2 is True, "h2 installed: HTTP/2 offered (ALPN)"
        assert bulk._transport._pool._http2 is False
        host = origin.split("://")[1]
        small.cookies.set("incap_ses_1", "a", domain=host)
        assert bulk.cookies.get("incap_ses_1", domain=host) == "a", "one jar for the origin"
    other = origin_client.client_for("https://dumps.example/listing")
    assert other._transport._pool._http2 is False
    assert origin_client.client_for("https://dumps.example/big.zip", bulk=True) is other


def _keepalive_server(n: int, refuse: bool = False):
    """A local HTTP/1.1 origin that answers only once `n` requests are in it
    at once (a barrier), and records each request's client port: one TCP
    connection, one port."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ports: list[int] = []
    barrier = threading.Barrier(n, timeout=10)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            ports.append(self.client_address[1])
            status = 403 if refuse else 200
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                status = 503
            body = b"x" * 1000
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, ports


@pytest.fixture
def no_proxy(monkeypatch):
    for k in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(origin_client, "_clients", {})


def test_each_parallel_fetch_has_its_own_connection_kept_alive_for_the_next(no_proxy, tmp_path):
    """The Met, 2026-12-04: its 30 "connections" were 30 streams of ONE HTTP/2
    connection, 1.25 MB/s. Here 32 fetches at once (more than httpx's default
    20 kept alive) are each answered only when all 32 are in the origin at
    once, so 32 connections are open together; a second round reuses all 32."""
    import concurrent.futures as cf
    n = 32
    srv, ports = _keepalive_server(n)
    try:
        ep = Endpoint(transport=Transport.HTTPS, url=f"http://127.0.0.1:{srv.server_address[1]}")
        t = th.HttpsTransport()

        def one(i: int) -> int:
            return t.fetch_one(ep, RemoteFile(rel_path=f"o{i}", remote=f"o{i}"), tmp_path / f"o{i}", 0)
        for rnd in range(2):
            with cf.ThreadPoolExecutor(n) as ex:
                assert list(ex.map(one, range(rnd * n, (rnd + 1) * n))) == [1000] * n
        assert len(ports) == 2 * n
        assert len(set(ports[:n])) == n, "one connection per parallel fetch"
        assert set(ports[n:]) == set(ports[:n]), "every connection kept alive and reused"
    finally:
        srv.shutdown()


def test_a_refusal_over_the_new_client_is_still_the_trials_refusal(no_proxy, tmp_path):
    """The trial's first refusal reverts it (fetch_settings, engine._end_trial):
    the engine reads the status from the transport's error, whatever the
    protocol carried it."""
    import types

    from app.acquire import engine
    srv, _ = _keepalive_server(1, refuse=True)
    try:
        ep = Endpoint(transport=Transport.HTTPS, url=f"http://127.0.0.1:{srv.server_address[1]}")
        with pytest.raises(TransportError) as e:
            th.HttpsTransport().fetch_one(ep, RemoteFile(rel_path="o", remote="o"), tmp_path / "o", 0)
        spec = types.SimpleNamespace(etiquette=types.SimpleNamespace(refusal_statuses=(403, 429)))
        assert engine.refusal_status(spec, e.value) == 403
    finally:
        srv.shutdown()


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


def test_the_conditional_get_lands_nothing_on_a_304_and_the_file_on_a_200(monkeypatch, tmp_path):
    """RFC 9110 §13.1.2 If-None-Match (the Met's CSV, 2026-12-04): the ETag is
    sent; a 304 leaves `dest` untouched and moves no byte; a 200 lands the file
    and answers the ETag the origin states."""
    sent = []

    def handler(request):
        sent.append(request.headers.get("if-none-match"))
        if request.headers.get("if-none-match") == '"e1"':
            return httpx.Response(304, headers={"ETag": '"e1"'})
        return httpx.Response(200, content=b"rows", headers={"ETag": '"e2"'})
    mock = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(th, "_client_for", lambda url, bulk=False: mock)
    ep = Endpoint(transport=Transport.HTTPS, url=URL)
    t = th.HttpsTransport()
    assert t.fetch_if_changed(ep, RemoteFile(rel_path="f", remote="f"), tmp_path / "f", '"e1"') == (None, '"e1"')
    assert not (tmp_path / "f").exists() and not (tmp_path / "f.part").exists()
    assert t.fetch_if_changed(ep, RemoteFile(rel_path="f", remote="f"), tmp_path / "f", '"e0"') == (4, '"e2"')
    assert (tmp_path / "f").read_bytes() == b"rows"
    assert t.fetch_one(ep, RemoteFile(rel_path="g", remote="g"), tmp_path / "g", 0) == 4
    assert sent == ['"e1"', '"e0"', None], "fetch_one sends no validator"
