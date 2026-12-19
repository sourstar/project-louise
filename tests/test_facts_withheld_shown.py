"""What a link's bound left out is SAID, to the reader and to the model
(05 §5.2 expand, `facts_withheld`). Before 2026-12-13 the search counted
it (`_entity_facts`, tests/test_entity_boost.py) and nothing showed it: the
page's strip of 25 ClinVar variants read as all BRCA2 has, and the model
answered from them as if it were."""
from __future__ import annotations

from app.ask import retrieval
from app.ask import chat

GENE = "hgnc:1101"
LEFT = {"entity_id": GENE, "table": "clinvar_variant", "reached": 21_961, "pinned": 25}
FACT = {"entity_id": GENE, "label": "BRCA2", "kind": "gene", "source_id": "hgnc",
        "fields": {"symbol": "BRCA2"}, "via": None}
SAID = f"{GENE}: 25 of 21961 clinvar_variant rows reached are pinned here; 21936 more are not shown"


def test_one_wording():
    assert retrieval.facts_withheld_said(LEFT) == SAID


def test_the_answer_model_is_told():
    result = {"hits": [], "catalog": [], "facts": [FACT], "facts_withheld": [LEFT]}
    user = retrieval.build_answer_messages("BRCA2 variants", result)[1]["content"]
    assert "REFERENCE FACTS NOT SHOWN" in user and SAID in user
    assert user.index("REFERENCE FACT:") < user.index("REFERENCE FACTS NOT SHOWN")
    bare = retrieval.build_answer_messages("BRCA2", {"hits": [], "catalog": [], "facts": [FACT]})
    assert "NOT SHOWN" not in bare[1]["content"], "nothing left out: nothing said"


def test_the_chat_model_is_told():
    shown = chat.shown_search("BRCA2", {"lists": [], "facts": [FACT], "facts_withheld": [LEFT]},
                              chat.Sources(), translated=False)
    assert "Reference facts not shown: " + SAID in shown
    assert "No results." not in shown, "the facts are a result"
    assert chat.compact("louise_search", {"lists": [], "facts_withheld": [LEFT]})["facts_withheld"] == [LEFT]


def test_the_page_says_it_above_the_cards():
    from app.surfaces import web
    html = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [], "catalog": [], "facts": [FACT], "facts_withheld": [LEFT], "timings": {}})
    assert "facts-withheld" in html
    assert "25 of 21961 clinvar_variant rows reached are pinned here; 21936 more are not shown" in html
    assert html.index("facts-withheld") < html.index("fact-card")
    alone = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [], "catalog": [], "facts": [], "facts_withheld": [LEFT], "timings": {}})
    assert "21936 more are not shown" in alone, "said even where no card was pinned"
    none = web.TEMPLATES.env.get_template("_ask_results.html").render(
        result={"hits": [], "catalog": [], "facts": [FACT], "timings": {}})
    assert "facts-withheld" not in none
