"""The listing's parse, sped up and byte-for-byte the same (München's py-spy,
2026-12-11 22:49Z: strptime 1,587 and fnmatch 934 of the gutenberg listing
thread's 4,251 GIL samples over ~800k lines).

`transport_rsync.listing_mtime` must give `int(time.mktime(time.strptime(...)))`
for every date, DST edges included, and refuse what strptime refused;
`engine.any_match` must give `any(fnmatch.fnmatch(name, p) for p in pats)`
for every name and pattern."""
import fnmatch
import itertools
import os
import random
import time

import pytest

from app.acquire.engine import any_match
from app.acquire.transport_rsync import listing_mtime


def _old_mtime(date: str, clock: str) -> int:
    return int(time.mktime(time.strptime(f"{date} {clock}", "%Y/%m/%d %H:%M:%S")))


@pytest.fixture(params=["UTC", "Europe/Rome", "America/New_York", "Australia/Lord_Howe"])
def zone(request, monkeypatch):
    monkeypatch.setenv("TZ", request.param)
    time.tzset()
    yield request.param
    monkeypatch.undo()
    time.tzset()


def test_listing_mtime_is_strptime_mktime_for_every_hour_of_years_with_dst_edges(zone):
    # every hour of 2024 (leap) and the DST weeks of 2025, plus minutes and
    # seconds spread over the range: the folded and skipped hours included
    stamps = []
    t = time.mktime((2024, 1, 1, 0, 0, 0, 0, 1, -1))
    for i in range(366 * 24):
        st = time.localtime(t + i * 3600)
        stamps.append((st.tm_year, st.tm_mon, st.tm_mday, st.tm_hour, (i * 7) % 60, (i * 13) % 60))
    for mo, d in itertools.product((3, 10, 4, 11), range(1, 32)):
        for h in range(24):
            stamps.append((2025, mo, d, h, 30, 59))
    for y, mo, d, h, mi, s in stamps:
        date, clock = f"{y:04d}/{mo:02d}/{d:02d}", f"{h:02d}:{mi:02d}:{s:02d}"
        try:
            want = _old_mtime(date, clock)
        except ValueError:
            with pytest.raises(ValueError):
                listing_mtime(date, clock)
            continue
        assert listing_mtime(date, clock) == want, (zone, date, clock)


@pytest.mark.parametrize("date,clock", [
    ("2023/02/29", "00:00:00"), ("2024/02/30", "00:00:00"), ("2024/04/31", "12:00:00"),
    ("2024/13/01", "00:00:00"), ("2024/00/10", "00:00:00"), ("2024/01/00", "00:00:00"),
    ("2024/01/01", "24:00:00"), ("2024/01/01", "00:60:00"), ("2024/01/01", "00:00:62"),
])
def test_listing_mtime_refuses_what_strptime_refused(date, clock):
    with pytest.raises(ValueError):
        _old_mtime(date, clock)
    with pytest.raises(ValueError):
        listing_mtime(date, clock)


def test_listing_mtime_takes_the_leap_seconds_strptime_took():
    for clock in ("23:59:60", "23:59:61"):
        assert listing_mtime("2016/12/31", clock) == _old_mtime("2016/12/31", clock)


PATTERNS = ["*", "*.epub", "*.xml.gz", "*.xml.gz.md5", "cache/epub/*/*.epub", "*/*", "a*b*c",
            "[!a]?x*", "[]]*", "*.[ch]", "[a-c]*", "*[!0-9]", "pg?.txt", "*.mobi", "?",
            "**/x", "dir/", "a.b", "*.(txt)", "+*+", "x{1}", "^*$", "[!]]x", "[", "[!", "a[b"]
NAMES = ["", "a", "x", "a.b", "axb", "abc", "aXbYc", "b.x", "]x", "]]", "pg1.txt", "pg12.txt",
         "cache/epub/1/pg1.epub", "cache/epub/1/2/pg1.epub", "1/2", "a/b/c", "dir/", "x.c", "x.h",
         "x.ch", "d9", "dz", "file.xml.gz", "file.xml.gz.md5", "f.mobi", ".hidden", "a\nb",
         "dir/x", "x/x", "(txt)", "f.(txt)", "+a+", "x{1}", "x1", "^a$", "[", "[!", "a[b", "ab"]


def test_any_match_is_any_fnmatch_for_every_group_of_patterns():
    rng = random.Random(1211)
    groups = [[], *[[p] for p in PATTERNS]]
    groups += [rng.sample(PATTERNS, k) for k in (2, 3, 5, 8) for _ in range(40)]
    for pats in groups:
        matches = any_match(pats)
        for name in NAMES:
            assert matches(name) == any(fnmatch.fnmatch(name, p) for p in pats), (pats, name)


def test_any_match_reads_a_generator_once():
    m = any_match(p for p in ("*.a", "*.b"))
    assert m("x.a") and m("x.b") and not m("x.c")


def test_the_parse_is_faster_on_a_gutenberg_sized_listing():
    """The point of the change, measured: 200k lines, both ways. The two
    ways take turns, three times each, and the best of each is compared: a
    single wall-clock ratio moved from 0.34 here to 0.61 on staging, which
    runs at low CPU shares beside the live worker (München, 2026-12-12).
    The exactness is the assert that matters; the timing only says the new
    way is the faster one."""
    rng = random.Random(7)
    rows = [(f"20{rng.randint(10, 26)}/{rng.randint(1, 12):02d}/{rng.randint(1, 28):02d}",
             f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}",
             f"cache/epub/{i}/pg{i}{rng.choice(['.epub', '-images.epub', '.txt', '.rdf'])}")
            for i in range(200_000)]
    pats = ["cache/epub/*/*.epub", "cache/epub/*/*.rdf", "*.txt"]

    def old_way():
        return [(_old_mtime(d, c), any(fnmatch.fnmatch(n, p) for p in pats)) for d, c, n in rows]

    def new_way():
        matches = any_match(pats)
        return [(listing_mtime(d, c), matches(n)) for d, c, n in rows]

    times: dict = {old_way: [], new_way: []}
    results: dict = {}
    for _ in range(3):
        for way in (old_way, new_way):
            t0 = time.perf_counter()
            results[way] = way()
            times[way].append(time.perf_counter() - t0)
    assert results[new_way] == results[old_way]
    old_s, new_s = min(times[old_way]), min(times[new_way])
    print(f"old {old_s:.2f} s, new {new_s:.2f} s over {len(rows):,} lines (best of 3 each)")
    assert new_s < old_s
