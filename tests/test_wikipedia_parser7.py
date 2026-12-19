"""Wikipedia parser 7 (operator, 2026-12-13; docs/notes/wikipedia-archive-refresh.md):
a table in the third form, one line per row with each cell named by its column,
and every page the dump run holds read from that dump, the archive keeping only
the articles the run no longer holds."""
import bz2

import pyarrow.parquet as pq
import pytest

from app.engines import plugin_io
from app.plugins.base import DiscoverState
from app.plugins.wikipedia import SOURCE, archive, wikitext
from app.plugins.wikipedia import source as wsrc
from app.plugins.wikipedia.ids import native_id_of
from tests.test_wikipedia_two_sources import DUMP, _page, _rows

TABLE = """Lead.
{| class="wikitable sortable"
|+ Governors of Delaware
! scope="col" | No. !! Governor !! colspan="2" | Term
|-
! # !! !! Took office !! Left office
|-
! scope="row" | 61
| [[J. Caleb Boggs]] || 1953 || 1960<ref>Smith 1999.</ref>
|-
| rowspan="2" | 62 || David P. Buckson || 1960
| 1961
|-
| Elbert N. Carvel || {{convert|5|km}} || 1965
|-
! colspan="4" | 1970s
|-
| 63 || Russell W. Peterson || 1969 || 1973
|}
After."""


def test_a_table_is_one_line_per_row_each_cell_named_by_its_column():
    body = wikitext.parse_all(TABLE)["sections"][0][1]
    assert body.split("\n") == [
        "Lead.", "",
        "Governors of Delaware",
        "No. / #: 61; Governor: J. Caleb Boggs; Term / Took office: 1953; Term / Left office: 1960",
        # rowspan: 62 under both rows; the citation is in `references`, not the cell
        "No. / #: 62; Governor: David P. Buckson; Term / Took office: 1960; Term / Left office: 1961",
        "No. / #: 62; Governor: Elbert N. Carvel; Term / Took office: 5 km; Term / Left office: 1965",
        "1970s",                                   # a full-width header row is a line
        "No. / #: 63; Governor: Russell W. Peterson; Term / Took office: 1969; Term / Left office: 1973",
        "", "After."]


def test_parser_6_runs_the_cells_together_as_before():
    six = wikitext.parse_all(TABLE, tables=False)["sections"][0][1]
    assert "Governor:" not in six and "J. Caleb Boggs" in six
    assert wikitext.parse_all(TABLE, tables=False) != wikitext.parse_all(TABLE)


def test_a_column_named_hash_is_not_read_as_a_list():
    page = "{|\n! # !! Name\n|-\n| 1 || One\n|}"
    assert wikitext.to_sections(page) == [("", "#: 1; Name: One")]


def test_a_table_with_no_header_keeps_its_cells_in_order():
    page = "Text.\n{|\n| a || b\n|-\n| c || d\n|}"
    assert wikitext.to_sections(page)[0][1] == "Text.\n\na; b\nc; d"


def test_an_html_table_and_a_nested_table_are_rendered_too():
    html = "<table><tr><th>Name</th><th>Age</th></tr><tr><td>Tom</td><td>7</td></tr></table>"
    assert wikitext.to_sections(html) == [("", "Name: Tom; Age: 7")]
    nested = "{|\n! A !! B\n|-\n| x ||\n{|\n! C\n|-\n| y\n|}\n|}"
    assert wikitext.to_sections(nested) == [("", "A: x; B: C: y")]


def test_an_unparsed_table_reads_as_a_parsed_one():
    """`_untable` (markup mwparserfromhell left in the prose) renders through
    the same rows: one table reads the same either way."""
    body = "x\n{|\n|+ Cap\n! A !! B\n|-\n| rowspan=2 | 1 || 2\n|-\n| 3\n|}\ny"
    assert wikitext._untable(body) == "x\nCap\nA: 1; B: 2\nA: 1; B: 3\ny"
    assert wikitext._render_rows("Cap", [[(True, "A", 1, 1), (True, "B", 1, 1)],
                                         [(False, "1", 1, 2), (False, "2", 1, 1)],
                                         [(False, "3", 1, 1)]]) == "Cap\nA: 1; B: 2\nA: 1; B: 3"


def test_a_span_is_bounded():
    assert wikitext._span("100000") == wikitext._MAX_SPAN and wikitext._span("x") == 1


def test_the_versions():
    assert SOURCE.PARSER_VERSION == 7 and SOURCE.TABLES and SOURCE.ARCHIVE_SUPERSEDED
    six = SOURCE.at_parser_version(6)
    assert six.PARSER_VERSION == 6 and not six.TABLES and not six.ARCHIVE_SUPERSEDED
    assert SOURCE.at_parser_version(7) is SOURCE
    assert SOURCE.at_parser_version(5).PARSER_VERSION == 5 and not SOURCE.at_parser_version(5).TABLES
    # 7's lines differ from 6's: none is carried with its origin alone
    assert SOURCE.carried_origin("o", native_id_of("en", 10), 6) is None
    assert SOURCE.carried_origin("o", native_id_of("en", 10), 7) == "o"


@pytest.fixture
def corpus(tmp_path):
    """The archive covers 10, 11 and 12; the run holds 10, 11 (with a table)
    and 20, and no longer 12."""
    wsrc._stream_cache.clear()
    archive._groups.clear()
    archive._layouts.clear()
    root = tmp_path / "wikipedia"
    (root / "data" / "en").mkdir(parents=True)
    pq.write_table(_rows(("10", 0, "Moon", "para one"), ("11", 0, "Sun", "old sun"),
                         ("12", 0, "Gone", "deleted since")),
                   root / "data" / "en" / "000.parquet")
    d = root / "enwiki" / "latest"
    d.mkdir(parents=True)
    stream = bz2.compress((_page(10, "Moon", "'''The Moon''' is newer text.")
                           + _page(11, "Sun", "The Sun.\n{|\n! Year !! Event\n|-\n| 2024 || Eclipse\n|}")
                           + _page(20, "Cheese", "'''Cheese''' is made from milk.")).encode())
    (d / f"{DUMP}.xml.bz2").write_bytes(stream)
    (d / f"{DUMP}-index.txt.bz2").write_bytes(bz2.compress(b"0:10:Moon\n0:11:Sun\n0:20:Cheese\n"))
    from tests import wikipedia_props
    wikipedia_props.write(d / f"{DUMP}.xml.bz2", [(10, "wikibase_item", "Q405"),
                                                  (11, "wikibase_item", "Q525")])
    return root


def _refs(plugin, root, state_dir):
    return {int(r.native_id): r for r in plugin.discover(DiscoverState(corpus_root=root, state_dir=state_dir))
            if r.scope == "document" and not r.error}


def test_parser_7_reads_every_page_the_run_holds_from_its_dump(corpus, tmp_path):
    refs = _refs(SOURCE, corpus, tmp_path / "s7")
    assert set(refs) == {native_id_of("en", 10), native_id_of("en", 11), native_id_of("en", 20),
                         native_id_of("en", 12, archive=True)}   # the run no longer holds 12
    sun = plugin_io.canonical_doc(SOURCE, {"native_id": refs[native_id_of("en", 11)].native_id,
                                           "path": refs[native_id_of("en", 11)].locator})
    assert sun.sections == [("", "The Sun.\n\nYear: 2024; Event: Eclipse")]
    assert sun.extra["wikidata"] == "Q525"


def test_parser_6_still_reads_them_from_the_archive(corpus, tmp_path):
    six = SOURCE.at_parser_version(6)
    refs = _refs(six, corpus, tmp_path / "s6")
    assert set(refs) == {native_id_of("en", 10, archive=True), native_id_of("en", 11, archive=True),
                         native_id_of("en", 12, archive=True), native_id_of("en", 20)}
