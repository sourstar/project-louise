/** ANOTHER APP SHOWS THE WAY (docs/notes/client-interfaces.md §9): Google Maps, or any navigation app, runs beside
 *  Louise. While it speaks she is silent, and what it broke into is read again; the turns are its own to say.
 *  Android says that a navigation app speaks, not which one nor what (modules/car, Guidance.kt). */
import type { Play } from './reading.ts';

/** It shows the way still, this long after it last spoke: a motorway has few turns. */
const SHOWS = 45 * 60_000;

/** Google Maps, driving there: the place where it is known, or the words typed. Google learns where to, and nothing
 *  else: opened at the reader's own press and at no other time. */
export const inMaps = (to: { latitude: number; longitude: number } | string): string =>
  `google.navigation:mode=d&q=${typeof to === 'string' ? encodeURIComponent(to) : `${to.latitude},${to.longitude}`}`;

export class Guidance {
  private on = false;
  private last = -Infinity;
  private waiting = new Set<() => void>();
  private readonly now: () => number;
  constructor(now: () => number = Date.now) { this.now = now; }

  set(on: boolean): void {
    this.on = on; this.last = this.now();
    for (const w of [...this.waiting]) w();
  }
  /** The way was given to it: from now on it shows it. */
  given(): void { this.last = this.now(); }
  /** Whether it shows the way: the turns are not said twice. */
  get shows(): boolean { return this.on || this.now() - this.last < SHOWS; }

  private next(stop: AbortSignal): Promise<void> {
    return new Promise(done => {
      const end = () => { this.waiting.delete(end); stop.removeEventListener('abort', end); done(); };
      this.waiting.add(end); stop.addEventListener('abort', end);
    });
  }
  /** `play`, but never over an instruction: the sound waits for its end, or is played again from its start. */
  yields(play: Play): Play {
    return async (sound, stop) => {
      while (!stop.aborted) {
        while (this.on && !stop.aborted) await this.next(stop);
        if (stop.aborted) return;
        const mine = new AbortController(), cut = () => { if (this.on) mine.abort(); }, end = () => mine.abort();
        this.waiting.add(cut); stop.addEventListener('abort', end);
        try { await play(sound, mine.signal); } finally { this.waiting.delete(cut); stop.removeEventListener('abort', end); }
        if (!mine.signal.aborted) return;
      }
    };
  }
}
