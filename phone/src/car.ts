/** ANDROID AUTO (modules/car): what the car shows, and what is pressed or said there. */
import { requireOptionalNativeModule } from 'expo';
import { Guidance } from './guidance.ts';
import type { Drawing } from './map.ts';

/** What a locked screen cannot show. */
export type Tone = 'speak' | 'heard' | 'failed';
export interface Pressed { command: 'go' | 'hold' | 'next' | 'more' | 'ask' | 'speak'; question: string }
interface Native {
  show(state: 'off' | 'held' | 'telling', title: string, says: string): void;
  connected(): boolean;
  map(drawing: string | null): void;
  ear(open: boolean): void;
  awake(on: boolean): void;
  tone(name: Tone): void;
  addListener(event: 'command', heard: (p: Pressed) => void): { remove(): void };
  addListener(event: 'guidance', heard: (g: { on: boolean }) => void): { remove(): void };
}
const native = requireOptionalNativeModule<Native>('LouiseCar');
let last = '', drawn = '';
/** A navigation app beside Louise, Google Maps say (Guidance.kt). */
export const guidance = new Guidance();
native?.addListener('guidance', g => guidance.set(g.on));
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
  /** The microphone may be opened with the screen locked, from now on or no longer (EarService.kt). */
  ear: (open: boolean): void => native?.ear(open),
  /** While a question is answered the phone does not sleep, and the app's timers run (Awake.kt). */
  awake: (on: boolean): void => native?.awake(on),
  tone: (name: Tone): void => native?.tone(name),
  pressed(heard: (p: Pressed) => void): () => void { const s = native?.addListener('command', heard); return () => s?.remove(); },
};
