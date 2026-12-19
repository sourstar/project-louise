"""One rule over two coverages is two cuts (2026-12-18, wikipedia-nemo's
scheduled check: "FAIL chunks 2667106 re-cut, 14 failing").

An `archive:<id>` layer rule reads the archive's `coverage` from the Codex's
credits (06 §6.3), and a sister derived into a new space keeps no archive
credit (02 §2.7: the archive entries follow the space). wikipedia-nemo's rule
was wikipedia's word for word and matched nothing: the archive-read articles
fell to her CDC layer, while she carried wikipedia's chunks_root (cut
VERBATIM) and read wikipedia's text index. Every comparison that says "these
two cut alike" now reads the rule's input too: `seed.record_differences`, the
text index identity, the sister command's `cut`."""
from __future__ import annotations

from types import SimpleNamespace

from app.format import layers as layers_mod
from app.hold import text_index
from app.hold import seed
from app.hold.codex import Chunker, Credit, Layer
from tests.hold.conftest import pubmed, replaced, with_credits

WIKI = "upstash-wikipedia-2024-06"
COVERAGE = {"ids_per_shard": 10 ** 10, "shards": 11}
TWO = (Layer(Chunker("verbatim", 1, {}), f"archive:{WIKI}"),
       Layer(Chunker("cdc", 1, {"target": 4000, "min": 1000, "max": 8000}), "default"))


def _archive(coverage=COVERAGE) -> Credit:
    return Credit(kind="archive", archive=WIKI, producer="Upstash", license="CC-BY-SA-4.0",
                  attribution="Wikipedia, embedded by Upstash, 2024-06", coverage=coverage)


def _mother():
    return replaced(pubmed(), layers=TWO, credits=with_credits(_archive()))


def _new_space_sister():
    """Her sister's layers, no archive credit: `derive --encoder-from`."""
    return replaced(pubmed(), layers=TWO, credits=with_credits())


def test_the_rule_input_is_the_coverage_the_codex_declares_and_none_elsewhere():
    m, s = _mother(), _new_space_sister()
    assert layers_mod.rule_input(m, f"archive:{WIKI}") == COVERAGE
    assert layers_mod.rule_input(s, f"archive:{WIKI}") is None, "no credit: the rule covers nothing"
    assert layers_mod.rule_input(m, "default") is None
    assert layers_mod.rule_input(m, "field:lang=en") is None, "a field rule reads the record alone"


def test_the_sister_without_the_credit_cuts_an_archive_read_article_by_her_last_layer():
    """The failure itself: one id, one rule text, two layers."""
    archive_read = 5 * 10 ** 10 + 123            # an archive-read article (ids.py)
    assert layers_mod.layer_of(_mother(), archive_read).chunker == "verbatim"
    assert layers_mod.layer_of(_new_space_sister(), archive_read).chunker == "cdc"
    dump_read = 10 ** 12 + archive_read
    assert layers_mod.layer_of(_mother(), dump_read).chunker == \
        layers_mod.layer_of(_new_space_sister(), dump_read).chunker == "cdc"


def test_record_differences_names_the_layers_when_only_the_coverage_differs():
    """Before: [] — and her snapshot carried her sister's chunks_root."""
    assert seed.record_differences(_mother(), _new_space_sister()) == ["layers"]
    assert seed.record_differences(_mother(), _mother()) == []
    narrower = replaced(pubmed(), layers=TWO, credits=with_credits(
        _archive({"ids_per_shard": 10 ** 10, "shards": 2})))
    assert seed.record_differences(_mother(), narrower) == ["layers"]


def test_a_collection_without_an_archive_rule_compares_as_before():
    """pubmed's one `default` layer: its rule reads the record alone, so
    another archive credit changes no cut (the credit is the space's)."""
    a = pubmed()
    b = replaced(pubmed(), credits=with_credits(_archive()))
    assert seed.record_differences(a, b) == []


def _held(name, codex):
    return SimpleNamespace(name=name, codex=codex, plugin=codex.plugin, slices="all", profile=None)


def test_the_text_index_identity_differs_when_the_coverage_does():
    """She read an index cut VERBATIM for documents her own Codex cuts by
    CDC: the identities were equal. Now they are not, and `_why` withholds
    her text leg."""
    m, s = _mother(), _new_space_sister()
    assert text_index.identity(_held("w", m)) == text_index.identity(_held("w2", m))
    assert text_index.identity(_held("w", m)) != text_index.identity(_held("wn", s))


def test_the_text_index_identity_of_a_layer_without_an_archive_rule_is_unchanged():
    """No `covers` key where no rule reads an archive: every index identity
    held today but wikipedia's hashes as it did."""
    c = pubmed()
    body = text_index._identity_body(_held("p", c))
    assert all("covers" not in l for l in body["layers"])
    assert body["layers"] == [text_index._layer_key(l) for l in c.layers]
