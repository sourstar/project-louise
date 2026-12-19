"""A KEPT PARSER ANSWERS ONLY FOR ITS OWN VERSION (invariant 3; 03 §3.4).
`collections.plugin_at` decides whether a running image parses a Codex's
records as its reference did (`equivalence.equivalent_by_versions`). A plugin
whose `at_parser_version` named its own version by number ("13 is this one")
kept answering for 13 after a bump to 14: the image would claim the Codex's
parser without carrying it, and the per-image proof would be skipped
(test_quarantine's invariant-3 test, red on main c7065dbe)."""
from app.engines import collections as collections_mod


def test_whatever_plugin_at_answers_parses_at_the_version_asked():
    for name, plugin in collections_mod.PLUGIN_REGISTRY.items():
        own = int(getattr(plugin, "PARSER_VERSION", -1))
        for asked in range(0, own + 3):
            got = collections_mod.plugin_at(plugin, asked)
            assert got is None or int(got.PARSER_VERSION) == asked, (name, asked)


def test_a_bumped_parser_never_answers_for_the_version_it_left(monkeypatch):
    for name, plugin in collections_mod.PLUGIN_REGISTRY.items():
        own = int(getattr(plugin, "PARSER_VERSION", -1))
        if own < 0:
            continue
        with monkeypatch.context() as m:
            m.setattr(plugin, "PARSER_VERSION", own + 1)
            assert collections_mod.plugin_at(plugin, own) is not plugin, name


def test_plugin_at_refuses_an_answer_whose_own_version_is_not_the_one_asked():
    class Plugin:
        PARSER_VERSION = 14

        def at_parser_version(self, version):
            return {13: self, 12: old}.get(version)      # "13: self", left after a bump

    class Old:
        PARSER_VERSION = 12

    old, plugin = Old(), Plugin()
    assert collections_mod.plugin_at(plugin, 14) is plugin
    assert collections_mod.plugin_at(plugin, 13) is None
    assert collections_mod.plugin_at(plugin, 12) is old
    assert collections_mod.plugin_at(plugin, 11) is None
