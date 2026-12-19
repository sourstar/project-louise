# Hands-free voice: the microphone left on, Philippe called by name

*2026-11-26. The operator: "I would like to be able to keep the mic on,
summoning the chat by starting a phrase with its name 'Philippe...', and
possibly pause or stop it 'Philippe wait/stop/hold on', resume, or ask a
follow up question." And the same day: "a 'waiting music' phrase, likely a
clip from a proper set, to cover the search time, something like 'let me
check', 'well, let's see what I can find on the topic' … maybe adding
something like 'uhm', or something that shows that it's doing something"
(§7). This is a design to evaluate. Nothing has been built
or measured; every figure below is read from the repository, and its
source is named.*

## 1. What exists today

- **In (app/static/voice.js, app/ask/transcribe.py):**
  - The reader taps the microphone. The page records and ends the
    recording itself after `AUTO_STOP_MS` = 1.5 s of quiet once speech was
    heard, using a plain energy check.
  - It posts a 16 kHz mono WAV to `/v1/audio/transcriptions`.
  - The node's VAD (silero, CPU) trims the silence, and a clip with no
    speech is answered empty, with no STT call.
  - The STT (`[speech] stt_model`, parakeet) writes the text. On the
    iGPU it runs at RTF 0.158 (STATUS, 2026-11-11), so 2 s of speech takes
    about 0.3 s.
  - The text is asked at once.
- **Out:**
  - The answer is read sentence by sentence while it is written, through
    one `Audio` element (`player`).
  - Tapping the speaker stops it. Tapping Abort ends the answer (#47).
- **Activity:** the microphone and every clip played post `/ask/active`.
  That keeps the question open, and the node's corpus work waits until
  five minutes have passed with neither (ask-card-workflow.md, spec 6;
  dispatch `QUESTION_LINGER_S` = 300 s).
- **Conversation:**
  - The Ask page sends ONE turn: `messages: [{role: user, content: q}]`.
  - Its search uses `q` alone.
  - The answer API already keeps up to `HISTORY_TURNS` = 6 prior turns
    when they are sent (app/surfaces/api.py `_build_answer`). The Ask page never
    sends them.
- **The car (voice.js, 2026-11-25):**
  - Opening the microphone switches a Bluetooth car from its media
    profile to its call profile.
  - The first ~5 s give nothing, which is why the page now waits for the
    first non-zero sample before showing it is recording.
- **Bug's branch (ccr-97590d8f-j56u36, not merged):** adds a ready tone,
  the deaf time at the start of a recording, and replay. The work below
  builds on it.

## 2. What the request needs

1. **A mode the reader turns on:** hands-free. The microphone stays open
   until it is turned off.
2. **An utterance addressed by its first word, the name.** Everything
   else heard is dropped: never asked, never shown, never logged.
3. **Commands, said after the name**, while an answer is read or written:
   - wait / hold on: the reading pauses;
   - resume / go on: it continues;
   - stop: the reading stops and an answer still being written is
     aborted.
4. **A question, said after the name:** a new question, or a follow-up to
   the last one.
5. **The node's own voice is not taken for the reader's** (echo).
6. **The wait is covered:** a short spoken phrase says the question was
   taken while the search runs (§7).

## 3. Decision 1: where the name is heard

**What it is:** something must decide, for each thing said near the phone,
whether it began with "Philippe".

| choice | pros | cons |
|---|---|---|
| **A. The node's STT, matched on the text** (recommended) | No new dependency: the page's energy gate already cuts utterances; the node's VAD drops non-speech, its STT writes the text, and the node checks the first word. The name and the question are ONE clip, so there is no wake step and no second recording. Any name works without training. | Every utterance near the phone (passengers, the car radio) goes to the node and is transcribed. A name the STT mis-spells is missed (Philippe → Philip, Filippo, Felipe): matched by a list of its written forms, measured (M2). About 32 KB/s while speech is heard (8 KB/s as Opus). |
| B. A wake-word model on the node, on the continuous stream (Home Assistant's pattern: openWakeWord behind the Wyoming protocol, in its own container) | Robust detection. Nothing is transcribed before the name. A low, flat CPU cost. A named, proven standard. | A new container and protocol (a new dependency: ask first). A model trained per name: openWakeWord trains "Philippe" from synthetic TTS clips, about an hour of GPU. The audio streams to the node all the time, ~32 KB/s. |
| C. A wake-word model in the browser (openWakeWord ported to onnxruntime-web, or Picovoice Porcupine) | Nothing leaves the phone before the name. The least data. | A new browser dependency (onnxruntime-web, ~10 MB of WASM). Battery. Porcupine is proprietary, and a custom word needs its console and an access key (a secret on a page). The openWakeWord ports are community code. |
| D. The browser's Web Speech API | Nothing to build. | Chrome sends the audio to Google, and Firefox lacks it. Not self-hosted: rejected. |

**Recommendation: A.** It is the smallest step, uses only what runs now,
and is measured in a day (§8). B is the standardized alternative, taken
if M2 or M4 fail: too many misses or false calls, or too much STT load
from a car radio. Default if the operator says nothing: A.

**The name** is the node's (`[speech] wake_name = "Philippe"`, desired
state in platform.toml; `louise node speech set --name`). Its written
forms are a list kept beside it, seeded from what the STT writes in M2:
Philippe, Philip, Phillip, Filippo, Felipe, Filip, Philipp. A form is
matched on the first word, case- and accent-folded. The
standardized alternative is a phonetic key (Double Metaphone), which
would need a library, so not now.

## 4. Decision 2: the node's voice and the reader's (echo)

**What it is:** with the microphone open while the answer is read, the
phone hears its own speaker. Whether the browser removes that echo is not
known on the operator's phone, or in the car. The page asks for
`echoCancellation: true`. Chrome on Android may use the platform's echo
canceller for any output, and a car's hands-free unit usually cancels its
own speaker, but neither is measured (M1).

| choice | pros | cons |
|---|---|---|
| **A. Keep the microphone open while reading; drop an utterance whose text matches the sentences just read** (recommended) | "Philippe, stop" works over the reading. The guard holds even where the browser cancels nothing: the node knows what it said. | An echo the canceller leaves still costs an STT call. A reader who quotes the answer back is dropped (rare). |
| B. Mute the microphone while reading; a tap stops it, as today | No echo at all. | Commands cannot be spoken during the reading, the very case the request names. |
| C. A, plus lowering the reading's volume while speech is heard | The reader hears that they are heard. The canceller has less to remove. | Every word a passenger says ducks the reading. |

**Recommendation: A**, measured by M1; C only if M1 shows the canceller
failing. Default: A.

## 5. Decision 3: what each command does

| said | while reading | while writing | otherwise |
|---|---|---|---|
| Philippe (alone) | pauses, and takes the next utterance without the name (5 s) | the same | takes the next utterance without the name (5 s) |
| Philippe, wait / hold on / un momento / aspetta / attends | pauses at once; the answer keeps being written and its sentences synthesised | the reading will start paused | nothing |
| Philippe, resume / go on / continua / vas-y | the paused sentence read again from its start (never mid-word) | — | nothing |
| Philippe, stop / basta / stop / arrête | the reading ends | Abort, as the button does (#47) | nothing |
| Philippe, `<anything else>` | the reading ends and it is asked: a follow-up (§6) | Abort, then ask it | asked |

- **A command is a short closed list**, kept in a table on the node:
  three languages, the words above, and any others M2 shows the operator
  uses. Anything not in the list is a question.
- **CONTINUATION:** a question that pauses mid-sentence arrives in two
  clips, and the second does not start with the name. For 5 s after an
  addressed clip, the next clip joins it, with no name needed. The same
  window follows the end of an answer, for a follow-up.
- **MATCHING ON THE NODE:** a Louise endpoint, not the OpenAI one,
  `POST /ask/voice/heard`. It answers `{addressed, command, text}`, and
  for an unaddressed clip it returns no text, so the name list, the
  commands and the echo guard live in one tested place.

## 6. Decision 4: the follow-up question

**What it is:** "Philippe, and his brother?" needs the previous question
and answer. That is true of the search as much as of the answer. Today
neither gets them. This is the same feature as a typed follow-up, so it
is built once, for both.

| choice | pros | cons |
|---|---|---|
| **A. The page sends the prior turns; the chat model rewrites the follow-up into a standalone search query** (recommended; the standard "condense question" step, e.g. LangChain's ConversationalRetrievalChain) | The search finds what the follow-up is about. The answer sees the conversation (the API already keeps 6 turns). | One more chat call, about 1–2 s, before the search. A rewrite can drift, so the query used is shown on the page. |
| B. Search with the previous question and the follow-up joined | No model call. | It drifts with every turn, and "his brother" still finds nothing. |
| C. No new search: answer from the previous sources | The fastest. | Wrong whenever the follow-up needs other sources. |
| Status quo: each question stands alone | Nothing to build. | "and his brother?" is answered about nothing. |

**Recommendation: A, as its own step** (§9, step 3), because the typed
Ask needs it too. Default: A.

**The operator, 2026-11-27, on what a follow-up may reuse:**
- NOT the last answer's sources carried into the follow-up's search. The
  follow-up is searched on its own condensed query alone.
- Nothing pre-embedded for it: "assume that everything is already
  embedded".
- "As a setting option for proactive follow up": Decision 6.

## 6b. Decision 6: proactive follow-ups, a setting (operator, 2026-11-27)

**What it is:** a reader's setting that, when on, has the node guess the
likely next questions and get their searches ready before they are asked.

How it runs:
- **THE SETTING:** "suggest follow-up questions", a switch in the Ask
  page's Settings for an admin and a regular user alike, kept with the
  account as the voice is, else in this browser. OFF by default, because
  it spends a chat call and searches on every answer. Nothing asks.
- **THE SUGGESTIONS:**
  - When an answer ends (its reading too, where it is read), the chat
    model proposes 2–3 follow-up questions in the answer's language. Each
    is written as a STANDALONE question, so it needs no condensing.
  - They are shown under the answer as buttons. In hands-free, the reading
    ends with them said once ("Vuoi sapere anche…?"), and "Philippe, la
    seconda" picks one (a command, §5).
  - They are the model's guesses and say so; nothing in them is a fact of
    the collection.
- **PRE-RUN:**
  - Each suggestion's search (fts, dense, rerank) runs in the background
    and is kept for 10 min under the suggestion.
  - The pre-runs yield to a person: they run at a level below any
    person's search. A new question cancels every pre-run of the
    reader's that has not finished. They follow the same quiet rule as the
    waiting phrases, so none runs beside a person's search or reading
    (app/ask/fillers.py's quietness, reused).
- **WHAT IS REUSED, AND ONLY THIS:** the reader PICKS a suggestion (tap, or
  its spoken number). Its answer then starts from the kept search, saving
  the search's ~13 s, of which 11.9 s is the rerank. A follow-up the
  reader words themselves is searched afresh: never matched to a
  suggestion by likeness, since a near question answered from another
  question's hits is a wrong answer that passes every check.
- **WHAT IT COSTS, per answer:** one chat call, and 2–3 searches of the
  card's time while the reader reads or listens. Measured once it runs:
  how often a suggestion is picked, the time saved per pick, and the card
  time spent per answer. If picks are rare, the setting says so.

| choice | pros | cons |
|---|---|---|
| **Suggestions shown and pre-run, reused only when picked** (decided) | A picked follow-up answers ~13 s sooner; no wrong reuse | Card time spent on suggestions never picked |
| Suggestions shown, not pre-run | No card time wasted | No time saved: a pick waits the full search |
| Status quo | Nothing to build | The reader thinks up every next question |

## 7. Decision 5: covering the wait

**What it is:** between the end of a question and the first sentence of
its answer there is silence:
- the search, measured at 13.0 s, of which 11.9 s is the rerank;
- then the answer's first words;
- then the first sentence's synthesis. OmniVoice makes a clip in 1.5–2×
  its length (speech-latency.md).

With the screen not watched (hands-free, the car), that silence reads as
"it did not hear me". A short spoken phrase says the question was taken
and is being worked on: "Vediamo…", "Let me check", "Uhm… let me see what
I can find on this".

| choice | pros | cons |
|---|---|---|
| **A. Phrases from a fixed set of texts, made IN ADVANCE per voice** (decided) | Played the instant the question is taken, in the reader's own voice (the same profile as the answer). Nothing is synthesised while the search runs, so nothing competes for the card with the rerank. A text that sounds wrong is dropped from the set. | Generic: it cannot name the topic. A set heard often repeats, so a used clip is remade fresh from another text, at most two a question. |
| B. A phrase that names the topic ("let's see what I can find on Napoleon"), synthesised per question | Sounds attentive. | Synthesis at 1.5–2× real time, on the card the search is using, so the phrase arrives late and slows the search. Taking the topic out of the question needs the chat model, or it takes the wrong words. |
| C. A sound, not words: a soft tone, or a looping "thinking" sound (the earcon of the commercial assistants) | Language-free, never repetitive in meaning, the smallest clips. | Says less than words. A loop over 13 s is "waiting music" in the bad sense. |
| Status quo: silence | Nothing to build. | In hands-free and in the car there is nothing to see, so the reader repeats the question. |

**DECIDED (operator, 2026-11-26): A**, with one refinement: "when a
query has been answered make one or two phrases for the next cycle (one or
two so you always have 2 phrases ready, just in case), prepare the phrases
in the main 5 languages and per voice. Each time you regenerate the used
ones." C's single tone remains the cue where the reader turned phrases
off, or where no phrase is ready.

How it runs:
- **THE SET:** a small text file per language, beside the commands' table,
  of phrase TEXTS in two kinds (*as built:* `app/filler_phrases/<lang>.toml`,
  five texts a kind, read and checked by `app/ask/fillers.py` `load`: none
  claims a result, none in both kinds, no "mmm" (heard as "yum"), none
  that presumes sources, no bare plea for patience, a hesitation only
  inside a longer phrase, each read as written and in its file's language;
  `fillers.texts(lang)` gives them to the echo guard):
  - SHORT, said at once (under 1 s): "Vediamo…", "Let me check",
    "Voyons…", "Mal sehen…", "A ver…";
  - LONG, for a long wait (about 2 s), where the "uhm" lives: "Uhm…
    vediamo cosa trovo su questo argomento", "Still looking, one
    moment".
  - Nothing claims a result ("found it") before there is one.
  - The disfluencies ("uhm", "mmm") are what TTS renders worst, so each
    TEXT is heard once in each voice before it joins the set (M5).
- **THE LANGUAGES:** the five main ones, the first five of the result
  languages (app/surfaces/web.py `RESULT_LANGUAGES`): English, German, French,
  Italian, Spanish. An answer in any other language gets the tone.
- **THE POOL, two clips ready per voice and language:** one SHORT and one
  LONG, for every voice profile on the node and its default voice. That is
  10 clips a voice: 5 languages × 2. *As built:* for each voice and language
  a reader is actually given (the voice resolved as the answer's,
  app/ask/speech.py `reader_voice`), made when first asked for (below).
  - A clip is played ONCE. Once used it is deleted and never played again.
  - **REGENERATED AFTER EACH ANSWER:** when the answer's reading ends (or
    the answer, where it is not read), the node makes as many fresh clips
    as the question used, one or two, so the pool is back to two. *As
    built:* the page's report of the clips it played (`POST
    /ask/voice/fillers/used`) deletes them and queues their kinds, whenever
    it comes; the remaking waits for the question to end (below).
    - Each is a NEW synthesis of a text drawn from the set: never the text
      just used, and never the other ready one's. Even a text that comes
      back sounds different.
    - Made at low priority, when no question holds the card (dispatch's
      levels), never during a search.
      - *As built:* one synthesis at a time, through app/ask/speech.py's own
        path but never its kept clips (`synthesize_timed(keep=False)`),
        holding no question's claim and no linger, at the corpus level
        (`background=True`). It starts only while nothing holds the card
        for a person: no search (`dispatch.searching`, every caller of
        `query_service.run_search`) and no step of a question in the web
        for 5 s (`dispatch.quiet_s`), no reading in progress and none for
        5 s after its last sentence (`speech.reading_quiet_s`), no
        interactive call live in any process (`dispatch.live_anywhere`,
        the claim rows); checked again right before the call; bounded at
        10 min, then dropped until the next ask. Not the claim itself
        (`interactive_active`): it lingers 5 min, and a follow-up asked
        within them would find the pool short. What is not excluded: a
        question that begins during a synthesis meets it, 2–5 s, since a
        GPU request is not pre-empted.
  - **FIRST MADE** when a voice is created or first chosen, and at boot for
    any voice whose pool is short. That is 10 clips of 1–2.5 s each,
    made at 1.5–2× their length: about a minute of synthesis a voice.
    After a question it is one or two clips, about 2–5 s.
    - *As built (step 2, node side):* made lazily, when the page first asks
      for a voice and language whose pool is short (the route answers at
      once with what is ready, possibly nothing); not yet at boot or at a
      voice's creation.
  - **AN ENGINE SWAP** empties every pool: the kept clips are keyed on the
    engine (#937). The pools are remade at low priority.
    - *As built:* the engine is the one that answers the model's next
      request, read without loading it (`model_load.engine_of`: the backend
      it is loaded on, else the one its config names in LocalAI's
      model-config API). A clip is served only when that engine is known
      and is the clip's; where it cannot be read, nothing is served or
      made, and the page plays the tone. Once it is known, the worker
      deletes every pool of another engine or model (`fillers._sweep`),
      never on a request's thread.
  - **WHERE:** derived, re-creatable data. It goes under
    `LOUISE_CACHE_DIR` through app/store/derived.py (invariant 6), keyed on the
    voice's physical identity (its profile's file), never on its name.
    - *As built:* the profile's id with its recording as LocalAI lists it
      (size, length, `updated_at`: `voice_ping.clip_of`; LocalAI gives no
      hash of the file). A profile the listing does not show has no
      identity: nothing is made or served for it until it does. No fast
      drive named: nothing is kept and nothing offered — the tone.
- **WHEN, at most two a question** (the pool's size):
  - the SHORT one when the question is taken (hands-free: when
    `/ask/voice/heard` says it was addressed; tap-to-speak: when the
    transcript comes back; a typed question with the speaker on: at Ask);
  - the LONG one at about 7 s if no sentence is ready yet.
  - The answer's first sentence waits for the phrase that is playing
    (each is under 2.5 s), never cutting it.
  - The language is the answer's; the voice is the one the answer will be
    read in.
  - A question asked before the previous one's clips were remade finds the
    pool short, and gets the tone where a clip is missing.
- **THE ROUTE:** the page takes the ready clips of its voice and language
  from one Louise route (`/ask/voice/fillers?lang=`, the voice resolved as
  the answer's is). It prefetches them when the microphone or the speaker
  is first used and after each answer, and says which it played, so the
  node knows what to remake. *As built* (docs/07-commands.md): `GET
  /ask/voice/fillers?lang=xx[&voice=…]` → `{lang, voice, ready: [{id, kind,
  url}]}` (`voice` an opaque id; the page's `voice` counts for an admin
  only, as `/v1/audio/speech`'s); `GET /ask/voice/fillers/{id}` → the audio;
  `POST /ask/voice/fillers/used` `{ids}` → `{removed}`. A reader who is not
  an admin can neither fetch nor report a clip in a voice they are not read
  to in.
- **THE ECHO GUARD** (Decision 2A) knows the set's texts, so a phrase heard
  back is never taken for the reader.
- **A SETTING OF EVERY READER** (operator, 2026-11-27: "the comfort speech
  shall be a settable option, it goes also in the regular user's settings"):
  - on by default for spoken questions;
  - a switch in the Ask page's Settings, beside the voice, for an admin
    AND a regular user alike; off gives C's tone instead;
  - kept with the account where the reader has one, as the voice is
    (POST /ask/voice, app/ask/users.py), so every browser and client of the
    account follows it; else in this browser;
  - a regular user hears the phrases in the synthetic voice of the
    language, as their answers;
  - nothing asks.
- *As built, the page side (2026-11-27, app/static/voice.js "THE PHRASES THAT COVER THE WAIT"):*
  - a spoken question (its answer read by itself) gets the SHORT phrase when it is asked, and the LONG one
    at 7 s if no sentence is made yet; at most two, never two of a kind; the first sentence waits for the
    phrase playing;
  - a missing kind, or the setting off: a 140 ms WebAudio tone;
  - played phrases are reported (`POST /ask/voice/fillers/used`) once, at the reading's end or the
    answer's;
  - the list is prefetched at the microphone's and the speaker's first use and after each answer;
  - a tap pauses a phrase as it pauses a sentence, and a new answer ends it;
  - the setting is "phrases while waiting" in Settings, kept with the account (`POST /ask/voice/phrases`,
    users.toml `phrases`) for every reader with one, else in localStorage;
  - tests: tests/browser/ask_voice.js 20 and 25, tests/test_voice.py.
  - NOT CUED: a typed question. The page reads a typed answer only when the speaker is tapped, so "a
    typed question with the speaker on" has no state to read yet.

## 8. What is measured before each step is called done

- **M1 echo.** Hands-free on, on the phone's speaker and in the car:
  - utterances heard from the node's own voice: 0 after the guard;
  - "Philippe, stop" said over a reading: understood in at least 19 of 20.
- **M2 the name.** 50 addressed utterances in Italian, French and English,
  plus 30 min of ordinary talk and car radio:
  - called in at least 95 %;
  - at most one false call an hour;
  - the forms the STT writes, which seed the list.
- **M3 latency.**
  - From the end of "stop" to silence: target under 1.5 s. The 1.5-s
    end-of-speech wait is most of it; whether hands-free can use a
    shorter one is read from M3.
  - From the end of a question to its search starting, against today's
    tap.
- **M4 cost, per hour of car radio:**
  - STT seconds;
  - phone battery;
  - mobile data;
  - the node's corpus work: it must keep running (§9, rule).
- **M5 the phrases** (Decision 5): every TEXT of the set heard once in
  each voice, and a text that sounds wrong dropped. Measured on 10 spoken
  questions:
  - the time from the question taken to the first phrase (target under
    1 s);
  - the share of the silence the cues cover;
  - how much the first sentence was delayed by a phrase still playing;
  - the pool back to two after each answer, and how long the remaking
    took;
  - the operator's verdict on repetition.

## 9. The steps

1. **Hands-free, the name and the commands** (Decisions 1A, 2A, 3):
   - *As built (2026-11-27, operator: "Build: 1A, 2A, 3"):* app/ask/voice_wake.py
     (the name's forms, the commands, continuation, the echo guard: a share
     of 0.8 of the utterance's words among those read in the last 30 s, never
     under three words); `POST /ask/voice/heard` (app/surfaces/web.py); the page's
     "hands-free" switch beside the microphone (app/static/voice.js
     "HANDS-FREE"): 300 ms before the first loud window to 1.5 s of quiet,
     20 s at most, at least 300 ms loud; one clip in flight, a newer one
     replacing a waiting one (architecture, 2026-11-27); the screen kept on;
     a tap on the microphone turns it off. Measured next: M1–M4.
   - *Amended 2026-11-28 (operator): THE MICROPHONE BUTTON IS THE ONE CONTROL.*
     No switch. A long press (600 ms) turns hands-free on and off; in it, a
     tap mutes and unmutes. A tap outside it records one question, and a
     second tap while it records ABORTS it (nothing sent; its end of speech
     still sends it). The look: idle, icon and frame one colour, solid;
     recording a question, the icon alone green; hands-free, icon and frame
     green; hands-free muted, the frame green, the icon idle-coloured and
     dashed. The ready beep (−1 dBFS, 300 ms, 350 ms after the microphone
     is live) sounds for a tapped question, when hands-free starts and when
     it is unmuted; the gate is deaf to it.
   - *Amended 2026-11-27 (operator: "the activation name can be customized,
     and every time in the speech there is that name the mic is muted"):*
     the name is the reader's own (Settings › name, with the account or in
     the browser; one to three words of letters), the node's `wake_name` by
     default; while a sentence that holds the name (any of its forms) is
     read aloud, and 600 ms after, the page's gate hears nothing — the
     node's own voice can never call it, whatever the echo guard says.
     THE COST, by the operator's words: an utterance in progress when the
     mute starts is dropped, so "Philippe, stop" said over a sentence that
     itself names Philippe is lost — said again once that sentence ends (or
     a tap on the speaker) it is heard.
   - a hands-free switch beside the microphone;
   - the page keeps the microphone and cuts utterances with its energy
     gate, then `POST /ask/voice/heard`;
   - the node runs VAD, STT, the name, the commands, the echo guard and
     continuation;
   - the page pauses, resumes, stops or asks;
   - the Screen Wake Lock API keeps the screen on while hands-free (a
     page whose screen is off may lose its microphone on Android: M1
     checks it).
   - **THE RULE THIS CHANGES:** an open microphone no longer counts as
     activity. Only an addressed clip and the reading post `/ask/active`.
     Otherwise hands-free would hold the node's corpus work for as long
     as the switch is on.
   - **PRIVACY:** an unaddressed clip is transcribed in memory and
     dropped. Its text is never logged, kept, traced or returned. The
     voice report (`/ask/voice/report`) carries counts only.
   - Tests: the name forms, the commands, continuation, the echo guard
     and the activity rule in Python; the page's states in
     tests/browser/ask_voice.js.
2. **The phrases that cover the wait** (Decision 5A, decided). They do not need
   hands-free: they serve tap-to-speak and a typed question with the
   speaker on as well. So they can ship first, alone, measured by M5.
   - Tests:
     - the cue plan: when each phrase plays, never during a sentence, at
       most two, the tone where the pool is short;
     - the pool: two ready per voice and language, a used clip deleted,
       exactly the used ones remade after the answer, never the text just
       used, never during a question, emptied by an engine swap;
     - the set file per language;
     - the page's cues in tests/browser/ask_voice.js.
3. **The follow-up** (Decision 4A), for the typed and the spoken Ask
   alike: the prior turns sent, the follow-up condensed into a standalone
   query and searched alone. Then **the proactive follow-ups** (Decision
   6), the setting, with their pre-runs and the pick that reuses one.
4. **Only if M2 or M4 fail:** a wake-word model (Decision 1B, openWakeWord
   over Wyoming), a new dependency to ask for first.

**The cost of step 1 in the car:** with the microphone open, the car stays
in its call profile. The 5-s switch happens once, not at each question.
But the reading goes through the car in call quality (mono, 16 kHz at
best), not in its media quality as today. M1 hears it.

## 10. Step 3, as proposed (2026-12-09)

**DECIDED (operator, 2026-12-09: "A"):** Q1 A, the sixth level `ahead`;
Q2 A, the suggestions asked when the answer's text ends (§10.3). 10.1 is
built (below, *as built*); 10.2 follows it.

*The operator: "Propose an implementation of the follow up questions".
Read from main ae8d6f04. Every time below is the note's own estimate or a
measurement it names; nothing here is measured yet.*

### 10.1 The follow-up (Decision 4A) — its own PR, first

- **THE PAGE KEEPS THE CONVERSATION** (app/templates/ask.html): each
  answered question adds `{user: q}` and `{assistant: <the answer as
  written>}`, kept in sessionStorage beside the relay's state, so a reload
  keeps it. Both of a question's jobs send the last `HISTORY_TURNS` (6):
  the search's as `history`, the answer's as `messages`, as the API
  already takes them (app/surfaces/api.py `_build_answer`). A **"new
  conversation"** control beside Ask empties it; nothing else does. A
  question asked with no turns costs nothing more than today.
- **THE SEARCH CONDENSES** (new app/ask/condense.py, called from
  `web._ask_result` and from `api.chat_completions` when it has no kept
  search):
  - one call to the mode's chat model (`config.CHAT_MODEL`, the answer's
    own: nothing more is loaded), at `Level.TRANSLATE`, the lowest of a
    question's steps, inside the question's claim; temperature 0,
    `max_tokens` 128, bounded at 8 s;
  - the prompt is the standard "condense question" step (LangChain's
    `CONDENSE_QUESTION_PROMPT`, ConversationalRetrievalChain): rewrite the
    last question to stand alone, in its own language, and return it
    unchanged if it already does;
  - checked: one line, not empty, at most 4× the question plus 200
    characters. Anything else — a timeout, a busy gate, a refusal — searches
    the reader's words as asked, and the page says why.
- **WHAT IS SEARCHED IS SHOWN**: the result carries `searched_as`; the
  page shows "searched as: «…»" above the hits whenever it differs from
  the words asked. An admin's trace keeps both, and the condense's
  milliseconds; the query log, what was searched.
- **THE KEPT SEARCH IS KEYED ON THE READER'S WORDS** (`web.keep_search`),
  as the answer's last user message names them, so the answer is written
  from the page's hits as today.
- **THE ANSWER'S SOURCES TURN ASKS THE STANDALONE QUESTION**
  (`retrieval.build_answer_messages(searched_as, …)`), the prior turns
  before it as today. `_fit_answer` drops turns when the prompt is too
  long; with the reader's own "and his brother?" there, the answer would
  then be about nothing.
- **EVERY CLIENT THAT SENDS TURNS GETS IT**: Open WebUI's pipe, LocalAGI
  and the MCP send their conversation to `/v1/chat/completions`, whose
  search today reads the last message alone, the same defect. Con: their
  follow-ups also pay the condense call.
- *As built (2026-12-09):* app/ask/condense.py (`standalone`, `turns_of`, `mark`,
  `searched`); `/ask/query`'s `history` (`web.Turn`, at most 12) and the
  page's answer job (`web._relay_answer`) and `/v1` without a kept search
  (`api.chat_completions`) condense alike; `api._build_answer` asks
  `condense.searched`; the query log keeps the question AS SEARCHED (its
  hits and timings are that question's; no column was added), an admin's
  trace both (`query_trace.condensed_of`); `_ask_results.html` "searched
  as" (`#searched-as`); the page (ask.html "the conversation"): only an
  answer that ended whole joins, a reload keeps it, Ask ends it: Ask is a
  new question standing alone, and "Follow up" (`#follow-btn`, beside Ask,
  shown while the page holds a conversation and no question runs) asks with
  the conversation (operator, 2026-12-12, replacing the answer's "new
  conversation" button; hands-free speech and a picked suggestion keep the
  conversation). docs/07 says the same. Tests:
  tests/test_condense.py, tests/test_ask_followup_browser.py.
- **MEASURED (M6)**, on 20 follow-ups and 10 standalone questions on the
  node: the condense's milliseconds; how many standalone questions it
  changed (target 0); the follow-ups whose rewrite the operator reads as
  wrong.
- **TESTS**: the prompt, the check and each fallback (a fake chat server);
  the page sends the turns on Follow up and Ask empties them
  (tests/browser); `/ask/query` with turns searches `searched_as`; the kept
  key; `/v1` with turns; the sources turn after `_fit_answer` dropped every
  turn.

### 10.2 Proactive follow-ups (Decision 6) — the second PR

- **THE SETTING**: `followups` in users.toml beside `phrases`
  (`POST /ask/followups {on}`, app/ask/users.py `set_followups`), else
  localStorage; off by default; "suggest follow-up questions" in Settings.
- **THE SUGGESTIONS** (new app/ask/followups.py, `POST /ask/suggest
  {question, answer, lang}` → `{suggestions: [..]}`):
  - one chat call at `Level.CHAT`, inside the question's claim: 2–3
    questions in the answer's language, each written to stand alone;
  - asked for as a JSON array of strings through `response_format`
    (`json_schema`), which LocalAI passes to llama.cpp's grammar-constrained
    decoding; where the server ignores it, a plain list is parsed;
  - checked: 2–3, each 8–200 characters, distinct, none the question
    itself. Otherwise none is shown, and the log says why;
  - shown as buttons under the answer, marked "suggested by the model".
- **SPOKEN, in hands-free**: one sentence appended to the reading, in the
  answer's language where it is one of the five ("Vuoi sapere anche: uno,
  …; due, …?"), else shown only. The echo guard already knows it: it is a
  sentence read.
- **PICKED BY VOICE**: `voice_wake` gains a `pick` command with its number,
  1–3, in the five languages ("la seconda", "the second", "numero due",
  "la deuxième", "die zweite", "la segunda"). The page sends `choices=n` to
  `/ask/voice/heard`, so it is a pick only while n suggestions are
  showing; otherwise it is a question.
- **PRE-RUN**: for each suggestion, in the order shown, the page starts a
  relay job of a new kind, `ahead`, with the last question's search body
  (its scope, kind, limit, depth, languages, `show_in`, Quick) and the
  suggestion's text. On the node (app/ask/followups.py):
  - one pre-run at a time for the node, first come first served;
  - each STARTS only when nothing holds the card for a person, the
    phrases' rule (`fillers._busy`, moved to dispatch as
    `person_busy()`), checked again just before;
  - it runs under `dispatch.ahead()`: every model call it makes declares
    the level of Decision Q1 below and holds no claim, and its search is
    not counted as a person's (`searching`), so it delays neither the
    phrases nor the next pre-run's start;
  - its result is kept under its own search id for `SEARCH_TTL_S`
    (600 s, the note's 10 min), for the reader it was made for (`_looker`);
  - cancelled by any new search or answer job of the same page (server
    side, by owner, whatever the page sends), by Abort, and dropped if not
    started within 10 min.
- **THE PICK** (tap or voice) asks the suggestion with `reuse: <job id>`:
  a finished pre-run is shown at once, without search or condense; a
  running one is waited for, and the answer then runs at the person's
  levels; one not started or cancelled is searched fresh. A typed
  question never sends `reuse`, even letter for letter the same.
- **COUNTED** (Decision 6's measure): one line per answer (`followups:
  made 3, pre-run 2 (card 26.1 s), cancelled 1`) and one per pick
  (`reused, saved 12.8 s` | `waited 4.1 s` | `fresh`); the Settings switch
  shows "picked N of M this week" from the query log.
- **TESTS**: under `dispatch.ahead()`, every model call of `run_search`,
  its threads included, declares the level and takes no claim (a fake
  server recording `Louise-Level`); the quiet start; one at a time;
  cancelled by a new question; kept 600 s; pick reused, waited, fresh; a
  typed identical question searched fresh; a voice pick only with
  `choices`; the setting with an account and without; the suggestions'
  check.
- *As built (2026-12-09, operator: Q1 A, Q2 A):* app/ask/followups.py
  (`suggest`, `parse`, `check`, `spoken`, `run`, `promote`, `cancel_for`,
  the tally, `week`); app/rage/dispatch.py `Level.AHEAD` (between corpus and
  translate; 09 §9.12 amended), `ahead()`, `declared()`, `person_busy()`
  (moved from fillers); routes `GET|POST /ask/followups`, `POST
  /ask/suggest`, the relay's kind `ahead` and `reuse` (docs/07 §7.4);
  voice_wake `PICKS` and `heard(choices=)`; the page's block "FOLLOW-UPS" in
  ask.html, `louiseVoice.answerTail` in voice.js. Where it differs from the
  proposal or adds to it:
  - an `ahead` job has **no grace** (`relay.Job.grace` False): it runs for
    nobody by design, so the 120 s without a listener never cancels it; it
    ends by its own bounds (10 min to start, 10 min kept), by the owner's
    next search or answer, by Abort or a new conversation (the page's
    `DELETE`, sent `keepalive` on leaving too);
  - the context crosses threads: `cancel.carry` and `question_kind`'s pool
    take the caller's `contextvars`, so a pool thread's model calls declare
    `ahead` and claim nothing (tested in each);
  - `dispatch.searching()` holds nothing inside an unpromoted `ahead`, the
    same rule as `question()` and `interactive()`; a waited pick is promoted
    and its remaining calls are the person's (tested: `[ahead, query]`);
  - found missing on the way: the translator's `/v1/tokenize` and
    `/v1/detokenize` probes sent no `Louise-Level` at all (09 §9.12 says
    every model request carries one); they now send the caller's;
  - no question card and no phrases for a pre-run (it is not a person's
    question); a pick sends `history: []` (each suggestion is written to
    stand alone, so no condense), its answer still carries the conversation;
  - the spoken offer is appended only while the answer is being read aloud
    in the answer's language; otherwise it is shown only;
  - "picked N of M this week" is the NODE's week (`ask-pick` lines over the
    suggestions made, `ask-suggested`'s results): the query log has no owner
    column, and adding one is a schema change (ask first). It is read from
    the first row of the week, found by a binary search on the rowid (no
    index on `ts`), never a scan of the log;
  - an anonymous page's owner is "nobody", shared by every anonymous page:
    one anonymous reader's next question cancels another's pre-runs. Their
    cost is a search made again, never a wrong one.

### 10.3 What the operator decides

**Q1. The pre-runs' level.** A pre-run must yield to any person's step at
every model's gate (Decision 6). The gates know five levels, and the
lowest, `corpus`, stands aside for the whole of a person's 5-min linger,
so a pre-run there would not run at all.

| choice | pros | cons |
|---|---|---|
| **A. A sixth level, `ahead`, between `corpus` and `translate`** (recommended) | At a shared gate any person's step goes first, another reader's included. One context (`dispatch.ahead()`) covers every call. | 09 §9.12's advisory header gains a sixth value (a wire document change; no endpoint reads it today: LocalAI ignores it). |
| B. The person's own levels, protected only by the quiet start and the cancel | No new level. | Another reader's question meets a pre-run at its own level, and a pre-run further along (its rerank) goes first. |
| Status quo: no pre-run (suggestions only) | Nothing on the card. | A pick waits the whole search (~13 s). |

Default if nothing is said: A.

**Q2. When the suggestions are asked.** §6b says when the answer ends,
"its reading too, where it is read".

| choice | pros | cons |
|---|---|---|
| **A. When the answer's TEXT ends** (recommended) | In hands-free they are ready for the reading's last sentence and spoken without a gap. | A chat call (~1–3 s, an estimate) on the card while sentences are synthesised: one sentence may start that much later. |
| B. When the reading ends, as written | Nothing beside the reading. | In hands-free: silence for the call and the sentence's synthesis (1.5–2× its length), roughly 7–10 s, before "Vuoi sapere anche…". |

For an answer that is not read the two are the same. Default if nothing is
said: A.

**Decided without asking** (§9's order): 4A ships first and alone, measured
by M6; Decision 6 follows. The conversation ends only at "new
conversation".
