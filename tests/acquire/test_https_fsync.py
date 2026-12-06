"""ONE FSYNC PER 8 MiB, NOT PER CHUNK (app/acquire/transport_https.py
FSYNC_EVERY_BYTES, 2026-12-04, the Met at ~1.25 MB/s on 30 slots): a file
under the bound is fsynced once, before its rename; a larger one every bound
and once at the end; a stream that ends early, by a fault or a stop, leaves a
`.part` fsynced at exactly its bytes, so the next pass resumes it by Range
(invariant 2), and the fault raised is the one that ended the stream."""
from __future__ import annotations

import os

import pytest

from app.acquire import budget, transport_https
from app.acquire.spec import (
    Endpoint,
    RemoteFile,
    TransferAborted,
    Transport,
    TransportError,
)

CHUNK = transport_https._CHUNK_SIZE


@pytest.fixture
def fsyncs(monkeypatch):
    calls: list[int] = []
    real = os.fsync

    def counting(fd: int) -> None:
        calls.append(os.fstat(fd).st_size)
        real(fd)

    monkeypatch.setattr(transport_https.os, "fsync", counting)
    return calls


def _fetch(mock_server, tmp_path, name: str, content: bytes) -> tuple[int, os.PathLike]:
    (mock_server.root / name).write_bytes(content)
    ep = Endpoint(transport=Transport.HTTPS, url=mock_server.base_url)
    dest = tmp_path / "corpus" / name
    return transport_https.HttpsTransport().fetch_one(ep, RemoteFile(rel_path=name), dest, 0), dest


def test_a_file_under_the_bound_is_fsynced_once_before_its_rename(tmp_path, mock_server, fsyncs):
    content = os.urandom(5 * CHUNK + 123)          # six chunks: six fsyncs before
    size, dest = _fetch(mock_server, tmp_path, "small.jpg", content)
    assert size == len(content) and dest.read_bytes() == content
    assert fsyncs == [len(content)], "once, the whole file, before the rename"


def test_a_larger_file_is_fsynced_every_bound_and_at_its_end(tmp_path, mock_server, fsyncs, monkeypatch):
    monkeypatch.setattr(transport_https, "FSYNC_EVERY_BYTES", 4 * CHUNK)
    content = os.urandom(10 * CHUNK + 7)
    size, dest = _fetch(mock_server, tmp_path, "large.tif", content)
    assert size == len(content) and dest.read_bytes() == content
    assert fsyncs == [4 * CHUNK, 8 * CHUNK, len(content)]


def test_a_file_ending_on_the_bound_is_not_fsynced_twice(tmp_path, mock_server, fsyncs, monkeypatch):
    monkeypatch.setattr(transport_https, "FSYNC_EVERY_BYTES", 4 * CHUNK)
    content = os.urandom(8 * CHUNK)
    _fetch(mock_server, tmp_path, "even.tif", content)
    assert fsyncs == [4 * CHUNK, 8 * CHUNK]


def test_a_dropped_stream_leaves_its_part_fsynced_at_its_bytes(tmp_path, mock_server, fsyncs):
    content = os.urandom(6 * CHUNK)
    mock_server.stall_after_bytes("cut.jpg", 2 * CHUNK + 10)
    with pytest.raises(TransportError):
        _fetch(mock_server, tmp_path, "cut.jpg", content)
    part = tmp_path / "corpus" / "cut.jpg.part"
    held = part.stat().st_size                  # the whole chunks httpx handed over
    assert 0 < held <= 2 * CHUNK + 10
    assert fsyncs == [held], "durable at its size, for the Range resume"
    mock_server.unstall("cut.jpg")
    ep = Endpoint(transport=Transport.HTTPS, url=mock_server.base_url)
    dest = tmp_path / "corpus" / "cut.jpg"
    transport_https.HttpsTransport().fetch_one(ep, RemoteFile(rel_path="cut.jpg"), dest, held)
    assert dest.read_bytes() == content
    assert mock_server.last_range("cut.jpg") == f"bytes={held}-"


def test_a_stop_leaves_its_part_fsynced_and_raises_the_stop(tmp_path, mock_server, fsyncs, monkeypatch):
    charged: list[int] = []

    def stop_at_the_third(n: int) -> None:
        charged.append(n)
        if len(charged) == 3:
            raise TransferAborted("stop")

    monkeypatch.setattr(budget, "acquire_bytes", stop_at_the_third)
    with pytest.raises(TransferAborted):
        _fetch(mock_server, tmp_path, "stopped.jpg", os.urandom(6 * CHUNK))
    part = tmp_path / "corpus" / "stopped.jpg.part"
    assert part.stat().st_size == 3 * CHUNK and fsyncs == [3 * CHUNK]


def test_an_fsync_fault_on_the_way_out_never_hides_the_streams_fault(tmp_path, mock_server, monkeypatch):
    def broken(fd: int) -> None:
        raise OSError(5, "EIO")

    monkeypatch.setattr(transport_https.os, "fsync", broken)
    mock_server.stall_after_bytes("eio.jpg", CHUNK + 1)
    with pytest.raises(TransportError):
        _fetch(mock_server, tmp_path, "eio.jpg", os.urandom(4 * CHUNK))


def test_an_fsync_fault_on_a_whole_file_fails_it_before_its_rename(tmp_path, mock_server, monkeypatch):
    def broken(fd: int) -> None:
        raise OSError(5, "EIO")

    monkeypatch.setattr(transport_https.os, "fsync", broken)
    with pytest.raises(OSError):
        _fetch(mock_server, tmp_path, "whole.jpg", os.urandom(2 * CHUNK))
    assert not (tmp_path / "corpus" / "whole.jpg").exists(), "never landed undurable"
