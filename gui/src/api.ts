/** EVERY REQUEST OF THE WEB INTERFACE IS HERE (07 §7.4 "Every route is
 *  public"): it is a client like any other, and calls nothing the API does not
 *  offer to a script or to the phone. tests/test_gui.py reads the addresses of
 *  this folder and fails on one the API does not name. The voice's own
 *  (app/static/voice.js, voiceprint.js) are held to the same rule there. */
import type { Document, Me, Options } from './types';

const CLIENT = { 'X-Louise-Client': 'web' };

export class Refused extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

/** To the login page and back here afterwards. */
export function toLogin(): void {
  location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
}

async function request(method: string, path: string, body?: unknown, more: RequestInit = {}): Promise<Response> {
  const r = await fetch(path, {
    method, ...more,
    headers: { ...CLIENT, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (r.ok) return r;
  if (r.status === 401) toLogin();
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
export const logout = () => json('POST', '/api/logout');
export const options = () => json<Options>('GET', '/api/ask/options');
export const recording = () => json<{ recording?: boolean }>('GET', '/api/ask/debug');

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
