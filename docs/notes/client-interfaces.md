# The clients of Louise: API only, the web GUI, the debug tab, the car

DESIGN (2026-12-21, the operator's questions in the architecture session).
Nothing here is built. **Planned (operator, 2026-12-21): "After Christmas we
design the API only approach, the new web GUI, and the Android app."** The
phone client is Android first: of §6, Android Auto and Android's background
location apply; CarPlay waits. The decisions the operator has taken are marked; the
rest are proposals with their pros and cons; the operator's answers
(2026-12-25) are in §7.

## 1. The rule asked for

The operator, in order:

1. "In general, any kind of query that can be made in the ask tab shall be
   achievable through the interfaces. It actually would be better to
   implement the functionalities of that page through the api only."
2. "I am more prone towards the strict API only: it shows performance
   issues that a client has and a direct interface does not. It also serves
   as a template for developers; a debug flag shall be added to each profile
   (checkable by admins) for a "debug" mode adding a tab with the full log
   of the interface, enable flag, and delete/download buttons."
3. "Check my design note for an app integrated with gps and maps for
   interactive storytelling; which interface would be more future proof?",
   "also in the perspective of offloading part of the processing on the
   mobile phone".

**DECIDED (operator, 2026-12-25: "1 decided", answering §7's question 1):
STRICT API ONLY.** **It is the WHOLE GUI**
(operator, 2026-12-25, verbatim: "It is not the ask page only to be made in
react, it is the whole gui. It replaced the existing GUI."): every page
becomes a client of the API, in React, and the new GUI replaces today's
server-rendered one. What §2 and §4 say of the Ask page was written before
that and holds for each page.

The Ask page is a client of the public HTTP API like any other: it calls
nothing else on the node. Every query the page can make, any client can
make the same way.

## 2. What exists, and how the page and the API drifted

Read from fde405ce.

| Piece | Where |
|---|---|
| `ask`'s verbs over HTTP: search, chat, pdf, lookup, traverse, facets, figure, MCP | `app/ask/api.py` (`/api/ask/*`) |
| OpenAI-style answer, speech, transcription | `/v1/chat/completions`, `/v1/audio/speech`, `/v1/audio/transcriptions` (`app/surfaces/api.py`) |
| Users, roles (user / admin), per-user profile (hidden collections and annotations, voices), the admin's users tab and API | `app/ask/users.py`, `/users`, `/api/users` |
| The admin's question trace: timings by stage, CPU / RAM / GPU samples, models loaded and used, one JSON line a question | `app/ask/query_trace.py`, `state/query-traces/<day>.jsonl` |
| A search stopped when its client goes | `app/ask/cancel.py` (works on any route) |
| Resumable jobs with an event stream | `/ask/relay` (the page only) |

**The page does not call the API.** `/ask/query` (`app/surfaces/web.py`)
runs its own search (`_ask_searched`: `query_service.run_search`, then its
own annotations, figures, plates, pictures, EU-act history, origin links and
query log), while `/api/ask/search` runs `app/ask/results.search`. The
page's own comments say "as the API path gives it": the same work written
twice, and the two have drifted:

- **On the page, not in the API search:** Quality / Speed (`speed`), the
  Quick text search (`quick`), `mode`, "show results in" (`show_in`), the
  follow-up searched standing alone after the conversation (`history`).
- **In the API, not on the page:** `space`, `filters`, `as_of`,
  `freshness`, `translate`; the EU act's past as an explicit flag (the page
  decides it from the question's words).
- **One name, two meanings:** `history` is the conversation on the page,
  the EU act's past versions in the API.
- **Page-only routes, no API at all:** the relay jobs and their events,
  follow-up suggestions and their searches ahead (`/ask/followups`,
  `/ask/suggest`), translation and its stream (`/ask/translate`), the voice
  routes (`/ask/voice/*`: fillers, timeline, name, phrases, heard,
  voiceprint), the reader's screen view (`/read/{c}/{b}/screen`).

**The other pages** (counted 2026-12-25 at 7f0d407e): `app/surfaces/web.py`
declares 92 routes; 21 templates, 6,217 lines. Beside Ask and the reader:
Library (its create, grow, embed, share, lock and state actions), Archive,
Network, System, Users, Connect, Help, the login pages. AUDITED 2026-12-25,
route by route: [gui-api-audit.md](gui-api-audit.md). 68 of the 92 already
speak JSON on page addresses, and 14 need a JSON answer they do not have.

## 3. How the others do it

| | LocalAI (source read here, v5.2.x) | Open WebUI |
|---|---|---|
| The page | React 19 SPA (Vite), embedded in the Go binary (`core/http/app.go`: `//go:embed react-ui/dist/*`) | SvelteKit SPA served by the Python (FastAPI) server |
| What it calls | The server's own HTTP API only: `/api/...` (chats, nodes, collections, models, users) and `/v1/chat/completions` | Its own `/api/v1/...` and `/api/chat/completions`; the docs: an API key "lets external code call the same endpoints the web UI uses" |
| Who is calling | The page: a session cookie (`credentials: 'include'`) with CSRF protection (`auth/csrf_test.go`); clients: API keys | Personal API keys (`Authorization`), restrictable to listed endpoints |
| History | htmx + Alpine (2.15) → Alpine and vanilla JS (3.7) → React (4.0, March 2026); bundle cut 3.48× (4.8); redesigned again (4.12) | — |
| A per-user debug log | none found | none known |

Both are strict API only. The mainstream front end is React (~45 % of
developers, Stack Overflow 2025; Next.js ~20 %), also the most complained
about (admiration 62 → 52 %); framework usage barely moved in 2025 (State of
JS 2025), where htmx's trend is slightly negative.

## 4. The GUI as an API client

| Approach | Pros | Cons |
|---|---|---|
| **LocalAI: React SPA on its API** | The mainstream; richest interactions; the page meets every client's costs; one binary | A second codebase and toolchain (~30 runtime npm packages); heavy bundles; ~590 component files and ~15 Playwright configurations to keep; redesign churn; no debug log |
| **Open WebUI: Svelte SPA on its API** | The same, lighter bundles; "the same endpoints the web UI uses" is its developer story | A second codebase; Svelte's usage declining (State of JS 2025); no debug log |
| **Proposed, not taken: htmx + Nunjucks on Louise's API** (htmx's `client-side-templates` extension; Nunjucks is a JavaScript port of Jinja) | Strict API only, as asked; today's Jinja templates move mostly as they are (look and tests kept); one small library, no build step; Python stays the one real codebase; the debug tab (§5) gives developers more than either; a parity test keeps the page on the public API | A new dependency (Nunjucks) — the operator's yes; Python-only filters rewritten in JS; Nunjucks is close to Jinja, not identical; less rich than React for heavy interactions (Ask is mostly lists) |
| **Status quo** | Works; nothing to build | Hides the client's costs; already drifted (§2); no template for developers |

**DECIDED (operator, 2026-12-25): REACT, for the whole GUI (§1)**, an SPA on Louise's API, as LocalAI
does; the note had recommended htmx + Nunjucks. Accepted with it: a second
codebase and its toolchain, and every page rewritten rather than its Jinja
templates moved. Gained beyond the table: the phone client is React Native
(§6), so the two can share a language and an API client.

**What strict API only needs, missing today:**

| Piece | Size |
|---|---|
| One function per verb, both paths calling it: the page's search options in the API (Speed, Quick, mode, show-in, the conversation's follow-up) and the `history` clash renamed — a wire change, APPROVED (operator, 2026-12-25); the EU act's flag is the one proposed for renaming, `history` staying the conversation | small |
| API routes for the page-only features: relay jobs and their events, follow-ups and searches ahead, translation and its stream, the voice routes, the reader's view | medium |
| CSRF protection: the API already accepts the page's cookie beside tokens (gui-api-audit.md §3) | small |
| API routes for the other pages' reads and actions (§2, "The other pages"), each with the role it needs (user / admin) | large; the audit says how large |
| Every page rendering the API's JSON in the browser: React (decided above) | large: the whole GUI rewritten, the old templates and page routes then deleted (the saved PDF's templates stay: the server makes the PDF) |
| A test that fails when the page calls a route outside the public API (as `tests/test_commands_in_spec.py` does for the CLI) | small |

## 5. The debug mode

BUILT 2026-12-26 (`app/ask/debug_log.py`, `static/debug.js`, the Debug page; 07 §7.4), as below, before the new
interface: it records today's pages too. Two things it settles:

- An answer's CONTENT is not kept, only its status, size and times, and the reason of an error: the log says what
  things cost, and a copyrighted passage or a token shown once has no business in it.
- `Server-Timing` joins the browser's times to the node's, but a browser gives it to a page over HTTPS alone. Over
  plain HTTP they join by the address and the nearest time (within 5 s), so two identical requests in that time may swap theirs.

What it costs a request (median of 2,000, the test image's CPU, 2026-12-26): 0.03 ms where nobody records, 0.24 ms
where this reader does; the line is written by another thread.

- **The flag:** `debug` on each user's profile (`app/ask/users.py`),
  set by an admin (the users tab and `/api/users`), never by the user.
- **The log:** per user, every request the interface makes and its answer:
  the route, the body, the status, the size, the server's timings (the
  trace's stages where the call has one) and the browser's own (send, first
  byte, last byte, render: the Resource Timing and User Timing APIs). Tokens
  and cookies never written (invariant 8); a cap on its size; kept under
  `state/`, the user's own.
- **The tab:** shown only to a user with the flag: the log, an enable
  switch (recording on or off), Download (JSON lines) and Delete.
- **Order:** built first, so the page's costs are measured before the
  switch to the API and after it, on the same questions.

## 6. The car: GPS, maps and interactive storytelling

The design is "The guide in the car" (`docs/notes/wikidata-plugins.md`):
the guide tells the history and geography of the places around, by voice,
recognises its listeners, remembers what each was told per QID. Its
components table has the **in-car app — GPS + microphone, WebRTC — to
write**. Today the car is served by the Ask page in a phone's browser
(`docs/notes/hands-free-voice.md`).

**The phone side cannot be a web page.** On iOS, WebKit does not keep a web
app running with the screen off (WebKit bug 193946, open for years);
location is reported unavailable once the screen locks or another app is in
front (W3C geolocation threads, 2025); a web page cannot appear on CarPlay
or Android Auto. The guide needs GPS and the microphone with the screen
locked, its audio routed by the app, and the car's screen.

**The server side is the same whatever the phone runs: the API only.** The
car app is one more client of it; with §5, its costs show as the page's do.

| Phone client | Pros | Cons | On-device processing |
|---|---|---|---|
| **Web page / PWA** | Reuses the page; nothing to install | No GPS or microphone with the screen locked on iOS; no CarPlay / Android Auto; the browser decides the audio route | transformers.js / WebGPU: small models, stopped in the background |
| **Capacitor** (the web page in a native shell) | Reuses the htmx page; native plugins (background location) | The UI is still a web view; car screens only through native code; plugins of uneven quality | through native plugins; thinner |
| **React Native (Expo)** — DECIDED (operator, 2026-12-25) | Background location (expo-location + task manager; Transistor's library for production, paid); MapLibre React Native; CarPlay and Android Auto libraries (react-native-carplay, @iternio/react-native-auto-play); the largest community | A second codebase (TypeScript); react-native-carplay does not work under Expo's managed workflow; car screens are fixed templates (the car makers' rule) | **The strongest:** llama.rn and whisper.rn (llama.cpp and whisper.cpp, the node's own engines), react-native-executorch, ONNX Runtime |
| **Flutter** | maplibre_gl; good performance; one codebase for both phones | Dart, a third language; car packages thinner (HERE: Flutter has no direct CarPlay / Android Auto support; flutter_carplay, mt_carplay) | llama.cpp and whisper bindings; fewer |
| **Native (Swift + Kotlin)** | The best car, audio and background control | Two codebases | Core ML / LiteRT: the best per device, twice |

**What moves onto the phone:**

- **Moves well:**
  - VAD, wake word and speech to text: the car's audio never leaves the car
    (`hands-free-voice.md`'s cost: every utterance near the phone goes to
    the node);
  - the voiceprint's identification, kept on the device (biometric data,
    GDPR);
  - the filler clips and reading the answer aloud;
  - ranking nearby QIDs (P625) by distance and heading, from GPS against a
    downloaded area;
  - offline map tiles.
- **Stays on the node:**
  - search and answers;
  - query embeddings: a vector made on a phone is another engine's and
    would have to pass the space's calibration gate like any peer's
    (invariants 1 and 12), and Nemotron is too large for a phone anyway;
  - the listener memory, what was told to whom and at which level.

React Native wins on both counts because llama.rn and whisper.rn wrap the
engines the node already runs: the same models on the phone and on the
node.

## 7. The operator's questions, all answered 2026-12-25

1. ~~Strict API only: decided, or the lean only?~~ DECIDED, strict API only
   (operator, 2026-12-25; §1).
2. ~~Nunjucks for the page's rendering in the browser?~~ DECIDED: React, for
   the whole GUI, replacing today's (§1, §4).
3. ~~The `history` rename and the page's options in the API, a wire change?~~
   DECIDED: "Add the options, rename one history" (§4). The new name is
   `versions` (2026-12-26, [search-options-amendment.md](search-options-amendment.md)); it
   reaches the API, the MCP tool (`louise_search`), the CLI's `--history`
   and the answer's `history` field (05 §5.3).
4. ~~The car client: React Native, Flutter, or native?~~ DECIDED: React
   Native (§6).

## 8. The React interface: what is built (2026-12-26)

`gui/`, beside the old pages under `/app/` (07 §7.4). Every page is built: Ask,
the document reader, Library, Archive, Network, System, Users, Connect, Debug,
Help, login. To come: the switch, with the same questions timed on both before
the old pages go.

- **Where things are.** `src/api.ts` is the only file that asks the node.
  `ask/session.ts` holds the question, from its asking to its answer;
  `ask/relay.ts` its connection; `ask/translator.ts` the order of translation;
  the rest draws.
- **The other pages** are each a folder (`library/`, `network/`, `system/`,
  `users/`, `connect/`, `debug/`, `help/`), loaded when opened: Ask carries none
  of them. `types.ts` beside a page says what it reads of the API's answers.
  `shell/ui.tsx` has what they share: a value shown changed at once and put back
  if refused, a table that becomes cards on a phone, a closed drawer;
  `shell/modal.tsx` the question asked before work is discarded.
- **Help** is prose in `help/sections.tsx`, taken word for word from the old
  page by a script; it is edited there now, and in both until the old one goes.
- **Not written again:** the voice, the voiceprint and the debug log's scripts,
  the colours and the logo are the old pages' own files (`app/static`), taken
  by the build. The voice's scripts find their elements by id: `AskPage.tsx`,
  `Settings.tsx` and `AnswerPane.tsx` draw those once and never take them away.
- **Packages:** React, react-markdown (with GFM and line breaks) in the page;
  Vite and TypeScript to build it. Exact versions, checksums in the lockfile.
- **To work on it:** `npm ci && npm run build` in `gui/`, or `npm run dev` with
  `LOUISE_NODE=<address>` for a page that changes as it is edited.

## 9. The phone app: what is built (2026-12-26)

`phone/`: React Native 0.88 with Expo SDK 58, Android. Operator, 2026-12-26:
"start the Android app while we wait"; "Add to the android app the GPS position
and the compass value".

- **It does:** connect from the node's Connect page; ask by typing or speaking;
  the answer as it is written, read aloud when the question was spoken; its
  sources; follow-up questions; stop; the position and the compass, on request,
  and then used in every question.
- **Where things are.** `src/node.ts` is the only file that asks the node.
  `job.ts`, `session.ts`, `sentences.ts`, `reading.ts`, `recording.ts`,
  `place.ts` and `pair.ts` know nothing of the phone, and the tests run them as
  they are; `phone.ts` is the microphone, the loudspeaker, the keystore, the
  position and the compass; the rest draws. The API's types are `gui/`'s.
- **The microphone** gives raw samples, sent as the WAV the node's voice
  detection takes. "Listening" is said only once a sample is not zero: a car's
  Bluetooth gives zeros for its first seconds (hands-free-voice.md).
- **The compass** says true north once there is a position, magnetic before, and
  says so when the phone reports it uncalibrated.
- **The position in a question** (operator, 2026-12-26: "use the GPS position in
  questions"). The node keeps an index of the places its collections state
  (`app/hold/place_index.py`: wikidata's P625, an entity with an article
  somewhere; SQLite's R*Tree) and answers `POST /api/ask/places` with what is
  around. The phone sends the sentence it gets before the question, as an earlier
  turn, and the step that rewrites a follow-up (`condense.py`) makes "what
  happened here?" searchable. The search and answer routes are unchanged. The cost: that
  step is one call of the chat model per question, bounded at 8 s, while the
  position is on. Not the phone's own geocoder: Android's sends the position to
  Google. The index's build: three parts at once in a process of its own and its
  pool, each held by the kernel to 1 GiB (596 MiB measured on 260 MB frames;
  wikidata's reach ~173 MB); stopped, it goes on from the parts already read; its
  time and peak are logged at its end. `python -m tools.measure.place_index_build
  wikidata` builds the index; the worker builds none by itself until
  `[node] build_place_index = true` (platform.toml), which is the operator's
  to turn on. MEASURED on the node (München, 2026-12-26, 05a359c1 over the image
  of 0a8d577, a container of 6 GiB and 4 CPUs): 7,346,404 places from 4,027
  parts, 1.93 GB (1,930,006,528 bytes); ~12.4 min a snapshot, in two runs: ~10
  min 37 s reading (in the first, which ended in the memory failure 05a359c1
  mends) and 109 s writing; 395 MiB at most in one process, under the 1 GiB.
  NOT MEASURED: how well the chat model rewrites "here", which its instructions do not
  name; to be read on the node.
- **The guide, first step** (operator, 2026-12-26: "start the guide while we
  wait"; `src/guide.ts`). "Guide me": as the reader moves, it tells aloud of the
  places around, one at a time, near and well known first.
  - **What is next.** The node's order of `/api/ask/places` (40 asked), within a
    minute of the way (250 m on foot, 3 km at most); driven, not what is behind.
    A place is told of once; on another day, further ("what happened there, who
    lived there"); then no more. "More" and "Next" do it now.
  - **A tale is a question** ("What is X, Town, and what is its history?"), its
    search and its answer the same as any, in the phone's language, facts only.
    Where no source found names the place, nothing is said: no answer is asked of
    the chat model, and the next place is taken.
  - **The reader first.** A question, a recording or a reading stops or holds it;
    it goes on 6 s after. "Tell me more" follows the last tale.
  - **The screen locked.** Android stops a locked app's timers, not its positions
    under a foreground service with a notification (expo-task-manager, named in
    §6's decision; no "all the time" permission): the guide takes every step when
    a position comes. Asking by voice there: below.
  - **What was told** is a file on the phone (`told.json`): it says where the
    reader has been, so it is in no backup, is not sent, and can be forgotten
    there. §6 keeps this on the node, for several listeners: that comes with them.
  - **Moving, the direction is the way it goes** (GPS), not the compass, for "on
    the right" in a question too.
  - **NOT VERIFIED: that a tale is heard with the screen locked.** By expo-audio's
    source it is (`shouldPlayInBackground` while guiding, under the positions'
    foreground service); it stands as unverified until heard on a phone.
  - **NOT MEASURED, NOT TRIED on a phone:** the time from a place to its first
    word, how often the sources speak of one, the locked screen, the battery.
- **The storyteller** (operator, 2026-12-26: "start the storyteller style while
  we wait"). `style: "tale"` of an answer's request (07 §7.4), which the guide
  sends: at most 180 words, one matter from its beginning to its end, no list
  and no heading. HOW it is told changes, never WHAT may be:
  the sources' rule and the works' rule are the answer's own, and inventing a
  scene, a line spoken, a feeling or a number is forbidden by name
  (`retrieval.TALE_RULE`). "More" sends what was told before it, not to be told
  again. A node without it ignores the field and answers as before.
  - **Tried here on a small model** (Qwen3 4B Q4_K_M, CPU, temperature 0.3; five
    sources written for it: the place, a legend, its namesake in Dresden, a
    novel, a tomb). First wording: every fact in a row, and Dresden's church in
    the German one. Second, with no source on the place: a history INVENTED,
    where the answer's style said there was none. So what may not be told is
    said first, no least length is asked, and an example shows the manner: with
    no source on the place, "these sources do not speak of it" in 7 runs of 7;
    with one sentence, that sentence and that nothing more is said, 6 of 6. The
    phone, too, asks for no tale where no source names the place.
  - **NOT TRIED on the node's model.** The 4B still leans to summing up, and errs
    in German and Italian in the answer's style as in the tale's; how the
    node's own model tells is judged by ear after the deploy.
- **Who is in the car, first step** (operator, 2026-12-26: "start recognising
  who is in the car while we wait"; `src/company.ts`). The phone's reader always
  listens; the others are said ("Heike", Add) or heard.
  - **Heard.** While guiding, a question by voice goes to `/api/ask/voice/heard`
    (07 §7.4), which writes it down and says whose voice it was, where the node
    has a speaker model and that account gave its voice.
    A question it does not take is written down as before. A voice it knows
    nobody by is said, and nothing of it is kept.
  - **For the trip.** A voice heard is here two hours, a person said to be,
    twelve, or until "left". Who joins was in the car for what was told since
    the guide began.
  - **To each their own.** What each was told is kept by name on the phone. A
    place is new while it is new to one listener; what is new to all comes
    first. Where some know it, the storyteller is told who, and says so in
    passing.
  - **Giving one's voice** ("Let Louise know my voice"): the node's consent text
    and sentences, on the phone, by the reader's own token. The voiceprint stays
    on the node, where §6 has it on the phone: the recognition runs there and
    exists already.
  - **A passenger with no account** (operator, 2026-12-26: "B"). The reader hands
    them the phone: their name, a consent text of their own, the five sentences.
    While guided it is offered for each person said to be there; the guide waits
    meanwhile. "Forget Heike's voice" deletes it. 07 §7.4, "A COMPANION".
  - **Said aloud** (operator, 2026-12-26: "start saying aloud who is with you";
    `src/present.ts`). While guided, "It's me and Heike" (who there is), "Heike
    is with us" (one more), "Uschi got out", "It's only me", by Speak or through
    the car's assistant, in the 13 languages. It is answered aloud with who
    listens now, so a name written wrong is heard. The whole sentence must be
    one of the forms, with a name in it, and somebody who left must have been
    there: anything else is a question. By pattern, on the phone, and not by the
    node's model. Pros: at once, the same each time, no question lost to a
    guess. Cons: other wordings are taken for questions, and so is "my wife".
    A name the speech to text spells two ways is two people.
  - **NOT TRIED** with voices in a car: the node's threshold and margin are
    provisional (speechbrain-stt-and-speaker-id.md §3.3 item 8), the car's noise
    lowers a score, and a question under 1.5 s of speech is nobody's.
- **Android Auto, first step** (operator, 2026-12-26: "start Android Auto while
  we wait"; `phone/modules/car/`). The guide is shown in the car as a MEDIA app:
  the place told of, play, pause, next, "More of this"; "play … on Louise" is a
  question.
  - **Why media.** Google admits a few kinds of app
    ([list](https://developer.android.com/training/cars)). Media is drawn by the
    car itself; navigation and point of interest need the Car App Library, whose
    apps a car does not take from outside a trusted source
    ([testing](https://developer.android.com/training/cars/testing)). Con: no
    list of places on the car's screen, and the buttons are the car's.
  - **How.** Media3's `MediaLibraryService`, the version expo-audio brings, and
    a player that makes no sound (`GuidePlayer.kt`): the app reads aloud as
    before; the car says what it does and steers it. One guide, `src/guide.ts`.
  - **Who may connect:** Android Auto, the system, the app itself. What it shows
    says where the reader is.
  - **The guide starts on the phone.** Android gives a position to a service
    begun by an app in front. Play with no guide on says "Open Louise on the
    phone and tap Guide me". Con: one touch before driving.
  - **The map, first step** (operator, 2026-12-26: "start the map in the car
    while we wait"; `src/map.ts`, `MapPicture.kt`). A media app has a picture, so
    the map is that picture: the reader in the middle, the way ahead upwards (the
    north, while it is not known), the places where they lie, the one told of
    large, those known to everybody dim, five names at most, one distance.
    - Drawn on the phone, by Android's own canvas, from the positions
      `/api/ask/places` already gives; redrawn every 5 s and at another place,
      and only while a car is connected. A tale takes minutes: past half a map
      the places are asked for again.
    - **The streets** (operator, 2026-12-26: "add the streets from
      OpenStreetMap"; `app/refs/streets.py`, `app/ask/streets.py`). A map
      service would be told where the reader is, so the node holds the whole
      world's: Protomaps' daily archive, levels 0 to 14. Counted on
      2026-12-25's build: 69.6 GB and 110 MB of directories, of 140.6 GB; level
      13 (36.4 GB) has the main roads alone. An answer takes 15 to 100 ms up to
      4 km around (Munich, Paris, Tromsø, a village; cloud container, 4 cores)
      and is 5 to 210 KB, asked again when the reader leaves it.
      Held as reference data (06 §6.5) and not as a collection: a tile has no
      text to search, and nothing of it is embedded or shared. Pros: no other
      service, no region to choose, one resumable download. Cons: 70 GB (twice
      that while a newer one comes); renewed by hand (`node streets get`); the
      cutting is Protomaps', so a street is as they draw it.
    - **The streets' names** (operator, 2026-12-26: "start the street names on
      the car map"). The street the reader is on is written level at the
      bottom: ahead being up, along its line it would stand on end. It is the
      one within 25 m that goes their way; with another as near, none is said:
      a wrong street is worse than none. At most five others are written along
      their longest straight stretch, main streets first, where neither a mark
      nor a place's name is. In the language of the signs. Counted on the
      2026-12-25 build at level 14: a name on 95 % of a Munich tile's roads and
      98 % of a Paris one's; between towns the number (St 2070) stands for it.
      Pros: a glance says where one is. Cons: answers ~20 % larger; more to
      read while driving; the picture is drawn every five seconds, so after a
      turn the old name stands that long.
    - **The way to a place** (operator, 2026-12-26: "yes, build the route to a
      destination with BRouter"). "Take me to Colmar", said or written, in the
      thirteen languages (`goal.ts`, by pattern: a sentence that is none is a
      question). The guide starts, the node finds the place in its own place index
      and the way on its own roads (`POST /api/ask/route`, 06 §6.5), and the place,
      the length and the time are said back. Of several places of the name the
      likeliest is taken and up to four others can be tapped.
      - On the map: what is left of the way, and its end.
      - The guide looks half a minute ahead ALONG the way, not around the reader,
        and tells of the best places within 1.5 km of it in the order they are
        passed (`way.ts` `sorted`).
      - **The turns** (operator, the same day: "add turn directions to the route").
        BRouter gives each turn and a roundabout's exit; the street turned into is
        read off the node's street map, 40 m past the turn (0.07 s for a town's
        nine turns once the tiles are read), and is left out where two are as near.
        Said by Louise's voice in the phone's language (`turns.ts`): 1 km, 500 m or
        200 m before, by the speed, and eight seconds before; one that follows at
        once is said with it. The sounds are made a minute ahead, for where the
        phone is out of reach; one that did not come is a tone. Said over a story,
        whose sentence is then read again. Not said into a question being recorded.
        On the car's map a band has the arrow, the distance and the street.
        "Turns: silent" on the phone leaves the map alone.
      - 50 m off it (and the phone's own error), or against it, for 5 s, the way is
        found again from there, at most every 10 s. More than 30 km from its end only
        to a point 15 km on, which takes a second or two, and the old way from
        there. 120 m from its end it is over.
      - **Beside Google Maps** (operator, the same day: "The app should ideally run
        together with google maps"), or any navigation app: while it speaks Louise
        is silent and then reads the sentence again (`guidance.ts`, Guidance.kt), and
        for 45 minutes after it last spoke she says no turns of her own. Android
        says that something plays as navigation, not whose nor what. Pros: nothing
        to set, nothing asked of Google or told to it. Cons: an app that does not
        mark its voice as navigation is not known and is only talked over more
        quietly; the way Maps takes is not known, so the stories go by the position.
        "Go with Google Maps" (operator, the same day) opens it with the place the
        node found, or with the words typed; Google learns where to at that press
        and at no other. Louise finds her own way there beside it, for the stories.
        Maps' own next turn (asked by the operator the same day): no interface gives
        it. It stands in Maps' notification, which an app may read only with access to
        every notification on the phone. Not built.
      - Where the reader goes is kept nowhere on the phone, and never in a log of
        the node.
      - BRouter (MIT, one jar) with its ready road files, 10 GB for the world.
        Measured in the cloud container: 1.2 s in a town, 21 s for 425 km, 32 s for
        781 km, bounded at 100 s.
      Pros: nobody is told where the reader goes; the stories come in the order of
      the way. Cons: no traffic, no closures, no lanes and no speed limits are known; a turn
      no longer allowed is told as the roads of the last `node roads get` have it; a
      long way takes half a minute, and as long again after leaving it; a name is
      found only as Wikidata writes it (no street addresses); a bent name in Polish,
      Russian and Turkish is unbent by rule, and may be missed. NOT TRIED on a road.
      Valhalla was not tried: no ready files for the world were found.
    - **A real map app** (Car App Library) needs Google's store besides, as above.
    - Pros: it works in the media app that is there, and nobody is told anything
      new. Cons: it is a picture, not to be moved or touched; its size and
      corners are the car's to choose; whether a car blinks when it changes is
      not known. Drawn and looked at here (`LOUISE_MAP_OUT=<file>` writes what
      `CarTest` draws), never on a car's screen.
  - **For the test APK** Android Auto must be told to take apps from unknown
    sources (its developer settings).
  - **NOT TRIED in a car.** Its rules are tested beside it (`CarTest.kt`,
    `gradlew :car:testDebugUnitTest`), not Android Auto's own screen.
- **What is searched** (operator, 2026-12-26: "I don't have all the options in the
  ask page and I cannot select the collections"). The web Ask page's choices, from
  the same `GET /api/ask/options` and in the same words (`choices.ts`): collections,
  annotations, search only or with the summary, Quality or Speed, text or images,
  the answer's language, and behind "More settings" the languages searched, the
  counts and the legs. One line says them; they are kept on the phone. A question
  said aloud is always answered; the guide takes the collections and the
  annotations alone. Not there: the sources translated, the PDF and its paper,
  the follow-up questions.
- **The voice that reads aloud** (operator, 2026-12-26: "How do I select a voice in the
  app?", then "A", to add it). The voices `GET /api/ask/voices` offers the reader, or
  Louise's own choice; tapped, it says its name. Kept with the account, so the web page
  and the app read in the same one; with no account, on the phone. Pros: one choice for
  every client. Cons: two people sharing an account share the voice.
- **Asking with the screen locked** (operator, 2026-12-26: "start the microphone
  with the screen locked while we wait"). While the guide is on, a notification on
  the locked screen has one button, "Ask", and the car's screen the same.
  - **Android's rule** (its foreground service types): a locked app hears silence,
    but under a service of the `microphone` kind begun while the app was open. So
    it begins with the guide (`EarService.kt`) and ends with it; it holds no
    microphone itself. That is opened by the button, for one question, by the same
    code as "Speak". The permission refused, the guide goes on without the button.
  - **What the screen would say is a tone** (`ear.ts`): speak now, heard, it did
    not work. The first is left out of the recording (0.5 s).
  - **Until it is answered** (5 minutes at most) the phone does not sleep and the
    app's timers run, by React Native's "headless task" (`Awake.kt`): a lost
    connection is opened again.
  - Pros: no word is listened for, so nothing is heard that was not asked for, and
    the battery is not spent on it. Cons: a button is pressed; two notifications
    stand while the guide is on (Expo's for the positions is its own); whoever
    holds the locked phone can ask, as its reader, until the guide ends.
  - Not made: a wake word ("Louise, …") on the phone, which would keep the
    microphone open for the whole drive; an earphone's button, which Android gives
    as play and pause.
  - **NOT TRIED on a phone:** the button, the tones over a car's Bluetooth, the
    timers with the screen off.
- **Not there yet:** the car's
  own microphone but through the assistant, models on the phone, the other pages.
- **Packages:** Expo's own modules (audio, file system, location, secure store,
  task manager, build properties), safe-area-context, and the web interface's react-markdown
  with its two plugins. Exact versions, checksums in the lockfile.
- **Not run on a phone yet.** Checked: the types, the logic against the app
  itself, the screens drawn in a browser. A test APK was built on 2026-12-26
  (arm64, 23 MB, 5 min 46 s on 4 cores), signed with the Android template's
  debug key, which is public: for tests only. A permanent key comes before
  anyone else is given the app, and installing that one means removing this one.
- **Building it** takes the Android SDK (platform 37.0, build tools 37.0.0; the
  build fetches the rest). Where `repo.maven.apache.org` answers 429, as in the
  cloud container, a Gradle init script puts Google's mirror of Maven Central
  (`maven-central.storage-download.googleapis.com`) first.
- **To work on it:** in `phone/`, `npm ci`, then `npm run check`, `npm test`,
  `npm run bundle`; `npm run apk` where the Android SDK is.

## Sources

- LocalAI: the source at 238b1cbd (`core/http/react-ui/package.json`, `src/utils/api.js`, `core/http/app.go`, `core/http/auth/csrf_test.go`); releases [v3.7.0](https://newreleases.io/project/github/mudler/LocalAI/release/v3.7.0), [v4.0.0](https://newreleases.io/project/github/mudler/LocalAI/release/v4.0.0), [v4.8.0](https://newreleases.io/project/github/mudler/LocalAI/release/v4.8.0), [v4.12.0](https://newreleases.io/project/github/mudler/LocalAI/release/v4.12.0), [what landed in 4.0](https://localai.io/blog/what-landed-in-localai-4-0/)
- Open WebUI: [API reference](https://docs.openwebui.com/reference/api/), [API endpoints](https://docs.openwebui.com/getting-started/api-endpoints), [API keys](https://docs.openwebui.com/features/authentication-access/api-keys/), [paper](https://arxiv.org/html/2510.02546v1), [LM Studio vs Open WebUI](https://markaicode.com/vs/lm-studio-vs-open-webui/)
- Surveys: [State of JS 2025](https://2025.stateofjs.com/en-US/libraries/front-end-frameworks/), [InfoQ on it](https://www.infoq.com/news/2026/03/state-of-js-survey-2025), [Stack Overflow 2025](https://survey.stackoverflow.co/2025/technology/), [Pagepro on React/Next.js](https://pagepro.co/blog/react-tldr/stack-overflow-2025-react-and-next-js-grow-in-use-drop-in-admiration/)
- htmx ports: [a real-world React → htmx port](https://v1.htmx.org/essays/a-real-world-react-to-htmx-port/), [200-site case study](https://dev.to/mahmut_gndzalp_c736ac4b/why-we-switched-from-react-to-htmx-in-production-a-200-site-case-study-5hgk), [a SaaS](https://dev.to/lottrocky/why-i-chose-htmx-over-react-for-my-saas-and-what-happened-44fk), [daily.dev](https://daily.dev/blog/htmx-vs-react-when-hypermedia-beats-javascript-frameworks/)
- Web on iOS: [WebKit bug 193946](https://bugs.webkit.org/show_bug.cgi?id=193946), [W3C thread, Nov 2025](https://lists.w3.org/Archives/Public/public-device-apis-log/2025Nov/0001.html), [Apple forums, iOS 27](https://developer.apple.com/forums/thread/844579), [Apple forums, iOS 26 PWA](https://developer.apple.com/forums/thread/804381)
- React Native: [react-native-carplay](https://www.github.com/birkir/react-native-carplay), [@iternio/react-native-auto-play](https://www.pkgstats.com/pkg:@iternio/react-native-auto-play), [Expo discussion](https://www.github.com/expo/expo/discussions/24354), [Transistor background geolocation](https://www.Github.com/transistorsoft/react-native-background-geolocation/blob/master/help/INSTALL-EXPO.md), [MapLibre React Native](https://maplibre.org/maplibre-react-native/docs/setup/library-customizations), [react-native-executorch](https://github.com/software-mansion/react-native-executorch), [Expo on ExecuTorch](https://expo.dev/blog/how-to-run-ai-models-with-react-native-executorch), [llama.rn / whisper on a phone](https://dev.to/alichherawalla/run-llms-stable-diffusion-vision-ai-whisper-and-tool-calling-on-your-phone-44dd)
- Flutter: [HERE on Android Auto / CarPlay](https://docs.here.com/here-sdk/docs/flutter-android-auto), [flutter_carplay](https://pub.dev/packages/flutter_carplay), [maplibre_gl](https://pub.dev/documentation/maplibre_gl/latest)
- On-device: [Cactus comparison](https://cactuscompute.com/compare/best-on-device-llm-framework) (vendor), [WebGPU & WebLLM](https://jvoltci.github.io/mosaic/edge-ai/browser/webgpu-webllm), [LiteRT](https://developers.googleblog.com/en/litert-the-universal-framework-for-on-device-ai/) (vendor)
