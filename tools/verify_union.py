#!/usr/bin/env python
"""并集建池验证：换车次包前，先证明「新包 + 旧包补」比单用新包更全。

背景
----
11-01 复盘发现：新包里会**漏掉仍在运行的车次**（10 趟「同号不售票」+ 若干撤停判断错误）。
所以换包不能只换，必须走并集：新包为主，旧包只补「新包里完全没有这个车次号」的。
`--extra-gtfs` 就是这个开关。

但并集只验过京沪一条走廊。109 条全量重建前，先挑三条不同规模的走廊各建一次，
看 `并集补 N 趟` 的数字是否合理——这是换基准日之前唯一挡路的技术风险。

做法（安全）
------------
全部建到**新日期**的缓存目录里，不碰现有 10-27 缓存。跑完把临时缓存删掉即可。

用法：
    python tools/verify_union.py --date 2026-11-05 \
        --extra data/gtfs/output_gtfs_20261025.zip \
        --corridors jinghu jiaoji ningtong

    # 只看不建（打印将执行什么）
    python tools/verify_union.py --date 2026-11-05 --extra ... --dry-run
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, BASE)


def cache_path(key, day):
    return os.path.join(BASE, 'cache', day, key + '.json')


def run(args):
    r = subprocess.run(args, cwd=BASE, capture_output=True, text=True, encoding='utf-8')
    return r.returncode, (r.stdout or '') + (r.stderr or '')


def pool_size(key, day):
    p = cache_path(key, day)
    if not os.path.exists(p):
        return None, None
    d = json.load(open(p, encoding='utf-8'))
    stops = d.get('stops') or {}
    return len(stops), d.get('source')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True, help='新基准日，如 2026-11-05')
    ap.add_argument('--extra', required=True, help='旧车次包路径（并集副包）')
    ap.add_argument('--corridors', nargs='+', default=['jinghu', 'jiaoji', 'ningtong'])
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    py = sys.executable
    if not os.path.isabs(args.extra):
        args.extra = os.path.join(BASE, args.extra)
    if not os.path.exists(args.extra):
        print('副包不存在：%s' % args.extra)
        return 2

    import chaiche as C
    C.load_stations()
    cors = C.load_corridors()

    print('基准日 %s　副包 %s' % (args.date, os.path.basename(args.extra)))
    print('%-16s %6s %8s %8s %8s' % ('走廊', '站数', '单包', '并集', '并集补'))
    rows = []
    for key in args.corridors:
        cor = cors.get(key)
        if not cor:
            print('%-16s  不存在' % key)
            continue
        n_st = len(cor.get('stations') or [])
        cmd_single = [py, 'chaiche.py', 'warm', key, '--from-gtfs', '--date', args.date]
        cmd_union = cmd_single + ['--extra-gtfs', args.extra]
        if args.dry_run:
            print('%-16s %6d  [dry] %s' % (key, n_st, ' '.join(cmd_single[1:])))
            print('%-16s %6s  [dry] %s' % ('', '', ' '.join(cmd_union[1:])))
            continue

        # 1) 单包
        rc, out = run(cmd_single)
        if rc != 0:
            print('%-16s %6d  单包失败：%s' % (key, n_st, out.strip().splitlines()[-1][:60]))
            continue
        n_single, _ = pool_size(key, args.date)

        # 2) 并集（覆盖同一份缓存）
        rc2, out2 = run(cmd_union)
        if rc2 != 0:
            print('%-16s %6d  并集失败：%s' % (key, n_st, out2.strip().splitlines()[-1][:60]))
            continue
        n_union, src = pool_size(key, args.date)

        added = None
        for ln in out2.splitlines():
            if '并集补入' in ln:
                try:
                    added = int(ln.split('并集补入')[1].split('趟')[0].strip())
                except Exception:
                    pass
        rows.append((key, n_st, n_single, n_union, added, src))
        print('%-16s %6d %8s %8s %8s   %s'
              % (key, n_st, n_single, n_union, added if added is not None else '-', src or ''))

    if rows and not args.dry_run:
        print('')
        print('判读：并集 ≥ 单包，且「并集补」应远小于池规模（补的是漏掉的真车，不是重来一遍）。')
        print('      若并集补 = 池规模，说明副包被当主包读了；若并集补 = 0，说明新包没漏车，')
        print('      可以把 --extra-gtfs 去掉简化流程（但要先确认这不是副包路径写错）。')
        bad = [r for r in rows if r[3] is not None and r[2] is not None and r[3] < r[2]]
        if bad:
            print('❌ 有走廊并集反而更少：%s' % ', '.join(r[0] for r in bad))
            return 1
        print('✅ 三条走廊并集建池均 ≥ 单包')
    return 0


if __name__ == '__main__':
    sys.exit(main())
