"""Staged 0049: SYCL graphs keep one executable per launch topology (the
operator, 2026-12-05: "Write the Qwen4 graphs fix and the BF16 mat-vec";
docs/notes/qwen4.md, "Qwen4's graphs").

Qwen4 ran with graphs in R5 (+6 %), but every change of its launch topology
made update() throw and the graph be finalized afresh, again each time a
topology came back. Held here: the outer patch is a mail under LocalAI's
policy carrying the inner one only; the inner patch only adds to the SYCL
backend (upstream's update and its caught refusal stay as they are); the
fingerprint is what update() checks short of the kernels; the switch and its
default; what -v logs; the series and the note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0049-llama-cpp-sycl-graph-execs-per-topology.patch"
SERIES = STAGED / "engine-qwen4-launches.series"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0037-sycl-graph-execs-per-topology.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith("+") and not l.startswith("+++ "))


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)
COMMON = _added(INNER_FILES["ggml/src/ggml-sycl/common.hpp"])
SYCL = _added(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"])


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"
    assert "(patches/0037-sycl-graph-execs-per-topology.patch), after 0036." in message


def test_the_inner_patch_only_adds_to_the_sycl_backend():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/common.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp"]
    # upstream's update, its caught refusal and its finalize stay as they are
    for name, section in INNER_FILES.items():
        removed = [l for l in section.splitlines() if l.startswith("-") and not l.startswith("--- ")]
        assert removed == [], name
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT and "dpct/helper.hpp" not in INNER_TEXT


def test_the_fingerprint_is_what_update_checks_short_of_the_kernels():
    assert "static uint64_t ggml_sycl_graph_topology(" in SYCL
    # FNV-1a, 64-bit: its offset basis and prime
    assert "14695981039346656037ULL" in SYCL and "1099511628211ULL" in SYCL
    assert "g.get_nodes()" in SYCL and "mix(nodes.size());" in SYCL
    assert "mix((uint64_t) n.get_type());" in SYCL and "mix(n.get_predecessors().size());" in SYCL


def test_a_recording_updates_its_topology_s_executable_and_finalizes_only_a_new_one():
    assert "struct exec_entry {" in COMMON and "std::vector<exec_entry> exec_cache;" in COMMON
    assert "uint64_t                exec_topology = 0;" in COMMON
    # switched to before upstream's update, only where updates are possible
    assert ("if (graph->exec_graph && graph_update_support && topology != graph->exec_topology) {\n"
            "                    ggml_sycl_graph_switch_exec(graph, topology);") in SYCL
    # none kept for the topology: none in use, so upstream's branch finalizes
    assert "graph->exec_graph    = std::move(found);" in SYCL
    # the one in use goes to the front of the kept ones, at most GGML_SYCL_GRAPH_EXECS in all
    assert "graph->exec_cache.insert(graph->exec_cache.begin()," in SYCL
    assert "while ((int) graph->exec_cache.size() > g_ggml_sycl_graph_execs - 1) {" in SYCL


def test_the_switch_its_default_and_what_v_logs():
    assert "int g_ggml_sycl_graph_execs = 4;" in SYCL
    assert 'g_ggml_sycl_graph_execs = std::max(1, ggml_sycl_get_env("GGML_SYCL_GRAPH_EXECS", 4));' in SYCL
    assert 'GGML_LOG_INFO("  GGML_SYCL_GRAPH_EXECS: %d\\n", g_ggml_sycl_graph_execs);' in SYCL
    assert "extern int g_ggml_sycl_graph_execs;" in COMMON
    assert 'GGML_LOG_DEBUG("%s: SYCL graph %s in %.2f ms: %d nodes, topology %016" PRIx64' in SYCL
    assert 'finalized ? "finalized" : "updated"' in SYCL


def test_the_series_carries_it_after_0048():
    lines = [l.strip() for l in SERIES.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    at = lines.index("staged/" + OUTER.name)
    assert lines[at - 1] == "staged/0048-llama-cpp-sycl-moe-small-launches.patch"


@pytest.mark.parametrize("said", [
    "Qwen4's graphs", "GGML_SYCL_GRAPH_EXECS", "Mismatch found in the number of nodes",
    "the exception is caught and the graph finalized again", "finalized or updated",
    "GGML_SYCL_GRAPH_EXECS=1",
])
def test_the_note_says_what_the_patch_does_and_what_the_card_checks(said):
    assert said in NOTE, said
