import { useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, Alert, Linking, ScrollView, StatusBar, Text, TextInput } from 'react-native';
import { SafeAreaProvider, SafeAreaView } from 'react-native-safe-area-context';
import { AskScreen } from './AskScreen.tsx';
import { S } from './look.ts';
import { Node, Refused } from './node.ts';
import { nodeOf } from './pair.ts';
import { ask, keep, kept, type Kept } from './phone.ts';
import { Button, Note, Panel } from './ui.tsx';

const Pair = () => (
  <Panel title="Connect to your node">
    <Text style={S.text}>On this phone, open your node's web page, go to Connect and press “Open in the app”.</Text>
    <Note>The page tells the app where the node is: there is nothing to type here.</Note>
  </Panel>
);

function Key({ address, enter }: { address: string; enter: (token: string) => void }) {
  const [token, setToken] = useState('');
  return (
    <Panel title="Log in">
      <Note>Paste the token you were given for {address}. It is kept in this phone's keystore.</Note>
      <TextInput style={[S.input, { flex: 0 }]} accessibilityLabel="Token" secureTextEntry autoCapitalize="none" autoCorrect={false} value={token} onChangeText={setToken} onSubmitEditing={() => enter(token.trim())} />
      <Button says="Log in" kind="primary" disabled={!token.trim()} press={() => enter(token.trim())} />
    </Panel>
  );
}

/** Any page can open a `louise://` link: a phone that has a node is not moved to another unasked. */
const change = (from: string, to: string) => new Promise<boolean>(said => Alert.alert('Connect to another node?', `This phone is connected to ${from}. The link leads to ${to}.`,
  [{ text: 'Stay', style: 'cancel', onPress: () => said(false) }, { text: 'Change', onPress: () => said(true) }], { onDismiss: () => said(false) }));

type State = { at: 'starting' | 'asking' } | { at: 'pair' } | { at: 'key'; address: string; wrong?: string } | { at: 'in'; k: Kept; title: string; me: string | null } | { at: 'away'; k: Kept; why: string };

export function App() {
  const [state, setState] = useState<State>({ at: 'starting' });
  const enter = async (k: Kept) => {
    setState({ at: 'asking' });
    try {
      const me = await new Node(k.address, k.token, ask).me();
      if (me.login_required) { setState({ at: 'key', address: k.address, ...(k.token ? { wrong: 'This token is unknown, revoked or expired.' } : {}) }); return; }
      await keep(k);
      setState({ at: 'in', k, title: me.title, me: me.name });
    } catch (e) {
      if (e instanceof Refused && e.status === 401) setState({ at: 'key', address: k.address, wrong: 'This token is unknown, revoked or expired.' });
      else setState({ at: 'away', k, why: e instanceof Error ? e.message : String(e) });
    }
  };
  useEffect(() => {
    const open = async (link: string | null | undefined) => {
      const address = nodeOf(link ?? null), had = await kept();
      // the key goes to the node it was given for, and to no other a link names
      if (address && had?.address !== address && (!had || await change(had.address, address))) await enter({ address, token: '' });
      else if (had) await enter(had);
      else setState({ at: 'pair' });
    };
    void Linking.getInitialURL().then(open);
    const s = Linking.addEventListener('url', e => { if (nodeOf(e.url)) void open(e.url); });
    return () => s.remove();
  }, []);
  const leave = () => { void keep(null).then(() => setState({ at: 'pair' })); };
  const k = state.at === 'in' ? state.k : null;
  const node = useMemo(() => (k ? new Node(k.address, k.token, ask) : null), [k]);
  return (
    <SafeAreaProvider>
      <StatusBar barStyle="light-content" />
      <SafeAreaView style={S.page}>
        {state.at === 'in' && node ? <AskScreen key={state.k.address} node={node} title={state.title} me={state.me} leave={leave} /> : (
          <ScrollView contentContainerStyle={S.scroll} keyboardShouldPersistTaps="handled">
            <Text style={S.h1} accessibilityRole="header">Louise</Text>
            {(state.at === 'starting' || state.at === 'asking') && <ActivityIndicator accessibilityLabel="Connecting to the node" />}
            {state.at === 'pair' && <Pair />}
            {state.at === 'key' && <><Key address={state.address} enter={token => void enter({ address: state.address, token })} />{state.wrong && <Note wrong>{state.wrong}</Note>}</>}
            {state.at === 'away' && <Panel title="The node does not answer">
              <Note>{state.k.address}: {state.why}. Is this phone on the node's network?</Note>
              <Button says="Try again" kind="primary" press={() => void enter(state.k)} />
              <Button says="Connect to another node" press={leave} />
            </Panel>}
          </ScrollView>)}
      </SafeAreaView>
    </SafeAreaProvider>
  );
}
