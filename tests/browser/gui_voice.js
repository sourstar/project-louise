// The voice on the React Ask page: app/static/voice.js and voiceprint.js find
// the elements they need, and what they do to them survives the page's own
// drawing.  node gui_voice.js DIR GUI
const { start } = require('./gui_node');
(async () => {
  const n = await start({ dir: process.argv[2], gui: process.argv[3] });
  const { page, check, until, click, write } = n;
  const options = n.read('options.json');
  options.voice = { input: { available: true }, output: { available: true } }; options.speaker_offered = true;
  n.api['/api/ask/options'] = ({ json }) => json(options);
  n.api['/api/ask/voices'] = ({ json }) => json({ voices: [{ name: 'A', voice: 'a', language: 'en' }, { name: 'B', voice: 'b', language: 'it' }], default: 'a',
                                                  account: { name: 'ada', voice: null, phrases: null, wake_name: null } });
  n.api['/api/ask/voice'] = ({ json }) => json({});
  n.api['/api/ask/voice/fillers'] = ({ json }) => json({ lang: 'en', voice: 'a', ready: [] });
  n.api['/api/ask/voice/name'] = ({ json }) => json({ wake_name: 'Louise', forms: ['louise'], mine: false });
  n.api['/api/ask/voiceprint'] = ({ json }) => json({
    available: true, account: true, enrolled: false, clips: [3, 5], clip_seconds: [4, 15], speech_seconds: 20, consent: 'I agree to it.', consent_sha256: 'sha',
    consents: { en: { text: 'I agree to it.', sha256: 'sha' } }, sentences: { en: ['s1', 's2', 's3', 's4', 's5'] } });
  const silence = Buffer.alloc(44 + 32000);
  silence.write('RIFF', 0); silence.writeUInt32LE(36 + 32000, 4); silence.write('WAVEfmt ', 8); silence.writeUInt32LE(16, 16); silence.writeUInt16LE(1, 20);
  silence.writeUInt16LE(1, 22); silence.writeUInt32LE(16000, 24); silence.writeUInt32LE(32000, 28); silence.writeUInt16LE(2, 32); silence.writeUInt16LE(16, 34);
  silence.write('data', 36); silence.writeUInt32LE(32000, 40);
  n.api['/v1/audio/speech'] = ({ req }) => req.respond({ status: 200, contentType: 'audio/wav', body: silence });
  for (const quiet of ['/api/ask/voice/report', '/api/ask/voice/timeline', '/api/ask/voice/fillers/used']) n.api[quiet] = ({ json }) => json({});

  // the browser opens a microphone only to a secure page, which localhost is
  await page.goto('http://localhost/app/ask');
  check(await until(() => !!document.querySelector('#mic') && !document.getElementById('mic').hidden), 'the microphone is shown');
  check(await until(() => !document.getElementById('voice-choice').hidden && document.getElementById('voice-pick').options.length === 2), 'the voices are offered');
  check(await until(() => !document.getElementById('voiceprint-choice').hidden), 'and the voiceprint');
  check(await page.evaluate(() => document.getElementById('speak').hidden), 'the speaker waits for an answer');

  n.finds(); n.answers('The whale rose beside the ship [1]. ', 'The men were silent [2].');
  await write('whales'); await click('#ask-btn');
  check(await until(() => document.getElementById('ask-btn').textContent === 'Ask' && !document.getElementById('speak').hidden), 'the speaker is shown with the answer');
  await click('#speak');
  check(await until(() => document.getElementById('speak').getAttribute('aria-pressed') === 'true'), 'it reads');
  for (let i = 0; i < 160 && n.calls.filter(c => c.path === '/v1/audio/speech').length < 2; i++) await n.sleep(25);
  const said = n.calls.filter(c => c.path === '/v1/audio/speech').map(c => c.body.input).join(' ');
  check(/The whale rose/.test(said) && /men were silent/.test(said), 'the answer\'s sentences, in order', said);
  check(await page.evaluate(() => { const l = document.querySelector('#speak .speak-label'); return !!l && l.textContent !== 'read aloud'; }), 'and its label says so');

  // the page draws itself again: what the voice filled and showed stays
  await click('input[value=speed]'); await n.h.select('#lang', 'original'); await n.sleep(100);
  check(await page.evaluate(() => !document.getElementById('mic').hidden && !document.getElementById('voice-choice').hidden
    && document.getElementById('voice-pick').options.length === 2 && !document.getElementById('voiceprint-choice').hidden), 'nothing the voice did is undone');
  await page.evaluate(() => { document.querySelector('details.settings').open = true; });
  await click('#voiceprint-setup');
  check(await until(() => !document.querySelector('.vp-step[data-step=consent]').hidden && /I agree to it/.test(document.getElementById('voiceprint-consent').textContent)),
        'the voiceprint\'s steps open');
  await n.h.select('#voice-pick', 'b');
  for (let i = 0; i < 80 && !n.calls.some(c => c.path === '/api/ask/voice' && c.method === 'POST'); i++) await n.sleep(25);
  check(n.calls.some(c => c.path === '/api/ask/voice' && c.method === 'POST' && c.body.voice === 'b'), 'a voice chosen is kept with the account');

  // a spoken question is the page's own Ask (voice.js calls window.go)
  n.finds(); n.answers('Again.');
  await page.evaluate(() => { document.getElementById('q').value = 'spoken'; window.go(); });
  check(await until(() => /Again/.test(document.getElementById('answer').textContent)), 'the voice asks through the page');
  check(n.posts('search').pop().search.query === 'spoken', 'what it wrote in the box');
  await n.end();
})().catch(e => { console.error(e); process.exit(2); });
