// THE VOICEPRINT'S GUIDED FLOW, in a browser (docs/notes/speechbrain-stt-and-
// speaker-id.md §3.3 item 3; operator, 2026-12-10): one entry; the consent in
// the page's language, one button that agrees and starts; five recording
// screens, each with its sentence; nothing records before "Record"; a
// 3-2-1, then the beep, and capture only once the beep has ended; a short
// clip said on its own screen; auto-stop on silence; redo of one clip; a
// clip the node refuses comes back on its own screen, the others kept and
// sent again; done says where to delete it.
//
//   node ask_voiceprint_flow.js DIR   — run by tests/test_speaker_flow.py
//
// DIR holds ask.html (rendered by the app with the entry offered) and
// voiceprint.js. The microphone is faked (window.__vpRecorder): its log says
// when it opened, beeped and captured.
const fs = require('fs');
const { launch } = require('./harness');
const DIR = process.argv[2];
const file = f => fs.readFileSync(DIR + '/' + f, 'utf8');
const sleep = ms => new Promise(r => setTimeout(r, ms));
let failures = 0;
function check(ok, what, detail) {
  console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail).slice(0, 600) : ''));
  if (!ok) failures++;
}
const IT = ['frase uno', 'frase due', 'frase tre', 'frase quattro', 'frase cinque'];
const INFO = { available: true, account: true, enrolled: false, clips: [3, 5], clip_seconds: [4, 15], speech_seconds: 20,
               consent: 'EN consent', consent_sha256: 'shaen',
               consents: { en: { text: 'EN consent', sha256: 'shaen' }, it: { text: 'Consenso in italiano.', sha256: 'shait' } },
               sentences: { en: ['s1', 's2', 's3', 's4', 's5'], it: IT } };
const posts = [];
let answers = [];

(async () => {
  const h = await launch({ width: 1200, height: 900 });
  const page = h.page;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    window.__vpLog = []; window.__vpT = 0; window.__vpClipS = 8;
    window.__vpRecorder = {
      countdownMs: 20,
      async open() {
        __vpLog.push('open');
        return {
          start(cb) { __vpLog.push('capture'); window.__vpLevel = cb; },
          seconds: () => window.__vpT,
          finish() { __vpLog.push('finish'); return { wav: new Uint8Array(44), seconds: window.__vpClipS }; },
          cancel() { __vpLog.push('cancel'); },
        };
      },
      beep() { __vpLog.push('beep'); return new Promise(r => setTimeout(() => { __vpLog.push('beep-end'); r(); }, 30)); },
    };
  });
  h.route(req => {
    const u = new URL(req.url);
    const json = (body, status = 200) => req.respond({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (u.pathname === '/ask') return req.respond({ status: 200, contentType: 'text/html', body: file('ask.html') });
    if (u.pathname === '/static/admin.css') return req.respond({ status: 200, contentType: 'text/css', body: file('admin.css') });
    if (u.pathname === '/static/voiceprint.js') return req.respond({ status: 200, contentType: 'text/javascript', body: file('voiceprint.js') });
    if (u.pathname === '/api/ask/voiceprint' && req.method === 'GET') return json(INFO);
    if (u.pathname === '/api/ask/voiceprint' && req.method === 'POST') {
      const raw = req.raw && req.raw.postDataBuffer ? req.raw.postDataBuffer() : null;
      posts.push(raw ? raw.toString('latin1') : String(req.postData || ''));
      const [status, body] = answers.shift();
      return json(body, status);
    }
    return req.respond({ status: 200, contentType: 'text/plain', body: '' });
  });
  const until = async (fn, arg, ms = 5000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await page.evaluate(fn, arg)) return true; await sleep(20); }
    return false;
  };
  const stepIs = s => until(s => document.getElementById('voiceprint-choice').dataset.step === s, s);
  // SHOWN as drawn, not only not [hidden]: a stylesheet's display beat the attribute once
const vis = id => page.evaluate(id => { const e = document.getElementById(id); return !!e && e.offsetParent !== null; }, id);
  const text = id => page.evaluate(id => document.getElementById(id).textContent, id);
  const log = () => page.evaluate(() => window.__vpLog.slice());
  const clipsIn = body => (body.match(/filename="clip\d\.wav"/g) || []).length;
  // one clip recorded with Stop: Record, the countdown and the beep, then Stop
  const recordOne = async (seconds = 8) => {
    await page.evaluate(s => { window.__vpT = 0; window.__vpClipS = s; }, seconds);
    const n = (await log()).filter(x => x === 'capture').length;
    await page.click('#vp-record');
    await until(n => window.__vpLog.filter(x => x === 'capture').length > n, n);
    await page.evaluate(() => { window.__vpLevel(0.2); window.__vpT = 1; });
    await page.click('#vp-stop');
    await until(() => !document.getElementById('vp-stop').closest('[hidden]') === false || document.getElementById('vp-stop').hidden);
  };

  await page.goto('http://harness/ask');
  await page.evaluate(() => { document.getElementById('lang').value = 'it'; document.querySelector('details.settings').open = true; });

  // 1. ONE entry, nothing else to press
  check(await until(() => !document.getElementById('voiceprint-choice').hidden), '1. the entry shows');
  check(await vis('voiceprint-setup') && /Set up voice recognition/.test(await text('voiceprint-setup')), '1. "Set up voice recognition"');
  check(await vis('vp-what'), '1. with what it is');
  check(!(await vis('vp-agree')) && !(await vis('vp-record')), '1. no agree, no record beside it');

  // 2. the consent, in the page's language, one button
  await page.click('#voiceprint-setup');
  check(await stepIs('consent'), '2. the consent screen');
  check((await text('voiceprint-consent')) === 'Consenso in italiano.', '2. in the page\'s language', await text('voiceprint-consent'));
  check(!(await vis('voiceprint-setup')) && (await log()).length === 0, '2. nothing else, nothing opened');

  // 3. agreeing starts: recording 1 of 5, its sentence, nothing recording yet
  await page.click('#vp-agree');
  check(await stepIs('record'), '3. agreeing is starting');
  check((await text('vp-count')) === 'Recording 1 of 5' && (await text('vp-sentence')) === IT[0], '3. one of five, its sentence',
        [await text('vp-count'), await text('vp-sentence')]);
  await sleep(150);
  check((await log()).length === 0 && await vis('vp-record') && !(await vis('vp-stop')), '3. no recording before Record', await log());

  // 4. Record: the microphone, 3-2-1, the beep, and capture once it has ENDED
  await page.evaluate(() => { window.__vpT = 0; window.__vpClipS = 2; });
  await page.click('#vp-record');
  check(await until(() => window.__vpLog.includes('capture')), '4. capture begins');
  const order = await log();
  check(order.join() === 'open,beep,beep-end,capture', '4. the beep plays and ends before capture', order);
  check(await vis('vp-stop') && await vis('vp-live'), '4. Stop and the level are shown');
  await page.evaluate(() => { window.__vpLevel(0.2); window.__vpT = 1; });
  await page.click('#vp-stop');
  check(await until(() => /too short/.test(document.getElementById('vp-msg').textContent)), '4. a short clip is said on its screen');
  check(/Record again/.test(await text('vp-record')) && !(await vis('vp-next')) && (await text('vp-count')) === 'Recording 1 of 5',
        '4. "Record again", on the same screen, no Next');

  // 5. auto-stop: 1.5 s of silence once 4 s have passed
  await page.evaluate(() => { window.__vpT = 0; window.__vpClipS = 8; });
  const caps = (await log()).filter(x => x === 'capture').length;
  await page.click('#vp-record');
  await until(n => window.__vpLog.filter(x => x === 'capture').length > n, caps);
  await page.evaluate(() => { window.__vpT = 2; window.__vpLevel(0.2); window.__vpT = 3; });
  await sleep(250);
  check(await vis('vp-stop'), '5. not stopped before 4 s');
  await page.evaluate(() => { window.__vpT = 4; });
  check(await until(() => !document.getElementById('vp-next').hidden), '5. stopped by itself after the silence');
  check(await vis('vp-redo') && /Recorded/.test(await text('vp-msg')), '5. then Redo or Next');

  // 6. redo of a single clip
  await page.click('#vp-redo');
  check(await vis('vp-record') && !(await vis('vp-next')) && (await text('vp-count')) === 'Recording 1 of 5', '6. redo: the same screen, to record');
  await recordOne();
  check(await until(() => !document.getElementById('vp-next').hidden), '6. recorded again');

  // 7. the other four, each with its sentence
  for (let i = 1; i < 5; i++) {
    await page.click('#vp-next');
    check(await until(i => document.getElementById('vp-count').textContent === 'Recording ' + (i + 1) + ' of 5', i)
          && (await text('vp-sentence')) === IT[i], '7. screen ' + (i + 1) + ' with its sentence', await text('vp-sentence'));
    await recordOne();
    await until(() => !document.getElementById('vp-next').hidden);
  }
  check((await text('vp-next')) === 'Finish', '7. the last says Finish');

  // 8. the node refuses clip 3: its own screen; the others kept and sent again
  answers = [[422, { detail: 'recording 3 does not sound like the others (another voice, or noise): record it again', clip: 3, more: false }],
             [200, { enrolled: true, enrolled_at: '2026-12-10T10:00:00Z' }]];
  await page.click('#vp-next');
  check(await until(() => document.getElementById('vp-count').textContent === 'Recording 3 of 5'), '8. back on recording 3');
  check((await text('vp-sentence')) === IT[2] && /does not sound like the others/.test(await text('vp-msg'))
        && /Record again/.test(await text('vp-record')), '8. its sentence, the reason, Record again');
  check(posts.length === 1 && clipsIn(posts[0]) === 5 && posts[0].includes('shait'), '8. five clips sent with the Italian consent\'s sha256',
        [posts.length, posts[0] && clipsIn(posts[0])]);
  await recordOne();
  await until(() => !document.getElementById('vp-next').hidden);
  check((await text('vp-next')) === 'Finish', '8. the others kept: straight to Finish');

  // 9. done, and where to delete it
  await page.click('#vp-next');
  check(await stepIs('done'), '9. done');
  check(posts.length === 2 && clipsIn(posts[1]) === 5, '9. all five sent again', posts.length);
  check(/Louise will now recognise your voice/.test(await page.evaluate(() => document.getElementById('vp-flow').textContent))
        && /delete my voiceprint/.test(await page.evaluate(() => document.getElementById('vp-flow').textContent)), '9. what now, and where to delete it');

  check(errors.length === 0, 'no page errors', errors);
  await h.close();
  console.log(failures ? `${failures} FAILED` : 'ALL PASSED');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
