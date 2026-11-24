# -*- coding: utf-8 -*-
"""补线夜间批次驱动：按队列逐条建走廊 → 建池 → 验收 → 记账，失败自动回滚。

用法：
    python tools/night_batch.py --dry-run        # 只打印将要执行的命令，不动文件
    python tools/night_batch.py                  # 跑整批（第一批 5 条）
    python tools/night_batch.py --batch 2        # 只跑第二批
    python tools/night_batch.py --only hejiu     # 只跑某一条
    python tools/night_batch.py --reset          # 清空台账（不删走廊）

设计约束（与 TASK_补线_夜间批次_2026-10-30.md 一致）：
  · 只写 corridors/<key>.json、cache/<date>/<key>.json、tmp/ 下两个文件
  · 不调用任何网络；建池一律 --from-gtfs
  · 验收非 PASS → 删掉本条产物，记 FAILED，继续下一条
  · 任何一步异常都不影响后续条目
"""
import json
import os
import re
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATE = '2026-10-27'
PY = sys.executable
STATE = os.path.join(BASE, 'tmp', 'night_state.json')
REPORT = os.path.join(BASE, 'tmp', 'night_report.md')

# (key, 官方线名, 中文名, 类型)  类型 hs=客专（kinds=DGC）  pu=普速（vmax=200）
BATCH1 = [
    ('hefu_beng', '合蚌高速线', '合蚌高铁', 'hs'),
    ('hejiu', '合九线', '合九线', 'pu'),
    ('jinggang_changgan', '京港高速线昌赣段', '京港高铁昌赣段', 'hs'),
    ('husutong', '沪苏通线', '沪苏通线', 'hs'),
    ('zhangda', '张大客专线', '张大客专', 'hs'),
]
BATCH2 = [
    ('liunan', '柳南客专线', '柳南客专', 'hs'),
    ('wangan', '皖赣线', '皖赣线', 'pu'),
    ('weirong', '潍荣高速线', '潍荣高铁', 'hs'),
    ('jiaoji', '胶济线', '胶济线', 'pu'),
    ('xulian', '徐连高速线', '徐连高铁', 'hs'),
]


def run(args, timeout=1800):
    p = subprocess.run(args, cwd=BASE, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=timeout)
    return p.returncode, (p.stdout or b'').decode('utf-8', 'replace')


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding='utf-8'))
    return {'date': DATE, 'rows': []}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def apply_cfg(key, mode):
    """按类型写车种字段。hs → kinds=DGC；pu → vmax=200。"""
    p = os.path.join(BASE, 'corridors', key + '.json')
    d = json.load(open(p, encoding='utf-8'))
    if mode == 'pu':
        d['vmax'] = 200
        d.pop('kinds', None)
    else:
        d['kinds'] = 'DGC'
        d.pop('vmax', None)
    json.dump(d, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def rollback(key):
    for p in (os.path.join(BASE, 'corridors', key + '.json'),
              os.path.join(BASE, 'cache', DATE, key + '.json'),
              os.path.join(BASE, 'corridors', '_estimated', key + '.json')):
        if os.path.exists(p):
            os.remove(p)


def parse_add(out):
    """hefu_beng  合蚌高铁      5 站  全长    132 km  剔除 0 站  单调性:OK"""
    m = re.search(r'(\d+)\s*站\s+全长\s*(-?[\d.]+)\s*km\s+剔除\s*(\d+)\s*站\s+单调性:(\S+)', out)
    if not m:
        return None
    return {'stations': int(m.group(1)), 'km': float(m.group(2)),
            'dropped': int(m.group(3)), 'mono': m.group(4)}


def parse_warm(out):
    m = re.search(r'收入\s*(\d+)\s*趟', out)
    return int(m.group(1)) if m else None


def parse_verdict(out):
    """返回 (结论, 失败行列表)。结论 ∈ PASS / PASS(有提示) / FAIL / None"""
    concl = None
    for line in out.splitlines():
        if '**结论' in line:
            if 'FAIL' in line:
                concl = 'FAIL'
            elif 'PASS' in line:
                concl = 'PASS' if '提示' not in line else 'PASS(提示)'
            break
    bad = [l.strip() for l in out.splitlines() if l.strip().startswith('- ❌')]
    note = [l.strip() for l in out.splitlines() if l.strip().startswith('- ⚠️')]
    return concl, bad, note


def run_one(item, st, dry):
    key, line, name, mode = item
    print('\n=== %s / %s (%s) ===' % (key, line, '客专' if mode == 'hs' else '普速'))
    if dry:
        print('  would: import_lines --add %s %s --name %s' % (key, line, name))
        print('  would: set %s' % ('kinds=DGC' if mode == 'hs' else 'vmax=200'))
        print('  would: warm %s --from-gtfs --date %s' % (key, DATE))
        print('  would: verify_corridor %s --date %s' % (key, DATE))
        return

    row = {'key': key, 'line': line, 'name': name, 'mode': mode,
           'stations': None, 'pool': None, 'verdict': None,
           'status': 'FAILED', 'note': ''}

    # 1) 建走廊
    rc, out = run([PY, 'import_lines.py', '--add', key, line, '--name', name])
    info = parse_add(out)
    print('  [add] rc=%d %s' % (rc, (info or out.strip().splitlines()[-1:])))
    if rc != 0 or not info:
        row['note'] = 'import_lines 失败：' + out.strip().splitlines()[-1][:120]
        st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
        save_state(st)
        return
    row['stations'] = info['stations']
    if info['mono'] != 'OK':
        row['status'] = 'FAILED'
        row['note'] = '里程非单调，已回滚'
        rollback(key)
        st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
        save_state(st)
        print('  [x] 里程非单调，回滚')
        return
    if info['stations'] < 5:
        row['status'] = 'STATION_SHORT'
        row['note'] = '剔除后 %d 站（官方 %d 站，剔除 %d）' % (
            info['stations'], info['stations'] + info['dropped'], info['dropped'])
        rollback(key)
        st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
        save_state(st)
        print('  [x] 站数 %d < 5，回滚' % info['stations'])
        return

    # 2) 车种配置
    apply_cfg(key, mode)

    # 3) 建池（离线）
    rc, out = run([PY, 'chaiche.py', 'warm', key, '--from-gtfs', '--date', DATE])
    n = parse_warm(out)
    row['pool'] = n
    print('  [warm] rc=%d 收入 %s 趟' % (rc, n))
    if rc != 0 or n is None:
        row['note'] = 'warm 失败：' + out.strip().splitlines()[-1][:120]
        rollback(key)
        st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
        save_state(st)
        return
    if n < 20:
        row['status'] = 'TOO_SMALL'
        row['note'] = '池内仅 %d 趟' % n
        rollback(key)
        st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
        save_state(st)
        print('  [x] 池太小，回滚')
        return

    # 4) 验收
    rc, out = run([PY, 'verify_corridor.py', key, '--date', DATE])
    concl, bad, note = parse_verdict(out)
    row['verdict'] = concl
    print('  [verify] %s  %s' % (concl, bad[:2]))
    if concl == 'FAIL':
        row['status'] = 'FAILED'
        row['note'] = '；'.join(bad[:2])[:200] or '验收 FAIL'
        rollback(key)
    else:
        cov_only = any('没有踩点' in x for x in note)
        row['status'] = 'COVERAGE_ONLY' if cov_only else 'DONE'
        row['note'] = ('无踩点（连接线正常）' if cov_only else '') + \
                      ('；' + '；'.join(n[:60] for n in note[:1]) if note and not cov_only else '')
    st['rows'] = [r for r in st['rows'] if r['key'] != key] + [row]
    save_state(st)


def write_report(st):
    rows = st['rows']
    lines = ['# 补线夜间批次报告（%s）' % st.get('date', DATE), '',
             '| # | key | 线名 | 可用站 | 池 | 结论 | 状态 | 备注 |',
             '|---|---|---|---|---|---|---|---|']
    for i, r in enumerate(rows, 1):
        lines.append('| %d | %s | %s | %s | %s | %s | %s | %s |' % (
            i, r['key'], r['name'], r.get('stations') or '-', r.get('pool') or '-',
            r.get('verdict') or '-', r['status'], r.get('note') or ''))
    done = [r for r in rows if r['status'] in ('DONE', 'COVERAGE_ONLY')]
    lines += ['', '完成 %d 条 / 共 %d 条。' % (len(done), len(rows)), '',
              '> 缺口对比与两端对账请按工单 §9 手动跑一次（build_site → scan_gaps → verify_site → verify_corridor --all）。']
    os.makedirs(os.path.dirname(REPORT), exist_ok=True)
    with open(REPORT, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(lines) + '\n')
    print('\n报告已写入 %s' % REPORT)


def main():
    argv = sys.argv[1:]
    dry = '--dry-run' in argv
    batch = 1
    if '--batch' in argv:
        batch = int(argv[argv.index('--batch') + 1])
    only = None
    if '--only' in argv:
        only = argv[argv.index('--only') + 1]

    st = load_state()
    if '--reset' in argv:
        st = {'date': DATE, 'rows': []}
        save_state(st)
        print('台账已清空')
        return

    queue = BATCH1 if batch == 1 else BATCH2
    if only:
        queue = [x for x in queue if x[0] == only]
        if not queue:
            print('队列里没有 %s' % only)
            return

    for item in queue:
        try:
            run_one(item, st, dry)
        except Exception as e:            # 单条异常不拖累整批
            print('  [!] %s 异常：%s' % (item[0], e))
            st['rows'] = [r for r in st['rows'] if r['key'] != item[0]] + [{
                'key': item[0], 'line': item[1], 'name': item[2], 'mode': item[3],
                'stations': None, 'pool': None, 'verdict': None,
                'status': 'FAILED', 'note': '异常：%s' % e}]
            save_state(st)
            rollback(item[0])

    write_report(st) if not dry else print('\n（空跑，不写报告、不动文件）')


if __name__ == '__main__':
    main()
