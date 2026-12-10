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
