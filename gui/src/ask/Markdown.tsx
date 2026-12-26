import { memo } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';

/** The model writes Markdown. react-markdown (CommonMark and GFM) draws it as
 *  React elements: nothing the model writes, nor a passage it quotes, ever
 *  becomes HTML of its own. */
interface Node { type: string; value?: string; depth?: number; url?: string; alt?: string; children?: Node[]; data?: object }

/** [n] in the text, outside links and code, opens source n; headings sit below the page's own. */
function citations(sources: number) {
  const split = (text: string): Node[] => text.split(/(\[\d+\])/).filter(Boolean).map(value => {
    const n = /^\[(\d+)\]$/.exec(value)?.[1];
    return n && +n >= 1 && +n <= sources
      ? { type: 'link', url: '#' + n, children: [{ type: 'text', value }], data: { hProperties: { className: 'cite', dataN: n } } }
      : { type: 'text', value };
  });
  const walk = (node: Node): void => {
    if (!node.children) return;
    node.children = node.children.flatMap(c => {
      if (c.type === 'text') return split(c.value ?? '');
      // a picture's address is fetched by the browser: its words are shown instead
      if (c.type === 'image' || c.type === 'imageReference') return [{ type: 'text', value: c.alt ?? '' }];
      if (c.type === 'heading') c.depth = Math.min(6, (c.depth ?? 1) + 2);
      if (c.type !== 'link' && c.type !== 'linkReference') walk(c);
      return [c];
    });
  };
  return () => walk;
}
/** "[1]: …" at a line's start is a source the model lists, not a link's definition. */
const listed = (text: string) => text.replace(/^(\s{0,3})\[(\d+)\]:/gm, '$1\\[$2]:');

export const Markdown = memo(function Markdown({ text, sources, open }: { text: string; sources: number; open: (n: number) => void }) {
  const components: Components = {
    a({ node, href, children }) {
      const n = node?.properties.dataN;
      if (n !== undefined) {
        return <a className="cite" href={href} data-n={String(n)} onClick={e => { e.preventDefault(); open(Number(n)); }}>{children}</a>;
      }
      return /^(https?:|mailto:)/.test(href ?? '') ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <>{children}</>;
    },
  };
  return (
    <ReactMarkdown remarkPlugins={[[remarkGfm, { singleTilde: false }], remarkBreaks, citations(sources) as never]} components={components}>
      {listed(text)}
    </ReactMarkdown>
  );
});
