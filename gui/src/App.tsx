import { Component, lazy, Suspense, useEffect, useState, type ReactNode } from 'react';
import * as api from './api';
import { AskPage } from './ask/AskPage';
import { ReaderPage } from './ask/Reader';
import { PAGES } from './paths';
import { LoginPage } from './shell/Login';
import { Shell } from './shell/Shell';
import type { Me } from './types';

/** Every page but Ask comes when it is opened: a phone asking a question loads
 *  none of the node's administration. */
const LibraryPage = lazy(() => import('./library/LibraryPage'));
const PARTS: Record<string, { title: string; admin?: boolean; page: (me: Me) => ReactNode }> = {
  library: { title: 'Library', page: me => <LibraryPage me={me} /> },
  archive: { title: 'Archive', admin: true, page: one(() => import('./library/ArchivePage')) },
  network: { title: 'Network', admin: true, page: one(() => import('./network/NetworkPage')) },
  system: { title: 'System', admin: true, page: one(() => import('./system/SystemPage')) },
  users: { title: 'Users', admin: true, page: one(() => import('./users/UsersPage')) },
  connect: { title: 'Connect', page: one(() => import('./connect/ConnectPage')) },
  debug: { title: 'Debug', page: one(() => import('./debug/DebugPage')) },
  help: { title: 'Help', page: one(() => import('./help/HelpPage')) },
  login: { title: 'Log in', page: () => <LoginPage /> },
};
function one(from: () => Promise<{ default: () => ReactNode }>): () => ReactNode {
  const Page = lazy(from);
  return () => <Page />;
}

/** A page whose code is gone after a deploy, or that breaks: said, with the way back. */
class Safe extends Component<{ children: ReactNode }, { failed: string }> {
  state = { failed: '' };
  static getDerivedStateFromError = (e: unknown) => ({ failed: e instanceof Error ? e.message : String(e) });
  render() {
    if (!this.state.failed) return this.props.children;
    return <div className="panel" role="alert"><p>This page could not be shown: {this.state.failed}</p><button onClick={() => location.reload()}>Load it again</button></div>;
  }
}

/** A page is an address: ten of them matched by hand need no router. */
interface At { name: string; rest: string[]; part?: typeof PARTS[string] }
function here(): At {
  const [, name = '', ...rest] = location.pathname.slice(PAGES.length).split('/');
  return { name, rest, part: rest.length ? undefined : PARTS[name] };
}
/** The tabs change without loading the interface again (operator, 2026-12-26: "The new web ui tabs take time to
 *  load"): four requests one after the other become the page's own. But to Ask and from it: the voice's scripts
 *  hold that page's elements and its microphone, so it is loaded, and left, whole. */
const switches = (from: At, to: string): boolean => !!from.part && to in PARTS && to !== 'login' && from.name !== 'login';

function Page({ me, at: { name, rest, part } }: { me: Me; at: At }) {
  if (name === 'read' && rest.length === 2) {
    return <ReaderPage collection={decodeURIComponent(rest[0])} id={decodeURIComponent(rest[1])}
                       hl={new URLSearchParams(location.search).get('hl') ?? ''} />;
  }
  if (!name || (name === 'ask' && !rest.length)) return <AskPage />;
  if (!part) return <p>There is no page at this address. <a href={PAGES + '/ask'}>Ask</a></p>;
  if (part.admin && me.role === 'user') return <p>This page is the node's administration, for its admins. <a href={PAGES + '/ask'}>Ask</a></p>;
  return <Safe key={name}><Suspense fallback={<div className="note">loading…</div>}>{part.page(me)}</Suspense></Safe>;
}

export function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [failed, setFailed] = useState(''), [at, setAt] = useState(here);
  useEffect(() => {
    const moved = () => setAt(was => { const now = here(); return now.name === was.name ? was : now; });       // Help's sections are the same page
    addEventListener('popstate', moved);
    return () => removeEventListener('popstate', moved);
  }, []);
  useEffect(() => {
    const { name } = here();
    api.me().then(who => {
      // Help says how to log in, so it is read before it
      if (who.login_required && name !== 'login' && name !== 'help') { api.toLogin(); return; }
      setMe(who);
    }, (e: Error) => setFailed(e.message));
  }, []);
  if (failed) return <main><p>The node did not answer: {failed}. <button onClick={() => location.reload()}>Try again</button></p></main>;
  if (!me) return null;
  const go = (page: string): boolean => {
    if (!switches(at, page)) return false;
    if (page !== at.name || location.hash) history.pushState(null, '', `${PAGES}/${page}`);
    scrollTo(0, 0);
    setAt(here());
    return true;
  };
  return <Shell me={me} at={at.name === 'read' ? 'ask' : at.name || 'ask'} title={at.part?.title ?? 'Ask'} go={go}><Page me={me} at={at} /></Shell>;
}
