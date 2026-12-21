/*
 * 站点流量统计 · 埋点脚本（first-party, 无第三方依赖）
 * 嵌入方式（放在 </body> 前）：
 *   <script src="https://你的分析域名/tracker.js" data-site="example.com" defer></script>
 * 进阶：若脚本被 WP 缓存/合并插件本地化分发，推荐用「动态注入 loader」部署（见 tracker-loader.html
 *      / 部署指南）：运行时创建 <script> 加载远程文件并显式带 data-endpoint，缓存插件在 HTML 输出阶段
 *      看不到外部 src，因此不会本地化，也无需在每个站点的插件里配 exclude。
 *      也可手动指定上报端点：data-endpoint="https://你的分析域名/api/event"
 * 防盗用（可选，每站点独立）：每个站点在面板「添加站点」时自动获得一个部署令牌，
 *   嵌入时通过 data-id 注入即可启用校验（推荐直接用面板自动生成的埋点代码，已含 data-id）：
 *   <script src="https://你的分析域名/tracker.js" data-site="example.com" data-id="站点令牌" defer></script>
 *   令牌随每次上报带回，服务端校验通过才落库；未带/错误令牌的陌生站点上报将被拒绝。
 *   令牌写在公开 JS 中，仅能挡「直接打 endpoint / 陌生域名盗用」这类常见滥用，并可随时轮换/吊销。
 * 说明：
 *   - 自动从当前页面读取 site（优先取脚本标签 data-site，否则用 location.hostname）
 *   - 多语言/分域名站点（如 WPML 一套代码、www/de/fr 多域名）：只须在共享模板部署一次本脚本、
 *     省略 data-site，tracker 会用当前访问域名(location.hostname)自动区分各语言站点，无需每域各部署一份
 *   - 生成稳定的访客 ID 与会话 ID（第一方 cookie：访客 1 年、会话 30 分钟滑动；跨同主域子域共享）
 *   - 上报 pageview（页面加载 / SPA 路由变更）与 pagehide（含停留时长）
 *   - 真实浏览器才执行 JS，爬虫 / 监控探针绝大多数不会触发，信噪比高
 *   - 隐私默认开启：默认尊重浏览器 DNT / GPC；可设 data-respect-dnt="false" 关闭该尊重。
 *     另支持退出（ssa_optout cookie + window.ssaOptOut()/ssaOptIn()）与同意门控
 *     data-require-consent="true"（需页面先置 window.ssaConsent = true 才上报）。
 */
(function () {
  'use strict';

  // 幂等：同一页面重复嵌入/重复加载只执行一次（__ssa 在脚本末尾赋值，完成后即拦截后续副本）
  if (window.__ssa) return;

  // 查找自身脚本标签
  function selfTag() {
    if (document.currentScript) return document.currentScript;
    var s = document.getElementsByTagName('script');
    for (var i = 0; i < s.length; i++) {
      if (/tracker(\.min)?\.js(\?|$)/.test(s[i].src)) return s[i];
    }
    return null;
  }

  var tag = selfTag();
  var SITE = (tag && tag.getAttribute('data-site')) || location.hostname;
  var SITE_ID = (tag && (tag.getAttribute('data-id') || tag.getAttribute('data-key'))) || '';
  var ENDPOINT = (tag && tag.getAttribute('data-endpoint')) ||
                 (tag ? tag.src.split('/tracker')[0] : location.origin) + '/api/event';
  // 隐私默认开启：默认尊重 Do Not Track 与 Global Privacy Control；
  // 仅当显式 data-respect-dnt="false" 时才不理会这些信号（旧写法 data-respect-dnt="true" 仍兼容）。
  var RESPECT_PRIVACY = !(tag && tag.getAttribute('data-respect-dnt') === 'false');
  // 同意门控（可选）：data-require-consent="true" 时，需页面先把 window.ssaConsent 置为 true
  // （通常在 CMP 的「接受」回调里），否则不建 cookie、不发任何请求。
  var REQUIRE_CONSENT = !!(tag && tag.getAttribute('data-require-consent') === 'true');
  var DEBUG = !!(tag && tag.getAttribute('data-debug') === 'true');
  if (DEBUG) console.log('[tracker] site=' + SITE + ' endpoint=' + ENDPOINT);

  // 退出 / 重新加入：站点隐私页可放「退出访问统计」链接调用 window.ssaOptOut()；
  // 退出后写 ssa_optout=1（1 年），tracker 直接退出；window.ssaOptIn() 撤销。
  if (!window.ssaOptOut) {
    window.ssaOptOut = function () { try { writeCookie('ssa_optout', '1', 365 * 24 * 3600); } catch (e) {} };
    window.ssaOptIn = function () { try { writeCookie('ssa_optout', '', 0); } catch (e) {} };
  }

  // 退出 cookie / DNT / GPC / 未获同意 —— 任一命中直接退出（不写任何统计 cookie、不发请求）
  if (readCookie('ssa_optout')) return;
  if (RESPECT_PRIVACY && (navigator.doNotTrack === '1' || navigator.doNotTrack === 'yes' ||
      window.doNotTrack === '1' || navigator.globalPrivacyControl === true)) {
    return;
  }
  if (REQUIRE_CONSENT && window.ssaConsent !== true) return;

  // 无头 / 自动化浏览器（双重保险，服务端也会再过滤 UA）
  if (navigator.webdriver) return;

  var VKEY = 'ssa_visitor';
  var SKEY = 'ssa_session';

  function uid() {
    var s = (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));
    var h = 0;
    for (var i = 0; i < s.length; i++) { h = (h * 31 + s.charCodeAt(i)) >>> 0; }
    return h.toString(36) + s;
  }

  // ---- 跨子域共享：把访客/会话 ID 存到主域 cookie，使 www/de/fr 等同一主域下
  //      的不同语言站点能识别为同一访客（localStorage/sessionStorage 按 origin 隔离，
  //      会导致多语言站点把同一真实用户重复计数，UV/会话数虚高）。----
  function cookieDomain() {
    var h = (location.hostname || '').toLowerCase();
    if (h === 'localhost' || /^\d+(\.\d+){3}$/.test(h)) return '';   // 本机/纯 IP 无法跨域共享
    var parts = h.split('.');
    if (parts.length <= 2) return '';                               // 无子域/单标签，无需跨域
    return '.' + parts.slice(-2).join('.');                         // 取注册父域，如 .example.com
  }
  function readCookie(k) {
    var m = document.cookie.match(new RegExp('(?:^|; )' + k + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : '';
  }
  function writeCookie(k, v, maxAge) {
    var d = cookieDomain();
    // 合规：HTTPS 页面下加 Secure（本地 http 开发不加，否则写不进 cookie）
    var s = k + '=' + encodeURIComponent(v) + '; path=/; max-age=' + maxAge +
            '; SameSite=Lax' + (location.protocol === 'https:' ? '; Secure' : '') +
            (d ? ('; domain=' + d) : '');
    document.cookie = s;
  }

  function getVisitor() {
    try {
      var v = readCookie('ssa_visitor');
      if (v) return v;
      v = uid();
      writeCookie('ssa_visitor', v, 365 * 24 * 3600);   // 1 年，跨子域共享
      try { localStorage.setItem(VKEY, v); } catch (e) {}
      return v;
    } catch (e) { return uid(); }
  }

  function getSession() {
    try {
      var s = readCookie('ssa_session');
      if (s) { writeCookie('ssa_session', s, 1800); return s; }   // 滑动续期 30 分钟
      s = uid();
      writeCookie('ssa_session', s, 1800);
      try { sessionStorage.setItem(SKEY, s); } catch (e) {}
      return s;
    } catch (e) { return uid(); }
  }

  var visitor = getVisitor();
  var session = getSession();

  function send(ev) {
    ev.site = SITE;
    ev.visitor = visitor;
    ev.session = session;
    ev.ts = Date.now();
    ev.ua = navigator.userAgent;
    // v1.9.7 最小化：不再上报 lang / screen（服务端同样丢弃；旧嵌入多传的也会被忽略）
    if (SITE_ID) { ev.id = SITE_ID; ev.key = SITE_ID; }
    var body;
    try { body = JSON.stringify(ev); } catch (e) { return; }
    if (DEBUG) console.log('[tracker] send ->', ENDPOINT, ev);
    postFetch(body, ev, false);
  }

  // 优先 fetch(keepalive)：页面加载初期 sendBeacon 在部分浏览器/隐私扩展下不稳定会丢首屏 pageview
  function postFetch(body, ev, retried) {
    if (!window.fetch) { beaconFallback(body, ev); return; }
    try {
      var pr = fetch(ENDPOINT, { method: 'POST', body: body,
                                 headers: { 'Content-Type': 'application/json' }, keepalive: true });
      if (!pr || !pr.then) { beaconFallback(body, ev); return; }
      pr.then(function (r) {
        if (DEBUG) console.log('[tracker] POST status', r.status);
        if (r && r.status >= 500) throw new Error('server ' + r.status);
      }).catch(function (e) {
        // 生产模式也走兜底（原实现把 catch 包在 DEBUG 里，线上失败会静默丢事件）
        if (DEBUG) console.warn('[tracker] fetch failed', e);
        var queued = beaconFallback(body, ev);
        // sendBeacon 也未能排队且页面仍可见时，退避 1.2s 重试一次 fetch
        if (!queued && !retried && document.visibilityState === 'visible') {
          setTimeout(function () { postFetch(body, ev, true); }, 1200);
        }
      });
    } catch (e) { beaconFallback(body, ev); }
  }

  function beaconFallback(body, ev) {
    // sendBeacon 兜底（卸载时仍可靠）；返回 true 表示浏览器已接手排队
    if (navigator.sendBeacon) {
      try {
        if (navigator.sendBeacon(ENDPOINT, new Blob([body], { type: 'application/json' }))) {
          if (DEBUG) console.log('[tracker] beacon sent');
          return true;
        }
      } catch (e) { /* fallthrough */ }
    }
    // Image GET 兜底（字段以 query 传递）
    try {
      var qs = [];
      for (var k in ev) {
        if (ev.hasOwnProperty(k)) qs.push(encodeURIComponent(k) + '=' + encodeURIComponent(ev[k]));
      }
      var img = new Image();
      img.onerror = function () { if (DEBUG) console.warn('[tracker] image beacon failed'); };
      img.src = ENDPOINT + '?' + qs.join('&');
    } catch (e) { /* ignore */ }
    return false;
  }

  // ---- 页面视图与停留时长（v1.9.7）----
  // 每次 pageview（含 SPA / hash 路由变更）重置视图起点；每个视图最多上报一条 pagehide，
  // 避免 visibilitychange + pagehide 双发造成重复行（服务端另有 (session,path) MAX 去重兜底）。
  function curPath() { return location.pathname + location.search + (location.hash || ''); }
  var viewStart = Date.now();
  var viewPath = curPath();
  var viewSent = false;
  var viewCounted = false;   // 首个 pageview 是否已发

  function flushDuration() {
    if (viewSent) return;
    viewSent = true;
    var dur = Date.now() - viewStart;
    if (dur < 0) dur = 0;
    send({ type: 'pagehide', path: viewPath, duration: dur });
  }

  function pageview(isSpa) {
    var p = curPath();
    // SPA 路由未变（如 replaceState 规范同一 URL）不重复计 PV
    if (isSpa && viewCounted && p === viewPath) return;
    if (viewCounted && p !== viewPath) flushDuration();   // 切路由前补上一视图停留时长
    viewPath = p;
    viewStart = Date.now();
    viewSent = false;
    viewCounted = true;
    send({ type: 'pageview', path: p, ref: document.referrer || '' });
  }

  // 首屏上报
  if (document.readyState === 'complete' || document.readyState === 'interactive') {
    setTimeout(function () { pageview(false); }, 0);
  } else {
    window.addEventListener('DOMContentLoaded', function () { pageview(false); });
  }

  window.addEventListener('pagehide', flushDuration);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'hidden') flushDuration();
  });
  // bfcache 恢复：重新开始计时，允许恢复后再报一次停留
  window.addEventListener('pageshow', function (e) {
    if (e && e.persisted) { viewStart = Date.now(); viewSent = false; }
  });

  // SPA 路由变更（history.pushState / replaceState / popstate / hashchange）
  function hook(h) {
    var orig = history[h];
    if (!orig) return;
    history[h] = function () {
      var r = orig.apply(this, arguments);
      setTimeout(function () { pageview(true); }, 0);
      return r;
    };
  }
  hook('pushState'); hook('replaceState');
  window.addEventListener('popstate', function () { setTimeout(function () { pageview(true); }, 0); });
  window.addEventListener('hashchange', function () { setTimeout(function () { pageview(true); }, 0); });

  // ---- 页面性能（对齐 PageSpeed Insights 指标：FCP / LCP / TTFB / CLS / Speed Index） ----
  function collectPerf() {
    if (!('performance' in window) || !window.performance || !window.performance.getEntriesByType) return;
    var m = { fcp: 0, lcp: 0, cls: 0, ttfb: 0, speed_index: 0 };
    var nav = null;
    try {
      nav = window.performance.getEntriesByType('navigation')[0];
      if (nav && nav.responseStart && nav.requestStart) m.ttfb = (nav.responseStart - nav.requestStart) / 1000;
    } catch (e) {}
    try {
      if ('PerformanceObserver' in window) {
        try {
          new PerformanceObserver(function (list) {
            var es = list.getEntries();
            for (var i = 0; i < es.length; i++) {
              if (es[i].name === 'first-contentful-paint') m.fcp = es[i].startTime / 1000;
            }
          }).observe({ type: 'paint', buffered: true });
        } catch (e) {}
        try {
          new PerformanceObserver(function (list) {
            var es = list.getEntries();
            if (es.length) m.lcp = es[es.length - 1].startTime / 1000;
          }).observe({ type: 'largest-contentful-paint', buffered: true });
        } catch (e) {}
        try {
          new PerformanceObserver(function (list) {
            var es = list.getEntries();
            for (var i = 0; i < es.length; i++) {
              if (!es[i].hadRecentInput) m.cls += (es[i].value || 0);
            }
          }).observe({ type: 'layout-shift', buffered: true });
        } catch (e) {}
      }
    } catch (e) {}

    // Speed Index 估算：以「视觉完成度曲线下方面积」积分得到（浏览器端无法获取逐帧截图，
    // 用 FCP/LCP/TTFB 作为完成度拐点近似 Lighthouse 的 Speed Index，仅供趋势参考）。
    function computeSpeedIndex() {
      var end = 0;
      try { if (nav && nav.loadEventEnd) end = (nav.loadEventEnd - nav.startTime) / 1000; } catch (e) {}
      if (end <= 0) end = window.performance.now() / 1000;
      if (end <= 0) end = 1;
      var pts = [[0, 0]];
      if (m.ttfb > 0 && m.ttfb < end) pts.push([m.ttfb, 0]);
      if (m.fcp > 0 && m.fcp < end) pts.push([m.fcp, 0.10]);
      if (m.lcp > 0 && m.lcp < end) pts.push([m.lcp, 0.85]);
      pts.push([end, 1]);
      pts.sort(function (a, b) { return a[0] - b[0]; });
      var si = 0;
      for (var j = 1; j < pts.length; j++) {
        var t0 = pts[j - 1][0], v0 = pts[j - 1][1], t1 = pts[j][0], v1 = pts[j][1];
        if (t1 <= t0) continue;
        si += (1 - (v0 + v1) / 2) * (t1 - t0);   // 梯形积分：(1 - 完成度均值) × Δt
      }
      return si;
    }

    var sentFlag = false;
    function sendOnce() {
      if (sentFlag) return;
      sentFlag = true;
      m.speed_index = Math.round(computeSpeedIndex() * 1000) / 1000;
      send({ type: 'perf', path: location.pathname + location.search, meta: JSON.stringify(m) });
    }
    // 页面卸载前发送；若 3 秒内未卸载则主动发一次（捕获 LCP/CLS 终值）
    window.addEventListener('pagehide', sendOnce);
    setTimeout(sendOnce, 3000);
  }
  collectPerf();

  // 暴露调试接口（可选）
  window.__ssa = { site: SITE, visitor: visitor, session: session, endpoint: ENDPOINT, siteId: SITE_ID ? 'set' : 'unset' };
})();
