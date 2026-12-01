# -*- coding: utf-8 -*-
"""C-22 / C-23 / C-24 / C-26 / C-31 / C-32 回归样本（2026-11-24 建，2026-11-25 C-35a 重标）。

背景：C-24 只看两车在站内的**出站段**，把「沿同一条线进站、出站分岔」的真越行也排除了。
2026-11-24 补上 C-31（进站段同判 + 恢复通道）、C-26 与 C-32 后，这里固化 13 个样本防止回退：

  · 4 条「被 C-24 误杀、C-31b 恢复」——必须仍是确认（A/B 与余量都锁死）
  · 2 条「本来就在、不能被碰掉」——Z15 长春、D1908 太原
  · 3 条「C-31a 改判排除」——大西高速 vs 同蒲线，不同车场
  · 1 条「C-24 的核心保护」——G620/D5378@太原，进站段是两线共用，必须仍排除
  · 1 条「C-26 补丁」——K1258 江山停 3 分，区间换位不再提到确认 B
  · 5 条「C-32 / C-32b」——两条锁「站级自洽 → 恢复确认」、两条锁「站级证据差 → 降待定」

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

**2026-11-26 C-32b 重标（C-32 的载体从走廊 profP90 换成站级 |d|）**：C-32 的
「低置信」原来是「整条走廊剖面残差 P90 > 5」，粒度太粗 —— 走廊难拟合不代表**这一站**
推算不准。改为读 `pass_times` 顺带算出的站级 |d|（两条腿的估计分歧）：
  · |d| >= 10 或 |d| 缺失 → 判低置信（其余三条边界不变：只降负余量、只降纯通过式、
    flip_proof/forced 不降）。
  · 依据是留一法 6,423 站：|d| 2–5 误差 P90 0.80 分、5–10 是 1.64、10–20 是 4.34、
    20–30 是 12.20、>=30 是 31.02；无 |d|（单腿/纯剖面）是 6.43。10 分正好是
    「P90 刚超过 3 分容差」的拐点（10–12 档 P90 3.20）。
  · 后果：G815/G1/D2122 三条恢复确认 B（本站 |d| 8.3 / 2.3 / 2.8），另新增
    T381@永福南（|d| 49.5，走廊 p90 只有 3.2）与 C6339@成都南（无 |d|，p90 4.03）
    两条反向守门样本。改 `C32_DLEG` 必须重跑本回归。

**2026-11-29 Step 2 新推算引擎（prof_als_c + med_ex12_c + 新 C-32b）重标**：
  · 上游 `pass_times` 切换为「双线性 Huber-ALS 统一剖面 + 多供体纯运比中位数 + 端点 c/2 拆解 + PAVA 保序」
    并退役 C-40 速度天花板补丁；5 干线留一法 P50 1.03→0.67 / P90 7.90→4.06 / >3m 24.5%→13.3% / bias −0.51→+0.03，
    全网 124 走廊 7,604 站 P50 0.30 / P90 1.51 / >3m 4.7% / bias −0.00。因上游估计器整体消偏，本次重记全部样本余量。
  · `huning_hs D8@昆山南` 改为 `None`：Step 1 新增 `opp_flip` 反向物理序拦截，拦截该条伪越行，保留作 `opp_flip` 守门样本。
  · 新增两条高置信走廊（profP90 = 1.31 / 1.96）C-32b 反向守门样本，分别锁定两条独立降级门槛：
    `jinghu D986/G7290@苏州北`（仅触发 `ex_tot = +41.1 ≥ 10` → weak/C −1.83）与
    `guiguang D1810/G2244@三江南`（仅触发 `iqr_min = 3.9 ≥ 3` → taken_weak/C −0.87）。
  · 3 条真实越行随精度提升而正向升级：`G3@曲阜东` weak/C −0.62 → hits/A +3.44、
    `C5883@清镇西` taken_weak/C −1.59 → taken/B +2.43、`G6339@南沙北` hits/B +1.30 → hits/A +3.55；
    `G815@蚌埠南` (−1.67→+1.87)、`G338@邢台东` (−0.98→+1.99)、`G23@昆山南` (−2.39→+0.78) 均由窗外正偏回窗内。
  · 10/10 条 `None` 排除守门、3/3 条保确认（`G815/G1/D2122`）、`Z15@长春` 单侧 `ex_tot` 保护（+9.71）、
    以及 `G310` 实拍 4 站（`赤壁北 +1.35 / 衡山西 +1.52 / 永州 +2.83 / 邢台东 +6.99`）全部稳健通过。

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

# margin 比对容差（分）。2026-11-27 由 0.05 放宽到 0.10：
# 0.05 是「同一张图、同一份池重算」的抖动幅度；跨图定日（换 GTFS 包）时，
# 图定时刻本身会微调，margin 漂 0.05–0.10 是常态而非回归。
# 实测：D1908@太原 换包后 8.90 → 8.83（−0.07），桶与等级都没变。
# 放宽的只是「数值漂移」这一维，bucket 与 grade 仍然是硬等，不构成放水。
MARGIN_TOL = 0.10

# (走廊, 本车, 对手车, 站, 期望 bucket, 期望 grade, 期望 margin)；期望 bucket=None 表示「不应出现」
CASES = [
    # ── C-24 误杀、C-31b 恢复（出站分岔，但进站段唯一同线）──
    # 2026-11-28 第一批普速改号迁移：Z14→Z134、K1008→V1008（原号并非停运，继续守门；
    # 2026-11-29 Step 2 新引擎重标余量，桶/等级不变）
    ('jingguang_pu', 'Z134',   'V1008',  '漯河',   'hits', 'A', 11.00),
    ('jingguang_hs', 'G1189',  'G2065',  '衡阳东', 'hits', 'B', 3.00),
    ('jinghu',       'G21',    'G751',   '南京南', 'hits', 'B', 4.00),
    # G815：C-31b 恢复通道有效 + Step 2 消除旧前向偏晚后由 −1.67 归正至 +1.87（稳居窗内）。
    ('jinghu',       'G815',   'G2551',  '蚌埠南', 'hits', 'B', 1.87),
    # ── 本来就应该在的（改 C-24 不能碰掉；Z15 同时锁 C-32b 严禁对 ex_tot 取绝对值）──
    # 2026-12-01 P1：秦沈段 19 趟跨段动车豁免离廊哈大高铁段超速回归 jingha_pu 后，
    # 秦沈段单位剖面权重微调，Z15（北京→哈尔滨 1249km 零停站直达）过长春余量由 +9.71 归正为 +8.99（仍稳居 A 级窗口中央）
    ('jingha_pu',    'Z15',    'Z117',   '长春',   'hits', 'A', 8.99),
    ('daxi_hs',      'D1908',  'D1630',  '太原',   'hits', 'A', 8.48),
    # ── C-31a 改判（2026-11-24）：大西高速 vs 同蒲线，不同车场 ──
    # 2026-11-28 第一批普速改号迁移：K7807→V4807（避免空跑假通过）
    ('daxi_hs',      'G467',   'V4807',  '太原',   None,   None, None),
    ('daxi_hs',      'G3752',  'V4807',  '太原',   None,   None, None),
    ('shitai_kezhuan', 'D2778', 'V4807', '太原',   None,   None, None),
    # ── C-24 核心保护：分场枢纽，进站段是两线共用（石太 + 大西），必须仍排除 ──
    ('shitai_kezhuan', 'G620', 'D5378', '太原',   None,   None, None),
    # ── C-26 补丁（2026-11-24）：flip_proof 要求停站方 dwell >= 5 分 ──
    # 2026-11-28 替换原 hukun_pu V1258/G646@江山（G646 实测 235 km/h 属沪昆高铁串线，
    # 补齐 hukun_pu vmax=155 后已正确排除；改用同线真案例 jinghu G1222 停 4 分被 G15 超，落待定 C）
    ('jinghu', 'G1222', 'G15', '泰安', 'taken_weak', 'C', 1.67),
    # ── C-32b（2026-11-29 Step 2 升级）：判据为站级 ex_tot >= +10.0 或 iqr_min >= 3.0 ──
    # G1 / D2122 均为负余量纯通过式，本站 ex_tot < 10 且 iqr_min < 3 → 保持确认 B，
    # 锁「C-32b 不许退回走廊级先验或对负 ex_tot 误伤」。
    ('jinghu',   'G1',   'G932',  '徐州东', 'hits', 'B', -1.05),
    ('jiaoji',   'D2122', 'Z350', '大明湖', 'hits', 'B', -0.66),
    # ── C-42 / opp_flip 反向物理序拦截守门（2026-11-29 Step 1）──
    # 原 C-32b 样本 huning_hs D8@昆山南 存在反向位置交换且无中途待避互超保护，现由 opp_flip 拦截为 None。
    ('huning_hs', 'D8',  'G7062', '昆山南', None,   None, None),
    # ── C-32b 另一侧：站级证据差时必须降待定（高置信走廊也要降，分锁两条独立门槛）──
    # 1) 仅触发单侧正超额 ex_tot >= 10（京沪 profP90 = 1.31 极高置信走廊，本站 ex_tot = +41.1 分）→ 降待定 C
    ('jinghu',   'D986',  'G7290', '苏州北', 'weak',       'C', -1.83),
    # 2) 仅触发供体离散度 iqr_min >= 3（贵广 profP90 = 1.96 高置信走廊，本站 iqr_min = 3.9 分）→ 降待定 C
    ('guiguang', 'D1810', 'G2244', '三江南', 'taken_weak', 'C', -0.87),
    # C5883@清镇西：原单腿缺失 |d| 且推算偏晚至 −1.59 被误降待定 C；Step 2 med_ex12_c 纠偏回窗内 +2.43，
    # 升级为确认 B（锁「回退纯 prof_als_c 或真窗内越行不再被旧缺失 |d| 规则误杀」）。
    ('chenggui', 'C5883', 'G3705', '清镇西', 'taken', 'B', 2.43),
    # ── 2026-11-28 活跃图定并集 + GTFS 轨迹实证跨枢纽虚拟衔接守门样本 ──
    # G310 踩 G1402@赤壁北（活跃并集恢复，B 站实拍视频 BV1aiytztET1 佐证；Step 2 余量进一步改善至 +1.35）
    ('jingguang_hs', 'G310', 'G1402', '赤壁北', 'hits', 'B', 1.35),
    # G28 上海→[昆山南]→无锡东 虚拟衔接补齐苏州北真实越行
    ('jinghu',       'G28',  'G7292', '苏州北', 'hits', 'B', 2.31),
    # G310 桂林→[衡阳东]→长沙南 虚拟衔接补齐衡柳线与京广高铁两段真实越行
    ('hengliu',      'G310', 'G1504', '永州',   'hits', 'B', 2.83),
    ('jingguang_hs', 'G310', 'G1110', '衡山西', 'hits', 'B', 1.52),

    # ── 2026-11-28 物理绕行站（Y 型分岔端头/支线站）锁定案例 ──
    # 京广高铁：北京西车走京西联络线经杜家坎所，不经北京丰台，禁止虚构踩车
    ('jingguang_hs', 'G6732', 'V106',  '北京丰台', None, None, None),
    # 京哈高铁：直通沈阳北车经皇姑屯所，不经沈阳站
    ('jingha',       'G106',  'C1158', '沈阳',     None, None, None),
    # 京九线：正线经商丘南直通，不停商丘车不进陇海线商丘站
    ('jingjiu',      'D135',  'V566',  '商丘',     None, None, None),

    # ── 2026-11-28 直达标杆车大跨度小站保真案例（Step 2 原生 med_ex12_c 替代旧 C-38 补丁）──
    ('jingguang_hs', 'G344',  'G554',  '定州东',   'hits', 'A', 6.66),
    ('jingguang_hs', 'G342',  'G572',  '正定机场', 'hits', 'B', 2.74),
    ('jingguang_hs', 'G338',  'G3933', '邢台东',   'hits', 'B', 1.99),
    ('jingguang_hs', 'G310',  'G3933', '邢台东',   'hits', 'A', 6.99),
    ('jingguang_hs', 'G336',  'G624',  '定州东',   'hits', 'A', 7.33),

    # ── 2026-11-28 C-20b 短途本线车因待避长停拉低含停站旅速的恢复通道 ──
    # 停 20–21 分把 142–177 km 短途均速拉到 140–142 (< 0.5×ref=144)，扣停纯运速 204–213 (>= 0.60×ref)
    ('jingguang_hs', 'G6269', 'G351',  '定州东',   'taken', 'A', 5.17),
    ('jingguang_hs', 'G6282', 'G1557', '正定机场', 'taken', 'A', 9.41),
    ('jingguang_hs', 'G7913', 'G361',  '鹤壁东',   'taken', 'A', 10.18),

    # ── 2026-11-28 C-10 有向 (走廊, P, W) 分桶去重锁定案例 ──
    # 两车中途互踩/反超时，role='T' 与 role='O' 各自独立选锚点，禁止一侧吞掉另一侧
    ('guangshengang_hs',  'G6339', 'G2930', '南沙北',   'hits', 'A', 3.55),
    ('jingguang_hs',      'G2065', 'G1189', '驻马店西', 'hits', 'B', 2.34),
    ('hangzhou_shenzhen', 'G266',  'G2808', '余姚北',   'hits', 'A', 3.36),
    # 2026-11-28 全网「非枢纽长停 ≥8 分零踩雷达」治理锁定（Step 2 新引擎下 G3@曲阜东由待定 C 升至确认 A +3.44）
    ('qingyan',           'D2872', 'G3316', '赣榆',     'hits', 'A', 4.65),
    ('lanxin',            'D2759', 'Z596',  '民乐',     'hits', 'A', 9.45),
    ('lanxin',            'D2756', 'Z362',  '民乐',     'hits', 'A', 5.55),
    ('jinggang_gs',       'G902',  'G9794', '东莞南',   'hits', 'B', 2.50),
    ('daxi_hs',           'G3782', 'D5304', '太谷西',   'hits', 'A', 4.02),
    ('hukun_hs',          'G205',  'D3145', '海宁西',   'hits', 'A', 5.29),
    ('jinghu',            'G3',    'G1501', '曲阜东',   'hits', 'A', 3.44),
    ('daxi_hs',           'D2528', 'D2584', '灵石东',   'hits', 'A', 4.83),
    # Step 2 消除偏晚后，G23@昆山南进一步从 −2.39 归正至窗内 +0.78
    ('jinghu',            'G23',   'G889',  '昆山南',   'hits', 'B', 0.78),

    # ── 2026-11-29 Step 2 退役 C-40 补丁后，原生新引擎直接稳保以下两例 ──
    ('jingguang_pu',      'D35',   'V1006', '孝感',     'hits', 'B', 2.54),
    ('jinghu',            'G10',   'G586',  '镇江南',   'hits', 'B', 0.99),

    # ── 2026-11-28 普速限速补全 + C-24c 零交集分场拦截锁定案例 ──
    # 沪昆普速补 vmax=155/vmax_seg=200 后，禁止串线高铁 G646/G266 与普速 V1258/V123 互相踩车
    ('hukun_pu',          'V1258', 'G646',  '江山',     None, None, None),
    ('hukun_pu',          'V123',  'G266',  '杭州南',   None, None, None),
    # C-24c 零交集：杭昌高铁 G2395（杭州东→杭州南[V]→富阳）与沪昆高铁 G266（出站往义乌）出站线零交集
    ('hukun_hs',          'G2395', 'G266',  '杭州南',   None, None, None),
    # ── 2026-12-01 P0（C2-B-GEO-STRONG 坐标自证强几何否决，清零并行线/绕行 A/B 级假阳性）──
    ('jiaoji_kezhuan',    'G5528', 'D8178', '胶州北',   None, None, None),
    ('ningrong',          'G3979', 'D1822', '潼南',     None, None, None),
    ('hangzhou_shenzhen', 'G3330', 'D663',  '晋江',     None, None, None),
    ('zhengji_cj',        'G7913', 'G7905', '新郑机场', None, None, None),
    # ── 2026-12-01 P1（C-20c 唯一线高速切片 + 单段限速离廊绕行段豁免，收回真实漏检）──
    ('jingha',            'D7766', 'G135',  '辽宁朝阳', 'taken', 'B', 1.37),
    ('ningrong',          'C834',  'D5183', '合川',     'taken', 'B', 2.00),
    ('jingha_pu',         'G1268', 'G1286', '葫芦岛北', 'taken', 'A', 3.16),
]

# 2026-11-27 换包后重标：D1908@太原 8.90 → 8.83（桶 hits、等级 A 均未变，纯图定时刻微调）。
# 旧值 8.90 与新值 8.83 相差 0.07，在 MARGIN_TOL 内，两个图定日跑都能过。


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
    bad, skipped, rows = 0, 0, []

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
            # 换图后车次停运是运行图事实，不是判据回归（2026-11-27 改）。
            # 旧逻辑把它算 bad，导致每次换包回归必红，只能靠「人工看出来是停运」绕过——
            # 这和 C-30 拿输出桶当门禁是同一类错误。现在单列 skip，不计入失败。
            print('⚠ %-16s %-7s 不在池内，本次跳过（换图停运，非回归失败）' % (ck, code))
            skipped += 1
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
                  (em is None or abs(found[2] - em) <= MARGIN_TOL))
            got = '%s/%s %+.2f' % found
        if not ok:
            bad += 1
        print('%s %-16s %-7s 踩 %-7s @%-7s 期望 %-9s 实得 %s'
              % ('  ' if ok else '❌', ck, code, other, st,
                 ('%s/%s' % (eb, eg)) if eb else 'none', got))
        rows.append({'cor': ck, 'code': code, 'other': other, 'station': st,
                     'expect': [eb, eg, em], 'got': got, 'ok': ok})

    total = len(CASES) - skipped
    print('\n%d/%d 通过%s' % (total - bad, total,
                             ('（另有 %d 条换图停运跳过）' % skipped) if skipped else ''))
    if out_path:
        json.dump({'day': day, 'rows': rows, 'skipped': skipped}, open(out_path, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)
        print('写入 %s' % out_path)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
