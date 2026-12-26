/** ANDROID AUTO (modules/car): what the car shows, and what is pressed or said there. */
import { requireOptionalNativeModule } from 'expo';

export interface Pressed { command: 'go' | 'hold' | 'next' | 'more' | 'ask'; question: string }
interface Native {
  show(state: 'off' | 'held' | 'telling', title: string, says: string): void;
  addListener(event: 'command', heard: (p: Pressed) => void): { remove(): void };
}
const native = requireOptionalNativeModule<Native>('LouiseCar');
let last = '';
export const car = {
  show(state: 'off' | 'held' | 'telling', title: string, says: string): void {
    const now = JSON.stringify([state, title, says]);
    if (now !== last) { last = now; native?.show(state, title, says); }      // asked at every word of an answer
  },
  pressed(heard: (p: Pressed) => void): () => void { const s = native?.addListener('command', heard); return () => s?.remove(); },
};
