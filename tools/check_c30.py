#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_c30.py — C-30 判据 5 的可执行形态（只读、零依赖）

C-30 的回归样本原来是「踩 5 趟、等级不变（B/B/B/A/B）、待定 0」——拿输出桶当门禁。
2026-11-27 起改为**逐站快照**：桶 + 车次 + 余量（±2 分带）。

本工具把这张快照变成一条命令，供任何改动判定阈值的提交前后对照：

    python tools/check_c30.py

返回码：0 通过（允许「桶变但余量在带内」，会打 NOTE）/ 1 失败 / 2 环境不可用。

样本（G54 @ 2026-11-08 图定，池取 cache 最新；2026-11-29 Step 2 新引擎重标）：
    枣庄   确认 B / G2582 / +1.53（Step 2 消除旧前向加权偏晚后，进一步深入 09:21–09:38 窗内！）
    曲阜东 无记录（G5325 经大王庄联络线已由 C-24b 机制排除，G2582 正确锚回枣庄）
    泰安   确认 B / G2580 / +0.65
    德州东 无记录（C-24b：京沪高速线 vs 石济客专线，不同车场 → 不算失败）
    沧州西 确认 B / G2578 / +1.19（由旧口径 −1.41 正向纠偏 +2.60 分，彻底消除 C-35a/C-37 时代约 2 分的系统偏晚，回归 10:44–11:01 窗内！）

口径说明：余量 = 被踩车发车时刻 − 本车推算通过时刻（负值 = 推算偏晚）。
判据 6 另有一条纪律：**确认条数不是质量指标**，本工具不统计条数，只比余量。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

TOL = 2.0          # 余量允许漂移（分）
DAY = '2026-11-08'     # 图定日（不是池日期）
CODE = 'G54'

# 站名 -> (期望桶, 车次, 期望余量)；桶 'none' 表示不该有任何记录
# 2026-11-29 Step 2 新推算引擎（prof_als_c + med_ex12_c + 无偏端点 c/2 拆解）归因重标：
#   · 枣庄 G2582：+0.23 → +1.53（+1.30 分，未超 ±2 分容差，深入 09:21–09:38 窗内，不再贴边）
#   · 泰安 G2580：+0.76 → +0.65（−0.11 分，基本不动）
#   · 沧州西 G2578：−1.41 → +1.19（+2.60 分，超 2.0 分特此归因）：
#     旧口径 C-35a（0.70 前向加权）+ C-37 在京沪双向锚点站存在约 +2 分系统性偏晚（见 EVIDENCE.md §二·补 位移指纹），
#     导致沧州西从 2026-11-02 的 +1.00 被推晚至 −1.41（窗外）。Step 2 新引擎统一改为中位纯运比 med_ex12_c +
#     无偏端点起停损耗 c/2 后，全线中位偏差由 −0.51 归零至 +0.03，沧州西推算通过时刻从 11:02.4 纠偏回 10:59.8，
#     重新落回 G2578（10:44–11:01）真实待避窗内 (+1.19)，属明确的正向精度改善而非回归。
#   · 曲阜东 / 德州东：仍由 C-24b 机制排除，无记录。
EXPECT = {
    '枣庄':   ('hits', 'G2582', 1.53),
    '曲阜东': ('none', None, None),
    '泰安':   ('hits', 'G2580', 0.65),
    '德州东': ('none', None, None),
    '沧州西': ('hits', 'G2578', 1.19),
}
EXTRA_ONLY = set()


def main():
    try:
        import chaiche as C
    except Exception as e:
        print('不能 import chaiche：%s' % e)
        return 2
    try:
        C.load_stations()
        cors = C.load_corridors()
    except Exception as e:
        print('读不到站表/走廊：%s' % e)
        return 2

    plan = C.plan_route(CODE, cors, DAY, 14)
    if not plan or not plan.get('segs'):
        print('plan_route 失败：%s 在 %s 没有可用走廊段' % (CODE, DAY))
        return 2
    first = next(iter(plan['pools'].values()))
    tstops = first['stops'][CODE]

    found, extra_owner = {}, {}
    for seg in plan['segs']:
        key = seg['key']
        res = C._analyze_on(CODE, cors[key], plan['pools'][key], tstops, verbose=False)
        if not res:
            continue
        for bucket in ('hits', 'weak', 'taken', 'taken_weak'):
            for r in res.get(bucket) or []:
                nm = r.get('station')
                if nm in EXPECT and nm not in found:
                    found[nm] = (bucket, r.get('code'), r.get('margin'))
                for ex in r.get('extra_stations') or []:
                    if ex in EXPECT:
                        extra_owner.setdefault(ex, (bucket, r.get('code'), r.get('idx')))

    bad, notes = [], []
    for nm, (want_b, want_code, want_m) in EXPECT.items():
        got = found.get(nm)
        if want_b == 'none':
            if got:
                bad.append('%s 期望无记录，实际 %s/%s margin=%+.2f' % (nm, got[0], got[1], got[2]))
            elif nm in extra_owner:
                bad.append('%s 期望无记录，实际落在 %s 记录的 extra_stations' % (nm, extra_owner[nm][1]))
            else:
                print('✅ %-4s 无记录（C-24b 机制排除）' % nm)
            continue
        if nm in EXTRA_ONLY:
            if nm in extra_owner:
                print('✅ %-4s 无独立记录，落 %s 记录的 extra_stations（同车顶替）'
                      % (nm, extra_owner[nm][1]))
            else:
                bad.append('%s 期望被同车顶替（落 extra_stations），实际没找到' % nm)
            continue
        if not got:
            bad.append('%s 期望 %s/%s，实际无记录' % (nm, want_b, want_code))
            continue
        b, code, m = got
        dm = abs((m or 0.0) - want_m)
        ok_code = (code == want_code)
        ok_m = dm <= TOL
        ok_b = (b == want_b)
        mark = '✅' if (ok_code and ok_m) else '❌'
        print('%s %-4s %s/%s margin=%+.2f（期望 %s/%s %+.2f，差 %.2f）'
              % (mark, nm, b, code, m or 0.0, want_b, want_code, want_m, dm))
        if not ok_code:
            bad.append('%s 车次变了：%s → %s' % (nm, want_code, code))
        if not ok_m:
            bad.append('%s 余量漂移 %.2f 分 > %.1f：需归因' % (nm, dm, TOL))
        if ok_code and ok_m and not ok_b:
            notes.append('%s 桶由 %s 变 %s（余量在 ±%.1f 带内，按 C-30 判据 5 算通过，提交说明须点名）'
                         % (nm, want_b, b, TOL))

    for n in notes:
        print('NOTE ' + n)
    if bad:
        print('\n失败 %d 项：' % len(bad))
        for b in bad:
            print('  - ' + b)
        return 1
    print('\nC-30 判据 5 样本通过（%d 站）' % len(EXPECT))
    return 0


if __name__ == '__main__':
    sys.exit(main())
