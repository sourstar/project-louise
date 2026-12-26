// A node for the React pages' tests (gui/): the built page, and the public API
// answered from what the app itself answered (DIR/*.json, written by
// tests/test_gui_browser.py). Every request is kept in `calls`, so a test sees
// what the page asked and that it asked nothing else. `say(kind, fn)` gives the
// events of the next job of a kind; `open()` drops the connection after them.
const fs = require('fs');
const path = require('path');
const { launch } = require('./harness');
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png' };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const events = list => list.map(([kind, data, id]) =>
  (id ? `id: ${id}\n` : '') + `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n`).join('');

async function start({ dir, gui, width = 1200, height = 900 }) {
  const read = f => JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
  const h = await launch({ width, height });
  const node = { h, page: h.page, calls: [], errors: [], jobs: {}, scripts: { search: [], answer: [], ahead: [] },
                 api: {}, failures: 0, sleep, read };
  h.page.on('pageerror', e => node.errors.push(e.message));
  let n = 0;
  h.route(async req => {
    const u = new URL(req.url), p = u.pathname;
    const json = (body, status = 200) => req.respond({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (p.startsWith('/app/')) return req.respond({ status: 200, contentType: 'text/html', body: fs.readFileSync(path.join(gui, 'index.html')) });
    if (p.startsWith('/static/gui/')) return req.respond({ status: 200, contentType: TYPES[path.extname(p)] || 'text/plain',
      body: fs.readFileSync(path.join(gui, p.slice('/static/gui/'.length))) });
    const body = req.postData ? (() => { try { return JSON.parse(req.postData); } catch (e) { return req.postData; } })() : null;
    node.calls.push({ method: req.method, path: p, query: Object.fromEntries(u.searchParams), body, client: req.headers['x-louise-client'], at: Date.now() });
    if (node.api[p]) return node.api[p]({ req, u, body, json });
    if (p === '/api/me') return json(read('me.json'));
    if (p === '/api/ask/options') return json(read('options.json'));
    if (p === '/api/ask/followups') return json({ account: null, on: null, made: 0, picked: 0 });
    if (p === '/api/ask/active') return json({});
    if (p === '/api/ask/document') return json(read('document.json'));
    if (p === '/api/ask/document/screen') return json({ lang: 'it', texts: [] });
    if (p === '/api/ask/relay') {
      const id = body.kind + ++n;
      node.jobs[id] = { bodies: node.scripts[body.kind].shift() || [], served: 0 };
      return json({ id });
    }
    const m = p.match(/^\/api\/ask\/relay\/([^/]+)(\/events)?$/), job = m && node.jobs[m[1]];
    if (m && !job) return json({ detail: 'gone' }, 404);
    if (m && m[2]) {
      if (!job.bodies.length) return;       // nothing yet: the connection stays open
      return req.respond({ status: 200, contentType: 'text/event-stream', body: events(job.bodies[Math.min(job.served++, job.bodies.length - 1)]) });
    }
    if (m) return json({ state: 'running' });
    return req.respond({ status: 404, contentType: 'application/json', body: '{"detail":"the fake node has no such route"}' });
  });
  const found = () => read('search.json');
  /** The search's job: its result (or another), and its end. */
  node.finds = (result = found()) => node.scripts.search.push([[['result', { result, search_id: 'sid', hits: 1 }, 1], ['end', { state: 'done', reason: '' }, 2]]]);
  node.answers = (...texts) => node.scripts.answer.push([[...texts.map((text, i) => ['delta', { text }, i + 1]), ['end', { state: 'done', reason: '' }, 99]]]);
  node.check = (ok, what, detail) => {
    console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail).slice(0, 700) : ''));
    if (!ok) node.failures++;
  };
  node.until = async (fn, arg, ms = 6000) => {
    for (const t0 = Date.now(); Date.now() - t0 < ms; await sleep(25)) {
      // a page that is just leaving for another takes the question with it: it is asked again there
      const got = await h.page.evaluate(fn, arg).catch(e => { if (/context was destroyed|Cannot find context/.test(e.message)) return false; throw e; });
      if (got) return true;
    }
    return false;
  };
  node.text = sel => h.page.evaluate(s => (document.querySelector(s) || { textContent: null }).textContent, sel);
  node.click = sel => h.page.evaluate(s => document.querySelector(s).click(), sel);
  node.write = async q => { await h.page.evaluate(() => { document.getElementById('q').value = ''; }); await h.page.focus('#q'); await h.page.keyboard.type(q); };
  node.posts = kind => node.calls.filter(c => c.method === 'POST' && c.path === '/api/ask/relay' && c.body.kind === kind).map(c => c.body);
  node.visit = async (address = '/app/ask', ready = '#q') => { await h.page.goto('http://harness' + address); return node.until(s => !!document.querySelector(s), ready); };
  /** The node's pages: each address answers the file the app's own answer was written to. */
  const FILES = { '/api/hold/collection/cards': 'cards', '/api/ask/library': 'reader', '/api/node/show': 'show', '/api/node/cards': 'gpu', '/api/node/log': 'log',
                  '/api/users': 'users', '/api/ask/connect': 'connect', '/api/node/identity/show': 'identity' };
  node.pages = () => { for (const [p, f] of Object.entries(FILES)) node.api[p] = ({ json }) => json(read(f + '.json')); };
  /** Presses what says so; false where nothing does. */
  node.press = (within, says) => h.page.evaluate(([w, t]) => {
    const b = [...document.querySelectorAll(w + ' button, ' + w + ' summary, ' + w + ' label')].find(x => x.textContent.trim().startsWith(t));
    if (b) b.click();
    return !!b;
  }, [within, says]);
  /** Asked and answered: the bodies of the requests that were not a GET to an address. */
  // a box closes as its request leaves: what was sent is looked at once `n` of them are here
  node.arrived = async (p, n = 1) => { for (const t0 = Date.now(); node.sent(p).length < n && Date.now() - t0 < 6000;) await new Promise(r => setTimeout(r, 25)); return node.sent(p).length >= n; };
  node.sent = p => node.calls.filter(c => c.path === p && c.method !== 'GET').map(c => c.body);
  node.dialog = () => node.text('[role=dialog]');
  node.choose = (sel, value) => h.select(sel, value);
  node.end = async () => {
    // STRICT API ONLY (operator, 2026-12-25), and the header a cookie's request carries
    const outside = node.calls.filter(c => !/^\/(api|v1)\//.test(c.path)).map(c => c.path);
    node.check(!outside.length, 'every request of the page goes to the API', outside);
    const unnamed = node.calls.filter(c => c.method !== 'GET' && !c.client).map(c => c.path);
    node.check(!unnamed.length, 'every request that is not a GET names its client', unnamed);
    node.check(!node.errors.length, 'no page errors', node.errors);
    await h.close();
    console.log(node.failures ? `${node.failures} FAILED` : 'ALL PASSED');
    process.exit(node.failures ? 1 : 0);
  };
  return node;
}
module.exports = { start, sleep };
