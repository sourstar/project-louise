"""What `records-vs-origin` re-fetches for a collection whose spec declares a
`UnitFetcher` (spec.py): a record's `origin` names a unit, fetched again by
the fetcher under a temporary base at its corpus path, so the plugin reads it
as it reads the corpus. The third generic origin beside member_origin.py (zip
members read by Range) and file_origin.py (mirror trees): each is chosen by
what the spec declares, never by the plugin's name (2026-11-08, operator:
"The rag engine must be common")."""
from __future__ import annotations

import atexit
import shutil
import tempfile
import threading
from pathlib import Path

from .spec import AcquisitionSpec


#: a unit's re-fetch for records-vs-origin, all its requests and retries
#: together (architecture, 2026-12-17: 120 s; a EUR-Lex unit takes ~3 s of
#: tree and ~1 s of items when Cellar answers)
UNIT_DEADLINE_S = 120.0


class UnitOrigin:
    def __init__(self, spec: AcquisitionSpec, parser: int | None = None) -> None:
        self.spec = spec
        #: the Codex's parser: what a unit holds may depend on it (eurlex: a
        #: notice before 4, the tree and the items alone from 4)
        self.parser = parser
        self.fetcher = spec.unit_fetcher
        self.base = Path(tempfile.mkdtemp(prefix=f"louise-{spec.source_id}-origin-"))
        atexit.register(self.close)
        self.bytes_read = 0
        self.unreachable: list[str] = []
        #: unit -> why its re-fetch did not finish within its bound: read by
        #: the check per unit, since units weighed at once finish in any order
        self.away_of: dict[str, str] = {}
        #: units weighed AT ONCE by the check (check._weighed): the spec's
        #: etiquette (max connections) where the fetcher says its `refetch`
        #: may run in several threads, else one. The live-Cellar check of
        #: eurlex5-nemo-1024 weighed 1,820 units one by one, 6.7 s each,
        #: 3 h 22 min (München, 2026-12-17)
        self.weigh_threads = (max(1, int(getattr(spec.etiquette, "max_conns", 1) or 1))
                              if getattr(self.fetcher, "refetch_concurrent", False) else 1)
        self._lock = threading.Lock()

    @staticmethod
    def _rel(locator: str) -> str:
        return str(locator).partition("#")[0].strip("/")

    def unit(self, locator: str) -> tuple[str, int | None]:
        return self._rel(locator), None

    def materialise(self, locator: str) -> Path:
        """The unit fetched again, within UNIT_DEADLINE_S: past it, every
        request under it stops (backoff.deadline) and the unit reads
        UNREACHABLE with its reason (check.OriginAway) — never a check that
        waits without a bound on one unit (architecture, 2026-12-17)."""
        from . import backoff
        from app.hold.check import OriginAway
        rel = self._rel(locator)
        try:
            with backoff.deadline(UNIT_DEADLINE_S, f"the re-fetch of {rel}"):
                path, moved = self.fetcher.refetch(self.spec, rel, self.base, parser=self.parser)
        except backoff.DeadlinePassed as e:
            raise OriginAway(str(e)) from None
        with self._lock:
            self.bytes_read += int(moved or 0)
        return path

    def weigh(self, unit: str) -> int | None:
        """A unit's size is known once it is fetched: weighing fetches it. The
        check weighs `weigh_threads` units at once ahead of its bound and
        decides in the seeded order (check._weighed), so at most that many
        units are fetched that the bound does not reach. Safe from several
        threads: the counts are taken under the lock, and each unit is its
        own directory."""
        from app.hold.check import OriginAway
        with self._lock:
            self.away_of.pop(unit, None)
        try:
            out = self.materialise(unit)
        except OriginAway as e:
            # its deadline passed (or the origin said why): not taken, its
            # reason kept; a run of them stops the check asking (check.py)
            with self._lock:
                self.unreachable.append(str(e) or unit)
                self.away_of[unit] = str(e) or unit
            return None
        except FileNotFoundError:
            return None
        files = [out] if out.is_file() else [p for p in out.iterdir() if p.is_file()]
        return sum(p.stat().st_size for p in files)

    def close(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)


def for_codex(codex) -> UnitOrigin | None:
    """The unit origin of a Codex whose plugin's spec declares a UnitFetcher
    with `refetch`; None for any other."""
    from .specs import ACQUIRE_REGISTRY
    spec = ACQUIRE_REGISTRY.get(getattr(codex, "plugin", None))
    if spec is None or spec.unit_fetcher is None or not hasattr(spec.unit_fetcher, "refetch"):
        return None
    version = getattr(getattr(codex, "parser", None), "version", None)
    return UnitOrigin(spec, None if version is None else int(version))
