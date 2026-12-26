/** THE WAY TO A PLACE (docs/notes/client-interfaces.md §9): the line the node found on its own roads, how far along it
 *  the reader is, the turn that comes next, and what lies along the rest of it, in the order it is passed.
 *
 *  As the guide, it has no clock: every step is taken when a position comes. Where the reader goes is kept nowhere. */
import { reach, type Around, type Near } from './guide.ts';
import { offset } from './map.ts';
import type { Position } from './place.ts';
import { Store } from './store.ts';
import type { Turn } from './turns.ts';

interface Where { latitude: number; longitude: number }
export interface Place extends Where { key: string; name: string; inside: string[]; distance_m: number }
/** What `/api/ask/route` gives: `line`, `[latitude, longitude]` each. */
export interface Route { line: [number, number][]; turns?: (Omit<Turn, 'at_m'> & { at: number })[]; length_m?: number; seconds?: number; to?: Place | null; others?: Place[]; why?: string }
/** `left_m`, `left_s`: of the way still to go. */
export interface Going { name: string; says: string; found: boolean; to: Place | null; others: Place[]; left_m: number; left_s: number;
  /** The next turn, and how far it is. */ turn: (Turn & { in_m: number }) | null }
interface Does {
  route(from: Where, to: { name: string } | Where, stop: AbortSignal): Promise<Route>;
  /** Told once of what was asked for: the place and its way, or the name nobody knows, or why there is no way. */
  answered(a: { to: string; length_m: number; seconds: number } | { unknown: string } | { why: string }): void;
  /** At every position on the way: the turns of it, how far along it the reader is, in metres, and how fast. */
  turns?(all: Turn[], passed: number, speed: number | null): void;
  /** Another way than the one before, or none: what was made ready for its turns is of no use. */
  other?(): void;
  now?: () => number;
}

/** Off the line by this and the phone's own error, or against it, for this long: the way is found again from there,
 *  `ROUND` after the last time at the soonest. */
const OFF_M = 50, OFF_MS = 5_000, ROUND = 10_000, AGAIN = 30_000, ASK_LONG = 115_000;
/** Against it: going the other way by more than these degrees, faster than this. */
const AGAINST = 120, GOING = 3;
/** Far from its end the way is found again only to a point of the old one this far on, which takes a second or two and
 *  not half a minute; nearer than twice this, to its end. */
const JOIN_M = 15_000;
/** This near the end the reader is there. */
const THERE_M = 120;
/** Beside the way: what a passenger sees, or could turn off for. */
const BESIDE_M = 1500;
/** The best of what lies along it, by the node's order; they are told of in the order they are passed. */
const BEST = 14;
const NONE: Going = { name: '', says: '', found: false, to: null, others: [], left_m: 0, left_s: 0, turn: null };

/** Along the line, in metres from its start, and beside it (right of it above 0), of the point's nearest on `from`..`to`. */
export function along(line: [number, number][], sums: number[], p: Where, from = 0, to = Infinity): { at: number; beside: number; k: number } {
  let best = { at: 0, beside: Infinity, k: 0 };
  for (let k = 0; k + 1 < line.length; k++) {
    if (sums[k + 1]! < from || sums[k]! > to) continue;
    const a = { latitude: line[k]![0], longitude: line[k]![1] }, [x, y] = offset(a, p), [e, n] = offset(a, { latitude: line[k + 1]![0], longitude: line[k + 1]![1] });
    const long = Math.hypot(e, n), t = long ? Math.max(0, Math.min(1, (x * e + y * n) / long ** 2)) : 0, far = Math.hypot(x - t * e, y - t * n);
    if (far < Math.abs(best.beside)) best = { at: sums[k]! + t * long, beside: x * n - y * e < 0 ? -far : far, k };
  }
  return best;
}
/** The way from one point to the next, in degrees from north. */
function bearing(a: [number, number], b: [number, number]): number {
  const [e, n] = offset({ latitude: a[0], longitude: a[1] }, { latitude: b[0], longitude: b[1] });
  return Math.atan2(e, n) * 180 / Math.PI;
}
export function lengths(line: [number, number][]): number[] {
  const out = [0];
  for (let k = 1; k < line.length; k++) out.push(out[k - 1]! + Math.hypot(...offset({ latitude: line[k - 1]![0], longitude: line[k - 1]![1] }, { latitude: line[k]![0], longitude: line[k]![1] })));
  return out;
}

export class Way {
  readonly shown = new Store<Going>(NONE);
  private readonly does: Does;
  private readonly now: () => number;
  private want: { names: string[] } | Where | null = null;
  private line: [number, number][] = [];
  private sums: number[] = [];
  private seconds = 0;
  private passed = 0;
  private near = 0;
  private marked: Turn[] = [];
  private failed = false;
  private speed: number | null = null;
  private off = 0;
  private asked = -Infinity;
  private asking: { stop: AbortController; since: number } | null = null;
  private first = false;
  constructor(does: Does) { this.does = does; this.now = does.now ?? Date.now; }

  /** To a place by the names it may have, or to one of the `others`. The way is asked for at the next position. */
  to(where: string[] | Place): void {
    const was = this.shown.get();
    this.end();
    const name = Array.isArray(where) ? where[0]! : where.name;
    this.want = Array.isArray(where) ? { names: where } : where; this.first = true;
    this.shown.set({ name, says: 'Looking for the way…', ...(!Array.isArray(where) && { to: where, others: [...(was.to ? [was.to] : []), ...was.others].filter(o => o.key !== where.key) }) });
  }

  end(): void {
    this.asking?.stop.abort(); this.asking = null;
    this.want = null; this.line = []; this.sums = []; this.marked = []; this.failed = false; this.does.other?.(); this.passed = this.near = this.off = 0; this.asked = -Infinity;
    this.shown.set(NONE);
  }

  /** The rest of the way from here, or null. */
  rest(): [number, number][] | null { return this.line.length ? this.line.slice(this.near) : null; }

  at(position: Position | null): void {
    if (!this.want || !position) return;
    const now = this.now(), here = { latitude: position.latitude, longitude: position.longitude };
    this.speed = position.speed;
    if (this.asking && now - this.asking.since > ASK_LONG) this.asking.stop.abort();
    if (!this.line.length) { if (!this.asking && now - this.asked >= AGAIN) void this.find(here); return; }
    const total = this.sums.at(-1)!, off = OFF_M + Math.min(100, position.accuracy ?? 0);
    // the stretch ahead first: a way may pass twice by one place
    let on = along(this.line, this.sums, here, this.passed - 300, this.passed + 5000);
    if (Math.abs(on.beside) > off) on = along(this.line, this.sums, here);
    const end = this.line.at(-1)!;
    if (total - on.at < THERE_M && Math.hypot(...offset(here, { latitude: end[0], longitude: end[1] })) < THERE_M + off) {
      const { to, name } = this.shown.get();
      this.end();
      this.shown.set({ says: `You are there: ${to?.name ?? name}.` });
      return;
    }
    if (Math.abs(on.beside) <= off && !this.against(position, on.k)) {
      this.off = 0; this.passed = on.at; this.near = on.k;
      const left = Math.max(0, total - on.at);
      this.shown.set({ left_m: Math.round(left), left_s: Math.round(this.seconds * left / total), says: '', turn: this.turn(on.at) });
      this.does.turns?.(this.marked, on.at, position.speed);
    } else if (!this.off) { this.off = now; this.shown.set({ turn: null }); }
    else if (now - this.off >= OFF_MS && !this.asking && now - this.asked >= (this.failed ? AGAIN : ROUND)) void this.find(here);
  }

  private turn(at: number): Going['turn'] { const t = this.marked.find(m => m.at_m > at); return t ? { ...t, in_m: Math.round(t.at_m - at) } : null; }
  private against(p: Position, k: number): boolean {
    if (p.course === null || p.course === undefined || (p.speed ?? 0) < GOING) return false;
    return Math.abs(((p.course - bearing(this.line[k]!, this.line[k + 1]!) + 540) % 360) - 180) > AGAINST;
  }
  /** The way found, and where it meets the old one again what is left of that. Null: it meets it going back. */
  private spliced(got: Route, k: number): Route | null {
    const a = got.line.at(-2)!, b = got.line.at(-1)!, line = this.line, first = got.line.length;
    if (Math.abs(((bearing(a, b) - bearing(line[k]!, line[k + 1]!) + 540) % 360) - 180) > AGAINST) return null;
    const sums = this.sums, share = (sums.at(-1)! - sums[k]!) / sums.at(-1)!;
    const turns = this.marked.flatMap(({ at_m, ...t }) => { const at = sums.findIndex(s => Math.abs(s - at_m) < 0.01); return at > k ? [{ ...t, at: first + at - k - 1 }] : []; });
    return { line: [...got.line, ...line.slice(k + 1)], turns: [...(got.turns ?? []), ...turns],
      length_m: (got.length_m ?? 0) + sums.at(-1)! - sums[k]!, seconds: (got.seconds ?? 0) + this.seconds * share };
  }

  private async find(here: Where): Promise<void> {
    const asking = this.asking = { stop: new AbortController(), since: this.now() }, want = this.want!, first = this.first;
    this.asked = this.now();
    if (!first) this.shown.set({ says: 'Finding the way again…' });
    try {
      let got: Route | null = null;
      const ask = (to: { name: string } | Where) => this.does.route(here, to, asking.stop.signal);
      if ('names' in want) { for (const name of want.names) { got = await ask({ name }); if (this.asking !== asking) return; if (got.to) break; } } else {
        const k = !first && this.sums.at(-1)! - this.passed > 2 * JOIN_M ? this.sums.findIndex(s => s >= this.passed + JOIN_M) : -1;
        if (k > 0 && k < this.line.length - 1) {
          const part = await ask({ latitude: this.line[k]![0], longitude: this.line[k]![1] });
          if (this.asking !== asking) return;
          if (part.line.length > 1) got = this.spliced(part, k);
        }
        got ??= await ask({ latitude: want.latitude, longitude: want.longitude });
      }
      if (this.asking !== asking || !got) return;
      this.asking = null;
      const name = this.shown.get().name;
      if ('names' in want && !got.to) { this.end(); this.shown.set({ says: got.why ?? '' }); this.does.answered({ unknown: name }); return; }
      if (!got.line.length) {
        // a way that was there stays; one that never was is given up, with why
        if (!first) { this.failed = true; this.shown.set({ says: got.why ?? '' }); return; }
        const others = got.others ?? this.shown.get().others, why = got.why ?? 'There is no way.';
        this.end(); this.shown.set({ says: why, others }); this.does.answered({ why }); return;
      }
      if (got.to) { this.want = got.to; this.shown.set({ to: got.to, name: got.to.name, others: got.others ?? [] }); }
      this.line = got.line; this.sums = lengths(got.line); this.failed = false; this.does.other?.();
      this.marked = (got.turns ?? []).map(({ at, ...t }) => ({ ...t, at_m: this.sums[at] ?? 0 })); this.seconds = got.seconds ?? 0; this.passed = this.near = this.off = 0; this.first = false;
      this.shown.set({ found: true, says: '', left_m: got.length_m ?? 0, left_s: this.seconds });
      if (first) this.does.answered({ to: this.shown.get().name, length_m: got.length_m ?? 0, seconds: this.seconds });
    } catch (e) {
      if (this.asking !== asking) return;
      this.asking = null; this.failed = true;
      this.shown.set({ says: `The node did not find the way: ${asking.stop.signal.aborted ? 'it took too long' : e instanceof Error ? e.message : String(e)}. It is asked again.` });
    }
  }

  /** Where to look for what comes next: half of what can be told before it is passed, along the way. */
  ahead(from: Where): Where {
    if (!this.line.length || this.off) return from;
    const at = Math.min(this.sums.at(-1)!, this.passed + reach(this.speed) / 2), k = Math.max(1, this.sums.findIndex(s => s >= at));
    const a = this.line[k - 1]!, b = this.line[k]!, long = this.sums[k]! - this.sums[k - 1]!, t = long ? (at - this.sums[k - 1]!) / long : 0;
    return { latitude: a[0] + t * (b[0] - a[0]), longitude: a[1] + t * (b[1] - a[1]) };
  }

  /** Of the places around, the best along the way ahead, in the order they are passed, as they lie from the reader. */
  sorted(got: Around, from: Where): Around {
    if (!this.line.length || this.off) return got;
    const on = got.places.flatMap(p => {
      if (p.latitude === undefined || p.longitude === undefined) return [];
      const a = along(this.line, this.sums, { latitude: p.latitude, longitude: p.longitude }, this.passed, this.passed + 2 * reach(this.speed));
      const m = Math.hypot(...offset(from, { latitude: p.latitude, longitude: p.longitude })), distance_m = Math.round(m / 10) * 10;
      // what lies behind the reader is nearest to the way at the reader
      if (Math.abs(a.beside) > BESIDE_M || (a.at <= this.passed + 1 && m > 150)) return [];
      return [{ at: a.at, p: { ...p, distance_m, side: Math.abs(a.beside) < 60 ? 'ahead' : a.beside > 0 ? 'to the right' : 'to the left' } satisfies Near }];
    }).slice(0, BEST).sort((a, b) => a.at - b.at);
    return { ...got, places: on.map(o => o.p) };
  }
}
