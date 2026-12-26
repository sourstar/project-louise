/** WHO IS THERE, SAID ALOUD: "it's me and Heike", "Heike is with us", "Uschi got out", "it's only me", in the
 *  languages Louise answers in, whichever the phone's own. Pure and by pattern: the whole sentence is one of these,
 *  with a name in it, or it is a question like any other. Taking a question for this would lose the question. */
export type Presence = { kind: 'are' | 'join' | 'left'; names: string[]; lang: string };
interface Said {
  /** All who are there, beside who speaks. */ are: string[];
  join: string[]; left: string[]; alone: string[];
  /** What begins no name. */ no: string;
  /** Between two names, where it is not the comma. */ and: string;
  /** Said back: who listens now. */ now: string; only: string;
}
// L is one name or several
const SAID: Record<string, Said> = {
  en: { and: ' and ', now: 'With you now', only: 'Now only you are listening.', no: 'i you he she it we they who what where which nobody everybody everyone someone somebody the a an my your his her our this that',
    are: ["(?:(?:it's|it is|we're|we are) )?(?:just |only )?me(?: and|,) L(?: here| today)?", "(?:(?:it's|it is|we're|we are) )?(?:just |only )?L and (?:me|i)(?: are here| here| today)?"],
    join: ["L (?:is|are) (?:here |now |also |back )*with (?:me|us)(?: now| here| today| too| again)?", "with (?:me|us) (?:is|are) L", "(?:i'm|i am|we're|we are) (?:here |now )?with L(?: now| today)?", "L (?:has |have |just )*(?:got in|gotten in|joined|joined us|joined me)"],
    left: ["L (?:has |have |is |are |just )*(?:left|left us|got out|gotten out|gone|no longer (?:here|with (?:me|us))|not (?:here|with (?:me|us)) any ?more)"],
    alone: ["(?:it's |it is )?(?:just|only) me(?: now| again| here)?", "(?:i'm|i am) (?:now )?(?:alone|on my own|by myself)(?: now| again)?"] },
  de: { and: ' und ', now: 'Jetzt mit Ihnen', only: 'Jetzt hören nur Sie zu.', no: 'ich du er sie es wir ihr wer was wo welche welcher niemand jemand jeder alle der die das ein eine mein meine dein deine sein seine unser unsere dieser diese',
    are: ["(?:(?:das|hier|wir|es) (?:sind|ist) )?(?:nur )?ich(?: und|,) L(?: sind (?:hier|da|im auto|unterwegs))?", "(?:(?:das|hier|wir|es) (?:sind|ist) )?(?:nur )?L und ich(?: sind (?:hier|da|im auto|unterwegs))?"],
    join: ["L (?:ist|sind) (?:jetzt |heute |auch |hier |wieder )*(?:bei|mit) (?:mir|uns)(?: da| hier| im auto| dabei)?", "L (?:ist|sind) (?:jetzt |heute |auch |wieder |gerade )*(?:mit )?(?:dabei|eingestiegen|im auto|zugestiegen)", "(?:bei|mit) (?:mir|uns) (?:ist|sind) (?:jetzt |heute |auch )*L", "(?:ich bin|wir sind) (?:jetzt |heute |hier )*mit L(?: unterwegs| hier| da| im auto)?"],
    left: ["L (?:ist|sind) (?:jetzt |gerade |schon )*(?:ausgestiegen|weg|gegangen|nicht mehr (?:da|dabei|hier|im auto|bei (?:mir|uns)))"],
    alone: ["(?:es bin |jetzt bin |hier bin )?nur (?:noch )?ich(?: hier| da)?", "(?:ich bin|jetzt bin ich|bin) (?:jetzt |wieder |hier )*alleine?(?: hier| im auto| unterwegs)?"] },
  it: { and: ' (?:e|ed) ', now: 'Ora con te', only: 'Ora ascolti solo tu.', no: 'io tu lui lei noi voi loro chi che cosa dove quale nessuno qualcuno tutti il lo la i gli le un uno una mio mia tuo tua suo sua questo questa',
    are: ["(?:siamo |ci siamo )?(?:solo )?io(?: ed?|,) L", "(?:siamo |ci siamo )?(?:solo )?L ed? io"],
    join: ["L (?:è|sono) (?:qui |ora |adesso |anche |oggi )*con (?:me|noi)(?: ora| adesso| oggi| in macchina)?", "L (?:è|sono) (?:appena )?salit[aoei](?: in macchina)?", "con (?:me|noi) (?:c'è|ci sono|è|sono) (?:anche )?L", "c'è (?:anche )?L(?: qui)? con (?:me|noi)", "(?:sono|siamo) (?:qui |oggi |in macchina )*con L"],
    left: ["L (?:è|sono) (?:appena |già )?(?:sces[aoei]|andat[aoei] via|uscit[aoei])(?: dalla macchina)?", "L non (?:è|sono|c'è|ci sono) più(?: qui| con me| con noi| in macchina)?"],
    alone: ["(?:ora |adesso )?(?:ci )?(?:sono )?(?:solo|soltanto) io", "(?:ora |adesso )?sono (?:di nuovo |rimast[oa] |qui )*(?:da )?sol[oa](?: in macchina| ora| adesso)?"] },
  fr: { and: ' et ', now: 'Avec vous maintenant', only: 'Maintenant, vous seul écoutez.', no: "je tu il elle on nous vous ils elles qui que quoi où quel quelle personne quelqu'un tout le la les un une mon ma mes ton ta son sa ce cette",
    are: ["(?:c'est |il y a |nous sommes )?(?:juste )?moi(?: et|,) L", "(?:c'est |il y a |nous sommes )?(?:juste )?L et moi"],
    join: ["L (?:est|sont) (?:ici |maintenant |aussi )*avec (?:moi|nous)(?: maintenant| aussi)?", "L (?:est|sont) montée?s?(?: dans la voiture| en voiture)?", "avec (?:moi|nous)(?:,)? (?:il y a|c'est) L", "(?:je suis|nous sommes|on est) (?:ici )?avec L"],
    left: ["L (?:est|sont) (?:partie?s?|descendue?s?|sortie?s?)", "L (?:n')?(?:est|sont|n'est|ne sont) plus (?:là|ici|avec (?:moi|nous))"],
    alone: ["(?:c'est |il n'y a que |il n'y a plus que )?(?:juste )?moi(?: seule?)?", "je suis (?:de nouveau |maintenant )?(?:tout |toute )?seule?(?: maintenant)?"] },
  es: { and: ' (?:y|e) ', now: 'Ahora contigo', only: 'Ahora solo escuchas tú.', no: 'yo tú él ella nosotros ellos ellas quién que qué dónde cuál nadie alguien todos el la los las un una mi tu su este esta esto',
    are: ["(?:somos |estamos )?(?:solo |sólo )?yo(?: y|,) L", "(?:somos |estamos )?(?:solo |sólo )?L y yo"],
    join: ["L (?:está|están|va|van) (?:aquí |ahora |también )*(?:conmigo|con nosotr[oa]s)(?: ahora| también)?", "L (?:se )?(?:ha|han|acaba de|acaban de)? ?(?:subido|subir|subió)(?: al coche)?", "(?:conmigo|con nosotr[oa]s) (?:está|están|va|van) L", "(?:estoy|estamos|voy|vamos) (?:aquí )?con L"],
    left: ["L (?:ya )?(?:se )?(?:ha|han)? ?(?:ido|bajado|bajó|fue)(?: del coche)?", "L ya no (?:está|están)(?: aquí| conmigo| con nosotr[oa]s)?"],
    alone: ["(?:ahora )?(?:solo |sólo )(?:estoy |soy )?yo", "(?:ahora )?estoy (?:otra vez |de nuevo )?sol[oa](?: ahora)?"] },
  pt: { and: ' e ', now: 'Agora consigo', only: 'Agora só você está a ouvir.', no: 'eu tu ele ela nós vocês eles elas quem que onde qual ninguém alguém todos o a os as um uma meu minha teu tua seu sua este esta isto',
    are: ["(?:somos |estamos )?(?:só )?eu(?: e|,) (?:[oa] )?L", "(?:somos |estamos )?(?:só )?(?:[oa] )?L e eu"],
    join: ["(?:[oa]s? )?L (?:está|estão) (?:aqui |agora |também )*(?:comigo|conn?osco)(?: agora| também)?", "(?:[oa]s? )?L (?:entrou|entraram)(?: no carro)?", "(?:comigo|conn?osco) (?:está|estão) (?:[oa]s? )?L", "(?:estou|estamos) (?:aqui )?com (?:[oa] )?L"],
    left: ["(?:[oa]s? )?L (?:já )?(?:saiu|saíram|foi embora|foram embora)(?: do carro)?", "(?:[oa]s? )?L já não (?:está|estão)(?: aqui| comigo| conn?osco)?"],
    alone: ["(?:agora )?(?:sou |estou )?só eu(?: agora)?", "(?:agora )?estou (?:de novo |outra vez )?sozinh[oa](?: agora)?"] },
  nl: { and: ' en ', now: 'Nu bij u', only: 'Nu luistert alleen u.', no: 'ik jij je hij zij ze wij we jullie wie wat waar welke niemand iemand iedereen de het een mijn jouw zijn haar ons onze deze dit dat',
    are: ["(?:(?:het|dit|wij|we) (?:zijn|is) )?(?:alleen )?(?:ik|mij)(?: en|,) L", "(?:(?:het|dit|wij|we) (?:zijn|is) )?(?:alleen )?L en ik"],
    join: ["L (?:is|zijn) (?:nu |ook |hier |vandaag )*bij (?:mij|me|ons)(?: nu| ook)?", "L (?:is|zijn) (?:nu |net |ook )*(?:ingestapt|erbij|in de auto)", "bij (?:mij|me|ons) (?:is|zijn) L", "(?:ik ben|we zijn|wij zijn) (?:hier )?met L(?: onderweg)?"],
    left: ["L (?:is|zijn) (?:nu |net |al )*(?:uitgestapt|weg|vertrokken|er niet meer|niet meer (?:hier|bij (?:mij|me|ons)))"],
    alone: ["alleen (?:nog )?ik(?: nu)?", "ik ben (?:nu |weer )*alleen(?: nu)?"] },
  pl: { and: ' i ', now: 'Teraz z Tobą', only: 'Teraz słuchasz tylko Ty.', no: 'ja ty on ona my wy oni one kto co gdzie który która nikt ktoś wszyscy mój moja moje twój twoja jego jej ten ta to',
    are: ["(?:to |jesteśmy )?(?:tylko )?ja(?: i|,) L", "(?:to |jesteśmy )?(?:tylko )?L i ja"],
    join: ["L (?:jest|są) (?:teraz |tu |też )*(?:ze mną|z nami)(?: teraz)?", "(?:ze mną|z nami) (?:jest|są) L", "L (?:wsiadła|wsiadł|wsiedli|wsiadły)"],
    left: ["L (?:już )?(?:wysiadła|wysiadł|wysiedli|wysiadły|poszła|poszedł|poszli)", "L już nie ma"],
    alone: ["(?:teraz )?(?:jestem )?tylko ja", "(?:teraz )?jestem (?:znowu |teraz )?sama?"] },
  ru: { and: ' и ', now: 'Сейчас с вами', only: 'Теперь слушаете только вы.', no: 'я ты он она оно мы вы они кто что где какой какая никто все мой моя мои твой твоя его её этот эта это',
    are: ["(?:это |мы )?(?:только )?я(?: и|,) L", "(?:это |мы )?(?:только )?L и я"],
    join: ["L (?:сейчас |тоже |здесь )*(?:со мной|с нами)(?: сейчас)?", "(?:со мной|с нами) (?:сейчас )?L", "L (?:сел|села|сели)(?: в машину)?"],
    left: ["L (?:уже )?(?:вышел|вышла|вышли|ушёл|ушел|ушла|ушли)(?: из машины)?", "L (?:больше|уже) (?:не с нами|не со мной|нет)"],
    alone: ["(?:теперь )?(?:только|лишь) я", "(?:теперь )?я (?:теперь |снова |опять )?(?:один|одна)"] },
  tr: { and: ' (?:ve|ile) ', now: 'Şimdi yanınızda', only: 'Şimdi yalnız siz dinliyorsunuz.', no: 'ben sen o biz siz onlar kim ne nerede hangi kimse herkes biri bir bu şu benim senin onun bizim',
    are: ["(?:sadece )?ben(?: ve|,) L", "(?:sadece )?L (?:ve|ile) ben"],
    join: ["L (?:şimdi |de |da |şu an )*(?:yanımda|yanımızda|benimle|bizimle)", "(?:yanımda|yanımızda) L var", "L (?:arabaya )?bindi(?:ler)?"],
    left: ["L (?:arabadan )?(?:indi|gitti|ayrıldı)(?:ler|lar)?", "L artık (?:yok|burada değil|yanımda değil|yanımızda değil)"],
    alone: ["(?:şimdi |artık )?(?:sadece|yalnızca|yalnız|bir tek) ben(?: varım)?", "(?:şimdi |yine |artık )?(?:yalnızım|tek başımayım)"] },
  ja: { and: '\\s*(?:と|、)\\s*', now: '今一緒にいるのは', only: '今聞いているのはあなただけです。', no: '私 僕 俺 誰 何 どこ 彼 彼女 みんな 誰も',
    are: ["(?:私|僕|俺)と\\s*L(?:です|がいます)?", "L\\s*と(?:私|僕|俺)(?:です|がいます)?"],
    join: ["L\\s*(?:が|も)(?:今)?(?:一緒です|一緒にいます|隣にいます|乗りました|乗った)", "L\\s*と一緒(?:です|にいます)?"],
    left: ["L\\s*(?:が|は)(?:もう)?(?:降りました|降りた|帰りました|帰った|いません)"],
    alone: ["(?:今は)?(?:私|僕|俺)(?:だけ|一人|ひとり)(?:です)?", "(?:今は)?(?:一人|ひとり)です"] },
  zh: { and: '\\s*(?:和|跟|、)\\s*', now: '现在和你在一起的有', only: '现在只有你在听。', no: '我 你 您 他 她 它 我们 你们 他们 她们 谁 什么 哪里 没有人 大家',
    are: ["(?:这里|现在)?(?:只有|是|有)?我(?:和|跟)\\s*L(?:在一起|在这里|在车上)?", "(?:这里|现在)?(?:只有|是|有)?L\\s*(?:和|跟)我"],
    join: ["L\\s*(?:现在|也)*(?:和|跟)(?:我|我们)(?:在一起|在车上)", "L\\s*(?:也)?(?:上车了|来了)"],
    left: ["L\\s*(?:已经)?(?:下车了|走了|离开了|不在了)"],
    alone: ["(?:现在)?(?:只有|只剩)我(?:一个人)?(?:了)?", "(?:现在)?我(?:现在)?(?:是)?一个人(?:了)?"] },
  fa: { and: ' و ', now: 'اکنون همراه شما', only: 'اکنون فقط شما گوش می‌دهید.', no: 'من تو او ما شما آنها کی چه کجا کدام هیچکس همه این آن یک',
    are: ["(?:فقط )?من و L(?: هستیم)?", "(?:فقط )?L و من(?: هستیم)?"],
    join: ["L (?:هم )?(?:الان |اکنون )?(?:با|همراه|پیش) (?:من|ما) (?:است|هست|هستند|هستن)", "(?:با|همراه) (?:من|ما) L (?:است|هست|هستند)", "L سوار شد(?:ند)?"],
    left: ["L (?:پیاده شد|رفت)(?:ند)?", "L دیگر (?:اینجا )?(?:نیست|نیستند)"],
    alone: ["(?:الان |اکنون )?فقط من(?: هستم)?", "(?:الان |اکنون |دوباره )?(?:من )?تنها هستم"] },
};
const PARTS = new Set('van von der den de del della di da dos du la le el al bin ben ibn'.split(' '));
const RULES = Object.fromEntries(Object.entries(SAID).map(([lang, s]) => {
  const all = (forms: string[]) => forms.map(f => new RegExp('^(?:' + f.replace('L', '(?<l>.+?)') + ')$', 'iu'));
  return [lang, { are: all(s.are), join: all(s.join), left: all(s.left), alone: all(s.alone), no: new Set(s.no.split(' ')), and: new RegExp(`\\s*,\\s*(?:${s.and.trim()}\\s+)?|${s.and}`, 'iu') }];
}));

/** The names of a list, or null where one of them is none. */
function names(list: string, r: (typeof RULES)[string]): string[] | null {
  const all = list.split(r.and).map(n => n.trim()).filter(Boolean);
  const name = (n: string) => {
    const words = n.split(' ');
    return n.length <= 40 && words.length <= 3 && !r.no.has(words[0]!.toLowerCase()) && /^[\p{L}\p{M}'\u200c.・ -]+$/u.test(n)
      // where the script has capitals, a name is written with one
      && words.every((w, i) => (i > 0 && PARTS.has(w)) || w[0]!.toLowerCase() === w[0]!.toUpperCase() || w[0] === w[0]!.toUpperCase());
  };
  return all.length > 0 && all.length <= 8 && all.every(name) ? all : null;
}

/** What a sentence says of who is there; null: it is a question. `lang`, the phone's, is tried first. */
export function presence(text: string, lang: string): Presence | null {
  const t = text.normalize('NFC').replace(/[’‘`]/g, "'").replace(/\s+/g, ' ').trim();
  if (/[?？؟]$/.test(t)) return null;
  const said = t.replace(/[\s.!。！…]+$/u, '');
  if (said.length > 200) return null;
  for (const l of [lang, ...Object.keys(RULES)]) {
    const r = RULES[l];
    if (!r) continue;
    if (r.alone.some(f => f.test(said))) return { kind: 'are', names: [], lang: l };
    for (const kind of ['left', 'are', 'join'] as const) for (const f of r[kind]) {
      const list = f.exec(said)?.groups?.l, got = list ? names(list, r) : null;
      if (got) return { kind, names: got, lang: l };
    }
  }
  return null;
}

/** Said back, so that a name written wrong is heard at once. */
export const listeners = (others: string[], lang: string): string => {
  const s = SAID[lang] ?? SAID.en!;
  return others.length ? `${s.now}: ${others.join(', ')}.` : s.only;
};
