"""Our LocalAI patches carried onto v5.2.0 (the operator, 2026-12-08: "update localai to the latest version v5.2.0,
port the patches"; deploy/localai/patches/v520/README.md).

Held here: both series name their files and v5.2.0 as their base; every patch is a mail under LocalAI's policy; the
engine carries every inner llama.cpp patch of engine-qwen4-fa (renumbered 1000 up, after LocalAI's own 0001-0090)
but those the README names as upstream's; no inner patch keeps a number LocalAI's own could take; the engine's name."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
ENGINE = PATCHES / "staged" / "engine-520.series"
SERVER = PATCHES / "v520" / "server.series"
OLD_ENGINE = PATCHES / "staged" / "engine-qwen4-fa.series"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
BASE = "238b1cbdb5d3c60cb33e62f3afef347c520a6921"   # LocalAI v5.2.0
INNER_DIR = "backend/cpp/llama-cpp/patches/"
UPSTREAM_HAS = {"0032-model-qwen4.patch"}           # qwen4_moe is in llama.cpp a4e5552d
NAME = "01c13f31ac00"


def _lines(series: Path) -> tuple[str, list[str]]:
    text = series.read_text(encoding="utf-8")
    base = re.search(r"(?m)^base (\S+)$", text).group(1)
    return base, [l for l in text.splitlines() if l and not l.startswith("#") and not l.startswith("base ")]


def _inner_added(patch: Path) -> set[str]:
    """The inner patch files a LocalAI patch adds (new files under backend/cpp/llama-cpp/patches/)."""
    text = patch.read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^diff --git a/" + re.escape(INNER_DIR) + r"(\S+) b/\S+\nnew file mode", text))


def test_both_series_are_on_v5_2_0_and_name_files_that_exist():
    for series in (ENGINE, SERVER):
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
    for series in (ENGINE, SERVER):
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
    assert new == carried, (sorted(carried - new), sorted(new - carried))
    for gone in UPSTREAM_HAS:
        assert gone.split("-", 1)[0] in README or "qwen4_moe" in README


def test_the_readme_says_what_left_and_why():
    for said in ("c02884fb", "a4e5552d", "freeByStopping", "no fuzz", "invariant 12", "7c02357",
                 "0080-moe-cache-disk-host", "München", "choice B", "at-rest size", "park_host_floor_bytes"):
        assert said in README, said


def test_the_engine_s_name_is_held():
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(ENGINE), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
