// The React Ask page on the app itself: nobody is sent to the login page and
// back, then a question is searched.  node gui_real.js ADDRESS TOKEN
const { chromium } = (() => { try { return require('playwright'); } catch (e) { return {}; } })();
const { launch } = require('./harness');
const [address, token] = process.argv.slice(2);
let failures = 0;
const check = (ok, what, detail) => { console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail ? ' — ' + JSON.stringify(detail) : '')); if (!ok) failures++; };
(async () => {
  let page, close;
  if (chromium) {
    const b = await chromium.launch(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {});
    page = await b.newPage(); close = () => b.close();
  } else {
    const h = await launch({ width: 1200, height: 900 });
    page = h.page; close = h.close; await page.setRequestInterception(false);
  }
  const until = async fn => { for (let i = 0; i < 400; i++) { try { if (await page.evaluate(fn)) return true; } catch (e) { /* on its way to another page */ } await new Promise(r => setTimeout(r, 25)); } return false; };
  const errors = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto(address + '/app/ask');
  check(await until(() => location.pathname === '/app/login' && location.search === '?next=%2Fapp%2Fask'), 'nobody is sent to log in, and back', page.url());
  await page.evaluate(t => fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Louise-Client': 'web' }, body: JSON.stringify({ token: t }) }), token);
  await page.goto(address + '/app/ask');
  check(await until(() => !!document.getElementById('q')), 'the page opens for a user');
  check(await page.evaluate(() => [...document.querySelectorAll('nav .menu a')].map(a => a.textContent).join()) === 'Ask,Library,Connect,Help,Log out', 'with a user\'s menu');
  await page.evaluate(() => document.querySelector('input[value=search]').click());
  await page.type('#q', 'whales'); await page.evaluate(() => document.getElementById('ask-btn').click());
  check(await until(() => document.querySelectorAll('#hits .hit').length === 2 && document.getElementById('ask-btn').textContent === 'Ask'), 'a question is searched');
  check(await page.evaluate(() => /text 1/.test(document.querySelector('.snip').textContent)), 'its passages shown');
  check(!errors.length, 'no page errors', errors);
  await close();
  console.log(failures ? 'FAILED' : 'ALL PASSED'); process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
