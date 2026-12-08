"""Qwen4-35B-A3B's two chat arms (the operator, 2026-12-04: "1 as default and prepare 2 for speed comparison";
docs/notes/qwen4.md).

Held here: both arms are the 35B's own file but for their name and their weights file; arm 1's install pins
bartowski's Q4_K_M to one Hub commit with its sha256; arm 2's inputs are pinned at the same commit; the tool's
pattern takes exactly the 160 hyper-connection tensors bartowski's own tensor list holds at Q8_0, and nothing else;
BF16 -> F16 is exact in F16's normal range and refuses a value over it; and, where gguf-py can be imported
(installed, or a llama.cpp checkout's gguf-py named by LLAMA_GGUF_PY), the tool run end to end on two small GGUFs:
every metadata key and every other tensor's bytes kept, the hc tensors at F16 with the BF16 source's values."""
import http.client
import importlib
import io
import json
import os
import re
import sys
import urllib.error
from pathlib import Path

import numpy as np
import pytest

from tools import qwen4_hc16 as hc

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "deploy" / "vega" / "stage" / "models"
INSTALL = ROOT / "deploy" / "vega" / "stage" / "gallery" / "louise-chat-qwen4-35b-a3b.json"
INPUTS = ROOT / "deploy" / "vega" / "stage" / "quant" / "qwen4-hc16.json"
TYPES = ROOT / "tests" / "fixtures" / "qwen4" / "bartowski-Qwen4-35B-A3B-Q4_K_M.tensor-types.txt"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
COMMIT = "33a60f7aedffa60a622991c2356900ca24506920"


def _read(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):])


THE_35B = _read(MODELS / "louise-chat-qwen3.6-35b-a3b.yaml")
ARM1 = _read(MODELS / "louise-chat-qwen4-35b-a3b.yaml")
ARM2 = _read(MODELS / "louise-chat-qwen4-35b-a3b-hc16.yaml")
ARM3 = _read(MODELS / "louise-chat-qwen4-35b-a3b-mtp.yaml")
TABLE_IN_RAM = "--lazy-mode:off"


@pytest.mark.parametrize(("arm", "name", "file"), [
    (ARM1, "louise-chat-qwen4-35b-a3b", "Qwen4-35B-A3B-Q4_K_M.gguf"),
    (ARM2, "louise-chat-qwen4-35b-a3b-hc16", "Qwen4-35B-A3B-Q4_K_M-hc16.gguf"),
])
def test_each_arm_is_the_35b_s_file_but_for_its_name_and_weights(arm, name, file):
    assert arm["name"] == name
    assert arm["parameters"]["model"] == "llama-cpp/models/Qwen4-35B-A3B-GGUF/" + file
    rest = lambda a: {**{k: v for k, v in a.items()
                         if k not in ("name", "parameters", "reasoning_effort", "reasoning", "options")},
                      "parameters": {k: v for k, v in a["parameters"].items() if k != "model"}}
    assert rest(arm) == rest(THE_35B)
    assert arm["options"] == THE_35B["options"] + [TABLE_IN_RAM], "and the flag that holds Qwen4's table in RAM"
    assert (THE_35B["reasoning_effort"], arm["reasoning_effort"]) == ("none", "off"), "each template's word for no thinking"
    assert ("reasoning" not in THE_35B, arm["reasoning"]) == (True, {"disable": True}), \
        "LocalAI turns the 35B's \"none\" into its own disable; Qwen4's \"off\" it does not, so the file says it"
    assert arm["concurrency_groups"] == ["louise-large-chat"] and arm["chat_template_kwargs"] == {"enable_thinking": False}


TEMPLATE = (ROOT / "tests" / "fixtures" / "qwen4" / "chat_template.jinja").read_text(encoding="utf-8")


def _render(**kwargs) -> str:
    """Qwen4's chat template, as the pinned file carries it, rendered for one question: jinja2's sandbox, with the
    `generation` block (HF's assistant mask) rendering its body, as llama.cpp's engine does."""
    from jinja2 import nodes
    from jinja2.ext import Extension
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    class Generation(Extension):
        tags = frozenset({"generation"})

        def parse(self, parser):
            lineno = next(parser.stream).lineno
            body = parser.parse_statements(("name:endgeneration",), drop_needle=True)
            return nodes.CallBlock(self.call_method("_body"), [], [], body).set_lineno(lineno)

        def _body(self, caller):
            return caller()

    def raise_exception(message):
        raise ValueError(message)

    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True,
                                        extensions=[Generation, "jinja2.ext.loopcontrols"])
    env.globals["raise_exception"] = raise_exception
    return env.from_string(TEMPLATE).render(messages=[{"role": "user", "content": "q"}], add_generation_prompt=True,
                                            **kwargs)


@pytest.mark.parametrize("arm", [ARM1, ARM2, ARM3], ids=["arm1", "arm2", "arm3"])
def test_each_arm_s_thinking_settings_are_words_qwen4_s_template_takes_and_turn_thinking_off(arm):
    """The node's first run: HTTP 500, "Unexpected reasoning effort none. Supported efforts are xhigh, high, low and
    off" - the 35B's `none` copied into Qwen4's files. Qwen4's word for no thinking is "off": an empty think block."""
    prompt = _render(**arm["chat_template_kwargs"], reasoning_effort=arm["reasoning_effort"])
    assert prompt.endswith("<|im_start|>assistant\n<think></think>")
    with pytest.raises(ValueError, match="Unexpected reasoning effort none"):
        _render(enable_thinking=False, reasoning_effort="none")
    assert _render(enable_thinking=False) == prompt, "the same as leaving the effort out"


@pytest.mark.parametrize("arm", [ARM1, ARM2, ARM3], ids=["arm1", "arm2", "arm3"])
def test_qwen4_s_n_gram_table_is_held_in_host_ram_by_upstream_s_own_flag(arm):
    """The operator, 2026-12-05: "Load it into RAM, our file (14 GB)". llama.cpp's default (`-lzm auto`) reads a
    marked tensor over 4 GiB from disk on demand; `off` keeps it resident (R2: prefill 938 -> 1126 t/s, decode
    77.5 -> 80.3). LocalAI v5.0.1 has no option of its own for it (master's `lazy_mode` is later, and v5.0.1 drops
    an option it does not know without a word), but forwards any option whose name starts with '-' to llama.cpp's
    parser, the value after the first ':' as its argument: `--lazy-mode off`."""
    lazy = [o for o in arm["options"] if "lazy" in o or o.split(":", 1)[0] == "-lzm"]
    assert lazy == [TABLE_IN_RAM]
    flag, value = TABLE_IN_RAM.split(":", 1)
    assert flag.startswith("-") and (flag, value) == ("--lazy-mode", "off")
    assert not [o for o in THE_35B["options"] if "lazy" in o], "the 35B has no such table"


DESCRIBER = _read(MODELS / "louise-describe-qwen4-35b-a3b.yaml")


def _localai_kwargs(model: dict, *, supports_thinking: bool = True) -> dict:
    """The chat_template_kwargs LocalAI v4.11.0 (the node's) sends the template for a request that names no thinking
    setting of its own, as the describer's never does. Its steps, in its own order:
    - core/http/middleware/request.go: `ApplyReasoningEffort(model's reasoning_effort)`: "none" sets
      `reasoning.disable`; minimal/low/medium/high clear it unless the file set it; any other word ("off") leaves it.
    - core/config/gguf.go `applyDetectedThinkingConfig`: a still-unset `reasoning.disable` becomes
      `not SupportsThinking`, which the backend reads from the template: Qwen4's supports thinking.
    - core/backend/options.go: metadata `enable_thinking` from `reasoning.disable`, `reasoning_effort` as is.
    - core/config/model_config.go `ResolveChatTemplateKwargs`: the file's chat_template_kwargs, then the metadata
      OVER them, "true"/"false" made booleans."""
    disable = (model.get("reasoning") or {}).get("disable")
    effort = model.get("reasoning_effort", "")
    if effort.lower() == "none":
        disable = True
    elif effort.lower() in ("minimal", "low", "medium", "high") and not disable:
        disable = False
    if disable is None:
        disable = not supports_thinking
    meta = {"enable_thinking": "false" if disable else "true"}
    if effort:
        meta["reasoning_effort"] = effort
    coerce = {"true": True, "false": False}
    return {**model.get("chat_template_kwargs", {}), **{k: coerce.get(v, v) for k, v in meta.items()}}


@pytest.mark.parametrize("model", [ARM1, ARM2, ARM3, DESCRIBER], ids=["arm1", "arm2", "arm3", "describer"])
def test_each_qwen4_file_turns_thinking_off_through_localai_as_the_node_runs_it(model):
    """The node, 2026-12-06 (München, describe-ten-1206): every describer request HTTP 500, the template's "Conflicting
    thinking settings: enable_thinking=true with reasoning_effort=off". The file's own `enable_thinking: false` never
    reached the template: LocalAI's probe set thinking on, and its metadata goes over the file's kwargs. The template
    test above rendered the file's kwargs alone and could not see it."""
    kwargs = _localai_kwargs(model)
    assert kwargs["enable_thinking"] is False and kwargs["reasoning_effort"] == "off"
    assert _render(**kwargs).endswith("<|im_start|>assistant\n<think></think>")
    shipped = {k: v for k, v in model.items() if k != "reasoning"}     # the files as they were until 2026-12-06
    with pytest.raises(ValueError, match="Conflicting thinking settings: enable_thinking=true with reasoning_effort=off"):
        _render(**_localai_kwargs(shipped))


def test_the_35b_s_none_still_turns_its_thinking_off_through_localai():
    """"none" is the one word LocalAI turns into its own disable, which is why the 35B never needed the line."""
    assert _localai_kwargs(THE_35B)["enable_thinking"] is False


def test_arm_3_is_arm_1_with_its_own_mtp_head_and_no_draft_file():
    assert ARM3["name"] == "louise-chat-qwen4-35b-a3b-mtp"
    assert ARM3["options"] == ARM1["options"] + ["spec_type:draft-mtp"]
    assert ARM3["draft_model"] == "", "the MTP block is in arm 1's file: llama.cpp drafts on the main model's weights"
    assert {k: v for k, v in ARM3.items() if k not in ("name", "options")} == \
           {k: v for k, v in ARM1.items() if k not in ("name", "options")}


def test_arm_1_s_install_pins_bartowski_s_file_and_loads_exactly_it():
    body = json.loads(INSTALL.read_text(encoding="utf-8"))
    (f,) = body["files"]
    assert f["uri"] == f"https://huggingface.co/bartowski/Qwen4-35B-A3B-GGUF/resolve/{COMMIT}/Qwen4-35B-A3B-Q4_K_M.gguf"
    assert f["sha256"] == "e460b427a02773d2efb8f7c267460763333991ef46fb7e6db632894f7a2da3e7"
    assert f["filename"] == ARM1["parameters"]["model"]
    assert body["overrides"] == {k: v for k, v in ARM1.items() if k != "name"}


def test_arm_2_s_inputs_are_pinned_at_the_same_commit():
    body = json.loads(INPUTS.read_text(encoding="utf-8"))
    assert body["commit"] == COMMIT and body["base"]["filename"] == ARM1["parameters"]["model"]
    assert body["out"] == ARM2["parameters"]["model"]
    assert [b["uri"].rsplit("-", 3)[-3:] for b in body["bf16"]] == [
        [f"0000{i}", "of", "00004.gguf"] for i in range(1, 5)]
    assert all(f"/resolve/{COMMIT}/" in b["uri"] and re.fullmatch(r"[0-9a-f]{64}", b["sha256"]) for b in body["bf16"])


HEADER = TYPES.with_name("bartowski-Qwen4-35B-A3B-Q4_K_M.tensors.tsv")


def _header() -> list[tuple[str, str, str]]:
    return [tuple(line.split("\t")) for line in HEADER.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")]


def test_the_swap_takes_exactly_the_160_hc_matrices_the_pinned_file_holds_at_q8_0():
    """Read on the pinned file's own header, not on bartowski's recipe: the recipe's `^blk\\.40\\.=q4_0` and the
    1-D norms it leaves at F32 by default were missed by a first count, and the node's run refused (246, not 160)."""
    header = _header()
    assert len(header) == 912
    types = {n: t for n, t, _ in header}
    taken = hc.to_swap((n, t) for n, t, _ in header)
    assert len(taken) == hc.HC_COUNT == 160
    assert {types[n] for n in taken} == {"Q8_0"}
    assert {int(n.split(".")[1]) for n in taken} == set(range(40)), "the 40 layers; not the MTP block, blk.40"
    assert {n.split(".")[2] for n in taken} == {"hc_attn_up", "hc_attn_down_inject", "hc_ffn_up", "hc_ffn_down_inject"}
    left = sorted(n for n, _, _ in header if hc.HC.match(n) and n not in taken)
    assert len(left) == 86
    assert {types[n] for n in left if n.split(".")[2].endswith("_norm")} == {"F32"}, "82 norms stay F32"
    assert {types[n] for n in left if not n.split(".")[2].endswith("_norm")} == {"Q4_0"}
    assert {n.split(".")[1] for n in left if types[n] == "Q4_0"} == {"40"}, "the MTP block's, as bartowski made them"


def test_the_header_fixture_is_the_one_bartowski_s_recipe_describes():
    recipe = TYPES.read_text(encoding="utf-8").split()
    exact = {p[1:-1].replace("\\.", "."): t for p, t in (i.rsplit("=", 1) for i in recipe)
             if p.startswith("^") and p.endswith("$")}
    types = {n: t for n, t, _ in _header()}
    assert all(types[n].lower() == t for n, t in exact.items() if n in types)
    assert {n for n in exact if hc.HC.match(n)} == set(hc.to_swap(types.items()))


def test_bf16_to_f16_is_exact_in_f16_s_normal_range_and_refuses_over_it():
    vals = np.array([0.0, 1.0, -2.5, 1e-3, 3.0e4, hc.F16_MIN_NORMAL, -0.123456], dtype=np.float32)
    raw = (vals.view(np.uint32) >> 16).astype(np.uint16)          # truncated to BF16
    bf16_vals = (raw.astype(np.uint32) << 16).view(np.float32)
    f16, max_abs, inexact = hc.bf16_to_f16(raw)
    assert inexact == 0 and np.array_equal(f16.astype(np.float32), bf16_vals)
    assert max_abs == pytest.approx(float(np.max(np.abs(bf16_vals))))
    tiny = (np.array([1e-9], dtype=np.float32).view(np.uint32) >> 16).astype(np.uint16)
    assert hc.bf16_to_f16(tiny)[2] == 1, "under F16's range: counted"
    huge = (np.array([1e6], dtype=np.float32).view(np.uint32) >> 16).astype(np.uint16)
    with pytest.raises(ValueError, match="over F16's range"):
        hc.bf16_to_f16(huge)


def _gguf():
    path = os.environ.get("LLAMA_GGUF_PY")
    if path:
        sys.path.insert(0, path)
    try:
        return importlib.import_module("gguf")
    except ImportError:
        return None


GGUF = _gguf()


@pytest.mark.skipif(GGUF is None, reason="gguf-py not importable (install gguf, or set LLAMA_GGUF_PY)")
def test_the_tool_end_to_end_keeps_every_key_and_byte_but_the_hc_tensors(tmp_path):
    g = GGUF
    rng = np.random.default_rng(0)
    names = ["token_embd.weight", "blk.0.attn_qkv_gate.weight", "blk.0.hc_attn_up.weight", "blk.0.hc_ffn_up.weight",
             "blk.0.hc_attn_norm.weight", "blk.1.hc_attn_down_inject.weight", "blk.1.ffn_up_shexp.weight",
             "blk.2.hc_attn_up.weight"]
    weights = {n: (rng.standard_normal((64,) if n.endswith("_norm.weight") else (8, 64)) * 0.05).astype(np.float32)
               for n in names}
    kept = {"blk.0.hc_attn_norm.weight": g.GGMLQuantizationType.F32,     # a norm: F32 in both, stays F32
            "blk.2.hc_attn_up.weight": g.GGMLQuantizationType.Q4_0}       # as the MTP block's: not at Q8_0, kept

    def write(path, typ_of):
        w = g.GGUFWriter(path, arch="qwen4exp")
        w.add_block_count(2)
        w.add_string("general.name", "tiny")
        for n in names:
            t = typ_of(n)
            if t == g.GGMLQuantizationType.F32:
                w.add_tensor(n, weights[n])
            else:
                w.add_tensor(n, g.quants.quantize(weights[n], t), raw_dtype=t)
        w.write_header_to_file()
        w.write_kv_data_to_file()
        w.write_tensors_to_file()
        w.close()

    base, src, out = tmp_path / "base.gguf", tmp_path / "bf16.gguf", tmp_path / "out.gguf"
    write(base, lambda n: kept[n] if n in kept else (     # F32 is 0: not `or`
        g.GGMLQuantizationType.Q8_0 if hc.HC.match(n) or n.endswith("gate.weight") else g.GGMLQuantizationType.F32))
    write(src, lambda n: g.GGMLQuantizationType.F32 if n.endswith("_norm.weight") else g.GGMLQuantizationType.BF16)
    assert hc.main([str(base), str(out), "--bf16", str(src), "--expected", "3"]) == 0

    b, o, s = g.GGUFReader(base), g.GGUFReader(out), g.GGUFReader(src)
    assert {k: f.contents() for k, f in b.fields.items() if not k.startswith("GGUF.")} == \
           {k: f.contents() for k, f in o.fields.items() if not k.startswith("GGUF.")}
    bt, ot, st = ({t.name: t for t in r.tensors} for r in (b, o, s))
    assert list(bt) == list(ot), "the same tensors in the same order"
    for n in names:
        if hc.HC.match(n) and n not in kept:
            assert ot[n].tensor_type == g.GGMLQuantizationType.F16
            want = g.quants.dequantize(st[n].data, g.GGMLQuantizationType.BF16)
            assert np.array_equal(np.asarray(ot[n].data, dtype=np.float32), want)
        else:
            assert ot[n].tensor_type == bt[n].tensor_type
            assert bytes(ot[n].data) == bytes(bt[n].data), f"{n}: the base's bytes"
    manifest = json.loads(Path(str(out) + ".json").read_text(encoding="utf-8"))
    assert len(manifest["swapped"]) == 3 and manifest["inexact"] == 0


@pytest.mark.parametrize("said", [
    "1 as default and prepare 2 for speed comparison", "33a60f7aedffa60a622991c2356900ca24506920",
    "louise-chat-qwen4-35b-a3b-hc16", "tools/qwen4_hc16.py", "about 1.1 GB",
    "tools/measure/chat_speed_ab.py", "keep them busy for 5 min",
    "Load it into RAM, our file (14 GB)", "`--lazy-mode:off`", "On the node there is no mmap.",
    "`sycl::malloc_host`, pinned", "which the kernel cannot reclaim under pressure",
    # held on the node (a reload was needed) and measured there without mmap
    "only at start, on a gallery install or on that call", "MemAvailable fell by 11.2 GB",
    "prefill 1118 ± 14 (+57 %), decode 85.25 ± 0.09 (+6.6 %)",
])
def test_the_note_says_the_two_arms_and_how_arm_2_is_made(said):
    assert said in NOTE, said


@pytest.mark.skipif(GGUF is None, reason="gguf-py not importable (install gguf, or set LLAMA_GGUF_PY)")
def test_the_remote_source_fetches_only_the_header_and_the_hc_tensors(tmp_path, monkeypatch):
    """--bf16-url: a sparse file with the shard's header and its hc tensors' bytes, every other byte a hole."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    g = GGUF
    rng = np.random.default_rng(1)
    names = ["blk.0.attn_qkv_gate.weight", "blk.0.hc_attn_up.weight", "blk.0.ffn_up_exps.weight"]
    src = tmp_path / "bf16.gguf"
    w = g.GGUFWriter(src, arch="qwen4exp")
    for n in names:
        w.add_tensor(n, g.quants.quantize((rng.standard_normal((16, 256)) * 0.1).astype(np.float32),
                                          g.GGMLQuantizationType.BF16), raw_dtype=g.GGMLQuantizationType.BF16)
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()
    blob = src.read_bytes()
    want = {t.name: t for t in g.GGUFReader(src).tensors}
    t = want["blk.0.hc_attn_up.weight"]
    half = t.n_bytes // 2
    served: list[tuple[int, int]] = []
    dropped: list[int] = []

    class Ranges(BaseHTTPRequestHandler):
        def do_HEAD(self):                               # http.server's name
            self.send_response(200)
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()

        def do_GET(self):
            a, b = (int(x) for x in self.headers["Range"].removeprefix("bytes=").split("-"))
            served.append((a, b + 1))
            self.send_response(206)
            self.send_header("Content-Length", str(b + 1 - a))
            self.end_headers()
            if a == t.data_offset and not dropped:       # the CDN's drop: half the answer, then the connection goes
                dropped.append(a)
                self.wfile.write(blob[a:a + half])
                self.close_connection = True
                return
            self.wfile.write(blob[a:b + 1])

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Ranges)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(hc, "_sleep", lambda s: None)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/bf16.gguf"
        reader = hc.remote_reader(g, url, tmp_path / "cache", hc.HC, head=256)   # grown until it parses
    finally:
        server.shutdown()
    got = {t.name: t for t in reader.tensors}
    assert bytes(got["blk.0.hc_attn_up.weight"].data) == bytes(want["blk.0.hc_attn_up.weight"].data)
    assert not any(bytes(got["blk.0.ffn_up_exps.weight"].data)), "a tensor not wanted is a hole: zeros"
    fetched = sum(b - a for a, b in served)
    assert fetched < len(blob), "less than the whole file was fetched"
    end = t.data_offset + t.n_bytes
    assert dropped and (t.data_offset, end) in served and (t.data_offset + half, end) in served, \
        "the dropped answer asked again from its first missing byte"
    assert (tmp_path / "cache" / "bf16.gguf.fetched").exists()


class _Answer(io.BytesIO):
    status = 206


class _Dropping(_Answer):
    """An answer whose connection drops once its bytes are read: what Hugging Face's CDN did to a 64 MB range."""

    def read(self, n=-1):
        chunk = super().read(n)
        if not chunk:
            raise http.client.IncompleteRead(b"", 1)
        return chunk


def _fake(blob, script, calls):
    """`_open_range`'s stand-in: each request takes the next behaviour of `script`; the whole answer after it."""
    def open_range(url, a, b):
        calls.append((a, b))
        how = script.pop(0) if script else "whole"
        if how == "refuse":
            raise hc.RangeRefused(f"{url}: HTTP 200 for a range, not 206")
        if how == "404":
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if how == "reset":
            raise ConnectionResetError("reset by peer")
        if how == "short":
            return _Answer(blob[a:a + (b - a) // 2])
        if how == "incomplete":
            return _Dropping(blob[a:a + (b - a) // 3])
        return _Answer(blob[a:b])
    return open_range


BLOB = bytes((i * 7) % 251 for i in range(10_000))


def _piece(tmp_path, monkeypatch, script, start, end, **kw):
    calls, slept = [], []
    monkeypatch.setattr(hc, "_open_range", _fake(BLOB, script, calls))
    monkeypatch.setattr(hc, "_sleep", slept.append)
    path = tmp_path / "f"
    path.write_bytes(bytes(len(BLOB)))
    fd = os.open(path, os.O_RDWR)
    try:
        hc.fetch_piece("u", fd, start, end, **kw)
    finally:
        os.close(fd)
        got = path.read_bytes()
    return got, calls, slept


def test_a_dropped_answer_is_asked_again_from_its_first_missing_byte(tmp_path, monkeypatch):
    got, calls, slept = _piece(tmp_path, monkeypatch, ["short", "incomplete", "reset", "whole"], 1000, 9000)
    assert got[1000:9000] == BLOB[1000:9000] and not any(got[:1000]) and not any(got[9000:])
    assert calls == [(1000, 9000), (5000, 9000), (6333, 9000), (6333, 9000)]
    assert slept == [1.0, 1.0, 2.0], "a try that wrote something starts the count again"


def test_a_piece_that_writes_nothing_in_six_tries_fails_and_a_refusal_fails_at_once(tmp_path, monkeypatch):
    with pytest.raises(OSError, match="nothing written in 6 tries in a row .*ConnectionResetError"):
        _piece(tmp_path, monkeypatch, ["reset"] * 10, 0, 100)
    for final in ("refuse", "404"):
        calls: list = []
        monkeypatch.setattr(hc, "_open_range", _fake(BLOB, [final], calls))
        fd = os.open(tmp_path / "f", os.O_RDWR)
        try:
            with pytest.raises(OSError):
                hc.fetch_piece("u", fd, 0, 100)
        finally:
            os.close(fd)
        assert len(calls) == 1, f"{final}: another try cannot help"


def test_a_rerun_asks_only_for_the_pieces_not_yet_on_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(hc, "PIECE", 1000)
    monkeypatch.setattr(hc, "_sleep", lambda s: None)
    path = tmp_path / "shard.gguf"

    def run(script_for, ranges, url="u"):
        calls: list = []

        def open_range(u, a, b):
            calls.append((a, b))
            if script_for(a):
                raise hc.RangeRefused("refused")
            return _Answer(BLOB[a:b])
        monkeypatch.setattr(hc, "_open_range", open_range)
        ledger = hc.Ledger(path, url, len(BLOB))
        fd = os.open(path, os.O_RDWR)
        try:
            hc.fetch(url, fd, ledger, ranges, workers=3)
        finally:
            os.close(fd)
        return set(calls)

    with pytest.raises(hc.RangeRefused):
        run(lambda a: a == 3000, [(0, 5000)])
    assert path.stat().st_size == len(BLOB)
    with open(Path(str(path) + ".pieces"), "a", encoding="utf-8") as f:
        f.write("6000 70")                                   # a line the crash cut short
    assert run(lambda a: False, [(0, 7000)]) == {(3000, 4000), (5000, 6000), (6000, 7000)}
    assert path.read_bytes()[:7000] == BLOB[:7000]
    assert run(lambda a: False, [(0, 7000)]) == set(), "every piece on disk: nothing asked"
    assert run(lambda a: False, [(0, 1000)], url="another") == {(0, 1000)}, "another URL starts again"
    assert not any(path.read_bytes()[1000:])
