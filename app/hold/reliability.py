"""09 §9.3 `reliability`: a derived work's DEFAULT reliability index, held in
its Codex (version 14, RELIABILITY_VERSION; docs/notes/reliability-index.md).

One entry per (method, stratum):

    {method: "sha256:…", stratum: {<field>: <string>, …},
     units: [[good, wrong, unsure], …], sample: {id, seed},
     rubric: {sha256, text}, scored: "YYYY-MM-DD", carried_from: "sha256:…" | null}

`method` is the digest of the AUTHOR the counted claims carry (amended
2026-12-12; the operator: "the reliability index is to deal with the error
rate of the machine made descriptions and derives from a profiling campaign
we did. Future models or human made descriptions will have an higher
reliability index; for the same reason the author tag must be implemented as
in the met described"; 2026-12-07: "the model and prompt in the key"). For a
step-sister it is H of her descriptions' AUTHOR TAG (`author_of`;
docs/notes/step-sister-authors-amendment.md §2), never of the whole method
around it: two step-sisters whose descriptions one model writes with one
prompt share the author, and its index. An annotations claim's `method` is
already its author tag.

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


def method_digest(method: dict[str, Any]) -> str:
    """H over the canonical JSON of a method object: an annotations claim's
    `method` (its author tag), or an author tag (`author_digest`). A
    step-sister's WHOLE `step_of.method` was the key as written 2026-12-08
    (met-described's first entry): read, never written again (`keys_of`)."""
    return digest(canonical_json(method))


def prompts_digest(prompts: dict[str, str]) -> str:
    """An author tag's `prompt` (09 §9.3, amended 2026-12-12): every prompt
    the model answers while making the content, `{name: <hex sha256 of its
    text>}`. One prompt: `sha256:<its hex>`, the 12-06 shape. Several (a
    step-sister's correction prompt, gutenberg-data's seventeen):
    H over the canonical JSON of `{name: "sha256:<hex>"}`."""
    if not prompts or not all(isinstance(h, str) and _HEX64.match(h) for h in prompts.values()):
        raise CodexError("an author's prompts are {name: <64 hex, the sha256 of its text>}, at least one")
    if len(prompts) == 1:
        return f"sha256:{next(iter(prompts.values()))}"
    return digest(canonical_json({n: f"sha256:{h}" for n, h in prompts.items()}))


def _prompts_of(method: dict[str, Any], *, with_check: bool = True) -> dict[str, str]:
    prompt = method.get("prompt") or {}
    out = {"describe": prompt.get("sha256") if isinstance(prompt, dict) else None}
    check = method.get("check")
    if with_check and check:
        cp = check.get("prompt") if isinstance(check, dict) else None
        out["check"] = cp.get("sha256") if isinstance(cp, dict) else None
    return out


def author_of(method: dict[str, Any]) -> dict[str, Any]:
    """The AUTHOR TAG of a step-sister's descriptions, from her
    `step_of.method` (09 §9.3, amended 2026-12-12): the shape of
    step-sister-authors-amendment.md §2's `extra.method` —
    `{kind: "model", id: <the describer's label>, model: <its weights
    digest>, prompt: <prompts_digest>}`. The model and EVERY prompt it
    answers make the author: her describe prompt and, where she has an
    attribution check, its correction prompt (the operator, 2026-12-07:
    "the model and prompt in the key"). What the platform's code sets around
    them — decoding, input, the read set, the check's fields and its cut —
    is not the author and moves no key (the operator gave louvre-described,
    whose check reads other fields, the Met's index, 2026-12-12)."""
    model = method.get("model") or {}
    if not (isinstance(model, dict) and model.get("weights") and model.get("label")):
        raise CodexError("a step-sister's method names its model's label and weights and its "
                         "prompt's sha256: her author tag is made of them")
    return {"kind": "model", "id": model["label"], "model": model["weights"],
            "prompt": prompts_digest(_prompts_of(method))}


def author_digest(method: dict[str, Any]) -> str:
    """A step-sister's index key: H of her author tag (`author_of`)."""
    return method_digest(author_of(method))


def keys_of(method: dict[str, Any]) -> tuple[str, ...]:
    """The keys her Codex's entries may carry: her author's, and two keys
    written before it, read so that no Codex already written is refused —
    the tag with her describe prompt alone (9151ab99, 2026-12-12) and the
    whole method (met-described's first entry, 2026-12-08).
    `refit --reliability-of` re-keys either."""
    first = dict(author_of(method), prompt=prompts_digest(_prompts_of(method, with_check=False)))
    keys = (author_digest(method), method_digest(first), method_digest(method))
    return tuple(dict.fromkeys(keys))


def claim_author(method: dict[str, Any]) -> dict[str, Any] | None:
    """An annotations claim's AUTHOR (09 §9.3, amended 2026-12-12), its
    index key's object: a model claim's `{kind, id, model, prompt}` — its
    `version` (the code around the model) and `temperature` are not the
    author; a matcher's whole `{kind, id, version}` — a matcher's code IS
    its author; None for a source's claim (`wikidata`) and a person's
    (`human`), 1.0 by rule, no index."""
    kind = method.get("kind")
    if kind == "model":
        return {k: method[k] for k in ("kind", "id", "model", "prompt")}
    if kind == "matcher":
        return dict(method)
    return None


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
    extra = sorted(set(e) - set(KEYS))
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


def of_author(of, her) -> list[dict[str, Any]]:
    """`hold collection refit <her> --reliability-of <of>` (09 §9.3, amended
    2026-12-12): the entries of `of`'s index that belong to HER author, keyed
    on it — taken as they are where `of` keyed them on the author, re-keyed
    where `of` keyed them on her whole method (2026-12-12's predecessor key,
    written 2026-12-08). `of` may be `her`: her own index re-keyed, every
    stratum kept. From another sister only the POOLED entries pass: a
    stratum names that sister's own record fields. Refused where `of` holds
    no index or where its author is another one (another model or prompt has
    no index until its own campaign); the refusal names what differs."""
    if getattr(her, "step_of", None) is None or getattr(of, "step_of", None) is None:
        raise CodexError("an author's index is held by step-sisters alone")
    entries = list(getattr(of, "reliability", None) or ())
    if not entries:
        raise CodexError(f"{of.descriptive.title or of.collection_id[:23]} holds no reliability index "
                         f"(her Codex is below version 14)")
    a_of, a_her = author_of(of.step_of.get("method") or {}), author_of(her.step_of.get("method") or {})
    if a_of != a_her:
        diff = [k for k in sorted(set(a_of) | set(a_her)) if a_of.get(k) != a_her.get(k)]
        raise CodexError(f"another author: her descriptions' {', '.join(diff)} differ from those the index "
                         f"was scored on — {a_her['id']} with prompt {a_her['prompt'][:15]}… against "
                         f"{a_of['id']} with prompt {a_of['prompt'][:15]}…; a new author has no index "
                         f"until its own campaign")
    mine = method_digest(a_her)
    out = []
    for e in entries:
        if e["method"] not in keys_of(of.step_of.get("method") or {}):
            continue                       # another author's entry: not hers
        if e["stratum"] and of is not her:
            continue                       # the other source's own fields
        e = {**copy.deepcopy(e), "method": mine}
        validate_entry(e, "reliability[0]")
        out.append(e)
    if not out:
        raise CodexError("no pooled entry of that index is her author's (a stratum names the other "
                         "sister's own record fields)")
    return sorted(out, key=sort_key)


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
    """The raw 32 bytes of H(method ‖ C(stratum) ‖ C(units)), H being 09 §9.1's
    one concatenation: SHA-256 over the canonical JSON ARRAY of the three
    strings — `method` as its text, `sha256:<hex>`, as it stands in the entry,
    and C(x) the canonical JSON text of x. Never the bytes joined end to end
    (fixed 2026-12-12; gutenberg-data found it)."""
    parts = [e["method"], canonical_json(e["stratum"]).decode("utf-8"),
             canonical_json(e["units"]).decode("utf-8")]
    return hashlib.sha256(canonical_json(parts)).digest()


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
    # the same draws, read four words per block: one keyed state copied per
    # block (HMAC's two keyed SHA-256 states, `hmac.HMAC.copy`), the words
    # unpacked at once; the first `m` draws of the stream are kept
    keyed = hmac.new(seed, digestmod=hashlib.sha256)
    blocks = -(-m // 4)
    words = struct.Struct(f">{4 * blocks}Q")
    pack = struct.Struct(">II").pack
    out = []
    for rr in range(RESAMPLES):
        stream = bytearray()
        for b in range(blocks):
            h = keyed.copy()
            h.update(pack(rr, b))
            stream += h.digest()
        g = a = 0
        for w in words.unpack(stream)[:m]:
            j = w % m
            g += goods[j]
            a += alls[j]
        out.append(Fraction(g, a))
    out.sort()
    return out[LOW], out[HIGH]


def pct(x: Fraction) -> str:
    """A fraction in percent, one decimal, rounded half to even (exact)."""
    return f"{round(x * 1000) / 10:.1f}"


def shown(e: dict[str, Any]) -> str:
    """R and its interval in percent, one decimal, rounded half to even."""
    rv = r(e)
    if rv is None:
        return "no claims"
    iv = interval(e)
    n = len(e["units"])
    return (f"R {pct(rv)}" + (f" [{pct(iv[0])}, {pct(iv[1])}]" if iv else " (no interval: 1 unit)")
            + f", {n} unit{'s' if n != 1 else ''}")


# --------------------------------------------------------------------------
# what a hit shows (05 §5.3, *amended 2026-12-13*, the operator: "Show
# accuracy beside the hit, measure the probability version later"). The
# number is SHOWN; it orders nothing (invariant 4: a weight would need its
# five conditions, and the coarse estimate of docs/notes/kin-search.md §4b
# found the weighted vote moves the target down).

def _field(record: dict[str, Any], name: str) -> str | None:
    """The source record's value of a stratum field, as the string an entry
    compares; None where the record states none. A §9.5 key or
    `extra.<key>`; `derive:<name>@<version>` has no derivation registered in
    this build, so a record matches no entry naming one."""
    if name.startswith("derive:"):
        return None
    got = (record.get("extra") or {}).get(name[6:]) if name.startswith("extra.") else record.get(name)
    if isinstance(got, bool) or got is None:
        return None
    return str(got) if isinstance(got, (str, int, float)) else None


def entry_for(entries: Iterable[dict[str, Any]], method: dict[str, Any],
              record: dict[str, Any] | None) -> dict[str, Any] | None:
    """The entry a claim of `method` about `record` takes (09 §9.3): among the
    entries of its author (`keys_of`), the most specific whose stratum the
    SOURCE record matches; None where none matches ("not measured"). With no
    source record at hand (not held, hidden), only the pooled entry
    (`stratum` {}) applies."""
    try:
        keys = set(keys_of(method))
    except (CodexError, KeyError, TypeError):
        return None
    rec = record or {}
    best = None
    for e in entries or ():
        if e.get("method") not in keys:
            continue
        st = e.get("stratum") or {}
        if all(_field(rec, k) == v for k, v in st.items()):
            if best is None or len(st) > len(best.get("stratum") or {}):
                best = e
    return best


_SHOWN: dict[bytes, dict[str, Any]] = {}


def accuracy(entries: Iterable[dict[str, Any]], method: dict[str, Any],
             record: dict[str, Any] | None) -> dict[str, Any]:
    """`described.accuracy`: `{measured: False}`, or `{measured: True, r,
    low, high, units, scored, stratum}` — R and its bootstrap bounds as
    fractions in [0, 1] (floats; `low`/`high` None below two units), the
    sampled units, the scoring date, the stratum the record took, and `text`,
    what the page reads: "accuracy 80.9 % (79.6–82.1 %, 221 units)" or
    "accuracy not measured" (one decimal, half to even, as `shown`). The
    interval is a pure function of the entry, computed once per process
    (10,000 resamples) and kept by the entry's seed."""
    e = entry_for(entries, method, record)
    if e is None or r(e) is None:
        return {"measured": False, "text": "accuracy not measured"}
    got = _shown_of(e)
    return dict(got, stratum=dict(got["stratum"]))


def _shown_of(e: dict[str, Any]) -> dict[str, Any]:
    key = seed_of(e)
    got = _SHOWN.get(key)
    if got is None:
        iv, rv, n = interval(e), r(e), len(e["units"])
        text = (f"accuracy {pct(rv)} %" + (f" ({pct(iv[0])}–{pct(iv[1])} %" if iv else " (")
                + f"{', ' if iv else ''}{n} unit{'s' if n != 1 else ''})")
        got = {"measured": True, "r": float(rv), "text": text,
               "low": float(iv[0]) if iv else None, "high": float(iv[1]) if iv else None,
               "units": n, "scored": e["scored"], "stratum": dict(e["stratum"])}
        _SHOWN[key] = got
    return got


def warm(entries: Iterable[dict[str, Any]]) -> int:
    """Every entry's `accuracy` computed now, so no ask pays its interval
    (~1 s for 221 units, the 09 §9.3 HMAC stream): the web's start warm
    (`collection_card.prewarm_counts`). Returns how many entries were warmed."""
    n = 0
    for e in entries or ():
        if r(e) is not None:
            _shown_of(e)
            n += 1
    return n
