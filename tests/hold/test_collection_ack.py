"""tests/hold/test_collection_ack.py — 09 §9.13's acknowledgement.

Invariant 9: a yellow- or red-class collection's data is not USED until a
peer records that it read the terms. `records._ack_of` refuses to build
one without `state/ack.json` and names `hold collection ack` as the way
to make it — and that verb did not exist until step 8 needed it for
`pubmed`, which is yellow.

AN ACKNOWLEDGEMENT IS OF A TEXT, not of a collection: "a collection whose
Codex names a hash this peer has acknowledged under any collection is
acknowledged" (§9.13). So what is recorded is the terms hash and the time,
with the collection only as provenance.
"""
import json

import pytest

from app.surfaces import louise
from app.hold import codex as cx, collection as col
from tests.hold.conftest import fake_query_embed  # noqa: E402,F811
from tests.hold.conftest import KEY, NOW, PLATFORM, TERMS, fake_embed, pubmed


@pytest.fixture
def yellow(isolated_config, tmp_path):
    """A red-class collection with its terms member — `pubmed()`'s Codex
    is red and names `TERMS`, which is what the fixture hashes to."""
    root = tmp_path / "collections"
    codex = pubmed()
    col.create(root, codex)
    terms = root / "pubmed" / "shard" / "LICENSE-TERMS"
    terms.parent.mkdir(parents=True, exist_ok=True)
    return root, codex, terms




# ---- the verb ------------------------------------------------------------

def test_the_verb_is_in_the_tree():
    a = louise.build_parser().parse_args(
        ["hold", "collection", "ack", "pubmed", "--yes"])
    assert a.fn is not None and a.yes is True


def test_a_green_collection_has_nothing_to_acknowledge(isolated_config,
                                                       tmp_path, capsys):
    """"a green collection has `terms_sha256: null` and no member" — the
    command says so and exits 0 rather than inventing an ack."""
    root = tmp_path / "collections"
    from tests.hold.test_template import recipe
    col.create_from_recipe(root, "gutenberg", recipe(), platform_image=PLATFORM,
                           embed=fake_embed, embed_query=fake_query_embed, name="gutenberg", key=KEY, now=NOW)
    assert louise.main(["hold", "collection", "ack", "gutenberg",
                        "--root", str(root), "--yes"]) == 0
    assert "nothing to acknowledge" in capsys.readouterr().out


def test_without_the_terms_member_it_refuses(yellow, capsys):
    """LICENSE-TERMS is one of the three members fetchable BEFORE an
    acknowledgement (04 §4.4), so a copy without it cannot be
    acknowledged."""
    root, codex, terms = yellow
    assert louise.main(["hold", "collection", "ack", "pubmed",
                        "--root", str(root), "--yes"]) == 2
    assert "no shard/LICENSE-TERMS" in capsys.readouterr().err


def test_terms_that_do_not_hash_to_the_codexs_are_refused(yellow, capsys):
    """"Terms text is byte-exact and never converted (a CRLF checkout
    would silently invalidate every recorded ack)." Nothing is written."""
    root, codex, terms = yellow
    terms.write_bytes(b"not the terms this Codex pins\n")
    assert louise.main(["hold", "collection", "ack", "pubmed",
                        "--root", str(root), "--yes"]) == 2
    err = capsys.readouterr().err
    assert "byte-exact" in err
    assert not (root / "pubmed" / "state" / "ack.json").exists()


def test_it_records_9_13s_object(isolated_config, tmp_path):
    """The five fields, exactly."""
    import hashlib
    from dataclasses import replace
    root = tmp_path / "collections"
    body = b"THE ORIGIN'S TERMS, byte for byte.\n"
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    codex = replace(pubmed(), license=cx.License("red", digest))
    col.create(root, codex)
    terms = root / "pubmed" / "shard" / "LICENSE-TERMS"
    terms.parent.mkdir(parents=True, exist_ok=True)
    terms.write_bytes(body)

    assert louise.main(["hold", "collection", "ack", "pubmed",
                        "--root", str(root), "--yes"]) == 0
    doc = json.loads((root / "pubmed" / "state" / "ack.json").read_bytes())
    assert set(doc) == {"kind", "version", "terms_sha256", "time",
                        "collection_id"}
    assert doc["kind"] == "louise-ack" and doc["version"] == 1
    assert doc["terms_sha256"] == digest
    assert doc["collection_id"] == codex.collection_id
    assert doc["time"].endswith("Z")


def test_the_ack_is_what_records_build_looks_for(isolated_config, tmp_path):
    """The whole point: `records._ack_of` refuses without it and reads it
    when it is there. A verb that wrote a file nothing looked at would be
    a checkbox."""
    import hashlib
    from dataclasses import replace
    from app.hold import records as rec
    root = tmp_path / "collections"
    body = b"terms\n"
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    codex = replace(pubmed(), license=cx.License("red", digest))
    col.create(root, codex)
    state = root / "pubmed" / "state"
    terms = root / "pubmed" / "shard" / "LICENSE-TERMS"
    terms.parent.mkdir(parents=True, exist_ok=True)
    terms.write_bytes(body)

    with pytest.raises(rec.RecordsError, match="no acknowledgement recorded"):
        rec._ack_of(codex, state)

    louise.main(["hold", "collection", "ack", "pubmed", "--root", str(root),
                 "--yes"])
    ack = rec._ack_of(codex, state)
    assert ack and "/" in ack
    assert ack.endswith(digest.replace("sha256:", ""))


# ---- the member `ack` needs, which `create` never wrote ------------------

def test_create_writes_LICENSE_TERMS_for_a_non_green_collection(isolated_config,
                                                                tmp_path):
    """09 §9.13 puts the terms text at the SHARD root and 02 §2.6 lists it
    as a member. Nothing wrote it until 2026-09-10, so `create` produced a
    yellow collection that could never be acknowledged and therefore never
    built — found taking `pubmed` through step 8.
    """
    import hashlib
    from app.acquire.specs import ACQUIRE_REGISTRY
    from tests.hold.test_template import ORIGIN, SPACE, VALIDATION

    body = ACQUIRE_REGISTRY["pubmed"].terms_text_path.read_bytes()
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    root = tmp_path / "collections"
    recipe = {
        "descriptive": {"title": "PubMed", "summary": "Abstracts."},
        "space": dict(SPACE), "work": {"tokens": 40_000_000},
        "origin": dict(ORIGIN), "validation": dict(VALIDATION),
        "license": {"class": "red", "terms_sha256": digest},
    }
    col.create_from_recipe(root, "pubmed", recipe, platform_image=PLATFORM,
                           embed=fake_embed, embed_query=fake_query_embed, name="pubmed", key=KEY, now=NOW)
    terms = root / "pubmed" / "shard" / "LICENSE-TERMS"
    assert terms.is_file(), "no LICENSE-TERMS: the collection cannot be acked"
    assert terms.read_bytes() == body, "byte-exact, never converted"

    # and it is immediately usable: ack records against it without help
    assert louise.main(["hold", "collection", "ack", "pubmed",
                        "--root", str(root), "--yes"]) == 0
    doc = json.loads((root / "pubmed" / "state" / "ack.json").read_bytes())
    assert doc["terms_sha256"] == digest


def test_a_green_collection_gets_no_terms_member(isolated_config, tmp_path):
    """"a green collection has `terms_sha256: null` and no member"."""
    from tests.hold.test_template import recipe
    root = tmp_path / "collections"
    col.create_from_recipe(root, "gutenberg", recipe(), platform_image=PLATFORM,
                           embed=fake_embed, embed_query=fake_query_embed, name="gutenberg", key=KEY, now=NOW)
    assert not (root / "gutenberg" / "shard" / "LICENSE-TERMS").exists()


def test_a_recipe_pinning_the_wrong_terms_hash_is_refused(isolated_config,
                                                          tmp_path):
    """The check that makes the member meaningful: the bytes written must
    be the bytes the Codex pins, or nothing is written."""
    from app.hold.codex import CodexError
    from tests.hold.test_template import ORIGIN, SPACE, VALIDATION
    root = tmp_path / "collections"
    recipe = {
        "descriptive": {"title": "PubMed", "summary": "Abstracts."},
        "space": dict(SPACE), "work": {"tokens": 40_000_000},
        "origin": dict(ORIGIN), "validation": dict(VALIDATION),
        "license": {"class": "red", "terms_sha256": "sha256:" + "ab" * 32},
    }
    with pytest.raises(CodexError, match="byte-exact"):
        col.create_from_recipe(root, "pubmed", recipe, platform_image=PLATFORM,
                               embed=fake_embed, embed_query=fake_query_embed, name="pubmed", key=KEY, now=NOW)


def test_a_forget_hands_its_acknowledgement_to_a_collection_that_relied_on_it(yellow):
    """The node, 2026-11-19: EUR-Lex5, re-created with no record of its own,
    was acknowledged all day through EUR-Lex4's record of the same terms
    (§9.13: an acknowledgement is of a text, peer-wide). Forgetting EUR-Lex4
    would have left it unacknowledged, and the worker would have withheld it.
    The forget first gives every held collection pinning those terms and
    holding no record of its own a copy of it; another terms text is never
    carried."""
    from app.hold import forget as forget_mod
    root, codex, terms = yellow
    from pathlib import Path
    terms.write_bytes((Path(__file__).resolve().parents[2] / "app" / "plugins" / "pubmed" / "TERMS.txt")
                      .read_bytes())          # the text `TERMS` is the hash of
    assert louise.main(["hold", "collection", "ack", "pubmed", "--root", str(root), "--yes"]) == 0
    from dataclasses import replace
    sibling = replace(codex, cleaning_version=codex.cleaning_version + 1)     # another collection, the same terms
    assert sibling.collection_id != codex.collection_id
    col.create(root, sibling, name="pubmed2")
    record = (root / "pubmed" / "state" / "ack.json").read_bytes()
    assert not (root / "pubmed2" / "state" / "ack.json").exists()
    dry = forget_mod.forget(root, "pubmed", dry_run=True)
    assert dry["ack_carried_to"] == ["pubmed2"] and not (root / "pubmed2" / "state" / "ack.json").exists()
    out = forget_mod.forget(root, "pubmed")
    assert out["ack_carried_to"] == ["pubmed2"]
    assert (root / "pubmed2" / "state" / "ack.json").read_bytes() == record, "the same record, byte for byte"
    assert not (root / "pubmed").exists()


# ---- a sister's terms and her ack (München, 2026-12-04, case J) -------------

@pytest.mark.parametrize("how", ["truncate", "update"])
def test_a_sister_holds_her_terms_and_this_peer_s_ack_of_them(isolated_config, tmp_path, how):
    """`normattiva-nemo-1024`, a sister of yellow-class Normattiva: `derive`
    wrote her Codex and no LICENSE-TERMS, so `hold collection ack` refused
    her, and the carry brought no ack since her sister held none of her own.
    She gets the member at her making — from a collection holding the very
    bytes, else her plugin's file — and the carry brings this peer's record
    of the very text she pins, under any held collection (04 §4.4: an
    acknowledgement is of a text), never a record of another text."""
    import hashlib

    from app.hold import recreate
    from tests.hold.conftest import a_root
    root = tmp_path / "collections"
    her_sister = a_root(root, pubmed())
    hers = col.name_of(root, her_sister.collection_id)
    (col.shard_dir_of(root, hers) / "LICENSE-TERMS").unlink(missing_ok=True)   # Normattiva held none
    sister = (col.derive(root, her_sister.collection_id, truncate=256, key=KEY, now=NOW, name="half")
              if how == "truncate" else
              col.derive(root, her_sister.collection_id, update=cx.Update("weekly", 1, 0), name="half"))
    terms = col.shard_dir_of(root, "half") / "LICENSE-TERMS"
    assert "sha256:" + hashlib.sha256(terms.read_bytes()).hexdigest() == sister.license.terms_sha256 == TERMS
    assert louise.main(["hold", "collection", "ack", "half", "--root", str(root), "--yes"]) == 0, \
        "her own ack is recordable now"
    (root / "half" / "state" / "ack.json").unlink()
    assert recreate.carry_ack(root, hers, "half", sister) == "none held"
    other = root / "other" / "state"
    other.mkdir(parents=True)
    (other / "ack.json").write_text(json.dumps({"terms_sha256": "sha256:" + "cd" * 32, "time": NOW}))
    assert "holds no acknowledgement" in recreate.ack_not_carried(root, hers, "half", sister), \
        "a record of another text is no acknowledgement of hers"
    (other / "ack.json").write_text(json.dumps({"terms_sha256": sister.license.terms_sha256, "time": NOW}))
    assert recreate.ack_not_carried(root, hers, "half", sister) is None
    assert recreate.carry_ack(root, hers, "half", sister) == "carried from other"
    assert (root / "half" / "state" / "ack.json").read_bytes() == (other / "ack.json").read_bytes()
