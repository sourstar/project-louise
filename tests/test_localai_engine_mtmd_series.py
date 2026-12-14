"""THE DESCRIBER'S IMAGES (2026-12-14, the operator: "fix the Met described
and the Louvre described"): every image a chat sent was refused on the live
engine, sycl_f16-35b2f17b5952 — "number of media markers in text (0) does not
match number of bitmaps (1)", answered "Failed to tokenize prompt". The
candidate is the live series with 0061 after it, nothing else; 0061 splits a
templated chat by its session's marker in BOTH Predict and PredictStream, as
upstream LocalAI master does."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
LIVE = PATCHES / "staged" / "engine-520-figures.series"
CANDIDATE = PATCHES / "staged" / "engine-520-figures-mtmd.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
FIX = "v520/engine/0061-fix-llama-cpp-an-image-in-a-chat-reaches-mtmd-under-.patch"


def _lines(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def _name(series: Path) -> str:
    r = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                       env=dict(os.environ, SERIES_FILE=str(series), NAME_ONLY="1"), cwd=ROOT)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_it_is_the_live_engine_and_the_fix_after_it():
    assert _lines(CANDIDATE) == _lines(LIVE) + [FIX]
    assert _name(LIVE) == "35b2f17b5952", "the live engine's series, unchanged"
    assert _name(CANDIDATE) == "bec12474de55"


def test_the_fix_splits_a_templated_chat_by_its_session_in_both_paths():
    text = (PATCHES / FIX).read_text(encoding="utf-8")
    added = [line for line in text.splitlines() if line.startswith("+") and not line.startswith("+++")]
    assert sum("process_mtmd_chat_prompt(ctx_server.impl->mctx, chat_session" in line for line in added) == 2
    assert sum("chat_session.has_template()" in line for line in added) == 2
    body = text.split("\n--- a/", 1)[1].split("\n-- \n", 1)[0].splitlines()[1:]
    assert not [line for line in body if line.startswith("-")], "nothing of the live lines is removed"
