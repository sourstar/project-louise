/** WHICH VOICE READS ALOUD: the node's voices the reader may choose from, and the one kept with their account, so
 *  that the web page and the app read in the same one. With no account the phone keeps it, and says it with each
 *  sentence. A node that offers no choice shows none. */
import type { Choices } from './choices.ts';
import type { Node, Offered } from './node.ts';
import { Store } from './store.ts';

/** `now`: null, the one the node takes by itself. */
export interface Choice { list: Offered['voices']; now: string | null; failed: string }

export class Voices {
  readonly shown = new Store<Choice>({ list: [], now: null, failed: '' });
  private readonly node: Node;
  private readonly choices: Choices;
  private account = false;
  private turn = 0;
  constructor(node: Node, choices: Choices) { this.node = node; this.choices = choices; }

  private took(o: Offered): void {
    this.account = o.account !== null;
    const kept = this.account ? o.account!.voice : this.choices.shown.get().voice, now = o.voices.some(v => v.voice === kept) ? kept : null;
    this.node.voice = this.account ? null : now;
    this.shown.set({ list: o.voices, now, failed: '' });
  }
  /** What cannot be asked for is not shown; reading aloud goes on in the node's own. */
  async load(): Promise<void> {
    const turn = ++this.turn, got = await this.node.voices().catch(() => null);
    if (got && turn === this.turn) this.took(got);
  }
  /** True once it is kept; refused, the one before stays, and why is said. */
  async choose(voice: string | null): Promise<boolean> {
    const turn = ++this.turn, { list } = this.shown.get();
    try {
      if (this.account) { const got = await this.node.chooseVoice(voice); if (turn === this.turn) this.took(got); }
      else { this.choices.choose({ voice }); this.took({ voices: list, default: null, account: null }); }
      return turn === this.turn;
    } catch (e) {
      if (turn === this.turn) this.shown.set({ failed: `The voice was not kept: ${e instanceof Error ? e.message : String(e)}` });
      return false;
    }
  }
}
