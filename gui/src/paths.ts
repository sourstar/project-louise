/** Where the pages are while the old ones stand beside them; '' at the switch. */
export const PAGES = '/app';
export const readerPath = (collection: string, uid: string, chunk?: string): string =>
  `${PAGES}/read/${encodeURIComponent(collection)}/${encodeURIComponent(uid.slice(uid.lastIndexOf(':') + 1))}`
  + (chunk ? `?hl=${encodeURIComponent(chunk)}` : '');
