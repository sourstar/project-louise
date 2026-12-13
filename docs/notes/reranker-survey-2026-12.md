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

## bge-reranker-v2-m3 re-timed in query mode (#88, München, 2026-12-13 14:22–14:28Z)

The operator chose B, then said: "Use the query mode", and in München's session: "Run now in query mode and just 10
queries for each Gutenberg and juryfindit".

Setup:
- The node was switched from embed/running to query, with run mode acquire-only. It was restored afterwards.
- Engine 2e4a80. Both entries as staged.
- The card held 29,161 MiB at the start: the 35B chat model 25.0 GB, nemotron-3-embed 4.1 GB, bge-m3 0.9 GB and
  medcpt-query 0.5 GB, none parked. With both rerankers loaded, Nemotron took 3.34 GB and bge 1.04 GB.
- The web and worker logs show no line about the card gate, a page-in or a model pushed off the card.
- Raw files: `/root/measure/bge88/`.

| | Nemotron 1b-v2 (L16) | bge-v2-m3 (B1) |
|---|---|---|
| ms per document, 22 lists (250 documents), warm, arms alternating | 86.5 | 85.5 |
| per-document ms p50 / p95 | 104.6 / 142.0 | 98.7 / 118.9 |
| list ms median / p95 | 686 / 2,813 | 504 / 3,199 |
| one document at 76 / 268 / 1,036 / 2,060 tokens (median, Nemotron's tokens) | 18.9 / 38.3 / 115.8 / 288.1 | 14.6 / 35.2 / 149.6 / 460.0 |
| gutenberg, 10 queries (every 49th row): MRR@10, nDCG@10, R@1, R@10 | 0.531, 0.596, 0.400, 0.800 | 0.314, 0.431, 0.100, 0.800 |
| jurifindit, 10 queries (every 17th row): the same | 0.625, 0.588, 0.600, 0.700 | 0.617, 0.583, 0.600, 0.700 |

Paired differences, Nemotron minus bge: gutenberg ΔMRR +0.216 [+0.040, +0.416], p 0.064; jurifindit +0.008
[+0.000, +0.025], p 1.0. There was no NaN and no error, and bge's order agrees with Nemotron's at a median tau of 0.635.

Reading:
- **bge is no faster per document on today's engine.** It is quicker on short documents but 1.6× slower at 2,060
  tokens, and the two balance out on the served lists.
- Ten queries per set cannot move November's quality verdict, which was taken on all 490 and 175 queries (bge
  0.435 / 0.608 against 0.627 / 0.677). They do not contradict it either.
- So bge offers neither speed nor quality, and the November choice stands.

**A finding of its own: in query mode the reranker runs 1.9× slower than with the card cleared.** Nemotron took 86.5 ms
per document here against 46.3 in #87's paused run, on the same engine and lists. A single 2,060-token document took
288 against 157 ms, so the loss is on the card, not in the host's per-request overhead. The card was at ~31 of
32 GB. One cause fits the observations: the driver moving idle buffers to system memory when the card is nearly full
(#79, the MADLAD page-in), which no log line names. This was not measured. Telling it apart needs the same one-document
series with the 35B parked, the card at ~25 GB.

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
