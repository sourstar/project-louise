import { useRef, type ReactNode } from 'react';
import { clock, num, plural } from '../format';
import { Badge, Check, More, Note, Pick } from '../shell/ui';
import * as act from './acts';
import { CardTop, CopyBadge, LicenseBadge, type View } from './CardTop';
import { grow } from './Grow';
import type { AnnotationsCard, Card, Gate, Locked, Reference } from './types';

const LOCK = 'kept as it is: not searched or shared, nothing fetched or processed, its models not loaded for it; it can then only be renamed, exported or '
  + 'removed. Untick to serve it again';

/** A button that asks for a file and gives it on. */
export function FileButton({ accept, take, title, children }: { accept: string; take: (f: File) => void; title?: string; children: ReactNode }) {
  const input = useRef<HTMLInputElement>(null);
  return <>
    <button title={title} onClick={() => input.current?.click()}>{children}</button>
    <input ref={input} type="file" accept={accept} hidden onChange={e => {
      const f = e.target.files?.[0]; e.target.value = '';
      if (f) take(f);
    }} />
  </>;
}

/** What asks for an act, or says why the card waits, stays in sight. */
function Warnings({ c }: { c: Card }) {
  const ends = (g: Gate) => (g.end_text ? '; expected end ' + g.end_text : '');
  return (
    <>
      {c.blocked > 0 && <Note><Badge kind="err" title="failed a stage or exhausted retries: Options › clear errors & retry…">{num(c.blocked)} blocked</Badge></Note>}
      {c.gating?.own?.map((g, i) => <Note key={'o' + i} data-gate="running">
        <Badge kind="brass" title="the calibration gate (03 §3.3) measures the encoder's run before any of its vectors is written">encoder check running</Badge>
        {' '}{g.role} side, run {g.run_short}, since {g.since_text}{ends(g) || '; no earlier check on this model to estimate its end from'}
        {!g.alone && ` — on a load of its own: the other collections on ${g.model} keep embedding`}</Note>)}
      {c.gating?.waiting?.map((g, i) => <Note key={'w' + i} data-gate="waiting">
        <Badge kind="err">waiting</Badge> for {g.collection}'s encoder check on {g.model}, since {g.since_text}{ends(g)}</Note>)}
      {c.gating?.beside?.map((g, i) => <Note key={'b' + i} data-gate="beside">
        {g.collection}'s encoder check runs on a separate load of {g.model} since {g.since_text}; this collection keeps embedding</Note>)}
      {c.update?.says && <Note data-update={c.update.state}>
        <Badge kind={c.update.failure ? 'err' : 'brass'} title="the monthly update of this collection from its origin's next run">update</Badge> {c.update.says}</Note>}
      {c.cascade?.says && <Note data-cascade="">
        <Badge kind="brass" title="the annotations collections that declare this one are updated after each snapshot it publishes">annotations</Badge> {c.cascade.says}</Note>}
      {c.gate && !c.gate.allowed && <Note><Badge kind="err">embedding paused</Badge> {c.gate.reason}</Note>}
      {c.embed_mode_note && <Note><Badge kind="err">runs as all local</Badge> {c.embed_mode_note}</Note>}
      {c.embed_mode_choice && <Note><Badge>embed mode's choice</Badge> {c.embed_mode_choice}</Note>}
    </>
  );
}

function Controls({ c }: { c: Card }) {
  const file = `saved to collections/${c.name}.toml`;
  return (
    <div className="controls">
      <div>
        <label className="over">Embed mode{c.embed_device && <> — <Badge kind={c.embed_device === 'gpu' ? 'lapis' : 'brass'}
          title={c.embed_device === 'gpu' ? 'shared GPU encoder' : 'CPU encoder container'}>{c.embed_device.toUpperCase()}</Badge></>}</label>
        <Pick value={c.embed_mode} change={m => act.setEmbedMode(c, m)} aria-label="Embed mode" data-embed-mode=""
              title={`what this node's encoder spends — all local: every part itself; all p2p: the parts rendezvous gives this node, published as it goes (04 §4.5) — ${file}`}
              options={Object.entries(act.MODES).filter(([m]) => m !== 'p2p' || !c.share_refused || c.embed_mode === 'p2p')} />
      </div>
      {c.embed_select && <div>
        <label className="over">Embed which</label>
        <Pick value={c.embed_select.policy} change={v => act.setEmbedSelect(c.name, v)} aria-label="Embed which" data-embed-select=""
              title={`smart: every English article, plus for each Wikidata item the longest article in another language when the English one is missing or shorter; the rest held and word-searchable, not embedded — ${file}`}
              options={[['smart', 'smart (English + the longest other language)'], ['all', 'every article']]} />
      </div>}
      {c.shareable && (c.share_refused ? <Check checked={false} disabled title={c.share_refused} data-share-refused="">not shareable</Check>
        : <Check checked={c.share} change={on => act.setShare(c.name, on, c.embed_mode_file === 'p2p')} data-share=""
                 title="serve this collection's records and the embeddings held here as bundles (04 §4.3); all p2p needs it. Unchecked: nothing new is served, the transfers under way finish first">share</Check>)}
      {c.shareable && !c.share_refused && c.share_not_served && <Badge kind="err" title={c.share_not_served} data-share-not-served="">not served</Badge>}
      <Check checked={false} change={on => act.setLocked(c.name, on)} title={LOCK} data-lock="">lock</Check>
      <Check checked={c.hidden} change={on => act.setHidden(c.name, on)} data-hide=""
             title="shown to admins only: it keeps fetching and embedding, and a reader who is not an admin does not see, search or read it. Untick to show it to every reader">hide</Check>
    </div>
  );
}

function backfill(c: Card): ReactNode {
  const ready = c.embed_ready, docs = plural(ready, 'document');
  if (c.embed_mode === 'all' || c.embed_mode === 'p2p') {
    if (c.embed_in_flight) return <>dense backfill: <b>{num(c.embed_in_flight)}</b> {c.embed_in_flight === 1 ? 'document' : 'documents'} being encoded now, {num(c.embed_waiting)} awaiting the encoder</>;
    if (c.genesis?.declares_coverage && !c.genesis.standalone) return `dense backfill: ${num(ready)} indexed ${ready === 1 ? 'document' : 'documents'} without vectors`;
    return `dense backfill: ${docs} awaiting the encoder`;
  }
  return c.embed_mode === 'lazy' ? `on-demand queue: ${num(c.queue)} pending (${num(ready)} more would embed under “all”)`
    : `embedding is off — ${docs} would embed under “on-demand”/“all”`;
}

function Details({ c }: { c: Card }) {
  const issues = Object.entries(c.issues ?? {}).sort(([a], [b]) => a.localeCompare(b)), many = issues.reduce((n, [, k]) => n + k, 0);
  const p = c.p2p, others = p ? Math.max(0, p.peers - 1) : 0;
  return (
    <More says="Details" data-drawer="details">
      {c.frozen && <Note>{c.frozen.says}</Note>}
      {c.embed_slices && <Note title="changed under Options › grow profile…">{c.embed_slices.line}</Note>}
      {!c.fetched && <Note>fetch stage: off — acquisition is not enabled for this collection</Note>}
      {c.ask_again && <Note>the origin will be asked again for what it did not give (asked {c.ask_again.at} by {c.ask_again.by}): in the next fetch pass</Note>}
      <Note>delta freshness: {c.last_discover_text} · {backfill(c)}</Note>
      {c.blocked > 0 && <Note>{num(c.blocked)} blocked: {c.blocked === 1 ? 'document' : 'documents'} that failed a stage or exhausted retries — “clear errors &amp; retry…” under
        Options puts them back in the pipeline.</Note>}
      {c.unindexable > 0 && <Note><Badge>{num(c.unindexable)} not indexable</Badge> no usable content in the source (no text, or retracted upstream)</Note>}
      {many > 0 && <Note><Badge>{plural(many, 'origin inconsistency', 'origin inconsistencies')}</Badge> {issues.map(([code, n]) => `${code} ${num(n)}`).join(', ')}
        {' '}— <code>louise hold issues list {c.name}</code></Note>}
      {c.genesis && <Note>{num(c.genesis.imported_vectors)} pre-embedded vectors by {c.genesis.producer}</Note>}
      {p?.counting && <Note>p2p: the coverage of its parts is being counted; it shows on a later view</Note>}
      {p && !p.counting && <Note title="the bounty list is the open parts of the current snapshot (04 §4.5); a part is covered by the bundles accepted here (09 §9.10)">
        p2p: {p.covered_pct} % of chunks covered by bundles · bounty list {num(p.open)} open of {plural(p.parts, 'part')}
        {p.leads != null && `, this node leads ${num(p.leads)}, ${num(p.left)} left to ${plural(others, 'peer')}`} ·
        {' '}{plural(p.from_here, 'chunk')} bundled here, {num(p.from_peers)} taken from peers</Note>}
    </More>
  );
}

function Options({ c, scans, query }: { c: Card; scans: boolean; query: boolean }) {
  return (
    <More says="Options" data-drawer="options">
      <div className="actions">
        <button className="primary" onClick={() => grow(c)}>grow profile…</button>
        <button onClick={() => void act.clearErrors(c)}>clear errors &amp; retry…</button>
        <button onClick={() => void act.reprocess(c)}>reprocess lexical index…</button>
        <button disabled={!scans} title={scans ? undefined : 'a scan is parsing, and this mode parses nothing'} onClick={() => void act.rescan(c, query)}>rescan…</button>
        <button title={`the name pages show; its folders, files and the command line keep ${c.name}`} onClick={() => act.rename(c.name, c.label)}>rename…</button>
        <button title="offline: nobody searches it, nothing is fetched or processed for it; it still seeds. It moves to the Archive"
                onClick={() => void act.changeState(c.name, 'shelved')}>shelf…</button>
      </div>
      <div className="actions">
        {c.paused && <button className="primary" onClick={() => void act.resume(c.name)}>resume</button>}
        {c.frozen && <button className="primary" onClick={() => void act.unfreeze(c)}>unfreeze…</button>}
        {c.license.needs_ack && <button className="primary" onClick={() => void act.acknowledge(c.name)}>acknowledge license…</button>}
        {c.asks_origin && <button title="ask the origin once more for what it did not give: entries kept without some of their parts, entries it said it does not serve, and fetches waiting to retry after a failure — once each, in a fetch that starts now"
                                  onClick={() => void act.askAgain(c.name)}>ask the origin again</button>}
        <button onClick={() => void act.exportBundle(c.name)}>export bundle</button>
        <FileButton accept=".tar.gz,.tgz,application/gzip" take={f => void act.importBundle(c.name, f)}>import bundle…</FileButton>
        <button onClick={() => act.remove(c.name, c.source, `It holds ${plural(c.total, 'document')}: ${num(c.fts_done)} indexed, ${num(c.embed_done)} embedded.`)}>remove…</button>
      </div>
    </More>
  );
}

export const CollectionCard = ({ c, view, scans, query }: { c: Card; view: View; scans: boolean; query: boolean }) => (
  <div className="panel" data-collection={c.name}>
    <CardTop c={c} view={view} />
    <Warnings c={c} />
    <Controls c={c} />
    <Details c={c} />
    <Options c={c} scans={scans} query={query} />
  </div>
);

/** 02 §2.10: claims about another collection's records — never embedded, never
 *  ranked, so no stage and no encoder. */
export function Annotations({ a, update }: { a: AnnotationsCard; update: (name: string, file: File | null) => void }) {
  return (
    <div className="panel" data-collection={a.name} data-kind="annotations">
      <h2><span data-label="" title={`local name ${a.name}: its folders and the command line use it; Options › rename… changes only this name`}>{a.label}</span> <Badge>annotations</Badge>
        {a.hidden && <> <Badge kind="brass" title="shown to admins only: its claims are never attached, shown or walked for a reader who is not an admin">hidden</Badge></>}</h2>
      <div>
        {a.targets.map(t => <span key={t.target_id}>
          {t.applies_to_labels.length || t.target_label
            ? <Badge kind="lapis" title={`made for collection_id ${t.target_id}; applies to its whole family held here — sisters and daughters. A claim about a record another version of it changed may not apply there`}>
              annotates: {t.applies_to_labels.join(' · ') || t.target_label}</Badge>
            : <Badge kind="brass" title={t.target_id}>annotates a collection this node does not hold, nor any of its family</Badge>}
          {' '}<Badge kind="brass" title="the target snapshot the claims were checked against; a claim is attached to no answer read from an earlier one (02 §2.10)">from snapshot: {t.from_snapshot}</Badge>{' '}
        </span>)}
        <Badge kind="lapis" title="collection_id">id: {a.collection_id}</Badge>{' '}
        <LicenseBadge license={a.license} />{' '}<CopyBadge copy={a.copy_state} />
      </div>
      <Note>{a.claims != null ? `${plural(a.claims, 'claim')} in snapshot ${a.snapshot}` : a.note}</Note>
      {a.cascade?.says && <Note data-cascade={a.cascade.state}>
        <Badge kind={a.cascade.state === 'failed' ? 'err' : 'brass'} title="updated by itself after a collection it declares publishes a snapshot">update</Badge> {a.cascade.says}</Note>}
      <div className="controls">
        <Check checked={a.share} change={on => act.setShare(a.name, on)} data-share=""
               title="serve this collection's claims and their edges as members (04 §4.3). Unchecked: nothing new is served, the transfers under way finish first">share</Check>
        <Check checked={false} change={on => act.setLocked(a.name, on)} title={LOCK} data-lock="">lock</Check>
        <Check checked={a.hidden} change={on => act.setHidden(a.name, on)} data-hide=""
               title="shown to admins only: its claims are never attached, shown or walked for a reader who is not an admin. Untick to show them to every reader">hide</Check>
        {a.methods.map(m => <span key={m.name}>
          <Check checked={m.on} change={on => act.setMethod(a.name, m.name, on)} data-method={m.name}
                 title={`${m.summary}. Ticked: the node remakes the claims by itself, as the next snapshot of this collection, whenever ${a.target || 'its target'} holds a newer snapshot. Unticked: the claims are given by hand (update with a claims file)`}>{m.label}</Check>
          {m.why && <> <Badge kind="err" title={m.why}>cannot run here</Badge></>}
          {m.last && <span className="note"> last: snapshot {m.last.snapshot}{Object.entries(m.last.against ?? {}).map(([t, s]) => ` against ${t} ${s}`)}{m.last.at && ` (${m.last.at})`}</span>}
        </span>)}
      </div>
      <More says="Details" data-drawer="details">
        {a.title && <Note><b>{a.title}</b>{a.summary && ` — ${a.summary}`}</Note>}
        <Note>kinds: {a.kinds.join(', ')}</Note>
      </More>
      <More says="Options" data-drawer="options">
        <div className="actions">
          {a.license.needs_ack && <button className="primary" onClick={() => void act.acknowledge(a.name)}>acknowledge license…</button>}
          <button title="re-check every claim against the newest snapshot of what it annotates; a claim whose record is gone is withdrawn" onClick={() => update(a.name, null)}>re-check claims</button>
          <FileButton accept=".jsonl,.ndjson,.json" take={f => update(a.name, f)}
                      title="a new claims file is the whole claim set from now on: a claim kept keeps its id, a new one is added, one left out is withdrawn">update with a claims file…</FileButton>
          <button title={`the name pages show; its folders, files and the command line keep ${a.name}`} onClick={() => act.rename(a.name, a.label)}>rename…</button>
          <button title="offline: its claims are attached for nobody; it still seeds. It moves to the Archive" onClick={() => void act.changeState(a.name, 'shelved')}>shelf…</button>
          <button onClick={() => act.remove(a.name, a.source, `It holds ${a.claims != null ? `${plural(a.claims, 'claim')} in snapshot ${a.snapshot}` : 'its claims'}.`)}>remove…</button>
        </div>
      </More>
    </div>
  );
}

/** Held, kept as it is, and allowed three acts. */
export const LockedCard = ({ l }: { l: Locked }) => (
  <div className="panel" data-collection={l.name} data-kind="locked">
    <h2><span data-label="" title={'local name ' + l.name}>{l.label}</span> {l.lock && <Badge kind="brass">locked</Badge>} {l.annotations && <Badge>annotations</Badge>}</h2>
    <Note>{l.reason}</Note>
    <Check checked={l.lock} change={on => act.setLocked(l.name, on)} data-lock=""
           title="untick to serve it again: searched, shared as its file says, fetched for and processed from the worker's next round">lock</Check>
    <div className="actions">
      <button title={`the name pages show; its folders, files and the command line keep ${l.name}`} onClick={() => act.rename(l.name, l.label)}>rename…</button>
      {!l.annotations && <button onClick={() => void act.exportBundle(l.name)}>export bundle</button>}
      <button onClick={() => act.remove(l.name, l.source)}>remove…</button>
    </div>
  </div>
);

/** Tables of facts by key, consulted beside the answers and never ranked. */
export const ReferenceCard = ({ r }: { r: Reference }) => (
  <div className="panel" data-reference={r.source}>
    <h2>{r.source} <Badge>reference</Badge> {r.license && <Badge kind={r.license === 'red' ? 'err' : r.license === 'yellow' && 'brass'}>{r.license}</Badge>}</h2>
    {r.title && <Note>{r.title}</Note>}
    <Note>Answers: {r.namespaces.length ? `facts by ${r.namespaces.join(', ')} ids` : `lookups in ${r.tables.join(', ')}`}</Note>
    {r.ack && <Note>Terms: {r.ack}</Note>}
    {r.says && <Note>{r.says}</Note>}
    <More says="Details">
      <Note>Version {r.version}{r.synced_version != null && r.synced_version !== r.version && ` (the store holds version ${r.synced_version})`}
        {r.synced_at != null && `, synced ${clock(r.synced_at)}`}{r.src && <> from <code>{r.src}</code></>}.</Note>
      {r.rows && <Note>Rows: {Object.entries(r.rows).sort(([a], [b]) => a.localeCompare(b)).map(([t, n]) => `${t} ${num(n)}`).join(' · ')} (counted at the last sync).</Note>}
      {r.credit && <Note>{r.credit}</Note>}
      <Note>{r.shared}</Note>
    </More>
  </div>
);
