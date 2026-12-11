"""Origin-only content (operator, 2026-12-11: "Extend the specs to include
contents that can be downloaded from the source but not re-shared"; 04 §4.4,
09 §9.3 version 15, docs/notes/origin-only-content.md): the Codex's mark, and
the one gate every path that hands content to a peer asks."""
import json
from types import SimpleNamespace

import pytest

from app.hold import codex as cx
from app.hold.codex import CodexError, canonical_json
from app.share import seeder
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


# -- the one gate --------------------------------------------------------------

def _collection(origin_only=("figures",)):
    lic = cx.License("yellow", TERMS, origin_only=origin_only)
    return SimpleNamespace(name="louvre", codex=SimpleNamespace(license=lic), share_slices=None,
                           share_kinds=None)


def test_a_figures_member_of_an_origin_only_collection_is_never_served():
    c = _collection()
    assert "origin-only" in seeder.origin_only_refusal(c, "figures-all")
    assert not seeder.serves(c, "figures-all")
    assert seeder.origin_only_refusal(c, "records-all") is None
    assert seeder.serves(c, "records-all"), "the records travel as the class says"
    assert seeder.serves(_collection(None), "figures-all"), "no mark, nothing changes"


def test_the_pull_gate_names_it_before_anything_else(monkeypatch):
    monkeypatch.setattr(seeder, "wants_serving", lambda c: True)
    from app import licensing
    monkeypatch.setattr(licensing, "state_for", lambda c: "acknowledged")
    c = _collection()
    assert "origin-only" in seeder.refusal(c, "figures-all")
    assert seeder.refusal(c, "records-all") is None


# -- the guard: every path that hands content to a peer asks the gate -----------

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"

#: the paths that hand a SHARD's members to another peer, and the gate each
#: asks: the seeder's served tree, the digest (what is announced), the pull
#: answer (a part patch). `serves` asks `origin_only_refusal` first.
PEER_PATHS = {
    "app/share/seeder.py": {"serves"},
    "app/share/gossip.py": {"refusal", "serves"},
    "app/share/messages.py": {"refusal"},
}
#: every other module that lists a snapshot's members or reads its figures
#: parts, and why it hands nothing to a peer. A snapshot of an origin-only
#: collection lists no figures part at all (`snapshot._figures_shards`), so
#: these see none either way; the list is held to the code below.
LOCAL = {
    "app/share/members.py": "it MAKES the member list; every peer path above filters it",
    "app/share/holdings.py": "the fetching side's wanted list and this copy's own summary",
    "app/share/frozen.py": "a frozen collection's alignment, read locally",
    "app/louise.py": "operator commands on this node's own copy",
    "app/hold/integrity.py": "verifies this node's own SHARD",
    "app/hold/anchor.py": "a certifier's anchor names member roots, it moves no byte",
    "app/hold/seed.py": "seeds a new collection from this node's own parts",
    "app/hold/shard.py": "this node's own SHARD on disk",
    "app/hold/carry.py": "carries between this node's own collections",
    "app/hold/line_carry.py": "carries between this node's own collections",
}


def _calls(tree) -> set[str]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            f = n.func
            out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return out


def _touches_members(tree) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and (getattr(n.func, "attr", None) or getattr(n.func, "id", None)) \
                == "members_of":
            return True
        if isinstance(n, ast.Attribute) and n.attr == "figures" and isinstance(n.value, ast.Name) \
                and n.value.id in ("snap", "snapshot"):
            return True
    return False


def test_every_peer_path_asks_the_gate():
    for rel, gates in PEER_PATHS.items():
        calls = _calls(ast.parse((APP.parent / rel).read_text(encoding="utf-8")))
        assert gates <= calls, f"{rel} no longer asks {sorted(gates - calls)}"


def test_every_module_listing_members_is_a_gated_path_or_named_local():
    found = set()
    for p in APP.rglob("*.py"):
        rel = str(p.relative_to(APP.parent))
        if _touches_members(ast.parse(p.read_text(encoding="utf-8"))):
            found.add(rel)
    unnamed = found - set(PEER_PATHS) - set(LOCAL)
    assert not unnamed, f"list a snapshot's members or figures without the gate: {sorted(unnamed)}"
    stale = (set(LOCAL) | set(PEER_PATHS)) - found
    assert not stale, f"named here and no longer listing members: {sorted(stale)}"


# -- the snapshot lists none -------------------------------------------------------

def _shard(tmp_path, slice_="all", n=1):
    from app.hold import shard as shard_mod
    s = SimpleNamespace(slice=slice_, n=n, path=f"records/{slice_}/{n:05d}.jsonl.zst")
    return s, tmp_path / shard_mod.figures_path(slice_, n)


def test_an_origin_only_snapshot_lists_no_figures_part(tmp_path, monkeypatch):
    from app.hold import snapshot as sn
    codex = cx.from_dict(_v15())
    s, container = _shard(tmp_path)
    monkeypatch.setattr(sn, "_names_no_figures", lambda p: True)
    assert sn._figures_shards(tmp_path, codex, [s]) == ()
    container.parent.mkdir(parents=True)
    container.write_bytes(b"plates")
    with pytest.raises(CodexError, match="origin-only"):
        sn._figures_shards(tmp_path, codex, [s])


def test_a_record_naming_figures_is_refused_at_the_snapshot(tmp_path, monkeypatch):
    from app.hold import snapshot as sn
    codex = cx.from_dict(_v15())
    s, _ = _shard(tmp_path)
    monkeypatch.setattr(sn, "_names_no_figures", lambda p: False)
    with pytest.raises(CodexError, match="names figures"):
        sn._figures_shards(tmp_path, codex, [s])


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
