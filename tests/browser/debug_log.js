// The debug log against the real app: node debug_log.js BASE TOKEN
// — run by tests/test_debug_log_browser.py. One PASS/FAIL line per check.
const { launch } = require('./harness');
const [BASE, TOKEN] = process.argv.slice(2);
const sleep = ms => new Promise(r => setTimeout(r, ms));
let failures = 0;
function check(ok, what, detail) {
  console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail).slice(0, 900) : ''));
  if (!ok) failures++;
}
(async () => {
  const h = await launch({ width: 1200, height: 900 }), page = h.page;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const log = () => page.evaluate(() => fetch('/api/ask/debug/log').then(r => r.json()).then(d => d.entries));
  async function until(fn, s = 8) {
    for (let i = 0; i < s * 5; i++) { const v = await fn().catch(() => null); if (v) return v; await sleep(200); }
    return null;
  }
  await page.goto(BASE + '/login');
  await page.evaluate(t => fetch('/login', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token: t }) }), TOKEN);
  await page.goto(BASE + '/debug');
  check(await until(() => page.evaluate(() => /Nothing recorded/.test(document.getElementById('debug-log').textContent))),
    'the tab opens, and says nothing is recorded');
  await page.click('#rec');
  check(await until(() => page.evaluate(() => fetch('/api/ask/debug').then(r => r.json()).then(d => d.recording))),
    'the switch turns recording on');

  await page.goto(BASE + '/ask');
  await page.evaluate(() => { document.getElementById('q').value = 'whales'; search(); });
  check(await until(() => page.evaluate(() => !!document.querySelector('#results #hits'))), 'a question is answered');
  const joined = await until(async () => {
    const e = (await log()).find(e => e.path === '/ask/relay' && e.browser);
    return e || null;
  });
  check(joined && JSON.parse(joined.body).search.query === 'whales' && joined.status === 200, 'its request is in the log', joined);
  check(joined && joined.browser.ms >= 0 && joined.browser.first_ms >= 0, 'with the browser\'s times beside the node\'s');
  const all = await log();
  const nav = all.find(e => e.path === '/ask' && e.browser);
  check(!!nav && !all.some(e => e.kind === 'browser' && e.path === '/ask'), 'the page\'s own opening too, once');
  check(await until(async () => (await log()).find(e => e.name === 'results' && e.ms >= 0)), 'and the drawing of the results');
  const events = all.find(e => /\/events/.test(e.path || ''));
  check(events && events.events.result && events.stages, 'the stream says when the result went, and the search\'s stages', events);

  await page.goto(BASE + '/debug');
  check(await until(() => page.evaluate(() => document.querySelectorAll('#debug-log table tr').length > 3)), 'the tab lists them');
  await page.evaluate(() => askDelete());
  check((await log()).length > 0, 'nothing is deleted before it is confirmed');
  await page.click('#del');
  check(await until(async () => !(await log()).some(e => e.path === '/ask/relay')), 'then the log is deleted');
  check(!errors.length, 'no script error', errors);
  await h.close();
  console.log(failures ? failures + ' FAILED' : 'ALL PASSED');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.log('FAIL ' + e.stack); process.exit(1); });
