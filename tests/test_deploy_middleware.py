"""THE METHODS OF THE TRUENAS MIDDLEWARE THE DEPLOY CALLS ARE THE MIDDLEWARE'S,
by name (`c.call("app.config", APP)`, `midclt call app.update …`).

`app.` there is the host's apps service, and `app.config` is also the name a
module of this tree had. On 2026-12-19 the move of the modules into their
layers' packages (tools/layout_modules.py) re-worded the method as if it were
the module — `c.call("app.store.config", APP)` in five scripts — together with
the test that plays the middleware to one of them, so every test passed; the
node's deploy stopped at its first call ("Method does not exist") and rolled
back. No test here can ask the middleware what it has: the names are pinned
to the ones the deploy called before, which the node's middleware answered.
A new one is added here by whoever saw the middleware answer it."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: what deploy/ calls, each answered by the node's middleware (TrueNAS SCALE 25.x: the `app` service
#: is the host's applications, `core.get_jobs` its job list)
METHODS = {"app.config", "app.query", "app.start", "app.stop", "app.update", "core.get_jobs"}

#: `c.call("name", …)` of truenas_api_client, in a script or in the Python a shell script runs inline
CALL = re.compile(r"""\.call\(\s*["']([A-Za-z_][\w.]*)["']""")
#: `midclt call name`, also `midclt call -job name`
MIDCLT = re.compile(r"midclt\s+call\s+(?:-\w+\s+)*([A-Za-z_][\w.]*)")


def _called() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in sorted((ROOT / "deploy").rglob("*")):
        if not f.is_file() or f.suffix not in (".py", ".sh", ".md", ".yaml", ".yml", ""):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if "truenas_api_client" not in text and "midclt" not in text:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for m in (*CALL.finditer(line), *MIDCLT.finditer(line)):
                out.setdefault(m.group(1), []).append(f"{f.relative_to(ROOT).as_posix()}:{i}")
    return out


def test_every_method_the_deploy_calls_is_one_the_middleware_answered():
    called = _called()
    unknown = {name: places[:3] for name, places in called.items() if name not in METHODS}
    assert not unknown, (f"deploy/ calls middleware methods nobody saw answered: {unknown} — a method's name is "
                         "the middleware's, never a module of app/ (tools/layout_modules.py, MIDDLEWARE)")


def test_the_list_is_what_the_deploy_calls():
    """Both ways, so the list stays the deploy's: a method no script calls
    any more leaves it, and the scan is seen to find the calls it guards."""
    called = _called()
    assert set(called) == METHODS, (sorted(set(called) - METHODS), sorted(METHODS - set(called)))
    assert len(called["app.config"]) >= 10 and len(called["app.update"]) >= 5


def test_the_scripts_that_read_the_apps_configuration_ask_for_it_by_its_name():
    """The five the deploy runs on the host, each of which the move re-worded."""
    for name in ("flatten_mounts", "oneoff_worker", "rename_mounts", "set_mem_limits", "set_platform_image"):
        text = (ROOT / "deploy" / "16f" / f"{name}.py").read_text(encoding="utf-8")
        assert 'c.call("app.config", APP)' in text, name
        assert "app.store" not in text and "app.engines" not in text.replace("app/engines/", ""), name
