import type { ReactNode } from 'react';
import * as api from '../api';
import { Badge, Loaded, More, Note, useLoad } from '../shell/ui';
import type { Me } from '../types';
import * as act from './acts';
import { Add, OfferCard, update } from './Add';
import { Annotations, CollectionCard, LockedCard, ReferenceCard } from './Cards';
import { CardTop } from './CardTop';
import type { Cards } from './types';

/** The worker recounts an open Library every two minutes (07 §7.4). */
const EVERY = 120_000;

function Modes({ d, scans }: { d: Cards; scans: boolean }) {
  const now = d.run_modes.find(m => m.state === d.worker_state);
  return (
    <div className="panel" id="modes">
      <span className={'dot ' + (d.worker_state === 'running' ? 'running' : 'paused')} /> worker: <b>{now?.label ?? d.worker_state}</b>{' '}
      {d.node_mode === 'query' && <Badge title="the large chat model answers; nothing is parsed, indexed or embedded — the System page switches">query mode</Badge>}
      {d.node_mode === 'embed' && <Badge title="the small chat model answers; everything is parsed, indexed and embedded — the System page switches">embed mode</Badge>}
      <div className="actions">
        {d.run_modes.map(m => {
          const here = m === now;
          return <button key={m.state} className={'mode' + (here ? ' selected' : '')} disabled={here || !!m.refused} aria-current={here || undefined}
            title={here ? m.says + ' — the node is in this mode' : m.refused || m.says}
            onClick={() => void act.did('could not set ' + m.label, () => api.setRunMode(m.state), 'the node is set to: ' + m.label)}>{m.label}</button>;
        })}
        <button disabled={!scans} title={scans ? undefined : 'a scan is parsing, and this mode parses nothing'}
                onClick={() => void act.rescanAll(d.shelves, d.node_mode === 'query')}>rescan all collections…</button>
      </div>
      <Note>{now?.says}</Note>
    </div>
  );
}

const Part = ({ title, of, kind, children }: { title: string; of: number; kind?: 'err'; children: ReactNode }) =>
  <><h2>{title} <Badge kind={kind}>{of}</Badge></h2>{children}</>;

function Admin() {
  const got = useLoad(api.cards, EVERY);
  act.page.refresh = got.reload;
  return <Loaded from={got}>{d => {
    const runs = d.run_modes.find(m => m.state === d.worker_state)?.runs ?? [], query = d.node_mode === 'query';
    const scans = query || runs.includes('parse');       // in query mode a rescan the operator asks for runs all the same
    const view = { running: d.worker_state === 'running', fetches: runs.includes('fetch') };
    const age = Math.floor(d.counts_age), refs = d.references;
    return (
      <>
        <Modes d={d} scans={scans} />
        <More says={`counts: ${age < 5 ? 'fresh' : `up to ${Math.floor(age / 60)} min ${age % 60} s old`}`} id="counts-age">
          <Note>While this page is open each collection is recounted every 2 min, a large one less often (its card says when); after a time nobody looked, the
            first view shows the last count with its age.</Note>
        </More>
        <div className="grid">
          {d.shelves.map(c => <CollectionCard key={c.name} c={c} view={view} scans={scans} query={query} />)}
          {d.annotations.map(a => <Annotations key={a.name} a={a} update={update} />)}
        </div>
        <div className="panel" id="offer">
          {d.locked.length > 0 && <Part title="Locked" of={d.locked.length}>{d.locked.map(l => <LockedCard key={l.name} l={l} />)}</Part>}
          {(refs.sources.length > 0 || refs.unreadable) && <Part title="Reference sources" of={refs.sources.length}>
            <Note>Tables of facts looked up by key and given to the answers as facts, never ranked. Kept on this node only.</Note>
            {refs.unreadable && <Note>{refs.unreadable}</Note>}
            {refs.sources.map(r => <ReferenceCard key={r.source} r={r} />)}</Part>}
          {d.refused.length > 0 && <Part title="Held, not served" of={d.refused.length} kind="err">
            {d.refused.map(r => <div key={r.name} className="panel" data-collection={r.name} data-kind="refused">
              <h2>{r.name} <Badge kind="err">waiting</Badge></h2>
              <Note>{r.reason}</Note>
              <More says="What this means"><Note>Its texts and the peers' vectors may still arrive; nothing is searched or embedded here until the reason above is gone.</Note></More>
            </div>)}</Part>}
          <Part title="Offered by peers" of={d.offered.length}>
            <Note>{d.offered.length ? 'What live neighbours announce and this node does not hold.' : 'Nothing is offered that this node does not already hold.'}</Note>
            <More says="Details"><Note>Nothing is fetched that was not chosen here or with <code>louise share fetch</code>; <code>louise share offer</code> lists the same. A
              collection taken here appears above once its Codex and snapshots are held; its records and bundles follow at the worker's next fetch beat.</Note></More>
            {d.offered.map(o => <OfferCard key={o.collection_id} o={o} />)}
          </Part>
        </div>
        <Add cards={d} />
      </>);
  }}</Loaded>;
}

/** What a reader is shown: what the node holds and how far along it is. */
function Reader() {
  const got = useLoad(api.readerCards, EVERY);
  return <Loaded from={got}>{d => <>
    <Note>What this node holds, and how far each collection is.</Note>
    <div className="grid">{d.shelves.map(c => <div key={c.name} className="panel" data-collection={c.name}>
      <CardTop c={c} view={{ running: d.worker_state === 'running', fetches: d.fetches, readonly: true }} /></div>)}</div>
  </>}</Loaded>;
}

export default function LibraryPage({ me }: { me: Me }) {
  return <><h1>Library</h1>{me.role === 'user' ? <Reader /> : <Admin />}</>;
}
