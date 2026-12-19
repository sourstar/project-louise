"""A pooled connection the server closes while it sits idle (2026-12-12: the
Louvre's calibration deferred 25 min in, "VeGa is unreachable:
RemoteProtocolError").

Two halves, each the standard one: the receipts read, an idempotent GET, is
asked once more on a stale connection (RFC 9110 §9.2.2), and every server the
shared client talks to keeps an idle connection longer than the client does,
so the client closes first (RFC 9112 §9.6)."""
from __future__ import annotations

import socket
import threading

import httpx
import pytest

from app.engines import httpc
from app.vega import client


def _answer(ids):
    class Answer:
        status_code = 200

        def json(self):
            return {"receipts": [{"id": i} for i in ids]}
    return Answer()


def _get(*failures):
    calls = []

    def get(url, *, params, timeout):
        calls.append(url)
        if len(calls) <= len(failures):
            raise failures[len(calls) - 1]
        return _answer(params["ids"].split(","))
    return get, calls


@pytest.mark.parametrize("stale", [httpx.RemoteProtocolError("Server disconnected without "
                                                             "sending a response."),
                                   httpx.ReadError("[Errno 104] Connection reset by peer"),
                                   httpx.WriteError("[Errno 32] Broken pipe")])
def test_a_receipts_read_on_a_stale_connection_is_asked_once_more(stale):
    get, calls = _get(stale)
    assert set(client.fetch_receipts("http://vega", ["a" * 32], get=get)) == {"a" * 32}
    assert len(calls) == 2


def test_twice_stale_is_a_deferral_after_two_asks():
    gone = httpx.RemoteProtocolError("Server disconnected")
    get, calls = _get(gone, gone)
    with pytest.raises(client.Deferral, match="RemoteProtocolError"):
        client.fetch_receipts("http://vega", ["a" * 32], get=get)
    assert len(calls) == 2


@pytest.mark.parametrize("away", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_vega_away_or_slow_is_not_asked_again(away):
    """A refused connect or a timeout is VeGa away or busy, not a connection
    the pool kept too long: deferred at once, as before."""
    get, calls = _get(away)
    with pytest.raises(client.Deferral):
        client.fetch_receipts("http://vega", ["a" * 32], get=get)
    assert len(calls) == 1


class _ClosesOnTheSecondRequest:
    """A server that answers its first connection's first request with
    keep-alive, then reads that connection's next request and closes it
    without an answer — the moment a server's idle timeout fires as the
    client sends. Every later connection is answered."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._conn, args=(conn, self.connections),
                             daemon=True).start()

    def _conn(self, conn, n):
        body = b'{"receipts": [{"id": "' + b"a" * 32 + b'"}]}'
        answer = (b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                  b"content-length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        with conn:
            served = 0
            while True:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    data += chunk
                if n == 1 and served == 1:
                    return                       # closed as the request arrived
                conn.sendall(answer)
                served += 1

    def close(self):
        self.sock.close()


def test_a_real_stale_pooled_connection_is_asked_again_on_a_fresh_one():
    server = _ClosesOnTheSecondRequest()
    pooled = httpx.Client(limits=httpc.LIMITS)
    try:
        url = f"http://127.0.0.1:{server.port}"
        assert client.fetch_receipts(url, ["a" * 32], get=pooled.get)   # opens connection 1
        assert client.fetch_receipts(url, ["a" * 32], get=pooled.get)   # 1 dies, 2 answers
        assert server.connections == 2
    finally:
        pooled.close()
        server.close()


def test_the_client_closes_an_idle_connection_before_every_server_does():
    from app.vega import __main__ as vega_main
    localai_idle_s = 120            # LocalAI core/http/app.go: e.Server.IdleTimeout
    assert httpc.LIMITS.keepalive_expiry == httpc.KEEPALIVE_S
    assert httpc.KEEPALIVE_S < localai_idle_s
    assert httpc.KEEPALIVE_S < vega_main.KEEPALIVE_S


def test_the_receipts_service_serves_with_its_keepalive(monkeypatch, tmp_path):
    from app.vega import __main__ as vega_main
    seen = {}
    monkeypatch.setattr(vega_main.uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(vega_main, "Intake", lambda *a, **kw: None)
    monkeypatch.setattr(vega_main, "create_app", lambda *a, **kw: object())
    monkeypatch.setenv("VEGA_SOCKET", str(tmp_path / "intake.sock"))
    monkeypatch.setenv("VEGA_STATE_DIR", str(tmp_path))
    assert vega_main.main() == 0
    assert seen["timeout_keep_alive"] == vega_main.KEEPALIVE_S
