import { useState } from 'react';
import { Linking, Text, TextInput, View } from 'react-native';
import type { Company } from './company.ts';
import { CompanyPanel } from './CompanyPanel.tsx';
import type { Guide } from './guide.ts';
import { S } from './look.ts';
import { useStore } from './store.ts';
import { Button, Note, Panel } from './ui.tsx';
import { guidance } from './car.ts';
import type { Choices } from './choices.ts';
import { far } from './goal.ts';
import { inMaps } from './guidance.ts';
import { said } from './turns.ts';
import type { Place, Way } from './way.ts';

const lang = () => Intl.DateTimeFormat().resolvedOptions().locale.split('-')[0]!;
const called = (p: Place) => [p.name, ...p.inside.filter(i => i !== p.name).slice(0, 2)].join(', ');

/** Where the reader goes, by its name; which of the places of that name; what is left of the way. */
function WayPanel({ way, choices, start }: { way: Way; choices: Choices; start: () => void }) {
  const w = useStore(way.shown), { turns } = useStore(choices.shown), [name, setName] = useState('');
  const go = () => { const n = name.trim(); if (n) { setName(''); start(); way.to([n]); } };
  const [none, setNone] = useState(false);
  // Louise goes along: the stories of the way are hers, the turns the other's
  const maps = () => {
    const to = w.to ?? (w.name || name.trim());
    if (!to) return;
    setNone(false);
    if (!w.name) go();
    Linking.openURL(inMaps(to)).then(() => guidance.given(), () => setNone(true));
  };
  const other = <Button says="Go with Google Maps" label="Open Google Maps with this destination. Google learns where you are going" press={maps} />;
  return (
    <View style={{ gap: 6 }}>
      {!!w.name && <Text style={S.text}>To {w.to ? called(w.to) : w.name}{w.found && `: ${far(w.left_m, w.left_s, lang())}, without traffic`}</Text>}
      {!!w.turn && <Text style={S.title}>{said(w.turn, Math.max(50, w.turn.in_m), lang())}</Text>}
      {!!w.says && <View accessibilityLiveRegion="polite"><Note>{w.says}</Note></View>}
      {w.others.map(o => <Button key={o.key} says={`Rather ${called(o)}`} label={`Go to ${called(o)} instead`} press={() => { start(); way.to(o); }} />)}
      {w.name ? <View style={S.row}>
          <Button says={turns ? 'Turns: said aloud' : 'Turns: silent'} label={turns ? 'The turns are said aloud. Silence them' : 'The turns are silent. Say them aloud'} press={() => choices.choose({ turns: !turns })} />
          {other}
          <Button says="End the route" press={() => way.end()} />
        </View> :
        <View style={S.row}>
          <TextInput style={S.input} accessibilityLabel="Where to" placeholder="Where to? A town, a sight" placeholderTextColor="#7f909d" value={name} onChangeText={setName} onSubmitEditing={go} returnKeyType="go" />
          {!!name.trim() && <Button says="Go" label="Find the way there" kind="primary" press={go} />}
          {!!name.trim() && other}
        </View>}
      {none && <View accessibilityLiveRegion="polite"><Note>Google Maps did not open. Is it on this phone?</Note></View>}
      {!!w.name && <Note>The way is drawn on the map in the car, and the guide tells of what lies along it. The turns know nothing of traffic, closures or lanes: the signs and the road come first.</Note>}
    </View>
  );
}

export function GuidePanel({ guide, way, choices, company, start, stop }: { guide: Guide; way: Way; choices: Choices; company: Company; start: () => void; stop: () => void }) {
  const g = useStore(guide.shown), { told } = useStore(company.shown);
  if (!g.on) return (
    <View style={{ gap: 6 }}>
      <Button says="Guide me" press={start} />
      <WayPanel way={way} choices={choices} start={start} />
      {told > 0 && <Button says={`Forget what was told (${told})`} label="Forget who listened and the places told of" press={() => company.forget()} />}
    </View>
  );
  return (
    <Panel title="Your guide">
      {!!g.place && <Text style={S.text}>{g.place.name}</Text>}
      {!!g.says && <View accessibilityLiveRegion="polite"><Note>{g.says}</Note></View>}
      {g.held && <Note>On hold.</Note>}
      <View style={S.row}>
        <Button says={g.held ? 'Go on' : 'Pause'} press={() => guide.hold(!g.held)} />
        <Button says="More" label="Tell me more of this place" disabled={!g.place} press={() => guide.further()} />
        <Button says="Next" label="On to the next place" press={() => guide.skip()} />
        <Button says="End the guide" press={stop} />
      </View>
      <WayPanel way={way} choices={choices} start={start} />
      <CompanyPanel company={company} />
      <Note>It tells of the places around you as you move, with the screen locked too: Android shows a notification while it follows you. Ask at any time; it goes on afterwards. On the locked screen, press Ask in Louise’s notification and speak after the tone: anyone holding the phone can, until you end the guide. In the car, Android Auto shows it among the media apps. Where you are goes to your node, and nobody else.</Note>
    </Panel>
  );
}
