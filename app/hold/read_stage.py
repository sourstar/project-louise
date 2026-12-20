"""A STEP-SISTER'S READ STAGE: her source's figures read by the worker, a
figure at a time, between a person's questions (docs/notes/step-read-stage.md;
operator, 2026-11-29, "A"; built 2026-12-06, "Implement The met described step
sister"). A producer of the model pass (app/hold/model_pass.py).

What it keeps from the read run as built (app/hold/read_run.py,
app/hold/describer.py): the read gate, the two checks around every reading
(option B and the load in force), the carry key, the faults file and the
completeness gate. What it adds:

- THE CURSOR (§4): `read-progress.json` `cursor`, the last figure done in the
  walk's order (`read_run.walk_figures`); a turn resumes there and costs the
  figures it reads, never the corpus. A new source snapshot starts a new pass.
- ONE READ OF THE READING FILE A FIGURE (§8.4): `describer.carry` is the
  held-or-carried test and the carry in one.
- NO REWALK FOR WHAT WAITS (R2): a figure her source does not hold yet goes on
  a BOUNDED waiting list with its container's stamp (size, mtime); past the
  end of the walk only those whose container moved are tried again, and the
  stage idles, saying how many wait, until one does. Past WAITING_KEEP the
  oldest are dropped, counted, and read by the next snapshot's pass: the pass
  is then not whole, and says so.
- WHOLE (§4): the walk's end with nothing waiting or dropped walks the
  snapshot once more for the readings it keeps, prunes the rest and writes
  `complete: true`; the completeness gate (`read_run.ready_to_snapshot`) and
  the cascade (cascade_keeper `_one_step`) open on it.
- THE MODE RULE (§3, R6): it reads only where the node's mode of use keeps the
  describer's weights resident — the mode's chat model loads the same weights
  file — and otherwise stands aside, saying which mode would read, or that
  none would.
- THE WAKE RULE (operator, 2026-12-15, "A": "Pause both step-sisters now and
  build the 30-minute wake"): every chat model is in one LocalAI concurrency
  group (app/engines/chat_group.py), so waking the describer unloads the chat model a
  person asks next — 70–240 s of a cold load at their next question (the node,
  2026-12-15, 16:48–16:53 CET). A describer NOT loaded is woken only after
  WAKE_QUIET_S with no question or search anywhere on the node
  (`dispatch.question_quiet_s`); one already loaded is read as before.
- A STREAMED READING, CANCELLED FOR A QUESTION (R1): the gate measured that
  mode (`gate_passed(..., stream=True)`).
- ONE READER AT A TIME: `read_run.read_lock`, also taken by the hand command;
  and ONE READER PER FIGURES FOLDER (`read_run.figures_lock`): a step-sister
  of the same source waits her turn, and carries what was read meanwhile.
- A READING MADE ONCE ON THE NODE (W7, docs/notes/sisters-share-the-work.md):
  a figure another step-sister read under a method of the same author and
  read key is carried from her (`describer.carry_across`), the model not asked.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import describer as dsc
from . import model_pass, read_run
from .codex import CodexError

#: the waiting list's bound (R2)
WAITING_KEEP = 5000
#: the containers' indexes kept (a part's figures are read in a row)
INDEX_KEEP = 4
#: THE WAKE RULE (module docstring): how long the node has had no question
#: before a describer not loaded is woken (operator, 2026-12-15, "A")
WAKE_QUIET_S = 1800.0
#: how long her step-sisters' listing is kept (it reads every collection's
#: file and each step-sister's Codex: once a minute, never once a turn)
SISTERS_TTL_S = 60.0

STAGE = "stage"


@dataclass
class Unit:
    fig: dsc.Figure
    container: Path
    #: the walk's cursor for this figure; None for a waiting figure tried again
    position: dict[str, Any] | None


@dataclass
class Prep:
    kind: str                    # carried | faulted | waiting | fault | read
    data: bytes = b""
    #: the step-sister a carried reading came from ("" for her own)
    sister: str = ""
    prepared: dsc.Prepared | None = None
    fault: str = ""
    stamp: list[int] | None = None


def _stamp(path: Path) -> list[int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class ReadProducer:
    """One step-sister's read, as a producer of the model pass."""

    def __init__(self, root: Path, name: str, *, corpus_root: Path, server: str, model: str,
                 vega_url: str, mode_chat: Callable[[], tuple[str, dict[str, str]]],
                 stands_down: Callable[[], str | None] = lambda: None,
                 log: Callable[[str, str], None] = lambda level, msg: None,
                 get=None, post=None, stream=None,
                 question: Callable[[], bool] = lambda: False,
                 stop: Callable[[], bool] = lambda: False,
                 reload: Callable[[], None] | None = None,
                 landed: Callable[[], None] = lambda: None,
                 quiet: Callable[[], float] = lambda: math.inf,
                 sisters: Callable[[dict[str, Any]], list[dsc.Sister]] | None = None) -> None:
        self.root = Path(root)
        self.name = name
        self.corpus_root = Path(corpus_root)
        self.server = server.rstrip("/")
        self.model = model
        self.vega_url = vega_url
        self.mode_chat = mode_chat
        self.stands_down = stands_down
        self.log = log
        self.get = get
        self.post = post
        self.stream = stream
        #: a person's question, the worker's stop: what gives up her own gate
        self.question = question
        self.stop = stop
        #: the gate's fresh load (None: `model_load.unload`, read_run.gate's own)
        self.reload = reload
        #: told after each reading is written: the worker owes her a scan, so
        #: her manifest and card follow her readings, not the 6 h interval
        self.landed = landed
        #: seconds since a person's last question ended, node-wide
        #: (`dispatch.question_quiet_s`): THE WAKE RULE
        self.quiet = quiet
        #: the step-sisters whose readings are carried here, for her method
        #: (`read_run.step_sisters`), asked at each turn's start
        self.sisters = sisters or (lambda m: read_run.step_sisters(self.root, self.name, m))
        self._sisters: list[dsc.Sister] = []
        self._sisters_at = -math.inf
        self._folder_cm = None
        self._state: dict[str, Any] | None = None
        self._walk = None
        self._back: list[Unit] = []
        self._retry: list[dict[str, Any]] = []
        #: figures handed out by `next` and not done yet (in flight, prepared
        #: ahead, or given back): a retried one is never handed out twice, and
        #: the pass is never whole while one is out (it may yet defer)
        self._out: set[tuple[str, str]] = set()
        self._idle: str | None = None
        self._faulted: dict[str, Any] = {}
        self._index: OrderedDict[str, tuple[list[int] | None, dict]] = OrderedDict()
        self._runs: dict[str, Any] = {}
        self._lock_cm = None
        self._source = ""
        self._method: dict[str, Any] = {}
        self._describer: dsc.Describer | None = None
        self._gate: dict[str, Any] | None = None
        self._turn: dict[str, int] = {}
        self._ask_s = 0.0
        #: her held slices (`read_run.held_slices`), None for all
        self._slices: tuple[str, ...] | None = None

    # ---------------------------------------------------------------- state

    def _progress(self) -> dict[str, Any]:
        if self._state is None:
            self._state = read_run.progress(self.root, self.name) or {}
        return self._state

    def _new_pass(self, snapshot: str) -> None:
        self._state = {"source": self._source, "snapshot": snapshot, "complete": False, "by": STAGE,
                       "slices": "all" if self._slices is None else sorted(self._slices),
                       "cursor": None, "wrapped": False, "waiting": 0, "waiting_list": [],
                       "waiting_dropped": 0, "deferred": 0, "written": 0, "carried": 0,
                       "errors": 0, "removed": 0, "why": None, "at": _now()}
        self._walk = None
        self._back = []
        self._retry = []
        self._out = set()
        self._save()
        self.log("info", f"read pass begins over {self._source} {snapshot}")

    def _save(self) -> None:
        s = self._progress()
        s["waiting"] = len(s.get("waiting_list") or []) + int(s.get("waiting_dropped") or 0)
        s["at"] = _now()
        dsc._write(read_run.progress_path(self.root, self.name),
                   json.dumps(s, sort_keys=True, indent=1).encode("utf-8"))

    def _say(self, why: str | None) -> None:
        s = self._progress()
        if s.get("why") != why:
            s["why"] = why
            if s.get("snapshot"):
                self._save()

    # --------------------------------------------------------------- blocked

    @property
    def slots(self) -> int:
        """Figures asked at once (`model_pass.run_turn`): the slots the PASSING
        gate of this run measured — never more than were measured
        (docs/notes/describer-slots.md); one before a gate is held."""
        g = getattr(self, "_gate", None) or {}
        try:
            return max(1, int(g.get("slots") or 1)) if g.get("passed") else 1
        except (TypeError, ValueError):
            return 1

    def blocked(self) -> str | None:
        why = self._blocked()
        if why:
            self._say(why)
        return why

    def _blocked(self) -> str | None:
        down = self.stands_down()
        if down:
            return down
        from . import collection as col
        from . import seed
        try:
            codex = col.read(self.root, self.name)
            self._method = read_run._method(codex)
            self._source = col.step_source(self.root, codex)
        except (CodexError, OSError, KeyError, TypeError) as e:
            return f"her Codex names no readable method or source: {e}"
        ids = seed.snapshot_ids(self.root, self._source)
        if not ids:
            return f"her source {self._source} holds no snapshot yet"
        newest = ids[-1]
        try:
            self._slices = read_run.held_slices(self.name)
        except read_run.SlicesUnreadable as e:
            return f"waits: {e}"
        want = "all" if self._slices is None else sorted(self._slices)
        s = self._progress()
        if (s.get("snapshot") != newest or s.get("source") != self._source
                or (s.get("by") != STAGE and not s.get("complete"))
                or s.get("slices", "all") != want):
            # a new source snapshot, a hand pass left unfinished, or her held
            # slices changed (the grow dialog): a pass of her own from the
            # start (what is held is carried, not read again)
            self._new_pass(newest)
            s = self._progress()
        if s.get("complete"):
            return f"read {self._source} {newest} whole: waits for her source's next snapshot"
        aside = self._mode_rule()
        if aside:
            return aside
        try:
            config = dsc.served_digest(self.server, self.model, get=self.get)()
        except Exception as e:                           # noqa: BLE001 — the server away: a wait
            return f"waits: the describer's model file could not be read ({e})"
        if config != self._method.get("config"):
            return (f"waits: the describer's model file is {config[:19]}…, not her Codex's "
                    f"{str(self._method.get('config'))[:19]}…")
        why = self._gate_itself(config)
        if why:
            return why
        g = read_run.gate_record(self.root, self.name)
        try:
            self._lock_cm = read_run.read_lock(self.root, self.name)
            self._lock_cm.__enter__()
        except read_run.ReadBusy as e:
            self._lock_cm = None
            return str(e)
        try:
            self._folder_cm = read_run.figures_lock(self.root, self._source, self.name)
            self._folder_cm.__enter__()
        except read_run.ReadBusy as e:
            self._folder_cm = None
            self._release()
            return str(e)
        if time.monotonic() - self._sisters_at >= SISTERS_TTL_S:
            try:
                self._sisters = list(self.sisters(self._method))
            except Exception as e:                       # noqa: BLE001 — none known: she reads her own
                self.log("warn", f"her step-sisters could not be listed ({type(e).__name__}: {e}): "
                                 f"nothing is carried from them this turn")
                self._sisters = []
            self._sisters_at = time.monotonic()
        # a method changed since (her Codex re-read above): none of another author is kept
        self._sisters = [x for x in self._sisters if dsc.same_author(self._method, x.method)]
        self._gate = g
        self._faulted = dsc.read_errors(read_run.errors_path(self.root, self.name))
        self._describer = dsc.Describer(self.server, self.model, self._method, post=self.post,
                                        stream=self.stream)
        self._turn = {"read": 0, "carried": 0, "waiting": 0, "faults": 0}
        return None

    def _gate_itself(self, config: str) -> str | None:
        """HER READ GATE, RUN BY THE NODE ITSELF (RULE 2: what the system can
        do it does; the operator, 2026-12-13, louvre-described waiting days
        on a command nobody typed). None where a streamed gate passes on the
        load in force and the file served now: hers, or a sister's on the
        identical method, adopted (`read_run.adopt_sister_gate`, RULE 1).
        Otherwise the gate runs here — the mode rule having kept the describer
        resident — given up for a question or the worker's stop (nothing
        recorded, run again after). A gate that FAILED on this very load and
        file is not run again: it says so, and a new load or file asks anew."""
        try:
            run_id = self._load_now().run_id
        except Exception:                                # noqa: BLE001 — no load told: wake it (the mode keeps it)
            # the describer not loaded (VeGa's 404): an old gate must not be
            # taken on trust — the load the first reading wakes is another
            # run, and every turn deferred at `check` without a gate run
            # (2026-12-14, both sisters idle in query mode)
            why = self._may_wake()
            if why:
                return why
            from . import step_create
            try:
                load = step_create.load_in_force(self.server, self.model, self.vega_url,
                                                 get=self.get, post=self.post)
            except Exception as e:                       # noqa: BLE001 — said, asked again next round
                return f"waits: the describer's load in force could not be read ({type(e).__name__}: {e})"
            self._runs[load.run_id] = load
            run_id = load.run_id
        g = read_run.gate_record(self.root, self.name)
        here = bool(g and g.get("config") == config and g.get("stream") is True
                    and g.get("run_id") == run_id)
        if here and g.get("passed"):
            return None
        if here and not g.get("passed"):
            return (f"her read gate FAILED on the describer's load {str(g.get('run_id'))[:23]}… and file "
                    f"{config[:19]}…: nothing is read (`louise hold collection show {self.name}` names "
                    f"what differed); a new load or model file runs it again")
        got = read_run.adopt_sister_gate(self.root, self.name, run_id, config)
        if got is not None:
            self.log("info", f"read gate: {got['adopted_from']}'s, passed on this load and file "
                             f"with the identical method, adopted")
            return None
        self.log("info", f"read gate begins on the describer's file {config[:19]}…")
        t0 = time.monotonic()
        try:
            body = read_run.gate(self.root, self.name, server=self.server, model=self.model,
                                 vega_url=self.vega_url, get=self.get, post=self.post, stream=self.stream,
                                 reload=self.reload, cancelled=lambda: bool(self.question() or self.stop()))
        except dsc.ReadCancelled:
            self.log("info", f"read gate given up after {time.monotonic() - t0:.0f} s for a question "
                             f"or a stop: nothing recorded")
            return "stands aside: her read gate was given up for a question; it runs again after"
        except Exception as e:                           # noqa: BLE001 — said, and asked again next round
            return f"waits: her read gate could not run ({type(e).__name__}: {e})"
        self.log("info", f"read gate {'PASSED' if body.get('passed') else 'FAILED'} in "
                         f"{time.monotonic() - t0:.0f} s on run {str(body.get('run_id'))[:23]}…")
        if not body.get("passed"):
            return (f"her read gate FAILED on the describer's load {str(body.get('run_id'))[:23]}…: "
                    f"nothing is read (`louise hold collection show {self.name}`)")
        return None

    def _may_wake(self) -> str | None:
        """THE WAKE RULE (module docstring): None where the describer may be
        woken now — WAKE_QUIET_S since a person's last question, node-wide;
        else what it waits for, in plain words."""
        quiet = self.quiet()
        if quiet >= WAKE_QUIET_S:
            return None
        rule = (f"it is woken after {WAKE_QUIET_S / 60:.0f} minutes with no question, as waking it "
                f"unloads the chat model a person would ask next")
        if quiet <= 0.0:
            return (f"waits: the describer is not loaded, and a person's question holds the node "
                    f"(or when the last one ended could not be read); {rule}")
        return (f"waits: the describer is not loaded, and the node's last question ended "
                f"{quiet / 60:.0f} min ago; {rule}")

    def _mode_rule(self) -> str | None:
        """§3 and R6: None where the node's mode of use keeps the describer's
        weights resident (its chat model loads the same weights file)."""
        mode, chats = self.mode_chat()
        try:
            mine = model_pass.model_file(self.server, self.model, get=self.get).weights
        except Exception as e:                           # noqa: BLE001 — the server away: a wait
            return f"waits: the describer {self.model}'s model file could not be read ({e})"
        if not mine:
            return (f"the describer {self.model}'s model file names no weights "
                    f"(`parameters.model`): no mode can be said to keep it resident")

        def weights(m: str) -> str | None:
            try:
                return model_pass.model_file(self.server, m, get=self.get).weights
            except Exception:                            # noqa: BLE001 — an unread file shares nothing
                return None
        if chats.get(mode) and weights(chats[mode]) == mine:
            return None
        others = [m for m, chat in sorted(chats.items()) if m != mode and chat and weights(chat) == mine]
        if others and mode == "embed":
            # EMBED MODE READS TOO (the operator, 2026-12-14: "The system is
            # fucking in embed mode", after "fix the Met described and the
            # Louvre described"): it is the mode that also indexes and embeds
            # what she reads, so her readings reach her card without a switch.
            # The describer loads beside the encoders; the keeper makes room
            # (model_evict), and the scheduler gives the card turns per model
            # (app/engines/sched.py) — a question still comes first (R1)
            return None
        if others:
            return (f"waits for {' or '.join(others)} mode: the describer {self.model} shares its "
                    f"weights with that mode's chat model, not with {mode} mode's "
                    f"({chats.get(mode) or 'none'}); asked now it would load them over this mode's models")
        return (f"the describer {self.model} is not the chat model of any mode ("
                + ", ".join(f"{m}: {c or 'none'}" for m, c in sorted(chats.items()))
                + "): no figure is read")

    # ----------------------------------------------------------------- check

    def check(self, first: bool) -> tuple[str, str]:
        """R4: the served file and the load in force, against her Codex and her gate."""
        from . import step_create
        try:
            config = dsc.served_digest(self.server, self.model, get=self.get)()
        except Exception as e:
            raise model_pass.Deferred(f"the describer's model file could not be read: {e}") from e
        if config != self._method.get("config"):
            raise model_pass.Deferred(f"the describer's model file is {config[:19]}…, not her Codex's")
        try:
            if first:
                wake = self._may_wake()
                if wake:
                    # not loaded since `blocked` (a question's chat took the
                    # group): asked without waking it, deferred if gone
                    try:
                        load = self._load_now()
                    except model_pass.Deferred as e:
                        raise model_pass.Deferred(wake) from e
                else:
                    load = step_create.load_in_force(self.server, self.model, self.vega_url,
                                                     get=self.get, post=self.post)
                self._runs[load.run_id] = load
            else:
                load = self._load_now()
        except model_pass.Deferred:
            raise
        except Exception as e:
            raise model_pass.Deferred(f"the describer's load in force could not be read: {e}") from e
        differs = dsc._load_matches(load, self._method)
        if differs:
            raise model_pass.Deferred(differs)
        if load.run_id != (self._gate or {}).get("run_id"):
            raise model_pass.Deferred(
                f"the describer's load in force is run {load.run_id[:23]}…, not the one her gate passed "
                f"on: `louise hold collection read {self.name} --gate`")
        return config, load.run_id

    def _load_now(self):
        """`/vega/loads` without waking the describer, `/vega/runs` read once a run (R4)."""
        from . import runs as runs_mod
        get = self.get
        if get is None:
            from app.engines import httpc
            get = httpc.get
        base = self.vega_url.rstrip("/")
        r = get(f"{base}/vega/loads", params={"model": self.model}, timeout=30.0)
        if r.status_code != 200:
            raise model_pass.Deferred(f"VeGa answered HTTP {r.status_code} for the describer's load")
        body = r.json()
        rid = body.get("run_id") if isinstance(body, dict) else None
        if not isinstance(rid, str):
            raise model_pass.Deferred("VeGa's /vega/loads names no run_id for the describer")
        if rid not in self._runs:
            self._runs[rid] = runs_mod.describe(self.server, rid, get=get, at=f"{base}/vega/runs/{rid}")
        return self._runs[rid]

    # ------------------------------------------------------------------ walk

    def next(self) -> Unit | None:
        self._idle = None
        if self._back:
            return self._back.pop(0)
        s = self._progress()
        if not s.get("wrapped"):
            if self._walk is None:
                self._walk = read_run.walk_figures(self.root, self._source, s["snapshot"],
                                                   after=s.get("cursor"),
                                                   fields=read_run.check_fields(self._method),
                                                   slices=self._slices)
            at = next(self._walk, None)
            if at is not None:
                self._out.add((at.uid, at.figure))
                return Unit(dsc.Figure(at.uid, at.content_hash, s["snapshot"], at.figure,
                                       lambda: b"", at.fields, slice=at.slice),
                            at.container, at.position())
            s["wrapped"] = True
            self._walk = None
            self.log("info", f"the walk of {self._source} {s['snapshot']} ended: "
                             f"{len(s.get('waiting_list') or []):,} figures wait")
        return self._waiting_next(s)

    def _waiting_next(self, s: dict[str, Any]) -> Unit | None:
        waiting = s.get("waiting_list") or []
        if not waiting and not s.get("waiting_dropped") and not self._out:
            self._complete(s)
            self._idle = f"read {self._source} {s['snapshot']} whole"
            return None
        if not self._retry:
            stamps: dict[str, list[int] | None] = {}
            for e in waiting:
                if (e["uid"], e["figure"]) in self._out:
                    continue
                c = e["container"]
                if c not in stamps:
                    stamps[c] = _stamp(Path(c))
                if stamps[c] != e.get("stamp"):
                    self._retry.append(e)
        if self._retry:
            e = self._retry.pop(0)
            self._out.add((e["uid"], e["figure"]))
            return Unit(dsc.Figure(e["uid"], e["content_hash"], s["snapshot"], e["figure"], lambda: b"",
                                   tuple(tuple(kv) for kv in e.get("fields") or ()),
                                   slice=e.get("slice") or ""),
                        Path(e["container"]), None)
        n = sum(1 for e in waiting if (e["uid"], e["figure"]) not in self._out)
        self._idle = (f"waits for {n:,} figure{'s' if n != 1 else ''} her source does not hold yet"
                      + (f" ({s['waiting_dropped']:,} more past the list's bound: the next source "
                         f"snapshot's pass reads them)" if s.get("waiting_dropped") else ""))
        if not n and self._out:
            self._idle = (f"its last {len(self._out):,} figure{'s are' if len(self._out) != 1 else ' is'} "
                          f"being read")
        elif not waiting:
            self._idle = (f"{s['waiting_dropped']:,} figures her source did not hold were past the waiting "
                          f"list's bound: her pass over {s['snapshot']} cannot be whole; the next source "
                          f"snapshot's pass reads them")
        return None

    def _complete(self, s: dict[str, Any]) -> None:
        """The pass read the snapshot whole: the readings it keeps, the rest
        pruned (`read_run.prune`), and the completeness gate opened."""
        from app.plugins.step import source as step_source
        keep = {step_source.native_id(at.uid, at.figure)
                for at in read_run.walk_figures(self.root, self._source, s["snapshot"])}
        s["removed"] = read_run.prune(self.corpus_root, keep)
        s["complete"] = True
        s["why"] = None
        self._save()
        self.log("info", f"read {self._source} {s['snapshot']} whole: {s.get('written', 0):,} read, "
                         f"{s.get('carried', 0):,} carried, {s.get('errors', 0):,} faults, "
                         f"{s['removed']:,} readings pruned")

    def idle_reason(self) -> str | None:
        return self._idle

    # --------------------------------------------------------------- prepare

    def _container_index(self, container: Path) -> tuple[list[int] | None, dict | None]:
        from . import figures as figs_mod
        key = str(container)
        stamp = _stamp(container)
        hit = self._index.get(key)
        if hit is not None and hit[0] == stamp:
            self._index.move_to_end(key)
            return stamp, hit[1]
        if stamp is None:
            return None, None
        try:
            index = figs_mod.read_index(container)
        except Exception:                                # noqa: BLE001 — a container being written: waits
            return stamp, None
        self._index[key] = (stamp, index)
        while len(self._index) > INDEX_KEEP:
            self._index.popitem(last=False)
        return stamp, index

    def prepare(self, unit: Unit) -> Prep:
        from . import figures as figs_mod
        f = unit.fig
        k = dsc.figure_key(f)
        if k in self._faulted and dsc.stands(self._faulted[k], (self._gate or {}).get("run_id")):
            return Prep("faulted")
        if dsc.carry(self.corpus_root, f, self._method):
            return Prep("carried")
        sister = dsc.carry_across(self.corpus_root, f, self._method, self._sisters)
        if sister is not None:
            return Prep("carried", sister=sister)
        stamp, index = self._container_index(unit.container)
        if index is None or figs_mod.bare(f.figure_sha256) not in index:
            return Prep("waiting", stamp=stamp)
        try:
            data = figs_mod.read_figure(unit.container, f.figure_sha256, index=index)
        except Exception as e:                           # noqa: BLE001 — bytes not their sha256: a fault
            return Prep("fault", fault=f"the held figure does not read as its sha256: {e}")
        if hashlib.sha256(data).hexdigest() != f.figure_sha256:
            return Prep("fault", fault="the held figure's bytes are not the sha256 its record names")
        m = self._method
        try:
            p = dsc.prepare(data, max_side=int(m["input"]["max_side"]), format=m["input"]["format"])
        except Exception as e:                           # noqa: BLE001 — undecodable: a fault
            return Prep("fault", fault=f"the figure does not decode: {type(e).__name__}: {e}")
        return Prep("read", data=data, prepared=p)

    def needs_model(self, unit: Unit, prep: Prep) -> bool:
        return prep.kind == "read"

    # ---------------------------------------------------------------- settle

    def _done(self, unit: Unit) -> None:
        s = self._progress()
        key = (unit.fig.source_uid, unit.fig.figure_sha256)
        self._out.discard(key)
        if unit.position is not None:
            s["cursor"] = unit.position
        else:
            s["waiting_list"] = [e for e in s.get("waiting_list") or []
                                 if (e["uid"], e["figure"]) != key]

    def _fault(self, unit: Unit, text: str, *, fragment: dict | None = None,
               run_id: str | None = None) -> None:
        f = unit.fig
        entry = {"source": f.source_uid, "figure_sha256": f.figure_sha256, "snapshot": f.snapshot,
                 "error": text, "at": _now(), **({"fragment": fragment} if fragment else {}),
                 **({"run_id": run_id} if run_id else {})}
        dsc.record_errors(read_run.errors_path(self.root, self.name), {dsc.figure_key(f): entry})
        self._faulted[dsc.figure_key(f)] = entry
        s = self._progress()
        s["errors"] = int(s.get("errors") or 0) + 1
        self._turn["faults"] += 1
        self.log("warn", f"read fault {dsc.figure_key(f)}: {text}"
                 + (f" — {fragment['kind']}, {fragment['words']} words" if fragment else ""))

    def settle(self, unit: Unit, prep: Prep) -> None:
        s = self._progress()
        if prep.kind == "carried":
            s["carried"] = int(s.get("carried") or 0) + 1
            self._turn["carried"] += 1
            if prep.sister:
                # a reading new in her corpus: the worker owes her a scan
                try:
                    self.landed()
                except Exception as e:   # noqa: BLE001 — written; its scan is the interval's then
                    self.log("warn", f"telling the worker a reading landed failed: {type(e).__name__}: {e}")
        elif prep.kind == "fault":
            self._fault(unit, prep.fault)
        elif prep.kind == "waiting":
            self._turn["waiting"] += 1
            f = unit.fig
            if unit.position is None:            # tried again: still waiting, its new stamp kept
                self._out.discard((f.source_uid, f.figure_sha256))
                for e in s.get("waiting_list") or []:
                    if (e["uid"], e["figure"]) == (f.source_uid, f.figure_sha256):
                        e["stamp"] = prep.stamp
                return
            lst = s.setdefault("waiting_list", [])
            lst.append({"uid": f.source_uid, "content_hash": f.content_hash, "figure": f.figure_sha256,
                        "fields": [list(kv) for kv in f.fields], "slice": f.slice,
                        "container": str(unit.container), "stamp": prep.stamp})
            if len(lst) > WAITING_KEEP:
                del lst[0]
                s["waiting_dropped"] = int(s.get("waiting_dropped") or 0) + 1
        self._done(unit)

    # ------------------------------------------------------------------- ask

    def ask(self, unit: Unit, prep: Prep, cancelled: Callable[[], bool]) -> dsc.Reading:
        assert self._describer is not None and prep.prepared is not None
        t0 = time.monotonic()
        self._ask_s = 0.0
        d = self._describer
        try:
            r = d.read_stream(prep.prepared, cancelled)
            if not r.cut:
                # the attribution check (operator, 2026-12-06, "B"): its one
                # correction is asked in the same unit, cancellable as the read
                first = r
                r = dsc.checked(self._method, unit.fig, r, lambda prompt: d.read_stream(
                    prep.prepared, cancelled, body=d.correction_body(prep.prepared, first.text, prompt)))
        except dsc.ReadCancelled as e:
            self.log("info", f"read cancelled {dsc.figure_key(unit.fig)} after "
                             f"{time.monotonic() - t0:.1f}s: {e}")
            raise model_pass.Cancelled(str(e)) from e
        except dsc.DescribeError as e:
            raise model_pass.Deferred(str(e)) from e
        self._ask_s = time.monotonic() - t0
        return r

    def commit(self, unit: Unit, prep: Prep, r: dsc.Reading) -> None:
        from app.plugins.step import source as step_source
        f = unit.fig
        if r.cut:
            # a fragment is not a reading (describer.read_batch's rule): a fault
            self._fault(unit, f"the reading stopped at the method's max_tokens "
                              f"({int(self._method['decoding']['max_tokens'])}): a fragment, not written",
                        fragment=dsc.fragment_of(r.text), run_id=(self._gate or {}).get("run_id"))
            self._done(unit)
            return
        assert prep.prepared is not None
        n = step_source.native_id(f.source_uid, f.figure_sha256)
        dsc._write(self.corpus_root / step_source.reading_path(n),
                   dsc.reading_file(f, prep.data, prep.prepared, r, self._method))
        k = dsc.figure_key(f)
        if self._faulted.pop(k, None) is not None:       # a cut of another run, read whole now
            dsc.record_errors(read_run.errors_path(self.root, self.name), {}, cleared=[k])
        s = self._progress()
        s["written"] = int(s.get("written") or 0) + 1
        self._turn["read"] += 1
        self._done(unit)
        try:
            self.landed()
        except Exception as e:   # noqa: BLE001 — the reading is written; its scan is the interval's then
            self.log("warn", f"telling the worker a reading landed failed: {type(e).__name__}: {e}")
        c = r.check
        self.log("info", f"read {dsc.figure_key(f)} in {self._ask_s:.1f}s: {len(r.text):,} chars"
                         + (f" ({r.unread})" if r.unread else "")
                         + (f"; {_check_said(c)}" if c else ""))

    # --------------------------------------------------------------- the end

    def put_back(self, units: list[Unit]) -> None:
        self._back = list(units) + self._back

    def end_turn(self, res: model_pass.TurnResult) -> None:
        try:
            s = self._progress()
            if s.get("snapshot"):
                if not s.get("complete"):
                    s["why"] = res.deferred or res.idle
                self._save()
            t = self._turn
            if res.cheap or res.deferred or res.cancelled:
                self.log("info", f"read turn: {t.get('read', 0)} read in {res.model_s:.1f}s, "
                                 f"{t.get('carried', 0)} carried, {t.get('waiting', 0)} waiting, "
                                 f"{t.get('faults', 0)} faults"
                                 + (f"; deferred: {res.deferred}" if res.deferred else "")
                                 + ("; cancelled for a question" if res.cancelled else "")
                                 + ("; stood aside for a question" if res.stood_aside else ""))
        finally:
            self._release()

    def _release(self) -> None:
        """Her locks given back, the folder's first."""
        if self._folder_cm is not None:
            self._folder_cm.__exit__(None, None, None)
            self._folder_cm = None
        if self._lock_cm is not None:
            self._lock_cm.__exit__(None, None, None)
            self._lock_cm = None


def _check_said(c: dict) -> str:
    """The attribution check's outcome in words, for the read's log line."""
    said = ", ".join(x["said"] for x in c["disagreed"])
    how = ("corrected" if c["correction"] is None
           else f"its correction was {c['correction']}")
    cut = f", {len(c['cut'])} sentence{'s' if len(c['cut']) != 1 else ''} cut" if c["cut"] else ""
    return f"its maker or date disagreed with the record ({said}): {how}{cut}"
