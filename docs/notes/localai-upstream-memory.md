# A proposal to LocalAI: real use, and room made before a load (draft, 2026-11-29)

The operator, 2026-11-29: "I mean to propose it as an improvement" — Louise's card keeper
(app/engines/model_evict.py) offered upstream, for LocalAI's own watchdog. Below the line is the issue text,
ready to paste into github.com/mudler/LocalAI. It was written against LocalAI dd5780aa (2026-11-20);
re-read `pkg/model/watchdog.go` on master before posting.

---

**Title:** Watchdog: count only real work as use, and make room by size before a load

**What we run.** A self-hosted RAG node on one 32 GB card (Intel Arc Pro B70, SYCL llama.cpp) with
about fifteen models: embedders, rerankers, a translator, TTS, and one large chat model. They are
more than the card holds, so LocalAI's watchdog decides who stays. Since 2026-11-16 we have run the
two rules below from OUTSIDE LocalAI, as a client-side keeper. We would rather they lived in the
watchdog, where every client's loads benefit.

**1. `lastUsed` moves on requests that are not work.** `Mark` / `UpdateLastUsed` run for every
request, including a client's warm-ups (a one-token request to make sure a model is loaded) and
health checks (an embedder's 16-text reproducibility check at each start).
- *Measured:* over 12 hours of our LocalAI log, the memory reclaimer evicted the translator 9 times
  out of 10, each a few minutes after its last real use. Models nobody had asked for in hours
  stayed loaded, because our own warm-ups kept them "recent". Each eviction was followed by a
  reload: a thrash.
- *Proposal:* a request header (say `X-LocalAI-Usage: probe`) under which the request is served as
  usual but does not move `lastUsed`. Nothing changes for a request without it. This is a small
  change in the request-tracking path (`TrackRequest` / `Mark`).

**2. Room is made after the card is full, not before a load.** `checkMemory` is periodic, and
`EnforceLRULimit` counts models, not bytes. A load that does not fit is attempted first.
- On a driver that pages device memory to host RAM (Intel xe), the card then overcommits
  silently. A model's later working-memory allocation can fail outright: an embedder's
  flash-attention pool grow got `UR_RESULT_ERROR_OUT_OF_DEVICE_MEMORY` five times in nine minutes
  for us today.
- *Proposal:* before `Load`, where the model's size is known (`RegisterModelSize` from an earlier
  load, or its file size until then), evict LRU models — not pinned, not busy, oldest `lastUsed`
  first — until it fits under the reclaimer's threshold.
- Where even all of them would not make the room, evict nothing: their reloads would be paid for
  nothing. Then either load as today or refuse with 503 + Retry-After (a setting).
- This builds on what is already there: size-aware eviction, `modelSizes`, the eviction retries.

**What already works well.** `concurrency_groups` solved our "two large chat models at once" case
in one line per model file, and pinning covers models a pass must not lose.

**Not proposed here, and backend-specific:** parking a model's weights in host memory instead of
stopping it (we carry patches for llama.cpp's SYCL backend), and answering a refused device
allocation with 503 instead of a backend exit (also patched on our side). Glad to share either if
there is interest.

We can send PRs for 1 and 2: 1 first, as the smallest.

---

*Pros of upstreaming:* every client's load benefits (LocalAI's own page included), and our keeper
could shrink to what only Louise knows (gates, modes, collection pins). *Cons:* the maintainers'
review is not ours to schedule; until it lands we keep the keeper as it is; a header name and a
setting are theirs to choose. See also app/engines/model_evict.py's module docstring (THE STANDARD
ALTERNATIVE), which names change 1 as the upstream route.
