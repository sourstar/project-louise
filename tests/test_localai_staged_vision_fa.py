"""Staged 0040: a vision tower's flash attention on XMX, llama.cpp #19543
(docs/notes/vision-encoder-sycl.md).

Held here: the dispatch sends an encoder's attention (no mask, GQA ratio 1,
F16, prefill-sized on both sides) to the MKL pipeline and leaves every masked
shape's condition as it was; the eval cases for that shape; the candidate is
engine-bounded plus 0040, and its name; the note's card checks."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0040-llama-cpp-sycl-fa-encoder-on-mkl.patch"
SERIES = STAGED / "engine-vision.series"
BASE = STAGED / "engine-bounded.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "vision-encoder-sycl.md").read_text(encoding="utf-8").split())
NAME = "54eb61d89066"
INNER = "backend/cpp/llama-cpp/patches/0030-sycl-fa-encoder-on-mkl.patch"
#: the live engine's out-of-memory fix carried onto this chain (test_localai_staged_memory_refusal.py)
CARRIED = "0042-llama-cpp-sycl-out-of-memory-is-a-refusal-upstream.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(line[1:] for line in section.splitlines() if line.startswith("+") and not line.startswith("+++ "))


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.M)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.M | re.I)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"


def test_an_encoder_s_attention_takes_mkl_and_every_masked_shape_keeps_its_condition():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/fattn.cpp", "tests/test-backend-ops.cpp"]
    fattn = INNER_FILES["ggml/src/ggml-sycl/fattn.cpp"]
    added = " ".join(_added(fattn).split())
    assert ("const bool encoder_shape = !mask && gqa_ratio == 1 && Q->ne[0] == V->ne[0] && Q->ne[0] % 8 == 0 && "
            "Q->ne[0] <= 512 && Q->ne[1] >= 1024 && K->ne[1] >= 1024 && "
            "K->type == GGML_TYPE_F16 && V->type == GGML_TYPE_F16;") in added
    # the masked branch is the condition it was, Q->ne[1] >= 32 included
    assert ("((mask && gqa_ratio >= 2 && (standard_shape || glm_mla_shape) && Q->ne[1] >= 32) || "
            "encoder_shape)") in added
    removed = [l[1:] for l in fattn.splitlines() if l.startswith("-") and not l.startswith("--- ")]
    assert len(removed) == 3, "only the one condition is rewritten"
    assert "g_ggml_sycl_enable_mkl_fa == 1" in added, "GGML_SYCL_ENABLE_MKL_FA=0 still forces TILE"


def test_the_shape_has_eval_cases_against_the_cpu():
    cases = _added(INNER_FILES["tests/test-backend-ops.cpp"])
    assert "for (int64_t hs : { 40, 72, 80, 128 })" in cases
    assert "test_flash_attn_ext(hs, hs, 4, {1, 1}, 1100, 1030, false, false" in cases
    assert "test_flash_attn_ext(72, 72, 2, {1, 1}, 8300, 1024, false, false" in cases   # across the KV chunk


def test_the_candidate_is_engine_bounded_plus_0040_and_0042_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + OUTER.name, "staged/" + CARRIED]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    "#19543", "graph splits = 1", "16,384 patches", "TILE, the only one left", NAME,
    "Nothing with a mask changes kernel", "Before it goes live, on the B70",
    "test-backend-ops perf -o FLASH_ATTN_EXT -b SYCL0", "Invariant 12", "neither in the patch",
])
def test_the_note_says_what_was_found_and_what_the_card_checks(said):
    assert said in NOTE, said
