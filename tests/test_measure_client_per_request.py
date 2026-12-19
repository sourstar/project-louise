"""tools/measure/client_per_request.py: the harness that says what a fresh
HTTP client per request costs a wave of model requests (app/engines/translate.py,
2026-12-18)."""
import httpx

from tools.measure import client_per_request as bench


def test_both_waves_are_sent_and_reported():
    got = bench.measure(requests=6, workers=3, model_ms=1.0, rounds=1)
    assert got["requests"] == 6 and got["workers"] == 3 and got["rounds"] == 1
    for arm in ("fresh", "pooled"):
        assert got[arm]["wall_ms"] > 0 and got[arm]["cpu_ms"] >= 0
    assert got["one_client_ms"] > 0 and got["httpx"] == httpx.__version__


def test_the_pooled_wave_builds_no_client_and_the_fresh_one_a_client_a_request(monkeypatch):
    """What the two arms ARE: the comparison is of nothing else."""
    built = []
    init = httpx.Client.__init__

    def counting(self, *a, **kw):
        built.append(1)
        init(self, *a, **kw)
    server = bench._server(0.0)
    url = f"http://127.0.0.1:{server.server_address[1]}/v1/completions"
    try:
        bench.httpc.post(url, json={}, timeout=30)
        monkeypatch.setattr(httpx.Client, "__init__", counting)
        bench.wave(bench.httpc.post, url, 5, 2)
        assert built == []
        bench.wave(httpx.post, url, 5, 2)
        assert len(built) == 5
    finally:
        monkeypatch.undo()
        server.shutdown()
        bench.httpc.reset()


def test_the_report_names_the_model_s_time_as_modelled(capsys):
    assert bench.main(["--requests", "4", "--workers", "2", "--model-ms", "1", "--rounds", "1"]) == 0
    out = capsys.readouterr().out
    assert "(modelled)" in out and "a client per request" in out and "the process's client" in out
