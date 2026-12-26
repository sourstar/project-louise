import { useSyncExternalStore } from 'react';

/** What a screen shows, kept outside it. */
export class Store<T extends object> {
  private now: T;
  private readonly seen = new Set<() => void>();
  constructor(first: T) { this.now = first; }
  get = (): T => this.now;
  set(patch: Partial<T>): void { this.now = { ...this.now, ...patch }; this.seen.forEach(f => f()); }
  watch = (f: () => void): (() => void) => { this.seen.add(f); return () => { this.seen.delete(f); }; };
}
export const useStore = <T extends object>(s: Store<T>): T => useSyncExternalStore(s.watch, s.get);
