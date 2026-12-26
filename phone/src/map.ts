/** THE MAP IN THE CAR (docs/notes/client-interfaces.md §9): the reader in the middle, the places around them where they
 *  lie, the way ahead upwards, over the streets and waters the node holds (OpenStreetMap's): nobody else is asked where
 *  the reader is.
 *  What is drawn is worked out here; modules/car draws it, as the picture a car shows of what is played. */
import { reach, type Around, type Near } from './guide.ts';
import { told, type Heading, type Position } from './place.ts';

/** `now`: told of; `new`: new to somebody listening; `known`: told to all. */
export interface Mark { x: number; y: number; name: string; kind: 'now' | 'new' | 'known' }
/** `x`, `y`: from the middle, 1 being `radius_m`; `y` grows downwards. `north`: where it lies, clockwise from above;
 *  `ahead`: whether above is the way the reader goes. */
export interface Drawing { radius_m: number; ahead: boolean; north: number; marks: Mark[]; ground?: Ground }

/** What `/api/ask/streets` gives: metres east and north of where it was asked for, a line `[e, n, e, n, …]`. */
export interface Streets { radius_m: number; main: number[][]; streets: number[][]; rivers: number[][]; water: number[][][]; credit: string; why?: string }
/** The same on the drawing: thousandths of its radius, as `Mark`'s `x` and `y`. */
export type Ground = Pick<Streets, 'main' | 'streets' | 'rivers' | 'water' | 'credit'>;
export interface Held { from: Where; streets: Streets }
interface Where { latitude: number; longitude: number }

const RADII = [250, 500, 1000, 2000, 4000, 8000];
const MARKS = 12, EVERY = 5_000, ASK_AGAIN = 15_000, ASK_LONG = 15_000, STREETS_AGAIN = 60_000;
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

export function draw(at: NonNullable<ReturnType<typeof told>>, speed: number | null, places: Near[], now: string | null, known: (key: string) => boolean, was = 0, held: Held | null = null): Drawing {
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
    ...(held && { ground: ground(held, at, at.heading ?? 0, r) }) };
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
    if (!this.from || (now - this.drawn < EVERY && place === this.place)) return;
    this.drawn = now; this.place = place;
    const all = g.place && !this.places.some(p => p.key === place) ? [g.place, ...this.places] : this.places;
    const d = draw(where, position.speed, all, place, k => this.does.known(k), this.radius, this.held);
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
