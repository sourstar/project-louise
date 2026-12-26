import { useState } from 'react';
import { Text, View } from 'react-native';
import type { Guide } from './guide.ts';
import { S } from './look.ts';
import { useStore } from './store.ts';
import type { ToldFile } from './told.ts';
import { Button, Note, Panel } from './ui.tsx';

export function GuidePanel({ guide, told, start, stop }: { guide: Guide; told: ToldFile; start: () => void; stop: () => void }) {
  const g = useStore(guide.shown), [, again] = useState(0);
  if (!g.on) return (
    <View style={{ gap: 6 }}>
      <Button says="Guide me" press={start} />
      {told.count > 0 && <Button says={`Forget what I was told (${told.count})`} label="Forget the places I was told of" press={() => { told.forget(); again(n => n + 1); }} />}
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
      <Note>It tells of the places around you as you move, with the screen locked too: Android shows a notification while it follows you. Ask at any time; it goes on afterwards. In the car, Android Auto shows it among the media apps. Where you are goes to your node, and nobody else.</Note>
    </Panel>
  );
}
