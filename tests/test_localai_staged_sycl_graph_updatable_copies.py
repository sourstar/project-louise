"""Staged 0052: a SYCL graph's recorded device copies are kernels, so that
whole-graph update can take the recording (docs/notes/qwen4.md, "The graphs
that never updated").

Candidate 01650f1089cd's card pass: with GGML_SYCL_ENABLE_GRAPH=1, a
4,096-token decode logged 17 finalized and 0 updated, with one executable kept
and with four (0049 finalized the same fingerprint again). update() takes
kernel, host-task, barrier and empty nodes only (sycl_ext_oneapi_graph, "Whole
Graph Update"), and ggml_sycl_cpy records a same-type contiguous copy, every
DeltaNet layer's state store, as a memcpy. Held here: the outer patch is a mail
under LocalAI's policy carrying the inner one only; the helper is the queue's
memcpy outside a recording and a kernel inside one; the four ops' copies go
through it; a recording with a node update cannot take is finalized without
trying and -v says why; the series and the note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0052-llama-cpp-sycl-graph-updatable-copies.patch"
SERIES = STAGED / "engine-qwen4-launches.series"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0040-sycl-graph-updatable-copies.patch"
SYCL = "ggml/src/ggml-sycl/"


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
ADDED = {name[len(SYCL):]: _lines(section, "+") for name, section in INNER_FILES.items()}
REMOVED = {name[len(SYCL):]: _lines(section, "-") for name, section in INNER_FILES.items()}


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"
    assert "(patches/0040-sycl-graph-updatable-copies.patch), after 0039." in message


def test_the_inner_patch_touches_the_copies_and_the_graph_code_only():
    assert sorted(INNER_FILES) == [SYCL + f for f in ("common.cpp", "common.hpp", "concat.cpp", "cpy.cpp",
                                                      "ggml-sycl.cpp", "roll.cpp", "set.cpp")]
    assert REMOVED["common.cpp"] == REMOVED["common.hpp"] == ""
    # the local CPU test hack and the link flag of the local build never ship
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT and "per_kernel" not in INNER_TEXT
    assert "dpct/helper.hpp" not in "".join(INNER_FILES)


def test_the_copy_is_the_queue_s_memcpy_outside_a_recording_and_a_kernel_inside_one():
    cpp = ADDED["common.cpp"]
    assert "void ggml_sycl_memcpy_d2d(queue_ptr stream, void * dst, const void * src, size_t size);" in ADDED["common.hpp"]
    assert ("    if (stream->ext_oneapi_get_state() != sycl::ext::oneapi::experimental::queue_state::recording) {\n"
            "        SYCL_CHECK(CHECK_TRY_ERROR(stream->memcpy(dst, src, size)));\n"
            "        return;\n"
            "    }") in cpp
    # the widest unit both pointers and the size allow; the bytes are the same either way
    assert "const uintptr_t align = (uintptr_t) dst | (uintptr_t) src | (uintptr_t) size;" in cpp
    assert "ggml_sycl_copy_kernel<sycl::uint4>(stream, dst, src, size / 16);" in cpp
    assert "ggml_sycl_copy_kernel<uint32_t>(stream, dst, src, size / 4);" in cpp
    assert "ggml_sycl_copy_kernel<uint8_t>(stream, dst, src, size);" in cpp
    # one launch whatever the size, its range within an int, a grid-stride loop
    assert "std::max<size_t>(1, std::min<size_t>((n + block - 1) / block, 65536));" in cpp
    assert "for (size_t i = it.get_global_id(0); i < n; i += it.get_global_range(0)) {" in cpp
    # the standard it follows, named
    hpp = " ".join(ADDED["common.hpp"].replace("//", " ").split())
    assert "sycl_ext_oneapi_graph" in hpp and '"Whole Graph Update"' in hpp and '"Update More Command Types"' in hpp


@pytest.mark.parametrize("name,removed,added", [
    ("cpy.cpp", ["        main_stream->memcpy(src1_ddc, src0_ddc, ggml_nbytes(src0));"],
     ["        ggml_sycl_memcpy_d2d(main_stream, src1_ddc, src0_ddc, ggml_nbytes(src0));"]),
    ("set.cpp", ["        stream->memcpy(dst_ptr, src0_ptr, ggml_nbytes(dst));"],
     ["        ggml_sycl_memcpy_d2d(stream, dst_ptr, src0_ptr, ggml_nbytes(dst));"]),
    ("roll.cpp", ["        SYCL_CHECK(CHECK_TRY_ERROR(q->memcpy(dst->data, src->data, nb)));"],
     ["        ggml_sycl_memcpy_d2d(q, dst->data, src->data, nb);"]),
    ("concat.cpp", ["        SYCL_CHECK(CHECK_TRY_ERROR(stream->memcpy(dst->data, src0->data, size0)));",
                    "        SYCL_CHECK(CHECK_TRY_ERROR(stream->memcpy((char *) dst->data + size0, src1->data, size1)));"] * 2,
     ["        ggml_sycl_memcpy_d2d(stream, dst->data, src0->data, size0);",
      "        ggml_sycl_memcpy_d2d(stream, (char *) dst->data + size0, src1->data, size1);"] * 2),
])
def test_each_op_s_memcpy_becomes_the_helper_and_nothing_else_changes(name, removed, added):
    assert REMOVED[name].split("\n") == removed
    assert ADDED[name].split("\n") == added


def test_a_recording_update_cannot_take_is_finalized_without_trying_and_v_says_why():
    sycl = ADDED["ggml-sycl.cpp"]
    # the node types update takes, as DPC++'s exec_graph_impl::update does; every other is counted
    assert ("            case sycl_ex::node_type::kernel:\n"
            "            case sycl_ex::node_type::host_task:\n"
            "            case sycl_ex::node_type::ext_oneapi_barrier:\n"
            "            case sycl_ex::node_type::empty:\n"
            "                break;") in sycl
    assert "const bool skip_update = graph->exec_graph && graph_update_support && shape.n_fixed > 0;" in sycl
    assert "if (!graph->exec_graph || !graph_update_support || skip_update) {" in sycl
    # the kept executable is replaced, never reset first: a new one at the old address would count as an update
    assert "graph->exec_graph.reset()" not in sycl
    assert '" nodes update cannot take ("' in sycl and '"; update refused: "' in sycl
    assert "                        refused = e.what();" in sycl
    # the fingerprint is 0049's: the same inputs hashed, so the same topology gives the same hash
    removed = REMOVED["ggml-sycl.cpp"]
    assert "static uint64_t ggml_sycl_graph_topology(" in removed
    assert "        mix((uint64_t) n.get_type());" in removed and "        mix((uint64_t) type);" in sycl
    assert "get_predecessors" not in removed and "mix(nodes.size());" not in removed


def test_the_series_carries_it_after_0051():
    lines = [l.strip() for l in SERIES.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines[-2:] == ["staged/0051-llama-cpp-sycl-bin-bcast-types.patch", "staged/" + OUTER.name]


@pytest.mark.parametrize("said", [
    "The graphs that never updated", "17 finalized, 0 updated", "Whole Graph Update", "Update More Command Types",
    "delta-net-base.cpp", "ggml_sycl_memcpy_d2d", "nodes update cannot take", "cudaGraphExecUpdate",
])
def test_the_note_says_what_the_card_found_and_what_the_patch_does(said):
    assert said in NOTE, said
