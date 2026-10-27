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
    """车次经停 → [[站索引, 到(分|null), 发(分|null)], ...]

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
            rows.append([sidx(nm), a, d])
        if rows:
            trains[code] = rows
    return trains, ext


def pack_prof(prof):
    if not prof:
        return None
    return {'u': [round(v, 3) for v in prof['u']],
            'c': round(prof['c'], 3),
            'cum': [round(v, 3) for v in prof['cum']],
            'residMed': round(prof.get('resid_med') or 0, 2),
            'degenerate': prof.get('degenerate', 0)}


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
    pools = {}

    lines = read_lines_version()
    if lines:
        out['lines'] = lines
        print('线路数据 %s（%s %s UTC）' % (lines['tag'], lines['date'], lines['at'] or ''))
    else:
        print('  data/gtfs/version.json 不存在，页面不显示线路数据版本')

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

        stops = payload['stops']
        print('  %s %s：%d 趟车' % (key, cor['name'], len(stops)))

        rev = reverse_cor(cor)
        # 剖面按「速度档次」分档拟合：H（动车）/ Z / T / K / P（其余普速）
        # 各自一套，外加 PW（Z+T+K+P 合并）当细档样本不足时的兜底。
        # 前端按目标车自己的旅行速度选档，所以每组都要带上它的速度中位数。
        # 混在一起为什么不行：京广普速全池残差 20.2 分，Z 档 2.7、T 档 6.3、K 档 9.0。
        prof_by_kind = {}
        fine, wide = C.kind_buckets(stops)
        groups = [(g, sub) for g, sub in fine.items() if len(sub) >= 5]
        if len(wide) >= 5:
            groups.append(('PW', wide))
        for g, sub in groups:
            pf = C.fit_profile(cor, sub, verbose=False)
            pr = C.fit_profile(rev, sub, verbose=False)
            if not pf or not pr:
                continue
            prof_by_kind[g] = {
                'fwd': pack_prof(pf),
                'rev': pack_prof(pr),
                'pace': C.kind_pace(cor, sub),
            }
        if not prof_by_kind:
            prof_by_kind['*'] = {
                'fwd': pack_prof(C.fit_profile(cor, stops, verbose=False)),
                'rev': pack_prof(C.fit_profile(rev, stops, verbose=False)),
                'pace': C.kind_pace(cor, stops),
            }

        trains, ext = pack_trains(cor, stops)
        out['corridors'][key] = {
            'key': key,
            'name': cor['name'],
            'source': cor.get('source'),
            'kmNote': cor.get('km_note'),
            'vmax': cor.get('vmax'),
            'stations': [{'name': s['name'], 'code': s['code'],
                          'km': s.get('km')} for s in cor['stations']],
            'junctions': cor.get('junctions') or {},
            'extraProbes': cor.get('extra_probes') or [],
            'profByKind': prof_by_kind,
        }
        pools[key] = {'trains': trains, 'ext': ext}
        out['codes'][key] = ','.join(sorted(trains))
        stat = ' '.join('%s:%s/%s' % (g, (v['fwd'] or {}).get('residMed'),
                                      (v['rev'] or {}).get('residMed'))
                        for g, v in sorted(prof_by_kind.items()))
        print('     剖面残差（车种:正/反）%s 分' % stat)

    os.makedirs(OUT_DIR, exist_ok=True)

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

    for f in os.listdir(OUT_DIR):
        if f.startswith('pool_') and f.endswith('.js'):
            os.remove(os.path.join(OUT_DIR, f))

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
    print('已写入 %s（索引 %.0f KB）＋ %d 个车次池（合计 %.0f KB）'
          % (p, len(js.encode('utf-8')) / 1024.0, len(pools), total))
    # 榜单是拿 rail.js + 各池现算的，数据一换就过期。忘了重跑的话，
    # 页面会继续显示上一版排行榜，而且看不出来。
    print('提示：榜单数据已过期，记得跑一次 `node build_rank.js` 重新生成'
          ' site/data/rank.js')
    return 0


if __name__ == '__main__':
    sys.exit(main())
