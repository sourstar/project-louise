"""tools/measure/rdf_cost.py: per-document rdf cost, by unit kind, over one
population parsed through each collection's own plugin instance."""
from types import SimpleNamespace as NS

from tools.measure import rdf_cost


class _Plugin:
    PARSER_VERSION = 7
    TABLES = True
    ARCHIVE_SUPERSEDED = True

    def read_metadata(self, path, native_id):
        if native_id == 3:
            raise ValueError("withdrawn")
        return {"title": "t"}

    def work_span(self, row):
        return (row["path"], 1)


def test_measure_counts_kinds_spans_and_failures():
    c = NS(name="wikipedia-nemo", codex=NS(parser=NS(version=7)), plugin_instance=lambda: _Plugin())
    rows = [{"uid": f"w:{i}", "native_id": str(i), "path": p} for i, p in
            enumerate(["/d/a.bz2|1", "/d/a.bz2|1", "/d/a.bz2|2", "/d/b.bz2|1"])]
    got = rdf_cost.measure(c, rows, profile=5)
    assert got["parser_version"] == 7 and got["plugin_parser"] == 7 and got["tables"] is True
    assert got["docs"] == 4 and got["spans"] == 3 and got["docs_per_span"] == 1.33
    assert got["failed"] == {"ValueError": 1}
    assert sum(k["docs"] for k in got["by_kind"].values()) == 4
    assert got["profile"], "cProfile's top functions"


def test_saved_uids_are_read_back_in_order(tmp_path):
    f = tmp_path / "uids.txt"
    f.write_text("w:2\n\nw:1\n", encoding="utf-8")
    assert rdf_cost.read_uids(f) == ["w:2", "w:1"]


def test_unpatched_parses_with_the_librarys_own_parse_anything():
    import mwparserfromhell
    from mwparserfromhell import utils

    from app.plugins.wikipedia import mwp_imports
    mwp_imports.install()
    patched = utils.parse_anything
    with rdf_cost._parse_anything(True):
        assert utils.parse_anything is not patched
    assert utils.parse_anything is patched and mwparserfromhell.utils.parse_anything is patched
    with rdf_cost._parse_anything(False):
        assert utils.parse_anything is patched
