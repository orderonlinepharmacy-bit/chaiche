#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查 chinese-railway-gtfs 的车次包（output_gtfs.zip）有没有更新。

为什么要单独查：线路表有 `chaiche.py sync` 管，车次包此前**完全没有自动检查**。
本地那份是 2026-10-25 抓的，到 11-01 已经 7 天没动，release 每天在变却毫无提示。
而车次包才是「图定」的真正来源——它过期了，踩车结论就是在旧时刻表上算的。

只检查、不下全包：
  1. 1 次 API 请求拿最新 release 的 tag 与 zip 大小（秒回）；
  2. 大小和本地记录一样 → 直接收工，不发第二个请求；
  3. 不一样 → HTTP Range 读 zip 尾部的中央目录，再取 feed_info.txt（126 B），
     拿 feed_version / feed_start_date / feed_end_date。
     61 MB 的包，实际只下几百字节。

用法：
    python feed_sync.py             # 检查有没有新包
    python feed_sync.py --record    # 把当前本地包记进 data/gtfs/feed.json（不联网）
    python feed_sync.py --download  # 检查后下载新包（61 MB，国际出口约 20 KB/s，很慢）
"""
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zipfile
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
ZIP = os.path.join(BASE, 'data', 'gtfs', 'output_gtfs.zip')
REC = os.path.join(BASE, 'data', 'gtfs', 'feed.json')
DIR_CACHE = os.path.join(BASE, 'cache')

REPO = 'wensimehrp/chinese-railway-gtfs'
API_LATEST = 'https://api.github.com/repos/%s/releases/latest' % REPO
API_ASSET = 'https://api.github.com/repos/' + REPO + '/releases/assets/%d'
UA = 'chaiche/1.0 (+local rail tool)'
ASSET = 'output_gtfs.zip'


# ---------------------------------------------------------------- 本地

def local_info():
    """从本地 zip 读 feed_info.txt，外加文件本身的大小和改动时间。"""
    if not os.path.exists(ZIP):
        return None
    with zipfile.ZipFile(ZIP) as zf:
        raw = zf.read('feed_info.txt').decode('utf-8-sig')
    head, *lines = [x for x in raw.splitlines() if x.strip()]
    cols = head.split(',')
    row = dict(zip(cols, lines[0].split(',')))
    st = os.stat(ZIP)
    return {
        'size': st.st_size,
        'mtime': time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)),
        'feed_version': row.get('feed_version', ''),
        'feed_start': row.get('feed_start_date', ''),
        'feed_end': row.get('feed_end_date', ''),
    }


def load_rec():
    if os.path.exists(REC):
        try:
            return json.load(open(REC, encoding='utf-8'))
        except Exception:
            pass
    return {}


def save_rec(d):
    os.makedirs(os.path.dirname(REC), exist_ok=True)
    with open(REC, 'w', encoding='utf-8') as fp:
        json.dump(d, fp, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- 远程 zip

def _range(url, start, end):
    req = urllib.request.Request(url, headers={
        'Range': 'bytes=%d-%d' % (start, end), 'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def _resolve(asset_id):
    """API 资源接口返回 302，取出带签名的真实地址（Range 要打到这里）。"""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(
        API_ASSET % asset_id,
        headers={'Accept': 'application/octet-stream', 'User-Agent': UA})
    try:
        return opener.open(req, timeout=60).geturl()
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            return e.headers['Location']
        raise


def _total(url):
    req = urllib.request.Request(url, headers={
        'Range': 'bytes=0-0', 'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        cr = r.headers.get('Content-Range', '')      # bytes 0-0/60914285
        if '/' in cr:
            return int(cr.split('/')[-1])
    raise RuntimeError('拿不到 zip 长度')


def _central_dir(url, total):
    """尾部 64 KB 里找 EOCD，再读中央目录，返回 {文件名: 条目}。"""
    tail_len = min(65557, total)
    tail = _range(url, total - tail_len, total - 1)
    i = tail.rfind(b'PK\x05\x06')
    if i < 0:
        raise RuntimeError('zip 没有 EOCD')
    n_all = struct.unpack('<H', tail[i + 10:i + 12])[0]
    cd_size, cd_off = struct.unpack('<II', tail[i + 12:i + 20])
    cd = _range(url, cd_off, cd_off + cd_size - 1)
    out, p = {}, 0
    for _ in range(n_all):
        if cd[p:p + 4] != b'PK\x01\x02':
            raise RuntimeError('中央目录损坏 @%d' % p)
        method = struct.unpack('<H', cd[p + 10:p + 12])[0]
        csize = struct.unpack('<I', cd[p + 20:p + 24])[0]
        fnl = struct.unpack('<H', cd[p + 28:p + 30])[0]
        exl = struct.unpack('<H', cd[p + 30:p + 32])[0]
        cml = struct.unpack('<H', cd[p + 32:p + 34])[0]
        lho = struct.unpack('<I', cd[p + 42:p + 46])[0]
        name = cd[p + 46:p + 46 + fnl].decode('utf-8', 'replace')
        out[name] = {'method': method, 'csize': csize, 'lho': lho}
        p += 46 + fnl + exl + cml
    return out


def _read_entry(url, ent):
    lho = ent['lho']
    blob = _range(url, lho, lho + ent['csize'] + 1024)
    if blob[:4] != b'PK\x03\x04':
        raise RuntimeError('本地头不对')
    fnl, exl = struct.unpack('<HH', blob[26:30])
    data = blob[30 + fnl + exl:30 + fnl + exl + ent['csize']]
    if ent['method'] == 8:
        return zlib.decompress(data, -15)
    return data


def remote_info(asset):
    """远程读新包的 feed_info.txt（几百字节），返回窗口与版本。"""
    url = _resolve(asset['id'])
    total = _total(url)
    cd = _central_dir(url, total)
    ent = cd.get('feed_info.txt')
    if not ent:
        return None
    raw = _read_entry(url, ent).decode('utf-8-sig')
    head, *lines = [x for x in raw.splitlines() if x.strip()]
    row = dict(zip(head.split(','), lines[0].split(',')))
    return {
        'size': total,
        'feed_version': row.get('feed_version', ''),
        'feed_start': row.get('feed_start_date', ''),
        'feed_end': row.get('feed_end_date', ''),
    }


# ---------------------------------------------------------------- 报告

def ymd(s):
    return '%s-%s-%s' % (s[:4], s[4:6], s[6:8]) if s and len(s) >= 8 else '?'


def latest_snapshot():
    """现有的车次快照里最新的一个——它才是当前在用的，决定「还能重做多久」。"""
    if not os.path.isdir(DIR_CACHE):
        return None
    ds = [d for d in os.listdir(DIR_CACHE)
          if len(d) == 10 and d[4] == '-' and os.path.isdir(os.path.join(DIR_CACHE, d))]
    return max(ds) if ds else None


def _days(a, b):
    """两个 YYYYMMDD 相差几天（必须按真实日历算，直接相减跨月会错）。"""
    from datetime import datetime
    return (datetime.strptime(str(a), '%Y%m%d') - datetime.strptime(str(b), '%Y%m%d')).days


def window_warning(old, new):
    """新窗口每天后移一天，旧快照哪天会跌出去。"""
    snap = latest_snapshot()
    if not snap or not new.get('feed_start'):
        return []
    try:
        s_old = int(old.get('feed_start') or 0)
        s_new = int(new['feed_start'])
        d = int(snap.replace('-', ''))
    except ValueError:
        return []
    if not s_old or s_new <= s_old:
        return []
    left = _days(d, s_new)
    out = ['  窗口前移 %d 天：最早可建池日期 %s → %s'
           % (_days(s_new, s_old), ymd(old['feed_start']), ymd(new['feed_start']))]
    if left > 0:
        out.append('  现有快照 cache/%s 仍在窗口内，约 %d 天后跌出（之后只能用已有缓存，'
                   '无法再用新包重建）' % (snap, left))
    else:
        out.append('  ⚠ cache/%s 已跌出新包窗口，新包无法重建这一天' % snap)
    return out


def cmd_check(download=False):
    if not os.path.exists(ZIP):
        raise SystemExit('本地没有车次包：%s\n先手动下载一份，或跑 --record 也不会成功。' % ZIP)
    loc = local_info()
    rec = load_rec()

    print('车次包检查（%s）' % REPO)
    print('  本地 zip    %8.1f KB   下载于 %s'
          % (loc['size'] / 1024.0, rec.get('mtime') or loc['mtime']))
    print('             feed_version %s   窗口 %s → %s'
          % (loc['feed_version'] or '?', ymd(loc['feed_start']), ymd(loc['feed_end'])))

    if not rec:
        rec = dict(loc, checked_at=time.strftime('%Y-%m-%d %H:%M'))
        save_rec(rec)
        print('  （首次检查，已把当前文件记为基线：%s）' % os.path.relpath(REC, BASE))

    print('\n  查询 GitHub…')
    try:
        d = json.loads(urllib.request.urlopen(
            urllib.request.Request(API_LATEST, headers={'User-Agent': UA}),
            timeout=60).read())
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise SystemExit('  GitHub API 被限流（未认证每小时 60 次），过会儿再试。')
        raise SystemExit('  查询失败：HTTP %s' % e.code)
    except Exception as e:
        raise SystemExit('  查询失败（网络不通？）：%s' % e)

    tag, pub = d.get('tag_name'), (d.get('published_at') or '')[:16].replace('T', ' ')
    asset = next((a for a in d.get('assets') or [] if a['name'] == ASSET), None)
    if not asset:
        raise SystemExit('  这个 release 里没有 %s' % ASSET)

    print('  最新 release %s   发布 %s UTC' % (tag, pub))
    print('             %s  %.1f KB' % (ASSET, asset['size'] / 1024.0))

    if asset['size'] == rec.get('size'):
        print('\n  与本地记录一致（%d 字节），没有新包。' % asset['size'])
        print('  上次检查 %s' % rec.get('checked_at', '?'))
        return 0

    print('\n  大小与本地记录不同（%+.1f KB），读新包的 feed_info…'
          % ((asset['size'] - rec.get('size', 0)) / 1024.0))
    try:
        rem = remote_info(asset)
    except Exception as e:
        print('  读远程 feed_info 失败：%s' % e)
        print('  只报大小差异：本地 %.1f KB → 新版 %.1f KB'
              % (rec.get('size', 0) / 1024.0, asset['size'] / 1024.0))
        return 1

    print('             feed_version %s   窗口 %s → %s'
          % (rem['feed_version'] or '?', ymd(rem['feed_start']), ymd(rem['feed_end'])))

    same_ver = rem['feed_version'] and rem['feed_version'] == rec.get('feed_version')
    print()
    if same_ver:
        print('  ● 有新包，但 feed_version 没变（%s）——多半只是重新打包，内容大概率相同。'
              % rem['feed_version'])
    else:
        print('  ● 有新包：feed_version %s → %s，大小 %+.1f KB'
              % (rec.get('feed_version') or '?', rem['feed_version'],
                 (rem['size'] - rec.get('size', 0)) / 1024.0))
    for line in window_warning(rec, rem):
        print(line)

    if download:
        print('\n  开始下载 %.1f MB（国际出口实测约 20 KB/s，可能要 50 分钟）…'
              % (asset['size'] / 1048576.0))
        tmp = ZIP + '.new'
        with urllib.request.urlopen(
                urllib.request.Request(
                    API_ASSET % asset['id'],
                    headers={'Accept': 'application/octet-stream', 'User-Agent': UA}),
                timeout=3600) as r, open(tmp, 'wb') as fp:
            n = 0
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                fp.write(b)
                n += len(b)
                print('    %.1f / %.1f MB' % (n / 1048576.0, asset['size'] / 1048576.0),
                      end='\r')
        print()
        os.replace(tmp, ZIP)
        loc = local_info()
        save_rec(dict(loc, tag=tag, checked_at=time.strftime('%Y-%m-%d %H:%M')))
        print('  已替换为 %s，本地记录已更新。' % tag)
        print('  注意：走廊的车次池仍是旧包建的 —— 要重建请用 '
              '`python chaiche.py warm <key> --fresh --from-gtfs`')
        return 0

    print('\n  下载：python chaiche.py sync --feed --download（%.1f MB）'
          % (asset['size'] / 1048576.0))
    return 0


def cmd_record():
    loc = local_info()
    if not loc:
        raise SystemExit('本地没有车次包：%s' % ZIP)
    old = load_rec()
    save_rec(dict(loc, tag=old.get('tag'),
                  checked_at=time.strftime('%Y-%m-%d %H:%M')))
    print('已记录本地车次包：%s' % os.path.relpath(REC, BASE))
    for k, v in loc.items():
        print('  %-14s %s' % (k, v))
    return 0


def main():
    argv = sys.argv[1:]
    if '--record' in argv:
        return cmd_record()
    return cmd_check(download='--download' in argv)


if __name__ == '__main__':
    sys.exit(main())
