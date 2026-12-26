import { useEffect, useState } from 'react';
import { Text, TextInput, View } from 'react-native';
import { S } from './look.ts';
import { Refused, type Node, type Voiceprint } from './node.ts';
import { useMicrophone } from './phone.ts';
import { Recording } from './recording.ts';
import { Button, Note, Panel } from './ui.tsx';

/** A voice given to the node (app/ask/speaker_enrol.py), the reader's own or that of somebody with them who has
 *  no account: whose, the consent, a sentence at a time, then sent. `others`: who is with the reader, while guided.
 *  The recordings are in memory alone, here and on the node. */
export function VoicePanel({ node, lang, guided, others, busy }: { node: Node; lang: string; guided: boolean; others: string[]; busy: (on: boolean) => void }) {
  const [v, setV] = useState<Voiceprint | null>(null), [at, setAt] = useState<number | 'who' | 'consent' | 'sending' | null>(null);
  const [who, setWho] = useState<string | null>(null), [name, setName] = useState('');
  const [clips, setClips] = useState<Uint8Array[]>([]), [redo, setRedo] = useState(false), [wrong, setWrong] = useState('');
  const look = () => node.voiceprint().then(setV, () => {});
  useEffect(() => { void look(); }, [node]);
  const move = (to: typeof at) => { setAt(to); busy(to !== null); };
  const consents = who === null ? v?.consents : v?.companion_consents, texts = consents?.[lang] ? lang : 'en', sentences = v?.sentences?.[texts] ?? [], consent = consents?.[texts];
  const begin = (whose: string | null) => { setWrong(''); setRedo(false); setClips([]); setWho(whose); move('consent'); };
  const forget = (id: string | null) => void node.forgetVoice(id).then(look, (e: Error) => setWrong(e.message));
  const send = async (all: Uint8Array[]) => {
    move('sending');
    try { await node.enrol(all, consent!.sha256, who); setClips([]); move(null); void look(); }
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
  const kept = v?.companions ?? [], unknown = others.filter(o => !kept.some(k => !k.again && k.name.toLowerCase() === o.toLowerCase()));
  // a voice can be forgotten where none can be given any more
  if (!v?.account || (!v.available && !v.enrolled && !kept.length)) return null;
  if (at === null) return (
    <View style={{ gap: 6 }}>
      {!guided && v.available && (!v.enrolled || v.again) && <Button says="Let Louise know my voice" press={() => begin(null)} />}
      {!guided && v.enrolled && <Button says="Forget my voice" press={() => forget(null)} />}
      {v.available && v.companions && guided && unknown.map(o => <Button key={o} says={`Let Louise know ${o}'s voice`} press={() => begin(o)} />)}
      {v.available && v.companions && !guided && <Button says="Let Louise know somebody else's voice" press={() => { setWrong(''); setName(''); move('who'); }} />}
      {!guided && kept.map(k => <Button key={k.id} says={`Forget ${k.name}'s voice`} press={() => forget(k.id)} />)}
      {!!wrong && <Note wrong>{wrong}</Note>}
    </View>
  );
  return (
    <Panel title={at === 'who' ? 'Whose voice is it?' : who === null ? 'Your voice' : `${who}'s voice`}>
      {at === 'who' && <>
        <TextInput style={[S.input, { flex: 0 }]} accessibilityLabel="Whose voice" placeholder="Their name" placeholderTextColor="#7f909d" maxLength={40} value={name} onChangeText={setName} onSubmitEditing={() => { if (name.trim()) begin(name.trim()); }} />
        <Button says="Go on" kind="primary" disabled={!name.trim()} press={() => begin(name.trim())} />
      </>}
      {at === 'consent' && who !== null && <Note>For {who}: hand them the phone. Only they can agree, and they read the sentences themselves. For a child, a parent agrees.</Note>}
      {at === 'consent' && <><Text style={S.text}>{consent?.text}</Text><Button says="I agree: start" kind="primary" press={() => { setWrong(''); move(0); }} /></>}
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
