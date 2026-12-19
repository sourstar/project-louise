"""THE PACKAGE ROOT. Two things are here and nothing else.

`APP_DIR`, where the package is on disk. The tables, templates and word
lists that sit beside the code are found from it, never from the file of
the module that reads them: a module moves into its package
(docs/notes/architecture-layout.md §10) and what it reads does not.

THE NAME A MODULE HAD BEFORE IT MOVED (`_moved.MOVED`). `python -m
app.surfaces.louise`, `app.surfaces.api:app` and an operator's `from app import db` are what
programs and people OUTSIDE this tree say — container commands, cron lines,
runbooks — and the layout "changes ... no command" (the note, §8). An old
name gives THE module, the one object its new name gives, never a second
copy of it; run with `-m`, it runs the module as `python -m` runs its new
name. Nothing inside the tree says an old name
(tests/test_layout_modules.py).

THE STANDARD this is: a meta path finder (PEP 302, PEP 451), as setuptools
aliases its vendored packages (`pkg_resources.extern.VendorImporter`); the
launch is `runpy.run_module(..., alter_sys=True)`, which is what `-m` does.
PEP 562's module `__getattr__` would answer `from app import db` alone, not
`import app.store.db`, `from app.store.db import connect` or `-m`.
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from pathlib import Path
from types import CodeType, ModuleType

from ._moved import MOVED

APP_DIR = Path(__file__).parent


class _Moved(importlib.abc.MetaPathFinder, importlib.abc.InspectLoader):
    """`app.<old name>` is the module at `app.<MOVED[old name]>`."""

    def __init__(self) -> None:
        self._specs: dict[str, importlib.machinery.ModuleSpec | None] = {}

    @staticmethod
    def _now(fullname: str) -> str | None:
        head, _, name = fullname.partition(".")
        return f"{head}.{MOVED[name]}" if head == __name__ and name in MOVED else None

    def find_spec(self, fullname, path=None, target=None):   # noqa: ANN001 — the protocol's own signature
        return importlib.machinery.ModuleSpec(fullname, self) if self._now(fullname) else None

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType:
        module = importlib.import_module(self._now(spec.name) or spec.name)
        # the import machinery is about to write the old name's spec onto the
        # module it is handed: kept here, put back in `exec_module`, or
        # `importlib.reload` and a pool's spawned child would ask for the
        # module by a name that loads nothing
        self._specs[spec.name] = getattr(module, "__spec__", None)
        return module

    def exec_module(self, module: ModuleType) -> None:
        for name, real in list(self._specs.items()):
            if sys.modules.get(name) is module:
                module.__spec__ = real
                del self._specs[name]

    def get_code(self, fullname: str) -> CodeType | None:
        """What `python -m app.<old name>` runs: the module at its new name,
        as `__main__`, exactly as `-m` would."""
        now = self._now(fullname)
        if now is None:
            return None
        return compile(f"import runpy\nrunpy.run_module({now!r}, run_name='__main__', alter_sys=True)\n",
                       f"<{fullname} is {now}>", "exec")

    def get_source(self, fullname: str) -> str | None:
        return None


if not any(isinstance(f, _Moved) for f in sys.meta_path):
    sys.meta_path.append(_Moved())
