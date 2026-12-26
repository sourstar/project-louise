import { useEffect, useRef, useState } from 'react';
import voiceUrl from '../../../app/static/voice.js?url';
import voiceprintUrl from '../../../app/static/voiceprint.js?url';
import * as api from '../api';
import { addScript } from '../shell/Shell';
import { useStore } from '../store';
import type { Options } from '../types';
import { AnswerPane } from './AnswerPane';
import { choose, prefs, restorePrefs } from './prefs';
import { ReaderPanel } from './Reader';
import { Report, Results } from './Results';
import { abort, askNew, box, chooseLanguage, chooseSpeed, fitQuestion, followUp, loadFollowups, offerToVoice, restore,
         session } from './session';
import { Settings } from './Settings';

export function AskPage() {
  const [offered, setOffered] = useState<Options | null>(null);
  const [failed, setFailed] = useState('');
  useEffect(() => {
    api.options().then(o => { restorePrefs(o); setOffered(o); }, (e: Error) => setFailed(e.message));
  }, []);
  if (failed) return <p>The Ask page could not be prepared: {failed}. <button onClick={() => location.reload()}>Try again</button></p>;
  return offered && <Ask offered={offered} />;
}

let started = false;
function Ask({ offered }: { offered: Options }) {
  const { input, output } = offered.voice;
  useEffect(() => {
    if (started) return;                    // the voice's scripts take this page's elements once
    started = true;
    offerToVoice();
    window.louiseWakeName = offered.wake_name;
    if (input.available || output.available) addScript(voiceUrl);
    if (offered.speaker_offered) addScript(voiceprintUrl);
    fitQuestion();
    void restore();
    void loadFollowups();
  }, [offered, input, output]);
  return (
    <>
      <h1>Ask</h1>
      <div className="panel">
        <Scope offered={offered} />
        <label htmlFor="q">Question</label>
        <Question microphone={input.available} />
        <AskRow offered={offered} />
        <Settings offered={offered} />
      </div>
      <Notice />
      <Report />
      <AnswerPane voice={output.available} />
      <Results />
      <ReaderPanel />
    </>
  );
}

function Scope({ offered }: { offered: Options }) {
  const p = useStore(prefs);
  const flip = (off: string[], name: string) => (off.includes(name) ? off.filter(n => n !== name) : [...off, name]);
  return (
    <>
      <label>Collection scope</label>
      <div id="scope-chips">
        {offered.collections.map(c => (
          <Chip key={c.name} name={c.name} on={!p.off.includes(c.name)} flip={() => choose({ off: flip(p.off, c.name) })}>{c.label}</Chip>
        ))}
      </div>
      {offered.annotations.length > 0 && (
        <>
          <label title="claims about the collections above: on, a collection's work claims group editions into one hit and its claims are shown beside each hit; off, it is not consulted">
            Annotations consulted</label>
          <div id="annotation-chips">
            {offered.annotations.map(a => {
              const about = a.applies_to_labels.join(' · ');
              return (
                <Chip key={a.name} name={a.name} annotation on={!p.annotationsOff.includes(a.name)}
                      flip={() => choose({ annotationsOff: flip(p.annotationsOff, a.name) })}
                      title={`${a.title} — annotates ${about || 'a collection not held here'} (the collection it was made for and its family) from snapshot ${a.from_snapshot}`}>
                  {a.label}{about && <small> → {about}</small>}
                </Chip>
              );
            })}
          </div>
        </>
      )}
    </>
  );
}
function Chip({ name, on, flip, title, annotation, children }: {
  name: string; on: boolean; flip: () => void; title?: string; annotation?: boolean; children: React.ReactNode;
}) {
  return (
    <span className={'chip' + (annotation ? ' ann' : '') + (on ? ' on' : '')} data-name={name} title={title}
          role="checkbox" aria-checked={on} tabIndex={0} onClick={flip}
          onKeyDown={e => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); } }}>{children}</span>
  );
}

/** THE KEYBOARD NEVER COVERS THE QUESTION (operator, on a phone, 2026-11-25):
 *  while the box has the focus it is kept in what the keyboard leaves of the
 *  screen, with room above it for the system's cut and paste menu. A box
 *  already there is not moved. */
const ROOM_PX = 56;
function keepInView(): void {
  const q = box(), view = window.visualViewport;
  if (!q || document.activeElement !== q) return;
  const top = view?.offsetTop ?? 0, height = view?.height ?? innerHeight, r = q.getBoundingClientRect();
  if (r.top >= top + ROOM_PX && r.bottom <= top + height - 8) return;
  scrollBy(0, r.top - Math.max(top + ROOM_PX, top + (height - r.height) / 2));
}
/** The node loads its translator while the question is typed; told once a minute at most. */
const TYPING_EVERY_MS = 60000;

/** The box, the microphone and its line belong to the voice as well, which
 *  writes in them (app/static/voice.js): React draws them once. */
function Question({ microphone }: { microphone: boolean }) {
  const told = useRef(0);
  useEffect(() => {
    const again = () => keepInView();
    window.visualViewport?.addEventListener('resize', again);
    addEventListener('resize', again);
    return () => { window.visualViewport?.removeEventListener('resize', again); removeEventListener('resize', again); };
  }, []);
  return (
    <>
      <div className="q-row">
        <textarea id="q" rows={2} placeholder="Ask across every collection in scope… Ctrl/Cmd+Enter to ask"
                  onKeyDown={e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); void askNew(); } }}
                  onFocus={() => { keepInView(); setTimeout(keepInView, 400); }}
                  onInput={e => {
                    fitQuestion();
                    if (Date.now() - told.current < TYPING_EVERY_MS || !e.currentTarget.value.trim()) return;
                    told.current = Date.now();
                    void api.typing();
                  }} />
        {microphone && (
          <button id="mic" className="voice-btn" type="button" hidden aria-pressed="false" aria-label="speak the question" title="speak the question">
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2"
                 strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="2" width="6" height="12" rx="3" />
              <path d="M5 10v1a7 7 0 0 0 14 0v-1M12 18v4M8 22h8" /></svg>
          </button>
        )}
      </div>
      {microphone && <div id="mic-status" className="note" role="status" aria-live="polite" hidden />}
    </>
  );
}

function Seg<T extends string>({ name, label, value, options, choose: pick }: {
  name: string; label: string; value: T; options: { value: T; says: string; title?: string }[]; choose: (v: T) => void;
}) {
  return (
    <span className="seg" role="radiogroup" aria-label={label}>
      {options.map(o => (
        <label key={o.value} title={o.title}>
          <input type="radio" name={name} value={o.value} checked={o.value === value} onChange={() => pick(o.value)} /> <span>{o.says}</span>
        </label>
      ))}
    </span>
  );
}

/** Offered where a collection has pictures to search; above Quality / Speed (operator, 2026-12-25). */
function SearchIn() {
  const { searchIn } = useStore(prefs);
  return (
    <Seg name="search_in" label="search in text, images or both" value={searchIn} choose={v => choose({ searchIn: v })}
         options={[
           { value: 'text', says: 'Text', title: 'the text of the records, as the search has always read it' },
           { value: 'images', says: 'Images', title: 'the pictures alone: the records whose images are nearest the question, each showing the picture that found it' },
           { value: 'both', says: 'Both', title: 'the text and the pictures, in one list' }]} />
  );
}

function AskRow({ offered }: { offered: Options }) {
  const p = useStore(prefs), { asking, conversation } = useStore(session);
  const speed = (
      <Seg name="speed" label="quality or speed" value={p.speed ? 'speed' : 'quality'} choose={v => chooseSpeed(v === 'speed')}
           options={[
             { value: 'quality', says: 'Quality', title: 'the best results: the text search reads every main language of the collections, and older language (old Italian, …) is read with its period\'s help' },
             { value: 'speed', says: 'Speed', title: 'quicker: the text search reads only the question\'s language and English (where the collections hold it)' }]} />
  );
  return (
    <div className="actions ask-row">
      <Seg name="how" label="what Ask gives" value={p.how} choose={how => choose({ how })}
           options={[{ value: 'search', says: 'Search only' }, { value: 'summary', says: 'Search + AI summary' }]} />
      {offered.image_search ? <span className="seg-stack"><SearchIn />{speed}</span> : speed}
      <select id="lang" className="auto" value={p.lang ?? 'original'} onChange={e => chooseLanguage(e.target.value === 'original' ? null : e.target.value)}
              title="the language of the answer and of every entry — not which languages are searched">
        <option value="original">results in their own language</option>
        {offered.result_languages.map(l => <option key={l.code} value={l.code} dir="auto">{l.says}</option>)}
      </select>
      <button className={'ask' + (asking ? ' abort' : '')} id="ask-btn" onClick={() => void (asking ? abort() : askNew())}
              title={asking ? 'stop this question: nothing more of it is searched or written'
                : 'a new question, standing alone: the questions and answers before it are forgotten'}>{asking ? 'Abort' : 'Ask'}</button>
      {conversation && !asking && (
        <button className="ask follow" id="follow-btn" type="button" onClick={() => void followUp()}
                title="ask this question as a follow-up: the questions and answers before it are read with it">Follow up</button>
      )}
    </div>
  );
}

/** What happens to the question on its way: a lost connection, no progress, a drop. */
function Notice() {
  const { notice } = useStore(session);
  return (
    <div role="status" aria-live="polite">
      {notice && (
        <div id="relay-note" className="note">{notice.text} {notice.act && <button onClick={notice.act.run}>{notice.act.label}</button>}</div>
      )}
    </div>
  );
}
