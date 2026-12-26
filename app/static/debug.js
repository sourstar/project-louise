/* The browser's own times for the debug log (app/ask/debug_log.py; 07 §7.4):
   loaded only while the reader records. Resource Timing gives each request's
   send, first and last byte; `louiseDebug.painted` a drawing's (User Timing). */
(() => {
  const NOT = ['/static/', '/api/ask/debug', '/debug', '/app/debug'], EVERY_MS = 3000, MAX = 400;
  let held = [], opened = false;
  const ms = x => Math.round(x * 10) / 10;
  function take(e) {
    const at = performance.timeOrigin + e.startTime;
    if (e.entryType === 'measure') {
      if (e.name.startsWith('louise:')) held.push({name: e.name.slice(7), at, ms: ms(e.duration)});
      return;
    }
    if (e.entryType === 'navigation') { if (opened || !e.responseEnd) return; opened = true }     // reported twice by Chromium, at first unfinished
    let u; try { u = new URL(e.name, location.href) } catch (x) { return }
    if (u.origin !== location.origin || NOT.some(p => u.pathname.startsWith(p))) return;
    const st = (e.serverTiming || []).find(t => t.name === 'louise');
    held.push({path: u.pathname + u.search, at, rid: st ? st.description : null,
      send_ms: e.requestStart ? ms(e.requestStart - e.startTime) : null,
      first_ms: e.responseStart ? ms(e.responseStart - e.startTime) : null,
      ms: e.responseEnd ? ms(e.responseEnd - e.startTime) : null, size: e.transferSize || null});
  }
  function send() {
    if (!held.length) return;
    const entries = held.splice(0, MAX);
    fetch('/api/ask/debug/timings', {method: 'POST', keepalive: true,
      headers: {'Content-Type': 'application/json', 'X-Louise-Client': 'web'},
      body: JSON.stringify({now: performance.timeOrigin + performance.now(), entries})}).catch(() => {});
  }
  for (const type of ['navigation', 'resource', 'measure'])
    try { new PerformanceObserver(l => l.getEntries().forEach(take)).observe({type, buffered: true}) } catch (e) {}
  performance.setResourceTimingBufferSize && performance.setResourceTimingBufferSize(1000);
  setInterval(send, EVERY_MS);
  addEventListener('pagehide', send);
  window.louiseDebug = {
    // from `start` (performance.now()) to the frame after the one that draws it
    painted(name, start) {
      requestAnimationFrame(() => setTimeout(() => {
        try { performance.measure('louise:' + name, {start, end: performance.now()}) } catch (e) {} }));
    }, send};
})();
