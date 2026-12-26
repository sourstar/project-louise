import { useEffect, useState, type FormEvent } from 'react';
import * as api from '../api';
import { ago, clock, num, plural } from '../format';
import { PAGES } from '../paths';
import { toast } from '../shell/toast';
import { attempt, Badge, Loaded, More, Note, Section, Table, useLoad } from '../shell/ui';
import type { UsersAnswer } from '../users/types';
import { GpuPanel } from './Gpu';
import type { ModelUse, SystemShown } from './types';

/** A form's fields as text, its changes against what the node holds. */
function useFields(now: Record<string, string>) {
  const [at, setAt] = useState(now);
  const key = JSON.stringify(now);
  useEffect(() => setAt(JSON.parse(key) as Record<string, string>), [key]);
  return { at, set: (field: string, to: string) => setAt(a => ({ ...a, [field]: to })),
    changed: () => Object.fromEntries(Object.entries(at).filter(([k, v]) => v !== now[k])) };
}
type Reload = () => Promise<void>;
const save = (changed: () => Record<string, string>, to: (given: Record<string, string>) => Promise<unknown>, says: string, reload: Reload) => (e: FormEvent) => {
  e.preventDefault();
  const given = changed();
  if (!Object.keys(given).length) { toast('nothing changed'); return; }
  void attempt('not saved', async () => { await to(given); toast(says); await reload(); });
};

function Mode({ s, reload }: { s: SystemShown; reload: Reload }) {
  const m = s.modes, now = m.rows.find(r => r.mode === m.mode);
  const f = useFields(Object.fromEntries(m.rows.flatMap(r => [
    ...(r.network_key ? [[r.network_key, r.network ?? '']] : []), ...(r.embedding ? [['embed_embedding', r.embedding]] : []),
    ...(r.key ? [[r.key + '_down_max', r.down], [r.key + '_up_max', r.up]] : [])])) as Record<string, string>);
  const pick = (field: string, options: [string, string][], label: string) => <select aria-label={label} name={field} value={f.at[field] ?? ''} onChange={e => f.set(field, e.target.value)}>
    {options.map(([v, says]) => <option key={v} value={v}>{says}</option>)}</select>;
  const budget = (key: string | null, way: 'down' | 'up', force: string, set: string) => (key ? <>
    <input className="narrow" aria-label={`network budget, ${way}`} name={`${key}_${way}_max`} placeholder={`${m.budget[way]} ([budget]'s)`} value={f.at[`${key}_${way}_max`] ?? ''}
           onChange={e => f.set(`${key}_${way}_max`, e.target.value)} />{set && <Note>{force}</Note>}</> : <span className="note">{m.budget[way]} ([budget]'s)</span>);
  return (
    <div className="panel" id="sys-mode">
      <h2>Mode <span className="note">the node is in {now?.label ?? m.mode}</span></h2>
      {m.one_model && <Note><Badge>one chat model</Badge> every mode answers with <b>{m.one_model}</b>, so a switch changes no model: name the large one and the small one under Models, below.</Note>}
      <div className="actions">{m.rows.map(r => <button key={r.mode} className={'mode' + (r === now ? ' selected' : '')} disabled={r === now} aria-current={r === now || undefined}
        title={r.says + (r === now ? ' — the node is in this mode' : '')} onClick={() => void attempt('not switched', async () => {
          const d = await api.setNodeMode(r.mode);
          toast(d.changed === false ? 'unchanged: the node was in that mode already' : 'switched: the worker takes it at its next round');
          await reload();
        })}>{r.label}</button>)}</div>
      <More says="per-mode settings">
        <form onSubmit={save(f.changed, api.setModes, 'saved: the worker takes it at its next round', reload)}>
          <Table head={['mode', 'chat model', 'switches the run mode to', 'network', 'embedding', 'network budget, down', 'network budget, up']} rows={m.rows.map(r => ({ id: r.mode, 'data-node-mode': r.mode, cells: [
            <>{r.label} {r === now && <Badge>now</Badge>}<Note>{r.says}</Note></>, r.chat_model,
            r.mode === 'query' ? 'nothing is parsed, indexed or embedded' : r.run ? s.run_modes.find(x => x.state === r.run)?.label ?? r.run
              : <span className="note">nothing: the run mode stays yours (the Library's four)</span>,
            r.network_key ? pick(r.network_key, m.networks, 'network') : <span className="note">by the run mode</span>,
            r.embedding ? pick('embed_embedding', m.embeddings, 'embedding') : <span className="note">{r.mode === 'query' ? 'nothing is embedded' : 'each collection\'s own'}</span>,
            budget(r.key, 'down', r.down_in_force, r.down), budget(r.key, 'up', r.up_in_force, r.up)] }))} />
          <div className="actions"><button>save</button></div>
          <Note>a budget is a rate as [budget]'s: <code>50MB</code>, <code>400Mbit</code>; empty, [budget]'s own. Embedding is embed mode's: who embeds the backlog of the
            collections set to all local or all p2p — each as it is set, every part here, or the parts the network gives this node (a collection that is not shared stays
            all local; off and on-demand are not touched). Written into platform.toml [modes]; the two chat models are set under Models, below. A cron job switches with
            {' '}<code>{'POST /api/mode {"mode": "embed"}'}</code> or <code>louise node mode embed</code>.</Note>
        </form>
      </More>
    </div>
  );
}

const CHOSEN = ['chat_large', 'chat_small', 'chat', 'image_to_text'];
function Field({ m, s, at, set }: { m: ModelUse; s: SystemShown; at: string; set: (to: string) => void }) {
  if (m.field === 'tts_steps') {
    const [low, high] = s.tts_steps_range;
    return <><input name={m.field} aria-label={m.use} type="number" min={low} max={high} step="1" placeholder="32" className="narrow" value={at} onChange={e => set(e.target.value)} />
      {' '}<span className="note">steps a sentence, {low} to {high}: fewer are faster and coarser; empty, the model's own (32)</span></>;
  }
  if (CHOSEN.includes(m.field) && s.server_models.length) {
    const others = s.server_models.filter(n => n !== m.default);
    return <select name={m.field} aria-label={m.use} value={at} onChange={e => set(e.target.value)}>
      {m.default ? <option value={m.default}>{m.default} — the default ({m.default_from}'s)</option> : <option value="">none — no picture is described here</option>}
      {others.map(n => <option key={n} value={n}>{n}</option>)}
      {m.value && m.value !== m.default && !others.includes(m.value) && <option value={m.value}>{m.value} (not listed by the model server)</option>}</select>;
  }
  return <input name={m.field} aria-label={m.use} list={m.field === 'reading' ? undefined : 'server-models'} value={at} onChange={e => set(e.target.value)}
    placeholder={m.default ? `${m.default} (${m.default_from}'s)` : m.field === 'reading' ? 'la = index-translate-9b, grc = …' : 'not set: not offered'} />;
}
function Models({ s, reload }: { s: SystemShown; reload: Reload }) {
  const f = useFields(Object.fromEntries(s.models.map(m => [m.field, m.value])));
  const unset = s.models.filter(m => !m.value).length, mode = s.modes.rows.find(r => r.mode === s.modes.mode)?.label;
  return (
    <Section id="sys-models" title="Models" says={'chat, translation, image to text, speech' + (unset ? ` · ${unset} not set` : '')}>
      <form onSubmit={save(f.changed, api.setModels, 'saved: in force from the next request', reload)}>
        <datalist id="server-models">{s.server_models.map(n => <option key={n} value={n} />)}</datalist>
        <Table head={['use', 'model', 'server', 'written in']} rows={s.models.map(m => ({ id: m.field, 'data-model-use': m.use, cells: [m.use,
          <><Field m={m} s={s} at={f.at[m.field] ?? ''} set={to => f.set(m.field, to)} />
            {m.default != null && m.overridden && <Note>over {m.default_from}'s {m.default}; empty goes back to it</Note>}
            {m.in_force && <Note><Badge>in force</Badge> the node is in {mode}</Note>}</>, m.server || '—', m.set_in] }))} />
        <div className="actions"><button>save</button></div>
        <Note>written into platform.toml, read back before it replaces the file; in force from the next request. Each change goes to the worker log.</Note>
      </form>
    </Section>
  );
}

const text = (v: unknown) => (v == null ? 'none' : typeof v === 'object' ? JSON.stringify(v) : String(v));
const Values = ({ of }: { of: Record<string, unknown> }) => <Table head={['key', 'value']} rows={Object.entries(of).map(([k, v]) => ({ id: k, cells: [k, text(v)] }))} />;
function Settings({ s }: { s: SystemShown['settings'] }) {
  return (
    <Section id="sys-config" title="Effective configuration" says={`${plural(s.tier2.length, 'collection')} · ${plural(Object.keys(s.tier3).length, 'runtime override')}`}>
      <Note>Tier 1 — env, what is global to the node (restart to change); what each collection runs is Tier 2:</Note><Values of={s.tier1} />
      <Note>Tier 2 — collections/*.toml (file value):</Note>
      <Table head={['collection', 'plugin', 'profile', 'embed_mode', 'acquire_enabled', 'license_ack', 'encoder — and who named it', 'reranker']} rows={s.tier2.map(c => ({ id: c.collection, cells: [
        <span title={'local name ' + c.collection}>{c.label ?? c.collection}</span>, c.plugin, c.profile || '(default)', c.embed_mode || '(default)', text(c.acquire_enabled), text(c.license_ack), c.embed_recipe, c.reranker] }))} />
      <Note>Tier 2 — platform.toml:</Note><Values of={s.tier2_platform} />
      <Note>Tier 3 — control table (lost on restart):</Note><Values of={s.tier3} />
    </Section>
  );
}

function Pins({ p, reload }: { p: SystemShown['model_pins']; reload: Reload }) {
  const f = p.shown ?? { count: 0, fresh: 0, recent: [] };
  return (
    <Section id="sys-pins" title="Model pins" open={!!f.fresh || p.stuck.length > 0} says={<>{p.pins.length} held
      {f.count > 0 && <> · <Badge kind={f.fresh ? 'err' : 'brass'}>{plural(f.count, 'failed call')}{!f.fresh && ', none in the last hour'}</Badge></>}
      {p.stuck.length > 0 && <> · <Badge kind="err">{p.stuck.length} left pinned</Badge></>}</>}>
      {f.count > 0 && <>
        <Table head={['when', 'call', 'model', 'holder', 'collection', 'what failed']} rows={[...f.recent].reverse().map(x => ({ cells: [ago(x.at), x.call, `${x.model} @ ${x.server}`, x.holder, x.collection || '—', x.detail] }))} />
        <div className="actions"><button title="Sets these failures aside: the card stops showing them. They stay in the record (state/model-pins.json) and in the event log; a new failure shows again."
          onClick={() => void attempt('not cleared', async () => { await api.clearPins(); await reload(); })}>clear these failures</button></div>
      </>}
      {p.stuck.length > 0 && <Note className="wrong">Left pinned, the restore retried every minute: {p.stuck.map(x => `${x.model} @ ${x.server} (${plural(x.restore_attempts, 'attempt')})`).join(', ')}</Note>}
      {p.pins.length ? <Table head={['model', 'pinned before', 'held by']} rows={p.pins.map(x => ({ cells: [`${x.model} @ ${x.server}`, x.prior ? 'yes — left so' : 'no — unpinned after', Object.keys(x.holders).sort().map(h => <div key={h} className="use">{h}</div>)] }))} />
        : <Note>Nothing held now.</Note>}
    </Section>
  );
}

function Readers() {
  const got = useLoad<UsersAnswer>(api.users), users = got.data?.users;
  return (
    <Section id="sys-users" title="Users" open={!!got.error} says={got.error ? <Badge kind="err">users.toml does not read</Badge> : !users ? '' : users.length ? users.length : 'none: Ask is open'}>
      {got.error ? <Note className="wrong">{got.error}. Nobody but the admin token gets in.</Note> : users && !users.length ? <Note>No users: Ask is open to anyone on this network.</Note>
        : <Table head={['name', 'role', 'state', 'expires', 'last seen', 'created']} rows={(users ?? []).map(u => ({ id: u.name, cells: [u.name, u.role, <Badge kind={u.state === 'active' ? 'ok' : 'err'}>{u.state}</Badge>, u.expires || 'never', u.last_seen || '—', u.created] }))} />}
      <Note>What each reader is called, may see and hears: the <a href={PAGES + '/users'}>Users</a> page.</Note>
      <More says="Command line"><Note>Users are changed from the command line: <code>louise user add | list | role | expire | reissue | revoke | remove</code>. The first one created closes Ask to anyone without a token.</Note></More>
    </Section>
  );
}

function Log() {
  const [open, setOpen] = useState(false);
  return (
    <div className="panel">
      <details className="sect" id="sys-log" onToggle={e => setOpen(e.currentTarget.open)}><summary><h2>Worker log</h2></summary>{open && <Lines />}</details>
    </div>
  );
}
function Lines() {
  const got = useLoad(api.nodeLog, 4000);
  return <Loaded from={got}>{d => <div id="log">{d.events.map((e, i) => <div key={i} className={e.level}>
    <span className="t" title={new Date(e.ts * 1000).toLocaleString('en-GB')}>{clock(e.ts)}</span> {e.collection && <Badge>{e.collection}</Badge>} [{e.stage}{e.doc_uid && ' #' + e.doc_uid}] {e.message}</div>)}
    {!d.events.length && <Note>no events yet</Note>}</div>}</Loaded>;
}

/** Each panel says its state in its heading; what needs an act is open by itself. */
function Panels({ s, reload }: { s: SystemShown; reload: Reload }) {
  const failed = s.boot_report.filter(r => !r.ok).length, down = s.health.filter(h => !h.ok).length;
  return <>
    <Mode s={s} reload={reload} />
    <GpuPanel />
    <Models s={s} reload={reload} />
    <Settings s={s.settings} />
    <Pins p={s.model_pins} reload={reload} />
    {s.refusals.length > 0 && <div className="panel"><h2>Refused collections</h2><Note>Files present and NOT served — the node runs its others.</Note>
      <Table head={['collection', 'file', 'why']} rows={s.refusals.map(r => ({ id: r.path, cells: [<Badge kind="err">{r.name}</Badge>, r.path, r.reason] }))} /></div>}
    <Section id="sys-boot" title="Boot-validation report" open={failed > 0} says={failed ? <><Badge kind="err">{failed} FAIL</Badge> of {s.boot_report.length}</> : `${num(s.boot_report.length)} ok`}>
      <Table head={['collection', 'status', 'message']} rows={s.boot_report.map(r => ({ id: r.collection, cells: [<span title={'local name ' + r.collection}>{r.label}</span>, <Badge kind={r.ok ? 'ok' : 'err'}>{r.ok ? 'ok' : 'FAIL'}</Badge>, r.message] }))} />
    </Section>
    <Section id="sys-health" title="Endpoint health" open={down > 0} says={down ? <><Badge kind="err">{down} unreachable</Badge> of {s.health.length}</> : `${s.health.length} up`}>
      <Table head={['endpoint(s)', 'url', 'status']} rows={s.health.map(h => ({ id: h.url, cells: [h.names.map(n => <div key={n} className="use">{n}</div>), h.url, <Badge kind={h.ok ? 'ok' : 'err'}>{h.ok ? 'up' : 'unreachable'}</Badge>] }))} />
    </Section>
    <Readers />
    <Log />
  </>;
}

export default function SystemPage() {
  const got = useLoad(api.nodeShown);
  return <><h1>System</h1><Loaded from={got}>{d => <Panels s={d.system} reload={got.reload} />}</Loaded></>;
}
