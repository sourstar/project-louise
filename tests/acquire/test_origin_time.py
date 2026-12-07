"""THE ORIGIN'S TIME, KEPT ON OUR DISK (operator, 2026-12-07: "YOU KEEP ON OUR
DISK THE SAME REMOTE TIMESTAMP"): a landed file's mtime is the origin's
Last-Modified, else its listing's date — never the moment we wrote it."""
from __future__ import annotations

import email.utils

import httpx
import pytest

from app.acquire import transport_https as th
from app.acquire.spec import Endpoint, RemoteFile, Transport
from app.rage import origin_client

URL = "https://origin.example"
LM = 1_700_000_000


@pytest.fixture
def origin(monkeypatch):
    def handler(request):
        if request.url.path.endswith("/dated"):
            return httpx.Response(200, content=b"abc", headers={
                "last-modified": email.utils.formatdate(LM, usegmt=True)})
        return httpx.Response(200, content=b"abc")
    monkeypatch.setattr(origin_client, "_clients", {URL: httpx.Client(transport=httpx.MockTransport(handler))})


def _fetch(tmp_path, path, mtime=None):
    dest = tmp_path / path
    th.HttpsTransport().fetch_one(Endpoint(transport=Transport.HTTPS, url=URL),
                                  RemoteFile(rel_path=path, remote=path, mtime=mtime), dest, 0)
    return dest.stat().st_mtime


def test_the_origins_last_modified_is_the_files_mtime(origin, tmp_path):
    assert _fetch(tmp_path, "dated") == LM


def test_without_one_the_listings_date_and_without_either_the_write_time(origin, tmp_path):
    assert _fetch(tmp_path, "plain", mtime=LM - 60) == LM - 60
    import time
    assert abs(_fetch(tmp_path, "plain2") - time.time()) < 60


def test_an_unreadable_date_is_none():
    assert th.origin_time("not a date", RemoteFile(rel_path="x")) is None
    assert th.origin_time(None, RemoteFile(rel_path="x", mtime=0)) is None


# THE STAMP NEVER HIDES A CHANGE: a re-fetch whose bytes differ but whose size
# and origin second equal the held copy's would move nothing discovery's gate,
# a container's pack or the read stage keys on — the records built from the
# old bytes kept for ever. There the write time stands (Git's "racily clean"
# rule: where the stat data cannot tell, the content decides).

def _held(tmp_path, name: str, data: bytes, t: float):
    dest = tmp_path / name
    dest.write_bytes(data)
    import os
    os.utime(dest, (t, t))
    return dest


def test_new_bytes_under_the_held_size_and_origin_second_take_the_write_time(origin, tmp_path, capsys):
    _held(tmp_path, "dated", b"xyz", LM)                   # same size, same second, other bytes
    import time
    assert abs(_fetch(tmp_path, "dated") - time.time()) < 60
    assert (tmp_path / "dated").read_bytes() == b"abc"
    assert "the write time kept, so the change shows" in capsys.readouterr().out


def test_the_same_bytes_or_another_size_keep_the_origins_time(origin, tmp_path, capsys):
    _held(tmp_path, "dated", b"abc", LM)                   # the same bytes: nothing to show
    assert _fetch(tmp_path, "dated") == LM
    _held(tmp_path, "dated", b"abcd", LM)                  # another size: the size moves
    assert _fetch(tmp_path, "dated") == LM
    _held(tmp_path, "dated", b"xyz", LM - 1)               # another second: the time moves
    assert _fetch(tmp_path, "dated") == LM
    assert "write time kept" not in capsys.readouterr().out


def test_the_engines_promotion_of_a_staged_copy_keeps_the_same_rule(tmp_path, capsys):
    import time
    from app.acquire import engine
    staging, corpus = tmp_path / "staging", tmp_path / "corpus"
    staging.mkdir()
    corpus.mkdir()
    land = _held(staging, "f", b"abc", LM)                 # landed with the origin's time
    dest = _held(corpus, "f", b"xyz", LM)                  # held: same size and second
    engine._promote(land, dest)
    assert dest.read_bytes() == b"abc" and abs(dest.stat().st_mtime - time.time()) < 60
    assert "write time kept" in capsys.readouterr().out
    land = _held(staging, "f", b"abc", LM)
    _held(corpus, "f", b"abc", LM)                         # the same bytes: the origin's time
    engine._promote(land, dest)
    assert dest.stat().st_mtime == LM
    land = _held(staging, "g", b"abc", LM)                 # nothing held: the origin's time
    engine._promote(land, corpus / "g")
    assert (corpus / "g").stat().st_mtime == LM
    assert "write time kept" not in capsys.readouterr().out


def test_bytes_that_cannot_be_read_are_not_shown_the_same(tmp_path):
    from app.acquire import transport_https as th2
    a = _held(tmp_path, "a", b"abc", LM)
    assert th2._same_bytes(a, tmp_path / "missing") is False
    assert th2._same_bytes(a, a) is True
