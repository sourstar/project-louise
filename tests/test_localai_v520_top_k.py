"""v520/engine/0036: engine-520's SYCL top-k mask is upstream's kernel (ggml-org/llama.cpp#33697), as master's is
(the operator, 2026-12-08: "Use master's kernel"; deploy/localai/patches/v520/README.md, "0036").

Held here: the outer patch is a mail under LocalAI's policy that swaps our port's inner file for two: fd214da
backported (its kernel files upstream's bytes, the upstream author named) and the switch, the same change as master's
1033-sycl-top-k-mask-switch; they apply in that order, between 1031 and 1034; engine-520 ends with 0036 and the master
series, which has #33697 from llama.cpp itself, leaves it out."""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
OUTER = PATCHES / "v520" / "engine" / "0036-fix-llama-cpp-SYCL-s-top-k-mask-is-upstream-s-kernel.patch"
MASTER_MOVE = PATCHES / "v520" / "engine" / "0034-chore-llama-cpp-build-llama.cpp-master-7c02357-patch.patch"
INNER_DIR = "backend/cpp/llama-cpp/patches/"
BACKPORT = INNER_DIR + "1033-sycl-top-k-mask-33697.patch"
SWITCH = INNER_DIR + "1033-sycl-top-k-mask-switch.patch"
PORT = INNER_DIR + "1033-sycl-top-k-mask.patch"
# sha256 of ggml/src/ggml-sycl/top-k-mask.{cpp,hpp} at llama.cpp fd214da (#33697), the same at master 7c02357
UPSTREAM_SHA256 = {
    "ggml/src/ggml-sycl/top-k-mask.cpp": "769dc152a62a6358b8a7dedaa57a671fa627a99224e1f8c38e09f378625d966e",
    "ggml/src/ggml-sycl/top-k-mask.hpp": "7d6ad5d42384a87ab26e958dc437b7717a616027ab3089572f8e6540d1f06a21",
}


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added_file(section: str) -> str:
    """The text of a file a section creates (its + lines, the +++ header left out)."""
    return "".join(l[1:] + "\n" for l in section.splitlines()[1:] if l.startswith("+") and not l.startswith("+++ "))


def _changes(patch: str, path: str) -> list[str]:
    """A file's changed lines in a patch, in order, with their sign: what a change is, wherever its lines sit."""
    section = _sections(patch)[path]
    return [l for l in section.splitlines() if l[:1] in "+-" and not l.startswith(("+++ ", "--- "))]


def _series(name: str) -> list[str]:
    text = (PATCHES / "staged" / name).read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l and not l.startswith("#") and not l.startswith("base ")]


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
BACKPORT_TEXT = _added_file(FILES[BACKPORT])
SWITCH_TEXT = _added_file(FILES[SWITCH])


def test_it_is_a_mail_under_localai_s_policy_that_swaps_the_port_for_upstream_s_kernel():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: Claude Code$", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == sorted([BACKPORT, SWITCH, PORT])
    for added in (BACKPORT, SWITCH):
        assert re.search(r"(?m)^diff --git a/" + re.escape(added) + r" b/\S+\nnew file mode", TEXT), added
    assert re.search(r"(?m)^diff --git a/" + re.escape(PORT) + r" b/\S+\ndeleted file mode", TEXT)


def test_the_backport_is_upstream_s_kernel_by_its_author():
    assert BACKPORT_TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Nicolas Mowen <nickmowen213@gmail.com>\n" in BACKPORT_TEXT
    assert "Subject: [PATCH] sycl : Implement top_k mask (#33697)" in BACKPORT_TEXT
    assert "Upstream-PR: https://github.com/ggml-org/llama.cpp/pull/33697" in BACKPORT_TEXT
    assert "(cherry picked from commit fd214da4eeec199b9455377676d2c378d71235d9)" in BACKPORT_TEXT
    inner = _sections(BACKPORT_TEXT)
    assert sorted(inner) == ["ggml/src/ggml-sycl/ggml-sycl.cpp", *sorted(UPSTREAM_SHA256)]
    for path, digest in UPSTREAM_SHA256.items():
        assert hashlib.sha256(_added_file(inner[path]).encode("utf-8")).hexdigest() == digest, path
    # ggml-sycl.cpp: upstream's three hunks, nothing removed
    assert _changes(BACKPORT_TEXT, "ggml/src/ggml-sycl/ggml-sycl.cpp") == [
        '+#include "ggml-sycl/top-k-mask.hpp"',
        "+        case GGML_OP_TOP_K_MASK:",
        "+            ggml_sycl_op_top_k_mask(ctx, dst);",
        "+            break;",
        "+        case GGML_OP_TOP_K_MASK:",
        "+            return op->type == GGML_TYPE_F16 || op->type == GGML_TYPE_F32;",
    ]


def test_the_switch_is_master_s_change():
    master_switch = _added_file(_sections(MASTER_MOVE.read_text(encoding="utf-8"))[SWITCH])
    path = "ggml/src/ggml-sycl/ggml-sycl.cpp"
    assert sorted(_sections(SWITCH_TEXT)) == [path]
    assert _changes(SWITCH_TEXT, path) == _changes(master_switch, path)
    assert ('+            return !g_ggml_sycl_disable_top_k_mask && (op->type == GGML_TYPE_F16 || op->type == '
            'GGML_TYPE_F32);') in _changes(SWITCH_TEXT, path)
    assert 'ggml_sycl_get_env("GGML_SYCL_DISABLE_TOP_K_MASK", 0)' in SWITCH_TEXT


def test_the_backport_applies_before_the_switch_between_1031_and_1034():
    names = sorted(Path(p).name for p in (BACKPORT, SWITCH))
    assert names == ["1033-sycl-top-k-mask-33697.patch", "1033-sycl-top-k-mask-switch.patch"]
    assert "1031-sycl-out-of-memory-is-a-refusal.patch" < names[0] and names[1] < "1034-sycl-fa-mla-gqa-below-4.patch"


def test_engine_520_ends_with_it_and_the_master_series_leaves_it_out():
    line = "v520/engine/" + OUTER.name
    engine, master = _series("engine-520.series"), _series("engine-520-master.series")
    assert engine[-1] == line
    assert line not in master
    assert master[:-1] == engine[:-1]
