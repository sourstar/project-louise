import { Text, View } from 'react-native';
import type { Company } from './company.ts';
import { CompanyPanel } from './CompanyPanel.tsx';
import type { Guide } from './guide.ts';
import { S } from './look.ts';
import { useStore } from './store.ts';
import { Button, Note, Panel } from './ui.tsx';

export function GuidePanel({ guide, company, start, stop }: { guide: Guide; company: Company; start: () => void; stop: () => void }) {
  const g = useStore(guide.shown), { told } = useStore(company.shown);
  if (!g.on) return (
    <View style={{ gap: 6 }}>
      <Button says="Guide me" press={start} />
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
      <CompanyPanel company={company} />
      <Note>It tells of the places around you as you move, with the screen locked too: Android shows a notification while it follows you. Ask at any time; it goes on afterwards. On the locked screen, press Ask in Louise’s notification and speak after the tone: anyone holding the phone can, until you end the guide. In the car, Android Auto shows it among the media apps. Where you are goes to your node, and nobody else.</Note>
    </Panel>
  );
}
