// The React pages on the app itself: every page opens for the admin with no
// error, no refused request and nothing unread on it; a rename reaches the
// file; a reader has their own Library.  node gui_real_pages.js ADDRESS ADMIN USER
const { launch } = require('./harness');
const [address, admin, user] = process.argv.slice(2);
let failures = 0;
const check = (ok, what, detail) => { console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail).slice(0, 600) : '')); if (!ok) failures++; };
(async () => {
  const h = await launch({ width: 1200, height: 900 }), page = h.page;
  if (page.setRequestInterception) await page.setRequestInterception(false);
  const errors = [], refused = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.status() >= 400) refused.push(r.status() + ' ' + r.url().slice(address.length)); });
  const until = async (fn, arg) => { for (let i = 0; i < 400; i++) { try { if (await page.evaluate(fn, arg)) return true; } catch (e) { /* on its way to another page */ } await new Promise(r => setTimeout(r, 25)); } return false; };
  const text = () => page.evaluate(() => document.querySelector('main').innerText);
  const logIn = async (token, next) => {
    await page.goto(address + '/app/' + next);
    const asked = await until(() => location.pathname === '/app/login' && !!document.getElementById('token'));
    await page.type('#token', token); await page.keyboard.press('Enter');
    return asked && await until(n => location.pathname === '/app/' + n && !!document.querySelector('h1'), next);
  };
  check(await logIn(admin, 'library'), 'nobody is sent to log in, and back to the page they opened', page.url());
  refused.length = 0;                       // what nobody was refused, before logging in
  for (const [name, ready] of Object.entries({ library: '[data-collection=gutenberg]', archive: '.panel', network: '#identity-panel', system: '#sys-health', users: '#lists', connect: '#skill', help: '#overview' })) {
    await page.goto(address + '/app/' + name);
    check(await until(r => !!document.querySelector(r) && !document.body.innerText.includes('loading…'), ready), name + ' opens');
    await page.evaluate(() => document.querySelectorAll('details').forEach(d => { d.open = true; }));
    const said = await text(), bad = name === 'help' ? null : said.match(/.{0,40}\b(undefined|NaN|\[object Object\])\b.{0,20}/);
    check(!bad, name + ' says nothing unread', bad && bad[0]);
    check(await page.evaluate(n => document.querySelector('nav a.active').textContent.toLowerCase() === n && document.title.toLowerCase().startsWith(n + ' — '), name), name + ' is the menu\'s and the title\'s');
  }
  await page.evaluate(() => { window.held = true; document.querySelector('nav a[href="/app/users"]').click(); });
  check(await until(() => window.held && location.pathname === '/app/users' && !!document.querySelector('#lists') && document.title.startsWith('Users')), 'a tab changes in place');
  await page.evaluate(() => history.back());
  check(await until(() => window.held && location.pathname === '/app/help' && !!document.querySelector('#overview')), 'and back');
  await page.evaluate(() => document.querySelector('nav a[href="/app/ask"]').click());
  check(await until(() => !window.held && !!document.getElementById('q')), 'Ask is loaded whole: the voice holds its elements');
  await page.goto(address + '/app/library');
  await until(() => !!document.querySelector('[data-collection=gutenberg]'));
  const press = (sel, says) => page.evaluate(([s, t]) => [...document.querySelectorAll(s)].find(b => b.textContent.startsWith(t)).click(), [sel, says]);
  await press('[data-collection=gutenberg] button', 'rename');
  await until(() => !!document.querySelector('[role=dialog] input'));
  await page.evaluate(() => document.querySelector('[role=dialog] input').select());
  await page.keyboard.type('Books of Gutenberg'); await page.keyboard.press('Enter');
  check(await until(() => document.querySelector('[data-collection=gutenberg] [data-label]').textContent === 'Books of Gutenberg'), 'a collection is renamed, and the card read again');
  check(!refused.length, 'nothing the pages asked was refused', refused);
  await press('nav a', 'Log out');
  await until(() => !!document.getElementById('confirm-go')); await page.evaluate(() => document.getElementById('confirm-go').click());
  check(await until(() => location.pathname === '/app/login'), 'logging out is asked first, then leads to the login');
  refused.length = 0;
  check(await logIn(user, 'library'), 'a reader logs in');
  check(await until(() => !!document.querySelector('[data-collection=gutenberg] .stage')), 'and sees what the node holds');
  check(await page.evaluate(() => !document.querySelector('main button, main input, main select')), 'with nothing to change');
  check(await page.evaluate(() => [...document.querySelectorAll('nav .menu a')].map(a => a.textContent).join()) === 'Ask,Library,Connect,Debug,Help,Log out', 'and their own menu');
  await page.goto(address + '/app/debug');
  check(await until(() => !!document.querySelector('[data-record]') && /Nothing recorded/.test(document.body.innerText)), 'their debug log opens');
  await page.goto(address + '/app/system');
  check(await until(() => /for its admins/.test(document.body.innerText)), 'the node\'s administration is not theirs');
  check(!errors.length, 'no page errors', errors);
  await h.close();
  console.log(failures ? 'FAILED' : 'ALL PASSED'); process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
