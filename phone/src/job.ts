/** A QUESTION IS A JOB ON THE NODE: the app starts it and listens. It runs
 *  whatever happens to the connection — a tunnel, the screen locked — which is
 *  opened again naming the last event heard, so nothing is lost or said twice. */
import { Refused, type Node } from './node.ts';

export interface Event { id: number; kind: string; data: unknown }
export interface End { state: string; reason?: string }

/** The events of a stream (the HTML standard's `text/event-stream`), whole lines
 *  at a time however the network cuts them. `heard` is called on every byte. */
export async function* events(stream: ReadableStream<Uint8Array>, heard: () => void = () => {}): AsyncGenerator<Event> {
  const reader = stream.getReader(), text = new TextDecoder();
  let held = '', id = 0, kind = '', data: string[] = [];
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      heard();
      held += text.decode(value, { stream: true });
      for (let end; (end = held.indexOf('\n')) >= 0; held = held.slice(end + 1)) {
        const line = held.slice(0, end).replace(/\r$/, '');
        if (line) {
          const [, field, said] = /^([^:]*):? ?(.*)$/.exec(line) ?? [];
          if (field === 'id') id = parseInt(said ?? '', 10) || 0;
          else if (field === 'event') kind = said ?? '';
          else if (field === 'data') data.push(said ?? '');
          continue;
        }
        if (data.length) yield { id, kind, data: JSON.parse(data.join('\n')) };
        id = 0; kind = ''; data = [];
      }
    }
  } finally { void reader.cancel().catch(() => {}); }
}

/** The node says something every 15 s at least: past this the line is dead,
 *  though a phone that changed network is never told. */
const QUIET_MS = 45_000, RETRY_MS = 500, RETRY_MAX_MS = 8000;
export interface Listener { event(e: Event): void; lost(): void; back(): void }

export async function follow(node: Node, id: string, on: Listener, stop: AbortSignal, times = { quiet: QUIET_MS, retry: RETRY_MS }): Promise<End> {
  let last = 0, wait = times.retry, lost = false;
  while (!stop.aborted) {
    const line = new AbortController(), cut = () => line.abort();
    stop.addEventListener('abort', cut);
    let quiet = setTimeout(cut, times.quiet);
    const heard = () => { clearTimeout(quiet); quiet = setTimeout(cut, times.quiet); };
    try {
      for await (const e of events(await node.events(id, last, line.signal), heard)) {
        if (stop.aborted) break;
        if (lost) { lost = false; on.back(); }
        wait = times.retry;
        if (e.id) { if (e.id <= last) continue; last = e.id; }
        if (e.kind === 'end') return e.data as End;
        on.event(e);
      }
    } catch (e) {
      if (e instanceof Refused && e.status === 404) return { state: 'dropped', reason: 'the node no longer holds it (it restarted, or the question ended long ago)' };
      if (e instanceof Refused && e.status < 500) return { state: 'dropped', reason: e.message };
    } finally { clearTimeout(quiet); stop.removeEventListener('abort', cut); line.abort(); }
    if (stop.aborted) break;
    if (!lost) { lost = true; on.lost(); }
    await new Promise<void>(go => { const t = setTimeout(done, wait); function done() { clearTimeout(t); stop.removeEventListener('abort', done); go(); } stop.addEventListener('abort', done); });
    wait = Math.min(wait * 2, RETRY_MAX_MS);
  }
  return { state: 'cancelled' };
}
