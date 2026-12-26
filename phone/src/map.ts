/** THE MAP IN THE CAR (docs/notes/client-interfaces.md §9): the reader in the middle, the places around them where they
 *  lie, the way ahead upwards, over the streets and waters the node holds (OpenStreetMap's): nobody else is asked where
 *  the reader is.
 *  What is drawn is worked out here; modules/car draws it, as the picture a car shows of what is played. */
import { reach, type Around, type Near } from './guide.ts';
import { metres } from './goal.ts';
import type { Kind, Turn } from './turns.ts';
import { told, type Heading, type Position } from './place.ts';

/** `now`: told of; `new`: new to somebody listening; `known`: told to all. */
export interface Mark { x: number; y: number; name: string; kind: 'now' | 'new' | 'known' }
/** `x`, `y`: from the middle, 1 being `radius_m`; `y` grows downwards. `north`: where it lies, clockwise from above;
 *  `ahead`: whether above is the way the reader goes. */
export interface Drawing { radius_m: number; ahead: boolean; north: number; marks: Mark[]; ground?: Ground & Named;
  /** The way to where the reader goes, what is left of it: lines as `Ground`'s. `goal`: its end, where it is on the map. */
  way?: number[][]; goal?: { x: number; y: number; name: string };
  /** What to do next on it, `far`: how far that is, in words. */
  turn?: { kind: Kind; exit?: number; name?: string; far: string } }

/** What `/api/ask/streets` gives: metres east and north of where it was asked for, a line `[e, n, e, n, …]`. `names`: which
 *  lines of `main` and of `streets` each is of; an older node says none. */
export interface Streets { radius_m: number; main: number[][]; streets: number[][]; rivers: number[][]; water: number[][][]; credit: string; why?: string;
  names?: Record<'main' | 'streets', Record<string, number[]>> }
/** The same on the drawing: thousandths of its radius, as `Mark`'s `x` and `y`. */
export type Ground = Pick<Streets, 'main' | 'streets' | 'rivers' | 'water' | 'credit'>;
/** The names to write. `here`: of the street the reader is on. `roads`: of others, the first to be written first, each with
 *  the straight stretch `[x, y, x, y]` it is written along, where there is room. */
export interface Named { here?: string; roads: { name: string; along: [number, number, number, number] }[] }
export interface Held { from: Where; streets: Streets }
interface Where { latitude: number; longitude: number }
/** `[latitude, longitude]` each, from where the reader is on. */
export interface Ahead { line: [number, number][]; name: string; turn?: (Turn & { in_m: number }) | null }

const RADII = [250, 500, 1000, 2000, 4000, 8000];
/** A turn this near is drawn as often as this. */
const SOON_M = 600, SOON = 2_000;
const MARKS = 12, EVERY = 5_000, ASK_AGAIN = 15_000, ASK_LONG = 15_000, STREETS_AGAIN = 60_000;
/** Handed to the picture, which writes those it has room for. */
const ROADS = 14;
/** On a street: this near its line, in metres, going its way within these degrees; another as near and it is not said. */
const ON_M = 25, ITS_WAY = 30, AS_NEAR_M = 12;
const METRES = 111_195;                 // of a degree of latitude
const rad = Math.PI / 180;

/** East and north of the reader, in metres: flat, which over a few kilometres it is. */
export function offset(from: { latitude: number; longitude: number }, to: { latitude: number; longitude: number }): [number, number] {
  const east = ((to.longitude - from.longitude + 540) % 360) - 180;
  return [east * METRES * Math.cos(from.latitude * rad), (to.latitude - from.latitude) * METRES];
}

/** As far as can be told before it is passed, and as the place told of; it does not jump to and fro with the speed. */
export function radius(speed: number | null, place_m: number, was: number): number {
  const needs = Math.max(reach(speed), place_m * 1.1);
  if (was >= needs && was <= 4 * needs) return was;
  return RADII.find(r => r >= needs) ?? RADII.at(-1)!;
}

/** The streets under the marks, turned and scaled as they are; without what lies outside the circle's square. */
export function ground(held: Held, at: Where, heading: number, radius_m: number): Ground {
  const [east, north] = offset(at, held.from), cos = Math.cos(heading * rad), sin = Math.sin(heading * rad), k = 1000 / radius_m;
  const place = (line: number[]): number[] | null => {
    const out: number[] = []; let left = Infinity, right = -Infinity, top = Infinity, low = -Infinity;
    for (let i = 0; i < line.length; i += 2) {
      const e = line[i]! + east, n = line[i + 1]! + north, x = Math.round((e * cos - n * sin) * k), y = Math.round(-(e * sin + n * cos) * k);
      left = Math.min(left, x); right = Math.max(right, x); top = Math.min(top, y); low = Math.max(low, y);
      out.push(x, y);
    }
    return right < -1000 || left > 1000 || low < -1000 || top > 1000 ? null : out;
  };
  const all = (lines: number[][]) => lines.flatMap(l => { const p = place(l); return p ? [p] : []; });
  const s = held.streets;
  return { main: all(s.main), streets: all(s.streets), rivers: all(s.rivers), water: s.water.map(all).filter(a => a.length), credit: s.credit };
}

/** The map cuts a street at every crossing and at its tiles' edges: the pieces of one that meet are one line again. */
export function joined(lines: number[][]): number[][] {
  const MEET = 6, left = lines.map(l => l.slice()), out: number[][] = [];
  const turned = (l: number[]) => { const r: number[] = []; for (let i = l.length - 2; i >= 0; i -= 2) r.push(l[i]!, l[i + 1]!); return r; };
  while (left.length) {
    let line = left.pop()!;
    for (let k = 0; k < left.length;) {
      const l = left[k]!, meet = (a: number[], b: number[]) => Math.hypot(a.at(-2)! - b[0]!, a.at(-1)! - b[1]!) <= MEET;
      const way = meet(line, l) ? [line, l] : meet(line, turned(l)) ? [line, turned(l)] : meet(l, line) ? [l, line] : meet(turned(l), line) ? [turned(l), line] : null;
      if (!way) { k++; continue; }
      line = [...way[0]!, ...way[1]!.slice(2)]; left.splice(k, 1); k = 0;
    }
    out.push(line);
  }
  return out;
}

/** The longest stretch of a line a name can be written along: inside the circle, and straight to the eye. */
export function stretch(line: number[]): [number, number, number, number] | null {
  const IN = 940, BEND = 25;
  let best: [number, number, number, number] | null = null, long = 0, run: [number, number][] = [];
  const longest = () => {
    for (let i = 0; i < run.length - 1; i++) {
      const [ax, ay] = run[i]!;
      for (let j = i + 1; j < run.length; j++) {
        const [bx, by] = run[j]!, far = Math.hypot(bx - ax, by - ay);
        if (run.slice(i + 1, j).some(([x, y]) => Math.abs((bx - ax) * (y - ay) - (by - ay) * (x - ax)) > BEND * far)) break;
        if (far > long) { long = far; best = [ax, ay, bx, by].map(Math.round) as typeof best; }
      }
    }
    run = [];
  };
  for (let i = 0; i + 3 < line.length; i += 2) {
    const x = line[i]!, y = line[i + 1]!, dx = line[i + 2]! - x, dy = line[i + 3]! - y;
    // the part of it in the circle, from `s` to `e` of its length
    const a = dx * dx + dy * dy, b = x * dx + y * dy, root = b * b - a * (x * x + y * y - IN * IN);
    const s = a && root > 0 ? Math.max(0, (-b - Math.sqrt(root)) / a) : 1, e = a && root > 0 ? Math.min(1, (-b + Math.sqrt(root)) / a) : 0;
    if (s >= e) { longest(); continue; }
    if (s > 0) longest();
    if (!run.length) run.push([x + s * dx, y + s * dy]);
    run.push([x + e * dx, y + e * dy]);
    if (e < 1) longest();
  }
  longest();
  return best;
}

/** How far a line passes from the reader, in metres, where it goes their way. */
function passes(line: number[], east: number, north: number, heading: number | null): number {
  let near = Infinity;
  for (let i = 0; i + 3 < line.length; i += 2) {
    const e = line[i]! + east, n = line[i + 1]! + north, de = line[i + 2]! - line[i]!, dn = line[i + 3]! - line[i + 1]!, a = de * de + dn * dn;
    if (!a) continue;
    const off = heading === null ? 0 : Math.abs((((Math.atan2(de, dn) / rad - heading) % 180) + 270) % 180 - 90);
    if (off > ITS_WAY) continue;
    const t = Math.max(0, Math.min(1, -(e * de + n * dn) / a));
    near = Math.min(near, Math.hypot(e + t * de, n + t * dn));
  }
  return near;
}

/** The street the reader is on, and the names along the others: main streets first, then those with the most room. */
export function named(held: Held, at: Where, heading: number | null, radius_m: number): Named {
  const s = held.streets, [east, north] = offset(at, held.from);
  const near = new Map<string, number>(), roads: { name: string; along: [number, number, number, number]; first: number }[] = [];
  for (const kind of ['main', 'streets'] as const) {
    for (const [name, which] of Object.entries(s.names?.[kind] ?? {})) {
      const lines = which.flatMap(i => s[kind][i] ? [s[kind][i]] : []);
      near.set(name, Math.min(near.get(name) ?? Infinity, ...lines.map(l => passes(l, east, north, heading))));
      const long = (a: number[]) => Math.hypot(a[2]! - a[0]!, a[3]! - a[1]!);
      const along = joined(ground({ from: held.from, streets: { ...s, main: lines, streets: [], rivers: [], water: [] } }, at, heading ?? 0, radius_m).main)
        .flatMap(l => { const a = stretch(l); return a ? [a] : []; }).sort((a, b) => long(b) - long(a))[0];
      if (along) roads.push({ name, along, first: long(along) + (kind === 'main' ? 1e4 : 0) });
    }
  }
  const [on, next] = [...near].sort((a, b) => a[1] - b[1]);
  // a wrong street is worse than none: beside a parallel one it is not said
  const here = on && on[1] <= ON_M && !(next && next[1] - on[1] < AS_NEAR_M) ? on[0] : undefined;
  const seen = new Set(here === undefined ? [] : [here]);
  return { ...(here !== undefined && { here }), roads: roads.sort((a, b) => b.first - a.first)
    .filter(r => !seen.has(r.name) && seen.add(r.name)).slice(0, ROADS).map(({ name, along }) => ({ name, along })) };
}

/** The way on the drawing, cut to its square; its end where it lies in the circle. */
export function way(to: Ahead, at: Where, heading: number, radius_m: number, lang = 'en'): Pick<Drawing, 'way' | 'goal' | 'turn'> {
  const cos = Math.cos(heading * rad), sin = Math.sin(heading * rad), k = 1000 / radius_m, out: number[][] = [];
  const spots = to.line.map(([latitude, longitude]) => { const [e, n] = offset(at, { latitude, longitude }); return [(e * cos - n * sin) * k, -(e * sin + n * cos) * k] as const; });
  let run: number[] = [];
  for (let i = 0; i + 1 < spots.length; i++) {
    const [ax, ay] = spots[i]!, [bx, by] = spots[i + 1]!;
    // the part of the piece in a square a little wider than the picture (Liang and Barsky): a motorway's is kilometres long
    let s = 0, e = 1;
    for (const [d, a] of [[bx - ax, ax], [by - ay, ay]] as const) {
      if (!d) { if (Math.abs(a) > 1100) e = -1; continue; }
      const p = (-1100 - a) / d, q = (1100 - a) / d;
      s = Math.max(s, Math.min(p, q)); e = Math.min(e, Math.max(p, q));
    }
    if (s >= e) { if (run.length) out.push(run); run = []; continue; }
    const spot = (t: number) => [Math.round(ax + t * (bx - ax)) + 0, Math.round(ay + t * (by - ay)) + 0];
    if (s > 0 && run.length) { out.push(run); run = []; }
    if (!run.length) run.push(...spot(s));
    run.push(...spot(e));
    if (e < 1) { out.push(run); run = []; }
  }
  if (run.length) out.push(run);
  const end = spots.at(-1), t = to.turn;
  return { way: out, ...(t && { turn: { kind: t.kind, ...(t.exit && { exit: t.exit }), ...(t.name && { name: t.name }), far: metres(t.in_m, lang) } }), ...(end && Math.hypot(...end) <= 1000 && { goal: { x: Math.round(end[0] / 10) / 100 + 0, y: Math.round(end[1] / 10) / 100 + 0, name: to.name } }) };
}

/** Its name is written once, where it is among the places too. */
const ending = (w: ReturnType<typeof way>, marks: Mark[]) => (w.goal && marks.some(m => m.name === w.goal!.name) ? { ...w, goal: { ...w.goal, name: '' } } : w);

export function draw(at: NonNullable<ReturnType<typeof told>>, speed: number | null, places: Near[], now: string | null, known: (key: string) => boolean, was = 0, held: Held | null = null, to: Ahead | null = null, lang = 'en'): Drawing {
  const seen = places.flatMap(p => {
    if (p.latitude === undefined || p.longitude === undefined) return [];
    const [east, north] = offset(at, { latitude: p.latitude, longitude: p.longitude });
    return [{ p, east, north, far: Math.hypot(east, north) }];
  });
  const r = radius(speed, seen.find(s => s.p.key === now)?.far ?? 0, was), turn = (at.heading ?? 0) * rad, cos = Math.cos(turn), sin = Math.sin(turn);
  const round = (v: number) => Math.round(v * 100) / 100 + 0;
  const marks = seen.filter(s => s.far <= r).map(({ p, east, north }): Mark => ({ x: round((east * cos - north * sin) / r), y: round(-(east * sin + north * cos) / r), name: p.name,
    kind: p.key === now ? 'now' : known(p.key) ? 'known' : 'new' }));
  const order = { now: 0, new: 1, known: 2 };
  // the node's order within a kind: near and well known first
  return { radius_m: r, ahead: at.heading !== null, north: Math.round((360 - (at.heading ?? 0)) % 360), marks: marks.sort((a, b) => order[a.kind] - order[b.kind]).slice(0, MARKS),
    ...(held && { ground: { ...ground(held, at, at.heading ?? 0, r), ...named(held, at, at.heading, r) } }), ...(to && ending(way(to, at, at.heading ?? 0, r, lang), marks)) };
}

interface Does {
  around(p: NonNullable<ReturnType<typeof told>>, stop: AbortSignal): Promise<Around>;
  streets(p: Where & { radius_m: number }, stop: AbortSignal): Promise<Streets>;
  /** Null takes the map away. */
  show(d: Drawing | null): void;
  /** A car is there to show it. */
  car(): boolean;
  /** The guide: on, held, and the place told of. */
  guide(): { on: boolean; held: boolean; place: Near | null };
  known(key: string): boolean;
  /** Where the reader goes, if anywhere. */
  way?(): Ahead | null;
  lang?: string;
  now?: () => number;
}

/** Follows the reader by the positions alone, as the guide does. */
export class CarMap {
  private readonly does: Does;
  private readonly now: () => number;
  private places: Near[] = [];
  private from: { latitude: number; longitude: number } | null = null;
  private asking: { stop: AbortController; since: number } | null = null;
  private asked = -Infinity;
  private drawn = -Infinity;
  private place: string | null = null;
  private turn: number | null = null;
  private radius = 0;
  private held: Held | null = null;
  private laying: AbortController | null = null;
  private laid = -Infinity;
  constructor(does: Does) { this.does = does; this.now = does.now ?? Date.now; }

  /** What the guide asked for itself: not asked twice. */
  took(where: { latitude: number; longitude: number }, places: Near[]): void { this.places = places; this.from = where; }

  gone(): void {
    this.asking?.stop.abort(); this.laying?.abort();
    this.laying = this.held = null; this.laid = -Infinity;
    this.asking = null; this.places = []; this.from = null; this.drawn = this.asked = -Infinity; this.radius = 0; this.place = null;
    this.does.show(null);
  }

  at(position: Position, heading: Heading | null): void {
    const g = this.does.guide(), now = this.now();
    if (!g.on || !this.does.car()) return;
    const where = told(position, heading, now);
    if (!where) return;
    if (!g.held) this.look(where, position.speed, now);
    const place = g.place?.key ?? null;
    const to = this.does.way?.() ?? null, turn = to?.turn ? to.turn.at_m : null;
    if (!this.from || (now - this.drawn < (to?.turn && to.turn.in_m < SOON_M ? SOON : EVERY) && place === this.place && turn === this.turn)) return;
    this.turn = turn;
    this.drawn = now; this.place = place;
    const all = g.place && !this.places.some(p => p.key === place) ? [g.place, ...this.places] : this.places;
    const d = draw(where, position.speed, all, place, k => this.does.known(k), this.radius, this.held, to, this.does.lang);
    this.radius = d.radius_m;
    this.lay(where, now);
    this.does.show(d);
  }

  /** The streets of twice the map around: asked for again when it leaves them, or shows a small part of them. What is
   *  there stays meanwhile; a node that has none, or does not answer, is asked again a while later. */
  private lay(where: Where, now: number): void {
    const r = this.radius, has = this.held;
    if (has && Math.hypot(...offset(has.from, where)) + r <= has.streets.radius_m && has.streets.radius_m <= 4 * r) return;
    if (now - this.laid < (this.laying ? ASK_LONG : has ? EVERY : STREETS_AGAIN)) return;
    this.laying?.abort();
    const laying = this.laying = new AbortController(), from = { latitude: where.latitude, longitude: where.longitude };
    this.laid = now;
    this.does.streets({ ...from, radius_m: 2 * r }, laying.signal).then(streets => {
      if (this.laying !== laying) return;
      this.held = streets.why ? null : { from, streets };
      if (this.held) this.drawn = -Infinity;                          // at the next position, not five seconds later
    }, () => {}).finally(() => { if (this.laying === laying) this.laying = null; });
  }

  /** A tale is told for minutes, and the guide asks for no places meanwhile: half a map further on, they are asked for here. */
  private look(where: NonNullable<ReturnType<typeof told>>, speed: number | null, now: number): void {
    if (this.asking) { if (now - this.asking.since > ASK_LONG) { this.asking.stop.abort(); this.asking = null; } return; }
    if (now - this.asked < ASK_AGAIN || (this.from && Math.hypot(...offset(this.from, where)) < reach(speed) / 2)) return;
    const asking = this.asking = { stop: new AbortController(), since: now };
    this.asked = now;
    this.does.around(where, asking.stop.signal).then(got => { if (this.asking === asking) this.took(where, got.places); }, () => {})   // the guide says what is wrong
      .finally(() => { if (this.asking === asking) this.asking = null; });
  }
}
