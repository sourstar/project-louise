import { kept, Store } from '../store';
import type { Options } from '../types';

/** The reader's choices, kept in this browser under the names the page has
 *  always used. The scope is kept as what is OFF: a collection added since
 *  starts on, like the rest. */
export interface Prefs {
  off: string[];
  annotationsOff: string[];
  how: 'summary' | 'search';
  speed: boolean;
  searchIn: 'text' | 'images' | 'both';
  lang: string | null;               // the results' language; null: their own
  mode: string;
  limit: number;
  depth: number;
  languages: 'main' | 'extended' | 'all';   // never kept: a request, made each time
  paper: 'a4' | 'letter';
  summaryLang: string;
}

let offered: Options | null = null;
export const prefs = new Store<Prefs>({
  off: [], annotationsOff: [], how: 'summary', speed: false, searchIn: 'text', lang: null, mode: 'hybrid', limit: 10, depth: 50,
  languages: 'main', paper: 'a4', summaryLang: '',
});

const inRange = (n: unknown, l: { default: number; max: number }): number =>
  typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= l.max ? n : l.default;

/** Text where no collection has pictures to search: the page shows no switch then. */
function searchIn(o: Options): Prefs['searchIn'] {
  const v = o.image_search ? kept.get('local', 'louise-search-in') : null;
  return v === 'images' || v === 'both' ? v : 'text';
}

export function restorePrefs(o: Options): void {
  offered = o;
  const scope = kept.json<{ off?: string[]; annotations_off?: string[] }>('local', 'ask.scope');
  const counts = kept.json<{ limit?: number; rerank_depth?: number }>('local', 'ask.counts');
  const names = (all: { name: string }[], off?: string[]) => (off ?? []).filter(n => all.some(c => c.name === n));
  let off = names(o.collections, scope?.off);
  if (off.length === o.collections.length) off = [];       // all off searches nothing: start over
  const has = (v: string | null | undefined): v is string => !!v && o.result_languages.some(l => l.code === v);
  prefs.set({
    off, annotationsOff: names(o.annotations, scope?.annotations_off),
    how: kept.get('local', 'louise-how') === 'search' ? 'search' : 'summary',
    speed: kept.get('local', 'louise-speed') === 'speed',
    searchIn: searchIn(o),
    paper: kept.get('local', 'louise-paper') === 'letter' ? 'letter' : 'a4',
    limit: inRange(counts?.limit, o.limits.results), depth: inRange(counts?.rerank_depth, o.limits.rerank_depth),
    // for a question written in no language, a name alone: the reader's choice,
    // else the browser's language where the node offers it, else the node's
    summaryLang: [kept.get('local', 'louise-summary-lang'),
      ...(navigator.languages ?? []).map(l => l.slice(0, 2).toLowerCase()), o.answer_default].find(has) ?? '',
  });
}

export function choose(patch: Partial<Prefs>): void {
  prefs.set(patch);
  const p = prefs.get();
  if ('off' in patch || 'annotationsOff' in patch)
    kept.set('local', 'ask.scope', JSON.stringify({ off: p.off, annotations_off: p.annotationsOff }));
  if ('how' in patch) kept.set('local', 'louise-how', p.how);
  if ('speed' in patch) kept.set('local', 'louise-speed', p.speed ? 'speed' : 'quality');
  if ('searchIn' in patch) kept.set('local', 'louise-search-in', p.searchIn);
  if ('paper' in patch) kept.set('local', 'louise-paper', p.paper);
  if ('summaryLang' in patch) kept.set('local', 'louise-summary-lang', p.summaryLang);
  if ('limit' in patch || 'depth' in patch)
    kept.set('local', 'ask.counts', JSON.stringify({ limit: p.limit, rerank_depth: p.depth }));
}

/** null: every one, which is what the node takes for "all"; []: none. */
const chosen = (all: { name: string }[], off: string[]): string[] | null =>
  off.length ? all.map(c => c.name).filter(n => !off.includes(n)) : null;

/** What a search and its answer are both asked with. */
export function asked() {
  const p = prefs.get();
  return {
    collections: chosen(offered?.collections ?? [], p.off), annotations: chosen(offered?.annotations ?? [], p.annotationsOff),
    speed: p.speed, search_in: p.searchIn, limit: p.limit, rerank_depth: p.depth, all_languages: p.languages,
    // both kinds, unless the question itself asks for one: the node says so
    kind: 'auto',
  };
}
export const collectionsOn = (): string[] =>
  (offered?.collections ?? []).map(c => c.name).filter(n => !prefs.get().off.includes(n));
export const label = (name?: string | null): string =>
  [...(offered?.collections ?? []), ...(offered?.annotations ?? [])].find(c => c.name === name)?.label ?? name ?? '?';
