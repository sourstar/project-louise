# The search options and `history` — the 05 amendment, APPLIED to docs/05 and 07 2026-12-26

*The operator, 2026-12-25: "Add the options, rename one history"; 2026-12-26:
"yes, draft the docs/05 amendment". It follows the 07 §7.4 amendment
([public-api-amendment.md](public-api-amendment.md)): the Ask page becomes a
client of the API, so the API must do all the page does.*

DECIDED (operator, 2026-12-26, verbatim: "A2 B1"). Written into docs/05 and 07;
NOT BUILT, but for the defect of §0.

## 0. What changes

1. Every search option of the Ask page is in the API, the MCP tool and the
   command line.
2. `history` means one thing: the conversation before the question. The EU
   act's past gets another name.
3. The API's answer carries what the page shows and the API lacks (05 §5.3).
4. One function answers every client. Today the page and the API run two, and
   they have drifted.

**Found and fixed while drafting (a defect, not a decision):** the API, MCP and
`ask search` dropped `moved_by`, `relevance`, `merged_by` and `merge_withheld`,
so a result moved by a weight did not say so. 05 §5.2, §5.6 and invariant 4 (2)
already require them (app/ask/results.py, tests/ask/test_results.py).

## 1. The operator's decisions (2026-12-26: A2, B1)

### A. The new name of the EU act's `history`

The switch that fetches the past versions of an EU act the question cites. The
name goes in the API, the MCP tool, the command line and the answer.

| Choice | Pros | Cons |
|---|---|---|
| A1. `past_versions` (`--past-versions`) | Says what is fetched; fits any law collection later | Longer |
| **A2. `versions`** (`--versions`) | Short | Could be read as Louise's versions, or as a list to give |
| A3. `act_history` | Close to today's word | Still "history", the word being cleared |

**DECIDED: A2** (the draft had recommended A1).

### B. One list, or one list per space

05 §5.1 says that collections in different embedding spaces give separate lists.
The API does that. The Ask page shows ONE list, in the order §5.6's merge gives,
and the answer's [n] counts along it. The API does not give that order.

| Choice | Pros | Cons |
|---|---|---|
| **B1. The API keeps its lists and each result also says its `place` in the one order** | The new page shows what today's shows; [n] stays right; no client breaks | Two numbers on a result (`rank`, `place`) to explain |
| B2. The new page shows one list per space | §5.1 to the letter; no new field | The page changes for the reader, who must know what a space is; [n] jumps between lists |
| B3. The API gives one list | Simplest answer | Breaks every client that reads `lists`; reverses §5.1 |

**DECIDED: B1.**

## 2. Where it went

05 §5.1 (`place`), §5.3 (the fields; the switch's new name) and §5.4 (the
declaration and the options); 07 §7.3 (`ask search`) and §7.4 (the relay, the
follow-up). Each says NOT YET BUILT until it is. The slice `history/lang=<l>` of a
legal collection keeps its name: it is a path in published snapshots. `/api/search`
stays as it is, for the clients that call it.

A2's con, answered in the text: every declaration of `versions` says "an EU act's
past versions". `GET /version` (07 §7.4) is another word and another thing.

## 3. What is left

1. The code: one function for the page and the API, then the options, the rename
   and the fields, each with its test. A test holds the four interfaces to one
   list of options.
2. The same questions are asked of the page's search before and after: the same
   results in the same order, or the switch does not happen.
