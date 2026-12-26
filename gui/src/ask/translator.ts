import { useCallback, useSyncExternalStore } from 'react';
import { flushSync } from 'react-dom';
import * as api from '../api';
import { Store } from '../store';

/** WHAT IS SHOWN IN ANOTHER LANGUAGE, one queue in the order of reading
 *  (operator, 2026-10-21; 05 §5.4). The model writes one translation at a time,
 *  so what matters is which text it writes next:
 *
 *    0  the open reader's screen: a click moves the model there at once;
 *    1  the screens beyond it, then a screen ahead in the scroll's direction;
 *    2  the answer;
 *    3  the entries on screen, and a screen ahead in the scroll's direction;
 *    4  every entry's visible text, by rank: the title, the chapter, the part
 *       of the passage its clamp shows;
 *    5  behind each entry, by rank: the rest of its passage, then what the
 *       reader would show first if it were opened.
 *
 *  New work of an earlier rank (a click, a scroll) stops the request in flight;
 *  what that one had finished stays, the rest is asked again later.
 *
 *  A translation is kept by (language, text) and shown wherever that text is
 *  drawn: a component asks for its text (`useTranslated`) and says where it
 *  stands on the page (`addUnit`); nothing here writes into the page. */

export interface Shown { text: string | null; writing: boolean }
const ORIGINAL: Shown = { text: null, writing: false };

export interface HitRef { collection: string; uid: string; chunk: string; lang: string; text: string }
/** One text drawn in the list of results. */
export interface Unit {
  text: string; src: string; order: number; el: () => Element | null;
  /** a passage's part below its clamp: read only once "more" has opened it */
  tail?: boolean; open?: () => boolean; hit?: HitRef;
}
/** The document open in the panel: its texts in order, with where each is drawn. */
export interface OpenReader { src: string; title: string; texts: string[]; els: (Element | null)[]; box: HTMLElement }

type Kind = 'answer' | 'page' | 'reader' | 'screen';
interface Group { id: string; text: string; src: string; kind: Kind }
interface Job { rank: number; groups: Group[] }

const MIN_SPAN = 1200;                      // the reader's window where little text is on screen
const BATCH_ITEMS = 12, BATCH_CHARS = 4000;

export const notes = new Store<{ page: string; reader: string }>({ page: '', reader: '' });
const languageOf = new Store<{ lang: string | null }>({ lang: null });
export const useLanguage = () => useSyncExternalStore(languageOf.subscribe, () => languageOf.get().lang);

const flat = (t: string) => t.replace(/\s+/g, ' ').trim();
const key = (lang: string, text: string) => lang + '\u0001' + text;
const cache = new Map<string, string>(), flatCache = new Map<string, string>();
const passages = new Map<string, Set<string>>();       // flattened passage -> its texts, as drawn
const isPassage = new Set<string>();
const views = new Map<string, Shown>();
const readers = new Map<string, Set<() => void>>();    // text -> the components that draw it
const units = new Set<Unit>();
const screens = new Map<string, { src: string; texts: string[] }>();
let hits: HitRef[] = [];
let inflight = new Set<string>(), missed = new Set<string>();
let running: { job: Job; stop: AbortController } | null = null;
let planning = false, held = false, failed = false, speed = false;
let direction = 1, lastY = 0;
let reader: OpenReader | null = null;
let readerFirst = true, readerDirection = 1, readerTop = 0;
let answer: { text: string; lang: string | null } | null = null;
let answerShown = false, answerMissed = false, answerNote = '';
let onAnswer: (text: string, lang: string | null, writing: boolean) => void = () => {};

/** A passage is drawn in the reader too, its spaces laid out otherwise: one
 *  passage, one translation, whichever of the two was made first. */
const known = (lang: string, text: string): string | undefined =>
  cache.get(key(lang, text)) ?? (isPassage.has(text) ? flatCache.get(key(lang, flat(text))) : undefined);

function view(text: string): Shown {
  let v = views.get(text);
  if (!v) {
    const { lang } = languageOf.get(), t = lang ? known(lang, text) : undefined;
    v = t !== undefined && t !== text ? { text: t, writing: false } : ORIGINAL;
    views.set(text, v);
  }
  return v;
}

/** `text`, written in `src`, as it is shown now: `text` null, as published. */
export function useTranslated(src: string, text: string): Shown {
  const subscribe = useCallback((tell: () => void) => {
    const all = readers.get(text) ?? new Set();
    readers.set(text, all.add(tell));
    return () => { all.delete(tell); if (!all.size && readers.get(text) === all) readers.delete(text); };
  }, [text]);
  const v = useSyncExternalStore(subscribe, () => view(text));
  return src === useLanguage() ? ORIGINAL : v;
}
/** The same, outside a component (the saved PDF). */
export const translated = (src: string, text: string): string | null => {
  const { lang } = languageOf.get(), t = lang && src !== lang ? known(lang, text) : undefined;
  return t !== undefined && t !== text ? t : null;
};
/** Where each long passage is cut for the clamp it stands in (Results.tsx). */
export const cuts = new Map<string, number>();
/** A passage as it is shown: whole, or its two parts, each as far as it has come. */
export function passageShown(src: string, text: string): { text: string; translated: boolean } {
  const whole = translated(src, text), cut = cuts.get(text);
  if (whole !== null || !cut) return { text: whole ?? text, translated: whole !== null };
  const parts = [text.slice(0, cut), text.slice(cut)], made = parts.map(p => translated(src, p));
  return { text: parts.map((p, i) => made[i] ?? p).join(''), translated: made.some(m => m !== null) };
}
export const language = () => languageOf.get().lang;

export function addPassage(text: string): () => void {
  const f = flat(text), all = passages.get(f) ?? new Set();
  passages.set(f, all.add(text)); isPassage.add(text);
  const { lang } = languageOf.get();        // the reader may have made it already
  if (lang && views.get(text) === ORIGINAL && known(lang, text) !== undefined) show(text, null);
  return () => { all.delete(text); isPassage.delete(text); if (!all.size && passages.get(f) === all) passages.delete(f); };
}
export function addUnit(u: Unit): () => void {
  units.add(u);
  soon();
  return () => units.delete(u);
}
/** The list on the page now, in its order: what rank 5 reads ahead. */
export function setHits(list: HitRef[]): void { hits = list; soon(); }
export const setSpeed = (on: boolean) => { speed = on; };

// ---- drawing ---------------------------------------------------------------

const tell = (texts: Iterable<string>) => {
  for (const t of texts) for (const fn of [...(readers.get(t) ?? [])]) fn();
};

/** Draw `change`, the text being read in the panel held where it is: a
 *  paragraph above it that changes length would move it. */
function anchored(change: () => void): void {
  const box = reader?.box, at = reader ? visible()[0] : -1;
  const el = reader?.els[at];
  if (!box || !el) { change(); return; }
  const before = el.getBoundingClientRect().top;
  flushSync(change);
  const moved = el.getBoundingClientRect().top - before;
  if (moved) { box.scrollTop += moved; readerTop = box.scrollTop; }
}

function show(text: string, v: Shown | null): void {
  if (v) views.set(text, v); else views.delete(text);
  const same = [text, ...(v ? [] : passages.get(flat(text)) ?? [])];
  if (!v) for (const t of same) views.delete(t);
  const top = reader?.box.getBoundingClientRect().top ?? 0;
  const above = reader?.texts.some((t, i) => t === text && (reader!.els[i]?.getBoundingClientRect().bottom ?? top + 1) <= top);
  if (above) anchored(() => tell(same)); else tell(same);
}

// ---- the answer --------------------------------------------------------------

const citations = (t: string) => (t.match(/\[\d+\]/g) ?? []).sort().join(',');

/** The answer as it was written, in `lang` (null: the model's own); null while there is none. */
export function setAnswer(a: { text: string; lang: string | null } | null): void {
  answer = a; answerShown = false; answerMissed = false; answerNote = '';
}
export const whenAnswer = (fn: typeof onAnswer) => { onAnswer = fn; };

function answerDone(lang: string, text: string | undefined): void {
  if (!answer) return;
  if (text !== undefined && citations(text) === citations(answer.text)) {
    answerShown = true; onAnswer(text, lang, false); return;
  }
  answerMissed = true;
  // a miss is said: an answer that stays in its language never does so in silence
  answerNote = text !== undefined
    ? 'the answer kept its original language — translating it would have broken its [n] citations'
    : 'the answer could not be translated — showing its original';
  onAnswer(answer.text, answer.lang, false);
}

// ---- the queue -----------------------------------------------------------------

/** While an answer is being written the model is its: only the open reader goes on. */
export function hold(on: boolean): void { held = on; if (!on) soon(); }

export function setLanguage(lang: string | null): void {
  if (lang === languageOf.get().lang) return;
  give();
  failed = false; missed = new Set(); answerMissed = false; answerNote = ''; readerFirst = true;
  const back = answerShown; answerShown = false;
  anchored(() => {
    views.clear();
    languageOf.set({ lang });
    tell([...readers.keys()]);
  });
  if (back && answer) onAnswer(answer.text, answer.lang, false);
  notes.set({ page: '', reader: '' });
  soon();
}

/** The request in flight gives way: what it was writing is shown as published again. */
function give(): void {
  if (!running) return;
  const { job, stop } = running;
  running = null; stop.abort();
  for (const g of job.groups) {
    if (!inflight.delete(g.text)) continue;
    if (g.kind === 'answer') { if (answer) onAnswer(answer.text, answer.lang, false); } else show(g.text, null);
  }
}
/** A new question: nothing of the old page is worth the model's time. */
export function stopTranslating(): void {
  give();
  hits = []; failed = false; missed = new Set();
  setAnswer(null); notes.set({ page: '' });
}

const pending = (lang: string, src: string, text: string) =>
  !!text.trim() && src !== lang && !inflight.has(text) && !missed.has(text) && known(lang, text) === undefined;

const asGroups = (texts: { text: string; src: string }[], kind: Kind): Group[] => {
  const distinct = new Map(texts.map(t => [t.src + '\u0001' + t.text, t]));
  return [...distinct.values()].map((t, i) => ({ id: kind[0] + i, text: t.text, src: t.src, kind }));
};
const batch = (all: Unit[]): Unit[] => {
  const out: Unit[] = [];
  for (let i = 0, n = 0; i < all.length && i < BATCH_ITEMS && (!i || n < BATCH_CHARS); i++) { out.push(all[i]); n += all[i].text.length; }
  return out;
};

/** On screen, or within a screen of it in the direction of the scroll. */
function near(u: Unit): boolean {
  if (u.tail && !u.open?.()) return false;
  const b = u.el()?.getBoundingClientRect();
  if (!b?.height) return false;
  const h = innerHeight;
  return b.bottom > (direction > 0 ? 0 : -h) && b.top < (direction > 0 ? 2 * h : h);
}

/** The first and last text of the open document that are on screen. */
function visible(): [number, number] {
  const { els, box } = reader!, b = box.getBoundingClientRect();
  const rect = (i: number) => els[i]?.getBoundingClientRect() ?? new DOMRect();
  let lo = 0, hi = els.length - 1, first = els.length;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (rect(mid).bottom > b.top) { first = mid; hi = mid - 1; } else lo = mid + 1;
  }
  let last = first - 1;
  while (last + 1 < els.length && rect(last + 1).top < b.bottom) last++;
  return [first, last];
}

/** What the reader needs next: what is on screen; else as much text again
 *  beyond it, on both sides at first, then where the scroll goes. */
export function readerWindow(lengths: number[], wanted: boolean[], first: number, last: number,
                             both: boolean, dir: number, least: number): { visible: boolean; at: number[] } {
  const seen: number[] = [];
  let span = 0;
  for (let i = first; i <= last; i++) { span += lengths[i]; if (wanted[i]) seen.push(i); }
  if (seen.length) return { visible: true, at: seen };
  span = Math.max(span, least);
  const at: number[] = [];
  for (const d of both ? [1, -1] : [dir])
    for (let i = d > 0 ? last + 1 : first - 1, n = 0; i >= 0 && i < lengths.length && n < span; i += d) {
      n += lengths[i];
      if (wanted[i]) at.push(i);
    }
  return { visible: false, at };
}

const screenKey = (h: HitRef) => [h.collection, h.uid, h.chunk].join('\u0001');

function plan(lang: string): Job | { fetch: HitRef } | null {
  if (reader && reader.src !== lang) {
    const { src, texts, title } = reader, [i0, i1] = visible();
    const w = readerWindow(texts.map(t => t.length), texts.map(t => pending(lang, src, t)), i0, i1,
                           readerFirst, readerDirection, MIN_SPAN);
    const wanted = w.at.map(i => ({ text: texts[i], src }));
    const bar = pending(lang, src, title);
    if (bar) wanted.unshift({ text: title, src });
    if (wanted.length) return { rank: w.visible || bar ? 0 : 1, groups: asGroups(wanted, 'reader') };
    readerFirst = false;
    const lost = texts.filter(t => missed.has(t)).length;
    notes.set({ reader: `translated from ${src} as you read · the original on hover`
      + (lost ? ` · ${lost} passage(s) kept their original` : '') });
  }
  if (held) return null;
  if (answer && !answerShown && !answerMissed && answer.lang !== lang && answer.text.trim()) {
    const made = cache.get(key(lang, answer.text));
    if (made === undefined) return { rank: 2, groups: [{ id: 'answer', text: answer.text, src: answer.lang ?? '?', kind: 'answer' }] };
    answerDone(lang, made);
  }
  const wanted = [...units].filter(u => pending(lang, u.src, u.text)).sort((a, b) => a.order - b.order);
  const close = wanted.filter(near);
  if (close.length) return { rank: 3, groups: asGroups(batch(close), 'page') };
  const seen = wanted.filter(u => !u.tail);
  if (seen.length) return { rank: 4, groups: asGroups(batch(seen), 'page') };
  for (const h of hits) {
    const screen = screens.get(screenKey(h));
    if (!screen) return { fetch: h };
    const ahead = screen.texts.filter(t => pending(lang, screen.src, t)).map(text => ({ text, src: screen.src }));
    // the reader's screen holds the whole passage: its translation replaces the pieces
    const whole = screen.texts.some(t => flat(t) === flat(h.text));
    const rest = whole ? [] : wanted.filter(u => u.tail && u.hit === h);
    if (rest.length || ahead.length)
      return { rank: 5, groups: [...asGroups(rest, 'page'), ...asGroups(ahead, 'screen')] };
  }
  return null;
}

/** How much text the panel's first screen holds. */
function screenChars(): number {
  const font = parseFloat(getComputedStyle(document.body).fontSize) || 14;
  const width = (innerWidth <= 900 ? innerWidth : Math.min(innerWidth * 0.48, 760)) - 32;
  return Math.max(400, Math.round(width / (font * 0.5) * (innerHeight - 60) / (font * 1.55)));
}

let timer: ReturnType<typeof setTimeout> | undefined;
/** Once what is being drawn stands: the plan measures it. */
const soon = (ms = 0) => { timer ??= setTimeout(() => { timer = undefined; kick(); }, ms); };

/** New work may outrank the request in flight. */
export function kick(): void {
  const { lang } = languageOf.get();
  if (running && lang) {
    const next = plan(lang);
    if (!next || 'fetch' in next || next.rank >= running.job.rank) return;
    give();
  }
  void pump();
}

async function pump(): Promise<void> {
  if (running || planning) return;
  const { lang } = languageOf.get();
  if (!lang) return;
  if (failed) { idle(lang); return; }
  planning = true;
  try {
    for (;;) {
      const next = plan(lang);
      if (!next) { idle(lang); return; }
      if (!('fetch' in next)) { void run(next, lang); return; }
      const h = next.fetch;
      const got = await api.documentScreen(h.collection, h.uid, h.chunk, screenChars()).catch(() => null);
      screens.set(screenKey(h), { src: got?.lang ?? '?', texts: got?.texts ?? [] });
      if (languageOf.get().lang !== lang) break;
    }
  } finally { planning = false; }
  void pump();
}

function idle(lang: string): void {
  if (failed) { notes.set({ page: `translation into ${lang} unavailable — showing the originals` }); return; }
  const lost = [...units].filter(u => missed.has(u.text)).length;
  notes.set({ page: [lost ? `${lost} item(s) could not be translated — showing those originals` : '', answerNote]
    .filter(Boolean).join(' · ') });
}

async function run(job: Job, lang: string): Promise<void> {
  const mine = { job, stop: new AbortController() };
  running = mine;
  for (const g of job.groups) inflight.add(g.text);
  // said before the wait: the first words take seconds
  notes.set(job.rank <= 1 ? { reader: `translating into ${lang} as you read…` }
    : { page: `translating into ${lang} — what you are likely to read first, the rest as you go` });
  const byId = new Map(job.groups.map(g => [g.id, g])), written = new Map<string, string>();
  const miss = (g: Group) => {
    inflight.delete(g.text);
    if (g.kind === 'answer') answerDone(lang, undefined); else { missed.add(g.text); show(g.text, null); }
  };
  let broken = false;
  try {
    await api.translate({ lang, speed, items: job.groups.map(({ id, text, src }) => ({ id, text, src })) }, mine.stop.signal, l => {
      const g = l.id === undefined ? undefined : byId.get(l.id);
      if (!g || running !== mine) return;
      if (l.text !== undefined) {
        cache.set(key(lang, g.text), l.text); flatCache.set(key(lang, flat(g.text)), flat(l.text));
        inflight.delete(g.text);
        if (g.kind === 'answer') answerDone(lang, l.text); else show(g.text, null);
      } else if (l.delta !== undefined) {
        const text = (written.get(g.id) ?? '') + l.delta;
        written.set(g.id, text);
        if (g.kind === 'answer') onAnswer(text, lang, true); else show(g.text, { text, writing: true });
      } else if (l.missed) miss(g);
    });
  } catch { broken = true; }
  if (running !== mine) return;             // it gave way: its texts were restored then
  running = null;
  // what the stream never finished is not a translation, and is not asked again
  for (const g of job.groups) if (inflight.has(g.text)) miss(g);
  if (broken) {
    failed = true;
    if (job.rank <= 1) notes.set({ reader: `translation into ${lang} unavailable — showing the original` });
  }
  soon();
}

// ---- the reader and the scroll ------------------------------------------------

export function openReader(r: OpenReader | null): void {
  if (running?.job.groups.some(g => g.kind === 'reader')) give();
  reader = r; readerFirst = true; readerDirection = 1; readerTop = r?.box.scrollTop ?? 0;
  notes.set({ reader: '' });
  soon();
}
export function readerScrolled(): void {
  if (!reader) return;
  const d = reader.box.scrollTop - readerTop;
  readerTop = reader.box.scrollTop;
  if (!d) return;
  readerDirection = d > 0 ? 1 : -1; readerFirst = false;
  soon(120);
}
addEventListener('louise:more', () => soon());       // a passage was opened: its rest is on screen
addEventListener('scroll', () => {
  const d = scrollY - lastY;
  lastY = scrollY;
  if (!d) return;
  direction = d > 0 ? 1 : -1;
  soon(150);
}, { passive: true });
