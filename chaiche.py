#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
chaiche.py — 高铁「踩车」分析工具

给定一个车次，算出它在沿途各站越行了哪些车（车迷称「踩」）。
数据源：12306 内部接口（免费、无需注册，但非公开 API，接口变动时需维护）。

用法:
    python chaiche.py analyze G10
    python chaiche.py analyze D584 --date 2026-10-26 --corridor nanguang
    python chaiche.py analyze G123 --out report.md
    python chaiche.py corridors
    python chaiche.py stations --refresh
    python chaiche.py warm jinghu --date 2026-10-26

设计原则:
  1. 零依赖，仅用标准库
  2. 判定基础：高铁区间不能越行，越行只可能发生在车站到发线
  3. 通过时刻不靠猜：用整条走廊的「自由运行剖面」标定形状，再用目标车真实
     到发时刻在区间两端钉死
  4. 每个踩点必须同时通过「Δ翻转」「嵌套不等式」「长停站签名」三重校验
"""

import json
import os
import re
import sys
import time
import hashlib
import http.cookiejar
import urllib.parse
import urllib.request
from datetime import date as _date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DIR_DATA = os.path.join(BASE, 'data')
DIR_COR = os.path.join(BASE, 'corridors')
DIR_CACHE = os.path.join(BASE, 'cache')
DIR_ARCH = os.path.join(BASE, 'archive')

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0 Safari/537.36')

MIN_DWELL_FOR_WAIT = 5      # 停站 >= 5 分才可能是待避（2-3 分是正常办客）
WEAK_DWELL = 3              # 3–5 分：可疑但不硬，单独列为弱候选
STRONG_DWELL = 8            # >= 8 分属强证据
EDGE_TOL = 3                # 通过时刻距窗口边界 <= 3 分：列为边界候选，不静默丢弃
STOP_ANOMALY = 30          # 发车早于到达且差值小于这个分钟数 → 视为终点站数据异常
T_CLOCK_TOL = 240          # 跨零点归一化容差：下一站不可能比上一站早 4 小时以上
TOL_CAP = 10                # 判定容差上限：剖面残差再大也不超过这个值。
                            # 残差几百意味着剖面本身不可信，此时放大容差只会把
                            # 判定变成一锅粥；通过时刻该靠「实测锚点」（±2 分），
                            # 而不是靠一个烂剖面的误差估计。
FORCED_TOL = 15             # 强制定位时，通过时刻估计允许偏离停站窗口的最大分钟数
MAX_PLAUSIBLE_KPH = 400     # 区间均速上限，超出说明里程表与实际径路不符
MIN_PLAUSIBLE_KPH = 12      # 区间均速下限，低于此说明拟合把时间堆到了别的段上
C_MIN = 0.5                 # 每中间停站的加减速惩罚下限（分），必须为正
C_MAX = 40.0                # 上限。超过 40 分说明参数共线，u 已经不可信了
DELAY = 0.25                # 单次请求间隔（秒）
TIME_WINDOW = 120           # 建池时的时间预筛窗口（分），越大越保守

# 快照复用：时刻表在两次调图之间是冻结的，没必要每天重建池。
# 建一次京沪池要约 730 次请求，建一次双向的南广池约 690 次，而 12306
# 对「短时间内的请求密度」敏感——所以默认复用近 14 天的快照，
# 只有 --fresh 才在网络里重建。
SNAPSHOT_REUSE = 14         # 默认复用天数
SNAPSHOT_STALE = 30         # 超过多少天算“过期”，由 maintain 决定是否重建
MIN_SAME_DIR = 5            # 池内同方向车次少于这个数，判定必然漏检（建池漏了方向）


# ────────────────────────────── 基础设施 ──────────────────────────────

class Blocked(Exception):
    """12306 返回拦截页（非 JSON），通常是请求过密触发了反爬。"""


class Net:
    def __init__(self, delay=None):
        self.cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.op.addheaders = [
            ('User-Agent', UA),
            ('Referer', 'https://kyfw.12306.cn/otn/leftTicket/init'),
            ('Accept', 'application/json, text/javascript, */*; q=0.01'),
        ]
        self.ready = False
        self.calls = 0
        self.delay = DELAY if delay is None else delay

    def _open(self, url, params=None, expect_json=True):
        """expect_json=False 用于「拿 cookie 的 HTML 页面」——它们本来就返回 <html>，
        不能按拦截页处理（leftTicket/init 就是 102 KB 的 HTML，曾因此每次初始化
        都白重试 4 次、36 秒后误报「限流」）。"""
        if params:
            url = url + '?' + urllib.parse.urlencode(params)
        for attempt in range(4):
            try:
                raw = self.op.open(url, timeout=25).read().decode('utf-8', 'ignore')
                self.calls += 1
                head = raw.lstrip('\ufeff \r\n\t')[:1]
                if expect_json and head == '<':
                    # 拦截页：退避后重试，仍不行就明确报错，绝不静默返回空
                    if attempt == 3:
                        raise Blocked(
                            '12306 返回拦截页（已重试 4 次）。通常是请求过密，'
                            '等 10–20 分钟再试，或加大 --delay。')
                    time.sleep(6 * (attempt + 1))
                    continue
                time.sleep(self.delay)
                return raw
            except Blocked:
                raise
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(1.5 * (attempt + 1))
        return ''

    def init(self):
        if not self.ready:
            try:
                self._open('https://kyfw.12306.cn/otn/leftTicket/init',
                           expect_json=False)
            except Exception:
                # 这一步只为拿 cookie；真拿不到，后面的 queryZ 会暴露出来
                pass
            self.ready = True

    @staticmethod
    def _parse(raw, what):
        """把「拿不到数据」和「确实没有车次」分开。

        12306 对无车次的查询会正常返回 {"data":{"result":[]}}，
        而空响应 / 非 JSON 是另一回事（反爬、网络中断）。早期版本一律
        返回 []，表现为「这趟车不存在」——这是最误导人的失败方式。
        """
        raw = (raw or '').strip()
        if not raw:
            raise Blocked('%s 返回空响应（不是「没有车次」，多半是反爬或网络中断）' % what)
        try:
            return json.loads(raw)
        except ValueError:
            raise Blocked('%s 返回非 JSON：%r' % (what, raw[:100]))

    def query_tickets(self, day, frm, to):
        self.init()
        raw = self._open('https://kyfw.12306.cn/otn/leftTicket/queryZ', {
            'leftTicketDTO.train_date': day,
            'leftTicketDTO.from_station': frm,
            'leftTicketDTO.to_station': to,
            'purpose_codes': 'ADULT',
        })
        j = self._parse(raw, 'queryZ')
        return (j.get('data') or {}).get('result') or []

    def train_stops(self, train_no, o_code, d_code, day):
        self.init()
        raw = self._open('https://kyfw.12306.cn/otn/czxx/queryByTrainNo', {
            'train_no': train_no,
            'from_station_telecode': o_code,
            'to_station_telecode': d_code,
            'depart_date': day,
        })
        j = self._parse(raw, 'queryByTrainNo')
        return (j.get('data') or {}).get('data') or []


def ensure_dirs():
    for d in (DIR_DATA, DIR_COR, DIR_CACHE, DIR_ARCH):
        os.makedirs(d, exist_ok=True)


def warn(msg):
    print(msg, file=sys.stderr)


# ────────────────────────────── 站表 ──────────────────────────────

def load_stations(refresh=False):
    ensure_dirs()
    path = os.path.join(DIR_DATA, 'stations.json')
    if refresh or not os.path.exists(path):
        net = Net()
        raw = None
        try:
            raw = net._open('https://kyfw.12306.cn/otn/resources/js/framework/station_name.js')
        except Exception:
            raw = None
        if not raw:
            raise RuntimeError('站表下载失败，请检查网络')
        pairs = {}
        for chunk in raw.split('@'):
            f = chunk.split('|')
            if len(f) >= 3 and f[1] and f[2]:
                pairs[f[1]] = f[2]
        with open(path, 'w', encoding='utf-8') as fp:
            json.dump(pairs, fp, ensure_ascii=False, indent=0)
        warn(f'站表已更新：{len(pairs)} 个车站')
    with open(path, encoding='utf-8') as fp:
        return json.load(fp)


def load_corridors():
    ensure_dirs()
    out = {}
    if not os.path.isdir(DIR_COR):
        return out
    for fn in sorted(os.listdir(DIR_COR)):
        if fn.endswith('.json'):
            with open(os.path.join(DIR_COR, fn), encoding='utf-8') as fp:
                c = json.load(fp)
            c['_key'] = fn[:-5]
            out[c['_key']] = c
    return out


# ────────────────────────────── 走廊方向 ──────────────────────────────

def normalize_corridor(cor, tstops):
    """把走廊转成与目标车一致的行进方向。

    走廊文件只按一个方向写站点顺序，但京沪既有上行也有下行。
    若目标车在走廊里是倒着走，就把站点序列反转，并把里程镜像成
    「从 0 起、沿行进方向单调递增」。反转过后的里程若仍递减，
    后面所有按 km 的插值/反推都会算反（曾把 G10 多算出一趟踩车）。
    """
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    idx = [cmap[s['station_name']] for s in tstops
           if s.get('station_name') in cmap]
    if len(idx) < 2:
        return cor, 1
    ups = sum(1 for a, b in zip(idx, idx[1:]) if b > a)
    downs = sum(1 for a, b in zip(idx, idx[1:]) if b < a)
    if downs <= ups:
        return cor, 1
    st = list(reversed(cor['stations']))
    km_vals = [s.get('km') for s in st]
    known = [k for k in km_vals if k is not None]
    if known:
        total = max(known)
        st = [dict(s, km=(None if s.get('km') is None else round(total - s['km'], 1)))
              for s in st]
    new = dict(cor)
    new['stations'] = st
    new['_reversed'] = True
    return new, -1


# ────────────────────────────── 探测与缓存 ──────────────────────────────

def corridor_probes(cor):
    """生成 OD 探测对，返回 [(from, to, 是否主探测)]。

    覆盖逻辑（关键）：待避车必然在待避站停车办客，所以只要探测对覆盖了
    每一个中间站，就不可能漏掉待避车。
      主探测  1. 起点 → 每个中间站   2. 每个中间站 → 终点   3. 每个相邻段
      支线探测 4. extra_probes，只用来兜住半路汇入的车

    **必须双向生成**。12306 的 OD 查询是分方向的（查「北京南→廊坊」只返回
    北京南始发的车，查反方向返回的是另一批）。早先只生成了单向探测对，
    导致京哈、南广的池里一个反方向车次都没有——查逆向车时，它能踩的车
    压根不在池里，表现为「一趟都没踩」，且剖面残差降不下来。

    只要车次出现在任一主探测里，就说明它在走廊上有停站；只出现在支线探测里的，
    是支线本地车，不可能成为本走廊的待避对象，抓取前就排除。
    """
    codes = [s['code'] for s in cor['stations']]
    n = len(codes)
    out, seen = [], set()

    def add(a, b, main):
        if a == b:
            return
        if (a, b) in seen:
            return
        seen.add((a, b))
        out.append((a, b, main))

    for i in range(1, n - 1):
        add(codes[0], codes[i], True)
        add(codes[i], codes[0], True)       # 反向：中间站 → 起点
        add(codes[i], codes[-1], True)
        add(codes[-1], codes[i], True)      # 反向：终点 → 中间站
    for i in range(n - 1):
        add(codes[i], codes[i + 1], True)
        add(codes[i + 1], codes[i], True)   # 反向相邻段
    for a, b in (cor.get('extra_probes') or []):
        add(a, b, False)
        add(b, a, False)                    # 支线也双向
    return out


def cache_path(key, day):
    return os.path.join(DIR_CACHE, day, f'{key}.json')


def load_cache(key, day):
    p = cache_path(key, day)
    if os.path.exists(p):
        with open(p, encoding='utf-8') as fp:
            return json.load(fp)
    return None


def _age_days(day, snap):
    """快照相对 day 的天数；无法解析时返回一个很大的值（视为过期）。"""
    try:
        return (_date.fromisoformat(day) - _date.fromisoformat(snap)).days
    except (TypeError, ValueError):
        return 10 ** 6


def latest_cache(key, ref_day, max_age_days=14):
    """找最近一份同走廊快照，用于限流时的降级。

    时刻表在两次调图之间基本不变，所以十几天的旧快照仍然可用；
    但必须在报告里标明快照日期，不能冒充当日数据。
    """
    if not os.path.isdir(DIR_CACHE):
        return None, None
    ref = _date.fromisoformat(ref_day)
    best = None
    for name in os.listdir(DIR_CACHE):
        try:
            d = _date.fromisoformat(name)
        except ValueError:
            continue
        age = (ref - d).days
        if age < 0 or age > max_age_days:
            continue
        p = os.path.join(DIR_CACHE, name, key + '.json')
        if os.path.exists(p) and (best is None or d > best[0]):
            best = (d, p, name)
    if best is None:
        return None, None
    with open(best[1], encoding='utf-8') as fp:
        return json.load(fp), best[2]


def rough_pass(cor, target_ser, i):
    """粗算目标车在某站的时刻（按里程线性），仅用于建池预筛。"""
    for k in range(len(target_ser) - 1):
        i0, _, d0, _, _ = target_ser[k]
        i1, a1, _, _, _ = target_ser[k + 1]
        if i0 <= i <= i1:
            k0 = cor['stations'][i0].get('km')
            k1 = cor['stations'][i1].get('km')
            ki = cor['stations'][i].get('km')
            if None not in (k0, k1, ki) and k1 != k0:
                frac = (ki - k0) / (k1 - k0)
            else:
                frac = (i - i0) / max(i1 - i0, 1)
            return d0 + frac * (a1 - d0)
    return None


def corr_sig(cor):
    """走廊站表指纹：只取站码序列，所以里程修正不触发，站序增删才触发。

    快照里存一份，分析时比对 —— 线路数据同步过之后，旧池对新增站是空的，
    不比对就会静默漏检（新站永远显示"踩空"）。
    """
    s = '|'.join(str(x.get('code') or x.get('name')) for x in cor['stations'])
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:12]


def kind_ok(cor, code):
    """车种过滤。

    有些走廊的高铁与普速线共用车名（兰新：哈密、乌鲁木齐、张掖西…都同名），
    但两者走的是不同物理线路、里程差很远。混在一个池里拟合剖面会彻底崩掉
    （实测兰新残差 381 分，参考速度 78 km/h），所以走廊可以声明只收哪几种车。

    kinds 是「白名单」：只收首字母在 kinds 里的车（如 "DGC" 只收动车组）。
    以 "!" 开头则是「黑名单」：排除首字母在 kinds[1:] 里的车（如 "!G" 排除高铁、
    收其余全部）——用于普速线隔离「只是碰站名」的过速高铁，又不想漏掉
    纯数字 / 临客（L）等 P 档普速车（白名单枚举不完）。
    """
    kinds = cor.get('kinds')
    if not kinds:
        return True
    if kinds.startswith('!'):
        return bool(code) and code[0] not in kinds[1:]
    return bool(code) and code[0] in kinds


def gtfs_covers(day):
    """GTFS 包的日历是否覆盖这一天（包里只有约 97 天）。"""
    import csv
    import io
    import zipfile

    path = gtfs_pool_path()
    if not os.path.exists(path):
        return False
    ymd = day.replace('-', '')
    try:
        with zipfile.ZipFile(path) as zf, zf.open('calendar_dates.txt') as fp:
            for r in csv.DictReader(
                    io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')):
                if r.get('date') == ymd:
                    return True
    except Exception:
        return False
    return False


def build_pool_auto(cor, day, target_ser=None, verbose=True):
    """建池的统一入口：能用 GTFS 就绝不打 12306。

    GTFS 是 0 请求、约 1 秒，而且池更完整（两个方向都有）；爬取是 700+ 请求、
    四五分钟、还可能被拦。所以默认走前者，只有日历没覆盖那一天才退回去。
    """
    if gtfs_covers(day):
        return build_pool_from_gtfs(cor, day, verbose=verbose)
    if verbose:
        warn('[提示] GTFS 日历未覆盖 %s，改用 12306 逐车抓取（约 700 次请求）' % day)
    return build_pool(cor, day, target_ser, verbose)


def build_pool(cor, day, target_ser=None, verbose=True):
    """探测走廊全部车次，抓取经停。

    若给了 target_ser，先按「同一区段的时间窗」预筛候选车次：
    两车若在共同区段上相差超过 TIME_WINDOW 分钟，就不可能在该区段互相越行。
    这一步通常能砍掉一半以上的抓取量，且不会造成漏踩（预筛窗口是保守的）。
    """
    net = Net()
    cmap = {s['code']: i for i, s in enumerate(cor['stations'])}
    probes = corridor_probes(cor)
    index = {}
    if verbose:
        warn('[探测] %s 共 %d 组 OD' % (cor['name'], len(probes)))

    t0 = time.time()
    main_seen = set()
    for k, (a, b, is_main) in enumerate(probes, 1):
        rows = net.query_tickets(day, a, b)
        ia, ib = cmap.get(a), cmap.get(b)
        for row in rows:
            f = row.split('|')
            if len(f) < 11:
                continue
            code = f[3]
            if is_main:
                main_seen.add(code)
            ent = index.get(code)
            if ent is None:
                index[code] = {'train_no': f[2], 'o_code': f[4], 'd_code': f[5],
                               'seg_a': ia, 'seg_b': ib,
                               't_a': m(f[8]), 't_b': m(f[9])}
            else:
                if ia is not None and (ent['seg_a'] is None or ia < ent['seg_a']):
                    ent['seg_a'], ent['t_a'] = ia, m(f[8])
                if ib is not None and (ent['seg_b'] is None or ib > ent['seg_b']):
                    ent['seg_b'], ent['t_b'] = ib, m(f[9])
        if verbose and k % 20 == 0:
            warn('  %d/%d 组，%d 趟，用时 %.0fs'
                 % (k, len(probes), len(index), time.time() - t0))

    # 只出现在支线探测里的，是支线本地车，抓取前就剔除
    n_all = len(index)
    index = {k: v for k, v in index.items() if k in main_seen}
    if verbose and n_all != len(index):
        warn('[剔除] %d 趟只出现在支线探测，剔除 %d 趟'
             % (n_all, n_all - len(index)))

    todo = [c for c in sorted(index) if kind_ok(cor, c)]
    if cor.get('kinds') and verbose:
        n_off = len(index) - len(todo)
        if n_off:
            warn('[剔除] %d 趟车种不符 %s，跳过'
                 % (n_off, cor.get('kinds')))
    if target_ser:
        keep = []
        for code in todo:
            e = index[code]
            if e['seg_a'] is None or e['seg_b'] is None:
                keep.append(code)
                continue
            Ta = rough_pass(cor, target_ser, e['seg_a'])
            Tb = rough_pass(cor, target_ser, e['seg_b'])
            ta, tb = e['t_a'], e['t_b']
            if None in (Ta, Tb, ta, tb):
                keep.append(code)
                continue
            if ta > Tb + TIME_WINDOW or tb < Ta - TIME_WINDOW:
                continue
            keep.append(code)
        if verbose:
            warn('[预筛] %d → %d 趟（时间窗 ±%d 分）' % (len(todo), len(keep), TIME_WINDOW))
        todo = keep

    if verbose:
        warn('[抓取] %d 趟车的全程经停 …' % len(todo))

    stops = {}
    t0 = time.time()
    for k, code in enumerate(todo, 1):
        e = index[code]
        arr = net.train_stops(e['train_no'], e['o_code'], e['d_code'], day)
        if arr:
            stops[code] = [{'station_name': s.get('station_name'),
                            'arrive_time': s.get('arrive_time'),
                            'start_time': s.get('start_time')} for s in arr]
        if verbose and k % 25 == 0:
            warn('  %d/%d 趟，用时 %.0fs（累计请求 %d）'
                 % (k, len(todo), time.time() - t0, net.calls))

    payload = {'date': day, 'corridor': cor.get('_key'), 'index': index,
               'stops': stops, 'built_at': datetime.now().isoformat(timespec='seconds'),
               'corr_sig': corr_sig(cor), 'net_calls': net.calls}
    p = cache_path(cor.get('_key'), day)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fp:
        json.dump(payload, fp, ensure_ascii=False)
    if verbose:
        warn('[缓存] %s' % p)
    return payload


def gtfs_pool_path():
    return os.path.join(DIR_DATA, 'gtfs', 'output_gtfs.zip')


def build_pool_from_gtfs(cor, day, verbose=True):
    """从 chinese-railway-gtfs 的 GTFS 包建池：**0 次网络请求**。

    12306 逐车抓一次要几百次请求、四五分钟，还可能被拦；而 GTFS 包里有全网
    每一趟车的到发时刻，一次下载之后任何走廊都能离线建池。

    实测与 12306 逐车抓取一致：G10 四站到发、1462 的 22 站站名与时刻逐条相同。
    差别在**完整性**——GTFS 能按「走廊内经停 ≥2 站」精确筛选，所以能出表的
    车次比爬取更多（京沪 797 vs 312），爬取只能捞到 OD 探测恰好碰上的车。

    坑：包内只有 calendar_dates.txt（没有 calendar.txt），exception_type 全是 1，
    所以「某天开行」只能靠 service_id 是否出现在该日期里判断。
    """
    import csv
    import io
    import zipfile

    path = gtfs_pool_path()
    if not os.path.exists(path):
        raise SystemExit('没有 GTFS 包：%s\n'
                         '下载：curl -L -H "Accept: application/octet-stream" \\\n'
                         '  -o output_gtfs.zip \\\n'
                         '  https://api.github.com/repos/wensimehrp/'
                         'chinese-railway-gtfs/releases/assets/<asset_id>' % path)

    ymd = day.replace('-', '')
    names = {s['name'] for s in cor['stations']}
    zf = zipfile.ZipFile(path)

    def rows(fn):
        with zf.open(fn) as fp:
            yield from csv.DictReader(
                io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))

    if verbose:
        warn('[GTFS] 读 %s（%s）' % (os.path.basename(path), day))

    # 当天开行的 service
    day_svc = {r['service_id'] for r in rows('calendar_dates.txt')
               if r['date'] == ymd}
    if not day_svc:
        raise SystemExit('GTFS 的日历里没有 %s 这一天（覆盖范围有限，换用爬取方式）' % day)

    stop_name = {r['stop_id']: r['stop_name'] for r in rows('stops.txt')}
    trip_svc = {r['trip_id']: (r['service_id'], (r['trip_short_name'] or '').strip())
                for r in rows('trips.txt')}

    # 收集全程经停（只留当天开行的 trip）
    per = {}
    for r in rows('stop_times.txt'):
        tid = r['trip_id']
        meta = trip_svc.get(tid)
        if not meta or meta[0] not in day_svc:
            continue
        per.setdefault(tid, []).append(
            (int(r['stop_sequence']), stop_name.get(r['stop_id']),
             (r['arrival_time'] or '').strip(), (r['departure_time'] or '').strip()))

    def hm(t):
        """GTFS 用 HH:MM:SS，跨零点写 24:xx；统一压回 00–23 与 12306 一致。"""
        if not t:
            return '----'
        p = t.split(':')
        if len(p) < 2:
            return '----'
        try:
            h, mi = int(p[0]) % 24, int(p[1])
        except ValueError:
            return '----'
        return '%02d:%02d' % (h, mi)

    stops, index, dropped, wrongk = {}, {}, 0, 0
    for tid, seq in per.items():
        code = trip_svc[tid][1]
        if not code:
            continue
        if not kind_ok(cor, code):
            wrongk += 1
            continue
        seq.sort()
        recs = []
        for _, nm, a, d in seq:
            if nm is None:
                continue
            aa, dd = hm(a), hm(d)
            if aa == '----' and dd == '----':
                continue
            recs.append({'station_name': nm, 'arrive_time': aa, 'start_time': dd})
        if sum(1 for x in recs if x['station_name'] in names) < 2:
            dropped += 1
            continue
        old = stops.get(code)
        # 同一车次号可能对应多条 trip（不同交路），留走廊内经停最多的那条
        if old is not None:
            n_new = sum(1 for x in recs if x['station_name'] in names)
            n_old = sum(1 for x in old if x['station_name'] in names)
            if n_old >= n_new:
                continue
        stops[code] = recs

    payload = {'date': day, 'corridor': cor.get('_key'), 'index': index,
               'stops': stops, 'built_at': datetime.now().isoformat(timespec='seconds'),
               'corr_sig': corr_sig(cor), 'net_calls': 0,
               'source': 'gtfs'}
    p = cache_path(cor.get('_key'), day)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fp:
        json.dump(payload, fp, ensure_ascii=False)
    if verbose:
        warn('[GTFS] %s：当天 %d 趟车，收入 %d 趟（剔除车种不符 %d 趟、与走廊无关 %d 趟），'
             '0 次网络请求'
             % (cor['name'], len(per), len(stops), wrongk, dropped))
        warn('[缓存] %s' % p)
    return payload


# ────────────────────────────── 时间工具 ──────────────────────────────

def ok(t):
    return bool(t) and ':' in str(t)


def m(t):
    if not ok(t):
        return None
    h, mi = str(t).split(':')[:2]
    return int(h) * 60 + int(mi)


def hm(x):
    if x is None:
        return '--:--'
    x = int(round(x))
    return '%02d:%02d' % ((x // 60) % 24, x % 60)


def train_dir(code):
    """行车方向：车次末位奇数下行（背离北京），偶数上行（开往北京）。

    不要拿坐标系里的 rev 顶替——那只是「逆着站表顺序」。两者不是一回事：
    各线站表的里程起算端不同，只停 2 站的跨线车也容易把方向判反
    （实测 32 条走廊里 18% 的车次会不一致）。车次号是全国统一规定的，
    比站序投票可靠。
    """
    mt = re.search(r'(\d+)\s*$', str(code or ''))
    if not mt:
        return ''
    return '下行' if int(mt.group(1)) % 2 else '上行'


def stop_series(cor, stops):
    """压缩成 [(走廊index, 到, 发, 停站分, 站名)]，只留走廊内、index 递增的站。

    index 回退即视为径路分岔或环线，就地截断——这也正是「径路否决」的物理依据。
    """
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    out, last, ref = [], -1, None
    for s in stops:
        nm = s.get('station_name')
        if nm not in cmap:
            continue
        i = cmap[nm]
        if i <= last:
            continue
        a, d = m(s.get('arrive_time')), m(s.get('start_time'))
        if a is None and d is None:
            continue
        if a is None:
            a = d
        if d is None:
            d = a
        # 跨零点归一化：以**上一站发点**为基准逐站往前推，补到单调递增为止。
        # 旧版把基准钉在首站、而且只补一次（a < base-720 才补），
        # 凡是运行超过 12 小时的车次，后半程全部算成负时间：
        # Z501 在北京西→广州白云 2290 km 上算出 -138 分、T122 算出 10 分。
        # 这些负值原样进入最小二乘，剖面被彻底带偏（京广普速残差 147 分、
        # 还解出 c = -81.8 分这种不可能的停站惩罚）。
        if ref is not None:
            while a < ref - T_CLOCK_TOL:
                a += 1440
        while d < a - T_CLOCK_TOL:
            d += 1440
        if d < a:
            # 归一化后仍早于到达，只剩几十分钟的抖动（GTFS 里 K9856 终点站
            # 20:14 到、20:09 发）。直接抹平，否则会算出「停站 1435 分钟」。
            d = a
        out.append((i, a, d, d - a, nm))
        last = i
        ref = d
    return out


# ────────────────────────────── 剖面拟合 ──────────────────────────────

def solve_ls(A, b):
    """最小二乘（正规方程 + 高斯消元），纯标准库实现。"""
    n = len(A[0])
    ATA = [[0.0] * n for _ in range(n)]
    ATb = [0.0] * n
    for row, y in zip(A, b):
        for i in range(n):
            ri = row[i]
            if ri == 0:
                continue
            ATb[i] += ri * y
            for j in range(i, n):
                if row[j] != 0:
                    ATA[i][j] += ri * row[j]
    for i in range(n):
        for j in range(i):
            ATA[i][j] = ATA[j][i]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(ATA[r][col]))
        if abs(ATA[piv][col]) < 1e-9:
            ATA[col][col] += 1e-6
            piv = col
        if piv != col:
            ATA[col], ATA[piv] = ATA[piv], ATA[col]
            ATb[col], ATb[piv] = ATb[piv], ATb[col]
        pv = ATA[col][col]
        for r in range(col + 1, n):
            f = ATA[r][col] / pv
            if f == 0:
                continue
            for c in range(col, n):
                ATA[r][c] -= f * ATA[col][c]
            ATb[r] -= f * ATb[col]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = ATb[r] - sum(ATA[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / ATA[r][r] if abs(ATA[r][r]) > 1e-12 else 0.0
    return x


def coverage_info(cor, stops, corridors=None):
    """这趟车全程多少站、本页走廊覆盖了多少站、缺的是哪几段。

    池里存的是车次的**完整**经停，所以能精确算出哪些区段根本没被分析。
    不提示的话，用户会把片段当成全程——这是比精度更严重的问题。
    """
    names = {s['name'] for s in cor['stations']}
    total = covered = 0
    gaps, run = [], None
    for s in stops:
        nm = s.get('station_name')
        if not nm:
            continue
        total += 1
        if nm in names:
            covered += 1
            if run:
                gaps.append(run)
                run = None
        else:
            if run is None:
                run = {'from': nm, 'to': nm, 'count': 0, '_names': []}
            run['to'] = nm
            run['count'] += 1
            run['_names'].append(nm)
    if run:
        gaps.append(run)

    # 猜缺口属于哪条走廊：拿缺口的站名去别的走廊站表里对。
    # 门槛要求命中占缺口的 60% 以上——只按「命中数最多」会被同名干线带偏：
    # Z180 跑的是兰新**普**速线，站名和兰新高铁大量重名，但两者不是同一条线，
    # 猜成「兰新高铁」会误导。猜不准就不猜。
    if corridors:
        for g in gaps:
            best, best_hit, n = None, 0, len(g['_names'])
            for key, other in corridors.items():
                if key == cor.get('_key'):
                    continue
                onames = {x['name'] for x in other['stations']}
                hit = sum(1 for nm in g['_names'] if nm in onames)
                if hit > best_hit:
                    best, best_hit = other['name'], hit
            g['guess'] = best if (n and best_hit >= 2 and best_hit >= 0.6 * n) else None
            g['guess_hit'] = best_hit
            g['guess_n'] = n
    for g in gaps:
        g.pop('_names', None)
    return {'total': total, 'covered': covered,
            'ratio': (covered / total) if total else 1.0, 'gaps': gaps}


KIND_ORDER = ('H', 'Z', 'T', 'K', 'P')


def kind_group(code):
    """车种分组：H = 动车组（D/G/C）；Z / T / K 各自一组；其余普速归 P。"""
    if not code:
        return 'P'
    c = code[0]
    if c in 'DGC':
        return 'H'
    if c in 'ZTK':
        return c
    return 'P'


def mirror_cor(cor):
    """把走廊反过来（站序颠倒、里程按全长镜像）。"""
    st = list(reversed(cor['stations']))
    known = [s.get('km') for s in st if s.get('km') is not None]
    if known:
        total = max(known)
        st = [dict(s, km=(None if s.get('km') is None else round(total - s['km'], 1)))
              for s in st]
    out = dict(cor)
    out['stations'] = st
    return out


def _pace_one(cor, stops):
    """返回 (旅行速度, 走廊内停站数)；凑不出两站时返回 None。"""
    ser = stop_series(cor, stops)
    if len(ser) < 2:
        return None
    k0 = cor['stations'][ser[0][0]].get('km')
    k1 = cor['stations'][ser[-1][0]].get('km')
    dt = ser[-1][1] - ser[0][2]
    if k0 is None or k1 is None or k1 <= k0 or dt <= 0:
        return None
    return ((k1 - k0) / (dt / 60.0), len(ser))


def train_pace(cor, stops):
    """车在走廊内的旅行速度（km/h，含停站）。用来判断它属于哪个速度档次。

    必须和坐标系无关。`stop_series` 遇到站序回退会就地截断，同一趟车在正向走廊
    和镜像走廊里截断的位置不同，算出来的速度也不同——那么「某档车的速度中位数」
    会随分析方向漂移，前后端按这个数选档就会选到不同的档（实测 K548 在
    Python 端选 K 档、网页端选 PW 档）。

    做法：两个方向各测一次，取「走廊内停站更多」的那次（截断最少、最接近全程）。
    两个方向算出的候选集合是一样的，只是顺序互换，所以结果与坐标系无关。
    """
    if not stops:
        return None
    a = _pace_one(cor, stops)
    b = _pace_one(mirror_cor(cor), stops)
    pick = a if (a and (not b or a[1] >= b[1])) else b
    return pick[0] if pick else None


def kind_pace(cor, subset):
    """一组车的旅行速度中位数。"""
    ps = sorted(p for p in (train_pace(cor, st) for st in subset.values()) if p)
    return ps[len(ps) // 2] if ps else None


def kind_buckets(pool):
    """细档：H（动车）/ Z / T / K / P（其余普速）；宽档：PW = 普速全部合并。"""
    fine = {g: {} for g in KIND_ORDER}
    for c, st in pool.items():
        fine[kind_group(c)][c] = st
    wide = {}
    for g in ('Z', 'T', 'K', 'P'):
        wide.update(fine[g])
    return fine, wide


def kind_candidates(cor, pool, target_code, min_n=5):
    """按「速度档次最接近」排序的候选样本集，最后一个必定是全池兜底。

    只按车次前缀分组不够用。D35 是动卧，跑的是京广**普**速线（实测 107 km/h），
    按前缀会落到 H 组，跟一堆 280 km/h 的京广高铁车混在一起，剖面残差 34 分、
    c 顶到上限 40；而它跟 Z 组（103 km/h）几乎同速，用 Z 组只有 2.7 分。

    所以分组仍按前缀（Z/T/K/H/P），但**给哪趟车用哪一组，看它自己在这条走廊上
    跑多快**。兰新那种真混跑也没问题：D2703 实测 154 km/h，H 组 168、Z 组 109，
    它自然还是选 H。

    Z/T/K 细分之后，某些线上某一档车太少（兰新的 K 只有 14 趟）拟合不出剖面，
    这时退到宽档 PW（Z+T+K+P 合并，35 趟），再退全池。
    """
    fine, wide = kind_buckets(pool)
    tp = train_pace(cor, pool.get(target_code))

    def _order(buckets):
        gs = [g for g in buckets if len(buckets[g]) >= min_n]
        if not gs:
            return []
        if tp:
            pc = {g: kind_pace(cor, buckets[g]) for g in gs}
            gs.sort(key=lambda g: abs((pc[g] or 1e9) / tp - 1.0))
        else:
            g0 = kind_group(target_code)
            gs.sort(key=lambda g: 0 if g == g0 else 1)
        return [(g, buckets[g]) for g in gs]

    out = _order(fine)
    if len(wide) >= min_n:
        out.append(('PW', wide))
    out.append(('*', pool))
    return out


def pick_profile(cor, pool, code, verbose=False):
    """由近及远试拟合，返回 (组名, 样本集, 剖面)。样本太少或矩阵不满秩就退下一档。"""
    cands = kind_candidates(cor, pool, code)
    if cor.get('kind_mode') == 'same':
        cands = [('*', pool)] + cands
    seen = set()
    for g, sub in cands:
        if g in seen:
            continue
        seen.add(g)
        prof = fit_profile(cor, sub, verbose=False)
        if prof:
            if verbose and g != '*':
                warn('[剖面] 按速度档次选 %s 组（%d 趟），残差 %.1f 分'
                     % (g, len(sub), prof['resid_med']))
            return g, sub, prof
    return '*', pool, None


def fit_profile(cor, stops_by_train, verbose=True):
    """拟合「自由运行剖面」：每段纯运行时分 u[i] + 每停站加减速惩罚 c。

    方程：到点(站i) − 发点(站o) = Σu[o..i] + 中间停站数 × c + Σ实际停站
    关键：实际停站项天然包含待避时间，所以待避车不会污染剖面。
    """
    n = len(cor['stations'])
    A, y = [], []
    used = 0
    for code, stops in stops_by_train.items():
        ser = stop_series(cor, stops)
        if len(ser) < 3:
            continue                      # 只有 2 站的样本约束太弱，会拉高残差
        # 排除径路异常（区间均速不可能）的样本。走廊声明了 vmax 时按 vmax 判：
        # 京广普速池里那群走京广高铁的车在这条线上「跑」出 280 km/h，
        # 它们是另一条物理线路的车，不该参与这份剖面（否则 H 档残差 34 分）。
        vlim = float(cor.get('vmax') or MAX_PLAUSIBLE_KPH)
        bad = False
        for k in range(len(ser) - 1):
            k1 = cor['stations'][ser[k][0]].get('km')
            k2 = cor['stations'][ser[k + 1][0]].get('km')
            dt = (ser[k + 1][1] - ser[k][2]) / 60.0
            if k1 is not None and k2 is not None and dt > 0 and k2 > k1:
                if (k2 - k1) / dt > vlim:
                    bad = True
                    break
        if bad:
            continue
        used += 1
        for a_i in range(len(ser) - 1):
            i0, _, d0, _, _ = ser[a_i]
            for b_i in range(a_i + 1, len(ser)):
                i1, a1, _, _, _ = ser[b_i]
                row = [0.0] * n
                for k in range(i0, i1):
                    row[k] = 1.0
                row[n - 1] = float(b_i - a_i - 1)
                dwell = sum(ser[k][3] for k in range(a_i + 1, b_i))
                A.append(row)
                y.append(a1 - d0 - dwell)
    if len(A) < n:
        return None

    # ── 有界最小二乘（active set）────────────────────────────────
    # 只约束「每段 >= 0」远远不够。60 km 的区间给 5 分钟、10 km 却给 40 分钟，
    # 这种解在数学上完全合法——误差互相抵消，残差反而更小——但物理上不可能。
    # 后果很隐蔽：所有车种的残差同号偏移（实测 K -3.9 / D -23 / T -74 / G -209 分），
    # 剖面整体高估，车次越长偏得越多，而残差中位数看着还行。
    #
    # 所以按里程给每段上下界：u >= 段长/MAX_PLAUSIBLE_KPH，u <= 段长/MIN_PLAUSIBLE_KPH。
    # 越界的段固定到边界，**然后重算其余段**，迭代到不再越界。
    # 「固定后必须重算」是关键：旧版把 20 段固定成 0.2 分后，剩下 13 段
    # 被迫吸收全部时间；事后再把退化段改回中位速度，却没有回过头的重算，
    # 于是自由段全被撑坏，Σu 比实测多出 20 多分钟。
    kms = [s.get('km') for s in cor['stations']]
    seg = [None] * (n - 1)
    for i in range(n - 1):
        k1, k2 = kms[i], kms[i + 1]
        if k1 is not None and k2 is not None and k2 > k1:
            seg[i] = k2 - k1

    # 注意单位：u 是**分钟**，seg/u 是 km/min，和 km/h 差 60 倍。
    # 这一处曾把 km/min 直接和 MAX_PLAUSIBLE_KPH 比，于是每一段都被判成「过慢」
    # 而钉在 12 km/min（= 720 km/h），剖面整体塌成一条 720 km/h 的直线。
    KPM_MAX = MAX_PLAUSIBLE_KPH / 60.0
    KPM_MIN = MIN_PLAUSIBLE_KPH / 60.0

    def _vref(u_cur):
        """参考速度（km/min）：只取物理上说得通的段，避免被坏值带偏。"""
        sp = sorted(seg[i] / u_cur[i] for i in range(n - 1)
                    if seg[i] and u_cur[i] > 0.15
                    and KPM_MIN <= seg[i] / u_cur[i] <= KPM_MAX)
        return sp[len(sp) // 2] if sp else 100.0 / 60.0

    x = solve_ls(A, y)

    # ── 弱正则：把每段拉向「统一速度」──────────────────────────────
    # 长区间样本只约束 Σu + n·c，u 和 c 可以自由互换（共线）。京广普速上
    # c 会一路顶到 -81.8 分或上限 40 分，u 随之在 12–400 km/h 之间乱跳。
    # 加一层权重极小的岭回归：u[i] ≈ seg[i]/vy、c ≈ 4 分。
    # 权重 0.5 与数据行（几十到上千分）相比微不足道，只用来破共线；
    # 有观测的段仍由数据决定，没观测的段才靠它兜住。
    W_RIDGE = 0.5
    W_STOP = 1.0
    C_PRIOR = 4.0

    def _ridge(vy):
        Ar = [row[:] for row in A]
        yr = list(y)
        for i in range(n - 1):
            if seg[i]:
                row = [0.0] * n
                row[i] = W_RIDGE
                Ar.append(row)
                yr.append(W_RIDGE * seg[i] / vy)
        row = [0.0] * n
        row[n - 1] = W_STOP
        Ar.append(row)
        yr.append(W_STOP * C_PRIOR)
        return Ar, yr

    vy = _vref(x[:n - 1])
    Ar, yr = _ridge(vy)
    xr = solve_ls(Ar, yr)
    for _ in range(3):                     # 参考速度自洽迭代
        v_new = _vref(xr[:n - 1])
        if abs(v_new - vy) < 1e-3:
            break
        vy = v_new
        Ar, yr = _ridge(vy)
        xr = solve_ls(Ar, yr)

    u = xr[:n - 1]
    c = xr[n - 1]
    pin = {}
    degen = 0
    for _ in range(16):
        vr = _vref(u)
        viol = {}
        for i in range(n - 1):
            if i in pin:
                continue
            v = u[i]
            if seg[i] is None:
                if v <= 0.15:
                    viol[i] = 0.2
                continue
            if v <= 0.15:
                viol[i] = seg[i] / vr          # 无观测约束：按参考速度分配
            elif seg[i] / v > KPM_MAX:
                viol[i] = seg[i] / KPM_MAX
            elif seg[i] / v < KPM_MIN:
                viol[i] = seg[i] / KPM_MIN
        # c（每中间停站的加减速惩罚）必须为正，而且有物理上限。
        # 负惩罚毫无意义：不封死的话每一段运行时分都被 c 抵掉，残差飙到 222 分。
        if (n - 1) not in pin:
            if c < C_MIN:
                viol[n - 1] = C_MIN
            elif c > C_MAX:
                viol[n - 1] = C_MAX
        if not viol:
            break
        for i, v in viol.items():
            if i < n - 1 and seg[i] is not None and u[i] <= 0.15:
                degen += 1
            pin[i] = v
            if i == n - 1:
                c = v
            else:
                u[i] = v      # 必须同时写回 u，否则越界值会留在结果里
        free = [i for i in range(n) if i not in pin]
        if not free:
            break
        A2, y2 = [], []
        for row, val in zip(Ar, yr):
            fx = sum(row[i] * pin[i] for i in pin)
            A2.append([row[i] for i in free])
            y2.append(val - fx)
        xx = solve_ls(A2, y2)
        for k, i in enumerate(free):
            if i == n - 1:
                c = xx[k]
            else:
                u[i] = max(xx[k], 0.2)
    u = [max(v, 0.2) for v in u]
    v_med = _vref(u)
    if verbose and degen:
        warn('[剖面] %d 段无观测约束，已按里程重分配（参考速度 %.1f km/min）'
             % (degen, v_med))

    resid = []
    for row, val in zip(A, y):
        pred = sum(row[k] * u[k] for k in range(n - 1)) + row[n - 1] * c
        resid.append(abs(pred - val))
    resid.sort()
    med = resid[len(resid) // 2] if resid else 0.0
    if verbose:
        warn('[剖面] %d 趟 / %d 观测 / %d 段，停站惩罚 c=%.2f 分，残差中位数 %.1f 分'
             % (used, len(A), n - 1, c, med))
    return {'u': u, 'c': c, 'cum': [0.0] + [sum(u[:i]) for i in range(1, n)],
            'resid_med': med, 'degenerate': degen}


def anchor_points(cor, stops_by_train, target_ser):
    """对目标车每对相邻锚点之间的每个中间站，找「实测绝对时分」。

    做法：任何一趟同时停靠锚点 i0 和中间站 i 的车，它的
    `到(i) − 发(i0)` 就是一个实测的站间走行时分。取最小值，即为该段的
    自由通过时分（停得多的车自然更慢，取最小就等于取了最快的车）。

    为什么比剖面比例准：剖面是全走廊混拟合的形状，标杆车只停两站时，
    中间十几个站全靠它插值，任何区段的偏差都整段平移。而实测时分是
    「从同一个锚点出发」，与目标车起点完全一致，不需要任何换算。

    返回 {(i0,i1): {i: (前向分钟, 后向分钟)}}，两个方向都可能为 None。
    """
    kms = [s.get('km') for s in cor['stations']]
    vmax = float(cor.get('vmax') or MAX_PLAUSIBLE_KPH)

    def _ok(ka, kb, t):
        """实测时分是否物理上说得通。走廊声明了 vmax（例如京广普速 200）时，
        走别的线路的过路车会被筛掉——否则「北京西→石家庄 60 分钟」这种
        京广高铁的样本会被当成普速的实测值，把整段插值压成一团。"""
        if ka is None or kb is None or t <= 0:
            return True
        return (kb - ka) / (t / 60.0) <= vmax

    out = {}
    for k in range(len(target_ser) - 1):
        i0 = target_ser[k][0]
        i1 = target_ser[k + 1][0]
        if i1 - i0 < 2:
            continue
        fwd, bwd = {}, {}
        for code, st in stops_by_train.items():
            ser = stop_series(cor, st)
            pos = {s[0]: s for s in ser}
            if i0 not in pos and i1 not in pos:
                continue
            for i in range(i0 + 1, i1):
                if i not in pos:
                    continue
                if i0 in pos:
                    t = pos[i][1] - pos[i0][2]
                    if t > 0 and _ok(kms[i0], kms[i], t) and (i not in fwd or t < fwd[i]):
                        fwd[i] = t
                if i1 in pos:
                    t = pos[i1][1] - pos[i][2]
                    if t > 0 and _ok(kms[i], kms[i1], t) and (i not in bwd or t < bwd[i]):
                        bwd[i] = t
        pts = {}
        for i in range(i0 + 1, i1):
            if i in fwd or i in bwd:
                pts[i] = (fwd.get(i), bwd.get(i))
        if pts:
            out[(i0, i1)] = pts
    return out


def pass_times(cor, target_ser, prof, points=None):
    """目标车在各站时刻。

    优先用「同锚点实测时分」定位中间站：前向、后向各一个估计，取二者平均；
    只有一个方向就只用那一个。没有实测的站，退到剖面比例插值。
    最后做单调性校正并夹在 (发点, 到点) 区间内。
    """
    res = {}
    for i, a, d, dw, nm in target_ser:
        res[i] = {'arr': a, 'dep': d, 'dwell': dw, 'stop': True, 'name': nm}
    cum = prof['cum'] if prof else None
    points = points or {}

    for k in range(len(target_ser) - 1):
        i0, _, d0, _, _ = target_ser[k]
        i1, a1, _, _, _ = target_ser[k + 1]
        span_t = a1 - d0
        pts = points.get((i0, i1)) or {}

        known = {}
        half = ((prof or {}).get('c') or 0) / 2.0    # 单方向的加减速修正量
        for i, (f, b) in pts.items():
            if f is not None and b is not None:
                # 双向都有时求平均可以抵消随机噪声，但「通过 vs 停车」的
                # 系统偏差不会自己抵消，两侧都要各自修正。原来这一支没修正，
                # 而下面单向的两支修正了，于是同一个站前后差半个停站惩罚
                # （京广 c=22 分时差 11 分），单调性夹一下就把
                # 北京丰台/房山东/良乡挤成同一分钟。
                est = []
                if d0 + f <= a1:
                    est.append(d0 + f - half)
                if a1 - b >= d0:
                    est.append(a1 - b + half)
                if est:
                    known[i] = sum(est) / len(est)
            elif f is not None:
                # 测量车是「进站停车」，目标车是「通过」。进站那一下减速
                # 目标车不用付，所以前向估计要往前挪半个停站惩罚。
                t = d0 + f - half
                if d0 < t < a1:
                    known[i] = t
            elif b is not None:
                t = a1 - b + half
                if d0 < t < a1:
                    known[i] = t

        # 其余站按剖面形状在「已知点」之间插值
        cum_span = (cum[i1] - cum[i0]) if cum else (i1 - i0)
        anchors = [(i0, d0)] + sorted(known.items()) + [(i1, a1)]
        for j in range(len(anchors) - 1):
            ia, ta = anchors[j]
            ib, tb = anchors[j + 1]
            for i in range(ia + 1, ib):
                if cum and cum_span > 0 and (cum[ib] - cum[ia]) > 0:
                    frac = (cum[i] - cum[ia]) / (cum[ib] - cum[ia])
                else:
                    frac = (i - ia) / max(ib - ia, 1)
                known[i] = ta + frac * (tb - ta)

        prev = d0
        for i in range(i0 + 1, i1):
            t = known.get(i)
            if t is None:
                continue
            t = max(t, prev + 0.1)
            t = min(t, a1 - 0.1)
            prev = t
            res[i] = {'arr': t, 'dep': t, 'dwell': 0.0, 'stop': False,
                      'name': cor['stations'][i]['name']}
    return res


# ────────────────────────────── 判定 ──────────────────────────────

def judge_overtaken(cor, code, target_ser, prof, points, pool_stops, tol=None):
    """谁踩了我：目标车在站里长停，别的车从它眼前通过。

    judge() 回答的是「我踩了谁」。但慢车（普速、被待避的车）永远是「被踩」那一方，
    那个方向恒为 0，报告里只剩一片踩空，什么信息都没有。这个函数补上反方向。

    判据与 judge 的嵌套不等式同源，只是角色对调：
      目标车在站 i 停 [a, d]，另一辆车在同站进站时刻 > a 且离开时刻 < d
      → 后到先走，那辆车踩了目标车。

    两个必查的前提：
      · **必须同方向**。对向车也会在同一站先后到达，但那不是越行，只是会让。
      · 对方必须经过这个站（落在它的经停区间内），否则谈不上通过。
    """
    tol = EDGE_TOL if tol is None else tol
    waits = [(i, a, d, dw, nm) for (i, a, d, dw, nm) in target_ser
             if dw >= MIN_DWELL_FOR_WAIT]
    if not waits:
        return [], []
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    t_up = target_ser[-1][0] > target_ser[0][0]
    w_idx = [w[0] for w in waits]

    hits, weak = [], []
    for other, stops in pool_stops.items():
        if other == code:
            continue
        ii = [cmap[s['station_name']] for s in stops
              if s.get('station_name') in cmap]
        if len(ii) < 2 or (ii[-1] > ii[0]) != t_up:
            continue
        if not any(min(ii) <= i <= max(ii) for i in w_idx):
            continue
        ser = stop_series(cor, stops)
        if len(ser) < 2:
            continue
        pt = pass_times(cor, ser, prof, points)
        route = '%s→%s' % (stops[0]['station_name'], stops[-1]['station_name'])
        for (i, a, d, dw, nm) in waits:
            e = pt.get(i)
            if not e:
                continue
            tin, tout = e['arr'], e['dep']
            if not (a < tin and tout < d):
                continue
            margin = min(tin - a, d - tout)
            rec = {'idx': i, 'station': nm, 'code': other, 'route': route,
                   'arr': a, 'dep': d, 'dwell': dw, 'pass': tin,
                   'other_arr': tin, 'other_dep': tout,
                   'other_dwell': tout - tin, 'margin': margin}
            if margin >= EDGE_TOL:
                # 对方不停站（通过）是最典型的越行；对方也长停则可能是双待避
                if (tout - tin) >= MIN_DWELL_FOR_WAIT:
                    rec['grade'] = 'B'
                else:
                    rec['grade'] = 'A' if margin >= 5 else 'B'
                rec['reason'] = '本车停站期间该车进站又出站（后到先走）'
                hits.append(rec)
            else:
                rec['grade'] = 'C'
                rec['reason'] = '贴窗口边界 %d 分，可能越行' % margin
                weak.append(rec)
    return hits, weak


def judge(cor, target_code, target_ser, pt, pool_stops, tol=None):
    """三重校验判定，返回 (确认踩点, 弱候选, 未定位)。

    校验一  Δ 翻转：两车共同办客站的到达时刻差 Δ 变号 → 越行必发生于该区间
    校验二  长停站签名：待避必然表现为超出正常办客的延长停站
    校验三  嵌套不等式：T到 < t通过 < T发，用于在多个长停站之间挑一个

    两种定位模式：
      · 强制定位——区间内只有一个长停站。因为越行只可能发生在车站、且被踩车
        必须停车让行，所以这个停站被逻辑强制锁定，不依赖通过时刻的估计精度。
      · 时刻定位——区间内有多个长停站，用通过时刻挑一个。

    径路否决：若候选车在该区间内停靠了走廊外的车站，说明它走的是另一条
    线路（如沪宁城际），Δ 翻转是真的，但越行不发生在目标车这条线上，不计。
    """
    tgt = {i: a for i, a, d, dw, nm in target_ser}
    tgt_idx = sorted(tgt)
    lo, hi = tgt_idx[0], tgt_idx[-1]
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    complete = bool(cor.get('complete_stations'))
    tol = EDGE_TOL if tol is None else tol

    def off_route(ser, stops, ia, ib):
        """候选车在 ia→ib 之间是否停靠了走廊外的车站。"""
        if not complete:
            return False
        # 必须按「车次自身的经停顺序」判断，不能用时刻比。
        # 时刻是按 24 小时取模的，哈尔滨西 21:33（前一天）会看起来落在
        # 次日的走廊窗口里，于是 Z238 这种从京哈方向过来的车被误判为
        # 「径路已分岔」而被整趟否决——石家庄那趟真越行就丢了。
        pos0 = pos1 = None
        for k, s in enumerate(stops):
            nm = s.get('station_name')
            if nm == ser[0][4] and pos0 is None:
                pos0 = k
            if nm == ser[-1][4]:
                pos1 = k
        if pos0 is None or pos1 is None or pos1 <= pos0:
            return False
        for k in range(pos0 + 1, pos1):
            if stops[k].get('station_name') not in cmap:
                return True
        return False

    hits, weak, notes = [], [], []
    for code, stops in pool_stops.items():
        if code == target_code:
            continue
        ser = stop_series(cor, stops)
        ser = [s for s in ser if lo <= s[0] <= hi]
        if len(ser) < 2:
            continue
        route = '%s→%s' % (stops[0]['station_name'], stops[-1]['station_name'])
        diverged = off_route(ser, stops, lo, hi)

        # Δ 样本点只用「两车都停车办客」的车站：待避站本身的到达时刻是
        # 「被让行」的瞬间，拿它算 Δ 会造出假翻转，所以必须排除。
        common = [s for s in ser if s[0] in tgt and s[0] in pt]
        delta_flip = None
        if len(common) >= 2:
            ds = [(s[0], s[1] - tgt[s[0]]) for s in common]
            for k in range(len(ds) - 1):
                if ds[k][1] < 0 <= ds[k + 1][1]:
                    delta_flip = (ds[k][0], ds[k + 1][0])
                    break

        if diverged:
            if delta_flip:
                weak.append({'idx': delta_flip[0], 'station': '(区间内)',
                             'code': code, 'route': route, 'arr': 0, 'dep': 0,
                             'dwell': 0, 'pass': 0, 'margin': 0,
                             'margin_before': 0, 'margin_after': 0,
                             'delta_flip': delta_flip, 'grade': 'C',
                             'reason': '区间内停靠走廊外车站，径路已分岔，按径路否决'})
            continue

        # 候选停站：非目标车办客站、Δ 翻转区间内部
        pool = []
        for i, a, d, dw, nm in ser:
            if i not in pt or pt[i]['stop']:
                continue
            if delta_flip is not None and not (delta_flip[0] < i < delta_flip[1]):
                continue
            if dw >= WEAK_DWELL:
                pool.append((i, a, d, dw, nm))

        if not pool:
            if delta_flip:
                notes.append((code, 'Δ翻转但区间内无长停站（可能在走廊外越行）',
                              delta_flip))
            continue

        # 强制定位：区间内唯一长停站，且通过时刻估计与窗口不能相差离谱
        forced = False
        best = None
        if len(pool) == 1 and delta_flip is not None:
            i, a, d, dw, nm = pool[0]
            tp = pt[i]['arr']
            if a - FORCED_TOL <= tp <= d + FORCED_TOL:
                forced = True
                best = (i, a, d, dw, nm, tp, a < tp < d)

        if best is None:
            for i, a, d, dw, nm in pool:
                tp = pt[i]['arr']
                if a < tp < d:
                    best = (i, a, d, dw, nm, tp, True)
                    break

        if best is None:
            # 无嵌套：只认贴在窗口边界容差内的，超出容差的根本不记
            near = []
            for i, a, d, dw, nm in pool:
                tp = pt[i]['arr']
                gap = min(abs(tp - a), abs(tp - d))
                if gap <= tol:
                    near.append((gap, i, a, d, dw, nm, tp))
            if not near:
                continue
            near.sort()
            gap, i, a, d, dw, nm, tp = near[0]
            best = (i, a, d, dw, nm, tp, False)

        i, a, d, dw, nm, tp, inside = best
        margin = min(tp - a, d - tp) if inside else -min(abs(tp - a), abs(tp - d))
        rec = {'idx': i, 'station': nm, 'code': code, 'route': route,
               'arr': a, 'dep': d, 'dwell': dw, 'pass': tp, 'margin': margin,
               'margin_before': tp - a, 'margin_after': d - tp,
               'delta_flip': delta_flip, 'forced': forced}

        if forced and dw >= MIN_DWELL_FOR_WAIT:
            rec['grade'] = 'A' if (dw >= STRONG_DWELL and inside and margin >= 3) else (
                'B' if dw >= STRONG_DWELL else 'C')
            rec['reason'] = '区间内唯一长停站，由「越行只能发生在车站」强制锁定'
            hits.append(rec)
        elif forced:
            rec['grade'] = 'C'
            rec['reason'] = '区间内唯一长停站但仅 %d 分，勉强' % round(dw)
            hits.append(rec)
        elif inside and dw >= MIN_DWELL_FOR_WAIT:
            if dw >= STRONG_DWELL and margin >= 3:
                rec['grade'] = 'A'
            elif dw >= STRONG_DWELL or margin >= 2:
                rec['grade'] = 'B'
            else:
                rec['grade'] = 'C'
            if margin < 1:
                rec['reason'] = '通过时刻贴窗口边界，余量不足 1 分'
                rec['grade'] = 'C'
            hits.append(rec)
        elif inside:
            rec['grade'] = 'C'
            rec['reason'] = '停站 %d 分，落在正常办客与待避之间' % round(dw)
            weak.append(rec)
        else:
            rec['grade'] = 'C'
            gap = min(abs(tp - a), abs(tp - d))
            rec['reason'] = ('通过时刻（约 %s）距停站窗口 %.0f 分，可能越行但超出本走廊当前精度'
                             % (hm(tp), gap))
            weak.append(rec)

    # 同一车次只保留最优的一条
    seen = set()
    for pool in (hits, weak):
        keep = []
        for r in sorted(pool, key=lambda x: ({'A': 0, 'B': 1, 'C': 2}[x['grade']],
                                             -x['dwell'])):
            if r['code'] in seen:
                continue
            seen.add(r['code'])
            keep.append(r)
        pool[:] = keep
    return hits, weak, notes


def rows_table(sts, tgt, by_idx, weak_idx, pt, lo, hi, code, start_no=None,
               head=True, tail=True):
    """逐站表格的行（markdown）。单走廊报告与拼接报告共用，避免两处逻辑分叉。

    start_no 给定时行号从 start_no 起连续编号——拼接后每段单独成表，
    用走廊内的绝对索引会出现「1,2,3 然后 27,28,29」这种跳号。
    """
    out = []
    for k, i in enumerate(range(lo, hi + 1)):
        nm = sts[i]['name']
        km = sts[i].get('km')
        km_s = '%s' % km if km is not None else '—'
        if i in tgt:
            a, d, dw = tgt[i]
            # head/tail 只对「全程首末站」成立。拼接后中间段的首末站是普通办客站，
            # 标成「始发 / 终到」会和上一段矛盾。
            if head and i == lo:
                cell = '%s 始发' % hm(d)
            elif tail and i == hi:
                cell = '%s 终到' % hm(a)
            else:
                cell = '%s/%s 停%d分' % (hm(a), hm(d), round(dw))
            res, det, plate, dws, g = '自身办客', '—', '—', '—', '—'
        else:
            cell = '通过 %s' % hm(pt[i]['arr'])
            hs = by_idx.get(i)
            ws = weak_idx.get(i)
            if hs:
                res = '**踩**'
                det = ' + '.join(h['code'] for h in hs)
                plate = '<br>'.join(h['route'] for h in hs)
                dws = '<br>'.join('%s–%s（%d分）' % (hm(h['arr']), hm(h['dep']),
                                                    round(h['dwell'])) for h in hs)
                g = '/'.join(h['grade'] for h in hs)
            elif ws:
                res = '待定'
                det = ' + '.join(h['code'] for h in ws)
                plate = '<br>'.join(h['route'] for h in ws)
                dws = '<br>'.join('%s–%s（%d分）' % (hm(h['arr']), hm(h['dep']),
                                                    round(h['dwell'])) for h in ws)
                g = 'C'
            else:
                res, det, plate, dws, g = '踩空', '—', '—', '—', '—'
        no = (start_no + k) if start_no is not None else i
        out.append('| %d | %s | %s | %s | %s | %s | %s | %s | %s |'
                   % (no, nm, km_s, cell, res, det, plate, dws, g))
    return out


def hits_detail(hits, code):
    """我踩了谁的明细。顺序由调用方给：单走廊按站序，拼接按段序。"""
    if not hits:
        return []
    L = ['## 被踩明细', '']
    for h in hits:
        L.append('**%s｜%s**（%s）' % (h['station'], h['code'], h['route']))
        L.append('')
        L.append('- 停站：%s – %s，共 %d 分（正常办客约 2–3 分，超出部分是待避）'
                 % (hm(h['arr']), hm(h['dep']), round(h['dwell'])))
        mb, ma = h['margin_before'], h['margin_after']
        if mb >= 0 and ma >= 0:
            note = '对方进站后 %.0f 分通过，距其发车还有 %.0f 分' % (mb, ma)
        elif mb < 0:
            # 强制定位时通过时刻可能落到对方停站窗口之外：结论由 Δ 翻转支撑，
            # 时刻本身有误差。写成「进站后 -3 分」会让人读不懂。
            note = ('比对方进站早 %.0f 分，在时刻误差内；该站结论由 Δ 翻转锁定，'
                    '不依赖这个时刻' % -mb)
        else:
            note = ('比对方发车晚 %.0f 分，在时刻误差内；该站结论由 Δ 翻转锁定，'
                    '不依赖这个时刻' % -ma)
        L.append('- %s 通过：约 %s（%s）' % (code, hm(h['pass']), note))
        filp = ('✓ %d→%d 站' % h['delta_flip']) if h['delta_flip'] else '—'
        mode = '强制定位（区间内唯一长停站）' if h.get('forced') else '时刻定位'
        L.append('- 校验：Δ翻转 %s｜同径路 ✓｜%s｜置信 **%s**' % (filp, mode, h['grade']))
        if h.get('reason'):
            L.append('- 说明：%s' % h['reason'])
        L.append('')
    return L


def weak_detail(weak, code):
    if not weak:
        return []
    L = ['## 待定与排除（%d 条，不静默丢弃）' % len(weak), '']
    for h in weak:
        if h['dwell'] <= 0:
            L.append('- **%s**（%s）Δ翻转区间 %d→%d 站，但%s'
                     % (h['code'], h['route'], h['delta_flip'][0], h['delta_flip'][1],
                        h.get('reason', '未能定位')))
        else:
            L.append('- **%s｜%s**（%s）停 %s–%s（%d分），%s 通过约 %s → %s'
                     % (h['station'], h['code'], h['route'], hm(h['arr']), hm(h['dep']),
                        round(h['dwell']), code, hm(h['pass']),
                        h.get('reason', '余量不足')))
    L.append('')
    return L


def taken_table(all_take):
    """谁踩了我：本车长停期间别的车进站又出站（也就是本车在待避）。"""
    if not all_take:
        return []
    L = ['## 谁踩了我（%d 趟 / %d 站）'
         % (len({h['code'] for h in all_take}), len({h['idx'] for h in all_take})), '']
    L.append('本车在这些站停得比正常办客久（≥%d 分），期间有别的车进站又出站——'
             '车迷说的「被踩」，也就是本车在待避。' % MIN_DWELL_FOR_WAIT)
    L.append('')
    L.append('| 站 | 本车停站 | 车次 | 水牌 | 对方进站–离开 | 对方停站 | 置信 |')
    L.append('|---|---|---|---|---|---|---|')
    for h in all_take:
        dw = h['other_dwell']
        od = '**通过**' if dw < 1 else '%d 分' % round(dw)
        L.append('| %s | %s–%s（%d 分） | %s | %s | %s–%s | %s | %s |'
                 % (h['station'], hm(h['arr']), hm(h['dep']), round(h['dwell']),
                    h['code'], h['route'], hm(h['other_arr']), hm(h['other_dep']),
                    od, h['grade']))
    L.append('')
    return L


def build_report(cor, target_code, target_ser, pt, hits, weak, notes, prof, day, calls,
                 snap_day=None, stale=False, taken=None, taken_weak=None, cov=None):
    taken = taken or []
    taken_weak = taken_weak or []
    sts = cor['stations']
    tgt = {i: (a, d, dw) for i, a, d, dw, nm in target_ser}
    lo, hi = min(tgt), max(tgt)
    by_idx, weak_idx = {}, {}
    for h in hits:
        by_idx.setdefault(h['idx'], []).append(h)
    for h in weak:
        weak_idx.setdefault(h['idx'], []).append(h)
    n_mid = hi - lo - 1
    n_cars = len({h['code'] for h in hits})
    n_empty = sum(1 for i in range(lo + 1, hi)
                  if i not in tgt and i not in by_idx and i not in weak_idx)
    n_pend = sum(1 for i in range(lo + 1, hi)
                 if i not in tgt and i not in by_idx and i in weak_idx)

    L = []
    A = L.append
    A('# %s 踩车分析' % target_code)
    A('')
    A('- 走廊：**%s**' % cor['name'])
    A('- 区间：**%s %s → %s %s**' % (target_ser[0][4], hm(target_ser[0][2]),
                                    target_ser[-1][4], hm(target_ser[-1][1])))
    A('- 图定日期：%s' % day)
    if cov and cov['gaps']:
        A('- 覆盖：**全程 %d 个停站，本页只分析了 %d 个（%d%%）**——'
          '以下区段未分析，不能当作「没有踩车」'
          % (cov['total'], cov['covered'], round(100.0 * cov['ratio'])))
        for g in cov['gaps']:
            seg = g['from'] if g['from'] == g['to'] else '%s → %s' % (g['from'], g['to'])
            if g.get('guess'):
                hint = ('疑似 **%s** 段（%d/%d 站同名），走廊未预置'
                        % (g['guess'], g.get('guess_hit', 0), g.get('guess_n', 0)))
            else:
                hint = '这条线还没预置，无法判定'
            A('  - %s（%d 站）：%s' % (seg, g['count'], hint))
    if snap_day and snap_day != day:
        A('- 数据快照：**%s**（复用近期快照，未按 %s 重建；跨调图时可能不准，'
          '要重建请加 `--fresh`）' % (snap_day, day))
    if stale:
        A('- ⚠️ **线路数据已更新，但车次池还是旧站表建的**：'
          '本报告可能漏掉新增站上的踩车，请先跑 `chaiche.py warm %s --fresh` 重建'
          % cor.get('_key', ''))
    n_taken = len({h['code'] for h in (taken + taken_weak)})
    n_taken_st = len({h['idx'] for h in (taken + taken_weak)})
    A('- 中间站 %d 个｜踩 **%d** 趟（%d 站）｜被踩 **%d** 趟（%d 站）｜待定 %d 站｜踩空 %d 站'
      % (n_mid, n_cars, len(by_idx), n_taken, n_taken_st, n_pend, n_empty))
    A('')
    A('## 逐站结果')
    A('')
    A('| # | 车站 | 里程 | %s | 结算 | 车次 | 水牌 | 对方停站 | 置信 |' % target_code)
    A('|---|---|---|---|---|---|---|---|---|')
    L.extend(rows_table(sts, tgt, by_idx, weak_idx, pt, lo, hi, target_code))
    A('')

    L.extend(hits_detail(sorted(hits, key=lambda x: x['idx']), target_code))
    L.extend(weak_detail(sorted(weak, key=lambda x: x['idx']), target_code))

    empty = [sts[i]['name'] for i in range(lo + 1, hi)
             if i not in tgt and i not in by_idx and i not in weak_idx]

    # 反方向：谁在本车待避期间越过它。
    # 慢车（普速、被待避的车）走的是这个方向，只报「我踩了谁」的话永远是 0 条。
    L.extend(taken_table(sorted(taken + taken_weak, key=lambda x: x['idx'])))

    if empty:
        A('## 踩空（%d 站）' % len(empty))
        A('')
        A('、'.join(empty))
        A('')

    if notes:
        A('## 未定位')
        A('')
        for code, why, iv in notes:
            A('- %s：%s（Δ 翻转区间 %d→%d 站）' % (code, why, iv[0], iv[1]))
        A('')

    A('## 数据与精度')
    A('')
    A('- 数据源：12306 内部接口（queryZ + queryByTrainNo），%s 图定' % day)
    if prof:
        tol = max(2, int(round(prof['resid_med'] / 2.0)))
        A('- 通过时刻：优先取**同锚点区间的实测站间时分**（取最快的那趟车），'
          '没有实测的站退到全长剖面比例；两端以目标车真实到发时刻钉死。'
          '剖面拟合残差中位数 %.1f 分，**单点误差约 ±%d 分**'
          % (prof['resid_med'], tol))
        if prof.get('degenerate'):
            A('- 注意：本走廊有 %d 个区段无观测约束（两端车站几乎无人停靠），已按里程重分配，'
              '这一段误差更大' % prof['degenerate'])
    A('- 本次网络请求 %d 次%s' % (calls, '（走当日缓存）' if calls == 0 else ''))
    A('')
    A('> 置信：A = 停站 ≥8 分且双向余量 ≥3 分；B = 其一满足；C = 余量不足 2 分，建议人工复核。')
    A('> 停站仅 2–3 分的按正常办客处理，不判为待避；3–5 分列「待定」。')
    return '\n'.join(L)


# ────────────────────────────── 主流程 ──────────────────────────────

def find_corridor(code, corridors, day, forced=None, reuse=0):
    """定位车次所在走廊。

    顺序：当日缓存 → （允许复用时）旧快照 → 各走廊全程探测 → 相邻段探测。
    先做全程探测，是因为绝大多数标杆车跑完整走廊，一趟调用就能命中；
    如果按走廊逐个跑完相邻段，找不到的车会把每条线的相邻段都跑一遍。
    被限流时退到最近一份快照，返回快照日期供报告标注。
    返回 (走廊, 车次内部编号信息, 请求次数, 快照日期)。
    """
    cand = [corridors[forced]] if (forced and forced in corridors) else list(corridors.values())

    def locate(payload, code):
        """池里有没有这趟车。

        不能只看 index：index 记的是 OD 探测命中的车次，而用 GTFS 建的池
        没有探测这一步（index 为空），只有 stops。两处都认，否则每次分析
        都会误判成「这趟车不在池里」而白白联网。
        """
        if not payload:
            return None
        if code in (payload.get('index') or {}):
            return payload['index'][code]
        if code in (payload.get('stops') or {}):
            return {'train_no': None, 'o_code': None, 'd_code': None}
        return None

    for cor in cand:
        payload = load_cache(cor.get('_key'), day)
        hint = locate(payload, code)
        if hint is not None:
            return cor, hint, 0, day

    if reuse > 0:
        for cor in cand:
            payload, snap = latest_cache(cor.get('_key'), day, reuse)
            hint = locate(payload, code)
            if hint is not None:
                warn('[降级] 改用 %s 的缓存定位 %s' % (snap, code))
                return cor, hint, 0, snap

    net = Net()

    def hit(f):
        return {'train_no': f[2], 'o_code': f[4], 'd_code': f[5]}

    def from_snapshot():
        for cor in cand:
            payload, snap = latest_cache(cor.get('_key'), day, max(reuse, 14))
            if payload and code in payload.get('index', {}):
                return cor, payload['index'][code], snap
        return None, None, None

    try:
        for cor in cand:                               # 第一轮：全程
            codes = [s['code'] for s in cor['stations']]
            for row in net.query_tickets(day, codes[0], codes[-1]):
                f = row.split('|')
                if len(f) > 10 and f[3] == code:
                    return cor, hit(f), net.calls, day

        for cor in cand:                               # 第二轮：相邻段
            codes = [s['code'] for s in cor['stations']]
            for i in range(len(codes) - 1):
                for row in net.query_tickets(day, codes[i], codes[i + 1]):
                    f = row.split('|')
                    if len(f) > 10 and f[3] == code:
                        return cor, hit(f), net.calls, day
            if forced:
                break
    except Blocked:
        cor, h, snap = from_snapshot()
        if h:
            warn('[限流] 定位阶段被拦截，改用 %s 的快照' % snap)
            return cor, h, net.calls, snap
        raise

    return None, None, net.calls, None


def guess_gap(names, corridors, used):
    """猜一段缺口属于哪条走廊。命中要占 60% 以上才算「算得准」。

    只按「命中最多」会被同名干线带偏：Z180 跑兰新**普**速线，站名和兰新高铁
    大量重名，猜成「兰新高铁」是错的。**猜不准就不说死**——这比猜错有用。

    返回 best 字典，`certain` 表示够不够格当结论讲；即使不 certain 也保留
    最接近的那条，好在提示里写清「最接近的 X 只对上 n/m 站」，比笼统说
    「这条线还没预置」有用得多。
    """
    n = len(names)
    best = {'key': None, 'name': None, 'hit': 0, 'n': n, 'certain': False}
    for key, cor in corridors.items():
        if key in used:
            continue
        onames = {x['name'] for x in cor['stations']}
        hit = sum(1 for nm in names if nm in onames)
        if hit > best['hit']:
            best = {'key': key, 'name': cor['name'], 'hit': hit, 'n': n,
                    'certain': False}
    best['certain'] = bool(n and best['hit'] >= 2 and best['hit'] >= 0.6 * n)
    return best


def plan_route(code, corridors, day, reuse=SNAPSHOT_REUSE):
    """把一趟车的全程停站切成若干走廊段 + 缺口。

    与网页端 engine.js 的 planRoute 是同一套 DP，两边必须切得一样，
    否则同一趟车在命令行和网页上会分段不同、踩点数也不同。

    只用**已存在**的车次池，不在分析阶段偷偷建池：建池要联网，
    不能因为"顺手拼一下"就把一次查询变成几百次请求。缺池的段如实报缺口。
    """
    pools = {}
    for key, cor in corridors.items():
        payload = load_cache(key, day)
        if payload is None and reuse > 0:
            payload, _snap = latest_cache(key, day, reuse)
        if payload and code in (payload.get('stops') or {}):
            pools[key] = payload
    if not pools:
        return None

    # 全程经停取「站数最多」的那份池——同一车次在不同池里可能截断点不同
    src = max(pools, key=lambda k: len(pools[k]['stops'][code]))
    raw = pools[src]['stops'][code]
    names = [x.get('station_name') for x in raw if x.get('station_name')]
    N = len(names)
    if N < 2:
        return None

    cover = []
    for key in pools:
        nm_set = {x['name'] for x in corridors[key]['stations']}
        ln = [0] * (N + 1)
        for i in range(N - 1, -1, -1):
            ln[i] = ln[i + 1] + 1 if names[i] in nm_set else 0
        cover.append((key, ln))

    best = [0] * (N + 1)
    pick = [None] * (N + 1)
    for i in range(N - 1, -1, -1):
        bp, bk = best[i + 1], None
        for ci in range(len(cover)):
            L = cover[ci][1][i]
            if L < 2:                       # 只有一站的段没意义，算作缺口
                continue
            v = L + best[i + L]
            if v > bp or (v == bp and bk is not None and L > bk[1]):
                bp, bk = v, (ci, L)
        best[i], pick[i] = bp, bk

    segs, i, gap_start = [], 0, -1
    while i < N:
        p = pick[i]
        if p:
            if gap_start >= 0:
                segs.append({'type': 'gap', 'start': gap_start, 'end': i - 1})
                gap_start = -1
            segs.append({'type': 'cor', 'key': cover[p[0]][0],
                         'start': i, 'end': i + p[1] - 1})
            i += p[1]
        else:
            if gap_start < 0:
                gap_start = i
            i += 1
    if gap_start >= 0:
        segs.append({'type': 'gap', 'start': gap_start, 'end': N - 1})

    used = {g['key'] for g in segs if g['type'] == 'cor'}
    for g in segs:
        g['names'] = names[g['start']:g['end'] + 1]
        g['from'] = g['names'][0]
        g['to'] = g['names'][-1]
        g['count'] = len(g['names'])
        if g['type'] == 'gap':
            g['guess'] = guess_gap(g['names'], corridors, used)
            g['has_pool'] = bool(g['guess']['key'] and g['guess']['key'] in pools)

    return {'names': names, 'segs': segs, 'covered': best[0], 'pools': pools,
            'dep': raw[0].get('start_time'), 'arr': raw[-1].get('arrive_time'),
            'source': src}


def _gap_note(g):
    """缺口的一句话解释。

    「缺一段」有三种完全不同的原因，处理办法也不同，所以必须分开说：
    ① 这条线路根本没预置 → 加走廊；
    ② 走廊预置了，但车次池里没有这趟车（被 kinds 车种隔离挡掉，或站表不含它）
       → 改走廊配置，跑 warm 没用；
    ③ 走廊和池都在，只是这一段在本走廊内经停不足 2 站 → 这段本来就不该由它算。
    """
    if g.get('why'):
        return g['why']
    gs = g.get('guess') or {}
    if not gs.get('key'):
        return '这条线还没预置，无法判定'
    base = '疑似 **%s** 段（%d/%d 站同名）' % (gs['name'], gs['hit'], gs['n'])
    if not gs.get('certain'):
        return base + '，但没有一条走廊覆盖到 60% 以上，判不了'
    if g.get('has_pool'):
        return base + '，但该段在这条走廊内经停不足 2 站，取不出一张表'
    return base + '，但该走廊的车次池里没有这趟车（多半被 `kinds` 车种隔离挡掉了）'


def build_route_report(code, plan, corridors, day, verbose=True,
                       snap_day=None, calls=0, stale=False, cache_res=None):
    """拼接版报告：按走廊分段、逐段出表，段间缺口如实留空。

    判定仍由各段自己的走廊算（`_analyze_on`），这里只负责排版——
    这样 `analyze` 的单走廊结果继续是对账基准，拼接再厚也不会污染它。
    """
    names = plan['names']
    cache_res = dict(cache_res or {})
    blocks = []

    for g in plan['segs']:
        if g['type'] == 'gap':
            blocks.append(g)
            continue
        key = g['key']
        cor = corridors[key]
        payload = plan['pools'][key]
        res = cache_res.get(key)
        if res is None:
            res = _analyze_on(code, cor, payload, payload['stops'][code], verbose)
        if res is None:
            b = dict(g)
            b.update({'type': 'gap', 'why': '该段在这条走廊内经停不足 2 站'})
            blocks.append(b)
            continue
        cmap = {x['name']: i for i, x in enumerate(res['cor']['stations'])}
        lo, hi = cmap.get(g['from']), cmap.get(g['to'])
        if lo is None or hi is None or hi <= lo:
            b = dict(g)
            b.update({'type': 'gap', 'why': '该段的站在走廊站序里不连续，取不出一张表'})
            blocks.append(b)
            continue
        # 段首向前补到「上一站之后」。行程只记停站，上一站与本段首站之间的
        # 通过站属于本段——不补的话表里会凭空缺站：G1972 徐州东(18:21 停7分)
        # 之后直接跳蚌埠南(19:06)，中间的宿州东消失了。
        # 上一站若不在本走廊（说明是别条线接进来的），补不出来，只能从本段首站起。
        join = False
        if g['start'] > 0:
            plo = cmap.get(names[g['start'] - 1])
            if plo is not None and plo < lo:
                lo = plo + 1
                join = True
        blocks.append({'type': 'cor', 'key': key, 'name': res['cor']['name'],
                       'res': res, 'lo': lo, 'hi': hi, 'join': join,
                       'from': res['cor']['stations'][lo]['name'],
                       'to': res['cor']['stations'][hi]['name'],
                       'names': g['names'],
                       'rev': (res['cor']['stations'][0]['name'] !=
                               corridors[key]['stations'][0]['name'])})

    cor_blocks = [b for b in blocks if b['type'] == 'cor']
    gap_blocks = [b for b in blocks if b['type'] == 'gap']
    if not cor_blocks:
        return None

    # ── 合并统计（跨段去重）──
    hit_st, hit_tr = {}, set()
    weak_st = set()
    take_st, take_tr = {}, set()
    all_hits, all_weak, all_take = [], [], []
    seen_hit, seen_weak, seen_take = set(), set(), set()

    def _push(dst, seen, h, with_idx=False):
        # res 是「这趟车在整条走廊」的分析，不是本段的切片。同一条走廊被切成
        # 两段时（K1162 的京广普速断成长沙→衡阳、郴州→广州白云），两段各自
        # 返回整条线的记录，直接 extend 会重复两遍。
        #
        # 键只认「站名 + 车次」，**不带 idx**：交界站会被两段各算一遍，而两段
        # 属于不同走廊、各自坐标系里的 idx 不同（G1663 的南京南同时是宁杭段的
        # 终点和京沪段的起点），带 idx 就漏去重了。
        # 只有 weak 需要带 idx —— 它的 station 是占位串「(区间内)」，不带 idx
        # 会把不同区间的待定项误删。
        k = (h.get('station'), h.get('code'), h.get('idx') if with_idx else 0)
        if k in seen:
            return
        seen.add(k)
        dst.append(h)

    n_rows = n_empty = 0
    for b in cor_blocks:
        res = b['res']
        for h in res['hits']:
            hit_st[h['station']] = 1
            hit_tr.add(h['code'])
            _push(all_hits, seen_hit, h)
        for h in res['weak']:
            weak_st.add(h['station'])
            _push(all_weak, seen_weak, h, True)
        for h in (res['taken'] + res['taken_weak']):
            take_st[h['station']] = 1
            take_tr.add(h['code'])
            _push(all_take, seen_take, h)
        tgt_i = {x[0] for x in res['ser']}
        n_rows += b['hi'] - b['lo'] + 1 - (1 if b.get('join') else 0)
        hit_i = {h['idx'] for h in res['hits']}
        weak_i = {h['idx'] for h in res['weak']}
        n_empty += sum(1 for i in range(b['lo'], b['hi'] + 1)
                       if i not in tgt_i and i not in hit_i and i not in weak_i)

    L = []
    A = L.append
    if len(cor_blocks) > 1:
        A('# %s 踩车分析（跨 %d 条线）' % (code, len(cor_blocks)))
    elif gap_blocks:
        A('# %s 踩车分析（1 条走廊 + 缺口）' % code)
    else:
        A('# %s 踩车分析' % code)
    A('')
    # 池里存的就是 HH:MM 字符串，不能再过一遍 hm()（它收的是分钟数）
    d0, a0 = plan.get('dep') or '', plan.get('arr') or ''
    span = '%s%s → %s%s' % (names[0], (' ' + d0) if ok(d0) else '',
                            names[-1], (' ' + a0) if ok(a0) else '')
    if gap_blocks:
        span = '%s → %s' % (names[0], names[-1])
    A('- 全程：**%s**' % span)
    A('- 图定日期：%s' % day)
    if gap_blocks:
        A('- 覆盖：**全程 %d 个停站，已分析 %d 个（%d%%）**——下面带 ⚠️ 的区段'
          '没有走廊，**不能当作「没有踩车」**'
          % (len(names), plan['covered'], round(100.0 * plan['covered'] / len(names))))
    A('- 中间站 %d 个｜踩 **%d** 趟（%d 站）｜被踩 **%d** 趟（%d 站）｜'
      '待定 %d 站｜踩空 %d 站'
      % (max(0, plan['covered'] - 2), len(hit_tr), len(hit_st), len(take_tr), len(take_st),
         len(weak_st - set(hit_st)), n_empty))
    A('- 分段：%s' % '　'.join(
        '%s %s→%s（%d 站）' % (chr(0x2460 + k) if k < 20 else '(%d)' % (k + 1),
                               b['from'], b['to'],
                               b['hi'] - b['lo'] + 1 - (1 if b.get('join') else 0))
        for k, b in enumerate(cor_blocks)))
    if gap_blocks:
        A('- 缺口：%d 段，共 %d 站' % (len(gap_blocks), sum(b['count'] for b in gap_blocks)))
    if snap_day and snap_day != day:
        A('- 数据快照：**%s**（复用近期快照，未按 %s 重建；跨调图时可能不准，'
          '要重建请加 `--fresh`）' % (snap_day, day))
    if stale:
        A('- ⚠️ **线路数据已更新，但车次池还是旧站表建的**：本报告可能漏掉新增站上的踩车')
    A('')
    A('## 逐站结果')
    A('')

    no = 0
    seg_no = 0
    for k, b in enumerate(blocks):
        if b['type'] == 'gap':
            A('### ⚠️ 未预置｜%s → %s（%d 站）' % (b['from'], b['to'], b['count']))
            A('')
            head = b['names'][:10]
            A('- 站：%s%s' % ('、'.join(head), ' …' if len(b['names']) > 10 else ''))
            A('- %s' % _gap_note(b))
            A('')
            continue
        res = b['res']
        seg_no += 1
        _dir = train_dir(code)
        A('### %s %s｜%s → %s' % (chr(0x2460 + seg_no - 1) if seg_no <= 20
                                  else '(%d)' % seg_no, b['name'], b['from'], b['to']))
        A('')
        pr = (res['prof'] or {}).get('resid_med')
        A('- %d 行｜剖面残差 %s 分｜踩 %d 趟（%d 站）｜被踩 %d 趟（%d 站）%s'
          % (b['hi'] - b['lo'] + 1 - (1 if b.get('join') else 0),
             ('%.1f' % pr) if pr is not None else '—',
             len({h['code'] for h in res['hits']}), len({h['idx'] for h in res['hits']}),
             len({h['code'] for h in res['taken'] + res['taken_weak']}),
             len({h['idx'] for h in res['taken'] + res['taken_weak']}),
             ('｜' + _dir) if _dir else ''))
        A('')
        tgt = {x[0]: (x[1], x[2], x[3]) for x in res['ser']}
        by_idx, weak_idx = {}, {}
        for h in res['hits']:
            by_idx.setdefault(h['idx'], []).append(h)
        for h in res['weak']:
            weak_idx.setdefault(h['idx'], []).append(h)
        A('| # | 车站 | 里程 | %s | 结算 | 车次 | 水牌 | 对方停站 | 置信 |' % code)
        A('|---|---|---|---|---|---|---|---|---|')
        L.extend(rows_table(res['cor']['stations'], tgt, by_idx, weak_idx, res['pt'],
                            b['lo'], b['hi'], code, start_no=no + 1,
                            head=(k == 0), tail=(k == len(blocks) - 1)))
        no += b['hi'] - b['lo'] + 1
        A('')

    L.extend(hits_detail(all_hits, code))
    L.extend(weak_detail(all_weak, code))
    L.extend(taken_table(all_take))

    if n_empty:
        A('## 踩空（%d 站）' % n_empty)
        A('')
        nm = []
        for b in cor_blocks:
            res = b['res']
            tgt_i = {x[0] for x in res['ser']}
            hit_i = {h['idx'] for h in res['hits']}
            weak_i = {h['idx'] for h in res['weak']}
            for i in range(b['lo'] + 1, b['hi']):
                if i not in tgt_i and i not in hit_i and i not in weak_i:
                    nm.append(res['cor']['stations'][i]['name'])
        A('、'.join(nm))
        A('')

    notes = []
    for b in cor_blocks:
        notes.extend(b['res']['notes'])
    if notes:
        A('## 未定位')
        A('')
        for c2, why, iv in notes:
            A('- %s：%s（Δ 翻转区间 %d→%d 站）' % (c2, why, iv[0], iv[1]))
        A('')

    A('## 数据与精度')
    A('')
    A('- 分段判定：每段都由该走廊**独立**算一遍（与单走廊查询同一套代码），'
      '拼接只负责排版，不重算、不插值')
    A('- 剖面残差：%s' % '｜'.join(
        '%s %s 分' % (b['name'], ('%.1f' % b['res']['prof']['resid_med'])
                      if b['res']['prof'] else '—') for b in cor_blocks))
    A('- 覆盖：全程 %d 站，已分析 %d 站；缺口 %d 段。'
      '缺口里没有实测锚点，硬插值出来的时刻没有意义，所以留空'
      % (len(names), plan['covered'], len(gap_blocks)))
    if calls:
        A('- 本次网络请求 %d 次' % calls)
    else:
        A('- 本次网络请求 0 次（走当日缓存）')
    A('')
    A('> 置信：A = 停站 ≥8 分且双向余量 ≥3 分；B = 其一满足；C = 余量不足 2 分，建议人工复核。')
    return '\n'.join(L)


def _analyze_on(code, cor, payload, tstops, verbose=True):
    """在**指定的走廊与车次池**上算一趟车的完整判定（结构化，不渲染）。

    拼接时每段都要按自己的走廊算一次，所以「算」和「画」必须分开：
    analyze() 负责定位、取池、建池，本函数只负责判定。
    """
    cor, _rev = normalize_corridor(cor, tstops)
    ser = stop_series(cor, tstops)
    if len(ser) < 2:
        return None
    gkey, gsub, prof = pick_profile(cor, payload['stops'], code, verbose)
    points = anchor_points(cor, gsub, ser)
    pt = pass_times(cor, ser, prof, points)
    if verbose and points:
        warn('[锚点] %d 段有实测，覆盖 %d 个中间站'
             % (len(points), sum(len(v) for v in points.values())))
    tol = max(EDGE_TOL, min(int(round((prof or {}).get('resid_med', 0) or 0)), TOL_CAP))
    hits, weak, notes = judge(cor, code, ser, pt, payload['stops'], tol)
    taken, taken_weak = judge_overtaken(cor, code, ser, prof, points,
                                        payload['stops'], tol)
    return {'cor': cor, 'ser': ser, 'pt': pt, 'prof': prof, 'tol': tol,
            'group': gkey, 'points': points,
            'hits': hits, 'weak': weak, 'notes': notes,
            'taken': taken, 'taken_weak': taken_weak}


def analyze(code, day=None, corridor=None, verbose=True, reuse=SNAPSHOT_REUSE,
            stitch=True):
    ensure_dirs()
    day = day or _date.today().isoformat()
    load_stations()
    corridors = load_corridors()
    if not corridors:
        raise SystemExit('corridors/ 下没有走廊定义')

    cor, hint, calls, snap_day = find_corridor(code, corridors, day, corridor, reuse)
    if cor is None:
        raise SystemExit(
            '在已知走廊里没找到 %s。\n'
            '可能是：① 该车不跑这些线路；② 走廊定义缺失。\n'
            '现有走廊：%s\n'
            '新增走廊：在 corridors/ 加一个 json（站名 + 电报码 + 顺序 + 里程）。'
            % (code, [c['name'] for c in corridors.values()]))
    if verbose:
        warn('[定位] %s 在 %s' % (code, cor['name']))

    key = cor.get('_key')
    payload = load_cache(key, snap_day or day)
    if payload is None and reuse > 0:
        payload, snap_day = latest_cache(key, day, reuse)
        if payload:
            warn('[降级] 当日快照缺失，改用 %s 的缓存（--reuse %d）' % (snap_day, reuse))
    cached_target = payload['stops'].get(code) if payload else None

    # 线路数据（lines.json）同步过之后，旧池对新站是空的，不比对就会静默漏检
    stale = False
    if payload:
        old_sig = payload.get('corr_sig')
        if old_sig and old_sig != corr_sig(cor):
            stale = True
            warn('[提示] %s 的车次池是用旧站表建的（走廊数据已更新），'
                 '新增站会显示成踩空。要准确请重建：chaiche.py warm %s --fresh'
                 % (cor['name'], key))

    # 先拿目标车本体，才能定方向、才能做建池预筛
    if cached_target:
        tstops = cached_target
    else:
        net = Net()
        tstops = net.train_stops(hint['train_no'], hint['o_code'], hint['d_code'], day)
        calls += net.calls
    if not tstops:
        raise SystemExit('拿不到 %s 的经停时刻' % code)

    cor, _ = normalize_corridor(cor, tstops)      # 方向归一
    target_ser = stop_series(cor, tstops)
    if len(target_ser) < 2:
        raise SystemExit('%s 在该走廊内经停不足 2 站，无法分析' % code)

    # 池完整性自检：建池的 OD 探测漏掉某个方向时，那个方向的车次在池里
    # 一个都没有——目标车"能踩的车"压根不存在，结果会是"一趟都没踩"，
    # 而且不会报任何错。这是最难发现的一种漏检，所以每次都要查。
    # 注意：不能拿 stop_series 判方向，它遇到站序回退就截断，反行车会被判成空。
    if payload and verbose:
        _cmap = {s['name']: i for i, s in enumerate(cor['stations'])}

        def _dir(seq):
            ii = [_cmap[s['station_name']] for s in seq
                  if s.get('station_name') in _cmap]
            if len(ii) < 2:
                return None
            return ii[-1] > ii[0]

        t_up = _dir(tstops)
        same_dir = 0
        for tc, seq in payload['stops'].items():
            if tc != code and _dir(seq) is t_up:
                same_dir += 1
        if same_dir < MIN_SAME_DIR:
            warn('[警告] %s 的池里只有 %d 趟同方向车次，判定结果会严重漏检。'
                 '这是建池时漏了该方向的 OD 探测，重建即可修复：'
                 'chaiche.py warm %s --fresh'
                 % (cor['name'], same_dir, key))

    if payload is None:
        try:
            payload = build_pool_auto(cor, day, target_ser, verbose)
            calls += payload.get('net_calls', 0)
            snap_day = day
        except Blocked:
            # 建池撞上限流：退到最近一份快照，总比直接失败好
            payload, snap_day = latest_cache(key, day, max(reuse, 14))
            if payload is None:
                raise
            warn('[限流] 建池中断，改用 %s 的缓存快照继续（时刻表通常未变）' % snap_day)
    if code not in payload['stops']:
        payload['stops'][code] = tstops

    res = _analyze_on(code, cor, payload, tstops, verbose)
    if res is None:
        raise SystemExit('%s 在该走廊内经停不足 2 站，无法分析' % code)
    cor, target_ser, pt, prof = res['cor'], res['ser'], res['pt'], res['prof']
    hits, weak, notes = res['hits'], res['weak'], res['notes']
    taken, taken_weak = res['taken'], res['taken_weak']

    cov = coverage_info(cor, tstops, load_corridors())

    # 跨走廊拼接：把全程按走廊切段。
    # 计划**总是**算（只读缓存 + 一次 DP，几十毫秒），因为它要进归档供对账；
    # 但只有「不指定走廊且没加 --single」时才用它出报告——指定了走廊就是明确只要那一段。
    plan = None
    try:
        plan = plan_route(code, corridors, day, reuse)
    except Exception as e:                    # 拼接是增值功能，坏了不能连累主流程
        plan = None
        if verbose:
            warn('[拼接] 跳过：%s' % e)
    use_plan = bool(plan) and stitch and corridor is None

    # 归档：历史运行图不可再生，必须留档。
    # 记录的是**单走廊**结果——对账脚本拿它和网页引擎比，
    # 拼接改动再多也不能动这里的口径。
    arch = os.path.join(DIR_ARCH, day.replace('-', ''))
    os.makedirs(arch, exist_ok=True)
    with open(os.path.join(arch, code + '.json'), 'w', encoding='utf-8') as fp:
        json.dump({'date': day, 'train': code, 'corridor': cor.get('_key'),
                   'target_stops': tstops, 'pool_size': len(payload['stops']),
                   'hits': hits, 'weak': weak,
                   'taken': taken, 'taken_weak': taken_weak, 'coverage': cov,
                   # 切分计划也留档：对账脚本据此比对「命令行与网页切得是否一样」，
                   # 这段和 hits 无关，不影响单走廊口径
                   'route': ([{'type': g['type'], 'key': g.get('key'),
                               'from': g['from'], 'to': g['to'], 'count': g['count']}
                              for g in plan['segs']] if plan else None),
                   'profile_resid': (prof or {}).get('resid_med')},
                  fp, ensure_ascii=False, indent=1)

    if use_plan and verbose:
        cseg = [g for g in plan['segs'] if g['type'] == 'cor']
        gseg = [g for g in plan['segs'] if g['type'] == 'gap']
        warn('[拼接] 全程 %d 站 → %d 条走廊%s'
             % (len(plan['names']), len(cseg),
                ('＋ %d 段缺口' % len(gseg)) if gseg else '（无缺口）'))

    if use_plan:
        cseg = [g for g in plan['segs'] if g['type'] == 'cor']
        gseg = [g for g in plan['segs'] if g['type'] == 'gap']
        # 单段且无缺口 = 本来就看全了，用原报告（口径与旧版完全一致）
        if len(cseg) > 1 or gseg:
            md = build_route_report(code, plan, corridors, day, verbose,
                                    snap_day=snap_day, calls=calls, stale=stale,
                                    cache_res={key: res})
            if md:
                return md

    md = build_report(cor, code, target_ser, pt, hits, weak, notes, prof, day, calls,
                      snap_day=snap_day, stale=stale,
                      taken=taken, taken_weak=taken_weak, cov=cov)
    return md


# ────────────────────────────── 走廊体检 ──────────────────────────────

def check_corridor(key, day, reuse=14):
    """检查走廊定义的质量：里程是否自相矛盾、哪些站覆盖薄弱。

    只做诊断，不改数据。目的是把「人工核对里程」从 30 个数字
    收敛到 3–5 个真正有问题的数字。
    """
    ensure_dirs()
    load_stations()
    corridors = load_corridors()
    if key not in corridors:
        raise SystemExit('没有走廊 %s，现有：%s' % (key, list(corridors)))

    cor = corridors[key]
    sts = cor['stations']
    n = len(sts)
    payload = load_cache(key, day)
    snap = day
    if payload is None:
        payload, snap = latest_cache(key, day, reuse)
    if payload is None:
        raise SystemExit('没有可用快照。先跑 warm %s --date %s' % (key, day))

    prof = fit_profile(cor, payload['stops'], verbose=False)
    stops_by_train = payload['stops']

    # 每段的最短直接观测运行时分：两端都办客、且在站序上相邻。
    # 超过走廊 vmax 的样本要排掉——京广普速池里混着走京广高铁的车，
    # 拿它们的时分当「最快实测」会得出 300 km/h 的隐含均速，
    # 体检报告就变成一片误报。
    kms = [s.get('km') for s in sts]
    vchk = float(cor.get('vmax') or MAX_PLAUSIBLE_KPH)
    best = [None] * (n - 1)
    for code, st in stops_by_train.items():
        ser = stop_series(cor, st)
        for k in range(len(ser) - 1):
            i0, _, d0, _, _ = ser[k]
            i1, a1, _, _, _ = ser[k + 1]
            if i1 != i0 + 1:
                continue
            dt = a1 - d0
            if dt <= 0:
                continue
            if kms[i0] is not None and kms[i1] is not None and kms[i1] > kms[i0]:
                if (kms[i1] - kms[i0]) / (dt / 60.0) > vchk:
                    continue
            if best[i0] is None or dt < best[i0][0]:
                best[i0] = (dt, code)

    # 覆盖：每站有多少趟车办客
    calls = [0] * n
    for code, st in stops_by_train.items():
        for i, a, d, dw, nm in stop_series(cor, st):
            calls[i] += 1

    rows, bad = [], []
    speeds = []
    for i in range(n - 1):
        k1, k2 = sts[i].get('km'), sts[i + 1].get('km')
        dk = (k2 - k1) if (k1 is not None and k2 is not None) else None
        rec = {'i': i, 'seg': '%s→%s' % (sts[i]['name'], sts[i + 1]['name']),
               'km': dk, 'dt': None, 'code': None, 'v': None, 'est': None, 'why': ''}
        if best[i]:
            rec['dt'], rec['code'] = best[i]
            if dk and rec['dt'] > 0:
                rec['v'] = dk / rec['dt'] * 60
                # 只有长区间才适合用均速判里程：短区间被加减速主导，会误判
                if dk >= 60:
                    speeds.append(rec['v'])
        rows.append(rec)

    if speeds:
        # 只用「看起来合理」的长区间均速作基准，否则被单个异常值带偏。
        # 合理带要跟着走廊的 vmax 走：原来写死 150–330，京广普速上线后
        # 没有一段落在带内，基准掉到 250 km/h，于是全线都被判「均速偏低、
        # 里程偏小」——16 处全部是误报。
        lo, hi = 0.4 * vchk, min(vchk, 330.0)
        ok = sorted(v for v in speeds if lo <= v <= hi)
        v_ref = ok[len(ok) // 2] if ok else min(250.0, vchk * 0.55)
    else:
        v_ref = min(220.0, vchk * 0.55)

    for rec in rows:
        if rec['km'] is None:
            rec['why'] = '缺里程'
            bad.append(rec)
            continue
        if rec['dt'] is None:
            rec['why'] = '无直接观测（两端都停的车没出现过）'
            continue
        if rec['v'] is None:
            continue
        rec['est'] = max(1, int(round(rec['dt'] * v_ref / 60.0)))
        if rec['v'] > 340:
            rec['why'] = '均速 %d km/h 超线路最高速，里程偏大或时刻有误' % rec['v']
            bad.append(rec)
        elif rec['v'] < min(120.0, v_ref * 0.8) and rec['km'] >= 60:
            # 「偏低」的门槛要跟着基准走。写死 120 km/h 是高铁线的口径，
            # 套到京广普速（中位 101 km/h）上，正常跑 100 的区间全被报成异常。
            # min() 保证高铁线的行为完全不变。
            rec['why'] = '均速 %d km/h 偏低，里程偏小或该段有施工限速' % rec['v']
            bad.append(rec)

    L, A = [], None
    A = L.append
    A('# 走廊体检：%s' % cor['name'])
    A('')
    A('- 站数 %d｜有里程 %d｜缺里程 %d'
      % (n, sum(1 for s in sts if s.get('km') is not None),
         sum(1 for s in sts if s.get('km') is None)))
    A('- 快照 %s，池内 %d 趟' % (snap, len(stops_by_train)))
    if prof:
        A('- 剖面残差中位 %.1f 分，停站惩罚 %.2f 分' % (prof['resid_med'], prof['c']))
    if speeds:
        A('- 区间均速中位 %d km/h（作为反推里程的基准）' % v_ref)
    else:
        A('- 没有可直接测量运行时分的小区间，无法反推里程')
    A('')

    if bad:
        A('## 需人工核对（%d 处）' % len(bad))
        A('')
        A('| 区间 | 最快实测 | 依据车次 | 现有里程 | 隐含均速 | 反推里程 | 问题 |')
        A('|---|---|---|---|---|---|---|')
        for r in bad:
            A('| %s | %s | %s | %s | %s | %s | %s |'
              % (r['seg'],
                 ('%d 分' % r['dt']) if r['dt'] else '—',
                 r['code'] or '—',
                 r['km'] if r['km'] is not None else '缺',
                 ('%d' % r['v']) if r['v'] else '—',
                 ('%d km' % r['est']) if r['est'] else '—',
                 r['why']))
        A('')
        A('> 「反推里程」= 最快实测时分 × 全线均速中位。它与现有里程差得越多，'
          '这处里程越可疑。不必全改，先把差 30% 以上的改掉。')
        A('')

    weak = [(sts[i]['name'], calls[i]) for i in range(n) if calls[i] <= 2]
    if weak:
        A('## 覆盖薄弱站（办客车次 ≤2，剖面在该处近乎无约束）')
        A('')
        A('、'.join('%s(%d)' % (nm, c) for nm, c in weak))
        A('')
        A('> 这些站的相邻段只能靠外插，是插值误差的主要来源。'
          '若该站确实没什么车停，属客观现实，不必处理。')
        A('')

    noobs = [r['seg'] for r in rows if r['dt'] is None]
    if noobs:
        A('## 无直接观测的区间（%d 处）' % len(noobs))
        A('')
        A('、'.join(noobs))
        A('')
    return '\n'.join(L)


def draft_corridor(code, frm, to, key=None, day=None):
    """按一趟车自动起草走廊定义：站序、电报码全部自动填，里程留空待补。

    这是新增线路最省事的入口——只要找到一趟站站停的车，它的经停序列
    基本就是走廊的站序。
    """
    ensure_dirs()
    day = day or _date.today().isoformat()
    n2c = load_stations()
    a, b = n2c.get(frm), n2c.get(to)
    if not a or not b:
        raise SystemExit('站名认不出：%s / %s（用 12306 里的规范全名）' % (frm, to))

    net = Net()
    pick = None
    for row in net.query_tickets(day, a, b):
        f = row.split('|')
        if len(f) > 10 and f[3] == code.upper():
            pick = f
            break
    if pick is None:
        raise SystemExit('%s 不在 %s→%s 的车次列表里。2026 年车次号会易主，'
                         '先用站站查询确认它现在跑哪条线。' % (code, frm, to))

    stops = net.train_stops(pick[2], pick[4], pick[5], day)
    if not stops:
        raise SystemExit('拿不到 %s 的经停时刻' % code)

    stations = []
    for s in stops:
        nm = s.get('station_name')
        stations.append({'name': nm, 'code': n2c.get(nm), 'km': None})

    key = key or (code.lower() + '_corridor')
    obj = {'name': '%s（%s 起草）' % ('→'.join([frm, to]), code),
           'stations': stations,
           'extra_probes': [],
           'complete_stations': False,
           'km_note': '里程全部为空：由 %s 的经停序列起草，需人工补里程' % code}
    p = os.path.join(DIR_COR, key + '.json')
    if os.path.exists(p):
        raise SystemExit('%s 已存在，换个 --key' % p)
    with open(p, 'w', encoding='utf-8') as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=1)

    L = ['# 走廊草稿已生成：%s' % p,
         '',
         '- 站数 %d（按 %s 的经停顺序）' % (len(stations), code),
         '- 电报码已全部自动填好',
         '- **里程全部为空**，需要补：不影响剖面拟合，但会影响 '
         '"退化段重分配" 和 "400 km/h 合理性筛除"',
         '',
         '## 下一步',
         '',
         '1. 检查站序是否齐全（这趟车若跳站，跳过的站不会出现在草稿里）',
         '2. 补里程：可以先只填起点 0 和终点总里程，其余留空，先跑起来',
         '3. 加 `extra_probes`：这条线中途汇入的支线，否则会漏掉跨线车',
         '4. `python chaiche.py warm %s` 预热，再 `check %s` 看哪些里程自相矛盾'
         % (key, key)]
    return '\n'.join(L)


# ────────────────────────────── CLI ──────────────────────────────

def main(argv):
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(__doc__)
        return 0
    cmd = argv[0]

    def opt(name, default=None):
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return default

    if cmd == 'stations':
        n2c = load_stations(refresh='--refresh' in argv)
        print('车站 %d 个' % len(n2c))
        return 0

    if cmd == 'corridors':
        for k, c in load_corridors().items():
            print('%-12s %-14s %3d 站  %s → %s'
                  % (k, c['name'], len(c['stations']),
                     c['stations'][0]['name'], c['stations'][-1]['name']))
        return 0

    if cmd == 'check':
        if len(argv) < 2:
            print('用法: chaiche.py check <走廊key> [--date YYYY-MM-DD] [--out FILE]')
            return 2
        key = argv[1]
        day = opt('--date') or _date.today().isoformat()
        md = check_corridor(key, day, int(opt('--reuse') or 14))
        out = opt('--out')
        if out:
            d = os.path.dirname(os.path.abspath(out))
            if d:
                os.makedirs(d, exist_ok=True)
            with open(out, 'w', encoding='utf-8') as fp:
                fp.write(md)
            print('已写入 %s' % out)
        else:
            print(md)
        return 0

    if cmd == 'maintain':
        # 保鲜：只重建「最旧且超期」的那一条，一次一条，绝不批量重建
        day = opt('--date') or _date.today().isoformat()
        load_stations()
        cors = load_corridors()
        if not cors:
            print('corridors/ 下没有走廊定义')
            return 2
        # 参考日取「今天」与「已有快照中最新的一天」的较大者：
        # 次日的图定常在前一晚就建好了，不能让未来日期的快照被当成不存在。
        ref = day
        if os.path.isdir(DIR_CACHE):
            for n in os.listdir(DIR_CACHE):
                try:
                    d = _date.fromisoformat(n)
                except ValueError:
                    continue
                if d > _date.fromisoformat(ref):
                    ref = d.isoformat()
        rows = []
        for k, c in cors.items():
            p, snap = latest_cache(k, ref, 3650)
            if p is None:
                rows.append((k, c, 10 ** 6, None, 0))
            else:
                rows.append((k, c, max(0, _age_days(ref, snap)), snap,
                             len(p.get('stops') or {})))
        rows.sort(key=lambda x: -x[2])
        print('走廊快照鲜度（基准日 %s，阈值 %d 天）：' % (ref, SNAPSHOT_STALE))
        for k, c, a, snap, n in rows:
            print('  %-10s %-10s 最新快照 %s   %s  池内 %d 趟'
                  % (k, c['name'], snap or '无', ('%d 天前' % a) if a < 10 ** 6 else '从未建池', n))
        k, c, a, snap, n = rows[0]
        if a < SNAPSHOT_STALE:
            print('全部在 %d 天以内，本次无需重建。' % SNAPSHOT_STALE)
            return 0
        print('最旧的是 %s（%s），开始重建…' % (k, ('%d 天' % a) if a < 10 ** 6 else '从未建池'))
        try:
            payload = build_pool_auto(c, day)
        except Blocked as e:
            warn('[限流] 重建被拦截：%s（下次再试，旧的仍可继续用）' % e)
            return 3
        print('重建完成：%s %s，池内 %d 趟，请求 %d 次'
              % (k, day, len(payload.get('stops') or {}), payload.get('net_calls', 0)))
        return 0

    if cmd == 'draft':
        if len(argv) < 2:
            print('用法: chaiche.py draft <车次> --from <起点站> --to <终点站> '
                  '[--key 走廊key] [--date YYYY-MM-DD]')
            return 2
        code = argv[1].upper()
        frm, to = opt('--from'), opt('--to')
        if not frm or not to:
            print('必须给 --from 和 --to（走廊两端站名）')
            return 2
        try:
            print(draft_corridor(code, frm, to, opt('--key'), opt('--date')))
        except Blocked as e:
            warn('[限流] %s' % e)
            return 3
        return 0

    if cmd == 'warm':
        key = argv[1] if len(argv) > 1 and not argv[1].startswith('--') else None
        day = opt('--date') or _date.today().isoformat()
        fresh = '--fresh' in argv
        from_gtfs = '--from-gtfs' in argv
        if fresh and not key:
            print('--fresh 必须指定走廊，避免一次重建全部（必撞限流）：')
            print('  chaiche.py warm jinghu --fresh')
            return 2
        load_stations()
        for k, c in load_corridors().items():
            if key and k != key:
                continue
            if not fresh and not from_gtfs and load_cache(k, day):
                print('%s: 已有 %s 缓存' % (k, day))
                continue
            if from_gtfs:
                build_pool_from_gtfs(c, day)
                continue
            if fresh:
                print('%s: --fresh，覆盖重建 %s 的缓存' % (k, day))
            build_pool_auto(c, day)
        return 0

    if cmd == 'sync':
        # 线路数据（站表/里程/分岔点）自动同步；车次仍由 warm 建池
        import subprocess
        args = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             'import_lines.py'), '--sync']
        for f in ('--check', '--dry-run'):
            if f in argv:
                args.append(f)
        return subprocess.call(args)

    if cmd == 'analyze':
        if len(argv) < 2:
            print('用法: chaiche.py analyze <车次> [--date YYYY-MM-DD] [--corridor KEY] '
                  '[--out FILE] [--delay 秒] [--reuse 天数] [--fresh] [--single]')
            print('  默认复用近 %d 天的快照（秒回、几乎不耗请求）；'
                  '要按当日在网络里重建池，加 --fresh' % SNAPSHOT_REUSE)
            print('  默认跨走廊拼接（长途车按走廊切段、逐段出表、缺口留空）；'
                  '--corridor 或 --single 则只看单条走廊')
            return 2
        code = argv[1].upper()
        global DELAY
        try:
            DELAY = float(opt('--delay') or DELAY)
        except ValueError:
            pass
        reuse = int(opt('--reuse') or SNAPSHOT_REUSE)
        if '--fresh' in argv:
            reuse = 0
        try:
            md = analyze(code, opt('--date'), opt('--corridor'),
                         verbose='--quiet' not in argv,
                         reuse=reuse, stitch=('--single' not in argv))
        except Blocked as e:
            warn('[限流] %s' % e)
            warn('提示：默认已复用近期快照，通常不会联网建池；若加了 --fresh，'
                 '请等 10–20 分钟再试，或用 --delay 0.6 放慢。')
            return 3
        out = opt('--out')
        if out:
            d = os.path.dirname(os.path.abspath(out))
            if d:
                os.makedirs(d, exist_ok=True)
            with open(out, 'w', encoding='utf-8') as fp:
                fp.write(md)
            print('已写入 %s' % out)
        else:
            print(md)
        return 0

    print('未知命令: %s' % cmd)
    return 2


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except Blocked as e:
        warn('[限流] %s' % e)
        sys.exit(3)
    except KeyboardInterrupt:
        sys.exit(130)
