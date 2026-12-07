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
