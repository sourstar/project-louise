import { useState } from 'react';
import { useStore } from '../store';
import type { Options } from '../types';
import { choose, prefs, type Prefs } from './prefs';
import { chooseFollowups, following } from './session';

/** What a reader need not touch, behind one closed line (RULE 2). */
export function Settings({ offered }: { offered: Options }) {
  const p = useStore(prefs), f = useStore(following), { limits } = offered;
  return (
    <details className="settings">
      <summary>Settings</summary>
      <div className="actions">
        <select id="mode" className="auto" aria-label="which searches" value={p.mode} onChange={e => choose({ mode: e.target.value })}>
          <option value="hybrid">hybrid</option><option value="fts">lexical only</option>
          <option value="dense">dense only</option><option value="catalog">catalog only</option>
        </select>
        <label className="inline" title={`results shown, after reranking (default ${limits.results.default})`}>results
          <Count id="limit" limit={limits.results} value={p.limit} choose={limit => choose({ limit })} /></label>
        <label className="inline" title={`candidates per list the reranker orders, before reranking (default ${limits.rerank_depth.default})`}>reranked from
          <Count id="rerank-depth" limit={limits.rerank_depth} value={p.depth} choose={depth => choose({ depth })} /></label>
        <label className="inline" title="which languages the question is translated into and searched in: the collections' main languages, those and all but the very rare ones, or every language they hold">languages
          <select id="lang-scope" className="auto" value={p.languages} onChange={e => choose({ languages: e.target.value as Prefs['languages'] })}>
            <option value="main">main only</option><option value="extended">extended main</option><option value="all">all</option>
          </select></label>
        <label className="inline" title="the paper a saved PDF is laid out on">paper
          <select id="paper" className="auto" value={p.paper} onChange={e => choose({ paper: e.target.value as Prefs['paper'] })}>
            <option value="a4">A4</option><option value="letter">Letter</option>
          </select></label>
        <label className="inline" title="the AI summary's language when the question is written in no language — a name alone, such as a painter's">summary language
          <select id="summary-lang" className="auto" value={p.summaryLang} onChange={e => choose({ summaryLang: e.target.value })}>
            {offered.result_languages.map(l => <option key={l.code} value={l.code} dir="auto">{l.says}</option>)}
          </select></label>
        <label className="inline check" title="two or three further questions under each answer, proposed by the model and searched ahead">
          <input type="checkbox" id="followups-on" checked={f.on} onChange={e => chooseFollowups(e.target.checked)} /> suggest follow-up questions
          <span className="note">{f.week}</span></label>
        {offered.voice.output.available && <VoiceChoices />}
        {offered.speaker_offered && <Voiceprint />}
      </div>
    </details>
  );
}

/** A number in range; anything else goes back to the default when the box is left. */
function Count({ id, limit, value, choose: pick }: {
  id: string; limit: { default: number; max: number }; value: number; choose: (n: number) => void;
}) {
  const [typed, setTyped] = useState<string | null>(null);
  const ok = (t: string) => /^\d+$/.test(t) && +t >= 1 && +t <= limit.max;
  return (
    <input id={id} type="number" min={1} max={limit.max} style={{ width: '4.5em' }} value={typed ?? value}
           onChange={e => { setTyped(e.target.value); pick(ok(e.target.value) ? +e.target.value : limit.default); }}
           onBlur={() => setTyped(null)} />
  );
}

/** Filled, shown and heard by the voice's script (app/static/voice.js): drawn once. */
function VoiceChoices() {
  return (
    <>
      <label className="inline" id="voice-choice" hidden title="the voice that reads the answer aloud">voice
        <select id="voice-pick" className="auto" /></label>
      <label className="inline check" id="phrases-choice" hidden title="a short phrase while the answer is being searched; off, a tone instead">
        <input type="checkbox" id="voice-phrases" defaultChecked /> phrases while waiting</label>
      <label className="inline" id="wake-choice" hidden title="the name you call hands-free by; empty: the node's">name
        <input id="wake-name" maxLength={32} style={{ width: '8em' }} autoComplete="off" spellCheck={false} /></label>
    </>
  );
}

/** The guided flow of app/static/voiceprint.js, one step on screen at a time: drawn once. */
function Voiceprint() {
  return (
    <div id="voiceprint-choice" hidden>
      <div id="vp-entry">
        <b>Voice recognition</b> <span id="voiceprint-state" className="note" />
        <div className="actions"><button type="button" id="voiceprint-setup">Set up voice recognition</button>
          <button type="button" id="voiceprint-forget" hidden>delete my voiceprint</button></div>
        <div className="note" id="vp-what">Louise learns your voice from a few sentences you read aloud, so that a question you speak is known to be yours: it greets you, reads in your voice and applies your settings.</div>
      </div>
      <div id="vp-flow" hidden>
        <div className="vp-step" data-step="consent" hidden>
          <p id="voiceprint-consent" />
          <div className="actions"><button type="button" id="vp-agree">I agree and start</button>
            <button type="button" className="vp-cancel">Cancel</button></div>
        </div>
        <div className="vp-step" data-step="record" hidden>
          <div><b id="vp-count">Recording 1 of 5</b></div>
          <div className="note">Press Record, wait for the beep, then read this sentence aloud at a calm pace; it stops by itself when you finish:</div>
          <p id="vp-sentence" dir="auto" />
          <div id="vp-live" hidden><span id="vp-meter"><span id="vp-level" /></span> <span id="vp-clock" className="note" /></div>
          <div id="vp-msg" className="note" role="status" aria-live="polite" />
          <div className="actions"><button type="button" id="vp-record">Record</button>
            <button type="button" id="vp-stop" hidden>Stop</button>
            <button type="button" id="vp-redo" hidden>Redo</button>
            <button type="button" id="vp-next" hidden>Next</button>
            <button type="button" className="vp-cancel">Cancel</button></div>
        </div>
        <div className="vp-step" data-step="saving" hidden><p>Making your voiceprint…</p></div>
        <div className="vp-step" data-step="done" hidden>
          <p><b>Louise will now recognise your voice.</b></p>
          <p className="note">To delete it, come back here (Settings, Voice recognition) and press "delete my voiceprint".</p>
          <button type="button" id="vp-close">Close</button>
        </div>
      </div>
    </div>
  );
}
