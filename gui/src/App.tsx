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

// a page is an address, and a link loads it: ten addresses matched by hand need no router
const [, NAME, ...REST] = location.pathname.slice(PAGES.length).split('/');
const PART = REST.length ? undefined : PARTS[NAME];

function Page({ me }: { me: Me }) {
  if (NAME === 'read' && REST.length === 2) {
    return <ReaderPage collection={decodeURIComponent(REST[0])} id={decodeURIComponent(REST[1])}
                       hl={new URLSearchParams(location.search).get('hl') ?? ''} />;
  }
  if (!NAME || (NAME === 'ask' && !REST.length)) return <AskPage />;
  if (!PART) return <p>There is no page at this address. <a href={PAGES + '/ask'}>Ask</a></p>;
  if (PART.admin && me.role === 'user') return <p>This page is the node's administration, for its admins. <a href={PAGES + '/ask'}>Ask</a></p>;
  return <Safe><Suspense fallback={<div className="note">loading…</div>}>{PART.page(me)}</Suspense></Safe>;
}

export function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [failed, setFailed] = useState('');
  useEffect(() => {
    api.me().then(who => {
      // Help says how to log in, so it is read before it
      if (who.login_required && NAME !== 'login' && NAME !== 'help') { api.toLogin(); return; }
      setMe(who);
    }, (e: Error) => setFailed(e.message));
  }, []);
  if (failed) return <main><p>The node did not answer: {failed}. <button onClick={() => location.reload()}>Try again</button></p></main>;
  if (!me) return null;
  return <Shell me={me} at={NAME === 'read' ? 'ask' : NAME || 'ask'} title={PART?.title ?? 'Ask'}><Page me={me} /></Shell>;
}
