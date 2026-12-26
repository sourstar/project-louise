"""The debug log (docs/notes/client-interfaces.md §5; 07 §7.4;
app/ask/debug_log.py): whose requests are recorded, what a line says, what is
never written, how the browser's times join the node's."""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app.ask import debug_log, users
from app.store import config
from app.surfaces import web
from app.surfaces.api import app
from tests.test_public_api import _hit, _searches
from tests.test_web_pages import _patch_hash, _patch_health_pings

NAMED = {"X-Louise-Client": "web"}


@pytest.fixture
def ada(isolated_config, monkeypatch):
    """A reader with the flag, and recording."""
    _patch_hash(monkeypatch)
    _patch_health_pings(monkeypatch)
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit-admin")
    _, token = users.add("ada")
    users.set_profile("ada", debug=True)
    debug_log.switch(web.debug_home(), "ada", True)
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {token}"
        c.token = token
        yield c


def _requests(name: str = "ada") -> list[dict]:
    return [e for e in debug_log.entries(web.debug_home(), name) if e["kind"] == "request"]


# ---- whose ---------------------------------------------------------------------------

def test_the_flag_is_an_admin_s_and_the_switch_the_reader_s(ada):
    admin = {"X-Admin-Token": "sekrit-admin", "Authorization": ""}
    _, bob = users.add("bob")
    as_bob = {"Authorization": f"Bearer {bob}"}
    assert ada.get("/api/me").json()["debug"] is True
    assert ada.get("/api/me", headers=as_bob).json()["debug"] is False
    for method, path in (("GET", "/debug"), ("GET", "/api/ask/debug"), ("GET", "/api/ask/debug/log"),
                         ("GET", "/api/ask/debug/download"), ("DELETE", "/api/ask/debug")):
        assert ada.request(method, path, headers=as_bob).status_code == 403, path
    assert ada.patch("/api/users/bob", headers=as_bob, json={"debug": True}).status_code == 401, "never the user"
    assert not debug_log.recording(web.debug_home(), "bob")
    assert ada.patch("/api/users/bob", headers=admin, json={"debug": True}).json()["debug"] is True
    assert users.resolve(bob) is not None and not debug_log.recording(web.debug_home(), "bob"), "the flag alone records nothing"
    assert ada.post("/api/ask/debug", headers=as_bob, json={"recording": True}).json()["recording"] is True
    # the flag taken off: no recording, no tab
    ada.patch("/api/users/bob", headers=admin, json={"debug": False})
    assert not debug_log.recording(web.debug_home(), "bob")
    assert ada.get("/api/ask/debug", headers=as_bob).status_code == 403


def test_a_reader_sees_their_own_log_alone_and_nobody_else_is_recorded(ada):
    _, bob = users.add("bob")
    as_bob = {"Authorization": f"Bearer {bob}"}
    ada.get("/api/me")
    ada.get("/api/me?who=bob", headers=as_bob)
    ada.get("/api/me?who=master", headers={"X-Admin-Token": "sekrit-admin", "Authorization": ""})
    assert [e["path"] for e in _requests()] == ["/api/me"]
    assert not (debug_log._dir(web.debug_home(), "bob")).exists()


def test_the_tab_and_the_script_are_shown_to_who_may_have_them(ada):
    page = ada.get("/ask").text
    assert 'href="/debug"' in page and "/static/debug.js" in page
    assert ada.get("/debug").status_code == 200
    ada.post("/api/ask/debug", json={"recording": False})
    page = ada.get("/ask").text
    assert 'href="/debug"' in page and "/static/debug.js" not in page
    users.set_profile("ada", debug=False)
    assert 'href="/debug"' not in ada.get("/ask").text


def test_off_records_nothing(ada):
    ada.post("/api/ask/debug", json={"recording": False})
    ada.get("/api/me")
    assert _requests() == []


# ---- a line --------------------------------------------------------------------------------

def test_a_line_says_the_request_and_its_answer(ada, monkeypatch):
    _searches(monkeypatch, [_hit(1)])
    r = ada.post("/api/ask/search", json={"query": "whales"}, headers=NAMED)
    assert r.status_code == 200, r.text
    e, = _requests()
    assert (e["method"], e["path"], e["status"], e["client"]) == ("POST", "/api/ask/search", 200, "web")
    assert json.loads(e["body"]) == {"query": "whales"} and e["sent"] == len(r.request.content)
    assert e["size"] == len(r.content) and 0 <= e["first_ms"] <= e["ms"] and abs(e["at"] - time.time()) < 60
    assert e["stages"]["total"] == 1.0, "the search's own times"
    assert f'desc="{e["rid"]}"' in r.headers["server-timing"]
    assert "text 1" not in b"".join(debug_log.lines(web.debug_home(), "ada")).decode(), "an answer's content is not kept"


def test_a_refusal_keeps_its_reason(ada):
    ada.post("/api/ask/search", json={"query": "x", "history": True})
    e, = _requests()
    assert e["status"] == 422 and "versions" in e["error"]


@pytest.mark.parametrize("base", ["/ask", "/api/ask"])
def test_a_stream_says_when_each_event_went(ada, monkeypatch, base):
    _searches(monkeypatch, [_hit(1)])
    search = {"query": "whales"}
    r = ada.post(f"{base}/relay", json={"kind": "search", "search": search}, headers=NAMED)
    assert r.status_code == 200, r.text
    ada.get(f"{base}/relay/{r.json()['id']}/events")
    e = next(e for e in _requests() if e["path"].endswith("/events"))
    assert e["type"] == "text/event-stream" and {"status", "result", "end"} <= set(e["events"])
    assert e["events"]["status"]["first_ms"] <= e["events"]["result"]["first_ms"] <= e["ms"]
    assert e["stages"]["total"] == 1.0


def test_the_log_s_own_requests_and_the_page_s_files_are_not_in_it(ada):
    ada.get("/static/admin.css")
    ada.get("/api/ask/debug/log")
    ada.get("/debug")
    assert _requests() == []


# ---- what is never written (invariant 8) ----------------------------------------------------

def test_no_token_is_ever_in_the_log(ada):
    ada.cookies.set("louise_token", ada.token)
    ada.get("/api/me", params={"token": "lu_another-token", "q": "kept"})
    ada.post("/api/login", json={"token": "sekrit-login"})
    ada.post("/api/ask/lookup", json={"id": f"wd:Q1 {ada.token}", "api_key": "sekrit-key", "nested":
                                      {"password": 'a"sekrit-quoted'}})
    ada.get(f"/api/nowhere/{ada.token}")
    ada.get("/api/ask/connect")
    raw = b"".join(debug_log.lines(web.debug_home(), "ada")).decode()
    assert len(_requests()) == 5 and "kept" in raw
    for secret in (ada.token, "lu_another", "sekrit"):
        assert secret not in raw, secret
    assert "Bearer lu_" not in raw and "louise_token=" not in raw, "no cookie, no header"


def test_a_token_cut_by_the_limit_is_not_left_in_part():
    text = debug_log.scrub('{"token": "lu_half-of-a-tok')
    assert "lu_half" not in text
    assert debug_log.scrub('{"max": 3, "secret": 42, "q": "x"}') == '{"max": 3, "secret": "[not logged]", "q": "x"}'


def test_a_voice_is_its_size_alone(ada):
    ada.post("/api/ask/voiceprint", files={"audio": ("a.wav", b"RIFFvoice" * 50, "audio/wav")}, headers=NAMED)
    e, = _requests()
    assert "body" not in e and e["sent"] > 400 and e["sent_type"] == "multipart/form-data"
    assert b"RIFFvoice" not in b"".join(debug_log.lines(web.debug_home(), "ada"))


# ---- the browser's times ----------------------------------------------------------------------

def _times(c, entries, now=None):
    return c.post("/api/ask/debug/timings", headers=NAMED,
                  json={"now": (now or time.time()) * 1000, "entries": entries})


def test_the_browser_s_times_join_the_request_by_its_id(ada):
    ada.get("/api/me")
    ada.get("/api/me")
    first = _requests()[-1]
    r = _times(ada, [{"path": "/api/me", "at": first["at"] * 1000, "rid": first["rid"], "first_ms": 5, "ms": 9.04,
                      "send_ms": 1, "size": 300}])
    assert r.json() == {"kept": 1}
    joined = [e for e in _requests() if "browser" in e]
    assert [e["rid"] for e in joined] == [first["rid"]]
    assert {k: joined[0]["browser"][k] for k in ("send_ms", "first_ms", "ms", "size")} == \
        {"send_ms": 1, "first_ms": 5, "ms": 9.0, "size": 300}


def test_over_plain_http_they_join_by_address_and_time_whatever_the_page_s_clock(ada):
    ada.get("/api/me")
    at = _requests()[0]["at"]
    wrong = -7200                             # the phone's clock, two hours behind
    _times(ada, [{"path": "/api/me", "at": (at + wrong) * 1000, "ms": 9},
                 {"path": "/api/me", "at": (at + wrong - 60) * 1000, "ms": 8},
                 {"name": "results", "at": (at + wrong) * 1000, "ms": 31}], now=time.time() + wrong)
    got = debug_log.entries(web.debug_home(), "ada")
    assert next(e for e in got if e["kind"] == "request")["browser"]["ms"] == 9
    assert sorted((e.get("path") or e.get("name"), e["ms"]) for e in got if e["kind"] == "browser") == \
        [("/api/me", 8), ("results", 31)], "a minute apart is another request"


def test_a_batch_that_does_not_read_records_what_does(ada):
    r = _times(ada, [{"at": "x"}, {"at": 1}, {"path": "/a?token=sekrit", "at": 1000, "ms": -4, "size": True},
                     {"path": "/static/x.js", "at": 1000}])
    assert r.json() == {"kept": 1}
    e, = debug_log.entries(web.debug_home(), "ada")
    assert "sekrit" not in e["path"] and "ms" not in e and "size" not in e
    assert _times(ada, [{}] * 501).status_code == 422
    ada.post("/api/ask/debug", json={"recording": False})
    assert _times(ada, [{"path": "/a", "at": 1000}]).json() == {"kept": 0}


# ---- kept, given, deleted ------------------------------------------------------------------------

def test_it_is_capped_the_oldest_going_first(ada, monkeypatch):
    monkeypatch.setattr(debug_log, "CAP_BYTES", 8_000)
    for i in range(120):
        ada.get(f"/api/me?n={i}")
    st = ada.get("/api/ask/debug").json()
    assert st["bytes"] <= 8_000 and st["recording"] is True
    kept = [int(e["path"].split("=")[1]) for e in _requests()]
    assert kept[0] == 119 and kept == list(range(119, 119 - len(kept), -1)) and len(kept) < 120


def test_download_and_delete(ada):
    ada.get("/api/me")
    r = ada.get("/api/ask/debug/download")
    assert "attachment" in r.headers["content-disposition"]
    assert [json.loads(x)["path"] for x in r.text.splitlines()] == ["/api/me"]
    d = debug_log._dir(web.debug_home(), "ada")
    assert (d.stat().st_mode & 0o777, (d / "log.jsonl").stat().st_mode & 0o777) == (0o700, 0o600)
    assert ada.delete("/api/ask/debug").json()["bytes"] == 0
    assert _requests() == [] and debug_log.recording(web.debug_home(), "ada"), "recording stays as it was"
    ada.get("/api/me")
    users.remove("ada")
    assert not d.exists(), "gone with the account"


def test_a_log_that_cannot_be_written_never_reaches_the_reader(ada, monkeypatch, capsys):
    def full(*a, **k):
        raise OSError("no space left on device")
    monkeypatch.setattr(debug_log, "_write", full)
    assert ada.get("/api/me").status_code == 200
    debug_log.flush()
    assert "no space left" in capsys.readouterr().err
    monkeypatch.undo()


def test_nobody_recording_costs_no_reading_of_the_request(isolated_config, monkeypatch):
    monkeypatch.setattr(debug_log, "_put", lambda *a: pytest.fail("recorded"))
    with TestClient(app) as c:
        assert "server-timing" not in c.get("/healthz").headers
        assert "server-timing" not in c.get("/api/me").headers
