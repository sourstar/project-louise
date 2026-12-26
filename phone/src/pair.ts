/** THE NODE'S ADDRESS IS NOT ASKED (RULE 2): the node's Connect page, opened on
 *  the phone, has a link `louise://connect?node=<its address>`, which opens the
 *  app. The link carries no key: another app may claim the same scheme. */
export function nodeOf(link: string | null): string | null {
  const given = /^louise:\/\/connect\/?\?(?:.*&)?node=([^&#]+)/.exec(link ?? '')?.[1];
  if (!given) return null;
  let address: string;
  try { address = decodeURIComponent(given); } catch { return null; }
  // the origin alone: no name, no key, no path of someone else's choosing
  return /^https?:\/\/(?:\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::\d{1,5})?\/?$/i.test(address) ? address.replace(/\/$/, '') : null;
}
