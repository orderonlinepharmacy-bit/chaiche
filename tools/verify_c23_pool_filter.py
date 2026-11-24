#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_c23_pool_filter.py — 只读验证「C-23 池级化」能否替代 kinds（零依赖）

背景：`CONTRACT.md` C-19 已改为「判定代码不读取车次首字母」，`kinds` 不能保留。
但 6 条 `!G` 类普速走廊删掉 kinds 后，会放进一批「只共站少数大站、中途走别的线」的 G/C 车，
速度判线（C-19 `_line_pace_ok`）分不出它们。候选替代是 **C-23 径路证据的池级化**：
按「该车在本走廊区间内的实际停靠站，是否都落在本线官方站表」过滤——不读字母、不看速度。

本工具**只读验证**，不改任何代码/配置：
  · 对 6 条（可调 --all 跑 31 条）走廊的 extra 车，算 C-23 池级判据会排除多少；
  · 其中有多少是「真实判定路径下仍残留的跨线车」（**有效拦截**）；
  · 对 with 池（现行 kinds 认为跑本线的车）排除多少（**误杀率**，必须很低）。

判据复现自 `CONTRACT.md` C-23 与 `chaiche.py:2023 corridor_line_extra`：
    allowed = 走廊站表 ∪ 官方线（chain）站表差集
    取该车全程经停序列里「走廊内 index 递增」的首末站之间（含）的全部实停站
    只要有一个站名既不在走廊站表、也不在官方线站表 → off_line，池级排除
两个「不在」缺一不可（走廊站表做过瘦身，线上有、走廊没收的站不能算离本线）。

用法（工作目录为项目根）：
    python tools/verify_c23_pool_filter.py --out 2026-11-06_C23池级化拦截率验证_v01.md
    python tools/verify_c23_pool_filter.py --all

退出码：0 完成（验证结果可能是"不可行"，也属正常完成）；1 输入/数据错误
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
C = A.C

GTFS = os.path.join(ROOT, 'baseline', '2026-11-06_pre_cutover',
                    'output_gtfs_20261104.zip')
CAND = os.path.join(ROOT, '2026-11-06_vmax校准候选_v01.json')
DEFAULT_KEYS = ['jinghu_pu', 'wangan', 'jiaoji', 'xuanhang',
                'xinjing_xinhai', 'shenda']


def cmap_of(cor):
    return {s['name']: i for i, s in enumerate(cor.get('stations') or [])}


def c23_verdict(cor, recs, allowed):
    """返回 (on_line|off_line|no_series, 中途站数, 离站样例)。"""
    cmap = cmap_of(cor)
    hits = []
    for pos, r in enumerate(recs):
        i = cmap.get(r.get('station_name'))
        if i is None:
            continue
        if hits and i <= hits[-1][1]:     # index 回退 = 分岔，与 stop_series 同口径截断
            continue
        hits.append((pos, i, r['station_name']))
    if len(hits) < 2:
        return 'no_series', 0, []
    p0, p1 = hits[0][0], hits[-1][0]
    mid = [recs[p].get('station_name') for p in range(p0, p1 + 1)]
    outside = [nm for nm in mid if nm not in allowed]
    return ('off_line' if outside else 'on_line'), len(mid), outside[:3]


def real_pace(cor, ser):
    """复现 _line_pace_ok 的 pace（用真实 ser，带跨零点归一化）。"""
    st = cor.get('stations') or []
    i0, i1 = ser[0][0], ser[-1][0]
    if not (0 <= i0 < len(st) and 0 <= i1 < len(st)):
        return None
    k0, k1 = st[i0].get('km'), st[i1].get('km')
    if k0 is None or k1 is None:
        return None
    dist, dt = abs(k1 - k0), ser[-1][1] - ser[0][2]
    if dist < 50 or dt <= 0:
        return None
    return dist / (dt / 60.0)


def main():
    ap = argparse.ArgumentParser(description='只读验证 C-23 池级化拦截率')
    ap.add_argument('--out', default=os.path.join(
        ROOT, '2026-11-06_C23池级化拦截率验证_v01.md'))
    ap.add_argument('--gtfs', default=GTFS)
    ap.add_argument('--date', default='2026-11-08')
    ap.add_argument('--vmax-map', default=CAND)
    ap.add_argument('--all', action='store_true', help='跑全部 31 条 kinds 走廊')
    a = ap.parse_args()

    if not os.path.exists(a.gtfs):
        print('ERROR: 找不到 GTFS %s' % a.gtfs)
        return 1
    vmap = {}
    if os.path.exists(a.vmax_map):
        vmap = json.load(open(a.vmax_map, encoding='utf-8')).get('vmax_map', {})

    keys = None if a.all else set(DEFAULT_KEYS)
    cors = []
    for f in sorted(glob.glob(os.path.join(ROOT, 'corridors', '*.json'))):
        k = os.path.basename(f)[:-5]
        d = json.load(open(f, encoding='utf-8'))
        if isinstance(d, dict) and d.get('kinds') and (keys is None or k in keys):
            cors.append((k, d))
    print('验证 %d 条走廊 | 包=%s | 日=%s' % (
        len(cors), os.path.basename(a.gtfs), a.date), flush=True)

    by_code = A.load_gtfs(a.gtfs, a.date)
    rows = []
    for key, raw in cors:
        cor = dict(raw)
        cor['_key'] = key
        cor['_pool_day'] = a.date
        if key in vmap:
            cor['vmax'] = vmap[key]
        names = {s['name'] for s in cor.get('stations') or []}
        line_extra = C.corridor_line_extra(cor)
        allowed = names | line_extra
        pw = A.build_pool(by_code, cor, C.kind_ok)
        pa = A.build_pool(by_code, cor, lambda c, x: bool(x))
        extra = set(pa) - set(pw)
        C._REF_CACHE.clear()
        ref = C.corridor_ref_pace(cor, pw)

        # with 池误杀
        kill = sum(1 for r in pw.values()
                   if c23_verdict(cor, r, allowed)[0] == 'off_line')
        # extra 车：C-23 拦截 / 其中是否为"真实路径残留的跨线车"
        blocked = resid_hit = resid_total = no_ser = 0
        for code in extra:
            recs = pa[code]
            v, _n, _s = c23_verdict(cor, recs, allowed)
            c23_out = (v == 'off_line')
            if c23_out:
                blocked += 1
            ser = C.stop_series(cor, recs)
            if len(ser) < 2:
                no_ser += 1
                continue
            pace = real_pace(cor, ser)
            ratio = pace / float(ref) if (pace and ref) else None
            keep = C._line_pace_ok(cor, ser, ref)
            is_resid = (ratio is not None and ratio > 0.95 and keep)
            if is_resid:
                resid_total += 1
                if c23_out:
                    resid_hit += 1
        rows.append({
            'key': key, 'kinds': raw.get('kinds'), 'chain': raw.get('chain'),
            'line_extra': len(line_extra), 'with_n': len(pw), 'kill': kill,
            'extra': len(extra), 'c23_blocked': blocked, 'no_ser': no_ser,
            'resid_total': resid_total, 'resid_hit': resid_hit,
        })
        print('  %-18s line_extra=%-3d extra=%3d C23挡=%3d 残留=%3d 其中挡=%3d 误杀=%d'
              % (key, len(line_extra), len(extra), blocked, resid_total,
                 resid_hit, kill), flush=True)

    tot = {k: sum(r[k] for r in rows) for k in
           ('with_n', 'kill', 'extra', 'c23_blocked', 'no_ser',
            'resid_total', 'resid_hit')}
    hit_rate = tot['resid_hit'] / tot['resid_total'] * 100 if tot['resid_total'] else 0
    kill_rate = tot['kill'] / tot['with_n'] * 100 if tot['with_n'] else 0

    L = []
    L.append('# C-23 池级化拦截率验证 · v01（只读）')
    L.append('')
    L.append('- 数据：`%s`（`%s`）' % (os.path.relpath(a.gtfs, ROOT).replace('\\', '/'), a.date))
    L.append('- 生成时间：%s' % time.strftime('%Y-%m-%d %H:%M:%S'))
    L.append('- 走廊：%d 条%s' % (len(cors), '（全部 31 条）' if a.all else '（6 条待处置走廊）'))
    L.append('- vmax：`%s` 候选，仅内存覆盖' % os.path.basename(a.vmax_map))
    L.append('')
    L.append('## 汇总（决策数）')
    L.append('')
    L.append('| 项 | 值 |')
    L.append('|---|---|')
    L.append('| extra 车 | %d |' % tot['extra'])
    L.append('| C-23 池级判据排除 | %d |' % tot['c23_blocked'])
    L.append('| 其中「形不成 ≥2 站序列」（真实判定本就不进候选） | %d |' % tot['no_ser'])
    L.append('| **真实路径残留的跨线车** | **%d** |' % tot['resid_total'])
    L.append('| **其中被 C-23 挡住（有效拦截）** | **%d（%.1f%%）** |' % (tot['resid_hit'], hit_rate))
    L.append('| **对 with 池的误杀** | **%d / %d（%.2f%%）** |' % (tot['kill'], tot['with_n'], kill_rate))
    L.append('')
    if hit_rate >= 80 and kill_rate <= 2:
        verdict = ('**可用**：C-23 池级化能挡住 %.0f%% 的残留跨线车，且对现行本线车误杀仅 %.2f%%。'
                   '建议按 `2026-11-06_真实判定路径复核与两项裁决建议_v01.md` §4 落地为池级判据。'
                   % (hit_rate, kill_rate))
    elif kill_rate > 2:
        verdict = ('**不可直接用于全库**：误杀率 %.2f%% 偏高，会伤到现行认为跑本线的车；'
                   '需逐走廊检查 `line_extra` 覆盖，或只对误杀为 0 的走廊启用。' % kill_rate)
    else:
        verdict = ('**拦截不足**：只挡住 %.0f%% 的残留跨线车，单靠 C-23 池级化不能替代 kinds；'
                   '需叠加 C-12 待定 / 低置信展示，或另找判据。' % hit_rate)
    L.append('**判读**：%s' % verdict)
    L.append('')
    L.append('## 逐走廊明细')
    L.append('')
    L.append('| key | kinds | 线上额外站 | with池 | 误杀 | extra | C23挡 | 残留 | 其中挡 | 拦截率 |')
    L.append('|---|---|---|---|---|---|---|---|---|---|')
    for r in rows:
        rate = (r['resid_hit'] / r['resid_total'] * 100) if r['resid_total'] else 0
        L.append('| `%s` | `%s` | %d | %d | %d | %d | %d | %d | %d | %.0f%% |'
                 % (r['key'], r['kinds'], r['line_extra'], r['with_n'], r['kill'],
                    r['extra'], r['c23_blocked'], r['resid_total'], r['resid_hit'], rate))
    L.append('')
    L.append('> `线上额外站 = len(corridor_line_extra(cor))`，即官方线站表扣掉走廊站表后的差集。'
             '值为 0 的走廊（如 `xuanhang`）C-23 没有判别力，需单独处理。')
    L.append('')
    L.append('## 判据与边界')
    L.append('')
    L.append('- 池级判据复现自 C-23：`allowed = 走廊站表 ∪ 官方线(chain)站表`；取该车全程经停里'
             '「走廊内 index 递增」首末站之间的全部实停站，有一个不在 `allowed` 即 `off_line`。'
             '**不读车次首字母、不依赖速度**，符合已改的 C-19。')
    L.append('- 「残留」按真实判定路径定义：`stop_series` ≥2 站、`pace/ref > 0.95`、'
             '且 `_line_pace_ok` 仍判保留。')
    L.append('- **只读**：未改 `chaiche.py`、未写 `corridors/*.json`、未重建缓存/归档、未发布。'
             '本工具只回答「C-23 池级化值不值得做」，落地属实现改动，需另行授权与回归。')
    L.append('- 误杀用 with 池（现行 `kinds` 下认为跑本线的车）近似「本线车」；'
             '若 `kinds` 本身有误杀，该指标会偏保守。')
    L.append('')
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(L))
    print('\n报告：%s' % a.out)
    print('有效拦截 %.1f%%（%d/%d）；with 池误杀 %.2f%%（%d/%d）'
          % (hit_rate, tot['resid_hit'], tot['resid_total'],
             kill_rate, tot['kill'], tot['with_n']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
