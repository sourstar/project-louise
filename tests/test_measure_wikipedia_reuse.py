"""tools/measure/wikipedia_reuse.py: which archive paragraphs the current
revision still says, and what the plan would embed."""
from __future__ import annotations

import bz2

from tools.measure import wikipedia_reuse as wr


def test_a_row_is_kept_where_the_current_prose_still_says_it():
    prose = "Boggs was born in 1909.\n\nHe served as governor  from 1953 to 1960.\n\nNew text since 2024."
    rows = ["Boggs was born in 1909.", "He served as governor from 1953 to 1960.", "He died in 1993, aged 83.",
            "He served as Governor, from 1953 to 1960"]
    got = wr.compare(rows, prose)
    assert (got["kept_strict"], got["kept_loose"]) == (2, 3), \
        "spacing passes strict; case and a comma only loose; a removed sentence neither"
    assert got["rows"] == 4 and got["prose_chars"] == len(prose)
    assert got["embed_chars_strict"] == len(prose) - len(rows[0]) - len(rows[1])
    assert wr.compare([""], "x")["kept_strict"] == 0, "an empty row keeps nothing"


def test_a_page_is_read_from_its_stream_alone():
    xml = (b"<page><title>A</title><ns>0</ns><id>12</id><revision><timestamp>2023-01-02T00:00:00Z</timestamp>"
           b"<text>Hello</text></revision></page><page><title>B</title><ns>0</ns><id>13</id>"
           b"<redirect title=\"A\" /><revision><text>#REDIRECT [[A]]</text></revision></page>")
    assert set(wr.pages_of(xml)) == {"12", "13"}
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        dump = Path(d) / "x.xml.bz2"
        head = bz2.compress(b"<mediawiki>")
        body = bz2.compress(xml)
        dump.write_bytes(head + body)
        page = wr.read_page(dump, len(head), len(head) + len(body), 12)
        assert page.findtext("revision/text") == "Hello"
        assert wr.read_page(dump, len(head), 0, 99) is None, "an end of 0 reads to the end of the file"


def test_the_summary_counts_rows_and_articles_and_leaves_redirects_out():
    rs = [{"found": True, "redirect": False, "rows": 4, "kept_strict": 4, "kept_loose": 4, "prose_chars": 100,
           "embed_chars_strict": 10, "revised": "2023-05-01T00:00:00Z", "tables": 0},
          {"found": True, "redirect": False, "rows": 6, "kept_strict": 0, "kept_loose": 3, "prose_chars": 300,
           "embed_chars_strict": 300, "revised": "2026-10-01T00:00:00Z", "tables": 2},
          {"found": True, "redirect": True}, {"found": False}]
    s = wr.summarise(rs)
    assert (s["found"], s["redirects"], s["not_found"], s["rows"]) == (2, 1, 1, 10)
    assert (s["rows_kept_strict"], s["rows_kept_loose"]) == (0.4, 0.7)
    assert (s["articles_all_kept_strict"], s["articles_none_kept_strict"]) == (0.5, 0.5)
    assert s["embed_share_of_prose_strict"] == 310 / 400
    assert (s["revised_before_archive"], s["with_table"]) == (0.5, 0.5)


def test_exact_is_byte_for_byte_a_paragraph_of_ours():
    prose = "Boggs was born in 1909.\nHe was a lawyer.\n\nHe served as governor  from 1953 to 1960."
    rows = ["Boggs was born in 1909.", "He served as governor  from 1953 to 1960.",
            "He served as governor from 1953 to 1960.", "Boggs was born in 1909.\nHe was a lawyer."]
    got = wr.compare(rows, prose)
    assert got["kept_exact_nl"] == 2, "a line, and the paragraph that is one line; spacing must match"
    assert got["kept_exact_blank"] == 2, "the two-line paragraph whole, and the one-line one"
    assert got["embed_chars_exact_blank"] == len(prose) - len(rows[1]) - len(rows[3])
    s = wr.summarise([{"found": True, "redirect": False, "revised": "", "tables": 0, **got}])
    assert s["rows_kept_exact_nl"] == 0.5 and s["sums"]["kept_chars_exact_nl"] == got["kept_chars_exact_nl"]
