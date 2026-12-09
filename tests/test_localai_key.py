"""LocalAI's sign-in, the client's half (app/localai_key.py): the key held by
path goes as `Authorization: Bearer` to LocalAI's own origins only; no file,
no header; a 401 re-reads the file and asks once more only when the key in
it changed; every model-server call carries the hook."""
from __future__ import annotations

import ast
import importlib.util
import urllib.request
from pathlib import Path

import httpx
import pytest

from app import config, httpc, localai_key

ROOT = Path(__file__).resolve().parent.parent
LOCALAI = "http://192.168.178.10:30286"


@pytest.fixture
def keyed(tmp_path, monkeypatch):
    """A key file at a path, LocalAI's origin listed; returns the file."""
    f = tmp_path / "localai.key"
    monkeypatch.setattr(config, "LOCALAI_KEY_FILE", str(f))
    monkeypatch.setattr(config, "LOCALAI_KEY_ORIGINS", (config.origin_of(LOCALAI),))
    localai_key.KEY.forget()
    yield f
    localai_key.KEY.forget()


def _client(answer):
    """A client with the hook, its server a function of the request; every
    request it saw kept with the Authorization it carried."""
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization")))
        return answer(request, len(seen))
    return httpx.Client(transport=httpx.MockTransport(handler), auth=localai_key.AUTH), seen


def ok(request, n):
    return httpx.Response(200, json={"data": []})


def test_the_key_goes_to_localai_and_nowhere_else(keyed):
    keyed.write_text("k-one\n", encoding="utf-8")
    c, seen = _client(ok)
    c.get(f"{LOCALAI}/v1/models")
    c.post(f"{LOCALAI}/v1/embeddings", json={})
    for other in ("http://192.168.178.10:30439/vega/runs/x",       # VeGa, the same host
                  "https://192.168.178.10:30286/v1/models",        # another scheme
                  "http://192.168.178.11:30286/v1/models",         # a peer's LocalAI
                  "http://gpu-probe:8080/gpu",
                  "https://www.wikidata.org/w/api.php"):
        c.get(other)
    assert seen[0][1] == seen[1][1] == "Bearer k-one"
    assert [a for _, a in seen[2:]] == [None] * 5, seen


def test_no_file_no_header_and_no_setting_no_header(keyed, monkeypatch):
    c, seen = _client(ok)
    c.get(f"{LOCALAI}/v1/models")                        # the file is not written yet
    monkeypatch.setattr(config, "LOCALAI_KEY_FILE", "")
    localai_key.KEY.forget()
    c.get(f"{LOCALAI}/v1/models")                        # no setting at all
    assert [a for _, a in seen] == [None, None]


def test_a_callers_own_authorization_is_kept(keyed):
    keyed.write_text("k-one", encoding="utf-8")
    c, seen = _client(ok)
    c.get(f"{LOCALAI}/v1/models", headers={"Authorization": "Bearer theirs"})
    assert seen == [(f"{LOCALAI}/v1/models", "Bearer theirs")]


def test_a_401_rereads_the_file_and_asks_once_more_only_for_another_key(keyed):
    """The file written after the deploy, and a rotated key, taken without a
    restart; a key LocalAI refuses is asked with once, never in a loop."""
    def gate(request, n):
        good = request.headers.get("Authorization") == "Bearer k-two"
        return httpx.Response(200 if good else 401, json={"error": {"message": "unauthorized"}})
    c, seen = _client(gate)
    # no file when the process started: nothing sent, the 401 re-reads, still nothing
    assert c.get(f"{LOCALAI}/v1/models").status_code == 401 and len(seen) == 1
    keyed.write_text("k-one", encoding="utf-8")         # a key LocalAI does not know
    assert c.get(f"{LOCALAI}/v1/models").status_code == 401
    assert [a for _, a in seen[1:]] == [None, "Bearer k-one"], "read on the 401, asked once more"
    seen.clear()
    assert c.get(f"{LOCALAI}/v1/models").status_code == 401
    assert [a for _, a in seen] == ["Bearer k-one"], "the same key refused: not asked again"
    keyed.write_text("k-two\n", encoding="utf-8")       # rotated
    seen.clear()
    assert c.get(f"{LOCALAI}/v1/models").status_code == 200
    assert [a for _, a in seen] == ["Bearer k-one", "Bearer k-two"]
    seen.clear()
    assert c.get(f"{LOCALAI}/v1/models").status_code == 200
    assert [a for _, a in seen] == ["Bearer k-two"], "the new key kept"


def test_a_401_from_another_origin_reads_nothing(keyed, monkeypatch):
    keyed.write_text("k-one", encoding="utf-8")
    reads = []
    monkeypatch.setattr(localai_key.KEY, "reread", lambda: reads.append(1))
    c, seen = _client(lambda r, n: httpx.Response(401))
    c.get("http://192.168.178.11:30286/v1/models")
    assert reads == [] and seen == [("http://192.168.178.11:30286/v1/models", None)]


def test_an_unreadable_file_sends_nothing_and_says_its_path_not_its_content(keyed, caplog):
    keyed.mkdir()                                       # a directory: read_text fails
    c, seen = _client(ok)
    with caplog.at_level("INFO", logger="app.localai_key"):
        c.get(f"{LOCALAI}/v1/models")
    assert seen[0][1] is None
    assert any(str(keyed) in m and "unreadable" in m for m in caplog.messages), caplog.messages


def test_the_pooled_client_carries_the_hook():
    httpc.reset()
    try:
        assert httpc.client().auth is httpc.AUTH is localai_key.AUTH
    finally:
        httpc.reset()


def test_urllib_carries_the_same_rule_as_an_unredirected_header(keyed):
    keyed.write_text("k-one", encoding="utf-8")
    h = localai_key.UrllibKey()
    mine = h.http_request(urllib.request.Request(f"{LOCALAI}/system"))
    other = h.http_request(urllib.request.Request("http://192.168.178.10:30439/vega/keeps"))
    theirs = h.http_request(urllib.request.Request(f"{LOCALAI}/system", headers={"Authorization": "x"}))
    assert mine.unredirected_hdrs == {"Authorization": "Bearer k-one"} and not mine.headers
    assert not other.unredirected_hdrs and not other.headers
    assert theirs.get_header("Authorization") == "x" and not theirs.unredirected_hdrs
    assert localai_key.headers_for(f"{LOCALAI}/v1/models") == {"Authorization": "Bearer k-one"}
    assert localai_key.headers_for("http://gpu-probe:8080/") == {}


def test_origins_parse_and_a_key_with_no_origin_refuses_the_start(tmp_path):
    parse = config._resolve_localai_key_origins
    assert parse({"LOCALAI_KEY_ORIGINS": "http://192.168.178.10:30286/, HTTP://LocalHost:30286 "
                                         "https://x.example http://192.168.178.10:30286"}) == (
        ("http", "192.168.178.10", 30286), ("http", "localhost", 30286), ("https", "x.example", 443))
    assert parse({}) == ()
    with pytest.raises(RuntimeError, match="not an http"):
        parse({"LOCALAI_KEY_ORIGINS": "192.168.178.10:30286"})
    with pytest.raises(RuntimeError, match="sent nowhere"):
        parse({"LOCALAI_KEY_FILE": str(tmp_path / "k")})
    assert config.origin_of("http://h") == ("http", "h", 80)
    assert config.origin_of("ftp://h/x") is None and config.origin_of("not a url") is None


def test_the_deploy_s_settings_script_sends_the_key_from_its_path(tmp_path, monkeypatch):
    """deploy/vega/stage/localai_settings.py runs on the host, outside the app:
    the key from the file LOCALAI_KEY_FILE names, nothing without it, and an
    unreadable file named by its path alone."""
    spec = importlib.util.spec_from_file_location(
        "_lai_settings", ROOT / "deploy" / "vega" / "stage" / "localai_settings.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delenv("LOCALAI_KEY_FILE", raising=False)
    assert mod._key_header() == {}
    f = tmp_path / "key"
    monkeypatch.setenv("LOCALAI_KEY_FILE", str(f))
    assert mod._key_header() == {}, "no file yet: nothing sent"
    f.write_text("k-host\n", encoding="utf-8")
    assert mod._key_header() == {"Authorization": "Bearer k-host"}
    f.unlink()
    f.mkdir()
    with pytest.raises(SystemExit) as e:
        mod._key_header()
    assert str(f) in str(e.value) and "k-host" not in str(e.value)


# ---- the guard: every model-server call carries the hook ---------------------
_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream",
          "Client", "AsyncClient"}


def _model_call_modules() -> list[str]:
    """The modules invariant 5 exempts as model-server callers (its MODEL_CALLS
    reason): the ones that talk to LocalAI."""
    spec = importlib.util.spec_from_file_location("_inv5", ROOT / "tests" / "test_invariant_5_bandwidth.py")
    inv5 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inv5)
    return sorted(m for m, why in inv5.EXEMPT.items() if why.startswith(inv5.MODEL_CALLS))


def _unkeyed(path: Path, name: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    bad = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Attribute) and n.attr in _VERBS
                and isinstance(n.value, ast.Name) and n.value.id == "httpx"):
            continue
        call = next((c for c in ast.walk(tree) if isinstance(c, ast.Call) and c.func is n), None)
        if id(n) not in calls:
            if n.attr[0].isupper():          # httpx.Client named as a type: an annotation
                continue
            bad.append((n.lineno, f"{name}:{n.lineno} httpx.{n.attr} handed on as a value"))
        elif not any(k.arg == "auth" for k in call.keywords):
            bad.append((n.lineno, f"{name}:{n.lineno} httpx.{n.attr}(...) without auth="))
    return [b for _, b in sorted(bad)]


def test_every_model_call_carries_localai_s_key():
    """A model-server call through httpx's own functions or a client it builds
    passes `auth=httpc.AUTH` (or goes through app/httpc.py, whose client has
    it): once LocalAI's sign-in is on, a call without it is refused."""
    modules = _model_call_modules()
    assert "app/translate.py" in modules and "app/llm.py" in modules, modules
    bad = [b for m in modules for b in _unkeyed(ROOT / m, m)]
    assert bad == [], "model calls without LocalAI's key:\n" + "\n".join(bad)


def test_the_guard_sees_an_unkeyed_call(tmp_path):
    p = tmp_path / "probe.py"
    p.write_text("import httpx\nhttpx.post('u', json={})\nf = httpx.get\n"
                 "httpx.Client(timeout=1, auth=None)\n", encoding="utf-8")
    assert [b.split(" ", 1)[1] for b in _unkeyed(p, "probe.py")] == [
        "httpx.post(...) without auth=", "httpx.get handed on as a value"]
