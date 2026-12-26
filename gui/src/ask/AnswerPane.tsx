import { useCallback, useState } from 'react';
import { useStore } from '../store';
import { Markdown } from './Markdown';
import { references } from './pdf';
import { openHit } from './Reader';
import { pick, savePdf, session } from './session';

const openSource = (n: number) => { const h = session.get().found?.hits[n - 1]; if (h) openHit(h); };

/** Always drawn, hidden while there is no answer: the speaker is the voice's (voice.js). */
export function AnswerPane({ voice }: { voice: boolean }) {
  const { answer, found } = useStore(session);
  const [saving, setSaving] = useState(false);
  const open = useCallback(openSource, []);
  const complete = answer?.state === 'done' || answer?.state === 'translating';
  const save = async () => {
    setSaving(true);
    try { await savePdf(references()); } finally { setSaving(false); }
  };
  return (
    <div id="answer-pane" className="panel" style={{ display: answer ? 'block' : 'none' }}>
      <div className="answer-head">
        <h2>Answer</h2>
        <span className="answer-actions">
          {voice && (
            <button id="speak" className="voice-btn" type="button" hidden aria-pressed="false" title="read the answer aloud">
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2"
                   strokeLinecap="round" strokeLinejoin="round"><path d="M11 5 6 9H2v6h4l5 4V5z" />
                <path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14" /></svg> <span className="speak-label">read aloud</span></button>
          )}
          {complete && !!answer?.text.trim() && (
            <button id="save-pdf" className="voice-btn" type="button" disabled={saving} onClick={() => void save()}
                    title="save the question, the answer and its references, with the links to their sources, as a PDF">
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2"
                   strokeLinecap="round" strokeLinejoin="round">
                <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z" /><path d="M14 3v6h6" />
                <path d="M12 12v6M9 15l3 3 3-3" /></svg> {saving ? 'making the pdf…' : 'save pdf'}</button>
          )}
        </span>
      </div>
      <div id="answer" className={'md' + (answer?.state === 'translating' ? ' translating' : '')} style={{ lineHeight: 1.6 }} dir="auto">
        {answer?.state === 'thinking' ? 'thinking…'
          : answer && <Markdown text={answer.text} sources={complete ? found?.hits.length ?? 0 : 0} open={open} />}
      </div>
      {answer?.state === 'aborted' && <div className="note" id="aborted-answer">aborted — the answer stops here.</div>}
      <Followups />
    </div>
  );
}

function Followups() {
  const { suggestions, noSuggestions } = useStore(session);
  if (!suggestions.length && noSuggestions === null) return null;
  const node = suggestions.filter(s => s.node).length;
  return (
    <div id="followups">
      <div className="note followups-by">
        {noSuggestions !== null ? 'no follow-up questions: ' + noSuggestions
          : !node ? 'suggested by the model'
          : node === suggestions.length ? 'asked by the node: the law was named without its year'
          : 'the first asked by the node (the law was named without its year), the others suggested by the model'}
      </div>
      <div className="followup-list">
        {suggestions.map((s, i) => <button key={i} type="button" className="followup" title="ask this question" onClick={() => pick(i + 1)}>{s.text}</button>)}
      </div>
    </div>
  );
}
