"""Our LocalAI patches carried onto v5.2.0 (the operator, 2026-12-08: "update localai to the latest version v5.2.0,
port the patches"; deploy/localai/patches/v520/README.md).

Held here: both series name their files and v5.2.0 as their base; every patch is a mail under LocalAI's policy; the
engine carries every inner llama.cpp patch of engine-qwen4-fa (renumbered 1000 up, after LocalAI's own 0001-0090)
but those the README names as upstream's, plus the SYCL binary-op fix (1039); no inner patch keeps a number LocalAI's own could take; the engine's name.
The engine on llama.cpp master (the operator, 2026-12-08: "Llama.cpp switch to master and fix latest localai") is the
same series plus one commit that moves LLAMA_VERSION to master and carries the patches onto it, then the fixes made on
master alone (0036, inner 1040: a speech step the device has no room for answers no_room_on_device)."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
ENGINE = PATCHES / "staged" / "engine-520.series"
MASTER = PATCHES / "staged" / "engine-520-master.series"
SERVER = PATCHES / "v520" / "server.series"
OLD_ENGINE = PATCHES / "staged" / "engine-qwen4-fa.series"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
BASE = "238b1cbdb5d3c60cb33e62f3afef347c520a6921"   # LocalAI v5.2.0
INNER_DIR = "backend/cpp/llama-cpp/patches/"
UPSTREAM_HAS = {"0032-model-qwen4.patch"}           # qwen4_moe is in llama.cpp a4e5552d
NAME = "39a02113713c"
MASTER_NAME = "9aac1aeea700"
# made on master after its move, in no fallback: a speech step the device has no room for (inner 1040; PR #1308)
MASTER_ONLY = ["v520/engine/0036-fix-llama-cpp-a-speech-step-the-device-has-no-room-f.patch"]
# added on v5.2.0, not in qwen4-fa: the SYCL binary-op fix (v520/engine/0035; qwen4-launches' staged 0051, inner 0039)
ADDED_ON_520 = {"1039-sycl-bin-bcast-types.patch"}
LLAMA_MASTER = "7c02357ab206c079d3aa1a7b58fb8319126ac7c4"


def _lines(series: Path) -> tuple[str, list[str]]:
    text = series.read_text(encoding="utf-8")
    base = re.search(r"(?m)^base (\S+)$", text).group(1)
    return base, [l for l in text.splitlines() if l and not l.startswith("#") and not l.startswith("base ")]


def _inner_added(patch: Path) -> set[str]:
    """The inner patch files a LocalAI patch adds (new files under backend/cpp/llama-cpp/patches/)."""
    text = patch.read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^diff --git a/" + re.escape(INNER_DIR) + r"(\S+) b/\S+\nnew file mode", text))


def test_both_series_are_on_v5_2_0_and_name_files_that_exist():
    for series in (ENGINE, SERVER, MASTER):
        base, lines = _lines(series)
        assert base == BASE
        assert lines and all((PATCHES / l).is_file() for l in lines), series.name
        assert len(lines) == len(set(lines))
    assert _lines(ENGINE)[1][0] == _lines(SERVER)[1][0], "P1 heads both, one file"


def test_the_server_s_parking_floor_has_a_scope():
    """v5.2.0 asks every runtime setting for its scope in a cluster (core/config/setting_scopes.go's guard test):
    the server series gives our parking floor one, as each frontend's own, and says so in the docs table."""
    patches = "".join((PATCHES / l).read_text(encoding="utf-8") for l in _lines(SERVER)[1])
    assert re.search(r'(?m)^\+\t"park_host_floor_bytes": +"[^"]+",$', patches)
    assert "+| `park_host_floor_bytes` |" in patches


def test_every_patch_is_a_mail_under_localai_s_policy():
    for series in (ENGINE, SERVER, MASTER):
        for line in _lines(series)[1]:
            text = (PATCHES / line).read_text(encoding="utf-8")
            assert text.startswith("From 0000000000000000000000000000000000000000 "), line
            message = text[:text.index("\n---\n")]
            assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE), line


def test_the_engine_carries_every_inner_patch_of_qwen4_fa_renumbered():
    old = set()
    for line in _lines(OLD_ENGINE)[1]:
        old |= _inner_added(PATCHES / line)
    new = set()
    for line in _lines(ENGINE)[1]:
        new |= _inner_added(PATCHES / line)
    assert all(re.match(r"1\d{3}-", n) for n in new), "after LocalAI's own 0001-0090 in prepare.sh's glob order"
    carried = {"1" + n[1:] for n in old - UPSTREAM_HAS}
    want = carried | ADDED_ON_520
    assert new == want, (sorted(want - new), sorted(new - want))
    for gone in UPSTREAM_HAS:
        assert gone.split("-", 1)[0] in README or "qwen4_moe" in README


def test_the_readme_says_what_left_and_why():
    for said in ("c02884fb", "a4e5552d", "freeByStopping", "no fuzz", "invariant 12", "7c02357",
                 "0080-moe-cache-disk-host", "München", "choice B", "at-rest size", "#33697", "#33698", "1035",
                 "GGML_SYCL_DISABLE_TOP_K_MASK", "fallback", "park_host_floor_bytes", "option A", "1039",
                 "binbcast.cpp:319", "#32582", "ggml_sycl_bin_bcast_supports"):
        assert said in README, said


def test_the_engine_s_name_is_held():
    for series, name in ((ENGINE, NAME), (MASTER, MASTER_NAME)):
        done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                               "/nonexistent"], capture_output=True, text=True, check=False,
                              env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
        assert done.stdout.strip() == name, (series.name, done.stderr)


def _inner_deleted(patch: Path) -> set[str]:
    text = patch.read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^diff --git a/" + re.escape(INNER_DIR) + r"(\S+) b/\S+\ndeleted file mode", text))


def test_the_master_engine_is_the_engine_plus_one_commit_that_moves_llama_cpp_to_master():
    engine, master = _lines(ENGINE)[1], _lines(MASTER)[1]
    move = master[len(engine)]
    assert master[:len(engine)] == engine and master[len(engine) + 1:] == MASTER_ONLY
    last = (PATCHES / move).read_text(encoding="utf-8")
    assert re.search(r"(?m)^\+LLAMA_VERSION\?=" + LLAMA_MASTER + "$", last)
    assert re.search(r"(?m)^-LLAMA_VERSION\?=a4e5552d", last)
    before = set()
    for line in engine:
        before |= _inner_added(PATCHES / line)
    added, deleted = _inner_added(PATCHES / move), _inner_deleted(PATCHES / move)
    # master has the SYCL top-k mask kernel (#33697): our port leaves, its switch stays; 1035 keeps a group with the
    # RAM tier unpinned (master pins mmap'd experts in place, #33612)
    assert deleted == {"1033-sycl-top-k-mask.patch"} and deleted <= before
    assert added == {"1033-sycl-top-k-mask-switch.patch", "1035-moe-cache-host-tier-not-pinned.patch"}
    assert all(re.match(r"1\d{3}-", n) for n in added)
    switch = last[last.index("b/" + INNER_DIR + "1033-sycl-top-k-mask-switch.patch"):]
    assert "GGML_SYCL_DISABLE_TOP_K_MASK" in switch.split("\ndiff --git ", 1)[0]


def test_the_fixes_made_on_master_add_one_inner_patch_each_after_every_other():
    """0036 carries inner 1040 alone, numbered after every inner patch before it (prepare.sh's glob order)."""
    before = set()
    for line in _lines(MASTER)[1][:-len(MASTER_ONLY)]:
        before |= _inner_added(PATCHES / line)
    for line in MASTER_ONLY:
        added = _inner_added(PATCHES / line)
        assert added == {"1040-mtmd-omnivoice-no-room.patch"}, (line, added)
        assert max(before) < min(added)
        before |= added


def _carries_as_filed(patch: str, filed_path: Path) -> None:
    """Every changed line of the diff written out for upstream is in the carried patch, file for file."""
    carried = (PATCHES / patch).read_text(encoding="utf-8")
    filed = filed_path.read_text(encoding="utf-8")
    hunks = [l for l in filed.splitlines() if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]
    assert hunks and all(h in carried.splitlines() for h in hunks), patch
    assert carried.count("\ndiff --git ") + carried.startswith("diff --git ") == filed.count("diff --git "), patch


UPSTREAM = PATCHES.parent / "upstream"


def test_the_server_carries_b29_s_fix_as_filed():
    """B29 (2026-12-08): a cold first clinfo hid the B70 from /api/resources until the next restart. The server
    series carries the diff written out for upstream, line for line, after 0010."""
    lines = _lines(SERVER)[1]
    patch = "v520/server/0011-fix-xsysinfo-a-clinfo-that-failed-is-asked-again-not.patch"
    assert lines.index(patch) == lines.index(
        "v520/server/0010-fix-config-park_host_floor_bytes-is-kept-by-each-fro.patch") + 1
    _carries_as_filed(patch, UPSTREAM / "localai-clinfo-failure-kept" / "clinfo-failure-not-kept.diff")


def test_the_server_carries_b28_and_b27_s_fixes_as_filed():
    """B28 and B27 (2026-12-08, München: one LocalAI rebuild for B27, B28 and B29): the B70 read as integrated by
    its name, and the Raphael iGPU's GTT pool added to the VRAM totals. The series ends 0011, 0012 (B28, diff 1),
    0013 (B27, diff 2): B27's fix reads the memory kind B28's sets. The README names the tree after each."""
    lines = _lines(SERVER)[1]
    b28 = "v520/server/0012-fix-xsysinfo-a-GPU-whose-driver-says-its-memory-is-i.patch"
    b27 = "v520/server/0013-fix-xsysinfo-an-integrated-GPU-beside-a-discrete-one.patch"
    i = lines.index("v520/server/0011-fix-xsysinfo-a-clinfo-that-failed-is-asked-again-not.patch")
    assert lines[i:i + 3] == ["v520/server/0011-fix-xsysinfo-a-clinfo-that-failed-is-asked-again-not.patch", b28, b27]
    filed = UPSTREAM / "localai-integrated-gpu-beside-discrete"
    _carries_as_filed(b28, filed / "1-dedicated-memory-from-the-driver.diff")
    _carries_as_filed(b27, filed / "2-integrated-gpu-out-of-the-totals.diff")
    assert "`db6e0222` before 0014, `68ce6144` before 0013, `90d13fad` before 0012, `bcb67a05` before 0011" in README


def test_the_server_reports_raphael_s_512_mb():
    """B30 (2026-12-08, the operator: "AMD Raphael has only 512 MB", then "do it"): an APU's entry reports its
    carve-out as its VRAM and its GTT pool apart; the totals count both, so a host with only an APU is unchanged
    (#12058). Carried last, as 0014, with the spec of Raphael beside a B70."""
    lines = _lines(SERVER)[1]
    patch = "v520/server/0014-fix-xsysinfo-an-APU-s-carve-out-is-its-VRAM-its-GTT-.patch"
    assert lines.index(patch) == lines.index("v520/server/0013-fix-xsysinfo-an-integrated-GPU-beside-a-discrete-one.patch") + 1
    carried = (PATCHES / patch).read_text(encoding="utf-8")
    for said in ('json:"shared_pool_total,omitempty"', "func (g GPUMemoryInfo) UsableVRAM() uint64",
                 "modelDevices(plausibleDevices(usableMemory(gpus)))", "VRAMBytes: g.UsableVRAM()",
                 "reports Raphael's 512 MiB beside a discrete card, and keeps it out of the totals"):
        assert said in carried, said
    assert "`bf476753` before 0015, `db6e0222` before 0014" in README


def test_the_server_ignores_another_app_s_token_cookie():
    """B31 (2026-12-09, Bug via München: "I cannot install studio addon"): the browser-session check refused every
    request with a "token" cookie, and Open WebUI, on another port of the node's address, keeps its sign-in in one;
    cookies do not isolate ports. The server series ends with the diff written out for upstream, line for line:
    the cookie refuses only when it is a credential of this server, and counts as one where that cannot be told."""
    lines = _lines(SERVER)[1]
    patch = "v520/server/0015-fix-addons-another-app-s-token-cookie-does-not-refus.patch"
    assert lines.index(patch) == lines.index(
        "v520/server/0014-fix-xsysinfo-an-APU-s-carve-out-is-its-VRAM-its-GTT-.patch") + 1
    _carries_as_filed(patch, UPSTREAM / "localai-token-cookie-other-app" / "token-cookie-not-a-credential.diff")
    carried = (PATCHES / patch).read_text(encoding="utf-8")
    for said in ("func TokenCookieIsCredential(c echo.Context) bool", "c.Set(contextKeyCredentialCheck, credential)",
                 "if !launcherTab(c, s) && auth.TokenCookieIsCredential(c) {",
                 "return !errors.Is(err, gorm.ErrRecordNotFound)",
                 "accepts the tab with another application's token cookie",
                 "refuses any token cookie where the auth middleware did not run",
                 "refuses the session with a named key of this server in the token cookie"):
        assert said in carried, said
    assert "`53b00359` before 0016, `bf476753` before 0015," in README
    assert "The tree after 0015 is 53b00359." in " ".join(SERVER.read_text(encoding="utf-8").split())


# The engine live before the v5.2.0 update (54b5ded537bc, 2026-12-06 to 2026-12-08) and the v5.2.0 engine that
# carries all of it. The v520 port was carried from engine-qwen4-fa.series and left out five of the live engine's
# patches (found 2026-12-09, #64); engine-520-launches.series adds them back.
LIVE_ENGINE = PATCHES / "staged" / "engine-qwen4-launches.series"
LAUNCHES = PATCHES / "staged" / "engine-520-launches.series"
LAUNCHES_NAME = "23c894a110b0"
# the live engine's patches the port left out: staged patch -> its v520 commit (inner 1041-1045, in that order)
LEFT_OUT = {
    "staged/0047-llama-cpp-sycl-qwen4-hc-fusions.patch":
        "v520/engine/0037-perf-llama-cpp-SYCL-fuses-Qwen4-s-hyper-connection-s.patch",
    "staged/0048-llama-cpp-sycl-moe-small-launches.patch":
        "v520/engine/0038-perf-llama-cpp-SYCL-a-hybrid-MoE-s-small-decode-laun.patch",
    "staged/0049-llama-cpp-sycl-graph-execs-per-topology.patch":
        "v520/engine/0039-perf-llama-cpp-SYCL-graphs-one-executable-kept-per-l.patch",
    "staged/0050-llama-cpp-sycl-q8-1-block-sum.patch":
        "v520/engine/0040-fix-llama-cpp-SYCL-q8_1-block-sum-of-the-rounded-val.patch",
    "staged/0052-llama-cpp-sycl-graph-updatable-copies.patch":
        "v520/engine/0041-fix-llama-cpp-SYCL-graphs-a-recording-s-copies-are-k.patch",
}
# inner patches of the live engine that no v5.2.0 engine carries, each because upstream has it
LIVE_UPSTREAM_HAS = {
    "model-qwen4": "qwen4_moe",            # llama.cpp a4e5552d
    "sycl-top-k-mask": "#33697",           # master's kernel; 1033 keeps the switch (sycl-top-k-mask-switch)
}


def _inner_left(series: Path) -> dict[str, str]:
    """The inner patches a series leaves in LocalAI's tree: name without its number -> file."""
    left: dict[str, str] = {}
    for line in _lines(series)[1]:
        for gone in _inner_deleted(PATCHES / line):
            left.pop(gone.split("-", 1)[1].removesuffix(".patch"), None)
        for new in sorted(_inner_added(PATCHES / line)):
            left[new.split("-", 1)[1].removesuffix(".patch")] = new
    return left


def _inner_content(patch: Path) -> str:
    """The one inner patch file a LocalAI patch adds, as it lands in LocalAI's tree."""
    blocks = [b for b in patch.read_text(encoding="utf-8").split("\ndiff --git ")
              if b.startswith("a/" + INNER_DIR) and "\nnew file mode" in b]
    assert len(blocks) == 1, patch.name
    body = blocks[0].split("\n@@", 1)[1].split("\n", 1)[1]
    return "\n".join(l[1:] for l in body.split("\n") if l.startswith("+"))


def _added_lines(inner: str) -> list[str]:
    code = inner[inner.index("\ndiff --git"):]
    return sorted(l[1:] for l in code.split("\n") if l.startswith("+") and not l.startswith("+++"))


def test_every_inner_patch_of_the_live_engine_is_carried_into_the_v520_engine():
    """A port carries what is LIVE: every inner llama.cpp patch of the engine before the update is in its v5.2.0
    successor under the same name, or upstream has it and the README says so. 9aac1aeea700 (engine-520-master)
    lacks exactly the five LEFT_OUT; engine-520-launches lacks none."""
    live, launches, master = _inner_left(LIVE_ENGINE), _inner_left(LAUNCHES), _inner_left(MASTER)
    assert set(LIVE_UPSTREAM_HAS) <= set(live) and not set(LIVE_UPSTREAM_HAS) & set(launches)
    assert set(live) - set(LIVE_UPSTREAM_HAS) <= set(launches), sorted(set(live) - set(launches))
    left_out = {next(iter(_inner_added(PATCHES / old))).split("-", 1)[1].removesuffix(".patch") for old in LEFT_OUT}
    assert set(live) - set(LIVE_UPSTREAM_HAS) - set(master) == left_out
    assert "sycl-top-k-mask-switch" in launches
    for said in LIVE_UPSTREAM_HAS.values():
        assert said in README, said


def test_the_launches_engine_is_master_plus_the_five_patches_the_port_left_out():
    """engine-520-launches = engine-520-master (9aac1aeea700) + one commit per left-out patch, in qwen4-launches'
    order, each adding its inner patch renumbered after every other (1041-1045: 1035 and 1040 were taken)."""
    master, launches = _lines(MASTER), _lines(LAUNCHES)
    assert launches[0] == master[0] == BASE
    assert launches[1] == master[1] + list(LEFT_OUT.values())
    assert [l for l in _lines(LIVE_ENGINE)[1] if l in LEFT_OUT] == list(LEFT_OUT)
    before = set()
    for line in master[1]:
        before |= _inner_added(PATCHES / line)
    for number, (old, new) in enumerate(LEFT_OUT.items(), start=1041):
        (old_inner,), (new_inner,) = _inner_added(PATCHES / old), _inner_added(PATCHES / new)
        assert new_inner == f"{number}-{old_inner.split('-', 1)[1]}" and max(before) < new_inner
        before.add(new_inner)


def test_each_left_out_patch_is_carried_with_the_same_change():
    """The carried inner patch keeps its description and adds the very lines the live one added. The one exception
    is 1042's concat tests: master has CUDA's (#33463, #33389), so those lines are not added twice."""
    for old, new in LEFT_OUT.items():
        was, now = _inner_content(PATCHES / old), _inner_content(PATCHES / new)
        assert now.split("\n", 1)[0] == was.split("\n", 1)[0], new
        assert "Rebased 2026-12-09 onto llama.cpp master 7c02357" in now, new
        added_was, added_now = _added_lines(was), _added_lines(now)
        missing = list(added_was)
        for line in added_now:
            assert line in missing, (new, line)
            missing.remove(line)
        if "moe-small-launches" in old:
            assert missing and all(not l.strip() or l.strip() == "}" or l.strip().startswith("//")
                                   or "test_concat(" in l or l.strip().startswith("for (int64_t ne3") for l in missing)
        else:
            assert not missing, (new, missing)
    switches = "".join((PATCHES / p).read_text(encoding="utf-8") for p in LEFT_OUT.values())
    for switch in ("GGML_SYCL_ENABLE_FUSION", "GGML_SYCL_DISABLE_MMVF", "GGML_SYCL_GRAPH_EXECS",
                   "GGML_SYCL_Q8_1_INPUT_SUM"):
        assert switch in switches, switch


def test_the_launches_engine_is_a_series_of_mails_with_its_name_held():
    base, lines = _lines(LAUNCHES)
    assert base == BASE and all((PATCHES / l).is_file() for l in lines) and len(lines) == len(set(lines))
    for line in lines:
        text = (PATCHES / line).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), line
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")],
                             re.MULTILINE | re.IGNORECASE)
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                           "/nonexistent"], capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(LAUNCHES), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == LAUNCHES_NAME, done.stderr
    assert LAUNCHES_NAME in README and "engine-520-launches" in README
    assert "| P1 + 40 | `e89f2589` (`6a50f490` before 0037) |" in README


def test_each_carried_patch_says_what_it_passed_on_the_cpu_device():
    """München asked for the name once test-backend-ops passes on SYCL's CPU device (2026-12-09): each carried
    commit says which cases it passed there and what only a card can run, and claims no card run."""
    for new in LEFT_OUT.values():
        text = (PATCHES / new).read_text(encoding="utf-8")
        said = " ".join(text[:text.index("\n---\n")].split())
        assert "On SYCL's OpenCL CPU device, the carried tree's test-backend-ops:" in said, new
        assert re.search(r"\b(\d+)/\1\b", said[said.index("the carried tree's"):]), new
    q8 = (PATCHES / LEFT_OUT["staged/0050-llama-cpp-sycl-q8-1-block-sum.patch"]).read_text(encoding="utf-8")
    assert "FLASH_ATTN_EXT stops on SIGFPE" in " ".join(q8.split())


def test_the_server_offers_llama_cpp_for_diarization():
    """#70 (2026-12-09, the operator: "I want to load a parakeet model in localai with our llama.cpp engine"): the
    server's capability table lets llama-cpp answer Diarize, and a model that declares known_usecases:
    [diarization] is offered for it; the backend's default usecase stays chat. Carried last, as 0016."""
    lines = _lines(SERVER)[1]
    patch = "v520/server/0016-feat-config-llama-cpp-answers-speaker-diarization-Ne.patch"
    assert lines[-1] == patch
    assert lines[-2] == "v520/server/0015-fix-addons-another-app-s-token-cookie-does-not-refus.patch"
    carried = (PATCHES / patch).read_text(encoding="utf-8")
    for said in ("MethodAudioTranscription, MethodAudioToAudioStream, MethodDiarize},",
                 "UsecaseTranscript, UsecaseRealtimeAudio, UsecaseDiarization},",
                 'Describe("llama-cpp diarization"', "known_usecases: [diarization]"):
        assert said in carried, said
    assert not re.search(r"(?m)^\+.*DefaultUsecases:", carried), "the default usecase is not touched"
    assert "| server (`server.series`) | the same | P1 + 15 | `89fbd5e8` (`53b00359` before 0016," in README
    assert "The tree after 0016 is 89fbd5e8." in " ".join(SERVER.read_text(encoding="utf-8").split())


# Speaker diarization on our engine (#69, #70; the operator, 2026-12-09: "I want to load a parakeet model in localai
# with our llama.cpp engine", "because of the many memory management and performance improvements").
SPEECH = PATCHES / "staged" / "engine-520-speech.series"
SPEECH_NAME = "12008e68e3f4"
SPEECH_ADDS = {   # commit -> the inner patch it adds (None: the backend's own files)
    "v520/engine/0042-feat-llama-cpp-Nemotron-3-Diarization-as-a-llama.cpp.patch": "1046-parakeet-diarization.patch",
    "v520/engine/0043-fix-llama-cpp-test-llama-archs-skips-OmniVoice-whose.patch": "1047-tests-archs-skip-omnivoice.patch",
    "v520/engine/0044-feat-llama-cpp-the-Diarize-RPC-for-a-speaker-diariza.patch": None,
}
# what goes to llama.cpp and to LocalAI upstream names nothing of ours (tests/test_upstream_reports_ready_to_file.py)
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")


def _added_code(patch: Path) -> str:
    """The lines a LocalAI patch adds, without its mail header (the From: line names the author)."""
    text = patch.read_text(encoding="utf-8")
    return "\n".join(l[1:] for l in text[text.index("\n---\n"):].split("\n") if l.startswith("+") and not l.startswith("+++"))


def test_the_speech_engine_is_launches_plus_diarization():
    """engine-520-speech = engine-520-launches (23c894a110b0) + 0042-0044, with the inner patches numbered after
    every other (1046, 1047); 0044 adds the backend's files and no inner patch."""
    launches, speech = _lines(LAUNCHES), _lines(SPEECH)
    assert speech[0] == launches[0] == BASE
    assert speech[1] == launches[1] + list(SPEECH_ADDS)
    before = set()
    for line in launches[1]:
        before |= _inner_added(PATCHES / line)
    for line, inner in SPEECH_ADDS.items():
        added = _inner_added(PATCHES / line)
        if inner is None:
            assert not added, line
        else:
            assert added == {inner} and max(before) < inner, line
            before.add(inner)


def test_inner_1046_reads_parakeet_cpp_s_file_as_shipped_and_says_what_it_checked():
    inner = _inner_content(PATCHES / "v520/engine/0042-feat-llama-cpp-Nemotron-3-Diarization-as-a-llama.cpp.patch")
    for said in ("LLM_ARCH_PARAKEET", "parakeet_adapt", "bool common_diarize_pcm(", "compress_spkcache",
                 "tests/test-diarize.cpp", "tools/diarize/diarize.cpp",
                 # the flag column contiguous: SYCL's SCALE reads its source flat, so the graph stays on the device
                 "ggml_tensor * flag = ggml_cont(ctx0, ggml_view_2d(",
                 "Per-feature normalization", "the 5 segments identical", "f16 848 ms against parakeet.cpp's 833 ms",
                 "segments identical to parakeet.cpp's with that file", "It is the card's to run."):
        assert said in " ".join(inner.split()) or said in inner, said
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_inner_1047_skips_omnivoice_in_the_archs_test():
    """test-llama-archs stopped at omnivoice (exit 255) and tested nothing after it, parakeet's skip included."""
    inner = _inner_content(PATCHES / "v520/engine/0043-fix-llama-cpp-test-llama-archs-skips-OmniVoice-whose.patch")
    assert "+    if (arch == LLM_ARCH_OMNIVOICE) {\n+        return false;" in inner
    assert "all 162 tests passed" in inner and inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_the_backend_answers_diarize_and_nothing_else_for_a_diarizer():
    """0044: Diarize for a parakeet file, refusals by name, the other RPCs Unimplemented, Free and Status by the park;
    prepare.sh switches it on only for a llama.cpp that has it, and the reply logic has its unit test."""
    patch = PATCHES / "v520/engine/0044-feat-llama-cpp-the-Diarize-RPC-for-a-speaker-diariza.patch"
    code = _added_code(patch)
    for said in ("grpc::Status Diarize(", "#if LOCALAI_HAS_DIARIZE", "gguf_is_parakeet(params.model.path)",
                 "include_sounds: this backend has no sound-event model", "it answers Diarize only",
                 "diarize_postprocess(", "freeDiarizer(", "statusDiarizer(",
                 'grep -q "common_diarize_pcm" llama.cpp/common/diarize.h', "#define LOCALAI_HAS_DIARIZE ${HAS_DIARIZE}",
                 "add_test(NAME diarize_reply_test COMMAND diarize_reply_test)", "cp -r diarize_model.h"):
        assert said in code, said
    # every RPC a chat model answers refuses a diarizer first, after its auth check
    assert code.count("if (loaded_diarizer) return diarizer_only();") == 14
    text = patch.read_text(encoding="utf-8")
    for new in ("diarize_reply.h", "diarize_reply_test.cpp", "diarize_model.h"):
        assert re.search(rf"(?m)^diff --git a/backend/cpp/llama-cpp/{new} b/\S+\nnew file mode", text), new
    for word in PRIVATE:
        assert word not in code, word


def test_the_speech_engine_is_a_series_of_mails_with_its_name_held():
    base, lines = _lines(SPEECH)
    assert base == BASE and all((PATCHES / l).is_file() for l in lines) and len(lines) == len(set(lines))
    for line in SPEECH_ADDS:
        text = (PATCHES / line).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), line
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")],
                             re.MULTILINE | re.IGNORECASE)
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                           "/nonexistent"], capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SPEECH), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == SPEECH_NAME, done.stderr
    assert SPEECH_NAME in README and "engine-520-speech" in README
    assert "| P1 + 43 | `b91bef7c` (`e89f2589` before 0042) |" in README
    assert "The swap needs the operator's own word" in README


# The speaker encoder on our engine (#72, 2026-12-09): the live parakeet-cpp diarization entry names voice-detect's
# WeSpeaker ResNet34 GGUF as its speaker_model; the engine reads it, and the backend names known voices, gives
# speaker profiles and answers VoiceEmbed and VoiceVerify as parakeet-cpp does. A later engine than the armed one.
SPEAKER = PATCHES / "staged" / "engine-520-speaker.series"
SPEAKER_NAME = "2447394608c5"
SPEAKER_ADDS = {
    "v520/engine/0045-feat-llama-cpp-WeSpeaker-s-ResNet34-speaker-encoder-.patch": "1048-voicedetect-speaker-encoder.patch",
    "v520/engine/0046-feat-llama-cpp-a-diarizer-s-speaker_model-known-voic.patch": None,
}
SERVER_SPEAKER = PATCHES / "v520" / "server-speaker.series"
SERVER_0017 = "v520/server/0017-feat-config-llama-cpp-answers-speaker-recognition-fo.patch"


def test_the_speaker_engine_is_the_speech_engine_plus_a_speaker_encoder():
    """engine-520-speaker = engine-520-speech (12008e68e3f4, armed) + 0045-0046; inner 1048 is numbered after every
    other; the armed series is not touched."""
    speech, speaker = _lines(SPEECH), _lines(SPEAKER)
    assert speaker[0] == speech[0] == BASE
    assert speaker[1] == speech[1] + list(SPEAKER_ADDS)
    before = set()
    for line in speech[1]:
        before |= _inner_added(PATCHES / line)
    for line, inner in SPEAKER_ADDS.items():
        added = _inner_added(PATCHES / line)
        if inner is None:
            assert not added, line
        else:
            assert added == {inner} and max(before) < inner, line
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                           "/nonexistent"], capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SPEECH), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == SPEECH_NAME, "the armed engine keeps its name"


def test_inner_1048_reads_voice_detect_s_file_as_shipped_and_says_what_it_checked():
    inner = _inner_content(PATCHES / "v520/engine/0045-feat-llama-cpp-WeSpeaker-s-ResNet34-speaker-encoder-.patch")
    flat = " ".join(inner.split())
    for said in ("LLM_ARCH_VOICEDETECT", "void llama_model_loader::voicedetect_adapt()", "bool common_speaker_embed(",
                 "tests/test-speaker.cpp", "src/models/voicedetect.cpp",
                 # another voice-detect model is refused by name, never approximated
                 "this engine runs the \"", "is not one the ResNet manifest names",
                 # the direct conv by default: its memory is the activations', not nine times the input's
                 "ggml_conv_2d_direct(ctx, w, x, stride, stride, pad, pad, 1, 1)", "LLAMA_VOICEDETECT_IM2COL",
                 "the FBank identical byte for byte", "the embedding at cosine 1.00000000",
                 "the card measures both paths", "test-llama-archs passes (162 tests)",
                 "The inner patch applies with patch -p1 after 1047."):
        assert said in flat or said in inner, said
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_the_backend_names_voices_and_answers_voice_embed_and_verify_for_a_diarizer():
    """0046: a diarizer's speaker_model is loaded beside it and parks with it; Diarize names known voices and gives
    profiles; VoiceEmbed and VoiceVerify are served; the naming and the audio input have their unit tests; a
    llama.cpp without the architecture fails a speaker_model's load and says why."""
    patch = PATCHES / "v520/engine/0046-feat-llama-cpp-a-diarizer-s-speaker_model-known-voic.patch"
    code = _added_code(patch)
    for said in ("grpc::Status VoiceEmbed(", "grpc::Status VoiceVerify(", "speaker_identify_offline(",
                 "speaker_profiles_json(", "speaker_registry_from_voices(", "check_registry_for_encoder(",
                 "llama-cpp: anti-spoofing is not supported",
                 "llama-cpp: no speaker encoder loaded; set speaker_model to a voice-detect speaker model GGUF",
                 "speaker_model needs a llama.cpp with the voicedetect architecture (common/speaker.h)",
                 # LocalAI's own conversion, and nothing else, for anything that is not a 16 kHz mono 16-bit WAV
                 '"-format", "s16le", "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le"', "LOCALAI_FFMPEG_PATH",
                 'grep -q "common_speaker_embed" llama.cpp/common/speaker.h', "#define LOCALAI_HAS_SPEAKER ${HAS_SPEAKER}",
                 "add_test(NAME speaker_naming_test COMMAND speaker_naming_test)",
                 "add_test(NAME audio_input_test COMMAND audio_input_test)",
                 "names kept through min_duration_off and min_duration_on"):
        assert said in code, said
    text = patch.read_text(encoding="utf-8")
    for new in ("speaker_naming.h", "speaker_naming_test.cpp", "audio_input.h", "audio_input_test.cpp"):
        assert re.search(rf"(?m)^diff --git a/backend/cpp/llama-cpp/{new} b/\S+\nnew file mode", text), new
    said = " ".join(text[text.index("\n\n"):text.index("\n---\n")].replace("Assisted-by: Claude Code", "").split())
    for checked in ("3,000 random recordings: no difference", "VoiceEmbed at cosine 1.00000000",
                    "also without the architecture"):
        assert checked in said, checked
    for word in PRIVATE:
        assert word not in code and word not in said, word


def test_the_speaker_engine_is_a_series_of_mails_with_its_name_held():
    base, lines = _lines(SPEAKER)
    assert base == BASE and all((PATCHES / l).is_file() for l in lines) and len(lines) == len(set(lines))
    for line in list(SPEAKER_ADDS) + [SERVER_0017]:
        text = (PATCHES / line).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), line
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")],
                             re.MULTILINE | re.IGNORECASE)
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                           "/nonexistent"], capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SPEAKER), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == SPEAKER_NAME, done.stderr
    assert SPEAKER_NAME in README and "engine-520-speaker" in README
    assert "| P1 + 45 | `a75dc8c7` (`b91bef7c` before 0045) |" in README
    assert "the tree after 0046 is a75dc8c7" in " ".join(SPEAKER.read_text(encoding="utf-8").split())


def test_the_speaker_server_is_the_armed_server_plus_speaker_recognition():
    """server-speaker.series = server.series (the armed server, tree 89fbd5e8) + 0017: llama-cpp lists VoiceEmbed,
    VoiceVerify and speaker_recognition, not VoiceAnalyze; the default usecase stays chat. server.series is
    untouched until the speaker engine moves."""
    server, speaker = _lines(SERVER), _lines(SERVER_SPEAKER)
    assert speaker[0] == server[0] == BASE
    assert speaker[1] == server[1] + [SERVER_0017]
    assert server[1][-1] == "v520/server/0016-feat-config-llama-cpp-answers-speaker-diarization-Ne.patch"
    carried = (PATCHES / SERVER_0017).read_text(encoding="utf-8")
    for said in ("MethodDiarize, MethodVoiceEmbed, MethodVoiceVerify},",
                 "UsecaseRealtimeAudio, UsecaseDiarization, UsecaseSpeakerRecognition},",
                 "known_usecases: [diarization, speaker_recognition]",
                 "Expect(capability.GRPCMethods).NotTo(ContainElement(MethodVoiceAnalyze))"):
        assert said in carried, said
    assert not re.search(r"(?m)^\+.*DefaultUsecases:", carried), "the default usecase is not touched"
    assert "The tree after 0017 is feb41561." in " ".join(SERVER_SPEAKER.read_text(encoding="utf-8").split())
    # the mail's From: line names the author, and LocalAI's policy asks for "Assisted-by: Claude Code"
    body = carried[carried.index("\n\n"):].replace("Assisted-by: Claude Code", "")
    for word in PRIVATE:
        assert word not in body, word


# The speaker engine's second cut (#73, 2026-12-09), after München's card rows on 2447394608c5: im2col by default
# (6.4 times faster on the B70), VoiceEmbed's fingerprint, a failed diarization UNKNOWN as parakeet-cpp's.
SPEAKER_IM2COL = PATCHES / "staged" / "engine-520-speaker-im2col.series"
SPEAKER_IM2COL_NAME = "35690b244979"
SPEAKER_IM2COL_ADDS = {
    "v520/engine/0047-perf-llama-cpp-the-WeSpeaker-encoder-s-convolutions-.patch": "1049-voicedetect-im2col-default.patch",
    "v520/engine/0048-fix-llama-cpp-VoiceEmbed-reports-its-encoder-s-finge.patch": None,
}


def test_the_second_cut_is_the_measured_speaker_engine_plus_two_commits():
    """The measured series (2447394608c5) is kept as München ran it; the second cut adds 0047-0048 after it."""
    speaker, cut = _lines(SPEAKER), _lines(SPEAKER_IM2COL)
    assert cut[0] == speaker[0] == BASE
    assert cut[1] == speaker[1] + list(SPEAKER_IM2COL_ADDS)
    before = set()
    for line in speaker[1]:
        before |= _inner_added(PATCHES / line)
    for line, inner in SPEAKER_IM2COL_ADDS.items():
        added = _inner_added(PATCHES / line)
        assert added == ({inner} if inner else set()), line
        if inner:
            assert max(before) < inner, line
    for series, name in ((SPEAKER, SPEAKER_NAME), (SPEAKER_IM2COL, SPEAKER_IM2COL_NAME)):
        done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                               "/nonexistent"], capture_output=True, text=True, check=False,
                              env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
        assert done.stdout.strip() == name, done.stderr
    assert SPEAKER_IM2COL_NAME in README and "engine-520-speaker-im2col" in README
    assert "| P1 + 47 | `4926a734` (`a75dc8c7` before 0047) |" in README
    assert "the tree after 0048 is 4926a734" in " ".join(SPEAKER_IM2COL.read_text(encoding="utf-8").split())


def test_inner_1049_makes_im2col_the_default_and_keeps_the_direct_convolution():
    inner = _inner_content(PATCHES / "v520/engine/0047-perf-llama-cpp-the-WeSpeaker-encoder-s-convolutions-.patch")
    flat = " ".join(inner.split())
    assert "+        return e == nullptr || e[0] != '0';" in inner
    assert "-        return e != nullptr && e[0] == '1';" in inner
    for said in ("im2col 15.6 ms, direct 100.0 ms", "LLAMA_VOICEDETECT_IM2COL=0 takes the direct convolution",
                 "about 2.5 times the direct one's", "a verification distance moves by about 1e-4",
                 "test-speaker passes with either path", "The inner patch applies with patch -p1 after 1048."):
        assert said in flat, said
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_voice_embed_reports_the_fingerprint_and_a_failed_diarization_is_unknown():
    patch = PATCHES / "v520/engine/0048-fix-llama-cpp-VoiceEmbed-reports-its-encoder-s-finge.patch"
    code = _added_code(patch)
    for said in ("response->set_encoder_family(enc.family);", "response->set_encoder_weights(enc.identity);",
                 'return grpc::Status(grpc::StatusCode::UNKNOWN, "llama-cpp: diarize failed: " + why);'):
        assert said in code, said
    removed = "\n".join(l[1:] for l in patch.read_text(encoding="utf-8").split("\n") if l.startswith("-") and not l.startswith("---"))
    assert removed.count('grpc::StatusCode::INTERNAL, "llama-cpp: diarize failed: "') == 2
    assert 'grpc::StatusCode::INTERNAL, std::string("llama-cpp: diarize failed: ")' in removed
    assert "diarize failed" not in code.replace('"llama-cpp: diarize failed: " + why', "")
    for word in PRIVATE:
        assert word not in code, word


# Speech to text on our engine (#74 route C, 2026-12-09): the live STT file (Parakeet TDT 0.6B v3, parakeet.cpp's GGUF
# as shipped) read by llama.cpp, and the backend answering AudioTranscription as parakeet-cpp does, with the diarizer
# and the speaker encoder beside it. A later engine than 35690b244979, whose series is kept as München runs it.
STT = PATCHES / "staged" / "engine-520-stt.series"
STT_NAME = "8806d90cd2f7"
STT_0049 = "v520/engine/0049-feat-llama-cpp-Parakeet-TDT-speech-recognition-as-a-.patch"
STT_0050 = "v520/engine/0050-feat-llama-cpp-AudioTranscription-for-a-Parakeet-TDT.patch"
STT_ADDS = {STT_0049: "1050-parakeet-tdt-asr.patch", STT_0050: None}


def test_the_stt_engine_is_the_second_cut_plus_two_commits():
    """engine-520-stt = engine-520-speaker-im2col (35690b244979, unchanged) + 0049-0050; 1050 after every other
    inner patch; the server is server-speaker.series, unchanged."""
    cut, stt = _lines(SPEAKER_IM2COL), _lines(STT)
    assert stt[0] == cut[0] == BASE
    assert stt[1] == cut[1] + list(STT_ADDS)
    before = set()
    for line in cut[1]:
        before |= _inner_added(PATCHES / line)
    for line, inner in STT_ADDS.items():
        assert _inner_added(PATCHES / line) == ({inner} if inner else set()), line
        if inner:
            assert max(before) < inner, line
    for series, name in ((SPEAKER_IM2COL, SPEAKER_IM2COL_NAME), (STT, STT_NAME)):
        done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                               "/nonexistent"], capture_output=True, text=True, check=False,
                              env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
        assert done.stdout.strip() == name, done.stderr
    assert STT_NAME in README and "engine-520-stt" in README
    assert "| P1 + 49 | `6803eeeb` (`bb000614` before 0050) |" in README
    assert "the tree after 0050 is 6803eeeb" in " ".join(STT.read_text(encoding="utf-8").split())
    for line in STT_ADDS:
        text = (PATCHES / line).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), line
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")],
                             re.MULTILINE | re.IGNORECASE)
        body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
        for word in PRIVATE:
            assert word not in body, (line, word)


def test_inner_1050_reads_the_tdt_file_as_shipped_and_says_what_it_checked():
    inner = _inner_content(PATCHES / STT_0049)
    flat = " ".join(inner.split())
    for said in ('(parakeet.arch "tdt" or "hybrid_tdt_ctc"', "A streaming, prompted or ternary file is refused by name",
                 "LLAMA_PARAKEET_ATT_CONTEXT", "LLAMA_PARAKEET_SUB_TILE", "build their im2col in F32",
                 "the same text, token ids, token times and word times on every clip",
                 "The inner patch applies with patch -p1 after 1049."):
        assert said in flat, said
    for path in ("src/models/parakeet-asr.cpp", "common/transcribe.cpp", "tests/test-transcribe.cpp",
                 "tools/transcribe/transcribe.cpp"):
        assert f"diff --git a/{path} b/{path}\nnew file mode" in inner, path
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_the_backend_transcribes_as_parakeet_cpp_with_its_companions():
    patch = PATCHES / STT_0050
    code = _added_code(patch)
    for said in ('"llama-cpp: streaming transcription unsupported: loaded model is not a cache-aware streaming model"',
                 "speech recognition needs a llama.cpp with the parakeet TDT recognizer (common/transcribe.h)",
                 "#define LOCALAI_HAS_TRANSCRIBE ${HAS_TRANSCRIBE}", "asr_assign_speakers_go",
                 "add_executable(transcribe_reply_test", "llama-cpp: TranscriptRequest.dst (audio path) is required"):
        assert said in code, said
    # every option parakeet-cpp reads for a recognizer is served, refused by name or logged as not used
    for option in ("diarization_model", "speaker_model", "segment_gap_threshold", "asr_model", "vad_model",
                   "guard_", "bundle_asr", "sound_model", "batch_max_size", "diarization_latency"):
        assert option in code, option
    for word in PRIVATE:
        assert word not in code, word


# Voice activity detection on our engine (#74 route C step 2, 2026-12-09): the live VAD entry's weights (Silero VAD, the
# ONNX model silero-vad loads, converted by tools/silero_vad_gguf.py) run by llama.cpp, the backend answering VAD as
# silero-vad does. A later engine than 8806d90cd2f7, whose series is kept as München runs it.
VAD = PATCHES / "staged" / "engine-520-vad.series"
VAD_NAME = "99eabaac03b9"
VAD_0051 = "v520/engine/0051-feat-llama-cpp-Silero-VAD-as-a-llama.cpp-component-t.patch"
VAD_0052 = "v520/engine/0052-feat-llama-cpp-VAD-for-a-Silero-VAD-model-as-silero-.patch"
VAD_ADDS = {VAD_0051: "1051-silero-vad.patch", VAD_0052: None}
SERVER_VAD = PATCHES / "v520" / "server-vad.series"
SERVER_0018 = "v520/server/0018-feat-config-llama-cpp-answers-VAD-for-a-Silero-VAD-m.patch"


def test_the_vad_engine_is_the_stt_engine_plus_two_commits():
    """engine-520-vad = engine-520-stt (8806d90cd2f7, unchanged) + 0051-0052; 1051 after every other inner patch."""
    stt, vad = _lines(STT), _lines(VAD)
    assert vad[0] == stt[0] == BASE
    assert vad[1] == stt[1] + list(VAD_ADDS)
    before = set()
    for line in stt[1]:
        before |= _inner_added(PATCHES / line)
    for line, inner in VAD_ADDS.items():
        assert _inner_added(PATCHES / line) == ({inner} if inner else set()), line
        if inner:
            assert max(before) < inner, line
    for series, name in ((STT, STT_NAME), (VAD, VAD_NAME)):
        done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16",
                               "/nonexistent"], capture_output=True, text=True, check=False,
                              env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
        assert done.stdout.strip() == name, done.stderr
    assert VAD_NAME in README and "engine-520-vad" in README
    assert "| P1 + 51 | `67272d47` (`988a7249` before 0052) |" in README
    assert "the tree after 0052 is 67272d47" in " ".join(VAD.read_text(encoding="utf-8").split())
    for line in [*VAD_ADDS, SERVER_0018]:
        text = (PATCHES / line).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), line
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")],
                             re.MULTILINE | re.IGNORECASE)
        body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
        for word in PRIVATE:
            assert word not in body, (line, word)


def test_inner_1051_is_silero_vad_cut_as_silero_vad_go_cuts_it_and_says_what_it_checked():
    inner = _inner_content(PATCHES / VAD_0051)
    flat = " ".join(inner.split())
    for said in ('general.architecture "silero_vad"', "silero-vad-go's Detector", "the same segments on every clip",
                 "probabilities within 2.5e-6", "The inner patch applies with patch -p1 after 1050."):
        assert said in flat, said
    for path in ("common/vad.cpp", "common/vad.h", "tests/test-vad.cpp"):
        assert f"diff --git a/{path} b/{path}\nnew file mode" in inner, path
    assert "VAD_BATCH = 1024" in inner and "common_vad_n_windows" in inner
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_the_backend_answers_vad_as_silero_vad_and_nothing_else():
    code = _added_code(PATCHES / VAD_0052)
    for said in ("#define LOCALAI_HAS_VAD ${HAS_VAD}", "add_executable(vad_reply_test", "common_vad_is_silero(params.model.path)",
                 "grpc::Status VAD(ServerContext* context, const backend::VADRequest* request",
                 '"llama-cpp: detect: not enough samples"', "invalid Threshold: should be in range (0, 1)",
                 "if (loaded_vad) return diarizer_only();", "min_silence_duration_ms", "speech_pad_ms"):
        assert said in code, said
    for word in PRIVATE:
        assert word not in code, word


def test_the_vad_server_is_the_speaker_server_plus_vad():
    """server-vad.series = server-speaker.series (feb41561) + 0018: llama-cpp lists VAD and the vad usecase; the
    default stays chat; server.series and server-speaker.series are untouched."""
    speaker, vad = _lines(SERVER_SPEAKER), _lines(SERVER_VAD)
    assert vad[0] == speaker[0] == BASE
    assert vad[1] == speaker[1] + [SERVER_0018]
    carried = (PATCHES / SERVER_0018).read_text(encoding="utf-8")
    for said in ("MethodVoiceEmbed, MethodVoiceVerify, MethodVAD},", "UsecaseSpeakerRecognition, UsecaseVAD},",
                 "known_usecases: [vad]", "Expect(BuildUsecaseFilterFn(FLAG_VAD)(\"silero-vad\", cfg)).To(BeTrue())"):
        assert said in carried, said
    assert not re.search(r"(?m)^\+.*DefaultUsecases:", carried), "the default usecase is not touched"
    assert "The tree after 0018 is c5750f12." in " ".join(SERVER_VAD.read_text(encoding="utf-8").split())
    assert "| P1 + 17 | `c5750f12` (`feb41561` before 0018) |" in README


# One model for speech (#74 route C step 3, 2026-12-09): a speech model's vad_model answers VAD beside it.
SPEECH_ONE = PATCHES / "staged" / "engine-520-speech-one.series"
SPEECH_ONE_NAME = "e7ef06488d15"
SPEECH_ONE_0053 = "v520/engine/0053-feat-llama-cpp-a-speech-model-s-vad_model-answers-VA.patch"


def test_the_one_model_engine_is_the_vad_engine_plus_the_vad_companion():
    vad, one = _lines(VAD), _lines(SPEECH_ONE)
    assert one[0] == vad[0] == BASE
    assert one[1] == vad[1] + [SPEECH_ONE_0053]
    assert _inner_added(PATCHES / SPEECH_ONE_0053) == set()
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SPEECH_ONE), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == SPEECH_ONE_NAME, done.stderr
    assert SPEECH_ONE_NAME in README and "| P1 + 52 | `6ef227aa` (`67272d47` before 0053) |" in README
    assert "The tree after 0053 is 6ef227aa." in " ".join(SPEECH_ONE.read_text(encoding="utf-8").split())
    text = (PATCHES / SPEECH_ONE_0053).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
    for word in PRIVATE:
        assert word not in body, word


def test_vad_model_answers_vad_beside_a_speech_model_and_says_the_transcription_is_not_cut():
    code = _added_code(PATCHES / SPEECH_ONE_0053)
    for said in ('o.vad_model         = option(opts, "vad_model", present);',
                 "loaded = diarizer.load_vad(vad_path, params.cpuparams.n_threads, err);",
                 "the transcription is not cut by it", "if (!loaded_vad && !(loaded_diarizer && diarizer.has_vad()))",
                 'k != "vad_model"', "vad_component names a component of a bundle GGUF",
                 "vad: cutting the transcription by voice activity is not served"):
        assert said in code, said
    for word in PRIVATE:
        assert word not in code, word


# Speech as the live entries answer it (#74 route C, 2026-12-09): the live VAD entry is audio-cpp-silero-vad (LocalAI's
# audio-cpp backend, its bundled silero_vad: Silero VAD 6.2, cut as get_speech_timestamps), not the silero-vad backend
# 0051-0053 answer as. 0054 answers as the live entry; the earlier series are kept as written.
SPEECH_VAD62 = PATCHES / "staged" / "engine-520-speech-vad62.series"
SPEECH_VAD62_NAME = "2e4a80fb0fc3"
VAD62_0054 = "v520/engine/0054-feat-llama-cpp-VAD-answers-as-audio-cpp-s-bundled-si.patch"


def test_the_vad62_engine_is_the_one_model_engine_plus_audio_cpps_cut():
    one, v62 = _lines(SPEECH_ONE), _lines(SPEECH_VAD62)
    assert v62[0] == one[0] == BASE
    assert v62[1] == one[1] + [VAD62_0054]
    assert _inner_added(PATCHES / VAD62_0054) == {"1052-vad-speech-timestamps.patch"}
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SPEECH_VAD62), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == SPEECH_VAD62_NAME, done.stderr
    assert SPEECH_VAD62_NAME in README and "| P1 + 53 | `41946810` (`6ef227aa` before 0054) |" in README
    assert "The tree after 0054 is 41946810." in " ".join(SPEECH_VAD62.read_text(encoding="utf-8").split())
    assert "Wrong reference (found 2026-12-09)" in README
    text = (PATCHES / VAD62_0054).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", text[:text.index("\n---\n")], re.MULTILINE | re.IGNORECASE)
    body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
    for word in PRIVATE:
        assert word not in body, word


def test_inner_1052_cuts_as_get_speech_timestamps_and_says_what_it_checked():
    inner = _inner_content(PATCHES / VAD62_0054)
    flat = " ".join(inner.split())
    for said in ("get_speech_timestamps", "every segment identical in samples", "probabilities within 4.8e-6",
                 "The inner patch applies with patch -p1 after 1051.", "common_vad_n_windows is gone"):
        assert said in flat, said
    for said in ("+    int    min_speech_ms                  = 250;", "-size_t common_vad_n_windows(size_t n_samples);",
                 "+    if (triggered && n - cur.start > min_speech) {",
                 "+            std::memcpy(x + VAD_CTX, pcm + s, std::min((size_t) VAD_CHUNK, n_samples - s)*sizeof(float));"):
        assert said in inner, said
    assert inner.isascii()
    for word in PRIVATE:
        assert word not in inner, word


def test_the_backend_answers_vad_as_audio_cpp():
    text = (PATCHES / VAD62_0054).read_text(encoding="utf-8")
    code = _added_code(PATCHES / VAD62_0054)
    for said in ('if (key.rfind("session.", 0) == 0) {', 'key == "max_speech_duration_s"', '"min_speech_duration_ms"',
                 '"use_max_poss_sil_at_max_speech"', "out->set_start(llama_grpc::vad_seconds(seg.start));",
                 "segs = common_vad_segments(probs, n, params);", 'if grep -q "min_speech_ms" llama.cpp/common/vad.h',
                 '"llama-cpp: vad option " + key + ": cannot read \'" + value + "\'"'):
        assert said in code, said
    # short audio is answered, not refused; no threshold range is imposed (audio.cpp has none)
    assert "-        if (n < llama_grpc::VAD_MIN_SAMPLES) {" in text
    assert "VAD_TOO_SHORT" not in code and "invalid Threshold" not in code
    for word in PRIVATE:
        assert word not in code, word


# One model of a concurrency group on the card (the operator, 2026-12-14: "Not more than one chat model is loaded a a
# time, make it permanent"): the live server (0019, the card gate) plus 0020 and 0021.
SERVER_CARD_GATE = PATCHES / "v520" / "server-card-gate.series"
SERVER_GROUPS = PATCHES / "v520" / "server-groups.series"
SERVER_0020 = "v520/server/0020-fix-model-one-model-of-a-concurrency-group-is-loaded.patch"
SERVER_0021 = "v520/server/0021-fix-model-a-model-that-finishes-its-load-is-tracked-.patch"


def test_the_groups_server_is_the_card_gate_server_plus_0020_and_0021():
    gate, groups = _lines(SERVER_CARD_GATE), _lines(SERVER_GROUPS)
    assert groups[0] == gate[0] == BASE
    assert groups[1] == gate[1] + [SERVER_0020, SERVER_0021]
    header = " ".join(SERVER_GROUPS.read_text(encoding="utf-8").split())
    assert "The tree after 0020 is 4ed0ed73." in header and "The tree after 0021 is d00e3bee." in header
    assert "| P1 + 20 | `d00e3bee` (`fdbfa5d1` before 0020, `4ed0ed73` before 0021) |" in README
    for patch in (SERVER_0020, SERVER_0021):
        text = (PATCHES / patch).read_text(encoding="utf-8")
        assert text.startswith("From 0000000000000000000000000000000000000000 "), patch
        message = text[:text.index("\n---\n")]
        assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE), patch
        assert "Assisted-by: Claude Code" in message, patch
        body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
        for word in PRIVATE:
            assert word not in body, (patch, word)


def test_0020_reads_the_groups_at_each_load_and_checks_them_under_the_card_gate():
    code = _added_code(PATCHES / SERVER_0020)
    for said in ("func (wd *WatchDog) SetGroupsSource(source func() map[string][]string) {",
                 "wd.SetGroupsSource(func() map[string][]string {",
                 "return extractModelGroupsFromConfigs(cl.GetAllModelsConfigs())",
                 "func (wd *WatchDog) GroupConflicts(requestedModel string) []string {",
                 "func (ml *ModelLoader) groupsOnCard(modelID string) error {",
                 "return &NoRoomOnDeviceError{Model: modelID, Message: fmt.Sprintf(",
                 "if err := ml.groupsOnCard(m.ID); err != nil {",
                 "if res.OnlyBusy {",
                 "A stop that failed, or a pinned\n\t\t// member, is retried for the window as before."):
        assert said in code, said
    # a group's refresh comes before every decision that reads the groups
    assert code.count("wd.refreshGroups()") >= 4
    # the docs-with-code rule of LocalAI: the VRAM page says what changed
    assert "+the models (`POST /models/reload`) or installing one applies to the next" in (
        PATCHES / SERVER_0020).read_text(encoding="utf-8")


def test_0021_tracks_a_model_again_once_its_load_answers():
    """A group eviction that met a member still loading timed out on its lock and dropped it from the watchdog; the
    load then finished untracked and the next member loaded beside it (live, 2026-12-15 06:35Z, on 0019)."""
    code = _added_code(PATCHES / SERVER_0021)
    for said in ("func (wd *WatchDog) TrackLoaded(address, model string, p *process.Process) {",
                 "wd.addressModelMap[address] = model",
                 "func (ml *ModelLoader) trackLoaded(modelID string, m *Model) {",
                 "ml.trackLoaded(modelID, client)",
                 "a model that finished its load was not tracked; tracking it again"):
        assert said in code, said
    text = (PATCHES / SERVER_0021).read_text(encoding="utf-8")
    # an address-backed model keeps its own registration; only a spawned one is tracked again
    assert (" \tif client.Process() == nil {\n \t\tml.trackAddressBackend(modelID, uri)\n+\t} else {\n"
            "+\t\tml.trackLoaded(modelID, client)\n") in text
    # the live sequence is replayed by a spec: a member's stop times out while it loads, then the next member loads
    assert "pkg/model/watchdog_load_tracking_internal_test.go" in text
    assert "is tracked again once its load answers" in text


# An embeddings answer states its tokens (the operator, 2026-12-20: the speed in tokens a second): the groups server
# plus 0022, which is LocalAI's own commit (1c60b399, its #13671, in v5.3.0), carried and not changed. Live on the
# node since 2026-12-20; its swap made no new run (the runner is outside a run's identity) and the README says so.
SERVER_USAGE = PATCHES / "v520" / "server-usage.series"
SERVER_0022 = "v520/server/0022-fix-embeddings-rerank-report-embedding-usage-and-tol.patch"
UPSTREAM_USAGE = "1c60b3994888185f30959d0726ab2520d2b4cf6f"


def test_the_usage_server_is_the_groups_server_plus_localai_s_own_commit():
    groups, usage = _lines(SERVER_GROUPS), _lines(SERVER_USAGE)
    assert usage[0] == groups[0] == BASE
    assert usage[1] == groups[1] + [SERVER_0022]
    header = " ".join(SERVER_USAGE.read_text(encoding="utf-8").replace("\n# ", " ").split())
    assert "LIVE ON THE NODE since 2026-12-20 13:36 UTC" in header
    assert "The swap made no new run and owed no gate" in header
    assert "THE SWAP MADE NO NEW RUN, AND OWED NO GATE." in README
    assert "The tree after 0022 is 8ed4caee." in header and "d36ceba72438a967" in header
    assert "| P1 + 21 | `8ed4caee` (`d00e3bee` before 0022) |" in README
    text = (PATCHES / SERVER_0022).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    message = text[:text.index("\n---\n")]
    # upstream's mail as upstream wrote it: its author, its trailers, and the commit it is. No trailer is ours:
    # the sign-offs are the humans' who wrote and merged it (LocalAI's policy asks that of every commit)
    assert "\nFrom: appleguy <appleguy@users.noreply.github.com>\n" in message
    assert message.rstrip().endswith(f"(cherry picked from commit {UPSTREAM_USAGE})")
    assert "Claude Code" not in message and "noreply@anthropic.com" not in message
    assert not re.search(r"^Co-Authored-By:", message, re.MULTILINE | re.IGNORECASE)


def test_0022_returns_the_backend_s_count_as_usage_and_adds_no_tokenizer():
    """`/v1/embeddings` gives `usage.prompt_tokens`, the backend's own count summed over the inputs, and no `usage`
    where the backend counted none: what app/engines/embeddings.py `stated_tokens` reads, zero being none stated."""
    code = _added_code(PATCHES / SERVER_0022)
    for said in ("return embeds, int(res.GetPromptTokens()), err",
                 "promptTokens += tokens",
                 "if promptTokens > 0 {",
                 "resp.Usage = &schema.OpenAIUsage{PromptTokens: promptTokens, TotalTokens: promptTokens}",
                 "middleware.StampUsage(c, input.Model, promptTokens, 0)"):
        assert said in code, said
    text = (PATCHES / SERVER_0022).read_text(encoding="utf-8")
    # it brings its own specs, and touches no backend, no proto and no model file: no vector changes
    assert "core/http/endpoints/openai/embeddings_usage_test.go" in text
    touched = set(re.findall(r"(?m)^diff --git a/(\S+) b/", text))
    assert touched and all(f.startswith("core/") and f.endswith(".go") for f in touched), touched
    assert "No tokenizer is added; the counts come from the backend." in text


# A load's hold of the card gate is bounded (the operator's "4", 2026-12-23; docs/notes/backend-recovery.md R1): the
# usage server plus 0023, a candidate. Nemotron's 9th load hung in LoadModel and held the card for 85 min.
SERVER_RECOVERY = PATCHES / "v520" / "server-recovery.series"
SERVER_0023 = "v520/server/0023-fix-model-a-load-s-hold-of-the-card-gate-is-bounded.patch"


def test_the_recovery_server_is_the_usage_server_plus_0023():
    usage, recovery = _lines(SERVER_USAGE), _lines(SERVER_RECOVERY)
    assert recovery[0] == usage[0] == BASE
    assert recovery[1] == usage[1] + [SERVER_0023]
    header = " ".join(SERVER_RECOVERY.read_text(encoding="utf-8").replace("\n# ", " ").split())
    assert "A CANDIDATE" in header and "The tree after 0023 is 5cbd0999." in header
    assert "| P1 + 22 | `5cbd0999` (`8ed4caee` before 0023) |" in README
    text = (PATCHES / SERVER_0023).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    message = text[:text.index("\n---\n")]
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert "Assisted-by: Claude Code" in message
    body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
    for word in PRIVATE:
        assert word not in body, word


def test_0023_ends_a_load_that_holds_the_gate_past_its_bound():
    code = _added_code(PATCHES / SERVER_0023)
    for said in ('const CardLoadHoldEnv = "LOCALAI_CARD_LOAD_HOLD"',
                 "const defaultCardLoadHold = 5 * time.Minute",
                 "func (ml *ModelLoader) loadHoldContext(ctx context.Context) (context.Context, context.CancelFunc, time.Duration) {",
                 "loadCtx, endHold, bound := ml.loadHoldContext(detachedLoadContext(o.context))",
                 "if bound > 0 && errors.Is(loadCtx.Err(), context.DeadlineExceeded) {",
                 "ml.stopLoadProcess(client, modelID)"):
        assert said in code, said
    text = (PATCHES / SERVER_0023).read_text(encoding="utf-8")
    # its spec runs the real spawn path, and the VRAM page says what changed (LocalAI's docs-with-code rule)
    assert "pkg/model/card_gate_hold_internal_test.go" in text
    assert "is ended at the hold bound, its backend stopped and the gate given back" in text
    assert "+- **The card gate's hold (`LOCALAI_CARD_LOAD_HOLD`" in text
    touched = set(re.findall(r"(?m)^diff --git a/(\S+) b/", text))
    assert touched == {"pkg/model/card_gate.go", "pkg/model/initializers.go",
                       "pkg/model/card_gate_hold_internal_test.go", "docs/content/models/vram-management.md"}

