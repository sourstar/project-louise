"""MEASUREMENT (read-only), the gate before F1-F6 deploys (architecture,
2026-12-03; restated 2026-12-17): ONE language listed over EVERY window — the
no-year window and FIRST_YEAR..this year — at the deployed bounds
(COUNT_TIMEOUT_S, PAGE_TIMEOUT_S), each window's count and page times printed,
and the union of its CELEX compared, CELEX for CELEX, with a kept union (the
11-27 listing's), each difference named.

    python -m tools.measure.listing_union_gate --lang it \\
        --kept-listing /data/cache/eurlex-listing/eba60dfbc16761b3 \\
        --kept-before 2026-11-28T00:00:00Z --out /path/to/it-union.txt

`--kept-listing`: the node's kept windows, READ ONLY (cellar_listing's files:
`<year>/<key>.json.gz`). THE KEPT UNION IS ITS WINDOWS OF THE OLD FORM ONLY
(München, 2026-12-17: 28 "it" windows held, 1998-2026; 24 of them of the 11-27
pass, 4 rewritten 12-01..12-04 in the new form). A year with a window
holding the language kept BEFORE `--kept-before` is COMPARED at the newest
such window: the old form listed by CELEX prefix, so the new union's CELEX of
that year (by its CELEX) against its rows. A window of the year kept since
(the worker's own 6-, 12- and 24-language windows of 12-06..12-17, München's
run of be18eb79) is SET ASIDE, never the year's kept union: be18eb79 took the
newest window whatever its date and so compared 24 years where the 11-27 pass
had kept more. A year with no window before it (its 11-27 window rewritten in
place) is new form on both sides and proves nothing: named apart. A year with no kept window (1952-1997,
the no-year window) is new coverage: counted, never a difference.
`--kept`: one CELEX per line (or JSONL with a "celex" key), the whole union
compared. Without either only the listing and its times are printed. Nothing
is written but `--out`: the windows are listed into a scratch directory
removed at the end, never into the node's listing.

EACH WINDOW IS LISTED BY THE LISTING'S OWN CODE (`cellar._window_files`;
architecture, 2026-12-17): the bounds, the two-pages check and the
rows-against-count rule are the deployed ones, not a copy. The copy of
daf1566e put a window's rows in the union whatever its count said (2026 "it":
2,665 rows of a 2,692 count). A window the listing refuses — it moved while
listed, an episode — is asked again, as the next pass would, up to `--tries`.

EACH CELEX ONLY IN THE KEPT UNION IS ASKED BY CELEX (`explain`): a work Cellar
no longer holds, or holds out of this collection's scope, is Cellar's change
since the kept listing; one Cellar still holds in scope is a unit the new
form MISSED, and fails the gate — once ITS WINDOW, LISTED AGAIN, still does not
name it (`ask_again`; München's run of 3110293f, 2026-12-17: 4 works of 2026
the run of be18eb79 had listed eight minutes before, in the one window Cellar
moved under that run, 2,695 rows of a 2,668 count). A work its window names
when listed again was missing from Cellar's answer at the first listing, as
the next pass would find it; one Cellar no longer holds when asked again
moved too. A CELEX only in this listing is named with
the window that named it (the no-year window, a typed year that is not the
CELEX's, or a work added since).
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import gzip
import json
import re
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_SECONDS = re.compile(r" in ([0-9.]+) s$")


def read_kept(path: Path) -> set[str]:
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        out.add(json.loads(line)["celex"] if line.startswith("{") else line)
    return out


def read_kept_listing(root: Path, lang: str, before: float
                      ) -> tuple[set[str], set[int], dict[int, float], dict[int, float]]:
    """(kept CELEX, years compared, {year: at} rewritten, {year: at} set
    aside) of `lang` in a kept listing. Per year, the NEWEST window holding
    the language kept BEFORE `before`, its rows of that language: the listing
    as it stood then. A window kept since is set aside (its newest `at` named
    for a compared year); a year with none before `before` is rewritten."""
    old: dict[int, tuple[float, list]] = {}
    since: dict[int, float] = {}
    for f in sorted(root.rglob("*.json.gz")):
        try:
            data = json.loads(gzip.decompress(f.read_bytes()))
        except (OSError, ValueError, EOFError):
            continue
        if not data.get("force") or lang not in (data.get("languages") or []):
            continue
        year, at = int(data["year"]), float(data.get("at") or 0.0)
        if at >= before:
            since[year] = max(at, since.get(year, 0.0))
        elif at >= old.get(year, (-1.0, []))[0]:
            old[year] = (at, data.get("rows") or [])
    kept = {str(r[0]) for _, rows in old.values() for r in rows if str(r[1]) == lang}
    rewritten = {y: t for y, t in since.items() if y not in old}
    aside = {y: t for y, t in since.items() if y in old}
    return kept, set(old), rewritten, aside


def _when(text: str) -> float:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


@contextlib.contextmanager
def scratch_listing():
    """The listing's kept windows in a scratch directory for the run: the
    node's own listing is never read (a kept window would answer without its
    pages, and its times would not be measured) and never written."""
    from app.acquire import cellar_listing
    with tempfile.TemporaryDirectory(prefix="listing-gate-") as d:
        before = cellar_listing._base
        cellar_listing._base = lambda: Path(d)
        try:
            yield Path(d)
        finally:
            cellar_listing._base = before


def _times(lines: list[str]) -> tuple[float, list[float]]:
    """The count's and each page's seconds, from the listing's own timing
    lines (`cellar._took`)."""
    count_s, pages = 0.0, []
    for line in lines:
        m = _SECONDS.search(line)
        if m is None:
            continue
        if " page at offset " in line:
            pages.append(float(m.group(1)))
        elif "the count of" in line:
            count_s = float(m.group(1))
    return count_s, pages


def list_window(client, base: str, year: int, lang: str, *, tries: int = 3
                ) -> tuple[int | None, float, list[float], set[str], str]:
    """(count, count seconds, page seconds, CELEX, error) of one window,
    listed by `cellar._window_files` into the scratch listing. A refusal is
    said and the window asked again, up to `tries`; the last one is its
    error."""
    from app.acquire import cellar, cellar_listing
    from app.plugins.eurlex.source import LANGUAGES
    code_of = {v: k for k, v in LANGUAGES.items()}
    err = ""
    count_s, pages = 0.0, []
    for attempt in range(1, tries + 1):
        lines: list[str] = []
        learned = cellar._Learned(1, say=lines.append)
        try:
            for _ in cellar._window_files(client, base, year, (lang,), code_of, lambda n: None,
                                          place=lambda *a: False, learned=learned):
                pass
        except cellar.TransportError as e:
            count_s, pages = _times(lines)
            err = f"try {attempt} of {tries}: {type(e).__name__}: {e}"
            print(f"{year:04d} {err}", flush=True)
            continue
        count_s, pages = _times(lines)
        data = json.loads(gzip.decompress(cellar_listing._path(base, year, (lang,), True).read_bytes()))
        return int(data["n"]), count_s, pages, {str(r[0]) for r in data["rows"]}, ""
    return None, count_s, pages, set(), err


def _explain_query(celex: str, lang: str) -> str:
    from app.acquire import cellar
    from app.plugins.eurlex.source import LANGUAGES
    lit = json.dumps(celex)
    return (cellar._PREFIXES + "SELECT DISTINCT ?sector ?year ?type WHERE {\n"
            f"  VALUES ?celex {{ {lit} {lit}^^xsd:string }}\n"
            "  ?work cdm:resource_legal_id_celex ?celex .\n"
            "  OPTIONAL { ?work cdm:resource_legal_id_sector ?sector }\n"
            "  OPTIONAL { ?work cdm:resource_legal_year ?year }\n"
            "  OPTIONAL { ?expr cdm:expression_belongs_to_work ?work ;\n"
            f"                  cdm:expression_uses_language <{cellar._LANGUAGE_URI}{LANGUAGES[lang]}> .\n"
            "             ?manif cdm:manifestation_manifests_expression ?expr ; cdm:manifestation_type ?type }\n"
            "}")


def explain(client, base: str, celex: str, lang: str) -> tuple[bool, str]:
    """(missed, why) of a CELEX the kept union holds and this listing does
    not: missed where Cellar still holds the work in scope — sector 3 or 0, a
    `lang` manifestation in one of FORMS — or where Cellar did not answer."""
    from app.acquire import cellar
    try:
        rows = cellar.sparql(client, base, _explain_query(celex, lang), what=f"the work {celex}",
                             charge=lambda n: None, bound_s=cellar.PAGE_TIMEOUT_S)
    except cellar.TransportError as e:
        return True, f"UNEXPLAINED, Cellar did not answer ({type(e).__name__}: {str(e)[:120]})"
    if not rows:
        return False, "not in Cellar now"

    def val(r: dict, k: str) -> str | None:
        return (r.get(k) or {}).get("value")
    sectors = sorted({v for r in rows if (v := val(r, "sector"))})
    years = sorted({v for r in rows if (v := val(r, "year"))}) or ["none"]
    types = {v for r in rows if (v := val(r, "type"))}
    if not set(sectors) & {"3", "0"}:
        return False, f"out of scope now (sector {','.join(sectors) or 'none'})"
    if not types & set(cellar.FORMS):
        return False, f"no {lang} manifestation in {'/'.join(cellar.FORMS)} now"
    return True, f"MISSED: Cellar holds it in scope (sector {','.join(sectors)}, year {','.join(years)})"


_YEARS = re.compile(r"year ([0-9,]+)\)")


def ask_again(client, base: str, lang: str, missed: dict[str, str], union: set[str],
              named: dict[str, set[int]], *, tries: int = 3) -> dict[str, tuple[bool, str]]:
    """The kept-only CELEX `explain` called missed, asked a SECOND time: each
    window that could name it (its CELEX's year, and Cellar's years for it)
    listed again by the listing's own code, then the work explained again.
    Named by its window now: it was absent from Cellar's answer at the first
    listing — Cellar changed under it, as the next pass would find — never a
    miss, and in the union. Not named and still held in scope (or a window
    that cannot be listed): missed. Gone since: Cellar's change."""
    from app.acquire import cellar
    windows: dict[int, set[str]] = {}
    for c, why in missed.items():
        m = _YEARS.search(why)
        for y in {cellar.window_year(c), *(int(v) for v in (m.group(1).split(",") if m else ()))}:
            windows.setdefault(y, set()).add(c)
    now: dict[str, int] = {}
    failed: dict[int, str] = {}
    for year in sorted(windows):
        n, cs, _ps, celex, err = list_window(client, base, year, lang, tries=tries)
        print(f"{year:04d} listed again for {len(windows[year])} kept unit(s): n={n} rows={len(celex)} "
              f"count={cs:.1f}s {err}".rstrip(), flush=True)
        if err:
            failed[year] = err
        for c in windows[year] & celex:
            now.setdefault(c, year)
    out: dict[str, tuple[bool, str]] = {}
    for c, why in missed.items():
        if c in now:
            union.add(c)
            named.setdefault(c, set()).add(now[c])
            # said as what it is, never "MISSED" (München, 2026-12-17): the
            # first answer follows as what Cellar held when asked
            first = why.removeprefix("MISSED: ")
            out[c] = (False, (f"named when its {now[c]} window was listed again: absent from Cellar's "
                              f"answer at the first listing (asked: {first})"))
            continue
        miss, why2 = explain(client, base, c, lang)
        lost = sorted(y for y, cs in windows.items() if c in cs and y in failed)
        again = (f"its window{'s' if len(lost) > 1 else ''} {', '.join(map(str, lost))} could not be listed again"
                 if lost else "its window listed again does not name it")
        out[c] = (miss, f"{why}; {again}; asked again: {why2}")
    return out


def main(argv: list[str] | None = None) -> int:
    import httpx

    from app.acquire import cellar
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", required=True)
    ap.add_argument("--base", default="https://publications.europa.eu")
    ap.add_argument("--kept", type=Path)
    ap.add_argument("--kept-listing", type=Path)
    ap.add_argument("--kept-before", default="2026-11-28T00:00:00Z")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--last-year", type=int, default=dt.datetime.now(dt.timezone.utc).year)
    ap.add_argument("--tries", type=int, default=3)
    a = ap.parse_args(argv)
    union: set[str] = set()
    named: dict[str, set[int]] = {}
    failed = missed = 0
    t0 = time.monotonic()
    with httpx.Client() as client, scratch_listing():
        for year in [cellar.NO_YEAR, *range(cellar.FIRST_YEAR, a.last_year + 1)]:
            n, cs, ps, celex, err = list_window(client, a.base, year, a.lang, tries=a.tries)
            union |= celex
            for c in celex:
                named.setdefault(c, set()).add(year)
            failed += bool(err)
            pmax = f"{max(ps):.1f}" if ps else "-"
            print(f"{year:04d} n={n} rows={len(celex)} count={cs:.1f}s pages={len(ps)} "
                  f"page_max={pmax}s {err}".rstrip(), flush=True)
        two = sorted(c for c, ys in named.items() if len(ys) > 1)
        print(f"union {len(union)} CELEX, {failed} window(s) failed, {len(two)} named by two windows, "
              f"{time.monotonic() - t0:.0f} s")
        for c in two:
            print(f"2 {c} ({', '.join(str(y) for y in sorted(named[c]))})")
        compared: set[int] | None = None
        if a.kept_listing:
            kept, compared, rewritten, aside = read_kept_listing(a.kept_listing, a.lang, _when(a.kept_before))
            print(f"kept listing: {len(compared)} year(s) of the old form compared "
                  f"({min(compared, default='-')}..{max(compared, default='-')}), {len(kept)} CELEX, "
                  f"each at its newest window before {a.kept_before}; {len(aside)} of them also kept "
                  f"since, that window set aside; {len(rewritten)} rewritten since, not compared: "
                  + (", ".join(f"{y} ({dt.datetime.fromtimestamp(t, dt.timezone.utc):%m-%d})"
                               for y, t in sorted(rewritten.items())) or "none"))
            fresh = {c for c in union - kept if cellar.window_year(c) not in compared}
            gone = {c for c in fresh if cellar.window_year(c) in rewritten}
            print(f"new coverage, not compared: {len(fresh - gone)} CELEX of a year with no kept window "
                  f"(the no-year window's included), {len(gone)} of a rewritten year")
        elif a.kept:
            kept = read_kept(a.kept)
        if a.kept_listing or a.kept:
            in_scope = union if compared is None else {c for c in union if cellar.window_year(c) in compared}
            only_new, only_kept = sorted(in_scope - kept), sorted(kept - union)
            print(f"kept {len(kept)}; only in this listing {len(only_new)}; only in the kept {len(only_kept)}")
            for c in only_new:
                ys = sorted(named[c])
                why = ("the no-year window" if ys == [cellar.NO_YEAR] else
                       f"window {', '.join(str(y) for y in ys)}"
                       + ("" if cellar.window_year(c) in ys else f", not its CELEX's {cellar.window_year(c)}"))
                print(f"+ {c} ({why})")
            with ThreadPoolExecutor(cellar.LISTING_SLOTS) as pool:
                said = dict(zip(only_kept, pool.map(lambda c: explain(client, a.base, c, a.lang), only_kept),
                                strict=True))
            first = {c: why for c, (miss, why) in said.items() if miss}
            if first:
                said.update(ask_again(client, a.base, a.lang, first, union, named, tries=a.tries))
            for c in only_kept:
                miss, why = said[c]
                missed += miss
                print(f"- {c} ({why})")
            print(f"{missed} unit(s) of the kept union missed or unexplained "
                  f"({len(first)} asked a second time)")
        if a.out:
            a.out.write_text("".join(c + "\n" for c in sorted(union)), encoding="utf-8")
    return 1 if failed or missed else 0


if __name__ == "__main__":
    sys.exit(main())
