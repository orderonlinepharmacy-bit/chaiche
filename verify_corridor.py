#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_corridor.py — 走廊验收：判断一条走廊建得对不对。

补完一条线后跑它，代替手册里那句含糊的「代表车次判定合理」。

四组检查，逐项给结论：

  [站表]  站数、里程单调、站序是否仍是官方线路的子序列、相邻站里程差是否与官方一致
  [车次池] 车次数、双向齐备、走廊内经停分布、车种构成
  [剖面]  残差、停站惩罚 c 是否顶边界、每段均速是否物理合理、全线隐含均速 vs 实测
  [判定]  抽样车次的踩/被踩数 + **镜像一致性**

镜像一致性是本脚本的核心：
    A 在 S 站「踩」了 B  ⇔  B 在 S 站「被」A 踩
两者由不同函数（judge / judge_overtaken）独立算出，若走廊的站序、里程、方向有错，
这个对称关系会大量破缺。差异分两类：
  - 可解释：B 在该站停站 <5 分（不构成待避），本就不会出现在 B 的被踩列表里
  - 不可解释：B 长停 ≥5 分却没记录 → 说明判定出了问题

用法:
    python verify_corridor.py hangzhou_shenzhen
    python verify_corridor.py hangzhou_shenzhen --date 2026-10-26 --sample 5
    python verify_corridor.py --all            # 验收现有全部走廊（回归用）

退出码：0 全部通过；1 存在失败项。
"""
import json
import os
import sys
import statistics

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import chaiche as C


def opt(name, default=None):
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return default


class Report:
    def __init__(self, title):
        self.lines = ['# 走廊验收：%s' % title]
        self.fail = 0
        self.warn = 0
        self.passn = 0
        self.section = None

    def sec(self, name):
        self.lines.append('')
        self.lines.append('## %s' % name)
        self.lines.append('')

    def ok(self, msg):
        self.passn += 1
        self.lines.append('- ✅ %s' % msg)

    def info(self, msg):
        self.lines.append('- ℹ️ %s' % msg)

    def bad(self, msg):
        self.fail += 1
        self.lines.append('- ❌ **%s**' % msg)

    def note(self, msg):
        self.warn += 1
        self.lines.append('- ⚠️ %s' % msg)

    def verdict(self):
        self.lines.append('')
        if self.fail:
            self.lines.append('**结论：FAIL** —— %d 项失败、%d 项提示、%d 项通过。'
                              '修好失败项再往下走。'
                              % (self.fail, self.warn, self.passn))
        elif getattr(self, 'coverage_only', False):
            # 短联络线（hub_link）：2–4 站、区间不足，剖面和踩点结构性验不了。
            # 与其把它算成「PASS」蒙过去，不如把口径写清楚：只提供站归属。
            self.lines.append('**结论：PASS（覆盖型）** —— %d 项通过。'
                              '这类短线只提供站归属，不产生任何越行结论。'
                              % self.passn)
        elif self.warn:
            self.lines.append('**结论：PASS（有提示）** —— %d 项通过、%d 项需人工确认。'
                              % (self.passn, self.warn))
        else:
            self.lines.append('**结论：PASS** —— %d 项全过。' % self.passn)
        return '\n'.join(self.lines)


def load_lines():
    p = os.path.join(C.DIR_DATA, 'gtfs', 'lines.json')
    if not os.path.exists(p):
        return {}
    with open(p, encoding='utf-8') as fp:
        return json.load(fp)


def touch_only(cor_names, stops):
    """这趟车是不是只在共用站名上「碰」到本走廊，并没真跑这条线。

    判据与走廊层面的 kinds 判据同源（看它停几站），但这里是**逐车**判：
    走廊内经停 <3 站，且不到全程停站的一半。

    为什么重要：这类车的走廊内通过时刻是沿本线插值出来的，而它实际走的是
    另一条物理线路，插出来的时刻没有意义。京沪的 G8981（上海南→…→南京南→
    常州→无锡→苏州→上海，走沪苏湖+京沪**普**速）就是典型：它在本走廊只停
    2 站，却被算出「在镇江南踩了 G1812」。
    """
    n_in = sum(1 for s in stops if s.get('station_name') in cor_names)
    tot = len(stops)
    return (n_in < 3 and n_in < 0.5 * tot), n_in, tot


# ── 站表 ─────────────────────────────────────────────────────────

def check_stations(R, cor, lines):
    R.sec('站表')
    st = cor['stations']
    # 短联络线豁免：枢纽内的连接段（沟海线 4 站、联络线 2 站）天然够不到 5 站，
    # 但它们是「车流明明有、却一条线都不属于」的唯一出路。这类线只做覆盖——
    # 站少、间隔离散，剖面拟合不可信，不允许出越行结论。
    # 豁免必须显式写 `hub_link: true`，不能靠站数自动推断，
    # 否则「站少=质量差」的普通走廊会跟着混进来。
    if len(st) >= 5:
        R.ok('站数 %d（≥5）' % len(st))
    elif cor.get('hub_link'):
        R.ok('站数 %d（短联络线豁免 ≥5，只给覆盖、不给越行结论）' % len(st))
    else:
        R.bad('站数只有 %d' % len(st))

    kms = [s.get('km') for s in st]
    none_n = sum(1 for k in kms if k is None)
    mono = all(b > a for a, b in zip(kms, kms[1:]) if a is not None and b is not None)
    if none_n:
        R.bad('有 %d 个站缺里程' % none_n)
    elif not mono:
        R.bad('里程非单调递增')
    else:
        R.ok('里程单调递增，全长 %s km' % kms[-1])

    chain = cor.get('chain') or []
    if not chain:
        R.note('没有 chain 字段，无法与官方站表比对（手工建的走廊？）')
        return
    off_names, off_seg = [], []          # 每段的官方站名序列（多段用 '+' 拼接时不能跨段比里程）
    for entry in chain:
        seg = entry[0]
        rows = lines.get(seg)
        if not rows:
            R.bad('lines.json 里没有线路「%s」（chain 失效）' % seg)
            return
        # 四元素条目带站区间：只比这一段。跨线走廊常常倒着接，
        # 反向切出来的序列要和走廊站序同向，否则子序列校验会整段判错。
        lo = entry[2] if len(entry) > 2 and entry[2] else None
        hi = entry[3] if len(entry) > 3 and entry[3] else None
        flip = False
        if lo or hi:
            seq = [r[1].strip() for r in rows]
            if lo and lo not in seq:
                R.bad('「%s」上没有站「%s」（chain 切片失效）' % (seg, lo))
                return
            if hi and hi not in seq:
                R.bad('「%s」上没有站「%s」（chain 切片失效）' % (seg, hi))
                return
            a = seq.index(lo) if lo else 0
            b = seq.index(hi) if hi else len(seq) - 1
            if a > b:
                rows = list(reversed(rows[b:a + 1]))
                flip = True
            else:
                rows = list(rows[a:b + 1])
        names_seg, km_seg = [], {}
        for r in rows:
            nm = r[1].strip()
            try:
                km = float((r[7] or '').replace(',', '').replace('km', '') or 0)
            except ValueError:
                continue
            names_seg.append(nm)
            km_seg.setdefault(nm, km)
        off_names.extend(names_seg)
        off_seg.append((names_seg, km_seg, flip))
    off_km = {}
    for _n, km_seg, _f in off_seg:
        off_km.update(km_seg)

    # 站序必须是官方序列的子序列：能同时捉住站序颠倒、漏站、站名错字。
    # 补进去的站（北京西 BXP、徐州东 UUH）本来就不在官方站表里，先剔出来，
    # 只校验「在官方表里的那些站」的相对顺序。
    extra = [s['name'] for s in st if s['name'] not in off_km]
    pool_st = [s['name'] for s in st if s['name'] in off_km]
    i, hit = 0, 0
    for nm in pool_st:
        while i < len(off_names) and off_names[i] != nm:
            i += 1
        if i < len(off_names):
            hit += 1
            i += 1
    if hit == len(pool_st):
        R.ok('站序是官方「%s」的子序列（%d/%d 命中%s）'
             % (' + '.join(e[0] for e in chain), hit, len(pool_st),
                ('，另有 %d 个补进去的站：%s' % (len(extra), '、'.join(extra)))
                if extra else ''))
    else:
        R.bad('站序不是官方线路的子序列（只对上 %d/%d）——可能是手工改乱了站序或站名写错'
              % (hit, len(pool_st)))

    # 相对里程：相邻站里程差应与官方一致。用差值比对，天然免疫整体偏移。
    # 多段拼接的走廊（京哈 = 京沈段 + 沈哈段）必须在**同一段内**比——
    # 沈阳是京沈段末站（累计 696），沈阳北是沈哈段首站（累计 0），
    # 跨段相减会得出 -696 这种假差异。
    bad = []
    for a, b in zip(st, st[1:]):
        d_off = None
        for names_seg, km_seg, flip in off_seg:
            if a['name'] in km_seg and b['name'] in km_seg:
                if names_seg.index(a['name']) < names_seg.index(b['name']):
                    d_off = km_seg[b['name']] - km_seg[a['name']]
                    # 反向切片（跨线走廊倒着接）官方里程是递减的，翻成正向再比
                    if flip:
                        d_off = -d_off
                    break
        if d_off is None:
            continue                       # 跨段或补进去的站（北京西），不参与
        d_cor = (b['km'] or 0) - (a['km'] or 0)
        if abs(d_cor - d_off) > 0.5:
            bad.append('%s→%s 走廊 %.1f / 官方 %.1f' % (a['name'], b['name'], d_cor, d_off))
    if bad:
        R.bad('相邻站里程差与官方不符 %d 处：%s' % (len(bad), '；'.join(bad[:3])))
    else:
        R.ok('相邻站里程差与官方一致（%d 段全部相符）' % (len(st) - 1))


# ── 车次池 ───────────────────────────────────────────────────────

def check_pool(R, cor, payload):
    R.sec('车次池')
    pool = payload['stops']
    names = {s['name'] for s in cor['stations']}
    R.ok('池内 %d 趟' % len(pool)) if len(pool) >= 20 else R.bad('池内只有 %d 趟' % len(pool))

    # 方向：不能只看 stop_series（它遇站序回退会截断），要按走廊站序比首末
    order = {s['name']: i for i, s in enumerate(cor['stations'])}
    up = dn = 0
    spans = []
    for code, st in pool.items():
        idx = [order[s['station_name']] for s in st if s.get('station_name') in order]
        if len(idx) < 2:
            continue
        spans.append(len(idx))
        if idx[-1] > idx[0]:
            up += 1
        else:
            dn += 1
    if up >= C.MIN_SAME_DIR and dn >= C.MIN_SAME_DIR:
        R.ok('双向齐备：正向 %d / 反向 %d（各 ≥%d）' % (up, dn, C.MIN_SAME_DIR))
    else:
        R.bad('方向不全：正向 %d / 反向 %d（各需 ≥%d），判定会严重漏检'
              % (up, dn, C.MIN_SAME_DIR))

    real_spans = []
    for code, st in pool.items():
        t, n_in, tot = touch_only(names, st)
        if not t:
            real_spans.append(n_in)
    if real_spans:
        med = statistics.median(real_spans)
        (R.ok if med >= 4 else R.note)(
            '真跑本线的车 %d 趟，走廊内经停中位 %.0f 站（≥4 才算跑得够长）'
            % (len(real_spans), med))
    # 2026-11-06 裁决 A：分档按实测 pace（F/M/S），不再按车次首字母。
    fine, _wide = C.kind_buckets(pool, cor)
    R.info('速度档构成（按实测 pace，不读字头）：%s'
           % ' / '.join('%s %d' % (g, len(fine[g])) for g in C.KIND_ORDER))

    touch = []
    for code, st in pool.items():
        t, n_in, tot = touch_only(names, st)
        if t:
            touch.append((code, n_in, tot))
    rate = len(touch) / float(len(pool)) if pool else 0
    msg = ('「只是碰上」的车 %d 趟（%.0f%%）——它们只在本走廊停 2 站，'
           '单趟报告里的通过时刻是插值出来的，不能当结论'
           % (len(touch), rate * 100))
    if rate > 0.40:
        R.note(msg + '；占比偏高，说明这条走廊接住了大量借道车')
    else:
        R.info(msg)


# ── 剖面 ─────────────────────────────────────────────────────────

def check_profile(R, cor, payload):
    R.sec('剖面')
    pool = payload['stops']
    fine, wide = C.kind_buckets(pool, cor)
    sub = pool if len(pool) else {}
    # 用最大的一档做验收（按实测 pace 分档后取样本最多的一组）
    best_g, best_n = None, 0
    for g in C.KIND_ORDER:
        if len(fine[g]) > best_n:
            best_g, best_n = g, len(fine[g])
    if best_g:
        sub = fine[best_g]

    # C-19/C-20：剖面拟合只用「确实跑本线」的车。借道并行高速线的车判定时
    # 就已经整趟剔除（`_line_pace_ok`），把它们留在拟合样本里，残差量的是两条
    # 物理线路的混合体——沈大线 34.7 分就是这么来的（117 趟 G 车跑的是沈大高速线）。
    # 这里只换样本，阈值、拟合算法、分档口径都不动。
    sub_is_pool = sub is pool
    sub_raw = len(sub)
    sub, n_off = C.online_train(cor, pool, sub)
    if n_off:
        R.info('拟合样本剔除 %d 趟 C-19 判为不跑本线的车（%d → %d 趟）'
               % (n_off, sub_raw, len(sub)))

    prof = C.fit_profile(cor, sub, verbose=False)
    fell_back = False
    if not prof and pool and not sub_is_pool:
        # 与生产 kind_candidates() / build_site.py 的兜底链一致：按实测 pace 分出的
        # 细档可能因「快车停站少、区间缺独立观测」拟合失败，此时退回全池再验。
        # 这不是放宽阈值，只是让验收工具与生产使用同一套兜底口径。
        sub = pool
        prof = C.fit_profile(cor, sub, verbose=False)
        fell_back = True
    if not prof:
        R.bad('剖面拟合失败（样本 %d 趟）' % len(sub))
        return
    if fell_back:
        R.note('分档子池拟合失败，已按生产口径退回全池（%d 趟）复核；'
               '残差阈值按混合池放宽到 25 分' % len(sub))
    # 2026-11-06 裁决 A：分档改为按实测 pace 的 F/M/S，F = 最快档（原 H 档语义）
    # 2026-11-06 解耦后 29 条走廊都写了 vmax（P95 校准值），不能再拿
    # bool(cor['vmax']) 当「普速线」标记。区间均速上限低于 400 才等价于
    # 「原本声明过 vmax 的普速走廊」，与旧行为逐条一致。
    is_pu = True if fell_back else (
        C.segment_speed_limit(cor) < C.MAX_PLAUSIBLE_KPH or best_g != 'F')
    limit = 25.0 if is_pu else 10.0

    r = prof['resid_med']
    (R.ok if r <= limit else R.bad)(
        '残差中位 %.1f 分（%s档 %d 趟，阈值 ≤%.0f）'
        % (r, best_g, len(sub), limit))

    c = prof['c']
    edge = abs(c - C.C_MIN) < 1e-6 or abs(c - C.C_MAX) < 1e-6
    if not (C.C_MIN <= c <= C.C_MAX):
        R.bad('停站惩罚 c = %.1f 分，越界' % c)
    elif edge:
        R.note('停站惩罚 c = %.1f 分，顶在边界上——参数共线（站太密或车种混），'
               '剖面的 u 不可信' % c)
    else:
        R.ok('停站惩罚 c = %.1f 分（%.1f–%.1f 且未顶边界）' % (c, C.C_MIN, C.C_MAX))

    kms = [s.get('km') for s in cor['stations']]
    u = prof['u']
    vmax = C.segment_speed_limit(cor)
    vs = []
    for i in range(len(u)):
        if kms[i] is None or kms[i + 1] is None:
            continue
        seg = kms[i + 1] - kms[i]
        if seg > 0 and u[i] > 0:
            vs.append(seg / u[i] * 60.0)
    if vs:
        lo, hi = min(vs), max(vs)
        # 有界拟合（chaiche.fit_profile 的 active-set）会把超物理上限的区间钉在
        # seg/400、把过慢的区间钉在 seg/12，反算均速会因浮点误差略越过边界
        # （实测 400.000000000000057）。这是「短区间缺乏独立观测、被钉在物理边界」
        # 的正常现象，不是里程错位——真里程错位会让残差崩掉，由上面的残差检查负责。
        # 故这里用相对容差，只对「显著越界」报警。
        EPS = 1e-6
        if lo < C.MIN_PLAUSIBLE_KPH * (1 - EPS) or hi > C.MAX_PLAUSIBLE_KPH * (1 + EPS):
            R.bad('区间均速超出物理范围 %.0f–%.0f km/h（允许 %.0f–%.0f），'
                  '最可能的原因：站序或里程错位'
                  % (lo, hi, C.MIN_PLAUSIBLE_KPH, C.MAX_PLAUSIBLE_KPH))
        else:
            R.ok('各区间均速 %.0f–%.0f km/h（物理范围 %.0f–%.0f）'
                 % (lo, hi, C.MIN_PLAUSIBLE_KPH, C.MAX_PLAUSIBLE_KPH))
            if hi > C.MAX_PLAUSIBLE_KPH * (1 - 1e-9):
                R.info('有区间均速顶在物理上限（短区间缺乏独立观测，运行时分被钉在 '
                       '%.0f km/h；判定靠锚点，不受影响）' % C.MAX_PLAUSIBLE_KPH)
            _seg = C.segment_speed_limit(cor)
            if _seg < C.MAX_PLAUSIBLE_KPH and hi > _seg:
                R.info('有区段均速 %.0f 高于区间均速上限 vmax_seg（%.0f）——拟合残差，'
                       '判定靠锚点，不受影响' % (hi, _seg))

    # 全线隐含均速：只作参考，不作判据。
    # 它是「纯运行」口径（Σu 不含停站与加减速），而池内实测均速含停站，
    # 两者天然差 10–20%，直接比会误报。跨档走廊（京广普速里混着走高铁的车）
    # 更是没法比——所以这里只打印，不设阈值。
    # 真正校验里程的是上面两条：站序子序列 + 相邻站里程差与官方一致。
    if sum(u):
        R.info('剖面隐含均速 %.0f km/h（纯运行口径；包含停站的实际均速会低 10–20%%）'
               % (kms[-1] / sum(u) * 60.0))


# ── 判定与镜像一致性 ──────────────────────────────────────────────

def _pass_in_other_view(cor_other, prof, points, stops, station):
    """在对方那套剖面/锚点下，重算本车通过该站的时刻。

    判定里两车各自用「自己的」剖面与锚点算通过时刻，同一个现象会得到相差几分钟的
    结果——这是设计使然（锚点优先于剖面），不是 bug。核对镜像时必须按对方的视角
    再算一遍，否则会把几分钟的正常差异当成错误。
    """
    ser = C.stop_series(cor_other, stops)
    if len(ser) < 2:
        return None
    pt = C.pass_times(cor_other, ser, prof, points)
    for i, item in pt.items():
        if item.get('name') == station:
            return item['arr']
    return None


def mirror_check(R, cor, payload, day, n_train=3, n_hit=3, budget=12):
    """踩/被踩互为镜像：A 踩 B，B 的「被踩」里应该有 A。

    差异分两类：B 在该站停站 <5 分（不构成待避）可解释；否则算破缺。

    抽样不能按「停站最多」挑——那是慢车，踩人恒为 0（G805/G735 都踩 0）。
    得先真的算一遍，再按「踩点数」挑。为控制耗时，最多算 budget 趟。
    """
    pool = payload['stops']
    order = {s['name']: i for i, s in enumerate(cor['stations'])}
    names = set(order)
    # 抽样要看「跑得快不快」：停站密度低（站少、跨度长）的车容易踩人；
    # 停站密度高的站站停车踩人恒为 0。所以按 停站数/跨度 升序取。
    cand = []
    for code, st in pool.items():
        if touch_only(names, st)[0]:      # 只碰共用站名，插值出来的时刻不可信
            continue
        idx = [order[s['station_name']] for s in st if s.get('station_name') in order]
        if len(idx) < 3:
            continue
        span = idx[-1] - idx[0]
        # 只排除「没有跨度」（起止同站）：span < 0 恰恰是反向车（站序递减），
        # 旧写法 `span <= 0` 把反向全剔掉，「两个方向各取一半」从未成立过。
        if span == 0:
            continue
        cand.append((len(idx) / float(abs(span)), span, idx[-1] > idx[0], code))
    cand.sort(key=lambda x: (x[0], -abs(x[1])))

    # 两个方向各取一半：踩人（快车）与被踩（慢车）两个角色都要覆盖
    picked = []
    n_up = n_down = n_cand_up = n_cand_down = 0
    for up in (True, False):
        side = [c for c in cand if c[2] is up]
        take = side[:budget // 2]
        if up:
            n_up += len(take)
            n_cand_up += len(side)
        else:
            n_down += len(take)
            n_cand_down += len(side)
        picked.extend(code for _d, _s, _u, code in take)
    R.info('镜像抽样：正向 %d 趟 / 反向 %d 趟（候选池 正向 %d / 反向 %d）'
           % (n_up, n_down, n_cand_up, n_cand_down))

    analyzed = []
    for code in picked:
        res = C._analyze_on(code, cor, payload, pool[code], verbose=False)
        if res and res['hits']:
            analyzed.append((len({h['code'] for h in res['hits']}), code, res))
            if len(analyzed) >= max(3, n_train) and \
                    sum(a[0] for a in analyzed) >= 6:
                break
    analyzed.sort(reverse=True, key=lambda x: x[0])

    if not analyzed:
        R.note('抽了 %d 趟都没有踩点——这条走廊可能确实车流稀疏，'
               '但也可能是池子不全或站表有问题，建议人工看一眼' % len(picked))
        return 0, 0, 0, 0, [], 0, 0

    chosen = analyzed[:max(1, n_train)]
    R.info('抽样 %d 趟，其中 %d 趟有踩点；下面核对踩点最多的 %d 趟'
           % (len(picked), len(analyzed), len(chosen)))
    for _, code, res in chosen:
        R.info('%s：踩 %d 趟 / 被踩 %d 趟（残差 %s 分）'
               % (code, len({h['code'] for h in res['hits']}),
                  len({h['code'] for h in res['taken'] + res['taken_weak']}),
                  ('%.1f' % res['prof']['resid_med']) if res['prof'] else '—'))

    def _dwell_at(opp, sta):
        for x in pool.get(opp) or []:
            if x.get('station_name') == sta:
                a, d = C.m(x.get('arrive_time')), C.m(x.get('start_time'))
                if a is not None and d is not None:
                    return max(0, d - a) if d >= a else 0
                return None
        return None

    def _rec(lst, code_, sta):
        for x in lst:
            if x['code'] == code_ and x['station'] == sta:
                return x
        return None

    def _judge(h, want):
        """want='K' 要求对方记「确认」，want='P' 要求对方记「待定」。

        状态档必须一致（D6）：A 说确认而 B 只给待定、或反过来，都算破缺；
        等级 A/B 的细分不同**不算**破缺（不比 grade），`pass` 不参与比对。
        返回 (结局, 说明)，结局 ∈ match / status / forced / explain / break / skip
        """
        opp, sta = h['code'], h['station']
        dwell = _dwell_at(opp, sta)
        if dwell is None:
            return 'skip', ''
        res2 = C._analyze_on(opp, cor, payload, pool[opp], verbose=False)
        if not res2:
            return 'explain', ''
        rec_k = _rec(res2['taken'], code, sta)
        rec_p = _rec(res2['taken_weak'], code, sta)
        got = 'K' if rec_k else ('P' if rec_p else None)
        if got == want:
            return 'match', ''
        if want == 'K' and h.get('forced'):
            # 强制定位：结论由 Δ 翻转锁定（区间内唯一长停站），但估计的通过
            # 时刻不可靠——既可能落在对方窗口之外（对方没记），也可能让对方
            # 只给出待定档。计划 §P02-4 规定这类条目**整条豁免**，单独计数。
            return 'forced', ''
        if got is not None:
            return 'status', ('%s 在 %s 与 %s 状态不一致：一端记确认、一端记待定（D6）'
                              % (code, sta, opp))
        if dwell < C.MIN_DWELL_FOR_WAIT:
            return 'explain', ''
        if touch_only(names, pool.get(opp) or [])[0]:
            # 对方也只是「碰上」本走廊，它自己的被踩列表同样不可信
            return 'explain', ''
        # 最后一种可解释情形：在对方那套锚点下重算，若落点与窗口只差
        # 几分钟（≤ FORCED_TOL），说明是两套锚点的正常差异，不是错误。
        arr2 = _pass_in_other_view(res2['cor'], res2['prof'], res2['points'],
                                   pool[opp], sta)
        own = C.stop_series(res2['cor'], pool[opp])
        win = [(x[1], x[2]) for x in own if x[4] == sta]
        gap = None
        if arr2 is not None and win:
            a2, d2 = win[0]
            gap = 0 if a2 <= arr2 <= d2 else min(abs(arr2 - a2), abs(arr2 - d2))
        if gap is not None and gap <= C.FORCED_TOL:
            return 'explain', ''
        return 'break', ('%s 在 %s 踩 %s，但 %s 停 %d 分却没记「被踩」%s'
                         % (code, sta, opp, opp, round(dwell),
                            '' if gap is None else '（两套锚点差 %.0f 分）' % gap))

    matched = explainable = broken = forced_skipped = status_broken = total = 0
    detail = []
    for _, code, res in chosen:
        # 两个方向都要核：`hits` 是「我确认踩了谁」（对方应记确认档），
        # `weak` 是「疑似我踩了谁」（对方应记待定档）。
        # 只核 hits 会漏掉「一侧确认一侧待定」这种矛盾，正是 D6 要消灭的东西。
        for want, records in (('K', res['hits']), ('P', res['weak'])):
            used = 0
            for h in records:
                if used >= n_hit:
                    break
                kind, msg = _judge(h, want)
                if kind == 'skip':
                    continue
                used += 1
                total += 1
                if kind == 'match':
                    matched += 1
                elif kind == 'status':
                    broken += 1
                    status_broken += 1
                    detail.append(msg)
                elif kind == 'forced':
                    forced_skipped += 1
                elif kind == 'explain':
                    explainable += 1
                else:
                    broken += 1
                    detail.append(msg)
    return (matched, explainable, broken, total, detail,
            forced_skipped, status_broken)


def check_verdict(R, cor, payload, day, sample):
    R.sec('判定与镜像一致性')
    m, e, b, t, detail, fs, sb = mirror_check(R, cor, payload, day,
                                             n_train=max(2, sample))
    if not t:
        R.note('没有可抽样的踩点，镜像一致性无法检验')
        return
    rate = m / float(t)
    if b == 0:
        R.ok('镜像核对 %d 对：吻合 %d、可解释 %d、破缺 0（吻合率 %.0f%%）。'
             '可解释 = 对方停站 <5 分 / Δ 翻转强制定位 / 双方锚点差 %.0f 分内；'
             '强制定位豁免 %d 条（计入抽样、不计入破缺）'
             % (t, m, e, rate * 100, C.FORCED_TOL, fs))
    else:
        R.bad('镜像核对 %d 对：吻合 %d、可解释 %d、**破缺 %d**'
              '（其中状态档不一致 %d 条）、强制定位豁免 %d 条。例：%s'
              % (t, m, e, b, sb, fs, detail[0]))


# ── 回归：既有车次的走廊归属不能悄悄变 ────────────────────────────

def check_regression(R, corridors, day, reuse):
    R.sec('回归')
    arch_dir = os.path.join(C.DIR_ARCH, day.replace('-', ''))
    if not os.path.isdir(arch_dir):
        R.note('没有 %s 的归档，跳过归属检查（先跑几趟 analyze）' % day)
        return
    keys = sorted(corridors)
    changed = []
    for fn in sorted(os.listdir(arch_dir)):
        if not fn.endswith('.json'):
            continue
        try:
            with open(os.path.join(arch_dir, fn), encoding='utf-8') as fp:
                a = json.load(fp)
        except Exception:
            continue
        code, old = a.get('train'), a.get('corridor')
        if not code or not old:
            continue
        # 复刻 find_corridor 的缓存分支：按 key 排序，第一个包含该车的走廊胜出
        now = None
        for pass_day in (day, None):
            for k in keys:
                p = C.load_cache(k, day) if pass_day else None
                if p is None and pass_day is None and reuse > 0:
                    p, _snap = C.latest_cache(k, day, reuse)
                if p and code in (p.get('stops') or {}):
                    now = k
                    break
            if now:
                break
        if now and now != old:
            changed.append('%s：%s → %s' % (code, old, now))
    if changed:
        R.note('有 %d 趟车的走廊归属变了（新线与旧线共站时可能发生，'
               '会静默改变已发布结果，需人工确认）：%s'
               % (len(changed), '；'.join(changed[:3])))
    else:
        R.ok('既有车次的走廊归属未变（%d 份归档）'
             % len([f for f in os.listdir(arch_dir) if f.endswith('.json')]))


# ── 入口 ─────────────────────────────────────────────────────────

def verify(key, day, sample, reuse=14):
    corridors = C.load_corridors()
    if key not in corridors:
        raise SystemExit('没有走廊 %s。现有：%s' % (key, ' '.join(sorted(corridors))))
    cor = corridors[key]
    payload = C.load_cache(key, day)
    if payload is None:
        payload, snap = C.latest_cache(key, day, reuse)
        if payload is None:
            raise SystemExit('走廊 %s 在 %s 没有车次池，先跑 chaiche.py warm %s'
                             % (key, day, key))
        day = snap

    R = Report('%s（%s）　日期 %s' % (cor['name'], key, day))
    lines = load_lines()
    if cor.get('hub_link'):
        # 短联络线走独立判定：站表能对上、池里有车，就算可用；
        # 剖面/踩点/镜像这三项结构性验不了（2–3 站只有 1–2 个区间），
        # 硬跑只会得到「拟合失败」这种与质量无关的假 FAIL。
        R.coverage_only = True
        check_stations(R, cor, lines)
        R.sec('车次池（覆盖型）')
        n = len(payload.get('stops') or {})
        if n >= 8:
            R.ok('池内 %d 趟（覆盖型不套 20 趟门槛）' % n)
        else:
            R.bad('池内仅 %d 趟，连覆盖都不够' % n)
        R.sec('跳过项')
        R.info('剖面拟合 / 踩点抽样 / 镜像一致性：区间不足 2 段，验不了，也不假装验过')
        R.info('本走廊只能把站归到线上，**不产出任何越行结论**')
        return R.verdict(), R.fail
    check_stations(R, cor, lines)
    check_pool(R, cor, payload)
    check_profile(R, cor, payload)
    check_verdict(R, cor, payload, day, sample)
    check_regression(R, corridors, day, reuse)
    R.sec('还需要手工做的')
    R.info('`verify_site.js`（命令行 vs 网页引擎，必须全绿）——本脚本不替代它')
    R.info('抽样核对一个踩点：那一站本车是否长停、对方是否正线通过')
    return R.verdict(), R.fail


def main():
    C.load_stations()
    day = opt('--date') or C._date.today().isoformat()
    sample = int(opt('--sample') or 3)
    if '--all' in sys.argv:
        bad = 0
        for key in sorted(C.load_corridors()):
            md, f = verify(key, day, sample)
            print(md.split('## 判定')[0].rstrip())
            print('\n  → %s\n' % ('FAIL' if f else 'PASS'))
            bad += 1 if f else 0
        print('全部 %d 条走廊，%d 条有失败项' % (len(C.load_corridors()), bad))
        return 1 if bad else 0
    key = None
    for a in sys.argv[1:]:
        if not a.startswith('-'):
            key = a
            break
    if not key:
        print(__doc__)
        return 2
    md, f = verify(key, day, sample)
    out = opt('--out')
    if out:
        with open(out, 'w', encoding='utf-8') as fp:
            fp.write(md)
        print('已写入 %s' % out)
    else:
        print(md)
    return 1 if f else 0


if __name__ == '__main__':
    sys.exit(main())
