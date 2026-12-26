/** EVERY REQUEST OF THE APP IS HERE (07 §7.4 "Every route is public"): it is a
 *  client like any other, and calls nothing the API does not offer to a script.
 *  tests/test_phone.py reads the addresses of this folder, as test_gui.py does
 *  the web interface's. Nothing here knows the phone: the tests run it as it is. */
import type { Me, Options } from '../../gui/src/types';
import type { Around } from './guide.ts';
import type { Streets } from './map.ts';
import type { Route } from './way.ts';

export class Refused extends Error {
  readonly status: number;
  /** Which recording of several was refused, from 1. */
  readonly clip: number | null;
  constructor(message: string, status: number, clip: number | null = null) { super(message); this.status = status; this.clip = clip; }
}
/** What of a fetch is used: Expo's (a body read as it comes) and Node's alike. */
export interface Answer {
  ok: boolean; status: number;
  json(): Promise<unknown>; arrayBuffer(): Promise<ArrayBuffer>;
  body: ReadableStream<Uint8Array> | null;
}
export interface Asked { method: string; headers: Record<string, string>; body?: string | Uint8Array<ArrayBuffer>; signal?: AbortSignal }
export type Fetch = (url: string, init: Asked) => Promise<Answer>;
/** What a spoken question was, and whose voice where the node knows voices: an account's (null: none it
 *  knows), or a companion's, who has no account and gave their voice on this reader's phone. */
export interface Heard { addressed: boolean; command: string | null; text: string; speaker?: string | null; companion?: string }
export interface Voiceprint {
  available: boolean; account: boolean; enrolled: boolean; again?: boolean; clip_seconds?: [number, number];
  consents?: Record<string, { text: string; sha256: string }>; companion_consents?: Record<string, { text: string; sha256: string }>;
  companions?: { id: string; name: string; again: boolean }[]; sentences?: Record<string, string[]>;
}
/** The voices a reader may choose from; `account`: null where they have none. */
export interface Offered { voices: { name: string; voice: string; language: string | null }[]; default: string | null; account: { name: string; voice: string | null } | null }
export type JobKind = 'search' | 'answer';

const job = (id: string) => '/api/ask/relay/' + encodeURIComponent(id);

/** The language alone: a phone's says its week and its thermometer too, "en-DE-u-fw-mon-mu-celsius", and is refused as too long. */
const plain = (lang: string) => lang.replace(/-[a-z0-9]-.*$/i, '');

export class Node {
  readonly address: string;
  private readonly token: string;
  private readonly fetch: Fetch;
  /** Said with each sentence, for a reader with no account to keep it (voices.ts). */
  voice: string | null = null;
  constructor(address: string, token: string, fetch: Fetch) { this.address = address; this.token = token; this.fetch = fetch; }

  private async request(method: string, path: string, body?: { type: string; data: string | Uint8Array<ArrayBuffer> }, signal?: AbortSignal,
                        more: Record<string, string> = {}): Promise<Answer> {
    const r = await this.fetch(this.address + path, {
      method, signal, body: body?.data,
      headers: { 'X-Louise-Client': 'phone', ...(this.token ? { Authorization: 'Bearer ' + this.token } : {}), ...(body ? { 'Content-Type': body.type } : {}), ...more },
    });
    if (r.ok) return r;
    const said = (await r.json().catch(() => ({}))) as { detail?: unknown; clip?: number | null; error?: { message?: string } | string };
    const why = said.detail ?? (typeof said.error === 'object' ? said.error?.message : said.error);
    throw new Refused(typeof why === 'string' ? why : Array.isArray(why) ? why.map(w => `${(w.loc ?? []).at(-1) ?? 'the request'}: ${w.msg ?? 'refused'}`).join('; ') : why ? JSON.stringify(why) : `HTTP ${r.status}`, r.status, said.clip ?? null);
  }
  private async json<T>(method: string, path: string, body?: unknown): Promise<T> {
    const r = await this.request(method, path, body === undefined ? undefined : { type: 'application/json', data: JSON.stringify(body) });
    return r.json() as Promise<T>;
  }

  me() { return this.json<Me>('GET', '/api/me'); }
  options() { return this.json<Options>('GET', '/api/ask/options'); }
  startJob(body: { kind: JobKind; search?: object; answer?: object; replaces?: string[] }) {
    return this.json<{ id: string }>('POST', '/api/ask/relay', body).then(d => d.id);
  }
  cancelJob(id: string) { return this.request('DELETE', job(id)).then(() => {}, () => {}); }
  /** The job's events after the one named, as they come. */
  async events(id: string, after: number, signal: AbortSignal): Promise<ReadableStream<Uint8Array>> {
    const r = await this.request('GET', job(id) + '/events' + (after ? '?after=' + after : ''), undefined, signal, { Accept: 'text/event-stream' });
    if (!r.body) throw new Error('the node gave no stream');
    return r.body;
  }
  /** The streets around a position, from the node's own map. */
  streets(p: { latitude: number; longitude: number; radius_m: number }, signal: AbortSignal) {
    return this.request('POST', '/api/ask/streets', { type: 'application/json', data: JSON.stringify(p) }, signal).then(r => r.json() as Promise<Streets>);
  }
  /** The way to a place, by its name or where it lies, on the node's own roads. A long one takes it a minute. */
  route(from: { latitude: number; longitude: number }, to: { name: string } | { latitude: number; longitude: number }, lang: string, signal: AbortSignal) {
    const data = { latitude: from.latitude, longitude: from.longitude, lang: plain(lang), ...('name' in to ? { to: to.name.slice(0, 200) } : { to_latitude: to.latitude, to_longitude: to.longitude }) };
    return this.request('POST', '/api/ask/route', { type: 'application/json', data: JSON.stringify(data) }, signal).then(r => r.json() as Promise<Route>);
  }
  /** What is around a position, by the node's own collections: `said` is one sentence of it. */
  places(p: { latitude: number; longitude: number; accuracy: number | null; heading: number | null; lang?: string; limit?: number }, signal: AbortSignal) {
    const lang = p.lang && plain(p.lang);
    return this.request('POST', '/api/ask/places', { type: 'application/json', data: JSON.stringify({ ...p, lang }) }, signal).then(r => r.json() as Promise<Around & { said: string | null }>);
  }
  /** The microphone is open: the node keeps the question's models ready. */
  listening() { return this.request('POST', '/api/ask/active?starting=mic').then(() => {}, () => {}); }
  async transcribe(wav: Uint8Array, signal?: AbortSignal): Promise<string> {
    const r = await this.request('POST', '/v1/audio/transcriptions', multipart([['response_format', 'json'], ['file', wav]]), signal);
    return ((await r.json()) as { text?: string }).text?.trim() ?? '';
  }
  /** A question the reader tapped to ask, and who asked it. `follow`: said to Louise, name or no name. */
  async heard(wav: Uint8Array): Promise<Heard> {
    return (await (await this.request('POST', '/api/ask/voice/heard', multipart([['follow', '1'], ['file', wav]]))).json()) as Heard;
  }
  /** The voices kept with the reader's account, their own and their companions', and what giving one takes. */
  voiceprint() { return this.json<Voiceprint>('GET', '/api/ask/voiceprint'); }
  async enrol(clips: Uint8Array[], consent: string, companion: string | null = null): Promise<void> {
    await this.request('POST', '/api/ask/voiceprint' + (companion === null ? '' : '/companions'), multipart([['consent', consent], ...(companion === null ? [] : [['name', companion] as [string, string]]), ...clips.map(c => ['clip', c] as [string, Uint8Array])]));
  }
  async forgetVoice(companion: string | null = null): Promise<void> { await this.request('DELETE', '/api/ask/voiceprint' + (companion === null ? '' : '/companions/' + encodeURIComponent(companion))); }
  voices() { return this.json<Offered>('GET', '/api/ask/voices'); }
  /** Kept with the reader's account; null: the node's own choice. */
  chooseVoice(voice: string | null) { return this.json<Offered>('POST', '/api/ask/voice', { voice }); }
  /** One piece of a reading; null where nothing of it is said (a citation alone). */
  async speak(piece: { text: string; lang: string | null; context: string; reading: string; n: number; last: boolean }, signal: AbortSignal): Promise<ArrayBuffer | null> {
    const body = { input: piece.text, ...(this.voice && { voice: this.voice }), ...(piece.lang ? { language: piece.lang } : { context: piece.context.slice(0, 2000) }) };
    try {
      const r = await this.request('POST', '/v1/audio/speech', { type: 'application/json', data: JSON.stringify(body) }, signal,
        { 'Louise-Reading': `${piece.reading}/${piece.n}${piece.last ? '/last' : ''}` });
      return await r.arrayBuffer();
    } catch (e) {
      if (e instanceof Refused && e.status === 400) return null;
      throw e;
    }
  }
}

/** A form with recordings (RFC 7578), as bytes: React Native's own FormData
 *  takes a file only, and a recording is never written to one. */
function multipart(fields: [string, string | Uint8Array][]): { type: string; data: Uint8Array<ArrayBuffer> } {
  const edge = 'louise' + Math.random().toString(36).slice(2) + Date.now().toString(36), text = new TextEncoder();
  const parts = fields.flatMap(([name, v]) => {
    const head = `--${edge}\r\nContent-Disposition: form-data; name="${name}"`;
    return typeof v === 'string' ? [text.encode(`${head}\r\n\r\n${v}\r\n`)]
      : [text.encode(`${head}; filename="question.wav"\r\nContent-Type: audio/wav\r\n\r\n`), v, text.encode('\r\n')];
  });
  parts.push(text.encode(`--${edge}--\r\n`));
  const data = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { data.set(p, at); at += p.length; }
  return { type: 'multipart/form-data; boundary=' + edge, data };
}
