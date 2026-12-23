# Paged or parked: the evidence, per model (2026-12-10)

**The question.** The operator, 2026-12-10, through München: "For moe model
paging might be preferable, however it's your call, do some logging of only
augusto and admin to collect some evidence and decide in some days". A model
that a question has finished with gives its card room back in one of two ways:

- parked (`POST /backend/park`: its whole weights go to host memory and come
  back at its next use);
- paged (the xe driver moves its idle buffers to host memory, and brings them
  back as they are touched).

Paging may win for a MoE model, the 35B-A3B above all, because a request
touches only its active experts' pages.

**The rule until the decision** (the operator, "Both: parked where possible,
else paged"): park where the run is admitted to park, else page. Nothing is
stopped, except where the host floor refuses (412).

*Amended 2026-12-23: the order in which models give their room is docs/notes/room-order.md (R1); where this says otherwise, that note stands.*

## What is recorded

An admin's question line in `state/query-traces/<day>.jsonl`
(app/ask/query_trace.py) has a `models_used` field. It holds one entry per model
the question asked, with these fields:

| field | meaning |
|---|---|
| `ahead_ms` | a load made AHEAD of the stage that uses the model: question_card's loads ahead and after the search, or model_load's load behind its caller. These threads carry the question (`query_trace.ahead`). Its state and the reading "before" are taken at this first ask, so a model loaded ahead is met cold, not resident. Null where no load went ahead. |
| `ahead_ready_ms` | when that load made ahead returned (null where it failed): the load's cost, hidden from the stage, is `ahead_ready_ms − ahead_ms`. |
| `asked_ms`, `answered_ms` | the stage's own first ask of the model, and the model's first real answer, both in ms from the question's start. The ask is `model_load.ensure_loaded`, or the call itself for an encoder's query, the VAD, the STT and the TTS. The answer is `model_use.touch`, which every role calls after real work; checks and warms never call it. |
| `first_output_ms` | the answer minus the ask. For the chat model, its first word minus the ask. |
| `state` | how the question met the model: `resident`, `paged`, `parked`, `cold` (not loaded), or null where nothing could be read. **Paged** means at least 256 MiB (`gpu.GpuProcess.PUSHED_OUT_FLOOR`) of what the model holds on the card at rest is missing from the card; for a model under 512 MiB at rest, half of it. Where its rest is unknown, it is paged when more of it is in host memory than on the card. It is never judged by host bytes alone (2026-12-11): the 9B chat holds 680.9 MB (649.4 MiB) on the host by design. Of that, 545.6 MiB is its token table: `token_embd.weight`, Q4_K [4096, 248320], read from the GGUF header by München. llama.cpp keeps the input layer in pinned host memory. The other 103.8 MiB was not read; most likely it is the host compute buffer. Before this fix, every resident chat was written as `paged`. `paged_or_parked.py` judges such lines again: those without `rest_bytes`. |
| `rest_bytes` | what the model holds on the card at rest, where the node knows it (`resident.rest_known`, the figure the eviction judges against); null where unknown |
| `how` | `parked`, `paged by the driver`, or, for a cold model, the node's last `models` event naming it (the evictor's, the reclaimer's or a stop) |
| `card_bytes_before/after`, `host_bytes_before/after` | its process's bytes in the GPU probe's reading before the ask and after the answer. The probe reports LocalAI's pid, or the pid of the VeGa wrapper above the engine. |
| `moved_back_bytes` | the bytes its process took back on the card between those two readings (the whole load for a cold model) |
| `parked_bytes` | for a parked model, its size in host memory, as `/system` said |

Beside it, `room_decisions` holds one entry per load that met the room
(`model_evict.before_load`, called by `model_load.ensure_loaded`). Each entry has:

- `ms`, `server` and `model`;
- `ahead`: true where the load was made ahead of its stage;
- `waited_s`: how long deciding took;
- `outcome`: the `Outcome` as it is, with its `why`, the bytes needed, the
  free bytes and the host bytes, or null where no room was made;
- `deferred`: true when the load had to wait;
- `mem_available`: the host's MemAvailable at the decision, in kB.

What a FINISHED stage did with its model (parked, left to page, stopped,
kept) comes with the question pipeline (3), which makes that decision.

The record makes no request of its own. It reads model_load's cache and the
trace's own samples of the GPU probe, taken every second. The reading "before"
can be up to a second old; `reading_before_ms` gives its time.

It records only an admin's questions, through these routes:

- the Ask page's search and answer;
- `/ask/query`;
- the follow-ups;
- `/v1/chat/completions`. For a STREAMED answer only its search is recorded: the
  generator runs outside the request's context;
- `ask` over HTTP and the MCP;
- the voice clip (`heard`), for the VAD and the STT;
- the first sentence of a reading (`speech`), for the TTS.

## Reading it

    python3 -I tools/measure/paged_or_parked.py /data/state/query-traces --since 2026-12-11

This prints one row per model and state: the number of uses, the time to the
first useful output (median, p90, max) and the median bytes moved back.

## What the evidence can and cannot show yet

- **The 35B-A3B cannot park today.** Its file has no park lines. Its weights
  are about 20 GB, and the host had 17,088 − 12,288 = 4,800 MiB above the
  floor at 15:26Z. So its record will show paged and cold uses only. A parked
  arm needs the operator's word on its park lines and a host with room
  (counting the ARC is the operator's "last resort for the future").
- **In query mode nothing is unloaded while the host has memory**
  (model_evict `rule`), so most models are met resident or paged. Parked uses
  of the models that park today, the STT trio and bge-m3, become frequent once
  the question pipeline (3) parks finished stages.
