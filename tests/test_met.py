"""The Met's Open Access plugin (app/plugins/met, app/acquire/met.py;
docs/notes/image-collections.md §8–§12). No network: the fixtures are three
real API answers (2026-11-28) and tiny stand-in images under their names."""
import hashlib
import itertools
import json
import os
import shutil
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.engines import collections as collections_mod
from app.acquire import met as acquire_met
from app.acquire.spec import Endpoint, RemoteFile, Transport, TransportError
from app.acquire.specs import ACQUIRE_REGISTRY
from app.plugins.base import DiscoverState, LicenseClass
from app.plugins.met import SOURCE
from app.plugins.met import source as met_source

CORPUS = Path(__file__).parent / "fixtures" / "met" / "corpus"


def _docs(root=CORPUS):
    return {int(r.native_id): r for r in SOURCE.discover(DiscoverState(corpus_root=root))}


def _parse(oid, root=CORPUS):
    return SOURCE.parse(SOURCE.fetch(_docs(root)[oid]))


def test_registered_as_plugin_and_acquisition_spec():
    assert collections_mod.PLUGIN_REGISTRY["met"] is SOURCE
    spec = ACQUIRE_REGISTRY["met"]
    assert spec.source_id == "met" and spec.license_class is LicenseClass.GREEN
    assert spec.inventory is acquire_met.LISTING and spec.unit_fetcher is acquire_met.UNITS
    # the Met asks for at most 80 requests a second: the rate FOUND (AIMD) never
    # passes it, and the transfer manager paces every start on the endpoint,
    # whatever the connections (app/acquire/aimd.py)
    assert spec.etiquette.aimd_max_rps <= 80 and spec.etiquette.aimd_start_rps <= 4


def test_discover_every_landed_object_in_id_order():
    refs = list(SOURCE.discover(DiscoverState(corpus_root=CORPUS)))
    assert [r.native_id for r in refs] == ["1", "45734", "436535"]
    assert all(r.locator.endswith("/object.json") and r.error is None for r in refs)


def test_discover_skips_a_unit_whose_json_has_not_landed(tmp_path):
    shutil.copytree(CORPUS, tmp_path / "c")
    (tmp_path / "c/objects/0045/45734/object.json").rename(tmp_path / "c/objects/0045/45734/object.json.staged")
    assert sorted(_docs(tmp_path / "c")) == [1, 436535]


def test_uid_native_id_and_origin_hash_over_the_json_as_served():
    doc = _parse(436535)
    data = (CORPUS / "objects/0436/436535/object.json").read_bytes()
    assert doc.uid == "met:436535"
    assert doc.raw_hash == hashlib.blake2b(data, digest_size=16).hexdigest()


def test_record_fields_from_the_mets_own_json():
    doc = _parse(436535)
    obj = json.loads((CORPUS / "objects/0436/436535/object.json").read_bytes())
    assert doc.title == "Wheat Field with Cypresses"
    assert doc.creators == ["Vincent van Gogh"]
    assert doc.date == "1889"
    assert doc.language == "und"
    assert doc.subjects == [t["term"] for t in obj["tags"]]
    assert doc.keys == []
    # every key the API gives is kept, the mapped ones too (invariant 11)
    assert set(doc.extra) == set(met_source.EXTRA_KEYS)
    for k in met_source.API_KEYS:
        assert doc.extra[k] == obj.get(k)
    assert doc.extra["unlisted"] == {}
    assert doc.extra["isPublicDomain"] is True and "rightsAndReproduction" in doc.extra
    [(heading, text)] = doc.sections
    assert heading == "" and text.startswith("Wheat Field with Cypresses\n")
    assert "Artist: Vincent van Gogh" in text and "\r" not in text
    assert all(line == line.rstrip() for line in text.split("\n"))


def test_figures_in_the_jsons_order_named_by_sha256():
    doc = _parse(436535)
    obj = json.loads((CORPUS / "objects/0436/436535/object.json").read_bytes())
    names = [n for _u, n in acquire_met.image_names(obj)]
    # every image the Met names: the primary, the additional ones, the small one LAST
    assert len(names) == 1 + len(obj["additionalImages"]) + 1 == 6
    assert names[-1] == "2-" + names[0] and "web-large" in acquire_met.image_urls(obj)[-1]
    assert [f.href for f in doc.figures] == names
    assert [f.seq for f in doc.figures] == list(range(6))
    for f in doc.figures:
        data = (CORPUS / "objects/0436/436535" / f.href).read_bytes()
        assert f.sha256 == hashlib.sha256(data).hexdigest() and f.bytes == len(data)
        assert f.media_type == "image/jpeg" and f.carried and f.caption == ""
    got = SOURCE.read_figures(Path(_docs()[436535].locator), 436535, {f.sha256: f.href for f in doc.figures})
    assert set(got) == {f.sha256 for f in doc.figures}


def test_not_public_domain_object_has_no_images_and_keeps_its_rights():
    doc = _parse(1)
    assert doc.figures == [] and doc.extra["isPublicDomain"] is False
    assert doc.extra["primaryImage"] == "" and doc.extra["additionalImages"] == []
    assert "measurements" in doc.extra and "rightsAndReproduction" in doc.extra
    assert doc.title == "One-dollar Liberty Head Coin"


def test_parse_is_deterministic():
    a, b = _parse(45734), _parse(45734)
    assert a == b


def test_an_image_the_json_names_and_the_unit_lacks_is_refused(tmp_path):
    shutil.copytree(CORPUS, tmp_path / "c")
    (tmp_path / "c/objects/0045/45734/DP251120.jpg").unlink()
    from app.plugins.base import UnindexableDocument
    with pytest.raises(UnindexableDocument, match="DP251120.jpg"):
        _parse(45734, tmp_path / "c")


def test_parse_reads_only_what_fetch_read_and_an_image_moves_the_signature(tmp_path):
    """tests/origin_coverage.py: the figures are read from the unit's images,
    so fetch reads them too and the unit's signature covers them."""
    from tests.origin_coverage import assert_covered
    root = tmp_path / "c"
    shutil.copytree(CORPUS, root)
    for ref in _docs(root).values():
        assert_covered(SOURCE, ref, root)


def test_a_key_the_api_adds_is_kept_and_said(tmp_path):
    shutil.copytree(CORPUS, tmp_path / "c")
    p = tmp_path / "c/objects/0000/1/object.json"
    obj = json.loads(p.read_bytes())
    obj["newField"] = "x"
    p.write_text(json.dumps(obj))
    doc = _parse(1, tmp_path / "c")
    assert doc.extra["unlisted"] == {"newField": "x"}
    assert [i.code for i in doc.issues] == ["unlisted-field"]


def test_a_bce_date_is_no_yyyy():
    assert met_source.date_of({"objectBeginDate": -1000}) is None
    assert met_source.date_of({"objectBeginDate": 33}) == "0033"


def test_image_names_are_unique_within_an_object():
    obj = {"primaryImage": "https://images.metmuseum.org/a/original/x.jpg",
           "additionalImages": ["https://images.metmuseum.org/b/original/x.jpg",
                                "https://images.metmuseum.org/a/original/x.jpg", ""]}
    assert [n for _u, n in acquire_met.image_names(obj)] == ["x.jpg", "2-x.jpg"]


# -- the acquisition ---------------------------------------------------------

class _Resp:
    def __init__(self, status, body):
        self.status_code, self.content = status, json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        return json.loads(self.content)


class _Client:
    def __init__(self, answers):
        self.answers, self.urls = list(answers), []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, **kw):
        self.urls.append(url)
        return self.answers.pop(0)


def test_listing_names_the_csv_first_then_every_object(monkeypatch):
    drawn = []
    monkeypatch.setattr(acquire_met.budget, "acquire_bytes", drawn.append)
    client = _Client([_Resp(503, {}), _Resp(200, {"total": 3, "objectIDs": [436535, 1, 45734]})])
    listing = acquire_met.MetListing(client_factory=lambda: client)
    ep = Endpoint(transport=Transport.HTTPS, url=acquire_met.API_URL)
    got = list(listing.list(ep, ACQUIRE_REGISTRY["met"], None))
    assert got[0].rel_path == "MetObjects.csv"
    assert [r.rel_path for r in got[1:]] == ["objects/0000/1/object.json", "objects/0045/45734/object.json",
                                             "objects/0436/436535/object.json"]
    assert sum(drawn) == sum(len(r.content) for r in [_Resp(503, {}), _Resp(200, {"total": 3, "objectIDs": [436535, 1, 45734]})])


def test_listing_never_truncates(monkeypatch):
    monkeypatch.setattr(acquire_met.budget, "acquire_bytes", lambda n: None)
    client = _Client([_Resp(200, {"total": 4, "objectIDs": [1, 2]})])
    with pytest.raises(TransportError, match="states 4"):
        list(acquire_met.MetListing(client_factory=lambda: client).list(
            Endpoint(transport=Transport.HTTPS, url=acquire_met.API_URL), ACQUIRE_REGISTRY["met"], None))


def test_a_listing_that_cannot_be_the_catalogue_defers_the_pass(monkeypatch):
    """München, 2026-12-12 00:57:50Z: a 200 with `total` 0 and an empty
    `objectIDs` passed `total == len(ids)`, and the pass planned "1 listed —
    0 to fetch" with 280k objects still to fetch. An empty answer, one that
    contradicts its own total, or one with no list is the ORIGIN'S EPISODE:
    deferred (an httpx.TransportError, which the worker asks again on its
    backoff), never planned on, never "failed"."""
    import threading
    from dataclasses import replace

    import httpx

    from app.node import worker_acquire
    from app.acquire import engine, mirrors
    from app.acquire.transport_https import ListingDeferred
    from app.transfer.bucket import Priority
    monkeypatch.setattr(acquire_met.budget, "acquire_bytes", lambda n: None)
    ep = Endpoint(transport=Transport.HTTPS, url=acquire_met.API_URL)
    for body in ({"total": 0, "objectIDs": []}, {"objectIDs": []},
                 {"total": 4, "objectIDs": [1, 2]}, {"total": 0, "objectIDs": None}):
        client = _Client([_Resp(200, body)])
        with pytest.raises(ListingDeferred) as got:
            list(acquire_met.MetListing(client_factory=lambda: client).list(ep, ACQUIRE_REGISTRY["met"], None))
        assert isinstance(got.value, httpx.TransportError) and worker_acquire._origins_episode(got.value), body
    # through the pass's own listing (a stop: the refusal rule is read): the
    # same deferral reaches the worker, nothing is listed
    client = _Client([_Resp(200, {"total": 0, "objectIDs": []})])
    spec = replace(ACQUIRE_REGISTRY["met"], inventory=acquire_met.MetListing(client_factory=lambda: client))
    try:
        with pytest.raises(ListingDeferred, match="no object"):
            engine._list_and_filter(spec, next(iter(spec.profiles)), endpoints=[ep], stop=threading.Event(),
                                    priority=Priority.BACKFILL)
    finally:
        mirrors.reset_down_state()


class _Transport:
    """Serves the fixture's bytes by URL path, as HttpsTransport.fetch_one would."""

    def __init__(self, fail_on=None):
        self.calls, self.fail_on = [], fail_on

    def fetch_one(self, endpoint, remote, dest, resume_from):
        url = f"{endpoint.url}/{remote.remote}"
        self.calls.append(url)
        if self.fail_on and self.fail_on in url:
            raise TransportError(f"{url}: ReadTimeout")
        if url.startswith(acquire_met.API_URL):
            oid = int(url.rsplit("/", 1)[1])
            data = (CORPUS / acquire_met.unit_path(oid)).read_bytes()
        else:
            # the small rendition shares its original's name; it lands as `2-<name>`
            name = Path(remote.remote).name
            if "/web-large/" in remote.remote:
                name = f"2-{name}"
            data = next(CORPUS.glob(f"objects/*/*/{name}")).read_bytes()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data)

    def fetch_if_changed(self, endpoint, remote, dest, etag):
        return self.fetch_one(endpoint, remote, dest, 0), None


def test_a_unit_lands_its_images_then_its_json_last(tmp_path):
    t = _Transport()
    units = acquire_met.MetUnits(transport=t)
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    remote = RemoteFile(rel_path=acquire_met.unit_path(436535), remote="public/collection/v1/objects/436535")
    assert units.handles(remote)
    dest = tmp_path / remote.rel_path
    moved = units.fetch(ep, remote, dest)
    unit = CORPUS / "objects/0436/436535"
    assert sorted(p.name for p in dest.parent.iterdir()) == sorted(p.name for p in unit.iterdir())
    assert moved == sum(p.stat().st_size for p in unit.iterdir())
    assert t.calls[0].startswith(acquire_met.API_URL) and all("images.metmuseum.org" in c for c in t.calls[1:])
    assert dest.read_bytes() == (unit / "object.json").read_bytes()


def test_a_units_images_are_fetched_one_after_another_in_the_jsons_order(tmp_path):
    """12-01's logic, restored (the operator, 2026-12-05: "Restore the logic
    proven to work"): one image GET at a time in a unit, on the caller's own
    thread, in the order the JSON names them; 4 images at once a unit gained
    nothing (0.33 objects a second, the API's 0.5 bounding it)."""
    import threading

    class _Watched(_Transport):
        def __init__(self):
            super().__init__()
            self.at_once, self.most, self.threads = 0, 0, set()

        def fetch_one(self, endpoint, remote, dest, resume_from):
            self.at_once += 1
            self.most = max(self.most, self.at_once)
            self.threads.add(threading.get_ident())
            try:
                return super().fetch_one(endpoint, remote, dest, resume_from)
            finally:
                self.at_once -= 1

    t = _Watched()
    units = acquire_met.MetUnits(transport=t)
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    remote = RemoteFile(rel_path=acquire_met.unit_path(436535), remote="public/collection/v1/objects/436535")
    units.fetch(ep, remote, tmp_path / remote.rel_path)
    obj = json.loads((CORPUS / "objects/0436/436535/object.json").read_bytes())
    asked = [c.split("images.metmuseum.org", 1)[1] for c in t.calls[1:]]
    named = [urlsplit(url).path for url, _ in acquire_met.image_names(obj)]
    assert len(named) > 1 and asked == named, "every image, in the JSON's order"
    assert t.most == 1 and t.threads == {threading.get_ident()}, "one at a time, on the unit's own thread"
    assert not hasattr(acquire_met, "IMAGES_IN_FLIGHT") and not hasattr(acquire_met, "IMAGE_CONNECTIONS")


def test_a_stopped_unit_resumes_without_its_json_and_without_refetching(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    remote = RemoteFile(rel_path=acquire_met.unit_path(45734), remote="public/collection/v1/objects/45734")
    dest = tmp_path / remote.rel_path
    with pytest.raises(TransportError):
        acquire_met.MetUnits(transport=_Transport(fail_on="DP251120")).fetch(ep, remote, dest)
    assert not dest.exists()                     # no completion mark: discover does not see it
    t = _Transport()
    acquire_met.MetUnits(transport=t).fetch(ep, remote, dest)
    assert dest.is_file()
    # landed before the stop: the two originals are not asked again
    assert not any("original/DP251139" in c or "original/DP251138" in c for c in t.calls)
    assert any("web-large/DP251139" in c for c in t.calls), "the small one, after the stop, is taken"


def test_the_csv_is_fetched_from_the_lfs_host(tmp_path):
    t = _Transport()

    def csv(endpoint, remote, dest, resume_from):
        t.calls.append(f"{endpoint.url}/{remote.remote}")
        dest.write_bytes(b"x")
        return 1
    t.fetch_one = csv
    units = acquire_met.MetUnits(transport=t)
    units.fetch(ACQUIRE_REGISTRY["met"].endpoints[0], RemoteFile(rel_path="MetObjects.csv"), tmp_path / "MetObjects.csv")
    assert t.calls == [f"{acquire_met.CSV_URL}/{acquire_met.CSV_REMOTE}"]


# THE MET'S EDITS (operator, 2026-11-28, "Option 1"): the CSV's rows, compared
# pass to pass, say which held objects the Met changed

_HEADER = "Object Number,Object ID,Title,Metadata Date\n"


class _Collection:
    def __init__(self, corpus_dir):
        self.corpus_dir = corpus_dir


#: the simulated clock of the CSV's landings (below)
_LANDINGS = itertools.count(1)


def _csv_transport(rows: str):
    t = _Transport()
    inner = t.fetch_one

    def fetch_one(endpoint, remote, dest, resume_from):
        if remote.remote == acquire_met.CSV_REMOTE:
            t.calls.append(f"{endpoint.url}/{remote.remote}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(_HEADER + rows, encoding="utf-8")
            # A CSV LANDS AT ITS OWN TIME (2026-12-07, the staging of 7bae1059):
            # the held CSV's identity is its size and mtime, and the Met's CSV
            # lands at most once a day. Two same-size CSVs written here within
            # one tick of a coarse file clock (Docker Desktop's kernel) were one
            # identity, and the moved row was never judged. Each landing is a
            # second after the one before, as a day after is in the field
            stamp = time.time_ns() + next(_LANDINGS) * 1_000_000_000
            os.utime(dest, ns=(stamp, stamp))
            return len(_HEADER + rows)
        return inner(endpoint, remote, dest, resume_from)
    t.fetch_one = fetch_one
    return t


class _Csv:
    """The CSV's host, as HttpsTransport.fetch_if_changed meets it: the
    current rows under an ETag, a 304 to that ETag sent back."""

    def __init__(self, rows: str, etag: str):
        self.rows, self.etag, self.sent = rows, etag, []

    def fetch_one(self, endpoint, remote, dest, resume_from):
        return _Transport().fetch_one(endpoint, remote, dest, resume_from)

    def fetch_if_changed(self, endpoint, remote, dest, etag):
        assert remote.remote == acquire_met.CSV_REMOTE
        self.sent.append(etag)
        if etag == self.etag:
            return None, self.etag
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(_HEADER + self.rows, encoding="utf-8")
        return len(_HEADER + self.rows), self.etag


def _a_day_later(corpus):
    """The CSV's last answer a day old: the next prepare asks it again."""
    mark = corpus / acquire_met.CSV_ASKED
    at = json.loads(mark.read_text())["at"]
    mark.write_text(json.dumps({"at": at - acquire_met.CSV_ASK_S}))


def _held(tmp_path, oid):
    rel = acquire_met.unit_path(oid)
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_bytes((CORPUS / rel).read_bytes())
    return RemoteFile(rel_path=rel, remote=f"public/collection/v1/objects/{oid}")


def test_prepare_answers_the_held_objects_whose_csv_row_changed(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    a, b = _held(tmp_path, 436535), _held(tmp_path, 45734)
    (tmp_path / "MetObjects.csv").write_text(
        _HEADER + "1,436535,Wheat Field,8/14/2024 4:52:51 AM\n2,45734,Quail,8/14/2024 4:52:51 AM\n",
        encoding="utf-8")
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    units = acquire_met.MetUnits(transport=_csv_transport(
        "1,436535,Wheat Field,11/20/2025 9:51:44 AM\n2,45734,Quail,8/14/2024 4:52:51 AM\n"))
    revised = units.prepare([csv_file, a, b], [csv_file], _Collection(tmp_path), ep)
    assert revised == [a.rel_path]                       # only the edited one
    assert "11/20/2025" in (tmp_path / "MetObjects.csv").read_text()   # the current CSV is held
    assert not (tmp_path / "MetObjects.csv.next").exists()
    # the engine's own CSV fetch in this pass moves nothing more
    assert units.fetch(ep, csv_file, tmp_path / "MetObjects.csv") == 0


def test_prepare_names_a_revised_object_the_ledger_lost(tmp_path):
    """A re-create empties the ledger: every held object is pending AND held.
    The engine adopts a held unit it is not told is revised (`held_is_current`),
    so an edited one must be named even though it is pending (2026-12-03)."""
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    a, b = _held(tmp_path, 436535), _held(tmp_path, 45734)
    (tmp_path / "MetObjects.csv").write_text(
        _HEADER + "1,436535,Wheat Field,8/14/2024 4:52:51 AM\n2,45734,Quail,8/14/2024 4:52:51 AM\n",
        encoding="utf-8")
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    units = acquire_met.MetUnits(transport=_csv_transport(
        "1,436535,Wheat Field,11/20/2025 9:51:44 AM\n2,45734,Quail,8/14/2024 4:52:51 AM\n"))
    revised = units.prepare([csv_file, a, b], [csv_file, a, b], _Collection(tmp_path), ep)
    assert revised == [a.rel_path], "the edited one, though pending; the unchanged one is adopted"


def test_prepare_on_the_first_pass_answers_nothing(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    units = acquire_met.MetUnits(transport=_csv_transport("1,436535,Wheat Field,x\n"))
    assert units.prepare([csv_file], [csv_file], _Collection(tmp_path), ep) == []
    assert (tmp_path / "MetObjects.csv").is_file()


def test_a_revised_object_replaces_its_images_in_place(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    remote = RemoteFile(rel_path=acquire_met.unit_path(436535), remote="public/collection/v1/objects/436535")
    dest = tmp_path / remote.rel_path
    acquire_met.MetUnits(transport=_Transport()).fetch(ep, remote, dest)
    image = next(p for p in dest.parent.iterdir() if p.name != "object.json")
    image.write_bytes(b"an older photograph")
    (dest.parent / "dropped-by-the-met.jpg").write_bytes(b"x")
    t = _Transport()
    acquire_met.MetUnits(transport=t).fetch(ep, remote, dest)          # its mark held: a revision
    unit = CORPUS / "objects/0436/436535"
    assert image.read_bytes() == (unit / image.name).read_bytes()      # fetched again, replaced
    assert sorted(p.name for p in dest.parent.iterdir()) == sorted(p.name for p in unit.iterdir())
    assert not any(p.name.endswith(".staged") for p in dest.parent.iterdir())


def test_every_image_the_met_names_is_taken_and_the_small_one_is_a_rendition():
    """The operator, 2026-11-29: "We get all the source provides, it is NOT a
    matter of choice". primaryImageSmall is held as a figure; `renditions`
    names it, so a describer reads the whole picture once."""
    obj = json.loads((CORPUS / "objects/0436/436535/object.json").read_bytes())
    urls = acquire_met.image_urls(obj)
    for key in acquire_met.IMAGE_KEYS:
        named = obj[key] if isinstance(obj[key], list) else [obj[key]]
        assert all(u in urls for u in named if u), key
    assert acquire_met.small_rendition_index(obj) == len(urls) - 1
    record = {"extra": _parse(436535).extra}
    assert SOURCE.renditions(record) == {len(urls) - 1}
    assert SOURCE.renditions({"extra": _parse(1).extra}) == set(), "no image, no rendition"
    same = dict(obj, primaryImageSmall=obj["primaryImage"])
    assert acquire_met.small_rendition_index(same) is None, "named twice is one file, not a rendition"
    alone = dict(obj, primaryImage="")
    assert acquire_met.small_rendition_index(alone) is None, "with no full primary, the small one is read"


def test_every_url_the_json_names_is_an_image_taken_or_a_link_kept():
    """Every value of the object JSON that is a URL: an image file the fetch
    takes, or a link to another site's page kept as a field (invariant 11)."""
    obj = json.loads((CORPUS / "objects/0436/436535/object.json").read_bytes())
    taken = set(acquire_met.image_urls(obj))

    def urls(v):
        if isinstance(v, str) and v.startswith("http"):
            yield v
        elif isinstance(v, dict):
            for x in v.values():
                yield from urls(x)
        elif isinstance(v, list):
            for x in v:
                yield from urls(x)
    for u in urls(obj):
        if "images.metmuseum.org" in u:
            assert u in taken, u


def test_every_met_request_sends_the_projects_user_agent(monkeypatch):
    """The Met's API answers httpx's default User-Agent with 403 (Imperva,
    measured from the node 2026-11-30). The listing and the transport every
    object, CSV and image GET goes through share RAGE's one client for the
    origin (app/rage/origin_client.py), which sends the project's string."""
    from app.acquire import transport_https
    from app.rage import origin_client
    monkeypatch.setattr(origin_client, "_clients", {})
    with acquire_met.MetListing()._client_factory() as client:
        ua = client.headers["user-agent"]
    assert ua == transport_https._user_agent()
    assert "louise" in ua and not ua.startswith("python-httpx")
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    assert transport_https.headers_for(ep)["User-Agent"] == transport_https._user_agent()


# AN IMAGE THE MET ANSWERS 404 FOR (München, 2026-11-30: object 4839's
# ad/original/7853.jpg stopped the fetch every two hours): the origin's fact

class _Gone(_Transport):
    def __init__(self, gone, status=404):
        super().__init__()
        self.gone, self.status = gone, status

    def fetch_one(self, endpoint, remote, dest, resume_from):
        url = f"{endpoint.url}/{remote.remote}"
        if self.gone in url:
            self.calls.append(url)
            import httpx
            resp = httpx.Response(self.status, request=httpx.Request("GET", url))
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise TransportError(f"{url}: HTTPStatusError: {e}") from e
        return super().fetch_one(endpoint, remote, dest, resume_from)


def _unit_45734(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    remote = RemoteFile(rel_path=acquire_met.unit_path(45734), remote="public/collection/v1/objects/45734")
    return ep, remote, tmp_path / remote.rel_path


def test_an_image_the_met_does_not_serve_completes_the_unit_degraded(tmp_path):
    """RAGE's rule (app/rage/degraded.py): kept, marked degraded, the parts
    missing, the record's origin_gaps "absent"; the pass does not fail."""
    from app.rage import degraded
    ep, remote, dest = _unit_45734(tmp_path)
    acquire_met.MetUnits(transport=_Gone("original/DP251139")).fetch(ep, remote, dest)
    assert dest.is_file(), "the unit completes: the JSON still states the URL"
    mark = degraded.get(dest)
    assert mark and [d for d in mark["lacks"] if "DP251139" in d["part"] and d["status"] == 404]
    doc = _parse(45734, tmp_path)
    assert [g["why"] for g in doc.origin_gaps] == ["absent"] and "DP251139" in doc.origin_gaps[0]["part"]
    assert any(i.code == "degraded" for i in doc.issues)
    whole = _parse(45734)
    assert len(doc.figures) == len(whole.figures) - 1 and whole.origin_gaps == []
    assert {f.seq for f in doc.figures} < {f.seq for f in whole.figures}, "the others keep their places"
    from tests.origin_coverage import assert_covered
    assert_covered(SOURCE, _docs(tmp_path)[45734], tmp_path)   # the mark moves the signature


def test_a_5xx_on_an_image_is_still_the_origins_episode(tmp_path):
    from app.rage import degraded
    ep, remote, dest = _unit_45734(tmp_path)
    with pytest.raises(TransportError):
        acquire_met.MetUnits(transport=_Gone("original/DP251139", status=503)).fetch(ep, remote, dest)
    assert not dest.exists() and degraded.get(dest) is None


def test_a_degraded_object_is_asked_again_only_when_its_csv_row_changes(tmp_path):
    from app.rage import degraded
    ep, remote, dest = _unit_45734(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    (tmp_path / "MetObjects.csv").write_text(_HEADER + "2,45734,Quail,a\n", encoding="utf-8")
    units = acquire_met.MetUnits(transport=_Gone("original/DP251139"))
    units._rows = acquire_met.row_digests(tmp_path / "MetObjects.csv")
    units.fetch(ep, remote, dest)
    assert degraded.get(dest)["origin_modified"] == units._rows[45734].hex()
    # the same row: not asked again, however long ago it was judged
    same = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    assert same.prepare([csv_file, remote], [csv_file], _Collection(tmp_path), ep) == []
    # the Met moves the row: asked again the next day, and given whole the mark is cleared
    _a_day_later(tmp_path)
    moved = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,b\n"))
    assert moved.prepare([csv_file, remote], [csv_file], _Collection(tmp_path), ep) == [remote.rel_path]
    moved.fetch(ep, remote, dest)
    assert degraded.get(dest) is None
    assert len(_parse(45734, tmp_path).figures) == len(_parse(45734).figures)


def test_a_held_image_the_met_now_answers_404_for_is_kept(tmp_path):
    from app.rage import degraded
    ep, remote, dest = _unit_45734(tmp_path)
    acquire_met.MetUnits(transport=_Transport()).fetch(ep, remote, dest)
    acquire_met.MetUnits(transport=_Gone("original/DP251139")).fetch(ep, remote, dest)   # a revision
    assert degraded.get(dest) is None
    assert len(_parse(45734, tmp_path).figures) == len(_parse(45734).figures)


# THE CONDITIONAL GET (2026-12-04, München: 9.5 silent minutes of each pass's
# planning, the 341 MB CSV asked whole every pass; its host answers 304 to
# If-None-Match) and the revisions a stopped pass owes


def test_a_csv_the_met_has_not_changed_moves_nothing_and_reads_no_row_twice(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    a = _held(tmp_path, 436535)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    host = _Csv("1,436535,Wheat Field,a\n", '"e1"')
    units = acquire_met.MetUnits(transport=host)
    assert units.prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep) == []
    held = tmp_path / "MetObjects.csv"
    landed = held.stat()
    assert host.sent == [None], "no copy held: asked whole"
    _a_day_later(tmp_path)
    again = acquire_met.MetUnits(transport=host)
    assert again.prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep) == []
    assert host.sent[-1] == '"e1"', "asked with the held copy's ETag"
    assert held.stat().st_mtime_ns == landed.st_mtime_ns, "a 304: the held copy is untouched"
    assert again._row_of(436535) == acquire_met.row_digests(held)[436535], \
        "a degraded unit is still judged against its row"
    assert again.fetch(ep, csv_file, held) == 0, "the engine's own CSV fetch moves nothing"
    # the Met publishes another CSV: asked with the old ETag the next day, landed whole
    host.rows, host.etag = "1,436535,Wheat Field,b\n", '"e2"'
    _a_day_later(tmp_path)
    assert acquire_met.MetUnits(transport=host).prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep) \
        == [a.rel_path]
    assert host.sent[-1] == '"e1"' and ",b" in held.read_text()


def test_a_held_csv_that_is_not_the_validated_copy_is_asked_whole(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    host = _Csv("1,436535,Wheat Field,a\n", '"e1"')
    acquire_met.MetUnits(transport=host).prepare([csv_file], [csv_file], _Collection(tmp_path), ep)
    (tmp_path / "MetObjects.csv").write_text(_HEADER + "1,436535,Wheat Field,hand\n", encoding="utf-8")
    _a_day_later(tmp_path)
    acquire_met.MetUnits(transport=host).prepare([csv_file], [csv_file], _Collection(tmp_path), ep)
    assert host.sent[-1] is None, "the ETag belongs to the copy it came with, never to its name"
    assert ",a" in (tmp_path / "MetObjects.csv").read_text()


def test_a_revision_a_stopped_pass_did_not_fetch_is_owed_until_its_object_lands(tmp_path):
    """The CSV a pass lands is the next pass's "before": a pass stopped before
    it fetched a revised object (the Met's runs last days) must not forget it."""
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    a, b = _held(tmp_path, 436535), _held(tmp_path, 45734)
    (tmp_path / "MetObjects.csv").write_text(
        _HEADER + "1,436535,Wheat Field,a\n2,45734,Quail,a\n", encoding="utf-8")
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    host = _Csv("1,436535,Wheat Field,b\n2,45734,Quail,a\n", '"e2"')
    files = [csv_file, a, b]
    assert acquire_met.MetUnits(transport=host).prepare(files, [csv_file], _Collection(tmp_path), ep) \
        == [a.rel_path]
    # stopped before fetching it: the next pass's CSV is unchanged (a 304), the object still owed
    assert acquire_met.MetUnits(transport=host).prepare(files, [csv_file], _Collection(tmp_path), ep) \
        == [a.rel_path]
    owed = tmp_path / acquire_met.CSV_OWED
    os.utime(owed, ns=(owed.stat().st_mtime_ns - 10**10,) * 2)   # the list was written before the fetch
    acquire_met.MetUnits(transport=_Transport()).fetch(ep, a, tmp_path / a.rel_path)
    assert acquire_met.MetUnits(transport=host).prepare(files, [csv_file], _Collection(tmp_path), ep) == []
    assert not owed.exists(), "nothing owed, nothing kept"


def test_the_csv_is_asked_at_most_once_a_day(tmp_path):
    """The operator, 2026-12-04: "Check the csv changes once a day only". A
    pass within the day asks nothing and reads no row; never held, it is
    asked at once (bulk first); a failed ask is asked again by the next pass."""
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    a = _held(tmp_path, 436535)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    host = _Csv("1,436535,Wheat Field,a\n", '"e1"')
    assert acquire_met.csv_ask_due(tmp_path / "MetObjects.csv"), "never held: asked at once"
    acquire_met.MetUnits(transport=host).prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep)
    host.rows, host.etag = "1,436535,Wheat Field,b\n", '"e2"'      # the Met edits within the day
    within = acquire_met.MetUnits(transport=host)
    assert within.prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep) == []
    assert host.sent == [None], "asked once in the day"
    assert within._rows is None, "no row read where no unit needs one"
    assert within.fetch(ep, csv_file, tmp_path / "MetObjects.csv") == 0, "nor by the engine's CSV item"
    _a_day_later(tmp_path)
    assert acquire_met.MetUnits(transport=host).prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep) \
        == [a.rel_path], "the next day's ask finds the edit"
    _a_day_later(tmp_path)
    failing = _Csv("", '"e3"')
    failing.fetch_if_changed = lambda *a, **k: (_ for _ in ()).throw(TransportError("ReadTimeout"))
    with pytest.raises(TransportError):
        acquire_met.MetUnits(transport=failing).prepare([csv_file, a], [csv_file], _Collection(tmp_path), ep)
    assert acquire_met.csv_ask_due(tmp_path / "MetObjects.csv"), "a failed ask is no answer: asked again"


# AN OBJECT THE API DOES NOT SERVE (the operator, 2026-12-05: "apply the retry
# logic for an object not available only when there is an update of the csv,
# that you will check once a day"): recorded with its CSV row, left out of
# every pass until an update of the CSV moves that row

class _Message(_Transport):
    """The API's 200 with a message where the object's JSON should be."""

    def __init__(self, oid, body=b'{"message": "Not a valid object"}'):
        super().__init__()
        self.oid, self.body = oid, body

    def fetch_one(self, endpoint, remote, dest, resume_from):
        if remote.remote.endswith(f"/objects/{self.oid}"):
            self.calls.append(f"{endpoint.url}/{remote.remote}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(self.body)
            return len(self.body)
        return super().fetch_one(endpoint, remote, dest, resume_from)


def _ledger(corpus):
    return acquire_met.read_unserved(corpus)[0]


@pytest.mark.parametrize("answer,status", [
    (lambda: _Gone("objects/45734"), 404),
    (lambda: _Gone("objects/45734", status=410), 410),
    (lambda: _Message(45734), 200),
    (lambda: _Message(45734, body=json.dumps({"objectID": 1}).encode()), 200),
])
def test_an_object_the_api_does_not_serve_is_left_out_until_an_update_of_the_csv_moves_its_row(
        tmp_path, answer, status):
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    first = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    assert first.prepare([csv_file, remote], [csv_file, remote], coll, ep) == []
    units = acquire_met.MetUnits(transport=answer())
    units._rows, units._rows_from = first._rows, first._rows_from
    with pytest.raises(TransportError):
        units.fetch(ep, remote, dest)
    assert not dest.exists()
    entry = _ledger(tmp_path)[45734]
    assert entry["status"] == status and entry["row"] == acquire_met.row_digests(
        tmp_path / "MetObjects.csv")[45734].hex()
    # the next pass, the CSV not asked again (once a day): left out, no row read
    same = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    assert same.prepare([csv_file, remote], [remote], coll, ep) == []
    assert same.unserved([remote], coll) == {remote.rel_path}
    assert same._rows is None, "the CSV is read only to judge an update"
    # a day later the Met's CSV is updated, this row unchanged: still left out
    _a_day_later(tmp_path)
    other = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n3,45735,Owl,x\n"))
    assert other.prepare([csv_file, remote], [remote], coll, ep) == []
    assert other.unserved([remote], coll) == {remote.rel_path}
    assert _ledger(tmp_path)[45734]["csv"] == acquire_met.csv_identity(tmp_path / "MetObjects.csv"), \
        "judged against the CSV held now"
    # an update that moves its row: asked again, and served it lands
    _a_day_later(tmp_path)
    moved = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,b\n3,45735,Owl,x\n"))
    assert moved.prepare([csv_file, remote], [remote], coll, ep) == []
    assert moved.unserved([remote], coll) == set()
    assert 45734 not in _ledger(tmp_path)
    moved.fetch(ep, remote, dest)
    assert dest.is_file()


def test_an_object_with_no_csv_row_is_asked_again_when_an_update_adds_one(tmp_path):
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    first = acquire_met.MetUnits(transport=_csv_transport("1,436535,Wheat Field,a\n"))
    first.prepare([csv_file, remote], [csv_file, remote], coll, ep)
    units = acquire_met.MetUnits(transport=_Gone("objects/45734"))
    units._rows, units._rows_from = first._rows, first._rows_from
    with pytest.raises(TransportError):
        units.fetch(ep, remote, dest)
    assert _ledger(tmp_path)[45734]["row"] is None
    _a_day_later(tmp_path)
    added = acquire_met.MetUnits(transport=_csv_transport("1,436535,Wheat Field,a\n2,45734,Quail,a\n"))
    added.prepare([csv_file, remote], [remote], coll, ep)
    assert added.unserved([remote], coll) == set()


@pytest.mark.parametrize("answer", [
    lambda: _Gone("objects/45734", status=503),              # the origin's episode
    lambda: _Transport(fail_on="objects/45734"),             # a timeout
    lambda: _Message(45734, body=b"<html>Incapsula</html>"),  # a page, not the API's JSON
])
def test_a_5xx_a_timeout_or_a_page_that_is_not_json_is_not_recorded(tmp_path, answer):
    ep, remote, dest = _unit_45734(tmp_path)
    with pytest.raises(TransportError):
        acquire_met.MetUnits(transport=answer()).fetch(ep, remote, dest)
    assert _ledger(tmp_path) == {}, "asked again on the engine's backoff, as before"


def test_an_object_held_since_leaves_the_ledger_and_a_torn_line_is_dropped(tmp_path):
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    with pytest.raises(TransportError):
        acquire_met.MetUnits(transport=_Gone("objects/45734")).fetch(ep, remote, dest)
    with open(tmp_path / acquire_met.UNSERVED, "a", encoding="utf-8") as fh:
        fh.write('{"oid": 7, "sta')                  # a stop mid-line
    assert acquire_met.read_unserved(tmp_path)[1] is True
    held = _held(tmp_path, 45734)                   # landed since (a refetch, say)
    assert acquire_met.MetUnits().unserved([held], coll) == set()
    assert acquire_met.read_unserved(tmp_path) == ({}, False), "rewritten: nothing left out"


def test_a_refetch_records_nothing_in_the_corpus(tmp_path):
    """records-vs-origin fetches under its own base: no ledger is written there."""
    with pytest.raises(FileNotFoundError):
        acquire_met.MetUnits(transport=_Gone("objects/45734")).refetch(
            ACQUIRE_REGISTRY["met"], acquire_met.unit_path(45734), tmp_path)
    assert not (tmp_path / acquire_met.UNSERVED).exists()


def test_two_csv_landings_are_two_identities_on_a_coarse_clock(tmp_path, monkeypatch):
    """The staging of 7bae1059: two same-size CSVs landed within one tick of
    a coarse file clock were one identity. The wall clock stopped here: each
    landing still has its own."""
    monkeypatch.setattr(time, "time_ns", lambda: 1_700_000_000_000_000_000)
    ids = []
    for rows in ("2,45734,Quail,a\n", "2,45734,Quail,b\n"):
        dest = tmp_path / "MetObjects.csv"
        _csv_transport(rows).fetch_one(Endpoint(transport=Transport.HTTPS, url=acquire_met.CSV_URL),
                                       RemoteFile(rel_path="MetObjects.csv", remote=acquire_met.CSV_REMOTE),
                                       dest, 0)
        ids.append(acquire_met.csv_identity(dest))
    assert ids[0][0] == ids[1][0] and ids[0] != ids[1]


def test_the_csvs_identity_is_its_content_not_its_size_and_tick(tmp_path):
    """München's deploy gate, 2026-12-07: two CSVs of one size landed within
    one tick of the file system's clock read as the same file, and an object
    whose row moved stayed left out (the test above, on the node's image)."""
    import os
    p = tmp_path / "MetObjects.csv"
    p.write_text(_HEADER + "2,45734,Quail,a\n", encoding="utf-8")
    st = p.stat()
    first = acquire_met.csv_identity(p)
    nxt = tmp_path / "MetObjects.csv.next"
    nxt.write_text(_HEADER + "2,45734,Quail,b\n", encoding="utf-8")       # the same size
    os.utime(nxt, ns=(st.st_atime_ns, st.st_mtime_ns))                   # the same tick
    os.replace(nxt, p)
    assert acquire_met.csv_identity(p) != first
    assert acquire_met.csv_identity(p) == acquire_met.csv_identity(p), "stable for one file"


def test_the_csv_is_hashed_once_a_pass_not_once_per_unserved_object(tmp_path, monkeypatch):
    """Architecture's nit on 10f86add: _record_unserved hashed the 54 MB CSV
    for every unserved object; the CSV moves only in prepare."""
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    units = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    units.prepare([csv_file, remote], [csv_file, remote], coll, ep)
    hashed = []
    real = acquire_met.csv_identity
    monkeypatch.setattr(acquire_met, "csv_identity", lambda p: hashed.append(p) or real(p))
    for oid in (1, 2, 3):
        units._record_unserved(tmp_path, oid, 404, "gone")
    assert hashed == [], "this pass's identity, from prepare"
    assert all(e["csv"] == real(tmp_path / "MetObjects.csv")
               for e in acquire_met.read_unserved(tmp_path)[0].values()), "the content identity, unchanged"


# ---- these objects first (operator, 2026-12-07; `FIRST`) --------------------

def _unit(oid):
    return RemoteFile(rel_path=acquire_met.unit_path(oid), remote=f"public/collection/v1/objects/{oid}")


def test_the_listed_objects_are_taken_after_the_csv_and_before_the_rest_in_the_lists_order(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    acquire_met.write_first(tmp_path, [900, 12, 900, 5])          # repeated once, kept once
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    files = [csv_file, *(_unit(o) for o in (1, 5, 12, 40, 900))]
    units = acquire_met.MetUnits(transport=_csv_transport("1,1,A,8/14/2024 4:52:51 AM\n"))
    units.prepare(files, files, _Collection(tmp_path), ep)
    order = [f.rel_path for f in sorted(reversed(files), key=units.sort_key)]
    assert order == ["MetObjects.csv", *(acquire_met.unit_path(o) for o in (900, 12, 5, 1, 40))]


def test_with_no_list_the_pass_keeps_the_listings_order(tmp_path):
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    files = [csv_file, *(_unit(o) for o in (3, 20, 100))]
    units = acquire_met.MetUnits(transport=_csv_transport("1,3,A,8/14/2024 4:52:51 AM\n"))
    units.prepare(files, files, _Collection(tmp_path), ep)
    assert sorted(reversed(files), key=units.sort_key) == files


def test_the_list_is_read_at_each_pass_and_cleared_by_an_empty_one(tmp_path):
    acquire_met.write_first(tmp_path, [7, 3])
    assert acquire_met.read_first(tmp_path) == [7, 3]
    acquire_met.write_first(tmp_path, [])
    assert not (tmp_path / acquire_met.FIRST).exists() and acquire_met.read_first(tmp_path) == []
    (tmp_path / acquire_met.FIRST).write_text('{"objects": ["7"]}')
    with pytest.raises(ValueError):
        acquire_met.read_first(tmp_path)


def test_the_engine_fetches_only_pending_units_the_list_orders_nothing_held_again(tmp_path):
    """The list orders the pass's work items; a held object is not pending, so
    it is not asked again however it is listed (engine `_build_work_items`)."""
    from app.acquire import engine
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    acquire_met.write_first(tmp_path, [40, 1])
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    files = [csv_file, *(_unit(o) for o in (1, 5, 40))]
    pending = {csv_file.rel_path, _unit(5).rel_path, _unit(40).rel_path}     # 1 is held
    units = acquire_met.MetUnits(transport=_csv_transport("1,1,A,8/14/2024 4:52:51 AM\n"))
    units.prepare(files, [f for f in files if f.rel_path in pending], _Collection(tmp_path), ep)
    items = engine._build_work_items(files, pending, ACQUIRE_REGISTRY["met"])
    items.sort(key=lambda it: units.sort_key(it.data if it.data is not None else it.sidecar))
    assert [it.data.rel_path for it in items] == ["MetObjects.csv", _unit(40).rel_path, _unit(5).rel_path]


def test_fetch_first_writes_the_list_and_counts_what_is_held(tmp_path, monkeypatch, capsys):
    import argparse
    from app.surfaces import louise
    _held(tmp_path, 436535)

    class C:
        name, plugin, corpus_dir = "met", "met", str(tmp_path)
    monkeypatch.setattr(collections_mod, "by_name", lambda n: C if n == "met" else None)
    ids = tmp_path / "ids.txt"
    ids.write_text("# the campaign\n436535\nmet:45734\n\n")
    a = argparse.Namespace(collection="met", ids=str(ids), clear=False)
    assert louise.cmd_dev_fetch_first(a) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["first"], out["held_already"], out["to_fetch"]) == (2, 1, 1)
    assert acquire_met.read_first(tmp_path) == [436535, 45734]
    assert louise.cmd_dev_fetch_first(argparse.Namespace(collection="met", ids=None, clear=True)) == 0
    assert acquire_met.read_first(tmp_path) == []
    ids.write_text("abc\n")
    with pytest.raises(louise.CodexError):
        louise.cmd_dev_fetch_first(a)


def test_a_list_that_cannot_be_read_orders_nothing_and_the_csv_is_still_landed(tmp_path, capsys):
    """Architecture's review (2026-12-07): `prepare` read the list before the
    CSV's landing, so a bad list raised and skipped the bulk for the pass."""
    ep = ACQUIRE_REGISTRY["met"].endpoints[0]
    (tmp_path / acquire_met.FIRST).write_text('{"objects": ["7"]}')
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    files = [csv_file, *(_unit(o) for o in (3, 7))]
    units = acquire_met.MetUnits(transport=_csv_transport("1,3,A,8/14/2024 4:52:51 AM\n"))
    units.prepare(files, files, _Collection(tmp_path), ep)
    assert (tmp_path / "MetObjects.csv").is_file(), "the bulk landed all the same"
    assert sorted(reversed(files), key=units.sort_key) == files
    assert acquire_met.FIRST in capsys.readouterr().err


def test_one_does_not_serve_answer_is_not_a_verdict(tmp_path, monkeypatch):
    """München, 2026-12-16: "Jan van Eyck" 436282 recorded on one 404 and
    left out for good, while the API answered 200 two days later. A first
    answer leaves the object out for a day, it is asked once more, and only a
    second answer a day or more after the first confirms it."""
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    first = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    first.prepare([csv_file, remote], [csv_file, remote], coll, ep)
    clock = [1_800_000_000.0]
    monkeypatch.setattr(acquire_met.time, "time", lambda: clock[0])

    def a_pass(transport):
        units = acquire_met.MetUnits(transport=transport)
        units._rows, units._rows_from = first._rows, first._rows_from
        return units, units.unserved([remote], coll)

    units, out = a_pass(_Gone("objects/45734"))
    assert out == set()
    with pytest.raises(TransportError):
        units.fetch(ep, remote, dest)
    assert _ledger(tmp_path)[45734]["confirmed"] is False
    clock[0] += 3600
    assert a_pass(_Gone("objects/45734"))[1] == {remote.rel_path}, "left out within the day"
    clock[0] += acquire_met.CONFIRM_S
    units, out = a_pass(_Gone("objects/45734"))
    assert out == set(), "a day later: asked once more"
    with pytest.raises(TransportError):
        units.fetch(ep, remote, dest)
    assert _ledger(tmp_path)[45734]["confirmed"] is True
    clock[0] += 30 * acquire_met.CONFIRM_S
    assert a_pass(_Gone("objects/45734"))[1] == {remote.rel_path}, "confirmed: waits for the CSV"


def test_an_entry_recorded_before_the_confirmation_rule_is_asked_once_more(tmp_path):
    ep, remote, dest = _unit_45734(tmp_path)
    coll = _Collection(tmp_path)
    csv_file = RemoteFile(rel_path="MetObjects.csv")
    first = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    first.prepare([csv_file, remote], [csv_file, remote], coll, ep)
    old = {"oid": 45734, "status": 404, "why": "the API answers 404",
           "row": acquire_met.row_digests(tmp_path / "MetObjects.csv")[45734].hex(),
           "csv": acquire_met.csv_identity(tmp_path / "MetObjects.csv"), "at": 1797238913 - 3 * 86400}
    (tmp_path / acquire_met.UNSERVED).write_text(json.dumps(old) + "\n", encoding="utf-8")
    units = acquire_met.MetUnits(transport=_csv_transport("2,45734,Quail,a\n"))
    assert units.unserved([remote], coll) == set()
    units.fetch(ep, remote, dest)
    assert dest.is_file()
    assert acquire_met.MetUnits().unserved([remote], coll) == set() and 45734 not in _ledger(tmp_path)
