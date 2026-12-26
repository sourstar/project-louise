// The Library's "acknowledge license…", clicked — run by tests/test_library_ack.py
//
//   node library_ack.js DIR STATIC
//
// DIR holds library.html and terms.json as the app answered them; STATIC is
// the app's static dir. Every request is answered here, a POST recorded.
// Opens the card's Options, the button, reads the terms shown, acknowledges.
// Prints one JSON line.
const fs = require('fs');
const { launch } = require('./harness');
const [DIR, STATIC] = process.argv.slice(2);
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  const h = await launch({ width: 1100, height: 900 });
  const posts = [];
  h.route(req => {
    const u = new URL(req.url);
    const send = (contentType, body) => req.respond({ status: 200, contentType, body });
    if (req.method === 'POST') { posts.push({ path: u.pathname, body: req.postData || '' }); return send('application/json', '{"ok":true}'); }
    if (u.pathname === '/admin/library') return send('text/html', fs.readFileSync(DIR + '/library.html', 'utf8'));
    if (u.pathname === '/admin/library/pubmed/terms') return send('application/json', fs.readFileSync(DIR + '/terms.json', 'utf8'));
    if (u.pathname.startsWith('/static/')) {
      const f = STATIC + '/' + u.pathname.slice(8);
      if (fs.existsSync(f)) return send(f.endsWith('.css') ? 'text/css' : 'application/javascript', fs.readFileSync(f, 'utf8'));
    }
    return send('text/plain', '');
  });
  const page = h.page;
  const card = '[data-collection="pubmed"]:not([data-kind])';
  await page.goto('http://louise.test/admin/library', { waitUntil: 'load' });
  await page.click(card + ' details[data-drawer="options"] > summary');
  await page.click(card + ' button[onclick^="ackLicense("]');
  await page.waitForSelector('#modal-inner pre[data-terms]');
  const texts = await page.evaluate(() => [...document.querySelectorAll('#modal-inner pre[data-terms]')].map(p => p.textContent));
  const before = posts.length;
  await page.click('#modal-inner button.primary');
  for (let i = 0; i < 40 && !posts.length; i++) await sleep(100);
  console.log(JSON.stringify({ texts, before, posts }));
  await h.close();
})().catch(e => { console.error(e); process.exit(1); });
