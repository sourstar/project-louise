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
        self.bytes_read += int(moved or 0)
        return path

    def weigh(self, unit: str) -> int | None:
        """A unit's size is known once it is fetched: weighing fetches it (the
        check's bound takes units one by one, so nothing is fetched that the
        bound does not reach)."""
        from app.hold.check import OriginAway
        try:
            out = self.materialise(unit)
        except OriginAway as e:
            # its deadline passed (or the origin said why): not taken, its
            # reason kept; a run of them stops the check asking (check.py)
            self.unreachable.append(str(e) or unit)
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
