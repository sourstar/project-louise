import { useEffect, useState } from 'react';
import { SECTIONS } from './sections';

const TABS: [string, string[]][] = [
  ['Basics', ['overview', 'models', 'pages', 'pipeline']],
  ['Embedding', ['scope', 'safety', 'genesis']],
  ['Collections & data', ['collections', 'acquire', 'config']],
  ['Sharing (P2P)', ['bundles', 'packs']],
  ['Reference', ['cli', 'api', 'trouble']],
];
// a section named in no tab is shown in the last one, never lost
const named = new Set(TABS.flatMap(([, ids]) => ids));
TABS[TABS.length - 1][1].push(...SECTIONS.map(s => s.id).filter(id => !named.has(id)));

/** Tabs of sections. `#scope`, linked from anywhere, opens the tab that holds it. */
export default function HelpPage() {
  const [at, setAt] = useState(location.hash.slice(1));
  useEffect(() => {
    const moved = () => setAt(location.hash.slice(1));
    addEventListener('hashchange', moved);
    return () => removeEventListener('hashchange', moved);
  }, []);
  const tab = TABS.find(([, ids]) => ids.includes(at)) ?? TABS[0];
  useEffect(() => { if (at) document.getElementById(at)?.scrollIntoView(); }, [at]);
  const shown = tab[1].flatMap(id => SECTIONS.filter(s => s.id === id));
  return (
    <>
      <h1>Help</h1>
      <div className="help-tabs" role="tablist">{TABS.map(t => <button key={t[0]} role="tab" aria-selected={t === tab} className={t === tab ? 'active' : undefined}
        onClick={() => { history.replaceState(null, '', '#' + t[1][0]); setAt(t[1][0]); }}>{t[0]}</button>)}</div>
      <div className="panel"><b>In this tab</b> <span className="note" id="help-toc">{shown.map((s, i) => <span key={s.id}>{i > 0 && ' · '}<a href={'#' + s.id}>{s.title}</a></span>)}</span></div>
      {shown.map(s => <div key={s.id} className="panel" id={s.id}><h2>{s.title}</h2>{s.body}</div>)}
    </>
  );
}
