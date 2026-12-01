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
from datetime import date as _date, datetime, timedelta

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
T_CLOCK_TOL = 240          # 同站到发异常抹平容差（防 GTFS 脏终到站如 V972@青岛北 -31m / C827@奎屯 -50m 捏造幽灵长停）
T_LEG_TOL = 120            # 站间跨零点推进容差（消除 20–24h 跨零点区间负历时，如 Z112/N145/N147）
TOL_CAP = 10                # 判定容差上限：剖面残差再大也不超过这个值。
                            # 残差几百意味着剖面本身不可信，此时放大容差只会把
                            # 判定变成一锅粥；通过时刻该靠「实测锚点」（±2 分），
                            # 而不是靠一个烂剖面的误差估计。
FORCED_TOL = 15             # 强制定位时，通过时刻估计允许偏离停站窗口的最大分钟数
MAX_PLAUSIBLE_KPH = 400     # 区间均速上限，超出说明里程表与实际径路不符
MIN_PLAUSIBLE_KPH = 12      # 区间均速下限，低于此说明拟合把时间堆到了别的段上
# C-32（2026-11-24）：剖面残差 P90 超过这个值＝低置信走廊，页面标「仅供参考」，
# 且负余量的纯通过式事件按待定处理。build_site.py 的 lowConf 用同一个常量。
#
# C-32b（2026-11-26）：C-32 的**降级判据**从「走廊级 profP90」换成「站级 |d|」。
# 走廊 profP90 是全走廊混拟合的残差，只能说明这条走廊整体难拟合；真正决定
# 某一条记录可不可信的是**这一站**的推算误差。留一法 6,423 站实测（池 2026-11-23）：
#   |d| 2–5    P90 0.80   超容差 3 分 1.7%
#   |d| 5–10   P90 1.64   2.5%
#   |d| 10–20  P90 4.34   23.0%
#   |d| 20–30  P90 12.20  64.8%
#   |d| >=30   P90 31.02  84.2%
#   |d| 缺失(单腿/纯剖面)  P90 6.43  52.8%
# 单调关系极强，10 分是「P90 刚超过 3 分容差」的拐点（10–12 档 P90 3.20）。
# C-32b（2026-11-29 Step 2 升级）：站级低置信降待定判据（全网 124 走廊 5 折零泄漏标定，n=4,545）。
# 取代旧版双腿分歧 |d|，改用新引擎在线产出的两个独立可观测量：
#   · ex_tot >= +10.0 分（单侧正超额，严禁取绝对值——保护直达标杆车如 Z15@长春 ex_tot=-89.9m）
#   · iqr_min >= 3.0 分（多供体纯运比四分位距 × 纯运行跨度，高离散段）
# 注：回退纯 prof_als_c（iqr_min=None）的高速/混跑 P90 仅 1.18–1.30 分，不再一刀切降级。
C32_EX_TOT = 10.0           # 站所在跨度在线单侧超额 >= 此值（分）→ 负余量纯通过式降待定
C32_IQR_MIN = 3.0           # 多供体纯运比离散度 >= 此值（分）→ 负余量纯通过式降待定
LOW_CONF_P90 = 5

# C-24 恢复通道（2026-11-24）：出站分岔但进站段能证明两车同线时，越行发生在
# 分歧之前，不能按「不同股道」排除。下面两个门槛用来挡「站名交集假象」
# （短区间判不出速度、两车从没同过站，仅凭站名表巧合被判成同线）。
C24_MIN_SPAN_KM = 50.0      # 两车在本走廊的共同起跑段至少这么长
C24_MIN_COMMON = 2          # 或本站之前共同停靠过至少这么多站

# Step 2 新推算引擎常量（prof_als_c + med_ex12_c，2026-11-29 取代 C-35a/C-37/C-38b/C-40 五层补丁）：
ALS_HUBER_DELTA = 4.0       # Huber-IRLS 抗隐停离群段残差阈值（分）
ALS_ROUNDS = 4              # 双线性交替最小二乘（u, c ↔ 车速因子 α_t）轮数
ALS_ALPHA_MIN = 0.65        # 车速因子下限（相对走廊中位车速）
ALS_ALPHA_MAX = 1.55        # 车速因子上限
ALS_LAM_ALPHA = 10.0        # 单车 α_t 弱岭正则（防止单短段车过拟合）
MED_MIN_N = 3               # med_ex12_c 纯运比中位数最小供体数（n<3 回退 prof_als_c）
MED_EX_MAX = 12.0           # 供体半段隐停过滤门槛：|pure - α_d * u| <= 12 分
# 历史兼容常量（供只读评估脚本按需引用）
PASS_W_FWD = 0.70
C37_MAX_OVER = 0.10
C37_OVER_MIN = 5.0
PASS_OVER_MIN = 11.0
PASS_OVER_PCT = 0.08
PASS_SINGLE_MIN = 6.0
PASS_SINGLE_PCT = 0.08
# C-20b/C-20c（2026-11-28）：短途待避长停 / 密集停站起停损耗 / 离廊绕行单线子段恢复通道。
# 全网 124 走廊实测：0.60 纯运行均速救回 23 趟、0.65 巡航均速（扣 3.5 分/中停起停损耗）
# 救回 27 趟、离廊单线子段切片救回 17 趟，全部为真实本线车，0 并行普速串线。
C20_RUN_RATIO = 0.60        # C-20b 扣除中间停站后的纯运行均速恢复门槛（× ref）
C20_CRUISE_RATIO = 0.65     # C-20c 扣除中间停站与起停加减速损耗后的纯巡航均速门槛（× ref）
C20_STOP_LOSS = 3.5         # C-20c 单次中间停站加减速起停损耗常数（分）
C20_SLICE_UNIQ_RATIO = 0.70 # C-20c 离廊切片无单线站但有唯一线站对时的旅行速度恢复门槛（× ref）
# C-40（corridor_ceiling）已于 2026-11-29 Step 2 整体退役（med_ex12_c 下仅触发 0.52% 且存在多停过扣）。


def segment_speed_limit(cor):
    """区间均速物理上限：剖面拟合 / 实测锚点 / 站间时分筛样本用。

    2026-11-06 用户裁决：**与 C-19 的 `vmax` 解耦**，不再共用一个字段。

    · `vmax`      = C-19 线路归属判据的上限，口径是走廊首末站之间的
                    **旅行速度（含停站）**，2026-11-06 起写 with 池 P95×1.10 校准值；
    · `vmax_seg`  = 这里用的**区间均速（不含停站）**上限，天然高于旅行速度，
                    还兼着「剔除只共站名的跨线车」的活（京广普速里的 G 车）。

    若两者共用，把 P95 旅行速度（如 shenda 90）拿去卡区间均速会误杀正常车
    （实测 9 条走廊剖面拟合失败）。未声明 `vmax_seg` 的走廊按历史行为
    回退到 `vmax`，再回退到 MAX_PLAUSIBLE_KPH。
    """
    v = cor.get('vmax_seg')
    if v is not None:
        return float(v)
    return float(cor.get('vmax') or MAX_PLAUSIBLE_KPH)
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
ACTIVE_WINDOW_BEFORE = 3    # 活跃图定并集：基准日前覆盖天数
ACTIVE_WINDOW_AFTER = 14    # 活跃图定并集：基准日后覆盖天数（合计 18 天，涵盖周末/高峰图定且不拉入春运临客）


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


# ─────────────────────── C2-B-GEO 径路证据（站级）───────────────────────
# 由 tools/build_route_evidence.py 离线生成，前端用同一份语义
# （site/data/route_evidence.js）。只收录「该事件键下全部记录都是 grade=C 且
# 非 forced、且通过方的 GTFS shape 距该站 >2000 m」的键 —— 即「这趟车根本
# 不经过这个站」，事件是走廊站名插值出来的虚构通过。
#
# 三条硬约束，缺一不可：
#   1. 只查表，不解析 shapes.txt（201 MB，浏览器端不可能现算）；
#   2. 证据的数据日必须等于本次车池的日期，不匹配一律不启用（宁漏不错）；
#   3. 只对 grade=C 且非 forced 记录生效，A/B/forced 永不因径路证据消失。
_ROUTE_EV = None
_ROUTE_EV_PATH = os.path.join(DIR_DATA, 'route_evidence.json')
# 生成证据时必须关掉过滤，否则会「自证」：用已被过滤的事件去造下一版证据。
# tools/build_route_evidence.py 在扫描前把它置 False。
ROUTE_FILTER_ENABLED = True


def route_evidence():
    """懒加载并索引径路证据；文件缺失/损坏时返回空索引（等同不启用）。"""
    global _ROUTE_EV
    if _ROUTE_EV is None:
        idx, idx_strong, meta = {}, {}, {}
        try:
            with open(_ROUTE_EV_PATH, encoding='utf-8') as fp:
                raw = json.load(fp)
            meta = raw.get('meta') or {}
            for src_key, dst in (('excl', idx), ('excl_strong', idx_strong)):
                for ck, by_train in (raw.get(src_key) or {}).items():
                    d = {}
                    for tr, pairs in by_train.items():
                        m = {}
                        for st, dw in pairs:
                            m.setdefault(st, set()).add(dw)
                        d[tr] = m
                    dst[ck] = d
        except Exception:
            idx, idx_strong, meta = {}, {}, {}
        _ROUTE_EV = {'idx': idx, 'idx_strong': idx_strong, 'meta': meta}
    return _ROUTE_EV


def route_excluded(cor_key, pool_day, passer, dweller, station, rec):
    """该条记录是否被径路证据否决（C2-B-GEO / C2-B-GEO-STRONG）。

    passer  = 造成「通过」的那趟车（hits/weak 是本车，taken 是对方车）
    dweller = 在该站停站让行的那趟车
    规则分层：
      1. excl_strong：通过方未停该站、shape 质量合格、站坐标全网自证 <=500m 且轨迹偏离 >2km → 覆盖全等级（A/B/C/forced）；
      2. excl：原 C2-B-GEO 口径 → 仅对 grade=C 且非 forced 生效。
    """
    if not ROUTE_FILTER_ENABLED:
        return False
    if not (cor_key and passer and dweller and station):
        return False
    ev = route_evidence()
    if (ev['meta'] or {}).get('data_day') != pool_day:
        return False
    ms = (ev['idx_strong'].get(cor_key) or {}).get(passer)
    if ms and dweller in (ms.get(station) or ()):
        return True
    if rec.get('grade') != 'C' or rec.get('forced'):
        return False
    m = (ev['idx'].get(cor_key) or {}).get(passer)
    if not m:
        return False
    return dweller in (m.get(station) or ())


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
    """车种过滤（**已废止字母判断**，2026-11-06 用户裁决 A）。

    原实现按 `kinds` 白/黑名单读车次首字母（`DGC` / `!G` 等）隔离高铁与普速。
    国铁 2026 版《列车车次编排规定》分两批重定义字头（12 月下旬 T/K 从普速字头
    翻转为动车组字头），按首字母判断车种会确定性失效。
    `CONTRACT.md` C-19 已改为「线路归属不得读取车次首字母」，改由
    `_line_pace_ok()` 的 `vmax` 上限 / 参考速度下限承担线别隔离。

    保留函数签名是为了不漏改 4 个调用点（`:531` `:659` `:2303`、
    `build_site.py:237`）；`kinds` 字段作为历史配置保留，判定代码不读取。
    JS 同源实现见 `site/engine.js kindOk()`。
    """
    return bool(code)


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


# 建池时额外并入的第二个 GTFS 包（可选）。用来补新包漏掉的图定车次：
# 只补「新包里完全没有这个车次号」的，同一车次号一律以新包为准。
GTFS_EXTRA = None


def set_gtfs_extra(path):
    """命令行设副包路径；传 None 关掉并集。"""
    global GTFS_EXTRA
    GTFS_EXTRA = path or None
    return GTFS_EXTRA


def load_renumber_map():
    """读取最新的 12306 新旧车次对照表，返回 {旧号: 新号}。

    用途：
      1. 跨改号窗口做 GTFS 副包并集时，拦截第一批已被改号替换的旧车次（K/T/Z/纯数字），
         避免同一趟普速列车以新旧两个车次号同时入池造成重复计数；
      2. 打包进 site/data/rail.js 供前端搜旧号自动跳转/提示新号。
    """
    d = os.path.join(DIR_DATA, 'train_prefix_map')
    if not os.path.isdir(d):
        return {}
    cands = sorted(f for f in os.listdir(d)
                   if f.startswith('train_prefix_map_') and f.endswith('.json'))
    if not cands:
        return {}
    try:
        obj = json.load(open(os.path.join(d, cands[-1]), encoding='utf-8'))
        out = {}
        for row in obj.get('data') or []:
            o = (row.get('old') or '').strip().upper()
            n = (row.get('new') or '').strip().upper()
            if o and n and o != n:
                out[o] = n
        return out
    except Exception:
        return {}


def _code_prefix(code):
    if not code:
        return ''
    ch = code[0]
    return ch if ch.isalpha() else '#'


def _extra_code_blocked(code, main_prefixes, old_map):
    """副包并集防重复守卫：判断副包里的 code 是否属于已被新图改号淘汰的旧车次。"""
    if not code:
        return True
    if code in old_map:
        return True
    # 主包已切新字头（出现 V/N 且不含 K/T/纯数字）时，拦截副包里所有旧普速字头
    post_batch1 = (('V' in main_prefixes or 'N' in main_prefixes)
                   and not (main_prefixes & {'K', 'T', '#'}))
    if post_batch1 and _code_prefix(code) in ('K', 'T', '#'):
        return True
    return False


def _parse_gtfs_active(path, day, single_day=False):
    """一次性解析 GTFS zip，按「活跃图定并集」（默认 [day-3, day+14]）或单日提取全网车次。

    返回 (by_code, sched_meta, stats, prefixes)：
      - by_code: {code: [(recs, on_day, n_win_days, has_shape), ...]}
      - sched_meta: 仅收录「基准日不开、但窗口内活跃」的车次 {code: {'tag': 'window', 'next': 'MM-DD', 'days': int}}
      - stats: {'trips': 活跃 trip 数, 'window': [w0_iso, w1_iso] 或 None}
      - prefixes: 本包活跃车次出现过的首字母集合（数字归 '#'）
    """
    import csv
    import io
    import zipfile

    d0 = _date.fromisoformat(day)
    ymd = day.replace('-', '')
    w0_d = d0 - timedelta(days=ACTIVE_WINDOW_BEFORE)
    w1_d = d0 + timedelta(days=ACTIVE_WINDOW_AFTER)
    w0 = w0_d.strftime('%Y%m%d')
    w1 = w1_d.strftime('%Y%m%d')

    zf = zipfile.ZipFile(path)

    def rows(fn):
        with zf.open(fn) as fp:
            yield from csv.DictReader(
                io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))

    svc_dates = {}
    for r in rows('calendar_dates.txt'):
        if r.get('exception_type', '1') != '1':
            continue
        svc_dates.setdefault(r['service_id'], set()).add(r['date'])

    active_svc = {}     # svc -> (on_day, sorted_win_dates)
    for svc, ds in svc_dates.items():
        on_day = ymd in ds
        if single_day:
            if on_day:
                active_svc[svc] = (True, [ymd])
        else:
            wd = sorted(x for x in ds if w0 <= x <= w1)
            if wd:
                active_svc[svc] = (on_day, wd)

    if not active_svc:
        raise SystemExit('GTFS 的日历里没有 %s%s 这一天（覆盖范围有限，换用爬取方式）'
                         % (day, '' if single_day else ' 及近 18 日窗口'))

    stop_name = {r['stop_id']: r['stop_name'] for r in rows('stops.txt')}
    trip_meta = {}      # tid -> (svc, code, has_shape)
    code_dates = {}     # code -> set of window dates
    code_onday = set()
    prefixes = set()
    for r in rows('trips.txt'):
        svc = r['service_id']
        if svc not in active_svc:
            continue
        code = (r.get('trip_short_name') or '').strip()
        if not code:
            continue
        has_shape = bool((r.get('shape_id') or '').strip())
        trip_meta[r['trip_id']] = (svc, code, has_shape)
        on_d, wd = active_svc[svc]
        if on_d:
            code_onday.add(code)
        code_dates.setdefault(code, set()).update(wd)
        prefixes.add(_code_prefix(code))

    per = {}
    for r in rows('stop_times.txt'):
        tid = r['trip_id']
        if tid not in trip_meta:
            continue
        per.setdefault(tid, []).append(
            (int(r['stop_sequence']), stop_name.get(r['stop_id']),
             (r['arrival_time'] or '').strip(), (r['departure_time'] or '').strip()))

    def _hm(t):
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

    by_code = {}
    for tid, seq in per.items():
        svc, code, has_shape = trip_meta[tid]
        on_d, wd = active_svc[svc]
        seq.sort()
        recs = []
        for _, nm, a, d in seq:
            if nm is None:
                continue
            aa, dd = _hm(a), _hm(d)
            if aa == '----' and dd == '----':
                continue
            recs.append({'station_name': nm, 'arrive_time': aa, 'start_time': dd})
        if len(recs) >= 2:
            by_code.setdefault(code, []).append((recs, on_d, len(wd), has_shape))

    sched_meta = {}
    for code, ds in code_dates.items():
        if code in code_onday:
            continue
        sd = sorted(ds)
        nxt = next((x for x in sd if x >= ymd), sd[-1] if sd else None)
        nxt_s = (nxt[4:6] + '-' + nxt[6:]) if nxt else None
        sched_meta[code] = {'tag': 'window', 'days': len(sd), 'next': nxt_s}

    stats = {'trips': len(per),
             'window': None if single_day else [w0_d.isoformat(), w1_d.isoformat()]}
    return by_code, sched_meta, stats, prefixes


def _pick_corridor_stops(cor, by_code, sched_meta):
    """从已解析的全网车次集合中挑出属于 cor 的车次（≥2 站）。

    同一车次号对应多条 trip 时，优先：基准日开行 > 走廊内停站多 > 窗口活跃天数多 > 有 shape。
    """
    names = {s['name'] for s in cor['stations']}
    stops, sched, dropped, wrongk = {}, {}, 0, 0
    for code, cand_list in by_code.items():
        if not kind_ok(cor, code):
            wrongk += 1
            continue
        best_key = None
        best_recs = None
        for recs, on_d, n_days, has_shape in cand_list:
            n_cor = sum(1 for x in recs if x['station_name'] in names)
            if n_cor < 2:
                continue
            k = (1 if on_d else 0, n_cor, n_days, 1 if has_shape else 0, len(recs))
            if best_key is None or k > best_key:
                best_key = k
                best_recs = recs
        if best_recs is None:
            dropped += 1
            continue
        stops[code] = best_recs
        if code in sched_meta:
            sched[code] = dict(sched_meta[code])
    return stops, sched, {'dropped': dropped, 'wrongk': wrongk}


def _gtfs_build(path, day, cor, verbose=False, single_day=False):
    """从一个 GTFS 包里算出「车次号 → 走廊内经停」（兼容旧单走廊调用）。"""
    by_code, sched_meta, stats, _ = _parse_gtfs_active(path, day, single_day=single_day)
    stops, _sched, st2 = _pick_corridor_stops(cor, by_code, sched_meta)
    return stops, {'trips': stats['trips'], 'dropped': st2['dropped'], 'wrongk': st2['wrongk']}


def warm_all_from_gtfs(cors, day, single_day=False, inject_virtual=True, verbose=True):
    """一次性解析 GTFS 包并重建全部走廊车次池（0 网络请求，比逐走廊快 ~40 倍）。

    默认启用「活跃图定并集」模式（[day-3, day+14] 18 天窗口）与 GTFS 副包防改号重复守卫，
    并在建池完成后自动执行 GTFS 轨迹实证跨枢纽虚拟衔接点注入。
    """
    path = gtfs_pool_path()
    if not os.path.exists(path):
        raise SystemExit('没有 GTFS 包：%s' % path)

    mode_s = '单日' if single_day else ('活跃并集 [%s..%s]' % (
        (_date.fromisoformat(day) - timedelta(days=ACTIVE_WINDOW_BEFORE)).isoformat(),
        (_date.fromisoformat(day) + timedelta(days=ACTIVE_WINDOW_AFTER)).isoformat()))
    if verbose:
        warn('[GTFS] 批量读 %s（%s，%s）' % (os.path.basename(path), day, mode_s))

    main_by_code, main_sched, main_st, main_prefixes = _parse_gtfs_active(
        path, day, single_day=single_day)

    extra_by_code, extra_sched = {}, {}
    extra_used = 0
    if GTFS_EXTRA and os.path.exists(GTFS_EXTRA):
        old_map = load_renumber_map()
        try:
            ex_bc, ex_sc, _, _ = _parse_gtfs_active(GTFS_EXTRA, day, single_day=single_day)
        except SystemExit:
            # 副包日历可能早于基准日窗口，放宽至副包自身活跃车次（仅补主包缺失且非改号旧车）
            ex_bc, ex_sc = {}, {}
            if verbose:
                warn('[GTFS] 副包日历不含 %s 窗口，跳过并集' % day)
        blocked_n = 0
        for code, cands in ex_bc.items():
            if code in main_by_code:
                continue
            if _extra_code_blocked(code, main_prefixes, old_map):
                blocked_n += 1
                continue
            extra_by_code[code] = cands
            sc = dict(ex_sc.get(code) or {'days': max(c[2] for c in cands), 'next': None})
            sc['tag'] = 'extra'
            extra_sched[code] = sc
            extra_used += 1
        if verbose:
            warn('[GTFS] 副包 %s：安全并入 %d 趟（拦截已改号旧车 %d 趟）'
                 % (os.path.basename(GTFS_EXTRA), extra_used, blocked_n))

    merged_by_code = dict(main_by_code)
    merged_by_code.update(extra_by_code)
    merged_sched = dict(main_sched)
    merged_sched.update(extra_sched)

    out_payloads = {}
    for key in sorted(cors):
        cor = cors[key]
        stops, sched, st2 = _pick_corridor_stops(cor, merged_by_code, merged_sched)
        extra_in_cor = sum(1 for c in stops if c in extra_by_code)
        win_in_cor = sum(1 for c, sc in sched.items() if sc.get('tag') == 'window')
        payload = {
            'date': day, 'corridor': key, 'index': {},
            'stops': stops, 'sched': sched,
            'window': main_st['window'],
            'built_at': datetime.now().isoformat(timespec='seconds'),
            'corr_sig': corr_sig(cor), 'net_calls': 0,
            'source': ('gtfs+window+extra' if (not single_day and extra_in_cor)
                       else ('gtfs+window' if not single_day
                             else ('gtfs+extra' if extra_in_cor else 'gtfs'))),
        }
        p = cache_path(key, day)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fp:
            json.dump(payload, fp, ensure_ascii=False)
        out_payloads[key] = payload
        if verbose:
            note = []
            if win_in_cor:
                note.append('窗口非当日 %d' % win_in_cor)
            if extra_in_cor:
                note.append('副包补 %d' % extra_in_cor)
            warn('[GTFS] %-18s %4d 趟%s' % (
                cor['name'], len(stops), ('（%s）' % '，'.join(note)) if note else ''))

    if inject_virtual:
        try:
            from tools import virtual_junctions as VJ
            VJ.inject_virtual_junctions(
                day, cors, gtfs_zip=path, extra_zip=GTFS_EXTRA,
                single_day=single_day, verbose=verbose)
        except Exception as e:
            if verbose:
                warn('[虚拟衔接] 注入异常（已保留基础车次池）：%s' % e)
    return out_payloads


def build_pool_from_gtfs(cor, day, verbose=True, single_day=False):
    """从 chinese-railway-gtfs 的 GTFS 包建单个走廊池：**0 次网络请求**。

    默认使用「活跃图定并集」模式（[day-3, day+14]），传 single_day=True 退回单日严格快照。
    """
    path = gtfs_pool_path()
    if not os.path.exists(path):
        raise SystemExit('没有 GTFS 包：%s\n'
                         '下载：curl -L -H "Accept: application/octet-stream" \\\n'
                         '  -o output_gtfs.zip \\\n'
                         '  https://api.github.com/repos/wensimehrp/'
                         'chinese-railway-gtfs/releases/assets/<asset_id>' % path)

    if verbose:
        warn('[GTFS] 读 %s（%s%s）' % (
            os.path.basename(path), day, '' if single_day else '，活跃并集'))

    main_bc, main_sc, main_st, main_prefixes = _parse_gtfs_active(
        path, day, single_day=single_day)
    stops, sched, st2 = _pick_corridor_stops(cor, main_bc, main_sc)
    dropped, wrongk = st2['dropped'], st2['wrongk']

    # 并集模式：副包只补主包完全没有、且未在改号表中的车次号
    extra_n = 0
    if GTFS_EXTRA and os.path.exists(GTFS_EXTRA):
        old_map = load_renumber_map()
        try:
            ex_bc, ex_sc, _, _ = _parse_gtfs_active(GTFS_EXTRA, day, single_day=single_day)
            ex_bc_filt = {c: v for c, v in ex_bc.items()
                          if c not in main_bc and not _extra_code_blocked(c, main_prefixes, old_map)}
            ex_stops, ex_sched, _ = _pick_corridor_stops(cor, ex_bc_filt, ex_sc)
        except SystemExit:
            ex_stops, ex_sched = {}, {}
            if verbose:
                warn('[GTFS] 副包日历不含 %s，跳过并集' % day)
        for code, recs in ex_stops.items():
            if code not in stops:
                stops[code] = recs
                sc = dict(ex_sched.get(code) or {'days': 0, 'next': None})
                sc['tag'] = 'extra'
                sched[code] = sc
                extra_n += 1
        if verbose:
            warn('[GTFS] 并集补入 %d 趟（副包 %s）'
                 % (extra_n, os.path.basename(GTFS_EXTRA)))

    payload = {'date': day, 'corridor': cor.get('_key'), 'index': {},
               'stops': stops, 'sched': sched,
               'window': main_st['window'],
               'built_at': datetime.now().isoformat(timespec='seconds'),
               'corr_sig': corr_sig(cor), 'net_calls': 0,
               'source': ('gtfs+window+extra' if (not single_day and extra_n)
                          else ('gtfs+window' if not single_day
                                else ('gtfs+extra' if extra_n else 'gtfs')))}
    p = cache_path(cor.get('_key'), day)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fp:
        json.dump(payload, fp, ensure_ascii=False)
    if verbose:
        warn('[GTFS] %s：活跃 %d 趟车，收入 %d 趟（剔除车种不符 %d 趟、与走廊无关 %d 趟%s），'
             '0 次网络请求'
             % (cor['name'], main_st['trips'], len(stops), wrongk, dropped,
                '，并集补 %d 趟' % extra_n if extra_n else ''))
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


def stop_series(cor, stops, include_virtual=True):
    """压缩成 [(走廊index, 到, 发, 停站分, 站名)]，只留走廊内、index 递增的站。

    index 回退即视为径路分岔或环线，就地截断——这也正是「径路否决」的物理依据。
    include_virtual=False 用于剖面拟合与实测锚点供体，避免虚拟衔接点污染既有基线。

    2026-11-29 Step 1 修正：
      1. 先对全程完整经停（含走廊外站点）做跨零点单调展开，再投影至本走廊，
         消除 >24h 跨走廊区间静默吞日（如沪昆普速 N381/N382）；
      2. 解耦两个容差：站间到达推进用 T_LEG_TOL=120（消除 20–24h 负历时，如 Z112/N145/N147），
         同站到发异常抹平保持 T_CLOCK_TOL=240（防 GTFS 脏终到站 V972@青岛北 / C827@奎屯 捏造幽灵长停）；
      3. 投影完成后按首站所在日归零（减去 (out[0][1]//1440)*1440），保持首站落在 [0,1440) 的既有约定。
    """
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    out, last, last_is_v = [], -1, False
    ref_full = None
    for s in stops:
        is_v = bool(s.get('virtual'))
        if not include_virtual and is_v:
            continue
        nm = s.get('station_name')
        if not nm:
            continue
        a, d = m(s.get('arrive_time')), m(s.get('start_time'))
        if a is None and d is None:
            continue
        if a is None:
            a = d
        if d is None:
            d = a
        if ref_full is not None:
            while a < ref_full - T_LEG_TOL:
                a += 1440
        while d < a - T_CLOCK_TOL:
            d += 1440
        if d < a:
            d = a
        ref_full = d
        if nm not in cmap:
            continue
        i = cmap[nm]
        # 若先经过同站虚拟衔接点、折返后又真实停靠该站（如青盐线 G3316 日照西(V)→日照→日照西），
        # 用真实停站覆写虚拟衔接点，避免虚拟点吞掉真实到发并把折返耗时算进本走廊速度。
        if i == last and last_is_v and not is_v:
            out.pop()
        elif i <= last:
            continue
        out.append((i, a, d, d - a, nm))
        last = i
        last_is_v = is_v
    if out:
        base_day = (out[0][1] // 1440) * 1440
        if base_day:
            out = [(i, a - base_day, d - base_day, dw, nm) for i, a, d, dw, nm in out]
    return out


def _virtual_indices(cor, stops):
    """返回该车在 cor 站序中被 stop_series 选中的虚拟衔接站索引集合。"""
    if not stops:
        return set()
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    out, last, last_is_v = set(), -1, False
    for s in stops:
        nm = s.get('station_name')
        if nm not in cmap:
            continue
        i = cmap[nm]
        is_v = bool(s.get('virtual'))
        if i == last and last_is_v and not is_v:
            a, d = m(s.get('arrive_time')), m(s.get('start_time'))
            if a is None and d is None:
                continue
            out.discard(i)
            last_is_v = False
            continue
        if i <= last:
            continue
        a, d = m(s.get('arrive_time')), m(s.get('start_time'))
        if a is None and d is None:
            continue
        if is_v:
            out.add(i)
        last = i
        last_is_v = is_v
    return out


def _bypassed_indices(cor, stops):
    """返回该车在本走廊上「物理绕行、实际不经过」的站索引集合。

    来源：cor['bypass_rules']（如京广高铁杜家坎所 Y 型分岔：停北京西且不停北京丰台
    的车次走京西联络线，不经北京丰台；京哈高铁不停沈阳站的车次经皇姑屯所直通沈阳北；
    京九正线不停商丘站的车次经商丘南直通；沪昆高铁经贵阳枢纽直通不进贵阳北）。
    返回的是当前（可能已反转的）cor['stations'] 下的索引集合。
    """
    rules = cor.get('bypass_rules')
    if not rules or not stops:
        return set()
    real_names = {s.get('station_name') for s in stops
                  if s.get('station_name') and not s.get('virtual')}
    if not real_names:
        return set()
    cmap = {s['name']: i for i, s in enumerate(cor.get('stations') or [])}
    out = set()
    for rule in rules:
        st = rule.get('station')
        if not st or st in real_names or st not in cmap:
            continue
        when_stop = rule.get('when_stop')
        if when_stop and not any(w in real_names for w in when_stop):
            continue
        out.add(cmap[st])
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
        if s.get('virtual'):
            continue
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


# 按**实测旅行速度**分档（C-19：不得按车次首字母）。F/M/S = 快/中/慢。
KIND_ORDER = ('F', 'M', 'S')


def kind_group(code):
    """（已废止字母分档）兜底档名，仅供 kind_candidates 在 pace 缺失时排序用。

    实际分档由 `kind_buckets(pool, cor)` 按 `train_pace()` 完成；本函数不再读车次号。
    """
    return 'M'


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


def kind_buckets(pool, cor=None):
    """按实测旅行速度分档（2026-11-06 裁决 A，替代按车次首字母分 H/Z/T/K/P）。

    `CONTRACT.md` C-6 要求 tol 来自「按速度分档后的剖面」，原来用字母近似速度档；
    字头重定义后字母不再表达速度，改由 `train_pace()` 的实测 pace 三分位切
    F（快）/ M（中）/ S（慢）。`wide` 仍为全池，供 `kind_candidates` 兜底。

    `cor` 为空（如外部工具只给池）或样本 <6 趟时全归 M 档，不读任何车次号。
    """
    fine = {g: {} for g in KIND_ORDER}
    wide = dict(pool)
    if cor is None or len(pool) < 6:
        fine['M'] = dict(pool)
        return fine, wide
    paces = {c: train_pace(cor, st) for c, st in pool.items()}
    valid = sorted(p for p in paces.values() if p and p > 0)
    if len(valid) < 6:
        fine['M'] = dict(pool)
        return fine, wide
    # 高速线（中位旅行速度 ≥180 km/h）速度结构同质，全池即最合适的档。
    # C-6 要「按速度分档」是为了避免把不同等级混在一个剖面里；整池都是动车组时
    # 这个问题本就不存在，硬切三份只会把样本切碎、抬高残差——实测京沪高铁
    # 全池残差 3.68 分、切出 F 档后 5.22 分，贴边踩点会因此掉出窗口（C-30 G54）。
    if valid[len(valid) // 2] >= 180:
        fine['M'] = dict(pool)
        return fine, wide
    q1, q2 = valid[len(valid) // 3], valid[2 * len(valid) // 3]
    for c, p in paces.items():
        g = 'F' if (p and p >= q2) else ('S' if (p and p < q1) else 'M')
        fine[g][c] = pool[c]
    return fine, wide


def kind_candidates(cor, pool, target_code, min_n=5):
    """按「速度档次最接近」排序的候选样本集，最后一个必定是全池兜底。

    只按车次前缀分组不够用。D35 是动卧，跑的是京广**普**速线（实测 107 km/h），
    按前缀会落到 H 组，跟一堆 280 km/h 的京广高铁车混在一起，剖面残差 34 分、
    c 顶到上限 40；而它跟 Z 组（103 km/h）几乎同速，用 Z 组只有 2.7 分。

    所以现在**分组本身也按实测 pace 切 F/M/S 三档**（2026-11-06 裁决 A，
    不再用车次首字母近似速度），再按「给哪趟车用哪一组，看它自己在这条走廊上
    跑多快」排序。兰新那种真混跑没问题：D2703 实测 154 km/h，会落进与它同速的档。

    某一档车太少（< min_n）拟合不出剖面时，退到全池宽档，再退全池。
    """
    fine, wide = kind_buckets(pool, cor)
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


def _solve_linear(M, rhs):
    """小型 n×n 稠密线性方程组高斯消元（列主元），零依赖。"""
    n = len(rhs)
    A = [row[:] + [rhs[i]] for i, row in enumerate(M)]
    for col in range(n):
        piv = col
        mx = abs(A[col][col])
        for r in range(col + 1, n):
            v = abs(A[r][col])
            if v > mx:
                mx = v
                piv = r
        if mx < 1e-12:
            continue
        if piv != col:
            A[col], A[piv] = A[piv], A[col]
        inv = 1.0 / A[col][col]
        rc = A[col]
        for j in range(col, n + 1):
            rc[j] *= inv
        for r in range(n):
            if r == col:
                continue
            f = A[r][col]
            if f != 0.0:
                rr = A[r]
                for j in range(col, n + 1):
                    rr[j] -= f * rc[j]
    return [A[i][n] for i in range(n)]


def _real_stop_pos(cor, stops):
    """返回 (不含虚拟点的 stop_series, 各站名在全程真实经停序列中的单调位置)。

    用于识别两相邻走廊站之间是否插入了廊外/未收录实停站（如沪宁城际车停苏州/无锡，
    连镇车停扬州东/淮安东）：若 rpos[k+1] != rpos[k] + 1，说明该段中途存在未计入
    的绕行或额外停站，严禁作为直达 +1·c 观测进入剖面或 med_ex12_c 供体表。
    """
    rs = [s for s in (stops or []) if not s.get('virtual') and s.get('station_name')]
    ser = stop_series(cor, stops, include_virtual=False)
    pos = []
    ri = 0
    for s in ser:
        nm = s[4]
        found = -1
        for j in range(ri, len(rs)):
            if rs[j].get('station_name') == nm:
                found = j
                ri = j + 1
                break
        pos.append(found)
    return ser, pos


def _quantile(sorted_vals, p):
    """有序列表线性插值分位数（与 JS 侧逐位同构）。"""
    m = len(sorted_vals)
    pos = p * (m - 1)
    lo = int(pos)
    hi = min(m - 1, lo + 1)
    return sorted_vals[lo] + (pos - lo) * (sorted_vals[hi] - sorted_vals[lo])


def _pava(vals):
    """Pool Adjacent Violators Algorithm（单调非递减保序回归，与 JS 侧逐位同构）。"""
    blocks = []
    for v in vals:
        blocks.append([v, 1])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) > (blocks[-1][0] / blocks[-1][1]):
            s2, c2 = blocks.pop()
            blocks[-1][0] += s2
            blocks[-1][1] += c2
    out = []
    for s, cnt in blocks:
        m = s / cnt
        out.extend([m] * cnt)
    return out


def pick_profile(cor, pool, code, verbose=False):
    """Step 2（prof_als_c）：全在线池双线性车速因子剖面，不再按 F/M/S 切碎样本池。

    每趟车的速度等级由模型内的连续速度因子 α_t ∈ [0.65, 1.55] 统一刻画，
    单方向共用一套无偏 (u, c, cum) 剖面，兼顾样本量与跨车种解耦。
    """
    sub_on, _n_off = online_train(cor, pool)
    prof = fit_profile(cor, sub_on, verbose=verbose)
    return '*', pool, prof


def fit_profile(cor, stops_by_train, verbose=True):
    """Step 2 升级（prof_als_c）：相邻直达实停段 + +1·c + 4 轮 Huber-IRLS 交替最小二乘。

    模型：对每趟在线车的相邻直达实停段 (i0, i1)（要求全程停站序列中两者紧邻、无廊外
    绕行或额外停站），建立双线性方程：
        y_{t,k} = α_t * Σ_{j=i0..i1-1} u[j] + 1·c
    其中 u[j] 为各相邻站纯运行时分，c 为单次起停附加时分（首站加速 + 尾站减速 = +1·c），
    α_t ∈ [0.65, 1.55] 为车次速度因子（每轮令 median(α_t) = 1 消除尺度共线）。

    相比旧版全点对最小二乘：
      1. 补齐首尾 +1·c 并仅取相邻实停段，彻底根除旧方程内隐含的 1·c = 0 恒等矛盾；
      2. 过滤含廊外停站的跨线绕行段，消除如京沪南段被沪宁城际车拉慢的严重失真；
      3. 4 轮 Huber-IRLS + α_t 解耦不同速度等级（350/300/250/普速）与起停损耗 c。
    """
    n = len(cor['stations'])
    if n < 2 or not stops_by_train:
        return None
    vlim = segment_speed_limit(cor)
    kms = [s.get('km') for s in cor['stations']]
    seg = [None] * (n - 1)
    for i in range(n - 1):
        k1, k2 = kms[i], kms[i + 1]
        if k1 is not None and k2 is not None and k2 > k1:
            seg[i] = k2 - k1

    obs = []          # (tid, i0, i1, y)
    train_obs = {}    # tid -> [(i0, i1, y), ...]
    t_codes = []
    for code in sorted(stops_by_train):
        stops = stops_by_train[code]
        ser, rpos = _real_stop_pos(cor, stops)
        if len(ser) < 2:
            continue
        segs_t = []
        for k in range(len(ser) - 1):
            # 要求两站在全程真实经停序列中紧邻，跳过含廊外/未收录停站的绕行段
            if rpos[k] < 0 or rpos[k + 1] != rpos[k] + 1:
                continue
            i0, i1 = ser[k][0], ser[k + 1][0]
            dt = ser[k + 1][1] - ser[k][2]
            if i1 <= i0 or dt <= 0:
                continue
            k1, k2 = kms[i0], kms[i1]
            if k1 is not None and k2 is not None and k2 > k1:
                if (k2 - k1) / (dt / 60.0) > vlim:
                    continue
            segs_t.append((i0, i1, float(dt)))
        if not segs_t:
            continue
        tid = len(t_codes)
        t_codes.append(code)
        train_obs[tid] = segs_t
        for i0, i1, y in segs_t:
            obs.append((tid, i0, i1, y))

    if not obs:
        return None

    KPM_MAX = MAX_PLAUSIBLE_KPH / 60.0
    KPM_MIN = MIN_PLAUSIBLE_KPH / 60.0
    C_PRIOR = 4.0
    W_RIDGE = 0.5
    W_STOP = 1.0
    wr2 = W_RIDGE * W_RIDGE
    ws2 = W_STOP * W_STOP

    init_sp = sorted(
        (kms[i1] - kms[i0]) / max(y - C_PRIOR, 1.0)
        for _tid, i0, i1, y in obs
        if kms[i0] is not None and kms[i1] is not None and kms[i1] > kms[i0]
        and KPM_MIN <= (kms[i1] - kms[i0]) / max(y - C_PRIOR, 1.0) <= KPM_MAX
    )
    vy = init_sp[len(init_sp) // 2] if init_sp else (100.0 / 60.0)
    per_step = sorted(y / max(i1 - i0, 1) for _tid, i0, i1, y in obs)
    step_med = max(per_step[len(per_step) // 2], 0.5)

    u = [(seg[i] / vy) if seg[i] else step_med for i in range(n - 1)]
    c = C_PRIOR
    alphas = [1.0] * len(t_codes)

    def _vref(u_cur):
        sp = sorted(seg[i] / u_cur[i] for i in range(n - 1)
                    if seg[i] and u_cur[i] > 0.15
                    and KPM_MIN <= seg[i] / u_cur[i] <= KPM_MAX)
        return sp[len(sp) // 2] if sp else vy

    obs_cov = [False] * (n - 1)
    for _tid, i0, i1, _y in obs:
        for j in range(i0, i1):
            obs_cov[j] = True

    for rd in range(ALS_ROUNDS):
        cum = [0.0] * n
        for i in range(n - 1):
            cum[i + 1] = cum[i] + u[i]

        # Step A：固定 α_t，用 Huber-IRLS 正规方程求有界 (u[0..n-2], c)
        M = [[0.0] * n for _ in range(n)]
        rhs = [0.0] * n
        for tid, i0, i1, y in obs:
            a = alphas[tid]
            if rd == 0:
                w = 1.0
            else:
                r = abs(y - (a * (cum[i1] - cum[i0]) + c))
                w = 1.0 if r <= ALS_HUBER_DELTA else (ALS_HUBER_DELTA / r)
            wa = w * a
            wa2 = wa * a
            way = wa * y
            wy = w * y
            for p in range(i0, i1):
                rhs[p] += way
                M[p][n - 1] += wa
                Mp = M[p]
                for q in range(p, i1):
                    Mp[q] += wa2
            M[n - 1][n - 1] += w
            rhs[n - 1] += wy
        for p in range(n - 1):
            for q in range(p + 1, n):
                M[q][p] = M[p][q]

        vc = _vref(u)
        for i in range(n - 1):
            M[i][i] += wr2
            rhs[i] += wr2 * ((seg[i] / vc) if seg[i] else step_med)
        M[n - 1][n - 1] += ws2
        rhs[n - 1] += ws2 * C_PRIOR

        sol = _solve_linear(M, rhs)
        u = sol[:n - 1]
        c = sol[n - 1]
        pin = {}
        for _ in range(16):
            vr = _vref(u)
            viol = {}
            for i in range(n - 1):
                if i in pin:
                    continue
                v = u[i]
                if seg[i] is None:
                    if v < 0.2:
                        viol[i] = 0.2
                    continue
                if v <= 0.15 or not obs_cov[i]:
                    viol[i] = max(0.2, min(seg[i] / KPM_MIN, max(seg[i] / KPM_MAX, seg[i] / vr)))
                elif seg[i] / v > KPM_MAX:
                    viol[i] = seg[i] / KPM_MAX
                elif seg[i] / v < KPM_MIN:
                    viol[i] = seg[i] / KPM_MIN
            if (n - 1) not in pin:
                if c < C_MIN:
                    viol[n - 1] = C_MIN
                elif c > C_MAX:
                    viol[n - 1] = C_MAX
            if not viol:
                break
            for i, val in viol.items():
                pin[i] = val
                if i == n - 1:
                    c = val
                else:
                    u[i] = val
            free = [i for i in range(n) if i not in pin]
            if not free:
                break
            nf = len(free)
            Mf = [[0.0] * nf for _ in range(nf)]
            rf = [0.0] * nf
            for fi, gi in enumerate(free):
                s_val = rhs[gi]
                for pi, pv in pin.items():
                    s_val -= M[gi][pi] * pv
                rf[fi] = s_val
                for fj, gj in enumerate(free):
                    Mf[fi][fj] = M[gi][gj]
            solf = _solve_linear(Mf, rf)
            for fi, gi in enumerate(free):
                if gi == n - 1:
                    c = solf[fi]
                else:
                    u[gi] = max(solf[fi], 0.2)

        u = [max(v, 0.2) for v in u]
        cum = [0.0] * n
        for i in range(n - 1):
            cum[i + 1] = cum[i] + u[i]

        # Step B：固定 (u, c)，闭式更新各车速度因子 α_t 并按中位数归一
        new_alphas = []
        for tid in range(len(t_codes)):
            num = ALS_LAM_ALPHA
            den = ALS_LAM_ALPHA
            a_old = alphas[tid]
            for i0, i1, y in train_obs[tid]:
                b = cum[i1] - cum[i0]
                if b <= 0.1:
                    continue
                r = abs(y - (a_old * b + c))
                w = 1.0 if r <= ALS_HUBER_DELTA else (ALS_HUBER_DELTA / r)
                num += w * b * (y - c)
                den += w * b * b
            a_new = (num / den) if den > 1e-9 else 1.0
            new_alphas.append(max(ALS_ALPHA_MIN, min(ALS_ALPHA_MAX, a_new)))
        sa = sorted(new_alphas)
        med_a = sa[len(sa) // 2] if sa else 1.0
        if med_a > 0.1:
            alphas = [max(ALS_ALPHA_MIN, min(ALS_ALPHA_MAX, a / med_a)) for a in new_alphas]
            u = [max(0.2, v * med_a) for v in u]
            for i in range(n - 1):
                if seg[i]:
                    u[i] = max(seg[i] / KPM_MAX, min(seg[i] / KPM_MIN, u[i]))

    # 统一量化到 4 位小数，确保 Python 与 build_site/JS 端逐位同源
    u = [round(v, 4) for v in u]
    c = round(c, 4)
    cum = [0.0]
    for v in u:
        cum.append(round(cum[-1] + v, 4))
    alpha_map = {t_codes[tid]: round(alphas[tid], 4) for tid in range(len(t_codes))}

    resid = sorted(abs(alphas[tid] * (cum[i1] - cum[i0]) + c - y) for tid, i0, i1, y in obs)
    med = resid[len(resid) // 2] if resid else 0.0
    p90 = resid[min(len(resid) - 1, int(len(resid) * 0.9))] if resid else 0.0
    degen = sum(1 for cov_ok in obs_cov if not cov_ok)
    if verbose:
        warn('[剖面 ALS] %d 趟 / %d 直达段 / %d 区间，起停附加 c=%.2f 分，残差中位 %.2f / P90 %.2f 分'
             % (len(t_codes), len(obs), n - 1, c, med, p90))
    return {'u': u, 'c': c, 'cum': cum, 'alpha': alpha_map,
            'resid_med': med, 'resid_p90': p90, 'degenerate': degen}


def anchor_points(cor, stops_by_train, target_ser, bypass_idx=None):
    """对目标车每对相邻锚点之间的每个中间站，找「实测绝对时分」。

    做法：任何一趟同时停靠锚点 i0 和中间站 i 的车，它的
    `到(i) − 发(i0)` 就是一个实测的站间走行时分。取最小值，即为该段的
    自由通过时分（停得多的车自然更慢，取最小就等于取了最快的车）。

    为什么比剖面比例准：剖面是全走廊混拟合的形状，标杆车只停两站时，
    中间十几个站全靠它插值，任何区段的偏差都整段平移。而实测时分是
    「从同一个锚点出发」，与目标车起点完全一致，不需要任何换算。

    **两条腿必须来自同一趟标杆车（C-37）**：前向腿是「i0→i」、后向腿是
    「i→i1」，若各自取不同的最快车，两腿相加会比任何一趟真实跑完 i0→i1
    的车都短（少掉的正是两车各自的富余），估计系统性偏早。实测 75.8% 的
    中间站原本就落在这个情形里。改为优先取「同时停 i0/i/i1、且区间总时分
    最短」的那趟车给两条腿，没有这种车时才退回逐腿取最小。

    **但同车标杆必须真的够快（C37_MAX_OVER）**：跨几十个区间的大锚点上，
    能同时停首尾和中间站的车往往是最慢的慢车（快车只停大站）。京哈普速
    Z15 北京→哈尔滨一站直达，长春全靠 0→40 这个 40 区间的大锚点推，
    同车标杆 T297 跑完要 822 分 —— 比 Z15 自己的 622 分还慢 200 分，
    照用会把通过时刻从 1781（真值约 1777）推到 1829，直接丢掉一条真踩车。
    所以标杆车的区间总时分超过目标车自身时长 ×(1+C37_MAX_OVER)+C37_OVER_MIN
    时判定它不可信，退回逐腿最小。

    返回 {(i0,i1): {i: (前向分钟, 后向分钟)}}，两个方向都可能为 None。
    """
    kms = [s.get('km') for s in cor['stations']]
    vmax = segment_speed_limit(cor)

    def _ok(ka, kb, t):
        """实测时分是否物理上说得通。用 vmax_seg 的区间均速口径（例如京广普速 200）
        筛掉走别的线路的过路车——否则「北京西→石家庄 60 分钟」这种
        京广高铁的样本会被当成普速的实测值，把整段插值压成一团。
        2026-11-06 起不再读 C-19 的 vmax（旅行速度口径）。"""
        if ka is None or kb is None or t <= 0:
            return True
        return (kb - ka) / (t / 60.0) <= vmax

    # 每趟车的站序先摊平成 {站索引: 站记录}：下面按 (i0, i, i1) 三层遍历，
    # 逐次调 stop_series 会把同一条站序重算上千遍（这是本函数的热点）。
    poss = []
    for st in (stops_by_train or {}).values():
        ser = stop_series(cor, st, include_virtual=False)
        if len(ser) >= 2:
            poss.append({s[0]: s for s in ser})

    out = {}
    for k in range(len(target_ser) - 1):
        i0 = target_ser[k][0]
        i1 = target_ser[k + 1][0]
        if i1 - i0 < 2:
            continue
        span_t = target_ser[k + 1][1] - target_ser[k][2]     # 目标车本段时长
        limit = span_t * (1.0 + C37_MAX_OVER) + C37_OVER_MIN
        bset = set(bypass_idx) if bypass_idx else set()
        pts = {}
        for i in range(i0 + 1, i1):
            if i in bset:
                continue
            best = None            # (区间总时分, 前向腿, 后向腿) 同一趟标杆车
            fmin = bmin = None     # 全供体逐腿最小（保留不同车的高速半腿组合，如 G1@徐州东）
            fmin_p = bmin_p = None
            fmin_rej = bmin_rej = False
            fmin_c = bmin_c = None # 仅非 C-37 拒绝供体的纯净逐腿最小（防慢车覆盖干净单腿）
            for idx_p, pos in enumerate(poss):
                s_i = pos.get(i)
                if s_i is None:
                    continue
                s0 = pos.get(i0)
                s1 = pos.get(i1)
                if s0 is None and s1 is None:
                    continue
                f = b = None
                if s0 is not None:
                    t = s_i[1] - s0[2]
                    if t > 0 and _ok(kms[i0], kms[i], t):
                        f = t
                if s1 is not None:
                    t = s1[1] - s_i[2]
                    if t > 0 and _ok(kms[i], kms[i1], t):
                        b = t
                is_rej = False
                if f is not None and b is not None:
                    # 元组比较自带确定性 tie-break（span → 前向腿 → 后向腿）。
                    cand = (s1[1] - s0[2], f, b)
                    if cand[0] <= limit:
                        if best is None or cand < best:
                            best = cand
                    else:
                        is_rej = True
                if f is not None:
                    if fmin is None or f < fmin or (f == fmin and not is_rej and fmin_rej):
                        fmin = f
                        fmin_p = idx_p
                        fmin_rej = is_rej
                    if not is_rej and (fmin_c is None or f < fmin_c):
                        fmin_c = f
                if b is not None:
                    if bmin is None or b < bmin or (b == bmin and not is_rej and bmin_rej):
                        bmin = b
                        bmin_p = idx_p
                        bmin_rej = is_rej
                    if not is_rej and (bmin_c is None or b < bmin_c):
                        bmin_c = b
            if best is not None:
                pts[i] = (best[1], best[2])
            elif (fmin is not None and bmin is not None
                  and (fmin + bmin) <= limit and not (fmin_p == bmin_p and fmin_rej)):
                # 2026-11-29 Step 1 三层回退（层 2）：不同车高速半腿组合且总长 <= limit
                pts[i] = (fmin, bmin)
            elif fmin_c is not None or bmin_c is not None:
                # 层 3：仅使用未被 C-37 拒绝的干净单腿供体，杜绝被拒慢车复活（原 90.3% 击穿）
                pts[i] = (fmin_c, bmin_c)
        if pts:
            out[(i0, i1)] = pts
    return out


def build_med_ratio_table(cor, stops_on, prof, needed_spans=None,
                          min_n=MED_MIN_N, ex_max=MED_EX_MAX):
    """Step 2（med_ex12_c）：离线/缓存构建稀疏多供体纯运比中位数表。

    键为 "i0,i1,i"（走廊站索引），值为 [rmed, iqr_r]（保留 5 位小数，Py/JS 逐位同源）：
      1. 扫描同向在线洁净池中无廊外绕行停站的连续实停段；
      2. 对同时停靠 i0 < i < i1 的供体（允许半段含本线额外中停），分别扣除半段中间停时
         与 (1 + n_mid)·c_als 得到无停纯运时分 f_pure, b_pure；
      3. 隐停供体过滤：要求 |f_pure - α_d·u_f| <= ex_max 且 |b_pure - α_d·u_b| <= ex_max；
      4. 仅保留供体数 >= min_n (3) 的槽位，输出中位纯运比 rmed 及四分位距 iqr_r = Q75 - Q25。
    """
    if not prof or not stops_on:
        return {}
    cum = prof['cum']
    c_als = prof['c']
    alpha_map = prof.get('alpha') or {}
    vlim = segment_speed_limit(cor)
    kms = [s.get('km') for s in cor['stations']]
    buckets = {}

    for code in sorted(stops_on):
        stops = stops_on[code]
        ser, rpos = _real_stop_pos(cor, stops)
        m = len(ser)
        if m < 3:
            continue
        ad = alpha_map.get(code, 1.0)
        dw_pre = [0.0] * (m + 1)
        for k in range(m):
            dw_pre[k + 1] = dw_pre[k] + ser[k][3]
        seg_ok = [False] * (m - 1)
        for k in range(m - 1):
            if rpos[k] >= 0 and rpos[k + 1] == rpos[k] + 1:
                i0, i1 = ser[k][0], ser[k + 1][0]
                dt = ser[k + 1][1] - ser[k][2]
                if i1 > i0 and dt > 0:
                    k1, k2 = kms[i0], kms[i1]
                    if not (k1 is not None and k2 is not None and k2 > k1
                            and (k2 - k1) / (dt / 60.0) > vlim):
                        seg_ok[k] = True
        run_s = 0
        while run_s < m - 1:
            if not seg_ok[run_s]:
                run_s += 1
                continue
            run_e = run_s + 1
            while run_e < m - 1 and seg_ok[run_e]:
                run_e += 1
            if run_e - run_s >= 2:
                for q0 in range(run_s, run_e - 1):
                    i0 = ser[q0][0]
                    d0 = ser[q0][2]
                    for q1 in range(q0 + 2, run_e + 1):
                        i1 = ser[q1][0]
                        if needed_spans is not None and (i0, i1) not in needed_spans:
                            continue
                        a1 = ser[q1][1]
                        for qi in range(q0 + 1, q1):
                            i = ser[qi][0]
                            f_pure = (ser[qi][1] - d0) - (dw_pre[qi] - dw_pre[q0 + 1]) - (qi - q0) * c_als
                            if f_pure <= 0.5:
                                continue
                            b_pure = (a1 - ser[qi][2]) - (dw_pre[q1] - dw_pre[qi + 1]) - (q1 - qi) * c_als
                            if b_pure <= 0.5:
                                continue
                            if abs(f_pure - ad * (cum[i] - cum[i0])) > ex_max:
                                continue
                            if abs(b_pure - ad * (cum[i1] - cum[i])) > ex_max:
                                continue
                            buckets.setdefault((i0, i1, i), []).append(f_pure / (f_pure + b_pure))
            run_s = run_e

    out = {}
    for (i0, i1, i), rs in buckets.items():
        if len(rs) < min_n:
            continue
        rs.sort()
        rmed = _quantile(rs, 0.5)
        iqr_r = _quantile(rs, 0.75) - _quantile(rs, 0.25)
        out['%d,%d,%d' % (i0, i1, i)] = [round(rmed, 5), round(iqr_r, 5)]
    return out


def pass_times(cor, target_ser, prof, med_table=None, virtual_idx=None,
               bypass_idx=None):
    """Step 2 升级（prof_als_c + med_ex12_c + 首尾 c/2 拆解 + PAVA 保序）。

    计算目标车在各站时刻，同时为每个插值通过站输出新版 C-32b 置信度字段：
      · ex_tot：仅用本车其余已知段在线估计的跨度单侧超额（分）
      · iqr_min：med_ex12_c 多供体离散度 iqr_r × 有效纯运行跨度（未命中时为 None）
    C-40（corridor_ceiling）已随 Step 2 整体退役。
    """
    vset = set(virtual_idx) if virtual_idx else set()
    bset = set(bypass_idx) if bypass_idx else set()
    res = {}
    for i, a, d, dw, nm in target_ser:
        if i in vset:
            res[i] = {'arr': a, 'dep': d, 'dwell': 0.0, 'stop': False,
                      'virtual': True, 'name': nm, 'ex_tot': None, 'iqr_min': None}
        else:
            res[i] = {'arr': a, 'dep': d, 'dwell': dw, 'stop': True,
                      'name': nm, 'ex_tot': None, 'iqr_min': None}
    cum = prof['cum'] if prof else None
    c_als = (prof.get('c') or 0.0) if prof else 0.0
    med_table = med_table or {}

    nseg = max(0, len(target_ser) - 1)
    seg_info = []
    for k in range(nseg):
        i0, _, d0, _, _ = target_ser[k]
        i1, a1, _, _, _ = target_ser[k + 1]
        c_acc = (c_als * 0.5) if (i0 not in vset) else 0.0
        c_dec = (c_als * 0.5) if (i1 not in vset) else 0.0
        c_end = c_acc + c_dec
        span_t = a1 - d0
        pure_t = span_t - c_end
        u_seg = (cum[i1] - cum[i0]) if cum else 0.0
        seg_info.append((i0, d0, i1, a1, c_acc, c_dec, c_end, span_t, pure_t, u_seg))

    for k in range(nseg):
        i0, d0, i1, a1, c_acc, c_dec, c_end, span_t, pure_t, u_seg = seg_info[k]
        if i1 - i0 < 2:
            continue
        vleg = (i0 in vset) or (i1 in vset)
        mids = [i for i in range(i0 + 1, i1) if i not in bset]
        if not mids:
            continue

        # 仅用目标车其余已知段在线估计速度因子 s_est，计算本跨度单侧超额 ex_tot
        ex_tot = None
        if cum and u_seg > 0.5:
            other_r = [seg_info[j][8] / seg_info[j][9]
                       for j in range(nseg)
                       if j != k and seg_info[j][9] > 0.5 and seg_info[j][8] > 0.5]
            if other_r:
                other_r.sort()
                s_est = max(ALS_ALPHA_MIN, min(ALS_ALPHA_MAX, _quantile(other_r, 0.5)))
            else:
                s_est = 1.0
            ex_tot = pure_t - s_est * u_seg

        r_raw = []
        iqrs = []
        hit_any = False
        for i in mids:
            hit = med_table.get('%d,%d,%d' % (i0, i1, i))
            if hit is not None:
                r, iq = hit[0], hit[1]
                hit_any = True
            else:
                if cum and u_seg > 0:
                    r = (cum[i] - cum[i0]) / u_seg
                else:
                    r = (i - i0) / max(i1 - i0, 1)
                iq = None
            r_raw.append(max(1e-6, min(1.0 - 1e-6, r)))
            iqrs.append(iq)

        # 同跨度多中间站执行 PAVA 单调保序
        r_iso = _pava(r_raw)
        # 物理无偏首尾 c/2 拆解公式（极短跨度退回线性比例）
        use_c = (span_t > c_end + 1.0)
        eff_span = (span_t - c_end) if use_c else span_t
        base_t = (d0 + c_acc) if use_c else d0

        prev = d0
        for idx_m, i in enumerate(mids):
            t = base_t + r_iso[idx_m] * eff_span
            t = max(t, prev + 0.1)
            t = min(t, a1 - 0.1)
            prev = t
            iq = iqrs[idx_m]
            rec = {'arr': t, 'dep': t, 'dwell': 0.0, 'stop': False,
                   'name': cor['stations'][i]['name'],
                   'ex_tot': ex_tot,
                   'iqr_min': (iq * eff_span) if iq is not None else None}
            if hit_any and iq is not None:
                rec['med_hit'] = True
            if vleg:
                rec['virtual_leg'] = True
            res[i] = rec
    return res


# ────────────────────────────── 判定 ──────────────────────────────

# ── 同源通过时刻（P04-IMPLEMENT-L2）──────────────────────────────
# 问题：判「A 踩 B」时，A 视角用 A 自己的锚点估「B 通过该站的时刻」，
# 而 B 视角用 B 自己的锚点估「A 通过该站的时刻」——同一个 (车, 站) 有两份估计，
# 差值实测 0–3.58 分，与 EDGE_TOL=3 同量级，足以让记录在确认/待定之间翻转。
# 解法：每走廊建一张「实测站间时分表」，与目标车无关；两端都查同一张表，
# 于是「同一列车在同一站」只存在一份估计。
_MEAS_CACHE = {}     # {corridor_key: {(a, b): 分钟}}
_TOL_CACHE = {}      # {(走廊, 池日期): tol}  C-6 走廊级容差
_REF_CACHE = {}      # {(走廊, 池日期): 参考速度}  C-20 速度下限基准
_P90_CACHE = {}      # {(走廊, 池日期): 分档剖面残差 P90}  低置信走廊判定
_PROF_CACHE = {}     # {corridor_key: {档名: prof}}  —— 同档共用一份剖面，避免重复拟合
# S4（B2′）：B 端复用 A 端「anchor_points(同档子池) + 本车剖面 + pass_times」的通过时刻。
# 键 = (走廊+方向, 池日期, 车次) —— 走廊/方向/日期/车次四级隔离，禁止跨分析任务串用。
# 值附站序指纹：命中时指纹不一致说明池被换过，登记异常（不得静默复用）。
_PT_CACHE = {}
_PT_ANOM = []        # {'kind': 'cache_sig_mismatch'|'dir_mismatch_query', ...}


def build_meas(cor, pool):
    """实测站间时分表：T[(a,b)] = min over 池内车 (到(b) − 发(a))，a < b。

    与 anchor_points() **逐对等价**：后者对目标车的相邻锚点对 (i0,i1) 内的
    每个中间站 i，也是遍历全池取 `arr_i − dep_i0` 的最小值。区别只是
    anchor_points 按目标车逐次重算，这里一次算全部站对。

    前向、后向共用一张表：`fwd[i] = T[(i0,i)]`、`bwd[i] = T[(i,i1)]`，
    两者都是「到后站 − 发前站」，只是前站取法不同。

    物理校验与 anchor_points 一致：按 vmax_seg 的区间均速口径，走别条线的过路车
    （京广高铁的 60 分钟石家庄）不能当普速实测值。不读 C-19 的旅行速度 vmax。
    """
    kms = [s.get('km') for s in cor['stations']]
    vmax = segment_speed_limit(cor)

    def _ok(ka, kb, t):
        if ka is None or kb is None or t <= 0:
            return True
        return (kb - ka) / (t / 60.0) <= vmax

    out = {}
    for st in pool.values():
        ser = stop_series(cor, st, include_virtual=False)
        if len(ser) < 2:
            continue
        pos = {s[0]: s for s in ser}
        ks = sorted(pos)
        for ai in range(len(ks)):
            a = ks[ai]
            da = pos[a][2]
            for bi in range(ai + 1, len(ks)):
                b = ks[bi]
                t = pos[b][1] - da
                if t > 0 and _ok(kms[a], kms[b], t):
                    old = out.get((a, b))
                    if old is None or t < old:
                        out[(a, b)] = t
    return out


def meas_points(ser, meas):
    """把实测表裁成 pass_times 需要的 points 结构：{(i0,i1): {i: (fwd, bwd)}}。"""
    out = {}
    for k in range(len(ser) - 1):
        i0, i1 = ser[k][0], ser[k + 1][0]
        if i1 - i0 < 2:
            continue
        pts = {}
        for i in range(i0 + 1, i1):
            f = meas.get((i0, i))
            b = meas.get((i, i1))
            if f is not None or b is not None:
                pts[i] = (f, b)
        if pts:
            out[(i0, i1)] = pts
    return out


def _dir_key(cor):
    """缓存键必须带方向：normalize_corridor 会按目标车方向翻转走廊站序，
    而同一个 _key 可能对应正反两种站序 —— 只按 _key 缓存会让反向车
    拿到正向车的实测表（实测：verify_site 立刻出现 7 处两端不一致）。"""
    st = cor.get('stations') or []
    return (cor.get('_key'), st[0]['name'] if st else '', st[-1]['name'] if st else '')


def corridor_ref_pace(cor, pool):
    """本走廊的参考速度（km/h）：双向合并池合法车次纯运速中位数（P50）。C-20 的速度下限基准。

    2026-11-29 Step 1 升级：
      不再依赖未清洗的 fit_profile 的 sum(u)（原实现按单向拟合写入无向缓存键，导致
      调用顺序依赖、正反差最高 71.88 km/h、panying_hs 正向 None，且受漏 +1*c 与并行串线
      污染将 huning_hs 压塌至 120.3 km/h）。改为遍历正反双向有效车次（跨度 >=50km，短走廊
      回退 >=10km / >0），剔除超 vmax / vmax_seg 的外线高速车后取纯运速中位数（P50）并
      保留 1 位小数，保证：100% 方向对称、永不为 None、Py/JS 双端逐位同值。
    """
    key = (cor.get('_key'), cor.get('_pool_day') or '')
    hit = _REF_CACHE.get(key)
    if hit is not None:
        return hit
    vmax = cor.get('vmax')
    vlim = segment_speed_limit(cor)

    def _collect(min_dist):
        vs = []
        for c_dir in (cor, mirror_cor(cor)):
            st = c_dir.get('stations') or []
            for stops in (pool or {}).values():
                if not _cor_dir_ok(c_dir, stops):
                    continue
                ser = stop_series(c_dir, stops, include_virtual=False)
                if len(ser) < 2:
                    continue
                i0, i1 = ser[0][0], ser[-1][0]
                if not (0 <= i0 < len(st) and 0 <= i1 < len(st)):
                    continue
                k0, k1 = st[i0].get('km'), st[i1].get('km')
                if k0 is None or k1 is None:
                    continue
                dist = abs(k1 - k0)
                if dist < min_dist:
                    continue
                dt = ser[-1][1] - ser[0][2]
                if dt <= 0:
                    continue
                pace = dist / (dt / 60.0)
                if vmax and dist >= 50 and pace > float(vmax):
                    continue
                mid_dw = sum(s[3] for s in ser[1:-1])
                run_dt = dt - mid_dw
                if run_dt <= 0:
                    continue
                pure_v = dist / (run_dt / 60.0)
                if pure_v < MIN_PLAUSIBLE_KPH or pure_v > vlim:
                    continue
                if vlim < MAX_PLAUSIBLE_KPH:
                    bad_seg = False
                    for _j in range(len(ser) - 1):
                        _ia, _ib = ser[_j][0], ser[_j + 1][0]
                        _ka, _kb = st[_ia].get('km'), st[_ib].get('km')
                        _ds = ser[_j + 1][1] - ser[_j][2]
                        if _ka is not None and _kb is not None and _ds > 0 and abs(_kb - _ka) >= 30:
                            if abs(_kb - _ka) / (_ds / 60.0) > vlim:
                                bad_seg = True
                                break
                    if bad_seg:
                        continue
                vs.append((pure_v, dist))
        return vs

    vs = _collect(50.0)
    if not vs:
        vs = _collect(10.0)
    if not vs:
        vs = _collect(1.0)
    ref = None
    if vs:
        # 里程加权中位数（P50）：防止短重叠并行高铁（如沪宁 60km 尾段）按趟数淹没全程普速干线
        vs.sort(key=lambda x: x[0])
        tot_w = sum(w for _, w in vs)
        acc = 0.0
        ref = round(vs[-1][0], 1)
        for v_i, w_i in vs:
            acc += w_i
            if acc >= tot_w * 0.5:
                ref = round(v_i, 1)
                break
    _REF_CACHE[key] = ref
    return ref


def _line_pace_ok(cor, ser, ref=None, stops=None, cor_names=None, line_extra=None):
    """C-19/C-20 线路归属：这趟车到底跑不跑这条线。

    上限（C-19）：实测旅行速度 > 走廊声明的 `vmax` → 不是本线。
    下限（C-20）：实测旅行速度 < 走廊参考速度 × 0.5 → 不是本线
                 （它在并行的另一条线上，只是与本线共用了几个站名）。

    上下限都拿掉「高铁与普速互相统计」这一类错误，且不需要逐条线配 kinds：
      · 长珲城际 参考 173，K1984 只有 67（0.38）→ 剔除（它跑的是长图线）
      · 石太客专 参考 159，借道的 Z/K 是 123（0.77）→ 保留（确有普速真借道）
      · 长株城际 参考 85，普速中位 81（0.95）→ 保留
      · 沪昆高铁 参考 196，只共站名的 K/T 是 73（0.37）→ 剔除
    """
    vmax = cor.get('vmax')
    if len(ser) < 2:
        return True
    st = cor.get('stations') or []

    # 预先按完整真实经停识别各相邻段是否离廊绕行（detour）并切出连续非绕行本线切片
    has_detour = False
    seg_detour = [False] * (len(ser) - 1)
    slices = []
    if stops is not None:
        c_names = cor_names if cor_names is not None else {x['name'] for x in st}
        l_extra = line_extra if line_extra is not None else set()
        full_real = [s.get('station_name') for s in stops
                     if s.get('station_name') and not s.get('virtual')]
        cur = [ser[0]]
        for j in range(len(ser) - 1):
            nm_a, nm_b = ser[j][4], ser[j + 1][4]
            detour = False
            if nm_a in full_real:
                ia = full_real.index(nm_a)
                if nm_b in full_real[ia + 1:]:
                    ib = full_real.index(nm_b, ia + 1)
                    for mn in full_real[ia + 1:ib]:
                        if mn and mn not in c_names and mn not in l_extra:
                            detour = True
                            break
            seg_detour[j] = detour
            if detour:
                has_detour = True
                if len(cur) >= 2:
                    slices.append(cur)
                cur = [ser[j + 1]]
            else:
                cur.append(ser[j + 1])
        if len(cur) >= 2:
            slices.append(cur)

    # 2026-11-29 Step 1 对称单段纯运速上限（仅对限速普速/混跑走廊 vmax_seg < 400 启用）；
    # 2026-12-01 补强：若超速段本身是明确离廊绕行段（如跨秦沈+哈大高铁的动车在沈阳北以北经停哈大高铁站），
    # 不一票否决整趟车，改由非绕行本线切片（>=50km 且速度合法）判定资格，避免误踢秦沈段正常车次。
    vlim = segment_speed_limit(cor)
    vlim_detour_hit = False
    if vlim < MAX_PLAUSIBLE_KPH:
        for _j in range(len(ser) - 1):
            _ia, _ib = ser[_j][0], ser[_j + 1][0]
            if 0 <= _ia < len(st) and 0 <= _ib < len(st):
                _ka, _kb = st[_ia].get('km'), st[_ib].get('km')
                _dt_s = ser[_j + 1][1] - ser[_j][2]
                if _ka is not None and _kb is not None and _dt_s > 0:
                    _dk = abs(_kb - _ka)
                    if _dk >= 30 and (_dk / (_dt_s / 60.0)) > vlim:
                        if seg_detour[_j]:
                            vlim_detour_hit = True
                        else:
                            return False

    def _has_valid_nondetour_slice():
        if not has_detour or not slices:
            return False
        ref_f = float(ref) if ref else None
        for sl in slices:
            sk0, sk1 = st[sl[0][0]].get('km'), st[sl[-1][0]].get('km')
            if sk0 is None or sk1 is None:
                continue
            sd = abs(sk1 - sk0)
            sdt = sl[-1][1] - sl[0][2]
            if sd < 50 or sdt <= 0:
                continue
            sp = sd / (sdt / 60.0)
            if vmax and sp > float(vmax):
                continue
            if not ref_f or sp >= ref_f * 0.5:
                return True
            smdw = sum(s[3] for s in sl[1:-1])
            swait = any(s[3] >= MIN_DWELL_FOR_WAIT for s in sl[1:-1])
            srdt = sdt - smdw
            if swait and srdt > 0 and (sd / (srdt / 60.0)) >= ref_f * C20_RUN_RATIO:
                return True
        return False

    if vlim_detour_hit:
        return _has_valid_nondetour_slice()

    i0, i1 = ser[0][0], ser[-1][0]
    if not (0 <= i0 < len(st) and 0 <= i1 < len(st)):
        return True
    k0, k1 = st[i0].get('km'), st[i1].get('km')
    if k0 is None or k1 is None:
        return True
    dt = ser[-1][1] - ser[0][2]
    if dt <= 0:
        return True
    dist = abs(k1 - k0)
    # 短区间不做判定：时刻是整分钟的，30 km 差 1 分钟就是 30 km/h 的误差，
    # 会把「跑得正好的车」误杀。50 km 以上才有稳定的速度分辨力。
    if dist < 50:
        return True
    pace = dist / (dt / 60.0)
    if vmax and pace > float(vmax):
        if has_detour:
            return _has_valid_nondetour_slice()
        return False
    if ref and pace < float(ref) * 0.5:
        ref_f = float(ref)
        # C-20b（2026-11-28）：短途本线车因待避长停拉低含停站旅速的恢复通道
        mid_dw = sum(s[3] for s in ser[1:-1])
        has_wait = any(s[3] >= MIN_DWELL_FOR_WAIT for s in ser[1:-1])
        run_dt = dt - mid_dw
        if has_wait and run_dt > 0 and (dist / (run_dt / 60.0)) >= ref_f * C20_RUN_RATIO:
            return True
        # C-20c（2026-11-28 / 2026-12-01 扩展）：传了完整经停时区分「纯本线密集停站」与「离廊绕大弯」
        if stops is not None:
            if not has_detour:
                # B1：纯本线站站停短途高铁（无离廊绕路），扣除起停加减速损耗后巡航均速 >= 0.65×ref
                if has_wait and len(ser) >= 3:
                    cruise_dt = run_dt - (len(ser) - 2) * C20_STOP_LOSS
                    if cruise_dt > 0 and (dist / (cruise_dt / 60.0)) >= ref_f * C20_CRUISE_RATIO:
                        return True
            else:
                # B2：离廊绕大弯跨线车（如沪昆 D3145、京哈 D7766、宁蓉 C834），
                # 存在 >= 50km 的连续非绕行本线子段，满足以下线表自证之一即放行：
                #   (a) 含单线归属站（len(_STA_LINES)==1），速度 >= 0.5×ref 或纯运速 >= 0.60×ref；
                #   (b) 含唯一线相邻站对（len(lines_between)==1），且旅行速度 >= 0.70×ref（防普速/并行线蹭入）。
                _line_index()
                for sl in slices:
                    has_uniq = any(len(_STA_LINES.get(s[4]) or ()) == 1 for s in sl)
                    has_uniq_pair = False
                    if not has_uniq:
                        for q in range(len(sl) - 1):
                            lb = lines_between(sl[q][4], sl[q + 1][4])
                            if lb and len(lb) == 1:
                                has_uniq_pair = True
                                break
                    if not has_uniq and not has_uniq_pair:
                        continue
                    sk0, sk1 = st[sl[0][0]].get('km'), st[sl[-1][0]].get('km')
                    if sk0 is None or sk1 is None:
                        continue
                    sd = abs(sk1 - sk0)
                    sdt = sl[-1][1] - sl[0][2]
                    if sd < 50 or sdt <= 0:
                        continue
                    sp = sd / (sdt / 60.0)
                    if vmax and sp > float(vmax):
                        continue
                    if has_uniq:
                        if sp >= ref_f * 0.5:
                            return True
                        smdw = sum(s[3] for s in sl[1:-1])
                        swait = any(s[3] >= MIN_DWELL_FOR_WAIT for s in sl[1:-1])
                        srdt = sdt - smdw
                        if swait and srdt > 0 and (sd / (srdt / 60.0)) >= ref_f * C20_RUN_RATIO:
                            return True
                    elif sp >= ref_f * C20_SLICE_UNIQ_RATIO:
                        return True
        return False
    return True


def online_train(cor, pool, subset=None, min_keep=6):
    """C-19/C-20 线路归属：哪些车**确实跑这条物理线**。

    返回 `(在线样本, 被剔除趟数)`。剖面拟合只该用「在线」样本。

    `pool` 必须是**整池**，`subset` 才是要筛的那一组（默认整池）。这一点是硬的：
    参考速度 `corridor_ref_pace` 按（走廊, 池日期）缓存，用子池调用会把一个
    只由该档车算出的参考速度写进缓存，污染整条走廊后续所有判定——C-20 的
    速度下限随之错位，同一批车在别的档里会被误判成「不跑本线」。

    为什么必须在这里筛：`fit_profile` 原用「某区间均速 > `segment_speed_limit`」
    当排除代理，可那个量是**拟合约束**（区间均速上限 vmax_seg），不是线路归属
    判据。普速线声明 `vmax`=90 时，借道并行高速线的 G 车区间均速 180–198 仍能
    从 200 这道口子穿过去，于是两条物理线路的车混进同一个拟合样本：沈大线
    202 趟池里 117 趟是在沈大高速线上跑的 G 车，中速档（pace 84–193，跨过
    两条线的空档）只剩 14 趟可用样本、18 个未知量，解被岭回归与边界钉住，
    残差 34.7 分——这不是这条线烂，是样本里混进了另一条线。

    判定本身一直用 `_line_pace_ok`（C-19 上限 vmax、C-20 下限 ref×0.5），
    这里把同一口径用到样本筛选上，阈值一个不改。

    样本太薄（< `min_keep` 趟）时原样返回，不做无根据的裁剪。
    """
    src = pool if subset is None else subset
    if not src:
        return dict(src), 0
    ref = corridor_ref_pace(cor, pool)
    cor_names = {s['name'] for s in (cor.get('stations') or [])}
    line_extra = corridor_line_extra(cor)
    kept = {}
    for code, stops in src.items():
        if _line_pace_ok(cor, stop_series(cor, stops), ref, stops, cor_names, line_extra):
            kept[code] = stops
    if len(kept) < min_keep:
        return dict(src), 0
    return kept, len(src) - len(kept)


def corridor_tol(cor, pool):
    """C-6：候选召回容差。

    两步，缺一不可：

    1. **按分档剖面算 P90，不按全池**。判定实际用的是按速度分档的剖面
       （H/Z/T/K），全池混合剖面把不同等级混在一起，残差没有意义：
       实测 兰新 111 分 → H 档 6.4；京哈普速 88 → 6.8；沪昆高铁 59 → 7.0。
    2. **上限压到 3 分（EDGE_TOL），不跟着残差放大**。通过时刻来自实测锚点插值，
       物理误差就是 ±1–2 分；剖面残差大，说明**这条线的结论整体不可靠**，
       应该标「低置信走廊」，而不是放宽容差把窗口外 8 分钟的车捞进来当待定。
       旧口径 27 条走廊顶在 9 分，直接后果就是车次页一片「窗外 6–8 分的候补」。

    正反共用一个值（取两方向较大者），否则同一事件两端容差不同。
    """
    key = (cor.get('_key'), cor.get('_pool_day') or '')
    hit = _TOL_CACHE.get(key)
    if hit is not None:
        return hit
    # Step 2（prof_als_c）：全在线池双线性 ALS 剖面已内置连续车速因子 α_t，
    # 直接用正反两向在线全池的 ALS 残差 P90（取较大者）定走廊 tol。
    p90s = []
    for c in (cor, mirror_cor(cor)):
        sub_on, _ = online_train(c, pool)
        pf = fit_profile(c, sub_on, verbose=False)
        if pf and pf.get('resid_p90') is not None:
            p90s.append(pf['resid_p90'])
    p90 = max(p90s) if p90s else None
    if p90 is None:
        tol = EDGE_TOL
    else:
        # 下限 1（极其精确的走廊不放水），上限 3（物理误差量级）
        tol = max(1, min(int(round(p90)), EDGE_TOL))
    _TOL_CACHE[key] = tol
    _P90_CACHE[key] = p90
    return tol


def corridor_p90(cor, pool):
    """该走廊分档剖面的残差 P90；> 5 分标「低置信走廊」，页面提示结论仅供参考。"""
    corridor_tol(cor, pool)
    return _P90_CACHE.get((cor.get('_key'), cor.get('_pool_day') or ''))


def meas_table(cor, pool):
    """取（或建）本走廊的实测表。按 (走廊, 方向) 缓存，跨车次复用。"""
    key = _dir_key(cor)
    hit = _MEAS_CACHE.get(key)
    if hit is not None:
        return hit
    t = build_meas(cor, pool)
    _MEAS_CACHE[key] = t
    return t


def profile_cached(cor, pool, code=None):
    """Step 2（prof_als_c）缓存版：按 (走廊+方向, 池日期, 池规模) 缓存全在线池 ALS 剖面。"""
    key = (_dir_key(cor), cor.get('_pool_day') or '', len(pool or {}))
    cache = _PROF_CACHE.setdefault(key, {})
    if '*' in cache:
        return '*', pool, cache['*']
    sub_on, _n_off = online_train(cor, pool)
    prof = fit_profile(cor, sub_on, verbose=False)
    cache['*'] = prof
    return '*', pool, prof


_MED_CACHE = {}


def med_table_cached(cor, pool):
    """Step 2（med_ex12_c）缓存版：构建与 build_site.py 逐键逐位一致的稀疏纯运比表。"""
    if not pool:
        return {}
    key = (_dir_key(cor), cor.get('_pool_day') or '', len(pool))
    hit = _MED_CACHE.get(key)
    if hit is not None:
        return hit
    _g, _sub, prof = profile_cached(cor, pool)
    if not prof:
        _MED_CACHE[key] = {}
        return {}
    sub_on, _ = online_train(cor, pool)
    # 只为池中实际出现的相邻停站大跨度 (i0, i1) 建表，与 build_site.py 打包键集逐位同构
    nspans = set()
    for st in pool.values():
        ser = stop_series(cor, st)
        for j in range(len(ser) - 1):
            if ser[j + 1][0] - ser[j][0] >= 2:
                nspans.add((ser[j][0], ser[j + 1][0]))
    tbl = build_med_ratio_table(cor, sub_on, prof, needed_spans=nspans)
    _MED_CACHE[key] = tbl
    return tbl


def same_source_pt(cor, pool_stops, code, prof=None):
    """该车在走廊各站的通过时刻（Step 2：prof_als_c + med_ex12_c，两端同源 O(1) 查表）。"""
    st = (pool_stops or {}).get(code)
    if not st:
        return None
    ser = stop_series(cor, st)
    if len(ser) < 2:
        return None
    up = ser[-1][0] > ser[0][0]
    dk = _dir_key(cor)
    k = (dk, cor.get('_pool_day') or '', code)
    sig = tuple(s[0] for s in ser)          # 站序指纹：防池被换后静默复用
    hit = _PT_CACHE.get(k)
    if hit is not None:
        got_sig, got = hit
        if got_sig != sig:
            _PT_ANOM.append({'kind': 'cache_sig_mismatch', 'key': str(k),
                             'old': list(got_sig)[:6], 'new': list(sig)[:6]})
        return got
    if not up:
        _PT_ANOM.append({'kind': 'dir_mismatch_query', 'cor': str(dk), 'code': code})
    _g, _sub, prof2 = profile_cached(cor, pool_stops, code)
    if prof2 is None:
        _PT_CACHE[k] = (sig, None)
        return None
    bidx = _bypassed_indices(cor, st)
    med_tbl = med_table_cached(cor, pool_stops)
    v = pass_times(cor, ser, prof2, med_tbl, _virtual_indices(cor, st), bidx)
    _PT_CACHE[k] = (sig, v)
    return v


def _true_terminal_name(stops):
    """该车**全程完整经停序列**的最后一站名；拿不到就返回 None。

    必须用 12306 图定的完整经停（cache 里 stops 的原始序列），**不能**用
    stop_series() 的结果——后者只保留本走廊内的站，它的末站是「走廊末站」。
    T56 到北京丰台（arr 623 / dep 693）就是被「走廊末站」误判成终到站的：
    那趟车在北京丰台之后还要继续开去天津，那 70 分钟是真实停站。

    None 表示数据缺失（序列为空/全无站名）。调用方**不得**猜测终到站，
    只按「不做过滤、保持旧口径」处理，并把 no_terminal_data 记进结果。
    """
    if not stops:
        return None
    for s in reversed(stops):
        if s.get('virtual'):
            continue
        nm = s.get('station_name')
        if nm:
            return nm
    return None


def _legacy_judge_overtaken(cor, code, target_ser, prof, points, pool_stops, tol=None,
                            target_stops=None):
    """【已废弃】CONTRACT v1 起由 judge_pair() 取代，保留仅为历史比对，禁止调用。
    谁踩了我：目标车在站里长停，别的车从它眼前通过。

    judge() 回答的是「我踩了谁」。但慢车（普速、被待避的车）永远是「被踩」那一方，
    那个方向恒为 0，报告里只剩一片踩空，什么信息都没有。这个函数补上反方向。

    判据与 judge 的嵌套不等式同源，只是角色对调：
      目标车在站 i 停 [a, d]，另一辆车在同站进站时刻 > a 且离开时刻 < d
      → 后到先走，那辆车踩了目标车。

    两个必查的前提：
      · **必须同方向**。对向车也会在同一站先后到达，但那不是越行，只是会让。
      · 对方必须经过这个站（落在它的经停区间内），否则谈不上通过。

    终到站口径（P03-FIX）：`target_stops` 传目标车的**完整经停序列**，
    其最后一站是「全程真终到站」。车到终点后不再发车，那里的长时间停留
    不是待避窗口，要从 waits 里排除。传 None 时不做过滤（旧行为）。
    """
    tol = EDGE_TOL if tol is None else tol
    term = _true_terminal_name(target_stops) if target_stops else None
    waits = [(i, a, d, dw, nm) for (i, a, d, dw, nm) in target_ser
             if dw >= MIN_DWELL_FOR_WAIT and not (term and nm == term)]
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
        # 同源（L2）：求「对方车 other」通过各站的时刻，用它**自己的**剖面与
        # 实测表，不再借用目标车的 points/prof。否则同一 (车, 站) 会有两份
        # 估计（差值实测 0–3.58 分），足以让同一事件在两端一确认一待定。
        # 取不到时回退旧路径，保证不因数据缺失把整趟车的记录清空。
        pt = same_source_pt(cor, pool_stops, other, prof)
        if pt is None:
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


def _legacy_judge(cor, target_code, target_ser, pt, pool_stops, tol=None):
    """【已废弃】CONTRACT v1 起由 judge_pair() 取代，保留仅为历史比对，禁止调用。
    三重校验判定，返回 (确认踩点, 弱候选, 未定位)。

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
        # 终到站口径（P03-FIX）：候选车（被越行、正在等待的那趟）的
        # **全程真终到站**不进候选窗口——车到终点后不再发车，那段长停不是待避。
        # 注意这里取的是候选车自己的完整经停（stops），不是被分析车，也不是
        # stop_series 的末站（那是「走廊末站」）。
        cterm = _true_terminal_name(stops)
        if cterm is None:
            notes.append((code, 'no_terminal_data（候选车经停缺站名，未做终到站过滤）',
                          None))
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

        # 候选停站：非目标车办客站、Δ 翻转区间内部、且**不是候选车自己的真终到站**
        pool = []
        for i, a, d, dw, nm in ser:
            if i not in pt or pt[i]['stop']:
                continue
            if delta_flip is not None and not (delta_flip[0] < i < delta_flip[1]):
                continue
            if cterm and nm == cterm:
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

        # L3-严（B2′ 裁决口径）：0 <= margin < EDGE_TOL 一律待定（含 forced 命中）；
        # margin < 0 仍走原有 near / forced 独立规则（forced 仍进确认候选）。
        _l3_weak = (0 <= margin < EDGE_TOL)
        _l3_bucket = weak if _l3_weak else hits
        # C-29：forced 只证明区间内发生交换，不证明在**本站**发生。
        # 通过时刻落在窗口外超过 EDGE_TOL → 降为待定，站点标存疑（与 _classify 同口径）。
        if forced and (not inside) and (-margin) > EDGE_TOL:
            rec['grade'] = 'C'
            rec['tags'] = ['edge_outside', 'anchor_uncertain']
            rec['reason'] = ('区间内唯一长停站，但推算通过时刻在停站窗口外 %.1f 分，站点存疑'
                             % (-margin))
            weak.append(rec)
        elif forced and dw >= MIN_DWELL_FOR_WAIT:
            rec['grade'] = 'A' if (dw >= STRONG_DWELL and inside and margin >= 3) else (
                'B' if dw >= STRONG_DWELL else 'C')
            rec['reason'] = '区间内唯一长停站，由「越行只能发生在车站」强制锁定'
            _l3_bucket.append(rec)
        elif forced:
            rec['grade'] = 'C'
            rec['reason'] = '区间内唯一长停站但仅 %d 分，勉强' % round(dw)
            _l3_bucket.append(rec)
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
            _l3_bucket.append(rec)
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


# ── 统一判定（CONTRACT v1，C-1 ~ C-12）──────────────────────────────
# 旧 judge() / judge_overtaken() 已废弃为 _legacy_*，**不得再调用**。
# 本函数对每一对 (本车, 对方车) 只判定一次，同时产出两个方向的记录：
#   本车是通过方 → hits / weak      本车是停站方 → taken / taken_weak
# 两个方向共用同一次判定，因此「一端有一端没有」在结构上不可能发生。

def _pair_verdict(et, eo):
    """单站定序：谁的 [arr,dep] 整体落在对方窗口内。

    et / eo 为 {'arr','dep','dwell','stop','name'}。
    返回 (role, margin, inside)：
      role='T' 本车是通过方；'O' 对方是通过方；None 无法判定
      margin>0 严格嵌套的余量；=0 同刻贴边；<0 越界（负余量）
    """
    aT, dT = et['arr'], et['dep']
    aO, dO = eo['arr'], eo['dep']
    if abs(aT - aO) < 1e-9 and abs(dT - dO) < 1e-9:
        return None, 0.0, False
    vT = max(aO - aT, dT - dO)      # 本车越出对方窗口的量
    vO = max(aT - aO, dO - dT)      # 对方越出本车窗口的量
    if vT <= 0 < vO:
        return 'T', -vT, vT < 0
    if vO <= 0 < vT:
        return 'O', -vO, vO < 0
    if vT <= 0 and vO <= 0:
        return None, 0.0, False     # 两个方向都嵌套（窗口相同）→ 无法判定
    if abs(vT - vO) < 1e-9:
        return None, 0.0, False     # 两侧越界量相同：窗口刚接触/对称，无法判定谁越行
    if vT < vO:
        return 'T', -vT, False
    return 'O', -vO, False


def _stop_index(stops, nm):
    for k, s in enumerate(stops or ()):
        if s.get('station_name') == nm:
            return k
    return -1


def _pair_on_corridor(nm, cor_names, p_stops, w_stops):
    """C-22：越行必须发生在「同一条走廊的同一段径路」上。

    两条判据，任一不成立就不记（两端同判，保持对称）：

    1. **停站方必须真的在这条线上**：它在本站的前后两个停靠站，至少要有一个
       在本走廊内。都不在 → 它只是在本站「端点接入」，本走廊对它没有任何
       径路证据，两车很可能分属不同车场。
       实测：成都东的 G969（前新都东 / 后内江北）、福州的 G1644
       （前福州南 / 后建瓯西）都是这一类，它们只在枢纽站与本走廊共用一个站名。

    2. **通过方必须到过这一站**：通过方在本站不能是它的始发站。始发车没有
       「到达」，不存在「后到先走」，它先开走不等于越过了谁。
       实测：成都东 18:58 始发的 G8559 就是这一类。

    任一方缺原始经停数据时不做该条判定（保持原行为，不因缺数据而误删）。
    """
    if w_stops:
        k = _stop_index(w_stops, nm)
        if k >= 0:
            prev = w_stops[k - 1].get('station_name') if k > 0 else None
            nxt = (w_stops[k + 1].get('station_name')
                   if k + 1 < len(w_stops) else None)
            if prev not in cor_names and nxt not in cor_names:
                return False
    if p_stops:
        if _stop_index(p_stops, nm) == 0:
            return False
    return True


_LINE_STA_CACHE = {}


def _line_stations():
    """{官方线名: {站名}}，来自 data/gtfs/lines.json（759 条线，只读一次）。"""
    if not _LINE_STA_CACHE:
        p = os.path.join(BASE, 'data', 'gtfs', 'lines.json')
        try:
            d = json.load(open(p, encoding='utf-8'))
        except Exception:
            d = {}
        _LINES_RAW.update(d)
        for k, rows in d.items():
            _LINE_STA_CACHE[k] = {(r[1] or '').strip() for r in rows
                                  if (r[1] or '').strip()}
    return _LINE_STA_CACHE


def corridor_line_extra(cor):
    """本走廊所用官方线（chain）上的站名，扣掉走廊站表已有的那些。

    用途见 C-23：判断某趟车在走廊内的「中途实停站」是否还在这条线上。
    扣掉走廊站名是为了体积——只剩「线上有、走廊没收录」的差集。
    """
    names = {s['name'] for s in cor['stations']}
    u = set()
    for entry in (cor.get('chain') or []):
        # 四元素条目（带站区间切片）取线与整条线一致：多收几个站只是让 C-23
        # 更保守（更不容易判「离开本线」），不会凭空造出站来。
        u |= _line_stations().get(entry[0], set())
    return u - names


_LINE_IDX = {}
_STA_LINES = {}
_PAIR_LINES = {}
_LINES_RAW = {}


def _line_index():
    """{线名: {站名: 站序}} 与 {站名: {线名}}，供 C-24 判断「同一对站分属哪几条线」。"""
    if _LINE_IDX:
        return
    _line_stations()                    # 确保 _LINES_RAW 已加载
    for ln, rows in _LINES_RAW.items():
        idx = {}
        for r in rows:
            nm = (r[1] or '').strip()
            if nm and nm not in idx:
                idx[nm] = len(idx)
        _LINE_IDX[ln] = idx
        for nm in idx:
            _STA_LINES.setdefault(nm, set()).add(ln)


def line_station_lists():
    """{官方线名: [站名, ...]}，打包给网页端做 C-24（同站不同线）判定。约 87 KB。"""
    _line_stations()
    out = {}
    for ln, rows in _LINES_RAW.items():
        names = []
        for r in rows:
            nm = (r[1] or '').strip()
            if nm and (not names or names[-1] != nm):
                names.append(nm)
        if names:
            out[ln] = names
    return out


# C-24 径路补全（2026-11-27）：官方线表是「线—站序列」粒度，跨线路所的多段径路
# 查不出共同线，lines_between 返回 None（判不出 → 保守放行到时刻判定）。下面这些站对
# 经核实**只有一条径路**，补在这里，让 C-24b 能按「唯一且不同」正常判定。
#
# 为什么不写进 data/gtfs/lines.json：① 泗水南本来不在大王庄联络线上，塞进去等于伪造
# 线数据；② 那个文件每次 `sync` 都会被重写，人工改动留不住。所以补在判定层，
# 只影响这两个站之间的判定，其它站对一律原样。
#
# 曲阜东的背景：曲阜东同时属于京沪高速线、大王庄联络线、南夏宋联络线（后两条都是
# 联络线端点），日兰高速线正线并不经过它、经过的是曲阜南。日兰方向的车要停曲阜东，
# 必须经大王庄所下联络线进站——这就是「德州东（京沪高速线 vs 石济客专线）」的同构情形。
_PATH_ONLY_PAIRS = {
    '曲阜东|泗水南': '大王庄联络线',      # 泗水南—日兰—大王庄所—大王庄联络线—南夏宋所—南夏宋联络线—曲阜东
}


def lines_between(a, b):
    """同时包含 a、b 的官方线集合（不区分先后）。判不出返回 None。"""
    if not a or not b or a == b:
        return None
    key = (a, b)
    if key in _PAIR_LINES:
        return _PAIR_LINES[key]
    _line_index()
    la, lb = _STA_LINES.get(a), _STA_LINES.get(b)
    out = None
    if la and lb:
        hit = la & lb
        out = set(hit) or None
    if out is None:                       # 跨线路所的径路：线上没有共同线，按补全表判
        _pn = _PATH_ONLY_PAIRS.get('|'.join(sorted((a, b))))
        if _pn:
            out = {_pn}
    _PAIR_LINES[key] = out
    return out


def _lines_split(stops, station, ser, i):
    """C-24：该车在 station 的「进站段」与「出站段」各属于哪些官方线。

    返回 (lin, lout)，各自可能是 None（判不出）。
    太原的例子：太原南→太原 同时属于石太客专与大西高速（共用段），
    所以进站段判不出差别；差别在出站段——太原→阳泉北只属石太、
    太原→忻州西只属大西。因此判据取**出站段**。
    """
    if not stops:
        return None, None
    full = [s.get('station_name') for s in stops]
    a = b = None
    if station in full:
        k = full.index(station)
        a = full[k - 1] if k > 0 else None
        b = full[k + 1] if k + 1 < len(full) else None
    else:
        for idx, _x, _y, _z, nm in (ser or ()):
            if idx < i:
                a = nm
            elif idx > i and b is None:
                b = nm
    return lines_between(a, station), lines_between(station, b)


def _passer_left_line(p_stops, p_ser, i, station, cor_names, line_extra):
    """C-23：通过方的通过时刻是**插值**出来的，要检查它中途是否已经离开本线。

    只对「通过方在本站不停车」生效——停车的情形有真实到发时刻，不是插值。
    取通过方在本走廊内紧邻该站的前后两个停靠站 A、B，看它在 A、B 之间还有哪些
    实际停靠站；只要有一个既不在本走廊站表、也不在本走廊所用官方线上，
    就说明中途走的是别的线，本站的通过时刻是沿错误的线插出来的。

    典型：`G1688@三明北`——它在昌福线只停福州、南昌西两端，中途经停
    建瓯西/南平市/上饶/鹰潭北（合福+沪昆），通过时刻是沿昌福线硬插的。
    """
    if p_stops and station in {s.get('station_name') for s in p_stops}:
        return False                     # 在本站停车 → 真实时刻，不适用
    prevn = nextn = None
    for idx, _a, _d, _dw, nm in (p_ser or ()):
        if idx < i:
            prevn = nm
        elif idx > i and nextn is None:
            nextn = nm
    if not prevn or not nextn:
        return False                     # 本站在通过方走廊跨度的边缘
    full = [s.get('station_name') for s in p_stops]
    if prevn not in full or nextn not in full:
        return False
    a, b = full.index(prevn), full.index(nextn)
    outside = [x for x in full[a + 1:b] if x and x not in cor_names]
    return any(x not in line_extra for x in outside)


def _prior_common_stops(p_stops, w_stops, station):
    """本站之前（按各自经停顺序）两车共同停靠过的站数。方向无关。

    用 stops 自身顺序取「之前」，不借走廊下标——反向车次在走廊里下标递减，
    拿 `idx < i` 会把「之后」当成「之前」（2026-11-24 踩过）。
    """
    if not p_stops or not w_stops:
        return 0
    pn = [s.get('station_name') for s in p_stops if not s.get('virtual')]
    wn = [s.get('station_name') for s in w_stops if not s.get('virtual')]
    if station not in pn or station not in wn:
        return 0
    return len(set(pn[:pn.index(station)]) & set(wn[:wn.index(station)]))


def _c24_same_line_strong(cor, i, p_stops, w_stops, p_ser, w_ser, station):
    """C-24 恢复通道：两车是否「确实在同一条线上跑到本站」。

    两个条件任一成立即可：
      · 本站之前共同停靠 ≥ C24_MIN_COMMON 站（一路同行，站名交集做不出这种一致性）；
      · 两车在走廊内的共同起跑段 ≥ C24_MIN_SPAN_KM（长区间已过 C-19 速度判据，
        再用里程兜住「共同停靠少但确实同线」的直达车）。

    都不成立 → 证据不足，维持原排除（宁可漏恢复，不可放大站名交集噪声）。
    """
    if _prior_common_stops(p_stops, w_stops, station) >= C24_MIN_COMMON:
        return True
    if not p_ser or not w_ser:
        return False
    st = cor['stations']
    if i >= len(st):
        return False
    s0 = max(p_ser[0][0], w_ser[0][0])
    if s0 >= len(st):
        return False
    k0, k1 = st[s0].get('km'), st[i].get('km')
    if k0 is None or k1 is None:
        return False
    return abs(k1 - k0) >= C24_MIN_SPAN_KM


def _classify(margin, inside, p_entry, dw_w, forced, tol):
    """把一个已定序的候选分成 (bucket, grade, tags, reason)。

    2026-10-30 用户裁决（10 条案例）后调整三处：
      ② 0 分停站不再降级——「这是我们这么定义的」，按普通通过处理，只留 `zero_dwell` 标签；
      ④ 贴边不再一律待定——**通过式越行**（通过方不在该站停车、停站方停 ≥5 分）在
         估算误差内直接确认，因为「位置交换」本身是强证据；
      ⑤ forced 从「恒待定」升为「确认 B」，但锚点站标 `anchor_uncertain`
         ——踩车成立，只是无法精确到某一站。
    """
    tags = []
    pdw = p_entry.get('dwell') or 0.0
    if p_entry.get('stop'):
        if pdw <= 0:
            tags.append('zero_dwell')
        elif pdw < MIN_DWELL_FOR_WAIT:
            tags.append('dual_stop')
        else:
            tags.append('dual_stop_long')
    tags.append('wait_evidence' if dw_w >= MIN_DWELL_FOR_WAIT else 'wait_unknown')
    if forced:
        tags.append('forced')
    pure_pass = (not p_entry.get('stop')) and dw_w >= MIN_DWELL_FOR_WAIT

    if margin > 0 and inside:
        if 'dual_stop_long' in tags:
            return 'weak', 'C', tags, '双长停（通过方也停 ≥5 分），可能不同车场'
        if margin < 1:
            if pure_pass:
                return ('hits', 'B', tags + ['edge_inside'],
                        '通过式越行，余量不足 1 分但在估算误差内')
            return ('weak', 'C', tags + ['edge_inside'],
                    '通过时刻贴窗口内边界，余量不足 1 分')
        if pure_pass:
            # C-21：通过式越行——「后车从眼前过去」本身就是强证据，
            # 余量 >=1 分即给 B；只有停站够长且余量够大才升 A。
            g = 'A' if (dw_w >= STRONG_DWELL and margin >= 3) else 'B'
        elif dw_w >= STRONG_DWELL and margin >= 3:
            g = 'A'
        elif dw_w >= STRONG_DWELL or margin >= 2:
            g = 'B'
        else:
            g = 'C'
        if 'dual_stop' in tags and g == 'A':
            g = 'B'          # C-4：双停最高 B
        reason = ('双停越行：通过方也停 %d 分' % round(pdw)) if 'dual_stop' in tags \
            else '本车停站期间该车进站又出站（后到先走）'
        return ('hits' if g in ('A', 'B') else 'weak'), g, tags, reason
    if margin >= 0:
        if pure_pass:
            # C-28：通过式越行 + 与边界同刻，位置交换成立，按 3 分误差直接确认
            return ('hits', 'B', tags + ['edge_touch'],
                    '通过时刻与窗口边界同刻（估算误差内），按位置交换确认')
        return 'weak', 'C', tags + ['edge_touch'], '通过时刻与窗口边界同刻，无法判定'
    if forced:
        # C-29：forced 只证明「区间内位置交换成立」，不证明交换发生在**这一站**。
        # 通过时刻落在窗口外 ≤EDGE_TOL 还在估算误差内，按确认 B 保留；
        # 超出 EDGE_TOL 说明「本站没发生待避」已有定量依据，降为待定、站点标存疑。
        if -margin <= EDGE_TOL:
            return ('hits', 'B', tags + ['edge_outside', 'anchor_uncertain'],
                    '区间内位置交换成立（±%d 分估算误差），具体站可能不在此处' % FORCED_TOL)
        return ('weak', 'C', tags + ['edge_outside', 'anchor_uncertain'],
                '区间内位置交换成立，但推算通过时刻在停站窗口外 %.1f 分，站点存疑' % (-margin))
    if -margin <= EDGE_TOL and pure_pass:
        # C-28：通过式越行，窗口外 3 分以内一律确认（原来只放到 1 分）
        return ('hits', 'B', tags + ['edge_outside'],
                '通过式越行，余量 %.1f 分在 3 分估算误差内' % (-margin))
    return ('weak', 'C', tags + ['edge_outside'],
            '通过时刻在窗口外 %.1f 分，容差内候补' % (-margin))


def _cor_dir_ok(cor, stops):
    """该车在已方向归一的 cor 中主导方向是否为正向（ups > downs）。

    防止 V 形折返车（如京雄城际 G8913 廊坊北→大兴机场→固安东折返→北京西）
    被 stop_series 截取前半段误判成同向车，造成两侧镜像不一致。
    """
    if not stops:
        return True
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    ii = [cmap[s.get('station_name')] for s in stops if s.get('station_name') in cmap]
    if len(ii) < 2:
        return False
    ups = sum(1 for a, b in zip(ii, ii[1:]) if b > a)
    downs = sum(1 for a, b in zip(ii, ii[1:]) if b < a)
    return ups > downs


def judge_pair(cor, code, target_ser, pt, pool_stops, tol, prof=None,
               target_stops=None):
    """一次判定，两次投影。返回 dict：hits / weak / taken / taken_weak / notes。

    C-32b（2026-11-26）起不再接收走廊级 lowconf：低置信判据改为读 `pt[i]['dleg']`
    （该站两条腿的分歧，由 `pass_times` 顺带算出）。走廊 profP90 只留作页面提示，
    不再参与事件判定。
    """
    hits, weak, taken, taken_weak, notes = [], [], [], [], []
    lo, hi = target_ser[0][0], target_ser[-1][0]
    t_up = target_ser[-1][0] > target_ser[0][0]
    _cor_names = {s['name'] for s in cor['stations']}
    _line_extra = corridor_line_extra(cor)
    term_t = _true_terminal_name(target_stops) if target_stops else None
    if target_stops is not None and term_t is None:
        notes.append((code, 'no_terminal_data（本车经停缺站名，未做终到站过滤）', None))
    if pt is None:
        pt = pass_times(cor, target_ser, prof, None)
    # C-19：本车是否属于本走廊（不通过时整趟不产出事件，两端同时不记，保持对称）
    _ref = corridor_ref_pace(cor, pool_stops)
    _t_pace_ok = _line_pace_ok(cor, target_ser, _ref, target_stops, _cor_names, _line_extra)
    _t_ok = _t_pace_ok and _cor_dir_ok(cor, target_stops)
    if not _t_pace_ok:
        notes.append((code, 'off_line（本车在本走廊的实测速度超过 vmax，判定为不跑本线）', None))

    for other, stops_o in pool_stops.items():
        if other == code:
            continue
        if not _cor_dir_ok(cor, stops_o):
            continue
        ser_o_full = stop_series(cor, stops_o)
        if len(ser_o_full) < 2:
            continue
        if (ser_o_full[-1][0] > ser_o_full[0][0]) != t_up:
            continue
        # C-19：任一方不属于本线，这一对根本不构成越行（两端同判，保持对称）
        if not _t_ok or not _line_pace_ok(cor, ser_o_full, _ref, stops_o, _cor_names, _line_extra):
            continue
        # C-20：线别隔离——高铁与普速不互相统计
        if not kind_ok(cor, other):
            continue
        pt_o = same_source_pt(cor, pool_stops, other, prof)
        if pt_o is None:
            pt_o = pass_times(cor, ser_o_full, prof, None)
        if not pt_o:
            continue
        term_o = _true_terminal_name(stops_o)
        if term_o is None:
            notes.append((other, 'no_terminal_data（对方经停缺站名，未做终到站过滤）', None))
        route_o = '%s→%s' % (stops_o[0]['station_name'], stops_o[-1]['station_name'])

        shared_idx = sorted(set(pt) & set(pt_o))
        if not shared_idx:
            continue
        # C-39（2026-11-28；2026-11-29 Step 1 升级为车对级最小模差统一定日）：
        # 在全部共同站中收集候选整数日偏移 k，取使 min_i |pt[i].arr - (pt_o[i].arr + 1440*k)|
        # 最小的统一 k*（平手取 |k| 更小者），兼顾跨 12h 长干线中途追及与双端严格对称，
        # 且避免逐站独立定日撕裂 Δ 翻转与 cands 去重。
        _cand_ks = set()
        for _si in shared_idx:
            _df = pt[_si]['arr'] - pt_o[_si]['arr']
            _cand_ks.add(int((_df + 720.0) // 1440.0))
            _cand_ks.add(-int((-_df + 720.0) // 1440.0))
        _best_k = 0
        _best_sc = None
        _diff0 = pt[shared_idx[0]]['arr'] - pt_o[shared_idx[0]]['arr']
        for _k in _cand_ks:
            _sh = _k * 1440.0
            _mg = min(abs(pt[_si]['arr'] - (pt_o[_si]['arr'] + _sh)) for _si in shared_idx)
            _sc = (round(_mg, 6), abs(_k), round(abs(_diff0 - _sh), 6))
            if _best_sc is None or _sc < _best_sc:
                _best_sc = _sc
                _best_k = _k
        _day_shift = _best_k * 1440.0

        # Δ 翻转（C-11：只作加分；2026-11-29 Step 1 修复：站 A 用 dep、站 B 用严格 arr、记录全部翻转区间）：
        # 避免 A 站内反超制造假翻转（111 条）、A 站停长差异漏检真翻转（249 对）及 B 站同分误判（216 对）。
        common = [i for i in shared_idx if pt[i].get('stop') and pt_o[i].get('stop')]
        flips_t, flips_o = [], []
        if len(common) >= 2:
            for k in range(len(common) - 1):
                c0, c1 = common[k], common[k + 1]
                # 本车越过对方：站 c0 对方先发、站 c1 对方晚到
                if (pt_o[c0]['dep'] + _day_shift) < pt[c0]['dep'] and (pt_o[c1]['arr'] + _day_shift) > pt[c1]['arr']:
                    flips_t.append((c0, c1))
                # 对方越过本车：站 c0 本车先发、站 c1 本车晚到
                if pt[c0]['dep'] < (pt_o[c0]['dep'] + _day_shift) and pt[c1]['arr'] > (pt_o[c1]['arr'] + _day_shift):
                    flips_o.append((c0, c1))

        cands = []
        for i in shared_idx:
            et = pt[i]
            if _day_shift != 0.0:
                _raw_eo = pt_o[i]
                eo = dict(_raw_eo, arr=_raw_eo['arr'] + _day_shift, dep=_raw_eo['dep'] + _day_shift)
            else:
                eo = pt_o[i]
            nm = cor['stations'][i]['name'] if i < len(cor['stations']) else et.get('name')
            if nm in (term_t, term_o):
                continue                      # C-8：两侧真终到站都不算窗口
            role, margin, inside = _pair_verdict(et, eo)
            if role is None:
                continue
            # C-22：两端都要「真的在这条线上」（停站方不是端点接入、通过方不是始发）
            _p_stops = target_stops if role == 'T' else stops_o
            _w_stops = stops_o if role == 'T' else target_stops
            if not _pair_on_corridor(nm, _cor_names, _p_stops, _w_stops):
                continue
            # C-23：通过时刻是插值时，还要证明它中途没离开本线
            _p_ser = target_ser if role == 'T' else ser_o_full
            _w_ser = ser_o_full if role == 'T' else target_ser
            if _passer_left_line(_p_stops, _p_ser, i, nm, _cor_names, _line_extra):
                continue
            # C-24：两车出站方向各自唯一所属的线不同 → 分属不同股道，不构成越行
            # 2026-11-24 增加恢复通道：出站分岔只说明「之后走不同线」，越行可能发生在
            # 分歧之前。若进站段能证明两车同线（并满足强度门槛），不排除；
            # 进站段是「多线共用段」时判不出差别（枢纽分场配线的特征），降为待定。
            _pin, _pout = _lines_split(_p_stops, nm, _p_ser, i)
            _win, _wout = _lines_split(_w_stops, nm, _w_ser, i)
            _c24_demote = False
            # C-24b/C-24c（2026-11-28 零交集推广）：两车进站线或出站线集合「完全零交集」
            # 即不可能共线（如杭昌高速线 vs {沪昆线, 沪昆高速线}）；只要双方共享任意一条线
            # （枢纽多线共用段），交集非空即放行，不误伤。出站零交集保留进站同线强恢复通道。
            if _pin and _win and _pin.isdisjoint(_win):
                continue
            if _pout and _wout and _pout.isdisjoint(_wout):
                _same_in = bool(_pin and _win and (_pin & _win))
                if not _same_in or not _c24_same_line_strong(
                        cor, i, _p_stops, _w_stops, _p_ser, _w_ser, nm):
                    continue
                if len(_pin) > 1 or len(_win) > 1:
                    _c24_demote = True    # 共用段：同一条线分不出，落待定
            if role == 'T':                   # 本车通过、对方在等
                p, w = et, eo
            else:                             # 对方通过、本车在等
                p, w = eo, et
            dw_w = w.get('dwell') or 0.0
            if dw_w < WEAK_DWELL:
                continue                      # C-5：停站方不够长停，不构成窗口
            # C-25：双方都停 ≥5 分 → 都在办客，谁也没从谁眼前过去，不构成越行
            if (p.get('dwell') or 0.0) >= MIN_DWELL_FOR_WAIT:
                continue
            # C-27：通过方在本站有真实到发时刻（它停车了）→ 没有估算误差，
            # 余量为负就是没发生越行，不该套容差当作「候补」。
            # 容差是为「插值出来的通过时刻」准备的，用在实测时刻上只会制造假待定。
            # 虚拟衔接点本身是推算通过时刻，不视为真实停车。
            if margin < 0 and _p_stops and \
                    nm in {s.get('station_name') for s in _p_stops if not s.get('virtual')}:
                continue
            _same_flips = flips_t if role == 'T' else flips_o
            _opp_flips = flips_o if role == 'T' else flips_t
            delta_flip = next((iv for iv in _same_flips if iv[0] < i < iv[1]), None)
            # 2026-11-29 Step 1 反向次序物理拦截（opp_flip）：
            # 若包含本站的相邻共停区间 (c0, c1) 上实际为对方反超通过方（反向 Δ 翻转），
            # 且无同向翻转支撑、且通过方在 (c0, c1) 内无 >= WEAK_DWELL 停站（排除真交替互超），
            # 则“通过方在本站越行对方”物理不可能，直接拦截（清零慢车反踩快车乌龙）。
            if delta_flip is None:
                _opp_iv = next((iv for iv in _opp_flips if iv[0] < i < iv[1]), None)
                if _opp_iv is not None:
                    _p_has_mid_stop = any(
                        _opp_iv[0] < _s[0] < _opp_iv[1] and _s[3] >= MIN_DWELL_FOR_WAIT
                        for _s in _p_ser
                    )
                    if not _p_has_mid_stop:
                        continue
            # C-7/C-7b：区间内唯一「时间可达（±FORCED_TOL）」的长停站才允许强制定位（两端严格对称）。
            # 若慢车在 20–30 分钟前曾为其他车停站待避（通过方当时远在窗口外），不应阻断唯一可达站触发 forced。
            forced = False
            if margin < 0 and not inside and delta_flip is not None \
                    and delta_flip[0] < i < delta_flip[1] and -margin <= FORCED_TOL:
                w_ser = ser_o_full if role == 'T' else target_ser
                p_pt = pt if role == 'T' else pt_o
                w_shift = _day_shift if role == 'T' else 0.0
                p_shift = 0.0 if role == 'T' else _day_shift
                w_wait = []
                for s in w_ser:
                    if delta_flip[0] < s[0] < delta_flip[1] and s[3] >= WEAK_DWELL:
                        pe = p_pt.get(s[0])
                        if pe is None:
                            continue
                        m_cand = min((pe['arr'] + p_shift) - (s[1] + w_shift),
                                     (s[2] + w_shift) - (pe['dep'] + p_shift))
                        if m_cand >= -FORCED_TOL:
                            w_wait.append(s)
                forced = len(w_wait) == 1
            # C-28：通过式越行的容差固定 3 分（用户裁决），不受走廊 tol（1–3）限制
            _pure_pass = (not p.get('stop')) and dw_w >= MIN_DWELL_FOR_WAIT
            _tol_eff = max(tol, EDGE_TOL) if _pure_pass else tol
            if margin < -_tol_eff and not forced:
                continue                      # C-6：超出容差且不满足 forced → 不记
            bucket, grade, tags, reason = _classify(margin, inside, p, dw_w, forced, tol)
            # C-24 共用段：进站段含多条线（枢纽分场配线），出站分岔不足以证明
            # 不同股道，但也不足以证明同股道 → 落待定，不进确认也不进榜单。
            # 必须挡在 C-26 之前，否则会被「区间换位」立刻提回 hits。
            if _c24_demote and bucket == 'hits':
                bucket, grade = 'weak', 'C'
                tags = tags + ['c24_shared_in']
                reason = '出站分岔，但进站段为多线共用（枢纽分场嫌疑）：%s' % reason
            # C-26：余量算不准时，用「区间内位置交换」补证。
            # 通过方在本站不停（或停 <3 分），而两车在相邻两站的先后顺序确实翻转
            # → 越行成立，只是具体差几分算不准。
            # C-29：区间换位只证明「越行发生在这两个共停站之间」，不证明发生在**这一站**。
            # forced 且通过时刻已落到窗口外 >EDGE_TOL 时不再补证，否则 C-29 的降级
            # 会被这里立刻提回 hits（实测 194 条全被提回）。
            # 2026-11-24 补前置：停站方必须真的构成待避窗口（dw_w >= MIN_DWELL_FOR_WAIT）。
            # 原来只查通过方（p.dwell < 3），停站方 3–4 分的正常办客也能被区间换位提到 B，
            # 与 C-5（窗口 ≥5 分）、C-25、C-28（纯通过式容差要求 dw_w ≥5）自相矛盾。
            # 实测 6 走廊 28 条 flip 提 B 全部落在停站方 3–4 分区间，此门禁一次清掉。
            if (bucket == 'weak' and not _c24_demote
                    and not (forced and (-margin) > EDGE_TOL)
                    and (p.get('dwell') or 0.0) < WEAK_DWELL
                    and dw_w >= MIN_DWELL_FOR_WAIT
                    and delta_flip is not None
                    and delta_flip[0] < i < delta_flip[1]):
                bucket, grade = 'hits', 'B'
                tags = tags + ['flip_proof']
                reason = '两端区间内位置交换成立（通过时刻差 %.1f 分，估算误差内）' % abs(margin)
            # C-32b（2026-11-29 Step 2 升级）：全网 124 走廊标定新判据（ex_tot >= +10.0 或 iqr_min >= 3.0）。
            # 严格守住两条防误杀红线：
            #   1. ex_tot 仅判单侧正超额（严禁 abs，保护极快标杆车如 Z15@长春 ex_tot=-89.9）；
            #   2. 回退纯 prof_als_c（iqr_min is None）不触发一刀切降级。
            # 三条边界不变：只降负余量、只降纯通过式、flip_proof 与 forced 不降。
            _ex = p.get('ex_tot')
            _iqr = p.get('iqr_min')
            _low_ex = (_ex is not None and _ex >= C32_EX_TOT)
            _low_iqr = (_iqr is not None and _iqr >= C32_IQR_MIN)
            if (bucket == 'hits' and 'flip_proof' not in tags
                    and _pure_pass and margin < 0 and not forced
                    and (_low_ex or _low_iqr)):
                bucket, grade = 'weak', 'C'
                tags = tags + ['lowconf_margin']
                _why = []
                if _low_ex:
                    _why.append('跨度超额 +%.1f 分（≥ %.0f）' % (_ex, C32_EX_TOT))
                if _low_iqr:
                    _why.append('供体离散度 %.1f 分（≥ %.0f）' % (_iqr, C32_IQR_MIN))
                reason = '该站推算低置信（%s），负余量通过式：%s' % ('，'.join(_why), reason)
            # C-9：停站方在本走廊的最后停站 ≠ 其全程末站 → 跨线长停
            _w_last = ser_o_full[-1][4] if role == 'T' else target_ser[-1][4]
            _w_term = term_o if role == 'T' else term_t
            if nm == _w_last and _w_term and nm != _w_term:
                tags.append('cross_line_long_stop')
            if p.get('virtual') or p.get('virtual_leg'):
                tags.append('virtual_anchor')
            rec = {'idx': i, 'station': nm, 'code': other, 'route': route_o,
                   'arr': w['arr'], 'dep': w['dep'], 'dwell': dw_w,
                   'pass': p['arr'], 'other_arr': p['arr'], 'other_dep': p['dep'],
                   'other_dwell': p.get('dwell') or 0.0,
                   'margin': margin, 'margin_before': p['arr'] - w['arr'],
                   'margin_after': w['dep'] - p['dep'],
                   'delta_flip': delta_flip, 'forced': forced,
                   'grade': grade, 'tags': tags, 'reason': reason,
                   'bucket': bucket, 'role': role}
            cands.append(rec)

        if not cands:
            continue
        # C-10 锚点：去重单位是「有向」(走廊, P, W)，即 role='T'（本车踩对方）与
        # role='O'（对方踩本车）各自独立选一个锚点站，避免两车中途互踩/反超时
        # 较强一侧吞掉另一侧的真实越行（2026-11-28 修复：全网救回 101 对 A/B 确认反超）。
        # 桶内排序：已确认 > forced > 待定，再按 margin、停站、站序。
        def _akey(c):
            pri = 0 if c['bucket'] == 'hits' else (1 if 'forced' in c['tags'] else 2)
            return (pri, -c['margin'], -c['dwell'], c['idx'])
        for _role in ('T', 'O'):
            rc = [c for c in cands if c['role'] == _role]
            if not rc:
                continue
            rc.sort(key=_akey)
            anchor = rc[0]
            anchor['extra_stations'] = [c['station'] for c in rc[1:]]
            target_list = hits if anchor['bucket'] == 'hits' else weak
            if _role == 'O':
                target_list = taken if anchor['bucket'] == 'hits' else taken_weak
            target_list.append(anchor)
    return {'hits': hits, 'weak': weak, 'taken': taken,
            'taken_weak': taken_weak, 'notes': notes}


def rows_table(sts, tgt, by_idx, weak_idx, pt, lo, hi, code, start_no=None,
               head=True, tail=True, bypass_idx=None):
    """逐站表格的行（markdown）。单走廊报告与拼接报告共用，避免两处逻辑分叉。

    start_no 给定时行号从 start_no 起连续编号——拼接后每段单独成表，
    用走廊内的绝对索引会出现「1,2,3 然后 27,28,29」这种跳号。
    """
    bset = set(bypass_idx) if bypass_idx else set()
    out = []
    row_k = 0
    for i in range(lo, hi + 1):
        if i in bset or (i not in tgt and i not in pt):
            continue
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
        no = (start_no + row_k) if start_no is not None else i
        row_k += 1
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
                 snap_day=None, stale=False, taken=None, taken_weak=None, cov=None,
                 vidx=None, sched=None, bidx=None):
    taken = taken or []
    taken_weak = taken_weak or []
    vset = set(vidx) if vidx else set()
    bset = set(bidx) if bidx else set()
    sts = cor['stations']
    tgt = {i: (a, d, dw) for i, a, d, dw, nm in target_ser if i not in vset}
    lo, hi = target_ser[0][0], target_ser[-1][0]
    by_idx, weak_idx = {}, {}
    for h in hits:
        by_idx.setdefault(h['idx'], []).append(h)
    for h in weak:
        weak_idx.setdefault(h['idx'], []).append(h)
    n_mid = sum(1 for i in range(lo + 1, hi) if i not in bset)
    n_cars = len({h['code'] for h in hits})
    n_empty = sum(1 for i in range(lo + 1, hi)
                  if i not in bset and i not in tgt and i not in by_idx and i not in weak_idx)
    n_pend = sum(1 for i in range(lo + 1, hi)
                 if i not in bset and i not in tgt and i not in by_idx and i in weak_idx)

    L = []
    A = L.append
    A('# %s 踩车分析' % target_code)
    A('')
    A('- 走廊：**%s**' % cor['name'])
    A('- 区间：**%s %s → %s %s**' % (target_ser[0][4], hm(target_ser[0][2]),
                                    target_ser[-1][4], hm(target_ser[-1][1])))
    if sched:
        if sched.get('tag') == 'extra':
            A('- 图定日期：%s（近期图定并集补充，%s 基准日不开或上游包未录）' % (day, day))
        else:
            nxt = ('，近期开行 %s' % sched['next']) if sched.get('next') else ''
            A('- 图定日期：%s（非基准日开行，近 18 日活跃 %d 天%s）'
              % (day, sched.get('days') or 0, nxt))
    else:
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
    L.extend(rows_table(sts, tgt, by_idx, weak_idx, pt, lo, hi, target_code,
                        bypass_idx=bset))
    A('')

    L.extend(hits_detail(sorted(hits, key=lambda x: x['idx']), target_code))
    L.extend(weak_detail(sorted(weak, key=lambda x: x['idx']), target_code))

    empty = [sts[i]['name'] for i in range(lo + 1, hi)
             if i not in bset and i not in tgt and i not in by_idx and i not in weak_idx]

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
            if iv:
                A('- %s：%s（Δ 翻转区间 %d→%d 站）' % (code, why, iv[0], iv[1]))
            else:
                A('- %s：%s' % (code, why))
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
    src = max(sorted(pools), key=lambda k: len(pools[k]['stops'][code]))
    raw = pools[src]['stops'][code]
    valid_raw = [x for x in raw if x.get('station_name')]
    names = [x.get('station_name') for x in valid_raw]
    real_mask = [not bool(x.get('virtual')) for x in valid_raw]
    N = len(names)
    if N < 2:
        return None

    # 按「边」做 DP（一条边 = 相邻两站），与 engine.js 的 planRoute 逐字同源。
    # 相邻两段本来可以在衔接站上共用一站：G310 的 南宁东→柳州（柳南客专）
    # 与 柳州→桂林（衡柳线）在柳州接上；按站做 DP 时前一段占掉柳州，
    # 后一段只能从桂林起，柳南段整段消失、南宁东被降级成衔接站。
    E = max(N - 1, 0)
    cover = []
    for key in sorted(pools):
        nm_set = {x['name'] for x in corridors[key]['stations']}
        run = [0] * (E + 1)
        for i in range(E - 1, -1, -1):
            run[i] = run[i + 1] + 1 if (names[i] in nm_set and names[i + 1] in nm_set) else 0
        cover.append((key, run))

    best = [0] * (E + 1)
    pick = [None] * (E + 1)
    for i in range(E - 1, -1, -1):
        bp, bk = best[i + 1], None
        for ci in range(len(cover)):
            L = cover[ci][1][i]
            if L < 1:                       # 不足一条边（两站）算缺口
                continue
            v = L + best[i + L]
            if v > bp or (v == bp and bk is not None and L > bk[1]):
                bp, bk = v, (ci, L)
        best[i], pick[i] = bp, bk

    segs, i, gap_start = [], 0, -1
    while i < E:
        p = pick[i]
        if p:
            if gap_start >= 0:
                # 缺口覆盖边 gap_start..i-1，即车站 gap_start..i
                segs.append({'type': 'gap', 'start': gap_start, 'end': i})
                gap_start = -1
            # 边 i..i+L-1 → 车站 i..i+L，与上一段共用第 i 站
            segs.append({'type': 'cor', 'key': cover[p[0]][0],
                         'start': i, 'end': i + p[1]})
            i += p[1]
        else:
            if gap_start < 0:
                gap_start = i
            i += 1
    if gap_start >= 0:
        segs.append({'type': 'gap', 'start': gap_start, 'end': N - 1})
    if not segs:                            # 只有 1 站的行程没有边
        segs.append({'type': 'gap', 'start': 0, 'end': N - 1})

    used = {g['key'] for g in segs if g['type'] == 'cor'}
    for g in segs:
        g['names'] = names[g['start']:g['end'] + 1]
        g['from'] = g['names'][0]
        g['to'] = g['names'][-1]
        g['count'] = len(g['names'])
        if g['type'] == 'gap':
            g['guess'] = guess_gap(g['names'], corridors, used)
            g['has_pool'] = bool(g['guess']['key'] and g['guess']['key'] in pools)

    # 「衔接站」：只占 1 站的缺口，且该站已经在某条走廊的站表里。
    # 与 engine.js 的 planRoute 是同一套规则，两边必须逐字一致，
    # 否则对账里的 route 一项会立刻报「切分计划不一致」。
    # 归属不唯一时不单选（合肥南同时在合福高速线与宁蓉线），列全部候选。
    sta2cor = {}
    for key, cor in corridors.items():
        for st in cor['stations']:
            sta2cor.setdefault(st['name'], []).append(key)
    hubs = 0
    for gi, g in enumerate(segs):
        if g['type'] != 'gap' or g['count'] != 1:
            continue
        cd = sorted(sta2cor.get(g['from']) or [])
        if not cd:
            continue
        segs[gi] = {'type': 'hub', 'start': g['start'], 'end': g['end'],
                    'names': g['names'], 'from': g['from'], 'to': g['to'],
                    'count': 1, 'cands': cd,
                    'cand_names': [corridors[k]['name'] for k in cd]}
        hubs += 1

    # covered = 落在走廊段里的**真实停站**数（不计虚拟衔接点）。相邻段共用衔接站，
    # 按站去重计一次；衔接站没有区间、不参与判定，仍不计入。
    seen = set()
    for g in segs:
        if g['type'] != 'cor':
            continue
        for si in range(g['start'], g['end'] + 1):
            if real_mask[si]:
                seen.add(si)
    sched = None
    for p0 in pools.values():
        sc = (p0.get('sched') or {}).get(code)
        if sc:
            sched = sc
            break
    return {'names': names, 'real_mask': real_mask, 'total_real': sum(real_mask),
            'segs': segs, 'covered': len(seen), 'hubs': hubs,
            'pools': pools, 'sched': sched,
            'dep': valid_raw[0].get('start_time'), 'arr': valid_raw[-1].get('arrive_time'),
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
        # 衔接站没有走廊段可算，直接当块留着排版用（旧的 gap 分支会把它漏掉，
        # 下一行 g['key'] 会 KeyError）
        if g['type'] == 'hub':
            blocks.append(dict(g))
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
        # 与上一段共用衔接站时（按边切分后的常态，G310 的柳州），本段首行
        # 会和上一段末行重复，表里只留一次；段标题仍写衔接站，接得上。
        prev_cor = None
        for pb in reversed(blocks):
            if pb['type'] == 'cor':
                prev_cor = pb
                break
        dup = bool(prev_cor and prev_cor['to'] == res['cor']['stations'][lo]['name'])
        _bset_b = res.get('bidx') or set()
        _nbyp = sum(1 for i in range(lo + (1 if dup else 0), hi + 1) if i in _bset_b)
        nrows = hi - lo + 1 - (1 if join else 0) - (1 if dup else 0) - _nbyp
        blocks.append({'type': 'cor', 'key': key, 'name': res['cor']['name'],
                       'res': res, 'lo': lo, 'hi': hi, 'join': join, 'dup': dup,
                       'nrows': max(nrows, 0),
                       'from': res['cor']['stations'][lo]['name'],
                       'to': res['cor']['stations'][hi]['name'],
                       'names': g['names'],
                       'rev': (res['cor']['stations'][0]['name'] !=
                               corridors[key]['stations'][0]['name'])})

    cor_blocks = [b for b in blocks if b['type'] == 'cor']
    gap_blocks = [b for b in blocks if b['type'] == 'gap']
    hub_blocks = [b for b in blocks if b['type'] == 'hub']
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
        vset = res.get('vidx') or set()
        bset_b = res.get('bidx') or set()
        tgt_i = {x[0] for x in res['ser'] if x[0] not in vset}
        n_rows += b['nrows']
        hit_i = {h['idx'] for h in res['hits']}
        weak_i = {h['idx'] for h in res['weak']}
        n_empty += sum(1 for i in range(b['lo'], b['hi'] + 1)
                       if i not in bset_b and i not in tgt_i and i not in hit_i and i not in weak_i)

    L = []
    A = L.append
    if len(cor_blocks) > 1:
        A('# %s 踩车分析（跨 %d 条线）' % (code, len(cor_blocks)))
    elif gap_blocks:
        A('# %s 踩车分析（1 条走廊 + 缺口）' % code)
    elif hub_blocks:
        A('# %s 踩车分析（%d 条走廊，含单站停靠）' % (code, len(cor_blocks)))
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
    _sc = plan.get('sched')
    if _sc:
        if _sc.get('tag') == 'extra':
            A('- 图定日期：%s（近期图定并集补充，%s 基准日不开或上游包未录）' % (day, day))
        else:
            _nx = ('，近期开行 %s' % _sc['next']) if _sc.get('next') else ''
            A('- 图定日期：%s（非基准日开行，近 18 日活跃 %d 天%s）'
              % (day, _sc.get('days') or 0, _nx))
    else:
        A('- 图定日期：%s' % day)
    _total_real = plan.get('total_real') or len(names)
    if gap_blocks or hub_blocks:
        A('- 覆盖：**全程 %d 个停站，已分析 %d 个（%d%%）**%s'
          % (_total_real, plan['covered'], round(100.0 * plan['covered'] / _total_real),
             '——下面带 ⚠️ 的区段没有走廊，**不能当作「没有踩车」**'
             if gap_blocks else ''))
        if hub_blocks:
            role_of = {}
            for k, b in enumerate(blocks):
                if b['type'] != 'hub':
                    continue
                role_of[id(b)] = ('起点站' if k == 0 else
                                  ('终点站' if k == len(blocks) - 1 else '衔接站'))
            A('- 单站停靠 %d 个（%s）：归属已知但没有区间，不计入踩/被踩'
              % (len(hub_blocks),
                 '、'.join('%s %s' % (b['from'], role_of.get(id(b), '衔接站'))
                           for b in hub_blocks[:6]) +
                 ('…' if len(hub_blocks) > 6 else '')))
    A('- 中间站 %d 个｜踩 **%d** 趟（%d 站）｜被踩 **%d** 趟（%d 站）｜'
      '待定 %d 站｜踩空 %d 站'
      % (max(0, plan['covered'] - 2), len(hit_tr), len(hit_st), len(take_tr), len(take_st),
         len(weak_st - set(hit_st)), n_empty))
    A('- 分段：%s' % '　'.join(
        '%s %s→%s（%d 站）' % (chr(0x2460 + k) if k < 20 else '(%d)' % (k + 1),
                               b['from'], b['to'],
                               b['nrows'])
        for k, b in enumerate(cor_blocks)))
    if gap_blocks:
        A('- 缺口：%d 段，共 %d 站%s'
          % (len(gap_blocks), sum(b['count'] for b in gap_blocks),
             ('；另有单站停靠 %d 个（不算缺口）' % len(hub_blocks)) if hub_blocks else ''))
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
        if b['type'] == 'hub':
            role = ('起点站' if k == 0 else
                    ('终点站' if k == len(blocks) - 1 else '衔接站'))
            A('### %s｜%s' % (role, b['from']))
            A('')
            A('- 属：%s' % ('、'.join(b.get('cand_names') or []) or '未知'))
            A('- 这趟车在这里只停 1 站，取不出区间（区间要求两端都落在同一条走廊的'
              '站表里），所以**不给越行结论**')
            A('- 它不是「缺一条铁路」：站名已经在上面这些走廊的站表里，'
              '缺的是它到相邻停站之间的归属')
            A('')
            continue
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
          % (b['nrows'],
             ('%.1f' % pr) if pr is not None else '—',
             len({h['code'] for h in res['hits']}), len({h['idx'] for h in res['hits']}),
             len({h['code'] for h in res['taken'] + res['taken_weak']}),
             len({h['idx'] for h in res['taken'] + res['taken_weak']}),
             ('｜' + _dir) if _dir else ''))
        A('')
        vset = res.get('vidx') or set()
        tgt = {x[0]: (x[1], x[2], x[3]) for x in res['ser'] if x[0] not in vset}
        by_idx, weak_idx = {}, {}
        for h in res['hits']:
            by_idx.setdefault(h['idx'], []).append(h)
        for h in res['weak']:
            weak_idx.setdefault(h['idx'], []).append(h)
        A('| # | 车站 | 里程 | %s | 结算 | 车次 | 水牌 | 对方停站 | 置信 |' % code)
        A('|---|---|---|---|---|---|---|---|---|')
        L.extend(rows_table(res['cor']['stations'], tgt, by_idx, weak_idx, res['pt'],
                            b['lo'] + (1 if b.get('dup') else 0), b['hi'], code,
                            start_no=no + 1,
                            head=(k == 0), tail=(k == len(blocks) - 1),
                            bypass_idx=res.get('bidx')))
        no += b['nrows']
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
            vset = res.get('vidx') or set()
            bset_b = res.get('bidx') or set()
            tgt_i = {x[0] for x in res['ser'] if x[0] not in vset}
            hit_i = {h['idx'] for h in res['hits']}
            weak_i = {h['idx'] for h in res['weak']}
            for i in range(b['lo'] + 1, b['hi']):
                if i not in bset_b and i not in tgt_i and i not in hit_i and i not in weak_i:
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
            if iv:
                A('- %s：%s（Δ 翻转区间 %d→%d 站）' % (c2, why, iv[0], iv[1]))
            else:
                A('- %s：%s' % (c2, why))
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
    # S4 缓存键的日期锚：用车池自己的快照日期（payload['date']），不是请求日。
    # 降级复用旧快照时（latest_cache），池数据是那一天的，缓存也必须按那一天隔离。
    # normalize 可能返回新 dict（反向走廊），所以必须在它之后挂。
    cor['_pool_day'] = (payload.get('date') or '') if isinstance(payload, dict) else ''
    ser = stop_series(cor, tstops)
    if len(ser) < 2:
        return None
    gkey, gsub, prof = profile_cached(cor, payload['stops'], code)
    if verbose and prof:
        warn('[剖面 ALS] %s 组，起停附加 c=%.2f 分，残差中位 %.2f / P90 %.2f 分'
             % (gkey, prof['c'], prof['resid_med'], prof['resid_p90']))
    bidx = _bypassed_indices(cor, tstops)
    med_tbl = med_table_cached(cor, payload['stops'])
    vidx = _virtual_indices(cor, tstops)
    pt = pass_times(cor, ser, prof, med_tbl, vidx, bidx)
    # 兼容返回字段 points：记录被 med_ex12_c 命中的跨度段数
    points = {}
    for _k_seg in range(len(ser) - 1):
        _i0, _i1 = ser[_k_seg][0], ser[_k_seg + 1][0]
        _hits_seg = {_m: True for _m in range(_i0 + 1, _i1) if (pt.get(_m) or {}).get('med_hit')}
        if _hits_seg:
            points[(_i0, _i1)] = _hits_seg
    if verbose and points:
        warn('[纯运比表 med_ex12_c] %d 段命中，覆盖 %d 个中间通过站'
             % (len(points), sum(len(v) for v in points.values())))
    # C-6：容差按该走廊全池剖面残差 P90 定（clamp 1–9），剖面不可用时退回 3 分
    tol = corridor_tol(cor, payload['stops'])
    tol_src = 'p90'
    # C-32b：走廊级低置信不再参与判定（改读 pass_times 给出的站级 |d|），
    # 所以这里也不再取 corridor_p90——页面上的 profP90/lowConf 提示由 build_site 产出。
    # 终到站口径（P03-FIX）：反向判定要排除「本车全程真终到站」的长停窗口，
    # 所以必须把**完整经停序列**（tstops）传下去——ser 只是走廊内的切片。
    term = _true_terminal_name(tstops)
    if verbose and term is None:
        warn('[no_terminal_data] %s 经停序列缺终到站，反向后不做终到站过滤' % code)
    _pair = judge_pair(cor, code, ser, pt, payload['stops'], tol, prof, tstops)
    hits, weak, notes = _pair['hits'], _pair['weak'], _pair['notes']
    taken, taken_weak = _pair['taken'], _pair['taken_weak']
    # C2-B-GEO：按径路证据剔除「整趟车不经过该站」的插值虚构事件。
    # 站级、逐条判断；只对 grade=C 且非 forced 生效（A/B/forced 永不消失）。
    # hits/weak 的通过方是本车 code，taken/taken_weak 的通过方是记录里的 code。
    _ck, _pd = cor.get('_key'), cor.get('_pool_day')
    if _ck:
        hits = [r for r in hits if not route_excluded(
            _ck, _pd, code, r.get('code'), r.get('station'), r)]
        weak = [r for r in weak if not route_excluded(
            _ck, _pd, code, r.get('code'), r.get('station'), r)]
        taken = [r for r in taken if not route_excluded(
            _ck, _pd, r.get('code'), code, r.get('station'), r)]
        taken_weak = [r for r in taken_weak if not route_excluded(
            _ck, _pd, r.get('code'), code, r.get('station'), r)]
    # 枢纽联络段（hub_link）：验收口径写明「只给站归属、不产生任何越行结论」
    # （verify_corridor.py 的 PASS（覆盖型）分支）。判定层此前零引用，这 8 条
    # 2–4 站短联络线照样出事件，与验收结论自相矛盾（2026-11-24 评审 #8）。
    # 清零四容器，站表/池/剖面保持原样——站归属照常可用，只是不出越行结论。
    if cor.get('hub_link'):
        hits, weak, taken, taken_weak = [], [], [], []
    return {'cor': cor, 'ser': ser, 'pt': pt, 'prof': prof, 'tol': tol,
            'tol_src': tol_src,
            'group': gkey, 'points': points, 'terminal': term,
            'no_terminal_data': term is None,
            'vidx': vidx, 'bidx': bidx, 'sched': (payload.get('sched') or {}).get(code),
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
        hseg = [g for g in plan['segs'] if g['type'] == 'hub']
        warn('[拼接] 全程 %d 站 → %d 条走廊%s%s'
             % (len(plan['names']), len(cseg),
                ('＋ %d 段缺口' % len(gseg)) if gseg else '（无缺口）',
                ('＋ %d 个单站停靠' % len(hseg)) if hseg else ''))

    if use_plan:
        cseg = [g for g in plan['segs'] if g['type'] == 'cor']
        gseg = [g for g in plan['segs'] if g['type'] == 'gap']
        hseg = [g for g in plan['segs'] if g['type'] == 'hub']
        # 单段且无缺口、无衔接站 = 本来就看全了，用原报告（口径与旧版完全一致）
        if len(cseg) > 1 or gseg or hseg:
            md = build_route_report(code, plan, corridors, day, verbose,
                                    snap_day=snap_day, calls=calls, stale=stale,
                                    cache_res={key: res})
            if md:
                return md

    md = build_report(cor, code, target_ser, pt, hits, weak, notes, prof, day, calls,
                      snap_day=snap_day, stale=stale,
                      taken=taken, taken_weak=taken_weak, cov=cov,
                      vidx=res.get('vidx'), sched=res.get('sched'),
                      bidx=res.get('bidx'))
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
    # 超过 vmax_seg（区间均速上限）的样本要排掉——京广普速池里混着走京广高铁的车，
    # 拿它们的时分当「最快实测」会得出 300 km/h 的隐含均速，
    # 体检报告就变成一片误报。
    kms = [s.get('km') for s in sts]
    vchk = segment_speed_limit(cor)
    best = [None] * (n - 1)
    for code, st in stops_by_train.items():
        ser = stop_series(cor, st, include_virtual=False)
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
        for i, a, d, dw, nm in stop_series(cor, st, include_virtual=False):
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
        # 合理带要跟着走廊的 vmax_seg 走：原来写死 150–330，京广普速上线后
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
        if s.get('virtual'):
            continue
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
        # --check：只报鲜度，不重建。车次包换新走 sync --feed + 离线 GTFS 重建
        # （0 次 12306 请求），已经不需要靠 maintain 联网抓一遍来「保鲜」。
        if '--check' in argv:
            print('最旧的是 %s（%d 天前），--check 模式：只报不建。'
                  % (k, a) if a < 10 ** 6 else
                  '最旧的是 %s（从未建池），--check 模式：只报不建。' % k)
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
        single_day = '--single-day' in argv
        inject_virtual = '--no-virtual' not in argv
        if from_gtfs and opt('--extra-gtfs'):
            set_gtfs_extra(opt('--extra-gtfs'))
        if fresh and not key:
            print('--fresh 必须指定走廊，避免一次重建全部（必撞限流）：')
            print('  chaiche.py warm jinghu --fresh')
            return 2
        load_stations()
        cors = load_corridors()
        if from_gtfs and not key:
            warm_all_from_gtfs(cors, day, single_day=single_day,
                               inject_virtual=inject_virtual)
            return 0
        for k, c in cors.items():
            if key and k != key:
                continue
            if not fresh and not from_gtfs and load_cache(k, day):
                print('%s: 已有 %s 缓存' % (k, day))
                continue
            if from_gtfs:
                build_pool_from_gtfs(c, day, single_day=single_day)
                continue
            if fresh:
                print('%s: --fresh，覆盖重建 %s 的缓存' % (k, day))
            build_pool_auto(c, day)
        return 0

    if cmd == 'sync':
        # 线路数据（站表/里程/分岔点）自动同步；车次仍由 warm 建池
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        if '--feed' in argv:
            # 车次包（图定时刻）单独一条线：只报有没有新包，不下 59 MB 全包
            args = [sys.executable, os.path.join(here, 'feed_sync.py')]
            for f in ('--record', '--download'):
                if f in argv:
                    args.append(f)
            return subprocess.call(args)
        args = [sys.executable, os.path.join(here, 'import_lines.py'), '--sync']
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
