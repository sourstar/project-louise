"""tools/silero_vad_gguf.py: a Silero VAD ONNX model (silero-vad 6.2.0's, the weights the live VAD entry runs), as the
GGUF our llama.cpp reads (docs/notes/parakeet-on-our-backend.md §11.2)."""
from types import SimpleNamespace

import numpy as np
import pytest

from tools import silero_vad_gguf as sv


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


def _onnx_lstm_step(x, h, c, w, r, b):
    # ONNX's LSTM (default activations), gates i, o, f, c; W's and R's biases both added
    g = w[0] @ x + r[0] @ h + b[0][: w.shape[1]] + b[0][w.shape[1]:]
    hs = r.shape[2]
    i, o, f, cc = (g[k * hs:(k + 1) * hs] for k in range(4))
    c2 = _sigmoid(f) * c + _sigmoid(i) * np.tanh(cc)
    return _sigmoid(o) * np.tanh(c2), c2


def _torch_lstm_step(x, h, c, t):
    # PyTorch's LSTMCell, gates i, f, g, o
    g = t["decoder.rnn.weight_ih"] @ x + t["decoder.rnn.bias_ih"] + t["decoder.rnn.weight_hh"] @ h + t["decoder.rnn.bias_hh"]
    hs = h.shape[0]
    i, f, gg, o = (g[k * hs:(k + 1) * hs] for k in range(4))
    c2 = _sigmoid(f) * c + _sigmoid(i) * np.tanh(gg)
    return _sigmoid(o) * np.tanh(c2), c2


def test_the_onnx_lstm_read_as_pytorchs_gives_the_same_steps():
    rng = np.random.default_rng(0)
    hs, n_in = 8, 5
    w, r, b = rng.normal(size=(1, 4 * hs, n_in)), rng.normal(size=(1, 4 * hs, hs)), rng.normal(size=(1, 8 * hs))
    t = sv.lstm_from_onnx(w, r, b)
    assert t["decoder.rnn.weight_ih"].shape == (4 * hs, n_in) and t["decoder.rnn.bias_hh"].shape == (4 * hs,)
    h1 = h2 = np.zeros(hs)
    c1 = c2 = np.zeros(hs)
    for _ in range(4):
        x = rng.normal(size=n_in)
        h1, c1 = _onnx_lstm_step(x, h1, c1, w, r, b)
        h2, c2 = _torch_lstm_step(x, h2, c2, t)
        np.testing.assert_allclose(h2, h1, rtol=0, atol=1e-12)
        np.testing.assert_allclose(c2, c1, rtol=0, atol=1e-12)


def _graph(sub):
    then = SimpleNamespace(name="then_branch", g=sub)
    return SimpleNamespace(node=[SimpleNamespace(op_type="If", attribute=[then])])


def _init(name, value):
    return SimpleNamespace(name=name, value=value)


def test_a_branchs_initializers_and_its_lstm_are_read_by_their_pytorch_names():
    hs = 128
    inits = [_init("If_0_then_branch__Inline_0__encoder.0.reparam_conv.bias", np.ones(128, np.float32)),
             _init("W", np.zeros((1, 4 * hs, 128), np.float32)), _init("R", np.zeros((1, 4 * hs, hs), np.float32)),
             _init("B", np.arange(8 * hs, dtype=np.float32)[None, :])]
    lstm = SimpleNamespace(op_type="LSTM", input=["x", "W", "R", "B"], output=["y"])
    out = sv.branch_weights(_graph(SimpleNamespace(initializer=inits, node=[lstm])), "then", lambda i: i.value)
    assert set(out) == {"encoder.0.reparam_conv.bias", "decoder.rnn.weight_ih", "decoder.rnn.weight_hh",
                        "decoder.rnn.bias_ih", "decoder.rnn.bias_hh"}
    # B's first half is W's biases: ONNX's i, o, f, c read as i, f, c, o
    assert out["decoder.rnn.bias_ih"][hs] == 2 * hs and out["decoder.rnn.bias_ih"][3 * hs] == hs
    assert out["decoder.rnn.bias_hh"][0] == 4 * hs


def test_silero_releases_constant_nodes_are_read_by_their_names():
    # silero-vad 6.x's own export: the weights as Constant nodes "...Inline_0__<name>", the LSTM's four tensors among them
    def const(name, value):
        return SimpleNamespace(op_type="Constant", output=[f"If_0_then_branch__Inline_0__{name}"],
                               attribute=[SimpleNamespace(t=value)])
    nodes = [const("decoder.rnn.weight_ih", np.full((512, 128), 2.0, np.float32)),
             const("decoder.rnn.bias_hh", np.full(512, 3.0, np.float32)),
             const("stft.forward_basis_buffer", np.zeros((258, 1, 256), np.float32)),
             SimpleNamespace(op_type="Constant", output=["unrelated"], attribute=[SimpleNamespace(t=np.zeros(1))])]
    out = sv.branch_weights(_graph(SimpleNamespace(initializer=[], node=nodes)), "then", lambda t: t)
    assert set(out) == {"decoder.rnn.weight_ih", "decoder.rnn.bias_hh", "stft.forward_basis_buffer"}
    assert out["decoder.rnn.weight_ih"][0, 0] == 2.0 and out["decoder.rnn.bias_hh"][0] == 3.0


def test_the_source_is_always_named():
    with pytest.raises(SystemExit):
        sv.main(["in.onnx", "out.gguf", "--gguf-py", "x"])  # no --version: argparse refuses


def test_an_lstm_whose_weights_are_not_initializers_is_refused():
    lstm = SimpleNamespace(op_type="LSTM", input=["x", "W", "R", "B"], output=["y"])
    with pytest.raises(SystemExit, match="not initializers"):
        sv.branch_weights(_graph(SimpleNamespace(initializer=[], node=[lstm])), "then", lambda i: i.value)


def test_the_shapes_are_the_ones_the_engine_checks():
    # common/vad.cpp reads vad16k.* in F32 with these shapes (PyTorch's, reversed in the GGUF)
    assert sv.WANT["stft.forward_basis_buffer"][0] == (258, 1, 256)
    assert sv.WANT["decoder.rnn.weight_hh"][0] == (512, 128)
    assert sv.RATES[16000]["chunk"] == 512 and sv.RATES[16000]["context"] == 64 and sv.RATES[16000]["right_pad"] == 64
