/** What the position and the compass read as. */
export interface Position { latitude: number; longitude: number; accuracy: number | null; altitude: number | null; speed: number | null; at: number; course?: number | null }   // course: the way it moves, from true north
export interface Heading { degrees: number; north: 'true' | 'magnetic'; accuracy: number }   // accuracy: 0 (none) to 3 (high)

const POINTS = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'];
export const point = (degrees: number): string => POINTS[Math.round((((degrees % 360) + 360) % 360) / 22.5) % 16]!;
const half = (v: number, plus: string, minus: string) => `${Math.abs(v).toFixed(5)}° ${v < 0 ? minus : plus}`;
export const where = (p: Position): string => `${half(p.latitude, 'N', 'S')}, ${half(p.longitude, 'E', 'W')}`;
export function about(p: Position, now: number): string {
  const age = Math.round((now - p.at) / 1000);
  return [p.accuracy != null && `within ${Math.round(p.accuracy)} m`, p.altitude != null && `altitude ${Math.round(p.altitude)} m`,
    p.speed != null && p.speed >= 0.5 && `${Math.round(p.speed * 3.6)} km/h`, age >= 10 && `${age < 120 ? `${age} s` : `${Math.round(age / 60)} min`} ago`].filter(Boolean).join(' · ');
}
/** True north needs a position: without one the compass gives the magnetic. */
export const heading = (h: { trueHeading: number; magHeading: number; accuracy: number }): Heading =>
  h.trueHeading >= 0 ? { degrees: h.trueHeading, north: 'true', accuracy: h.accuracy } : { degrees: h.magHeading, north: 'magnetic', accuracy: h.accuracy };
export const direction = (h: Heading): string => `${Math.round(h.degrees) % 360}° ${point(h.degrees)}`;
/** A position this old is where the reader was. */
const OLD_MS = 120_000;
/** Moving this fast, the phone faces where it is held, and the reader where they go. */
const MOVING = 2;
/** What the node is told of the place: the way it moves; standing, a heading only from true north and a calibrated compass. */
export const told = (p: Position | null, h: Heading | null, now: number) => (p && now - p.at < OLD_MS
  ? { latitude: p.latitude, longitude: p.longitude, accuracy: p.accuracy, heading: (p.speed ?? 0) >= MOVING && p.course != null && p.course >= 0 ? p.course : h && h.north === 'true' && h.accuracy > 1 ? h.degrees : null } : null);
export const reliable = (h: Heading): string =>
  h.accuracy <= 1 ? 'not reliable: move the phone in a figure of eight' : `from ${h.north} north`;
