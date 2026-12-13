"""Origin-only content (operator, 2026-12-11: "Extend the specs to include
contents that can be downloaded from the source but not re-shared"; 04 §4.4,
09 §9.3 version 15, docs/notes/origin-only-content.md): the Codex's mark. The
gate that keeps it on this node is RAGE's (its guard: test_origin_only_gate.py, with RAGE's tests)."""
import json
from types import SimpleNamespace

import pytest

from app.hold import codex as cx
from app.hold.codex import CodexError, canonical_json
from tests.hold.test_carry import pair  # noqa: F401  (the fixture)
from tests.hold.test_codex_document_instruction import _v10, _v11

TERMS = "sha256:" + "ab" * 32


def _v15(base=_v11, **license) -> dict:
    d = dict(base(), version=15, record_line=3)
    d["license"] = {"class": "yellow", "terms_sha256": TERMS, "origin_only": ["figures"], **license}
    return d


def test_version_15_is_version_11_with_the_mark_inside_the_id_outside_the_space():
    eleven = cx.from_dict(dict(_v11(), record_line=3, license={"class": "yellow", "terms_sha256": TERMS}))
    fifteen = cx.from_dict(_v15())
    cx.validate(fifteen)
    assert fifteen.license.origin_only == ("figures",)
    assert cx.origin_only(fifteen) == ("figures",) and cx.origin_only(eleven) == ()
    assert fifteen.space_id == eleven.space_id, "what may travel never changes a vector"
    assert fifteen.collection_id != eleven.collection_id
    assert cx.loads(fifteen.canonical()).collection_id == fifteen.collection_id, "round trip"
    assert json.loads(fifteen.canonical())["license"]["origin_only"] == ["figures"]


@pytest.mark.parametrize("change, why", [
    ({"origin_only": []}, "non-empty list"),
    ({"origin_only": ["figures", "figures"]}, "each once"),
    ({"origin_only": ["records"]}, "drawn from"),
    ({"class": "green", "terms_sha256": None}, "never green"),
])
def test_the_mark_is_a_closed_non_empty_enum_and_never_green(change, why):
    with pytest.raises(CodexError, match=why):
        cx.validate(cx.from_dict(_v15(**change)))


def test_the_mark_is_absent_below_15_and_required_at_it():
    d = _v11()
    d["license"] = {"class": "yellow", "terms_sha256": TERMS, "origin_only": ["figures"]}
    with pytest.raises(CodexError, match="unknown field.*origin_only"):
        cx.loads(canonical_json(d))
    d = _v15()
    del d["license"]["origin_only"]
    with pytest.raises(CodexError, match="missing field.*origin_only"):
        cx.loads(canonical_json(d))


def test_origin_only_figures_are_written_at_record_line_3():
    with pytest.raises(CodexError, match="record_line 3"):
        cx.validate(cx.from_dict(dict(_v15(), record_line=2)))


def test_version_15_is_also_the_version_10_object_with_the_mark():
    """Architecture, 2026-12-11 (a): `document` where declared, so a space
    without a document instruction (bge-m3, Qwen3-Embedding) keeps the mark."""
    ten = cx.from_dict(dict(_v10(), record_line=3, license={"class": "yellow", "terms_sha256": TERMS}))
    fifteen = cx.from_dict(_v15(_v10))
    cx.validate(fifteen)
    assert fifteen.space.document_instruction is None
    assert "document" not in json.loads(fifteen.canonical())["space"]
    assert fifteen.space_id == ten.space_id and fifteen.collection_id != ten.collection_id
    assert cx.loads(fifteen.canonical()).collection_id == fifteen.collection_id, "round trip"
    bad = _v15(_v10)
    bad["space"]["document"] = "passage: "
    with pytest.raises(CodexError, match="document"):
        cx.loads(canonical_json(bad))


def test_a_sister_or_refit_onto_a_space_without_a_document_instruction_stays_15():
    from dataclasses import replace
    c = cx.from_dict(_v15())
    space = replace(c.space, document_instruction=None)
    v = cx.keeps_origin_only(c, cx.written_version(space, cx.CODEX_VERSION))
    assert v == 15 and cx.written_version(space, 15) == 15
    cx.validate(replace(c, space=space, version=v))
    eleven = cx.from_dict(dict(_v11(), record_line=3, license={"class": "yellow", "terms_sha256": TERMS}))
    assert cx.keeps_origin_only(eleven, 11) == 11, "no mark, no 15"


def test_a_near_exact_space_cannot_carry_the_mark():
    from dataclasses import replace
    c = cx.from_dict(_v15())
    with pytest.raises(CodexError, match="near-exact space is written below 10"):
        cx.validate(replace(c, space=replace(c.space, exactness=None, document_instruction=None)))


@pytest.mark.parametrize("made, want", [(10, 15), (11, 15), (9, None), (6, None)])
def test_the_template_writes_15_on_a_bit_exact_space_and_refuses_a_near_exact_one(made, want):
    from app.hold import template
    louvre = SimpleNamespace(source_id="louvre", origin_only=("figures",))
    if want is None:
        with pytest.raises(template.TemplateError, match="near-exact space is written below 10"):
            template._origin_only_version(louvre, made)
    else:
        assert template._origin_only_version(louvre, made) == want
    assert template._origin_only_version(SimpleNamespace(source_id="met"), made) == made


def test_written_version_keeps_15():
    fifteen = cx.from_dict(_v15())
    assert cx.written_version(fifteen.space, 15) == 15


def test_derive_from_a_version_15_sister_onto_a_space_without_a_document_instruction_stays_15(
        pair, monkeypatch):
    """Architecture, 2026-12-11: the full derive, not the version rule alone —
    a sister in a NEW space is written from CODEX_VERSION up, and without
    `keeps_origin_only` she would land at 10 with the mark, and be refused."""
    import dataclasses
    from app.hold import collection as col
    root, _old, new = pair
    sp = dataclasses.replace(new.space, exactness=cx.EXACT_REQUIRED)
    fifteen = dataclasses.replace(new, version=15, record_line=3, space=sp,
                                  license=cx.License("yellow", TERMS, origin_only=("figures",)),
                                  slicing=col._slicing_at(new.slicing, 15))
    cx.validate(fifteen)
    assert fifteen.space.document_instruction is None
    real = col.read
    monkeypatch.setattr(col, "read", lambda r, cid: fifteen if cid == fifteen.collection_id else real(r, cid))
    other = dataclasses.replace(sp, encoder=dataclasses.replace(sp.encoder, weights="sha256:" + "ee" * 32))
    sister = col.derive(root, fifteen.collection_id, space=other, plan_only=True)
    assert sister.space_id != fifteen.space_id, "a new space"
    assert sister.version == 15 and sister.license.origin_only == ("figures",)
    assert sister.space.document_instruction is None
    cx.validate(sister)
