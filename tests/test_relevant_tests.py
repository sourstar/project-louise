"""The relevant tests for a change (tools/relevant_tests.py; operator,
2026-12-01: "only the relevant tests are run before deployment ... you must
understand why the faulty area was kept out of the first test round"): each
rule on a small tree of its own, and every pick with its reason."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools import relevant_tests as rt


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path):
    _write(tmp_path, {
        "app/__init__.py": "",
        "app/a.py": "A = 1\n",
        "app/b.py": "B = 1\n",
        "app/store/config.py": "X = 1\nY = 2\n\ndef f():\n    return 0\n",
        "app/ask/reader.py": "from ..store import config\n\ndef g():\n    return config.X\n",
        "app/pkg/__init__.py": "from .inner import thing\n",
        "app/pkg/inner.py": "thing = 1\n",
        "app/pkg/other.py": "",
        "app/pkg/engine.py": "from . import wire\n",
        "app/pkg/lazy.py": "def f():\n    from . import wire\n",
        "app/pkg/wire.py": "",
        "app/top.py": "from . import a\n",
        "app/surfaces/web.py": ("import fastapi\napp = fastapi.FastAPI()\n\n@app.get('/admin/page')\n"
                       "def page():\n    return render('page.html')\n"),
        "app/templates/page.html": "{% include \"_fragments/frag.html\" %}\n",
        "app/templates/_fragments/frag.html": "<b>x</b>\n",
        "docs/notes/my-note.md": "x\n",
        "tests/__init__.py": "",
        "tests/test_a.py": "from app import a\n",
        "tests/test_lazy.py": "def test_x():\n    from app.b import B\n",
        "tests/test_pkg.py": "from app.pkg import thing\n",
        "tests/test_pkg_other.py": "import app.pkg.other\n",
        "tests/test_page.py": "def test_p(client):\n    client.get('/admin/page')\n",
        "tests/test_page_post.py": "def test_p(client):\n    client.post('/admin/page/rename')\n",
        "tests/test_note.py": "NOTE = 'docs/notes/my-note.md'\n",
        "tests/test_reader.py": "from app.ask import reader\n",
        "tests/test_engine.py": "from app.pkg import engine\n",
        "tests/test_lazy_sib.py": "import app.pkg.lazy\n",
        "tests/test_top.py": "from app import top\n",
        "tests/test_names_y.py": "from app.store import config\nassert config.Y\n",
        "tests/test_config_only.py": "from app.store import config\n",
        "tests/test_invariant_guard.py": "",
        "tests/sub/conftest.py": "",
        "tests/sub/test_in_sub.py": "",
    })
    return tmp_path


def _picked(sel):
    return set(sel.tests)


def test_a_module_is_picked_by_its_importers_in_any_form_and_anywhere(tree):
    sel = rt.select(["app/a.py", "app/b.py"], tree)
    assert {"tests/test_a.py", "tests/test_lazy.py"} <= _picked(sel)
    assert sel.tests["tests/test_lazy.py"][0] == "imports app.b", "a function's own import counts"
    assert "tests/test_pkg.py" not in sel.tests


def test_one_package_level_through_its_init(tree):
    sel = rt.select(["app/pkg/inner.py"], tree)
    assert "imports app.pkg, whose __init__ imports app.pkg.inner" in sel.tests["tests/test_pkg.py"]
    assert "tests/test_pkg_other.py" in sel.tests, "importing app.pkg.other runs app/pkg/__init__ too"
    assert "tests/test_a.py" not in sel.tests


def test_a_template_by_its_includer_and_the_route_that_renders_it(tree):
    sel = rt.select(["app/templates/_fragments/frag.html"], tree)
    assert sel.tests["tests/test_page.py"] == ["requests /admin/page, rendered with page.html"]
    assert "tests/test_page_post.py" not in sel.tests, "another route under the same path is not this page"


def test_any_other_file_by_its_path_or_name_and_a_conftest_by_its_directory(tree):
    sel = rt.select(["docs/notes/my-note.md", "tests/sub/conftest.py"], tree)
    assert sel.tests["tests/test_note.py"] == ["names docs/notes/my-note.md"]
    assert sel.tests["tests/sub/test_in_sub.py"] == ["under tests/sub/conftest.py, whose fixtures changed"]


def test_the_guards_run_for_any_python_change_and_a_changed_test_for_itself(tree, monkeypatch):
    monkeypatch.setattr(rt, "GUARDS", "tests/test_invariant_*.py")
    sel = rt.select(["app/a.py", "tests/test_note.py"], tree)
    assert sel.tests["tests/test_invariant_guard.py"] == ["a guard over every module (app/a.py changed)"]
    assert sel.tests["tests/test_note.py"] == ["changed itself"]


def test_a_test_that_walks_app_or_imports_a_tool_that_does_is_a_guard(tree):
    """2026-12-26: tests/test_stage_rules.py reads every module of app/ through
    tools/stages.py and was left out of two deploys' lists."""
    _write(tree, {
        "tools/__init__.py": "",
        "tools/stages.py": "from pathlib import Path\nAPP = Path(__file__).parent.parent / 'app'\n\n"
                           "def modules():\n    return sorted(APP.rglob('*.py'))\n",
        "tools/layout.py": "from . import stages\n",
        "tools/other.py": "def f(p):\n    return list(p.rglob('*'))\n",
        "tests/test_stage_rules.py": "from tools import stages\n",
        "tests/test_via_layout.py": "import tools.layout\n",
        "tests/test_walks.py": "from pathlib import Path\n\ndef test_x():\n"
                               "    root = Path(__file__).parent.parent\n    for p in (root / 'app').rglob('*.py'):\n"
                               "        pass\n",
        "tests/test_tmp_walk.py": "def test_x(tmp_path):\n    list(tmp_path.rglob('*'))\n",
        "tests/test_other_tool.py": "from tools import other\n",
    })
    sel = rt.select(["app/b.py"], tree)
    assert sel.tests["tests/test_stage_rules.py"] == ["imports tools.stages, which walks app/'s source (app/b.py changed)"]
    assert sel.tests["tests/test_via_layout.py"] == ["imports tools.layout, which walks app/'s source (app/b.py changed)"]
    assert sel.tests["tests/test_walks.py"] == ["walks app/'s source (app/b.py changed)"]
    assert "tests/test_tmp_walk.py" not in sel.tests, "a walk of its own temporary tree is not of app/"
    assert "tests/test_other_tool.py" not in sel.tests, "a tool that walks no app/"
    assert "tests/test_stage_rules.py" not in rt.select(["docs/notes/my-note.md"], tree).tests


def test_the_real_tree_s_stage_rules_guard_every_module():
    sel = rt.select(["app/surfaces/web.py"])
    assert "tests/test_stage_rules.py" in sel.tests, sel.tests.get("tests/test_stage_rules.py")


@pytest.mark.parametrize("ground", ["requirements.txt", "tests/conftest.py", "Dockerfile", "constraints.txt"])
def test_a_change_to_every_test_s_ground_is_the_full_suite(tree, ground):
    sel = rt.select([ground, "app/a.py"], tree)
    assert sel.full and ground in sel.full
    assert rt.listing(sel).startswith("tests/   # the full suite")
    assert rt.listing(sel, picks=True).startswith("tests/test_a.py"), "a review runs the picks"


def test_a_hub_counts_by_the_names_the_change_touched(tree):
    sel = rt.select(["app/store/config.py"], tree, names={"app/store/config.py": {"X"}})
    assert sel.tests["tests/test_reader.py"] == ["imports app.ask.reader, which reads X (app.store.config, changed)"]
    assert "tests/test_config_only.py" not in sel.tests, "importing the hub is not reading the name"
    sel = rt.select(["app/store/config.py"], tree, names={"app/store/config.py": {"Y"}})
    assert sel.tests["tests/test_names_y.py"] == ["names app.store.config's Y (changed)"]
    assert "tests/test_reader.py" not in sel.tests


def test_a_hub_whose_names_are_not_known_falls_back_to_its_importers(tree):
    sel = rt.select(["app/store/config.py"], tree)
    assert {"tests/test_config_only.py", "tests/test_names_y.py", "tests/test_reader.py"} - {
        t for t in sel.tests if "imports app.store.config" in sel.tests[t]} == {"tests/test_reader.py"}


def test_what_no_rule_covers_is_said(tree):
    _write(tree, {"app/lonely.py": "", "deploy/notes.txt": ""})
    sel = rt.select(["app/lonely.py", "deploy/notes.txt"], tree)
    assert sel.uncovered == ["app/lonely.py", "deploy/notes.txt"]
    assert "no rule covered" in rt.report(sel)


def test_explain_says_why_a_test_was_left_out(tree):
    lines = rt.explain("tests/test_pkg.py", ["app/a.py"], tree)
    assert lines[0] == "tests/test_pkg.py: NOT picked" and "app.pkg" in lines[1]
    assert rt.explain("tests/test_a.py", ["app/a.py"], tree)[0].startswith("tests/test_a.py: picked — imports app.a")


def _git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True,
                   capture_output=True)


def test_the_names_a_hub_change_touches_are_read_off_its_diff(tree):
    _git(tree, "init", "-q")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "base")
    (tree / "app/store/config.py").write_text("X = 1\nY = 3\n\ndef f():\n    return 0\n", encoding="utf-8")
    _git(tree, "commit", "-qam", "Y")
    assert rt.changed_names("app/store/config.py", "HEAD~1", "HEAD", tree) == {"Y"}
    assert rt.changed_files("HEAD~1", "HEAD", tree) == ["app/store/config.py"]
    (tree / "app/store/config.py").write_text("X = 1\nY = 3\n\ndef f():\n    return 1\n", encoding="utf-8")
    _git(tree, "commit", "-qam", "f")
    assert rt.changed_names("app/store/config.py", "HEAD~1", "HEAD", tree) is None, "a function: more than names"


def test_a_subpackage_module_that_imports_the_change_at_module_level_is_one_hop(tree):
    """München, 2026-12-01: acquire's test_engine reaches transport_https
    through app.acquire.engine, and the direct rule left it out."""
    sel = rt.select(["app/pkg/wire.py"], tree)
    assert sel.tests["tests/test_engine.py"] == ["imports app.pkg.engine, which imports app.pkg.wire (same package)"]
    assert "tests/test_lazy_sib.py" not in sel.tests, "a function's lazy import is not followed a hop"


def test_the_top_level_package_takes_no_hop(tree):
    """The top-level app/ is the application: a hop there reaches most of it
    (+86 to +236 files through the pages' module and the API's, measured)."""
    sel = rt.select(["app/a.py"], tree)
    assert "tests/test_top.py" not in sel.tests


def test_a_module_that_was_top_level_takes_no_hop_in_its_layers_package(tree):
    """Stage 6c put the top-level modules in their layers' packages. The hop
    is still not taken from one of them, nor through one, so the move changed
    no selection: app/_moved.py says which they are."""
    _write(tree, {
        "app/_moved.py": 'MOVED: dict[str, str] = {\n    "wire": "pkg.wire",\n    "late": "pkg.late",\n}\n',
        "app/pkg/late.py": "from . import other\n",
        "tests/test_late.py": "from app.pkg import late\n",
    })
    rt._moved.cache_clear()
    assert rt._moved(tree) == {"app.pkg.wire", "app.pkg.late"}
    assert "tests/test_engine.py" not in rt.select(["app/pkg/wire.py"], tree).tests, "from one that was top-level"
    assert "tests/test_late.py" not in rt.select(["app/pkg/other.py"], tree).tests, "through one that was top-level"
    (tree / "app" / "_moved.py").unlink()
    rt._moved.cache_clear()
    assert "tests/test_engine.py" in rt.select(["app/pkg/wire.py"], tree).tests
    assert "tests/test_late.py" in rt.select(["app/pkg/other.py"], tree).tests


def test_the_real_tree_keeps_the_selection_it_had_before_the_move():
    """On the tree itself: the modules the move took are known, none of them
    hops, a module that was in a package before still does — among the ones
    that were there with it — and the routes are read where the surfaces are."""
    rt._moved.cache_clear()
    was_top = rt._moved(rt.ROOT)
    assert {"app.store.db", "app.surfaces.web", "app.node.worker", "app.hold.archive"} <= was_top
    assert "app.hold.runs" not in was_top and "app.share.seeder" not in was_top
    assert rt._siblings_importing("app/store/db.py", "app.store.db", rt.ROOT) == []
    beside = rt._siblings_importing("app/hold/runs.py", "app.hold.runs", rt.ROOT)
    assert beside and not set(beside) & was_top
    routes = {path for path, _ in rt._handlers(rt.ROOT)}
    assert "/admin/system/gpu" in routes or any(r.endswith("/system/gpu") for r in routes), sorted(routes)[:20]


def test_the_hard_link_scan_is_a_guard_for_any_python_change(tmp_path):
    """The staging of 6d3ab6b4: a tuple of words in the pilot read as the
    `link` command, and only the full suite ran the scan."""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "x.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_no_hard_links.py").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "test_invariant_guards.py").write_text("", encoding="utf-8")
    sel = rt.select(["tools/x.py"], tmp_path)
    assert {"tests/test_no_hard_links.py", "tests/test_invariant_guards.py"} <= set(sel.tests)


def test_a_plugin_change_picks_the_tests_that_reach_a_plugin_through_the_registry(tmp_path):
    _write(tmp_path, {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/books/__init__.py": "",
        "app/plugins/books/source.py": "PARSER_VERSION = 2\n",
        "tests/test_quarantine.py": "def test_x():\n    from app import collections\n"
                                    "    collections.PLUGIN_REGISTRY['books']\n",
        "tests/test_at.py": "def test_y():\n    from app import collections\n    collections.plugin_at(None, 1)\n",
        "tests/test_other.py": "def test_z():\n    from app import collections\n",
    })
    sel = rt.select(["app/plugins/books/source.py"], tmp_path)
    assert {"tests/test_quarantine.py", "tests/test_at.py"} <= _picked(sel)
    assert "tests/test_other.py" not in _picked(sel)
    assert "PLUGIN_REGISTRY" in "; ".join(sel.tests["tests/test_quarantine.py"])
    assert "app/plugins/books/source.py" not in sel.uncovered
    assert "tests/test_quarantine.py" not in _picked(rt.select(["app/a.py"], tmp_path))


def test_a_plugin_change_picks_a_test_that_names_its_key_and_pins_a_digest(tmp_path):
    """2026-12-07: test_pair_calibration creates a gutenberg collection by its
    registry key and pins its collection_id; gutenberg's parser 13 moved it,
    and no rule picked the test (18c7df8c's deploy failed on it)."""
    pin = "sha256:" + "9" * 64
    _write(tmp_path, {
        "app/__init__.py": "",
        "app/plugins/__init__.py": "",
        "app/plugins/books/__init__.py": "",
        "app/plugins/books/source.py": "PARSER_VERSION = 13\n",
        "tests/test_golden.py": f"def test_x():\n    create(root, 'books')\n    assert cid == '{pin}'\n",
        "tests/test_named.py": "def test_y():\n    create(root, \"books\")\n",
        "tests/test_other_pin.py": f"def test_z():\n    create(root, 'films')\n    assert cid == '{pin}'\n",
    })
    sel = rt.select(["app/plugins/books/source.py"], tmp_path)
    assert "tests/test_golden.py" in _picked(sel)
    assert "'books'" in "; ".join(sel.tests["tests/test_golden.py"])
    assert "tests/test_named.py" not in _picked(sel), "the key alone is a third of the suite"
    assert "tests/test_other_pin.py" not in _picked(sel), "another plugin's golden"
    assert "app/plugins/books/source.py" not in sel.uncovered


def test_a_file_the_deploy_s_stage_one_checks_read_picks_their_test(tmp_path):
    """2026-12-07: #1280 changed `REWRITE_WAIT_S = 60.0` in app/store/vector_index.py,
    which a stage-1 check of the deploy script greps for; no test names the
    module's path, the gate left test_deploy_stage1_checks out, and
    ac9337aa's deploy stopped at staging."""
    _write(tmp_path, {
        "app/__init__.py": "",
        "app/store/vector_index.py": "REWRITE_WAIT_S = 1800.0\n",
        "app/other.py": "X = 1\n",
        rt.DEPLOY_SCRIPT: 'grep -q "^REWRITE_WAIT_S = 60.0" "$ROOT/src.new/app/store/vector_index.py"   # #106\n'
                          'test -s "$ROOT/src.new/tools/measure/x.py"\n',
        rt.STAGE1_TEST: "def test_x():\n    pass\n",
    })
    sel = rt.select(["app/store/vector_index.py"], tmp_path)
    assert rt.STAGE1_TEST in _picked(sel)
    assert "stage-1 checks read app/store/vector_index.py" in "; ".join(sel.tests[rt.STAGE1_TEST])
    assert "app/store/vector_index.py" not in sel.uncovered
    assert rt.STAGE1_TEST not in _picked(rt.select(["app/other.py"], tmp_path)), "a file no check reads"


def test_the_real_deploy_script_s_checks_are_read_as_paths():
    """The pattern reads the real script: the file #1280 moved is among its paths."""
    script = (rt.ROOT / rt.DEPLOY_SCRIPT).read_text(encoding="utf-8")
    paths = set(rt._STAGED_PATH.findall(script))
    assert "app/store/vector_index.py" in paths and len(paths) > 50


# ---- the Dockerfile, stage by stage (operator, 2026-12-26) ----------------------

_DOCKERFILE = """ARG PY=3.12
FROM python:${PY}-slim AS base
RUN pip install -r requirements.txt
# the native modules
FROM base AS native
RUN python -m tools.build_native --out /native
FROM node:22-slim AS gui
COPY gui/ ./
RUN npm ci \\
    && npm run build
FROM base AS dev
COPY --from=native /native/ ./
COPY --from=gui /build/app/static/gui ./app/static/gui
FROM base AS runtime
COPY --from=native /native/ ./
COPY --from=gui /build/app/static/gui ./app/static/gui
"""


def _docker_tree(tmp_path):
    _write(tmp_path, {
        "Dockerfile": _DOCKERFILE,
        "tests/test_gui.py": "SERVED = 'app/static/gui'\n",
        "tests/test_image.py": "IMAGE = 'Dockerfile'\n",
        "tests/test_other.py": "X = 1\n",
    })
    return tmp_path


def test_a_stage_built_apart_and_copied_picks_the_tests_of_what_it_copies(tmp_path):
    """The web interface's stage (2026-12-26) made the whole suite the gate of a
    deploy: a stage no stage is built FROM, reaching the images by COPY --from."""
    root = _docker_tree(tmp_path)
    after = _DOCKERFILE.replace("npm run build", "npm run build -- --mode production")
    sel = rt.select(["Dockerfile"], root, dockerfile=(_DOCKERFILE, after))
    assert sel.full is None
    assert sel.tests["tests/test_gui.py"] == ["names app/static/gui, which the Dockerfile's changed stage builds"]
    assert "tests/test_image.py" in sel.tests and "tests/test_other.py" not in sel.tests
    assert not sel.uncovered
    # a new stage of that kind, and the COPY lines that bring it in
    before = _DOCKERFILE.replace("FROM node:22-slim AS gui\nCOPY gui/ ./\nRUN npm ci \\\n    && npm run build\n", "")
    before = before.replace("COPY --from=gui /build/app/static/gui ./app/static/gui\n", "")
    assert rt.dockerfile_reach(before, _DOCKERFILE) == ({"app/static/gui"}, None)


@pytest.mark.parametrize("edit, why", [
    (("RUN pip install -r requirements.txt", "RUN pip install -U -r requirements.txt"), "stage base, which other stages"),
    (("ARG PY=3.12", "ARG PY=3.13"), "global ARGs"),
    (("FROM base AS dev\n", "FROM base AS dev\nRUN apt-get install -y git\n"), "stage dev changed: RUN apt-get"),
    (("FROM base AS runtime", "FROM python:3.13-slim AS runtime"), "stage runtime changed what it is built FROM"),
    (("COPY --from=native /native/ ./\nCOPY --from=gui", "COPY --from=native /native2/ ./\nCOPY --from=gui"),
     "copied into the root of the tree"),
    (("RUN python -m tools.build_native --out /native", "RUN python -m tools.build_native --out /native -j8"),
     "copied into the root of the tree"),
])
def test_a_change_to_what_the_images_stand_on_is_still_the_full_suite(tmp_path, edit, why):
    root = _docker_tree(tmp_path)
    after = _DOCKERFILE.replace(*edit, 1)
    assert after != _DOCKERFILE
    sel = rt.select(["Dockerfile"], root, dockerfile=(_DOCKERFILE, after))
    assert sel.full and why in sel.full, sel.full
    assert rt.listing(sel).startswith("tests/   # the full suite")


def test_comments_move_nothing_and_an_unknown_diff_is_the_full_suite(tmp_path):
    root = _docker_tree(tmp_path)
    after = _DOCKERFILE.replace("# the native modules", "# the native modules, compiled\n\n# twice said")
    assert rt.dockerfile_reach(_DOCKERFILE, after) == (set(), None)
    sel = rt.select(["Dockerfile"], root, dockerfile=(_DOCKERFILE, after))
    assert sel.full is None and "tests/test_gui.py" not in sel.tests
    assert rt.select(["Dockerfile"], root).full, "--files: the diff is not known"


def test_the_real_dockerfile_is_read_stage_by_stage():
    got = rt._stages((rt.ROOT / "Dockerfile").read_text(encoding="utf-8"))
    assert got is not None
    _head, stages = got
    assert {"base", "dev", "runtime"} <= set(stages)
    text = (rt.ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert rt.dockerfile_reach(text, text) == (set(), None)
