// The React Ask page in another language (gui/src/ask/translator.ts): the order
// of reading, the reader first, what is missed said.  node gui_translation.js DIR GUI
const { start } = require('./gui_node');
(async () => {
  const n = await start({ dir: process.argv[2], gui: process.argv[3] });
  const { page, check, until, text, click, write } = n;
  const HITS = n.read('search.json').lists.flatMap(l => l.hits).sort((a, b) => a.place - b.place);
  const ANSWER = 'The answer cites [1].';
  const asked = []; let delay = 60, miss = () => false, answerAs = t => 'XX ' + t;
  n.api['/api/ask/translate/stream'] = async ({ body, req }) => {
    asked.push(body);
    await n.sleep(delay);
    const lines = body.items.map(i => miss(i.text) ? { id: i.id, missed: true } : { id: i.id, text: i.text === ANSWER ? answerAs(i.text) : 'XX ' + i.text });
    try { await req.respond({ status: 200, contentType: 'application/x-ndjson', body: lines.map(l => JSON.stringify(l)).join('\n') + '\n{"done":true}\n' }); } catch (e) { /* given way */ }
  };
  const document_ = n.read('document.json');
  n.api['/api/ask/document/screen'] = ({ u, json }) => {
    const h = HITS.find(x => x.chunk_id === u.searchParams.get('hl'));
    json({ lang: h.lang, texts: [h.text] });
  };
  await n.visit();
  n.finds(); n.answers(ANSWER);
  await write('whales'); await click('#ask-btn');
  check(await until(() => /cites \[1\]/.test(document.getElementById('answer').textContent) && document.getElementById('ask-btn').textContent === 'Ask'), 'the question is answered');
  check(asked.length === 0, 'nothing is translated in the results\' own language');

  await n.h.select('#lang', 'fr');
  check(await until(() => document.getElementById('answer').textContent.startsWith('XX The answer') && !!document.querySelector('#answer a.cite')), 'the answer, its citations kept');
  check(asked[0].lang === 'fr' && asked[0].items.length === 1 && asked[0].items[0].text === ANSWER, 'and it is asked first, alone', asked[0].items);
  check(await until(k => [...document.querySelectorAll('.doc-title')].every(t => t.textContent.startsWith('XX ')) && document.querySelectorAll('.translated-from').length === k, HITS.length, 15000),
        'then every entry', await page.evaluate(() => [...document.querySelectorAll('.hit')].map(h => h.querySelector('.doc-title').textContent.slice(0, 12) + '|' + !!h.querySelector('.translated-from'))));
  await n.sleep(1500);
  const sent = asked.flatMap(b => b.items.map(i => i.text)), at = t => sent.indexOf(t);
  const long = HITS.filter(h => h.text.length > 1500);
  const head = h => sent.findIndex(t => t !== h.text && h.text.startsWith(t) && t.length > 40);
  check(long.length > 5 && long.every(h => head(h) > 0), 'a long passage is sent as its clamp shows it', long.map(head));
  check(Math.max(...long.map(head)) < Math.min(...long.map(h => at(h.text)).filter(i => i >= 0)), 'what is seen comes before what is behind it');
  check(new Set(sent).size === sent.length, 'no text is asked twice', sent.length - new Set(sent).size);
  check(await until(() => !document.querySelector('.snip .tr:nth-child(2)')), 'the whole passage\'s translation replaces its parts');
  check((await page.evaluate(() => document.querySelector('.doc-title').title)).startsWith('published as: Title 1'), 'the published title is a hover away');
  check((await text('#hits .hit .drawer')).includes(HITS[0].text.slice(0, 60)) && !(await text('#hits .hit .drawer')).includes('XX '), 'the original stays in the drawer');

  // the reader: its screen first, whatever the page was having translated; the view does not move
  delay = 500; n.finds(); n.answers('Another.');
  await n.h.select('#lang', 'original');
  check((await text('.doc-title')) === 'Title 1' && (await text('#answer')) === ANSWER, 'back to the originals');
  await n.h.select('#lang', 'es'); await n.sleep(150);
  delay = 60;
  const from = asked.length;
  await page.evaluate(() => document.querySelectorAll('.doc-title')[1].click());
  await until(() => document.querySelectorAll('#reader .reader-chunk').length > 5);
  for (let i = 0; i < 60 && asked.length === from; i++) await n.sleep(25);
  const chunk = document_.chunks.map(c => c.text), firstAsk = asked[from].items.map(i => i.text);
  check(firstAsk.some(t => chunk.includes(t)) && firstAsk.every(t => chunk.includes(t) || !HITS.some(h => h.text.startsWith(t))), 'an open document takes the model at once', firstAsk.map(t => t.slice(0, 20)));
  check(await until(() => document.querySelector('#reader .hl').textContent.startsWith('XX ')), 'its passage is translated');
  const still = await page.evaluate(async () => {
    const y = () => document.querySelector('#reader .hl').getBoundingClientRect().top, a = y();
    await new Promise(r => setTimeout(r, 1200)); return [a, y()];
  });
  check(Math.abs(still[0] - still[1]) < 3, 'the text being read does not move while what is above it changes', still);
  const inReader = new Set(asked.slice(from).flatMap(b => b.items.map(i => i.text)).filter(t => chunk.includes(t)));
  check(inReader.size < chunk.length, 'a window of the document, never the whole', [inReader.size, chunk.length]);
  check(/translated from it as you read/.test(await text('#reader-lang')), 'said', await text('#reader-lang'));
  await page.keyboard.press('Escape');

  // what cannot be translated is said
  miss = t => t === 'Title 2'; answerAs = () => 'the citation is lost';
  await n.h.select('#lang', 'pt');
  check(await until(() => /1 item\(s\) could not be translated.*the answer kept its original language/.test((document.getElementById('lang-note') || {}).textContent || ''), null, 20000), 'a miss is said', await text('#lang-note'));
  check((await text('#answer')) === ANSWER, 'an answer whose citations moved keeps its language');
  n.api['/api/ask/translate/stream'] = ({ json }) => json({ detail: 'no translator' }, 503);
  await n.h.select('#lang', 'de');
  check(await until(() => /translation into de unavailable — showing the originals/.test((document.getElementById('lang-note') || {}).textContent || '')), 'so is a translator that does not answer');
  await n.end();
})().catch(e => { console.error(e); process.exit(2); });
