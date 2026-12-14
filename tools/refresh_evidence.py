#!/usr/bin/env python
"""刷新门禁证据：把「这一轮」的真检查结果写成 check_cutover_readiness 认的格式。

为什么需要它：readiness 的 C6/C8 读的是磁盘上的证据文件（门禁复核报告 + 四份
回归日志）。过去没有固定入口重生成它们，2026-11-06 之后池子重建了三次，C6/C8
仍拿 11-06 的旧文件报绿。2026-11-24 给证据加了新鲜度上限（默认 3 天），于是
必须有一条正经的刷新路径。

干的四件事（都是真跑，不是补个 PASS 字样）：
  1. python verify_corridor.py --all   → tmp/verify_all_decouple.log
  2. node verify_site.js               → tmp/verify_site_final_vmax.log
  3. python tools/check_c30.py         → tmp/r_G54_vmax.md
  4. node tools/smoke_render.js        → tmp/smoke_final_vmax.log
再跑一次门禁，把结论写成 `<今天>_门禁复核_v01.md`（C6 按 mtime 取最新）。

用法：
    python tools/refresh_evidence.py                # 全跑（约 12 分钟）
    python tools/refresh_evidence.py --skip-110     # 只刷快的三项（约 1 分钟）
    python tools/refresh_evidence.py --dry-run      # 只打印将执行的命令
退出码：0 全部 PASS；1 有 FAIL；2 参数/环境错误。
零依赖，只用标准库。
"""
import argparse
import datetime
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUB_ENV = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')


def run(cmd, out_path, label):
    print('▶ %s' % label, flush=True)
    print('  $ %s' % ' '.join(cmd), flush=True)
    with open(out_path, 'w', encoding='utf-8', errors='replace') as f:
        p = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                           text=True, encoding='utf-8', errors='replace',
                           env=SUB_ENV)
    print('  → rc=%d  %s（%d 字节）' % (
        p.returncode, os.path.relpath(out_path, ROOT),
        os.path.getsize(out_path) if os.path.exists(out_path) else 0), flush=True)
    return p.returncode


def main():
    ap = argparse.ArgumentParser(description='刷新门禁证据（真跑检查）')
    ap.add_argument('--skip-110', action='store_true', help='跳过全走廊验收（慢）')
    ap.add_argument('--date', default=None, help='保留参数（兼容旧调用；C-30 由 check_c30.py 内部固定）')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    py = sys.executable
    node = shutil.which('node') or r'C:\PROGRA~1\nodejs\node.exe'
    jobs = [
        ('全走廊验收', [py, 'verify_corridor.py', '--all'],
         'tmp/verify_all_decouple.log', not a.skip_110),
        ('两端对账', [node, 'verify_site.js'],
         'tmp/verify_site_final_vmax.log', True),
        ('C-30 G54 门禁', [py, 'tools/check_c30.py'],
         'tmp/r_G54_vmax.md', True),
        ('渲染冒烟', [node, 'tools/smoke_render.js'],
         'tmp/smoke_final_vmax.log', True),
    ]

    if a.dry_run:
        for label, cmd, out, on in jobs:
            if on:
                print('[%s] %s  → %s' % (label, ' '.join(cmd), out or ''))
        print('[门禁复核] %s tools/check_cutover_guard.py → <今天>_门禁复核_v01.md' % py)
        return 0

    fails = []
    for label, cmd, out, on in jobs:
        if not on:
            print('… 跳过 %s' % label, flush=True)
            continue
        path = os.path.join(ROOT, out)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rc = run(cmd, path, label)
        if rc != 0:
            fails.append(label)

    # 门禁复核报告：C6 按 mtime 取最新，文件名带今天日期
    rep = os.path.join(ROOT, '%s_门禁复核_v01.md' % datetime.date.today().isoformat())
    print('▶ 门禁复核 → %s' % os.path.basename(rep), flush=True)
    g = subprocess.run([py, os.path.join(ROOT, 'tools', 'check_cutover_guard.py'),
                        '--verify-baseline'], cwd=ROOT, text=True,
                       encoding='utf-8', errors='replace', capture_output=True,
                       env=SUB_ENV)
    verdict = 'PASS' if g.returncode == 0 else 'FAIL'
    with open(rep, 'w', encoding='utf-8') as f:
        f.write('# 门禁复核（%s）\n\n' % datetime.datetime.now().isoformat(timespec='seconds'))
        f.write('- 命令：`python tools/check_cutover_guard.py --verify-baseline`\n')
        f.write('- 退出码：%d\n\n' % g.returncode)
        f.write('## 输出\n\n```\n%s\n```\n\n' % (g.stdout or g.stderr or '').strip())
        f.write('→ %s\n' % verdict)
    print('  → %s' % verdict, flush=True)
    if verdict != 'PASS':
        fails.append('门禁复核')

    print('\n%s' % ('全部 PASS，证据已刷新' if not fails else 'FAIL：' + '、'.join(fails)))
    return 0 if not fails else 1


if __name__ == '__main__':
    sys.exit(main())
