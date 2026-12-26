// SPEAKER RECOGNITION, the reader's side (docs/notes/speechbrain-stt-and-
// speaker-id.md §3.3 item 3; app/speaker.py, app/speaker_enrol.py).
//
// ONE GUIDED FLOW, one step on screen at a time (operator, 2026-12-10: "It's
// not understood how the several steps have to be done ... when you record
// the sequence, there's no instruction whatsoever, anything you have to
// read. It just starts recording"; "and add a beep when you're ready to
// record"):
//   entry    — "Set up voice recognition" and what it is; nothing else to press
//   consent  — at most three short sentences in the page's language and ONE
//              button, "I agree and start": agreeing IS starting (that
//              text's own sha256 is sent with the recordings)
//   record   — FIVE screens, "Recording i of 5", the SENTENCE TO READ, large,
//              in the page's language (app/speaker_texts.py). Nothing records
//              before "Record": then the microphone opens, a 3-2-1 countdown,
//              a short beep, and capture begins once the beep has ENDED (it
//              is never in the clip); the level is shown; it stops by itself
//              after 1.5 s of silence once 4 s have passed, at 15 s in any
//              case, or on "Stop". Then "Redo" or "Next".
//              A clip refused — here (too short) or by the node (another
//              voice, noise: the refusal names it) — comes back on ITS OWN
//              screen, "Record again"; the others are kept and sent again
//              with it. The flow never starts over.
// The contract: docs/notes/speechbrain-stt-and-speaker-id.md §3.3 item 3.
//   saving, done — "Louise will now recognise your voice", and where to delete it.
// The page only shows what GET /ask/voiceprint says: nothing at all where the
// node names no speaker model or the reader has no account of their own. The
// recordings are not kept, here or on the node.
(function () {
  'use strict';
  const box = document.getElementById('voiceprint-choice');
  if (!box) return;
  const $ = id => document.getElementById(id);
  const state = $('voiceprint-state'), entry = $('vp-entry'), flow = $('vp-flow');
  const setupBtn = $('voiceprint-setup'), forgetBtn = $('voiceprint-forget'), what = $('vp-what');
  const recBtn = $('vp-record'), stopBtn = $('vp-stop'), redoBtn = $('vp-redo'), nextBtn = $('vp-next');
  const msg = $('vp-msg'), live = $('vp-live'), level = $('vp-level'), clock = $('vp-clock');
  const RATE = 16000;
  const AC = window.AudioContext || window.webkitAudioContext;
  //: the auto-stop: this long quiet once AUTO_AFTER_S have been recorded
  const SILENCE_S = 1.5, AUTO_AFTER_S = 4, LOUD = 0.02;
  let info = null, clips = [], at = 0, screens = 0, rec = null, busy = false, shown = null;

  function show(el, on) { if (el) el.hidden = !on; }
  function step(name) {
    show(entry, !name); show(flow, !!name);
    flow.querySelectorAll('.vp-step').forEach(s => { s.hidden = s.dataset.step !== name; });
    box.dataset.step = name || 'entry';
  }

  // ---- the microphone: open, beep, capture (a test gives its own) ----------
  const realRecorder = {
    async open() {
      if (!AC || !navigator.mediaDevices || !window.louiseVoice) throw new Error('this browser cannot record here');
      const stream = await navigator.mediaDevices.getUserMedia(
        { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
      const ctx = new AC(), src = ctx.createMediaStreamSource(stream), node = ctx.createScriptProcessor(4096, 1, 1);
      const chunks = [];
      let t0 = 0, onLevel = null;
      node.onaudioprocess = ev => {
        if (!t0) return;                                  // before the beep's end: nothing kept
        const x = new Float32Array(ev.inputBuffer.getChannelData(0));
        chunks.push(x);
        if (onLevel) { let s = 0; for (let i = 0; i < x.length; i++) s += x[i] * x[i]; onLevel(Math.sqrt(s / x.length)); }
      };
      src.connect(node); node.connect(ctx.destination);
      const close = () => {
        try { node.disconnect(); src.disconnect(); } catch (e) {}
        stream.getTracks().forEach(t => t.stop());
        ctx.close().catch(() => {});
      };
      return {
        start(cb) { onLevel = cb; t0 = performance.now(); },
        seconds: () => (t0 ? (performance.now() - t0) / 1000 : 0),
        finish() {
          const x = window.louiseVoice.downsample(chunks, ctx.sampleRate, RATE);
          close();
          return { wav: window.louiseVoice.wavBytes(x), seconds: x.length / RATE };
        },
        cancel: close,
      };
    },
    // a short tone, ~0.15 s, from WebAudio: no file; resolved once it has ended
    beep() {
      return new Promise(resolve => {
        if (!AC) { resolve(); return; }
        const c = new AC(), o = c.createOscillator(), g = c.createGain();
        o.frequency.value = 880; g.gain.value = 0.2;
        o.connect(g); g.connect(c.destination);
        o.onended = () => { c.close().catch(() => {}); setTimeout(resolve, 50); };
        o.start(); o.stop(c.currentTime + 0.15);
        setTimeout(resolve, 400);                         // a context that never runs does not hold the flow
      });
    },
  };
  const recorder = () => window.__vpRecorder || realRecorder;

  // ---- the language the sentences are read in ------------------------------
  function lang() {
    const have = (info && info.sentences) || {};
    let l = '';
    try { l = (typeof selectedLang === 'function' && selectedLang()) || ''; } catch (e) {}
    if (!l) l = navigator.language || 'en';
    l = String(l).split(/[-_]/)[0].toLowerCase();
    return have[l] ? l : 'en';
  }
  function sentence(i) {
    const list = (info.sentences || {})[lang()] || (info.sentences || {}).en || [];
    return list.length ? list[i % list.length] : '';
  }

  // ---- the entry ------------------------------------------------------------
  function render() {
    show(box, info && info.available && info.account);
    if (!info || !info.available || !info.account) return;
    step(null);
    show(forgetBtn, info.enrolled); show(what, !info.enrolled);
    setupBtn.textContent = info.enrolled ? 'Record my voice again' : 'Set up voice recognition';
    state.textContent = info.again ? 'the node now recognises voices with another model: record again to be recognised'
      : info.enrolled ? 'your voice is recognised' + (info.enrolled_at ? ' (since ' + info.enrolled_at.slice(0, 10) + ')' : '')
      : 'not set up: questions you speak are not recognised as yours';
  }
  async function load() {
    try { const r = await fetch('/api/ask/voiceprint'); info = r.ok ? await r.json() : null; } catch (e) { info = null; }
    render();
  }

  // ---- the consent: agreeing is starting ------------------------------------
  function consent() {
    const all = info.consents || {};
    shown = all[lang()] || all.en || { text: info.consent, sha256: info.consent_sha256 };
    $('voiceprint-consent').textContent = shown.text;
    clips = []; at = 0; screens = info.clips[1];
    step('consent');
  }

  // ---- one recording's screen -----------------------------------------------
  function screen(i, said) {
    at = i; screens = Math.max(screens, i + 1, clips.length);
    step('record');
    $('vp-count').textContent = 'Recording ' + (i + 1) + ' of ' + screens;
    $('vp-sentence').textContent = sentence(i);
    const done = !!clips[i];
    show(live, false); show(stopBtn, false);
    show(recBtn, !done); recBtn.disabled = false;
    recBtn.textContent = said ? 'Record again' : 'Record';
    show(redoBtn, done); show(nextBtn, done);
    nextBtn.textContent = missing(i) < 0 ? 'Finish' : 'Next';
    msg.textContent = said || (done ? 'Recorded (' + clips[i].seconds.toFixed(1) + ' s).' : '');
  }
  async function record() {
    if (rec || busy) return;
    busy = true; recBtn.disabled = true; msg.textContent = 'Opening the microphone…';
    let h;
    try { h = await recorder().open(); }
    catch (e) { busy = false; screen(at, 'The microphone did not open: ' + (e.message || e)); return; }
    const gone = () => box.dataset.step !== 'record';
    for (const n of [3, 2, 1]) {                          // 3-2-1, then the beep
      msg.textContent = 'Get ready… ' + n;
      await new Promise(r => setTimeout(r, recorder().countdownMs || 1000));
      if (gone()) { h.cancel(); busy = false; return; }   // cancelled meanwhile
    }
    msg.textContent = 'Get ready…';
    await recorder().beep();                              // capture begins once the beep has ENDED
    if (gone()) { h.cancel(); busy = false; return; }
    const maxS = info.clip_seconds[1];
    let loudAt = 0;
    h.start(v => {
      level.style.width = Math.min(100, Math.round(v * 400)) + '%';
      if (v >= LOUD) loudAt = h.seconds();
    });
    rec = h; busy = false;
    show(recBtn, false); show(stopBtn, true); show(live, true);
    msg.textContent = 'Recording — read the sentence now.';
    const tick = () => {
      if (rec !== h) return;
      const t = h.seconds(), left = Math.max(0, maxS - t);
      clock.textContent = Math.ceil(left) + ' s left';
      // 15 s in any case; 1.5 s of silence once 4 s have passed
      if (left <= 0 || (t >= AUTO_AFTER_S && t - loudAt >= SILENCE_S)) stop(); else setTimeout(tick, 100);
    };
    tick();
  }
  function stop() {
    if (!rec) return;
    const h = rec; rec = null;
    const got = h.finish(), [minS] = info.clip_seconds;
    if (got.seconds < minS) {
      clips[at] = null;
      screen(at, 'That was ' + got.seconds.toFixed(1) + ' s, too short: read the whole sentence, at least ' + minS + ' s.');
      return;
    }
    clips[at] = got;
    screen(at);
  }
  function redo() { clips[at] = null; screen(at); }
  // the next screen still to record — after this one, then from the first;
  // -1 when every other one is recorded (a refused clip read again goes
  // straight to Finish, the others kept)
  function missing(i) {
    for (let k = 1; k < screens; k++) { const j = (i + k) % screens; if (!clips[j]) return j; }
    return -1;
  }
  function next() {
    const j = missing(at);
    if (j >= 0) screen(j); else save();
  }
  function cancel() {
    if (rec) { try { rec.cancel(); } catch (e) {} rec = null; }
    clips = []; render();
  }

  // ---- the voiceprint made: done, or the refused clip's own screen ----------
  async function save() {
    const fd = new FormData();
    clips.forEach((c, i) => fd.append('clip', new Blob([c.wav], { type: 'audio/wav' }), 'clip' + (i + 1) + '.wav'));
    fd.append('consent', shown.sha256);                  // the text shown, by its own sha256
    step('saving');
    let r, d;
    try { r = await fetch('/api/ask/voiceprint', { method: 'POST', headers: { 'X-Louise-Client': 'web' }, body: fd }); d = await r.json().catch(() => ({})); }
    catch (e) { screen(at, 'The node did not answer (' + (e.message || e) + '): press Finish to try again.'); return; }
    if (r.ok) { step('done'); return; }
    const why = (d && d.detail) || r.statusText;
    if (d && d.clip) { clips[d.clip - 1] = null; screen(d.clip - 1, why[0].toUpperCase() + why.slice(1) + '.'); return; }
    if (d && d.more) { screens = clips.length + 1; screen(clips.length, why[0].toUpperCase() + why.slice(1) + '.'); return; }
    screen(at, why);
  }
  async function forget() {
    try {
      const r = await fetch('/api/ask/voiceprint', { method: 'DELETE', headers: { 'X-Louise-Client': 'web' } });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    } catch (e) { state.textContent = 'not deleted: ' + (e.message || e); return; }
    await load();
  }
  setupBtn.onclick = consent;
  $('vp-agree').onclick = () => screen(0);
  recBtn.onclick = record;
  stopBtn.onclick = stop;
  redoBtn.onclick = redo;
  nextBtn.onclick = next;
  flow.querySelectorAll('.vp-cancel').forEach(b => { b.onclick = cancel; });
  $('vp-close').onclick = load;
  forgetBtn.onclick = forget;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load);
  else load();
})();
