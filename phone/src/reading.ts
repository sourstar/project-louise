/** THE ANSWER READ ALOUD while it is written: each sentence is asked of the node
 *  as soon as it is whole, two at a time, and played in order. */
import type { Node } from './node.ts';
import { cut } from './sentences.ts';
import type { Voice } from './session.ts';

/** Plays one sentence to its end, or until `stop`. */
export type Play = (sound: ArrayBuffer, stop: AbortSignal) => Promise<void>;
const IN_FLIGHT = 2;

export class Reading implements Voice {
  private readonly node: Node;
  private readonly play: Play;
  private readonly says: (state: { speaking: boolean; failed?: string }) => void;
  private now: { id: string; at: number; text: string; ended: boolean; pieces: string[]; stop: AbortController; more: () => void } | null = null;
  constructor(node: Node, play: Play, says: (state: { speaking: boolean; failed?: string }) => void) { this.node = node; this.play = play; this.says = says; }

  get speaking(): boolean { return this.now !== null; }
  grew(text: string): void { this.take(text, false); }
  ended(text: string): void { this.take(text, true); }
  /** A finished answer, read from its beginning. */
  read(text: string): void { this.stop(); this.take(text, true); }
  stop(): void {
    const r = this.now;
    this.now = null;
    if (r) { r.stop.abort(); r.more(); this.says({ speaking: false }); }
  }

  private take(text: string, ended: boolean): void {
    let r = this.now;
    if (!r) {
      r = this.now = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 8), at: 0, text: '', ended: false, pieces: [], stop: new AbortController(), more: () => {} };
      void this.run(r);
    }
    const got = cut(text, r.at, ended);
    Object.assign(r, { text, ended, at: got.at });
    r.pieces.push(...got.pieces);
    r.more();
  }

  private async run(r: NonNullable<Reading['now']>): Promise<void> {
    const live = () => this.now === r;
    const sounds: Promise<ArrayBuffer | null>[] = [];
    const next = () => {               // sentence n is asked only when it is known whether it is the last
      const n = sounds.length;
      if (n >= r.pieces.length || (n === r.pieces.length - 1 && !r.ended && n > 0)) return false;
      const sound = this.node.speak({ text: r.pieces[n]!, lang: null, context: r.text, reading: r.id, n, last: r.ended && n === r.pieces.length - 1 }, r.stop.signal);
      sound.catch(() => {});           // said where it is waited for
      sounds.push(sound);
      return true;
    };
    this.says({ speaking: true });
    try {
      for (let n = 0; live(); n++) {
        while (n >= sounds.length && !next()) {
          if (r.ended && n >= r.pieces.length) { if (live()) { this.now = null; this.says({ speaking: false }); } return; }
          await new Promise<void>(go => { r.more = go; });
          if (!live()) return;
        }
        while (sounds.length < n + IN_FLIGHT && next());
        const sound = await sounds[n]!;
        while (live() && sounds.length < n + 1 + IN_FLIGHT && next());
        if (sound && live()) await this.play(sound, r.stop.signal);
      }
    } catch (e) {
      if (!live()) return;
      this.now = null; r.stop.abort();
      this.says({ speaking: false, failed: e instanceof Error ? e.message : String(e) });
    }
  }
}
