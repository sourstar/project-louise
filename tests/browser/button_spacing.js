// BUTTONS ARE SPACED THE SAME BOTH WAYS (operator, 2026-12-10), with the
// page's own stylesheet: a row that wraps, and a row right under another
// (a Library card's two rows of options), keep the gap the buttons keep
// side by side; a hidden button is not drawn.
//   node button_spacing.js DIR   — DIR holds admin.css; run by tests/test_button_spacing.py
const fs = require('fs');
const { chromium } = require('playwright');
const css = fs.readFileSync(process.argv[2] + '/admin.css', 'utf8');
let failures = 0;
function check(ok, what, detail) {
  console.log((ok ? 'PASS ' : 'FAIL ') + what + (detail !== undefined ? ' — ' + JSON.stringify(detail) : ''));
  if (!ok) failures++;
}
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 360, height: 800 } });
  const row = n => '<div class="actions">' + Array.from({ length: n }, (_, i) => `<button>option ${i + 1}</button>`).join('\n') + '</div>';
  await p.setContent(`<style>${css}</style><main><div class="card">${row(3)}${row(6)}
    <div class="actions"><button id="a">a</button><button id="h" hidden>h</button><button id="c">c</button></div></div></main>`);
  const m = await p.evaluate(() => {
    const rects = [...document.querySelectorAll('.actions')].slice(0, 2)
      .flatMap(r => [...r.children].map(x => x.getBoundingClientRect()));
    const hs = [], vs = [];
    for (let i = 1; i < rects.length; i++) {
      const a = rects[i - 1], b = rects[i];
      if (Math.abs(a.top - b.top) < 1) hs.push(Math.round(b.left - a.right));
      else vs.push(Math.round(b.top - a.bottom));
    }
    return { hs, vs, hidden: getComputedStyle(document.getElementById('h')).display };
  });
  check(m.hs.length && m.vs.length >= 2, 'rows side by side and stacked, wrapped', m);
  check(new Set([...m.hs, ...m.vs]).size === 1, 'the same gap both ways', m);
  check(m.hidden === 'none', 'a hidden button is not drawn', m.hidden);

  // the same gap from TEXT and BORDERS (operator, 2026-12-10: "Space them also from text or borders")
  await p.setContent(`<style>${css}</style><main><div class="panel">
    <p id="t">Some words above the buttons.</p><div class="actions" id="r1"><button>one</button><button>two</button></div>
    <table id="tb"><tr><td>a cell</td></tr></table><button id="after-table">save</button>
    <h1 id="h">A heading</h1><button id="after-h">first</button></div></main>`);
  const g = await p.evaluate(() => {
    const r = id => document.getElementById(id).getBoundingClientRect();
    const top = s => r(s).top;
    return { text: Math.round(r('r1').top - r('t').bottom), table: Math.round(top('after-table') - r('tb').bottom),
             heading: Math.round(top('after-h') - r('h').bottom) };
  });
  check(g.text === 8 && g.table === 8 && g.heading === 8, '8px from text, a table\'s border and a heading', g);
  await b.close();
  console.log(failures ? `${failures} FAILED` : 'ALL PASSED');
  process.exit(failures ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
