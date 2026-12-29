# -*- coding: utf-8 -*-
"""v1.9.8 回归：日汇总 CSV 单日/分时导出的时间列与表头、头像菜单入口语义。"""
import csv, datetime, io, json, os, socket, sqlite3, subprocess, sys, tempfile, time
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

    # 0) 静态：头像菜单 = 设置中心 / 账户安全 / 退出登录（不再用「用户管理」泛指设置中心）
    html = open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    check('menu_settings', 'data-act="settings-link"' in html and 'data-i18n="设置中心"' in html)
    check('menu_account', 'data-act="settings-link" data-a1="#account"' in html and 'data-i18n="账户安全"' in html)
    check('menu_logout', 'data-act="logout"' in html and 'data-i18n="退出登录"' in html)
    check('menu_no_users_item', 'data-act="users"' not in html and 'data-act="mypwd"' not in html)
    check('html_has_settings_link', 'data-act="settings-link"' in html)

    # 1) 起服务 + 写事件（今天 10 点 3 次 PV / 2 位访客）
    port = free_port()
    datadir = tempfile.mkdtemp(prefix='sa_v198_')
    subprocess.run([PY, APP, '--data-dir', datadir, '--create-admin', 'exportadm', 'pass12345'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=30)
    proc = subprocess.Popen([PY, APP, '--host', '127.0.0.1', '--port', str(port),
                             '--data-dir', datadir],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = 'http://127.0.0.1:%d' % port
    try:
        assert wait_port(port), '服务未启动'
        db = os.path.join(datadir, 'events.db')
        # 用「当前小时」分桶：固定 10:05 在上午 10 点前会是未来时间被窗口排除（测试随时可跑）
        now_bj = datetime.datetime.now(BJ)
        hbase = now_bj.replace(minute=0, second=0, microsecond=0)
        if (now_bj - hbase).total_seconds() < 6:
            time.sleep(6)
            now_bj = datetime.datetime.now(BJ)
            hbase = now_bj.replace(minute=0, second=0, microsecond=0)
        t1 = int(hbase.timestamp() * 1000) + 1000
        rows = [
            ('example.com', 'va', 'sa', t1, 'pageview', '/a'),
            ('example.com', 'vb', 'sb', t1 + 1000, 'pageview', '/b'),
            ('example.com', 'va', 'sa', t1 + 2000, 'pageview', '/c'),
        ]
        conn = sqlite3.connect(db)
        conn.executemany("INSERT INTO events(site,visitor,session,ts,type,path) VALUES(?,?,?,?,?,?)", rows)
        conn.commit(); conn.close()

        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        op.addheaders = [('User-Agent', 'Mozilla/5.0 RegressionCheck')]

        def req(path, method='GET', body=None):
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(base + path, method=method, data=data,
                                       headers={'Content-Type': 'application/json'} if data else {})
            try:
                resp = op.open(r, timeout=15)
                return resp.status, resp.read(), dict(resp.headers)
            except urllib.error.HTTPError as e:
                return e.code, e.read(), dict(e.headers)

        c, raw, _ = req('/api/login', 'POST', {'username': 'exportadm', 'password': 'pass12345'})
        check('login_200', c == 200, raw[:80])
        c, raw, _ = req('/api/admin/settings', 'POST', {'export_enabled': True})
        check('enable_export', c == 200 and b'"status": true' in raw or b'"status":true' in raw, raw[:80])

        # 2) 单日导出：分时 → 表头「时间(Time)」+ 首列完整 YYYY-MM-DD HH:00
        c, raw, hdr = req('/api/export?type=daily&site=example.com&range=today')
        check('export_today_200', c == 200, c)
        check('export_today_ct', 'text/csv' in (hdr.get('Content-Type') or ''), hdr.get('Content-Type'))
        text = raw.decode('utf-8-sig')
        parsed = list(csv.reader(io.StringIO(text)))
        check('export_today_header', parsed and parsed[0] == ['时间(Time)', '浏览量(PV)', '独立访客(UV)'], parsed[:1])
        data_rows = [r for r in parsed[1:] if len(r) >= 3]
        check('export_today_rows_nonempty', len(data_rows) >= 1)
        bad = [r[0] for r in data_rows if len(r[0]) != 16 or r[0][10] != ' ']
        check('export_today_first_col_datetime', not bad, bad[:3])
        target = hbase.strftime('%Y-%m-%d %H:00')
        hit = [r for r in data_rows if r[0] == target]
        check('export_today_hour_row', bool(hit) and hit[0][1] == '3' and hit[0][2] == '2', hit[:1])
        # 其它小时行必须为 0/0（数据只写入 10 点）
        other = [r for r in data_rows if r[0] != target and (r[1] != '0' or r[2] != '0')]
        check('export_today_other_hours_zero', not other, other[:2])

        # 3) 多日导出：仍为按日三列「日期(Date)」
        c, raw, hdr = req('/api/export?type=daily&site=example.com&range=7days')
        check('export_7d_200', c == 200)
        parsed = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
        check('export_7d_header', parsed and parsed[0] == ['日期(Date)', '浏览量(PV)', '独立访客(UV)'], parsed[:1])
        drow = [r for r in parsed[1:] if len(r) >= 3 and r[0] == now_bj.strftime('%Y-%m-%d')]
        check('export_7d_today_row', bool(drow) and drow[0][1] == '3' and drow[0][2] == '2', drow[:1])
        check('export_7d_date_only', all(len(r[0]) == 10 for r in parsed[1:] if r), [r[0] for r in parsed[1:] if len(r[0]) != 10][:2])

        # 4) /api/stats 今日分时项含 time 字段（前端不受影响，导出可依赖）
        c, raw, _ = req('/api/stats?site=example.com&range=today')
        st = json.loads(raw)
        d0 = (st.get('data') or {}).get('daily') or []
        check('stats_hourly_has_time', bool(d0) and 'time' in d0[0] and d0[0].get('label') is not None, d0[:1])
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
