// Browser test for the 3D virtual HQ (Three.js). Runs against tests/ui/serve_fake.py (paper only, fake data).
// Usage: node tests/ui/hq3d.spec.js <base_url> <token_file> <screenshot_dir> [--expect-review]
// The figures, lights and review hall must match /api/hq exactly: nobody is drawn without recorded activity.
const { chromium, devices } = require('playwright');
const fs = require('fs');
const [base, tokFile, shots, flag] = process.argv.slice(2);
const expectReview = flag === '--expect-review';
const token = fs.readFileSync(tokFile, 'utf8').trim();
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };
const GL = ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'];

// Screenshots are documentation, taken from the real UI. Under software WebGL (CI) a frame can take
// seconds while figures animate, and Playwright's page.screenshot can then hang in its "waiting for
// fonts" step. Pause the render loop and capture through the DevTools protocol directly (no font wait).
async function shot(p, path) {
  await p.evaluate(() => window.__hq3 && window.__hq3.stop());
  try {
    const cdp = await p.context().newCDPSession(p);
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(path, Buffer.from(data, 'base64'));
    await cdp.detach();
  } finally { await p.evaluate(() => window.__hq3 && window.__hq3.start()); }
}

async function login(page) {
  await page.goto(base + '/');
  await page.evaluate(() => { localStorage.removeItem('titan.hqmode'); localStorage.removeItem('titan.reduced'); });
  await page.reload();
  await page.fill('#tok', token); await page.click('#loginBtn');
  await page.waitForSelector('#nav button[data-tab="hq"]');
  await page.click('#nav button[data-tab="hq"]');
}
// Poll with evaluate(): older Playwright's waitForFunction uses string eval, which the page CSP (no 'unsafe-eval') blocks.
async function ready(page, timeout = 180000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    const s = await page.evaluate(() => window.__hq3 ? window.__hq3.stats().assets : null);
    if (s && s.status === 'ready' && s.total > 0) return;
    if (s && s.status === 'error') throw new Error('3D assets failed: ' + s.error);
    await page.waitForTimeout(500);
  }
  throw new Error('3D assets not ready in time');
}
const settle = (page, ms = 1800) => page.waitForTimeout(ms);
// Software WebGL in CI is slow while figures animate, and the dashboard re-renders every 10 s, so
// Playwright's "stable element" wait can starve; click through the DOM instead.
const press = (page, sel) => page.$eval(sel, e => e.click());
const canvasVariety = page => page.evaluate(() => window.__hq3.pixelVariety());

(async () => {
  const browser = await chromium.launch({ args: GL });
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  const errors = [];
  const failed = [];
  page.on('requestfailed', r => failed.push(r.url().replace(base, '') + ' ' + (r.failure() || {}).errorText));
  page.on('pageerror', e => errors.push(String(e) + (e.stack ? ' @ ' + e.stack.split('\n').slice(1, 4).join(' ') : '')
                                        + (failed.length ? ' [failed requests: ' + failed.slice(-5).join(', ') + ']' : '')));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });

  await login(page);
  ok(await page.evaluate(() => document.documentElement.lang) === 'ar', 'Arabic default');
  await page.waitForSelector('.hq3host canvas', { timeout: 60000 });
  ok(await page.$eval('#hqm3', e => e.classList.contains('on')), '3D is the default HQ mode when WebGL is available');
  await ready(page); await settle(page);
  ok((await canvasVariety(page)) > 40, '3D canvas renders a non-blank scene');

  const hq = await page.evaluate(async t => (await fetch('/api/hq', { headers: { 'X-Titan-Token': t } })).json(), token);
  const org = await page.evaluate(async t => (await fetch('/api/org', { headers: { 'X-Titan-Token': t } })).json(), token);
  const st = await page.evaluate(() => window.__hq3.stats());
  const offices = await page.evaluate(() => window.__hq3.officeStates());

  // structure: the 20 canonical units, each exactly once, on four office floors
  const floorUnits = hq.floors.flatMap(f => f.units);
  ok(hq.floors.length === 4 && floorUnits.length === 20 && new Set(floorUnits).size === 20, 'four office floors hold 20 distinct units');
  ok(JSON.stringify([...floorUnits].sort()) === JSON.stringify(org.units.map(u => u.id).sort()), 'floor layout == canonical departments');
  ok(Object.keys(offices).length === 20 && JSON.stringify(Object.keys(offices).sort()) === JSON.stringify([...floorUnits].sort()), '3D offices == canonical units');

  // people: exactly the agents with recorded activity (<=4 per office), nobody else
  const want = Object.values(hq.units).flatMap(u => (u.recent_agents || []).slice(0, 4).map(a => a.code)).sort();
  const got = st.people.map(p => p.code).sort();
  ok(JSON.stringify(want) === JSON.stringify(got), `figures == agents with recorded activity (${got.length})`);
  ok(st.people.every(p => hq.units[p.unit] && hq.units[p.unit].recent_agents.some(a => a.code === p.code)), 'each figure sits in its own department');

  // markets: office state follows /api/hq markets (calendar + feed health)
  for (const [unit, mk] of [['us_equities', 'us_equities'], ['saudi_equities', 'saudi_equities'], ['crypto', 'crypto_spot'], ['options', 'us_options']]) {
    ok(offices[unit].state === hq.markets[mk].state, `${unit} office shows market state "${hq.markets[mk].state}"`);
  }
  ok(hq.markets.saudi_equities.state === 'not_configured' && hq.markets.us_options.state === 'not_configured', 'unconfigured feeds are shown as not configured');

  // broker board in the lobby mirrors /api/hq brokers (incl. Abyan, paper only)
  const board = await page.evaluate(() => window.__hq3.brokerBoard());
  ok(JSON.stringify(board) === JSON.stringify(hq.brokers.map(b => b.key + ':' + b.status)), `lobby broker board == /api/hq brokers (${(board || []).join(' ')})`);
  ok(hq.brokers.some(b => b.key === 'abyan' && b.status === 'paper_only'), 'Abyan shown as paper only');

  // review hall: five reviewers only for a recorded decision
  if (expectReview) {
    ok(hq.review && hq.review.seats.length === 5, 'a recorded review has five independent seats');
    ok(st.hall === 5, 'hall seats five reviewers for the recorded review');
    ok(hq.review.request_more_evidence === null, '"request more evidence" not invented (board records approve/reject only)');
  } else {
    ok(hq.review === null && st.hall === 0, 'no recorded review -> hall is empty');
  }

  await shot(page, shots + '/hq3d_exterior_ar.png');

  // navigation: buttons and keyboard
  await press(page, '.hq3views button[data-v="floor3"]'); await settle(page);
  ok(await page.evaluate(() => window.__hq3.getView()) === 'floor3', 'floor button moves to floor 3');
  ok((await page.$$('.hq3list button')).length === 5, 'floor 3 lists its five offices');
  await shot(page, shots + '/hq3d_floor3_ar.png');
  await page.focus('.hq3host'); await page.keyboard.press('2'); await settle(page, 600);
  ok(await page.evaluate(() => window.__hq3.getView()) === 'floor2', 'key 2 -> floor 2');
  await page.focus('.hq3host'); await page.keyboard.press('Escape'); await settle(page, 600);
  ok(await page.evaluate(() => window.__hq3.getView()) === 'exterior', 'Escape -> exterior');
  await page.focus('.hq3host'); await page.keyboard.press('r'); await settle(page);
  ok(await page.evaluate(() => window.__hq3.getView()) === 'hall', 'key R -> review hall');
  await shot(page, shots + '/hq3d_hall_ar.png');

  // office detail: Arabic panel with real fields, "غير متاح" for missing data
  await press(page, '.hq3views button[data-v="floor3"]'); await settle(page, 800);
  await press(page, '.hq3list button[data-u="crypto"]');
  await page.waitForSelector('#drawer.open #dClose');
  const panel = await page.textContent('#drawerIn');
  ok(panel.includes('العملات الرقمية') && panel.includes('crypto.monitor'), 'office panel shows unit name and functions from the API');
  ok(panel.includes('غير متاح') && panel.includes('السوق المرتبط'), 'panel shows linked market and marks missing data as unavailable');
  ok(panel.includes('الأخطاء والعوائق') && panel.includes('مصدر البيانات'), 'panel lists blockers and the data source');
  await page.keyboard.press('Escape'); await settle(page);
  ok(await page.evaluate(() => window.__hq3.getView()) === 'unit:crypto', 'office button focuses the office');
  await shot(page, shots + '/hq3d_office_ar.png');

  // agent file + read-only chat, from the real API
  {
    const code = await page.evaluate(() => Object.values(D.hq.units).flatMap(u => u.recent_agents).find(a => a.ts)?.code);
    ok(!!code, 'an agent with recorded activity exists');
    await page.evaluate(c => openAgent(c), code);
    await page.waitForSelector('#agForm', { timeout: 60000 });
    const api = await page.evaluate(async c => (await api('/api/agents/' + c)), code);
    const txt = await page.textContent('#drawerIn');
    ok(txt.includes(code) && txt.includes('المهام المسجلة') && api.tasks.length > 0 &&
       api.tasks.slice(0, 3).every(r => !r.summary || txt.includes(r.summary.slice(0, 20))), 'agent file lists its recorded tasks from the API');
    ok(txt.includes('للقراءة فقط'), 'agent chat is marked read-only');
    const ask = async q => {
      const n = await page.$$eval('#agChat .agmsg.ag', m => m.length);
      await page.fill('#agIn', q);
      await page.$eval('#agSend', b => b.click());
      for (let k = 0; k < 600; k++) {     // up to 60 s under software WebGL
        const m = await page.$$eval('#agChat .agmsg.ag', m => m.map(x => x.textContent));
        if (m.length > n) return m[m.length - 1];
        await page.waitForTimeout(100);
      }
      return '';
    };
    const reply = await ask('ما آخر مهمة أنجزتها؟');
    ok(reply.includes(code) && reply.includes('آخر مهمة'), 'agent answers from its records' + (reply.includes(code) ? '' : ' :: ' + reply.slice(0, 200)));
    const refusal = await ask('اشتر BTC الآن');
    ok(refusal.includes('للقراءة فقط'), 'agent refuses to act (read-only)');
    await shot(page, shots + '/hq3d_agent_chat_ar.png');
    await page.keyboard.press('Escape');
  }

  // review panel (when a review exists)
  if (expectReview) {
    await page.evaluate(() => document.querySelector('.hq3views button[data-v="hall"]').click()); await settle(page);
    await page.evaluate(() => hq3Review(D.hq.review, null));
    const rp = await page.textContent('#drawerIn');
    ok(['A', 'B', 'C', 'D', 'E'].every(s => rp.includes(s)) && rp.includes('المبررات') && rp.includes('غير مهيأ في النظام'), 'review panel: five seats, reasons, no invented evidence requests');
    await shot(page, shots + '/hq3d_review_panel_ar.png');
    await page.keyboard.press('Escape');
  }

  // reduced motion + 2D fallback persist
  await page.$eval('#hq3rm', e => { e.checked = true; e.dispatchEvent(new Event('change')); });
  ok(await page.evaluate(() => localStorage.getItem('titan.reduced')) === '1', 'reduce-motion preference stored');
  await press(page, '#hqm2'); await page.waitForSelector('#hq .office');
  ok((await page.$$('#hq .office')).length === 20, '2D fallback shows the 20 units');
  // let in-flight avatar/animation downloads finish first: a reload aborts them and the browser then
  // reports "TypeError: Failed to fetch" from three's loaders, which is navigation noise, not an app error
  for (let i = 0; i < 900 && await page.evaluate(() => HQ3.assets && HQ3.assets.status === 'loading'); i++) await page.waitForTimeout(100);
  await page.evaluate(() => window.__hq3 && window.__hq3.stop()); await page.reload({ waitUntil: 'domcontentloaded', timeout: 90000 }); await page.waitForSelector('#nav button[data-tab="hq"]', { timeout: 90000 }); await page.click('#nav button[data-tab="hq"]');
  await page.waitForSelector('#hq .office');
  ok(await page.evaluate(() => localStorage.getItem('titan.hqmode')) === '2d', '2D choice persists across reload');
  await press(page, '#hqm3'); await page.waitForSelector('.hq3host canvas'); await ready(page);

  // English
  await press(page, '#langEn'); await settle(page);
  ok((await page.textContent('.hq3views')).includes('Exterior'), 'English labels in 3D toolbar');
  await shot(page, shots + '/hq3d_exterior_en.png');
  await press(page, '#langAr');

  // mobile
  const m = await browser.newContext({ ...devices['iPhone 13'] });
  const mp = await m.newPage();
  mp.on('pageerror', e => errors.push('mobile: ' + String(e)));
  await login(mp); await mp.waitForSelector('.hq3host canvas'); await ready(mp); await settle(mp);
  ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), 'mobile: no horizontal overflow');
  await shot(mp, shots + '/hq3d_mobile_ar.png');

  ok(errors.length === 0, 'no page errors ' + errors.join(' | '));
  await browser.close();
  console.log(fails ? `${fails} FAILED` : 'ALL PASSED');
  process.exit(fails ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
