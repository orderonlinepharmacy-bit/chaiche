# -*- coding: utf-8 -*-
"""用 chinese-railway-gtfs 的 lines.json（官方线路站表 + 里程）生成 corridors/*.json。

lines.json 每条线路是一串车站，字段含义（按实际观察）：
    [线名, 站名, 电报码(TMIS), ?, 站序/编号, 路局, 省份, 累计里程, 区间里程,
     是否办客, 接轨线1, _, 接轨线2, ...]

关键价值：
  1. 里程是官方线路里程（工务口径），比手估准得多。
     例：京哈 兴隆县西 93→121、安匠 112→165、双城北 1140→1196。
  2. 每站的「接轨线」= 转线分岔点，可用来做径路否定，取代手工配的 extra_probes。
  3. 759 条线路全在里面 → 新增走廊不用再手写站表，一条命令即可。

用法：
    python import_lines.py                      # 重建内置三条走廊
    python import_lines.py --show jingha        # 打印某条走廊站表
    python import_lines.py --list 高速          # 搜索线名
    python import_lines.py --add hukun 沪昆高速线 --name 沪昆高铁
    python import_lines.py --add jingguang 京广高速线+京广高速线京石段 ...
    python import_lines.py --sync               # 拉取官方最新 lines.json，比差异并应用

多段拼接时用 '+'，用 --gap 指定段与段之间的里程缺口（默认 0）。
旧文件会自动备份到 corridors/_estimated/。

--sync 的三种模式：
    --sync --check    只查有没有新版本（1 次 API 请求，秒回），不下载
    --sync --dry-run  下载并比对，报告差异，但不写 corridors
    --sync            下载 → 比对 → 应用 → 报告（默认）
"""
import json, os, sys, shutil, hashlib, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
LINES = os.path.join(BASE, 'data', 'gtfs', 'lines.json')
N2C = json.load(open(os.path.join(BASE, 'data', 'stations.json'), encoding='utf-8'))
DIR_COR = os.path.join(BASE, 'corridors')
DIR_EST = os.path.join(DIR_COR, '_estimated')
VER = os.path.join(BASE, 'data', 'gtfs', 'version.json')
DIR_SNAP = os.path.join(BASE, 'data', 'gtfs', 'history')

REPO = 'wensimehrp/chinese-railway-gtfs'
API_LATEST = 'https://api.github.com/repos/%s/releases/latest' % REPO
UA = 'chaiche/1.0 (+local rail tool)'

CHAINS = {
    'jinghu': {'name': '京沪高铁', 'segs': [('京沪高速线', 0)]},
    # 京沈段止于沈阳(696)，沈哈段起于沈阳北。沈阳—沈阳北约 2 km。
    'jingha': {'name': '京哈高铁',
               'segs': [('京哈高速线京沈段', 0), ('京哈高速线沈哈段', 2)]},
    'nanguang': {'name': '南广高铁', 'segs': [('南广线', 0)]},
}


def opt(name, default=None):
    if name in sys.argv:
        i = sys.argv.index(name)
        return sys.argv[i + 1] if i + 1 < len(sys.argv) else default
    return default


def km_of(s):
    s = (s or '').strip()
    if not s:
        return None
    if s.endswith('km'):
        s = s[:-2]
    s = s.replace(',', '')          # 官方里程带千分位：'1,023km'
    try:
        return float(s)
    except ValueError:
        return None


def junctions(rows):
    """站名 → 接轨线路（去掉空白、去重），用作转线分岔点。"""
    out = {}
    for r in rows:
        j = [x.strip() for x in r[10:] if x and x.strip()]
        if j:
            out[r[1].strip()] = j
    return out


def seg_spec(seg):
    """chain 条目 → (线名, 接续 km, 起始站, 终止站)。

    两元素 `[线名, gap]` 表示整条官方线；四元素 `[线名, gap, 起点站, 终点站]`
    表示只取这条线上的一段，起点站在线序里靠后就**自动反向**——
    跨线走廊常常要倒着接（合蚌高速线的线序是 蚌埠南→合肥，而走廊要从合肥那头往北走）。
    缺省用 None 表示「从这头到那头」。
    """
    seg = list(seg)
    name = seg[0]
    gap = seg[1] if len(seg) > 1 else 0
    lo = seg[2] if len(seg) > 2 and seg[2] else None
    hi = seg[3] if len(seg) > 3 and seg[3] else None
    return name, gap, lo, hi


def build(spec, lines):
    stations, skipped, junc = [], [], {}
    offset = 0.0
    prev_last = None
    for seg in spec['segs']:
        seg_name, gap, lo, hi = seg_spec(seg)
        gap = float(gap or 0)
        rows = lines.get(seg_name)
        if not rows:
            raise SystemExit('lines.json 里没有线路：%s（用 --list 搜索线名）' % seg_name)

        # 站区间切片：不合法的站名必须报错，静默取整条线会把走廊撑坏
        flip = False
        if lo or hi:
            names = [r[1].strip() for r in rows]
            if lo and lo not in names:
                raise SystemExit('%s 上没有站「%s」' % (seg_name, lo))
            if hi and hi not in names:
                raise SystemExit('%s 上没有站「%s」' % (seg_name, hi))
            i = names.index(lo) if lo else 0
            j = names.index(hi) if hi else len(names) - 1
            if i > j:
                i, j = j, i
                flip = True
            rows = list(rows[i:j + 1])
            if flip:
                rows.reverse()

        if prev_last is not None:
            offset = prev_last + gap
        sign = -1.0 if flip else 1.0
        first_km = km_of(rows[0][7]) or 0.0
        for r in rows:
            nm = r[1].strip()
            km = km_of(r[7])
            if km is None:
                continue
            km_abs = offset + (km - first_km) * sign
            code = N2C.get(nm)
            if not code:
                skipped.append(nm)
                continue
            if stations and stations[-1]['name'] == nm:
                continue
            stations.append({'name': nm, 'code': code, 'km': round(km_abs, 1)})
            jx = [x.strip() for x in r[10:] if x and x.strip()]
            if jx:
                junc[nm] = jx
        prev_last = offset + ((km_of(rows[-1][7]) or 0) - first_km) * sign

    chain = []
    for seg in spec['segs']:
        n, g, lo, hi = seg_spec(seg)
        chain.append([n, g] if not (lo or hi) else [n, g, lo, hi])

    out = {
        'name': spec['name'],
        # chain 是自动同步的钥匙：没有它，--sync 就不知道该拿哪几段官方线路来重建
        'chain': chain,
        'source': 'chinese-railway-gtfs lines.json @20261025（官方线路里程）',
        'km_note': '里程取自官方线路站表（%s），全线 %.0f km；线路所/无 12306 码的站已剔除，'
                   '不影响越行判定（越行必有一方在办客站停站）'
                   % (' + '.join(seg_spec(s)[0] for s in spec['segs']), stations[-1]['km']),
        'extra_probes': spec.get('extra_probes') or [],
        # 补充走廊标记：为跨线盲区手工拼的线路，sync 重建时必须原样留住，
        # 否则下一轮同步会把它变回普通走廊、抢走车站页的默认线。
        'supplement': bool(spec.get('supplement')),
        'junctions': junc,
        'stations': stations,
    }
    bad = [(a['name'], b['name']) for a, b in zip(stations, stations[1:])
           if b['km'] <= a['km']]
    return out, skipped, bad


def write(key, spec, lines, quiet=False):
    oldp = os.path.join(DIR_COR, key + '.json')
    old = {}
    if os.path.exists(oldp):
        old = json.load(open(oldp, encoding='utf-8'))
        os.makedirs(DIR_EST, exist_ok=True)
        bak = os.path.join(DIR_EST, key + '.json')
        if not os.path.exists(bak):
            shutil.copy2(oldp, bak)
    spec.setdefault('extra_probes', old.get('extra_probes') or [])

    out, skipped, bad = build(spec, lines)
    with open(oldp, 'w', encoding='utf-8') as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)
    if not quiet:
        print('%-10s %-8s %2d 站  全长 %6.0f km  剔除 %d 站  单调性:%s  分岔点 %d 个'
              % (key, out['name'], len(out['stations']), out['stations'][-1]['km'],
                 len(skipped), 'OK' if not bad else 'BAD %s' % bad, len(out['junctions'])))
        if skipped:
            print('           剔除：' + '、'.join(skipped))
    return out, skipped, bad


# ══════════════════════════════════════════════════════════════
#  自动同步：从 GitHub Releases 拉官方最新 lines.json，比对并应用
# ══════════════════════════════════════════════════════════════

def _now():
    return datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')


def http_get(url, headers=None, timeout=60):
    h = {'User-Agent': UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def load_version():
    if os.path.exists(VER):
        try:
            return json.load(open(VER, encoding='utf-8'))
        except Exception:
            pass
    return {}


def save_version(v):
    os.makedirs(os.path.dirname(VER), exist_ok=True)
    with open(VER, 'w', encoding='utf-8') as fp:
        json.dump(v, fp, ensure_ascii=False, indent=1)


def get_latest():
    """1 次 API 请求同时拿到 tag、发布时间和 assets 清单。"""
    try:
        d = json.loads(http_get(API_LATEST))
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise SystemExit('GitHub API 被限流（未认证每小时 60 次）。过一会儿再试，'
                             '或直接用现有的 lines.json 工作。')
        raise SystemExit('查询 GitHub 失败：HTTP %s' % e.code)
    except Exception as e:
        raise SystemExit('查询 GitHub 失败（网络不通？）：%s' % e)
    assets = {}
    for a in d.get('assets') or []:
        assets[a['name']] = a
    return d.get('tag_name'), d.get('published_at'), assets


def download_lines(assets):
    a = assets.get('lines.json')
    if not a:
        raise SystemExit('这个 release 没有 lines.json（现有：%s）' % ', '.join(assets))
    errs = []
    # 通道 1：直连 CDN（快，但 objects.githubusercontent.com 在部分网络下 502）
    try:
        raw = http_get(a['browser_download_url'], timeout=180)
        if raw.lstrip()[:1] == b'{':
            return raw
        errs.append('直连返回的不是 JSON（%d 字节）' % len(raw))
    except Exception as e:
        errs.append('直连失败：%s' % e)
    # 通道 2：API 资源通道（慢，实测约 1 MB/min，但稳）
    print('  直连不通，走 API 通道（约 700 KB，可能要 30–60 秒）…')
    try:
        raw = http_get('https://api.github.com/repos/%s/releases/assets/%d' % (REPO, a['id']),
                       {'Accept': 'application/octet-stream'}, 900)
        if raw.lstrip()[:1] == b'{':
            return raw
        errs.append('API 返回的不是 JSON（%d 字节）' % len(raw))
    except Exception as e:
        errs.append('API 通道失败：%s' % e)
    raise SystemExit('下载 lines.json 失败：\n  ' + '\n  '.join(errs))


def diff_corridor(old, new):
    """逐项比对走廊定义，只返回真正的变化（里程阈值 0.5 km）。"""
    res = []
    o_st = old.get('stations') or []
    n_st = new.get('stations') or []
    oi = {s['name']: i for i, s in enumerate(o_st)}
    ni = {s['name']: i for i, s in enumerate(n_st)}

    added = [s for s in ni if s not in oi]
    removed = [s for s in oi if s not in ni]
    if added:
        res.append(('新增站', ['%s（第 %d 站，%.0f km）' % (x, ni[x] + 1, new['stations'][ni[x]]['km'])
                           for x in added]))
    if removed:
        res.append(('消失站', ['%s（原第 %d 站）' % (x, oi[x] + 1) for x in removed]))

    # 站集合没变但顺序变了
    if not added and not removed and len(o_st) == len(n_st):
        moved = [s for s in ni if oi.get(s) != ni[s]]
        if moved:
            res.append(('站序变化', ['%s：第 %d → 第 %d 站' % (x, oi[x] + 1, ni[x] + 1)
                                 for x in moved[:8]]))

    km = []
    for name, i in ni.items():
        if name in oi:
            a, b = o_st[oi[name]].get('km'), n_st[i].get('km')
            if a is not None and b is not None and abs(a - b) >= 0.5:
                km.append('%s：%.1f → %.1f km（%+.1f）' % (name, a, b, b - a))
    if km:
        res.append(('里程修正', km))

    jo = old.get('junctions') or {}
    jn = new.get('junctions') or {}
    jd = []
    for name in sorted(set(jo) | set(jn)):
        a, b = set(jo.get(name) or []), set(jn.get(name) or [])
        if a != b:
            bits = []
            if b - a:
                bits.append('接入 ' + '/'.join(sorted(b - a)))
            if a - b:
                bits.append('移除 ' + '/'.join(sorted(a - b)))
            jd.append('%s：%s' % (name, '，'.join(bits)))
    if jd:
        res.append(('分岔点', jd))
    return res


def rebuild_one(key, lines, dry=False):
    """按 corridor 里记录的 chain 重建；返回 (状态, 变更列表, 说明)。"""
    p = os.path.join(DIR_COR, key + '.json')
    try:
        old = json.load(open(p, encoding='utf-8'))
    except Exception as e:
        return 'bad', [], '读取失败：%s' % e

    chain = old.get('chain')
    if chain:
        # 原样透传：四元素条目带站区间（跨线走廊），降成两元素会静默退化成整条线
        segs = [list(c) for c in chain]
        name = old['name']
    elif key in CHAINS:
        segs = list(CHAINS[key]['segs'])
        name = CHAINS[key]['name']
    else:
        return 'nochain', [], '没有 chain 记录，也不知道对应哪几段官方线路，跳过'

    missing = [seg_spec(s)[0] for s in segs if seg_spec(s)[0] not in lines]
    if missing:
        return 'missing', [], '官方数据里找不到线路：%s（可能改名或撤销）' % '、'.join(missing)

    spec = {'name': name, 'segs': segs,
            'extra_probes': old.get('extra_probes') or [],
            'supplement': old.get('supplement')}
    try:
        new, skipped, bad = build(spec, lines)
    except SystemExit as e:
        return 'failed', [], str(e)

    changes = diff_corridor(old, new)
    if changes and not dry:
        with open(p, 'w', encoding='utf-8') as fp:
            json.dump(new, fp, ensure_ascii=False, indent=1)
    note = ''
    if skipped:
        note = '剔除无电报码站：%s' % '、'.join(skipped)
    if bad:
        note += ('；' if note else '') + '里程非单调：%s' % bad
    return ('changed' if changes else 'same'), changes, note


def cmd_sync(check_only=False, dry_run=False):
    ver = load_version()
    print('查询官方最新数据…')
    tag, pub, assets = get_latest()
    a = assets.get('lines.json') or {}
    sz = ('%.0f KB' % (a['size'] / 1024.0)) if a.get('size') else '大小未知'
    print('  最新版本：%s（发布 %s，lines.json %s）' % (tag, (pub or '')[:10], sz))
    if ver.get('tag'):
        print('  本地版本：%s（%s 同步）' % (ver['tag'], ver.get('fetched_at', '?')))

    if ver.get('tag') == tag:
        print('\n已是最新，无需下载。')
        return 0

    if check_only:
        print('\n发现新版本：%s → %s' % (ver.get('tag') or '从未同步', tag))
        print('运行 `python import_lines.py --sync` 拉取并应用差异。')
        return 0

    print('\n正在下载…')
    raw = download_lines(assets)
    sha = hashlib.sha1(raw).hexdigest()
    new_lines = json.loads(raw.decode('utf-8'))

    same_content = (sha == ver.get('lines_sha1'))
    old_names = set(ver.get('line_names') or [])
    new_names = set(new_lines)

    if same_content and old_names:
        print('  内容比对：与本地完全一致（sha1 相同），仅版本号更新。')
        ver.update({'tag': tag, 'published_at': pub, 'fetched_at': _now()})
        save_version(ver)
        print('\n线路数据无实质变化，走廊不需要重建。')
        return 0

    # 落盘：留一份历史，方便回溯「哪次调图改了什么」（dry-run 不写）
    if not dry_run:
        os.makedirs(DIR_SNAP, exist_ok=True)
        snap = os.path.join(DIR_SNAP, 'lines-%s.json' % tag)
        if not os.path.exists(snap):
            with open(snap, 'wb') as fp:
                fp.write(raw)

    print('  内容比对：%d 条线路 / %d 站次（旧：%s）'
          % (len(new_lines), sum(len(v) for v in new_lines.values()),
             ('%d 条 / %d 站次' % (ver.get('lines_count', 0), ver.get('stops_count', 0)))
             if ver.get('lines_count') else '无记录'))

    if old_names:
        added_l = sorted(new_names - old_names)
        removed_l = sorted(old_names - new_names)
        if added_l:
            print('\n官方新增线路 %d 条：' % len(added_l))
            for x in added_l[:12]:
                r = new_lines[x]
                print('  + %-26s %3d 站  %s → %s' % (x, len(r), r[0][1], r[-1][1]))
            if len(added_l) > 12:
                print('  …还有 %d 条' % (len(added_l) - 12))
        if removed_l:
            print('\n官方撤销/改名线路 %d 条：%s'
                  % (len(removed_l), '、'.join(removed_l[:8])))

    # 逐条走廊重建
    keys = sorted(f[:-5] for f in os.listdir(DIR_COR) if f.endswith('.json'))
    print('\n重建走廊（%d 条）：' % len(keys))
    summary = {'changed': [], 'same': [], 'other': []}
    for k in keys:
        status, changes, note = rebuild_one(k, new_lines, dry_run)
        if status == 'changed':
            summary['changed'].append((k, changes, note))
        elif status == 'same':
            summary['same'].append(k)
        else:
            summary['other'].append((k, status, note))

    if not summary['changed']:
        print('  所有走廊的站表与里程均无变化。')
    for k, changes, note in summary['changed']:
        print('  ● %s' % k)
        for label, items in changes:
            print('      %s：%s' % (label, '；'.join(items[:6])))
            if len(items) > 6:
                print('                …还有 %d 项' % (len(items) - 6))
        if note:
            print('      %s' % note)
    if summary['same']:
        print('  ○ %s 无变化' % '、'.join(summary['same']))
    for k, st, note in summary['other']:
        print('  ⚠ %s 未重建：%s' % (k, note))

    # 写版本记录
    ver.update({
        'tag': tag, 'published_at': pub, 'fetched_at': _now(),
        'lines_sha1': sha, 'lines_bytes': len(raw),
        'lines_count': len(new_lines),
        'stops_count': sum(len(v) for v in new_lines.values()),
        'line_names': sorted(new_names),
    })
    if not dry_run:
        if summary['changed']:
            ver['applied_at'] = _now()
        if os.path.exists(LINES):
            shutil.copy2(LINES, LINES + '.bak')
        with open(LINES, 'wb') as fp:
            fp.write(raw)
        save_version(ver)

    if dry_run:
        print('\n[dry-run] 未写入任何文件。')
        return 0

    if summary['changed']:
        print('\n已应用。注意：走廊站表变了，**旧的车次缓存对新站是空的**，')
        print('要按顺序做两步，否则新站会一直显示成踩空：')
        print('  1) 重建车次池（约几百次请求，可能限流，一条一条来）：')
        for k, _, _ in summary['changed']:
            print('       python chaiche.py warm %s --fresh' % k)
        print('  2) 重编网页数据并重新发布：')
        print('       python build_site.py <快照日期>')
    else:
        print('\n线路数据已更新（无走廊受影响），车次池和网页都不用动。')
    return 0


def main():
    if '--sync' in sys.argv:
        return cmd_sync(check_only='--check' in sys.argv,
                        dry_run='--dry-run' in sys.argv)

    lines = json.load(open(LINES, encoding='utf-8'))

    if '--list' in sys.argv:
        kw = sys.argv[sys.argv.index('--list') + 1] if len(sys.argv) > sys.argv.index('--list') + 1 else ''
        for k in sorted(lines):
            if not kw or kw in k:
                print('  %-24s %3d 站  %s → %s'
                      % (k, len(lines[k]), lines[k][0][1], lines[k][-1][1]))
        return

    if '--add' in sys.argv:
        i = sys.argv.index('--add')
        key = sys.argv[i + 1]
        chain = sys.argv[i + 2]
        gap = float(opt('--gap', 0))
        segs = []
        for part in chain.split('+'):
            part = part.strip()
            # 站区间切片：`合蚌高速线:合肥北城-蚌埠南`（起站在线序里靠后会自动反向）。
            # 只取一条线上的一段时用这个——跨线盲区拼的补充走廊全靠它。
            lo = hi = None
            if ':' in part:
                part, rng = part.split(':', 1)
                if '-' in rng:
                    lo, hi = (x.strip() for x in rng.split('-', 1))
            seg = [part.strip(), gap if segs else 0]
            if lo or hi:
                seg += [lo, hi]
            segs.append(seg)
        spec = {'name': opt('--name', key), 'segs': segs,
                'supplement': '--supplement' in sys.argv}
        out, skipped, bad = write(key, spec, lines)
        if bad:
            print('   [警告] 里程非单调：%s' % bad)
        print('   分岔点：' + '；'.join('%s→%s' % (k, '/'.join(v))
                                      for k, v in list(out['junctions'].items())[:8]))
        return

    show = opt('--show')
    if show:
        p = os.path.join(DIR_COR, show + '.json')
        if not os.path.exists(p):
            raise SystemExit('没有 %s' % p)
        c = json.load(open(p, encoding='utf-8'))
        print('== %s  (%d 站, 全长 %.0f km)' % (c['name'], len(c['stations']),
                                               c['stations'][-1]['km']))
        for s in c['stations']:
            j = c.get('junctions', {}).get(s['name'])
            print('   %-8s %-4s %7.1f  %s' % (s['name'], s['code'], s['km'],
                                              ('↔ ' + '/'.join(j)) if j else ''))
        return

    for key, spec in CHAINS.items():
        write(key, dict(spec), lines)


if __name__ == '__main__':
    main()
