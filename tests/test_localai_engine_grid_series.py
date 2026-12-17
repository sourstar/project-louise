"""AN IMAGE'S GRID ON EVERY COMPILER (2026-12-16, the Met figures gate FAIL, worst 0.873477): icpx's default
-fp-model=fast turned mtmd's ceil(x / 28.0f) into ceil(x * fl(1/28)), and the SYCL build enlarged 29 of 32 figures
by a row and/or a column. The candidate is engine-520-figures-cpu (771df3f8b1a0) with 0063 after it, nothing else;
0063's inner 1053 compiles mtmd and llama-common precisely under IntelLLVM and aligns whole edges in integers.
grid_check.py's upstream count is the one the gcc twin and PixtralProcessor give on the Met gate's figures."""
import importlib.util
import os
import struct
import subprocess
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
BASE = PATCHES / "staged" / "engine-520-figures-cpu.series"
CANDIDATE = PATCHES / "staged" / "engine-520-figures-grid.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
FIX = "v520/engine/0063-fix-llama-cpp-an-image-s-grid-is-the-same-on-every-c.patch"
CHECK = ROOT / "deploy" / "localai" / "llama-cpp" / "grid_check.py"


def _lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def _name(series: Path) -> str:
    r = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                       env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _check():
    spec = importlib.util.spec_from_file_location("grid_check", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_is_the_figures_cpu_engine_and_the_fix_after_it():
    assert _lines(CANDIDATE) == _lines(BASE) + [FIX]
    assert _name(BASE) == "771df3f8b1a0", "the engine the Met figures gate failed on, unchanged"
    assert _name(CANDIDATE) != "771df3f8b1a0"


def test_the_fix_compiles_the_image_path_precisely_and_aligns_whole_edges_in_integers():
    text = (PATCHES / FIX).read_text(encoding="utf-8")
    added = [line for line in text.splitlines() if line.startswith("+") and not line.startswith("+++")]
    assert sum("$<$<CXX_COMPILER_ID:IntelLLVM>:-fp-model=precise>" in line for line in added) == 2
    assert any("target_compile_options(mtmd PRIVATE" in line for line in added)
    assert any("target_compile_options(llama-common PRIVATE" in line for line in added)
    assert any("((static_cast<int>(x) + f - 1) / f) * f" in line for line in added), "ceil in integers"
    assert any("(static_cast<int>(x) / f) * f" in line for line in added), "floor in integers"


def test_the_upstream_count_is_the_twins_on_the_met_gate_figures():
    check = _check()
    # (width, height) -> n_tokens the gcc twin (and PixtralProcessor + 4) gave on 2026-12-16
    twin = {(28, 28): 6, (84, 84): 16, (168, 84): 25, (308, 420): 184, (1092, 812): 1164, (28, 168): 16,
            (140, 224): 52, (560, 476): 361, (420, 196): 116, (756, 588): 592}
    for (w, h), n in twin.items():
        assert check.expected_tokens(w, h) == n, (w, h)


def test_the_card_builds_wrong_counts_fail_the_check():
    check = _check()
    # the SYCL build of 771df3f8b1a0 on the same figures
    card = {(84, 84): 24, (168, 84): 36, (308, 420): 212, (1092, 812): 1204, (28, 168): 18}
    for (w, h), n in card.items():
        assert check.expected_tokens(w, h) != n, (w, h)


def test_every_size_is_on_the_grid_within_longest_edge_and_the_png_decodes():
    check = _check()
    for w, h in check.SIZES:
        assert w % check.CELL == 0 and h % check.CELL == 0 and max(w, h) <= 1120, (w, h)
    data = check.png(56, 28)
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (56, 28)
    idat = data.index(b"IDAT")
    size = struct.unpack(">I", data[idat - 4:idat])[0]
    raw = zlib.decompress(data[idat + 4:idat + 4 + size])
    assert len(raw) == 28 * (1 + 56 * 3)
