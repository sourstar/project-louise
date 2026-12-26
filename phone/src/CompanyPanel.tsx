import { useState } from 'react';
import { Text, TextInput, View } from 'react-native';
import type { Company } from './company.ts';
import { S } from './look.ts';
import { useStore } from './store.ts';
import { Button, Note } from './ui.tsx';

/** Who is listening beside the reader: said here, or known by their voice. */
export function CompanyPanel({ company }: { company: Company }) {
  const { others, unknown } = useStore(company.shown), [name, setName] = useState('');
  const add = () => { company.say(name); setName(''); };
  return (
    <View style={{ gap: 6 }}>
      <Text style={S.text}>{others.length ? `With you: ${others.map(o => o.name).join(', ')}` : 'Only you are listening.'}</Text>
      {others.length > 0 && <View style={S.row}>{others.map(o => <Button key={o.name} says={`${o.name} left`} press={() => company.gone(o.name)} />)}</View>}
      {unknown && <Note>That was a voice Louise does not know. Is somebody with you?</Note>}
      <Note>Or tap Speak and say it: “It's me and Heike”, “Uschi got out”.</Note>
      <View style={S.row}>
        <TextInput style={S.input} accessibilityLabel="Who is with you" placeholder="Who is with you?" placeholderTextColor="#7f909d" value={name} maxLength={40} onChangeText={setName} onSubmitEditing={add} />
        <Button says="Add" disabled={!name.trim()} press={add} />
      </View>
    </View>
  );
}
