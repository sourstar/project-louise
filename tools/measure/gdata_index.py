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

What is STORED are the counts per stratum (good, wrong, unsure, units = the
books sampled, the sample's id, the date); R = good / (good + wrong +
unsure) — "correct over total", unsure in the total — good / (good + wrong)
beside it, and the 95 % interval are COMPUTED (`computed`), never stored.
The interval is a percentile bootstrap over the BOOKS (Efron 1979): one
book's facts are not independent, so an interval over facts (Wilson) is too
narrow; n is the number of books.

Where the counts go (the operator: "Embed the default reliability index in
the codex; anyway any peer can declare a different score after a review"):
the derived work's Codex, under its method's `reliability` — architecture's
09 §9.5 change, not yet made. Until it is, `index` writes them beside the
blind test's score (OUT/index.json), and nothing else holds them.
"""
from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: the resamples of the bootstrap, and its seed: the same counts, the same interval
BOOTSTRAP = 2000
BOOTSTRAP_SEED = "gdata-index-1"
UNPLACED = "unplaced"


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


def stratum(record: dict) -> str:
    """The stratum a book's facts are counted in: "<lang> <time frame>"."""
    return f"{record.get('lang') or 'und'} {time_frame(record)}"


def method_digest(block: dict[str, Any]) -> str:
    """The method's identity: the digest of its WHOLE block (09's canonical JSON)."""
    from app.hold.codex import canonical_json, digest
    return digest(canonical_json(block))


def counts(verdicts: Iterable[tuple[str, str, str]], *, sample: str, date: str) -> dict[str, dict]:
    """The counts per stratum of (stratum, book uid, verdict) triples:
    good, wrong, unsure, the books sampled (`units`), and the per-book counts
    the bootstrap resamples (`books`, uid -> [good, wrong, unsure])."""
    out: dict[str, dict] = {}
    for st, uid, verdict in verdicts:
        if verdict not in ("right", "wrong", "unsure"):
            continue
        c = out.setdefault(st, {"good": 0, "wrong": 0, "unsure": 0, "units": 0, "sample": sample, "date": date,
                                "books": {}})
        c[{"right": "good"}.get(verdict, verdict)] += 1
        b = c["books"].setdefault(uid, [0, 0, 0])
        b[("right", "wrong", "unsure").index(verdict)] += 1
        c["units"] = len(c["books"])
    return out


def bootstrap(books: list[list[int]], resamples: int = BOOTSTRAP, seed: str = BOOTSTRAP_SEED,
              alpha: float = 0.05) -> tuple[float, float] | None:
    """The 95 % percentile interval of good / total, the BOOKS resampled
    with replacement; None with fewer than two books."""
    if len(books) < 2:
        return None
    rnd = random.Random(seed)
    vals = []
    for _ in range(resamples):
        pick = [books[rnd.randrange(len(books))] for _ in books]
        total = sum(sum(b) for b in pick)
        vals.append(sum(b[0] for b in pick) / total if total else 0.0)
    vals.sort()
    return vals[int(alpha / 2 * resamples)], vals[min(resamples - 1, int((1 - alpha / 2) * resamples))]


def computed(c: dict) -> dict:
    """What is shown, from the stored counts: R (correct over total),
    good / (good + wrong), and R's interval over the books."""
    total = c["good"] + c["wrong"] + c["unsure"]
    judged = c["good"] + c["wrong"]
    ci = bootstrap(list(c.get("books", {}).values()))
    return {"R": (c["good"] / total if total else None),
            "good_of_judged": (c["good"] / judged if judged else None),
            "ci95": (list(ci) if ci else None), "n_books": c["units"], "facts": total}


def stored(c: dict) -> dict:
    """The counts as the Codex will hold them: nothing computed, no per-book detail."""
    return {k: c[k] for k in ("good", "wrong", "unsure", "units", "sample", "date")}


def index(keyed: dict[str, dict], verdicts: list[dict], methods: dict[str, dict], *, sample: str,
          date: str) -> dict:
    """Per run: its method (block and digest) and its strata's counts, each
    with what is computed from them, and the run's whole as "all".
    `keyed`: the blind test's key rows (run, uid, stratum); `verdicts`: the
    deciding judge's; `methods`: run -> its method block."""
    out: dict[str, Any] = {}
    for run in sorted({r["run"] for r in keyed.values()}):
        vs = [(keyed[v["id"]].get("stratum") or UNPLACED, keyed[v["id"]]["uid"], v["verdict"])
              for v in verdicts if v["id"] in keyed and keyed[v["id"]]["run"] == run]
        per = counts(vs, sample=sample, date=date)
        whole = counts([("all", uid, verdict) for _, uid, verdict in vs], sample=sample, date=date).get("all")
        block = methods.get(run)
        out[run] = {"method": block, "method_digest": (method_digest(block) if block else None),
                    "strata": {s: {"counts": stored(c), **computed(c)} for s, c in sorted(per.items())},
                    **({"all": {"counts": stored(whole), **computed(whole)}} if whole else {})}
    return out


def report(idx: dict) -> list[str]:
    def pct(x):
        return "—" if x is None else f"{100 * x:.1f} %"
    lines = ["# The reliability index (correct over total; the interval over books)", "",
             "| run | stratum | good | wrong | unsure | books | R | 95 % | good/(good+wrong) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for run, r in idx.items():
        for s, v in [*r["strata"].items(), *([("all", r["all"])] if "all" in r else [])]:
            c = v["counts"]
            ci = "—" if not v["ci95"] else f"{pct(v['ci95'][0])}–{pct(v['ci95'][1])}"
            lines.append(f"| {run} | {s} | {c['good']} | {c['wrong']} | {c['unsure']} | {c['units']} | "
                         f"{pct(v['R'])} | {ci} | {pct(v['good_of_judged'])} |")
        if not r.get("method_digest"):
            lines.append(f"\n{run}: its run states no method block, so its counts have NO KEY and are not an index.")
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
