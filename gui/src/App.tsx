import { useEffect, useState } from 'react';
import * as api from './api';
import { AskPage } from './ask/AskPage';
import { ReaderPage } from './ask/Reader';
import { PAGES } from './paths';
import { Shell } from './shell/Shell';
import type { Me } from './types';

function Page() {
  // two pages, matched by hand; a router when the next ones come
  const [, name, ...rest] = location.pathname.slice(PAGES.length).split('/');
  if (name === 'read' && rest.length === 2) {
    return <ReaderPage collection={decodeURIComponent(rest[0])} id={decodeURIComponent(rest[1])}
                       hl={new URLSearchParams(location.search).get('hl') ?? ''} />;
  }
  if (!name || name === 'ask') return <AskPage />;
  return <p>There is no page at this address. <a href={PAGES + '/ask'}>Ask</a></p>;
}

export function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [failed, setFailed] = useState('');
  useEffect(() => {
    api.me().then(who => {
      if (who.login_required) { api.toLogin(); return; }
      setMe(who);
    }, (e: Error) => setFailed(e.message));
  }, []);
  if (failed) return <main><p>The node did not answer: {failed}. <button onClick={() => location.reload()}>Try again</button></p></main>;
  if (!me) return null;
  return <Shell me={me}><Page /></Shell>;
}
