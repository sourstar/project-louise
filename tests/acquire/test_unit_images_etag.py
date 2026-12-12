"""A revision asks each held image with its ETag (app/acquire/unit_images.py,
"A REVISION ASKS EACH HELD IMAGE WITH ITS ETAG"; 2026-12-12: 72 % of the
Met's revised rows had moved only their "Metadata Date", and every image of
each was downloaded again unchanged). The Met's unit through the REAL
`HttpsTransport` against an origin served by `httpx.MockTransport`, which
counts every request and every body byte; the ledger's write order under a
kill at every step; and the ledger outside the corpus (discovery's stamp, the
record, its origin_hash)."""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import httpx
import pytest

from app.acquire import met as acquire_met
from app.acquire import transport_https as th
from app.acquire import unit_images
from app.acquire.spec import Endpoint, RemoteFile, Transport
from app.acquire.specs import ACQUIRE_REGISTRY
from app.plugins.base import DiscoverState
from app.plugins.met import SOURCE

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "met" / "corpus"
OID = 45734
UNIT = CORPUS / acquire_met.unit_dir(OID)
IMAGES = "https://images.metmuseum.org/"


def _weak_eq(a: str, b: str) -> bool:
    """RFC 9110 §8.8.3.2's weak comparison, If-None-Match's (§13.1.2)."""
    return a.removeprefix("W/") == b.removeprefix("W/")


class _Met:
    """The Met's API and image host as httpx meets them: each image under an
    ETag (or none), a 304 to If-None-Match where it matches weakly. Keeps every
    version it served, so a test can ask which bytes an ETag stood for."""

    def __init__(self, obj: dict | None = None):
        self.obj = obj if obj is not None else json.loads((UNIT / acquire_met.MARK).read_bytes())
        self.images: dict[str, tuple[bytes, str | None]] = {}
        for url, name in acquire_met.image_names(self.obj):
            self.images[url.removeprefix(IMAGES)] = ((UNIT / name).read_bytes(), f'"{name}:0"')
        self.history: dict[tuple[str, str], bytes] = {}
        self.log: list[tuple[str, str | None, int]] = []
        self.moved = 0                      # image body bytes served

    def set_image(self, path: str, data: bytes, etag: str | None) -> None:
        self.images[path] = (data, etag)

    def json(self) -> bytes:
        return json.dumps(self.obj).encode()

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "collectionapi.metmuseum.org":
            return httpx.Response(200, content=self.json())
        path = request.url.path.lstrip("/")
        data, etag = self.images[path]
        sent = request.headers.get("if-none-match")
        headers = {"etag": etag} if etag else {}
        if etag:
            self.history[(path, etag)] = data
        if sent is not None and etag and _weak_eq(sent, etag):
            self.log.append((path, sent, 304))
            return httpx.Response(304, headers=headers)
        self.log.append((path, sent, 200))
        self.moved += len(data)
        return httpx.Response(200, content=data, headers=headers)

    def reset(self) -> None:
        self.log.clear()
        self.moved = 0


@pytest.fixture
def met(monkeypatch):
    origin = _Met()
    client = httpx.Client(transport=httpx.MockTransport(origin.handler))
    monkeypatch.setattr(th, "_client_for", lambda url, bulk=False: client)
    yield origin
    client.close()


def _fetch(corpus: Path) -> tuple[Path, int]:
    """The unit's fetch, as the engine calls it (a held mark: a revision)."""
    remote = RemoteFile(rel_path=acquire_met.unit_path(OID), remote=f"public/collection/v1/objects/{OID}")
    dest = corpus / remote.rel_path
    moved = acquire_met.MetUnits(transport=th.HttpsTransport()).fetch(
        ACQUIRE_REGISTRY["met"].endpoints[0], remote, dest)
    return dest, moved


def _restamp(met: _Met, when: str = "2026-12-07T04:58:01.027Z") -> None:
    """The Met re-stamps the record: only its "Metadata Date" moves."""
    met.obj = {**met.obj, "metadataDate": when}


def _names(met: _Met) -> dict[str, str]:
    return {url.removeprefix(IMAGES): name for url, name in acquire_met.image_names(met.obj)}


def _identity(p: Path) -> tuple[int, int, bytes]:
    st = p.stat()
    return st.st_ino, st.st_mtime_ns, p.read_bytes()


# ---- the ETag recorded, sent, and answered -----------------------------------------------------

def test_a_first_fetch_records_each_images_etag(tmp_path, met):
    t0 = int(time.time())
    mark, moved = _fetch(tmp_path)
    t1 = time.time()
    names = _names(met)
    assert all(sent is None for _, sent, _ in met.log), "nothing held: no validator sent"
    ledger = unit_images.read_etags(mark)
    assert all(t0 <= e.pop("fetched") <= t1 for e in ledger.values()), "the time its bytes landed whole"
    assert ledger == {name: {"url": IMAGES + path, "etag": met.images[path][1],
                             "size": len(met.images[path][0])} for path, name in names.items()}
    assert unit_images.etags_path(mark).name.startswith("."), "hidden, as RAGE's mark"
    assert moved == len(met.json()) + met.moved


def test_a_revision_the_met_answers_304_for_keeps_every_image_and_moves_no_byte(tmp_path, met, monkeypatch):
    mark, _ = _fetch(tmp_path)
    unit = mark.parent
    names = _names(met)
    held = {n: _identity(unit / n) for n in names.values()}
    ledger = unit_images.etags_path(mark).read_bytes()
    _restamp(met)
    met.reset()
    replaced: list[tuple[str, str]] = []
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (replaced.append((Path(a).name, Path(b).name)),
                                                     real_replace(a, b))[1])
    from tests.origin_coverage import files_read
    (_, moved), opened = files_read(_fetch, tmp_path)
    assert [(p, sent, status) for p, sent, status in met.log] == \
        [(p, met.images[p][1], 304) for p in names], "each image asked with its ETag, each a 304"
    assert met.moved == 0 and moved == len(met.json()), "only the JSON's bytes moved"
    assert {n: _identity(unit / n) for n in names.values()} == held, "every image untouched"
    assert not [p for p in opened if ".staged" in p.name and not p.name.startswith(acquire_met.MARK)], \
        "no image staged"
    assert all(a.startswith(acquire_met.MARK) for a, _ in replaced), \
        f"no image replaced, the ledger not rewritten: {replaced}"
    assert unit_images.etags_path(mark).read_bytes() == ledger
    assert mark.read_bytes() == met.json(), "the revised JSON landed, last"
    assert sorted(p.name for p in unit.iterdir()) == sorted([*names.values(), acquire_met.MARK,
                                                            unit_images.etags_path(mark).name])


def test_a_revision_the_met_answers_200_for_replaces_the_image_and_its_etag(tmp_path, met):
    mark, _ = _fetch(tmp_path)
    names = _names(met)
    path = next(iter(names))
    met.set_image(path, b"a new photograph", '"new:0"')
    _restamp(met)
    met.reset()
    _fetch(tmp_path)
    assert (mark.parent / names[path]).read_bytes() == b"a new photograph"
    entry = unit_images.read_etags(mark)[names[path]]
    assert entry.pop("fetched") <= time.time()
    assert entry == {"url": IMAGES + path, "etag": '"new:0"', "size": len(b"a new photograph")}
    assert met.moved == len(b"a new photograph"), "only the changed image's bytes"
    assert [s for p, _, s in met.log if p != path] == [304] * (len(names) - 1)
    assert not any(p.name.endswith(".staged") for p in mark.parent.iterdir())


@pytest.mark.parametrize("etag", ['W/"weak:0"', None])
def test_a_weak_or_absent_etag_is_never_kept_and_the_image_is_asked_whole(tmp_path, met, etag):
    names = _names(met)
    path = next(iter(names))
    met.set_image(path, met.images[path][0], etag)
    mark, _ = _fetch(tmp_path)
    assert names[path] not in unit_images.read_etags(mark)
    assert len(unit_images.read_etags(mark)) == len(names) - 1
    _restamp(met)
    met.reset()
    _fetch(tmp_path)
    asked = {p: (sent, status) for p, sent, status in met.log}
    assert asked[path] == (None, 200), "no validator sent: fetched whole"
    assert met.moved == len(met.images[path][0])
    assert names[path] not in unit_images.read_etags(mark)


def test_a_304_that_names_another_etag_is_asked_again_whole(tmp_path, met):
    """If-None-Match compares weakly (RFC 9110 §13.1.2): a 304 stating W/"x"
    to "x" sent does not show the held bytes are the origin's."""
    mark, _ = _fetch(tmp_path)
    names = _names(met)
    path = next(iter(names))
    data, etag = met.images[path]
    met.set_image(path, data, "W/" + etag)
    _restamp(met)
    met.reset()
    _fetch(tmp_path)
    assert [(sent, s) for p, sent, s in met.log if p == path] == [(etag, 304), (None, 200)]
    assert names[path] not in unit_images.read_etags(mark), "a weak ETag is not kept"
    assert (mark.parent / names[path]).read_bytes() == data


def test_a_unit_held_without_a_ledger_is_fetched_whole_once_then_asked_with_its_etags(tmp_path, met):
    """Everything held before the ledger: its first revision fetches every
    image whole and records the ETags; the next one moves no image byte."""
    shutil.copytree(UNIT, tmp_path / acquire_met.unit_dir(OID))
    mark = tmp_path / acquire_met.unit_path(OID)
    assert not unit_images.etags_path(mark).exists()
    _restamp(met)
    _fetch(tmp_path)
    assert {sent for _, sent, _ in met.log} == {None}
    assert met.moved == sum(len(d) for d, _ in met.images.values())
    assert set(unit_images.read_etags(mark)) == set(_names(met).values())
    _restamp(met, "2026-12-08T04:58:01.027Z")
    met.reset()
    _fetch(tmp_path)
    assert met.moved == 0 and {s for _, _, s in met.log} == {304}


def test_a_new_image_is_fetched_and_one_no_longer_named_is_removed_with_its_etag(tmp_path, met):
    mark, _ = _fetch(tmp_path)
    gone_url = met.obj["additionalImages"][0]
    gone = dict(acquire_met.image_names(met.obj))[gone_url]
    new_path = "CRDImages/as/original/DP999999.jpg"
    met.set_image(new_path, b"another view", '"another:0"')
    met.obj = {**met.obj, "additionalImages": [*met.obj["additionalImages"][1:], IMAGES + new_path]}
    met.reset()
    _fetch(tmp_path)
    assert not (mark.parent / gone).exists() and gone not in unit_images.read_etags(mark)
    assert (mark.parent / "DP999999.jpg").read_bytes() == b"another view"
    assert unit_images.read_etags(mark)["DP999999.jpg"]["etag"] == '"another:0"'
    assert met.moved == len(b"another view")
    assert [(sent, s) for p, sent, s in met.log if p == new_path] == [(None, 200)]


# ---- the generic loop (the Louvre's too): a URL, a vet, a transport without a conditional GET ----

class _Conditional:
    """A transport with `fetch_if_changed`, by remote path: (bytes, ETag)."""

    def __init__(self, files: dict[str, tuple[bytes, str | None]]):
        self.files, self.asked = files, []

    def fetch_if_changed(self, endpoint, remote, dest, etag):
        data, tag = self.files[remote.remote]
        self.asked.append((remote.remote, etag))
        if etag is not None and tag is not None and etag == tag:
            return None, tag
        Path(dest).write_bytes(data)
        return len(data), tag


def _land(transport, mark: Path, images, *, revision: bool, vet=None, now=None):
    staged = mark.with_name(mark.name + ".staged")
    staged.write_bytes(b"{}")
    return unit_images.land(
        transport, mark, staged, images, revision=revision, origin="the origin",
        origin_modified=lambda: None, vet=vet, now=now,
        endpoint_for=lambda url: (Endpoint(transport=Transport.HTTPS, url="https://o"), url.split("/", 3)[3]))


def test_an_etag_is_sent_only_for_the_url_it_was_given_for(tmp_path):
    mark = tmp_path / "u" / "object.json"
    mark.parent.mkdir()
    t = _Conditional({"a/x.jpg": (b"one", '"1"'), "b/x.jpg": (b"two", '"1"')})
    _land(t, mark, [("https://o/a/x.jpg", "x.jpg")], revision=False)
    t.asked.clear()
    _land(t, mark, [("https://o/b/x.jpg", "x.jpg")], revision=True)
    assert t.asked == [("b/x.jpg", None)], "another URL under the same name: asked whole"
    assert (mark.parent / "x.jpg").read_bytes() == b"two"
    assert unit_images.read_etags(mark)["x.jpg"]["url"] == "https://o/b/x.jpg"


def test_a_held_image_answered_304_is_judged_by_vet_as_if_landed_again(tmp_path):
    """A revision judges every image anew: a 304 is no exemption."""
    mark = tmp_path / "u" / "object.json"
    mark.parent.mkdir()
    t = _Conditional({"p/x.jpg": (b"pic", '"1"')})
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=False)
    out = _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, vet=lambda p: "over the size")
    assert t.asked[-1] == ("p/x.jpg", '"1"')
    assert not (mark.parent / "x.jpg").exists() and out.withheld[0]["part"] == "x.jpg"
    assert not unit_images.etags_path(mark).exists(), "no ETag for a file not held"


def test_an_entry_whose_file_is_gone_or_resized_is_dropped_before_any_image_lands(tmp_path):
    mark = tmp_path / "u" / "object.json"
    mark.parent.mkdir()
    t = _Conditional({"p/x.jpg": (b"pic", '"1"'), "p/y.jpg": (b"other", '"2"')})
    images = [("https://o/p/x.jpg", "x.jpg"), ("https://o/p/y.jpg", "y.jpg")]
    _land(t, mark, images, revision=False)
    (mark.parent / "x.jpg").unlink()
    (mark.parent / "y.jpg").write_bytes(b"not what the ETag was given with")
    seen = []
    real = t.fetch_if_changed

    def watch(endpoint, remote, dest, etag):
        seen.append(set(unit_images.read_etags(mark)))     # the ledger as each request goes out
        return real(endpoint, remote, dest, etag)
    t.fetch_if_changed = watch
    _land(t, mark, images, revision=True)
    assert seen[0] == set(), "both dropped before the first request"
    assert [e for _, e in t.asked[-2:]] == [None, None]


def test_a_transport_without_a_conditional_get_fetches_whole_and_keeps_no_ledger(tmp_path):
    class _Plain:
        def fetch_one(self, endpoint, remote, dest, resume_from):
            Path(dest).write_bytes(b"pic")
            return 3
    mark = tmp_path / "u" / "object.json"
    mark.parent.mkdir()
    out = _land(_Plain(), mark, [("https://o/p/x.jpg", "x.jpg")], revision=False)
    assert out.moved == 3 and (mark.parent / "x.jpg").read_bytes() == b"pic"
    assert not unit_images.etags_path(mark).exists()


# ---- the ETag decides only WHEN: a 304 within ETAG_TRUST_S of a whole landing ------------------

T0 = 1_765_000_000                                  # a fixed clock (2025-12-06)


def _held_once(tmp_path, t: _Conditional) -> Path:
    mark = tmp_path / "u" / "object.json"
    mark.parent.mkdir()
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=False, now=T0)
    assert unit_images.read_etags(mark, now=T0)["x.jpg"]["fetched"] == T0
    return mark


def test_an_etag_older_than_the_bound_is_not_sent_and_its_200_starts_a_new_term(tmp_path):
    t = _Conditional({"p/x.jpg": (b"pic", '"1"')})
    mark = _held_once(tmp_path, t)
    t.asked.clear()
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=T0 + unit_images.ETAG_TRUST_S - 1)
    assert t.asked == [("p/x.jpg", '"1"')], "within the term: asked with it"
    later = T0 + unit_images.ETAG_TRUST_S
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=later)
    assert t.asked[-1] == ("p/x.jpg", None), "the term over: asked whole, no If-None-Match"
    assert unit_images.read_etags(mark, now=later)["x.jpg"]["fetched"] == later, "its 200: a new term"
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=later + 1)
    assert t.asked[-1] == ("p/x.jpg", '"1"')


def test_a_304_leaves_fetched_and_the_ledger_unchanged(tmp_path):
    t = _Conditional({"p/x.jpg": (b"pic", '"1"')})
    mark = _held_once(tmp_path, t)
    ledger = unit_images.etags_path(mark).read_bytes()
    for day in range(1, 7):
        _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=T0 + day * 86400)
        assert t.asked[-1] == ("p/x.jpg", '"1"')
    assert unit_images.etags_path(mark).read_bytes() == ledger
    assert unit_images.read_etags(mark, now=T0 + 6 * 86400)["x.jpg"]["fetched"] == T0
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=T0 + 7 * 86400)
    assert t.asked[-1] == ("p/x.jpg", None), "six 304s did not renew it"


@pytest.mark.parametrize("fetched", ["none", T0 + 1, True, 1.5, str(T0)])
def test_an_entry_without_a_sound_fetched_is_asked_whole(tmp_path, fetched):
    t = _Conditional({"p/x.jpg": (b"pic", '"1"')})
    mark = _held_once(tmp_path, t)
    doc = json.loads(unit_images.etags_path(mark).read_bytes())
    if fetched == "none":
        del doc["images"]["x.jpg"]["fetched"]
    else:
        doc["images"]["x.jpg"]["fetched"] = fetched           # T0 + 1: in the future at T0
    unit_images.etags_path(mark).write_text(json.dumps(doc))
    assert unit_images.read_etags(mark, now=T0) == {}
    _land(t, mark, [("https://o/p/x.jpg", "x.jpg")], revision=True, now=T0)
    assert t.asked[-1] == ("p/x.jpg", None)
    assert unit_images.read_etags(mark, now=T0)["x.jpg"]["fetched"] == T0, "recorded anew"


def test_a_met_entry_past_the_bound_is_asked_whole_through_the_transport(tmp_path, met):
    """The Met's unit, the real transport, the clock its own: an entry a week
    old is not sent; its 200 records a new `fetched`."""
    mark, _ = _fetch(tmp_path)
    names = _names(met)
    path = next(iter(names))
    doc = json.loads(unit_images.etags_path(mark).read_bytes())
    doc["images"][names[path]]["fetched"] -= unit_images.ETAG_TRUST_S
    unit_images.etags_path(mark).write_text(json.dumps(doc))
    _restamp(met)
    met.reset()
    t0 = int(time.time())
    _fetch(tmp_path)
    asked = {p: (sent, s) for p, sent, s in met.log}
    assert asked[path] == (None, 200) and met.moved == len(met.images[path][0])
    assert {s for p, (_, s) in asked.items() if p != path} == {304}
    assert unit_images.read_etags(mark)[names[path]]["fetched"] >= t0


# ---- a kill at any step --------------------------------------------------------------------------

class _Killed(BaseException):
    """A kill: nothing in the loop catches it."""


def test_a_kill_at_any_step_never_leaves_an_etag_for_bytes_not_held(tmp_path, met, monkeypatch):
    """The revision's every durable step (each rename and unlink, the
    transport's included) killed before it and after it; then: each file is
    the old bytes or the new ones, every ETag the ledger names is the one the
    Met gave with the held file's bytes, and the pass resumed lands the new
    unit whole with the new ETags."""
    base = tmp_path / "base"
    mark0, _ = _fetch(base)
    old = {p.name: p.read_bytes() for p in mark0.parent.iterdir()}
    names = _names(met)
    changed = list(names)[:2]                       # two images re-photographed
    for i, path in enumerate(changed):
        met.set_image(path, f"new photograph {i}".encode(), f'"new{i}:0"')
    gone_url = met.obj["additionalImages"][-1]       # one no longer named
    gone = dict(acquire_met.image_names(met.obj))[gone_url]
    met.obj = {**met.obj, "metadataDate": "2026-12-07T04:58:01.027Z",
               "additionalImages": met.obj["additionalImages"][:-1]}
    new_names = _names(met)
    new = {n: met.images[p][0] for p, n in new_names.items()}

    real_replace, real_unlink = os.replace, os.unlink
    steps = {"n": 0, "at": 0, "after": False}

    def killing(fn):
        """Each step counted; the `at`-th killed before it runs, or after."""
        def step(*a, **k):
            steps["n"] += 1
            if steps["n"] == steps["at"] and not steps["after"]:
                raise _Killed
            try:
                return fn(*a, **k)
            finally:
                if steps["n"] == steps["at"]:
                    raise _Killed               # the kill, whatever the step said
        return step
    monkeypatch.setattr(os, "replace", killing(real_replace))
    monkeypatch.setattr(os, "unlink", killing(real_unlink))
    shutil.copytree(base, tmp_path / "count")
    _fetch(tmp_path / "count")
    total = steps["n"]
    assert total >= 8, total

    for at in range(1, total + 1):
        for after in (False, True):
            corpus = tmp_path / f"k{at}{'a' if after else 'b'}"
            shutil.copytree(base, corpus)
            mark = corpus / acquire_met.unit_path(OID)
            steps.update(n=0, at=at, after=after)
            try:
                _fetch(corpus)
                killed = False
            except _Killed:
                killed = True
            steps.update(at=0)
            assert killed, f"step {at} reached"
            where = f"killed {'after' if after else 'before'} step {at} of {total}"
            for name in set(old) | set(new):
                p = mark.parent / name
                if p.is_file() and name in names.values():
                    assert p.read_bytes() in (old.get(name), new.get(name)), f"{where}: {name} torn"
            assert mark.read_bytes() in (old[acquire_met.MARK], met.json()), where
            by_url = {IMAGES + p: p for p in met.images}
            for name, e in unit_images.read_etags(mark).items():
                assert met.history[(by_url[e["url"]], e["etag"])] == (mark.parent / name).read_bytes(), \
                    f"{where}: the ledger names {e['etag']} for bytes that are not the held {name}'s"
            _fetch(corpus)                          # resumed: a revision, the unit still owed
            assert mark.read_bytes() == met.json(), where
            for name, data in new.items():
                assert (mark.parent / name).read_bytes() == data, f"{where}: {name} after the resume"
            assert not (mark.parent / gone).exists(), where
            ledger = unit_images.read_etags(mark)
            assert {n: e["etag"] for n, e in ledger.items()} == \
                {n: met.images[p][1] for p, n in new_names.items()}, where
            assert sorted(p.name for p in mark.parent.iterdir()) == \
                sorted([*new_names.values(), acquire_met.MARK, unit_images.etags_path(mark).name]), where


def test_a_kill_during_a_first_landing_leaves_no_etag_without_its_file(tmp_path, met, monkeypatch):
    """A first landing writes its ETags after its images: a kill at any step
    leaves none, or each beside the bytes it came with; resumed, the unit is
    whole (an image landed before the kill is asked whole at its first
    revision, its ETag recorded then)."""
    real_replace, real_unlink = os.replace, os.unlink
    steps = {"n": 0, "at": 0}

    def killing(fn):
        def step(*a, **k):
            steps["n"] += 1
            try:
                return fn(*a, **k)
            finally:
                if steps["n"] == steps["at"]:
                    raise _Killed               # the kill, whatever the step said
        return step
    monkeypatch.setattr(os, "replace", killing(real_replace))
    monkeypatch.setattr(os, "unlink", killing(real_unlink))
    _fetch(tmp_path / "count")
    total = steps["n"]
    by_url = {IMAGES + p: p for p in met.images}
    for at in range(1, total + 1):
        corpus = tmp_path / f"k{at}"
        steps.update(n=0, at=at)
        with pytest.raises(_Killed):
            _fetch(corpus)
        steps.update(at=0)
        mark = corpus / acquire_met.unit_path(OID)
        for name, e in unit_images.read_etags(mark).items():
            assert met.history[(by_url[e["url"]], e["etag"])] == (mark.parent / name).read_bytes(), at
        _fetch(corpus)
        assert mark.read_bytes() == met.json()
        for path, name in _names(met).items():
            assert (mark.parent / name).read_bytes() == met.images[path][0]
            e = unit_images.read_etags(mark).get(name)
            assert e is None or e["etag"] == met.images[path][1]


# ---- not corpus content ----------------------------------------------------------------------------

def test_the_ledger_moves_neither_the_stamp_nor_the_record_nor_its_origin_hash(tmp_path):
    from tests.origin_coverage import files_read
    root = tmp_path / "c"
    shutil.copytree(CORPUS, root)

    def ref():
        return {int(r.native_id): r for r in SOURCE.discover(DiscoverState(corpus_root=root))}[OID]
    before = ref()
    raw = SOURCE.fetch(before)
    doc = SOURCE.parse(raw)
    mark = Path(before.locator)
    name = acquire_met.image_names(json.loads(mark.read_bytes()))[0][1]
    unit_images._write_etags(mark, {name: {"url": "https://images.metmuseum.org/x", "etag": '"x:0"',
                                           "size": (mark.parent / name).stat().st_size,
                                           "fetched": int(time.time())}})
    ledger = unit_images.etags_path(mark)
    tmp = ledger.with_name(ledger.name + ".tmp")
    tmp.write_bytes(b'{"images": {}}')               # a write a kill left
    later = time.time() + 100_000
    for p in (ledger, tmp):
        os.utime(p, (later, later))
    after = ref()
    assert (after.mtime, after.size) == (before.mtime, before.size), "the stamp does not see it"
    raw2, opened = files_read(SOURCE.fetch, after)
    assert ledger.resolve() not in opened and tmp.resolve() not in opened
    assert raw2.raw_hash == raw.raw_hash and raw2.data == raw.data
    doc2, opened = files_read(SOURCE.parse, raw2)
    assert doc2 == doc and ledger.resolve() not in opened


def test_the_louvres_stamp_skips_the_ledger_too(tmp_path):
    from app.acquire import louvre as al
    from app.plugins.louvre import source as ls
    fix = Path(__file__).resolve().parents[1] / "fixtures" / "louvre" / "cl010062370.json"
    mark = tmp_path / al.unit_path("cl010062370")
    mark.parent.mkdir(parents=True)
    mark.write_bytes(fix.read_bytes())
    (mark.parent / "a.jpg").write_bytes(b"picture")

    def stamp():
        (r,) = ls.LouvreSource().discover(DiscoverState(corpus_root=tmp_path))
        return r.mtime, r.size
    before = stamp()
    unit_images._write_etags(mark, {"a.jpg": {"url": "https://o/a.jpg", "etag": '"1"', "size": 7,
                                              "fetched": int(time.time())}})
    later = time.time() + 100_000
    os.utime(unit_images.etags_path(mark), (later, later))
    assert stamp() == before


def test_strong_etags_only():
    assert unit_images.strong('"589f9f4835adc1:0"') == '"589f9f4835adc1:0"'
    assert unit_images.strong('""') == '""'
    for bad in ('W/"589f9f4835adc1:0"', "589f9f4835adc1:0", '"a"b"', "", None, 7):
        assert unit_images.strong(bad) is None, bad
