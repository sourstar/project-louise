"""AN ANSWER CITES ONLY ITS NUMBERED SOURCES — on every path, by the server.

The answer's prompt (app/ask/retrieval.py `build_answer_messages`) gives the
model numbered sources, `[n]`, and blocks that are not sources: the pinned
facts (`retrieval.FACT_HEAD`, headed "[reference]" until 2026-12-12) and the
catalogue matches. A model copies a block's label as if it were a citation:
Normattiva's answers read "[reference][1]" (operator, 2026-12-12) once a
yearless citation pinned many acts — and "This fix must be architectural":
not the page's alone, but every answer the node writes — streamed or whole,
to the Ask page, the API (/v1/chat/completions), the voice, the query log,
the PDF. With the header renamed the model wrote it with the fact inside,
"[REFERENCE FACT: LEGGE 23 giugno 2025, n. 104]", and "(REFERENCE FACT)" in
prose (München, live, 2026-12-12).

`clean` rewrites such a tag in a whole text: a tag that names something
keeps what it names, in parentheses ("[REFERENCE FACT: LEGGE … n. 104]" →
"(LEGGE … n. 104)": the act is information, the label is not); a bare tag
goes, with the space before it ("tutela [reference] i" → "tutela i"), but
right before a citation without it ("104 [reference][1]" → "104 [1]").
`Stream` does the same to a stream of deltas, holding back only what may
still become a tag (from its `[` or `(`, at most `_HOLD` characters), so a
tag split across deltas is never written and nothing else is delayed.

Standard alternative: a constrained decoder (llama.cpp's GBNF grammars,
OpenAI's structured outputs) that cannot emit the label at all — the
model server's feature, for every model and backend the node runs; worth it
if the answer's form is ever constrained further than its citations.
"""
from __future__ import annotations

import re

#: the labels of the prompt's blocks that are NOT numbered sources, lower
#: case, without their brackets: what a model has written as a citation
LABELS = ("reference", "reference fact", "catalog matches", "catalogue matches")
#: what a tag may name after its label's colon, at most (an act's title)
_BODY = 300
_HOLD = max(len(label) for label in LABELS) + _BODY + 8
_ALT = "|".join(re.escape(label).replace(r"\ ", r"\s+") for label in LABELS)
_PAIRS = {"[": "]", "(": ")"}
_TAG = {o: re.compile(
    rf"(?P<sp>[ \t]?){re.escape(o)}\s*(?:{_ALT})\s*(?::\s*(?P<body>[^\[\]()\n]{{0,{_BODY}}}?))?"
    rf"\s*{re.escape(c)}", re.IGNORECASE) for o, c in _PAIRS.items()}
_CITATION = re.compile(r"\s*\[\d")


def _rewrite(text: str, opener: str) -> str:
    def repl(m: re.Match[str]) -> str:
        body = (m.group("body") or "").strip()
        before_citation = bool(_CITATION.match(text, m.end()))
        if body:
            return f"{m.group('sp')}({body})" + (" " if before_citation else "")
        return m.group("sp") if before_citation else ""
    return _TAG[opener].sub(repl, text)


def clean(text: str) -> str:
    """`text` with no block label written as a citation."""
    for opener in _PAIRS:
        text = _rewrite(text, opener)
    return text


def _may_be_tag(tail: str, opener: str) -> bool:
    """Whether `tail`, the text from an `opener` on, may still become a tag
    — or is one already closed with nothing but space after it (the
    citation that decides how it is rewritten may come next)."""
    m = _TAG[opener].match(tail)
    if m:                                  # closed: a citation may still follow
        rest = tail[m.end():].lstrip()
        return not rest or re.fullmatch(r"\[\d*", rest) is not None
    inside = re.sub(r"\s+", " ", tail[1:].lstrip().lower())
    if _PAIRS[opener] in inside or "\n" in tail or len(tail) > _HOLD:
        return False
    if any(label.startswith(inside) for label in LABELS):
        return True
    for label in LABELS:
        if inside.startswith(label):
            rest = inside[len(label):].lstrip()
            if not rest or (rest.startswith(":") and not re.search(r"[\[\]()]", rest[1:])):
                return True
    return False


class Stream:
    """`clean` over a stream of deltas: `feed` each, `flush` at the end."""

    def __init__(self) -> None:
        self._held = ""

    def feed(self, delta: str) -> str:
        text = self._held + delta
        cut = len(text)
        start = max(0, len(text) - _HOLD)
        for i in range(start, len(text)):            # the leftmost that may be one
            if text[i] in _PAIRS and _may_be_tag(text[i:], text[i]):
                cut = i - 1 if i > 0 and text[i - 1] in " \t" else i
                break
        else:
            if text and text[-1] in " \t":            # a tag may follow: its space goes with it
                cut = len(text) - 1
        self._held = text[cut:]
        return clean(text[:cut])

    def flush(self) -> str:
        text, self._held = self._held, ""
        return clean(text)
