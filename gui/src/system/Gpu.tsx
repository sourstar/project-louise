/** What the cards do now: the node's throughput, each card's state, its memory,
 *  its models, and what the governor holds. State in sight, tables one click away. */
import type { ReactNode } from 'react';
import * as api from '../api';
import { gibOf, num, plural, size } from '../format';
import { Badge, Loaded, More, Note, Table, useLoad } from '../shell/ui';
import type { Device, Governor, Gpu, Model, Throughput } from './types';

const whole = (n: number | null | undefined) => num(Math.round(n ?? 0));
const pct = (n: number) => Math.round(100 * n) + ' %';
const most = (o: Record<string, number>) => Object.entries(o).sort(([, a], [, b]) => b - a);
const Bar = ({ kind, wide, title }: { kind: string; wide: number; title: string }) => <span className={kind} style={{ width: wide.toFixed(1) + '%' }} title={title} />;
const Key = ({ kind, children }: { kind: string; children: ReactNode }) => <div><span className={'swatch ' + kind} />{children}</div>;
const named = (m: Model) => <span title={'served as ' + m.model}>{m.shown}</span>;
const used = (m: Model) => <><span className={'swatch ' + (m.louise ? 'louise' : 'others')} />{m.louise ? m.uses.map(u => <div key={u} className="use">{u}</div>) : 'other'}</>;

/** The whole node's tokens a second (operator, 2026-12-20: "in the end that's
 *  what matters"). Unknown is never zero: the line says what would supply it. */
function Rate({ t }: { t: Throughput }) {
  const w = t.now, by = most(w.models);
  return (
    <div className="gpu-card" id="throughput">
      <div><b>Embedding throughput</b> <span className="note">the whole node · last {t.now_minutes} min</span></div>
      {w.tokens_known ? <>
        <div><b>{whole(w.tokens_per_s)} tokens/s</b> · {plural(t.embedding, 'collection')} embedding{w.busy != null && ` · card ${pct(w.busy)} busy`} · {whole(w.tokens_per_text)} tokens a text</div>
        {by.length > 1 && <Note title="a token of one encoder is not the work of a token of another">{by.map(([m, n]) => `${m} ${pct(n / w.tokens)}`).join(' · ')}</Note>}
      </> : <Note>{w.texts ? `tokens stated for ${num(w.texts)} of ${num(w.texts + w.untold)} texts: no rate for the whole node`
        : w.untold ? `${plural(t.embedding, 'collection')} embedding; the encoder's server states no tokens (LocalAI states them from 5.3.0)` : 'nothing embedded'}</Note>}
      {t.levels.length > 0 && <More says={`by collections embedding at once · last ${t.levels_hours} h`}>
        <Table head={['collections', 'minutes', 'tokens/s', { text: 'its minutes', title: 'a tenth of the level\'s minutes ran under the first figure, half under the second, a tenth over the third: a difference between two levels smaller than this swing is not one' }, 'card busy', 'tokens a text']}
               rows={t.levels.map(l => ({ title: most(l.names).map(([n, m]) => `${n} ${m} min`).join(', '), cells: [l.collections, num(l.minutes), <b>{whole(l.tokens_per_s)}</b>,
                 <span className="note">{l.p10 == null ? 'too few' : `${whole(l.p10)} · ${whole(l.median)} · ${whole(l.p90)}`}</span>, l.busy != null && pct(l.busy), l.tokens_per_text != null && whole(l.tokens_per_text)] }))} />
        <Note>minutes with work waiting all through, no query, every answer stating its tokens{t.left.length > 0 && '; left out: ' + t.left.map(([n, why]) => `${num(n)} min ${why}`).join('; ')}</Note>
      </More>}
    </div>
  );
}

function Clock({ g }: { g: Governor }) {
  const held = g.hold_mhz || g.max_mhz, l = g.level;
  return (
    <div className="gpu-governor">
      {g.state === 'absent' ? <Badge kind="brass" title="The clock is not held up while someone waits on a model: chat, search and translation run slower. The gpu-governor app.">GPU governor not running</Badge>
        : g.state === 'error' ? <><Badge kind="err">GPU governor cannot set the clock</Badge> <span className="note">{g.error}</span></>
          : <><Badge kind="ok">GPU governor</Badge> <span className="note">{g.pinned ? `clock held at ${held} MHz` : `clock free (min ${g.rest_mhz} MHz), held at ${held} MHz on demand`}</span>
            {l && (l.name || l.error) && <Note title="A limit changes how fast a vector comes, never its bytes.">level <b>{l.name || 'none'}</b>:
              {' '}{l.via === 'power1_max' || l.via === 'power1_cap' ? `power limit ${l.power_w} W` : l.via === 'max_freq' ? `clock ceiling ${l.max_freq_mhz} MHz` : 'no writable limit'}
              {' '}· fan {l.fan}{l.pending && ` · ${l.pending}`}
              {Object.entries(l.clamped ?? {}).map(([knob, said]) => <span key={knob}> · <Badge kind="brass">{knob} clamped by the card</Badge> {said}</span>)}
              {l.error && <> <Badge kind="err">level not applied</Badge> {l.error}</>}</Note>}</>}
    </div>
  );
}

function Sensors({ d, got }: { d: Device; got: Gpu }) {
  const s = d.sensors, busy = got.busy_now?.[d.pdev];
  if (!s) return null;
  const says = [s.fans.length > 0 && `fan ${s.fans.join(' / ')} RPM`, ...s.temps.map(([where, t]) => `${where} ${t.toFixed(0)} °C`),
    s.power_w != null && `${s.power_w.toFixed(0)} W${s.power_cap_w ? ` of ${s.power_cap_w.toFixed(0)} W cap` : ''}`,
    s.clock_mhz != null && 'clock ' + (s.clock_mhz ? `${s.clock_mhz}${s.clock_max_mhz ? ' of ' + s.clock_max_mhz : ''} MHz` : 'idle')];
  return <div>{says.filter(Boolean).join(' · ')}
    {busy && <> · <span title={`the compute engine's busy share over the last ${got.busy_now_s} s the probe has a figure for (${busy[1].toFixed(0)} s)`}>busy {pct(busy[0])} over {got.busy_now_s} s</span></>}</div>;
}

function Memory({ d }: { d: Device }) {
  const m = d.models, b = d.bar, total = d.vram_total;
  if (!total) return <Note>VRAM not read for the {d.driver} driver</Note>;
  const of = (n: number) => 100 * n / total, title = d.used_pct.toFixed(0) + ' % used';
  if (!m || !b) {
    return <>
      <div className="gpu-bar whose" title={title}><Bar kind="others" wide={of(d.attributed)} title={'models: ' + size(d.attributed)} /><Bar kind="unattributed" wide={of(d.unattributed)} title={'held by no model shown: ' + size(d.unattributed)} /></div>
      <div className="legend note"><Key kind="others">models {size(d.attributed)}</Key>{d.unattributed > 0 && <Key kind="unattributed">no model shown {size(d.unattributed)}</Key>}<Key kind="free">free {size(d.free)}</Key></div>
      <div>VRAM {gibOf(d.used, total)}{d.vram_used == null && <span className="note"> (sum of the models)</span>}</div>
    </>;
  }
  const paged = m.rows.filter(r => r.paged).length;
  return <>
    <div className="gpu-bar whose" title={title}><Bar kind="louise" wide={b.louise} title={'Louise\'s models: ' + size(m.louise)} /><Bar kind="others" wide={b.other} title={'other models: ' + size(m.other)} />
      <Bar kind="unattributed" wide={b.outside} title={'outside LocalAI\'s models: ' + size(b.outside_bytes)} /></div>
    <div className="legend note"><Key kind="louise">Louise {size(m.louise)}</Key><Key kind="others">other models {size(m.other)}</Key><Key kind="unattributed">outside LocalAI {size(b.outside_bytes)}</Key><Key kind="free">free {size(d.free)}</Key></div>
    <div>VRAM {gibOf(d.used, total)}</div>
    <More says={`models · ${m.rows.length} loaded${paged ? `, ${paged} in RAM` : ''}`} data-models="">
      <Table head={['model', 'used by', 'backend', 'VRAM', 'of card', 'in RAM']} rows={[
        ...m.rows.map((r, i) => ({ id: r.model + i, cells: [named(r), used(r), <span className="note">{r.backend}</span>, size(r.vram), of(r.vram).toFixed(1) + '%', r.paged ? <>{size(r.paged)}{r.parked && <span className="note"> parked</span>}</> : '—'] })),
        { id: 'outside', className: 'note', cells: ['outside LocalAI\'s models', 'the driver, or another program', '', size(b.outside_bytes), of(b.outside_bytes).toFixed(1) + '%', ''] }]} />
    </More>
  </>;
}

/** What of the card's memory is held in the system's RAM, and by which model. */
function Paging({ d }: { d: Device }) {
  const p = d.paging;
  if (!p) return null;
  const rows = (d.models?.rows ?? []).filter(r => r.paged).sort((a, b) => b.paged - a.paged), rest = p.paged - rows.reduce((n, r) => n + r.paged, 0);
  return <>
    <div className="gpu-governor"><b>Paging RAM [{p.cpu || 'CPU'}]</b></div>
    <div className="gpu-bar whose paging" title={p.paged_pct.toFixed(1) + ' % of system RAM held for the card'}><Bar kind="paged" wide={p.paged_pct} title={'held in RAM for the card: ' + size(p.paged)} /><Bar kind="ram" wide={p.other_pct} title="the rest of the RAM in use" /></div>
    <div className="legend note"><Key kind="paged">held in RAM for the card {size(p.paged)}</Key><Key kind="ram">the rest in use {size(p.other)}</Key><Key kind="free">available {size(p.available)}</Key></div>
    <div title={`held in RAM for the card ${size(p.paged)}; system RAM ${size(p.total)}, ${size(p.available)} available${p.floor ? `; floor ${size(p.floor)}` : ''}`}>RAM {gibOf(p.paged, p.scale)}</div>
    {(rows.length > 0 || p.paged > 0) && <More says={`models in RAM · ${rows.length}`}>
      <Table head={['model', 'used by', 'in RAM']} rows={[...rows.map((r, i) => ({ id: r.model + i, cells: [<>{named(r)}{r.parked && <span className="note"> parked</span>}</>, used(r), size(r.paged)] })),
        ...(rest > 0 ? [{ id: 'rest', className: 'note', cells: ['held by no model listed', 'the driver, or another program', size(rest)] }] : [])]} />
    </More>}
  </>;
}

const Placed = ({ title, note, rows, vram }: { title: string; note?: string; rows: Model[]; vram?: boolean }) => (
  <div className="gpu-card">
    <div><b>{title}</b> {note && <span className="note">{note}</span>}</div>
    {rows.length ? <More says={`models · ${rows.length} loaded`}>
      <Table head={['model', 'used by', 'backend', ...(vram ? ['VRAM'] : [])]} rows={rows.map((r, i) => ({ id: r.model + i, cells: [named(r), used(r), <span className="note">{r.backend}</span>, ...(vram ? [size(r.vram)] : [])] }))} />
    </More> : <Note>no model loaded on the CPU</Note>}
  </div>
);

function Cards({ got }: { got: Gpu }) {
  if (got.state === 'unset') return <Note>GPU_PROBE_URL is unset: no probe (the <code>gpu-probe</code> service).</Note>;
  if (got.state === 'unreachable') return <div><Badge kind="err">unreachable</Badge> <span className="note">{got.url} — {got.error}</span></div>;
  // the governor's clock is the largest card's
  const main = got.devices.reduce<Device | null>((a, d) => (!a || (d.vram_total ?? 0) > (a.vram_total ?? 0) ? d : a), null);
  return <>
    {got.devices.map(d => <div key={d.pdev} className="gpu-card" data-card={d.pdev}>
      <div><b>{d.name || `${d.vendor_id}:${d.device_id}`}</b> <span className="note">{d.vendor} · {d.driver} · {d.pdev}</span></div>
      <Sensors d={d} got={got} />
      {d === main && got.governor && <Clock g={got.governor} />}
      <Memory d={d} /><Paging d={d} />
      {!!d.vram_total && !d.processes.length && <Note>no model holds memory on this card</Note>}
    </div>)}
    {!got.devices.length && <Note>the probe found no GPU</Note>}
    {!!got.models?.asked.length && <Placed title="CPU" rows={got.cpu} />}
    {got.unplaced.length > 0 && <Placed title="GPU, card not known" note="the probe could not tell which card holds these" rows={got.unplaced} vram />}
    {!!got.models?.failed.length && <Note>Not answering: {got.models.failed.join('; ')}.</Note>}
    {got.notes?.map(n => <Note key={n}>{n}</Note>)}
  </>;
}

export function GpuPanel() {
  const got = useLoad(api.gpu, 5000);
  return (
    <div className="panel" id="gpu">
      <h2>GPU and CPU</h2>
      <Loaded from={got}>{g => <>
        {g.throughput && <Rate t={g.throughput} />}
        <Cards got={g} />
        {g.governor && !(g.state === 'ok' && g.devices.length) && <Clock g={g.governor} />}
      </>}</Loaded>
    </div>
  );
}
