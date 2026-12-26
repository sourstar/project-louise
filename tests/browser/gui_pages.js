// The Network, the System, Users, Connect, Help and the login of the web
// interface: what each says and the one request each act sends.  node gui_pages.js DIR GUI
const { start } = require('./gui_node');
const [dir, gui] = process.argv.slice(2);
(async () => {
  const node = await start({ dir, gui }), { check, until, press, sent, arrived, page } = node;
  node.pages();
  const toast = says => until(t => [...document.querySelectorAll('.toast')].some(x => x.textContent.includes(t)), says);
  const main = () => node.text('main');

  // ---- the Network ----
  const seeding = { torrents: 3, at: 1766700000, age_seconds: 4, collections: [{ collection: 'gutenberg', torrents: 3, files: 9, bytes: 5e9, uploaded: 1e9, peers: 2, states: ['seeding'], magnet: 'magnet:?x', peer_hint: null }] };
  const beat = { totals: { down: 1500000, up: 0 }, downloads: [{ collection: 'gutenberg', bytes_per_s: 1500000 }], worker: { reporting: true, age_seconds: 1, max_age_seconds: 10 },
                 limits: { schedule: null, schedule_factor: 1, down: 2e6, up: null, override: null }, seeding };
  node.api['/api/node/bandwidth/stream'] = ({ req }) => req.respond({ status: 200, contentType: 'text/event-stream', body: `retry: 60000\ndata: ${JSON.stringify(beat)}\n\n` });
  node.api['/api/share/seeding/show'] = ({ json }) => json({ total: 3, rows: [{ name: 'part-1', slice: 'en', info_hash: 'abcdef', files: 3, bytes: 1e9, uploaded: 5, peers: 1, seeding: true }] });
  node.api['/api/node/bandwidth/override'] = ({ body, json }) => json({ rate_bps: 1250000, hours: body.hours });
  node.api['/api/node/identity/set'] = ({ body, json }) => json({ ...node.read('identity.json'), identity: body.text, custom: true, changed: true });
  await node.visit('/app/network', '#identity-panel');
  check(await until(() => !!document.querySelector('[data-seeded=gutenberg]')), 'the traffic and what is seeded are shown as they come');
  check(!node.calls.some(c => c.path === '/api/share/seeding/show'), 'the torrents of a group are not asked for before it is opened');
  await page.evaluate(() => document.querySelector('[data-seeded] [aria-expanded]').click());
  check(await until(() => /part-1/.test(document.getElementById('seeding').textContent) && /showing 1 of 3/.test(document.getElementById('seeding').textContent)), 'opened, they are, and how many are not shown');
  await page.type('#ov_rate', '10Mbit'); await press('main', 'Apply override');
  check(await until(() => /override active/.test(document.querySelector('main').textContent)) && JSON.stringify(sent('/api/node/bandwidth/override')) === '[{"rate":"10Mbit","hours":12}]', 'a boost is sent', sent('/api/node/bandwidth/override'));
  await page.type('#id_name', 'A Library'); await press('#identity-panel', 'Save');
  check(await toast('in force at the next download') && JSON.stringify(sent('/api/node/identity/set')) === '[{"text":"A Library"}]', 'the name origins are given is saved');

  // ---- the System ----
  node.api['/api/node/models/set'] = ({ body, json }) => json({ changed: Object.keys(body) });
  node.api['/api/node/modes/set'] = ({ body, json }) => json({ changed: body });
  node.api['/api/mode'] = ({ json }) => json({ changed: true });
  node.api['/api/node/pins/clear'] = ({ json }) => json({ ok: true });
  const shown = node.read('show.json'); let cut = 0;
  node.api['/api/node/show'] = ({ req, json }) => (cut++ < 2 ? req.abort() : json(shown));
  await node.visit('/app/system', '#sys-health');
  check(cut === 3, 'a read whose connection was cut is asked again', cut);
  check(await until(() => /Arc Pro B70/.test(document.querySelector('main').textContent)), 'the card is shown');
  const said = await main();
  for (const says of ['16.321 tokens/s', 'fan 900 RPM', 'power clamped', 'VRAM 14/32 GiB', 'Paging RAM', 'http://b: no answer', '1 unreachable', '1 failed call', '1 held', 'worker embed gutenberg', 'vega-nemotron @ http://a']) check(said.includes(says), 'the System says: ' + says);
  check(await page.evaluate(() => document.getElementById('sys-health').open && document.getElementById('sys-pins').open && !document.getElementById('sys-models').open), 'what needs an act is open by itself, the rest closed');
  check(!node.calls.some(c => c.path === '/api/node/log'), 'the log is not asked for before it is opened');
  await page.evaluate(() => { document.getElementById('sys-log').open = true; });
  check(await until(() => /<b>it broke<\/b>/.test((document.getElementById('log') || {}).textContent)), 'opened, it is, and its lines are text');
  await page.evaluate(() => { document.getElementById('sys-models').open = true; });
  await press('#sys-models', 'save');
  check(await toast('nothing changed') && !sent('/api/node/models/set').length, 'an unchanged form sends nothing');
  await node.choose('[name=chat_small]', 'small-model'); await press('#sys-models', 'save');
  check(await toast('in force from the next request') && JSON.stringify(sent('/api/node/models/set')) === '[{"chat_small":"small-model"}]', 'a form sends what changed alone', sent('/api/node/models/set'));
  check(await page.evaluate(() => document.getElementById('sys-models').open), 'and the drawer stays as the reader left it');
  await press('#sys-mode', 'query mode');
  check(await toast('switched') && JSON.stringify(sent('/api/mode')) === '[{"mode":"query"}]', 'the mode is switched');
  await press('#sys-pins', 'clear these failures');
  check(await arrived('/api/node/pins/clear') && sent('/api/node/pins/clear').length === 1, 'the failures are set aside');

  // ---- Users ----
  node.api['/api/users/ada'] = ({ body, json }) => json({ ...node.read('users.json').users[0], ...body });
  node.api['/api/guest'] = ({ json }) => json({ detail: 'users.toml does not read' }, 409);
  await node.visit('/app/users?u=ada', '[data-user=ada]');
  check(await until(() => !!document.querySelector('[data-user=ada]')), 'an address opens one reader');
  await press('[data-user=ada]', 'admin');
  check(await toast('saved to users.toml') && JSON.stringify(sent('/api/users/ada')) === '[{"role":"admin"}]', 'a box is saved at once', sent('/api/users/ada'));
  await page.type('[name=first_name]', 'Ada'); await page.evaluate(() => document.activeElement.blur());
  check(await arrived('/api/users/ada', 2) && JSON.stringify(sent('/api/users/ada').at(-1)) === '{"first_name":"Ada"}', 'a name when it is left');
  check(await page.evaluate(() => [...document.querySelectorAll('[data-list=voices] input')].map(i => i.checked + ',' + i.disabled).join(' ')) === 'false,false true,true', 'the default voice is on for everybody');
  await node.choose('#user-pick', ''); await until(() => !document.querySelector('[data-user]'));
  await page.evaluate(() => document.querySelector('[data-list=hide_collections] input').click());
  check(await toast('users.toml does not read') && await until(() => !document.querySelector('[data-list=hide_collections] input').checked), 'a refusal is said, and the box is as it was');

  // ---- Connect, Help ----
  await node.visit('/app/connect', '#skill');
  check(/\/v1/.test(await main()) && /mcpServers/.test(await main()) && await page.evaluate(() => document.querySelector('#skill a').getAttribute('href')) === '/api/ask/skill.md', 'Connect is filled in');
  check(await page.evaluate(() => document.getElementById('phone').getAttribute('href') === 'louise://connect?node=' + encodeURIComponent(location.origin)), 'and tells the phone\'s app the address, never the key');
  await node.visit('/app/help#packs', '#packs');
  check(await page.evaluate(() => document.querySelector('.help-tabs .active').textContent) === 'Sharing (P2P)', 'an address with a section opens its tab');
  await press('.help-tabs', 'Reference');
  check(await until(() => !!document.getElementById('users') && !document.getElementById('packs')), 'a section named in no tab is in the last one');
  await page.evaluate(() => document.querySelector('#help-toc a').click());
  check(await until(() => location.hash === '#cli'), 'the contents lead to it');

  // ---- the login ----
  node.api['/api/me'] = ({ json }) => json({ name: null, role: null, login_required: true, title: 'A node' });
  node.api['/api/login'] = ({ json }) => json({ detail: 'this token is unknown, revoked or expired' }, 401);
  await page.goto('http://harness/app/system');
  check(await until(() => location.pathname === '/app/login' && location.search === '?next=%2Fapp%2Fsystem' && !!document.getElementById('token')), 'nobody is sent to log in', page.url());
  check(await page.evaluate(() => [...document.querySelectorAll('nav .menu a')].map(a => a.textContent).join()) === 'Help' && await page.title() === 'Log in — A node', 'with Help alone in the menu');
  await page.type('#token', 'wrong'); await page.keyboard.press('Enter');
  check(await until(() => /unknown, revoked or expired/.test(document.querySelector('main').textContent)), 'a wrong token is said, and the page stays');
  // an address out of the interface is never where a login leads
  node.api['/api/login'] = ({ json }) => json({ ok: true, role: 'admin' });
  await page.goto('http://harness/app/login?next=//elsewhere.example/'); await until(() => !!document.getElementById('token'));
  await page.type('#token', 'right'); node.api['/api/me'] = ({ json }) => json(node.read('me.json'));
  await page.keyboard.press('Enter');
  check(await until(() => location.host === 'harness' && location.pathname === '/app/ask'), 'a login leads inside the interface alone', page.url());
  await node.end();
})().catch(e => { console.error(e); process.exit(2); });
