"""WHERE THE IMPLIED KINDS GO (the operator, 2026-12-02, "A+C": C, why the
compound names' kinds are never kept — every run's "implied after" is 0).

A compound's kind ("monastero" for «Cappuccini di porta Vercellina») is an
item the extraction may mark "implied" (COMPOUND). One of four things then
becomes of it, each counted (`FATES`):
  - "placed": its label IS in the passage — `place` finds it, very often in
    the whole's own name («Contrada de' Due Muri» holds "Contrada») — so it
    is an ordinary item, searched and linked, and no longer implied;
  - "kept": unplaced, the object of a statement whose subject is one of
    the passage's items, not implied (the guard, `_keep_implied_as_objects`);
  - "no statement": unplaced, and no statement names it;
  - "only as subject": unplaced, named only as a statement's subject, or as
    the object of another implied item or of an id no item defines —
    knowledge from outside the passage, dropped.
A run before this one counted only the implied items seen and dropped;
`summary` reads the "placed" ones of such a run as seen − dropped − kept.
And a kind the extraction gives as a LITERAL ("instance of": "monastero")
never is an implied item: VALUES AS TEXT links it or makes it an item
(`from_value`), counted apart here.
"""
from __future__ import annotations

FATES = ("placed", "kept", "no statement", "only as subject")


def fate(iid: str, items: dict[str, dict], statements: list) -> str:
    """An unplaced implied item's fate among the extraction's statements."""
    as_object = [st for st in statements if isinstance(st, dict) and str(st.get("object")) == iid]
    if any(str(st.get("subject")) in items and not items[str(st.get("subject"))].get("implied")
           for st in as_object):
        return "kept"
    named = as_object or [st for st in statements if isinstance(st, dict) and str(st.get("subject")) == iid]
    return "only as subject" if named else "no statement"


def summary(books: list[dict]) -> list[str]:
    """The report's section, from a run's books: the implied items by fate,
    and the "instance of" statements of placed items by what their object is."""
    seen = 0
    fates = dict.fromkeys(FATES, 0)
    counted = False
    p31 = {"a placed item": 0, "an implied item": 0, "a literal made an item": 0, "a literal": 0}
    for b in books:
        for ch in b.get("chunks") or []:
            items = {it["id"]: it for it in ch.get("items") or []}
            seen += ch.get("implied_seen") or 0
            if "implied_fates" in ch:
                counted = True
                for f, n in ch["implied_fates"].items():
                    fates[f] = fates.get(f, 0) + n
            else:
                kept = sum(1 for it in items.values() if it.get("implied") and not it.get("event_class"))
                dropped = ch.get("implied_dropped") or 0
                fates["kept"] += kept
                fates["no statement"] += dropped       # an older run: dropped, its why not kept
                fates["placed"] += max(0, (ch.get("implied_seen") or 0) - dropped - kept)
            for st in ch.get("statements") or []:
                subj = items.get(st.get("subject")) or {}
                if st.get("property_resolved") != "P31" or st.get("form") or subj.get("start") is None:
                    continue
                obj = items.get(st.get("object")) if st.get("object") else None
                p31["a literal" if obj is None else "a literal made an item" if obj.get("from_value")
                    else "an implied item" if obj.get("implied") else "a placed item"] += 1
    if not seen and not any(p31.values()):
        return []
    lines = ["", "## The implied kinds", "",
             f"{seen:,} items marked implied by the extraction: "
             + ", ".join(f"{f} {fates[f]}" for f in FATES)
             + ("." if counted else " (a run before the fates were counted: its dropped ones under "
                                    "\"no statement\", their why not kept)."),
             "", "\"Instance of\" on a placed item, its object: "
             + ", ".join(f"{k} {n}" for k, n in p31.items()) + "."]
    return lines
