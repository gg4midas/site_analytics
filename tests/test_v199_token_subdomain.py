# -*- coding: utf-8 -*-
"""v1.9.14 回归：启用站点令牌后，主域令牌必须覆盖全部子域 hostname（www./de./…）；
    无令牌 / 错令牌一律 403，不再因「已知站点宽松模式」被绕过；未启用令牌的已知站点仍放行。"""
import json, os, socket, sqlite3, subprocess, sys, tempfile, time
import urllib.error, urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_CAND = [os.path.join(_HERE, '..', 'app.py'),
         os.path.join(_HERE, 'site_analytics', 'app.py')]
APP = os.environ.get('SA_APP_PATH') or next((p for p in _CAND if os.path.isfile(p)), _CAND[0])
PY = sys.executable
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
KEY = 'ROOTKEY_1234567890abcd'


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
        print(('PASS ' if ok else 'FAIL ') + name + ((' | ' + str(extra)) if extra != '' else ''))

    port = free_port()
    datadir = tempfile.mkdtemp(prefix='sa_v199tok_')
    subprocess.run([PY, APP, '--data-dir', datadir, '--create-admin', 'tokadm', 'pass12345'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT, timeout=30)
    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(os.path.join(datadir, 'events.db'))
    conn.execute("INSERT INTO sites(site,label,created,site_key) VALUES('example.com','Example',?,?)", (now_ms, KEY))
    conn.execute("INSERT INTO sites(site,label,created,site_key) VALUES('nokey.com','NoKey',?,'')", (now_ms,))
    # 历史事件：证明「已有数据」本身不再成为绕过令牌的理由
    conn.execute("INSERT INTO events(site,visitor,session,ts,type,path) VALUES('www.example.com','old1','s0',?,'pageview','/')", (now_ms - 3600 * 1000,))
    conn.execute("INSERT INTO events(site,visitor,session,ts,type,path) VALUES('legacy.com','old2','s0',?,'pageview','/')", (now_ms - 3600 * 1000,))
    conn.commit(); conn.close()

    proc = subprocess.Popen([PY, APP, '--host', '127.0.0.1', '--port', str(port), '--data-dir', datadir],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = 'http://127.0.0.1:%d' % port
    try:
        assert wait_port(port), '服务未启动'

        def post_event(site, vis, extra=None):
            ev = {'site': site, 'visitor': vis, 'session': 's_' + vis, 'type': 'pageview', 'path': '/'}
            if extra:
                ev.update(extra)
            req = urllib.request.Request(base + '/api/event', method='POST', data=json.dumps(ev).encode(),
                                         headers={'Content-Type': 'application/json', 'User-Agent': UA})
            try:
                r = urllib.request.urlopen(req, timeout=15)
                return r.status, json.loads(r.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                raw = e.read().decode('utf-8', 'replace')
                try:
                    return e.code, json.loads(raw)
                except Exception:
                    return e.code, raw

        def get_event(qs):
            req = urllib.request.Request(base + '/api/event?' + qs, headers={'User-Agent': UA})
            try:
                r = urllib.request.urlopen(req, timeout=15)
                return r.status, json.loads(r.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode('utf-8', 'replace')

        # 1) 启用了令牌的主域：子域无令牌 / 错令牌 403；正确令牌 200（id 或 key 字段均可）
        c, j = post_event('www.example.com', 'v1')
        check('www_no_token_403', c == 403, (c, j))
        c, j = post_event('www.example.com', 'v2', {'id': 'WRONG_TOKEN_1234567890'})
        check('www_wrong_token_403', c == 403, (c, j))
        c, j = post_event('www.example.com', 'v3', {'id': KEY})
        check('www_right_token_200', c == 200 and j.get('status') is True, (c, j))
        c, j = post_event('de.example.com', 'v4', {'key': KEY})
        check('de_key_alias_200', c == 200 and j.get('status') is True, (c, j))
        c, j = post_event('fr.example.com', 'v5', {'id': 'x'})
        check('fr_wrong_token_403', c == 403, (c, j))

        # 2) 主域 apex 同样必须带令牌
        c, j = post_event('example.com', 'v6')
        check('apex_no_token_403', c == 403, (c, j))
        c, j = post_event('example.com', 'v7', {'id': KEY})
        check('apex_right_token_200', c == 200 and j.get('status') is True, (c, j))

        # 3) 未启用令牌的已知站点（sites 行 key 为空）：宽松模式仍放行；其子域按主域也视为已知
        c, j = post_event('nokey.com', 'v8')
        check('nokey_apex_loose_200', c == 200 and j.get('status') is True, (c, j))
        c, j = post_event('www.nokey.com', 'v9')
        check('nokey_sub_loose_200', c == 200 and j.get('status') is True, (c, j))

        # 4) 只在 events 有历史数据的已知站点仍宽松放行；未知域名仍拒绝
        c, j = post_event('legacy.com', 'v10')
        check('legacy_loose_200', c == 200 and j.get('status') is True, (c, j))
        c, j = post_event('unknown.org', 'v11')
        check('unknown_no_token_403', c == 403, (c, j))
        c, j = post_event('unknown.org', 'v12', {'id': KEY})
        check('unknown_any_key_403', c == 403, (c, j))

        # 5) GET 兜底（Image beacon）同样校验：带 id 200，不带 403
        c, j = get_event('site=www.example.com&visitor=v13&session=s13&type=pageview&path=/')
        check('get_no_token_403', c == 403, (c, j))
        c, j = get_event('site=www.example.com&visitor=v14&session=s14&type=pageview&path=/&id=' + KEY)
        check('get_right_token_200', c == 200 and j.get('status') is True, (c, j))

        # 6) 落库核对：www.example.com 仅多了带令牌的 v3/v14（+历史 old1），未落无令牌请求
        cc = sqlite3.connect(os.path.join(datadir, 'events.db'))
        vis = sorted(r[0] for r in cc.execute("SELECT visitor FROM events WHERE site='www.example.com'").fetchall())
        cc.close()
        check('db_only_authorized_stored', vis == ['old1', 'v14', 'v3'], vis)
    finally:
        try:
            proc.terminate(); proc.wait(timeout=5)
        except Exception:
            try: proc.kill()
            except Exception: pass
        import shutil
        shutil.rmtree(datadir, ignore_errors=True)

    fails = [n for n, ok in results if not ok]
    print('RESULT: %s (%d/%d)' % ('PASS' if not fails else 'FAIL', len(results) - len(fails), len(results)))
    if fails:
        sys.exit(1)


if __name__ == '__main__':
    main()
