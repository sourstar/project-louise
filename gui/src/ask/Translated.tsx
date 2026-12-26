import { useEffect, useRef, type ReactNode } from 'react';
import { addUnit, useTranslated, type HitRef } from './translator';

interface Props {
  text: string; src: string; order: number; as?: 'span' | 'b'; className?: string; title?: string;
  tail?: boolean; open?: () => boolean; hit?: HitRef; onClick?: () => void;
}

/** A text of the results, in the language chosen; the published one a hover away. */
export function Translated({ text, src, order, as: Tag = 'span', className, title, tail, open, hit, onClick }: Props) {
  const el = useRef<HTMLElement>(null), shown = useTranslated(src, text);
  useEffect(() => addUnit({ text, src, order, el: () => el.current, tail, open, hit }), [text, src, order, tail, open, hit]);
  return (
    <Tag ref={el} dir={tail === undefined ? 'auto' : undefined} data-lang={src} onClick={onClick}
         className={['tr', className, shown.writing && 'translating'].filter(Boolean).join(' ')}
         title={published(text, shown.text !== null, title)}>{shown.text ?? text}</Tag>
  );
}
export const published = (text: string, translated: boolean, title?: string): string | undefined =>
  translated ? `published as: ${text}${title ? ' — ' + title : ''}` : title;

export const Badge = ({ kind, title, children, ...more }: { kind?: string; title?: string; children: ReactNode; [data: `data-${string}`]: unknown }) =>
  <span className={'badge' + (kind ? ' ' + kind : '')} title={title} {...more}>{children}</span>;

export const Away = ({ href, title, className, children }: { href: string; title?: string; className?: string; children: ReactNode }) =>
  <a href={href} title={title} className={className} target="_blank" rel="noopener">{children}</a>;
