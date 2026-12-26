# The public API — the 07 §7.4 amendment, APPLIED to docs/07 2026-12-26

*The operator, 2026-12-26: "yes, draft the docs/07 amendment". It carries out
the decisions of 2026-12-25 ([client-interfaces.md](client-interfaces.md)):
strict API only, the whole GUI in React replacing today's, the phone client in
React Native. The routes are those of [gui-api-audit.md](gui-api-audit.md).*

DECIDED (operator, 2026-12-26, verbatim: "A2,B1,C1"). Written into docs/07; NO
ROUTE IS BUILT.

## 0. What changes, in five lines

1. 07 §7.4 says of the GUI's routes that "no client outside the node should
   rely on them". It says the opposite from now on: every route is public.
2. Each of the GUI's routes gets a public address under `/api/v1`.
3. Once in production, a change that would break a client opens a new version
   beside the old one; until then `/api/v1` is changed in place.
4. An error has one shape. Today there are three.
5. A request made with the login cookie must show that it comes from Louise's
   own page.

Not here: the search options the API lacks, and the new name for the EU act's
`history`. They are 05's, with 07 §7.3's `--history`, in a draft of their own.

## 1. The operator's decisions (2026-12-26: A2, B1, C1)

### A. How firm is the promise to other clients?

A phone app stays on the phone when the node is updated. What may change
under it?

| Choice | Pros | Cons |
|---|---|---|
| A1. Additions any time; anything else raises a number the node states (`api` in `/api/me`), and the app says "update me" | One set of routes; an old app fails with a clear message; almost nothing to build | An old app stops working until it is updated |
| **A2. Versions side by side** (`/api/v1`, `/api/v2`) | An old app keeps working | Two sets of routes to keep and test; every address changes now |
| A3. No promise (status quo) | Nothing to do | An old app breaks with no reason given |

**DECIDED: A2** (the draft had recommended A1), **from production on**. Until
then `/api/v1` alone, changed in place (operator, 2026-12-26, verbatim: "This is
a development system keep /api/v1/ until we switch to production").

### B. A button and a command of the same name

`POST /api/hold/collection/lock` exists today: it is queued behind any command
already running (possibly a build of hours) and answers 202 with a job. The
Library's lock button answers at once, on another address.

| Choice | Pros | Cons |
|---|---|---|
| **B1. One address, answered at once (200)** | One name per act; buttons stay immediate; the same for scripts | A script of yours that waits for the 202 and its job must be changed: nine routes, marked † in 07 §7.4 |
| B2. The buttons keep addresses of their own | No script changes | Two addresses for one act, which can drift apart as Ask's page and API did |
| B3. The buttons use the queued commands | Nothing to write | A click can wait hours, or for ever with the worker stopped |

**DECIDED: B1.**

### C. The old one-collection routes

`/api/status`, `/api/stats`, `/api/events`, `/api/scope`, `/api/discover`,
`/api/reset` and `/api/books…` date from one collection per node. All but
parts of `/api/status` speak of the default collection alone. No page calls
them; Help still describes four.

| Choice | Pros | Cons |
|---|---|---|
| **C1. Removed with the old GUI**, once the node's access log shows no caller | Nothing misleading in a public API | A forgotten script would break; the log is what guards against it |
| C2. Kept, marked old | Nothing can break | Public routes that answer for one collection only, to test for ever |

**DECIDED: C1.**

## 2. Where it went

The text and the tables of addresses are in 07 §7.4 since 2026-12-26 ("Every
route is public", "What is not JSON") and are not repeated here.

What A2 fixed beyond the draft, so that it can be kept:

- every GUI route is `/api/v1/…`; `/api/versions` lists what the node answers;
- a new version answers every route, so a client uses one version throughout;
- commands with no explicit route are outside the promise, in production too:
  they follow the command line, which old clients would otherwise freeze;
- clients that are not the GUI's kind keep their unversioned addresses: OpenAI's,
  MCP, LocalAGI, the peers, cron's `/api/mode`, and `/api/control`, `/api/search`,
  `/api/verify`.

A2 also softens B1's cost: the nine queued routes keep answering 202 at their old
addresses until the old GUI goes.

## 3. What is left

1. 05's draft: the search options the API lacks and the `history` rename.
2. Then the debug log, the routes, and the GUI, in client-interfaces.md's order.
   The addresses written elsewhere in 05 and 07 change with each route.
