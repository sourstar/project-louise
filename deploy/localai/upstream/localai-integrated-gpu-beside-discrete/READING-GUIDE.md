# B27 and B28 for LocalAI upstream: an integrated GPU beside a discrete card

*Prepared 2026-12-08 for the operator, who files both issues
(docs/notes/upstream-reports/mudler-localai.md, B27 and B28) and may open
these diffs as pull requests. None of the sessions files anything.*

- **The diffs**, one per defect. Each applies alone with `git apply` to
  LocalAI v5.2.0 (`238b1cbd`) and to master `b545034b` (2026-12-08). The
  seven files they touch are byte-identical in both.
  - `1-dedicated-memory-from-the-driver.diff` is B28. clinfo marks the
    devices it keeps with `DedicatedMemory`: it has already dropped every
    device whose driver reports `CL_DEVICE_HOST_UNIFIED_MEMORY`.
    `isSharedMemoryGPU` then believes that driver word over a name pattern.
  - `2-integrated-gpu-out-of-the-totals.diff` is B27. `modelDevices` drops
    a shared-memory GPU from `totalVRAM`, `MinPerGPUTotalVRAM` (and so the
    `LOCALAI_VRAM_TOTAL` split) and `aggregateGPUInfo`. It does so only
    when a discrete GPU is present, the rule llama.cpp loads by and
    `ClassifyMemory` already states.
- **Tested here** with LocalAI's own Ginkgo suites, built with Go 1.26 and
  the tags `nosqlite,purego_utp`:
  - `pkg/xsysinfo` passes 171 specs with diff 1 alone, 173 with diff 2
    alone, and 177 with both.
  - `core/config` and `pkg/model` pass with both.
  - With the logic of both fixes reverted and the specs kept, 8 of the
    10 new specs fail. The other 2 hold what must not change: a name-only
    Intel iGPU stays integrated, and a host whose GPUs are all integrated
    keeps every one.
  - `go vet` and `gofmt` are clean.
- **Not tested on a host.** Nothing here was run on the node. The node's
  figures in the issues are what its `/api/resources` reported
  (2026-12-08).
- **No commit message and no trailers** are in the diffs. Those are the
  submitter's.

On this node both diffs are needed. With diff 2 alone, the B70 still reads
as integrated by its name, so no discrete GPU is found and nothing is left
out.
