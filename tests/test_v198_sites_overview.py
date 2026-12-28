# -*- coding: utf-8 -*-
"""v1.9.8 回归：概览页「多站点数据一览」接口（/api/sites/overview）与前端挂载点。"""
import datetime, json, os, socket, sqlite3, subprocess, sys, tempfile, time
import urllib.error, urllib.request, http.cookiejar

_HERE = os.path.dirname(os.path.abspath(__file__))
_CAND = [os.path.join(_HERE, '..', 'app.py'),
         os.path.join(_HERE, 'site_analytics', 'app.py')]
APP = os.environ.get('SA_APP_PATH') or next((p for p in _CAND if os.path.isfile(p)), _CAND[0])
ROOT = os.path.dirname(APP)
PY = sys.executable
BJ = datetime.timezone(datetime.timedelta(hours=8))


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


def wait_port(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(('127.0.0.1', port), 0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    results = []
    def check(name, ok, extra=''):
        results.append((name, bool(ok)))
        print(('PASS ' if ok else 'FAIL ') + name + ((' | ' + str(extra)) if extra else ''))

    # 0) 静态：概览页卡片 + 前端函数 + i18n 键
    html = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    appjs = open(os.path.join(ROOT, 'static', 'app.js'), encoding='utf-8').read()
    i18n = open(os.path.join(ROOT, 'static', 'i18n.js'), encoding='utf-8').read()
    css = open(os.path.join(ROOT, 'static', 'style.css'), encoding='utf-8').read()
    check('html_home_view', 'id="homeView"' in html and 'id="sitesOverview"' in html)
    check('html_home_before_tabs', html.index('id="homeView"') < html.index('id="tab-overview"'))
    check('html_no_overview_card_in_tab', 'sitesOverviewCard' not in html and html.count('id="sitesOverview"') == 1)
    check('html_back_all', 'id="btnAllSites"' in html and 'data-act="all-sites"' in html)
    # v1.11.0：旧首屏导航条 #navHome 已移除；新左侧栏使用 data-act="nav-home" 属正常功能
    check('html_no_nav_home', 'navHome' not in html and 'id="navHome"' not in html and 'id="navLeft"' in html)
    check('html_body_home_default', '<body class="mode-home">' in html)
    for fn in ('loadSitesOverview', 'renderSitesOverview', 'pickSite', "case 'pick-site'",
               'enterHome', 'enterSite', 'routeFromHash', 'parseHash', 'hashForSite', 'goHome'):
        check('js_has_' + fn, fn in appjs)
    check('js_hashchange', "addEventListener('hashchange'" in appjs)
    check('js_update_hash_for_tab', 'updateHashForTab(tab);' in appjs)
    for k in ('你的网站', '所有站点', '返回所有站点', '站点与埋点设置',
              '合计', '报告', '当前', '暂无站点数据', '点击切换到该站点'):
        check('i18n_' + k, ("'%s'" % k) in i18n or ('"%s"' % k) in i18n)
    check('css_so_rules', '.so-summary' in css and '.so-site' in css and '.so-trend' in css and '.so-site.cur' in css)
    check('css_two_level_nav', '.back-all' in css and 'body.mode-site .back-all{display:inline-flex}' in css
          and 'body.mode-home #sitePicker{display:none}' in css and 'body.mode-home #homeView{display:block}' in css
          and 'body.mode-home #nav{display:none}' in css)

    # 1) 起服务（--create-admin 会创建后退出，需分两步）
    port = free_port()
    datadir = tempfile.mkdtemp(prefix='sa_v198ov_')
    subprocess.run([PY, APP, '--data-dir', datadir, '--create-admin', 'ovadm', 'pass12345'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=30)
    proc = subprocess.Popen([PY, APP, '--host', '127.0.0.1', '--port', str(port),
                             '--data-dir', datadir],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = 'http://127.0.0.1:%d' % port
    try:
        assert wait_port(port), '服务未启动'
        db = os.path.join(datadir, 'events.db')
        now_bj = datetime.datetime.now(BJ)
        hbase = now_bj.replace(minute=0, second=0, microsecond=0)
        if (now_bj - hbase).total_seconds() < 6:
            time.sleep(6)
            now_bj = datetime.datetime.now(BJ)
            hbase = now_bj.replace(minute=0, second=0, microsecond=0)
        t10 = int(hbase.timestamp() * 1000) + 1000
        t10b = t10 + 2000
        yday = int((now_bj - datetime.timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0).timestamp() * 1000)
        rows = [
            ('www.example.com', 'va', 'sa', t10, 'pageview', '/a'),
            ('blog.example.com', 'vb', 'sb', t10b, 'pageview', '/b'),
            ('www.example.com', 'va', 'sa', t10b + 1000, 'pageview', '/c'),
            ('other.org', 'vc', 'sc', t10, 'pageview', '/x'),
            ('www.example.com', 'va', 'sa', yday, 'pageview', '/old'),
        ]
        conn = sqlite3.connect(db)
        conn.executemany("INSERT INTO events(site,visitor,session,ts,type,path) VALUES(?,?,?,?,?,?)", rows)
        conn.commit(); conn.close()

        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        op.addheaders = [('User-Agent', 'Mozilla/5.0 RegressionCheck')]

        def req(path, method='GET', body=None, opener=None):
            op2 = opener or op
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(base + path, method=method, data=data,
                                       headers={'Content-Type': 'application/json'} if data else {})
            try:
                resp = op2.open(r, timeout=15)
                return resp.status, resp.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()

        # 未登录 401
        c, raw = req('/api/sites/overview?range=today', opener=urllib.request.build_opener())
        check('unauth_401', c == 401, c)

        c, raw = req('/api/login', 'POST', {'username': 'ovadm', 'password': 'pass12345'})
        check('login_200', c == 200, raw[:80])

        # 单日（hour 粒度）
        c, raw = req('/api/sites/overview?range=today')
        j = json.loads(raw)
        d = j.get('data') or {}
        sites = {s['site']: s for s in d.get('sites', [])}
        check('overview_200', c == 200 and j.get('status') is True)
        check('overview_granularity_hour', d.get('granularity') == 'hour', d.get('granularity'))
        check('overview_fold_subdomains', 'example.com' in sites and sites['example.com']['pv'] == 3 and sites['example.com']['uv'] == 2, sites.get('example.com'))
        check('overview_other_site', 'other.org' in sites and sites['other.org']['pv'] == 1 and sites['other.org']['uv'] == 1, sites.get('other.org'))
        check('overview_no_www_key', 'www.example.com' not in sites and 'blog.example.com' not in sites)
        # v1.9.13：首屏站点顺序跟随设置中心「站点与埋点」排序（不再按 PV 降序重排）
        c, raw = req('/api/site/reorder', 'POST', {'order': ['other.org', 'example.com']})
        check('reorder_api_ok', c == 200 and (json.loads(raw).get('status') is True), raw[:80])
        c, raw = req('/api/sites/overview?range=today')
        d2 = json.loads(raw).get('data') or {}
        check('overview_order_follows_settings', [x['site'] for x in d2.get('sites', [])] == ['other.org', 'example.com'],
              [x['site'] for x in d2.get('sites', [])])
        check('overview_other_pv_still_right', d2.get('sites') and d2['sites'][0]['pv'] == 1 and d2['sites'][1]['pv'] == 3,
              [x['pv'] for x in d2.get('sites', [])])
        d = d2
        ex = sites.get('example.com') or {}
        # v1.9.10 新字段：summary 四个窗口 + 每站 today/yesterday/last7/bounce
        sm = d.get('summary') or {}
        check('overview_summary_keys', all(k in sm for k in ('range', 'today', 'yesterday', 'last7')), list(sm.keys()))
        check('overview_summary_range', (sm.get('range') or {}).get('pv') == 4 and (sm.get('range') or {}).get('uv') == 3,
              sm.get('range'))
        check('overview_summary_today', (sm.get('today') or {}).get('pv') == 4 and (sm.get('yesterday') or {}).get('pv') == 1,
              [sm.get('today'), sm.get('yesterday')])
        check('overview_summary_last7', (sm.get('last7') or {}).get('pv') == 5, sm.get('last7'))
        check('overview_site_windows', (ex.get('today') or {}).get('pv') == 3 and (ex.get('yesterday') or {}).get('pv') == 1
              and (ex.get('last7') or {}).get('pv') == 4, [ex.get('today'), ex.get('yesterday'), ex.get('last7')])
        check('overview_bounce_numeric', isinstance(ex.get('bounce'), (int, float)) and 0 <= ex.get('bounce') <= 100, ex.get('bounce'))
        labels = d.get('bucket_labels') or []
        check('overview_trend_len', len(ex.get('trend') or []) == len(labels) and len(labels) > 0, (len(ex.get('trend') or []), len(labels)))
        check('overview_trend_sum', sum(ex.get('trend') or []) == ex.get('pv') and sum(ex.get('trend_uv') or []) == ex.get('uv'))
        hlabel = hbase.strftime('%Y-%m-%d %H:00')
        if hlabel in labels:
            idx = labels.index(hlabel)
            check('overview_trend_hour_bucket', ex['trend'][idx] == 3 and ex['trend_uv'][idx] == 2, (ex['trend'][idx], ex['trend_uv'][idx]))
        else:
            check('overview_trend_hour_bucket', False, 'missing %s' % hlabel)

        # 多日（day 粒度）
        c, raw = req('/api/sites/overview?range=7days')
        j7 = json.loads(raw)
        d7 = j7.get('data') or {}
        s7 = {s['site']: s for s in d7.get('sites', [])}
        check('overview_7d_granularity_day', d7.get('granularity') == 'day' and len(d7.get('bucket_labels') or []) == 7,
              (d7.get('granularity'), len(d7.get('bucket_labels') or [])))
        check('overview_7d_example_pv4', s7.get('example.com', {}).get('pv') == 4 and s7.get('example.com', {}).get('uv') == 2,
              s7.get('example.com'))
        check('overview_7d_trend_sum', sum(s7.get('example.com', {}).get('trend') or []) == 4)
    finally:
        try:
            proc.terminate(); proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        import shutil
        shutil.rmtree(datadir, ignore_errors=True)

    fails = [n for n, ok in results if not ok]
    print('RESULT: %s (%d/%d)' % ('PASS' if not fails else 'FAIL', len(results) - len(fails), len(results)))
    if fails:
        sys.exit(1)


if __name__ == '__main__':
    main()
