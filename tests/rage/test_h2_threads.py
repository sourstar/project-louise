"""One HTTP/2 connection, several threads (München, 2026-12-17: "deque
mutated during iteration" in hpack, the Met's images host)."""
from __future__ import annotations

import threading

import h2.config
import h2.connection
import h2.events
import h2.settings
import httpcore
from httpcore._sync import http2

from app.rage import h2_threads, origin_client  # noqa: F401 — installs


def _pair():
    client = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=True))
    client.initiate_connection()
    server = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=False))
    server.local_settings = h2.settings.Settings(
        client=False, initial_values={h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: 10_000})
    server.initiate_connection()
    server.receive_data(client.data_to_send())
    return h2_threads.LockedH2(client), server


def test_many_threads_open_distinct_streams_whose_headers_decode_as_sent():
    locked, server = _pair()
    sent: dict[int, str] = {}
    wire: list[bytes] = []
    out = threading.Lock()
    errors: list[BaseException] = []

    def worker(t: int) -> None:
        try:
            for i in range(150):
                sid = locked.get_next_available_stream_id()
                path = f"/t{t}/i{i}/" + "x" * (i % 7)
                locked.send_headers(sid, [(":method", "GET"), (":authority", "images.example"),
                                          (":scheme", "https"), (":path", path),
                                          ("x-n", f"{t}-{i}")], end_stream=True)
                with out:
                    sent[sid] = path
                    wire.append(locked.data_to_send())
        except BaseException as e:                       # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(sent) == 8 * 150
    got = {}
    for e in server.receive_data(b"".join(wire)):
        if isinstance(e, h2.events.RequestReceived):
            got[e.stream_id] = dict(e.headers)[b":path"].decode()
    assert got == sent                                   # every header block decoded as it was sent


def test_a_held_stream_id_blocks_the_next_until_it_is_opened():
    locked, _ = _pair()
    first = locked.get_next_available_stream_id()
    seen = []
    t = threading.Thread(target=lambda: seen.append(locked.get_next_available_stream_id()))
    t.start()
    t.join(0.2)
    assert t.is_alive() and not seen                     # waiting: the id is not handed twice
    locked.send_headers(first, [(":method", "GET"), (":authority", "a"), (":scheme", "https"),
                                (":path", "/")], end_stream=True)
    t.join(2)
    assert seen == [first + 2]
    locked.release_opening()                             # another thread's hold: a no-op here


def test_an_exception_before_the_headers_releases_the_held_id():
    conn = http2.HTTP2Connection(origin=httpcore.Origin(b"https", b"a", 443), stream=None)
    assert isinstance(conn._h2_state, h2_threads.LockedH2)
    conn._h2_state.get_next_available_stream_id()

    try:                                                 # no Host header: httpcore fails building them
        conn._send_request_headers(request=httpcore.Request("GET", "https://a/"), stream_id=1)
    except IndexError:
        pass
    assert not conn._h2_state._opening.locked()


def test_install_is_idempotent():
    assert h2_threads.install() and h2_threads.install()
