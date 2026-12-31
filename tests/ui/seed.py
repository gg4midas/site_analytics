# -*- coding: utf-8 -*-
import os, sys, sqlite3, datetime
datadir = sys.argv[1]
db = os.path.join(datadir, 'events.db')
BJ = datetime.timezone(datetime.timedelta(hours=8))
now = datetime.datetime.now(BJ)
today = now.replace(hour=0, minute=0, second=0, microsecond=0)
conn = sqlite3.connect(db)
rows = []
def add(site, v, s, dt, path, typ='pageview', ref='', dur=0, isp='', asn=0):
    rows.append((site, v, s, int(dt.timestamp()*1000), typ, path, ref, dur, isp, asn))
for i in range(10):
    add('www.alpha-example.com', 'a%d' % (i % 3), 'sa%d' % (i % 3), today + datetime.timedelta(hours=1+i%8, minutes=i*4), '/p%d' % (i%4), 'pageview', 'https://www.google.com/')
    add('www.alpha-example.com', 'a%d' % (i % 3), 'sa%d' % (i % 3), today + datetime.timedelta(hours=1+i%8, minutes=i*4+1), '/p%d' % (i%4), 'pagehide', '', 60+i*5)
# 高 PV 疑似采集访客（非机房 ASN，不会被启动回填自动屏蔽，用于一键屏蔽回归）
for k in range(80):
    add('www.alpha-example.com', 'hp-bot-01', 'sbot', now - datetime.timedelta(minutes=9) + datetime.timedelta(seconds=k*6), '/wp-json/', 'pageview', '', 0)
for k in range(80):
    add('www.alpha-example.com', 'hp-bot-02', 'sbot2', now - datetime.timedelta(minutes=9) + datetime.timedelta(seconds=k*6), '/wp-admin/', 'pageview', '', 0)
for k in range(80):
    add('www.alpha-example.com', 'hp-bot-03', 'sbot3', now - datetime.timedelta(minutes=9) + datetime.timedelta(seconds=k*6), '/feed/', 'pageview', '', 0)
# 正常低 PV 访客（拉低中位数，使高 PV 采集访客可被统计规则标注）
for n in range(10):
    add('www.alpha-example.com', 'normal%d' % n, 'sn%d' % n, today + datetime.timedelta(hours=2, minutes=n), '/normal%d' % n, 'pageview', '')
for d in (1,2,3):
    add('beta-example.com', 'b%d' % d, 'sb%d' % d, today - datetime.timedelta(days=d) + datetime.timedelta(hours=12), '/', 'pageview', '')
conn.executemany("INSERT INTO events(site,visitor,session,ts,type,path,ref,duration,isp,asn) VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
try:
    conn.execute("INSERT OR REPLACE INTO sites(site,label,created,site_key) VALUES('alpha-example.com','Alpha Store',?,'')", (int(__import__('time').time()),))
except Exception as e:
    print('sites insert skipped:', e)
conn.commit(); conn.close()
print('seeded', len(rows))
