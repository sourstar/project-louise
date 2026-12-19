"""The t5 shape of app/engines/translate.py (2026-10-27): MADLAD on our llama.cpp
backend (docs/notes/localai-bugs.md P3, P4) takes one raw "<2xx> segment"
prompt per segment. The shape is determined from the server — a tokenizer
that makes ONE token of "<2en>" — never configured; the client cuts as the
torch backend cut, sends a call's segments at once (one wave on the server),
puts the pieces back with their paragraphs, and reads the target codes off
the model's own vocabulary."""
import importlib.util
import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from app.store import config
from app.rage import dispatch
from app.engines import translate as mt

_spec = importlib.util.spec_from_file_location(
    "madlad_translate_server", Path(__file__).parent.parent / "deploy" / "madlad-translate" / "server.py")
torch_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(torch_server)

CODES = ["en", "fr", "de", "it", "fi", "ja", "zh", "fil", "la", "es", "pt", "nl", "sv", "pl", "ru",
         "el", "tr", "ko", "hu", "cs", "da", "ro"]


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=None, response=None)

    def json(self):
        return self._data


def _t5_server(monkeypatch, *, vocab=5000, lang_ids=None, calls=None, fail_after=None, concurrent=None):
    """A LocalAI serving MADLAD on llama.cpp: /v1/tokenize (5 bytes a token;
    `<2xx>` TWO pieces, as the node's route answers it — recorded 2026-10-28,
    `{"tokens": [805, 38]}` for "<2en>"), /v1/detokenize (the `<2xx>` pieces
    at `lang_ids`, a chunk past `vocab` fails), /v1/completions (`xx|SEGMENT`
    upper-cased, padded with the spaces the clean-up strips)."""
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://gpu:30286")
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "louise-translate-madlad-gguf")
    lang_ids = lang_ids if lang_ids is not None else {4970 + i: c for i, c in enumerate(CODES)}
    in_flight = {"now": 0, "max": 0}
    lock = threading.Lock()

    def post(url, json=None, timeout=None, headers=None):
        if calls is not None:
            calls.append((url.rsplit("/", 1)[-1], json))
        if url.endswith("/v1/tokenize"):
            text = json["content"]
            if text.startswith("<2") and text.endswith(">") and text.count("<") == 1:
                return _Resp({"tokens": [805, 38]})   # the route does not parse the special token
            return _Resp({"tokens": list(range((len(text.encode()) + 4) // 5))})
        if url.endswith("/v1/detokenize"):
            ids = json["tokens"]
            if ids[-1] >= vocab:
                return _Resp({"error": "token out of range"}, 500)
            return _Resp({"content": "".join(f"<2{lang_ids[i]}>" if i in lang_ids else "x" for i in ids)})
        assert url.endswith("/v1/completions"), url
        assert json["temperature"] == 0 and json["model"] == "louise-translate-madlad-gguf"
        code, _, seg = json["prompt"].partition(" ")
        assert code.startswith("<2") and code.endswith(">"), json["prompt"]
        if fail_after is not None and seg != "OK" \
                and len([c for c in (calls or []) if c[0] == "completions" and not c[1]["prompt"].endswith(" OK")]) > fail_after:
            raise httpx.ConnectError("gone")      # the warm probe ("<2it> OK") never fails here
        with lock:
            in_flight["now"] += 1
            in_flight["max"] = max(in_flight["max"], in_flight["now"])
        if concurrent is not None:
            time.sleep(0.05)                     # long enough for the others to be in flight
        with lock:
            in_flight["now"] -= 1
        if seg == "RUNAWAY":
            return _Resp({"choices": [{"text": "x" * 2000}]})
        return _Resp({"choices": [{"text": f" {code[2:-1]}|{seg.upper()} "}]})

    monkeypatch.setattr(mt.httpc, "post", post)
    mt.reset()
    return in_flight


@pytest.fixture(autouse=True)
def _no_gate(monkeypatch):
    from contextlib import nullcontext
    monkeypatch.setattr(dispatch, "call", lambda *a, **k: nullcontext())
    monkeypatch.setattr(mt.model_load, "ensure_loaded", lambda url, model, warm, **k: warm(5.0))
    yield
    mt.reset()


def test_the_shape_is_read_off_the_server_and_cached(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    assert mt.shape() == mt.SHAPE_T5, "told by the vocabulary, not by the two-piece tokenize answer"
    assert mt.shape() == mt.SHAPE_T5
    assert [c for c in calls if c[0] == "tokenize"] == [("tokenize", {"content": "<2en>", "model": "louise-translate-madlad-gguf"})], \
        "one probe, then the cache"
    assert 1 < len([c for c in calls if c[0] == "detokenize"]) < 40, "the probe scans the vocabulary once"
    n_scans = len([c for c in calls if c[0] == "detokenize"])
    assert set(CODES) <= mt.languages() and len([c for c in calls if c[0] == "detokenize"]) == n_scans, \
        "the scan is the language list too: no second scan"
    mt.reset()
    # a llama.cpp runner WITHOUT MADLAD's target tokens (a chat model): the batch shape
    calls.clear()
    _t5_server(monkeypatch, calls=calls, lang_ids={})
    assert mt.shape() == mt.SHAPE_BATCH
    mt.reset()
    # the python backend has no tokenizer route: the batch shape
    monkeypatch.setattr(mt.httpc, "post", lambda url, json=None, timeout=None, headers=None: _Resp({"error": "unimplemented"}, 500))
    assert mt.shape() == mt.SHAPE_BATCH
    mt.reset()
    # a server that cannot be asked: the batch shape for this call, not cached

    def down(url, json=None, timeout=None, headers=None):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(mt.httpc, "post", down)
    assert mt.shape() == mt.SHAPE_BATCH
    assert mt._shape_cache is None


def test_the_target_codes_are_the_models_own_tokens(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    got = mt.languages()
    assert set(CODES) <= got and "tl" in got, "the <2xx> tokens, plus the platform's alias of fil"
    assert "xx" not in got
    scans = [c for c in calls if c[0] == "detokenize"]
    assert 1 < len(scans) < 40, "chunks of 4096 ids, halved at the vocabulary's end"
    assert all(c[1]["tokens"][0] < 5000 for c in scans if c[1]["tokens"][0] < 5000)
    calls.clear()
    mt.languages()
    assert not [c for c in calls if c[0] == "detokenize"], "cached"


def test_each_segment_is_one_raw_prompt_sent_with_the_others(monkeypatch):
    calls = []
    in_flight = _t5_server(monkeypatch, calls=calls, concurrent=True)
    served = mt.httpc.post

    def late(url, json=None, **kw):
        # one segment reaches the server last, as under a loaded scheduler
        # (staging, 2026-11-22): what is checked must not hang on arrival order
        if json and json.get("prompt") == "<2de> short":
            time.sleep(0.1)
        return served(url, json=json, **kw)
    monkeypatch.setattr(mt.httpc, "post", late)
    out = mt.translate([("The keeper lit the lamp. It burned.\n\nMorning came.", "fr"),
                        ("short", "de"), ("unknown target", "xx"), ("hello", "tl")])
    assert out[0] == "fr|THE KEEPER LIT THE LAMP. IT BURNED.\n\nfr|MORNING CAME."
    assert out[1] == "de|SHORT" and out[2] is None and out[3] == "fil|HELLO", \
        "an unknown target is None; a platform code reaches the model's token"
    prompts = [c[1]["prompt"] for c in calls if c[0] == "completions" and c[1]["prompt"] != "<2it> OK"]
    # EVERY SEGMENT ONCE, in whatever order the server received them: they are
    # sent together, and the arrival order of concurrent requests is the
    # scheduler's (staging at load ~20, 2026-11-22: "<2fil> hello" arrived
    # before "<2de> short"). The order that matters, a text's segments in its
    # own order, is the answer's: `out[0]` above
    assert sorted(prompts) == sorted(["<2fr> The keeper lit the lamp. It burned.", "<2fr> Morning came.",
                                      "<2de> short", "<2fil> hello"])
    assert in_flight["max"] >= 2, "a call's segments are in flight together (one wave on the server)"
    bodies = [c[1] for c in calls if c[0] == "completions" and c[1]["prompt"] != "<2it> OK"]
    assert all(b["top_k"] == 1 and b["seed"] == 0 and 0 < b["max_tokens"] <= 512 for b in bodies)


def test_the_clean_up_is_transformers_and_a_runaway_or_a_failure_is_honest(monkeypatch):
    _t5_server(monkeypatch)
    # transformers' clean_up_tokenization, rule for rule (" n't" -> "n't" eats the space before it too)
    assert mt.clean_up(" Il a dit : « non » . Vous ' re ici , n't ? ") == "Il a dit : « non ». Vous're ici,n't?"
    # two sentences the model wrote as one word are two again (the node, 2026-10-28:
    # "letterarie.Le prime"); an abbreviation, a number, a lowercase continuation are left
    assert mt.clean_up("fonti storiche e letterarie.Le prime spade furono dritte!Poi curve?Sì.") == \
        "fonti storiche e letterarie. Le prime spade furono dritte! Poi curve? Sì."
    assert mt.clean_up("Ph.D. in U.S.A. at 3.5 e.g. ecc.il resto; l'ombra.Œuvre") == \
        "Ph.D. in U.S.A. at 3.5 e.g. ecc.il resto; l'ombra. Œuvre"
    out = mt.translate([("RUNAWAY", "fr"), ("fine", "fr")])
    assert out == [None, "fr|FINE"], "an output many times its input is no translation"
    calls = []
    _t5_server(monkeypatch, calls=calls, fail_after=1)
    assert mt.translate([("a", "fr"), ("b", "fr"), ("c", "fr")]) == [], "one failed request fails the call, as a failed batch did"


def test_the_cut_is_the_torch_backends_cut(monkeypatch):
    """The same `split_segments` as deploy/madlad-translate/server.py, so the
    two shapes make the same segments of a text given the same count."""
    text = ("one two three. four five six. seven eight nine ten eleven twelve thirteen\n\n"
            "A second paragraph\nwrapped at a column. And more.")

    def words(t):
        return len(t.split())
    assert mt.split_segments(text, 4, words) == torch_server.split_segments(text, 4, words)
    assert mt.split_segments(text, 96, words) == torch_server.split_segments(text, 96, words)
    # the estimate: CJK a token a character, Latin about 3.5 characters a token
    assert mt.estimate_tokens("日本語の文章") == 7
    assert 9 <= mt.estimate_tokens("The keeper of the lighthouse climbed") <= 11
    assert mt.target_code("TL") == "fil" and mt.target_code("fr") == "fr"


def test_warm_sends_the_t5_probe_and_a_four_token_completion(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    mt.warm()
    kinds = [c[0] for c in calls]
    assert kinds[0] == "tokenize" and kinds[-1] == "completions" and set(kinds[1:-1]) == {"detokenize"}, kinds
    assert calls[-1][1]["max_tokens"] == 4 and calls[-1][1]["prompt"] == "<2it> OK"


def test_the_batch_shape_is_untouched(monkeypatch):
    """The python backend: the request as one JSON prompt, the answer as the
    completion's text — as before this shape existed."""
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://gpu:30286")
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "louise-translate-madlad")
    seen = []
    bodies = []

    def post(url, json=None, timeout=None, headers=None):
        seen.append(url.rsplit("/", 1)[-1])
        if url.endswith("/v1/tokenize"):
            return _Resp({"error": "unimplemented"}, 500)
        bodies.append(json)
        asked = __import__("json").loads(json["prompt"])
        if asked == {"languages": True}:
            return _Resp({"choices": [{"text": __import__("json").dumps({"languages": ["it", "fr"]})}]})
        return _Resp({"choices": [{"text": __import__("json").dumps(
            {"translations": [f"{it['to']}:{it['text']}" for it in asked["items"]]})}]})
    monkeypatch.setattr(mt.httpc, "post", post)
    mt.reset()
    assert mt.translate([("hello", "it")]) == ["it:hello"]
    assert mt.languages() == frozenset({"it", "fr"})
    assert seen.count("tokenize") == 1, "the shape probe once; the batch shape thereafter"
    assert all(0 < b["max_tokens"] <= 32768 for b in bodies), "every batch request is bounded"
    assert min(b["max_tokens"] for b in bodies) == 16, "the warm probe tightest"


# ---- the [n] citations and the list lines never reach the model (2026-10-28) ----------
#
# The operator's answer stayed in English while every entry translated: MADLAD
# had dropped six of a 3,300-character answer's 36 citations into Italian and
# renumbered them into English (measured on the node), and the Ask page, which
# refuses a translation whose [n] differ from the original's, kept the
# original. So the citations are taken out before the model and put back on
# their own sentence after it, and a list stays a list.

def _prompts(calls):
    return [c[1]["prompt"] for c in calls if c[0] == "completions" and c[1]["prompt"] != "<2it> OK"]


def _markers(text):
    return sorted(mt._CITE.findall(text))


def test_the_citations_never_reach_the_model_and_come_back_on_their_sentence(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    text = ("The castle stood [1]. In London the name survives [2][3].\n\n"
            "Swords were banned in 1876. [8] Smiths kept the old methods alive [8][9].")
    out = mt.translate([(text, "it")])[0]
    assert "[" not in "".join(_prompts(calls)), "no citation reaches the model"
    assert out == ("it|THE CASTLE STOOD [1]. it|IN LONDON THE NAME SURVIVES [2][3].\n\n"
                   "it|SWORDS WERE BANNED IN 1876 [8]. it|SMITHS KEPT THE OLD METHODS ALIVE [8][9].")
    assert _markers(out) == _markers(text), "the page's check: the same markers, so the answer is shown"
    # a cited sentence ends its segment, so each segment's citations are its own sentence's
    assert sorted(_prompts(calls)) == sorted(["<2it> The castle stood.", "<2it> In London the name survives.",
                                              "<2it> Swords were banned in 1876.", "<2it> Smiths kept the old methods alive."])


def test_a_list_stays_a_list_and_a_heading_a_line(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    text = ("## Periods\n"
            "- In the Heian period the first curved blades appear [1].\n"
            "- In the Kamakura period the great schools flourish [4].\n"
            "1. A numbered one.\n"
            "A wrapped line\nof prose follows [2].")
    out = mt.translate([(text, "it")])[0]
    assert out == ("## it|PERIODS\n"
                   "- it|IN THE HEIAN PERIOD THE FIRST CURVED BLADES APPEAR [1].\n"
                   "- it|IN THE KAMAKURA PERIOD THE GREAT SCHOOLS FLOURISH [4].\n"
                   "1. it|A NUMBERED ONE.\n"
                   "it|A WRAPPED LINE OF PROSE FOLLOWS [2].")
    assert all(not p.startswith(("<2it> - ", "<2it> ## ", "<2it> 1. ")) for p in _prompts(calls)), \
        "a list marker or a heading mark is ours, not the model's"
    assert _markers(out) == _markers(text)


def test_the_placement_follows_the_stop_and_a_text_without_citations_is_cut_as_before(monkeypatch):
    calls = []
    _t5_server(monkeypatch, calls=calls)
    assert mt._cite("Il castello.", "[1]") == "Il castello [1]."
    assert mt._cite("城。", "[2][3]") == "城[2][3]。"
    assert mt._cite("no stop", "[4]") == "no stop [4]" and mt._cite("", "[5]") == "[5]"
    assert mt._cite("as is", "") == "as is"
    assert mt._strip_cites("See [1] here [2][3]. Then [4]") == ("See here. Then", "[1] [2][3] [4]")
    # an item that is only a citation, or a markdown rule, is handed back, not missed
    assert mt.translate([("[1]", "it"), ("plain", "it"), ("---", "it")]) == ["[1]", "it|PLAIN", "---"]
    # a run opening a paragraph is that paragraph's; across one line break it is the sentence before's
    assert mt.translate([("First.\n\n[2] Second.", "it")]) == ["it|FIRST.\n\nit|SECOND [2]."]
    assert mt.translate([("First.\n[2] Second.", "it")]) == ["it|FIRST [2]. it|SECOND."]
    # the cut of a text without citations is the torch backend's, segment for segment
    text = "The keeper lit the lamp. It burned.\n\nMorning came\nwrapped."
    calls.clear()
    assert mt.translate([(text, "fr")])[0] == "fr|THE KEEPER LIT THE LAMP. IT BURNED.\n\nfr|MORNING CAME WRAPPED."
    assert sorted(_prompts(calls)) == ["<2fr> Morning came wrapped.", "<2fr> The keeper lit the lamp. It burned."]
    # close_after on the shared cut: a cited sentence closes its segment, the rest pack as before
    assert mt.split_segments("A [1]. B. C [2]. D.", 96, len, close_after=mt._cited) == [["A [1].", "B. C [2].", "D."]]
    assert mt.split_segments("A [1]. B. C [2]. D.", 96, len) == [["A [1]. B. C [2]. D."]]


def test_an_expired_list_is_refreshed_behind_the_question(monkeypatch):
    """2026-12-12: every 600 s the next translation scanned the vocabulary
    first (~70 /v1/detokenize requests) on a reader's search. Now the
    question takes the list it has and the scan runs behind it, once."""
    calls = []
    _t5_server(monkeypatch, calls=calls)
    assert mt.shape() == mt.SHAPE_T5 and set(CODES) <= mt.languages()
    first_scan = len([c for c in calls if c[0] == "detokenize"])
    gate = threading.Event()
    real_post = mt.httpc.post

    def slow(url, json=None, timeout=None, headers=None):
        if url.endswith("/v1/detokenize") or url.endswith("/v1/tokenize"):
            gate.wait(5)
        return real_post(url, json=json, timeout=timeout, headers=headers)
    monkeypatch.setattr(mt.httpc, "post", slow)
    old = time.monotonic() - 10_000
    with mt._lock:
        mt._shape_cache = (old, mt._shape_cache[1])
        mt._languages = (old, mt._languages[1])
    t0 = time.monotonic()
    assert mt.shape() == mt.SHAPE_T5 and set(CODES) <= mt.languages()
    assert mt.shape() == mt.SHAPE_T5, "asked again while refreshing: no second refresh"
    assert time.monotonic() - t0 < 0.5, "the question never waits for the scan"
    gate.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (mt._refreshing or mt._shape_cache[0] == old):
        time.sleep(0.02)
    assert mt._shape_cache[0] > old and mt._languages[0] > old, "refreshed behind it"
    assert len([c for c in calls if c[0] == "detokenize"]) > first_scan


# ---- the process's client (2026-12-18) -----------------------------------------

def test_a_question_s_segments_go_through_the_process_s_client_and_build_none(monkeypatch):
    """Until 2026-12-18 every request of this module — each SEGMENT of a
    question's translation, on its pool thread — went out by `httpx.post`,
    which builds a whole Client for one request and throws it away: a TLS
    context that parses the system CA bundle, for an endpoint that speaks
    plain HTTP on the LAN. That is the cost app/engines/httpc.py was written against
    (the encoders', 2026-09-22: 16 % of the worker's CPU), and the
    translator never moved onto it. Measured off the node, the model's time
    modelled (tools/measure/client_per_request.py): 35 ms a client built
    alone; 40 segments on 7 threads, each answered in 400 ms, 3,571 ms
    against 2,431 ms through the pooled client — the seven threads of a
    wave build their clients one behind the other."""
    from app.engines import httpc
    monkeypatch.setattr(config, "TRANSLATE_URL", "http://gpu:30286")
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "louise-translate-madlad-gguf")
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, request.headers.get("Louise-Level")))
        if request.url.path == "/v1/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        code, _, seg = json.loads(request.content)["prompt"].partition(" ")
        return httpx.Response(200, json={"choices": [{"text": f" {code[2:-1]}|{seg.upper()} "}]})

    httpc.reset()
    monkeypatch.setattr(httpc, "_client", httpx.Client(transport=httpx.MockTransport(handler)))
    built = []
    init = httpx.Client.__init__

    def counting(self, *a, **kw):
        built.append(1)
        init(self, *a, **kw)
    monkeypatch.setattr(httpx.Client, "__init__", counting)
    out: list = []
    try:
        level = {"Louise-Level": "translate"}
        out = [mt._t5_completion("it", f"segment {i}", 5.0, level) for i in range(8)]
        out.append(mt._tokenize("a segment", 5.0))
    except Exception as e:   # noqa: BLE001 — a request that left by another client: said below
        out.append(e)
    finally:
        monkeypatch.undo()
        httpc.reset()
    assert built == [], f"{len(built)} HTTP clients were built for 9 requests: one process, one client"
    assert out == [f"it|SEGMENT {i}" for i in range(8)] + [[1, 2, 3]]
    assert sent == [("/v1/completions", "translate")] * 8 + [("/v1/tokenize", sent[-1][1])]


def test_the_translator_names_no_http_client_of_its_own():
    """Every request it makes is the pooled client's (`httpc.post`): the
    module does not name `httpx` at all, so none can be built here again."""
    import ast
    tree = ast.parse(Path(mt.__file__).read_text(encoding="utf-8"))
    named = sorted({n.lineno for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "httpx"})
    assert named == [], f"app/engines/translate.py names httpx at lines {named}"
