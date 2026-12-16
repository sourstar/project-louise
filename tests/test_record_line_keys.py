"""`pack_records.line_keys`: a record line's uid, native_id and content_hash
without decoding its body (München's py-spy, 2026-12-09: the publisher's
`part_keys` decoded every wikidata record whole, JSON raw_decode 9.9 % of the
worker's wall under its GIL). Always what `json.loads` gives."""
from __future__ import annotations

import json

import pytest

from app.pack import records as pack_records


def _record(**over) -> dict:
    r = {"uid": "wikidata:42", "native_id": "42", "lang": "en", "title": "Douglas Adams",
         "creators": [], "date": None, "subjects": [], "keys": {"content_hash": "nested-in-keys"},
         "sections": [["", 'a "quoted" ,"content_hash":"fake" text, ünïcödé ✓']],
         "extra": {"content_hash": "nested", "native_id": "nested-id", "uid": "nested-uid"},
         "origin": {"path": "x"}, "content_hash": "0123456789abcdef0123456789abcdef",
         "origin_hash": "fedcba9876543210fedcba9876543210", "figures": [], "origin_gaps": []}
    r.update(over)
    return r


CASES = [_record(), _record(content_hash=None), _record(native_id=None),
         _record(uid="gutenberg:é∂", native_id="é∂"), _record(title="\\u0022,\"uid\":\"x\"")]


@pytest.mark.parametrize("line_shape", [1, 2, 3])
@pytest.mark.parametrize("rec", CASES)
def test_the_keys_are_json_loads_keys(rec, line_shape):
    line = pack_records.canonical_line(rec, record_line=line_shape)
    whole = json.loads(line)
    assert pack_records.line_keys(line) == {k: whole.get(k) for k in ("uid", "native_id", "content_hash")}


def test_a_canonical_line_is_never_decoded_whole(monkeypatch):
    """The cost: no line of the canonical shape goes through json.loads."""
    calls = []
    real = json.loads
    monkeypatch.setattr(pack_records.json, "loads", lambda s, *a, **k: (calls.append(1), real(s, *a, **k))[1])
    for rec in CASES:
        for shape in (1, 2, 3):
            pack_records.line_keys(pack_records.canonical_line(rec, record_line=shape))
    assert calls == []


def test_a_line_of_another_shape_is_decoded_whole():
    odd = json.dumps({"native_id": "7", "uid": "x:7", "content_hash": "h"}).encode() + b"\n"
    assert pack_records.line_keys(odd) == {"uid": "x:7", "native_id": "7", "content_hash": "h"}


# ---- `line_origin`: records-vs-origin's (uid, origin) ----------------------
# München's py-spy, 2026-12-16: `hold check wikidata` at 100 % of one core for
# 50+ min, every sampled record decoded whole for its locator.

ORIGINS = ["dump/latest-all.json.bz2#block=123:4", None, "", 'a "quoted" ,"origin":"fake" ✓',
           "x" + ',"content_hash":"h"' * 2]
NESTED = [_record(extra={"origin": "nested", "x": {"origin": {"origin": "deeper"}}}),
          _record(sections=[["", ',"origin":"in a section","content_hash":"x"']]),
          _record(figures=[{"origin": "plate#1", "content_hash": "p"}]),
          _record(origin_gaps=[{"part": "origin", "why": "absent"}], uid='u"1')]


@pytest.mark.parametrize("line_shape", [1, 2, 3])
@pytest.mark.parametrize("origin", ORIGINS)
@pytest.mark.parametrize("rec", CASES + NESTED)
def test_the_origin_is_json_loads_origin(rec, origin, line_shape):
    line = pack_records.canonical_line(dict(rec, origin=origin), record_line=line_shape)
    whole = json.loads(line)
    assert pack_records.line_origin(line) == (whole["uid"], whole["origin"])
    # an object where a locator stands is decoded whole, and answered alike
    line = pack_records.canonical_line(dict(rec, origin={"origin": origin, "a": [1]}),
                                       record_line=line_shape)
    assert pack_records.line_origin(line) == (rec["uid"], {"origin": origin, "a": [1]})


def test_a_locator_line_is_never_decoded_whole(monkeypatch):
    """The cost: no canonical line whose origin is a locator or null goes
    through json.loads whole — only its uid and its origin, alone."""
    whole = []
    real = json.loads
    lines = [pack_records.canonical_line(dict(rec, origin=o), record_line=shape)
             for rec in CASES + NESTED for o in ORIGINS for shape in (1, 2, 3)]
    monkeypatch.setattr(pack_records.json, "loads",
                        lambda s, *a, **k: (s in lines and whole.append(s), real(s, *a, **k))[1])
    for line in lines:
        pack_records.line_origin(line)
    assert whole == []


@pytest.mark.parametrize("odd", [
    {"origin": "o", "uid": "x:7", "native_id": "7", "content_hash": "h", "origin_hash": "g"},
    {"uid": "x:7", "native_id": "7", "origin": "o", "extra": {}, "content_hash": "h", "origin_hash": "g"},
    {"uid": "x:7", "native_id": "7", "extra": {"origin": "nested"}, "content_hash": "h", "origin_hash": "g"},
    {"uid": ["x"], "native_id": "7", "origin": "o", "content_hash": "h", "origin_hash": "g"},
    {"uid": "x:7", "native_id": "7", "origin": "o", "content_hash": "h"},
])
def test_a_line_of_another_shape_gives_json_loads_origin(odd):
    """Keys in another order, an origin key nested and none on top, a uid
    that is no string, no origin_hash: decoded whole, json.loads's answer."""
    line = json.dumps(odd, separators=(",", ":")).encode()
    assert pack_records.line_origin(line) == (odd.get("uid"), odd.get("origin"))
