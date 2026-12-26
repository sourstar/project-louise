/** What the Library's and the Archive's cards do: each asks first where it
 *  discards work or data, says what it did, and has the cards read again. */
import { useState } from 'react';
import * as api from '../api';
import { eta, num, plural } from '../format';
import { confirm, hideModal, showModal } from '../shell/modal';
import { toast } from '../shell/toast';
import { attempt, Badge, Note } from '../shell/ui';
import type { Card } from './types';

/** Set by the page in sight: its cards, read again. */
export const page = { refresh: async (): Promise<void> => {} };
const saved = (name: string) => ` — saved to collections/${name}.toml`;

/** An act on a collection: what it says when it is done, and the cards again. */
export async function did<T>(what: string, act: () => Promise<T>, says: string | ((d: T) => string)): Promise<boolean> {
  const done = await attempt(what, async () => ({ d: await act() }));
  if (!done) return false;
  toast(typeof says === 'string' ? says : says(done.d));
  await page.refresh();
  return true;
}

export const MODES = { off: 'off', lazy: 'on-demand', all: 'all local', p2p: 'all p2p' } as const;
export async function setEmbedMode(c: Card, mode: string): Promise<boolean> {
  // all p2p publishes what it embeds, so it comes with sharing: asked, never done behind the operator's back (07 §7.8)
  if (mode === 'p2p' && !c.share && !await confirm(`${c.name}: embed in all p2p?`,
    <Note>All p2p publishes the bundles it embeds, so sharing is turned on for this collection.</Note>, 'Embed and share', true)) return false;
  const says = MODES[mode as keyof typeof MODES];
  const d = await attempt('embed mode failed', () => api.setFile(c.name, { embed: mode }));
  if (!d) return false;
  await page.refresh();
  if (mode !== 'off' && d.blocked.length) {     // saved is not embedding: what still stops it is said
    showModal(c.name + ': embed mode', <>
      <h2>{c.name}: embed mode → {says}</h2>
      <Note>Saved. It embeds once this is gone: {d.blocked.join(' ')}</Note>
      <div className="actions"><button className="primary" autoFocus onClick={hideModal}>OK</button></div></>);
  } else toast(`${c.name}: embed mode → ${says}${'share' in d.also ? ' — sharing enabled' : ''}${saved(c.name)}`);
  return true;
}
export const setEmbedSelect = (name: string, embed_select: string) => did('embed selection failed', () => api.setFile(name, { embed_select }),
  `${name}: embed ${embed_select === 'smart' ? 'smart (English + the longest other language)' : 'every article'}${saved(name)}; applied after the next scan`);
export async function setShare(name: string, on: boolean, p2p = false): Promise<boolean> {
  if (!on && p2p && !await confirm(`Stop sharing ${name}?`,
    <Note>It embeds in all p2p mode, which publishes what it embeds. Without sharing it goes to all local.</Note>, 'Stop sharing', true)) return false;
  return did('sharing not changed', () => api.setFile(name, { share: on }), d =>
    `${name}: sharing ${on ? 'on' : 'off — nothing new is served; the transfers under way finish first'}${'embed' in d.also ? ' — embed mode → all local' : ''}${saved(name)}`);
}
export const setHidden = (name: string, on: boolean) => did('hide refused', () => api.setFile(name, { hidden: on }),
  name + (on ? ': hidden — shown to admins only; it keeps running' : ': shown to every reader again') + saved(name));
export const setLocked = (name: string, on: boolean) => did('lock refused', () => api.lock(name, on),
  name + (on ? ': locked — kept as it is; not searched or shared, nothing fetched or processed, its models not loaded for it'
    : ': unlocked — served again from the worker\'s next round') + saved(name));
export const setMethod = (name: string, method: string, on: boolean) => did('update by itself failed', () => api.setFile(name, { method: on ? method : null }),
  name + (on ? `: updates by itself (${method}) — the node checks within 5 minutes` : ': claims given by hand again') + saved(name));

/** The name pages show; no folder and no id moves. */
function Rename({ name, label }: { name: string; label: string }) {
  const [title, setTitle] = useState(label);
  return (
    <form onSubmit={e => {
      e.preventDefault(); hideModal();
      void did('rename failed', () => api.setFile(name, { title: title.trim() || null }), d => `shown as ${d.label}${saved(name)}; no folder moved`);
    }}>
      <h2>Rename {label}</h2>
      <Note>Only the name pages show: its folders, its files and the command line keep <code>{name}</code>. Empty: the name it came with.</Note>
      <input aria-label="the name shown" value={title} autoFocus onChange={e => setTitle(e.target.value)} />
      <div className="actions"><button className="primary">Rename</button><button type="button" onClick={hideModal}>Cancel</button></div>
    </form>
  );
}
export const rename = (name: string, label: string) => showModal('Rename ' + label, <Rename name={name} label={label} />);

/** Shelf, unshelf, box, unbox: what the act does is asked of the node first,
 *  nothing written; a refusal leaves no button to go on. */
export async function changeState(name: string, to: string): Promise<void> {
  toast(`reading what this changes for ${name}…`);
  const p = await attempt('refused', () => api.statePlan(name, to));
  if (!p) return;
  const lines = p.lines.map((l, i) => <Note key={i}>{l}</Note>);
  if (p.refusal) {
    showModal(p.title, <>
      <h2>{p.title}</h2>{lines}
      <Note data-refusal=""><Badge kind="err">refused</Badge> {p.refusal}</Note>
      <div className="actions"><button className="primary" autoFocus onClick={hideModal}>Close</button></div></>);
  } else if (await confirm(p.title, lines, p.go)) {
    await did('refused', () => api.changeState(name, to), d => d.says + saved(name));
  }
}

export async function clearErrors(c: Card): Promise<void> {
  const one = c.blocked === 1;
  if (!await confirm(`Clear the errors of ${c.name}?`, <>
    <Note>{c.blocked ? <><b>The {plural(c.blocked, 'blocked document')} {one ? 'loses the error recorded on it' : 'lose the error recorded on them'}</b> and
      {one ? ' gets its retries back, as does' : ' get their retries back, as does'} any document part-way through its retries, and {one ? 'goes' : 'go'} back
      into the pipeline from the stage that failed.</> : 'No document is blocked now: only a document part-way through its retries, if any, gets them back.'}
      {' '}One that fails again is blocked again; the errors stay in the System log.</Note>
    <Note>Finding them reads the whole manifest: it runs in the background, and the counts update when it is done.</Note></>,
  `Clear errors on ${c.name}`)) return;
  await did('reset failed', () => api.reset(c.name, 'errors'), `clearing errors on ${c.name} in the background — the counts update when it is done`);
}
export async function reprocess(c: Card): Promise<void> {
  if (!await confirm(`Reprocess the lexical index of ${c.name}?`, <>
    <Note><b>The lexical index is rebuilt from the start:</b> the {plural(c.fts_done, 'document')} indexed now {c.fts_done === 1 ? 'is' : 'are'} chunked and
      indexed again, and the indexed bar drops to 0 and climbs back as it goes. {c.stage_rates.fts && c.fts_done
        ? `At the indexing rate measured here (${num(c.stage_rates.fts)} documents an hour) that takes ${eta(c.fts_done * 3600 / c.stage_rates.fts)}.`
        : 'It takes about as long as indexing them took the first time.'}</Note>
    <Note>The vectors are kept: nothing is embedded again. Search keeps answering from the old entries until each document's new ones replace them;
      documents still waiting for the encoder wait for their re-index.</Note></>, `Reprocess ${c.name}`)) return;
  await did('reset failed', () => api.reset(c.name, 'fts'), `the lexical index of ${c.name} is rebuilt`);
}
const queryMode = <Note><Badge>query mode</Badge> the scan runs now and records what is new or changed; nothing of it is parsed, indexed or embedded until the node is in embed mode.</Note>;
export async function rescan(c: Card, query: boolean): Promise<void> {
  if (!await confirm(`Rescan ${c.name}?`, <>
    <Note><b>Every file of its corpus folder is examined again, none skipped:</b> the record of what earlier scans saw is cleared ({plural(c.total, 'document')} known
      now). A new file is added; a file whose content changed has its document parsed, indexed and embedded again. Unchanged documents keep their work.</Note>
    <Note>On a large corpus this takes from minutes to hours.</Note>{query && queryMode}</>, `Rescan ${c.name}`)) return;
  toast(`rescanning ${c.name}…`);
  await did('rescan failed', () => api.discover(c.name), 'rescanned ' + c.name);
}
export async function rescanAll(cards: Card[], query: boolean): Promise<void> {
  if (!await confirm(`Rescan all ${plural(cards.length, 'collection')}?`, <>
    <Note><b>Every collection's corpus folder is examined again, none skipped,</b> one collection after the other: the record of what earlier scans saw is
      cleared. A new file is added; a file whose content changed has its document parsed, indexed and embedded again. Unchanged documents keep their work.</Note>
    <Note>On a large corpus this takes from minutes to hours, and this page has to stay open until the last scan has begun.</Note>{query && queryMode}</>,
  'Rescan all collections')) return;
  const failed: string[] = [];
  for (const c of cards) {
    toast(`rescanning ${c.name}…`);
    if (!await attempt(`${c.name}: rescan failed`, async () => { await api.discover(c.name); return true; })) failed.push(c.name);
  }
  toast(failed.length ? 'not rescanned: ' + failed.join(', ') : 'every collection was rescanned');
  await page.refresh();
}
export const resume = (name: string) => did('resume failed', () => api.resume(name), name + ': resumed — the worker takes it up within a round');
export async function unfreeze(c: Card): Promise<void> {
  if (!await confirm(`Unfreeze ${c.name}?`, <>
    <Note><b>The version it holds{c.frozen?.when && `, kept since ${c.frozen.when},`} stops being kept:</b> its origin is fetched and scanned again, and what its
      peers hold newer — the snapshot, its members, their bundles — is taken in. A document whose origin changed is parsed, indexed and embedded again; its
      earlier version is searched until then, and replaced.</Note>
    <Note>{c.paused && 'It is also paused: nothing runs for it until it is resumed, and then it catches up. '}Freezing it again keeps the version it holds then,
      not this one — <code>louise node freeze {c.name}</code>, on the node's command line.</Note></>, `Unfreeze ${c.name}`)) return;
  await did('unfreeze failed', () => api.unfreeze(c.name), c.name + ': unfrozen — the worker fetches and scans what the freeze held back within a round');
}
export const askAgain = (name: string) => did('ask the origin again failed', () => api.askAgain(name),
  name + ': its origin is asked again for what it did not give — the fetch starts now, or when the one running ends; the log says what it gave');

export async function acknowledge(name: string): Promise<void> {
  const t = await attempt('could not load the terms', () => api.terms(name));
  if (!t) return;
  showModal('License terms — ' + name, <>
    <h2>License terms — {name}</h2>
    <Note>license class <b>{t.license_class}</b> — nothing of it is used until these terms are acknowledged.</Note>
    {t.texts.map((x, i) => <pre key={i} className="cli terms" data-terms="">{x.text}</pre>)}
    <div className="actions">
      <button className="primary" onClick={() => {
        hideModal();
        void did('the acknowledgement failed', () => api.acknowledge(name, t.terms_sha256), 'acknowledged: the node uses it within a minute');
      }}>I acknowledge these terms</button>
      <button onClick={hideModal}>Cancel</button>
    </div></>);
}

/** Two removals, in plain words; the default by where the collection came from. */
function Remove({ name, source, holds }: { name: string; source: string; holds?: string }) {
  const copy = source === 'shard';
  const [mode, setMode] = useState<'forget' | 'retire'>(copy ? 'forget' : 'retire');
  const [typed, setTyped] = useState('');
  const radio = (m: 'forget' | 'retire') => <input type="radio" name="rm_mode" value={m} checked={mode === m} onChange={() => setMode(m)} />;
  return (
    <>
      <h2>Remove {name}?</h2>
      {holds && <Note>{holds}</Note>}
      <Note>{copy ? 'This collection was taken from peers: its data is theirs to serve again.' : 'This collection was built here from a corpus.'}</Note>
      <label className="choice">{radio('forget')}<span><b>Forget</b> — deletes this node's copy now: its records, lexical index, vectors and state, and the
        corpus files it downloaded unless another collection reads them. <b>It cannot be undone</b>: to have it again it is taken from peers, or fetched, parsed,
        indexed and embedded again. It can then be taken under any name.</span></label>
      <label className="choice">{radio('retire')}<span><b>Retire</b> — the node stops running it within one round: it is no longer searched, embedded or shared.
        Nothing on disk is deleted (manifest, index, vectors); restorable by renaming its file back. While retired, its id stays bound to this name: taking it
        again under another name is refused.</span></label>
      <Note>Type the collection name to confirm.</Note>
      <input id="rm_confirm" aria-label="the collection's name" placeholder={name} value={typed} onChange={e => setTyped(e.target.value)} />
      <div className="actions">
        <button className="primary" id="confirm-cancel" autoFocus onClick={hideModal}>Cancel</button>
        <button className="danger" id="confirm-go" onClick={() => {
          if (typed.trim() !== name) { toast('the name does not match'); return; }
          hideModal();
          void did('remove failed', () => api.remove(name, mode),
            d => (d.mode === 'forget' ? 'forgotten: this node\'s copy and its state are gone' : 'retired; its file is now ' + d.retired_toml));
        }}>Remove {name}</button>
      </div>
    </>
  );
}
export const remove = (name: string, source: string, holds?: string) => showModal('Remove ' + name, <Remove name={name} source={source} holds={holds} />);

export async function exportBundle(name: string): Promise<void> {
  toast(`bundle for ${name} queued — the worker builds and signs it…`);
  await attempt('export failed', async () => {
    const q = await api.exportBundle(name);
    await api.follow(q.id, s => toast(`${name}: ${s}`));
    location.href = api.bundleUrl(q.id);        // the file is served once and removed (app/jobs.py)
  });
}
export async function importBundle(name: string, file: File): Promise<void> {
  toast(`uploading ${file.name}…`);
  const d = await attempt('import failed', () => api.importBundle(name, file));
  if (d) toast(`queued as ${d.entry} — verified and imported next round`);
}
