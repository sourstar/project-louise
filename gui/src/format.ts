/** Numbers as every page writes them. Dots group thousands and a comma is the
 *  decimal: a comma for thousands reads as a decimal to half the world. */
export const num = (n: number | null | undefined): string =>
  n == null ? '' : String(Math.trunc(n)).replace(/\B(?=(\d{3})+(?!\d))/g, '.');

/** ' · 0,9 %': the share done. Nothing for an empty target. */
export function share(done: number | null | undefined, total: number | null | undefined): string {
  if (!total || total <= 0) return '';
  const pct = 100 * (done ?? 0) / total;
  return pct > 0 && pct < 0.05 ? ' · < 0,1 %' : ` · ${pct.toFixed(1).replace('.', ',')} %`;
}
export const percent = (part: number, whole: number | null | undefined): number =>
  whole ? Math.min(100, 100 * part / whole) : 0;

export const plural = (n: number | null | undefined, one: string, many = one + 's'): string => `${num(n)} ${n === 1 ? one : many}`;

/** Coarse on purpose: a rolling estimate is good to a factor, not to a minute. */
export function eta(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return '';
  if (seconds < 90) return `~${Math.trunc(seconds)}s`;
  const min = seconds / 60, hours = min / 60, days = hours / 24;
  if (min < 90) return `~${Math.trunc(min)}min`;
  if (hours < 48) return `~${hours.toFixed(0)}h`;
  return days < 400 ? `~${days.toFixed(0)}d` : `~${(days / 365).toFixed(0)}y`;
}

export function bytes(n: number | null | undefined): string {
  const v = n ?? 0;
  return v >= 1e12 ? (v / 1e12).toFixed(2) + ' TB' : v >= 1e9 ? (v / 1e9).toFixed(2) + ' GB'
    : v >= 1e6 ? (v / 1e6).toFixed(1) + ' MB' : v >= 1e3 ? (v / 1e3).toFixed(1) + ' kB' : v + ' B';
}
export const rate = (n: number | null | undefined): string => {
  const v = n ?? 0;
  return v >= 1e6 ? (v / 1e6).toFixed(2) + ' MB/s' : v >= 1e3 ? (v / 1e3).toFixed(1) + ' kB/s' : v.toFixed(0) + ' B/s';
};

/** Memory, in binary units as the driver counts it. */
export function size(n: number | null | undefined): string {
  if (n == null) return '—';
  for (const [unit, scale, digits] of [['GiB', 2 ** 30, 2], ['MiB', 2 ** 20, 0], ['KiB', 2 ** 10, 0]] as const) {
    if (n >= scale) return (n / scale).toFixed(digits) + ' ' + unit;
  }
  return n + ' B';
}
export const gibOf = (used: number | null | undefined, total: number | null | undefined): string => {
  const g = (n: number | null | undefined) => (n == null ? '—' : String(Number((n / 2 ** 30).toFixed(2))));
  return `${g(used)}/${g(total)} GiB`;
};

export function ago(when: number | null | undefined): string {
  if (!when) return '';
  const s = Math.max(0, Math.trunc(Date.now() / 1000 - when));
  if (s < 90) return `${s} s ago`;
  if (s < 5400) return `${Math.trunc(s / 60)} min ago`;
  return s < 172800 ? `${Math.trunc(s / 3600)} h ago` : `${Math.trunc(s / 86400)} d ago`;
}
/** The reader's own clock, with the day where it is not today. */
export function clock(when: number): string {
  const d = new Date(when * 1000), time = d.toLocaleTimeString('en-GB');
  return d.toDateString() === new Date().toDateString() ? time
    : d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short' }) + ' ' + time;
}
