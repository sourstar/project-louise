# The B70 that would not idle (2026-12-01)

**What München saw** (the operator: "check the GPU clock when it's idle, I suspect that it stays high making it
consume 93W"). Since the 20:07Z boot, about 10 h, the card's total gt0 `idle_residency_ms` was 109,461: about 110 s
in RC6. At 06:28:15–06:28:45Z, with zero models loaded:

| reading | value |
|---|---|
| act / cur freq | 2800 / 2800 MHz |
| idle_status | gt-c0 |
| RC6 | 0 % |
| power | 92 W |

min_freq was 400 and the governor at rest (400 MHz).

**Why, from the driver's source** (xe, v6.15 to today's master, `drivers/gpu/drm/xe/`):
- `xe_pmu.c` `event_gt_forcewake`: creating an engine event (`engine-active-ticks`, `engine-total-ticks`) or a GT
  frequency event takes `xe_force_wake_get(gt, XE_FW_GT)`. It holds it until the event is destroyed.
  `gt-c6-residency` takes none.
- A GT held in forcewake never enters C6.
- The GPU probe's busy sampler (`app/engines/gpu_pmu.py` `XePmu`, since 2026-11-01) opened every engine's two events at
  start and kept them open for ever.

Smaller wakers, each brief:
- an fdinfo read of an xe client takes runtime PM and engine forcewake (`xe_drm_client.c` `show_run_ticks`);
- a `cur_freq` read takes GT forcewake (`xe_guc_pc.c` `xe_guc_pc_get_cur_freq`); `act_freq` takes none.

**The fix** (`app/engines/gpu_pmu.py`). The engine counters are open only while the card works:
- When every engine has read idle (≤ `IDLE_SHARE`) for `IDLE_CLOSE_S` (30 s), they are closed, and the
  forcewake goes with them.
- Each GT's `gt-c6-residency` event is then watched. A second the GT spent in C6 is a second no engine ran: its
  share is 0, and the sample says `"state": "c6"`.
- A GT out of C6 for more than `WAKE_SHARE` (20 %) of an interval reopens the counters. That second has no figure;
  the next has the engines' own.
- Without a `gt-c6-residency` event, the counters stay open as before.

The standard alternative, written down: xe reading GuC's engine activity without holding forcewake, taking it at
each read instead. That is a kernel change; perf's read path cannot sleep.

**To confirm on the node** (München's `munchen-gpu-idle-test`, after the pilot). The node is paused, every model
unloaded, and München's 10 s logger stopped. Then three 60 s windows logging idle_residency_ms, energy and act_freq:
- A: as is;
- B: gpu-probe stopped;
- C: gpu-probe and the 1 s xe-fdinfo sampler stopped.

**Confirmed on the node** (München, 2026-12-01 06:52–06:55Z, card empty, node paused). The probe (pid 687670) held 14
perf_event fds: two for each of seven engine instances. Each window is 60 s:

| window | RC6 | power | act_freq |
|---|---|---|---|
| A, as is | 0 % | 92 W | 2800 MHz throughout |
| B, gpu-probe stopped | 100 % | 7 W | 517, then 0 |
| C, gpu-probe and the 1 s xe-fdinfo sampler stopped | 99 % | 9 W | |

The fdinfo sampler is not a factor. 85 W are saved at idle once the fix is live.

**Live, and it flapped (München, 2026-12-01 09:15–09:17Z; deploy 28fcdcb).** Card empty, node paused: RC6 1 %,
59 W, 1500 MHz. The probe's own ring for that window showed the engines all 0.0 from 09:14:40Z, then:
- one `"c6"` second every ~34 s (09:15:43, 09:16:17, 09:16:50, 09:17:24; the first close held 09:15:07–09);
- each followed by two seconds with no figure (the reopen and its baseline);
- then ~30 s of open counters.

The second after a close was judged as a wake. Once the forcewake is put the GT takes time to reach C6, so that
second read "out of C6", and the counters reopened.

**The fix's second cut.**
- The second after the close is a baseline only.
- A GT can wake the counters only once it has been seen asleep since the close. A GT never seen in C6 (tile0/gt1,
  the media GT, if it never shows C6) is no wake signal, and its engines have no figure while the counters are
  closed.
- Where no GT has slept `NEVER_SLEPT_S` (5 s) after the close, the counters reopen. The close bought nothing, and the
  card is never left unmeasured while it is awake.

To check on the node: whether gt1 counts C6 at all (`perf stat` of `gt-c6-residency` with `gt=0` and `gt=1`, the probe
stopped, card empty).

**Live, and it holds (München, 2026-12-01; #1111, 1ba2f96 since 14:32Z).** An idle card with 9 models loaded read
RC6 97 %, 8 W and 0 MHz over 20 s. The operator accepted that as the idle test.
