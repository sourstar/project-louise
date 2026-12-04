"""Staged 0046: SYCL flash attention refuses MLA at a GQA ratio below 4
instead of aborting (München, 2026-12-04: engine-qwen4's card check 1a,
`test-backend-ops -o FLASH_ATTN_EXT -b SYCL0`, exit 139 at
fattn-tile.hpp:1228 after 4,224 OK; docs/notes/qwen4.md).

Held here: the outer patch is a mail under LocalAI's policy carrying the
inner one only; the inner patch changes the one condition of the 576/512
case and nothing else; the candidate is engine-qwen4 plus 0046, and its
name; the note says what was found."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0046-llama-cpp-sycl-fa-mla-gqa-below-4.patch"
SERIES = STAGED / "engine-qwen4-fa.series"
BASE = STAGED / "engine-qwen4.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
NAME = "b243d7915ac2"
INNER = "backend/cpp/llama-cpp/patches/0034-sycl-fa-mla-gqa-below-4.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"


def test_the_576_512_case_refuses_a_gqa_ratio_tile_has_no_variant_for():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/fattn.cpp"]
    fattn = INNER_FILES["ggml/src/ggml-sycl/fattn.cpp"]
    removed = [l[1:].strip() for l in fattn.splitlines() if l.startswith("-") and not l.startswith("--- ")]
    added = [l[1:].strip() for l in fattn.splitlines() if l.startswith("+") and not l.startswith("+++ ")]
    assert removed == ["if (!gqa_opt_applies) {"], "only the one condition is rewritten"
    code = [l for l in added if not l.startswith("//")]
    assert code == ["if (!gqa_opt_applies || gqa_ratio % 4 != 0) {"]
    # the hunk is the 576 case's: its context names V's 512 and the case's own return
    assert " if (V->ne[0] != 512) {" in fattn and "index d7b4d90..6f75af8" in fattn


def test_the_candidate_is_engine_qwen4_plus_0046_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + OUTER.name]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          check=False, env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    "fattn-tile.hpp:1228", "4,224 OK", "MLA with a GQA ratio below 4", "78e0529", NAME,
    "0040's five eval cases", "no model of ours is MLA",
])
def test_the_note_says_what_card_check_1a_found(said):
    assert said in NOTE, said
