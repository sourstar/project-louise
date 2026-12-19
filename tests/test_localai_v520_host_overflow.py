"""v520/engine/0056: the engine pages its own overflow on the live v5.2.0 line - staged 0054 (inner 0041,
engine-qwen4-overflow.series, card-checked 2026-12-06) carried onto llama.cpp 7c02357 as inner 1054 (#85; the operator's
"A", 2026-12-06; docs/notes/qwen4.md, "The engine's part: A that keeps paging").

Held here: the series is engine-520-speech-vad62 plus one mail under LocalAI's policy carrying one inner patch; the
inner patch adds and removes the very lines staged 0054's did, file by file, so every rule
tests/test_localai_staged_sycl_host_overflow.py holds of 0054 holds of it; its own description says where it applies;
the rules' own test compiles and passes; nothing private goes upstream; the engine's name and the README."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
VAD62 = PATCHES / "staged" / "engine-520-speech-vad62.series"
SERIES = PATCHES / "staged" / "engine-520-overflow.series"
MAIL = "v520/engine/0056-fix-llama-cpp-SYCL-a-buffer-s-overflow-goes-in-host-.patch"
INNER = "backend/cpp/llama-cpp/patches/1057-sycl-host-overflow.patch"
STAGED = PATCHES / "staged" / "0054-llama-cpp-sycl-host-overflow.patch"
STAGED_INNER = "backend/cpp/llama-cpp/patches/0041-sycl-host-overflow.patch"
NAME = "4cdba79de9fe"  # 2026-12-19, the one series: its inner patch renumbered (1053-1057 to 1056-1060), code unchanged; built as 793262e06443
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")


def _series(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


def _inner(mail: Path, inner: str) -> str:
    """The inner patch file a mail adds, as it lands in LocalAI's tree."""
    blocks = [b for b in mail.read_text(encoding="utf-8").split("\ndiff --git ")
              if b.startswith(f"a/{inner} ") and "\nnew file mode" in b]
    assert len(blocks) == 1
    body = blocks[0].split("\n@@", 1)[1].split("\n", 1)[1]
    return "\n".join(l[1:] for l in body.split("\n") if l.startswith("+"))


def _sections(inner: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", inner[inner.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _lines(section: str, sign: str) -> list[str]:
    skip = sign * 3 + " "
    return [l[1:] for l in section.splitlines() if l.startswith(sign) and not l.startswith(skip)]


NEW = _inner(PATCHES / MAIL, INNER)
OLD = _inner(STAGED, STAGED_INNER)
NEW_FILES = _sections(NEW)
OLD_FILES = _sections(OLD)


def test_the_engine_is_the_vad62_engine_plus_one_mail_with_one_inner_patch():
    assert _series(SERIES) == _series(VAD62) + [MAIL]
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", text) == [INNER]
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-overflow.series" in README


def test_the_inner_patch_adds_and_removes_the_very_lines_staged_0054_did():
    assert sorted(NEW_FILES) == sorted(OLD_FILES)
    for name in OLD_FILES:
        for sign in "+-":
            assert sorted(_lines(NEW_FILES[name], sign)) == sorted(_lines(OLD_FILES[name], sign)), (name, sign)


def test_its_description_is_0054_s_and_says_where_it_applies():
    old = OLD[:OLD.index("\n---\n")]
    new = NEW[:NEW.index("\n---\n")]
    assert new.startswith(old[:old.index("The inner patch applies with patch -p1 after 0040.")])
    assert "after 0040" not in new
    assert "Rebased 2026-12-13 onto llama.cpp master 7c02357" in new
    assert "applies with patch -p1 after 1052, with or without 1056" in new


def test_the_mail_is_under_localai_s_policy_and_what_we_wrote_names_nothing_of_ours():
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Claude <noreply@anthropic.com>\n" in text
    head = text[:text.index("\n---\n")]
    assert "Assisted-by: Claude Code" in head
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", head, re.MULTILINE | re.IGNORECASE)
    ours = [head[head.index("\n\n"):].replace("Assisted-by: Claude Code", ""), NEW[:NEW.index("\n---\n")]]
    ours += ["\n".join(_lines(section, "+")) for section in NEW_FILES.values()]
    for word in PRIVATE:
        for text_ in ours:
            assert word not in text_, word
    assert NEW.isascii()


@pytest.mark.skipif(shutil.which("g++") is None, reason="no C++ compiler")
def test_the_rules_own_test_compiles_and_passes(tmp_path):
    for name in ("ggml/src/ggml-sycl/host-overflow.hpp", "tests/test-sycl-host-overflow.cpp"):
        assert "\nnew file mode" in NEW_FILES[name]
        (tmp_path / Path(name).name).write_text("\n".join(_lines(NEW_FILES[name], "+")) + "\n", encoding="utf-8")
    exe = tmp_path / "rules"
    subprocess.run(["g++", "-std=c++17", "-O1", f"-I{tmp_path}", str(tmp_path / "test-sycl-host-overflow.cpp"),
                    "-o", str(exe)], check=True, capture_output=True, text=True)
    done = subprocess.run([str(exe)], capture_output=True, text=True, check=False, cwd=tmp_path, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASSED: 0 failed" in done.stdout
