# Rerankers: what is new since the November survey (2026-12-13)

This is desk research only; no model was run. It follows [reranker-survey-2026-11.md](reranker-survey-2026-11.md) and
[reranker-comparison-2026-11.md](reranker-comparison-2026-11.md). Their status labels (NATIVE, PATCH-SMALL/MEDIUM/LARGE,
NO) and protocol keys are reused here. The live reranker is still nvidia llama-nemotron-rerank-1b-v2 f16 on the B70.
It was measured warm at 46.3 ms per document on the 2,048-token window (#87, translator-choice.md).

## Two new families, both released after 2026-11-10

| model | params | llama.cpp status | licence | Italian | published quality (own protocol) | published speed |
|---|---|---|---|---|---|---|
| nvidia/Nemotron-3.5-Rerank-1B-BF16 (2026-11-30) | 1.55B in all; text tower 1.14B: 16 layers, d 2048, 24 heads (8 KV, head 128), FFN 6144, vocab 131k | **PATCH-MEDIUM**: `Mistral3ForSequenceClassification` (custom code) is not registered. The `mistral3` graph exists upstream (YaRN + llama-4 attention scaling), but it is causal and built on the KV cache. A port needs a converter class (text tower only, `score.weight` → `cls.output`, mean pooling, RANK, not causal) plus a cache-free, non-causal graph and the `cls_out` loader line. That is the same shape as our P10 for 1b-v2 | OpenMDW-1.1. The base is Ministral-3 (Apache-2.0), so no Llama licence applies | yes, 34 text languages | ViDoRe v3.1 reranking, nDCG@10, top-50 from 4 retrievers: **58.35**. On the same table, its predecessor llama-nemotron-rerank-**vl**-1b-v2 scores 53.72 and bge-reranker-v2-m3 46.60. The paper reports no text-only benchmark and does not list the text 1b-v2 we run | none |
| nvidia/Nemotron-3.5-Rerank-8B-BF16 | 8.4B | as above | as above | yes | the same table: 60.49 | none |
| KaLM-Embedding/KaLM-Reranker-V1-{Nano,Small,Large}-R2 (2026-12-09) | 0.27B / 1B / 4B | **NO** upstream. It is a T5Gemma2 encoder-decoder. The vendor ships a patched llama.cpp CLI for V1-Small Q8_0 only: CUDA and CPU, one pair at a time, no server. Ours would be PATCH-LARGE | Apache-2.0 | yes (MIRACL 18 languages) | MIRACL **71.11 / 74.06 / 74.92**, BEIR 58.54 / 61.07 / 63.53 (card, r = 4). ViDoRe v3.1 (NVIDIA's table): Small-R2 52.97, Large-R2 56.23 | relative cost only (card: 8.65× → 2.75× by a coarse-to-fine cascade) |

Other updates:
- Horizon-Labs/multilingual-reranker-base added a sealed, independent claim set in 16 languages. On it, bge-reranker-v2-m3 still
  leads with nDCG@10 0.938. Horizon base scores 0.923 and Qwen3-Reranker-0.6B 0.920. Training remains 384 tokens per pair.
- syntriq/lupe-multilingual-reranker-{small,base}: a quantized derivative of Horizon, ONNX only. It adds nothing new.

## Speed: no benchmark transfers to the B70

No source publishes SYCL or Arc numbers. The ones that exist disagree by 40× for the same model:
- AIMultiple: bge-v2-m3 527 ms and Qwen3-0.6B 445 ms mean per call, hardware not stated.
- presenc.ai: bge-v2-m3 12 ms per pair.
- dev.to: under 100 ms per 50 on an A10G.

Agentset publishes API latencies; Hindsight measures on CPUs. Only the node's own runs count (measuring.md §6).

**Expected cost of Nemotron-3.5-Rerank-1B on the B70.** This is computed from the configs, not measured. Its products are
~10 % smaller per token than 1b-v2's (54.5 M against 60.8 M multiply-adds per layer). Its attention is 1.5× wider (24 × 128
against 32 × 64). At a 2,048-token window the two balance to about the same cost per document (+3 %). It would be no faster
than the live model.

**Input format** (`chat_template.jinja`): `query: {q}\n\npassage: {d}`, with no BOS or EOS. Every `[` and `<` in the
text is followed by U+200C, so a document cannot form a control token. The rerank template, or the caller, must reproduce
this, or the scores drift from NVIDIA's.

## What would decide

The protocol is the same as A3 (reranker-survey-2026-11.md): the same captured lists (gutenberg 490, jurifindit 175),
`rerank_bench`, node paused, warm. A parity check against NVIDIA's code on the CPU comes first. The gain the paper shows
(+4.6 nDCG@10 over its own predecessor) is on visual documents, and the predecessor it names is the VL model. On our text
lists the gain is unknown.

## Sources

- [Nemotron-3.5-Rerank-1B card](https://huggingface.co/nvidia/Nemotron-3.5-Rerank-1B-BF16): `config.json`, `model.py`, `chat_template.jinja`
- [Nemotron 3.5 retrieval report, arXiv 2612.02850](https://arxiv.org/html/2612.02850v1), Tables 1, 6 and 7, §3.3
- [KaLM-Reranker-V1-Small-R2 card](https://huggingface.co/KaLM-Embedding/KaLM-Reranker-V1-Small-R2) and [its Q8_0 GGUF card](https://huggingface.co/KaLM-Embedding/KaLM-Reranker-V1-Small-Q8_0-GGUF)
- [Horizon-Labs multilingual-reranker-base card](https://huggingface.co/Horizon-Labs/multilingual-reranker-base)
- [AIMultiple rerankers](https://aimultiple.com/rerankers), [presenc.ai open-weight rerankers 2026](https://presenc.ai/research/best-open-weight-reranker-models-2026), [dev.to reranker selection](https://dev.to/gabrielanhaia/reranker-selection-cross-encoder-vs-llm-as-reranker-vs-colbert-which-earns-its-latency-2h7o)
