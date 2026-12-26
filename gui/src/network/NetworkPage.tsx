import { Fragment, useEffect, useState } from 'react';
import * as api from '../api';
import { bytes, num, plural, rate } from '../format';
import { toast } from '../shell/toast';
import { attempt, Badge, copy, Loaded, Note, Table, useLoad, type Line } from '../shell/ui';
import type { Bandwidth, Identity, Members, Seeded, Torrent } from './types';

function Traffic({ b }: { b: Bandwidth | null }) {
  const w = b?.worker, l = b?.limits;
  return (
    <div className="panel" id="traffic">
      <h2>Traffic {w && <Badge title={w.reporting ? `worker sample ${w.age_seconds ?? '?'} s old` : `no worker sample within ${w.max_age_seconds} s`}>
        {w.reporting ? 'both processes' : 'web process only — worker silent'}</Badge>}</h2>
      <Table head={['direction', 'now', 'what']} rows={[
        { cells: [<b>download</b>, rate(b?.totals.down), 'corpus and pre-embedded data from origins and peers'] },
        { cells: [<b>upload</b>, rate(b?.totals.up), 'seeding to peers — see the table below'] }]} />
      <Table head={['downloading', 'rate']} rows={b?.downloads.length ? b.downloads.map(d => ({ id: d.collection, cells: [d.collection, rate(d.bytes_per_s)] }))
        : [{ cells: [<span className="note">{b ? 'no collection is downloading right now' : 'waiting for the node…'}</span>] }]} />
      {l && <Note>schedule: {l.schedule || 'always full'} (factor {l.schedule_factor ?? 1}) · effective down: {l.down ? rate(l.down) : 'unlimited'} · effective
        up: {l.up ? rate(l.up) : 'unlimited'}{l.override ? ` · override active: ${rate(l.override)}` : ''}</Note>}
    </div>
  );
}

function Boost() {
  const [speed, setSpeed] = useState(''), [hours, setHours] = useState('12'), [said, setSaid] = useState('');
  const apply = async () => {
    try {
      const d = await api.boost(speed.trim() || null, parseInt(hours, 10) || 12);
      setSaid(d.rate_bps ? `override active: ${rate(d.rate_bps)} for ${d.hours} h` : 'override cleared');
    } catch (e) { setSaid('failed: ' + (e as Error).message); }
  };
  return (
    <form className="panel" onSubmit={e => { e.preventDefault(); void apply(); }}>
      <h2>Boost bandwidth tonight</h2>
      <Note>Expires on its own; never written to platform.toml.</Note>
      <div className="row">
        <div><label htmlFor="ov_rate">Rate (blank = clear)</label><input id="ov_rate" placeholder="e.g. 10Mbit" value={speed} onChange={e => setSpeed(e.target.value)} /></div>
        <div><label htmlFor="ov_hours">Hours</label><input id="ov_hours" type="number" min="1" value={hours} onChange={e => setHours(e.target.value)} /></div>
      </div>
      <div className="actions"><button className="primary">Apply override</button></div>
      <Note role="status">{said}</Note>
    </form>
  );
}

/** The name a fetch declares where the origin asks who is fetching. */
function Name({ now }: { now: Identity }) {
  const [is, setIs] = useState(now), [name, setName] = useState(now.custom ? now.identity : '');
  const save = async (to: string | null) => {
    const d = await attempt('refused', () => api.setIdentity(to));
    if (!d) return;
    setIs(d); setName(d.custom ? d.identity : '');
    toast(d.changed ? 'saved: in force at the next download' : 'unchanged');
  };
  return (
    <form className="panel" id="identity-panel" onSubmit={e => { e.preventDefault(); void save(name.trim() || null); }}>
      <h2>Identity to origins <Badge>{is.from}</Badge></h2>
      <Note>The name this node gives a source that asks who is downloading. Leave it empty to use the node's peer id.</Note>
      <label htmlFor="id_name">Name</label>
      <input id="id_name" maxLength={is.max_chars} placeholder={is.peer_id || 'Project Louise'} value={name} onChange={e => setName(e.target.value)} />
      <div className="actions"><button className="primary">Save</button><button type="button" onClick={() => void save(null)}>Use the peer id</button></div>
      <Note>Sent as: <code className="long">{is.user_agent}</code></Note>
    </form>
  );
}

const state = (t: Torrent) => t.error || (t.paused ? 'paused' : t.checking ? 'checking pieces' : t.seeding ? 'seeding' : 'starting');

function Magnet({ g }: { g: Seeded }) {
  const [said, setSaid] = useState(''), magnet = g.magnet + (g.peer_hint && '&x.pe=' + g.peer_hint);
  const press = () => copy(magnet).then(ok => {
    if (!ok) { setSaid('could not reach the clipboard — select and copy: ' + magnet); return; }
    setSaid('copied ✓'); setTimeout(() => setSaid(''), 1500);
  });
  return <> · <button title="copy the torrent-collection magnet" onClick={() => void press()}>{said === 'copied ✓' ? said : 'copy collection magnet'}</button>
    {said && said !== 'copied ✓' && <Note className="long">{said}</Note>}</>;
}

/** A group's torrents are asked for when it is opened, and again only when the
 *  worker has written new rows (`at`): 56,289 of them on every poll were 25 MB. */
function useMembers(open: string[], at: number | null): Record<string, Members> {
  const [got, setGot] = useState<Record<string, Members>>({});
  useEffect(() => {
    let gone = false;
    for (const name of open) api.seeded(name).then(m => { if (!gone) setGot(g => ({ ...g, [name]: m })); }, () => {});
    return () => { gone = true; };
  }, [open, at]);
  return got;
}

function Seeding({ s }: { s: Bandwidth['seeding'] | undefined }) {
  const [open, setOpen] = useState<string[]>([]);
  const members = useMembers(open, s?.at ?? null), groups = s?.collections ?? [];
  const rows = groups.flatMap((g): Line[] => {
    const name = g.collection ?? '', shown = open.includes(name), m = members[name];
    const head: Line = { id: name, 'data-seeded': name, cells: [
      <button className="linkish" aria-expanded={shown} title="show the single torrents" onClick={() => setOpen(shown ? open.filter(x => x !== name) : [...open, name])}>{shown ? '▾' : '▸'}</button>,
      <b>{name || '?'}</b>, <>{plural(g.torrents, 'torrent')}{g.magnet && <Magnet g={g} />}</>, num(g.files), bytes(g.bytes), bytes(g.uploaded), num(g.peers), g.states.join(', ')] };
    if (!shown) return [head];
    return [head, ...(m?.rows ?? []).map((t, i): Line => ({ id: `${name} ${t.info_hash ?? i}`, 'data-torrent': '', cells: ['', <span className="note">{t.slice && 'slice ' + t.slice}</span>,
      <>{t.name}<br /><small>{(t.info_hash ?? '').slice(0, 16)}…</small></>, num(t.files), bytes(t.bytes), bytes(t.uploaded), num(t.peers ?? 0), state(t)] })),
    ...(!m ? [{ id: name + ' …', cells: ['', <span className="note">loading…</span>] }]
      : m.total > m.rows.length ? [{ id: name + ' …', cells: ['', <span className="note">showing {num(m.rows.length)} of {num(m.total)}, most uploaded first</span>] }] : [])];
  });
  const says = groups.length ? `${plural(groups.length, 'collection')}, ${plural(s?.torrents, 'torrent')}${s?.age_seconds != null ? ` · sample ${s.age_seconds} s old` : ''}`
    : s?.at == null || (s.age_seconds ?? 0) > 60 ? 'asking the worker for the table…' : 'no torrents published';
  return (
    <div className="panel" id="seeding">
      <h2>Seeding <Badge>{says}</Badge></h2>
      {rows.length > 0 && <Table head={['', 'collection', 'torrent', 'files', 'size', 'uploaded', 'peers', 'state']} rows={rows} />}
    </div>
  );
}

export default function NetworkPage() {
  const [b, setB] = useState<Bandwidth | null>(null);
  const identity = useLoad(api.identity);
  useEffect(() => api.bandwidth(setB), []);
  return (
    <Fragment>
      <h1>Network</h1>
      <Traffic b={b} />
      <Boost />
      <Loaded from={identity}>{now => <Name now={now} />}</Loaded>
      <div className="panel"><h2>Bundle ledger</h2><Note>not yet available</Note></div>
      <Seeding s={b?.seeding} />
    </Fragment>
  );
}
