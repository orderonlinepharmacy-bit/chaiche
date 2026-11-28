#!/usr/bin/env python
"""统计「几何证据缺失」的比例：池内有多少趟车没有 GTFS 线形（shape_id）。

为什么要有这个文件
------------------
C-23（通过方借道）与几何核验都依赖 `shape_id`。但车次包里约三分之一的车次
`shape_id` 是空的（2026-10-30 实测 2,585/8,056 = 32%），这些车**整条几何链路都测不了**，
只能靠站序 + 速度判据。这是数据源的硬限制，不是算法缺陷，所以口径是：
**接受它，但在页面上明确标出来**，不能让人把「没验过」当成「验过没问题」。

输出 `data/geo_stats.json`，由 build_site.py 读进 rail.js 的 `geo` 字段。

用法：
    python tools/geo_stats.py
    python tools/geo_stats.py --date 2026-11-05
"""
import argparse
import csv
import io
import json
import os
import sys
import zipfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

ZIP = os.path.join(BASE, 'data', 'gtfs', 'output_gtfs.zip')
OUT = os.path.join(BASE, 'data', 'geo_stats.json')


def shapes_by_code(zip_path):
    """车次号 → 是否有 shape_id（任一 trip 有就算有）。"""
    have = {}
    with zipfile.ZipFile(zip_path) as zf:
        with zf.open('trips.txt') as fp:
            rd = csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))
            for r in rd:
                code = (r.get('trip_short_name') or '').strip()
                if not code:
                    continue
                sid = (r.get('shape_id') or '').strip()
                have[code] = have.get(code, False) or bool(sid)
    return have


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='池日期（默认缓存里最新的）')
    ap.add_argument('--zip', default=ZIP)
    ap.add_argument('--extra-gtfs', default=None, help='可选副包（并入其中有线形的车次）')
    args = ap.parse_args()

    cache_dir = os.path.join(BASE, 'cache')
    day = args.date
    if not day:
        days = sorted(d for d in os.listdir(cache_dir)
                      if os.path.isdir(os.path.join(cache_dir, d)))
        day = days[-1] if days else None
    if not day:
        print('没有缓存快照')
        return 2

    have = shapes_by_code(args.zip)
    if args.extra_gtfs and os.path.exists(args.extra_gtfs):
        for c, ok in shapes_by_code(args.extra_gtfs).items():
            if ok and not have.get(c):
                have[c] = True
    per_cor = {}
    all_codes = set()
    for fn in sorted(os.listdir(os.path.join(cache_dir, day))):
        if not fn.endswith('.json'):
            continue
        key = fn[:-5]
        try:
            d = json.load(open(os.path.join(cache_dir, day, fn), encoding='utf-8'))
        except Exception:
            continue
        codes = list((d.get('stops') or {}).keys())
        all_codes |= set(codes)
        no_shape = [c for c in codes if not have.get(c)]
        per_cor[key] = {
            'pool': len(codes),
            'noShape': len(no_shape),
            'pct': round(100.0 * len(no_shape) / len(codes), 1) if codes else 0.0,
            'samples': sorted(no_shape)[:5],
        }

    no_shape_all = [c for c in all_codes if not have.get(c)]
    pct = round(100.0 * len(no_shape_all) / len(all_codes), 1) if all_codes else 0.0
    payload = {
        'dataDate': day,
        'feed': args.zip.replace('\\', '/').split('/')[-1],
        'trains': len(all_codes),
        'withShape': len(all_codes) - len(no_shape_all),
        'noShape': len(no_shape_all),
        'pct': pct,
        'note': ('池内 %d 趟车里有 %d 趟（%.1f%%）在车次包里没有线形（shape_id 为空），'
                 '这些车次的越行只经站序与速度判据，未做几何核验。'
                 % (len(all_codes), len(no_shape_all), pct)),
        # 全量清单给前端用：车次页据此在该车次上打「未做线形核验」标记。
        # 2,600 个车次号约 26 KB，比逐个车次去查 GTFS 现实得多。
        'noShapeCodes': sorted(no_shape_all),
        'byCorridor': per_cor,
    }
    with open(OUT, 'w', encoding='utf-8') as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1)

    print('池日期 %s　车次 %d' % (day, len(all_codes)))
    print('  有线形 %d　无线形 %d（%.1f%%）' % (payload['withShape'], payload['noShape'], pct))
    worst = sorted(per_cor.items(), key=lambda kv: -kv[1]['noShape'])[:8]
    for k, v in worst:
        print('  %-22s 池%4d  无线形%4d（%.0f%%）  例 %s'
              % (k, v['pool'], v['noShape'], v['pct'], ' '.join(v['samples'][:3])))
    print('已写入 %s' % OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
