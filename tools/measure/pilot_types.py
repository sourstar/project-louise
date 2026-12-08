"""TYPE CONSISTENCY WHEN LINKING (the operator, 2026-12-02, "I agree", on the
method of DELICATE, 2025, arXiv:2511.10404 — entity-type consistency beside
temporal plausibility, for historical Italian — among the prior art,
docs/notes/gutenberg-data-prior-art.md):
an item's candidates are set against the kind the extraction said the item
is (a person, a place, an organization, a work, an event): those of that
kind first, then those whose kind is not known; those of ANOTHER kind are
REMOVED before the pick and counted (the operator, 2026-12-02, verbatim:
"'reorder, never remove' is wrong: remove the not plausible candidates" —
"Francia" against an ISO 3166-2 code, "Europa" against a board game). This
is the candidate list a link is chosen from, not a reader's ranking:
invariant 4's "reorders and never removes" governs the latter.

A candidate's kind is read from our wikidata collection's records: its
"instance of" (P31) and the "subclass of" (P279) chain above it, walked by
the constraint checker (`Checker.reaches`, the same walk the value-type
constraints take, cut at `MAX_CLASSES`) until one of the kind's ROOTS is met.
The roots are Wikidata's own top classes for each kind; an item typed
"concept" or "other" is not ordered.

Every item says what the kind did (`type_fit`): its kind, how many
candidates fit, were not known, and were removed (with their QIDs), the
first candidate before the order where it changed, and, after the link,
whether the chosen one fitted or was not known.

DELICATE's other half, temporal plausibility, is our period order
(tools/measure/periods.py `by_period`): the type order is applied after it,
so the type ranks first and the period within each rank.
"""
from __future__ import annotations

from collections.abc import Callable

#: the extraction's type -> Wikidata's top classes for it
ROOTS: dict[str, frozenset[str]] = {
    # human, person, fictional human, fictional character, deity; and a group
    # of humans — a family or a dynasty named as an agent ("i Visconti")
    "person": frozenset({"Q5", "Q215627", "Q15632617", "Q95074", "Q178885", "Q16334295", "Q8436", "Q13417114"}),
    # geographic location, location, geographical feature, administrative territorial entity,
    # human settlement, geographic region, architectural structure, building
    "place": frozenset({"Q2221906", "Q17334923", "Q618123", "Q56061", "Q486972", "Q82794", "Q811979",
                        "Q41176"}),
    # organization, group of humans (a family, a dynasty), family, noble family
    # (the 33335d85 rerun: "Vistarini", a family, removed as of another kind)
    "organization": frozenset({"Q43229", "Q16334295", "Q8436", "Q13417114"}),
    # work, creative work, written work, publication
    "work": frozenset({"Q386724", "Q17537576", "Q47461344", "Q732577"}),
    # occurrence, event
    "event": frozenset({"Q1190554", "Q1656682"}),
}
_RANK = {True: 0, None: 1, False: 2}


def fit(qid: str | None, typ: str | None, reaches: Callable[..., bool | None], entity=None) -> bool | None:
    """True: the candidate is an instance of one of the type's roots; False:
    the walk ended without one; None: not known (no roots for the type, a
    record not held, the walk cut short — or a record that states no
    "instance of" at all: nothing says its kind, so it is not of another one;
    München, the 9ce2bb44 rerun: "Gastone di Foix" → Q299276, a person whose
    record here names no P31, removed as of another kind)."""
    from tools.measure import wikidata_constraints as wc
    roots = ROOTS.get(str(typ or "").strip().lower())
    if not roots or not qid:
        return None
    if entity is not None:
        rec = entity(qid)
        if rec is None or not wc._values(rec, wc.INSTANCE_OF):
            return None
    try:
        return reaches(qid, roots, wc.REL_INSTANCE)
    except Exception:   # noqa: BLE001 — a walk that cannot be read is not known
        return None


def asks(listed: dict[str, list[dict]], items: dict[str, dict]) -> list[tuple[str, frozenset[str], str]]:
    """The walks `fit` will ask for these items' candidates, as
    (qid, roots, relation): run them ahead together (`Checker.reaches_all`)."""
    from tools.measure import wikidata_constraints as wc
    out = []
    for iid, cands in listed.items():
        roots = ROOTS.get(str(items.get(iid, {}).get("type") or "").strip().lower())
        if roots:
            out += [(c["qid"], roots, wc.REL_INSTANCE) for c in cands if c.get("qid")]
    return list(dict.fromkeys(out))


def by_type(cands: list[dict], typ: str | None,
            reaches: Callable[..., bool | None], entity=None) -> tuple[list[dict], dict | None]:
    """The candidates the type admits — those of its kind first, then those
    whose kind is not known, each rank in the order it came in — and what the
    kind did; None for a type with no roots. Those of another kind are left
    out, named in `removed`."""
    if str(typ or "").strip().lower() not in ROOTS or not cands:
        return cands, None
    fits = [fit(c.get("qid"), typ, reaches, entity) for c in cands]
    order = sorted((i for i in range(len(cands)) if fits[i] is not False), key=lambda i: _RANK[fits[i]])
    out = [cands[i] for i in order]
    said = {"type": str(typ).strip().lower(), "fits": fits.count(True), "unknown": fits.count(None),
            "removed": [c.get("qid") for c, f in zip(cands, fits) if f is False],
            "of": {c["qid"]: fits[i] for i, c in enumerate(cands) if c.get("qid")}}
    if not said["removed"]:
        del said["removed"]
    if out and out[0].get("qid") != cands[0].get("qid"):
        said["moved"] = {"first_before": cands[0].get("qid"), "first_after": out[0].get("qid")}
    return out, said


def chosen(said: dict | None, qid: str | None) -> dict | None:
    """After the link: the chosen candidate's fit, and the per-candidate
    fits dropped (the record keeps the counts)."""
    if said is None:
        return None
    got = {k: v for k, v in said.items() if k != "of"}
    got["chosen"] = "none" if qid is None else {True: "fits", None: "unknown"}.get(said["of"].get(qid), "unknown")
    return got


def summary(books: list[dict]) -> list[str]:
    """The report's section: the items set against their type, the
    candidates removed as of another kind, the first candidate changed, and
    the chosen ones by fit."""
    n = moved = removed = emptied = 0
    by: dict[str, int] = {"fits": 0, "unknown": 0, "none": 0}
    moved_by: dict[str, int] = {"first_after": 0, "first_before": 0, "another": 0, "none": 0}
    for b in books:
        for ch in b.get("chunks") or []:
            for it in ch.get("items") or []:
                t = it.get("type_fit")
                if not t:
                    continue
                n += 1
                by[t.get("chosen", "none")] = by.get(t.get("chosen", "none"), 0) + 1
                removed += len(t.get("removed") or ())
                emptied += bool(t.get("removed")) and not (t.get("fits") or t.get("unknown"))
                if t.get("moved"):
                    moved += 1
                    q = it.get("qid")
                    moved_by["none" if q is None else "first_after" if q == t["moved"]["first_after"]
                             else "first_before" if q == t["moved"]["first_before"] else "another"] += 1
    if not n:
        return []
    return ["", "## Type consistency when linking", "",
            (f"{n:,} items set against their type: {removed:,} candidates removed as of another kind "
             f"({emptied:,} items left with none); the first candidate changed for {moved:,}."), "",
            "| chosen candidate | fits the type | not known | none linked |", "|---|---|---|---|",
            f"| all typed items | {by['fits']} | {by['unknown']} | {by['none']} |", "",
            (f"Where the first candidate changed: the new first chosen {moved_by['first_after']}, the old first "
             f"{moved_by['first_before']}, another {moved_by['another']}, none {moved_by['none']}.")]
