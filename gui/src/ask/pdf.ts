import type { Hit, Pictures, Plate } from '../types';
import { session } from './session';
import { titleOf } from './Results';
import { language, passageShown, translated } from './translator';

/** The references of a saved PDF: each result as the search gave it, with what
 *  the reader sees in its place (07 §7.4 `POST /api/ask/pdf`). */
export function references(): object[] {
  const { found, read } = session.get();
  return (found?.hits ?? []).map((h, i) => {
    const src = h.lang || '?', t = titleOf(h), title = translated(src, t), passage = passageShown(src, h.text ?? '');
    return {
      ...h, n: i + 1, title: title ?? t, title_original: title === null ? null : t,
      chapter: h.chapter ? translated(src, h.chapter) ?? h.chapter : null,
      passage: passage.text, translated_to: passage.translated ? language() : null,
      read: read === null ? null : i < read, plates: [...(h.plates ?? []), ...pictures(h)],
    };
  });
}
/** The record's own pictures, as plates: a drawn one is named by its address's own keys. */
function pictures(h: Hit): (Plate & { collection?: string; uid?: string })[] {
  const p: Pictures | undefined = h.pictures ?? h.described?.pictures;
  const drawn = [[p?.preview?.url, p?.preview?.credit ?? ''], [h.matched_figure?.url, 'found by this picture']] as const;
  return [
    ...drawn.flatMap(([url, caption]) => {
      if (!url) return [];
      const q = new URL(url, location.href).searchParams;
      return [{ kind: 'img' as const, caption, hash: q.get('hash') ?? '', collection: q.get('collection') ?? '', uid: q.get('uid') ?? '' }];
    }),
    ...(p?.link ? [{ kind: 'link' as const, href: p.link, caption: 'at ' + (p.at || 'the Met') }] : []),
  ];
}
