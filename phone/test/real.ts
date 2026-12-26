/** The app's own logic on the app itself (tests/test_phone.py): node real.ts ADDRESS TOKEN */
import assert from 'node:assert/strict';
import { Node, Refused, type Fetch } from '../src/node.ts';
import { Reading } from '../src/reading.ts';
import { RATE, Recording } from '../src/recording.ts';
import { Session } from '../src/session.ts';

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

const played: number[] = [];
let quiet = () => {};
const silence = new Promise<void>(done => { quiet = done; });
const reading = new Reading(node, async s => { played.push(s.byteLength); }, s => { assert.equal(s.failed, undefined); if (!s.speaking) quiet(); });
const session = new Session(node, reading);
await session.ask(said, { spoken: true });
const s = session.shown.get();
assert.equal(s.phase, 'done', s.notice);
assert.deepEqual(s.hits.map(h => h.place), [1, 2]);
assert.equal(s.answer, 'Captain Ahab hunts the white whale [1]. He dies in the attempt at the end [2].');
await silence;
assert.equal(played.length, 2);
assert.equal(session.follows, true);
await session.ask('and who tells it');
assert.equal(session.shown.get().phase, 'done', session.shown.get().notice);
session.forget();
assert.equal(session.follows, false);
console.log('ALL PASSED');
