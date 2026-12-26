import { figureUrl } from '../api';
import type { Accuracy, Attribution, Pictures, Plate } from '../types';
import { Away, Badge } from './Translated';

/** Every picture a passage mentions, in order: drawn where this node holds it,
 *  else a link to the page that shows it, saying why (operator, 2026-10-21). */
export function Plates({ plates, collection, uid }: { plates?: Plate[]; collection: string; uid: string }) {
  if (!plates?.length) return null;
  return <div className="figures">{plates.map((p, i) => <OnePlate key={i} plate={p} collection={collection} uid={uid} />)}</div>;
}
function OnePlate({ plate: p, collection, uid }: { plate: Plate; collection: string; uid: string }) {
  const name = '🖼 ' + (p.caption || 'illustration');
  const file = p.hash ? figureUrl(collection, uid, p.hash, true) : '';
  if (p.kind === 'img' && p.hash) {
    const src = figureUrl(collection, uid, p.hash);
    return (
      <figure className="plate">
        <Away href={src} title={p.preview ? 'open the preview this node rendered' : 'open the plate full size'}>
          <img src={src} loading="lazy" alt={p.caption || 'plate'} /></Away>
        {(p.caption || p.preview) && (
          <figcaption dir="auto">{p.caption} {p.preview && (
            <a className="plate-original" href={file} download title={`a preview of the origin's ${p.media_type}; this is the file itself`}>
              preview — the original ({p.size})</a>)}</figcaption>
        )}
      </figure>
    );
  }
  if (p.kind === 'download') {
    return <a className="badge plate-download" href={file} download title={`${p.why} — stored and shared, offered as a file`}>
      {name} — not displayable ({p.media_type || 'unknown type'}, {p.size}) — download</a>;
  }
  if (p.kind === 'link' && p.href) return <Away className="badge lapis plate-link" href={p.href} title={`${p.why} — the origin shows it`}>{name} — at the source ↗</Away>;
  return <Badge kind="plate-none" title={`${p.why}; no page of the origin is known for it`}>{name} — not available</Badge>;
}

/** The record's own pictures: a small one, the held files, the page at the source;
 *  each with the credit its licence asks for. */
export function RecordPictures({ pictures: p }: { pictures?: Pictures | null }) {
  if (!p) return null;
  const files = p.downloads ?? [], credit = p.preview?.credit;
  const others = [...new Set(files.flatMap(f => (f.credit && f.credit !== credit ? [f.credit] : [])))];
  const view = p.preview?.by === 'view';
  return (
    <div className="figures pictures">
      {p.preview && (
        <figure className="plate">
          <Away href={files[0]?.url ?? p.preview.url} title="the full resolution"><img src={p.preview.url} loading="lazy" alt="preview" /></Away>
          {(view || credit) && (
            <figcaption title={view ? 'rendered by this node from the held image, for display only' : undefined}>
              {view && 'a view of the full image'}{view && credit && ' · '}{credit && <span className="picture-credit">{credit}</span>}</figcaption>
          )}
        </figure>
      )}
      {files.map((f, i) => (
        <a key={f.url} className="badge plate-download" href={f.url} download title={`the held file, ${f.media_type || 'image'}${f.credit ? ' — ' + f.credit : ''}`}>
          full resolution{files.length > 1 && ' ' + (i + 1)} ↓</a>
      ))}
      {others.length > 0 && <span className="note picture-credit" title="each picture's credit, as its record states it">{others.join(' · ')}</span>}
      {p.away && <Badge kind="plate-none" title="the origin gives them; its terms do not let this collection hold them">some pictures under their owner's rights: shown only at the source</Badge>}
      {p.link && <Away className="badge lapis plate-link" href={p.link} title="the object's page, as its record names it">at {p.at || 'the Met'} ↗</Away>}
    </div>
  );
}

/** What a licence makes a condition: on every hit, every described source, the reader. */
export function Credit({ of: a }: { of?: Attribution | null }) {
  if (!a) return null;
  return (
    <div className="note attribution">
      {[a.by, a.updated && 'last updated ' + a.updated, a.license].filter(Boolean).join(' · ')}
      {a.link && <> · <Away href={a.link} title="the record's own page at its source">its page ↗</Away></>}
    </div>
  );
}

/** A model's measured reliability beside "described by": it orders nothing. */
export function AccuracyBadge({ of: a }: { of?: Accuracy }) {
  if (!a) return null;
  const kinds = Object.entries(a.stratum ?? {}).sort(([x], [y]) => (x < y ? -1 : 1)).map(([k, v]) => `${k} ${v}`).join(', ');
  return (
    <Badge kind={'accuracy' + (a.measured ? '' : ' plate-none')} title={a.measured
      ? `the share of this model's descriptions that a scored sample found saying what the record says${kinds && ` (records with ${kinds})`}; scored ${a.scored}; it orders nothing`
      : 'no profiling campaign has scored this model\'s descriptions of such records'}>{a.text}</Badge>
  );
}
