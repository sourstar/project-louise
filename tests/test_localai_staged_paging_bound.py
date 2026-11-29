"""Staged 0038 and 0039: paging bounded by the host's floor, after the
2026-11-29 07:56Z global OOM (docs/notes/paging-bounded.md).

Held here: the engine weighs only a buffer that would page, against the floor
read from the file the server mirrors (never a number of its own), and refuses
with the no-room head; its decision, compiled and run from the patch; the gRPC
server answers such a load as a refusal of the moment; the server mirrors the
one floor and gives every backend its path, before the model's own env; the
candidate and its name; the note's conditions."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
ENGINE = STAGED / "0038-llama-cpp-sycl-paging-bounded-by-the-host.patch"
SERVER = STAGED / "0039-model-host-floor-for-the-backends.patch"
SERIES = STAGED / "engine-bounded.series"
BASE = STAGED / "engine-upstream.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "paging-bounded.md").read_text(encoding="utf-8").split())
NAME = "f938ab6af776"
INNER = "backend/cpp/llama-cpp/patches/0029-sycl-paging-bounded-by-the-host.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(line[1:] for line in section.splitlines() if line.startswith("+") and not line.startswith("+++ "))


OUTER = ENGINE.read_text(encoding="utf-8")
FILES = _sections(OUTER)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)


@pytest.mark.parametrize("patch", [ENGINE, SERVER])
def test_each_is_a_mail_under_localai_s_policy(patch):
    text = patch.read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    message = text[:text.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.M)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.M | re.I)


def test_the_engine_weighs_a_buffer_that_would_page_against_the_keeper_s_floor_alone():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/common.cpp", "ggml/src/ggml-sycl/page-guard.hpp",
                                   "tests/test-sycl-page-guard.cpp"]
    common = _added(INNER_FILES["ggml/src/ggml-sycl/common.cpp"])
    assert "const bool guard    = !g_ggml_sycl_bmg_vram_check && type == GGML_SYCL_MEM_BUFFER;" in common
    assert "const size_t reserve   = ggml_sycl_host_floor();" in common
    assert "no_room_on_device: %zu MiB of a %zu MiB buffer would page to the host" in common
    guard = _added(INNER_FILES["ggml/src/ggml-sycl/page-guard.hpp"])
    assert 'std::getenv("GGML_SYCL_HOST_FLOOR_FILE")' in guard
    # one floor: no number of the engine's own
    assert "PARK_HOST_RESERVE" not in common and "GGML_SYCL_PAGE" not in guard
    assert "NOT COVERED: memory another process puts on the card (torch, OpenVINO)" in guard


def _tree(tmp_path: Path, text: str, includes: list[str]) -> Path:
    (tmp_path / "p.patch").write_text(text, encoding="utf-8")
    tree = tmp_path / "tree"
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    done = subprocess.run(["git", "apply", *(f"--include={i}" for i in includes), str(tmp_path / "p.patch")],
                          cwd=tree, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return tree


@pytest.mark.skipif(shutil.which("c++") is None or shutil.which("git") is None, reason="no C++ compiler or git here")
def test_the_decision_passes_from_the_inner_patch(tmp_path):
    tree = _tree(tmp_path, INNER_TEXT, ["ggml/src/ggml-sycl/page-guard.hpp", "tests/test-sycl-page-guard.cpp"])
    built = subprocess.run(["c++", "-std=c++17", "-w", "-I", str(tree / "ggml/src/ggml-sycl"),
                            str(tree / "tests/test-sycl-page-guard.cpp"), "-o", str(tmp_path / "t")],
                           capture_output=True, text=True)
    assert built.returncode == 0, built.stderr[-2000:]
    ran = subprocess.run([str(tmp_path / "t")], capture_output=True, text=True, timeout=60)
    lines = ran.stdout.splitlines()
    assert ran.returncode == 0 and lines[-1] == "all passed" and sum(l.startswith("ok:") for l in lines) == 14
    assert "ok:   a model that would page 19 GiB into a host with 9 GiB is refused" in lines


def test_a_load_refused_for_room_is_answered_as_a_refusal_of_the_moment():
    server = _added(FILES["backend/cpp/llama-cpp/grpc-server.cpp"])
    assert "no_room = llama_grpc::no_room_reason_of_load(error_capture_data.captured_error);" in server
    assert "return grpc::Status(grpc::StatusCode::RESOURCE_EXHAUSTED, llama_grpc::no_room_message(no_room));" in server
    assert "inline std::string no_room_reason_of_load(const std::string & captured)" in \
        _added(FILES["backend/cpp/llama-cpp/park_reply.h"])


def test_the_server_mirrors_the_one_floor_and_gives_every_backend_its_path():
    text = SERVER.read_text(encoding="utf-8")
    files = _sections(text)
    mirror = _added(files["pkg/model/host_floor_file.go"])
    assert 'const HostFloorFileEnv = "GGML_SYCL_HOST_FLOOR_FILE"' in mirror
    assert "floorOf := ml.parkHostFloor" in mirror                        # the setting parking reads
    assert "os.Rename(tmp.Name(), m.path)" in mirror                     # written whole
    process = _added(files["pkg/model/process.go"])
    assert "env = append(env, ml.hostFloorEnv()...)" in process
    whole = files["pkg/model/process.go"]
    assert whole.index("ml.hostFloorEnv()") < whole.index("// Add model-specific environment variables")
    assert "ml.startHostFloorMirror()" in _added(files["pkg/model/park.go"])


def test_the_candidate_is_the_upstream_engine_plus_0038_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + ENGINE.name]
    assert SERVER.name not in SERIES.read_text(encoding="utf-8")       # the server's patch is no engine's
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


def test_the_note_says_the_conditions_and_what_is_not_covered():
    for said in ("07:56Z", "ONE FLOOR (condition a)", "THE REFUSAL (condition b)",
                 "Before it goes live (condition c), on the B70", "NOT COVERED", "285 of 285 under `-race`",
                 NAME):
        assert said in NOTE, said
