# mudler/LocalAI — defects found while running it (one issue each)

Line references and full detail: docs/notes/localai-bugs.md. "Seen" = on a
live node (v4.11.0, Intel Arc Pro B70). "Code" = from reading master, not
reproduced.

**B1 (code) — `transformers` backend, OpenVINO: the device test is always true.**
`if "CPU" or "NPU" in device_map:` is always true, so the GPU-only settings
(`GPU_DISABLE_WINOGRAD_CONVOLUTION`) never apply. Fix: `"CPU" in device_map or
"NPU" in device_map`, and give the inner `if` an `else` (`AUTO:-CPU` would
otherwise leave `ovconfig` unbound).

**B2 (code) — `transformers` backend, OpenVINO: embedding models are re-exported at
every load.** `OVModelForFeatureExtraction.from_pretrained(..., export=True)`
writes to a temporary directory, so OpenVINO's model cache never applies and
every load recompiles. Fix: export once into the models directory, or accept an
IR.

**B3 (code) — watchdog: a backend whose eviction fails stays running, untracked.**
Idle, LRU and busy eviction `untrack` before stopping, and a graceful stop can
fail (`ErrModelBusy` after 30 s). The process then runs outside
`max_active_backends`. Fix: untrack after a successful stop, as `evictLRUModel`
does.

**B4 (code) — memory reclaimer: memory held by another process makes it evict
every model.** `UsagePercent` is the whole device's, so when something outside
LocalAI keeps usage over the threshold, one model is evicted every 500 ms until
none is left. Fix: evict only when LocalAI's own share (`ProcessVRAM`) can bring
usage under the threshold.

**B5 (code) — `LOAD_TO_MEMORY` is ignored with `max_active_backends = 1`.**
`startup.go`: `if options.LoadToMemory != nil && !options.SingleBackend`, and
`SetMaxActiveBackends(1)` sets `SingleBackend`. Nothing is preloaded and nothing
is logged. Fix: preload the first model, or log the skip.

**B6 (code, seen by the fork matt-edmondson/LocalAI) — distributed: eviction does
not check that it frees enough.** One LRU model is evicted, and the new one is
placed on that node whether it fits or not; an estimate of 0 skips the VRAM
filter. Fix: evict until the estimate fits; never treat an unknown size as 0.

**B7 (code) — the loader goes over `max_active_backends` when the models to evict
are busy** (`retryEnforce`: 30 retries, then loads anyway). Fix: answer 503 with
`Retry-After`, as the load cooldown already does.

**B8 (seen) — `POST /models/reload` never forgets a model whose YAML was removed.**
`LoadModelConfigsFromPath` only adds. The model stays listed and loadable until
restart. Fix: drop configs whose source file is gone.

**B9 (seen) — one NaN fails the whole `/v1/embeddings` request.** Go's JSON
encoder refuses NaN, so the response is HTTP 500 and every finite vector is lost.
Fix: check each vector, and answer an error naming the input's index (or retry
it).

**B10 (seen) — a wedged backend is "deleted to recreate it" and keeps running.**
`checkIsLoaded` deletes a local process only `if !process.IsAlive()`, yet logs
"Deleting the process" every 5 minutes; seen for 7 hours. Fix: force-delete
after N failed health checks.

**B11 (seen) — memory reclaimer: a model being loaded is evicted first as
"least recently used".** Its `lastUsed` is zero during the load, so under
pressure the model a request waits for is the one stopped: 500s in a loop while
idle models stay. Fix: set `lastUsed[address] = now` in `AddAddressModelMap`, so
a model being loaded counts as just used (or skip, as busy, an address with a
request waiting on its load).

**B12 (seen) — `intel-transformers` (v4.11.0 gallery image): no OpenVINO model
can load.** optimum-intel 1.15.0 imports `openvino.runtime`, which the
openvino 2026.4.1 beside it no longer has: `ModuleNotFoundError` for every
`OVModel*` type. `intel-rerankers` (optimum-intel 2.2.0) is fine. Fix: pin
optimum-intel ≥ 2.x in `requirements-intel.txt`.

**B13 (code) — `transformers` backend: `Embedding` prints every input in full to
stderr** ("Calculated embeddings for: …"), a whole document per line in the log.
Fix: drop it, or log at debug level with a length.

**B14 (code, and seen as its consequence) — llama.cpp backend: `Embedding`
ignores the token ids it is given.** `/v1/embeddings` accepts token ids and
`core/backend/embeddings.go` sends them as `PredictOptions.EmbeddingTokens`
with an empty text; `grpc-server.cpp` reads only the text, so the request is
refused ("Input content cannot be empty"). Fix: when `EmbeddingTokens` is
set, embed them, with the special tokens a text gets (so embedding a text's
tokens is embedding the text) — patch ready,
`deploy/localai/patches/0002-llama-cpp-embed-token-ids.patch`.

---

# After B14: found on v5.0.1, written out to be filed as they are (2026-11-26)

One issue each. What lies between `<!-- issue:Bnn -->` and `<!-- /issue -->`
is the issue: its first line is the title, the rest the body, and nothing in
it names this project, its node or its people. The line above each is for
whoever files it and stays here. Each claim about LocalAI's code was read in
v5.0.1's own source (`dd5780a`); "measured" and "seen" say where a number
comes from. The tracker was searched on 2026-11-26 (README.md has the near
hits).

Not here, and why: B15 is fixed upstream (v5.0.0, #13186); B16 is known to
llama.cpp (#5763, #26565); B18 is llama.cpp's and is in
[ggml-llama-cpp-sycl.md](ggml-llama-cpp-sycl.md); B23 was a defect of our
own patch, not of LocalAI; B30 (an APU's GTT pool reported as its VRAM) is
upstream's choice in #12058, and naming the pool apart adds fields to the JSON.

## B21 — a stream that fails after its first chunk ends as a complete answer

*For the filer: the most serious of these — a wrong answer delivered as
right, on every chat model. Our fix is
`deploy/localai/patches/staged/0025-llama-cpp-stream-fails-after-its-first-chunk.patch`
(9 lines, written as a mail for LocalAI: attach it or open it as the PR).
Live in our engine since 2026-11-25; localai-bugs.md B21.*

<!-- issue:B21 -->
llama-cpp backend: PredictStream tests only its first result for an error; a failure after the first chunk ends the stream with status OK

**LocalAI version:** v5.0.1 (`backend/cpp/llama-cpp/grpc-server.cpp`).

**Describe the bug.** `PredictStream` checks `first_result->is_error()` and
returns the error as the gRPC status (since #12425). The results that follow
are read in the `while (rd.has_next())` loop and are never tested: an error
result is passed to `build_reply_from_json` like any other, its JSON has no
content, so it is written as one more, empty, reply. The loop then ends and
the call returns `grpc::Status::OK`.

So a generation that fails in the middle — a computation that fails on the
device, any error llama.cpp's server reports after the first chunk — reaches
the client as a normal end of stream. The answer is cut short and nothing
says so: no error chunk, no error status. #12204 says "a failure after the
first chunk keeps the in-stream error chunk", but the backend never reports
that failure, so there is no chunk to keep.

**To reproduce.** It needs an error after the first chunk. We used a build
in which one graph computation is made to fail after the first chunk of a
stream. With a prompt that otherwise gives 50 chunks: before, the call ends
OK after 4 chunks; with the fix below it ends `INTERNAL "Compute error."`
after 3, and the next stream from the same process is whole. Through
`/v1/chat/completions` with `stream: true` the fixed build ends with the
error object and `[DONE]`, without a `finish_reason`.

**Expected behavior.** A later error ends the stream with the error as its
status, as an error at the first result already does.

**Suggested fix.** In the loop, after `result == nullptr` is handled:

```cpp
if (result->is_error()) {
    json error_json = result->to_json();
    return grpc::Status(grpc::StatusCode::INTERNAL, error_json.value("message", "Error occurred"));
}
```

A patch with this change is available.
<!-- /issue -->

## B24 — `POST /api/settings` never answers under a limit of loaded models with no periodic check

*For the filer: our fix is
`deploy/localai/patches/staged/0029-watchdog-settings-update-hang.patch`,
live in our server since 2026-11-25; localai-bugs.md B24.*

<!-- issue:B24 -->
POST /api/settings hangs for ever when the watchdog has max_active_backends set and no busy check, idle check or memory reclaimer

**LocalAI version:** v5.0.1. The cause below is in v5.0.1's source; the hang
was measured on a build of v5.0.1 carrying local patches that do not touch
these functions.

**Describe the bug.** With a limit of loaded models (`max_active_backends`
> 0, or `single_backend`) and none of the watchdog's periodic checks on, a
`POST /api/settings` applies the settings and never answers. Every later
write hangs behind it.

**To reproduce.**

```
LOCALAI_MAX_ACTIVE_BACKENDS=1 local-ai run          # watchdog idle and busy checks off, memory reclaimer off
curl -s localhost:8080/api/settings > settings.json
curl -s -X POST -H 'Content-Type: application/json' --data-binary @settings.json localhost:8080/api/settings
```

The POST does not return (we waited 300 s). A `GET /api/settings` from
another client shows the values were applied.

**Cause.** `RestartWatchdog` (`core/application/watchdog.go`) takes
`watchdogMutex`, calls `oldWD.Shutdown()` and then `oldWD.WaitDone()`.
`WaitDone` (`pkg/model/watchdog.go`) reads from `wd.done`, which only `Run()`
writes to when it stops. But `Run()` is started only when a periodic check is
on — `if appConfig.WatchDogBusy || appConfig.WatchDogIdle ||
appConfig.MemoryReclaimerEnabled { go wd.Run() }`, with the comment "LRU
eviction doesn't need the Run() loop". A watchdog that exists for the limit
alone never ran its loop, so nothing ever signals `done`, and the mutex is
never released.

**Expected behavior.** The write answers.

**Suggested fix.** Remember that `Run()` was entered (an `atomic.Bool` set at
its start) and return from `WaitDone` at once when it was not. With that
change the same POST answers in 0.09 s. A patch is available.
<!-- /issue -->

## B26 — `GET /backend/monitor` answers 500 for every backend without `Status`

*For the filer: no patch of ours (nothing we run reads the sample). The
symptom is quoted in LocalAI #11970 (closed for another reason), with no
cause; localai-bugs.md B26.*

<!-- issue:B26 -->
GET /backend/monitor returns 500 "no grpc backend found for <model file>.bin": the fallback process sample looks the backend up under the wrong key

**LocalAI version:** v5.0.1. The cause below is in v5.0.1's source; #11970
quotes the same answer on v4.9.0, and we see it on a build of v5.0.1 with
unrelated local patches.

**Describe the bug.** For a backend that does not implement the `Status` RPC
— the llama-cpp backend, for one — `GET /backend/monitor?model=<name>`
answers HTTP 500 instead of the sample of the backend's process:

```
{"error":{"code":500,"message":"backend <name> experienced an error retrieving status info via rpc: rpc error: code = Unimplemented desc = , then failed local node process sample: no grpc backend found for <model file>.bin","type":""}}
```

**To reproduce.** Load any llama-cpp model, then
`curl 'localhost:8080/backend/monitor?model=<name>'`.

**Cause.** `SampleLocalBackendProcess`
(`core/services/monitoring/backend_monitor.go`) sets `backend = config.Model`
— the model's FILE — appends `.bin` when it is missing, and calls
`modelLoader.GetGRPCPID(backend)`. `GetGRPCPID` (`pkg/model/process.go`)
looks the loader's store up by that string, and the store is keyed by the
model's id. The lookup cannot succeed, so the fallback always fails.

**Expected behavior.** The process sample (`gopsutil` RSS and so on) the
route was written to fall back to.

**Suggested fix.** Call `GetGRPCPID` with the model's id — the name the route
was asked for.
<!-- /issue -->

## B20 — a voice profile's lease outlives the process that took it

*For the filer: a privacy matter — a deleted recording can stay on disk. Our
fix is `deploy/localai/patches/staged/0019-voiceprofile-abandoned-leases.patch`
(with 6 new specs in LocalAI's own suite), live in our server since
2026-11-25; localai-bugs.md B20.*

<!-- issue:B20 -->
voice profiles: a lease left by a killed process is never removed, so a deleted profile's recording can stay on disk

**LocalAI version:** v5.0.1 (`core/services/voiceprofile`).

**Describe the bug.** `Store.LeaseAudios` hard-links a profile's clip into
the Store's own lease directory (`voice-profiles/.leases/<uuid>`, one per
process) so that deleting a profile does not break a synthesis in flight.
The request's handler removes the link when it ends (`defer release()`), and
`Store.Close` removes the directory. A process that is killed does neither,
and nothing else ever looks: no start and no `Delete` examines another
process's lease directory.

So a lease taken by a process that was killed stays for as long as the data
directory lives. If its profile is deleted afterwards, the profile's
directory goes and the recording itself stays on disk behind the link, in a
place no listing of profiles shows. For a voice profile that is a person's
voice outliving its deletion.

**Seen.** On an instance that had been restarted and killed a number of
times over six weeks: nine directories under `.leases`, eight empty, one
holding a 1.3 MB link (link count 2, the same inode as a clip of a profile
that still existed) made weeks earlier by a process long gone.

**To reproduce.** By the code: start a synthesis with `voice:
localai://voice-profiles/<id>`, kill LocalAI with SIGKILL while it runs,
start it again, delete the profile — the clip's bytes are still under
`voice-profiles/.leases/<old uuid>/`. The spec that comes with the patch
does it in-process: a Store that takes a lease and is abandoned as a killed
process leaves it, a second Store that deletes the profile.

**Expected behavior.** Deleting a profile removes its recording once no
living process uses it.

**Suggested fix.** Let each Store hold a lock on an owner file in its lease
directory for as long as it lives (`flock`, `LockFileEx` on Windows — as the
add-on stores already do); the kernel drops it however the process ends. A
lease directory whose owner file can be locked belongs to nobody: remove it,
with its leases, when a Store starts and whenever a profile is deleted. A
patch with this change and its specs is available.
<!-- /issue -->

## B19 — the llama-cpp backend calls `exit()` inside its signal handler

*For the filer: llama.cpp knows the same handler in its own server
(ggml-org/llama.cpp #29581, open, a one-line fix proposed there, not
merged); LocalAI's `grpc-server.cpp` carries its own copy. Our fix is
`deploy/localai/patches/staged/0014-llama-cpp-second-signal-exit.patch`,
live in our engine; localai-bugs.md B19.*

<!-- issue:B19 -->
llama-cpp backend: a second SIGTERM calls exit() inside the signal handler; the process can stay, holding its GPU memory, until LocalAI's SIGKILL 15 s later

**LocalAI version:** v5.0.1 (`backend/cpp/llama-cpp/grpc-server.cpp`,
`signal_handler`).

**Describe the bug.** The backend's handler serves the first SIGTERM/SIGINT
by starting the shutdown, and answers a second one with `fprintf` and
`exit(1)`. `exit()` is not async-signal-safe: it runs the exit handlers and
the static destructors from inside the handler, against the clean-up the
first signal started, and can block there. The log reads "Received second
interrupt, terminating immediately." and the process stays, its device
memory still held, until LocalAI kills it at the end of the 15 s grace.
ggml-org/llama.cpp #29581 describes the same handler in llama.cpp's own
server, with a stack that deadlocks in `free()`.

LocalAI makes the second signal likely: it stops a backend with SIGTERM to
its process GROUP, so anything in that group that forwards the signal to the
backend — a wrapper script, a supervisor — delivers it twice, a millisecond
apart.

**Seen.** A backend behind a small wrapper process (Intel Arc Pro B70, SYCL
build): 3 of 14 `POST /backend/shutdown` took 15.06 s instead of 0.11–0.21 s
and ended with `exitCode=-1`. The same backend started directly, one signal:
0 of 22.

**Expected behavior.** A second signal ends the process at once.

**Suggested fix.** In the second-signal branch use async-signal-safe calls
only: `write(2, …)` for the message and `std::_Exit(1)`. A patch with a
standalone test (a child whose exit handler never returns is gone at once)
is available.
<!-- /issue -->

## B25 — the backend-logs websocket can lose a line, and its spec is flaky for it

*For the filer: no patch of ours; found because it failed one run in three
on a builder; localai-bugs.md B25.*

<!-- issue:B25 -->
backend-logs websocket: a line appended between the initial batch and Subscribe is never sent (the spec "should send initial lines and stream new lines" fails now and then)

**LocalAI version:** v5.0.1 (`core/http/endpoints/localai/backend_logs.go`).

**Describe the bug.** The handler reads the lines so far
(`BackendLogs().GetLines`), writes them as the `initial` message, and only
then calls `BackendLogs().Subscribe`. A line appended between the write and
the subscription is in neither: that client never receives it.

LocalAI's own spec reads the initial message and at once appends a line, so
it loses this race now and then and times out on its 2 s read.

**To reproduce.** Build the package's test binary once and run the one spec
in a loop:

```
go test -c -o localai.test ./core/http/endpoints/localai
for i in $(seq 300); do ./localai.test -ginkgo.focus 'should send initial lines and stream new lines' >/dev/null || echo fail; done
```

On an idle machine: 1 failure in 200 runs. With the machine's CPUs busy: 20
to 24 in 300. (Counted on two builds of v5.0.1 with local patches, none of
which touches these files; the same rate on both.)

**Expected behavior.** Every line appended after the connection is
established is sent.

**Suggested fix.** Subscribe before reading the lines so far, then send the
initial batch (dropping from the stream what the batch already holds), or
take the batch and the subscription under the buffer's lock.
<!-- /issue -->

## B22 — a repeated `LoadModel` is answered "already loaded" by the model's name alone

*For the filer: low urgency upstream; it mattered to us once a second
`LoadModel` became a real call. Fixed inside our own patch of the backend
(`staged/0023`): the options of the load are kept and a repeat that differs
is `FAILED_PRECONDITION` naming the fields; localai-bugs.md B22.*

<!-- issue:B22 -->
llama-cpp backend: a LoadModel for the model a process already holds succeeds with "Model already loaded" whatever its options are

**LocalAI version:** v5.0.1 (`backend/cpp/llama-cpp/grpc-server.cpp`,
`LoadModel`).

**Describe the bug.** When the process already holds a model, `LoadModel`
compares only the name:

```cpp
if (loaded_model_identity == request->model()) {
    // Same model: a repeated request is a no-op, not a reload.
    result->set_message("Model already loaded");
    result->set_success(true);
    return Status::OK;
}
```

A second `LoadModel` with the same name and OTHER options — another context
size, other backend options, another file — gets the same success, and the
options of the first load go on computing. A caller that sends its options
again is told they are in force when they are not.

**To reproduce.** Send `LoadModel` twice to one backend process with the
same `Model` and a different `ContextSize`: both answer success; the context
is the first one's.

**Expected behavior.** "Already loaded" only for the options that are
loaded; a repeat that differs refused (`FAILED_PRECONDITION`, as a load of
another model already is), naming what differs.

**Suggested fix.** Keep the options the model was loaded with and compare
them on a repeat.
<!-- /issue -->

## B17 — a request: let a model file declare the reference-audio contract for a backend the table does not know

*For the filer: file as a FEATURE REQUEST. The present behaviour is
documented ("the flag cannot enable cloning on a backend that does not
implement LocalAI's reference-audio contract"); what is missing is a way to
say that a backend does. Our change is
`deploy/localai/patches/staged/0011-config-voice-cloning-opt-in-unknown-backend.patch`
(P13), live in our server;
localai-bugs.md B17.*

<!-- issue:B17 -->
tts.voice_cloning: true is never read for a backend installed under a name the capability table does not know

**LocalAI version:** v5.0.1 (`core/config/backend_capabilities.go`,
`VoiceCloningForModel`; `core/http/endpoints/localai/tts.go`).

**Is your feature request related to a problem?** A backend that an operator
builds and installs under a name of its own — a patched build of llama-cpp,
say — cannot be given a saved voice profile, even when it implements the
reference-audio contract. Every request with `voice:
localai://voice-profiles/<id>` is answered 400 "selected model does not
support reference-audio voice cloning" before the backend is asked, and
setting `tts.voice_cloning: true` in the model's file changes nothing.

`VoiceCloningForModel` resolves `cfg.Backend` in the capability table first
(the exact name, else with a gallery prefix and a release suffix stripped)
and returns nil when nothing is found. The model's own `tts.voice_cloning`
is read only after that, so for an unknown backend name the explicit opt-in
is never reached.

**Describe the solution you'd like.** Honour an explicit `tts.voice_cloning:
true` for a backend the table does not know — the operator who writes it
answers for the backend — and keep the table's detection for every name it
does know. Without the key, nothing changes.

**Additional context.** A reference passed as a plain file path with
`params.ref_text` already reaches such a backend untouched; only the saved
profiles are closed to it. A small patch is available.
<!-- /issue -->


# Found on v5.2.0: an integrated GPU beside a discrete card (2026-12-08)

Two issues, one per defect, written out to be filed as they are, the same
way as the sections above. Each claim about LocalAI's code was read in
v5.2.0's source (`238b1cbd`). The seven files involved are byte-identical
on master `b545034b` (2026-12-08). The figures are what the node's
`/api/resources` reported on 2026-12-08 (München). The tracker was searched
the same day (README.md lists the near hits).

On this node both fixes are needed. With B27's fix alone, the B70 still
reads as integrated, so no discrete GPU is found and nothing is left out.
File them together. Each issue's diff applies alone and is tested alone
(`deploy/localai/upstream/localai-integrated-gpu-beside-discrete/`,
READING-GUIDE.md).

## B27 — the VRAM totals add an integrated GPU's shared memory to a discrete card's

*For the filer: no effect on the node today, because its memory reclaimer
is off (the keeper's "page" rule). The fix is
`2-integrated-gpu-out-of-the-totals.diff` (a new function, three call
sites, six Ginkgo specs). The near hit is #13694 (open): there the iGPU is
NOT passed into the container. Here it is passed (the speech-to-text model
was pinned to it on 2026-11-11, STATUS), so #13694's fix does not cover this
case. The issue names #13694 so the two are not merged.*

<!-- issue:B27 -->
VRAM totals add an integrated GPU's shared memory to a discrete card's VRAM on an APU + dGPU host

**LocalAI version:** v5.2.0 (`pkg/xsysinfo`), unchanged on master `b545034b`.

**Describe the bug.** `totalVRAM`, `MinPerGPUTotalVRAM` and
`aggregateGPUInfo` take every GPU that `GetGPUMemoryUsage` lists. On a host
with an AMD APU and a discrete card, the APU is listed with
`shared_memory: true` and its GTT pool as its total (#12058), and that pool
is system RAM. So the host's RAM is added to the card's VRAM in
`TotalAvailableVRAM`, `GetGPUAggregateInfo` and `GetResourceAggregateInfo`.

llama.cpp does not load a model on such a GPU while a discrete one is
present: `src/llama.cpp` adds "integrated GPUs only if no discrete GPUs
were found". `ClassifyMemory` states the same rule ("A discrete GPU wins
over an integrated one"), but the totals do not follow it.

Seen on v5.2.0 (the Intel image), on a Ryzen host with its Raphael iGPU and
a 32 GB discrete card. The iGPU's render node is passed into the container,
so a small model can be pinned to it; the models load on the card.
`/api/resources`:
- `gpus[0]`, the iGPU: `shared_memory: true`, about 33.8 GB (the GTT pool);
- `gpus[1]`, the card: about 32.5 GB, 15.9 GB used;
- `aggregate`: 66.3 GB.

**Impact.**
- The memory reclaimer (`checkMemory`) compares
  `GetResourceAggregateInfo().UsagePercent` with its threshold. With the
  card full, that usage reads about 50 %, so at any threshold above 50 %
  the reclaimer never fires for the card.
- `LOCALAI_VRAM_TOTAL` is split over both devices by `perGPUOverride`, so
  a total meant for the card is halved.
- `MinPerGPUTotalVRAM` is the iGPU's figure whenever the GTT pool is
  smaller than the card. The per-device decisions (the parallel-slot tier,
  the batch headroom guard) then size the card by the APU.
- The context-size warning (`warnIfContextExceedsVRAM`) compares against
  the sum.

This is not #13694. There, the iGPU is not passed into the container, and
the fix proposed there (report a card only if its render node exists)
leaves this case untouched: here the iGPU is usable and passed in, and
models still load on the card.

**To reproduce.** Without a host, use the specs in the patch. Take an APU
entry (`SharedMemory: true`, 34 GB, 1 GB used) and a discrete card (24 GB,
12 GB used):
- before the fix, `totalVRAM` is 58 GB and the aggregate reads 58 GB at
  22 %;
- after the fix, both are 24 GB, at 50 %.

**Expected behavior.** When a discrete GPU is present, the shared-memory
GPUs are left out of the totals, the minimum and the override's split. A
host whose GPUs all share system memory keeps them all.

**Suggested fix.** Filter after `plausibleDevices` at the three call sites
(`totalVRAM`, `MinPerGPUTotalVRAM`, `aggregateGPUInfo`):

```go
func modelDevices(infos []GPUMemoryInfo) []GPUMemoryInfo {
	discrete := make([]GPUMemoryInfo, 0, len(infos))
	for _, info := range infos {
		if !isSharedMemoryGPU(info) {
			discrete = append(discrete, info)
		}
	}
	if len(discrete) == 0 || len(discrete) == len(infos) {
		return infos
	}
	return discrete
}
```

The patch also logs, once per device, that a device was left out. A patch
with this change and six Ginkgo specs is available. With it, `pkg/xsysinfo`
passes (173 specs), and so do `core/config` and `pkg/model`.
<!-- /issue -->

## B28 — a discrete Intel card named "Intel(R) Graphics [0x…]" is classified integrated

*For the filer: on the node this is why `/api/resources` says memory kind
"unified", device "AMD Raphael". It is also why B27's fix alone would
leave the B70 out of nothing. The fix is
`1-dedicated-memory-from-the-driver.diff` (a field, set in one place and
read in one; four specs). The near hits are #9540 and #11077 (closed): the B70
not detected, or not supported. Neither of them is about its name.*

<!-- issue:B28 -->
A discrete Intel card that the compute runtime names "Intel(R) Graphics [0x<id>]" is classified as an integrated GPU

**LocalAI version:** v5.2.0 (`pkg/xsysinfo/memorykind.go`, `clinfo.go`),
unchanged on master `b545034b`.

**Describe the bug.** `isSharedMemoryGPU` matches the device name against
`unifiedNamePatterns`, and the Intel pattern includes
`intel\(r\) graphics`. Intel's compute runtime names a device it has no
marketing name for `Intel(R) Graphics [0x<PCI device id>]`. Under the
v5.2.0 Intel image, an Arc Pro B70 (device id 0xe223) is listed as
`"Intel(R) Graphics [0xe223]"` (vendor `intel`, bdf `0000:03:00.0`, read
through clinfo), so it is classified as integrated.

The entry comes from clinfo. `parseCLInfoJSON` has already skipped every
GPU whose driver reports `CL_DEVICE_HOST_UNIFIED_MEMORY`, so the driver has
said that this device's memory is its own. The name pattern then overrides
the driver.

**Impact.**
- `ClassifyMemory` finds no discrete GPU. With this card alone,
  `HostMemoryOf` reports kind `unified` and the system memory as the total.
- With an AMD APU beside the card, it reports kind `unified` and the APU as
  the device.
- Everything that reads the memory kind (the model editor's quick setup,
  #13537) treats a 32 GB card as system memory.
- It also defeats the companion fix for the totals (an integrated GPU
  counted beside a discrete one): with both devices classified as shared,
  nothing is left out.

**To reproduce.** `parseCLInfoJSON` on one clinfo device: name
`Intel(R) Graphics [0xe223]`, `CL_DEVICE_TYPE_GPU`,
`CL_DEVICE_HOST_UNIFIED_MEMORY: false`. Then `isSharedMemoryGPU` of the
result returns true.

**Expected behavior.** A device whose driver states that its memory is its
own is discrete, whatever its name. The name patterns stay for the sources
that say nothing, such as a Windows adapter or a name-only entry.

**Suggested fix.** Add a field to `GPUMemoryInfo` and set it where the
driver has said so:

```go
// GPUMemoryInfo
DedicatedMemory bool `json:"dedicated_memory,omitempty"`

// parseCLInfoJSON: every device kept here has CL_DEVICE_HOST_UNIFIED_MEMORY false
DedicatedMemory: true,

// isSharedMemoryGPU, after the Apple / SharedMemory test and before the names
if g.DedicatedMemory {
	return false
}
```

A patch with this change and four Ginkgo specs is available. With it,
`pkg/xsysinfo` passes (171 specs). The specs include the APU beside the
card, where `ClassifyMemory` now names the card, and the same name without
the driver's word, which stays integrated.
<!-- /issue -->

# Found on v5.2.0: an Intel GPU missing after a restart (2026-12-08)

Written out the same way, from v5.2.0's source (`238b1cbd`). `clinfo.go` is
byte-identical on master `b545034b` and on master as read when this was
written. The figures are München's, from the node, 2026-12-08. The tracker
was searched the same day (README.md lists the near hits). The diff is
tested alone and on top of B28's and B27's
(`deploy/localai/upstream/localai-clinfo-failure-kept/`, READING-GUIDE.md).

## B29 — one slow first clinfo hides an Intel GPU until the next restart

*For the filer: on the node this is why the B70 was missing from
`/api/resources` after the 22:24:01Z restart, and why München's bench of
that hour was void. The fix is `clinfo-failure-not-kept.diff` (one file,
ten specs). The near hits are #9944 (merged), which added the clinfo
fallback with its 2 s timeout and its cache, and #10941 (closed), "No GPU
detected" on an A310 while clinfo listed it. #10941's log shows an empty
GPU vendor, which this defect does not explain, and its two comments could
not be read here. Name it only if its comments say clinfo.*

<!-- issue:B29 -->
A clinfo slower than 2 s at startup hides an Intel GPU until LocalAI restarts: the failed run is cached for the process lifetime

**LocalAI version:** v5.2.0 (`pkg/xsysinfo/clinfo.go`), unchanged on master
`b545034b`.

**Describe the bug.** On an Intel host where neither `xpu-smi` nor
`intel_gpu_top` answers, a GPU's memory comes from the clinfo fallback
(#9944). `getCLInfoGPUMemory` runs
`clinfo --json` once, through `clinfoOnce = sync.OnceValue(runCLInfo)`,
with `clinfoTimeout = 2 * time.Second`. If that run times out or fails,
`runCLInfo` logs at debug level and returns nil. `sync.OnceValue` keeps
that nil for the life of the process, so the GPU is missing from
`GetGPUMemoryUsage` until LocalAI restarts. Nothing says so at the default
log level.

A cold clinfo can take much longer than 2 s. It loads every OpenCL
platform's driver in a new process and creates a context on each device.
Seen on v5.2.0 (the Intel image), on a host with an Arc Pro B70 and a model
loaded on it:
- the first `clinfo --json` in the container took 10.68 s, and the next two
  took 0.148 s and 0.144 s;
- after a plain restart, `/api/resources` listed the host's integrated GPU
  and not the B70;
- `clinfo`, run by hand in the container, listed the B70.

The comment on `clinfoOnce` gives the subprocess as about 150 ms, which is
the warm figure.

**A second defect in the same lines.** `getCLInfoGPUMemory` writes the live
DRM usage into the slice that `clinfoOnce` returns, which is the cached
slice itself.
- Concurrent callers of `GetGPUMemoryUsage` write the same elements, which
  is a data race.
- `applyDRMUsage` returns an entry unchanged when its usage is 0. A card
  whose processes have all freed their memory keeps the last usage that was
  written into the cache.

**Impact.**
- Until a restart, the GPU is left out of `TotalAvailableVRAM`, the
  aggregates the memory reclaimer reads, `/api/resources` and the memory
  kind. On a host where it is the only GPU, only the Vulkan fallback can
  still list it.
- Whether it is seen depends on how busy the driver is at the first call,
  so it changes from one restart to the next.
- With the cached usage, a card that went idle still reads as used.

**To reproduce.** On an Intel host without `xpu-smi` and `intel_gpu_top`,
put a `clinfo` first on `PATH` that takes 3 s:

```sh
#!/bin/sh
sleep 3; exec /usr/bin/clinfo "$@"
```

Start LocalAI, then remove the wrapper. The GPU stays missing from
`/api/resources` until LocalAI restarts. Without a host, use the specs in
the patch: a scripted run that fails first and answers next is never asked
again.

**Expected behavior.** An answer from clinfo is kept. A failure is not: it
is logged as a warning and clinfo is asked again later. Each caller gets
its own copy of the list, so the live usage belongs to that call.

**Suggested fix.** Keep a success, retry a failure with a doubling backoff
(30 s, up to 10 min), allow a cold start (15 s), and return a copy:

```go
var clinfoTimeout = 15 * time.Second

func (p *clinfoProbe) get() []GPUMemoryInfo {
	p.mu.Lock()
	defer p.mu.Unlock()
	if !p.answered && !p.now().Before(p.nextTry) {
		gpus, err := p.run()
		if err == nil {
			p.answered, p.gpus = true, gpus
		} else {
			if p.backoff == 0 {
				p.backoff = clinfoRetryFirst
			} else {
				p.backoff = min(2*p.backoff, clinfoRetryMax)
			}
			p.nextTry = p.now().Add(p.backoff)
			xlog.Warn("clinfo did not answer: the GPUs only it lists are left out until it does",
				"error", err, "retry_in", p.backoff)
		}
	}
	return slices.Clone(p.gpus)
}
```

`runCLInfo` returns an error for a failure, naming a timeout as one. No
clinfo on `PATH` is still an answer with no GPU. A clinfo that never
answers holds each caller for up to 15 s once per retry, as the single 2 s
run held the callers before. A background probe would avoid that.

A patch with this change and ten Ginkgo specs is available. With it,
`pkg/xsysinfo` passes (177 specs, under `-race`). With the logic reverted
and the specs kept, four of them fail.
<!-- /issue -->

## B31 — another web app's `token` cookie on the same host refuses the administrator's own tab

*For the filer: on the node this is why the studio add-on could not be
installed from the UI after the v5.2.0 update (Bug, 2026-12-09). Open WebUI
is served on another port of the same address and keeps its sign-in in a
cookie named `token`. München confirmed the mechanism on the live server.
The fix is `token-cookie-not-a-credential.diff` (four files, fourteen specs),
in `localai-token-cookie-other-app/`. No issue upstream names it; search
"not_human_surface" and "token cookie" before filing.*

<!-- issue:B31 -->
Installing an add-on from the UI fails with "An administrator must make this change in this browser" when another app on the same host set a "token" cookie

**LocalAI version:** v5.2.0 (`core/http/endpoints/addons/proposals.go`,
`ownTab`).

**Describe the bug.** Every host access write (an add-on install from the
library, its grants, the deny rules), the confirmation of a proposal and
Studio's share and consent routes are accepted only from the
administrator's own browser tab (`humanSurface` and `ownTab`). One of
`ownTab`'s rules refuses any request that carries a non-empty `token`
cookie, unless `launcherTab` holds (local-owner mode, and the cookie
matched a legacy key):

```go
if cookie, err := c.Cookie("token"); err == nil && cookie.Value != "" && !launcherTab(c, s) {
	return false
}
```

Browsers do not isolate cookies by port (RFC 6265, section 8.5): a server
receives the cookies of every web application on the same host name.
Open WebUI keeps its sign-in in a cookie named `token`. With Open WebUI on
another port of the same address, every browser signed in to it sends
that cookie to LocalAI, which then refuses the administrator's tab with
`not_human_surface`. The UI says "An administrator must make this change
in this browser. An API key or a tool cannot." The cookie is no
credential of LocalAI: with authentication off and no API key, the auth
middleware does not even read it.

**To reproduce.** Authentication off, no API key. Any host access write
from a same-origin page, sent with and without the cookie:

```sh
H=<host>:8080
curl -s -X PUT "http://$H/api/addons/host-grants/deny" -H "Origin: http://$H" \
  -H "X-LocalAI-Confirm: deny" -H 'Content-Type: application/json' \
  -d '{"revision":999999,"deny":{}}'
curl -s -X PUT "http://$H/api/addons/host-grants/deny" -H "Origin: http://$H" \
  -H "X-LocalAI-Confirm: deny" -H 'Content-Type: application/json' \
  -H 'Cookie: token=x' -d '{"revision":999999,"deny":{}}'
```

The first passes the check and is refused by the owner (locked, or a stale
revision). The second answers 403 `not_human_surface`. Nothing changes in
either case.

**Expected behavior.** A `token` cookie that is no credential of this
server is ignored by the browser-session check. One that is a credential
(a legacy key outside the launcher's case, or a named API key) still
refuses.

**Suggested fix.** The auth middleware leaves a check in the request
that tells whether a value is one of the legacy keys or the key of a named
API key in the account database, usable or not; `ownTab` refuses the
cookie only when it is:

```go
if !launcherTab(c, s) && auth.TokenCookieIsCredential(c) {
	return false
}
```

Where the middleware did not run for the request, or the database cannot
answer, the cookie counts as a credential, as before. Header credentials,
the tool markers, the same-origin rule and the confirm header are
unchanged. The same rule decides with authentication on, where a session
cookie and another app's `token` cookie arrive together.

A patch with this change and fourteen Ginkgo specs is available.
`core/http/endpoints/addons` and `core/http/auth` pass with it.
<!-- /issue -->
