"""The Louvre's collections, listed and fetched: an Inventory and a UnitFetcher
(spec.py) for `LOUVRE_SPEC` (specs.py); docs/notes/origin-only-content.md,
docs/notes/louvre.md.

NO BULK. collections.louvre.fr offers its search results as a CSV export, and
its robots.txt bars it (`Disallow: /search/export`). Nothing else is offered
whole, so the LEGAL COLLECTIONS' bulk-first rule has nothing to apply to: the
records come one object at a time, from each object's own JSON.

THE LISTING IS THE SITEMAP (robots.txt: `Sitemap: …/sitemap.xml`), the
origin's own and only complete list: an index naming 26 parts
(media/sitemap/sitemap0..25.xml, ~25 MB each), each `<url>` an object's page
in French and in English, with its `<lastmod>`. Each part is asked with its
ETag (RFC 9110 §13.1.2, If-None-Match) and a 304 reuses the part as last
parsed; every part is still read IN FULL at least once a day (`FULL_READ_S`:
the ETag is Apache's size-and-mtime validator, which under the content rule
may decide only WHEN to read again; Architecture's review of #1323, B4).
Streamed (`xml.etree.ElementTree.iterparse`), every byte drawn from the
budget (invariant 5). One unit per ark (the French `<loc>` names it; the
English one is the same object).

THE LASTMOD IS NOT ENOUGH (Architecture's review of #1323, B1, measured
2026-12-11): every part was last written 12 Jan 2026, and an object listed at
2025-08-25 says `modified` 2026-08-11 in its JSON, whose route sends no ETag
and no Last-Modified. So the RemoteFile's `mtime` is `ask_by`: the later of
the `lastmod` and the start of the ark's current 30-day slot (the sitemap's
own `<changefreq>monthly</changefreq>`, sitemaps.org), the slots spread by an
offset hashed from the ark (~17k notices a day of ~520k). The engine's delta
gate then asks every held notice again at least once a month, and at once
when its `lastmod` moves; the bytes landed are judged by their digest (the
content rule). Objects added since 12 Jan 2026 are not listed: the listing
is the origin's own, nothing is probed (docs/notes/louvre.md).

A HELD NOTICE IS CURRENT (`held_is_current`, B3) unless the `ask_by` it was
fetched under — recorded in a corpus-side ledger (`FETCHED`), which survives
a re-create as `UNSERVED` does — differs from the listing's: `prepare` names
those revised, and the engine adopts the rest from disk, asking nothing.

A UNIT is the object's JSON, `https://collections.louvre.fr/ark:/53355/<ark>.json`
(~4 KB), kept WHOLE as served, at

    objects/<ark minus its last three digits>/<ark>.json

It must name its own ark (`arkId`), or it is the origin's episode, never
written. NO PICTURE is fetched here: the Louvre's pictures are ORIGIN-ONLY
(04 §4.4, `license.origin_only`), fetched by a node for itself by
`hold records fetch <c> --figures` into its own state, never into the corpus.

AN OBJECT THE SITEMAP LISTS AND THE JSON ROUTE ANSWERS 404 OR 410 FOR is a
`TransportError`, never a document error, recorded (`UNSERVED`, with the
`ask_by` it was listed under) and asked again only when that moves — its
`lastmod`, or its monthly slot — as the Met's unserved objects are asked again
only when its CSV moves.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from array import array
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import budget
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

SITE = "https://collections.louvre.fr"
INDEX = "sitemap.xml"
#: the Louvre's NAAN (ARK, ISO/IEC 23005 style identifiers: ark:/53355/<name>)
NAAN = "53355"
#: the statuses that say the origin does not have the object
GONE_STATUSES = (404, 410)
HTTP_TIMEOUT_S = 120
ATTEMPTS = 4
#: every held notice asked again at least this often: the sitemap's own
#: `<changefreq>monthly</changefreq>` (B1)
ASK_EVERY_S = 30 * 86400
#: a sitemap part read in full, whatever its ETag says, at least this often (B4)
FULL_READ_S = 86400

_SM = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_ARK = re.compile(r"^cl\d{9}$")
_LOC = re.compile(rf"^{re.escape(SITE)}/ark:/{NAAN}/(cl\d{{9}})$")
_PART = re.compile(rf"^{re.escape(SITE)}/(media/sitemap/sitemap\d+\.xml)$")
_UNIT = re.compile(r"^objects/(cl\d{6})/(cl\d{9})\.json$")


def unit_path(ark: str) -> str:
    """The object's JSON, relative to the corpus root."""
    if not _ARK.match(ark):
        raise ValueError(f"not a Louvre ark name: {ark!r}")
    return f"objects/{ark[:-3]}/{ark}.json"


def ark_of(rel_path: str) -> str | None:
    m = _UNIT.match(str(rel_path).partition("#")[0].strip("/"))
    if m is None or m.group(2)[:-3] != m.group(1):
        return None
    return m.group(2)


def remote_of(ark: str) -> str:
    return f"ark:/{NAAN}/{ark}.json"


def lastmod_seconds(text: str) -> int:
    """A sitemap `<lastmod>` (W3C Datetime: `2025-08-25T16:37:36+02:00`, or a
    date) as whole seconds since the epoch, the RemoteFile's `mtime`."""
    t = str(text).strip()
    if len(t) == 10:
        t += "T00:00:00+00:00"
    return int(datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp())


def ask_by(ark: str, lastmod: int, now: float) -> int:
    """The RemoteFile's `mtime` (module docstring, B1): the later of the
    object's `lastmod` and the start of its current slot of `ASK_EVERY_S`,
    the slots offset by a hash of the ark so the re-asks spread evenly. It
    moves once a slot, at the ark's own offset, and whenever `lastmod` does."""
    off = int.from_bytes(hashlib.blake2b(ark.encode(), digest_size=8).digest(), "big") % ASK_EVERY_S
    n = int(now)
    return max(int(lastmod), n - (n - off) % ASK_EVERY_S)


def parts_of(index: bytes) -> list[str]:
    """The sitemap index's parts, as paths under SITE, in its order; a
    `<loc>` outside media/sitemap/ is refused (the listing contract: what is
    listed is the origin's own)."""
    out: list[str] = []
    for loc in ET.fromstring(index).iter(f"{_SM}loc"):
        url = (loc.text or "").strip()
        m = _PART.match(url)
        if m is None:
            raise TransportError(f"louvre: the sitemap index names {url!r}, not one of its parts")
        if m.group(1) not in out:
            out.append(m.group(1))
    if not out:
        raise TransportError("louvre: the sitemap index names no part")
    return out


def objects_of(part: bytes) -> dict[str, int]:
    """`{ark: lastmod seconds}` of every object page a sitemap part lists,
    streamed. An object listed twice keeps its latest `lastmod`; a page that
    is not an object's (the home page, the search) is no unit; an object
    listed without a `lastmod` is refused — the gate needs it."""
    out: dict[str, int] = {}
    for _ev, el in ET.iterparse(io.BytesIO(part), events=("end",)):
        if el.tag != f"{_SM}url":
            continue
        loc = (el.findtext(f"{_SM}loc") or "").strip()
        m = _LOC.match(loc)
        if m is not None:
            lm = (el.findtext(f"{_SM}lastmod") or "").strip()
            if not lm:
                raise TransportError(f"louvre: {loc} is listed without a lastmod")
            s = lastmod_seconds(lm)
            out[m.group(1)] = max(s, out.get(m.group(1), s))
        el.clear()
    return out


def gone_status(e: BaseException) -> int | None:
    cause = e.__cause__
    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in GONE_STATUSES:
        return cause.response.status_code
    return None


#: THE OBJECTS THE JSON ROUTE SAYS IT DOES NOT SERVE: one JSON line per
#: answer — the ark, the status and the `lastmod` it was listed under —
#: appended by the fetching threads, rewritten only by `unserved`
UNSERVED = ".louvre-unserved.jsonl"


def read_unserved(corpus: Path) -> tuple[dict[str, dict], bool]:
    try:
        text = (corpus / UNSERVED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, False
    out: dict[str, dict] = {}
    torn = False
    for line in text.splitlines():
        try:
            entry = json.loads(line)
            out[str(entry["ark"])] = entry
        except (ValueError, KeyError, TypeError):
            torn = True
    return out, torn


@dataclass
class _Part:
    """A sitemap part as last parsed: its ETag, when it was last read in full,
    and its objects packed (`cl` + nine digits as an int; ~8 MB for all)."""
    etag: str
    read_at: float
    arks: array
    mods: array

    @classmethod
    def of(cls, etag: str, read_at: float, objects: dict[str, int]) -> "_Part":
        return cls(etag, read_at, array("q", (int(a[2:]) for a in objects)), array("q", objects.values()))

    def objects(self) -> dict[str, int]:
        return {f"cl{a:09d}": m for a, m in zip(self.arks, self.mods)}


class LouvreListing:
    """Every object the sitemap lists: the index, then each of its parts —
    the whole listing or a raise, never truncated. A part whose ETag has not
    moved is reused as last parsed (B4), read in full at least once a day."""

    def __init__(self, *, client_factory=None, clock=time.time) -> None:
        from app.rage import origin_client
        self._client_factory = client_factory or (
            lambda: contextlib.nullcontext(origin_client.client_for(SITE)))
        self._clock = clock
        self._reports: list[str] = []
        self._parts: dict[str, _Part] = {}
        self._parts_lock = threading.Lock()

    def _get(self, client, url: str, headers: dict | None = None):
        last = ""
        for _ in range(ATTEMPTS):
            try:
                r = client.get(url, headers=headers or {}, timeout=HTTP_TIMEOUT_S)
            except httpx.TransportError as e:
                last = f"{type(e).__name__}: {e}"
                continue
            budget.acquire_bytes(len(r.content))
            if r.status_code >= 500 or r.status_code == 429:
                last = f"{r.status_code}"
                ra = str(r.headers.get("Retry-After") or "")
                time.sleep(min(60.0, float(ra)) if ra.isdigit() else 5.0)   # RFC 9110 §10.2.3
                continue
            if r.status_code == 304 and headers:
                return r
            if r.status_code != 200:
                raise TransportError(f"louvre: {r.status_code} to {url}")
            return r
        raise TransportError(f"louvre: {url}: {last} after {ATTEMPTS} attempts")

    def _part(self, client, url: str) -> tuple[dict[str, int], bool]:
        """(the part's objects, whether it was read): asked with its ETag
        unless its last full read is a day old (`FULL_READ_S`)."""
        now = self._clock()
        with self._parts_lock:
            held = self._parts.get(url)
        ask_if = held is not None and held.etag and now - held.read_at < FULL_READ_S
        r = self._get(client, url, {"If-None-Match": held.etag} if ask_if else None)
        if r.status_code == 304:
            return held.objects(), False
        objects = objects_of(r.content)
        with self._parts_lock:
            self._parts[url] = _Part.of(str(r.headers.get("ETag") or ""), now, objects)
        return objects, True

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None):
        base = endpoint.url.rstrip("/")
        found: dict[str, int] = {}
        read = 0
        with self._client_factory() as client:
            parts = parts_of(self._get(client, f"{base}/{INDEX}").content)
            for p in parts:
                objects, was_read = self._part(client, f"{base}/{p}")
                read += was_read
                for ark, s in objects.items():
                    found[ark] = max(s, found.get(ark, s))
        now = self._clock()
        self._reports.append(f"listing: {len(found):,} objects in {len(parts)} sitemap part(s), "
                             f"{read} read, {len(parts) - read} unchanged (ETag)")
        return iter(RemoteFile(rel_path=unit_path(a), mtime=ask_by(a, found[a], now), remote=remote_of(a))
                    for a in sorted(found))

    def reports(self) -> list[str]:
        out, self._reports = self._reports, []
        return out


#: THE `ask_by` EACH HELD NOTICE WAS FETCHED UNDER (B3): one JSON line per
#: landing, appended after the notice is in place (a stop between the two
#: leaves a held notice with no line: asked again, never adopted stale);
#: compacted by `prepare`. In the corpus, so it survives a re-create.
FETCHED = ".louvre-fetched.jsonl"


def read_fetched(corpus: Path) -> tuple[dict[str, int], int]:
    """({ark: the `ask_by` it was last fetched under}, the ledger's lines)."""
    try:
        text = (corpus / FETCHED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, 0
    out: dict[str, int] = {}
    lines = 0
    for line in text.splitlines():
        lines += 1
        try:
            entry = json.loads(line)
            out[str(entry["ark"])] = int(entry["mtime"])
        except (ValueError, KeyError, TypeError):
            continue                     # a torn line: its notice is asked again
    return out, lines


class LouvreUnits:
    """One object: its JSON, landed whole and checked to name its own ark."""

    #: a held notice is current unless `prepare` names it revised (spec.
    #: UnitFetcher `held_is_current`; B3)
    held_is_current = True

    def __init__(self, transport=None) -> None:
        self._transport = transport
        self._lock = threading.Lock()

    def _t(self):
        if self._transport is None:
            from .transport_https import HttpsTransport
            self._transport = HttpsTransport()
        return self._transport

    def handles(self, remote: RemoteFile) -> bool:
        return ark_of(remote.rel_path) is not None

    def prepare(self, files: list[RemoteFile], pending: list[RemoteFile], collection,
                endpoint: Endpoint) -> list[str]:
        """The held notices whose recorded `ask_by` (`FETCHED`) is not the
        listing's — their `lastmod` or their slot moved — named revised: the
        engine fetches them and adopts every other held notice from disk."""
        corpus = Path(collection.corpus_dir)
        with self._lock:
            ledger, lines = read_fetched(corpus)
            if lines > 2 * len(ledger) + 1000:
                path = corpus / FETCHED
                tmp = path.with_name(path.name + ".tmp")
                try:
                    tmp.write_text("".join(json.dumps({"ark": a, "mtime": m}) + "\n"
                                           for a, m in ledger.items()), encoding="utf-8")
                    os.replace(tmp, path)
                except OSError:
                    # a full disk compacts nothing: the ledger as read answers (B5)
                    tmp.unlink(missing_ok=True)
        revised: list[str] = []
        for f in files:
            ark = ark_of(f.rel_path)
            if ark is None or ledger.get(ark) == f.mtime:
                continue
            if (corpus / f.rel_path).is_file():
                revised.append(f.rel_path)
        return revised

    def _record_fetched(self, corpus: Path, ark: str, mtime: int) -> None:
        line = json.dumps({"ark": ark, "mtime": int(mtime)})
        with self._lock, open(corpus / FETCHED, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def unserved(self, files: list[RemoteFile], collection) -> set[str]:
        """Of the pending units given, the objects the JSON route said it does
        not serve whose `lastmod` has not moved since: left out of the pass.
        An entry whose object has landed since, or whose `lastmod` moved, is
        dropped (asked again)."""
        corpus = Path(collection.corpus_dir)
        listed = {f.rel_path: f.mtime for f in files}
        with self._lock:
            ledger, torn = read_unserved(corpus)
            if not ledger and not torn:
                return set()
            keep: dict[str, dict] = {}
            for ark, entry in ledger.items():
                rel = unit_path(ark)
                if (corpus / rel).is_file():
                    continue                     # served since
                if rel in listed and listed[rel] != entry.get("lastmod"):
                    continue                     # its lastmod moved: asked again
                keep[ark] = entry
            if torn or len(keep) != len(ledger):
                path = corpus / UNSERVED
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text("".join(json.dumps(e) + "\n" for e in keep.values()), encoding="utf-8")
                os.replace(tmp, path)
        return {unit_path(a) for a in keep} & set(listed)

    def _record_unserved(self, corpus: Path, ark: str, status: int, lastmod: int | None) -> None:
        line = json.dumps({"ark": ark, "status": status, "lastmod": lastmod, "at": int(time.time())})
        with self._lock, open(corpus / UNSERVED, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        ark = ark_of(remote.rel_path)
        if ark is None:
            raise TransportError(f"louvre: {remote.rel_path}: not an object unit")
        at = str(dest)
        corpus = Path(at[:-len(remote.rel_path)]) if at.endswith(remote.rel_path) else None
        return self._unit(endpoint, ark, Path(dest), corpus=corpus, lastmod=remote.mtime)

    def _unit(self, endpoint: Endpoint, ark: str, dest: Path, *, corpus: Path | None = None,
              lastmod: int | None = None) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(dest.name + ".staged")
        try:
            moved = self._t().fetch_one(endpoint, RemoteFile(rel_path=unit_path(ark), remote=remote_of(ark)),
                                        staged, 0)
        except TransportError as e:
            status = gone_status(e)
            if status is not None and corpus is not None:
                self._record_unserved(corpus, ark, status, lastmod)
            raise
        try:
            obj = json.loads(staged.read_bytes())
        except ValueError as e:
            staged.unlink(missing_ok=True)
            raise TransportError(f"louvre: {ark}: the origin answered no JSON ({e})") from e
        if not isinstance(obj, dict) or obj.get("arkId") != ark:
            staged.unlink(missing_ok=True)
            raise TransportError(f"louvre: {ark}: the origin answered another object or a message")
        os.replace(staged, dest)          # whole or absent (invariant 2)
        if corpus is not None and lastmod is not None:
            self._record_fetched(corpus, ark, lastmod)       # after: a stop between asks again
        return moved

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        rel = str(locator).partition("#")[0].strip("/")
        ark = ark_of(rel)
        if ark is None:
            raise FileNotFoundError(f"{rel}: not a Louvre object unit (objects/clNNNNNN/<ark>.json)")
        out = base / rel
        if out.is_file():
            return out, 0
        for endpoint in spec.endpoints:
            try:
                return out, self._unit(endpoint, ark, out)
            except TransportError:
                continue
        raise FileNotFoundError(f"{rel}: no endpoint of {spec.source_id} served it")


def image_host(url: str) -> bool:
    """Whether a picture URL is the Louvre's own (its media cache)."""
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == urlsplit(SITE).netloc and p.path.startswith("/media/")


LISTING = LouvreListing()
UNITS = LouvreUnits()
