import { useState } from 'react';
import * as api from '../api';
import { Copy, Loaded, More, Note, Table, useLoad } from '../shell/ui';
import type { Connect } from '../types';

function Key({ d }: { d: Connect }) {
  const [shown, setShown] = useState(false);
  if (d.token) return <>Your key is your login token: <code id="key">{shown ? d.token : '••••••••'}</code> {!shown && <button onClick={() => setShown(true)}>show</button>} <Copy text={d.token} /></>;
  if (d.master) return <>You are logged in with the admin token, which belongs to no program: give each person or program its own key with <code>louise user add &lt;name&gt;</code>, and use that key below.</>;
  return <>{!d.users_exist && 'No key is needed on this network yet. Once the operator creates the first user, every program needs one: '}{d.users_exist ? 'Put' : 'put'} your token where the examples say <code>&lt;your token&gt;</code>.</>;
}

function Ways({ d }: { d: Connect }) {
  const key = '<your token>', bearer = d.token ?? key;
  const [shown, setShown] = useState(false);
  // the reader's own key: copied whole, and on the page only when they ask to see it
  const mask = (text: string) => (d.token && !shown ? text.replaceAll(d.token, '••••••••') : text);
  const mcp = JSON.stringify({ mcpServers: { louise: { type: 'http', url: d.base + '/api/ask/mcp', headers: { Authorization: 'Bearer ' + bearer } } } }, null, 2);
  const curl = (path: string, body: string) => `curl ${d.base}${path} \\\n  -H "Authorization: Bearer ${bearer}" -H "Content-Type: application/json" \\\n  -d '${body}'`;
  const chat = curl('/v1/chat/completions', '{"model": "louise", "messages": [{"role": "user", "content": "Who tilts at windmills?"}]}');
  const search = curl('/api/ask/search', '{"query": "Who tilts at windmills?", "limit": 10}');
  const reveal = d.token && !shown && <button onClick={() => setShown(true)}>show the key in the examples</button>;
  return (
    <>
      <div className="panel"><h2>Use Louise from other programs</h2><p>This node answers at <code>{d.base}</code>. <Key d={d} /></p></div>
      <div className="panel">
        <h2>The Louise app (Android)</h2>
        <p>On the phone that has the app: <a id="phone" href={'louise://connect?node=' + encodeURIComponent(location.origin)}>Open in the app</a>. It tells the app where this node is; the app then asks for your token.</p>
      </div>
      <div className="panel">
        <h2>Open WebUI — Louise answers</h2>
        <p>Louise searches and writes the answer with its sources. In Open WebUI: <b>Admin Settings → Connections → OpenAI API → +</b>, then:</p>
        <Table head={['field', 'value']} rows={[{ cells: ['URL', <code>{d.base}/v1</code>] }, { cells: ['API key', d.token ? <>your key <Copy text={d.token} /></> : <code>{key}</code>] }]} />
        <Note>The models appear by themselves.</Note>
        <More says="Which models">
          <Note><code>louise</code> searches everything, and each other one searches one collection — {d.models.filter(m => m !== 'louise-chat').map((m, i) => <span key={m}>{i > 0 && ', '}<code>{m}</code></span>)}.</Note>
          <Note><code>louise-chat</code> is a plain chat with the node's chat model, without searching: the large model in query mode, the small one in embed mode, loaded and unloaded by Louise.</Note>
        </More>
      </div>
      <div className="panel">
        <h2>Open WebUI, agents — Louise as a tool (MCP)</h2>
        <p>The program's own model decides when to search and writes the answer; Louise gives it three tools: <code>louise_search</code>, <code>louise_lookup</code> and
          {' '}<code>louise_traverse</code>. In Open WebUI: <b>Admin Settings → External Tools → +</b>, type <b>MCP (Streamable HTTP)</b>, URL <code>{d.base}/api/ask/mcp</code>, authentication <b>Bearer</b> with your key.</p>
        <p>For an agent that reads an MCP configuration (Claude Desktop, Claude Code, LocalAGI and most others):</p>
        <pre className="cli" id="mcpcfg">{mask(mcp)}</pre>
        <div className="actions"><Copy text={mcp} />{reveal}</div>
      </div>
      <div className="panel" id="skill">
        <h2>Agents — how to use the tools (skill)</h2>
        <p>One file tells the agent's model how to search Louise and cite what it finds: <a href={api.SKILL} download="SKILL.md">SKILL.md</a> · <a href={api.SKILL_ZIP} download="louise-skill.zip">louise-skill.zip</a>.</p>
        <Table head={['agent', 'where it goes']} rows={[{ cells: ['Claude Code', <code>~/.claude/skills/louise/SKILL.md</code>] }, { cells: ['Claude apps', 'the zip, under Skills in the settings'] }, { cells: ['any other', 'the file\'s text in the agent\'s instructions'] }]} />
        <Note>An MCP client that reads the server's instructions gets the same text by itself.</Note>
      </div>
      <div className="panel">
        <h2>Scripts</h2>
        <p>An answer, as from any OpenAI client:</p><pre className="cli">{mask(chat)}</pre><Copy text={chat} />
        <p>The ranked results alone, as the Ask page gets them:</p><pre className="cli">{mask(search)}</pre><Copy text={search} />
        <More says="Search fields"><Note><code>collections</code> (names; default all), <code>annotations</code>, <code>filters</code>, <code>limit</code>, <code>rerank_depth</code>, <code>as_of</code>. Help explains each.</Note></More>
      </div>
    </>
  );
}

export default function ConnectPage() {
  const got = useLoad(api.connect);
  return <><h1>Connect</h1><Loaded from={got}>{d => <Ways d={d} />}</Loaded></>;
}
