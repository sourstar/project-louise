"""Staged 0054: the engine pages its own overflow - a buffer's pieces in host memory where the card has no room, moved
back when it has (the operator, 2026-12-06: "Option B and work on the improvement of the paging to allow A keeping the
paging"; docs/notes/qwen4.md, "The engine's part: A that keeps paging").

Held here: the outer patch is a mail under LocalAI's policy carrying the inner one only; the pieces are host physical
memory behind the same reserved range, bounded by the host's floor; SYCL's own calls wherever SYCL has them, Level Zero
in one class with physical_mem's interface for the host's memory, which SYCL lacks; the move back runs before a graph is sent,
once a second at most, every queue waited for, a failed swap putting the host piece back, the graphs made again; the
processes on a card take its memory under one flock, waited for with a bound; the virtual memory pool grows under the
overflow and moves back with the rest, its fills and copies on a queue of the overflow's own (München's first card pass:
prompt speed stayed low after the move with the pool outside it); it is off unset; the usable reading is the paging
guard's, moved, not changed; the candidate series is 54b5ded537bc's plus this; the README row and the note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0054-llama-cpp-sycl-host-overflow.patch"
SERIES = STAGED / "engine-qwen4-overflow.series"
BEFORE = STAGED / "engine-qwen4-launches.series"
README = " ".join((STAGED / "README.md").read_text(encoding="utf-8").split())
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0041-sycl-host-overflow.patch"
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
ADDED = {name: _lines(section, "+") for name, section in INNER_FILES.items()}
REMOVED = {name: _lines(section, "-") for name, section in INNER_FILES.items()}
CPP = ADDED[SYCL + "ggml-sycl.cpp"]
HPP = ADDED[SYCL + "host-overflow.hpp"]
COMMON = ADDED[SYCL + "common.cpp"]


def _series(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"
    assert "(patches/0041-sycl-host-overflow.patch), after 0040." in " ".join(message.split())


def test_the_inner_patch_touches_the_memory_code_its_test_and_the_doc_only():
    assert sorted(INNER_FILES) == ["docs/backend/SYCL.md"] + [SYCL + f for f in (
        "common.cpp", "common.hpp", "ggml-sycl.cpp", "host-overflow.hpp")] + ["tests/test-sycl-host-overflow.cpp"]
    # the local CPU test hack and the link flag of the local build never ship
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT and "per_kernel" not in INNER_TEXT
    assert "dpct/helper.hpp" not in "".join(INNER_FILES)


def test_it_is_off_unset_and_built_only_with_virtual_memory_and_level_zero():
    assert "int g_ggml_sycl_host_overflow = 0;" in CPP
    assert 'g_ggml_sycl_host_overflow = ggml_sycl_get_env("GGML_SYCL_HOST_OVERFLOW", 0);' in CPP
    assert ("#if defined(GGML_SYCL_SUPPORT_VMM) && defined(GGML_SYCL_SUPPORT_LEVEL_ZERO_API) && !defined(_WIN32)\n"
            "#    define GGML_SYCL_HOST_OVERFLOW_SUPPORTED") in CPP
    # a GPU on a Level Zero driver with host physical memory (API 1.11) only: SYCL has none
    assert "q.get_device().is_gpu() && q.get_backend() == sycl::backend::ext_oneapi_level_zero" in CPP
    assert "(uint32_t) api >= (uint32_t) ZE_MAKE_VERSION(1, 11);" in CPP
    # the margin: 1024 MiB unset, a malformed value is the default
    assert 'ggml_sycl_overflow_margin_parse(getenv("GGML_SYCL_HOST_OVERFLOW_MARGIN_MB"), (size_t) 1024 << 20)' in CPP


def test_a_piece_the_card_has_no_room_for_is_host_memory_behind_the_same_range():
    assert "ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST, num_bytes };" in CPP
    assert "m.host.emplace(dev, ctx, m.size);" in CPP
    assert "m.ptr = m.host->map(addr + m.off, m.size, ex::address_access_mode::read_write);" in CPP
    # the card's part as far as the room goes, rounded down to the granularity; the room is usable less the margin
    assert "const size_t on_device = std::min(size, room / granularity * granularity);" in HPP
    assert "return usable > margin ? usable - margin : 0;" in HPP
    assert "commit_locked(ggml_sycl_overflow_layout(size, room, granularity, PIECE))" in CPP
    # without overflow the layout is all card pieces of 1 GiB, as before
    assert "return commit_locked(ggml_sycl_overflow_layout(size, size, granularity, PIECE));" in CPP
    # the host part stops at the host's floor, said as a refusal of the moment
    assert "if (m.size > host_room) {" in CPP and "no_room_on_device: %zu MiB of a %zu MiB buffer would go on the host" in CPP
    # a piece the card refuses after all goes on the host, and the rest with it
    assert "card_refused = true;" in CPP and "on_device = on_device && !card_refused;" in CPP


def test_the_move_back_runs_before_a_graph_once_a_second_with_every_queue_waited_for():
    i = CPP.index("ggml_sycl_overflow_settle(sycl_ctx->device);")
    assert i < CPP.index("const uint64_t mem_epoch = ggml_sycl_mem_epoch(sycl_ctx->device);")
    assert "static constexpr int64_t GGML_SYCL_OVERFLOW_ASK_US = 1000000;" in CPP
    assert "return host_bytes > 0 && (last_us == 0 || now_us - last_us >= interval_us);" in HPP
    settle = CPP[CPP.index("static void ggml_sycl_overflow_settle(int device) {"):]
    assert settle.index("queues_wait_and_throw()") < settle.index("move_to_device(")
    # other buffers' pieces before the weights'
    assert "for (const bool weights : { false, true }) {" in settle
    # a move counts, and every graph's executables are made again
    assert "g_ggml_sycl_overflow_epoch[device].fetch_add(1, std::memory_order_acq_rel);" in settle
    assert ("            if (graph->mem_epoch != mem_epoch) {\n"
            "                graph->mem_epoch = mem_epoch;\n"
            "                graph->exec_graph.reset();\n"
            "                graph->exec_cache.clear();") in CPP


def test_a_piece_moves_through_a_scratch_range_and_a_failed_swap_puts_the_host_piece_back():
    start = CPP.index("bool move_to_device(mapping & m) {")
    move = CPP[start:CPP.index("  private:", start)]
    copy = "ggml_sycl_overflow_queue(device, ctx, dev).memcpy(tmp, m.ptr, m.size).wait_and_throw();"
    assert move.index(copy) < move.index("ex::unmap(m.ptr, m.size, ctx);")
    assert "m.host->map(addr + m.off, m.size, ex::address_access_mode::read_write);" in move
    assert "the buffer has a hole" in move
    # the host piece goes only once the card's is in its place
    assert move.index("GGML_ASSERT(mapped == m.ptr);") < move.index("m.host.reset();")


def test_level_zero_is_called_in_one_class_with_physical_mem_s_interface_only():
    start = CPP.index("class ggml_sycl_host_physical_mem {")
    cls = CPP[start:CPP.index("\n};\n", start)]
    outside = CPP[:start] + CPP[start + len(cls):]
    # the host's memory: made, mapped and freed by Level Zero, reached through SYCL 2020's backend interoperability
    for call in ("zePhysicalMemCreate(", "zeVirtualMemMap(", "zePhysicalMemDestroy("):
        assert call in cls and call not in outside, call
    assert "sycl::get_native<sycl::backend::ext_oneapi_level_zero>(ctx)" in cls
    assert "void * map(uintptr_t" in cls and "sycl::ext::oneapi::experimental::address_access_mode mode" in cls
    # out of memory raised as physical_mem raises it
    assert "no_memory ? sycl::errc::memory_allocation : sycl::errc::runtime" in cls
    # everything else is SYCL's: no Level Zero unmap or reserve anywhere, every piece unmapped by SYCL's unmap
    assert not re.search(r"\bze(VirtualMemUnmap|VirtualMemReserve|VirtualMemFree)\(", CPP)
    release = CPP[CPP.index("void release_locked() {"):]
    assert release.index("sycl::ext::oneapi::experimental::unmap(m.ptr, m.size, ctx)") < release.index("if (!m.on_host())")


def test_the_processes_on_a_card_take_its_memory_one_at_a_time_with_a_bound():
    assert "flock(fd, LOCK_EX | LOCK_NB) == 0" in CPP
    assert "static constexpr int WAIT_MS = 10000;" in CPP
    assert '"/dev/shm/ggml-sycl-overflow-"' in HPP
    # the card's new pieces written once under the lock, so that the next process reads them as used
    assert "sycl::queue & copies = ggml_sycl_overflow_queue(device, ctx, dev);" in CPP
    assert "copies.memset(m.ptr, 0, m.size);" in CPP and "copies.wait_and_throw();" in CPP


def test_the_pool_grows_under_the_overflow_and_moves_back_with_the_rest():
    # each growth is overflowing memory in the pool's own range, at its end: not a range of its own, not freed by it
    assert "overflow = ggml_sycl_host_overflow_on(device_, *qptr_);" in CPP
    assert re.search(r"if \(overflow\) \{\s+grow_with_overflow\(reserve_size\);\s+\} else \{\s+grow\(reserve_size\);", CPP)
    assert re.search(r"std::make_unique<ggml_sycl_parkable_mem>\(qptr, device, reserve_size, true, false,\s+"
                     r"pool_addr \+ pool_size\)", CPP)
    assert "owns_range(at == 0)" in CPP and "if (addr != 0 && owns_range) {" in CPP
    assert "addr = at != 0 ? at : sycl::ext::oneapi::experimental::reserve_virtual_mem(size, ctx);" in CPP
    # unmapped before the pool's range is freed
    assert "overflow_mems.clear(); // unmapped before the range goes" in CPP
    # a growth mid-graph without the card's lock goes on the host; a buffer's commit without it is refused as before
    commit = CPP[CPP.index("if (!card.held && host_if_unlocked) {"):]
    assert re.search(r"host_if_unlocked\s+= true;", CPP)
    assert commit.index("return commit_locked(") < commit.index("if (!card.held) {") < commit.index("no_room_on_device")
    assert "return commit_locked(ggml_sycl_overflow_layout(size, 0, granularity, PIECE));" in commit
    # the pool's refusal for the test and the growth's report
    grow = CPP[CPP.index("void grow_with_overflow(size_t reserve_size) {"):]
    assert "g_ggml_sycl_pool_refuse.fetch_sub(1) > 0" in grow
    assert "the pool grows by %.2f MiB: %.2f MiB on the card, %.2f MiB on the host" in grow
    assert "throw ggml_sycl_out_of_device_memory{" in grow


def test_the_overflow_s_copies_go_on_a_queue_of_its_own_outside_a_graph_recording():
    assert "new sycl::queue(ctx, dev, sycl::property_list{ sycl::property::queue::in_order{} });" in CPP
    assert "static sycl::queue & ggml_sycl_overflow_queue(int device, const sycl::context & ctx, const sycl::device & dev) {" in CPP
    assert "q->memset(m.ptr" not in CPP and "q->memcpy(tmp, m.ptr" not in CPP
    doc = ADDED["docs/backend/SYCL.md"]
    assert "The virtual memory pool grows as a buffer is allocated" in " ".join(doc.split())


def test_the_usable_reading_is_the_paging_guard_s_moved_not_changed():
    removed = REMOVED[SYCL + "common.cpp"]
    for line in ("const size_t written   = baseline > free_mem ? baseline - free_mem : 0;",
                 "const size_t unwritten = baseline && allocated > written ? allocated - written : 0;"):
        assert line in removed and line in COMMON
    assert "const size_t usable = check || guard ? ggml_sycl_dev_usable_locked(device, free_mem) : 0;" in COMMON
    assert "return free_mem > unwritten ? free_mem - unwritten : 0;" in COMMON


def test_the_rules_have_their_own_test():
    test = ADDED["tests/test-sycl-host-overflow.cpp"]
    assert len(re.findall(r"^\s+expect\(", test, re.MULTILINE)) == 31
    assert '#include "host-overflow.hpp"' in test


def test_the_candidate_series_is_54b5ded537bc_s_and_this():
    assert _series(SERIES) == _series(BEFORE) + ["staged/" + OUTER.name]
    assert _series(BEFORE)[-1] == "staged/0052-llama-cpp-sycl-graph-updatable-copies.patch"


@pytest.mark.parametrize("said", [
    "0054-llama-cpp-sycl-host-overflow.patch", "GGML_SYCL_HOST_OVERFLOW=1", "ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST",
    "engine-qwen4-overflow.series",
])
def test_the_readme_row_says_it(said):
    assert said in README, said


@pytest.mark.parametrize("said", [
    "The engine's part: A that keeps paging (staged 0054", "GGML_SYCL_HOST_OVERFLOW_MARGIN_MB",
    "a command list collects the memory behind each address", "All 7 pass, no GT reset",
    "a ~13-token prompt's figure, not a defect", "was never measured", "**916.2 pp / 110.92 tg**",
    "**0054 costs nothing.**", "`GGML_SYCL_ENABLE_VMM=0`", "**The operator: \"A\" (2026-12-06).**",
])
def test_the_note_says_it(said):
    assert said in NOTE, said
