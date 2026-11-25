# -*- coding: utf-8 -*-
"""C-22 / C-23 / C-24 / C-26 / C-31 / C-32 回归样本（2026-11-24 建，2026-11-25 C-35a 重标）。

背景：C-24 只看两车在站内的**出站段**，把「沿同一条线进站、出站分岔」的真越行也排除了。
2026-11-24 补上 C-31（进站段同判 + 恢复通道）、C-26 与 C-32 后，这里固化 13 个样本防止回退：

  · 4 条「被 C-24 误杀、C-31b 恢复」——必须仍是确认（A/B 与余量都锁死）
  · 2 条「本来就在、不能被碰掉」——Z15 长春、D1908 太原
  · 3 条「C-31a 改判排除」——大西高速 vs 同蒲线，不同车场
  · 1 条「C-24 的核心保护」——G620/D5378@太原，进站段是两线共用，必须仍排除
  · 1 条「C-26 补丁」——K1258 江山停 3 分，区间换位不再提到确认 B
  · 2 条「C-32」——低置信走廊的负余量纯通过式降待定（京沪 徐州东、胶济 大明湖）

任何改动 C-22/C-23/C-24/C-26/C-31/C-32 的提交都要先跑它。零依赖、只读（不写 cache/archive/site）。

**2026-11-25 C-35a 重标（pass_times 前/后向改加权）**：通过时刻本身变了，锁死的 margin
必然整体位移，这是上游估计器变化，不是判据回退。本次按新口径重记 margin，并处理两处：
  1. `G815@蚌埠南` 由 hits/B 0.00 变 weak/C −1.67 —— 旧值恰好落在窗口边界（margin 0）靠
     「位置交换」确认；加权后落到窗口外 1.67 分，被 C-32 按低置信负余量降待定。
     语义反而更值钱：**它锁住「C-32 排在 C-31b 恢复之后」**（恢复通道不能豁免低置信降级）。
     C-31b 恢复→确认仍由 Z14/G1189/G21 三例覆盖。
  2. `D171@诸暨`（C-32 样本）加权后通过时刻超出 EDGE_TOL 不再记录，样本失效；
     换成 `胶济 D2122 踩 Z350 @大明湖`（同样低置信 + 负余量纯通过式，margin −1.57，离边界有距离）。
  重标依据见 `2026-11-25_列车位置推算视频可借鉴点评估_v01.md` §十二。

**2026-11-25 C-37 重标（anchor_points 两腿取自同一趟标杆车 + 大锚点守卫）**：桶与等级
全部不变，只有两条的 margin 同时位移 −0.70 分（上游估计器变化，非判据回退）：
  · `Z14@漯河` 6.37 → 5.67、`K1258@江山` 1.40 → 0.70。
  反例记录：无守卫的纯 C-37 会把三条样本打坏 —— `Z15@长春` 直接丢记录（通过时刻
  1781 → 1829，真值约 1777）、`G815@蚌埠南` 与 `G1@徐州东` 的余量由负转正（C-32
  样本失效）。加 `C37_MAX_OVER=0.10 / C37_OVER_MIN=5` 的大锚点守卫后三条全部复原，
  说明守卫不是可选项。改 `C37_*` 常量必须重跑本回归。

用法（工作目录为项目根）：
    python tools/regress_c24.py                      # 用最新缓存日期
    python tools/regress_c24.py --date 2026-11-23
    python tools/regress_c24.py --json tmp/c24.json  # 机器可读结果

退出码：0 全部符合；1 有样本不符；2 缓存缺日期（不是回归失败）。
"""
import sys, os, json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import chaiche as C

# (走廊, 本车, 对手车, 站, 期望 bucket, 期望 grade, 期望 margin)；期望 bucket=None 表示「不应出现」
CASES = [
    # ── C-24 误杀、C-31b 恢复（出站分岔，但进站段唯一同线）──
    ('jingguang_pu', 'Z14',    'K1008',  '漯河',   'hits', 'A', 5.67),
    ('jingguang_hs', 'G1189',  'G2065',  '衡阳东', 'hits', 'B', 3.00),
    ('jinghu',       'G21',    'G751',   '南京南', 'hits', 'B', 4.00),
    # G815：C-35a 后由 hits/B 0.00 变 weak/C −1.67（边界确认被加权推成负余量）。
    # 保留它是为了锁「C-32 排在 C-31b 恢复之后」，C-31b→确认另由上面三例覆盖。
    ('jinghu',       'G815',   'G2551',  '蚌埠南', 'weak', 'C', -1.67),
    # ── 本来就应该在的（改 C-24 不能碰掉）──
    ('jingha_pu',    'Z15',    'Z117',   '长春',   'hits', 'A', 9.50),
    ('daxi_hs',      'D1908',  'D1630',  '太原',   'hits', 'A', 8.90),
    # ── C-31a 改判（2026-11-24）：大西高速 vs 同蒲线，不同车场 ──
    # K7807 在太原停 37 分曾是「真待避」的主要理由，但停站时长不能推翻股道归属。
    ('daxi_hs',      'G467',   'K7807',  '太原',   None,   None, None),
    ('daxi_hs',      'G3752',  'K7807',  '太原',   None,   None, None),
    ('shitai_kezhuan', 'D2778', 'K7807', '太原',   None,   None, None),
    # ── C-24 核心保护：分场枢纽，进站段是两线共用（石太 + 大西），必须仍排除 ──
    ('shitai_kezhuan', 'G620', 'D5378', '太原',   None,   None, None),
    # ── C-26 补丁（2026-11-24）：flip_proof 要求停站方 dwell >= 5 分 ──
    # 第三方评审给的案例：G646 通过、K1258 在江山只停 3 分，曾靠「区间换位」提到确认 B。
    # 3 分是正常办客，不构成待避窗口（C-5），补丁后落待定 C。
    ('hukun_pu', 'K1258', 'G646', '江山', 'taken_weak', 'C', 0.70),
    # ── C-32（2026-11-24）：低置信走廊（profP90>5）的负余量纯通过式降待定 ──
    # 两条都满足：停站方 ≥10 分、通过方不停、余量为负、无 flip_proof、无 forced。
    # 京沪 8.3 分、胶济 8.x 分，都属低置信走廊；改口径前是确认 B。
    # 原样本 D171@诸暨 在 C-35a 后通过时刻超出 EDGE_TOL 不再记录，2026-11-25 换成本条。
    ('jinghu',   'G1',   'G932', '徐州东', 'weak', 'C', -0.53),
    ('jiaoji',   'D2122', 'Z350', '大明湖', 'weak', 'C', -1.57),
]


def latest_day():
    d = os.path.join(ROOT, 'cache')
    if not os.path.isdir(d):
        return None
    ds = sorted(x for x in os.listdir(d) if x[:2] == '20')
    return ds[-1] if ds else None


def main():
    argv = sys.argv[1:]
    day = None
    if '--date' in argv:
        day = argv[argv.index('--date') + 1]
    day = day or latest_day()
    if not day:
        print('cache/ 下没有快照，先跑 warm', file=sys.stderr)
        return 2
    out_path = argv[argv.index('--json') + 1] if '--json' in argv else None

    COR = C.load_corridors()
    pools = {}
    bad, rows = 0, []

    def pool(ck):
        if ck not in pools:
            p = os.path.join(ROOT, 'cache', day, ck + '.json')
            pools[ck] = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else None
        return pools[ck]

    print('池日期 %s' % day)
    for ck, code, other, st, eb, eg, em in CASES:
        p = pool(ck)
        cor = COR.get(ck)
        if not p or not cor or code not in p['stops']:
            print('⚠ %-16s %-7s 不在池内，样本失效（换包后请重挑样本）' % (ck, code))
            bad += 1
            rows.append({'cor': ck, 'code': code, 'skip': 'not_in_pool'})
            continue
        r = C._analyze_on(code, cor, p, p['stops'][code], verbose=False) or {}
        found = None
        for b in ('hits', 'weak', 'taken', 'taken_weak'):
            for x in (r.get(b) or []):
                if x.get('station') == st and x.get('code') == other:
                    found = (b, x.get('grade'), round(x.get('margin') or 0.0, 2))
                    break
            if found:
                break
        if eb is None:
            ok = found is None
            got = 'none'
        elif found is None:
            ok = False
            got = 'none'
        else:
            ok = (found[0] == eb and found[1] == eg and
                  (em is None or abs(found[2] - em) <= 0.05))
            got = '%s/%s %+.2f' % found
        if not ok:
            bad += 1
        print('%s %-16s %-7s 踩 %-7s @%-7s 期望 %-9s 实得 %s'
              % ('  ' if ok else '❌', ck, code, other, st,
                 ('%s/%s' % (eb, eg)) if eb else 'none', got))
        rows.append({'cor': ck, 'code': code, 'other': other, 'station': st,
                     'expect': [eb, eg, em], 'got': got, 'ok': ok})

    print('\n%d/%d 通过' % (len(CASES) - bad, len(CASES)))
    if out_path:
        json.dump({'day': day, 'rows': rows}, open(out_path, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)
        print('写入 %s' % out_path)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
