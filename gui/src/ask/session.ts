import * as api from '../api';
import { toast } from '../shell/toast';
import { kept, Store } from '../store';
import type { Hit, SearchAnswer, Turn } from '../types';
import { asked, choose, collectionsOn, prefs } from './prefs';
import { Job, type End, type Heard } from './relay';
import * as tr from './translator';

/** THE QUESTION: asked, searched, answered, followed up, aborted, picked up
 *  again after a reload. It lives outside the page's components, which only
 *  draw `session`; the voice (app/static/voice.js) drives it through the window. */
export interface Found { answer: SearchAnswer; hits: Hit[]; searchId: string | null }
export interface Answer { text: string; lang: string | null; state: 'thinking' | 'writing' | 'translating' | 'done' | 'aborted' }
export interface Suggestion { text: string; job: string | null; node: boolean }
interface Session {
  asking: boolean;
  conversation: boolean;                    // there is one to follow up
  phase: 'none' | 'searching' | 'picking' | 'aborted' | 'found';
  found: Found | null;
  answer: Answer | null;
  read: number | null;                      // how many sources the answer was given
  readings: Record<number, string>;         // hit n -> how the model was helped to read it
  notice: { text: string; act?: { label: string; run: () => void } } | null;
  suggestions: Suggestion[];
  noSuggestions: string | null;             // why there are none
}
export const session = new Store<Session>({
  asking: false, conversation: false, phase: 'none', found: null, answer: null, read: null, readings: {},
  notice: null, suggestions: [], noSuggestions: null,
});
const notice = (text: string | null, act?: { label: string; run: () => void }) =>
  session.set({ notice: text === null ? null : { text, act } });

// ---- the question's box: the voice writes in it, so the page asks it ---------
export const box = (): HTMLTextAreaElement | null => document.getElementById('q') as HTMLTextAreaElement | null;
/** Where the browser has no `field-sizing: content` (admin.css): grown to its text. */
export function fitQuestion(): void {
  const q = box();
  if (!q || CSS.supports('field-sizing', 'content')) return;
  q.style.height = 'auto';
  q.style.height = q.scrollHeight + 2 + 'px';
}
const write = (text: string) => { const q = box(); if (q) { q.value = text; fitQuestion(); } };
const voice = () => window.louiseVoice;

// ---- the conversation (05 §5.4 `history`; docs/notes/hands-free-voice.md 4A) --
const TURNS = 6, ANSWER_CHARS = 20000;
let turns: Turn[] = kept.json<Turn[]>('session', 'ask.convo') ?? [];
session.set({ conversation: turns.length > 0 });
function remember(next: Turn[]): void {
  turns = next.slice(-2 * TURNS);
  kept.set('session', 'ask.convo', JSON.stringify(turns));
  session.set({ conversation: turns.length > 0 });
}
function told(question: string, answer: string): void {
  const a = answer.slice(0, ANSWER_CHARS), [q0, a0] = turns.slice(-2);
  if (!question || !a.trim() || (q0?.content === question && a0?.content === a)) return;   // a reload replays it
  remember([...turns, { role: 'user', content: question }, { role: 'assistant', content: a }]);
}

// ---- the jobs ------------------------------------------------------------------
type Kind = 'search' | 'answer';
interface Saved { q?: string; search?: { id: string; ended: boolean }; answer?: { id: string; ended: boolean }; lang?: string | null }
const SAVED = 'ask.job';
const jobs: Record<Kind, Job | null> = { search: null, answer: null };
let saved: Saved = {};
let question = '';                          // the words of the question on the page
let newest = 0;                             // the question the page is on; whatever comes of an older one is nobody's
let lastSearch: { body: object; id: string | null } | null = null;

const save = (patch: Saved) => {
  saved = { ...saved, ...patch };
  for (const k of ['search', 'answer'] as const) { const j = jobs[k]; if (j) saved[k] = { id: j.id, ended: j.ended }; }
  kept.set('session', SAVED, JSON.stringify(saved));
};
const dropped = (kind: Kind, why?: string) =>
  notice(`the ${kind} was dropped: ${why || 'no reason given'}.`, { label: 'Run again', run: () => void again(kind) });

async function listen(kind: Kind, id: string, heard: Partial<Heard>): Promise<End> {
  jobs[kind]?.close();
  const job: Job = new Job(id, {
    stuck: (s, where) => notice(`the ${kind} has made no progress for ${Math.round(s)} s (last step: ${where}) — still waiting on the node.`,
                                { label: 'Cancel', run: () => void api.cancelJob(id) }),
    moving: () => notice(null),
    lost: () => notice(`connection to the node lost — reconnecting; the ${kind} keeps running there.`),
    back: () => { notice(null); toast(`reconnected — the ${kind} kept running on the node`); },
    ...heard,
  });
  jobs[kind] = job;
  save({});
  const end = await job.end;
  if (jobs[kind] !== job) return end;       // a newer question has the page
  save({});
  if (end.state === 'done') notice(null); else dropped(kind, end.reason);
  return end;
}
/** A job started for a question that is no longer the page's is cancelled, never listened to. */
const mineStill = (mine: number, id: string) => mine === newest || (void api.cancelJob(id), false);
const why = (e: unknown) => (e instanceof Error ? e.message : String(e));

// ---- the search ------------------------------------------------------------------
function found(d: { result: unknown; search_id: string | null }): void {
  const answer = d.result as SearchAnswer, drawn = performance.now();
  const hits = answer.lists.flatMap(l => l.hits).sort((a, b) => a.place - b.place);
  if (lastSearch) lastSearch.id = d.search_id; else lastSearch = { body: {}, id: d.search_id };
  session.set({ phase: 'found', found: { answer, hits, searchId: d.search_id } });
  window.louiseDebug?.painted('results', drawn);
}

async function search(pick?: { reuse: string }): Promise<boolean> {
  const q = box()?.value.trim() ?? '';
  if (!q) return false;
  const mine = newest;
  takeSuggestions();                        // the node cancels their searches ahead
  tr.stopTranslating();
  voice()?.answerCleared();
  written = '';
  question = q;
  session.set({ phase: 'searching', found: null, answer: null, read: null, readings: {}, notice: null });
  const replaces = [jobs.search, jobs.answer].flatMap(j => (j && !j.ended ? [j.id] : []));
  for (const k of ['search', 'answer'] as const) { jobs[k]?.close(); jobs[k] = null; }
  const p = prefs.get();
  const body = { ...asked(), quick: p.speed, mode: p.mode, show_in: p.lang };
  lastSearch = { body, id: null };
  let id: string;
  try {
    id = await api.startJob({ kind: 'search', replaces, ...(pick ?? {}),
                              search: { ...body, query: q, history: pick ? [] : turns.slice(-TURNS) } });
  } catch (e) {
    if (mine === newest) { session.set({ phase: 'none' }); dropped('search', `it could not start (${why(e)})`); }
    return false;
  }
  if (!mineStill(mine, id)) return false;
  saved = {}; save({ q });
  const end = await listen('search', id, { result: found });
  if (mine !== newest) return false;
  if (!session.get().found) { session.set({ phase: 'none' }); return false; }
  return end.state === 'done';
}

// ---- the answer ----------------------------------------------------------------------
let written = '';                           // as the model wrote it, or as it is shown translated: what is read aloud
let offer = '';                             // hands-free: the follow-ups offered, read after it, never shown
let frame = 0;
/** A fact is cited by no number: a "[reference]" the model writes all the same is taken out. */
const uncited = (t: string) => t.replace(/\[reference\](?=\s*\[\d)/gi, '').replace(/[ \t]?\[reference\]/gi, '');

function showAnswer(text: string, lang: string | null, state: Answer['state']): void {
  cancelAnimationFrame(frame);
  const t = uncited(text);
  if (t !== written) offer = '';
  written = t;
  session.set({ answer: { text: t, lang, state } });
}
tr.whenAnswer((text, lang, writing) => {
  showAnswer(text, lang, writing ? 'translating' : 'done');
  if (!writing) voice()?.answerReady(lang);
});

async function hearAnswer(id: string, lang: string | null, mine: number): Promise<void> {
  let raw = '';
  const end = await listen('answer', id, {
    delta: t => {
      raw += t; written = uncited(raw);
      voice()?.answerGrew(lang);
      // drawn once a frame: a replay after a reload brings the whole answer at once
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => session.set({ answer: { text: written, lang, state: 'writing' } }));
    },
    reading: list => session.set({ readings: { ...session.get().readings, ...Object.fromEntries(list.map(r => [r.n, r.reading])) } }),
    read: n => session.set({ read: n }),
  });
  if (mine !== newest) return;
  if (!raw.trim()) { showAnswer('', lang, 'done'); return; }
  showAnswer(raw, lang, 'done');
  tr.setAnswer({ text: written, lang });
  voice()?.answerReady(lang);
  // only an answer that ended whole joins the conversation
  if (end.state === 'done') { told(question, written); void suggest(question, written, lang, mine); }
}

async function ask(pick?: { reuse: string }): Promise<void> {
  voice()?.asking();                        // inside the press: a spoken question is answered aloud
  const mine = newest, lang = prefs.get().lang;
  // the answer before the entries: the model is one queue, and they are minutes of it
  tr.hold(true);
  try {
    if (await search(pick) && mine === newest) await writeAnswer(mine, lang);
  } finally { if (mine === newest) tr.hold(false); }
}
async function writeAnswer(mine: number, lang: string | null): Promise<void> {
  voice()?.answerCleared();
  session.set({ answer: { text: '', lang, state: 'thinking' }, read: null, readings: {} });
  requestAnimationFrame(() => document.getElementById('answer-pane')?.scrollIntoView({ block: 'start' }));
  let id: string;
  try {
    id = await api.startJob({ kind: 'answer', answer: {
      ...asked(), messages: [...turns.slice(-TURNS), { role: 'user', content: question }],
      answer_lang: lang, default_lang: prefs.get().summaryLang || null, search_id: lastSearch?.id ?? null } });
  } catch (e) {
    if (mine === newest) { session.set({ answer: null }); dropped('answer', `it could not start (${why(e)})`); }
    return;
  }
  if (!mineStill(mine, id)) return;
  save({ lang });
  await hearAnswer(id, lang, mine);
}

// ---- the buttons ---------------------------------------------------------------------
async function running(fn: () => Promise<unknown>): Promise<void> {
  const mine = ++newest;
  session.set({ asking: true });
  voice()?.question(true);
  try { await fn(); } finally {
    if (mine === newest) { session.set({ asking: false }); voice()?.question(false); }
  }
}
const run = (pick?: { reuse: string }) => running(() => (prefs.get().how === 'search' ? search(pick) : ask(pick)));
const again = (kind: Kind) => (kind === 'answer' ? running(() => ask()) : run());

/** A new question, standing alone: the conversation before it is forgotten. */
export function askNew(): Promise<void> { remember([]); dropSuggestions(); return run(); }
/** With the questions and answers before it. */
export function followUp(): Promise<void> { return session.get().asking ? Promise.resolve() : run(); }

/** Abort: cancelled ON THE NODE; what was already shown stays. */
export async function abort(): Promise<void> {
  ++newest;
  dropSuggestions();
  const live = [jobs.search, jobs.answer].filter(j => j && !j.ended) as Job[];
  for (const k of ['search', 'answer'] as const) { jobs[k]?.close(); jobs[k] = null; }
  kept.drop('session', SAVED); saved = {};
  const { found: hits, answer } = session.get(), text = written;
  cancelAnimationFrame(frame);
  voice()?.answerCleared(); voice()?.question(false);
  session.set({
    asking: false, notice: null, phase: hits ? 'found' : 'aborted',
    answer: answer && answer.state !== 'done' ? (text.trim() ? { ...answer, text, state: 'aborted' } : null) : answer,
  });
  box()?.focus();
  await Promise.all(live.map(j => api.cancelJob(j.id)));
  tr.hold(false);
}

// ---- suggested follow-up questions (docs/notes/hands-free-voice.md §10.2) ---------------
const FOLLOW = 'louise-followups';
export const following = new Store<{ on: boolean; week: string }>({ on: kept.get('local', FOLLOW) === 'on', week: '' });
let account: string | null = null;
export async function loadFollowups(): Promise<void> {
  const d = await api.followups().catch(() => null);
  if (!d) return;
  account = d.account ?? null;
  following.set({ ...(account ? { on: d.on === true } : {}), week: d.made ? `(picked ${d.picked} of ${d.made} this week)` : '' });
}
export function chooseFollowups(on: boolean): void {
  following.set({ on });
  if (!on) dropSuggestions();
  if (!account) { kept.set('local', FOLLOW, on ? 'on' : 'off'); return; }
  api.keepFollowups(on).catch(e => toast('the choice could not be kept with your account: ' + why(e)));
}
/** Off the page; their searches ahead, for the caller to cancel. */
function takeSuggestions(): string[] {
  const ids = session.get().suggestions.flatMap(s => (s.job ? [s.job] : []));
  offer = '';
  session.set({ suggestions: [], noSuggestions: null });
  return ids;
}
const dropSuggestions = () => { for (const id of takeSuggestions()) void api.cancelJob(id); };

async function suggest(q: string, answer: string, lang: string | null, mine: number): Promise<void> {
  // a spoken question's reader, recognised, has their own choice (the voice script)
  if (!(window.louiseSpeaker?.followups ?? following.get().on) || !answer.trim()) return;
  let d: Awaited<ReturnType<typeof api.suggest>>;
  try { d = await api.suggest({ question: q.slice(0, 4000), answer: answer.slice(-20000), lang }); }
  catch (e) { d = { by: e instanceof api.Refused ? `the node did not answer (${e.message})` : 'the node could not be reached' }; }
  if (mine !== newest) return;
  const texts = d.suggestions ?? [];
  if (!texts.length) { session.set({ noSuggestions: (d.by || 'none').replace(/^none:\s*/, '') }); return; }
  let shown: Suggestion[] = texts.map((text, i) => ({ text, job: null, node: i < (d.node ?? 0) }));
  session.set({ suggestions: shown, noSuggestions: null });
  if (d.spoken && voice()?.handsFree.on() && session.get().answer?.lang === lang) {
    offer = d.spoken;
    if (!voice()?.answerTail(lang)) offer = '';
  }
  // searched ahead, in the order shown, as the question before them was
  for (const [i, s] of shown.entries()) {
    const id = await api.startJob({ kind: 'ahead', search: { ...lastSearch?.body, query: s.text, history: [] } }).catch(() => null);
    if (!id) continue;
    if (session.get().suggestions !== shown) { void api.cancelJob(id); return; }   // taken off meanwhile
    shown = shown.map((x, k) => (k === i ? { ...x, job: id } : x));
    session.set({ suggestions: shown });
  }
}
export function pick(n: number): boolean {
  const s = session.get().suggestions[n - 1];
  if (!s) return false;
  write(s.text);
  void run({ reuse: s.job ?? 'none' });
  return true;
}
addEventListener('pagehide', () => { for (const s of session.get().suggestions) if (s.job) void api.cancelJob(s.job); });

// ---- a reload picks the question up again ---------------------------------------------------
export async function restore(): Promise<void> {
  const s = kept.json<Saved>('session', SAVED);
  if (!s?.search?.id) return;
  if (!await api.jobHeld(s.search.id)) {
    kept.drop('session', SAVED);
    const cut = s.answer && !s.answer.ended ? 'answer' : !s.search.ended ? 'search' : null;
    // one that had ended simply expired: the page starts afresh, and says nothing
    if (cut) { write(s.q ?? ''); dropped(cut, 'the node no longer holds it (it restarted while the page was away)'); }
    return;
  }
  saved = s; question = s.q ?? '';
  write(question);
  session.set({ phase: 'picking' });
  await running(async () => {
    const mine = newest, { search: first, answer: second } = s;
    tr.hold(!!second);
    try {
      await listen('search', first!.id, { result: found });
      if (mine !== newest) return;
      if (!session.get().found) { session.set({ phase: 'none' }); return; }
      if (second?.id) {
        const lang = s.lang ?? null;
        session.set({ answer: { text: '', lang, state: 'thinking' } });
        await hearAnswer(second.id, lang, mine);
      }
    } finally { if (mine === newest) tr.hold(false); }
  });
}

// ---- the voice's side of the page ---------------------------------------------------------------
export function offerToVoice(): void {
  window.go = () => run();
  window.abortAsk = abort;
  window.answerSource = () => written + (offer ? '\n\n' + offer : '');
  window.fitQuestion = fitQuestion;
  window.followupChoices = () => session.get().suggestions.length;
  window.followupText = n => session.get().suggestions[n - 1]?.text ?? null;
  window.pickFollowup = pick;
  window.toast = toast;
}

// ---- save pdf: the question, the answer and its references, as the reader sees them ----------------
export async function savePdf(references: object[]): Promise<void> {
  const p = prefs.get();
  try {
    const { name, blob } = await api.pdf({
      paper: p.paper, question, answer: written, answer_lang: session.get().answer?.lang ?? null, mode: p.mode,
      results: p.limit, reranked_from: p.depth, collections: collectionsOn(),
      tz: Intl.DateTimeFormat().resolvedOptions().timeZone || null, references });
    const url = URL.createObjectURL(blob), a = document.createElement('a');
    a.href = url; a.download = name;
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (e) { notice('the PDF could not be made: ' + why(e)); }
}

/** The results' language: what is on the page, and what is asked from now on. */
export function chooseLanguage(lang: string | null): void { choose({ lang }); tr.setLanguage(lang); }
export function chooseSpeed(speed: boolean): void { choose({ speed }); tr.setSpeed(speed); }
