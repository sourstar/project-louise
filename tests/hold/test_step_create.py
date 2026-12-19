"""`create step` determined by the node (RULE 2; app/hold/step_create.py)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import codex as cx, read_set, step_create as sc
from app.hold.codex import CodexError, canonical_json
from tests.hold.conftest import pubmed

GOOD_ENGINE = {"device": "Intel(R) Arc(TM) Pro B70 Graphics",
               "env": {"GGML_SYCL_ENABLE_DNN": "0"},
               "options": {"Options": ["use_jinja:true", "parallel:1", "cache_ram:0"]}}


def _source():
    d = json.loads(pubmed(version=5).canonical())
    d.update(version=11)
    d["slicing"] = dict(d["slicing"], container="jsonl")
    d["space"] = dict(d["space"], exactness="exact", document={"instruction": "passage: "})
    return cx.from_dict(d)


def test_the_binding_settings_are_read_from_the_stated_run():
    assert sc.binding_settings_missing(GOOD_ENGINE) == [] and sc.slots_of(GOOD_ENGINE) == 1
    bad = dict(GOOD_ENGINE, env={}, options={"Options": ["parallel:4"]})
    words = " ".join(sc.binding_settings_missing(bad))
    assert "cache_ram:0" in words and "GGML_SYCL_ENABLE_DNN" in words
    # slots are the run's, measured by the read gate (docs/notes/describer-slots.md)
    assert "parallel" not in words


def test_her_codex_is_her_sources_space_and_validates_at_13():
    src = _source()
    run = SimpleNamespace(weights="sha256:" + "4" * 64,
                          engine=json.loads(src.canonical())["space"]["encoder"]["engine"])
    settings = sc.defaults()
    m = sc.method(run, config="sha256:" + "3" * 64, label="Qwen4-35B-A3B-Q4_K_M", set_id=read_set.set_id(),
                  precision=settings["precision"], settings=settings)
    assert "projector" not in m["model"] and m["decoding"]["temperature"] == 0
    assert m["prompt"]["sha256"] == hashlib.sha256(settings["prompt"].encode()).hexdigest()
    her = cx.from_dict(sc.codex_dict(src, "2026-11", m, label="Qwen4-35B-A3B-Q4_K_M", nonce="0" * 32))
    assert her.descriptive.title.endswith(" — described by Qwen4-35B-A3B-Q4_K_M")
    cx.validate(her)
    assert her.version == cx.STEP_VERSION and her.plugin == "step" and her.space_id == src.space_id
    assert her.step_of["collection_id"] == src.collection_id and her.step_of["snapshot"] == "2026-11"
    # the stricter of her source's class and her own licence's (ODbL 1.0,
    # yellow); the source's terms carried, and her own (operator, 2026-12-06)
    from app.engines.licensing import STEP_TERMS_CLASS, step_terms_sha256, stricter
    lic = her.license.to_dict()
    assert lic["class"] == stricter(src.license.cls, STEP_TERMS_CLASS)
    assert lic["terms"] == [{"of": "source", "sha256": src.license.terms_sha256},
                            {"of": "own", "sha256": step_terms_sha256()}]


class _R:
    def __init__(self, code, body=None, text=""):
        self.status_code, self._b, self.text = code, body, text

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_the_load_in_force_is_asked_of_vega_and_verified_and_refused_until_vega_answers():
    run = {"driver": "d", "engine": GOOD_ENGINE, "weights": "sha256:" + "4" * 64}
    rid = "sha256:" + hashlib.sha256(canonical_json(run)).hexdigest()
    seen = {}

    def get(url, timeout=None, params=None):
        seen.setdefault("urls", []).append((url, params))
        if url.endswith("/vega/loads"):
            return _R(200, {"run_id": rid})
        if url.endswith(f"/vega/runs/{rid}"):
            return _R(200, run)
        return _R(404)
    got = sc.load_in_force("http://m", "describer", "http://v", get=get, warm_up=False)
    assert got.run_id == rid and got.weights == run["weights"]
    # keyed by the LocalAI model NAME, never the .gguf the chat model shares
    assert seen["urls"][0] == ("http://v/vega/loads", {"model": "describer"})

    def no_route(url, timeout=None, params=None):
        return _R(404)
    warmed = []
    with pytest.raises(CodexError, match="no load of describer"):
        sc.load_in_force("http://m", "describer", "http://v", get=no_route,
                         post=lambda url, **k: warmed.append((url, k["json"]["max_tokens"])))
    assert warmed == [("http://m/v1/chat/completions", 1)], "a 404 wakes the describer once"


def test_an_idle_describer_is_woken_and_then_named():
    run = {"driver": "d", "engine": GOOD_ENGINE, "weights": "sha256:" + "4" * 64}
    rid = "sha256:" + hashlib.sha256(canonical_json(run)).hexdigest()
    state = {"loaded": False}

    def get(url, timeout=None, params=None):
        if url.endswith("/vega/loads"):
            return _R(200, {"model": "describer", "run_id": rid, "pid": 1, "since": "x"}) \
                if state["loaded"] else _R(404)
        return _R(200, run)
    got = sc.load_in_force("http://m", "describer", "http://v", get=get,
                           post=lambda url, **k: state.update(loaded=True))
    assert got.run_id == rid


def test_the_wake_goes_through_louise_s_room_and_a_deferred_load_is_said_never_sent(monkeypatch):
    """München, 2026-11-30 22:04Z: a plain request loaded the 35B beside six
    resident models, nothing counted against the host, and the node met the
    kernel's global OOM. The wake loads through `model_load.ensure_loaded`; a
    load deferred there is refused in its words and nothing is sent."""
    from app.engines import httpc, model_load
    sent, asked = [], []
    monkeypatch.setattr(httpc, "post", lambda url, **k: sent.append(url))

    def deferred(server, model, send, *, caller):
        asked.append((server, model, caller))
        raise model_load.LoadDeferred(f"{model}: not loaded now — vega-bge-m3 works on the card",
                                      model=model, bound_s=30.0)
    monkeypatch.setattr(model_load, "ensure_loaded", deferred)
    with pytest.raises(CodexError, match="not loaded now — vega-bge-m3 works on the card"):
        sc.warm("http://m", "describer")
    assert asked == [("http://m", "describer", "describer")] and sent == []
    monkeypatch.setattr(model_load, "ensure_loaded", lambda *a, **k: asked.append("loaded"))
    sc.warm("http://m", "describer")
    assert asked[-1] == "loaded" and sent == ["http://m/v1/chat/completions"], "then the one-token request, as before"


def test_her_label_is_the_weights_file_her_describer_loads_never_a_platform_constant():
    """The operator's "Option C" (2026-12-06): a describer on Qwen4's weights.
    The label came from describe/method.json, "Qwen3.6-35B-A3B" whatever model
    read, so a Qwen4 step-sister would have said she was described by the 3.6."""
    from app.hold import model_pass
    assert "label" not in sc.defaults(), "no fixed label left to fall back on"
    assert sc.label_of("llama-cpp/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M.gguf", "d") == "Qwen4-35B-A3B-Q4_K_M"
    assert sc.label_of("Qwen3.6-35B-A3B-Q4_K_M.GGUF", "d") == "Qwen3.6-35B-A3B-Q4_K_M"
    for nothing in (None, "", "dir/"):
        with pytest.raises(CodexError, match="names no weights"):
            sc.label_of(nothing, "louise-describe-x")
    served = {"louise-describe-qwen4-35b-a3b": (
        'name: louise-describe-qwen4-35b-a3b\nmmproj: p.gguf\nparameters:\n'
        '  model: llama-cpp/models/Qwen4-35B-A3B-GGUF/Qwen4-35B-A3B-Q4_K_M.gguf\n  temperature: 0\n')}

    def get(url, timeout=None, params=None):
        name = url.rsplit("/", 1)[1]
        return _R(200, {"config": served[name]}) if name in served else _R(404)
    model_pass.forget_model_files()
    try:
        assert sc.describer_label("http://m", "louise-describe-qwen4-35b-a3b", get=get) == "Qwen4-35B-A3B-Q4_K_M"
        with pytest.raises(CodexError, match="could not be read"):
            sc.describer_label("http://m", "gone", get=get)
    finally:
        model_pass.forget_model_files()


def test_her_method_checks_the_makers_and_date_her_sources_plugin_states():
    """Operator, 2026-12-06, "B": the platform's correction prompt, the Met's
    own record paths for its artist and its years."""
    from app.hold import attribution
    src = _source()
    run = SimpleNamespace(weights="sha256:" + "4" * 64,
                          engine=json.loads(src.canonical())["space"]["encoder"]["engine"])
    settings = sc.defaults()
    met = sc.attribution_fields("met")
    assert met and met["begin"] == "extra.objectBeginDate"
    m = sc.method(run, config="sha256:" + "3" * 64, label="x", set_id=read_set.set_id(),
                  precision="F16", settings=settings, check_fields=met)
    assert m["check"]["fields"] == met and m["check"]["version"] == attribution.VERSION
    assert m["check"]["prompt"]["text"] == settings["check"]["prompt"]
    cx.validate(cx.from_dict(sc.codex_dict(src, "2026-11", m, label="x", nonce="0" * 32)))
    # a plugin stating none: §9.5's own creators and date
    plain = sc.method(run, config="sha256:" + "3" * 64, label="x", set_id=read_set.set_id(),
                      precision="F16", settings=settings, check_fields=sc.attribution_fields("pubmed"))
    assert plain["check"]["fields"] == attribution.DEFAULT_FIELDS
    # and settings without a check make a method without one
    assert "check" not in sc.method(run, config="sha256:" + "3" * 64, label="x", set_id=read_set.set_id(),
                                    precision="F16", settings={k: v for k, v in settings.items()
                                                               if k != "check"})


# --- her prompt: her source's own, the platform's, or the operator's file -------

def test_a_source_supplies_its_own_prompt_and_one_that_does_not_gets_the_platforms():
    """Operator, 2026-12-07: "each source supplies its own prompt, with an
    operator option"; 2026-12-17: "For the legal collections use a proper
    prompt. Use by default the same prompt for the met, the louvre, gutenberg
    and any future similar collection. A creator can adjust their
    recommended prompts freely"."""
    from app.plugins import eli
    platform = sc.defaults()["prompt"]
    for legal in ("eurlex", "legi", "neuris", "normattiva"):
        assert sc.describe_prompt(legal) == eli.DESCRIBE_PROMPT
        assert sc.choose_prompt(legal, platform) == (eli.DESCRIBE_PROMPT, f"{legal}'s own")
    for museum_or_book in ("met", "louvre", "gutenberg", "pubmed", None):
        assert sc.describe_prompt(museum_or_book) is None
        text, whose = sc.choose_prompt(museum_or_book, platform)
        assert text == platform and whose.startswith("the platform's default")
    assert sc.choose_prompt("met", platform, operator="Say what you see.") == \
        ("Say what you see.", "the operator's file (--prompt-file)")


def test_the_legal_prompt_transcribes_printed_text_and_never_guesses():
    from app.plugins import eli
    p = eli.DESCRIBE_PROMPT
    assert "Transcribe its printed text" in p and "instead of guessing" in p
    assert "signatures and stamps: say only that they are there" in p
    assert p != sc.defaults()["prompt"]


def test_a_source_with_a_figures_side_gives_her_its_text_space(monkeypatch):
    """2026-12-17 (München): `create step --of met` refused, "space: unknown
    field(s) figures": the Met re-created at Codex 16. Her space is the
    source's text space, one of the source's admitted spaces."""
    from tests.hold.test_codex_figures import _figures
    d = json.loads(_source().canonical())
    d.update(version=16, record_line=2)
    d["space"] = dict(d["space"], figures=_figures())
    src = cx.from_dict(d)
    m = sc.method(SimpleNamespace(weights="sha256:" + "4" * 64,
                                  engine=dict(json.loads(src.canonical())["space"]["encoder"]["engine"],
                                              **GOOD_ENGINE)),
                  config="sha256:" + "3" * 64, label="d", set_id="sha256:" + "5" * 64,
                  precision="F16", settings=dict(sc.defaults()))
    her = cx.from_dict(sc.codex_dict(src, "2026-12", m, label="d", nonce="0" * 32))
    assert her.space.figures is None and "figures" not in json.loads(her.canonical())["space"]
    assert her.space_id in src.admitted_spaces and her.space_id != src.space_id



    """The operator, 2026-12-17: "In general, in the description just mention
    that there is an inscription, without deciphering it. The reliability is
    too low." Both prompts, the description's and its correction's."""
    d = sc.defaults()
    for text in (d["prompt"], d["check"]["prompt"]):
        assert "do not read" in text.lower() or "not read, quote or decipher" in text.lower()
        assert "quoted exactly" not in text and "Quote an inscription" not in text
    assert "do not name its script or language" in d["prompt"]
    assert "unless it is written in the image" not in d["prompt"]
    assert "museum labels, stickers, inventory numbers and scale bars" in d["prompt"]   # "A", the same day


def test_the_operators_prompt_file_is_its_text_and_an_empty_or_unreadable_one_is_refused(tmp_path):
    f = tmp_path / "p.txt"
    f.write_text("Describe the figure.\n", encoding="utf-8")
    assert sc.prompt_file(f) == "Describe the figure."
    f.write_text(" \n", encoding="utf-8")
    with pytest.raises(CodexError, match="empty"):
        sc.prompt_file(f)
    f.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(CodexError, match="UTF-8"):
        sc.prompt_file(f)
    with pytest.raises(CodexError, match="could not be read"):
        sc.prompt_file(tmp_path / "missing.txt")


def _built(monkeypatch, plugin, **kw):
    from app.hold import collection as col, describer, seed
    d = json.loads(_source().canonical())
    d["plugin"] = plugin
    src = cx.from_dict(d)
    monkeypatch.setattr(col, "read", lambda root, name: src)
    monkeypatch.setattr(seed, "snapshot_ids", lambda root, name: ["2026-11"])
    monkeypatch.setattr(col, "name_of", lambda root, cid: "src")
    monkeypatch.setattr(describer, "served_digest", lambda server, model, get=None: lambda: "sha256:" + "3" * 64)
    engine = dict(json.loads(src.canonical())["space"]["encoder"]["engine"], **GOOD_ENGINE)
    monkeypatch.setattr(sc, "load_in_force", lambda *a, **k: SimpleNamespace(
        weights="sha256:" + "4" * 64, engine=engine))
    monkeypatch.setattr(sc, "describer_label", lambda *a, **k: "Qwen3.6-35B-A3B-UD-Q4_K_M")
    said: list[str] = []
    codex = sc.build(Path("/nonexistent"), "src", server="http://m", model="d", vega_url="http://v",
                     get=lambda *a, **k: None, nonce="0" * 32, say=said.append, **kw)
    return codex, said


def test_her_codex_carries_the_prompt_chosen_and_says_whose(monkeypatch):
    met, said = _built(monkeypatch, "met")
    m = met.step_of["method"]
    assert m["prompt"]["text"] == sc.defaults()["prompt"]          # the platform's default (2026-12-17)
    assert m["prompt"]["sha256"] == hashlib.sha256(m["prompt"]["text"].encode()).hexdigest()
    assert said == [f"prompt: the platform's default: met recommends none of its own (its plugin's "
                    f"describe_prompt would) (sha256 {m['prompt']['sha256'][:16]}…)"]
    mine, said = _built(monkeypatch, "met", prompt="Say what you see.")
    assert mine.step_of["method"]["prompt"]["text"] == "Say what you see."
    assert said[0].startswith("prompt: the operator's file")
    assert mine.collection_id != met.collection_id, "the prompt is inside collection_id"


def test_the_prompt_file_belongs_to_create_step(tmp_path):
    import argparse
    from app.surfaces import louise
    a = argparse.Namespace(plugin="pubmed", recipe=None, prompt_file="p.txt", dry_run=False,
                           root=str(tmp_path))
    with pytest.raises(CodexError, match="--prompt-file belongs to `create step`"):
        louise.cmd_create(a)


def test_a_dry_run_builds_and_prints_her_codex_and_writes_nothing(monkeypatch, tmp_path, capsys):
    """2026-12-08 (München, on the node): `create step --of met --name
    met-described --dry-run` created her, half, and died on a read-only
    /corpora. A dry run prints her Codex and her id, and writes nothing."""
    import argparse
    import json
    from app.store import config
    from app.surfaces import louise
    from app.hold import collection as col
    codex, _ = _built(monkeypatch, "met")
    monkeypatch.setattr(config, "image_to_text_model", lambda: "d")
    monkeypatch.setattr(config, "VEGA_URL", "http://v")
    monkeypatch.setattr(config, "CHAT_URL", "http://m/v1")
    monkeypatch.setattr(sc, "build", lambda *a, **k: codex)
    monkeypatch.setattr(col, "create", lambda *a, **k: pytest.fail("a dry run created her"))
    a = argparse.Namespace(plugin="step", recipe=None, step_of="met", name="met-described",
                           dry_run=True, root=str(tmp_path), prompt_file=None)
    assert louise.cmd_create_step(a) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["step_of"] == json.loads(codex.canonical())["step_of"], "her Codex, printed"
    assert codex.collection_id in err and "nothing written" in err
    assert "is loaded where it is not, to read its run" in err, "the load it costs, said first"
    assert list(tmp_path.iterdir()) == []


def test_a_step_sister_of_origin_only_pictures_is_never_shared_and_a_looser_privacy_is_refused():
    """origin-only-content.md §6, Architecture's D1 (2026-12-11): what is made
    from pictures each node fetches for itself and never hands on is never
    shared either — RAGE decides it (`origin_only.derived_privacy`)."""
    import pytest
    from app.hold.codex import CodexError
    from tests.hold.test_origin_only import _v15
    src = cx.from_dict(_v15())
    run = SimpleNamespace(weights="sha256:" + "4" * 64,
                          engine=json.loads(src.canonical())["space"]["encoder"]["engine"])
    settings = sc.defaults()
    m = sc.method(run, config="sha256:" + "3" * 64, label="Q", set_id=read_set.set_id(),
                  precision=settings["precision"], settings=settings)
    her = cx.from_dict(sc.codex_dict(src, "2026-12", m, label="Q", nonce="0" * 32))
    cx.validate(her)
    assert her.privacy == "never-share"
    assert her.license.origin_only is None, "her readings are fetched from nowhere: no mark of her own"
    with pytest.raises(CodexError, match="never shared"):
        sc.codex_dict(src, "2026-12", m, label="Q", nonce="0" * 32, privacy="public")
    assert cx.from_dict(sc.codex_dict(_source(), "2026-11", m, label="Q", nonce="0" * 32)).privacy == \
        _source().privacy, "any other source: her privacy is her source's, as before"
