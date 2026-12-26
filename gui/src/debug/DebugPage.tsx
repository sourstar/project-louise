import * as api from '../api';
import { bytes } from '../format';
import { confirm } from '../shell/modal';
import { toast } from '../shell/toast';
import { attempt, Check, Loaded, Note, Table, useLoad } from '../shell/ui';
import type { DebugEntry, DebugTimes } from '../types';

const took = (ms: number | null | undefined) => (ms == null ? '' : ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : Math.round(ms) + ' ms');
const SHOWN = ['kind', 'at', 'path', 'method', 'status'];
function row(e: DebugEntry) {
  const page: DebugTimes = e.browser ?? (e.kind === 'browser' ? e : {}), node: DebugTimes = e.kind === 'request' ? e : {}, size = node.size ?? page.size;
  const more = Object.fromEntries(Object.entries(e).filter(([k]) => !SHOWN.includes(k)));
  return { className: (e.kind === 'request' && (e.status ?? 0) >= 400) || e.cut ? 'wrong' : undefined, cells: [new Date(e.at * 1000).toLocaleTimeString('en-GB'),
    <details><summary>{e.method} {e.path ?? 'drawing: ' + e.name}</summary><pre className="cli terms">{JSON.stringify(more, null, 1)}</pre></details>,
    <>{e.status}{e.cut && ' cut'}</>, size == null ? '' : bytes(size), took(node.first_ms), took(node.ms), took(page.first_ms), took(page.ms)] };
}

/** The reader's own record of what their pages ask, and how long each took. */
export default function DebugPage() {
  const status = useLoad(api.recording), log = useLoad(api.debugLog);
  const again = () => Promise.all([status.reload(), log.reload()]);
  return (
    <>
      <h1>Debug log</h1>
      <div className="panel">
        <Loaded from={status}>{s => <Check checked={s.recording} data-record="" change={async on => {
          const ok = await attempt('not changed', async () => { await api.record(on); return true; });
          if (ok) { toast(on ? 'recording: open a page' : 'recording stopped'); await status.reload(); }
          return ok;
        }}>record what this account's pages and apps ask</Check>}</Loaded>
        <Note>Every request with its status, size and times, on the node and in the browser. Answers, recordings of your voice and tokens are not kept. Your questions are. The oldest lines go when the log is full.</Note>
        <div className="actions">
          <button onClick={() => void again()}>Refresh</button>
          <a href={api.DEBUG_DOWNLOAD} download><button type="button">Download</button></a>
          <button className="danger" onClick={() => void confirm('Delete the log?', <Note>Every line recorded for your account is deleted. Recording stays as it is.</Note>, 'Delete')
            .then(yes => { if (yes) void attempt('not deleted', async () => { await api.deleteDebug(); await again(); }); })}>Delete</button>
          {status.data && <span className="note">{bytes(status.data.bytes)} of {bytes(status.data.cap_bytes)}</span>}
        </div>
      </div>
      <div className="panel" id="debug-log">
        <Loaded from={log}>{d => (d.entries.length ? <Table head={['time', 'request', 'status', 'size', 'node: first byte', 'node: all', 'browser: first byte', 'browser: all']} rows={d.entries.map(row)} />
          : <Note>Nothing recorded yet.</Note>)}</Loaded>
      </div>
    </>
  );
}
