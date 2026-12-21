# -*- coding: utf-8 -*-
"""v1.9.7 合规第 2 批回归：字段最小化、CSV 导出开关/格式、DSR 硬删除、历史清洗、异常路径连接回收。"""
import os, sys, tempfile, shutil, sqlite3, time

_HERE = os.path.dirname(os.path.abspath(__file__))
_CAND = [os.path.join(_HERE, '..', 'app.py'),
         os.path.join(_HERE, 'site_analytics', 'app.py')]
APP = os.environ.get('SA_APP_PATH') or next((p for p in _CAND if os.path.isfile(p)), _CAND[0])
sys.path.insert(0, os.path.dirname(APP))
sys.dont_write_bytecode = True
import importlib.util
spec = importlib.util.spec_from_file_location('sa_app', APP)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
tmp = tempfile.mkdtemp(prefix='sa_v197_')
ok = True
try:
    # 1) 纯函数：_clean_ref 与 _csv_cell
    assert m._clean_ref('https://www.google.com/search?q=secret#frag') == 'https://www.google.com/search'
    assert m._clean_ref('http://example.com/a/b?token=1') == 'http://example.com/a/b'
    assert m._clean_ref('https://example.com') == 'https://example.com'
    assert m._clean_ref('javascript:alert(1)') == ''
    assert m._csv_cell('=cmd()') == "'=cmd()"
    assert m._csv_cell('a,b"c') == '"a,b""c"'
    assert m._csv_cell('line1\nline2') == 'line1 line2'
    print('PASS clean_ref / csv_cell')

    eng = m.StatEngine(data_dir=tmp, geo_db='', asn_db='')
    now = int(time.time() * 1000)

    # 2) 入库最小化：ref 去 query/fragment，lang/screen/ua 不落库
    assert eng.add_event({'site': 'example.com', 'visitor': 'v1', 'session': 's1', 'type': 'pageview',
                          'path': '/p?x=1', 'ref': 'https://www.google.com/search?q=secret#f',
                          'lang': 'zh-CN', 'screen': '1920x1080', 'ua': UA, 'ts': now}) is True
    c = sqlite3.connect(os.path.join(tmp, 'events.db'))
    r = c.execute("SELECT ref,lang,screen,ua,path,device,browser FROM events WHERE visitor='v1'").fetchone()
    assert r == ('https://www.google.com/search', '', '', '', '/p', '桌面', 'Chrome'), r
    print('PASS add_event 最小化入库')

    # 3) 导出开关：默认关闭，可切换
    assert eng.get_export_enabled() is False
    assert eng.set_export_enabled(True) is True and eng.get_export_enabled() is True
    assert eng.set_export_enabled(False) is False and eng.get_export_enabled() is False
    print('PASS 导出开关默认关闭/可切换')

    # 4) DSR 硬删除：删除该访客跨站事件 + 屏蔽记录，其他访客保留
    eng.add_event({'site': 'other.com', 'visitor': 'v1', 'session': 's1', 'type': 'pageview',
                   'path': '/q', 'ua': UA, 'ts': now})
    eng.add_event({'site': 'example.com', 'visitor': 'keepme', 'session': 's2', 'type': 'pageview',
                   'path': '/k', 'ua': UA, 'ts': now})
    eng.block_visitor('v1', 'example.com', 'test')
    n_ev, n_bl = eng.delete_visitor('v1')
    assert n_ev == 2 and n_bl == 1, (n_ev, n_bl)
    assert c.execute("SELECT COUNT(*) FROM events WHERE visitor='v1'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM blocked_visitors WHERE visitor='v1'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM events WHERE visitor='keepme'").fetchone()[0] == 1
    print('PASS delete_visitor 硬删除（events=%d blocked=%d）' % (n_ev, n_bl))

    # 5) 历史数据清洗（幂等）
    c.execute("INSERT INTO events(site,visitor,session,ts,type,path,ref,lang,screen,ua,duration) "
              "VALUES('example.com','old1','s9',?,'pageview','/old','https://ref.example/a?t=1#z','de','800x600','OldUA/1',0)",
              (now,))
    c.commit()
    n = eng.scrub_legacy_pii()
    assert n >= 1
    r = c.execute("SELECT ref,lang,screen,ua FROM events WHERE visitor='old1'").fetchone()
    assert r == ('https://ref.example/a', '', '', ''), r
    assert eng.scrub_legacy_pii() == 0
    assert c.execute("SELECT value FROM meta WHERE key='pii_scrubbed_v1'").fetchone()[0] == '1'
    print('PASS scrub_legacy_pii 历史清洗 + 幂等')

    # 6) 异常路径连接回收：重复建号（UNIQUE 异常）后写锁立即释放
    assert eng.create_user('dupuser', 'password1')[0] is True
    assert eng.create_user('dupuser', 'password1')[0] is False
    m._close_tracked_db_conns()   # 模拟 Handler.handle_one_request 的请求结束兜底
    c2 = sqlite3.connect(os.path.join(tmp, 'events.db'), timeout=1)
    try:
        c2.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('lockprobe','1')")
        c2.commit()
    finally:
        c2.close()
    print('PASS 异常路径连接回收，写锁不残留')

    c.close()
    print('RESULT: PASS')
except Exception as e:
    ok = False
    print('RESULT: FAIL ->', type(e).__name__, e)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    if not ok:
        sys.exit(1)
