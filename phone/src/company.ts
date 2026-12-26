/** THE COMPANY (docs/notes/wikidata-plugins.md "The guide in the car"): who is
 *  listening, and what each was told. The phone's reader is always one. The
 *  others are SAID by the reader, or HEARD: the node knows the voice of an
 *  account that gave its own, and of a companion who gave it on this phone
 *  (app/ask/speaker.py), and says whose a question was.
 *  A name decides what is told again, and nothing else. */
import type { Level, Memory } from './guide.ts';
import { listeners, presence } from './present.ts';
import { Store } from './store.ts';

type Told = Record<string, { level: Level; at: number }>;
export interface Other { name: string; how: 'said' | 'heard'; at: number }
/** Where it is kept between two uses. */
export interface Kept { read(): unknown; write(all: object): void }
interface All { v: 2; told: Record<string, Told>; with: Other[] }

const HOUR = 3_600_000;
/** A voice heard is here for two hours after it, a person said to be for twelve: the trip, not the next one. */
const HERE = { heard: 2 * HOUR, said: 12 * HOUR };
/** The reader's own, whatever their account is called. */
const ME = '';
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
/** An account's name as it is said: "anna.rossi" → "Anna rossi" (voice-greeting-and-speaker-id.md §1.3, A). */
export const spoken = (name: string) => { const n = name.replace(/[._-]+/g, ' ').trim(); return n.charAt(0).toUpperCase() + n.slice(1); };
const list = (names: string[]) => names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;

export class Company implements Memory {
  /** `unknown`: a voice the node knows nobody by. `told`: of how many places. */
  readonly shown = new Store<{ others: Other[]; unknown: boolean; told: number }>({ others: [], unknown: false, told: 0 });
  private readonly kept: Kept;
  private readonly me: string | null;
  private readonly now: () => number;
  private all: All;
  private trip: Told = {};
  constructor(kept: Kept, me: string | null, now: () => number = Date.now) {
    this.kept = kept; this.me = me; this.now = now;
    const was = kept.read() as Partial<All> | null;
    // the first form of the file was the reader's own tales alone
    this.all = was?.v === 2 ? { v: 2, told: was.told ?? {}, with: was.with ?? [] } : { v: 2, told: was ? { [ME]: was as Told } : {}, with: [] };
    this.show();
  }

  private here(): Other[] { const t = this.now(); return this.all.with.filter(o => t - o.at < HERE[o.how]); }
  private everyone(): string[] { return [ME, ...this.here().map(o => o.name.toLowerCase())]; }
  private show(unknown = false): void {
    this.shown.set({ others: this.here(), unknown, told: new Set(Object.values(this.all.told).flatMap(t => Object.keys(t))).size });
  }
  private save(unknown = false): void { this.kept.write(this.all); this.show(unknown); }

  /** A guide begins. Who joins later was in the car for what it told since. */
  begin(): void { this.trip = {}; this.all.with = this.here(); this.save(); }

  private join(name: string, how: Other['how']): void {
    const was = this.here().find(o => same(o.name, name));
    this.all.with = [...this.here().filter(o => o !== was), { name: was?.name ?? name, how: was?.how === 'said' ? 'said' : how, at: this.now() }];
    if (!was) {
      const own = this.all.told[name.toLowerCase()] ??= {};
      for (const [key, t] of Object.entries(this.trip)) if ((own[key]?.level ?? 0) < t.level) own[key] = t;
    }
    this.save();
  }
  say(name: string): void { const n = name.trim().slice(0, 40); if (n && !(this.me && same(n, spoken(this.me)))) this.join(n, 'said'); }
  /** Whose voice a question was: null is nobody the node knows, undefined says nothing. */
  heard({ speaker: name, companion }: { speaker?: string | null; companion?: string }): void {
    if (companion) { this.join(companion, 'heard'); return; }
    if (name) { if (this.me && same(name, this.me)) this.show(); else this.join(spoken(name), 'heard'); }
    else if (name === null) this.show(true);
  }
  /** A sentence that says who is there: done, and what is said back. null: it is none. `by`: whose voice it
   *  was, where it was not the reader's: whoever says "it's only me" is there themselves. */
  told(text: string, lang: string, by: { speaker?: string | null; companion?: string } | null): string | null {
    const p = presence(text, lang);
    if (!p) return null;
    const here = this.here();
    if (p.kind === 'left') {
      // of somebody who is not here it is no news of the car: "Napoleon left" is a question
      if (!p.names.every(n => here.some(o => same(o.name, n)))) return null;
      p.names.forEach(n => this.gone(n));
    } else {
      const voice = by?.companion ?? (by?.speaker && !(this.me && same(by.speaker, this.me)) ? spoken(by.speaker) : null);
      if (p.kind === 'are') for (const o of here) if (![...p.names, voice ?? ''].some(n => same(n, o.name))) this.gone(o.name);
      p.names.forEach(n => this.say(n));
      this.show();
    }
    return listeners(this.here().map(o => o.name), p.lang);
  }
  gone(name: string): void { this.all.with = this.here().filter(o => !same(o.name, name)); this.save(); }
  forget(): void { this.all = { v: 2, told: {}, with: [] }; this.trip = {}; this.save(); }

  // ---- what they were told: the guide's memory -------------------------------------
  /** The least any of those listening was told of it, and the last time any was; null where one was told nothing. */
  of(key: string): { level: Level; at: number } | null {
    const all = this.everyone().map(n => this.all.told[n]?.[key]);
    if (all.some(t => !t)) return null;
    return { level: Math.min(...all.map(t => t!.level)) as Level, at: Math.max(...all.map(t => t!.at)) };
  }
  set(key: string, level: Level, at: number): void {
    for (const n of this.everyone()) { const own = this.all.told[n] ??= {}; own[key] = { level: Math.max(level, own[key]?.level ?? 1) as Level, at }; }
    this.trip[key] = { level, at };
    this.save(this.shown.get().unknown);
  }
  /** Where some know the place and some do not: said to the storyteller before the question. */
  before(key: string): string {
    const name = (n: string) => n === ME ? (this.me ? spoken(this.me) : 'the driver') : this.here().find(o => o.name.toLowerCase() === n)!.name;
    const all = this.everyone(), know = all.filter(n => this.all.told[n]?.[key]), rest = all.filter(n => !this.all.told[n]?.[key]);
    if (!know.length || !rest.length) return '';
    return `Listening to you are ${list(all.map(name))}. On another trip you told ${list(know.map(name))} of the place I ask about next, and ${list(rest.map(name))} not. `
      + `Tell it in full for ${list(rest.map(name))}, and say once, in passing, that ${list(know.map(name))} may remember it.`;
  }
}
