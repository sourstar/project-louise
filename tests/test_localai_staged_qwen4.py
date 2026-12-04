"""Staged 0044: Qwen4 (qwen4_moe) on the upstream-chain candidate
(docs/notes/qwen4.md). Held here: the outer patch is a mail under LocalAI's
policy carrying the inner one only; the inner patch is upstream llama.cpp's
two commits, unchanged and with their authors; the series is engine-vision
plus 0044, and its name; the note's findings."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0044-llama-cpp-model-qwen4.patch"
KERNEL = STAGED / "0045-llama-cpp-sycl-top-k-mask.patch"
FA576 = STAGED / "0046-llama-cpp-sycl-fa-576-gqa-not-multiple-of-4.patch"
SERIES = STAGED / "engine-qwen4.series"
BASE = STAGED / "engine-vision.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
NAME = "405662ffa9d3"
INNER = "backend/cpp/llama-cpp/patches/0032-model-qwen4.patch"
TEXT = OUTER.read_text(encoding="utf-8")


def _inner() -> str:
    parts = re.split(r"(?m)^(?=diff --git a/)", TEXT[TEXT.index("\n---\n"):])
    files = {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}
    assert sorted(files) == [INNER], "the outer patch carries the inner one only"
    return "\n".join(line[1:] for line in files[INNER].splitlines()
                     if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)


def test_the_inner_patch_is_upstream_s_two_commits_with_their_authors():
    inner = _inner()
    mails = re.findall(r"(?m)^From ([0-9a-f]{40}) Mon Sep 17 00:00:00 2001$", inner)
    assert len(mails) == 2
    subjects = re.findall(r"(?m)^Subject: \[PATCH \d/2\] (.+)$", inner)
    assert subjects == ["qwen4exp : simplify the PLE conv graph (#33380)", "model: qwen4 (#33626)"]
    assert "From: Xuan-Son Nguyen <son@huggingface.co>" in inner
    touched = sorted(set(re.findall(r"(?m)^diff --git a/(\S+)", inner)))
    assert "src/models/qwen4exp.cpp" in touched and "src/llama-vocab.cpp" in touched
    assert "models/templates/Qwen4-35B-A3B.jinja" in touched


def test_the_candidate_is_engine_vision_plus_0044_0045_and_0046_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + OUTER.name, "staged/" + KERNEL.name, "staged/" + FA576.name]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    "74e7f446", "7dca4a8d", NAME, "GGML_OP_TOP_K_MASK", "llm_fused_op_top_k_mask_probe",
    "Qwen4Exp currently supports CUDA and ROCm only", "GGML_SYCL_DISABLE_TOP_K_MASK", "estimated, not measured", "All tests passed!",
    "**38/38 OK**", "fused top-k mask: supported",
])
def test_the_note_says_what_is_staged_and_what_the_kernel_would_buy(said):
    assert said in NOTE, said


def _kernel_inner() -> str:
    text = KERNEL.read_text(encoding="utf-8")
    message = text[:text.index("\n---\n")]
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    parts = re.split(r"(?m)^(?=diff --git a/)", text[text.index("\n---\n"):])
    files = {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}
    assert sorted(files) == ["backend/cpp/llama-cpp/patches/0033-sycl-top-k-mask.patch"]
    body = next(iter(files.values()))
    return "\n".join(l[1:] for l in body.splitlines() if l.startswith("+") and not l.startswith("+++ b/backend/")) + "\n"


def test_the_kernel_is_a_port_of_cuda_s_with_its_switch_and_its_case():
    inner = _kernel_inner()
    touched = sorted(set(re.findall(r"(?m)^diff --git a/(\S+)", inner)))
    assert touched == ["ggml/src/ggml-sycl/backend.hpp", "ggml/src/ggml-sycl/common.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp",
                       "ggml/src/ggml-sycl/top-k-mask.cpp", "ggml/src/ggml-sycl/top-k-mask.hpp"]
    added = "\n".join(l[1:] for l in inner.splitlines() if l.startswith("+") and not l.startswith("+++ "))
    assert "case GGML_OP_TOP_K_MASK:\n            ggml_sycl_top_k_mask(ctx, dst);" in added, "dispatched"
    assert "return !g_ggml_sycl_disable_top_k_mask &&" in added, "the switch reports it unsupported"
    assert 'ggml_sycl_get_env("GGML_SYCL_DISABLE_TOP_K_MASK", 0)' in added
    assert "sycl::group_barrier(item.get_group());" in added, "the fill is seen before a kept cell is written"
    assert "TOP_K_MASK 38/38 against the CPU" in inner


def test_0046_reports_mla_576_at_a_gqa_ratio_the_tile_kernel_lacks_unsupported_as_cuda_does():
    """The B70's card check 1a (2026-12-04): test-backend-ops FLASH_ATTN_EXT aborted
    at fattn-tile.hpp:1228 on 576/512 at a GQA ratio of 2 or 3 (#33045's cases).
    The fix is in the selection only, as CUDA's: one file, one condition."""
    text = FA576.read_text(encoding="utf-8")
    message = text[:text.index("\n---\n")]
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    parts = re.split(r"(?m)^(?=diff --git a/)", text[text.index("\n---\n"):])
    files = {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}
    assert sorted(files) == ["backend/cpp/llama-cpp/patches/0034-sycl-fa-576-gqa-not-multiple-of-4.patch"]
    inner = "\n".join(l[1:] for l in next(iter(files.values())).splitlines()
                      if l.startswith("+") and not l.startswith("+++ b/backend/")) + "\n"
    assert re.findall(r"(?m)^diff --git a/(\S+)", inner) == ["ggml/src/ggml-sycl/fattn.cpp"]
    diff = inner[inner.index("\ndiff --git "):].splitlines()
    added = [l[1:].strip() for l in diff if l.startswith("+") and not l.startswith("+++ ")]
    removed = [l[1:].strip() for l in diff if l.startswith("-") and not l.startswith("--- ")]
    assert removed == ["if (!gqa_opt_applies) {"]
    assert "if (!gqa_opt_applies || gqa_ratio % 4 != 0) {" in added
    assert "#33045" in inner and "fattn-tile.hpp:1228" in inner
