import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { readerPath } from '../paths';
import { useStore } from '../store';
import type { Hit, SearchAnswer, Withheld } from '../types';
import { AccuracyBadge, Credit, Plates, RecordPictures } from './Figures';
import { label } from './prefs';
import { openHit } from './Reader';
import { session } from './session';
import { Away, Badge, published, Translated } from './Translated';
import { addPassage, cuts, notes, setHits, useLanguage, useTranslated, type HitRef } from './translator';

const some = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

// ---- what was left out and what the search took: above the answer -----------------

const LEGS: Record<string, string> = {
  vector: 'no meaning search (vectors)', text: 'no full-text search', catalog: 'no catalogue search', figure: 'no image search',
};
function LeftOut({ id, title, list, kind, children }: {
  id: string; title: string; list?: Withheld[]; kind: string; children?: React.ReactNode;
}) {
  if (!list?.length) return null;
  return (
    <div className="panel" id={id}>
      <b>{title}</b>
      {list.map((w, i) => (
        <div className="note" key={i}><Badge kind={kind}>{w.collection ? label(w.collection) : w.collection_id}</Badge>{' '}
          {w.leg && (LEGS[w.leg] ?? w.leg) + ': '}{w.reason}</div>
      ))}
      {children}
    </div>
  );
}

export function Report() {
  const { found } = useStore(session);
  if (!found) return <div id="report" />;
  const r = found.answer;
  return (
    <div id="report">
      {r.searched_as
        ? <div className="note" id="searched-as">searched as: «<span dir="auto">{r.searched_as}</span>» — {!r.condense || r.condense.by === 'the conversation' ? 'your question, rewritten to stand alone from the conversation' : r.condense.by === 'the place' ? 'your question, with where you are' : r.condense.by}</div>
        : r.condense?.by.startsWith('as asked') && <div className="note" id="searched-as">searched {r.condense.by}</div>}
      <LeftOut id="withheld" title="Some collections were left out of this search." list={r.withheld} kind="err">
        {!found.hits.length && <div className="note">Nothing was searched, so nothing matched — this is not an empty result.</div>}
      </LeftOut>
      <LeftOut id="legs-withheld" title="Some collections were searched with a part missing." list={r.legs_withheld} kind="brass" />
      <LeftOut id="rerank-withheld" title="Some collections' results are not reranked: they keep the order their searches gave." list={r.rerank_withheld} kind="brass" />
      <div className="note">
        {Object.entries(r.timings ?? {}).filter(([, v]) => typeof v === 'number' || typeof v === 'string')
          .map(([k, v]) => <Badge key={k}>{k} {String(v)} ms</Badge>)}
        <Languages of={r} />
        <Kind of={r} />
      </div>
      <Versions of={r} />
    </div>
  );
}
function Languages({ of: r }: { of: SearchAnswer }) {
  const codes = Object.keys(r.translations ?? {}).sort(), l = r.language;
  const word = codes.length === 1 ? 'language' : 'languages';
  return (
    <>
      {codes.length > 0 && (
        <Badge kind="lapis" title={codes.join(', ')}>fan-out: {codes.length} {l?.every ? word + ', every one held'
          : (l?.scope === 'extended' ? 'extended main ' : 'main ') + word}{l?.by && `, by the ${l.by}`}</Badge>
      )}
      {l?.only?.length
        ? <Badge kind="brass" title="the query asked for documents in these languages only — remove that from the question to search every language">only: {l.only.join(', ')}</Badge>
        : l?.status === 'unavailable'
          ? <Badge kind="err" title="no model could translate the question: every language was searched with it as typed">languages: query not translated</Badge>
          : l?.status === 'unchecked' && <Badge kind="err" title="the chat model did not answer in time whether the question limits its languages (&quot;only in German&quot;): every language was searched">languages: limit not checked</Badge>}
    </>
  );
}
/** Said only when the question narrowed the search: a filter is the reader's to see. */
function Kind({ of: r }: { of: SearchAnswer }) {
  if (!r.kind_applied || r.kind_applied === 'all') return null;
  const facts = r.kind_applied === 'facts', out = r.left_out ?? {};
  const why = Object.entries(out.by_basis ?? {}).map(([basis, n]) => `; ${n} ${basis}`).join('');
  const by = r.kind_by === 'the question' ? ', by the question' : r.kind_by && r.kind_by !== 'the reader' ? ` (${r.kind_by})` : '';
  return (
    <span id="search-kind">
      <Badge kind="brass" title={'the question asked for one kind only — ask without it to search both' + why}>
        {facts ? 'facts only' : 'fiction only'}{by}{!!out.count && `: ${facts
          ? some(out.count, 'work of fiction', 'works of fiction') : some(out.count, 'other work', 'other works')} left out`}</Badge>
      {!!out.not_applied?.length && (
        <Badge title="their records are neither facts nor fiction (works of art, data): never left out by the kind">does not apply to: {out.not_applied.map(label).join(', ')}</Badge>
      )}
    </span>
  );
}
function Versions({ of: r }: { of: SearchAnswer }) {
  const v = r.versions, all = v?.fetches ?? [];
  if (!v || !all.length) return null;
  const over = all.filter(f => f.status === 'limit');
  return (
    <div className="panel" id="history-fetches">
      <b>Past versions asked of the origin for this question</b>{' '}
      <span className="note">(at most {v.limit}, {Math.trunc(v.timeout_s)} s each)</span>
      {all.filter(f => f.status !== 'limit').map((f, i) => (
        <div className="note" key={i}><Badge kind={f.status === 'fetched' ? '' : 'err'}>{f.status}</Badge>{' '}
          {f.version || f.act}{f.language && ` (${f.language})`}{f.status === 'fetched' ? ` — fetched now; added to ${label(f.collection)}` : ` — ${f.why}`}</div>
      ))}
      {over.length > 0 && (
        <div className="note"><Badge kind="err">limit</Badge> {some(over.length, 'more version', 'more versions')} not fetched, at most {v.limit} a
          question — ask again for them: <span dir="auto">{over.map(f => f.version).join(', ')}</span></div>
      )}
    </div>
  );
}

// ---- the facts and the entries -----------------------------------------------------------

const WAITING: Record<string, string> = {
  searching: 'searching…', picking: 'picking up the last question…', aborted: 'aborted — nothing more of this question is searched.',
};
export function Results() {
  const { found, phase, read, readings } = useStore(session), { page: note } = useStore(notes);
  const refs = useMemo(() => (found?.hits ?? []).map((h): HitRef =>
    ({ collection: h.collection, uid: h.uid, chunk: h.chunk_id, lang: h.lang || '?', text: h.text ?? '' })), [found]);
  useEffect(() => setHits(refs), [refs]);
  if (!found) return <div id="results">{WAITING[phase] && <div className="note" id={phase === 'aborted' ? 'aborted-note' : undefined}>{WAITING[phase]}</div>}</div>;
  const r = found.answer;
  return (
    <div id="results">
      <Facts of={r} />
      {!!r.catalog?.length && (
        <div className="note">catalog matches: {r.catalog.slice(0, 5).map((c, i) => (
          <Fragment key={i}>{i > 0 && ' · '}<Translated className="cat-title" text={c.title} src={c.lang || '?'} order={i - 5} /></Fragment>))}</div>
      )}
      <div id="hits">
        {note && <div id="lang-note" className="note">{note}</div>}
        {found.hits.map((h, i) => (
          <Entry key={h.chunk_id + i} hit={h} at={refs[i]} n={i + 1} unread={read !== null && i >= read ? read : null} reading={readings[i + 1]} />))}
        {!found.hits.length && <div className="note">No hits.</div>}
      </div>
    </div>
  );
}
function Facts({ of: r }: { of: SearchAnswer }) {
  if (!r.facts?.length && !r.facts_withheld?.length) return null;
  return (
    <div className="panel">
      <h2>Entity strip — pinned facts</h2>
      {r.facts_withheld?.map((w, i) => (
        <div className="note" key={i}><Badge kind="brass">{w.entity_id}</Badge> {w.pinned} of {w.reached} {w.table} rows reached are pinned here; {w.reached - w.pinned} more are not shown</div>))}
      {r.facts?.map((f, i) => (
        <div className="fact-card" key={i}>
          <b>{f.label || f.entity_id}</b> <Badge kind="brass">{f.entity_id}</Badge>{f.kind && <Badge>{f.kind}</Badge>}
          {f.via && <div className="note via" title={f.via.on}>reached from {f.via.from} through {f.via.link}</div>}
          {f.fields && <div className="note">{Object.entries(f.fields).map(([k, v]) => (
            <div key={k}>{k}: {v !== null && typeof v === 'object' ? JSON.stringify(v) : String(v)}</div>))}</div>}
        </div>))}
    </div>
  );
}

const WORK: Record<string, string> = { 'a literary work': 'fiction', 'a work of opinion or belief': 'opinion' };
const LEG: Record<string, string> = { catalog_first: 'catalogue match' };
const nativeId = (uid: string) => uid.slice(uid.indexOf(':') + 1);

/** One hit: what it is, where it was found, its passage whole, its pictures, where it comes from. */
function Entry({ hit: h, at, n, unread, reading }: { hit: Hit; at: HitRef; n: number; unread: number | null; reading?: string }) {
  const [open, setOpen] = useState(false);
  const lang = h.lang || '?', d = h.described, read = () => openHit(h);
  const record = (uid: string, held: boolean | undefined, title: string | undefined, chunk?: string) =>
    held && /^\d+$/.test(nativeId(uid))
      ? <a href={readerPath(h.collection, uid, chunk)} target="_blank" rel="noopener" dir="auto">{title || '#' + nativeId(uid)}</a>
      : <span dir="auto">{title || uid}</span>;
  return (
    <div className={'hit' + (open ? ' open' : '')} data-uid={h.uid}>
      <div className="head">
        <Translated as="b" className="doc-title" text={titleOf(h)} src={lang} order={n * 10} title="open the document" onClick={read} />
        {h.authors && <Badge>{h.authors}</Badge>}
        {h.work ? <Badge kind="work-tag" title={`${h.work.kind} · ${h.work.basis}: what this work's own record says it is, and the answer was told to read it so`}>{WORK[h.work.kind] ?? h.work.kind}</Badge>
          : h.genre && <Badge kind="work-tag" title={`the kind of source this comes from: ${h.genre} — what the collection is, not a verdict on the text`}>{h.genre}</Badge>}
        {h.first_published && <Badge title={'first published' + (h.first_published_by ? ', by ' + h.first_published_by : '')}>{h.first_published}{h.first_published_by && ' · by ' + h.first_published_by}</Badge>}
        <Badge kind="brass">{lang}</Badge>
        <Badge kind="lapis">{label(h.collection)}</Badge>
        {h.moved_by?.map((m, i) => (
          <Badge key={i} data-moved title={`moved by a weight: ${m.weight}, from place ${m.from} to ${m.to}${m.credits?.length ? '. ' + m.credits.join('. ') : ''}`}>{LEG[m.weight] ?? m.weight}: moved up from #{m.from}</Badge>))}
        {h.sources?.map(s => <Badge key={s} kind={s === 'dense' ? 'lapis' : ''}>{s}</Badge>)}
        {h.chapter && <Translated className="badge chap" text={h.chapter} src={lang} order={n * 10 + 1} />}
        {h.origin_url && <Away className="badge" href={h.origin_url} title="open at the source">source ↗</Away>}
        {unread !== null ? <Badge kind="unread" title={`the AI summary's context held the first ${unread} source(s)`}>not read by the answer</Badge>
          : reading && <Badge kind="brass reading" title={'how the AI summary read this source: ' + reading}>{reading}</Badge>}
      </div>
      {!!h.editions?.length && (
        <div className="note editions">also in: {h.editions.map((e, i) => (
          <Fragment key={e.uid}>{i > 0 && ' · '}<Badge kind="brass">{e.lang || '?'}</Badge>{record(e.uid, e.held, e.title, e.chunk_id)}
            {!!e.rank && <> <Badge title="its place in the list before the editions were grouped">#{e.rank}</Badge></>}</Fragment>))}</div>
      )}
      {!!h.annotations?.length && (
        <div className="note annotations">also: {h.annotations.map((a, i) => (
          <Fragment key={a.claim + i}>{i > 0 && ' · '}{record(a.record.uid, a.record.held, a.record.title)}{' '}
            <Badge kind="brass">{a.record.lang || '?'}</Badge><Badge title={`claim ${a.claim} · ${a.relation} · ${a.state}`}>{a.type}</Badge>, matched
            by {(typeof a.method === 'object' ? a.method.id : a.method) || '?'}
            {a.state === 'stale' && <> <Badge kind="brass" title="checked against another version of this record (another version of the collection, or text changed since): it may not apply to this one">may not apply</Badge></>}</Fragment>))}</div>
      )}
      <Passage n={n} at={at} open={open} read={read} />
      <Plates plates={h.plates} collection={h.collection} uid={h.uid} />
      {d && (
        <div className="described">
          {d.says ? <Badge kind="plate-none" title="the record she describes is not held here, or is hidden from you">{d.says}</Badge>
            : <><span className="described-title" dir="auto">{d.title}</span> <Badge title={'her collection: ' + label(h.collection)}>described by {d.by}</Badge>
              <AccuracyBadge of={d.accuracy} />{d.stale && <Badge title="read against an earlier version of the record">stale</Badge>}</>}
          {(h.found_by?.length ?? 0) > 1 && <Badge kind="ok" title="found by its record and by its description">found by both</Badge>}
        </div>
      )}
      <Credit of={h.attribution ?? d?.attribution} />
      <RecordPictures pictures={h.pictures ?? d?.pictures} />
      {h.matched_figure?.url && (
        <div className="figures matched-figure"><figure className="plate">
          <Away href={h.matched_figure.url} title="the picture of this record that matched the question">
            <img src={h.matched_figure.url + '&view=1'} loading="lazy" alt="the picture that found this record" /></Away>
          <figcaption>found by this picture</figcaption></figure></div>
      )}
      {!!h.merged?.length && (
        <div className="merged">{h.merged.map(m => (
          <div className="merged-one" key={m.chunk_id}>
            <Badge title={label(m.collection)}>{m.described ? 'described by ' + m.described.by : 'the record'}</Badge><AccuracyBadge of={m.described?.accuracy} />
            <span className="snip" dir="auto">{m.text}</span></div>))}</div>
      )}
      <button className="more" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>more / less</button>
      <Provenance hit={h} />
    </div>
  );
}
export const titleOf = (h: Hit) => h.title || '#' + nativeId(h.uid);

/** THE WHOLE PASSAGE, clamped to a few lines until "more" opens it. In another
 *  language it is translated in two parts, what the clamp shows first; the
 *  reader's translation of the whole, once made, replaces them, so a word is
 *  never rendered in two ways on one page (operator, 2026-10-22). */
function Passage({ n, at, open, read }: { n: number; at: HitRef; open: boolean; read: () => void }) {
  const { text, lang: src } = at, lang = useLanguage(), whole = useTranslated(src, text);
  const el = useRef<HTMLDivElement>(null), opened = useRef(open);
  const [cut, setCut] = useState<number | null>(null);
  const isOpen = useCallback(() => opened.current, []);
  useEffect(() => { opened.current = open; if (open) dispatchEvent(new Event('louise:more')); }, [open]);
  useEffect(() => addPassage(text), [text]);
  const wanted = lang !== null && lang !== src;
  useLayoutEffect(() => {
    if (!wanted || cut !== null || open || !el.current) return;
    const at = clampedAt(el.current, text);
    cuts.set(text, at); setCut(at);
  }, [wanted, cut, open, text]);
  const made = whole.text !== null && !whole.writing;
  const parts = wanted && cut && !made ? [text.slice(0, cut), text.slice(cut)] : null;
  const first = useTranslated(src, parts?.[0] ?? text), rest = useTranslated(src, parts?.[1] ?? text);
  const shown = parts ? first.text !== null || rest.text !== null : whole.text !== null;
  return (
    <div className="sniprow">
      <span className="rank">[{n}]</span>
      <div className="snip" ref={el} dir="auto" onClick={read} title={published(text, shown && !parts, 'open the document at this passage')}>
        {parts
          ? <><Translated text={parts[0]} src={src} order={n * 10 + 2} tail={false} hit={at} />
              <Translated text={parts[1]} src={src} order={n * 10 + 3} tail open={isOpen} hit={at} /></>
          : <Translated text={text} src={src} order={n * 10 + 2} tail={false} hit={at} />}
      </div>
      {shown && <Badge kind="translated-from" title="original in the provenance drawer">translated from {src}</Badge>}
    </div>
  );
}
/** Where the clamp ends, to the end of that sentence; 0 where all of it shows. */
function clampedAt(box: HTMLElement, text: string): number {
  const node = document.createTreeWalker(box, NodeFilter.SHOW_TEXT).nextNode() as Text | null;
  if (!node || node.data !== text || box.scrollHeight <= box.clientHeight + 1) return 0;
  const bottom = box.getBoundingClientRect().bottom, r = document.createRange();
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    r.setStart(node, mid); r.setEnd(node, mid + 1);
    if (r.getBoundingClientRect().top >= bottom) hi = mid; else lo = mid + 1;
  }
  const at = lo + (/^[\s\S]{0,300}?(?:[.!?;:…»"”](?=\s)|\n)/.exec(text.slice(lo))?.[0].length ?? 0);
  return at < 40 || at >= text.length - 40 ? 0 : at;      // a scrap on either side: one text
}

function Provenance({ hit: h }: { hit: Hit }) {
  const local = !h.verified_on_use || h.verified_on_use === 'local';
  return (
    <details className="drawer">
      <summary>provenance</summary>
      <div>uid: {h.uid}</div><div>chunk_id: {h.chunk_id}</div><div>collection: {label(h.collection)}</div>
      <div>producer: {local || !h.producer_key ? 'local' : h.producer_key.slice(0, 16) + '…'}</div>
      <div>verification: {h.verified_on_use === 'verified'
        ? <><Badge kind="ok">verified ✓</Badge>{!!h.verification_cosine && <Badge>cos {h.verification_cosine.toFixed(4)}</Badge>}</>
        : h.verified_on_use === 'imported' ? <Badge>imported ◌</Badge>
        : h.verified_on_use === 'failed' ? <Badge kind="err">⚠ failed verification</Badge> : <Badge kind="ok">local ✓</Badge>}</div>
      <div>original text ({h.lang || '?'}):</div>
      <div style={{ marginTop: 6, whiteSpace: 'pre-wrap' }} dir="auto">{h.text}</div>
    </details>
  );
}
