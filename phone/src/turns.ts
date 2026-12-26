/** THE TURNS SAID ALOUD (docs/notes/client-interfaces.md §9): once well before a turn and once at it, by the distance
 *  still to go and the speed. What is said is made ready while it is far: the node may be out of reach at the turn.
 *  As the rest, no clock: every step is taken when a position comes. */
import { metres } from './goal.ts';

export type Kind = 'left' | 'right' | 'slightly_left' | 'slightly_right' | 'sharply_left' | 'sharply_right' | 'keep_left' | 'keep_right' | 'back' | 'roundabout';
/** `at_m`: along the way, from its start. `name`: the street turned into. */
export interface Turn { at_m: number; kind: Kind; exit?: number; name?: string }

/** `in`: D is the distance, T what to do. `exit`: N its number. */
type Said = Record<Exclude<Kind, 'roundabout'>, string> & { in: string; exit: string; round: string; then: string };
const say = (inD: string, then: string, exit: string, round: string, left: string, right: string, sl: string, sr: string, hl: string, hr: string, kl: string, kr: string, back: string): Said =>
  ({ in: inD, then, exit, round, left, right, slightly_left: sl, slightly_right: sr, sharply_left: hl, sharply_right: hr, keep_left: kl, keep_right: kr, back });
const SAID: Record<string, Said> = {
  en: say('In D, T', 'Then T', 'at the roundabout take exit N', 'enter the roundabout', 'turn left', 'turn right', 'bear left', 'bear right', 'turn sharp left', 'turn sharp right', 'keep left', 'keep right', 'make a U-turn'),
  de: say('In D T', 'Danach T', 'im Kreisverkehr Ausfahrt N nehmen', 'in den Kreisverkehr fahren', 'links abbiegen', 'rechts abbiegen', 'halb links abbiegen', 'halb rechts abbiegen', 'scharf links abbiegen', 'scharf rechts abbiegen', 'links halten', 'rechts halten', 'wenden'),
  it: say('Tra D T', 'Poi T', "alla rotatoria prendi l'uscita N", 'entra nella rotatoria', 'gira a sinistra', 'gira a destra', 'svolta leggermente a sinistra', 'svolta leggermente a destra', 'gira stretto a sinistra', 'gira stretto a destra', 'tieni la sinistra', 'tieni la destra', "fai inversione a U"),
  fr: say('Dans D, T', 'Puis T', 'au rond-point, prenez la sortie N', 'entrez dans le rond-point', 'tournez à gauche', 'tournez à droite', 'tournez légèrement à gauche', 'tournez légèrement à droite', 'tournez franchement à gauche', 'tournez franchement à droite', 'serrez à gauche', 'serrez à droite', 'faites demi-tour'),
  es: say('En D, T', 'Después, T', 'en la rotonda, tome la salida N', 'entre en la rotonda', 'gire a la izquierda', 'gire a la derecha', 'gire ligeramente a la izquierda', 'gire ligeramente a la derecha', 'gire cerrado a la izquierda', 'gire cerrado a la derecha', 'manténgase a la izquierda', 'manténgase a la derecha', 'cambie de sentido'),
  pt: say('Em D, T', 'Depois, T', 'na rotunda, saia na saída N', 'entre na rotunda', 'vire à esquerda', 'vire à direita', 'vire ligeiramente à esquerda', 'vire ligeiramente à direita', 'vire acentuadamente à esquerda', 'vire acentuadamente à direita', 'mantenha-se à esquerda', 'mantenha-se à direita', 'faça inversão de marcha'),
  nl: say('Over D T', 'Daarna T', 'op de rotonde afslag N nemen', 'de rotonde oprijden', 'linksaf slaan', 'rechtsaf slaan', 'schuin links aanhouden', 'schuin rechts aanhouden', 'scherp linksaf slaan', 'scherp rechtsaf slaan', 'links aanhouden', 'rechts aanhouden', 'omkeren'),
  pl: say('Za D T', 'Potem T', 'na rondzie zjazd numer N', 'wjedź na rondo', 'skręć w lewo', 'skręć w prawo', 'skręć lekko w lewo', 'skręć lekko w prawo', 'skręć ostro w lewo', 'skręć ostro w prawo', 'trzymaj się lewej strony', 'trzymaj się prawej strony', 'zawróć'),
  ru: say('Через D T', 'Затем T', 'на кольце съезд номер N', 'въезжайте на кольцо', 'поверните налево', 'поверните направо', 'плавно поверните налево', 'плавно поверните направо', 'резко поверните налево', 'резко поверните направо', 'держитесь левее', 'держитесь правее', 'развернитесь'),
  tr: say('D sonra T', 'Ardından T', 'dönel kavşakta N numaralı çıkıştan çıkın', 'dönel kavşağa girin', 'sola dönün', 'sağa dönün', 'hafif sola dönün', 'hafif sağa dönün', 'keskin sola dönün', 'keskin sağa dönün', 'solda kalın', 'sağda kalın', 'geri dönün'),
  ja: say('D先、T', 'その先、T', 'ロータリーでN番目の出口です', 'ロータリーに入ります', '左折です', '右折です', '斜め左です', '斜め右です', '大きく左折です', '大きく右折です', '左側を進みます', '右側を進みます', 'Uターンです'),
  zh: say('D后，T', '然后T', '进入环岛，从第N个出口驶出', '进入环岛', '左转', '右转', '向左前方行驶', '向右前方行驶', '向左急转', '向右急转', '靠左行驶', '靠右行驶', '掉头'),
  fa: say('پس از D، T', 'سپس T', 'در میدان از خروجی N خارج شوید', 'وارد میدان شوید', 'به چپ بپیچید', 'به راست بپیچید', 'کمی به چپ بپیچید', 'کمی به راست بپیچید', 'تند به چپ بپیچید', 'تند به راست بپیچید', 'در سمت چپ بمانید', 'در سمت راست بمانید', 'دور بزنید'),
};
const what = (t: Turn, s: Said) => (t.kind !== 'roundabout' ? s[t.kind] : t.exit ? s.exit.replace('N', String(t.exit)) : s.round);
const comma: Record<string, string> = { ja: '、', zh: '，', fa: '، ' }, stop: Record<string, string> = { ja: '。', zh: '。' };
const whole = (text: string, name: string | undefined, lang: string) => {
  const all = text + (name ? (comma[lang] ?? ', ') + name : '') + (stop[lang] ?? '.');
  return all[0]!.toLocaleUpperCase(lang) + all.slice(1);
};
/** What is said of a turn: `in_m` before it, or at it (0), with the one that follows at once. */
export function said(t: Turn, in_m: number, lang: string, next: Turn | null = null): string {
  const l = SAID[lang] ? lang : 'en', s = SAID[l]!;
  if (in_m) {
    // German bends the measure after "in"
    const far = metres(in_m, l, true).replace(/^(.*)eter$/, (all, m: string) => (l === 'de' && !/^1\D/.test(m) ? m + 'etern' : all));
    return whole(s.in.replace(/D(?![a-z])/, () => far).replace(/T$/, () => what(t, s)), t.name, l);
  }
  return whole(what(t, s), t.name, l) + (next ? (l === 'ja' || l === 'zh' ? '' : ' ') + whole(s.then.replace(/T$/, () => what(next, s)), undefined, l) : '');
}

/** Told before: at a motorway's speed a kilometre, in a town two hundred metres. */
export const before = (speed: number) => (speed > 22 ? 1000 : speed > 12 ? 500 : 200);
/** Told at it: eight seconds away, which it takes to be said and done. */
export const close = (speed: number) => Math.max(40, speed * 8);
/** Made ready this long before it is said. */
const READY_S = 60, AGAIN = 5_000;
/** Past this part of the last stretch it is too late to say. */
const LATE = 0.5;

interface Does {
  /** The sound of a sentence; null where nothing is said. */
  sound(text: string, lang: string, stop: AbortSignal): Promise<ArrayBuffer | null>;
  /** Over whatever is being read. */
  say(sound: ArrayBuffer): void;
  /** The node did not make it in time: the turn is on the map alone. */
  missed(): void;
  now?: () => number;
}

export class Turns {
  private readonly does: Does;
  private readonly now: () => number;
  private made = new Map<string, { sound: ArrayBuffer | null; at: number }>();
  private done = new Set<string>();
  private stop = new AbortController();
  constructor(does: Does) { this.does = does; this.now = does.now ?? Date.now; }

  /** Another way, or none. */
  clear(): void { this.stop.abort(); this.stop = new AbortController(); this.made.clear(); this.done.clear(); }

  at(turns: Turn[], passed: number, speed: number | null, lang: string): void {
    const v = speed ?? 0, k = turns.findIndex(t => t.at_m > passed);
    if (k < 0) return;
    const t = turns[k]!, left = t.at_m - passed, far = before(v), near = close(v);
    const after = turns[k + 1], joined = after && after.at_m - t.at_m <= near ? after : null;
    const key = (n: Turn, w: string) => `${Math.round(n.at_m)} ${w}`, now = said(t, 0, lang, joined);
    if (left <= near) {
      // the one that follows at once is said with it: not from afar, and ready when it comes
      if (joined) { this.done.add(key(joined, 'far')); this.make(said(joined, 0, lang), lang); }
      if (this.done.has(key(t, 'now'))) return;
      const told = this.give(now);
      if (told || left < near * LATE) this.done.add(key(t, 'now'));
      if (!told) { if (left < near * LATE) this.does.missed(); else this.make(now, lang); }
      return;
    }
    const ready = [now];
    if (!this.done.has(key(t, 'far')) && far > near * 1.5) {
      const text = said(t, far, lang);
      // it says a distance, so it is said there or not at all
      if (left <= far * 0.75 || (left <= far && this.give(text))) this.done.add(key(t, 'far'));
      else ready.unshift(text);
    }
    if (left <= far + Math.max(500, v * READY_S)) ready.forEach(r => this.make(r, lang));
  }

  private make(text: string, lang: string): void {
    const m = this.made.get(text);
    if (m && (m.sound || m.at < 0 || this.now() - m.at < AGAIN)) return;
    const mine = { sound: null as ArrayBuffer | null, at: -1 }, made = this.made;       // -1: on its way
    made.set(text, mine);
    this.does.sound(text, lang, this.stop.signal).then(s => { mine.sound = s; mine.at = this.now(); }, () => { mine.at = this.now(); });
  }
  private give(text: string): boolean {
    const sound = this.made.get(text)?.sound;
    if (sound) this.does.say(sound);
    return !!sound;
  }
}
