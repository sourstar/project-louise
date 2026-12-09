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
    assert lines[-1] == patch
    assert lines[-2] == "v520/server/0014-fix-xsysinfo-an-APU-s-carve-out-is-its-VRAM-its-GTT-.patch"
    _carries_as_filed(patch, UPSTREAM / "localai-token-cookie-other-app" / "token-cookie-not-a-credential.diff")
    carried = (PATCHES / patch).read_text(encoding="utf-8")
    for said in ("func TokenCookieIsCredential(c echo.Context) bool", "c.Set(contextKeyCredentialCheck, credential)",
                 "if !launcherTab(c, s) && auth.TokenCookieIsCredential(c) {",
                 "return !errors.Is(err, gorm.ErrRecordNotFound)",
                 "accepts the tab with another application's token cookie",
                 "refuses any token cookie where the auth middleware did not run",
                 "refuses the session with a named key of this server in the token cookie"):
        assert said in carried, said
    assert "| server (`server.series`) | the same | P1 + 14 | `53b00359` (`bf476753` before 0015," in README
    assert "The tree after 0015 is 53b00359." in " ".join(SERVER.read_text(encoding="utf-8").split())

