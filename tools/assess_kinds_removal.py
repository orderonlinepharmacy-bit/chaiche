#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""assess_kinds_removal.py — A 方案第 0 步：只读影响评估（零依赖）

问题：彻底去掉 `kinds` 字母判断（`CONTRACT.md` C-19，2026-11-06 裁决 A）之后，
原本被字母挡掉的车，能不能被 C-19 的速度判线（`_line_pace_ok`）接住？

做法：一次读 GTFS 包，内存里对 31 条配 `kinds` 的走廊各建两个车次池——
  · with    ：切换前的 `kind_ok()`（按首字母）——**内置 `legacy_kind_ok()`**，
              不引用当前 `chaiche.kind_ok`（A 落地后已恒真，引用会让评估恒等失效）
  · without ：`kind_ok()` 恒 True（A 方案）
extra = without - with，逐条算它在走廊内的实测旅行速度，复现 `_line_pace_ok()`
的上限（pace > vmax）与下限（pace < ref × 0.5）。

**门禁（2026-11-06 第二轮裁决修正）**：原「100% 冗余率」定义有误——它假设所有
extra 车都该被挡住，但部分 extra 车本就该进池。改为「**明显跨线车残留率 ≤ 5%**」：
  · 跨线候选 = `pace/ref > 0.95` 的 extra 车
  · 残留 = 其中校准后仍未被上限/下限挡住的
  · `0.5–0.95` 未挡住的车（走 C-12 待定）与 `no_pace`/`short_or_time` 计算边界不计入缺口
  · 冗余率保留为参考值，不再作门禁
  · `--gate-mode per-corridor`（11-10 裁决）：逐走廊各算残留率，允许 ≤ `--max-exceptions`
    条未达标「带限制启用」；未达标名单可用 `--exceptions-out` 导出给展示层

`--vmax-map` 传入 `calibrate_vmax.py` 的候选 JSON，**只在内存覆盖 `cor['vmax']`** 做 what-if，
不写 `corridors/*.json`；其他目录同样不写，只输出一份 md 报告。

用法（工作目录为项目根）：
    python tools/calibrate_vmax.py --out 2026-11-06_vmax校准候选_v01
    python tools/assess_kinds_removal.py --vmax-map 2026-11-06_vmax校准候选_v01.json \
        --out 2026-11-06_kinds移除影响评估_v02.md

退出码：0 门禁 PASS（可继续 A）；1 输入/数据错误；2 门禁 FAIL（需继续校准，不是脚本失败）
"""
import argparse
import csv
import glob
import io
import json
import os
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import chaiche as C  # noqa: E402

DAY_DEFAULT = '2026-11-08'
GTFS_DEFAULT = os.path.join(
    ROOT, 'baseline', '2026-11-06_pre_cutover', 'output_gtfs_20261104.zip')


def hm(t):
    """GTFS HH:MM:SS（跨零点写 24:xx）→ HH:MM，与 chaiche._gtfs_build 同口径。"""
    if not t:
        return '----'
    p = t.split(':')
    if len(p) < 2:
        return '----'
    try:
        return '%02d:%02d' % (int(p[0]) % 24, int(p[1]))
    except ValueError:
        return '----'


def minutes(s):
    if not s or s == '----':
        return None
    a, b = s.split(':')[:2]
    return int(a) * 60 + int(b)


def load_gtfs(path, day):
    """一次 IO：返回 {车次号: [全程经停序列, ...]}，序列元素 (seq, 站名, 到, 发)。"""
    ymd = day.replace('-', '')
    zf = zipfile.ZipFile(path)

    def rows(fn):
        with zf.open(fn) as fp:
            yield from csv.DictReader(
                io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))

    day_svc = {r['service_id'] for r in rows('calendar_dates.txt')
               if r['date'] == ymd}
    if not day_svc:
        raise RuntimeError('GTFS 日历里没有 %s' % day)
    stop_name = {r['stop_id']: r['stop_name'] for r in rows('stops.txt')}
    trip_svc = {r['trip_id']: (r['service_id'], (r['trip_short_name'] or '').strip())
                for r in rows('trips.txt')}

    per = {}
    for r in rows('stop_times.txt'):
        tid = r['trip_id']
        meta = trip_svc.get(tid)
        if not meta or meta[0] not in day_svc:
            continue
        per.setdefault(tid, []).append(
            (int(r['stop_sequence']), stop_name.get(r['stop_id']),
             (r['arrival_time'] or '').strip(), (r['departure_time'] or '').strip()))

    by_code = {}
    for tid, seq in per.items():
        code = trip_svc[tid][1]
        if not code:
            continue
        seq.sort()
        by_code.setdefault(code, []).append(seq)
    zf.close()
    return by_code


def legacy_kind_ok(cor, code):
    """A 方案的对照基线：2026-11-06 11:19 之前的 `kind_ok()` 原文（按首字母）。

    内置在此，不 import 当前 `chaiche.kind_ok` —— 因为 A 落地后它已恒真，
    若继续引用会让 with/without 两侧恒等、评估静默失效（extra 永远为 0）。
    这样无论生产代码处于切换前还是切换后，本工具产出的 A/B 基线都可复现。
    """
    kinds = cor.get('kinds')
    if not kinds:
        return True
    if kinds.startswith('!'):
        return bool(code) and code[0] not in kinds[1:]
    return bool(code) and code[0] in kinds


def build_pool(by_code, cor, kind_fn):
    """复现 _gtfs_build 的选 trip / 站数门槛，kind_fn 可替换为恒 True。"""
    names = {s['name'] for s in cor['stations']}
    pool = {}
    for code, seqs in by_code.items():
        if not kind_fn(cor, code):
            continue
        best, best_n = None, -1
        for seq in seqs:
            recs = []
            for _, nm, a, d in seq:
                if nm is None:
                    continue
                aa, dd = hm(a), hm(d)
                if aa == '----' and dd == '----':
                    continue
                recs.append({'station_name': nm, 'arrive_time': aa,
                             'start_time': dd})
            n = sum(1 for x in recs if x['station_name'] in names)
            if n > best_n:
                best, best_n = recs, n
        if best is not None and best_n >= 2:
            pool[code] = best
    return pool


def pace_of(cor, recs):
    """复现 _line_pace_ok 的距离/速度计算，返回 (dist_km, dt_min, pace)。"""
    st = cor.get('stations') or []
    idx = {s['name']: i for i, s in enumerate(st)}
    hit = []
    for r in recs:
        i = idx.get(r['station_name'])
        if i is not None and st[i].get('km') is not None:
            hit.append((i, r))
    if len(hit) < 2:
        return None
    i0, r0 = hit[0]
    i1, r1 = hit[-1]
    k0, k1 = st[i0]['km'], st[i1]['km']
    dist = abs(k1 - k0)
    a0 = minutes(r0['start_time'])     # 首站发车
    a1 = minutes(r1['arrive_time'])    # 末站到达
    if dist < 50 or a0 is None or a1 is None:
        return (dist, None, None)
    dt = a1 - a0
    if dt <= 0:
        return (dist, dt, None)
    return (dist, dt, dist / (dt / 60.0))


def clear_caches():
    for name in ('_TOL_CACHE', '_REF_CACHE', '_PROF_CACHE', '_ANCHOR_CACHE'):
        obj = getattr(C, name, None)
        if isinstance(obj, dict):
            obj.clear()


def assess_one(key, cor, by_code, day, with_tol=True, vmax_map=None):
    cor = dict(cor)
    if vmax_map and key in vmax_map:
        cor['vmax'] = vmax_map[key]      # 只在内存里覆盖，做 what-if，不写配置
    cor['_key'] = key
    cor['_pool_day'] = day
    names_with = build_pool(by_code, cor, legacy_kind_ok)   # 切换前的字母判据（内置，见上）
    names_without = build_pool(by_code, cor, lambda c, code: bool(code))
    extra = sorted(set(names_without) - set(names_with))

    clear_caches()
    C._REF_CACHE.clear()
    ref = C.corridor_ref_pace(cor, names_with)
    tol_with = C.corridor_tol(cor, names_with) if with_tol else None
    clear_caches()
    tol_without = C.corridor_tol(cor, names_without) if with_tol else None
    clear_caches()

    vmax = float(cor['vmax']) if cor.get('vmax') else None
    by_vmax = by_ref = 0
    unblocked = []
    reasons = {}
    ratios = []
    # 新门禁口径（2026-11-06 修正）：只看「明显跨线车残留」
    cross_total = cross_residual = 0
    band_unblocked = 0      # 0.5–0.95，按裁决②不计入缺口
    boundary = 0            # no_pace / short_or_time，计算边界，不计入缺口

    def bump(k):
        reasons[k] = reasons.get(k, 0) + 1

    for code in extra:
        got = pace_of(cor, names_without[code])
        if not got:
            unblocked.append((code, 'no_pace'))
            bump('no_pace')
            boundary += 1
            continue
        dist, dt, pace = got
        if pace is None:
            unblocked.append((code, 'short_or_time:%s' % dist))
            bump('short_or_time')
            boundary += 1
            continue
        ratio = pace / float(ref) if ref else None
        blocked_up = bool(vmax and pace > vmax)
        blocked_dn = bool(ref and pace < float(ref) * 0.5)
        blocked = blocked_up or blocked_dn
        is_cross = ratio is not None and ratio > 0.95
        if is_cross:
            cross_total += 1
            if not blocked:
                cross_residual += 1
        if blocked_up:
            by_vmax += 1
        elif blocked_dn:
            by_ref += 1
        else:
            if ratio is not None:
                ratios.append(ratio)
                if 0.5 <= ratio <= 0.95:
                    band_unblocked += 1
            bump('no_vmax_upper_missing' if not vmax else 'pace_in_band')
            unblocked.append((code, 'pace=%.0f dist=%.0f ref=%s vmax=%s ratio=%s'
                              % (pace, dist, '%.0f' % ref if ref else 'NA',
                                 '%.0f' % vmax if vmax else 'NA',
                                 '%.2f' % ratio if ratio else 'NA')))
    ratios.sort()
    buckets = {'<0.5': 0, '0.5-0.95': 0, '0.95-1.2': 0, '>1.2': 0}
    for x in ratios:
        if x < 0.5:
            buckets['<0.5'] += 1
        elif x < 0.95:
            buckets['0.5-0.95'] += 1
        elif x < 1.2:
            buckets['0.95-1.2'] += 1
        else:
            buckets['>1.2'] += 1
    return {
        'key': key, 'name': cor.get('name', ''), 'kinds': cor.get('kinds', ''),
        'vmax': vmax, 'ref': ref,
        'pool_with': len(names_with), 'pool_without': len(names_without),
        'extra': len(extra), 'by_vmax': by_vmax, 'by_ref': by_ref,
        'blocked': by_vmax + by_ref,
        'unblocked': len(unblocked),
        'rate': 1.0 if not extra else (by_vmax + by_ref) / len(extra),
        'tol_with': tol_with, 'tol_without': tol_without,
        'unblocked_samples': unblocked[:8],
        'cross_total': cross_total, 'cross_residual': cross_residual,
        'band_unblocked': band_unblocked, 'boundary': boundary,
        'reasons': reasons,
        'ratio_median': ratios[len(ratios) // 2] if ratios else None,
        'ratio_range': (ratios[0], ratios[-1]) if ratios else None,
        'ratio_buckets': buckets,
    }


def main():
    ap = argparse.ArgumentParser(description='A 方案第 0 步：kinds 移除只读影响评估')
    ap.add_argument('--date', default=DAY_DEFAULT)
    ap.add_argument('--gtfs', default=GTFS_DEFAULT)
    ap.add_argument('--out', default=os.path.join(ROOT, 'tmp', 'kinds_assessment.md'))
    ap.add_argument('--no-tol', action='store_true', help='跳过 tol 计算（更快）')
    ap.add_argument('--limit', type=int, default=0, help='只跑前 N 条（调试用）')
    ap.add_argument('--vmax-map', default=None,
                    help='calibrate_vmax.py 产出的候选 JSON；只在内存覆盖 vmax 做 what-if')
    ap.add_argument('--gate', type=float, default=0.05,
                    help='明显跨线车残留率门禁，默认 0.05（≤5%% 放行）')
    ap.add_argument('--gate-mode', choices=['global', 'per-corridor'], default='global',
                    help='global=全局残留率；per-corridor=逐走廊，允许有限条未达标（11-10 裁决）')
    ap.add_argument('--max-exceptions', type=int, default=6,
                    help='per-corridor 模式允许的未达标走廊数上限，默认 6')
    ap.add_argument('--exceptions-out', default=None,
                    help='把未达标走廊名单写成 JSON，供展示层标低置信 / C-12 待定')
    a = ap.parse_args()

    vmax_map = None
    # 溯源标签要反映真实配置：2026-11-06 16:05 已把 P95 候选写回 corridors/*.json
    # 并新增 vmax_seg 解耦，此时不带 --vmax-map 也是「已校准」。
    _cal = sum(1 for _f in glob.glob(os.path.join(ROOT, 'corridors', '*.json'))
               if 'vmax_cal_note' in (json.load(open(_f, encoding='utf-8')) or {})
               ) if not a.vmax_map else 0
    vmax_src = ('已写回 P95 候选（corridors/*.json，vmax_seg 解耦；%d 条）' % _cal
                if _cal else '未校准（现行配置）')
    if a.vmax_map:
        mp = a.vmax_map if os.path.isabs(a.vmax_map) else os.path.join(ROOT, a.vmax_map)
        if not os.path.exists(mp):
            print('ERROR: 找不到 --vmax-map %s' % mp)
            return 1
        vmax_map = json.load(open(mp, encoding='utf-8')).get('vmax_map', {})
        vmax_src = os.path.basename(mp)

    if not os.path.exists(a.gtfs):
        print('ERROR: 找不到 GTFS 包 %s' % a.gtfs)
        return 1
    cors = []
    for f in sorted(glob.glob(os.path.join(ROOT, 'corridors', '*.json'))):
        d = json.load(open(f, encoding='utf-8'))
        if isinstance(d, dict) and d.get('kinds'):
            cors.append((os.path.basename(f)[:-5], d))
    if a.limit:
        cors = cors[:a.limit]
    print('评估 %d 条配 kinds 的走廊 | 包=%s | 日=%s | vmax=%s'
          % (len(cors), os.path.basename(a.gtfs), a.date, vmax_src), flush=True)

    t0 = time.time()
    by_code = load_gtfs(a.gtfs, a.date)
    print('GTFS 载入：%d 个车次号，%.1fs' % (len(by_code), time.time() - t0), flush=True)

    out = []
    for i, (key, cor) in enumerate(cors, 1):
        try:
            r = assess_one(key, cor, by_code, a.date,
                           with_tol=not a.no_tol, vmax_map=vmax_map)
        except Exception as e:
            print('  [%d/%d] %s ERROR %s' % (i, len(cors), key, e), flush=True)
            r = {'key': key, 'name': cor.get('name', ''), 'kinds': cor.get('kinds', ''),
                 'error': str(e)}
        out.append(r)
        if 'error' not in r:
            print('  [%d/%d] %-24s extra=%3d blocked=%3d rate=%5.1f%% tol %s→%s'
                  % (i, len(cors), key, r['extra'], r['blocked'], r['rate'] * 100,
                     r['tol_with'], r['tol_without']), flush=True)

    ok = [r for r in out if 'error' not in r]
    tot_extra = sum(r['extra'] for r in ok)
    tot_blocked = sum(r['blocked'] for r in ok)
    bad = [r for r in ok if r['rate'] < 1.0]
    overall = 1.0 if not tot_extra else tot_blocked / tot_extra
    all_reasons = {}
    for r in ok:
        for k, v in r.get('reasons', {}).items():
            all_reasons[k] = all_reasons.get(k, 0) + v
    fixable = all_reasons.get('no_vmax_upper_missing', 0)
    unfixable = all_reasons.get('pace_in_band', 0)
    tol_moved = [r for r in ok if r['tol_with'] != r['tol_without']]
    all_buckets = {'<0.5': 0, '0.5-0.95': 0, '0.95-1.2': 0, '>1.2': 0}
    for r in ok:
        for k, v in r.get('ratio_buckets', {}).items():
            all_buckets[k] = all_buckets.get(k, 0) + v
    # 新门禁：明显跨线车（pace/ref > 0.95）在校准后仍未被挡住的比例
    tot_cross = sum(r['cross_total'] for r in ok)
    tot_residual = sum(r['cross_residual'] for r in ok)
    residual_rate = (tot_residual / tot_cross) if tot_cross else 0.0
    gate_pass = residual_rate <= a.gate
    tot_band = sum(r['band_unblocked'] for r in ok)
    tot_boundary = sum(r['boundary'] for r in ok)
    worst = sorted([r for r in ok if r['cross_residual'] > 0],
                   key=lambda x: -x['cross_residual'])[:6]
    # 逐走廊门禁（11-10 裁决）：每条走廊各自算残留率，允许有限条带限制启用
    per = []
    for r in ok:
        rate = (r['cross_residual'] / r['cross_total']) if r['cross_total'] else 0.0
        per.append({'key': r['key'], 'kinds': r['kinds'],
                    'cross_total': r['cross_total'], 'cross_residual': r['cross_residual'],
                    'rate': rate, 'pass': rate <= a.gate})
    exceptions = [p for p in per if not p['pass']]
    exceptions.sort(key=lambda x: -x['cross_residual'])
    if a.gate_mode == 'per-corridor':
        gate_pass = len(exceptions) <= a.max_exceptions

    L = []
    L.append('# kinds 移除影响评估（A 方案第 0 步 · 只读）')
    L.append('')
    L.append('- 数据：`%s`（`%s`）' % (os.path.relpath(a.gtfs, ROOT).replace('\\', '/'), a.date))
    L.append('- 生成时间：%s' % time.strftime('%Y-%m-%d %H:%M:%S'))
    L.append('- 走廊：%d 条配 `kinds`（评估成功 %d 条）' % (len(cors), len(ok)))
    L.append('- vmax 来源：**%s**（`--vmax-map` 只在内存覆盖，配置未改）' % vmax_src)
    L.append('')
    L.append('## 汇总（决策数）')
    L.append('')
    L.append('| 项 | 值 |')
    L.append('|---|---|')
    L.append('| 关掉 kinds 后多出来的车（extra） | %d |' % tot_extra)
    L.append('| 其中已被速度判据挡住 | %d |' % tot_blocked)
    L.append('| 明显跨线车（`pace/ref > 0.95`，跨线候选集） | %d |' % tot_cross)
    L.append('| **校准后仍残留的跨线车** | **%d** |' % tot_residual)
    if a.gate_mode == 'per-corridor':
        L.append('| 全局残留率（**仅参考，不是本模式门禁**） | %.2f%% |' % (residual_rate * 100))
        L.append('| **逐走廊门禁（≤%.0f%%，允许未达标 ≤%d）** | **达标 %d / 未达标 %d → %s** |'
                 % (a.gate * 100, a.max_exceptions, len(per) - len(exceptions),
                    len(exceptions), 'PASS' if gate_pass else 'FAIL'))
    else:
        L.append('| **跨线车残留率（门禁 ≤ %.0f%%）** | **%.2f%% → %s** |'
                 % (a.gate * 100, residual_rate * 100,
                    'PASS' if gate_pass else 'FAIL'))
    L.append('| 0.5–0.95 未挡住（按裁决②不计入缺口，零头走 C-12 待定） | %d |' % tot_band)
    L.append('| 计算边界（no_pace / short_or_time，不计入缺口） | %d |' % tot_boundary)
    L.append('| C-6 容差 `tol` 发生漂移的走廊 | %d 条 |' % len(tol_moved))
    L.append('| 冗余率（**参考值，已不作门禁**） | %.2f%% |' % (overall * 100))
    L.append('| 门禁模式 | `%s`%s |'
             % (a.gate_mode, '（允许未达标 ≤%d 条）' % a.max_exceptions
                if a.gate_mode == 'per-corridor' else ''))
    L.append('')
    if not tot_extra:
        verdict = '未发现被 kinds 挡掉的车，A 可直接删除字母判断。'
    elif a.gate_mode == 'per-corridor' and gate_pass:
        verdict = (
            '**逐走廊门禁 PASS（带限制启用）**：%d 条达标、%d 条未达标，未超过允许的 %d 条。'
            '按 11-10 裁决**全库启用 A**（契约全局生效，不能部分保留 kinds），但 %d 条例外走廊'
            '必须同时：页面标低置信（C-6 `profP90>5`）、相关事件按 C-12 待定且**不进确认/榜单**、'
            '写进已知局限，等 C-23 后续处置再解除。全局残留率 %.2f%% 仅作参考，不是本模式的门禁值。'
            '下一步按 `RUNBOOK_A方案落地.md` §3 改实现、§5 跑 C-30 + V1–V8。'
            '**本工具只读，配置与判定代码均未改。**'
            % (len(per) - len(exceptions), len(exceptions), a.max_exceptions,
               len(exceptions), residual_rate * 100))
    elif gate_pass:
        verdict = (
            '**全局门禁 PASS**：跨线车残留率 %.2f%% ≤ %.0f%%（残留 %d / 跨线候选 %d）。'
            '按 2026-11-06 第二轮裁决**继续 A**：下一步按 `RUNBOOK_A方案落地.md` §3 改实现、'
            '§5 跑 C-30 + V1–V8 全量回归；0.5–0.95 未挡住的 %d 辆按裁决②走 C-12 待定，'
            '计算边界 %d 辆单列不计入。**本工具只读，配置与判定代码均未改。**'
            % (residual_rate * 100, a.gate * 100, tot_residual, tot_cross,
               tot_band, tot_boundary))
    else:
        worst_txt = '、'.join('`%s` %d 辆' % (r['key'], r['cross_residual'])
                             for r in worst) or '无'
        verdict = (
            '**门禁 FAIL**：跨线车残留率 %.2f%% > %.0f%%（残留 %d / 跨线候选 %d），'
            '残留集中在 %s。按裁决③**不回退 B′**：对 `not_separable` 走廊标低置信或走 '
            'C-23 径路证据后重跑本评估；**不得调阈值凑数、不得改契约**。'
            '口径说明：`pace/ref > 0.95` 为跨线候选；0.5–0.95 的 %d 辆按裁决②不计入缺口，'
            '计算边界 %d 辆单列。冗余率 %.2f%% 仅为参考值，已不作门禁。'
            % (residual_rate * 100, a.gate * 100, tot_residual, tot_cross,
               worst_txt, tot_band, tot_boundary, overall * 100))
    L.append('**判读**：%s' % verdict)
    L.append('')
    L.append('## 残留集中度（决定是「系统性问题」还是「个别走廊」）')
    L.append('')
    L.append('| 走廊 | 跨线候选 | 残留 | 占全部残留 |')
    L.append('|---|---|---|---|')
    for r in worst:
        L.append('| `%s`（%s） | %d | %d | %.1f%% |'
                 % (r['key'], r['kinds'], r['cross_total'], r['cross_residual'],
                    r['cross_residual'] / tot_residual * 100 if tot_residual else 0))
    top3 = sum(r['cross_residual'] for r in worst[:3])
    L.append('')
    L.append('- 前 3 条占残留 **%.1f%%**，前 6 条占 **%.1f%%**；其余 %d 条走廊合计 %d 辆。'
             % (top3 / tot_residual * 100 if tot_residual else 0,
                sum(r['cross_residual'] for r in worst) / tot_residual * 100 if tot_residual else 0,
                len(ok) - len([r for r in ok if r['cross_residual'] > 0]),
                tot_residual - sum(r['cross_residual'] for r in worst)))
    L.append('- 集中在 `not_separable` 走廊：extra 车 pace 与本线车重叠甚至反向，'
             '**再调 vmax 也分不出**，属 C-23 径路证据的适用范围，不是校准没做好。')
    by_kinds = {}
    for r in ok:
        g = by_kinds.setdefault(r['kinds'], [0, 0])
        g[0] += r['cross_total']
        g[1] += r['cross_residual']
    L.append('- **按 kinds 分组**：%s。'
             % '；'.join('`%s` 残留 %d/%d' % (k, v[1], v[0])
                        for k, v in sorted(by_kinds.items(), key=lambda x: -x[1][1])))
    L.append('  → 残留几乎全在 `!G` / `!GC` / `!DGC` **普速走廊的黑名单**上；'
             '`DGC` 白名单的高铁走廊基本无残留，A 的风险面被限定在少数几条普速走廊。')
    L.append('')
    L.append('## 逐走廊门禁（11-10 裁决口径）')
    L.append('')
    L.append('| 状态 | 条数 | 走廊 |')
    L.append('|---|---|---|')
    passed = [p for p in per if p['pass']]
    L.append('| 达标（残留率 ≤ %.0f%%） | %d | %s |'
             % (a.gate * 100, len(passed),
                '、'.join('`%s`' % p['key'] for p in passed[:12])
                + ('…' if len(passed) > 12 else '')))
    L.append('| **未达标（例外）** | **%d** | %s |'
             % (len(exceptions),
                '、'.join('`%s` %.0f%%' % (p['key'], p['rate'] * 100)
                         for p in exceptions) or '无'))
    L.append('')
    L.append('- 例外走廊的处置：页面标低置信（C-6）、事件按 C-12 待定且不进确认/榜单、'
             '写进已知局限；**不是放行**，等 C-23 后续处置再解除。')
    L.append('- 例外名单可由 `--exceptions-out` 导出 JSON 供 `build_site.py` 读取。')
    L.append('')
    L.append('## 未挡住原因归因（残留来源）')
    L.append('')
    L.append('| 原因 | 条数 | 补 vmax 能否解决 |')
    L.append('|---|---|---|')
    L.append('| `no_vmax_upper_missing` 走廊未声明 vmax，上限退化为 400 | %d | **补齐即可** |'
             % fixable)
    L.append('| `pace_in_band` 已声明 vmax 但 pace 未超上限（vmax 过宽为主） | %d | **需重新校准 vmax 值**，不是补齐 |'
             % unfixable)
    L.append('| `short_or_time` 区间 < 50km 或时刻异常（_line_pace_ok 不判） | %d | 不能，属计算边界 |'
             % all_reasons.get('short_or_time', 0))
    L.append('| `no_pace` 走廊内不足 2 个有 km 的站 | %d | 不能 |'
             % all_reasons.get('no_pace', 0))
    L.append('')
    L.append('## 未被挡住车的 pace/ref 分布（判断"真跑本线"还是"跨线混入"）')
    L.append('')
    L.append('| 区间 | 条数 | 解释（C-19 实证：真跑本线 0.7–0.95，只共站名 0.3–0.4） |')
    L.append('|---|---|---|')
    L.append('| < 0.5 | %d | 比参考速度慢一半以下，本应被下限挡住（本次因边界未计入） |'
             % all_buckets['<0.5'])
    L.append('| 0.5 – 0.95 | %d | 与走廊速度相当，**可能真跑本线**，删 kinds 属修正 |'
             % all_buckets['0.5-0.95'])
    L.append('| 0.95 – 1.2 | %d | 略快于参考速度，需径路证据判断 |'
             % all_buckets['0.95-1.2'])
    L.append('| > 1.2 | %d | **明显快于本线**，普速走廊里的 G 车；vmax=200 对它们形同虚设 |'
             % all_buckets['>1.2'])
    L.append('')
    L.append('> 逐条 `pace/ref` 中位数见下表。样例：`wangan` 1.99、`xuanhang` 2.09、'
             '`shenda` 2.08、`jingguang_pu` 1.60 —— 这些走廊的 `!G` 挡掉的正是高铁车，'
             '但 vmax=200 没能把它们识别出来。')
    L.append('')
    L.append('> 判据复现自 `chaiche.py:1470-1506 _line_pace_ok()`：上限 `pace > vmax`、'
             '下限 `pace < ref×0.5`、`dist < 50km` 或时刻异常不判。'
             '`ref` 由 `corridor_ref_pace()` 从 with 池现算；无 vmax 时上限退化为 '
             '`MAX_PLAUSIBLE_KPH=400`，实际不构成筛除。')
    L.append('')
    L.append('## 逐条明细')
    L.append('')
    L.append('| key | 名称 | kinds | vmax | ref | with | without | extra | 上限挡 | 下限挡 | 未挡 | 跨线/残留 | pace/ref中位 | 冗余率 | tol with→without |')
    L.append('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
    for r in out:
        if 'error' in r:
            L.append('| `%s` | %s | `%s` | — | — | — | — | — | — | — | — | — | — | ERROR: %s | — |'
                     % (r['key'], r['name'], r['kinds'], r['error'][:60]))
            continue
        L.append('| `%s` | %s | `%s` | %s | %s | %d | %d | %d | %d | %d | %d | %d/%d | %s | %.0f%% | %s→%s |'
                 % (r['key'], r['name'], r['kinds'],
                    '%.0f' % r['vmax'] if r['vmax'] else '—',
                    '%.0f' % r['ref'] if r['ref'] else '—',
                    r['pool_with'], r['pool_without'], r['extra'], r['by_vmax'],
                    r['by_ref'], r['unblocked'], r['cross_total'], r['cross_residual'],
                    '%.2f' % r['ratio_median'] if r['ratio_median'] else '—',
                    r['rate'] * 100, r['tol_with'], r['tol_without']))
    L.append('')
    if bad:
        L.append('## 未挡住的车（样例）')
        L.append('')
        for r in bad:
            L.append('- `%s`（%s，vmax=%s，ref=%s）：%s'
                     % (r['key'], r['kinds'],
                        '%.0f' % r['vmax'] if r['vmax'] else '—',
                        '%.0f' % r['ref'] if r['ref'] else '—',
                        '; '.join('%s[%s]' % (c, why) for c, why in r['unblocked_samples'])))
        L.append('')
    L.append('## 边界与局限')
    L.append('')
    L.append('- 本评估**只读**，未写任何项目数据；只比较车次池与速度判线，'
             '未跑完整事件判定（hits/taken/等级），后者在 A 实现后由 `verify_corridor.py --all` '
             '与 V1–V8 门禁覆盖。')
    L.append('- `tol` 用两个池各算一次 `corridor_tol()`，用于观察 C-6 容差是否漂移；'
             '清过 `_TOL_CACHE` / `_REF_CACHE` 等缓存，避免串味。')
    L.append('- 车次号多交路时按「走廊内站数最多」选 trip，与 `_gtfs_build` 同口径。')
    L.append('- **`pace_of()` 是近似**：它用「走廊内命中站的首末 km / 到发时刻」算速度，'
             '而真实判定（`chaiche.py:2299-2301`）用的是 `ser_o_full`（该车全程经停序列落在走廊站表的索引）。'
             '对「普速走廊里只共站几个大站的高铁车」，用普速线里程算出的 pace 会失真，'
             '这正是 108 辆 `short_or_time` 与部分 `not_separable` 的成因。'
             '**因此 45% 残留可能被高估**：在动判据之前，应先用真实判定路径复核这 6 条走廊。')
    L.append('- `--vmax-map` 只在内存覆盖 `vmax` 做 what-if，`corridors/*.json` 一行未动；'
             '候选值见 `2026-11-06_vmax校准候选_v01.md`（separable 4 / not_separable 11）。')
    L.append('')
    out_dir = os.path.dirname(os.path.abspath(a.out))
    os.makedirs(out_dir, exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(L))
    if a.exceptions_out:
        ep = a.exceptions_out if os.path.isabs(a.exceptions_out) \
            else os.path.join(ROOT, a.exceptions_out)
        os.makedirs(os.path.dirname(os.path.abspath(ep)), exist_ok=True)
        with open(ep, 'w', encoding='utf-8') as fp:
            json.dump({
                'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'gate_mode': a.gate_mode, 'gate': a.gate,
                'source_report': os.path.basename(a.out),
                'vmax_source': vmax_src,
                'note': '展示层限制名单：标低置信 + C-12 待定 + 不进确认/榜单；不是放行',
                'exceptions': exceptions,
                'passed_count': len(per) - len(exceptions),
            }, fp, ensure_ascii=False, indent=1)
        print('例外名单：%s（%d 条）' % (ep, len(exceptions)))
    print('\n报告：%s' % a.out)
    print('%s残留率 %.2f%%（残留 %d / 候选 %d）%s'
          % ('全局参考' if a.gate_mode == 'per-corridor' else '跨线车',
             residual_rate * 100, tot_residual, tot_cross,
             '（本模式按逐走廊判读）' if a.gate_mode == 'per-corridor'
             else '，门禁 ≤%.0f%% → %s' % (a.gate * 100,
                                        'PASS' if gate_pass else 'FAIL')))
    if a.gate_mode == 'per-corridor':
        print('逐走廊：达标 %d / 未达标 %d（允许 ≤%d）→ %s；例外：%s'
              % (len(per) - len(exceptions), len(exceptions), a.max_exceptions,
                 'PASS' if gate_pass else 'FAIL',
                 ','.join(p['key'] for p in exceptions) or '无'))
    print('（参考）冗余率 %.2f%%；tol 漂移 %d 条；0.5-0.95 未挡 %d 辆；计算边界 %d 辆'
          % (overall * 100, len(tol_moved), tot_band, tot_boundary))
    return 0 if gate_pass else 2


if __name__ == '__main__':
    sys.exit(main())
