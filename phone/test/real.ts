/** The app's own logic on the app itself (tests/test_phone.py): node real.ts ADDRESS TOKEN */
import assert from 'node:assert/strict';
import { Choices } from '../src/choices.ts';
import { Company } from '../src/company.ts';
import { Guide } from '../src/guide.ts';
import { Node, Refused, type Fetch } from '../src/node.ts';
import { Reading } from '../src/reading.ts';
import { RATE, Recording } from '../src/recording.ts';
import { Session } from '../src/session.ts';
import { Way } from '../src/way.ts';

const [address, token] = process.argv.slice(2) as [string, string];
const ask: Fetch = (url, init) => fetch(url, init);
assert.equal((await new Node(address, '', ask).me()).login_required, true);
await assert.rejects(new Node(address, 'wrong', ask).options(), (e: unknown) => e instanceof Refused && e.status === 401);
const node = new Node(address, token, ask);
const me = await node.me();
assert.equal(me.login_required, false); assert.ok(me.title);
assert.ok(Array.isArray((await node.options()).collections));
await node.listening();

const r = new Recording();
r.add(Int16Array.from({ length: RATE }, (_, i) => 9000 * Math.sin(i / 5)).buffer, RATE, 1);
const said = await node.transcribe(r.wav());
assert.equal(said, 'who hunts the whale');
// the same question while guided: the words, and whose voice it was
const company = new Company({ read: () => null, write: () => {} }, me.name);
const heard = await node.heard(r.wav());
assert.deepEqual([heard.addressed, heard.command, heard.text, heard.speaker], [true, null, 'who hunts the whale', 'heike']);
company.heard(heard);
assert.deepEqual(company.shown.get().others.map(o => [o.name, o.how]), [['Heike', 'heard']]);
// the reader's own voice: what the node takes, and why a recording is not taken
const voice = await node.voiceprint();
assert.deepEqual([voice.available, voice.account, voice.enrolled], [true, true, false]);
const { text, sha256 } = voice.consents!.de!;
assert.ok(text && voice.sentences!.de!.length === 5 && voice.clip_seconds![0] === 4);
await assert.rejects(node.enrol([r.wav(), r.wav(), r.wav()], sha256), (e: unknown) => e instanceof Refused && e.status === 422 && e.clip === 1);
await node.forgetVoice();
// somebody with no account: their own consent, and their name
assert.deepEqual(voice.companions, []);
const own = voice.companion_consents!.de!;
assert.notEqual(own.sha256, sha256);
await assert.rejects(node.enrol([r.wav(), r.wav(), r.wav()], sha256, 'Jürgen'), /consent/);
await assert.rejects(node.enrol([r.wav(), r.wav(), r.wav()], own.sha256, 'Ada'), /your own name/);
await assert.rejects(node.enrol([r.wav(), r.wav(), r.wav()], own.sha256, 'Jürgen'), (e: unknown) => e instanceof Refused && e.status === 422 && e.clip === 1);
await node.forgetVoice('0123456789abcdef');

const played: number[] = [];
let quiet = () => {};
const silence = new Promise<void>(done => { quiet = done; });
const reading = new Reading(node, async s => { played.push(s.byteLength); }, s => { assert.equal(s.failed, undefined); if (!s.speaking) quiet(); });
let near = '';
// the choices as the app sends them: the node takes every word of them
const choices = new Choices({ read: () => null, write() {} }, 'de-DE');
choices.offered(await node.options());
const session = new Session(node, reading, async stop => {
  const got = await node.places({ latitude: 48.1373, longitude: 11.5755, accuracy: 5, heading: 0, lang: 'de-DE' }, stop);
  return near = got.said ?? '';
}, choices);
await session.ask(said, { spoken: true });
const s = session.shown.get();
assert.equal(s.phase, 'done', s.notice);
assert.equal(near, 'I am at Marienplatz, Altstadt, München. Around me, the nearest and best known first: Marienplatz (0 m); Frauenkirche (230 m, to the left).');
assert.equal(s.near, near);
assert.deepEqual(s.hits.map(h => h.place), [1, 2]);
assert.equal(s.answer, 'Captain Ahab hunts the white whale [1]. He dies in the attempt at the end [2].');
await silence;
assert.equal(played.length, 2);
assert.equal(session.follows, true);
await session.ask('and who tells it');
assert.equal(session.shown.get().phase, 'done', session.shown.get().notice);
// the streets under a car's map: this node holds none, and says so
const ground = await node.streets({ latitude: 48.1373, longitude: 11.5755, radius_m: 1000 }, new AbortController().signal);
assert.deepEqual([ground.main, ground.credit, /holds no street map/.test(ground.why ?? '')], [[], '© OpenStreetMap', true]);
// the voices to choose from, and one it does not have
assert.equal((await node.voices()).account?.name, 'ada');
await assert.rejects(node.chooseVoice('no-such'), (e: unknown) => e instanceof Refused && [400, 403].includes(e.status));
// where to: the place is found by its name; this node holds no roads, and says so; a name it does not know
const goes: object[] = [], way = new Way({ route: (from, to, stop) => node.route(from, to, 'de-DE-u-mu-celsius', stop), answered: a => { goes.push(a); } });
for (const to of ['Frauenkirche', 'Atlantis']) {
  way.to([to]);
  way.at({ latitude: 48.1373, longitude: 11.5755, accuracy: 5, altitude: null, speed: 0, at: Date.now() });
  for (const t0 = Date.now(), n = goes.length; goes.length === n && Date.now() - t0 < 10_000;) await new Promise(r => setTimeout(r, 20));
}
assert.deepEqual(goes[1], { unknown: 'Atlantis' }); assert.match((goes[0] as { why: string }).why, /road/);
// the guide: the place beside, told of in the reader's language; nothing where no source speaks of it
const told = new Map<string, { level: 1 | 2; at: number }>();
const guide = new Guide({ around: (p, stop) => node.places({ ...p, lang: 'de-DE', limit: 40 }, stop), tell: t => session.tell(t, 'de'), stop: () => session.stop(),
  busy: () => reading.speaking, memory: { of: k => told.get(k) ?? null, before: () => '', set: (k, level, at) => { told.set(k, { level, at }); } } });
guide.set(true);
const here = () => guide.at({ latitude: 48.1373, longitude: 11.5755, accuracy: 5, altitude: null, speed: 0, at: Date.now() }, null);
for (const t0 = Date.now(); !told.size && Date.now() - t0 < 20_000; await new Promise(r => setTimeout(r, 50))) here();
assert.deepEqual([...told].map(([k, v]) => [k, v.level]), [['wikidata:Q4', 1]]);
assert.equal(session.shown.get().question, 'Frauenkirche · 230 m');
guide.set(false);
session.forget();
assert.equal(session.follows, false);
console.log('ALL PASSED');
