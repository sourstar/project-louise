"""mwparserfromhell's `parse_anything` WITHOUT ITS PER-CALL IMPORTS.

The library's `utils.parse_anything` begins with four `from . import`
statements (`Node`, `Parser`, `SmartList`, `Wikicode`; a cyclic import kept
local on purpose). Every node the builder makes calls it — a Template's name
and each parameter, a link's title and text, a tag's attributes — so one
dump page runs it ~1,200 times. Each local `from x import y` is a trip
through importlib's `_handle_fromlist` and `_bootstrap.parent`: measured on
the node (München, 2026-12-18, tools/measure/rdf_cost.py over 2,000 pending
wikipedia-nemo pages, parser 7, 49.9 ms a page) 9.42 M + 12.5 M calls, 8.1 s
of the run's ~100 s.

`install()` rebinds the name, in `utils` and in every library module that
bound it at import (`from ..utils import parse_anything`), to `parse_anything`
below: the library's own body, version 0.7.3, its imports done once at
module level. The same branches in the same order, so the same tree for the
same input (tests/test_wikitext_identity.py compares parse_all's bytes with
the code before, and tests/test_mwp_imports.py the trees and the binding).
Installed only where the library's own function IS this body: its source,
read at install, is compared with ours as syntax trees with the docstrings
and the `from . import` lines left out (`same_body`). The node's 0.7.2 and
0.7.3 have the same body (checked against both sources, 2026-12-18); any
version that differs keeps the library's own function, untouched.

`original()` puts the library's own back for the length of a `with` block:
tools/measure/wikitext_identity.py runs its reference side under it, so the
check compares the code before, UNPATCHED, with the live code, patched.

The standard alternative, written down: the change belongs upstream
(earwig/mwparserfromhell, utils.py: import the four names lazily once, e.g.
at first call into module globals). Adopting it takes a release; once one
ships, this module is deleted and nothing else changes.
"""
from __future__ import annotations

import ast
import contextlib
import inspect
import sys
import textwrap
import threading
from typing import Any

import mwparserfromhell
from mwparserfromhell import utils as _utils
from mwparserfromhell.nodes import Node
from mwparserfromhell.parser import Parser
from mwparserfromhell.smart_list import SmartList
from mwparserfromhell.wikicode import Wikicode

#: the library versions whose `parse_anything` body was read and found this
#: one (said in the docstring); the gate itself is `same_body`
COPIED_FROM = ("0.7.2", "0.7.3")

_ORIGINAL = _utils.parse_anything


def parse_anything(
    value: Any, context: int = 0, *, skip_style_tags: bool = False
) -> Wikicode:
    """`mwparserfromhell.utils.parse_anything` (0.7.3), its imports hoisted."""
    if isinstance(value, Wikicode):
        return value
    if isinstance(value, Node):
        return Wikicode(SmartList([value]))
    if isinstance(value, str):
        return Parser().parse(value, context, skip_style_tags)
    if isinstance(value, bytes):
        return Parser().parse(value.decode("utf8"), context, skip_style_tags)
    if isinstance(value, int):
        return Parser().parse(str(value), context, skip_style_tags)
    if value is None:
        return Wikicode(SmartList())
    if hasattr(value, "read"):
        return parse_anything(value.read(), context, skip_style_tags=skip_style_tags)
    try:
        nodelist = SmartList()
        for item in value:
            nodelist += parse_anything(
                item, context, skip_style_tags=skip_style_tags
            ).nodes
        return Wikicode(nodelist)
    except TypeError as exc:
        error = (
            "Needs string, Node, Wikicode, file, int, None, or "
            "iterable of these, but got {0}: {1}"
        )
        raise ValueError(error.format(type(value).__name__, value)) from exc


def _body(fn) -> str:
    """A function's body as a syntax tree, its docstring and its `from .
    import` statements left out."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    func = tree.body[0]
    body = [st for st in func.body
            if not isinstance(st, ast.ImportFrom)
            and not (isinstance(st, ast.Expr) and isinstance(getattr(st, "value", None), ast.Constant)
                     and isinstance(st.value.value, str))]
    return "\n".join(ast.dump(st) for st in body) + "|" + ast.dump(func.args)


def same_body(original=None) -> bool:
    """The library's `parse_anything` is ours but for its imports."""
    try:
        return _body(original or _ORIGINAL) == _body(parse_anything)
    except (OSError, TypeError, SyntaxError, IndexError):
        return False        # its source cannot be read: not proven the same


def _bound(fn) -> list:
    return [mod for name, mod in list(sys.modules.items())
            if (name == "mwparserfromhell" or name.startswith("mwparserfromhell."))
            and getattr(mod, "parse_anything", None) is fn]


def _rebind(old, new) -> None:
    for mod in _bound(old):
        mod.parse_anything = new
    if mwparserfromhell.parse is old:
        mwparserfromhell.parse = new


def installed() -> bool:
    return _utils.parse_anything is parse_anything


def install() -> bool:
    """Rebind every library module's `parse_anything` to ours; True where it
    did, False where the library's own is not this body."""
    if installed():
        return True
    if not same_body():
        return False
    _rebind(_ORIGINAL, parse_anything)
    return True


_switch = threading.Lock()


@contextlib.contextmanager
def original():
    """The library's own `parse_anything` for the block, ours again after
    (where it was installed). One process, one block at a time."""
    with _switch:
        was = installed()
        if was:
            _rebind(parse_anything, _ORIGINAL)
        try:
            yield
        finally:
            if was:
                _rebind(_ORIGINAL, parse_anything)
