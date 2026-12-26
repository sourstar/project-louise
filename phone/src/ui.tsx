import type { ReactNode } from 'react';
import { Pressable, Text, View } from 'react-native';
import { S } from './look.ts';

/** Never smaller than a finger: 48 points, Android's own rule. */
export const Button = ({ says, press, label, kind, disabled }: { says: string; press: () => void; label?: string; kind?: 'primary' | 'recording'; disabled?: boolean }) => (
  <Pressable accessibilityRole="button" accessibilityLabel={label ?? says} accessibilityState={{ disabled: !!disabled }} disabled={disabled} onPress={press}
             style={({ pressed }) => [S.button, kind && S[kind], (disabled || pressed) && S.off]}><Text style={S.text}>{says}</Text></Pressable>
);
export const Panel = ({ title, children }: { title?: string; children: ReactNode }) =>
  <View style={S.panel}>{title && <Text style={S.title} accessibilityRole="header">{title}</Text>}{children}</View>;
export const Note = ({ children, wrong }: { children: ReactNode; wrong?: boolean }) => <Text style={[S.note, wrong && S.wrong]}>{children}</Text>;
