import { memo, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../api';
import { readerPath } from '../paths';
import { Store, useStore } from '../store';
import type { Chunk, Document, Hit, Part } from '../types';
import { Credit, Plates } from './Figures';
import { published } from './Translated';
import * as tr from './translator';

/** The whole document behind a hit, its passage in view, the search still visible
 *  behind it; the same document has a page of its own. */
interface Open { collection: string; uid: string; chunk: string; title: string }
const panel = new Store<{ open: Open | null }>({ open: null });
export const openHit = (h: Hit) => panel.set({ open:
  { collection: h.collection, uid: h.uid, chunk: h.chunk_id, title: h.title || '#' + h.uid.slice(h.uid.indexOf(':') + 1) } });
const close = () => panel.set({ open: null });

export function ReaderPanel() {
  const { open } = useStore(panel);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    addEventListener('keydown', esc);
    return () => removeEventListener('keydown', esc);
  }, []);
  return open && <Panel key={[open.collection, open.uid, open.chunk].join('\u0001')} open={open} />;
}

function useDocument(collection: string, id: string, hl: string): { doc: Document | null; failed: string } {
  const [state, set] = useState<{ doc: Document | null; failed: string }>({ doc: null, failed: '' });
  useEffect(() => {
    let here = true;
    api.document_(collection, id, hl).then(doc => { if (here) set({ doc, failed: '' }); },
                                           (e: Error) => { if (here) set({ doc: null, failed: e.message }); });
    return () => { here = false; };
  }, [collection, id, hl]);
  return state;
}

function Panel({ open }: { open: Open }) {
  const { doc, failed } = useDocument(open.collection, open.uid, open.chunk);
  const { reader: note } = useStore(tr.notes);
  const box = useRef<HTMLDivElement>(null);
  const src = (doc?.header.lang || '?').toLowerCase(), title = tr.useTranslated(src, open.title);
  useEffect(() => {
    if (!doc || !box.current) return;
    box.current.querySelector('.reader-chunk.hl')?.scrollIntoView({ block: 'center' });
    const els = [...box.current.querySelectorAll('[data-text]')];
    tr.openReader({ src, title: open.title, texts: textsOf(doc), els, box: box.current });
    return () => tr.openReader(null);
  }, [doc, src, open.title]);
  return (
    <aside id="reader">
      <div id="reader-bar">
        <span><span id="reader-title" className="note" title={published(open.title, title.text !== null)}>{title.text ?? open.title}</span>{' '}
          <span id="reader-lang" className="note">{note}</span></span>
        <span><a id="reader-tab" href={readerPath(open.collection, open.uid, open.chunk)} target="_blank" rel="noopener" title="open in its own tab">↗</a>{' '}
          <button onClick={close} title="close">✕</button></span>
      </div>
      <div id="reader-content" ref={box} onScroll={tr.readerScrolled}>
        {failed ? <div className="note">could not load the document: {failed}</div> : doc ? <Text doc={doc} /> : <div className="note">loading…</div>}
      </div>
    </aside>
  );
}

/** The document in a tab of its own, as it is published. */
export function ReaderPage({ collection, id, hl }: { collection: string; id: string; hl: string }) {
  const { doc, failed } = useDocument(collection, id, hl);
  useEffect(() => {
    if (!doc) return;
    document.title = doc.header.title;
    document.querySelector('.reader-chunk.hl')?.scrollIntoView({ block: 'center' });
  }, [doc]);
  if (failed) return <p>could not load the document: {failed}</p>;
  return doc ? <Text doc={doc} /> : <div className="note">loading…</div>;
}

/** The chapters as they begin: a heading is drawn before the first chunk that names it. */
function sections(chunks: Chunk[]): { chunk: Chunk; heading: boolean }[] {
  let last: string | undefined;
  return chunks.map(chunk => {
    const heading = !!chunk.chapter && chunk.chapter !== last;
    if (heading) last = chunk.chapter;
    return { chunk, heading };
  });
}
/** Every text drawn with `data-text`, in its order: what the translator reads. */
const textsOf = (doc: Document): string[] =>
  [doc.header.title, ...sections(doc.chunks).flatMap(({ chunk, heading }) => [...(heading ? [chunk.chapter!] : []), chunk.text])];

const Text = memo(function Text({ doc }: { doc: Document }) {
  const { header: h, highlights: hl } = doc, src = (h.lang || '?').toLowerCase();
  const parts = useMemo(() => sections(doc.chunks), [doc]);
  const [at, setAt] = useState(0);
  const jump = (d: number) => {
    const next = (at + d + hl.length) % hl.length;
    setAt(next);
    document.querySelector(`[data-chunk="${CSS.escape(hl[next])}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };
  return (
    <div className="reader-doc">
      <div className="reader-head">
        <div className="reader-head-row"><h2><Line src={src} text={h.title} /></h2><span className="badge lapis">{doc.source}</span></div>
        <div className="note reader-ref">{h.reference}</div>
        <Credit of={h.attribution} />
        <div className="note">
          {h.origin_url && <><a href={h.origin_url} target="_blank" rel="noopener">open at the source ↗</a>{h.text_from && ' · '}</>}
          {h.text_from && <>text from the {h.text_from}</>}
          {hl.length > 1 && <> · <button onClick={() => jump(-1)}>◀ previous hit</button> {at + 1}/{hl.length} <button onClick={() => jump(1)}>next hit ▶</button></>}
        </div>
      </div>
      {!doc.chunks.length && <div className="note">Not indexed yet — no text to show.</div>}
      <div className="reader-body">
        {parts.map(({ chunk: c, heading }) => (
          <div key={c.seq}>
            {heading && <h3><Line src={src} text={c.chapter!} parts={c.chapter_parts} /></h3>}
            <p className={'reader-chunk' + (hl.includes(c.chunk_id) ? ' hl' : '') + (c.moved ? ' moved' : '')} data-chunk={c.chunk_id}>
              <Line src={src} text={c.text} parts={c.parts} /></p>
            <Plates plates={c.plates} collection={doc.collection} uid={h.uid} />
          </div>
        ))}
      </div>
    </div>
  );
});

/** One text of the document; as published, a book's footnotes stand where it calls them. */
function Line({ src, text, parts }: { src: string; text: string; parts?: Part[] }) {
  const shown = tr.useTranslated(src, text);
  return (
    <span data-text dir="auto" className={shown.writing ? 'translating' : undefined} title={published(text, shown.text !== null)}>
      {shown.text ?? (parts
        ? parts.map((p, i) => (p.note === undefined ? <span key={i}>{p.text}</span>
          : <span key={i} className="fn" title={`footnote ${p.note}, shown where the book calls it`}>[Footnote {p.note}: {p.text}]</span>))
        : text)}
    </span>
  );
}
