/** A SPOKEN QUESTION as the node takes it: 16-bit samples at 16 kHz, one
 *  channel, in a WAV. It ends by itself after a silence; what is speech is the
 *  node's to say (app/ask/transcribe.py). The sound is kept in memory alone. */
export const RATE = 16000;
const SILENCE_S = 1.5, MAX_S = 60, NOTHING_S = 8;
/** Louder than this over the quietest heard so far counts as a voice. */
const OVER_NOISE = 3, FLOOR = 0.006;

/** `min`, `max`: seconds it does not end before, nor go on after. `deaf`: seconds left out once the
 *  microphone gives sound, for the tone that says "speak". */
export class Recording {
  private readonly min: number;
  private readonly max: number;
  private deaf: number;
  constructor(min = 0, max = MAX_S, deaf = 0) { this.min = min; this.max = max; this.deaf = deaf; }
  private readonly parts: Int16Array[] = [];
  private length = 0;
  private noise = Infinity;
  private spoke = false;
  private quiet = 0;
  /** A car's Bluetooth gives zeros for seconds before it gives sound: until the
   *  first sample that is not zero the screen does not say "speak". */
  awake = false;

  /** One window of the microphone; true where the recording is over. */
  add(data: ArrayBuffer, rate: number, channels: number): boolean {
    const all = new Int16Array(data, 0, data.byteLength >> 1), frames = Math.floor(all.length / channels);
    const n = Math.floor(frames * RATE / rate), out = new Int16Array(n);
    let sum = 0;
    for (let i = 0; i < n; i++) {
      // the mean of what falls in the sample: enough of a low-pass for speech
      const from = Math.floor(i * rate / RATE), to = Math.max(from + 1, Math.floor((i + 1) * rate / RATE));
      let v = 0;
      for (let k = from; k < to; k++) v += all[k * channels] ?? 0;
      out[i] = v / (to - from);
      sum += out[i]! * out[i]!;
    }
    if (!n) return false;
    this.awake ||= sum > 0;
    if (this.awake && this.deaf > 1e-6) { this.deaf -= n / RATE; return false; }
    this.parts.push(out); this.length += n;
    const seconds = n / RATE, level = Math.sqrt(sum / n) / 32768;
    if (this.awake && level > 0) this.noise = Math.min(this.noise, level);
    if (level > Math.max(FLOOR, this.noise * OVER_NOISE)) { this.spoke = true; this.quiet = 0; } else this.quiet += seconds;
    if (this.spoke) return (this.quiet >= SILENCE_S && this.seconds >= this.min) || this.seconds >= this.max - 0.3;
    return this.quiet >= (this.awake ? NOTHING_S : 2 * NOTHING_S);
  }
  get seconds(): number { return this.length / RATE; }
  get heard(): boolean { return this.spoke; }

  wav(): Uint8Array {
    const bytes = new Uint8Array(44 + this.length * 2), v = new DataView(bytes.buffer);
    const word = (at: number, s: string) => { for (let i = 0; i < 4; i++) v.setUint8(at + i, s.charCodeAt(i)); };
    word(0, 'RIFF'); v.setUint32(4, 36 + this.length * 2, true); word(8, 'WAVE'); word(12, 'fmt '); v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    word(36, 'data'); v.setUint32(40, this.length * 2, true);
    let at = 44;
    for (const p of this.parts) for (const s of p) { v.setInt16(at, s, true); at += 2; }
    return bytes;
  }
}
