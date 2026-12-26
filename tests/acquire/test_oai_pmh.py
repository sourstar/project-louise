"""The OAI-PMH harvest (app/acquire/oai_pmh.py) and Internet Culturale's spec,
through the engine, against a repository served locally that answers as ICCU's
does (its real answers read 2026-12-26): the same token, page, count, errors."""
import hashlib
import json
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape

import pytest

from app.acquire import budget, engine, oai_pmh
from app.acquire.oai_ledger import LEDGER, Ledger
from app.acquire.spec import (AcquisitionSpec, Endpoint, Filter, RateLimit, RemoteFile, Transport,
                              TransportError)
from app.acquire.specs import ACQUIRE_REGISTRY, INTERNETCULTURALE_SPEC
from app.engines import licensing
from app.plugins.base import LicenseClass
from app.plugins.internetculturale import terms
from app.store import db
from tests.acquire.test_engine import _collection

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "internetculturale"
DAY = 86400.0
NOW = 1_798_272_000.0                                  # 2026-12-26T08:00:00Z
PAGE = 5
FORMATS = ("mag", "pico")
WHOLE_FROM = "0001-01-01T00:00:00Z"
_OPEN = ('<?xml version="1.0" encoding="UTF-8" ?><OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
         '<responseDate>{at}</responseDate><request>x</request>')


def stamp(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


class Repository:
    """`records`: {identifier: datestamp}, listed by datestamp as ICCU's are."""

    def __init__(self, n: int) -> None:
        self.now = NOW
        self.records = {f"oai:x:{i:04d}": stamp(NOW - 400 * DAY + i) for i in range(n)}
        self.asked: list[dict[str, str]] = []
        self.before = lambda q: None                   # run before each answer, under the lock
        self.spoil = lambda q, body: body              # what a bad answer is made of
        self.status = lambda q: 200
        self.lock = threading.Lock()

    def edit(self, ident: str) -> None:
        self.records[ident] = stamp(self.now)

    def _error(self, code: str) -> str:
        return f'<error code="{code}">as the origin says it</error></OAI-PMH>'

    def answer(self, q: dict[str, str]) -> bytes:
        out = _OPEN.format(at=stamp(self.now))
        verb = q["verb"]
        if verb == "GetRecord":
            ident = q["identifier"]
            if ident not in self.records:
                return (out + self._error("idDoesNotExist")).encode()
            return (out + f"<GetRecord>{self._record(ident, q['metadataPrefix'])}</GetRecord></OAI-PMH>").encode()
        if "resumptionToken" in q:
            since, _until, _set, offset, prefix = q["resumptionToken"].split("!")
        else:
            since, offset, prefix = q.get("from", WHOLE_FROM), "0", q["metadataPrefix"]
        listed = sorted((d, i) for i, d in self.records.items() if d >= since)
        off = int(offset)
        if off >= len(listed):
            return (out + self._error("badResumptionToken" if "resumptionToken" in q else "noRecordsMatch")).encode()
        page = listed[off:off + PAGE]
        more = off + PAGE < len(listed)
        token = (f'<resumptionToken completeListSize="{len(listed)}" cursor="{off}">'
                 f'{since}!9999-12-31T23:59:59Z!.!{off + PAGE}!{prefix}</resumptionToken>'
                 if more else "<resumptionToken />")
        items = "".join(self._record(i, prefix) if verb == "ListRecords" else self._header(i) for _, i in page)
        return (out + f"<{verb}>{items}{token}</{verb}></OAI-PMH>").encode()

    def _header(self, ident: str) -> str:
        return (f"<header><identifier>{escape(ident)}</identifier>"
                f"<datestamp>{self.records[ident]}</datestamp></header>")

    def _record(self, ident: str, prefix: str) -> str:
        return f"<record>{self._header(ident)}<metadata><{prefix}>{ident}</{prefix}></metadata></record>"

    def count(self, verb: str) -> int:
        return sum(1 for q in self.asked if q["verb"] == verb)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        repo: Repository = self.server.repo             # type: ignore[attr-defined]
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        with repo.lock:
            repo.asked.append(q)
            repo.before(q)
            status = repo.status(q)
            body = repo.spoil(q, repo.answer(q)) if status == 200 else b"no"
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def serve():
    servers = []

    def start(n: int) -> tuple[Repository, str]:
        s = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        s.repo = Repository(n)                          # type: ignore[attr-defined]
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servers.append(s)
        return s.repo, f"http://127.0.0.1:{s.server_address[1]}/OAIHandler"
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch):
    monkeypatch.setattr(oai_pmh, "IN_FLIGHT_S", 1.0)


def _spec(repo: Repository, url: str, **over) -> AcquisitionSpec:
    h = oai_pmh.OaiHarvest(prefixes=FORMATS, token_form=INTERNETCULTURALE_SPEC.inventory.token_form,
                           since_always=WHOLE_FROM, page_size=PAGE, clock=lambda: repo.now)
    d = dict(source_id="fake", transport=Transport.HTTPS,
             endpoints=(Endpoint(transport=Transport.HTTPS, url=url, max_conns=3),),
             inventory=h, unit_fetcher=h, layout="container-files", filters=("oai/*",),
             etiquette=RateLimit(max_conns=3, refusal_statuses=(403, 429)),
             profiles={"full": Filter()}, license_class=LicenseClass.GREEN)
    d.update(over)
    return AcquisitionSpec(**d)


def _pass(coll, spec, **kw):
    con = db.connect(coll)
    try:
        got = engine.run_acquisition(con, coll, spec, "full", **kw)
        got["said"] = [r["message"] for r in con.execute("SELECT message FROM events ORDER BY rowid")]
        return got
    finally:
        con.close()


def _runs(coll) -> list[Path]:
    return sorted((coll.corpus_dir / "oai").glob("2*"))


def _done(coll, n: int = -1) -> dict | None:
    p = _runs(coll)[n] / "complete.json"
    return json.loads(p.read_bytes()) if p.is_file() else None


def _held(coll, prefix: str) -> set[str]:
    """The identifiers in the files themselves, not in the ledger."""
    out = set()
    for p in (coll.corpus_dir / "oai").glob(f"*/{prefix}/**/*.xml.zst"):
        raw = oai_pmh.unpacked(p)
        verb = "GetRecord" if "/record/" in p.as_posix() else "ListRecords"
        out |= {h.identifier for h in oai_pmh.read_answer(raw, verb).heads}
    return out


# ---- a whole harvest -------------------------------------------------------------

def test_every_record_is_held_in_both_formats_and_the_next_pass_asks_nothing(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    got = _pass(coll, spec)
    assert (got["fetched"], got["failed"]) == (11, 0), "5 pages of each format and the completion"
    assert _held(coll, "mag") == _held(coll, "pico") == set(repo.records)
    done = _done(coll)
    assert done["held"] == done["listed"] == {"mag": 23, "pico": 23} and not done["walked"]
    assert repo.count("GetRecord") == 0
    n = len(repo.asked)
    assert _pass(coll, spec)["fetched"] == 0
    assert len(repo.asked) == n, "a complete harvest that is not due asks the origin nothing"


def test_a_page_is_the_origins_bytes(serve, tmp_path):
    repo, url = serve(7)
    coll = _collection(tmp_path)
    _pass(coll, _spec(repo, url))
    page = oai_pmh.unpacked((_runs(coll)[0] / "mag" / "00000005.xml.zst"))
    assert page == repo.answer({"verb": "ListRecords",
                                "resumptionToken": f"{WHOLE_FROM}!9999-12-31T23:59:59Z!.!5!mag"})


def test_a_stopped_pass_resumes_after_its_last_page(serve, tmp_path):
    repo, url = serve(40)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    stop = threading.Event()

    def before(q):
        if repo.count("ListRecords") == 6:
            stop.set()
    repo.before = before
    _pass(coll, spec, stop=stop)
    held = sorted(p.name for p in _runs(coll)[0].glob("*/*.xml.zst"))
    assert 0 < len(held) < 16 and _done(coll) is None
    assert not list(coll.corpus_dir.rglob("*.tmp"))
    repo.asked.clear()
    _pass(coll, spec)
    assert _done(coll)["held"] == {"mag": 40, "pico": 40}
    assert repo.count("ListRecords") == 16 - len(held), "the pages on disk are not asked again"
    assert len(_runs(coll)) == 1, "the same run goes on"


# ---- what is refused -------------------------------------------------------------

@pytest.mark.parametrize("spoil,why", [
    (lambda b: b[:-40], None),              # cut every time: the origin's episode, deferred with no error
    (lambda b: b.replace(b"</header>", b"", 1), "malformed"),
    (lambda b: b.replace(b'cursor="5"', b'cursor="0"'), "says it starts at 0"),
    (lambda b: b.replace(b"!10!mag", b"!11!mag"), "another form"),
    (lambda b: b.replace(b"<metadata>", b"<about>", 1).replace(b"</metadata>", b"</about>", 1),
     "without its metadata"),
    (lambda b: _OPEN.format(at=stamp(NOW)).encode() + b'<error code="badArgument">no</error></OAI-PMH>',
     "badArgument"),
])
def test_a_page_that_is_not_the_page_asked_is_not_landed(serve, tmp_path, spoil, why):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    repo.spoil = lambda q, b: spoil(b) if q["verb"] == "ListRecords" and "!5!mag" in q.get(
        "resumptionToken", "") else b
    got = _pass(coll, spec)
    con = db.connect(coll)
    error = con.execute("SELECT error FROM fetch_files WHERE fetch_done=0 AND rel_path LIKE '%mag/00000005%'"
                        ).fetchone()["error"]
    con.close()
    assert (error is None) if why is None else (why in error), error
    assert not (_runs(coll)[0] / "mag" / "00000005.xml.zst").exists() and _done(coll) is None
    assert got["fetched"] == 9, "the other pages landed"


def test_an_answer_cut_once_is_asked_again(serve, tmp_path):
    repo, url = serve(12)
    coll = _collection(tmp_path)
    cut = []

    def spoil(q, b):
        if q["verb"] == "ListRecords" and not cut:
            cut.append(q)
            return b[:-10]
        return b
    repo.spoil = spoil
    assert _pass(coll, _spec(repo, url))["failed"] == 0
    assert cut and _done(coll)["held"] == {"mag": 12, "pico": 12}


def test_a_refusal_is_a_deferral_and_no_error_is_written(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    repo.status = lambda q: 403 if q["verb"] == "ListRecords" else 200
    got = _pass(coll, spec)
    con = db.connect(coll)
    assert con.execute("SELECT count(*) FROM fetch_files WHERE error IS NOT NULL").fetchone()[0] == 0
    con.close()
    assert got["failed"] == 0 and _done(coll) is None


def test_an_empty_archive_is_the_origins_episode(serve, tmp_path):
    repo, url = serve(0)
    coll = _collection(tmp_path)
    with pytest.raises(TransportError, match="does not empty"):
        _pass(coll, _spec(repo, url))
    assert not _runs(coll)


# ---- nothing is skipped in silence -----------------------------------------------

def _edited_while_it_runs(repo: Repository, ident: str, at_page: int) -> None:
    """`ident`, already harvested, is edited: it moves to the list's end, and
    the record that began the next page falls to the end of this one."""
    done = []

    def before(q):
        # `mag`'s first page is in, and some `mag` page is not: one falls, whatever
        # order the threads ask in
        first = any(a.get("resumptionToken", "").endswith("!0!mag") for a in repo.asked[:-1])
        if not done and first and q["verb"] == "ListRecords" and repo.count("ListRecords") >= at_page:
            done.append(1)
            repo.edit(ident)
    repo.before = before


def test_a_record_that_falls_between_two_pages_is_found_and_asked_by_name(serve, tmp_path):
    repo, url = serve(40)
    coll = _collection(tmp_path)
    spec = _spec(repo, url, etiquette=RateLimit(max_conns=1),
                 endpoints=(Endpoint(transport=Transport.HTTPS, url=url, max_conns=1),))
    _edited_while_it_runs(repo, "oai:x:0001", at_page=5)     # pages 0 and 5 of both formats are in
    got = _pass(coll, spec)
    if _done(coll) is None:                              # one connection: the last unit may hold it first
        got = _pass(coll, spec)
    done = _done(coll)
    assert done and done["walked"] and done["held"] == done["listed"] == {"mag": 40, "pico": 40}, got["said"]
    assert _held(coll, "mag") == _held(coll, "pico") == set(repo.records)
    # as many fall as pages were asked after the edit out of the list's order:
    # each is asked by name, and no record a page brought is
    for p in FORMATS:
        named = {q["identifier"] for q in repo.asked if q["verb"] == "GetRecord" and q["metadataPrefix"] == p}
        paged = {h.identifier for f in _runs(coll)[0].glob(f"{p}/*.xml.zst")
                 for h in oai_pmh.read_answer(oai_pmh.unpacked(f), "ListRecords").heads}
        assert named == set(repo.records) - paged - {"oai:x:0001"}, p
        assert named or p != "mag"
    edited = [oai_pmh.Head("oai:x:0001", stamp(NOW))]
    assert all(Ledger(coll.corpus_dir).holds(p, edited) for p in FORMATS), "its new version, not the old one"
    assert any("no page brought" in m for m in got["said"])


def test_a_count_that_never_agrees_leaves_the_run_open(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    repo.spoil = lambda q, b: b.replace(b'completeListSize="23"', b'completeListSize="24"')
    got = _pass(coll, spec)
    assert _done(coll) is None and got["failed"] == 0
    assert any("stays open: held 23 mag, 23 pico, the origin lists 24 mag, 24 pico" in m for m in got["said"])
    repo.spoil = lambda q, b: b
    _pass(coll, spec)
    assert _done(coll)["held"] == {"mag": 23, "pico": 23}, "the next pass goes on with the same run"


def _broken(repo: Repository, *idents: str) -> None:
    """Listed records that do not exist, as two of ICCU's: every page of
    records over one answers 500, `GetRecord` says idDoesNotExist."""
    def status(q):
        if q["verb"] != "ListRecords" or "resumptionToken" not in q:
            return 200
        off = int(q["resumptionToken"].split("!")[3])
        since = q["resumptionToken"].split("!")[0]
        page = sorted((d, i) for i, d in repo.records.items() if d >= since)[off:off + PAGE]
        return 500 if any(i in idents for _d, i in page) else 200
    repo.status = status
    say = repo.answer
    repo.answer = lambda q: ((_OPEN.format(at=stamp(repo.now)) + repo._error("idDoesNotExist")).encode()
                             if q["verb"] == "GetRecord" and q["identifier"] in idents else say(q))


def test_a_page_one_record_breaks_gives_all_its_others(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _broken(repo, "oai:x:0007")
    got = _pass(coll, spec)
    if _done(coll) is None:                              # its records arrived after the last unit's wait
        got = _pass(coll, spec)
    assert _held(coll, "mag") == _held(coll, "pico") == set(repo.records) - {"oai:x:0007"}
    done = _done(coll)
    assert done["held"] == {"mag": 22, "pico": 22} and done["listed"] == {"mag": 23, "pico": 23}
    assert done["unserved"] == {"mag": ["oai:x:0007"], "pico": ["oai:x:0007"]} and not done["walked"]
    assert any("1 mag, 1 pico" in m and "does not serve" in m for m in got["said"]), got["said"]
    n = len(repo.asked)
    assert _pass(coll, spec)["fetched"] == 0 and len(repo.asked) == n, "the broken page is not asked for again"


def test_a_page_is_not_given_up_where_the_origin_does_not_say_why(serve, tmp_path):
    """500 to the page and to one of its records too: nothing says that the
    record does not exist, so the page is asked for again."""
    repo, url = serve(12)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _broken(repo, "oai:x:0007")
    page = repo.status
    repo.status = lambda q: 500 if q.get("identifier") == "oai:x:0008" else page(q)
    _pass(coll, spec)
    assert _done(coll) is None and not list((coll.corpus_dir / "oai").rglob("*.unserved.json"))
    assert not (_runs(coll)[0] / "mag" / "00000005.xml.zst").is_file(), "the page is still to be fetched"
    assert {"oai:x:0005", "oai:x:0006"} <= _held(coll, "mag"), "what came by name stands"


def test_an_unserved_record_that_comes_or_goes_is_counted_no_more(serve, tmp_path):
    repo, url = serve(12)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    say = repo.answer
    _broken(repo, "oai:x:0007")
    for _ in range(3):
        if not _runs(coll) or _done(coll) is None:
            _pass(coll, spec)
    assert _done(coll)["unserved"]["mag"] == ["oai:x:0007"]
    repo.now += 40 * DAY                                 # past the monthly walk
    repo.status, repo.answer = (lambda q: 200), say
    repo.edit("oai:x:0007")                              # repaired at the origin
    for _ in range(3):
        if len(_runs(coll)) < 2 or _done(coll) is None:
            _pass(coll, spec)
    done = _done(coll)
    assert done["held"] == done["listed"] == {"mag": 12, "pico": 12}
    assert done["unserved"] == {"mag": [], "pico": []}


def test_records_deleted_while_it_runs_are_confirmed_one_by_one(serve, tmp_path):
    repo, url = serve(40)
    coll, spec = _collection(tmp_path), _spec(repo, url)

    def before(q):
        if q["verb"] == "ListRecords" and repo.count("ListRecords") == 16:
            for i in range(6):                           # the last page of each is past the end now
                repo.records.pop(f"oai:x:{i:04d}", None)
    repo.before = before
    got = _pass(coll, spec)
    if _done(coll) is None:                              # a page past the end arrived after the wait
        got = _pass(coll, spec)
    done = _done(coll)
    assert done["held"] == done["listed"] == {"mag": 34, "pico": 34}, got["said"]
    assert set(repo.records) <= _held(coll, "mag")


# ---- updates ---------------------------------------------------------------------

def test_a_week_later_only_what_changed_is_asked(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _pass(coll, spec)
    repo.now += 6 * DAY
    repo.asked.clear()
    _pass(coll, spec)
    assert not repo.asked, "not due"
    repo.now += 2 * DAY
    repo.edit("oai:x:0003")
    repo.records["oai:x:new"] = stamp(repo.now)
    _pass(coll, spec)
    assert len(_runs(coll)) == 2
    done = _done(coll)
    assert done["held"] == done["listed"] == {"mag": 24, "pico": 24} and not done["walked"]
    whole = [q for q in repo.asked if q["verb"] == "ListRecords" and WHOLE_FROM in q.get("resumptionToken", "")]
    assert not whole, "no page of the whole archive is asked again"


def test_an_update_with_no_news_completes(serve, tmp_path):
    repo, url = serve(8)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _pass(coll, spec)
    repo.now += 8 * DAY
    _pass(coll, spec)
    assert len(_runs(coll)) == 2 and _done(coll)["held"] == {"mag": 8, "pico": 8}


def test_a_deletion_is_looked_for_monthly_and_confirmed(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _pass(coll, spec)
    del repo.records["oai:x:0007"]
    repo.now += 8 * DAY
    _pass(coll, spec)
    done = _done(coll)
    assert done["held"]["mag"] == 23 and done["listed"]["mag"] == 22 and not done["walked"]
    repo.now += 24 * DAY                                 # 32 since the lists last agreed
    _pass(coll, spec)
    done = _done(coll)
    assert done["walked"] and done["held"] == done["listed"] == {"mag": 22, "pico": 22}
    assert repo.count("GetRecord") == 1, "asked once, the one the list no longer names"
    assert "oai:x:0007" in _held(coll, "mag"), "its file stays: what it was is not erased"
    repo.records["oai:x:0007"] = stamp(repo.now)         # it comes back
    repo.now += 8 * DAY
    _pass(coll, spec)
    assert _done(coll)["held"] == {"mag": 23, "pico": 23}


# ---- what is on disk is what is done ---------------------------------------------

def test_a_lost_ledger_and_a_lost_manifest_cost_no_request(serve, tmp_path):
    repo, url = serve(23)
    coll, spec = _collection(tmp_path), _spec(repo, url)
    _pass(coll, spec)
    before = Ledger(coll.corpus_dir).counts(FORMATS)
    for p in (coll.corpus_dir / LEDGER).parent.glob("ledger.sqlite*"):
        p.unlink()
    for p in coll.manifest_path.parent.glob(coll.manifest_path.name + "*"):
        p.unlink()
    (_runs(coll)[0] / "complete.json").unlink()
    repo.asked.clear()
    got = _pass(coll, spec)
    assert got["adopted"] == 10 and repo.count("GetRecord") == 0
    assert all(q["verb"] == "ListIdentifiers" or "from" in q or not q["resumptionToken"].startswith("0001")
               for q in repo.asked), "the pages on disk are adopted, not asked again"
    assert Ledger(coll.corpus_dir).counts(FORMATS) == before == {"mag": 23, "pico": 23}


def test_the_ledger_keeps_the_newest_version_whatever_the_order(tmp_path):
    led = Ledger(tmp_path)
    led.record("mag", "oai/b/mag/1.xml.zst", [oai_pmh.Head("i", "2026-02-01T00:00:00Z")])
    led.record("mag", "oai/a/mag/1.xml.zst", [oai_pmh.Head("i", "2025-02-01T00:00:00Z")])
    assert led.holds("mag", [oai_pmh.Head("i", "2026-02-01T00:00:00Z")])
    assert not led.holds("mag", [oai_pmh.Head("i", "2026-03-01T00:00:00Z")])


# ---- the platform's rules --------------------------------------------------------

def test_every_byte_draws_from_the_budget(serve, tmp_path, monkeypatch):
    repo, url = serve(23)
    drawn = []
    monkeypatch.setattr(budget, "acquire_bytes", lambda n: drawn.append(n))
    sent = []
    repo.spoil = lambda q, b: (sent.append(len(b)), b)[1]
    _pass(_collection(tmp_path), _spec(repo, url))
    assert sum(drawn) == sum(sent) > 0


def test_nothing_is_asked_before_the_acknowledgement(serve, tmp_path):
    repo, url = serve(5)
    spec = _spec(repo, url, license_class=LicenseClass.YELLOW,
                 terms_text_path=INTERNETCULTURALE_SPEC.terms_text_path)
    with pytest.raises(engine.LicenseAckRequiredError):
        _pass(_collection(tmp_path), spec)
    assert repo.asked == []


def test_a_record_is_fetched_again_by_its_name(serve, tmp_path):
    """records-vs-origin: its identifier, in every format, into one folder; a
    second ask of one check costs nothing."""
    repo, url = serve(5)
    spec = _spec(repo, url)
    folder, moved = spec.unit_fetcher.refetch(spec, "oai:x:0002", tmp_path)
    for p in FORMATS:
        path = oai_pmh.asked_again(tmp_path, p, "oai:x:0002")
        assert path.parent == folder
        got = oai_pmh.read_answer(oai_pmh.unpacked(path), "GetRecord")
        assert [h.identifier for h in got.heads] == ["oai:x:0002"]
    assert moved > 0 and repo.count("GetRecord") == 2
    assert spec.unit_fetcher.refetch(spec, "oai:x:0002", tmp_path) == (folder, 0)
    assert repo.count("GetRecord") == 2


def test_a_record_the_origin_no_longer_has_is_missing_there(serve, tmp_path):
    repo, url = serve(5)
    spec = _spec(repo, url)
    with pytest.raises(FileNotFoundError, match="idDoesNotExist"):
        spec.unit_fetcher.refetch(spec, "oai:x:0099", tmp_path)


# ---- Internet Culturale ----------------------------------------------------------

def test_the_spec_is_registered_yellow_and_asks_both_formats():
    spec = ACQUIRE_REGISTRY["internetculturale"]
    assert spec is INTERNETCULTURALE_SPEC and spec.license_class is LicenseClass.YELLOW
    assert spec.inventory is spec.unit_fetcher and spec.inventory.prefixes == ("mag", "pico")
    assert spec.inventory._token("pico", 1278600, None) == \
        "0001-01-01T00:00:00Z!9999-12-31T23:59:59Z!.!1278600!pico"
    assert licensing.terms_sha256(spec.terms_text_path)


def test_the_demo_is_the_first_pages_of_each_format_and_no_completion():
    spec = INTERNETCULTURALE_SPEC
    run = "oai/20261226T080000Z"
    files = [RemoteFile(rel_path=f"{run}/{p}/{o:08d}.xml.zst") for p in FORMATS for o in range(0, 1500, 100)]
    files.append(RemoteFile(rel_path=f"{run}/complete.json"))
    got = engine._apply_filters(files, spec.filters, spec.profiles["demo"])
    assert len(got) == 20 and all(f.rel_path.split("/")[3] < "00001000" for f in got)
    assert len(engine._apply_filters(files, spec.filters, spec.profiles["full"])) == 31


def test_the_origins_own_answers_are_read():
    """Real answers, 2026-12-26, their records cut to the first and the last."""
    page = oai_pmh.read_answer((FIX / "mag-page.xml").read_bytes(), "ListRecords")
    assert page.total == 1278645 and page.cursor == 0 and len(page.heads) == 2
    assert page.token == "0001-01-01T00:00:00Z!9999-12-31T23:59:59Z!.!100!mag"
    assert page.at == "2026-12-26T07:23:27Z"
    last = oai_pmh.read_answer((FIX / "last-identifiers.xml").read_bytes(), "ListIdentifiers")
    assert last.token is None and len(last.heads) == 45
    with pytest.raises(oai_pmh.OaiError) as e:
        oai_pmh.read_answer((FIX / "no-such-record.xml").read_bytes(), "GetRecord")
    assert e.value.code == "idDoesNotExist"


def test_the_terms_are_composed_from_the_origins_pages():
    held = INTERNETCULTURALE_SPEC.terms_text_path.read_bytes()
    pages = [(FIX / n).read_bytes() for n in ("termini-d-uso.html", "by-nc-sa-3.0-it.html")]
    assert held == terms.compose(*pages)
    assert [hashlib.sha256(p).hexdigest()[:8] for p in pages] == ["837a19ca", "2f7a00b5"]
    text = held.decode("utf-8")
    for clause in ("CC0 1.0 Universal", "by-nc-sa/3.0/it/deed.it", "Non-commerciale: l’utente non può",
                   "a. Tu puoi distribuire", "f. Al fine di evitare dubbi", "Art. 8 -"):
        assert clause in text, clause
    assert b"\r" not in held


# ---- the command that harvests before the collection exists ----------------------

def test_the_command_asks_for_the_acknowledgement_then_harvests(serve, tmp_path, monkeypatch, capsys):
    from tools import harvest_origin
    repo, url = serve(23)
    spec = _spec(repo, url, source_id="fake", license_class=LicenseClass.YELLOW,
                 terms_text_path=INTERNETCULTURALE_SPEC.terms_text_path)
    monkeypatch.setitem(ACQUIRE_REGISTRY, "fake", spec)
    monkeypatch.setattr("app.hold.records_fetch.route_stop_signals", lambda h=None: None)
    monkeypatch.setattr("app.hold.records_fetch.hangup_is_ctrl_c", lambda: None)
    out = tmp_path / "h"
    assert harvest_origin.main(["fake", str(out)]) == 2 and repo.asked == []
    sha = licensing.terms_sha256(spec.terms_text_path)
    assert sha in capsys.readouterr().err
    assert harvest_origin.main(["fake", str(out), "--ack", "0" * 64]) == 2 and repo.asked == []
    assert harvest_origin.main(["fake", str(out), "--ack", sha, "--dry-run"]) == 0
    assert repo.count("ListRecords") == 0 and not list(out.rglob("run.json"))
    repo.status = lambda q: 403 if q["verb"] == "ListRecords" else 200
    assert harvest_origin.main(["fake", str(out)]) == 3, "not complete: the supervisor runs it again"
    repo.status = lambda q: 200
    from app.transfer import manager
    monkeypatch.setattr(manager.get_manager(), "cooled_for", lambda key: 0.0)      # its cool-down is over
    assert harvest_origin.main(["fake", str(out)]) == 0
    assert list(out.glob("corpus/oai/*/complete.json"))
