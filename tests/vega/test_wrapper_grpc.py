"""VeGa end to end, on real gRPC: a fake real backend (fake_backend.py, a
process started as LocalAI starts one), the wrapper in front of it, the
receipts service, a fake LocalAI doing what v4.11.0 does (localai_fake.py),
and Louise's client.

Skipped where grpcio, protobuf and grpcio-tools are absent (conftest.py).
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("grpc", reason="grpcio is not in this image (VeGa's gRPC tests)")

import grpc  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.vega import runs as runs_mod  # noqa: E402
from app.vega import client, service  # noqa: E402
from app.vega import tag as vtag  # noqa: E402
from app.hold.codex import canonical_json, digest  # noqa: E402

from . import localai_fake  # noqa: E402
from .conftest import load_wrapper  # noqa: E402

vw = load_wrapper()
FAKE = Path(__file__).with_name("fake_backend.py")
DIGEST = "sha256:" + "cd" * 32
HALFWAY = struct.unpack("<f", bytes.fromhex("fd43ae15"))[0]


@dataclass
class Node:
    running: Any
    localai: TestClient
    vega_http: TestClient
    models: dict[str, localai_fake.Model]
    options: dict[str, Any]
    log: Path
    weights: Path
    real_run_sh: Path
    stubs: Any

    def embed(self, items, model="vega-fake", window=None, **extra):
        batch = client.tag_batch(items, window=window)
        r = self.localai.post("/v1/embeddings",
                              json={"model": model, "input": list(batch.inputs), **extra})
        return batch, r

    def verify(self, batch, r):
        def get(url, params=None, timeout=None):     # TestClient takes no timeout
            return self.vega_http.get(url, params=params)
        return client.verify_response(batch, r.content, base_url="http://testserver", get=get)

    def calls(self, method):
        lines = [json.loads(x) for x in self.log.read_text().splitlines() if x]
        return [x for x in lines if x["method"] == method]

    def channel(self):
        return grpc.insecure_channel(f"127.0.0.1:{self.running.port}")

    def healthy(self):
        stub = self.stubs.rpc.BackendStub(self.channel())
        deadline = time.monotonic() + 30
        while True:
            try:
                return stub.Health(self.stubs.pb.HealthMessage(), timeout=2)
            except grpc.RpcError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)


@pytest.fixture
def make_node(tmp_path, stubs, vega):
    made = []

    def make(*, pairs=False, receipt_timeout_s=2.0, socket=None, tokenizer=False,
             cuts=None, token_ids=False, extra: dict[str, Any] | None = None,
             canary_fail: str = "", repeat_noop: bool | str = False,
             repeat_refuse: Path | None = None, load_every_s: float | None = None,
             tokenizer_fail: Path | None = None,
             model_name: str | None = "vega-fake") -> Node:
        backends = tmp_path / "backends"
        real = backends / "fake-llama-cpp"
        real.mkdir(parents=True)
        run_sh = real / "run.sh"
        run_sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        run_sh.chmod(0o755)
        (real / "metadata.json").write_text(json.dumps(
            {"name": "fake-llama-cpp", "version": "v4.11.0", "digest": DIGEST}))
        pkg = backends / "vega-fake-llama-cpp"
        pkg.mkdir()
        (pkg / "vega.json").write_text(json.dumps(
            {"backend": "fake-llama-cpp", "receipts_socket": str(socket or vega.socket),
             **({"cuts": cuts} if cuts else {})}))
        weights = tmp_path / "models" / "fake.bin"
        weights.parent.mkdir()
        weights.write_bytes(b"weights " * 1000)
        log = tmp_path / "backend.log"
        log.touch()
        env = dict(os.environ, FAKE_BACKEND_LOG=str(log), VEGA_TEST_ENV="on",
                   **({vw.MODEL_NAME_ENV: model_name} if model_name else {}),
                   **({"FAKE_TOKENIZER": "1"} if tokenizer else {}),
                   **({"FAKE_TOKEN_IDS": "1"} if token_ids else {}),
                   **({"FAKE_CANARY_FAIL": canary_fail} if canary_fail else {}),
                   # the backend answers a repeated LoadModel as llama.cpp does: "already loaded"
                   **({"FAKE_REPEAT_NOOP": repeat_noop if isinstance(repeat_noop, str) else "1"}
                      if repeat_noop else {}),
                   # ...and refuses it while this file exists: no room on the card for the weights
                   **({"FAKE_REPEAT_REFUSE": str(repeat_refuse)} if repeat_refuse else {}),
                   # ...and its tokenizer fails, as a busy child does, while this file exists
                   **({"FAKE_TOKENIZER_FAIL": str(tokenizer_fail)} if tokenizer_fail else {}),
                   PYTHONPATH=os.pathsep.join([str(stubs.dir), os.environ.get("PYTHONPATH", "")]))
        cfg = vw.load_config(pkg / "vega.json", backends)
        running = vw.serve(cfg, "127.0.0.1:0", pb=stubs.pb, environ=env,
                           receipt_timeout_s=receipt_timeout_s,
                           **({"load_every_s": load_every_s} if load_every_s else {}))
        options = {"Model": "fake.bin", "ModelFile": str(weights),
                   "ModelPath": str(weights.parent), "ContextSize": 512, "Embeddings": True,
                   "RopeFreqBase": 10000.5,
                   "Options": ["device:cpu", "pairs:true", "parallel:1"] if pairs else ["device:cpu", "parallel:1"],
                   "EnvVars": {"VEGA_TEST_ENV": "on"}, **(extra or {})}
        models = {"vega-fake": localai_fake.Model(f"127.0.0.1:{running.port}", options)}
        api = FastAPI()
        api.include_router(service.router(vega.receipts, vega.runs, vega.passes, vega.keeps,
                                          vega.loads))
        node = Node(running, TestClient(localai_fake.create(models, stubs)), TestClient(api),
                    models, options, log, weights, run_sh.resolve(), stubs)
        made.append(node)
        return node

    yield make
    for node in made:
        node.running.stop(2)


def test_tagged_texts_come_back_with_receipts_and_the_run_is_what_was_launched(make_node):
    node = make_node()
    batch, r = node.embed(["hello", "wörld"])
    assert r.status_code == 200, r.text
    vectors, run_ids = node.verify(batch, r)
    assert [c["text"] for c in node.calls("Embedding")] == ["hello", "wörld"], "the tag is stripped"
    (run_id,) = run_ids
    run = node.vega_http.get(f"/vega/runs/{run_id}").json()
    assert runs_mod.run_id(run) == run_id
    assert run["weights"] == "sha256:" + hashlib.sha256(node.weights.read_bytes()).hexdigest()
    assert run["driver"] == "cpu"
    engine = run["engine"]
    assert engine["image"] == _image(node) != DIGEST, \
        "the files installed, never the registry's digest"
    assert engine["image"] != vw.tree_digest(node.real_run_sh.parent), \
        "the wrapper's code is part of the engine (operator, 2026-10-31)"
    assert engine["name"] == "localai/fake-llama-cpp" and engine["build"] == "v4.11.0"
    assert engine["args"] == ["${BACKEND}/run.sh", "--addr", "127.0.0.1:${PORT}"], \
        "relative to the backend, whose bytes image names (09 §9.3)"
    assert engine["env"] == {"VEGA_TEST_ENV": "on"} and engine["device"] == "cpu"
    assert engine["options"]["ModelFile"] == "${WEIGHTS}"
    assert engine["options"]["ModelPath"] == "${MODELS}"
    assert engine["options"]["RopeFreqBase"] == "10000.5"
    assert "EnvVars" not in engine["options"], "the environment is env's, stated once"
    v = vectors[0]
    assert v[5] == 0.0 and math.copysign(1.0, v[5]) == -1.0, "negative zero kept"
    assert struct.pack("<f", v[6]) == bytes.fromhex("fd43ae15"), "the halfway float kept"


def test_a_lora_load_is_stated_with_every_file_in_its_weights(make_node, tmp_path):
    """09 §9.3, amended 2026-10-31 (operator: a LoRA "decouples the embedder
    from a tuning"): a load naming an adapter is stated, the adapter's path a
    placeholder in the options, its bytes and its scale in the weights."""
    adapter = tmp_path / "adapters" / "retrieval.gguf"
    adapter.parent.mkdir()
    adapter.write_bytes(b"lora " * 100)
    node = make_node(extra={"LoraAdapters": [str(adapter)], "LoraScales": [0.5]})
    batch, r = node.embed(["hello"])
    assert r.status_code == 200, r.text
    _vectors, (run_id,) = node.verify(batch, r)
    run = node.vega_http.get(f"/vega/runs/{run_id}").json()
    assert run["engine"]["options"]["LoraAdapters"] == ["${WEIGHTS:LoraAdapters[0]}"]
    assert run["engine"]["options"]["LoraScales"] == ["0.5"]
    sha = lambda b: "sha256:" + hashlib.sha256(b).hexdigest()
    assert run["weights"] == digest(canonical_json({
        "${WEIGHTS}": sha(node.weights.read_bytes()),
        "${WEIGHTS:LoraAdapters[0]}": sha(adapter.read_bytes()),
        "LoraScales": ["0.5"]}))


def test_a_lora_named_by_a_relative_name_states_no_run(make_node):
    node = make_node(extra={"LoraAdapter": "adapters/retrieval.gguf"})
    _batch, r = node.embed(["hello"])
    assert r.status_code != 200 and "absolute path" in r.text


def test_base64_vectors_verify_as_the_bytes_they_are(make_node):
    node = make_node()
    batch, r = node.embed(["one"], encoding_format="base64")
    assert r.status_code == 200
    vectors, _runs = node.verify(batch, r)
    assert len(vectors[0]) == 8


def test_an_untagged_input_is_refused_before_the_backend_sees_it(make_node):
    node = make_node()
    r = node.localai.post("/v1/embeddings", json={"model": "vega-fake", "input": ["plain"]})
    assert r.status_code == 500
    message = r.json()["error"]["message"]
    assert "InvalidArgument" in message and "without a VeGa tag" in message
    assert node.calls("Embedding") == []
    assert not client.is_deferral(r.status_code, r.text)


def test_an_answer_without_a_receipt_is_a_deferral(make_node):
    node = make_node()
    node.healthy()
    # LocalAI routing the same model to the backend without VeGa in front
    node.models["plain-route"] = localai_fake.Model(
        f"127.0.0.1:{node.running.child.port}", node.options)
    batch, r = node.embed(["hello"], model="plain-route")
    assert r.status_code == 200, "the backend embedded the tag itself"
    with pytest.raises(client.Deferral, match="no receipt"):
        node.verify(batch, r)


def test_a_vector_changed_by_the_runner_is_refused(make_node):
    node = make_node()
    node.models["vega-fake"].alter_vector = lambda v: [v[0] + 2.0 ** -12] + v[1:]
    batch, r = node.embed(["hello"])
    assert r.status_code == 200
    with pytest.raises(client.Refusal, match="the vector LocalAI returned"):
        node.verify(batch, r)


def test_an_input_changed_by_the_runner_is_refused(make_node):
    node = make_node()

    def retag(s):
        tid, form, content = vtag.parse(s)
        return vtag.tag(form, content + " (edited)", id=tid)[1]
    node.models["vega-fake"].alter_input = retag
    batch, r = node.embed(["hello"])
    assert r.status_code == 200
    with pytest.raises(client.Refusal, match="received another input"):
        node.verify(batch, r)


def test_a_pair_to_a_backend_loaded_without_pairs_is_refused(make_node):
    node = make_node(pairs=False)
    batch, r = node.embed([("Aspirin", "An abstract.")])
    assert r.status_code == 500
    assert "InvalidArgument" in r.text and "pairs:true" in r.text
    assert node.calls("Embedding") == []


def test_a_pair_reaches_a_pairs_backend_in_the_form_it_reads(make_node):
    node = make_node(pairs=True)
    batch, r = node.embed([("Aspirin", "An abstract.\n\nTwo parts.")])
    assert r.status_code == 200
    node.verify(batch, r)
    (call,) = node.calls("Embedding")
    assert call["text"] == vtag.backend_pair("Aspirin", "An abstract.\n\nTwo parts.")


def test_an_unrelated_method_is_forwarded_as_bytes(make_node):
    node = make_node()
    node.healthy()
    pb, rpc = node.stubs.pb, node.stubs.rpc
    stub = rpc.BackendStub(node.channel())
    reply, call = stub.Predict.with_call(pb.PredictOptions(Prompt="hi"),
                                         metadata=[("x-test", "42")], timeout=10)
    assert reply.message == b"echo:hi"
    assert ("x-fake", "trailer") in tuple(call.trailing_metadata())
    assert node.calls("Predict")[0]["metadata"] == {"x-test": "42"}, "metadata passed on"
    stream = [r.message for r in stub.PredictStream(pb.PredictOptions(Prompt="s"), timeout=10)]
    assert stream == [b"s:0", b"s:1", b"s:2"]
    unknown = node.channel().unary_unary("/backend.Backend/NoSuchMethodYet")
    with pytest.raises(grpc.RpcError) as e:
        unknown(b"\x0a\x01x", timeout=10)
    assert e.value.code() == grpc.StatusCode.UNIMPLEMENTED, "the backend's own answer"


@pytest.mark.parametrize("extra, embedder", [
    ({}, True),
    ({"Embeddings": False}, False),
    ({"Embeddings": True, "Reranking": True}, False),
], ids=["embedder", "generation", "reranker"])
def test_one_package_serves_embedders_generation_models_and_rerankers(make_node, extra, embedder):
    """One vega-louise-llama-cpp for every llama.cpp model (operator, 2026-11-02):
    on the `tokenizer` package only an embedder's load is probed (an
    Embedding and a TokenizeString call); a generation model's or a
    reranker's gets no call at all — the probe killed a chat model's child,
    the one reason a `-gen` package existed — and its calls pass through."""
    node = make_node(tokenizer=True, token_ids=True, extra=extra)
    node.healthy()
    pb, rpc = node.stubs.pb, node.stubs.rpc
    stub = rpc.BackendStub(node.channel())
    assert stub.LoadModel(pb.ModelOptions(**node.options), timeout=60).success
    probed = bool(node.calls("Embedding")) or bool(node.calls("TokenizeString"))
    assert probed is embedder
    assert stub.Predict(pb.PredictOptions(Prompt="hi"), timeout=10).message == b"echo:hi"


def test_calls_without_a_deadline_are_served(make_node):
    """LocalAI v4.11.0 sets no deadline on LoadModel, Embedding or Predict.
    grpcio reports that as 9.2e18 s remaining, which passed on as a timeout
    was a deadline already past: every load on the node failed at once
    (docs/notes/vega.md §10)."""
    node = make_node()
    batch, r = node.embed(["no deadline"])         # the fake sets none, as LocalAI
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    stub = node.stubs.rpc.BackendStub(node.channel())
    assert stub.Predict(node.stubs.pb.PredictOptions(Prompt="hi")).message == b"echo:hi"


def test_the_receipt_is_held_before_the_vector_leaves(make_node, vega):
    node = make_node(receipt_timeout_s=10)
    node.embed(["warm"])                                  # loaded, the run told
    entered, release = threading.Event(), threading.Event()
    store_put = vega.receipts.put

    def held_put(receipt):
        entered.set()
        release.wait(10)
        return store_put(receipt)
    vega.receipts.put = held_put
    out: dict[str, Any] = {}
    batch = client.tag_batch(["ordered"])
    t = threading.Thread(target=lambda: out.update(r=node.localai.post(
        "/v1/embeddings", json={"model": "vega-fake", "input": list(batch.inputs)})))
    t.start()
    assert entered.wait(10), "the receipt reached VeGa"
    assert node.calls("Embedding")[-1]["text"] == "ordered", "the backend has answered"
    time.sleep(0.3)
    assert t.is_alive() and "r" not in out, "and no vector is out before the receipt is held"
    release.set()
    t.join(10)
    assert out["r"].status_code == 200
    node.verify(batch, out["r"])


def test_no_receipts_service_means_no_vector(make_node, tmp_path):
    node = make_node(receipt_timeout_s=0.3, socket=tmp_path / "nobody.sock")
    t0 = time.monotonic()
    batch, r = node.embed(["hello"])
    assert r.status_code == 500 and "Unavailable" in r.text
    assert client.is_deferral(r.status_code, r.text)
    assert node.calls("Embedding"), "the backend answered; the vector stayed in the wrapper"
    assert time.monotonic() - t0 < 30


def test_load_options_the_proto_cannot_name_are_refused(make_node):
    node = make_node()
    pb = node.stubs.pb
    # field 1000, varint 1: what a newer LocalAI's option would look like here
    raw = pb.ModelOptions(**node.options).SerializeToString() + bytes([0xC0, 0x3E, 0x01])
    answer = node.channel().unary_unary(vw.LOAD)(raw, timeout=10)
    result = pb.Result.FromString(answer)
    assert not result.success and "cannot name" in result.message
    assert node.calls("LoadModel") == [], "refused before the backend loads anything"


def test_the_load_options_localai_v5_2_0_adds_are_named_and_stated(make_node):
    """LocalAI v5.2.0 sends four ModelOptions fields v5.0.1 did not (78-81), each
    for a setting a model file leaves to LocalAI: `batch` (BatchManaged), `mmap`
    (MMapManaged), `threads` (ThreadsManaged), `context_size` (AutoContextTarget).
    The node's eight torch and OpenVINO files set no `mmap`, so stubs older than
    v5.2.0's backend.proto refused their loads ("cannot name"). The fixture is
    v5.2.0's: the four are named and stated."""
    managed = {"BatchManaged": True, "MMapManaged": True, "AutoContextTarget": 8192,
               "ThreadsManaged": True}
    node = make_node(extra=managed)                     # LocalAI's fake sends them on the wire
    assert bytes([0xF0, 0x04, 0x01]) in node.stubs.pb.ModelOptions(**node.options) \
        .SerializeToString(), "field 78, varint true, as v5.2.0 writes it"
    batch, r = node.embed(["hello"])
    assert r.status_code == 200, r.text
    _vectors, (run_id,) = node.verify(batch, r)
    stated = node.vega_http.get(f"/vega/runs/{run_id}").json()["engine"]["options"]
    assert {k: stated.get(k) for k in managed} == {
        "BatchManaged": True, "MMapManaged": True, "AutoContextTarget": 8192,
        "ThreadsManaged": True}, stated


def test_an_upgraded_backend_is_a_new_run_from_its_next_load(make_node):
    """The tree is read at every load: files changed on disk make the next
    load another run, and only the changed files are read again."""
    node = make_node()
    batch, r = node.embed(["before"])
    _vectors, (first,) = node.verify(batch, r)
    files = node.running.gate.files
    files.reads.clear()
    (node.real_run_sh.parent / "lib").mkdir()
    (node.real_run_sh.parent / "lib" / "libnew.so.1").write_bytes(b"an upgrade")
    node.models["vega-fake"].loaded = False                # LocalAI loads the model again
    batch, r = node.embed(["after"])
    assert r.status_code == 200, r.text
    _vectors, (second,) = node.verify(batch, r)
    assert second != first
    assert node.vega_http.get(f"/vega/runs/{second}").json()["engine"]["image"] == \
        _image(node)
    assert files.reads == [os.path.realpath(node.real_run_sh.parent / "lib" / "libnew.so.1")]
    # the per-file lists behind both runs are kept by VeGa, and their diff names the byte
    from app.vega import trees
    before = node.vega_http.get(f"/vega/runs/{first}").json()["engine"]["image"]
    after = node.vega_http.get(f"/vega/runs/{second}").json()["engine"]["image"]
    a, b = (node.vega_http.get(f"/vega/trees/{i}").json() for i in (before, after))
    d = trees.diff(a, b)
    assert set(d["added"]) == {"lib", "lib/libnew.so.1"} and not d["removed"] and not d["changed"]
    assert d["added"]["lib/libnew.so.1"]["size"] == len(b"an upgrade")


def test_the_load_in_force_asked_again_is_the_same_run_and_nothing_is_stated_twice(make_node):
    """Parking step 2 (docs/notes/parking-step-2.md §3.3): LocalAI brings a
    parked model's weights back with a repeated LoadModel, which the backend
    answers "already loaded". The same process, weights, engine and options are
    the same run: the wrapper forwards it and moves nothing. Before, it dropped
    the run while it hashed the weights and the tree again, refused every vector
    meanwhile, restarted its counts and probed the tokenizer again."""
    node = make_node(repeat_noop=True)
    pb = node.stubs.pb
    batch, r = node.embed(["before"])
    _vectors, (first,) = node.verify(batch, r)
    gate = node.running.gate
    state, passes, keeps = gate.loaded, gate.passes, gate.keeps
    gate.files.reads.clear()
    calls_before = len(node.calls("LoadModel"))
    raw = pb.ModelOptions(**node.models["vega-fake"].options).SerializeToString()
    result = pb.Result.FromString(node.channel().unary_unary(vw.LOAD)(raw, timeout=10))
    assert result.success, result.message
    assert len(node.calls("LoadModel")) == calls_before + 1, "the backend IS asked: it is what brings weights back"
    assert gate.loaded is state and gate.passes is passes and gate.keeps is keeps, "the run and its counts stand"
    assert gate.files.reads == [], "no file is hashed again"
    batch, r = node.embed(["after"])
    _vectors, (second,) = node.verify(batch, r)
    assert second == first, "the same run on the next vector's receipt"


def test_a_repeated_load_the_card_refuses_goes_through_as_it_is_and_the_run_stays_stated(make_node, tmp_path):
    """The Tensor session, 2026-11-25: a parked model whose weights cannot come
    back answers gRPC RESOURCE_EXHAUSTED. It is still the same run — the same
    process, the same weights, still parked — so the status goes to LocalAI as
    it is and the wrapper keeps the run: the next load or vector brings it back."""
    full = tmp_path / "card-full"
    node = make_node(repeat_noop=True, repeat_refuse=full)
    pb = node.stubs.pb
    batch, r = node.embed(["before"])
    _vectors, (first,) = node.verify(batch, r)
    gate = node.running.gate
    state = gate.loaded
    raw = pb.ModelOptions(**node.models["vega-fake"].options).SerializeToString()
    full.touch()
    with pytest.raises(grpc.RpcError) as e:
        node.channel().unary_unary(vw.LOAD)(raw, timeout=10)
    assert e.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED and "cannot come back" in e.value.details()
    assert gate.loaded is state, "refused: nothing changed, the run stands"
    full.unlink()                                          # room again: the same load is the return
    assert pb.Result.FromString(node.channel().unary_unary(vw.LOAD)(raw, timeout=10)).success
    batch, r = node.embed(["after"])
    _vectors, (second,) = node.verify(batch, r)
    assert gate.loaded is state and second == first


def test_no_run_is_stated_for_options_the_backend_did_not_load(make_node):
    """The independent reading of the park engine, 2026-11-25: the backend's
    "already loaded" compares the model's NAME only, so a load under OTHER
    options is answered success while the old options go on computing. A run
    stated then would name options that are not the ones in force. The
    wrapper states none: LocalAI is told the load failed (it then stops the
    backend and loads afresh), and the run in force stands meanwhile."""
    node = make_node(repeat_noop="by-name")
    pb = node.stubs.pb
    batch, r = node.embed(["before"])
    _vectors, (first,) = node.verify(batch, r)
    gate = node.running.gate
    state = gate.loaded
    other = {**node.models["vega-fake"].options, "ContextSize": 1024}
    result = pb.Result.FromString(node.channel().unary_unary(vw.LOAD)(
        pb.ModelOptions(**other).SerializeToString(), timeout=30))
    assert not result.success and "other options" in result.message and "did not load again" in result.message
    assert gate.loaded is state, "the run in force is the one that computes: it stands"
    batch, r = node.embed(["after"])
    _vectors, (second,) = node.verify(batch, r)
    assert second == first


def test_a_backend_that_loads_again_at_a_repeated_load_is_stated_again(make_node):
    # the backend's own answer decides: one that does not say "already loaded" has read its files
    # again, and files changed on disk are then another run (the test below holds that rule)
    node = make_node()
    pb = node.stubs.pb
    node.embed(["before"])
    gate = node.running.gate
    state = gate.loaded
    raw = pb.ModelOptions(**node.models["vega-fake"].options).SerializeToString()
    assert pb.Result.FromString(node.channel().unary_unary(vw.LOAD)(raw, timeout=30)).success
    assert gate.loaded is not state and gate.loaded.run_id == state.run_id, \
        "stated again (a new statement, the same run id: nothing changed on disk)"
    assert len(node.calls("LoadModel")) == 2, "forwarded once, not twice"


def test_a_load_with_other_options_is_another_load_and_is_stated(make_node):
    node = make_node()
    pb = node.stubs.pb
    batch, r = node.embed(["before"])
    _vectors, (first,) = node.verify(batch, r)
    gate = node.running.gate
    state = gate.loaded
    other = {**node.models["vega-fake"].options, "ContextSize": 1024}
    assert other != node.models["vega-fake"].options
    result = pb.Result.FromString(node.channel().unary_unary(vw.LOAD)(
        pb.ModelOptions(**other).SerializeToString(), timeout=30))
    assert result.success, result.message
    assert gate.loaded is not state and gate.loaded.run_id != first, "other options: another run, stated"


def test_no_vector_before_a_stated_load(make_node):
    node = make_node()
    pb = node.stubs.pb
    _tid, tagged = vtag.tag("text", "early")
    with pytest.raises(grpc.RpcError) as e:
        node.channel().unary_unary(vw.EMBED)(pb.PredictOptions(Embeddings=tagged)
                                             .SerializeToString(), timeout=10)
    assert e.value.code() == grpc.StatusCode.FAILED_PRECONDITION


# ---- the wrapper as LocalAI starts it ---------------------------------------------------

#: LocalAI's grpc_auth and parent_watch are copied into the package from the
#: LocalAI release at build; these stand-ins have their names and nothing else
STAND_INS = {
    "grpc_auth.py": "import grpc\n\nclass TokenAuthInterceptor(grpc.ServerInterceptor):\n"
                    "    def __init__(self, token):\n        self.token = token\n\n"
                    "    def intercept_service(self, continuation, details):\n"
                    "        return continuation(details)\n",
    "parent_watch.py": "def start_parent_death_watcher():\n    pass\n",
}


def _start(tmp_path, stubs, make_node_dirs):
    import subprocess
    for name, text in STAND_INS.items():
        (stubs.dir / name).write_text(text)
    # the wrapper imports `app`: the repo root goes on its path by name. It
    # was reached only through the empty entry an unset PYTHONPATH left
    # (read as the working directory), so any PYTHONPATH broke both tests
    root = str(Path(__file__).resolve().parents[2])
    path = [str(stubs.dir), root, *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]
    env = dict(os.environ, VEGA_CONFIG=str(make_node_dirs / "vega.json"),
               FAKE_BACKEND_LOG=str(tmp_path / "backend.log"), PYTHONPATH=os.pathsep.join(path))
    port = vw.free_port()
    proc = subprocess.Popen([sys.executable, str(vw.__file__), "--addr", f"127.0.0.1:{port}"],
                            env=env, stderr=subprocess.PIPE, text=True)
    return proc, port


def _package(tmp_path, metadata):
    backends = tmp_path / "backends"
    real = backends / "fake-llama-cpp"
    real.mkdir(parents=True)
    run_sh = real / "run.sh"
    run_sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    run_sh.chmod(0o755)
    (real / "metadata.json").write_text(json.dumps(metadata))
    pkg = backends / "vega-fake-llama-cpp"
    pkg.mkdir()
    (pkg / "vega.json").write_text(json.dumps({"backend": "fake-llama-cpp",
                                               "receipts_socket": str(tmp_path / "r.sock")}))
    return pkg


def test_the_wrapper_starts_as_localai_starts_it_and_stops_on_sigterm(tmp_path, stubs):
    import signal
    import subprocess
    pkg = _package(tmp_path, {"name": "fake-llama-cpp", "version": "v1", "digest": DIGEST})
    (tmp_path / "backend.log").touch()
    proc, port = _start(tmp_path, stubs, pkg)
    try:
        stub = stubs.rpc.BackendStub(grpc.insecure_channel(f"127.0.0.1:{port}"))
        deadline = time.monotonic() + 30
        while True:
            try:
                assert stub.Health(stubs.pb.HealthMessage(), timeout=2).message == b"OK"
                break
            except grpc.RpcError:
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
    err = proc.stderr.read()
    child = int(err.split("(pid ")[1].split(")")[0])
    state = Path(f"/proc/{child}/stat")
    assert not state.exists() or state.read_text().rpartition(")")[2].split()[0] == "Z", \
        "the real backend stopped with its wrapper"


def test_a_directory_that_is_no_backend_refuses_to_start(tmp_path, stubs):
    pkg = _package(tmp_path, {"name": "fake-llama-cpp", "version": "v1"})
    (pkg.parent / "fake-llama-cpp" / "run.sh").unlink()
    proc, _port = _start(tmp_path, stubs, pkg)
    assert proc.wait(timeout=20) == 2
    assert "no run.sh" in proc.stderr.read()


def _image(node) -> str:
    """The engine's `image`: the backend's tree and the wrapper's package."""
    cfg = node.running.gate.cfg
    return vw.manifest_digest(vw.engine_manifest(node.real_run_sh.parent, cfg.package, cfg.cuts))


# ---- the cut to a tag's window (docs/notes/char-cut-truncation.md) ----------------

WORDS = " ".join(f"w{i}" for i in range(20))


def test_a_long_text_is_cut_at_its_window_by_the_models_own_tokens(make_node):
    """09 §9.3: a chunk is truncated to `ctx` TOKENS. The backend adds two
    special tokens, so a window of 10 keeps the first 8 of the text's own."""
    node = make_node(tokenizer=True)
    batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    embedded = [c["text"] for c in node.calls("Embedding")]
    assert embedded[-1].split() == [f"w{i}" for i in range(8)], embedded
    assert WORDS.startswith(embedded[-1]), "a prefix of the input itself"
    assert batch.input_digests[0] == vtag.input_digest("text", WORDS, 10), \
        "the receipt binds the text AND its window"
    assert batch.input_digests[0] != vtag.input_digest("text", WORDS)


def test_a_text_within_its_window_goes_whole(make_node):
    node = make_node(tokenizer=True)
    batch, r = node.embed(["w1 w2 w3"], window=10)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    assert node.calls("Embedding")[-1]["text"] == "w1 w2 w3"
    assert len(node.calls("TokenizeString")) == 2, "the probe at load, then the input once"


def test_a_text_its_bytes_keep_under_the_window_is_sent_whole_uncounted(make_node):
    """München, 2026-10-30 (py-spy on bge-m3's wrapper, wikipedia's chunks):
    TokenizeString was 10.7 % of embedding(), ~4.5 ms of ~42, for texts that
    could never reach the window. A text whose UTF-8 bytes bound its tokens
    under the window goes whole without being counted, the same text and so
    the same vector as the counted path."""
    node = make_node(tokenizer=True)
    counted, r1 = node.embed(["w1 w2 w3"], window=10)    # 9 + 2 specials > 10: counted
    assert r1.status_code == 200, r1.text
    probes = len(node.calls("TokenizeString")) - 1       # the probe at load, then this one
    whole, r2 = node.embed(["w1 w2 w3"], window=500)     # bound 9 + 2 <= 500: not asked
    assert r2.status_code == 200, r2.text
    node.verify(whole, r2)
    assert len(node.calls("TokenizeString")) == probes + 1, "no count asked"
    sent = node.calls("Embedding")
    assert sent[-1]["text"] == sent[-2]["text"] == "w1 w2 w3"
    assert r2.json()["data"][0]["embedding"] == r1.json()["data"][0]["embedding"]
    assert whole.input_digests[0] == vtag.input_digest("text", "w1 w2 w3", 500)


def test_a_beaten_bound_costs_a_request_never_a_vector(make_node, monkeypatch):
    """If a tokenizer ever made more tokens of a text than `token_bound`
    allows, the answer says so (its tokens over the window): the input is cut
    by its tokens and asked again, as the counted path would have sent it."""
    node = make_node(tokenizer=True)
    monkeypatch.setattr(vw, "token_bound", lambda text: 0)
    batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    sent = [c["text"] for c in node.calls("Embedding")]
    assert sent[-2] == WORDS, "sent whole first, on the beaten bound"
    assert sent[-1].split() == [f"w{i}" for i in range(8)], "then cut by the book"
    monkeypatch.undo()                               # the real bound: WORDS is counted
    _b, by_the_book = node.embed([WORDS], window=10)
    assert node.calls("Embedding")[-1]["text"] == sent[-1]
    assert by_the_book.json()["data"][0]["embedding"] == r.json()["data"][0]["embedding"]


@pytest.mark.parametrize("text", ["plain ascii, 1 2 3", "ﬁne", "ﷺ", "㍿", "naïve café",
                                  "日本語のテキスト", "😀 emoji", "क़", "Å"])
def test_the_token_bound_covers_every_normalised_form(text):
    """Each token covers at least one byte of the text as its tokenizer
    normalises it, so the bound is the longest normalised form's bytes,
    plus SentencePiece's dummy prefix: NFKC expands ﷺ to 18 characters
    (33 bytes from 3)."""
    import unicodedata
    b = vw.token_bound(text)
    for f in ("NFC", "NFD", "NFKC", "NFKD"):
        assert b >= len(unicodedata.normalize(f, text).encode()) + 1, f
    assert b >= len(text.encode()) + 1


def test_a_backend_whose_tokens_cannot_be_counted_cuts_nothing(make_node):
    """Without a tokenizer it can reach, the wrapper refuses an input with a
    window rather than guess a cut; one without a window is embedded whole,
    as before."""
    node = make_node(tokenizer=False)
    _batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 500 and "could not be counted at load" in r.text
    batch, r = node.embed([WORDS])
    assert r.status_code == 200
    node.verify(batch, r)


def test_a_probe_failed_on_a_passing_fault_is_asked_again_and_the_load_cuts_after(
        make_node, tmp_path, monkeypatch):
    """2026-12-04, live: the node's Nemotron twin failed its token probe at the
    worker's start, then refused every windowed input for the load's whole
    life, and every Nemotron collection stood idle until the model was
    reloaded by hand. A probe that failed on a passing fault (not
    UNIMPLEMENTED) is asked again on the next windowed input, at most every
    REPROBE_EVERY_S; once it counts, the load cuts as if probed at once."""
    busy = tmp_path / "tokenizer-busy"
    busy.touch()
    node = make_node(tokenizer=True, tokenizer_fail=busy)
    _batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 500 and "could not be counted at load" in r.text
    asked = len(node.calls("TokenizeString"))
    _batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 500
    assert len(node.calls("TokenizeString")) == asked, "not again within REPROBE_EVERY_S"
    busy.unlink()
    monkeypatch.setattr(vw, "REPROBE_EVERY_S", 0.0)
    batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    sent = node.calls("Embedding")[-1]["text"]
    assert sent != WORDS and WORDS.startswith(sent.strip()), "cut to its window, as at once"


def test_a_backend_with_no_tokenizer_is_never_probed_again(make_node, monkeypatch):
    """UNIMPLEMENTED is the backend's nature (LocalAI's Python backends): no
    probe again, however often a windowed input comes."""
    monkeypatch.setattr(vw, "REPROBE_EVERY_S", 0.0)
    node = make_node(tokenizer=False)
    for _ in range(3):
        _batch, r = node.embed([WORDS], window=10)
        assert r.status_code == 500 and "could not be counted at load" in r.text
    assert node.calls("TokenizeString") == [], "UNIMPLEMENTED answers before it is noted"


def test_a_backend_that_cuts_itself_takes_its_own_window_only(make_node):
    """`cuts: context_size` (louise-python): the input goes whole, and the
    window must be the size it was loaded with (512 here)."""
    node = make_node(cuts="context_size")
    batch, r = node.embed([WORDS], window=512)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    assert node.calls("Embedding")[-1]["text"] == WORDS
    _batch, r = node.embed([WORDS], window=1024)
    assert r.status_code == 500 and "context_size of 512" in r.text


def test_a_pair_is_never_cut_by_the_wrapper(make_node):
    node = make_node(pairs=True, tokenizer=True)
    _batch, r = node.embed([("Aspirin", "An abstract.")], window=10)
    assert r.status_code == 500 and "cannot cut a pair" in r.text


def test_a_backend_that_embeds_other_than_the_cut_is_refused(make_node, monkeypatch):
    node = make_node(tokenizer=True)
    real = vw.Gate._cut

    def short_count(self, *a, **k):
        text, expect = real(self, *a, **k)
        return text, expect + 1                      # the answer will disagree
    monkeypatch.setattr(vw.Gate, "_cut", short_count)
    _batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 500 and "embedded 10 token(s) of an input cut to 11" in r.text


def test_where_no_prefix_has_the_tokens_the_pieces_read_back_are_sent(stubs):
    """The second way of `Gate._cut`: no prefix of the input tokenizes to the
    first `keep` tokens (a word segmented otherwise once cut), so the text read
    back from those tokens' pieces is sent — checked to tokenize to them."""
    from types import SimpleNamespace
    pb = stubs.pb
    want = [7, 8]

    def tokens(_call, _req, text):
        if text == "alpha beta":                     # the pieces read back, the space dropped
            return want
        if text == "alphabetagammadelta":            # the whole input
            return [7, 8, 9, 9, 9]
        return [7, 9, 9, 9, 9, 9][:max(1, len(text) // 4)]   # every prefix: another second token
    gate = SimpleNamespace(pb=pb, cfg=SimpleNamespace(cuts=vw.TOKENIZER),
                           backend=SimpleNamespace(name="fake"), _tokens=tokens)

    def call(method, raw):
        assert method == vw.DETOKENIZE and list(pb.DetokenizeRequest.FromString(raw).tokens) == want
        return pb.DetokenizeResponse(content=" alpha beta").SerializeToString()
    state = SimpleNamespace(specials=2, context_size=0, token_ids=False)
    text, expect = vw.Gate._cut(gate, state, call, pb.PredictOptions(), "text",
                                "alphabetagammadelta", 4)
    assert (text, expect) == ("alpha beta", 4)


def test_a_window_that_fills_the_models_context_is_refused_at_once(make_node):
    """llama.cpp embeds at most context_size − 1 tokens (`n_tokens >= n_ctx` is
    refused): a window of 512 on a model loaded at 512 could never pass whole,
    so the wrapper says so before cutting anything."""
    node = make_node(tokenizer=True)                 # loaded with ContextSize 512
    _batch, r = node.embed([WORDS], window=512)
    assert r.status_code == 500 and "needs a context_size above it" in r.text
    batch, r = node.embed([WORDS], window=511)
    assert r.status_code == 200, r.text


def test_a_backend_that_embeds_token_ids_is_sent_the_first_tokens_themselves(make_node):
    """09 §9.3's cut as the book makes it: the text's tokens, the first kept,
    those embedded — no text is looked for (the 3 of 512 no text could cut
    exactly on llama.cpp, the AMD peer 2026-10-18). Our llama.cpp backend
    embeds them (localai-bugs P2); the probe at load found that it does."""
    node = make_node(tokenizer=True, token_ids=True)
    batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    sent = node.calls("Embedding")[-1]
    assert sent["text"] == "" and len(sent["tokens"]) == 8, sent
    assert not node.calls("Detokenize"), "no text is read back"
    _b, whole = node.embed([" ".join(f"w{i}" for i in range(8))])
    assert whole.json()["data"][0]["embedding"] == r.json()["data"][0]["embedding"],         "the 8 ids sent ARE the first 8 tokens, w0…w7"
    assert batch.input_digests[0] == vtag.input_digest("text", WORDS, 10)
    batch, r = node.embed(["w1 w2 w3"], window=10)
    assert r.status_code == 200 and node.calls("Embedding")[-1]["text"] == "w1 w2 w3",         "an input within its window goes as its text"


def test_a_backend_that_ignores_token_ids_is_found_out_at_load(make_node):
    """Stock LocalAI v4.11.0's llama.cpp backend drops `EmbeddingTokens`
    (localai-bugs B14). The probe sends the ids WITH NO TEXT, so the backend
    refuses instead of embedding a text beside them, and every cut stays a
    text cut, exact or refused."""
    node = make_node(tokenizer=True)
    batch, r = node.embed([WORDS], window=10)
    assert r.status_code == 200, r.text
    probes = [c for c in node.calls("Embedding") if c["tokens"]]
    assert len(probes) == 1 and probes[0]["text"] == "", "the ids alone, once, at load"
    assert node.calls("Embedding")[-1]["tokens"] == [] and         node.calls("Embedding")[-1]["text"].split() == [f"w{i}" for i in range(8)]


def test_an_input_over_the_loads_ubatch_is_counted_for_vega_at_once(make_node, vega):
    """Operator, 2026-11-12: "for future trimming improvements we should
    gracefully log when a text is splitted": an input of more tokens than the
    load's ubatch is computed in passes; the wrapper counts every answer's
    tokens and tells VeGa at once of the first, never in the vector's way."""
    node = make_node(tokenizer=True, extra={"Options": ["device:cpu", "parallel:1", "ubatch:4"]})
    batch, r = node.embed(["one two", "one two three four five six seven"])
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    deadline = time.monotonic() + 10
    while not vega.passes.get() and time.monotonic() < deadline:
        time.sleep(0.05)
    (row,) = vega.passes.get()
    assert row["ubatch"] == 4 and row["inputs"] == 2 and row["over"] == 1
    assert row["longest"] > 4 and sum(row["buckets"].values()) == 2
    assert node.vega_http.get("/vega/passes").json()["runs"][0]["over"] == 1


def test_an_on_demand_loads_probes_say_a_keep_of_0_and_its_calls_are_counted_for_vega(make_node, vega):
    """Context on request (docs/notes/idle-context-brief.md §1.3; operator,
    2026-11-11: "A request that carries no parameter is using the context in
    the canonical way: no free after use"): the wrapper's own probes at a
    load must SAY their keep, or the load holds its context until Louise's
    first request; the request's keep goes to the backend as it came; and
    the calls are counted for VeGa on the backend's own word (operator,
    2026-11-10: "we can log expired stay warms for improvement")."""
    node = make_node(tokenizer=True, token_ids=True,
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand",
                                        "context_canary:true"]})
    batch, r = node.embed(["one two", "three four five"], metadata={"keep_context_ms": "60000"})
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    calls = node.calls("Embedding")
    assert [c["keep"] for c in calls] == ["0", "0", "60000", "60000"], \
        "the text probe and the token-id probe at the load, then the two texts as asked"
    # told BEFORE the vector went out: the load's first call, and created for it
    (row,) = vega.keeps.get()
    assert (row["on_demand"], row["calls"], row["keyed"], row["told"], row["created"]) == \
        (True, 1, 1, 1, 1), "the second text found the context kept: told in the background"
    assert row["created_ms"] == 2, "the backend's own 1,500 microseconds, to the millisecond"
    # a gate's request: a keep of 0. This one finds the context the 60 s keep
    # holds — and the count says so as soon as its answer is back
    batch, r = node.embed(["six seven"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 200, r.text
    (row,) = vega.keeps.get()
    assert (row["calls"], row["told"], row["created"]) == (3, 3, 1), \
        "three calls, one context: no creation a gate could mistake for its own"
    assert row["busy"] + sum(row["gaps"].values()) == row["calls"]
    got = node.vega_http.get("/vega/keeps").json()
    assert got["runs"][0]["run_id"] == row["run_id"] and len(got["buckets"]) == 18


def test_each_request_with_a_keep_of_0_has_its_context_created_and_counted(make_node, vega):
    """What the calibration gate's fresh-context pass reads (app/engines/run_check.py
    `fresh_contexts`): N requests, N calls, N creations, by the time each
    answer is back."""
    node = make_node(tokenizer=True, token_ids=True,
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand",
                                        "context_canary:true"]})
    seen = []
    for text in ("one two", "three four", "five six"):
        batch, r = node.embed([text], metadata={"keep_context_ms": "0"})
        assert r.status_code == 200, r.text
        node.verify(batch, r)
        (row,) = vega.keeps.get()
        seen.append((row["calls"], row["created"]))
    assert seen == [(1, 1), (2, 2), (3, 3)]


def test_a_load_without_the_option_is_sent_what_it_always_was(make_node, vega):
    node = make_node(tokenizer=True, token_ids=True)
    batch, r = node.embed(["one two"])
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    assert [c["keep"] for c in node.calls("Embedding")] == [None, None, None]
    (row,) = vega.keeps.get()
    assert (row["on_demand"], row["calls"], row["told"], row["created"], row["keyed"]) == \
        (False, 1, 0, 0, 0), "its gaps are counted all the same: what a keep would have to outlast"


def test_the_gate_reads_the_runs_count_through_the_whole_chain(make_node, vega, monkeypatch):
    """app/engines/run_check.py `creations_of` against the real wrapper and the real
    receipts service: the reading the fresh-context pass holds its rounds to
    (invariant 12) — current before the first round though the gate's own
    earlier pass left a keep on the model, N calls and N creations for a
    round of N, and no creation at all once another collection's keep holds
    the context."""
    from types import SimpleNamespace
    from app.engines import collections as collections_mod, run_check
    from app.hold import embedder as emb
    node = make_node(tokenizer=True, token_ids=True,
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand",
                                        "context_canary:true"]})

    def ask(text, keep):
        batch, r = node.embed([text], metadata={"keep_context_ms": str(keep)})
        assert r.status_code == 200, r.text

    ask("the gate's own earlier pass", 300)           # leaves a keep of 300 ms on the model
    (row,) = vega.keeps.get()
    monkeypatch.setattr(run_check.config, "VEGA_URL", "http://vega:8090")
    recipe = collections_mod.EmbedRecipe(url="http://localai:8080", api="vega", model="vega-fake",
                                         dtype="f32", ctx=512)
    counted = run_check.creations_of(
        recipe, SimpleNamespace(run_id=row["run_id"]), lambda: ask("louise", 0),
        get=lambda url, timeout=None: node.vega_http.get(url[len("http://vega:8090"):]),
        sleep=lambda s: time.sleep(0.2))
    before = counted()
    assert before is not None and before[1] >= 2, "settled: a probe had its context created for it"
    for text in ("one two", "three four", "five six"):
        ask(text, 0)
    after = counted()
    assert emb._round_counts(before, after, 3) == (3, 3), "three requests, three calls, three contexts"

    ask("another collection's request", 60000)        # its keep holds the context from now on
    before = counted()
    for text in ("one two", "three four", "five six"):
        ask(text, 0)
    assert emb._round_counts(before, counted(), 3) == (3, 0), \
        "the pass's requests rode a kept context: counted, never assumed"


def test_a_context_that_fails_its_canary_refuses_the_call_and_is_counted_at_once(make_node, vega):
    """Operator, 2026-11-11: "Add the canary; it must be possible to disable
    it once we have the confidence that the architecture is sound". The
    backend discards a context that does not reproduce its canary and refuses
    the call; the wrapper passes the refusal on — no vector, no receipt — and
    VeGa has the count before the caller has its error. Asked again, the call
    is served."""
    node = make_node(tokenizer=True, token_ids=True, canary_fail="3,5",
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand",
                                        "context_canary:true"]})
    batch, r = node.embed(["one two"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 500 and "context canary failed" in r.text, r.text
    assert len(vega.receipts) == 0, "nothing is vouched for: no vector went out"
    (row,) = vega.keeps.get()
    assert (row["calls"], row["failed"], row["canary_failed"], row["created"]) == (0, 1, 1, 0), \
        "told at once, though no call was answered yet"
    # the retry: a new context, its canary reproduced
    batch, r = node.embed(["one two"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 200, r.text
    node.verify(batch, r)
    # and again later: each failure is counted, each retry served
    batch, r = node.embed(["three four"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 500
    batch, r = node.embed(["three four"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 200, r.text
    (row,) = vega.keeps.get()
    assert (row["calls"], row["failed"], row["canary_failed"], row["created"]) == (2, 2, 2, 2)
    assert node.vega_http.get("/vega/keeps").json()["runs"][0]["canary_failed"] == 2


def test_an_on_demand_load_that_does_not_say_its_canary_is_not_stated(make_node, vega):
    """A run states whether its contexts were checked (operator, 2026-11-11:
    "it must be possible to disable it once we have the confidence that the
    architecture is sound"). The backend's default is on, and a default is in
    nobody's statement: the model's YAML says it either way, or no run is
    stated and nothing is embedded."""
    node = make_node(tokenizer=True, token_ids=True,
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand"]})
    batch, r = node.embed(["one two"])
    assert r.status_code == 500, r.text
    assert "does not say whether its contexts are held to the canary" in r.text
    assert "context_canary:true" in r.text and "context_canary:false" in r.text
    assert vega.keeps.get() == [] and len(vega.receipts) == 0


def test_a_run_with_the_canary_and_one_without_are_two_runs(make_node, vega):
    node = make_node(tokenizer=True, token_ids=True,
                     extra={"Options": ["device:cpu", "parallel:1", "context_on_demand",
                                        "context_canary:false"]})
    batch, r = node.embed(["one two"], metadata={"keep_context_ms": "0"})
    assert r.status_code == 200, r.text
    _vectors, run_ids = node.verify(batch, r)
    (off,) = run_ids
    stated = node.vega_http.get(f"/vega/runs/{off}").json()
    assert "context_canary:false" in stated["engine"]["options"]["Options"], \
        "the run's own statement says its contexts were not checked"
    on = dict(stated, engine=dict(stated["engine"], options=dict(
        stated["engine"]["options"],
        Options=[o.replace("context_canary:false", "context_canary:true")
                 for o in stated["engine"]["options"]["Options"]])))
    from app.vega import runs as runs_mod
    assert runs_mod.run_id(stated) == off and runs_mod.run_id(on) != off, \
        "switching it off is another run, gated on its own"


# ---- VEGA/2: one runner call per request (docs/notes/vega-batch.md) ---------------------

def _post_batch(node, items, window=None, model="vega-fake"):
    batch = client.tag_batch(items, window=window, batched=True)
    r = node.localai.post("/v1/embeddings", json={"model": model, "input": list(batch.inputs),
                                                  "encoding_format": "base64"})
    return batch, r


def test_a_batch_is_one_runner_call_and_its_vectors_are_vega1s_bytes(make_node, vega):
    node = make_node()
    texts = ["hello", "wörld", "a third"]
    one, r1 = node.embed(texts, encoding_format="base64")
    assert r1.status_code == 200, r1.text
    v1, _ = node.verify(one, r1)
    lines: list[int] = []
    put_many = vega.receipts.put_many
    vega.receipts.put_many = lambda rs: (lines.append(len(rs)), put_many(rs))[1]
    before = len(node.calls("Embedding"))
    batch, r = _post_batch(node, texts)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]) == 1, "one input, one vector back: the items' concatenated"
    v2, runs = node.verify(batch, r)
    assert [struct.pack(f"<{len(v)}f", *v) for v in v2] == \
        [struct.pack(f"<{len(v)}f", *v) for v in v1], "the same bytes as one input a call"
    assert [c["text"] for c in node.calls("Embedding")[before:]] == texts, \
        "each item its own backend call, in order"
    assert lines == [3], "every receipt of the batch in ONE intake line"
    assert len(runs) == 1


def test_a_batchs_receipts_are_held_before_its_vector_leaves(make_node, vega):
    node = make_node(receipt_timeout_s=10)
    node.embed(["warm"])
    entered, release = threading.Event(), threading.Event()
    put_many = vega.receipts.put_many

    def held(rs):
        entered.set()
        release.wait(10)
        return put_many(rs)
    vega.receipts.put_many = held
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.update(br=_post_batch(node, ["a", "b"])))
    t.start()
    assert entered.wait(10), "the batch's receipts reached VeGa"
    time.sleep(0.3)
    assert t.is_alive() and "br" not in out, "no vector before every receipt is held"
    release.set()
    t.join(10)
    batch, r = out["br"]
    assert r.status_code == 200
    node.verify(batch, r)


def test_one_item_refused_refuses_the_batch(make_node):
    node = make_node()                                  # loaded without pairs
    _batch, r = _post_batch(node, ["fine", ("a", "pair")])
    assert r.status_code == 500 and "a text pair" in r.text


def test_a_service_without_the_receipts_line_is_told_them_one_by_one(make_node, vega,
                                                                      monkeypatch):
    real = service.handle

    def old(line, *a, **kw):                  # a service from before VEGA/2
        if json.loads(line).get("kind") == "receipts":
            return {"ok": False, "code": "invalid",
                    "error": "a message's kind is run, receipt, tree, passes or keeps"}
        return real(line, *a, **kw)
    monkeypatch.setattr(service, "handle", old)
    node = make_node()
    batch, r = _post_batch(node, ["x", "y"])
    assert r.status_code == 200, r.text
    node.verify(batch, r)


def test_a_batch_is_cut_item_by_item_as_each_would_be_alone(make_node):
    node = make_node(tokenizer=True)
    texts = ["word " * 40, "short"]
    one, r1 = node.embed(texts, window=8, encoding_format="base64")
    assert r1.status_code == 200, r1.text
    v1, _ = node.verify(one, r1)
    batch, r = _post_batch(node, texts, window=8)
    assert r.status_code == 200, r.text
    v2, _ = node.verify(batch, r)
    assert v1 == v2


def test_a_malformed_batch_is_refused_before_the_backend_sees_it(make_node):
    node = make_node()
    node.embed(["warm"])
    before = len(node.calls("Embedding"))
    bad = vtag.MARK2 + '{"form":"batch","items":[]}'
    r = node.localai.post("/v1/embeddings", json={"model": "vega-fake", "input": [bad]})
    assert r.status_code == 500 and "1 to 1024 items" in r.text
    assert len(node.calls("Embedding")) == before


# ---- the load in force (docs/09 §9.12, the loads, amended 2026-11-29) ---------------------

def _load_of(node, model="vega-fake"):
    return node.vega_http.get("/vega/loads", params={"model": model})


def _wait_for(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("extra", [{}, {"Embeddings": False}], ids=["embedder", "generation"])
def test_every_load_in_force_is_told_and_names_its_run_pid_and_moment(make_node, extra):
    node = make_node(extra=extra)
    node.healthy()
    assert _load_of(node).status_code == 404, "nothing loaded, nothing told"
    t0 = int(time.time() * 1000)
    stub = node.stubs.rpc.BackendStub(node.channel())
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**node.options), timeout=60).success
    # told BEFORE the load answered: a request that woke the model finds it at once
    assert _load_of(node).status_code == 200
    got = _load_of(node).json()
    state = node.running.gate.loaded
    assert got == {"model": "vega-fake", "run_id": state.run_id, "pid": node.running.child.pid,
                   "since": state.since_ms}
    assert t0 - 1000 <= got["since"] <= int(time.time() * 1000)
    assert node.vega_http.get(f"/vega/runs/{got['run_id']}").status_code == 200, "under a run VeGa holds"


def test_the_load_is_told_again_so_a_restarted_service_knows_it(make_node, vega):
    node = make_node(load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**node.options), timeout=60).success
    assert _wait_for(lambda: _load_of(node).status_code == 200)
    before = _load_of(node).json()
    with vega.loads._lock:
        vega.loads._loads.clear()                    # as a restarted service holds none
    assert _load_of(node).status_code == 404
    assert _wait_for(lambda: _load_of(node).status_code == 200, timeout=5)
    assert _load_of(node).json() == before, "the same load, told again: the same since and pid"


def test_the_load_in_force_asked_again_is_the_same_load(make_node):
    node = make_node(repeat_noop=True, load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    opts = node.stubs.pb.ModelOptions(**node.options)
    assert stub.LoadModel(opts, timeout=60).success
    assert _wait_for(lambda: _load_of(node).status_code == 200)
    first = _load_of(node).json()
    time.sleep(0.01)
    assert stub.LoadModel(opts, timeout=60).success     # "Model already loaded": a return, not a load
    time.sleep(0.5)
    assert _load_of(node).json() == first


def test_another_load_is_another_moment_and_a_batch_between_them_is_found_out(make_node):
    """What the loads are for: a reader that finds the same load before and
    after a batch knows the batch ran under it; a load between them shows."""
    node = make_node(load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**node.options), timeout=60).success
    assert _wait_for(lambda: _load_of(node).status_code == 200)
    before = _load_of(node).json()
    time.sleep(0.01)
    other = dict(node.options, ContextSize=1024)          # other options: another load, another run
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**other), timeout=60).success
    assert _wait_for(lambda: _load_of(node).json().get("since") != before["since"])
    after = _load_of(node).json()
    assert after["run_id"] != before["run_id"] and after["since"] > before["since"]


def test_a_service_without_loads_is_asked_again_later_and_told_once_it_takes_them(make_node, vega):
    """2026-12-08 (München): VeGa upgraded under loaded models; the wrappers
    an older service had refused told no load until their model reloaded."""
    loads = vega.intake.intake.loads
    vega.intake.intake.loads = None                      # an older service: the kind is not taken
    node = make_node(load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    gate = node.running.gate
    gate.loads_old_retry_s = 0.5
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**node.options), timeout=60).success
    assert _wait_for(lambda: gate._loads_old_until > 0, timeout=5)
    assert not gate._loads_off, "never given up on"
    vega.intake.intake.loads = loads                     # the service upgraded, the model still loaded
    assert _wait_for(lambda: _load_of(node).status_code == 200, timeout=10)
    assert gate._loads_old_until == 0.0
    assert node.stubs.pb.Reply is not None and stub.Predict(node.stubs.pb.PredictOptions(Prompt="hi"),
                                                            timeout=10).message == b"echo:hi"


def test_a_server_that_gives_no_model_name_has_no_load_told(make_node, capfd):
    """Before server patch 0043 a backend is not told its model's name: the
    wrapper tells no load, so VeGa names none (404) - never one keyed by the
    model's file, which two models can share."""
    node = make_node(model_name=None, load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    assert stub.LoadModel(node.stubs.pb.ModelOptions(**node.options), timeout=60).success
    time.sleep(0.6)
    assert _load_of(node).status_code == 404 and _load_of(node, "fake.bin").status_code == 404
    assert "LocalAI gave this backend no model name (LOCALAI_MODEL_NAME)" in capfd.readouterr().err


def test_a_parked_model_is_still_its_load(make_node):
    """A park takes the weights off the card and leaves the process and its run:
    the load stays told throughout, and its return is the same load."""
    node = make_node(repeat_noop=True, load_every_s=0.2)
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    opts = node.stubs.pb.ModelOptions(**node.options)
    assert stub.LoadModel(opts, timeout=60).success
    first = _load_of(node).json()
    time.sleep(1.0)                                     # parked or idle: several beats, no request
    assert _load_of(node).json() == first
    assert stub.LoadModel(opts, timeout=60).success     # the return: "Model already loaded"
    assert _load_of(node).json() == first


# ---- the image form (docs/notes/figure-embeddings.md D4) ---------------------------------

def _figure_node(make_node, tmp_path):
    from .test_tag_image import png
    projector = tmp_path / "models-mm" / "mmproj.gguf"
    projector.parent.mkdir()
    projector.write_bytes(b"projector " * 50)
    node = make_node(extra={"MMProj": str(projector)})
    return node, projector, vtag.Image("passage: ", png())


def test_an_image_is_embedded_by_a_load_with_its_projector_and_vouched_for(make_node, tmp_path):
    node, projector, img = _figure_node(make_node, tmp_path)
    batch, r = node.embed([img, "a caption"])
    assert r.status_code == 200, r.text
    vectors, (run_id,) = node.verify(batch, r)
    image_call, text_call = node.calls("Embedding")
    assert image_call["text"] == "passage: ", "the text before the image, the tag stripped"
    assert image_call["images"] == [base64.b64encode(img.png).decode()], "the PNG as the engine reads it"
    assert "images" not in text_call
    run = node.vega_http.get(f"/vega/runs/{run_id}").json()
    assert run["engine"]["options"]["MMProj"] == "${WEIGHTS:MMProj}"
    sha = lambda b: "sha256:" + hashlib.sha256(b).hexdigest()
    assert run["weights"] == digest(canonical_json({
        "${WEIGHTS}": sha(node.weights.read_bytes()),
        "${WEIGHTS:MMProj}": sha(projector.read_bytes())})), "09 §9.3: the load's weights"
    assert vectors[0] != vectors[1]


def test_an_image_to_a_load_without_a_projector_is_refused(make_node):
    from .test_tag_image import png
    node = make_node()
    _batch, r = node.embed([vtag.Image("passage: ", png())])
    assert r.status_code == 500 and "without a projector" in r.text
    assert node.calls("Embedding") == []


def test_an_image_beside_the_tag_is_refused(make_node):
    from .test_tag_image import png
    node = make_node()
    node.healthy()
    stub = node.stubs.rpc.BackendStub(node.channel())
    _b, r = node.embed(["load"])
    assert r.status_code == 200
    _tid, tagged = vtag.tag(vtag.TEXT, "hello")
    with pytest.raises(grpc.RpcError) as e:
        stub.Embedding(node.stubs.pb.PredictOptions(Embeddings=tagged,
                                                    Images=[base64.b64encode(png()).decode()]),
                       timeout=10)
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert "inside its tag" in e.value.details()


def test_a_batch_of_figures_is_one_runner_call_with_vega1_receipts(make_node, tmp_path):
    from .test_tag_image import png
    node, _p, img = _figure_node(make_node, tmp_path)
    other = vtag.Image("passage: ", png(rgb=b"\x00\x00\xff"))
    one, r1 = node.embed([img, other], encoding_format="base64")
    assert r1.status_code == 200, r1.text
    v1, _ = node.verify(one, r1)
    batch = client.tag_batch([img, other], batched=True)
    r = node.localai.post("/v1/embeddings", json={"model": "vega-fake", "input": list(batch.inputs),
                                                   "encoding_format": "base64"})
    assert r.status_code == 200, r.text
    v2, _ = node.verify(batch, r)
    assert [bytes(vtag.f32_bytes(v)) for v in v2] == [bytes(vtag.f32_bytes(v)) for v in v1]
