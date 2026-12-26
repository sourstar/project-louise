/** EVERY REQUEST OF THE WEB INTERFACE IS HERE (07 §7.4 "Every route is
 *  public"): it is a client like any other, and calls nothing the API does not
 *  offer to a script or to the phone. tests/test_gui.py reads the addresses of
 *  this folder and fails on one the API does not name. The voice's own
 *  (app/static/voice.js, voiceprint.js) are held to the same rule there. */
import type { Cards, ClaimsChecked, ClaimsUpdate, CardTop, Job, Plan, Queued } from './library/types';
import type { Bandwidth, Identity, Members } from './network/types';
import { PAGES } from './paths';
import type { Gpu, NodeEvent, NodeShown } from './system/types';
import type { Connect, DebugEntry, DebugStatus, Document, Me, Options } from './types';
import type { Account, Reader, UsersAnswer } from './users/types';

const CLIENT = { 'X-Louise-Client': 'web' };

export class Refused extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

/** To the login page and back here afterwards. */
export function toLogin(): void {
  location.href = PAGES + '/login?next=' + encodeURIComponent(location.pathname + location.search);
}

/** A READ WHOSE CONNECTION IS CUT is asked again, twice: `fetch` rejects with a TypeError where no answer came at
 *  all (operator, 2026-12-26: "System — not read Failed to fetch"). What changes something is never sent twice. */
const AGAIN_MS = [400, 1500];
async function reach(path: string, init: RequestInit): Promise<Response> {
  for (let n = 0; ; n++) {
    try { return await fetch(path, init); } catch (e) {
      if (init.method !== 'GET' || !(e instanceof TypeError) || n === AGAIN_MS.length) throw e;
      await new Promise(go => setTimeout(go, AGAIN_MS[n]));
    }
  }
}

async function request(method: string, path: string, body?: unknown, more: RequestInit = {}): Promise<Response> {
  const file = body instanceof Blob;          // sent as it is: a claims file, a bundle
  const r = await reach(path, {
    method, ...more,
    headers: { ...CLIENT, ...(body === undefined ? {} : { 'Content-Type': file ? body.type : 'application/json' }) },
    ...(body === undefined ? {} : { body: file ? body : JSON.stringify(body) }),
  });
  if (r.ok) return r;
  if (r.status === 401 && path !== '/api/login') toLogin();
  const said = (await r.json().catch(() => ({}))) as { detail?: unknown; error?: unknown };
  const why = said.detail ?? said.error;
  throw new Refused(typeof why === 'string' ? why : why ? JSON.stringify(why) : `HTTP ${r.status} ${r.statusText}`.trim(), r.status);
}
const json = async <T>(method: string, path: string, body?: unknown): Promise<T> =>
  (await request(method, path, body)).json() as Promise<T>;

const query = (keys: Record<string, string | number | undefined>): string => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(keys)) if (v !== undefined && v !== '') q.set(k, String(v));
  return '?' + q.toString();
};

export const me = () => json<Me>('GET', '/api/me');
export const login = (token: string) => json<{ role: string }>('POST', '/api/login', { token });
export const logout = () => json('POST', '/api/logout');
export const options = () => json<Options>('GET', '/api/ask/options');
export const recording = () => json<DebugStatus>('GET', '/api/ask/debug');

export type JobKind = 'search' | 'answer' | 'ahead';
const job = (id: string) => '/api/ask/relay/' + encodeURIComponent(id);
export const startJob = (body: { kind: JobKind; search?: object; answer?: object; replaces?: string[]; reuse?: string }) =>
  json<{ id: string }>('POST', '/api/ask/relay', body).then(d => d.id);
export const jobHeld = (id: string) => request('GET', job(id)).then(() => true, () => false);
/** Best effort, and it outlives the page that asks it. */
export const cancelJob = (id: string) =>
  request('DELETE', job(id), undefined, { keepalive: true }).then(() => {}, () => {});
export const jobEvents = (id: string, after: number) =>
  new EventSource(job(id) + '/events' + (after ? '?after=' + after : ''));

export const document_ = (collection: string, id: string, hl?: string) =>
  json<Document>('GET', '/api/ask/document' + query({ collection, id, hl }));
export const documentScreen = (collection: string, id: string, hl: string, chars: number) =>
  json<{ lang: string; texts: string[] }>('GET', '/api/ask/document/screen' + query({ collection, id, hl, chars }));
export const figureUrl = (collection: string, uid: string, hash: string, download = false) =>
  '/api/ask/figure' + query({ collection, uid, hash, download: download ? 1 : undefined });

export interface TranslationItem { id: string; text: string; src: string }
export interface TranslationLine { id?: string; delta?: string; text?: string; missed?: boolean; done?: boolean }
/** The translations as they are written, one JSON line at a time. */
export async function translate(
  body: { lang: string; speed: boolean; items: TranslationItem[] }, signal: AbortSignal,
  line: (l: TranslationLine) => void,
): Promise<void> {
  const r = await request('POST', '/api/ask/translate/stream', body, { signal });
  const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
  for (let held = ''; ;) {
    const { done, value } = await reader.read();
    if (done) return;
    held += value;
    for (let i; (i = held.indexOf('\n')) >= 0; held = held.slice(i + 1)) {
      const text = held.slice(0, i).trim();
      if (!text) continue;
      let said: TranslationLine;
      try { said = JSON.parse(text) as TranslationLine; } catch { continue; }
      line(said);
    }
  }
}

export const typing = () => request('POST', '/api/ask/active?starting=typing').catch(() => {});
export const followups = () =>
  json<{ account?: string | null; on?: boolean | null; made?: number; picked?: number }>('GET', '/api/ask/followups');
export const keepFollowups = (on: boolean) => json('POST', '/api/ask/followups', { on });
export const suggest = (body: { question: string; answer: string; lang: string | null }) =>
  json<{ suggestions?: string[]; node?: number; by?: string; spoken?: string }>('POST', '/api/ask/suggest', body);

export async function pdf(body: object): Promise<{ name: string; blob: Blob }> {
  const r = await request('POST', '/api/ask/pdf', body);
  const name = /filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') ?? '')?.[1] ?? 'louise-answer.pdf';
  return { name, blob: await r.blob() };
}

// ---- the Library and the Archive ----------------------------------------------
export const cards = () => json<Cards>('GET', '/api/hold/collection/cards');
export const readerCards = () => json<{ shelves: CardTop[]; worker_state: string; fetches: boolean }>('GET', '/api/ask/library');
/** The keys of a collection's file, all of them or none (07 §7.8). */
export const setFile = (collection: string, set: Record<string, string | string[] | boolean | null>) =>
  json<{ label: string; also: Record<string, unknown>; blocked: string[]; applied_now: boolean }>('POST', '/api/hold/config/apply', { collection, set });
export const lock = (collection: string, on: boolean) =>
  json('POST', on ? '/api/hold/collection/lock' : '/api/hold/collection/unlock', { collection });
export const statePlan = (collection: string, state: string) => json<Plan>('POST', '/api/hold/collection/state', { collection, state });
export const changeState = (collection: string, state: string) =>
  json<{ says: string }>('POST', '/api/hold/collection/state', { collection, state, apply: true });
export const askAgain = (collection: string) => json('POST', '/api/hold/collection/ask-again', { collection });
export const terms = (collection: string) =>
  json<{ license_class: string; terms_sha256: string; texts: { member: string; text: string }[] }>('GET', '/api/hold/collection/terms' + query({ collection }));
export const acknowledge = (collection: string, terms_sha256: string) => json('POST', '/api/hold/collection/ack', { collection, terms_sha256 });
export const resume = (collection: string) => json('POST', '/api/node/resume', { collection });
export const unfreeze = (collection: string) => json('POST', '/api/node/unfreeze', { collection });
export const discover = (collection: string) => json('POST', '/api/hold/collection/discover', { collection });
export const reset = (collection: string, stage: 'errors' | 'fts') =>
  json<{ background?: boolean }>('POST', '/api/hold/collection/reset', { collection, stage });
export const remove = (collection: string, mode: 'forget' | 'retire') =>
  json<{ mode: string; retired_toml?: string }>('POST', '/api/hold/collection/remove', { collection, mode });
export interface GrowPlan {
  files_pending: number; files_total: number; files_adoptable?: number; bytes_adoptable?: number;
  bytes_pending: number; bytes_total: number; eta_seconds: number; license_state: string;
}
export const growPlan = (collection: string, profile: string) =>
  json<{ plan: GrowPlan; cli: string }>('POST', '/api/hold/collection/grow/plan', { collection, profile });
export const growRun = (collection: string, profile: string, extras: string[]) =>
  json<{ note?: string }>('POST', '/api/hold/collection/grow/run', { collection, profile, extras });
export const growRead = (collection: string, slices: string[]) =>
  json<{ note: string }>('POST', '/api/hold/collection/grow/read', { collection, slices });
export const exportBundle = (collection: string) => json<Queued>('POST', '/api/hold/bundle/export', { collection, limit: 100 });
export const bundleUrl = (job: number) => '/api/hold/bundle/export/' + job;
export const importBundle = (collection: string, file: File) =>
  json<{ entry: string }>('POST', '/api/hold/bundle/import' + query({ collection, filename: file.name }), file.slice(0, file.size, 'application/gzip'));
export const create = (plugin: string, name: string | null) => json<Queued>('POST', '/api/hold/collection/create', { plugin, name });
const claims = (file: File | null) => (file ? file.slice(0, file.size, 'application/x-ndjson') : new Blob([], { type: 'application/x-ndjson' }));
export const checkClaims = (name: string, file: File) =>
  json<ClaimsChecked>('POST', '/api/hold/collection/create-annotations' + query({ name, dry_run: 'true' }), claims(file));
export const createAnnotations = (name: string, file: File) =>
  json<Queued>('POST', '/api/hold/collection/create-annotations' + query({ name, dry_run: 'false' }), claims(file));
/** With no file, the claims held are checked again. */
export const planUpdate = (name: string, file: File | null) =>
  json<ClaimsUpdate>('POST', '/api/hold/annotations/' + encodeURIComponent(name) + '/update' + query({ dry_run: 'true' }), claims(file));
export const updateAnnotations = (name: string, file: File | null) =>
  json<Queued>('POST', '/api/hold/annotations/' + encodeURIComponent(name) + '/update', claims(file));
export const encoderFor = (collection_id: string) =>
  json<{ resolved?: boolean; note?: string; missing?: string }>('GET', '/api/encoders/suggest' + query({ collection_id }));
export const take = (collection_id: string, name: string) => json<Queued>('POST', '/api/share/fetch', { collection_id, name });

/** What the worker does for the page (it holds the node's key): followed until it is done. */
export async function follow(id: number, says: (what: string) => void): Promise<Record<string, unknown>> {
  for (let last = ''; ; await new Promise(r => setTimeout(r, 2000))) {
    const j = await json<Job>('GET', '/api/jobs/' + id);
    if (j.state === 'done') return j.result ?? {};
    if (j.state === 'failed' || j.state === 'expired') throw new Refused(j.error || j.state, 500);
    const now = j.state === 'running' ? 'running in the worker…' : j.waiting || 'queued';
    if (now !== last) says(last = now);
  }
}

// ---- the node: its modes, the Network, the System ------------------------------
export const setRunMode = (state: string) => json('POST', '/api/control', { state });
export const setNodeMode = (mode: string) => json<{ changed?: boolean }>('POST', '/api/mode', { mode });
export const nodeShown = () => json<NodeShown>('GET', '/api/node/show?part=system');
export const gpu = () => json<Gpu>('GET', '/api/node/cards');
export const nodeLog = () => json<{ events: NodeEvent[] }>('GET', '/api/node/log');
export const setModels = (given: Record<string, string>) => json<{ changed: string[] }>('POST', '/api/node/models/set', given);
export const setModes = (given: Record<string, string>) => json<{ changed: Record<string, unknown> }>('POST', '/api/node/modes/set', given);
export const clearPins = () => json('POST', '/api/node/pins/clear');
/** Every two seconds: the rates, and what is seeded, a collection a line. */
export const bandwidth = (seen: (b: Bandwidth) => void): (() => void) => {
  const stream = new EventSource('/api/node/bandwidth/stream');
  stream.onmessage = e => { try { seen(JSON.parse(e.data as string) as Bandwidth); } catch { /* the next one */ } };
  return () => stream.close();
};
export const boost = (rate: string | null, hours: number) =>
  json<{ rate_bps: number | null; hours: number }>('POST', '/api/node/bandwidth/override', { rate, hours });
export const seeded = (collection: string) => json<Members>('GET', '/api/share/seeding/show' + query({ collection, limit: 500 }));
export const identity = () => json<Identity>('GET', '/api/node/identity/show');
export const setIdentity = (text: string | null) => json<Identity & { changed: boolean }>('POST', '/api/node/identity/set', { text });

// ---- the readers, and what each may know of the node ----------------------------
export const users = () => json<UsersAnswer>('GET', '/api/users');
export const patchUser = (name: string, patch: Partial<Account>) => json<Account>('PATCH', '/api/users/' + encodeURIComponent(name), patch);
export const patchGuest = (patch: Partial<Reader>) => json<Reader>('PATCH', '/api/guest', patch);
export const connect = () => json<Connect>('GET', '/api/ask/connect');
export const SKILL = '/api/ask/skill.md';
export const SKILL_ZIP = '/api/ask/skill.zip';
export const record = (recording: boolean) => json<DebugStatus>('POST', '/api/ask/debug', { recording });
export const debugLog = () => json<{ entries: DebugEntry[] }>('GET', '/api/ask/debug/log' + query({ limit: 300 }));
export const DEBUG_DOWNLOAD = '/api/ask/debug/download';
export const deleteDebug = () => json<DebugStatus>('DELETE', '/api/ask/debug');
