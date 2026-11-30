"""The Met's Open Access, listed and fetched: an Inventory and a UnitFetcher
(spec.py) for `MET_SPEC` (specs.py), docs/notes/image-collections.md §8–§12.

THE BULK FIRST. The listing names the Open Access CSV (`MetObjects.csv`, the
Met's bulk, CC0) before any object, so a pass lands it first. Then one unit
per object the API lists (`/public/collection/v1/objects`, every id in one
answer): the object's API JSON, kept as served, and EVERY image file it
names — `primaryImage`, `additionalImages` and `primaryImageSmall` (the
operator, 2026-11-29: "We get all the source provides, it is NOT a matter of
choice") — the Met's own bytes from images.metmuseum.org. The JSON is the unit's COMPLETION MARK and lands last,
so a unit is held whole or not at all (invariant 2): an image already landed
is not fetched again, and a pass stopped between two images resumes there.

Corpus layout, relative to the corpus root:

    MetObjects.csv
    objects/<id // 1000, 4 digits>/<id>/object.json
    objects/<id // 1000, 4 digits>/<id>/<the image's own file name>

EVERY BYTE FROM THE BUDGET (invariant 5): the listing's answer through
`budget.acquire_bytes`, every file through `HttpsTransport.fetch_one`, which
draws per chunk. The Met asks for at most 80 requests a second; this spec
keeps to 4 connections and 0.05 s between request starts per endpoint
(`MET_SPEC.etiquette`, specs.py), at most 20 a second.

THE MET'S EDITS (operator, 2026-11-28, "Option 1"). The listing gives no size
or date per object, so the engine's delta gate alone would never fetch a held
object again. `MetUnits.prepare` runs before each pass:
- it lands the CURRENT CSV (the bulk, so first);
- it compares each object's row with the row in the CSV held before;
- it answers the held objects whose row changed, for the engine to re-fetch
  in this pass.

The row is compared whole (BLAKE2b-128 of its bytes), "Metadata Date"
included, so any edit the CSV shows is caught. An edit the CSV cannot show
(a new photograph under an unchanged record) is caught only where the Met
also moves the row's "Metadata Date".

A re-fetched object replaces its images in place, since the Met replaces in
place (invariant 11, "dropped where it replaces in place"):
- every image is fetched again, staged beside it, and replaces it;
- a file the new JSON no longer names is removed;
- the JSON lands last, as always.

A 5xx or a transport fault is a `TransportError` (the engine's deferral);
an object the API no longer serves (404) is a `TransportError` too, never a
document error: the listing that named it is older than the answer.

AN IMAGE THE JSON NAMES AND THE MET ANSWERS 404 OR 410 FOR (München,
2026-11-30: object 4839's `ad/original/7853.jpg`, retried every two hours
forever, each pass failed=1 and supervise-pass stopping the fetch) is the
ORIGIN'S FACT, not a failed pass. The unit completes: the JSON still states
the URL, and `absent.json` beside it records the URL, its status and when it
was asked (the plugin reads it, and the record says so as an issue). A held
image the Met now answers 404 for is kept (we never hold less than it gave).
A marker under `absent-images/` (one empty file per object, its mtime when
it was last asked) lets `prepare` re-ask such an object at most once every
`ABSENT_RECHECK_S`, without walking the corpus.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx

from . import budget
from .spec import AcquisitionSpec, Endpoint, RemoteFile, Transport, TransportError

API_URL = "https://collectionapi.metmuseum.org"
OBJECTS = "public/collection/v1/objects"
#: Git LFS's media host serves the CSV's bytes (github.com's blob page is HTML)
CSV_URL = "https://media.githubusercontent.com"
CSV_REMOTE = "media/metmuseum/openaccess/master/MetObjects.csv"
CSV_PATH = "MetObjects.csv"
IMAGES_HOST = "images.metmuseum.org"
MARK = "object.json"
#: beside a unit's JSON: the images it names that the Met answers 404/410 for
ABSENT = "absent.json"
#: under the corpus root: one empty marker per object with an absent image
ABSENT_DIR = "absent-images"
#: an absent image is asked again at most this often (a day)
ABSENT_RECHECK_S = 86400
#: the statuses that say the origin does not have the file
GONE_STATUSES = (404, 410)
HTTP_TIMEOUT_S = 60
ATTEMPTS = 4

_UNIT = re.compile(r"^objects/(\d{4})/(\d+)/object\.json$")


def unit_dir(object_id: int) -> str:
    """The object's directory, relative to the corpus root."""
    return f"objects/{int(object_id) // 1000:04d}/{int(object_id)}"


def unit_path(object_id: int) -> str:
    return f"{unit_dir(object_id)}/{MARK}"


def object_id_of(rel_path: str) -> int | None:
    m = _UNIT.match(str(rel_path).partition("#")[0].strip("/"))
    if m is None or int(m.group(2)) // 1000 != int(m.group(1)):
        return None
    return int(m.group(2))


#: the API's keys that name an image file, in the order the figures take
#: them: the primary image, the additional ones, then the primary image's
#: small rendition (the Met's web-large, ~600 px) LAST, so the full images
#: keep their positions whether the Met gives a small one or not
IMAGE_KEYS = ("primaryImage", "additionalImages", "primaryImageSmall")


def image_urls(obj: dict) -> list[str]:
    """Every image file the object names, in `IMAGE_KEYS`' order; empty
    strings dropped, a URL named twice taken once (one file on disk)."""
    out: list[str] = []
    for u in ([obj.get("primaryImage") or ""] + list(obj.get("additionalImages") or [])
              + [obj.get("primaryImageSmall") or ""]):
        u = str(u or "").strip()
        if u and u not in out:
            out.append(u)
    return out


def image_name(url: str, taken: set[str]) -> str:
    """The file name an image lands under: its own, from the URL's path;
    a name another image of the same object already took gets its order in
    front (`2-<name>`), so no file overwrites another."""
    name = PurePosixPath(urlsplit(url).path).name or "image"
    if name in (MARK, CSV_PATH, ABSENT) or name.startswith("."):
        name = f"_{name}"
    base, n = name, 1
    while name in taken:
        n += 1
        name = f"{n}-{base}"
    taken.add(name)
    return name


def small_rendition_index(obj: dict) -> int | None:
    """The position, among `image_urls(obj)`, of the primary image's small
    rendition (`primaryImageSmall`) — another size of a picture the object
    also gives whole — or None where the object names none, names it as its
    primary image too, or names NO primary image: then the small one is the
    only form of that picture, and is read like any other."""
    small = str(obj.get("primaryImageSmall") or "").strip()
    primary = str(obj.get("primaryImage") or "").strip()
    urls = image_urls(obj)
    if not small or not primary or small == primary or small not in urls:
        return None
    return urls.index(small)


def image_names(obj: dict) -> list[tuple[str, str]]:
    """`(url, file name)` of every image, in order — the one rule the fetcher
    lands them by and the plugin reads them by."""
    taken: set[str] = set()
    return [(u, image_name(u, taken)) for u in image_urls(obj)]


def gone_status(e: BaseException) -> int | None:
    """The status of a fetch the origin answered "no such file" (404, 410),
    from the `httpx.HTTPStatusError` the transport raised it from; None for
    any other fault (a 5xx, a timeout: the engine's deferral)."""
    cause = e.__cause__
    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in GONE_STATUSES:
        return cause.response.status_code
    return None


def absent_of(unit: Path) -> dict[str, dict]:
    """`{url: {"status", "asked"}}` of the images the Met did not serve, as
    recorded beside the unit's JSON; {} where none is (not opened: what parse
    opens, fetch must have read, tests/origin_coverage.py)."""
    side = Path(unit) / ABSENT
    if not side.is_file():
        return {}
    try:
        got = json.loads(side.read_bytes())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _endpoint_for(url: str) -> tuple[Endpoint, str]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise TransportError(f"met: not an https URL: {url!r}")
    path = parts.path.lstrip("/") + (f"?{parts.query}" if parts.query else "")
    return Endpoint(transport=Transport.HTTPS, url=f"https://{parts.netloc}"), path


def row_digests(path: Path) -> dict[int, bytes]:
    """Each object's CSV row, as BLAKE2b-128 of its fields, keyed by "Object
    ID". A row whose id is not an integer is skipped; it names no unit."""
    out: dict[int, bytes] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = csv.reader(fh)
        header = next(rows, None)
        if not header or "Object ID" not in header:
            raise TransportError(f"met: {path.name}: no \"Object ID\" column")
        at = header.index("Object ID")
        for row in rows:
            try:
                oid = int(row[at])
            except (ValueError, IndexError):
                continue
            out[oid] = hashlib.blake2b("\x1f".join(row).encode(), digest_size=16).digest()
    return out


class MetListing:
    """Every object id the API lists, in one answer, after the CSV — the
    whole listing or a raise, never truncated (the listing contract)."""

    def __init__(self, *, client_factory=None) -> None:
        # THE PROJECT'S USER-AGENT, as every other acquisition GET sends it
        # (transport_https._USER_AGENT): the Met's API sits behind Imperva,
        # which answers httpx's default "python-httpx/…" with 403 (München,
        # measured from the node 2026-11-30; this session the same day: the
        # project's string gets 200 from the API and the image host)
        from .transport_https import _USER_AGENT
        self._client_factory = client_factory or (
            lambda: httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True,
                                 headers={"Accept": "application/json", "User-Agent": _USER_AGENT}))
        self._reports: list[str] = []

    def list(self, endpoint: Endpoint, spec: AcquisitionSpec, profile_filter=None):
        base = endpoint.url.rstrip("/")
        last = ""
        with self._client_factory() as client:
            for _ in range(ATTEMPTS):
                try:
                    r = client.get(f"{base}/{OBJECTS}")
                except httpx.TransportError as e:
                    last = f"{type(e).__name__}: {e}"
                    continue
                budget.acquire_bytes(len(r.content))
                if r.status_code >= 500:
                    last = f"{r.status_code}"
                    continue
                if r.status_code != 200:
                    raise TransportError(f"met: {r.status_code} to {base}/{OBJECTS}: {r.text[:200]}")
                got = r.json()
                break
            else:
                raise TransportError(f"met: {base}/{OBJECTS}: {last} after {ATTEMPTS} attempts")
        ids = got.get("objectIDs") if isinstance(got, dict) else None
        total = got.get("total") if isinstance(got, dict) else None
        if not isinstance(ids, list) or (isinstance(total, int) and total != len(ids)):
            raise TransportError(f"met: the listing states {total!r} objects and gives "
                                 f"{len(ids) if isinstance(ids, list) else 'no list'}")
        out = [RemoteFile(rel_path=CSV_PATH, remote=CSV_REMOTE)]
        for oid in sorted({int(i) for i in ids}):
            out.append(RemoteFile(rel_path=unit_path(oid), remote=f"{OBJECTS}/{oid}"))
        self._reports.append(f"listing: the CSV and {len(out) - 1:,} objects")
        return iter(out)

    def reports(self) -> list[str]:
        out, self._reports = self._reports, []
        return out


class MetUnits:
    """One object, whole: its images first, its API JSON last."""

    def __init__(self, transport=None) -> None:
        self._transport = transport

    def _t(self):
        if self._transport is None:
            from .transport_https import HttpsTransport
            self._transport = HttpsTransport()
        return self._transport

    def handles(self, remote: RemoteFile) -> bool:
        return remote.rel_path == CSV_PATH or object_id_of(remote.rel_path) is not None

    def prepare(self, files: list[RemoteFile], pending: list[RemoteFile], collection,
                endpoint: Endpoint) -> list[str]:
        """The bulk first, then the Met's edits (module docstring): the
        current CSV is landed, and each held object whose CSV row changed is
        answered for the engine to re-fetch in this pass."""
        corpus = Path(collection.corpus_dir)
        held = corpus / CSV_PATH
        nxt = corpus / (CSV_PATH + ".next")
        self._csv_landed = None
        self._land_csv(nxt)
        before = row_digests(held) if held.is_file() else {}
        after = row_digests(nxt)
        os.replace(nxt, held)
        self._csv_landed = held        # this pass's CSV fetch moves nothing more
        waiting = {f.rel_path for f in pending}
        listed = {f.rel_path for f in files}
        revised = []
        for oid, digest in after.items():
            rel = unit_path(oid)
            if (oid in before and before[oid] != digest and rel in listed and rel not in waiting
                    and (corpus / rel).is_file()):
                revised.append(rel)
        # an object with an image the Met did not serve, asked again once a day
        taken = set(revised)
        now = time.time()
        for marker in sorted((corpus / ABSENT_DIR).iterdir()) if (corpus / ABSENT_DIR).is_dir() else ():
            if not marker.name.isdigit():
                continue
            rel = unit_path(int(marker.name))
            try:
                due = now - marker.stat().st_mtime >= ABSENT_RECHECK_S
            except OSError:
                continue
            if (due and rel in listed and rel not in waiting and rel not in taken
                    and (corpus / rel).is_file()):
                revised.append(rel)
        return revised

    def _land_csv(self, dest: Path) -> int:
        csv_ep = Endpoint(transport=Transport.HTTPS, url=CSV_URL)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return self._t().fetch_one(csv_ep, RemoteFile(rel_path=CSV_PATH, remote=CSV_REMOTE), dest, 0)

    def fetch(self, endpoint: Endpoint, remote: RemoteFile, dest: Path) -> int:
        if remote.rel_path == CSV_PATH:
            if getattr(self, "_csv_landed", None) is not None and Path(dest) == self._csv_landed \
                    and Path(dest).is_file():
                return 0                # landed by prepare in this pass
            return self._land_csv(dest)
        oid = object_id_of(remote.rel_path)
        if oid is None:
            raise TransportError(f"met: {remote.rel_path}: not an object unit")
        return self._unit(endpoint, oid, dest)

    def _unit(self, endpoint: Endpoint, oid: int, dest: Path) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(dest.name + ".staged")
        moved = self._t().fetch_one(endpoint, RemoteFile(rel_path=unit_path(oid), remote=f"{OBJECTS}/{oid}"),
                                    staged, 0)
        try:
            obj = json.loads(staged.read_bytes())
        except ValueError as e:
            staged.unlink(missing_ok=True)
            raise TransportError(f"met: object {oid}: the API answered no JSON ({e})") from e
        if not isinstance(obj, dict) or int(obj.get("objectID") or -1) != oid:
            staged.unlink(missing_ok=True)
            raise TransportError(f"met: object {oid}: the API answered another object or a message")
        # a held object (its mark there) is a REVISION: its images are fetched
        # again and replace the held ones; otherwise a stopped pass resumes
        revision = dest.is_file()
        names = image_names(obj)
        absent: dict[str, dict] = {}
        for url, name in names:
            target = dest.parent / name
            if target.is_file() and not revision:   # landed by an earlier, stopped pass
                continue
            ep, path = _endpoint_for(url)
            into = target.with_name(target.name + ".staged") if revision else target
            try:
                moved += self._t().fetch_one(ep, RemoteFile(rel_path=name, remote=path), into, 0)
            except TransportError as e:
                status = gone_status(e)
                if status is None:
                    raise                          # the origin's episode: deferred, as before
                into.unlink(missing_ok=True)
                if not target.is_file():           # a held image is kept: never less than it gave
                    absent[url] = {"status": status,
                                   "asked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        self._record_absent(dest, oid, absent)
        if revision:
            for _, name in names:
                if (dest.parent / (name + ".staged")).is_file():
                    os.replace(dest.parent / (name + ".staged"), dest.parent / name)
            keep = {name for _, name in names} | {MARK, staged.name, ABSENT}
            for p in dest.parent.iterdir():
                if p.is_file() and p.name not in keep:
                    p.unlink()            # an image the Met no longer names: replaced in place
        os.replace(staged, dest)          # the completion mark, last
        return moved

    @staticmethod
    def _record_absent(dest: Path, oid: int, absent: dict[str, dict]) -> None:
        """`absent.json` beside the unit and its marker under the corpus root,
        written before the JSON lands (the mark, last); both removed when the
        Met serves every image again. A marker always touched: asked now."""
        side = dest.parent / ABSENT
        marker = dest.parents[3] / ABSENT_DIR / str(oid)
        if absent:
            tmp = side.with_name(ABSENT + ".staged")
            tmp.write_text(json.dumps(absent, sort_keys=True, indent=1), encoding="utf-8")
            os.replace(tmp, side)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
            os.utime(marker)
        else:
            side.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)

    def refetch(self, spec: AcquisitionSpec, locator: str, base: Path, *,
                parser: int | None = None) -> tuple[Path, int]:
        rel = str(locator).partition("#")[0].strip("/")
        oid = object_id_of(rel)
        if oid is None:
            raise FileNotFoundError(f"{rel}: not a Met object unit (objects/NNNN/<id>/object.json)")
        out = base / rel
        if out.is_file():
            return out, 0
        for endpoint in spec.endpoints:
            try:
                return out, self._unit(endpoint, oid, out)
            except TransportError:
                continue
        raise FileNotFoundError(f"{rel}: no endpoint of {spec.source_id} served it")


LISTING = MetListing()
UNITS = MetUnits()
