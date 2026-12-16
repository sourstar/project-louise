# LocalAI + VeGa on an AMD card under Docker Desktop (Windows)

The dev PC's RX 9060 XT (gfx1200), 2026-10-18. The Louise node itself is
`deploy/docker/` with an env file pointing here (see `compose.yaml`).

1. **Image** — the node's LocalAI server (v5.2.0 + our server series) built on
   ROCm 10.1, with ROCm's own WSL bridge linked where the engine finds it
   (2026-12-16; it was upstream's v4.11.0 on ROCm 7.2 and librocdxg 1.2.2
   until then):
   ```
   sh deploy/localai/server/build.sh hipblas      # built louise-localai:hipblas-<digest> …
   docker build -f deploy/localai-desktop/Dockerfile.localai \
     --build-arg SERVER_IMAGE=louise-localai:hipblas-<digest> -t louise-localai:rocm deploy/localai-desktop
   ```
2. **Weights** — byte-identical to the node's (`/mnt/ssd5/apps/models`:
   `llama-embed/`, `granite/`, `bge-m3/`, `chat/`), checked with `sha256sum`,
   in a folder named by `LOUISE_WEIGHTS`.
3. **The real backend** — OUR llama.cpp engine, the node's latest series
   built for this card (2026-12-16, "port the latest engine for the AMD GPU
   as well"; "move to it"): ROCm 10.1 from source, the HIP kernels for
   gfx1200 only.
   ```
   SERIES_FILE=deploy/localai/patches/staged/engine-520-figures-cpu.series \
     sh deploy/localai/llama-cpp/build.sh hipblas <out>
   # <out>/louise-llama-cpp-hipblas-771df3f8b1a0-gfx1200.tar (+ .stack.lock)
   docker cp <out>/louise-llama-cpp-hipblas-771df3f8b1a0-gfx1200.tar \
     louise-localai-localai-1:/backends/.louise-llama-cpp-hipblas.tar   # dot-named: not listed
   curl -sf -X POST http://localhost:30286/api/backends/install-external \
     -H "Content-Type: application/json" \
     -d '{"uri":"ocifile:///backends/.louise-llama-cpp-hipblas.tar","name":"louise-rocm-llama-cpp-771df3f8b1a0-gfx1200"}'
   ```
   The name keeps `rocm`: VeGa's wrapper finds AMD's deterministic mode
   (invariant 12) by that token. The engine ships its own ROCm 10.1
   libraries; librocdxg comes from the
   image. It must be 771df3f8b1a0 or later: its CPU variants are built from
   the patched tree (0062). An older series' unpatched variants read the
   patched ggml's buffers 16 bytes off and crash at the first weight.
4. **VeGa's wrapper** in front of it, built from a COMMIT
   (`deploy/vega/stage/`, as on the node):
   ```
   sh deploy/vega/stage/stage_src.sh /tmp/vega-src.tgz HEAD     # unpack as src/
   docker run --rm -v <cache>:/cache -v <src>:/src:ro python@sha256:54c85f3c… \
     sh /src/deploy/vega/stage/fetch.sh
   docker run --rm -v localai_backends:/backends busybox mkdir -p /backends/vega-louise-llama-cpp
   docker run --rm -e PKG=vega-louise-llama-cpp -e BACKEND=louise-rocm-llama-cpp-771df3f8b1a0-gfx1200 \
     -e SOCKET=/backends/vega-louise-llama-cpp/run/receipts.sock \
     -e CARDS='{"0000:03:00.0": "AMD Radeon RX 9060 XT"}' \
     -e RUNTIME_PACKAGES='["amdrocm-runtime10.1"]' \
     -e AMD_SMI=/opt/rocm/bin/amd-smi -e OWNER=0:0 \
     -v localai_backends:/backends -v <src>:/src:ro -v <cache>:/cache:ro \
     python@sha256:54c85f3c… sh /src/deploy/vega/stage/build_vega_package.sh
   ```
   The card's address comes from `amd-smi static --bus` inside the
   LocalAI container. `amdrocm-runtime10.1` holds HIP, HSA and the bridge.
5. `LOUISE_WEIGHTS=<folder> docker compose -f deploy/localai-desktop/compose.yaml up -d`

**Determinism (CLAUDE.md invariant 12).** Every model here carries
`ROCBLAS_DEFAULT_ATOMICS_MODE=0` in its `env`; the wrapper refuses a card
run without it. Measured on this card: bit-identical run to run, across
fresh loads, for bge-m3 F16 and Qwen3-Embedding Q4_K_M
(docs/notes/approved-encoders.md, 2026-10-18).

**After every deploy** (once München's full suite has passed the commit —
docs/notes/STATUS.md, "the deploy gate"): `sh deploy/localai-desktop/smoke.sh
<env file> <sha>`. It checks only what this machine adds: one image in
worker, web and VeGa; the web at localhost and at the Tailscale address
peers dial; the worker's first round, run check and tracebacks; every
collection's copy state; LocalAI's backends; the card through /dev/dxg and
librocdxg; invariant 12 in every card model's YAML AND live (three
identical requests and a reversed order, bit-identical, through Louise's
own client); the pinned peers from the worker; the socket count
(dht-flood.md); free space on D:. Exit 1 on any FAIL.

**When the card stops answering** (Perugia, 2026-10-21: the encoder hung
at 06:15Z; LocalAI's restarts of the backend did not help; after a LocalAI
restart `amd-smi` failed with AMDSMI_STATUS_UNKNOWN_ERROR and the model fell
back to the CPU — a run the wrapper now refuses, e77c255). Windows' System
log showed nothing: the failure was inside WSL's /dev/dxg path. Pause the
collections that embed here first (`louise node pause <collection>`), then:
restarting Docker Desktop alone leaves the VM up and the card failed;
`wsl --shutdown`, then start Docker Desktop. Check `amd-smi static` sees
the card. If the web gives empty replies afterwards (wslrelay holding its
port from the old VM), restart the web container. Then rerun the smoke.

**Models:** bge-m3, granite, Qwen3-Embedding-4B and Nemotron 3.5.1 (the
default encoder, `nemotron-3.5.1-embed-1b-f16.gguf` under `llama-embed/`),
each with a CPU twin; the chat model and the reranker. Not yet: the figures
entries (`vega-nemotron-3-embed-1b-figures`, -cpu), written once the node's
are (figure-embeddings.md, step 2).

**What it does not have yet:** louise-python (MADLAD, MedCPT on torch
ROCm, 23.8 GB image, not pushed), so the chat model translates and pubmed's
MedCPT models are absent. Parking and paging are SYCL's: on this card a
model loads and unloads as upstream's does. LocalAI's GPU panel names the card "AMD GPU" (a
string LocalAI hardcodes); its VRAM figures are real (the `rocm-smi` shim).
