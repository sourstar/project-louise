import { useEffect, useMemo, useRef, useState } from 'react';
import { KeyboardAvoidingView, Linking, Pressable, ScrollView, Text, TextInput, View } from 'react-native';
import type { Hit, Options } from '../../gui/src/types';
import { car, guidance } from './car.ts';
import { Choices } from './choices.ts';
import { ChoicesPanel } from './ChoicesPanel.tsx';
import { Company } from './company.ts';
import { Ear } from './ear.ts';
import { Guide } from './guide.ts';
import { GuidePanel } from './GuidePanel.tsx';
import { S } from './look.ts';
import { CarMap } from './map.ts';
import { Markdown } from './Markdown.tsx';
import { Refused, type Heard, type Node } from './node.ts';
import { play, useMicrophone, usePlace } from './phone.ts';
import { told } from './place.ts';
import { PlacePanel } from './PlacePanel.tsx';
import { Reading } from './reading.ts';
import { Recording } from './recording.ts';
import { Session, type Where } from './session.ts';
import { useStore } from './store.ts';
import { choicesFile, toldFile } from './told.ts';
import { Button, Note, Panel } from './ui.tsx';
import { VoicePanel } from './VoicePanel.tsx';
import { ended, goal, unknown, wayTo } from './goal.ts';
import { Way } from './way.ts';
import { Turns } from './turns.ts';
import { Voices } from './voices.ts';
import { VoicesPanel } from './VoicesPanel.tsx';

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

/** The tone that says "speak" is not the question. */
const TONE_S = 0.5;
const WHERE_MS = 5000, GUIDE_PLACES = 40;
const locale = () => Intl.DateTimeFormat().resolvedOptions().locale;
const PHASE = { none: '', searching: 'Searching…', answering: 'Writing the answer…', done: '', stopped: 'Stopped.' };

export function AskScreen({ node, title, me, leave }: { node: Node; title: string; me: string | null; leave: () => void }) {
  const [voice, setVoice] = useState<{ speaking: boolean; failed?: string }>({ speaking: false });
  const choices = useMemo(() => new Choices(choicesFile, locale()), []);
  const voices = useMemo(() => new Voices(node, choices), [node, choices]);
  useEffect(() => { void voices.load(); }, [voices]);
  const ear = useMemo(() => new Ear(car), []);
  useEffect(() => () => ear.end(), [ear]);
  const reading = useMemo(() => new Reading(node, play, v => { setVoice(v); if (v.failed) ear.tone('failed'); }), [node, ear]);
  const [options, setOptions] = useState<Options | null>(null);
  const [here, setHere] = useState(false), [guided, setGuided] = useState(false), company = useMemo(() => new Company(toldFile, me), [me]), [giving, setGiving] = useState(false), waits = useRef(false), atWork = useRef<() => boolean>(() => false), { others } = useStore(company.shown), guide = useRef<Guide | null>(null), map = useRef<CarMap | null>(null), way = useRef<Way | null>(null), aloud = useRef('');
  const place = usePlace(here || guided, guided ? (p, h) => { ear.rest(atWork.current()); way.current?.at(p); guide.current?.at(p, h); map.current?.at(p, h); } : null, options?.voice.input.available ?? true), [lost, setLost] = useState('');
  const now = useRef({ here: here || guided, place }); now.current = { here: here || guided, place };
  const session = useMemo(() => {
    const where: Where = async stop => {
      setLost('');
      if (!now.current.here) return '';
      const at = told(now.current.place.position, now.current.place.heading, Date.now());
      if (!at) { setLost('there is no recent position'); return ''; }
      const bound = new AbortController(), end = () => bound.abort(), t = setTimeout(end, WHERE_MS);
      stop.addEventListener('abort', end);
      try {
        const got = await node.places({ ...at, lang: locale() }, bound.signal);
        if (!got.said) setLost(got.why ?? 'the node knows no place around you');
        return got.said ?? '';
      } catch (e) {
        if (!stop.aborted) setLost(bound.signal.aborted ? 'the node took too long' : e instanceof Refused && e.status === 404 ? 'this node is too old to use it' : e instanceof Error ? e.message : String(e));
        return '';
      } finally { clearTimeout(t); stop.removeEventListener('abort', end); }
    };
    return new Session(node, reading, where, choices);
  }, [node, reading, choices]);
  useEffect(() => () => session.stop(), [session]);
  const s = useStore(session.shown);
  useEffect(() => { node.options().then(o => { choices.offered(o); setOptions(o); }, () => {}); }, [node, choices]);
  const label = (name: string) => options?.collections.find(c => c.name === name)?.label ?? name;

  const [text, setText] = useState(''), [wrong, setWrong] = useState(''), [writing, setWriting] = useState(false);
  const ask = (question: string, how: { spoken?: boolean } = {}) => { setText(''); setWrong(''); void session.ask(question, how).then(did => { if (did === 'failed' || did === 'nothing') ear.tone('failed'); }); };
  const missed = (why: string) => { setWrong(why); ear.tone('failed'); };
  const startGuide = () => { if (!guide.current?.shown.get().on) { company.begin(); setGuided(true); guide.current?.set(true); } };
  /** "Take me to Colmar", "stop the route": done, and said back where it was spoken. False: it is none of these. */
  const go = (words: string, spoken: boolean): boolean => {
    const g = goal(words, locale().split('-')[0]!);
    if (!g || (g.kind === 'end' && !way.current?.shown.get().name)) return false;
    setText(''); setWrong(''); session.stop(); reading.stop();
    if (g.kind === 'end') { way.current?.end(); if (spoken) reading.read(ended(g.lang)); return true; }
    aloud.current = spoken ? g.lang : '';
    startGuide(); way.current?.to(g.names);
    return true;
  };
  /** Something said aloud: where to; while guided, who is there, taken and said back; else a question. */
  const say = (words: string, by: Heard | null = null) => {
    if (go(words, true)) return;
    const back = guide.current?.shown.get().on ? company.told(words, locale().split('-')[0]!, by) : null;
    if (back === null) { ask(words, { spoken: true }); return; }
    setText(''); setWrong(''); session.stop(); reading.read(back);
  };
  const saying = useRef(say); saying.current = say;
  /** The words said, and whose voice; null where they were a command. */
  const written = async (wav: Uint8Array): Promise<{ words: string; by: Heard | null } | null> => {
    const h = guided ? await node.heard(wav).catch(() => null) : null;
    if (h) company.heard(h);
    if (h?.command === 'stop' || h?.command === 'wait') { guide.current?.hold(true); return null; }
    if (h?.command === 'resume') { guide.current?.hold(false); return null; }
    if (h?.command === 'listen') return { words: '', by: h };      // the name alone
    return { words: h?.text || await node.transcribe(wav), by: h };      // not taken for a question there: written down as any
  };
  const { mic, toggle } = useMicrophone(r => {
    if (!r.heard) { missed('No speech was heard: tap Speak and say it again.'); return; }
    ear.tone('heard');
    setWriting(true);
    written(r.wav()).then(said => { if (said?.words) say(said.words, said.by); else if (said) missed('No speech was heard: tap Speak and say it again.'); },
      (e: Error) => missed('The question was not written down: ' + e.message)).finally(() => setWriting(false));
  }, missed, () => new Recording(undefined, undefined, ear.on ? TONE_S : 0), () => ear.tone('speak'));
  const speak = (unseen = false) => {
    if (unseen) {
      if (giving || writing) { car.tone('failed'); return; }
      if (mic === 'off') ear.begin();
    } else ear.end();
    if (mic === 'off') { session.stop(); void node.listening(); }       // the answer being read would be recorded
    setWrong('');
    void toggle();
  };
  const speaking = useRef(speak); speaking.current = speak;
  const busy = s.phase === 'searching' || s.phase === 'answering';
  const recording = useRef(false); recording.current = mic !== 'off' || writing || giving;
  const guiding = useMemo(() => new Guide({
    around: async (p, stop) => {
      const got = await node.places({ ...p, ...way.current?.ahead(p), lang: locale(), limit: GUIDE_PLACES }, stop);
      map.current?.took(p, got.places);
      return way.current?.sorted(got, p) ?? got;
    },
    tell: tale => session.tell(tale, locale().split('-')[0]!),
    stop: () => { reading.stop(); session.stop(); }, memory: company,
    // read where it is, not as last drawn: a locked screen is not drawn
    busy: () => atWork.current(),
  }), [node, session, reading, company]);
  atWork.current = () => recording.current || reading.speaking || ['searching', 'answering'].includes(session.shown.get().phase);
  guide.current = guiding;
  /** A voice is being given: nothing is read aloud over it, and a guide goes on afterwards. */
  const give = (on: boolean) => {
    setGiving(on);
    if (on) { reading.stop(); session.stop(); if (!guiding.shown.get().held) { guiding.hold(true); waits.current = guiding.shown.get().held; } }
    else if (waits.current) { waits.current = false; guiding.hold(false); }
  };
  const turning = useMemo(() => new Turns({
    sound: (text, lang, stop) => node.speak({ text, lang, context: '', reading: 't' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8), n: 0, last: true }, stop),
    say: sound => { void reading.over(sound); }, missed: () => car.tone('failed'),
  }), [node, reading]);
  const going = useMemo(() => new Way({
    // a question being recorded would have it in it: the map shows the turn
    turns: (all, passed, speed) => { if (choices.shown.get().turns && !guidance.shows && !recording.current) turning.at(all, passed, speed, locale().split('-')[0]!); },
    other: () => turning.clear(),
    route: (from, to, stop) => node.route(from, to, locale(), stop).catch((e: unknown) => { throw e instanceof Refused && e.status === 404 ? new Error('it is too old for this') : e; }),
    answered: a => {
      const lang = aloud.current;
      aloud.current = '';
      if (!lang || atWork.current()) return;          // the panel says it
      reading.read('unknown' in a ? unknown(a.unknown, lang) : 'why' in a ? a.why : wayTo(a.to, a.length_m, a.seconds, lang));
    },
  }), [node, reading, turning, choices]);
  way.current = going;
  useEffect(() => () => going.end(), [going]);
  const drawing = useMemo(() => new CarMap({
    around: (p, stop) => node.places({ ...p, lang: locale(), limit: GUIDE_PLACES }, stop),
    streets: (p, stop) => node.streets(p, stop),
    show: car.map, car: car.connected, guide: () => guiding.shown.get(), known: k => company.of(k) !== null,
    way: () => { const line = going.rest(); const { name, turn } = going.shown.get(); return line && { line, name, turn }; }, lang: locale().split('-')[0]!,
  }), [node, guiding, company, going]);
  map.current = drawing;
  useEffect(() => () => { guiding.set(false); drawing.gone(); }, [guiding, drawing]);
  useEffect(() => {
    const show = () => {
      const g = guiding.shown.get(), q = session.shown.get();
      if (g.on) car.show(g.held ? 'held' : 'telling', g.place?.name ?? 'Your guide', g.held ? 'On hold' : g.says || (g.place ? q.question.split(' · ').slice(1).join(' · ') : ''));
      else car.show('off', '', '');
    };
    show();
    const gone = [guiding.shown.watch(show), session.shown.watch(show), car.pressed(p => {
      if (p.command === 'ask') saying.current(p.question);
      else if (p.command === 'speak') speaking.current(true);
      else if (p.command === 'next') guiding.skip();
      else if (p.command === 'more') guiding.further();
      else guiding.hold(p.command === 'hold');
    })];
    return () => { gone.forEach(f => f()); car.show('off', '', ''); };
  }, [guiding, session]);
  const says = mic === 'connecting' ? 'The microphone is connecting (a car takes a few seconds)…' : mic === 'recording' ? 'Listening: speak now.' : writing ? 'Writing down what you said…' : PHASE[s.phase];

  return (
    <KeyboardAvoidingView style={{ flex: 1 }} behavior="padding">
      <ScrollView contentContainerStyle={S.scroll} keyboardShouldPersistTaps="handled">
        <View style={[S.row, { justifyContent: 'space-between' }]}><Text style={S.h1} accessibilityRole="header">{title}</Text><Button says="Disconnect" press={leave} /></View>
        {options && !giving && <ChoicesPanel choices={choices} offered={options} />}
        {!giving && <VoicesPanel voices={voices} hear={name => { if (!atWork.current() || voice.speaking) reading.read(name); }} />}
        <VoicePanel node={node} lang={locale().split('-')[0]!} guided={guided} others={others.map(o => o.name)} busy={give} />
        {!guided && !giving && <PlacePanel on={here} setOn={setHere} place={place} />}
        {!giving && <GuidePanel guide={guiding} way={going} choices={choices} company={company} start={startGuide} stop={() => { going.end(); guiding.set(false); drawing.gone(); setGuided(false); }} />}
        {guided && !!place.why && <Note wrong>{place.why}</Note>}
        {!!s.question && <Text style={[S.text, S.bold]}>{s.question}</Text>}
        {!!s.near && <Note>{s.near}</Note>}
        {!!s.searchedAs && <Note>Searched as: {s.searchedAs}</Note>}
        {!!s.asAsked && <Note>Searched {s.asAsked}.</Note>}
        {!!lost && !!s.question && <Note wrong>Asked without your position: {lost}</Note>}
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
      {!giving && <View style={S.bar}>
        <TextInput style={S.input} multiline accessibilityLabel="Your question" placeholder={session.follows ? 'Ask more about it' : 'Ask Louise'} placeholderTextColor="#7f909d" value={text} onChangeText={setText} />
        {options?.voice.input.available && !text.trim() && <Button says={mic === 'off' ? 'Speak' : 'Done'} kind={mic === 'recording' ? 'recording' : 'primary'} disabled={writing} press={() => speak()} />}
        {busy ? <Button says="Stop" press={() => session.stop()} /> : !!text.trim() && <Button says="Ask" kind="primary" press={() => (go(text, false) ? undefined : guided && company.told(text, locale().split('-')[0]!, null) !== null ? setText('') : ask(text))} />}
        {!busy && session.follows && !text.trim() && mic === 'off' && <Button says="New" label="Start a new conversation" press={() => { reading.stop(); session.forget(); }} />}
      </View>}
    </KeyboardAvoidingView>
  );
}
