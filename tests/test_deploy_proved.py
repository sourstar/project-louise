"""No test runs twice on the same bytes (RULE 1; München, 2026-12-03: the
driver's UNTIL=3 run and the full run after it ran the same tests on the same
commit, twice 72 min). The deploy's PROVED CHECK and PROVED MARK blocks and its
STAGED TREE hash, run by bash with `docker` and `say` stood in for (as
tests/test_deploy_only_extra.py)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "16f" / "deploy-louise-madlad-t5.sh"


def _between(start: str, end: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    return text[text.index(start):text.index(end)]


def _stage(tmp_path: Path) -> Path:
    src = tmp_path / "src.new"
    (src / "tests").mkdir(parents=True, exist_ok=True)
    (src / "tests" / "test_a.py").write_text("def test_a(): pass\n", encoding="utf-8")
    (src / "app.py").write_text("x = 1\n", encoding="utf-8")
    return src


def _run(tmp_path: Path, *, image: str = "sha256:img1", env_extra: dict[str, str] | None = None,
         body: str | None = None, from_stdin: bool = False, tree: str = "tree1") -> tuple[int, str, list[str]]:
    _stage(tmp_path)
    calls = tmp_path / "docker-calls"
    calls.unlink(missing_ok=True)
    stub = ('set -euo pipefail\n'
            f'ROOT={tmp_path}\nCOMMIT=c0ffee\nSTAGED_TREE={tree}\n'
            'TEST_CPU_SHARES=8192\nTEST_BOUND=1800\nONLY_EXTRA=${ONLY_EXTRA:-0}\n'
            'say() { echo "SAY $*"; }\n'
            'docker() {\n'
            f'  printf "%s\\n" "$*" >> {calls}\n'
            f'  if [ "$1 $2" = "image inspect" ]; then echo "{image}"; fi\n'
            '  if [ -n "${FAIL_PYTEST:-}" ] && [[ "$*" == *"-m pytest"* ]]; then return 1; fi\n'
            '}\n')
    text = stub + (body if body is not None else _block())
    env = {k: v for k, v in os.environ.items() if k not in ("ONLY_EXTRA", "TESTS_EXTRA", "FAIL_PYTEST")}
    env |= env_extra or {}
    if from_stdin:
        r = subprocess.run(["bash", "-s"], input=text, env=env, capture_output=True, text=True, timeout=30)
    else:
        script = tmp_path / "deploy-run.sh"
        script.write_text(text, encoding="utf-8")
        r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout + r.stderr, calls.read_text().splitlines() if calls.exists() else []


def _block() -> str:
    """From the check to the mark (its `fi` included): every test the deploy runs."""
    text = SCRIPT.read_text(encoding="utf-8")
    end = text.index("# <<< PROVED MARK")
    return text[text.index("# >>> PROVED CHECK"):end]


def _pytests(calls: list[str]) -> int:
    return sum("-m pytest" in c for c in calls)


def test_a_passing_run_marks_its_bytes_and_the_next_same_run_tests_nothing(tmp_path):
    rc, out, calls = _run(tmp_path)
    assert rc == 0, out
    assert _pytests(calls) >= 4, "the first run tests"
    proof = (tmp_path / ".proved").read_text().split()
    assert proof[0] == "c0ffee" and proof[1] == "tree1" and proof[2] == "sha256:img1" and len(proof) == 4
    rc, out, calls = _run(tmp_path)
    assert rc == 0, out
    assert _pytests(calls) == 0 and "3a. PROVED before on these bytes" in out, "the same bytes: no test twice"
    assert (tmp_path / ".proved").read_text().split() == proof


def test_another_image_tree_or_commit_tests_again(tmp_path):
    assert _run(tmp_path)[0] == 0
    for kw in ({"image": "sha256:img2"}, {"tree": "tree2"}):
        rc, out, calls = _run(tmp_path, **kw)
        assert rc == 0 and _pytests(calls) >= 4, (kw, out)


def test_another_test_list_tests_again(tmp_path):
    lst = tmp_path / "list.txt"
    lst.write_text("tests/test_a.py\n", encoding="utf-8")
    assert _run(tmp_path, env_extra={"TESTS_EXTRA": str(lst)})[0] == 0
    rc, out, calls = _run(tmp_path, env_extra={"TESTS_EXTRA": str(lst)})
    assert rc == 0 and _pytests(calls) == 0, out
    lst.write_text("tests/test_a.py\n# one more line\n", encoding="utf-8")
    rc, out, calls = _run(tmp_path, env_extra={"TESTS_EXTRA": str(lst)})
    assert rc == 0 and _pytests(calls) >= 1, "the list changed: tested again"
    rc, out, calls = _run(tmp_path, env_extra={"TESTS_EXTRA": str(lst), "ONLY_EXTRA": "1"})
    assert rc == 0 and _pytests(calls) >= 1, "ONLY_EXTRA changed: tested again"


def test_an_edited_script_tests_again(tmp_path):
    assert _run(tmp_path)[0] == 0
    rc, out, calls = _run(tmp_path, body=_block() + "# an edit\n")
    assert rc == 0 and _pytests(calls) >= 4, out


def test_a_failing_test_marks_nothing(tmp_path):
    rc, out, _ = _run(tmp_path, env_extra={"FAIL_PYTEST": "1"})
    assert rc != 0 and not (tmp_path / ".proved").exists(), out


def test_a_script_read_from_stdin_proves_nothing_and_skips_nothing(tmp_path):
    for _ in range(2):
        rc, out, calls = _run(tmp_path, from_stdin=True)
        assert rc == 0 and _pytests(calls) >= 4, out
    assert not (tmp_path / ".proved").exists()


def test_every_test_of_the_deploy_is_inside_the_span():
    text = SCRIPT.read_text(encoding="utf-8")
    lo, hi = text.index("# >>> PROVED CHECK"), text.index("# <<< PROVED MARK")
    at = [i for i in range(len(text)) if text.startswith("-m pytest", i)]
    assert at and all(lo < i < hi for i in at), "a pytest outside the PROVED span would run twice"


def _tree_hash(tmp_path: Path) -> str:
    block = _between("# >>> STAGED TREE", "# <<< STAGED TREE")
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\nROOT={tmp_path}\n{block}\necho $STAGED_TREE"],
                       capture_output=True, text=True, timeout=30, check=True)
    return r.stdout.strip()


def test_the_staged_tree_is_named_by_its_bytes(tmp_path):
    src = _stage(tmp_path)
    first = _tree_hash(tmp_path)
    assert len(first) == 64 and _tree_hash(tmp_path) == first, "stable"
    (src / "app.py").write_text("x = 2\n", encoding="utf-8")
    second = _tree_hash(tmp_path)
    assert second != first, "one byte changes it"
    (src / "link").symlink_to("app.py")
    third = _tree_hash(tmp_path)
    assert third != second, "a symlink is named too"
    (src / "link").unlink()
    (src / "link").symlink_to("tests")
    assert _tree_hash(tmp_path) != third, "by its target"
