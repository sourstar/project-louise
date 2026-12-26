import { createContext, memo, useContext, type ReactNode } from 'react';
import { Linking, ScrollView, Text, View } from 'react-native';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import { S } from './look.ts';

/** The answer's Markdown, drawn with the phone's own views by the same
 *  react-markdown as the web interface; what it does not name is its words alone. */
const P = ({ children }: { children?: ReactNode }) => <Text style={[S.text, { marginBottom: 8 }]}>{children}</Text>;
const H = ({ children }: { children?: ReactNode }) => <Text style={[S.title, { marginVertical: 6 }]} accessibilityRole="header">{children}</Text>;
/** Between blocks the parser leaves its line ends, which only a Text may hold. */
const blocks = (children: ReactNode): ReactNode => (Array.isArray(children) ? children.filter(c => c !== '\n') : children);
const Mark = createContext('•');
const Item = ({ children }: { children?: ReactNode }) => {
  // a tight item is words, a loose one is paragraphs
  const all = [blocks(children)].flat(), words = all.every(c => typeof c === 'string' || INLINE.has((c as { type?: unknown } | null)?.type));
  return <View style={{ flexDirection: 'row', gap: 8, marginBottom: 4 }}><Text style={S.text}>{useContext(Mark)}</Text><View style={{ flex: 1 }}>{words ? <Text style={S.text}>{all}</Text> : all.map((c, i) => (typeof c === 'string' ? <Text key={i} style={S.text}>{c}</Text> : c))}</View></View>;
};
const Strong = ({ children }: { children?: ReactNode }) => <Text style={S.bold}>{children}</Text>;
const Em = ({ children }: { children?: ReactNode }) => <Text style={S.italic}>{children}</Text>;
const Del = ({ children }: { children?: ReactNode }) => <Text style={{ textDecorationLine: 'line-through' }}>{children}</Text>;
const Code = ({ children }: { children?: ReactNode }) => <Text style={S.code}>{children}</Text>;
const Link = ({ href, children }: { href?: string; children?: ReactNode }) =>
  (/^(https?:|mailto:)/.test(href ?? '') ? <Text style={S.link} accessibilityRole="link" onPress={() => void Linking.openURL(href!)}>{children}</Text> : <Text>{children}</Text>);
const Break = () => <Text>{'\n'}</Text>;
const INLINE = new Set<unknown>([Strong, Em, Del, Code, Link, Break]);
const Box = ({ children }: { children?: ReactNode }) => <View style={{ marginBottom: 6 }}>{blocks(children)}</View>;
const Numbered = ({ start, children }: { start?: number; children?: ReactNode }) => (
  <View style={{ marginBottom: 6 }}>{[blocks(children)].flat().map((c, i) => <Mark.Provider key={i} value={`${(start ?? 1) + i}.`}>{c}</Mark.Provider>)}</View>
);
const Bullets = ({ children }: { children?: ReactNode }) => <Mark.Provider value="•"><Box>{children}</Box></Mark.Provider>;
const Cell = ({ children }: { children?: ReactNode }) => <Text style={[S.text, { width: 150, paddingRight: 8 }]}>{children}</Text>;

const components: Components = {
  p: P, h1: H, h2: H, h3: H, h4: H, h5: H, h6: H, ul: Bullets, ol: Numbered, li: Item, strong: Strong, em: Em, del: Del, code: Code, a: Link, br: Break,
  pre: ({ children }) => <ScrollView horizontal style={{ marginBottom: 8 }}><Text style={S.code}>{children}</Text></ScrollView>,
  blockquote: ({ children }) => <View style={{ borderLeftWidth: 3, borderLeftColor: '#43bfb4', paddingLeft: 10 }}>{blocks(children)}</View>,
  hr: () => <View style={{ height: 1, backgroundColor: '#2a3947', marginVertical: 8 }} />,
  img: ({ alt }) => <Text>{alt}</Text>,
  table: ({ children }) => <ScrollView horizontal style={{ marginBottom: 8 }}><View>{blocks(children)}</View></ScrollView>,
  thead: ({ children }) => <View>{blocks(children)}</View>, tbody: ({ children }) => <View>{blocks(children)}</View>,
  tr: ({ children }) => <View style={{ flexDirection: 'row' }}>{blocks(children)}</View>, th: Cell, td: Cell,
};
/** "[1]: …" at a line's start is a source the model lists, not a link's definition. */
const listed = (text: string) => text.replace(/^(\s{0,3})\[(\d+)\]:/gm, '$1\\[$2]:');
export const Markdown = memo(({ text }: { text: string }) =>
  <View><ReactMarkdown remarkPlugins={[[remarkGfm, { singleTilde: false }], remarkBreaks]} components={components}>{listed(text)}</ReactMarkdown></View>);
