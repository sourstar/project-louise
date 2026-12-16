"""v520/engine/0060: the backend's Embedding embeds the request's Images (#96, the operator, 2026-12-13: "Add the image
embedding to each collection holding images", then "Run unattended"; docs/notes/figure-embeddings.md).

Held here: the series is the live engine-520-speech-vad62 plus one mail under LocalAI's policy that changes
grpc-server.cpp alone; the images follow the text as llama-server's /embeddings reads an OpenAI content array (a marker
per image, then process_mtmd_prompt with the load's init options); token ids, a pair, a model without a vision
projector and an unreadable image are refused; a request without Images takes the call it took before; nothing
private goes upstream; the engine's name. The CPU smoke run (byte-identical to llama-server's route) is recorded in
the mail and in v520/README.md."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
LIVE = PATCHES / "staged" / "engine-520-speech-vad62.series"
SERIES = PATCHES / "staged" / "engine-520-figures.series"
MAIL = "v520/engine/0060-feat-llama-cpp-Embedding-embeds-the-request-s-Images.patch"
FILE = "backend/cpp/llama-cpp/grpc-server.cpp"
NAME = "35b2f17b5952"
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")
BEFORE = ("        auto tokenized_prompts = tokenize_input_prompts(ctx_server.impl->vocab, ctx_server.impl->mctx, prompt, "
          "true, true LOCALAI_MTMD_INIT_OPT_ARG(ctx_server.impl->init_opt));")


def _lines(series: Path) -> list[str]:
    return [l for l in series.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]


def _mail() -> str:
    return (PATCHES / MAIL).read_text(encoding="utf-8")


def _diff() -> str:
    """The diff alone, without git's signature that ends the mail."""
    return _mail().split(f"diff --git a/{FILE} b/{FILE}\n", 1)[1].rsplit("\n-- \n", 1)[0]


def _added() -> str:
    body = _diff()
    return "\n".join(l[1:] for l in body.splitlines() if l.startswith("+") and not l.startswith("+++"))


def _removed() -> list[str]:
    body = _diff()
    return [l[1:] for l in body.splitlines() if l.startswith("-") and not l.startswith("---")]


def test_the_engine_is_the_live_engine_plus_one_mail_on_grpc_server_alone():
    assert _lines(SERIES) == _lines(LIVE) + [MAIL]
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", _mail()) == [FILE]
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-figures.series" in README


def test_the_mail_is_under_localai_s_policy_and_names_nothing_of_ours():
    text = _mail()
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Claude <noreply@anthropic.com>\n" in text
    assert "\nDate: Sun, 13 Dec 2026 " in text
    assert "\nSubject: [PATCH] feat(llama-cpp): Embedding embeds the request's Images\n" in text
    head = text[:text.index("\n---\n")]
    assert "Assisted-by: Claude Code" in head
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", head, re.MULTILINE | re.IGNORECASE)
    ours = head[head.index("\n\n"):].replace("Assisted-by: Claude Code", "") + _added()
    for word in PRIVATE:
        assert word not in ours, word
    assert text.isascii()


def test_images_follow_the_text_as_the_server_s_content_array_route_reads_them():
    code = _added()
    for said in (
            "std::vector<server_tokens> tokenized_prompts;",
            "if (request->images_size() > 0) {",
            "std::string with_media = prompt.get<std::string>();",
            "raw_buffer decoded = base64_decode(request->images(i));",
            "with_media += get_media_marker();",
            "tokenized_prompts.push_back(process_mtmd_prompt(ctx_server.impl->mctx, with_media, files",
            "LOCALAI_MTMD_INIT_OPT_ARG(ctx_server.impl->init_opt)));"):
        assert said in code, said
    # one marker per image, appended after the whole text, in the request's order
    loop = code[code.index("for (int i = 0; i < request->images_size(); i++) {"):]
    assert loop.index("files.push_back(std::move(decoded));") < loop.index("with_media += get_media_marker();")


def test_what_cannot_carry_images_is_refused_and_a_text_request_is_unchanged():
    code = _added()
    assert "if (request->embeddingtokens_size() > 0 || is_pair || !prompt.is_string()) {" in code
    assert "if (ctx_server.impl->mctx == nullptr || !mtmd_support_vision(ctx_server.impl->mctx)) {" in code
    assert code.count("grpc::StatusCode::INVALID_ARGUMENT") == 4
    for said in ("never after token ids or a text pair", "without a vision projector (mmproj)",
                 "an image is not base64", "an image could not be read: "):
        assert said in code, said
    # the one line replaced is the text path, kept as the else branch with the same arguments
    assert _removed() == [BEFORE]
    assert ("            tokenized_prompts = tokenize_input_prompts(ctx_server.impl->vocab, ctx_server.impl->mctx, "
            "prompt, true, true LOCALAI_MTMD_INIT_OPT_ARG(ctx_server.impl->init_opt));") in code


def test_the_mail_records_the_cpu_smoke_run():
    flat = " ".join(_mail()[:_mail().index("\n---\n")].split())
    assert "byte-identical to llama-server's /embeddings for the content array [text, image]" in flat
    assert "A request without Images is unchanged." in flat
