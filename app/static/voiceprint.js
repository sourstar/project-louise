// SPEAKER RECOGNITION, the reader's side (docs/notes/speechbrain-stt-and-
// speaker-id.md §3.3 item 3; app/speaker.py, app/speaker_enrol.py): Settings
// shows the consent text, then records three to five sentences of the
// reader's own voice, 4–15 s each, and sends them with the consent text's
// sha256 to POST /ask/voiceprint. The page only shows what GET
// /ask/voiceprint says: nothing at all where the node names no speaker model
// or the reader has no account of their own. The recordings are not kept,
// here or on the node; the voiceprint never comes back to the page.
(function () {
  'use strict';
  const box = document.getElementById('voiceprint-choice');
  if (!box) return;
  const $ = id => document.getElementById(id);
  const state = $('voiceprint-state'), consent = $('voiceprint-consent'), agreeBox = $('voiceprint-agree-box');
  const agree = $('voiceprint-agree'), recBtn = $('voiceprint-record'), saveBtn = $('voiceprint-save');
  const forgetBtn = $('voiceprint-forget'), setupBtn = $('voiceprint-setup');
  const RATE = 16000;
  const AC = window.AudioContext || window.webkitAudioContext;
  let info = null, clips = [], rec = null;

  function show(el, on) { if (el) el.hidden = !on; }
  function say(text) { state.textContent = text || ''; }
  function recorded() { return clips.reduce((s, c) => s + c.seconds, 0); }
  function refresh() {
    const n = clips.length, [lo, hi] = info.clips, [, maxS] = info.clip_seconds;
    recBtn.textContent = rec ? 'stop (' + Math.round(rec.seconds()) + ' s of ' + maxS + ')'
                             : 'record sentence ' + (n + 1) + (n < lo ? ' of ' + lo : '');
    recBtn.disabled = !agree.checked || (!rec && n >= hi);
    show(saveBtn, n >= lo);
    saveBtn.disabled = !!rec || n < lo || recorded() < info.speech_seconds;
    if (n) say(n + ' recorded, ' + Math.round(recorded()) + ' s of the ' + info.speech_seconds + ' s needed');
  }
  function render() {
    show(box, info && info.available && info.account);
    if (!info || !info.available || !info.account) return;
    clips = [];
    show(consent, false); show(agreeBox, false); show(recBtn, false); show(saveBtn, false);
    show(forgetBtn, info.enrolled); show(setupBtn, true);
    setupBtn.textContent = info.enrolled ? 'record again' : 'set up';
    say(info.again ? 'the node now recognises voices with another model: record again to be recognised'
        : info.enrolled ? 'your voice is recognised' + (info.enrolled_at ? ' (since ' + info.enrolled_at.slice(0, 10) + ')' : '')
        : 'not set up: questions you speak are not recognised as yours');
  }
  async function load() {
    try { const r = await fetch('/ask/voiceprint'); info = r.ok ? await r.json() : null; } catch (e) { info = null; }
    render();
  }
  function setup() {
    consent.textContent = info.consent; agree.checked = false;
    show(consent, true); show(agreeBox, true); show(recBtn, true); show(setupBtn, false);
    say('read this first; then record a few sentences, each spoken naturally');
    refresh();
  }
  // ---- one recording: WebAudio samples, at the page's 16 kHz in a WAV ----
  async function startRec() {
    if (!AC || !navigator.mediaDevices || !window.louiseVoice) { say('this browser cannot record here'); return; }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } }); }
    catch (e) { say('the microphone did not open: ' + (e.message || e)); return; }
    const ctx = new AC(), src = ctx.createMediaStreamSource(stream), node = ctx.createScriptProcessor(4096, 1, 1);
    const chunks = [], t0 = performance.now();
    node.onaudioprocess = ev => { chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0))); };
    src.connect(node); node.connect(ctx.destination);
    const maxMs = info.clip_seconds[1] * 1000;
    rec = { seconds: () => (performance.now() - t0) / 1000,
            tick: setInterval(() => { if (rec && rec.seconds() * 1000 >= maxMs) stopRec(); else refresh(); }, 250),
            finish() {
              clearInterval(this.tick);
              try { node.disconnect(); src.disconnect(); } catch (e) {}
              stream.getTracks().forEach(t => t.stop());
              const x = window.louiseVoice.downsample(chunks, ctx.sampleRate, RATE);
              ctx.close().catch(() => {});
              return x;
            } };
    refresh();
  }
  function stopRec() {
    if (!rec) return;
    const r = rec; rec = null;
    const x = r.finish(), seconds = x.length / RATE, [minS] = info.clip_seconds;
    if (seconds < minS) say('that one was ' + seconds.toFixed(1) + ' s: speak for at least ' + minS + ' s');
    else clips.push({ wav: window.louiseVoice.wavBytes(x), seconds });
    refresh();
  }
  async function save() {
    const fd = new FormData();
    clips.forEach((c, i) => fd.append('clip', new Blob([c.wav], { type: 'audio/wav' }), 'clip' + (i + 1) + '.wav'));
    fd.append('consent', info.consent_sha256);
    saveBtn.disabled = true; say('making your voiceprint…');
    try {
      const r = await fetch('/ask/voiceprint', { method: 'POST', body: fd });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { say(d.detail || r.statusText); clips = []; refresh(); return; }
    } catch (e) { say('the node did not answer: ' + (e.message || e)); refresh(); return; }
    await load();
  }
  async function forget() {
    try {
      const r = await fetch('/ask/voiceprint', { method: 'DELETE' });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    } catch (e) { say('not deleted: ' + (e.message || e)); return; }
    await load();
  }
  setupBtn.onclick = setup;
  agree.onchange = refresh;
  recBtn.onclick = () => (rec ? stopRec() : startRec());
  saveBtn.onclick = save;
  forgetBtn.onclick = forget;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load);
  else load();
})();
