#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地快照编译成网页可直接加载的数据包。

网页端不联网、不建池，判定全部在浏览器里算。所以这里要做两件事：
  1. 把 cache 里上万条站次压成紧凑数组（索引化 + 分钟整数）
  2. 预先把「自由运行剖面」拟合好（它只依赖走廊，与目标车无关）

输出 site/data/rail.js（window.RAIL_DATA = {...}），用 <script> 直接加载，
避开 file:// 下的 fetch 跨域限制。
"""

import json
import os
import time
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import chaiche as C

OUT_DIR = os.path.join(BASE, 'site', 'data')
VER_FILE = os.path.join(BASE, 'data', 'gtfs', 'version.json')
EXC_FILE = os.path.join(BASE, 'data', 'cutover_exceptions.json')


def cutover_exceptions():
    """切换期例外走廊（逐走廊门禁未达标，2026-11-06 裁决）。

    名单由 `tools/assess_kinds_removal.py --exceptions-out` 产出。这些走廊在
    A 全库启用后仍可能混入跨线车，按 C-12 走「待定」：页面标低置信、
    不进确认/榜单，并写进已知局限。名单缺失/损坏时返回空集合，不影响打包。
    """
    if not os.path.exists(EXC_FILE):
        return set()
    try:
        with open(EXC_FILE, encoding='utf-8') as fp:
            return {e['key'] for e in json.load(fp).get('exceptions', [])}
    except Exception:
        return set()


def read_lines_version():
    """官方线路站表（chinese-railway-gtfs）的版本信息。

    release tag 形如 gtfs-20261025-140257，前 8 位是数据日期、后 6 位是抓取时分（UTC）。
    页面上要显示「线路数据更新到哪天」，所以直接从 tag 解出来，
    不依赖 published_at（那是 GitHub 打包时间，和抓取时间会差几分钟）。
    """
    try:
        with open(VER_FILE, encoding='utf-8') as fp:
            v = json.load(fp)
    except (IOError, OSError, ValueError):
        return None
    tag = (v.get('tag') or '').strip()
    date = at = None
    parts = tag.split('-')
    if len(parts) >= 3 and len(parts[1]) == 8 and parts[1].isdigit():
        d = parts[1]
        date = '%s-%s-%s' % (d[:4], d[4:6], d[6:])
        if len(parts[2]) >= 4 and parts[2][:4].isdigit():
            at = '%s:%s' % (parts[2][:2], parts[2][2:4])
    return {'tag': tag, 'date': date, 'at': at,
            'publishedAt': v.get('published_at'),
            'fetchedAt': v.get('fetched_at'),
            'count': v.get('lines_count'),
            'stops': v.get('stops_count')}


def reverse_cor(cor):
    """与 chaiche.normalize_corridor 一致的反向构造：里程镜像成递增。"""
    st = list(reversed(cor['stations']))
    known = [s.get('km') for s in st if s.get('km') is not None]
    if known:
        total = max(known)
        st = [dict(s, km=(None if s.get('km') is None else round(total - s['km'], 1)))
              for s in st]
    new = dict(cor)
    new['stations'] = st
    return new


def pack_trains(cor, stops_by_train):
    """车次经停 → [[站索引, 到(分|null), 发(分|null)], ...]（虚拟衔接点带第 4 项 1）

    走廊内的站用 0..n-1；走廊外的站（如普速车停的「昆山」）另建 ext 表，
    索引接在走廊站之后。这些站不参与判定，但径路否决要看，所以不能丢。
    """
    cmap = {s['name']: i for i, s in enumerate(cor['stations'])}
    n = len(cor['stations'])
    ext, ext_idx = [], {}

    def sidx(name):
        if name in cmap:
            return cmap[name]
        if name not in ext_idx:
            ext_idx[name] = n + len(ext)
            ext.append(name)
        return ext_idx[name]

    trains = {}
    for code, stops in stops_by_train.items():
        rows = []
        for s in stops:
            nm = s.get('station_name')
            if not nm:
                continue
            a = C.m(s.get('arrive_time'))
            d = C.m(s.get('start_time'))
            if a is None and d is None:
                continue
            if s.get('virtual'):
                rows.append([sidx(nm), a, d, 1])
            else:
                rows.append([sidx(nm), a, d])
        if rows:
            trains[code] = rows
    return trains, ext


def compute_hub_transfers(day, cors, payloads, max_km=25.0):
    """识别同一城市枢纽内、两站直线距离 ≤ max_km 且未被任何单条走廊覆盖的相邻经停对
    （如 西安北↔西安东、重庆北↔重庆西、厦门↔厦门北、上海↔上海虹桥、汉口↔武昌）。

    判断「同城枢纽」要求剥离方位/客站后缀后城市基名一致（或同属已知异名同城枢纽组），
    避免把未收录支线上相邻两个县镇（如 一面坡↔尚志）误标成同城枢纽衔接。
    """
    import csv
    import io
    import math
    import re
    import zipfile

    zpath = C.gtfs_pool_path()
    if not os.path.exists(zpath):
        return {}
    stop_ll = {}
    try:
        with zipfile.ZipFile(zpath) as zf:
            with zf.open('stops.txt') as fp:
                for r in csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')):
                    nm = (r.get('stop_name') or '').strip()
                    if nm and nm not in stop_ll:
                        try:
                            stop_ll[nm] = (float(r['stop_lat']), float(r['stop_lon']))
                        except (ValueError, KeyError):
                            pass
    except Exception:
        return {}

    _sfx = re.compile(r'(虹桥|白云|朝阳|丰台|松江|大兴|新塘|航空港|北城|天府|高新|新区|东|西|南|北)$')
    _hub_groups = [
        {'武汉', '武昌', '汉口', '武汉东'},
        {'北京', '北京西', '北京南', '北京北', '北京朝阳', '北京丰台', '清河'},
        {'广州', '广州南', '广州东', '广州北', '广州白云', '新塘', '广州新塘'},
    ]

    def _same_city(a, b):
        for g in _hub_groups:
            if a in g and b in g:
                return True
        ba = _sfx.sub('', a) if len(a) >= 3 else a
        bb = _sfx.sub('', b) if len(b) >= 3 else b
        return bool(ba and len(ba) >= 2 and ba == bb)

    cor_sets = [{s['name'] for s in c.get('stations') or []} for c in cors.values()]

    def _dist_km(a, b):
        la1, lo1 = a
        la2, lo2 = b
        r = 6371.0
        p1, p2 = math.radians(la1), math.radians(la2)
        dp = math.radians(la2 - la1)
        dl = math.radians(lo2 - lo1)
        h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return 2 * r * math.asin(min(1.0, math.sqrt(h)))

    seen_pairs = set()
    for p in payloads.values():
        for sl in (p.get('stops') or {}).values():
            for i in range(len(sl) - 1):
                a = sl[i].get('station_name')
                b = sl[i + 1].get('station_name')
                if not a or not b or a == b:
                    continue
                pk = (a, b) if a < b else (b, a)
                seen_pairs.add(pk)

    out = {}
    for a, b in sorted(seen_pairs):
        if not _same_city(a, b):
            continue
        if any(a in s and b in s for s in cor_sets):
            continue
        lla, llb = stop_ll.get(a), stop_ll.get(b)
        if not lla or not llb:
            continue
        dk = _dist_km(lla, llb)
        if 0 < dk <= max_km:
            out[a + '|' + b] = max(1, int(round(dk)))
    return out


def pack_prof(prof):
    if not prof:
        return None
    return {'u': [round(v, 3) for v in prof['u']],
            'c': round(prof['c'], 3),
            'cum': [round(v, 3) for v in prof['cum']],
            'residMed': round(prof.get('resid_med') or 0, 2),
            'residP90': round(prof.get('resid_p90') or 0, 2),
            'degenerate': prof.get('degenerate', 0)}


def miss_index(day, codes, verbose=True):
    """把「查不到这趟车」拆成能说清原因的几类。

    网页只收**基准日开行**的车次，日历外的一律搜不到。可「搜不到」有三种
    完全不同的原因，页面原来只有一句「没找到」，用户没法分辨：

      · 这天不开（D2701 只在周六日一开，基准日周四 → 查不到）
      · 只在某条走廊擦过 1 站（跨线车，没有可判断的区间）
      · 车次号根本不存在（抄错 / 记错）

    这里从 GTFS 全量里算两份索引，跟基准日无关：
      off —— 在已收录走廊内 ≥2 站、但基准日不开的车次（本该能查，只是这天歇）
              附「最近开行日」和「起讫站—走廊」，让人知道该换哪天来看
      has —— 全网有、本页未收录的车次号（擦边或走廊外），用来把
              「线路没收录」和「没这趟车」分开

    数据量：off 约 760 条、has 约 3,400 个车次号，合计 60 KB 上下。
    """
    import csv
    import io
    import zipfile

    path = C.gtfs_pool_path()
    if not os.path.exists(path):
        return None

    # 同一份 GTFS 包 + 同一天 + 同一收录集合，结果不变；活跃并集后已收录车次
    # 会多于单日，故缓存键带上收录规模（避免命中旧的单日缓存）。
    cache_p = os.path.join(C.DIR_DATA, 'miss_%s_%d.json' % (day, len(codes)))
    try:
        if (os.path.exists(cache_p)
                and os.path.getmtime(cache_p) > os.path.getmtime(path)):
            with open(cache_p, encoding='utf-8') as fp:
                return json.load(fp)
    except Exception:
        pass

    ymd = day.replace('-', '')

    # 站名 → 所属走廊（可能多条，取车站数最多的那条做代表）
    cors = {}
    for fn in sorted(os.listdir(C.DIR_COR)):
        if not fn.endswith('.json'):
            continue
        with open(os.path.join(C.DIR_COR, fn), encoding='utf-8') as fp:
            cor = json.load(fp)
        cor['_key'] = fn[:-5]
        cors[cor['_key']] = cor
    st_cor = {}
    for k, cor in cors.items():
        for s in cor.get('stations') or []:
            st_cor.setdefault(s['name'], []).append(k)

    zf = zipfile.ZipFile(path)

    def rows(fn):
        with zf.open(fn) as fp:
            yield from csv.DictReader(
                io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))

    stop_name = {r['stop_id']: r['stop_name'] for r in rows('stops.txt')}
    meta = {}
    for r in rows('trips.txt'):
        meta[r['trip_id']] = (r['service_id'],
                              (r['trip_short_name'] or '').strip(),
                              (r['trip_headsign'] or '').strip())

    svc_dates = {}
    for r in rows('calendar_dates.txt'):
        if r.get('exception_type') == '1':
            svc_dates.setdefault(r['service_id'], set()).add(r['date'])

    # 每趟车在收录走廊内的站数 + 首末站（只留有用的部分，别把全网经停存下来）
    per = {}
    for r in rows('stop_times.txt'):
        tid = r['trip_id']
        if tid not in meta:
            continue
        nm = stop_name.get(r['stop_id'])
        rec = per.get(tid)
        if rec is None:
            rec = per[tid] = {'n': 0, 'first': nm, 'last': nm, 'cors': {}}
        rec['last'] = nm
        hit = st_cor.get(nm)
        if hit:
            rec['n'] += 1
            for k in hit:
                rec['cors'][k] = rec['cors'].get(k, 0) + 1

    # 按车次号聚合：同号多交路时，取走廊内站数最多的那条做代表
    code_svcs = {}
    for tid, (svc, code, _h) in meta.items():
        if code:
            code_svcs.setdefault(code, set()).add(svc)

    best = {}
    for tid, rec in per.items():
        svc, code, head = meta[tid]
        if not code or rec['n'] < 2:
            continue
        old = best.get(code)
        if old is None or rec['n'] > old['n']:
            best[code] = {'n': rec['n'], 'cors': rec['cors'],
                          'a': rec['first'], 'b': rec['last']}

    # 该车次号所有交路的开行日并集（按车次缓存，避免重复求并集）
    day_of_code = {}

    def days_of(code):
        ds = day_of_code.get(code)
        if ds is None:
            ds = set()
            for svc in code_svcs.get(code) or ():
                ds |= svc_dates.get(svc, set())
            day_of_code[code] = ds
        return ds

    later = sorted({d for ds in svc_dates.values() for d in ds if d > ymd})

    def upcoming(ds):
        return [d[4:6] + '-' + d[6:] for d in later if d in ds][:3]

    off, has = {}, []
    known_set = set(codes)
    for code, rec in best.items():
        if code in known_set:
            continue          # 活跃图定并集已收录（含窗口内/副包补入车次），不列为不开行
        k = max(rec['cors'], key=lambda x: rec['cors'][x])
        cor = cors[k]
        if not C.kind_ok(cor, code):
            continue          # 车种和走廊对不上，本来也不会收
        ds = days_of(code)
        if ymd in ds:
            continue          # 基准日开行，正常收录
        off[code] = [upcoming(ds), rec['a'], rec['b'], cor.get('name'), k]

    all_codes = {v[1] for v in meta.values() if v[1]}
    for c in sorted(all_codes - known_set):
        has.append(c)

    # 压缩：off 里的车次号也要进 has（前端先查 off 再查 has，顺序固定）
    out = {'day': day, 'n': len(all_codes), 'off': off, 'has': ','.join(has)}
    try:
        with open(cache_p, 'w', encoding='utf-8') as fp:
            json.dump(out, fp, ensure_ascii=False)
    except Exception:
        pass
    if verbose:
        print('  查不到索引：日历外可查车次 %d 个、全网未收录 %d 个（共 %.0f KB）'
              % (len(off), len(has), len(json.dumps(out, ensure_ascii=False).encode('utf-8')) / 1024.0))
    return out


def main():
    day = None
    for a in sys.argv[1:]:
        if not a.startswith('-'):
            day = a
    if day is None:
        cands = sorted(os.listdir(C.DIR_CACHE)) if os.path.isdir(C.DIR_CACHE) else []
        if not cands:
            print('cache/ 下没有快照，先跑 warm')
            return 2
        day = cands[-1]

    print('快照日期 %s' % day)
    # 车次池体量占九成以上，且只在查某个车次时才需要。所以拆开：
    #   data/rail.js        索引：站表、剖面、车次→走廊对照（几十 KB）
    #   data/pool_<key>.js  各走廊的车次经停（按需加载）
    out = {'builtAt': day, 'corridors': {}, 'codes': {},
           # 车次池分文件之后，索引和池必须同一次构建才不会串。
           # 每次构建换一个 buildId，前端拼在池的 URL 上破缓存。
           'buildId': str(int(time.time()))}

    # ── C2-B-GEO 径路证据的新鲜度（2026-11-24）────────────────────────
    # 双端（chaiche.py route_excluded / engine.js routePairs）都要求
    # `evidence.meta.data_day == 池日期`，不等就静默不过滤。
    # 这个条件原本没有任何地方检查：证据停在 2026-10-27、池跑到 11-23，
    # 整块几何否决逻辑失效近四周而链路全绿（评审 #7）。
    # 这里把证据日写进数据包，让「过滤到底生效没有」变成可观测字段；
    # 是否放行由 verify_site.js 卡（过期直接判失败），构建本身不中止，
    # 否则只是把问题变成构建崩掉。
    ev_path = os.path.join(BASE, 'data', 'route_evidence.json')
    ev_day, ev_fresh = None, False
    if os.path.exists(ev_path):
        try:
            ev = json.load(open(ev_path, encoding='utf-8'))
            ev_day = (ev.get('meta') or {}).get('data_day')
            ev_fresh = (ev_day == day)
        except Exception as e:
            print('[警告] route_evidence.json 读不出来：%s' % e)
    out['evidenceDay'] = ev_day
    out['evidenceFresh'] = ev_fresh
    if not os.path.exists(ev_path):
        print('[警告] 缺 data/route_evidence.json：径路核验（C2-B-GEO）不生效')
    elif not ev_fresh:
        print('[警告] 径路证据过期：data_day=%s 而池日期=%s —— C2-B-GEO 过滤**当前不生效**，'
              '先跑 tools/build_route_evidence.py --day %s' % (ev_day, day, day))
    pools = {}
    exceptions = cutover_exceptions()

    # 几何证据覆盖：多少趟车在车次包里没有 shape_id。
    # 这是数据源的硬限制（实测 32%），口径是「接受但标出来」——
    # 页面上对这类车次单独打「未做线形核验」，不能让人把「没验过」当成「验过没问题」。
    geo_path = os.path.join(BASE, 'data', 'geo_stats.json')
    if os.path.exists(geo_path):
        try:
            g = json.load(open(geo_path, encoding='utf-8'))
            g_day = g.get('dataDate')
            if g_day and g_day != day:
                print('[警告] geo_stats.json 过期：dataDate=%s 而池日期=%s —— 先跑 python tools/geo_stats.py --date %s'
                      % (g_day, day, day))
            out['geo'] = {
                'trains': g.get('trains'), 'noShape': g.get('noShape'),
                'pct': g.get('pct'), 'note': g.get('note'),
                'dataDate': g_day,
            }
            out['noShape'] = {c: 1 for c in (g.get('noShapeCodes') or [])}
            print('几何核验覆盖 %d/%d（缺 %s%%）'
                  % (g.get('withShape') or 0, g.get('trains') or 0, g.get('pct')))
        except Exception as e:
            print('  geo_stats.json 读取失败：%s' % e)
    else:
        print('  data/geo_stats.json 不存在，页面不标几何核验覆盖（python tools/geo_stats.py 生成）')

    # 新旧车次改号对照表（2026 第一批改号，供前端搜旧号自动跳转/提示新号）
    alias_map = C.load_renumber_map()
    if alias_map:
        out['alias'] = alias_map
        print('新旧车次对照表 %d 条' % len(alias_map))

    lines = read_lines_version()
    if lines:
        out['lines'] = lines
        print('线路数据 %s（%s %s UTC）' % (lines['tag'], lines['date'], lines['at'] or ''))
    else:
        print('  data/gtfs/version.json 不存在，页面不显示线路数据版本')

    # C-24：把 759 条官方线的站表下发（约 87 KB），网页端据此判断
    # 「两车在该站的出站方向是否属于不同线路」。
    out['lineSta'] = C.line_station_lists()

    # 站名 → 默认走廊（车站视角打开时先看哪条线）。
    # 以前由引擎「取第一条非 supplement」猜，插入顺序一变默认线路就变：
    # 蚌埠南的真实干线是京沪高铁（801 趟），按顺序猜只会给到 5 站的合福蚌埠段
    # （36 趟），比补充走廊（51 趟）还少。这里改成按「该站经停趟数」一次算准，
    # 前端只查表，不再运行时猜。
    sta_stops = {}
    all_sched = {}
    all_cors = {}
    all_payloads = {}
    active_window = None

    for fn in sorted(os.listdir(C.DIR_COR)):
        if not fn.endswith('.json'):
            continue
        key = fn[:-5]
        with open(os.path.join(C.DIR_COR, fn), encoding='utf-8') as fp:
            cor = json.load(fp)
        cor['_key'] = key

        payload = C.load_cache(key, day)
        if not payload:
            print('  跳过 %s：没有 %s 的快照' % (key, day))
            continue

        all_cors[key] = cor
        all_payloads[key] = payload
        if active_window is None and payload.get('window'):
            active_window = payload.get('window')
        for _sc_code, _sc_v in (payload.get('sched') or {}).items():
            if _sc_code not in all_sched:
                _t = 'e' if _sc_v.get('tag') == 'extra' else 'w'
                all_sched[_sc_code] = [_t, _sc_v.get('days') or 0, _sc_v.get('next')]

        stops = payload['stops']
        print('  %s %s：%d 趟车' % (key, cor['name'], len(stops)))

        rev = reverse_cor(cor)
        # 剖面按「速度档次」分档拟合：H（动车）/ Z / T / K / P（其余普速）
        # 各自一套，外加 PW（Z+T+K+P 合并）当细档样本不足时的兜底。
        # 前端按目标车自己的旅行速度选档，所以每组都要带上它的速度中位数。
        # 混在一起为什么不行：京广普速全池残差 20.2 分，Z 档 2.7、T 档 6.3、K 档 9.0。
        prof_by_kind = {}
        # 2026-11-06 裁决 A：分档按实测 pace（F/M/S），不再按车次首字母。
        # 前端 kindOf 改为查 codeGroup 表，保证 Python / JS 用同一份分档（V6 对拍）。
        fine, wide = C.kind_buckets(stops, cor)
        code_group = {}
        for g, sub in fine.items():
            for c in sub:
                code_group[c] = g
        groups = [(g, sub) for g, sub in fine.items() if len(sub) >= 5]
        if len(wide) >= 5:
            groups.append(('PW', wide))
        for g, sub in groups:
            # C-19/C-20：借道并行线的车不参与本线剖面（分档口径不变，只换样本）
            # 参考速度必须按整池算，否则会污染 corridor_ref_pace 的缓存
            sub_on, n_off = C.online_train(cor, stops, sub)
            if n_off:
                print('    %s 组拟合样本剔除 %d 趟不跑本线的车（%d → %d）'
                      % (g, n_off, len(sub), len(sub_on)))
            pf = C.fit_profile(cor, sub_on, verbose=False)
            pr = C.fit_profile(rev, sub_on, verbose=False)
            if not pf or not pr:
                continue
            prof_by_kind[g] = {
                'fwd': pack_prof(pf),
                'rev': pack_prof(pr),
                'pace': C.kind_pace(cor, sub),
            }
        if not prof_by_kind:
            stops_on, _n_off = C.online_train(cor, stops)
            prof_by_kind['*'] = {
                'fwd': pack_prof(C.fit_profile(cor, stops_on, verbose=False)),
                'rev': pack_prof(C.fit_profile(rev, stops_on, verbose=False)),
                'pace': C.kind_pace(cor, stops),
            }

        # C-6：走廊级容差 = 全池剖面残差 P90（clamp 1–9），正反各一份。
        # 必须与 chaiche.corridor_tol() 用同一份输入（全池、不分档），
        # 否则 Python 与网页会拿到不同的 tol，同一事件一端记一端不记。
        # 容差、参考速度、剖面质量一律**复用 chaiche 里的同一份实现**，
        # 不在这里重写一遍——重写就是给两端埋漂移（tol 差 1 分就够让事件一端有一端无）。
        cor['_pool_day'] = day
        tol_all = C.corridor_tol(cor, stops)
        tol_fwd = tol_rev = tol_all
        ref_pace = C.corridor_ref_pace(cor, stops)
        if ref_pace is not None:
            ref_pace = round(ref_pace, 1)
        _p90 = C.corridor_p90(cor, stops)

        trains, ext = pack_trains(cor, stops)
        # 该站经停趟数（跳过虚拟衔接点），用于定默认线路。
        _sts = cor['stations']
        for _rows in trains.values():
            for _r in _rows:
                if len(_r) > 3 and _r[3]:
                    continue
                if _r[0] < len(_sts):
                    _nm = _sts[_r[0]]['name']
                    _sk = (_nm, key)
                    sta_stops[_sk] = sta_stops.get(_sk, 0) + 1
        out['corridors'][key] = {
            'key': key,
            'name': cor['name'],
            'tolFwd': tol_fwd,
            'tolRev': tol_rev,
            'tol': tol_all,
            'refPace': ref_pace,
            'lineExtra': sorted(C.corridor_line_extra(cor)),
            'profP90': round(_p90, 1) if _p90 is not None else None,
            # 切换期例外走廊强制低置信（C-12 待定），与剖面残差导致的低置信并列
            'lowConf': bool((_p90 is not None and _p90 > C.LOW_CONF_P90)
                            or key in exceptions),
            'cutoverException': key in exceptions,
            'source': cor.get('source'),
            # 补充走廊（为跨线盲区手工拼的，如 合蚌直通）：只用来补车次页的断段，
            # 不当车站页的默认线路——它站少车少，抢了默认会把合肥南从 200 趟缩到 65 趟。
            'supplement': bool(cor.get('supplement')),
            # 枢纽联络段（2–4 站的短联络线，如 沟海线、宁铜联络线）。
            # 验收口径写明「只给站归属、不产生任何越行结论」（verify_corridor.py:81-85），
            # 但判定层此前零引用，这 8 条照样出事件，与验收结论自相矛盾（评审 #8）。
            # 现在判定层按 hub_link 清零四容器；这里把标记下发，页面据此说明「为什么没有结论」。
            'hubLink': bool(cor.get('hub_link')),
            'kmNote': cor.get('km_note'),
            # 2026-11-06 解耦：vmax 是 C-19 判线用的旅行速度上限（P95 校准值），
            # vmaxSeg 是剖面/锚点筛样本用的区间均速上限（保留原值）。
            # JS 的 segSpeedLimit() 读后者，linePaceOk() 读前者，必须同源打包。
            'vmax': cor.get('vmax'),
            'vmaxSeg': C.segment_speed_limit(cor),
            'kinds': cor.get('kinds'),
            'stations': [{'name': s['name'], 'code': s['code'],
                          'km': s.get('km')} for s in cor['stations']],
            'junctions': cor.get('junctions') or {},
            'extraProbes': cor.get('extra_probes') or [],
            'profByKind': prof_by_kind,
            'codeGroup': code_group,
        }
        if cor.get('bypass_rules'):
            out['corridors'][key]['bypassRules'] = cor['bypass_rules']
        pools[key] = {'trains': trains, 'ext': ext}
        out['codes'][key] = ','.join(sorted(trains))
        stat = ' '.join('%s:%s/%s' % (g, (v['fwd'] or {}).get('residMed'),
                                      (v['rev'] or {}).get('residMed'))
                        for g, v in sorted(prof_by_kind.items()))
        print('     剖面残差（车种:正/反）%s 分' % stat)

    # 汇总默认线路：非补充走廊优先；同类里取「该站经停趟数」最多的那条。
    # 趟数相同按走廊 key 排，保证同一份数据每次构建结果一致。
    _by_sta = {}
    for (_nm, _k), _n in sta_stops.items():
        _by_sta.setdefault(_nm, []).append((_k, _n))
    station_default, n_sup_default = {}, 0
    for _nm, _lst in _by_sta.items():
        _main = [x for x in _lst if not out['corridors'][x[0]].get('supplement')]
        _pick = _main or _lst
        _pick.sort(key=lambda x: (-x[1], x[0]))
        station_default[_nm] = _pick[0][0]
        if not _main:
            n_sup_default += 1
    out['stationDefault'] = station_default
    # 车站视角的默认线路：多走廊枢纽 131 个，其中极少数只有补充走廊可选（有则如实记）
    print('车站默认线路 %d 个（其中 %d 个只能落在补充走廊）'
          % (len(station_default), n_sup_default))

    if active_window:
        out['window'] = active_window
    if all_sched:
        out['sched'] = all_sched
        print('非基准日活跃/并集车次标注 %d 趟' % len(all_sched))

    hub_xfers = compute_hub_transfers(day, all_cors, all_payloads)
    if hub_xfers:
        out['hubTransfers'] = hub_xfers
        print('同城枢纽联络站对 %d 组（≤22 km）' % len(hub_xfers))

    os.makedirs(OUT_DIR, exist_ok=True)

    # 「查不到」的解释索引：基准日不开的车次（周末车、临客）和全网未收录的车次号。
    # 页面靠它把一句「没找到」说成「这趟车周四不开，最近 11-07」。
    _known = set()
    for _v in out['codes'].values():
        _known.update(x for x in _v.split(',') if x)
    try:
        _mi = miss_index(day, _known)
        if _mi:
            out['miss'] = _mi
    except Exception as _e:
        print('  查不到索引生成失败（不影响主数据）：%s' % _e)

    # 站名 → 所属官方线路。前端拿它把一句干巴巴的「未预置」说成
    # 「这段在武九客专线上」，用户才知道缺的是哪条。
    #
    # 存**全部**站名而不是只存未收录的：「南昌西」这类站虽然已在沪昆高铁里
    # 收录，但在 G2281 走的那一段仍然算「未预置」，只存未收录站会让它投不出票。
    # 490 条线、约 5000 个站名，每个平均 1.3 条线，rails.js 大约多 150 KB。
    try:
        _lj = json.load(open(os.path.join(C.DIR_DATA, 'gtfs', 'lines.json'),
                             encoding='utf-8'))
    except Exception:
        _lj = {}
    if _lj:
        st_lines = {}
        for _ln, _rows in _lj.items():
            if len(_rows) < 3:
                continue
            for _r in _rows:
                _nm = _r[1]
                if not _nm:
                    continue
                st_lines.setdefault(_nm, [])
                if _ln not in st_lines[_nm]:
                    st_lines[_nm].append(_ln)
        if st_lines:
            out['stLines'] = st_lines
            print('站名到官方线路的映射 %d 个站' % len(st_lines))

    head = ('// 自动生成，勿手改。来源：12306 图定快照 %s\n'
            '// 站表与里程来自 chinese-railway-gtfs；判定逻辑在 engine.js 里。\n' % day)

    # N-2：不再「先删全部再重写」——那会一次删 70+ 个文件，撞环境批量删除阈值，
    # 首跑失败并让 site/data 只剩一半。改为**只删本次不产出的过期池**，
    # 且在全部写完之后才删，写到一半失败也不会丢包。
    stale = []
    for f in os.listdir(OUT_DIR):
        if f.startswith('pool_') and f.endswith('.js'):
            k = f[5:-3]
            if k not in pools:
                stale.append(os.path.join(OUT_DIR, f))

    total = 0
    for key, pool in sorted(pools.items()):
        js = (head + "window.RAIL_POOLS = window.RAIL_POOLS || {};\n"
              "window.RAIL_POOLS['%s'] = %s;\n"
              % (key, json.dumps(pool, ensure_ascii=False, separators=(',', ':'))))
        fp = os.path.join(OUT_DIR, 'pool_%s.js' % key)
        with open(fp, 'w', encoding='utf-8') as fh:
            fh.write(js)
        kb = len(js.encode('utf-8')) / 1024.0
        total += kb
        print('   pool %-14s %5.0f KB' % (key, kb))

    js = (head + 'window.RAIL_DATA = %s;\n'
          % json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    p = os.path.join(OUT_DIR, 'rail.js')
    with open(p, 'w', encoding='utf-8') as fp:
        fp.write(js)
    # 全部写完后才清理过期池（N-2），失败也不会留下半套数据
    for fp0 in stale:
        try:
            os.remove(fp0)
        except OSError as e:
            print('  过期池清理失败 %s: %s' % (fp0, e))
    if stale:
        print('  已清理过期池 %d 个' % len(stale))
    print('已写入 %s（索引 %.0f KB）＋ %d 个车次池（合计 %.0f KB）'
          % (p, len(js.encode('utf-8')) / 1024.0, len(pools), total))
    # 榜单是拿 rail.js + 各池现算的，数据一换就过期。忘了重跑的话，
    # 页面会继续显示上一版排行榜，而且看不出来。
    print('提示：榜单数据已过期，记得跑一次 `node build_rank.js` 重新生成'
          ' site/data/rank.js')
    return 0


if __name__ == '__main__':
    sys.exit(main())
