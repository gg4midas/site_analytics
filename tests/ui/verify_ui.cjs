/* v1.11.7：UI 回归 + 英文模式校验（CI 与本地共用）
 * 依赖：playwright（CI: npm i playwright && npx playwright install --with-deps chromium）
 *      或 playwright-core + 本机 Chrome（设置 SA_UI_CHANNEL=chrome）
 * 用法：node tests/ui/verify_ui.cjs
 */
const path = require('path');
const fs = require('fs');
const net = require('net');
const { execFileSync, spawn } = require('child_process');

let chromium;
try { ({ chromium } = require('playwright')); }
catch (e) { ({ chromium } = require('playwright-core')); }

const ROOT = path.resolve(__dirname, '..', '..');
const APP = path.join(ROOT, 'app.py');
const SEED = path.join(__dirname, 'seed.py');
const TMP = path.join(ROOT, '.tmp_ui_check');
const DATA = path.join(TMP, 'data');
const PORT = Number(process.env.SA_UI_PORT || 19501);
const BASE = 'http://127.0.0.1:' + PORT;
const CHANNEL = process.env.SA_UI_CHANNEL || '';

function waitPort(port, timeoutMs) {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    (function probe() {
      const s = net.connect(port, '127.0.0.1');
      s.on('connect', () => { s.destroy(); resolve(true); });
      s.on('error', () => {
        if (Date.now() - t0 > timeoutMs) reject(new Error('port timeout'));
        else setTimeout(probe, 200);
      });
    })();
  });
}

(async () => {
  fs.rmSync(TMP, { recursive: true, force: true });
  fs.mkdirSync(DATA, { recursive: true });
  execFileSync('python', [APP, '--data-dir', DATA, '--create-admin', 'demo', 'demo1234'], { stdio: 'ignore' });
  execFileSync('python', [SEED, DATA], { stdio: 'ignore' });
  const srv = spawn('python', [APP, '--host', '127.0.0.1', '--port', String(PORT), '--data-dir', DATA], { stdio: 'ignore' });

  const results = [];
  const check = (name, ok, extra) => {
    results.push([name, !!ok]);
    console.log((ok ? 'PASS ' : 'FAIL ') + name + (extra !== undefined ? ' | ' + JSON.stringify(extra) : ''));
  };
  let browser;
  try {
    await waitPort(PORT, 20000);
    const launchOpts = { headless: true };
    if (CHANNEL) launchOpts.channel = CHANNEL;
    browser = await chromium.launch(launchOpts);
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const p = await ctx.newPage();
    const errs = [];
    p.on('pageerror', e => errs.push('pageerror: ' + e.message));
    p.on('console', m => {
      if (m.type() !== 'error') return;
      const u = (m.location() && m.location().url) || '';
      if (u.includes('/api/me') || u.includes('favicon')) return;
      errs.push('console: ' + m.text() + ' @ ' + u);
    });

    // ---- 登录页：CSP nonce + 无 unsafe-inline script ----
    await p.goto(BASE + '/login', { waitUntil: 'domcontentloaded' });
    const login = await p.evaluate(() => ({
      nonce: !!document.querySelector('script[nonce]'),
      csp: document.querySelector('meta[http-equiv="Content-Security-Policy"]') ? 'meta' : 'header',
    }));
    const loginCsp = await p.evaluate(() => fetch('/login').then(r => r.headers.get('Content-Security-Policy') || ''));
    check('login_inline_script_has_nonce', login.nonce, login);
    check('login_csp_script_nonce',
      loginCsp.includes("script-src 'self' 'nonce-") && !loginCsp.split('style-src')[0].includes("'unsafe-inline'"),
      loginCsp.slice(0, 90));

    await p.fill('#u', 'demo'); await p.fill('#p', 'demo1234'); await p.click('#go');
    await p.waitForURL(u => !u.pathname.includes('/login'), { timeout: 20000 });
    await p.waitForSelector('#homeView .so-site', { timeout: 20000 });

    // ---- 首屏 ----
    const home = await p.evaluate(() => ({
      sideW: document.getElementById('sidebar').getBoundingClientRect().width,
      topW: document.querySelector('.topbar').getBoundingClientRect().width,
      bodyW: document.body.clientWidth,
      lastUpdate: (document.getElementById('sitesOverviewSub') || {}).textContent || '',
    }));
    check('home_sidebar_224', home.sideW === 224, home.sideW);
    check('home_topbar_fullwidth', home.topW >= home.bodyW - 224 - 1, { topW: home.topW, bodyW: home.bodyW });
    check('home_last_update_shown', /最后更新|Las/.test(home.lastUpdate) || /\d{2}:\d{2}:\d{2}/.test(home.lastUpdate), home.lastUpdate.slice(-40));

    // ---- 详情：KPI 7 项、落地/退出页无进度条、内容页有 OS 图、来源单卡 ----
    await p.click('#homeView .so-site:nth-child(1)');
    await p.waitForFunction(() => document.body.classList.contains('mode-site'), { timeout: 20000 });
    await p.waitForTimeout(800);
    const ov = await p.evaluate(() => ({
      kpis: document.querySelectorAll('#kpis .kpi').length,
      bars: document.querySelectorAll('#tblLanding .bar, #tblExit .bar').length,
      noTblPages: !document.getElementById('tblPages'),
      subTitle: (document.querySelector('#chartSub') && document.querySelector('#chartSub').closest('.card').querySelector('.ct').textContent) || '',
      deviceCharts: document.querySelectorAll('#chartDevice, #chartDevice2').length,
    }));
    check('overview_kpi_7', ov.kpis === 7, ov.kpis);
    check('landing_exit_no_bars', ov.bars === 0, ov.bars);
    check('overview_no_dup_pages_table', ov.noTblPages, ov.noTblPages);
    check('overview_no_hot_pages_card', !/热门页面/.test(await p.evaluate(() => document.getElementById('tab-overview').textContent)), '概览仍有热门页面');
    check('subdomain_title_no_lang', !/语言/.test(ov.subTitle), ov.subTitle.slice(0, 40));
    const alignDash = await p.evaluate(() => ({
      toolbarR: Math.round(document.querySelector('.toolbar').getBoundingClientRect().right),
      cardR: Math.round(document.querySelector('#kpis .kpi:last-child').getBoundingClientRect().right),
    }));
    check('dashboard_topbar_aligned', Math.abs(alignDash.toolbarR - alignDash.cardR) <= 1, alignDash);
    check('device_chart_single', ov.deviceCharts === 1, ov.deviceCharts);

    await p.click('#sidebar [data-act="nav-tab"][data-a1="visitors"]');
    await p.waitForTimeout(500);
    const noInquiry = await p.evaluate(() => !document.getElementById('inquiryCard') && !document.getElementById('inquiryChip'));
    check('visitors_no_inquiry_feature', noInquiry, noInquiry);
    const qbCount = await p.evaluate(() => document.querySelectorAll('.quick-block').length);
    check('quick_block_visible_for_suspect', qbCount >= 1, qbCount);
    if (qbCount >= 1) {
      await p.click('.quick-block');
      await p.waitForTimeout(700);
      const blocked = await p.evaluate(() => fetch('/api/admin/blocked?limit=50').then(r => r.json()));
      check('quick_block_adds_to_blocklist',
        (blocked.data || []).some(b => b.visitor === 'hp-bot-01'),
        (blocked.data || []).slice(0, 3));
      const qbAfter = await p.evaluate(() => document.querySelectorAll('.quick-block[data-a1="hp-bot-01"]').length);
      check('quick_block_removes_from_visitors', qbAfter === 0, qbAfter);
    }

    await p.click('#sidebar [data-act="nav-tab"][data-a1="content"]');
    await p.waitForTimeout(600);
    const ct = await p.evaluate(() => ({
      os: !!document.getElementById('chartOs'),
      device2: !!document.getElementById('chartDevice2'),
      pages3: !!document.getElementById('tblPages3'),
    }));
    check('content_has_os_chart', ct.os && !ct.device2 && ct.pages3, ct);

    await p.click('#sidebar [data-act="nav-tab"][data-a1="sources"]');
    await p.waitForTimeout(600);
    const src = await p.evaluate(() => ({
      refCards: document.querySelectorAll('#chartRef').length,
      catBars: document.querySelectorAll('#tblRefCat .bar').length,
      refBars: document.querySelectorAll('#tblRef .bar').length,
      sameCard: document.getElementById('chartRef').closest('.card') === document.getElementById('tblRefCat').closest('.card'),
    }));
    check('sources_single_card_no_bars', src.refCards === 1 && src.catBars === 0 && src.refBars === 0 && src.sameCard, src);

    // ---- 深色主题令牌 ----
    await p.click('#sidebar [data-act="nav-tab"][data-a1="overview"]');
    await p.waitForTimeout(400);
    await p.click('#btnTheme');
    await p.waitForTimeout(700);
    const dark = await p.evaluate(() => ({
      theme: document.documentElement.getAttribute('data-theme'),
      bg: getComputedStyle(document.body).backgroundColor,
      card: getComputedStyle(document.querySelector('.card')).backgroundColor,
    }));
    check('dark_tokens', dark.theme === 'dark' && dark.bg === 'rgb(3, 7, 18)' && dark.card === 'rgb(17, 24, 39)', dark);
    await p.click('#btnTheme');
    await p.waitForTimeout(500);
    const lightDash = await p.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      card: getComputedStyle(document.querySelector('.card')).backgroundColor,
    }));

    // ---- 设置中心：与看板同令牌 + 手动屏蔽表单 ----
    await p.goto(BASE + '/settings#blocked', { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(700);
    const st = await p.evaluate(() => ({
      bg: getComputedStyle(document.body).backgroundColor,
      card: getComputedStyle(document.querySelector('.s-card')).backgroundColor,
      navW: document.querySelector('.s-nav').getBoundingClientRect().width,
      blockForm: !!document.getElementById('blockVisitorId') && !!document.getElementById('btnBlockVisitor'),
    }));
    check('settings_matches_dashboard', st.bg === lightDash.bg && st.card === lightDash.card && st.navW === 224,
      { st, lightDash });
    check('settings_manual_block_ui', st.blockForm, st.blockForm);
    const alignSet = await p.evaluate(() => ({
      topR: Math.round(document.querySelector('.s-top-right').getBoundingClientRect().right),
      cardR: Math.round(document.querySelector('.s-card').getBoundingClientRect().right),
    }));
    check('settings_topbar_aligned', Math.abs(alignSet.topR - alignSet.cardR) <= 1, alignSet);
    const noLead = await p.evaluate(() => !document.getElementById('leadPatterns') && !/潜在目标访客/.test(document.body.textContent));
    check('settings_no_lead_rules', noLead, noLead);

    // ---- 英文模式：全站无可见中文 ----
    await p.evaluate(() => localStorage.setItem('sa_lang', 'en'));
    const scanChinese = async (label) => {
      const list = await p.evaluate(() => {
        const out = [];
        const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let n;
        while ((n = walk.nextNode())) {
          const t = (n.nodeValue || '').trim();
          if (!t || !/[\u4e00-\u9fff]/.test(t)) continue;
          const el = n.parentElement;
          if (!el || el.closest('script,style')) continue;
          let hidden = false;
          for (let e = el; e; e = e.parentElement) {
            const cs = getComputedStyle(e);
            if (cs.display === 'none' || cs.visibility === 'hidden') { hidden = true; break; }
          }
          if (!hidden && t !== '中') out.push(t.slice(0, 40));   // 语言按钮显示「中」为预期
        }
        return out;
      });
      check('en_no_chinese_' + label, list.length === 0, list.slice(0, 6));
    };
    await p.goto(BASE + '/#sites', { waitUntil: 'domcontentloaded' });
    await p.waitForSelector('#homeView .so-site');
    await p.waitForTimeout(400);
    await scanChinese('home');
    await p.click('#homeView .so-site:nth-child(1)');
    await p.waitForFunction(() => document.body.classList.contains('mode-site'));
    for (const tab of ['overview', 'visitors', 'content', 'perf', 'sources', 'realtime']) {
      await p.click('#sidebar [data-act="nav-tab"][data-a1="' + tab + '"]');
      await p.waitForTimeout(600);
      await scanChinese('tab_' + tab);
    }
    await p.goto(BASE + '/settings#sites', { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(600);
    await scanChinese('settings');

    // ---- 菜单与跳转逻辑：aria-expanded / 非法页签 / 未知站点 / viewer 回退 ----
    await p.evaluate(() => localStorage.setItem('sa_lang', 'zh'));
    await p.goto(BASE + '/#site=alpha-example.com&tab=overview', { waitUntil: 'domcontentloaded' });
    await p.waitForFunction(() => document.body.classList.contains('mode-site'));
    await p.waitForTimeout(400);
    await p.click('#btnUserMenu');
    const menuOpen = await p.evaluate(() => ({
      shown: getComputedStyle(document.getElementById('userMenu')).display,
      aria: document.getElementById('btnUserMenu').getAttribute('aria-expanded'),
    }));
    await p.click('#btnUserMenu');
    const menuClosed = await p.evaluate(() => document.getElementById('btnUserMenu').getAttribute('aria-expanded'));
    check('usermenu_aria_toggle', menuOpen.shown === 'block' && menuOpen.aria === 'true' && menuClosed === 'false',
      { menuOpen, menuClosed });

    await p.goto(BASE + '/#site=alpha-example.com&tab=not-a-tab', { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(600);
    const badTab = await p.evaluate(() => ({ hash: location.hash, tab: window.currentTab, shown: getComputedStyle(document.getElementById('tab-overview')).display }));
    check('invalid_tab_fallback', badTab.tab === 'overview' && badTab.shown === 'block' && /tab=overview/.test(badTab.hash), badTab);

    // 用 replaceState 注入未知站点深链（不触发 hashchange），再 reload 走首次加载分支
    await p.evaluate(() => history.replaceState(null, '', location.pathname + '#site=unknown-site.invalid&tab=overview'));
    await p.reload({ waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(800);
    const badSite = await p.evaluate(() => ({ hash: location.hash, site: window.currentSite }));
    check('unknown_site_fallback', badSite.site === 'alpha-example.com' && /site=alpha-example\.com/.test(badSite.hash), badSite);

    // viewer 直访管理员区块 → 回退首个可见区块 #account
    const viewer = await p.evaluate(() => fetch('/api/admin/users', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: 'viewer1', password: 'viewer12345', role: 'viewer' })
    }).then(r => r.json()));
    check('viewer_created', viewer && viewer.status === true, viewer);
    // 管理员会话先退出，再以 viewer 身份登录（/login 已登录会自动跳回首页）
    await p.evaluate(() => fetch('/api/logout', { method: 'POST', credentials: 'same-origin' }));
    await p.goto(BASE + '/login', { waitUntil: 'domcontentloaded' });
    await p.fill('#u', 'viewer1'); await p.fill('#p', 'viewer12345'); await p.click('#go');
    await p.waitForURL(u => !u.pathname.includes('/login'), { timeout: 20000 });
    await p.waitForFunction(() => window.currentUser && window.currentUser.role === 'viewer', { timeout: 15000 });
    await p.goto(BASE + '/settings#sites', { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(700);
    const vNav = await p.evaluate(() => ({
      hash: location.hash,
      on: Array.from(document.querySelectorAll('.s-nav-i.on')).map(a => a.getAttribute('href')),
    }));
    check('viewer_settings_fallback', vNav.hash === '#account' && vNav.on[0] === '#account', vNav);
    await p.goto(BASE + '/#site=alpha-example.com&tab=visitors', { waitUntil: 'domcontentloaded' });
    await p.waitForTimeout(700);
    const viewerQb = await p.evaluate(() => ({
      suspect: document.querySelectorAll('.suspect-badge').length,
      qb: document.querySelectorAll('.quick-block').length,
    }));
    check('viewer_no_quick_block', viewerQb.suspect >= 1 && viewerQb.qb === 0, viewerQb);

    // ---- 窄屏无溢出 ----
    await p.evaluate(() => localStorage.setItem('sa_lang', 'zh'));
    await p.setViewportSize({ width: 390, height: 844 });
    await p.goto(BASE + '/#sites', { waitUntil: 'domcontentloaded' });
    await p.waitForSelector('#homeView .so-site');
    await p.waitForTimeout(400);
    const mob = await p.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }));
    check('mobile_no_overflow', mob.sw <= mob.iw + 2, mob);

    check('no_js_errors', errs.length === 0, errs.slice(0, 5));
  } catch (e) {
    console.log('FATAL ' + (e && e.stack || e));
    results.push(['fatal', false]);
  } finally {
    try { if (browser) await browser.close(); } catch (e) {}
    try { srv.kill(); } catch (e) {}
    try { fs.rmSync(TMP, { recursive: true, force: true }); } catch (e) {}
  }
  const fails = results.filter(r => !r[1]).map(r => r[0]);
  console.log('RESULT ' + (fails.length ? 'FAIL ' + JSON.stringify(fails) : 'ALL PASS') + ' (' + results.length + ' checks)');
  process.exit(fails.length ? 1 : 0);
})();
