#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_retry.py — 给 chaiche.py sync 套一层「限流自动等待重试」。

背景：GitHub 未认证 API 是每小时 60 次（按出口 IP 共享），撞上就 403。
feed_sync.py / import_lines.py 撞限流时直接 SystemExit，不重试。本工具不改它们，
只在外面等：读 /rate_limit（该端点不消耗配额）拿到精确的重置时刻，睡到点再重跑。

用法（在项目根目录执行，$PY = 项目解释器）：

    $PY tools/sync_retry.py --feed              # 等价 chaiche.py sync --feed
    $PY tools/sync_retry.py --feed-download     # 等价 chaiche.py sync --feed --download
    $PY tools/sync_retry.py --lines-check       # 等价 chaiche.py sync --check
    $PY tools/sync_retry.py --lines             # 等价 chaiche.py sync
    $PY tools/sync_retry.py --probe             # 只看当前配额与重置时刻，不发业务请求

    # 透传任意参数（-- 之后原样交给 chaiche.py）
    $PY tools/sync_retry.py -- sync --feed --download

选项：

    --retries N     限流后的重试次数，默认 2（即最多跑 1 + 2 次）
    --max-wait MIN  单次最多等多少分钟，默认 70（覆盖一个完整的 60 分钟窗口）
                    等到不了就立刻退出并打印重置时刻，交给人或下一次任务处理
    --no-wait       只重试不等待（重置时刻还远时直接退出），适合定时任务里快速失败
    --quiet         不打印等待倒计时（只打关键节点）

退出码：

    0  子命令成功（或本身就不需要等待）
    1  子命令失败，且不是限流原因
    2  限流且放弃等待（超过 --max-wait 或 --no-wait）
    3  连 /rate_limit 都查询失败（网络问题，不重试）

设计约束：零依赖（标准库）、不读 token、不碰 chaiche.py / corridors / 判定逻辑。
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API_RATE = 'https://api.github.com/rate_limit'
UA = 'chaiche-sync-retry/1.0 (+local daily check)'
TZ_CN = timezone(timedelta(hours=8))

# 与 chaiche.py / feed_sync.py / import_lines.py 的限流提示保持一致的关键词
LIMIT_HINTS = ('被限流', '限流（未认证', 'rate limit', 'API rate limit')


def now_s():
    return datetime.now(TZ_CN).strftime('%Y-%m-%d %H:%M:%S')


def log(msg):
    print('[sync_retry %s] %s' % (now_s(), msg), flush=True)


def fmt_epoch(ep):
    try:
        return datetime.fromtimestamp(int(ep), TZ_CN).strftime('%Y-%m-%d %H:%M:%S')
    except Exception:
        return '?'


def probe(timeout=30):
    """读 GitHub 配额。返回 (remaining, reset_epoch, limit)。失败抛异常。

    /rate_limit 不计入配额，所以可以随便查。
    """
    req = urllib.request.Request(API_RATE, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    core = (d.get('resources') or {}).get('core') or d.get('rate') or {}
    return int(core.get('remaining', -1)), int(core.get('reset', 0)), int(core.get('limit', 0))


def sleep_until(reset_epoch, max_wait_min, quiet=False):
    """睡到 reset_epoch（+5 秒缓冲）。超过 max_wait_min 则返回 False，不睡。"""
    target = reset_epoch + 5
    delta = target - time.time()
    if delta <= 0:
        return True
    if max_wait_min is not None and delta > max_wait_min * 60:
        log('重置时刻 %s 距今还需 %.1f 分钟，超过 --max-wait %s 分钟，不等待。'
            % (fmt_epoch(reset_epoch), delta / 60.0, max_wait_min))
        return False
    log('等待到 %s（约 %.1f 分钟）后重试…' % (fmt_epoch(target), delta / 60.0))
    end = time.time() + delta
    next_tick = 0
    while True:
        left = end - time.time()
        if left <= 0:
            break
        if not quiet and time.time() >= next_tick:
            log('  剩余 %d 分钟 %02d 秒' % (int(left) // 60, int(left) % 60))
            next_tick = time.time() + 60
        time.sleep(min(5.0, max(0.2, left)))
    return True


def looks_limited(text):
    low = text or ''
    return any(h in low for h in LIMIT_HINTS)


def run_child(args, quiet=False):
    """跑 chaiche.py 子命令，边跑边输出。返回 (rc, combined_text)。"""
    cmd = [sys.executable, os.path.join(BASE, 'chaiche.py')] + args
    log('执行：%s' % ' '.join(args))
    try:
        p = subprocess.run(cmd, cwd=BASE, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT)
    except Exception as e:
        log('子进程启动失败：%s' % e)
        return 1, str(e)
    text = (p.stdout or b'').decode('utf-8', 'replace')
    if not quiet:
        sys.stdout.write(text)
        if text and not text.endswith('\n'):
            sys.stdout.write('\n')
        sys.stdout.flush()
    return p.returncode, text


def main(argv=None):
    ap = argparse.ArgumentParser(add_help=True, description='chaiche sync 限流自动重试包装器')
    ap.add_argument('--feed', action='store_true', help='chaiche.py sync --feed')
    ap.add_argument('--feed-download', action='store_true', help='chaiche.py sync --feed --download')
    ap.add_argument('--lines-check', action='store_true', help='chaiche.py sync --check')
    ap.add_argument('--lines', action='store_true', help='chaiche.py sync')
    ap.add_argument('--probe', action='store_true', help='只查配额，不发业务请求')
    ap.add_argument('--retries', type=int, default=2, help='限流后重试次数（默认 2）')
    ap.add_argument('--max-wait', type=float, default=70.0, help='单次最多等待分钟数（默认 70）')
    ap.add_argument('--no-wait', action='store_true', help='不限流等待，只立刻重试')
    ap.add_argument('--quiet', action='store_true', help='不打印等待倒计时')
    ap.add_argument('rest', nargs=argparse.REMAINDER,
                    help='透传参数：-- sync --feed（放在 -- 之后）')

    ns = ap.parse_args(argv)

    if ns.probe:
        try:
            rem, reset, limit = probe()
        except Exception as e:
            log('查询 /rate_limit 失败：%s' % e)
            return 3
        log('配额 %s/%s，剩余 %s，重置 %s（距今 %.1f 分钟）'
            % (limit - rem, limit, rem, fmt_epoch(reset),
               max(0.0, (reset - time.time()) / 60.0)))
        return 0

    if ns.feed:
        args = ['sync', '--feed']
    elif ns.feed_download:
        args = ['sync', '--feed', '--download']
    elif ns.lines_check:
        args = ['sync', '--check']
    elif ns.lines:
        args = ['sync']
    else:
        rest = [a for a in (ns.rest or []) if a != '--']
        if not rest:
            ap.print_help()
            return 1
        args = rest

    max_wait = None if ns.no_wait else ns.max_wait
    attempts = max(1, ns.retries + 1)

    for i in range(1, attempts + 1):
        # 开工前先看配额：已经耗尽就直接等，别白跑一次
        try:
            rem, reset, _limit = probe()
        except Exception as e:
            log('查询 /rate_limit 失败（%s），直接尝试一次' % e)
            rem, reset = 1, 0

        if rem == 0:
            log('配额已耗尽，重置 %s。' % fmt_epoch(reset))
            if not sleep_until(reset, max_wait, quiet=ns.quiet):
                log('放弃等待。稍后可重跑本命令，或把 --max-wait 调大。')
                return 2

        rc, text = run_child(args, quiet=ns.quiet)

        if rc == 0:
            log('第 %d/%d 次尝试成功（rc=0）。' % (i, attempts))
            return 0

        if not looks_limited(text):
            log('第 %d/%d 次尝试失败（rc=%s），不是限流原因，不重试。' % (i, attempts, rc))
            return 1

        if i == attempts:
            log('第 %d/%d 次尝试仍被限流，已达重试上限。' % (i, attempts))
            break

        # 被限流：重新取重置时刻再决定等多久
        try:
            rem, reset, _limit = probe()
            log('仍被限流，配额 %s，重置 %s。' % (rem, fmt_epoch(reset)))
        except Exception as e:
            log('重新取重置时刻失败（%s），按 1 小时窗口估算' % e)
            reset = int(time.time()) + 3600
        if not sleep_until(reset, max_wait, quiet=ns.quiet):
            log('放弃等待。稍后可重跑本命令，或把 --max-wait 调大。')
            return 2

    return 2


if __name__ == '__main__':
    sys.exit(main())
