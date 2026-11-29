"""Staged 0041 and 0042: out of device memory is a refusal however SYCL wraps it
(docs/notes/out-of-memory-refusal.md).

Held here: the pool's commit and a parkable buffer's read the device's words as
well as the errc, through ONE definition; the test switches raise the refusal
as the device raised it; the standalone case, compiled and run from the patch,
with the standard library and, where icpx is, with SYCL's headers throwing the
node's exception; on the upstream chain an op's refusal reads the same
definition; the live series and the vision series, and their names."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
LIVE = STAGED / "0041-llama-cpp-sycl-out-of-memory-is-a-refusal.patch"
UP = STAGED / "0042-llama-cpp-sycl-out-of-memory-is-a-refusal-upstream.patch"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "out-of-memory-refusal.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0031-sycl-out-of-memory-is-a-refusal.patch"
#: the node's words, verbatim (München, vega-nemotron-3-embed-1b's backend log, 2026-11-29)
NODE = "level_zero backend failed with error: 39 (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY)"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(line[1:] for line in section.splitlines() if line.startswith("+") and not line.startswith("+++ "))


def _inner(outer: Path) -> tuple[str, dict[str, str]]:
    files = _sections(outer.read_text(encoding="utf-8"))
    assert sorted(files) == [INNER], "the outer patch carries the inner one only"
    text = "\n".join(line[1:] for line in files[INNER].splitlines()
                     if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
    return text, _sections(text)


LIVE_TEXT, LIVE_FILES = _inner(LIVE)
UP_TEXT, UP_FILES = _inner(UP)


@pytest.mark.parametrize("patch", [LIVE, UP])
def test_each_is_a_mail_under_localai_s_policy(patch):
    text = patch.read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    message = text[:text.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.M)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.M | re.I)


@pytest.mark.parametrize("files", [LIVE_FILES, UP_FILES], ids=["live", "upstream"])
def test_the_pool_and_a_parkable_buffer_read_the_device_s_words_through_one_definition(files):
    added = _added(files["ggml/src/ggml-sycl/ggml-sycl.cpp"])
    assert "const bool no_memory = ggml_sycl_memory_refused(e.code() == sycl::errc::memory_allocation, e.what());" in added
    assert "if (!ggml_sycl_memory_refused(e.code() == sycl::errc::memory_allocation, e.what())) {" in added
    # both switches raise the refusal as the device raised it
    assert added.count("throw sycl::exception(sycl::make_error_code(sycl::errc::runtime),") == 2
    assert added.count('"level_zero backend failed with error: 39 (UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY)");') == 2
    rule = _added(files["ggml/src/ggml-sycl/memory-refusal.hpp"])
    assert 'strstr(what, "OUT_OF_DEVICE_MEMORY") != nullptr || strstr(what, "OUT_OF_HOST_MEMORY") != nullptr' in rule
    assert "return memory_allocation || ggml_sycl_says_out_of_memory(what);" in rule


def test_upstream_an_op_s_refusal_reads_the_same_definition():
    assert sorted(UP_FILES) == ["ggml/src/ggml-sycl/ggml-sycl.cpp", "ggml/src/ggml-sycl/memory-refusal.hpp",
                                "ggml/src/ggml-sycl/op-refusal.hpp", "tests/test-sycl-memory-refusal.cpp",
                                "tests/test-sycl-op-refusal.cpp"]
    op = UP_FILES["ggml/src/ggml-sycl/op-refusal.hpp"]
    assert '#include "memory-refusal.hpp"' in _added(op)
    assert "return in_graph && ggml_sycl_memory_refused(memory_allocation, what);" in _added(op)
    removed = "\n".join(l[1:] for l in op.splitlines() if l.startswith("-") and not l.startswith("--- "))
    assert "static inline bool ggml_sycl_says_out_of_device_memory" in removed, "no second definition left"
    assert sorted(LIVE_FILES) == ["ggml/src/ggml-sycl/ggml-sycl.cpp", "ggml/src/ggml-sycl/memory-refusal.hpp",
                                  "tests/test-sycl-memory-refusal.cpp"]


def _tree(tmp_path: Path, text: str) -> Path:
    (tmp_path / "p.patch").write_text(text, encoding="utf-8")
    tree = tmp_path / "tree"
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    done = subprocess.run(["git", "apply", "--include=ggml/src/ggml-sycl/memory-refusal.hpp",
                           "--include=tests/test-sycl-memory-refusal.cpp", str(tmp_path / "p.patch")],
                          cwd=tree, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return tree


def _run(tmp_path, compiler: list[str]) -> list[str]:
    tree = _tree(tmp_path, LIVE_TEXT)
    built = subprocess.run([*compiler, "-std=c++17", "-I", str(tree / "ggml/src/ggml-sycl"),
                            str(tree / "tests/test-sycl-memory-refusal.cpp"), "-o", str(tmp_path / "t")],
                           capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr[-2000:]
    ran = subprocess.run([str(tmp_path / "t")], capture_output=True, text=True, timeout=120)
    lines = ran.stdout.splitlines()
    assert ran.returncode == 0 and lines[-1] == "all passed", ran.stdout
    return lines


@pytest.mark.skipif(shutil.which("c++") is None or shutil.which("git") is None, reason="no C++ compiler or git here")
def test_the_rule_passes_from_the_patch(tmp_path):
    lines = _run(tmp_path, ["c++", "-w"])
    assert sum(l.startswith("ok:") for l in lines) == 7
    assert "ok:   the node's out-of-device-memory under another errc is a refusal" in lines
    assert "ok:   a lost device is a failure" in lines


def _icpx() -> str | None:
    for c in (shutil.which("icpx"), "/opt/intel/oneapi/compiler/latest/bin/icpx"):
        if c and os.path.exists(c):
            return c
    return None


@pytest.mark.skipif(_icpx() is None, reason="no icpx here: the node's exception is thrown only with SYCL's headers")
def test_the_node_s_own_exception_is_a_refusal(tmp_path):
    icpx = _icpx()
    env_lib = str(Path(icpx).resolve().parents[1] / "lib")
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join([env_lib, os.environ.get("LD_LIBRARY_PATH", "")])
    lines = _run(tmp_path, [icpx, "-fsycl", "-w"])
    assert "ok:   the exception is the node's: (sycl, 1), errc::runtime" in lines
    assert "ok:   ...and the pool's commit takes it as a refusal: the graph fails, the backend lives" in lines
    assert sum(l.startswith("ok:") for l in lines) == 10


def test_the_standalone_case_quotes_the_node_verbatim():
    assert f'static const char * NODE = "{NODE}";' in _added(LIVE_FILES["tests/test-sycl-memory-refusal.cpp"])


@pytest.mark.parametrize("series, base, patches, name", [
    ("engine-memory.series", "engine-pace.series", [LIVE.name], "2730aa92d06d"),
    ("engine-vision.series", "engine-bounded.series",
     ["0040-llama-cpp-sycl-fa-encoder-on-mkl.patch", UP.name], "54eb61d89066"),
])
def test_each_series_and_its_name_are_held(series, base, patches, name):
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(STAGED / series) == lines(STAGED / base) + ["staged/" + p for p in patches]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          env=dict(os.environ, SERIES_FILE=str(STAGED / series), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == name


def test_the_live_series_is_the_live_engine_s():
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          env=dict(os.environ, SERIES_FILE=str(STAGED / "engine-pace.series"), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == "95d9f59679df"


@pytest.mark.parametrize("said", [
    NODE, "(sycl, 1)", "ONE definition", "2730aa92d06d", "54eb61d89066", "the backend's pid is unchanged",
    "A device fault (device lost, out of RESOURCES, anything else) still ends the process",
])
def test_the_note_says_what_happened_and_what_the_card_checks(said):
    assert said in NOTE, said
