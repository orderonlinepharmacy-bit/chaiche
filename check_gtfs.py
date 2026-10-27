#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查 chinese-railway-gtfs 的 GTFS 包能否替代「建池」这一步。

建池要的是：某条走廊上每一趟车的到发时刻。12306 只能逐车抓，一条线约 700 次请求。
GTFS 的 stop_times.txt 理论上正好是这张表，如果数据可用，补线路就变成 0 请求。

本脚本只做体检，不改任何东西：
  1. 四个核心文件各多少行
  2. 时刻缺失（00:00:00）占多大比例——这是关键，缺失太多就没法用
  3. 车次号能否从 trip 表里恢复出来（能不能对上 G10 这种编号）
  4. 抽一条真实走廊（京广高速线）看看能捞到多少趟车

用法：python check_gtfs.py [走廊key]
"""
import csv
import io
import json
import os
import sys
import zipfile
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
ZIP = os.path.join(BASE, 'data', 'gtfs', 'output_gtfs.zip')


def rows(zf, name):
    with zf.open(name) as fp:
        txt = io.TextIOWrapper(fp, encoding='utf-8-sig', newline='')
        yield from csv.DictReader(txt)


def main():
    key = sys.argv[1] if len(sys.argv) > 1 else 'jingguang'
    if not os.path.exists(ZIP):
        print('没有 %s，先下载' % ZIP)
        return 2
    print('包大小 %.1f MB' % (os.path.getsize(ZIP) / 1048576.0))
    zf = zipfile.ZipFile(ZIP)

    print('\n=== 文件清单 ===')
    for i in zf.infolist():
        print('  %-20s %6.1f MB' % (i.filename, i.file_size / 1048576.0))

    # ── stops ──────────────────────────────────────────────────
    stops = {}
    for r in rows(zf, 'stops.txt'):
        stops[r['stop_id']] = r.get('stop_name')
    print('\n=== stops ===\n  %d 个站' % len(stops))
    sample = list(stops.items())[:3]
    print('  样例:', sample)

    # ── trips ──────────────────────────────────────────────────
    trips = {}
    heads = Counter()
    n_trip = 0
    for r in rows(zf, 'trips.txt'):
        n_trip += 1
        trips[r['trip_id']] = r
        heads[r.get('route_id')] += 1
    print('\n=== trips ===\n  %d 趟' % n_trip)
    k = next(iter(trips))
    print('  字段:', list(trips[k].keys()))
    print('  样例:', trips[k])

    # ── stop_times：时刻质量 ────────────────────────────────────
    n_row = 0
    n_zero = 0          # 到发都是 00:00:00
    n_part = 0          # 只有一边是 00:00:00
    per_trip = Counter()
    trip_stops = defaultdict(list)
    for r in rows(zf, 'stop_times.txt'):
        n_row += 1
        a = (r.get('arrival_time') or '').strip()
        d = (r.get('departure_time') or '').strip()
        za = a.startswith('00:00:00') or not a
        zd = d.startswith('00:00:00') or not d
        if za and zd:
            n_zero += 1
        elif za or zd:
            n_part += 1
        per_trip[r['trip_id']] += 1
        if len(trip_stops) < 4000:
            trip_stops[r['trip_id']].append((int(r['stop_sequence']), r['stop_id'], a, d))

    print('\n=== stop_times ===')
    print('  %d 行' % n_row)
    print('  到发都缺（00:00:00）: %d 行  %.1f%%' % (n_zero, n_zero * 100.0 / max(n_row, 1)))
    print('  只有一边缺: %d 行  %.1f%%' % (n_part, n_part * 100.0 / max(n_row, 1)))
    print('  平均每趟 %.1f 站' % (n_row / max(n_trip, 1)))

    # ── 车次号能否恢复 ─────────────────────────────────────────
    sample_ids = list(trips)[:5]
    print('\n=== 车次号能否对上 ===')
    print('  trip_id 样例:', sample_ids)
    # 在所有字符串字段里找像车次号的
    pat = None
    for f in ('trip_short_name', 'trip_headsign', 'route_id', 'trip_id'):
        vals = [str(trips[t].get(f) or '') for t in sample_ids]
        print('  %-18s %s' % (f, vals[:3]))

    # ── 抽一条走廊 ─────────────────────────────────────────────
    with open(os.path.join(BASE, 'corridors', key + '.json'), encoding='utf-8') as fp:
        cor = json.load(fp)
    names = [s['name'] for s in cor['stations']]
    print('\n=== 抽 %s（%d 站） ===' % (cor['name'], len(names)))
    targets = set(names)
    # 找停靠这些站最多的 trip
    hit = Counter()
    for tid, seq in trip_stops.items():
        for _, sid, _, _ in seq:
            if stops.get(sid) in targets:
                hit[tid] += 1
    print('  在这些站有经停记录的 trip：%d 趟' % len(hit))
    top = hit.most_common(5)
    for tid, c in top:
        t = trips.get(tid, {})
        seq = sorted(trip_stops[tid])[:3]
        nm = [stops.get(s[1]) for s in seq]
        print('    %s  命中 %d 站  %s  前3站 %s'
              % (tid, c, str(t.get('trip_short_name') or t.get('route_id')), nm))
    return 0


if __name__ == '__main__':
    sys.exit(main())
