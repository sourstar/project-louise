import { useEffect, useState } from 'react';
import { Text, View } from 'react-native';
import { C, S } from './look.ts';
import type { Place } from './phone.ts';
import { about, direction, reliable, where } from './place.ts';
import { Button, Note, Panel } from './ui.tsx';

/** The needle points to the north, as a compass's does. */
const Needle = ({ degrees }: { degrees: number }) => (
  <View style={{ width: 56, height: 56, borderRadius: 28, borderWidth: 1, borderColor: C.line, alignItems: 'center', transform: [{ rotate: `${-degrees}deg` }] }} accessible={false}>
    <Text style={{ color: C.err, fontSize: 12, lineHeight: 16 }}>N</Text>
    <View style={{ width: 3, height: 14, backgroundColor: C.err }} /><View style={{ width: 3, height: 14, backgroundColor: C.muted }} />
  </View>
);

export function PlacePanel({ on, setOn, place: { position, heading, why } }: { on: boolean; setOn: (on: boolean) => void; place: Place }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { if (!on) return; const t = setInterval(() => setNow(Date.now()), 5000); return () => clearInterval(t); }, [on]);
  if (!on) return <Button says="Use where I am" press={() => { setNow(Date.now()); setOn(true); }} />;
  return (
    <Panel title="Where you are">
      <Text style={S.text} selectable>{position ? where(position) : why ? 'no position' : 'looking for the satellites…'}</Text>
      {position && <Note>{about(position, now)}</Note>}
      {!!why && <Note wrong>{why}</Note>}
      <View style={S.row}>
        {heading && <Needle degrees={heading.degrees} />}
        <View style={{ flex: 1 }}><Text style={S.text}>{heading ? direction(heading) : 'no compass reading'}</Text>{heading && <Note>{reliable(heading)}</Note>}</View>
        <Button says="Stop" press={() => setOn(false)} />
      </View>
      <Note>Ask “what happened here?” or “what is that on the right?”. While this is open, each question tells your node where you are, and nobody else.</Note>
    </Panel>
  );
}
