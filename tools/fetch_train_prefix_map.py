#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_train_prefix_map.py — 12306「新旧车次对比查询」内嵌对照表抓取与差异（零依赖、只读）

数据来源：铁路 12306 H5 页面
  https://mobile.12306.cn/otsmobile/h5/otsbussiness/trainPrefix/trainPrefix.html?tab=t2
页面把**全量对照数据静态内嵌在前端 JS**（文件名带 hash，随时会变），不是逐次查接口。
HTML 里的 script src 是相对路径，需从 HTML 动态解析，不要写死 hash。

JS 里有两个四元组数组块：
  · EXAMPLE_LIST —— 页面展示的 5 条示例（不是真实数据，必须排除）
  · DATA         —— 真实对照表，元素是 [旧车次, 始发, 终到, 新车次]
本脚本取「元素最多的连续四元组数组块」作为 DATA，避免把示例混进统计。

产出（默认目录 data/train_prefix_map/）：
  raw/trainPrefix.<hash>_<日期>.js        原始 JS 字节（原件，JS 变 hash 后仍可复现解析）
  train_prefix_map_<日期>.json            带元数据的快照
  diff_<旧日期>_<新日期>.md / .json       两份快照的差异（--diff 时）

用法（工作目录为项目根）：
  python tools/fetch_train_prefix_map.py                    # 抓当前并留存快照 + 原件
  python tools/fetch_train_prefix_map.py --check           # 只查 JS hash 有没有变，不写文件
  python tools/fetch_train_prefix_map.py --diff A.json B.json --out md
  python tools/fetch_train_prefix_map.py --diff-latest     # 自动取最近两份快照做差异
  python tools/fetch_train_prefix_map.py --date 2026-11-24

退出码：0 正常 / 1 抓取或解析失败 / 2（--check 时）JS 已变化

注意：官方在页面上标注「列车车次变更信息以最终运行图为准」；
本表当前只覆盖第一批普速旅客列车，**不含 G/D/C 动车组、不含货运**。
第二批（12 月下旬动车组改号）上线后同一页面的 DATA 数组会更新，届时重新抓取即可。
"""
import argparse
import collections
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'data', 'train_prefix_map')
RAW = os.path.join(OUT, 'raw')

PAGE = ('https://mobile.12306.cn/otsmobile/h5/otsbussiness/'
        'trainPrefix/trainPrefix.html?tab=t2')
UA = ('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) '
      'AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148')

# 连续四元组数组块：[[ "...","...","...","..." ], ...]
QUAD = re.compile(r'\["([^"]{1,12})","([^"]{1,40})","([^"]{1,40})","([^"]{1,12})"\]')
BLOCK = re.compile(
    r'\[(?:\["[^"]{1,12}","[^"]{1,40}","[^"]{1,40}","[^"]{1,12}"\],?){2,}\]')
MIN_ROWS = 100          # DATA 至少这么多条，否则视为解析失败/空表
SCRIPT_HINT = 'trainPrefix'


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': UA,
                                               'Referer': PAGE})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def find_js_url(html):
    srcs = re.findall(r'<script[^>]*src=["\']([^"\']+)', html)
    hits = [s for s in srcs if SCRIPT_HINT in s and not s.startswith('http')]
    if not hits:
        raise RuntimeError('HTML 里找不到 trainPrefix 的 JS 路径，页面结构可能变了：%r' % srcs[-8:])
    return urllib.parse.urljoin(PAGE, hits[0])


def parse_js(js_text):
    """返回 (DATA 行列表, 示例条数, 所有块的元素数列表)。"""
    blocks = []
    for m in BLOCK.finditer(js_text):
        rows = [list(x) for x in QUAD.findall(m.group(0))]
        if rows:
            blocks.append(rows)
    if not blocks:
        raise RuntimeError('JS 里找不到四元组数组块，解析器需要更新')
    sizes = [len(b) for b in blocks]
    data = blocks[sizes.index(max(sizes))]
    examples = sum(n for n in sizes if n != max(sizes))
    if len(data) < MIN_ROWS:
        raise RuntimeError('DATA 只有 %d 条（< %d），疑似解析失败或表被清空；块大小 %s'
                           % (len(data), MIN_ROWS, sizes))
    # 基本格式校验：旧/新车次必须是字母或数字开头，中间站名必须是中文
    bad = [r for r in data if not re.match(r'^[A-Za-z]?\d{1,5}$', r[0])
           or not re.match(r'^[A-Za-z]{0,2}\d{1,5}$', r[3])]
    if bad:
        raise RuntimeError('有 %d 条格式异常，前 3 条：%s' % (len(bad), bad[:3]))
    return data, examples, sizes


def prefix_of(code):
    m = re.match(r'^([A-Za-z]+)', code or '')
    return m.group(1).upper() if m else ''


def prefix_counts(rows, idx):
    return dict(collections.Counter(prefix_of(r[idx]) or '(纯数字)' for r in rows))


def build_snapshot(js_bytes, js_url, data, examples, sizes, now):
    day = now.strftime('%Y-%m-%d')
    fname = os.path.basename(urllib.parse.urlparse(js_url).path)
    stem, ext = os.path.splitext(fname)
    raw_name = '%s_%s%s' % (stem, day, ext)
    return {
        'snapshot_date': day,
        'fetched_at': now.strftime('%Y-%m-%d %H:%M:%S'),
        'source': '铁路12306「新旧车次对比查询」H5 页面内嵌静态表（DATA 数组）',
        'page_url': PAGE,
        'js_url': js_url,
        'js_filename': fname,
        'js_sha256': sha256_bytes(js_bytes),
        'js_bytes': len(js_bytes),
        'raw_file': 'data/train_prefix_map/raw/' + raw_name,
        'array_block_sizes': sizes,
        'example_rows_excluded': examples,
        'rows': len(data),
        'old_prefix_counts': prefix_counts(data, 0),
        'new_prefix_counts': prefix_counts(data, 3),
        'caveat': ('官方标注「列车车次变更信息以最终运行图为准」；'
                   '当前只覆盖第一批普速旅客列车，不含 G/D/C 动车组与货运；'
                   '第二批（12 月下旬）上线后本表会更新'),
        'fields': ['old', 'from', 'to', 'new'],
        'data': [{'old': r[0], 'from': r[1], 'to': r[2], 'new': r[3]} for r in data],
    }


def save_snapshot(snap, js_bytes, date_arg=None, force=False):
    os.makedirs(RAW, exist_ok=True)
    day = date_arg or snap['snapshot_date']
    raw_path = os.path.join(RAW, os.path.basename(snap['raw_file']))
    # 原件按 (hash, 日期) 命名，同一天重复抓到相同内容不重复写
    if not os.path.exists(raw_path):
        with open(raw_path, 'wb') as fp:
            fp.write(js_bytes)
    elif sha256_bytes(open(raw_path, 'rb').read()) != snap['js_sha256']:
        stem, ext = os.path.splitext(raw_path)
        raw_path = '%s_%s%s' % (stem, snap['fetched_at'].split()[1].replace(':', ''), ext)
        with open(raw_path, 'wb') as fp:
            fp.write(js_bytes)
        snap['raw_file'] = 'data/train_prefix_map/raw/' + os.path.basename(raw_path)

    out = os.path.join(OUT, 'train_prefix_map_%s.json' % day)
    if os.path.exists(out):
        old = json.load(open(out, encoding='utf-8'))
        if old.get('js_sha256') == snap['js_sha256'] and old.get('rows') == snap['rows']:
            print('同日快照已存在且内容一致，跳过写入：%s' % out)
            return out, old
        if force:
            print('--force：覆盖同日快照 %s' % out)
        else:
            out = os.path.join(OUT, 'train_prefix_map_%s_%s.json' % (
                day, snap['fetched_at'].split()[1].replace(':', '')))
            print('同日内容有变，另存为：%s' % out)
    with open(out, 'w', encoding='utf-8') as fp:
        json.dump(snap, fp, ensure_ascii=False, indent=1)
    return out, snap


def key_of(r):
    return (r['old'], r['from'], r['to'])


def diff_snapshots(a, b):
    ma = {key_of(r): r for r in a['data']}
    mb = {key_of(r): r for r in b['data']}
    added = [mb[k] for k in sorted(mb.keys() - ma.keys())]
    removed = [ma[k] for k in sorted(ma.keys() - mb.keys())]
    # 同一 (旧车次, 区间) 但新号变了
    changed = [{'old': k[0], 'from': k[1], 'to': k[2],
                'new_before': ma[k]['new'], 'new_after': mb[k]['new']}
               for k in sorted(ma.keys() & mb.keys())
               if ma[k]['new'] != mb[k]['new']]
    return {
        'from': a['snapshot_date'], 'to': b['snapshot_date'],
        'from_fetched_at': a['fetched_at'], 'to_fetched_at': b['fetched_at'],
        'js_hash_before': a['js_sha256'], 'js_hash_after': b['js_sha256'],
        'js_changed': a['js_sha256'] != b['js_sha256'],
        'js_url_before': a['js_url'], 'js_url_after': b['js_url'],
        'rows_before': a['rows'], 'rows_after': b['rows'],
        'rows_delta': b['rows'] - a['rows'],
        'old_prefix_before': a['old_prefix_counts'], 'old_prefix_after': b['old_prefix_counts'],
        'new_prefix_before': a['new_prefix_counts'], 'new_prefix_after': b['new_prefix_counts'],
        'added_count': len(added), 'removed_count': len(removed),
        'changed_count': len(changed),
        'unchanged_count': len(ma.keys() & mb.keys()) - len(changed),
        'added': added, 'removed': removed, 'changed': changed,
    }


def diff_text(d):
    L = []
    L.append('# 12306 新旧车次对照表差异：%s → %s' % (d['from'], d['to']))
    L.append('')
    L.append('| 项 | 值 |')
    L.append('|---|---|')
    L.append('| JS hash 是否变化 | %s |' % ('是' if d['js_changed'] else '否'))
    L.append('| 条数 | %d → %d（%+d） |' % (d['rows_before'], d['rows_after'], d['rows_delta']))
    L.append('| 新增旧车次 | %d |' % d['added_count'])
    L.append('| 消失旧车次 | %d |' % d['removed_count'])
    L.append('| 同一旧车次改号结果变化 | %d |' % d['changed_count'])
    L.append('| 未变 | %d |' % d['unchanged_count'])
    L.append('')
    L.append('- 旧 JS：`%s`' % d['js_url_before'])
    L.append('- 新 JS：`%s`' % d['js_url_after'])
    L.append('- 抓取时间：%s / %s' % (d['from_fetched_at'], d['to_fetched_at']))
    L.append('')
    for title, key in (('新增', 'added'), ('消失', 'removed'), ('改号结果变化', 'changed')):
        rows = d[key]
        if not rows:
            L.append('## %s：0 条' % title)
            L.append('')
            continue
        L.append('## %s：%d 条%s' % (title, len(rows), '（最多列 30 条）' if len(rows) > 30 else ''))
        L.append('')
        L.append('| 旧车次 | 区间 | 新车次/变化 |')
        L.append('|---|---|---|')
        for r in rows[:30]:
            if key == 'changed':
                val = '%s → %s' % (r['new_before'], r['new_after'])
            else:
                val = r.get('new', '')
            L.append('| %s | %s→%s | %s |' % (r['old'], r['from'], r['to'], val))
        L.append('')
    return '\n'.join(L)


def list_snapshots():
    if not os.path.isdir(OUT):
        return []
    fs = [os.path.join(OUT, f) for f in os.listdir(OUT)
          if re.match(r'^train_prefix_map_\d{4}-\d{2}-\d{2}(_\d{4})?\.json$', f)]
    return sorted(fs)


def main():
    ap = argparse.ArgumentParser(description='12306 新旧车次对照表抓取与差异（零依赖）')
    ap.add_argument('--date', help='快照日期标记 YYYY-MM-DD（默认今天）')
    ap.add_argument('--force', action='store_true', help='同日内容变化时直接覆盖（默认另存）')
    ap.add_argument('--check', action='store_true', help='只查 JS hash 是否变化，不写文件')
    ap.add_argument('--diff', nargs=2, metavar=('OLD', 'NEW'), help='对比两份快照 JSON')
    ap.add_argument('--diff-latest', action='store_true', help='对比最近两份快照')
    ap.add_argument('--out', choices=['md', 'json', 'both'], default='both',
                    help='差异输出格式（默认 md + json）')
    a = ap.parse_args()

    if a.diff or a.diff_latest:
        if a.diff_latest:
            fs = list_snapshots()
            if len(fs) < 2:
                print('ERROR: 快照不足两份，无法做差异：%s' % fs)
                return 1
            pair = (fs[-2], fs[-1])
        else:
            pair = tuple(a.diff)
        A = json.load(open(pair[0], encoding='utf-8'))
        B = json.load(open(pair[1], encoding='utf-8'))
        d = diff_snapshots(A, B)
        print('差异 %s → %s：条数 %+d，新增 %d / 消失 %d / 改号变化 %d，JS %s' % (
            d['from'], d['to'], d['rows_delta'], d['added_count'], d['removed_count'],
            d['changed_count'], '已变' if d['js_changed'] else '未变'))
        stem = 'diff_%s_%s' % (d['from'], d['to'])
        os.makedirs(OUT, exist_ok=True)
        if a.out in ('json', 'both'):
            p = os.path.join(OUT, stem + '.json')
            with open(p, 'w', encoding='utf-8') as fp:
                json.dump(d, fp, ensure_ascii=False, indent=1)
            print('写出', p)
        if a.out in ('md', 'both'):
            p = os.path.join(OUT, stem + '.md')
            with open(p, 'w', encoding='utf-8') as fp:
                fp.write(diff_text(d))
            print('写出', p)
        return 0

    # 抓取
    try:
        html = http_get(PAGE).decode('utf-8', 'replace')
        js_url = find_js_url(html)
        js_bytes = http_get(js_url)
        js_text = js_bytes.decode('utf-8', 'replace')
        data, examples, sizes = parse_js(js_text)
    except Exception as e:
        print('ERROR: 抓取/解析失败：%s' % e)
        return 1

    now = datetime.datetime.now()
    snap = build_snapshot(js_bytes, js_url, data, examples, sizes, now)
    print('JS: %s' % js_url)
    print('  bytes=%d sha256=%s' % (snap['js_bytes'], snap['js_sha256']))
    print('  数组块大小=%s（取最大块为 DATA，排除示例 %d 条）' % (sizes, examples))
    print('  真实对照 %d 条；旧字头 %s；新字头 %s' % (
        snap['rows'], snap['old_prefix_counts'], snap['new_prefix_counts']))

    if a.check:
        fs = list_snapshots()
        if not fs:
            print('JS hash：尚无基线快照（这是第一份）')
            return 2
        last = json.load(open(fs[-1], encoding='utf-8'))
        changed = last.get('js_sha256') != snap['js_sha256']
        print('与 %s 对比：JS %s；条数 %d → %d' % (
            last['snapshot_date'], '已变化' if changed else '未变化',
            last['rows'], snap['rows']))
        return 2 if changed else 0

    out, saved = save_snapshot(snap, js_bytes, a.date, a.force)
    print('快照：%s' % out)
    print('原件：%s' % saved['raw_file'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
