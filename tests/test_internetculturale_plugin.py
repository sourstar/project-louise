"""app/plugins/internetculturale: harvested pages into records, on real
records of the harvest of 2026-12-26 (tests/fixtures/internetculturale/
records-*.xml, one a case, named in records.json)."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from app.acquire import oai_pmh
from app.acquire.oai_ledger import LEDGER, Head, Ledger
from app.engines import plugin_io
from app.plugins.base import DiscoverState, DocRef, ScanStopped, UnindexableDocument
from app.plugins.internetculturale import SOURCE as SRC, card, oai, pairing, source

FIX = Path(__file__).parent / "fixtures" / "internetculturale"
CASES: dict[str, str] = json.loads((FIX / "records.json").read_text(encoding="utf-8"))
RAW = {p: (FIX / f"records-{p}.xml").read_bytes() for p in pairing.FORMATS}
HEAD, TAIL = RAW["mag"][:RAW["mag"].index(b"<record>")], b"</ListRecords></OAI-PMH>"
RECORDS = {p: {re.search(rb"<identifier>(.*?)</identifier>", r)[1].decode(): r
               for r in re.findall(rb"<record>.*?</record>", RAW[p], re.S)} for p in pairing.FORMATS}
IDS = list(RECORDS["mag"])
RUN, UPDATE = "20261226T082531Z", "20270102T080000Z"


def _page(root: Path, prefix: str, ids, *, name="00000000", run=RUN, edit=lambda b: b, at=None) -> str:
    """A harvested page, landed and in the ledger as the harvest does it."""
    rel = f"oai/{run}/{prefix}/{name}.xml.zst"
    data = HEAD + b"".join(edit(RECORDS[prefix][i]) for i in ids) + TAIL
    oai_pmh._land(root / rel, oai_pmh._packed(data))
    heads = oai_pmh.read_answer(data, "ListRecords").heads
    Ledger(root).record(prefix, rel, [Head(h.identifier, at or h.datestamp) for h in heads])
    return rel


def _corpus(root: Path, ids=None) -> Path:
    for p in pairing.FORMATS:
        _page(root, p, ids or IDS)
    return root


def _scan(root: Path, state_dir: Path | None = None, **kw) -> list[DocRef]:
    """A whole scan, its rows committed as the platform's are."""
    if state_dir is not None:
        state_dir.mkdir(exist_ok=True)
    st = DiscoverState(corpus_root=root, state_dir=state_dir, **kw)
    refs = []
    for r in SRC.discover(st):
        refs.append(r)
        st.received += 1
    st.committed = st.received
    for f in st.on_commit:
        f()
    return refs


def _ids(refs) -> list[str]:
    return [r.locator.split("::")[-1] for r in refs]


def _doc(root: Path, ident: str):
    ref = next(r for r in _scan(root) if r.locator.endswith("::" + ident))
    return SRC.parse(SRC.fetch(ref))


@pytest.fixture(scope="module")
def docs(tmp_path_factory):
    root = _corpus(tmp_path_factory.mktemp("ic"))
    return {r.locator.split("::")[-1]: SRC.parse(SRC.fetch(r)) for r in _scan(root)}


@pytest.fixture
def case(docs):
    return lambda name: docs[CASES[name]]


# ---- the record --------------------------------------------------------------------

def test_one_record_of_each_kind_with_the_same_fields(docs, case):
    for kind in card.KINDS:
        assert case(f"kind-{kind}").extra["kind"] == kind
    for ident, d in docs.items():
        assert tuple(d.extra) == source.EXTRA_KEYS and d.extra["identifier"] == ident
        assert d.uid == f"internetculturale:{source.native_id_of(ident)}"
        assert d.extra["library"] and d.extra["url"].startswith("https://www.internetculturale.it/")
        assert d.keys == [] and json.dumps(d.extra, ensure_ascii=False)


def _said(form: bytes) -> tuple[list[str], list[str]]:
    """Every text and attribute value of a `<metadata>`, read by another road."""
    root = ET.fromstring(b'<u xmlns="http://www.openarchives.org/OAI/2.0/">' + form + b"</u>")
    texts, attributes = [], []
    for e in root.iter():
        texts += [t for t in (oai._text(e.text), oai._text(e.tail)) if t]
        attributes += [oai._text(v) for k, v in e.attrib.items() if not k.endswith("}schemaLocation")]
    return sorted(texts), sorted(attributes)


def _kept(value) -> tuple[list[str], list[str]]:
    texts, attributes, todo = [], [], [value]
    while todo:
        v = todo.pop()
        if isinstance(v, dict):
            for k, x in v.items():
                if k.startswith("@"):
                    attributes.append(x)
                elif k == "#":
                    texts += x.split("\n")
                else:
                    todo.append(x)
        elif isinstance(v, list):
            todo += v
        elif v:
            texts += v.split("\n")
    return sorted(texts), sorted(attributes)


def test_every_field_of_both_formats_reaches_the_record(docs):
    """Invariant 11: nothing the origin says of the entry is left out."""
    for ident, d in docs.items():
        for p in pairing.FORMATS:
            form = re.search(rb"<metadata.*</metadata>", RECORDS[p][ident], re.S)[0]
            texts, attributes = _said(form)
            assert _kept(d.extra[p]) == (sorted(x for t in texts for x in t.split("\n")), attributes), (ident, p)
        assert not source._foreign(d.extra["mag"]) and not source._foreign(d.extra["pico"])


def test_a_newspaper_issue_belongs_to_its_title_and_has_its_own_year(case):
    d = case("issue-of-a-run")
    run, own = oai.words(d.extra["mag"], "bib", "dc:date"), oai.words(d.extra["mag"], "bib", "piece", "year")
    assert d.date == own[0] and d.date not in run and d.extra["date_span"] == f"{own[0]}/{own[0]}"
    assert d.extra["level"] == "s" and d.extra["part_of"][0]["title"] == d.title
    assert d.extra["part_of"][0]["id"] == d.extra["catalogue_ids"][0]
    ocr = case("issue-with-ocr")
    assert ocr.extra["mag"]["ocr"], "the scans' text files are listed, for a later step-sister"
    assert "ocr" not in ocr.sections[0][1].lower() and ".jpg" not in ocr.sections[0][1].lower()


def test_an_article_takes_its_year_from_the_issue_it_is_in(case):
    d = case("article-of-an-issue")
    belongs = d.extra["part_of"][0]
    assert d.date == f"{belongs['year']}" and belongs["issue"] and belongs["id"]
    assert f"Fa parte di: {belongs['title']}" in d.sections[0][1]


def test_a_private_recording_says_so_and_keeps_its_people(case):
    assert case("private-sound").extra["access"] == "private" and case("kind-maps").extra["access"] == "open"
    song = case("neapolitan")
    assert song.language == "nap" and song.extra["languages"] == ["nap"]
    people = case("people").extra["people"]
    assert {"interprete"} <= {p["role"] for p in people} and any(p["dates"] for p in people)


def test_what_is_not_stated_is_absent_and_counted(case):
    d = case("no-title")
    assert re.fullmatch(r"\[.+ ; .+, \d{4}\]", d.title) and "no-title" in [i.code for i in d.issues]
    assert not card.stated(d.extra["mag"], d.extra["pico"], "title"), "supplied, and said so by its brackets"
    d = case("bad-date")
    assert d.date is None and d.extra["date_span"] is None and "date-not-read" in [i.code for i in d.issues]
    d = case("century")
    assert d.date is None and re.fullmatch(r"\d\d01/\d\d\d\d", d.extra["date_span"])
    assert case("anonymous").creators == ["anonymous"]
    assert "anonymous" not in case("anonymous").sections[0][1]
    for d in map(case, CASES):
        assert {i.code for i in d.issues} <= set(source.ISSUES)


def test_the_text_is_the_catalogues_words_a_line_a_field(case):
    d = case("maps-by-term")
    (heading, text), = d.sections
    lines = text.split("\n")
    assert heading == "" and lines[0] == d.title and f"Biblioteca: {d.extra['holder']}" in lines
    assert "http" not in text


def test_a_hit_names_the_library_and_links_its_page(case):
    d = case("iiif")
    a = SRC.attribution({"extra": d.extra})
    assert a["by"] == f"{d.extra['library']}, Internet Culturale (ICCU)"
    assert a["link"] == d.extra["url"] and a["license"] == "CC-BY-NC-SA-3.0-IT"


def test_a_records_native_id_is_a_whole_number_of_its_name():
    ids = {source.native_id_of(i) for i in IDS}
    assert len(ids) == len(IDS) and all(0 < int(n) < 2 ** 63 for n in ids)
    want = int.from_bytes(hashlib.blake2b(IDS[0].encode(), digest_size=8).digest(), "big") >> 1
    assert source.native_id_of(IDS[0]) == str(want)


# ---- two formats, one record ---------------------------------------------------------

def test_a_corpus_not_harvested_yet_has_no_records(tmp_path):
    assert _scan(tmp_path) == []


@pytest.mark.parametrize("first, second", [("mag", "pico"), ("pico", "mag")])
def test_a_record_in_one_format_waits_for_the_other_and_is_no_error(tmp_path, first, second):
    said = []
    _page(tmp_path / "c", first, IDS[:3])
    assert _scan(tmp_path / "c", tmp_path / "s", log=said.append) == []
    assert bool(said) == (first == "mag"), "said once, from the format harvested first"
    _page(tmp_path / "c", second, IDS[:3])
    refs = _scan(tmp_path / "c", tmp_path / "s")
    assert sorted(_ids(refs)) == sorted(IDS[:3]) and not any(r.error for r in refs)


def test_the_pages_are_paired_by_name_never_by_place(tmp_path):
    _page(tmp_path, "mag", IDS[:4])
    _page(tmp_path, "pico", IDS[2:6][::-1])
    _page(tmp_path, "pico", IDS[:2], name="00000100")
    refs = _scan(tmp_path)
    assert sorted(_ids(refs)) == sorted(IDS[:4])
    for r in refs:
        assert SRC.parse(SRC.fetch(r)).extra["identifier"] == r.locator.split("::")[-1]


def _complete(root: Path, run: str, since=None, done=True) -> None:
    at = root / "oai" / run
    at.mkdir(parents=True, exist_ok=True)
    (at / "run.json").write_text(json.dumps({"since": since}))
    if done:
        (at / "complete.json").write_text("{}")


@pytest.mark.parametrize("name, run, since", [("tail/2026-12-27/00000000", RUN, None),
                                              ("00000000", UPDATE, "2026-12-26T00:00:00Z")])
def test_a_correction_counts_when_its_run_is_whole(tmp_path, name, run, since):
    """Never the new `mag` with the old `pico`: a run's later files wait for
    `complete.json`."""
    root, st, ident = _corpus(tmp_path / "c"), tmp_path / "s", CASES["kind-books"]
    _complete(root, RUN, done=False)
    _complete(root, run, since, done=False)
    assert len(_scan(root, st)) == len(IDS)
    before = _doc(root, ident)

    def edit(b):
        return b.replace(b"</dc:title>", b" corretto</dc:title>")
    _page(root, "mag", [ident], name=name, run=run, edit=edit, at="2026-12-27T00:00:00Z")
    assert _scan(root, st) == []
    _page(root, "pico", [ident], name=name, run=run, edit=edit, at="2026-12-27T00:00:00Z")
    assert _scan(root, st) == []
    _complete(root, run, since)
    ref, = _scan(root, st)
    after = SRC.parse(SRC.fetch(ref))
    assert after.title == before.title + " corretto" and after.uid == before.uid and after.raw_hash != before.raw_hash
    assert _scan(root, st) == []


def test_a_withdrawn_record_is_said_deleted_and_is_not_given(tmp_path):
    root = _corpus(tmp_path)
    Ledger(root).gone(IDS[0], "2027-01-01T00:00:00Z")
    refs = _scan(root)
    gone = [r for r in refs if r.deleted]
    assert [r.native_id for r in gone] == [source.native_id_of(IDS[0])] and gone[0].extra["reason"] == "withdrawn"
    assert IDS[0] not in _ids(r for r in refs if not r.deleted) and len(refs) == len(IDS)


# ---- the scan ------------------------------------------------------------------------

def test_a_second_scan_opens_no_page(tmp_path, monkeypatch):
    root = _corpus(tmp_path / "c")
    assert len(_scan(root, tmp_path / "s")) == len(IDS)
    monkeypatch.setattr(oai, "page", lambda p: pytest.fail(f"opened {p}"))
    assert _scan(root, tmp_path / "s") == []


def test_a_scan_stopped_between_pages_loses_nothing(tmp_path):
    root = tmp_path / "c"
    for k in range(3):
        for p in pairing.FORMATS:
            _page(root, p, IDS[4 * k:4 * k + 4], name=f"{k:08d}")
    stop, got = threading.Event(), []
    (tmp_path / "s").mkdir()
    st = DiscoverState(corpus_root=root, state_dir=tmp_path / "s", stop=stop)
    with pytest.raises(ScanStopped):
        for r in SRC.discover(st):
            got.append(r)
            st.received += 1
            if len(got) == 6:
                stop.set()
    st.committed = st.received
    for f in st.on_commit:
        f()
    rest = _scan(root, tmp_path / "s")
    assert {*_ids(got), *_ids(rest)} == set(IDS[:12]) and len(rest) < 12, "it goes on from its last whole page"


def test_a_corpus_without_its_ledger_is_read_into_one(tmp_path):
    root = _corpus(tmp_path)
    for f in (root / "oai").glob("ledger.sqlite*"):
        f.unlink()
    assert len(_scan(root)) == len(IDS) and (root / LEDGER).is_file()


def test_a_damaged_page_is_the_pages_error_and_no_records(tmp_path):
    root = _corpus(tmp_path, IDS[:3])
    rel = _page(root, "mag", IDS[3:5], name="00000100")
    _page(root, "pico", IDS[3:5], name="00000100")
    (root / rel).write_bytes(b"not zstd")
    refs = _scan(root)
    bad = [r for r in refs if r.error]
    assert [(r.scope, r.locator) for r in bad] == [("container", str(root / rel))]
    assert set(IDS[:3]) <= set(_ids(r for r in refs if not r.error))


# ---- the origin ----------------------------------------------------------------------

def test_parse_reads_only_what_fetch_hashed(tmp_path):
    from tests.origin_coverage import assert_covered
    root = _corpus(tmp_path)
    ref = _scan(root)[0]
    assert_covered(SRC, ref, tmp_path)
    raw = SRC.fetch(ref)
    assert raw.raw_hash == hashlib.blake2b(raw.data, digest_size=16).hexdigest()


def test_the_hash_covers_the_library_and_both_formats_and_no_datestamp(tmp_path):
    ident = CASES["kind-books"]
    hashes = {}
    for name, prefix, edit in (
            ("same", "mag", lambda b: b),
            ("datestamp", "pico", lambda b: re.sub(rb"<datestamp>.*?</datestamp>", b"<datestamp>2027-01-01T00:00:00Z</datestamp>", b)),
            ("library", "mag", lambda b: b.replace(b"<setSpec>", b"<setSpec>x_", 1)),
            ("mag", "mag", lambda b: b.replace(b"</dc:title>", b"!</dc:title>", 1)),
            ("pico", "pico", lambda b: b.replace(b"</dc:title>", b"!</dc:title>", 1))):
        root = tmp_path / name
        for p in pairing.FORMATS:
            _page(root, p, [ident], edit=edit if p == prefix else lambda b: b)
        hashes[name] = SRC.fetch(_scan(root)[0]).raw_hash
    assert hashes["same"] == hashes["datestamp"]
    assert len({hashes[k] for k in ("same", "library", "mag", "pico")}) == 4


def test_a_records_origin_is_its_name_and_reads_back(tmp_path):
    root = _corpus(tmp_path / "c")
    for ref in _scan(root):
        origin = SRC.origin_of(ref.locator, ref.native_id, root)
        assert origin == ref.locator.split("::")[-1] and origin.startswith("oai:www.internetculturale.it/")
        local, locator = SRC.local_of(origin, root, None)
        assert local.is_file() and locator == ref.locator
        assert SRC.origin_files(origin, root, None) == [*source.split_locator(locator)[:2]]
    with pytest.raises(plugin_io.OriginOutsideBase):
        SRC.origin_of(ref.locator, ref.native_id, tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        SRC.origin_of(ref.locator, "1", root)


def test_a_record_asked_for_again_gives_the_same_hash_and_record(tmp_path):
    """records-vs-origin: `GetRecord`'s two answers under a bare base."""
    root, base, ident = _corpus(tmp_path / "c"), tmp_path / "again", CASES["kind-sound"]
    ours = SRC.fetch(next(r for r in _scan(root) if r.locator.endswith(ident)))
    assert not any(p.is_file() for p in SRC.origin_files(ident, base, None)), "nothing there yet, said by a path"
    for p in pairing.FORMATS:
        one = HEAD.replace(b"<ListRecords>", b"<GetRecord>") + RECORDS[p][ident] + b"</GetRecord></OAI-PMH>"
        oai_pmh._land(oai_pmh.asked_again(base, p, ident), oai_pmh._packed(one))
    local, locator = SRC.local_of(ident, base, None)
    theirs = SRC.fetch(DocRef(SRC.source_id, ours.ref.native_id, locator))
    assert local.is_file() and theirs.raw_hash == ours.raw_hash
    assert SRC.parse(theirs).extra == SRC.parse(ours).extra
    assert SRC.origin_of(locator, ours.ref.native_id, base) == ident


def test_a_unit_that_is_not_there_or_is_anothers_is_refused(tmp_path):
    ref = _scan(_corpus(tmp_path))[0]
    head, _, ident = ref.locator.rpartition("::")
    with pytest.raises(UnindexableDocument):
        SRC.fetch(DocRef(SRC.source_id, ref.native_id, f"{head}::{ident}x"))
    with pytest.raises(UnindexableDocument, match="another record's"):
        SRC.parse(SRC.fetch(DocRef(SRC.source_id, "5", ref.locator)))


# ---- the build -----------------------------------------------------------------------

def test_the_corpus_builds_into_records_sliced_by_kind(isolated_config, tmp_path):
    from app.engines import discovery
    from app.pack import build as pack_build, records as pack_records
    from app.store import db
    from tests.pack.test_build import _collection
    root = _corpus(tmp_path / "corpus")
    c = _collection(tmp_path, "ic", "internetculturale", root)
    con = db.connect(c)
    discovery.sync_collection(con, c)
    con.close()
    result = pack_build.build(c, tmp_path / "pack", sign=False, log=lambda *_: None)
    assert result.records == len(IDS) and not result.interrupted
    got = {}
    for p in sorted((tmp_path / "pack" / "records").rglob("*.jsonl.zst")):
        for r in pack_records.iter_records(p):
            assert f"kind={r['extra']['kind']}" in p.as_posix()
            got[r["origin"]] = r
    assert set(got) == set(IDS)
    for ident, r in got.items():
        assert r["native_id"] == source.native_id_of(ident) and r["origin_hash"]
        assert len(r["sections"]) == 1 and r["extra"]["mag"] and r["extra"]["pico"]
