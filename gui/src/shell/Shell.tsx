import { useEffect, useState, type ReactNode } from 'react';
import debugUrl from '../../../app/static/debug.js?url';
import logoUrl from '../../../app/static/logo.png';
import * as api from '../api';
import { PAGES } from '../paths';
import { kept, useStore } from '../store';
import type { Me } from '../types';
import { toasts } from './toast';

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
function LogOut({ name, close }: { name: string; close: () => void }) {
  return (
    <div id="modal-backdrop" style={{ display: 'flex' }} onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <div className="inner" role="dialog" aria-modal="true" aria-label="Log out?">
        <h2>Log out?</h2>
        <p>You are logged in as <b>{name}</b>.</p>
        <p className="note">To log in again you need your key — the token you were given. Without it you cannot get back in.</p>
        <div className="actions">
          <button className="primary" autoFocus onClick={close}>Stay logged in</button>
          <button className="danger" onClick={() => void api.logout().then(() => { location.href = '/login'; })}>Log out</button>
        </div>
      </div>
    </div>
  );
}

/** Every page's frame. The pages not made anew yet are the old ones. */
export function Shell({ me, children }: { me: Me; children: ReactNode }) {
  const [leaving, setLeaving] = useState(false);
  const { said } = useStore(toasts);
  useEffect(() => {
    document.title = 'Ask — ' + me.title;
    // the reader's own times, only while they record them (07 §7.4, the debug log)
    if (me.debug) api.recording().then(d => { if (d.recording) addScript(debugUrl); }, () => {});
  }, [me]);
  const links = me.role === 'user' ? [['/library', 'Library']]
    : [['/admin/library', 'Library'], ['/admin/archive', 'Archive'], ['/admin/network', 'Network'],
       ['/admin/system', 'System'], ['/admin/users', 'Users']];
  return (
    <>
      <nav>
        <a href={PAGES + '/ask'} className="logo" title="Ask"><img src={logoUrl} alt="Louise" width="56" height="56" /></a>
        <div className="brand">{me.title}</div>
        <div className="menu">
          <a href={PAGES + '/ask'} className="active">Ask</a>
          {[...links, ['/connect', 'Connect'], ...(me.debug ? [['/debug', 'Debug']] : []), ['/help', 'Help']]
            .map(([href, name]) => <a key={href} href={href}>{name}</a>)}
          <Theme />
          {me.role !== 'guest' && (
            <a href="#" className="who" title={'logged in as ' + me.name} onClick={e => { e.preventDefault(); setLeaving(true); }}>Log out</a>
          )}
        </div>
      </nav>
      <main>{children}</main>
      {leaving && <LogOut name={me.name ?? ''} close={() => setLeaving(false)} />}
      {said.map(t => <div key={t.id} className="toast" role="status">{t.text}</div>)}
    </>
  );
}
