/** THE GUIDE (docs/notes/client-interfaces.md §9): as the reader moves, it tells
 *  of the places around them, one at a time, and of none twice.
 *
 *  It has no clock of its own: every step is taken when a POSITION comes. With
 *  the screen locked, Android stops the app's timers and not its positions. */
import type { Heading, Position } from './place.ts';
import { told } from './place.ts';
import { Store } from './store.ts';

export interface Near { key: string; name: string; names?: string[]; distance_m: number; side: string | null; latitude?: number; longitude?: number }
export interface Around { places: Near[]; inside: string[]; why?: string }
/** 1: what it is and its history; 2: more of it. */
export type Level = 1 | 2;
/** What those listening were told, and when: kept on the phone. `before`: said to the storyteller
 *  where some of them know the place and some do not; '' otherwise. */
export interface Memory { of(key: string): { level: Level; at: number } | null; before(key: string): string; set(key: string, level: Level, at: number): void }
/** `nothing`: no source speaks of it. `stopped`: before a word was told. */
export type Did = 'told' | 'nothing' | 'stopped' | 'failed';
/** `goes`: more of what was just told, which is not told again. */
export interface Tale { question: string; title: string; names: string[]; goes?: boolean; before?: string }
export interface Guided { on: boolean; held: boolean; says: string; place: Near | null }
interface Does {
  around(p: NonNullable<ReturnType<typeof told>>, stop: AbortSignal): Promise<Around>;
  tell(tale: Tale): Promise<Did>;
  /** Stops what `tell` began. */
  stop(): void;
  /** A question of the reader's, a recording or a reading is going on. */
  busy(): boolean;
  memory: Memory;
  now?: () => number;
}

const PAUSE = 6_000;                // between a tale and the next: time to ask, or to say "more"
const ASK_AGAIN = 15_000, FAILED = 30_000;
const ASK_LONG = 15_000, TELL_LONG = 300_000;
const DAY = 86_400_000;
/** Faster than this the reader is driven: what is behind is gone. */
const DRIVEN = 4;

/** What can be told before it is passed: a minute of the way, 250 m on foot, 3 km at most. */
export const reach = (speed: number | null) => Math.min(3000, Math.max(250, (speed ?? 0) * 60));

/** The next place: the node's order (near and known first), one never told of
 *  before one told of another day, which is told of further. */
export function next(places: Near[], speed: number | null, memory: Memory, now: number, silent: ReadonlySet<string>): { place: Near; level: Level } | null {
  const open = places.filter(p => !silent.has(p.key) && p.distance_m <= reach(speed) && !((speed ?? 0) > DRIVEN && p.side === 'behind'));
  // new to all before new to some
  const fresh = open.find(p => !memory.of(p.key) && !memory.before(p.key)) ?? open.find(p => !memory.of(p.key));
  if (fresh) return { place: fresh, level: 1 };
  const again = open.find(p => { const m = memory.of(p.key)!; return m.level === 1 && now - m.at > DAY; });
  return again ? { place: again, level: 2 } : null;
}

export function tale(place: Near, inside: string[], level: Level): Tale {
  const at = [place.name, ...inside.filter(i => i !== place.name)].join(', ');
  const far = place.distance_m < 20 ? 'here' : place.distance_m < 1000 ? `${place.distance_m} m` : `${(place.distance_m / 1000).toFixed(1)} km`;
  return { names: [place.name, ...(place.names ?? [])], title: [place.name, far, place.side].filter(Boolean).join(' · '),
    question: level === 1 ? `What is ${at}, and what is its history?` : `What happened at ${at}, and who lived or worked there?` };
}

export class Guide {
  readonly shown = new Store<Guided>({ on: false, held: false, says: '', place: null });
  private readonly does: Does;
  private readonly now: () => number;
  private asking: { stop: AbortController; since: number } | null = null;
  private telling = 0;
  private quiet = 0;
  private wait = 0;                               // the node is not asked before this
  private silent = new Set<string>();             // no source speaks of them: not asked again on this trip
  private last: { place: Near; inside: string[] } | null = null;
  private more = false;
  constructor(does: Does) { this.does = does; this.now = does.now ?? Date.now; }

  set(on: boolean): void {
    if (on === this.shown.get().on) return;
    this.asking?.stop.abort();
    this.asking = null; this.quiet = 0; this.wait = 0; this.more = false; this.last = null; this.silent.clear();
    if (!on && this.telling) this.does.stop();
    this.shown.set({ on, held: false, place: null, says: on ? 'Waiting for your position…' : '' });
  }

  /** On hold it is silent and asks for nothing; let go, it takes the next place at once. */
  hold(held: boolean): void {
    if (!this.shown.get().on || held === this.shown.get().held) return;
    this.shown.set({ held });
    if (held) this.does.stop(); else { this.quiet = -PAUSE; this.wait = 0; }
  }

  /** On to the next place now. */
  skip(): void { const p = this.shown.get().place; if (p) this.silent.add(p.key); this.shown.set({ held: false }); this.does.stop(); this.quiet = -PAUSE; this.wait = 0; }

  /** More of the place told of last, now. */
  further(): void { if (this.last) { this.shown.set({ held: false }); this.does.stop(); this.quiet = -PAUSE; this.more = true; } }

  at(position: Position, heading: Heading | null): void {
    if (!this.shown.get().on || this.shown.get().held) return;
    const now = this.now();
    if (this.asking) { if (now - this.asking.since > ASK_LONG) this.asking.stop.abort(); return; }
    if (this.telling) { if (now - this.telling > TELL_LONG) this.does.stop(); return; }
    if (this.does.busy()) { this.quiet = now; return; }
    if (now - this.quiet < PAUSE) return;
    if (this.more && this.last) { this.more = false; void this.tell(this.last.place, this.last.inside, 2, true); return; }
    if (now < this.wait) return;
    const where = told(position, heading, now);
    if (where) void this.look(where, position.speed);
  }

  private async look(where: NonNullable<ReturnType<typeof told>>, speed: number | null): Promise<void> {
    const asking = this.asking = { stop: new AbortController(), since: this.now() };
    this.wait = this.now() + ASK_AGAIN;
    try {
      const got = await this.does.around(where, asking.stop.signal);
      if (this.asking !== asking) return;
      this.asking = null;
      if (this.does.busy() || this.shown.get().held) return;     // the reader spoke, or held it, meanwhile
      const n = next(got.places, speed, this.does.memory, this.now(), this.silent);
      if (n) await this.tell(n.place, got.inside, n.level);
      else this.shown.set({ says: got.why ?? 'Nothing new to tell of right here.', place: null });
    } catch (e) {
      if (this.asking !== asking) return;
      this.asking = null; this.wait = this.now() + FAILED;
      this.shown.set({ says: `The node did not say what is around you: ${asking.stop.signal.aborted ? 'it took too long' : e instanceof Error ? e.message : String(e)}` });
    }
  }

  private async tell(place: Near, inside: string[], level: Level, goes = false): Promise<void> {
    this.telling = this.now();
    this.shown.set({ place, says: 'Looking for what is written of it…' });
    const did = await this.does.tell({ ...tale(place, inside, level), goes, before: goes ? '' : this.does.memory.before(place.key) }).catch((): Did => 'failed');
    this.telling = 0;
    if (did === 'told') {
      this.does.memory.set(place.key, level, this.now());
      if (this.quiet >= 0) this.quiet = this.now();
    }
    if (!this.shown.get().on) return;
    if (did === 'told') { this.last = { place, inside }; this.shown.set({ says: '' }); }
    else if (did === 'nothing') {
      // the next place is looked for at once: nothing was said
      this.wait = 0;
      if (level === 1) this.silent.add(place.key); else this.does.memory.set(place.key, 2, this.now());
      this.shown.set({ says: `No source here speaks of ${place.name}${level === 2 ? ' further' : ''}.`, place: null });
    } else { this.wait = this.now() + (did === 'failed' ? FAILED : 0); this.shown.set({ says: '', place: null }); }
  }
}
