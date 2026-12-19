"""v520/engine/0059: nvidia/Nemotron-3.5-Rerank-1B on our engine (#89, the operator, 2026-12-13: "arrange the import
of the newer nemo reranker"; docs/notes/reranker-survey-2026-12.md, "The port").

Held here: the series is the live engine-520-speech-vad62 plus one mail under LocalAI's policy carrying one inner patch
(1057); the converter takes the checkpoint's class to pooling RANK over MEAN with its own template, writes
parse_special = false and refuses a checkpoint whose template or tokenizer no longer says why; the mistral3 model loads
the head as optional; the server tokenizes a rerank prompt as plain text only when the model says so; nothing private
goes upstream; the engine's name; the staged model entry runs on that engine with the live reranker's strict settings."""
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
LIVE = PATCHES / "staged" / "engine-520-speech-vad62.series"
SERIES = PATCHES / "staged" / "engine-520-nemo35-rerank.series"
MAIL = "v520/engine/0059-feat-llama-cpp-rank-with-nvidia-Nemotron-3.5-Rerank.patch"
INNER = "backend/cpp/llama-cpp/patches/1060-nemotron-3.5-rerank.patch"
NAME = "c8c02a914ce6"  # 2026-12-19, the one series: its inner patch renumbered (1053-1057 to 1056-1060), code unchanged; built as 9af7dde4f77e
YAML = ROOT / "deploy" / "vega" / "stage" / "models" / "louise-rerank-nemotron35-1b.yaml"
LIVE_YAML = ROOT / "deploy" / "vega" / "stage" / "models" / "louise-rerank-nemotron-1b.yaml"
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")
#: upstream's own signature for a converter's tensor hook (conversion/*.py): a type, not a name of ours
UPSTREAM_SIGNATURE = "def modify_tensors(self, data_torch: Tensor, name: str, bid: int | None):"
CONVERTER = "conversion/mistral3.py"
SERVER = "tools/server/server-common.cpp"


def _lines(series: Path) -> list[str]:
    text = series.read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l and not l.startswith("#")]


def _inner() -> str:
    """The inner patch file the mail adds, as it lands in LocalAI's tree."""
    blocks = [b for b in (PATCHES / MAIL).read_text(encoding="utf-8").split("\ndiff --git ")
              if b.startswith(f"a/{INNER} ") and "\nnew file mode" in b]
    assert len(blocks) == 1
    body = blocks[0].split("\n@@", 1)[1].split("\n", 1)[1]
    return "\n".join(l[1:] for l in body.split("\n") if l.startswith("+"))


def _section(inner: str, path: str) -> str:
    parts = re.split(r"(?m)^(?=diff --git a/)", inner)
    return next(p for p in parts if p.startswith(f"diff --git a/{path} "))


def _added(section: str) -> str:
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith("+") and not l.startswith("+++"))


def _yaml(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text[text.index("\n{") + 1:])


def test_the_engine_is_the_live_engine_plus_one_mail_with_one_inner_patch():
    assert _lines(SERIES) == _lines(LIVE) + [MAIL]
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", text) == [INNER]
    assert f"diff --git a/{INNER} b/{INNER}\nnew file mode" in text
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-nemo35-rerank.series" in README


def test_the_mail_is_under_localai_s_policy_and_names_nothing_of_ours():
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Claude <noreply@anthropic.com>\n" in text
    assert "\nSubject: [PATCH] feat(llama-cpp): rank with nvidia/Nemotron-3.5-Rerank-1B\n" in text
    head = text[:text.index("\n---\n")]
    assert "Assisted-by: Claude Code" in head
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", head, re.MULTILINE | re.IGNORECASE)
    # our own words: the message, the inner patch's description and the lines it adds (its context lines are
    # llama.cpp's and earlier patches')
    inner = _inner()
    ours = (head[head.index("\n\n"):].replace("Assisted-by: Claude Code", "") + inner[:inner.index("\ndiff --git ")]
            + "".join(_added(_section(inner, p)) for p in re.findall(r"(?m)^diff --git a/(\S+) ", inner)))
    assert ours.count(UPSTREAM_SIGNATURE) == 1
    ours = ours.replace(UPSTREAM_SIGNATURE, "")
    for word in PRIVATE:
        assert word not in ours, word
    # the U+200C the checks look for is written as an escape: the patch is ASCII
    assert inner.isascii()


def test_the_converter_takes_the_checkpoint_to_rank_over_mean_with_its_own_template():
    code = _added(_section(_inner(), CONVERTER))
    assert 'RERANK_ARCHS = ("Mistral3ForSequenceClassification", "Ministral3ForSequenceClassification")' in code
    for said in (
            'class Mistral3RerankNemotronModel(Mistral3EmbedNemotronModel):',
            'RERANK_TEMPLATE = "query: {query}\\n\\npassage: {document}"',
            # the tower's parameters without the embedding model's own pooling, then one raw logit over the mean
            "Mistral3Model.Ministral3Model.set_gguf_parameters(self)",
            "self.gguf_writer.add_pooling_type(gguf.PoolingType.RANK)",
            "self.gguf_writer.add_classifier_pooling_type(gguf.PoolingType.MEAN)",
            "if len(labels) != 1:",
            'self.gguf_writer.add_chat_template([{"name": "rerank", "template": self.RERANK_TEMPLATE}])',
            'self.gguf_writer.add_bool(gguf.Keys.Tokenizer.CHAT_TEMPLATE_N.format(name="rerank") + ".parse_special", False)',
            # the head
            'if name == "score.weight":',
            'yield (gguf.TENSOR_NAMES[gguf.MODEL_TENSOR.CLS_OUT] + ".weight", data_torch)',
            "elif self.hf_arch in RERANK_ARCHS:",
            "self.impl = Mistral3Model.Mistral3RerankNemotronModel(dir_model, *args, **kwargs)"):
        assert said in code, said
    # both class names are taken, by the converter and by the model map
    for name in ("Mistral3ForSequenceClassification", "Ministral3ForSequenceClassification"):
        assert f'    "{name}",' in code
        assert f'"{name}": "mistral3",' in _added(_section(_inner(), "conversion/__init__.py"))
    assert "MODEL_TENSOR.CLS_OUT," in _added(_section(_inner(), "gguf-py/gguf/constants.py"))


def test_the_converter_refuses_a_checkpoint_that_no_longer_says_why_its_texts_are_plain():
    code = _added(_section(_inner(), CONVERTER))
    for said in (
            'ZWNJ = "\\u200c"',
            # the template's pair and its escape
            "for needle in (\"'query: '\", \"'\\\\n\\\\npassage: '\", f\"replace('[', '[{self.ZWNJ}')\", "
            "f\"replace('<', '<{self.ZWNJ}')\"):",
            # the tokenizer undoes the escape before BPE, and the escape covers every control token
            'undo = [{"type": "Replace", "pattern": {"String": c + self.ZWNJ}, "content": c} for c in "[<"]',
            'if (tok.get("normalizer") or {}).get("normalizers") != undo:',
            'special = [t["content"] for t in tok.get("added_tokens", []) if not t["content"].startswith(("[", "<"))]',
            "self._check_plain_texts()"):
        assert said in code, said
    assert code.count("raise ValueError(") == 6


def test_the_model_loads_the_head_as_optional():
    code = _added(_section(_inner(), "src/models/mistral3.cpp"))
    assert ('cls_out   = create_tensor(tn(LLM_TENSOR_CLS_OUT, "weight"), {n_embd, hparams.n_cls_out}, '
            "TENSOR_NOT_REQUIRED);") in code
    assert 'cls_out_b = create_tensor(tn(LLM_TENSOR_CLS_OUT, "bias"),   {hparams.n_cls_out},         TENSOR_NOT_REQUIRED);' in code


def test_the_server_parses_control_tokens_unless_the_model_says_its_texts_are_plain():
    section = _section(_inner(), SERVER)
    code = _added(section)
    assert "static bool rerank_parse_special(const struct llama_model * model) {" in code
    assert ('llama_model_meta_val_str(model, "tokenizer.chat_template.rerank.parse_special", buf, sizeof(buf));'
            in code)
    # only an explicit false turns parsing off: a model without the key is unchanged
    assert 'return !(n >= 0 && std::string(buf) == "false");' in code
    assert ("-            server_tokens tokens = tokenize_input_subprompt(vocab, mctx, prompt, false, true, init_opt);\n"
            "+            server_tokens tokens = tokenize_input_subprompt(vocab, mctx, prompt, false, "
            "rerank_parse_special(model), init_opt);") in section
    assert re.findall(r"(?m)^-(?!--)", section) == ["-"]


def test_nothing_else_is_touched_and_the_description_says_what_it_does():
    inner = _inner()
    assert re.findall(r"(?m)^diff --git a/(\S+) ", inner) == [
        "conversion/__init__.py", CONVERTER, "gguf-py/gguf/constants.py", "src/models/mistral3.cpp", SERVER]
    flat = " ".join(inner.split())
    for said in ("tokenizer.chat_template.rerank.parse_special = false", "Models without the key are unchanged.",
                 "The vision tower is not converted.", "The inner patch applies with patch -p1 after 1052."):
        assert said in flat, said


def test_the_staged_entry_runs_on_that_engine_with_the_live_reranker_s_strict_settings():
    new, live = _yaml(YAML), _yaml(LIVE_YAML)
    assert new["name"] == "louise-rerank-nemotron35-1b" == YAML.stem
    # since 2026-12-19 on THE engine (deploy/localai/patches/series), which carries 0059, not on its own build
    one = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                         env=dict(os.environ, NAME_ONLY="1"), cwd=ROOT)
    assert one.returncode == 0 and MAIL in (PATCHES / "series").read_text(encoding="utf-8")
    assert new["backend"] == f"louise-sycl-f16-llama-cpp-{one.stdout.strip()}"
    assert new["parameters"]["model"] == "weights/nemotron-rerank/nemotron-3.5-rerank-1b-f16.gguf"
    # equal terms with 1b-v2: everything but the engine, the name and the weights is the live entry's
    for key in ("context_size", "embeddings", "env", "flash_attention", "gpu_layers", "mmap", "options",
                "reranking", "threads"):
        assert new[key] == live[key], key
    assert new["parameters"]["batch"] == live["parameters"]["batch"] and new["parameters"]["seed"] == 0
    assert new["env"]["GGML_SYCL_ENABLE_DNN"] == "0" and "parallel:1" in new["options"]
