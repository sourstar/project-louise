"""Wikipedia's parts cut by content for a collection created from 2026-12-09
(02 §2.2, amended 2026-10-24). München, 2026-12-09: the 2026-11 update was
refused on '1000080371867', a page new to the run with an old page id, between
the closed parts 00043 and 00044 of lang=en/pages=80M: the count cut has no
place for it. Cut by content, an insertion re-issues its own part; a held
collection is re-sliced by `hold collection continue --reslice` (A1g)."""
from __future__ import annotations

from app.hold import template
from app.pack import slicing
from app.plugins.wikipedia import source as wikipedia


def test_a_wikipedia_collection_created_now_cuts_its_parts_by_content():
    block = template.default_slicing(wikipedia.WikipediaSource())
    assert slicing.parts_rule_of(block) == (1_000, 4_000, 2_000)
    assert block["keys"] == ["lang", "pages"] and block["order"] == "numeric"


def test_continue_reslice_gets_the_block_a_creation_gets():
    block, member = wikipedia.WikipediaSource().creation_slicing("wikipedia")
    assert member is None and block == template.default_slicing(wikipedia.WikipediaSource())


def test_an_inserted_page_moves_no_boundary_but_its_own():
    """The layout is a pure function of the slice's records: one id added in
    the middle changes the part it lands in and, at worst, the parts up to
    the next natural boundary — never the parts before it, nor most after."""
    rule = slicing.parts_rule_of(template.default_slicing(wikipedia.WikipediaSource()))

    def cut(ids):
        parts, cur = [], []
        for i in ids:
            cur.append(i)
            if slicing.ends_part(f"wikipedia:{i}", len(cur), rule):
                parts.append(tuple(cur))
                cur = []
        return parts + ([tuple(cur)] if cur else [])
    base = [1_000_080_000_000 + 3 * k for k in range(40_000)]
    before = cut(base)
    inserted = sorted(base + [base[20_000] + 1])
    after = cut(inserted)
    changed = [p for p in after if p not in set(before)]
    assert 1 <= len(changed) <= 2, len(changed)
    assert after[:5] == before[:5] and after[-5:] == before[-5:]
