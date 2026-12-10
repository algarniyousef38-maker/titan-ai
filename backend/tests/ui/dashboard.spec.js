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

  const readsBeforeLogin = await page.evaluate(() => {
    const originalFetch = window.fetch;
    let reads = 0;
    window.fetch = (...args) => {
      reads++;
      return originalFetch(...args);
    };
    try {
      document.querySelector('#nav button[data-tab="overview"]').click();
      return reads;
    } finally {
      window.fetch = originalFetch;
    }
  });
  ok(readsBeforeLogin === 0, 'navigation waits for an authenticated owner session');

  // login
  await page.fill('#tok', token);
  await page.click('#loginBtn');
  await page.waitForSelector('#nav button[data-tab="hq"]');
  ok((await page.textContent('#nav button[data-tab="hq"]')).includes('المقر'), 'Arabic nav label');

  await page.route('**/api/ceo/ask', async route => {
    const request = route.request();
    ok(request.postDataJSON().question === 'أرسل تقرير الأسهم', 'CEO gets Arabic question');
    ok(request.postDataJSON().department === 'saudi_equities', 'CEO gets selected department');
    ok(request.headers()['x-titan-csrf'] === '1', 'CEO sends session CSRF header');
    await route.fulfill({ json: { reply: '<img src=x>ملخص تنفيذي', departments: [
      { key: 'saudi_equities', name: 'الأسهم السعودية', text: 'أرامكو 31.5' }
    ] } });
  });
  await page.waitForSelector('#ceoQuestion');
  ok(await page.locator('#ceoDepartment option').count() === 21, 'CEO targets all canonical departments');
  await page.selectOption('#ceoDepartment', 'saudi_equities');
  await page.fill('#ceoQuestion', 'أرسل تقرير الأسهم');
  await page.click('#ceoForm button');
  await page.waitForSelector('#ceoReplies article');
  ok((await page.innerText('#ceoReplies')).includes('أرامكو 31.5'), 'department report is rendered');
  ok(await page.locator('#ceoReplies img').count() === 0, 'model markup is displayed as text');
  await page.click('#nav button[data-tab="cmds"]');
  await page.waitForSelector('#ceoReplies article');
  ok((await page.innerText('#ceoReplies')).includes('ملخص تنفيذي'), 'same conversation is shown on Commands');
  await page.route('**/api/reports/markets', route => route.fulfill({ json: {
    ts: '2026-12-10T10:00:00Z', sources: { abyan_paper_quotes: 'yfinance-delayed' }, desks: {
      saudi_equities: { data: { rows: [{ symbol: '2222.SR', price: 31.5 }] } },
      us_equities: { data: { rows: [{ symbol: 'SPY', price: 600 }, { symbol: 'NVDA', price: 160 }] } },
      quant: { status: 'ok', data: { SPY: { ann_vol: 0.2 } } }
    }, crypto: { rows: [{ symbol: 'BTC-USD', price: 90000 }] }
  } }));
  await page.click('#liveMarkets');
  await page.waitForSelector('#liveMarketsReport table');
  ok(await page.locator('#liveMarketsReport table').count() === 4, 'one-click report renders four market tables');
  const markets = await page.innerText('#liveMarketsReport');
  ok(['2222.SR', 'SPY', 'NVDA', 'BTC-USD'].every(symbol => markets.includes(symbol)), 'prices from every market are shown');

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
  // Set the persisted mode before entering HQ. Clicking the mode button while
  // the 3D scene refreshes can detach #hqm2 and make Playwright time out.
  await page.evaluate(() => localStorage.setItem('titan.hqmode', '2d'));
  await page.click('#nav button[data-tab="hq"]');
  await page.waitForSelector('#hq .office');
  ok(await page.getAttribute('#hqm2', 'aria-pressed') === 'true', 'HQ starts in persisted 2D mode');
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
