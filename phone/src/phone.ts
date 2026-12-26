/** What the phone itself gives: the key kept, the microphone, the loudspeaker, the place. */
import { createAudioPlayer, requestRecordingPermissionsAsync, setAudioModeAsync, useAudioStream } from 'expo-audio';
import { fetch } from 'expo/fetch';
import { File, Paths } from 'expo-file-system';
import * as Location from 'expo-location';
import * as SecureStore from 'expo-secure-store';
import { useEffect, useRef, useState } from 'react';
import { AppState } from 'react-native';
import type { Fetch } from './node.ts';
import { heading, type Heading, type Position } from './place.ts';
import type { Play } from './reading.ts';
import { RATE, Recording } from './recording.ts';

/** Expo's fetch: React Native's own gives a body only once it has ended. */
export const ask: Fetch = (url, init) => fetch(url, init);

// ---- the node and the key: in Android's keystore, never in a file or a log ------
export interface Kept { address: string; token: string }
export async function kept(): Promise<Kept | null> {
  try { return JSON.parse(await SecureStore.getItemAsync('node') ?? 'null') as Kept | null; } catch { return null; }
}
export const keep = (k: Kept | null) => (k ? SecureStore.setItemAsync('node', JSON.stringify(k)) : SecureStore.deleteItemAsync('node'));

// ---- the loudspeaker ---------------------------------------------------------------
let count = 0;
export const play: Play = async (sound, stop) => {
  const file = new File(Paths.cache, `said-${++count % 8}.wav`);     // the player takes a file: the last eight, written over
  file.create({ overwrite: true });
  file.write(new Uint8Array(sound));
  await setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true, interruptionMode: 'duckOthers' });
  if (stop.aborted) return;
  const player = createAudioPlayer({ uri: file.uri });
  try {
    await new Promise<void>((done, fail) => {
      stop.addEventListener('abort', () => done());
      player.addListener('playbackStatusUpdate', s => {
        if (s.didJustFinish) done();
        else if (s.error) fail(new Error(typeof s.error === 'string' ? s.error : 'the phone could not play it'));
      });
      player.play();
    });
  } finally { player.remove(); }
};

// ---- the microphone ------------------------------------------------------------------
export type Mic = 'off' | 'connecting' | 'recording';
/** Tapped, it records one question and gives it to `done`; tapped again, it ends there. */
export function useMicrophone(done: (r: Recording) => void, failed: (why: string) => void): { mic: Mic; toggle: () => Promise<void> } {
  const [mic, setMic] = useState<Mic>('off');
  const now = useRef<Recording | null>(null), busy = useRef(false);
  const end = () => {
    const r = now.current;
    now.current = null; setMic('off');
    stream.stop();
    if (r) done(r);
  };
  const latest = useRef(end); latest.current = end;
  const { stream } = useAudioStream({ sampleRate: RATE, channels: 1, encoding: 'int16', onBuffer: b => {
    const r = now.current;
    if (!r) return;
    const over = r.add(b.data, b.sampleRate, b.channels);
    if (r.awake) setMic('recording');
    if (over) latest.current();
  } });
  const toggle = async () => {
    if (busy.current) return;
    if (now.current) { end(); return; }
    busy.current = true;
    try {
      const given = await requestRecordingPermissionsAsync();
      if (!given.granted) { failed('The microphone is not allowed: allow it for Louise in the phone\'s settings.'); return; }
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
      now.current = new Recording(); setMic('connecting');
      await stream.start();
    } catch (e) {
      now.current = null; setMic('off');
      failed('The microphone did not open: ' + (e instanceof Error ? e.message : String(e)));
    } finally { busy.current = false; }
  };
  return { mic, toggle };
}

// ---- the place: GPS and compass -----------------------------------------------------------
export interface Place { position: Position | null; heading: Heading | null; why: string }
const NOWHERE: Place = { position: null, heading: null, why: '' };
/** Followed while `on` and the app is in front; nothing of it leaves the phone. */
export function usePlace(on: boolean): Place {
  const [place, setPlace] = useState(NOWHERE), [front, setFront] = useState(AppState.currentState !== 'background');
  useEffect(() => { const s = AppState.addEventListener('change', to => setFront(to === 'active')); return () => s.remove(); }, []);
  useEffect(() => {
    if (!on) { setPlace(NOWHERE); return; }
    if (!front) return;
    let gone = false;
    const held: Location.LocationSubscription[] = [];
    const hold = (s: Location.LocationSubscription) => { if (gone) s.remove(); else held.push(s); };
    const say = (patch: Partial<Place>) => { if (!gone) setPlace(p => ({ ...p, ...patch })); };
    void (async () => {
      try {
        // the compass needs no permission; true north does, so the position is asked first
        const given = await Location.requestForegroundPermissionsAsync();
        if (!given.granted) say({ why: 'The position is not allowed: allow it for Louise in the phone\'s settings. The compass still works.' });
        else if (!await Location.hasServicesEnabledAsync()) say({ why: 'The phone\'s location is off: turn it on to see the position.' });
        else {
          say({ why: '' });
          const seen = (l: Location.LocationObject) => say({ why: '', position: { latitude: l.coords.latitude, longitude: l.coords.longitude, accuracy: l.coords.accuracy,
            altitude: l.coords.altitude, speed: l.coords.speed, at: l.timestamp } });
          hold(await Location.watchPositionAsync({ accuracy: Location.Accuracy.High, timeInterval: 2000, distanceInterval: 0 }, seen, why => say({ why })));
        }
      } catch (e) { say({ why: 'The position could not be read: ' + (e instanceof Error ? e.message : String(e)) }); }
      try { hold(await Location.watchHeadingAsync(h => say({ heading: heading(h) }))); } catch { /* a phone without a compass */ }
    })();
    return () => { gone = true; held.forEach(s => s.remove()); };
  }, [on, front]);
  return place;
}
