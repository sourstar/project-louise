"""Staged 0051: SYCL's ADD, SUB, MUL and DIV are offered only for the type
combinations their kernel runs, and F16 with F32 into F32 is one of them, as
CUDA's (docs/notes/qwen4.md, "The ADD abort").

Candidate a0e316bb4c8f's card pass: test-backend-ops -o ADD aborted at
binbcast.cpp:319 ("unsupported types") on the ggml_add_cast case upstream
added on 2026-11-25 (ggml-org/llama.cpp#32582), and every ADD case after it,
0048's expert-sum chains among them, went unchecked. supports_op said yes to
any types. Held here: the outer patch is a mail under LocalAI's policy
carrying the inner one only; the kernel gains CUDA's branch; supports_op
answers with the kernel's own list, which the fusions' type checks stay
inside; the series and the note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0051-llama-cpp-sycl-bin-bcast-types.patch"
SERIES = STAGED / "engine-qwen4-launches.series"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0039-sycl-bin-bcast-types.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _lines(section: str, sign: str) -> str:
    skip = sign * 3 + " "
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith(sign) and not l.startswith(skip))


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)
HPP = _lines(INNER_FILES["ggml/src/ggml-sycl/binbcast.hpp"], "+")
CPP = _lines(INNER_FILES["ggml/src/ggml-sycl/binbcast.cpp"], "+")
SYCL_ADDED = _lines(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"], "+")
SYCL_REMOVED = _lines(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"], "-")


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"
    assert "(patches/0039-sycl-bin-bcast-types.patch), after 0038." in message


def test_the_inner_patch_touches_the_binary_ops_and_their_supports_op_only():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/binbcast.cpp", "ggml/src/ggml-sycl/binbcast.hpp",
                                   "ggml/src/ggml-sycl/ggml-sycl.cpp"]
    for name in ("ggml/src/ggml-sycl/binbcast.cpp", "ggml/src/ggml-sycl/binbcast.hpp"):
        assert _lines(INNER_FILES[name], "-") == "", name
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT


def test_the_kernel_takes_f16_with_f32_into_f32_as_cuda_s():
    assert ("} else if (src0->type == GGML_TYPE_F16 && src1->type == GGML_TYPE_F32 && dst->type == GGML_TYPE_F32) {"
            in CPP)
    assert "op()((const sycl::half *) src0->data, (const float *) src1->data, (float *) dst->data," in CPP
    assert "CUDA's ggml_cuda_op_bin_bcast" in CPP


def test_supports_op_answers_with_the_kernel_s_own_list():
    assert "inline bool ggml_sycl_bin_bcast_supports(enum ggml_type src0, enum ggml_type src1, enum ggml_type dst) {" in HPP
    # the add() kernel's set (the fusions' own check, unchanged), F8 with F32, and the new one: what the dispatch runs
    assert "return ggml_sycl_add_kernel_supports(src0, src1, dst) ||" in HPP
    assert "(src0 == GGML_TYPE_F8_E4M3 && src1 == GGML_TYPE_F32 && dst == GGML_TYPE_F8_E4M3) ||" in HPP
    assert "(src0 == GGML_TYPE_F16 && src1 == GGML_TYPE_F32 && dst == GGML_TYPE_F32);" in HPP
    assert "return ggml_sycl_bin_bcast_supports(op->src[0]->type, op->src[1]->type, op->type);" in SYCL_ADDED
    # the four leave the unconditional "return true" list; ADD_ID, COUNT_EQUAL and REPEAT stay on it
    four = ["        case GGML_OP_" + op + ":" for op in ("ADD", "SUB", "MUL", "DIV")]
    assert SYCL_REMOVED.split("\n") == four
    hunk = INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"]
    kept = [l[1:] for l in hunk.splitlines() if l.startswith(" ")]
    for op in ("ADD_ID", "COUNT_EQUAL", "REPEAT"):
        assert f"        case GGML_OP_{op}:" in kept, op
    assert SYCL_ADDED.split("\n")[:4] == four


def test_the_series_carries_it_after_0050():
    lines = [l.strip() for l in SERIES.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    at = lines.index("staged/" + OUTER.name)
    assert lines[at - 1] == "staged/0050-llama-cpp-sycl-q8-1-block-sum.patch"


@pytest.mark.parametrize("said", [
    "The ADD abort", "binbcast.cpp:319", "ggml-org/llama.cpp#32582", "ggml_add_cast",
    "ggml_sycl_bin_bcast_supports",
])
def test_the_note_says_what_the_card_found_and_what_the_patch_does(said):
    assert said in NOTE, said
