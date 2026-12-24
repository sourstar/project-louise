"""The Library card's stage bars (operator, 2026-12-17): "1. the progress
bars' title shall be written on the same line (fetched, parsed, indexed,
embedded). 2. fetched shall only show "(compressed)" or nothing for normal
data. 3. When the collection has both text and images the done/total
reported is about text on one line and images on the second line. 4. ...
the prefix of each label is "txt" for text and "img" for images ... 5. ...
each progress bar has the same current height but it is internally split in
text (upper half) and images (lower half)."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from app.surfaces import web

STAGES = ("fetched", "parsed", "indexed", "embedded")


def _card(**kw):
    d = defaultdict(lambda: 0)
    d.update(name="met", stage_etas=defaultdict(int), stage_eta_why=defaultdict(int),
             stage_targets=defaultdict(int, rdf=1000, embed=1000), stage_rates=defaultdict(int),
             license=defaultdict(int), rdf_done=900, fts_done=800, embed_done=400)
    d.update(kw)
    return d


def _fetched(**kw):
    f = {"done": 900, "total": 1000, "remote_total": 1000, "docs_done": None, "docs_total": None,
         "containers": False, "complete": False, "has_extras": False, "extra_done": 0,
         "extra_total": 0, "counting": False}
    f.update(kw)
    return f


def _figures(**kw):
    f = {"done": 61, "target": 200, "faulted": 0, "counted_at": 1.0, "side": True,
         "held": 180, "held_at": 1.0, "why": None}
    f.update(kw)
    return f


def _render(c) -> str:
    return web.TEMPLATES.env.get_template("_fragments/collection_card_top.html").render(
        c=c, label=lambda n: n, readonly=True, mode_fetches=True)


def _stages(html: str) -> list[str]:
    """Each stage block's HTML, in order."""
    return html.split('<div class="stage"')[1:]


def test_fetched_reads_compressed_or_nothing_never_data_or_extras():
    plain = _render(_card(fetched=_fetched(has_extras=True, extra_done=1, extra_total=2)))
    assert ">fetched</span>" in plain
    assert "(data)" not in plain and "+extras" not in plain and "compressed" not in plain
    assert "(+ 1/2)" in plain, "the extras are still counted, in the numbers"
    packed = _render(_card(fetched=_fetched(containers=True, has_extras=True)))
    assert ">fetched (compressed)</span>" in packed and "compressed data" not in packed


def test_a_text_only_collection_keeps_one_line_and_one_bar_a_stage():
    html = _render(_card(fetched=_fetched()))
    assert "txt " not in html and "img " not in html and "data-img" not in html
    assert 'class="spine split"' not in html and html.count('class="spine"') == 4
    for name in STAGES:
        assert f">{name}</span>" in html


def test_text_and_images_split_only_the_embedded_bar():
    """The operator, the same day: "Just make the img/txt for the embedded
    progress, leave the rest as it is, just make the numbers consistent"."""
    html = _render(_card(fetched=_fetched(), figures=_figures()))
    blocks = _stages(html)
    assert len(blocks) == 4, "the images are inside the embedded stage, never a stage of their own"
    for name, block in zip(STAGES[:3], blocks[:3]):
        assert f">{name}</span>" in block and "txt " not in block and "img " not in block
        assert 'class="spine"' in block and "split" not in block and block.count('class="lbl"') == 1
    emb = blocks[3]
    txt, img = emb.index(">txt embedded</span>"), emb.index(">img embedded</span>")
    assert txt < img < emb.index('class="spine split"'), "text line, image line, then the bar"
    bar = emb[emb.index('class="spine split"'):]
    halves = re.findall(r'<div class="half"( data-img-bar="(\w+)")?>', bar)
    assert [h[1] for h in halves] == ["", "embedded"], "text in the upper half, images in the lower"
    assert 'data-img-bar="embedded"><span style="width:30.5%' in bar


def _numbers(block: str, label: str) -> str:
    """The numbers beside `label` in a stage block."""
    rest = block[block.index(f">{label}</span>") + len(f">{label}</span>"):]
    return re.sub(r"<[^>]+>", "", rest[:rest.index("</div>")]).strip()


def test_the_image_numbers_read_as_the_text_numbers():
    emb = _stages(_render(_card(fetched=_fetched(), figures=_figures())))[3]
    pattern = r"^[\d.]+ / [\d.]+ · [\d,]+ %$"
    assert re.match(pattern, _numbers(emb, "txt embedded")), _numbers(emb, "txt embedded")
    assert _numbers(emb, "img embedded") == "61 / 200 · 30,5 %"


def test_without_a_figures_side_zero_of_the_images_held_and_why_in_the_tooltip():
    why = "none embedded: its encoder has no image side"
    html = _render(_card(fetched=_fetched(), figures=_figures(side=False, done=0, target=None,
                                                             held=5421, why=why)))
    emb = _stages(html)[3]
    assert "data-figures" in emb and 'data-figures-side="none"' in emb
    assert _numbers(emb, "img embedded") == "0 / 5.421 · 0,0 %"
    assert f'title="{why}; against the distinct images the latest snapshot holds"' in emb
    assert 'data-img-bar="embedded"><span style="width:0%' in emb
    unheld = _stages(_render(_card(figures=_figures(side=False, done=0, target=None, held=None,
                                                    why=why))))[-1]
    assert _numbers(unheld, "img embedded") == "0 / not counted yet"
    assert "the images held are counted by the next snapshot" in unheld


def test_the_title_never_wraps_and_the_split_bar_keeps_the_bar_height():
    css = Path(web.__file__).resolve().parents[1].joinpath("static", "admin.css").read_text(encoding="utf-8")
    assert ".stage .lbl>span:first-child{white-space:nowrap;flex-shrink:0}" in css
    assert ".spine{height:14px;" in css, "one height for every bar, split or not"
    assert ".spine.split{flex-direction:column" in css
    assert ".spine.split>.half{display:flex;flex:1;" in css, "two halves share the bar's height"


def test_sisters_show_one_image_count_before_any_figures_pass():
    """Operator, 2026-12-24: "Sisters share the images in the same way they
    share texts: Gutenberg sisters have a different image count" — gutenberg
    (no image side) read 0 / 1.332.123, gutenberg-nemo (a side, no pass yet)
    0 / not counted yet, over the same 1,536 containers. Before a pass counts
    its target, the side's denominator is the images the snapshot holds."""
    no_side = _stages(_render(_card(fetched=_fetched(), figures=_figures(
        side=False, done=0, target=None, held=1_332_123, why="none embedded: its encoder has no image side"))))[3]
    side = _stages(_render(_card(fetched=_fetched(), figures=_figures(
        side=True, done=0, target=None, held=1_332_123))))[3]
    assert _numbers(no_side, "img embedded") == _numbers(side, "img embedded") == "0 / 1.332.123 · 0,0 %"
    counted = _stages(_render(_card(fetched=_fetched(), figures=_figures(
        side=True, done=10, target=1_332_100, held=1_332_123))))[3]
    assert _numbers(counted, "img embedded") .startswith("10 / 1.332.100 · "), "a counted target still rules"


def test_a_main_picture_only_type_does_not_count_every_held_image_as_its_target():
    """The Met and the Louvre embed their main picture only: before a pass
    counts it, the target is not the snapshot's images held."""
    emb = _stages(_render(_card(fetched=_fetched(), figures=_figures(
        side=True, done=0, target=None, held=36_635, main_only=True))))[3]
    assert _numbers(emb, "img embedded") == "0 / not counted yet"
