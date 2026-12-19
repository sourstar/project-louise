"""An answer cites only its numbered sources, on every path (operator,
2026-12-12: Normattiva's summary said "[reference][1]"; "This fix must be
architectural"). The model echoes a block's label as a citation; the server
removes it from the whole answer and from the stream — a label split across
deltas included — so no page, client or PDF ever sees it (app/ask/citations.py)."""
from __future__ import annotations

import pytest

from app.surfaces import api
from app.ask import ask_pdf, citations
from app.engines import llm


def test_a_label_before_a_citation_and_alone_is_removed():
    assert citations.clean(
        "La legge n. 104 [reference][1] tutela [reference] i disabili "
        "[Reference Fact] ok [catalog matches].") == \
        "La legge n. 104 [1] tutela i disabili ok."


def test_numbered_citations_and_other_brackets_stay():
    text = "Vedi [1], [2][3] e [nota] e [x]."
    assert citations.clean(text) == text


def _streamed(pieces: list[str]) -> str:
    s = citations.Stream()
    out = "".join(s.feed(p) for p in pieces)
    return out + s.flush()


@pytest.mark.parametrize("pieces", [
    ["La legge [refer", "ence][1] tutela."],
    ["La legge [", "reference", "]", "[1] tutela."],
    ["La legge", " [reference]", "[1] tutela."],
])
def test_a_label_split_across_deltas_is_removed(pieces):
    assert _streamed(pieces) == "La legge [1] tutela."


def test_text_that_cannot_be_a_label_is_never_held():
    s = citations.Stream()
    assert s.feed("Risposta [1") == "Risposta [1"
    assert s.feed("] e [x] fine") == "] e [x] fine"
    assert s.flush() == ""


def test_an_unfinished_label_at_the_end_is_given_back():
    assert _streamed(["fine [re"]) == "fine [re"


# --- every answer path ---------------------------------------------------------

def _result() -> dict:
    hit = {"chunk_id": "normattiva:1:0:1", "book_id": 1, "uid": "normattiva:1",
           "text": "testo", "title": "T", "authors": "A", "lang": "it"}
    return {"hits": [hit], "facts": [], "catalog": [], "timings": {"total": 1.0}}


def _body(**kw) -> api.ChatBody:
    return api.ChatBody(speed=True, messages=[{"role": "user", "content": "legge 104"}], **kw)


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(api.db, "log_event", lambda *a, **k: None)
    monkeypatch.setattr(api.db, "log_query", lambda *a, **k: None)
    monkeypatch.setattr(ask_pdf, "keep", lambda *a, **k: "pdf1")
    monkeypatch.setattr(api, "_con", lambda: object())


def test_the_whole_answer_cites_only_numbers(monkeypatch, quiet):
    monkeypatch.setattr(llm, "chat", lambda messages, temperature=0.3:
                        "La legge n. 104 [reference][1] tutela i disabili.")
    out = api._chat_answer(_body(stream=False), "q", _result(), 0.0)
    assert out["choices"][0]["message"]["content"] == "La legge n. 104 [1] tutela i disabili."


def test_the_streamed_answer_cites_only_numbers(monkeypatch, quiet):
    def stream(messages, temperature=0.3):
        yield from ("La legge n. 104 [refer", "ence][1] tutela", " i disabili [Refer")
        return llm.StreamEnd(finish_reason="stop", done=True, error=None)
    monkeypatch.setattr(llm, "chat_stream", stream)
    parts = list(api.answer_parts(_body(stream=True), "q", _result(), 0.0, con=object()))
    assert "".join(v for k, v in parts if k == "delta") == \
        "La legge n. 104 [1] tutela i disabili [Refer"


# --- the header copied with the fact inside (München, live, 2026-12-12) ---------

LIVE = [
    ("… trainati e servizi di traghettamento marittimo [REFERENCE FACT: LEGGE 23 giugno 2025, n. 104].",
     "… trainati e servizi di traghettamento marittimo (LEGGE 23 giugno 2025, n. 104)."),
    ("… immobili pubblici oggetto di cartolarizzazione [REFERENCE FACT: LEGGE 23 aprile 2004, n. 104].",
     "… immobili pubblici oggetto di cartolarizzazione (LEGGE 23 aprile 2004, n. 104)."),
    ("… identificate nelle fonti strutturate (REFERENCE FACT) e nei testi normativi citati",
     "… identificate nelle fonti strutturate e nei testi normativi citati"),
    ("x [REFERENCE FACT: LEGGE 5 febbraio 1992, n. 104][2] y",
     "x (LEGGE 5 febbraio 1992, n. 104) [2] y"),
    ("La legge n. 104 [reference][1] tutela [reference] i disabili.",
     "La legge n. 104 [1] tutela i disabili."),
]


@pytest.mark.parametrize("text,want", LIVE)
def test_a_tag_keeps_what_it_names_and_drops_its_label(text, want):
    """The act a tag names is information, kept; the label is not."""
    assert citations.clean(text) == want


@pytest.mark.parametrize("text,want", LIVE)
@pytest.mark.parametrize("size", [1, 2, 3, 5, 8, 13])
def test_the_stream_writes_what_the_whole_answer_would(text, want, size):
    assert _streamed([text[i:i + size] for i in range(0, len(text), size)]) == want


def test_the_prompt_forbids_the_words():
    from app.ask import retrieval
    assert "never write the words REFERENCE FACT" in retrieval.ANSWER_SYSTEM
    assert retrieval.FACT_HEAD.rstrip(":").lower() in citations.LABELS
