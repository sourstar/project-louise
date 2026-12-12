"""09 §9.3 `reliability`: a derived work's DEFAULT reliability index, held in
its Codex (version 14, RELIABILITY_VERSION; docs/notes/reliability-index.md).

One entry per (method, stratum):

    {method: "sha256:…", stratum: {<field>: <string>, …},
     units: [[good, wrong, unsure], …], sample: {id, seed},
     rubric: {sha256, text}, scored: "YYYY-MM-DD", carried_from: "sha256:…" | null}

and, in an entry the operator's word ADOPTED from another step-sister
(amended 2026-12-12, operator: "Use the same reliability index of the Met
described"), `adopted: "YYYY-MM-DD"` — the counts of the method
`carried_from` names, taken for this one WITHOUT its outputs shown equal on
the sample (the sample is the other sister's, drawn from her source, not
this one's). ABSENT, never null, in every other entry, so no entry already
written moves. `refit --reliability-of SISTER` writes it (`adopt`).

The entry holds COUNTS, never R or an interval: a reader computes both, here,
as pure functions of the entry, so every reader shows the same numbers
(invariant 4 (5)).

THE INTERVAL is a percentile bootstrap over the units (95 %, 10,000
resamples). Its draws are an HMAC-SHA256 stream in counter mode, the
construction of NIST SP 800-108's KDF in counter mode with its input reduced
to two counters. STANDARD ALTERNATIVE, not taken: numpy's `Generator`
(PCG64) seeded from the same digest — faster, but its stream is numpy's
implementation, not a construction a reader in another language can
reproduce from the text of 09 alone, and the app carries no numpy.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import re
import struct
from fractions import Fraction
from typing import Any, Iterable

from .codex import CodexError, canonical_json, digest

RESAMPLES = 10_000
#: 0-based indexes of the 95 % percentile bounds among RESAMPLES sorted values
LOW, HIGH = 250, 9749

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: a stratum field: a §9.5 key, `extra.<key>`, or `derive:<name>@<version>`
_FIELD = re.compile(r"^(?:[a-z_][a-z0-9_]*|extra\.[A-Za-z0-9_]+|derive:[a-z0-9_-]+@\d+)$")
KEYS = ("method", "stratum", "units", "sample", "rubric", "scored", "carried_from")
#: present only in an ADOPTED entry (09 §9.3, amended 2026-12-12), never null
OPTIONAL = ("adopted",)


def method_digest(method: dict[str, Any]) -> str:
    """`method`: H over the canonical JSON of the WHOLE method object."""
    return digest(canonical_json(method))


def entry(method: dict[str, Any] | str, units: Iterable[Iterable[int]], *, sample_id: str,
          rubric: bytes, scored: str, stratum: dict[str, str] | None = None,
          seed: str | None = None, carried_from: str | None = None) -> dict[str, Any]:
    """One entry, from the method (its object, or its digest) and the counts."""
    try:
        text = rubric.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CodexError("reliability: the rubric is UTF-8 text") from e
    e = {"method": method if isinstance(method, str) else method_digest(method),
         "stratum": dict(stratum or {}),
         "units": [list(u) for u in units],
         "sample": {"id": sample_id, "seed": seed},
         "rubric": {"sha256": hashlib.sha256(rubric).hexdigest(), "text": text},
         "scored": scored, "carried_from": carried_from}
    validate_entry(e, "reliability[0]")
    return e


def sort_key(e: dict[str, Any]) -> tuple[bytes, bytes]:
    """09 §9.3: entries sorted by (`method`, canonical `stratum`) bytes."""
    return e["method"].encode("utf-8"), canonical_json(e["stratum"])


def validate_entry(e: Any, at: str) -> None:
    if not isinstance(e, dict):
        raise CodexError(f"{at} is an object")
    extra = sorted(set(e) - set(KEYS) - set(OPTIONAL))
    missing = [k for k in KEYS if k not in e]
    if extra or missing:
        raise CodexError(f"{at} is {{{', '.join(KEYS)}}}"
                         + (f"; unknown {extra}" if extra else "")
                         + (f"; missing {missing}" if missing else ""))
    if not isinstance(e["method"], str) or not _DIGEST.match(e["method"]):
        raise CodexError(f"{at}.method is H of the method object, sha256:<64 hex>")
    st = e["stratum"]
    if not isinstance(st, dict) or not all(isinstance(k, str) and _FIELD.match(k)
                                           and isinstance(v, str) and v for k, v in st.items()):
        raise CodexError(f"{at}.stratum names source-record fields (a §9.5 key, extra.<key> or "
                         f"derive:<name>@<version>) and the string values that select it; {{}} for all")
    units = e["units"]
    if not isinstance(units, list) or not units:
        raise CodexError(f"{at}.units is one [good, wrong, unsure] per sampled unit, at least one")
    for i, u in enumerate(units):
        if not (isinstance(u, list) and len(u) == 3
                and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in u)):
            raise CodexError(f"{at}.units[{i}] is [good, wrong, unsure], three integers >= 0")
    sa = e["sample"]
    if not (isinstance(sa, dict) and set(sa) == {"id", "seed"}
            and isinstance(sa["id"], str) and sa["id"].strip()
            and (sa["seed"] is None or (isinstance(sa["seed"], str) and _HEX64.match(sa["seed"])))):
        raise CodexError(f"{at}.sample is {{id: the drawn sample's name, seed: 64 hex or null}}")
    ru = e["rubric"]
    if not (isinstance(ru, dict) and set(ru) == {"sha256", "text"}
            and isinstance(ru["text"], str) and ru["text"]):
        raise CodexError(f"{at}.rubric is {{sha256, text}}, the scoring instructions byte-exact")
    if ru["sha256"] != hashlib.sha256(ru["text"].encode("utf-8")).hexdigest():
        raise CodexError(f"{at}.rubric.sha256 is not the sha256 of its text")
    if not isinstance(e["scored"], str) or not _DATE.match(e["scored"]):
        raise CodexError(f"{at}.scored is the date of its scoring, YYYY-MM-DD")
    cf = e["carried_from"]
    if cf is not None and (not isinstance(cf, str) or not _DIGEST.match(cf) or cf == e["method"]):
        raise CodexError(f"{at}.carried_from is another method's digest, sha256:<64 hex>, or null")
    if "adopted" in e:
        if not isinstance(e["adopted"], str) or not _DATE.match(e["adopted"]):
            raise CodexError(f"{at}.adopted is the date the operator's word adopted the counts, "
                             f"YYYY-MM-DD; ABSENT, never null, in an entry not adopted")
        if cf is None:
            raise CodexError(f"{at}.adopted names no method: an adopted entry's carried_from is the "
                             f"method its counts were scored for")


def validate(entries: Any, methods: Iterable[str] | None = None) -> None:
    """The whole list (09 §9.3): at least one entry, each valid; sorted by
    (method, canonical stratum), no two sharing both; within one method,
    every two strata's field sets nested (one contains the other). `methods`:
    the digests of the methods whose claims the collection holds — an entry
    of any other is refused."""
    if not isinstance(entries, list) or not entries:
        raise CodexError("reliability is a list of at least one entry; ABSENT where no campaign "
                         "is scored, never empty")
    for i, e in enumerate(entries):
        validate_entry(e, f"reliability[{i}]")
    keys = [sort_key(e) for e in entries]
    if keys != sorted(keys):
        raise CodexError("reliability is sorted by (method, canonical stratum) bytes")
    if len(set(keys)) != len(keys):
        raise CodexError("two reliability entries share both method and stratum")
    allowed = set(methods) if methods is not None else None
    by_method: dict[str, list[frozenset[str]]] = {}
    for i, e in enumerate(entries):
        if allowed is not None and e["method"] not in allowed:
            raise CodexError(f"reliability[{i}].method {e['method'][:23]}… is not a method whose "
                             f"claims this collection holds")
        by_method.setdefault(e["method"], []).append(frozenset(e["stratum"]))
    for m, sets in by_method.items():
        for a in sets:
            for b in sets:
                if not (a <= b or b <= a):
                    raise CodexError(f"reliability: two strata of {m[:23]}… name fields neither of "
                                     f"which contains the other ({sorted(a)}, {sorted(b)})")


def adopt(of, her, on: str) -> list[dict[str, Any]]:
    """`hold collection refit <her> --reliability-of <of>` (09 §9.3, amended
    2026-12-12; operator: "Use the same reliability index of the Met
    described"): `of`'s default index ADOPTED for `her` method — each entry's
    counts, sample, rubric and date unchanged, `method` hers, `carried_from`
    the other sister's method, `adopted` the day. Not a carry:
    her outputs on the sample are not shown equal (her check reads other
    fields; the sample is drawn from `of`'s source, not hers), and a reader
    says so beside the R. Refused where `of` holds no index, where her method
    IS `of`'s (nothing to adopt: the entries are hers as they are), and where
    an entry has a stratum: a stratum names fields of `of`'s source, not
    hers — a pooled index ({}) alone is adopted."""
    if getattr(her, "step_of", None) is None or getattr(of, "step_of", None) is None:
        raise CodexError("an index is adopted from one step-sister by another")
    entries = list(getattr(of, "reliability", None) or ())
    if not entries:
        raise CodexError(f"{of.descriptive.title or of.collection_id[:23]} holds no reliability index "
                         f"to adopt (her Codex is below version 14)")
    mine = method_digest(her.step_of.get("method") or {})
    out = []
    for e in entries:
        if e["method"] == mine:
            raise CodexError("her method is the other sister's own: its entries are hers as they are "
                             "(--reliability FILE), nothing is adopted")
        if e["stratum"]:
            raise CodexError(f"an entry of stratum {e['stratum']} names fields of the other sister's "
                             f"source: a pooled index ({{}}) alone is adopted")
        # `carried_from`: the other sister's method, whose entry was adopted
        # (a reader finds her by it; where her entry was itself carried, her
        # Codex names the method beyond)
        a = {**copy.deepcopy(e), "method": mine, "carried_from": e["method"], "adopted": on}
        validate_entry(a, "reliability[0]")
        out.append(a)
    return sorted(out, key=sort_key)


def method_diff(a: Any, b: Any, at: str = "") -> list[str]:
    """The paths where two method objects differ, two levels deep ("check.fields",
    "engine"): what an adoption takes the counts across, said in the dry run."""
    if isinstance(a, dict) and isinstance(b, dict) and at.count(".") < 1:
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += method_diff(a.get(k), b.get(k), f"{at}.{k}" if at else k)
        return out
    return [] if a == b else [at or "(the whole method)"]


def load(path) -> list[dict[str, Any]]:
    """`--reliability FILE`: a JSON list of entries (one object is read as a
    list of one), sorted here; their shape is `validate`'s."""
    import json
    from pathlib import Path
    try:
        got = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CodexError(f"--reliability {path} could not be read as JSON: {type(e).__name__}: {e}") from e
    entries = [got] if isinstance(got, dict) else got
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise CodexError(f"--reliability {path} is a list of 09 §9.3 reliability entries")
    return sorted(entries, key=lambda e: sort_key(e) if isinstance(e.get("method"), str)
                  and isinstance(e.get("stratum"), dict) else (b"", b""))


def with_index(old, entries: list[dict[str, Any]]):
    """A step-sister's Codex with her default reliability index: `old` at
    RELIABILITY_VERSION with `entries` (sorted), nothing else changed — a new
    `collection_id`, the same `space_id`, the same records (the index is in
    no record byte). `hold collection refit <name> --reliability FILE` writes
    it (app/hold/refit.py: the identity replaced everywhere, RULE 1)."""
    import dataclasses
    from . import codex as cx
    if old.step_of is None:
        raise CodexError(f"a reliability index is written for a step-sister in this build; "
                         f"{old.descriptive.title or old.collection_id[:23]} is not one")
    entries = sorted(entries, key=sort_key)
    new = dataclasses.replace(old, version=cx.RELIABILITY_VERSION, reliability=tuple(entries))
    cx.validate(new)
    if new.collection_id == old.collection_id:
        raise CodexError("her Codex holds this index already: there is nothing to write")
    if new.space_id != old.space_id:
        raise CodexError("the index would move her space_id; nothing was written")
    return new


# --------------------------------------------------------------------------
# what a reader computes

def r(e: dict[str, Any]) -> Fraction | None:
    """R = Σ good / Σ all; None where no unit has a claim."""
    total = sum(sum(u) for u in e["units"])
    return Fraction(sum(u[0] for u in e["units"]), total) if total else None


def decided(e: dict[str, Any]) -> Fraction | None:
    """Shown beside R: good / (good + wrong)."""
    gw = sum(u[0] + u[1] for u in e["units"])
    return Fraction(sum(u[0] for u in e["units"]), gw) if gw else None


def seed_of(e: dict[str, Any]) -> bytes:
    """The raw 32 bytes of H(method ‖ C(stratum) ‖ C(units)): `method` as its
    text, `sha256:<hex>`, as it stands in the entry."""
    return hashlib.sha256(e["method"].encode("utf-8") + canonical_json(e["stratum"])
                          + canonical_json(e["units"])).digest()


def interval(e: dict[str, Any]) -> tuple[Fraction, Fraction] | None:
    """09 §9.3's bootstrap: m = the units with at least one claim; resample r
    draws m of them with replacement, draw j the j-th 8-byte big-endian word
    of HMAC-SHA256(seed, u32be(r) ‖ u32be(b)), b = 0, 1, …, mod m; each
    resample's Σ good / Σ all exact; sorted, the values at LOW and HIGH.
    None with fewer than two units."""
    units = [u for u in e["units"] if sum(u)]
    m = len(units)
    if m < 2:
        return None
    seed = seed_of(e)
    goods = [u[0] for u in units]
    alls = [sum(u) for u in units]
    out = []
    for rr in range(RESAMPLES):
        g = a = 0
        b = drawn = 0
        while drawn < m:
            block = hmac.new(seed, struct.pack(">II", rr, b), hashlib.sha256).digest()
            b += 1
            for off in range(0, 32, 8):
                if drawn == m:
                    break
                j = int.from_bytes(block[off:off + 8], "big") % m
                g += goods[j]
                a += alls[j]
                drawn += 1
        out.append(Fraction(g, a))
    out.sort()
    return out[LOW], out[HIGH]


def shown(e: dict[str, Any]) -> str:
    """R and its interval in percent, one decimal, rounded half to even."""
    def pct(x: Fraction) -> str:
        return f"{round(x * 1000) / 10:.1f}"
    rv = r(e)
    if rv is None:
        return "no claims"
    iv = interval(e)
    n = len(e["units"])
    return (f"R {pct(rv)}" + (f" [{pct(iv[0])}, {pct(iv[1])}]" if iv else " (no interval: 1 unit)")
            + f", {n} unit{'s' if n != 1 else ''}")
