"""THE LOOKUP THAT SKIPS THE MODEL'S CHOICE (the operator, 2026-12-02,
"Latest-starting candidate: can it be made more robust skipping the
model's choice?", then "A"):

  1. ONE LEFT — ON. After the period and the kind removed what cannot be
     the item, one candidate is left, and it is POSITIVELY the item's: the
     passage names it by a proper name (capitalised), the candidate carries
     that WHOLE name (the by-name leg matched every word of it, `name_words`),
     its kind fits the item's type and its span fits the period (each known
     and true, never only "not known"). It is linked by this rule. A lone
     lowercase "duca" left with one person called Duca is not this case.
  2. THE LATEST OF ONE KIND — IN SHADOW. Several are left, all carrying the
     whole name, all dated, all of ONE KIND (each reaches exactly the same
     classes of `KINDS`: a city and a province do not — a settlement against
     a territory — nor a city and a duchy), and the item is judged by the
     alive rule: the latest-starting would be linked. In this run the model
     still chooses and the rule's pick is recorded beside it; whether it
     goes on is the operator's, on the agreement measured.
In this measurement run the model is asked about case 1's items too and its
answer recorded (`lookup.model`), so a disagreement can be read; the rule's
pick is what is linked. Each item says which rule decided and what the
model said.
"""
from __future__ import annotations

from collections.abc import Callable

#: the kinds case 2 compares candidates by: Wikidata's classes for each
KINDS = {"human": "Q5", "country": "Q6256", "state": "Q7275", "settlement": "Q486972",
         "administrative unit": "Q56061", "organization": "Q43229", "work": "Q386724", "event": "Q1190554"}
ONE_LEFT, LATEST = "one left", "the latest of one kind"
#: the rules linked by: case 2 waits for the operator, on its numbers
ON = frozenset({ONE_LEFT})


def whole_name(c: dict, surface: str) -> bool:
    """The candidate was found by the WHOLE name the passage gives it."""
    from app.store import fts
    return c.get("via") == "name" and int(c.get("name_words") or 0) == len(fts.name_key(surface).split())


def kinds_of(qid: str, reaches: Callable[..., bool | None]) -> frozenset[str] | None:
    """The `KINDS` a candidate reaches; None where any one is not known."""
    from tools.measure import wikidata_constraints as wc
    got = set()
    for name, cls in KINDS.items():
        r = reaches(qid, frozenset({cls}), wc.REL_INSTANCE)
        if r is None:
            return None
        if r:
            got.add(name)
    return frozenset(got)


def decide(surface: str, cands: list[dict], period, rule: str, entity, reaches,
           type_of: dict | None) -> dict | None:
    """The lookup's pick among what the removals left, or None: the model's."""
    from tools.measure import periods
    if not cands or not surface or not surface[:1].isupper():
        return None
    if not all(whole_name(c, surface) for c in cands):
        return None
    spans = {c["qid"]: periods.span_of(entity(c["qid"])) for c in cands}
    if len(cands) == 1:
        from tools.measure import pilot_lifetime
        q = cands[0]["qid"]
        kind_ok = type_of is not None and (type_of.get("of") or {}).get(q) is True
        dated_ok = (period is None or (rule == "alive" and periods.fits(spans[q], period) is True)
                    or (rule == "posthumous" and pilot_lifetime.dead_by(spans[q], period) is True))
        if kind_ok and dated_ok:
            return {"rule": ONE_LEFT, "qid": q, "on": ONE_LEFT in ON}
        return None
    if period is None or rule != "alive" or any(spans[c["qid"]][0] is None for c in cands):
        return None
    kinds = [kinds_of(c["qid"], reaches) for c in cands]
    if kinds[0] is None or not kinds[0] or any(k != kinds[0] for k in kinds):
        return None
    starts = sorted((spans[c["qid"]][0], c["qid"]) for c in cands)
    if starts[-1][0] == starts[-2][0]:
        return None                      # two starting the same year: no latest
    return {"rule": LATEST, "qid": starts[-1][1], "on": LATEST in ON, "kinds": sorted(kinds[0])}


def summary(books: list[dict]) -> list[str]:
    """The report's section: each rule's items, linked or in shadow, and how
    often the model chose the same."""
    rows: dict[str, dict[str, int]] = {}
    differ: list[str] = []
    for b in books:
        for ch in b.get("chunks") or []:
            for it in ch.get("items") or []:
                lk = it.get("lookup")
                if not lk:
                    continue
                r = rows.setdefault(lk["rule"], {"items": 0, "same": 0, "other": 0, "none": 0})
                r["items"] += 1
                m = lk.get("model")
                k = "none" if m is None else "same" if m == lk["qid"] else "other"
                r[k] += 1
                if k != "same" and len(differ) < 30:
                    differ.append(f"- {it.get('surface')} ({lk['rule']}): the rule {lk['qid']}, the model {m or 'none'}"
                                  f" — chunk {ch.get('chunk_id')}")
    if not rows:
        return ["", "## The lookup that skips the model", "",
                "No item was decided by either rule this run (one left: 0; the latest of one kind, in shadow: 0)."]
    lines = ["", "## The lookup that skips the model", "",
             "| rule | linked by it | items | the model chose the same | another | none |", "|---|---|---|---|---|---|"]
    lines += [f"| {k} | {'yes' if k in ON else 'no, in shadow'} | {r['items']} | {r['same']} | {r['other']} | {r['none']} |"
              for k, r in sorted(rows.items())]
    if differ:
        lines += ["", "Where they differ (to read):", "", *differ]
    return lines
