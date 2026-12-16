"""THE IMAGE GRID CHECK (2026-12-16, engine 0063): a llama.cpp backend build must give an image the grid upstream's
processor gives it, before it is swapped in.

The SYCL build of 771df3f8b1a0 enlarged 29 of the Met gate's 32 figures by a row and/or a column: icpx's default
-fp-model=fast turned mtmd's ceil(x / 28.0f) into ceil(x * fl(1/28)), and 84 * fl(1/28) is just above 3. The gcc
build divided exactly. Only the Met figures gate caught it (worst cosine 0.873); this check catches it at build time.

It starts the backend's own run.sh outside LocalAI, loads the deployed Nemotron 3.5.1 embed GGUF and mmproj
(read-only), embeds one synthetic PNG per size and reads each request's n_tokens from the backend's log. Upstream
(nvidia/Nemotron-3.5-Embed-1B-BF16, PixtralProcessor: patch 14, spatial_merge 2, longest_edge 1120) gives an image
already on the 28-px grid rows x (cols + 1) tokens ([IMG_BREAK] per row, the last one [IMG_END]); the request's
"passage: " framing adds FRAMING tokens. A build that differs on any size exits 1.

Usage, inside the LocalAI container, with the VeGa venv (it holds grpc and backend_pb2):
  /backends/vega-louise-llama-cpp/venv/bin/python grid_check.py <backend dir name> [--cpu]
"""
from __future__ import annotations

import base64
import os
import re
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

W = "/models/weights/llama-embed/"
GGUF = W + "nemotron-3.5.1-embed-1b-f16.gguf"
MMPROJ = W + "nemotron-3.5.1-embed-1b-mmproj-f16.gguf"
FRAMING = 4  # BOS and "passage: " (a 28x28 image is 2 + 4 = 6 tokens on the gcc build and upstream)
CELL = 28    # patch 14 x spatial merge 2

# (width, height): the Met gate's 32 figure sizes, which found the fault, and every edge of 1..12 cells square
SIZES = [(28, 28), (728, 364), (700, 448), (1120, 644), (140, 224), (448, 364), (560, 476), (644, 1036), (84, 84),
         (196, 476), (364, 504), (616, 420), (84, 280), (420, 196), (644, 728), (168, 84), (308, 420), (616, 364),
         (616, 616), (616, 308), (616, 448), (616, 476), (616, 672), (364, 364), (700, 504), (1092, 812), (28, 168),
         (420, 616), (756, 532), (756, 588)] + [(CELL * k, CELL * k) for k in range(1, 13)]


def expected_tokens(width: int, height: int) -> int:
    """Upstream PixtralProcessor's token count for an image already on the 28-px grid and within longest_edge."""
    cols, rows = -(-width // CELL), -(-height // CELL)
    return rows * (cols + 1) + FRAMING


def png(width: int, height: int) -> bytes:
    """A deterministic RGB gradient as a PNG (zlib only: the venv has no imaging library)."""
    rows = b"".join(b"\x00" + bytes((x * 7 + y * 3) & 255 for x in range(width) for _ in range(3))
                    for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def main() -> int:
    sys.path.insert(0, "/backends/vega-louise-llama-cpp")
    import backend_pb2
    import backend_pb2_grpc
    import grpc

    backend, cpu = sys.argv[1], "--cpu" in sys.argv[2:]
    port = 39981
    log_path = Path(f"/tmp/grid-check-{backend}.log")
    env = dict(os.environ, GGML_SYCL_ENABLE_DNN="0", GGML_SYCL_FA_ONEDNN="0")
    proc = subprocess.Popen([f"/backends/{backend}/run.sh", "--addr", f"127.0.0.1:{port}"], env=env,
                            stdout=log_path.open("w"), stderr=subprocess.STDOUT)
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        grpc.channel_ready_future(channel).result(timeout=120)
        stub = backend_pb2_grpc.BackendStub(channel)
        options = ([] if cpu else ["fit:off"]) + ["parallel:1", "pooling:mean", "ubatch:8192"]
        loaded = stub.LoadModel(backend_pb2.ModelOptions(
            Model=GGUF, ModelFile=GGUF, ModelPath="/models", MMProj=MMPROJ, ContextSize=8192, NBatch=8192, MMap=True,
            Embeddings=True, NGPULayers=0 if cpu else 999, Threads=8 if cpu else 6, Options=options), timeout=600)
        if not loaded.success:
            print(f"load failed: {loaded.message}")
            return 2
        for width, height in SIZES:
            image = base64.b64encode(png(width, height)).decode()
            stub.Embedding(backend_pb2.PredictOptions(Embeddings="passage: ", Images=[image]), timeout=600)
        time.sleep(1)
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
    got = [int(n) for n in re.findall(r"stop processing: n_tokens = (\d+)", log_path.read_text())]
    if len(got) != len(SIZES):
        print(f"read {len(got)} token counts for {len(SIZES)} images (log {log_path})")
        return 2
    bad = [(w, h, expected_tokens(w, h), n) for (w, h), n in zip(SIZES, got) if n != expected_tokens(w, h)]
    for w, h, want, n in bad:
        print(f"{w}x{h}: {n} tokens, upstream {want}")
    print(f"{backend}: {len(SIZES) - len(bad)} of {len(SIZES)} sizes on upstream's grid")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
