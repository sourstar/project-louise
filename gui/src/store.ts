import { useSyncExternalStore } from 'react';

/** A value outside React that components read: the question, the reader's
 *  choices and the translator live longer than one drawing of the page.
 *  React's own `useSyncExternalStore`, not a library: six lines do it. */
export class Store<T extends object> {
  private subscribers = new Set<() => void>();
  constructor(private value: T) {}
  get = (): T => this.value;
  set = (patch: Partial<T>): void => {
    this.value = { ...this.value, ...patch };
    for (const tell of [...this.subscribers]) tell();
  };
  subscribe = (tell: () => void): (() => void) => {
    this.subscribers.add(tell);
    return () => this.subscribers.delete(tell);
  };
}

export function useStore<T extends object>(store: Store<T>): T {
  return useSyncExternalStore(store.subscribe, store.get);
}

/** The browser's storage, which a private window may refuse. */
export const kept = {
  get(area: 'local' | 'session', key: string): string | null {
    try { return (area === 'local' ? localStorage : sessionStorage).getItem(key); } catch { return null; }
  },
  set(area: 'local' | 'session', key: string, value: string): void {
    try { (area === 'local' ? localStorage : sessionStorage).setItem(key, value); } catch { /* not kept */ }
  },
  drop(area: 'local' | 'session', key: string): void {
    try { (area === 'local' ? localStorage : sessionStorage).removeItem(key); } catch { /* not kept */ }
  },
  json<T>(area: 'local' | 'session', key: string): T | null {
    try { return JSON.parse(kept.get(area, key) ?? 'null') as T | null; } catch { return null; }
  },
};
