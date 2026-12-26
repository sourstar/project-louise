# The public API — DRAFT of the 07 §7.4 amendment, for the operator's review

*The operator, 2026-12-26: "yes, draft the docs/07 amendment". It carries out
the decisions of 2026-12-25 ([client-interfaces.md](client-interfaces.md)):
strict API only, the whole GUI in React replacing today's, the phone client in
React Native. The routes are those of [gui-api-audit.md](gui-api-audit.md).*

NOTHING IS APPLIED: docs/07 and the code stay as they are until the operator
has answered §1.

## 0. What changes, in five lines

1. 07 §7.4 says of the GUI's routes that "no client outside the node should
   rely on them". It says the opposite from now on: every route is public.
2. Each of the GUI's routes gets a public address under `/api` (§3).
3. A public route changes by a stated rule, so a phone app does not break
   silently.
4. An error has one shape. Today there are three.
5. A request made with the login cookie must show that it comes from Louise's
   own page.

Not here: the search options the API lacks, and the new name for the EU act's
`history`. They are 05's, with 07 §7.3's `--history`, in a draft of their own.

## 1. The operator's decisions

### A. How firm is the promise to other clients?

A phone app stays on the phone when the node is updated. What may change
under it?

| Choice | Pros | Cons |
|---|---|---|
| **A1. Additions any time; anything else raises a number the node states** (`api` in `/api/me`), and the app says "update me" | One set of routes; an old app fails with a clear message; almost nothing to build | An old app stops working until it is updated |
| A2. Versions side by side (`/api/v1`, `/api/v2`) | An old app keeps working | Two sets of routes to keep and test; every address changes now |
| A3. No promise (status quo) | Nothing to do | An old app breaks with no reason given |

**Recommended: A1.** The only clients are yours, and an update is cheap. With no
answer, A1 stays in the draft.

### B. A button and a command of the same name

`POST /api/hold/collection/lock` exists today: it is queued behind any command
already running (possibly a build of hours) and answers 202 with a job. The
Library's lock button answers at once, on another address.

| Choice | Pros | Cons |
|---|---|---|
| **B1. One address, answered at once (200)** | One name per act; buttons stay immediate; the same for scripts | A script of yours that waits for the 202 and its job must be changed: nine routes, marked † in §3 |
| B2. The buttons keep addresses of their own | No script changes | Two addresses for one act, which can drift apart as Ask's page and API did |
| B3. The buttons use the queued commands | Nothing to write | A click can wait hours, or for ever with the worker stopped |

**Recommended: B1.** With no answer, B1 stays in the draft.

### C. The old one-collection routes

`/api/status`, `/api/stats`, `/api/events`, `/api/scope`, `/api/discover`,
`/api/reset` and `/api/books…` date from one collection per node. All but
parts of `/api/status` speak of the default collection alone. No page calls
them; Help still describes four.

| Choice | Pros | Cons |
|---|---|---|
| **C1. Removed with the old GUI**, once the node's access log shows no caller | Nothing misleading in a public API | A forgotten script would break; the log is what guards against it |
| C2. Kept, marked old | Nothing can break | Public routes that answer for one collection only, to test for ever |

**Recommended: C1.** With no answer, C1 stays in the draft.

## 2. The text for 07 §7.4

### 2.1 Replaces the paragraph "**The web interface's own routes** (*added 2026-10-25*) …"

> **Every route is public** (*amended 2026-12-26*; operator, 2026-12-25:
> strict API only, for the whole GUI). The web interface is a client like any
> other: it calls the routes of this section and nothing else on the node, and
> whatever it can do, a script or the phone client can do the same way. The
> addresses of its pages (`/ask`, `/read/…`, `/library`, `/admin/…`) answer the
> application's shell and carry no data.
>
> **The names.** An act that is a command has the command's name (above). One
> that is not is named under the same tree. A collection is named by the
> `collection` key, in the query of a `GET` and in the body otherwise, never in
> the path; a raw or multipart body leaves it in the query.
>
> **At once, or queued.** An explicit route answers when the act is written
> (200), and the worker takes it up at its next round; sent a key that only its
> command knows, it is queued as that command. What signs, or outlives
> a request, is queued (202) and followed at `/api/jobs/<id>`. A command with
> no explicit route is queued as above. `/openapi.json` describes the explicit
> routes.
>
> **What may change.** A route, a key a request may leave out and a key of an
> answer may be ADDED at any time, and a client ignores the keys it does not
> know. Removing or renaming one, giving it another meaning, or requiring a new
> one is an amendment of this section and raises `api`, a whole number stated by
> `GET /api/me`, open to all. A client that finds a number above the one it was
> written for says that it needs an update.
>
> **Errors.** Every answer that is not a success is JSON with `detail`: the
> reason, in words a reader can be shown. 400 and 422, the request does not read
> (at 422 `detail` lists the keys); 401, no token, or one that does not admit
> the caller; 403, the licence is not acknowledged, or the header
> below is missing; 500, it failed; 404, not held, or hidden
> from this reader; 409, refused by a rule; 429 and 503, not now: ask again. A
> command's answer keeps `exit` and `message`, and an `ask` route's `exit` and
> `error`, beside it. `/v1/…` keeps OpenAI's shape.
>
> **A request made with the cookie** that is not a `GET` carries the header
> `X-Louise-Client: <name>`, or is refused (403). Another site's page cannot add
> a header without the node's permission, which it never gives. `SameSite=Lax`
> alone does not stop another service on the same host at another port: to a
> browser that is the same site. It is OWASP's custom-header defence. A bearer
> token or `X-Admin-Token` needs no such header.
>
> **Who.** Every route under `/api/ask/` is for a reader the node admits, and
> obeys what is hidden from them, the deposit and the licence, by its row of
> `app/reader_gives.toml`. `/api/login`, `/api/logout` and `/api/me` are open.
> The peers' messages under `/api/share/` keep their own rule. Every other `/api`
> route takes the admin token or an admin's.
>
> *Enforced: test — the application calls no route outside this section; every
> `/api` route is in one of these three groups; a cookie request without the
> header is refused.*

Then the tables of §3, then, unchanged in substance, what the paragraph said of
the three kept routes:

> `/api/control` (`node pause` / `resume`), `/api/search` (`ask search`) and
> `/api/verify` (T4 on demand, 03 §3.5) are kept for the clients that call them.

### 2.2 Replaces "**One route is not JSON, and it is the only one.**"

The sentence is already untrue: PDFs, speech and event streams came after it.

> **What is not JSON.** Bytes travel as bytes, never base64 inside JSON, and a
> stream as a stream. These routes, and no other:
>
> | route | answers |
> |---|---|
> | `/api/ask/figure` | an image, or its file (below) |
> | `/api/ask/pdf`, `/api/ask/pdf/<id>` | a PDF |
> | `/v1/audio/speech`, `/api/ask/voice/fillers/<id>` | audio |
> | `/api/ask/skill.md`, `/api/ask/skill.zip` | the agent skill |
> | `/api/hold/bundle/export/<job>` | the bundle, once its job has made it (JSON until then) |
> | `/api/ask/relay/<id>/events`, `/api/node/bandwidth/stream` | Server-Sent Events, each event's data JSON |
> | `/api/ask/translate/stream` | one JSON object per line |
> | `/v1/chat/completions` with `stream` | OpenAI's stream |
>
> Taken as raw bytes: a claims file and a bundle. Taken as multipart: audio clips.
>
> ```
> GET /api/ask/figure?collection=<id>&uid=<uid>&hash=<id>
> ```

What follows it on the figure stays, less "It is an exception to the rule above
and is written out so that nobody adds a second one by analogy".

### 2.3 Smaller places

| where in 07 | change |
|---|---|
| §7.4, "Built 2026-10-25": "EVERY `POST` is queued (202)" | "every `POST` with no explicit route is queued (202)" |
| §7.4: "not routed: … `user` (…; `/admin/api/users`)", the Users table, "Accounts" | `/admin/api/users…` → `/api/users…`, `/admin/api/guest` → `/api/guest` |
| §7.4: the Ask page's `/ask/…` routes | `/ask/…` → `/api/ask/…` |
| §7.3: `/admin/library/<name>/unfreeze`, `POST /admin/network/identity` | their new addresses (§3) |
| §7.4: "no multipart, which the platform's dependencies do not carry" | struck: they carry it since 2026-11-08; the claims file stays a raw body |
| "previous / now": `/admin/…`, `/api/search`, `/api/verify` | "`/admin/…`'s routes → §7.4's tables" |

## 3. The addresses

The old address answers too until the old GUI goes, then neither it nor the
template behind it stays. The old pages send no `X-Louise-Client`: the new
addresses ask for it from the start, the old ones never. **†**: a command route of that name exists, queued
today, and answers at once from then on (decision B).

### Reader

| new | today | what it does |
|---|---|---|
| `/api/ask/<rest>`, same method | `/ask/<rest>`: `relay`, `relay/<id>`, `relay/<id>/events`, `active`, `followups`, `suggest`, `translate`, `translate/stream`, `voice`, `voices`, `voice/name`, `voice/phrases`, `voice/heard`, `voice/fillers`, `voice/fillers/<id>`, `voice/fillers/used`, `voice/report`, `voice/timeline`, `voiceprint` | as today, but `relay`'s `result` event gives the hits as JSON, not HTML |
| `POST /api/ask/pdf` (exists) | `POST /ask/pdf` | one body: the page's `mode`, `results` and `reranked_from` are added to it |
| `GET /api/ask/options` | `GET /ask` | what the page offers: collections, annotations, languages, limits, voice |
| `GET /api/ask/document?collection=&id=` | `GET /read/<c>/<id>` | the text, its highlights, footnotes, plates and credits |
| `GET /api/ask/document/screen` | `GET /read/<c>/<id>/screen` | its first screen, to translate ahead |
| `GET /api/ask/library` | `GET /library` | the reader's Library |
| `GET /api/ask/connect` | `GET /connect` | how to reach the node, with the caller's own token |
| `GET /api/ask/skill.md`, `skill.zip` | `/connect/louise-skill.md`, `.zip` | the agent skill |
| `POST /api/login`, `POST /api/logout` | `POST /login`, `POST /admin/login`, `POST /logout` | one login: it takes the admin token too |
| `GET /api/me` (exists) | | gains `api` |

### Library and Archive (admin)

| new | today, under `/admin/library/<name>/` | what it does |
|---|---|---|
| `GET /api/hold/collection/cards[?collection=]` | `GET /admin/library`, `GET /admin/archive` | every card, or one |
| `POST /api/hold/config/apply` † `{collection, set: {key: value}}` | `embed-mode`, `embed-slices`, `embed-kinds`, `embed-select`, `share`, `hidden`, `title`, `method` | writes the file's keys; `null` takes one out. A list of `KEY=VALUE` is still taken |
| `POST /api/hold/collection/lock` †, `unlock` † | `lock` | |
| `POST /api/hold/collection/state` † `{collection, state, apply}` | `state/plan`, `state` | without `apply`, the plan, as the command does |
| `POST /api/hold/collection/ask-again` † | `ask-again` | |
| `GET /api/hold/collection/terms` | `terms` | the terms to read, and their hash |
| `POST /api/hold/collection/ack` † `{collection, terms_sha256}` | `ack` | of the text read, by its hash. With the command's `yes`, `web_sources` or `origin_unchecked`: queued, as today |
| `POST /api/node/resume` †, `/api/node/unfreeze` † | `resume`, `unfreeze` | |
| `POST /api/hold/collection/grow/plan`, `grow/run`, `grow/read` | the same | |
| `POST /api/hold/collection/discover`, `reset` | the same | look at the corpus again; clear a stage |
| `POST /api/hold/collection/remove` `{collection, mode}` | `remove` | `retire` or `forget` |
| `POST /api/hold/bundle/export`, `GET …/export/<job>`, `POST /api/hold/bundle/import` | `bundle/export`, `bundle/export/<job>`, `bundle/import` | |

### Network, System, Users (admin)

| new | today | what it does |
|---|---|---|
| `GET /api/node/bandwidth/stream`, `POST /api/node/bandwidth/override` | `/admin/network/bandwidth/…` | |
| `GET /api/share/seeding/show?collection=` | `/admin/network/seeding/members` | one collection's torrents |
| `GET /api/node/identity/show`, `POST /api/node/identity/set` † | `/admin/network/identity` | |
| `GET /api/node/show` (exists) | `GET /admin/system` | gains the settings in force, health, refusals, the boot report and pins |
| `GET /api/node/log`, `GET /api/node/cards` | `/admin/system/log`, `/admin/system/gpu` | the log; the cards, their models and memory |
| `POST /api/node/models/set`, `/api/node/modes/set`, `/api/node/pins/clear` | `/admin/system/models`, `/modes`, `/pins/clear-failures` | JSON in and out, where a form was |
| `GET /api/users` | `GET /admin/users`, `GET /admin/api/users` | gains the collections, annotations and voices to choose from |
| `/api/users…`, `/api/guest`, same methods | `/admin/api/users…`, `/admin/api/guest` | |

### Not carried over

`POST /ask/query` (the relay does it), `/admin/library/new/preview` and `new/create`
(dead), `/admin/system/mode` (`/api/mode` does it), and §1 C's routes.
Shells with no data: `/help`, `/login`, `/admin/login`, `/admin/network`.

## 4. After the yes

1. §2 and §3 go into 07, dated, and this note says so.
2. 05's draft: the search options and the `history` rename.
3. Then the debug log, the routes, and the GUI, in client-interfaces.md's order.
