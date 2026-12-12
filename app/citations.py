"""AN ANSWER CITES ONLY ITS NUMBERED SOURCES — on every path, by the server.

The answer's prompt (app/retrieval.py `build_answer_messages`) gives the
model numbered sources, `[n]`, and blocks that are not sources: the pinned
facts (`retrieval.FACT_HEAD`, headed "[reference]" until 2026-12-12) and the
catalogue matches. A model copies a block's label as if it were a citation:
Normattiva's answers read "[reference][1]" (operator, 2026-12-12) once a
yearless citation pinned many acts — and "This fix must be architectural":
not the page's alone, but every answer the node writes — streamed or whole,
to the Ask page, the API (/v1/chat/completions), the voice, the query log,
the PDF.

`clean` takes such a label out of a whole text; `Stream` does the same to
a stream of deltas, holding back only what may still become a label (a `[`
and the letters after it, at most `_LONGEST` characters), so a label split
across two deltas is never written and nothing else is delayed. A label
right before a citation goes without the space before it ("104 [reference][1]"
→ "104 [1]"); alone, with it ("tutela [reference] i" → "tutela i").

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
_LONGEST = max(len(label) for label in LABELS) + 2          # with its brackets
_ALT = "|".join(re.escape(label).replace(r"\ ", r"\s") for label in LABELS)
_BEFORE_CITATION = re.compile(rf"\[(?:{_ALT}):?\](?=\s*\[\d)", re.IGNORECASE)
_ALONE = re.compile(rf"[ \t]?\[(?:{_ALT}):?\]", re.IGNORECASE)


def clean(text: str) -> str:
    """`text` without a block label written as a citation."""
    return _ALONE.sub("", _BEFORE_CITATION.sub("", text))


def _maybe_label(tail: str) -> bool:
    """Whether `tail` — the text after a `[` — may still become a label, or
    is one already closed with nothing but space after it (the citation
    that decides how it is taken out may come next)."""
    low = tail.lower()
    if "]" in low:
        inside, after = low.split("]", 1)
        return re.sub(r"\s+", " ", inside.rstrip(":")) in LABELS and not after.strip()
    low = re.sub(r"\s+", " ", low)
    return len(low) < _LONGEST and any(label.startswith(low) for label in LABELS)


class Stream:
    """`clean` over a stream of deltas: `feed` each, `flush` at the end."""

    def __init__(self) -> None:
        self._held = ""

    def feed(self, delta: str) -> str:
        text = self._held + delta
        cut = len(text)
        i = text.rfind("[")
        if i >= 0 and _maybe_label(text[i + 1:]):
            cut = i - 1 if i > 0 and text[i - 1] in " \t" else i
        self._held = text[cut:]
        return clean(text[:cut])

    def flush(self) -> str:
        text, self._held = self._held, ""
        return clean(text)
