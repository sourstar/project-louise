"""UnitOrigin weighed from several threads (check._weighed, 2026-12-17): as
many at once as the spec's etiquette allows where the fetcher says its
`refetch` may run in threads, its counts taken under a lock, and which unit
went away said per unit."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.acquire import backoff, cellar, unit_origin
from app.acquire.spec import RateLimit


def _spec(fetcher, max_conns=4):
    return type("S", (), {"unit_fetcher": fetcher, "source_id": "t",
                          "etiquette": RateLimit(max_conns=max_conns)})()


class Fetcher:
    refetch_concurrent = True

    def __init__(self):
        self.away: set[str] = set()

    def refetch(self, spec, rel, base, parser=None):
        if rel in self.away:
            raise backoff.DeadlinePassed(f"the re-fetch of {rel}: its bound of 120 s passed")
        out = Path(base) / rel
        out.mkdir(parents=True, exist_ok=True)
        (out / "tree.json").write_bytes(b"x" * 10)
        return out, 1


def test_threads_follow_the_etiquette_only_where_the_fetcher_says_so():
    uo = unit_origin.UnitOrigin(_spec(Fetcher(), 4))
    plain = type("F", (), {"refetch": Fetcher.refetch})()
    one = unit_origin.UnitOrigin(_spec(plain, 4))
    try:
        assert uo.weigh_threads == 4 and one.weigh_threads == 1
    finally:
        uo.close()
        one.close()


def test_cellar_s_units_are_weighed_at_its_connections():
    from app.acquire.specs import ACQUIRE_REGISTRY
    spec = next(s for s in ACQUIRE_REGISTRY.values()
                if isinstance(s.unit_fetcher, cellar.CellarUnits))
    uo = unit_origin.UnitOrigin(spec, 6)
    try:
        assert cellar.CellarUnits.refetch_concurrent is True
        assert uo.weigh_threads == spec.etiquette.max_conns == 4
    finally:
        uo.close()


def test_weighs_from_threads_count_every_byte_and_say_which_unit_went_away():
    f = Fetcher()
    units = [f"lang=it/2004/u{i}" for i in range(400)]
    f.away = set(units[::7])
    uo = unit_origin.UnitOrigin(_spec(f, 8))
    try:
        with ThreadPoolExecutor(8) as ex:
            got = dict(zip(units, ex.map(uo.weigh, units)))
        assert uo.bytes_read == 400 - len(f.away)
        assert set(uo.away_of) == f.away
        assert len(uo.unreachable) == len(f.away)
        assert all(got[u] is None for u in f.away)
        assert all(got[u] == 10 for u in units if u not in f.away)
        # a unit weighed again and answered is no longer away
        back = units[0]
        f.away.discard(back)
        assert uo.weigh(back) == 10 and back not in uo.away_of
    finally:
        uo.close()
