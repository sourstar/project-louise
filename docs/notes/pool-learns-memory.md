# The parse pool learns what a part needs (2026-12-23, operator: B)

*The operator's choice of 2026-12-23 ("A and B"). B is the memory estimate
learned from measurement: each worker reports what each batch actually used,
and the pool keeps the largest seen, rounded up.*

## 1. Why

A part of a plugin that declares nothing of its size reserves
`UNDECLARED_PART_PEAK_BYTES`, 1.1 GiB. That figure is the largest child
measured at the OOM kill of 2026-12-03 (parallel.py). It is the safe side,
and it is slow wherever a part really needs a few MiB.

On 2026-12-23, at 09:46Z, wikipedia's metadata parts reserved 1.1 GiB each,
so about two of them fitted the 2.9 GiB of room, and all seven children sat
idle. Measured by hand, the same parts raised a child's VmHWM by at most
651,264 bytes a page (97e0fb2c, `PARSE_PEAK_PER_ROW`). Every other
collection and kind still reserves the guess until someone measures it by
hand.

## 2. The measurement: in the child, per row

`_compute` already parses a part row by row. In a parse child, and only in
one (a lane's process is one too), each row is measured like this:

- **Before the row:** the child writes `5` to `/proc/self/clear_refs`. That
  resets VmHWM to the current RSS (proc(5), Linux ≥ 4.0). The child then
  reads VmRSS.
- **After the row:** the child reads VmHWM.
- **The row's rise** is VmHWM after the row minus VmRSS before it. It covers
  the parse's transient peak and the result the child keeps.

The part's report is its rows' largest rise and the number of rows measured.
It travels back with the results (`Measured`, a list that carries the
report), so no caller changes.

**Why this bounds a part.** A part's real need is the largest, over its
rows, of what the earlier rows kept plus this row's peak. Each row's keep and
each row's peak is at most its rise. So the real need is at most the number
of rows times the largest rise. That is the estimate `row_part_peak` already
makes from a declared per-row figure (97e0fb2c): the rows times the figure,
plus the process's read cache.

**Cost, measured here** (20,000 rows that compute nothing): 6.4 µs a row
against 0.6 µs. Each row takes one `pread` of `/proc/self/status` and one
write to `clear_refs`, both kept open, and a row's closing read opens the
next row. A first version that reopened the files and read status three
times cost 72 µs a row. A wikipedia page parses in milliseconds.

**Never in the main process.** Resetting the main process's VmHWM would
erase the peak that the OOM diagnostics read (`memory_trace`, `check_rss`).
A row parsed in-process is not measured. Where `clear_refs` cannot be
written, nothing is reported and nothing is learned.

## 3. What is learned, and when it is used

- **What is kept.** The main process keeps, per (manifest path, kind), the
  largest rise per row ever reported and how many parts reported one. The key
  is the manifest path, a physical identity (CLAUDE.md: never a name). The
  figure only rises; nothing lowers it within a process.
- **When it is trusted.** After `LEARN_AFTER_PARTS` parts have reported (8).
  Before that, a part reserves what it reserves today. The figure is rounded
  up to the next MiB: wikipedia's 651,264 B reads 1 MiB, the figure
  97e0fb2c declared by hand.
- **Where it is used.** In the part estimate of `compute`:
  `row_part_peak(max(declared per row, learned per row), part)`. It replaces
  `UNDECLARED_PART_PEAK_BYTES` once learned. It raises a declared per-row
  figure that turns out to be too low, and never lowers one.
- **Where it is not used.**
  - A plugin that declares `PARSE_PEAK_PER_BYTE`, such as EUR-Lex, keeps its
    figure per byte. Its rows run from KB to 180 MB, so the largest rise per
    row times the rows would hold the whole pool for one part. The lane
    (`peak`) is untouched for the same reason.
  - The records build (`compute_records`) parses a part as a whole, not row
    by row, so it reports nothing.
- **What it is not.** The admission itself is unchanged. A part is admitted
  only within the budget and within the cgroup's measured working set under
  ADMIT_FRACTION, as before. That measured side is the guard against a
  figure learned from early parts that a larger row later exceeds. The OOM
  hold rule still stops a worker at its first kill.
- **The log.** One line when the figure first takes effect, and one each time
  it at least doubles. Each names the collection, the kind and the parts it
  was learned from.

## 3a. Amended 2026-12-24: a part's own rise, not rows × the largest row

**What went wrong.** On the node, 2026-12-24 04:25Z, wikipedia's fts learned "1383 MiB a row, learned from
8 parts (the largest rise 1,450,119,168 bytes a row)". From then on every fts part of 22 rows reserved
22 × 1383 MiB, about 30 GB. That never fits, so wikipedia's fts was deferred every 8 minutes and made no
progress for over an hour (München, the second production reading). One row's rise was multiplied by
rows that do not rise like it. §2's bound (rows × the largest rise) is true, but it is the whole pool
whenever the rows are uneven: the very reason §3 already gave for leaving EUR-Lex out.

**What is measured now.** The child reports two things per part:
- the largest rise of a row (P), as before;
- the PART's own rise: the largest VmHWM over its rows, less the RSS at the part's start. That is what the
  part really needed in that child.

**What is learned.** Per (manifest path, kind):
- P_max, the largest row rise ever reported;
- A_max, the largest part rise per row (the part's rise ÷ its rows);
- the number of parts.

Both only rise. A report without a part's rise (an older child) counts as rows × its largest row, which
is the old bound, so nothing reserves less than it would have.

**What is reserved for a part of n rows:** max(n × A_max, P_max), both rounded up to a MiB, plus the read
cache. A declared per-row figure still reserves n × itself if that is larger.
- One heavy row in a part is covered by P_max.
- Rows that accumulate are covered by n × A_max.
- The 1.45 GB row of 04:25Z would now reserve about 1.4 GB for a part of 22 rows, not 30 GB.

**What still guards it.** The admission is unchanged: within the budget, and within the cgroup's measured
working set under ADMIT_FRACTION. A part whose rows are heavier than every part seen before is held by
that measured side, as §3 says. The OOM hold rule is unchanged.

**The standard.** This is the Vertical Pod Autoscaler's recommendation taken per container, a part's own
observed peak, rather than a per-row worst case multiplied out. A_max is that peak normalised by the
part's rows, because parts here vary in rows and pods do not.

## 3b. Amended again 2026-12-24: what a FURTHER row adds, not the part's rise per row

**What went wrong (my error in §3a).** At 14:55 CET, on f951865, wikipedia's fts stood in ONE step for
30 min: "no room in the parse pool's memory for a part estimated at 49.9 GB", deferred every 120 s.
§3a's A_max divided a part's rise by ALL its rows. A part of ten rows with one 1.38 GB row taught
139 MiB a row, and a part of 360 rows reserved 360 × 139 MiB. The same defect as 04:25Z, moved one step:
the heavy row was still charged to every row, only at a tenth of the rate.

**The model.** A part's rise is its largest row plus what its other rows keep: R = P + (n − 1) × a.
- Learned per (manifest path, kind): P_max, and A = max over parts of (R − P) / (n − 1), the largest a
  further row was seen to add. Both only rise.
- A part of one row says nothing of a further row. Until a part of two rows or more has reported, a
  further row is reserved as P_max (the old bound, the safe side).
- A report without the part's rise is the old bound too: a = P.

**Reserved for a part of n rows:** P_max + (n − 1) × A, rounded up to a MiB once, plus the read cache.
A declared per-row figure still reserves n × itself if that is larger.
- Every part reported fits its own estimate: its P ≤ P_max and its a ≤ A (a property test).
- The 14:55 part: 1.38 GB + 359 × (what its rows keep), about 2 GB, not 49.9 GB.

**The standard.** Still the VPA's observed peak per container, now split the way a part is made: one
peak, and a per-item increment (a linear model's intercept and slope, each taken at its maximum, not
fitted, so it stays an upper bound of what was seen).

## 4. Not persisted, on purpose

A restart learns again. Until 8 parts have reported, parts reserve today's
figures, which is the safe side and costs the first minutes of a pass.

The standard alternative is to keep the figure in `state/node.sqlite`, keyed
on (manifest path, kind, the plugin's parser version), the way Kubernetes'
Vertical Pod Autoscaler keeps a container's memory recommendation as a
decaying histogram of observed peaks. That pays when a restart's first
minutes matter. It costs a new key whose staleness must be judged against a
parser change. Revisit it if the log shows passes waiting on the undeclared
figure after every deploy.

## 5. Tests (tests/test_parallel_learned_peak.py)

- A child's rise per row reads what a row allocated, and the row's result is
  unchanged.
- The main process never writes `clear_refs`.
- No figure is used before 8 parts, and after 8 the figure is rounded up to
  a MiB.
- The figure only rises.
- The key is the manifest path.
- A per-byte plugin is untouched.
- The undeclared kind reserves the learned figure.
- Eight parts fit where two fitted under the undeclared figure.
