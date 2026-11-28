#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""virtual_junctions.py — GTFS 轨迹实证 + 跨枢纽虚拟衔接点

解决的问题
----------
跨线车在两条已收录走廊的衔接站「通过不停车」时（典型：G28 上海→无锡东
在昆山南不停车、G310 桂林→长沙南在衡阳东不停车），车次经停表里不存在
衔接站名，导致：
  1. 两走廊各自只有 1 个实停站，按边 DP 切出缺口（上海→无锡东 / 桂林→长沙南
     整段消失）；
  2. 该区段上全部中间站和真实越行漏检（如 G28@苏州北 踩 G7292、
     G310@永州 踩 G1504、G310@衡山西 踩 G1110）。

实现原则（零臆造、全网通用、Py/JS 同源）
----------------------------------------
1. **GTFS shapes.txt 轨迹实证**：仅当列车自身 GTFS 轨迹（shape_id）在 600 m
   以内单调经过衔接站 J 以及 k1(A→J)、k2(J→B) 沿途所有有坐标的中间站时，
   才确认 2 跳链 (k1, J, k2)。彻底杜绝纯图论最短路的跨线胡猜。
2. **无 shape 车次保守继承**：仅当同向缺口边 (A, B) 已有 ≥2 趟实证车次且
   100% 一致指向唯一 (k1, J, k2)，且该车区间时长落在实证车中位时长的
   [0.75, 1.35] 倍（同速度等级）时，才允许继承。
3. **剖面比例定刻 + 双段线速校核**：用 k1 / k2 的实测剖面纯运行时分按比例
   分摊 A→B 总历时，取整分钟（HH:MM），确保 Python 与 JS 读取完全同一时刻；
   同时校验 A→J 与 J→B 两半段均通过 C-19/C-20 线速检查。
4. **不污染基线**：虚拟衔接点写入池内时带 `"virtual": true`，剖面拟合
   (`fit_profile`)、锚点供体 (`anchor_points`)、覆盖度统计与车站经停均排除它，
   仅参与目标车与对手车的分段路由和通过时刻推算，并在越行记录上追加
   `virtual_anchor` 标签。

用法：
    python tools/virtual_junctions.py --date 2026-11-27
    python tools/virtual_junctions.py --date 2026-11-27 --extra-gtfs data/gtfs/output_gtfs_20261121.zip
"""
import csv
import io
import json
import math
import os
import sys
import zipfile
from collections import defaultdict
from datetime import date as _date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
if BASE not in sys.path:
    sys.path.insert(0, BASE)

END_TOL_M = 1500.0     # A、B 端点到 shape 的最大允许距离（大站站场较宽）
MID_TOL_M = 600.0      # 衔接站 J 与沿途中间站到 shape 的最大允许距离
INHERIT_MIN_N = 2      # 无 shape 车次继承所需的最小实证车次数
INHERIT_DT_LO = 0.75   # 继承车次历时相对实证中位数的下限
INHERIT_DT_HI = 1.35   # 继承车次历时相对实证中位数的上限


def _proj_poly(lat0, lon0, pts):
    """点到折线的最短距离（米）及沿折线投影位置（连续顶点索引）。"""
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110540.0
    best_d2 = float('inf')
    best_pos = 0.0
    prev = None
    for idx, (la, lo) in enumerate(pts):
        x = (lo - lon0) * kx
        y = (la - lat0) * ky
        if prev is None:
            d2 = x * x + y * y
            if d2 < best_d2:
                best_d2 = d2
                best_pos = 0.0
        else:
            ax, ay = prev
            dx, dy = x - ax, y - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 <= 1e-12 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
            px, py = ax + t * dx, ay + t * dy
            d2 = px * px + py * py
            if d2 < best_d2:
                best_d2 = d2
                best_pos = (idx - 1) + t
        prev = (x, y)
    return math.sqrt(best_d2), best_pos


def _bbox_lb(lat0, lon0, bbox):
    """点到 bbox 的下界距离（米），用于快速排除。"""
    dlat = max(bbox[0] - lat0, lat0 - bbox[1], 0.0)
    dlon = max(bbox[2] - lon0, lon0 - bbox[3], 0.0)
    return max(dlat * 110540.0, dlon * 111320.0 * math.cos(math.radians(lat0)))


def _load_gtfs_coords_and_shapes(gtfs_zip, day, active_codes,
                                 extra_zip=None, single_day=False):
    """读取站坐标与活跃车次的 shape_id（优先主包、基准日开行 trip）。"""
    import chaiche as C

    stop_ll = {}
    code_shape = {}      # code -> (shape_id, zip_path)

    def _scan_zip(zpath, is_extra=False):
        if not zpath or not os.path.exists(zpath):
            return
        d0 = _date.fromisoformat(day)
        ymd = day.replace('-', '')
        w0 = (d0 - timedelta(days=C.ACTIVE_WINDOW_BEFORE)).strftime('%Y%m%d')
        w1 = (d0 + timedelta(days=C.ACTIVE_WINDOW_AFTER)).strftime('%Y%m%d')
        with zipfile.ZipFile(zpath) as zf:
            with zf.open('stops.txt') as fp:
                for r in csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')):
                    nm = (r.get('stop_name') or '').strip()
                    if nm and nm not in stop_ll:
                        try:
                            stop_ll[nm] = (float(r['stop_lat']), float(r['stop_lon']))
                        except (ValueError, KeyError):
                            pass
            svc_dates = defaultdict(set)
            with zf.open('calendar_dates.txt') as fp:
                for r in csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')):
                    if r.get('exception_type', '1') == '1':
                        svc_dates[r['service_id']].add(r['date'])
            best = {}
            with zf.open('trips.txt') as fp:
                for r in csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')):
                    code = (r.get('trip_short_name') or '').strip()
                    if not code or code not in active_codes:
                        continue
                    if is_extra and code in code_shape:
                        continue
                    sid = (r.get('shape_id') or '').strip()
                    if not sid:
                        continue
                    svc = r.get('service_id') or ''
                    ds = svc_dates.get(svc) or set()
                    on_day = 1 if ymd in ds else 0
                    in_win = sum(1 for x in ds if w0 <= x <= w1)
                    if single_day and not on_day:
                        continue
                    if not single_day and in_win == 0 and not is_extra:
                        continue
                    key = (on_day, in_win, len(ds))
                    old = best.get(code)
                    if old is None or key > old[0]:
                        best[code] = (key, sid)
            for code, (_, sid) in best.items():
                if code not in code_shape:
                    code_shape[code] = (sid, zpath)

    _scan_zip(gtfs_zip, is_extra=False)
    if extra_zip and os.path.exists(extra_zip):
        _scan_zip(extra_zip, is_extra=True)
    return stop_ll, code_shape


def _stream_shapes(zpath, need_sids):
    """流式读取指定 shape_id 集合的点列。"""
    if not need_sids or not zpath or not os.path.exists(zpath):
        return {}
    out = {}
    with zipfile.ZipFile(zpath) as zf:
        with zf.open('shapes.txt') as fp:
            rd = csv.reader(io.TextIOWrapper(fp, encoding='utf-8-sig'))
            next(rd, None)
            cur, buf = None, None
            for row in rd:
                sid = row[0]
                if sid != cur:
                    if cur is not None and buf is not None:
                        out[cur] = buf
                    cur = sid
                    buf = [] if sid in need_sids else None
                if buf is not None:
                    buf.append((float(row[1]), float(row[2])))
            if cur is not None and buf is not None:
                out[cur] = buf
    return out


def _edge_dt(s_a, s_b):
    """从 s_a 发车到 s_b 到达的分钟数（处理跨零点）。"""
    import chaiche as C
    da = C.m(s_a.get('start_time'))
    if da is None:
        da = C.m(s_a.get('arrive_time'))
    ab = C.m(s_b.get('arrive_time'))
    if ab is None:
        ab = C.m(s_b.get('start_time'))
    if da is None or ab is None:
        return None, None, None
    while ab < da - C.T_CLOCK_TOL:
        ab += 1440
    dt = ab - da
    if dt <= 0:
        # 短时抖动或跨夜超 20 小时
        if ab + 1440 - da <= 1440:
            ab += 1440
            dt = ab - da
        else:
            return None, None, None
    return da, ab, dt


def inject_virtual_junctions(day, cors, gtfs_zip=None, extra_zip=None,
                             single_day=False, verbose=True):
    """扫描 cache/<day> 下全部走廊池，对 GTFS 轨迹实证通过的跨枢纽缺口边
    注入虚拟衔接点，并写回涉及走廊的缓存池。

    可幂等重复执行：入口会先剥离已有 virtual 条目再重新推算。
    返回统计 dict。
    """
    import chaiche as C

    gtfs_zip = gtfs_zip or C.gtfs_pool_path()
    if not os.path.exists(gtfs_zip):
        if verbose:
            C.warn('[虚拟衔接] 缺少 GTFS 包 %s，跳过' % gtfs_zip)
        return {'injected_edges': 0, 'injected_trains': 0}

    # 1. 读取现有全部池，收集每趟车的真实经停序列（剥离旧 virtual 保证幂等）
    payloads = {}
    real_stops = {}          # code -> 真实经停列表（取最全的那份）
    code_sched = {}          # code -> 非基准日开行元数据
    for key in sorted(cors):
        p = C.load_cache(key, day)
        if not p:
            continue
        payloads[key] = p
        for code, sc in (p.get('sched') or {}).items():
            if code not in code_sched:
                code_sched[code] = sc
        for code, sl in (p.get('stops') or {}).items():
            clean = [dict(s) for s in sl if not s.get('virtual')]
            if code not in real_stops or len(clean) > len(real_stops[code]):
                real_stops[code] = clean

    if not payloads:
        return {'injected_edges': 0, 'injected_trains': 0}

    # 2. 走廊站表索引与非 hub_link 桥接候选
    bridge_cors = [k for k, c in cors.items() if not c.get('hub_link') and k in payloads]
    cor_pos = {}             # k -> {station_name: idx}
    cor_names = {}           # k -> [station_name, ...]
    cor_kms = {}             # k -> [km, ...]
    sta_to_cors = defaultdict(list)
    for k in bridge_cors:
        sts = cors[k]['stations']
        cor_names[k] = [s['name'] for s in sts]
        cor_kms[k] = [s.get('km') for s in sts]
        cor_pos[k] = {s['name']: i for i, s in enumerate(sts)}
        for s in sts:
            sta_to_cors[s['name']].append(k)

    # 任意两走廊的共享站表（衔接点候选）
    shared_cache = {}
    for i, k1 in enumerate(bridge_cors):
        s1 = set(cor_pos[k1])
        for k2 in bridge_cors[i + 1:]:
            inter = sorted(s1 & set(cor_pos[k2]))
            if inter:
                shared_cache[(k1, k2)] = inter
                shared_cache[(k2, k1)] = inter

    # 任意单条走廊是否已同时包含 (A, B)（含 hub_link，因为 plan_route 会覆盖）
    all_cor_sets = {k: {s['name'] for s in cors[k]['stations']} for k in payloads}
    single_pair_cache = {}

    def _covered_by_one_cor(a, b):
        pair = (a, b)
        hit = single_pair_cache.get(pair)
        if hit is not None:
            return hit
        ok = any(a in sset and b in sset for sset in all_cor_sets.values())
        single_pair_cache[pair] = ok
        return ok

    # 3. 预拟合每条桥接走廊的「分速度档」正反向剖面（仅用真实停站）与参考速度
    # 关键：沪宁/衡柳等混跑线全池剖面混入普速慢车，会导致高铁车虚拟衔接刻偏晚 3-5 分；
    # 按实测 pace 选最接近本段均速 v_all 的档位（F/M/S/*），高铁/普速各自用同速剖面。
    prof_buckets = {}        # k -> [(pace, prof_fwd, prof_rev), ...]
    ref_pace = {}
    for k in bridge_cors:
        cor = cors[k]
        cor_r = C.mirror_cor(cor)
        real_pool = {c: [s for s in sl if not s.get('virtual')]
                     for c, sl in (payloads[k].get('stops') or {}).items()}
        real_pool = {c: sl for c, sl in real_pool.items() if len(sl) >= 2}
        cor_tmp = dict(cor, _pool_day=day)
        ref_pace[k] = C.corridor_ref_pace(cor_tmp, real_pool)
        fine, _wide = C.kind_buckets(real_pool, cor_tmp)
        b_list = []
        for g in C.KIND_ORDER:
            sub = fine.get(g) or {}
            if len(sub) < 5:
                continue
            sub_on, _ = C.online_train(cor_tmp, real_pool, sub)
            pf = C.fit_profile(cor, sub_on, verbose=False)
            pr = C.fit_profile(cor_r, sub_on, verbose=False)
            kp = C.kind_pace(cor_tmp, sub) or ref_pace[k] or 150.0
            if pf or pr:
                b_list.append((kp, pf, pr))
        if not b_list:
            sub_on, _ = C.online_train(cor_tmp, real_pool)
            pf = C.fit_profile(cor, sub_on, verbose=False)
            pr = C.fit_profile(cor_r, sub_on, verbose=False)
            kp = C.kind_pace(cor_tmp, real_pool) or ref_pace[k] or 150.0
            if pf or pr:
                b_list.append((kp, pf, pr))
        prof_buckets[k] = b_list

    def _seg_prof_time(k, sta_from, sta_to, target_v=None):
        """走廊 k 上 sta_from -> sta_to 的速度匹配剖面纯运行时分（分），无剖面退回里程/均速。"""
        pos = cor_pos[k]
        i0, i1 = pos[sta_from], pos[sta_to]
        n = len(cor_names[k])
        b_list = prof_buckets.get(k) or []
        if b_list:
            if target_v and target_v > 0:
                chosen = min(b_list, key=lambda x: abs((x[0] or 150.0) / target_v - 1.0))
            else:
                chosen = b_list[len(b_list) // 2]
            _, pf, pr = chosen
            if i1 > i0 and pf and pf.get('cum'):
                t = pf['cum'][i1] - pf['cum'][i0]
                if t > 0:
                    return t
            elif i0 > i1 and pr and pr.get('cum'):
                r0, r1 = n - 1 - i0, n - 1 - i1
                t = pr['cum'][r1] - pr['cum'][r0]
                if t > 0:
                    return t
        ka, kb = cor_kms[k][i0], cor_kms[k][i1]
        if ka is not None and kb is not None and abs(kb - ka) > 0:
            vr = ref_pace.get(k) or 150.0
            return abs(kb - ka) / (vr / 60.0)
        return float(abs(i1 - i0)) * 5.0

    def _half_leg_pace_ok(k, sta_from, sta_to, dt_min):
        """单半段 A->J 或 J->B 是否满足 C-19/C-20 线速约束。"""
        if dt_min <= 0:
            return False
        pos = cor_pos[k]
        ka, kb = cor_kms[k][pos[sta_from]], cor_kms[k][pos[sta_to]]
        if ka is None or kb is None:
            return True
        dist = abs(kb - ka)
        if dist < 50.0:
            # 短段只防极端不合理超速（> vmax_seg）
            vlim = C.segment_speed_limit(cors[k])
            return (dist / (dt_min / 60.0)) <= vlim * 1.15
        pace = dist / (dt_min / 60.0)
        vmax = cors[k].get('vmax')
        if vmax and pace > float(vmax):
            return False
        rp = ref_pace.get(k)
        if rp and pace < float(rp) * 0.5:
            return False
        return True

    # 4. 收集全网车次的缺口边 (code, edge_idx, A, B, da, ab, dt) 及其 2 跳候选链
    cand_chains_cache = {}

    def _candidate_chains(a, b):
        pair = (a, b)
        if pair in cand_chains_cache:
            return cand_chains_cache[pair]
        chains = []
        cs_a = sta_to_cors.get(a) or ()
        cs_b = sta_to_cors.get(b) or ()
        for k1 in cs_a:
            for k2 in cs_b:
                if k1 == k2:
                    continue
                for j in shared_cache.get((k1, k2)) or ():
                    if j == a or j == b:
                        continue
                    i_a, i_j1 = cor_pos[k1][a], cor_pos[k1][j]
                    i_j2, i_b = cor_pos[k2][j], cor_pos[k2][b]
                    ka, kj1 = cor_kms[k1][i_a], cor_kms[k1][i_j1]
                    kj2, kb = cor_kms[k2][i_j2], cor_kms[k2][i_b]
                    d1 = abs(kj1 - ka) if (ka is not None and kj1 is not None) else None
                    d2 = abs(kb - kj2) if (kb is not None and kj2 is not None) else None
                    if d1 is not None and d1 <= 0:
                        continue
                    if d2 is not None and d2 <= 0:
                        continue
                    # 列出两条半段上的所有中间站名（不含端点，供轨迹单调性检验）
                    step1 = 1 if i_j1 > i_a else -1
                    mid1 = [cor_names[k1][x] for x in range(i_a + step1, i_j1, step1)]
                    step2 = 1 if i_b > i_j2 else -1
                    mid2 = [cor_names[k2][x] for x in range(i_j2 + step2, i_b, step2)]
                    chains.append({
                        'k1': k1, 'j': j, 'k2': k2,
                        'd1': d1, 'd2': d2,
                        'mid1': mid1, 'mid2': mid2,
                        'sup': (1 if cors[k1].get('supplement') else 0) +
                               (1 if cors[k2].get('supplement') else 0),
                    })
        cand_chains_cache[pair] = chains
        return chains

    gap_items = []
    codes_with_gaps = set()
    for code, sl in real_stops.items():
        if len(sl) < 2:
            continue
        for idx in range(len(sl) - 1):
            a = sl[idx].get('station_name')
            b = sl[idx + 1].get('station_name')
            if not a or not b or a == b:
                continue
            if _covered_by_one_cor(a, b):
                continue
            chains = _candidate_chains(a, b)
            if not chains:
                continue
            da, ab, dt = _edge_dt(sl[idx], sl[idx + 1])
            if dt is None or dt < 2:
                continue
            gap_items.append((code, idx, a, b, da, ab, dt, chains))
            codes_with_gaps.add(code)

    if not gap_items:
        return {'injected_edges': 0, 'injected_trains': 0}

    # 5. 读取站坐标与涉及车次的 shape_id，流式加载所需 shapes
    stop_ll, code_shape = _load_gtfs_coords_and_shapes(
        gtfs_zip, day, codes_with_gaps, extra_zip=extra_zip, single_day=single_day)

    need_by_zip = defaultdict(set)
    for code in codes_with_gaps:
        sh = code_shape.get(code)
        if sh:
            need_by_zip[sh[1]].add(sh[0])

    shapes = {}
    for zpath, sids in need_by_zip.items():
        for sid, pts in _stream_shapes(zpath, sids).items():
            shapes[(zpath, sid)] = pts

    # 预计算每条 shape 的 bbox
    shape_bbox = {}
    for sk, pts in shapes.items():
        if pts:
            lats = [p[0] for p in pts]
            lons = [p[1] for p in pts]
            shape_bbox[sk] = (min(lats), max(lats), min(lons), max(lons))

    # 缓存每个 (shape_key, station_name) 的投影结果
    proj_cache = {}

    def _proj_sta(sk, nm):
        ck = (sk, nm)
        if ck in proj_cache:
            return proj_cache[ck]
        ll = stop_ll.get(nm)
        if ll is None:
            proj_cache[ck] = None
            return None
        bb = shape_bbox.get(sk)
        if bb is None:
            proj_cache[ck] = None
            return None
        if _bbox_lb(ll[0], ll[1], bb) > END_TOL_M + 500.0:
            proj_cache[ck] = (999999.0, -1.0)
            return proj_cache[ck]
        res = _proj_poly(ll[0], ll[1], shapes[sk])
        proj_cache[ck] = res
        return res

    # 6. 逐条缺口边做 GTFS 轨迹实证
    verified_picks = {}      # (code, idx) -> (chain, t_j_min, 'shape')
    edge_evidence = defaultdict(list)  # (a, b) -> [(chain_key, dt, chain)]
    no_shape_items = []

    for item in gap_items:
        code, idx, a, b, da, ab, dt, chains = item
        sh = code_shape.get(code)
        if not sh:
            no_shape_items.append(item)
            continue
        sk = (sh[1], sh[0])
        pts = shapes.get(sk)
        if not pts or len(pts) < 2:
            no_shape_items.append(item)
            continue
        pa = _proj_sta(sk, a)
        pb = _proj_sta(sk, b)
        if not pa or not pb or pa[0] > END_TOL_M or pb[0] > END_TOL_M or pa[1] >= pb[1]:
            continue

        # 截取 A..B 之间的局部折线，避免环线/折返车误投影到返程段
        lo_p = max(0, int(math.floor(pa[1])) - 2)
        hi_p = min(len(pts), int(math.ceil(pb[1])) + 3)
        sub_pts = pts[lo_p:hi_p]
        if len(sub_pts) < 2:
            continue
        la_a, lo_a = stop_ll[a]
        la_b, lo_b = stop_ll[b]
        _, pos_a = _proj_poly(la_a, lo_a, sub_pts)
        _, pos_b = _proj_poly(la_b, lo_b, sub_pts)
        if pos_a >= pos_b:
            continue

        good = []
        for ch in chains:
            # 总体合理速度预检
            if ch['d1'] is not None and ch['d2'] is not None:
                tot_km = ch['d1'] + ch['d2']
                v_all = tot_km / (dt / 60.0)
                v_max = max(C.segment_speed_limit(cors[ch['k1']]),
                            C.segment_speed_limit(cors[ch['k2']]))
                if v_all < C.MIN_PLAUSIBLE_KPH or v_all > v_max:
                    continue

            # 校验衔接站 J
            ll_j = stop_ll.get(ch['j'])
            if ll_j is None:
                continue
            dj, pos_j = _proj_poly(ll_j[0], ll_j[1], sub_pts)
            if dj > MID_TOL_M or not (pos_a < pos_j < pos_b):
                continue

            # 校验 k1(A→J) 与 k2(J→B) 沿途所有有坐标的中间站：距离 ≤600m 且严格单调
            ok_geo = True
            max_d = dj
            prev_pos = pos_a
            for mn in ch['mid1']:
                llm = stop_ll.get(mn)
                if llm is None:
                    continue
                dm, pm = _proj_poly(llm[0], llm[1], sub_pts)
                if dm > MID_TOL_M or pm <= prev_pos - 0.5 or pm >= pos_j + 0.5:
                    ok_geo = False
                    break
                if dm > max_d:
                    max_d = dm
                if pm > prev_pos:
                    prev_pos = pm
            if not ok_geo:
                continue

            prev_pos = pos_j
            for mn in ch['mid2']:
                llm = stop_ll.get(mn)
                if llm is None:
                    continue
                dm, pm = _proj_poly(llm[0], llm[1], sub_pts)
                if dm > MID_TOL_M or pm <= prev_pos - 0.5 or pm >= pos_b + 0.5:
                    ok_geo = False
                    break
                if dm > max_d:
                    max_d = dm
                if pm > prev_pos:
                    prev_pos = pm
            if not ok_geo:
                continue

            # 速度匹配剖面比例定刻 + 双半段 C-19/C-20 线速校核
            tot_km_v = (ch['d1'] or 0.0) + (ch['d2'] or 0.0)
            v_est = (tot_km_v / (dt / 60.0)) if (tot_km_v > 0 and dt > 0) else None
            t1 = _seg_prof_time(ch['k1'], a, ch['j'], target_v=v_est)
            t2 = _seg_prof_time(ch['k2'], ch['j'], b, target_v=v_est)
            frac = t1 / (t1 + t2) if (t1 + t2) > 0 else 0.5
            tj = int(round(da + dt * frac))
            tj = max(da + 1, min(ab - 1, tj))
            if not _half_leg_pace_ok(ch['k1'], a, ch['j'], tj - da):
                continue
            if not _half_leg_pace_ok(ch['k2'], ch['j'], b, ab - tj):
                continue

            tot_km = (ch['d1'] or 0.0) + (ch['d2'] or 0.0)
            prof_err = abs((t1 + t2) - dt)
            score = (ch['sup'], round(prof_err, 1), round(tot_km, 1),
                     int(round(max_d / 10.0)), ch['k1'], ch['j'], ch['k2'])
            good.append((score, ch, tj))

        if not good:
            continue
        good.sort(key=lambda x: x[0])
        _, best_ch, best_tj = good[0]
        verified_picks[(code, idx)] = (best_ch, best_tj, 'shape')
        ck = (best_ch['k1'], best_ch['j'], best_ch['k2'])
        edge_evidence[(a, b)].append((ck, dt, best_ch))

    # 7. 无 shape 车次保守继承（仅当 ≥2 趟实证车 100% 同意唯一链且同速）
    inherited_n = 0
    for code, idx, a, b, da, ab, dt, _chains in no_shape_items:
        evs = edge_evidence.get((a, b))
        if not evs or len(evs) < INHERIT_MIN_N:
            continue
        unique_cks = {e[0] for e in evs}
        if len(unique_cks) != 1:
            continue
        dts = sorted(e[1] for e in evs)
        med_dt = dts[len(dts) // 2]
        if not (med_dt * INHERIT_DT_LO <= dt <= med_dt * INHERIT_DT_HI):
            continue
        ch = evs[0][2]
        tot_km_v = (ch['d1'] or 0.0) + (ch['d2'] or 0.0)
        v_est = (tot_km_v / (dt / 60.0)) if (tot_km_v > 0 and dt > 0) else None
        t1 = _seg_prof_time(ch['k1'], a, ch['j'], target_v=v_est)
        t2 = _seg_prof_time(ch['k2'], ch['j'], b, target_v=v_est)
        frac = t1 / (t1 + t2) if (t1 + t2) > 0 else 0.5
        tj = int(round(da + dt * frac))
        tj = max(da + 1, min(ab - 1, tj))
        if not _half_leg_pace_ok(ch['k1'], a, ch['j'], tj - da):
            continue
        if not _half_leg_pace_ok(ch['k2'], ch['j'], b, ab - tj):
            continue
        verified_picks[(code, idx)] = (ch, tj, 'inherit')
        inherited_n += 1

    # 8. 生成每趟车的规范增强经停列表，并写回全部相关走廊池
    by_code = defaultdict(list)
    for (code, idx), val in verified_picks.items():
        by_code[code].append((idx, val))

    touched_cors = set()
    # 先把所有池中可能残留的旧 virtual 清理掉，保证幂等
    for k, p in payloads.items():
        for code, sl in list((p.get('stops') or {}).items()):
            if any(s.get('virtual') for s in sl):
                clean = [s for s in sl if not s.get('virtual')]
                if sum(1 for s in clean if s.get('station_name') in all_cor_sets[k]) >= 2:
                    p['stops'][code] = clean
                else:
                    p['stops'].pop(code, None)
                    if 'sched' in p and isinstance(p['sched'], dict):
                        p['sched'].pop(code, None)
                touched_cors.add(k)

    pattern_counts = defaultdict(int)
    samples = []
    for code, items in sorted(by_code.items()):
        sl = real_stops[code]
        ins_map = {idx: val for idx, val in items}
        enriched = []
        target_cors = set()
        for i, st in enumerate(sl):
            enriched.append(dict(st))
            if i in ins_map:
                ch, tj, mode = ins_map[i]
                tstr = C.hm(tj)
                enriched.append({
                    'station_name': ch['j'],
                    'arrive_time': tstr,
                    'start_time': tstr,
                    'virtual': True,
                })
                target_cors.add(ch['k1'])
                target_cors.add(ch['k2'])
                pat = '%s→[%s]→%s (%s+%s)' % (
                    sl[i]['station_name'], ch['j'], sl[i + 1]['station_name'],
                    ch['k1'], ch['k2'])
                pattern_counts[pat] += 1
                if len(samples) < 30:
                    samples.append({
                        'code': code, 'from': sl[i]['station_name'],
                        'junction': ch['j'], 'to': sl[i + 1]['station_name'],
                        'time': tstr, 'k1': ch['k1'], 'k2': ch['k2'],
                        'mode': mode,
                    })

        # 更新该车已经所在的全部池 + 新增桥接的 k1/k2 池
        for k, p in payloads.items():
            if code in (p.get('stops') or {}) or k in target_cors:
                # 确认该车在走廊 k 里至少有 2 站（含虚拟衔接站）
                if sum(1 for s in enriched if s.get('station_name') in all_cor_sets[k]) >= 2:
                    p['stops'][code] = [dict(s) for s in enriched]
                    if code in code_sched:
                        p.setdefault('sched', {})[code] = code_sched[code]
                    touched_cors.add(k)

    # 9. 落盘受影响的走廊池 + 汇总诊断元数据
    for k in sorted(touched_cors):
        fp = C.cache_path(k, day)
        with open(fp, 'w', encoding='utf-8') as f:
            json.dump(payloads[k], f, ensure_ascii=False)

    top_patterns = sorted(pattern_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:30]
    summary = {
        'date': day,
        'injected_edges': len(verified_picks),
        'shape_verified_edges': len(verified_picks) - inherited_n,
        'inherited_edges': inherited_n,
        'injected_trains': len(by_code),
        'unique_patterns': len(pattern_counts),
        'touched_corridors': len(touched_cors),
        'top_patterns': [{'pattern': p, 'count': n} for p, n in top_patterns],
        'samples': samples,
    }
    meta_p = os.path.join(C.DIR_DATA, 'virtual_junctions.json')
    os.makedirs(os.path.dirname(meta_p), exist_ok=True)
    with open(meta_p, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)

    if verbose:
        C.warn('[虚拟衔接] 注入 %d 条跨枢纽缺口边（实证 %d + 继承 %d），覆盖 %d 趟车 / %d 种模式，'
               '更新 %d 条走廊池'
               % (summary['injected_edges'], summary['shape_verified_edges'],
                  summary['inherited_edges'], summary['injected_trains'],
                  summary['unique_patterns'], summary['touched_corridors']))
    return summary


def main():
    import argparse
    import chaiche as C

    ap = argparse.ArgumentParser(description='GTFS 轨迹实证跨枢纽虚拟衔接点注入')
    ap.add_argument('--date', default=None, help='缓存日期 YYYY-MM-DD（默认取最新）')
    ap.add_argument('--gtfs', default=None, help='主 GTFS 包路径')
    ap.add_argument('--extra-gtfs', default=None, help='副 GTFS 包路径（可选）')
    ap.add_argument('--single-day', action='store_true', help='仅限基准日开行 trip')
    args = ap.parse_args()

    day = args.date
    if not day:
        ds = sorted(d for d in os.listdir(C.DIR_CACHE)
                    if os.path.isdir(os.path.join(C.DIR_CACHE, d)) and d[:2] == '20')
        if not ds:
            print('cache/ 下没有快照', file=sys.stderr)
            return 2
        day = ds[-1]

    C.load_stations()
    cors = C.load_corridors()
    res = inject_virtual_junctions(
        day, cors, gtfs_zip=args.gtfs, extra_zip=args.extra_gtfs,
        single_day=args.single_day, verbose=True)
    print('完成：%s' % json.dumps(
        {k: v for k, v in res.items() if k not in ('top_patterns', 'samples')},
        ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
