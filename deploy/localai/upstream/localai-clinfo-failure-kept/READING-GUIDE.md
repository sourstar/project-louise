# B29 for LocalAI upstream: one slow clinfo hides an Intel GPU until the next restart

*Prepared 2026-12-08 for the operator, who files the issue
(docs/notes/upstream-reports/mudler-localai.md, B29) and may open this diff
as a pull request. None of the sessions files anything.*

- **The diff**, `clinfo-failure-not-kept.diff`, touches only
  `pkg/xsysinfo/clinfo.go` and adds `pkg/xsysinfo/clinfo_probe_test.go`.
  It applies alone with `git apply` to LocalAI v5.2.0 (`238b1cbd`).
  `clinfo.go` on master is byte-identical to v5.2.0's: at `b545034b`, and
  again when read at the time of writing (2026-12-08).
  - **A success is kept for the process.** A failure (a timeout, or clinfo
    exiting with an error) is not kept. It is asked again after 30 s, then
    after twice as long each time, up to 10 min. Each failure is logged as
    a warning; before, it was a debug line.
  - **The timeout is 15 s, not 2 s.** A cold clinfo took 10.68 s on the
    node. Later runs took 0.148 s and 0.144 s.
  - **Each caller gets its own copy of the list.** Before, the DRM usage
    was written into the cached slice itself. That is a data race between
    concurrent callers. It also left a card that went idle reading as busy,
    because `applyDRMUsage` keeps the old figures when the usage is 0.
  - **No clinfo on `PATH` is still an answer with no GPU**, asked once.
- **Tested here** with LocalAI's own Ginkgo suite, built with Go 1.26 and
  the tags `nosqlite,purego_utp`, all of it under `-race`:
  - `pkg/xsysinfo` passes 177 specs: the 167 it had and the 10 new ones.
  - With B28's and B27's diffs (`../localai-integrated-gpu-beside-discrete/`)
    applied first, in that order, it passes 187 specs.
  - With the probe's logic reverted and the specs kept, 4 of the 10 new
    specs fail: the failure retried, the backoff, the copy, and the idle
    card. Reverted means a failure kept like an answer, as
    `sync.OnceValue` did, and the shared slice put back. The other 6 hold
    what must not change: an answer is kept, no clinfo is an answer. They
    also hold `runCLInfo`'s error for a failure and for a timeout.
  - `go vet` and `gofmt` are clean.
- **Not tested on a host.** The node's figures are München's, 2026-12-08:
  - the cold and warm clinfo times;
  - the B70 missing from `/api/resources` after the 22:24:01Z restart;
  - clinfo listing the B70 when asked by hand.
- **The trade-off it keeps.** A clinfo that never answers holds each caller
  of `GetGPUMemoryUsage` for up to 15 s, once per retry, as the single
  2 s run held them before. It happens at most every 10 min once the
  backoff is at its limit. Asking clinfo in the background instead would
  free the callers, at the cost of a goroutine and an answer that arrives
  later than the first call. That is for upstream to choose.
- **No commit message and no trailers** are in the diff. Those are the
  submitter's.
