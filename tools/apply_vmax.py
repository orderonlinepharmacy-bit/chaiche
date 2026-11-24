#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply_vmax.py — 把 11-06 第 5 轮裁决的 vmax / vmax_seg 成对写回 corridors/

背景
----
2026-11-06 第 5 轮用户裁决（交接单 v09）：`vmax` 与 `vmax_seg` 语义解耦——
  · `vmax`     = C-19 线路归属判据的**上限**，口径是首末站之间**旅行速度（含停站）**，
                 取值 = with 池实测 pace P95 × 1.10（`tools/calibrate_vmax.py` 产出的候选）；
  · `vmax_seg` = **区间均速（不含停站）**物理上限，兼剔除只共站名的跨线车，
                 取值 = 改前的物理上限，即 8 条老 `vmax=200` 的线路仍取 200，其余取 400。

那次写回后 `corridors/` 在 11-14 被 `sync` 重写抹平，而最终状态不在任何快照里
（`tmp/backup_20261106_1605` 里还是改前的 `vmax=200` 物理上限语义，直接回填是错的）。
本工具按上面两条规则**从候选表重建**这两个字段，不再依赖快照。

现状后果（2026-11-17 核实）
  · `segment_speed_limit()` 无 `vmax_seg` → 退 `MAX_PLAUSIBLE_KPH=400`，物理筛选形同虚设；
  · `_line_pace_ok()` 里 `if vmax and pace > float(vmax)`，`vmax` 为空时**整条上界判据跳过**，
    A 方案「靠 vmax 判线」实际只剩 C-20 下限在跑。

用法
----
    python tools/apply_vmax.py --dry-run          # 只打印将要写什么
    python tools/apply_vmax.py                    # 真写
    python tools/apply_vmax.py --check            # 只读校验：29 条应各有 vmax + vmax_seg

只读候选表 `2026-11-06_vmax校准候选_v01.json`（--candidates 可换）。不碰其他字段。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAND = os.path.join(ROOT, '2026-11-06_vmax校准候选_v01.json')
SEG_LEGACY_CAP = 200.0     # 11-06 改前 8 条普速线的物理上限
SEG_DEFAULT = 400.0        # 其余线路按历史 MAX_PLAUSIBLE_KPH


def load_candidates(path):
    doc = json.load(open(path, encoding='utf-8'))
    rows = []
    for r in doc.get('candidates') or []:
        if not r.get('vmax_candidate'):
            continue                      # low_sample 的 2 条不给 vmax（候选不可靠）
        seg = SEG_LEGACY_CAP if r.get('vmax_current') == SEG_LEGACY_CAP else SEG_DEFAULT
        rows.append({'key': r['key'], 'name': r.get('name', ''),
                     'vmax': float(r['vmax_candidate']), 'vmax_seg': seg,
                     'flags': r.get('flags') or []})
    return rows


def insert_after(d, anchors, extra):
    """按原键序重建 dict，把 extra 插到 anchors 里第一个命中的键之后。"""
    out = {}
    placed = False
    for k, v in d.items():
        out[k] = v
        if not placed and k in anchors:
            for ek, ev in extra.items():
                if ek not in d:
                    out[ek] = ev
            placed = True
    if not placed:
        for ek, ev in extra.items():
            if ek not in out:
                out[ek] = ev
    return out


def main():
    ap = argparse.ArgumentParser(description='把 vmax / vmax_seg 成对写回 corridors/（默认只读校验以外会写盘）')
    ap.add_argument('--candidates', default=CAND)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--check', action='store_true', help='只读校验当前配置是否已齐备')
    a = ap.parse_args()

    rows = load_candidates(a.candidates)
    if not rows:
        print('ERROR: 候选表里没有可用候选：%s' % a.candidates)
        return 1

    if a.check:
        miss = []
        for r in rows:
            p = os.path.join(ROOT, 'corridors', r['key'] + '.json')
            if not os.path.exists(p):
                miss.append((r['key'], 'file-missing'))
                continue
            c = json.load(open(p, encoding='utf-8'))
            if c.get('vmax') is None:
                miss.append((r['key'], 'vmax'))
            if c.get('vmax_seg') is None:
                miss.append((r['key'], 'vmax_seg'))
        if miss:
            print('vmax 自检：FAIL，%d 处缺失' % len(miss))
            for k, w in miss:
                print('  %-22s 缺 %s' % (k, w))
            return 2
        print('vmax 自检：OK，%d 条走廊均已带 vmax + vmax_seg' % len(rows))
        return 0

    print('%s：候选 %d 条（vmax=旅行速度上限 P95×1.10；vmax_seg 200×%d / 400×%d）'
          % ('DRY-RUN' if a.dry_run else '写回', len(rows),
             sum(1 for r in rows if r['vmax_seg'] == SEG_LEGACY_CAP),
             sum(1 for r in rows if r['vmax_seg'] == SEG_DEFAULT)))
    changed = 0
    for r in sorted(rows, key=lambda x: x['key']):
        p = os.path.join(ROOT, 'corridors', r['key'] + '.json')
        if not os.path.exists(p):
            print('  SKIP %-22s 文件不存在' % r['key'])
            continue
        c = json.load(open(p, encoding='utf-8'))
        old_v, old_s = c.get('vmax'), c.get('vmax_seg')
        c = insert_after(c, ('km_note', 'source', 'chain'),
                         {'vmax': r['vmax'], 'vmax_seg': r['vmax_seg']})
        tag = '=' if (old_v == r['vmax'] and old_s == r['vmax_seg']) else '*'
        if tag == '*':
            changed += 1
        print('  %s %-22s vmax %-6s -> %-6s | vmax_seg %-5s -> %-5s  %s'
              % (tag, r['key'], old_v, r['vmax'], old_s, r['vmax_seg'],
                 ','.join(r['flags'])))
        if not a.dry_run:
            with open(p, 'w', encoding='utf-8') as f:
                json.dump(c, f, ensure_ascii=False, indent=1)
                f.write('\n')
    print('%s：%d 条写入，%d 条有变化' % ('DRY-RUN' if a.dry_run else '完成', len(rows), changed))
    return 0


if __name__ == '__main__':
    sys.exit(main())
