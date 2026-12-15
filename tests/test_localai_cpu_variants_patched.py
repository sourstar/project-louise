"""THE CPU VARIANTS FROM THE PATCHED TREE (#232, 2026-12-15): the CPU twin of bec12474de55 segfaulted loading
bge-m3. LocalAI's cpu-variants stage built libggml-cpu-*.so from the UNPATCHED llama.cpp 7c02357 while
libggml-base came from the patched tree; inner 1015/1023 add park/unpark to ggml_backend_buffer_i, so a variant
read ggml_backend_buffer's buft 16 bytes off and faulted in ggml_backend_cpu_repack_buffer_set_tensor. 0062 runs
the variants' checkout through the same apply-patches.sh as prepare.sh, and llama-cpp-cpu-all refuses variants
whose PATCHES digest is not its own patches/'."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
MTMD = PATCHES / "staged" / "engine-520-figures-mtmd.series"
CANDIDATE = PATCHES / "staged" / "engine-520-figures-cpu.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
FIX = "v520/engine/0062-fix-llama-cpp-the-CPU-variants-are-built-from-the-pa.patch"


def _lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def _name(series: Path, variant: str) -> str:
    r = subprocess.run(["sh", str(BUILD), variant, "/nonexistent"], capture_output=True, text=True,
                       env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _files() -> dict[str, list[str]]:
    """Each file the fix touches -> its hunks' lines ('+', '-' or ' ' first)."""
    text = (PATCHES / FIX).read_text(encoding="utf-8").split("\n-- \n", 1)[0]
    out: dict[str, list[str]] = {}
    for part in text.split("\ndiff --git a/")[1:]:
        name = part.split(" ", 1)[0]
        body = part.split("\n@@", 1)[1] if "\n@@" in part else ""
        out[name] = [line for line in body.splitlines()
                     if line[:1] in "+- " and not line.startswith(("+++", "---"))]
    return out


def _added(name: str) -> list[str]:
    return [line[1:] for line in _files()[name] if line.startswith("+")]


def _removed(name: str) -> list[str]:
    return [line[1:] for line in _files()[name] if line.startswith("-")]


def test_it_is_the_live_engine_and_the_fix_after_it():
    assert _lines(CANDIDATE) == _lines(MTMD) + [FIX]
    assert _name(MTMD, "sycl_f16") == "bec12474de55", "the live engine's series, unchanged"
    assert _name(CANDIDATE, "cpu") == _name(CANDIDATE, "sycl_f16") == "771df3f8b1a0"


def test_the_variants_stage_mounts_and_passes_the_patches():
    added = "\n".join(_added("backend/Dockerfile.llama-cpp"))
    assert "source=backend/cpp/llama-cpp/apply-patches.sh,target=/usr/local/share/llama-cpp/apply-patches.sh" in added
    assert "source=backend/cpp/llama-cpp/patches,target=/usr/local/share/llama-cpp/patches" in added
    assert re.search(r"cpu-variants\.sh /usr/local/share/llama-cpp\.Makefile /out \\\n\s+"
                     r"/usr/local/share/llama-cpp/apply-patches\.sh /usr/local/share/llama-cpp/patches", added)
    assert any(line.rstrip().endswith(" binutils patch") for line in _added(".docker/cpu-variants-toolchain.sh"))


def test_prepare_applies_through_the_same_script():
    assert "bash apply-patches.sh llama.cpp patches" in _added("backend/cpp/llama-cpp/prepare.sh")
    assert any('patch -d llama.cpp/ -p1 < "$patch"' in line for line in _removed("backend/cpp/llama-cpp/prepare.sh"))
    assert not [line for line in _added("backend/cpp/llama-cpp/prepare.sh") if "patch -d" in line]


def _script(tmp_path: Path) -> Path:
    path = tmp_path / "apply-patches.sh"
    path.write_text("\n".join(_added("backend/cpp/llama-cpp/apply-patches.sh")) + "\n", encoding="utf-8")
    return path


@pytest.mark.skipif(not shutil.which("patch"), reason="needs patch(1)")
def test_apply_patches_in_name_order_and_refuses_a_reject(tmp_path: Path):
    script = _script(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    (src / "f.txt").write_text("a\n", encoding="utf-8")
    patches = tmp_path / "patches"
    patches.mkdir()
    # 0002 applies only after 0001: name order, not the order they were written in.
    (patches / "0002-second.patch").write_text(
        "--- a/f.txt\n+++ b/f.txt\n@@ -1,2 +1,3 @@\n a\n b\n+c\n", encoding="utf-8")
    (patches / "0001-first.patch").write_text(
        "--- a/f.txt\n+++ b/f.txt\n@@ -1 +1,2 @@\n a\n+b\n", encoding="utf-8")
    (patches / "README.md").write_text("not applied\n", encoding="utf-8")
    r = subprocess.run(["bash", str(script), str(src), str(patches)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (src / "f.txt").read_text(encoding="utf-8") == "a\nb\nc\n"

    assert subprocess.run(["bash", str(script), str(src), str(tmp_path / "none")]).returncode == 0
    (patches / "0003-reject.patch").write_text(
        "--- a/f.txt\n+++ b/f.txt\n@@ -1,3 +1,3 @@\n a\n-zzz\n+y\n c\n", encoding="utf-8")
    for p in ("0001-first.patch", "0002-second.patch"):
        (patches / p).unlink()
    r = subprocess.run(["bash", str(script), str(src), str(patches)], capture_output=True, text=True, input="")
    assert r.returncode != 0, "a patch that does not apply stops the build"


def _variants_digest(patches: Path, tmp_path: Path) -> str:
    """The digest llama-cpp-cpu-variants.sh writes to $out/PATCHES, run from the patch's own lines."""
    lines = _added(".docker/llama-cpp-cpu-variants.sh")
    start = next(i for i, line in enumerate(lines) if line.startswith("patches_digest=none"))
    body = "\n".join(lines[start:])
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    script = f'set -euo pipefail\npatch_script=x\npatches_dir={patches}\nout={out}\n{body}\n'
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return (out / "PATCHES").read_text(encoding="utf-8").strip()


def _make_check(patches_parent: Path, variants: Path, tmp_path: Path) -> int:
    """llama-cpp-cpu-all's PATCHES test line, run by make against a variants dir."""
    line = next(line for line in _added("backend/cpp/llama-cpp/Makefile") if "CPU_VARIANTS_DIR)/PATCHES" in line)
    mk = tmp_path / "Makefile"
    mk.write_text(f"CURRENT_MAKEFILE_DIR:={patches_parent}\nCPU_VARIANTS_DIR:={variants}\ncheck:\n{line}\n",
                  encoding="utf-8")
    return subprocess.run(["make", "-s", "-f", str(mk), "check"], capture_output=True, text=True).returncode


@pytest.mark.skipif(not shutil.which("make"), reason="needs make")
@pytest.mark.parametrize("with_patches", [True, False])
def test_the_variants_digest_is_the_one_the_compile_step_expects(tmp_path: Path, with_patches: bool):
    tree = tmp_path / "llama-cpp"
    (tree / "patches").mkdir(parents=True)
    if with_patches:
        (tree / "patches" / "0001-a.patch").write_text("one\n", encoding="utf-8")
        (tree / "patches" / "1015-b.patch").write_text("two\n", encoding="utf-8")
    digest = _variants_digest(tree / "patches", tmp_path)
    assert (digest == "none") is (not with_patches)
    variants = tmp_path / "variants"
    variants.mkdir()
    (variants / "PATCHES").write_text(digest + "\n", encoding="utf-8")
    assert _make_check(tree, variants, tmp_path) == 0, "the same patches: admitted"

    (tree / "patches" / "1023-c.patch").write_text("three\n", encoding="utf-8")
    assert _make_check(tree, variants, tmp_path) != 0, "other patches: refused"
    (variants / "PATCHES").unlink()
    assert _make_check(tree, variants, tmp_path) != 0, "variants that say nothing: refused"
