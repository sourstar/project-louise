# Which translator: MADLAD or a newer model? (2026-10-10)

*Operator, 2026-10-10: "Do not reinvent the wheel: if there is already a better
model for translations let's use that: search in LocalAI, our first choice, then
in Hugging Face." Measured on the node, read-only for Louise; no product code or
config changed. Scripts: `tools/measure/translator_choice_{build,search,score,reading}.py`;
node side `/root/xlate-choice/` (`xlate.py`, `run2.sh`/`run3.sh`, `go*.sh`, `out/`).
Local copies and raw outputs: `tools/measure/out/xlate_choice/`.*

**Built 2026-10-12 (operator: "do it"):** `[translate] reading` in
platform.toml (07 §7.8) sends what is read in Latin and Ancient Greek to
Index-Translate-9B (app/engines/translate.py `translate_reading`, the template
measured here); everything else, and every search, stays on MADLAD.

**Complete (2026-10-11).** The operator's GPU pause stopped the first run
before Index-Translate-9B and TranslateGemma-12B; both ran on 2026-10-10/11
(`go4.sh`, `go5.sh`), and all six candidates are scored on the same sets.

## Answer

- **Queries: keep MADLAD.** No candidate moves retrieval. Every one is within
  ±0.006 MRR of MADLAD on the 451 descriptive queries (paired sign tests
  p ≥ 0.91), and within one or two of the 39 titles. Only TranslateGemma-12B
  is faster (2.1 s per query against MADLAD's 3.2 s); it gains nothing, and
  its weights are under the Gemma terms. Unlike Hy-MT2, MADLAD covers
  Finnish, one of gutenberg's four main languages.
- **Reading, modern languages: MADLAD is as good as all but one.** German
  and Finnish into English: MADLAD chrF 57.0 / 51.7, Index-Translate-9B
  59.6 / 54.2, EuroLLM-9B 57.2 / 52.4. MADLAD takes 5.8 s per passage,
  Index-Translate 31 s.
- **Reading, Latin and Greek: Index-Translate-9B is the best of the small
  models.** Latin 51.6, Ancient Greek 51.9, Modern Greek 47.6, against
  34.4 / 47.3 / 43.5 for MADLAD. That is Gemma 3 27B's level (52.5 / 52.0 /
  48.6) at 10.6 GB instead of 17–18, Apache-2.0. EuroLLM-9B (50.4 / 49.3 /
  46.5) is the cheaper runner-up at 6.2 GB.
- **MADLAD cannot be retired on what was measured.** Nothing beats it for
  queries, and no candidate is as cheap for reading: 3B, one batched call.
  A Latin and Greek reading model would sit beside it, not replace it.

## Candidates

| model | where | file | languages (card) | how it is asked |
|---|---|---|---|---|
| MADLAD-400-3B-MT (today) | `louise-translate-madlad` | bf16, torch XPU | 400+ | one `/v1/completions` per batch, the JSON `{"items": [...]}` (app/engines/translate.py) |
| Hy-MT2-1.8B | LocalAI gallery `hy-mt2-1.8b-q8` | Q8_0, 1.9 GB | 33, **no Finnish** | chat: "Translate the following text into {lang}. Note that you should only output the translated result without any additional explanation:\n\n{text}" |
| Hy-MT2-7B | gallery `hy-mt2-7b-q4`, which **resolves to the Q8_0 file** | Q8_0, 8.0 GB | 33, no Finnish | the same |
| EuroLLM-9B-Instruct | gallery `eurollm-9b-instruct` | Q4_K_M, 5.6 GB | EU 24 + zh, ja, ko, … | chat: "Translate the following {src} source text to {tgt}:\n{src}: {text} \n{tgt}: " |
| Index-Translate-9B | gallery `index-translate-9b` (Apache-2.0) | Q8_0, 9.8 GB | 150 | `/v1/completions`: a Qwen3.5 turn ending in an EMPTY think block, with the card's prompt "请将以下文本翻译为{语言}，直接输出翻译结果，不要进行任何解释。\n\n{text}" |
| TranslateGemma-12B | **Hugging Face**, not in the gallery: `mradermacher/translategemma-12b-it-GGUF` | Q4_K_M, 7.3 GB, sha256 `b7aac4b4…a528` | 55, Latin included | `/v1/completions`, the GGUF's own template rendered by the caller: "You are a professional {src} ({code}) to {tgt} ({code}) translator. …" (the template wants a structured content item that LocalAI cannot pass) |

**Not run:**
- From the gallery:
  - `yanoljanext-rosetta-12b/27b` (Gemma 3 translation fine-tunes);
  - `index-translate-35b-a3b`: about 20 GB, it does not fit beside Louise's
    models;
  - the `-q4`/`-q6` variants of Hy-MT2.
- From Hugging Face: TranslateGemma 4B and 27B.

**Conditions:**
- Greedy decoding everywhere (temperature 0, top_k 1, seed 0).
- Each candidate was alone on the card, beside Louise's pinned models and
  gutenberg's live embedding.
- Each load was checked from the driver: the model plus 2 GiB free.
- Every request was guarded by `/root/GPU_PAUSE` and `out/STOP`.

## Query translation (search)

**What ran:**
- The live re-check's queries: 451 descriptive and 39 titles.
- Each query was translated into the main languages and CJK (en, fr, fi, de,
  zh, ja, ko), minus its own language. All targets of one query were in flight
  at once, as a search sends them.
- Text leg: HEAD's plan, i.e. `LanguagePlan.variants` with gutenberg's main
  languages and the query's own language searched as typed.
- Vector leg: the re-check's, the same for every translator, since it embeds
  the query as typed.
- Fusion: `retrieval._merge_rrf`, scored at the work level, before the
  reranker.

**Check:** `madlad-recheck` (the translations the re-check captured) reproduces
the shipped "rule (label)" row of one-language-per-work.md (0.245 / 0.441 /
0.630; titles 0.484 / 0.821 / 0.949). The harness is therefore the product's.

| translator | descriptive MRR | R@10 | R@50 | vs MADLAD | titles MRR | R@10 | R@50 | vs MADLAD | s / query median (p90) |
|---|---:|---:|---:|---|---:|---:|---:|---|---|
| MADLAD | 0.245 | 0.441 | 0.630 | | 0.484 | 0.821 | 0.923 | | 3.21 (4.70) |
| Hy-MT2-1.8B | 0.250 | 0.457 | 0.639 | +41/−39 | 0.504 | 0.769 | 0.923 | +7/−5 | 3.34 (4.71) |
| Hy-MT2-7B | 0.247 | 0.455 | 0.641 | +35/−36 | 0.507 | 0.769 | 0.949 | +6/−6 | 6.57 (9.64) |
| EuroLLM-9B | 0.247 | 0.448 | 0.630 | +31/−30 | 0.490 | 0.821 | 0.923 | +5/−2 | 6.47 (8.52) |
| Index-Translate-9B | 0.247 | 0.443 | 0.630 | +30/−30 | 0.489 | 0.795 | 0.974 | +5/−4 | 15.19 (21.60) |
| TranslateGemma-12B | 0.251 | 0.446 | 0.623 | +37/−38 | 0.482 | 0.821 | 0.923 | +3/−4 | **2.09** (2.57) |

All six in one run (`score_6models.out`, 2026-10-11); the titles of the first
four moved by a query or two from the first run's figures.

- **Where translation matters most, no candidate helps.** The subset is
  non-English queries whose work has no edition in their language (110).
  - MADLAD: 0.191 / R@50 0.591.
  - Hy-MT2-1.8B: 0.193 / 0.600.
  - EuroLLM: 0.184 / 0.609.
  - Index-Translate-9B: 0.190 / 0.609.
  - TranslateGemma-12B: 0.204 / 0.591 (+16/−13, p 0.71).
  - Hy-MT2-7B: 0.177 / 0.600. It loses, +7/−19 (p 0.03), the only
    significant difference in the table.
- **Why nobody wins.** The vector leg carries most of the cross-language
  recall. The text leg needs only the content words in the four main
  languages, and every translator gets those right.
- **Hy-MT2 does not know Finnish.** The product would ask it nothing for `fi`
  and search the Finnish index as typed, which is what the harness did.
- **EuroLLM runs on.** In 21 of its 490 queries (4.3 %), one translation is
  more than 3× the query's length: an appended "Note: …", an explanation or
  a repetition. Hy-MT2 and MADLAD each have 2.
- **Time.**
  - MADLAD's median was measured in the previous run (08:50–09:10), under
    the same conditions: gutenberg embedding, other candidates unloaded.
  - The four targets plus CJK take 3.2 s, against 4.0 s for the old 19
    (one-language-per-work.md, "Time"), so that open timing is now done.

## Reading (Ask page: entries, answers)

**Sets:**
- Classical: classical-translation.md's eval set.
- Modern: `evalset_modern.json`, German and Finnish passages with
  public-domain English references.
- Each candidate ran every other passage (the "half" subset). MADLAD,
  Hy-MT2-1.8B and the LLMs of 2026-10-09 are scored on the same half.

Scores are chrF (sacrebleu 2.4.3, corpus level), each passage into English:

| model | la (10) | grc (10) | el (5) | de (10) | fi (10) | s / passage (classical · modern) | tok/s |
|---|---:|---:|---:|---:|---:|---|---:|
| MADLAD | 34.4 | 47.3 | 43.5 | 57.0 | 51.7 | 2.7 · 5.8 | |
| Hy-MT2-1.8B | 39.4 | 35.7 | 38.7 | 48.2 | 40.4 | 20.7 · 17.7 | 16 |
| Hy-MT2-7B | 48.4 | 49.4 | 45.6 | 56.0 | 49.7 | 52.0 · 38.5 | 7 |
| EuroLLM-9B | **50.4** | 49.3 | 46.5 | **57.2** | **52.4** | 41.9 · 32.6 | 10 |
| Qwen3-30B-A3B (2026-10-09) | 50.4 | 52.9 | 50.3 | | | 94.2 | 4.5 |
| Gemma 3 27B (2026-10-09) | **52.5** | 52.0 | 48.6 | | | 37.5 | 11 |
| Index-Translate-9B | **51.6** | **51.9** | 47.6 | **59.6** | **54.2** | 39.6 · 31.4 | |
| TranslateGemma-12B | 49.0 | 40.9 | 45.6 | 55.6 | 51.6 | 48.7 · 8.5 | |

TranslateGemma's Ancient Greek runs long (length ratio 1.09, the only one
above 1): it adds rather than translates.

BLEU follows chrF; it is in `reading_scores.out`. On the full sets, MADLAD
scores la 35.8, de 58.6, fi 51.3, and Hy-MT2-1.8B 39.5 / 48.5 / 41.0.

### Known difference: the answer box and the reader (2026-10-22, left as it is)

The answer box is WRITTEN in the chosen language by the chat model
(`retrieval.build_answer_messages`, `answer_lang`: "write your whole answer
in the language with ISO code …"); the entries and the reader are
TRANSLATED by the translation model. Two models, so a word taken from the
sources can come out two ways: the operator asked in Italian and read
"barbican" in the answer (kept from the English source) and "barbacane" in
the reader. Left as it is (operator, 2026-10-22: "Leave it but document
it"; "barbacane" is a term of ancient military architecture, so a chat
model not knowing it is acceptable — the translation model is the one
trained for such terms). The two remedies considered, if it is reopened: a sharper answer
instruction (translate every word taken from the sources, keeping only
personal names, titles and quotations), at no extra cost; or the answer
post-translated by the translation model, one call more per answer.

### The [n] citations never reach MADLAD (2026-10-28)

The answer IS post-translated when the reader switches the page's language
after it was written, and the page refuses a translation whose `[n]` differ
from the original's (the links would open the wrong entries). The operator
saw every entry translate and the answer stay English after an
all-languages search: MADLAD does not keep the markers. Measured on the
node, a 3,300-character answer with 36 markers (München, the deployed
llama.cpp engine): into Italian six markers dropped (a whole paragraph lost
its `[8]`, `[8][9]`), into English all 36 back but `[8]` renumbered `[10]`
and `[9]` `[11]`; the `- ` list lines collapsed into one sentence; a cited
sentence glued to the next ("Heian[1].I primi"). The same model on the
torch backend had the same exposure ("[n] citations at risk", above); the
switch did not cause it, the all-languages answer (3,913 characters, many
citations) exposed it.

So app/engines/translate.py's t5 path keeps them out of the model's sight — the
standard handling of inline codes in machine translation (XLIFF/Okapi: the
codes are removed before the engine and restored after): the cut closes a
segment after a sentence that carries a citation, the segment's `[n]` are
taken out before the request and put back inside the sentence's final stop
after it ("castello [1]."); a run the chat model wrote after the stop
("banned in 1876. [8]") stays with the sentence it follows; a list item's
or heading's marker is kept out the same way and its line break kept; a
missed answer is now SAID on the page (it was silent), and every stream
request logs its outcome (`[… info:translate] stream into it: 13 items — 12
translated (3 cached), 1 missed, 7.0 s`). Tests:
tests/test_translate_t5.py ("the [n] citations and the list lines never
reach the model"), tests/browser/ask_translation_order.js step 5. Not
done: the torch backend (deploy/madlad-translate/server.py, the backout)
cuts and reassembles on the server and keeps the old exposure; it is not
serving.

Verified on the node after the deploy (München, 14:42Z): the 3,300-character
text 36/36 markers both ways, breaks and list lines kept, 7.7 s into
Italian (7.0 s before the fix: the cited sentences now close their
segments, so there are more, shorter requests). One more defect of the
model's output seen there, not the citations': now and then two sentences
of one segment come back as one word ("letterarie.Le prime"; en→fr once in
three paragraphs, it and de clean) — the output drops a space the input
had. `clean_up` puts it back (`_unglue`): a sentence stop between two
lowercase letters and an uppercase letter is such a join, an abbreviation
("Ph.D.", "U.S.A.", "e.g."), a number or a lowercase continuation is not.

Within the translation model, one passage now gets one translation
(52b1433): an entry's visible lines are translated first, then replaced by
the reader's whole-paragraph translation when the queue brings it, so the
entry and the reader agree and the rest of the passage is not translated
on its own.

## Footprint

| model | VRAM (driver) | host RSS | cold, from disk / from page cache | warm, one short request |
|---|---|---|---|---|
| MADLAD (model-profile.md) | 6,394 → 7,160 MiB | 3,561 MiB | 16.7–38.0 s | a 1-item batch 7.1 s beside the worker |
| Hy-MT2-1.8B | 2,622 MiB | 924 MiB at load, **9,215 MiB after its hour** | 32–37 s (first load of the day) | 0.19–0.36 s |
| Hy-MT2-7B (Q8) | 8,621–8,639 MiB | 1,010–1,221 MiB | 37–48 s / 8.6–10.0 s | 0.5–0.6 s |
| EuroLLM-9B (Q4_K_M) | 6,185–6,197 MiB | 718–735 MiB | 16.5 s / 7.0 s | 0.38–0.47 s |
| Index-Translate-9B (Q8) | 10,601 MiB, 12,363 under load | 1,637–1,882 MiB | 61.1 s / 9.8 s; 24.3 s | 0.39–0.44 s |
| TranslateGemma-12B (Q4_K_M) | 9,018–9,065 MiB | 1,300–2,150 MiB | 18.1 s / 6.3–9.0 s | 0.11–0.75 s |

The 9 GB RSS of Hy-MT2-1.8B appeared once, over 490 queries and 90 passages,
with `cache_ram:0`. Neither the 7B (1.0 GB) nor EuroLLM (0.7 GB) showed it.

## What went wrong on the way

1. **EuroLLM's backend went to garbage and kept answering 200 OK.**
   - After about 1 h 10 min (query 290 of 490), every translation became
     random multilingual text, and each query took 30–50 s instead of 7 s.
   - A restart fixed it. The garbled lines (kept in
     `out/q_eurollm-9b-instruct.garbled-1300.jsonl`) were dropped and
     re-run.
   - A llama.cpp SYCL translator in the product would need an output sanity
     check (length ratio, script). MADLAD did not show this here.
2. **Index-Translate ignored "no thinking".**
   - LocalAI v4.11 drops the gallery YAML's `chat_template_kwargs:
     enable_thinking: false`, and the request's as well. The model reasoned,
     and answered "" with `finish_reason: length`.
   - The workaround: `/v1/completions` with the GGUF's template rendered with
     `enable_thinking=false`, i.e. an empty `<think>\n\n</think>` block.
   - It is in `xlate.py`, and it works: 490 queries and 45 passages, none
     empty.
3. **Gallery names do not mean what they say.** `hy-mt2-7b-q4` installs the
   Q8_0 file (`resolved_variant: hy-mt2-7b-q8`).
4. **The previous runner kept loading models after its agent stopped.** The
   runners now:
   - check `GPU_PAUSE` and `STOP` before every request;
   - run a watcher that kills the run and unloads the model when either
     appears, when the card's free memory falls under 1 GiB, or when host
     MemAvailable plus reclaimable ARC falls under 4 GiB;
   - evict no one else's model.
5. **TranslateGemma would not load, and the run "succeeded" anyway.**
   - llama.cpp refused the GGUF's own chat template at init ("for example:
     --no-jinja --chat-template chatml"). Fixed with `options: use_jinja:false`
     in the YAML: the caller renders the template anyway.
   - The runner's `rc=0` covered 490 queries that were all HTTP 503s, written
     as results with an `errors` field. Its retries then kept LocalAI's
     load cooldown (which grows after each failure) running; one load after
     the cooldown expired worked. The failed outputs are kept in
     `out/failed-jinja/` and `out/failed-cooldown/`.
   - Check a run's errors, not its exit code.

## Recommendation

1. **Keep MADLAD as TRANSLATE_URL's model** for queries and for the Ask page.
   Nothing measured beats it in either job at its cost.
2. **Do not adopt Hy-MT2.** It has no Finnish, and its 1.8B reads worse than
   MADLAD everywhere except Latin.
3. **If Latin and Greek reading matter**, Index-Translate-9B (gallery, Q8_0,
   10.6 GB, Apache-2.0) is the model: Gemma 3 27B's quality on la / grc / el
   at 60 % of its VRAM, and the best German and Finnish reader too. It would
   be a second, reading-only model, used where the source is `la`, `grc` or
   `el`, loaded on demand (not pinned: it does not fit beside every pinned
   model with the reclaimer's margin). EuroLLM-9B (6.2 GB) is the fallback
   if the card is short.
4. **Do not adopt TranslateGemma-12B.** It is the fastest query translator
   and gains nothing for it; it reads Ancient Greek worse than MADLAD, and
   its weights carry the Gemma terms.
5. **Code changes if an LLM translator is ever used** (none now):
   - `app/engines/translate.py` speaks the louise-madlad batch shape. An llama.cpp
     translator needs one request per item in that model's prompt shape (the
     table above), the items of a batch sent concurrently up to the slot
     count, and the language list from config, since `{"languages": true}`
     is MADLAD's backend's own.
   - Index-Translate and TranslateGemma need `/v1/completions` with their
     templates rendered by the client.
   - EuroLLM needs its answer cut at the first line or note.
   - Every one needs the sanity check of item 1 above.
   - A new `[translate] model / shape` config key: ask first.

## Why MADLAD runs on torch, not llama.cpp (2026-10-27)

*Operator: "why we went for the python path instead of the obvious
llamacpp". It costs a 17–38 s cold load and 7.2 GB on the card, against
4–8 s for the llama.cpp models (model-profile.md).*

- **The decision is on record, in the code**
  (`deploy/madlad-translate/server.py`'s docstring, node, 2026-09-18). A
  MADLAD GGUF loaded in llama-server, but its encoder never ran: the server
  wrote `<2cs><2cs>…`, and Ollama hung. Only llama.cpp's completion tool
  translated correctly, one text per process with 18 s of load. So MADLAD
  went on PyTorch XPU. On 2026-10-03 that server's model code became a
  LocalAI Python backend unchanged (model-pool-over-localai.md@c572c3b), and it now runs
  on louise-python. Its generation settings are greedy (`BEAMS` 1),
  96-token sentence segments, batches of 32, and
  `max_new = min(512, 2 × longest + 16)`.
- **llama.cpp's library runs T5**, MADLAD's architecture
  (`llama_model_has_encoder`, `llama_encode` in `include/llama.h`), but
  only its `tools/completion` CLI calls it.
- **Its server does not.** At c0fd786 (the commit our backend builds),
  `tools/server` never calls `llama_encode`, and neither does LocalAI's
  `backend/cpp/llama-cpp/grpc-server.cpp` at v4.12.1, which is built from
  that server. So no LocalAI llama.cpp backend can serve an encoder-decoder
  model, and the "obvious" path does not exist through LocalAI.
- **The alternatives, if the load time matters:**
  - MADLAD on OpenVINO through optimum-intel's seq2seq export. It would run
    in the same louise-python backend, where MedCPT already loads on
    OpenVINO in 2.4–3.6 s.
  - Encoder-decoder support patched into our llama.cpp backend (a P3).
    That is a larger change to carry, and the place for it is upstream
    llama.cpp's server.
    - **Upstream status, checked 2026-10-27:**
      - The T5 author's own server branch (fairydreaming `t5-server`,
        Dec 2024) was never merged ("not very optimal").
      - Issue #26565 (Aug 2026) was closed as stale with no maintainer
        reply and no PR. It names the fix: `update_slots()` has no
        `llama_model_has_encoder()` branch.
      - Its prototype encodes the prompt, turns prompt caching off, and
        decodes from the decoder-start token, one request at a time.
      - `llama_context::cross` is one buffer per context, so it holds only
        with a single slot. Our models already run `parallel: 1`.
      - Only `/completions` with a raw prompt is right for T5. A chat
        template corrupts its input.
    - **As our P3:** a llama.cpp patch carried through LocalAI's
      `backend/cpp/llama-cpp/patches/` (as upstream carries its own two).
      - Cost: a rebase at every llama.cpp bump of its hottest function,
        and the client sends one request per target language in place of
        today's one batched call. Whether that is faster than torch's 3.2 s
        per query is unmeasured.
  - CTranslate2, the standard runtime for MADLAD/T5. It has no Intel GPU
    path (CUDA and CPU only).
  - Whichever runtime, its output is compared with today's on the 451 + 39
    queries before it serves. Translation is never hashed into a space, so
    the change needs no recalibration.

## Reproduce

**On the node, in `/root/xlate-choice`:**
- `setsid nohup ./go4.sh > out/go4.log 2>&1 &` runs each model through
  `run3.sh MODEL NEED_MIB COLD CMD`. That does the fit check, the cold and
  warm timings, and starts the watcher; then `xlate.py reading|queries`
  runs, resumable.
- `touch out/STOP` ends everything at once and unloads the model.

**Locally, from the repo root (Docker, `louise-rag:dev`):**
- `python tools/measure/translator_choice_build.py tools/measure/out/onelang_live/live_results.jsonl tools/measure/out/xlate_choice tools/measure/translator_choice_search.py OUT.py madlad hy-mt2-1.8b-q8 …`
- `sh tools/measure/one_language_rep_run.sh OUT.py > search.jsonl`: read-only
  container on the node, text index only, about 2 min.
- `python tools/measure/translator_choice_score.py --old tools/measure/out/onelang --live tools/measure/out/onelang_live --results search.jsonl --times tools/measure/out/xlate_choice`
- Reading: `python tools/measure/translator_choice_reading.py tools/measure/out/xlate_choice/reading/old tools/measure/out/xlate_choice/reading`
  (python:3.12-slim + sacrebleu 2.4.3).

## Waves: the simpler MADLAD-only step (proposed 2026-10-27, deferred)

*Operator, 2026-10-27: "No, keep things as they are, record the llama.cpp
improvement, I will do it in a separated session." MADLAD stays on torch.
Nothing below is built.*

*That session: 2026-10-27 night (operator: "Review the proposed improvings of
llama.cpp to use madlad model, without breaking the existing interfaces …
implement and test the code, I give you the exclusive use of the CPU/GPU
tonight"). BUILT as P4 (localai-bugs.md): the wave scheduler in the server,
under P3's guard, plus Louise's client side — app/engines/translate.py's t5 shape
(one raw `<2xx> segment` prompt per segment, the torch backend's cut, a
call's segments sent at once, the clean-up; the shape determined from the
server, never configured). The model runs on its OWN backend
(`vega-llama-cpp-t5`, deploy/vega/stage/models/louise-translate-madlad-gguf.yaml),
so the shared embedder backend was not rebuilt and no embedder became a new
engine. The gates below are run by tools/measure/t5waves.py; their results
are recorded in STATUS.md as they land.*

*The operator asked for a simpler patch than the per-sequence memory
(llama-cpp-encoder-decoder.md §9), one that impacts no other model.
Measured first (localai-bugs.md P3, "On the card"):*
- *one slot: 3.03 s per translation, ~18 s per question;*
- *time per output token is flat in the input length (×1.10 from 7 to 192
  tokens). So decode steps carry a fixed cost, not the cross recompute,
  and batching is the lever, not a cross K/V cache.*

**What it is:** a server-only addition to P3 (a P3b), under the same guard
(architecture `t5` with a decoder, generation tasks only). The library is
not touched.
- MADLAD's model file alone asks for several slots (`parallel:7`). LocalAI's
  backend already turns the unified KV cache on by default
  (`grpc-server.cpp:604`), which several T5 slots need.
- The server never encodes while a slot of the model is generating.
- When none is, every slot waiting to start is encoded in ONE encode call,
  each on its own sequence id. The library already keeps the rows of one
  call tagged per sequence, and the encoder masks sequences apart
  (llama-graph.cpp:496-499).
- Those slots then decode together, one batched step for all, as the
  server does for any model.
- Shared-prefix grouping stays off for these slots: a child would copy its
  parent's decoder state and never encode.
- A short gathering window (a few ms) keeps one question's languages, sent
  at once by the client, in one wave.

**Expected:** ~one translation's time per question (~3 s here), against
~18 s; not measured.
**Size:** ~60–100 lines on top of P3 (an estimate).
**Other models:** no code of theirs changes. Rebuilding the shared backend
still makes every SYCL embedder a new engine, measured and gated once
(invariant 12).

| Option | Pros | Cons |
|---|---|---|
| P3, one slot (status quo of the test) | Each translation alone, reproducible per translation | ~18 s per question: slower than torch |
| **P3b, waves** | Server only, T5 only, small; per-question time like torch's; 9.5–11 s cold against 17–38 s | A translation's bytes depend on its wave's members; waves depend on arrival; the client sends one request per segment (architecture's change) |
| Per-sequence memory (§9 stage 1) | Slots fully independent; upstream's shape | ~900 lines in the library's busiest files |
| Keep torch | Measured, batched, serving | 17–38 s cold, a Python process, 7.2 GB |

**Gates before MADLAD-on-llama.cpp replaces torch:**
1. Retrieval on the 451 + 39 queries, as this note's measurement ran it.
2. Waves' own byte test: the same question twice gives the same bytes
   (llama-cpp-encoder-decoder.md T3).
3. Invariant 12 on the rebuilt backend's embedders.
4. Architecture's client change: one `/v1/completions` per segment, the
   `<2xx>` prompt, and transformers' `clean_up_tokenization_spaces`
   replacements applied to the output.

**Where the work stands (2026-10-27), left in place for that session:**
- The patch: `deploy/localai/patches/0003-llama-cpp-encoder-decoder.patch`.
  It is a LocalAI commit adding
  `backend/cpp/llama-cpp/patches/0003-server-encoder-decoder.patch` on
  llama.cpp c0fd786.
- On the node (all created by this work; nothing loads them unless asked):

  | What | Where | Size |
  |---|---|---|
  | Test backend | `/mnt/ssd5/apps/localai/backends/louise-sycl-f16-llama-cpp-p3test` | 438 MB |
  | Test backend tar | `/mnt/ssd5/apps/localai/backends/.louise-llama-cpp-sycl_f16-p3test.tar` | 282 MB |
  | Model files | `/mnt/ssd5/apps/localai/models/madlad-p3-test.yaml` (bf16), `madlad-p3-test-f16.yaml` (one slot, `parallel:1`, `cache_ram:0`, context 512) | — |
  | GGUFs | `/mnt/ssd5/apps/models/madlad/madlad400-3b-mt-{bf16,f16}.gguf` | 5.5 GB each |
  | Scripts and results | `/root/madlad-gguf`: `t5cmp.py` (compare against torch; `URL#MODEL` for LocalAI), `t10.py` (cost per output token), `cmp-card-f16.jsonl` | 1.6 MB |
  | Pre-P2-rollout backends | `/mnt/ssd5/apps/localai/backends-bak-20261027` | 709 MB |

- On the dev PC:
  - `/tmp/lcpp`, the llama.cpp working tree with the patch (218 MB);
  - `/tmp/t5f`, `/tmp/t5b`, `/tmp/tmp.9KixJbUrfa` (141 MB together);
  - the Docker volume `lcpp-cpu-build`, used for the CPU check.

## Result, 2026-10-28: MADLAD on llama.cpp replaces the torch translator

The gates of tools/measure/t5waves.py on the shipped configuration (series
f8b4acdcdcb8 = P1–P4, the f32 KV cache that sidesteps the SYCL fault,
`parallel:7`), the card idle: retrieval paired-equal to torch MADLAD on the
same index (descriptive n = 451: MRR 0.254 / R@10 0.446 / R@50 0.627 on both
sides, +3/−1, p = 0.625; titles n = 39 identical); in-wave vs alone 614 of 626
(bar 90 %); the same group twice 625 of 626 (the one row: a group split into
different waves under load); **1.12 s per question (p90 1.56 s) against
torch's 3.2 s** — 2.9× faster, at 29.2 ms per token (the f32 cache's +79 %
over the F16 kernels the card cannot run right for several slots). Cold load
~10 s against 17–38 s, 6.3 GB plus ~2 GB of cache against 7.2 GB. The torch
model stays installed as `louise-translate-madlad-torch` for backout. Details:
localai-bugs.md P4 "Measured on the card". (2026-12-08, operator: "Delete the
file" — the node's copy named a backend that no longer existed,
`vega-louise-python-20261021a`, so it could not load; removed from the node
and from deploy/vega/stage/models. Its last form is in git history.)

**The first switch was backed out at 10:47 (torch live) on a client defect**
— the shape probe read LocalAI's `/v1/tokenize` answer for `<2en>` as two
tokens and took the server for the torch backend; the warm's unbounded JSON
prompt then ran 92 s. The probe now reads the vocabulary, every batch
request is bounded, and the paired test (A1: 60 questions through
/api/search under sharing, torch against GGUF) is rerun on the fixed client
before the second attempt. The numbers above stand: they were measured
against the server, not through the client. localai-bugs.md P4 "Backed out".

**Second attempt, 11:19–11:42: NOT switched.** Through Louise under gutenberg
sharing the f32-cache GGUF answers with torch's quality (341/381 identical
translations, 59/60 the same top hit) but no gain: translation median 1.95 s
against 1.68 s (+16 %), p90 equal, search total equal. Torch stays live. The
gain the idle measurement promised (2.9×) is eaten by the f32 cache's +79 %
per token on a shared card. The F16 cache comes back with P5 (localai-bugs.md:
the card fault was ggml-sycl's own src1 conversion on the oneMKL path, fixed
by us); the third attempt is on the P5 tar, A1 again, and the switch only on
a measured gain.

**P5 on the card, 12:02–12:18: the F16 cache gated green** (engine
c68167b65cb0): T4 379/379 = P3's bytes, T3 626/626 and 616/626, retrieval
paired-equal to torch, 16.3 ms per token, **0.68 s per question in waves (p90
0.96) against the f32 cache's 1.12 and torch's 3.2** — 4.7× torch on an idle
card. The third A1 (through Louise, under sharing) decides.

**SWITCHED 2026-10-28 12:43, and it stays.** The third A1, through Louise
under gutenberg sharing (the GGUF pass under more load than torch's):
translation median **1.44 s against 1.85 (−22 %)**, p90 **2.21 against 2.57
(−14 %)**, search total 10.07 against 11.08 s, 60/60 answered, 342/381
translations identical, 59/60 the same top hit. Engine c68167b65cb0 (P1–P5),
the F16 cache, `parallel:7`. The gain through Louise is a fifth, not the
4.7× of the idle card: a question's six languages cost torch one batched call
of 1.85 s, and the wave 1.44 s beside the embedder. The idle 0.68 s says the
rest is the card's sharing, scheduling.md's business, not the translator's.

## 2026-12-08: query mode's 35B — MADLAD or the chat model? (choice C: A, MADLAD stays)

Query mode's chat model is now a 35B (Qwen3.6-35B-A3B, or Qwen4-35B-A3B
as chat_large). The operator asked whether MADLAD still earns its place on
the query path. They chose C: measure first, then choose between A (MADLAD
stays) and B (the 35B translates the query in query mode). They added: "pre
load MADLAD in query mode and page it eventually".

**The preload.** Query mode's 35B left MADLAD outside the keeper's budget, so
each Quality search paid MADLAD's cold load. Query mode now preloads it past
the card and pages it, never unloading anything for it (app/engines/resident.py, "IN
QUERY MODE THE TRANSLATION MODEL IS PRELOADED OVER THE CARD";
`model_evict.make_room(page_only=True)`).

**The measurement.** `tools/measure/translator_query_mode.py` runs in the app
container, on the node, in query mode. It uses the product's own calls:
`translate.translate` for MADLAD, as Quality asks it, and
`llm.translate_query` for the 35B, as Speed asks it. It translates each
query of the live re-check with both models, alternating which goes first,
with both warm. It uses two target sets:
- `gutenberg`: October's en, fr, fi, de, zh, ja, ko, never the query's own
  language. These rows are scored with the harness above: paired MRR,
  R@10 and R@50 at the work level, and the same vector leg for both models.
- `node`: what an Ask over every collection the node holds goes out in
  today. These rows are timed only.

To run it:
- `python -m tools.measure.translator_query_mode --queries live_results.jsonl --out DIR`
  - Resumable. `touch DIR/STOP` ends it.
- `translator_choice_build.py live_results.jsonl DIR translator_choice_search.py OUT.py madlad-now chat-<model>`
- `one_language_rep_run.sh OUT.py > search.jsonl`
- `translator_choice_score.py --old … --live … --results search.jsonl --base madlad-now --times DIR`

**What decides:**
- B only if the 35B is not worse on MRR (paired, p ≥ 0.05, the subset of
  non-English queries without an edition included) AND a question's
  translation is faster on the `node` targets. The 35B is parallel:1: its
  translation and the answer queue on one slot.
- A otherwise.

**Result (München, on the node, 2026-12-08; ended 08:11Z): A, MADLAD stays.**
- Data: 490 rows per file, all in query mode.
- Code: 67a302f until 07:33Z, then 30072c9 from 07:40Z; the run stopped
  cleanly between the two.
- The preload's line, logged at 07:34:18Z: `louise-translate-madlad`
  "preloaded over the card, to be paged".

The 35B is not worse on MRR: no row reaches p < 0.05. But it is slower on
the `node` targets, and B needed both.

Fused list before the reranker, work level; each cell is MRR / R@10 / R@50:

| queries | n | madlad-now | chat-35b | wins (35B +/−) | p |
|---|---|---|---|---|---|
| descriptive | 451 | 0.256 / 0.448 / 0.630 | 0.263 / 0.459 / 0.643 | +35/−30 | 0.620 |
| English | 150 | 0.227 / 0.400 / 0.560 | 0.229 / 0.407 / 0.567 | +6/−8 | 0.791 |
| not English | 301 | 0.270 / 0.472 / 0.664 | 0.279 / 0.485 / 0.681 | +29/−22 | 0.401 |
| not English, no edition | 110 | 0.188 / 0.364 / 0.582 | 0.207 / 0.400 / 0.636 | +17/−9 | 0.169 |
| titles | 39 | 0.515 / 0.821 / 0.923 | 0.516 / 0.769 / 0.923 | +3/−5 | 0.727 |

`madlad-recheck` matches `madlad-now` (+1/−3, p = 0.625), so the index and
the harness reproduce.

Seconds per query, median (p10–p90):

| targets | madlad-now | chat-35b |
|---|---|---|
| `node` | 2.45 (1.62–3.27) | 3.42 (2.56–4.22) |
| `gutenberg` | 1.11 (0.73–1.54) | 1.55 (1.12–1.93) |

The trend favours the 35B on queries that are not English and have no
edition: +0.019 MRR, 17 wins against 9, but p = 0.169. It is worth taking
again if the 35B gets faster, or as the larger set grows.

**A defect the run found, fixed the same day.** WQ1157010-en came back empty
from the 35B both times it was asked, the second time alone, in 5.27 s and
with no exception.
- What happened: the answer's token cap, max(600, 40·N), was 600 for 14
  targets. It grew with the number of languages but not with the query's
  length (25 words). The answer, 1,855 characters of valid JSON, was cut
  mid-"sv" with "zh" never begun. `json.loads` failed, and the `except`
  returned {} without a word.
- Why it matters: in the product this path is the fallback whenever MADLAD
  fails or lacks a language. Every long query reaching it lost all its
  translations, silently.
- The fix (`llm.translate_budget`, `llm._pairs`,
  tests/test_translate_query_budget.py):
  - Each language now gets twice the query's length in tokens, plus 16.
    The cap is never lower than before, and it is 1,736 tokens for this
    query.
  - A cut answer keeps every pair it finished.
  - Whatever is lost is named in one `[query]` line, with the reason. The
    query's text is not logged.

## 2026-12-12: MADLAD pushed off the card in a search; its Q8_0 measured 2026-11-11

**The cost** (München, 2026-12-12, B70, node paused; /root/measure/madlad/):
- A translation on the card costs about 90 ms plus 16 ms per output token: one segment 260 ms back to back, four
  targets 0.34–0.45 s. Four slots decoding together cost 1.3× one slot per step: the weight reads are shared.
- Inside a search it took 1.47–1.67 s about one search in two. This is NOT the chat model's own request: six
  readings alone moved no bytes. It is plain OVERCOMMIT: chat 23.5 + MADLAD 6.9 + reranker ~3.5 GB + encoders
  want about 34 GB on the card's 32.6. The driver keeps paging out whichever model is idle; the reranker at the
  end of one search pages MADLAD out for the next. The chat's reading pays too: 0.96–1.73 s against 0.26–0.32.
- MADLAD's 0.7–1.0 GiB in GTT while resident is its host part, kept by design, not paging.

**Q8_0, measured 2026-11-11** (tools/measure/madlad_variants.py; WMT24++, 8 pairs: it, de, fr, es_MX, pt, ru,
ja, zh; 30 segments each, both directions, n = 240 per direction; through app.translate, on the engine of that
date, before the 11-24 cut-over; driver /root/measure/madlad-variants.sh, outputs
/mnt/ssd4/apps/louise-rag/data/madlad-bench/<variant>.jsonl). The results were not recorded here until now.

| variant | file | en→xx chrF++ / BLEU | xx→en chrF++ / BLEU | output same as f16 (en→xx / xx→en) | s / segment |
|---|---|---|---|---|---|
| f16 (live) | 5,887,327,488 B | 53.58 / 31.19 | 52.37 / 28.21 | 100 % | 0.953 |
| Q8_0 | 3,130,883,392 B | 53.68 / 31.29 | 52.31 / 28.14 | 98.94 / 99.05 % | 0.788 |
| Q8_0, ctx 1024 | the same | as Q8_0 | as Q8_0 | as Q8_0 | 0.784 |
| Q6_K, ctx 2048 | 2,418,801,920 B | 53.56 / 31.26 | 52.07 / 27.87 | 97.47 / 97.69 % | 0.964 |
| Q4_K_M, ctx 2048 | 1,858,125,056 B | 53.56 / 31.07 | 52.12 / 27.88 | 94.08 / 94.78 % | 1.223 |

Q8_0 kept the quality (chrF++ within ±0.1), gave f16's output 99 % of the time, ran 17 % faster per segment,
and holds 2.76 GB less weight. The file is /mnt/ssd5/apps/models/madlad/madlad400-3b-mt-q8_0.gguf (sha256
b518de4d39aa9c42b8a14df3c336fb8da6a7ba4f3154825eabfdf5a7c775dc7b). Its model entry `louise-translate-madlad-q8`
runs on the live engine (2e4a80fb0fc3) and is not the live translator.

**The reranker's Q8_0** (llama-nemotron-rerank-1b-v2-q8_0.gguf, 1,321,081,856 B against the f16's 2,479,596,416,
sha256 727b196894b6f465333b33349c638700771fa6c8cfa65f85d2f0d0dc046691ee, made 2026-11-11) has never been measured:
no model entry uses it, and there is no parity or speed row.

**Next, the operator's choice 2026-12-12 ("A and C, measure first, then we talk about the qualification"):**
measure both 8-bit files on the live engine first: memory at rest, speed, the reranker's score agreement with
f16, and whether the page rotation in a search stops with both. Qualification comes after.

**Measured and adopted, 2026-12-12** (München, the live engine 2e4a80fb0fc3, node paused; raw
/root/measure/q8/{out.txt,samples.txt,lists.jsonl}). The operator, in München's session: "Measure both now and
adopt MADLAD 8bit anyway". **MADLAD Q8_0 is LIVE** under `louise-translate-madlad`: the model file now names
madlad400-3b-mt-q8_0.gguf, the f16 backup is in /root/measure/q8/, and a cold load takes 6.1 s.

| MADLAD | f16 | Q8_0 |
|---|---|---|
| one segment ×10, median | 262 ms | 201 ms |
| a wave of 1 / 2 / 3 / 4 slots, 24 tokens | 456 / 555 / 531 / 587 ms | 356 / 474 / 468 / 494 ms |
| per step at 4 slots | 24.5 ms | 20.6 ms |
| at rest, VRAM / GTT | 6.8 / 1.0 GiB | 4.8 / 0.4–0.65 GiB |

The reranker's Q8_0, as the test entry `louise-rerank-nemotron-1b-q8`, NOT live. 22 real lists captured from 3
live searches (2–31 documents each):
- time per rerank: 366 ms for f16 against 435 ms (+19 %, slower on every list);
- at rest: 2.8 / 1.1 GiB against 2.1 / 0.5 GiB;
- agreement with f16: Kendall tau median 1.000 (min 0.989), the same top 1 on 22 of 22;
- each list's largest score difference is 0.06–0.28. That matters wherever scores are compared across lists: the
  calibrated merge across collections (05 §5.6) would need its calibration measured again.

With Q8_0 MADLAD and the f16 reranker, three gutenberg-nemo main searches, sampled every 0.2 s:
- translation 1,062 / 1,041 / 1,119 ms (it was 1,347–2,404); reading 1,936 / 941 / 1,026 ms; the whole search
  12.1 / 12.9 / 11.1 s;
- the rotation goes on: MADLAD 4.9 → 2.5 GiB at each rerank stage, the chat 23.6 ↔ 19.1 GiB;
- the card: chat 23,102 MiB, reranker 2,872, MADLAD 2,497 (it wants 4,915), the nemotron embedder 2,230, free
  1,924 of 32,656. **About 0.5 GiB is still missing.**

### Why the reranker is slower at 8 bits (read in the engine, 2026-12-12)

The operator, 2026-12-12: "Chat context stays, dig why reranker is slower at 8 bits".

**Read in the engine's SYCL backend (llama.cpp 7c02357, `ggml-sycl.cpp` `ggml_sycl_mul_mat`,
`ggml_sycl_op_mul_mat_sycl`; `fused-gemm.cpp` `fg_plain_ok`), not yet measured.** A reranker only runs
prompts: each document is one forward pass of its whole pair (`parallel:1`, one pair per ubatch), tens to
thousands of tokens wide. At that width a Q8_0 weight has no 8-bit kernel on this backend:
- the integer kernels stop at 8 columns (MMVQ), 32 (MMQ, with XMX built in) and 80 (the XMX batch path);
- the fused dequantize-in-GEMM kernel takes at most 64 columns, and never takes Q8_0 for a dense batch
  (`fg_plain_ok`: "for these formats that costs more than the one dequantization of the library GEMM");
- so every matrix goes the conversion route: the whole Q8_0 matrix is dequantized into an f16 scratch
  buffer (`dequantize_block_sycl<QK8_0>`, two values per work-item), then the SAME f16 × f16 oneMKL GEMM
  the f16 model runs (`GGML_SYCL_ENABLE_DNN=0`).

So Q8_0 does the f16 model's work plus one full dequantization of its weights per document: 112 matrices
(7 per layer × 16), 973 M weights, about 1.03 GB read and 1.95 GB written, about 3 GB of memory traffic.
At the B70's 608 GB/s that is 4.9 ms per document at best (modelled). The 69 ms per rerank fits 9–14
documents a list at 5–8 ms each. A rerank's cost in Q8_0 therefore cannot fall below f16's on this
engine, whatever the length; only fewer forward passes (several documents in one) or an 8-bit kernel at
this width would change it.

**Measured by München, 2026-12-12** (the live f16 entry and the q8 test entry; node paused, warm, one job,
f16 and q8 alternating; raw: /root/measure/q8/rrwhy.out on the node):
- the 22 captured lists (2–31 documents, 150–30,086 tokens), median of 3 each: f16 11,695 ms in all, Q8_0
  12,998 (+11 %). Fit with no intercept: Δ = 4.01 ms a document + 1.65 ms per 1,000 tokens, residual sd 4.1 ms;
- one document, 10 warm calls each:

| tokens | f16 | Q8_0 | Δ |
|---|---|---|---|
| 76 | 13.0 ms | 13.3 ms | 0.2 ms |
| 268 | 23.9 ms | 28.9 ms | 5.0 ms |
| 1,036 | 67.6 ms | 72.8 ms | 5.3 ms |
| 2,060 | 159.2 ms | 165.9 ms | 6.7 ms |

The prediction holds. Above 80 tokens a document, Q8_0 pays f16's work plus a near-fixed 5–7 ms for the
dequantization. Under 80 tokens, the XMX batch path's 8-bit kernel takes the matrix and costs nothing more.
The +19 % of the first measurement was +11 % on the same lists here. An 8-bit reranker can match f16 on
this engine only with a new kernel for wide batches (an 8-bit XMX GEMM, or a fused dequantize-in-GEMM that
decodes each weight tile once for a wide N), or with several documents in one forward pass, which changes
the batch and so the scores' last bits.

### Is an 8-bit kernel for wide batches already available? (2026-12-12)

The operator: "Check if such a kernel is already available, check also vllm". Read in each source tree:
- **llama.cpp: no.** Neither our pin (7c02357) nor master of 2026-12-12 (b7eeced) has one. Master
  rewrote the fused dequant-GEMM (+768/−522 lines) and still sends Q8_0 to it only for MoE experts
  ("q8_0 and the k-quants are not handled here, only in the grouped path").
- **vLLM: no.** Its quantization table (docs/features/quantization/README.md) marks INT8 W8A8 and GGUF
  unsupported on Intel GPU. Its Intel kernels (vllm-xpu-kernels, 2026-12-11) have five dense GEMMs: fp8
  W8A16 and W8A8, int4 W4A16 and W4A8, fp4 W4A4. All five are oneDNN calls, and none takes int8 weights.
- **oneDNN: yes, as a library call.** A matmul with f16 activations and s8 weights with K-grouped f16
  scales ("weights decompression"), on Intel GPUs since v3.5. vLLM's int4_gemm_w4a16.h is the same call
  for u4 (`set_scales` with `{group_size, 1}`, `fpmath_mode::f16, true`). Q8_0 is exactly s8 with one
  f16 scale per 32 along K, and no zero point. Our engine already links oneDNN (oneAPI 2025.3: DPC++
  2025.3.3, oneDNN 3.9.1, read on the live engine by München; `DnnlGemmWrapper`).
  - It needs the weights laid out once: the int8 values apart from the scales, and the scales as
    [K/32][N]. The bytes and the size stay the same.
  - It computes in f16, so at best it matches f16's time; it removes the 5–7 ms a document, it is not
    faster.
  - The reranker and the encoders run with `GGML_SYCL_ENABLE_DNN=0` because oneDNN's choice of kernel
    drifted run to run (invariant 12's Intel mode). This path must therefore pass the reproducibility
    measurement before any use.
- **sycl-tla (Intel's CUTLASS for SYCL, 2026-12-03): dense BMG examples exist, but none matches.**
  bf16 × s8 has group-wise scales (02_bmg_gemm_bf16_s8_bf16; the group must be a multiple of the
  k-block, scales [K/g][N]). f16 × s8 is tensor-wise only. It would be a new, header-only dependency,
  and bf16 activations change the scores against f16.
- **Faster than f16 would need int8 × int8 (int8 XMX):** oneDNN's s8 × s8 matmul with grouped scales,
  as vLLM's int4_gemm_w4a8.h does for int4. The activations are then quantized to int8 per token, so
  the scores move further than Q8_0's 0.06–0.28.
- **Which would be fastest (2026-12-12, modelled, not measured).**
  - The B70's XMX units do int8 at 367 TOPS dense (Intel's datasheet), and f16 at half that, about
    183 TFLOPS.
  - **The f16 reranker today runs at about 29–30 TFLOPS** (M2: 1,036 tokens in 67.6 ms and 2,060 in
    159.2 ms; 2 × 973 M weights × tokens, plus bidirectional attention). That is about 16 % of the f16
    peak, before any 8-bit question.
  - Ranking:
    1. int8 × int8 on the XMX units, scaled per 32 along K (2× f16's peak at best; the scores move);
    2. f16 × s8 with in-kernel dequantization (about f16's speed);
    3. today's dequantize-then-GEMM.
  - Who writes the kernel matters as much as the type:
    - oneDNN's GEMMs are machine code generated and tuned per card;
    - hand-written SYCL (`joint_matrix`) is portable but leaves speed on the table — upstream's own
      Q8_0 fused kernel lost to dequantize-then-GEMM at wide batches;
    - ESIMD can approach library speed, at the most work.
  - Profile the f16 path first. The benchmark should time oneMKL f16 against oneDNN f16 (deterministic)
    as well as the 8-bit calls.
- **The benchmark (2026-12-12): `tools/measure/rerank_gemm_bench.cpp`**, the operator: "Write the
  benchmark and send it to München".
  - It times the reranker's 7 products a layer at 76–3,072 tokens, ten ways. The ways are today's
    oneMKL f16, today's Q8_0 route, llama.cpp's own oneDNN call, oneDNN f16, oneDNN with s8 weights, and
    oneDNN fully 8-bit, each with and without `set_deterministic`.
  - It hashes every answer, so three runs show which ways reproduce themselves.
  - Checked here on the CPU SYCL device (dpcpp 2026.1.1, oneMKL 2026.1, oneDNN 3.13.2):
    - `--selftest` passes;
    - every way is bit-stable within a run and on a rebuilt primitive;
    - against the double reference: f16 3.1–3.8e-4, W8A16 1.6–2.2e-4, W8A8 with q8_1 grouping 0.8–1.0 %,
      W8A8 with one scale a token 3.0–3.5 % (the outlier channels).
  - **On the card (München, 2026-12-12 20:59–21:02Z):**
    - Setup:
      - 3 fresh-load runs; node paused;
      - built with oneAPI 2025.3 and run on the LIVE engine's own libraries (DPC++ 2025.3.3, oneMKL .so.5,
        oneDNN 3.9.1, libze_intel_gpu 26.40; a 2026.2 build cannot load them);
      - the card held 31,182 of 32,656 MiB of resident models throughout.
    - Every way built on a `jit:gemm` kernel; none skipped. Raw: /root/measure/q8/gemmbench/ on the node.
    - One forward pass's products + activation preparation (ms):

| way | 268 | 1,036 | 2,060 | 3,072 |
|---|---|---|---|---|
| mkl_f16 (live f16 path) | 11.30 | 25.38 | 45.42 | 61.50 |
| q8_mkl (live Q8_0 path) | 15.66 | 30.30 | 49.61 | 65.46 |
| q8_dequant alone | 6.05 | 6.27 | 6.25 | 6.32 |
| dnn_f16, deterministic | 10.99 | 25.17 | 47.07 | 60.39 |
| dnn_w8a16, deterministic (Q8_0's numbers) | 11.58 | 24.29 | 46.15 | 63.82 |
| dnn_w8a8_tok, deterministic | 12.24 | 31.85 | 57.53 | 81.41 |
| dnn_w8a8_g32, deterministic | 13.53 | 36.69 | 68.07 | 97.10 |
| dnn_w8a8_pc (ceiling, not Q8_0's numbers) | 8.36 | 16.83 | 29.43 | 39.94 |

    - **The products are a third of a document's time.** mkl_f16 gives 25.4 ms at 1,036 tokens and
      45.4 ms at 2,060, against München's whole forward of 67.6 and 159.2 ms. About 42 and 114 ms are
      elsewhere, and that part grows faster than the length: attention is the likely place, not yet
      profiled.
    - **The 8-bit cost is the dequantization, about 6.3 ms a forward pass** at every length (M2 measured
      5–7). oneDNN's s8-weight call removes it: Q8_0 at f16's speed, within ±3 %.
      - It even gives the live Q8_0 route's bytes for ffn_gate at 268–3,072 tokens and attn_k at 2,060
        and 3,072. The same f16 values meet a kernel from the same generator.
      - Not everywhere: ffn_gate at 76 tokens and attn_k at 1,036 differ.
    - **8-bit × 8-bit is slower than f16 with Q8_0's numbers** (one scale per 32 along K, or per token):
      the per-group scaling costs more than the int8 units save. Only the per-channel ceiling is faster
      (−34 % at 1,036, −35 % at 2,060). It needs other weights (one scale a row) and int8 activations,
      with 3–4 % error on the synthetic outlier channels.
    - **Reproducibility:**
      - Without `set_deterministic`, oneDNN's answers vary: within a run (0/2) and across loads (dnn_f16
        6 of 35 cells, dnn_w8a16 7, each W8A8 1). That is the drift that switched oneDNN off.
      - With it, every oneDNN way is identical within runs and across the 3 loads, as mkl_f16 and q8_mkl
        are.
    - **A row's bytes depend on the batch size** for oneMKL and oneDNN f16 (0/7 products equal across
      M). They are the same only for the per-channel ceiling and the reordered s8 weights. One document
      per forward pass is therefore what keeps a score's bytes (`parallel:1`).

### The engine change: Q8_0 through oneDNN's s8 weights (2026-12-12)

The operator: "2 first then 3". `engine-520-q8-dnn` is the live `engine-520-speech-vad62` plus
v520/engine/0055 (inner 1053), engine `sycl_f16-276c6daa661e` (deploy/localai/patches/v520/README.md).
- **What it does.** Under `GGML_SYCL_Q8_0_DNN=1` in a model's YAML `env`, a Q8_0 product wider than
  XMX's 80 columns goes to oneDNN's s8-weight matmul. This is the benchmark's `dnn_w8a16`,
  deterministic: Q8_0 at f16's speed, within ±3 %. It replaces dequantizing every weight to f16 at
  every product. Off by default: no live model's bytes change.
- **How.**
  - The weights are read in place: the reordered layout already holds the s8 matrix.
  - A weight is reordered at its first product. Otherwise a reranker's first wide product would take
    another route than its later ones, and the same input could give other bytes on its first call.
  - The scales are transposed once into a copy beside the weight. That is N·K/16 bytes: 60.8 MB for the
    1B reranker. The pool no longer holds the f16 copy of a weight, up to 32 MB for the largest matrix.
  - The copy is freed when the buffer is parked, reset or freed, and made again at the next product.
  - Primitives are cached per shape. oneDNN keys its compiled kernel without M, N or K, so a new
    length costs only the descriptor.
  - A shape with only oneDNN's `ref`, or refused, takes the f16 route and says so in the log.
  - Only a `MUL_MAT` of the weight itself. `MUL_MAT_ID`'s per-expert fallback passes copies of the
    expert tensor that share its extra: a first draft would have reordered one expert's slice under the
    whole tensor's flag and given every expert one expert's scales. Found reading the fallback, fixed
    before any build left this machine.
  - No SYCL graph is recorded over it, whatever oneDNN's version: it allocates a weight's scales and
    builds its primitive at the weight's first product. With `GGML_SYCL_ENABLE_GRAPH=1` (LocalAI-wide
    on the node) the f16 reranker may record graphs today; the route gives that up, so the card's
    per-document time is the number that decides.
  - `GGML_SYCL_ENABLE_DNN=0` stays: invariant 12's Intel mode keeps oneDNN's f16 GEMMs off, and this
    route is deterministic by its own attribute.
- **Checked here.** 1053 applies after the 80 inner patches with no fuzz; it builds with oneAPI 2025.3,
  the live engine's toolchain. On the CPU SYCL device with the switch on, test-backend-ops passes every Q8_0
  `MUL_MAT` case at batch 1 (81/81, the wide ones included) and the three reorder-then-wide cases (3/3). oneMKL's
  f16 GEMM fails on that device, so the switch-off route is compared on the card only.
- **On the card, before any use (München).** Build; test-backend-ops `MUL_MAT` Q8_0 with the switch on
  and off. Then the reranker's Q8_0 file in a copy entry with the switch: time a document over the 22
  lists, against f16 and against the live Q8_0 route; score bytes; reproducibility over 3 fresh loads
  and both orders. Then park and unpark with the switch, and the log line. No live YAML changes without
  the operator's word. Option 1 (the reranker at Q8_0 live, 0.7 GiB freed) waits for these numbers.
- **On the card (München, 2026-12-13 08:12–08:21Z, the operator's window; raw: /root/measure/q8/dnn/ on the
  node).** Built from 039acbb9: NAME_ONLY `276c6daa661e`, installed beside the live engine, no swap.
  - test-backend-ops (DNN=0, FA_ONEDNN=0): `MUL_MAT` q8_0 119/119 with the switch off and on; `MUL_MAT_ID` q8_0
    134/134 both ways (a first run's one failure was the card refusing 1,022 MiB for the pool at 31.2 of 32.6 GiB
    in use; passed with room); the reorder-then-wide `ADD` cases 3/3. The switch's line once, no "oneDNN has only",
    no "refused".
  - The reranker, three arms, warm, node paused, rotating order (F16 the live entry; Q8 the Q8_0 copy on the live
    engine; DNN the Q8_0 copy on `276c6daa661e` with `GGML_SYCL_Q8_0_DNN=1`):

| | F16 | Q8 | DNN |
|---|---|---|---|
| 22 lists, 250 documents, ms a document | 46.7 | 52.0 | 49.6 |
| median list | 364 ms | 427 ms | 381 ms |
| one document, 76 / 268 / 1,036 / 2,060 tokens (ms, median of 10) | 10.0 / 21.0 / 63.4 / 157.1 | 14.1 / 25.9 / 69.7 / 165.2 | 10.5 / 22.3 / 66.2 / 162.6 |
| VRAM at rest (`size_vram`) | 3,337 MB | 2,230 MB | 2,276 MB |
| host RSS | 460 MB | 499 MB | 953 MB |

  - **The route works and reproduces itself:** DNN's bytes are identical over 3 fresh loads with the lists
    forward and reversed. Against Q8: Kendall tau median 1.000 (min 0.995), max |diff| 0.021. Against F16: tau
    median 1.000 (min 0.989), max |diff| 0.285, the same top 1 on 22 of 22.
  - **It removes most of Q8_0's cost, not all:** +6 % a document against f16 (Q8: +11 %). The gap grows with the
    length (0.5 ms at 76 tokens, 5.5 at 2,060), so it is not the SYCL graphs the route gives up (a fixed cost a
    pass); the benchmark had the products within ±3 %. Not yet explained.
  - **It frees 1,061 MB of VRAM against f16**, more than the 0.5 GiB a search still lacked with MADLAD at Q8_0.
  - Host memory +450 MB against Q8: not yet split into the library's file pages (shared, reclaimable) and the
    process's own (`smaps_rollup` `RssFile`/`RssAnon`).
  - Parking could not be tested: the copy entry's backend answers 412 "does not park". The lists gave the same
    bytes after each attempt.
  - Graphs: the f16 reranker records them ("[SYCL-GRAPH] warmup complete"); with the switch, none is recorded, as
    designed. Its "disabling SYCL graphs" line is at ggml's debug level, which llama-bench does not print.

### Where a reranker document's time goes (München's profile, 2026-12-12)

The operator: "then 3". München profiled one pass of the live f16 reranker (llama-nemotron-rerank-1b-v2: 16
layers, 32 query heads on 8 KV heads, head size 64) with VTune: llama-bench built from `2e4a80fb0fc3`'s tree,
`GGML_SYCL_ENABLE_DNN=0`, `GGML_SYCL_FA_ONEDNN=0`, `GGML_SYCL_ENABLE_GRAPH=1`, node paused. Raw:
/root/measure/q8/profile/ on the node. With graphs on, VTune shows one pass.

| ms a pass | 1,036 tokens | 2,060 tokens |
|---|---|---|
| wall | 68.5 | 159.5 |
| kernels | 57.5 | 137.2 |
| between kernels (host, launches) | ~11 | ~22 |
| projections, oneMKL GEMM ×112 | 21.0 | 36.5 |
| **attention (the oneMKL flash-attention path)** | **23.6** | **74.9** |
| of which `online_softmax_chunk` ×128 | 10.3 | 39.2 |
| of which its two GEMMs | 6.0 | 27.2 |
| of which `normalize_head` and `pack_q` ×512 each | 6.8 | 7.5 |
| f32 → f16 conversions before each GEMM | 6.0 | 12.5 |
| swiglu, rms_norm, rope, pad | 6.5 | 12.9 |

**Attention is what grows: 3.2× for 2× the tokens, 47 % of the pass at 2,060.** Read in the engine
(`fattn.cpp`, `fattn-mkl.cpp`):
- From a KV length of 1,024 (a document of more than 768 tokens), this model's attention takes the oneMKL
  path. It writes every score to memory: Q·Kᵀ in f32, then a softmax kernel reads it back and writes it in
  f16, then a second GEMM reads that. That is at least 12 bytes a score, and 2.2–2.4 billion scores a pass at
  2,060 tokens: 26–29 GB, 43–48 ms at the card's 608 GB/s before any arithmetic. The softmax and both GEMMs
  run at the memory's speed, not the XMX units'.
- It also launches more than ten kernels per KV head and layer (`pack_q` and `normalize_head` four times each):
  1,300 or more a pass.
- Below 1,024 the attention takes the TILE kernel, which has no XMX path. Not profiled yet.
- `GGML_SYCL_FA_ONEDNN=0` is what keeps it there: oneDNN's fused attention (SDPA) keeps the scores on the
  chip. It is switched off for every Louise model since 2026-10-31 (NaN and wrong vectors on the embedders of
  the time). On 2026-11-07 it was exact over 3 fresh loads with 0 NaN on louise-rerank-bge and -lamar, but a
  different score function (up to 0.017 apart) for −3 % on their short documents, so it was not adopted
  (approved-encoders.md, "oneDNN switched on, measured"). The nemotron reranker was not live then.
- **A fused attention would cost the arithmetic alone** (modelled): 560–620 GFLOP at 2,060 tokens and
  140–175 at 1,036 (the KV length is padded), 19–21 and 5–6 ms at the 29–30 TFLOPS the projections reach.
  That is about −54 ms of 159.5 (−34 %) and −18 ms of 68.5 (−26 %) a document, before the launches saved.
- Any change of the attention kernel changes the scores' last bits. So oneDNN's SDPA, or a kernel of our own,
  is a new score function: the judged query set and the calibrated merge across collections (05 §5.6) are
  measured again before use (the reranker's exception rule, approved-encoders.md). The Q8_0 reranker (option 1)
  is one too; one re-calibration can cover both.
- Second in line: the conversions, 9–10 % of the kernels. q, k and v convert the same input three times,
  gate and up twice: done once each, about 2.5 % of a pass, with the same bytes.

**oneDNN's fused attention, measured (München, 2026-12-13; llama-bench on the live tree, f16, `-b/-ub 3072`,
`-r 5`, DNN=0, GRAPH=1; tokens a second):**

| arm | 76 | 268 | 512 | 1,036 | 2,060 |
|---|---|---|---|---|---|
| flash attention on, `FA_ONEDNN=0` (live) | 8,180 ± 2,034 | 14,434 ± 1,607 | 16,679 ± 952 | 16,394 ± 2,586 | 13,041 ± 958 |
| flash attention on, `FA_ONEDNN=1` | 8,924 ± 564 | 18,671 ± 1,074 | 24,724 ± 211 | 21,553 ± 123 | 18,154 ± 143 |
| flash attention off | 5,160 ± 2,092 | 10,392 ± 2,728 | 14,210 ± 2,996 | 8,699 ± 847 | 7,498 ± 350 |

- **+29 % at 268 tokens, +48 % at 512, +31 % at 1,036, +39 % at 2,060** (a pass 63.2 → 48.1 ms at 1,036,
  158 → 113.5 at 2,060), with a much smaller spread. The model predicted about a third at 2,060.
- oneDNN 3.9.1: one "sdp" partition (bmm1, scale, mask add, softmax, bmm2), implementation `ocl:micro:reusable`
  (micro_sdpa), not `ref`.
- The 22 lists' documents (query and document, template excluded): 250, 114 under 769 tokens, median 852, p10 121,
  p90 1,258, max 1,958. So most take the oneMKL path today, and all the long ones.
- Not measured yet: whether it reproduces itself over fresh loads on this model (it did on louise-rerank-bge and
  -lamar, 2026-11-07), NaN in batches, and its scores against today's.

### Both at 8 bits in a search: the card still does not fit (München, 2026-12-13)

The operator: "Measure before the performance with both MADLAD and reranker at 8 bit. Use gutenberg nemo instead of
qwen and do not load any other embedder." München, 10:14–10:22Z, the live engine 2e4a80, node paused; raw
/root/measure/q8b/. Loaded in every arm: the 35B chat, MADLAD Q8_0, the nemotron reranker, the nemotron embedder, and
nothing else. Arms: A the reranker f16 (live), B its Q8_0 file in the live entry (same options; f16 restored after), A2
f16 again. Six real gutenberg-nemo searches (main, Quality) and their answers; the first search after each change left
out.

| ms, per search | q0 | q1 | q2 | q3 | q4 | q5 |
|---|---|---|---|---|---|---|
| rerank, A (f16) | 4,622 | 5,830 | 3,687 | 5,269 | 5,401 | 5,646 |
| rerank, B (Q8_0) | 4,971 | 6,335 | 4,162 | 5,729 | 5,374 | 5,590 |
| rerank, A2 (f16) | 4,511 | 5,793 | 3,660 | | | |
| the whole search, A | 6,315 | 7,119 | 7,065 | 7,978 | 10,590 | 12,070 |
| the whole search, B | 6,277 | 8,197 | 6,891 | 8,196 | 7,204 | 8,442 |

- **Q8_0 costs the rerank 0.35–0.5 s a search (+8–10 %)** where the f16 reranker stayed on the card (q0–q3; A2 within
  0.1 s of A). At q4 and q5 the two are level only because in A a translation pushed the f16 reranker off the card
  (3,277 → 636 MiB) and its page-in was paid in the rerank.
- **B does not show the card fitting.** The language step and its translation are served from a cache per query
  (`languages_reading` 1,936.1 ms in every arm): MADLAD ran only in A's q4 and q5. Through B, MADLAD stayed half on the
  host (2,498 MiB of its 4,852 on the card), so B's quiet card (the chat flat at 23,733 MiB, 17 moves, all the
  embedder's own) is MADLAD never being asked, not room. A: 51 moves over 300 MiB, the same rotation as 2026-12-12.
- **Measured residency, MADLAD whole:** chat 23,734 + MADLAD 4,852 + reranker Q8_0 2,212 + embedder 2,233 = 33,031 MiB
  against 32,656: **~0.4 GiB over at rest with the reranker at 8 bits**, and ~1.7 GiB over at each search's peak, when
  the embedder's compute grows by 1,355 MiB for about a second (its entry runs `ubatch:8192`, sized for documents). The
  "0.5 GiB missing" of 2026-12-12 counted the chat at 23,102 and not the embedder's peak.

So the reranker at Q8_0 alone does not stop the rotation. The ~1.7 GiB must come from somewhere else as well; the
cheapest is not known yet (what MADLAD's 4,852 and the embedder's 1,355 are made of: weights, KV cache, compute).

**What the peak and the rotation cost (München's logs, 2026-12-13; no card used).** The embedder's +1,355 MiB (and
~420 MiB GTT) is its context on demand: each query creates the entry's 8192-token context (`ubatch:8192`, sized for
documents) for an 18–60-token query, in 160 ms (804 ms the first time), and frees it 0.8 s later. MADLAD runs
`context_size 2048`, 4 slots of 512, `ubatch 1024`, flash attention off; the chat 131,072 tokens (the operator: "Chat
context stays"). The buffer lines (weights, KV, compute) are hidden at this verbosity, so MADLAD's 4,852 MiB is not
split. What the rotation costs where it was measured: the chat's page-in barely shows in its first word (A against
A2, where the chat stayed on the card: q1 7,731 against 7,581 ms, q2 6,167 against 6,104); MADLAD's page-in is paid
by a search that translates and misses the language cache (with Q8_0, 1.04–1.12 s in a search against 0.2–0.5 s on a
card it already holds, 2026-12-12).

### A full 8-bit reranker: int8 weights AND int8 activations (2026-12-13, measured: faster, ranks differently)

The operator: "Test a full 8bit reranker". Everything measured so far at 8 bits kept the activations in f16 (Q8_0
through oneMKL, or through oneDNN's s8 weights, `engine-520-q8-dnn`). The benchmark's fastest arm was int8 on both
sides with one scale a weight row and one a token (`dnn_w8a8_pc`): the products of one pass 8.4 / 16.8 / 29.4 / 39.9 ms
at 268 / 1,036 / 2,060 / 3,072 tokens against 11.3 / 25.4 / 45.4 / 61.5 in f16. The products are about a third of a
document (München's profile above), so expect roughly −10 % a document, by arithmetic, before the quality is known.

- **The engine** (`engine-520-w8a8`, `sycl_f16-17443616ab5e`; deploy/localai/patches/v520/README.md): under
  `GGML_SYCL_W8A8=1` in a model's env, an F16 weight's product wider than one column is oneDNN's s8 × s8 matmul in its
  deterministic mode. The weight's s8 copy (one f16 scale a row) is made from the f16 GGUF's bytes at its first
  product; the activations are quantized at every product (one f32 scale a token). `=2` leaves `ffn_down` in f16 (its
  input after the GLU has the widest outliers). The source is the live f16 file: no new model file.
- **It costs VRAM in this form**: the f16 bytes stay, so the copy adds ~0.9 GiB to the reranker (973 M weights).
  This test answers speed and quality only. If it wins, the memory comes from loading the s8 weights instead of the
  f16 (a stored per-row s8 form), a separate change.
- **Checked here** (CPU SYCL device, oneAPI 2025.3): test-backend-ops F16 `MUL_MAT`, every case wider than one column
  through the route (85 shapes; the CPU device's oneDNN has only its reference int8 kernel, allowed by a local hack
  that is not in the patch): 139/139 with `=1` and with `=2`. Without the hack the route declines every shape there
  and the f16 GEMM answers, 258/258. One one-column case on a strided view (`m=129,n=1,k=1057`) fails or crashes on
  that device intermittently with the switch OFF as well: the device's, not the route's.
- **On the card (München, 2026-12-13 11:43–11:51Z, the operator's "Run it"; raw /root/measure/q8/w8a8/ on the
  node).** Engine `17443616ab5e` installed beside the live one; node paused; DNN=0, FA_ONEDNN=0; arms rotated per
  list and call, warm; the test entries moved out afterwards, live untouched. test-backend-ops `MUL_MAT` F16: 258/258
  with the switch unset and with `=1`, no "oneDNN has only", no "refused".

| | F16 (live) | DNN (Q8_0, s8 weights) | W8A8=1 | W8A8=2 (`ffn_down` f16) |
|---|---|---|---|---|
| 22 lists, 250 documents, ms a document | 46.8 | 49.3 | **40.1 (−14 %)** | 43.0 (−8 %) |
| median list | 365 ms | 381 | 302 | 328 |
| one document, 76 / 268 / 1,036 / 2,060 tokens (ms, median of 10) | 10.2 / 21.0 / 64.3 / 158.3 | 10.5 / 22.2 / 65.6 / 162.4 | 8.0 / 16.7 / 54.0 / 142.9 | 8.6 / 18.2 / 58.4 / 148.7 |
| Kendall tau against F16, median / min | — | 1.000 / 0.989 | **0.944 / 0.600** | 1.000 / 0.800 |
| the same top 1 as F16 | — | 22 of 22 | **18 of 22** | 21 of 22 |
| largest score difference | — | 0.285 | **1.781** | 1.039 |
| bytes over 3 fresh loads, both orders | exact | exact | exact | exact |
| VRAM at rest (`size_vram`) | 3,337 MB | 2,253 MB | 4,334 MB (+952 MiB) | 4,064 MB (+694 MiB) |

  - **Faster, as predicted** (−14 %; −10 % was the arithmetic), and the gain holds at every length (−22 % at 76
    tokens, −10 % at 2,060, where attention dominates). No SYCL graph is recorded with the switch, as designed.
  - **It ranks differently.** Int8 activations with one scale a token move whole lists (tau 0.600 on one, a different
    top 1 on 4 of 22). Keeping `ffn_down` in f16 halves the drift but keeps a different top 1 on 1 list. Whether the
    new order is worse or only different is the judged query set's question, not answered here; drift of this size
    is a new score function by any measure (05 §5.6 recalibration before any use).
  - **Reproducible:** every arm gives its own bytes over fresh loads (invariant 12 holds; `exact`).
  - **Memory goes the wrong way** in this form (+0.7–0.95 GiB).
  - **Against the alternatives measured:** oneDNN's fused attention gave +29–48 % tokens a second at 268–2,060 tokens
    (above, 2026-12-13), larger than W8A8's −8 to −14 %, with a score change of at most 0.017 where it was measured on
    other rerankers. Not proposed: W8A8 as it stands. The engine stays staged.

### The reranker's choice: f16 plus fused attention (operator, 2026-12-13)

The operator: "I agree f16 plus fused attention" (choice C of the four: A f16, B Q8_0 with the oneDNN route, C f16 with
`GGML_SYCL_FA_ONEDNN=1`, D both). The live engine already carries the switch. As a reranker exception to the exact
mode (approved-encoders.md, "oneDNN switched on, measured"), it goes live after its checks, asked of München: exact
over 3 fresh loads on the 22 lists; 0 NaN in requests of 40 / 56 / 72 (the SDPA path gave the 10-21 NaN on qwen3);
speed on the served path; the judged sets (gutenberg 490, jurifindit 175) through `rerank_bench` on identical
candidates, MRR@10 and R@10 with no significant loss. No collection carries a reranker calibration (STATUS,
2026-11-11), so none is refitted. Then the EXCEPTIONS entry in tests/vega/test_engine_settings.py, the staged YAML and
the live switch, with the operator's word in München's session.

München's first checks (2026-12-13 from 12:38Z, entry `louise-rerank-nemotron-1b-fa1` = the live YAML with
`GGML_SYCL_FA_ONEDNN` "1", live engine 2e4a80, `/root/measure/fa1/`): the same bytes over 3 fresh loads, forward and
reversed; against f16, Kendall tau median 1.000 (min 1.000), max |d| 0.0469, the same top 1 on 22 of 22 lists; 0 NaN or
error in 135 requests of 40 / 56 / 72. Speed fails: on the 22 lists, 169.9 ms a document against 46.3 (f16), every list
2.9-16× slower; one document sent again and again, 9.6 / 16.7 / 55.8 / 196.5 ms at 76 / 268 / 1,036 / 2,060 tokens
against 9.8 / 20.5 / 62.4 / 156.8. So it does not go live as measured.

The cause, read in `fattn-onednn.cpp` (the same upstream): the SDPA partition is compiled per shape, keyed on the query
length (the document's tokens) and the KV length (padded to 256 by the cache). One document again and again compiles
once; a list of documents of new lengths compiles at each one, about 140 ms each (the excess per document is 138-147 ms
on lists of 2, 6 and 31). The engine fix, staged as `engine-520-fa-bucket` (`sycl_f16-ff7e15f1e2d0`, v520/engine/0058,
inner 1056): `GGML_SYCL_FA_ONEDNN_BUCKET=N` pads the query rows to a multiple of N (zero rows, zero mask rows, computed
apart and dropped), so one compile serves every length in a bucket: N = 256 bounds the reranker's 3,072-token context
to 12 compiles. Off by default. On the CPU SYCL device with oneDNN admitted (a local switch, not in the patch),
test-backend-ops `FLASH_ATTN_EXT` F16 at 32 / 64 / 75 / 1,024 query rows: 48/48 with a mask and 8/8 without, unset, 64
and 256. Asked of München: the same checks with N = 256 (and 64), and the 2,060-token loss, which the padding does not
cure: `GGML_SYCL_FA_ONEDNN_MAX_KV` already sends KV lengths above a cap to the TILE kernel, to be measured with it.

Stopped by the operator at 13:53Z ("Stop here", München's session), before the bucket arms ran. What the stopped
quality run gave (München, `rerank_bench` gutenberg, 245 of 490 paired queries, live f16 against fa1 on 2e4a80,
`/root/measure/fa1/runs/gutenberg-speed.{L16,FA1}.jsonl`): MRR@10 0.579 against 0.581 (Δ +0.002 [+0.000, +0.006]),
nDCG@10 0.644 / 0.645, R@1 0.449 / 0.453, R@10 0.845 / 0.845, so quality unchanged. List ms p50 4678 / 4937 and p95
5863 / 9745. The fa1 / f16 ratio of median list ms falls with position, as lengths repeat in the process: 1.43 for
lists 1-50, 1.15 for 51-100, 1.00 for 101-150 and 0.99 for 151-245. So the slowdown is the per-length compile, as read in
the code, and it wears off. But once warm, fused attention is no faster than f16 on the lists the reranker serves: the
one-document gain at 268-1,036 tokens is cancelled by the loss on longer documents. The bucket switch removes only
the warm-up, so it cannot make C faster than A. Result: the reranker stays f16 with `GGML_SYCL_FA_ONEDNN` "0" (live,
unchanged), and `engine-520-fa-bucket` is not proposed. Its build (`sycl_f16-ff7e15f1e2d0`, 478 s) exists on the node
but is not installed. Not measured: bucket plus `GGML_SYCL_FA_ONEDNN_MAX_KV`, which keeps long documents on TILE. By
the single-document figures, it would gain at most the 10-18 % of the documents under about 1,000 tokens.
