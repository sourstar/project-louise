"""A STEP-SISTER'S READ STAGE: her source's figures read by the worker, a
figure at a time, between a person's questions (docs/notes/step-read-stage.md;
operator, 2026-11-29, "A"; built 2026-12-06, "Implement The met described step
sister"). A producer of the model pass (app/hold/model_pass.py).

What it keeps from the read run as built (app/hold/read_run.py,
app/hold/describer.py): the two checks around every reading (the load in
force, R4), the carry key, the faults file and the completeness gate. What it
adds:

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
- A STREAMED READING, CANCELLED FOR A QUESTION (R1).
- ONE READER AT A TIME: `read_run.read_lock`, also taken by the hand command.

THE AUTHOR IN FORCE (docs/notes/step-sister-authors-amendment.md §2–§3, the
operator, 2026-12-06): each description is written with its author's two
tags (`extra.method`): the describer's label and the load in force's weights
digest, with the platform prompt's sha256 (`read_run.tags_of`). A pass reads
under ONE author, kept in `read-progress.json` `method`: learnt without waking
the describer where VeGa names its load (`_peek`), by waking it once where
her pass has none yet. Another author in force — a new describer, or another
prompt — begins her pass again under its tags, and what the last one
described stays, beside it. The read gate and the model-file pin are gone:
her gate is her embedder's (invariant 12).
"""
from __future__ import annotations

import hashlib
import json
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
#: a pass read WHOLE asks VeGa for the author in force at most this often (a
#: new describer begins her pass again): an idle stage costs no request a
#: round. The model file's own TTL (model_pass.MODEL_FILE_TTL_S)
PEEK_EVERY_S = 300.0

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
                 clock: Callable[[], float] = time.monotonic) -> None:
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
        self.clock = clock
        #: when a whole pass last asked for the author in force (`_peek_due`)
        self._peeked: float | None = None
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
        #: the author her pass writes under (`extra.method`), and the
        #: platform describer's settings it is asked with
        self._method: dict[str, Any] = {}
        self._settings: dict[str, Any] = {}
        #: another author the last check found in force: the next `blocked`
        #: begins her pass again under it
        self._retag: dict[str, Any] | None = None
        self._describer: dsc.Describer | None = None
        self._turn: dict[str, int] = {}
        self._ask_s = 0.0

    # ---------------------------------------------------------------- state

    def _progress(self) -> dict[str, Any]:
        if self._state is None:
            self._state = read_run.progress(self.root, self.name) or {}
        return self._state

    def _new_pass(self, snapshot: str, method: dict[str, Any] | None) -> None:
        self._state = {"source": self._source, "snapshot": snapshot, "complete": False, "by": STAGE,
                       "method": method,
                       "cursor": None, "wrapped": False, "waiting": 0, "waiting_list": [],
                       "waiting_dropped": 0, "deferred": 0, "written": 0, "carried": 0,
                       "errors": 0, "removed": 0, "why": None, "at": _now()}
        self._walk = None
        self._back = []
        self._retry = []
        self._out = set()
        self._save()
        self.log("info", f"read pass begins over {self._source} {snapshot}"
                         + (f", described by {method['id']}" if method else ""))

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
        from . import seed, step_create
        try:
            codex = col.read(self.root, self.name)
            self._source = col.name_of(self.root, read_run.source_of(codex))
            self._settings = step_create.defaults()
        except (CodexError, OSError, KeyError, TypeError, ValueError) as e:
            return f"her Codex names no readable source, or the describer's settings do not read: {e}"
        ids = seed.snapshot_ids(self.root, self._source)
        if not ids:
            return f"her source {self._source} holds no snapshot yet"
        newest = ids[-1]
        s = self._progress()
        fresh = (s.get("snapshot") != newest or s.get("source") != self._source
                 or (s.get("by") != STAGE and not s.get("complete")))
        now, self._retag = self._retag, None
        if now is None and (fresh or not s.get("complete") or self._peek_due()):
            now = self._peek()
        if fresh:
            # a new source snapshot, or a hand pass left unfinished: a pass of
            # her own from the start (what is held is carried, not read again)
            self._new_pass(newest, now or s.get("method"))
            s = self._progress()
        elif now is not None and s.get("method") not in (None, now):
            # ANOTHER AUTHOR IN FORCE: her pass begins again under its tags; the
            # last author's descriptions stay, beside the new ones
            self.log("info", f"the describer in force is now {now['id']} ({now['model'][:19]}…), "
                             f"not {s['method'].get('id')}: her pass begins again under it")
            self._new_pass(newest, now)
            s = self._progress()
        elif now is not None and s.get("method") is None:
            s["method"] = now
            self._save()
        if s.get("complete"):
            return f"read {self._source} {newest} whole: waits for her source's next snapshot"
        aside = self._mode_rule()
        if aside:
            return aside
        if s.get("method") is None:
            # her pass has no author yet: learnt from the load, the describer
            # woken once (the mode rule passed: its weights are the mode's)
            try:
                s["method"], _ = read_run.method_in_force(self.server, self.model, self.vega_url,
                                                          settings=self._settings, get=self.get,
                                                          post=self.post)
            except Exception as e:                       # noqa: BLE001 — the describer away: a wait
                return f"waits: the describer's load in force could not be read ({e})"
            self._save()
        try:
            self._lock_cm = read_run.read_lock(self.root, self.name)
            self._lock_cm.__enter__()
        except read_run.ReadBusy as e:
            self._lock_cm = None
            return str(e)
        self._method = dict(s["method"])
        self._faulted = dsc.read_errors(read_run.errors_path(self.root, self.name))
        self._describer = dsc.Describer(self.server, self.model, self._settings, post=self.post,
                                        stream=self.stream)
        self._turn = {"read": 0, "carried": 0, "waiting": 0, "faults": 0}
        return None

    def _tags(self, load: Any) -> dict[str, Any]:
        from . import step_create
        return read_run.tags_of(load, step_create.describer_label(self.server, self.model, get=self.get),
                                self._settings)

    def _peek_due(self) -> bool:
        """A whole pass asks for the author in force once per PEEK_EVERY_S."""
        t = self.clock()
        if self._peeked is not None and t - self._peeked < PEEK_EVERY_S:
            return False
        self._peeked = t
        return True

    def _peek(self) -> dict[str, Any] | None:
        """The author in force WITHOUT waking the describer (`/vega/loads`
        and its model file's label); None where it is not loaded now, or
        cannot be read: the turn's first check reads it then."""
        try:
            return self._tags(self._load_now())
        except Exception:                                # noqa: BLE001 — not loaded, or away: not known now
            return None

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
        if others:
            return (f"waits for {' or '.join(others)} mode: the describer {self.model} shares its "
                    f"weights with that mode's chat model, not with {mode} mode's "
                    f"({chats.get(mode) or 'none'}); asked now it would load them over this mode's models")
        return (f"the describer {self.model} is not the chat model of any mode ("
                + ", ".join(f"{m}: {c or 'none'}" for m, c in sorted(chats.items()))
                + "): no figure is read")

    # ----------------------------------------------------------------- check

    def check(self, first: bool) -> str:
        """R4: the load in force, against the author her pass writes under
        (its weights, its label, the prompt). Another author DEFERS, and the
        next turn begins her pass again under it (`_retag`)."""
        from . import step_create
        try:
            if first:
                load = step_create.load_in_force(self.server, self.model, self.vega_url,
                                                 get=self.get, post=self.post)
                self._runs[load.run_id] = load
            else:
                load = self._load_now()
            tags = self._tags(load)
        except model_pass.Deferred:
            raise
        except Exception as e:
            raise model_pass.Deferred(f"the describer's load in force could not be read: {e}") from e
        if tags != self._method:
            self._retag = tags
            raise model_pass.Deferred(
                f"the describer in force is {tags['id']} ({tags['model'][:19]}…, prompt "
                f"{tags['prompt'][:19]}…), not the author her pass writes under, "
                f"{self._method.get('id')}: her pass begins again under it")
        return load.run_id

    def _load_now(self):
        """`/vega/loads` without waking the describer, `/vega/runs` read once a run (R4)."""
        from . import runs as runs_mod
        get = self.get
        if get is None:
            from app import httpc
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
                                                   after=s.get("cursor"))
            at = next(self._walk, None)
            if at is not None:
                self._out.add((at.uid, at.figure))
                return Unit(dsc.Figure(at.uid, at.content_hash, s["snapshot"], at.figure,
                                       lambda: b""), at.container, at.position())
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
            return Unit(dsc.Figure(e["uid"], e["content_hash"], s["snapshot"], e["figure"], lambda: b""),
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
        """The pass read the snapshot whole: the descriptions it keeps (every
        author's, of a figure still held), the rest pruned (`read_run.prune`),
        and the completeness gate opened."""
        keep = {(at.uid, at.figure)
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
        if dsc.figure_key(f) in self._faulted:
            return Prep("faulted")
        if dsc.carry(self.corpus_root, f, self._method):
            return Prep("carried")
        stamp, index = self._container_index(unit.container)
        if index is None or figs_mod.bare(f.figure_sha256) not in index:
            return Prep("waiting", stamp=stamp)
        try:
            data = figs_mod.read_figure(unit.container, f.figure_sha256, index=index)
        except Exception as e:                           # noqa: BLE001 — bytes not their sha256: a fault
            return Prep("fault", fault=f"the held figure does not read as its sha256: {e}")
        if hashlib.sha256(data).hexdigest() != f.figure_sha256:
            return Prep("fault", fault="the held figure's bytes are not the sha256 its record names")
        inp = self._settings["input"]
        try:
            p = dsc.prepare(data, max_side=int(inp["max_side"]), format=inp["format"])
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

    def _fault(self, unit: Unit, text: str) -> None:
        f = unit.fig
        entry = {"source": f.source_uid, "figure_sha256": f.figure_sha256, "snapshot": f.snapshot,
                 "error": text, "at": _now()}
        dsc.record_errors(read_run.errors_path(self.root, self.name), {dsc.figure_key(f): entry})
        self._faulted[dsc.figure_key(f)] = entry
        s = self._progress()
        s["errors"] = int(s.get("errors") or 0) + 1
        self._turn["faults"] += 1
        self.log("warn", f"read fault {dsc.figure_key(f)}: {text}")

    def settle(self, unit: Unit, prep: Prep) -> None:
        s = self._progress()
        if prep.kind == "carried":
            s["carried"] = int(s.get("carried") or 0) + 1
            self._turn["carried"] += 1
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
        try:
            r = self._describer.read_stream(prep.prepared, cancelled)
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
            self._fault(unit, f"the reading stopped at the describer's max_tokens "
                              f"({int(self._settings['decoding']['max_tokens'])}): a fragment, not written")
            self._done(unit)
            return
        assert prep.prepared is not None
        n = step_source.native_id(f.source_uid, f.figure_sha256, self._method)
        dsc._write(self.corpus_root / step_source.reading_path(n),
                   dsc.reading_file(f, prep.data, r, self._method))
        s = self._progress()
        s["written"] = int(s.get("written") or 0) + 1
        self._turn["read"] += 1
        self._done(unit)
        self.log("info", f"read {dsc.figure_key(f)} in {self._ask_s:.1f}s: {len(r.text):,} chars"
                         + (f" ({r.unread})" if r.unread else ""))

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
            if self._lock_cm is not None:
                self._lock_cm.__exit__(None, None, None)
                self._lock_cm = None
