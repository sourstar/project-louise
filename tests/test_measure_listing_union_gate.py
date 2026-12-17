"""tools/measure/listing_union_gate.py: the union over every window, the
no-year one included, listed by the listing's own code, and its CELEX-for-
CELEX difference with a kept union, each CELEX only in the kept one asked."""
from pathlib import Path

import pytest

from app.acquire import backoff, cellar, cellar_listing
from tools.measure import listing_union_gate as gate

URL = "https://cellar.test"


def test_union_over_every_window_and_its_difference(tmp_path: Path, monkeypatch, capsys) -> None:
    asked: list[int] = []

    def fake(client, base, year, lang, **kw):
        asked.append(year)
        got = {cellar.NO_YEAR: {"01994N/TXT-19950101"}, 2004: {"32004R0001", "02004R0001-20100101"},
               2005: {"02004R0001-20100101"}}.get(year, set())
        return len(got), 0.1, [0.2] if got else [], got, ""

    monkeypatch.setattr(gate, "list_window", fake)
    monkeypatch.setattr(gate, "explain", lambda client, base, c, lang: (False, "not in Cellar now"))
    kept = tmp_path / "kept.txt"
    kept.write_text("32004R0001\n{\"celex\": \"32004R0002\"}\n", encoding="utf-8")
    out = tmp_path / "union.txt"
    assert gate.main(["--lang", "it", "--kept", str(kept), "--out", str(out), "--last-year", "2005"]) == 0
    assert asked[0] == cellar.NO_YEAR and asked[1:] == list(range(cellar.FIRST_YEAR, 2006))
    assert out.read_text().split() == ["01994N/TXT-19950101", "02004R0001-20100101", "32004R0001"]
    text = capsys.readouterr().out
    assert "+ 01994N/TXT-19950101 (the no-year window)" in text
    assert "- 32004R0002 (not in Cellar now)" in text and "only in the kept 1" in text
    assert "1 named by two windows" in text and "2 02004R0001-20100101 (2004, 2005)" in text


def test_a_failed_window_fails_the_gate(monkeypatch, capsys) -> None:
    monkeypatch.setattr(gate, "list_window",
                        lambda c, b, y, l, **kw: (None, 5.0, [], set(), "count: DeadlinePassed") if y == 1990
                        else (0, 0.1, [], set(), ""))
    assert gate.main(["--lang", "it", "--last-year", "1991"]) == 1
    assert "1 window(s) failed" in capsys.readouterr().out


def test_a_kept_unit_cellar_still_holds_in_scope_fails_the_gate(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(gate, "list_window", lambda c, b, y, l, **kw: (0, 0.1, [], set(), ""))
    monkeypatch.setattr(gate, "explain", lambda client, base, c, lang: (True, "MISSED: Cellar holds it in scope"))
    kept = tmp_path / "kept.txt"
    kept.write_text("32004R0001\n", encoding="utf-8")
    assert gate.main(["--lang", "it", "--kept", str(kept), "--last-year", "1953"]) == 1
    assert "1 unit(s) of the kept union missed or unexplained" in capsys.readouterr().out


def _rows(celex: list[str]) -> list[dict]:
    return [{"celex": {"value": c}, "language": {"value": "http://x/ITA"},
             "last": {"value": "2026-12-17T00:00:00Z"}, "force": {"value": "true"}} for c in celex]


def test_a_window_is_listed_by_the_listing_s_own_code_and_asked_again_when_it_moved(monkeypatch, capsys) -> None:
    """2026 "it" (Legal, 2026-12-17): a count of 2,692, pages of 2,665. The
    copy of daf1566e put the 2,665 in the union; the listing refuses the
    window, and the gate asks it again, as the next pass would."""
    counts = [5, 4]

    def sparql(client, base, query, *, what="", charge=None, **kw):
        if "COUNT(" in query:
            return [{"n": {"value": str(counts.pop(0))}, "max": {"value": "2026-12-17T00:00:00Z"}}]
        return _rows([f"32026R000{i}" for i in range(4)]) if "OFFSET 0" in query else []
    monkeypatch.setattr(cellar, "sparql", sparql)
    monkeypatch.setattr("app.plugins.eurlex.source.LANGUAGES", {"it": "ITA"})
    with gate.scratch_listing() as d:
        n, _cs, ps, celex, err = gate.list_window(object(), URL, 2026, "it")
        assert cellar_listing._base() == d, "the node's own listing is neither read nor written"
    assert (n, len(celex), err) == (4, 4, "") and len(ps) == 1
    out = capsys.readouterr().out
    assert "2026 try 1 of 3: Deferred" in out and "answered 4 of the 5 rows" in out


def test_a_window_that_moves_every_time_is_failed_and_nothing_of_it_unioned(monkeypatch) -> None:
    def sparql(client, base, query, *, what="", charge=None, **kw):
        if "COUNT(" in query:
            return [{"n": {"value": "5"}, "max": {"value": "2026-12-17T00:00:00Z"}}]
        return _rows(["32026R0001"]) if "OFFSET 0" in query else []
    monkeypatch.setattr(cellar, "sparql", sparql)
    monkeypatch.setattr("app.plugins.eurlex.source.LANGUAGES", {"it": "ITA"})
    with gate.scratch_listing():
        n, _cs, _ps, celex, err = gate.list_window(object(), URL, 2026, "it", tries=2)
    assert n is None and celex == set() and err.startswith("try 2 of 2: Deferred")


@pytest.mark.parametrize("rows,missed,why", [
    ([], False, "not in Cellar now"),
    ([{"sector": {"value": "1"}, "type": {"value": "fmx4"}}], False, "out of scope now (sector 1)"),
    ([{"sector": {"value": "3"}, "year": {"value": "2004"}, "type": {"value": "docx"}}], False,
     "no it manifestation in"),
    ([{"sector": {"value": "0"}, "year": {"value": "2005"}, "type": {"value": "fmx4"}},
      {"sector": {"value": "0"}, "year": {"value": "2017"}, "type": {"value": "fmx4"}}], True,
     "MISSED: Cellar holds it in scope (sector 0, year 2005,2017)"),
])
def test_a_kept_only_celex_is_explained_by_what_cellar_holds_now(monkeypatch, rows, missed, why) -> None:
    seen: list[str] = []

    def sparql(client, base, query, *, what="", charge=None, **kw):
        seen.append(query)
        return rows
    monkeypatch.setattr(cellar, "sparql", sparql)
    got = gate.explain(object(), URL, "02005R0396-20171020", "it")
    assert got[0] is missed and got[1].startswith(why)
    assert 'VALUES ?celex { "02005R0396-20171020" "02005R0396-20171020"^^xsd:string }' in seen[0]
    assert "STRSTARTS" not in seen[0] and "FILTER(STR(?celex)" not in seen[0], "by the index, never a scan"


def test_a_kept_only_celex_cellar_did_not_answer_for_is_unexplained(monkeypatch) -> None:
    def sparql(client, base, query, **kw):
        raise backoff.DeadlinePassed("cellar: the work timed out")
    monkeypatch.setattr(cellar, "sparql", sparql)
    missed, why = gate.explain(object(), URL, "32004R0001", "it")
    assert missed and why.startswith("UNEXPLAINED")


def test_the_kept_listing_is_compared_only_over_its_old_form_years(tmp_path: Path, monkeypatch, capsys) -> None:
    """München, 2026-12-17: the node keeps 28 "it" windows, 1998-2026, 24 of
    the 11-27 pass and 4 rewritten 12-01..12-04 in the new form. Only the old
    form's years are compared; a year with no kept window (1952-1997, the
    no-year window) is new coverage and a rewritten year proves nothing:
    both counted, neither a "+". A year is compared at its newest window
    from BEFORE the cut, never at a window kept since (München's run of
    be18eb79: the worker's 6-, 12- and 24-language windows of 12-06..12-17
    took 26 years out of the comparison)."""
    kept_root = tmp_path / "kept"
    monkeypatch.setattr(cellar_listing, "_base", lambda: kept_root)
    old, new = gate._when("2026-11-27T00:00:00Z"), gate._when("2026-12-03T00:00:00Z")
    cellar_listing.keep(URL, 1998, ("it",), 2, None, [["31998R0001", "it", None, None],
                                                      ["31998R0003", "it", None, None]], force=True, at=old)
    cellar_listing.keep(URL, 1999, ("fr", "it"), 3, None, [["31999R0001", "it", None, None],
                                                           ["31999R0004", "it", None, None],
                                                           ["31999R0009", "fr", None, None]], force=True, at=old)
    cellar_listing.keep(URL, 1999, ("de", "fr", "it"), 1, None, [["31999R0001", "it", None, None]],
                        force=True, at=gate._when("2026-12-17T14:10:00Z"))
    cellar_listing.keep(URL, 2025, ("it",), 1, None, [["32025R0001", "it", None, None]], force=True, at=old)
    cellar_listing.keep(URL, 2025, ("it",), 1, None, [["32025R0001", "it", None, None]], force=True, at=new)
    cellar_listing.keep(URL, 1998, ("it",), 1, None, [["31998R0007", "it", None, None]], force=False, at=old)
    monkeypatch.undo()                                  # the gate lists into its own scratch listing

    listed = {cellar.NO_YEAR: {"01960N/TXT-19610101"}, 1960: {"31960R0001"},
              1998: {"31998R0001", "31998R0002"}, 1999: {"31999R0001"}, 2025: {"32025R0001", "32025R0002"}}
    monkeypatch.setattr(gate, "list_window", lambda c, b, y, l, **kw: (len(listed.get(y, ())), 0.1, [0.1],
                                                                      set(listed.get(y, ())), ""))
    asked: list[str] = []
    monkeypatch.setattr(gate, "explain", lambda client, base, c, lang: (asked.append(c), (False, "not in Cellar now"))[1])
    assert gate.main(["--lang", "it", "--kept-listing", str(kept_root), "--last-year", "2025"]) == 0
    text = capsys.readouterr().out
    assert ("2 year(s) of the old form compared (1998..1999), 4 CELEX, each at its newest window before "
            "2026-11-28T00:00:00Z; 1 of them also kept since, that window set aside; "
            "1 rewritten since, not compared: 2025 (12-03)") in text
    assert "new coverage, not compared: 2 CELEX of a year with no kept window" in text
    assert "2 of a rewritten year" in text
    assert "+ 31998R0002 (window 1998)" in text and "+ 3196" not in text and "+ 3202" not in text
    assert sorted(asked) == ["31998R0003", "31999R0004"], \
        "the kept-only of the compared years only, 1999 at its 11-27 window; fr rows and other shapes apart"


def _listing(first: dict[int, set[str]], again: dict[int, set[str] | str], asked: list[tuple[int, int]]):
    """A fake `list_window`: `first` on a window's first listing, `again` on
    the next (a str is that listing's error)."""
    seen: dict[int, int] = {}

    def fake(client, base, year, lang, **kw):
        seen[year] = seen.get(year, 0) + 1
        asked.append((year, seen[year]))
        got = first.get(year, set()) if seen[year] == 1 else again.get(year, first.get(year, set()))
        if isinstance(got, str):
            return None, 0.1, [], set(), got
        return len(got), 0.1, [0.1] if got else [], set(got), ""
    return fake


def test_a_missed_unit_its_window_names_when_listed_again_is_cellar_s_change(tmp_path: Path, monkeypatch,
                                                                              capsys) -> None:
    """München's run of 3110293f (2026-12-17): 32026D2561 and three more of
    2026, listed by be18eb79's run eight minutes before, missing from the one
    window Cellar moved under this run (2,695 rows of a 2,668 count), and held
    in scope when asked. Its window listed again names it: Cellar's change
    under the first listing, not a miss, and in the union."""
    asked: list[tuple[int, int]] = []
    monkeypatch.setattr(gate, "list_window", _listing({2026: {"32026R0001"}},
                                                      {2026: {"32026R0001", "32026D2561"}}, asked))
    monkeypatch.setattr(gate, "explain",
                        lambda client, base, c, lang: (True, "MISSED: Cellar holds it in scope (sector 3, year 2026)"))
    kept, out = tmp_path / "kept.txt", tmp_path / "union.txt"
    kept.write_text("32026R0001\n32026D2561\n", encoding="utf-8")
    assert gate.main(["--lang", "it", "--kept", str(kept), "--out", str(out), "--last-year", "2026"]) == 0
    text = capsys.readouterr().out
    assert (2026, 2) in asked and sum(1 for y, k in asked if k == 2) == 1, "only the missed unit's window again"
    assert ("- 32026D2561 (named when its 2026 window was listed again: absent from Cellar's answer at the "
            "first listing (asked: Cellar holds it in scope (sector 3, year 2026)))") in text
    assert "MISSED" not in text, "a unit its window names when listed again is never said missed"
    assert "0 unit(s) of the kept union missed or unexplained (1 asked a second time)" in text
    assert "2026 listed again for 1 kept unit(s): n=2 rows=2" in text
    assert out.read_text().split() == ["32026D2561", "32026R0001"]


def test_a_unit_its_window_listed_again_still_lacks_fails_the_gate(tmp_path: Path, monkeypatch, capsys) -> None:
    asked: list[tuple[int, int]] = []
    monkeypatch.setattr(gate, "list_window", _listing({2026: {"32026R0001"}}, {}, asked))
    monkeypatch.setattr(gate, "explain",
                        lambda client, base, c, lang: (True, "MISSED: Cellar holds it in scope (sector 3, year 2026)"))
    kept = tmp_path / "kept.txt"
    kept.write_text("32026D2561\n", encoding="utf-8")
    assert gate.main(["--lang", "it", "--kept", str(kept), "--last-year", "2026"]) == 1
    text = capsys.readouterr().out
    assert ("its window listed again does not name it; asked again: MISSED: Cellar holds it in scope "
            "(sector 3, year 2026)") in text
    assert "1 unit(s) of the kept union missed or unexplained (1 asked a second time)" in text


def test_a_unit_gone_when_asked_again_is_cellar_s_change(tmp_path: Path, monkeypatch, capsys) -> None:
    answers = [(True, "MISSED: Cellar holds it in scope (sector 3, year 2026)"), (False, "not in Cellar now")]
    monkeypatch.setattr(gate, "list_window", _listing({}, {}, []))
    monkeypatch.setattr(gate, "explain", lambda client, base, c, lang: answers.pop(0))
    kept = tmp_path / "kept.txt"
    kept.write_text("32026D2561\n", encoding="utf-8")
    assert gate.main(["--lang", "it", "--kept", str(kept), "--last-year", "2026"]) == 0
    assert "asked again: not in Cellar now" in capsys.readouterr().out


def test_the_windows_asked_again_are_its_celex_s_and_cellar_s_years(tmp_path: Path, monkeypatch, capsys) -> None:
    """A consolidation Cellar types 2005 and 2017 is looked for in both
    windows; one that cannot be listed again leaves it missed, said."""
    asked: list[tuple[int, int]] = []
    monkeypatch.setattr(gate, "list_window", _listing({}, {2017: "try 3 of 3: Deferred: moved"}, asked))
    monkeypatch.setattr(gate, "explain", lambda client, base, c, lang:
                        (True, "MISSED: Cellar holds it in scope (sector 0, year 2005,2017)"))
    kept = tmp_path / "kept.txt"
    kept.write_text("02005R0396-20171020\n", encoding="utf-8")
    assert gate.main(["--lang", "it", "--kept", str(kept), "--last-year", "2026"]) == 1
    assert sorted(y for y, k in asked if k == 2) == [2005, 2017]
    assert "its window 2017 could not be listed again; asked again: MISSED" in capsys.readouterr().out
