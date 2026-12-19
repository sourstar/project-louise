"""ELIDED WORDS WRITTEN WITHOUT THEIR APOSTROPHE (the operator, 2026-12-17:
'"Giovanna D'arco" is found "Giovanna darco" is not found').

The indexes split a word at its apostrophe — tantivy's `simple` tokenizer
splits on anything not a letter or a digit — so "d'Arco" is indexed as the
two tokens "d" and "arco". A reader who types "darco", as one does on a phone
or in a hurry, asks for a token no document holds: the catalog leg, which
requires every word, found nothing at all, and the text leg dropped the word.

`recover`: a query word that matches NOTHING by itself is retried as the
phrase of an elided prefix and the rest ("darco" → "d arco", "dellarte" →
"dell arte", "lorsquil" → "lorsqu il"), where that phrase does match. Only a
word that matches nothing is touched, and only by a phrase that the index
holds, so a query that found its documents finds exactly the same ones: this
adds recall, it never reorders what was found (it is no weight, CLAUDE.md
invariant 4).

THE STANDARD NOT ADOPTED: index-time catenation — Lucene's
WordDelimiterGraphFilter with `catenateWords`, indexing "darco" beside "d"
and "arco" — answers both spellings without a probe at query time, but it
changes every analyzer, so every text and catalog index on the node is
rebuilt (gutenberg's alone is 54 GB). Worth it if a measured query shows the
probes' cost, or when the indexes are rebuilt for another reason.
"""
from __future__ import annotations

from typing import Callable, Iterable

#: elided forms, longest first: Italian (dell', nell', all', quest', sant'…),
#: French (l', d', qu', lorsqu', jusqu'…), Catalan (l', d', s'), English
#: contractions are not elisions of a prefix and are left alone
PREFIXES: tuple[str, ...] = tuple(sorted({
    "l", "d", "j", "m", "n", "s", "t", "c", "qu", "un",
    "dell", "dall", "nell", "sull", "all", "coll", "pell", "dev", "quell", "quest", "nessun",
    "bell", "sant", "tutt", "buon", "grand", "senz",
    "lorsqu", "puisqu", "jusqu", "quoiqu", "presqu", "aujourd",
}, key=lambda p: (-len(p), p)))

#: the shortest rest a split keeps (no "d" + "a")
MIN_REST = 2


def splits(word: str) -> list[tuple[str, str]]:
    """Every (elided prefix, rest) a word can be read as, longest prefix first."""
    w = word.lower()
    return [(p, w[len(p):]) for p in PREFIXES
            if w.startswith(p) and len(w) - len(p) >= MIN_REST and w[len(p):].isalpha()]


def recover(words: Iterable[str], matches: Callable[[str], bool]) -> dict[str, list[str]]:
    """For each word that matches nothing (`matches(word)` False) and has
    splits, the phrases "prefix rest" that do match. `matches` takes a query
    string (a word, or a quoted phrase) and says whether the index holds a
    document for it. Words left out of the answer are kept as they are."""
    out: dict[str, list[str]] = {}
    for w in dict.fromkeys(words):
        options = splits(w)
        if not options or matches(w):
            continue
        found = [f'"{p} {rest}"' for p, rest in options if matches(f'"{p} {rest}"')]
        if found:
            out[w] = found
    return out
