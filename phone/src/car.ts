/** ANDROID AUTO (modules/car): what the car shows, and what is pressed or said there. */
import { requireOptionalNativeModule } from 'expo';
import type { Drawing } from './map.ts';

export interface Pressed { command: 'go' | 'hold' | 'next' | 'more' | 'ask'; question: string }
interface Native {
  show(state: 'off' | 'held' | 'telling', title: string, says: string): void;
  connected(): boolean;
  map(drawing: string | null): void;
  addListener(event: 'command', heard: (p: Pressed) => void): { remove(): void };
}
const native = requireOptionalNativeModule<Native>('LouiseCar');
let last = '', drawn = '';
export const car = {
  show(state: 'off' | 'held' | 'telling', title: string, says: string): void {
    const now = JSON.stringify([state, title, says]);
    if (now !== last) { last = now; native?.show(state, title, says); }      // asked at every word of an answer
  },
  connected: (): boolean => native?.connected() ?? false,
  /** The map, as the picture of what is told (src/map.ts). */
  map(d: Drawing | null): void {
    const now = d ? JSON.stringify(d) : '';
    if (now !== drawn) { drawn = now; native?.map(now || null); }
  },
  pressed(heard: (p: Pressed) => void): () => void { const s = native?.addListener('command', heard); return () => s?.remove(); },
};
