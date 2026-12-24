# A backend that dies, and the node that has to come back without an agent (2026-12-23)

The operator's choice "4" of 2026-12-23: the recovery fixes, as a design fix, written down before any code. Every
timing below is configurable, per the operator's 2026-12-22 rule: no hard-coded timing.

## 1. What happened (18:19–19:47Z)

1. 18:19–18:22Z: Nemotron 3.5.1 Embed's backend died 8 times. The cause was a std::regex stack overflow in the
   tokenizer, on wikipedia:30000728771's 65,536-space run (fixed by engine 0068, live as `b0e3c81ba3cd`).
2. The worker treated every death as the endpoint's absence (`worker_deferrals.endpoint_unavailable`: a
   connection dropped mid-answer). That was right: it is a deferral, not an error. It then resent the same
   documents, the next backend died on them in turn, and the same happened to wikidata's documents in flight on
   the shared backend.
3. The 9th load hung in `LoadModel`. It held the card gate (server 0019) for as long as it hung: 0019 bounds the
   WAIT for the gate, not the hold.
4. At 18:33Z the watchdog stopped tracking the process (0021's path). Nothing could stop it any more.
5. The 35B's load was refused at 5 min, again and again, until the process was killed by hand at 19:47:21Z, on the
   operator's order. Nemotron embedding was down for 74 min, with no alarm.

Each step was locally reasonable, and together they needed an agent. Five gaps, one fix each.

## 2. The five fixes

| | gap | fix | standard | where |
|---|---|---|---|---|
| R1 | a load holds the card gate without a bound | at `LOCALAI_CARD_GATE_HOLD_S` (default 300 s: twice the largest measured `load_timeout_s`, qwen3.8-2b-q4's 145 s, in app/model_loads.json; the 35B's cold load is 37.4 s) the load is failed, its process ended, and the gate released, with a line naming the model and the time held | a lease on the gate, as `encoder_leases` | server patch, beside 0019 |
| R2 | a live process dropped from tracking | the "already removed by the loader" path checks whether the process is alive; if it is, the process is tracked again (and stoppable), never forgotten | — | server patch, beside 0021 |
| R3 | two loads of one model at once | one load per model at a time: later callers wait for the first load's answer and share it | Go's `golang.org/x/sync/singleflight` | server patch |
| R4 | a collection without its encoder, silently | the worker says, on the collection's card and once in the log, that its encoder has answered nothing for `encoder_silent_alarm_s` (default 600 s) while work waits; the status publisher says it, not the stage, and it clears at the first answer | — | Louise: app/node, the card |
| R5 | a document that kills its backend is resent forever | evidence, as `encoder_timeouts` does for timeouts: below | the poison message and its dead-letter queue (a queue's max deliveries); bisection of a batch (Zeller's ddmin) | Louise: app/engines, app/node/worker_deferrals.py |

### R5: blaming a document that kills its backend

Rule: deferral is not failure. A dropped connection stays the endpoint's, and nothing is written to a document on
one. The only document that may be blamed is one the evidence isolates:

1. A request dropped mid-answer (`RemoteProtocolError`, a reset, an EOF) marks every document that was in flight
   to that endpoint as a SUSPECT, in memory, per process. A worker restart forgets on the safe side.
2. A suspect is sent next ALONE: one document, nothing else in flight to that endpoint. Other documents wait for
   that one answer, so the cost is one request's time.
3. A suspect that answers is cleared. A suspect whose lone request drops again is blamed once
   `KILLS_TO_BLAME` (default 2) lone drops have each followed an answer from the endpoint to some other
   document. The written error names the evidence: "the backend died N times on this document alone". It is the
   human's to clear ("clear errors & retry"), as every error is.
4. A dead endpoint that answers nobody blames nobody, as a hung one blames nobody under `encoder_timeouts`.

On 18:19Z, this would have stopped after the second lone death of wikipedia:30000728771's request and blamed no
wikidata document. Their lone retries answer.

Where it plugs in (read 2026-12-24):
- THE SIGNAL. A backend that dies under a request is not a dropped connection to Louise: LocalAI stays up and
  answers the request 5xx, with its gRPC error in the body. Today that is `EndpointBusy` (`_endpoint_error`), the
  same as a busy card, so it cannot be told apart yet. The exact body of 18:19-18:22Z is asked of München (the
  worker's "deferred" lines); the signal is written from that text, never guessed. München's reading
  (2026-12-24): died under the request = 500 "Stream removed (recvmsg:Connection reset by peer"; a request that
  reached the dead backend = "Error while dialing ... connect:", which says nothing of its documents. LocalAI
  logs no per-request line. BUILT on `encoder-silent` e652ad5b (`EndpointDied`, `encoder_gate`).
- THE MARK. `encoder_timeouts` already keeps per-document evidence with the endpoint's answers between, passes a
  marked document over until the endpoint answers someone else, and blames at `BLAME_AFTER`. A death is a second
  kind of mark there (`kind="died"`), not a second module.
- ALONE. Every request to an encoder goes through `embeddings._post`. There, a readers-writer gate per endpoint
  (writer preference, as the server's card gate: Courtois, Heymans and Parnas 1971): an ordinary request is a
  reader, and a marked document's request is the writer. Both waits are bounded, and past the bound the request
  is a deferral. The stream sends a marked document outside its coalescer (`embeddings.coalescing(None)`), so its
  requests carry its chunks only.
- COST. Without a mark: one uncontended lock per request. With one: the stream waits for one lone request.

## 3. What this is not

- Not the engine fix: 0068 removed this crash's cause. These fixes are for the next unknown one.
- Not the room rule ("1", 2026-12-23): room that counts each model's in-call memory is its own note.
- Not a restart policy change: containers keep `restart: unless-stopped`, and an OOM kill keeps its own rule.

## 3a. What the code already had (read 2026-12-24, before writing R2 and R3)

- R3 is upstream's: the loader's loading-coalesce map makes concurrent loads of one model a single load, and its
  failure cooldown stops a model that keeps failing from being started again at once (`pkg/model/loader.go`
  `loadModel`). Nothing is built for it.
- R2 is covered by 0021 and R1 together: 0021 tracks a spawned backend again once its LoadModel answers; with R1, a
  LoadModel that never answers is ended at the bound and its process stopped, so no process runs on untracked.
  Nothing more is built for it.
- R1 is server 0023 (`server-recovery.series`, a candidate); R4 and R5 are Louise's `encoder-silent` branch
  (a10d190b, e652ad5b).

## 4. Order of work

1. R5 and R4, in Louise, with tests. No engine build is needed.
2. R1, R2 and R3, as server patches, on the one series. Each is tested by a Go test beside it. The build and swap
   are München's, on the operator's word.
