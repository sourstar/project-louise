"""WHICH SIDE OF A LIFE A DATE FALLS ON (the operator, 2026-12-02, verbatim:
"Visiting the grave of someone works instead only if the person is already
passed away").

What the passage says about an entity decides where the date must fall
against its span (birth–death, inception–dissolution: periods.span_of):
  - ALIVE, the default — acting, signing, commanding, holding an office,
    marrying, being born, dying: the date within the span (an overlap, for a
    period of years);
  - POSTHUMOUS — a grave, a tomb, a burial, a funeral, remains, relics,
    memory, heirs, a will executed, a canonization: the date AFTER the death.
    A candidate still alive then does not fit; one dead long before does.
Dying itself is ALIVE (P20 place of death, P570, P1196 manner of death, P509):
the date is the death's, within the span — the posthumous rule would admit a
"Francesco Sforza" dead sixty years before the death the passage dates.

Which statements are posthumous, and at which end: Wikidata's own
properties where one exists (`PROPERTIES`: their subject is the dead), and
for the model's free phrases a short word list per language — a NOUN ("the
grave of", "tomba di") makes the OBJECT the dead, a VERB ("was buried in",
"sepolto") the SUBJECT.

Used twice: the candidates of an item every statement names as its dead
are set against the posthumous rule (periods.by_period, `rule`), and every
statement is checked at both ends against the date it is judged by — its
own, else the narrative clock's (`flag`): an end not alive then, or, for the
posthumous end, not yet dead, is FLAGGED with why.
A span not known decides nothing.
"""
from __future__ import annotations

import re

#: Wikidata's posthumous properties: their SUBJECT is the dead — place of
#: burial, date of burial or cremation, burial plot reference, image of
#: grave, canonization status
PROPERTIES = frozenset({"P119", "P4602", "P965", "P1442", "P411"})
#: a word whose OBJECT is the dead ("the grave of X", "la tomba di X")
NOUNS = {
    "en": ("grave", "tomb", "burial", "funeral", "remains", "relics", "memory", "heirs", "heir", "testament",
           "last will", "canonization", "canonisation", "beatification", "mausoleum", "corpse", "sepulchre",
           "sepulcher"),
    "it": ("sepolcro", "tomba", "sepoltura", "esequie", "funerale", "funerali", "eredi", "erede", "memoria",
           "reliquie", "spoglie", "salma", "resti", "testamento", "canonizzazione", "beatificazione", "mausoleo",
           "cadavere")}
#: a word whose SUBJECT is the dead ("X was buried in", "X fu sepolto")
VERBS = {
    "en": ("buried", "entombed", "interred", "canonized", "canonised", "beatified", "posthumously"),
    "it": ("sepolto", "sepolta", "sepolti", "seppellito", "seppellita", "tumulato", "tumulata", "canonizzato",
           "canonizzata", "beatificato", "beatificata", "postumo", "postuma")}


def _has(phrase: str, words) -> bool:
    return any(re.search(r"(?<!\w)" + r"\s+".join(map(re.escape, w.split())) + r"(?!\w)", phrase, re.I)
               for w in words)


def dead_end(st: dict) -> str | None:
    """"subject" or "object": the end a statement says is dead; None for an alive one."""
    pid = str(st.get("property_resolved") or st.get("property") or "")
    if pid in PROPERTIES:
        return "subject"
    phrase = " ".join(str(st.get(k) or "") for k in ("relation", "property_label", "relation_given"))
    if _has(phrase, [w for ws in NOUNS.values() for w in ws]):
        return "object"
    if _has(phrase, [w for ws in VERBS.values() for w in ws]):
        return "subject"
    return None


def rule_of(iid: str, statements: list[dict]) -> str:
    """An item's rule among the statements naming it: "posthumous" where
    every one names it as its dead, "alive" where none does, "mixed" else."""
    sides = []
    for st in statements:
        if not isinstance(st, dict):
            continue
        for end in ("subject", "object"):
            if str(st.get(end)) == iid:
                sides.append(dead_end(st) == end)
    if sides and all(sides):
        return "posthumous"
    return "mixed" if any(sides) else "alive"


def dead_by(span: tuple[int | None, int | None], period) -> bool | None:
    """The posthumous rule: True, dead by the period's end; False, born after
    it or alive past it; None, not known."""
    lo, hi = span
    if hi is not None:
        return hi <= period.hi
    if lo is not None and lo > period.hi:
        return False
    return None


def flag(st: dict, items: dict[str, dict], entity, when=None) -> list[str]:
    """A statement checked at both linked ends against the date it is judged
    by — its own (P585, P580, P582), else `when` (the narrative clock at its
    evidence): each end not alive then — or, its dead end, not yet dead — said."""
    from tools.measure import periods
    years = [y for v in (st.get("qualifiers") or {}).values() for y in periods.years_in(str(v))]
    when = periods.Period(min(years), max(years), "the statement") if years else when
    if when is None:
        return []
    dead = dead_end(st)
    out = []
    for end in ("subject", "object"):
        it = items.get(st.get(end)) or {}
        if not it.get("qid"):
            continue
        span = periods.span_of(entity(it["qid"]))
        if span == (None, None):
            continue
        said = "–".join("" if y is None else str(y) for y in span)
        if dead == end:
            if dead_by(span, when) is False:
                out.append(f"{end} {it['qid']} ({said}) not yet dead in {when.said()}")
        elif periods.fits(span, when) is False:
            out.append(f"{end} {it['qid']} ({said}) not alive in {when.said()}")
    return out
