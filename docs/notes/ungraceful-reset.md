# After an ungraceful reset: the node's safety measures

*Design note, 2026-12-25. The operator's order, typed in München's session and
relayed verbatim: "upon start after an ungraceful reset of the node, take some
customizable safety measures. This has to become part of the architecture. In
our case we make a scrub of ssd3 and we restore fron last backup what's
corrupted. Anyway no backup is deleted after an ungraceful reset before the
scrub and the possible restire are completed."*

## 1. What happened

- **The resets.** The node reset itself four times with a SYNC FLOOD (Ryzen 7600, 2×32 GB non-ECC at
  6400 MT/s): on 11-26 (twice), 12-20, and 12-23 at 22:56Z.
- **The damage.** On 12-25, ssd3 showed permanent errors in one file,
  `/mnt/ssd3/winvm/storage/data.img`. It was written on 12-21 and never again. There was a deadman ereport
  at 05:12Z, while the drive's SMART is clean.
- **The clean copy.** It was in the nightly replica `tank/backup/ssd3@auto-2026-12-22_00-00`: a full read
  gave 0 errors.
- **The near miss.** The replicas are kept one week (retention CUSTOM 1 WEEK), so the only clean copy would
  have been pruned within days. München held it by hand.

**The lesson.** After a reset, the backups are the only known-good state, and the node's own retention is
the thing most likely to destroy them. That happens quietly, on schedule, before anyone has looked.

## 2. The rule (proposed for CLAUDE.md, on the operator's word in this session)

> **AFTER AN UNGRACEFUL RESET, NO BACKUP IS DELETED UNTIL THE NODE HAS CHECKED ITSELF** (operator,
> 2026-12-25). A boot that follows no clean shutdown runs the measures `reset-guard.toml` names
> (deploy/reset-guard) before anything else may prune:
> - every snapshot of the named backups is held;
> - the named pools are scrubbed;
> - each file with a permanent error is given its restore candidate (the newest snapshot whose copy
>   reads clean);
> - each file is restored as the file says.
>
> The holds are released only when the scrub has finished and every damaged file is restored or
> decided. A node that cannot run a measure keeps the holds and says why.

## 3. The shape: a host unit, not the app

The app runs in containers and cannot hold a snapshot, start a scrub or see the previous boot. Like the
development watchdog (deploy/watchdog), this is the HOST's half: `deploy/reset-guard/`, a Python 3
script with its systemd units and one TOML file.

### 3.1 Detection: a clean-stop marker

The standard is systemd's own pattern: a oneshot unit with `RemainAfterExit=yes`.
- At shutdown, its `ExecStop` writes `clean-stop` beside its state. A reset, a power loss or a kernel
  panic never runs `ExecStop`.
- At boot, its `ExecStart` reads the marker and removes it. A boot with no marker is **ungraceful**.

The first boot after installing has no marker either. `install` writes one, so installing does not set
off the measures.

The marker decides on its own. The reset reason is evidence and goes in the report: the kernel's
"Previous system reset reason [0x…]" line, the journal's last line of the boot before
(`journalctl -b -1 -n 1`), and the boot times.

**Alternatives written down.** The previous boot's journal could be read for a shutdown target
(`journalctl -b -1 -u systemd-shutdown`). The journal can lose its tail in exactly the crash we are
detecting, so it is evidence, not the test. An ACPI or EFI reset-reason register is vendor-specific; AMD's
0x08000800 is only one of them.

### 3.2 The order of the measures

1. **HOLD, first and before any wait.** Every snapshot of every dataset under each named backup root gets
   `zfs hold -r louise-reset-<boot id>`.
   - A held snapshot cannot be destroyed: a retention run that meets it fails on it and goes on with the
     rest. This is ZFS's own mechanism for exactly this ("zfs hold"), so nothing in TrueNAS's
     replication or snapshot tasks is changed.
   - The unit runs `After=` the pools are imported and `Before=` the middleware's scheduled tasks can
     have run. Retention runs only on its schedule, but it is the hold, not the timing, that protects.
2. **SCRUB, after the frees.** First `zpool wait -t free <pool>`, said with the GiB still being freed: München, 2026-12-25, saw ssd3's scrub stall ~1.5 h at 14.1 GB issued while the async frees of a 255 GB deletion and the Met's writes took every txg (70–80 s each); once `freeing` was 0 and the writes stopped it moved 20 GB/min. Then the pool's `before_scrub` commands (the node to acquire-only, as the operator sets it; empty by default), `zpool scrub <pool>`, `zpool wait -t scrub <pool>`, and its `after_scrub` commands whatever ended the scrub. The rate (GB/min of the pool's allocation) goes in the log. They run one
   after the other: a scrub reads every block, and two at once fight for the same controller.
3. **LIST.** The permanent errors come from `zpool status -v <pool>`. The scrub's counts and its time go
   in the report.
4. **CANDIDATES.** For each damaged file:
   - map it to its backup (`ssd3/x/path` → `tank/backup/ssd3/x/.zfs/snapshot/<snap>/path`);
   - read each snapshot's copy in full, newest first;
   - the first that reads without an I/O error is the candidate, with its sha256, its size and the
     snapshot's creation time.
   A file with no backup (tank itself, raidz1 with no second copy) is reported as having no candidate.
5. **RESTORE, as the file says** (§4). The damaged copy is renamed aside (`<name>.damaged-<date>`),
   never deleted: removing it is a deletion and needs the operator's yes, with its size. The candidate
   is copied to a temporary name beside the file, checked against its sha256, and renamed over the
   file.
6. **RELEASE.** The holds of this boot are released only when:
   - every scrub has finished;
   - every damaged file is restored, or the operator decided it (restore or leave);
   - no measure failed.
   Until then they stay, and the report says what is open.

A second reset during the measures leaves the first boot's holds in place. The new boot holds again
under its own id, and both are released together.

### 3.3 Telling

- **Where it is written.** Each step writes a line, with its UTC time, to `log`, and the state to
  `state.json`. A status command prints the state: ungraceful or not, holds, scrubs, damaged files,
  candidates, what waits on the operator.
- **Who is told.** The `notify` list names commands run with the one-line summary as their argument,
  for example the TrueNAS alert API (`midclt call alert.oneshot_create …`) or a script of the
  operator's.
- **The app's part.** The app needs no change to be safe: SQLite in WAL survives a crash. Its System
  page could show the guard's state file read-only, as a later step; it is not part of this.

## 4. What is customizable: `reset-guard.toml`

```toml
# deploy/reset-guard/reset-guard.toml — the measures after an ungraceful reset
log   = "/root/measure/reset-guard.log"
state = "/root/reset-guard/state.json"
notify = []                          # commands, each given the one-line summary

[[pool]]
name   = "ssd3"
scrub  = true
backup = "tank/backup/ssd3"          # its replica root: held, and the restore source
restore = "unchanged"                # "unchanged" | "ask" | "off" (below)

[[pool]]
name   = "ssd4"
scrub  = false
backup = "tank/backup/ssd4"          # held all the same: no backup deleted before the checks end
restore = "ask"
```

`restore`, per pool:

| Value | What it does | Pros | Cons |
|---|---|---|---|
| `"unchanged"` (recommended) | Restores automatically only where the damaged file's mtime is older than the candidate's snapshot, and no process has it open (`fuser`). Otherwise it asks. | The operator's "we restore what's corrupted" with no wait; nothing written after the snapshot can be lost; a running VM's disk is never swapped under it. | A file written since the snapshot waits for the operator's yes. |
| `"ask"` | Every restore waits for `reset-guard resolve <file> restore\|leave`. | Nothing changes without a person. | Hours of the holds and of the damage while nobody answers. |
| `"off"` | Lists the candidates and restores nothing. | — | The holds stay until each file is decided all the same. |

A pool listed with `scrub = false` still has its backup held: the operator's "no backup is deleted"
holds for every replica, not only for the pools scrubbed.

## 5. Commands

| Command | What it does |
|---|---|
| `reset-guard boot` | `ExecStart`: reads the marker and, after an ungraceful reset, runs §3.2. |
| `reset-guard stop` | `ExecStop`: writes the clean-stop marker. |
| `reset-guard status` | Prints the state. |
| `reset-guard resolve <file> restore\|leave` | The operator's decision on one file. It ends the measures when it was the last thing open. |
| `reset-guard release --force` | Releases the holds with a measure still open. It needs `--reason`, which is written to the log. |
| `install` (README) | Copies the script and units, writes the first marker, enables the unit. |

## 6. Tested

`tests/deploy/test_reset_guard.py` runs the script against fake `zfs`, `zpool`, `fuser` and
`journalctl` commands. It checks:
- the marker's two cases;
- holds placed before the scrub starts;
- one boot's holds kept through a second reset;
- the candidate is the newest clean copy, skipping a copy that fails to read;
- `unchanged` restores only an old, unopened file, and moves the damaged copy aside, never deleting it;
- release only when nothing is open;
- a failed measure keeps the holds.

## 7. Not done here

- Tank's own damage cannot be repaired from a second copy, because there is none. A second copy of
  tank is a hardware decision.
- The memory instability behind the SYNC FLOODs is the operator's: "If it happens again we will discuss
  how to stabilize the memory without lowering the speed", STATUS.md, 2026-12. Four resets now say it
  has happened again.
