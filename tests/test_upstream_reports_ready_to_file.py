"""The upstream reports written out to be filed as they are
(docs/notes/upstream-reports/, 2026-11-26; the operator files them).

An issue goes to a public tracker under the operator's name. What is held
here: every defect of the bug log that is upstream's and not filed has its
issue; an issue names nothing of this project, its node or its people; and
what an issue quotes of LocalAI's code is in the patch that fixes it."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "docs" / "notes" / "upstream-reports"
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
LOCALAI = (REPORTS / "mudler-localai.md").read_text(encoding="utf-8")
LLAMA = (REPORTS / "ggml-llama-cpp-sycl.md").read_text(encoding="utf-8")
BLOCK = re.compile(r"<!-- issue:(B\d+) -->\n(.*?)\n<!-- /issue -->", re.DOTALL)
ISSUES = dict(BLOCK.findall(LOCALAI)) | dict(BLOCK.findall(LLAMA))

#: nothing of the project, its node or its people in a public issue (CLAUDE.md invariant 8 is about secrets;
#: this is the same care for names)
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")


def test_every_unfiled_upstream_defect_after_b14_has_its_issue():
    assert sorted(dict(BLOCK.findall(LOCALAI)), key=lambda b: int(b[1:])) == \
        ["B17", "B19", "B20", "B21", "B22", "B24", "B25", "B26", "B27", "B28", "B29", "B31"]
    assert list(dict(BLOCK.findall(LLAMA))) == ["B18"]
    # and why the others have none
    for said in ("B15 is fixed upstream (v5.0.0, #13186)", "B16 is known to\nllama.cpp (#5763, #26565)",
                 "B23 was a defect of our\nown patch, not of LocalAI",
                 "B30 (an APU's GTT pool reported as its VRAM) is\nupstream's choice in #12058"):
        assert said in LOCALAI, said
    bugs = (ROOT / "docs" / "notes" / "localai-bugs.md").read_text(encoding="utf-8")
    rows = {m.group(1) for m in re.finditer(r"^\| (B\d+) \| defect", bugs, re.MULTILINE)}
    after_14 = {b for b in rows if int(b[1:]) > 14}
    assert after_14 == set(ISSUES) | {"B15", "B16", "B23", "B30"}, "a defect logged since has neither an issue nor a reason"
    assert "B17–B26 written out to\nbe filed as they are" in bugs


@pytest.mark.parametrize("bug", sorted(ISSUES))
def test_an_issue_is_a_title_and_a_body_and_names_nothing_of_ours(bug):
    title, _, body = ISSUES[bug].partition("\n")
    assert 40 <= len(title) <= 200 and not title.startswith(("#", "*", "<")), title
    assert body.startswith("\n**"), "a blank line, then the body's first heading"
    for word in PRIVATE:
        assert word not in ISSUES[bug], f"{bug}: {word!r} is ours, not for a public tracker"
    assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", ISSUES[bug]), "no address"
    # it says what version it is about, and what is asked
    assert "v5.0.1" in ISSUES[bug] or "78e0529" in ISSUES[bug] or "v5.2.0" in ISSUES[bug]
    assert any(h in body for h in ("**Suggested fix.**", "**Fix we run.**", "**Describe the solution you'd like.**"))


def test_each_issue_has_its_line_for_the_filer_outside_the_issue():
    for bug in ISSUES:
        text = LOCALAI if bug != "B18" else LLAMA
        before = text[:text.index(f"<!-- issue:{bug} -->")]
        assert "*For the filer" in before[-1400:], bug
    # the patches the filer is pointed to exist (in what was written out that day)
    written = LOCALAI[LOCALAI.index("# After B14: found on v5.0.1"):] + \
        LLAMA[LLAMA.index("# A device-memory refusal at the pool's commit aborts the process"):]
    named = re.findall(r"(00\d\d-[a-z0-9-]+\.patch)", written)
    assert len(set(named)) == 7, sorted(set(named))
    for name in named:
        assert (STAGED / name).is_file(), name


def test_what_an_issue_quotes_of_the_code_is_in_the_patch_that_fixes_it():
    def patch(name: str) -> str:
        return (STAGED / name).read_text(encoding="utf-8")
    # B21: the fix proposed is the fix carried
    stream = patch("0025-llama-cpp-stream-fails-after-its-first-chunk.patch")
    for line in ("if (result->is_error()) {", "json error_json = result->to_json();",
                 'return grpc::Status(grpc::StatusCode::INTERNAL, error_json.value("message", "Error occurred"));'):
        assert line in ISSUES["B21"] and "+" + " " * 12 + line.split("\n")[0] in stream or line in stream, line
    # B22: the lines quoted are the backend's own, as the park patch removes or keeps them
    park = patch("0023-llama-cpp-park-when-told.patch")
    for line in ("if (loaded_model_identity == request->model()) {",
                 "// Same model: a repeated request is a no-op, not a reload.",
                 'result->set_message("Model already loaded");'):
        assert line in ISSUES["B22"] and line in park, line
    # B19: the handler's own words, and the two calls of the fix
    second = patch("0014-llama-cpp-second-signal-exit.patch")
    assert "Received second interrupt, terminating immediately." in " ".join(ISSUES["B19"].split())
    assert "Received second interrupt, terminating immediately." in second and "std::_Exit(1)" in second
    assert "std::_Exit(1)" in ISSUES["B19"] and "15.06 s" in ISSUES["B19"] and "15.06 s" in second
    # B24: the function it names is the one the patch changes
    hang = patch("0029-watchdog-settings-update-hang.patch")
    assert "WaitDone" in ISSUES["B24"] and "func (wd *WatchDog) WaitDone() {" in hang
    assert "atomic.Bool" in ISSUES["B24"] and re.search(r"started\s+atomic\.Bool", hang)
    # B20: the owner lock is what the patch does
    leases = patch("0019-voiceprofile-abandoned-leases.patch")
    assert "LockFileEx" in ISSUES["B20"] and "LockFileEx" in leases and ".leases" in ISSUES["B20"]
    # B17: the refusal's words and the function, as the opt-in patch has them
    opt_in = patch("0011-config-voice-cloning-opt-in-unknown-backend.patch")
    assert "VoiceCloningForModel" in ISSUES["B17"] and "VoiceCloningForModel" in opt_in
    # B18: the type that must be neither kind of exception, as the second patch says
    pool = patch("0018-llama-cpp-sycl-pool-refusal-reaches-the-graph.patch")
    assert "GGML_STATUS_ALLOC_FAILED" in ISSUES["B18"] and "static_assert" in pool


UPSTREAM = ROOT / "deploy" / "localai" / "upstream" / "localai-integrated-gpu-beside-discrete"


def test_b27_and_b28_each_propose_the_code_of_their_own_tested_diff():
    """Found on v5.2.0 (2026-12-08): an integrated GPU summed with the discrete card beside it (B27), and a discrete
    Arc named generically classified integrated (B28). Each issue's code is in its diff, each diff applies alone to
    v5.2.0 and to master (the files are the same), and each says the version and the commit it was read at."""
    fix27 = (UPSTREAM / "2-integrated-gpu-out-of-the-totals.diff").read_text(encoding="utf-8")
    fix28 = (UPSTREAM / "1-dedicated-memory-from-the-driver.diff").read_text(encoding="utf-8")
    for diff in (fix27, fix28):
        files = re.findall(r"^diff --git a/(\S+) b/", diff, re.MULTILINE)
        assert files and all(f.startswith("pkg/xsysinfo/") for f in files), files
        assert any(f.endswith("_test.go") for f in files), "a diff ships its specs"
    assert "+func modelDevices(infos []GPUMemoryInfo) []GPUMemoryInfo {" in fix27
    assert fix27.count("modelDevices(plausibleDevices(") == 3, "totalVRAM, MinPerGPUTotalVRAM, aggregateGPUInfo"
    assert "DedicatedMemory" not in fix27.replace("isSharedMemoryGPU", ""), "diff 2 stands without diff 1"
    for line in ("func modelDevices(infos []GPUMemoryInfo) []GPUMemoryInfo {",
                 "if !isSharedMemoryGPU(info) {", "if len(discrete) == 0 || len(discrete) == len(infos) {"):
        assert line in ISSUES["B27"] and line in fix27, line
    for line in ('DedicatedMemory bool `json:"dedicated_memory,omitempty"`', "DedicatedMemory: true,",
                 "if g.DedicatedMemory {"):
        assert line in ISSUES["B28"] and line in fix28, line
    for bug in ("B27", "B28"):
        assert "v5.2.0" in ISSUES[bug] and "b545034b" in ISSUES[bug]
    # the rule both lean on, in llama.cpp's own words, and the near hit B27 is not
    assert '"integrated GPUs only if no discrete GPUs\nwere found"' in ISSUES["B27"] and "#13694" in ISSUES["B27"]
    assert "Intel(R) Graphics [0xe223]" in ISSUES["B28"] and "CL_DEVICE_HOST_UNIFIED_MEMORY" in ISSUES["B28"]
    guide = (UPSTREAM / "READING-GUIDE.md").read_text(encoding="utf-8")
    for said in ("171 specs with diff 1 alone", "173 with diff 2", "177 with both", "8 of the\n    10 new specs fail"):
        assert said in guide, said


CLINFO = ROOT / "deploy" / "localai" / "upstream" / "localai-clinfo-failure-kept"


def test_b29_proposes_the_code_of_its_tested_diff():
    """Found on v5.2.0 (2026-12-08): LocalAI asks clinfo once with a 2 s timeout and keeps a failure for the life of
    the process, so one cold clinfo (10.68 s on the node) hides the B70 until the next restart. The issue's code is in
    its diff, the diff touches clinfo.go and ships its specs, and the guide says what was tested and what was not."""
    fix = (CLINFO / "clinfo-failure-not-kept.diff").read_text(encoding="utf-8")
    files = re.findall(r"^diff --git a/(\S+) b/", fix, re.MULTILINE)
    assert files == ["pkg/xsysinfo/clinfo.go", "pkg/xsysinfo/clinfo_probe_test.go"], files
    # what goes and what comes: the failure no longer kept, a cold start allowed, a copy per caller
    assert "-var clinfoOnce = sync.OnceValue(runCLInfo)" in fix and "-\tclinfoTimeout   = 2 * time.Second" in fix
    assert "+var clinfoTimeout = 15 * time.Second" in fix and "+\treturn slices.Clone(p.gpus)" in fix
    assert "+func runCLInfo() ([]GPUMemoryInfo, error) {" in fix
    code = re.search(r"```go\n(.*?)```", ISSUES["B29"], re.DOTALL).group(1)
    for line in filter(str.strip, code.splitlines()):
        assert "+" + line in fix or " " + line in fix, line
    assert "v5.2.0" in ISSUES["B29"] and "b545034b" in ISSUES["B29"] and "#9944" in ISSUES["B29"]
    assert "10.68 s" in ISSUES["B29"] and "0.148 s and 0.144 s" in ISSUES["B29"]
    for word in PRIVATE:
        assert word not in fix, f"{word!r} is ours, not for a public diff"
    guide = (CLINFO / "READING-GUIDE.md").read_text(encoding="utf-8")
    for said in ("passes 177 specs", "it passes 187 specs", "4 of the 10 new\n    specs fail", "**Not tested on a host.**",
                 "`go vet` and `gofmt` are clean."):
        assert said in guide, said


def test_the_index_says_what_is_written_and_what_upstream_already_has():
    readme = (REPORTS / "README.md").read_text(encoding="utf-8")
    assert "**B17, B19, B20, B21, B22, B24, B25, B26 written out to be filed as they are**" in readme
    assert "**B27 and B28 (v5.2.0: an integrated GPU counted beside a discrete card" in readme
    assert "**Checked on 2026-12-08, for B27 and B28.**" in readme and "LocalAI #13694 (open, 2026-12-05)" in readme
    assert "Nothing here has been filed yet." in readme
    assert "**Checked on 2026-12-08, for B29.**" in readme and "LocalAI #9944 (merged 2026-05-25)" in readme
    assert "LocalAI #10941 (closed 2026-07-19)" in readme
    for near in ("LocalAI #11970", "LocalAI #12204 and #12425", "llama.cpp #29581", "llama.cpp #27595",
                 "Nothing found for B20, B22, B24, B25, or B17's request."):
        assert near in readme, near
    # an issue that leans on an upstream thread names it
    assert "#11970" in ISSUES["B26"] and "#12425" in ISSUES["B21"] and "#12204" in ISSUES["B21"]
    assert "ggml-org/llama.cpp #29581" in ISSUES["B19"] and "#27595" in ISSUES["B18"]


def test_the_omnivoice_fade_is_a_comment_on_the_issue_upstream_already_has():
    """Upstream knows the cut last word (#116, #245) without a fix: what is written is a comment for #245, the same
    care for names, and the same figures as the note's."""
    text = (REPORTS / "k2-fsa-omnivoice.md").read_text(encoding="utf-8")
    found = re.findall(r"<!-- comment:(k2-fsa/OmniVoice#\d+) -->\n(.*?)\n<!-- /comment -->", text, re.DOTALL)
    assert [where for where, _ in found] == ["k2-fsa/OmniVoice#245"]
    body = found[0][1]
    for word in PRIVATE:
        assert word not in body, word
    for said in ("max(min(kept, fade_duration), 5 ms)", "to the byte", "30 the fade attenuated speech",
                 "-27.6 dBFS", "It does not touch the other part of #116"):
        assert said in body, said
    note = (ROOT / "docs" / "notes" / "omnivoice-on-our-backend.md").read_text(encoding="utf-8")
    assert "**Upstream knows it** (searched 2026-11-26)" in note and "upstream-reports/k2-fsa-omnivoice.md" in note
    readme = (REPORTS / "README.md").read_text(encoding="utf-8")
    assert "| [k2-fsa-omnivoice.md](k2-fsa-omnivoice.md) | k2-fsa/OmniVoice |" in readme



def test_the_host_physical_memory_request_is_a_comment_on_the_khr_draft_and_an_issue_to_intel_llvm():
    """SYCL has no host physical memory (docs/notes/qwen4.md, "What upstream has"): a comment on the Khronos draft
    under review and a feature request to intel/llvm, the same care for names, each naming the three backends' calls
    and the property asked for, the issue in intel/llvm's feature-request form."""
    khr = (REPORTS / "khronos-sycl-docs.md").read_text(encoding="utf-8")
    found = re.findall(r"<!-- comment:(KhronosGroup/SYCL-Docs#\d+) -->\n(.*?)\n<!-- /comment -->", khr, re.DOTALL)
    assert [where for where, _ in found] == ["KhronosGroup/SYCL-Docs#1092"]
    comment = found[0][1]
    llvm = (REPORTS / "intel-llvm.md").read_text(encoding="utf-8")
    issues = re.findall(r"<!-- issue:(sycl-host-physical-mem) -->\n(.*?)\n<!-- /issue -->", llvm, re.DOTALL)
    assert len(issues) == 1
    issue = issues[0][1]
    title, _, body = issue.partition("\n")
    assert 40 <= len(title) <= 200 and title.startswith("[SYCL] "), title
    for heading in ("**Is your feature request related to a problem? Please describe.**",
                    "**Describe the solution you would like.**", "**Describe alternatives you have considered.**",
                    "**Additional context.**"):
        assert heading in body, heading
    for text in (comment, issue):
        for word in PRIVATE:
            assert word not in text, word
        assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text), "no address"
        for call in ("ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST", "CU_MEM_LOCATION_TYPE_HOST_NUMA", "hipMemLocationTypeHost",
                     "struct allocate_on_host {", "errc::feature_not_supported", "errc::memory_allocation"):
            assert call in text, call
    assert "namespace sycl::khr {" in comment and "namespace sycl::ext::oneapi::experimental {" in issue
    assert "KhronosGroup/SYCL-Docs#1092" in issue and "UR_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST" in issue
    # the comment goes first, the issue links it; the index says both
    assert "Post this first" in khr[:khr.index("<!-- comment:")]
    assert "File the comment on\nKhronosGroup/SYCL-Docs #1092 first" in llvm[:llvm.index("<!-- issue:")]
    readme = (REPORTS / "README.md").read_text(encoding="utf-8")
    assert "| [khronos-sycl-docs.md](khronos-sycl-docs.md) | KhronosGroup/SYCL-Docs |" in readme
    assert "| [intel-llvm.md](intel-llvm.md) | intel/llvm |" in readme
    assert "**Checked on 2026-12-06, for the host physical memory request**" in readme
