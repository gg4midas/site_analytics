# -*- coding: utf-8 -*-
"""
站点流量统计（埋点版 / 不基于日志）
=====================================
通过网页内嵌的轻量 JS 追踪脚本（tracker.js）主动上报真实访客行为，
由真实浏览器执行，天然规避日志中爬虫 / 监控 / 回源等噪音。

启动：python3 app.py --port 8899            # 默认监听 127.0.0.1:8899（建议置于反向代理之后）
      python3 app.py --port 8899 --create-admin 用户名 密码   # 预建管理员（无头部署引导）
嵌入：<script src="https://你的分析域名/tracker.js" data-site="example.com" defer></script>
面板：http://服务器IP:8899/   （账号登录后访问；首个注册用户自动成为管理员）

特性：
- 零必需第三方依赖（仅 Python 标准库；GeoIP 为可选增强，需 maxminddb + GeoLite2）
- 客户端埋点：PV / 独立访客 / 会话 / 跳出率 / 平均停留时长 / 设备 / 浏览器 / 来路
- 访客地域分布（国家 / 城市，需配置 GeoLite2；缺失则自动禁用，不影响其它功能）
- SQLite 事件存储，按天聚合
- 公开上报端点（/api/event，CORS 开放）；看板与查询接口账号登录鉴权（admin / viewer 权限分级）
- 部署令牌（可选）：每站点独立令牌由面板「添加站点」自动生成并注入埋点代码，服务端落库前校验；老站点可在面板「重新生成令牌」启用。也支持全局兜底令牌 SA_DEPLOY_KEY / --deploy-key 与严格模式 --require-key。
- 自动剔除 webdriver / 已知爬虫 UA
- 反向代理下通过 X-Forwarded-For / X-Real-IP 还原真实访客 IP（仅采信可信代理发来的头，且取 XFF 最右一跳，防伪造）
"""
import os
import re
import sys
import json
import gzip
import sqlite3
import ipaddress
import socket
import traceback
import threading
import collections
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote
import hmac
import hashlib
import secrets
import time
from contextlib import contextmanager

# 进程内 TTL 缓存（性能优化：get_stats / get_sites / _sites_under_root，见 P0-C / P1-2 / P2-4）
# 使用 OrderedDict + 全局锁实现线程安全与 LRU 淘汰，避免 ThreadingHTTPServer 多 worker 下的无界增长与竞态
_stats_cache = collections.OrderedDict()        # key=(site, days, range_str) -> (expire_ts, payload)
_sites_cache = collections.OrderedDict()        # key=("_sites",) -> (expire_ts, payload)
_root_sites_cache = collections.OrderedDict()   # key=主域 -> (expire_ts, 该主域下全部子域列表)；_sites_under_root 缓存
_stats_cache_lock = threading.Lock()            # 缓存读写锁（P0-C）
STATS_CACHE_TTL = 90   # 统计结果缓存 90 秒（analytics 容忍数十秒延迟）
SITES_CACHE_TTL = 30   # 站点列表缓存 30 秒
STATS_CACHE_MAX = 256  # 统计缓存条目上限；超出按 LRU 淘汰（P0-C 防无界增长）
ROOT_SITES_TTL = 30    # 主域->子域映射缓存 30 秒（P0-E，与站点列表同源变更失效）
_file_cache = {}       # path -> (mtime, size, data) 进程内静态资源字节缓存（P0-B 避免每次全量读盘）
_gzip_cache = {}       # v1.7.1: key=(path,size,mtime,ver) -> gzip 字节缓存（echarts.min.js 1MB 等大文件只压一次）
GZIP_MIN_SIZE = 1024   # 小于 1KB 不压缩（压不动且有 CPU 开销）

# 数据库连接兜底回收（v1.9.7）：异常路径上部分方法来不及 close（异常 traceback 与栈帧互引用，
# 需等循环 GC 才释放），未提交事务会一直持有写锁 → 期间埋点写入撞 busy_timeout 被静默丢弃。
# 按线程登记本线程开过的连接，请求/任务结束时统一关闭已打开连接（close 幂等，正常路径已关的无害）。
_tls_db_conns = threading.local()


def _track_db_conn(conn):
    try:
        lst = getattr(_tls_db_conns, 'items', None)
        if lst is None:
            lst = []
            _tls_db_conns.items = lst
        lst.append(conn)
    except Exception:
        pass


def _close_tracked_db_conns():
    lst = getattr(_tls_db_conns, 'items', None)
    if not lst:
        return
    try:
        for c in lst:
            try:
                c.close()
            except Exception:
                pass
    finally:
        _tls_db_conns.items = []

# GeoIP 为可选能力：安装了 maxminddb 且提供 GeoLite2 mmdb 才启用，否则优雅降级
try:
    import maxminddb
    _HAS_GEO = True
except Exception:
    maxminddb = None
    _HAS_GEO = False

# ======================== 配置 ========================
DEFAULT_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
DEFAULT_PORT = 8899
DEFAULT_HOST = '127.0.0.1'
DEFAULT_TOKEN = ''
# 版本（供控制台「关于 / 版本」选项读取；发布新版时请同步更新此值，并同步 sa-console.sh 的 CONSOLE_VER）
VERSION = "1.11.7"

# 单页停留时长上限（秒）：30 分钟。视作脚本/链接上报超时——单次停留或单访客总停留超过即截断，
# 既防历史脏值（超数千小时）拉偏统计，也避免对单次访问给出不科学的超长停留。
STAY_CAP_SEC = 1800
# 数据保留期允许范围（天）：合规上做最小留存，同时避免误配 1 天把统计库清空
RETENTION_MIN_DAYS = 7
RETENTION_MAX_DAYS = 3650
MAX_BODY = 64 * 1024  # 请求体上限 64KB：防慢速/超大体请求占满线程池（slowloris / DoS）

# ======================== 用户账户与会话（v1.5.0 起登录鉴权取代共享 token） ========================
# 设计：零依赖单文件。口令 PBKDF2-HMAC-SHA256（10 万轮 + 每用户随机盐）；
# 会话为服务端签发随机 sid 存 sessions 表，HttpOnly Cookie 下发（SameSite=Lax，7 天）。
# 权限分级：admin（全部功能：站点管理/屏蔽/设置/用户管理）、viewer（只读看板）。
# 首个注册用户自动成为管理员；/api/event、/tracker.js 与静态资源保持公开（埋点所需）。
SESSION_TTL_DAYS = 7        # 登录会话有效期（天）
PWD_MIN_LEN = 6             # 密码最小长度
PBKDF2_ITERS = 100000       # PBKDF2 迭代次数
_USERNAME_RE = re.compile(r'^[\w\-]{2,32}$', re.UNICODE)  # 用户名：2-32 位字母/数字/下划线/连字符/中文
_AUTH_RATE = {}             # ip -> [次数, 窗口起点]；登录/注册限流，防暴力枚举
_AUTH_RATE_LIMIT = 10       # 每 _AUTH_RATE_WINDOW 秒内每 IP 最多尝试次数
_AUTH_RATE_WINDOW = 300     # 限流窗口（秒）

# /api/stats?fresh=1 强制重算限流：每 IP 每窗口最多 3 次；超限降级走缓存（不报 429，不影响看数）
_FRESH_RATE = {}            # ip -> [次数, 窗口起点]
_FRESH_RATE_WINDOW = 10     # 限流窗口（秒）
_FRESH_RATE_LIMIT = 3       # 每窗口每 IP 最多 fresh 次数

def _env_int(name, default):
    """环境变量读整数：非法值或小于 1 一律回退默认。
    误配 0/负值若钳制为 1，会把正常埋点几乎全部 429（一个页面会上报
    pageview/pagehide/perf 多条），属静默数据丢失，故回退默认而非取下限。"""
    try:
        v = int(os.environ.get(name, str(default)) or default)
    except (ValueError, TypeError):
        return default
    return v if v >= 1 else default

_EVENT_RATE = {}                       # ip -> [次数, 窗口起点]
_EVENT_RATE_LOCK = threading.Lock()    # ThreadingHTTPServer 多线程保护
_EVENT_RATE_LIMIT = _env_int('SA_EVENT_RATE_LIMIT', 600)
_EVENT_RATE_WINDOW = _env_int('SA_EVENT_RATE_WINDOW', 60)
_EVENT_RATE_MAX = 10000                # 字典上限，防无界增长

# HTTP 并发（P1-O1）：ThreadingHTTPServer 默认是「每连接一线程 + listen backlog 5」，
# 埋点洪峰下 SYN 会被内核直接丢弃、tracker 又无重试队列 → 静默丢事件。
# 改为有界线程池 + 更大的 accept 队列；worker 数可用环境变量按机器规格调整。
MAX_WORKERS = _env_int('SA_MAX_WORKERS', 32)   # 同时处理请求的最大线程数
LISTEN_BACKLOG = _env_int('SA_LISTEN_BACKLOG', 128)
CLEANUP_BATCH = _env_int('SA_CLEANUP_BATCH', 20000)  # 过期事件分批删除的每批条数

# ======================== P1 应用层安全响应头（单点追加于 Handler.end_headers）=======================
# v1.11.7：script-src 改为 'self' + 每次响应随机 nonce（HTML 壳与登录页的内联脚本带 nonce="__CSP_NONCE__"），
# 已移除 index.html 的 6 处内联 onchange；style-src 仍保留 'unsafe-inline'（页面大量使用 style 属性）。
# 禁止 upgrade-insecure-requests / block-all-mixed-content / default-src 'none'（本地 http 直连回归会挂）。
_SECURITY_HEADERS = (
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'strict-origin-when-cross-origin'),
    ('X-Frame-Options', 'SAMEORIGIN'),
    ('Content-Security-Policy', None),   # 实际值由 end_headers() 按 _CSP_TEMPLATE + nonce 生成
)
_CSP_TEMPLATE = ("default-src 'self'; script-src %s; style-src 'self' 'unsafe-inline'; "
                 "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
                 "base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
SECURE_COOKIE_ENV = 'SA_SECURE_COOKIE'
CSRF_STRICT_ENV   = 'SA_CSRF_STRICT'

# ======================== 可信反向代理（P0：防客户端伪造 X-Forwarded-For）=======================
# 背景：客户端可以自己发送 X-Forwarded-For。nginx 的 $proxy_add_x_forwarded_for 会把请求头
# **追加**成「客户端伪造值, 真实对端 IP」——伪造值落在最左。旧实现取 split(',')[0]，
# 拿到的正是客户端可控的那一段，后果有三：
#   ① 地域 / ISP 统计可被任意污染（本工具的核心卖点）
#   ② 机房自动屏蔽判定（is_data_center_isp → block_visitor）可被操纵
#   ③ 登录/注册限流按 client_ip() 计数 → 轮换该头即可无限次爆破口令（已端到端复现）
#
# 现在的规则：
#   1) 只有 TCP 对端在可信代理列表内，才采信转发头；否则一律用对端 IP（防伪造）。
#   2) 采信时取 X-Forwarded-For 的**最右一跳**（反代自己追加的那段 = 真实客户端 IP），不是最左。
#   3) 可信代理默认 = loopback（应用只监听 127.0.0.1、同机 nginx 反代 → 对端恒为 loopback）。
#      反代在其他主机时用环境变量 SA_TRUSTED_PROXIES 指定（逗号分隔，支持 CIDR）；
#      显式设为空字符串 = 不信任任何代理，只用 TCP 对端 IP。
TRUSTED_PROXY_ENV = 'SA_TRUSTED_PROXIES'
_LOOPBACK_IPS = ('127.0.0.1', '::1')


def _load_trusted_proxies():
    """解析可信代理列表。返回 (exact:set, nets:list, configured:bool)。
    未设置环境变量 → 默认信任 loopback；显式设置为空 → 谁都不信。"""
    raw = os.environ.get(TRUSTED_PROXY_ENV)
    if raw is None:
        return set(_LOOPBACK_IPS), [], False
    exact, nets = set(), []
    for item in raw.split(','):
        item = item.strip()
        if not item:
            continue
        try:
            if '/' in item:
                nets.append(ipaddress.ip_network(item, strict=False))
            else:
                exact.add(str(ipaddress.ip_address(item)))
        except ValueError:
            exact.add(item)   # 非法值退化为字符串精确匹配
    return exact, nets, True


def _ip_in_trusted(ip, exact, nets):
    """ip 是否落在可信代理集合内。"""
    if ip in exact:
        return True
    for net in nets:
        try:
            if ipaddress.ip_address(ip) in net:
                return True
        except ValueError:
            continue
    return False

# GeoIP 数据库（GeoLite2-City.mmdb，需自行下载；缺失则地理定位自动禁用）
DEFAULT_GEO_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'geoip', 'GeoLite2-City.mmdb')
# ASN 数据库（GeoLite2-ASN.mmdb，用于解析访客运营商/ISP；缺失则运营商识别自动禁用）
DEFAULT_ASN_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'geoip', 'GeoLite2-ASN.mmdb')

# 性能指标归一化 / 异常值过滤阈值（防止 ms 误存或极端值拉偏均值）
_PERF_TIME_KEYS = {'fcp', 'lcp', 'ttfb', 'speed_index'}
_PERF_MAX_TIME = 60.0   # 时间类指标超过 60 秒视为异常，不计入聚合
_PERF_MAX_CLS = 2.0     # CLS 超过 2 视为异常

# P0-XSS：visitor / session 是不透明标识符，但前端会把它们拼进 **HTML 属性**（onclick）与文本。
# 这里把字符集收敛到「URL 非保留字符」，从源头消除注入载荷 —— 真实 tracker 只生成 base36
# （tracker.js 的 uid() = Date.now().toString(36) + Math.random().toString(36)），完全不受影响。
# 历史上已入库的脏 ID 不追溯清洗（只影响展示，展示侧已做转义）。
_ID_UNSAFE_RE = re.compile(r'[^A-Za-z0-9._~-]')

def _normalize_perf(k, v):
    """把 tracker 上报的性能指标归一化为秒并过滤极端异常值。返回归一化后的值或 None。"""
    if v is None:
        return None
    try:
        v = float(v)
    except (ValueError, TypeError):
        return None
    if v < 0:
        return None
    if k == 'cls':
        if v > _PERF_MAX_CLS:
            return None
        return round(v, 4)
    # 时间类指标：若大于 1000 大概率是按毫秒上报，转为秒
    if v > 1000:
        v = v / 1000.0
    if v > _PERF_MAX_TIME:
        return None
    return round(v, 4)


def _clean_path(p):
    """去掉 URL 查询串(?...) 与片段(#...)，仅保留用于统计 / 展示的路径。"""
    if not p:
        return '/'
    p = str(p).split('?', 1)[0].split('#', 1)[0]
    if not p:
        return '/'
    return p[:300]


def _clean_ref(ref):
    """来源页最小化（合规）：只保留 scheme://host/path，剥离 query 与 fragment。

    搜索词、邮箱、token、utm_* 等常出现在来源 URL 的 query 中；来源分类只需 host，
    因此入库前统一剥离，避免把可能的个人信息长期保存。
    """
    r = (ref or '').strip()
    if not r:
        return ''
    if len(r) > 2048:
        r = r[:2048]
    try:
        u = urlparse(r)
        if u.scheme in ('http', 'https') and u.netloc:
            return ('%s://%s%s' % (u.scheme, u.netloc, u.path or ''))[:300]
        # 非 http(s) 来源（javascript:、data: 等）直接丢弃
        return ''
    except Exception:
        return r.split('?', 1)[0].split('#', 1)[0][:300]


def _csv_cell(v):
    """CSV 单元格：防公式注入（= + - @ 开头加 '）、去换行、按需双引号包裹。"""
    s = '' if v is None else str(v)
    s = s.replace('\r', ' ').replace('\n', ' ').replace('\t', ' ')
    if s and s[0] in ('=', '+', '-', '@'):
        s = "'" + s
    if ',' in s or '"' in s:
        s = '"' + s.replace('"', '""') + '"'
    return s


def _csv_text(header, rows):
    """生成 CSV 文本（不含 BOM；调用方发送时补 \\ufeff 以便 Excel 识别 UTF-8 中文）。"""
    lines = [_csv_cell(h) for h in header]
    out = [','.join(lines)]
    for r in rows:
        out.append(','.join(_csv_cell(c) for c in r))
    return '\r\n'.join(out) + '\r\n'


# 统计时按路径聚合前，先剥离查询串 / 片段，使带 ?srsltid 等参数的同一页面归并
_CLEAN_PATH_SQL = (
    "CASE WHEN path LIKE '%?%' THEN SUBSTR(path,1,INSTR(path,'?')-1) "
    "WHEN path LIKE '%#%' THEN SUBSTR(path,1,INSTR(path,'#')-1) ELSE path END"
)

# 统计时区：统一按东八区（Asia/Shanghai，UTC+8，中国无夏令时）自然日聚合与展示
TZ_BEIJING = timezone(timedelta(hours=8))

# 已知爬虫 / 采集器 / 监控探针 UA（命中则丢弃上报，双保险）
_BOT_UA_RE = re.compile(
    r'(?:'
    r'bot\b|bot/|robot|spider|crawl|slurp|mediapartners|'
    r'googlebot|bingbot|bingpreview|baiduspider|yandexbot|'
    r'sogou|duckduckbot|duckduckgo|exabot|facebookexternalhit|'
    r'twitterbot|linkedinbot|semrushbot|ahrefsbot|mj12bot|dotbot|'
    r'petalbot|applebot|bytespider|ccbot|gigabot|teoma|'
    r'ia_archiver|archive\.org_bot|seekport|turnitin|'
    r'curl|wget|python-requests|python-urllib|libwww-perl|'
    r'go-http-client|java/|jakarta|okhttp|guzzle|httpx|aiohttp|'
    r'scrapy|httrack|node-fetch|axios|phantomjs|headless|'
    r'pingdom|uptimerobot|statuscake|newrelic|datadog|site24x7|'
    r'gtmetrix|loadimpact|blazemeter|monitor\.|'
    r'whatcms|wappalyzer|builtwith'
    r')',
    re.I
)

# ======================== 来源分类（依赖来路域名） ========================
# 仅当访客来自「带 Referrer」的站点才能识别；对方设 no-referrer 或浏览器未送来路则归为直接访问。
_SEARCH_DOMAINS = {
    'google.com', 'www.google.com', 'bing.com', 'www.bing.com', 'baidu.com', 'www.baidu.com',
    'sogou.com', 'www.sogou.com', 'yahoo.com', 'search.yahoo.com', 'yandex.com', 'yandex.ru',
    'duckduckgo.com', 'ecosia.org', 'ask.com', 'so.com', '360.cn', 'so.360.cn', 'sm.cn',
    'haosou.com', 'brave.com', 'search.brave.com', 'mojeek.com', 'startpage.com', 'searx.be',
    'presearch.com', 'aol.com', 'search.aol.com', 'nanjing.com', 'lycos.com', 'mail.ru',
}
_AI_DOMAINS = {
    'chat.openai.com', 'chatgpt.com', 'openai.com', 'perplexity.ai', 'www.perplexity.ai',
    'claude.ai', 'www.claude.ai', 'anthropic.com', 'copilot.microsoft.com', 'you.com',
    'phind.com', 'gemini.google.com', 'aistudio.google.com', 'poe.com', 'meta.ai',
    'character.ai', 'kimi.moonshot.cn', 'yuanbao.tencent.com', 'doubao.com', 'www.doubao.com',
    'tongyi.aliyun.com', 'qianwen.aliyun.com', 'chatglm.cn', 'zhipuai.cn', 'hunyuan.tencent.com',
    'deepseek.com', 'chat.deepseek.com', 'grok.com', 'metaso.cn', 'fenxiang.cn', 'devv.ai',
    'wisdome.ai', 'coze.cn', '扣子', 'yuanbao.tencent.com',
}
_SOCIAL_DOMAINS = {
    'facebook.com', 'm.facebook.com', 'fb.com', 'twitter.com', 'x.com', 't.co', 'reddit.com',
    'weibo.com', 'weibo.cn', 'zhihu.com', 'www.zhihu.com', 'qq.com', 'qzone.qq.com',
    'telegram.org', 't.me', 'linkedin.com', 'youtube.com', 'youtu.be', 'tiktok.com',
    'douyin.com', 'xiaohongshu.com', 'bilibili.com', 'pinterest.com', 'quora.com', 'vk.com',
    'ok.ru', 'line.me', 'whatsapp.com', 'medium.com', 'substack.com', 'tumblr.com',
    'instagram.com', 'threads.net', 'discord.com', 'douban.com', 'weixin.qq.com', 'mp.weixin.qq.com',
    'tieba.baidu.com', 'juejin.cn', 'csdn.net', 'oschina.net', 'cnblogs.com', 'v2ex.com',
}


class StatEngine(object):
    """事件存储与统计引擎。"""
    def __init__(self, data_dir=DEFAULT_DATA_DIR, geo_db=None, asn_db=None):
        self._data_dir = data_dir
        self._db = os.path.join(data_dir, 'events.db')
        self._log_file = os.path.join(data_dir, 'debug.log')
        self._geo_reader = None
        self._asn_reader = None
        # 本进程内已自动屏蔽（机房/数据中心）的访客缓存，避免重复写入 blocked_visitors
        self._dc_blocked_cache = set()
        os.makedirs(self._data_dir, exist_ok=True)
        self._load_geo(geo_db)
        self._load_asn(asn_db)
        self._init_db()
        # 加载运行时可配置项：潜在目标访客规则、统计时区
        self._inquiry_keywords = self.get_lead_patterns()
        self._build_inquiry_patterns()
        self.reload_timezone()

    # ---------------- 日志 ----------------
    LOG_ROTATE_SIZE = 10 * 1024 * 1024   # v1.7.1：debug.log 超过 10MB 轮转为 .1（覆盖旧 .1）

    @staticmethod
    def _vid_tag(visitor):
        """合规：日志不写访客明文 ID，只留 sha256 前 8 位（可关联排查、不可还原）。"""
        try:
            return hashlib.sha256((visitor or '').encode('utf-8')).hexdigest()[:8]
        except Exception:
            return '-'

    def _log(self, msg):
        try:
            # v1.7.1 日志轮转：避免长驻进程 debug.log 无限增长
            try:
                if os.path.getsize(self._log_file) > self.LOG_ROTATE_SIZE:
                    os.replace(self._log_file, self._log_file + '.1')
            except OSError:
                pass
            with open(self._log_file, 'a', encoding='utf-8') as f:
                f.write("[%s] %s\n" % (datetime.now().strftime('%H:%M:%S'), msg))
        except Exception:
            pass

    # ---------------- GeoIP ----------------
    def _load_geo(self, geo_db):
        self._geo_reader = None
        if not _HAS_GEO:
            self._log('GeoIP: 未安装 maxminddb，地理定位已禁用（pip install maxminddb 可启用）')
            return
        if not geo_db or not os.path.isfile(geo_db):
            self._log('GeoIP: 数据库文件不存在（%s），地理定位已禁用' % geo_db)
            return
        try:
            self._geo_reader = maxminddb.open_database(geo_db)
            self._log('GeoIP: 已加载 %s' % geo_db)
        except Exception as e:
            self._log('GeoIP: 加载失败 %s' % e)

    def geo_enabled(self):
        return self._geo_reader is not None

    def maxminddb_available(self):
        """maxminddb 库是否已安装（无论数据库文件是否存在）。用于前端区分
        「库未安装」与「库已装但 GeoIP/ASN 数据库文件缺失」两种降级原因。"""
        return maxminddb is not None

    def resolve_geo(self, ip):
        """返回 {'code','country','city'} 或 None。私有/内网 IP 标记为本地的。
        兼容 MaxMind GeoLite2（country/city 含 names 字典）与 db-ip（含 name 字符串）两种结构。"""
        if not ip:
            return None
        try:
            ip_obj = ipaddress.ip_address(ip)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                return {'code': '', 'country': '(内网/本地)', 'city': ''}
        except ValueError:
            return None
        if not self._geo_reader:
            return None
        try:
            r = self._geo_reader.get(ip)
        except Exception:
            return None
        if not r:
            return None
        country_obj = r.get('country') or {}
        city_obj = r.get('city') or {}
        cc = country_obj.get('iso_code') or ''
        country = self._geo_text(country_obj) or '未知'
        city = self._geo_text(city_obj)
        return {'code': cc, 'country': country, 'city': city}

    @staticmethod
    def _geo_text(obj):
        """从 GeoLite2(names 字典) 或 db-ip(name 字符串) 结构中取名称。"""
        if not obj:
            return ''
        names = obj.get('names')
        if isinstance(names, dict):
            return names.get('zh-CN') or names.get('en') or ''
        return obj.get('name') or ''

    # ---------------- ASN / 运营商（ISP） ----------------
    def _load_asn(self, asn_db):
        self._asn_reader = None
        if not _HAS_GEO:
            return
        if not asn_db or not os.path.isfile(asn_db):
            self._log('ASN: 数据库文件不存在（%s），运营商识别已禁用' % asn_db)
            return
        try:
            self._asn_reader = maxminddb.open_database(asn_db)
            self._log('ASN: 已加载 %s' % asn_db)
        except Exception as e:
            self._log('ASN: 加载失败 %s' % e)

    def asn_enabled(self):
        return self._asn_reader is not None

    def resolve_isp(self, ip):
        """返回 {'isp': 运营商/AS 组织名, 'asn': AS 号}；无法识别返回 {'isp':'', 'asn':0}。
        私有/内网 IP → {'isp':'(内网/本地)', 'asn':0}。兼容 MaxMind GeoLite2-ASN 与 db-ip 结构。"""
        if not ip:
            return {'isp': '', 'asn': 0}
        try:
            ip_obj = ipaddress.ip_address(ip)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                return {'isp': '(内网/本地)', 'asn': 0}
        except ValueError:
            return {'isp': '', 'asn': 0}
        if not self._asn_reader:
            return {'isp': '', 'asn': 0}
        try:
            r = self._asn_reader.get(ip)
        except Exception:
            return {'isp': '', 'asn': 0}
        if not r:
            return {'isp': '', 'asn': 0}
        org = (r.get('autonomous_system_organization')
               or r.get('as_org') or r.get('isp') or r.get('organization') or '')
        isp = org.strip() if isinstance(org, str) else ''
        try:
            asn = int(r.get('autonomous_system_number') or 0)
        except Exception:
            asn = 0
        return {'isp': isp, 'asn': asn}

    # ---------------- 数据库 ----------------
    def _init_db(self):
        try:
            conn = sqlite3.connect(self._db)
            c = conn.cursor()
            c.execute("""CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                site TEXT, visitor TEXT, session TEXT,
                ts INTEGER, type TEXT, path TEXT, ref TEXT,
                lang TEXT, screen TEXT, duration INTEGER,
                device TEXT, browser TEXT, os TEXT, ua TEXT,
                country_code TEXT, country_name TEXT, city TEXT,
                meta TEXT, isp TEXT, asn INTEGER
            )""")
            # 兼容旧库：补齐地理字段
            for col in ('country_code', 'country_name', 'city'):
                try:
                    c.execute('ALTER TABLE events ADD COLUMN %s TEXT' % col)
                except Exception:
                    pass
            # 兼容旧库：补齐 meta 列（Core Web Vitals 等扩展指标）
            try:
                c.execute('ALTER TABLE events ADD COLUMN meta TEXT')
            except Exception:
                pass
            # 兼容旧库：补齐运营商（ISP）列与 AS 号列
            try:
                c.execute('ALTER TABLE events ADD COLUMN isp TEXT')
            except Exception:
                pass
            try:
                c.execute('ALTER TABLE events ADD COLUMN asn INTEGER')
            except Exception:
                pass
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_site_ts ON events(site, ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_site_type ON events(site, type)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_visitor_ts ON events(visitor, ts)")
            # P1-4：覆盖主导查询 WHERE site IN(...) AND type='pageview' AND ts>=? AND ts<?，使范围走完索引
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_site_type_ts ON events(site, type, ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_events_site_type_ts_visitor ON events(site, type, ts, visitor)")
            c.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS sites(site TEXT PRIMARY KEY, label TEXT, created INTEGER, site_key TEXT)")
            # 迁移：老库可能缺少 site_key 列（每站点独立的部署令牌 / data-id）
            try:
                c.execute("ALTER TABLE sites ADD COLUMN site_key TEXT")
            except Exception:
                pass
            # 注意：已有站点不自动补造 site_key。未启用令牌的已知站点在「宽松模式」下仍照常接收
            # （现有监控零中断、平滑对接）；要启用每站点保护，请在面板「站点管理」点「重新生成令牌」，
            # 用生成的新代码重新嵌入即可。这样可避免升级当天旧嵌入（无令牌）被一刀切拒收导致数据中断。
            # 软屏蔽访客表：确认为异常爬虫后加入，读取统计时排除，但保留原始事件（可恢复）
            c.execute("""CREATE TABLE IF NOT EXISTS blocked_visitors(
                visitor TEXT NOT NULL,
                site TEXT NOT NULL DEFAULT '',
                reason TEXT,
                isp TEXT,
                asn INTEGER,
                created INTEGER,
                PRIMARY KEY(visitor, site)
            )""")
            # 迁移旧库：原主键只有 visitor，屏蔽一个访客会跨全部站点生效（P0-3）。
            # 改为复合主键后只影响被屏蔽的那个站点；site 为空的旧记录仍视作全局屏蔽。
            try:
                _bcols = c.execute("PRAGMA table_info(blocked_visitors)").fetchall()
                _bnames = [r[1] for r in _bcols]
                if 'asn' not in _bnames:
                    c.execute('ALTER TABLE blocked_visitors ADD COLUMN asn INTEGER')
                    _bcols = c.execute("PRAGMA table_info(blocked_visitors)").fetchall()
                _bpk = [r[1] for r in _bcols if r[5]]
                if _bpk == ['visitor']:
                    c.execute("ALTER TABLE blocked_visitors RENAME TO blocked_visitors_old")
                    c.execute("""CREATE TABLE blocked_visitors(
                        visitor TEXT NOT NULL, site TEXT NOT NULL DEFAULT '', reason TEXT,
                        isp TEXT, asn INTEGER, created INTEGER, PRIMARY KEY(visitor, site))""")
                    c.execute("INSERT OR IGNORE INTO blocked_visitors "
                              "SELECT visitor, COALESCE(site,''), reason, isp, asn, created "
                              "FROM blocked_visitors_old")
                    c.execute("DROP TABLE blocked_visitors_old")
            except Exception as e:
                self._log('blocked_visitors migration ERROR: %s' % e)
            try:
                c.execute("CREATE INDEX IF NOT EXISTS idx_blocked_site ON blocked_visitors(site)")
            except Exception:
                pass
            # 用户账户表（v1.5.0 登录鉴权）：role ∈ admin/viewer，status ∈ active/disabled
            c.execute("""CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE,
                pwd_hash TEXT,
                salt TEXT,
                role TEXT DEFAULT 'viewer',
                status TEXT DEFAULT 'active',
                created INTEGER,
                last_login INTEGER
            )""")
            # 服务端会话表（HttpOnly cookie sid）；登录会话取代旧版共享 ?token= 鉴权
            c.execute("""CREATE TABLE IF NOT EXISTS sessions(
                sid TEXT PRIMARY KEY,
                uid INTEGER,
                created INTEGER,
                expires INTEGER
            )""")
            # 可见事件视图：自动排除已软屏蔽访客的事件，所有站点维度统计读取均走此视图，
            # 原始 events 表保持完整（写入/清理/站点列表仍读写 events）。每次启动重建以匹配最新表结构。
            try:
                c.execute("DROP VIEW IF EXISTS visible_events")
                c.execute(
                    "CREATE VIEW visible_events AS SELECT e.* FROM events e "
                    "LEFT JOIN blocked_visitors bv ON e.visitor = bv.visitor "
                    "AND (bv.site = e.site OR bv.site = '') "
                    "WHERE bv.visitor IS NULL")
            except Exception as e:
                self._log('create visible_events view ERROR: %s' % e)
            conn.commit(); conn.close()
        except Exception as e:
            self._log('_init_db ERROR: %s' % e)

    def _conn(self):
        # P0-1：WAL + busy_timeout + synchronous=NORMAL，消除高并发下 "database is locked"
        # 导致 tracker 上报静默丢事件的问题；对现有数据/查询完全兼容。
        conn = sqlite3.connect(self._db, timeout=5)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA cache_size=-8000")        # 连接级 8MB 页缓存；大读交给 mmap，避免多连接内存叠加
            conn.execute("PRAGMA mmap_size=268435456")     # 连接级 256MB mmap 读（默认 0）
        except Exception:
            pass
        _track_db_conn(conn)
        return conn

    @contextmanager
    def _conn_cursor(self):
        """上下文管理器：开连接并产出 cursor，退出时确保关闭（P1-3 防连接泄漏）。"""
        conn = self._conn()
        try:
            yield conn.cursor()
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---------------- UA 解析 ----------------
    @staticmethod
    def parse_ua(ua):
        ua = ua or ''
        if re.search(r'iPad|Tablet|PlayBook|Kindle|Silk|Android(?!.*Mobile)', ua, re.I):
            device = '平板'
        elif re.search(r'Mobile|Android|iPhone|iPod|Windows Phone|BlackBerry', ua, re.I):
            device = '手机'
        else:
            device = '桌面'
        if 'Edg' in ua:
            browser = 'Edge'
        elif 'OPR' in ua or 'Opera' in ua:
            browser = 'Opera'
        elif 'Firefox' in ua:
            browser = 'Firefox'
        elif 'Chrome' in ua and 'Chromium' not in ua:
            browser = 'Chrome'
        elif 'Safari' in ua and 'Chrome' not in ua:
            browser = 'Safari'
        elif 'Trident' in ua or 'MSIE' in ua:
            browser = 'IE'
        else:
            browser = '其他'
        if 'Windows' in ua:
            os_name = 'Windows'
        elif 'Mac OS X' in ua or 'Macintosh' in ua:
            os_name = 'macOS'
        elif 'Android' in ua:
            os_name = 'Android'
        elif 'iPhone OS' in ua or 'CPU iPhone' in ua or 'iPad' in ua:
            os_name = 'iOS'
        elif 'Linux' in ua:
            os_name = 'Linux'
        else:
            os_name = '其他'
        return device, browser, os_name

    @staticmethod
    def is_bot(ua):
        return bool(ua and _BOT_UA_RE.search(ua))

    # 常见数据中心 / 云主机 / 爬虫托管 AS 号（持续补充）
    _DC_ASN = {
        15169,  # Google
        14061, 396982,  # DigitalOcean / Google Cloud
        14618, 16509,  # Amazon AWS
        8075,  # Microsoft
        13335, 199524,  # Cloudflare
        16276,  # OVH
        20473,  # Vultr (Choopa)
        63949,  # Linode
        51167,  # Contabo
        205814,  # Hetzner
        45102,  # Alibaba
        132203,  # Tencent
        38365,  # Baidu
        55990,  # Huawei
        31898,  # Oracle
        54113,  # Fastly (CDN / 边缘)
        9009,   # M247 Europe SRL (hosting / 数据中心，常见爬虫出口)
        203020, # Datacamp Limited (hosting)
        49574, 62240,  # Servers.com
        46475,  # Ace Data Centers
    }
    # 组织名关键词（不区分大小写）——命中即视为数据中心 / 云主机 / 托管网络
    _DC_KEYWORDS = [
        'amazon', 'aws', 'google cloud', 'microsoft', 'azure', 'alibaba',
        'tencent', 'baidu', 'huawei', 'oracle', 'digitalocean', 'linode',
        'vultr', 'ovh', 'hetzner', 'contabo', 'cloudflare', 'akamai',
        'fastly', 'datacamp', 'm247', 'oculus networks', 'servers.com',
        'leaseweb', 'choopa', 'gcore', 'cdn77', 'stackpath', 'limelight',
        'server', 'hosting', 'datacenter', 'data center', 'colocation',
        'cloud', 'cdn', 'vps', 'dedicated', 'static ip', 'edge',
    ]

    def is_data_center_isp(self, isp, asn):
        """判断 ISP / AS 是否属于数据中心、云主机或爬虫托管网络。返回 (是否可疑, 原因)。"""
        if asn and asn in self._DC_ASN:
            return True, 'AS%d 为已知数据中心/云主机网络（疑似数据采集/抓取）' % asn
        if isp:
            low = isp.lower()
            for kw in self._DC_KEYWORDS:
                if kw in low:
                    return True, '运营商「%s」为数据中心/云主机网络（疑似数据采集/抓取）' % isp
        return False, ''

    # ---------------- 东八区时间工具 ----------------
    @staticmethod
    def _bj_day_bounds(date_str):
        """返回东八区(UTC+8)自然日 date_str 的 [start_ms, end_ms) epoch 毫秒。"""
        y, m, d = [int(x) for x in date_str.split('-')]
        start = datetime(y, m, d, 0, 0, 0, tzinfo=TZ_BEIJING)
        end = start + timedelta(days=1)
        return int(start.timestamp() * 1000), int(end.timestamp() * 1000)

    @staticmethod
    def _fmt_bj(ts_ms):
        """epoch 毫秒 -> 东八区 'YYYY-MM-DD HH:MM:SS'。"""
        try:
            return datetime.fromtimestamp(ts_ms / 1000, tz=TZ_BEIJING).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            return ''

    @staticmethod
    def _parse_range(range_str, default_days=30):
        """解析前端 range 参数，返回 (start_ms, end_ms, label, granularity)。
        range 格式：
          today | yesterday | 2days | 7days | 14days | 28days | 60days | 90days
          month:YYYY-MM
          custom:YYYY-MM-DD:YYYY-MM-DD
        窗口为东八区自然日；end_ms 对 today 取当前时间，其它取区间结束日 00:00。
        """
        now_bj = datetime.now(TZ_BEIJING)
        today = now_bj.date()
        rs = (range_str or '').strip().lower()
        if rs == 'today':
            s = int(datetime.combine(today, datetime.min.time(), tzinfo=TZ_BEIJING).timestamp() * 1000)
            e = int(now_bj.timestamp() * 1000)
            return s, e, '今天', 'hour'
        if rs == 'yesterday':
            d = today - timedelta(days=1)
            s, e = StatEngine._bj_day_bounds(d.isoformat())
            return s, e, '昨天', 'hour'
        if rs == '2days':
            s = StatEngine._bj_day_bounds((today - timedelta(days=1)).isoformat())[0]
            e = int(now_bj.timestamp() * 1000)
            return s, e, '过去2天', 'hour'
        m = re.match(r'^month:(\d{4})-(\d{2})$', rs)
        if m:
            y, mon = int(m.group(1)), int(m.group(2))
            s = datetime(y, mon, 1, 0, 0, 0, tzinfo=TZ_BEIJING)
            if mon == 12:
                e = datetime(y + 1, 1, 1, 0, 0, 0, tzinfo=TZ_BEIJING)
            else:
                e = datetime(y, mon + 1, 1, 0, 0, 0, tzinfo=TZ_BEIJING)
            return int(s.timestamp() * 1000), int(e.timestamp() * 1000), '%d年%d月' % (y, mon), 'day'
        m = re.match(r'^custom:(\d{4}-\d{2}-\d{2}):(\d{4}-\d{2}-\d{2})$', rs)
        if m:
            sd = datetime.strptime(m.group(1), '%Y-%m-%d').date()
            ed = datetime.strptime(m.group(2), '%Y-%m-%d').date()
            if ed < sd:
                sd, ed = ed, sd
            max_span = 365
            if (ed - sd).days > max_span:
                ed = sd + timedelta(days=max_span)
            s = StatEngine._bj_day_bounds(sd.isoformat())[0]
            if ed == today:
                e = int(now_bj.timestamp() * 1000)
            else:
                e = StatEngine._bj_day_bounds(ed.isoformat())[1]
            label = '%s 至 %s' % (sd.isoformat(), ed.isoformat())
            granularity = 'hour' if (ed - sd).days <= 2 else 'day'
            return s, e, label, granularity
        # 默认按 N days 处理（也兼容旧的 days 参数）
        days = 30
        try:
            days = int(re.sub(r'\D', '', rs) or default_days)
        except Exception:
            days = default_days
        days = max(1, min(days, 365))
        label = '过去%d天' % days
        if rs.startswith('7'):
            label = '过去7天'
        elif rs.startswith('14'):
            label = '过去14天'
        elif rs.startswith('28'):
            label = '过去28天'
        elif rs.startswith('60'):
            label = '过去60天'
        elif rs.startswith('90'):
            label = '过去90天'
        granularity = 'hour' if days <= 2 else 'day'
        dates = [(now_bj - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(days - 1, -1, -1)]
        start_ms = StatEngine._bj_day_bounds(dates[0])[0]
        end_ms = int(now_bj.timestamp() * 1000) if days <= 2 else StatEngine._bj_day_bounds(dates[-1])[1]
        return start_ms, end_ms, label, granularity

    @staticmethod
    def _hour_bounds(hour_str):
        """东八区 'YYYY-MM-DD HH' -> [start_ms, end_ms)。"""
        y, m, d, h = [int(x) for x in hour_str.replace('-', ' ').replace(':', ' ').split()]
        start = datetime(y, m, d, h, 0, 0, tzinfo=TZ_BEIJING)
        end = start + timedelta(hours=1)
        return int(start.timestamp() * 1000), int(end.timestamp() * 1000)

    # ---------------- 来源分类 ----------------
    def classify_source(self, ref, site=None):
        """返回 (category, host)。category ∈ search / ai / social / link / direct。
        若 referer 来自当前监控站点自身主域（含任何子域），则视为直接访问。"""
        if not ref:
            return 'direct', ''
        try:
            host = urlparse(ref).hostname or ''
        except Exception:
            host = ''
        host = (host or '').lower()
        if host.startswith('www.'):
            host = host[4:]
        if not host:
            return 'direct', ''
        # 站外来源？如果 referer 与当前站点同属一个主域，视为直接访问
        if site:
            site_root = self._domain_root(site)
            if site_root and self._domain_root(host) == site_root:
                return 'direct', ''
        if host in _AI_DOMAINS:
            return 'ai', host
        if host in _SEARCH_DOMAINS:
            return 'search', host
        if host in _SOCIAL_DOMAINS:
            return 'social', host
        return 'link', host

    # ---------------- 自然搜索词解析 ----------------
    _SEARCH_QUERY_PARAMS = {
        'google.com': 'q', 'www.google.com': 'q', 'bing.com': 'q', 'www.bing.com': 'q',
        'baidu.com': 'wd', 'www.baidu.com': 'wd', 'yahoo.com': 'p', 'search.yahoo.com': 'p',
        'yandex.com': 'text', 'yandex.ru': 'text', 'duckduckgo.com': 'q',
        'sogou.com': 'query', 'www.sogou.com': 'query', 'so.com': 'q', 'so.360.cn': 'q',
        '360.cn': 'q', 'ask.com': 'q', 'aol.com': 'query', 'search.aol.com': 'query',
        'naver.com': 'query', 'search.naver.com': 'query', 'ecosia.org': 'q',
        'brave.com': 'q', 'search.brave.com': 'q', 'presearch.com': 'q',
        'startpage.com': 'query', 'searx.be': 'q', 'mojeek.com': 'q', 'lycos.com': 'query',
        'mail.ru': 'q',
    }

    @staticmethod
    def _search_keyword(ref):
        """从搜索引擎 referer 中解析自然搜索词（依赖 query 参数）。无则返回 ''。"""
        if not ref:
            return ''
        try:
            u = urlparse(ref)
            host = (u.hostname or '').lower()
            if host.startswith('www.'):
                host = host[4:]
            if host not in StatEngine._SEARCH_QUERY_PARAMS:
                return ''
            qp = parse_qs(u.query)
            for cand in (StatEngine._SEARCH_QUERY_PARAMS[host], 'q', 'query', 'text', 'wd', 'p'):
                vals = qp.get(cand)
                if vals and vals[0].strip():
                    return vals[0].strip()[:120]
        except Exception:
            return ''
        return ''

    # ---------------- 潜在询盘访客识别 ----------------
    # 命中关键词：访问 URL 含产品页或联系页（及其多语种变体）任一即视为潜在询盘客户
    # 覆盖 英/法/德/意/荷/西 及 日/韩（罗马音常用形式）对应路径
    _INQUIRY_PATH_KEYWORDS = (
        # 英文
        '/product', 'contact',
        # 法文
        'produit', 'contactez',
        # 德文
        'produkt', 'kontakt',
        # 意大利文（prodott 前缀覆盖 prodotto/prodotti）
        'prodott', 'contatti',
        # 荷兰文
        'producten',
        # 西班牙文
        'producto', 'contacto',
        # 日文（罗马音 + 汉字/平假名原生形式）
        'seihin', 'otoiawase', 'toiawase', '製品', 'お問い合わせ',
        # 韩文（罗马音 + 谚文原生形式）
        'jepum', 'munui', '제품', '문의',
    )

    def _is_potential_inquiry(self, paths):
        """潜在询盘访客：访问 URL 含产品页或联系页（及其多语种变体）任一即命中。

        命中关键词见 self._inquiry_keywords（可在站点管理后台自定义，支持 * 通配符），
        覆盖 英/法/德/意/荷/西 及 日/韩 的 产品(product/produit/produkt/prodotto/
        producto/seihin/jepum 等) 与 联系(contact/kontakt/contatti/contacto/
        otoiawase/munui 等) 路径。子串匹配（不区分大小写，已做 URL 解码），因此
        /fr/products、/de/produkte 等带语言前缀的链接同样命中；同一访客命中任一即
        视为潜在询盘客户。
        """
        if not paths:
            return False
        for p in paths:
            if self._inquiry_path_match(unquote(p or '').lower()):
                return True
        return False

    def _inquiry_path_match(self, low_path):
        """low_path 已 lower() 且 URL 解码。命中 self._inquiry_patterns 中任一即 True。
        self._inquiry_patterns 元素为 (is_regex, pattern)：is_regex=True 时为已编译正则，
        否则为小写子串。"""
        for is_re, pat in getattr(self, '_inquiry_patterns', []):
            if is_re:
                if pat.search(low_path):
                    return True
            elif pat and pat in low_path:
                return True
        return False

    @staticmethod
    def _landing_refs_sql(ph):
        """返回「每位访客落地来源 ref」的查询 SQL（以窗口内首条 pageview 的 referrer 为归属）。
        使用 ROW_NUMBER() 窗口函数（与落地/退出页一致），单条查询完成，避免相关子查询 N×1 回表（P1-1）。"""
        return (
            "SELECT visitor, ref FROM ("
            "SELECT visitor, ref, ROW_NUMBER() OVER (PARTITION BY visitor ORDER BY ts ASC) rn "
            "FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?"
            ") WHERE rn=1" % (ph,)
        )

    # ---------------- 用户账户与会话（v1.5.0 登录鉴权） ----------------
    def _pwd_hash(self, password, salt=None):
        """PBKDF2-HMAC-SHA256 口令哈希；salt 为空则生成 16 字节随机盐（hex）。返回 (salt_hex, hash_hex)。"""
        if salt is None:
            salt = secrets.token_hex(16)
        dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt), PBKDF2_ITERS)
        return salt, dk.hex()

    def count_users(self):
        try:
            conn = self._conn()
            n = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            conn.close()
            return n
        except Exception:
            return 0

    def create_user(self, username, password, role=None, status='active'):
        """创建账户。role=None 时：库内无用户则自动授予 admin（首个注册者=管理员），否则 viewer。
        status='disabled' 时建号但不启用（v1.8.6 自助注册待审）：get_session 只认 active，
        故该账号在管理员启用前无法登录，也不会种下任何有效会话。"""
        username = (username or '').strip()
        if not username or not _USERNAME_RE.match(username):
            return False, '用户名不合法（2-32 位字母/数字/下划线/连字符/中文）'
        if not password or len(password) < PWD_MIN_LEN:
            return False, '密码至少 %d 位' % PWD_MIN_LEN
        try:
            if role is None:
                role = 'admin' if self.count_users() == 0 else 'viewer'
            if role not in ('admin', 'viewer'):
                role = 'viewer'
            if status not in ('active', 'disabled'):
                status = 'active'
            salt, h = self._pwd_hash(password)
            conn = self._conn()
            conn.execute(
                "INSERT INTO users(username, pwd_hash, salt, role, status, created) VALUES(?,?,?,?,?,?)",
                (username, h, salt, role, status, int(time.time() * 1000)))
            conn.commit(); conn.close()
            return True, username
        except Exception as e:
            return False, ('用户名已存在' if 'UNIQUE' in str(e) else str(e))

    def get_user_row(self, username):
        try:
            conn = self._conn()
            r = conn.execute(
                "SELECT id,username,pwd_hash,salt,role,status,created,last_login "
                "FROM users WHERE username=?", ((username or '').strip(),)).fetchone()
            conn.close()
            if not r:
                return None
            return dict(zip(('id', 'username', 'pwd_hash', 'salt', 'role', 'status',
                             'created', 'last_login'), r))
        except Exception:
            return None

    def authenticate(self, username, password):
        """校验用户名/口令；成功返回不含敏感字段的用户 dict，失败返回 None。"""
        u = self.get_user_row(username)
        if not u or u.get('status') != 'active':
            return None
        _, h = self._pwd_hash(password or '', u['salt'])
        if not hmac.compare_digest(h, u['pwd_hash']):
            return None
        try:
            conn = self._conn()
            conn.execute("UPDATE users SET last_login=? WHERE id=?",
                         (int(time.time() * 1000), u['id']))
            conn.commit(); conn.close()
        except Exception:
            pass
        return {k: u[k] for k in ('id', 'username', 'role', 'status', 'created', 'last_login')}

    def list_users(self):
        try:
            conn = self._conn()
            rows = conn.execute(
                "SELECT id,username,role,status,created,last_login FROM users ORDER BY id").fetchall()
            conn.close()
            keys = ('id', 'username', 'role', 'status', 'created', 'last_login')
            return [dict(zip(keys, r)) for r in rows]
        except Exception as e:
            self._log('list_users ERROR: %s' % e)
            return []

    def _active_admin_count(self, conn=None):
        own = conn is None
        if own:
            conn = self._conn()
        n = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin' AND status='active'").fetchone()[0]
        if own:
            conn.close()
        return n

    def set_user_role(self, username, role):
        """设置角色。禁止把最后一名管理员降级，避免锁死管理能力。"""
        if role not in ('admin', 'viewer'):
            return False, '角色不合法'
        u = self.get_user_row(username)
        if not u:
            return False, '用户不存在'
        if u['role'] == 'admin' and role != 'admin' and self._active_admin_count() <= 1:
            return False, '至少保留一名管理员'
        try:
            conn = self._conn()
            conn.execute("UPDATE users SET role=? WHERE username=?", (role, (username or '').strip()))
            conn.execute("DELETE FROM sessions WHERE uid=?", (u['id'],))  # P0-6：权限变更后旧会话立即失效
            conn.commit(); conn.close()
            return True, 'ok'
        except Exception as e:
            return False, str(e)

    def set_user_status(self, username, status):
        """启用/停用账户。禁止停用最后一名启用的管理员。"""
        if status not in ('active', 'disabled'):
            return False, '状态不合法'
        u = self.get_user_row(username)
        if not u:
            return False, '用户不存在'
        if u['role'] == 'admin' and status != 'active' and self._active_admin_count() <= 1:
            return False, '至少保留一名启用的管理员'
        try:
            conn = self._conn()
            conn.execute("UPDATE users SET status=? WHERE username=?", (status, (username or '').strip()))
            conn.execute("DELETE FROM sessions WHERE uid=?", (u['id'],))  # 停用后重新启用也不应复活旧会话
            conn.commit(); conn.close()
            return True, 'ok'
        except Exception as e:
            return False, str(e)

    def reset_user_password(self, username, new_password):
        """（管理员）重置口令。"""
        if not new_password or len(new_password) < PWD_MIN_LEN:
            return False, '密码至少 %d 位' % PWD_MIN_LEN
        if not self.get_user_row(username):
            return False, '用户不存在'
        salt, h = self._pwd_hash(new_password)
        try:
            conn = self._conn()
            conn.execute("UPDATE users SET pwd_hash=?, salt=? WHERE username=?",
                         (h, salt, (username or '').strip()))
            # P0-6：改密后所有旧会话（可能是攻击者）必须立即失效；前端随后跳登录页重登。
            conn.execute("DELETE FROM sessions WHERE uid=?", (self.get_user_row(username)['id'],))
            conn.commit(); conn.close()
            return True, 'ok'
        except Exception as e:
            return False, str(e)

    def delete_user(self, username):
        """删除账户及其全部会话。禁止删除最后一名管理员；站点与统计数据为全站共享，不受影响。"""
        u = self.get_user_row(username)
        if not u:
            return False, '用户不存在'
        if u['role'] == 'admin' and self._active_admin_count() <= 1:
            return False, '至少保留一名管理员'
        try:
            conn = self._conn()
            conn.execute("DELETE FROM sessions WHERE uid=?", (u['id'],))
            conn.execute("DELETE FROM users WHERE id=?", (u['id'],))
            conn.commit(); conn.close()
            return True, 'ok'
        except Exception as e:
            return False, str(e)

    def change_password(self, username, old, new):
        """本人修改口令：先校验原口令。"""
        if not self.authenticate(username, old):
            return False, '原密码错误'
        return self.reset_user_password(username, new)

    def create_session(self, uid, days=SESSION_TTL_DAYS):
        sid = secrets.token_hex(24)
        now_ms = int(time.time() * 1000)
        try:
            conn = self._conn()
            conn.execute("INSERT INTO sessions(sid, uid, created, expires) VALUES(?,?,?,?)",
                         (sid, uid, now_ms, now_ms + days * 86400000))
            conn.commit(); conn.close()
        except Exception:
            pass
        return sid

    def get_session(self, sid):
        if not sid:
            return None
        try:
            now_ms = int(time.time() * 1000)
            conn = self._conn()
            r = conn.execute(
                "SELECT s.uid, s.expires, u.username, u.role, u.status "
                "FROM sessions s JOIN users u ON u.id=s.uid WHERE s.sid=?", (sid,)).fetchone()
            if not r:
                conn.close(); return None
            if r[1] < now_ms or r[4] != 'active':
                conn.execute("DELETE FROM sessions WHERE sid=?", (sid,))
                conn.commit(); conn.close(); return None
            conn.close()
            return {'uid': r[0], 'expires': r[1], 'username': r[2], 'role': r[3], 'status': r[4]}
        except Exception:
            return None

    def delete_session(self, sid):
        try:
            conn = self._conn()
            conn.execute("DELETE FROM sessions WHERE sid=?", (sid,))
            conn.commit(); conn.close()
        except Exception:
            pass

    def purge_expired_sessions(self):
        """删除过期会话，返回清理条数（供定时维护任务统计输出）。"""
        n = 0
        try:
            conn = self._conn()
            cur = conn.execute("DELETE FROM sessions WHERE expires < ?", (int(time.time() * 1000),))
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            conn.commit(); conn.close()
        except Exception:
            pass
        return n

    # ---------------- 写入 ----------------
    def add_event(self, ev):
        """ev: dict，字段经校验后入库。返回 True/False。"""
        try:
            site = self._normalize_site(ev.get('site'))   # P0-8：拒绝非域名字符串（防凭空造站点）
            if not site or len(site) > 253:   # P1-5：站点名长度上限，防异常超长字段
                return False
            ua = ev.get('ua') or ''
            if self.is_bot(ua):
                return False
            visitor = (ev.get('visitor') or '').strip()
            if not visitor or len(visitor) > 200:   # P1-5：访客标识长度上限
                return False
            visitor = _ID_UNSAFE_RE.sub('', visitor)   # P0-XSS：收敛字符集，杜绝属性/脚本注入载荷
            if not visitor:
                return False
            session = (ev.get('session') or visitor)
            if len(session) > 200:   # P1-5：会话标识长度上限
                session = session[:200]
            session = _ID_UNSAFE_RE.sub('', session) or visitor   # P0-XSS
            etype = ev.get('type') or 'pageview'
            if etype not in ('pageview', 'pagehide', 'perf'):
                return False
            # P1-5：ts 钳制（非数字 / 0 / 负数 / 未来偏移过大 一律回退到当前时间），避免脏时间戳污染统计
            try:
                ts = int(ev.get('ts') or 0)
            except (ValueError, TypeError):
                ts = 0
            if ts <= 0:
                ts = int(datetime.now().timestamp() * 1000)
            now_ms = int(datetime.now().timestamp() * 1000)
            if ts > now_ms + 5 * 60 * 1000:
                ts = now_ms
            path = _clean_path(ev.get('path'))
            # 合规最小化（v1.9.7）：
            # - ref 只留 scheme://host/path（剥离 query/fragment，避免搜索词/邮箱/token 落库）
            # - 停采 lang / screen（无展示用途，降低指纹面），旧嵌入上报的字段一律丢弃
            # - ua 原文不再入库（仅用于内存中 is_bot 过滤与解析 device/browser/os）
            ref = _clean_ref(ev.get('ref'))
            lang = ''
            screen = ''
            ua_stored = ''
            meta = None
            if etype == 'perf':
                # Core Web Vitals：meta 存 JSON 指标（秒 / 无量纲）
                raw = ev.get('meta') or {}
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except Exception:
                        raw = {}
                if isinstance(raw, dict):
                    clean = {}
                    for k in ('fcp', 'lcp', 'ttfb', 'cls', 'speed_index'):
                        v = _normalize_perf(k, raw.get(k))
                        if v is not None:
                            clean[k] = v
                    if clean:
                        meta = json.dumps(clean, ensure_ascii=False)
                duration = 0
            else:
                try:
                    # tracker 上报为毫秒，统一存储为秒
                    duration = int(round(float(ev.get('duration') or 0) / 1000))
                except (ValueError, TypeError):
                    duration = 0
                if duration < 0:
                    duration = 0
                if duration > STAY_CAP_SEC:   # 单页停留上限 30 分钟（脚本/链接上报超时），防极端脏值
                    duration = STAY_CAP_SEC
            device, browser, os_name = self.parse_ua(ua)
            ip = ev.get('ip') or ''
            geo = self.resolve_geo(ip)
            cc = (geo or {}).get('code') or ''
            cname = (geo or {}).get('country') or ''
            city = (geo or {}).get('city') or ''
            isp_info = self.resolve_isp(ip)
            isp = isp_info.get('isp') or ''
            asn = isp_info.get('asn') or 0
            # 机房 / 数据中心流量：一旦确认即直接排除（不计入任何统计），无需人工剔除。
            # P0-3：只有「该站点确实出现过的访客」才允许写入屏蔽表——否则攻击者可用
            # body 里的任意 visitor + 机房 ip，把别的访客从所有站点统计里抹掉。
            if (isp or asn) and (site, visitor) not in self._dc_blocked_cache:
                dc, dc_reason = self.is_data_center_isp(isp, asn)
                if dc:
                    try:
                        _chk = self._conn()
                        _known = _chk.execute(
                            "SELECT 1 FROM events WHERE site=? AND visitor=? LIMIT 1", (site, visitor)).fetchone()
                        _chk.close()
                    except Exception:
                        _known = None
                    if _known:
                        self.block_visitor(visitor, site, reason=dc_reason, isp=isp, asn=asn)
                        self._dc_blocked_cache.add((site, visitor))
            conn = self._conn()
            conn.execute(
                "INSERT INTO events(site,visitor,session,ts,type,path,ref,lang,screen,duration,device,browser,os,ua,country_code,country_name,city,meta,isp,asn) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (site, visitor, session, ts, etype, path, ref, lang, screen, duration, device, browser, os_name, ua_stored, cc, cname, city, meta, isp, asn))
            conn.commit(); conn.close()
            return True
        except Exception as e:
            self._log('add_event ERROR: %s' % e)
            return False

    # ---------------- 读取 ----------------
    def get_sites(self):
        """返回主域去重排序列表（同一主域下的所有子域归并为一个主域条目）。30s TTL 缓存（线程安全）。"""
        now = time.time()
        with _stats_cache_lock:
            hit = _sites_cache.get(('_sites',))
            if hit and hit[0] > now:
                _sites_cache.move_to_end(('_sites',))
                return hit[1]
        result = self._compute_sites()
        with _stats_cache_lock:
            _sites_cache[('_sites',)] = (now + SITES_CACHE_TTL, result)
            _sites_cache.move_to_end(('_sites',), last=True)
        return result

    def _compute_sites(self):
        try:
            with self._conn_cursor() as c:
                rows = c.execute("SELECT DISTINCT site FROM events").fetchall()
                seen = set(r[0] for r in rows if r[0])
                mrows = c.execute("SELECT site FROM sites").fetchall()
                for r in mrows:
                    if r[0]:
                        seen.add(r[0])
            roots = set(self._domain_root(s) for s in seen if s)
            return self._sort_by_order(list(roots))
        except Exception as e:
            self._log('get_sites ERROR: %s' % e)
            return []

    def site_known(self, site):
        """判断站点是否为已登记/已有历史数据的已知站点（部署令牌「宽松模式」用）。
        v1.9.14：子域按其主域判断「已知」（令牌按主域设置，已知判定也必须按主域，
        否则同主域的新子域既查不到令牌、又查不到历史，会被误拒或绕过）。"""
        site = self._normalize_site(site)
        if not site:
            return False
        root = self._domain_root(site)
        try:
            conn = self._conn()
            row = conn.execute(
                "SELECT 1 FROM sites WHERE site=? OR site=? LIMIT 1", (site, root)).fetchone()
            if row:
                conn.close(); return True
            esc = (root or '').replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            row = conn.execute(
                "SELECT 1 FROM events WHERE site=? OR site=? OR site LIKE ? ESCAPE '\\' LIMIT 1",
                (site, root, '%.' + esc)).fetchone()
            conn.close()
            return bool(row)
        except Exception:
            return False

    def get_site_key(self, site):
        """返回站点的部署令牌（site_key）；无则返回空串。
        v1.9.14：先查精确站名，再回退到主域（_domain_root）——令牌在设置中心按主域设置/展示，
        而 tracker 上报的 site 是真实访问 hostname（www./de./es./fr./it.example.com 等），
        必须让主域令牌覆盖其全部子域，否则子域会绕过令牌校验（启用了令牌仍可上报）。"""
        site = self._normalize_site(site)
        if not site:
            return ''
        try:
            conn = self._conn()
            row = conn.execute("SELECT site_key FROM sites WHERE site=? LIMIT 1", (site,)).fetchone()
            key = (row[0] or '') if row else ''
            if not key:
                root = self._domain_root(site)
                if root and root != site:
                    row = conn.execute("SELECT site_key FROM sites WHERE site=? LIMIT 1", (root,)).fetchone()
                    key = (row[0] or '') if row else ''
            conn.close()
            return key
        except Exception:
            return ''

    # ---------------- 站点自定义排序 ----------------
    def get_site_order(self):
        """返回用户自定义的主域顺序列表（存于 meta 表）。"""
        try:
            conn = self._conn()
            row = conn.execute("SELECT value FROM meta WHERE key='site_order'").fetchone()
            conn.close()
            if row and row[0]:
                return json.loads(row[0])
        except Exception as e:
            self._log('get_site_order ERROR: %s' % e)
        return []

    def set_site_order(self, order):
        """保存用户自定义的主域顺序（自动归并为主域并去重保序）。"""
        try:
            clean = []
            seen = set()
            for s in (order or []):
                root = self._domain_root(self._normalize_site(s) or '')
                if root and root not in seen:
                    seen.add(root)
                    clean.append(root)
            conn = self._conn()
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('site_order', ?)",
                         (json.dumps(clean),))
            conn.commit(); conn.close()
            return True
        except Exception as e:
            self._log('set_site_order ERROR: %s' % e)
            return False

    def _sort_by_order(self, roots):
        """按用户自定义顺序排序主域列表；未列入顺序的排在后面，按字母序。"""
        order = self.get_site_order()
        idx = {s: i for i, s in enumerate(order)}
        return sorted(roots, key=lambda s: (idx.get(s, len(order)), s))

    def get_months(self, site):
        """返回该站点（主域聚合其下所有子域）有 pageview 数据的月份列表（YYYY-MM，降序）。"""
        if not site:
            return []
        sites = self._sites_under_root(site)
        if not sites:
            return []
        try:
            conn = self._conn()
            ph = ','.join('?' * len(sites))
            secs = int(round((getattr(self, '_tz_offset', 8.0)) * 3600))
            rows = conn.execute(
                "SELECT strftime('%%Y-%%m', datetime(ts/1000, 'unixepoch', '%+d seconds')) AS ym "
                "FROM visible_events WHERE site IN (%s) AND type='pageview' GROUP BY ym ORDER BY ym DESC" % (secs, ph),
                tuple(sites)).fetchall()
            conn.close()
            return [r[0] for r in rows if r[0]]
        except Exception as e:
            self._log('get_months ERROR: %s' % e)
            return []

    # ---------------- 站点注册（手动管理） ----------------
    @staticmethod
    def _normalize_site(s):
        """宽松归一化：保留子域与 www. 前缀、允许单标签（如 test / localhost）。
        仅做「去协议 / 去路径 / 去端口 / 小写」这类无害清洗，不做 www 剥离，
        以免多语言站点（de.example.com 与 www.example.com）被误合并。"""
        s = (s or '').strip()
        if not s:
            return ''
        s = s.lower()
        if s.startswith('//'):
            s = s[2:]
        if '://' in s:
            s = s.split('://', 1)[1]
        for ch in ('/', '?', '#'):
            if ch in s:
                s = s.split(ch, 1)[0]
        if ':' in s:   # 去端口
            s = s.split(':', 1)[0]
        s = s.rstrip('.')
        if not s:
            return ''
        # 允许：单标签（test / localhost）或多级域名（含子域、www）
        if re.match(r'^[a-z0-9-]+(\.[a-z0-9-]+)*$', s) or s == 'localhost':
            return s
        return ''

    @staticmethod
    def _domain_root(s):
        """提取主域：de.example.com -> example.com；www.example.com -> example.com；
        example.com 保持不变；localhost / test 等单标签保持不变。"""
        s = (s or '').strip().lower()
        if not s or s == 'localhost':
            return s
        parts = s.split('.')
        if len(parts) <= 2:
            return s
        return '.'.join(parts[-2:])

    def _sites_under_root(self, root):
        """返回数据库中属于该主域的所有完整域名（含主域本身）。30s TTL 缓存（P0-E），避免每次统计重扫全表。"""
        root = (root or '').strip().lower()
        if not root:
            return []
        now = time.time()
        with _stats_cache_lock:
            hit = _root_sites_cache.get(root)
            if hit and hit[0] > now:
                _root_sites_cache.move_to_end(root)
                return hit[1]
        result = self._compute_sites_under_root(root)
        with _stats_cache_lock:
            _root_sites_cache[root] = (now + ROOT_SITES_TTL, result)
            _root_sites_cache.move_to_end(root, last=True)
        return result

    def _compute_sites_under_root(self, root):
        """_sites_under_root 的无缓存实现（供缓存未命中时调用）。"""
        try:
            conn = self._conn()
            rows = conn.execute("SELECT DISTINCT site FROM events WHERE site IS NOT NULL AND site<>''").fetchall()
            mrows = conn.execute("SELECT site FROM sites WHERE site IS NOT NULL AND site<>''").fetchall()
            conn.close()
            seen = set()
            for r in rows:
                if r[0]: seen.add(r[0])
            for r in mrows:
                if r[0]: seen.add(r[0])
            result = [s for s in seen if s == root or s.endswith('.' + root)]
            return sorted(result)
        except Exception as e:
            self._log('_sites_under_root ERROR: %s' % e)
            return []
    def add_site(self, site, label=''):
        site = self._normalize_site(site)
        if not site:
            return False, '站点名不合法（应为合法域名，如 example.com）'
        label = (label or '').strip()[:80]
        try:
            import secrets as _secrets
            conn = self._conn()
            conn.execute(
                "INSERT OR IGNORE INTO sites(site, label, created, site_key) VALUES(?,?,?,?)",
                (site, label, int(datetime.now().timestamp() * 1000), _secrets.token_urlsafe(16)))
            conn.commit(); conn.close()
            with _stats_cache_lock:
                _sites_cache.clear()       # 站点列表变更，失效缓存
                _root_sites_cache.clear()  # 主域映射新增站点，失效缓存（P1-3 / P0-E）
                _stats_cache.clear()
            return True, site
        except Exception as e:
            return False, str(e)

    def remove_site(self, site):
        site = self._normalize_site(site)
        if not site:
            return False
        root = self._domain_root(site)
        # 删除主域及所有子域（如 example.com + *.example.com）
        try:
            conn = self._conn()
            conn.execute("DELETE FROM sites WHERE site=? OR site LIKE ?", (root, '%.' + root))
            conn.execute("DELETE FROM events WHERE site=? OR site LIKE ?", (root, '%.' + root))
            conn.commit(); conn.close()
            with _stats_cache_lock:
                _sites_cache.clear()       # 站点列表与统计口径均变化，统一失效缓存（P1-3）
                _root_sites_cache.clear()
                _stats_cache.clear()
            return True
        except Exception:
            return False

    def list_sites(self):
        """返回所有已知站点，按主域归并：子域统一归属到其主域下，只显示主域。含站点级部署令牌 site_key。"""
        try:
            conn = self._conn()
            meta = {}
            for r in conn.execute("SELECT site, label, site_key FROM sites").fetchall():
                if r[0]:
                    meta[r[0]] = {'label': r[1] or '', 'site_key': r[2] or ''}
            seen = set(meta.keys())
            for r in conn.execute("SELECT DISTINCT site FROM events").fetchall():
                if r[0]:
                    seen.add(r[0])
            conn.close()
            # 按主域归并：子域只显示其主域
            roots = {}
            for s in seen:
                root = self._domain_root(s)
                if root not in roots:
                    _m = meta.get(root) or {}
                    roots[root] = {'root': root, 'label': _m.get('label', ''),
                                   'site_key': _m.get('site_key', ''), 'subs': []}
                roots[root]['subs'].append(s)
                # 若主域没有 label，取第一个子域的 label 兜底
                if s != root and not roots[root]['label']:
                    roots[root]['label'] = (meta.get(s) or {}).get('label', '')
            ordered = self._sort_by_order(list(roots.keys()))
            return [{'site': r, 'label': roots[r]['label'], 'site_key': roots[r]['site_key']} for r in ordered]
        except Exception:
            return []

    # ---------------- 数据保留 / 清理 ----------------
    def get_retention_days(self, default=720):
        try:
            conn = self._conn()
            row = conn.execute("SELECT value FROM meta WHERE key='retention_days'").fetchone()
            conn.close()
            if row and row[0]:
                d = int(row[0])
                if d >= 1:
                    # 合规：保留期统一夹在 7–3650 天（极小值会让清理几乎清空统计；过大等于无限留存）
                    return max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, d))
        except Exception:
            pass
        return default

    def set_retention_days(self, days):
        try:
            # 合规：服务端强制范围，防止 API 传 1 天把几乎全部历史数据清掉
            days = max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, int(days)))
            conn = self._conn()
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('retention_days', ?)",
                         (str(days),))
            conn.commit(); conn.close()
            with _stats_cache_lock:
                _stats_cache.clear()   # 保留期影响统计范围，失效缓存（P1-3）
            return days
        except Exception as e:
            self._log('set_retention_days ERROR: %s' % e)
            return None

    # ---------------- 数据合规：CSV 导出开关（默认关闭，按需开启） ----------------
    def get_export_enabled(self):
        """CSV 导出默认关闭；管理员在「数据合规」开启后，管理员账号才可调用 /api/export。"""
        try:
            conn = self._conn()
            row = conn.execute("SELECT value FROM meta WHERE key='export_enabled'").fetchone()
            conn.close()
            return bool(row and str(row[0]).strip() == '1')
        except Exception:
            return False

    def set_export_enabled(self, enabled):
        try:
            on = bool(enabled)
            conn = self._conn()
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('export_enabled', ?)",
                         ('1' if on else '0',))
            conn.commit(); conn.close()
            return on
        except Exception as e:
            self._log('set_export_enabled ERROR: %s' % e)
            return None

    # ---------------- 数据主体请求（DSR）：按访客硬删除 ----------------
    def delete_visitor(self, visitor):
        """硬删除指定访客的全部事件与屏蔽记录（跨全部站点，不可恢复）。返回 (events_deleted, blocked_deleted)。"""
        visitor = (visitor or '').strip()
        if not visitor:
            return 0, 0
        conn = self._conn()
        try:
            n_ev = conn.execute("DELETE FROM events WHERE visitor=?", (visitor,)).rowcount or 0
            n_bl = conn.execute("DELETE FROM blocked_visitors WHERE visitor=?", (visitor,)).rowcount or 0
            conn.commit()
        finally:
            conn.close()
        for _k in list(self._dc_blocked_cache):
            if _k[1] == visitor:
                self._dc_blocked_cache.discard(_k)
        with _stats_cache_lock:
            _stats_cache.clear()
        self._log('delete_visitor: %s (events=%d blocked=%d)' % (self._vid_tag(visitor), n_ev, n_bl))
        return n_ev, n_bl

    # ---------------- 存量数据最小化（一次性） ----------------
    def scrub_legacy_pii(self):
        """一次性清理历史行里的过度采集字段：ua 原文、lang、screen，以及 ref 的 query/fragment。

        仅清理 v1.9.7 之前入库的数据（之后 add_event 已不再写入）；幂等（meta 标记 pii_scrubbed_v1）。
        返回本次处理的行数。"""
        try:
            conn = self._conn()
            done = conn.execute("SELECT value FROM meta WHERE key='pii_scrubbed_v1'").fetchone()
            if done and str(done[0]) == '1':
                conn.close()
                return 0
            max_id = conn.execute("SELECT MAX(id) FROM events").fetchone()[0] or 0
            batch = 20000
            last = 0
            total = 0
            sql = (
                "UPDATE events SET ua='', lang='', screen='', "
                "ref=CASE WHEN ref IS NULL THEN NULL ELSE substr(ref, 1, "
                "  min(CASE WHEN instr(ref,'?')>0 THEN instr(ref,'?')-1 ELSE length(ref) END, "
                "      CASE WHEN instr(ref,'#')>0 THEN instr(ref,'#')-1 ELSE length(ref) END)) END "
                "WHERE id > ? AND id <= ?")
            while last < max_id:
                cur = conn.execute(sql, (last, min(last + batch, max_id + 1)))
                n = cur.rowcount or 0
                conn.commit()
                total += n
                last += batch
                if n == 0 and last >= max_id:
                    break
                if last < max_id:
                    time.sleep(0.05)
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('pii_scrubbed_v1', '1')")
            conn.commit()
            conn.close()
            if total:
                self._log('scrub_legacy_pii: 已最小化 %d 条历史事件（ua/lang/screen 清空，ref 去 query）' % total)
            return total
        except Exception as e:
            self._log('scrub_legacy_pii ERROR: %s' % e)
            return 0

    # ---------------- 潜在询盘（潜在目标访客）页面规则 ----------------
    def get_lead_patterns(self):
        """返回潜在目标访客判定用的路径模式列表（支持 * 通配符）。缺省回退到内置多语种关键词。"""
        try:
            conn = self._conn()
            row = conn.execute("SELECT value FROM meta WHERE key='lead_patterns'").fetchone()
            conn.close()
            if row and row[0]:
                lst = json.loads(row[0])
                if isinstance(lst, list) and lst:
                    return [str(x).strip() for x in lst if str(x).strip()]
        except Exception:
            pass
        return list(StatEngine._INQUIRY_PATH_KEYWORDS)

    def set_lead_patterns(self, patterns):
        """保存潜在目标访客路径模式（列表或换行分隔字符串，支持 * 通配符）。空列表则恢复默认。"""
        if patterns is None:
            patterns = []
        if isinstance(patterns, str):
            patterns = patterns.split('\n')
        lst = [str(x).strip() for x in patterns if str(x).strip()]
        try:
            conn = self._conn()
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('lead_patterns', ?)",
                         (json.dumps(lst, ensure_ascii=False),))
            conn.commit(); conn.close()
        except Exception as e:
            self._log('set_lead_patterns ERROR: %s' % e)
            return None
        self._inquiry_keywords = lst if lst else list(StatEngine._INQUIRY_PATH_KEYWORDS)
        self._build_inquiry_patterns()
        with _stats_cache_lock:
            _stats_cache.clear()   # 询盘规则影响访客页计数与来源归类，失效缓存（P1-3）
        return self._inquiry_keywords

    def _build_inquiry_patterns(self):
        """将 self._inquiry_keywords 编译为 (is_regex, pattern) 列表。
        含 * 视为通配符：转义其余字符后把 * 替换为 .* 并做正则子串匹配；否则按小写子串匹配。"""
        self._inquiry_patterns = []
        for kw in getattr(self, '_inquiry_keywords', []):
            if '*' in kw:
                try:
                    rx = re.compile(re.escape(kw).replace('\\*', '.*'), re.I)
                    self._inquiry_patterns.append((True, rx))
                except Exception:
                    self._inquiry_patterns.append((False, kw.lower()))
            else:
                self._inquiry_patterns.append((False, kw.lower()))

    # ---------------- 时区（自定义统计时区，默认东八区） ----------------
    def get_timezone_offset(self, default=8.0):
        """返回统计时区相对 UTC 的偏移小时数（浮点，默认 8 = 东八区）。"""
        try:
            conn = self._conn()
            row = conn.execute("SELECT value FROM meta WHERE key='timezone_offset'").fetchone()
            conn.close()
            if row and row[0]:
                v = float(row[0])
                if -12.0 <= v <= 14.0:
                    return v
        except Exception:
            pass
        return default

    def set_timezone_offset(self, off):
        """保存统计时区偏移（小时，浮点），并即时重载内存中的时区。"""
        try:
            off = float(off)
        except (ValueError, TypeError):
            return None
        if off < -12.0 or off > 14.0:
            return None
        conn = self._conn()
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('timezone_offset', ?)",
                     (str(off),))
        conn.commit(); conn.close()
        self.reload_timezone()
        with _stats_cache_lock:
            _stats_cache.clear()   # 时区偏移直接改变分桶与趋势结果，必须失效缓存（P1-3）
        return off

    def reload_timezone(self):
        """从 meta 重载统计时区，更新模块级 TZ_BEIJING 全局与 self._tz_offset。"""
        global TZ_BEIJING
        off = self.get_timezone_offset()
        try:
            TZ_BEIJING = timezone(timedelta(hours=off))
        except Exception:
            TZ_BEIJING = timezone(timedelta(hours=8))
        self._tz_offset = off

    def cleanup_old_events(self, days=None, batch=0):
        """删除超过保留期的原始事件，返回删除条数。days=None 时取 meta 中的 retention_days。

        batch>0 时分批删除并在批间短暂 sleep，避免单条大 DELETE 长时间持有写锁，
        否则并发埋点会撞 busy_timeout=5000 后被 add_event 吞掉（静默丢事件）。
        """
        try:
            if days is None:
                days = self.get_retention_days()
            days = max(RETENTION_MIN_DAYS, min(RETENTION_MAX_DAYS, int(days)))
            cutoff = int((datetime.now(TZ_BEIJING) - timedelta(days=days)).timestamp() * 1000)
            conn = self._conn()
            if batch and batch > 0:
                total = 0
                while True:
                    cur = conn.execute(
                        "DELETE FROM events WHERE id IN (SELECT id FROM events WHERE ts < ? LIMIT ?)",
                        (cutoff, batch))
                    n = cur.rowcount or 0
                    conn.commit()
                    total += n
                    if n < batch:
                        break
                    time.sleep(0.2)   # 让出写锁，保证埋点写入不被饿死
            else:
                total = conn.execute("SELECT COUNT(*) FROM events WHERE ts < ?", (cutoff,)).fetchone()[0] or 0
                conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
                conn.commit()
            # 合规：屏蔽记录同步按保留期清理（此前只增不减，4 万+ 行含访客 ID/运营商永久留存）。
            # 事件已被清掉的访客无需再保留屏蔽行；仍活跃的访客下次上报时会被重新判定。
            blocked_deleted = 0
            try:
                cur = conn.execute("DELETE FROM blocked_visitors WHERE created < ?", (cutoff,))
                blocked_deleted = cur.rowcount or 0
            except Exception as e:
                self._log('cleanup blocked_visitors ERROR: %s' % e)
            conn.commit()
            conn.close()
            self._log('cleanup_old_events: 删除 %d 条事件、%d 条屏蔽记录（保留 %d 天）'
                      % (total, blocked_deleted, days))
            return total
        except Exception as e:
            self._log('cleanup_old_events ERROR: %s' % e)
            return 0

    def run_periodic_db_maintenance(self, checkpoint=False, optimize=False):
        """周期数据库维护：WAL checkpoint / sqlite_stat1 优化统计 / 增量回收空闲页。"""
        conn = None
        try:
            conn = self._conn()
            if checkpoint:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            if optimize:
                conn.execute("PRAGMA optimize")
            # 对已开启 auto_vacuum=INCREMENTAL 的库有效；未开启时是 no-op（不会损坏数据）
            conn.execute("PRAGMA incremental_vacuum(2000)")
        except Exception as e:
            self._log('db maintenance ERROR: %s' % e)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    # ---------------- 软屏蔽（异常爬虫访客剔除，可恢复） ----------------
    def block_visitor(self, visitor, site='', reason='', isp='', asn=0):
        """将访客软屏蔽：加入 blocked_visitors。原始事件保留，所有统计读取经视图自动排除。返回 True/False。"""
        visitor = (visitor or '').strip()
        if not visitor:
            return False
        try:
            # 未显式传入 isp/asn 时，尝试从该访客最近一条事件回填，便于屏蔽列表展示
            conn = self._conn()
            if not isp or not asn:
                try:
                    r = conn.execute(
                        "SELECT isp, asn FROM events WHERE visitor=? AND isp IS NOT NULL AND isp<>'' "
                        "ORDER BY ts DESC LIMIT 1", (visitor,)).fetchone()
                    if r and r[0] and not isp:
                        isp = r[0]
                    if r and r[1] and not asn:
                        try:
                            asn = int(r[1])
                        except Exception:
                            asn = 0
                except Exception:
                    pass
            ts = int(datetime.now(TZ_BEIJING).timestamp() * 1000)
            conn.execute(
                "INSERT OR REPLACE INTO blocked_visitors(visitor, site, reason, isp, asn, created) "
                "VALUES(?,?,?,?,?,?)",
                (visitor, (site or '').strip().lower(), (reason or '').strip(), (isp or '').strip(), asn or 0, ts))
            conn.commit(); conn.close()
            with _stats_cache_lock:
                _stats_cache.clear()  # 屏蔽影响统计口径，立即失效缓存（P1-2 / P0-C 加锁）
            self._log('block_visitor: %s (site=%s reason=%s)' % (self._vid_tag(visitor), site, reason))
            return True
        except Exception as e:
            self._log('block_visitor ERROR: %s' % e)
            return False

    def unblock_visitor(self, visitor):
        """解除访客软屏蔽：从 blocked_visitors 移除，其历史数据重新计入统计。返回 True/False。"""
        visitor = (visitor or '').strip()
        if not visitor:
            return False
        try:
            conn = self._conn()
            conn.execute("DELETE FROM blocked_visitors WHERE visitor=?", (visitor,))
            conn.commit(); conn.close()
            for _k in list(self._dc_blocked_cache):
                if _k[1] == visitor:
                    self._dc_blocked_cache.discard(_k)
            with _stats_cache_lock:
                _stats_cache.clear()  # 解除屏蔽后历史数据重新计入，立即失效缓存（P1-2 / P0-C 加锁）
            self._log('unblock_visitor: %s' % self._vid_tag(visitor))
            return True
        except Exception as e:
            self._log('unblock_visitor ERROR: %s' % e)
            return False

    def auto_block_datacenter_visitors(self):
        """启动时回填：将历史事件中属于机房 / 数据中心网络的访客加入 blocked_visitors，
        使其不再计入任何统计（visible_events 视图自动排除）。幂等（INSERT OR REPLACE）。
        P1-8：改为批量 INSERT（executemany）并一次性失效缓存，消除逐访客 N+1 写入与重复清缓存开销。
        返回本次新屏蔽的访客数量。"""
        try:
            conn = self._conn()
            rows = conn.execute(
                "SELECT DISTINCT visitor, site, isp, asn FROM events "
                "WHERE isp IS NOT NULL AND isp<>'' ").fetchall()
            conn.close()
            to_block = []
            seen = set()
            for r in rows:
                vid = r[0] or ''
                site_v = (r[1] or '').strip().lower()
                key = (site_v, vid)
                if not vid or key in self._dc_blocked_cache or key in seen:
                    continue
                isp_v = (r[2] or '').strip()
                asn_v = r[3] or 0
                dc, dc_reason = self.is_data_center_isp(isp_v, asn_v)
                if dc:
                    ts = int(datetime.now(TZ_BEIJING).timestamp() * 1000)
                    to_block.append((vid, site_v, (dc_reason or '').strip(), isp_v, asn_v or 0, ts))
                    seen.add(key)
            n = 0
            if to_block:
                conn = self._conn()
                conn.executemany(
                    "INSERT OR REPLACE INTO blocked_visitors(visitor, site, reason, isp, asn, created) "
                    "VALUES(?,?,?,?,?,?)", to_block)
                conn.commit(); conn.close()
                for (vid, site_v, _, _, _, _) in to_block:
                    self._dc_blocked_cache.add((site_v, vid))
                n = len(to_block)
                with _stats_cache_lock:
                    _stats_cache.clear()
                self._log('auto_block_datacenter: 回填 %d 个机房/数据中心访客' % n)
            return n
        except Exception as e:
            self._log('auto_block_datacenter ERROR: %s' % e)
            return 0

    def clean_stored_paths(self):
        """启动一次性清洗：将历史事件中带查询串(?...)或片段(#...)的路径归一化为静态路径。
        仅处理部署「查询串剥离」前入库、尚未清洗的旧数据；已干净的数据不会被命中。幂等。
        返回被更新的行数。"""
        try:
            conn = self._conn()
            cur = conn.execute(
                "UPDATE events SET path = CASE "
                "WHEN path LIKE '%?%' THEN SUBSTR(path,1,INSTR(path,'?')-1) "
                "WHEN path LIKE '%#%' THEN SUBSTR(path,1,INSTR(path,'#')-1) "
                "ELSE path END "
                "WHERE path LIKE '%?%' OR path LIKE '%#%'"
            )
            n = cur.rowcount
            conn.commit()
            conn.close()
            if n:
                self._log('clean_stored_paths: 归一化 %d 条含查询串/片段的历史路径' % n)
            return n
        except Exception as e:
            self._log('clean_stored_paths ERROR: %s' % e)
            return 0

    def get_blocked_visitors(self, site=None, limit=0, q=''):
        """返回已软屏蔽访客列表（按屏蔽时间倒序）。site 传入时仅返回该主域下屏蔽记录；
        limit>0 限制条数（设置中心列表/搜索用）；q 关键词按 visitor/site/isp/reason 过滤。"""
        try:
            conn = self._conn()
            where = []
            args = []
            if site:
                sites = self._sites_under_root(site)
                if sites:
                    ph = ','.join('?' * len(sites))
                    where.append("(site IN (%s) OR site='')" % ph)
                    args.extend(sites)
                else:
                    conn.close()
                    return []
            q = (q or '').strip()
            if q:
                like = '%' + q.replace('%', '').replace('_', '') + '%'
                where.append("(visitor LIKE ? OR site LIKE ? OR isp LIKE ? OR reason LIKE ?)")
                args.extend([like, like, like, like])
            sql = ("SELECT visitor, site, reason, isp, asn, created FROM blocked_visitors "
                   + (("WHERE " + " AND ".join(where) + " ") if where else "")
                   + "ORDER BY created DESC")
            if limit:
                sql += " LIMIT ?"
                args.append(int(limit))
            rows = conn.execute(sql, tuple(args)).fetchall()
            conn.close()
            out = []
            for r in rows:
                out.append({'visitor': r[0], 'site': r[1] or '', 'reason': r[2] or '',
                            'isp': r[3] or '', 'asn': r[4] or 0, 'created': r[5] or 0})
            return out
        except Exception as e:
            self._log('get_blocked_visitors ERROR: %s' % e)
            return []

    def current_online(self, site, minutes=5):
        """返回近 N 分钟活跃的独立访客数（跨该主域下所有子域）。"""
        try:
            sites = self._sites_under_root(site)
            if not sites:
                return 0
            ph = ','.join('?' * len(sites))
            sp = tuple(sites)
            cutoff = int((datetime.now(TZ_BEIJING) - timedelta(minutes=minutes)).timestamp() * 1000)
            conn = self._conn()
            row = conn.execute(
                "SELECT COUNT(DISTINCT visitor) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=?" % ph,
                sp + (cutoff,)).fetchone()
            conn.close()
            return row[0] or 0
        except Exception as e:
            self._log('current_online ERROR: %s' % e)
            return 0

    def get_stats(self, site, days=30, range_str=None, bypass_cache=False):
        # P0-C：进程内 TTL + LRU 缓存，避免每次刷新重算 30+ 条聚合 SQL；加锁防多线程竞态
        # bypass_cache=True（/api/stats?fresh=1）：跳过读缓存重算，并用新结果刷新同一 key，
        # 避免「手刷看到新数据、下次自动刷新回退旧数据」；key 仍为 (site, days, range_str)，不含 fresh
        key = (site, days, range_str)
        now = time.time()
        if not bypass_cache:
            with _stats_cache_lock:
                hit = _stats_cache.get(key)
                if hit and hit[0] > now:
                    _stats_cache.move_to_end(key)
                    return hit[1]
        payload = self._compute_stats(site, days, range_str)
        if 'error' not in payload:
            with _stats_cache_lock:
                _stats_cache[key] = (now + STATS_CACHE_TTL, payload)
                _stats_cache.move_to_end(key, last=True)
                while len(_stats_cache) > STATS_CACHE_MAX:
                    _stats_cache.popitem(last=False)
        return payload

    def _compute_stats(self, site, days=30, range_str=None):
        try:
            days = int(days)
        except (ValueError, TypeError):
            days = 30
        days = max(1, min(days, 365))
        if not site:
            return {'error': '缺少站点参数'}
        # 主域聚合其下所有子域（www / de / fr 等），看板按主域归并、统计时一并计入
        sites = self._sites_under_root(site)
        if not sites:
            return {'error': '该站点暂无数据'}
        ph = ','.join('?' * len(sites))
        sp = tuple(sites)
        # ===== 解析时间范围（东八区）=====
        start_ms, end_ms, range_label, granularity = self._parse_range(range_str, days)
        # 统计分桶使用「配置时区」偏移（与 Python 侧 TZ_BEIJING、get_months 保持一致），
        # 不再依赖 SQLite 'localtime'（后者取操作系统时区，部署在 UTC 容器/服务器上会导致
        # 分桶标签与 Python 侧计算的 cur 不一致、趋势图整体为空）。
        secs = int(round((getattr(self, '_tz_offset', 8.0)) * 3600))

        with self._conn_cursor() as c:
            # 被软屏蔽占比：events 完整保留被软屏蔽事件，visible_events 视图排除它们，
            # 故差值即为被软屏蔽事件数，无需 JOIN、无需新增表。附加指标，异常降级为 0。
            _blocked_events = _blocked_visible = _blocked_denominator = _blocked_uv = 0
            _blocked_ratio = 0.0
            try:
                _blocked_denominator = c.execute(
                    "SELECT COUNT(*) FROM events WHERE site IN (%s) AND ts>=? AND ts<?" % ph,
                    sp + (start_ms, end_ms)).fetchone()[0] or 0
                _blocked_visible = c.execute(
                    "SELECT COUNT(*) FROM visible_events WHERE site IN (%s) AND ts>=? AND ts<?" % ph,
                    sp + (start_ms, end_ms)).fetchone()[0] or 0
                _blocked_events = _blocked_denominator - _blocked_visible
                _blocked_uv = c.execute(
                    "SELECT COUNT(DISTINCT e.visitor) FROM events e "
                    "JOIN blocked_visitors b ON e.visitor=b.visitor "
                    "WHERE e.site IN (%s) AND e.ts>=? AND e.ts<?" % ph,
                    sp + (start_ms, end_ms)).fetchone()[0] or 0
                _blocked_ratio = (round(_blocked_events * 100.0 / _blocked_denominator, 2)
                                  if _blocked_denominator else 0.0)
            except Exception as _be:
                self._log('blocked ratio ERROR: %s' % _be)

            # ===== 趋势数据：按小时或按天 =====
            if granularity == 'hour':
                # P1-1：单条 GROUP BY 替代逐小时 N+1 查询（SQLite 完成分桶）
                hrows = c.execute(
                    "SELECT strftime('%%Y-%%m-%%d %%H', ts/1000, 'unixepoch', '%+d seconds') h, "
                    "COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? GROUP BY h ORDER BY h" % (secs, ph),
                    sp + (start_ms, end_ms)).fetchall()
                hmap = {r[0]: (r[1] or 0, r[2] or 0) for r in hrows}
                trend = []
                cur = datetime.fromtimestamp(start_ms / 1000, tz=TZ_BEIJING)
                end_dt = datetime.fromtimestamp(end_ms / 1000, tz=TZ_BEIJING)
                while cur < end_dt:
                    hs = cur.strftime('%Y-%m-%d %H')
                    pv, uv = hmap.get(hs, (0, 0))
                    # 标签：HH:MM 或 MM-DD HH（与原逻辑一致）
                    label = cur.strftime('%m-%d %H:00') if (end_dt - cur).days > 0 else cur.strftime('%H:00')
                    # time：完整「YYYY-MM-DD HH:00」；导出等场景需要可独立定位的小时标签
                    trend.append({'label': label, 'time': hs + ':00', 'pv': pv, 'uv': uv})
                    cur += timedelta(hours=1)
                daily = trend
            else:
                # 按天聚合（兼容旧字段名 daily）；P1-1：单条 GROUP BY 替代逐天 N+1
                drows = c.execute(
                    "SELECT strftime('%%Y-%%m-%%d', ts/1000, 'unixepoch', '%+d seconds') d, "
                    "COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? GROUP BY d ORDER BY d" % (secs, ph),
                    sp + (start_ms, end_ms)).fetchall()
                dmap = {r[0]: (r[1] or 0, r[2] or 0) for r in drows}
                daily = []
                cur = datetime.fromtimestamp(start_ms / 1000, tz=TZ_BEIJING)
                end_dt = datetime.fromtimestamp(end_ms / 1000, tz=TZ_BEIJING)
                while cur < end_dt:
                    d = cur.strftime('%Y-%m-%d')
                    pv, uv = dmap.get(d, (0, 0))
                    daily.append({'date': d, 'pv': pv, 'uv': uv})
                    cur += timedelta(days=1)

            # 总量
            tot = c.execute(
                "SELECT COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                sp + (start_ms, end_ms)).fetchone()
            total_pv = tot[0] or 0
            total_uv = tot[1] or 0

            # 会话与跳出率
            bounced = c.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT session FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                "GROUP BY session HAVING COUNT(*)=1)" % ph, sp + (start_ms, end_ms)).fetchone()[0] or 0
            sessions = c.execute(
                "SELECT COUNT(DISTINCT session) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                sp + (start_ms, end_ms)).fetchone()[0] or 0
            bounce = round(100.0 * bounced / sessions, 1) if sessions else 0

            # 平均停留时长（P0-1）：tracker 的 pagehide 会被 visibilitychange 重复触发，且 startTime 不重置，
            # 同一 (session,path) 会出现多条累计 duration。先按 (session,path) 取 MAX 去重，
            # 再跨不同路径 SUM 并按会话级 30 分钟封顶，既去掉重复又不误伤真实多页访问。
            avg_row = c.execute(
                "SELECT AVG(d) FROM ("
                "SELECT session, MIN(SUM(md),%d) d FROM ("
                "SELECT session, path, MAX(MIN(duration,%d)) md FROM visible_events "
                "WHERE site IN (%s) AND type='pagehide' AND ts>=? AND ts<? "
                "GROUP BY session, path) GROUP BY session)"
                % (STAY_CAP_SEC, STAY_CAP_SEC, ph), sp + (start_ms, end_ms)).fetchone()
            avg_duration = int(round(avg_row[0] or 0))

            def top(tbl_col, lim=15, src_col='path'):
                c.execute(
                    "SELECT %s, COUNT(*) c FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY %s ORDER BY c DESC LIMIT %d" % (src_col, ph, src_col, lim),
                    sp + (start_ms, end_ms))
                return [{'name': r[0] or '(未知)', 'value': r[1]} for r in c.fetchall()]

            # 热门页面：按 (子域, 路径) 分组，剥离查询串，保留各自子域，前端据此拼多语言/带 www 的完整链接
            c.execute(
                "SELECT site, %s, COUNT(*) c FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                "GROUP BY site, %s ORDER BY c DESC LIMIT 15" % (_CLEAN_PATH_SQL, ph, _CLEAN_PATH_SQL),
                sp + (start_ms, end_ms))
            pages = [{'name': r[1] or '(未知)', 'value': r[2], 'site': r[0] or ''} for r in c.fetchall()]

            def dist(col, lim=8):
                c.execute(
                    "SELECT %s, COUNT(DISTINCT visitor) c FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY %s ORDER BY c DESC LIMIT %d" % (col, ph, col, lim),
                    sp + (start_ms, end_ms))
                return [{'name': r[0] or '其他', 'value': r[1]} for r in c.fetchall()]

            device = dist('device')
            browser = dist('browser')
            os_dist = dist('os')

            # ===== 来源分类：以每位访客「落地来源」（窗口内首条 pageview 的 referrer）为唯一归属，
            #      使各来源独立访客数之和 == 概览总独立访客数（不重复计数）=====
            cat_counter = {}
            dom_counter = {}
            try:
                for r in c.execute(self._landing_refs_sql(ph),
                                   sp + (start_ms, end_ms)).fetchall():
                    ref = r[1] or ''
                    category, host = self.classify_source(ref, site)
                    cat_counter[category] = cat_counter.get(category, 0) + 1   # 每位访客计 1
                    if host:
                        dom_counter[host] = dom_counter.get(host, 0) + 1
            except Exception as e:
                self._log('get_stats sources ERROR: %s' % e)
            SOURCE_LABELS = {'search': '搜索引擎', 'ai': 'AI 工具', 'social': '社交媒体',
                             'link': '外部链接', 'direct': '直接访问'}
            sources = sorted(
                [{'category': k, 'label': SOURCE_LABELS.get(k, k), 'value': v}
                 for k, v in cat_counter.items()],
                key=lambda x: -x['value'])
            referrer = sorted(
                [{'name': k, 'value': v} for k, v in dom_counter.items()],
                key=lambda x: -x['value'])[:15]

            # ===== 子域/语言站点分布（同一主域下各子域名，按独立访客）=====
            subdomains = []
            try:
                c.execute(
                    "SELECT site, COUNT(DISTINCT visitor) c FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY site ORDER BY c DESC" % ph, sp + (start_ms, end_ms))
                subdomains = [{'name': r[0], 'value': r[1]} for r in c.fetchall()]
            except Exception as e:
                self._log('get_stats subdomains ERROR: %s' % e)

            # ===== 地域：国家 -> 城市 从属树 =====
            geo_tree = []
            try:
                country_totals = {}
                c.execute(
                    "SELECT country_name, COUNT(DISTINCT visitor) c FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? AND country_name<>'' "
                    "GROUP BY country_name" % ph, sp + (start_ms, end_ms))
                for r in c.fetchall():
                    country_totals[r[0]] = r[1] or 0
                c.execute(
                    "SELECT country_code, country_name, city, COUNT(DISTINCT visitor) c FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? AND country_name<>'' "
                    "GROUP BY country_name, city" % ph, sp + (start_ms, end_ms))
                tree = {}
                for r in c.fetchall():
                    cc, cname, city, cval = r[0], r[1], r[2], r[3] or 0
                    node = tree.setdefault(cname, {'code': cc or '', 'name': cname,
                                                   'value': country_totals.get(cname, 0), 'cities': {}})
                    if cc and not node['code']:
                        node['code'] = cc
                    if city:
                        node['cities'][city] = node['cities'].get(city, 0) + cval
                for cname, node in tree.items():
                    cities_sorted = sorted(
                        [{'name': k, 'value': v} for k, v in node['cities'].items() if k],
                        key=lambda x: -x['value'])[:12]
                    geo_tree.append({
                        'code': node['code'], 'name': node['name'],
                        'value': node['value'], 'cities': cities_sorted,
                    })
                geo_tree.sort(key=lambda x: -x['value'])
            except Exception as e:
                self._log('get_stats geo_tree ERROR: %s' % e)

            # ===== 新访客 vs 回访客（按首次到访时间，相对区间起点）=====
            nr = {'new': 0, 'returning': 0, 'new_pct': 0, 'returning_pct': 0}
            try:
                # P1-9：外层补时间下界（保留期内），避免对全量历史无界扫描；结果等价于「首访在窗口前=回访」
                cutoff = int((datetime.now(TZ_BEIJING) - timedelta(days=self.get_retention_days())).timestamp() * 1000)
                c.execute(
                    "SELECT visitor, MIN(ts) FROM visible_events WHERE site IN (%s) AND ts>=? AND visitor IN "
                    "(SELECT DISTINCT visitor FROM visible_events WHERE site IN (%s) AND ts>=? AND ts<?) "
                    "GROUP BY visitor" % (ph, ph),
                    sp + (cutoff,) + sp + (start_ms, end_ms))
                for r in c.fetchall():
                    if (r[1] or 0) < start_ms:
                        nr['returning'] += 1
                    else:
                        nr['new'] += 1
                tot_nr = nr['new'] + nr['returning']
                if tot_nr:
                    nr['new_pct'] = round(100.0 * nr['new'] / tot_nr, 1)
                    nr['returning_pct'] = round(100.0 * nr['returning'] / tot_nr, 1)
            except Exception as e:
                self._log('get_stats new_returning ERROR: %s' % e)

            # ===== 落地页 / 退出页（按会话首/末页面，访客数排名；按 子域+路径 分组，剥离查询串）=====
            landing_pages = []
            exit_pages = []
            try:
                c.execute(
                    "SELECT site, cp, COUNT(*) c FROM ("
                    "SELECT site, visitor, %s AS cp, ROW_NUMBER() OVER (PARTITION BY visitor ORDER BY ts ASC) rn "
                    "FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?"
                    ") WHERE rn=1 GROUP BY site, cp ORDER BY c DESC LIMIT 10" % (_CLEAN_PATH_SQL, ph),
                    sp + (start_ms, end_ms))
                landing_pages = [{'site': r[0] or '', 'path': r[1] or '/', 'value': r[2]} for r in c.fetchall()]
                c.execute(
                    "SELECT site, cp, COUNT(*) c FROM ("
                    "SELECT site, visitor, %s AS cp, ROW_NUMBER() OVER (PARTITION BY visitor ORDER BY ts DESC) rn "
                    "FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?"
                    ") WHERE rn=1 GROUP BY site, cp ORDER BY c DESC LIMIT 10" % (_CLEAN_PATH_SQL, ph),
                    sp + (start_ms, end_ms))
                exit_pages = [{'site': r[0] or '', 'path': r[1] or '/', 'value': r[2]} for r in c.fetchall()]
            except Exception as e:
                self._log('get_stats landing/exit ERROR: %s' % e)

            # ===== 访问深度分布（按访客访问的不同页面数分桶）=====
            depth_distribution = []
            try:
                c.execute(
                    "SELECT (CASE WHEN np=1 THEN '1' WHEN np BETWEEN 2 AND 3 THEN '2-3' WHEN np BETWEEN 4 AND 6 THEN '4-6' ELSE '7+' END) AS bucket, COUNT(*) c FROM ("
                    "SELECT visitor, COUNT(DISTINCT path) np FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY visitor) GROUP BY bucket" % ph, sp + (start_ms, end_ms))
                raw_depth = {r[0]: r[1] for r in c.fetchall()}
                depth_distribution = [
                    {'bucket': '1', 'value': raw_depth.get('1', 0)},
                    {'bucket': '2-3', 'value': raw_depth.get('2-3', 0)},
                    {'bucket': '4-6', 'value': raw_depth.get('4-6', 0)},
                    {'bucket': '7+', 'value': raw_depth.get('7+', 0)},
                ]
            except Exception as e:
                self._log('get_stats depth ERROR: %s' % e)

            # ===== 页面平均停留时长（pagehide 时长，按 子域+路径 聚合，剥离查询串）=====
            page_dwell = []
            try:
                # 页面级同样先按 (visitor,session,清洗后的path) 取 MAX 去重（P0-1），
                # 否则重复 pagehide 既拉高 AVG 又放大样本数 views。
                c.execute(
                    "SELECT site, path, AVG(md), COUNT(*) FROM ("
                    "SELECT site, %s AS path, visitor, session, MAX(MIN(duration,?)) md "
                    "FROM visible_events WHERE site IN (%s) AND type='pagehide' AND ts>=? AND ts<? "
                    "GROUP BY site, %s, visitor, session) "
                    "GROUP BY site, path HAVING COUNT(*)>=1 ORDER BY COUNT(*) DESC LIMIT 15"
                    % (_CLEAN_PATH_SQL, ph, _CLEAN_PATH_SQL),
                    (STAY_CAP_SEC,) + sp + (start_ms, end_ms))
                page_dwell = [{'site': r[0] or '', 'path': r[1] or '/', 'avg': int(round(r[2] or 0)), 'views': r[3]} for r in c.fetchall()]
            except Exception as e:
                self._log('get_stats page_dwell ERROR: %s' % e)

            # ===== 当前在线（近 5 分钟活跃独立访客）=====
            online = self.current_online(site, 5)

            # ===== Core Web Vitals（页面性能，perf 事件聚合，按设备分组）=====
            _PERF_KEYS = ('fcp', 'lcp', 'ttfb', 'cls', 'speed_index')
            perf_overall = {k: 0 for k in _PERF_KEYS}
            perf_pages = []
            perf_by_device = {}

            def _p75(vals):
                if not vals:
                    return 0
                s = sorted(vals)
                n = len(s)
                idx = int(0.75 * (n - 1))
                return round(s[idx], 3)

            try:
                c.execute(
                    "SELECT site, path, meta, device FROM visible_events WHERE site IN (%s) AND type='perf' AND ts>=? AND ts<?"
                    % ph, sp + (start_ms, end_ms))
                all_values = {k: [] for k in _PERF_KEYS}  # 用于计算整体 p75
                perf_event_count = 0
                pacc = {}  # key: (site, path)
                for r in c.fetchall():
                    perf_event_count += 1
                    site_k = (r[0] or '').strip().lower()
                    path = r[1] or '/'
                    dev = (r[3] or '未知')
                    try:
                        m = json.loads(r[2]) if r[2] else {}
                    except Exception:
                        m = {}
                    if not isinstance(m, dict):
                        continue
                    # 先统一归一化（处理 ms 误存、过滤极端异常值），后续聚合均用归一化后的值
                    norm = {k: _normalize_perf(k, m.get(k)) for k in _PERF_KEYS}
                    for k in _PERF_KEYS:
                        v = norm[k]
                        if v is not None:
                            all_values[k].append(v)
                    sp_key = (site_k, path)
                    pa = pacc.setdefault(sp_key, {k: [0, 0] for k in _PERF_KEYS})
                    pa['views'] = pa.get('views', 0) + 1
                    for k in _PERF_KEYS:
                        v = norm[k]
                        if v is not None:
                            pa[k][0] += v
                            pa[k][1] += 1
                    # 按设备分组聚合
                    if dev not in perf_by_device:
                        perf_by_device[dev] = {'values': {k: [] for k in _PERF_KEYS}, 'pacc': {}, 'count': 0}
                    d = perf_by_device[dev]
                    d['count'] += 1
                    for k in _PERF_KEYS:
                        v = norm[k]
                        if v is not None:
                            d['values'][k].append(v)
                    dpa = d['pacc'].setdefault(sp_key, {k: [0, 0] for k in _PERF_KEYS})
                    dpa['views'] = dpa.get('views', 0) + 1
                    for k in _PERF_KEYS:
                        v = norm[k]
                        if v is not None:
                            dpa[k][0] += v
                            dpa[k][1] += 1
                # 整体与设备汇总使用 p75（与 PageSpeed Insights 字段数据对齐，比均值更抗极端值）
                perf_overall = {k: _p75(all_values[k]) for k in _PERF_KEYS}
                ptmp = []
                for (sk, path), pa in pacc.items():
                    if pa['views'] < 1:
                        continue
                    ptmp.append({
                        'site': sk, 'path': path, 'views': pa['views'],
                        'fcp': round(pa['fcp'][0] / pa['fcp'][1], 3) if pa['fcp'][1] else 0,
                        'lcp': round(pa['lcp'][0] / pa['lcp'][1], 3) if pa['lcp'][1] else 0,
                        'ttfb': round(pa['ttfb'][0] / pa['ttfb'][1], 3) if pa['ttfb'][1] else 0,
                        'cls': round(pa['cls'][0] / pa['cls'][1], 3) if pa['cls'][1] else 0,
                        'speed_index': round(pa['speed_index'][0] / pa['speed_index'][1], 3) if pa['speed_index'][1] else 0,
                    })
                ptmp.sort(key=lambda x: -x['views'])
                perf_pages = ptmp[:15]
                # 逐设备汇总
                for dev, d in perf_by_device.items():
                    dev_pages = []
                    for (sk, path), pa in d['pacc'].items():
                        if pa['views'] < 1:
                            continue
                        dev_pages.append({
                            'site': sk, 'path': path, 'views': pa['views'],
                            'fcp': round(pa['fcp'][0] / pa['fcp'][1], 3) if pa['fcp'][1] else 0,
                            'lcp': round(pa['lcp'][0] / pa['lcp'][1], 3) if pa['lcp'][1] else 0,
                            'ttfb': round(pa['ttfb'][0] / pa['ttfb'][1], 3) if pa['ttfb'][1] else 0,
                            'cls': round(pa['cls'][0] / pa['cls'][1], 3) if pa['cls'][1] else 0,
                            'speed_index': round(pa['speed_index'][0] / pa['speed_index'][1], 3) if pa['speed_index'][1] else 0,
                        })
                    dev_pages.sort(key=lambda x: -x['views'])
                    perf_by_device[dev] = {
                        'summary': {k: _p75(d['values'][k]) for k in _PERF_KEYS},
                        'pages': dev_pages[:15],
                        'count': d['count'],
                    }
            except Exception as e:
                self._log('get_stats perf ERROR: %s' % e)

            # ===== 流量异常告警（当前区间 vs 上一等长区间）=====
            anomaly = {'level': 'ok', 'type': '', 'cur_pv': total_pv, 'prev_pv': 0, 'ratio': 0}
            try:
                span = end_ms - start_ms
                if span > 0:
                    p_start = start_ms - span
                    p_end = start_ms
                    prow = c.execute(
                        "SELECT COUNT(*) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?"
                        % ph, sp + (p_start, p_end)).fetchone()
                    prev_pv = prow[0] or 0
                    anomaly['prev_pv'] = prev_pv
                    if prev_pv > 0 and total_pv > 0:
                        ratio = total_pv / float(prev_pv)
                        anomaly['ratio'] = round(ratio, 2)
                        if ratio >= 1.8:
                            anomaly['level'] = 'warn'
                            anomaly['type'] = 'spike'
                        elif ratio <= 0.55:
                            anomaly['level'] = 'warn'
                            anomaly['type'] = 'drop'
            except Exception as e:
                self._log('get_stats anomaly ERROR: %s' % e)

            # ===== 上一周期对比（环比）：本期 vs 上一个等长周期 =====
            prev = {'pv': 0, 'uv': 0, 'sessions': 0, 'bounce': 0.0,
                    'avg_duration': 0, 'ppv': 0.0, 'daily_prev': []}
            try:
                span = end_ms - start_ms
                p_start = start_ms - span
                p_end = start_ms

                def _bounds_list(gran, s_ms, e_ms):
                    out = []
                    if gran == 'hour':
                        cur = datetime.fromtimestamp(s_ms / 1000, tz=TZ_BEIJING)
                        endd = datetime.fromtimestamp(e_ms / 1000, tz=TZ_BEIJING)
                        while cur < endd:
                            out.append(self._hour_bounds(cur.strftime('%Y-%m-%d %H')))
                            cur += timedelta(hours=1)
                    else:
                        cur = datetime.fromtimestamp(s_ms / 1000, tz=TZ_BEIJING)
                        endd = datetime.fromtimestamp(e_ms / 1000, tz=TZ_BEIJING)
                        while cur < endd:
                            out.append(self._bj_day_bounds(cur.strftime('%Y-%m-%d')))
                            cur += timedelta(days=1)
                    return out

                # P0-D：上一周期趋势改为单条 GROUP BY（SQLite 完成分桶），消除逐桶 N+1 查询
                if granularity == 'hour':
                    pcol = "strftime('%%Y-%%m-%%d %%H', ts/1000, 'unixepoch', '%+d seconds')" % secs
                else:
                    pcol = "strftime('%%Y-%%m-%%d', ts/1000, 'unixepoch', '%+d seconds')" % secs
                prev_rows = c.execute(
                    "SELECT %s AS b, COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? GROUP BY b ORDER BY b" % (pcol, ph),
                    sp + (p_start, p_end)).fetchall()
                prev_map = {r[0]: (r[1] or 0, r[2] or 0) for r in prev_rows}
                daily_prev = []
                for (b0, b1) in _bounds_list(granularity, p_start, p_end):
                    cur = datetime.fromtimestamp(b0 / 1000, tz=TZ_BEIJING)
                    label = cur.strftime('%Y-%m-%d %H') if granularity == 'hour' else cur.strftime('%Y-%m-%d')
                    pv, uv = prev_map.get(label, (0, 0))
                    daily_prev.append({'pv': pv, 'uv': uv})
                p_tot = c.execute(
                    "SELECT COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                    sp + (p_start, p_end)).fetchone()
                prev_pv = p_tot[0] or 0
                prev_uv = p_tot[1] or 0
                p_bounced = c.execute(
                    "SELECT COUNT(*) FROM (SELECT session FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY session HAVING COUNT(*)=1)" % ph, sp + (p_start, p_end)).fetchone()[0] or 0
                p_sessions = c.execute(
                    "SELECT COUNT(DISTINCT session) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                    sp + (p_start, p_end)).fetchone()[0] or 0
                prev_bounce = round(100.0 * p_bounced / p_sessions, 1) if p_sessions else 0
                p_avg = c.execute(
                    "SELECT AVG(d) FROM (SELECT session, MIN(SUM(md),%d) d FROM ("
                    "SELECT session, path, MAX(MIN(duration,%d)) md FROM visible_events "
                    "WHERE site IN (%s) AND type='pagehide' AND ts>=? AND ts<? "
                    "GROUP BY session, path) GROUP BY session)"
                    % (STAY_CAP_SEC, STAY_CAP_SEC, ph), sp + (p_start, p_end)).fetchone()
                prev_avg = int(round(p_avg[0] or 0))
                prev['pv'] = prev_pv
                prev['uv'] = prev_uv
                prev['sessions'] = p_sessions
                prev['bounce'] = prev_bounce
                prev['avg_duration'] = prev_avg
                prev['ppv'] = round(prev_pv / prev_uv, 2) if prev_uv else 0
                prev['daily_prev'] = daily_prev
            except Exception as e:
                self._log('get_stats prev ERROR: %s' % e)

            return {
                'site': site, 'root': self._domain_root(site), 'sites': sites,
                'days': days, 'range_label': range_label, 'granularity': granularity,
                'daily': daily,
                'total_pv': total_pv, 'total_uv': total_uv, 'total_sessions': sessions,
                'bounce': bounce, 'avg_duration': avg_duration,
                'pages': pages, 'referrer': referrer, 'sources': sources,
                'subdomains': subdomains,
                'device': device, 'browser': browser, 'os': os_dist,
                'countries': geo_tree,
                'geo_enabled': self.geo_enabled(),
                'maxminddb_available': self.maxminddb_available(),
                # 新增指标
                'online': online,
                'new_returning': nr,
                'landing_pages': landing_pages,
                'exit_pages': exit_pages,
                'depth_distribution': depth_distribution,
                'page_dwell': page_dwell,
                'perf_overall': perf_overall,
                'perf_count': perf_event_count,
                'perf_pages': perf_pages,
                'perf_by_device': perf_by_device,
                'anomaly': anomaly,
                'prev': prev,
                'blocked_events': _blocked_events,
                'blocked_visible': _blocked_visible,
                'blocked_denominator': _blocked_denominator,
                'blocked_uv': _blocked_uv,
                'blocked_ratio': _blocked_ratio,
                'blocked_asn_enabled': self.asn_enabled(),
            }

    def get_sites_overview(self, days=30, range_str=None):
        """多站点数据一览（概览页「你的网站」式预览）。

        每个站点返回：当前区间 PV / UV / 跳出率 + 分桶趋势（trend/trend_uv），
        以及固定窗口 今天 / 昨天 / 过去7天 的 PV / UV / 跳出率；
        另返回全部站点合计 summary（按站点求和，UV 为各站点独立访客之和）。"""
        try:
            days = int(days)
        except (ValueError, TypeError):
            days = 30
        days = max(1, min(days, 365))
        start_ms, end_ms, range_label, granularity = self._parse_range(range_str, days)
        secs = int(round((getattr(self, '_tz_offset', 8.0)) * 3600))
        # 分桶键与 _compute_stats 的 trend 完全一致（小时：%Y-%m-%d %H；天：%Y-%m-%d）
        buckets = []
        cur = datetime.fromtimestamp(start_ms / 1000, tz=TZ_BEIJING)
        end_dt = datetime.fromtimestamp(end_ms / 1000, tz=TZ_BEIJING)
        if granularity == 'hour':
            while cur < end_dt:
                buckets.append((cur.strftime('%Y-%m-%d %H'), cur.strftime('%Y-%m-%d %H:00')))
                cur += timedelta(hours=1)
        else:
            while cur < end_dt:
                d = cur.strftime('%Y-%m-%d')
                buckets.append((d, d))
                cur += timedelta(days=1)
        bindex = {k: i for i, (k, _) in enumerate(buckets)}

        # 固定窗口（东八区自然日）：今天 / 昨天 / 过去7天（含今天）
        now_bj = datetime.now(TZ_BEIJING)
        today_start = int(datetime.combine(now_bj.date(), datetime.min.time(), tzinfo=TZ_BEIJING).timestamp() * 1000)
        now_ms = int(now_bj.timestamp() * 1000)
        yday_start = today_start - 86400000
        week_start = today_start - 6 * 86400000

        def win_stat(c, ph, sp, s, e):
            row = c.execute(
                "SELECT COUNT(*), COUNT(DISTINCT visitor), COUNT(DISTINCT session) FROM visible_events "
                "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                sp + (s, e)).fetchone()
            pv, uv, sess = (row[0] or 0), (row[1] or 0), (row[2] or 0)
            bounced = 0
            if sess:
                bounced = c.execute(
                    "SELECT COUNT(*) FROM (SELECT session FROM visible_events "
                    "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                    "GROUP BY session HAVING COUNT(*)=1)" % ph,
                    sp + (s, e)).fetchone()[0] or 0
            return {'pv': pv, 'uv': uv, 'bounce': round(100.0 * bounced / sess, 1) if sess else 0,
                    '_sess': sess, '_bounced': bounced}

        items = []
        acc = {'cur': [0, 0, 0, 0], 'today': [0, 0, 0, 0],
               'yesterday': [0, 0, 0, 0], 'last7': [0, 0, 0, 0]}   # pv, uv, sess, bounced

        def _acc(key, d):
            a = acc[key]
            a[0] += d['pv']; a[1] += d['uv']; a[2] += d['_sess']; a[3] += d['_bounced']

        try:
            with self._conn_cursor() as c:
                metas = [m for m in self.list_sites()[:60] if (m.get('site') or '')]
                root_subs = {}
                all_subs = []
                for meta in metas:
                    root = meta['site']
                    subs = self._sites_under_root(root) or [root]
                    root_subs[root] = subs
                    for s in subs:
                        if s not in all_subs:
                            all_subs.append(s)

                # v1.11.7：今天/昨天/过去7天 三个固定窗口改为「一次 GROUP BY site」，
                # 取代逐站 3×2 次查询；汇总口径不变（各站 UV 相加），每站不再返回固定窗口字段
                def win_by_site(s, e):
                    if not all_subs:
                        return {}
                    _ph = ','.join('?' * len(all_subs))
                    rows = c.execute(
                        "SELECT site, COUNT(*), COUNT(DISTINCT visitor), COUNT(DISTINCT session) "
                        "FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                        "GROUP BY site" % _ph,
                        tuple(all_subs) + (s, e)).fetchall()
                    br = dict((r[0], r[1] or 0) for r in c.execute(
                        "SELECT site, COUNT(*) FROM (SELECT site, session FROM visible_events "
                        "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                        "GROUP BY site, session HAVING COUNT(*)=1) GROUP BY site" % _ph,
                        tuple(all_subs) + (s, e)).fetchall())
                    out = {}
                    for site, pv, uv, sess in rows:
                        b = br.get(site, 0)
                        out[site] = {'pv': pv or 0, 'uv': uv or 0, '_sess': sess or 0,
                                     '_bounced': b,
                                     'bounce': round(100.0 * b / sess, 1) if sess else 0}
                    return out

                def agg_win(m, subs):
                    a = {'pv': 0, 'uv': 0, '_sess': 0, '_bounced': 0}
                    for s in subs:
                        d = m.get(s)
                        if d:
                            a['pv'] += d['pv']; a['uv'] += d['uv']
                            a['_sess'] += d['_sess']; a['_bounced'] += d['_bounced']
                    a['bounce'] = round(100.0 * a['_bounced'] / a['_sess'], 1) if a['_sess'] else 0
                    return a

                m_today = win_by_site(today_start, max(now_ms, today_start + 1))
                m_yday = win_by_site(yday_start, today_start)
                m_7d = win_by_site(week_start, max(now_ms, week_start + 1))

                for meta in metas:
                    root = meta['site']
                    subs = root_subs[root]
                    ph = ','.join('?' * len(subs))
                    sp = tuple(subs)
                    w_cur = win_stat(c, ph, sp, start_ms, end_ms)
                    _acc('cur', w_cur)
                    _acc('today', agg_win(m_today, subs))
                    _acc('yesterday', agg_win(m_yday, subs))
                    _acc('last7', agg_win(m_7d, subs))
                    tpv = [0] * len(buckets)
                    tuv = [0] * len(buckets)
                    if buckets:
                        if granularity == 'hour':
                            trows = c.execute(
                                "SELECT strftime('%%Y-%%m-%%d %%H', ts/1000, 'unixepoch', '%+d seconds') b, "
                                "COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                                "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                                "GROUP BY b" % (secs, ph),
                                sp + (start_ms, end_ms)).fetchall()
                        else:
                            trows = c.execute(
                                "SELECT strftime('%%Y-%%m-%%d', ts/1000, 'unixepoch', '%+d seconds') b, "
                                "COUNT(*), COUNT(DISTINCT visitor) FROM visible_events "
                                "WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<? "
                                "GROUP BY b" % (secs, ph),
                                sp + (start_ms, end_ms)).fetchall()
                        for b, p, u in trows:
                            idx = bindex.get(b)
                            if idx is not None:
                                tpv[idx] = p or 0
                                tuv[idx] = u or 0
                    item = {'site': root, 'label': meta.get('label') or '',
                            'pv': w_cur['pv'], 'uv': w_cur['uv'], 'bounce': w_cur['bounce'],
                            'trend': tpv, 'trend_uv': tuv}
                    items.append(item)
        except Exception as e:
            self._log('get_sites_overview ERROR: %s' % e)

        def pack(a):
            pv, uv, sess, bounced = a
            return {'pv': pv, 'uv': uv, 'bounce': round(100.0 * bounced / sess, 1) if sess else 0}

        # 顺序与设置中心「站点与埋点」列表一致（list_sites 已按用户自定义顺序排序；不再按 PV 重排）
        return {'range_label': range_label, 'granularity': granularity,
                'bucket_labels': [lbl for _, lbl in buckets],
                'summary': {'range': pack(acc['cur']), 'today': pack(acc['today']),
                            'yesterday': pack(acc['yesterday']), 'last7': pack(acc['last7'])},
                'sites': items, 'updated': int(time.time())}

    def get_visitors(self, site, days=30, range_str=None, visitor_limit=200, event_limit=3000,
                     source=None, refdomain=None, inquiry=None, limit_cap=500):
        """按访客聚合其动作序列（Clicky 风格访客会话）。source=来源类型(search/ai/social/link/direct)，refdomain=来源域名（host）。
        limit_cap：访客条数上限（API 默认 500；管理员 CSV 导出传更高上限）。"""
        try:
            days = int(days)
        except (ValueError, TypeError):
            days = 30
        days = max(1, min(days, 365))
        try:
            cap = max(1, min(int(limit_cap or 500), 5000))
        except (ValueError, TypeError):
            cap = 500
        visitor_limit = max(1, min(int(visitor_limit or 200), cap))
        event_limit = max(1, min(int(event_limit or 3000), 10000))
        if not site:
            return {'visitors': [], 'total_visitors': 0, 'inquiry_count': 0, 'suspect_count': 0}
        sites = self._sites_under_root(site)
        if not sites:
            return {'visitors': [], 'total_visitors': 0, 'inquiry_count': 0, 'suspect_count': 0}
        ph = ','.join('?' * len(sites))
        sp = tuple(sites)
        start_ms, end_ms, _, _ = self._parse_range(range_str, days)
        buckets = {}   # 访客分桶（在异常降级分支外先行初始化，避免 UnboundLocalError，P0-A）
        try:
            conn = self._conn()
            rows = conn.execute(
                "SELECT ts, visitor, session, type, path, ref, device, browser, os, "
                "country_code, country_name, city, duration, site, isp, asn "
                "FROM visible_events WHERE site IN (%s) AND type IN ('pageview','pagehide','perf') AND ts>=? AND ts<? ORDER BY ts DESC LIMIT ?" % ph,
                sp + (start_ms, end_ms, event_limit)).fetchall()
            # ===== 真实独立访客总数 / 询盘访客总数：全周期 SQL 统计，覆盖 3000 事件截断与 200 分页限制 =====
            total_visitors = 0
            inquiry_count_full = 0
            try:
                # 询盘访客集合：与 _is_potential_inquiry 口径一致（URL 解码后子串/通配符匹配，含 CJK），全周期
                dist_paths = conn.execute(
                    "SELECT DISTINCT visitor, %s FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % (_CLEAN_PATH_SQL, ph),
                    sp + (start_ms, end_ms)).fetchall()
                inquiry_vis = set()
                _seen = set()
                for vid, p in dist_paths:
                    k = (vid, p)
                    if k in _seen:
                        continue
                    _seen.add(k)
                    if self._inquiry_path_match(unquote(p or '').lower()):
                        inquiry_vis.add(vid)
                inquiry_count_full = len(inquiry_vis)

                if source or refdomain or inquiry:
                    # 仅统计满足筛选条件的独立访客（落地来源归属 + 询盘命中）
                    matched = 0
                    for r in conn.execute(self._landing_refs_sql(ph),
                                       sp + (start_ms, end_ms)).fetchall():
                        vid = r[0]
                        if inquiry and vid not in inquiry_vis:
                            continue
                        cat, host = self.classify_source(r[1] or '', site)
                        if source and cat != source:
                            continue
                        if refdomain and host != (refdomain or '').lower():
                            continue
                        matched += 1
                    total_visitors = matched
                else:
                    total_visitors = conn.execute(
                        "SELECT COUNT(DISTINCT visitor) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=? AND ts<?" % ph,
                        sp + (start_ms, end_ms)).fetchone()[0] or 0
            except Exception as e:
                self._log('get_visitors total_visitors ERROR: %s' % e)
                # 降级：保留已初始化的计数（total_visitors / inquiry_count_full），
                # 原代码引用尚未构建的 buckets 会触发 UnboundLocalError 进而整页访客为空并泄漏连接（P0-A）
            inquiry_count = inquiry_count_full
            try:
                conn.close()
            except Exception:
                pass
            for r in rows:
                if r[3] == 'perf':
                    continue  # 性能探针不参与访客聚合：perf-only 访问端（预览/预取）不应显示为 0 页面访客
                vid = r[1] or '(未知)'
                b = buckets.get(vid)
                if b is None:
                    b = {
                        'visitor': vid,
                        'first_time': r[0],
                        'last_time': r[0],
                        'country': r[10] or '',
                        'cc': r[9] or '',
                        'city': r[11] or '',
                        'device': r[6] or '桌面',
                        'browser': r[7] or '其他',
                        'os': r[8] or '',
                        'site': r[13] or '',
                        'isp': r[14] or '',
                        'asn': r[15] or 0,
                        'referer': r[5] or '',
                        'pv': 0,
                        'duration_total': 0,
                        'event_count': 0,
                        'pages': {},
                        'hide_pages': {},
                    }
                    buckets[vid] = b
                ts = r[0]
                if ts < b['first_time']:
                    b['first_time'] = ts
                if ts > b['last_time']:
                    b['last_time'] = ts
                    # 以最新一条的地理/设备信息为准
                    if r[10]:
                        b['country'] = r[10]
                    if r[9]:
                        b['cc'] = r[9]
                    if r[11]:
                        b['city'] = r[11]
                    if r[6]:
                        b['device'] = r[6]
                    if r[7]:
                        b['browser'] = r[7]
                    if r[8]:
                        b['os'] = r[8]
                    if r[13]:
                        b['site'] = r[13]
                    if r[14]:
                        b['isp'] = r[14]
                    if r[15]:
                        b['asn'] = r[15]
                if r[3] == 'pageview':
                    b['pv'] += 1
                    path = _clean_path(r[4])
                    p = b['pages'].get(path)
                    if p is None:
                        p = {'count': 0, 'first_ms': ts, 'last_ms': ts}
                        b['pages'][path] = p
                    p['count'] += 1
                    if ts > p['last_ms']:
                        p['last_ms'] = ts
                    if ts < p['first_ms']:
                        p['first_ms'] = ts
                    if path in b['hide_pages']:
                        del b['hide_pages'][path]
                elif r[3] == 'pagehide':
                    path = _clean_path(r[4])
                    if path not in b['pages']:
                        p = b['hide_pages'].get(path)
                        if p is None:
                            p = {'count': 0, 'first_ms': ts, 'last_ms': ts}
                            b['hide_pages'][path] = p
                        p['count'] += 1
                        if ts > p['last_ms']:
                            p['last_ms'] = ts
                        if ts < p['first_ms']:
                            p['first_ms'] = ts
                b['duration_total'] += min(int(r[12] or 0), STAY_CAP_SEC)
                b['event_count'] += 1
                if r[5] and not b['referer']:
                    b['referer'] = r[5]
            # ===== 按来源类型 / 来源域名筛选（点击来源明细时触发）=====
            # 自身域名引荐归并为直接访问
            for b in buckets.values():
                if b.get('referer'):
                    cat, _ = self.classify_source(b['referer'], site)
                    if cat == 'direct':
                        b['referer'] = ''
            if source or refdomain:
                def _match(b):
                    cat, host = self.classify_source(b.get('referer') or '', site)
                    if source and cat != source:
                        return False
                    if refdomain and host != (refdomain or '').lower():
                        return False
                    return True
                buckets = {k: b for k, b in buckets.items() if _match(b)}
            # 构建「不同页面」去重列表（按最后访问时间倒序），单日内同一访客不重复建、只累加不同页面的访问动作
            for b in buckets.values():
                plist = []
                all_paths = dict(b['pages'])
                for path, p in b['hide_pages'].items():
                    if path not in all_paths:
                        all_paths[path] = p
                for path, p in all_paths.items():
                    plist.append({'path': path, 'count': p['count'],
                                  'site': b['site'], 'first_ms': p['first_ms'], 'last_ms': p['last_ms']})
                plist.sort(key=lambda x: x['last_ms'], reverse=True)
                for p in plist:
                    p['first_time'] = self._fmt_bj(p['first_ms'])
                    p['last_time'] = self._fmt_bj(p['last_ms'])
                    del p['first_ms']
                    del p['last_ms']
                b['pages_list'] = plist
                b['pages_count'] = len(plist)
                # 潜在询盘访客标识：访问过产品页 / 联系页等任一命中关键词即视为潜在询盘（OR 语义，见 _is_potential_inquiry）
                b['is_inquiry'] = self._is_potential_inquiry(list(all_paths.keys()))
            # ===== 异常访客标注：多条件组合（支持多选）=====
            # 1) 单访客浏览量畸高：以全体访客 PV 中位数为基准，PV ≥ 中位数×倍数 且 ≥ 绝对下限。
            # 2) 数据中心/云主机/爬虫托管 ISP：命中已知 AS 号或组织名关键词。
            # 仅在样本量足够时启用 PV 规则，避免早期小数据误报。中位数对少数畸高值稳健。
            SUSPECT_FACTOR = 8       # 高于中位数的倍数阈值
            SUSPECT_MIN_PV = 30      # 绝对 PV 下限（低于此不标注，避免误伤正常深度浏览）
            pv_values = sorted(b['pv'] for b in buckets.values())
            suspect_count = 0
            suspect_dc_count = 0
            suspect_highpv_count = 0
            if len(pv_values) >= 5:
                n = len(pv_values)
                median_pv = (pv_values[n // 2] if n % 2 else (pv_values[n // 2 - 1] + pv_values[n // 2]) / 2.0)
                threshold = max(SUSPECT_MIN_PV, median_pv * SUSPECT_FACTOR)
            else:
                threshold = None
            for b in buckets.values():
                reasons = []
                is_highpv = (threshold is not None and b['pv'] >= threshold)
                if is_highpv:
                    reasons.append('单访客浏览量畸高：%d 次，约为全站中位数(%.0f)的 %.1f 倍'
                                   % (b['pv'], median_pv, (b['pv'] / median_pv) if median_pv else 0))
                dc, dc_reason = self.is_data_center_isp(b.get('isp') or '', b.get('asn') or 0)
                if dc:
                    reasons.append(dc_reason)
                if reasons:
                    b['suspicious'] = True
                    if is_highpv and dc:
                        b['suspect_type'] = 'both'
                    elif dc:
                        b['suspect_type'] = 'datacenter'
                    else:
                        b['suspect_type'] = 'high_pv'
                    b['suspect_reason'] = '；'.join(reasons)
                    suspect_count += 1
                    if b['suspect_type'] in ('datacenter', 'both'):
                        suspect_dc_count += 1
                    if b['suspect_type'] in ('high_pv', 'both'):
                        suspect_highpv_count += 1
                else:
                    b['suspicious'] = False
                    b['suspect_type'] = ''
                    b['suspect_reason'] = ''
            # 仅看潜在询盘访客
            if inquiry:
                buckets = {k: b for k, b in buckets.items() if b.get('is_inquiry')}
            # 按最后活跃时间倒序，取前 N 个访客
            result = sorted(buckets.values(), key=lambda x: x['last_time'], reverse=True)[:visitor_limit]
            for b in result:
                b['first_time'] = self._fmt_bj(b['first_time'])
                b['last_time'] = self._fmt_bj(b['last_time'])
                b['duration_text'] = self._fmt_duration(b['duration_total'])
                b['duration_total'] = min(int(b.get('duration_total') or 0), STAY_CAP_SEC)
                b['actions_count'] = b['event_count']
                b['pv'] = b['pv'] + len(b.get('hide_pages', {}))
                b['pages_count'] = b.get('pages_count', len(b.get('pages_list', [])))
                b.pop('pages', None)
                b.pop('event_count', None)
                b.pop('hide_pages', None)
            return {'visitors': result, 'total_visitors': total_visitors, 'inquiry_count': inquiry_count,
                    'suspect_count': suspect_count,
                    'suspect_dc_count': suspect_dc_count,
                    'suspect_highpv_count': suspect_highpv_count}
        except Exception as e:
            self._log('get_visitors ERROR: %s' % e)
            return {'visitors': [], 'total_visitors': 0, 'inquiry_count': 0, 'suspect_count': 0}

    @staticmethod
    def _fmt_duration(sec):
        sec = int(sec or 0)
        if sec < 60:
            return '%d 秒' % sec
        if sec < 3600:
            return '%d 分 %d 秒' % (sec // 60, sec % 60) if sec % 60 else '%d 分' % (sec // 60)
        return '%d 时 %d 分' % (sec // 3600, (sec % 3600) // 60) if (sec % 3600) // 60 else '%d 时' % (sec // 3600)

    def get_recent(self, site, window_minutes=10, limit=500, source=None, refdomain=None):
        """返回指定时间窗口（默认近10分钟）内的最近事件，按时间倒序。source/refdomain 可筛选来源。"""
        try:
            window_minutes = int(window_minutes)
        except (ValueError, TypeError):
            window_minutes = 10
        window_minutes = max(1, min(window_minutes, 1440))
        try:
            limit = int(limit)
        except (ValueError, TypeError):
            limit = 500
        limit = max(1, min(limit, 1000))
        if not site:
            return []
        sites = self._sites_under_root(site)
        if not sites:
            return []
        ph = ','.join('?' * len(sites))
        sp = tuple(sites)
        try:
            now_bj = datetime.now(TZ_BEIJING)
            end_ms = int(now_bj.timestamp() * 1000)
            start_ms = int((now_bj - timedelta(minutes=window_minutes)).timestamp() * 1000)
            conn = self._conn()
            rows = conn.execute(
                "SELECT ts, visitor, path, ref, device, duration, type, country_code, country_name, site, isp, asn FROM visible_events "
                "WHERE site IN (%s) AND type IN ('pageview','pagehide') AND ts>=? AND ts<=? ORDER BY ts DESC LIMIT ?" % ph,
                sp + (start_ms, end_ms, max(limit * 5, 1000))).fetchall()
            online = 0
            try:
                cutoff5 = int((now_bj - timedelta(minutes=5)).timestamp() * 1000)
                orow = conn.execute(
                    "SELECT COUNT(DISTINCT visitor) FROM visible_events WHERE site IN (%s) AND type='pageview' AND ts>=?" % ph,
                    sp + (cutoff5,)).fetchone()
                online = orow[0] or 0
            except Exception:
                pass
            conn.close()
            # 按访客聚合：单日内同一访客只出现一次，只在访客内累加其访问过的不同页面
            buckets = {}
            for r in rows:
                vid = r[1] or '(未知)'
                b = buckets.get(vid)
                if b is None:
                    b = {
                        'visitor': vid, 'site': r[9] or '', 'referer': r[3] or '',
                        'device': r[4] or '桌面', 'cc': r[7] or '', 'country': r[8] or '',
                        'isp': r[10] or '', 'asn': r[11] or 0,
                        'first_ms': r[0], 'last_ms': r[0], 'pv': 0, 'duration_total': 0,
                        'pages': {}, 'hide_pages': {},
                    }
                    buckets[vid] = b
                ts = r[0]
                if ts < b['first_ms']:
                    b['first_ms'] = ts
                if ts > b['last_ms']:
                    b['last_ms'] = ts
                    if r[9]:
                        b['site'] = r[9]
                    if r[4]:
                        b['device'] = r[4]
                    if r[7]:
                        b['cc'] = r[7]
                    if r[8]:
                        b['country'] = r[8]
                    if r[10]:
                        b['isp'] = r[10]
                    if r[11]:
                        b['asn'] = r[11]
                if r[6] == 'pageview':
                    b['pv'] += 1
                    path = _clean_path(r[2])
                    b['pages'][path] = b['pages'].get(path, 0) + 1
                    if path in b['hide_pages']:
                        del b['hide_pages'][path]
                elif r[6] == 'pagehide':
                    b['duration_total'] += min(int(r[5] or 0), STAY_CAP_SEC)
                    path = _clean_path(r[2])
                    if path not in b['pages']:
                        b['hide_pages'][path] = b['hide_pages'].get(path, 0) + 1
            # ===== 按来源类型 / 来源域名筛选 =====
            # 自身域名引荐归并为直接访问
            for b in buckets.values():
                if b.get('referer'):
                    cat, _ = self.classify_source(b['referer'], site)
                    if cat == 'direct':
                        b['referer'] = ''
            if source or refdomain:
                def _match(b):
                    cat, host = self.classify_source(b.get('referer') or '', site)
                    if source and cat != source:
                        return False
                    if refdomain and host != (refdomain or '').lower():
                        return False
                    return True
                buckets = {k: b for k, b in buckets.items() if _match(b)}
            # 实时访客也标注数据中心 ISP / 疑似数据采集
            for b in buckets.values():
                dc, dc_reason = self.is_data_center_isp(b.get('isp') or '', b.get('asn') or 0)
                if dc:
                    b['suspicious'] = True
                    b['suspect_type'] = 'datacenter'
                    b['suspect_reason'] = dc_reason
                else:
                    b['suspicious'] = False
                    b['suspect_type'] = ''
                    b['suspect_reason'] = ''
            out = []
            for b in buckets.values():
                all_pages = dict(b['pages'])
                for path, cnt in b['hide_pages'].items():
                    if path not in all_pages:
                        all_pages[path] = cnt
                plist = sorted(all_pages.items(), key=lambda x: -x[1])
                current_path = _clean_path(plist[0][0]) if plist else '/'
                out.append({
                    'visitor': b['visitor'],
                    'site': b['site'],
                    'referer': b['referer'] or None,
                    'device': b['device'],
                    'cc': b['cc'],
                    'country': b['country'],
                    'isp': b.get('isp') or '',
                    'suspicious': b.get('suspicious') or False,
                    'suspect_reason': b.get('suspect_reason') or '',
                    'first_time': self._fmt_bj(b['first_ms']),
                    'last_time': self._fmt_bj(b['last_ms']),
                    'pv': b['pv'] + len(b['hide_pages']),
                    'pages_count': len(all_pages),
                    'current_path': current_path,
                    'duration_text': self._fmt_duration(b['duration_total']),
                    'duration_total': min(int(b.get('duration_total') or 0), STAY_CAP_SEC),
                })
            out.sort(key=lambda x: x['last_time'], reverse=True)
            return {'rows': out[:limit], 'online': online}
        except Exception as e:
            self._log('get_recent ERROR: %s' % e)
            return {'rows': [], 'online': 0}
# ---------------- 站点部署令牌（防 tracker 盗用 / 抗压）----------------
# 每站点独立令牌：sites.site_key 由「添加站点」时自动生成；老站点可在面板「站点管理」点「重新生成令牌」启用。
# tracker 通过 data-id 随每次上报带回，服务端校验通过才落库，否则 403 拒绝（不触发 GeoIP/落库开销），
# 从根本上消除「脚本被盗用后在高流量陌生站点产生服务器压力」的问题。
# 默认（宽松模式）决策树：
#  - 站点已启用每站点令牌（site_key 非空）：必须携带正确 data-id，否则 403 拒绝（精确防盗用）。
#  - 站点未启用令牌：
#      * 已知站点（已登记 / 已有历史数据）→ 宽松放行，保证现有监控平滑对接、零中断；
#      * 未知（未登记、无数据）站点 → 拒绝（须先在面板「+ 添加站点」登记并获取令牌，从根源挡住陌生盗用）。
#  - 设 SA_REQUIRE_KEY=1（--require-key，「严格模式」，全站重新嵌入带令牌脚本后开启）：
#    所有站点都必须携带正确令牌（站点令牌优先，其次全局兜底令牌），连已知站点被盗用上报也拒绝，彻底锁死。
# 注：令牌写在公开 JS 中，仅能挡住「直接打 endpoint / 陌生域名盗用」这类最常见滥用，并支持随时轮换/吊销；
#     对「完整盗走含令牌的 tracker.js 并原样复用」的针对性攻击无能为力（客户端无法保密），
#     那种情况需配合反向代理层按来源 IP/域名白名单等额外手段。
DEPLOY_KEY = (os.environ.get('SA_DEPLOY_KEY', '') or '').strip()
REQUIRE_KEY = (os.environ.get('SA_REQUIRE_KEY', '0') or '0') == '1'

# ---------------- 自助注册开关（v1.8.6，安全整改）----------------
# 默认 **关闭**：/api/register 直接 403，前端登录页也不显示「注册」页签。
# 关闭状态下的建号途径只有两条：①管理员在面板「用户管理」新建；②启动参数 `--create-admin 用户 密码`。
#
# 为什么默认关：注册即读。v1.5.0 起，库内已有用户后新注册者拿 viewer 角色，而 viewer 能读
# /api/stats、/api/visitors、/api/admin/blocked、/api/admin/settings —— 也就是**全部访客明细与地域数据**。
# 对公网可达的自托管实例，这等于「任何人填个用户名密码就能看你的全站流量」。
#
# 开启后（SA_ALLOW_REGISTER=1）：
#   - 库内**无**用户时的首个注册者仍按 v1.5.0 约定成为 admin 并直接登录（引导用）；
#   - 一旦已有用户，新注册一律建为 viewer + status='disabled'（**待审**），不种会话、不能登录，
#     须管理员在「用户管理」里启用（action=status, status=active）后才能进。
# 注意：开启前请先用 --create-admin 建好管理员，否则首个注册者会直接成为管理员。
ALLOW_REGISTER = (os.environ.get('SA_ALLOW_REGISTER', '0') or '0') == '1'


# 登录/注册页（v1.5.0）：自包含单页，双 Tab 切换；已登录访问自动跳回看板
_LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>登录 · 站点流量统计</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%234a9d9a'/%3E%3Ctext x='16' y='21' font-family='sans-serif' font-size='13' font-weight='700' fill='white' text-anchor='middle'%3ESA%3C/text%3E%3C/svg%3E">
<script nonce="__CSP_NONCE__">try{document.documentElement.setAttribute('data-theme',localStorage.getItem('sa_theme')==='dark'?'dark':'light');}catch(e){document.documentElement.setAttribute('data-theme','dark');}</script>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         font-family:"Segoe UI Variable","Segoe UI",-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
         background:#faf8f5; color:#2b2a27; position:relative; }
  :root[data-theme="dark"] body { background:#030712; color:#f3f4f6; color-scheme:dark; }
  .card { position:relative; z-index:1; width:372px; max-width:92vw;
          background:#ffffff; border:1px solid #e8e2d9; border-radius:16px;
          padding:32px; backdrop-filter:blur(20px); -webkit-backdrop-filter:blur(20px);
          box-shadow:0 4px 12px rgba(40,32,20,.03), 0 12px 28px rgba(40,32,20,.05); }
  :root[data-theme="dark"] .card { background:#111827; border-color:#1f2937; border-radius:12px;
          box-shadow:0 1px 3px rgba(0,0,0,.40), 0 4px 12px rgba(0,0,0,.30); }
  .lang { position:absolute; top:14px; right:14px; padding:3px 10px; border:1px solid #dcd4c8;
          background:#fff; border-radius:8px; cursor:pointer; font-size:12px; color:#6b6862; }
  .lang:hover { border-color:#4a9d9a; color:#4a9d9a; }
  :root[data-theme="dark"] .lang { background:transparent;border-color:#374151;color:#9ca3af }
  :root[data-theme="dark"] .lang:hover{border-color:#60a5fa;color:#60a5fa}
  h1 { font-size:22px; margin:0 0 4px; color:#2b2a27; font-weight:700; }
  .sub { font-size:12.5px; color:#6b6862; margin-bottom:18px; }
  .tabs { display:flex; gap:4px; margin-bottom:16px; background:#f5f2ec;
          border:1px solid #e8e2d9; border-radius:12px; padding:4px; }
  .tabs button { flex:1; padding:7px 0; border:0; background:transparent; border-radius:2px;
                 cursor:pointer; font-size:14px; color:#6b6862; font-family:inherit; }
  .tabs button.on { background:#ffffff; color:#4a9d9a; font-weight:600; box-shadow:0 2px 8px rgba(40,32,20,.08); }
  label { display:block; font-size:12px; margin:12px 0 5px; color:#6b6862; letter-spacing:.04em; }
  input { width:100%; padding:9px 10px; border:1px solid #dcd4c8; border-radius:10px; font-size:14px;
          background:#fff; color:#2b2a27; font-family:inherit; outline:none; color-scheme:light; }
  input:focus { border-color:#4a9d9a; box-shadow:0 0 0 3px rgba(74,157,154,.18); }
  .btn { width:100%; margin-top:16px; padding:10px 0; border:1px solid #4a9d9a; border-radius:12px;
         background:#4a9d9a; color:#fff; font-size:14px; font-weight:600; cursor:pointer; font-family:inherit;
         box-shadow:0 6px 16px rgba(74,157,154,.25); transition:background 150ms ease-out,transform 150ms ease-out; }
  .btn:hover { background:#3d8785; transform:translateY(-2px); }
  .btn:active { transform:scale(.97); box-shadow:none; }
  .btn:disabled { opacity:.6; cursor:default; transform:none; }
  .msg { min-height:18px; margin-top:10px; font-size:13px; color:#c17767; text-align:center; }
  .hint { font-size:12px; color:#8a8886; margin-top:14px; line-height:1.6; }
  :root[data-theme="dark"] h1{color:#f3f4f6} :root[data-theme="dark"] label{color:#9ca3af}
  :root[data-theme="dark"] .sub,:root[data-theme="dark"] .hint{color:#a19f9d}
  :root[data-theme="dark"] .tabs{background:#1f2937;border-color:#1f2937} :root[data-theme="dark"] .tabs button.on{background:#374151;color:#60a5fa;box-shadow:none}
  :root[data-theme="dark"] .tabs button{color:#a19f9d}
  :root[data-theme="dark"] input{background:#1f2937;border-color:#374151;color:#f3f4f6;color-scheme:dark;border-radius:8px}
  :root[data-theme="dark"] input:focus{box-shadow:0 0 0 3px rgba(59,130,246,.22);border-color:#60a5fa}
  :root[data-theme="dark"] .btn{background:#2563eb;border-color:#2563eb;border-radius:8px;box-shadow:0 2px 6px rgba(37,99,235,.30)}
  :root[data-theme="dark"] .btn:hover{background:#1d4ed8}
  :root[data-theme="dark"] .msg{color:#f87171}
  :focus-visible{outline:2px solid #4a9d9a;outline-offset:2px}
  :root[data-theme="dark"] :focus-visible{outline-color:#60a5fa}
</style>
</head>
<body>
<div class="card">
  <button id="langToggle" class="lang" type="button" title="Language">EN</button>
  <button id="themeToggle" class="lang" type="button" title="Theme" style="right:56px">☾</button>
  <h1 data-i18n="站点流量统计">站点流量统计</h1>
  <div class="sub" data-i18n="请登录后访问分析看板">请登录后访问分析看板</div>
  <div class="tabs" id="tabs">
    <button id="tab-login" class="on" type="button" data-i18n="登录">登录</button>
    <button id="tab-reg" type="button" data-i18n="注册">注册</button>
  </div>
  <form id="f">
    <label for="u" data-i18n="用户名">用户名</label>
    <input id="u" autocomplete="username" maxlength="32" required>
    <label for="p" data-i18n="密码">密码</label>
    <input id="p" type="password" autocomplete="current-password" minlength="6" required>
    <label for="p2" id="lbl-p2" style="display:none" data-i18n="确认密码">确认密码</label>
    <input id="p2" type="password" autocomplete="new-password" style="display:none">
    <button class="btn" id="go" type="submit">登录</button>
  </form>
  <div class="msg" id="msg"></div>
  <div class="hint"><span id="hint-reg" data-i18n="自助注册需管理员审核启用后才能登录。">自助注册需管理员审核启用后才能登录。</span><span id="hint-closed" style="display:none" data-i18n="自助注册已关闭，请联系管理员开通账号。">自助注册已关闭，请联系管理员开通账号。</span><br><span data-i18n="登录会话有效期 7 天，退出登录后立即失效。">登录会话有效期 7 天，退出登录后立即失效。</span></div>
</div>
<script nonce="__CSP_NONCE__">
var mode='login';
/* 服务端注入（v1.8.6）：reg = 是否开放自助注册（SA_ALLOW_REGISTER）。下面这行会被整体替换。 */
var SA_CONF={"reg":true};
/* 登录页 i18n（v1.6.1）：与看板共享 sa_lang 偏好（zh 为键，en 查字典） */
var LANG=(function(){ var l=localStorage.getItem('sa_lang'); return (l==='en')?'en':'zh'; })();
var I18N_EN={
'站点流量统计':'Website Analytics',
'请登录后访问分析看板':'Sign in to access the analytics dashboard',
'登录':'Sign in',
'注册':'Register',
'注册并进入':'Register & enter',
'用户名':'Username',
'密码':'Password',
'确认密码':'Confirm password',
'首个注册的用户自动成为管理员；其余用户为只查看板。':'The first registered user automatically becomes an admin; other users get read-only access to the dashboard.',
'自助注册需管理员审核启用后才能登录。':'Self-service sign-ups need admin approval before they can sign in.',
'自助注册已关闭，请联系管理员开通账号。':'Self-service registration is disabled. Please ask an administrator to create an account for you.',
'注册成功，等待管理员审核启用后即可登录。':'Registration submitted. You can sign in once an administrator enables the account.',
'登录会话有效期 7 天，退出登录后立即失效。':'Sessions last 7 days and are invalidated immediately after logout.',
'请输入用户名与密码':'Please enter username and password',
'密码至少 6 位':'Password must be at least 6 characters',
'两次输入的密码不一致':'Passwords do not match',
'网络错误，请重试':'Network error, please try again',
'登录 · 站点流量统计':'Sign in · Website Analytics'
};
var ERR_EN={
'用户名或密码错误':'Incorrect username or password',
'尝试过于频繁，请稍后再试':'Too many attempts, please try again later',
'用户名不合法（2-32 位字母/数字/下划线/连字符/中文）':'Invalid username (2-32 chars: letters/digits/underscore/hyphen/CJK)',
'用户名已存在':'Username already exists',
'自助注册已关闭，请联系管理员开通账号。':'Self-service registration is disabled. Please ask an administrator to create an account for you.'
};
function t(k){ return (LANG==='en' && I18N_EN[k]!=null) ? I18N_EN[k] : k; }
function te(s){ if(LANG!=='en'||s==null) return s; return (ERR_EN[s]!=null)?ERR_EN[s]:s; }
function setMsg(s, ok){
  var m=document.getElementById('msg');
  m.style.color = ok ? '#38bdf8' : '#f87171';
  m.textContent = (s==null) ? '' : s;
}
function applyLoginI18n(){
  document.title = t('登录 · 站点流量统计');
  var nodes=document.querySelectorAll('[data-i18n]');
  for(var i=0;i<nodes.length;i++){ nodes[i].textContent=t(nodes[i].getAttribute('data-i18n')); }
  document.getElementById('go').textContent = (mode==='login') ? t('登录') : t('注册并进入');
  document.getElementById('langToggle').textContent = (LANG==='en') ? '中' : 'EN';
}
document.getElementById('langToggle').onclick=function(){
  LANG = (LANG==='en') ? 'zh' : 'en';
  localStorage.setItem('sa_lang', LANG);
  applyLoginI18n();
};
var themeBtn = document.getElementById('themeToggle');
function syncThemeBtn(){ themeBtn.textContent = (document.documentElement.getAttribute('data-theme')==='light') ? '☀' : '☾'; }
syncThemeBtn();
themeBtn.onclick=function(){
  var next = (document.documentElement.getAttribute('data-theme')==='light') ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  try{ localStorage.setItem('sa_theme', next); }catch(e){}
  syncThemeBtn();
};
function setMode(m){
  if(m==='reg' && !SA_CONF.reg) m='login';   /* 注册已关闭时不允许切到注册页签 */
  mode=m;
  document.getElementById('tab-login').className = m==='login' ? 'on' : '';
  document.getElementById('tab-reg').className = m==='reg' ? 'on' : '';
  document.getElementById('go').textContent = m==='login' ? t('登录') : t('注册并进入');
  setMsg('');
  document.getElementById('p').setAttribute('autocomplete', m==='login'?'current-password':'new-password');
  var show = (m==='reg');
  document.getElementById('p2').style.display = show ? '' : 'none';
  document.getElementById('lbl-p2').style.display = show ? '' : 'none';
  document.getElementById('p2').required = show;
}
/* v1.8.6：按服务端下发的 SA_CONF 决定是否暴露「注册」入口 */
function applyRegAvailability(){
  if(SA_CONF.reg){ return; }
  var tabs=document.getElementById('tabs');
  if(tabs){ tabs.style.display='none'; }
  document.getElementById('hint-reg').style.display='none';
  document.getElementById('hint-closed').style.display='';
  setMode('login');
}
document.getElementById('tab-login').onclick=function(){ setMode('login'); };
document.getElementById('tab-reg').onclick=function(){ setMode('reg'); };
document.getElementById('f').onsubmit=function(e){
  e.preventDefault();
  var u=document.getElementById('u').value.trim(), p=document.getElementById('p').value;
  var go=document.getElementById('go');
  if(!u||!p){ setMsg(t('请输入用户名与密码')); return; }
  if(p.length<6){ setMsg(t('密码至少 6 位')); return; }
  if(mode==='reg' && p!==document.getElementById('p2').value){ setMsg(t('两次输入的密码不一致')); return; }
  go.disabled=true; setMsg('');
  fetch('/api/'+(mode==='login'?'login':'register'),{
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({username:u, password:p})
  }).then(function(r){ return r.text().then(function(raw){
      var j=null; try{ j=JSON.parse(raw); }catch(e){}
      return {code:r.status, j:j};
    }); })
    .then(function(res){
      /* v1.8.6 待审注册：200 但没有会话，不能跳转，回到登录页签给出提示 */
      if(res.code===200 && res.j && res.j.pending){
        setMode('login');
        setMsg(t('注册成功，等待管理员审核启用后即可登录。'), true);
        document.getElementById('p').value='';
        document.getElementById('p2').value='';
        go.disabled=false;
        return;
      }
      if(res.code===200){ location.replace('/'); return; }
      setMsg((res.j&&res.j.error)?te(res.j.error):((LANG==='en')?('Failed ('+res.code+')'):('失败 ('+res.code+')')));
      go.disabled=false;
    })
    .catch(function(){ setMsg(t('网络错误，请重试')); go.disabled=false; });
};
applyLoginI18n();
applyRegAvailability();
// 已登录则直接进入看板（登录态由服务端注入 SA_CONF.authed，避免未登录时 /api/me 401 控制台噪音）
if(SA_CONF.authed) location.replace('/');
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    # P1-O7：HTTP/1.1 启用 keep-alive（所有响应均带 Content-Length，208/304/204 亦已处理）。
    # 需配合 nginx `proxy_http_version 1.1; proxy_set_header Connection "";` 才能复用上游连接。
    protocol_version = 'HTTP/1.1'

    def setup(self):
        super().setup()
        # 关闭 Nagle：头/体分两次 sendall 时，小响应（埋点回执几十字节）避免 ~40ms delayed ACK
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass

    def handle_one_request(self):
        # v1.9.7：每个请求结束（含异常）兜底关闭本线程遗留的 SQLite 连接，
        # 避免异常路径未提交事务一直持有写锁（直到循环 GC）导致埋点写入静默失败。
        try:
            return BaseHTTPRequestHandler.handle_one_request(self)
        except (BrokenPipeError, ConnectionResetError):
            # 客户端提前断开（含健康探针）属正常现象，静默收尾，避免堆栈刷屏 app.log
            self.close_connection = True
        finally:
            _close_tracked_db_conns()

    engine = None
    deploy_key = ''      # 运行时由 main() 设为环境变量 SA_DEPLOY_KEY 的值（全局兜底令牌）
    require_key = False  # 运行时由 main() 设为环境变量 SA_REQUIRE_KEY == '1'（严格模式）
    www_root = None
    # 可信代理集合 (exact:set, nets:list, configured:bool)；运行时由 main() 按 SA_TRUSTED_PROXIES 设定
    trusted_proxies = (set(_LOOPBACK_IPS), [], False)
    _untrusted_proxy_warned = set()   # 已告警过的非可信对端，避免刷屏

    def _accepts_gzip(self):
        """v1.7.1：客户端是否接受 gzip（HEAD 请求不压缩，避免 Content-Length 语义混乱）。"""
        if getattr(self, '_head_mode', False):
            return False
        return 'gzip' in (self.headers.get('Accept-Encoding', '') or '').lower()

    @staticmethod
    def _compressible(content_type):
        ct = (content_type or '').split(';')[0].strip().lower()
        return ct.startswith('text/') or ct in ('application/javascript', 'application/json',
                                                'application/x-javascript', 'image/svg+xml')

    def _send_json(self, obj, code=200, cors=None):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        gz = False
        # v1.7.1：大 JSON（stats 等几十 KB）gzip 传输，看板流量降 70%+
        if len(data) >= GZIP_MIN_SIZE and self._accepts_gzip():
            data = gzip.compress(data, 6); gz = True
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        if gz:
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
        # P0-F：仅公开上报端点 /api/event 需要跨域（浏览器埋点从任意站点回传）；
        #       其余查询接口默认不返回 Access-Control-Allow-Origin，避免任意第三方网页跨域读取统计/访客数据（隐私友好）
        if cors:
            self.send_header('Access-Control-Allow-Origin', cors)
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()
        if not getattr(self, '_head_mode', False):
            self.wfile.write(data)

    def _send_html(self, html, code=200):
        # v1.11.7：登录页内联脚本带 nonce="__CSP_NONCE__"，与 CSP script-src nonce 对应
        html = html.replace('__CSP_NONCE__', self._csp_nonce())
        data = html.encode('utf-8')
        gz = False
        if len(data) >= GZIP_MIN_SIZE and self._accepts_gzip():
            data = gzip.compress(data, 6); gz = True
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        if gz:
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Vary', 'Accept-Encoding')
        self.end_headers()
        if not getattr(self, '_head_mode', False):
            self.wfile.write(data)

    def _send_csv(self, filename, text):
        """发送 CSV 下载：UTF-8 BOM（Excel 直接识别中文）+ no-store + 附件文件名。"""
        data = ('\ufeff' + (text or '')).encode('utf-8')
        safe_fn = ''.join(ch for ch in (filename or 'export.csv')
                          if ch.isalnum() or ch in '._-')
        if not safe_fn:
            safe_fn = 'export.csv'
        self.send_response(200)
        self.send_header('Content-Type', 'text/csv; charset=utf-8')
        self.send_header('Content-Disposition', 'attachment; filename="%s"' % safe_fn)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if not getattr(self, '_head_mode', False):
            self.wfile.write(data)

    def _send_file(self, path, content_type, cache_seconds=3600, replace_ver=False):
        try:
            try:
                st = os.stat(path)
            except OSError:
                self.send_error(404); return
            mtime = int(st.st_mtime)
            size = st.st_size
            key = (path, size, mtime)
            data = _file_cache.get(key)
            if data is None:
                with open(path, 'rb') as f:
                    data = f.read()
                if len(_file_cache) < 64:   # P0-B：最多缓存 64 个静态文件，控制内存占用
                    _file_cache[key] = data
            # v1.6.0：__VER__ 占位符替换（index.html 注入版本号，配合 ?v= 精确破静态缓存）；
            # v1.11.7：HTML 壳额外注入每次随机 CSP nonce（内联脚本 nonce="__CSP_NONCE__"）
            is_html = content_type.startswith('text/html')
            if replace_ver:
                data = data.decode('utf-8').replace('__VER__', VERSION)
                if is_html:
                    data = data.replace('__CSP_NONCE__', self._csp_nonce()).encode('utf-8')
                else:
                    data = data.encode('utf-8')
            etag = ('"%s-%d-%d"' % (VERSION, size, mtime)) if replace_ver else ('"%d-%d"' % (size, mtime))
            # v1.7.1：静态资源 gzip（echarts.min.js 1MB → ~300KB），压缩结果按 (path,mtime,ver) 缓存只压一次；
            # gzip 响应 ETag 追加 -g 变体，与 identity 响应区分，避免 304 协商返回错误编码的缓存
            # v1.11.7：HTML 壳含每次随机 nonce，不走 gzip 缓存（否则缓存体携带旧 nonce 会被 CSP 拦截）
            if not (replace_ver and is_html) and self._accepts_gzip() and len(data) >= GZIP_MIN_SIZE and self._compressible(content_type):
                gkey = (path, size, mtime, VERSION if replace_ver else '')
                gdata = _gzip_cache.get(gkey)
                if gdata is None:
                    gdata = gzip.compress(data, 6)
                    if len(_gzip_cache) < 64:
                        _gzip_cache[gkey] = gdata
                data = gdata
                etag = etag[:-1] + '-g"'
            # v1.11.4：带 ?v=VERSION 的静态资源发 1 年 immutable（发版即换 URL）；
            # 其余静态仍按 cache_seconds，单一权威 Cache-Control 由应用输出，反代不再追加
            cache_hdr = ('public, max-age=31536000, immutable'
                         if 'v=' in urlparse(self.path).query
                         else 'public, max-age=%d' % cache_seconds)
            head = getattr(self, '_head_mode', False)
            inm = self.headers.get('If-None-Match', '')
            # v1.11.7：HTML 壳不做 304（每次随机 nonce，304 复用旧壳会导致内联脚本被新 CSP 拦截）
            if inm and inm == etag and not (replace_ver and is_html):
                self.send_response(304)
                self.send_header('ETag', etag)
                self.send_header('Cache-Control', cache_hdr)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', cache_hdr)
            self.send_header('ETag', etag)
            if etag.endswith('-g"'):
                self.send_header('Content-Encoding', 'gzip')
                self.send_header('Vary', 'Accept-Encoding')
            self.end_headers()
            if not head:
                self.wfile.write(data)
        except Exception:
            self.send_error(404)

    # ---------------- 登录鉴权（v1.5.0：会话 cookie 取代共享 ?token=） ----------------
    def _read_cookie(self, name):
        c = self.headers.get('Cookie', '')
        for part in c.split(';'):
            part = part.strip()
            if part.startswith(name + '='):
                return part[len(name) + 1:].strip('"')
        return ''

    def _current_user(self):
        """从会话 cookie 解析当前登录用户；未登录/过期/停用返回 None。"""
        sid = self._read_cookie('sid')
        return self.engine.get_session(sid) if sid else None

    def _auth(self, require_admin=False):
        """API 守卫：未登录回 401，权限不足回 403；通过则返回用户 dict（调用方直接 return）。"""
        user = self._current_user()
        if not user:
            self._send_json({'status': False, 'error': '未登录'}, 401)
            return None
        if require_admin and user.get('role') != 'admin':
            self._send_json({'status': False, 'error': '需要管理员权限'}, 403)
            return None
        return user

    def _auth_page(self):
        """页面守卫：未登录 302 跳转 /login；已登录返回用户 dict。"""
        user = self._current_user()
        if not user:
            self.send_response(302)
            self.send_header('Location', '/login')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return None
        return user

    def _set_session_cookie(self, sid):
        self.send_header('Set-Cookie', 'sid=%s; HttpOnly; Path=/; Max-Age=%d; SameSite=Lax%s'
                         % (sid, SESSION_TTL_DAYS * 86400, self._secure_cookie_suffix()))

    def _auth_rate_ok(self):
        """登录/注册限流：每 IP 每 5 分钟最多 10 次，防暴力枚举。"""
        ip = self.client_ip()
        now = time.time()
        ent = _AUTH_RATE.get(ip)
        if ent is None or now - ent[1] > _AUTH_RATE_WINDOW:
            _AUTH_RATE[ip] = [1, now]
            if len(_AUTH_RATE) > 10000:
                _AUTH_RATE.clear()
            return True
        ent[0] += 1
        return ent[0] <= _AUTH_RATE_LIMIT

    def _deploy_ok(self, ev):
        """站点部署令牌校验（防 tracker 盗用 / 抗压）。
        每站点独立令牌（sites.site_key），tracker 通过 data-id 随事件带回；兼容全局兜底令牌。
        - 站点已启用每站点令牌（site_key 非空）：必须携带正确 data-id，否则 403 拒绝（精确防盗用）。
        - 站点未启用令牌：
            * 已知站点（已登记 / 已有历史数据）→ 宽松放行，保证现有监控平滑对接、零中断；
            * 未知（未登记、无数据）站点 → 拒绝（须先在面板「+ 添加站点」登记并获取令牌，挡住陌生盗用）。
        - 严格模式（--require-key / SA_REQUIRE_KEY=1）：所有站点都必须携带正确令牌（站点令牌优先，其次全局兜底）。

        P0-8：site 先做域名格式归一化，拒绝 <script> 之类的任意字符串入库；
        宽松模式（已知站点无令牌放行）是刻意保留的兼容策略——生产站点当前用无 data-id 的
        loader 嵌入，改成强制令牌会让全部旧嵌入 403、数据中断，须先逐站更新嵌入代码。"""
        _site = StatEngine._normalize_site(ev.get('site'))
        if not _site or len(_site) > 253:
            return False
        _id = (ev.get('id') or ev.get('key') or self.headers.get('X-Site-Key', '') or '').strip()
        # P0-5：hmac.compare_digest 对含非 ASCII 的 str 会抛 TypeError（远程可触发 500）。
        # 统一用 UTF-8 bytes 比较；非字符串令牌直接判失败。
        _idb = _id.encode('utf-8') if isinstance(_id, str) else b''
        _sk = self.engine.get_site_key(_site)
        if _sk:
            return bool(_idb) and hmac.compare_digest(_idb, _sk.encode('utf-8'))
        if Handler.require_key:
            return bool(Handler.deploy_key) and bool(_idb) and hmac.compare_digest(_idb, Handler.deploy_key.encode('utf-8'))
        if self.engine.site_known(_site):
            return True
        if Handler.deploy_key:
            return bool(_idb) and hmac.compare_digest(_idb, Handler.deploy_key.encode('utf-8'))
        return False

    def _warn_untrusted_proxy(self, peer):
        """对端不在可信代理列表却带了转发头：忽略之，并提示正确配置（避免统计/限流被伪造）。"""
        seen = Handler._untrusted_proxy_warned
        if peer in seen or len(seen) >= 50:
            return
        seen.add(peer)
        sys.stderr.write(
            '[warn] 收到来自 %s 的转发头，但该对端不在可信代理列表中，已忽略（改用对端 IP）。'
            '若你的反向代理在别的机器上，请设置环境变量 %s=<反代IP或CIDR>。\n'
            % (peer, TRUSTED_PROXY_ENV))

    def client_ip(self):
        """真实访客 IP（安全规则见文件头「可信反向代理」说明）。

        ① 只有 TCP 对端在可信代理列表内，才采信 X-Forwarded-For / X-Real-IP；否则一律用对端 IP
           —— 客户端可自行伪造该头，不能让它影响统计、屏蔽判定与登录限流。
        ② 采信时取 X-Forwarded-For 的**最右一跳**：反代（$proxy_add_x_forwarded_for）追加在
           末尾的那一段才是真实客户端 IP；最左那段是客户端自己塞进去的。
        """
        peer = self.client_address[0]
        exact, nets, _configured = Handler.trusted_proxies
        if not _ip_in_trusted(peer, exact, nets):
            if self.headers.get('X-Forwarded-For') or self.headers.get('X-Real-IP'):
                self._warn_untrusted_proxy(peer)
            return peer
        xff = self.headers.get('X-Forwarded-For', '')
        if xff:
            parts = [p.strip() for p in xff.split(',') if p.strip()]
            if parts:
                return parts[-1]     # 最右 = 反代追加的真实客户端 IP
        xri = self.headers.get('X-Real-IP', '').strip()
        if xri:
            return xri
        return peer

    def _csp_nonce(self):
        """每个响应生成一次 CSP nonce（仅 HTML 壳与登录页需要）。"""
        if not getattr(self, '_nonce_val', ''):
            self._nonce_val = secrets.token_urlsafe(16)
        return self._nonce_val

    def end_headers(self):
        # 所有响应出口的唯一收口点：只追加头，勿改已有头、勿写 wfile、勿调 send_response。
        nonce = getattr(self, '_nonce_val', '')
        for _k, _v in _SECURITY_HEADERS:
            if _k == 'Content-Security-Policy':
                # HTML 壳/登录页用 nonce；其余响应无内联脚本，直接 script-src 'self'
                _v = _CSP_TEMPLATE % (("'self' 'nonce-%s'" % nonce) if nonce else "'self'")
            self.send_header(_k, _v)
        return super().end_headers()

    def _external_scheme(self):
        force = os.environ.get(SECURE_COOKIE_ENV, '')
        if force == '1': return 'https'
        if force == '0': return 'http'
        peer = self.client_address[0]
        exact, nets, _ = Handler.trusted_proxies
        if _ip_in_trusted(peer, exact, nets):
            xfp = (self.headers.get('X-Forwarded-Proto', '') or '').split(',')[0].strip().lower()
            if xfp in ('https', 'http'): return xfp
        return 'http'

    def _secure_cookie_suffix(self):
        return '; Secure' if self._external_scheme() == 'https' else ''

    _CSRF_EXEMPT = ('/api/event', '/api/login', '/api/register', '/api/logout')

    def _csrf_ok(self, path):
        p = path.rstrip('/') or '/'
        if p in self._CSRF_EXEMPT: return True
        strict = (os.environ.get(CSRF_STRICT_ENV, '') == '1')
        host = (self.headers.get('Host', '') or '').split(':')[0].lower()
        origin = self.headers.get('Origin', '')
        referer = self.headers.get('Referer', '')
        sfs = (self.headers.get('Sec-Fetch-Site', '') or '').lower()
        if sfs == 'cross-site':
            self._send_json({'status': False, 'error': '跨站请求被拒绝'}, 403); return False
        if sfs == 'same-origin':
            # 现代浏览器对同源请求打此标记（脚本无法伪造），即使反代改写了 Host 头也可安全放行
            return True
        candidate = ''
        if origin and origin != 'null': candidate = origin
        elif referer: candidate = referer
        if not candidate:
            if strict:
                self._send_json({'status': False, 'error': '缺少来源校验头'}, 403); return False
            return True
        ch = (urlparse(candidate).hostname or '').lower()
        if not host or not ch or ch != host:
            self._send_json({'status': False, 'error': '来源校验失败'}, 403); return False
        return True

    def _fresh_rate_ok(self):
        """fresh=1 强制重算限流：每 IP 每窗口最多 3 次；超限返回 False 让请求降级走缓存（不报 429）。"""
        ip = self.client_ip()
        now = time.time()
        ent = _FRESH_RATE.get(ip)
        if ent is None or now - ent[1] > _FRESH_RATE_WINDOW:
            _FRESH_RATE[ip] = [1, now]
            if len(_FRESH_RATE) > 10000:
                _FRESH_RATE.clear()
            return True
        ent[0] += 1
        return ent[0] <= _FRESH_RATE_LIMIT

    def _event_rate_ok(self):
        ip = self.client_ip()
        now = time.time()
        with _EVENT_RATE_LOCK:
            ent = _EVENT_RATE.get(ip)
            if ent is None or now - ent[1] > _EVENT_RATE_WINDOW:
                _EVENT_RATE[ip] = [1, now]
                if len(_EVENT_RATE) > _EVENT_RATE_MAX:
                    _EVENT_RATE.clear()
                return True
            ent[0] += 1
            return ent[0] <= _EVENT_RATE_LIMIT

    def do_OPTIONS(self):
        # P0-F：仅公开上报端点 /api/event 需要跨域预检放行；其余路径不返回 ACAO，避免数据被第三方网页跨域读取
        path = (getattr(self, 'path', '') or '')
        if path == '/api/event':
            self.send_response(204)
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            self.end_headers()
        else:
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if not self._csrf_ok(path): return
        if path in ('/api/site', '/api/site/'):
            # 删除站点（含全部数据）属破坏性管理操作：仅管理员
            if not self._auth(require_admin=True):
                return
            site = query.get('site', [''])[0]
            ok = self.engine.remove_site(site)
            self._send_json({'status': ok})
            return
        self.send_error(405)

    def do_HEAD(self):
        """复用 GET 路由，仅返回响应头（HEAD 用于健康检查 / 监控）。"""
        self._head_mode = True
        try:
            self.do_GET()
        finally:
            self._head_mode = False

    def send_error(self, code, message=None, explain=None):
        # HEAD 模式下不返回消息体，只发状态行与头
        if getattr(self, '_head_mode', False):
            try:
                self.send_response(code, message)
                self.send_header('Content-Length', '0')
                self.end_headers()
            except Exception:
                pass
            return
        return super().send_error(code, message, explain)

    def do_GET(self):
        # P0-4：do_HEAD 会先置 _head_mode=True，这里绝不能再重置为 False，
        # 否则 HEAD 仍写完整 body（违反 RFC 9110，探针还会触发 /api/event 写事件）。
        self._head_mode = getattr(self, '_head_mode', False)
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == '/tracker.js':
            f = os.path.join(self.www_root, 'tracker.js')
            # 版本化：ETag 纳入 VERSION（同 URL 也会随版本失效）；缓存从 1h 降到 10min，
            # 面板生成的嵌入代码还会带 ?v=<VERSION>（立即失效）。
            self._send_file(f, 'application/javascript; charset=utf-8',
                            cache_seconds=600, replace_ver=True)
            return

        if path == '/api/event':
            if not self._event_rate_ok():
                self._send_json({'status': False, 'error': '上报过于频繁，请稍后再试'}, 429, cors='*')
                return
            # GET 兜底（Image beacon）：参数在 query 中
            ev = {
                'site': query.get('site', [''])[0],
                'visitor': query.get('visitor', [''])[0],
                'session': query.get('session', [''])[0],
                'type': query.get('type', ['pageview'])[0],
                'path': query.get('path', ['/'])[0],
                'ref': query.get('ref', [''])[0],
                'lang': query.get('lang', [''])[0],
                'screen': query.get('screen', [''])[0],
                'duration': query.get('duration', ['0'])[0],
                'id': query.get('id', [''])[0],
                'key': query.get('key', [''])[0],
                'ua': self.headers.get('User-Agent', ''),
                'ip': self.client_ip(),
            }
            if not self._deploy_ok(ev):
                self._send_json({'status': False, 'error': '站点部署令牌校验失败'}, 403, cors='*')
                return
            ok = self.engine.add_event(ev)
            self._send_json({'status': ok}, 200 if ok else 400, cors='*')
            return

        if path in ('/api/sites', '/api/sites/'):
            if not self._auth(): return
            try:
                sites = self.engine.get_sites()
                self._send_json({'status': True, 'sites': sites})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/site', '/api/site/'):
            user = self._auth()
            if not user: return
            try:
                sites = self.engine.list_sites()
                if user.get('role') != 'admin':
                    # P0-7：viewer 只读看板，不应拿到部署令牌（原来会随站点列表一起下发）
                    sites = [dict(s, site_key='') for s in sites]
                self._send_json({'status': True, 'sites': sites})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/months', '/api/months/'):
            if not self._auth(): return
            site = query.get('site', [''])[0]
            try:
                months = self.engine.get_months(site)
                self._send_json({'status': True, 'data': months})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/sites/overview', '/api/sites/overview/'):
            if not self._auth(): return
            days = query.get('days', ['30'])[0]
            range_str = query.get('range', [''])[0]
            try:
                data = self.engine.get_sites_overview(days=days, range_str=range_str or None)
                self._send_json({'status': True, 'data': data})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/stats', '/api/stats/'):
            if not self._auth(): return
            site = query.get('site', [''])[0]
            days = query.get('days', ['30'])[0]
            range_str = query.get('range', [''])[0]
            try:
                fresh = query.get('fresh', [''])[0] == '1' and self._fresh_rate_ok()
                result = self.engine.get_stats(site, days, range_str=range_str or None,
                                              bypass_cache=fresh)
                if isinstance(result, dict) and 'error' in result:
                    self._send_json({'status': False, 'msg': result['error']}, 400)
                else:
                    self._send_json({'status': True, 'data': result})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/recent', '/api/recent/'):
            if not self._auth(): return
            site = query.get('site', [''])[0]
            window = query.get('window', ['10'])[0]
            limit = query.get('limit', ['500'])[0]
            source = query.get('source', [''])[0]
            refdomain = query.get('refdomain', [''])[0]
            try:
                recs = self.engine.get_recent(site, window_minutes=window, limit=limit,
                                              source=source or None, refdomain=refdomain or None)
                recs = recs if isinstance(recs, dict) else {'rows': recs, 'online': 0}
                self._send_json({'status': True, 'data': recs.get('rows', []), 'online': recs.get('online', 0)})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/admin/settings', '/api/admin/settings/'):
            if not self._auth(): return
            try:
                days = self.engine.get_retention_days()
                tz = self.engine.get_timezone_offset()
                lp = self.engine.get_lead_patterns()
                self._send_json({'status': True, 'retention_days': days,
                                 'timezone_offset': tz, 'lead_patterns': lp,
                                 'export_enabled': self.engine.get_export_enabled()})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/visitors', '/api/visitors/'):
            if not self._auth(): return
            site = query.get('site', [''])[0]
            days = query.get('days', ['30'])[0]
            range_str = query.get('range', [''])[0]
            source = query.get('source', [''])[0]
            refdomain = query.get('refdomain', [''])[0]
            inquiry = query.get('inquiry', [''])[0]
            try:
                recs = self.engine.get_visitors(site, days, range_str=range_str or None,
                                                source=source or None, refdomain=refdomain or None,
                                                inquiry=(inquiry in ('1', 'true', 'True')))
                self._send_json({'status': True, 'data': recs.get('visitors', []),
                                 'total_visitors': recs.get('total_visitors', 0),
                                 'inquiry_count': recs.get('inquiry_count', 0),
                                 'suspect_count': recs.get('suspect_count', 0),
                                 'suspect_dc_count': recs.get('suspect_dc_count', 0),
                                 'suspect_highpv_count': recs.get('suspect_highpv_count', 0)})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/api/export', '/api/export.csv', '/api/export/'):
            # 合规：CSV 导出默认关闭（meta.export_enabled=0）；仅管理员可调用，需先在「数据合规」开启
            user = self._auth(require_admin=True)
            if not user:
                return
            if not self.engine.get_export_enabled():
                self._send_json({'status': False, 'error': 'CSV 导出未开启（请在站点管理 → 数据合规中开启）'}, 403)
                return
            site = (query.get('site', [''])[0] or '').strip()
            if not site:
                self._send_json({'status': False, 'error': '缺少站点参数'}, 400)
                return
            typ = (query.get('type', ['visitors'])[0] or 'visitors').strip().lower()
            if typ not in ('visitors', 'daily'):
                self._send_json({'status': False, 'error': 'type 仅支持 visitors / daily'}, 400)
                return
            days = query.get('days', ['30'])[0]
            range_str = query.get('range', [''])[0]
            ts = datetime.now(TZ_BEIJING).strftime('%Y%m%d_%H%M%S')
            fsite = ''.join(ch for ch in site if ch.isalnum() or ch in '.-')[:60] or 'site'
            try:
                if typ == 'daily':
                    st = self.engine.get_stats(site, days, range_str=range_str or None)
                    if 'error' in st:
                        self._send_json({'status': False, 'error': st.get('error')}, 400); return
                    dlist = st.get('daily') or []
                    # 单日 / ≤48h 区间按小时分桶（daily=trend，项为 {label,time,pv,uv}）；
                    # 此时第一列必须输出完整小时（YYYY-MM-DD HH:00），否则 PV/UV 是分时值、
                    # 首列却是日期/空值，行与行对应不上。
                    hourly = bool(dlist) and ('date' not in dlist[0])
                    if hourly:
                        rows = [[d.get('time') or d.get('label', ''), d.get('pv', 0), d.get('uv', 0)]
                                for d in dlist]
                        header = ['时间(Time)', '浏览量(PV)', '独立访客(UV)']
                    else:
                        rows = [[d.get('date', ''), d.get('pv', 0), d.get('uv', 0)]
                                for d in dlist]
                        header = ['日期(Date)', '浏览量(PV)', '独立访客(UV)']
                    self._send_csv('site_analytics_daily_%s_%s.csv' % (fsite, ts),
                                   _csv_text(header, rows))
                    return
                recs = self.engine.get_visitors(
                    site, days, range_str=range_str or None,
                    visitor_limit=5000, limit_cap=5000, event_limit=10000,
                    source=(query.get('source', [''])[0] or None),
                    refdomain=(query.get('refdomain', [''])[0] or None),
                    inquiry=(query.get('inquiry', [''])[0] in ('1', 'true', 'True')))
                header = ['访客(Visitor)', '站点(Site)', '首次访问(First Seen)', '最近访问(Last Seen)',
                          '浏览量(PV)', '访问页数(Pages)', '停留秒(Duration s)', '设备(Device)',
                          '浏览器(Browser)', '系统(OS)', '国家/地区(Country)', '城市(City)',
                          '运营商(ISP)', 'ASN', '来路页(Referrer)', '落地页(Landing)',
                          '潜在目标访客(Lead)', '疑似异常(Suspect)']
                rows = []
                for v in recs.get('visitors', []):
                    pl = v.get('pages_list') or []
                    landing = pl[-1].get('path', '') if pl else ''
                    rows.append([v.get('visitor', ''), v.get('site', ''), v.get('first_time', ''),
                                 v.get('last_time', ''), v.get('pv', 0), v.get('pages_count', 0),
                                 v.get('duration_total', 0), v.get('device', ''), v.get('browser', ''),
                                 v.get('os', ''), v.get('country', ''), v.get('city', ''),
                                 v.get('isp', ''), v.get('asn', ''), v.get('referer', ''),
                                 landing, '是' if v.get('is_inquiry') else '否',
                                 '是' if v.get('suspicious') else '否'])
                self._send_csv('site_analytics_visitors_%s_%s.csv' % (fsite, ts),
                               _csv_text(header, rows))
            except Exception as e:
                self._log('api/export ERROR: %s' % e)
                self._send_json({'status': False, 'error': '导出失败'}, 500)
            return

        if path in ('/api/admin/blocked', '/api/admin/blocked/'):
            if not self._auth(): return
            site = query.get('site', [''])[0]
            try:
                lim = max(0, min(int(query.get('limit', ['0'])[0] or 0), 2000))
            except Exception:
                lim = 0
            bq = query.get('q', [''])[0]
            try:
                blocked = self.engine.get_blocked_visitors(site or None, limit=lim, q=bq)
                self._send_json({'status': True, 'data': blocked})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path == '/login':
            # v1.8.6：把「是否开放自助注册」下发给前端，关闭时登录页不渲染注册页签；
            # v1.11.4：同时注入登录态，前端无需再请求 /api/me（消除未登录 401 噪音）
            authed = bool(self._current_user())
            conf = 'var SA_CONF={"reg":%s,"authed":%s};' % (
                'true' if ALLOW_REGISTER else 'false', 'true' if authed else 'false')
            login_html = _LOGIN_HTML.replace('var SA_CONF={"reg":true};', conf)
            self._send_html(login_html)
            return

        if path in ('/api/me', '/api/me/'):
            user = self._current_user()
            if user:
                self._send_json({'status': True, 'user': {'username': user['username'],
                                                          'role': user['role']}})
            else:
                self._send_json({'status': False, 'error': '未登录'}, 401)
            return

        if path in ('/api/admin/users', '/api/admin/users/'):
            # 用户列表（仅管理员）
            if not self._auth(require_admin=True): return
            try:
                self._send_json({'status': True, 'data': self.engine.list_users()})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return

        if path in ('/', '/index.html'):
            if not self._auth_page(): return
            idx = os.path.join(self.www_root, 'index.html')
            # index.html 是前端主壳，升级后必须立即生效；关闭浏览器长缓存（每次请求都通过 ETag 重新验证）
            # v1.6.0：壳内静态引用带 ?v=__VER__，serve 时注入 VERSION（发版即破缓存）
            self._send_file(idx, 'text/html; charset=utf-8', cache_seconds=0, replace_ver=True)
            return

        if path in ('/settings', '/settings.html', '/settings/'):
            # 独立设置中心（v1.9.8）：站点/数据/合规/屏蔽/用户/账户，与看板解耦
            if not self._auth_page(): return
            st = os.path.join(self.www_root, 'settings.html')
            self._send_file(st, 'text/html; charset=utf-8', cache_seconds=0, replace_ver=True)
            return

        if path.startswith('/static/'):
            # 静态资源：echarts、世界地图 GeoJSON 等
            rel = path[len('/static/'):]
            # P1-7 / P0-B：跨平台路径穿越防护——禁止绝对路径、上级目录(..)、Windows 盘符(:) 与 UNC
            safe = os.path.normpath(rel)
            norm = safe.replace('\\', '/')
            parts = norm.split('/')
            if norm.startswith('/') or ':' in norm or '..' in parts:
                self.send_error(403); return
            static_root = os.path.join(self.www_root, 'static')
            fpath = os.path.join(static_root, safe)
            if not os.path.isfile(fpath):
                self.send_error(404); return
            ctype = 'application/octet-stream'
            if fpath.endswith('.js'):
                ctype = 'application/javascript; charset=utf-8'
            elif fpath.endswith('.json'):
                ctype = 'application/json; charset=utf-8'
            elif fpath.endswith('.html'):
                ctype = 'text/html; charset=utf-8'
            # v1.6.0：静态资源长缓存 1 天（?v=VERSION 破缓存），CSS 显式 text/css
            if fpath.endswith('.css'):
                ctype = 'text/css; charset=utf-8'
            self._send_file(fpath, ctype, cache_seconds=86400)
            return

        self.send_error(404)

    def _read_body(self):
        """安全读取请求体：64KB 上限 + Content-Length 容错。
        防慢速/超大体请求占满线程池（slowloris / DoS）；非整数头不抛 500。"""
        try:
            length = int(self.headers.get('Content-Length', 0) or 0)
        except (ValueError, TypeError):
            length = 0
        if length <= 0:
            return b''
        if length > MAX_BODY:
            length = MAX_BODY
        try:
            data = self.rfile.read(length)
        except Exception:
            return b''
        return data or b''

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._csrf_ok(path): return
        if path in ('/api/admin/delete-visitor', '/api/admin/delete-visitor/'):
            # DSR（数据主体请求）：按访客硬删除全部站点事件 + 屏蔽记录，不可恢复；仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                visitor = (body.get('visitor') or '').strip()
                if not visitor:
                    self._send_json({'status': False, 'error': '缺少访客 ID'}, 400); return
                n_ev, n_bl = self.engine.delete_visitor(visitor)
                self._send_json({'status': True, 'deleted_events': n_ev, 'deleted_blocked': n_bl})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/admin/block', '/api/admin/block/'):
            # 确认为异常爬虫后软屏蔽该访客：保留原始事件，统计读取时排除（可恢复）
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                visitor = (body.get('visitor') or '').strip()
                if not visitor:
                    self._send_json({'status': False, 'error': '缺少 visitor'}, 400); return
                try:
                    asn = int(body.get('asn') or 0)
                except Exception:
                    asn = 0
                ok = self.engine.block_visitor(
                    visitor, site=body.get('site') or '',
                    reason=body.get('reason') or '', isp=body.get('isp') or '', asn=asn)
                self._send_json({'status': ok} if ok else {'status': False, 'error': '屏蔽失败'},
                                200 if ok else 500)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/admin/unblock', '/api/admin/unblock/'):
            # 解除软屏蔽：其历史数据重新计入统计
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                visitor = (body.get('visitor') or '').strip()
                if not visitor:
                    self._send_json({'status': False, 'error': '缺少 visitor'}, 400); return
                ok = self.engine.unblock_visitor(visitor)
                self._send_json({'status': ok} if ok else {'status': False, 'error': '解除失败'},
                                200 if ok else 500)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/admin/settings', '/api/admin/settings/'):
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                resp = {}
                if 'retention_days' in body and body['retention_days'] is not None:
                    d = self.engine.set_retention_days(body['retention_days'])
                    if d:
                        resp['retention_days'] = d
                if 'timezone_offset' in body and body['timezone_offset'] is not None:
                    try:
                        off = self.engine.set_timezone_offset(body['timezone_offset'])
                        if off is not None:
                            resp['timezone_offset'] = off
                    except Exception as e:
                        resp['timezone_error'] = str(e)
                if 'lead_patterns' in body:
                    lp = self.engine.set_lead_patterns(body['lead_patterns'])
                    if lp is not None:
                        resp['lead_patterns'] = lp
                if 'export_enabled' in body and body['export_enabled'] is not None:
                    v = body['export_enabled']
                    on = v is True or (isinstance(v, (int, float)) and v != 0) or \
                        (isinstance(v, str) and v.strip().lower() in ('1', 'true', 'on', 'yes'))
                    r = self.engine.set_export_enabled(on)
                    if r is not None:
                        resp['export_enabled'] = r
                if body.get('cleanup_now'):
                    resp['deleted'] = self.engine.cleanup_old_events(body.get('days'))
                if 'retention_days' not in resp and 'deleted' not in resp:
                    resp['retention_days'] = self.engine.get_retention_days()
                if 'timezone_offset' not in resp:
                    resp['timezone_offset'] = self.engine.get_timezone_offset()
                if 'lead_patterns' not in resp:
                    resp['lead_patterns'] = self.engine.get_lead_patterns()
                if 'export_enabled' not in resp:
                    resp['export_enabled'] = self.engine.get_export_enabled()
                self._send_json({'status': True, 'data': resp})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/site/reorder', '/api/site/reorder/'):
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                order = body.get('order', [])
                ok = self.engine.set_site_order(order)
                self._send_json({'status': ok} if ok else {'status': False, 'error': '保存排序失败'},
                                200 if ok else 500)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/site', '/api/site/'):
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                ok, info = self.engine.add_site(body.get('site', ''), body.get('label', ''))
                self._send_json({'status': ok, 'site': info} if ok else {'status': False, 'error': info},
                                200 if ok else 400)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/site/key', '/api/site/key/'):
            # 重新生成某站点的每站点部署令牌（启用 / 轮换防盗用令牌）；须在面板用新代码重新嵌入
            # 管理类操作（屏蔽/设置/排序/加站/令牌轮换）：仅管理员
            if not self._auth(require_admin=True): return
            try:
                raw = self._read_body()
                body = {}
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                import secrets as _secrets
                site = self.engine._normalize_site(body.get('site', ''))
                if not site:
                    self._send_json({'status': False, 'error': '站点名不合法'}, 400); return
                new_key = _secrets.token_urlsafe(16)
                conn = self.engine._conn()
                cur = conn.execute("UPDATE sites SET site_key=? WHERE site=?", (new_key, site))
                if cur.rowcount == 0:
                    conn.execute(
                        "INSERT OR IGNORE INTO sites(site,label,created,site_key) VALUES(?,?,?,?)",
                        (site, '', int(datetime.now().timestamp() * 1000), new_key))
                conn.commit(); conn.close()
                self._send_json({'status': True, 'site': site, 'site_key': new_key})
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/register', '/api/register/'):
            # v1.8.6 安全整改：默认关闭自助注册（见 ALLOW_REGISTER 注释）。
            # 关闭后一律 403；开启后，已有用户时的注册一律建成 viewer + disabled（待审，不种会话）。
            if not ALLOW_REGISTER:
                self._send_json({'status': False,
                                 'error': '自助注册已关闭，请联系管理员开通账号。'}, 403); return
            if not self._auth_rate_ok():
                self._send_json({'status': False, 'error': '尝试过于频繁，请稍后再试'}, 429); return
            try:
                body = {}
                raw = self._read_body()
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                first_user = (self.engine.count_users() == 0)
                # 空库的首个注册者仍按 v1.5.0 约定成为 admin 并直接登录（引导用）；
                # 其余一律 viewer + 待审。
                ok, info = self.engine.create_user(
                    body.get('username', ''), body.get('password', ''),
                    role=('admin' if first_user else None),
                    status=('active' if first_user else 'disabled'))
                if not ok:
                    self._send_json({'status': False, 'error': info}, 400); return
                u = self.engine.get_user_row(info)
                if u['status'] != 'active':
                    # 待审：不种会话、不写 Set-Cookie，前端须停留在登录页
                    self._send_json({'status': True, 'pending': True,
                                     'user': {'username': u['username'], 'role': u['role']}})
                    return
                resp = json.dumps({'status': True, 'user': {'username': u['username'], 'role': u['role']}}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self._set_session_cookie(self.engine.create_session(u['id']))
                self.send_header('Content-Length', str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/login', '/api/login/'):
            if not self._auth_rate_ok():
                self._send_json({'status': False, 'error': '尝试过于频繁，请稍后再试'}, 429); return
            try:
                body = {}
                raw = self._read_body()
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                u = self.engine.authenticate(body.get('username', ''), body.get('password', ''))
                if not u:
                    self._send_json({'status': False, 'error': '用户名或密码错误'}, 401); return
                resp = json.dumps({'status': True, 'user': {'username': u['username'], 'role': u['role']}}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self._set_session_cookie(self.engine.create_session(u['id']))
                self.send_header('Content-Length', str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/logout', '/api/logout/'):
            self.engine.delete_session(self._read_cookie('sid'))
            resp = json.dumps({'status': True}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Set-Cookie', 'sid=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax%s'
                             % self._secure_cookie_suffix())
            self.send_header('Content-Length', str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
            return
        if path in ('/api/user/password', '/api/user/password/'):
            # 本人修改口令（需原密码）
            ctx = self._auth()
            if not ctx: return
            try:
                body = {}
                raw = self._read_body()
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                ok, msg = self.engine.change_password(ctx['username'], body.get('old', ''), body.get('new', ''))
                self._send_json({'status': ok} if ok else {'status': False, 'error': msg},
                                200 if ok else 400)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/admin/users', '/api/admin/users/'):
            # 管理员创建账户（可指定角色）
            ctx = self._auth(require_admin=True)
            if not ctx: return
            try:
                body = {}
                raw = self._read_body()
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                ok, info = self.engine.create_user(
                    body.get('username', ''), body.get('password', ''),
                    (body.get('role') or 'viewer'))
                self._send_json({'status': ok, 'user': info} if ok else {'status': False, 'error': info},
                                200 if ok else 400)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path in ('/api/admin/user', '/api/admin/user/'):
            # 管理员单用户操作：role / status / reset_password / delete
            ctx = self._auth(require_admin=True)
            if not ctx: return
            try:
                body = {}
                raw = self._read_body()
                if raw:
                    try:
                        body = json.loads(raw.decode('utf-8'))
                    except Exception:
                        body = {}
                act = body.get('action', '')
                uname = body.get('username', '')
                if act == 'role':
                    ok, msg = self.engine.set_user_role(uname, body.get('role', ''))
                elif act == 'status':
                    ok, msg = self.engine.set_user_status(uname, body.get('status', ''))
                elif act == 'reset_password':
                    ok, msg = self.engine.reset_user_password(uname, body.get('password', ''))
                elif act == 'delete':
                    ok, msg = self.engine.delete_user(uname)
                else:
                    ok, msg = False, '未知操作'
                self._send_json({'status': ok} if ok else {'status': False, 'error': msg},
                                200 if ok else 400)
            except Exception as e:
                self._send_json({'status': False, 'error': str(e)}, 500)
            return
        if path not in ('/api/event', '/api/event/'):
            self.send_error(404); return
        if not self._event_rate_ok():
            self._send_json({'status': False, 'error': '上报过于频繁，请稍后再试'}, 429, cors='*')
            return
        try:
            raw = self._read_body()
            # 支持 JSON 与 form-urlencoded
            ctype = self.headers.get('Content-Type', '')
            ev = {}
            if 'application/json' in ctype:
                try:
                    ev = json.loads(raw.decode('utf-8')) if raw else {}
                except Exception:
                    ev = {}
            elif 'application/x-www-form-urlencoded' in ctype:
                ev = {k: v[0] for k, v in parse_qs(raw.decode('utf-8')).items()}
            else:
                # sendBeacon 默认 text/plain，尝试 JSON
                try:
                    ev = json.loads(raw.decode('utf-8')) if raw else {}
                except Exception:
                    ev = {}
            # P0-2：ua/ip 必须取服务端观察到的值。原来用 setdefault，客户端在 JSON body 里
            # 自带 ip 即可伪造地域/ISP、绕过机房自动屏蔽与 is_bot（GET 路径本来就是强制覆盖）。
            ev['ua'] = self.headers.get('User-Agent', '')
            ev['ip'] = self.client_ip()
            # ---- 站点部署令牌（防 tracker 盗用 / 抗压）----
            # 每站点独立令牌（sites.site_key），由面板在「添加站点」时自动生成；
            # tracker 通过 data-id 随事件带回，服务端校验通过才落库，否则 403 拒绝（不触发 GeoIP/落库）。
            if not self._deploy_ok(ev):
                self._send_json({'status': False, 'error': '站点部署令牌校验失败'}, 403, cors='*')
                return
            ok = self.engine.add_event(ev)
            self._send_json({'status': ok}, 200 if ok else 400, cors='*')
        except Exception as e:
            self._send_json({'status': False, 'error': str(e)}, 500)

    def log_message(self, fmt, *args):
        pass


class Server(ThreadingHTTPServer):
    """有界线程池 + 更大的 accept backlog（P1-O1）。

    ThreadingHTTPServer 默认 request_queue_size=5 且每连接起一个线程：埋点洪峰时
    超出的 SYN 直接被内核丢弃，而 tracker 无重试队列 → 事件永久丢失。
    """

    request_queue_size = LISTEN_BACKLOG
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix='sa-http')

    def process_request(self, request, client_address):
        self._pool.submit(self.process_request_thread, request, client_address)

    def server_close(self):
        try:
            self._pool.shutdown(wait=False)
        except Exception:
            pass
        super().server_close()


def main():
    import argparse
    import errno
    ap = argparse.ArgumentParser(description='站点流量统计（埋点版）')
    ap.add_argument('--host', default=DEFAULT_HOST, help='监听地址 (默认 127.0.0.1)')
    ap.add_argument('--port', type=int, default=DEFAULT_PORT, help='监听端口 (默认 8899)')
    ap.add_argument('--token', default=DEFAULT_TOKEN, help=argparse.SUPPRESS)  # 已废弃：v1.5.0 起账号登录；保留参数以兼容旧 systemd 单元
    ap.add_argument('--create-admin', nargs=2, metavar=('用户名', '密码'), default=None,
                    help='预建管理员账户后退出（无头部署引导）；不传则首个注册用户自动成为管理员')
    ap.add_argument('--deploy-key', default=os.environ.get('SA_DEPLOY_KEY', ''),
                    help='全局兜底部署令牌（防 tracker 盗用）：设后可作所有站点的统一令牌；每站点独立令牌由面板「添加站点」自动生成')
    ap.add_argument('--require-key', action='store_true',
                    help='严格模式：所有站点都必须携带正确部署令牌（站点令牌或全局令牌），否则拒绝（全站重新嵌入带令牌脚本后开启）')
    ap.add_argument('--data-dir', default=DEFAULT_DATA_DIR, help='数据目录')
    ap.add_argument('--geoip-db', default=DEFAULT_GEO_DB, help='GeoLite2 数据库路径（缺省 geoip/GeoLite2-City.mmdb）')
    ap.add_argument('--asn-db', default=DEFAULT_ASN_DB, help='GeoLite2-ASN 数据库路径（缺省 geoip/GeoLite2-ASN.mmdb，用于识别访客运营商）')
    args = ap.parse_args()

    os.makedirs(args.data_dir, exist_ok=True)
    engine = StatEngine(data_dir=args.data_dir, geo_db=args.geoip_db, asn_db=args.asn_db)
    # 预建管理员（无头部署引导）：创建后即退出
    if args.create_admin:
        ok, info = engine.create_user(args.create_admin[0], args.create_admin[1], role='admin')
        print(('已创建管理员账户: %s' % info) if ok else ('创建失败: %s' % info))
        sys.exit(0 if ok else 1)
    # P0-G：启动治理改为后台线程异步执行，避免大库下 cleanup / auto_block / clean_stored_paths
    # 全表扫描阻塞 serve_forever 启动；守护线程随主进程退出，异常不影响服务启动与运行。
    def _run_startup_tasks():
        try:
            engine.purge_expired_sessions()
        except Exception:
            pass
        try:
            deleted = engine.cleanup_old_events(batch=CLEANUP_BATCH)
            if deleted:
                sys.stderr.write('[info] 启动清理：已删除 %d 条超过保留期的旧事件\n' % deleted)
        except Exception as e:
            sys.stderr.write('[warn] 启动清理失败：%s\n' % e)
        try:
            n_dc = engine.auto_block_datacenter_visitors()
            if n_dc:
                sys.stderr.write('[info] 机房/数据中心流量回填：已自动排除 %d 个访客\n' % n_dc)
        except Exception as e:
            sys.stderr.write('[warn] 机房流量回填失败：%s\n' % e)
        try:
            n_path = engine.clean_stored_paths()
            if n_path:
                sys.stderr.write('[info] 历史路径清洗：已归一化 %d 条含查询串/片段的路径\n' % n_path)
        except Exception as e:
            sys.stderr.write('[warn] 历史路径清洗失败：%s\n' % e)
        try:
            n_pii = engine.scrub_legacy_pii()
            if n_pii:
                sys.stderr.write('[info] 历史数据最小化：已清理 %d 条事件的 UA/语言/屏幕/来源查询串\n' % n_pii)
        except Exception as e:
            sys.stderr.write('[warn] 历史数据最小化失败：%s\n' % e)
        _close_tracked_db_conns()
    _startup_thread = threading.Thread(target=_run_startup_tasks, daemon=True)
    _startup_thread.start()
    # v1.7.1：常驻定时维护线程——过期会话每小时清理一次（原先只在启动时清一次，长驻进程 sessions 表只增不减）
    def _run_periodic_maintenance():
        ticks = 0
        while True:
            time.sleep(3600)
            ticks += 1
            try:
                n = engine.purge_expired_sessions()
                if n:
                    sys.stderr.write('[info] 定时维护：已清理过期会话 %d 个\n' % n)
            except Exception as e:
                sys.stderr.write('[warn] 定时会话清理失败：%s\n' % e)
            # 每 6 小时分批清理过期事件 + WAL checkpoint（原来只在启动时跑一次，
            # 长驻进程的 events 表只增不减，保留期形同虚设）。
            if ticks % 6 == 0:
                try:
                    n = engine.cleanup_old_events(batch=CLEANUP_BATCH)
                    if n:
                        sys.stderr.write('[info] 定时维护：已分批删除 %d 条过期事件\n' % n)
                except Exception as e:
                    sys.stderr.write('[warn] 定时事件清理失败：%s\n' % e)
                engine.run_periodic_db_maintenance(checkpoint=True)
            # 每天让 SQLite 更新 sqlite_stat1：数据分布变化后优化器才能选对索引
            if ticks % 24 == 0:
                engine.run_periodic_db_maintenance(optimize=True)
            _close_tracked_db_conns()
    threading.Thread(target=_run_periodic_maintenance, daemon=True).start()
    Handler.engine = engine
    Handler.deploy_key = (args.deploy_key or '').strip() or DEPLOY_KEY
    Handler.require_key = bool(args.require_key) or REQUIRE_KEY
    Handler.www_root = os.path.dirname(os.path.abspath(__file__))
    Handler.timeout = 15  # P0-3：读/连接超时，断掉慢客户端，防 slowloris 拖住线程池
    # 可信反向代理（防伪造 X-Forwarded-For）：未设 SA_TRUSTED_PROXIES 时默认只信任 loopback
    Handler.trusted_proxies = _load_trusted_proxies()
    _tp_exact, _tp_nets, _tp_configured = Handler.trusted_proxies
    _tp_desc = ','.join(sorted(_tp_exact)) or '(空)'
    if _tp_nets:
        _tp_desc += ' + %d 条 CIDR' % len(_tp_nets)
    sys.stderr.write('[info] 可信代理列表 = %s%s\n' % (
        _tp_desc,
        '' if _tp_configured else '（默认 loopback；反代在其他主机请设 %s）' % TRUSTED_PROXY_ENV))
    # v1.8.6：自助注册状态
    if not ALLOW_REGISTER:
        sys.stderr.write('[info] 自助注册：已关闭（如需开放，设 %s=1；建号请用 --create-admin '
                         '或面板「用户管理」）\n' % 'SA_ALLOW_REGISTER')
    else:
        try:
            _n_users = engine.count_users()
        except Exception:
            _n_users = 0
        if _n_users == 0:
            sys.stderr.write('[warn] 自助注册已开启，但用户表为空——首个注册者将直接成为管理员！'
                             '请先用 --create-admin 建好管理员账号。\n')
        else:
            sys.stderr.write('[info] 自助注册：已开启（新注册须管理员审核启用后才能登录）\n')

    try:
        httpd = Server((args.host, args.port), Handler)
        sys.stderr.write('[info] HTTP 并发: backlog=%d, 最大 worker=%d\n'
                         % (LISTEN_BACKLOG, MAX_WORKERS))
    except OSError as e:
        if e.errno in (errno.EADDRINUSE,):
            sys.stderr.write(
                "\n[错误] 端口 %d 已被占用 (Address already in use)。\n"
                "通常是旧的统计服务（site_stats_web 或另一个 site_analytics 实例）仍在运行。\n"
                "请先在服务器上定位并停止占用进程，再重新启动：\n"
                "  # 1. 查看是谁占用：\n"
                "  ss -ltnp | grep :%d\n"
                "  # 或：lsof -i :%d\n"
                "  # 2. 确认进程命令行（看清是不是旧版 app.py）：\n"
                "  ps -p <PID> -o pid,cmd\n"
                "  # 3. 确认是旧统计服务后停止：\n"
                "  kill <PID>            # 普通进程\n"
                "  systemctl stop site_analytics   # 若是 systemd 服务\n"
                "  # 4. 重新启动新版本：\n"
                "  cd /opt/site_analytics && bash start.sh --port %d\n" % (args.port, args.port, args.port)
            )
            sys.exit(1)
        raise
    url = 'http://%s:%d/' % (args.host if args.host != '0.0.0.0' else '<服务器IP>', args.port)
    if args.token:
        print('[提示] --token 已废弃（v1.5.0 起使用账号登录鉴权），该参数已被忽略。')
    print('=' * 60)
    print('站点流量统计（埋点版）已启动')
    print('监听: %s:%d' % (args.host, args.port))
    print('数据目录: %s' % args.data_dir)
    if engine.geo_enabled():
        print('GeoIP: 已启用 (%s)' % args.geoip_db)
    else:
        print('GeoIP: 未启用（安装 maxminddb 并放置 GeoLite2 数据库可显示访客地域）')
    if engine.asn_enabled():
        print('ASN(运营商): 已启用 (%s)' % args.asn_db)
    else:
        print('ASN(运营商): 未启用（放置 geoip/GeoLite2-ASN.mmdb 可识别访客运营商）')
    print('面板鉴权: 账号登录（admin / viewer 权限分级；首个注册用户自动成为管理员，')
    print('          或用 --create-admin 用户名 密码 预建；旧 --token 参数已废弃忽略）')
    print('面板地址: %s' % url)
    print('嵌入代码: <script src="http://%s:%d/tracker.js" data-site="你的域名" defer></script>'
          % (args.host if args.host != '0.0.0.0' else '<服务器IP>', args.port))
    print('=' * 60)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止。')
        httpd.server_close()


if __name__ == '__main__':
    main()
