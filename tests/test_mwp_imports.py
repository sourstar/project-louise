"""app/plugins/wikipedia/mwp_imports.py: mwparserfromhell's parse_anything
without its per-call imports — installed in every module that bound it, the
same tree as the library's own for every kind of input, and nothing done on
another library version."""
import sys

import mwparserfromhell
import pytest
from mwparserfromhell.nodes import Text

from app.plugins.wikipedia import mwp_imports, wikitext  # noqa: F401 — wikitext installs it


def test_installed_in_every_module_that_bound_it():
    assert mwp_imports.installed()
    assert mwparserfromhell.parse is mwp_imports.parse_anything
    for name, mod in sys.modules.items():
        if name.startswith("mwparserfromhell") and hasattr(mod, "parse_anything"):
            assert mod.parse_anything is mwp_imports.parse_anything, name


INPUTS = ["", "plain", "{{a|b=[[c|d]]|{{e}}}} ''x'' <ref name=r>{{cite|u=1}}</ref>\n== H ==\n{|\n|a||b\n|}",
          b"bytes [[x]]", 12, None, [ "a", Text("b"), "[[c]]"], ("{{x}}", 3)]


def _tree(code):
    return [(type(n).__name__, str(n)) for n in code.filter(recursive=True)]


@pytest.mark.parametrize("value", INPUTS, ids=range(len(INPUTS)))
def test_the_same_tree_as_the_librarys_own(value):
    assert _tree(mwp_imports.parse_anything(value)) == _tree(mwp_imports._ORIGINAL(value))
    assert str(mwp_imports.parse_anything(value)) == str(mwp_imports._ORIGINAL(value))


def test_a_wrong_type_is_refused_in_the_same_words():
    with pytest.raises(ValueError) as ours:
        mwp_imports.parse_anything(1.5)
    with pytest.raises(ValueError) as theirs:
        mwp_imports._ORIGINAL(1.5)
    assert str(ours.value) == str(theirs.value)


def test_another_library_version_keeps_its_own(monkeypatch):
    monkeypatch.setattr(mwparserfromhell, "__version__", "0.8.0")
    assert mwp_imports.install() is False
