"""tests/test_vega_stage_scripts.py — a package behind VeGa is identified by
its installed files, hashed at every load (docs/notes/vega.md §4), so its
build must leave nothing for Python to write at run time. The wrapper build
excluded its portable stdlib and venv from compileall until 2026-10-12, and
a new wrapper's engine identity moved over its first loads under the first
Codex pinned to it (vega-louise-dar-legal-it)."""
import re
import subprocess
import sys
from pathlib import Path

STAGE = Path(__file__).resolve().parents[1] / "deploy" / "vega" / "stage"


def _compileall(script: str) -> list[str]:
    text = (STAGE / script).read_text(encoding="utf-8")
    return [line for line in text.splitlines()
            if "compileall" in line and not line.lstrip().startswith("#")]


def test_every_package_build_compiles_its_whole_tree():
    for script in ("build_vega_package.sh", "build_louise_backend.sh"):
        lines = _compileall(script)
        assert lines, f"{script} compiles nothing"
        for line in lines:
            assert not re.search(r"\s-x\s", line), f"{script} excludes part of the tree: {line.strip()}"


def _app_imports(path: Path, root: Path) -> set[str]:
    """The app/ modules `path` imports, and theirs, as repo-relative paths."""
    import ast
    seen: set[str] = set()
    todo = [path]
    while todo:
        tree = ast.parse(todo.pop().read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app"):
                names = [f"{node.module}.{a.name}" for a in node.names] + [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names if a.name.startswith("app")]
            for name in names:
                for f in (root / (name.replace(".", "/") + ".py"),
                          root / name.replace(".", "/") / "__init__.py"):
                    rel = str(f.relative_to(root))
                    if f.is_file() and rel not in seen:
                        seen.add(rel)
                        todo.append(f)
    return seen


def test_every_app_module_the_wrapper_imports_is_staged_and_packaged():
    """The NVIDIA reader (app/vega/nvidia.py, 2026-10-21) is imported by the
    wrapper at start: a package without it is a backend LocalAI cannot start."""
    root = STAGE.parents[2]
    wanted = _app_imports(root / "deploy" / "vega" / "vega_wrapper.py", root)
    assert "app/vega/nvidia.py" in wanted and "app/vega/dxg.py" in wanted
    for script in ("stage_src.sh", "build_vega_package.sh"):
        listed = set(re.findall(r"app/[\w/]+\.py", (STAGE / script).read_text(encoding="utf-8")))
        assert not wanted - listed, f"{script} leaves out {sorted(wanted - listed)}"


def _packaged() -> list[str]:
    """The files of app/ the wrapper's package build copies."""
    text = (STAGE / "build_vega_package.sh").read_text(encoding="utf-8")
    return sorted(set(re.findall(r"app/[\w/]+\.py", "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")))))


def test_the_packaged_modules_import_with_nothing_but_the_package(tmp_path):
    """Read, the imports of the test above miss what a package's root does
    when it is imported: `app/__init__.py` reads `app/_moved.py` since the
    modules moved into their layers' packages (2026-12-19), by a relative
    import, and a package built without it would start no backend at all.
    So the package is made here as the build makes it — the listed files,
    nothing else of the tree — and every module of it imported."""
    root = STAGE.parents[2]
    packaged = _packaged()
    assert "app/__init__.py" in packaged and "app/hold/codex.py" in packaged
    for rel in packaged:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes((root / rel).read_bytes())
    modules = [rel[:-3].replace("/", ".").removesuffix(".__init__") for rel in packaged]
    code = (f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import importlib\n"
            f"for m in {modules!r}:\n    importlib.import_module(m)\n"
            "import app\nassert app.__file__.startswith(sys.path[0]), app.__file__\nprint('imported')\n")
    out = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "imported", out.stderr[-600:]
    staged = (STAGE / "stage_src.sh").read_text(encoding="utf-8")
    assert not [rel for rel in packaged if rel not in staged], "stage_src.sh must carry what the build copies"


def test_a_rebuild_keeps_the_digests_the_wrapper_kept():
    """A rebuild of the wrapper changes no file of the real backend: its first
    load must not read the whole tree again (the 65 s bound, 2026-10-21)."""
    text = (STAGE / "build_vega_package.sh").read_text(encoding="utf-8")
    clean = next(line for line in text.splitlines() if "-exec rm -rf" in line and "mindepth 1" in line)
    assert "! -name file-digests.json" in clean
    from tests.vega.conftest import load_wrapper
    assert load_wrapper().DIGEST_STORE == "file-digests.json"
