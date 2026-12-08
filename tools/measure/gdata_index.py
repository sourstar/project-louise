"""THE RELIABILITY INDEX of gutenberg-data's machine-made facts (the operator,
2026-12-07; docs/notes/gutenberg-data-reliability.md §4, with architecture's
corrections and the operator's decisions).

R is FIDELITY: whether the machine read its source right, never whether the
source is true (a novel's facts are labelled, not scored). It is counted on
the blind sample (tools/measure/gdata_blind.py), per KEY = (method, stratum):

  - the METHOD is the digest of the whole method block (`method_block`): the
    model with its quantisation, every prompt, the decoding, max_tokens and
    the code that corrects the model's answers. A new method has no index
    until its own campaign is scored; RULE 1: a method whose outputs on the
    campaign sample are byte-identical carries the measurement (not decided
    here, by whoever carries it);
  - the STRATUM is read from the book's own record (CLAUDE.md, the
    fundamental rule): its language and the time frame of its language, the
    century of its WORK's year as the historical reader places it
    (app/reading.py `year_of`: the first publication PG's summary states,
    else the authors' lifetime with the summary's century — the operator,
    "Author's birth/death places the book in time pretty precisely"); a
    book the record does not place is "unplaced", never guessed.

WHAT IS WRITTEN is 09 §9.3's `reliability` entry (Codex 14; architecture,
#1277; docs/notes/reliability-index.md), one per (method, stratum):
`{method, stratum, units: [[good, wrong, unsure] per sampled book, in the
sample's order], sample: {id, seed}, rubric: {sha256, text}, scored,
carried_from}`. R = Σ good / Σ all ("correct over total", unsure in the
total), good / (good + wrong) beside it, and the 95 % interval are
COMPUTED (`computed`), never written: a percentile bootstrap over the BOOKS,
10,000 resamples — one book's facts are not independent, so an interval over
facts (Wilson) is too narrow. Its draws are 09 §9.3's, byte for byte
(`interval_seed`, `_draws`); the reader architecture builds is the one that
counts, and this one is to call it once it exists.

Until gutenberg-data's annotations collection is written at Codex 14, `index`
writes the entries beside the blind test's score (OUT/index.json); nothing
else holds them. The time frame is the stratum field `derive:work-century@1`
(architecture, #1279: a named platform derivation, versioned like a chunker).
"""
from __future__ import annotations

import hashlib
import hmac
import json
from fractions import Fraction
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: the resamples of the bootstrap and the bounds' 0-based indexes (09 §9.3 `reliability`)
BOOTSTRAP = 10_000
BOUNDS = (250, 9749)
UNPLACED = "unplaced"
#: the time frame, a named platform derivation over the record's own fields
#: (09 §9.3, #1279: `derive:<name>@<version>`, versioned like a chunker): the
#: century of the work's year as app/reading.py `year_of` places it
WORK_CENTURY = "derive:work-century@1"
#: the stratum's fields: the record's language and its language's time frame
STRATUM_FIELDS = ("lang", WORK_CENTURY)


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def time_frame(record: dict) -> str:
    """The century of the book's WORK, as the historical reader places it
    from the record alone ("19th century"); "unplaced" where it does not."""
    from app import reading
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


def method_digest(block: dict[str, Any]) -> str:
    """The method's identity: H over the canonical JSON of its WHOLE block (09 §9.1)."""
    from app.hold.codex import canonical_json, digest
    return digest(canonical_json(block))


def interval_seed(method: str, st: dict[str, str], us: list[list[int]]) -> bytes:
    """The bootstrap's seed, 09 §9.3: the raw 32 bytes of H(method ‖ C(stratum)
    ‖ C(units)), C the canonical JSON text — §9.1's ONE concatenation: SHA-256
    over the canonical JSON of the array of those strings, never their bytes
    joined end to end (architecture's review of 73185b32). No collection_id:
    counts carried into a re-created collection keep their interval."""
    from app.hold.codex import canonical_json
    return hashlib.sha256(canonical_json([method, canonical_json(st).decode("utf-8"),
                                          canonical_json(us).decode("utf-8")])).digest()


def units(rows: Iterable[tuple[str, str]]) -> list[list[int]]:
    """[good, wrong, unsure] per book, in the order the books first appear in
    the sample, of (book uid, verdict) pairs; any other verdict is not counted."""
    per: dict[str, list[int]] = {}
    for uid, verdict in rows:
        if verdict in ("right", "wrong", "unsure"):
            per.setdefault(uid, [0, 0, 0])[("right", "wrong", "unsure").index(verdict)] += 1
    return list(per.values())


def _draws(seed: bytes, r: int, m: int) -> list[int]:
    """Resample r's m draws: the 8-byte big-endian words of the HMAC-SHA256
    counter-mode stream HMAC(seed, u32be(r) ‖ u32be(b)), b = 0, 1, … (NIST SP
    800-108), each mod m."""
    out: list[int] = []
    b = 0
    while len(out) < m:
        block = hmac.new(seed, r.to_bytes(4, "big") + b.to_bytes(4, "big"), hashlib.sha256).digest()
        out += [int.from_bytes(block[k:k + 8], "big") % m for k in range(0, 32, 8)]
        b += 1
    return out[:m]


def bootstrap(us: list[list[int]], seed: bytes, resamples: int = BOOTSTRAP) -> tuple[Fraction, Fraction] | None:
    """The 95 % percentile interval of Σ good / Σ all over the units with at
    least one claim, resampled with replacement, as exact fractions (the
    values at 0-based indexes 250 and 9749); None with fewer than two units."""
    us = [u for u in us if sum(u)]
    m = len(us)
    if m < 2:
        return None
    vals = []
    for r in range(resamples):
        pick = [us[j] for j in _draws(seed, r, m)]
        vals.append(Fraction(sum(u[0] for u in pick), sum(sum(u) for u in pick)))
    vals.sort()
    lo, hi = BOUNDS if resamples == BOOTSTRAP else (int(0.025 * resamples), int(0.975 * resamples) - 1)
    return vals[lo], vals[hi]


def computed(entry: dict) -> dict:
    """What a reader shows from an entry: R (correct over total), good /
    (good + wrong), R's interval over the books, and the counts they rest on."""
    us = entry["units"]
    good, wrong, unsure = (sum(u[i] for u in us) for i in range(3))
    total, judged = good + wrong + unsure, good + wrong
    ci = bootstrap(us, interval_seed(entry["method"] or "", entry["stratum"], us))
    return {"R": (good / total if total else None), "good_of_judged": (good / judged if judged else None),
            "ci95": ([float(x) for x in ci] if ci else None), "books": len([u for u in us if sum(u)]),
            "good": good, "wrong": wrong, "unsure": unsure}


def entries(keyed: dict[str, dict], verdicts: list[dict], method: str | None, run: str, *,
            sample: dict, rubric: str, scored: str) -> list[dict]:
    """The run's §9.3 `reliability` entries, one per stratum, sorted by the
    canonical stratum. `keyed`: the blind test's key rows (run, uid, stratum);
    `verdicts`: the deciding judge's, in the sample's order."""
    from app.hold.codex import canonical_json
    by: dict[bytes, tuple[dict, list[tuple[str, str]]]] = {}
    for v in verdicts:
        k = keyed.get(v["id"])
        if k is None or k["run"] != run:
            continue
        st = k.get("stratum") or {f: UNPLACED for f in STRATUM_FIELDS}
        by.setdefault(canonical_json(st), (st, []))[1].append((k["uid"], v["verdict"]))
    rub = {"sha256": hashlib.sha256(rubric.encode("utf-8")).hexdigest(), "text": rubric}
    return [{"method": method, "stratum": st, "units": units(rows), "sample": dict(sample), "rubric": rub,
             "scored": scored, "carried_from": None}
            for _key, (st, rows) in sorted(by.items())]


def index(keyed: dict[str, dict], verdicts: list[dict], methods: dict[str, dict | None], *, sample: dict,
          rubric: str, scored: str) -> dict:
    """Per run: its method block and digest, its entries, and each entry's
    computed figures (`shown`). A run whose books state no method has entries
    with `method` null: counts with no key, not an index."""
    out: dict[str, Any] = {}
    for run in sorted({r["run"] for r in keyed.values()}):
        block = methods.get(run)
        md = method_digest(block) if block else None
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
            lines.append(f"\n{run}: its books state no method, so its counts have NO KEY and are not an index.\n")
    return lines


def write(out: Path, idx: dict) -> None:
    (out / "index.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "index.md").write_text("\n".join(report(idx)), encoding="utf-8")


def sources_digest(paths: Iterable[Path], root: Path) -> str:
    """The digest of the code that corrects the model's answers: its files'
    paths under `root` (the same on every checkout) and bytes, in path order."""
    h = hashlib.sha256()
    for p in sorted(Path(x).resolve() for x in paths):
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()
