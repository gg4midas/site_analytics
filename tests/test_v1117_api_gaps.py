# -*- coding: utf-8 -*-
"""v1.11.7 回归：补齐此前零覆盖的端点与场景
- /api/months（月份列表）
- /api/recent（实时监控）
- /api/admin/block → /api/admin/blocked → /api/admin/unblock（手动屏蔽闭环）
- /api/admin/delete-visitor（DSR 接口层）
- /api/export?type=visitors（访客明细 CSV）
"""
import csv, datetime, io, json, os, socket, sqlite3, subprocess, sys, tempfile, time
import urllib.error, urllib.request, http.cookiejar

_HERE = os.path.dirname(os.path.abspath(__file__))
_CAND = [os.path.join(_HERE, '..', 'app.py'),
         os.path.join(_HERE, 'site_analytics', 'app.py')]
APP = os.environ.get('SA_APP_PATH') or next((p for p in _CAND if os.path.isfile(p)), _CAND[0])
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

    port = free_port()
    datadir = tempfile.mkdtemp(prefix='sa_v1117_')
    subprocess.run([PY, APP, '--data-dir', datadir, '--create-admin', 'gapadm', 'pass12345'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=30)
    proc = subprocess.Popen([PY, APP, '--host', '127.0.0.1', '--port', str(port),
                             '--data-dir', datadir],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = 'http://127.0.0.1:%d' % port
    try:
        assert wait_port(port), '服务未启动'
        db = os.path.join(datadir, 'events.db')
        now = datetime.datetime.now(BJ)
        now_ms = int(now.timestamp() * 1000)
        old_ms = int((now - datetime.timedelta(days=40)).timestamp() * 1000)
        rows = [
            ('www.example.com', 'v1', 's1', now_ms - 60000, 'pageview', '/a', 'https://www.google.com/'),
            ('www.example.com', 'v1', 's1', now_ms - 50000, 'pageview', '/b', ''),
            ('www.example.com', 'v2', 's2', now_ms - 40000, 'pageview', '/a', ''),
            ('www.example.com', 'v2', 's2', now_ms - 30000, 'pagehide', '/a', ''),
            ('www.example.com', 'v3', 's3', old_ms, 'pageview', '/old', ''),
        ]
        conn = sqlite3.connect(db)
        conn.executemany(
            "INSERT INTO events(site,visitor,session,ts,type,path,ref) VALUES(?,?,?,?,?,?,?)", rows)
        conn.commit(); conn.close()

        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        op.addheaders = [('User-Agent', 'Mozilla/5.0 RegressionCheck')]

        def req(path, method='GET', body=None, opener=None, raw=False):
            op2 = opener or op
            data = json.dumps(body).encode() if body is not None else None
            r = urllib.request.Request(base + path, method=method, data=data,
                                       headers={'Content-Type': 'application/json'} if data else {})
            try:
                resp = op2.open(r, timeout=15)
                return resp.status, (resp.read() if raw else resp.read())
            except urllib.error.HTTPError as e:
                return e.code, e.read()

        c, raw = req('/api/login', 'POST', {'username': 'gapadm', 'password': 'pass12345'})
        check('login_200', c == 200, raw[:80])

        # ---------- 1) /api/months ----------
        c, raw = req('/api/months?site=example.com')
        j = json.loads(raw)
        months = j.get('data') or []
        cur_ym = now.strftime('%Y-%m')
        old_ym = (now - datetime.timedelta(days=40)).strftime('%Y-%m')
        check('months_200', c == 200 and j.get('status') is True, raw[:80])
        check('months_has_current', cur_ym in months, months)
        check('months_has_old', old_ym in months, months)

        # ---------- 2) /api/recent ----------
        c, raw = req('/api/recent?site=example.com&window=10&limit=50')
        j = json.loads(raw)
        rows_r = j.get('rows') or j.get('data') or []
        check('recent_200', c == 200 and j.get('status') is True, raw[:120])
        check('recent_nonempty', len(rows_r) >= 2, len(rows_r))   # 按访客聚合，窗口内 v1/v2 两人
        check('recent_has_visitor', all('visitor' in r for r in rows_r[:1]), rows_r[:1])

        # ---------- 3) 手动屏蔽闭环 ----------
        c, raw = req('/api/stats?site=example.com&range=today')
        uv_before = (json.loads(raw).get('data') or {}).get('total_uv')
        c, raw = req('/api/admin/block', 'POST', {'visitor': 'v2', 'site': 'www.example.com', 'reason': '回归测试'})
        check('block_200', c == 200 and json.loads(raw).get('status') is True, raw[:80])
        c, raw = req('/api/admin/blocked?limit=50')
        blocked = json.loads(raw).get('data') or []
        check('blocked_list_has_v2', any(b.get('visitor') == 'v2' for b in blocked), blocked[:2])
        c, raw = req('/api/stats?site=example.com&range=today')
        uv_after = (json.loads(raw).get('data') or {}).get('total_uv')
        check('block_excludes_from_stats', uv_after == uv_before - 1, '%s -> %s' % (uv_before, uv_after))
        c, raw = req('/api/admin/unblock', 'POST', {'visitor': 'v2'})
        check('unblock_200', c == 200 and json.loads(raw).get('status') is True, raw[:80])
        c, raw = req('/api/stats?site=example.com&range=today')
        uv_restored = (json.loads(raw).get('data') or {}).get('total_uv')
        check('unblock_restores_stats', uv_restored == uv_before, '%s -> %s' % (uv_before, uv_restored))

        # ---------- 4) DSR 接口层 ----------
        c, raw = req('/api/admin/delete-visitor', 'POST', {'visitor': 'v3'})
        j = json.loads(raw)
        check('dsr_200', c == 200 and j.get('status') is True, raw[:120])
        check('dsr_deleted_events', j.get('deleted_events') == 1, j.get('deleted_events'))
        c, raw = req('/api/admin/delete-visitor', 'POST', {'visitor': ''})
        check('dsr_missing_id_400', c == 400, c)

        # ---------- 5) CSV type=visitors ----------
        c, raw = req('/api/export?type=visitors&site=example.com&range=today')
        check('export_visitors_off_403', c == 403, c)
        c, raw = req('/api/admin/settings', 'POST', {'export_enabled': True})
        check('export_enable_200', c == 200, raw[:80])
        c, raw = req('/api/export?type=visitors&site=example.com&range=today', raw=True)
        check('export_visitors_200', c == 200, c)
        text = raw.decode('utf-8-sig')
        parsed = list(csv.reader(io.StringIO(text)))
        check('export_visitors_bom', raw[:3] == b'\xef\xbb\xbf', raw[:6])
        check('export_visitors_header',
              parsed and parsed[0][:3] == ['访客(Visitor)', '站点(Site)', '首次访问(First Seen)'], parsed[:1])
        check('export_visitors_rows', len(parsed) >= 2, len(parsed))

        allpass = all(ok for _, ok in results)
        print('RESULT:', 'ALL_PASS' if allpass else 'HAS_FAIL')
        return 0 if allpass else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == '__main__':
    sys.exit(main())
