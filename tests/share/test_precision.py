"""A SPACE BELOW HALF PRECISION IS NOT SHAREABLE (operator, 2026-12-06:
"anything below half precision is not shareable, this blocks out own
Gutenberg qwen3"). app/share/precision.py is the one resolution; every path
that lets a collection leave the node or come into it asks it: never seeded,
announced, led, published, taken from a bundle or fetched from a peer, its
file never told to share it, and p2p runs as all local."""
import re
from dataclasses import replace
from pathlib import Path

import pytest

from app.engines import collection_file
from app.engines import collections as collections_mod
from app.share import accept, fetch, gossip, precision, seeder
from tests.deposit.test_deposit_identity import node  # noqa: F401
from tests.hold.conftest import pubmed
from tests.share.test_fetch import SHARER, fetcher  # noqa: F401
from tests.share.test_messages import a_shard
from tests.share.test_seeder import a_shared_collection
from tests.share.test_share_api import OUR_KEY, OURS
from tests.test_library_embedder_tag import _served_as, client  # noqa: F401

Q4 = "Qwen3-Embedding-4B-Q4_K_M.gguf"


def quantised(codex, model: str = Q4, *, role: str = "document"):
    """The Codex with its reference engine loading `model` (`options.Model`,
    Codex version 4), on the document or the query side."""
    space = codex.space
    if role == "document":
        enc = space.encoder
        engine = replace(enc.engine, options={"Model": model, "ModelFile": "${WEIGHTS}"})
        return replace(codex, space=replace(space, encoder=replace(enc, engine=engine)))
    q = space.query
    engine = replace(q.encoder.engine, options={"Model": model})
    return replace(codex, space=replace(space, query=replace(q, encoder=replace(q.encoder, engine=engine))))


def labelled(codex, label: str):
    """The Codex naming no file, its level only in the encoder's label."""
    space = codex.space
    return replace(codex, space=replace(space, encoder=replace(space.encoder, label=label)))


# ---- the rule ----------------------------------------------------------------------------

@pytest.mark.parametrize("model", [Q4, "nomic-embed-Q8_0.gguf", "bge-IQ4_XS.gguf", "x-Q5_K_S.gguf",
                                   "x-MXFP4.gguf"])
def test_every_level_below_sixteen_bits_is_refused_q8_included(model):
    codex = quantised(pubmed(), model)
    role, level = precision.below_half(codex)
    assert role == "document" and level not in precision.SHAREABLE_LEVELS
    why = precision.refusal(codex)
    assert why and "below half precision" in why and level in why


@pytest.mark.parametrize("model", ["nemotron-embed-f16.gguf", "x-BF16.gguf", "x-F32.gguf", "x-FP16.gguf",
                                   "bge-m3.gguf"])
def test_sixteen_and_thirty_two_bits_and_an_untagged_file_are_shared(model):
    assert precision.refusal(quantised(pubmed(), model)) is None


def test_a_codex_stating_no_file_is_full_precision_as_the_gate_reads_it():
    codex = pubmed()
    assert codex.space.encoder.engine.options is None
    assert precision.below_half(codex) is None and precision.refusal(codex) is None


def test_the_query_encoder_counts():
    codex = quantised(pubmed(), Q4, role="query")
    assert precision.below_half(codex) == ("query", "Q4_K_M")
    assert "its query encoder's weights are Q4_K_M" in precision.refusal(codex)


def test_the_label_is_read_where_no_file_is_named():
    assert precision.below_half(labelled(pubmed(), "Qwen3-Embedding-4B-Q4_K_M")) == ("document", "Q4_K_M")
    assert precision.refusal(labelled(pubmed(), "MedCPT-Article-Encoder")) is None
    assert precision.refusal(labelled(pubmed(), "vega-qwen3-embedding-4b")) is None, "qwen3 is no tag"


def test_no_codex_or_no_space_is_never_refused():
    """An annotations collection has no space (02 §2.10)."""
    assert precision.refusal(None) is None
    assert precision.refusal(replace(pubmed(), space=None)) is None


# ---- serving, leading, taking, fetching --------------------------------------------------

def test_the_seeder_does_not_serve_it(node, monkeypatch):  # noqa: F811
    c, *_ = a_shared_collection(node, monkeypatch)
    assert seeder.wants_serving(c) is True and precision.shares(c)
    q4 = replace(c, codex=quantised(c.codex))
    assert q4.share is True, "the file still says share = true: the file is not rewritten"
    assert precision.shares(q4) is False and seeder.wants_serving(q4) is False


def test_it_leads_nothing(node, monkeypatch):  # noqa: F811
    c, *_ = a_shared_collection(node, monkeypatch)
    c = replace(c, embed_mode_default="p2p")
    assert gossip.leads(c, frozen=())
    assert not gossip.leads(replace(c, codex=quantised(c.codex)), frozen=())


def test_a_bundle_of_it_is_never_taken(tmp_path):
    out = accept.take(tmp_path / "c", "g", quantised(pubmed()), {}, session=None, con=None, node_con=None)
    assert out["outcome"] == "ignored" and "below half precision" in out["why"]
    assert not (tmp_path / "c").exists(), "nothing staged"


def test_it_is_never_fetched_and_no_other_peer_is_asked(node, fetcher, monkeypatch):  # noqa: F811
    from tests.share.test_messages import a_peer_that_gives
    a_peer_that_gives(monkeypatch)
    from fastapi.testclient import TestClient

    from app.surfaces import api
    codex, *_ = a_shard(node)
    real = fetch.pull_codex
    asked: list[str] = []

    def pull_codex(p, source, cid):
        asked.append(source.address)
        chain = real(p, source, cid)
        return [(quantised(chain[0][0]), chain[0][1]), *chain[1:]]
    monkeypatch.setattr(fetch, "pull_codex", pull_codex)
    monkeypatch.setattr(fetch, "sources", lambda con, ref, **k: [fetch.Source(SHARER), fetch.Source(SHARER)])
    with pytest.raises(fetch.NotShareable, match="below half precision"):
        fetch.fetch(fetcher, codex.collection_id, client=TestClient(api.app), key=OURS, own_key=OUR_KEY,
                    encoder="http://models:1/upstream/x")
    assert asked == [SHARER], "the Codex's own statement: no other peer changes it"
    assert not list(fetcher.glob("*.toml")), "nothing held"


# ---- the file and the embed mode ---------------------------------------------------------

@pytest.fixture
def q4_on_disk(isolated_config, monkeypatch):
    """The default collection with its Codex's weights read as Q4_K_M, as
    gutenberg's are on the node. The level is the gate's `quant_level`'s
    answer (a Codex rewritten on disk would be another collection id; the
    file-name reading is tested above)."""
    from app.hold import embedder
    monkeypatch.setattr(embedder, "quant_level", lambda engine: "Q4_K_M" if engine else None)
    return collections_mod.default_collection().name


@pytest.mark.parametrize("values", [{"share": "true"}, {"embed": "p2p"}])
def test_its_file_is_never_told_to_share_it(q4_on_disk, values):
    path = collections_mod.config_toml_path(q4_on_disk)
    before = path.read_bytes()
    with pytest.raises(collection_file.SetRefused, match="below half precision"):
        collection_file.set_values(q4_on_disk, values)
    assert path.read_bytes() == before


def test_sharing_off_is_still_written(q4_on_disk):
    assert collection_file.set_values(q4_on_disk, {"share": "false"})["share"] is False


def test_a_p2p_file_embeds_as_all_local(q4_on_disk):
    path = collections_mod.config_toml_path(q4_on_disk)
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^share = .*\n", "", text)
    text = re.sub(r"(?m)^embed = .*\n", "", text)
    head, sep, rest = text.partition("\n[")
    path.write_text(head + '\nshare = true\nembed = "p2p"\n' + sep + rest, encoding="utf-8")
    c = collections_mod._load_one(path)
    assert c.share is True, "the file's word is kept"
    assert c.embed_mode_default == "all" and "below half precision" in (c.embed_mode_note or "")


# ---- the Library -------------------------------------------------------------------------

def test_the_library_says_why_and_offers_no_p2p(client, monkeypatch):  # noqa: F811
    c = collections_mod.default_collection()
    q4 = replace(c, codex=quantised(c.codex))
    monkeypatch.setattr(collections_mod, "load_all", lambda *a, **k: [q4])
    _served_as(monkeypatch, "vega-qwen3-embedding-4b")
    page = client.get("/admin/library").text
    card = page[page.index(f'data-collection="{c.name}"'):]
    assert "data-share-refused" in card and "below half precision" in card
    assert f"setShare('{c.name}'" not in page, "no share box to tick"
    assert '<option value="p2p"' not in card, "all p2p is not offered"


# ---- every reader of the file's `share` goes through the resolution ----------------------

def test_nothing_reads_share_for_serving_but_the_resolution():
    """The file's `share` read raw outside precision.py is either a display of
    the file's word or a change of it — named here, each with its reason."""
    allowed = {
        ("app/node/worker.py", "shared_moved"),          # the file's word moved: re-resolve the mode
        ("app/node/collection_card.py", '"share": bool(getattr(collection, "share", False))'),  # the card's file word
        # the Archive card's seed box: the file's word of an OFFLINE collection,
        # which still seeds as it says (07 §7.8; the operator, 2026-12-17)
        ("app/hold/archive.py", '"share": bool(getattr(c, "share", False))'),
    }
    root = Path(__file__).resolve().parents[2]
    found = []
    for py in (root / "app").rglob("*.py"):
        rel = py.relative_to(root).as_posix()
        if rel == "app/share/precision.py":
            continue
        for line in py.read_text(encoding="utf-8").splitlines():
            if re.search(r'getattr\([a-z_]+, "share", False\)', line) and \
                    not any(rel == f and k in line for f, k in allowed):
                found.append(f"{rel}: {line.strip()}")
    assert found == [], found


@pytest.mark.parametrize("what", ["codex", "snapshot", "attestations"])
@pytest.mark.parametrize("make", [quantised, lambda c: replace(c, privacy="never-share"),
                                  lambda c: replace(c, privacy="restricted")],
                         ids=["below-half", "never-share", "restricted"])
def test_a_pull_of_it_is_answered_with_nothing(node, monkeypatch, what, make):  # noqa: F811
    """The pull answer served any held collection asked for by id (found
    2026-12-06): a peer that knows the id gets nothing, as for one not held."""
    from app.hold import collection as col
    from app.share import messages
    from tests.share.test_messages import sharing
    codex, name, *_ = a_shard(node)
    sharing(node, monkeypatch, codex, name)
    body = {"what": what, "collection_id": codex.collection_id}
    assert messages.answer_pull(node, body)["items"], "a public 16-bit collection is answered"
    real = col.read
    monkeypatch.setattr(col, "read", lambda root, name: make(real(root, name)))
    assert messages.answer_pull(node, body) == {"items": []}


# ---- choice B: the stored vectors count; local stays open ---------------------------------

@pytest.mark.parametrize("dtype", ["i8", "i5", "i4"])
def test_vectors_stored_below_sixteen_bits_are_refused(dtype):
    """09 §9.6's integer types (operator, 2026-12-06, B): local only, however
    the space was derived."""
    codex = replace(pubmed(), space=replace(pubmed().space, dtype=dtype))
    assert precision.below_half(codex) == ("vectors", dtype)
    assert f"its vectors are stored as {dtype}" in precision.refusal(codex)


@pytest.mark.parametrize("dtype", ["f16", "f32"])
def test_vectors_stored_at_sixteen_or_thirty_two_bits_are_shared(dtype):
    assert precision.refusal(replace(pubmed(), space=replace(pubmed().space, dtype=dtype))) is None


def test_only_the_p2p_paths_ask_local_export_import_and_shelving_stay_open():
    """"Nodes can still export/import selved/boxed collections with any
    quantization" (operator, 2026-12-06): the resolution is asked by the p2p
    paths alone — never by the shelf, the bundle export or the hand import."""
    root = Path(__file__).resolve().parents[2]
    askers = sorted(py.relative_to(root).as_posix() for py in (root / "app").rglob("*.py")
                    if re.search(r"\bprecision(_mod)?\b", py.read_text(encoding="utf-8"))
                    and "from ..share import precision" in py.read_text(encoding="utf-8")
                    or "from app.share import precision" in py.read_text(encoding="utf-8"))
    assert askers == ["app/engines/collection_file.py", "app/engines/collections.py",
                      "app/node/collection_card.py", "app/node/worker_publish.py",
                      "app/share/accept.py", "app/share/fetch.py", "app/share/gossip.py",
                      "app/share/messages.py", "app/share/seeder.py"]
