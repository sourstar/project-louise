// Text, images or both, above Quality / Speed (operator, 2026-12-25: "Build
// the search for text, images or both above the quality/speed switch box";
// docs/notes/text-image-search.md): measured in a real browser, on a desktop
// and on a phone — the switch sits directly above Quality / Speed in one
// column, the reader's choice is what the page sends and is remembered.
// argv: DIR holding ask.html, the app's static dir, optional SHOT dir.
const fs = require('fs');
const { launch } = require('./harness');
const [DIR, STATIC, SHOT] = process.argv.slice(2);

(async () => {
  const fails = [];
  const check = (ok, what, got) => { console.log(`${ok ? 'PASS' : 'FAIL'} ${what}${ok ? '' : ' — ' + JSON.stringify(got)}`); if (!ok) fails.push(what); };
  for (const [W, H] of [[1280, 800], [360, 740]]) {
    const h = await launch({ width: W, height: H });
    h.route(req => {
      const u = new URL(req.url);
      if (u.pathname === '/ask') return req.respond({ status: 200, contentType: 'text/html', body: fs.readFileSync(DIR + '/ask.html', 'utf8') });
      if (u.pathname.startsWith('/static/')) {
        const f = STATIC + '/' + u.pathname.slice(8);
        if (fs.existsSync(f)) return req.respond({ status: 200, contentType: f.endsWith('.css') ? 'text/css' : 'application/javascript', body: fs.readFileSync(f, 'utf8') });
      }
      return req.respond({ status: 200, contentType: 'text/plain', body: '' });
    });
    await h.page.goto('http://louise.test/ask');
    const box = () => h.page.evaluate(() => {
      const r = s => document.querySelector(s).closest('.seg').getBoundingClientRect();
      const a = r('input[name="search_in"]'), b = r('input[name="speed"]');
      return { a: [a.left, a.top, a.right, a.bottom], b: [b.left, b.top, b.right, b.bottom], v: searchIn() };
    });
    const m = await box();
    check(m.a[3] <= m.b[1] + 0.5, `${W}px: Text / Images / Both is above Quality / Speed`, m);
    check(Math.abs(m.a[0] - m.b[0]) < 1 && Math.abs(m.a[2] - m.b[2]) < 1, `${W}px: in one column, as wide`, m);
    check(m.v === 'text', `${W}px: Text by default`, m);
    if (SHOT) await h.page.screenshot({ path: `${SHOT}/ask-search-in-${W}.png`, clip: { x: 0, y: 0, width: W, height: Math.min(H, 420) } });
    await h.page.click('input[name="search_in"][value="images"]');
    await h.page.goto('http://louise.test/ask');
    const again = await box();
    check(again.v === 'images', `${W}px: the choice is remembered in the browser`, again);
    await h.close();
  }
  console.log(fails.length ? `${fails.length} FAILED` : 'ALL PASSED');
  process.exit(fails.length ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
