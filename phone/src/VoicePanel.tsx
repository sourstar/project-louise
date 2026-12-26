import { useEffect, useState } from 'react';
import { Text, View } from 'react-native';
import { S } from './look.ts';
import { Refused, type Node, type Voiceprint } from './node.ts';
import { useMicrophone } from './phone.ts';
import { Recording } from './recording.ts';
import { Button, Note, Panel } from './ui.tsx';

/** The reader gives the node their own voice (app/ask/speaker_enrol.py): the consent, a sentence at a time, then sent.
 *  The recordings are in memory alone, here and on the node. */
export function VoicePanel({ node, lang, busy }: { node: Node; lang: string; busy: (on: boolean) => void }) {
  const [v, setV] = useState<Voiceprint | null>(null), [at, setAt] = useState<number | 'consent' | 'sending' | null>(null);
  const [clips, setClips] = useState<Uint8Array[]>([]), [redo, setRedo] = useState(false), [wrong, setWrong] = useState('');
  const look = () => node.voiceprint().then(setV, () => {});
  useEffect(() => { void look(); }, [node]);
  const move = (to: typeof at) => { setAt(to); busy(to !== null); };
  const texts = v?.consents?.[lang] ? lang : 'en', sentences = v?.sentences?.[texts] ?? [], consent = v?.consents?.[texts];
  const send = async (all: Uint8Array[]) => {
    move('sending');
    try { await node.enrol(all, consent!.sha256); setClips([]); move(null); void look(); }
    catch (e) {
      setWrong(e instanceof Error ? e.message : String(e));
      const n = e instanceof Refused ? e.clip : null;
      if (n) { setRedo(true); move(n - 1); } else { setClips([]); setRedo(false); move('consent'); }
    }
  };
  const { mic, toggle } = useMicrophone(r => {
    if (typeof at !== 'number') return;
    if (!r.heard || r.seconds < v!.clip_seconds![0]) { setWrong('That was too short: read the whole sentence, calmly.'); return; }
    const all = [...clips]; all[at] = r.wav(); setClips(all); setWrong('');
    if (redo || at + 1 >= sentences.length) void send(all); else move(at + 1);
  }, setWrong, () => new Recording(v!.clip_seconds![0], v!.clip_seconds![1]));
  if (!v?.available || !v.account || !consent) return null;
  if (at === null) return (
    <View style={{ gap: 6 }}>
      {(!v.enrolled || v.again) && <Button says="Let Louise know my voice" press={() => { setWrong(''); setRedo(false); setClips([]); move('consent'); }} />}
      {v.enrolled && <Button says="Forget my voice" press={() => void node.forgetVoice().then(look, (e: Error) => setWrong(e.message))} />}
      {!!wrong && <Note wrong>{wrong}</Note>}
    </View>
  );
  return (
    <Panel title="Your voice">
      {at === 'consent' && <><Text style={S.text}>{consent.text}</Text><Button says="I agree: start" kind="primary" press={() => { setWrong(''); move(0); }} /></>}
      {typeof at === 'number' && <>
        <Note>Read this aloud, {at + 1} of {sentences.length}. It ends by itself.</Note>
        <Text style={S.text}>{sentences[at]}</Text>
        <Button says={mic === 'off' ? 'Read it' : mic === 'connecting' ? 'Wait…' : 'Listening'} kind={mic === 'recording' ? 'recording' : 'primary'} disabled={mic !== 'off'} press={() => { setWrong(''); void toggle(); }} />
      </>}
      {at === 'sending' && <Note>Making your voiceprint…</Note>}
      {!!wrong && <View accessibilityLiveRegion="polite"><Note wrong>{wrong}</Note></View>}
      {at !== 'sending' && mic === 'off' && <Button says="Not now" press={() => { setClips([]); setWrong(''); move(null); }} />}
    </Panel>
  );
}
