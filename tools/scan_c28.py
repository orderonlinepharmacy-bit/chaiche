# -*- coding: utf-8 -*-
"""C-28 全量核算：低置信走廊里「负余量纯通过式确认 B」的规模（只读）

背景：第三方评审建议给 C-28 加 `profP90 > 5` 门禁（低置信走廊的负余量事件降待定）。
本工具只负责量影响面，不改任何数据、不改判定：

    1. 每条走廊按 K 档剖面算 profP90（与 build_site 同一个实现 C.corridor_p90）
    2. 遍历池里**全部**车次跑 _analyze_on，只统计 hits（每个事件恰好出现在通过方的 hits 里，
       按 hits 计数即事件数，不重复）
    3. 分四类计数：
         allB        确认 B（含 A）
         negB        margin<0 且 无 flip_proof、无 forced 的确认 B —— C-28 要动的总体
         negB_low    其中落在 profP90 > 5 走廊的（门禁真正会降待定的条数）
         flip_low    低置信走廊里靠 flip_proof 提到 B 的（C-26 已补 dw_w>=5）

用法：
    python tools/scan_c28.py --date 2026-11-23 --jobs 6 --only-lowconf
    python tools/scan_c28.py --set jinghu,hukun_pu        # 指定走廊
    python tools/scan_c28.py --out-json tmp/c28_scan.json

注意（踩过的坑）：
  · corridors/*.json 里**没有** profP90/lowConf，那是 build_site 派生字段，
    只存在于 site/data/rail.js。所以这里必须现算，不能 cor.get('profP90')。
  · corridor_p90 内部有 (走廊, 池日期) 缓存，key 依赖 cor['_key'] 与 cor['_pool_day']，
    必须像 build_site 那样先设好，否则缓存键错、拿别人的 P90。
  · 不要用「只跑有 >=5 分长停的车」做加速：纯通过方可能全程不停 ≥5 分，
    那样会漏掉它当通过方的事件（第一版抽样就是这么少算的）。
"""
import os
import sys
import json
import argparse
import collections

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import chaiche as C  # noqa: E402

LOW_P90 = 5.0


def pool_path(day, key):
    return os.path.join(BASE, 'cache', day, key + '.json')


def scan_one(args):
    """单走廊：返回计数与元信息。在子进程里跑。"""
    key, day = args
    cor = C.load_corridors()[key]
    cor['_key'] = key
    cor['_pool_day'] = day
    path = pool_path(day, key)
    if not os.path.exists(path):
        return {'key': key, 'error': 'no cache'}
    with open(path, encoding='utf-8') as fp:
        pool = json.load(fp)
    # corridor_p90 / kind_buckets 吃的是「车次号 → 经停」的字典，
    # _analyze_on 吃的是整个 payload（里面还有 pool_size 等），两者别搞混。
    p90 = C.corridor_p90(cor, pool['stops'])
    low = bool(p90 is not None and p90 > LOW_P90)

    c = collections.Counter()
    codes = sorted(pool['stops'])
    for code in codes:
        try:
            r = C._analyze_on(code, cor, pool, pool['stops'][code], verbose=False)
        except Exception:
            c['fail'] += 1
            continue
        if not r:
            continue
        for x in (r.get('hits') or []):
            if x.get('grade') not in ('A', 'B'):
                continue
            c['allB'] += 1
            if x.get('grade') == 'A':
                c['allA'] += 1
            tags = x.get('tags') or []
            mg = x.get('margin')
            if 'flip_proof' in tags:
                c['flip'] += 1
                continue
            if 'forced' in tags:
                c['forced'] += 1
                continue
            if mg is not None and mg < 0:
                c['negB'] += 1
                if low:
                    c['negB_low'] += 1
    return {'key': key, 'p90': p90, 'low': low,
            'n_train': len(codes), 'n': dict(c)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--set', default=None, help='逗号分隔的走廊 key')
    ap.add_argument('--only-lowconf', action='store_true', help='只扫 profP90>5 的走廊')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--out-json', default=None)
    a = ap.parse_args()

    cors = C.load_corridors()
    day = a.date
    if day is None:
        cands = sorted(os.listdir(os.path.join(BASE, 'cache')))
        day = cands[-1]

    if a.set:
        keys = [k.strip() for k in a.set.split(',') if k.strip()]
    else:
        keys = sorted(cors)

    if a.only_lowconf:
        # profP90 只在 build_site 里算，这里从站点数据读（现成的、同一次拟合的产物）
        keys = [k for k in keys if _prof_p90_from_site(k) and _prof_p90_from_site(k) > LOW_P90]

    print('=== C-28 核算 池 %s / %d 条走廊 / %d 进程 ===' % (day, len(keys), a.jobs))
    work = [(k, day) for k in keys]
    rows = []
    if a.jobs > 1:
        import multiprocessing as mp
        with mp.Pool(a.jobs) as p:
            for r in p.imap_unordered(scan_one, work):
                rows.append(r)
                _say(r)
    else:
        for w in work:
            r = scan_one(w)
            rows.append(r)
            _say(r)

    rows.sort(key=lambda r: r['key'])
    tot = collections.Counter()
    for r in rows:
        if r.get('error'):
            continue
        for k, v in r['n'].items():
            tot[k] += v
    print('-' * 78)
    print('确认 B 合计 %d（其中 A %d）' % (tot['allB'], tot['allA']))
    print('负余量无补证的确认 B：%d，其中低置信走廊 %d（%.1f%%）'
          % (tot['negB'], tot['negB_low'],
             100.0 * tot['negB_low'] / tot['negB'] if tot['negB'] else 0.0))
    print('低置信走廊内 flip_proof 提 B：%d' % tot['flip'])
    if tot['fail']:
        print('分析失败车次：%d' % tot['fail'])

    if a.out_json:
        d = os.path.dirname(os.path.abspath(a.out_json))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out_json, 'w', encoding='utf-8') as fp:
            json.dump({'date': day, 'low_p90': LOW_P90, 'total': dict(tot),
                       'rows': rows}, fp, ensure_ascii=False, indent=1)
        print('已写入 %s' % a.out_json)
    return 0


def _say(r):
    if r.get('error'):
        print('%-18s %s' % (r['key'], r['error']))
        return
    n = r['n']
    print('%-18s p90=%-6s %s 车 %-4d B=%-5d 负余量B=%-5d flip=%-4d'
          % (r['key'],
             ('%.1f' % r['p90']) if r['p90'] is not None else '-',
             '低置信' if r['low'] else '      ',
             r['n_train'], n.get('allB', 0), n.get('negB', 0), n.get('flip', 0)))
    sys.stdout.flush()


_P90_CACHE_SITE = None


def _prof_p90_from_site(key):
    """从 site/data/rail.js 读 profP90（build_site 的产物，与站点同源）。"""
    global _P90_CACHE_SITE
    if _P90_CACHE_SITE is None:
        _P90_CACHE_SITE = {}
        p = os.path.join(BASE, 'site', 'data', 'rail.js')
        if os.path.exists(p):
            s = open(p, encoding='utf-8').read()
            d = json.loads(s[s.index('{'):s.rindex('}') + 1])
            for k, v in (d.get('corridors') or {}).items():
                _P90_CACHE_SITE[k] = v.get('profP90')
    return _P90_CACHE_SITE.get(key)


if __name__ == '__main__':
    sys.exit(main())
