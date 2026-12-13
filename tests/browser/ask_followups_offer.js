// Suggested follow-up questions (docs/notes/hands-free-voice.md §10.2,
// Decision 6; operator, 2026-12-09: "A", Q1 A, Q2 A), in a browser: off by
// default; on, an answer's end asks for them, they show under it marked as the
// model's, each is searched ahead as the question before it was; a tap asks
// one with `reuse`, standing alone; a new question (Ask) drops them.
//
//   node ask_followups_offer.js DIR   — run by tests/test_ask_followup_browser.py
//
// DIR holds ask.html and results.html, rendered by the app itself. The node
// is faked: each job's events are scripted. One PASS/FAIL line per check.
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
const ev = (id, kind, data) => (id ? `id: ${id}\n` : '') + `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n`;
const FOUND = () => ev(1, 'result', { html: file('results.html'), search_id: 'sid' }) + ev(2, 'end', { state: 'done', reason: '' });
const said = text => ev(1, 'delta', { text }) + ev(2, 'end', { state: 'done', reason: '' });
const OFFER = { suggestions: ['Dove nacque Garibaldi?', 'Chi era Anita Garibaldi?'], by: 'the chat model', ms: 900,
                lang: 'it', spoken: 'Vuoi sapere anche: uno, Dove nacque Garibaldi; due, Chi era Anita Garibaldi?' };

let offer = OFFER;
const jobs = {};
const started = [];          // POST /ask/relay bodies
const deleted = [];          // DELETE /ask/relay/<id>
const suggested = [];        // POST /ask/suggest bodies
let nextIds = [];
function script(id, bodies) { jobs[id] = { bodies, served: 0 }; }

(async () => {
  const h = await launch({ width: 1200, height: 900 });
  const page = h.page;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  h.route(req => {
    const u = new URL(req.url);
    const json = (body, status = 200) => req.respond({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (u.pathname === '/ask') return req.respond({ status: 200, contentType: 'text/html', body: file('ask.html') });
    if (u.pathname === '/ask/followups' && req.method === 'GET') return json({ on: null, account: null, picked: 3, made: 9 });
    if (u.pathname === '/ask/suggest') { suggested.push(JSON.parse(req.postData)); return json(offer); }
    if (u.pathname === '/ask/relay' && req.method === 'POST') {
      started.push(JSON.parse(req.postData));
      return json({ id: nextIds.shift() });
    }
    let m = u.pathname.match(/^\/ask\/relay\/([^/]+)\/events$/);
    if (m) {
      const job = jobs[m[1]];
      if (!job) return json({ detail: 'gone' }, 404);
      const body = job.bodies[Math.min(job.served++, job.bodies.length - 1)];
      return req.respond({ status: 200, contentType: 'text/event-stream', body: 'retry: 50\n\n' + body });
    }
    m = u.pathname.match(/^\/ask\/relay\/([^/]+)$/);
    if (m) { if (req.method === 'DELETE') deleted.push(m[1]); return json({ cancelled: true }); }
    return req.respond({ status: 200, contentType: 'text/plain', body: '' });
  });
  const until = async (fn, arg, ms = 5000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await page.evaluate(fn, arg)) return true; await sleep(30); }
    return false;
  };
  const idle = () => until(() => document.getElementById('ask-btn').textContent === 'Ask');
  const shown = () => page.evaluate(() => {
    const box = document.getElementById('followups');
    return box.hidden ? [] : [...box.querySelectorAll('.followup')].map(b => b.textContent);
  });
  const of = kind => started.filter(b => b.kind === kind);
  const ask = async (q, id, answer, more = []) => {
    await page.evaluate(q => { document.getElementById('q').value = q; }, q);
    nextIds = ['s' + id, 'a' + id, ...more];
    script('s' + id, [FOUND()]); script('a' + id, answer);
    await page.click('#ask-btn');
  };

  await page.goto('http://harness/ask');
  await page.evaluate(() => { document.querySelector('input[name="how"][value="summary"]').checked = true; });

  // 0. off by default: an answer asks for nothing
  check(!(await page.evaluate(() => document.getElementById('followups-on').checked)), '0. off by default');
  await ask('Chi era Mazzini?', 0, [said('Un patriota.')]);
  check(await idle(), '0. answered');
  await sleep(200);
  check(suggested.length === 0 && (await shown()).length === 0, '0. none asked, none shown', suggested);

  // 1. on (this browser keeps it, no account); the node's week is said
  await page.evaluate(() => { document.querySelector('details.settings').open = true; });
  await page.click('#followups-on');
  check(await page.evaluate(() => localStorage.getItem('louise-followups') === 'on'), '1. kept in this browser');
  check(/picked 3 of 9 this week/.test(await page.evaluate(() => document.getElementById('followups-week').textContent)),
        '1. the week is said beside it');

  // 2. an answer's end asks for them, and they show under it, marked as the model's
  await ask('Chi era Garibaldi?', 1, [said('Garibaldi fu un generale.')], ['h1', 'h2']);
  check(await idle(), '2. answered');
  check(await until(() => !document.getElementById('followups').hidden), '2. the suggestions show');
  check(JSON.stringify(await shown()) === JSON.stringify(OFFER.suggestions), '2. as the node gave them', await shown());
  check(suggested[0] && suggested[0].question === 'Chi era Garibaldi?' && suggested[0].answer === 'Garibaldi fu un generale.',
        '2. asked with the question and the answer as written', suggested[0]);
  check(/suggested by the model/.test(await page.evaluate(() => document.getElementById('followups').textContent)),
        '2. marked as the model\'s');
  check(await page.evaluate(() => window.followupChoices() === 2 && window.followupText(2) === 'Chi era Anita Garibaldi?'),
        '2. hands-free knows how many show');

  // 3. each is searched ahead, as the question before it was, standing alone
  check(await until(() => true) && of('ahead').length === 2, '3. two searches ahead', of('ahead'));
  const asked = of('search')[of('search').length - 1].search;
  const ahead = of('ahead').map(b => b.search);
  check(ahead.map(s => s.query).join('|') === OFFER.suggestions.join('|'), '3. in the order shown', ahead.map(s => s.query));
  check(ahead.every(s => JSON.stringify(s.history) === '[]' && s.mode === asked.mode && s.limit === asked.limit
                         && s.speed === asked.speed), '3. with the question\'s own settings, no conversation', ahead[0]);

  // 4. a tap asks it with `reuse`, standing alone; its answer is written as any
  nextIds = ['s2', 'a2', 'h3', 'h4'];
  script('s2', [FOUND()]); script('a2', [said('Anita era la moglie di Garibaldi.')]);
  await page.click('#followups .followup:nth-child(2)');
  check(await until(() => /Anita era/.test(document.getElementById('answer').textContent)), '4. the pick is answered');
  check(await idle(), '4. ended');
  const pick = of('search')[of('search').length - 1];
  check(pick.reuse === 'h2' && pick.search.query === 'Chi era Anita Garibaldi?' && JSON.stringify(pick.search.history) === '[]',
        '4. asked with its search ahead, standing alone', pick);
  const convo = of('answer')[of('answer').length - 1].answer.messages;
  check(convo.length === 3 && convo[0].content === 'Chi era Garibaldi?' && convo[2].content === 'Chi era Anita Garibaldi?', '4. its answer continues the conversation (Ask began it)', convo);
  check(await page.evaluate(() => document.getElementById('q').value === 'Chi era Anita Garibaldi?'), '4. its words in the box');

  // 5. a typed question never reuses, even letter for letter the same
  await until(() => !document.getElementById('followups').hidden);
  await ask('Dove nacque Garibaldi?', 3, [said('A Nizza.')], ['h5', 'h6']);
  check(await idle(), '5. answered');
  check(!('reuse' in of('search')[of('search').length - 1]), '5. typed: no reuse');

  // 6. a new question (Ask) drops them, and the node is told
  check(await until(() => !document.getElementById('followups').hidden), '6. shown again');
  const before = deleted.length;
  offer = { suggestions: [], by: 'none', ms: 1, lang: 'it', spoken: null };
  await ask('Chi era Bixio?', 9, [said('Un garibaldino.')]);
  check((await shown()).length === 0 && (await page.evaluate(() => window.followupChoices())) === 0, '6. taken off the page');
  check(await until(() => true) && deleted.slice(before).sort().join() === 'h5,h6', '6. their searches ahead cancelled', deleted);
  check(await idle(), '6. the new question answered');
  offer = OFFER;

  // 5b. a fact is cited by no number (2026-12-12: "[reference][1]" in
  // Normattiva's answers): the tag the model writes all the same never shows,
  // even split across two deltas, and the number after it is kept
  await ask('Parlami della legge 104', 5, [ev(1, 'delta', { text: 'La legge n. 104 [refer' }) +
                                          ev(2, 'delta', { text: 'ence][1] tutela [reference] i disabili.' }) +
                                          ev(3, 'end', { state: 'done', reason: '' })]);
  check(await idle(), '5b. answered');
  check(await until(() => document.getElementById('answer').textContent.includes('La legge n. 104 [1] tutela i disabili.')),
        '5b. no [reference] shown, [1] kept', await page.evaluate(() => document.getElementById('answer').textContent));

  // 6a. the node's own question first, said so (operator, 2026-12-11, A)
  offer = { suggestions: ['Intendevi la legge n. 104 di un altro anno?', 'Chi era Cavour?'], node: 1,
            by: 'the chat model', ms: 900, lang: 'it', spoken: null };
  await ask('Parlami della legge 104', 5, [said('La legge n. 104 ...')]);
  check(await idle(), '6a. answered');
  check(await until(() => /the first asked by the node \(the law was named without its year\), the others suggested by the model/
                          .test(document.getElementById('followups').textContent)), '6a. the node\'s question said so');
  check((await shown())[0] === 'Intendevi la legge n. 104 di un altro anno?', '6a. first', await shown());
  offer = { suggestions: ['Intendevi la legge n. 104 di un altro anno?'], node: 1,
            by: 'none: the chat model did not answer in time', ms: 900, lang: 'it', spoken: null };
  await ask('Parlami della legge 104', 5, [said('La legge n. 104 ...')]);
  check(await idle(), '6a. answered again');
  check(await until(() => /asked by the node: the law was named without its year/
                          .test(document.getElementById('followups').textContent)), '6a. alone, said so');

  // 6b. none from the node: the page says why, never silence (operator, 2026-12-10)
  offer = { suggestions: [], by: 'none: the chat model did not answer in time', ms: 15000, lang: 'it', spoken: null };
  await ask('Chi era Crispi?', 5, [said('Un politico.')]);
  check(await idle(), '6b. answered');
  check(await until(() => /no follow-up questions: the chat model did not answer in time/
                          .test(document.getElementById('followups').textContent) && !document.getElementById('followups').hidden),
        '6b. the reason is said');
  check((await shown()).length === 0, '6b. nothing to pick');
  offer = OFFER;

  // 7. turned off: an answer asks for nothing
  await page.click('#followups-on');
  const n = suggested.length;
  await ask('Chi era Cavour?', 4, [said('Uno statista.')]);
  check(await idle(), '7. answered');
  await sleep(200);
  check(suggested.length === n && (await shown()).length === 0, '7. none asked');

  check(errors.length === 0, 'no page errors', errors);
  await h.close();
  console.log(failures ? `${failures} FAILED` : 'ALL PASSED');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
