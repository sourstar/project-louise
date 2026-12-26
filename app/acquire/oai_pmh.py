"""AN OAI-PMH REPOSITORY, HARVESTED WHOLE (docs/notes/internetculturale-collection.md §4).

THE STANDARD: the Open Archives Initiative Protocol for Metadata Harvesting
2.0 (openarchives.org/OAI/openarchivesprotocol.html): `ListRecords`,
`ListIdentifiers` and `GetRecord` over HTTPS, read with the client, the
backoff and the budget every other origin uses. No harvesting library: Sickle
and pyoai bring their own HTTP client (`requests`), which would move bytes
outside the budget (invariant 5), and follow one token at a time.

It is an `Inventory` and a `UnitFetcher` over `Transport.HTTPS`, not a
transport of its own: the Codex's `transport` is a closed list (09 §9.17), and
OAI-PMH is what is asked over HTTPS.

ON DISK, under the corpus:

    oai/<run>/run.json                     what the run asks: written first
    oai/<run>/<prefix>/<offset>.xml.zst     one page, the origin's bytes, zstd
    oai/<run>/<prefix>/tail/<at>/<offset>.xml.zst   what changed while it ran
    oai/<run>/<prefix>/record/<digest>.xml.zst      a record no page brought
    oai/<run>/<prefix>/<offset>.unserved.json       what a broken page lists and nothing serves
    oai/<run>/complete.json                the run's completion, written last
    oai/ledger.sqlite                      which record is in which file

THE UNIT IS A PAGE (invariant 2). A page is landed whole, by a temporary file
and a rename, and only after it was read: well-formed, no `<error>`, the token
we sent echoed, as many records as a page holds or the last. What is on disk
is what is done; a stopped pass goes on with the pages that are not.

THE PAGES ARE ASKED BY OFFSET, several at once, which needs a server whose
resumption token states its offset (`token_form`; the protocol calls the token
opaque, so this is each source's own statement, measured). A repository
without one has to be followed a token at a time: not built, since no source
needs it yet.

NOTHING IS SKIPPED IN SILENCE. The list is ordered by datestamp: a record
edited while the harvest runs moves to the end, every later one moves up a
place, and one falls between two pages. So a run's last unit, `complete.json`,
is written only when the records held are as many as the origin now lists, in
every format. Before that it asks for what changed since the run began (`tail`)
and, where the counts still differ, walks the origin's whole identifier list
and asks for each missing record by name. Where they differ even then the run
stays open and the next pass goes on. An update (`from=`) that ends with MORE
held than listed has met deletions, which this repository does not announce
(`deletedRecord=no`): they are looked for by a walk every `walk_every_s`, and
one is recorded as gone only when `GetRecord` says that it does not exist.

ONE RECORD CAN BREAK A PAGE. Internet Culturale lists two identifiers whose
records do not exist: every `ListRecords` that covers one answers 500, always,
in both formats, and the 99 others of its page go with it. So a page the origin
answers 5xx to, attempt after attempt, is taken by name: its identifiers from
`ListIdentifiers`, each record not held by `GetRecord`. A record is NOT SERVED
only where the origin itself says that it does not exist (`idDoesNotExist`);
any other failure leaves the page to be asked again. What is not served is
named beside the page and in `complete.json`, and counted against the list.

THE LEDGER is derived from the files: a page that is not in it is read again.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx
import pyarrow as pa

from ..rage import origin_client
from . import backoff, budget
from .oai_ledger import ROOT, Head, Ledger, budget_stop
from .spec import (AcquisitionSpec, Endpoint, Refused, RemoteFile, TransferAborted, TransportError,
                   Waiting)

_NS = "{http://www.openarchives.org/OAI/2.0/}"
#: one answer's most bytes: the largest of 12 `mag` pages measured is 7 MB
MAX_ANSWER_BYTES = 512 << 20
TIMEOUT_S = 120.0
#: the record shards' level. Measured 2026-12-26 on 24 pages: 5.1 % of a `mag`
#: page at 161 MB/s, where gzip 6 gives 6.8 % at 152 and zstd 19 4.3 % at 3
ZSTD_LEVEL = 9
#: how long the last unit waits for the pages still in flight beside it, from
#: the last one that landed
IN_FLIGHT_S = 60.0
#: this many 5xx among one page's attempts, the others drops, and the page is
#: broken rather than the connection
FAULTS = 2
#: an update asks from this long before the last one began: a datestamp may be
#: older than the moment its record could be seen
OVERLAP = timedelta(days=1)
_TIME = "%Y-%m-%dT%H:%M:%SZ"
_PAGE = re.compile(rf"{ROOT}/(\d{{8}}T\d{{6}}Z)/([^/]+)/(\d{{8,}})\.xml\.zst")
UNSERVED = ".unserved.json"
_MARK = re.compile(rf"{ROOT}/(\d{{8}}T\d{{6}}Z)/complete\.json")


class OaiError(TransportError):
    """The repository answered an `<error>` of the protocol."""

    def __init__(self, code: str, text: str, at: str) -> None:
        super().__init__(f"OAI-PMH error {code}: {text}"[:300])
        self.code = code
        self.at = at                    # the answer's responseDate


@dataclass(frozen=True)
class Answer:
    """One answer, read."""
    at: str                             # its responseDate
    heads: tuple[Head, ...]
    token: str | None                   # None: the list ends here
    total: int | None                   # completeListSize, where stated
    cursor: int | None


def read_answer(raw: bytes, verb: str) -> Answer:
    """The answer in `raw`; TransportError where it is not whole, `OaiError`
    where it is the repository's error."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise TransportError(f"the answer to {verb} is cut or malformed ({len(raw):,} B): {e}") from e
    if root.tag != f"{_NS}OAI-PMH":
        raise TransportError(f"the answer to {verb} is no OAI-PMH document: {root.tag}")
    at = (root.findtext(f"{_NS}responseDate") or "").strip()
    err = root.find(f"{_NS}error")
    if err is not None:
        raise OaiError(err.get("code") or "?", (err.text or "").strip(), at)
    body = root.find(f"{_NS}{verb}")
    if body is None:
        raise TransportError(f"the answer holds no {verb}")
    listed = verb == "ListIdentifiers"
    heads = []
    for item in body.findall(f"{_NS}header" if listed else f"{_NS}record"):
        h = item if listed else item.find(f"{_NS}header")
        ident = (h.findtext(f"{_NS}identifier") or "").strip() if h is not None else ""
        stamp = (h.findtext(f"{_NS}datestamp") or "").strip() if h is not None else ""
        if not ident or not stamp:
            raise TransportError(f"a record of {verb} has no identifier or no datestamp")
        gone = h.get("status") == "deleted"
        if not listed and not gone and item.find(f"{_NS}metadata") is None:
            raise TransportError(f"{ident} came without its metadata")
        heads.append(Head(ident, stamp, gone))
    t = body.find(f"{_NS}resumptionToken")

    def number(name: str) -> int | None:
        v = (t.get(name) or "") if t is not None else ""
        return int(v) if v.isdigit() else None
    return Answer(at=at, heads=tuple(heads),
                  token=((t.text or "").strip() or None) if t is not None else None,
                  total=number("completeListSize"), cursor=number("cursor"))


def _land(path: Path, data: bytes) -> None:
    """`data` at `path`, whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _land_json(path: Path, obj: dict[str, Any]) -> None:
    _land(path, (json.dumps(obj, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))


def _packed(raw: bytes) -> bytes:
    """One zstd frame, by pyarrow's codec as the figures' (app/hold/figures.py);
    the same page gives the same file."""
    return pa.Codec("zstd", compression_level=ZSTD_LEVEL).compress(raw, asbytes=True)


def unpacked(path: Path) -> bytes:
    """The origin's bytes in a harvested file."""
    with pa.CompressedInputStream(pa.OSFile(str(path)), "zstd") as f:
        return f.read()


def read_in(corpus: Path, *, between: Callable[[], None]) -> int:
    """The harvested files the ledger does not name, read into it: a stop
    between a page's landing and its row, a corpus copied without its ledger.
    `between` is called before each, and raises where the work is to stop."""
    ledger = Ledger(corpus)
    left = ledger.unread()
    for rel, prefix, verb in left:
        between()
        ledger.record(prefix, rel, read_answer(unpacked(Path(corpus) / rel), verb).heads)
    return len(left)


def asked_again(base: Path, prefix: str, identifier: str) -> Path:
    """Where `refetch` lands a record's `prefix` under `base`."""
    return (Path(base) / ROOT / "asked" / hashlib.sha256(identifier.encode()).hexdigest()[:32]
            / f"{prefix}.xml.zst")


# ---- the harvest -----------------------------------------------------------------

class OaiHarvest:
    """The `Inventory` and the `UnitFetcher` of one repository. The spec holds
    an unbound one; `for_collection` gives a pass its own, bound to the
    corpus the pass writes."""

    #: a page on disk never changes: a ledger of the node's that lost its row
    #: adopts it instead of asking for it again (spec.UnitFetcher)
    held_is_current = True
    #: `refetch` holds no state
    refetch_concurrent = True

    def __init__(self, *, prefixes: tuple[str, ...], token_form: str, since_always: str,
                 page_size: int = 100, update_every_s: float = 7 * 86400.0,
                 walk_every_s: float = 30 * 86400.0,
                 client_for: Callable[[str], httpx.Client] = origin_client.client_for,
                 clock: Callable[[], float] = time.time) -> None:
        self.prefixes = prefixes
        #: the server's resumption token, `{from_}`, `{offset}` and `{prefix}` in it
        self.token_form = token_form
        #: what its `{from_}` says for a list with no start
        self.since_always = since_always
        self.page_size = page_size
        self.update_every_s, self.walk_every_s = update_every_s, walk_every_s
        self._client_for, self._clock = client_for, clock
        self.corpus: Path | None = None
        self.spec: AcquisitionSpec | None = None
        self._planned: dict[str, Any] | None = None     # a run listed and not yet written
        self._notes: list[str] = []

    def for_collection(self, spec: AcquisitionSpec, collection: Any) -> AcquisitionSpec:
        """`spec` with a harvest bound to `collection`'s corpus (engine.effective_spec)."""
        bound = OaiHarvest(prefixes=self.prefixes, token_form=self.token_form, since_always=self.since_always,
                           page_size=self.page_size, update_every_s=self.update_every_s,
                           walk_every_s=self.walk_every_s, client_for=self._client_for, clock=self._clock)
        bound.corpus = Path(collection.corpus_dir)
        bound.spec = spec
        return replace(spec, inventory=bound, unit_fetcher=bound)

    # -- one request

    def _ask(self, endpoint: Endpoint, verb: str, params: dict[str, str]) -> tuple[bytes, Answer]:
        """One request, its bytes and what they say. A drop, a 5xx or an answer
        cut short is the origin's episode, retried by backoff.py."""
        what = f"{verb} {params.get('resumptionToken') or params.get('identifier') or params.get('from') or ''}"
        policy = backoff.Policy.of(self.spec)
        r_ = backoff.Retry(what, policy)
        faults = 0
        for _ in r_:
            try:
                raw = self._get(endpoint, {"verb": verb, **params}, r_)
                if raw is None:
                    faults += 1
                    continue
                return raw, read_answer(raw, verb)
            except (OaiError, Refused, TransferAborted, backoff.Deferred, backoff.DeadlinePassed):
                raise
            except httpx.TransportError as e:
                r_.episode(f"{type(e).__name__}: {e}", cause=e)
            except httpx.HTTPError as e:
                raise TransportError(f"{what}: {e}") from e
            except _CutShort as e:
                r_.episode(str(e), cause=e)
        try:
            r_.give_up()
        except backoff.Deferred:
            raise
        except TransportError as e:
            if faults >= FAULTS:
                raise _ServerFault(str(e)) from e
            raise
        raise AssertionError("give_up raises")

    def _get(self, endpoint: Endpoint, params: dict[str, str], r_: backoff.Retry) -> bytes | None:
        client = self._client_for(endpoint.url)
        body = bytearray()
        with client.stream("GET", endpoint.url, params=params, timeout=TIMEOUT_S) as r:
            if r.status_code in (403, 429):
                after = backoff.retry_after(r.headers.get("retry-after"))
                raise Refused(origin_client.say_refused(endpoint.url, r), r.status_code, after)
            if backoff.retryable_status(r.status_code):
                r_.episode(f"{r.status_code} to {params['verb']}", retry_after=r.headers.get("retry-after"))
                return None
            if r.status_code != 200:
                raise TransportError(f"{r.status_code} to {params['verb']} at {endpoint.url}")
            charged = 0
            for chunk in r.iter_bytes(1 << 16):
                body += chunk
                # the bytes on the wire: the answer travels compressed
                budget.acquire_bytes(r.num_bytes_downloaded - charged)
                charged = r.num_bytes_downloaded
                backoff.check_deadline()
                if len(body) > MAX_ANSWER_BYTES:
                    raise TransportError(f"an answer of more than {MAX_ANSWER_BYTES:,} B to {params['verb']}")
        raw = bytes(body)
        if not raw.rstrip().endswith(b"</OAI-PMH>"):
            raise _CutShort(f"the answer to {params['verb']} is cut at {len(raw):,} B")
        return raw

    def _token(self, prefix: str, offset: int, since: str | None) -> str:
        return self.token_form.format(from_=since or self.since_always, offset=offset, prefix=prefix)

    def _page(self, endpoint: Endpoint, verb: str, prefix: str, offset: int,
              since: str | None) -> tuple[bytes, Answer]:
        """The page at `offset`, refused where it is not that page, whole."""
        token = self._token(prefix, offset, since)
        raw, a = self._ask(endpoint, verb, {"resumptionToken": token})
        if a.cursor is not None and a.cursor != offset:
            raise TransportError(f"{verb} {token}: the page says it starts at {a.cursor}")
        if a.token is not None and a.token != self._token(prefix, offset + self.page_size, since):
            raise TransportError(f"{verb} {token}: goes on with {a.token!r}: the server's token has another "
                                 f"form than the one stated")
        if not a.heads or (a.token is not None and len(a.heads) != self.page_size):
            raise TransportError(f"{verb} {token}: {len(a.heads)} record(s), not {self.page_size}, and the "
                                 f"list goes on")
        return raw, a

    def _total(self, endpoint: Endpoint, prefix: str, since: str | None) -> tuple[int, str]:
        """How many records the origin lists now, and when it said so."""
        params = {"metadataPrefix": prefix, **({"from": since} if since else {})}
        try:
            _, a = self._ask(endpoint, "ListIdentifiers", params)
        except OaiError as e:
            if e.code != "noRecordsMatch":
                raise
            return 0, e.at
        if a.token is not None and a.total is None:
            raise TransportError(f"ListIdentifiers {prefix}: a list of several pages that states no "
                                 f"completeListSize: its end cannot be checked")
        return (a.total if a.total is not None else len(a.heads)), a.at

    # -- the Inventory

    def _runs(self) -> list[dict[str, Any]]:
        if self.corpus is None:
            return []
        out = [json.loads(p.read_bytes()) for p in sorted((self.corpus / ROOT).glob("*/run.json"))]
        for r in out:
            if tuple(r["prefixes"]) != self.prefixes or r["page_size"] != self.page_size:
                raise TransportError(f"{ROOT}/{r['run']}/run.json was made for {r['prefixes']} by "
                                     f"{r['page_size']}, and the source is now harvested otherwise")
        return out

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter: Any = None) -> list[RemoteFile]:
        """Every page of every run and each run's completion mark. A new run is
        opened when there is none, or when the last is complete and
        `update_every_s` old; nothing else is asked of the origin here."""
        runs = self._runs()
        last = runs[-1] if runs else None
        due = last is None or ((self.corpus / ROOT / last["run"] / "complete.json").is_file()
                               and self._clock() - _when(last["started"]) >= self.update_every_s)
        self._planned = None
        if due:
            since = None
            if last is not None:
                begun = datetime.fromtimestamp(_when(last["caught_up_to"]), timezone.utc)
                since = (begun - OVERLAP).strftime(_TIME)
            totals, started = {}, None
            for p in self.prefixes:
                totals[p], at = self._total(endpoint, p, since)
                started = started or at
            if last is None and not all(totals.values()):
                from .transport_https import ListingDeferred
                raise ListingDeferred(f"{spec.source_id}: the origin lists {totals}: an archive does not empty, "
                                      f"nothing is planned from it")
            self._planned = {"run": started.replace("-", "").replace(":", ""), "since": since,
                             "started": started, "caught_up_to": started, "prefixes": list(self.prefixes),
                             "page_size": self.page_size, "totals": totals}
            runs = [*runs, self._planned]
            self._notes.append(f"harvest {self._planned['run']}: "
                               + ", ".join(f"{n:,} {p}" for p, n in totals.items())
                               + (f" changed since {since}" if since else " records, the whole archive"))
        out: list[RemoteFile] = []
        for r in runs:
            out += [RemoteFile(rel_path=rel) for rel in self._pages_of(r)]
            out.append(RemoteFile(rel_path=f"{ROOT}/{r['run']}/complete.json"))
        return out

    def _pages_of(self, run: dict[str, Any]) -> Iterator[str]:
        for p in self.prefixes:
            for off in range(0, run["totals"][p], self.page_size):
                yield f"{ROOT}/{run['run']}/{p}/{off:08d}.xml.zst"

    def reports(self) -> list[str]:
        out, self._notes = self._notes, []
        return out

    # -- the UnitFetcher

    def prepare(self, files: list[RemoteFile], pending: list[RemoteFile], collection: Any,
                endpoint: Endpoint) -> list[str]:
        """The run this pass opened, written before its first page: a page's
        path names a run, and the next pass must find the same one."""
        if self._planned is not None:
            _land_json(self.corpus / ROOT / self._planned["run"] / "run.json", self._planned)
            self._planned = None
        return []

    def handles(self, remote: RemoteFile) -> bool:
        return bool(_PAGE.fullmatch(remote.rel_path) or _MARK.fullmatch(remote.rel_path))

    def sort_key(self, f: RemoteFile) -> tuple:
        """A run after the one before it; in it the two formats of an offset
        side by side, and its completion last."""
        m = _PAGE.fullmatch(f.rel_path)
        if m is None:
            return (f.rel_path.split("/")[1], 1, 0, "")
        return (m[1], 0, int(m[3]), m[2])

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        m = _PAGE.fullmatch(remote.rel_path)
        if m is None:
            return self._complete(endpoint, _MARK.fullmatch(remote.rel_path)[1], dest)
        run = json.loads((self.corpus / ROOT / m[1] / "run.json").read_bytes())
        return self._land_page(endpoint, m[2], int(m[3]), run["since"], remote.rel_path)

    def _land_page(self, endpoint: Endpoint, prefix: str, offset: int, since: str | None, rel: str,
                   *, news_only: bool = False) -> int:
        try:
            raw, a = self._page(endpoint, "ListRecords", prefix, offset, since)
        except OaiError as e:
            # THE LIST GREW SHORTER than it was when the run began, and this
            # page is past its end: the repository says so, and its count too.
            # The answer is landed as it came; it brings no record
            if e.code != "badResumptionToken" or self._total(endpoint, prefix, since)[0] > offset:
                raise
            raw, heads = _NO_RECORD, ()
        except _ServerFault as e:
            return self._by_name(endpoint, prefix, offset, since, rel, e)
        else:
            heads = a.heads
        ledger = Ledger(self.corpus)
        if news_only and ledger.holds(prefix, heads):
            return len(raw)
        _land(self.corpus / rel, _packed(raw))
        ledger.record(prefix, rel, heads)
        return len(raw)

    def _by_name(self, endpoint: Endpoint, prefix: str, offset: int, since: str | None, rel: str,
                 why: TransportError) -> int:
        """A page the origin cannot give (module docstring): each of its
        records by its name, then the page's place taken by an answer of none.
        A stop between two records keeps those landed."""
        raw, a = self._page(endpoint, "ListIdentifiers", prefix, offset, since)
        ledger, moved, unserved = Ledger(self.corpus), len(raw), []
        run = rel.split("/")[1]
        for ident in ledger.lacks(prefix, [h.identifier for h in a.heads if not h.deleted]):
            budget_stop()
            try:
                raw, one = self._record(endpoint, prefix, ident)
            except OaiError as e:
                if e.code != "idDoesNotExist":
                    raise
                unserved.append(ident)
                continue
            self._land_record(run, prefix, ident, raw, one)
            moved += len(raw)
        if unserved:
            _land_json((self.corpus / rel).with_name(f"{offset:08d}{UNSERVED}"),
                       {"identifiers": unserved, "at": _said(self._clock()), "page": str(why)[:300]})
        _land(self.corpus / rel, _packed(_NO_RECORD))
        ledger.record(prefix, rel, ())
        self._notes.append(f"{prefix} page {offset:,}: the origin answers it with an error; its records were asked "
                           f"for by name" + (f", and {len(unserved)} it lists do(es) not exist there: "
                                             f"{', '.join(unserved)[:300]}" if unserved else ""))
        return moved

    def _land_record(self, run: str, prefix: str, ident: str, raw: bytes, a: Answer) -> None:
        rel = f"{ROOT}/{run}/{prefix}/record/{hashlib.sha256(ident.encode()).hexdigest()[:32]}.xml.zst"
        _land(self.corpus / rel, _packed(raw))
        Ledger(self.corpus).record(prefix, rel, a.heads)

    def unserved(self) -> dict[str, list[str]]:
        """What the origin lists and says does not exist, for each format, less
        what has come since."""
        ledger, out = Ledger(self.corpus), {}
        for p in self.prefixes:
            ids = {i for f in (self.corpus / ROOT).glob(f"*/{p}/**/*{UNSERVED}")
                   for i in json.loads(f.read_bytes())["identifiers"]}
            out[p] = ledger.lacks(p, sorted(ids))
        return out

    # -- a run's completion

    def _complete(self, endpoint: Endpoint, run_id: str, dest: Path) -> int:
        """The last unit of a run (module docstring): the bytes it moved,
        `complete.json` written; `Waiting` where the run is not complete."""
        at = self.corpus / ROOT / run_id
        run = json.loads((at / "run.json").read_bytes())
        # the pages asked for beside this unit, still arriving: bounded, from
        # the last that landed
        lacking, moment = list(self._pages_of(run)), time.monotonic()
        while True:
            left = [rel for rel in lacking if not (self.corpus / rel).is_file()]
            if not left:
                break
            if len(left) < len(lacking):
                lacking, moment = left, time.monotonic()
            if time.monotonic() - moment >= IN_FLIGHT_S:
                raise Waiting(f"{run_id}: {len(left):,} page(s) to fetch first")
            budget_stop()
            time.sleep(0.5)
        ledger = Ledger(self.corpus)
        read_in(self.corpus, between=budget_stop)
        moved, walked = 0, False
        verified = self._last_verified()
        walk_due = verified is not None and self._clock() - _when(verified) >= self.walk_every_s
        for last in (False, True):
            moved += self._tail(endpoint, at, run)
            now = {p: self._total(endpoint, p, None)[0] for p in self.prefixes}
            held, unserved = ledger.counts(self.prefixes), self.unserved()
            whole = {p: held[p] + len(unserved[p]) for p in self.prefixes}
            if whole == now and (walked or not walk_due):
                verified = run["caught_up_to"]
                break
            if run["since"] and not walk_due and not walked and all(held[p] >= now[p] for p in now):
                # an update, and more held than listed: deletions, looked for
                # by the walk that `walk_every_s` brings
                break
            if last:
                raise self._unequal(run_id, held, now)
            self._notes.append(f"harvest {run_id}: held {_say(held)}, the origin lists {_say(now)}: its whole "
                               f"identifier list is walked" + (" (monthly)" if whole == now else ""))
            moved += self._walk(endpoint, at, ledger)
            walked = True
        if walked:
            ledger.walk_end()
        _land_json(dest, {"run": run_id, "held": held, "listed": now, "walked": walked,
                          "unserved": unserved,
                          "completed": _said(self._clock()), "caught_up_to": run["caught_up_to"],
                          "verified": verified,
                          "in_one_format_only": {p: ledger.only_in(p, o) for p in self.prefixes
                                                 for o in self.prefixes if o != p}})
        self._notes.append(f"harvest {run_id} complete: held {_say(held)}, the origin lists {_say(now)}"
                           + (f"; it lists and does not serve {_say({p: len(i) for p, i in unserved.items()})}"
                              if any(unserved.values()) else ""))
        return moved

    def _unequal(self, run_id: str, held: dict[str, int], now: dict[str, int]) -> Waiting:
        Ledger(self.corpus).walk_end()                   # what it said is not enough: walked anew
        why = f"harvest {run_id} stays open: held {_say(held)}, the origin lists {_say(now)}"
        self._notes.append(why)
        return Waiting(why)

    def _last_verified(self) -> str | None:
        """When the records held last equalled the origin's list, one for one."""
        said = [json.loads(p.read_bytes()).get("verified")
                for p in (self.corpus / ROOT).glob("*/complete.json")]
        return max((s for s in said if s), default=None)

    def _tail(self, endpoint: Endpoint, at: Path, run: dict[str, Any]) -> int:
        """What changed since the run began, or since its last tail."""
        since = (datetime.fromtimestamp(_when(run["caught_up_to"]), timezone.utc) - OVERLAP).strftime(_TIME)
        begun, jobs = None, []
        for p in self.prefixes:
            total, said = self._total(endpoint, p, since)
            begun = begun or said
            stamp = begun.replace("-", "").replace(":", "")
            jobs += [(p, off, f"{ROOT}/{at.name}/{p}/tail/{stamp}/{off:08d}.xml.zst")
                     for off in range(0, total, self.page_size)]
        moved = self._each(lambda j: self._land_page(endpoint, j[0], j[1], since, j[2], news_only=True), jobs)
        run["caught_up_to"] = begun
        _land_json(at / "run.json", run)
        return moved

    def _walk(self, endpoint: Endpoint, at: Path, ledger: Ledger) -> int:
        """The origin's whole identifier list, then each record it names that
        is not held, by `GetRecord`; and each held one it does not name, gone
        only where the origin says it does not exist. Resumed where a stopped
        pass left it."""
        totals = ledger.walk_begin(lambda: {p: self._total(endpoint, p, None)[0] for p in self.prefixes})
        # one list serves every format where the origin counts them the same
        lists = self.prefixes[:1] if len(set(totals.values())) == 1 else self.prefixes
        moved = 0
        for p in lists:
            have = ledger.walked(p)

            def one(off: int, p: str = p) -> int:
                try:
                    raw, a = self._page(endpoint, "ListIdentifiers", p, off, None)
                except OaiError as e:
                    if e.code != "badResumptionToken" or self._total(endpoint, p, None)[0] > off:
                        raise
                    ledger.walk_add(p, off, ())
                    return 0
                ledger.walk_add(p, off, [h.identifier for h in a.heads if not h.deleted])
                return len(raw)
            moved += self._each(one, [o for o in range(0, totals[p], self.page_size) if o not in have])
        for p in self.prefixes:
            src = p if p in lists else lists[0]
            missing = ledger.missing(p, src)
            if missing:
                self._notes.append(f"{len(missing):,} {p} record(s) no page brought, asked for one by one")

            def record(ident: str, p: str = p) -> int:
                try:
                    raw, a = self._record(endpoint, p, ident)
                except OaiError as e:
                    if e.code not in ("idDoesNotExist", "cannotDisseminateFormat"):
                        raise
                    return 0                             # gone since, or not in this format: the count decides
                self._land_record(at.name, p, ident, raw, a)
                return len(raw)
            moved += self._each(record, missing)
            self._forget_unlisted(p, set(missing))
            unlisted = ledger.unlisted(p, src)

            def exists(ident: str, p: str = p, src: str = src) -> int:
                try:
                    raw, a = self._record(endpoint, p, ident)
                except OaiError as e:
                    if e.code != "idDoesNotExist":
                        raise
                    ledger.gone(ident, _said(self._clock()))
                    return 0
                if a.heads[0].deleted:
                    ledger.gone(ident, a.heads[0].datestamp)
                else:
                    ledger.walk_add(src, None, [ident])  # there: the walk missed it, not the origin
                return len(raw)
            moved += self._each(exists, unlisted)
            if unlisted:
                left = len(ledger.unlisted(p, src))
                self._notes.append(f"{len(unlisted):,} held {p} record(s) not on the origin's list, each asked "
                                   f"for" + (f"; {left:,} undecided" if left else ""))
        return moved

    def _forget_unlisted(self, prefix: str, listed: set[str]) -> None:
        """An identifier not served, and no longer on the origin's list: it is
        not counted against the list again."""
        for f in (self.corpus / ROOT).glob(f"*/{prefix}/**/*{UNSERVED}"):
            said = json.loads(f.read_bytes())
            keep = [i for i in said["identifiers"] if i in listed]
            if keep != said["identifiers"]:
                _land_json(f, {**said, "identifiers": keep})

    def _record(self, endpoint: Endpoint, prefix: str, ident: str) -> tuple[bytes, Answer]:
        raw, a = self._ask(endpoint, "GetRecord", {"metadataPrefix": prefix, "identifier": ident})
        if len(a.heads) != 1 or a.heads[0].identifier != ident:
            raise TransportError(f"GetRecord {ident}: answered with {[h.identifier for h in a.heads][:3]}")
        return raw, a

    def _each(self, fn: Callable[[Any], int], jobs: list[Any]) -> int:
        """`fn` over `jobs`, as many at once as the origin's connections: the
        pages are all in by now, so nothing else asks it. The first failure
        ends it; what landed stands."""
        if not jobs:
            return 0
        et = self.spec.etiquette if self.spec is not None else None
        n = min(int(getattr(et, "connections", None) or getattr(et, "max_conns", 1) or 1), len(jobs))
        moved, left = 0, iter(jobs)
        running: set[Future[int]] = set()
        with ThreadPoolExecutor(max_workers=n, thread_name_prefix="oai-pmh") as pool:
            try:
                while True:
                    budget_stop()
                    while len(running) < 2 * n and (job := next(left, _NO_JOB)) is not _NO_JOB:
                        # the pass's stop, priority and endpoint are the context's
                        running.add(pool.submit(contextvars.copy_context().run, fn, job))
                    if not running:
                        return moved
                    done, running = wait(running, timeout=5.0, return_when=FIRST_COMPLETED)
                    moved += sum(f.result(timeout=0) for f in done)
            except BaseException:
                for f in running:
                    f.cancel()
                raise

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        """records-vs-origin: a record's `origin`, its identifier, asked for
        again in every format; the folder that holds them. Once a check."""
        moved, path = 0, Path(base)
        for prefix in self.prefixes:
            path = asked_again(base, prefix, locator)
            if path.is_file():
                continue
            try:
                raw, _a = self._record(spec.endpoints[0], prefix, locator)
            except OaiError as e:
                if e.code not in ("idDoesNotExist", "cannotDisseminateFormat"):
                    raise
                raise FileNotFoundError(f"{locator}: the origin has no {prefix} of it ({e.code})") from e
            _land(path, _packed(raw))
            moved += len(raw)
        return path.parent, moved


_NO_JOB = object()


class _CutShort(TransportError):
    """The answer stopped before its end: the connection's fault, asked again."""


class _ServerFault(TransportError):
    """The origin's own error, attempt after attempt: this question breaks it."""


#: what is landed for a page past the end of a list that grew shorter, and for
#: one whose records were asked for by name
_NO_RECORD = (b'<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords/></OAI-PMH>')


def _when(said: str) -> float:
    return datetime.strptime(said, _TIME).replace(tzinfo=timezone.utc).timestamp()


def _said(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime(_TIME)


def _say(counts: dict[str, int]) -> str:
    return ", ".join(f"{n:,} {p}" for p, n in counts.items())
