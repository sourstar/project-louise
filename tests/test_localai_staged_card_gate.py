"""Staged server patch 0053: a load waits until no other model computes (the
operator's B, 2026-12-06; docs/notes/qwen4.md, "The swap to `54b5ded537bc`:
stopped at the paging check").

Held here: the patch is a mail under LocalAI's policy; the gate is the
readers-writers lock with writer preference on x/sync's weighted semaphore; a
started backend's load and a parked model's return take it before anything
moves, a refusal is no_room_on_device; the client a request is given wraps
every inference method; the setting and its default; the README row and the
note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
PATCH = STAGED / "0053-model-load-waits-for-the-card.patch"
TEXT = PATCH.read_text(encoding="utf-8")
README = " ".join((STAGED / "README.md").read_text(encoding="utf-8").split())
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith("+") and not l.startswith("+++ "))


FILES = _sections(TEXT)
GATE = _added(FILES["pkg/model/card_gate.go"])
SPECS = _added(FILES["pkg/model/card_gate_internal_test.go"])


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == ["core/application/failover.go", "pkg/model/card_gate.go",
                             "pkg/model/card_gate_internal_test.go", "pkg/model/initializers.go",
                             "pkg/model/loader.go", "pkg/model/model.go", "pkg/model/park.go"]


def test_the_gate_is_the_readers_writers_lock_on_the_weighted_semaphore():
    assert '"golang.org/x/sync/semaphore"' in GATE
    assert "Courtois, Heymans" in GATE and "writer preference" in GATE
    # a call takes one unit, a load all of them, each bounded by its context
    assert "g.units.Acquire(ctx, 1)" in GATE
    assert "waitCtx, cancel := context.WithTimeout(ctx, g.wait)" in GATE
    assert "g.units.Acquire(waitCtx, cardGateUnits)" in GATE
    # a refusal is a deferral: 503 + Retry-After, no cooldown
    assert GATE.count("return nil, &NoRoomOnDeviceError{Model: modelID") == 2


def test_the_setting_is_five_minutes_unset_and_zero_turns_it_off():
    assert 'const CardLoadWaitEnv = "LOCALAI_CARD_LOAD_WAIT"' in GATE
    assert "const defaultCardLoadWait = 5 * time.Minute" in GATE
    assert "if wait <= 0 {\n\t\treturn nil\n\t}" in GATE
    assert "card *cardGate" in _added(FILES["pkg/model/loader.go"])
    assert "card:                     cardGateFromEnv()," in _added(FILES["pkg/model/loader.go"])


def test_a_load_takes_the_gate_before_its_backend_starts():
    hunk = FILES["pkg/model/initializers.go"]
    added = _added(hunk)
    assert "release, err := ml.loadOnCard(o.context, modelID)" in added
    # before the external backend's process or address is used, and released when the spawn returns
    assert hunk.index("ml.loadOnCard(o.context, modelID)") < hunk.index("// Check if the backend is provided as external")
    assert "defer release()" in added
    assert "client.cardGatedModel()" in added
    # the client a request is given passes the gate: the loaded model's and a fresh load's
    assert added.count("ml.InferenceClient(") == 2
    assert "ml.InferenceClient(m, true)" in _added(FILES["core/application/failover.go"])


def test_a_parked_model_s_return_takes_the_gate_after_the_limits_and_before_its_weights_move():
    hunk = FILES["pkg/model/park.go"]
    added = _added(hunk)
    assert "if m.isCardGated() {\n\t\trelease, err := ml.loadOnCard(ctx, m.ID)" in added
    assert hunk.index("ml.enforceLRULimit()") < hunk.index("ml.loadOnCard(ctx, m.ID)")


def test_every_inference_method_passes_the_gate_and_control_calls_do_not():
    assert "type cardGatedClient struct {\n\tgrpc.ControlBackend\n\tinner grpc.InferenceBackend" in GATE
    assert "var _ grpc.Backend = (*cardGatedClient)(nil)" in GATE
    methods = re.findall(r"^func \(c \*cardGatedClient\) ([A-Z]\w*)\(ctx context\.Context", GATE, re.MULTILINE)
    # pkg/grpc/backend.go's InferenceBackend at the server's base: thirty methods
    assert len(methods) == 30 and len(set(methods)) == 30
    assert GATE.count("release, err := c.enter(ctx)") == 30
    assert "LoadModel" not in methods and "Status" not in methods
    # a call whose model was parked or stopped while it waited is not sent
    assert "if !c.holds(c.model) {" in GATE
    assert "return ok && held == m && !m.ParkedState().Parked" in GATE
    # and the spec proves every method through reflection
    assert "reflect.TypeOf((*grpc.InferenceBackend)(nil)).Elem()" in SPECS


@pytest.mark.parametrize("spec", [
    "makes a load wait until the requests running on the device end",
    "holds back a request that comes while a load waits, until the load is done",
    "is refused at its bound as no_room_on_device, and the requests it held back go on",
    "sends every inference call through the gate",
    "does not send a call whose model was parked or stopped while it waited",
    "sends a load's LoadModel only once no other model computes, and gives requests a gated client",
    "stays parked when it cannot have the device: a deferral",
])
def test_the_specs_that_hold_it(spec):
    assert f'It("{spec}"' in SPECS


@pytest.mark.parametrize("said", [
    "0053-model-load-waits-for-the-card.patch", "LOCALAI_CARD_LOAD_WAIT", "no_room_on_device",
    "301 of 301 under `-race`", "Live on the node from 2026-12-06 (server `v5.0.1-11-g1c20602cb`)",
])
def test_the_readme_row_says_it(said):
    assert said in README, said


@pytest.mark.parametrize("said", [
    "The fix: a load waits for the card (staged 0053)", "LOCALAI_CARD_LOAD_WAIT",
    "ZE_PHYSICAL_MEM_FLAG_ALLOCATE_ON_HOST", "Both done (München, 2026-12-06", "The twin waited 2 m 28 s",
    "The operator ACCEPTED 54b5's output as MADLAD's new reference",
])
def test_the_note_says_it(said):
    assert said in NOTE, said
