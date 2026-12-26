/** The pieces the node's pages share. Their look is app/static/admin.css. */
import { useCallback, useEffect, useRef, useState, type HTMLAttributes, type ReactNode } from 'react';
import { toast } from './toast';

const why = (e: unknown): string => (e instanceof Error ? e.message : String(e));

/** An act of the page: what it did, or why not, said in one line. */
export async function attempt<T>(what: string, act: () => Promise<T>): Promise<T | undefined> {
  try { return await act(); } catch (e) { toast(`${what}: ${why(e)}`); return undefined; }
}

/** What the node answers, asked again every `every` ms while the page is in
 *  sight. An answer that a later one overtook is dropped. */
export function useLoad<T>(ask: () => Promise<T>, every = 0) {
  const [got, setGot] = useState<{ data: T | null; error: string }>({ data: null, error: '' });
  const last = useRef(0), asked = useRef(ask);
  asked.current = ask;
  const reload = useCallback(async () => {
    const mine = ++last.current;
    try {
      const data = await asked.current();
      if (mine === last.current) setGot({ data, error: '' });
    } catch (e) {
      if (mine === last.current) setGot(g => ({ data: g.data, error: why(e) }));
    }
  }, []);
  useEffect(() => {
    let timer = 0, gone = false;
    const turn = async () => {
      if (!document.hidden || !last.current) await reload();
      if (every && !gone) timer = window.setTimeout(() => void turn(), every);
    };
    void turn();
    return () => { gone = true; last.current++; clearTimeout(timer); };
  }, [every, reload]);
  return { ...got, reload };
}

/** The page's first answer: nothing yet, why there is none, or the page. */
export function Loaded<T>({ from, children }: { from: { data: T | null; error: string }; children: (data: T) => ReactNode }) {
  return (
    <>
      {from.error && <div className="panel" role="alert"><span className="badge err">not read</span> {from.error}</div>}
      {from.data ? children(from.data) : !from.error && <div className="note">loading…</div>}
    </>
  );
}

export const Note = (p: HTMLAttributes<HTMLDivElement>) => <div {...p} className={'note ' + (p.className ?? '')} />;
export const Badge = ({ kind, ...p }: HTMLAttributes<HTMLSpanElement> & { kind?: 'ok' | 'err' | 'brass' | 'lapis' | false | null }) =>
  <span {...p} className={'badge' + (kind ? ' ' + kind : '')} />;
/** The prose behind one closed line (operator, 2026-11-02: "A crowded interface is a bad interface"). */
export const More = ({ says, children, ...p }: Omit<HTMLAttributes<HTMLDetailsElement>, 'title'> & { says: ReactNode; open?: boolean }) =>
  <details className="more" {...p}><summary>{says}</summary>{children}</details>;
/** A panel closed to its heading line; `open` where it needs an act. */
export const Section = ({ id, title, says, open, children }: { id: string; title: string; says?: ReactNode; open?: boolean; children: ReactNode }) => (
  <div className="panel">
    <details className="sect" id={id} open={open}>
      <summary><h2>{title}</h2> {says != null && <span className="note">{says}</span>}</summary>
      {children}
    </details>
  </div>
);

/** A value the node keeps: shown changed at once, and as it was if refused.
 *  `change` answers false where the reader took it back. */
function useKept<T>(value: T, change: (to: T) => Promise<unknown>): [T, (to: T) => void] {
  const [now, setNow] = useState(value);
  useEffect(() => setNow(value), [value]);
  return [now, to => {
    setNow(to);
    void change(to).then(ok => { if (ok === false || ok === undefined) setNow(value); });
  }];
}
type Change<T> = (to: T) => Promise<unknown>;
export function Check({ checked, change, title, disabled, children, ...data }: {
  checked: boolean; change?: Change<boolean>; title?: string; disabled?: boolean; children?: ReactNode;
} & { [k: `data-${string}`]: string | boolean }) {
  const [now, set] = useKept(checked, change ?? (async () => false));
  return <label className="check" title={title}>
    <input type="checkbox" checked={now} disabled={disabled} onChange={e => set(e.target.checked)} {...data} />{children}</label>;
}
export function Pick({ value, options, change, title, ...data }: {
  value: string; options: readonly (readonly [string, string])[]; change: Change<string>; title?: string; 'aria-label'?: string;
} & { [k: `data-${string}`]: string }) {
  const [now, set] = useKept(value, change);
  return <select value={now} title={title} onChange={e => set(e.target.value)} {...data}>
    {options.map(([v, says]) => <option key={v} value={v}>{says}</option>)}</select>;
}

/** One choice of a dialog's list. */
export const Row = ({ checked, held, set, children }: { checked: boolean; held?: boolean; set?: (on: boolean) => void; children: ReactNode }) => (
  <label className="choice"><input type="checkbox" checked={checked} disabled={held || !set} onChange={e => set?.(e.target.checked)} /> {children}
    {held && <Badge kind="ok">held</Badge>}</label>
);

type Head = string | { text: string; title: string };
export interface Line extends HTMLAttributes<HTMLTableRowElement> { id?: string; cells: ReactNode[]; [k: `data-${string}`]: unknown }
/** A table that a phone shows one block a row, each cell under its column's
 *  name (admin.css, "PHONES"). A row with fewer cells spreads its last one. */
export function Table({ head, rows, ...p }: { head: Head[]; rows: Line[] } & HTMLAttributes<HTMLTableElement>) {
  const said = head.map(h => (typeof h === 'string' ? { text: h, title: undefined } : h));
  return (
    <table {...p} className={head.length === 2 ? 'stack pairs' : 'stack'}>
      <thead><tr className="head-row">{said.map((h, i) => <th key={i} title={h.title}>{h.text}</th>)}</tr></thead>
      <tbody>{rows.map(({ cells, ...row }, r) => (
        <tr key={row.id ?? r} {...row}>{cells.map((c, i) => {
          const span = i === cells.length - 1 ? head.length - cells.length + 1 : 1;
          return <td key={i} colSpan={span > 1 ? span : undefined} data-label={span > 1 || head.length === 2 ? undefined : said[i].text || undefined}>{c}</td>;
        })}</tr>))}</tbody>
    </table>
  );
}

/** To the clipboard, which over plain http is only the old way (the node is
 *  reached by its address on the LAN: no secure context). */
export async function copy(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* the old way */ }
  }
  const area = document.createElement('textarea');
  area.value = text; area.readOnly = true; area.style.cssText = 'position:fixed;top:-1000px';
  document.body.append(area); area.select();
  const done = document.execCommand('copy');
  area.remove();
  return done;
}
export const Copy = ({ text, children = 'copy' }: { text: string; children?: ReactNode }) =>
  <button onClick={() => void copy(text).then(ok => toast(ok ? 'copied' : 'copy failed: select and copy by hand'))}>{children}</button>;
