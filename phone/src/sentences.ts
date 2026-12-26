/** Where an answer is cut to be read aloud: at the end of its sentences. The
 *  rules are the web page's (app/static/voice.js `lineSentences`, the branch
 *  without `Intl.Segmenter`, which the phone's JavaScript engine does not have). */
const MIN_SENTENCE = 24;
const TITLES = new Set(('dr mr mrs ms prof st jr sr sig sigg dott ing avv arch geom rag on mme mlle mgr pr hr fr frl sra srta '
  + 'abs art artt nr hrn vgl cfr pag pp cap v vs cit ca sez sec cod civ reg dir vol capt col gen lt rev gov sen').split(' '));
/** "G. Cesare", "am 1. Januar", "art. 5": a full stop that ends no sentence. */
function endsInName(p: string): boolean {
  if (/(?:^|\s)\d{1,2}\.$/.test(p)) return true;
  const m = /(?:^|[\s(«"'“‘])(\p{L}{1,5})\.$/u.exec(p)?.[1];
  return !!m && (m.length === 1 || TITLES.has(m.toLowerCase()));
}
/** Heard, not seen: the marks of Markdown and the citations are not words. */
const plain = (line: string) => line.replace(/^\s*(?:#{1,6}|[-*+>]|\d+[.)])\s+/, '').replace(/[*_`]+/g, '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\s+/g, ' ').trim();

/** The pieces that are final from `at` on, and where the next begins. The open
 *  line keeps its last piece until more is written or the answer has `ended`. */
export function cut(text: string, at: number, ended: boolean): { pieces: string[]; at: number } {
  const pieces: string[] = [];
  const give = (s: string) => { const p = plain(s); if (/[\p{L}\p{N}]/u.test(p)) pieces.push(p); };
  while (at < text.length) {
    const nl = text.indexOf('\n', at), whole = nl >= 0 || ended, line = text.slice(at, nl < 0 ? undefined : nl);
    let from = 0;
    // a stop, what closes it, and a blank after: "3.5" and "Louise.org" go on
    for (const m of line.matchAll(/[.!?…]+["'»”)\]]*(?:\s*\[\d+\])*(?=\s)|[。！？]+/g)) {
      const end = m.index + m[0].length, s = line.slice(from, end);
      if (s.trim().length < MIN_SENTENCE || endsInName(s.trimEnd())) continue;
      if (!whole && !line.slice(end).trim()) break;
      give(s); from = end;
    }
    if (!whole) return { pieces, at: at + from };
    give(line.slice(from));
    at = nl < 0 ? text.length : nl + 1;
  }
  return { pieces, at };
}
