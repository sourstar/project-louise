// The follow-up (docs/notes/hands-free-voice.md §6 Decision 4A, §10.1;
// operator, 2026-12-09: "A"): the Ask page keeps its conversation and sends
// it with both jobs of the next question, in a browser.
//
//   node ask_followup.js DIR   — run by tests/test_ask_followup_browser.py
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
const RESULT = () => ({ html: file('results.html'), search_id: 'sid' });
const RUNNING = ev(null, 'status', { state: 'running' });
const FOUND = ev(1, 'result', RESULT()) + ev(2, 'end', { state: 'done', reason: '' });
const said = text => ev(1, 'delta', { text }) + ev(2, 'end', { state: 'done', reason: '' });

const jobs = {};
const started = [];          // POST /ask/relay bodies
let nextIds = [];
function script(id, bodies) { jobs[id] = { bodies, served: 0 }; }

(async () => {
  const h = await launch({ width: 1200, height: 900 });
  const page = h.page;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  h.route(req => {
    const u = new URL(req.url);
    if (u.pathname === '/ask') return req.respond({ status: 200, contentType: 'text/html', body: file('ask.html') });
    if (u.pathname === '/ask/relay' && req.method === 'POST') {
      started.push(JSON.parse(req.postData));
      return req.respond({ status: 200, contentType: 'application/json', body: JSON.stringify({ id: nextIds.shift() }) });
    }
    let m = u.pathname.match(/^\/ask\/relay\/([^/]+)\/events$/);
    if (m) {
      const job = jobs[m[1]];
      if (!job) return req.respond({ status: 404, contentType: 'application/json', body: '{"detail":"gone"}' });
      const body = job.bodies[Math.min(job.served++, job.bodies.length - 1)];
      return req.respond({ status: 200, contentType: 'text/event-stream', body: 'retry: 50\n\n' + body });
    }
    m = u.pathname.match(/^\/ask\/relay\/([^/]+)$/);
    if (m) return req.respond({ status: 200, contentType: 'application/json', body: '{"cancelled":true}' });
    return req.respond({ status: 200, contentType: 'text/plain', body: '' });
  });
  const until = async (fn, arg, ms = 5000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await page.evaluate(fn, arg)) return true; await sleep(30); }
    return false;
  };
  const idle = () => until(() => document.getElementById('ask-btn').textContent === 'Ask');
  const type = q => page.evaluate(q => { document.getElementById('q').value = q; }, q);
  const button = () => page.evaluate(() => !document.getElementById('follow-btn').hidden);
  const jobsOf = kind => started.filter(b => b.kind === kind);
  const last = kind => jobsOf(kind)[jobsOf(kind).length - 1];
  // Ask: a new question; Follow up: with the conversation (2026-12-12)
  const ask = async (q, id, answer, follow = false) => {
    await type(q); nextIds = ['s' + id, 'a' + id];
    script('s' + id, [FOUND]); script('a' + id, answer);
    await page.click(follow ? '#follow-btn' : '#ask-btn');
  };
  const follow = (q, id, answer) => ask(q, id, answer, true);

  await page.goto('http://harness/ask');
  await page.evaluate(() => { document.querySelector('input[name="how"][value="summary"]').checked = true; });
  check(!(await button()), '0. no conversation: no "Follow up"');

  // 1. the first question: nothing before it
  await ask('Chi era Napoleone?', 1, [said('Napoleone fu imperatore [1].')]);
  check(await idle(), '1. answered');
  check(JSON.stringify(last('search').search.history) === '[]', '1. its search carries no conversation', last('search').search);
  check(last('answer').answer.messages.length === 1, '1. its answer one message', last('answer').answer.messages);
  check(await until(() => { const b = document.getElementById('follow-btn'); return !b.hidden && b.offsetParent !== null; }),
        '1. then "Follow up" shows, beside Ask');
  check(await page.evaluate(() => document.getElementById('follow-btn').previousElementSibling.id === 'ask-btn'),
        '1. next to Ask');
  check(await page.evaluate(() => !document.getElementById('new-convo')), '1. no "new conversation" in the answer');

  // 2. the follow-up: both jobs carry the question and answer before it
  await follow('E suo fratello?', 2, [said('Giuseppe Bonaparte [2].')]);
  check(await idle(), '2. answered');
  const before = [{ role: 'user', content: 'Chi era Napoleone?' }, { role: 'assistant', content: 'Napoleone fu imperatore [1].' }];
  check(JSON.stringify(last('search').search.history) === JSON.stringify(before), '2. its search carries the conversation', last('search').search.history);
  check(JSON.stringify(last('answer').answer.messages) === JSON.stringify([...before, { role: 'user', content: 'E suo fratello?' }]),
        '2. its answer the conversation, then the question', last('answer').answer.messages);

  // 3. an answer aborted is not what the reader was told: it does not join
  await follow('E sua sorella?', 3, [RUNNING + ev(1, 'delta', { text: 'Elisa ' }), RUNNING]);
  check(await until(() => /Elisa/.test(document.getElementById('answer').textContent)), '3. an answer being written');
  check(!(await button()), '3. no "Follow up" while a question runs');
  await page.click('#ask-btn');
  check(await idle(), '3. aborted');
  await follow('Quando morì?', 4, [said('Nel 1821.')]);
  check(await idle(), '4. answered');
  const hist4 = last('search').search.history;
  check(hist4.length === 4 && !hist4.some(t => /sorella|Elisa/.test(t.content)),
        '4. the aborted question and its words are not in the conversation', hist4);

  // 5. at most six turns are sent, the last ones
  await follow('E dove?', 5, [said('A Sant\'Elena.')]);
  check(await idle(), '5. answered');
  const hist5 = last('search').search.history;
  check(hist5.length === 6 && hist5[0].content === 'Chi era Napoleone?', '5. six turns, the oldest first', hist5);
  await follow('Perché lì?', 6, [said('Era in esilio.')]);
  check(await idle(), '6. answered');
  const hist6 = last('search').search.history;
  check(hist6.length === 6 && hist6[0].content === 'E suo fratello?', '6. still six: the oldest left', hist6);

  // 7. a reload keeps the conversation
  await page.reload();
  check(await until(() => !document.getElementById('follow-btn').hidden), '7. after a reload "Follow up" still shows');
  await page.evaluate(() => { document.querySelector('input[name="how"][value="summary"]').checked = true; });
  await follow('E poi?', 7, [said('Morì.')]);
  check(await idle(), '7. answered');
  check(last('search').search.history.length === 6, '7. the conversation is still sent', last('search').search.history);

  // 8. Ask ends it: the new question stands alone, and starts a new conversation
  await ask('Chi era Cavour?', 8, [said('Uno statista.')]);
  check(await idle(), '8. answered');
  check(JSON.stringify(last('search').search.history) === '[]', '8. the next search carries nothing before it', last('search').search.history);
  check(last('answer').answer.messages.length === 1, '8. nor does its answer', last('answer').answer.messages);
  await follow('E dopo?', 9, [said('Morì nel 1861.')]);
  check(await idle(), '9. answered');
  check(last('search').search.history.length === 2 && last('search').search.history[0].content === 'Chi era Cavour?',
        '9. a follow-up reads only the new conversation', last('search').search.history);

  check(errors.length === 0, 'no page errors', errors);
  await h.close();
  console.log(failures ? `${failures} FAILED` : 'ALL PASSED');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
