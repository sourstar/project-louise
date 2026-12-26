import * as api from '../api';

/** A QUESTION IS A JOB ON THE NODE (operator, 2026-10-28): the page starts it
 *  and listens to it. It runs whatever happens to the connection, which this
 *  opens again by itself, naming the last event it saw, so nothing is lost
 *  (not the browser's own reconnect: Chromium 154 names none). */
export interface End { state: string; reason?: string }
export interface Heard {
  result?(d: { result: unknown; search_id: string | null }): void;
  delta?(text: string): void;
  reading?(sources: { n: number; reading: string }[]): void;
  read?(count: number): void;
  stuck(quietS: number, where: string): void;
  moving(): void;
  lost(): void;
  back(): void;
}
const RETRY_MS = 500, RETRY_MAX_MS = 8000;

export class Job {
  ended = false;
  readonly end: Promise<End>;
  private last = 0;
  private wait = RETRY_MS;
  private lost = false;
  private stream: EventSource | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private finish!: (e: End) => void;

  constructor(readonly id: string, private heard: Heard) {
    this.end = new Promise(resolve => {
      this.finish = e => { if (!this.ended) { this.close(); resolve(e); } };
    });
    this.connect();
  }

  /** No longer listened to. The job itself is the node's (`api.cancelJob`). */
  close(): void {
    this.ended = true;
    clearTimeout(this.timer);
    this.stream?.close();
  }

  private connect(): void {
    const es = this.stream = api.jobEvents(this.id, this.last);
    const on = <T>(kind: string, fn: (d: T) => void) => es.addEventListener(kind, e => {
      const n = parseInt(e.lastEventId, 10);
      if (n > this.last) this.last = n;
      this.wait = RETRY_MS;
      fn(JSON.parse(e.data) as T);
    });
    on<{ stuck?: boolean; quiet_s?: number; where?: string }>('status', s => {
      if (this.lost) { this.lost = false; this.heard.back(); }
      if (s.stuck) this.heard.stuck(s.quiet_s ?? 0, s.where ?? '?');
    });
    on<{ result: unknown; search_id: string | null }>('result', d => this.heard.result?.(d));
    on<{ text: string }>('delta', d => this.heard.delta?.(d.text));
    on<{ sources: { n: number; reading: string }[] }>('reading', d => this.heard.reading?.(d.sources));
    on<{ count: number }>('read', d => this.heard.read?.(d.count));
    on<{ quiet_s?: number; where?: string }>('stuck', d => this.heard.stuck(d.quiet_s ?? 0, d.where ?? '?'));
    on('moving', () => this.heard.moving());
    on<End>('end', d => this.finish(d));
    es.onerror = () => {
      if (this.ended || this.stream !== es) return;
      if (es.readyState === EventSource.CLOSED) {          // refused: the node does not hold it
        this.finish({ state: 'dropped', reason: 'the node no longer holds it (it restarted, or the question ended long ago)' });
        return;
      }
      es.close();
      this.lost = true;
      this.heard.lost();
      this.timer = setTimeout(() => this.connect(), this.wait);
      this.wait = Math.min(this.wait * 2, RETRY_MAX_MS);
    };
  }
}
