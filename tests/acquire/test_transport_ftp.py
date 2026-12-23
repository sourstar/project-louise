"""app/acquire/transport_ftp.py — tested with a mocked ftplib.FTP (stdlib
ftplib has no lightweight way to spin up a real FTP server without a new
test dependency; mocking validates the transport's own listing-parse and
resume-offset logic, which is what's actually under test here).
"""
import ftplib
from unittest.mock import MagicMock, patch

import pytest

from app.acquire.spec import Endpoint, RemoteFile, Transport, TransportError
from app.acquire.transport_ftp import FtpTransport

_ENDPOINT = Endpoint(transport=Transport.FTP, url="ftp.example.com/pub")


def test_list_files_via_mlsd():
    fake_ftp = MagicMock()
    fake_ftp.mlsd.return_value = iter([
        ("a.txt", {"type": "file", "size": "5", "modify": "20240115102345"}),
        ("sub", {"type": "dir"}),
        ("b.txt", {"type": "file", "size": "7"}),
    ])
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        files = {f.rel_path: f for f in FtpTransport().list_files(_ENDPOINT, None)}
    assert files["a.txt"].size == 5
    assert files["a.txt"].mtime is not None
    assert "sub" not in files
    assert files["b.txt"].size == 7
    fake_ftp.quit.assert_called_once()


def test_list_files_falls_back_to_nlst_when_mlsd_unsupported():
    fake_ftp = MagicMock()
    fake_ftp.mlsd.side_effect = ftplib.error_perm("500 MLSD not understood")
    fake_ftp.nlst.return_value = ["a.txt", "b.txt"]
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        files = list(FtpTransport().list_files(_ENDPOINT, None))
    assert {f.rel_path for f in files} == {"a.txt", "b.txt"}


def test_fetch_one_resumes_with_rest_offset(tmp_path):
    dest = tmp_path / "a.txt"
    part = tmp_path / "a.txt.part"
    part.write_bytes(b"0123")   # 4 bytes already on disk

    fake_ftp = MagicMock()

    def _retrbinary(cmd, callback, rest=None, **kw):
        assert cmd == "RETR a.txt"
        assert rest == 4
        callback(b"4567")
    fake_ftp.retrbinary.side_effect = _retrbinary

    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        remote = RemoteFile(rel_path="a.txt", size=8)
        size = FtpTransport().fetch_one(_ENDPOINT, remote, dest, resume_from=4)
    assert size == 8
    assert dest.read_bytes() == b"01234567"
    assert not part.exists()
    fake_ftp.quit.assert_called_once()


def test_fetch_one_fresh_download_no_resume(tmp_path):
    dest = tmp_path / "a.txt"
    fake_ftp = MagicMock()

    def _retrbinary(cmd, callback, rest=None, **kw):
        assert rest is None
        callback(b"hello")
    fake_ftp.retrbinary.side_effect = _retrbinary

    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        remote = RemoteFile(rel_path="a.txt", size=5)
        size = FtpTransport().fetch_one(_ENDPOINT, remote, dest, resume_from=0)
    assert size == 5
    assert dest.read_bytes() == b"hello"


def test_fetch_one_wraps_ftp_errors(tmp_path):
    fake_ftp = MagicMock()
    fake_ftp.retrbinary.side_effect = ftplib.error_temp("421 timeout")
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        with pytest.raises(TransportError):
            FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="a.txt"),
                                      tmp_path / "a.txt", resume_from=0)


def test_a_resume_the_server_sent_from_zero_is_pulled_whole(tmp_path):
    """2026-12-23, pubmed26n1775.xml.gz: 95,875,960 bytes landed against the
    71,342,320 listed — a whole stream appended to a 24,533,640-byte partial.
    A resume that does not give the listed size is pulled whole once."""
    dest = tmp_path / "a.txt"
    (tmp_path / "a.txt.part").write_bytes(b"0123")
    fake_ftp = MagicMock()
    asked = []

    def _retrbinary(cmd, callback, rest=None, **kw):
        asked.append(rest)
        callback(b"01234567")                   # REST taken, the file sent from 0
    fake_ftp.retrbinary.side_effect = _retrbinary
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        size = FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="a.txt", size=8), dest, resume_from=4)
    assert asked == [4, None] and size == 8 and dest.read_bytes() == b"01234567"


def test_a_whole_stream_of_another_size_is_never_landed(tmp_path):
    dest = tmp_path / "a.txt"
    fake_ftp = MagicMock()
    fake_ftp.retrbinary.side_effect = lambda cmd, callback, rest=None, **kw: callback(b"0123456789")
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp), \
            pytest.raises(TransportError, match="RETR gave 10 bytes, the listing states 8") as e:
        FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="a.txt", size=8), dest, resume_from=0)
    assert not dest.exists() and (tmp_path / "a.txt.part").read_bytes() == b""
    from app.acquire import engine
    assert engine.transient(str(e.value)), "the origin's episode: asked again in the pass, never the file's error"


def test_a_stream_is_fsynced_per_8_mib_not_per_block(tmp_path, monkeypatch):
    """2026-12-23: one fsync per 8 KiB block read NCBI's stream at ~0.5 MB/s
    (a RETR of 166 s against curl's 5 s), and NCBI's FTP front sent the slow
    reads longer than the file. Blocks of 64 KiB, one fsync per 8 MiB and one
    before the rename, as transport_https does."""
    import os as _os
    from app.acquire import transport_ftp
    synced = []
    real = _os.fsync
    monkeypatch.setattr(transport_ftp.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    asked = {}
    block = b"x" * transport_ftp.BLOCK_BYTES
    n = (2 * transport_ftp.FSYNC_EVERY_BYTES) // len(block) + 3

    def _retrbinary(cmd, callback, rest=None, blocksize=8192):
        asked["blocksize"] = blocksize
        for _ in range(n):
            callback(block)
    fake_ftp = MagicMock()
    fake_ftp.retrbinary.side_effect = _retrbinary
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        size = FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="a.txt", size=n * len(block)),
                                        tmp_path / "a.txt", resume_from=0)
    assert size == n * len(block) and asked["blocksize"] == transport_ftp.BLOCK_BYTES
    assert len(synced) == 3, "two at 8 MiB, one before the rename — never one a block"


def test_the_data_channel_is_read_without_waiting_on_the_budget(tmp_path, monkeypatch):
    """Operator, 2026-12-23, B: NCBI's FTP front sends a stream that is not
    the file when its reader stalls between blocks. The callback never waits
    on the budget: every block is landed while the budget is still held shut,
    and every byte is drawn before the file is landed."""
    import threading as _th
    from app.acquire import transport_ftp
    gate, drawn, read_all = _th.Event(), [], _th.Event()

    def _acquire(n):
        gate.wait(10)
        drawn.append(n)
    monkeypatch.setattr(transport_ftp.budget, "acquire_bytes", _acquire)
    block = b"y" * transport_ftp.BLOCK_BYTES

    def _retrbinary(cmd, callback, rest=None, blocksize=8192):
        for _ in range(40):
            callback(block)
        read_all.set()
        assert not drawn, "the stream was read whole before the budget drew a byte"
        gate.set()
    fake_ftp = MagicMock()
    fake_ftp.retrbinary.side_effect = _retrbinary
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        size = FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="b.bin", size=40 * len(block)),
                                        tmp_path / "b.bin", resume_from=0)
    assert read_all.is_set() and size == 40 * len(block) and sum(drawn) == size


def test_a_stop_in_the_budget_s_wait_ends_the_stream_and_lands_nothing(tmp_path, monkeypatch):
    from app.acquire import transport_ftp
    from app.acquire.spec import TransferAborted

    def _acquire(n):
        raise TransferAborted("stop")
    monkeypatch.setattr(transport_ftp.budget, "acquire_bytes", _acquire)
    block = b"z" * transport_ftp.BLOCK_BYTES
    sent = []

    def _retrbinary(cmd, callback, rest=None, blocksize=8192):
        import time as _t
        for _ in range(1000):
            callback(block)
            sent.append(1)
            _t.sleep(0.001)
    fake_ftp = MagicMock()
    fake_ftp.retrbinary.side_effect = _retrbinary
    with patch("app.acquire.transport_ftp._connect", return_value=fake_ftp):
        with pytest.raises(TransferAborted):
            FtpTransport().fetch_one(_ENDPOINT, RemoteFile(rel_path="c.bin", size=1000 * len(block)),
                                     tmp_path / "c.bin", resume_from=0)
    assert not (tmp_path / "c.bin").exists() and len(sent) < 1000
