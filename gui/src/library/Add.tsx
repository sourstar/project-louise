/** Another collection on this node: taken from a peer, or made here from a source.
 *  The reader chooses the source and a local name; the node decides the rest and
 *  says what it decided, or what is missing (RULE 2). */
import { useEffect, useState, type ReactNode } from 'react';
import * as api from '../api';
import { num, plural } from '../format';
import { hideModal, showModal } from '../shell/modal';
import { toast } from '../shell/toast';
import { Badge, More, Note } from '../shell/ui';
import { page } from './acts';
import type { Cards, ClaimsChecked, ClaimsUpdate, Offer } from './types';

const Wrong = ({ e }: { e: unknown }) => <Note className="wrong" role="alert">{e instanceof Error ? e.message : String(e)}</Note>;
const signed = (r: Record<string, unknown>) => (r.signed ? ', signed' : ', unsigned (no node key)');

/** What is said while the work is followed, and how it ended. */
function useWork() {
  const [said, say] = useState<ReactNode>(null);
  const [busy, setBusy] = useState(false);
  const work = async (first: string, act: () => Promise<ReactNode>) => {
    setBusy(true); say(<Note>{first}</Note>);
    try { say(await act()); } catch (e) { say(<Wrong e={e} />); } finally { setBusy(false); }
  };
  return { said, say, busy, work };
}

function Take({ o }: { o: Offer }) {
  const [name, setName] = useState('');
  const [plan, setPlan] = useState<ReactNode>('Asking this node what it will do…');
  const { said, say, busy, work } = useWork();
  useEffect(() => {
    const whole = 'The whole collection is taken: every slice, its texts and the vectors peers already computed, the latest version.';
    api.encoderFor(o.collection_id).then(s => setPlan(<>
      <div>{whole}</div>
      <div>{s.resolved ? `Search and embedding: ready. ${s.note ?? ''}. This node embeds its share of the parts and takes the rest from peers (p2p).`
        : !o.codex_known ? 'The encoder is decided once the description is pulled; if this node runs it, search and embedding are ready at once.'
          : `Search and embedding on this node: NOT YET. ${s.missing || s.note}. Until then the collection is held — its texts and the peers' vectors arrive — and the Library shows it as waiting.`}</div>
    </>), () => setPlan(whole + ' The node decides the encoder when it has pulled the description.'));
  }, [o]);
  const take = () => work('queued for the worker…', async () => {
    const q = await api.take(o.collection_id, name.trim());
    say(<><Note>queued as job {q.id}</Note><pre className="cli">{q.cli}</pre></>);
    const d = await api.follow(q.id, s => say(<Note>{s}</Note>));
    void page.refresh();
    return <><Note>Held as <b>{String(d.name ?? '?')}</b> from {String(d.from ?? 'a peer')}. {String(d.note ?? '')}</Note>
      {q.missing && <Note className="wrong">Not searched here yet: {q.missing}</Note>}</>;
  });
  return (
    <>
      <h2>Take {o.title || o.plugin || o.collection_id.slice(0, 23)}</h2>
      <label htmlFor="tk_name">Name on this node (the only thing to choose; default: {o.plugin || 'the plugin'})</label>
      <input id="tk_name" autoFocus placeholder={o.plugin ?? ''} value={name} onChange={e => setName(e.target.value)} />
      <Note id="tk_plan">{plan}</Note>
      <div className="actions">
        <button className="primary" disabled={busy} onClick={() => void take()}>Take</button>
        <button onClick={hideModal}>Close</button>
      </div>
      <div id="tk_result">{said}</div>
    </>
  );
}

/** 04 §4.2: what live neighbours announce and this node does not hold. */
export const OfferCard = ({ o }: { o: Offer }) => (
  <div className={'panel' + (o.superseded_by ? ' offer-old' : '')} data-offer={o.collection_id}>
    <h2>{o.title || o.plugin || 'untitled'} <Badge>{o.plugin || '?'}</Badge>
      {o.superseded_by && <> <Badge kind="brass" title={'continued or replaced by ' + o.superseded_by}>superseded</Badge></>}</h2>
    {o.summary && <Note>{o.summary}</Note>}
    <div>
      {o.license && <><Badge title="licence class (04 §4.4): yellow and red ask for an acknowledgement before any member moves">license: <span className={'lic-' + o.license}>{o.license}</span></Badge>{' '}</>}
      {o.privacy && <><Badge>{o.privacy}</Badge>{' '}</>}
      {o.publication && o.publication !== 'open' && <><Badge kind="lapis">{o.publication}</Badge>{' '}</>}
      <Badge kind={o.served_by.length ? 'ok' : 'brass'} title={o.served_by.map(s => `${s.key.slice(0, 23)}… at ${s.address} — snapshot ${s.snapshot_id}, ${plural(s.members, 'member')}`).join(' · ')
        || 'no live neighbour serves it now: a take waits for a digest that offers it'}>served by {plural(o.served_by.length, 'live peer')}</Badge>
      {o.first_seen && <> <Badge kind="brass" title={'announced by ' + (o.announced_by || '?')}>first seen {o.first_seen}</Badge></>}
    </div>
    <Note><code title="collection_id">{o.collection_id}</code>{o.relation !== 'root' && <> · {o.relation} <code>{o.lineage_id.slice(0, 23)}…</code></>}
      {!o.codex_known && <> · <span title="its digest names it; the Codex itself is pulled when you take it">Codex not yet pulled</span></>}</Note>
    {o.takeable ? <div className="actions"><button className="primary" onClick={() => showModal('Take a collection', <Take o={o} />)}>take…</button></div>
      : <Note><Badge kind="brass">not yet takeable</Badge> {o.waiting}</Note>}
  </div>
);

const counts = (o?: Record<string, number>) => Object.entries(o ?? {}).map(([k, v]) => `${k} ${num(v)}`).join(', ') || 'none';
function Checked({ p }: { p: ClaimsChecked }) {
  const targets = p.targets?.length ? p.targets : [{ target: p.target, from_snapshot: p.from_snapshot }];
  return <>{plural(p.claims, 'claim')} about {plural(p.target_records_named, 'record')} of {targets.map((t, i) =>
    <span key={i}>{i > 0 && ' and '}<b>{t.target}</b> as snapshot {t.from_snapshot} holds them</span>)}
    {' '}· annotator: {p.annotator || '?'} · types: {counts(p.by_type)} · methods: {counts(p.by_method)} · {plural(p.parts, 'part')}</>;
}

const NAMES: Record<string, string> = { embedded: 'wikivec (pre-embedded Wikipedia)' };   // the id inside its uids never changes
export function Add({ cards }: { cards: Cards }) {
  const [source, setSource] = useState(cards.plugins[0] ?? 'annotations');
  const [name, setName] = useState(''), [file, setFile] = useState<File | null>(null);
  const { said, say, busy, work } = useWork();
  const recipe = cards.plugin_recipes[source], claims = source === 'annotations';
  const create = () => work('asking the node…', async () => {
    const q = await api.create(source, name.trim() || null);
    const head = q.decided && <Note>{q.decided}.</Note>;
    say(<>{head}<Note>queued — the worker embeds the calibration set, then signs…</Note></>);
    const d = await api.follow(q.id, s => say(<>{head}<Note>{s}</Note></>));
    void page.refresh();
    return <>{head}<Note>Created <b>{String(d.name)}</b>: <code>{String(d.collection_id)}</code><br />file <b>{String(d.held)}</b> — it takes every slice and embeds on demand.</Note>
      {!!d.notice && <Note>{String(d.notice)}</Note>}<pre className="cli">{String(d.cli)}</pre></>;
  });
  const check = () => file ? work('checking the claims against the target snapshot…', async () => {
    const p = await api.checkClaims(name.trim(), file);
    return <><Note>Checked, nothing written: <Checked p={p} /></Note><pre className="cli">{p.cli}</pre></>;
  }) : toast('choose the claims file');
  const annotate = () => {
    if (!file) { toast('choose the claims file'); return; }
    if (!name.trim()) { toast('name the collection'); return; }
    void work('checking the claims, then queued for the worker…', async () => {
      const q = await api.createAnnotations(name.trim(), file);
      const head = <Note>{q.preview && <Checked p={q.preview} />} — queued as job {q.id}</Note>;
      say(head);
      const d = await api.follow(q.id, s => say(<>{head}<Note>{s}</Note></>));
      void page.refresh();
      return <><Note>Created <b>{String(d.name)}</b>: <code>{String(d.collection_id)}</code><br />{num(d.claims as number)} claims in snapshot {String(d.snapshot)}{signed(d)} — file
        {' '}<b>{String(d.held)}</b>; not shared until you turn sharing on.</Note><pre className="cli">{String(d.cli)}</pre></>;
    });
  };
  return (
    <div className="panel" id="add">
      <h2>Add a collection</h2>
      <Note>Choose the source and a name on this node.</Note>
      <More says="What the node decides"><Note>The rest — its recipe for the source, the model on its server that runs the recipe's encoder, every slice, embedding on
        demand — and it says what it decided, or what is missing: if no model there runs the encoder, nothing is created and the reason is said. The command line
        changes any of it.</Note></More>
      <div className="row">
        <div><label htmlFor="nc_plugin">Source</label>
          <select id="nc_plugin" value={source} onChange={e => { setSource(e.target.value); say(null); }}>
            {cards.plugins.map(p => <option key={p} value={p}>{NAMES[p] ?? p}</option>)}
            <option value="annotations">annotations (claims about held collections)</option></select></div>
        <div><label htmlFor="nc_name">Name on this node (the only thing to choose)</label>
          <input id="nc_name" placeholder={claims ? '' : 'default: the source\'s name'} value={name} onChange={e => setName(e.target.value)} /></div>
      </div>
      {claims ? <>
        <label htmlFor="na_claims">Claims file (JSON Lines, one claim per line)</label>
        <input type="file" id="na_claims" accept=".jsonl,.json,.ndjson,application/json,text/plain" onChange={e => setFile(e.target.files?.[0] ?? null)} />
        <More says="How the claims are checked"><Note>The node reads from the claims which held collections they are about (each record's id names its source), checks
          every claim against each one's newest snapshot, titles the collection after them and credits the claims' contributor. <b>Check</b> counts them and writes
          nothing; <b>Create</b> runs the same check, then the worker writes the collection and signs its first snapshot.</Note></More>
        <div className="actions">
          <button disabled={busy} onClick={() => void check()}>Check claims</button>
          <button disabled={busy} className="primary" onClick={annotate}>Create on this node</button>
        </div>
      </> : <>
        <Note id="nc_plan">{recipe ? <>From this node's recipe for {source}: <code>{recipe}</code>.</>
          : `This node has no recipe for ${source}: a new ${source} collection's encoder, work budget and description are chosen once on the command line below. A ${source} collection a peer offers is taken from "Offered by peers" with no recipe at all.`}</Note>
        <div className="actions"><button className="primary" disabled={busy} onClick={() => void create()}>Create on this node</button></div>
      </>}
      <More says="Command line"><pre className="cli">{claims
        ? 'louise hold collection create annotations --claims FILE --name <name> [--annotates <collection> --from-snapshot <id>] [--title T] [--summary S] [--annotator A] [--dry-run]'
        : 'louise hold collection create <plugin> --recipe FILE --name <name> [--encoder URL --api A --embed-model M --query-model M] [--space-from <collection>]'}</pre></More>
      <div id="nc_result">{said}</div>
    </div>
  );
}

/** An annotations collection is updated, not replaced: checked first, nothing
 *  written, then queued for the worker, which signs the next snapshot. */
function Update({ name, file }: { name: string; file: File | null }) {
  const { said, say, work } = useWork();
  const [plan, setPlan] = useState<ClaimsUpdate | null>(null);
  const summary = (p: ClaimsUpdate) => `${num(p.added)} added, ${num(p.changed)} re-checked or changed, ${num(p.tombstoned)} withdrawn`
    + (p.dropped_count ? ` (${num(p.dropped_count)} name a record that is gone)` : '') + ` — snapshot ${p.snapshot_id} after ${p.previous_id}`;
  useEffect(() => {
    void work('checking the claims against the newest snapshot of what they annotate…', async () => {
      const p = await api.planUpdate(name, file);
      if (!(p.added || p.changed || p.tombstoned)) return <Note>Nothing to update: the claims and the records they name are as {p.previous_id} holds them.</Note>;
      setPlan(p);
      return <Note>{summary(p)}</Note>;
    });
    // once, when the dialog opens
  }, []);
  const go = (p: ClaimsUpdate) => {
    setPlan(null);
    void work('queued for the worker…', async () => {
      const q = await api.updateAnnotations(name, file);
      const d = await api.follow(q.id, s => say(<Note>{summary(p)} — job {q.id}: {s}</Note>));
      void page.refresh();
      return <><Note>Updated: snapshot <b>{String(d.snapshot_id)}</b>{signed(d)} — {summary(p)}. Peers that hold it take the new snapshot.</Note>
        <pre className="cli">{String(d.cli)}</pre></>;
    });
  };
  return (
    <>
      <h2>Update {name}</h2>
      <div id="upd_result">{said}</div>
      <div className="actions">
        <button className="primary" autoFocus onClick={hideModal}>{plan ? 'Cancel' : 'Close'}</button>
        {plan && <button id="confirm-go" onClick={() => go(plan)}>Update {name}</button>}
      </div>
    </>
  );
}
export const update = (name: string, file: File | null) => showModal('Update ' + name, <Update name={name} file={file} />);
