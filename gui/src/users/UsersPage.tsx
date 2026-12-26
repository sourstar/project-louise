import { useState, type ReactNode } from 'react';
import * as api from '../api';
import { toast } from '../shell/toast';
import { attempt, Badge, Check, Loaded, Note, useLoad } from '../shell/ui';
import type { Account, Reader, UsersAnswer } from './types';

type Patch = (given: Partial<Account>) => Promise<boolean>;

function Who({ a, patch }: { a: Account; patch: Patch }) {
  const name = (field: 'first_name' | 'last_name', says: string) => <div><label>{says}
    <input maxLength={120} name={field} defaultValue={a[field] ?? ''} onBlur={e => { if (e.target.value !== (a[field] ?? '')) void patch({ [field]: e.target.value }); }} /></label></div>;
  return (
    <div className="panel" data-user={a.name}>
      <h2>{a.name}</h2>
      <div className="row">{name('first_name', 'First name')}{name('last_name', 'Name')}</div>
      <Check checked={a.role === 'admin'} change={on => patch({ role: on ? 'admin' : 'user' })} data-admin="" title="an admin sees and hears everything, and reaches every page of the node">admin</Check>{' '}
      <Check checked={a.debug} change={on => patch({ debug: on })} data-debug="" title="a Debug page of their own, where they may record every request their pages make, with its times">debug</Check>
      {a.role === 'admin' && <Note>An admin sees every collection and hears every voice: the lists below apply once the flag is off.</Note>}
    </div>
  );
}

function List({ of, field, rows, none, says, patch, who }: {
  of: Reader; field: keyof Reader; rows: { id: string; label: ReactNode; fixed?: boolean }[]; none: string; says: string; patch: Patch; who: string;
}) {
  return <>{rows.map(r => <div key={r.id} data-list={field}>
    <Check checked={!!r.fixed || of[field].includes(r.id)} disabled={r.fixed} title={r.fixed ? 'the node\'s default voice: on for every reader' : field === 'voices' ? undefined : 'hidden from ' + who}
           change={on => patch({ [field]: on ? [...of[field], r.id] : of[field].filter(x => x !== r.id) })}>{says}</Check> {r.label}</div>)}
    {!rows.length && <Note>{none}</Note>}</>;
}

function Lists({ d, of, patch, who }: { d: UsersAnswer; of: Reader; patch: Patch; who: string }) {
  const choices = (list: UsersAnswer['collections']) => list.map(c => ({ id: c.id, label: <>{c.label} {c.hidden_everywhere && <Badge kind="brass" title="hidden from every reader who is not an admin (the Library's hide box)">hidden for all</Badge>}</> }));
  return (
    <div className="panel" id="lists">
      <h2>Collections</h2>
      <List of={of} field="hide_collections" rows={choices(d.collections)} none="No collection is served." says="hide" patch={patch} who={who} />
      <h2>Annotations</h2>
      <List of={of} field="hide_annotations" rows={choices(d.annotations)} none="No annotations collection is held." says="hide" patch={patch} who={who} />
      <h2>Voices</h2>
      <Note>{d.default_voice ? 'The node\'s default voice is on for every reader; every other voice is off until enabled here.' : 'Every voice is off until enabled here; with none, the answer is not read aloud.'}</Note>
      <List of={of} field="voices" none="The node offers no voice." says="on" patch={patch} who={who} rows={d.voices.map(v => ({ id: v.voice, fixed: v.voice === d.default_voice,
        label: <>{v.name} {v.language && <span className="note">({v.language})</span>} {v.voice === d.default_voice && <Badge kind="brass">default</Badge>}</> }))} />
    </div>
  );
}

/** One reader at a time: what they are called, whether they are an admin, what
 *  they may see and hear. Each change is written to users.toml at once. */
export default function UsersPage() {
  const got = useLoad(api.users);
  const [who, setWho] = useState(new URLSearchParams(location.search).get('u') ?? '');
  return (
    <>
      <h1>Users</h1>
      <Loaded from={got}>{d => {
        const a = d.users.find(u => u.name === who);
        const patch: Patch = async given => {
          const ok = await attempt('not saved', async () => { await (a ? api.patchUser(a.name, given) : api.patchGuest(given as Partial<Reader>)); return true; });
          if (ok) { toast('saved to users.toml'); await got.reload(); }
          return !!ok;
        };
        return <>
          <div className="panel">
            <label htmlFor="user-pick">Reader</label>
            <select id="user-pick" value={a ? who : ''} onChange={e => setWho(e.target.value)}>
              <option value="">Readers with no account</option>
              {d.users.map(u => <option key={u.name} value={u.name}>{[u.name, [u.first_name, u.last_name].filter(Boolean).join(' ')].filter(Boolean).join(' — ')}{u.role === 'admin' && ' (admin)'}</option>)}
            </select>
            {!d.users.length && <Note>No account yet: <code>louise user add &lt;name&gt;</code> creates one, and from then on Ask needs a token.</Note>}
          </div>
          {a && <Who key={a.name} a={a} patch={patch} />}
          <Lists key={who} d={d} of={a ?? d.guest} patch={patch} who={a ? 'this reader' : 'readers with no account'} />
        </>;
      }}</Loaded>
    </>
  );
}
