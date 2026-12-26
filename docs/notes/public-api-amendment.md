# The public API — the 07 §7.4 amendment, APPLIED to docs/07 2026-12-26

*The operator, 2026-12-26: "yes, draft the docs/07 amendment". It carries out
the decisions of 2026-12-25 ([client-interfaces.md](client-interfaces.md)):
strict API only, the whole GUI in React replacing today's, the phone client in
React Native. The routes are those of [gui-api-audit.md](gui-api-audit.md).*

DECIDED (operator, 2026-12-26, verbatim: "A2,B1,C1"; then, of A, "Use the same
LocalAI 's approach"). Written into docs/07.
THE ROUTES ARE BUILT (2026-12-26: app/surfaces/web.py for the reader,
app/surfaces/admin_api.py for the admin); the new web interface is not.

## 0. What changes, in five lines

1. 07 §7.4 says of the GUI's routes that "no client outside the node should
   rely on them". It says the opposite from now on: every route is public.
2. Each of the GUI's routes gets a public address under `/api`.
3. No version in the address: a route is changed in place, and an address that
   goes says for one release what replaces it.
4. An error has one shape. Today there are three.
5. A request made with the login cookie must show that it comes from Louise's
   own page.

Not here: the search options the API lacks, and the new name for the EU act's
`history`. They are 05's: [search-options-amendment.md](search-options-amendment.md).

## 1. The operator's decisions (2026-12-26: LocalAI's approach, B1, C1)

### A. How firm is the promise to other clients?

A phone app stays on the phone when the node is updated. What may change
under it?

| Choice | Pros | Cons |
|---|---|---|
| A1. Additions any time; anything else raises a number the node states (`api` in `/api/me`), and the app says "update me" | One set of routes; an old app fails with a clear message; almost nothing to build | An old app stops working until it is updated |
| A2. Versions side by side (`/api/v1`, `/api/v2`) | An old app keeps working | Two sets of routes to keep and test; every address changes now |
| A3. No promise (status quo) | Nothing to do | An old app breaks with no reason given |

**DECIDED, in three steps the same day:** A2; then `/api/v1` alone until
production; then, **in force**, verbatim: "Use the same LocalAI 's approach".
LocalAI's own source (master, read 2026-12-26, `core/http/routes/`): `/api/…`
carries no version; `/v1/…` is OpenAI's and Anthropic's address, not its own
version; `GET /version` states the program's; a route that goes answers 410 Gone
for one release and points at its replacement (`ui_api.go`).

| | Pros | Cons |
|---|---|---|
| LocalAI's approach | One set of routes, short addresses, nothing already under `/api` moves | A phone app not updated breaks at a change; a version added later leaves today's routes without a number |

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

Commands with no explicit route follow the command line, so the GUI and the
phone client do not call them. The nine routes marked † change from 202 to 200
each on the day its explicit route is built: the scripts that wait for the job
change that day.

## 3. What is left

1. 05: the search options the API lacks and the `history` rename: DONE
   2026-12-26, [search-options-amendment.md](search-options-amendment.md).
2. The debug log and the routes are BUILT (2026-12-26). Then the GUI, in client-interfaces.md's order.
   The addresses written elsewhere in 05 and 07 change with each route.
