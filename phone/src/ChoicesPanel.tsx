import { useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import type { Options } from '../../gui/src/types';
import type { Choices } from './choices.ts';
import { S } from './look.ts';
import { useStore } from './store.ts';
import { Button, Note, Panel } from './ui.tsx';

const Chip = ({ says, on, press, role }: { says: string; on: boolean; press: () => void; role: 'checkbox' | 'radio' }) => (
  <Pressable accessibilityRole={role} accessibilityState={{ checked: on }} accessibilityLabel={says} onPress={press} style={[S.button, on && S.primary]}>
    <Text style={S.text}>{on ? '✓ ' : ''}{says}</Text></Pressable>
);
export function Pick<T extends string | number | null>({ title, value, of, pick }: { title: string; value: T; of: [T, string][]; pick: (v: T) => void }) {
  return (
    <View accessibilityRole="radiogroup" accessibilityLabel={title} style={{ gap: 6 }}>
      <Note>{title}</Note>
      <View style={S.row}>{of.map(([v, says]) => <Chip key={String(v)} role="radio" says={says} on={v === value} press={() => pick(v)} />)}</View>
    </View>
  );
}
/** A few round numbers, the node's own and the one chosen: no more than the node allows. */
const counts = (some: number[], l: { default: number; max: number }, now: number): [number, string][] =>
  [...new Set([...some, l.default, now])].filter(n => n <= l.max).sort((a, b) => a - b).map(n => [n, String(n)]);

/** The web Ask page's choices, behind one line that says them. */
export function ChoicesPanel({ choices, offered }: { choices: Choices; offered: Options }) {
  const p = useStore(choices.shown), [open, setOpen] = useState(false), [more, setMore] = useState(false);
  if (!open) return <Button says={choices.says()} label={`What is searched: ${choices.says()}. Change it`} press={() => setOpen(true)} />;
  return (
    <Panel title="What is searched">
      <Note>Collections</Note>
      <View style={S.row}>{offered.collections.map(c => <Chip key={c.name} role="checkbox" says={c.label} on={!p.off.includes(c.name)} press={() => choices.flip('off', c.name)} />)}</View>
      {p.off.length > 0 && <Button says="All collections" press={() => choices.choose({ off: [] })} />}
      {offered.annotations.length > 0 && <>
        <Note>Annotations consulted</Note>
        <View style={S.row}>{offered.annotations.map(a => <Chip key={a.name} role="checkbox" says={a.label} on={!p.annotationsOff.includes(a.name)} press={() => choices.flip('annotationsOff', a.name)} />)}</View>
      </>}
      <Pick title="What a typed question gives (one said aloud is always answered)" value={p.how} of={[['summary', 'Search + AI summary'], ['search', 'Search only']]} pick={how => choices.choose({ how })} />
      <Pick title="Quality, or quicker" value={p.speed ? 'speed' : 'quality'} of={[['quality', 'Quality'], ['speed', 'Speed']]} pick={v => choices.choose({ speed: v === 'speed' })} />
      {offered.image_search && <Pick title="Search in" value={p.searchIn} of={[['text', 'Text'], ['images', 'Images'], ['both', 'Both']]} pick={searchIn => choices.choose({ searchIn })} />}
      {!more ? <Button says="More settings" press={() => setMore(true)} /> : <>
        <Pick title="The answer's language" value={p.lang} of={[[null, 'as the question'], ...offered.result_languages.map(l => [l.code, l.name] as [string, string])]} pick={lang => choices.choose({ lang })} />
        <Pick title="Languages searched" value={p.languages} of={[['main', 'main only'], ['extended', 'extended main'], ['all', 'all']]} pick={languages => choices.choose({ languages })} />
        <Pick title="Results shown" value={p.limit} of={counts([5, 10, 20, 50], offered.limits.results, p.limit)} pick={limit => choices.choose({ limit })} />
        <Pick title="Reranked from" value={p.depth} of={counts([25, 50, 100, 200], offered.limits.rerank_depth, p.depth)} pick={depth => choices.choose({ depth })} />
        <Pick title="Which searches" value={p.mode} of={[['hybrid', 'hybrid'], ['fts', 'lexical only'], ['dense', 'dense only'], ['catalog', 'catalog only']]} pick={mode => choices.choose({ mode })} />
      </>}
      <Button says="Close" kind="primary" press={() => setOpen(false)} />
      <Note>The guide tells from these collections too.</Note>
    </Panel>
  );
}
