/** THE QUESTION: asked, searched, answered, followed up, stopped. The same jobs,
 *  in the same order, as the web interface's Ask page (gui/src/ask/session.ts). */
import type { Hit, SearchAnswer, Turn } from '../../gui/src/types';
import { follow, type End, type Listener } from './job.ts';
import type { Did, Tale } from './guide.ts';
import type { JobKind, Node } from './node.ts';
import { Store } from './store.ts';

export interface Shown {
  question: string;
  phase: 'none' | 'searching' | 'answering' | 'done' | 'stopped';
  hits: Hit[];
  answer: string;
  read: number | null;          // how many sources the answer was given
  notice: string;
  near: string;                 // the sentence that said where the reader is, where one was sent
  asAsked: string;              // why the node could not make the question stand alone, in its words
  searchedAs: string;           // the question as searched, where it differs from the words asked
}
const NOTHING: Shown = { question: '', phase: 'none', hits: [], answer: '', read: null, notice: '', near: '', searchedAs: '', asAsked: '' };
const found = (r: SearchAnswer) => ({ searchedAs: r.searched_as ?? '', asAsked: r.condense?.by.startsWith('as asked') ? r.condense.by : '', hits: r.lists.flatMap(l => l.hits).sort((a, b) => a.place - b.place) });
const TURNS = 6, ANSWER_CHARS = 20000;
/** A fact is cited by no number: a "[reference]" the model writes all the same is taken out. */
const uncited = (t: string) => t.replace(/\[reference\](?=\s*\[\d)/gi, '').replace(/[ \t]?\[reference\]/gi, '');

/** As names are compared: no accents, no case. */
const bare = (t: string) => t.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
/** Whether a source speaks of a thing by one of its names. */
export const speaks = (hits: Hit[], names: string[]) => {
  const all = names.map(bare).filter(n => n.length > 2);
  return hits.some(h => { const t = bare(`${h.title ?? ''}\n${h.text ?? ''}`); return all.some(n => t.includes(n)); });
};

/** What is read aloud, told as it is written. */
export interface Voice { grew(text: string): void; ended(text: string): void; stop(): void }

/** What is searched and how, in the node's words (choices.ts). */
export interface Asks { search(tale: boolean): object; answer(tale: boolean): object; answers(spoken: boolean): boolean }
const PLAIN: Asks = { search: () => ({}), answer: () => ({}), answers: () => true };

/** Where the reader is, in a sentence: '' where they do not share it. Never rejects. */
export type Where = (stop: AbortSignal) => Promise<string>;

export class Session {
  readonly shown = new Store<Shown>(NOTHING);
  private readonly node: Node;
  private readonly voice: Voice;
  private readonly where: Where;
  private readonly asks: Asks;
  private turns: Turn[] = [];
  private live: { stop: AbortController; jobs: string[] } | null = null;
  constructor(node: Node, voice: Voice, where: Where = async () => '', asks: Asks = PLAIN) { this.node = node; this.voice = voice; this.where = where; this.asks = asks; }

  get follows(): boolean { return this.turns.length > 0; }

  /** The next question stands alone, on an empty screen. */
  forget(): void { this.stop(); this.turns = []; this.shown.set(NOTHING); }

  /** Stopped ON THE NODE too; what was already shown stays. */
  stop(): void {
    const live = this.live;
    this.live = null;
    this.voice.stop();
    if (!live) return;
    live.stop.abort();
    for (const id of live.jobs) void this.node.cancelJob(id);
    this.shown.set({ phase: 'stopped', notice: '' });
  }

  /** A place told of aloud by the guide, in the reader's language: a subject of its own, which the
   *  reader's next question follows; more of it follows what was said. Nothing is shown or said where no source speaks of it. */
  tell(tale: Tale, lang: string): Promise<Did> { return this.ask(tale.question, { spoken: true, tale, lang }); }

  /** `spoken`: its answer is read aloud. */
  async ask(question: string, { spoken = false, tale, lang }: { spoken?: boolean; tale?: Tale; lang?: string } = {}): Promise<Did> {
    const q = question.trim();
    if (!q) return 'stopped';
    this.stop();
    const live = this.live = { stop: new AbortController(), jobs: [] as string[] }, mine = () => this.live === live;
    const fresh: Shown = { ...NOTHING, question: tale?.title ?? q, phase: 'searching' };
    if (!tale) this.shown.set(fresh);
    const over = (): Did => (raw.trim() ? 'told' : 'stopped');
    let searchId: string | null = null, raw = '';
    try {
      // WHERE THE READER IS goes before the question as a turn of the conversation: the node, which
      // already rewrites a follow-up to stand alone, makes "what happened here?" searchable the same
      // way. It is this question's alone: the next one says it again, from where the reader is then.
      const near = tale ? '' : await this.where(live.stop.signal);
      if (!mine()) return over();
      const understood = (said: string) => [{ role: 'user', content: said }, { role: 'assistant', content: 'Understood.' }] as Turn[];
      const here = near ? understood(near) : [];
      const history = tale ? (tale.goes ? this.turns.slice(-TURNS) : tale.before ? understood(tale.before) : []) : [...this.turns.slice(here.length - TURNS), ...here];
      if (near) this.shown.set({ near });
      let result: SearchAnswer | null = null;
      const searched = await this.run(live, 'search', { search: { ...this.asks.search(!!tale), query: q, history: tale ? [] : history, kind: tale ? 'facts' : 'auto' } }, (kind, data) => {
        if (kind !== 'result') return;
        const d = data as { result: SearchAnswer; search_id: string | null };
        searchId = d.search_id;
        result = d.result;
        if (!tale) this.shown.set(found(d.result));
      });
      if (!mine()) return over();
      if (searched.state !== 'done') { this.dropped('search', searched); return 'failed'; }
      if (tale) {
        const got: Partial<Shown> = result ? found(result) : {};
        if (!speaks(got.hits ?? [], tale.names)) { this.live = null; this.shown.set({ notice: '' }); return 'nothing'; }
        this.shown.set({ ...fresh, ...got });
      }
      if (!tale && !this.asks.answers(spoken)) { this.shown.set({ phase: 'done', notice: '' }); this.live = null; return 'told'; }
      this.shown.set({ phase: 'answering' });
      const ended = await this.run(live, 'answer', { answer: { ...this.asks.answer(!!tale), messages: [...history, { role: 'user', content: q }], search_id: searchId, kind: tale ? 'facts' : 'auto', ...(tale ? { style: 'tale' } : {}), ...(lang ? { answer_lang: lang } : {}) } }, (kind, data) => {
        if (kind === 'read') this.shown.set({ read: (data as { count: number }).count });
        if (kind !== 'delta') return;
        raw += (data as { text: string }).text;
        const answer = uncited(raw);
        this.shown.set({ answer });
        if (spoken) this.voice.grew(answer);
      });
      if (!mine()) return over();
      const answer = uncited(raw);
      if (spoken) this.voice.ended(answer);
      if (ended.state !== 'done') { this.dropped('answer', ended); return raw.trim() ? 'told' : 'failed'; }
      // only an answer that ended whole joins the conversation
      if (answer.trim()) this.turns = [...(tale && !tale.goes ? [] : this.turns), { role: 'user', content: q } as Turn, { role: 'assistant', content: answer.slice(0, ANSWER_CHARS) } as Turn].slice(-2 * TURNS);
      this.shown.set({ phase: 'done', notice: '' });
      this.live = null;
      return 'told';
    } catch (e) {
      if (!mine()) return over();
      this.dropped('question', { state: 'failed', reason: e instanceof Error ? e.message : String(e) });
      return raw.trim() ? 'told' : 'failed';
    }
  }

  private dropped(what: string, end: End): void {
    this.live = null;
    this.shown.set({ phase: 'stopped', notice: `The ${what} was dropped: ${end.reason || 'no reason given'}.` });
  }

  private async run(live: { stop: AbortController; jobs: string[] }, kind: JobKind, body: object, heard: (kind: string, data: unknown) => void): Promise<End> {
    const id = await this.node.startJob({ kind, ...body });
    if (this.live !== live) { void this.node.cancelJob(id); return { state: 'cancelled' }; }   // stopped while it started
    live.jobs = [id];
    const say = (notice: string) => { if (this.live === live) this.shown.set({ notice }); };
    const stuck = (d: { quiet_s?: number; where?: string }) => say(`The ${kind} has made no progress for ${Math.round(d.quiet_s ?? 0)} s (last step: ${d.where ?? '?'}); still waiting on the node.`);
    const on: Listener = {
      lost: () => say(`Connection to the node lost: trying again. The ${kind} keeps running there.`),
      back: () => say(''),
      event: e => {
        if (this.live !== live) return;
        if (e.kind === 'stuck') stuck(e.data as object);
        else if (e.kind === 'status') { if ((e.data as { stuck?: boolean }).stuck) stuck(e.data as object); }
        else if (e.kind === 'moving') say('');
        else heard(e.kind, e.data);
      },
    };
    return follow(this.node, id, on, live.stop.signal);
  }
}
