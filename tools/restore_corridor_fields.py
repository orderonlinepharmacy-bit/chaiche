#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从旧版 corridors/ 备份回填「被 sync 抹掉的人工字段」。

背景
----
2026-11-14 的 `python chaiche.py sync` 用官方站表整条重写了 `corridors/`，
把三类人工维护信息一起抹掉，且 sync 之后报「sha1 相同」时**不会自愈**：

  · `hub_link: true`  —— 短联络线「站数 ≥5」豁免（`verify_corridor.py:126`）。
                          8 条 3–4 站的小线靠它才 PASS，抹掉后必然 FAIL。
  · 手工补进去的枢纽站 —— 官方新站表把 京广高速线 起点改成北京丰台
                          （北京西消失）、徐兰高速线 起点改成徐州东所
                          （徐州东消失）、郑太客专线 起点改成南阳寨
                          （郑州消失）、京港赣深段 终点改成光明城
                          （深圳北消失）。这些站本来就在官方表里，
                          新表撤了，走廊就少了首/末锚点。
  · `trim_note` / `kinds` / `vmax` / `vmax_seg` —— 见 --fields 说明。

本工具只读写 `corridors/*.json`，不碰判定代码、阈值、缓存与归档。

用法
----
    python tools/restore_corridor_fields.py --dry-run          # 只看会改什么
    python tools/restore_corridor_fields.py                    # 应用
    python tools/restore_corridor_fields.py --stations         # 连枢纽站一起补
    python tools/restore_corridor_fields.py --backup <dir>     # 换备份源

回填后必须重建受影响走廊的车次池并重跑 `verify_corridor.py --all`。
"""
import argparse
import glob
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COR = os.path.join(BASE, 'corridors')
DEFAULT_BACKUP = os.path.join(BASE, 'tmp', 'backup_20261106_1605', 'corridors')

# 只回填这些标量字段。kinds 已被 A 方案废止（kind_ok 恒真，代码不读），
# vmax / vmax_seg 需要成对出现才有意义，见 --fields 的说明。
SCALAR_FIELDS = ('hub_link',)

# --check 的期望基线（2026-11-17 回填后的既定状态）
EXPECTED_HUB_LINK = ('baxu', 'chaoling_hs', 'gouhai', 'huainan',
                     'longlong_ml', 'longzhang', 'ningtong', 'panying_hs')
VMAX_CANDIDATES = os.path.join(BASE, '2026-11-06_vmax校准候选_v01.json')


def check():
    """只读自检：`sync` 有没有再次把人工字段抹平。

    每日任务的 `chaiche.py sync` 在 lines sha1 变化时会重写 110 条 corridors，
    人工字段被抹平后 `verify_corridor` 会立刻大面积 FAIL（11-14 事故）。
    这里在 sync 之后立刻拦一道，避免带着残配置往下建池。
    """
    bad = []
    for key in EXPECTED_HUB_LINK:
        p = os.path.join(COR, key + '.json')
        if not os.path.exists(p):
            bad.append((key, 'hub_link', '文件不存在'))
            continue
        if not load(p).get('hub_link'):
            bad.append((key, 'hub_link', '缺少'))
    n_hub = sum(1 for k in EXPECTED_HUB_LINK
                if os.path.exists(os.path.join(COR, k + '.json'))
                and load(os.path.join(COR, k + '.json')).get('hub_link'))

    n_vmax = 0
    if os.path.exists(VMAX_CANDIDATES):
        with open(VMAX_CANDIDATES, encoding='utf-8') as f:
            rows = json.load(f).get('candidates') or []
        for r in rows:
            if not r.get('vmax_candidate'):
                continue
            p = os.path.join(COR, r['key'] + '.json')
            if not os.path.exists(p):
                bad.append((r['key'], 'vmax', '文件不存在'))
                continue
            c = load(p)
            if c.get('vmax') is None:
                bad.append((r['key'], 'vmax', '缺少'))
            if c.get('vmax_seg') is None:
                bad.append((r['key'], 'vmax_seg', '缺少'))
            if c.get('vmax') is not None and c.get('vmax_seg') is not None:
                n_vmax += 1

    print('人工字段自检：hub_link %d/%d，vmax+vmax_seg %d 条齐备'
          % (n_hub, len(EXPECTED_HUB_LINK), n_vmax))
    if bad:
        print('FAIL：%d 处缺失（多半是 `sync` 重写了 corridors/）' % len(bad))
        for k, f, why in bad:
            print('  %-22s %-9s %s' % (k, f, why))
        print('修复：python tools/restore_corridor_fields.py --stations，'
              '再 python tools/apply_vmax.py，然后重建受影响走廊的池')
        return 2
    print('OK：人工字段未被抹平')
    return 0


def load(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def save(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write('\n')


def km_offsets(bst, cst):
    """公共站的 (备份里程 - 当前里程) 集合。返回 (偏移值, 是否一致)。"""
    bm = {s['name']: s.get('km') for s in bst}
    offs = set()
    for s in cst:
        n = s['name']
        if n in bm and bm[n] is not None and s.get('km') is not None:
            offs.add(round(float(bm[n]) - float(s.get('km')), 1))
    if len(offs) == 1:
        return offs.pop(), True
    return None, False


def merge_stations(bst, cst):
    """把备份里有、当前没有的站补回。

    只处理「全部在队首」或「全部在队尾」两种形态——这是实测出现的形态
    （新官方表撤掉起/终点站）。中间站缺失说明官方表改了站序，属于需要
    人工判断的情况，本工具不擅自插，返回 None 让调用方报出来。

    返回 (新站表, 说明) 或 (None, 说明)。
    """
    bn = [s['name'] for s in bst]
    cn = [s['name'] for s in cst]
    missing = [n for n in bn if n not in cn]
    if not missing:
        return cst, None

    common = [n for n in bn if n in cn]
    if not common:
        return None, '备份与当前无公共站'
    first_common = bn.index(common[0])
    last_common = bn.index(common[-1])
    head = [s for s in bst[:first_common]]
    tail = [s for s in bst[last_common + 1:]]

    if len(missing) != len(head) + len(tail):
        return None, '缺失站在走廊中段（%s），官方站序可能已变，需人工判断' % '、'.join(missing)

    off, uniform = km_offsets(bst, cst)
    if not uniform:
        return None, '公共站里程偏移不一致，无法安全平移'

    out = []
    for s in head:
        d = dict(s)
        out.append(d)
    for s in cst:
        d = dict(s)
        if off:
            d['km'] = round((d.get('km') or 0) + off, 1)
        out.append(d)
    for s in tail:
        out.append(dict(s))

    parts = []
    if head:
        parts.append('补回首站 %s（km %s）并整体平移 %+.0f km'
                     % ('、'.join(s['name'] for s in head), head[0].get('km'), off))
    if tail:
        parts.append('补回末站 %s（km %s）'
                     % ('、'.join(s['name'] for s in tail), tail[-1].get('km')))
    return out, '；'.join(parts)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument('--backup', default=DEFAULT_BACKUP)
    ap.add_argument('--fields', default=','.join(SCALAR_FIELDS),
                    help='要回填的标量字段，逗号分隔；默认只回填 hub_link')
    ap.add_argument('--stations', action='store_true',
                    help='同时补回备份里有、当前缺失的起/终点站（会平移里程）')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--check', action='store_true',
                    help='只读自检：hub_link 应为 8 条、29 条应有 vmax+vmax_seg；缺失返回 2')
    ap.add_argument('--manifest', default=None)
    a = ap.parse_args(argv)

    if a.check:
        return check()

    if not os.path.isdir(a.backup):
        raise SystemExit('备份目录不存在：%s' % a.backup)
    fields = [x.strip() for x in a.fields.split(',') if x.strip()]

    changed, warnings, details = [], [], []
    for bf in sorted(glob.glob(os.path.join(a.backup, '*.json'))):
        key = os.path.basename(bf)[:-5]
        cf = os.path.join(COR, key + '.json')
        if not os.path.exists(cf):
            warnings.append('%s：当前 corridors/ 里没有这条，跳过' % key)
            continue
        b, c = load(bf), load(cf)
        touched = []

        for f in fields:
            if b.get(f) and not c.get(f):
                c[f] = b[f]
                touched.append('%s=%s' % (f, b[f]))

        if a.stations:
            st, note = merge_stations(b['stations'], c['stations'])
            if st is None:
                if note:
                    warnings.append('%s：%s' % (key, note))
            elif note:
                c['stations'] = st
                touched.append(note)

        if touched:
            changed.append(key)
            details.append({'key': key, 'changes': touched})
            if not a.dry_run:
                save(cf, c)

    print('备份源：%s' % os.path.relpath(a.backup, BASE))
    print('字段：%s   补站：%s   模式：%s'
          % (','.join(fields), '是' if a.stations else '否',
             'dry-run（未写盘）' if a.dry_run else '已写盘'))
    print('\n共 %d 条需要改：' % len(changed))
    for d in details:
        print('  %-16s %s' % (d['key'], '；'.join(d['changes'])))
    if warnings:
        print('\n未处理 / 需人工判断 %d 条：' % len(warnings))
        for w in warnings:
            print('  ' + w)

    man = a.manifest or os.path.join(
        BASE, 'tmp', 'restore_manifest_%s.json'
        % __import__('time').strftime('%Y%m%d_%H%M%S'))
    if not a.dry_run:
        os.makedirs(os.path.dirname(man), exist_ok=True)
        with open(man, 'w', encoding='utf-8') as f:
            json.dump({'backup': os.path.relpath(a.backup, BASE),
                       'fields': fields, 'stations': a.stations,
                       'changed': details, 'warnings': warnings},
                      f, ensure_ascii=False, indent=1)
        print('\n清单：%s' % os.path.relpath(man, BASE))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
