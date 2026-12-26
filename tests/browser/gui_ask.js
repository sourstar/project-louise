// The React Ask page (gui/src/ask): a question searched, answered, followed up,
// aborted, dropped, picked up after a reload, saved.  node gui_ask.js DIR GUI
const { start } = require('./gui_node');
(async () => {
  const n = await start({ dir: process.argv[2], gui: process.argv[3] });
  const { page, check, until, text, click, write } = n;
  const shown = () => until(() => document.querySelectorAll('#hits .hit').length > 0);
  const HITS = n.read('search.json').lists.flatMap(l => l.hits).sort((a, b) => a.place - b.place);

  check(await n.visit(), 'the page opens');
  check(await page.evaluate(() => document.title.startsWith('Ask — ')), 'its title is the node\'s', await page.evaluate(() => document.title));

  // 1. the connection drops while the node says the question is stuck: said, and picked up where it stopped
  n.scripts.search.push([
    [['status', { state: 'running' }], ['stuck', { where: 'rerank', quiet_s: 61 }, 1]],
    [['status', { state: 'running' }], ['moving', {}, 2], ['result', { result: n.read('search.json'), search_id: 'sid' }, 3], ['end', { state: 'done' }, 4]]]);
  n.answers('The **whale** rose [1], says [reference][2] and [77].\nA line. <img src=x onerror=boom()>\n\n',
            '# Head\n\n[1]: listed\n\n`[1]` [a page](https://example.org/x) [bad](javascript:alert(1)) ![pic](https://example.org/p.png)');
  await write('whales');
  await page.evaluate(() => { window.__said = []; new MutationObserver(() => { const r = document.getElementById('relay-note'); if (r) __said.push(r.textContent); })
    .observe(document.body, { childList: true, subtree: true, characterData: true }); });
  await click('#ask-btn');
  check(await until(() => document.getElementById('ask-btn').textContent === 'Abort'), 'Ask is Abort while the question runs');
  check(await shown(), 'the results are shown');
  const said = await page.evaluate(() => __said);
  check(said.some(t => /connection to the node lost/.test(t)), 'a lost connection is said', [...new Set(said)]);
  const heard = n.calls.filter(c => /search1\/events/.test(c.path)).map(c => c.query.after || null);
  check(heard.length === 2 && heard[0] === null && heard[1] === '1', 'the second connection names the last event', heard);
  check(await until(() => document.getElementById('ask-btn').textContent === 'Ask'), 'the question ends');
  const s = n.posts('search')[0], a = n.posts('answer')[0];
  check(s.search.query === 'whales' && s.search.collections === null && s.search.kind === 'auto' && !s.search.history.length && s.search.limit === 10,
        'the search as asked: every collection, both kinds, no conversation', s.search);
  check(a.answer.search_id === 'sid' && a.answer.messages.length === 1 && a.answer.messages[0].content === 'whales', 'the answer is written from that search', a.answer);
  check((await page.evaluate(() => [...document.querySelectorAll('#hits .rank')].map(r => r.textContent).join(''))) === HITS.map((_, i) => `[${i + 1}]`).join(''),
        'the entries stand in the one order');

  // 2. the answer, formatted, and nothing of it becomes HTML of its own
  const md = await page.evaluate(() => { const x = document.getElementById('answer'); return {
    strong: !!x.querySelector('strong'), img: x.querySelectorAll('img').length, cites: [...x.querySelectorAll('a.cite')].map(c => c.textContent),
    links: [...x.querySelectorAll('a:not(.cite)')].map(l => l.getAttribute('href')), code: x.querySelector('code').textContent, h: !!x.querySelector('h3'), br: !!x.querySelector('br'), text: x.textContent } });
  check(md.strong && md.h && md.br && md.code === '[1]', 'the answer is formatted', md);
  check(md.img === 0 && md.text.includes('<img src=x') && md.links.length === 1 && md.links[0] === 'https://example.org/x', 'no HTML, picture or script address of the model\'s', md);
  check(md.cites.join() === '[1],[2],[1]' && !md.text.includes('[reference]') && md.text.includes('[77]'), 'a [n] that is a source opens it, any other is text', md.cites);

  // 3. a citation opens the document at the passage; Esc closes it
  await click('#answer a.cite');
  check(await until(() => document.querySelectorAll('#reader .reader-chunk').length > 1), 'a citation opens the reader');
  const doc = n.calls.find(c => c.path === '/api/ask/document');
  check(doc.query.collection === HITS[0].collection && doc.query.id === HITS[0].uid && doc.query.hl === HITS[0].chunk_id, 'at the entry\'s passage', doc.query);
  check(await page.evaluate(() => { const b = document.querySelector('#reader .hl').getBoundingClientRect(); return b.top >= 0 && b.top < innerHeight; }), 'which is in view');
  check(/\/app\/read\/[^/]+\/\d+\?hl=/.test(await page.evaluate(() => document.getElementById('reader-tab').getAttribute('href'))), 'and has a page of its own');
  await page.keyboard.press('Escape');
  check(await until(() => !document.getElementById('reader')), 'Esc closes it');

  // 4. what a result says of itself (05 §5.3)
  const first = await text('#hits .hit'), report = await text('#report');
  for (const w of ['fiction', '1851', 'catalogue match: moved up from #3', 'fts:en', 'source ↗', 'Chapter one', 'also in:', 'Moby Dick, deutsch',
                   'may not apply', 'at the source ↗', 'described by a-model', '91 %', 'found by both', 'A Museum · last updated 2026-01-01', 'full resolution ↓',
                   'found by this picture', 'provenance', 'cos 0.9991']) check(first.includes(w), `an entry says: ${w}`, first.includes(w) ? undefined : first);
  for (const w of ['left out of this search', 'terms not acknowledged', 'no meaning search (vectors)', 'not reranked', 'total 1 ms', 'fan-out: 2 main languages',
                   'only: de', 'facts only, by the question: 2 works of fiction left out', 'limit']) check(report.includes(w), `the report says: ${w}`, report.includes(w) ? undefined : report);
  check(!report.includes('[object'), 'and nothing it cannot put in words');
  check((await text('#results')).includes('reached from') && (await text('.cat-title')) === 'A catalogue title', 'the facts and the catalogue\'s titles');

  // 5. follow up: with the conversation, and the suggestions searched ahead; a pick uses its search
  await page.evaluate(() => { document.querySelector('details.settings').open = true; });
  await click('#followups-on');
  n.api['/api/ask/suggest'] = ({ json }) => json({ suggestions: ['Which law?', 'And his ship?'], node: 1 });
  n.finds(); n.answers('A second answer.');
  await write('and his brother?');
  await click('#follow-btn');
  check(await until(() => document.querySelectorAll('.followup').length === 2), 'the suggestions are shown');
  const s2 = n.posts('search')[1];
  check(s2.search.history.length === 2 && s2.search.history[1].role === 'assistant', 'a follow-up is searched with the conversation', s2.search.history);
  check(n.posts('answer')[1].answer.messages.length === 3, 'and answered with it');
  check(/^the first asked by the node/.test(await text('.followups-by')), 'who asks them is said');
  await n.sleep(200);
  check(n.posts('ahead').map(b => b.search.query).join('|') === 'Which law?|And his ship?', 'each is searched ahead');
  n.finds(); n.answers('Third.');
  await click('.followup:last-child');
  check(await until(() => document.getElementById('answer').textContent.startsWith('Third.')), 'a suggestion picked is asked');
  const s3 = n.posts('search')[2];
  check(s3.search.query === 'And his ship?' && s3.reuse === 'ahead6' && !s3.search.history.length && (await page.evaluate(() => document.getElementById('q').value)) === 'And his ship?',
        'with the search made ahead of it', { reuse: s3.reuse, jobs: Object.keys(n.jobs) });
  await until(() => document.querySelectorAll('.followup').length === 2); await n.sleep(200);

  // 6. abort: cancelled on the node, the words written stay
  n.finds(); n.scripts.answer.push([[['delta', { text: 'Half an ans' }, 1]], []]);
  await write('stop me'); await click('#ask-btn');
  check(await until(() => /Half an ans/.test(document.getElementById('answer').textContent)), 'an answer is being written');
  await click('#ask-btn');
  check(await until(() => !!document.getElementById('aborted-answer')), 'aborted is said, its words kept', await text('#answer-pane'));
  const gone = n.calls.filter(c => c.method === 'DELETE').map(c => c.path.split('/').pop());
  check(gone.some(id => id.startsWith('answer')), 'and cancelled on the node', gone);
  check(await page.evaluate(() => document.activeElement.id === 'q' && !document.getElementById('follow-btn')), 'the cursor is in the box; the conversation was forgotten by Ask');

  // 7. a question the node drops: said, and run again
  n.scripts.search.push([[['end', { state: 'dropped', reason: 'nobody listened to it for 120 s' }, 1]]]);
  await write('dropped'); await click('#ask-btn');
  check(await until(() => /the search was dropped: nobody listened to it for 120 s/.test(document.body.textContent)), 'a dropped question is said');
  n.finds(); n.answers('It runs [1].');
  await click('#relay-note button');
  check(await until(() => /It runs/.test(document.getElementById('answer').textContent) && document.getElementById('ask-btn').textContent === 'Ask'
                          && !document.getElementById('relay-note')), 'Run again runs it');

  // 8. the PDF: what the reader sees
  let sent = null;
  n.api['/api/ask/pdf'] = ({ body, req }) => { sent = body; req.respond({ status: 200, contentType: 'application/pdf', body: '%PDF' }); };
  await click('#save-pdf');
  for (let i = 0; i < 100 && !sent; i++) await n.sleep(30);
  check(sent && sent.question === 'dropped' && sent.answer === 'It runs [1].' && sent.paper === 'a4' && sent.references.length === HITS.length
        && sent.references[0].n === 1 && sent.references[0].plates.some(p => p.kind === 'img' && p.hash && p.collection),
        'the PDF is asked with the answer and every reference', sent && { ...sent, references: sent.references.length, plates: sent.references[0].plates });
  require('fs').writeFileSync(process.argv[2] + '/pdf_body.json', JSON.stringify(sent));

  // 9. a reload brings the question back; one the node no longer holds is said
  await page.reload();
  check(await until(() => /It runs/.test((document.getElementById('answer') || {}).textContent || '') && document.querySelectorAll('#hits .hit').length > 0
                          && document.getElementById('q').value === 'dropped'), 'a reload brings the question, its results and its answer');
  check(await page.evaluate(() => !document.getElementById('relay-note')), 'with no notice');
  await page.evaluate(() => sessionStorage.setItem('ask.job', JSON.stringify({ q: 'x', search: { id: 'gone', ended: false } })));
  await page.reload();
  check(await until(() => /no longer holds it/.test(document.body.textContent)), 'a question the node lost is said');

  // 10. the choices are kept, as what is off
  await click('#scope-chips .chip'); await click('input[value=search]'); await click('input[value=speed]');
  await page.reload(); await until(() => !!document.querySelector('#q'));
  const kept = await page.evaluate(() => ({ off: !document.querySelector('#scope-chips .chip').classList.contains('on'),
    how: document.querySelector('input[value=search]').checked, speed: document.querySelector('input[value=speed]').checked }));
  check(kept.off && kept.how && kept.speed, 'the scope and the choices are kept', kept);
  n.finds();
  const before = n.posts('answer').length;
  await write('only passages'); await page.keyboard.press('Control+Enter');
  check(await shown() && await until(() => document.getElementById('ask-btn').textContent === 'Ask'), 'Ctrl+Enter asks');
  const s4 = n.posts('search').pop().search;
  check(s4.speed && s4.quick && Array.isArray(s4.collections) && n.posts('answer').length === before, 'Search only writes no answer; the scope is sent', s4);

  // text, images or both: above Quality / Speed, sent with the search, kept
  const where = await page.evaluate(() => ['search_in', 'speed'].map(n => { const b = document.querySelector(`input[name=${n}]`).closest('.seg').getBoundingClientRect(); return [b.left, b.right, b.top, b.bottom]; }));
  check(where[0][3] <= where[1][2] + 0.5 && Math.abs(where[0][0] - where[1][0]) < 1 && Math.abs(where[0][1] - where[1][1]) < 1, 'Text / Images / Both is above Quality / Speed, as wide', where);
  check(s4.search_in === 'text', 'Text by default');
  await click('input[value=images]'); await click('input[value=summary]');
  await page.reload(); await until(() => !!document.querySelector('#q'));
  n.finds(); n.answers('Pictures.');
  await write('a ship'); await click('#ask-btn');
  check(await until(() => /Pictures/.test(document.getElementById('answer').textContent)), 'a search of the images is answered');
  check(n.posts('search').pop().search.search_in === 'images' && n.posts('answer').pop().answer.search_in === 'images', 'the choice is kept, and sent with both');

  // 11. a phone: nothing wider than its screen; no switch where no collection has pictures
  await n.h.resize(360, 780); await n.sleep(200);
  const wide = await page.evaluate(() => [...document.querySelectorAll('main *')].filter(e => { const b = e.getBoundingClientRect(); return b.width && b.right > innerWidth + 1; }).map(e => e.className || e.tagName).slice(0, 5));
  check(!wide.length, 'nothing is wider than a phone', wide);
  const options = n.read('options.json');
  n.api['/api/ask/options'] = ({ json }) => json({ ...options, image_search: false });
  await page.reload(); await until(() => !!document.querySelector('#q'));
  n.finds(); n.answers('Text again.');
  await write('a ship'); await click('#ask-btn');
  await until(() => /Text again/.test(document.getElementById('answer').textContent));
  check(await page.evaluate(() => !document.querySelector('input[name=search_in]')) && n.posts('search').pop().search.search_in === 'text', 'without pictures there is no switch, and the text is searched');
  await n.end();
})().catch(e => { console.error(e); process.exit(2); });
