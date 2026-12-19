"""hold.step — ONE STEP for every verb that changes what a collection is
(docs/notes/architecture-layout.md §5.2, stage 4).

A rename, a forget, a re-creation's swap, a step-sister's replacement, a
refit of the layers or of the weights, the pinned run: each does the same
things in an order of its own — refuses, writes down what it is about to do,
does it, asks whether the collection is whole. Read against each other,
each order had a hole another had closed:

  - the three verbs that change an id in place refuse a change of another
    kind left half done (`change.under_way`, 283ce7e); a rename never
    asked. A refit's journal names the annotations collections it
    re-targets BY NAME (`others`): one renamed between a stopped refit and
    its rerun leaves the rerun without a collection to re-target, and the
    renamed one refused at every boot for a refit nobody can finish;
  - a rename removed its plan (`state/rename.json`) and was asked
    afterwards whether the collection is whole: one that ended in words
    had nothing left to say it was not finished, and the next verb ran
    over it;
  - a forget asked nothing: the same annotations collection FORGOTTEN
    under its target's stopped refit ends the rerun the same way, for good;
  - a re-creation's swap finds its collection by folder: its rename cut
    once the folder had moved, the rerun found it "already" under the name
    and said done over a manifest whose paths were the interim's;
  - what is asked at the end was each verb's own list (`change.held_to`,
    `change.left`, `change.outside_left`, `change.outside_named`): a verb
    written tomorrow asks what its author remembers.

THE STEP. A verb hands `run` a PLAN, and `run` does, in this one order:

  1. THE REFUSALS, read only, before the first write: another change of a
     collection of the plan left half done, then the verb's own, each in
     words. `refuse` is the same question for a dry run.
  2. WHAT WAS ALREADY BROKEN where it starts (`change.known`): a verb
     answers for what it lost, not for what it met.
  3. THE JOURNAL opened: the verb's own file in its own format, where it
     survives the verb's own moves. A rerun finds it and finishes.
  4. THE ACTS, in the plan's order, each idempotent; one the journal marks
     done is not done again (a rename's rewrite of the manifest's paths is
     a walk of every row: 44 min on wikipedia, 2026-12-16).
  5. THE POST-CONDITIONS, the same for every verb:
       inside    what each collection's marks say is where it reads it,
                 and so for whoever read one of them (`change.held_to`);
                 nothing in a folder names an id or a space the collection
                 no longer has (`change.whole`)
       outside   nothing names a name it no longer has
                 (`change.outside_named`), nor an id (`change.outside_left`)
     One that does not hold ends the verb in words, with nothing undone
     and THE JOURNAL KEPT: the collection is not whole, `change.under_way`
     says so to every other verb, and a rerun comes straight back here.
  6. THE JOURNAL closed — by `run`, never by the verb.

A plan is data and a few functions of the verb's own module: this module
knows no verb. The two refits rewrite an id by a sweep of the folder and
ask `change.whole` THERE, in the act that rewrites (`refit._dispatch`
under `refit.rekey`, `reweigh.set_aside_spaces`): a rerun then re-does
the step, where asked here it would come back to a check with nothing
left to run. They hand `ids` and no `Was`; the pinned run, which has no
such act, hands both.

tests/hold/test_step.py holds the frame to its order on a toy plan.
tests/hold/test_step_verbs.py runs every kind of plan to its end and asks
the post-conditions again FROM OUTSIDE the frame, from what was held
before and after — so a verb is held to them whatever it handed.

THE STANDARD ALTERNATIVE (CLAUDE.md, "do not reinvent the wheel"). This is
a saga: a sequence of local steps with a durable log, resumed forward
(Garcia-Molina & Salem, 1987), as workflow engines run them (Temporal's
activities, AWS Step Functions' states) and as app/hold/workflow.py does
for a creation. Not adopted: an engine is a service and a store of its own
beside a node that must run offline with the worker stopped, and a saga's
compensations (undo) are what these verbs never do — nothing is undone,
the journal says where it stopped. `workflow.Run` itself is not reused: it
keeps one file by name OUTSIDE the collection (`state/new/<name>.json`),
and these journals must move with the folder they describe.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .codex import CodexError

#: whose journal is a verb's own to resume: `change.under_way`'s `but`
OWN = {"rename": "rename", "refit": "refit", "refit-weights": "refit-weights", "pin-run": "pin-run",
       "swap": "rename"}            # a re-creation's swap renames: a rename it began is its to finish


class Journal(Protocol):
    """Where a verb writes what it is about to do, in its own format."""

    def open(self) -> None:
        """Written before the first act; one found from a run cut short is kept."""

    def done(self, key: str) -> Any | None:
        """What act `key` did, if a run before this one finished it; else None."""

    def mark(self, key: str, result: Any) -> None:
        """Act `key` ended, with `result`."""

    def close(self) -> None:
        """The verb is whole: `run` calls it, after the post-conditions."""


@dataclass(frozen=True)
class Act:
    """One thing the verb does: idempotent, so a rerun finds it done."""
    key: str
    do: Callable[[dict[str, Any]], Any]         # given what the acts before it did


@dataclass(frozen=True)
class Was:
    """An identity a collection no longer has when the verb ends: `name` is
    what it is called at the END. `kept`: the `keep` rows the verb found it
    may keep (app/hold/change.py `left`), asked once the acts are done."""
    name: str
    old_id: str
    old_space: str | None = None
    kept: Callable[[], Iterable[str]] | None = None


@dataclass(frozen=True)
class Plan:
    verb: str                                    # "rename", "forget", "refit", … — one word
    said: str                                    # how its words name it: "rename gb → gb2"
    root: Path
    start: tuple[str, ...]                       # the collections it reads from
    end: tuple[str, ...]                         # the collections it ends with
    acts: tuple[Act, ...] = ()
    journal: Journal | None = None
    refusals: tuple[Callable[[], str | None], ...] = ()
    #: the names no collection of the plan has any more, and the word of
    #: app/collection_refs.toml they are asked by ("rename", "forget")
    gone: tuple[str, ...] = ()
    word: str | None = None
    #: the ids and spaces a collection no longer has; {old id: new id} for outside
    was: tuple[Was, ...] = ()
    ids: Mapping[str, str] = field(default_factory=dict)
    #: the row words `ids` are read back by: "id_change" (in place), or
    #: "successor" (a swap: what named the predecessor's id names it no more)
    ids_word: str = "id_change"
    #: the verb's own, NARROWER question of a change left half done, of one
    #: name: a forget is the way out of a change of that collection alone
    #: (`change.stranded`). None: every other change refuses (`under_way`)
    half_done: Callable[[str], list[str]] | None = None
    #: the exception a refusal and an unmet post-condition are raised as
    error: type[CodexError] = CodexError


def refusal(plan: Plan) -> str | None:
    """Why the plan may not run, in words, or None — read only."""
    from . import change
    root = Path(plan.root)
    for name in dict.fromkeys((*plan.start, *plan.end)):
        if not (root / name).is_dir():
            # A RENAME CUT SHORT moved its folder: half of the collection is
            # under each name — the folder under the new one; its file (moved
            # last), its pause and what else is kept by the name under this
            # one. Only that rename, run again, may start from this name
            # (measured 2026-12-19: a forget of it removed the file the
            # rename had still to move, and the folder was held by nothing)
            from . import rename
            to = rename.moved_away(root, name)
            if to and to not in plan.end:
                return (f"{plan.said}: {name}: a rename to {to} is under way (state/{rename.MARKER} in {to}): "
                        f"run `louise hold collection rename {name} {to}` again to finish it. Nothing was changed")
            continue
        if plan.half_done is not None:
            for busy in plan.half_done(name):
                return (f"{plan.said}: {name}: {busy}. That change names another collection, or another name: "
                        f"finish it first. Nothing was changed")
        else:
            for busy in change.under_way(root, name, but=OWN.get(plan.verb)):
                return (f"{plan.said}: {name}: {busy}. Two changes at once are each other's unknown state: "
                        f"nothing was changed")
    for ask in plan.refusals:
        why = ask()
        if why:
            return why
    return None


def refuse(plan: Plan) -> None:
    """Raise the plan's refusal, if it has one: what a dry run asks, and what
    a verb asks before it computes anything that costs."""
    why = refusal(plan)
    if why:
        raise plan.error(why)


def unmet(plan: Plan) -> list[str]:
    """THE POST-CONDITIONS BY IDENTITY, in words: what still names an id or a
    space a collection of the plan no longer has, in its folder and outside
    every folder. [] when whole. Read only."""
    from . import change
    root = Path(plan.root)
    said: list[str] = []
    for w in plan.was:
        kept = set(w.kept()) if w.kept is not None else set()
        for old, still in change.whole(root, w.name, old_id=w.old_id, old_space=w.old_space, kept=kept).items():
            if still:
                what = "the old space " if old == w.old_space and old != w.old_id else ""
                said.append(f"{w.name}: {', '.join(still[:5])} still name{'s' if len(still) == 1 else ''} "
                            f"{what}{old[:23]}…")
    if plan.ids:
        said += [f"outside the collections' folders the old id is still named — {words}"
                 for words in change.outside_left(root, dict(plan.ids), word=plan.ids_word)]
    return said


def run(plan: Plan, *, asked: bool = False) -> dict[str, Any]:
    """The plan, done: {act: what it did}. `asked`: `refuse` was called on
    this very plan already (a verb that plans between the two)."""
    from . import change
    if not asked:
        refuse(plan)
    root = Path(plan.root)
    done: dict[str, Any] = {}
    journal = plan.journal
    try:
        with change.holding(root, plan.said, start=plan.start, end=plan.end, gone=plan.gone, word=plan.word):
            if journal is not None:
                journal.open()
            for act in plan.acts:
                before = journal.done(act.key) if journal is not None else None
                if before is not None:
                    done[act.key] = before
                    continue
                done[act.key] = act.do(done)
                if journal is not None:
                    journal.mark(act.key, done[act.key])
    except CodexError as e:
        if type(e) is CodexError and plan.error is not CodexError:
            raise plan.error(str(e)) from None
        raise
    said = unmet(plan)
    if said:
        raise plan.error(f"{plan.said}: every act is done, and {'; '.join(said)}. Nothing is undone and the "
                         f"journal is kept: mend what is named and run this again — it ends here")
    if journal is not None:
        journal.close()
    return done
