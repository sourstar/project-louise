import { useEffect, useMemo, useState } from 'react';
import { KeyboardAvoidingView, Linking, Pressable, ScrollView, Text, TextInput, View } from 'react-native';
import type { Hit, Options } from '../../gui/src/types';
import { S } from './look.ts';
import { Markdown } from './Markdown.tsx';
import type { Node } from './node.ts';
import { play, useMicrophone } from './phone.ts';
import { PlacePanel } from './PlacePanel.tsx';
import { Reading } from './reading.ts';
import { Session } from './session.ts';
import { useStore } from './store.ts';
import { Button, Note, Panel } from './ui.tsx';

function Source({ hit, label }: { hit: Hit; label: string }) {
  const [open, setOpen] = useState(false);
  return (
    <View style={S.panel}>
      <Pressable accessibilityRole="button" accessibilityState={{ expanded: open }} onPress={() => setOpen(!open)}>
        <Text style={S.text}><Text style={S.title}>[{hit.place}] </Text>{hit.title || hit.uid}</Text>
        <Note>{[hit.authors, hit.first_published, label, hit.lang].filter(Boolean).join(' · ')}</Note>
        <Text style={S.text} numberOfLines={open ? undefined : 3}>{hit.text}</Text>
      </Pressable>
      {open && !!hit.origin_url && <Text style={S.link} accessibilityRole="link" onPress={() => void Linking.openURL(hit.origin_url!)}>at its source</Text>}
    </View>
  );
}

const PHASE = { none: '', searching: 'Searching…', answering: 'Writing the answer…', done: '', stopped: 'Stopped.' };

export function AskScreen({ node, title, leave }: { node: Node; title: string; leave: () => void }) {
  const [voice, setVoice] = useState<{ speaking: boolean; failed?: string }>({ speaking: false });
  const reading = useMemo(() => new Reading(node, play, setVoice), [node]);
  const session = useMemo(() => new Session(node, reading), [node, reading]);
  useEffect(() => () => session.stop(), [session]);
  const s = useStore(session.shown);
  const [options, setOptions] = useState<Options | null>(null);
  useEffect(() => { node.options().then(setOptions, () => {}); }, [node]);
  const label = (name: string) => options?.collections.find(c => c.name === name)?.label ?? name;

  const [text, setText] = useState(''), [wrong, setWrong] = useState(''), [writing, setWriting] = useState(false);
  const ask = (question: string, how: { spoken?: boolean } = {}) => { setText(''); setWrong(''); void session.ask(question, how); };
  const { mic, toggle } = useMicrophone(r => {
    if (!r.heard) { setWrong('No speech was heard: tap Speak and say it again.'); return; }
    setWriting(true);
    node.transcribe(r.wav()).then(said => { if (said) ask(said, { spoken: true }); else setWrong('No speech was heard: tap Speak and say it again.'); },
      (e: Error) => setWrong('The question was not written down: ' + e.message)).finally(() => setWriting(false));
  }, setWrong);
  const speak = () => {
    if (mic === 'off') { session.stop(); void node.listening(); }       // the answer being read would be recorded
    setWrong('');
    void toggle();
  };
  const busy = s.phase === 'searching' || s.phase === 'answering';
  const says = mic === 'connecting' ? 'The microphone is connecting (a car takes a few seconds)…' : mic === 'recording' ? 'Listening: speak now.' : writing ? 'Writing down what you said…' : PHASE[s.phase];

  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior="padding">
      <ScrollView contentContainerStyle={S.scroll} keyboardShouldPersistTaps="handled">
        <View style={[S.row, { justifyContent: 'space-between' }]}><Text style={S.h1} accessibilityRole="header">{title}</Text><Button says="Disconnect" press={leave} /></View>
        <PlacePanel />
        {!!s.question && <Text style={[S.text, S.bold]}>{s.question}</Text>}
        {!!says && <View accessibilityLiveRegion="polite"><Note>{says}</Note></View>}
        {!!(wrong || s.notice || voice.failed) && <View accessibilityLiveRegion="polite"><Note wrong>{wrong || s.notice || `It could not be read aloud: ${voice.failed}`}</Note></View>}
        {!!s.answer && <Panel title="Answer">
          <Markdown text={s.answer} />
          {s.read !== null && <Note>Written from {s.read} of the sources below.</Note>}
          <View style={S.row}>
            {voice.speaking ? <Button says="Stop reading" press={() => reading.stop()} />
              : options?.voice.output.available && !busy && <Button says="Read aloud" press={() => reading.read(s.answer)} />}
          </View>
        </Panel>}
        {s.hits.length > 0 && <Text style={S.title} accessibilityRole="header">Sources</Text>}
        {s.hits.map(h => <Source key={h.chunk_id} hit={h} label={label(h.collection)} />)}
        {s.phase === 'done' && !s.hits.length && !s.answer && <Note>Nothing was found.</Note>}
      </ScrollView>
      <View style={S.bar}>
        <TextInput style={S.input} multiline accessibilityLabel="Your question" placeholder={session.follows ? 'Ask more about it' : 'Ask Louise'} placeholderTextColor="#7f909d" value={text} onChangeText={setText} />
        {options?.voice.input.available && !text.trim() && <Button says={mic === 'off' ? 'Speak' : 'Done'} kind={mic === 'recording' ? 'recording' : 'primary'} disabled={writing} press={speak} />}
        {busy ? <Button says="Stop" press={() => session.stop()} /> : !!text.trim() && <Button says="Ask" kind="primary" press={() => ask(text)} />}
        {!busy && session.follows && !text.trim() && mic === 'off' && <Button says="New" label="Start a new conversation" press={() => { reading.stop(); session.forget(); }} />}
      </View>
    </KeyboardAvoidingView>
  );
}
