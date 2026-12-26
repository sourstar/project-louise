import { useState } from 'react';
import * as api from '../api';
import { PAGES } from '../paths';
import { Note } from './ui';

export function LoginPage() {
  const [token, setToken] = useState(''), [wrong, setWrong] = useState('');
  const enter = async () => {
    try {
      await api.login(token.trim());
      // this site's own paths only: "next" comes from the address
      const next = new URL(new URLSearchParams(location.search).get('next') || PAGES + '/ask', location.origin);
      location.href = next.origin === location.origin ? next.pathname + next.search + next.hash : PAGES + '/ask';
    } catch (e) { setWrong((e as Error).message); }
  };
  return (
    <form className="panel login" onSubmit={e => { e.preventDefault(); void enter(); }}>
      <h2>Log in</h2>
      <Note>Paste the token you were given. You stay logged in on this browser for 30 days, or until the token expires.</Note>
      <label htmlFor="token">Token</label>
      <input id="token" type="password" autoComplete="off" autoFocus value={token} onChange={e => setToken(e.target.value)} />
      <div className="actions"><button className="primary">Log in</button></div>
      {wrong && <Note className="wrong" role="alert">login failed: {wrong}</Note>}
    </form>
  );
}
