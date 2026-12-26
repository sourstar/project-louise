/** A QUESTION ASKED WHERE THE SCREEN IS NOT SEEN: the notification's "Ask" on the
 *  locked screen, or the car's (modules/car, EarService.kt). What the screen would
 *  say is said by three tones, and the phone is kept from sleeping until it is answered. */
import type { Tone } from './car.ts';

interface Does { tone(name: Tone): void; awake(on: boolean): void; now?: () => number }
/** The microphone, and each step after it, takes a moment to say that it is at work. */
const STARTS = 5_000;

export class Ear {
  private readonly does: Does;
  private since = 0;                         // 0: what is asked now was asked on the screen
  constructor(does: Does) { this.does = does; }
  private now(): number { return (this.does.now ?? Date.now)(); }
  get on(): boolean { return this.since > 0; }

  begin(): void { this.since = this.now(); this.does.awake(true); }
  tone(name: Tone): void { if (this.on) { this.since = this.now(); this.does.tone(name); } }
  /** Asked at every position: once nothing is at work any more, the phone may sleep. */
  rest(busy: boolean): void {
    if (this.on && busy) this.since = this.now();
    else if (this.on && this.now() - this.since > STARTS) this.end();
  }
  end(): void { if (this.on) { this.since = 0; this.does.awake(false); } }
}
