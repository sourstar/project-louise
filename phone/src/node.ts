/** EVERY REQUEST OF THE APP IS HERE (07 §7.4 "Every route is public"): it is a
 *  client like any other, and calls nothing the API does not offer to a script.
 *  tests/test_phone.py reads the addresses of this folder, as test_gui.py does
 *  the web interface's. Nothing here knows the phone: the tests run it as it is. */
import type { Me, Options } from '../../gui/src/types';
import type { Around } from './guide.ts';

export class Refused extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.status = status; }
}
/** What of a fetch is used: Expo's (a body read as it comes) and Node's alike. */
export interface Answer {
  ok: boolean; status: number;
  json(): Promise<unknown>; arrayBuffer(): Promise<ArrayBuffer>;
  body: ReadableStream<Uint8Array> | null;
}
export interface Asked { method: string; headers: Record<string, string>; body?: string | Uint8Array<ArrayBuffer>; signal?: AbortSignal }
export type Fetch = (url: string, init: Asked) => Promise<Answer>;
export type JobKind = 'search' | 'answer';

const job = (id: string) => '/api/ask/relay/' + encodeURIComponent(id);

export class Node {
  readonly address: string;
  private readonly token: string;
  private readonly fetch: Fetch;
  constructor(address: string, token: string, fetch: Fetch) { this.address = address; this.token = token; this.fetch = fetch; }

  private async request(method: string, path: string, body?: { type: string; data: string | Uint8Array<ArrayBuffer> }, signal?: AbortSignal,
                        more: Record<string, string> = {}): Promise<Answer> {
    const r = await this.fetch(this.address + path, {
      method, signal, body: body?.data,
      headers: { 'X-Louise-Client': 'phone', ...(this.token ? { Authorization: 'Bearer ' + this.token } : {}), ...(body ? { 'Content-Type': body.type } : {}), ...more },
    });
    if (r.ok) return r;
    const said = (await r.json().catch(() => ({}))) as { detail?: unknown; error?: { message?: string } | string };
    const why = said.detail ?? (typeof said.error === 'object' ? said.error?.message : said.error);
    throw new Refused(typeof why === 'string' ? why : why ? JSON.stringify(why) : `HTTP ${r.status}`, r.status);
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
  /** What is around a position, by the node's own collections: `said` is one sentence of it. */
  places(p: { latitude: number; longitude: number; accuracy: number | null; heading: number | null; lang?: string; limit?: number }, signal: AbortSignal) {
    return this.request('POST', '/api/ask/places', { type: 'application/json', data: JSON.stringify(p) }, signal).then(r => r.json() as Promise<Around & { said: string | null }>);
  }
  /** The microphone is open: the node keeps the question's models ready. */
  listening() { return this.request('POST', '/api/ask/active?starting=mic').then(() => {}, () => {}); }
  async transcribe(wav: Uint8Array, signal?: AbortSignal): Promise<string> {
    const r = await this.request('POST', '/v1/audio/transcriptions', multipart(wav), signal);
    return ((await r.json()) as { text?: string }).text?.trim() ?? '';
  }
  /** One piece of a reading; null where nothing of it is said (a citation alone). */
  async speak(piece: { text: string; lang: string | null; context: string; reading: string; n: number; last: boolean }, signal: AbortSignal): Promise<ArrayBuffer | null> {
    const body = { input: piece.text, ...(piece.lang ? { language: piece.lang } : { context: piece.context.slice(0, 2000) }) };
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

/** The form of one recording (RFC 7578), as bytes: React Native's own FormData
 *  takes a file only, and the recording is never written to one. */
function multipart(wav: Uint8Array): { type: string; data: Uint8Array<ArrayBuffer> } {
  const edge = 'louise' + Math.random().toString(36).slice(2) + Date.now().toString(36), text = new TextEncoder();
  const head = text.encode(`--${edge}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\njson\r\n`
    + `--${edge}\r\nContent-Disposition: form-data; name="file"; filename="question.wav"\r\nContent-Type: audio/wav\r\n\r\n`);
  const tail = text.encode(`\r\n--${edge}--\r\n`), data = new Uint8Array(head.length + wav.length + tail.length);
  data.set(head); data.set(wav, head.length); data.set(tail, head.length + wav.length);
  return { type: 'multipart/form-data; boundary=' + edge, data };
}
