/** What the phone itself gives: the key kept, the microphone, the loudspeaker, the place. */
import { createAudioPlayer, getRecordingPermissionsAsync, requestRecordingPermissionsAsync, setAudioModeAsync, useAudioStream } from 'expo-audio';
import { fetch } from 'expo/fetch';
import { File, Paths } from 'expo-file-system';
import * as Location from 'expo-location';
import * as SecureStore from 'expo-secure-store';
import * as Tasks from 'expo-task-manager';
import { useEffect, useRef, useState } from 'react';
import { AppState, PermissionsAndroid } from 'react-native';
import { car, guidance } from './car.ts';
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
let guiding = false;                 // the guide is on: it is heard with the screen locked too
export const play: Play = guidance.yields(async (sound, stop) => {
  const file = new File(Paths.cache, `said-${++count % 8}.wav`);     // the player takes a file: the last eight, written over
  file.create({ overwrite: true });
  file.write(new Uint8Array(sound));
  await setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true, interruptionMode: 'duckOthers', shouldPlayInBackground: guiding });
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
});

// ---- the microphone ------------------------------------------------------------------
export type Mic = 'off' | 'connecting' | 'recording';
/** Tapped, it records one question and gives it to `done`; tapped again, it ends there. */
export function useMicrophone(done: (r: Recording) => void, failed: (why: string) => void, make = () => new Recording(), open = () => {}): { mic: Mic; toggle: () => Promise<void> } {
  const [mic, setMic] = useState<Mic>('off');
  const now = useRef<Recording | null>(null), busy = useRef(false), awake = useRef(false);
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
    if (r.awake && !awake.current) { awake.current = true; setMic('recording'); open(); }
    if (over) latest.current();
  } });
  const toggle = async () => {
    if (busy.current) return;
    if (now.current) { end(); return; }
    busy.current = true;
    try {
      const given = await getRecordingPermissionsAsync().then(g => (g.granted ? g : requestRecordingPermissionsAsync()));
      if (!given.granted) { failed('The microphone is not allowed: allow it for Louise in the phone\'s settings.'); return; }
      await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true, shouldPlayInBackground: guiding });
      now.current = make(); awake.current = false; setMic('connecting');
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
const seen = (l: Location.LocationObject): Position => ({ latitude: l.coords.latitude, longitude: l.coords.longitude, accuracy: l.coords.accuracy,
  altitude: l.coords.altitude, speed: l.coords.speed, course: l.coords.heading, at: l.timestamp });

// WITH THE SCREEN LOCKED Android gives an app its positions only under a foreground service, which
// shows a notification for as long as it runs; begun by the reader, it needs no "all the time"
// permission. The task is defined where the app starts, as expo-task-manager asks.
const GUIDE = 'guide';
let followed: ((l: Location.LocationObject) => void) | null = null;
Tasks.defineTask<{ locations: Location.LocationObject[] }>(GUIDE, async ({ data }) => {
  if (followed) data?.locations.forEach(followed);
  else await Location.stopLocationUpdatesAsync(GUIDE);       // left by an app that was ended
});

const NOWHERE: Place = { position: null, heading: null, why: '' };
/** Followed while `on` and the app is in front; while `guided`, with the screen locked too, each position given to it.
 *  `hears`: then a question may be asked on the locked screen too. */
export function usePlace(on: boolean, guided: ((p: Position, h: Heading | null) => void) | null = null, hears = false): Place {
  const [place, setPlace] = useState(NOWHERE), [front, setFront] = useState(AppState.currentState !== 'background');
  useEffect(() => { const s = AppState.addEventListener('change', to => setFront(to === 'active')); return () => s.remove(); }, []);
  const tell = useRef(guided), ears = useRef(hears); tell.current = guided; ears.current = hears;
  const locked = !!guided, runs = on && (front || locked);
  useEffect(() => {
    if (!on) { setPlace(NOWHERE); return; }
    if (!runs) return;
    let compass: Heading | null = null;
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
          const at = (l: Location.LocationObject) => { if (gone) return; const position = seen(l); say({ why: '', position }); tell.current?.(position, compass); };
          const often = { accuracy: Location.Accuracy.High, timeInterval: 2000, distanceInterval: 0 };
          if (!locked) hold(await Location.watchPositionAsync(often, at, why => say({ why })));
          else {
            // refused, the guide goes on and its notification is not seen
            await PermissionsAndroid.request('android.permission.POST_NOTIFICATIONS').catch(() => {});
            if (gone) return;
            followed = at; guiding = true;
            await Location.startLocationUpdatesAsync(GUIDE, { ...often, foregroundService: { notificationTitle: 'Louise is your guide',
              notificationBody: 'It follows where you are to tell of the places around you. Open Louise to end it.', killServiceOnDestroy: true } });
            hold({ remove: () => { if (followed === at) { followed = null; guiding = false; void Location.stopLocationUpdatesAsync(GUIDE).catch(() => {}); } } });
            // the app is in front here, as Android asks of a microphone used later; refused, the open app is asked
            if (ears.current && !gone && (await requestRecordingPermissionsAsync()).granted && !gone) { car.ear(true); hold({ remove: () => car.ear(false) }); }
          }
        }
      } catch (e) { say({ why: 'The position could not be read: ' + (e instanceof Error ? e.message : String(e)) }); }
      try { hold(await Location.watchHeadingAsync(h => { compass = heading(h); say({ heading: compass }); })); } catch { /* a phone without a compass */ }
    })();
    return () => { gone = true; held.forEach(s => s.remove()); };
  }, [on, runs, locked]);
  return place;
}
