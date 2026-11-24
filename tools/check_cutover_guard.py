#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_cutover_guard.py — 车次编排切换期门禁（只读，零依赖）

背景：国铁集团 2026 版《列车车次编排规定》分两批切换车次字头，
  第一批 2026-11-25 00:00 起：T→N、K/无字头→V、X→B、新增 DH（普速/货运）
  第二批 2026-12 月下旬：G/D/C 动车组重编，T/K 翻转为 300 / 200-250 km/h 动车组字头
上游 `wensimehrp/chinese-railway-gtfs` 只是被动抓 12306，会自然带入新车次，
但不会给新旧映射，也不会标注"这个是改号"。本项目多处把车次首字母当语义用
（`kind_ok()` / `kind_group()`）且车次号是主键，混进新号会自动产出错误结论。

本脚本在**任何写盘动作之前**判断当前包 / 基准日是否已进入切换期。
检测到信号 → 退出码 2，调用方必须停止：不重建、不写 cache/archive/site_data、不发布。

退出码：
    0  安全，可继续
    2  检测到切换信号 / 基线校验失败（BLOCK）
    1  运行错误（也应按失败停，不要当作放行）

用法（工作目录为项目根）：
    # 每日任务第一步：无新包也要做的一次轻量预检
    python tools/check_cutover_guard.py --zip data/gtfs/output_gtfs.zip
    # 第二步定出基准日 <D> 后、第一次写盘前的硬门禁
    python tools/check_cutover_guard.py --zip data/gtfs/output_gtfs.zip --date <D>
    # 机器可读
    python tools/check_cutover_guard.py --zip ... --json
    # 校验 11-06 留存的旧号基线是否完好
    python tools/check_cutover_guard.py --verify-baseline
    # 人工显式放行（只由用户在对话里单独发起，自动任务不得带此参数）
    python tools/check_cutover_guard.py --zip ... --allow-cutover
    # 方案 A 自动放行：先由判定器产出 READY，门禁才忽略日历/新字头信号
    python tools/check_cutover_readiness.py --out-json data/cutover_readiness.json
    python tools/check_cutover_guard.py --zip ... --date <D> --post-cutover

2026-11-06 方案 A 补充：`--post-cutover` 是自动任务的**唯一**合法放行入口，
必须配一份 24h 内、status=READY/ACCEPTED、batch 匹配的 readiness JSON；
不满足时原门禁逻辑一字不动。它只忽略「基准日跨切换点」与「新字头出现」两类信号，
数量突变 / 指纹双号 / 未知字头 / 基线失败等 BLOCK 一律保留。
`--allow-cutover` 仍是人工通道，自动任务禁用。

默认只做快检（trips.txt，约 1.2 万行，秒级）；`--deep` 额外做停站指纹双号检测
（要读 stop_times.txt，较慢，建议只在人工排查时用）。
"""
import argparse
import collections
import csv
import datetime
import hashlib
import io
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANIFEST = os.path.join(ROOT, 'baseline', '2026-11-06_pre_cutover', 'MANIFEST.json')

# 第一批新增/改用的字头。出现即视为已进入切换期（强信号）。
CUTOVER_PREFIXES = {'N', 'V', 'B', 'X', 'DH'}
# 没有 MANIFEST 时的兜底基线字头；'' 表示纯数字车次
FALLBACK_PREFIXES = {'G', 'C', 'D', 'K', 'S', 'Z', 'T', 'Y', ''}

# 基准日不得跨越的切换点。第二批具体日期未公布，用 12-20 作保守窗口。
FIRST_CUTOVER = '2026-11-25'
SECOND_CUTOVER_GUARD = '2026-12-20'

# T/K 从普速翻转为动车组时字头集合不变，只能靠数量突变识别（阈值宽松，避免日常波动误报）
SHIFT_UP = 2.0     # T 或 K 超过基线 2 倍
SHIFT_DOWN = 0.5   # G/D/C 低于基线一半


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path):
    if not os.path.exists(path):
        return None
    try:
        return json.load(open(path, encoding='utf-8'))
    except Exception as e:
        print('  [warn] MANIFEST 读不了（%s），退回内置基线字头' % e)
        return None


def zip_rows(zf, name):
    with zf.open(name) as fp:
        yield from csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))


def prefix_of(code):
    m = re.match(r'^([A-Za-z]+)', code or '')
    return m.group(1).upper() if m else ''


def read_zip(zip_path, deep=False):
    """返回 (字头计数, 车次号集合, feed_version, 双号指纹组数)。"""
    zf = zipfile.ZipFile(zip_path)
    counts = collections.Counter()
    codes = set()
    for r in zip_rows(zf, 'trips.txt'):
        code = (r.get('trip_short_name') or r.get('route_id') or '').strip()
        if not code:
            continue
        codes.add(code)
        counts[prefix_of(code)] += 1
    feed_version = ''
    try:
        info = list(csv.DictReader(io.StringIO(
            zf.read('feed_info.txt').decode('utf-8-sig'))))
        feed_version = info[0].get('feed_version', '') if info else ''
    except Exception:
        pass
    dup_pairs = 0
    if deep:
        dup_pairs = count_dup_signatures(zf)
    zf.close()
    return counts, codes, feed_version, dup_pairs


def count_dup_signatures(zf):
    """同一「完整停站序列 + 到发时刻」指纹却对应多个车次号 → 过渡期新旧号并存。"""
    code_by_tid = {}
    for r in zip_rows(zf, 'trips.txt'):
        code_by_tid[r['trip_id']] = (r.get('trip_short_name') or '').strip()
    sigs = collections.defaultdict(list)
    for r in zip_rows(zf, 'stop_times.txt'):
        tid = r['trip_id']
        sigs[tid].append((int(r['stop_sequence']), r['stop_id'],
                          r['arrival_time'], r['departure_time']))
    by_sig = collections.defaultdict(set)
    for tid, rows in sigs.items():
        code = code_by_tid.get(tid)
        if not code:
            continue
        rows.sort()
        by_sig[tuple((s, a, d) for _, s, a, d in rows)].add(code)
    n = 0
    for codes in by_sig.values():
        if len(codes) > 1 and any(prefix_of(c) in CUTOVER_PREFIXES for c in codes):
            n += 1
    return n


def verify_baseline(manifest_path):
    """校验 11-06 留存的旧号基线是否逐文件完好。"""
    m = load_manifest(manifest_path)
    if not m:
        print('BLOCK: 找不到基线 MANIFEST：%s' % manifest_path)
        return 2, ['missing_manifest']
    base = os.path.dirname(manifest_path)
    bad, reasons = [], []
    for item in m.get('files', []):
        p = os.path.join(base, item['path'])
        if not os.path.exists(p):
            bad.append(item['path'] + ' (缺失)')
            continue
        if os.path.getsize(p) != item['bytes'] or sha256(p) != item['sha256']:
            bad.append(item['path'] + ' (大小/哈希不符)')
    print('基线 %s：登记 %d 个文件' % (m.get('baseline_id', '?'), len(m.get('files', []))))
    print('  主包 feed_version=%s，trips=%s' % (
        m.get('baseline_gtfs', {}).get('feed_version'),
        m.get('baseline_gtfs', {}).get('trips')))
    if bad:
        reasons.append('baseline_corrupt')
        print('BLOCK: 基线有 %d 个文件不一致：' % len(bad))
        for b in bad[:10]:
            print('  -', b)
        return 2, reasons
    print('OK: 基线逐文件 sha256 校验通过')
    return 0, []


def post_cutover_release(reasons, a):
    """方案 A 自动放行：只忽略「日历跨切换点」与「新字头出现」两类信号。

    严格条件（任一不满足就原样返回，门禁行为与 11-06 之前逐字一致）：
      · readiness JSON 存在且 ready=true、status ∈ READY/ACCEPTED/NEW_NORMAL
      · readiness.batch 与 --batch 一致
      · generated_at 在 --max-readiness-age-hours 内（防止陈旧 READY 永久放行）
    其余 BLOCK 一律保留：prefix_shift（T/K 突变、G/D/C 腰斩）、dup_signature
    （过渡期新旧号混跑）、unknown_prefix、基线校验失败。
    """
    p = a.readiness if os.path.isabs(a.readiness) else os.path.join(ROOT, a.readiness)
    try:
        with open(p, encoding='utf-8') as f:
            r = json.load(f)
    except (OSError, ValueError) as e:
        return reasons, 0, 'readiness 文件不可用（%s），原门禁不变' % e
    if not r.get('ready') or r.get('status') not in ('READY', 'ACCEPTED', 'NEW_NORMAL'):
        return reasons, 0, 'readiness=%s 不是 READY，原门禁不变' % r.get('status')
    if int(r.get('batch', 1)) != a.batch:
        return reasons, 0, 'readiness.batch=%s 与 --batch=%d 不符，原门禁不变' % (
            r.get('batch'), a.batch)
    try:
        age = (datetime.datetime.now()
               - datetime.datetime.fromisoformat(r.get('generated_at') or '')
               ).total_seconds() / 3600.0
    except ValueError:
        return reasons, 0, 'readiness.generated_at 无法解析，原门禁不变'
    if age > a.max_readiness_age_hours:
        return reasons, 0, 'readiness 已过期 %.1fh > %.1fh，原门禁不变' % (
            age, a.max_readiness_age_hours)

    # 日历信号按批次放行：batch=1（11-25 普速/货运改字头）只能用「第一次切换日
    # 已过」这一条；date_second_cutover 属于 12 月下旬第二批，batch=1 跑的时候
    # 无条件放行它等于提前把第二批的闸门也开了。
    # new_prefix（真出现了基线外的新字头）两批都放——它就是「切换确实发生了」的
    # 直接证据；prefix_shift（既有字头大起大落）只在 batch=2 放。
    allowed = {'date_first_cutover'}
    if a.batch >= 2:
        allowed.add('date_second_cutover')
    keep, released = [], 0
    for x in reasons:
        ok = (x in allowed or x.startswith('new_prefix:')
              or (a.batch == 2 and x.startswith('prefix_shift:')))
        if ok:
            released += 1
        else:
            keep.append(x)
    return keep, released, 'readiness=%s（%.1fh 内），放行 %d 条日历/新字头信号' % (
        r.get('status'), age, released)


def main():
    ap = argparse.ArgumentParser(description='车次编排切换期门禁（只读）')
    ap.add_argument('--zip', dest='zip_path', help='要检查的 GTFS 包路径')
    ap.add_argument('--date', help='拟采用的基准日 YYYY-MM-DD')
    ap.add_argument('--manifest', default=DEFAULT_MANIFEST, help='基线 MANIFEST 路径')
    ap.add_argument('--deep', action='store_true', help='额外做停站指纹双号检测（慢）')
    ap.add_argument('--strict', action='store_true', help='任何基线外字头都 BLOCK（默认只警告）')
    ap.add_argument('--verify-baseline', action='store_true', help='校验旧号基线完整性')
    ap.add_argument('--allow-cutover', action='store_true', help='人工显式放行，自动任务禁用')
    # 2026-11-06 方案 A：自动放行的唯一合法入口。必须同时给 readiness JSON，
    # 且该文件是最近 24h 内生成的 READY/ACCEPTED；非 READY 时原门禁逻辑一字不动。
    ap.add_argument('--post-cutover', action='store_true',
                    help='切换后模式：仅 readiness=READY 时忽略日历/新字头信号')
    ap.add_argument('--readiness', default='data/cutover_readiness.json',
                    help='check_cutover_readiness.py 产出的 JSON')
    ap.add_argument('--batch', type=int, default=1, help='批次 1/2，需与 readiness.batch 一致')
    ap.add_argument('--max-readiness-age-hours', type=float, default=24.0,
                    help='readiness JSON 最大有效时长，默认 24 小时')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    a = ap.parse_args()

    if a.verify_baseline:
        code, reasons = verify_baseline(a.manifest)
        if a.json:
            print(json.dumps({'ok': code == 0, 'block': code == 2,
                              'reasons': reasons}, ensure_ascii=False))
        return code

    if not a.zip_path and not a.date:
        ap.error('至少给 --zip 或 --date（或用 --verify-baseline）')

    m = load_manifest(a.manifest)
    baseline_prefixes = set(m.get('baseline_prefixes', FALLBACK_PREFIXES)) if m else set(FALLBACK_PREFIXES)
    baseline_counts = (m.get('baseline_gtfs', {}) or {}).get('prefix_counts', {}) if m else {}
    baseline_trips = (m.get('baseline_gtfs', {}) or {}).get('trips', 0) if m else 0

    counts, codes, feed_version, dup = {}, set(), '', 0
    if a.zip_path:
        p = a.zip_path if os.path.isabs(a.zip_path) else os.path.join(ROOT, a.zip_path)
        if not os.path.exists(p):
            print('ERROR: 找不到包 %s' % p)
            return 1
        counts, codes, feed_version, dup = read_zip(p, a.deep)
        counts = dict(counts)

    reasons, warnings = [], []
    print('切换期门禁 | 包=%s' % (a.zip_path or '(未给)'))
    if a.zip_path:
        print('  feed_version=%s  trips=%d  字头=%s' % (
            feed_version, sum(counts.values()),
            ', '.join('%s:%d' % (k or '纯数字', v) for k, v in sorted(
                counts.items(), key=lambda x: -x[1]))))

        new_prefixes = sorted((set(counts) - baseline_prefixes) & CUTOVER_PREFIXES)
        other_prefixes = sorted((set(counts) - baseline_prefixes) - CUTOVER_PREFIXES)
        if new_prefixes:
            reasons.append('new_prefix:' + ','.join(new_prefixes))
            print('  BLOCK 出现改革新字头：%s（第一批 T→N / K→V / X→B，或第二批新字头）'
                  % ', '.join(new_prefixes))
        if other_prefixes:
            msg = '基线外字头 %s（可能只是临客/新增车，人工确认）' % ','.join(other_prefixes)
            if a.strict:
                reasons.append('unknown_prefix:' + ','.join(other_prefixes))
                print('  BLOCK ' + msg)
            else:
                warnings.append(msg)
                print('  WARN  ' + msg)

        # 包异常小（抓取不全）时数量比例没有意义，跳过突变检测，避免误报
        total_now = sum(counts.values())
        enough = (not baseline_trips) or total_now >= baseline_trips * 0.5
        if baseline_counts and enough:
            for k in ('T', 'K'):
                old, now = baseline_counts.get(k, 0), counts.get(k, 0)
                if old and now > old * SHIFT_UP:
                    reasons.append('prefix_shift:%s' % k)
                    print('  BLOCK %s 字头 %d → %d（>%.0f 倍），疑似第二批 T/K 转为动车组'
                          % (k, old, now, SHIFT_UP))
            for k in ('G', 'D', 'C'):
                old, now = baseline_counts.get(k, 0), counts.get(k, 0)
                if old and now < old * SHIFT_DOWN:
                    reasons.append('prefix_shift:%s' % k)
                    print('  BLOCK %s 字头 %d → %d（腰斩），疑似动车组整批改号' % (k, old, now))
        elif baseline_counts:
            msg = '包仅 %d 趟（基线 %d），规模异常，跳过字头数量突变检测' % (total_now, baseline_trips)
            warnings.append(msg)
            print('  WARN  ' + msg)

        if a.deep:
            if dup:
                reasons.append('dup_signature:%d' % dup)
                print('  BLOCK 同一停站指纹对应多个车次号（含新字头）的组数：%d' % dup)
            else:
                print('  指纹双号检测：0 组')

    if a.date:
        if not re.match(r'^\d{4}-\d{2}-\d{2}$', a.date):
            print('ERROR: --date 格式不对：%s' % a.date)
            return 1
        print('  拟用基准日=%s' % a.date)
        if a.date >= SECOND_CUTOVER_GUARD:
            reasons.append('date_second_cutover')
            print('  BLOCK 基准日 %s ≥ %s，已进入第二批（12 月下旬动车组改号）窗口'
                  % (a.date, SECOND_CUTOVER_GUARD))
        elif a.date >= FIRST_CUTOVER:
            reasons.append('date_first_cutover')
            print('  BLOCK 基准日 %s ≥ %s，已跨越第一批切换点' % (a.date, FIRST_CUTOVER))
        else:
            print('  基准日未跨越切换点')

    post_released = 0
    if a.post_cutover:
        reasons, post_released, msg = post_cutover_release(reasons, a)
        print('  --post-cutover：%s' % msg)

    released = 0
    if a.allow_cutover and reasons:
        released = len(reasons)
        print('  --allow-cutover：人工显式放行，忽略以上 %d 条 BLOCK' % released)
        reasons = []

    blocked = bool(reasons)
    if blocked:
        verdict = 'BLOCK — 停止重建，等人工确认'
    elif released:
        verdict = 'OK — 已人工放行（忽略 %d 条切换信号）' % released
    elif post_released:
        verdict = ('OK — 已按 readiness 自动放行（忽略 %d 条日历/新字头信号）'
                   % post_released)
    else:
        verdict = 'OK — 未发现切换信号'
    print('结论：%s' % verdict)
    if a.json:
        print(json.dumps({'block': blocked, 'reasons': reasons,
                          'warnings': warnings, 'feed_version': feed_version,
                          'prefix_counts': counts, 'date': a.date or '',
                          'dup_signatures': dup,
                          'post_cutover_released': post_released}, ensure_ascii=False))
    return 2 if blocked else 0


if __name__ == '__main__':
    sys.exit(main())
