# 补线路 Runbook（交接手册）

> **读者**：接手「踩车表」这个工具的人或模型，**默认你没有任何上下文**。
> **目标**：给工具加一条新线路（术语叫「走廊」），从建表到上线，且不破坏已有结果。
> **读完这一份就够动手**。遇到没写的情况，先停下问用户，不要猜。
>
> 配套：`HANDOFF_PROMPT.md` 是给用户拿去粘贴给新模型的提示词，内容与本手册一致。

---

## 0. 三十秒版本

```bash
cd ~/chaiche
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe

$PY import_lines.py --list 杭深                      # 1. 查官方线名
$PY import_lines.py --add hangzhou_shenzhen 杭深线 --name 杭深铁路   # 2. 建走廊
$PY chaiche.py warm hangzhou_shenzhen                # 3. 建池（约 1 秒，0 请求）
$PY chaiche.py check hangzhou_shenzhen               # 4. 快速体检
$PY verify_corridor.py hangzhou_shenzhen             # 5. 完整验收（权威，必须 PASS）
$PY chaiche.py analyze D2281                         # 6. 人工抽查一趟车
```

第 5 步是总闸门：它不 PASS 就不要往下走。判据见 §3，原因查 §6。
达标后走 §4.7–4.10 重编、对账、发布。

---

## 1. 这个工具在算什么（最小背景）

给一个车次，算出它沿途在哪些站**越过了**哪些车（车迷叫「踩」），以及它自己在哪些站**被别人越过**（「被踩」）。

判定原理只有一条：**区间内不能越行，越行只可能发生在车站**。于是：

1. 两车在共同停靠站上的时差 Δ，若从正变负，说明前者在两站之间被后者超过了；
2. Δ 翻转区间曾被用来定位「唯一长停站」，但**现行口径中它不再是成立条件**：`CONTRACT.md` C-11 把它降为等级加分项、C-26 用作区间换位补证、C-29 规定它只证明「在这段区间」、不证明「在这一站」。停车 ≥5 分是待避特征，2–3 分是正常办客，两个门槛的分工见 C-5；
3. 再用「通过时刻落在对方到发窗口内」做最后一道校验。

数据：全部来自 `data/gtfs/output_gtfs.zip`（chinese-railway-gtfs 的离线包）→ **0 次网络请求**就能建任何走廊的车次池。只有 GTFS 日历没覆盖某一天时才退回 12306 逐车抓取（约 700 次请求，会被限流）。

**「走廊」= 一条线路的站序 + 里程**（`corridors/<key>.json`）。站序决定方向，里程决定区间长度，两者错一个，判定就全错。所以补线路这件事，本质是**把走廊的站表和里程弄对**。

---

## 2. 环境与文件地图

| 项 | 值 |
|---|---|
| 仓库 | `C:\Users\nuansediao\chaiche`（下称 `~/chaiche`） |
| Python | `C:\Users\nuansediao\.workbuddy\binaries\python\versions\3.13.12\python.exe` |
| Node | `C:\Users\nuansediao\.workbuddy\binaries\node\versions\22.22.2-6\node.exe` |
| 网页线上地址 | `https://chaiche.app.workbuddy.host/?sharecode=IMFSKJICLQ` |
| 网页目录 | `~/chaiche/site` |

| 文件 | 作用 |
|---|---|
| `chaiche.py` | 主程序：建池、拟合、判定、出报告。命令行入口 |
| `import_lines.py` | 从官方 `lines.json` 生成走廊站表（**补线路就用它**） |
| `build_site.py` | 把走廊 + 车次池编译成网页数据包 |
| `verify_site.js` | 对账：命令行的判定结果 vs 网页引擎，必须全绿 |
| `verify_corridor.py` | **走廊验收**：站表/池/剖面/镜像/回归，一条线一个 PASS/FAIL |
| `data/gtfs/lines.json` | 官方线路站表（759 条线路，含里程、电报码、接轨线） |
| `data/gtfs/output_gtfs.zip` | 离线时刻表包（约 97 天日历） |
| `data/stations.json` | 站名 → 12306 电报码 |
| `corridors/<key>.json` | 走廊定义，**手工可改** |
| `cache/<日期>/<key>.json` | 车次池（当天该走廊所有车的经停） |
| `archive/<日期>/<车次>.json` | 判定结果留档，`verify_site.js` 读它 |
| `reports/` | 生成的 markdown 报告 |

---

## 3. 当前基线（动手前先记一遍）

**这张表不抄在这里——每补一条线它就会变，抄了必然过期。** 要查现跑：

```bash
$PY chaiche.py corridors                       # 全部走廊：key / 名字 / 站数 / 首末站
$PY verify_corridor.py --all | tail -3         # 全部走廊的验收结论（应 0 条失败）
```

2026-10-27 的规模，供判断「数量级对不对」：
**75 条走廊**、池内 **17,730** 条「车次×走廊」条目、其中 **1,352 / 8,103 趟去重（16.7%）仍有缺口**
（缺口率是 **2026-10-26 口径**，当日数据刷新后未重算；规模与验收数字均为 2026-10-27 实测）。

配置分布（判断新线该不该加，可对照）：
`kinds: "DGC"` 用于纯动车线（京广高铁、京哈、南广、徐兰）；
`kinds: "!G"` 用于普速线排除过速高铁（陇海）；
`vmax: 200` 用于混跑普速线（京广普速、京哈普速、沪昆普速、京九）；
其余不设任何过滤。

**验收阈值**（新线必须达到，否则不算完成）：

| 指标 | 高铁 | 普速 |
|---|---|---|
| `verify_corridor.py` 总判定 | **PASS** | **PASS** |
| 剖面残差中位 | ≤ 10 分 | ≤ 25 分 |
| 池内同方向车次 | ≥ 5 趟 | ≥ 5 趟 |
| `check` 报告的「隐含均速超标」 | 0 处 | 0 处 |
| 代表车次人工抽查 | 与已知答案吻合 | 同左 |

第一行是总闸门——`verify_corridor.py` 一次性把下面四行加上站表/镜像/回归全查完，
**它以脚本结论为准**，其余几行是它的分项说明。**75 条**现有走廊跑 `--all` 全部 PASS
（2026-10-27 实测：75/75 PASS、0 条失败、耗时 112 秒），这就是「好走廊」的基线。

---

## 4. 加一条线：逐步

> 命令里的 `<key>`、`<车次>`、`<日期>` 是占位符，按实际值替换（如 `hangzhou_shenzhen` / `D2281` / `2026-10-26`）。

### 4.1 找官方线名

```bash
$PY import_lines.py --list 杭深
```

输出形如 `杭深线  59 站  杭州东 → 深圳北`（59 是官方站表行数，含线路所）。**线名必须与 `lines.json` 里的完全一致**，差一个字就报「lines.json 里没有线路」。

找不到就换个关键词（`--list 宁波`、`--list 沿海`），或 `--list ""` 列出全部 759 条再筛。

### 4.2 建走廊

```bash
$PY import_lines.py --add <key> <官方线名> [--name <中文名>] [--gap <km>]
```

- `<key>`：小写英文，用下划线。约定：高铁加 `_hs`，普速加 `_pu`（如 `hukun_hs`、`jingguang_pu`）。
- `--name`：显示名，会出现在网页顶栏和报告里。
- 多段拼接：线名用 `+` 连接，`--gap` 指定段间里程缺口。例如京哈高铁是
  `京哈高速线京沈段+京哈高速线沈哈段`，段间 `--gap 2`（沈阳—沈阳北约 2 km，否则里程会比实际短）。

**期望输出**：

```
hangzhou_shenzhen 杭深铁路     54 站  全长   1464 km  剔除 5 站  单调性:OK  分岔点 22 个
            剔除：云龙、绅坊、前场、韩江桥所、李朗所
   分岔点：杭州东→沪昆高速线/沪昆线/宁杭高速线；宁波→杭甬线；…
```

（上面是实跑结果：官方 59 站，剔除 5 个无 12306 电报码的站后 54 站。）

三个必须看的东西：

1. **单调性 OK**。出现 `BAD` 说明里程非单调（可能是多段拼接的 gap 没给对），必须先解决。
2. **剔除名单**。被剔除的是线路所/无 12306 电报码的站，一般正常。但如果剔掉的是**办客站**（比如「杭州南」这种），说明 `data/stations.json` 里缺这个站名，补一个别名就行（见 §6 坑 6）。
3. **首末站对不对**。见 §5 决策 D4——官方站表经常缺真正的始发站。

### 4.3 建池

```bash
$PY chaiche.py warm <key> --date 2026-10-26
```

**期望输出**：

```
[GTFS] 读 output_gtfs.zip（2026-10-26）
[GTFS] 杭深铁路：当天 312 趟车，收入 288 趟（剔除车种不符 0 趟、与走廊无关 24 趟），0 次网络请求
[缓存] .../cache/2026-10-26/hangzhou_shenzhen.json
```

耗时约 1 秒。若提示「GTFS 的日历里没有 X 这一天」→ 说明包过期，改用 `--fresh` 会退到 12306 抓取（慢且可能被限流），**此时应停下来问用户**，不要硬跑。

若该走廊已有当天缓存，`warm` 会跳过。**改了走廊站表必须加 `--fresh` 重建**，否则旧池配上新站表，新增的站会全部显示成「踩空」。

### 4.4 验收（两条命令，第二条是权威）

```bash
$PY chaiche.py check <key> --date 2026-10-26 --out check_xxx.md     # 快速体检
$PY verify_corridor.py <key> --date 2026-10-26                      # 完整验收（权威）
```

**`verify_corridor.py` 的结论就是这条线能不能用的结论。** 它查四组、给逐项 ✅/❌/⚠️，
退出码非 0 表示有失败项：

| 组 | 查什么 | 能捉住什么错误 |
|---|---|---|
| 站表 | 站数、里程单调、站序是官方线路的**子序列**、相邻站里程差与官方一致 | 站序颠倒、漏站、站名错字、里程被手改 |
| 车次池 | 车次数、双向齐备（各 ≥5）、真跑本线的车占比、车种构成 | 建池漏了某个方向 |
| 剖面 | 残差、停站惩罚 c 是否顶边界、每段均速是否物理合理 | 车种混、站太密、参数共线 |
| 判定 | 抽样车的踩/被踩数 + **镜像一致性** | 判定被走廊配置带偏 |

**镜像一致性是这里最独特的一项**：A 在某站「踩」了 B，B 的报告里就该有「被 B 踩」。
两者由不同函数独立算出，若站序、里程、方向有错，这个对称关系会大量破缺。
实测八条线吻合率 57–89%，破缺 0。

差异分三类，脚本会自动区分，**只有破缺算错**：

- 对方在该站停站 <5 分（不构成待避，本就不会记「被踩」）
- 该踩点靠 Δ 翻转「强制定位」（结论可信，但估计的通过时刻可能落在对方窗口外）
- 双方各用各的锚点算通过时刻，差在 15 分以内（设计使然，不是 bug）

另外它会跑一项**回归**：读 `archive/` 里的历史判定，复算每趟车现在会被哪条走廊接住。
新线与旧线共站时可能「抢走」车次，静默改变已发布的结果——这一步专门防这个。

`check` 的输出作为快速参考：

**期望输出**：

```
# 走廊体检：京沪高铁

- 站数 23｜有里程 23｜缺里程 0
- 快照 2026-10-26，池内 797 趟
- 剖面残差中位 3.7 分，停站惩罚 4.12 分
- 区间均速中位 233 km/h（作为反推里程的基准）
```

**残差超标不要往下走**，回 §5 找原因。
文末会列出「隐含均速超标」的区间和「无观测」的段——前者是异常（按「反推里程」核对），后者是客观现实（那段确实没车停）。

### 4.5 人工抽查一趟车（脚本替代不了这一步）

从池里挑「走廊内经停最多、且跑完全程」的车：

```bash
$PY -c "
import json, os, sys
sys.path.insert(0, os.path.expanduser('~/chaiche'))
import chaiche as C
C.load_stations()
cor = json.load(open(os.path.expanduser('~/chaiche/corridors/<key>.json'), encoding='utf-8')); cor['_key']='<key>'
names = {s['name'] for s in cor['stations']}
d = json.load(open(os.path.expanduser('~/chaiche/cache/2026-10-26/<key>.json'), encoding='utf-8'))
rows = []
for code, st in d['stops'].items():
    inn = [s['station_name'] for s in st if s['station_name'] in names]
    if len(inn) < 2: continue
    rows.append((len(inn), code, inn[0], inn[-1], st[0]['start_time'], st[-1]['arrive_time']))
rows.sort(reverse=True)
for r in rows[:8]: print('%2d 站  %-8s %s %s → %s %s' % r)
"
```

挑 2–3 趟，最好一快一慢（快车容易踩人，慢车容易被踩，两个方向都验到）：

```bash
$PY chaiche.py analyze <车次> --date 2026-10-26 --out reports/2026-10-26-<车次>.md
```

**判据**（读报告开头几行 + 逐站表）：

- 「分段」/「区间」的起终点与时刻符合常识；
- 残差在阈值内；
- 踩点分布合理：标杆车踩得多、站站停的车踩得少但被踩多；
- 抽查一个踩点：看那一站本车是否长停（≥5 分）、对方是否正线通过。

### 4.6 如果指标不达标

按 §6 的「症状 → 原因」查表。**最常见的四种**：混入异质车种（D1）、缺始发站（D4）、站太密（D3）、走别的线的过速车（D2）。

改完走廊配置后：

```bash
$PY chaiche.py warm <key> --fresh --date 2026-10-26
$PY chaiche.py check <key> --date 2026-10-26
```

### 4.7 重编网页数据包

```bash
$PY build_site.py
```

**期望输出**：每条走廊一行 `剖面残差 正向 X / 反向 Y 分`，最后

```
   pool <key>            204 KB
已写入 .../site/data/rail.js（索引 66 KB）＋ 9 个车次池（合计 ... KB）
```

- 索引 `rail.js` 里是站表、剖面、车次→走廊对照；
- 每条走廊一个 `pool_<key>.js`，浏览器按需加载。

### 4.8 对账（**这一步不能跳**）

```bash
$NODE verify_site.js G10 G12 G805 G550 D35 Z180 K548 Z12 T122 \
  G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644 <新线的代表车次>
```

**必须全绿**，每趟车 4 项 ✅（踩点 / 待定 / 覆盖度 / 切分计划）。任何 ❌ 都不能发布。

> 清单是 **18 趟**（2026-10-27 当日开行口径）。原清单里的 `D2701`/`D2703`/`D903`
> 在 2026-10-27 **当日不开行**（GTFS `calendar_dates` 无该日期记录，属运行图事实，
> 不是池建失败）。换成别的日期时，先用当日池确认目标车是否开行，再决定清单。

**关键顺序**：`verify_site.js` 读的是 `archive/<日期>/<车次>.json`，那是 `analyze` 写下的。
**改了代码或走廊，必须先重跑 `analyze`，再对账**——否则比的是旧结果，会白查很久（这个坑踩过）。

### 4.9 发布

用发布工具（WorkBuddy 的 `workbuddy_sites_deploy`）：

```
{ appName: "踩车表", directory: "C:\\Users\\nuansediao\\chaiche\\site",
  domainPrefix: "chaiche", language: "static", userAskedToPublish: true }
```

**如果你的环境里没有这个工具**：停在 4.8，告诉用户「代码和数据已就绪，需要在 WorkBuddy 里发布」，不要自己想办法传文件。

发布后验证：

```bash
curl -sL -o /dev/null -w "%{http_code}\n" "https://chaiche.app.workbuddy.host/?sharecode=IMFSKJICLQ"
# 用无头浏览器截图，确认顶栏出现了新线路的名字
```

### 4.10 同步文档（三处，都会被人读）

1. `~/.workbuddy/skills/chaiche/SKILL.md` — **走廊表**必须加一行，否则下次查这趟车时 AI 会以为「这条线还没预置」。
2. `~/chaiche/README.md` — 在「走廊」相关章节补一句。
3. `~/WorkBuddy/2026-10-25-15-38-42/.workbuddy/memory/<今天>.md` — 追加一段：加了什么线、踩了什么坑、指标多少。

---

## 5. 五个决策点（最容易做错的地方）

这五个判断决定了走廊配置，配置错了指标就崩，而且**崩得很隐蔽**（不报错，只是结果不对）。

### D1. 要不要用 `kinds` 把普速车隔离掉？

**背景**：同名干线和高速线共用车站是中国铁路的常态。池子里混进普速车时，有三种完全不同的情况：

| 形态 | 例子 | 判据 | 处理 |
|---|---|---|---|
| **只是碰上站名** | 京广高铁池里的 71 趟 K 车 | 普速车在本走廊内**只停 2–3 站**，且都在大枢纽 | **必须** `kinds: "DGC"` |
| **真混跑** | 兰新客专、沪昆高铁 | 普速车在本走廊内停 **6–11 站**，分布均匀 | **绝不能**加 `kinds`，靠按速度分档 |
| **假混跑** | 京广普速池里的 D35（动卧） | 前缀是 D，但跑的是普速线，速度只有 107 km/h | 不能按前缀分组，靠 `vmax` + 按速度选档 |

**怎么查**：

```bash
$PY -c "
import json, os, collections
import sys; sys.path.insert(0, os.path.expanduser('~/chaiche'))
import chaiche as C; C.load_stations()
cor = json.load(open(os.path.expanduser('~/chaiche/corridors/<key>.json'), encoding='utf-8'))
names = {s['name'] for s in cor['stations']}
d = json.load(open(os.path.expanduser('~/chaiche/cache/<日期>/<key>.json'), encoding='utf-8'))
slow = [k for k in d['stops'] if k[0] not in 'DGC']
dist = collections.Counter(sum(1 for s in d['stops'][k] if s['station_name'] in names) for k in slow)
print('普速车 %d 趟，走廊内停站数分布 %s' % (len(slow), dict(sorted(dist.items()))))
"
```

判据一句话：**看它在走廊内停几站**。2–3 站且都在大枢纽 = 只是碰上；6–11 站且分布均匀 = 真在这条线上跑。

`kinds` 有两种写法：

| 写法 | 含义 | 用在哪 |
|---|---|---|
| `"DGC"` | **白名单**：只收首字母在其中的车 | 纯动车线（京广高铁、京哈、南广、徐兰） |
| `"!G"` | **黑名单**：排除首字母在其中、收其余全部 | 普速线（陇海）：挡掉借道的高铁，又不想漏掉纯数字车次、临客（L）——白名单枚举不完 |

黑名单是为「白名单写不全」这种情况加的（普速车有 `Z/T/K/Y/L` 和纯数字，还有
`0` 开头的路用车）。判定只看首字母，所以 `!G` 实际等于「除 G 外全收」。

**反例警告**：京广高铁的普速车停 2 站（库停，必须隔离），沪昆的普速车停 3–9 站（真沿线，绝不能隔离）。**同样的直觉，相反的结论。**

### D2. 要不要设 `vmax`？

**判据**：走廊声明 `vmax` 后，超过这个速度的样本**不参与锚点与剖面拟合，但仍然参与判定**。

用在**普速走廊**上。原因：京广普速池里混着大量走京广高铁、只共用几个站名的 G/C/D，它们在这条走廊上「跑」出 280 km/h，会把实测锚点和剖面一起带偏（`北京西→石家庄 60 分钟` 这种样本被当成普速实测值，插值一压，连续几个站就挤成同一分钟）。

```json
{ "name": "京广线（普速）", "vmax": 200, "stations": [ ... ] }
```

高铁走廊**不需要**设（它自己就是最快的）。

### D3. 站太密要不要瘦身？

**判据**：如果走廊站数 > 50 且大量小站每天只有个位数车次停靠，剖面会拟合不出来。

实测（京广普速 64 站，下表是修跨零点 bug **之前**的量级，绝对值会变，趋势可靠）：

| 保留条件 | 站数 | 剖面残差 |
|---|---|---|
| ≥3 趟办客 | 52 | 494 分 |
| ≥5 趟 | 48 | 378 分 |
| ≥10 趟 | 39 | 115 分 |
| **≥15 趟** | **33** | **47 分** |
| ≥20 趟 | 27 | 30 分 |

**取 ≥15 趟**。理由：踩车本来就主要发生在大站，小站几乎没观测，留着只会拖垮剖面。

**注意**：高铁线普遍不需要瘦身（车多，小站也有人停）。这条主要针对普速线。

### D4. 官方站表缺不缺始发站？

**这条已经踩过两次**，而且症状很隐蔽：车次被截断，起点凭空变成中间站，**没有任何报错**。

| 线路 | 官方站表起算点 | 漏掉的真正始发站 | 后果 |
|---|---|---|---|
| 京广线（普速） | 北京丰台 | **北京西**（电报码 BXP） | D35 被截成「郑州→广州白云」 |
| 京广高速线 | 北京丰台 | **北京西** | G1043 被截成「保定东→广州南」，21 站只剩 18 站 |
| 徐兰高速线 | 徐州东**线路所** | **徐州东**（UUH） | 站表首站成了萧县北，丢掉第一段 |

**怎么查**：跑完 4.2 后，拿一趟你熟悉的、从该线主要始发站开出的车，看 `warm` 之后它的走廊内经停是不是从真正的起点开始。

**怎么补**（以北京西为例）：

```bash
$PY -c "
import json, os
p = os.path.expanduser('~/chaiche/corridors/<key>.json')
d = json.load(open(p, encoding='utf-8'))
if d['stations'][0]['name'] != '北京西':
    for s in d['stations']:
        if s.get('km') is not None: s['km'] = round(s['km'] + 10, 1)
    d['stations'].insert(0, {'name': '北京西', 'code': 'BXP', 'km': 0})
    d['bxp_note'] = '官方站表从北京丰台起算，不含北京西；北京西是主要始发站，漏掉会截断最繁忙的一段。补在站首，其余里程整体 +10 km。'
    json.dump(d, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('站数 %d，首站 %s' % (len(d['stations']), d['stations'][0]['name']))
"
$PY chaiche.py warm <key> --fresh --date 2026-10-26
```

里程偏移量（+10、+3）取「站中心到线路所/接轨点」的近似值，不必精确到 0.1 km——它会平摊到第一段，误差远小于剖面本身的 2–3 分。

### D5. 需不需要 `extra_probes`（辅助探测）？

**默认不需要**。GTFS 建池是按「走廊内经停 ≥2 站」筛选的，覆盖完整。只有用 12306 爬取建池时才需要，而那条路现在是兜底。

---

## 6. 症状 → 原因 → 修法

按你看到的**现象**查，不要按代码查。

### 症状 1：剖面残差几百分（超过 100）

**先查跨零点归一化**，别怀疑里程。运行超过 12 小时的车次曾因归一化 bug 算出负的运行时间（Z501 在 2290 km 上 -138 分），负值直接进最小二乘，整个剖面就废了。

自查：

```bash
$PY -c "
import json, os, sys; sys.path.insert(0, os.path.expanduser('~/chaiche'))
import chaiche as C; C.load_stations()
cor = json.load(open(os.path.expanduser('~/chaiche/corridors/<key>.json'), encoding='utf-8')); cor['_key']='<key>'
d = json.load(open(os.path.expanduser('~/chaiche/cache/<日期>/<key>.json'), encoding='utf-8'))
kms=[s.get('km') for s in cor['stations']]
bad=[]
for code, st in d['stops'].items():
    ser = C.stop_series(cor, st)
    if len(ser) < 2: continue
    k0,k1 = kms[ser[0][0]], kms[ser[-1][0]]
    dt = ser[-1][1] - ser[0][2]
    if k0 is None or k1 is None or k1 <= k0: continue
    if dt <= 0: bad.append((code, dt))
    elif (k1-k0)/(dt/60) > 400: bad.append((code, round((k1-k0)/(dt/60))))
print('异常车次：', bad[:10], '共', len(bad))
"
```

出现负值或 1000+ km/h → `stop_series` 的跨零点归一化坏了（`T_CLOCK_TOL` 附近），**这是代码 bug，不是走廊问题**，要修代码。

若没有异常车次，则是**混入了异质车种** → 走 D1。

### 症状 2：残差几十分 + 停站惩罚 `c` 顶到边界（0.5 或 40）

参数共线：长区间样本只约束 `Σu + n·c`，`u` 和 `c` 可以自由互换。两种成因：

- 站太密（普速线）→ D3 瘦身；
- 车种混（不同速度档次混一份剖面）→ D1 或 D2。

### 症状 3：残差尚可，但某些区间算出的均速离谱（比如 664 km/h）

**剖面求解缺物理边界**的表现。正确的实现是「有界最小二乘 + 弱正则」：每段 `u ∈ 段长/[400,12]` km/h，`c ∈ [0.5,40]` 分，越界就钉住**并重算其余段**。这是代码层的事，走廊配置改不动。特征：各车种残差**同号偏移**（K -3.9 / D -23 / T -74 / G -209 分）。

### 症状 4：站表首末站不对 / 车次被截断

→ D4。

### 症状 5：`check` 报一堆「隐含均速超标」

先看是不是**走别的线的车**混进来了（同名干线共站）→ D1/D2。
如果加了 `vmax` 还报，检查 `check` 的合理速度带是否跟随 `vmax`（`v_ref` 那段逻辑），写死 150–330 km/h 时京广普速会 16 处全误报。

### 症状 6：某个办客站被 `--add` 剔除了

说明 `data/stations.json` 里没有这个站名的电报码（多为站名写法不一致，如「惠州」「惠州站」）。

```bash
$PY -c "
import json, os
d = json.load(open(os.path.expanduser('~/chaiche/data/stations.json'), encoding='utf-8'))
print(d.get('要查的站名'))
"
```

有码就补别名，没有就确认它是否真是办客站。**注意**：剔除本身通常不影响判定（越行必有一方在办客站停）。

### 症状 7：`warm` 报「GTFS 的日历里没有这一天」

GTFS 包约覆盖 97 天，过期了就没了。此时 `--fresh` 会退到 12306 逐车抓取（约 700 请求、四五分钟、可能被限流）。**先问用户**要不要走这条路。

### 症状 8：网页上查不到某趟车，提示「还没找到」

1. 先看这趟车是否真跑在已预置的走廊上（`$PY chaiche.py corridors`）；
2. 看它是否被 `kinds` 挡掉（比如 Z 字头查京广高铁）；
3. 以上都不是，就是该补走廊了。

### 症状 9：`verify_site.js` 报「切分计划不一致」

Python 的 `plan_route` 与 JS 的 `planRoute` 是两套独立实现的同一个 DP，漂了。检查两边的 tie-break 是否一致（`v === bp && bk && L > bk.L` 这个条件很微妙）。**不要靠改归档绕过**。

### 症状 10：`--single` 之后对账挂了

归档里的 `route` 字段变成 null。正确实现是**切分计划总是算**（只读缓存 + 一次 DP），只用一个 `use_plan` 开关控制「是否用于出报告」。

---

## 7. 绝不能做的事

1. **不要为了让指标好看而改判定逻辑。** 早期把判定叫作「三层校验」（Δ翻转 + 嵌套不等式 + 长停），现行判据是 `CONTRACT.md` C-1 ~ C-30，Δ 翻转已由 C-11 降为加分项。要改判定口径只能走 `CONTRACT.md §8`（只有用户能改），**不要为了指标调阈值**。
2. **不要跳过 `verify_site.js`。** 它会挡住绝大多数回归。
3. **不要用 `kinds` 掩盖「车种混导致剖面崩」的问题。** 先看停站数分布（D1），兰新就是被误判过的例子：加 `kinds` 会丢掉真实的普速车。
4. **不要在 `analyze` 里顺手建池。** 建池要联网，一次查询变成几百次请求，会撞限流。拼接只用**已存在**的池。
5. **不要手工改 `cache/` 或 `archive/`。** 前者可以重建（`warm --fresh`），后者是历史运行图留档，不可再生。
6. **不要一次加五条线再一起测。** 一条一条来，每条都过 §3 的阈值，否则出问题分不清是谁的。

---

## 8. 下一步建议（缺口排行榜）

**每次补完一批就要重算**——补 10 条线之后，排行榜前三会完全换一批。
照着旧表补，会去补一条已经存在的线。

重算命令（约 3 秒）：

```bash
$PY -c "
import json, os, sys, collections
sys.path.insert(0, os.path.expanduser('~/chaiche'))
import chaiche as C
C.load_stations(); cors = C.load_corridors()
covered = set()
for c in cors.values(): covered |= {x['name'] for x in c['stations']}
lines = json.load(open(os.path.join(C.DIR_DATA,'gtfs','lines.json'), encoding='utf-8'))
lset = {nm:{r[1] for r in rows} for nm,rows in lines.items() if len(rows)>=3}
best = {}
for key in cors:
    d = C.load_cache(key,'2026-10-26') or {}
    for code, st in (d.get('stops') or {}).items():
        if code not in best or len(st) > len(best[code]): best[code] = st
lt = collections.defaultdict(set); gap = 0
for code, st in best.items():
    names = [x.get('station_name') for x in st if x.get('station_name')]
    runs, cur = [], []
    for nm in names:
        if nm in covered:
            if len(cur) >= 3: runs.append(cur)
            cur = []
        else: cur.append(nm)
    if len(cur) >= 3: runs.append(cur)
    if runs: gap += 1
    for r in runs:
        sc = sorted(((sum(1 for x in r if x in s2)/len(r), ln) for ln,s2 in lset.items()), reverse=True)
        if sc and sc[0][0] >= 0.6: lt[sc[0][1]].add(code)
print('去重 %d 趟，仍有缺口 %d（%.0f%%）' % (len(best), gap, 100.0*gap/len(best)))
for ln, cs in sorted(lt.items(), key=lambda kv:-len(kv[1]))[:10]: print('   %-22s %4d 趟' % (ln,len(cs)))
"
```

2026-10-26 的榜单（**仅作参考，动手前必须重算**）：

> **本表为 2026-10-26 口径，所列线路多已补完；补线前请以实测缺口为准**
> （先跑上面的重算命令，把 `2026-10-26` 换成当天日期）。

| 线路（官方名） | 受益车次 | 备注 |
|---|---|---|
| 青荣城际线 | 52 | 青岛—荣成；与胶济客专/青盐共站，先查 §5 的 D1 |
| 盐通高速线 | 50 | 盐城—南通，纯动车线，实际最好补 |
| 宁启线（南京） | 50 | 普速/动车混跑，按 §5 的 D2 处理 |
| 济郑高速线 | 50 | 郑州—济南，纯动车线；两端都是大枢纽，共站多 |
| 昌福线 | 49 | 普速为主 |
| 甬广高速线汕新段 | 48 | 纯动车线 |
| 郑阜高速线 | 47 | 郑州—阜阳，纯动车线（周口东/临泉那段就是它） |
| 楚大线 | 46 | 云南境内，普速/动车混跑 |
| 日兰高速线 | 46 | 日照—兰考，纯动车线 |
| 怀衡线 | 44 | 湖南境内 |

**已经补掉的（别再补）**：京沪线（普速）、郑太客专线、京港高速线赣深段、
沪宁沿江高速线、杭昌高速线、南昆客专线、**济郑高铁**（`jizheng_hs`，济南西→郑州东，13 站，
2026-10-26 建成）。上一版这张榜里前几条就是它们。

**挑顺序的原则**：先挑「纯动车线、不与其他线共枢纽」的（盐通、甬广汕新、郑阜），
一天能补三四条且几乎不会触发 §5 的任何决策点；普速线收益大但要处理 `vmax` +
瘦身 + 借道车，一条能顶三条的时间。

**注意**：这张表只统计缺口覆盖，不考虑建线难度，也不考虑「只是碰上」——
补完照样要过 `verify_corridor.py`，别因为榜单排名靠前就以为一定好补。

---

## 9. 名词表

| 词 | 含义 |
|---|---|
| 走廊 | 一条线路的站序 + 里程，`corridors/<key>.json` |
| 踩 / 被踩 | 本车越过了别人 / 别人越过了本车 |
| 待避 | 慢车在站里等快车通过，表现为长停（≥5 分） |
| 会让 | 对向车在站里交会，**不算踩**，判定要求同方向 |
| 池 | 某走廊当天的全部车次经停，`cache/<日期>/<key>.json` |
| 剖面 | 全线各区间的纯运行时分 + 每中间停站的加减速惩罚 `c`，用全池最小二乘拟合出来 |
| 锚点 | 用别的车的实测站间时分反推出来的通过时刻，比剖面比例精确 |
| 分档 | 按速度把车分成 H/Z/T/K/P 五档，各自一套剖面；给某趟车用哪档看它自己跑多快 |
| Δ 翻转 | 两车时差由正变负，说明发生了越行，是最强的判定证据 |
| 拼接 | 长途车按走廊切成若干段、逐段判定、拼成一张连续的表 |

---

## 10. 最小自检脚本

改完任何东西，跑这三个：

```bash
cd ~/chaiche
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
NODE=~/.workbuddy/binaries/node/versions/22.22.2-6/node.exe

# 1) 语法
$PY -m py_compile chaiche.py build_site.py import_lines.py && echo "语法 OK"

# 2) 判定 + 切分对账（必须 72 个 ✅ = 18 趟 × 4 项，0 个 ❌）
#    日期用当前数据日（2026-10-27）。**不要把日期改成更早的日子**——
#    analyze 会把那天的归档整目录覆写，等于改了历史归档。
LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
for t in $LIST; do $PY chaiche.py analyze $t --date 2026-10-27 --out /tmp/r_$t.md --quiet >/dev/null 2>&1; done
$NODE verify_site.js $LIST 2>&1 | grep -E "❌|失败" ; echo "(空白=全过)"
$NODE verify_site.js $LIST 2>&1 | grep -c "✅"

# 3) 切分计划自检（覆盖数不符必须为 0）
$PY -c "
import os, sys; sys.path.insert(0, os.path.expanduser('~/chaiche'))
import chaiche as C; C.load_stations()
cors = C.load_corridors(); bad = err = tot = 0
for key, cor in cors.items():
    d = C.load_cache(key, '2026-10-27') or {}
    for code in list((d.get('stops') or {}))[:12]:
        try:
            p = C.plan_route(code, cors, '2026-10-27', 14); tot += 1
            if p and sum(g['count'] for g in p['segs'] if g['type']=='cor') != p['covered']: bad += 1
        except Exception: err += 1
print('检查 %d 趟：覆盖数不符 %d，异常 %d' % (tot, bad, err))
"
```

```bash
# 4) 全部走廊的验收（应为「0 条有失败项」，75 条实测约 2 分钟）
$PY verify_corridor.py --all --date 2026-10-27 2>&1 | tail -3
```

基线：

| 检查 | 期望 |
|---|---|
| `verify_site.js` | **72 个 ✅ / 0 个 ❌**（18 趟 × 4 项） |
| 切分计划自检 | 覆盖数不符 0 / 异常 0 |
| `verify_corridor.py --all` | **75 条走廊，0 条有失败项**（以 `verify_corridor.log` 末行为准） |

数字对不上就说明改动引入了回归——先修回归，再谈补新线。

> 工具说明（已知缺陷，未来 T3 处理）：`verify_corridor.py` 的镜像抽样**目前实际只覆盖单方向**——
> 候选池在第 376 行用 `span <= 0` 剔除反向车，导致第 383–385 行「两个方向各取一半」里
> 反向一侧为空。所以「全绿」不等于双向都验过。

**上面第 2 步里那个 `for t in $LIST; do analyze ...` 不能省。**
`archive/` 是 `analyze` 每次覆写的，存的是 Python 侧此刻的切分计划；新增走廊后旧归档的
`route` 就过期了，直接跑 `verify_site.js` 会报「切分计划不一致」这种**假失败**
（2026-10-26 的 D903、G123 就这么误报过：D903 的东莞南→深圳北 从「缺口」变成了赣深段）。
先重跑 analyze 刷新归档，再对账。
