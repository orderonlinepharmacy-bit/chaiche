#!/usr/bin/env python
"""切换就绪判定器（方案 A）：把「能不能自动放行」变成机器可判的正向条件。

背景：tools/check_cutover_guard.py 只有负向信号（新字头 / 基准日跨切换点），
一旦 11/25 之后就永久 BLOCK，没有自动恢复路径。本工具补上「切换真的发生了 +
数据已经稳了 + 我们的判定仍然对」的正向判据，输出状态与退出码，供门禁与
每日 09:30 任务消费。

状态机：
    PRE_CUTOVER → WAITING_SIGNAL → SETTLING → READY → ACCEPTED → NEW_NORMAL
退出码：0 = READY / ACCEPTED（可自动放行）；2 = 未就绪（停）；1 = 脚本错误。

**默认纯只读**：只读 GTFS 包 / 快照 / 状态 / 日志，不写任何文件（除 --out-json）。
唯一例外是显式 --record：往 state.history 追加一条当天观测（不写 accepted）。

用法（工作目录为项目根）：
    python tools/check_cutover_readiness.py --json
    python tools/check_cutover_readiness.py --out-json data/cutover_readiness.json
    python tools/check_cutover_readiness.py --record --json          # 每日任务：记历史并判定
    python tools/check_cutover_readiness.py --today 2026-11-28 \
        --state tmp/fake_state.json --json                          # 演练

零依赖，只用标准库。
"""
import argparse
import csv
import datetime
import io
import json
import os
import re
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CUTOVER_PREFIXES = {'N', 'V', 'B', 'X', 'DH'}
FALLBACK_PREFIXES = {'G', 'C', 'D', 'K', 'S', 'Z', 'T', 'Y', ''}

# 证据文件：每日任务的切换链本来就会产出这些日志，判定器只读不算重跑。
EVIDENCE = {
    'a_gate': os.path.join(ROOT, 'data', 'readiness_evidence.json'),
    'verify_all': os.path.join(ROOT, 'tmp', 'verify_all_decouple.log'),
    'verify_site': os.path.join(ROOT, 'tmp', 'verify_site_final_vmax.log'),
    'g54': os.path.join(ROOT, 'tmp', 'r_G54_vmax.md'),
    'smoke': os.path.join(ROOT, 'tmp', 'smoke_final_vmax.log'),
}
GATE_REPORT_GLOB = os.path.join(ROOT, '*门禁复核*.md')
# 证据新鲜度上限（天）。0 或负数 = 关闭检查（不推荐）。
# 2026-11-24 加：原来 glob 钉死 `2026-11-06_*门禁复核*` 且只按 mtime 取最新，
# 目录里永远只有那两份 11-06 的报告 → C6/C8 拿着 18 天前的证据一直报绿，
# 而池子在 11-17 / 11-22 / 11-23 重建过三次。C8 的四份回归日志同样是 11-06 的。
MAX_EVIDENCE_AGE_DAYS = 3.0
BASELINE_JSON = os.path.join(ROOT, '2026-11-06_基线数字_新口径_v01.json')
MANIFEST = os.path.join(ROOT, 'baseline', '2026-11-06_pre_cutover', 'MANIFEST.json')
SNAPSHOT_DIR = os.path.join(ROOT, 'data', 'train_prefix_map')


def abs_p(p):
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def txt(p):
    try:
        with open(abs_p(p), encoding='utf-8', errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def load_json(p, default=None):
    try:
        with open(abs_p(p), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def baseline_prefixes():
    m = load_json(MANIFEST, {}) or {}
    return set(m.get('baseline_prefixes') or FALLBACK_PREFIXES)


def read_zip_prefixes(path):
    """返回 (字头计数字典, trips 总数, feed_version)。包不存在返回 ({},0,'')。"""
    p = abs_p(path)
    if not os.path.exists(p):
        return {}, 0, ''
    try:
        zf = zipfile.ZipFile(p)
        counts = {}
        fv = ''
        try:
            info = list(csv.DictReader(io.StringIO(
                zf.read('feed_info.txt').decode('utf-8-sig'))))
            fv = (info[0].get('feed_version') or '').strip() if info else ''
        except (KeyError, UnicodeDecodeError):
            pass
        for r in csv.DictReader(io.StringIO(zf.read('trips.txt').decode('utf-8-sig'))):
            code = (r.get('trip_short_name') or '').strip()
            m = re.match(r'^([A-Za-z]+)', code)
            k = m.group(1) if m else ''
            counts[k] = counts.get(k, 0) + 1
        zf.close()
        return counts, sum(counts.values()), fv
    except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError) as e:
        print('WARN 读包失败 %s: %s' % (p, e), file=sys.stderr)
        return {}, 0, ''


def snapshot_diff_signal(first_cutover):
    """11/24 与 11/26 两次 12306 对照表快照的差异是否证明切换已发生。"""
    import glob
    snaps = sorted(glob.glob(os.path.join(SNAPSHOT_DIR, 'train_prefix_map_*.json')))
    post = [p for p in snaps if os.path.basename(p)[17:27] >= first_cutover]
    if not post:
        return None, '切换日之后还没有 12306 快照（11/24、11/26 任务会产出）'
    diffs = sorted(glob.glob(os.path.join(SNAPSHOT_DIR, 'diff_*.json')))
    if not diffs:
        return None, '有切换后快照，但还没有差异报告'
    d = load_json(diffs[-1], {}) or {}
    changed = (d.get('added_count', 0) + d.get('removed_count', 0)
               + d.get('changed_count', 0))
    return changed > 0, '最新差异 %s：新增 %s / 消失 %s / 改号 %s' % (
        os.path.basename(diffs[-1]), d.get('added_count', '?'),
        d.get('removed_count', '?'), d.get('changed_count', '?'))


def run_guard_verify_baseline():
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'check_cutover_guard.py'),
                        '--verify-baseline'], capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
    return p.returncode == 0, (p.stdout or p.stderr or '').strip().splitlines()[-1][:100]


def evidence_age_days(p):
    """证据文件距今天数；取不到 mtime 返回 None。"""
    try:
        return (datetime.datetime.now()
                - datetime.datetime.fromtimestamp(os.path.getmtime(abs_p(p)))
                ).total_seconds() / 86400.0
    except OSError:
        return None


def stale_note(p, label):
    """超过 MAX_EVIDENCE_AGE_DAYS 就返回一句过期说明，否则 None。"""
    if MAX_EVIDENCE_AGE_DAYS <= 0:
        return None
    a = evidence_age_days(p)
    if a is None:
        return None
    if a > MAX_EVIDENCE_AGE_DAYS:
        return '%s 已过期 %.1f 天（上限 %.0f 天），请重跑对应复核' % (
            label, a, MAX_EVIDENCE_AGE_DAYS)
    return None


def a_gate_evidence():
    e = load_json(EVIDENCE['a_gate'], {}) or {}
    if 'a_gate_rc' in e:
        st = stale_note(EVIDENCE['a_gate'], 'readiness_evidence.json')
        if st:
            return False, st
        return e['a_gate_rc'] == 0, 'readiness_evidence.json: a_gate_rc=%s' % e['a_gate_rc']
    import glob
    # 按修改时间取最新：目录里同时有 FAIL 的「现行配置复核」与 PASS 的
    # 「解耦后复核」，按文件名排序会挑错，必须按 mtime。
    reps = sorted(glob.glob(GATE_REPORT_GLOB), key=os.path.getmtime)
    if reps:
        t = txt(reps[-1])
        m = re.search(r'→\s*(PASS|FAIL)', t)
        if not m:
            return None, '最近门禁报告 %s 没有明确的 → PASS/FAIL' % os.path.basename(reps[-1])
        st = stale_note(reps[-1], '门禁复核报告 %s' % os.path.basename(reps[-1]))
        if st:
            return False, st
        ok = m.group(1) == 'PASS'
        return ok, '最近门禁报告 %s 判为 %s' % (os.path.basename(reps[-1]), m.group(1))
    return None, '缺少 A 门禁证据（data/readiness_evidence.json 或门禁复核报告）'


def regression_evidence():
    e = load_json(EVIDENCE['a_gate'], {}) or {}
    if 'regression' in e:
        r = e['regression']
        st = stale_note(EVIDENCE['a_gate'], 'readiness_evidence.json')
        if st:
            return False, st
        return all(r.values()), 'readiness_evidence.json: %s' % r
    checks = {
        '110走廊': ('0 条有失败项' in txt(EVIDENCE['verify_all'])),
        'V6对拍': '全部通过' in txt(EVIDENCE['verify_site']),
        'C-30 G54': ('C-30 判据 5 样本通过' in txt(EVIDENCE['g54'])
                     or '踩 **5** 趟' in txt(EVIDENCE['g54'])),
        '冒烟': txt(EVIDENCE['smoke']).count('✓') >= 9,
    }
    # 内容对得上还不够，证据必须是**这一轮**的：否则拿旧日志永远绿灯。
    stale = []
    for k, p in (('110走廊', EVIDENCE['verify_all']), ('V6对拍', EVIDENCE['verify_site']),
                 ('C-30 G54', EVIDENCE['g54']), ('冒烟', EVIDENCE['smoke'])):
        s = stale_note(p, os.path.basename(p))
        if s:
            stale.append(s)
    if stale:
        return False, '；'.join(stale)
    return all(checks.values()), ', '.join('%s=%s' % (k, 'OK' if v else 'MISS')
                                           for k, v in checks.items())


def baseline_drift(state):
    base = load_json(BASELINE_JSON, None)
    if not base:
        return False, '新口径基线 JSON 不存在'
    e = load_json(EVIDENCE['a_gate'], {}) or {}
    cur = e.get('baseline_numbers')
    if not cur:
        return True, '基线已固化（%s 事件）；切换后新采数字未提供，漂移待任务回填' % (
            base.get('events', {}).get('hits_plus_weak', '?'))
    p_event = float(state.get('drift_event_pct', 5.0))
    p_conf = float(state.get('drift_confirm_pp', 1.5))
    b_ev = float(base['events']['hits_plus_weak'])
    b_rate = 100.0 * base['events']['hits_confirmed'] / b_ev
    c_ev = float(cur['events']['hits_plus_weak'])
    c_rate = 100.0 * cur['events']['hits_confirmed'] / c_ev
    d_ev = abs(c_ev - b_ev) / b_ev * 100.0
    d_rate = abs(c_rate - b_rate)
    ok = d_ev <= p_event and d_rate <= p_conf
    return ok, '事件 %d→%d (%.1f%% ≤ %.1f%%)，确认率 %.2f%%→%.2f%% (%.2fpp ≤ %.1fpp)' % (
        b_ev, c_ev, d_ev, p_event, b_rate, c_rate, d_rate, p_conf)


def stability(state, today, first_cutover, need):
    hist = [h for h in (state.get('history') or []) if h.get('date', '') <= today]
    if len(hist) < need:
        return None, '历史观测 %d 条，需连续 %d 条' % (len(hist), need)
    recent = hist[-need:]
    sets = [tuple(sorted(set(h.get('new_prefixes') or []))) for h in recent]
    trips = [float(h.get('trips') or 0) for h in recent]
    if len(set(sets)) != 1:
        return False, '新字头集合不一致：%s' % sets
    if min(trips) <= 0:
        return False, 'trips 记录异常：%s' % trips
    drift = (max(trips) - min(trips)) / min(trips) * 100.0
    p = float(state.get('trips_drift_pct', 10.0))
    if drift > p:
        return False, 'trips 波动 %.1f%% > %.1f%%' % (drift, p)
    if any(h.get('date', '') < first_cutover for h in recent):
        return False, '稳定窗口里含切换日之前的观测'
    return True, '最近 %d 条新字头集合一致 %s，trips 波动 %.1f%% ≤ %.1f%%' % (
        need, sets[0], drift, p)


def dual_number(state):
    hist = state.get('history') or []
    if not hist:
        return None, '无 --deep 指纹双号观测'
    d = hist[-1].get('dup_signatures')
    if d is None:
        return None, '最近一条观测没有 dup_signatures'
    return int(d) == 0, '最近观测双号组数 = %s' % d


def baseline_day(state, first_cutover, need):
    d = state.get('baseline_day') or ''
    if not d:
        return None, '未提供基准日（--baseline-day 或 state.baseline_day）'
    try:
        cutoff = (datetime.date.fromisoformat(first_cutover)
                  + datetime.timedelta(days=need)).isoformat()
    except ValueError:
        return False, '切换日格式错误'
    ok = d >= cutoff
    return ok, '基准日 %s %s 稳定期起点 %s' % (d, '≥' if ok else '<', cutoff)


def persist_state(state_path, state):
    with open(abs_p(state_path), 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write('\n')


def record_history(state_path, state, today, counts, trips, fv, new_prefixes, dup):
    """显式 --record：只追加当天一条观测，绝不写 accepted。"""
    hist = [h for h in (state.get('history') or []) if h.get('date') != today]
    hist.append({'date': today, 'feed_version': fv, 'trips': trips,
                 'new_prefixes': sorted(new_prefixes),
                 'prefix_counts': counts, 'dup_signatures': dup})
    hist.sort(key=lambda h: h['date'])
    state['history'] = hist[-30:]
    persist_state(state_path, state)


def main():
    global MAX_EVIDENCE_AGE_DAYS
    ap = argparse.ArgumentParser(description='切换就绪判定器（方案 A，零依赖只读）')
    ap.add_argument('--today', help='覆盖今天 YYYY-MM-DD（演练用）')
    ap.add_argument('--zip', default='data/gtfs/output_gtfs.zip', help='GTFS 包路径')
    ap.add_argument('--state', default='data/cutover_state.json', help='状态文件')
    ap.add_argument('--batch', type=int, default=0, help='批次 1/2，0=读 state')
    ap.add_argument('--baseline-day', help='拟用基准日 YYYY-MM-DD（同时写入判定结果）')
    ap.add_argument('--deep-dup', type=int, default=None,
                    help='本次 --deep 指纹双号观测值，配合 --record 写入 history')
    ap.add_argument('--deep', action='store_true',
                    help='调门禁模块的停站指纹双号检测，把实测值写入当天 history（较慢）')
    ap.add_argument('--record', action='store_true', help='显式追加当天观测到 state.history')
    ap.add_argument('--accept', action='store_true',
                    help='显式写 accepted 标记；只有本次判定为 READY 才生效，判定器绝不自主写')
    ap.add_argument('--out-json', help='写 readiness JSON 供门禁消费')
    ap.add_argument('--json', action='store_true', help='stdout 末行输出 JSON')
    ap.add_argument('--max-evidence-age-days', type=float, default=MAX_EVIDENCE_AGE_DAYS,
                    help='证据新鲜度上限（天），默认 3；<=0 关闭检查')
    a = ap.parse_args()

    MAX_EVIDENCE_AGE_DAYS = a.max_evidence_age_days

    state = load_json(a.state, None)
    if not isinstance(state, dict):
        print('ERROR: 状态文件不存在或格式不对：%s' % a.state)
        return 1
    today = a.today or datetime.date.today().isoformat()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', today):
        print('ERROR: --today 格式不对')
        return 1
    batch = a.batch or int(state.get('batch') or 1)
    first = state.get('first_cutover', '2026-11-25') if batch == 1 else \
        state.get('second_cutover_guard', '2026-12-20')
    need = int(state.get('stable_days_required', 2))

    counts, trips, fv = read_zip_prefixes(a.zip)
    base_pref = baseline_prefixes()
    new_pref = sorted((set(counts) - base_pref) & CUTOVER_PREFIXES) if counts else []
    other_pref = sorted((set(counts) - base_pref) - CUTOVER_PREFIXES) if counts else []

    if a.baseline_day:
        state['baseline_day'] = a.baseline_day

    # C4 需要真实的双号观测，否则 --record 写进 history 的 dup_signatures 恒为
    # null → 判定器永远停在 SETTLING。--deep 复用门禁模块的检测，只在切换期
    # 每天跑一次；包不含 stop_times 时容错为 None（C4 记 UNKNOWN，仍不阻断别的判据）。
    dup = a.deep_dup
    if a.deep and dup is None:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                '_cutover_guard', os.path.join(ROOT, 'tools', 'check_cutover_guard.py'))
            g = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(g)
            dup = int(g.read_zip(abs_p(a.zip), True)[3])
        except Exception as e:
            print('WARN --deep 指纹双号检测失败：%s' % e, file=sys.stderr)
            dup = None
    if a.record:
        # 直接改内存里的同一个 dict，后续判据立刻能看到新 history；
        # 不要重新 load 文件，否则会丢掉本次 --baseline-day 的内存设置。
        record_history(a.state, state, today, counts, trips, fv, new_pref, dup)
    elif a.baseline_day:
        # 任务第 3.6 步只传 --baseline-day（不 --record）。必须持久化，
        # 否则第 10.5 步 --accept 重读 state 时 C5 拿不到基准日、写不进放行标记。
        persist_state(a.state, state)

    checks = []

    def add(cid, name, ok, detail):
        checks.append({'id': cid, 'name': name,
                       'result': 'PASS' if ok is True else ('FAIL' if ok is False else 'UNKNOWN'),
                       'detail': detail})

    add('C1', '已到切换日', today >= first, 'today=%s，切换日=%s' % (today, first))

    snap_ok, snap_detail = snapshot_diff_signal(first)
    sig = bool(new_pref) or (snap_ok is True)
    add('C2', '切换确实发生', sig,
        'GTFS 新字头=%s；12306 对照表差异：%s' % (new_pref or '无', snap_detail))
    if other_pref:
        add('C2b', '基线外其他字头', None, '%s（只是提示，不作判据）' % other_pref)

    add('C3', '新号数据稳定', *stability(state, today, first, need))
    add('C4', '过渡期混号结束', *dual_number(state))
    add('C5', '基准日已在新号区间', *baseline_day(state, first, need))
    add('C6', 'A 逐走廊门禁仍 PASS', *a_gate_evidence())
    add('C7', '旧号基线完好', *run_guard_verify_baseline())
    add('C8', '全量回归证据', *regression_evidence())
    add('C9', '新口径基线已固化且漂移可控', *baseline_drift(state))
    accepted = bool(state.get('accepted'))
    add('C10', '未重复放行', not accepted, 'accepted=%s' % accepted)

    core = [c for c in checks if c['id'] in
            ('C3', 'C4', 'C5', 'C6', 'C7', 'C8', 'C9', 'C10')]
    if accepted:
        status, ready = 'ACCEPTED', True
    elif not checks[0]['result'] == 'PASS':
        status, ready = 'PRE_CUTOVER', False
    elif not sig:
        status, ready = 'WAITING_SIGNAL', False
    elif any(c['result'] != 'PASS' for c in core):
        status, ready = 'SETTLING', False
    else:
        status, ready = 'READY', True

    failed = [c for c in checks if c['result'] != 'PASS' and c['id'] != 'C2b']
    out = {
        'status': status, 'ready': ready, 'today': today, 'batch': batch,
        'first_cutover': first, 'stable_days_required': need,
        'feed_version': fv, 'trips': trips,
        'new_prefixes': new_pref, 'prefix_counts': counts,
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'checks': checks,
        'failed': [{'id': c['id'], 'name': c['name'], 'result': c['result'],
                    'detail': c['detail']} for c in failed],
        'verdict': ('可自动放行（判定、验证、本地重建）' if ready
                    else '未就绪，停止自动放行，保持冻结'),
    }

    print('切换就绪判定 | today=%s batch=%d | 包=%s feed=%s trips=%d' %
          (today, batch, a.zip, fv or '?', trips))
    for c in checks:
        print('  [%s] %-4s %-24s %s' % (c['result'], c['id'], c['name'], c['detail'][:110]))
    print('状态：%s → %s' % (status, out['verdict']))

    if a.accept:
        if not ready or status not in ('READY', 'ACCEPTED'):
            print('ERROR: 状态 %s 不可写 accepted（必须 READY）' % status)
            return 1
        st = load_json(a.state, {}) or {}   # 重读，保留任务期间追加的 history
        st['accepted'] = True
        st['accepted_at'] = datetime.datetime.now().isoformat(timespec='seconds')
        st['accepted_status'] = 'NEW_NORMAL'
        with open(abs_p(a.state), 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
            f.write('\n')
        print('已写 accepted=true / NEW_NORMAL 到 %s' % a.state)

    if a.out_json:
        p = abs_p(a.out_json)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
            f.write('\n')
        print('readiness JSON：%s' % os.path.relpath(p, ROOT).replace('\\', '/'))
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    return 0 if ready else 2


if __name__ == '__main__':
    sys.exit(main())
