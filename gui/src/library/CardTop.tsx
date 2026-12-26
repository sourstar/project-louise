import type { ReactNode } from 'react';
import { num, percent, plural, share } from '../format';
import { Badge, Note } from '../shell/ui';
import type { Card, CardTop as Top, CopyState, License } from './types';

/** What the node's run mode gives the cards, and whether a reader looks at them. */
export interface View { running: boolean; fetches: boolean; readonly?: boolean }

const OK = 'var(--ok)', ON = 'var(--brass)', LAZY = 'var(--amber)', OFF = 'var(--muted)';
/** One colour scheme for every stage's name. */
const SCHEME = 'green = complete, turquoise = running or scheduled, orange = on-demand only, grey = off/paused';

/** The border is the acknowledgement, the word keeps its class's own colour. */
export function LicenseBadge({ license: l, readonly }: { license: License; readonly?: boolean }) {
  if (!l.class) return null;
  const title = l.ok ? (l.state === 'acknowledged' ? 'terms acknowledged' : 'open license — no acknowledgement needed')
    : l.needs_ack ? 'the terms are not yet acknowledged' + (readonly ? '' : ': Options › acknowledge license…') : undefined;
  return <Badge kind={l.needs_ack ? 'err' : 'ok'} title={title}>license: <span className={'lic-' + l.class}>{l.class}</span>
    {l.needs_ack ? ' — ack needed' : l.ok ? ' ✓' : ''}</Badge>;
}

/** 03 §3.6: a copy this peer has not finished testing. */
export function CopyBadge({ copy }: { copy: CopyState | null }) {
  if (!copy) return null;
  const why = copy.reasons.join(' · ');
  if (copy.state !== 'in-use') {
    return <Badge kind={copy.enforced ? 'err' : 'brass'} title={why}>{copy.state}{!copy.enforced && ' (reported only)'}</Badge>;
  }
  return why ? <Badge kind="brass" title={why}>tests open — in use by decision</Badge> : null;
}

/** A stage's length, then what an earlier version still holds, searched until it is redone. */
function Spine({ done, target, colour, old = 0, oldColour, what }: {
  done: number; target: number; colour: string; old?: number; oldColour?: string; what?: string;
}) {
  const wide = percent(done, target), rest = Math.min(100 - wide, percent(old, target));
  return <>
    <span style={{ width: wide + '%', minWidth: done > 0 ? 3 : undefined, background: colour }} />
    {old > 0 && <span data-superseded={old} title={`${plural(old, 'earlier version')}: the text changed; ${what}`}
                      style={{ width: rest + '%', background: oldColour }} />}
  </>;
}

function Eta({ of, stage }: { of: Top; stage: 'fetch' | 'rdf' | 'fts' }) {
  const eta = of.stage_etas[stage], why = of.stage_eta_why[stage];
  return eta ? <span className="eta" title={why ?? undefined}> ({eta}{why?.startsWith('+') && ', ' + why})</span> : null;
}

const Line = ({ name, title, colour, children, ...p }: { name: string; title: string; colour?: string; children: ReactNode; 'data-img'?: string }) =>
  <div className="lbl" {...p}><span title={title} style={{ color: colour }}>{name}</span><span>{children}</span></div>;

function Fetched({ c, view }: { c: Top; view: View }) {
  const f = c.fetched;
  if (!f) return null;
  const files = f.remote_total || f.total, docs = f.docs_done ?? 0;
  return (
    <div className="stage" data-stage="fetch">
      <Line name={f.label || (f.containers ? 'fetched (compressed)' : 'fetched')}
            title={(f.containers ? 'file count is archives, not documents. ' : '') + SCHEME}
            colour={f.complete ? OK : view.fetches ? ON : OFF}>
        {f.no_snapshot ? `${num(f.done)} — ${f.source} holds no snapshot yet` : f.counting ? 'counting…'
          : f.docs_total ? <span title="documents (files)">{num(docs)} / {num(f.docs_total)}{share(docs, f.docs_total)} ({num(f.done)}/{num(files)})</span>
            : <>{num(f.done)} / {num(files)}{share(f.done, files)}</>}
        {!!f.records && <span title={`the objects of ${f.source} with a picture; an object without one is not described`}> ({num(f.records)} objects)</span>}
        {f.has_extras && <span title="extra formats — local only"> (+ {num(f.extra_done)}/{num(f.extra_total)})</span>}
        {!view.readonly && <Eta of={c} stage="fetch" />}
      </Line>
      <div className="spine"><Spine done={docs || f.done} target={f.docs_total || files} colour={ON} /></div>
    </div>
  );
}

/** Text on one line and images on the second, the bar split between them
 *  (operator, 2026-12-17), where the collection's records carry pictures. */
function Embedded({ c, view, target }: { c: Top; view: View; target: number }) {
  const { done, colour } = { done: c.embed_done, colour: view.running ? ON : OFF };
  const state = c.counts_pending ? undefined : target && done >= target ? OK : c.genesis ? colour
    : c.embed_mode === 'off' ? OFF : c.embed_mode === 'lazy' ? LAZY : colour;
  const f = c.figures, both = !!f, side = f?.side !== false, held = f?.held ?? null;
  const goal = f?.target ?? (f?.main_only ? null : held);
  const name = c.genesis?.standalone ? 'pre-embedded' : 'embedded';
  const age = c.counts_age > 120 ? ` — counted ${Math.round(c.counts_age / 60)} min ago, recounted every ${Math.round((c.counts_every ?? 120) / 60)} min` : '';
  const about = !f ? '' : side
    ? 'pictures embedded' + (f.counted_at ? ' — the target counted by the last figures pass' : '; the target is counted by the first figures pass')
      + (held != null ? `; ${num(held)} distinct images in the latest snapshot` : '') + (f.faulted ? `; ${num(f.faulted)} could not be prepared` : '')
    : f.why + (held != null ? '; against the distinct images the latest snapshot holds' : '; the images held are counted by the next snapshot');
  const bar = <Spine done={done} target={target} colour="var(--lapis)" old={c.counts_pending ? 0 : c.stage_superseded?.embed ?? 0}
                     oldColour="var(--lapis-light)" what="the earlier vectors stay in the table, and are searched, until it is embedded again" />;
  const e = view.readonly ? null : c.embed_eta;
  return (
    <div className="stage" data-stage="embed">
      <Line name={(both ? 'txt ' : '') + name} title={SCHEME + age} colour={state}>{num(done)} / {num(target)}{share(done, target)}</Line>
      {f && <Line name="img embedded" data-img="embedded" title={about}
                  colour={side && goal && f.done != null && f.done >= goal ? OK : ON}>
        <span title={about}>{!side ? (held != null ? `0 / ${num(held)}${share(0, held)}` : '0 / not counted yet')
          : f.done == null ? 'being written' : goal == null ? `${num(f.done)} / not counted yet`
            : `${num(f.done)} / ${num(goal)}${share(f.done, goal)}`}</span></Line>}
      {!!f?.behind && <Note data-img-behind="">{f.behind_line}</Note>}
      {both ? <div className="spine split"><div className="half">{bar}</div>
        <div className="half"><Spine done={side ? f.done ?? 0 : 0} target={goal ?? 0} colour="var(--lapis)" /></div></div>
        : <div className="spine">{bar}</div>}
      {e && (e.best || e.current) && (
        <div className="lbl" data-eta="embed"><span>ETA</span><span className="eta">
          {e.best && <span title="the work left at 100 % of the card: its documents a card-second, measured over the last 3 h">best {e.best}</span>}
          {e.best && e.current && ' · '}
          {e.current && <span title={e.current_why ?? undefined}>current {e.current}{e.rate && <span title="the rate measured now"> ({e.rate})</span>}</span>}
        </span></div>)}
    </div>
  );
}

/** The name, the badges and the stages: the admin's card and the reader's. */
export function CardTop({ c, view }: { c: Top | Card; view: View }) {
  const text = c.stage_targets.rdf ?? 0, busy = view.running ? ON : OFF;
  const colour = (done: number) => (c.counts_pending ? undefined : text && done >= text ? OK : busy);
  const paused = c.embed_blocked.length ? c.embed_blocked.join(' ')
    : c.paused ? `paused by ${c.paused.by || 'unnamed'}${c.paused.when ? ' on ' + c.paused.when : ''} — Options › resume` : '';
  return (
    <>
      <h2>
        <span data-label="" title={view.readonly ? undefined : `local name ${c.name}: its folders and the command line use it; Options › rename… changes only this name`}>{c.label}</span>
        {' '}<Badge>{c.plugin_label}</Badge>
        {!view.readonly && c.hidden && <> <Badge kind="brass" title="shown to admins only: a reader who is not an admin does not see, search or read it">hidden</Badge></>}
        {!view.readonly && paused && <> <Badge kind="err" title={paused} data-paused="">paused</Badge></>}
      </h2>
      <div>
        <Badge kind="brass">profile: {c.profile}</Badge>{' '}
        {c.embedder && <><Badge kind="lapis" title={'served model: ' + c.embedder.served}>embedder: {c.embedder.name}{c.embedder.quant && ' · ' + c.embedder.quant}</Badge>{' '}</>}
        <Badge kind="lapis">space: {c.space_id}</Badge>{' '}
        <LicenseBadge license={c.license} readonly={view.readonly} />
        {c.license.class && c.license.credits?.map(l => <div key={l} className="note credit">{l}</div>)}
        {' '}<CopyBadge copy={c.copy_state} />
        {c.copy_state && !c.copy_state.vector_leg && <> <Badge kind="err" title={c.copy_state.vector_leg_reason}>vector leg withheld</Badge></>}
        {c.frozen && <> <Badge kind="brass" title={c.frozen.says} data-frozen="">frozen</Badge></>}
      </div>
      <Fetched c={c} view={view} />
      {c.counts_pending && <Note>counting — the bars below read 0 until the first scan lands.</Note>}
      <div className="stage" data-stage="parse">
        <Line name="parsed" title={SCHEME} colour={colour(c.rdf_done)}>{num(c.rdf_done)} / {num(text)}{share(c.rdf_done, text)}{!view.readonly && <Eta of={c} stage="rdf" />}</Line>
        <div className="spine"><Spine done={c.rdf_done} target={text} colour={ON} /></div>
      </div>
      <div className="stage" data-stage="index">
        <Line name="indexed" title={SCHEME} colour={colour(c.fts_done)}>{num(c.fts_done)} / {num(text)}{share(c.fts_done, text)}{!view.readonly && <Eta of={c} stage="fts" />}</Line>
        <div className="spine"><Spine done={c.fts_done} target={text} colour={ON} old={c.counts_pending ? 0 : c.stage_superseded?.fts ?? 0}
          oldColour="var(--superseded)" what="the earlier version stays in the lexical index, and is searched, until it is indexed again" /></div>
      </div>
      <Embedded c={c} view={view} target={c.stage_targets.embed ?? text} />
    </>
  );
}
