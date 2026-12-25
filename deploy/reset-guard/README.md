# deploy/reset-guard — the measures after an ungraceful reset

The operator, 2026-12-25: *"upon start after an ungraceful reset of the node, take some customizable
safety measures ... no backup is deleted after an ungraceful reset before the scrub and the possible
restore are completed."* The design, its order and its choices are in
docs/notes/ungraceful-reset.md. This is the host's half: a container cannot hold a snapshot, start a
scrub or see the boot before.

## Install (on the node, as root)

```bash
S=/mnt/ssd4/apps/louise-rag/src/deploy/reset-guard      # the deployed tree
install -d /root/reset-guard /root/measure
install -m 755 $S/reset_guard.py /root/reset-guard/     # a private copy: a deploy replaces src/
[ -f /root/reset-guard/reset-guard.toml ] || install -m 644 $S/reset-guard.toml /root/reset-guard/
install -m 644 $S/louise-reset-guard.service $S/louise-reset-guard-measures.service /etc/systemd/system/
python3 /root/reset-guard/reset_guard.py install-marker # this first boot is not a reset
systemctl daemon-reload
systemctl enable --now louise-reset-guard.service
```

A TrueNAS **update** resets `/etc/systemd/system` (a reboot does not): after one, run the last four
lines again, but not `install-marker` if the update was not a clean reboot.

## What it does

- **At shutdown**, `ExecStop` writes `/root/reset-guard/clean-stop`, but only while the system is
  stopping. A unit stopped by hand writes no marker.
- **At boot**, `ExecStart` reads the marker and removes it. With no marker, the boot is ungraceful:
  1. every snapshot under each `[[pool]]`'s `backup` is held, as `louise-reset-<boot id>` (`zfs hold`:
     retention cannot destroy them);
  2. `louise-reset-guard-measures.service` starts. It waits for each pool's pending frees
     (`zpool wait -t free`), runs its `before_scrub` commands, scrubs the pools with `scrub = true` one
     after the other, runs `after_scrub`, logs the rate, then lists each pool's permanent errors.
  3. For every damaged file it finds the newest snapshot whose copy reads clean, and restores it as
     `restore` says:
     - `unchanged`: automatic where the file was not written since that snapshot and is not open;
     - `ask`: always waits;
     - `off`: lists only.
  4. The damaged copy is renamed `<name>.damaged-<date>` and never deleted: deleting it is the
     operator's, with its size.
  5. The holds are released only when every scrub is done and every file is restored or decided.

## The operator's commands

```bash
G="python3 /root/reset-guard/reset_guard.py"
$G status                                   # holds, scrubs, damaged files, what waits
$G resolve /mnt/ssd3/winvm/storage/data.img restore     # or: leave
$G release --force --reason "restored by hand"          # only with a measure still open
```

The log is `/root/measure/reset-guard.log`; each run is also in `journalctl -u louise-reset-guard*`.
