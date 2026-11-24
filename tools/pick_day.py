# -*- coding: utf-8 -*-
"""在车次包（GTFS）覆盖期内挑一个「页面能查的车最多」的日子做基准日。

判据和人工选日时用的完全一致：**走廊内停 >= 2 站的车次号去重计数**。
之所以不用「全网趟数」，是因为页面只呈现走廊内的车——一趟车在走廊里
只擦一两个站，进了池也判不出越行，对用户没有价值。

用法：
    python tools/pick_day.py               # 打印最优点（YYYY-MM-DD），明细走 stderr
    python tools/pick_day.py --top 10      # 顺带列出前 10 天
    python tools/pick_day.py --from 2026-11-01   # 只从指定日期往后挑（默认今天）

设计约束：
- 只读，不写任何文件，不改缓存；0 次网络请求。
- 单趟车的走廊命中数只算一次，按 service_id 聚合后再按日相加，
  所以扫 90 多天也只要几秒（不是 90 次全表扫描）。
- 并列时依次比：走廊内车次号数 > 全网有号趟数 > 更早的日期。
"""

import argparse
import csv
import datetime
import io
import json
import os
import sys
import zipfile
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZIP = os.path.join(ROOT, 'data', 'gtfs', 'output_gtfs.zip')
FEED = os.path.join(ROOT, 'data', 'gtfs', 'feed.json')
CORR = os.path.join(ROOT, 'corridors')


def load_corridor_stations():
    """所有走廊站名的并集（只认站名，跨线车按站名匹配）。"""
    names = set()
    files = sorted(f for f in os.listdir(CORR) if f.endswith('.json'))
    for fn in files:
        with open(os.path.join(CORR, fn), encoding='utf-8') as fp:
            d = json.load(fp)
        for s in d.get('stations') or []:
            nm = (s.get('name') or '').strip()
            if nm:
                names.add(nm)
    return names, len(files)


def rows(z, fn):
    with z.open(fn) as fp:
        yield from csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))


def ymd(s, fmt='%Y-%m-%d'):
    return datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8])) if len(s) == 8 else datetime.datetime.strptime(s, fmt).date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--feed', default=ZIP)
    ap.add_argument('--top', type=int, default=5)
    ap.add_argument('--from', dest='frm', default=None,
                    help='只在此日期之后挑（YYYY-MM-DD）；默认今天')
    a = ap.parse_args()

    if not os.path.exists(a.feed):
        sys.exit('车次包不存在：%s' % a.feed)

    with open(FEED, encoding='utf-8') as fp:
        feed = json.load(fp)
    d0 = ymd(feed['feed_start'])
    d1 = ymd(feed['feed_end'])
    today = datetime.date.today()
    lo = max(d0, ymd(a.frm) if a.frm else today)
    if lo > d1:
        sys.exit('今天已超出车次包覆盖期（%s ~ %s），需要新包' % (d0, d1))

    cor, ncor = load_corridor_stations()

    z = zipfile.ZipFile(a.feed)
    name_of = {r['stop_id']: (r['stop_name'] or '').strip() for r in rows(z, 'stops.txt')}
    meta = {r['trip_id']: (r['service_id'], (r.get('trip_short_name') or '').strip())
            for r in rows(z, 'trips.txt')}

    # 每趟车在走廊内停几站（同一站重复出现只算一次，避免环线/折返虚高）
    hit = defaultdict(set)
    for r in rows(z, 'stop_times.txt'):
        nm = name_of.get(r['stop_id'])
        if nm in cor:
            hit[r['trip_id']].add(nm)

    # 按 service_id 聚合：这组服务里有哪些「走廊内 >=2 站」的车次号、多少趟有号车
    svc_codes = defaultdict(set)
    svc_trips = defaultdict(int)
    all_codes = set()
    for tid, (svc, code) in meta.items():
        if not code:
            continue
        svc_trips[svc] += 1
        all_codes.add(code)
        if len(hit.get(tid, ())) >= 2:
            svc_codes[svc].add(code)

    dates = defaultdict(set)   # service_id -> {date}
    for r in rows(z, 'calendar_dates.txt'):
        if r.get('exception_type') == '1':
            dates[r['service_id']].add(ymd(r['date']))

    # 反查：日期 -> 该日开行的 service
    by_day = defaultdict(list)
    for svc, ds in dates.items():
        for d in ds:
            by_day[d].append(svc)

    scored = []
    day = lo
    while day <= d1:
        svcs = by_day.get(day, ())
        cc = set()
        nt = 0
        for svc in svcs:
            cc |= svc_codes.get(svc, set())
            nt += svc_trips.get(svc, 0)
        scored.append((len(cc), nt, day))
        day += datetime.timedelta(days=1)

    if not scored:
        sys.exit('覆盖期内没有任何开行日')

    # 排序：走廊车次号多 > 全网有号趟数多 > 日期早
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
    best = scored[0]

    wk = '一二三四五六日'
    print('[pick_day] 走廊 %d 条 / 站名 %d 个 / 车次包 %s（%s ~ %s），从 %s 起共 %d 天'
          % (ncor, len(cor), feed.get('feed_version', '?'), d0, d1, lo, len(scored)), file=sys.stderr)
    print('[pick_day] 全网去重车次号 %d' % len(all_codes), file=sys.stderr)
    for n, nt, d in scored[:max(1, a.top)]:
        print('[pick_day]   %s 周%s  走廊可查 %5d 号 / 全网 %6d 趟' % (d, wk[d.weekday()], n, nt),
              file=sys.stderr)

    # stdout 只放日期，方便 $(...) 直接取
    print(best[2].isoformat())


if __name__ == '__main__':
    main()
