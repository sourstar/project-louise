# Rerankers: what is new since the November survey (2026-12-13)

This is desk research only; no model was run. It follows [reranker-survey-2026-11.md](reranker-survey-2026-11.md) and
[reranker-comparison-2026-11.md](reranker-comparison-2026-11.md). Their status labels (NATIVE, PATCH-SMALL/MEDIUM/LARGE,
NO) and protocol keys are reused here. The live reranker is still nvidia llama-nemotron-rerank-1b-v2 f16 on the B70.
It was measured warm at 46.3 ms per document on the 2,048-token window (#87, translator-choice.md).

## Two new families, both released after 2026-11-10

| model | params | llama.cpp status | licence | Italian | published quality (own protocol) | published speed |
|---|---|---|---|---|---|---|
| nvidia/Nemotron-3.5-Rerank-1B-BF16 (2026-11-30) | 1.55B in all; text tower 1.14B: 16 layers, d 2048, 24 heads (8 KV, head 128), FFN 6144, vocab 131k | **PATCH-SMALL** (corrected by the port, below; first read as PATCH-MEDIUM): `Mistral3ForSequenceClassification` (custom code) is not registered. Upstream's `mistral3` graph already runs bidirectional for Nemotron-3.5-Embed, KV cache and all, so the port is a converter class (text tower only, `score.weight` → `cls.output`, mean pooling, RANK), the `cls_out` loader line and one server line: v520/engine/0059 | OpenMDW-1.1. The base is Ministral-3 (Apache-2.0), so no Llama licence applies | yes, 34 text languages | ViDoRe v3.1 reranking, nDCG@10, top-50 from 4 retrievers: **58.35**. On the same table, its predecessor llama-nemotron-rerank-**vl**-1b-v2 scores 53.72 and bge-reranker-v2-m3 46.60. The paper reports no text-only benchmark and does not list the text 1b-v2 we run | none |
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
text is followed by U+200C, so a document cannot form a control token, and the tokenizer's normalizer removes the U+200C
again before BPE (corrected by the port: inserting it is not enough, the texts are plain text; below).

## The port (#89, 2026-12-13): v520/engine/0059, inner 1057, staged as `engine-520-nemo35-rerank`

On the live engine (vad62) plus one mail; engine name `sycl_f16-9af7dde4f77e`. What it adds (deploy/localai/patches/
v520/README.md has the table):
- **converter**: `Mistral3ForSequenceClassification` and its text config's `Ministral3ForSequenceClassification` go
  to a subclass of upstream's Nemotron embed class. It writes pooling RANK with classifier pooling MEAN, the rerank
  template and `tokenizer.chat_template.rerank.parse_special = false`, maps the head to `cls.output.weight` and
  leaves the vision tower out. It refuses a checkpoint whose template or tokenizer no longer says why the texts
  are plain (below);
- **mistral3**: the optional `cls.output` head;
- **server**: a rerank prompt is tokenized with control tokens parsed (as upstream does, for Qwen3-Reranker's
  `<|im_start|>`) unless the model's `parse_special` key is false. The live 1b-v2 has no key: unchanged.

**Why plain text.** The template escapes; `tokenizer.json`'s normalizer is exactly the two replacements back
(`[\u200c` → `[`, `<\u200c` → `<`), and HF matches added tokens before normalizing. So the escape blocks control
tokens and BPE then sees the original text. All 1,000 added tokens start with `[` or `<`, so llama.cpp's special
parsing off is the same tokenization. The first cut inserted the U+200C and kept it. On a text with `[INST]`, `<s>` and
`</s>` it gave 67 tokens where NVIDIA's gives 57, and a score of −0.130 against −0.007.

**Checked on the CPU, here.** The reference is NVIDIA's own code (`AutoModelForSequenceClassification`,
`trust_remote_code`, the tokenizer's chat template; transformers 5.27.1, torch 2.15 CPU, float32). It ran on a 2-layer
random model built from the checkpoint's own config (hidden 64), with its tokenizer and template. The engine was
llama-server built from the patched tree, on that model converted at f32. Six pairs: NeMo question vs relevant and
unrelated text, a 688-token Italian document, `[INST]`/`<s>`/`</s>`/brackets, emoji/tab/newlines, an empty query.

| engine setting | token ids | worst score difference |
|---|---|---|
| f32 KV cache, flash attention off | identical, 6 of 6 | 1.3e-7 |
| f16 KV cache (the default) | identical | 9.2e-5 |
| first cut (U+200C kept) | 57 vs 67 on the bracket pair | 0.123 |

`tools/measure/nemotron_rerank_parity.py --variant 3.5` (new: NVIDIA's chat-template path) against that server:
tau 1.0, the same top 1 on its four default queries, max |Δ| 0.0000. The engine reproduces itself exactly with one
slot (`-np 1`). With llama-server's default four slots it did not, which is why the entries run `parallel:1`.

**Staged entry**: `deploy/vega/stage/models/louise-rerank-nemotron35-1b.yaml`, a candidate that is not live. It uses
1b-v2's live settings exactly (strict env, ctx = batch = ubatch 3,072, `parallel:1`), so the two compare on equal
terms.

**Not done here** (München, with the operator's word for the new entry): download the 3.11 GB checkpoint (bf16, the vision tower
included), convert at f16 (the text tower's 1.14 B parameters: ~2.3 GB by count) with the patched tree, build the engine, run parity on the real weights against NVIDIA's code (`--variant 3.5`;
its `model.py` needs transformers ≥ 5.12), then A3's `rerank_bench` against L16 (protocol below).

### On the card (München, 2026-12-13; the operator: "a quick 10 questions per Gutenberg and juryfindit each for speed comparison")

GGUF `nemotron-3.5-rerank-1b-f16.gguf`: 2,289,850,528 B, sha256 `18a10153105bb2acef6b99f074740d4eeaed85399ccd076145c3eeb58427270d`.
It was converted with transformers 5.27.1. The converter's own pinned 4.x fails ("TokenizersBackend does not exist"):
the checkpoint's tokenizer needs >= 5.12. Engine `9af7dde4f77e-stack-7c301a7ba437`. The node was in query mode, with the
35B chat model loaded.

**Parity on the card** (`--variant 3.5`, f16 against NVIDIA's float32):

| pairs | queries | same top 1 | median tau (min) | max \|Δ\| | reproduces | verdict |
|---|---|---|---|---|---|---|
| tool's defaults | 4 | 1.0 | 1.0 | 0.0023 | yes | pass |
| gutenberg capture | 20 | 1.0 | 0.9944 (0.9545) | 0.0052 | yes | pass |

**Speed, live 1b-v2 against 3.5** (same lists, warm):

| measure | 1b-v2 | 3.5 |
|---|---|---|
| ms per document, 22 lists / 250 documents | 46.8 | 42.8 (−8.5 %) |
| median list, ms | 364 | 334 |
| one document at 76 / 268 / 1,036 tokens, ms | 10.0 / 20.8 / 63.7 | 10.0 / 21.9 / 60.2 |
| size_vram at rest | 3.31 GB | 3.03 GB |
| host RSS | 695 MiB | 428 MiB |

Missing: the 2,060-token single document and the p95. That step got HTTP 503 because the card was full (32.6 GB at the
end, with the 35B loaded). To make room, vega-qwen3-embedding-4b was unloaded; it reloads on demand. The orders of the
two models differ (tau median 0.838, min 0.600; the same top 1 in 18 of 22 lists): they are different models, so this is
not parity.

**rerank_bench, 10 queries per set** (L16 = live 1b-v2, N35 = 3.5):

| set | MRR@10 | nDCG@10 | R@1 | R@10 | list ms p50 / p95 | ΔMRR N35 − L16 [95 % CI], p |
|---|---|---|---|---|---|---|
| gutenberg 10 | 0.531 / 0.492 | 0.596 / 0.569 | 0.40 / 0.30 | 0.80 / 0.80 | 4,804 / 6,601 vs 4,327 / 5,790 | −0.039 [−0.258, +0.171], p 0.875 |
| jurifindit 10 | 0.625 / 0.614 | 0.588 / 0.582 | 0.60 / 0.60 | 0.70 / 0.70 | 2,226 / 4,537 vs 2,356 / 4,185 | −0.011 [−0.032, +0.000], p 1.0 |

No NaN and no errors. **Reading:** the port is right on the card. 3.5 is about 9 % faster per document, and smaller on
the card and in host memory. On 10 + 10 queries its quality ties with 1b-v2: both differences are inside their intervals,
and both point slightly down. Ten queries cannot show a difference of the size that matters. Only the full A3 lists
(gutenberg 490, jurifindit 175) can decide a switch. The test entry was removed afterwards; no live YAML changed.

### The full A3 lists (München, 2026-12-13; the operator chose the bench, not the switch: "Test the fucking new reranker")

Query mode, the same engine (`9af7dde4f77e-stack-7c301a7ba437`), `rerank_bench` in-window, L16 = live 1b-v2, N35 = 3.5:

| set | MRR@10 | nDCG@10 | R@1 | R@10 | list ms p50 / p95 | ΔMRR N35 − L16 [95 % CI], p |
|---|---|---|---|---|---|---|
| gutenberg 490 | 0.626 / 0.507 | 0.678 / 0.576 | 0.514 / 0.380 | 0.841 / 0.794 | 4,682 / 6,073 vs 4,367 / 5,692 | **−0.119** [−0.147, −0.091], p 0.0001 |
| — 451 non-title queries | | | | | | −0.126, p 0.0001 |
| — 39 title queries | | | | | | −0.033, p 0.055 |
| jurifindit 175 | 0.677 / 0.720 | 0.623 / 0.660 | 0.646 / 0.691 | 0.743 / 0.771 | 2,452 / 4,899 vs 2,354 / 4,492 | **+0.043** [+0.012, +0.077], p 0.0067 |

Speed, re-run after the bench with room on the card (the idle TTS unloaded), 1b-v2 / 3.5:
- per document over 22 lists: 46.3 / 42.6 ms (p50 / p95 56.2 / 76.3 against 48.1 / 63.0);
- median list 363 / 333 ms, p95 1,468 / 1,510 ms;
- one document at 76 / 268 / 1,036 / 2,060 tokens: 10.1 / 10.2, 20.7 / 21.9, 63.3 / 60.7, 157.7 / 143.3 ms;
- at rest on the card: 3.05 / 3.02 GB.

No NaN, no errors. The test entry was removed; the engine stays installed.

**Reading.** 3.5 is not a better reranker for us across the board. It loses a lot on gutenberg (−0.119 MRR, R@1 from
0.514 to 0.380), almost all of it on the non-title queries, and gains clearly on jurifindit (+0.043). It is ~8 % faster
per document. A switch for every collection is ruled out by gutenberg. What remains is a per-collection choice (each
collection names its `rerank_model`): 3.5 for jurifindit alone would put a second ~3 GB reranker on the card for any
search that spans both kinds, and needs jurifindit's calibration refitted (09 §9.3; app/ask/retrieval.py withholds a
calibration fitted for another rerank_model, and the merge falls back to RRF).

**Decision** (operator, 2026-12-13): "Keep 1b-v2". No collection changes reranker.

### Why gutenberg (the operator: "Why the reranker is that bad with Gutenberg?"; München, `tools/measure/rerank_why.py` at d6e14f1b, file-only)

- **The ordering of languages: none of it** (corrected; a first reading called it a quarter from the deltas alone).
  Gutenberg judges each record against the question translated into the record's language, then orders all
  languages by the raw score (`RERANK_LANGUAGE_ORDER = "score"`, chosen in October on bge-reranker-v2-m3). The
  operator asked whether that rule is what costs 3.5. MRR@10 per order, 1b-v2 / 3.5 (490 queries):

  | order | 1b-v2 | 3.5 | Δ |
  |---|---|---|---|
  | shipped ("score", then CATALOG_FIRST) | 0.626 | 0.507 | −0.119 |
  | raw ("score", no CATALOG_FIRST) | 0.631 | 0.502 | −0.130 |
  | slots (each language in its fused places) | 0.591 | 0.505 | −0.086 |

  3.5 stays within 0.502–0.507 under every order. Slots narrows the gap only because it costs 1b-v2 0.035. Each
  model under its own best order: 0.631 against 0.507, −0.124. Of the records 3.5 put above the first relevant one,
  52 % are in another language, but ranking each language apart does not bring the relevant one back. Jurifindit,
  one language and one query, is the same in every order (+0.043).
- **The reading itself: all of it.** Within-list AUC (relevant against not-relevant chunks; 0.5 = no separation),
  1b-v2 / 3.5:

  | relevant chunk | gutenberg | jurifindit |
  |---|---|---|
  | < 1k chars | 0.911 / 0.828 | 0.987 / 0.991 |
  | 1k – 2k | 0.910 / 0.815 | 0.880 / 0.909 |
  | 2k – 3k | 0.921 / 0.867 | 0.834 / 0.844 |
  | 3k – 4.5k | 0.905 / 0.853 | 0.917 / 0.939 |
  | ≥ 4.5k | – | 0.876 / 0.872 |

  The gap is the same at every length, so length is not the cause (a shorter window was not tried). It is there in
  every gutenberg language: en 0.912 / 0.863, fr 0.939 / 0.862, de 0.943 / 0.895, la 0.915 / 0.787, el 0.842 / 0.713,
  fi 0.833 / 0.748. On the worst lists 3.5's first five scores sit in a band of 0.05 around −3.4 to −3.6, while 1b-v2
  spreads from +11 to −8.
- **What fits.** NVIDIA trained 3.5 for question answering ("multilingual and multimodal question-answering
  retrieval"), its 1B text tower distilled from the 8B on text, then a second stage on images. Gutenberg's set is
  book-level: any passage of the right work is relevant, though most of them do not answer the description. 3.5
  separates such passages less well (the AUC above), where 1b-v2 still grades topic and style. Jurifindit's gold
  articles do answer their questions. This is a reading, not a measurement. (The narrow band of 3.5's scores is its
  scale, not a verdict: see below.)
- **The flat band is the model's, not the port's** (München, `tools/measure/nemotron_rerank_parity.py --variant 3.5`
  on the 8 worst keys of `rerank_why`: WQ120115671:el, WQ152267:fr, WQ624852:en, WQ624852:it, WQ639493:es,
  WQ82442:fr, WQ1217245:en, WQ86440:it; query mode; the 3.5 entry added for the run and removed after). NVIDIA's
  float32 CPU code scores these lists just as flat: each list's 10 scores lie within 0.1–0.3 of one another, all
  between −3.48 and −3.81. Ours matches it: same top-1 8/8, median tau 0.983 (min 0.887), largest score difference
  0.0045, the engine reproduces its own bytes, pass. The tool takes each list's first translation and its first 10
  chunks cut at 6000 chars, not the bench's whole list; the band is the bench's.

### How NVIDIA means 3.5 to be used (the operator: "Keep 1b-v2, dig further how reranker 3.5 is supposed to be used")

Sources: the model card `nvidia/Nemotron-3.5-Rerank-1B-BF16` (its README, `chat_template.jinja`, `model.py`, read
2026-12-13) and the technical report, arXiv 2612.02850 (its HTML, §3.3, §4.3, §5, §6, Tables 6–8).

| what | NVIDIA | ours (bench and #89 port) |
|---|---|---|
| input | `chat_template.jinja`: "query: {q}\n\npassage: {d}", `[` and `<` followed by U+200C, no BOS/EOS, no title field, no instruction | the same (parity against `apply_chat_template`, pass) |
| score | mean over all tokens, a linear head without bias, the raw logit; "not a normalized probability, but rather a monotonically increasing score" (§3.3) | the same; ranked by the raw logit |
| candidates | "the top-50 candidates retrieved by" Nemotron-3.5-Embed-1B (card, Table 6) | gutenberg's own leg is Nemotron-3-Embed-1B, the same text space (nemotron-embed.md: cosine 0.99999) |
| length | context 32,768; 8B fine-tuned at 4,096 (Table 8); 1B not stated | 2,048 of its tokens |
| task | "how strongly it predicts that the passage or document contains the information required to answer the question" (card, Explainability) | gutenberg: a description of a book, every passage of it relevant |

What the sources add:
- **The narrow band is the model's scale, by design.** NVIDIA's own example scores the relevant text −3.53 and an
  unrelated biology text −3.75 (the 8B: −2.11 and −2.97); 1b-v2's card example spans +20.6 to −23.1. The 1B is
  distilled from the 8B with a listwise loss on a temperature and the teacher's scores scaled by α = 0.2 (§4.3.2,
  λKL 0.8, λCE 0.2): only the order is trained, not the spread. So the band says nothing by itself; the AUC above, which
  ignores scale, is the measure. A calibration fitted on 1b-v2's logits cannot carry over (09 §9.3 already withholds it).
- **Its training queries are questions.** Natural Questions, SQuAD, HotpotQA, Stack Exchange, MIRACL, MLQA, MLDR,
  FinQA, TAT-QA, PubMedQA, MedQuAD and code sets, plus synthetic queries generated from documents (§5.1, §5.3). Nothing
  says titles, descriptions of a work or literary text. 1b-v2's card also says question answering, but names
  "multilingual, cross-lingual" and documents up to 8,192 tokens; 3.5's card does not say cross-lingual.
- **Its text quality as a reranker is not published.** The report evaluates the rerankers only on page retrieval
  (ViDoRe v3.1 and v3, MIRACL-VISION; Table 7's "Text" row is the text of document pages, 70.75 for the 1B). No
  text-only reranking benchmark, no comparison with the text 1b-v2 (only with the vision `llama-nemotron-rerank-vl-1b-v2`,
  53.72 against 58.35 in Table 6), and no measure of text quality before and after the image stage (§4.3.3).
- **The 1B starts from Nemotron-3.5-Embed-1B** with a randomly initialised score head (§3.3).

So we already use 3.5 as NVIDIA does, apart from one thing: our gutenberg queries are not questions. The one test left
is a gutenberg arm whose queries are phrased as a question (a form per language around the translated query;
`rerank_bench --instruction-form` takes a single form, so a per-language form is a small change). The operator:
"Try". Built as `rerank_bench --questions builtin` (8577eaeb, `QUESTION_FORMS`); München's arm N35q stopped at
245 of 490 gutenberg queries when the operator said "Suspend the testing now" (2026-12-13). The run file
`/root/measure/n35/q92/runs/gutenberg-speed.N35q.jsonl` resumes where it stopped; the test entry is removed;
then the operator: "Score the finished questions" (München, file-only, `/root/measure/n35/q92/sc/`).

**The question form does not rescue 3.5.** The 244 finished queries, paired (all descriptive: the 39 title queries
sit in the second half; en 81, fr 48, de 38, it 21, fi 14, es 13, the rest ≤ 5 each):

| arm | MRR@10 | nDCG@10 | R@1 | R@10 | ΔMRR vs 1b-v2 [95 %], p |
|---|---|---|---|---|---|
| fused, no reranker | 0.331 | 0.402 | 0.205 | 0.631 | −0.247 [−0.298, −0.196], 0.0001 |
| 1b-v2 | 0.578 | 0.642 | 0.447 | 0.844 | – |
| 3.5 | 0.450 | 0.528 | 0.307 | 0.779 | −0.128 [−0.172, −0.085], 0.0001 |
| 3.5, queries as questions | 0.461 | 0.534 | 0.328 | 0.766 | −0.117 [−0.160, −0.075], 0.0001 |

- Questions against plain 3.5: +0.011 [−0.011, +0.034], p 0.34; in no language significant (it +0.086, p 0.20; en
  +0.006; fr +0.004; de −0.012; fi −0.039). Separation moves a little below 2k chars (AUC 0.792 → 0.830, 0.795 →
  0.821) and not above; it stays under 1b-v2's at every length (0.911 / 0.830 under 1k) and in most languages.
- Even the top of the interval, +0.034, closes less than a third of the gap to 1b-v2, so the second half could not
  change the reading; the run stays suspended.
- Forms: 1,088 calls; 21 fell back to English, all Japanese translations (`ja` has no form).
- This half is harder for 1b-v2 (0.578 against 0.626 over all 490).

**Where this leaves 3.5.** It is used as NVIDIA means it, its port matches NVIDIA's code, and phrasing the
descriptions as questions does not help. On gutenberg it is simply a weaker reranker than 1b-v2; on jurifindit it is
better (+0.043). 1b-v2 stays.

**Dropped** (operator, 2026-12-13: "Drop it"): no more work on Nemotron-3.5-Rerank. The port (#89, staged
engine series) and `deploy/vega/stage/models/louise-rerank-nemotron35-1b.yaml` stay as written, not live.
On the node (operator: "Delete them, keep the information we collected"; München, 2026-12-13): the 3.5 GGUF,
its HF checkpoint, engine 9af7dde4f77e (backend, image, build output) deleted, 8.37 GB; `/root/measure/n35`
(runs and scores, 119 MB) kept. Rebuilding the engine needs the staged series and the converter again.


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
