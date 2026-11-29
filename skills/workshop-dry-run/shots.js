#!/usr/bin/env node
// Screenshot workshop pages or a viewer page the workshop asks the participant to open.
//
//   node shots.js --url http://127.0.0.1:18080/ --out shots/viewer.png [--click "Branching,Performance,List"] [--wait 1500]
//   node shots.js --plan plan.json --base http://127.0.0.1:8789 --locale zh --out-dir shots/pages [--url-pattern "{base}/{locale}/{path}/"]
//
// Prints one JSON line per run: per URL the HTTP status, <title>, broken images, console errors, failed
// requests, screenshot files. --click: after the first shot, click each visible element with that text
// (tab names, buttons) and take one more shot per click.
// Playwright is loaded from PLAYWRIGHT_DIR (default: the global 'playwright' package).
const fs = require('fs');
const path = require('path');
const pw = require(process.env.PLAYWRIGHT_DIR || 'playwright');

function args() {
  const a = {}; const v = process.argv.slice(2);
  for (let i = 0; i < v.length; i++) if (v[i].startsWith('--')) a[v[i].slice(2)] = v[i + 1] && !v[i + 1].startsWith('--') ? v[++i] : true;
  return a;
}

async function one(page, url, png, clicks, wait) {
  const rec = { url, consoleErrors: [], failedRequests: [], shots: [] };
  const onConsole = m => { if (m.type() === 'error') rec.consoleErrors.push(m.text().slice(0, 300)); };
  const onFail = r => rec.failedRequests.push(r.url().slice(0, 200));
  const onResp = r => { if (r.status() >= 400) rec.failedRequests.push(`${r.status()} ${r.url().slice(0, 200)}`); };
  page.on('console', onConsole); page.on('requestfailed', onFail); page.on('response', onResp);
  try {
    const resp = await page.goto(url, { waitUntil: 'networkidle', timeout: 60000 });
    rec.status = resp ? resp.status() : null;
    await page.waitForTimeout(wait);
    rec.title = await page.title();
    rec.brokenImages = await page.$$eval('img', imgs => imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.getAttribute('src')));
    rec.textChars = (await page.innerText('body')).length;
    fs.mkdirSync(path.dirname(png), { recursive: true });
    await page.screenshot({ path: png, fullPage: true });
    rec.shots.push(png);
    for (const [i, c] of (clicks || []).entries()) {
      try {
        let el = page.getByText(c, { exact: true }).first();
        if (!(await el.count())) el = page.getByText(c).first();  // labels with counts, e.g. "Hold-out queries (30)"
        await el.click({ timeout: 5000 });
        await page.waitForTimeout(wait);
        const p2 = png.replace(/\.png$/, `-${i + 1}-${c.replace(/[^\w-]+/g, '_')}.png`);
        await page.screenshot({ path: p2, fullPage: true });
        rec.shots.push(p2);
      } catch (e) { rec.consoleErrors.push(`click "${c}" failed: ${String(e).slice(0, 150)}`); }
    }
  } catch (e) { rec.error = String(e).slice(0, 300); }
  page.off('console', onConsole); page.off('requestfailed', onFail); page.off('response', onResp);
  return rec;
}

(async () => {
  const a = args();
  const wait = parseInt(a.wait || '1500', 10);
  const browser = await pw.chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const out = [];
  if (a.url) {
    out.push(await one(page, a.url, a.out || 'shot.png', a.click ? String(a.click).split(',') : [], wait));
  } else if (a.plan) {
    const plan = JSON.parse(fs.readFileSync(a.plan, 'utf8'));
    const pat = a['url-pattern'] || '{base}/{locale}/{path}/';
    for (const p of plan.pages) {
      const url = pat.replace('{base}', a.base).replace('{locale}', a.locale || plan.locale).replace('{path}', p.path);
      const rec = await one(page, url, path.join(a['out-dir'] || 'shots/pages', p.path.replace(/\//g, '__') + '.png'), [], wait);
      rec.page = p.id; out.push(rec);
    }
  }
  await browser.close();
  const res = a.url ? out[0] : out;
  if (a.json) fs.writeFileSync(a.json, JSON.stringify(res, null, 1));
  console.log(JSON.stringify(a.url ? res : { pages: out.length, problems: out.filter(r => r.error || r.status >= 400 || (r.brokenImages || []).length || r.consoleErrors.length).length }));
})();
