#!/usr/bin/env python3
"""Convert a Silero VAD ONNX model into the GGUF our llama.cpp reads.

  silero_vad.onnx (silero-vad 6.2.0's wheel, silero_vad/data/silero_vad.onnx, sha256 1a153a22...: its 16 kHz weights
  are byte-equal to audio.cpp's silero_vad_16k.safetensors, which LocalAI's audio-cpp backend runs for the node's
  live VAD entry, audio-cpp-silero-vad)
->
  a GGUF of general.architecture "silero_vad" in the layout parakeet.cpp ships (scripts/convert_silero_vad_to_gguf.py,
  MIT): both rates' weights in F32 under "vad16k." and "vad8k.", PyTorch's names and shapes.

The weights are the same numbers, so our VAD gives the live entry's segments (docs/notes/parakeet-on-our-backend.md
§11.2). Two exports are read:
  - Silero's own release (6.x): the weights as Constant nodes of the If node's two branches, PyTorch's names;
  - onnx-community's (onnx-community/silero-vad, v5; what LocalAI's silero-vad backend installs, which the node does
    not run): the weights as initializers of the branches, and its LSTM as ONNX's LSTM op: W [1, 4H, in],
    R [1, 4H, H], B [1, 8H] (W's biases, then R's), the gates in ONNX's order i, o, f, c. PyTorch's weight_ih,
    weight_hh, bias_ih and bias_hh take them in the order i, f, g (= c), o.

Needs numpy, onnx, and the gguf package of the llama.cpp tree the engine is built from (--gguf-py), as
tools/omnivoice_repack.py does: run it once, in a throwaway venv, where the model file is. --version is recorded in the
file beside the ONNX's sha256.

    python3 tools/silero_vad_gguf.py silero_vad.onnx silero-vad-6.2-f32.gguf --gguf-py <llama.cpp>/gguf-py \
        --version "silero-vad 6.2.0"
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np

# PyTorch name -> (16 kHz shape, 8 kHz shape)
WANT = {
    "stft.forward_basis_buffer": ((258, 1, 256), (130, 1, 128)),
    "encoder.0.reparam_conv.weight": ((128, 129, 3), (128, 65, 3)),
    "encoder.0.reparam_conv.bias": ((128,), (128,)),
    "encoder.1.reparam_conv.weight": ((64, 128, 3), (64, 128, 3)),
    "encoder.1.reparam_conv.bias": ((64,), (64,)),
    "encoder.2.reparam_conv.weight": ((64, 64, 3), (64, 64, 3)),
    "encoder.2.reparam_conv.bias": ((64,), (64,)),
    "encoder.3.reparam_conv.weight": ((128, 64, 3), (128, 64, 3)),
    "encoder.3.reparam_conv.bias": ((128,), (128,)),
    "decoder.rnn.weight_ih": ((512, 128), (512, 128)),
    "decoder.rnn.weight_hh": ((512, 128), (512, 128)),
    "decoder.rnn.bias_ih": ((512,), (512,)),
    "decoder.rnn.bias_hh": ((512,), (512,)),
    "decoder.decoder.2.weight": ((1, 128, 1), (1, 128, 1)),
    "decoder.decoder.2.bias": ((1,), (1,)),
}

# Silero's per-rate geometry (src/silero_vad/utils_vad.py); the 16 kHz branch is the If's then_branch
RATES = {
    16000: {"branch": "then", "prefix": "vad16k", "chunk": 512, "context": 64, "n_fft": 256, "hop": 128, "right_pad": 64},
    8000: {"branch": "else", "prefix": "vad8k", "chunk": 256, "context": 32, "n_fft": 128, "hop": 64, "right_pad": 32},
}


def lstm_from_onnx(w: np.ndarray, r: np.ndarray, b: np.ndarray) -> dict[str, np.ndarray]:
    """ONNX LSTM inputs (W [1, 4H, in], R [1, 4H, H], B [1, 8H]; gates i, o, f, c) as PyTorch's four tensors."""
    h = r.shape[2]

    def order(m: np.ndarray) -> np.ndarray:  # i, o, f, c -> i, f, c, o
        return np.concatenate([m[0:h], m[2 * h:3 * h], m[3 * h:4 * h], m[h:2 * h]], 0)

    return {
        "decoder.rnn.weight_ih": order(w[0]),
        "decoder.rnn.weight_hh": order(r[0]),
        "decoder.rnn.bias_ih": order(b[0][:4 * h]),
        "decoder.rnn.bias_hh": order(b[0][4 * h:]),
    }


def branch_weights(graph, branch: str, to_array) -> dict[str, np.ndarray]:
    """The weights of one rate: the If node's branch graph's initializers ("...Inline_0__<name>") and its LSTM."""
    top = [n for n in graph.node if n.op_type == "If"]
    if len(top) != 1:
        raise SystemExit("unexpected graph: expected exactly one top-level If node")
    sub = next(a for a in top[0].attribute if a.name == f"{branch}_branch").g
    inits = {i.name: to_array(i) for i in sub.initializer}
    out = {}
    for name, value in inits.items():
        short = name.split("Inline_0__")[-1]
        if short in WANT:
            out[short] = value
    for n in sub.node:  # Silero's own export: the weights as Constant nodes
        short = n.output[0].split("Inline_0__")[-1] if n.output else ""
        if n.op_type == "Constant" and short in WANT:
            out[short] = to_array(n.attribute[0].t)
    lstm = [n for n in sub.node if n.op_type == "LSTM"]
    if lstm and "decoder.rnn.weight_ih" not in out:
        w, r, b = (inits.get(x) for x in lstm[0].input[1:4])
        if w is None or r is None or b is None:
            raise SystemExit("the LSTM's W, R and B are not initializers of the branch")
        out.update(lstm_from_onnx(w, r, b))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("onnx", type=Path, help="the ONNX model silero-vad loads")
    ap.add_argument("output", type=Path, help="the GGUF to write")
    ap.add_argument("--gguf-py", type=Path, required=True, help="the engine's llama.cpp/gguf-py")
    ap.add_argument("--version", required=True, help="where the ONNX file comes from, recorded in the file")
    args = ap.parse_args(argv)
    sys.path.insert(0, str(args.gguf_py))
    import gguf  # the engine's own copy
    import onnx
    from onnx import numpy_helper

    raw = args.onnx.read_bytes()
    model = onnx.load_from_string(raw)
    w = gguf.GGUFWriter(str(args.output), "silero_vad")
    w.add_string("general.name", "silero-vad")
    w.add_string("general.license", "MIT")
    w.add_string("general.url", "https://github.com/snakers4/silero-vad")
    w.add_string("silero_vad.source.sha256", hashlib.sha256(raw).hexdigest())
    w.add_string("silero_vad.source.version", args.version)
    w.add_array("silero_vad.sample_rates", sorted(RATES))
    w.add_uint32("silero_vad.encoder.n_layers", 4)
    w.add_array("silero_vad.encoder.strides", [1, 2, 2, 1])
    w.add_array("silero_vad.encoder.channels", [128, 64, 64, 128])
    w.add_uint32("silero_vad.encoder.kernel", 3)
    w.add_uint32("silero_vad.lstm.hidden", 128)
    for sr, p in RATES.items():
        k = f"silero_vad.{sr}"
        w.add_uint32(f"{k}.chunk_samples", p["chunk"])
        w.add_uint32(f"{k}.context_samples", p["context"])
        w.add_uint32(f"{k}.stft.n_fft", p["n_fft"])
        w.add_uint32(f"{k}.stft.hop", p["hop"])
        w.add_uint32(f"{k}.stft.right_reflect_pad", p["right_pad"])
        tens = branch_weights(model.graph, p["branch"], numpy_helper.to_array)
        for name, shapes in WANT.items():
            t = tens.get(name)
            want = shapes[0 if sr == 16000 else 1]
            if t is None or tuple(t.shape) != want or t.dtype != np.float32:
                got = "missing" if t is None else f"{t.shape} {t.dtype}"
                raise SystemExit(f"{sr} Hz {name}: {got}, want {want} float32")
            w.add_tensor(f"{p['prefix']}.{name}", np.ascontiguousarray(t))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()
    print(f"wrote {args.output} ({args.output.stat().st_size} bytes) from {args.onnx} sha256 {hashlib.sha256(raw).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
