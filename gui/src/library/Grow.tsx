/** Grow: what else of its source a collection holds, and what of it is embedded. */
import { useState, type ReactNode } from 'react';
import * as api from '../api';
import { bytes, eta, num } from '../format';
import { confirm, hideModal, showModal } from '../shell/modal';
import { toast } from '../shell/toast';
import { attempt, Badge, Note, Row } from '../shell/ui';
import { did } from './acts';
import type { Card, EmbedSlices } from './types';

/** What a check means, once at the top of each group (operator, 2026-11-07). */
const Group = ({ says, name, children }: { says: string; name: string; children: ReactNode }) => <>
  <label className="over" data-group-tag="">{says}</label>
  <div className="choices" data-grow-group={name}>{children}</div>
</>;
const toggle = (set: string[], one: string, on: boolean) => (on ? [...set, one] : set.filter(x => x !== one));

function Preview({ c, profile, extras }: { c: Card; profile: string; extras: string[] }) {
  const [shown, setShown] = useState<{ profile: string; plan?: api.GrowPlan; cli?: string } | null>(null);
  const [wrong, setWrong] = useState('');
  const preview = async () => {
    setWrong(''); setShown(null);
    if (!profile) { setWrong('Choose at least one.'); return; }
    setShown({ profile });
    try { setShown({ profile, ...await api.growPlan(c.name, profile) }); } catch (e) { setShown(null); setWrong((e as Error).message); }
  };
  const p = shown?.profile === profile ? shown.plan : undefined;
  return (
    <>
      <div className="actions">
        <button onClick={() => void preview()}>Preview (dry-run)</button>
        <button onClick={hideModal}>Cancel</button>
      </div>
      <div id="grow_result">
        {wrong && <Note className="wrong">{wrong}</Note>}
        {shown && !shown.plan && <Note>planning…</Note>}
        {p && <>
          <Note>files: {num(p.files_pending)} pending / {num(p.files_total)} total
            {!!p.files_adoptable && <><br /><b>{num(p.files_adoptable)}</b> already on disk ({bytes(p.bytes_adoptable)}) — verified, not downloaded</>}<br />
            size: {bytes(p.bytes_pending)} to download / {bytes(p.bytes_total)} total<br />
            time: {eta(p.eta_seconds) || 'moments'} (at a rate assumed, not measured)<br />
            license: {p.license_state.replaceAll('_', ' ')}</Note>
          <Note>The same on the command line:</Note><pre className="cli">{shown?.cli}</pre>
          <div className="actions"><button className="primary" onClick={() => {
            hideModal();
            void did('grow failed', () => api.growRun(c.name, profile, extras), d => d.note || 'profile set to ' + profile);
          }}>Confirm and run</button></div>
        </>}
      </div>
    </>
  );
}

function Hold({ c }: { c: Card }) {
  const g = c.grow, additive = c.profile_mode === 'additive', whole = c.profile_parts.includes('all');
  const held = (n: string) => whole || c.profile_parts.includes(n);
  const [profile, setProfile] = useState(c.grow_options[Math.min(1, c.grow_options.length - 1)]?.name ?? '');
  const [picked, setPicked] = useState<string[]>([]);
  const [all, setAll] = useState(whole);
  const [extras, setExtras] = useState(c.extras_held);
  const slices = c.grow_options.filter(o => o.name !== 'all' && o.name !== 'demo');
  const wanted = !additive ? profile : all ? 'all' : slices.map(o => o.name).filter(n => held(n) || picked.includes(n)).join(',');
  return (
    <>
      {additive ? <>
        {c.profile_parts.length > 0 && <Note data-grow-held="">Checked and greyed: held here — downloaded, kept and searched by words. Grow adds {g.nouns}; a held
          one is not removed here, because removing it deletes its data.</Note>}
        <Group says={g.tag} name="hold">
          {slices.map(o =>
            <Row key={o.name} held={held(o.name)} checked={held(o.name) || picked.includes(o.name)}
                 set={on => setPicked(toggle(picked, o.name, on))}>{o.label}</Row>)}
        </Group>
        <Row held={whole} checked={all} set={setAll}>everything (all slices)</Row>
      </> : <>
        <label className="over">Target profile</label>
        <select id="grow_profile" value={profile} onChange={e => setProfile(e.target.value)}>
          {c.grow_options.map(o => <option key={o.name} value={o.name}>{o.label}</option>)}</select>
      </>}
      {c.extras_offered.length > 0 && <Group says="download — extra formats, kept here only (see Help)" name="extras">
        {c.extras_offered.map(x => <Row key={x} checked={extras.includes(x)} set={on => setExtras(toggle(extras, x, on))}>{x}
          {c.extras_held.includes(x) && <Badge kind="ok">held</Badge>}</Row>)}</Group>}
      <Preview c={c} profile={wanted} extras={extras} />
    </>
  );
}

/** One archive: downloaded whole; the checks choose what the encoder spends on. */
function OneArchive({ c }: { c: Card }) {
  const g = c.grow, whole = g.total > 0 && g.held >= g.total;
  const [all, setAll] = useState(false);
  return (
    <>
      <Note data-grow-one-archive="">{whole
        ? `The archive is downloaded whole: every ${g.noun} is held and searchable by words. The checks choose which ${g.nouns} are embedded.`
        : `The archive is downloaded whole; this node processes ${g.held} of its ${g.total} ${g.nouns}, searchable by words. The checks choose which of them are embedded.`}</Note>
      {c.embed_slices ? <Embed c={c} es={c.embed_slices} /> : <Note>It holds one {g.noun}: there is nothing to choose to embed.</Note>}
      {!whole && <>
        <Group says="download + embed" name="hold"><Row checked={all} set={setAll}>everything (all {g.total} {g.nouns})</Row></Group>
        <Preview c={c} profile={all ? 'all' : ''} extras={c.extras_held} />
      </>}
    </>
  );
}

/** A step-sister grows by what she reads of her source. */
function Read({ c, g }: { c: Card; g: NonNullable<Card['read_grow']> }) {
  const [picked, setPicked] = useState<string[]>([]);
  const [said, setSaid] = useState('');
  // a choice is held where it or the slice above it is ("all photos" holds "1 photo")
  const held = (n: string) => g.held === 'all' || g.held.some(h => n === h || n.startsWith(h + '/'));
  return (
    <>
      <Note>What she describes of {g.source || 'her source'}. Checked and greyed: described here already; grow only adds.</Note>
      {g.note && <Note data-grow-read-note="">{g.note}</Note>}
      <Group says="describe + embed" name="read">
        {g.options.map(o => <Row key={o.name} held={held(o.name)} checked={held(o.name) || picked.includes(o.name)}
          set={on => setPicked(toggle(picked, o.name, on))}>{o.label}
          {o.figures != null && <span className="note"> {num(o.figures)} photos{o.records != null && `, ${num(o.records)} objects`}</span>}</Row>)}
      </Group>
      <div className="actions">
        <button className="primary" onClick={() => {
          if (!picked.length) { toast('nothing new is checked'); return; }
          void attempt('grow failed', () => api.growRead(c.name, picked)).then(d => { if (d) setSaid(d.note); });
        }}>Grow</button>
        <button onClick={hideModal}>Cancel</button>
      </div>
      {said && <Note id="grow_result">{said}</Note>}
    </>
  );
}

const growsMore = (es: EmbedSlices) => !(es.one_archive && es.rows.length >= es.total);
const combines = (es: EmbedSlices) => `With “Embed which” on smart, the smart choice is made over every ${es.noun} held, then only its articles in the checked `
  + `${es.nouns} are embedded: unchecking one does not hand its articles to another.`;

/** Which held slices the encoder spends on (07 §7.8 `embed_slices`). */
function Embed({ c, es }: { c: Card; es: EmbedSlices }) {
  const [all, setAll] = useState(es.all);
  const [picked, setPicked] = useState(es.all ? es.rows.map(r => r.name) : es.embedded);
  const [says, setSays] = useState('');
  const save = async () => {
    if (!all && !picked.length) { setSays(`Choose at least one ${es.noun} to embed. To embed nothing, set the embed mode to off.`); return; }
    const next = (n: string) => all || picked.includes(n), now = (n: string) => es.embedded.includes(n);
    const gone = es.rows.filter(r => now(r.name) && !next(r.name)), added = es.rows.filter(r => !now(r.name) && next(r.name));
    const names = (rs: typeof gone) => rs.map(r => r.short).join(', '), them = (rs: typeof gone) => (rs.length === 1 ? 'it' : 'them');
    const notes: ReactNode[] = [];
    if (gone.length) notes.push(<><b>{names(gone)}: not embedded here</b> from now on. What is already embedded of {them(gone)} keeps its vectors and stays
      searchable; the rest stays held and searched by words.</>);
    if (added.length) {
      // a count already kept, never one made for the dialog
      const count = !es.smart && es.declined != null && es.rows.every(r => next(r.name)) ? ` — ${num(es.declined)} documents`
        : added.every(r => r.documents != null) ? ` — about ${num(added.reduce((a, r) => a + (r.documents ?? 0), 0))} documents` : '';
      notes.push(<><b>{names(added)}: queued for the encoder</b>{count}: what of {them(added)} is not embedded yet goes to the encoder, as the embed mode allows.</>);
    }
    if (all && !es.all) notes.push(`Every ${es.noun} held is embedded${growsMore(es) ? ', and any grown later' : ''}.`);
    if (!all && es.all && growsMore(es)) notes.push(`A ${es.noun} grown later is not embedded until it is checked here.`);
    if (!notes.length) { setSays('Nothing changed.'); return; }
    if (es.smart) notes.push(combines(es));
    notes.push(`The worker applies it after a scan it starts on seeing the change; until then the rest of the work on ${c.name} waits.`);
    if (await confirm(`${c.name}: the ${es.nouns} embedded`, notes.map((n, i) => <Note key={i}>{n}</Note>), 'Save', true)) {
      await did('embed choice failed', () => api.setFile(c.name, { embed_slices: all ? null : picked }), `${c.name}: saved to collections/${c.name}.toml`);
    }
  };
  return (
    <>
      <Group says="embed" name="embed">
        {es.rows.map(r => <Row key={r.name} checked={all || picked.includes(r.name)} set={all ? undefined : on => setPicked(toggle(picked, r.name, on))}>{r.label}
          {r.part && <Badge>part embedded</Badge>}</Row>)}
      </Group>
      <Row checked={all} set={on => { setAll(on); if (on) setPicked(es.rows.map(r => r.name)); }}>every {es.noun} held{growsMore(es) && ', and any grown later'}</Row>
      <Note>Unchecked: held and searched by words, not embedded here.</Note>
      {es.smart && <Note>{combines(es)}</Note>}
      <div className="actions"><button className="primary" onClick={() => void save()}>Save the embedded {es.nouns}…</button></div>
      {says && <Note className={says === 'Nothing changed.' ? '' : 'wrong'} id="embed_slices_result">{says}</Note>}
    </>
  );
}

/** Text and images, each its own check (07 §7.8 `embed_text`, `embed_figures`). */
function Kinds({ c, k }: { c: Card; k: NonNullable<Card['embed_kinds']> }) {
  const [text, setText] = useState(k.text), [images, setImages] = useState(k.images);
  const [says, setSays] = useState('');
  return (
    <>
      <Group says="embed what" name="kinds">
        <Row checked={text} set={setText}>Text</Row>
        {images !== null && <Row checked={images} set={setImages}>Images</Row>}
      </Group>
      {k.mode_off && <Note>The embed mode is off: nothing is embedded until it is on, whatever is checked.</Note>}
      <div className="actions"><button className="primary" onClick={() => {
        if (text === k.text && images === k.images) { setSays('Nothing changed.'); return; }
        hideModal();
        void did('embed choice failed', () => api.setFile(c.name, { embed_text: text, ...(images === null ? {} : { embed_figures: images }) }),
          `${c.name}: saved to collections/${c.name}.toml`);
      }}>Save what is embedded</button></div>
      {says && <Note>{says}</Note>}
    </>
  );
}

function Grow({ c }: { c: Card }) {
  const cancel = <div className="actions"><button onClick={hideModal}>Close</button></div>;
  const kinds = c.embed_kinds && <Kinds c={c} k={c.embed_kinds} />;
  let body: ReactNode;
  if (c.grow.one_archive) body = <><OneArchive c={c} />{kinds}{cancel}</>;
  else if (c.read_grow) body = <Read c={c} g={c.read_grow} />;
  else if (!c.grow_options.length) body = <><Note>Its corpus was put here by hand: there is no profile to grow to.</Note>{kinds}{cancel}</>;
  else body = <><Hold c={c} />{c.profile_mode === 'additive' && c.embed_slices && <Embed c={c} es={c.embed_slices} />}{kinds}</>;
  return <><h2>Grow {c.name}</h2>{body}</>;
}
export const grow = (c: Card) => showModal('Grow ' + c.name, <Grow c={c} />);
