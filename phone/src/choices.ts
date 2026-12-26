/** WHAT IS SEARCHED, AND HOW: the web Ask page's own choices (gui/src/ask/prefs.ts),
 *  asked of the node in the same words. Kept on the phone. The scope is kept as
 *  what is OFF: a collection added since starts on, like the rest. */
import type { Options } from '../../gui/src/types';
import { Store } from './store.ts';

export interface Chosen {
  off: string[]; annotationsOff: string[];
  how: 'summary' | 'search'; speed: boolean; searchIn: 'text' | 'images' | 'both';
  lang: string | null;                      // the answer's language; null: the question's
  mode: 'hybrid' | 'fts' | 'dense' | 'catalog'; limit: number; depth: number;
  turns: boolean;                           // said aloud on the way to a place
  voice: string | null;                     // for a reader with no account (voices.ts); null: the node's
  languages: 'main' | 'extended' | 'all';   // never kept: a request, made each time
}
export interface File { read(): unknown; write(all: object): void }
const FIRST: Chosen = { off: [], annotationsOff: [], how: 'summary', speed: false, searchIn: 'text', lang: null, mode: 'hybrid', limit: 10, depth: 50, voice: null, turns: true, languages: 'main' };
const one = <T,>(v: unknown, of: readonly T[], or: T): T => (of.includes(v as T) ? v as T : or);
const names = (v: unknown): string[] => (Array.isArray(v) ? v.filter((n): n is string => typeof n === 'string') : []);
/** null: every one, which is what the node takes for "all"; []: none. */
const on = (all: { name: string }[], off: string[]): string[] | null =>
  (all.some(c => off.includes(c.name)) ? all.map(c => c.name).filter(n => !off.includes(n)) : null);

export class Choices {
  readonly shown = new Store<Chosen>(FIRST);
  private readonly file: File;
  private readonly locale: string;
  private given: Options | null = null;
  constructor(file: File, locale: string) {
    this.file = file; this.locale = locale.split('-')[0]!.toLowerCase();
    const k = (file.read() ?? {}) as Partial<Record<keyof Chosen, unknown>>;
    const n = (v: unknown, or: number) => (Number.isInteger(v) && (v as number) > 0 ? v as number : or);
    this.shown.set({ off: names(k.off), annotationsOff: names(k.annotationsOff), how: one(k.how, ['summary', 'search'], 'summary'), speed: k.speed === true,
      searchIn: one(k.searchIn, ['text', 'images', 'both'], 'text'), lang: typeof k.lang === 'string' ? k.lang : null,
      mode: one(k.mode, ['hybrid', 'fts', 'dense', 'catalog'], 'hybrid'), limit: n(k.limit, FIRST.limit), depth: n(k.depth, FIRST.depth), voice: typeof k.voice === 'string' ? k.voice : null, turns: k.turns !== false });
  }

  /** What the node offers: a choice it does not know goes back to the first. */
  offered(o: Options): void {
    this.given = o;
    const p = this.shown.get();
    this.shown.set({ off: o.collections.every(c => p.off.includes(c.name)) ? [] : p.off,       // all off searches nothing: start over
      searchIn: o.image_search ? p.searchIn : 'text', lang: o.result_languages.some(l => l.code === p.lang) ? p.lang : null,
      limit: p.limit <= o.limits.results.max ? p.limit : o.limits.results.default, depth: p.depth <= o.limits.rerank_depth.max ? p.depth : o.limits.rerank_depth.default });
  }

  choose(patch: Partial<Chosen>): void {
    this.shown.set(patch);
    const { languages: _, ...kept } = this.shown.get();
    this.file.write(kept);
  }
  /** On or off; the last collection stays on: with none there is nothing to search. */
  flip(which: 'off' | 'annotationsOff', name: string): void {
    const off = this.shown.get()[which], now = off.includes(name) ? off.filter(n => n !== name) : [...off, name];
    if (which === 'off' && this.given?.collections.every(c => now.includes(c.name))) return;
    this.choose({ [which]: now });
  }

  private scope() {
    const p = this.shown.get();
    return { collections: on(this.given?.collections ?? [], p.off), annotations: on(this.given?.annotations ?? [], p.annotationsOff) };
  }
  private asked() {
    const p = this.shown.get();
    return { ...this.scope(), speed: p.speed, search_in: p.searchIn, limit: p.limit, rerank_depth: p.depth, all_languages: p.languages };
  }
  /** The guide's tale is told from the collections chosen, and by its own rules. */
  search(tale: boolean): object {
    const p = this.shown.get();
    return tale ? this.scope() : { ...this.asked(), quick: p.speed, mode: p.mode, show_in: p.lang };
  }
  answer(tale: boolean): object {
    const { lang } = this.shown.get(), or = this.given?.result_languages.some(l => l.code === this.locale) ? this.locale : null;
    return tale ? this.scope() : { ...this.asked(), answer_lang: lang, default_lang: or };
  }
  /** A question said aloud is always answered: a list is not heard. */
  answers(spoken: boolean): boolean { return spoken || this.shown.get().how === 'summary'; }

  /** The choices in a line, for the closed panel. */
  says(): string {
    const p = this.shown.get(), all = this.given?.collections ?? [], some = on(all, p.off);
    const which = !some ? 'All collections' : some.length === 1 ? all.find(c => c.name === some[0])!.label : `${some.length} of ${all.length} collections`;
    return [which, p.how === 'search' && 'search only', p.speed ? 'speed' : 'quality', p.searchIn !== 'text' && (p.searchIn === 'images' ? 'images' : 'text and images'),
      p.lang && this.given?.result_languages.find(l => l.code === p.lang)?.name].filter(Boolean).join(' · ');
  }
}
