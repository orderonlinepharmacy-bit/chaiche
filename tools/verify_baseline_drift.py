#!/usr/bin/env python
"""切换后对账：把新采的基线数字与已固化的新口径基线比对，超阈值即拒绝放行。

方案 A §五③。每日任务在完整重建链跑完、发布之前调用；退出码非 0 时任务必须
回退 site/data 到上一版、不写 accepted、不发布。

比对项（阈值读 data/cutover_state.json，默认 5% / 1.5pp）：
    · 判定事件数漂移 ≤ drift_event_pct
    · 时刻表确认率漂移 ≤ drift_confirm_pp
    · 走廊数 / 站表条目 / 去重站名 / 官方线路数 不变

用法：
    node tools/collect_baseline.js --out data/baseline_numbers_latest.json --label 切换后重采
    python tools/verify_baseline_drift.py --current data/baseline_numbers_latest.json
    python tools/verify_baseline_drift.py --current ... --json

零依赖，只读（除可选 --out-json）。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, 'data', 'cutover_state.json')
BASELINE = os.path.join(ROOT, '2026-11-06_基线数字_新口径_v01.json')


def load(p):
    with open(p if os.path.isabs(p) else os.path.join(ROOT, p), encoding='utf-8') as f:
        return json.load(f)


def event_nums(d):
    e = d['events']
    tot = float(e['hits_plus_weak'])
    conf = float(e['hits_confirmed'])
    return tot, conf, (100.0 * conf / tot if tot else 0.0)


def main():
    ap = argparse.ArgumentParser(description='切换后基线漂移对账（方案 A）')
    ap.add_argument('--current', default='data/baseline_numbers_latest.json')
    ap.add_argument('--baseline', default=BASELINE)
    ap.add_argument('--state', default=STATE)
    ap.add_argument('--out-json')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    try:
        cur, base = load(a.current), load(a.baseline)
        state = load(a.state)
    except (OSError, ValueError) as e:
        print('ERROR: 读取失败 %s' % e)
        return 1

    p_event = float(state.get('drift_event_pct', 5.0))
    p_conf = float(state.get('drift_confirm_pp', 1.5))
    b_tot, b_conf, b_rate = event_nums(base)
    c_tot, c_conf, c_rate = event_nums(cur)
    d_event = abs(c_tot - b_tot) / b_tot * 100.0 if b_tot else 999.0
    d_rate = abs(c_rate - b_rate)

    checks = []

    def add(name, ok, detail, limit):
        checks.append({'name': name, 'ok': bool(ok), 'detail': detail, 'limit': limit})

    add('判定事件数漂移', d_event <= p_event,
        '%.0f → %.0f（%.2f%%）' % (b_tot, c_tot, d_event), '≤ %.1f%%' % p_event)
    add('时刻表确认率漂移', d_rate <= p_conf,
        '%.2f%% → %.2f%%（%.2fpp）' % (b_rate, c_rate, d_rate), '≤ %.1fpp' % p_conf)
    for key, label in (('corridors', '走廊数'),
                       ('station_rows', '站表条目'),
                       ('unique_station_names', '去重站名'),
                       ('official_lines', '官方线路数')):
        bv, cv = base.get(key), cur.get(key)
        add(label + '不变', bv == cv, '%s → %s' % (bv, cv), '相等')

    ok = all(c['ok'] for c in checks)
    out = {'ok': ok, 'checks': checks,
           'baseline': os.path.basename(a.baseline),
           'current': os.path.basename(a.current),
           'params': {'drift_event_pct': p_event, 'drift_confirm_pp': p_conf}}

    print('切换后基线对账 | %s vs %s' % (out['current'], out['baseline']))
    for c in checks:
        print('  [%s] %-18s %-34s 门槛 %s' %
              ('PASS' if c['ok'] else 'FAIL', c['name'], c['detail'], c['limit']))
    print('结论：%s' % ('PASS — 漂移可控，可写 accepted 并进入发布待确认'
                       if ok else 'FAIL — 必须回退 site/data，不写 accepted、不发布'))
    if a.out_json:
        p = a.out_json if os.path.isabs(a.out_json) else os.path.join(ROOT, a.out_json)
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
            f.write('\n')
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    return 0 if ok else 2


if __name__ == '__main__':
    sys.exit(main())
