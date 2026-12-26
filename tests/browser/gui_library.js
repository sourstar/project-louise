// The Library and the Archive of the web interface: what a card says, and that
// every act asks first where it discards work, sends one request, says what it
// did and reads the cards again.  node gui_library.js DIR GUI
const { start } = require('./gui_node');
const [dir, gui] = process.argv.slice(2);
(async () => {
  const node = await start({ dir, gui }), { check, until, press, sent, dialog, page } = node;
  node.pages();
  const G = '[data-collection=gutenberg]', W = '[data-collection=wikipedia]', FILE = '/api/hold/config/apply';
  node.api[FILE] = ({ body, json }) => json({ set: body.set, also: body.set.embed === 'p2p' ? { share: true } : {}, blocked: body.set.embed === 'all' ? ['The node is paused.'] : [], applied_now: true, label: body.set.title || 'x' });
  for (const a of ['lock', 'unlock', 'ask-again', 'ack', 'discover', 'reset', 'remove', 'grow/run']) node.api['/api/hold/collection/' + a] = ({ json }) => json({ ok: true, mode: 'retire', retired_toml: 'gutenberg.toml.retired' });
  const cards = () => node.calls.filter(c => c.path === '/api/hold/collection/cards').length;
  const closed = () => until(() => !document.querySelector('[role=dialog]'));
  const open = () => until(() => !!document.querySelector('[role=dialog]'));
  const toast = says => until(t => [...document.querySelectorAll('.toast')].some(x => x.textContent.includes(t)), says);
  const go = () => node.click('#confirm-go');
  check(await node.visit('/app/library', G), 'the Library opens');

  // ---- what a card says ----
  const card = await node.text(G);
  for (const says of ['Project Gutenberg', '4.020.578', '3 blocked', 'encoder check running', 'frozen', 'best ~2h', 'license: yellow — ack needed', 'txt embedded', 'img embedded',
                      '5 documents are in no snapshot yet', 'origin inconsistencies', 'bounty list 3 open of 1.000 parts', 'Embedded: 1 of 2 languages'])
    check(card.includes(says), 'the card says: ' + says);
  const all = await node.text('main');
  for (const says of ['Annotations on PubMed', 'Locked 1', 'Reference sources', 'Held, not served 1', 'Offered by peers 2', 'no snapshot is served yet', 'recipes/gutenberg.toml', 'up to 2 min 5 s old'])
    check(all.includes(says), 'the page says: ' + says);
  check(await page.evaluate(() => { const b = [...document.querySelectorAll('#modes .mode')]; return b.length >= 4 && b.filter(x => x.disabled && x.getAttribute('aria-current')).length === 1; }), 'the run mode the node is in is marked');

  // ---- a value the node keeps ----
  await press(W, 'share');                                 // it embeds in all p2p: asked first
  check(await open() && /goes to all local/.test(await dialog()), 'stopping the sharing of an all p2p collection is asked first');
  await node.click('#confirm-cancel');
  check(await closed() && !sent(FILE).length && await until(w => document.querySelector(w + ' [data-share]').checked, W), 'Cancel sends nothing, and the box is ticked again');
  await press(W, 'share'); await open(); const before = cards(); await go();
  check(await toast('sharing off') && JSON.stringify(sent(FILE)[0]) === '{"collection":"wikipedia","set":{"share":false}}', 'then one request, said', sent(FILE));
  check(cards() === before + 1, 'and the cards are read again');
  await node.choose(G + ' [data-embed-mode]', 'p2p');
  check(await open() && /sharing is turned on/.test(await dialog()), 'all p2p says it shares');
  await go();
  check(await toast('sharing enabled'), 'and that it did');
  await node.choose(G + ' [data-embed-mode]', 'all');
  check(await until(() => /The node is paused/.test((document.querySelector('[role=dialog]') || {}).textContent)), 'saved is not embedding: what still stops it is said');
  await press('[role=dialog]', 'OK');
  node.api[FILE] = ({ json }) => json({ detail: 'the file is being written' }, 409);
  await press(G, 'hide');
  check(await toast('the file is being written') && await until(g => !document.querySelector(g + ' [data-hide]').checked, G), 'a refusal is said in the node\'s words, and the box is as it was');
  node.api[FILE] = ({ body, json }) => json({ set: body.set, also: {}, blocked: [], applied_now: true, label: 'x' });

  // ---- what discards work asks first ----
  for (const [button, warns, address, body] of [
    ['clear errors', '3 blocked documents lose', '/api/hold/collection/reset', { collection: 'gutenberg', stage: 'errors' }],
    ['reprocess', 'takes ~30h', '/api/hold/collection/reset', { collection: 'gutenberg', stage: 'fts' }],
    ['rescan…', 'none skipped', '/api/hold/collection/discover', { collection: 'gutenberg' }]]) {
    const n = sent(address).length;
    await press(G, button); await open();
    check((await dialog()).includes(warns), button + ' says what it does', await dialog());
    check(await page.evaluate(() => document.activeElement.id) === 'confirm-cancel', 'Cancel has the focus');
    await page.keyboard.press('Enter'); await closed();
    check(sent(address).length === n, 'Enter does nothing');
    await press(G, button); await open(); await go(); await closed();
    check(await until(() => true) && JSON.stringify(sent(address).at(-1)) === JSON.stringify(body) && sent(address).length === n + 1, 'confirmed, it is sent once', sent(address));
  }
  await press(G, 'unfreeze'); await open();
  check(/kept since 2026-12-01/.test(await dialog()), 'unfreeze says what stops being kept');
  await page.keyboard.press('Escape'); check(await closed(), 'Escape closes');

  // ---- the terms: those read are those acknowledged ----
  node.api['/api/hold/collection/terms'] = ({ json }) => json({ license_class: 'yellow', terms_sha256: 'sha256:t', texts: [{ member: 'LICENSE-TERMS', text: 'TERMS <b>of</b> use' }] });
  await press(G, 'acknowledge license'); await open();
  check((await node.text('[data-terms]')) === 'TERMS <b>of</b> use', 'the terms are shown as text');
  await press('[role=dialog]', 'I acknowledge');
  check(await toast('acknowledged') && JSON.stringify(sent('/api/hold/collection/ack')) === '[{"collection":"gutenberg","terms_sha256":"sha256:t"}]', 'and acknowledged by the hash of what was shown', sent('/api/hold/collection/ack'));

  // ---- remove ----
  await press(G, 'remove…'); await open();
  check(/It holds 4\.020\.578 documents/.test(await dialog()) && await page.evaluate(() => document.querySelector('[name=rm_mode]:checked').value) === 'retire', 'a removal says what is held, and retires by default');
  await go(); check(await toast('does not match') && !sent('/api/hold/collection/remove').length, 'the name is typed first');
  await page.type('#rm_confirm', 'gutenberg'); await go();
  check(await toast('gutenberg.toml.retired') && JSON.stringify(sent('/api/hold/collection/remove')) === '[{"collection":"gutenberg","mode":"retire"}]', 'then it is retired');

  // ---- grow ----
  node.api['/api/hold/collection/grow/plan'] = ({ json }) => json({ plan: { files_pending: 12, files_total: 20, files_adoptable: 3, bytes_adoptable: 1e9, bytes_pending: 2e9, bytes_total: 5e9, eta_seconds: 7200, license_state: 'not_required' }, cli: 'louise hold collection grow …' });
  await press(G, 'grow profile'); await open();
  check(await page.evaluate(() => { const b = document.querySelector('[data-grow-group=hold] input'); return b.checked && b.disabled; }), 'what is held is checked and greyed');
  await press('[data-grow-group=hold]', 'IT'); await press('[data-grow-group=extras]', 'epub');
  await press('[role=dialog]', 'Preview');
  check(await until(() => /12 pending/.test(document.getElementById('grow_result').textContent)), 'a growth is planned first');
  check(JSON.stringify(sent('/api/hold/collection/grow/plan')) === '[{"collection":"gutenberg","profile":"en,it"}]', 'of what is held and what was checked', sent('/api/hold/collection/grow/plan'));
  await press('[data-grow-group=hold]', 'DE');
  check(await until(() => !/12 pending/.test(document.getElementById('grow_result').textContent)), 'a plan of another choice is not shown for this one');
  await press('[data-grow-group=hold]', 'DE'); await press('[role=dialog]', 'Preview'); await until(() => /12 pending/.test(document.getElementById('grow_result').textContent));
  await press('[role=dialog]', 'Confirm and run');
  await closed();   // the box closes as the request leaves: its arrival is waited for
  for (const t0 = Date.now(); !sent('/api/hold/collection/grow/run').length && Date.now() - t0 < 6000;) await new Promise(r => setTimeout(r, 25));
  check(JSON.stringify(sent('/api/hold/collection/grow/run')) === '[{"collection":"gutenberg","profile":"en,it","extras":["epub"]}]', 'and run', sent('/api/hold/collection/grow/run'));
  // which held languages are embedded
  await press(G, 'grow profile'); await open(); let n = sent(FILE).length;
  await press('[data-grow-group=embed]', 'English'); await press('[role=dialog]', 'Save the embedded');
  check(await until(() => /Choose at least one language/.test(document.querySelector('[role=dialog]').textContent)), 'none embedded is no choice');
  await press('[data-grow-group=embed]', 'Italian'); await press('[role=dialog]', 'Save the embedded');
  check(await until(() => /en: not embedded here/.test(document.querySelector('[role=dialog]').textContent)) && /it: queued for the encoder — about 4\.020 documents/.test(await dialog()), 'what leaves and what is queued is said before saving', await dialog());
  await go(); await closed();
  check(sent(FILE).length === n + 1 && JSON.stringify(sent(FILE).at(-1).set) === '{"embed_slices":["it"]}', 'then written', sent(FILE).at(-1));

  // ---- take, create, annotate ----
  let state = 0;
  node.api['/api/encoders/suggest'] = ({ json }) => json({ resolved: true, note: 'nemotron' });
  node.api['/api/share/fetch'] = ({ json }) => json({ id: 7, cli: 'louise share fetch …', missing: null });
  node.api['/api/jobs/7'] = ({ json }) => json(state++ ? { id: 7, state: 'done', result: { name: 'met', from: 'a peer', note: '' } } : { id: 7, state: 'queued', waiting: 'waits for the round' });
  await press('[data-offer]', 'take…'); await open();
  check(await page.evaluate(() => document.querySelectorAll('[role=dialog] input, [role=dialog] select').length) === 1, 'a take asks for a name alone (RULE 2)');
  check(await until(() => /ready\. nemotron/.test(document.getElementById('tk_plan').textContent)), 'and says what the node decided');
  await press('[role=dialog]', 'Take');
  check(await until(() => /Held as met/.test(document.getElementById('tk_result').textContent)), 'it is followed to its end');
  await page.keyboard.press('Escape'); await closed();
  node.api['/api/hold/collection/create'] = ({ json }) => json({ detail: 'no model there runs the encoder' }, 409);
  await press('#add', 'Create on this node');
  check(await until(() => /no model there runs the encoder/.test(document.getElementById('nc_result').textContent)), 'a creation refused says why');
  check(JSON.stringify(sent('/api/hold/collection/create')) === '[{"plugin":"gutenberg","name":null}]', 'the source and no name', sent('/api/hold/collection/create'));
  await node.choose('#nc_plugin', 'annotations');
  check(await until(() => !!document.getElementById('na_claims')), 'annotations ask for their claims');

  // ---- the Archive ----
  node.api['/api/hold/collection/state'] = ({ body, json }) => json(body.state === 'boxed' ? { title: 'Box Old laws', lines: ['deletes its indexes'], go: 'Box it', refusal: 'no archive root is named' }
    : body.apply ? { says: 'old is ready again' } : { title: 'Unshelf Old laws', lines: ['it is searched again'], go: 'Unshelf it', refusal: null });
  await node.visit('/app/archive', '[data-collection=old]');
  check(/moved 1 of 2 GB/.test(await node.text('main')) && /its folder to move/.test(await node.text('main')), 'the Archive says what the worker owes');
  await node.click('[data-act=box]'); await open();
  check(/no archive root/.test(await dialog()) && await page.evaluate(() => !document.getElementById('confirm-go')), 'a refused change leaves no button to go on');
  await page.keyboard.press('Escape'); await closed();
  await node.click('[data-act=unshelf]'); await open(); await go();
  check(await toast('old is ready again') && sent('/api/hold/collection/state').filter(b => b.apply).length === 1, 'a change is applied once, when confirmed', sent('/api/hold/collection/state'));
  await node.end();
})().catch(e => { console.error(e); process.exit(2); });
