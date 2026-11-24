# -*- coding: utf-8 -*-
"""补线定位器：给定缺口的两端站名，查官方线表里哪条线把它们连起来。

用法：
    python tools/find_line.py 合肥 淮南南        # 找同时含这两站的线，打印区间站表
    python tools/find_line.py 合肥               # 找含该站的所有线，打印它在各线的位置与前后站
    python tools/find_line.py --grep 津保        # 按线名关键词搜线路

只用 data/gtfs/lines.json，不联网、不写任何文件。
输出里的 km 是官方线路累计里程（同一段内可相减得区间里程）。
"""
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINES = os.path.join(BASE, 'data', 'gtfs', 'lines.json')


def km_of(s):
    s = (s or '').strip().replace(',', '')
    if s.endswith('km'):
        s = s[:-2]
    try:
        return float(s)
    except ValueError:
        return None


def load():
    return json.load(open(LINES, encoding='utf-8'))


def rows_of(rows):
    """[(站名, 电报码, km)]，剔除无 km 的段首异常行。"""
    out = []
    for r in rows:
        nm = (r[1] or '').strip()
        if not nm:
            continue
        out.append((nm, (r[2] or '').strip(), km_of(r[7])))
    return out


def between(rows, a, b):
    names = [x[0] for x in rows]
    if a not in names or b not in names:
        return None
    i, j = names.index(a), names.index(b)
    if i > j:
        i, j = j, i
    seg = rows[i:j + 1]
    return seg


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    D = load()

    if '--grep' in sys.argv:
        kw = sys.argv[sys.argv.index('--grep') + 1]
        hits = [k for k in D if kw in k]
        print('含「%s」的线路 %d 条：' % (kw, len(hits)))
        for k in hits:
            r = rows_of(D[k])
            print('  %-24s %d 站  %s → %s' % (k, len(r), r[0][0], r[-1][0]))
        return

    if len(args) == 1:
        nm = args[0]
        print('含「%s」的线路：' % nm)
        n = 0
        for k, rows in D.items():
            r = rows_of(rows)
            names = [x[0] for x in r]
            if nm not in names:
                continue
            i = names.index(nm)
            prev = names[i - 1] if i > 0 else '（起点）'
            nxt = names[i + 1] if i + 1 < len(names) else '（终点）'
            print('  %-24s 第 %d/%d 站  %s — [%s] — %s  km=%s'
                  % (k, i + 1, len(r), prev, nm, nxt, r[i][2]))
            n += 1
        if not n:
            print('  没有。该站名可能不在官方站表（无 12306 码 / 站名不一致）')
        return

    if len(args) < 2:
        print(__doc__)
        return

    a, b = args[0], args[1]
    found = 0
    for k, rows in D.items():
        r = rows_of(rows)
        seg = between(r, a, b)
        if not seg or len(seg) < 2:
            continue
        found += 1
        km0, km1 = seg[0][2], seg[-1][2]
        dist = None if (km0 is None or km1 is None) else abs(km1 - km0)
        print('线路「%s」  区间 %d 站  里程 %s km' %
              (k, len(seg) - 2, ('%.0f' % dist) if dist is not None else '?'))
        for nm, code, km in seg:
            print('    %-10s %-5s %s' % (nm, code, km))
        print('')
    if not found:
        print('没有一条官方线同时包含「%s」和「%s」——' % (a, b))
        print('  1) 检查站名写法（是否多了/少了「东/南/西/北」）')
        print('  2) 可能是两条线在枢纽接续，分别用单站模式查各自所属线')


if __name__ == '__main__':
    main()
