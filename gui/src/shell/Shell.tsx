import { useEffect, useState, type ReactNode } from 'react';
import debugUrl from '../../../app/static/debug.js?url';
import logoUrl from '../../../app/static/logo.png';
import * as api from '../api';
import { PAGES } from '../paths';
import { kept, useStore } from '../store';
import type { Me } from '../types';
import { confirm, OpenModal } from './modal';
import './shell.css';
import { toasts } from './toast';
import { attempt } from './ui';

const THEMES = [['', 'Slate'], ['kelsch', 'Kelsch'], ['gres', 'Grès des Vosges'], ['colmar', 'Colmar']];

export function addScript(src: string): void {
  const s = document.createElement('script');
  s.src = src; s.async = false;
  document.body.append(s);
}

function Theme() {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme ?? '');
  const choose = (t: string) => {
    setTheme(t);
    if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
    if (t) kept.set('local', 'louise-theme', t); else kept.drop('local', 'louise-theme');
  };
  return (
    <select className="theme" aria-label="colour theme" title="colour theme" value={theme} onChange={e => choose(e.target.value)}>
      {THEMES.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
    </select>
  );
}

/** Asked first: a touch by accident logs out a reader who may not have the key at hand. */
async function logOut(name: string) {
  const yes = await confirm('Log out?', <>
    <p>You are logged in as <b>{name}</b>.</p>
    <p className="note">To log in again you need your key — the token you were given. Without it you cannot get back in.</p>
  </>, 'Log out');
  if (yes) await attempt('not logged out', async () => { await api.logout(); location.href = PAGES + '/login'; });
}

/** Every page's frame. A person logged in as nobody (a guest) sees what the node leaves open. */
/** `go`: to another page in place; false where it is loaded, as the link says. */
export function Shell({ me, at, title, go, children }: { me: Me; at: string; title: string; go: (page: string) => boolean; children: ReactNode }) {
  const { said } = useStore(toasts);
  useEffect(() => {
    document.title = `${title} — ${me.title}`;
  }, [me, title]);
  useEffect(() => {
    // the reader's own times, only while they record them (07 §7.4, the debug log)
    if (me.debug) api.recording().then(d => { if (d.recording) addScript(debugUrl); }, () => {});
  }, [me]);
  const admin = me.role !== 'user' && !me.login_required;
  const links = [...(me.login_required ? [] : ['Ask', 'Library']), ...(admin ? ['Archive', 'Network', 'System', 'Users'] : []),
    ...(me.login_required ? [] : ['Connect']), ...(me.debug ? ['Debug'] : []), 'Help'];
  return (
    <>
      <nav>
        <a href={PAGES + '/ask'} className="logo" title="Ask"><img src={logoUrl} alt="Louise" width="56" height="56" /></a>
        <div className="brand">{me.title}</div>
        <div className="menu">
          {links.map(name => {
            const page = name.toLowerCase();
            return <a key={page} href={`${PAGES}/${page}`} className={page === at ? 'active' : undefined} aria-current={page === at ? 'page' : undefined}
              onClick={e => { if (!e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey && go(page)) e.preventDefault(); }}>{name}</a>;
          })}
          <Theme />
          {me.role && me.role !== 'guest' && (
            <a href="#" className="who" title={'logged in as ' + me.name} onClick={e => { e.preventDefault(); void logOut(me.name ?? ''); }}>Log out</a>
          )}
        </div>
      </nav>
      <main>{children}</main>
      <OpenModal />
      {said.map(t => <div key={t.id} className="toast" role="status">{t.text}</div>)}
    </>
  );
}
