import { StyleSheet } from 'react-native';

/** Slate, the web interface's own colours (app/static/admin.css). */
export const C = { ink: '#0e141b', panel: '#151d26', panel2: '#1a2530', line: '#2a3947', ivory: '#dbe4ea', soft: '#b9c8d2', muted: '#7f909d', accent: '#43bfb4', violet: '#9d8cff', err: '#e06c5a' };
export const S = StyleSheet.create({
  page: { flex: 1, backgroundColor: C.ink },
  scroll: { padding: 14, gap: 12 },
  panel: { backgroundColor: C.panel, borderColor: C.line, borderWidth: 1, borderRadius: 6, padding: 14, gap: 6 },
  text: { color: C.ivory, fontSize: 16, lineHeight: 24 },
  note: { color: C.muted, fontSize: 13, lineHeight: 19 },
  title: { color: C.accent, fontSize: 16, fontWeight: 'bold' },
  h1: { color: C.ivory, fontSize: 20, fontWeight: 'bold' },
  bold: { fontWeight: 'bold' },
  italic: { fontStyle: 'italic' },
  link: { color: C.violet, textDecorationLine: 'underline' },
  code: { fontFamily: 'monospace', color: C.accent, fontSize: 14 },
  wrong: { color: C.err },
  row: { flexDirection: 'row', gap: 10, alignItems: 'center', flexWrap: 'wrap' },
  input: { flex: 1, minHeight: 48, maxHeight: 140, color: C.ivory, fontSize: 16, backgroundColor: C.ink, borderColor: C.line, borderWidth: 1, borderRadius: 6, paddingHorizontal: 12, paddingVertical: 10 },
  button: { minHeight: 48, minWidth: 48, justifyContent: 'center', alignItems: 'center', paddingHorizontal: 16, borderRadius: 6, borderWidth: 1, borderColor: C.line, backgroundColor: C.panel2 },
  primary: { borderColor: C.accent },
  recording: { backgroundColor: C.err, borderColor: C.err },
  off: { opacity: 0.45 },
  bar: { flexDirection: 'row', gap: 8, alignItems: 'flex-end', padding: 10, borderTopWidth: 1, borderTopColor: C.line, backgroundColor: C.panel },
});
