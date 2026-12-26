/** WHERE TO, SAID OR WRITTEN: "take me to Colmar", "stop the route", in the languages Louise answers in, whichever the
 *  phone's own. By pattern and whole, as who is there is (present.ts): a sentence that is none of these is a question. */
export type Goal = { kind: 'to'; names: string[]; lang: string } | { kind: 'end'; lang: string };
interface Said {
  /** X is the place. */ to: string[]; end: string[];
  /** Said back. */ way: string; about: string; none: string; off: string;
  /** Where the language bends a place's name: what it may be unbent, the likeliest first. */ unbent?: [RegExp, string][];
}
const FR = "(?:à l'|(?:à la|à|au|aux|en|vers|jusqu'à|jusqu'au) )", IT = "(?:(?:a|ad|al|allo|alla|ai|agli|alle|in|nel|nella|verso|per) |(?:all|nell)')", DE = '(?:nach|zum|zur|zu|in den|in die|ins|an den|an die|auf den|auf die)';
const SAID: Record<string, Said> = {
  en: { to: ["(?:(?:can|could|will|would) you )?(?:take|drive|guide|bring|navigate|lead) (?:me|us) to X", "(?:navigate|drive|route) to X", "(?:show me |find me |find |give me )(?:the |a )?(?:route|way|directions) to X", "(?:i|we) (?:want|would like|need) to (?:go|drive|get) to X", "(?:i'd|we'd) like to (?:go|drive|get) to X"],
    end: ["(?:stop|cancel|end|forget) (?:the |this )?(?:route|navigation|directions)", "stop navigating"], way: 'The route to', about: 'about', none: 'I know no place called', off: 'The route is off.' },
  de: { to: [`(?:bring|bringe|fahr|fahre|führ|führe|leite|navigiere?|bringen sie|fahren sie|führen sie|leiten sie|navigieren sie) (?:mich|uns)(?: bitte)? ${DE} X`, `(?:navigiere?|navigieren sie|navigation|route) ${DE} X`, `(?:ich|wir) (?:will|wollen|möchten?|muss|müssen) ${DE} X(?: fahren| gehen)?`, `(?:zeige?|zeigen sie) (?:mir|uns) den weg ${DE} X`],
    end: ["(?:die )?(?:route|navigation) (?:beenden|stoppen|abbrechen|aus)", "(?:beende|stopp|stoppe) die (?:route|navigation)", "brich die (?:route|navigation) ab"], way: 'Die Route nach', about: 'etwa', none: 'Ich kenne keinen Ort namens', off: 'Die Route ist beendet.' },
  it: { to: [`(?:portami|portaci|guidami|guidaci|accompagnami|accompagnaci|mi porti|ci porti|mi guidi|ci guidi) ${IT}X`, `(?:naviga|percorso|itinerario) ${IT}X`, `(?:voglio|vogliamo|vorrei|vorremmo|devo|dobbiamo) andare ${IT}X`, `(?:mostrami|indicami|trova) (?:la strada|il percorso) ${IT}X`],
    end: ["(?:ferma|annulla|termina|interrompi|chiudi) (?:la |il )?(?:navigazione|percorso|itinerario|rotta)"], way: 'Il percorso per', about: 'circa', none: 'Non conosco nessun luogo chiamato', off: 'Il percorso è chiuso.' },
  fr: { to: [`(?:emmène|emmenez|amène|amenez|conduis|conduisez|guide|guidez)[- ](?:moi|nous) ${FR}X`, `(?:navigue|naviguez|itinéraire|route) (?:${FR}|pour )X`, `(?:je veux|nous voulons|on veut|je voudrais|nous voudrions|on voudrait|je dois|nous devons) aller ${FR}X`, `(?:montre|montrez|indique|indiquez)[- ](?:moi|nous) (?:la route|le chemin|l'itinéraire) (?:de |pour aller )?${FR}X`],
    end: ["(?:arrête|arrêtez|annule|annulez|termine|terminez) (?:la |l')(?:navigation|route|itinéraire)"], way: 'La route vers', about: 'environ', none: 'Je ne connais aucun lieu nommé', off: "L'itinéraire est arrêté." },
  es: { to: ["(?:ll[ée]va(?:me|nos)|ll[ée]ve(?:me|nos)|gu[íi]a(?:me|nos)|gu[íi]e(?:me|nos)|(?:me|nos) llevas?) (?:a|al|hasta|hacia) X", "(?:navega|ruta) (?:a|al|hasta|hacia) X", "(?:quiero|queremos|quisiera|me gustaría|tengo que|tenemos que) ir (?:a|al|hasta) X"],
    end: ["(?:para|detén|cancela|termina|quita) la (?:ruta|navegación)"], way: 'La ruta a', about: 'unos', none: 'No conozco ningún lugar llamado', off: 'La ruta ha terminado.' },
  pt: { to: ["(?:leva-(?:me|nos)|leve-(?:me|nos)|(?:me|nos) lev[ae]|guia-(?:me|nos)|guie-(?:me|nos)|(?:me|nos) gui[ae]) (?:ao|à|até|para|a)(?: [oa]s?)? X", "(?:navega|navegue|rota|caminho) (?:ao|à|até|para)(?: [oa])? X", "(?:quero|queremos|queria|gostaria de|preciso de|temos de) ir (?:ao|à|até|para|a)(?: [oa])? X"],
    end: ["(?:para|pare|cancela|cancele|termina|termine) a (?:rota|navegação)"], way: 'O caminho para', about: 'cerca de', none: 'Não conheço nenhum lugar chamado', off: 'A rota terminou.' },
  nl: { to: ["(?:breng|rij|leid|navigeer|gids|rijd) (?:me|mij|ons) (?:naar|tot) X", "(?:navigeer|route|rij|rijd) naar X", "(?:ik|we|wij) (?:wil|willen|moet|moeten) naar X(?: rijden| gaan| toe)?"],
    end: ["(?:stop|beëindig|annuleer) de (?:route|navigatie)"], way: 'De route naar', about: 'ongeveer', none: 'Ik ken geen plaats met de naam', off: 'De route is gestopt.' },
  pl: { to: ["(?:zawieź|zaprowadź|prowadź|zabierz|poprowadź) (?:mnie |nas )?do X", "(?:nawiguj|trasa|jedź|jedźmy) do X", "(?:chcę|chcemy|chciałbym|chciałabym|muszę|musimy) (?:jechać|pojechać|iść|dojechać) do X"],
    end: ["(?:zakończ|zatrzymaj|anuluj|wyłącz) (?:trasę|nawigację)"], way: 'Trasa, cel', about: 'około', none: 'Nie znam miejsca o nazwie', off: 'Trasa zakończona.',
    unbent: [[/owa$/, 'ów'], [/wia$/, 'w'], [/nia$/, 'ń'], [/ania$/, 'ań'], [/a$/, ''], [/a$/, 'o'], [/ki$/, 'ka'], [/gi$/, 'ga'], [/i$/, 'ia'], [/y$/, 'a'], [/dzi$/, 'dź'], [/ic$/, 'ice'], [/$/, 'e']] },
  ru: { to: ["(?:отвези|отвезите|довези|довезите|проведи|проведите|веди|ведите) (?:меня|нас) (?:в|во|на|до|к|ко) X", "(?:маршрут|поехали|едем|навигация) (?:в|во|на|до|к) X", "(?:я хочу|мы хотим|хочу|хотим|мне нужно|нам нужно|мне надо|нам надо) (?:поехать |попасть |доехать |ехать )?(?:в|во|на|до) X"],
    end: ["(?:останови|остановите|отмени|отмените|заверши|завершите|закончи) (?:маршрут|навигацию)"], way: 'Маршрут, цель', about: 'примерно', none: 'Я не знаю места с названием', off: 'Маршрут завершён.',
    unbent: [[/ую площадь$/, 'ая площадь'], [/у$/, 'а'], [/ю$/, 'я'], [/ы$/, 'а'], [/а$/, ''], [/и$/, 'ь'], [/и$/, 'я']] },
  tr: { to: ["(?:beni|bizi) X (?:götür|götürün|götürür müsün|sür)", "X (?:için )?(?:yol tarifi|rota)(?: ver| çiz)?", "X (?:gitmek istiyorum|gitmek istiyoruz|gidelim)"],
    end: ["(?:rotayı|navigasyonu|yol tarifini) (?:durdur|bitir|iptal et|kapat)"], way: 'Rota, hedef', about: 'yaklaşık', none: 'Bu adda bir yer bilmiyorum:', off: 'Rota kapatıldı.',
    unbent: [[/'[yn]?[ae]$/, ''], [/[yn][ae]$/, ''], [/[ae]$/, '']] },
  ja: { to: ["X\\s*(?:まで|へ|に)\\s*(?:連れて行って|連れていって|案内して|行って|ナビして|ナビ)(?:ください|下さい)?", "X\\s*(?:まで|へ|に)\\s*行きたい(?:です)?", "X\\s*(?:まで|へ|に?)の?(?:ルート|道順|道案内)(?:を(?:教えて|出して)(?:ください)?)?"],
    end: ["(?:ルート|ナビ|案内|道案内)を?(?:終了|やめて|止めて|中止)(?:して)?(?:ください)?"], way: '目的地', about: '約', none: 'この名前の場所は見つかりません：', off: '案内を終了しました。' },
  zh: { to: ["(?:请)?(?:带|送)(?:我|我们)(?:去|到)\\s*X", "(?:请)?(?:导航|开车|开)(?:去|到)\\s*X", "(?:我|我们)(?:想|要|想要)(?:去|到)\\s*X", "(?:去|到)\\s*X\\s*的(?:路线|路)"],
    end: ["(?:停止|结束|取消|关闭)(?:导航|路线)"], way: '目的地', about: '大约', none: '我不知道叫这个名字的地方：', off: '导航已结束。' },
  fa: { to: ["(?:لطفا |لطفاً )?(?:من را|مرا|منو|ما را|ما رو) به X (?:ببر|ببرید|برسان|برسانید)", "(?:مسیر|راه|مسیریابی) (?:به |تا )?X", "(?:می‌خواهم|می خواهم|میخواهم|می‌خواهیم) به X بروم"],
    end: ["(?:مسیر|مسیریابی|راهنمایی) را (?:متوقف کن|تمام کن|لغو کن|ببند)"], way: 'مسیر به', about: 'حدود', none: 'جایی به این نام نمی‌شناسم:', off: 'مسیریابی پایان یافت.' },
};
const PLEASE = /^(?:please|bitte|per favore|per piacere|s'il (?:vous|te) plaît|por favor|alsjeblieft|alstublieft|proszę|пожалуйста|lütfen|لطفاً|لطفا)[\s,]+|[\s,]+(?:please|bitte|per favore|per piacere|s'il (?:vous|te) plaît|por favor|alsjeblieft|alstublieft|proszę|пожалуйста|lütfen|لطفاً|لطفا)$/iu;
const RULES = Object.fromEntries(Object.entries(SAID).map(([lang, s]) => {
  const all = (forms: string[]) => forms.map(f => new RegExp('^(?:' + f.replace('X', '(?<x>.+?)') + ')$', 'iu'));
  return [lang, { to: all(s.to), end: all(s.end) }];
}));

/** The names to look for, as said and, where its language bends it, as it may stand on a map. */
function names(said: string, lang: string): string[] {
  const out = [said];
  for (const [bent, to] of SAID[lang]?.unbent ?? []) if (bent.test(said)) out.push(said.replace(bent, to));
  return [...new Set(out)].filter(n => n.length > 1).slice(0, 5);
}

/** Null: it is a question. `lang`, the phone's, is tried first. */
export function goal(text: string, lang: string): Goal | null {
  let t = text.normalize('NFC').replace(/[’‘`]/g, "'").replace(/\s+/g, ' ').trim().replace(/[\s.!?。！？؟…]+$/u, '');
  t = t.replace(PLEASE, '').trim();
  if (!t || t.length > 200) return null;
  for (const l of [lang, ...Object.keys(RULES)]) {
    const r = RULES[l];
    if (!r) continue;
    if (r.end.some(f => f.test(t))) return { kind: 'end', lang: l };
    for (const f of r.to) { const x = f.exec(t)?.groups?.x?.trim(); if (x) return { kind: 'to', names: names(x, l), lang: l }; }
  }
  return null;
}

const unit = (n: number, what: 'kilometer' | 'meter' | 'hour' | 'minute', lang: string, long: boolean): string => {
  // an older Android knows no units
  try { return new Intl.NumberFormat(lang, { style: 'unit', unit: what, unitDisplay: long ? 'long' : 'short', maximumFractionDigits: 1 }).format(n); }
  catch { return `${n} ${{ kilometer: 'km', meter: 'm', hour: 'h', minute: 'min' }[what]}`; }
};
export const metres = (m: number, lang: string, long = false): string =>
  (m < 950 ? unit(Math.max(50, Math.round(m / 50) * 50), 'meter', lang, long) : unit(m < 9500 ? Math.round(m / 100) / 10 : Math.round(m / 1000), 'kilometer', lang, long));
/** "425 km, 3 h 48 min": `long` to be read aloud. */
export function far(length_m: number, seconds: number, lang: string, long = false): string {
  const m = Math.max(1, Math.round(seconds / 60)), about = m < 60 ? m : Math.round(m / 5) * 5, h = Math.floor(about / 60), min = about % 60;
  return `${metres(length_m, lang, long)}, ${(SAID[lang] ?? SAID.en!).about} ${[h && unit(h, 'hour', lang, long), min && unit(min, 'minute', lang, long)].filter(Boolean).join(' ')}`;
}
const words = (lang: string) => SAID[lang] ?? SAID.en!;
export const wayTo = (to: string, length_m: number, seconds: number, lang: string) => `${words(lang).way} ${to}: ${far(length_m, seconds, lang, true)}.`;
export const unknown = (name: string, lang: string) => `${words(lang).none} ${name}.`;
export const ended = (lang: string) => words(lang).off;
