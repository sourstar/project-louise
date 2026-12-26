import { useState } from 'react';
import { Pick } from './ChoicesPanel.tsx';
import { useStore } from './store.ts';
import { Button, Note, Panel } from './ui.tsx';
import type { Voices } from './voices.ts';

const OWN = 'Louise’s own choice';
/** The voice that reads aloud, behind one line that names it; with one voice alone there is nothing to choose. */
export function VoicesPanel({ voices, hear }: { voices: Voices; hear: (name: string) => void }) {
  const { list, now, failed } = useStore(voices.shown), [open, setOpen] = useState(false);
  if (list.length < 2) return null;
  const name = list.find(v => v.voice === now)?.name ?? OWN;
  if (!open) return <Button says={`Voice: ${name}`} label={`The voice that reads aloud: ${name}. Change it`} press={() => setOpen(true)} />;
  return (
    <Panel title="The voice that reads aloud">
      <Pick title="Tap one to hear it say its name" value={now} of={[[null, OWN], ...list.map(v => [v.voice, v.name] as [string, string])]}
            pick={v => { void voices.choose(v).then(kept => { const n = list.find(l => l.voice === v)?.name; if (kept && n) hear(n); }); }} />
      {!!failed && <Note wrong>{failed}</Note>}
      <Button says="Close" kind="primary" press={() => setOpen(false)} />
    </Panel>
  );
}
