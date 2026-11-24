#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""calibrate_vmax.py — 按 C-19 语义生成 31 条走廊的 vmax 候选值（只读，零依赖）

背景：`data/gtfs/lines.json` 的 759 条线只有站序/里程/接轨线，**没有任何设计时速字段**；
且 31 条配 `kinds` 的走廊里，8 条有值的 `vmax` 全是 200（一刀切），对普速走廊过宽。
`CONTRACT.md` C-19 原文：「`vmax` 的语义就是这条线最快能跑多快」。

因此用**该走廊 with 池（现行 kinds 下认为跑本线的车）的实测 pace P95 × 安全系数**
作为 vmax 候选：零外部数据源、可复现、可审计，且贴合判据语义。

**只读**：不写 `corridors/*.json`。输出两份文件：
  · `<out>.json` —— 机器可读，含 `vmax_map`（供 assess_kinds_removal.py --vmax-map 做 what-if）
  · `<out>.md`   —— 人类可读候选表，含分离度标记

分离度标记（决定候选能不能用）：
  · `separable`     extra 车 pace 中位数 > with 池 P95 × 1.05 → 校准 vmax 能有效挡住跨线车
  · `not_separable` 两者重叠甚至反向（如 wangan / jiaoji）→ **不要用 vmax 硬挡**，会误杀本线车
  · `low_sample`    with 池有效 pace 样本 < 20 → 候选不可靠

用法（工作目录为项目根）：
    python tools/calibrate_vmax.py --out 2026-11-06_vmax校准候选_v01
    python tools/assess_kinds_removal.py --vmax-map 2026-11-06_vmax校准候选_v01.json \
        --out 2026-11-06_kinds移除影响评估_v02.md
"""
import argparse
import glob
import importlib.util
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    '_assess', os.path.join(ROOT, 'tools', 'assess_kinds_removal.py'))
A = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(A)

DAY = '2026-11-08'
GTFS = os.path.join(ROOT, 'baseline', '2026-11-06_pre_cutover',
                    'output_gtfs_20261104.zip')
SAFETY = 1.10
SEPARABLE_RATIO = 1.05
MIN_SAMPLE = 20
PACE_CAP = 400.0          # 物理不可能的 pace，视为离群值剔除


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))] if xs else None


def valid_pace(cor, recs):
    g = A.pace_of(cor, recs)
    if not g or g[2] is None:
        return None
    return g[2] if 0 < g[2] <= PACE_CAP else None


def main():
    ap = argparse.ArgumentParser(description='按实测 pace P95 生成 vmax 候选（只读）')
    ap.add_argument('--out', default=os.path.join(ROOT, '2026-11-06_vmax校准候选_v01'))
    ap.add_argument('--safety', type=float, default=SAFETY)
    ap.add_argument('--gtfs', default=GTFS)
    ap.add_argument('--date', default=DAY)
    a = ap.parse_args()

    if not os.path.exists(a.gtfs):
        print('ERROR: 找不到 GTFS 包 %s' % a.gtfs)
        return 1

    cors = []
    for f in sorted(glob.glob(os.path.join(ROOT, 'corridors', '*.json'))):
        d = json.load(open(f, encoding='utf-8'))
        if isinstance(d, dict) and d.get('kinds'):
            cors.append((os.path.basename(f)[:-5], d))
    print('校准 %d 条配 kinds 的走廊 | 安全系数 %.2f' % (len(cors), a.safety), flush=True)

    by_code = A.load_gtfs(a.gtfs, a.date)
    rows, vmax_map = [], {}
    for key, raw in cors:
        cor = dict(raw)
        cor['_key'] = key
        cor['_pool_day'] = a.date
        with_pool = A.build_pool(by_code, cor, A.C.kind_ok)
        without_pool = A.build_pool(by_code, cor, lambda c, x: bool(x))
        extra = set(without_pool) - set(with_pool)
        ps = [v for r in with_pool.values() for v in [valid_pace(cor, r)] if v]
        es = [v for c in extra for v in [valid_pace(cor, without_pool[c])] if v]
        p50, p95 = pct(ps, .5), pct(ps, .95)
        e50, e90 = pct(es, .5), pct(es, .9)
        cand = int(round((p95 * a.safety) / 5.0) * 5) if p95 else None
        flags = []
        if len(ps) < MIN_SAMPLE:
            flags.append('low_sample')
        if p95 and e50:
            flags.append('separable' if e50 > p95 * SEPARABLE_RATIO else 'not_separable')
        elif not e50:
            flags.append('no_extra_pace')
        row = {
            'key': key, 'name': raw.get('name', ''), 'kinds': raw.get('kinds', ''),
            'vmax_current': raw.get('vmax'), 'vmax_candidate': cand,
            'with_n': len(with_pool), 'pace_valid_n': len(ps),
            'with_p50': round(p50, 1) if p50 else None,
            'with_p95': round(p95, 1) if p95 else None,
            'extra_n': len(extra), 'extra_pace_valid_n': len(es),
            'extra_p50': round(e50, 1) if e50 else None,
            'extra_p90': round(e90, 1) if e90 else None,
            'flags': flags,
        }
        rows.append(row)
        if cand:
            vmax_map[key] = cand
        print('  %-24s cur=%-4s P95=%-6s cand=%-5s %s'
              % (key, str(raw.get('vmax')), '%.0f' % p95 if p95 else '—',
                 cand if cand else '—', ','.join(flags)), flush=True)

    doc = {
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'data': os.path.relpath(a.gtfs, ROOT).replace('\\', '/'),
        'day': a.date,
        'safety_factor': a.safety,
        'method': ('vmax_candidate = round_to_5(with池实测 pace P95 × safety)；'
                   'pace 由 assess_kinds_removal.pace_of 复现 _line_pace_ok 的距离/时刻算法，'
                   '剔除 >400km/h 离群值；依据 CONTRACT.md C-19「vmax 语义就是这条线最快能跑多快」'),
        'note': ('**候选值，未写回 corridors/*.json**。separable 才建议用 vmax 硬挡；'
                 'not_separable / low_sample 需人工复核或标低置信。'),
        'count': len(rows),
        'separable': sum(1 for r in rows if 'separable' in r['flags']),
        'not_separable': sum(1 for r in rows if 'not_separable' in r['flags']),
        'candidates': rows,
        'vmax_map': vmax_map,
    }
    jp = a.out + '.json'
    with open(jp, 'w', encoding='utf-8') as fp:
        json.dump(doc, fp, ensure_ascii=False, indent=1)

    L = []
    L.append('# vmax 校准候选 · v01（只读，未写回配置）')
    L.append('')
    L.append('- 数据：`%s`（`%s`）' % (doc['data'], a.date))
    L.append('- 生成时间：%s' % doc['generated_at'])
    L.append('- 方法：`vmax = round_to_5(with 池实测 pace P95 × %.2f)`；依据 C-19「vmax 语义就是这条线最快能跑多快」' % a.safety)
    L.append('- 走廊：%d 条；**separable %d / not_separable %d**' % (
        len(rows), doc['separable'], doc['not_separable']))
    L.append('')
    L.append('> **本表是候选，不是已生效配置**。`corridors/*.json` 一行未动。'
             '`not_separable` 的走廊（extra 车 pace 与本线车重叠或反向）不要用 vmax 硬挡，'
             '否则会误杀本线车；`low_sample` 的候选不可靠。')
    L.append('')
    L.append('| key | 名称 | kinds | 现 vmax | with池 | 有效pace | P50 | **P95** | extra | extra P50 | extra P90 | **候选 vmax** | 标记 |')
    L.append('|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    for r in rows:
        f = lambda v: ('%.0f' % v) if isinstance(v, (int, float)) else '—'
        L.append('| `%s` | %s | `%s` | %s | %d | %d | %s | **%s** | %d | %s | %s | **%s** | %s |'
                 % (r['key'], r['name'], r['kinds'], f(r['vmax_current']),
                    r['with_n'], r['pace_valid_n'], f(r['with_p50']), f(r['with_p95']),
                    r['extra_n'], f(r['extra_p50']), f(r['extra_p90']),
                    f(r['vmax_candidate']), ','.join(r['flags'])))
    L.append('')
    L.append('## 怎么用')
    L.append('')
    L.append('```bash')
    L.append('python tools/assess_kinds_removal.py \\')
    L.append('    --vmax-map %s \\' % os.path.basename(jp))
    L.append('    --out 2026-11-06_kinds移除影响评估_v02.md')
    L.append('```')
    L.append('')
    L.append('`--vmax-map` 只在**内存里**覆盖 `cor[\'vmax\']` 做 what-if，不写配置。'
             '评估按「明显跨线车残留率 ≤5%」判读。')
    L.append('')
    L.append('## 边界')
    L.append('')
    L.append('- pace 复现自 `_line_pace_ok` 的 `dist / (dt/60)`，`dist<50km` 或时刻异常不产出有效 pace；'
             '`short_or_time` 那批车不参与 P95，也不参与分离度判定。')
    L.append('- 安全系数 %.2f 是经验值，用于给本线最快车留余量；改动需重跑本工具并在报告里说明。' % a.safety)
    L.append('- 候选值不改变 `CONTRACT.md`，只改变配置数据的候选；写回 `corridors/*.json` 需用户另行授权。')
    L.append('')
    with open(a.out + '.md', 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(L))
    print('\n候选 JSON：%s' % jp)
    print('候选报告：%s' % (a.out + '.md'))
    print('separable %d / not_separable %d / 共 %d 条'
          % (doc['separable'], doc['not_separable'], len(rows)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
