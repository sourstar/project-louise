# What the web GUI does, and whether the API offers it

AUDIT (2026-12-25, operator: "yes, start with the audit"), read from the code
at 7f0d407e; nothing run on the node. The counts are of that commit; §4's first defect is fixed since. It is the first step of
`client-interfaces.md`: the whole GUI in React, a strict client of the API.

## 1. The finding

**Most actions already speak JSON; they are on page addresses.** Of the 92
routes `app/surfaces/web.py` declares:

| Class | Routes | What it takes |
|---|---:|---|
| **MOVE** — takes and gives JSON (or a file, a stream) already | 68 | a public address under `/api`; the function behind it stays |
| **DATA** — an HTML page or fragment whose data no route gives as JSON | 10 | a JSON route over the same functions |
| **FORM** — an HTML form answered by a redirect | 3 | a JSON body and answer |
| **HTML INSIDE** — the question's event stream, whose `result` event carries rendered HTML | 1 | the hits as JSON in the event |
| **SHELL** — a page with no data of its own | 4 | the React app |
| **REPLACE** — dead, a duplicate, or broken | 5 | §4 |
| **ALREADY PUBLIC** — `/api/me` | 1 | nothing |

This corrects client-interfaces.md §2 as first written ("most of their
actions are page routes, not `/api/*`"): true of the address, not of the work.

**The command routes are not the shortcut they look like.** Every command of
the tree is already a route (`app/surfaces/api_commands.py`; 07 §7.4), so
`POST /api/hold/config/apply`, `/api/hold/collection/lock` or
`/api/node/resume` do on paper what a Library button does. But:

- every `POST` is a job for ONE worker thread, one at a time, looked for once
  a second: a rename would wait behind a records build of hours, and for ever
  while the worker is stopped. The buttons answer at once today;
- every `GET` starts a Python process: 0.41–0.46 s for `hold collection list`
  on an EMPTY root in this container (3 runs). Not measured on the node;
- only `show` and `list` are `GET`: reading `node pins`, `node health` or
  `share offer` is a queued job.

**Recommended:** the GUI's routes are explicit ones calling the functions the
page routes call now, named by the command tree where a command exists. 07
§7.4 already lets an explicit route answer before the generic one
(`/api/share/fetch`). Pro: one name per act, buttons stay immediate. Con: a
script that uses the generic route of the same name would get 200 and the
result instead of 202 and a job; each such change is named in 07 when made.

## 2. By page

Role: **R** any reader the node admits, **A** admin. "Command" is the
equivalent in the tree, queued as above. Paths under `/library`, `/network`
and `/system` are `/admin/…` unless marked R.

### Ask and the reader (R)

| What it does | Route today | Class | Notes |
|---|---|---|---|
| Opens with its choices | `GET /ask` | DATA | collections, annotations, result languages, limits and defaults, voice offered, wake name, speaker offered |
| Asks, listens, resumes, aborts | `/ask/relay` POST; `/{id}` GET, DELETE | MOVE | `/api/ask/search` has no job, no resume and no abort |
| Its events | `/ask/relay/{id}/events` | HTML INSIDE | `_ask_results.html` (337 lines) becomes React |
| Says someone is typing or speaking | `POST /ask/active` | MOVE | stands corpus work aside, loads the translator |
| Follow-ups: the setting, the suggestions | `/ask/followups` GET, POST; `/ask/suggest` | MOVE | |
| Translates | `/ask/translate`, `/ask/translate/stream` | MOVE | |
| Saves the PDF | `POST /ask/pdf` | MOVE | `/api/ask/pdf` takes an answer and its references; it lacks the page's `mode`, `results`, `reranked_from`: one body, not two |
| Voice: what is offered, the voices, the choice, the name | `/ask/voice` GET, POST; `/ask/voices`; `/ask/voice/name` GET, POST; `/ask/voice/phrases` | MOVE | |
| Hands-free and the phrases that cover the wait | `/ask/voice/heard`; `/ask/voice/fillers` GET, POST, `/{id}`, `/used` | MOVE | audio and multipart |
| Voice telemetry | `/ask/voice/report`, `/ask/voice/timeline` | MOVE | the debug mode's log may take their place |
| Voiceprint | `/ask/voiceprint` GET, POST, DELETE | MOVE | the reader's own account only |
| Speaks, transcribes, shows a figure | `/v1/audio/*`, `/api/ask/figure` | public already | |
| Reads a document | `GET /read/{c}/{id}` | DATA | text, highlights, footnotes, plates, attribution; the licence gate goes with it (invariant 9) |
| Its first screen, to translate ahead | `GET /read/{c}/{id}/screen` | MOVE | |

The search options the API lacks, and `history`'s two meanings:
client-interfaces.md §2.

### Library and Archive

| What it does | Route today | Class | Command |
|---|---|---|---|
| Shows the cards | `/library` (A), `/library` (R), `/archive` | DATA | `hold collection show --card` gives ONE card as JSON; the page builds all: shelves, annotations, references, offered, locked, refused |
| Embed mode, share, hide, title, method, embed slices / kinds / select | `/library/{n}/…`, 8 routes | MOVE | `hold config apply --set` |
| Lock; shelf, box and back, with its plan | `/lock`; `/state/plan`, `/state` | MOVE | `hold collection lock`, `unlock`, `state`; no command gives the plan |
| Resume, unfreeze, ask the origin again | `/resume`, `/unfreeze`, `/ask-again` | MOVE | `node resume`, `node unfreeze`, `hold collection ask-again` |
| Grow: the plan | `/grow/plan` | MOVE | `hold records fetch --dry-run` |
| Grow: declare it | `/grow/run`, `/grow/read` | MOVE | `slices` through `--set`; none sets `profile` or `extras` |
| Rescan; clear a stage | `/discover`, `/reset` | MOVE | **none**; `/api/discover` and `/api/reset` act on the default collection only |
| Remove: forget, or retire | `/remove` | MOVE | `hold collection forget`; **none** retires |
| Reads the terms, acknowledges them | `/terms`; `/ack` | MOVE (`/ack` was REPLACE; fixed, §4) | `hold collection ack` |
| Bundle out, its download, bundle in | `/bundle/export`, `/{job}`, `/bundle/import` | MOVE | none with an upload |
| Create, create annotations, update claims, take an offer, follow a job, run mode | `/api/hold/…`, `/api/share/fetch`, `/api/encoders/suggest`, `/api/jobs/{id}`, `/api/control` | public already | |

After an action the Library reloads the whole page (26 reloads in
`library.html`). One card as JSON lets the new GUI refresh only that card.

### Network, System, Users (A)

| What it does | Route today | Class | Command |
|---|---|---|---|
| Live rates and seeding | `/network/bandwidth/stream` | MOVE | none |
| One collection's torrents | `/network/seeding/members` | MOVE | none |
| Bandwidth override | `/network/bandwidth/override` | MOVE | none |
| Identity to origins | `/network/identity` GET, POST | MOVE | `node identity show`, `set`, `reset` |
| Network's page itself | `/network` | SHELL | |
| System: settings in force, health, refusals, boot report, pins | `/system` | DATA | `/api/node/show` gives a part |
| The node's log | `/system/log` | DATA | `/api/events` reads the default collection's only |
| Cards, models, memory | `/system/gpu` | DATA | none |
| Sets the models | `/system/models` | FORM | `node speech set` for speech; none for chat and translation |
| Sets what each mode means | `/system/modes` | FORM | none |
| Clears pin failures | `/system/pins/clear-failures` | FORM | none |
| Switches the mode | `/system/mode` | REPLACE | `/api/mode` does it already |
| Users: page data | `/users` | DATA | collections and annotations with their ids, every voice, the guest's lists |
| Users: list, add, change, guest, new token, revoke, remove | `/api/users…`, `/api/guest`, 7 routes | MOVE | `louise user …`, not routed on purpose (invariant 8) |

### Login, Connect, Help

| What it does | Route today | Class | Notes |
|---|---|---|---|
| Login, admin login, logout | `/login`, `/admin/login`, `/logout` POST | MOVE | one login is enough: `/login` takes the admin token too |
| Their pages; Help | GET | SHELL | Help is 1,217 lines of text, open before login |
| Connect | `/connect` | DATA | the reader's own token: the cookie is `httponly`, so React cannot read it. `/v1/models` and the browser give the rest |
| The skill's files | `/connect/louise-skill.md`, `.zip` | MOVE | |

## 3. What holds for every new route

- **Login already works for the API.** `auth.tokens_of` reads the cookies on
  every route, `/api` included, and today's pages rely on it. Both cookies are
  `SameSite=Lax`; there is no CSRF token.
- **Who may see what must follow the route.** `auth.READER_PATHS` gates readers
  by path: a new reader route outside `/api/ask/` and the paths listed there is
  OPEN until it is added.
- **Every reader route needs its row** in `app/reader_gives.toml`
  (hidden, deposit, terms; tests/test_reader_gives.py refuses one without).
- **07 §7.4 says the opposite of the decision** and is amended before the code:
  the web interface's routes are "the pages' clients", and "no client outside
  the node should rely on them".

## 4. Found on the way

1. **DEFECT, FIXED in the code 2026-12-25 (operator: "yes, fix the licence
   button"): the Library's "acknowledge license…" could never succeed.** Its
   route always answered 400 and named the command line. The button and
   `hold collection ack` now record through one function (app/hold/ack.py).
   The page shows every terms text whole (it cut them at 8,000 characters, and
   showed one of a step-sister's two) and sends back the hash of what it
   showed; another text is refused. An annotations card, which said "ack
   needed" and offered nothing, has the button too. tests/test_library_ack.py.
2. **Dead:** `/admin/library/new/create` (always 410) and
   `/admin/library/new/preview`: no page calls either.
3. **`/ask/query`** (HTML): the page uses the relay instead, and no script in
   `tools/` or `deploy/` calls it (corrected 2026-12-26: this said four did;
   they name modules such as `app/ask/query_trace.py`).
4. **Default collection only, and called by no page:** `/api/status`,
   `/api/stats`, `/api/events`, `/api/scope`, `/api/discover`, `/api/reset`,
   `/api/books…`. Relics of one collection per node. Whether something on the
   node calls them was not checked.
5. **Tests:** 89 test files name a page address and 21 are browser tests. They
   move with their page; none is dropped before its React equivalent passes.

## 5. The order this gives

1. Amend 07 §7.4: DONE 2026-12-26, under `/api/v1`,
   [public-api-amendment.md](public-api-amendment.md); then 05, for the search
   options and the `history` rename.
2. MOVE and FORM: the routes get their `/api` names. The old names answer
   too until the old GUI goes, so today's pages keep working.
3. DATA, a page at a time, each from the functions its page calls now:
   Network (needs nothing new), Users, Archive, Library, System, the reader,
   Ask last.
4. The parity test: the React app calls nothing outside the public API.
