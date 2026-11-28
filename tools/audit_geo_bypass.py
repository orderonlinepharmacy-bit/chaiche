#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/audit_geo_bypass.py — 全网 GTFS 真实轨迹偏离与并行线串线只读体检（方法 5）

只读扫描全部已收录走廊，用 GTFS shapes.txt 的点到折线精确距离（poly_dist）做两项体检：
  1. 单站绕行候选（疑似新增 Y 型分岔 / 支线端头站，如改造前的北京丰台、沈阳、商丘）；
  2. 整段串线候选（同一趟车连续 >=2 站严重偏离当前归属走廊，疑似落错并行高速/普速线）。

内置「经停车坐标自证门禁」：仅对「至少 3 趟实际停靠该站的列车轨迹中位距离 <= 500m」的
车站报异常，自动屏蔽上游 stops.txt 自身坐标漂移（如定州东、昌平），避免误报。

用法：
    python tools/audit_geo_bypass.py [--day 2026-11-27] [--out tmp/geo_health.json]
"""
import argparse
import csv
import io
import json
import math
import os
import sys
import time
import zipfile
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import chaiche as C

STOP_VERIFY_M = 500.0   # 经停车中位距离 <= 500m 才认定 stops.txt 站坐标可信
STOP_VERIFY_N = 3       # 至少 3 趟经停车互证
END_TOL_M = 1500.0      # 区间起讫实停站距轨迹 <= 1500m 才认定该段 shape 可信
BYPASS_M = 1500.0       # 中间通过站距轨迹 > 1500m 判为未经过


def poly_dist(lat0, lon0, pts):
    kx = 111320.0 * math.cos(math.radians(lat0))
    ky = 110540.0
    best = float('inf')
    prev = None
    for la, lo in pts:
        x = (lo - lon0) * kx
        y = (la - lat0) * ky
        if prev is None:
            best = min(best, math.hypot(x, y))
        else:
            ax, ay = prev
            dx, dy = x - ax, y - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 <= 1e-12 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
        prev = (x, y)
    return best


def latest_day():
    d = os.path.join(ROOT, 'cache')
    if not os.path.isdir(d):
        return None
    ds = sorted(x for x in os.listdir(d) if len(x) == 10 and x[4] == '-')
    return ds[-1] if ds else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--day', default=None)
    ap.add_argument('--out', default=None)
    ap.add_argument('--min-trains', type=int, default=3)
    args = ap.parse_args()

    t0 = time.time()
    day = args.day or latest_day()
    if not day:
        print('未找到 cache 快照目录', file=sys.stderr)
        return 2

    gtfs_zip = os.path.join(ROOT, 'data', 'gtfs', 'output_gtfs.zip')
    if not os.path.exists(gtfs_zip):
        print('未找到 data/gtfs/output_gtfs.zip', file=sys.stderr)
        return 2

    C.load_stations()
    cors = C.load_corridors()
    cache_dir = os.path.join(ROOT, 'cache', day)

    # 1. 加载各走廊池与全网车次完整经停（并缓存 load_cache，避免 plan_route 重复读盘）
    pools = {}
    payloads = {}
    full_stops = {}
    for ck in sorted(cors):
        p = os.path.join(cache_dir, ck + '.json')
        if not os.path.exists(p):
            continue
        pl = json.load(open(p, encoding='utf-8'))
        payloads[ck] = pl
        stops_map = pl.get('stops') or {}
        pools[ck] = stops_map
        for code, sl in stops_map.items():
            if code not in full_stops or len(sl) > len(full_stops[code]):
                full_stops[code] = sl

    _orig_load_cache = C.load_cache
    C.load_cache = lambda key, d: payloads.get(key) if d == day else _orig_load_cache(key, d)

    # 2. 读 GTFS stops.txt 与 trips.txt
    with zipfile.ZipFile(gtfs_zip) as z:
        stops_geo = {}
        for r in csv.DictReader(io.TextIOWrapper(z.open('stops.txt'), encoding='utf-8-sig')):
            nm = r['stop_name'].strip()
            if nm not in stops_geo:
                stops_geo[nm] = (float(r['stop_lat']), float(r['stop_lon']))
        code_to_sids = defaultdict(set)
        for r in csv.DictReader(io.TextIOWrapper(z.open('trips.txt'), encoding='utf-8-sig')):
            nm = (r.get('trip_short_name') or '').strip()
            sid = (r.get('shape_id') or '').strip()
            if nm and sid:
                code_to_sids[nm].add(sid)

        # 3. 用 plan_route 收集「实际渲染出来的通过站」以及「用于自证坐标的经停样本」
        needed_by_sid = defaultdict(set)
        pass_segs = []           # (ck, code, sid, a_name, b_name, [mid_names])
        stop_verify_sids = defaultdict(list)   # st_name -> [sid, ...]

        for code, tstops in full_stops.items():
            sids = code_to_sids.get(code)
            if not sids:
                continue
            sid = min(sids)
            real_names = [s['station_name'] for s in tstops if s.get('station_name') and not s.get('virtual')]
            for nm in real_names:
                if nm in stops_geo and len(stop_verify_sids[nm]) < 15:
                    stop_verify_sids[nm].append(sid)
                    needed_by_sid[sid].add(nm)

            plan = C.plan_route(code, cors, day)
            if not plan or not plan.get('segs'):
                continue
            segs = plan['segs']
            pnames = plan.get('names') or []
            for si, sg in enumerate(segs):
                if sg.get('type') != 'cor':
                    continue
                ck = sg.get('key')
                cor = cors.get(ck)
                if not cor or cor.get('hub_link'):
                    continue
                ncor, _ = C.normalize_corridor(cor, tstops)
                st_names = [s['name'] for s in ncor['stations']]
                st_idx = {nm: i for i, nm in enumerate(st_names)}
                bset = C._bypassed_indices(ncor, tstops)

                prev_sg = segs[si - 1] if si > 0 else None
                shared_start = bool(prev_sg and prev_sg.get('type') == 'cor' and prev_sg.get('end') == sg.get('start'))
                from_nm = pnames[sg['start'] - 1] if (not shared_start and sg.get('start', 0) > 0) else sg.get('from')
                to_nm = sg.get('to')
                lo = st_idx.get(from_nm)
                if lo is None:
                    lo = st_idx.get(sg.get('from'))
                hi = st_idx.get(to_nm)
                if lo is None or hi is None or hi <= lo:
                    continue

                stop_set = {st_idx[nm] for nm in real_names if nm in st_idx}
                stops_in = [i for i in range(lo, hi + 1) if i in stop_set]
                if len(stops_in) < 2:
                    continue
                for k in range(len(stops_in) - 1):
                    a, b = stops_in[k], stops_in[k + 1]
                    anm, bnm = st_names[a], st_names[b]
                    if anm not in stops_geo or bnm not in stops_geo:
                        continue
                    mids = [st_names[m] for m in range(a + 1, b)
                            if m not in bset and st_names[m] in stops_geo]
                    if not mids:
                        continue
                    pass_segs.append((ck, code, sid, anm, bnm, mids))
                    needed_by_sid[sid].add(anm)
                    needed_by_sid[sid].add(bnm)
                    for mnm in mids:
                        needed_by_sid[sid].add(mnm)

        # 4. 流式扫一遍 shapes.txt 计算精确 poly_dist
        dist_map = {}
        cur_sid = None
        cur_pts = None

        def flush(sid, pts):
            tgts = needed_by_sid.get(sid)
            if not tgts or not pts:
                return
            lats = [p[0] for p in pts]
            lons = [p[1] for p in pts]
            b0, b1, c0, c1 = min(lats), max(lats), min(lons), max(lons)
            for nm in tgts:
                la, lo = stops_geo[nm]
                dlat = max(b0 - la, la - b1, 0.0)
                dlon = max(c0 - lo, lo - c1, 0.0)
                lb = max(dlat * 110540.0, dlon * 111320.0 * math.cos(math.radians(la)))
                if lb > 3000.0:
                    dist_map[(sid, nm)] = lb
                else:
                    dist_map[(sid, nm)] = poly_dist(la, lo, pts)

        with z.open('shapes.txt') as f:
            rd = csv.reader(io.TextIOWrapper(f, encoding='utf-8-sig'))
            next(rd)
            for row in rd:
                sid = row[0]
                if sid != cur_sid:
                    if cur_sid is not None and cur_pts is not None:
                        flush(cur_sid, cur_pts)
                    cur_sid = sid
                    cur_pts = [] if sid in needed_by_sid else None
                if cur_pts is not None:
                    cur_pts.append((float(row[1]), float(row[2])))
            if cur_sid is not None and cur_pts is not None:
                flush(cur_sid, cur_pts)

    # 5. 站点坐标自证
    coord_ok = set()
    coord_bad = {}
    for nm, sids in stop_verify_sids.items():
        ds = sorted(dist_map[(sid, nm)] for sid in sids if (sid, nm) in dist_map)
        if len(ds) >= STOP_VERIFY_N:
            med = ds[len(ds) // 2]
            if med <= STOP_VERIFY_M:
                coord_ok.add(nm)
            else:
                coord_bad[nm] = round(med)

    # 6. 分类统计：单站绕行 vs 整段串线（连续 >=2 站偏离）
    single_bypass = defaultdict(lambda: {'far': 0, 'near': 0, 'dists': [], 'pairs': defaultdict(int), 'codes': []})
    multi_parallel = defaultdict(lambda: {'count': 0, 'codes': [], 'mids_sample': []})

    for ck, code, sid, anm, bnm, mids in pass_segs:
        da = dist_map.get((sid, anm))
        db = dist_map.get((sid, bnm))
        if da is None or db is None or da > END_TOL_M or db > END_TOL_M:
            continue
        ver_mids = [m for m in mids if m in coord_ok]
        if not ver_mids:
            continue
        far_mids = []
        for m in ver_mids:
            dm = dist_map.get((sid, m))
            if dm is None:
                continue
            if dm > BYPASS_M:
                far_mids.append((m, dm))
            else:
                single_bypass[(ck, m)]['near'] += 1

        if len(far_mids) == 1:
            m, dm = far_mids[0]
            rec = single_bypass[(ck, m)]
            rec['far'] += 1
            rec['dists'].append(dm)
            rec['pairs'][(anm, bnm)] += 1
            if len(rec['codes']) < 5:
                rec['codes'].append(code)
        elif len(far_mids) >= 2:
            # 整段并行线串线
            pk = (ck, anm, bnm)
            rec = multi_parallel[pk]
            rec['count'] += 1
            if len(rec['codes']) < 6:
                rec['codes'].append(code)
            if not rec['mids_sample']:
                rec['mids_sample'] = [x[0] for x in far_mids[:6]]

    sb_rows = []
    for (ck, m), rec in single_bypass.items():
        if rec['far'] >= args.min_trains:
            med = round(sorted(rec['dists'])[len(rec['dists']) // 2])
            tot = rec['far'] + rec['near']
            top_p = sorted(rec['pairs'].items(), key=lambda x: -x[1])[:2]
            sb_rows.append({
                'corridor': ck, 'corName': cors[ck]['name'], 'station': m,
                'far': rec['far'], 'near': rec['near'],
                'ratio': round(100.0 * rec['far'] / max(tot, 1), 1),
                'medDistM': med, 'examples': rec['codes'],
                'topPairs': [f'{a}→{b}({c})' for (a, b), c in top_p],
            })
    sb_rows.sort(key=lambda x: -x['far'])

    mp_rows = []
    for (ck, a, b), rec in multi_parallel.items():
        if rec['count'] >= args.min_trains:
            mp_rows.append({
                'corridor': ck, 'corName': cors[ck]['name'],
                'seg': f'{a}→{b}', 'count': rec['count'],
                'examples': rec['codes'], 'bypassedStations': rec['mids_sample'],
            })
    mp_rows.sort(key=lambda x: -x['count'])

    elapsed = time.time() - t0
    print(f'=== 全网 GTFS 轨迹偏离与并行线串线体检（数据日 {day}，耗时 {elapsed:.1f}s） ===')
    print(f'坐标自证可信站点：{len(coord_ok)} 个；自动屏蔽上游坐标漂移站：{len(coord_bad)} 个')
    print(f'\n1) 单站绕行候选（>={args.min_trains} 趟，疑似支线/联络线绕行）：{len(sb_rows)} 处')
    for r in sb_rows[:15]:
        print(f"   {r['corridor']:20s} {r['station']:8s} 偏离={r['far']:3d} 经过={r['near']:3d} ({r['ratio']:5.1f}%) 中位={r['medDistM']:5d}m 例={r['examples'][:3]} 区间={','.join(r['topPairs'])}")

    print(f'\n2) 整段并行线串线候选（连续 >=2 站偏离，>={args.min_trains} 趟）：{len(mp_rows)} 组')
    for r in mp_rows[:15]:
        print(f"   {r['corridor']:20s} {r['seg']:16s} 车次={r['count']:3d} 例={r['examples'][:4]} 跳过={','.join(r['bypassedStations'][:4])}")

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, 'w', encoding='utf-8') as f:
            json.dump({
                'day': day,
                'verifiedStations': len(coord_ok),
                'badCoordStations': len(coord_bad),
                'singleBypass': sb_rows,
                'multiParallel': mp_rows,
            }, f, ensure_ascii=False, indent=2)
        print(f'\n已写出明细至 {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
