# Upstream reports, ready to file (2026-10-18)

One file per recipient, each section one issue. The operator files them.
Nothing here has been filed yet.

In the sections written out since 2026-11-26 the issue itself lies between
`<!-- issue:… -->` and `<!-- /issue -->`: its first line is the title, and
nothing in it names this project, its node or its people — a test holds it
(tests/test_upstream_reports_ready_to_file.py).

**Checked against each tracker on 2026-10-18; none is already known.** The
rule (operator): skip an issue upstream already knows, unless its cause is
unknown there and we have the fix. Searched intel/torch-xpu-ops,
pytorch/pytorch, wmde/WikidataTextifier, philippesaade-wmde and
exowanderer/WikidataTextEmbedding, both Hugging Face datasets' discussions,
ggml-org/llama.cpp and mudler/LocalAI. The near hits, and why they differ:
- LocalAI #12480: a backend that dies on its own stays listed. B3 is a live
  backend left untracked after a failed eviction.
- LocalAI #8562: llama.cpp's auto-fit and `gpu_layers`, not B11.
- Issues that quote B10's or B13's log lines inside other bugs.
- llama.cpp #27771 and #27769: other SYCL wrong answers (bf16 matmul, flash
  attention), on Xe-LPG.

| file | to | issues |
|---|---|---|
| [intel-torch-xpu-ops.md](intel-torch-xpu-ops.md) | intel/torch-xpu-ops | fp32 `torch.softmax` wrong for row lengths 513–768, … (B70, torch 2.14.0/2.14.1+xpu) |
| [wmde-wikidata-textifier.md](wmde-wikidata-textifier.md) | wmde/WikidataTextifier | random alias order; formatter failures silently drop values |
| [wmde-wikidata-embedding-project.md](wmde-wikidata-embedding-project.md) | philippesaade-wmde (WikidataTextEmbedding and the HF datasets) | stale vectors kept as current (~14 %); text depends on a live wiki page; the corpus drops entity data; the card's counts |
| [ggml-llama-cpp-sycl.md](ggml-llama-cpp-sycl.md) | ggml-org/llama.cpp | SYCL embeddings non-reproducible through oneDNN's GEMM; F16×F32 batched matmul wrong for a non-contiguous `a` on the Arc Pro B70 (upstream-bugs.md S1; the same on runtimes 26.27 and 26.35, added 2026-10-28); **a refused pool commit aborts the process (localai-bugs.md B18), written out 2026-11-26** |
| [mudler-localai.md](mudler-localai.md) | mudler/LocalAI | B1–B14 of localai-bugs.md, condensed; **B17, B19, B20, B21, B22, B24, B25, B26 written out to be filed as they are** (2026-11-26; B17 as a feature request); **B27 and B28 (v5.2.0: an integrated GPU counted beside a discrete card, a discrete Arc named generically classified integrated) written out 2026-12-08**, each with a tested diff in `deploy/localai/upstream/localai-integrated-gpu-beside-discrete/`; **B29 (v5.2.0: one slow first clinfo hides an Intel GPU until the next restart) written out 2026-12-08**, its tested diff in `deploy/localai/upstream/localai-clinfo-failure-kept/` |
| [k2-fsa-omnivoice.md](k2-fsa-omnivoice.md) | k2-fsa/OmniVoice | the fade-out that cuts a sentence's last word: known upstream (#116, #245) without a fix, so a COMMENT on #245 with ours (2026-11-26) |
| [khronos-sycl-docs.md](khronos-sycl-docs.md) | KhronosGroup/SYCL-Docs | a COMMENT on the open #1092 (`sycl_khr_virtual_mem`): a property to place `physical_mem` in host memory (2026-12-06; post it first) |
| [intel-llvm.md](intel-llvm.md) | intel/llvm | a feature request: the same property for `sycl_ext_oneapi_virtual_mem` and Unified Runtime, linking the comment (2026-12-06) |
| [wikidata.md](wikidata.md) | the Wikidata team (WMDE) | STANDING (operator, 2026-10-24): every improvement to Wikidata the build finds — data defects, missing labels as a worklist, and an index of the two WMDE code files |

**Checked again on 2026-11-26, for the issues written out that day** (a web
search of both trackers, and the threads read). None is known with its cause:
- LocalAI #11970 (closed as an enhancement, v4.9.0) quotes B26's 500 in
  passing and says nothing of why: B26 is written to name it.
- LocalAI #12204 and #12425 (both merged) repair a failure BEFORE the first
  chunk of a stream; B21 is the failure after it, which neither touches.
- llama.cpp #29581 (open, stale) is B19's handler in llama.cpp's own server,
  with the fix proposed and not merged; LocalAI's `grpc-server.cpp` has its
  own copy, so B19 is written for LocalAI, naming it.
- llama.cpp #27595 (open, unconfirmed) shows B18's abort and is read there as
  a usage problem; the cause as a defect, and the fix, are ours to give.
- Nothing found for B20, B22, B24, B25, or B17's request.
- k2-fsa/OmniVoice #116 (closed) and #245 (open, stale) know the cut last
  word, with the fade named as one cause and no fix; written as a comment
  on #245, not a new issue (k2-fsa-omnivoice.md).

Not included, because there is no reproducer yet:
- jina-v3's batched `encode` failing in `torch.unique` on the B70; a plain
  `torch.unique` reproduces nothing.
- llama-server corrupting long texts when one request carries several
  (STATUS, `EMBED_BATCH=1`, 2026-08).

**Checked on 2026-12-06, for the host physical memory request** (GitHub's
search of intel/llvm, oneapi-src/unified-runtime, KhronosGroup/SYCL-Docs,
level-zero-spec and intel/compute-runtime, and the sources on intel/llvm's
`sycl` branch): nothing asks for it. `physical_mem`'s one property is
`enable_ipc` (#22113, #22115), and Unified Runtime's flags hold
`ENABLE_IPC` alone. The Khronos draft #1092 defines no property, and nobody
on it has asked (read 2026-12-06). Hence a comment there, and an issue to
intel/llvm.

**Checked on 2026-12-08, for B27 and B28.** GitHub's search of
mudler/LocalAI (issues and pull requests), and the threads read. Neither
defect is known:
- LocalAI #13694 (open, 2026-12-05) counts an iGPU whose render node was not
  passed into the container. Its fix (keep only the cards whose render node
  exists) leaves B27, whose iGPU is passed in and is still not where models
  load. B27 names it.
- LocalAI #12058 (closed) gave an APU its GTT pool as its total. That is
  right for an APU alone, and it is how the host's RAM gets into B27's sums.
- LocalAI #13537 (merged) made the model editor's quick setup follow the
  memory kind, which B28 gets wrong.
- LocalAI #9540 and #11077 (closed): a B70 not detected, or not supported.
  Neither is about its name.
- Nothing found on `isSharedMemoryGPU`, `unifiedNamePatterns`, or an
  integrated GPU in the VRAM totals beside a discrete card.

**Checked on 2026-12-08, for B29.** GitHub's search of mudler/LocalAI
(issues and pull requests) for clinfo, a clinfo timeout, `xsysinfo` with
Intel, and fdinfo. Nobody reports the failure kept:
- LocalAI #9944 (merged 2026-05-25) added the clinfo fallback, with its
  2 s timeout and its `sync.OnceValue`. B29 names it.
- LocalAI #10941 (closed 2026-07-19): "No GPU detected" on an A310 under
  v4.7.1, while `clinfo -l` in the container listed it. Its log shows an
  empty GPU vendor, which B29 does not explain. Its two comments could not
  be read here (the API refuses this session the repository).
- LocalAI #12206 (closed): a startup hang on `intel_gpu_top`, a timeout of
  another tool.
- Nothing found on a GPU detection failure being cached, or on the cached
  list's usage.
