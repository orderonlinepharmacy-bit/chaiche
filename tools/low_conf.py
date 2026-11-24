#!/usr/bin/env python
"""重算「低置信走廊」清单：剖面残差 P90 > 5 分的走廊，页面上会提示「结论仅供参考」。

判据见 CONTRACT C-6：
    tol(走廊) = clamp(round(P90(主导速度档剖面)) , 1, 3)
    profP90 > 5  → 低置信走廊

为什么要单独跑：这条清单是随剖面拟合结果变的，补线、换车次包、改车种过滤都会动它。
旧清单（2026-10-30 的 33 条）是 77 条走廊时的快照，109 条之后早已过期，
继续引用会得出「问题变严重了/变好了」的错误结论。

用法：
    python tools/low_conf.py                 # 打印 + 写 tmp/LOWCONF.md
    python tools/low_conf.py --top 40
    python tools/low_conf.py --out x.md
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

import chaiche as C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='池日期（默认缓存里最新的那个）')
    ap.add_argument('--top', type=int, default=30)
    ap.add_argument('--out', default=os.path.join('tmp', 'LOWCONF.md'))
    args = ap.parse_args()

    C.load_stations()
    cors = C.load_corridors()

    day = args.date
    if not day:
        cache = os.path.join(BASE, 'cache')
        days = sorted(d for d in os.listdir(cache)
                      if os.path.isdir(os.path.join(cache, d))) if os.path.isdir(cache) else []
        day = days[-1] if days else None
    if not day:
        print('找不到任何缓存快照，先跑 chaiche.py warm')
        return 2

    rows, missing = [], 0
    for key, cor in cors.items():
        pool = C.load_cache(key, day)
        if not pool:
            missing += 1
            continue
        cor['_pool_day'] = pool.get('date', '')
        p90 = C.corridor_p90(cor, pool['stops'])
        rows.append({
            'key': key,
            'name': cor.get('name') or key,
            'p90': p90,
            'tol': C.corridor_tol(cor, pool['stops']),
            'pool': len(pool['stops']),
            'stations': len(cor.get('stations') or []),
            'cls': 'pu' if cor.get('vmax') else 'hs',
        })

    low = [r for r in rows if r['p90'] is not None and r['p90'] > 5]
    low.sort(key=lambda r: -r['p90'])
    ok = len(rows) - len(low)

    print('日期 %s　走廊 %d 条（有缓存 %d，缺缓存 %d）' % (day, len(cors), len(rows), missing))
    print('低置信（P90 > 5 分）%d 条 / 正常 %d 条（%.0f%% 正常）'
          % (len(low), ok, 100.0 * ok / max(1, len(rows))))
    if low:
        print('\n%-22s %-16s %8s %5s %6s %6s' % ('key', '线路', 'P90', 'tol', '池', '站数'))
        for r in low[:args.top]:
            print('%-22s %-16s %8.1f %5d %6d %6d'
                  % (r['key'], r['name'], r['p90'], r['tol'], r['pool'], r['stations']))
        print('\n注：P90 大说明该走廊剖面拟合不稳（多速度档混跑、停站模式差异大），'
              '结论仍产出但降为「仅供参考」。tol 已被 clamp 在 1–3，不跟着放大。')

    if args.out:
        out = args.out if os.path.isabs(args.out) else os.path.join(BASE, args.out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, 'w', encoding='utf-8') as fp:
            fp.write('# 低置信走廊清单\n\n')
            fp.write('> 池日期 `%s`　生成方式 `python tools/low_conf.py`\n' % day)
            fp.write('> 判据：`profP90 > 5` 分（CONTRACT C-6）。低置信不等于错，'
                     '只表示剖面拟合不稳、通过时刻误差偏大。\n\n')
            fp.write('## 汇总\n\n')
            fp.write('| 项 | 数值 |\n|---|---|\n')
            fp.write('| 走廊总数 | %d |\n' % len(cors))
            fp.write('| 有缓存 | %d |\n' % len(rows))
            fp.write('| 缺缓存 | %d |\n' % missing)
            fp.write('| **低置信** | **%d** |\n' % len(low))
            fp.write('| 正常（P90 ≤ 5） | %d |\n\n' % ok)
            fp.write('## 低置信走廊（按 P90 降序）\n\n')
            fp.write('| # | key | 线路 | P90 | tol | 池 | 站数 |\n|---|---|---|---|---|---|---|\n')
            for i, r in enumerate(low, 1):
                fp.write('| %d | `%s` | %s | %.1f | %d | %d | %d |\n'
                         % (i, r['key'], r['name'], r['p90'], r['tol'], r['pool'], r['stations']))
            fp.write('\n## 怎么处理\n\n')
            fp.write('- **不要放宽容差**。tol 已 clamp 在 1–3，放大只会把窗外的车捞回来当待定。\n')
            fp.write('- **不要补锚点**。10-30 实测：高铁线锚点覆盖已 100%，校正锚点时分净变化 +1 条。\n')
            fp.write('- 真要提高只能改剖面拟合（按停站模式分档），投入产出比低，暂不做。\n')
            fp.write('- 页面对这类走廊已显示「越行结论仅供参考」，按现口径可接受。\n')
        print('\n已写入 %s' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
