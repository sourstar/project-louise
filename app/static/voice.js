// The Ask page's voice (app/voice.py; operator, 2026-11-07): a question
// spoken into the microphone, an answer read aloud. The page loads this only
// where the node sets one of the two models, and renders only the button of
// the voice it offers; every model and voice is the node's — nothing here
// names one, and nothing asks for one (CLAUDE.md RULE 2).
//
// IN. Tap the microphone to start, tap it again to stop. It also stops by
// itself after AUTO_STOP_MS of quiet once speech was heard — a plain energy
// check, enough to end a recording; what is speech is the node's VAD's to
// say (app/transcribe.py) — and after MAX_MS. WebAudio captures; the page
// downsamples to what the node's VAD and speech-to-text take — a WAV of
// 16-bit samples at 16 kHz, mono — and posts it to /v1/audio/transcriptions
// with the page's answer language. The text goes into the question box —
// added to a question typed and not yet asked, else in place of the last —
// and is ASKED at once, as Ask asks it (operator, 2026-11-11: "click to
// activate and automatically ask at the end of the speech, then
// automatically tts of the answer"; it was the reader's to ask until then). A browser that
// will not open a microphone for this page (plain http on the LAN: only an
// https page or localhost may) shows no microphone.
//
// OUT. The speaker on the answer reads it aloud sentence by sentence — the
// sentences as the browser's own Intl.Segmenter finds them (Unicode's
// UAX #29), a line at a time — each one /v1/audio/speech's, played in order.
// WHILE THE ANSWER IS WRITTEN (operator, 2026-11-08): a sentence goes to the
// node as soon as the stream has completed it, so the reading starts with the
// first and keeps up; the last is read when the stream ends. A question the
// microphone wrote has its answer read by itself; a typed one waits for the
// speaker. Tap it to stop: nothing more is fetched or played. The node strips
// the citations and chooses the voice (app/speech.py) — the reader's, where
// Settings › voice chose one (with the account, else in this browser).
(function () {
  'use strict';
  const RATE = 16000, AUTO_STOP_MS = 1500, MAX_MS = 60000;
  // THE PAGE'S ACTIVITY (operator, 2026-11-09; docs/notes/ask-card-workflow.md
  // spec 6): the microphone and audio playing keep the question open, so the
  // node resumes its corpus work only after five minutes with neither — one
  // ping a minute at most
  const ACTIVE_EVERY_MS = 60000;
  let pinged = 0;
  function active() {
    const now = Date.now(); if (now - pinged < ACTIVE_EVERY_MS) return; pinged = now;
    fetch('/api/ask/active', { method: 'POST', headers: { 'X-Louise-Client': 'web' } }).catch(() => {});
  }
  // A QUESTION BEING SPOKEN (operator, 2026-12-12): the tap that opens the
  // microphone tells the node, which pins its speech models for the clip and
  // loads the translator while the question is spoken (app/web.py
  // `ask_active`, starting=mic) — every tap, and it counts as the minute's ping
  function starting() {
    pinged = Date.now();
    fetch('/api/ask/active?starting=mic', { method: 'POST', headers: { 'X-Louise-Client': 'web' } }).catch(() => {});
  }
  // the energy check: loud is over FLOOR_MIN and over FLOOR_X times the
  // quietest window heard so far (the room's own level)
  const FLOOR_MIN = 0.012, FLOOR_X = 4;
  // A MICROPHONE THAT GIVES NOTHING IS SAID (operator, 2026-11-11: "when the
  // phone is connected to the car the mic of louise does not work"): no
  // sound at all after NO_SOUND_MS (the audio never started), or nothing but
  // digital silence after SILENT_MS (a microphone that is not on), ends the
  // recording with a plain line; a quiet one that is not silence goes to the
  // node after SILENT_MS, whose VAD says what is speech. Each recording's
  // outcome goes to the node's log (POST /ask/voice/report) — what the
  // browser opened, at what rate, what came — the one way to see a car's.
  const NO_SOUND_MS = 3000, SILENT_MS = 8000, DIGITAL_SILENCE = 1e-4;
  // THE MICROPHONE IS SHOWN RECORDING WHEN IT GIVES SOUND, NOT WHEN IT IS
  // OPENED (operator, on the car's hands-free, 2026-11-25: "most of the time
  // only the last part of the spoken sentence is written down"). On
  // Bluetooth the phone switches the car from its media profile to its call
  // profile only once the microphone is opened, and for a second or three
  // the track gives nothing, or samples that are all zero; the page showed
  // "recording" the instant it was opened, and the reader spoke into the
  // switch. So: the microphone turns red at the first window holding a
  // sample that is not zero (a microphone that is on is never exactly zero),
  // and until then says it is connecting. HIS CAR TAKES ABOUT FIVE SECONDS
  // (the same evening: waiting 5 s after the tap "does the trick"), so the
  // wait is not cut short at three: it ends at the first sound, or with the
  // recording itself — no window at all for NO_SOUND_MS and the second way
  // to record is tried, nothing but zeros for SILENT_MS and the reader is
  // told. WAKE_MAX_MS is that same bound, so nothing is shown recording
  // before it gives sound. What the wait cost is measured each time and goes
  // to the node with the recording's report (`wake_ms`, `first_ms`, `zero_ms`).
  const WAKE_MAX_MS = SILENT_MS;
  // the phone's own microphone: ready after this much audio, zeros or not;
  // a Bluetooth input is told by its label (the car's "Car hands-free")
  const PHONE_WAKE_MS = 150;
  const BLUETOOTH = /blue\s*tooth|\bbt\b|hands[- ]?free|\bcar\b|vehicle|\bsco\b|a2dp|airpods|buds/i;
  // a piece this short is read with the next (an "art." the segmenter cut off)
  const MIN_SENTENCE = 24;
  // A PIECE ENDING IN AN INITIAL OR A TITLE ends no sentence (operator,
  // 2026-11-08: "G. Cesare" read with a long pause after "G."): Unicode's
  // segmenter breaks after any full stop before a capital (UAX #29, SB11),
  // and ICU's abbreviation list (`ss=standard`) is not offered by
  // Intl.Segmenter. One letter, or a title before a name, is read with the
  // next piece; the node drops its stop (app/speech.py `_STOP_BEFORE_NAME`).
  // and the abbreviations a citation or a legal text writes before what it
  // names (architecture, 2026-11-26: "Abs." | "1 BGB", "Hrn." | "Meier",
  // "Smith v." | "Jones"): never a sentence's end
  const TITLES = new Set(('dr mr mrs ms prof st jr sr sig sigg dott ing avv arch geom rag on '
                          + 'mme mlle mgr pr hr fr frl sra srta '
                          + 'abs art artt nr hrn vgl cfr pag pp cap v vs cit ca '
                          + 'sez sec cod civ reg dir vol capt col gen lt rev gov sen').split(' '));
  const endsInName = p => {
    // an ordinal or a day ("am 1." | "Januar", "18." | "August"): the number
    // and what it counts are said together (architecture, 2026-11-26). It also
    // holds a real sentence's end after a small number ("He died at 64. His
    // son…"), as TITLES do after art/cap/cod: harmless — the two sentences are
    // read as one piece, with no pause between them, nothing lost or misread
    if (/(?:^|\s)\d{1,2}\.$/.test(p)) return true;
    const m = /(?:^|[\s(«"'“‘])([\p{L}]{1,5})\.$/u.exec(p);
    // one letter of either case ("G.", "z.", "B." — and so the last of a dotted
    // acronym, "U.S.", "e.g.", "z.B."), or a title
    return !!m && (m[1].length === 1 || TITLES.has(m[1].toLowerCase()));
  };
  // sentences being synthesized at once (pump)
  const IN_FLIGHT = 2;
  // HOW A READING IS CUT: in pieces sized from the node's measured speed
  // (THE FIRST SOUND WITHIN A SECOND, below `cut`; operator, 2026-11-26),
  // replacing the same day's first sentence read whole and 2026-11-08's cut
  // of a first sentence past 90 characters at its last , ; :.
  // a WAV of no samples: played in the tap, it lets the page play the rest (iOS)
  const SILENT = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQAAAAA=';
  const WORKLET = "class LouiseCapture extends AudioWorkletProcessor{constructor(){super();this.b=new Float32Array(2048);this.n=0}"
    + "process(i){const c=i[0]&&i[0][0];if(c){let k=0;while(k<c.length){const m=Math.min(c.length-k,this.b.length-this.n);"
    + "this.b.set(c.subarray(k,k+m),this.n);this.n+=m;k+=m;if(this.n===this.b.length){this.port.postMessage(this.b.slice(0));this.n=0}}}"
    + "return true}}registerProcessor('louise-capture',LouiseCapture)";
  const say = m => (typeof toast === 'function' ? toast(m) : console.warn(m));
  const pageLang = () => (typeof selectedLang === 'function' ? selectedLang() : null);

  // ---- the WAV the node takes -------------------------------------------
  // the recording as one buffer at `to` Hz: each output sample the mean of
  // the input samples it spans (a box filter before the decimation)
  function downsample(chunks, from, to) {
    let n = 0; for (const c of chunks) n += c.length;
    const all = new Float32Array(n); let o = 0;
    for (const c of chunks) { all.set(c, o); o += c.length; }
    if (from === to) return all;
    const ratio = from / to, out = new Float32Array(Math.floor(n / ratio));
    for (let i = 0; i < out.length; i++) {
      const a = Math.floor(i * ratio), b = Math.min(n, Math.max(a + 1, Math.floor((i + 1) * ratio)));
      let s = 0; for (let k = a; k < b; k++) s += all[k];
      out[i] = s / (b - a);
    }
    return out;
  }
  // RIFF/WAVE, PCM, mono, RATE Hz, 16 bits; a sample is round(x * 32768), clamped
  function wavBytes(x) {
    const buf = new ArrayBuffer(44 + 2 * x.length), v = new DataView(buf);
    const str = (at, s) => { for (let i = 0; i < s.length; i++) v.setUint8(at + i, s.charCodeAt(i)); };
    str(0, 'RIFF'); v.setUint32(4, 36 + 2 * x.length, true); str(8, 'WAVE');
    str(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, RATE, true); v.setUint32(28, 2 * RATE, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    str(36, 'data'); v.setUint32(40, 2 * x.length, true);
    for (let i = 0; i < x.length; i++) v.setInt16(44 + 2 * i, Math.max(-32768, Math.min(32767, Math.round(x[i] * 32768))), true);
    return buf;
  }

  // ---- the microphone ---------------------------------------------------
  const mic = document.getElementById('mic'), status = document.getElementById('mic-status');
  const AC = window.AudioContext || window.webkitAudioContext;
  // questionOn: a question of the page is being searched or answered
  let rec = null, busy = false, questionOn = false;
  // a long press just turned hands-free on or off: the click after it is not a tap
  let micHeld = false;
  // hands-free is on: the button stays live (a tap mutes it) whatever the question does
  let hfOn = false;

  // THE MICROPHONE'S THREE LOOKS (operator, 2026-11-12: "After speaking, the
  // button remains red; it shall instead turn grey while the query is
  // processed, then again of the base color when I can enter a new query"):
  // red while it records; grey and inert while what was said is written
  // down AND while the question runs (ask.html `go`), 'wait'; its base
  // colour when a new question can be spoken.
  function micState(kind, text) {
    if (!mic) return;
    mic.classList.toggle('rec', kind === 'rec');
    mic.classList.toggle('waking', kind === 'wake');
    mic.setAttribute('aria-pressed', kind === 'rec' || kind === 'wake' ? 'true' : 'false');
    mic.disabled = !hfOn && (kind === 'busy' || kind === 'wait');
    mic.title = hfOn ? 'hands-free: tap to mute or listen again, hold to turn it off'
      : kind === 'rec' || kind === 'wake' ? 'tap to cancel the recording'
      : kind === 'wait' ? 'the microphone comes back once the question is answered'
      : 'tap: speak the question; hold: hands-free';
    if (status) { status.textContent = text || ''; status.hidden = !text; }
  }
  // at rest: grey while a question runs, else ready
  function rest() { micState(questionOn ? 'wait' : 'idle'); }
  function clock(ms) { const s = Math.floor(ms / 1000); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); }

  function onSamples(r, buf) {
    if (rec !== r || r.mode === 'recorder') return;
    r.chunks.push(buf);
    hear(r, buf, r.rate);
  }
  // the energy check on a window of samples, for either way of recording;
  // true once it ended the recording
  function hear(r, buf, rate) {
    r.frames++;
    let e = 0, top = 0;
    for (let i = 0; i < buf.length; i++) { e += buf[i] * buf[i]; const a = Math.abs(buf[i]); if (a > top) top = a; }
    if (top > r.peak) r.peak = top;
    const rms = Math.sqrt(e / (buf.length || 1)), ms = buf.length * 1000 / rate;
    // the first window at all, and the first that is not all zeros: the
    // microphone's route is up, and the page says so (`wake`)
    if (r.first_ms === null) r.first_ms = Math.round(performance.now() - r.opened);
    // THE PHONE'S OWN MICROPHONE IS LIVE AT ITS FIRST WINDOW (operator,
    // 2026-11-28: "it doesn't turn red and it doesn't beep until the first
    // sound is heard"): its noise suppression gives exact zeros until speech
    // — zero_ms within 30-200 ms of wake_ms on every recording that day, and
    // one that never woke — so waiting for a non-zero sample waited for the
    // reader's voice. Only a Bluetooth route (a car's, a headset's call
    // profile, ~5 s of zeros while it switches) waits for its first sound.
    if (!r.live) {
      if (top > 0 || (!r.bluetooth && r.ms + ms >= PHONE_WAKE_MS)) { r.live = true; wake(r, top > 0 ? 'sound' : 'route'); }
      else r.zero_ms += ms;
    }
    // the ready tone as the microphone hears it, on the AUDIO's own clock
    // (`r.ms`, where this window starts): neither speech nor the floor
    // The FLOOR still follows its minimum there: speech that starts inside
    // the window would otherwise set the first counted floor at speech level,
    // and "loud" then needs 4x speech — its end was lost (architecture,
    // 2026-11-26: 3 s of speech stopped at 2,322 ms). The tone only raises
    // the level, so a minimum is safe.
    if (r.deaf_end_ms != null && r.ms < r.deaf_end_ms) {
      r.floor = r.floor === null ? rms : Math.min(r.floor, rms);
      r.ms += ms; return false;
    }
    const loud = rms > Math.max(FLOOR_MIN, FLOOR_X * (r.floor === null ? 0 : r.floor));
    r.floor = r.floor === null ? rms : Math.min(r.floor, rms);
    r.ms += ms;
    if (loud) { r.heard = true; r.quiet = 0; } else if (r.heard) r.quiet += ms;
    if (!r.heard && r.ms >= SILENT_MS) {
      if (r.peak < DIGITAL_SILENCE) { fail(r, 'silent', 'the microphone sends only silence — ' + CAR_HINT); return true; }
      r.why = 'quiet'; stop(); return true;    // not silence: the node's VAD hears what is speech
    }
    if ((r.heard && r.quiet >= AUTO_STOP_MS) || r.ms >= MAX_MS) { r.why = r.heard ? 'speech' : 'longest'; stop(); return true; }
    return false;
  }

  // THE SECOND WAY TO RECORD (operator, 2026-11-11, the car: "Mic: no sound
  // at all"): WebAudio is clocked by the AUDIO OUTPUT — a car that takes the
  // phone's audio for its Bluetooth, or a route that stalls, leaves the
  // context running no callback, and not one sample comes. MediaRecorder
  // records the microphone's track itself, whatever the output does; what it
  // recorded is decoded by an OfflineAudioContext (no device either) at RATE,
  // the end of speech found by the same energy check every RECORDER_SLICE_MS
  // on what came since, and the same WAV goes to the node.
  const OAC = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  const RECORDER_SLICE_MS = 500, WINDOW = 2048;
  function viaRecorder(r) {
    if (!window.MediaRecorder || !OAC || !r.stream.getAudioTracks().some(t => t.readyState === 'live')) return false;
    let mr; try { mr = new MediaRecorder(r.stream); } catch (e) { return false; }
    try { if (r.src) r.src.disconnect(); if (r.node) r.node.disconnect(); } catch (e) { /* already */ }
    r.mode = 'recorder'; r.mr = mr; r.parts = []; r.done = 0; r.decodeFails = 0; r.ctxWas = r.ctx ? r.ctx.state : null;
    mr.ondataavailable = e => { if (e.data && e.data.size) { r.parts.push(e.data); if (rec === r) listen(r); } };
    try { mr.start(RECORDER_SLICE_MS); } catch (e) { r.mode = null; return false; }
    clearTimeout(r.watch);
    r.watch = setTimeout(() => {
      if (rec === r && !r.parts.length) fail(r, 'no sound', 'the microphone gives the page no sound — ' + CAR_HINT);
    }, NO_SOUND_MS);
    return true;
  }
  async function decoded(r) {
    const blob = new Blob(r.parts, { type: r.mr.mimeType || 'audio/webm' });
    const ab = await new OAC(1, RATE, RATE).decodeAudioData(await blob.arrayBuffer());
    return ab.getChannelData(0);           // resampled to RATE by the decoder (Web Audio's decodeAudioData)
  }
  async function listen(r) {
    if (r.decoding) return;
    r.decoding = true;
    try {
      const pcm = await decoded(r);
      r.decoded_ms = pcm.length * 1000 / RATE;
      while (rec === r && r.done + WINDOW <= pcm.length) {
        const w = pcm.subarray(r.done, r.done + WINDOW); r.done += WINDOW;
        if (hear(r, w, RATE)) break;
      }
    } catch (e) { r.decodeFails++; }      // a piece not yet decodable: the next slice, or the tap
    finally { r.decoding = false; }
  }
  // what the recorder holds once it has stopped
  async function recorded(r) {
    if (r.mr.state !== 'inactive') {
      await new Promise(done => { r.mr.addEventListener('stop', done, { once: true });
                                  try { r.mr.stop(); } catch (e) { done(); } });
    }
    try { return r.parts.length ? await decoded(r) : new Float32Array(0); } catch (e) { return new Float32Array(0); }
  }
  const CAR_HINT = 'on a car\'s or a headset\'s Bluetooth the phone may keep the microphone for it: '
                 + 'disconnect it, or type the question (this was sent to the node to look into)';

  // what the browser gave: the device, its settings, the audio's rate and state
  function micInfo(r) {
    const t = r.stream && r.stream.getAudioTracks()[0];
    let set = {}; try { set = t && t.getSettings ? t.getSettings() : {}; } catch (e) { /* none */ }
    return { label: t ? t.label : null, ready: t ? t.readyState : null, muted: t ? t.muted : null, mutes: r.mutes,
             rate: set.sampleRate ?? null, channels: set.channelCount ?? null, ec: set.echoCancellation ?? null,
             ns: set.noiseSuppression ?? null, agc: set.autoGainControl ?? null,
             ctx_rate: r.ctx ? r.ctx.sampleRate : null, ctx_state: r.ctx ? r.ctx.state : null,
             frames: r.frames, ms: Math.round(r.ms), peak: Math.round(r.peak * 1e5) / 1e5, heard: r.heard,
             first_ms: r.first_ms, wake_ms: r.wake_ms, zero_ms: Math.round(r.zero_ms), woke: r.woke,
             mode: r.mode || 'webaudio', ctx_was: r.ctxWas ?? null, parts: r.parts ? r.parts.length : null,
             decode_fails: r.decodeFails ?? null, mime: r.mr ? r.mr.mimeType : null,
             tone: toneLast, deaf_end_ms: r.deaf_end_ms ?? null,
             inputs: r.inputs, ua: navigator.userAgent };
  }
  function report(outcome, info) {
    try {
      fetch('/api/ask/voice/report', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                   body: JSON.stringify({ outcome, ...info }) }).catch(() => {});
    } catch (e) { /* the report is never in the way */ }
  }
  // the recording ends without a question: said, released, reported
  // A SECOND TAP ABORTS (operator, 2026-11-28: "a second tap while it's
  // recording aborts the recording and the mic goes back to idle"): nothing
  // is sent, nothing asked; the recording's end of speech still sends it
  function abortRec() {
    const r = rec; if (!r) return;
    const info = micInfo(r);
    rec = null; release(r); busy = false; rest();
    report('aborted', info);
  }
  function fail(r, outcome, text) {
    if (rec !== r) return;
    const info = micInfo(r);
    rec = null; release(r); rest(); say(text);
    report(outcome, info);
  }

  async function start() {
    stopReading(); auto = false;         // the microphone would hear the answer
    unlock();                            // inside the tap: the answer may be read later
    toneUnlock();                        // inside the tap: the ready tone may sound
    prefetchFillers();                   // the phrases that will cover this question's wait
    toneLast = null;                     // this recording's tone, not the last one's
    toneUse++;                           // a re-tap: the last recording's release keeps its hands off the context
    busy = true; micState('busy', 'opening the microphone…'); starting();
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    } catch (e) {
      busy = false; rest();
      // no recording, no release(): the tone's context sleeps here
      if (toneCtx && toneCtx.state === 'running') toneCtx.suspend().catch(() => {});
      report('not opened: ' + ((e && (e.name || e.message)) || e), { ua: navigator.userAgent });
      say(e && e.name === 'NotAllowedError'
        ? 'the microphone is not allowed for this page — allow it in the browser to speak a question'
        : 'no microphone could be opened (' + ((e && (e.message || e.name)) || e) + ')');
      return;
    }
    const r = { stream, ctx: null, src: null, node: null, chunks: [], rate: 0,
                ms: 0, quiet: 0, heard: false, floor: null, tick: null,
                frames: 0, peak: 0, mutes: 0, why: null, watch: null, inputs: null, max: null,
                mode: null, mr: null, parts: null,
                // when the browser gave the microphone, and what came after:
                // the first window, the first sound, the zeros before it
                opened: performance.now(), first_ms: null, wake_ms: null, zero_ms: 0, live: false,
                woke: null, shown: false, waking: null };
    const track = stream.getAudioTracks()[0];
    // the route the browser gave: a Bluetooth one waits for its first sound
    r.bluetooth = BLUETOOTH.test((track && track.label) || '');
    if (track) {
      track.addEventListener('mute', () => { r.mutes++; });
      track.addEventListener('ended', () => fail(r, 'ended', 'the microphone was taken away from the page — ' + CAR_HINT));
    }
    navigator.mediaDevices.enumerateDevices().then(ds => {
      r.inputs = ds.filter(d => d.kind === 'audioinput').map(d => d.label || '?');
    }).catch(() => {});
    try {
      // THE AUDIO AT THE MICROPHONE'S OWN RATE: a Bluetooth car or headset
      // gives 16 or 8 kHz, and a browser that cannot join two rates
      // (Firefox: "different sample-rate is currently not supported") then
      // records nothing; the page's downsample takes any rate to RATE
      let ctx = null;
      const want = track && track.getSettings ? track.getSettings().sampleRate : null;
      if (want) { try { ctx = new AC({ sampleRate: want }); } catch (e) { ctx = null; } }
      ctx = r.ctx = ctx || new AC();
      r.src = ctx.createMediaStreamSource(stream); r.rate = ctx.sampleRate;
      if (ctx.audioWorklet && window.AudioWorkletNode) {
        const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
        try {
          await ctx.audioWorklet.addModule(url);
          r.node = new AudioWorkletNode(ctx, 'louise-capture', { numberOfOutputs: 1, outputChannelCount: [1] });
          r.node.port.onmessage = e => onSamples(r, e.data);
        } catch (e) { r.node = null; } finally { URL.revokeObjectURL(url); }
      }
      if (!r.node) {   // a browser without AudioWorklet
        r.node = ctx.createScriptProcessor(4096, 1, 1);
        r.node.onaudioprocess = e => onSamples(r, new Float32Array(e.inputBuffer.getChannelData(0)));
      }
      r.src.connect(r.node); r.node.connect(ctx.destination);   // silent: nothing is written to the output
      if (ctx.state === 'suspended') { try { await ctx.resume(); } catch (e) { /* it runs or it does not */ } }
    } catch (e) {
      const info = micInfo(r);
      release(r); busy = false; rest();
      say('the microphone could not be recorded (' + ((e && (e.message || e.name)) || e) + ')');
      report('failed: ' + ((e && (e.name || e.message)) || e), info);
      return;
    }
    rec = r; busy = false;
    // no sound at all: the audio is woken once, then recorded the second way
    // (viaRecorder), and only where that cannot start is the reader told
    r.watch = setTimeout(() => {
      if (rec !== r || r.frames) return;
      if (r.ctx && r.ctx.state !== 'running') r.ctx.resume().catch(() => {});
      r.watch = setTimeout(() => {
        if (rec !== r || r.frames) return;
        if (!viaRecorder(r)) fail(r, 'no sound', 'the microphone gives the page no sound — ' + CAR_HINT);
      }, NO_SOUND_MS / 2);
    }, NO_SOUND_MS);
    // the longest recording, whatever comes or does not
    r.max = setTimeout(() => { if (rec === r) { r.why = 'longest'; stop(); } }, MAX_MS + 2000);
    // NOT YET SHOWN RECORDING: at its first sound (`hear`), or after
    // WAKE_MAX_MS of none
    if (!r.shown) {
      micState('wake', 'the microphone is connecting (a car or a headset takes a few seconds) — speak when it turns red');
      r.waking = setTimeout(() => wake(r, 'timeout'), WAKE_MAX_MS);
    }
  }

  // the microphone gives sound (or WAKE_MAX_MS passed): shown recording, its
  // clock started; once a recording
  function wake(r, how) {
    if (r.shown) return;
    r.shown = true; r.woke = how;
    r.wake_ms = Math.round(performance.now() - r.opened);
    clearTimeout(r.waking);
    if (rec !== r) return;                     // ended meanwhile (a tap-stop too)
    const t0 = performance.now();
    const show = () => { if (rec === r) micState('rec', 'recording ' + clock(performance.now() - t0) + ' — tap the microphone to stop'); };
    show(); r.tick = setInterval(show, 250);
    // the ready tone says it without the screen, once the microphone is red —
    // and only for a microphone that gives sound: not after WAKE_MAX_MS of
    // nothing. The microphone hears it: its windows are not counted (`hear`)
    if ((how === 'sound' || how === 'route') && readyTone()) r.deaf_end_ms = deafEnd(r);
  }

  // THE READY TONE (operator, 2026-11-26: "Send a gentle ping when the
  // microphone is ready (both car and no car) so the user knows when to talk
  // without watching the screen"): one short soft tone when the microphone
  // turns red (`wake`), on the phone and on a car's hands-free alike. Its own
  // context, opened in the tap — the capture's is clocked by the output and
  // may run no callback on a car (THE SECOND WAY TO RECORD). Web Audio's
  // OscillatorNode, nothing fetched. False where the browser gives no sound
  // (a context that is not running: suspended, interrupted, closed). Named a
  // TONE: "ping" is the voice ping (app/voice_ping.py) and /ask/active's.
  // PLAYED, NEVER HEARD (operator, 2026-11-27: "the ping when the microphone
  // is ready is never playing"): every report since the tone was added says
  // its context was running and it played (Android 10, Chrome) — at −18 dBFS
  // for 160 ms, the instant the microphone gave sound, which is when Android
  // moves the audio to its call mode and the media output is ducked or sent
  // to the earpiece. Now −8 dBFS for 220 ms, TONE_DELAY_MS after the
  // microphone is live, the route settled; the microphone stays deaf to it
  // for that much longer (`deafEnd`).
  // AND HEARD (operator, 2026-11-28: "make it fucking hearable!"): near full
  // scale, −1 dBFS, 300 ms
  const TONE_MS = 300, TONE_HZ = 880, TONE_GAIN = 0.9, TONE_DELAY_MS = 350;
  // the microphone hears the tone after the output's latency and the route's
  // (Bluetooth: 100-300 ms) and the capture's own buffering (a worklet window
  // of 2048 samples, ~46 ms); its windows are not counted until the audio
  // captured when it was played, plus that latency, the margin for the route
  // and the buffering, and the tone with its tail, have passed (`deafEnd`:
  // ~700 ms, before the reader has begun to speak). Measured in a loopback at
  // coupling 0.5 (tests/browser/ask_voice.js 23): 150 ms of margin let a tone
  // heard 300 ms late through as speech.
  const TONE_MARGIN_MS = 400, TONE_TAIL_MS = 280;
  let toneCtx = null, toneCount = 0, toneLast = null, toneUse = 0;
  function toneUnlock() {
    if (!AC) return;
    try { if (!toneCtx || toneCtx.state === 'closed') toneCtx = new AC(); toneCtx.resume().catch(() => {}); }
    catch (e) { toneCtx = null; }
  }
  function toneLatencyMs() {
    if (!toneCtx) return 0;
    const l = toneCtx.outputLatency || toneCtx.baseLatency || 0;
    return Math.round(l * 1000);
  }
  function readyTone() {
    toneLast = { state: toneCtx ? toneCtx.state : null, latency_ms: toneLatencyMs(), played: false };
    if (!toneCtx || toneCtx.state !== 'running') return false;
    try {
      const t = toneCtx.currentTime + TONE_DELAY_MS / 1000, osc = toneCtx.createOscillator(), g = toneCtx.createGain();
      osc.type = 'sine'; osc.frequency.value = TONE_HZ;
      g.gain.setValueAtTime(0, t);
      g.gain.linearRampToValueAtTime(TONE_GAIN, t + 0.02);            // no click at the start
      g.gain.exponentialRampToValueAtTime(0.0001, t + TONE_MS / 1000);  // a soft end
      osc.connect(g); g.connect(toneCtx.destination);
      osc.start(t); osc.stop(t + TONE_MS / 1000 + 0.02);
      toneCount++; toneLast.played = true;
      try { window.dispatchEvent(new CustomEvent('louise-ready-tone')); } catch (e) { /* none */ }
      return true;
    } catch (e) { return false; }
  }
  // where, on the recording's own clock (ms of audio), the tone as heard ends:
  // the audio captured so far — the worklet's windows as they come; the
  // recorder's decoded length and the slice still being recorded — plus the
  // output's latency, a margin, and the tone with its tail
  function deafEnd(r) {
    const captured = r.mode === 'recorder' ? Math.max(r.ms, r.decoded_ms || 0) + RECORDER_SLICE_MS : r.ms;
    return captured + TONE_DELAY_MS + toneLatencyMs() + TONE_MARGIN_MS + TONE_TAIL_MS;
  }

  function release(r) {
    // the tone's context sleeps between recordings (the next tap resumes it)
    // — unless a new tap came meanwhile, whose microphone may still be opening
    const use = toneUse;
    setTimeout(() => { if (use === toneUse && !rec && toneCtx && toneCtx.state === 'running') toneCtx.suspend().catch(() => {}); },
               TONE_MS + 500);
    clearInterval(r.tick); clearTimeout(r.watch); clearTimeout(r.max); clearTimeout(r.waking);
    if (r.mr && r.mr.state !== 'inactive') { try { r.mr.stop(); } catch (e) { /* already */ } }
    try { if (r.src) r.src.disconnect(); if (r.node) r.node.disconnect(); } catch (e) { /* already */ }
    for (const t of r.stream.getTracks()) t.stop();
    if (r.ctx) r.ctx.close().catch(() => {});
  }

  async function stop() {
    const r = rec; if (!r) return;
    let toAsk = false;
    const why = r.why || 'tap';
    rec = null;
    let pcm;
    if (r.mode === 'recorder') {
      busy = true; micState('busy', 'writing down what you said…');
      clearInterval(r.tick); clearTimeout(r.watch); clearTimeout(r.max);
      pcm = await recorded(r);
      release(r);
    } else { release(r); pcm = downsample(r.chunks, r.rate, RATE); }
    const info = micInfo(r);
    if (!pcm.length) {
      rest(); say('no sound came from the microphone — ' + CAR_HINT);
      report('no sound', info);
      return;
    }
    busy = true; micState('busy', 'writing down what you said…');
    const fd = new FormData();
    fd.append('file', new Blob([wavBytes(pcm)], { type: 'audio/wav' }), 'question.wav');
    fd.append('response_format', 'json');
    const lang = pageLang(); if (lang) fd.append('language', lang);
    try {
      const resp = await fetch('/v1/audio/transcriptions', { method: 'POST', headers: { 'X-Louise-Client': 'web' }, body: fd });
      const d = await resp.json().catch(() => ({}));
      info.stop = why; info.vad = resp.headers.get('Louise-VAD');
      if (!resp.ok) throw new Error((d.error && d.error.message) || d.detail || resp.statusText);
      const text = String(d.text || '').trim();
      if (!text) {
        say('no speech was heard — tap the microphone and speak again');
        report('no speech', info);
        return;
      }
      report('heard', { ...info, chars: text.length });
      // a question typed and not yet asked is added to; the one already
      // asked is replaced by the new one
      const q = document.getElementById('q'), prior = q.value.trim();
      q.value = prior && prior !== lastAsked ? q.value.replace(/\s*$/, ' ') + text : text;
      if (typeof window.fitQuestion === 'function') window.fitQuestion();   // the box fits what was dictated
      dictated = q.value.trim();         // asked as it is, a spoken question (asking)
      // NOT FOCUSED (operator, 2026-11-12: "Hitting the button to speak makes
      // the keyboard appear; wrong, it shall appear only by clicking in the
      // text box"): a phone opens its keyboard on focus, and the spoken
      // question is asked by itself — the box only shows it
      toAsk = true;
    } catch (e) {
      say('what you said could not be written down: ' + (e.message || e));
      report('not written down: ' + (e.message || e), info);
    } finally { busy = false; rest(); }
    // HANDS-FREE (operator, 2026-11-11: "click to activate and automatically
    // ask at the end of the speech, then automatically tts of the answer"):
    // the spoken question is asked as Ask would ask it — the page's switch
    // decides search or answer — and its answer is read by itself (asking)
    if (toAsk && typeof window.go === 'function') window.go();
  }

  if (mic) {
    if (window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && AC) {
      mic.hidden = false;
      mic.addEventListener('click', () => {
        if (micHeld) { micHeld = false; return; }           // a long press, done at its own time
        // hands-free on: the tap mutes or unmutes it (operator, 2026-11-28)
        if (hf) { hfMute(!hf.muted); return; }
        if (busy || (questionOn && !rec)) return; rec ? abortRec() : start();
      });
    } else {
      mic.remove();
      console.info('Louise: no microphone on this page — a browser opens one only for an https page or localhost');
    }
  }

  // ---- the answer, read aloud -------------------------------------------
  const speak = document.getElementById('speak');
  // reading: the one in progress; answerLang: the language of the text shown
  // (null: as the model wrote it); writing: the answer is streaming; auto:
  // the next answer is read by itself; dictated: what the microphone left in
  // the box; player: the page's one audio element
  let reading = null, answerLang = null, writing = false, auto = false, dictated = null, player = null;
  // the question the page last searched or asked: a new spoken one replaces it
  let lastAsked = null;
  // THE ANSWER MADE INTO SPEECH AS IT ARRIVES (operator, 2026-11-09: "keep
  // processing the answer as it arrives (TTS buffering)"): a reading that
  // is not played yet — its sentences asked for as the stream completes
  // them — taken over by the tap, which then plays what is already made.
  // The node keeps every sentence made (app/speech.py, the fast drive), so a
  // stop and a start again ask for nothing twice.
  let ahead = null;
  const live = r => reading === r || ahead === r;
  // THE READING'S TIMES (2026-11-08: "it takes a long time to start and it
  // takes long pauses" — measured before anything is changed): ms since Ask
  // was pressed — the answer's first and last word, and per sentence when it
  // was cut, sent, received, played and ended, with the node's own synthesis
  // time and the clip's length (`Server-Timing`). `louiseVoice.timeline()`.
  const now = () => Math.round(performance.now());
  let times = { asked: null, first: null, last: null, started: [], taps: [], items: [] };

  // the answer AS WRITTEN (ask.html `answerSource`): the page shows its
  // Markdown formatted, the node drops the marks before reading (app/speech.py)
  const answerText = () => {
    if (typeof window.answerSource === 'function') return window.answerSource();
    const b = document.getElementById('answer'); return b ? b.textContent : '';
  };
  const collapse = line => line.replace(/\s+/g, ' ').trim();

  // one line's sentences (its whitespace collapsed), each with where it ends
  // in `t`: the segmenter's pieces, a piece under MIN_SENTENCE read with the
  // next, a short last piece with the one before
  function lineSentences(t, lang) {
    const seg = window.Intl && Intl.Segmenter ? new Intl.Segmenter(lang || undefined, { granularity: 'sentence' }) : null;
    let parts = seg ? [...seg.segment(t)].map(s => [s.segment.trim(), s.index + s.segment.length])
                    : [...t.matchAll(/[^.!?…。！？]+(?:[.!?…。！？]+["'»”)\]]*\s*|$)/g)].map(m => [m[0].trim(), m.index + m[0].length]);
    if (!parts.length) parts = [[t, t.length]];
    const out = []; let carry = '';
    for (const [p, end] of parts) {
      if (!p) continue;
      const s = carry ? carry + ' ' + p : p;
      if (s.length < MIN_SENTENCE || endsInName(s)) { carry = s; continue; }
      out.push({ text: s, end }); carry = '';
    }
    if (carry) {
      const last = out[out.length - 1];
      if (last && last.text.length + carry.length < 400) { last.text += ' ' + carry; last.end = t.length; }
      else out.push({ text: carry, end: t.length });
    }
    return out;
  }
  function sentences(text, lang) {
    const out = [];
    for (const line of String(text || '').split(/\n+/)) for (const s of lineSentences(collapse(line), lang)) out.push(s.text);
    return out;
  }

  // THE SENTENCES OF A TEXT STILL BEING WRITTEN (operator, 2026-11-08):
  // those after the reading's place — `r.at`, where its line starts in the
  // text, and `r.off`, in that line collapsed — that are final, and the place
  // moved past them. A line followed by a newline is final; in the open line,
  // every sentence but the last: one is complete only once a later one has
  // begun and is long enough not to be read with it (MIN_SENTENCE) — never
  // half of one. Once the answer has ended, all that is left. The rule of
  // `sentences`, so an answer read as it streams is read in the same pieces.
  function cut(r, text, ended) {
    const out = [];
    for (;;) {
      const nl = text.indexOf('\n', r.at), open = nl < 0;
      const ss = lineSentences(collapse(text.slice(r.at, open ? text.length : nl)).slice(r.off), r.lang);
      const fin = open && !ended ? ss.slice(0, -1) : ss;
      for (const s of fin) out.push(s.text);
      if (open) { if (fin.length) r.off += fin[fin.length - 1].end; return out; }
      r.at = nl + 1; r.off = 0;
    }
  }

  // THE FIRST SOUND WITHIN A SECOND (operator, 2026-11-26: "Knowing the
  // processing time at 16 steps (first sentence only), process enough so
  // that the speech starts within 1 second. The next speech chunk after the
  // first must start with a proper gap from the previous one (you know
  // already if the first cut is at a gap between 2 words, a comma, semi comma
  // or full stop)"; replacing the same day's "first sentence whole"). The
  // reading goes in PIECES: the first sized so the node makes it in
  // FIRST_SOUND_MS at the first piece's steps (app/speech.py
  // `reading_steps`: 16, then 20, 24, 28, 32), each next sized so it is made
  // while the one before plays; a piece is cut at the best boundary that
  // fits — a full stop, a ; or :, a comma, else a gap between two words —
  // and the next starts after that boundary's own pause (GAP_MS), the
  // silence the model put at the cut trimmed first (`trimWav`). Sentences
  // that fit go whole, as before.
  // THE RATES are measured: each clip's Server-Timing (`synth`, `audio`,
  // `steps`) updates them, kept in this browser (RATES_KEY); until then the
  // node's own of 2026-11-26 (114 chars at 32 steps: 4.6 s made, 8.1 s of
  // sound; architecture: ~24 ms a char at 16 steps).
  const FIRST_SOUND_MS = 1000, NET_MS = 120, MIN_PIECE = 12, RAMP = 4;
  const GAP_MS = { word: 0, comma: 180, clause: 300 };
  const RATES_KEY = 'louise-voice-rates';
  const RATES0 = { per_step_char: 1.5, overhead: 150, audio_char: 71, full: 32 };
  let rates = { ...RATES0 };
  try { const k = JSON.parse(localStorage.getItem(RATES_KEY) || 'null'); if (k && typeof k === 'object') rates = { ...rates, ...k }; } catch (e) {}
  // A SAMPLE FAR SLOWER THAN PREDICTED IS NOT SPEED: `synth` holds a cold
  // load or a wait for the card (architecture, 2026-11-26: one 14 s clip took
  // the rate from 1.5 to 11.9 and a dozen later pieces to the floor); one over
  // OUTLIER_X times the prediction is not learned from
  const OUTLIER_X = 3;
  // — an ISOLATED one: a second in a row is the node's speed now, and is
  // learned (architecture, 2026-11-26: a node steadily 3x slower was never
  // learned). The sound's rate is learned from every clip.
  let outlier = false;
  function learn(t) {
    if (rates.fixed || !t || !(t.chars > 0)) return;
    if (t.audio > 0) rates.audio_char = 0.7 * rates.audio_char + 0.3 * (t.audio / t.chars);
    if (t.steps > 0 && t.synth > 0 && !t.cache) {
      const one = Math.max(0.05, (t.synth - rates.overhead) / (t.chars * t.steps));
      const far = one > OUTLIER_X * rates.per_step_char;
      if (!far || outlier) {
        rates.per_step_char = 0.7 * rates.per_step_char + 0.3 * one;
        rates.full = Math.max(rates.full === RATES0.full ? 0 : rates.full, t.steps, 2 * (t.steps - RAMP * (t.n || 0)));
      }
      outlier = far && !outlier;
    }
    try { localStorage.setItem(RATES_KEY, JSON.stringify(rates)); } catch (e) {}
  }
  // THE RATES OF ONE ANSWER: taken once when it is asked (`asking`), so every
  // reading of it — stopped and started again, read again — is cut in the
  // same pieces and finds the node's kept clips (operator, 2026-11-09: "keep
  // the buffering available even when I stop/start the speech"); what is
  // learned meanwhile sizes the next answer
  let answerRates = null;
  // the steps the node makes piece n at (app/speech.py `reading_steps`)
  const stepsOf = (n, k = rates) => Math.min(k.full, Math.floor(k.full / 2) + RAMP * n);
  // THE LEAD: a reading's pieces are made one after the other and played one
  // after the other; `plan` predicts, per reading, when the last piece will
  // be made (`made`) and when its playing and pause will end (`free`). Piece
  // n may take what is left of that lead: the first, FIRST_SOUND_MS; each
  // next, the time from the last made to the last played — which grows as
  // the pieces before play (architecture, 2026-11-26: a budget from the one
  // piece before alone stuck at its floor after a short one, and cut a 175
  // character sentence in 9).
  function budget(n, p, k = rates) {
    const per = k.per_step_char * stepsOf(n, k);
    const time = n === 0 ? FIRST_SOUND_MS - NET_MS - k.overhead : (p.free - p.made) - k.overhead;
    return Math.max(MIN_PIECE * 2, Math.floor(time / per));
  }
  // the lead after piece n of `chars`, cut at `gap`
  function planned(p, n, chars, gap, k = rates) {
    const make = k.overhead + k.per_step_char * stepsOf(n, k) * chars;
    const made = p.made + make, play = Math.max(made, p.free);
    return { made, free: play + chars * k.audio_char + (GAP_MS[gap] || 0) };
  }
  // the boundary after s[0..i): its kind, strongest first
  const RANK = { sentence: 4, clause: 3, comma: 2, word: 1 };
  // the punctuation of languages written without spaces between words: a
  // cut there needs no space after it
  const WIDE_CLAUSE = '；：', WIDE_COMMA = '，、';
  function kindAt(s, i) {
    const c = s[i - 1];
    if (c === ';' || c === ':' || WIDE_CLAUSE.includes(c)) return 'clause';
    if (c === ',' || WIDE_COMMA.includes(c)) return 'comma';
    return 'word';
  }
  // NEVER AFTER A FULL STOP INSIDE A SENTENCE (architecture, 2026-11-26: "Ai
  // sensi dell'art." | "5 del decreto", "Lo storico G." | "Cesare" — the
  // operator's 2026-11-08 "G. Cesare" defect): a stop that ends a sentence
  // is already the segmenter's boundary, so one inside is an abbreviation, an
  // initial or a number's, and the gap after it is not a place to cut
  const INNER_STOP = /[.!?…]["'»”)\]]*$/;
  // s cut within `max` characters at its best boundary: [piece, rest, kind, at,
  // restAt], or null where none is final yet. A strong boundary in the last
  // two thirds of the budget is taken before a weaker later one; only a gap
  // with a word after it counts (the stream may not have written it yet).
  // where sentences start in s, as the segmenter tells them: a stop there,
  // after no abbreviation, ENDS a sentence — the stream's open text holds a
  // finished sentence and the first words of the next (architecture,
  // 2026-11-26: "La legge lo vieta. Il" | "divieto vale…")
  function starts(s) {
    const out = new Set();
    try {
      if (window.Intl && Intl.Segmenter) {
        for (const g of new Intl.Segmenter(undefined, { granularity: 'sentence' }).segment(s)) out.add(g.index);
        return out;
      }
    } catch (e) { /* the regex below */ }
    for (const m of s.matchAll(/[.!?…]["'»”)\]]*\s+(?=\S)/g)) out.add(m.index + m[0].length);
    return out;
  }
  function split(s, max, open = false) {
    let best = null, first = null;
    const begin = starts(s);
    for (let i = MIN_PIECE; i < s.length - 1; i++) {
      if (best && i > max) break;
      // a gap between two words, or the place after wide punctuation
      const wide = (WIDE_CLAUSE + WIDE_COMMA).includes(s[i - 1]) && s[i] !== ' ';
      if (s[i] !== ' ' && !wide) continue;
      const restAt = wide ? i : i + 1;
      // a rest too short to be a piece of its own ("[1].") is read with this
      // one — of text that is final: the stream's open sentence has more coming
      if (!open && s.slice(restAt).replace(/\[\d+\]/g, '').trim().length < MIN_PIECE) continue;
      const head = s.slice(0, i);
      let kind;
      if (INNER_STOP.test(head)) {
        // a stop: a sentence's end where the segmenter starts one after it,
        // and no abbreviation or initial precedes it; else never a cut
        if (endsInName(head) || !begin.has(restAt)) continue;
        kind = 'sentence';
      } else {
        if (endsInName(head)) continue;
        kind = kindAt(s, i);
      }
      if (i > max) { first = { i, kind, restAt }; break; }   // none fits: the first allowed past the budget
      const key = [i >= max / 3 ? RANK[kind] : 0, i];
      if (!best || key[0] > best.key[0] || (key[0] === best.key[0] && key[1] > best.key[1])) best = { i, kind, key, restAt };
    }
    const at = best || first;
    if (!at) return null;
    return [s.slice(0, at.i).trim(), s.slice(at.restAt).trim(), at.kind, at.i, at.restAt];
  }
  // a WAV of 16-bit PCM with the silence the model left at the cut trimmed
  // (at its start, its end or both), TRIM_KEEP_MS of it kept; anything else,
  // or a clip that would be left almost empty, as it came
  // THE ENGINE'S OWN SILENCE THRESHOLD, -50 dBFS (OmniVoice's remove_silence,
  // deploy/localai/patches/staged/0009): a fading last syllable is speech
  // well below -34 dBFS, and a higher threshold cut it (operator, 2026-11-26:
  // "the last word is cut ... the volume is fading out but while there is
  // still speech"); 40 ms kept beyond the last sample above it
  const TRIM_LEVEL = 32768 * Math.pow(10, -50 / 20), TRIM_KEEP_MS = 40;
  function trimWav(buf, start, end) {
    try {
      const v = new DataView(buf);
      if (v.getUint32(0, false) !== 0x52494646 || v.getUint32(8, false) !== 0x57415645) return buf;
      let at = 12, fmt = null, data = null;
      while (at + 8 <= buf.byteLength) {
        const id = v.getUint32(at, false), size = v.getUint32(at + 4, true);
        if (id === 0x666d7420) fmt = { ch: v.getUint16(at + 10, true), rate: v.getUint32(at + 12, true),
                                       bits: v.getUint16(at + 22, true), pcm: v.getUint16(at + 8, true) };
        if (id === 0x64617461) { data = { at: at + 8, size: Math.min(size, buf.byteLength - at - 8) }; break; }
        at += 8 + size + (size & 1);
      }
      if (!fmt || !data || fmt.pcm !== 1 || fmt.bits !== 16) return buf;
      const frame = 2 * fmt.ch, n = Math.floor(data.size / frame), keep = Math.round(fmt.rate * TRIM_KEEP_MS / 1000);
      const loud = k => { for (let c = 0; c < fmt.ch; c++) if (Math.abs(v.getInt16(data.at + k * frame + 2 * c, true)) > TRIM_LEVEL) return true; return false; };
      let a = 0, b = n;
      if (start) { while (a < n && !loud(a)) a++; a = Math.max(0, a - keep); }
      if (end) { while (b > a && !loud(b - 1)) b--; b = Math.min(n, b + keep); }
      if (b - a < fmt.rate * 0.05 || (a === 0 && b === n)) return buf;
      const out = new Uint8Array(data.at + (b - a) * frame);
      out.set(new Uint8Array(buf, 0, data.at));
      out.set(new Uint8Array(buf, data.at + a * frame, (b - a) * frame), data.at);
      const w = new DataView(out.buffer);
      w.setUint32(4, out.length - 8, true); w.setUint32(data.at - 4, (b - a) * frame, true);
      return out.buffer;
    } catch (e) { return buf; }
  }

  function speakState(on, paused = false) {
    if (!speak) return;
    speak.classList.toggle('on', on);
    speak.classList.toggle('paused', on && paused);
    speak.setAttribute('aria-pressed', on && !paused ? 'true' : 'false');
    speak.title = !on ? 'read the answer aloud' : paused ? 'resume reading' : 'pause reading';
    const l = speak.querySelector('.speak-label');
    if (l) l.textContent = !on ? 'read aloud' : paused ? 'resume' : 'pause';
  }

  // A TAP PAUSES THE READING WHERE IT IS, the next resumes it (operator,
  // 2026-11-27: "I do", to a true pause): the player paused at its position,
  // the pieces made and being made kept, nothing aborted; on resume the same
  // piece goes on and the next ones follow. A new answer, another language
  // or voice, or PAUSE_MAX_MS of pause end it as a stop did before.
  const PAUSE_MAX_MS = 10 * 60 * 1000;
  function pauseReading() {
    const r = reading; if (!r || r.paused) return;
    r.paused = true; times.pauses = (times.pauses || []).concat([now()]);
    if (player && !player.paused) player.pause();       // a sentence, or the phrase covering the wait
    speakState(true, true);
    clearTimeout(r.pauseTimer);
    r.pauseTimer = setTimeout(() => { if (reading === r && r.paused) stopReading(); }, PAUSE_MAX_MS);
  }
  function resumeReading() {
    const r = reading; if (!r || !r.paused) return;
    r.paused = false; clearTimeout(r.pauseTimer);
    speakState(true, false);
    // inside the tap: the browser lets the paused element play on
    if (player && (r.playing || (cue && cue.audio))) player.play().catch(e => { if (e && e.name === 'NotAllowedError') r.blocked = true; });
    if (r.resumed) { const f = r.resumed; r.resumed = null; f(); }
  }
  // the reading's loop waits here while paused
  async function whilePaused(r) {
    while (reading === r && r.paused) await new Promise(ok => { r.resumed = ok; });
  }

  // THE PAGE'S ONE PLAYER, played silent inside a tap — the microphone's,
  // Ask's, the speaker's: the browser then lets it play the answer that
  // comes later, without one (iOS asks it of the element itself)
  function unlock() {
    if (!speak) return;                        // the node reads nothing aloud
    if (!player) player = new Audio();
    if (reading) return;                       // it is playing already
    player.src = SILENT; player.play().catch(() => {});
  }

  // A READING'S TIMES GO TO THE NODE'S LOG when it ends (operator, on a
  // phone, 2026-11-25: "the voice starts very late after the answer
  // begins" — and a phone has no console to read `timeline()` from): the
  // numbers only, never a word of the answer; once a reading, and only for
  // one that played or tried to (POST /ask/voice/timeline).
  const TIMELINE_SENTENCES = 12;
  function reportReading(r) {
    if (r.reported || !times.started.length) return;
    r.reported = true;
    try {
      const t = window.louiseVoice.timeline();
      const body = { first_word: t.first_word, last_word: t.last_word, started: t.started.slice(0, 4),
                     taps: t.taps.slice(0, 4), sentences: t.sentences.slice(0, TIMELINE_SENTENCES),
                     count: t.sentences.length, by_itself: !t.taps.length, blocked: !!r.blocked,
                     lang: r.lang || null, ua: navigator.userAgent };
      fetch('/api/ask/voice/timeline', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                     body: JSON.stringify(body) }).catch(() => {});
    } catch (e) { /* the report is never in the way */ }
  }

  function stopReading() {
    const r = reading;
    endCue(); reportPhrases();
    if (!r) return;
    reportReading(r);
    reading = null; r.ctl.abort();             // the fetches in flight with it
    clearTimeout(r.pauseTimer);
    if (player) { player.pause(); player.removeAttribute('src'); }
    if (r.wake) r.wake();
    if (r.resumed) r.resumed();
    if (r.more) r.more();
    for (const it of r.items) it.ok(null);     // nothing waits on them any more
    for (const u of r.urls) URL.revokeObjectURL(u);
    speakState(false);
  }

  function play(r, url) {
    return new Promise(resolve => {
      const a = player;
      const done = () => { if (a.onended === done) a.onended = a.onerror = null; if (r.wake === done) r.wake = null; resolve(); };
      a.onended = a.onerror = done; r.wake = done;
      a.src = url; active();
      a.play().catch(e => { if (e && e.name === 'NotAllowedError') r.blocked = true; done(); });
    });
  }

  // `Server-Timing: synth;dur=812.4, audio;dur=2960.0` → {synth: 812.4, audio: 2960}
  function serverTiming(h) {
    const out = {};
    for (const part of String(h || '').split(',')) {
      const m = /^\s*([\w-]+)\s*;\s*dur=([\d.]+)/.exec(part); if (m) out[m[1]] = +m[2];
    }
    return out;
  }

  // THE READER'S VOICE (operator, 2026-11-11: a configuration tab to choose
  // the voice): for an admin, one of the node's recorded voices (GET
  // /ask/voices), kept in this browser; none kept, the node's own. Any other
  // reader is given none to choose (operator, 2026-11-16): the node reads to
  // them in the synthetic voice of the answer's language. A voice the node no longer holds
  // is not sent (and the node would speak its own anyway, app/speech.py).
  // A READER WITH AN ACCOUNT (operator, 2026-11-11: "Shall a user account
  // can choose it?") keeps it with the account (POST /ask/voice,
  // app/users.py): every browser and client of the account hears it.
  const VOICE_KEY = 'louise-voice';
  let voiceIds = new Set(), account = null, accountVoice = null;
  // THE READER A SPOKEN QUESTION WAS RECOGNISED AS (docs/notes/speechbrain-stt-
  // and-speaker-id.md §3.3 item 6; POST /ask/voice/heard's `speaker_settings`):
  // their voice — among the voices this token may use, which the node checks
  // again — and their phrases and follow-ups. Never anything else: what the
  // reader may see stays the token's.
  // THE NAME DOES NOT OUTLIVE ITS SPOKEN QUESTION (architecture's read of
  // 08ccf934, R2): Carol speaks on Bob's phone, then Bob types — his answer is
  // Bob's. `heardFor` is the question text the name was heard for; the first
  // question asked (`question(true)`) keeps the name only if it is that text,
  // spends it, and any later question — typed, dictated, picked — forgets it.
  let heardSpeaker = null, heardFor = null;
  function forgetSpeakerUnlessHeard() {
    const q = document.getElementById('q');
    if (heardSpeaker && heardFor !== null && q && q.value.trim() === heardFor) { heardFor = null; return; }
    heardSpeaker = null; heardFor = null; window.louiseSpeaker = null;
  }
  function chosenVoice() {
    if (heardSpeaker && heardSpeaker.voice && voiceIds.has(heardSpeaker.voice)) return heardSpeaker.voice;
    let v = null;
    if (account) v = accountVoice;
    else { try { v = localStorage.getItem(VOICE_KEY); } catch (e) {} }
    return v && voiceIds.has(v) ? v : null;
  }
  async function keepVoice(v) {
    if (!account) { try { localStorage.setItem(VOICE_KEY, v); } catch (e) {} return; }
    accountVoice = v;
    try {
      const r = await fetch('/api/ask/voice', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                            body: JSON.stringify({ voice: v }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    } catch (e) { say('the voice could not be kept with your account: ' + (e.message || e)); }
  }
  async function loadVoices() {
    const box = document.getElementById('voice-choice'), pick = document.getElementById('voice-pick');
    if (!box || !pick) return;
    let got = null;
    try { const r = await fetch('/api/ask/voices'); if (r.ok) got = await r.json(); } catch (e) {}
    const list = (got && got.voices) || [];
    voiceIds = new Set(list.map(v => v.voice));
    account = got && got.account ? got.account.name : null;
    accountVoice = got && got.account ? got.account.voice : null;
    accountPhrases = got && got.account ? got.account.phrases : null;
    const ph = document.getElementById('voice-phrases');
    if (ph) {
      ph.checked = phrasesOn();
      ph.onchange = () => keepPhrases(ph.checked);
      const box = document.getElementById('phrases-choice'); if (box) box.hidden = false;
    }
    if (list.length < 2) { box.hidden = true; return; }
    pick.textContent = '';
    for (const v of list) {
      const o = document.createElement('option'); o.value = v.voice; o.textContent = v.name; pick.appendChild(o);
    }
    pick.value = chosenVoice() || got.default || list[0].voice;
    // what was made ahead of a tap is in the voice it was made in: made again
    pick.onchange = () => {
      keepVoice(pick.value);
      if (reading && reading.paused) stopReading();   // another voice ends a paused reading
      if (ahead) { dropAhead(); prefetch(); }
    };
    box.hidden = false;
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', loadVoices);
  else loadVoices();

  async function synth(r, it) {
    const s = it.text;
    // the answer's language where the page shows it in one; else the answer so far, for the node to
    // tell its language when this sentence alone cannot (app/speech.py `context`)
    const body = { input: s }; if (r.lang) body.language = r.lang; else if (r.text) body.context = r.text.slice(0, 2000);
    if (r.voice) body.voice = r.voice;
    it.t.sent = now();
    // the reading's order: the node sends sentence n once n - 1 is back
    // (app/speech.py Turns), so the backend never makes the second first
    const resp = await fetch('/v1/audio/speech', { method: 'POST', signal: r.ctl.signal,
      // `/last`: the answer has ended and this is its last sentence — the
      // node lets the corpus resume as soon as it is made (app/speech.py)
      headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web',
                 'Louise-Reading': r.id + '/' + it.n + (r.ended && it.n === r.items.length - 1 ? '/last' : '') },
      body: JSON.stringify(body) });
    Object.assign(it.t, serverTiming(resp.headers.get('server-timing')));
    if (resp.status === 400) return null;      // nothing to say once its citations are gone
    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error((d.error && d.error.message) || d.detail || resp.statusText);
    }
    let blob = await resp.blob();
    it.t.got = now();
    if (!live(r)) return null;
    it.t.n = it.n; learn(it.t);
    if (it.trimStart || it.trimEnd) {
      blob = new Blob([trimWav(await blob.arrayBuffer(), it.trimStart, it.trimEnd)], { type: blob.type || 'audio/wav' });
      if (!live(r)) return null;               // stopped during the trim: no URL to leak
    }
    const u = URL.createObjectURL(blob); r.urls.push(u); return u;
  }

  // EACH SENTENCE GOES TO THE NODE AS SOON AS IT IS COMPLETE, whatever the
  // stream and the player are doing (operator, 2026-11-08: "Chat and TTS use
  // different GPU resources"); only the playing is in order. IN_FLIGHT at a
  // time: a browser opens six connections to a host over HTTP/1.1, and the
  // answer's stream and the page's other requests keep theirs.
  function pump(r) {
    while (live(r) && r.next < r.items.length && r.inflight < IN_FLIGHT) {
      const it = r.items[r.next++]; r.inflight++;
      synth(r, it).then(it.ok, it.no).finally(() => { r.inflight--; pump(r); });
    }
  }

  // the reading takes in what the answer box holds now
  function push(r, text, gap) {
    r.plan = planned(r.plan, r.items.length, text.length, gap, r.rates);
    const prev = r.items[r.items.length - 1];
    const it = { text, n: r.items.length, gap, trimEnd: gap !== 'sentence', trimStart: !!prev && prev.gap !== 'sentence',
                 t: { chars: text.length, cut: now(), gap, budget: r.budget } };
    times.items.push(it.t);
    it.p = new Promise((ok, no) => { it.ok = ok; it.no = no; }); it.p.catch(() => {});
    r.items.push(it);
  }
  function feed(r) {
    const t = answerText();
    r.ended = !writing; r.text = t;
    for (const s of cut(r, t, r.ended)) r.queue.push(s);
    // the pieces: whole sentences where they fit their budget, else cut at
    // the best boundary within it; the open sentence of the stream too, once
    // there is more of it than the budget holds
    for (;;) {
      const max = r.budget = budget(r.items.length, r.plan, r.rates);
      if (r.queue.length) {
        const s = r.queue[0];
        const got = s.length > max ? split(s, max) : null;
        if (got) { push(r, got[0], got[2]); r.queue[0] = got[1]; }
        else { push(r, s, 'sentence'); r.queue.shift(); }
        continue;
      }
      // the stream's open sentence: its text after the reading's place
      if (r.ended || t.indexOf('\n', r.at) >= 0) break;
      const open = collapse(t.slice(r.at)).slice(r.off);
      if (open.length <= max) break;            // it may still end within the budget
      const got = split(open, max, true);
      if (!got) break;
      push(r, got[0], got[2]);
      r.off += got[4];                           // the reading's place: past the piece (and its space)
    }
    remember(r);
    pump(r);
    if (r.more) { const f = r.more; r.more = null; f(); }
  }

  // THE READING FOLLOWS THE TEXT SHOWN. While it only grows (the stream), its
  // new sentences join the queue; the same text shown again (its [n] linked,
  // the original restored over a failed translation) adds nothing and
  // repeats nothing. Another text — the answer translated into the language
  // the reader switched to — holds no sentence that is exactly one already
  // read, so the reading moves to it and starts at its first sentence.
  function follow() {
    const r = reading;
    if (r.lang === answerLang && answerText().startsWith(r.text)) { feed(r); return; }
    // another text (a translation) ends a PAUSED reading, and starts nothing by itself
    if (r.paused) { stopReading(); return; }
    stopReading(); startReading();
  }

  // A READING OF THE SAME ANSWER REPLAYS THE PIECES ALREADY CUT (operator,
  // 2026-11-09: "keep the buffering available even when I stop/start the
  // speech"): the text cut while it streamed is not cut the same way once it
  // has ended — a sentence closes, a short tail joins it — so a re-read cut
  // afresh missed the node's kept clips (architecture, 2026-11-26: 2 of 10).
  // `memo` is the last reading's cut — its pieces and its place in the text —
  // and a new reading of that text in that language and voice starts from it.
  let memo = null;
  function remember(r) {
    memo = { lang: r.lang, voice: r.voice, text: r.text, at: r.at, off: r.off, queue: [...r.queue],
             plan: { ...r.plan }, rates: r.rates,
             pieces: r.items.map(it => ({ text: it.text, gap: it.gap, budget: it.t.budget })) };
  }
  function replay(r) {
    if (!memo || memo.lang !== r.lang || memo.voice !== r.voice || !answerText().startsWith(memo.text)) return r;
    r.rates = memo.rates; r.text = memo.text; r.at = memo.at; r.off = memo.off; r.queue = [...memo.queue];
    for (const p of memo.pieces) { r.budget = p.budget; push(r, p.text, p.gap); }
    r.plan = { ...memo.plan };
    return r;
  }
  function newReading() {
    if (!answerRates) answerRates = { ...rates };   // a page restored after a reload: its answer's rates, from now
    return replay(newReadingFresh());
  }
  function newReadingFresh() {
    return { id: Math.random().toString(36).slice(2, 12) || 'r', ctl: new AbortController(), lang: answerLang, text: '', at: 0, off: 0, ended: false,
             items: [], next: 0, inflight: 0, urls: [], wake: null, more: null, blocked: false, voice: chosenVoice(),
             queue: [], budget: null, plan: { made: 0, free: 0 }, rates: { ...(answerRates || rates) } };
  }
  function dropAhead() {
    const r = ahead; if (!r) return;
    ahead = null; r.ctl.abort();
    for (const it of r.items) it.ok(null);
    for (const u of r.urls) URL.revokeObjectURL(u);
  }
  // the answer shown, made into speech ahead of any tap
  function prefetch() {
    if (!speak) return;
    if (ahead && ahead.lang === answerLang && ahead.voice === chosenVoice() && answerText().startsWith(ahead.text)) { feed(ahead); return; }
    dropAhead();
    ahead = newReading();
    feed(ahead);
  }

  // THE PHRASES THAT COVER THE WAIT (operator, 2026-11-26/27;
  // docs/notes/hands-free-voice.md §7, Decision 5A; the node side, #944):
  // between a question and its answer's first sentence, a short phrase in
  // the voice the answer is read in ("Let me check") when the question is
  // taken, and a long one at LONG_CUE_MS if no sentence is ready yet — at
  // most two a question, never two of a kind. The answer's first sentence
  // waits for the phrase playing, never cutting it. A kind missing (the
  // pool short, another language, the reader's setting off): a short TONE
  // instead, WebAudio, no asset. A phrase is reported used once it has
  // played, at the end of the reading (or of the answer, not read), and the
  // node remakes it. Prefetched when the microphone or the speaker is first
  // used, and after each answer.
  let LONG_CUE_MS = 7000;
  // THE WAITING TONE, HEARD (operator, 2026-11-27: "either the tone was very
  // low or it did not play"): at the ready ping's 0.12 (−18 dBFS) for 140 ms
  // it sat some 15 dB under the speech it stands in for, and a phone's or a
  // car's speaker barely renders 660 Hz that short. −8 dBFS and 260 ms; the
  // microphone's ready ping keeps its own gentle level (its deaf window is
  // measured at it), and the microphone is closed while this one sounds.
  const CUE_TONE_HZ = 660, CUE_TONE_MS = 260, CUE_TONE_GAIN = 0.4;
  const PHRASES_KEY = 'louise-phrases';
  let fillers = null, fillersFor = null, cue = null, accountPhrases = null, playedPhrases = [];
  // the reader's choice: with the account (POST /ask/voice/phrases), else this browser; on by default
  function phrasesOn() {
    if (heardSpeaker && typeof heardSpeaker.phrases === 'boolean') return heardSpeaker.phrases;
    if (account) return accountPhrases !== false;
    try { return localStorage.getItem(PHRASES_KEY) !== 'off'; } catch (e) { return true; }
  }
  async function keepPhrases(on) {
    if (!account) { try { localStorage.setItem(PHRASES_KEY, on ? 'on' : 'off'); } catch (e) {} return; }
    accountPhrases = on;
    try {
      const r = await fetch('/api/ask/voice/phrases', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                                     body: JSON.stringify({ on }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    } catch (e) { say('the choice could not be kept with your account: ' + (e.message || e)); }
  }
  // the answer's language, as the page knows it before the answer
  function cueLang() {
    const l = answerLang || (document.getElementById('lang') || {}).value || navigator.language || '';
    return String(l === 'original' ? navigator.language || '' : l).split(/[-_]/)[0].toLowerCase();
  }
  // the spoken question, once taken: its own language picks the phrases
  // (the node reads it, app/web.py `ask_voice_fillers`), not the browser's
  async function prefetchFillers(text) {
    const lang = cueLang(), voice = chosenVoice(), key = lang + '|' + (voice || '') + '|' + (text || '');
    if (!lang || (fillers && fillers.length && fillersFor === key)) return;   // an empty list is asked again
    fillersFor = key;
    try {
      // a spoken question's text goes in the body, never in the URL the
      // access log writes (architecture's read of 535b2f68, 5)
      const r = text
        ? await fetch('/api/ask/voice/fillers', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                             body: JSON.stringify({ lang, voice: voice || null, text: text.slice(0, 500) }) })
        : await fetch('/api/ask/voice/fillers?lang=' + encodeURIComponent(lang) + (voice ? '&voice=' + encodeURIComponent(voice) : ''));
      fillers = r.ok ? ((await r.json()).ready || []) : [];
    } catch (e) { fillers = []; }
  }
  // UNVERIFIED ON iOS: the tone context a recording put to sleep is resumed
  // here, outside a gesture. Chrome's sticky activation allows it; Safari may not.
  async function cueTone() {
    times.cues = (times.cues || []).concat([{ kind: 'tone', at: now() }]);
    try {
      if (!toneCtx || toneCtx.state === 'closed') toneUnlock();
      // a context the last recording put to sleep is woken first (never cut short)
      if (toneCtx && toneCtx.state !== 'running') await Promise.race([toneCtx.resume(), new Promise(ok => setTimeout(ok, 300))]);
      if (!toneCtx || toneCtx.state !== 'running') return;
      const t = toneCtx.currentTime, osc = toneCtx.createOscillator(), g = toneCtx.createGain();
      osc.type = 'sine'; osc.frequency.value = CUE_TONE_HZ;
      g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(CUE_TONE_GAIN, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + CUE_TONE_MS / 1000);
      osc.connect(g); g.connect(toneCtx.destination); osc.start(t); osc.stop(t + CUE_TONE_MS / 1000 + 0.02);
      await new Promise(ok => setTimeout(ok, CUE_TONE_MS + 40));
    } catch (e) { /* no sound: nothing to wait for */ }
  }
  // one cue of `kind`: its phrase where one is ready and the reader wants it, else the tone
  // whether the answer's reading has begun: a phrase is never played once a
  // sentence has started (architecture, 2026-11-27: a late phrase list took
  // the shared player mid-sentence, and the reading never ended)
  const readingBegun = () => !!reading && (reading.playing || reading.items.some(it => it.t.play != null));
  function playCue(kind) {
    if (!cue || cue.kinds.has(kind) || cue.kinds.size >= 2 || readingBegun()) return;
    cue.kinds.add(kind);
    const clip = phrasesOn() && (fillers || []).find(f => f.kind === kind && !playedPhrases.includes(f.id));
    if (!clip) { cue.playing = cueTone(); return; }
    if (!player) player = new Audio();
    const c = cue;
    times.cues = (times.cues || []).concat([{ kind, at: now() }]);
    c.playing = new Promise(done => {
      const a = player;
      // the handlers cleared BY REFERENCE: a stale one left on the shared
      // player was fired by the next SILENT unlock, and reported the phrase twice
      const end = () => {
        if (a.onended === onEnded) a.onended = null;
        if (a.onerror === end) a.onerror = null;
        c.audio = null; done();
      };
      const onEnded = () => { if (!c.cut) playedPhrases.push(clip.id); end(); };
      a.onended = onEnded; a.onerror = end;
      a.src = clip.url; c.audio = a;
      a.play().catch(end);
    });
  }
  // how long the first sentence may wait for a phrase that never ends: its
  // length and a second, 3 s where it is not known (architecture, 2026-11-27)
  function cueBound() {
    const d = cue && cue.audio && isFinite(cue.audio.duration) ? cue.audio.duration * 1000 : 2000;
    return d + 1000;
  }
  // a question whose answer will be read by itself (a spoken one) is taken
  function cueQuestion() {
    endCue();
    cue = { kinds: new Set(), playing: null, audio: null, timer: null, cut: false };
    const c = cue;
    // playCue itself refuses once a sentence has begun: a late list plays nothing
    prefetchFillers(dictated || '').then(() => { if (cue === c) playCue('short'); });
    c.timer = setTimeout(() => {
      if (cue !== c) return;
      const ready = reading && reading.items.length && reading.items[0].t.got;
      if (!ready) playCue('long');
    }, LONG_CUE_MS);
  }
  // a new answer, or the reading's end: the phrase stopped, its timer gone
  function endCue() {
    const c = cue; if (!c) return;
    cue = null; clearTimeout(c.timer);
    // a phrase cut short is no phrase played: not reported used
    c.cut = true;
    if (c.audio) { const a = c.audio; a.pause(); a.removeAttribute('src'); if (a.onerror) a.onerror(); }
  }
  // the phrases played, reported once (the node deletes and remakes them)
  function reportPhrases() {
    if (!playedPhrases.length) return;
    const ids = playedPhrases.splice(0);
    fillers = (fillers || []).filter(f => !ids.includes(f.id)); fillersFor = null;
    try {
      fetch('/api/ask/voice/fillers/used', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                         body: JSON.stringify({ ids }) }).catch(() => {});
    } catch (e) { /* never in the way */ }
  }


  // ---- HANDS-FREE: the microphone left on, the page called by name ------
  //
  // docs/notes/hands-free-voice.md step 1 (operator, 2026-11-26: "keep the
  // mic on, summoning the chat by starting a phrase with its name
  // 'Philippe...'"; decided 2026-11-27: 1A, 2A, 3). The switch keeps the
  // microphone open; the energy gate cuts each utterance (HF_PRE_MS before
  // its first loud window, to HF_QUIET_MS of quiet after it, HF_MAX_MS at
  // most), and each goes to POST /ask/voice/heard, which answers what it was
  // ({addressed, command, text}): a question is asked as a dictated one is, a
  // command pauses, resumes or stops the reading (stop also aborts an answer
  // still written), the name alone opens the continuation window
  // (HF_FOLLOW_MS) and pauses a reading. The microphone stays open while the
  // answer is read (2A): the node drops what it hears of its own voice, from
  // the sentences read in the last HF_SAID_MS (`said`).
  // - ONE CLIP IN FLIGHT (architecture, 2026-11-27): an utterance cut while
  //   one is being written down waits, and a newer one replaces it.
  // - AN OPEN MICROPHONE IS NOT ACTIVITY: only an addressed utterance (the
  //   node marks it) and the reading keep the question open (/ask/active).
  // - The screen is kept on (Screen Wake Lock) while it listens: Android may
  //   take the microphone from a page whose screen is off.
  const HF_KEY = 'louise-hands-free';
  const HF_PRE_MS = 300, HF_QUIET_MS = 1500, HF_MAX_MS = 20000, HF_MIN_MS = 300;
  const HF_FOLLOW_MS = 5000, HF_SAID_MS = 30000;
  // the longest a clip may be in flight: a hung node lets the next one go
  let HF_CLIP_MAX_MS = 15000;
  const HF_PAGE = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Math.random()).slice(2);
  // no switch any more (operator, 2026-11-28): a long press is the one way in
  function hfToggle() {
    const on = !hf;
    try { localStorage.setItem(HF_KEY, on ? 'on' : 'off'); } catch (e) {}
    if (on) { unlock(); toneUnlock(); hfStart(); } else hfStop();
  }
  // MUTED (operator, 2026-11-28: "Tap on the mic in hands free mode
  // mutes/unmutes; the border stays green but the icon turns to the idle
  // color and it's dashed"): the gate hears nothing; unmuted, the ready beep
  function hfMute(on) {
    const h = hf; if (!h) return;
    h.muted = !!on; h.utt = null; h.pre = []; h.preMs = 0;
    if (mic) mic.classList.toggle('hf-muted', h.muted);
    hfSay(h.muted ? 'hands-free muted — tap the microphone to listen again' : '');
    if (!h.muted && hfOn) hfBeep(h);         // still opening: hfStart beeps once it is live
  }
  // the ready beep, and the gate deaf to it (it hears the phone's own speaker)
  function hfBeep(h) {
    if (readyTone()) h.deafUntil = performance.now() + TONE_DELAY_MS + toneLatencyMs() + TONE_MS + TONE_MARGIN_MS + TONE_TAIL_MS;
  }
  let hf = null;
  function hfSaid() {
    const r = reading; if (!r) return '';
    const since = now() - HF_SAID_MS;
    return r.items.filter(it => it.t.play != null && (it.t.end == null || it.t.end >= since))
                  .map(it => it.text).join(' ').slice(-4000);
  }
  function hfSay(text) { if (status) { status.textContent = text || ''; status.hidden = !text; } }
  // THE NAME, THE READER'S OWN (operator, 2026-11-27: "the activation name
  // can be customized, and every time in the speech there is that name the
  // mic is muted"): Settings › name, kept with the account (POST
  // /ask/voice/name) or in this browser; empty, the node's. Its written
  // forms come from the node (GET /ask/voice/name), which matches them.
  const WAKE_KEY = 'louise-wake-name', WAKE_TAIL_MS = 600;
  const wakeName = { name: window.louiseWakeName || 'Philippe', forms: [], browser: null, muteUntil: 0 };
  try { wakeName.browser = localStorage.getItem(WAKE_KEY) || null; } catch (e) { /* none */ }
  const foldText = t => String(t || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  function mentionsName(text) {
    const w = ' ' + foldText(text) + ' ';
    return wakeName.forms.some(f => f && w.includes(' ' + f + ' '));
  }
  async function loadWake() {
    try {
      const r = await fetch('/api/ask/voice/name' + (wakeName.browser ? '?asked=' + encodeURIComponent(wakeName.browser) : ''));
      if (!r.ok) return;
      const d = await r.json();
      wakeName.name = d.wake_name; wakeName.forms = (d.forms || []).map(foldText);
      const box = document.getElementById('wake-name');
      if (box && document.activeElement !== box) box.value = d.mine || wakeName.browser ? d.wake_name : '';
      wakeName.said = 'say "' + wakeName.name + '" and the question, or "' + wakeName.name + ', wait / go on / stop"';
    } catch (e) { /* the node's name, as the page was given it */ }
  }
  async function keepWake(name) {
    const v = String(name || '').replace(/\s+/g, ' ').trim();
    if (account) {
      try {
        const r = await fetch('/api/ask/voice/name', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' },
                                                    body: JSON.stringify({ name: v || null }) });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      } catch (e) { say('the name could not be kept: ' + (e.message || e)); }
    } else {
      wakeName.browser = v || null;
      try { v ? localStorage.setItem(WAKE_KEY, v) : localStorage.removeItem(WAKE_KEY); } catch (e) {}
    }
    loadWake();
  }
  // muted while a sentence that names it is read aloud, and WAKE_TAIL_MS after
  // — by the reading's own state: a reading stopped mid-sentence mutes nothing more
  function hfMuted() {
    const r = reading;
    if (r && r.playing && !r.paused && r.now && r.now.names) return true;
    return performance.now() < wakeName.muteUntil;
  }
  function hfWindow(h, buf, rate) {
    if (h.muted || hfMuted() || performance.now() < (h.deafUntil || 0)) {
      h.utt = null; h.pre = []; h.preMs = 0; return;     // nothing heard, nothing cut
    }
    let e = 0; for (let i = 0; i < buf.length; i++) e += buf[i] * buf[i];
    const rms = Math.sqrt(e / (buf.length || 1)), ms = buf.length * 1000 / rate;
    const loud = rms > Math.max(FLOOR_MIN, FLOOR_X * (h.floor === null ? 0 : h.floor));
    h.floor = h.floor === null ? rms : Math.min(h.floor, rms);
    if (!h.utt) {
      h.pre.push(buf); h.preMs += ms;
      while (h.pre.length > 1 && h.preMs - h.pre[0].length * 1000 / rate >= HF_PRE_MS) { h.preMs -= h.pre[0].length * 1000 / rate; h.pre.shift(); }
      if (loud) { h.utt = { chunks: h.pre.slice(), ms: h.preMs, quiet: 0, loud: ms }; h.pre = []; h.preMs = 0; }
      return;
    }
    const u = h.utt; u.chunks.push(buf); u.ms += ms;
    if (loud) { u.quiet = 0; u.loud += ms; } else u.quiet += ms;
    if (u.quiet >= HF_QUIET_MS || u.ms >= HF_MAX_MS) {
      h.utt = null;
      if (u.loud >= HF_MIN_MS) hfSend(h, downsample(u.chunks, rate, RATE));
      h.floor = null;                          // the room's level, learnt again
    }
  }
  function hfSend(h, pcm) {
    if (h.inflight) { h.waiting = pcm; return; }      // one in flight; the newest waits, replacing any other
    h.inflight = true;
    const fd = new FormData();
    fd.append('file', new Blob([wavBytes(pcm)], { type: 'audio/wav' }), 'utterance.wav');
    const lang = pageLang(); if (lang) fd.append('language', lang);
    if (performance.now() < h.followUntil) fd.append('follow', '1');
    const said = hfSaid(); if (said) fd.append('said', said);
    fd.append('page', HF_PAGE);                       // this page's own slot on the node, without an account
    if (wakeName.browser) fd.append('name', wakeName.browser); // the name this browser keeps, without an account
    // the suggested follow-ups showing: their numbers are picks (§10.2)
    const choices = typeof window.followupChoices === 'function' ? window.followupChoices() : 0;
    if (choices) fd.append('choices', String(choices));
    // BOUNDED (architecture's read of 535b2f68, 3): a hung node or network
    // would hold the one clip in flight, and hands-free would hear nothing
    // new — a passenger's clip then replacing a waiting "Philippe, stop"
    const ctl = window.AbortController ? new AbortController() : null;
    const bound = setTimeout(() => { if (ctl) ctl.abort(); }, HF_CLIP_MAX_MS);
    fetch('/api/ask/voice/heard', { method: 'POST', headers: { 'X-Louise-Client': 'web' }, body: fd, ...(ctl ? { signal: ctl.signal } : {}) })
      .then(r => r.ok ? r.json() : null).then(d => { if (d && hf === h) hfAct(h, d); })
      .catch(() => {})
      .finally(() => {
        clearTimeout(bound);
        h.inflight = false;
        if (hf === h && h.waiting) { const next = h.waiting; h.waiting = null; hfSend(h, next); }
      });
  }
  function hfAct(h, d) {
    h.counts[d.addressed ? 'addressed' : 'dropped']++;
    if (!d.addressed) return;
    h.followUntil = performance.now() + HF_FOLLOW_MS;
    const c = d.command;
    if (c === 'listen') { if (reading && !reading.paused) pauseReading(); hfSay('listening — say the question'); return; }
    if (c === 'wait') { if (reading && !reading.paused) pauseReading(); return; }
    if (c === 'resume') { if (reading && reading.paused) resumeReading(); return; }
    if (c === 'stop') {
      stopReading();
      if (writing && typeof window.abortAsk === 'function') window.abortAsk();
      return;
    }
    // a question: who asked it, where the node recognised the voice ('speaker'
    // absent: speaker recognition is off, and nothing changes)
    if ('speaker' in d) { heardSpeaker = d.speaker ? (d.speaker_settings || {}) : null; window.louiseSpeaker = heardSpeaker; }
    if (c === 'pick') {
      // A SUGGESTED FOLLOW-UP, by its number (§10.2): asked as a dictated
      // question is, its answer read by itself
      const t = typeof window.followupText === 'function' ? window.followupText(d.pick) : null;
      if (!t) return;
      stopReading();
      if (writing && typeof window.abortAsk === 'function') window.abortAsk();
      dictated = t; heardFor = t; hfSay('');
      window.pickFollowup(d.pick);
      return;
    }
    if (!d.text) return;
    // a question: as a dictated one is asked (the answer read by itself),
    // a reading or an answer still written ended first
    stopReading();
    if (writing && typeof window.abortAsk === 'function') window.abortAsk();
    const q = document.getElementById('q');
    q.value = d.text;
    if (typeof window.fitQuestion === 'function') window.fitQuestion();
    dictated = q.value.trim();
    heardFor = dictated;                   // the question the name was heard for
    hfSay('');
    if (typeof window.go === 'function') window.go();
  }
  async function hfLock(h) {
    try { if (navigator.wakeLock && document.visibilityState === 'visible') h.lock = await navigator.wakeLock.request('screen'); }
    catch (e) { h.lock = null; }
  }
  async function hfStart() {
    if (hf) return;
    toneUnlock();                                    // the ready beep's own context
    const h = { stream: null, ctx: null, src: null, node: null, rate: 0, floor: null, pre: [], preMs: 0, utt: null,
                inflight: false, waiting: null, followUntil: 0, lock: null, counts: { addressed: 0, dropped: 0 } };
    hf = h;
    try {
      h.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true,
                                                                       noiseSuppression: true, autoGainControl: true } });
      if (hf !== h) { h.stream.getTracks().forEach(t => t.stop()); return; }
      h.ctx = new AC(); h.rate = h.ctx.sampleRate;
      h.src = h.ctx.createMediaStreamSource(h.stream);
      const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
      try { await h.ctx.audioWorklet.addModule(url); } finally { URL.revokeObjectURL(url); }
      h.node = new AudioWorkletNode(h.ctx, 'louise-capture', { numberOfOutputs: 1, outputChannelCount: [1] });
      h.node.port.onmessage = e => { if (hf === h) hfWindow(h, e.data, h.rate); };
      h.src.connect(h.node); h.node.connect(h.ctx.destination);
      if (h.ctx.state === 'suspended') await h.ctx.resume().catch(() => {});
    } catch (e) {
      hfStop();
      say('hands-free could not open the microphone (' + ((e && (e.name || e.message)) || e) + ')');
      return;
    }
    hfLock(h);
    hfOn = true; rest();
    // a tap while the microphone was opening muted it: it stays muted, and says so
    if (mic) { mic.classList.add('hands-free'); mic.classList.toggle('hf-muted', !!h.muted); }
    if (h.muted) { hfSay('hands-free muted — tap the microphone to listen again'); return; }
    hfBeep(h);                                       // ready: the beep (operator, 2026-11-28)
    hfSay('hands-free: say "' + wakeName.name + '" and the question');
  }
  function hfStop() {
    const h = hf; if (!h) return;
    hf = null;
    try { if (h.src) h.src.disconnect(); if (h.node) h.node.disconnect(); } catch (e) { /* already */ }
    if (h.ctx) h.ctx.close().catch(() => {});
    if (h.stream) h.stream.getTracks().forEach(t => t.stop());
    if (h.lock) h.lock.release().catch(() => {});
    hfOn = false; rest();
    if (mic) mic.classList.remove('hands-free', 'hf-muted');
    hfSay('');
  }
  document.addEventListener('visibilitychange', () => { if (hf && !hf.lock && document.visibilityState === 'visible') hfLock(hf); });
  // A LONG PRESS ON THE MICROPHONE TURNS HANDS-FREE ON OR OFF (operator,
  // 2026-11-27: "Hands free function, can you recognize a long pressure on the
  // mic button?"); a tap stays one spoken question. W3C Pointer Events, the
  // usual reading of a long press: one pointer held HOLD_MS on the button
  // without moving off it. The click that ends it is not a tap (`micHeld`), a
  // phone's own long-press menu and text selection are kept off the button
  // (contextmenu, ask.html's CSS), and a short vibration says it took, where
  // the phone has one. The switch beside it stays: a keyboard or a screen
  // reader has no long press.
  const HOLD_MS = 600, HOLD_SLOP_PX = 12;
  function hfHold() {
    let press = null;
    const drop = () => { if (press) { clearTimeout(press.timer); press = null; } };
    mic.addEventListener('pointerdown', e => {
      micHeld = false;                   // a hold released off the button left it set: this press is new
      // a recording in progress is stopped by a tap, never turned into hands-free
      if (e.button !== 0 || mic.disabled || rec) return;
      drop();
      press = { id: e.pointerId, x: e.clientX, y: e.clientY, timer: setTimeout(() => {
        press = null; micHeld = true;
        try { if (navigator.vibrate) navigator.vibrate(30); } catch (err) {}
        hfToggle();
      }, HOLD_MS) };
    });
    mic.addEventListener('pointermove', e => {
      if (press && e.pointerId === press.id
          && Math.hypot(e.clientX - press.x, e.clientY - press.y) > HOLD_SLOP_PX) drop();
    });
    for (const ev of ['pointerup', 'pointercancel', 'pointerleave']) mic.addEventListener(ev, drop);
    mic.addEventListener('contextmenu', e => e.preventDefault());
    rest();                              // its title says tap and hold from the start
  }
  const wakeBox = document.getElementById('wake-name'), wakeChoice = document.getElementById('wake-choice');
  if (mic && !mic.hidden) loadWake();
  if (wakeBox && mic && !mic.hidden) {
    if (wakeChoice) wakeChoice.hidden = false;
    wakeBox.addEventListener('change', () => keepWake(wakeBox.value));
  }
  if (mic && !mic.hidden) hfHold();

  function startReading() {
    if (!player) player = new Audio();
    let r;
    if (ahead && ahead.lang === answerLang && ahead.voice === chosenVoice() && answerText().startsWith(ahead.text)) { r = ahead; ahead = null; }
    else { dropAhead(); r = newReading(); }
    reading = r; speakState(true);
    times.started.push(now());
    feed(r);
    run(r);
  }

  // the sentences played in order, each as soon as it is there
  async function run(r) {
    try {
      for (let i = 0; ; i++) {
        while (reading === r && i >= r.items.length && !r.ended) await new Promise(ok => { r.more = ok; });
        if (reading !== r || i >= r.items.length) return;
        const url = await r.items[i].p;
        if (reading !== r) return;
        // the phrase that covers the wait plays to its end first, never cut
        if (cue && cue.playing) {
          // the bound won (a phrase paused past it, one that never ends): the
          // phrase is ENDED, its handlers off the shared player — else play()
          // took the player under it, `cue.playing` never settled, and every
          // later sentence waited the bound (architecture's read of 2643e7d8, 5)
          let settled = false;
          const c = cue;
          await Promise.race([c.playing.then(() => { settled = true; }), new Promise(ok => setTimeout(ok, cueBound()))]);
          if (!settled && cue === c) endCue();
        }
        if (reading !== r) return;
        await whilePaused(r);
        if (reading !== r) return;
        if (url) {
          r.items[i].t.play = now(); r.playing = true;
          // hands-free deaf while the node says its name (`hfMuted`), and a moment after
          r.now = r.items[i]; r.now.names = mentionsName(r.now.text);
          await play(r, url);
          // the tail only after a sentence that PLAYED to its end: a reading
          // stopped mid-name leaves nothing playing to be deaf to
          if (reading === r && !r.paused && r.now && r.now.names) wakeName.muteUntil = performance.now() + WAKE_TAIL_MS;
          r.now = null;
          r.playing = false; r.items[i].t.end = now();
        }
        if (reading !== r) return;
        // the pause the boundary it was cut at asks for, before the next piece
        const gap = GAP_MS[r.items[i].gap];
        if (gap && i + 1 < r.items.length) await new Promise(ok => setTimeout(ok, gap));
        if (reading !== r) return;
        await whilePaused(r);
        if (reading !== r) return;
        if (r.blocked) {
          if (speak) speak.hidden = false;
          say('the browser did not let the page play sound — tap the speaker to hear the answer');
          return;
        }
      }
    } catch (e) {
      if (reading === r && !(e && e.name === 'AbortError')) say('the answer could not be read aloud: ' + (e.message || e));
    } finally { if (reading === r) stopReading(); }
  }

  if (speak) speak.addEventListener('click', () => {
    times.taps.push(now());                    // when the tap came, beside when a reading started
    if (reading) { if (reading.paused) resumeReading(); else pauseReading(); return; }
    unlock(); prefetchFillers(); startReading();
  });

  // the page's hooks (ask.html); `lang` is the language of the text shown
  // (null: as the model wrote it)
  window.louiseVoice = {
    // Ask was pressed, and this runs inside the press: a question the
    // microphone wrote — the box holds what it left there — has its answer
    // read aloud by itself
    asking() {
      const q = document.getElementById('q');
      stopReading(); dropAhead();
      answerRates = { ...rates };            // this answer's rates, for every reading of it
      outlier = false;                       // a slow clip of the last answer says nothing of this one's
      memo = null;                           // and its cut is its own
      times = { asked: now(), first: null, last: null, started: [], taps: [], items: [] };
      auto = !!speak && dictated !== null && !!q && q.value.trim() === dictated;
      endCue();                              // a new answer ends any phrase
      if (auto) { unlock(); cueQuestion(); }
    },
    // the answer being written grew
    answerGrew(lang) {
      writing = true; answerLang = lang || null;
      const t = now(); if (times.first === null) times.first = t; times.last = t;
      if (!speak || !answerText().trim()) return;
      speak.hidden = false;
      if (reading) follow(); else if (auto) { auto = false; startReading(); } else prefetch();
    },
    // the answer is all there, or shown again
    answerReady(lang) {
      writing = false; answerLang = lang || null;
      if (speak) speak.hidden = !answerText().trim();
      if (reading) follow(); else if (ahead) prefetch();
      // the answer is all there: a phrase played and not read after is reported now,
      // and the next question's phrases are fetched
      if (!reading) { endCue(); reportPhrases(); }
      fillersFor = null; prefetchFillers();
    },
    // the answer's spoken tail grew (the follow-up offer, ask.html
    // `offerFollowups`): a reading still under way takes it in; false when
    // none is, and nothing is read
    answerTail(lang) {
      if (!reading || (lang || null) !== answerLang) return false;
      follow();
      return true;
    },
    answerCleared() {
      writing = false; stopReading(); dropAhead(); if (speak) speak.hidden = true;
      answerRates = null; memo = null;
      const q = document.getElementById('q'); if (q) lastAsked = q.value.trim();
    },
    // a question of the page started (true) or ended (false): the
    // microphone is grey meanwhile (ask.html `go`)
    question(on) {
      if (on) forgetSpeakerUnlessHeard();    // a question not spoken is the token's reader's
      questionOn = !!on;
      if (!rec && !busy) rest();
    },
    // the reading's times, in ms from Ask (null before an Ask on this page)
    timeline() {
      const at = times.asked, rel = v => (v == null || at == null ? null : v - at);
      return { first_word: rel(times.first), last_word: rel(times.last),
               // each start of a reading: a tap, a question read by itself,
               // or a reading moved to a changed text (follow)
               started: times.started.map(rel), taps: times.taps.map(rel),
               // `turn`, `synth`, `node`, `cache`: the node's own account of a
               // sentence (its `Server-Timing`) — the wait behind the sentence
               // before, the model's call, everything it spent, a kept clip
               sentences: times.items.map(t => ({ chars: t.chars, cut: rel(t.cut), sent: rel(t.sent),
                 got: rel(t.got), synth: t.synth ?? null, audio: t.audio ?? null,
                 turn: t.turn ?? null, node: t.node ?? null, cache: t.cache ?? null,
                 play: rel(t.play), end: rel(t.end), steps: t.steps ?? null, gap: t.gap ?? null,
                 budget: t.budget ?? null })) };
    },
    // how many ready tones sounded on this page, and the last one's context
    tones: () => toneCount, toneLast: () => toneLast, toneContext: () => toneCtx, deafEnd,
    sentences, cut, downsample, wavBytes, phrasesOn,
    // the cue plan, for a test: a question taken as a spoken one is, the long cue's delay, what was cued
    cueQuestion: () => cueQuestion(), setLongCue(ms) { LONG_CUE_MS = ms; },
    // hands-free, for a test: on, off, and what it counted (never what was said)
    handsFree: { start: () => hfStart(), stop: () => hfStop(), on: () => !!hf, counts: () => (hf ? { ...hf.counts } : null),
                 wake: () => ({ name: wakeName.name, forms: wakeName.forms.slice(), muted: hfMuted() }), mentionsName,
                 setClipMax(ms) { HF_CLIP_MAX_MS = ms; } },
    cues: () => (times.cues || []).map(c => c.kind), split, budget, trimWav, rates: () => ({ ...rates }),
    // a test's or an operator's rates, kept as measured ones are
    setRates(k) { rates = { ...RATES0, ...k }; answerRates = null; outlier = false; try { localStorage.setItem(RATES_KEY, JSON.stringify(rates)); } catch (e) {} },
    learn, planned,
  };
})();
