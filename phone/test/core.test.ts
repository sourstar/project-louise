import assert from 'node:assert/strict';
import { test } from 'node:test';
import { events, follow } from '../src/job.ts';
import { Node, type Answer, type Asked } from '../src/node.ts';
import { nodeOf } from '../src/pair.ts';
import { Guide, next, reach, tale, type Around, type Did, type Memory, type Near, type Tale } from '../src/guide.ts';
import { Company } from '../src/company.ts';
import { Guidance, inMaps } from '../src/guidance.ts';
import { said, Turns, type Turn } from '../src/turns.ts';
import { Voices } from '../src/voices.ts';
import { far, goal, wayTo } from '../src/goal.ts';
import { Way, type Route } from '../src/way.ts';
import { CarMap, draw, ground, named, offset, radius, joined, stretch, type Drawing, type Streets } from '../src/map.ts';
import { listeners, presence } from '../src/present.ts';
import { Session, speaks } from '../src/session.ts';
import { about, direction, heading, point, told, where } from '../src/place.ts';
import { Reading } from '../src/reading.ts';
import { RATE, Recording } from '../src/recording.ts';
import { Choices } from '../src/choices.ts';
import { Ear } from '../src/ear.ts';
import { cut } from '../src/sentences.ts';

const stream = (...parts: (string | Uint8Array)[]) => new ReadableStream<Uint8Array>({ start(c) { for (const p of parts) c.enqueue(typeof p === 'string' ? new TextEncoder().encode(p) : p); c.close(); } });
const ok = (over: Partial<Answer>): Answer => ({ ok: true, status: 200, json: async () => ({}), arrayBuffer: async () => new ArrayBuffer(4), body: null, ...over });

test('a link names a node by its address alone', () => {
  assert.equal(nodeOf('louise://connect?node=' + encodeURIComponent('http://192.168.1.5:8090')), 'http://192.168.1.5:8090');
  assert.equal(nodeOf('louise://connect?node=https%3A%2F%2Fnode.example%2F'), 'https://node.example');
  for (const bad of [null, 'louise://connect', 'louise://other?node=http://a', 'louise://connect?node=javascript:x', 'louise://connect?node=http%3A%2F%2Fme%3Akey%40evil.example',
    'louise://connect?node=http%3A%2F%2Fa%2Fpath', 'louise://connect?node=%E0%A4%A']) assert.equal(nodeOf(bad), null, String(bad));
});

test('events are read however the network cuts them, a letter in two included', async () => {
  const bytes = new TextEncoder().encode('retry: 2000\n\nevent: status\ndata: {}\n\n: keepalive\n\nid: 7\nevent: delta\ndata: {"text":"perché"}\n\n');
  const got = [];
  for await (const e of events(stream(...[...bytes].map(b => new Uint8Array([b]))))) got.push(e);
  assert.deepEqual(got, [{ id: 0, kind: 'status', data: {} }, { id: 7, kind: 'delta', data: { text: 'perché' } }]);
});

test('a lost connection is opened again from the last event heard, nothing said twice', async () => {
  const asked: string[] = [], parts = ['id: 1\nevent: delta\ndata: {"text":"a"}\n\n', 'id: 1\nevent: delta\ndata: {"text":"a"}\n\nid: 2\nevent: delta\ndata: {"text":"b"}\n\nid: 3\nevent: end\ndata: {"state":"done"}\n\n'];
  const node = new Node('http://n', 't', async (url: string) => { asked.push(url); return ok({ body: stream(parts[asked.length - 1]!) }); });
  const said: string[] = [];
  const end = await follow(node, 'j', { event: e => said.push((e.data as { text: string }).text), lost: () => said.push('lost'), back: () => said.push('back') }, new AbortController().signal, { quiet: 1000, retry: 1 });
  assert.deepEqual(said, ['a', 'lost', 'back', 'b']);
  assert.deepEqual(asked, ['http://n/api/ask/relay/j/events', 'http://n/api/ask/relay/j/events?after=1']);
  assert.equal(end.state, 'done');
});

test('a silent line is cut and opened again; a job the node lost is dropped', async () => {
  let n = 0;
  const node = new Node('http://n', '', async (_u: string, init: Asked) => (++n === 1
    ? ok({ body: new ReadableStream({ start(c) { init.signal!.addEventListener('abort', () => c.error(new Error('cut'))); } }) })
    : ok({ ok: false, status: 404, json: async () => ({ detail: 'no such job' }) })));
  const end = await follow(node, 'j', { event() {}, lost() {}, back() {} }, new AbortController().signal, { quiet: 20, retry: 1 });
  assert.equal(end.state, 'dropped'); assert.equal(n, 2);
});

test('an answer is cut at the end of its sentences, once each', () => {
  const text = 'La battaglia di Cannae fu vinta da Annibale [1]. Il gen. Varrone fuggì a Venosa con 3.5 legioni. Poi…\n\n- **Secondo punto** con parole a sufficienza.\n\n[2]\nFine del testo che si legge.';
  const whole = cut(text, 0, true).pieces;
  assert.deepEqual(whole, ['La battaglia di Cannae fu vinta da Annibale [1].', 'Il gen. Varrone fuggì a Venosa con 3.5 legioni.', 'Poi…', 'Secondo punto con parole a sufficienza.', '[2]', 'Fine del testo che si legge.'].filter(p => /\p{L}|\p{N}/u.test(p)));
  const grown: string[] = []; let at = 0;
  for (let n = 1; n <= text.length; n++) { const c = cut(text.slice(0, n), at, n === text.length); at = c.at; grown.push(...c.pieces); }
  assert.deepEqual(grown, whole);
});

test('a reading asks two ahead, plays in order, says which is last, and stops', async () => {
  const asked: string[] = [], played: number[] = [], says: object[] = [];
  const node = new Node('http://n', '', async (_u: string, i: Asked) => {
    asked.push(i.headers['Louise-Reading']!.split('/').slice(1).join('/'));
    const n = asked.length;
    return n === 2 ? ok({ ok: false, status: 400 }) : ok({ arrayBuffer: async () => new ArrayBuffer(n) });
  });
  await new Promise<void>(done => {
    const r = new Reading(node, async s => { played.push(s.byteLength); }, s => { says.push(s); if (!s.speaking) done(); });
    r.grew('The first sentence is long enough. The second'); r.grew('The first sentence is long enough. The second is long enough too. And the th');
    r.ended('The first sentence is long enough. The second is long enough too. And the third one ends the answer.');
  });
  assert.deepEqual(asked, ['0', '1', '2/last']); assert.deepEqual(played, [1, 3]);
  assert.deepEqual(says, [{ speaking: true }, { speaking: false }]);
});

const tone = (seconds: number, amp: number, rate = RATE, channels = 1) => Int16Array.from({ length: seconds * rate * channels }, (_, i) => amp * Math.sin(i / channels)).buffer;
test('a recording waits for the car, ends after a silence, and is the WAV the node takes', () => {
  const r = new Recording();
  assert.equal(r.add(tone(3, 0), RATE, 1), false); assert.equal(r.awake, false);
  assert.equal(r.add(tone(.5, 40), RATE, 1), false); assert.equal(r.awake, true); assert.equal(r.heard, false);
  assert.equal(r.add(tone(1, 9000), RATE, 1), false); assert.equal(r.heard, true);
  assert.equal(r.add(tone(1, 40), RATE, 1), false); assert.equal(r.add(tone(1, 40), RATE, 1), true);
  const v = new DataView(r.wav().buffer);
  assert.equal(v.getUint32(24, true), 16000); assert.equal(v.getUint32(40, true), 6.5 * 2 * RATE); assert.equal(v.byteLength, 44 + 13 * RATE);
  const other = new Recording(); other.add(tone(1, 9000, 48000, 2), 48000, 2); assert.equal(other.seconds, 1);
});

test('the tone that says speak is not the question', () => {
  const r = new Recording(undefined, undefined, 0.5);
  assert.equal(r.add(tone(2, 0), RATE, 1), false);
  r.add(tone(.3, 9000), RATE, 1); r.add(tone(.2, 9000), RATE, 1);
  assert.deepEqual([r.awake, r.heard, r.seconds], [true, false, 2]);
  r.add(tone(1, 40), RATE, 1); r.add(tone(1, 9000), RATE, 1); assert.deepEqual([r.heard, r.seconds], [true, 4]);
});

test('asked on a locked screen, it is said by tones, and the phone sleeps once it is answered', () => {
  const did: string[] = []; let now = 1000;
  const ear = new Ear({ tone: t => did.push(t), awake: on => did.push(on ? 'awake' : 'asleep'), now: () => now });
  ear.tone('failed'); ear.rest(false); assert.deepEqual(did, [], 'asked on the screen: nothing');
  ear.begin(); ear.rest(false); ear.tone('speak');
  now += 60_000; ear.rest(true); now += 4_000; ear.rest(false); assert.deepEqual(did, ['awake', 'speak'], 'between two steps');
  now += 2_000; ear.rest(false); ear.rest(false); ear.tone('failed'); assert.deepEqual(did, ['awake', 'speak', 'asleep']);
});

test('what is searched is chosen as on the web page, kept, and asked in its words', async () => {
  let file: unknown = { off: ['b', 'gone'], limit: 99, searchIn: 'images', lang: 'xx', mode: 'nonsense' };
  const kept = { read: () => file, write: (all: object) => { file = JSON.parse(JSON.stringify(all)); } };
  const offered = { collections: ['a', 'b', 'c'].map(name => ({ name, label: name.toUpperCase() })), annotations: [{ name: 'n', label: 'N' }], image_search: false,
    result_languages: [{ code: 'de', name: 'Deutsch' }, { code: 'it', name: 'Italiano' }], limits: { results: { default: 10, max: 50 }, rerank_depth: { default: 50, max: 300 } } } as never;
  const c = new Choices(kept, 'de-DE'); c.offered(offered);
  assert.deepEqual(c.search(false), { collections: ['a', 'c'], annotations: null, speed: false, search_in: 'text', limit: 10, rerank_depth: 50, all_languages: 'main', quick: false, mode: 'hybrid', show_in: null });
  assert.equal(c.says(), '2 of 3 collections · quality');
  c.flip('off', 'a'); assert.equal(c.says(), 'C · quality'); c.flip('off', 'c'); assert.equal(c.says(), 'C · quality', 'the last one stays');
  c.flip('annotationsOff', 'n'); c.choose({ speed: true, lang: 'it', how: 'search', languages: 'all' });
  assert.deepEqual(c.answer(false), { collections: ['c'], annotations: [], speed: true, search_in: 'text', limit: 10, rerank_depth: 50, all_languages: 'all', answer_lang: 'it', default_lang: 'de' });
  assert.deepEqual(c.answer(true), { collections: ['c'], annotations: [] }, 'the guide: the scope alone');
  const again = new Choices(kept, 'en'); again.offered(offered);
  assert.equal(again.says(), 'C · search only · speed · Italiano'); assert.equal(again.shown.get().languages, 'main');
  const jobs: string[] = [];
  const node = { startJob: async (b: { kind: string }) => { jobs.push(b.kind); return b.kind; }, cancelJob: async () => {},
    events: async () => new Response('id: 1\nevent: result\ndata: {"search_id":"s","result":{"lists":[]}}\n\nid: 2\nevent: end\ndata: {"state":"done"}\n\n').body! };
  const s = new Session(node as never, { grew() {}, ended() {}, stop() {} }, undefined, again);
  await s.ask('whale'); assert.deepEqual([jobs, s.shown.get().phase], [['search'], 'done']);
  await s.ask('whale', { spoken: true }); assert.deepEqual(jobs, ['search', 'search', 'answer'], 'said aloud, it is answered');
  again.choose({ off: ['a', 'b', 'c'] }); again.offered(offered); assert.deepEqual(again.shown.get().off, []);
});

test('the place and the compass in words', () => {
  const p = { latitude: 48.13743, longitude: -11.57549, accuracy: 4.6, altitude: 519.2, speed: 13.9, at: 0 };
  assert.equal(where(p), '48.13743° N, 11.57549° W');
  assert.equal(about(p, 15000), 'within 5 m · altitude 519 m · 50 km/h · 15 s ago');
  assert.equal(about({ ...p, accuracy: null, altitude: null, speed: null }, 0), '');
  assert.deepEqual([0, 359, 45, 180, 270, 348.74, 348.76].map(point), ['N', 'N', 'NE', 'S', 'W', 'NNW', 'N']);
  assert.equal(direction(heading({ trueHeading: 359.7, magHeading: 1, accuracy: 3 })), '0° N');
  assert.equal(heading({ trueHeading: -1, magHeading: 90, accuracy: 3 }).north, 'magnetic');
  const h = (accuracy: number, north: 'true' | 'magnetic' = 'true') => ({ degrees: 90, north, accuracy });
  assert.equal(told(p, h(3), 1000)?.heading, 90);
  assert.equal(told(p, h(1), 1000)?.heading, null); assert.equal(told(p, h(3, 'magnetic'), 1000)?.heading, null); assert.equal(told(p, null, 1000)?.heading, null);
  const moving = { ...p, course: 200 };
  assert.equal(told(moving, h(3), 0)?.heading, 200); assert.equal(told({ ...moving, speed: 0.5 }, h(3), 0)?.heading, 90); assert.equal(told({ ...moving, course: -1 }, null, 0)?.heading, null);
  assert.equal(told(p, null, 121_000), null); assert.equal(told(null, h(3), 0), null);
});

const near = (key: string, distance_m = 100, side: string | null = null): Near => ({ key, name: 'Place ' + key, names: ['Ort ' + key], distance_m, side });
const memory = (): Memory & { all: Map<string, { level: 1 | 2; at: number }> } => {
  const all = new Map<string, { level: 1 | 2; at: number }>();
  return { all, of: k => all.get(k) ?? null, before: () => '', set: (k, level, at) => { all.set(k, { level, at }); } };
};

test('the guide takes what is ahead and within reach, new before known, and nothing twice', () => {
  const m = memory(), places = [near('a', 400), near('b', 200, 'behind'), near('c', 240)], none = new Set<string>();
  assert.deepEqual([null, 1.4, 13.9, 100].map(reach), [250, 250, 834, 3000]);
  assert.equal(next(places, 0, m, 0, none)?.place.key, 'b'); assert.equal(next(places, 14, m, 0, none)?.place.key, 'a');
  assert.equal(next(places, 0, m, 0, new Set(['b']))?.place.key, 'c');
  m.set('b', 1, 0); m.set('c', 1, 0);
  assert.equal(next(places, 0, m, 1000, none), null);
  assert.deepEqual(next(places, 0, m, 90_000_000, none), { place: places[1], level: 2 });
  m.set('b', 2, 0); m.set('c', 2, 0);
  assert.equal(next(places, 0, m, 90_000_000, none), null);
  assert.equal(tale(places[0]!, ['Altstadt', 'München'], 1).question, 'What is Place a, Altstadt, München, and what is its history?');
  assert.equal(tale(near('a', 1240, 'ahead'), [], 2).title, 'Place a · 1.2 km · ahead');
});

test('a source speaks of a place by one of its names, however it is accented', () => {
  const hit = (title: string, text: string) => [{ title, text }] as never;
  assert.equal(speaks(hit('', 'Die Kirche von SAO TOME steht'), ['Church', 'São Tomé']), true);
  assert.equal(speaks(hit('A book', 'about whales'), ['Frauenkirche', 'a']), false);
  assert.equal(speaks([], ['Frauenkirche']), false);
});

test('the guide goes on by the positions alone, waits for the reader, and stops', async () => {
  let now = 1_000_000, busy = false, asked = 0, stops = 0, did: Did = 'told', hold: ((d: Did) => void) | null = null;
  let around: () => Promise<Around> = async () => ({ places: [near('a'), near('b'), near('c')], inside: ['Town'] });
  const tales: Tale[] = [], m = memory();
  const g = new Guide({ around: () => { asked++; return around(); }, tell: async t => { tales.push(t); return hold ? new Promise<Did>(d => { hold = d; }) : did; },
    stop: () => { stops++; hold?.('stopped'); }, busy: () => busy, memory: m, now: () => now });
  const at = async (after = 2000) => { now += after; g.at({ latitude: 1, longitude: 1, accuracy: 5, altitude: null, speed: 0, at: now }, null); for (let i = 0; i < 9; i++) await null; };
  const names = () => tales.map(t => t.names[0]!.slice(-1)).join('');
  await at(); assert.equal(asked, 0, 'off, nothing is asked');
  g.set(true); await at(); assert.equal(names(), 'a'); assert.deepEqual(m.of('a')?.level, 1);
  busy = true; await at(20_000); await at(20_000); assert.equal(names(), 'a', 'it is being read, or the reader speaks');
  busy = false; await at(5000); assert.equal(names(), 'a', 'a pause after it');
  await at(); assert.equal(names(), 'ab');
  g.further(); await at(100); assert.equal(names(), 'abb'); assert.equal(m.of('b')?.level, 2);
  did = 'nothing'; await at(20_000); assert.equal(names(), 'abbc'); assert.equal(m.of('c'), null); assert.match(g.shown.get().says, /No source/);
  await at(20_000); assert.equal(names(), 'abbc', 'nothing is written of it: not asked again on this trip');
  around = async () => { throw new Error('away'); };
  await at(20_000); assert.match(g.shown.get().says, /away/);
  const before = asked; await at(20_000); assert.equal(asked, before); await at(20_000); assert.equal(asked, before + 1);
  // a place skipped before a word of it is not begun again
  around = async () => ({ places: [near('d'), near('e')], inside: [] }); hold = () => {}; await at(40_000); assert.equal(names(), 'abbcd');
  g.skip(); for (let i = 0; i < 9; i++) await null;
  await at(100); assert.equal(names(), 'abbcde'); assert.equal(m.of('d'), null);
  // on hold nothing is asked nor told; let go, it goes on at once
  const h = stops; did = 'told'; around = async () => ({ places: [near('f'), near('g')], inside: [] });
  g.hold(true); assert.equal(stops, h + 1); hold = null; await at(60_000); await at(60_000); assert.equal(names(), 'abbcde');
  g.hold(false); await at(100); assert.equal(names(), 'abbcdef'); g.hold(false); assert.equal(stops, h + 1);
  const s = stops; g.set(false); assert.equal(stops, s); assert.deepEqual(g.shown.get(), { on: false, held: false, says: '', place: null });
  await at(60_000); g.hold(true); assert.equal(g.shown.get().held, false); assert.equal(names(), 'abbcdef');
});

test('a place is told of as a tale, on its own; more of it goes on from what was told', async () => {
  const asked: { kind: string; search?: { query: string; history: unknown[] }; answer?: { messages: { role: string }[]; style?: string } }[] = [];
  const hit = { place: 1, title: 'Frauenkirche', text: 'built in 1468' };
  const node = {
    startJob: async (b: typeof asked[number]) => { asked.push(b); return b.kind; }, cancelJob: async () => {},
    events: async (id: string) => new Response([
      id === 'search' ? ['result', { search_id: 's', result: { lists: [{ hits: [hit] }] } }] : ['delta', { text: 'It was built in 1468 [1].' }], ['end', { state: 'done' }],
    ].map(([k, d], i) => `id: ${i + 1}\nevent: ${k}\ndata: ${JSON.stringify(d)}\n\n`).join('')).body!,
  };
  const s = new Session(node as never, { grew() {}, ended() {}, stop() {} });
  const place = { question: 'What is it?', title: 'Frauenkirche', names: ['Frauenkirche'] };
  await s.ask('Who was here?'); assert.equal(await s.tell({ ...place, before: 'Two are listening.' }, 'de'), 'told');
  assert.equal(await s.tell({ ...place, question: 'And then?', goes: true }, 'de'), 'told'); await s.ask('Why?');
  const answers = asked.filter(a => a.kind === 'answer').map(a => [a.answer!.style, a.answer!.messages.length]);
  assert.deepEqual(answers, [[undefined, 1], ['tale', 3], ['tale', 3], [undefined, 5]]);
  assert.deepEqual(asked.filter(a => a.kind === 'search').map(a => a.search!.history.length), [0, 0, 0, 4]);
});

test('who is listening: said or heard, each with their own memory, and no place kept from whom it is new to', () => {
  let now = 1_000_000_000_000, file: unknown = null;
  const kept = { read: () => file, write: (all: object) => { file = JSON.parse(JSON.stringify(all)); } };
  const c = new Company(kept, 'augusto', () => now), names = () => c.shown.get().others.map(o => o.name).join();
  c.begin(); c.set('q1', 1, now);
  c.heard({ speaker: 'augusto' }); c.heard({ speaker: undefined }); c.say(' Augusto '); c.say('  '); assert.equal(names(), '', 'the reader is no company');
  c.heard({ speaker: null }); assert.equal(c.shown.get().unknown, true); c.set('q0', 1, now); assert.equal(c.shown.get().unknown, true);
  c.heard({ speaker: 'heike.b' }); c.heard({ speaker: 'Heike.B' }); assert.equal(names(), 'Heike b'); assert.equal(c.shown.get().unknown, false);
  c.gone('Heike b'); c.heard({ speaker: null, companion: 'Tante Uschi' }); assert.equal(names(), 'Tante Uschi', 'no account, by the name she gave'); assert.equal(c.shown.get().unknown, false);
  c.gone('Tante Uschi'); c.heard({ speaker: 'heike.b' });
  // heard an hour in, she was in the car for what it told since it began
  assert.equal(c.of('q1')?.level, 1); assert.equal(c.before('q1'), '');
  // another trip: a place he knows and she does not
  c.gone('heike b'); c.set('q2', 1, now); c.set('q2', 2, now); now += 86_400_000; c.begin(); c.say('Heike B');
  assert.equal(c.of('q2'), null); assert.match(c.before('q2'), /^Listening to you are Augusto and Heike B\..*you told Augusto of.*and Heike B not/);
  const places = [near('q2'), near('q9')];
  assert.equal(next(places, 0, c, now, new Set())?.place.key, 'q9', 'what is new to both first');
  assert.deepEqual(next(places, 0, c, now, new Set(['q9'])), { place: places[0], level: 1 }, 'then what is new to one');
  c.set('q2', 1, now); assert.deepEqual(c.of('q2'), { level: 1, at: now }); assert.equal(c.before('q2'), '');
  // kept, but not into the next trip; what each was told is
  assert.equal(new Company(kept, 'augusto', () => now).shown.get().others.length, 1);
  now += 13 * 3_600_000; const later = new Company(kept, 'augusto', () => now);
  assert.equal(later.shown.get().others.length, 0); assert.equal(later.of('q2')?.level, 2, 'his own, further on than hers');
  later.forget(); assert.deepEqual([later.of('q2'), later.shown.get().told], [null, 0]);
  // the file as it was before there was company
  assert.equal(new Company({ read: () => ({ q7: { level: 2, at: 5 } }), write: () => {} }, null).of('q7')?.level, 2);
});

test('a recording of one\'s own voice is neither too short nor too long', () => {
  const r = new Recording(4, 15), loud = tone(1, 9000), room = tone(1, 20);
  r.add(room, RATE, 1); r.add(loud, RATE, 1); assert.equal(r.add(room, RATE, 1), false);
  assert.equal(r.add(room, RATE, 1), true, 'a second and a half of silence, once four have passed');
  const s = new Recording(); s.add(tone(0.2, 20), RATE, 1); s.add(loud, RATE, 1); assert.equal(s.add(tone(1.6, 20), RATE, 1), true, 'a question has no least length');
  const long = new Recording(4, 15); long.add(room, RATE, 1); let n = 2; while (!long.add(loud, RATE, 1)) n++; assert.equal(n, 15);
});

test('who is there is said aloud, in any of the languages, and a question stays one', () => {
  const p = (t: string, lang = 'de') => { const g = presence(t, lang); return g && `${g.kind} ${g.lang} ${g.names.join('+')}`.trim(); };
  const yes: [string, string][] = [
    ["It's me and Heike.", 'are en Heike'], ['Heike, Uschi and me', 'are en Heike+Uschi'], ['Anna and Jean-Paul are with us', 'join en Anna+Jean-Paul'], ["It’s only me now", 'are en'], ['Uschi got out.', 'left en Uschi'], ["I'm alone", 'are en'],
    ['Ich und Heike', 'are de Heike'], ['Das sind Heike und ich.', 'are de Heike'], ['Tante Uschi ist jetzt bei mir', 'join de Tante Uschi'], ['Heike ist ausgestiegen', 'left de Heike'], ['Ich bin wieder allein.', 'are de'], ['Heike und Uschi sind dabei', 'join de Heike+Uschi'],
    ['Siamo io e Heike', 'are it Heike'], ["Con me c'è Anna De Luca", 'join it Anna De Luca'], ['Heike è scesa', 'left it Heike'], ['Adesso sono da solo', 'are it'], ['Heike non è più con noi', 'left it Heike'], ['Io, Heike e Marco', 'are it Heike+Marco'],
    ['Moi et Heike', 'are fr Heike'], ['Heike est avec moi', 'join fr Heike'], ['Heike est descendue', 'left fr Heike'], ["Heike n'est plus là", 'left fr Heike'], ['Je suis toute seule', 'are fr'],
    ['Somos Ana y yo', 'are es Ana'], ['Ana está conmigo', 'join es Ana'], ['Ana se ha bajado', 'left es Ana'], ['Estoy solo', 'are es'],
    ['A Ana está comigo', 'join pt Ana'], ['O João saiu', 'left pt João'], ['Estou sozinha', 'are pt'], ['Heike is bij mij', 'join nl Heike'], ['Heike is uitgestapt', 'left nl Heike'], ['Heike en ik', 'are nl Heike'],
    ['Heike jest ze mną', 'join pl Heike'], ['Anna wysiadła', 'left pl Anna'], ['Анна со мной', 'join ru Анна'], ['Я и Анна', 'are ru Анна'], ['Анна вышла', 'left ru Анна'], ['Ayşe yanımda', 'join tr Ayşe'], ['Ayşe indi', 'left tr Ayşe'],
    ['ハイケと一緒です', 'join ja ハイケ'], ['花子が降りました', 'left ja 花子'], ['我和小明', 'are zh 小明'], ['小明下车了', 'left zh 小明'], ['من و مریم', 'are fa مریم'], ['مریم پیاده شد', 'left fa مریم'],
  ];
  for (const [t, want] of yes) assert.equal(p(t), want, t);
  for (const t of ['Is Heike with me?', 'Who is with me', 'Wer ist bei mir', 'Meine Frau ist bei mir', 'My wife is with me', 'What happened here', 'The king is with us', 'Was ist das auf der rechten Seite', 'Chi è con me', 'Il re è con noi', 'Napoleon left Moscow in 1812', 'Tell me more', 'Heike', 'me', 'Qui est avec moi',
    'I am with the band in 1812', 'Quién está conmigo', '谁和我在一起', '', 'Who lived with Goethe and me']) assert.equal(p(t), null, t);
  assert.equal(listeners(['Heike', 'Uschi'], 'de'), 'Jetzt mit Ihnen: Heike, Uschi.'); assert.equal(listeners([], 'xx'), 'Now only you are listening.');

  const c = new Company({ read: () => null, write: () => {} }, 'augusto', () => 1), here = () => c.shown.get().others.map(o => o.name).join();
  c.heard({ speaker: null }); assert.equal(c.told('Siamo io, Heike e Marco', 'it', null), 'Ora con te: Heike, Marco.'); assert.equal(c.shown.get().unknown, false);
  assert.equal(c.told('Napoleon left', 'en', null), null, 'nobody of that name is here: a question'); assert.equal(here(), 'Heike,Marco');
  assert.equal(c.told('marco left', 'en', null), null); assert.equal(c.told('Marco left', 'en', null), 'With you now: Heike.');
  c.told('Uschi is with us', 'en', null); assert.equal(c.told("It's me and Augusto", 'en', { companion: 'Uschi' }), 'With you now: Uschi.', 'she said it: she stays, and the reader always does');
  assert.equal(c.told('Nur ich', 'de', { speaker: 'augusto' }), 'Jetzt hören nur Sie zu.'); assert.equal(here(), '');
});

test('the map: places lie where they are from the way ahead, the one told of first, at a scale that holds still', () => {
  const at = { latitude: 48, longitude: 11, accuracy: 5, heading: null as number | null }, known = (k: string) => k === 'old';
  const p = (key: string, north_m: number, east_m: number): Near => ({ ...near(key), latitude: 48 + north_m / 111_195, longitude: 11 + east_m / 111_195 / Math.cos(48 * Math.PI / 180) });
  const all = [p('old', 0, 100), p('a', 200, 0), p('b', 0, 200), p('far', 5000, 0), near('nowhere')];
  const up = draw(at, 0, all, 'b', known);
  assert.deepEqual([up.radius_m, up.ahead, up.north], [250, false, 0]);
  assert.deepEqual(up.marks, [{ x: 0.8, y: 0, name: 'Place b', kind: 'now' }, { x: 0, y: -0.8, name: 'Place a', kind: 'new' }, { x: 0.4, y: 0, name: 'Place old', kind: 'known' }]);
  const east = draw({ ...at, heading: 90 }, 0, all, 'b', known);
  assert.deepEqual([east.ahead, east.north, east.marks[0]!.x, east.marks[0]!.y, east.marks[1]!.x, east.marks[1]!.y], [true, 270, 0, -0.8, -0.8, 0], 'going east, the east is above and the north to the left');
  assert.equal(draw(at, 0, all, 'far', known).radius_m, 8000, 'what is told of is on it');
  assert.deepEqual([radius(0, 0, 0), radius(10, 0, 0), radius(3, 0, 1000), radius(0, 0, 4000), radius(50, 0, 1000), radius(0, 99_000, 0)], [250, 1000, 1000, 250, 4000, 8000]);
  assert.ok(Math.abs(offset({ latitude: 0, longitude: 179.999 }, { latitude: 0, longitude: -179.999 })[0] - 222.39) < 0.1, 'over the 180th meridian');
});

test('a phone whose language says its week and its thermometer is told its places; a refusal is in words', async () => {
  const sent: string[] = []; let status = 200;
  const node = new Node('http://n', 't', (async (_u: string, i: Asked) => {
    sent.push(JSON.parse(String(i.body)).lang);
    return { ok: status === 200, status, json: async () => (status === 200 ? { places: [], inside: [], said: 'x' } : { detail: [{ type: 'string_too_long', loc: ['body', 'lang'], msg: 'String should have at most 16 characters' }] }) };
  }) as never);
  const ask = (lang?: string) => node.places({ latitude: 1, longitude: 2, accuracy: null, heading: null, lang }, new AbortController().signal);
  for (const lang of ['en-DE-u-fw-mon-mu-celsius', 'zh-Hant-TW', 'it', undefined]) await ask(lang);
  assert.deepEqual(sent, ['en-DE', 'zh-Hant-TW', 'it', undefined]);
  status = 422; await assert.rejects(ask('it'), { message: 'lang: String should have at most 16 characters' });
});

test('the street the reader is on is said, the others are written along their straight stretches', () => {
  const from = { latitude: 48, longitude: 11 }, line = (e: number) => [e, -400, e, 400];
  const streets: Streets = { radius_m: 1000, main: [line(200), [-400, 300, 400, 300]], streets: [line(10), line(-300), [-400, 5, 400, 5]], rivers: [], water: [], credit: '© O',
    names: { main: { 'A 96': [0], Ring: [1] }, streets: { Weinstraße: [2, 0], Gasse: [1, 9] } } };
  const at = (heading: number | null, s = streets, where = from) => named({ from, streets: s }, where, heading, 500);
  assert.equal(at(0).here, 'Weinstraße'); assert.equal(at(180).here, 'Weinstraße', 'either way along it');
  assert.equal(at(90, { ...streets, streets: [line(10), line(-300), [-400, 60, 400, 60]] }).here, undefined, 'across it, on none');
  assert.equal(at(0, streets, { latitude: 48, longitude: 11 + 100 / 74_400 }).here, undefined, 'between two, on none');
  assert.equal(at(0, { ...streets, main: [line(18), streets.main[1]!] }).here, undefined, 'two side by side: neither is said, rather than the wrong one');
  assert.deepEqual(at(0).roads.map(r => r.name), ['A 96', 'Ring', 'Gasse'], 'the main ones first, and not the one they are on');
  assert.deepEqual(at(0).roads[1]!.along, [-705, -600, 705, -600].map((v, i) => i % 2 ? v : Math.sign(v) * Math.round(Math.sqrt(940 ** 2 - 600 ** 2)) + 0), 'inside the circle');
  const { names, ...older } = streets; assert.deepEqual(at(0, older), { roads: [] }, 'a node from before the names');
  assert.deepEqual(stretch([-500, 0, 0, 5, 500, 0, 500, 300]), [-500, 0, 500, 0], 'a slight bend is straight to the eye, a corner is not');
  assert.deepEqual(joined([[0, 0, 100, 0], [300, 0, 101, 2], [500, 500, 600, 500]]).map(l => l.length).sort(), [4, 6], 'pieces that meet are one, whichever way they run');
  assert.equal(stretch([2000, 0, 2000, 500]), null);
  assert.deepEqual(stretch([-2000, 0, 2000, 0]), [-940, 0, 940, 0]);
});

test('the streets lie under the marks: turned, scaled and moved with the reader', () => {
  const streets: Streets = { radius_m: 1000, main: [[0, 0, 0, 500]], streets: [[900, 900, 990, 990]], rivers: [], water: [[[0, 0, 100, 0, 100, 100, 0, 0]]], credit: '© O' };
  const from = { latitude: 48, longitude: 11 }, held = { from, streets };
  const zero = (v: unknown) => JSON.parse(JSON.stringify(v));
  assert.deepEqual(zero(ground(held, from, 0, 500)), { main: [[0, 0, 0, -1000]], streets: [], rivers: [], water: [[[0, 0, 200, 0, 200, -200, 0, 0]]], credit: '© O' });
  assert.deepEqual(zero(ground(held, from, 90, 500).main), [[0, 0, -1000, 0]], 'going east, the north is to the left');
  assert.deepEqual(zero(ground(held, { latitude: 48 + 250 / 111_195, longitude: 11 }, 0, 500).main), [[0, 500, 0, -500]], 'going on, they stay where they are');
});

test('the map follows the positions, for a car alone, and asks for places only where the guide did not', async () => {
  let now = 1_000_000, car = false, asked = 0; const drawn: (Drawing | null)[] = [], g = { on: true, held: false, place: null as Near | null };
  const a = { ...near('a'), latitude: 48.001, longitude: 11 };
  const laid: number[] = []; let why: string | undefined = 'none';
  const streets = async (p: { radius_m: number }): Promise<Streets> => { laid.push(p.radius_m); return { radius_m: p.radius_m, main: [[0, 0, 0, 100]], streets: [], rivers: [], water: [], credit: '© O', ...(why && { why }) }; };
  const m = new CarMap({ around: async () => { asked++; return { places: [a], inside: [] }; }, streets, show: d => { drawn.push(d); }, car: () => car, guide: () => g, known: () => false, now: () => now });
  const at = async (lat: number, after = 1000) => { now += after; m.at({ latitude: lat, longitude: 11, accuracy: 5, altitude: null, speed: 0, at: now }, null); for (let i = 0; i < 9; i++) await null; };
  await at(48); assert.deepEqual([asked, drawn.length], [0, 0], 'no car, no map');
  car = true; await at(48); assert.equal(asked, 1); await at(48); assert.equal(drawn.at(-1)?.marks.length, 1);
  await at(48); assert.equal(drawn.length, 1, 'not at every position'); g.place = a; await at(48); assert.equal(drawn.at(-1)?.marks[0]?.kind, 'now', 'but at once for another place');
  await at(48.0005, 20_000); assert.equal(asked, 1, 'still on the map'); await at(48.002, 20_000); assert.equal(asked, 2);
  m.took({ latitude: 48.01, longitude: 11 }, []); await at(48.01, 20_000); assert.equal(asked, 2, 'the guide had asked'); assert.deepEqual([drawn.at(-1)?.radius_m, drawn.at(-1)!.marks[0]!.y > 0], [2000, true], 'a, told of, is a kilometre behind and still on it');
  g.held = true; const n = drawn.length; await at(48.02, 20_000); assert.equal(asked, 2, 'held, nothing is asked'); assert.equal(drawn.length, n + 1);
  g.held = false; g.place = null; m.took({ latitude: 48.02, longitude: 11 }, []);
  const before = laid.length; why = undefined; await at(48.02, 61_000); assert.equal(laid.length, before + 1, 'a node without streets is asked again a minute later'); assert.equal(drawn.at(-1)?.ground, undefined);
  await at(48.02); assert.deepEqual(drawn.at(-1)?.ground?.main.length, 1, 'there at the next position'); await at(48.0205, 6_000); assert.equal(laid.length, before + 1, 'still on them');
  const r = drawn.at(-1)!.radius_m; await at(48.02 + 1.2 * r / 111_195, 6_000); assert.deepEqual([laid.length, laid.at(-1)], [before + 2, 2 * r], 'past their edge');
  m.gone(); assert.equal(drawn.at(-1), null); g.on = false; await at(48, 20_000); assert.equal(drawn.at(-1), null);
});

test('where to: said in the languages, whole or not at all', () => {
  const to = (t: string, l = 'en') => { const g = goal(t, l); return g?.kind === 'to' ? g.names[0] : g?.kind ?? null; };
  for (const [t, name] of [['Take me to Colmar.', 'Colmar'], ['Can you take us to Frauenkirche in Munich, please?', 'Frauenkirche in Munich'], ['Navigate to the Louvre', 'the Louvre'], ['I want to go to Bad Ischl', 'Bad Ischl'],
    ['Bring mich nach Colmar', 'Colmar'], ['Bitte fahren Sie uns zum Chiemsee', 'Chiemsee'], ['Navigiere nach Freiburg im Breisgau!', 'Freiburg im Breisgau'], ['Ich möchte nach Ulm fahren', 'Ulm'],
    ['Portami a Colmar', 'Colmar'], ["Portaci all'Abbazia di Novacella", 'Abbazia di Novacella'], ['Vorrei andare a Orvieto per favore', 'Orvieto'], ['Emmène-moi à Colmar', 'Colmar'], ["Emmenez-nous à l'abbaye de Murbach", 'abbaye de Murbach'],
    ['Je voudrais aller à Eguisheim', 'Eguisheim'], ['Llévame a Toledo', 'Toledo'], ['Quiero ir a Ávila', 'Ávila'], ['Leva-me a Évora', 'Évora'], ['Me leve para Ouro Preto', 'Ouro Preto'], ['Breng ons naar Delft', 'Delft'],
    ['Colmarまで連れて行ってください', 'Colmar'], ['コルマールに行きたい', 'コルマール'], ['带我去科尔马', '科尔马'], ['导航到斯特拉斯堡', '斯特拉斯堡'], ['مرا به کولمار ببر', 'کولمار']] as const) assert.equal(to(t), name, t);
  const names = (t: string) => { const g = goal(t, 'en'); return g?.kind === 'to' ? g.names : []; };
  assert.ok(names('Zawieź mnie do Krakowa').includes('Kraków') && names('Jedźmy do Warszawy').includes('Warszawa') && names('Отвези меня в Москву').includes('Москва') && names("Beni Ankara'ya götür").includes('Ankara') && names('маршрут до Казани').includes('Казань'));
  for (const t of ['What happened here?', 'Who took Napoleon to Elba?', 'The way to Rome', 'Tell me about the route to India', 'Was ist hier passiert?', 'Andiamo a mangiare', 'Take me', '']) assert.equal(goal(t, 'en'), null, t);
  for (const t of ['Stop the route', 'Route beenden', 'Annulla il percorso', "Arrête l'itinéraire", 'Cancela la ruta', '停止导航']) assert.equal(to(t), 'end', t);
  assert.equal(wayTo('Colmar', 425_226, 13_676, 'en'), 'The route to Colmar: 425 kilometers, about 3 hours 50 minutes.');
  assert.match(wayTo('Colmar', 425_226, 13_676, 'de'), /^Die Route nach Colmar: 425 Kilometer, etwa 3 Stunden 50 Minuten\.$/);
  assert.deepEqual([far(420, 50, 'en'), far(2340, 200, 'en')], ['400 m, about 1 min', '2.3 km, about 3 min']);
});

const east = (m: number, n = 0) => ({ latitude: 48 + n / 111_195, longitude: 11 + m / (111_195 * Math.cos(48 * Math.PI / 180)) });
const fix = (m: number, n = 0, speed: number | null = 20) => ({ ...east(m, n), accuracy: 5, altitude: null, speed, at: 0, course: 90 });
const line = (...p: [number, number][]) => p.map(([m, n]) => { const w = east(m, n); return [w.latitude, w.longitude] as [number, number]; });
const colmar = { key: 'c', name: 'Colmar', inside: ['Alsace'], ...east(10_000), distance_m: 10_000 };
const settle = () => new Promise(r => setTimeout(r, 0));

test('the way: found by name at a position, followed, found again off it, and over at its end', async () => {
  let now = 1_000_000; const asked: unknown[] = [], said: unknown[] = [];
  let gives = (): Route => ({ line: line([0, 0], [6000, 0], [10_000, 0]), length_m: 10_000, seconds: 600, to: colmar, others: [{ ...colmar, key: 'd', name: 'Colmar', inside: ['Pennsylvania'] }] });
  const w = new Way({ route: async (from, to) => { asked.push(to); return gives(); }, answered: a => { said.push(a); }, now: () => now }), g = () => w.shown.get();
  w.at(fix(0)); assert.equal(asked.length, 0, 'nothing is asked for nobody');
  w.to(['Colmar']); assert.equal(asked.length, 0, 'before a position'); assert.equal(g().name, 'Colmar');
  w.at(fix(0)); w.at(fix(0)); await settle();
  assert.deepEqual([asked, said], [[{ name: 'Colmar' }], [{ to: 'Colmar', length_m: 10_000, seconds: 600 }]]);
  now += 5_000; w.at(fix(5000, 20)); assert.deepEqual([g().left_m, g().left_s, g().others.length], [5000, 300, 1]);
  assert.equal(w.rest()!.length, 3); w.at(fix(7000)); assert.equal(w.rest()!.length, 2, 'what was driven is not drawn');
  // off it: not at once, and then from there
  now += 30_000; w.at(fix(7000, 400)); w.at(fix(7100, 400)); assert.equal(asked.length, 1);
  now += 9_000; gives = () => ({ line: line([7100, 400], [10_000, 0]), length_m: 3000, seconds: 200 }); w.at(fix(7100, 400)); await settle();
  assert.deepEqual([asked.length, Object.keys(asked[1] as object).sort(), g().left_s, said.length, g().to?.name], [2, ['latitude', 'longitude'], 200, 1, 'Colmar']);
  // no way from there: the one there was stays
  now += 40_000; gives = () => ({ line: [], why: 'No road.' }); w.at(fix(8000, 900)); now += 9_000; w.at(fix(8000, 900)); await settle(); assert.ok(w.rest() && g().says === 'No road.');
  w.at(fix(9950)); assert.deepEqual([w.rest(), g().says], [null, 'You are there: Colmar.']);
});

test('the way: a name nobody knows, a bent one, another of the name, and a node that fails', async () => {
  let now = 1_000_000, fail = true; const said: object[] = [], asked: { name?: string }[] = [];
  const w = new Way({ route: async (_f, to) => { asked.push(to as { name?: string }); if (fail) throw new Error('no line'); return 'name' in to && to.name !== 'Kraków' ? { line: [], to: null, why: 'No place called so.' } : { line: line([0, 0], [900, 0]), length_m: 900, seconds: 60, to: 'name' in to ? colmar : null, others: [] }; },
    answered: a => { said.push(a); }, now: () => now });
  w.to(['Krakowa', 'Kraków']); w.at(fix(0)); await settle(); assert.match(w.shown.get().says, /no line.*asked again/);
  w.at(fix(0)); await settle(); assert.equal(asked.length, 1); fail = false; now += 31_000; w.at(fix(0)); await settle();
  assert.deepEqual(asked.map(a => a.name), ['Krakowa', 'Krakowa', 'Kraków']); assert.deepEqual(Object.keys(said[0]!), ['to', 'length_m', 'seconds']);
  w.to({ ...colmar, key: 'd', inside: ['Pennsylvania'] }); assert.deepEqual(w.shown.get().others.map(o => o.key), ['c']); w.at(fix(0)); await settle(); assert.equal(w.shown.get().to?.key, 'd');
  w.to(['Atlantis']); w.at(fix(0)); await settle(); assert.deepEqual([said.at(-1), w.shown.get().name, w.rest()], [{ unknown: 'Atlantis' }, '', null]);
  // ended while it was looked for: nothing comes of it
  w.to(['Kraków']); w.at(fix(0)); w.end(); await settle(); assert.deepEqual([w.shown.get().found, w.rest(), said.length], [false, null, 3]);
});

test('along the way: the best places ahead, in the order they are passed, on the side they lie', async () => {
  const w = new Way({ route: async () => ({ line: line([0, 0], [10_000, 0]), length_m: 10_000, seconds: 600, to: colmar }), answered: () => {}, now: () => 1 });
  const p = (key: string, m: number, n: number) => ({ key, name: key, distance_m: 1, side: null, ...east(m, n) });
  const got = { inside: [], places: [p('far', 2300, 200), p('near', 1300, -300), p('behind', 200, 0), p('off', 1500, 2500), p('on', 1700, 10)] };
  assert.equal(w.sorted(got, east(1000)), got, 'without a way, as the node gave them'); assert.deepEqual(w.ahead(east(5)), east(5));
  w.to(['Colmar']); w.at(fix(0)); await settle(); w.at(fix(1000));
  assert.deepEqual(w.sorted(got, east(1000)).places.map(x => [x.key, x.side, x.distance_m]), [['near', 'to the right', 420], ['on', 'ahead', 700], ['far', 'to the left', 1320]]);
  assert.ok(Math.abs(offset(east(0), w.ahead(east(1000)))[0] - 1600) < 2, 'looked for half a minute ahead');
});

test('the way on the map: what is left of it, cut to the picture, and its end', () => {
  const at = { ...east(0), accuracy: 5, heading: 90 };
  const d = draw(at, 0, [], null, () => false, 0, null, { line: line([0, 0], [100, 0], [100, 50_000], [200, 0]), name: 'Colmar' });
  assert.equal(d.radius_m, 250); assert.deepEqual(d.way, [[0, 0, 0, -400, -1100, -400], [-1100, -798, 0, -800]].map(l => l), 'the way ahead is up');
  assert.deepEqual(d.goal, { x: 0, y: -0.8, name: 'Colmar' });
  const seen = draw(at, 0, [{ key: 'c', name: 'Colmar', distance_m: 200, side: null, ...east(200) }], null, () => false, 0, null, { line: line([0, 0], [200, 0]), name: 'Colmar' });
  assert.equal(seen.goal?.name, '', 'named once');
  assert.equal(draw(at, 0, [], null, () => false).way, undefined);
});

test('the voice: kept with the account, or on the phone where there is none; refused, the one before stays', async () => {
  const list = [{ name: 'Ada', voice: 'p:1', language: 'en' }, { name: 'Bert', voice: 'p:2', language: null }];
  let kept: object = {}; const file = { read: () => kept, write: (o: object) => { kept = o; } };
  let account: { name: string; voice: string | null } | null = { name: 'ada', voice: 'p:2' }, refuse = false; const asked: [string, string?][] = [];
  const node = new Node('http://n', 't', async (url, init) => {
    asked.push([url.slice(8), init.body as string | undefined]);
    if (init.method === 'POST' && url.endsWith('/voice')) { if (refuse) return Response.json({ detail: 'not enabled' }, { status: 403 }); account!.voice = JSON.parse(init.body as string).voice; }
    return url.endsWith('/speech') ? new Response(new Uint8Array(1)) : Response.json({ voices: list, default: 'p:1', account });
  });
  const speak = async () => { await node.speak({ text: 'Hi.', lang: null, context: '', reading: 'r', n: 0, last: true }, new AbortController().signal); return JSON.parse(asked.at(-1)![1]!).voice; };
  const v = new Voices(node, new Choices(file, 'de')); await v.load(); assert.equal(v.shown.get().now, 'p:2');
  assert.equal(await v.choose('p:1'), true); assert.deepEqual([asked.at(-1), v.shown.get().now, await speak()], [['/api/ask/voice', '{"voice":"p:1"}'], 'p:1', undefined], 'the node knows it by the account');
  refuse = true; assert.equal(await v.choose('p:2'), false); assert.deepEqual([v.shown.get().now, /not enabled/.test(v.shown.get().failed)], ['p:1', true]);
  account = null; await v.load(); const n = asked.length; assert.equal(v.shown.get().now, null); await v.choose('p:2'); assert.equal(asked.length, n); assert.equal(await speak(), 'p:2');
  const again = new Voices(node, new Choices(file, 'de')); await again.load(); assert.equal(again.shown.get().now, 'p:2', 'the next day');
  list.pop(); await again.load(); assert.deepEqual([again.shown.get().now, await speak()], [null, undefined], 'a voice the node lost');
});

test('a turn in words, in every language, with the street and the one that follows', () => {
  const left: Turn = { at_m: 0, kind: 'left', name: 'Sonnenstraße' }, round: Turn = { at_m: 0, kind: 'roundabout', exit: 2 };
  assert.equal(said(left, 500, 'en'), 'In 500 meters, turn left, Sonnenstraße.'); assert.equal(said(left, 0, 'en', round), 'Turn left, Sonnenstraße. Then at the roundabout take exit 2.');
  assert.deepEqual([said(left, 200, 'de'), said(round, 1000, 'de'), said(left, 2000, 'de')], ['In 200 Metern links abbiegen, Sonnenstraße.', 'In 1 Kilometer im Kreisverkehr Ausfahrt 2 nehmen.', 'In 2 Kilometern links abbiegen, Sonnenstraße.']);
  const kinds = ['left', 'right', 'slightly_left', 'slightly_right', 'sharply_left', 'sharply_right', 'keep_left', 'keep_right', 'back', 'roundabout'] as const;
  for (const l of ['en', 'de', 'it', 'fr', 'es', 'pt', 'nl', 'pl', 'ru', 'tr', 'ja', 'zh', 'fa']) {
    const all = kinds.map(kind => said({ at_m: 0, kind }, 0, l)); assert.equal(new Set(all).size, 10, l);
    for (const kind of kinds) assert.doesNotMatch(said({ at_m: 0, kind, exit: 3 }, 300, l) + said(left, 0, l, round), /undefined|\bD\b|\bN\b|T[.。]/, l);
  }
});

test('turns are made ready ahead, said once before and once at them, and not where the sound did not come', async () => {
  let now = 0, reach = true; const made: string[] = [], told: string[] = []; let missed = 0;
  const t = new Turns({ sound: async text => { made.push(text); if (!reach) throw new Error('away'); return new TextEncoder().encode(text).buffer as ArrayBuffer; }, say: s => { told.push(new TextDecoder().decode(s)); }, missed: () => { missed++; }, now: () => now });
  const turns: Turn[] = [{ at_m: 5000, kind: 'right', name: 'A' }, { at_m: 5060, kind: 'left', name: 'B' }, { at_m: 9000, kind: 'keep_left' }];
  const drive = async (from: number, to: number, v: number) => { for (let m = from; m <= to; m += v) { now += 1000; t.at(turns, m, v, 'en'); await settle(); } };
  await drive(0, 3000, 15); assert.deepEqual([told, made], [[], []], 'nothing yet'); await drive(3000, 4990, 15);
  assert.deepEqual(told, ['In 500 meters, turn right, A.', 'Turn right, A. Then turn left.']);
  await drive(5005, 6000, 15); assert.deepEqual(told.splice(0), ['In 500 meters, turn right, A.', 'Turn right, A. Then turn left.', 'Turn left, B.'], 'the second is not told from afar');
  reach = false; await drive(6000, 8990, 30); assert.deepEqual([told.length, missed], [0, 1]); assert.ok(made.length > 5 && made.length < 40, 'asked again, not at every position');
  t.clear(); reach = true; t.at(turns, 8300, 30, 'en'); await settle(); t.at(turns, 8330, 30, 'en'); assert.deepEqual(told, [], 'its distance has passed: said at the turn alone'); t.at(turns, 8800, 30, 'en'); assert.deepEqual(told, ['Keep left.']);
});

test('a turn is said over a reading, whose sentence is then read again', async () => {
  const played: string[] = [], node = { speak: async (p: { text: string }) => new TextEncoder().encode(p.text).buffer } as unknown as Node;
  let ends = () => {};
  const r = new Reading(node, (s, stop) => new Promise(done => { const text = new TextDecoder().decode(s); played.push(text); ends = done; stop.addEventListener('abort', () => { played.push('cut'); done(); }); }), () => {});
  const one = 'The first sentence is long enough.', two = 'The second one is long enough too.'; const say = (t: string) => new TextEncoder().encode(t).buffer as ArrayBuffer;
  r.read(`${one} ${two}`); await settle(); assert.deepEqual(played, [one]);
  void r.over(say('Left.')); void r.over(say('Right.')); await settle(); assert.deepEqual(played, [one, 'cut', 'Left.']); ends(); await settle(); assert.equal(played.at(-1), 'Right.'); ends(); await settle();
  assert.deepEqual(played.slice(3), ['Right.', one]); ends(); await settle(); assert.equal(played.at(-1), two); r.stop(); await settle(); assert.equal(r.speaking, false);
  void r.over(say('Alone.')); await settle(); assert.equal(played.at(-1), 'Alone.'); r.read(one); await settle(); assert.equal(played.at(-1), 'Alone.', 'a reading waits for it'); ends(); await settle(); assert.equal(played.at(-1), one);
});

test('the way: its turns, going against it, and far from its end only joined again', async () => {
  let now = 1_000_000; const asked: { latitude: number; longitude: number }[] = [], heard: number[] = []; let other = 0;
  let gives = (): Route => ({ line: line([0, 0], [5000, 0], [60_000, 0]), turns: [{ at: 1, kind: 'left', name: 'A' }], length_m: 60_000, seconds: 3000 });
  const w = new Way({ route: async (_f, to) => { asked.push(to as never); return gives(); }, answered: () => {}, turns: (_a, p) => { heard.push(Math.round(p)); }, other: () => { other++; }, now: () => now }), g = () => w.shown.get();
  w.to({ ...colmar, ...east(60_000) }); w.at(fix(0)); await settle(); w.at(fix(1000)); assert.deepEqual([g().turn?.in_m, g().turn?.name, heard], [4000, 'A', [1000]]);
  // off it: to a point 15 km on, and the old way from there
  gives = () => ({ line: line([1500, 900], [16_500, 0]), turns: [{ at: 0, kind: 'right' }], length_m: 15_100, seconds: 700 });
  w.at(fix(1500, 900)); assert.equal(g().turn, null, 'the old turns are not told off the way'); now += 11_000; w.at(fix(1500, 900)); await settle();
  assert.ok(Math.abs(offset(east(0), asked[1]!)[0] - 60_000) < 5, 'no point of the line is 15 km on: the next one is the end');
  assert.equal(w.rest()!.length, 2); assert.equal(other, 3);
  gives = () => ({ line: line(...Array.from({ length: 61 }, (_, k) => [k * 1000, 0] as [number, number])), turns: [{ at: 40, kind: 'keep_left', name: 'far' }], length_m: 60_000, seconds: 3000 });
  w.to({ ...colmar, ...east(60_000) }); now += 40_000; w.at(fix(0)); await settle(); w.at(fix(2100));
  gives = () => ({ line: line([2500, 900], [18_000, 0]), turns: [], length_m: 15_526, seconds: 700 });
  w.at(fix(2500, 900)); now += 11_000; w.at(fix(2500, 900)); await settle();
  assert.ok(Math.abs(offset(east(0), asked.at(-1)!)[0] - 18_000) < 5); assert.equal(w.rest()!.length, 44); w.at(fix(17_500)); assert.ok(Math.abs(g().turn!.in_m - 22_500) < 60 && g().turn!.name === 'far'); assert.ok(Math.abs(g().left_s - 2069) < 40);
  // against it: found again, though on its line
  const n = asked.length; now += 11_000; w.at({ ...fix(17_400), course: 270 }); now += 6_000; w.at({ ...fix(17_300), course: 270 }); await settle(); assert.ok(asked.length > n);
});

test('beside Google Maps: silent while it speaks, the sentence read again, and its turns not said twice', async () => {
  let now = 10_000_000, ends = () => {}; const g = new Guidance(() => now), played: string[] = [];
  const play = g.yields((s, stop) => new Promise(done => { played.push(new TextDecoder().decode(s)); ends = done; stop.addEventListener('abort', () => { played.push('cut'); done(); }); }));
  const say = (t: string) => new TextEncoder().encode(t).buffer as ArrayBuffer; let over = 0;
  assert.equal(g.shows, false); const stop = new AbortController();
  void play(say('A'), stop.signal).then(() => { over++; }); await settle(); g.set(true); await settle(); assert.deepEqual(played, ['A', 'cut']); assert.equal(g.shows, true);
  g.set(false); await settle(); assert.deepEqual(played, ['A', 'cut', 'A']); assert.equal(over, 0); ends(); await settle(); assert.equal(over, 1);
  g.set(true); void play(say('B'), stop.signal).then(() => { over++; }); await settle(); assert.equal(played.length, 3, 'it waits for the end'); stop.abort(); await settle(); assert.deepEqual([over, played.length], [2, 3]);
  g.set(false); await settle(); assert.equal(played.length, 3); now += 46 * 60_000; assert.equal(g.shows, false);
});

test('the way given to Google Maps: the place or the words, and the turns are then its own', () => {
  assert.equal(inMaps({ latitude: 48.0801, longitude: 7.3544 }), 'google.navigation:mode=d&q=48.0801,7.3544');
  assert.equal(inMaps('Frauenkirche in Köln & Bonn'), 'google.navigation:mode=d&q=Frauenkirche%20in%20K%C3%B6ln%20%26%20Bonn');
  const g = new Guidance(() => 1); assert.equal(g.shows, false); g.given(); assert.equal(g.shows, true);
});
