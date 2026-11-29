// Screenshot + check a slide panel at desktop and phone width.
//   node shot.js <url-or-file> [outdir]
// Needs Playwright. Set PW=/path/to/node_modules/playwright if `require('playwright')` fails.
// Checks: every image in .sp loaded (naturalWidth > 0), no horizontal overflow, no console errors.
// Writes <outdir>/panel-desktop.png and panel-phone.png — open them and look before you ship.
const path = require('path');
const pw = require(process.env.PW || 'playwright');   // PW=/path/to/node_modules/playwright if it is not global
if (!process.argv[2]) { console.error('usage: node shot.js <url-or-file> [outdir]'); process.exit(2); }
(async () => {
  let u = process.argv[2]; const out = process.argv[3] || '.';
  if (!/^https?:|^file:/.test(u)) u = 'file://' + path.resolve(u);
  const b = await pw.chromium.launch(); let bad = 0;
  for (const [w, n] of [[1440, 'desktop'], [390, 'phone']]) {
    const p = await b.newPage({ viewport: { width: w, height: 900 } }); const errs = [];
    p.on('pageerror', e => errs.push(e.message)); p.on('console', m => m.type() === 'error' && errs.push(m.text()));
    await p.goto(u, { waitUntil: 'load' });
    await p.evaluate(() => { document.querySelectorAll('img').forEach(i => i.loading = 'eager'); document.querySelectorAll('.rv').forEach(e => e.classList.add('in')); const s = document.querySelector('.sp'); s && s.scrollIntoView({ block: 'center' }); });
    await p.waitForTimeout(1500);
    const r = await p.evaluate(() => {
      const s = document.querySelector('.sp'); if (!s) return { missing: true };
      const W = document.documentElement.clientWidth;
      return { imgs: [...s.querySelectorAll('img')].map(i => [i.getAttribute('src'), i.naturalWidth]), overflow: document.documentElement.scrollWidth > W + 1, right: Math.round(s.getBoundingClientRect().right), W };
    });
    if (r.missing) { console.log(n, 'no .sp element found'); bad++; continue; }
    const broken = r.imgs.filter(x => !x[1]);
    console.log(n, JSON.stringify({ images: r.imgs.length, broken, overflow: r.overflow, errors: errs }));
    if (broken.length || r.overflow || errs.length) bad++;
    await (await p.$('.sp')).screenshot({ path: path.join(out, `panel-${n}.png`) });
  }
  await b.close(); process.exit(bad ? 1 : 0);
})().catch(e => { console.error(e.message || e); process.exit(1); });
