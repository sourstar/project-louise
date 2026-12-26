import { Store } from '../store';

export const toasts = new Store<{ said: { id: number; text: string }[] }>({ said: [] });
let last = 0;
/** One line at the foot of the page, for four seconds. */
export function toast(text: string): void {
  const id = ++last;
  toasts.set({ said: [...toasts.get().said, { id, text }] });
  setTimeout(() => toasts.set({ said: toasts.get().said.filter(t => t.id !== id) }), 4200);
}
