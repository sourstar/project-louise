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
offset hashed from the ark (~17k notices a day of ~520k). An object listed
WITHOUT a `lastmod`, or with one that is no W3C Datetime (sitemaps.org: the
element is optional), is listed all the same, asked by its slot alone
(`NO_LASTMOD`; München, 2026-12-12: cl020009666 refused the whole listing). The engine's delta
gate then asks every held notice again at least once a month, and at once
when its `lastmod` moves; the bytes landed are judged by their digest (the
content rule). Objects added since 12 Jan 2026 are not listed: the listing
is the origin's own, nothing is probed (docs/notes/louvre.md).

A HELD NOTICE IS CURRENT (`held_is_current`, B3) unless the `ask_by` it was
fetched under — recorded in a corpus-side ledger (`FETCHED`), which survives
a re-create as `UNSERVED` does — differs from the listing's: `prepare` names
those revised, and the engine adopts the rest from disk, asking nothing.

A UNIT IS THE MET'S (Architecture, 2026-12-11, the operator's choice A: "the
Louvre's pictures go onto THE MET'S TEMPLATE"): the object's JSON,
`https://collections.louvre.fr/ark:/53355/<ark>.json` (~4 KB), kept WHOLE as
served, and every ADMITTED picture it names, the Louvre's own bytes from its
media host — images first, the JSON last as the unit's completion mark,
through the Met's own loop (app/acquire/unit_images.py):

    objects/<ark minus its last three digits>/<ark>/object.json
    objects/<ark minus its last three digits>/<ark>/<the picture's own file name>

The JSON must name its own ark (`arkId`), or it is the origin's episode, never
written. A picture NOT ADMITTED (`picture_names`: the credit, the work out of
copyright, the media host) is never fetched; one over the CGU's medium
definition (`MAX_SIDE`, read from the picture's own header) is not kept
(`vet`); either is withheld in RAGE's mark, no figure entry, and the
record's `origin_gaps` "not-admitted" (09 §9.5). An answer that is no
picture is a lack, "unreadable", asked again. A picture the
Louvre answers 404 or 410 for is RAGE's degraded unit (app/rage/degraded.py),
judged against the notice's `ask_by`. The pictures are ORIGIN-ONLY (04 §4.4,
`license.origin_only`): held in this node's corpus and its figure containers
like the Met's, never published, seeded or served (app/rage/origin_only.py).

A NOTICE ASKED AGAIN (its `ask_by` moved) whose JSON is the one held keeps its
pictures: only those not held are asked. A JSON that changed is a REVISION,
its pictures fetched again and replaced in place (the JSON route serves the
current notice only: 06 §6.2 `origin_versions = "replaces"`).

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

from . import budget, unit_images
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

SITE = "https://collections.louvre.fr"
INDEX = "sitemap.xml"
#: the Louvre's NAAN (ARK, ISO/IEC 23005 style identifiers: ark:/53355/<name>)
NAAN = "53355"
#: the statuses that say the origin does not have the object
GONE_STATUSES = unit_images.GONE_STATUSES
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
#: the unit's completion mark, as the Met's (app/acquire/met.py `MARK`)
MARK = "object.json"
_UNIT = re.compile(r"^objects/(cl\d{6})/(cl\d{9})/object\.json$")


def unit_dir(ark: str) -> str:
    """The object's directory, relative to the corpus root."""
    if not _ARK.match(ark):
        raise ValueError(f"not a Louvre ark name: {ark!r}")
    return f"objects/{ark[:-3]}/{ark}"


def unit_path(ark: str) -> str:
    """The object's JSON, the unit's completion mark."""
    return f"{unit_dir(ark)}/{MARK}"


def ark_of(rel_path: str) -> str | None:
    m = _UNIT.match(str(rel_path).partition("#")[0].strip("/"))
    if m is None or m.group(2)[:-3] != m.group(1):
        return None
    return m.group(2)


def native_id_of(ark: str) -> str:
    """THE RECORD'S NATIVE ID: the ark's nine digits as an integer, as the
    Met's is its objectID. The platform reads every native id as an integer
    (the records build, the layers, the vector table's `book_id`); the ark
    was refused there, all 713 rows of the first demo build (München,
    2026-12-12). A bijection: every ark admitted is `cl` and nine digits
    (`_ARK`), and `ark_of_native` gives it back."""
    if not _ARK.match(ark):
        raise ValueError(f"{ark!r} is not a Louvre ark (cl and nine digits)")
    return str(int(ark[2:]))


def ark_of_native(native_id: str) -> str:
    """The ark a native id names (`native_id_of`'s inverse)."""
    n = int(native_id)
    if not 0 <= n <= 999_999_999 or str(n) != str(native_id):
        raise ValueError(f"{native_id!r} is not a Louvre native id")
    return f"cl{n:09d}"


def remote_of(ark: str) -> str:
    return f"ark:/{NAAN}/{ark}.json"


#: the `lastmod` of an object the sitemap lists without one, or with one that
#: does not read: it says nothing of WHEN the object changed, so `ask_by` is
#: its slot alone, and what lands is judged by its digest like every other
#: notice (the content rule). No real `lastmod` is the epoch.
NO_LASTMOD = 0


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
        from .transport_https import ListingDeferred     # an empty answer defers (LouvreListing.list)
        raise ListingDeferred("louvre: the sitemap index names no part; nothing is planned from it")
    return out


def objects_of(part: bytes) -> dict[str, int]:
    """`{ark: lastmod seconds}` of every object page a sitemap part lists,
    streamed. An object listed twice keeps its latest `lastmod`; a page that
    is not an object's (the home page, the search) is no unit; an object
    listed without a `lastmod`, or with one that does not read, is listed
    with `NO_LASTMOD` — one entry never refuses the listing."""
    out: dict[str, int] = {}
    for _ev, el in ET.iterparse(io.BytesIO(part), events=("end",)):
        if el.tag != f"{_SM}url":
            continue
        loc = (el.findtext(f"{_SM}loc") or "").strip()
        m = _LOC.match(loc)
        if m is not None:
            lm = (el.findtext(f"{_SM}lastmod") or "").strip()
            try:
                s = lastmod_seconds(lm) if lm else NO_LASTMOD
            except ValueError:
                s = NO_LASTMOD
            out[m.group(1)] = max(s, out.get(m.group(1), s))
        el.clear()
    return out


#: the one rule for "no such file" (app/acquire/unit_images.py)
gone_status = unit_images.gone_status


#: THE OBJECTS THE JSON ROUTE SAYS IT DOES NOT SERVE: one JSON line per
#: answer — the ark, the status and the `lastmod` it was listed under —
#: appended by the fetching threads, rewritten only by `unserved`
UNSERVED = ".louvre-unserved.jsonl"

#: How long a first "does not serve" leaves an object out before it is asked
#: once more; only a second answer a day or more later confirms it (the Met's
#: rule, app/acquire/met.py "one answer is not a verdict", 2026-12-16).
CONFIRM_S = 24 * 3600


def _leaves_out(entry: dict, now: float) -> bool:
    """A confirmed entry leaves its object out until its lastmod moves; a
    first answer for `CONFIRM_S`, then the object is asked once more."""
    if entry.get("confirmed"):
        return True
    return now - int(entry.get("first", entry.get("at", 0))) < CONFIRM_S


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
        if not found:
            # THE TEMPLATE'S RULE (met.py `MetListing.list`, München 2026-12-12):
            # a catalogue that lists no object is the origin's episode — the
            # pass is deferred and asked again, never planned on it
            from .transport_https import ListingDeferred
            raise ListingDeferred(f"louvre: the sitemap's {len(parts)} part(s) list no object; "
                                  f"the catalogue does not empty, nothing is planned from it")
        now = self._clock()
        bare = sum(1 for s in found.values() if s == NO_LASTMOD)
        self._reports.append(f"listing: {len(found):,} objects in {len(parts)} sitemap part(s), "
                             f"{read} read, {len(parts) - read} unchanged (ETag)"
                             + (f"; {bare:,} without a lastmod, asked by their monthly slot"
                                if bare else ""))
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

#: THE PICTURE RULE a ledger line was written under (`rule`; none = 1). Rule 2
#: (operator, 2026-12-17: every picture of the Louvre's host held for local
#: use): a notice fetched under rule 1 whose mark names a picture rule 1
#: withheld is named revised ONCE by `prepare`, so its pictures are asked
#: again; every other rule-1 line is rewritten as rule 2 — one look at its
#: mark per notice, never one per pass.
PICTURE_RULE = 2


def read_ledger(corpus: Path) -> tuple[dict[str, int], set[str], int]:
    """({ark: its `ask_by`}, the arks whose last line is under `PICTURE_RULE`,
    the ledger's lines)."""
    try:
        text = (corpus / FETCHED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, set(), 0
    out: dict[str, int] = {}
    ruled: set[str] = set()
    lines = 0
    for line in text.splitlines():
        lines += 1
        try:
            entry = json.loads(line)
            ark = str(entry["ark"])
            out[ark] = int(entry["mtime"])
            if int(entry.get("rule") or 1) >= PICTURE_RULE:
                ruled.add(ark)
            else:
                ruled.discard(ark)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue                     # a torn line: its notice is asked again
    return out, ruled, lines


def read_fetched(corpus: Path) -> tuple[dict[str, int], int]:
    """({ark: the `ask_by` it was last fetched under}, the ledger's lines)."""
    out, _ruled, lines = read_ledger(corpus)
    return out, lines


def _line(ark: str, mtime: int, ruled: bool) -> str:
    return json.dumps({"ark": ark, "mtime": int(mtime), **({"rule": PICTURE_RULE} if ruled else {})}) + "\n"


class LouvreUnits:
    """One object: its JSON, landed whole and checked to name its own ark."""

    #: a held notice is current unless `prepare` names it revised (spec.
    #: UnitFetcher `held_is_current`; B3)
    held_is_current = True

    def __init__(self, transport=None) -> None:
        self._transport = transport
        self._lock = threading.Lock()
        #: the ledger as `unserved` judged it, for a second answer to confirm a first
        self._first_no: dict[str, dict] = {}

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
            ledger, ruled, lines = read_ledger(corpus)
            if lines > 2 * len(ledger) + 1000:
                path = corpus / FETCHED
                tmp = path.with_name(path.name + ".tmp")
                try:
                    tmp.write_text("".join(_line(a, m, a in ruled) for a, m in ledger.items()),
                                   encoding="utf-8")
                    os.replace(tmp, path)
                except OSError:
                    # a full disk compacts nothing: the ledger as read answers (B5)
                    tmp.unlink(missing_ok=True)
        from app.rage import degraded
        revised: list[str] = []
        upgraded: list[str] = []
        for f in files:
            ark = ark_of(f.rel_path)
            if ark is None:
                continue
            held = corpus / f.rel_path
            if ledger.get(ark) == f.mtime:
                if ark in ruled or not held.is_file():
                    continue
                # PICTURE_RULE: once per notice fetched under rule 1
                if any(rule_withheld(d) for d in (degraded.read(held) or {}).get("withheld") or []):
                    revised.append(f.rel_path)
                else:
                    upgraded.append(_line(ark, f.mtime, True))
                continue
            if held.is_file():
                revised.append(f.rel_path)
        if upgraded:
            with self._lock, open(corpus / FETCHED, "a", encoding="utf-8") as fh:
                fh.write("".join(upgraded))
        return revised

    def _record_fetched(self, corpus: Path, ark: str, mtime: int) -> None:
        with self._lock, open(corpus / FETCHED, "a", encoding="utf-8") as fh:
            fh.write(_line(ark, mtime, True))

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
            self._first_no = dict(keep)
            if torn or len(keep) != len(ledger):
                path = corpus / UNSERVED
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text("".join(json.dumps(e) + "\n" for e in keep.values()), encoding="utf-8")
                os.replace(tmp, path)
        now = time.time()
        return {unit_path(a) for a, e in keep.items() if _leaves_out(e, now)} & set(listed)

    def _record_unserved(self, corpus: Path, ark: str, status: int, lastmod: int | None) -> None:
        now = int(time.time())
        before = self._first_no.get(ark)
        first = int(before.get("first", before.get("at", now))) if before else now
        line = json.dumps({"ark": ark, "status": status, "lastmod": lastmod, "at": now, "first": first,
                           "confirmed": bool(before) and now - first >= CONFIRM_S})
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
        # THE MET'S RULE (Q3): a held notice whose JSON is the one held keeps
        # its pictures, only those neither held nor withheld asked; a JSON
        # that changed is a REVISION, its pictures fetched again and the
        # admitted rule applied anew
        revision = dest.is_file() and not _same_bytes(staged, dest)
        pictures = picture_names(obj)
        landed = unit_images.land(
            self._t(), dest, staged, [(p.url, p.name) for p in pictures if p.admitted],
            endpoint_for=_endpoint_for, revision=revision, origin="the Louvre",
            origin_modified=lambda: str(lastmod) if lastmod is not None else None, moved=moved,
            withheld=[{"part": p.name, "url": p.url, "why": p.why} for p in pictures if not p.admitted],
            vet=vet, revisit=rule_withheld)
        if corpus is not None and lastmod is not None:
            self._record_fetched(corpus, ark, lastmod)       # after: a stop between asks again
        return landed.moved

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


def _endpoint_for(url: str) -> tuple[Endpoint, str]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise TransportError(f"louvre: not an https URL: {url!r}")
    path = parts.path.lstrip("/") + (f"?{parts.query}" if parts.query else "")
    return Endpoint(transport=Transport.HTTPS, url=f"https://{parts.netloc}"), path


def _same_bytes(a: Path, b: Path) -> bool:
    """Whether two small files hold the same bytes (a notice's JSON)."""
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


# -- THE PICTURES A NODE MAY HOLD: ADMITTED (default deny) ---------------------
# The one rule, applied by the unit that fetches (Architecture, Q4: "the
# admitted rule then has one caller"); a picture not admitted is never
# fetched, and is the record's origin_gaps "not-admitted" through RAGE's mark.

#: the Louvre's own photographs — credited to the Musée du Louvre, or to
#: GrandPalaisRmn FOR the Musée du Louvre, the year and the department or
#: photographer after them as stated. Never a credit naming ADAGP (its works
#: need its own authorisation, CGU 4.1.1.1), never another institution's (CGU
#: 4.1: its prior agreement), never an unknown credit (docs/notes/louvre.md)
ADMITTED = re.compile(
    r"^©\s*(?:\d{4}\s+)?(?:Musée du Louvre(?:\s*,\s*Dist\.\s*GrandPalaisRmn)?"
    r"|GrandPalaisRmn\s*\(musée du Louvre\))\s*(?:/.*)?$", re.IGNORECASE | re.DOTALL)

#: THE WORK OUT OF COPYRIGHT, AS THE NOTICE STATES IT (Architecture's review of
#: #1323, B2). CGU 4.1.1.2's free private use covers only "œuvres non protégées
#: au titre du droit d'auteur"; a protected work needs its rights holders'
#: authorisation whatever the photograph's credit (4.1.1.1). A picture is
#: admitted only where its credit is AND the notice shows the work free: every
#: `dateCreated` ends by WORK_MADE_BY, or every creator entry states a death
#: year by CREATOR_DIED_BY — 70 years post mortem (CPI L123-1) plus the 30 of
#: L123-10 ("mort pour la France"), with margin.
WORK_MADE_BY = 1850
CREATOR_DIED_BY = 1925
_YEAR = re.compile(r"(?<!\d)-?\d{1,4}(?!\d)")

#: the longest side a picture may have to be kept: CGU 4.1.1.2's free use is
#: of the site's "moyenne définition"; measured, the `large` renditions are
#: 1500 px on their long side and the `original` ones 539×768 to 1489×1154
#: (Architecture, 2026-12-11). Read from the picture's own header (`vet`)
MAX_SIDE = 1500


def _text(value) -> str:
    return " ".join(str(value or "").split())


def admitted(credit: str) -> bool:
    """Whether a picture with this credit may be held at all (`ADMITTED`)."""
    c = _text(credit)
    return bool(c) and "adagp" not in c.lower() and ADMITTED.match(c) is not None


def _death_year(creator: dict) -> int | None:
    """The latest year a creator entry's "date de mort" states, or None."""
    years: list[int] = []
    for d in creator.get("dates") or ():
        if isinstance(d, dict) and str(d.get("type") or "").strip().lower() == "date de mort":
            years += [int(y) for y in _YEAR.findall(str(d.get("date") or ""))]
    return max(years) if years else None


def out_of_copyright(obj: dict) -> bool:
    """Whether the notice itself shows the work out of copyright (above)."""
    made = [d for d in (obj.get("dateCreated") or ()) if isinstance(d, dict)]
    if made and all(isinstance(d.get("endYear"), int) and not isinstance(d.get("endYear"), bool)
                    and d["endYear"] <= WORK_MADE_BY for d in made):
        return True
    creators = [c for c in (obj.get("creator") or ()) if isinstance(c, dict)]
    if not creators:
        return False
    deaths = [_death_year(c) for c in creators]
    return all(y is not None and y <= CREATOR_DIED_BY for y in deaths)


@dataclass(frozen=True)
class Picture:
    """One picture the notice names: its URL, the file name it lands under,
    what the origin calls it ("image", "thumbnail": another size of the image
    before it), where it may not be held, why (`why` empty: admitted), and
    its `copyright` as the notice states it — the credit CGU 4.1.1 makes a
    condition of every use of the picture (docs/notes/louvre.md §2)."""
    url: str
    name: str
    role: str
    why: str = ""
    credit: str = ""

    @property
    def admitted(self) -> bool:
        return not self.why


def picture_names(obj: dict) -> list[Picture]:
    """Every picture the notice's `image` names, in the Louvre's `position`
    order — each one's `urlImage`, then its `urlThumbnail` — a URL named
    twice taken once, each under its own file name (the Met's `image_name`:
    a name taken gets its order in front). The one rule the unit lands them
    by and the plugin reads them by: their positions are the figures' seqs."""
    from .met import image_name
    # FOR LOCAL USE, EVERY PICTURE (operator, 2026-12-17, verbatim: "This is
    # my own system!!! The images are downloaded from the source for local
    # use only, this fucking show them!!!"): the credit and the work's
    # copyright no longer withhold a picture from this node. The figures stay
    # ORIGIN-ONLY (04 §4.4, app/rage/origin_only.py): held and shown here,
    # never published, seeded or served to a peer. `admitted` and
    # `out_of_copyright` are kept for what a share of them would have to ask.
    free = True
    images = [im for im in (obj.get("image") or []) if isinstance(im, dict)]
    images.sort(key=lambda im: (im.get("position") if isinstance(im.get("position"), int)
                                and not isinstance(im.get("position"), bool) else 1 << 30))
    taken: set[str] = set()
    out: list[Picture] = []
    for im in images:
        credit = _text(im.get("copyright"))
        for key, role in (("urlImage", "image"), ("urlThumbnail", "thumbnail")):
            url = str(im.get(key) or "").strip()
            if not url or any(p.url == url for p in out):
                continue
            why = ("not the Louvre's own media host" if not image_host(url)
                   else "a protected work: the notice does not show it out of copyright" if not free
                   else "")
            out.append(Picture(url=url, name=image_name(url, taken), role=role, why=why, credit=credit))
    return out


#: the words the admitted rule withheld a picture by before 2026-12-17: a
#: mark's part withheld for one of them is asked again (`rule_withheld`)
RULE_WITHHELD = ("the credit is outside the admitted list",
                 "a protected work: the notice does not show it out of copyright")


def rule_withheld(entry: dict) -> bool:
    """Whether a mark's withheld part was withheld by the credit or the
    work's copyright — no longer a reason to withhold (operator, 2026-12-17):
    asked again — rather than by `vet` (its size)."""
    return str(entry.get("why") or "") in RULE_WITHHELD


def vet(path: Path) -> str | None:
    """Why a landed picture is not kept under the written rule — over the
    CGU's medium definition (`MAX_SIDE`) — or None. Bytes whose header no
    reader here reads are no verdict of the rule: `unit_images.Unreadable`,
    a lack asked again (Architecture's review of #1329, B1). Pillow reads the
    header alone (`Image.open` is lazy)."""
    try:
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
    except Exception as e:   # noqa: BLE001 — any undecodable header is "not a picture"
        raise unit_images.Unreadable(f"not a picture this node reads: {type(e).__name__}") from e
    return f"over the site's medium size ({max(w, h)} px > {MAX_SIDE})" if max(w, h) > MAX_SIDE else None


LISTING = LouvreListing()
UNITS = LouvreUnits()
