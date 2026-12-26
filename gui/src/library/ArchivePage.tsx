import * as api from '../api';
import { Badge, Check, Loaded, Note, useLoad } from '../shell/ui';
import * as act from './acts';
import type { Archived } from './types';

function Card({ a }: { a: Archived }) {
  return (
    <div className="panel" data-collection={a.name} data-kind="archived" data-state={a.state}>
      <h2><span data-label="" title={'local name ' + a.name}>{a.label}</span> <Badge>{a.state}</Badge> {a.locked && <Badge kind="brass">locked</Badge>} {a.annotations && <Badge>annotations</Badge>}</h2>
      <Note>Its folder is on {a.where}.{a.owed.length > 0 && ` The worker owes it, in the background: ${a.owed.join('; ')}.`}{a.online && ' It is back in the Library once that is done.'}</Note>
      {a.progress && <Note>{a.progress}</Note>}
      {a.said && <Note>{a.said_at}: {a.said}</Note>}
      {a.shareable && !a.online && <div>
        {a.locked ? <Note>{a.share ? 'Shared: it still seeds what it holds.' : 'Not shared: it seeds nothing.'} Unlock it to change that.</Note>
          : <Check checked={a.share} change={on => act.setShare(a.name, on)} data-share=""
                   title="offline, it still serves what it holds to peers while ticked (04 §4.3). Unticked: nothing new is served, the transfers under way finish first">
            seed — {a.share ? 'it still serves what it holds to peers' : 'it serves nothing'}</Check>}
        {a.share_not_served && <> <Badge kind="err" title={a.share_not_served}>not served</Badge></>}
      </div>}
      <div className="actions">{a.acts.map(x =>
        <button key={x.act} data-act={x.act} className={x.act === 'box' ? 'danger' : undefined} onClick={() => void act.changeState(a.name, x.to)}>{x.label.toLowerCase()}…</button>)}</div>
    </div>
  );
}

/** The offline collections: searched by nobody, still seeding, and those the
 *  worker is bringing back. Every change is confirmed first. */
export default function ArchivePage() {
  const got = useLoad(api.cards, 10_000);
  act.page.refresh = got.reload;
  return <>
    <h1>Archive</h1>
    <Loaded from={got}>{d => d.archive.length ? d.archive.map(a => <Card key={a.name} a={a} />)
      : <div className="panel"><Note>No collection is offline. A collection's shelf… button in the Library brings it here.</Note></div>}</Loaded>
  </>;
}
