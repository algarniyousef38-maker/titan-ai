// Browser test for the command center: Arabic default/recovery, switch, persistence, RTL, HQ vs canonical org.
// Usage: node tests/ui/dashboard.spec.js <base_url> <token_file> <screenshot_dir>
const { chromium } = require('playwright');
const fs = require('fs');
const [base, tokFile, shots] = process.argv.slice(2);
const token = fs.readFileSync(tokFile, 'utf8').trim();
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  // 1) legacy pinned English preference is recovered to Arabic
  await page.goto(base + '/');
  await page.evaluate(() => { localStorage.setItem('lang', 'en'); localStorage.removeItem('titan.lang'); });
  await page.reload();
  ok(await page.evaluate(() => document.documentElement.lang) === 'ar', 'legacy lang=en recovered to Arabic');
  ok(await page.evaluate(() => document.documentElement.dir) === 'rtl', 'RTL in Arabic');
  ok(await page.evaluate(() => localStorage.getItem('lang')) === null, 'legacy key removed');

  // malformed value
  await page.evaluate(() => localStorage.setItem('titan.lang', '<script>'));
  await page.reload();
  ok(await page.evaluate(() => document.documentElement.lang) === 'ar', 'malformed preference falls back to Arabic');

  // login
  await page.fill('#tok', token);
  await page.click('#loginBtn');
  await page.waitForSelector('#nav button[data-tab="hq"]');
  ok((await page.textContent('#nav button[data-tab="hq"]')).includes('المقر'), 'Arabic nav label');

  // 2) explicit English choice persists across reload; Arabic switch back works and persists
  await page.click('#langEn');
  ok(await page.evaluate(() => document.documentElement.dir) === 'ltr', 'switch to English -> LTR');
  await page.reload(); await page.waitForSelector('#nav button');
  ok(await page.evaluate(() => document.documentElement.lang) === 'en', 'explicit English persists after reload');
  await page.click('#langAr');
  await page.reload(); await page.waitForSelector('#nav button');
  ok(await page.evaluate(() => document.documentElement.lang) === 'ar', 'switch back to Arabic persists');

  // 3) HQ renders exactly the canonical units
  const org = await page.evaluate(async t => (await fetch('/api/org', { headers: { 'X-Titan-Token': t } })).json(), token);
  await page.click('#nav button[data-tab="hq"]');
  await page.click('#hqm2');                       // this spec covers the 2D fallback; hq3d.spec.js covers 3D
  await page.waitForSelector('#hq .office');
  const keys = await page.$$eval('#hq .office', es => es.map(e => e.dataset.k));
  ok(keys.length === org.units.length && JSON.stringify([...keys].sort()) === JSON.stringify(org.units.map(u => u.id).sort()), `HQ offices == canonical units (${keys.length})`);
  const live = await page.$$eval('#hq .office', es => es.map(e => e.querySelectorAll('.worker').length));
  ok(live.every((n, i) => n === Math.min(8, org.units[i].active_now)), 'worker figures only for measured running agents');
  ok(!/Claude/.test(await page.innerText('#app')), 'no Claude shown as an org role in the HQ view');
  await page.screenshot({ path: shots + '/hq_ar.png', fullPage: false });

  // search + detail panel
  await page.fill('#hqq', 'crypto');
  const dimmed = await page.$$eval('#hq .office.dim', es => es.length);
  ok(dimmed === org.units.length - 1, 'search filters to one unit');
  await page.click('#hq .office[data-k="crypto"]');
  await page.waitForSelector('#drawer.open #dClose');
  const panel = await page.textContent('#drawerIn');
  ok(panel.includes('crypto') && panel.includes('crypto.monitor'), 'detail panel from API');
  ok(panel.includes('غير متاح'), 'absent data shown as unavailable');
  await page.screenshot({ path: shots + '/hq_panel_ar.png' });
  await page.keyboard.press('Escape');

  // keyboard access
  await page.fill('#hqq', '');
  await page.focus('#hq .office[data-k="risk"]'); await page.keyboard.press('Enter');
  await page.waitForSelector('#drawer.open');
  ok((await page.textContent('#drawerIn')).includes('risk'), 'keyboard Enter opens a unit');
  await page.keyboard.press('Escape');

  // unit reports tab: Saudi desk report renders live-shaped numbers (synthetic bars in this fixture)
  await page.click('#langAr');
  await page.click('#nav button[data-tab="reports"]');
  await page.waitForSelector('#repUnits button[data-u="saudi_desk"]');
  ok((await page.textContent('#nav button[data-tab="reports"]')).includes('تقارير'), 'reports tab in Arabic');
  await page.click('#repUnits button[data-u="saudi_desk"]');
  await page.waitForSelector('#repCard table');
  const rep = await page.textContent('#repCard');
  ok(rep.includes('2222.SR') && rep.includes('مكتب الأسهم السعودية') && rep.includes('ok · 5/5'), 'Saudi desk report shows 5/5 symbols');
  await page.click('#repUnits button[data-u="data_quality"]');
  await page.waitForSelector('#repCard td:has-text("BTC-USD")');   // no waitForFunction: the page CSP forbids eval
  ok((await page.textContent('#repCard')).includes('^TASI.SR'), 'data quality report lists TASI');
  await page.screenshot({ path: shots + '/reports_ar.png' });

  // English + light theme screenshot, mobile layout
  await page.click('#langEn'); await page.click('#themeBtn');
  await page.screenshot({ path: shots + '/hq_en_light.png' });
  const m = await browser.newContext({ ...require('playwright').devices['iPhone 13'] });
  const mp = await m.newPage();
  await mp.goto(base + '/'); await mp.evaluate(() => localStorage.setItem('titan.hqmode', '2d')); await mp.reload();   // 2D spec: don't load 3D
  await mp.fill('#tok', token); await mp.click('#loginBtn');
  await mp.waitForSelector('#nav button[data-tab="hq"]'); await mp.click('#nav button[data-tab="hq"]');
  await mp.waitForSelector('#hq .office');
  ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'mobile: no horizontal overflow');
  await mp.screenshot({ path: shots + '/hq_mobile_ar.png' });

  ok(errors.length === 0, 'no page errors ' + errors.join(' | '));
  await browser.close();
  console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
  process.exit(fails ? 1 : 0);
})();
