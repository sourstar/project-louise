"""v520/engine/0035: SYCL's ADD, SUB, MUL and DIV are offered only for the type combinations their kernel runs, and
F16 with F32 into F32 is one of them, as CUDA's (deploy/localai/patches/v520/README.md, "0035: SYCL's binary ops").

München's ops gate on both v5.2.0 engines (2026-12-08): test-backend-ops -o ADD aborted at binbcast.cpp:319
("unsupported types") on upstream's ggml_add_cast case (ggml-org/llama.cpp#32582), on a4e5552d and on master alike,
and every ADD case after it went unrun. Held here: the outer patch is a mail under LocalAI's policy carrying the inner
one (1039) only; the kernel gains CUDA's branch; supports_op answers with the kernel's own list, which the fusions'
type checks stay inside; both series carry it, the master series before its move to master."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
OUTER = PATCHES / "v520" / "engine" / "0035-fix-llama-cpp-SYCL-binary-ops-offered-only-for-the-t.patch"
INNER = "backend/cpp/llama-cpp/patches/1039-sycl-bin-bcast-types.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _lines(section: str, sign: str) -> str:
    skip = sign * 3 + " "
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith(sign) and not l.startswith(skip))


def _series(name: str) -> list[str]:
    text = (PATCHES / "staged" / name).read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l and not l.startswith("#") and not l.startswith("base ")]


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)
HPP = _lines(INNER_FILES["ggml/src/ggml-sycl/binbcast.hpp"], "+")
CPP = _lines(INNER_FILES["ggml/src/ggml-sycl/binbcast.cpp"], "+")
SYCL_ADDED = _lines(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"], "+")
SYCL_REMOVED = _lines(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"], "-")


def test_it_is_a_mail_under_localai_s_policy_carrying_the_inner_patch_only():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: Claude Code$", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER]
    assert "(patches/1039-sycl-bin-bcast-types.patch), after 1035." in message
    assert re.search(r"(?m)^diff --git a/" + re.escape(INNER) + r" b/\S+\nnew file mode", TEXT)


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
    assert ("inline bool ggml_sycl_bin_bcast_supports(enum ggml_type src0, enum ggml_type src1, enum ggml_type dst) {"
            in HPP)
    # the add() kernel's set (the fusions' own check, BF16 inside it on a4e5552d and master), F8 with F32, the new one
    assert "return ggml_sycl_add_kernel_supports(src0, src1, dst) ||" in HPP
    assert "(src0 == GGML_TYPE_F8_E4M3 && src1 == GGML_TYPE_F32 && dst == GGML_TYPE_F8_E4M3) ||" in HPP
    assert "(src0 == GGML_TYPE_F16 && src1 == GGML_TYPE_F32 && dst == GGML_TYPE_F32);" in HPP
    assert "return ggml_sycl_bin_bcast_supports(op->src[0]->type, op->src[1]->type, op->type);" in SYCL_ADDED
    # the four leave the unconditional "return true" list; ADD_ID, COUNT_EQUAL and REPEAT stay on it
    four = ["        case GGML_OP_" + op + ":" for op in ("ADD", "SUB", "MUL", "DIV")]
    assert SYCL_REMOVED.split("\n") == four
    kept = [l[1:] for l in INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"].splitlines() if l.startswith(" ")]
    for op in ("ADD_ID", "COUNT_EQUAL", "REPEAT"):
        assert f"        case GGML_OP_{op}:" in kept, op
    assert SYCL_ADDED.split("\n")[:4] == four


def test_both_series_carry_it_the_master_series_before_its_move_to_master():
    line = "v520/engine/" + OUTER.name
    engine, master = _series("engine-520.series"), _series("engine-520-master.series")
    assert engine[-1] == line
    move = master.index(next(l for l in master if l.startswith("v520/engine/0034-chore-llama-cpp-build-llama.cpp-master")))
    assert master[move - 1] == line and master[:move] == engine
