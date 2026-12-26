// The Ask page's voice (app/voice.py, app/static/voice.js; operator,
// 2026-11-07), in a browser with Chromium's fake microphone fed a WAV: the
// microphone records, stops by itself once the speech is over, posts a WAV
// of 16-bit samples at 16 kHz, mono, and fills the question box without
// asking; the speaker asks /v1/audio/speech for each sentence of the answer,
// in order, and stops when tapped; no button for a voice the node does not
// offer; everything inside a phone's width. WHILE THE ANSWER STREAMS
// (operator, 2026-11-08; the stream written from here, a delta at a time):
// each sentence is asked for once the stream has completed it — the first
// before the stream ends — none twice, none half, played in order; a tap
// cancels what is in flight; a typed question waits for the speaker, a
// spoken one is read by itself; a refused playback is said, and a tap starts
// it; a translated answer is read in its own language from its first sentence.
//
//   node ask_voice.js DIR STATIC   — run by tests/test_ask_voice_browser.py
//
// DIR holds ask.html (voice on), ask_off.html (none set), results.html,
// reply.wav (what the fake node speaks) and voice.wav (what the fake
// microphone hears: a tone, then silence, looped). One PASS/FAIL line per check.
const fs = require('fs');
const { launch } = require('./harness');
const [DIR, STATIC] = process.argv.slice(2);
const file = (f, enc = 'utf8') => fs.readFileSync(DIR + '/' + f, enc);
const sleep = ms => new Promise(r => setTimeout(r, ms));
let failures = 0;
function check(ok, what, detail) {
  console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail).slice(0, 600) : ''));
  if (!ok) failures++;
}
const ev = (id, kind, data) => `id: ${id}\nevent: ${kind}\ndata: ${JSON.stringify(data)}\n\n`;
const SENTENCES = ['Dante Alighieri wrote the Divine Comedy early in the fourteenth century [1].',
                   'It is written in Tuscan, the language that became Italian [2].',
                   'Petrarch and Boccaccio followed him.'];
const ANSWER = SENTENCES.join(' ');
const TEXT = 'Who wrote the Divine Comedy?';
const FRENCH = ['Dante Alighieri a écrit la Divine Comédie au début du quatorzième siècle [1].',
                'Elle est écrite en toscan, la langue devenue l\'italien [2].',
                'Pétrarque et Boccace l\'ont suivi.'];
// what the fake node says for a sentence: silence whose length names it
const KNOWN = [...SENTENCES, ...FRENCH];
const wavOf = n => {
  const b = Buffer.alloc(44 + 2 * n);
  b.write('RIFF', 0); b.writeUInt32LE(36 + 2 * n, 4); b.write('WAVE', 8); b.write('fmt ', 12);
  b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(16000, 24);
  b.writeUInt32LE(32000, 28); b.writeUInt16LE(2, 32); b.writeUInt16LE(16, 34); b.write('data', 36); b.writeUInt32LE(2 * n, 40);
  return b;
};
const replyFor = input => wavOf(4000 + 10 * (KNOWN.indexOf(input) + 1));
const sentenceOf = size => KNOWN[(size - 44 - 8000) / 20 - 1];

(async () => {
  const h = await launch({ width: 1200, height: 900, args: [
    '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
    `--use-file-for-fake-audio-capture=${DIR}/voice.wav`, '--autoplay-policy=no-user-gesture-required'] });
  const page = h.page;
  const errors = [], posted = { relay: [], stt: 0, speech: [] };
  // speechDelay: every sentence's wait; slow: a sentence's own; answerJob:
  // 'live' is the answer the test writes into the page's stream itself
  let speechDelay = 0, slow = {}, answerJob = 'a1', offerVoices = false, account = null, fillersReady = [];
  const VOICES = { voices: [{ name: 'Voice A', voice: 'localai://voice-profiles/p1', language: 'en' },
                            { name: 'Voice B', voice: 'localai://voice-profiles/v2', language: 'it' }],
                   default: 'localai://voice-profiles/p1' };
  page.on('pageerror', e => errors.push(e.message));
  h.route(async req => {
    const u = new URL(req.url);
    if (u.pathname === '/ask')
      return req.respond({ status: 200, contentType: 'text/html', body: file(u.searchParams.get('voice') === 'off' ? 'ask_off.html' : 'ask.html') });
    if (u.pathname.startsWith('/static/')) {
      const f = STATIC + '/' + u.pathname.slice(8);
      if (fs.existsSync(f)) return req.respond({ status: 200, contentType: f.endsWith('.css') ? 'text/css' : 'application/javascript', body: fs.readFileSync(f, 'utf8') });
      return req.respond({ status: 404, contentType: 'text/plain', body: '' });
    }
    if (u.pathname === '/api/ask/voices')
      return req.respond({ status: 200, contentType: 'application/json',
                           body: JSON.stringify(offerVoices ? { ...VOICES, account } : { voices: [], default: null, account: null }) });
    // THE PHRASES THAT COVER THE WAIT, the node's routes (#944) as the page sees them
    if (u.pathname === '/api/ask/voice/fillers')
      return req.respond({ status: 200, contentType: 'application/json',
                           body: JSON.stringify({ lang: u.searchParams.get('lang'), voice: 'v', ready: fillersReady }) });
    if (u.pathname === '/api/ask/voice/fillers/used' && req.method === 'POST') {
      posted.used = (posted.used || []).concat([JSON.parse(req.postData).ids]);
      return req.respond({ status: 200, contentType: 'application/json', body: '{"removed":0}' });
    }
    if (u.pathname.startsWith('/fill/'))
      return req.respond({ status: 200, contentType: 'audio/wav', body: wavOf(16000 * 0.4) });
    if (u.pathname === '/api/ask/voice/phrases' && req.method === 'POST') {
      const b = JSON.parse(req.postData); posted.phrases = (posted.phrases || []).concat([b]);
      account = { ...account, phrases: b.on };
      return req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ phrases: b.on }) });
    }
    if (u.pathname === '/api/ask/voice/report' && req.method === 'POST') {
      posted.reports = (posted.reports || []).concat([JSON.parse(req.postData)]);
      return req.respond({ status: 204, contentType: 'text/plain', body: '' });
    }
    if (u.pathname === '/api/ask/voice' && req.method === 'POST') {
      const b = JSON.parse(req.postData); posted.kept = (posted.kept || []).concat([b]);
      account = { ...account, voice: b.voice };
      return req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...VOICES, account }) });
    }
    if (u.pathname === '/v1/audio/transcriptions' && req.method === 'POST') {
      posted.stt++;
      return req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ text: ' ' + TEXT }) });
    }
    if (u.pathname === '/v1/audio/speech' && req.method === 'POST') {
      const b = JSON.parse(req.postData); posted.speech.push(b);
      b.__reading = (req.headers || {})['louise-reading'] || null;
      const wait = b.input in slow ? slow[b.input] : speechDelay;
      if (wait) await sleep(wait);
      return req.respond({ status: 200, contentType: 'audio/wav',
                           body: KNOWN.includes(b.input) && answerJob === 'live' ? replyFor(b.input) : file('reply.wav', null) });
    }
    if (u.pathname === '/ask/relay' && req.method === 'POST') {
      const b = JSON.parse(req.postData); posted.relay.push(b);
      return req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: b.kind === 'search' ? 's1' : answerJob }) });
    }
    if (u.pathname === '/ask/relay/s1/events')
      return req.respond({ status: 200, contentType: 'text/event-stream',
        body: ev(1, 'result', { html: file('results.html'), search_id: 'sid' }) + ev(2, 'end', { state: 'done', reason: '' }) });
    if (u.pathname === '/ask/relay/a1/events')
      return req.respond({ status: 200, contentType: 'text/event-stream',
        body: ev(1, 'delta', { text: ANSWER.slice(0, 40) }) + ev(2, 'delta', { text: ANSWER.slice(40) }) + ev(3, 'end', { state: 'done', reason: '' }) });
    return req.respond({ status: 200, contentType: 'text/plain', body: '' });
  });
  const until = async (fn, ms = 8000, arg) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await page.evaluate(fn, arg)) return true; await sleep(40); }
    return false;
  };
  // what the page posts, read in the page: the very bytes of the WAV
  const spy = () => page.evaluate(() => {
    window.__posts = [];
    const f = window.fetch;
    window.fetch = async (url, o) => {
      if (String(url).includes('/v1/audio/transcriptions')) {
        const fields = {};
        for (const [k, v] of o.body.entries()) fields[k] = typeof v === 'string' ? v : null;
        const bytes = new Uint8Array(await o.body.get('file').arrayBuffer());
        __posts.push({ fields, bytes: Array.from(bytes), type: o.body.get('file').type });
      }
      return f(url, o);
    };
  });
  // the WAV as the node's VAD reads it (app/transcribe.py pcm16_mono_16k)
  const wav = b => {
    const v = new DataView(Uint8Array.from(b).buffer), s = (o, n) => String.fromCharCode(...b.slice(o, o + n));
    const n = v.getUint32(40, true) / 2;
    let peak = 0; for (let i = 0; i < n; i++) peak = Math.max(peak, Math.abs(v.getInt16(44 + 2 * i, true)));
    return { riff: s(0, 4), wave: s(8, 4), fmt: s(12, 4), pcm: v.getUint16(20, true), channels: v.getUint16(22, true),
             rate: v.getUint32(24, true), bits: v.getUint16(34, true), data: s(36, 4), size: v.getUint32(4, true),
             samples: n, length: b.length, peak };
  };

  await page.goto('http://localhost/ask');      // a secure context: the browser opens a microphone here
  // THE PIECES' BUDGETS (operator, 2026-11-26: the first sound within a
  // second): a node that makes speech at once, so every sentence fits and is
  // read whole, as the tests below were written; test 24 sets the node's own rates
  const FAST = JSON.stringify({ per_step_char: 0.001, overhead: 0, fixed: true });
  await page.evaluate(k => localStorage.setItem('louise-voice-rates', k), FAST);
  await page.goto('http://localhost/ask');
  await spy();

  // 1. the buttons of the voices the node offers
  check(await page.evaluate(() => !document.getElementById('mic').hidden), '1. the microphone is shown');
  check(await page.evaluate(() => document.getElementById('speak').hidden), '1. the speaker waits for an answer');
  check(await page.evaluate(() => document.getElementById('voice-choice').hidden), '1. one voice or none: nothing to choose');

  // 2. tap, speak, quiet: it stops by itself, posts the WAV, fills the box
  await page.evaluate(() => { window.__toneRed = [];
    addEventListener('louise-ready-tone', () => __toneRed.push(document.getElementById('mic').classList.contains('rec'))); });
  await page.click('#mic');
  check(await until(() => document.getElementById('mic').classList.contains('rec')
                       && /recording/.test(document.getElementById('mic-status').textContent), 4000),
        '2. recording is shown plainly', await page.evaluate(() => document.getElementById('mic-status').textContent));
  check(await until(() => __posts.length === 1, 12000), '2. it stops by itself after the speech, and posts');
  check(await until(() => document.getElementById('q').value === 'Who wrote the Divine Comedy?', 4000),
        '2. the question box holds the text', await page.evaluate(() => document.getElementById('q').value));
  const p1 = (await page.evaluate(() => __posts))[0];
  const w1 = wav(p1.bytes);
  check(w1.riff === 'RIFF' && w1.wave === 'WAVE' && w1.fmt === 'fmt ' && w1.data === 'data'
        && w1.size === w1.length - 8 && w1.length === 44 + 2 * w1.samples, '2. a RIFF WAVE file, whole', w1);
  check(w1.pcm === 1 && w1.channels === 1 && w1.rate === 16000 && w1.bits === 16, '2. 16-bit PCM, 16 kHz, mono', w1);
  check(w1.samples > 16000 * 1.5 && w1.samples < 16000 * 12, '2. the recording, speech and the quiet after it', w1.samples);
  check(w1.peak > 3000, '2. the speech is in it', w1.peak);
  // THE READY PING (operator, 2026-11-26): one soft tone when the microphone turns red
  check(await page.evaluate(() => louiseVoice.tones()) === 1 && (await page.evaluate(() => __toneRed)).join() === 'true',
        '2. one ready tone, once the microphone is red', await page.evaluate(() => ({ n: louiseVoice.tones(), red: __toneRed })));
  check(p1.type === 'audio/wav' && p1.fields.response_format === 'json' && !('model' in p1.fields)
        && !('language' in p1.fields), '2. no model named, and no language while results show in their own', p1.fields);
  // HANDS-FREE (operator, 2026-11-11): asked at once, as Ask asks, and the answer read by itself
  const relayed = async n => { const t0 = Date.now(); while (posted.relay.length < n && Date.now() - t0 < 8000) await sleep(40); };
  await relayed(2);
  check(posted.relay.length === 2 && posted.relay[0].kind === 'search' && posted.relay[1].kind === 'answer'
        && posted.relay[0].search.query === TEXT, '2. asked by itself, as Ask asks: search, then the answer', posted.relay);
  check(await until(() => document.getElementById('speak').classList.contains('on'), 8000), '2. the answer is read by itself');
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000)
        && JSON.stringify(posted.speech.map(b => b.input)) === JSON.stringify(SENTENCES),
        '2. every sentence, in order', posted.speech.map(b => b.input));
  check(await page.evaluate(() => document.getElementById('mic-status').hidden && !document.getElementById('mic').classList.contains('rec')),
        '2. the microphone is idle again');
  // after the reading's checks: waiting here earlier let the short fake reading end unseen (architecture, 2026-11-26)
  check(await until(() => louiseVoice.toneContext() && louiseVoice.toneContext().state === 'suspended', 3000),
        '2. and the tone\'s context sleeps once the recording is over', await page.evaluate(() => louiseVoice.toneContext().state));

  // 3. TAP AND TAP AGAIN ABORTS (operator, 2026-11-28: "a second tap while
  //    it's recording aborts the recording and the mic goes back to idle"):
  //    nothing sent; then a recording that ends by itself goes in the page's
  //    answer language; the question asked is replaced, one typed and not
  //    yet asked is added to
  await h.select('#lang', 'it');
  await page.click('#mic');
  await until(() => document.getElementById('mic').classList.contains('rec'), 4000);
  await sleep(700);
  await page.click('#mic');
  await sleep(1500);
  check(await page.evaluate(() => __posts.length === 1 && !document.getElementById('mic').classList.contains('rec')),
        '3. a second tap aborts: nothing sent, the microphone idle', await page.evaluate(() => __posts.length));
  await page.click('#mic');
  check(await until(() => __posts.length === 2, 12000), '3. one that ends by itself is sent');
  const p2 = (await page.evaluate(() => __posts))[1];
  check(p2.fields.language === 'it', '3. the page\'s answer language goes with it', p2.fields);
  check(await until(t => document.getElementById('q').value === t, 4000, TEXT),
        '3. the question already asked is replaced by the new one', await page.evaluate(() => document.getElementById('q').value));
  await relayed(4);
  check(posted.relay.length === 4 && posted.relay[2].search.query === TEXT, '3. and asked', posted.relay.slice(2));
  await until(() => !document.getElementById('speak').classList.contains('on'), 15000);
  await page.evaluate(() => { document.getElementById('q').value = 'In short:'; });
  await page.click('#mic');
  check(await until(() => __posts.length === 3, 12000), '3. spoken after a question typed and not yet asked');
  check(await until(t => document.getElementById('q').value === 'In short: ' + t, 4000, TEXT),
        '3. the text is added to it', await page.evaluate(() => document.getElementById('q').value));
  await relayed(6);
  check(posted.relay.length === 6 && posted.relay[4].search.query === 'In short: ' + TEXT, '3. and the whole asked', posted.relay.slice(4));
  await until(() => document.getElementById('speak').classList.contains('on'), 8000);
  await until(() => !document.getElementById('speak').classList.contains('on'), 15000);
  posted.speech.length = 0;

  // 4. an answer: the speaker reads it sentence by sentence, in order
  await page.evaluate(async () => { document.getElementById('q').value = 'Who wrote the Divine Comedy?'; await ask(); });
  check(await until(() => !document.getElementById('speak').hidden, 4000), '4. the speaker is shown once the answer is there');
  await page.click('#speak');
  check(await until(() => document.getElementById('speak').classList.contains('on'), 2000), '4. reading is shown');
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '4. and ends with the answer');
  check(JSON.stringify(posted.speech.map(b => b.input)) === JSON.stringify(SENTENCES),
        '4. one request per sentence, in order', posted.speech.map(b => b.input));
  check(posted.speech.every(b => b.language === 'it' && !('model' in b) && !('voice' in b)),
        '4. the node\'s model and voice: the page names neither', posted.speech);

  // 5. A TAP PAUSES, THE NEXT RESUMES (operator, 2026-11-27: "I do", to a true
  //    pause): the player paused at its place, nothing aborted, nothing made
  //    twice; resumed, the same sentence goes on and the next ones follow
  posted.speech.length = 0; speechDelay = 400;
  await page.click('#speak');
  check(await until(() => document.getElementById('speak').classList.contains('on'), 2000), '5. reading again');
  for (const t5 = Date.now(); posted.speech.length < 1 && Date.now() - t5 < 3000;) await sleep(40);
  await sleep(300);
  await page.click('#speak');
  check(await until(() => document.getElementById('speak').classList.contains('paused'), 1000), '5. a tap pauses it, and says so',
        await page.evaluate(() => document.getElementById('speak').className));
  const at5 = posted.speech.length;
  await sleep(1500);
  check(await page.evaluate(() => document.getElementById('speak').classList.contains('on')), '5. paused is not stopped');
  check(posted.speech.length >= at5, '5. nothing in flight was aborted', posted.speech.length);
  await page.click('#speak');
  check(await until(() => !document.getElementById('speak').classList.contains('paused'), 1000), '5. the next tap resumes');
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '5. and the reading goes to its end');
  check(JSON.stringify(posted.speech.map(b => b.input)) === JSON.stringify(SENTENCES),
        '5. every sentence asked for once, in order: nothing made twice', posted.speech.map(b => b.input));
  speechDelay = 0;

  // 6. a new question takes the speaker away
  await page.evaluate(async () => { await search(); });
  check(await page.evaluate(() => document.getElementById('speak').hidden), '6. a new search: nothing to read');

  // 7. a phone's width: the box, the microphone and the speaker inside the screen
  await h.resize(360, 780);
  await page.evaluate(async () => { await ask(); });
  await until(() => !document.getElementById('speak').hidden, 4000);
  const m = await page.evaluate(() => {
    const r = id => { const b = document.getElementById(id).getBoundingClientRect(); return { left: b.left, right: b.right, top: b.top, width: b.width }; };
    return { q: r('q'), mic: r('mic'), speak: r('speak'), scroll: document.documentElement.scrollWidth, width: window.innerWidth };
  });
  check(m.mic.right <= 360 && m.speak.right <= 360 && m.scroll <= 360, '7. nothing past a 360 px screen', m);
  check(m.q.right <= m.mic.left && Math.abs(m.q.top - m.mic.top) < 2 && m.q.width > 200,
        '7. the microphone beside the box, the box still wide', m);
  check(m.mic.width >= 40, '7. a finger-sized microphone', m.mic.width);

  // ---- while the answer streams (operator, 2026-11-08) ----------------------
  // In the page: the answer's stream is written from here (__live.emit); each
  // speech request is recorded with whether the stream had ended and how it
  // ended (answered, aborted); each sound played, by the sentence it speaks.
  await page.evaluate(() => {
    const Real = window.EventSource;
    window.__lives = 0; window.__live = null;
    window.EventSource = function (url) {
      if (!/\/ask\/relay\/live\//.test(url)) return new Real(url);
      const ls = {}; let id = 0;
      const es = { readyState: 1, onerror: null, close() { this.readyState = 2; },
                   addEventListener(k, f) { (ls[k] = ls[k] || []).push(f); },
                   emit(k, d) { if (this.readyState === 2) return;
                                id++; for (const f of ls[k] || []) f({ data: JSON.stringify(d), lastEventId: String(id) }); } };
      window.__live = es; window.__lives++; return es;
    };
    Object.assign(window.EventSource, { CONNECTING: 0, OPEN: 1, CLOSED: 2 });
    window.__speech = [];
    const f = window.fetch;
    window.fetch = (url, o) => {
      const p = f(url, o);
      if (String(url).includes('/v1/audio/speech')) {
        const b = JSON.parse(o.body), rec = { input: b.input, language: b.language, state: 'pending',
                                              ended: !window.__live || window.__live.readyState === 2 };
        __speech.push(rec);
        p.then(() => { rec.state = 'answered'; }, e => { rec.state = e && e.name === 'AbortError' ? 'aborted' : 'failed'; });
      }
      return p;
    };
    window.__sizes = {}; window.__played = [];
    const mk = URL.createObjectURL;
    URL.createObjectURL = b => { const u = mk(b); __sizes[u] = b.size; return u; };
    window.__play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      if (String(this.src).startsWith('blob:')) __played.push(__sizes[this.src]);
      return __play.call(this);
    };
    window.__toasts = [];
    const ts = toast; toast = function (m) { __toasts.push(m); return ts(m); };
  });
  answerJob = 'live';
  const emit = (k, d) => page.evaluate(o => __live.emit(o.k, o.d), { k, d });
  const reset = () => { posted.speech.length = 0; return page.evaluate(() => { __speech.length = 0; __played.length = 0; __toasts.length = 0; }); };
  const inputs = () => page.evaluate(() => __speech.map(s => s.input));
  const played = async () => (await page.evaluate(() => __played)).map(sentenceOf);
  const on = () => page.evaluate(() => document.getElementById('speak').classList.contains('on'));
  // a question asked; resolves once its answer's stream is open
  const asked = async how => {
    const n = await page.evaluate(() => __lives);
    await how();
    return until(k => __lives > k, 8000, n);
  };

  // 8. a text cut as it streams, at any split, is cut as it is whole
  const cuts = await page.evaluate(texts => {
    const bad = [];
    for (const t of texts) for (let n = 0; n < 300; n++) {
      const r = { at: 0, off: 0, lang: 'it' }, got = [];
      for (let i = 0; i < t.length;) { i = Math.min(t.length, i + 1 + Math.floor(Math.random() * 14)); got.push(...louiseVoice.cut(r, t.slice(0, i), false)); }
      got.push(...louiseVoice.cut(r, t, true), ...louiseVoice.cut(r, t, true));
      if (JSON.stringify(got) !== JSON.stringify(louiseVoice.sentences(t, 'it'))) bad.push(got);
    }
    return bad.slice(0, 2);
  }, [ANSWER, 'Breve. Anche breve. Poi una frase molto più lunga, abbastanza lunga.\n\nUn titolo\n'
              + 'L\'art. 3 del D.Lgs. 196/2003 lo dice [4]. Sì.\nE questa è la fine, davvero. Ok.']);
  check(cuts.length === 0, '8. a text cut as it streams is cut in the pieces it has whole', cuts);

  // 8. a typed question, its answer streamed: silent until the speaker is
  //    tapped; then each sentence asked for as soon as the stream completes it
  await reset();
  slow = { [SENTENCES[0]]: 700 };          // the first one's speech comes back last
  check(await asked(() => page.evaluate(() => { document.getElementById('q').value = 'Who wrote it?'; ask(); })),
        '8. the answer streams');
  await emit('delta', { text: SENTENCES[0] + ' It is wri' });
  check(await until(() => !document.getElementById('speak').hidden, 2000), '8. the speaker is there while the answer is written');
  await sleep(600);
  check(posted.speech.length === 0 && !(await on()), '8. a typed question: nothing is read by itself', posted.speech);
  await page.click('#speak');
  check(await until(() => document.getElementById('speak').classList.contains('on'), 2000), '8. a tap: reading');
  await sleep(500);
  check(posted.speech.length === 0, '8. a first sentence the next could still join is not asked for yet', posted.speech);
  await emit('delta', { text: 'tten in Tuscan, the language' });
  check(await until(() => __speech.length >= 1, 3000), '8. the first sentence is asked for once the next has begun');
  let sp = await page.evaluate(() => __speech);
  check(sp.length === 1 && sp[0].input === SENTENCES[0] && !sp[0].ended && sp[0].language === 'it',
        '8. exactly the first sentence, whole, before the stream ends', sp);
  await emit('delta', { text: ' that became Italian [2]. Petrarch and Boccaccio fol' });
  check(await until(() => __speech.length >= 2, 3000), '8. the second as soon as it is complete, the first still being made');
  const ph = await page.evaluate(() => {
    const b = document.getElementById('speak').getBoundingClientRect();
    return { right: b.right, scroll: document.documentElement.scrollWidth, label: document.getElementById('speak').textContent.trim() };
  });
  check(ph.right <= 360 && ph.scroll <= 360 && ph.label === 'pause', '8. reading, on a phone: the speaker inside the screen', ph);
  await emit('delta', { text: 'lowed him.' });
  await sleep(500);
  check(posted.speech.length === 2, '8. the last sentence waits for the stream\'s end: it could still grow', posted.speech.map(b => b.input));
  await emit('end', { state: 'done', reason: '' });
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '8. the reading ends with the answer');
  sp = await page.evaluate(() => __speech);
  check(JSON.stringify(sp.map(s => s.input)) === JSON.stringify(SENTENCES) && sp.every(s => s.state === 'answered'),
        '8. every sentence asked for once, whole, in order', sp);
  check(JSON.stringify(await played()) === JSON.stringify(SENTENCES), '8. played in order, the first though its speech came last', await played());
  const order = posted.speech.map(b => b.__reading);
  check(order.every((h, i) => h && h.replace(/\/last$/, '').endsWith('/' + i) && h.split('/')[0] === order[0].split('/')[0])
        && order[order.length - 1].endsWith('/last') && order.slice(0, -1).every(h => !h.endsWith('/last')),
        '8. each sentence names its reading and its place (the node keeps the order: speech.Turns)', order);
  slow = {};

  // 9. paused while the answer is still written: the fetches in flight go on,
  //    nothing is played while paused; resumed, the whole answer is read once
  await reset(); speechDelay = 1500;
  await asked(() => page.evaluate(() => { ask(); }));
  await emit('delta', { text: SENTENCES.slice(0, 2).join(' ') + ' Petrarch and Boccaccio fol' });
  await page.click('#speak');
  check(await until(() => __speech.length === 2, 3000), '9. two sentences being made', await inputs());
  await page.click('#speak');
  await sleep(300);
  check(await page.evaluate(() => __speech.every(s => s.state !== 'aborted')), '9. a pause cancels nothing',
        await page.evaluate(() => __speech));
  await emit('delta', { text: 'lowed him.' });
  await emit('end', { state: 'done', reason: '' });
  await sleep(2000);
  check((await played()).length === 0 && await on(), '9. paused: nothing is played meanwhile', await played());
  await page.click('#speak');
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '9. resumed, it reads to its end');
  check((await played()).length === SENTENCES.length && posted.speech.length === SENTENCES.length,
        '9. every sentence played once, none made twice', { played: await played(), posted: posted.speech.length });

  // 10. a new question stops the reading too
  await reset();
  await asked(() => page.evaluate(() => { ask(); }));
  await emit('delta', { text: SENTENCES[0] + ' It is written in Tuscan, the' });
  await page.click('#speak');
  check(await until(() => __speech.length === 1, 3000), '10. reading');
  await page.evaluate(() => { search(); });
  check(await until(() => __speech.every(s => s.state === 'aborted') && !document.getElementById('speak').classList.contains('on'), 3000),
        '10. a new question: what was being made is cancelled', await page.evaluate(() => __speech));
  await sleep(1800);
  check(posted.speech.length === 1 && (await played()).length === 0, '10. and nothing more is read', posted.speech.length);
  speechDelay = 0;

  // 11. a question the microphone wrote is asked by itself, and its answer read by itself
  await reset();
  await page.evaluate(() => { document.getElementById('q').value = ''; });
  check(await asked(() => page.click('#mic')), '11. tap and speak: it is asked by itself');
  check(await page.evaluate(t => document.getElementById('q').value === t, TEXT), '11. the microphone wrote the question');
  // operator, 2026-11-12: no keyboard unless the box is tapped; the microphone
  // grey while the question runs, its base colour once it is answered
  check(await page.evaluate(() => document.activeElement !== document.getElementById('q')),
        '11. the question box is not focused (a phone would open its keyboard)');
  const micLook = () => page.evaluate(() => { const m = document.getElementById('mic');
    return { disabled: m.disabled, rec: m.classList.contains('rec'), color: getComputedStyle(m).color }; });
  const waiting = await micLook();
  check(waiting.disabled && !waiting.rec, '11. while the question runs the microphone is grey and inert', waiting);
  await page.evaluate(() => document.getElementById('mic').click());
  await sleep(300);
  check(!(await micLook()).rec, '11. a tap meanwhile does nothing');
  await emit('delta', { text: SENTENCES[0] + ' It is written in Tuscan, the' });
  check(await until(() => __speech.length === 1, 3000), '11. the first sentence is asked for by itself, before the stream ends',
        await page.evaluate(() => __speech));
  check(await on(), '11. and reading is shown');
  await emit('delta', { text: ' language that became Italian [2]. ' + SENTENCES[2] });
  await emit('end', { state: 'done', reason: '' });
  check(await until(() => !document.getElementById('mic').disabled, 4000), '11. answered: the microphone is ready again',
        await micLook());
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '11. read to the end');
  check(JSON.stringify(await inputs()) === JSON.stringify(SENTENCES) && JSON.stringify(await played()) === JSON.stringify(SENTENCES),
        '11. every sentence, in order', { asked: await inputs(), played: await played() });

  // 12. the browser refuses to play: the speaker stays, one line says so,
  //     nothing more is fetched, and a tap starts the reading
  await reset();
  await page.evaluate(() => {
    HTMLMediaElement.prototype.play = function () {
      if (String(this.src).startsWith('blob:')) return Promise.reject(new DOMException('no gesture', 'NotAllowedError'));
      return __play.call(this);
    };
  });
  await asked(() => page.evaluate(() => { ask(); }));     // the same spoken question, asked again
  await emit('delta', { text: SENTENCES[0] + ' It is written in Tuscan, the' });
  check(await until(() => __toasts.length > 0, 4000), '12. refused: it is said', await page.evaluate(() => __toasts));
  const t12 = await page.evaluate(() => __toasts);
  check(t12.length === 1 && /did not let the page play sound — tap the speaker/.test(t12[0]), '12. in one plain line', t12);
  check(await page.evaluate(() => !document.getElementById('speak').hidden && !document.getElementById('speak').classList.contains('on')),
        '12. the speaker is shown, ready for a tap');
  const n12 = posted.speech.length;
  await emit('delta', { text: ' language that became Italian [2]. ' + SENTENCES[2] });
  await emit('end', { state: 'done', reason: '' });
  await sleep(600);
  check(posted.speech.length > n12 && (await played()).length === 0,
        '12. meanwhile the rest is made into speech (buffered), and nothing is played',
        posted.speech.map(b => b.input));
  await page.evaluate(() => {
    HTMLMediaElement.prototype.play = function () {
      if (String(this.src).startsWith('blob:')) __played.push(__sizes[this.src]);
      return __play.call(this);
    };
  });
  await reset();
  await page.click('#speak');
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000) && JSON.stringify(await played()) === JSON.stringify(SENTENCES),
        '12. a tap reads it, from the first sentence', await played());

  // 13. the answer shown again while it is read: the same text repeats
  //     nothing; a translation is read in its language, from its first sentence
  await reset(); speechDelay = 300;
  await asked(() => page.evaluate(() => { document.getElementById('q').value = 'Who wrote it?'; ask(); }));
  await emit('delta', { text: ANSWER });
  await emit('end', { state: 'done', reason: '' });
  await page.click('#speak');
  check(await until(() => __speech.length >= 1, 3000), '13. reading');
  await page.evaluate(() => showAnswer(answerRaw, answerLang));
  await sleep(150);
  const k = await page.evaluate(fr => { const k = __speech.length; showAnswer(fr, 'fr'); return k; }, FRENCH.join(' '));
  check(await until(() => !document.getElementById('speak').classList.contains('on'), 15000), '13. read to the end');
  sp = await page.evaluate(() => __speech);
  const before = sp.slice(0, k).map(s => s.input);
  check(before.length >= 1 && new Set(before).size === before.length && before.every((s, i) => s === SENTENCES[i]),
        '13. the same text shown again: nothing asked twice', before);
  check(JSON.stringify(sp.slice(k).map(s => s.input)) === JSON.stringify(FRENCH) && sp.slice(k).every(s => s.language === 'fr'),
        '13. the translation, in French, from its first sentence', sp.slice(k));
  const pl = await played();
  check(pl.slice(pl.indexOf(FRENCH[0])).join('|') === FRENCH.join('|') && pl.every(s => FRENCH.includes(s) || SENTENCES.includes(s)),
        '13. played: the translation, after what was read of the original', pl);
  speechDelay = 0; answerJob = 'a1';

  // 18. a production-shaped answer (München's measurement, 2026-11-08: every
  //     sentence cut at the stream's end): Italian, citations, paragraphs,
  //     ~90 deltas of a few words; tapped at the first word
  await reset(); answerJob = 'live';
  await asked(() => page.evaluate(() => { document.getElementById('q').value = 'Chi scrisse la Commedia?'; ask(); }));
  // its FIRST sentence over 90 characters, with commas: read whole (operator, 2026-11-26)
  const LONGFIRST = 'Il poema, composto in terzine incatenate di endecasillabi, si divide in tre cantiche e cento canti complessivi [1].';
  const LONG = LONGFIRST + ' La Divina Commedia fu scritta da Dante Alighieri tra il 1304 e il 1321 [1]. '
    + 'È considerata il capolavoro della letteratura italiana [2][3].\n\n'
    + 'Il poema si divide in tre cantiche: Inferno, Purgatorio e Paradiso [1]. '
    + 'Ognuna conta trentatré canti, più il proemio [4]. Dante vi narra un viaggio nell\'aldilà [2].\n'
    + 'G. Boccaccio la chiamò divina, e il nome rimase nelle edizioni successive [5].';
  const words = LONG.match(/\S+\s*/g);
  await emit('delta', { text: words[0] });
  await until(() => !document.getElementById('speak').hidden, 2000);
  await page.click('#speak');
  for (let i = 1; i < words.length; i++) { await emit('delta', { text: words[i] }); await sleep(25); }
  const lastWordAt = await page.evaluate(() => louiseVoice.timeline().last_word);
  await emit('end', { state: 'done', reason: '' });
  await until(() => __speech.length >= 4, 8000);
  const t18 = await page.evaluate(() => louiseVoice.timeline());
  // a long first sentence goes WHOLE, up to its full stop (operator, 2026-11-26)
  const sent18 = await page.evaluate(() => __speech.map(b => b.input));
  check(sent18[0] === LONGFIRST && t18.sentences[0].chars === LONGFIRST.length,
        '18. the first sentence asked for is the whole first sentence, not cut at a comma', sent18.slice(0, 2));
  check(Array.isArray(t18.started) && t18.started.length === 1, '18. the reading\'s start is kept', t18.started);
  check(Array.isArray(t18.taps) && t18.taps.length === 1 && t18.taps[0] < lastWordAt && t18.started[0] >= t18.taps[0],
        '18. the tap is kept, beside the start it made', { taps: t18.taps, started: t18.started, lastWordAt });
  check(t18.sentences.length >= 4 && t18.sentences[0].cut < lastWordAt - 500,
        '18. a production-shaped stream is cut while it is written, not at its end',
        { lastWordAt, t18, text: await page.evaluate(() => document.getElementById('answer').textContent),
          lives: await page.evaluate(() => __lives), on: await on() });
  answerJob = 'a1';

  // 24. THE FIRST SOUND WITHIN A SECOND (operator, 2026-11-26), at the node's
  //     own rates (24 ms a char at 16 steps, 71 ms of sound a char): a long
  //     first sentence, streamed, goes in pieces — the first within its
  //     one-second budget, cut at a boundary while the sentence is still being
  //     written, each next sized to be made while the one before plays — and
  //     the pause before a piece is its boundary's
  // not fixed: what a clip teaches moves the rates (the fake node's clips say no times, so none do here)
  await page.evaluate(() => louiseVoice.setRates({ per_step_char: 1.5, overhead: 150, audio_char: 71, full: 32 }));
  await reset(); answerJob = 'live';
  await asked(() => page.evaluate(() => { document.getElementById('q').value = 'Chi scrisse la Commedia?'; ask(); }));
  const W24 = (LONGFIRST + ' Ognuna conta trentatré canti, più il proemio [4].').match(/\S+\s*/g);
  await emit('delta', { text: W24[0] });
  await until(() => !document.getElementById('speak').hidden, 2000);
  await page.click('#speak');
  let firstAskedAt = null;
  for (let i = 1; i < W24.length; i++) {
    await emit('delta', { text: W24[i] }); await sleep(25);
    if (firstAskedAt === null && (await page.evaluate(() => __speech.length))) firstAskedAt = i;
  }
  await emit('end', { state: 'done', reason: '' });
  await until(() => __speech.length >= 4, 8000);
  await until(() => !document.getElementById('speak').classList.contains('on'), 20000);
  const t24 = await page.evaluate(() => louiseVoice.timeline());
  const in24 = await page.evaluate(() => __speech.map(b => b.input));
  const b0 = t24.sentences[0].budget;
  check(b0 >= 24 && b0 <= 40 && in24[0].length <= b0 && LONGFIRST.startsWith(in24[0]),
        '24. the first piece fits the one-second budget at 16 steps', { b0, first: in24[0] });
  check(firstAskedAt !== null && firstAskedAt < W24.length - 8,
        '24. and is asked for while its sentence is still being written', { firstAskedAt, words: W24.length });
  check(in24.join(' ').replace(/\s+/g, ' ') === W24.join('').trim().replace(/\s+/g, ' '),
        '24. the pieces are the text, every word once, in order', in24);
  const kinds = t24.sentences.map(t => t.gap);
  check(kinds.includes('comma') && kinds[kinds.length - 1] === 'sentence',
        '24. each piece says the boundary it was cut at', { kinds, in24, budgets: t24.sentences.map(t => t.budget) });
  const ci = kinds.indexOf('comma'), pause = t24.sentences[ci + 1].play - t24.sentences[ci].end;
  check(pause >= 170, '24. the piece after a comma starts after a comma\'s pause', { pause, row: t24.sentences[ci] });
  check(t24.sentences.slice(1, -1).every((t, k) => t.budget >= t24.sentences[k].chars),
        '24. each next piece holds at least what the one before did (it is made while that one plays)',
        t24.sentences.map(t => [t.chars, t.budget]));
  const trimmed = await page.evaluate(() => {
    // 0.5 s of silence, 0.2 s of sound, 0.5 s of silence at 16 kHz
    const n = 16000 * 1.2, x = new Float32Array(n); for (let i = 8000; i < 11200; i++) x[i] = 0.5 * Math.sin(i / 3);
    const w = louiseVoice.wavBytes(x), cut = louiseVoice.trimWav(w, true, true), keep = louiseVoice.trimWav(w, false, true);
    return [w.byteLength, cut.byteLength, keep.byteLength];
  });
  check(trimmed[1] < 44 + 2 * 16000 * 0.3 && trimmed[2] > 44 + 2 * 16000 * 0.69 && trimmed[2] < trimmed[0],
        '24. the silence the model left at a cut is trimmed, at the side cut', trimmed);
  // a fading tail, -40 dBFS, is speech: never trimmed (operator, 2026-11-26: the last word cut while fading)
  const fade24 = await page.evaluate(() => {
    const n = 16000, x = new Float32Array(n);
    for (let i = 0; i < 4000; i++) x[i] = 0.5 * Math.sin(i / 3);        // a word, 250 ms
    for (let i = 4000; i < 8000; i++) x[i] = 0.01 * Math.sin(i / 3);    // its fading end, -40 dBFS, 250 ms
    const w = louiseVoice.wavBytes(x);
    return [louiseVoice.trimWav(w, false, true).byteLength, 44 + 2 * 8000];
  });
  check(fade24[0] >= fade24[1], '24. a fading word\'s end, quiet but speech, is kept', fade24);
  // THE SAME ANSWER READ AGAIN IS CUT IN THE SAME PIECES, whatever was
  // learned meanwhile (its rates are taken once, when it was asked): the
  // node's kept clips serve it (operator, 2026-11-09)
  await page.evaluate(() => { for (let k = 0; k < 4; k++) louiseVoice.learn({ chars: 30, steps: 16, synth: 200, audio: 2100, n: 0 }); });
  const moved = await page.evaluate(() => louiseVoice.rates().per_step_char);
  await page.evaluate(() => { __speech.length = 0; });
  await page.click('#speak');
  await until(n => __speech.length >= n, 8000, in24.length);
  await until(() => !document.getElementById('speak').classList.contains('on'), 20000);
  const again24 = await page.evaluate(() => __speech.map(b => b.input));
  check(moved < 1.5 && JSON.stringify(again24) === JSON.stringify(in24),
        '24. read again after the rates moved: the same pieces', { moved, in24, again24 });
  // never after a full stop inside a sentence: an abbreviation, an initial, a number's (architecture, 2026-11-26)
  const cuts24 = await page.evaluate(() => {
    const v = louiseVoice, cutsOf = (s, max) => { const out = []; let x = s; for (let n = 0; x && n < 20; n++) {
      const g = x.length > max ? v.split(x, max) : null; if (!g) { out.push(x); break; } out.push(g[0]); x = g[1]; } return out; };
    return [cutsOf("Ai sensi dell'art. 5 del decreto legislativo n. 196 del 2003 il titolare risponde [1].", 18),
            cutsOf('Lo storico G. Cesare scrisse che il prof. Bianchi aveva torto sul punto [2].', 20),
            cutsOf('东京是日本的首都和最大的城市，人口超过一千三百万；它也是世界上最大的都市圈之一。', 20)];
  });
  check(cuts24[0].concat(cuts24[1]).every(p => !/(art|n|G|prof)\.$/.test(p)),
        '24. no piece ends at an abbreviation or an initial', cuts24.slice(0, 2));
  check(cuts24[2].length >= 2 && /[，；]$/.test(cuts24[2][0])
        && cuts24[2].join('') === '东京是日本的首都和最大的城市，人口超过一千三百万；它也是世界上最大的都市圈之一。',
        '24. a language without spaces is cut at its own comma or semicolon', cuts24[2]);
  // A SENTENCE'S END INSIDE THE STREAM'S OPEN TEXT is a cut, a sentence's
  // own (architecture, 2026-11-26: three streamed answers cut "… di cinque"
  // | "anni. Per …"); an abbreviation's stop never is
  const ends24 = await page.evaluate(() => ['Il termine è di cinque anni. Per i danni il termine è diverso',
    'La legge lo vieta. Il divieto vale per tutti', 'Sì, il contratto è nullo. La nullità può essere fatta valere']
    .map(s => louiseVoice.split(s, 30, true)));
  check(JSON.stringify(ends24.map(g => g && [g[0], g[2]])) === JSON.stringify([
          ['Il termine è di cinque anni.', 'sentence'], ['La legge lo vieta.', 'sentence'],
          ['Sì, il contratto è nullo.', 'sentence']]),
        '24. a finished sentence in the stream\'s open text is cut at its full stop', ends24);
  const abbr24 = await page.evaluate(() => [
    louiseVoice.sentences('Nach § 3 Abs. 1 BGB gilt das z. B. auch für Hrn. Meier und andere. Das ist klar und gut so.'),
    louiseVoice.sentences('As e.g. the U.S. Supreme Court held in Smith v. Jones, it is so. The next sentence is here.')]);
  check(abbr24.every(x => x.length === 2), '24. "Abs.", "z. B.", "Hrn.", "e.g.", "U.S.", "v." end no sentence', abbr24);
  // a day, an ordinal, a court's or a century's abbreviation: no sentence's end (architecture, 2026-11-26)
  const days24 = await page.evaluate(() => [
    louiseVoice.sentences('Das Gesetz tritt am 1. Januar 2025 in Kraft und gilt für alle. Das ist eine neue Regel für alle Bürger.'),
    louiseVoice.sentences('Das BGB wurde am 18. August 1896 verkündet und gilt seitdem. Das ist ein altes Gesetz des Reiches.'),
    louiseVoice.sentences('Secondo Cass. civ., sez. III, n. 1234 la regola vale per tutti. Così ha deciso la corte suprema.'),
    louiseVoice.sentences('Il romanzo nel sec. XIX in Inghilterra fu il genere maggiore. Così fu per molti decenni ancora.'),
    // "no" is a word: its stop ends a sentence
    louiseVoice.sentences('Is it legal under the statute? No. The statute forbids it for everyone.')]);
  check(days24.slice(0, 4).every(x => x.length === 2) && days24[4].length >= 2,
        '24. "am 1." "18." "Cass. civ., sez." "sec." end no sentence; "No." does', days24);
  // PINNED THROUGH split() (architecture, 2026-11-26: sentences under
  // MIN_SENTENCE were joined by length anyway): a day or an ordinal's stop is
  // never a piece's end; "no." ends a sentence
  const pin24 = await page.evaluate(() => [
    louiseVoice.split('Das Gesetz tritt am 1. Januar 2025 in Kraft und gilt', 22),
    louiseVoice.split('Das BGB wurde am 18. August 1896 verkündet und gilt seitdem', 20),
    louiseVoice.sentences("The court's answer to the question was a clear no. The statute forbids it for everyone.").length]);
  check(pin24[0] && pin24[1] && !/\d\.$/.test(pin24[0][0]) && !/\d\.$/.test(pin24[1][0]) && pin24[2] === 2,
        '24. no piece ends at "am 1." or "am 18."; "a clear no." ends a sentence', pin24);
  // a slow clip of the last answer says nothing of the next one's
  const out24 = await page.evaluate(() => {
    const v = louiseVoice; v.setRates({ per_step_char: 1.5, overhead: 150, audio_char: 71, full: 32 });
    v.learn({ chars: 30, steps: 16, synth: 14000, audio: 2000, n: 0 });
    v.asking();
    v.learn({ chars: 30, steps: 16, synth: 14000, audio: 2000, n: 0 });
    return v.rates().per_step_char;
  });
  check(out24 === 1.5, '24. a new answer\'s first slow clip is an outlier, whatever the last answer\'s was', out24);
  // a stop the segmenter starts no sentence after is never a cut
  const lower24 = await page.evaluate(() => louiseVoice.split('Era la fine del 1914. e la guerra continuava ancora a lungo', 24, true));
  check(!lower24 || !/1914\.$/.test(lower24[0]), '24. a stop with no sentence after it is never a cut', lower24);
  const none24 = await page.evaluate(() => louiseVoice.split('Abcdefghijklmnopqrstuvwxyz abcdefghij klmno pqrst', 18));
  check(none24 && none24[0] === 'Abcdefghijklmnopqrstuvwxyz', '24. no gap within the budget: the first one past it', none24);
  // the lead: once a long piece is playing, the next sentence is not cut to
  // the floor (architecture's case: pieces of 24, 51, 89 and 19, then a
  // sentence of 175 that went in 9). At 32 steps a character is made in
  // ~48 ms and plays ~71 ms, so the lead grows: the 175 go in two at most
  const lead = await page.evaluate(() => {
    const v = louiseVoice; let p = { made: 0, free: 0 };
    p = v.planned(p, 0, 24, 'word'); p = v.planned(p, 1, 51, 'word'); p = v.planned(p, 2, 89, 'comma'); p = v.planned(p, 3, 19, 'sentence');
    const b4 = v.budget(4, p), p5 = v.planned(p, 4, b4, 'comma');
    return [b4, v.budget(5, p5)];
  });
  check(lead[0] >= 120 && lead[0] + lead[1] >= 175,
        '24. the lead of the pieces queued sizes the next: a 175-character sentence after them goes in two at most', lead);
  // what is learned: a clip far slower than predicted (a cold load) is not speed
  const learned = await page.evaluate(() => {
    const v = louiseVoice; v.setRates({ per_step_char: 1.5, overhead: 150, audio_char: 71, full: 32 });
    v.learn({ chars: 30, steps: 16, synth: 14000, audio: 2000, n: 0 });
    const afterLoad = v.rates().per_step_char;
    v.learn({ chars: 30, steps: 16, synth: 1110, audio: 2100, n: 0 });
    const ordinary = v.rates().per_step_char;
    // a node now steadily slower: the second slow clip in a row is its speed
    v.learn({ chars: 30, steps: 16, synth: 14000, audio: 2100, n: 0 });
    const once = v.rates().per_step_char;
    v.learn({ chars: 30, steps: 16, synth: 14000, audio: 2100, n: 0 });
    return [afterLoad, ordinary, once, v.rates().per_step_char, v.rates().audio_char];
  });
  check(learned[0] === 1.5 && learned[1] > 1.5 && learned[1] < 1.7,
        '24. a cold load is not learned as speed, an ordinary clip is', learned);
  check(learned[2] === learned[1] && learned[3] > 3 * learned[1],
        '24. one slow clip is an outlier; a second in a row is the node\'s speed now', learned);
  check(learned[4] !== 71, '24. the sound\'s rate is learned from every clip, an outlier\'s too', learned);
  await page.evaluate(k => louiseVoice.setRates(JSON.parse(k)), FAST);
  answerJob = 'a1';

  // 25. THE PHRASES THAT COVER THE WAIT (operator, 2026-11-26/27; hands-free-voice.md §7):
  //     the short one when the question is taken, the long one past the delay
  //     with no sentence ready, never two of a kind; the first sentence after
  //     the phrase; `used` once per phrase played; the tone where a kind is
  //     missing or the reader turned them off
  const question25 = async (longMs, firstDeltaAfter) => {
    await reset(); answerJob = 'live';
    await page.evaluate(ms => louiseVoice.setLongCue(ms), longMs);
    await asked(() => page.evaluate(() => { document.getElementById('q').value = 'Who wrote it?'; ask(); }));
    await page.evaluate(() => louiseVoice.cueQuestion());       // as a spoken question is taken
    await sleep(firstDeltaAfter);
    await emit('delta', { text: SENTENCES.join(' ') });
    await page.click('#speak');
    await emit('end', { state: 'done', reason: '' });
    await until(() => !document.getElementById('speak').classList.contains('on'), 15000);
    return page.evaluate(() => louiseVoice.cues());
  };
  fillersReady = [{ id: 's1', kind: 'short', url: '/fill/s1.wav' }, { id: 'l1', kind: 'long', url: '/fill/l1.wav' },
                  { id: 's2', kind: 'short', url: '/fill/s2.wav' }];
  posted.used = [];
  const c25a = await question25(600, 1500);
  check(JSON.stringify(c25a) === JSON.stringify(['short', 'long']),
        '25. the short phrase at once, the long one past its delay with no sentence ready, never two of a kind', c25a);
  check(JSON.stringify(posted.used) === JSON.stringify([['s1', 'l1']]), '25. the phrases played reported used, once', posted.used);
  check((await played()).length === SENTENCES.length, '25. and every sentence is read after them', await played());
  posted.used = [];
  const c25b = await question25(5000, 300);
  check(JSON.stringify(c25b) === JSON.stringify(['short']), '25. a sentence ready before the delay: no long phrase', c25b);
  fillersReady = [];
  const c25c = await question25(600, 1500);
  check(JSON.stringify(c25c) === JSON.stringify(['tone', 'tone']), '25. no phrase ready: the tone instead', c25c);
  fillersReady = [{ id: 's9', kind: 'short', url: '/fill/s9.wav' }, { id: 'l9', kind: 'long', url: '/fill/l9.wav' }];
  posted.used = [];
  await page.evaluate(() => { const b = document.getElementById('voice-phrases'); b.checked = false; b.dispatchEvent(new Event('change')); });
  check(await page.evaluate(() => { try { return localStorage.getItem('louise-phrases'); } catch (e) { return null; } }) === 'off',
        '25. turned off, kept in this browser (no account)');
  const c25d = await question25(600, 1500);
  check(JSON.stringify(c25d) === JSON.stringify(['tone', 'tone']) && !posted.used.length,
        '25. off: the tone, and no phrase used', { c25d, used: posted.used });
  await page.evaluate(() => { const b = document.getElementById('voice-phrases'); b.checked = true; b.dispatchEvent(new Event('change')); });
  answerJob = 'a1';


  // 14. a node that offers no voice: no button, no script
  const scripts = [];
  page.on('request', r => { if (/voice\.js/.test(r.url())) scripts.push(r.url()); });
  await page.goto('http://localhost/ask?voice=off');
  check(await page.evaluate(() => !document.getElementById('mic') && !document.getElementById('speak') && !window.louiseVoice),
        '14. no voice set: no microphone, no speaker');
  check(scripts.length === 0, '14. and its script is not loaded', scripts);

  // 15. a page the browser would not open a microphone for (plain http, not localhost): no microphone
  await page.goto('http://louise.test/ask');
  check(await page.evaluate(() => !document.getElementById('mic') && !!document.getElementById('speak')),
        '15. not a secure context: the microphone is not shown, the speaker is');

  // 16. an initial or a title before a name ends no sentence (operator,
  //     2026-11-08: "G. Cesare" read with a long pause after "G.")
  const named = await page.evaluate(() => [
    louiseVoice.sentences('La Gallia fu conquistata da G. Cesare nel 58 a.C. Poi tornò a Roma da vincitore.', 'it'),
    louiseVoice.sentences('The Lord of the Rings was written by J. R. R. Tolkien in England. It was published much later, in three volumes.', 'en'),
    louiseVoice.sentences('Ne parla il Prof. Rossi nel suo libro sulla storia romana. Lo conferma anche il Dott. Bianchi, a lungo.', 'it')]);
  check(named[0][0].includes('G. Cesare'), '16. "G. Cesare" stays in one sentence', named[0]);
  check(named[1][0].includes('J. R. R. Tolkien') && named[1].length === 2, '16. "J. R. R. Tolkien" too', named[1]);
  check(named[2].length === 2 && named[2][0].includes('Prof. Rossi') && named[2][1].includes('Dott. Bianchi'),
        '16. a title before a name too', named[2]);
  // 17. the reading's times are kept, to measure its start and its pauses
  const tl = await page.evaluate(() => louiseVoice.timeline());
  check(tl && Array.isArray(tl.sentences) && 'first_word' in tl, '17. the reading\'s times are kept', tl);

  // 19. the reader chooses the voice (operator, 2026-11-11: a configuration tab to
  //     choose the voice): the node's voices by name, the choice sent and kept
  offerVoices = true;
  const sent = async n => { const t0 = Date.now(); while (posted.speech.length < n && Date.now() - t0 < 8000) await sleep(40); };
  await page.goto('http://localhost/ask');
  check(await until(() => !document.getElementById('voice-choice').hidden, 4000), '19. two voices: the choice is shown');
  check(JSON.stringify(await page.evaluate(() => [...document.querySelectorAll('#voice-pick option')].map(o => [o.textContent, o.value])))
        === JSON.stringify(VOICES.voices.map(v => [v.name, v.voice])), '19. by name, in the node\'s order');
  check(await page.evaluate(() => document.getElementById('voice-pick').value) === VOICES.default, '19. none chosen: the node\'s own');
  await page.evaluate(() => { document.querySelector('details.settings').open = true; });
  posted.speech.length = 0;
  await page.evaluate(async () => { document.getElementById('q').value = 'Who wrote the Divine Comedy?'; await ask(); });
  await until(() => !document.getElementById('speak').hidden, 4000);
  await sent(3);                          // made ahead of a tap (prefetch), the whole answer
  check(posted.speech.length === 3 && posted.speech.every(b => !('voice' in b)),
        '19. not chosen: the page names no voice, the node speaks its own', posted.speech);
  posted.speech.length = 0;
  await h.select('#voice-pick', VOICES.voices[1].voice);
  await sent(3);
  check(posted.speech.length === 3 && posted.speech.every(b => b.voice === VOICES.voices[1].voice),
        '19. chosen after the answer: what was made ahead is made again in that voice', posted.speech);
  await page.click('#speak');
  await until(() => document.getElementById('speak').classList.contains('on'), 2000);
  await until(() => !document.getElementById('speak').classList.contains('on'), 15000);
  check(JSON.stringify(posted.speech.map(b => b.input)) === JSON.stringify(SENTENCES)
        && posted.speech.every(b => b.voice === VOICES.voices[1].voice),
        '19. read: every sentence in that voice, once (what was made ahead is played)', posted.speech);
  await page.goto('http://localhost/ask');
  check(await until(v => document.getElementById('voice-pick').value === v, 4000, VOICES.voices[1].voice), '19. kept in this browser');
  check(!posted.kept, '19. no account: nothing sent to the node', posted.kept);

  // 20. a reader with an account (operator, 2026-11-11: "Shall a user account
  //     can choose it?"): the account's voice, not this browser's, and a change kept with it
  account = { name: 'ada', voice: null };
  await page.goto('http://localhost/ask');
  check(await until(v => document.getElementById('voice-pick').value === v, 4000, VOICES.default),
        '20. the account chose none: the node\'s, whatever this browser kept');
  await page.evaluate(() => { document.querySelector('details.settings').open = true; });
  await h.select('#voice-pick', VOICES.voices[1].voice);
  const t20 = Date.now(); while (!posted.kept && Date.now() - t20 < 4000) await sleep(40);
  check(JSON.stringify(posted.kept) === JSON.stringify([{ voice: VOICES.voices[1].voice }]), '20. kept with the account', posted.kept);
  await page.goto('http://localhost/ask');
  check(await until(v => document.getElementById('voice-pick').value === v, 4000, VOICES.voices[1].voice),
        '20. and the account\'s on the next visit');
  // the phrases that cover the wait: kept with the account too, for every reader with one
  await page.evaluate(() => { document.querySelector('details.settings').open = true;
    const b = document.getElementById('voice-phrases'); b.checked = false; b.dispatchEvent(new Event('change')); });
  const t20p = Date.now(); while (!posted.phrases && Date.now() - t20p < 4000) await sleep(40);
  check(JSON.stringify(posted.phrases) === JSON.stringify([{ on: false }]), '20. the phrases turned off, kept with the account',
        posted.phrases);
  await page.goto('http://localhost/ask');
  check(await until(() => document.getElementById('voice-phrases').checked === false, 4000),
        '20. and off on the next visit, whatever this browser kept');

  // 21. a microphone that sends only silence (operator, 2026-11-11: "when the
  //     phone is connected to the car the mic of louise does not work"): the
  //     recording ends by itself, the reader is told in plain words, the node is sent what came
  const heardBefore = (posted.reports || []).filter(x => x.outcome === 'heard');
  check(heardBefore.length >= 3 && heardBefore.every(x => x.frames > 0 && x.ctx_rate && x.rate !== undefined && x.stop),
        '21. every recording heard is reported: what the browser opened and how it ended', heardBefore.slice(0, 1));
  posted.reports = [];
  await page.goto('http://localhost/ask');
  await page.evaluate(() => {
    window.__toasts = []; const ts = toast; toast = function (m) { __toasts.push(m); return ts(m); };
    const c = new AudioContext();
    // nothing but zeros, on the CAR's route: a Bluetooth input waits for its
    // first sound (the phone's own microphone does not: case 21b)
    navigator.mediaDevices.getUserMedia = async () => {
      const st = c.createMediaStreamDestination().stream;
      Object.defineProperty(st.getAudioTracks()[0], 'label', { value: 'Car hands-free' });
      return st;
    };
  });
  const stt21 = posted.stt;
  await page.click('#mic');
  check(await until(() => __toasts.some(t => /sends only silence/.test(t)), 14000), '21. silence: it is said',
        await page.evaluate(() => __toasts));
  check(await page.evaluate(() => !document.getElementById('mic').classList.contains('rec')), '21. and the recording ended');
  check(await page.evaluate(() => louiseVoice.tones()) === 0, '21. no ready tone for a microphone that gave only silence');
  const t21 = Date.now(); while (!(posted.reports || []).length && Date.now() - t21 < 4000) await sleep(40);
  const r21 = (posted.reports || [])[0] || {};
  check(r21.tone === null, '21. and the report says no tone of its own (not the last recording\'s)', r21.tone);
  check(r21.outcome === 'silent' && r21.frames > 0 && r21.peak === 0 && r21.heard === false && r21.ms >= 8000,
        '21. reported: silent, with what came', r21);
  check(posted.stt === stt21, '21. silence is not sent to be written down', posted.stt - stt21);

  // 21b. THE PHONE'S OWN MICROPHONE gives zeros until speech (its noise
  //     suppression; operator, 2026-11-28: "it doesn't turn red and it doesn't
  //     beep until the first sound is heard"): ready and the tone at once
  posted.reports = [];
  await page.evaluate(() => {
    const c = new AudioContext();
    navigator.mediaDevices.getUserMedia = async () => {
      const st = c.createMediaStreamDestination().stream;
      Object.defineProperty(st.getAudioTracks()[0], 'label', { value: 'Default' });
      return st;
    };
  });
  const tones21b = await page.evaluate(() => louiseVoice.tones());
  const t21b = Date.now();
  await page.click('#mic');
  check(await until(() => document.getElementById('mic').classList.contains('rec'), 2000),
        "21b. the phone's microphone: shown recording before any sound", Date.now() - t21b);
  check(await until(t => louiseVoice.tones() > t, 2000, tones21b), '21b. and the ready tone sounds, before any sound');
  await until(() => !document.getElementById('mic').classList.contains('rec'), 14000);

  // 22. the audio graph runs no callback (the car takes the output, the
  //     context's clock stalls: "Mic: no sound at all"): recorded the second
  //     way, the end of speech found, the same WAV posted, the question asked
  posted.reports = [];
  await page.goto('http://localhost/ask');
  await spy();
  await page.evaluate(() => {
    window.__toasts = []; const ts = toast; toast = function (m) { __toasts.push(m); return ts(m); };
    // a capture node that never hears a sample: an AudioNode with a port nobody writes to
    window.AudioWorkletNode = function (ctx) { const g = ctx.createGain(); g.port = { onmessage: null }; return g; };
    document.getElementById('q').value = '';
  });
  const stt22 = posted.stt, relay22 = posted.relay.length;
  await page.click('#mic');
  check(await until(() => __posts.length === 1, 25000), '22. no sample from the graph: recorded the second way, and posted',
        { toasts: await page.evaluate(() => __toasts), reports: posted.reports });
  const p22 = (await page.evaluate(() => __posts))[0], w22 = p22 ? wav(p22.bytes) : {};
  check(w22.riff === 'RIFF' && w22.pcm === 1 && w22.channels === 1 && w22.rate === 16000 && w22.bits === 16,
        '22. the same WAV: 16-bit PCM, 16 kHz, mono', w22);
  check(w22.samples > 16000 * 1.0 && w22.samples < 16000 * 20 && w22.peak > 3000,
        '22. the speech in it, ended by itself after the speech', { samples: w22.samples, peak: w22.peak });
  check(posted.stt === stt22 + 1, '22. sent once to be written down');
  await relayed(relay22 + 2);
  check(posted.relay.length === relay22 + 2, '22. and asked', posted.relay.length - relay22);
  const t22 = Date.now(); while (!(posted.reports || []).some(x => x.outcome === 'heard') && Date.now() - t22 < 4000) await sleep(40);
  const r22 = (posted.reports || []).find(x => x.outcome === 'heard') || {};
  check(r22.mode === 'recorder' && r22.parts > 0 && /webm|ogg|mp4/.test(r22.mime || '') && r22.stop === 'speech',
        '22. reported: the second way, what it recorded, how it ended', r22);
  await until(() => !document.getElementById('speak').classList.contains('on'), 15000);

  // 23. THE READY TONE HEARD BY THE MICROPHONE (architecture's read, 2026-11-26:
  //     a loopback at coupling 0.5 stopped the recording as "speech" at 2.2 s).
  //     A microphone that hears only a faint hum and, after `delay`, the tone
  //     itself: not speech — the recording runs until its quiet bound. Both
  //     ways of recording: the worklet's windows, and the recorder's
  //     Then SPEECH right after the tone: its end is still found (the floor
  //     follows its minimum inside the window), and the tone is not
  //     "speech" either. And a tone context that is not running plays nothing.
  const case23 = async (mode, delay, speechAfter, suspended) => {
    posted.reports = [];
    await page.goto('http://localhost/ask');
    await page.evaluate(([mode, delay, speechAfter, suspended]) => {
      const c = new AudioContext(), d = c.createMediaStreamDestination();
      const hum = c.createConstantSource(); hum.offset.value = 0.002; hum.connect(d); hum.start();
      const tone = () => {
        const o = c.createOscillator(), g = c.createGain();
        o.frequency.value = 880; g.gain.value = 0.06;                 // the tone's 0.12 at coupling 0.5
        o.connect(g); g.connect(d); o.start(); o.stop(c.currentTime + 0.16);
        if (speechAfter) {                                             // 3 s of "speech" 250 ms after the tone
          const v = c.createOscillator(), vg = c.createGain();
          v.frequency.value = 220; vg.gain.value = 0.25;
          v.connect(vg); vg.connect(d); v.start(c.currentTime + 0.41); v.stop(c.currentTime + 3.41);
        }
      };
      addEventListener('louise-ready-tone', () => setTimeout(tone, delay));
      navigator.mediaDevices.getUserMedia = async () => {
        if (suspended) {                                               // the tone's context taken away
          const t = louiseVoice.toneContext(); await t.suspend(); t.resume = () => Promise.resolve();
        }
        return d.stream;
      };
      if (mode === 'recorder')
        window.AudioWorkletNode = function (ctx) { const g = ctx.createGain(); g.port = { onmessage: null }; return g; };
      document.getElementById('q').value = '';
    }, [mode, delay, speechAfter, suspended]);
    await page.click('#mic');
    const t23 = Date.now();
    while (!(posted.reports || []).length && Date.now() - t23 < 20000) await sleep(50);
    const r = (posted.reports || [])[0] || {};
    await until(() => !document.getElementById('speak').classList.contains('on'), 15000);
    return r;
  };
  for (const [mode, delay] of [['webaudio', 300], ['recorder', 0], ['recorder', 300]]) {
    const r23 = await case23(mode, delay, false, false);
    check(r23.tone && r23.tone.played === true && r23.deaf_end_ms > 0 && r23.heard === false && r23.stop === 'quiet'
          && r23.ms >= 7500 && r23.mode === mode,
          `23. ${mode}: the tone the microphone heard ${delay} ms later is not taken for speech`, r23);
  }
  for (const mode of ['webaudio', 'recorder']) {
    const r = await case23(mode, 0, true, false);
    check(r.heard === true && r.stop === 'speech' && r.ms >= 4300,
          `23. ${mode}: speech right after the tone is heard to its end, not cut`, r);
  }
  const rs = await case23('webaudio', 0, false, true);
  check(rs.tone && rs.tone.played === false && rs.tone.state === 'suspended' && rs.deaf_end_ms == null,
        '23. a tone context that is not running: no tone, and nothing ignored', rs);

  check(errors.length === 0, 'no page errors', errors);
  console.log(failures ? `${failures} FAILED` : 'ALL PASSED');
  await h.close();
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
