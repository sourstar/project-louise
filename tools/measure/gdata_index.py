"""THE RELIABILITY INDEX of gutenberg-data's machine-made facts (the operator,
2026-12-07; docs/notes/reliability-index.md, docs/notes/gutenberg-data-reliability.md §4).

R is FIDELITY: whether the machine read its source right, never whether the
source is true (a novel's facts are labelled, not scored). It is counted on
the blind sample (tools/measure/gdata_blind.py), per KEY = (author, stratum):

  - the AUTHOR is the claims' method's author (app/hold/reliability.py
    `claim_author`; architecture, 2026-12-12): the model by its weights'
    digest and label, and EVERY prompt it answers as one digest
    (`prompts_digest`). The pilot's `version` (the code around the model) and
    its temperature stay in the claim, outside the key: a code change keeps
    the index, a prompt or weights change is a new author with none until its
    own campaign. A run whose model's weights could not be named has counts
    and NO key;
  - the STRATUM is read from the book's own record (CLAUDE.md, the
    fundamental rule): its language and `derive:work-century@1`, the century
    of its WORK's year as the historical reader places it (app/ask/reading.py
    `year_of`: the first publication PG's summary states, else the authors'
    lifetime with the summary's century); "unplaced" where the record does
    not place it, never guessed. A named platform derivation, versioned like
    a chunker (architecture, #1279).

WHAT IS WRITTEN is 09 §9.3's `reliability` entry, made and validated by the
shared code (`reliability.entry`): units [good, wrong, unsure] per sampled
book in the sample's order, the sample, the rubric, the date. R, good /
(good + wrong) and the interval over the books are COMPUTED by the shared
reader (`reliability.r`, `decided`, `interval`), never written, so this tool
and every page give the same figures.

Until gutenberg-data's annotations collection is written at Codex 14, `index`
writes the entries beside the blind test's score (OUT/index.json); nothing
else holds them.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

UNPLACED = "unplaced"
#: the time frame, a named platform derivation over the record's own fields
#: (09 §9.3, #1279: `derive:<name>@<version>`, versioned like a chunker): the
#: century of the work's year as app/ask/reading.py `year_of` places it
WORK_CENTURY = "derive:work-century@1"
#: the stratum's fields: the record's language and its language's time frame
STRATUM_FIELDS = ("lang", WORK_CENTURY)


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def time_frame(record: dict) -> str:
    """The century of the book's WORK, as the historical reader places it
    from the record alone ("19th century"); "unplaced" where it does not."""
    from app.ask import reading
    from app.ask import works
    year = reading.year_of(reading.year_fields("gutenberg"), works.edition_facts(record))
    if year is None:
        return UNPLACED
    y = int(year)
    return f"{_ordinal(y // 100 + 1)} century" if y > 0 else UNPLACED


def stratum(record: dict) -> dict[str, str]:
    """The stratum a book's facts are counted in: its language and the time
    frame of its language, both from the record alone."""
    return {"lang": str(record.get("lang") or "und"), WORK_CENTURY: time_frame(record)}


def said(st: dict[str, str] | None) -> str:
    return " ".join(str((st or {}).get(f, UNPLACED)) for f in STRATUM_FIELDS)


def author_key(method: dict[str, Any] | None) -> str | None:
    """The index key of a claim method: H of its author (`claim_author`);
    None where the run names no method, or its kind has no index."""
    from app.hold import reliability
    author = reliability.claim_author(method) if method else None
    return reliability.method_digest(author) if author else None


def units(rows: Iterable[tuple[str, str]]) -> list[list[int]]:
    """[good, wrong, unsure] per book, in the order the books first appear in
    the sample, of (book uid, verdict) pairs; any other verdict is not counted."""
    per: dict[str, list[int]] = {}
    for uid, verdict in rows:
        if verdict in ("right", "wrong", "unsure"):
            per.setdefault(uid, [0, 0, 0])[("right", "wrong", "unsure").index(verdict)] += 1
    return list(per.values())


def computed(entry: dict) -> dict:
    """What a reader shows from an entry, by the shared reader: R (correct
    over total), good / (good + wrong), R's interval over the books, and the
    counts they rest on."""
    from app.hold import reliability
    us = entry["units"]
    good, wrong, unsure = (sum(u[i] for u in us) for i in range(3))
    rv, dv = reliability.r(entry), reliability.decided(entry)
    iv = reliability.interval(entry) if entry["method"] else None
    return {"R": (float(rv) if rv is not None else None), "good_of_judged": (float(dv) if dv is not None else None),
            "ci95": ([float(x) for x in iv] if iv else None), "books": len([u for u in us if sum(u)]),
            "good": good, "wrong": wrong, "unsure": unsure}


def entries(keyed: dict[str, dict], verdicts: list[dict], key: str | None, run: str, *,
            sample: dict, rubric: str, scored: str) -> list[dict]:
    """The run's §9.3 `reliability` entries, one per stratum, sorted as §9.3
    sorts them. `keyed`: the blind test's key rows (run, uid, stratum);
    `verdicts`: the deciding judge's, in the sample's order. With a key, each
    is made and validated by `reliability.entry`; without one (`method`
    None), the same counts, not an entry."""
    from app.hold import reliability
    from app.hold.codex import canonical_json
    by: dict[bytes, tuple[dict, list[tuple[str, str]]]] = {}
    for v in verdicts:
        k = keyed.get(v["id"])
        if k is None or k["run"] != run:
            continue
        st = k.get("stratum") or {f: UNPLACED for f in STRATUM_FIELDS}
        by.setdefault(canonical_json(st), (st, []))[1].append((k["uid"], v["verdict"]))
    out = []
    for _c, (st, rows) in sorted(by.items()):
        us = units(rows)
        if not us:
            continue
        if key is not None:
            out.append(reliability.entry(key, us, sample_id=sample["id"], seed=sample.get("seed"),
                                         rubric=rubric.encode("utf-8"), scored=scored, stratum=st))
        else:
            out.append({"method": None, "stratum": st, "units": us, "sample": dict(sample),
                        "rubric": {"sha256": hashlib.sha256(rubric.encode("utf-8")).hexdigest(), "text": rubric},
                        "scored": scored, "carried_from": None})
    return out


def index(keyed: dict[str, dict], verdicts: list[dict], methods: dict[str, dict | None], *, sample: dict,
          rubric: str, scored: str) -> dict:
    """Per run: its claim method and author key, its entries, and each
    entry's computed figures (`shown`). A run whose books name no author has
    entries with `method` null: counts with no key, not an index."""
    out: dict[str, Any] = {}
    for run in sorted({r["run"] for r in keyed.values()}):
        block = methods.get(run)
        md = author_key(block)
        es = entries(keyed, verdicts, md, run, sample=sample, rubric=rubric, scored=scored)
        out[run] = {"method": block, "method_digest": md, "entries": es,
                    "shown": [{"stratum": e["stratum"], **computed(e)} for e in es]}
    return out


def report(idx: dict) -> list[str]:
    def pct(x):
        return "—" if x is None else f"{100 * x:.1f} %"
    lines = ["# The reliability index (correct over total; the interval over books, 10,000 resamples)", "",
             "| run | stratum | good | wrong | unsure | books | R | 95 % | good/(good+wrong) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for run, r in idx.items():
        for v in r["shown"]:
            ci = "—" if not v["ci95"] else f"{pct(v['ci95'][0])}–{pct(v['ci95'][1])}"
            lines.append(f"| {run} | {said(v['stratum'])} | {v['good']} | {v['wrong']} | {v['unsure']} | "
                         f"{v['books']} | {pct(v['R'])} | {ci} | {pct(v['good_of_judged'])} |")
        if not r.get("method_digest"):
            lines.append(f"\n{run}: its books name no author, so its counts have NO KEY and are not an index.\n")
    return lines


def write(out: Path, idx: dict) -> None:
    (out / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "index.md").write_text("\n".join(report(idx)), encoding="utf-8")
