#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""eval_passtime.py — 通过时刻推算的留一法回归评估（只读、零依赖）

为什么要这个工具
----------------
`pass_times()` 的精度从来没有客观的衡量标准。2026-11-24 的算法评审提了三条「提升精度」
的建议（前后车包络约束、拆分起停附加、众数标尺），每一条都有一套说法，但谁更准没法量化。
本工具把「遮住一趟车的某个真实停站 → 用推算反推 → 与真值比」固化成可复现的回归：

    任何改动 `pass_times` / `anchor_points` / `fit_profile` / `pick_profile` 的提交，
    跑一遍就知道是变好还是变坏。

口径（改了就不可比，务必与基线一致）
------------------------------------
1. 样本：池内每趟车（**不限字头**，符合 A 方案「不依赖车次字母」）。取它的中间停站，
   要求该站所在的锚点段（相邻两个真实停靠站之间）跨 >= `--min-span` 个区间——
   跨站越多才越需要推算；站站停的车每站都有真值，遮了也测不出东西。
2. 遮站：把该站从停站序列里去掉，重算 `anchor_points` + `pass_times`，取推算到点与真实
   到点之差（正数 = 偏晚）。
3. 剖面仍用全池拟合（含目标车自己）。单趟权重 1/n_pool，泄漏可忽略（801 趟时 0.12%）。
4. 四种策略同批比较，`avg`（前/后向锚点平均）是生产实况、也是门禁主指标：
      avg  = 前/后向锚点平均        ← 现状
      prof = 纯剖面比例（不用锚点）
      fwd  = 仅前向锚点
      bwd  = 仅后向锚点
   本工具只观察、不改变生产代码路径，不写 `site/data/`、不动 `cache/`。

作为门禁
--------
    python tools/eval_passtime.py --save-baseline data/passtime_baseline_jinghu.json
    python tools/eval_passtime.py --baseline data/passtime_baseline_jinghu.json

退化判据（默认，均可用参数覆盖）：`avg` 的 P90 上升 > 0.75 分、超 3 分占比上升 > 5pp、
|偏差中位| 上升 > 0.5 分。命中任一条返回 **1**。
样本量与基线差 >20%（换了走廊集或参数）判「不可比」，返回 **2** —— 这时**不判通过**：
换了样本集之后指标本来就不可比，给 0 会让人误以为改好了。
只改文档、不动推算的提交不必跑。

用法
----
    python tools/eval_passtime.py                          # 京沪、最新 cache 日期
    python tools/eval_passtime.py --corridor jinghu hukun_hs
    python tools/eval_passtime.py --day 2026-11-23 --corridor jinghu
    python tools/eval_passtime.py --all --jobs 4           # 全部有池的走廊（较慢）
    python tools/eval_passtime.py --out-json tmp/eval.json
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)

CACHE = os.path.join(BASE, 'cache')
STRATS = ('avg', 'prof', 'fwd', 'bwd')


# ──────────────────────────── 基础 ────────────────────────────

def latest_day():
    if not os.path.isdir(CACHE):
        return None
    days = [d for d in os.listdir(CACHE) if os.path.isdir(os.path.join(CACHE, d))]
    days = [d for d in days if any(f.endswith('.json') for f in os.listdir(os.path.join(CACHE, d)))]
    return max(days) if days else None


def corridor_keys(day):
    """该日期下有池文件、且 corridors/ 里存在的走廊键（排序，保证可复现）。"""
    d = os.path.join(CACHE, day)
    if not os.path.isdir(d):
        return []
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith('.json'))


def load_pool(cor_key, day):
    path = os.path.join(CACHE, day, cor_key + '.json')
    if not os.path.exists(path):
        return None
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def orient(C, cor, stops):
    """取与站表同向的经停序列；反向车用镜像走廊，保证索引递增。"""
    ser = C.stop_series(cor, stops)
    if len(ser) >= 3:
        return cor, ser
    m = C.mirror_cor(cor)
    ser = C.stop_series(m, stops)
    if len(ser) >= 3:
        return m, ser
    return cor, None


# ──────────────────────────── 单个样本 ────────────────────────────

def eval_train(C, cor, pool, gsub, prof, code, ser, opts):
    """遮住该车每个合法中间站，返回 [(车次, 站名, 真值, avg, fwd, bwd, prof), ...]。

    2026-11-29 Step 1 修正（消除双重失真）：
      1. 默认从供体池 gsub 中剔除目标车 code 自身（消除 17.4% 因果自泄漏），
         可用 --allow-self-leak 复现历史旧口径；
      2. 默认采用物理非停对齐口径（--phys-align，扣除被遮站 dwell_j + c_true，
         以 a_j - c_true/2 为无停通过真值），消除后向腿天然叠 dwell_j+c/2 的幻觉；
         可用 --raw-stop 切回原停站到点口径做历史对比。
    """
    out = []
    picked = 0
    sub_on, _ = C.online_train(cor, pool, gsub)
    gsub_use = sub_on if opts.get('allow_self_leak') else {
        k: v for k, v in (sub_on or {}).items() if k != code
    }
    phys = not opts.get('raw_stop')
    c_true = float(opts.get('c_true', 4.0))
    # 预先收集本车需要留一评估的跨度集合，加速 med_ex12_c 稀疏表构建
    nspans = set()
    for j in range(1, len(ser) - 1):
        i0, i1 = ser[j - 1][0], ser[j + 1][0]
        if (i1 - i0) >= opts['min_span']:
            nspans.add((i0, i1))
    if not nspans:
        return out
    med_tbl = C.build_med_ratio_table(cor, gsub_use, prof, needed_spans=nspans)
    for j in range(1, len(ser) - 1):
        i0, _, d0, _, _ = ser[j - 1]
        i_j, a_j, d_j, dw_j, nm = ser[j]
        i1, a1, _, _, _ = ser[j + 1]
        if (i1 - i0) < opts['min_span']:        # 锚点段太短，遮了也测不出推算能力
            continue
        if phys:
            shift = dw_j + c_true
            if (a1 - shift) <= d0 + 1.0:
                continue
            ser2 = (list(ser[:j])
                    + [(s[0], s[1] - shift, s[2] - shift, s[3], s[4]) for s in ser[j + 1:]])
            truth = a_j - c_true / 2.0
        else:
            ser2 = ser[:j] + ser[j + 1:]
            truth = a_j
        pt_avg = C.pass_times(cor, ser2, prof, med_tbl)
        t_avg = (pt_avg.get(i_j) or {}).get('arr')
        if t_avg is None:
            continue
        pt_p = C.pass_times(cor, ser2, prof, {})
        out.append((code, nm, truth, t_avg, None, None,
                    (pt_p.get(i_j) or {}).get('arr')))
        picked += 1
        if picked >= opts['per_train']:
            break
    return out


def eval_corridor(cor_key, day, opts):
    """一条走廊的全部样本。返回 (cor_key, rows, 趟数, 备注)。"""
    import chaiche as C                      # worker 里也要自己 import

    pool_payload = load_pool(cor_key, day)
    if not pool_payload:
        return cor_key, [], 0, '无池文件'
    pool = pool_payload.get('stops') or {}
    cors = C.load_corridors()
    if cor_key not in cors:
        return cor_key, [], 0, 'corridors 里没有这条'
    cor0 = dict(cors[cor_key], _key=cor_key, _pool_day=day)

    rows, n_train = [], 0
    n_cand = 0
    for code in sorted(pool):
        if n_train >= opts['max_trains']:
            break
        cor, ser = orient(C, cor0, pool[code])
        if not ser or len(ser) < 4:
            continue
        cor = dict(cor, _key=cor_key, _pool_day=day)
        # 至少有一个中间站的锚点段够长，才值得拟合剖面
        spans = [ser[j + 1][0] - ser[j - 1][0] for j in range(1, len(ser) - 1)]
        if not spans or max(spans) < opts['min_span']:
            continue
        n_cand += 1
        try:
            _g, gsub, prof = C.profile_cached(cor, pool, code)
        except Exception as e:                # 单趟失败如实跳过，不拖垮整条走廊
            return cor_key, rows, n_train, '取剖面失败: %s' % e
        if not prof:
            continue
        got = eval_train(C, cor, pool, gsub, prof, code, ser, opts)
        if got:
            rows.extend(got)
            n_train += 1
    reason = '' if rows else (
        '池内没有经停 ≥4 站且锚点段跨 ≥%d 站的车（短走廊/枢纽联络段常见）' % opts['min_span']
        if n_cand == 0 else '%d 趟候选车全部推算失败' % n_cand)
    return cor_key, rows, n_train, reason


# ──────────────────────────── 统计 ────────────────────────────

def stat(errs):
    e = [x for x in errs if x is not None]
    n = len(e)
    if not n:
        return {'n': 0, 'p50': None, 'p90': None, 'max': None, 'bias': None, 'hit3': None}
    ae = sorted(abs(x) for x in e)
    return {
        'n': n,
        'p50': round(ae[n // 2], 2),
        'p90': round(ae[min(n - 1, int(n * 0.9))], 2),
        'max': round(ae[-1], 2),
        'bias': round(sorted(e)[n // 2], 2),
        # 3 分 = chaiche.EDGE_TOL（C-6 的容差上限）。判定层翻转就在这个量级，
        # 所以「超 3 分占比」比 P90 更贴近实际风险。
        'hit3': round(100.0 * sum(1 for x in ae if x > 3) / n, 1),
    }


def summarize(rows):
    """rows -> {策略: 统计}。第 3 列是真值，3..6 列是四种策略的推算值。"""
    idx = {'avg': 3, 'fwd': 4, 'bwd': 5, 'prof': 6}
    return {k: stat([r[i] - r[2] if r[i] is not None else None for r in rows])
            for k, i in idx.items()}


def fmt_table(title, s):
    lines = ['%s' % title,
             '%-6s %5s %8s %8s %8s %8s %8s' % ('策略', 'n', '|误差|P50', 'P90', 'max', '偏差', '超3分')]
    for k in STRATS:
        v = s.get(k) or {}
        if not v.get('n'):
            lines.append('%-6s %5s %8s %8s %8s %8s %8s' % (k, 0, '-', '-', '-', '-', '-'))
            continue
        lines.append('%-6s %5d %8.2f %8.2f %8.2f %+8.2f %7.1f%%'
                     % (k, v['n'], v['p50'], v['p90'], v['max'], v['bias'], v['hit3']))
    return '\n'.join(lines)


# ──────────────────────────── 门禁 ────────────────────────────

def gate(base, cur, opts):
    """比对基线，返回 (rc, [说明...])。rc: 0 未退化 / 1 退化 / 2 不可比。只看 avg（生产实况）。

    样本口径不一致时**不判通过**：换了走廊集或参数再比，指标本来就没有可比性，
    这时给 0 会让人以为改好了（实测只看京沪的 P90 9.50→5.50 就是个假「改善」）。
    """
    b = (base.get('strategies') or {}).get('avg') or {}
    c = (cur.get('strategies') or {}).get('avg') or {}
    if not b.get('n') or not c.get('n'):
        return 2, ['基线或本次没有 avg 样本，无法比对']

    bm, cm = base.get('meta') or {}, cur.get('meta') or {}
    msgs = []
    bn, cn = b['n'], c['n']
    drift = 100.0 * abs(cn - bn) / bn if bn else 0.0
    if drift > opts['max_n_drift']:
        msgs.append('❌ 样本量 %d → %d（差 %.0f%% > %.0f%%）：口径变了，不可比'
                    % (bn, cn, drift, opts['max_n_drift']))
        msgs.append('   基线走廊集 = %s；本次 = %s'
                    % (','.join(bm.get('corridors') or []) or '?',
                       ','.join(cm.get('corridors') or []) or '?'))
        msgs.append('   请用与基线相同的 --corridor 集重跑；确实要换口径就用 --save-baseline 重建基线')
        return 2, msgs
    if bm.get('day') != cm.get('day'):
        msgs.append('⚠ 基线池日期 %s ≠ 本次 %s：图定变了，只能看趋势'
                    % (bm.get('day'), cm.get('day')))

    bad = False
    checks = [
        ('P90', b['p90'], c['p90'], opts['max_p90_rise'], '分'),
        ('超3分占比', b['hit3'], c['hit3'], opts['max_hit3_rise'], 'pp'),
        ('|偏差中位|', abs(b['bias']), abs(c['bias']), opts['max_bias_rise'], '分'),
    ]
    for name, bv, cv, lim, unit in checks:
        d = cv - bv
        flag = d > lim
        bad = bad or flag
        msgs.append('%s %s %.2f → %.2f（变化 %+.2f%s，上限 +%.2f）%s'
                    % ('❌' if flag else '✅', name, bv, cv, d, unit, lim,
                       ' 退化' if flag else ''))
    return (1 if bad else 0), msgs


# ──────────────────────────── 主流程 ────────────────────────────

def main():
    ap = argparse.ArgumentParser(description='通过时刻推算的留一法回归评估（只读）')
    ap.add_argument('--corridor', nargs='*', default=None, help='走廊键，可多个；默认 jinghu')
    ap.add_argument('--all', action='store_true', help='该日期下所有有池的走廊')
    ap.add_argument('--day', default=None, help='池日期，默认取 cache 里最新')
    ap.add_argument('--max-trains', type=int, default=30, help='每走廊最多取几趟车（默认 30）')
    ap.add_argument('--min-span', type=int, default=3, help='锚点段最小跨度（站索引差，默认 3）')
    ap.add_argument('--per-train', type=int, default=4, help='每趟车最多遮几个站（默认 4）')
    ap.add_argument('--jobs', type=int, default=1, help='并行进程数（默认 1；--all 建议 4）')
    ap.add_argument('--out-json', default=None, help='把结果写成 JSON')
    ap.add_argument('--baseline', default=None, help='与基线 JSON 比对，退化返回 1')
    ap.add_argument('--save-baseline', default=None, help='把本次结果存为基线 JSON')
    ap.add_argument('--max-p90-rise', type=float, default=0.75, help='P90 允许上升幅度（分）')
    ap.add_argument('--max-hit3-rise', type=float, default=5.0, help='超3分占比允许上升（pp）')
    ap.add_argument('--max-bias-rise', type=float, default=0.5, help='|偏差中位| 允许上升（分）')
    ap.add_argument('--max-n-drift', type=float, default=20.0,
                    help='样本量与基线的允许差异（%%，超出即判「不可比」，默认 20）')
    ap.add_argument('--allow-self-leak', action='store_true',
                    help='允许供体池保留目标车自身（仅用于复现历史旧口径）')
    ap.add_argument('--raw-stop', action='store_true',
                    help='使用原始停站到点口径（不做 dwell_j+c_true 物理非停对齐）')
    ap.add_argument('--c-true', type=float, default=4.0,
                    help='物理非停对齐假设的单次起停附加时分（默认 4.0 分）')
    ap.add_argument('--b2', action='store_true',
                    help='附跑无假设第二门禁：真实非停通过唯一长停待避窗入窗率（B2）')
    a = ap.parse_args()

    day = a.day or latest_day()
    if not day:
        print('找不到 cache 日期，请用 --day 指定')
        return 2
    if not os.path.isdir(os.path.join(CACHE, day)):
        print('cache/%s 不存在' % day)
        return 2

    if a.all:
        keys = corridor_keys(day)
    else:
        keys = a.corridor or ['jinghu']
    if not keys:
        print('cache/%s 下没有池文件' % day)
        return 2

    opts = {'max_trains': a.max_trains, 'min_span': a.min_span, 'per_train': a.per_train,
            'allow_self_leak': a.allow_self_leak, 'raw_stop': a.raw_stop, 'c_true': a.c_true}
    t0 = time.time()
    jobs = [(k, day, opts) for k in keys]
    results = []
    if a.jobs > 1 and len(jobs) > 1:
        import multiprocessing as mp
        with mp.Pool(min(a.jobs, len(jobs))) as pool:
            for r in pool.imap_unordered(_worker, jobs):
                results.append(r)
                if r[1]:
                    print('  [%s] %d 站 / %d 趟' % (r[0], len(r[1]), r[2]))
    else:
        for jb in jobs:
            r = _worker(jb)
            results.append(r)
            if r[1]:
                print('  [%s] %d 站 / %d 趟' % (r[0], len(r[1]), r[2]))
    results.sort(key=lambda x: x[0])

    all_rows = [row for r in results for row in r[1]]
    per_cor = {r[0]: summarize(r[1]) for r in results if r[1]}
    cur = {
        'meta': {
            'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'day': day,
            'corridors': keys,
            'n_stops': len(all_rows),
            'n_trains': sum(r[2] for r in results),
            'elapsed_s': round(time.time() - t0, 1),
            'params': opts,
            'rule': '留一法：遮住真实中间停站，重算 anchor_points + pass_times，与真值比',
        },
        'strategies': summarize(all_rows),
        'per_corridor': per_cor,
    }

    print()
    print('池日期 %s ｜ 走廊 %d 条 ｜ 样本 %d 站 / %d 趟 ｜ 用时 %.1fs'
          % (day, len(keys), len(all_rows), cur['meta']['n_trains'], cur['meta']['elapsed_s']))
    if len(keys) > 1:
        for r in results:
            if not r[1]:
                print('  [%s] 跳过：%s' % (r[0], r[3] or '无样本'))
    print()
    print(fmt_table('合计（趋势看 P90 与偏差，正数=推算偏晚）', cur['strategies']))
    if a.b2:
        b2_tot = b2_in = b2_le3 = 0
        for k in keys:
            t_, i_, l_ = eval_b2_corridor(k, day)
            b2_tot += t_; b2_in += i_; b2_le3 += l_
        cur['b2'] = {
            'n': b2_tot,
            'in_win_pct': round(100.0 * b2_in / b2_tot, 2) if b2_tot else None,
            'le3_pct': round(100.0 * b2_le3 / b2_tot, 2) if b2_tot else None,
        }
        if b2_tot:
            print('\nB2 真实非停唯一待避窗（无假设门禁）：n=%d ｜ 入窗 %.2f%% ｜ ≥-3分 %.2f%%'
                  % (b2_tot, cur['b2']['in_win_pct'], cur['b2']['le3_pct']))
    if len(keys) <= 6 and per_cor:
        for k in keys:
            if k in per_cor:
                print()
                print(fmt_table('走廊 %s' % k, per_cor[k]))

    if a.out_json:
        with open(a.out_json, 'w', encoding='utf-8') as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        print('\n写入 %s' % a.out_json)
    if a.save_baseline:
        with open(a.save_baseline, 'w', encoding='utf-8') as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        print('写入基线 %s' % a.save_baseline)

    if a.baseline:
        with open(a.baseline, encoding='utf-8') as f:
            base = json.load(f)
        bad, msgs = gate(base, cur, {'max_p90_rise': a.max_p90_rise,
                                     'max_hit3_rise': a.max_hit3_rise,
                                     'max_bias_rise': a.max_bias_rise,
                                     'max_n_drift': a.max_n_drift})
        print('\n门禁（对比 %s）' % a.baseline)
        for m in msgs:
            print('  ' + m)
        return bad
    return 0


def eval_b2_corridor(cor_key, day):
    """无假设第二门禁（B2）：真实非停通过唯一长停待避窗入窗率。

    在同向在线车对 (fast, slow) 中，找相邻共同停站 (c0, c1) 满足严格区间倒挂
    (dep_slow(c0) < dep_fast(c0) 且 arr_slow(c1) > arr_fast(c1))，且 slow 在 (c0, c1)
    内有且仅有 1 个 >=5 分停站 i、fast 不停 i，检验 fast 推算通过时刻是否落入窗内及 ±3 分内。
    """
    import chaiche as C
    pool_payload = load_pool(cor_key, day)
    if not pool_payload:
        return 0, 0, 0
    pool = pool_payload.get('stops') or {}
    cors = C.load_corridors()
    if cor_key not in cors:
        return 0, 0, 0
    cor0 = dict(cors[cor_key], _key=cor_key, _pool_day=day)
    cor_names = {s['name'] for s in cor0['stations']}
    line_extra = C.corridor_line_extra(cor0)
    ref = C.corridor_ref_pace(cor0, pool)
    tot = in_win = le3 = 0
    for cor in (cor0, C.mirror_cor(cor0)):
        online = {}
        for code, st in pool.items():
            if not C._cor_dir_ok(cor, st):
                continue
            ser = C.stop_series(cor, st)
            if len(ser) < 2:
                continue
            if not C._line_pace_ok(cor, ser, ref, st, cor_names, line_extra):
                continue
            online[code] = (st, ser, {s[0]: s for s in ser})
        codes = sorted(online)
        pt_cache = {}
        for f_code in codes:
            f_st, f_ser, f_map = online[f_code]
            for s_code in codes:
                if s_code == f_code:
                    continue
                s_st, s_ser, s_map = online[s_code]
                common = sorted(set(f_map) & set(s_map))
                if len(common) < 2:
                    continue
                # 简单日对齐
                df0 = f_map[common[0]][1] - s_map[common[0]][1]
                sh = int((df0 + 720.0) // 1440.0) * 1440.0 if abs(df0) > 720 else 0.0
                for k in range(len(common) - 1):
                    c0, c1 = common[k], common[k + 1]
                    if not (s_map[c0][2] + sh < f_map[c0][2] and s_map[c1][1] + sh > f_map[c1][1]):
                        continue
                    waits = [s for s in s_ser if c0 < s[0] < c1 and s[3] >= C.MIN_DWELL_FOR_WAIT]
                    if len(waits) != 1:
                        continue
                    wi = waits[0][0]
                    if wi in f_map:
                        continue
                    if f_code not in pt_cache:
                        pt_cache[f_code] = C.same_source_pt(cor, pool, f_code)
                    pt_f = pt_cache[f_code]
                    if not pt_f or wi not in pt_f:
                        continue
                    t_est = pt_f[wi]['arr']
                    wa, wd = waits[0][1] + sh, waits[0][2] + sh
                    margin = min(t_est - wa, wd - t_est)
                    tot += 1
                    if margin >= 0:
                        in_win += 1
                    if margin >= -3.0:
                        le3 += 1
    return tot, in_win, le3


def _worker(job):
    cor_key, day, opts = job
    return eval_corridor(cor_key, day, opts)


if __name__ == '__main__':
    try:
        import multiprocessing as _mp
        _mp.freeze_support()
    except Exception:
        pass
    sys.exit(main())
