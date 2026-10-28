---
task_id: 20261027-review-integration
title: 踩车表方案 A —— 建立 Git 基线、刷新 2026-10-27 数据、修正过期文档
created_at: 2026-10-27 18:40
planner: WorkBuddy

# 审批字段：Planner 只能写 PENDING，其他值由用户批准后填写
approval_status: APPROVED       # PENDING | APPROVED
approved_at: 2026-10-27 18:53 (P01); 2026-10-27 19:25 (P02-P04)   # 两次批准分别记录，不覆盖
approved_scope: P01-P04         # P01 已完成并通过 Reviewer 验收；本次批准 P02-P04

# 计划外的独立维护提交（2026-10-28 用户显式授权，不属于 P01–P04 任一阶段产出）
# 只做环境修复，不改业务代码/数据；基线 hash 保持不变
maintenance_commits:
  - hash: ace9926706e27a89e6812cc3891e112ec83fe417
    date: 2026-10-28 12:10
    subject: "chore(workflow): 停止跟踪 WorkBuddy 运行记忆并纳入忽略"
    scope: ".gitignore 新增 /.workbuddy/memory/ + git rm --cached 解除 3 个记忆文件跟踪"

# 2026-10-28 v7 修订：分析车次 21 → 18（用户明确批准「方案 A」，仅分析 2026-10-27 当日开行车次）
data_date: 2026-10-27
trains_original_count: 21        # 2026-10-26 车次组合，仅作历史基线，不删除、不改写
trains_active_count: 18          # 2026-10-27 当日实际开行，本轮唯一分析口径
trains_excluded: "D2701 D2703 D903"   # 当日无开行记录（非建池失败），已排除
warm_status: DONE                # 75/75 池已建（2026-10-28 12:17），保留复用，禁止重复构建

project_root: C:\Users\nuansediao\chaiche
task_dir: C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration
---

# 计划：方案 A —— 基础工程与数据状态整理

> 使用说明：本文件是跨会话交接的唯一依据。执行者（含没有聊天历史的模型）只读本文件就应能执行。
> 全部路径为绝对路径；命令为 Git Bash（POSIX sh）下可直接复制执行的完整命令。
> 需求来源：同目录 `requirements.md`（**只读，不得修改**）。

---

## 1. 任务目标

- **要达成的结果**
  1. 项目进入版本管理，任何后续修改（尤其是未来的 T2 判定改动）都能 diff、能回滚；
  2. 本地数据刷新到 **2026-10-27**（今天是 10-26 数据的最后一天有效状态），网页、归档、榜单三者同日期；
  3. `PROJECT.md` / `RUNBOOK_add_corridor.md` / `HANDOFF_PROMPT.md` / `README.md` 里已被证伪的数字与说法全部改正，
     并明确标注「哪些是当前事实、哪些是已决定但未实施」。
- **成功后如何判断**（三条）
  1. `git log --oneline` 里有 `chore(baseline):` 与 `docs:` **两次**提交（hash 均记入 `checkpoint.md`），`git status --porcelain` 为空；
     （另有一次 2026-10-28 的 `chore(workflow):` 环境维护提交 `ace9926…`，**不计入本计划的两阶段提交模型**，
     判据一律用 `--grep` 选择器，**不用提交总数**）
  2. 网页首页显示「图定 2026-10-27」，`verify_corridor.py --all` 输出 75/75 PASS，`verify_site.js` **18 趟**无 ❌；
  3. 全文搜索 `38 条`、`33.2`、`7175`、`缺一不可`、`济郑高速线` 在四个目标文档中不再出现（或仅出现于「历史沿革」段落并已标注过期）。
- **明确不做**：见 §5。本轮**不碰任何判定逻辑**，不改 `verify_site.js` / `verify_corridor.py` 的检查强度，不清理目录。

> **v7 执行口径（2026-10-28，用户明确批准「方案 A」）**
> - 数据日期仍固定为 **2026-10-27**（不随执行当天日期变化）。
> - **分析车次由 21 趟调整为 18 趟**：只分析 2026-10-27 当日**实际开行**的车次（排除 `D2701`、`D2703`、`D903`）。
> - 原始 21 趟清单**作为历史基线原样保留**在 §2.2，不删除、不改写、不替换成 18 趟冒充原始基线。
> - 被排除的 3 趟是**当日运行图不存在**，**不是**数据库建池失败、不是数据丢失、不是程序缺陷——
>   这一点必须原文写进 `report.md`，避免今后被误读为数据缺失。
> - **禁止**为了凑满 21 趟而联网补齐、改动车次运行日期、改动本地 GTFS 数据或任何业务代码。

---

## 2. 现状（基线，全部为本次只读实测）

| 项目 | 实际情况 |
| --- | --- |
| 项目路径 | `C:\Users\nuansediao\chaiche` |
| 技术栈 | 零依赖：Python 3.13（标准库）+ 原生 JS（无框架、无 CDN），静态网页 |
| Python | `~/.workbuddy/binaries/python/versions/3.13.12/python.exe`（实测 `--version` = 3.13.14） |
| Node | `~/.workbuddy/binaries/node/versions/22.22.2-6/node`（实测 v22.22.2；`which node` 可解析） |
| 走廊（口径见 §2.1） | **75 条正式走廊**（`corridors/*.json` = 75，`load_corridors()` 实测加载 75）+ `corridors/_estimated/` 下 **3 份估算里程副本**（见 §2.1，不参与任何计算） |
| 车次池 | `cache/2026-10-26/` 75 个 json，合计 **18,183** 条「车次×走廊」条目；**`cache/2026-10-27/` 75 个 json 已于 2026-10-28 12:17 由 `warm` 建成**（全部 `source=gtfs`、`net_calls=0`、`date=2026-10-27`，合计 17,992,105 字节），**保留复用，禁止重复构建** |
| **当日分析车次** | **18 趟**（2026-10-27 实际开行）——见 §2.2；原始 21 趟为 2026-10-26 组合，已排除 `D2701`/`D2703`/`D903` |
| 归档 | `archive/20261026/` 66 个、`archive/20261028/` 1 个、`archive/20261102/` 1 个（后两个是 10-25 实验残留，**本轮不动**） |
| 归档字段 | 63/66 已含 `taken/taken_weak/coverage/route`；`D584.json`、`K7708.json`、`Z501.json` 为旧格式（**均不在 21 趟基线内**） |
| 网页数据包 | `site/data/` 77 个 js、4.3 MB（75 个 `pool_*.js` + `rail.js` + `rank.js`） |
| 磁盘占用 | 全目录 84 MB：`data/` 60 MB（其中 `output_gtfs.zip` 58.2 MB）、`cache/` 18 MB、`site/` 4.5 MB、`archive/` 404 KB |
| GTFS 日历 | 实测 `gtfs_covers('2026-10-27')` = **True**（且覆盖到 2027-01-10）→ `warm` **0 网络请求** |
| GTFS 版本 | `data/gtfs/version.json` tag `gtfs-20261025-140257`，759 条官方线路 |
| **Git（P01 已完成，2026-10-27 19:00）** | 已是 git 仓库；**基线提交 `b0c47905bc3056e71f8fcffc971d1de7206f4a0a`**（subject `chore(baseline): 建立 2026-10-27 版本基线（方案 A / T0）`），P01 经独立 Reviewer 只读验收 **PASS**。仓库级 `core.autocrlf=false`、`user.name=chaiche`、无远端。**P01 之后工作区允许出现「授权规划文件 / 进度文件」的合法改动（见 §7-P01 白名单）** |
| 离线能力 | GTFS 本地包 58.2 MB + `data/stations.json` 齐备 → P02 可全程离线；唯一联网风险是 GTFS 未覆盖日期或有车不在池里，已设两道门禁 |
| 网页数据备份 | 计划执行时创建 `.backup/site-data-before-20261027/`（77 个 js + `.sha256` 清单 + `.meta` 元数据），已被 gitignore；**有效性只靠清单与校验和判定，不对照覆盖后的 `site/data`** |
| 构建命令 | `$PY build_site.py 2026-10-27`、`$NODE build_rank.js` |
| 验收命令 | `$PY verify_corridor.py --all --date 2026-10-27`（10-26 实测 4 分 36 秒）、`$NODE verify_site.js $LIST` |
| 已有任务目录 | 本目录 `workbuddy-tasks/20261027-review-integration/`：`requirements.md` / `plan.md` / `scheduled_task_prompt.md` / `checkpoint.md` **均已入库**；**无** `report.md` / `review.md` |
| 未知项 | `analyze` / `build_site` / `build_rank` / `verify_corridor` / `verify_site` 的**实际耗时未测**（本轮首次同日期全量跑），需在执行时记录；`warm` 已实测 **22 秒**，不再重跑 |

### 2.1 走廊计数口径（Reviewer 发现，P03 写文档时必须分开陈述）

| 口径 | 数量 | 来源 | 是否参与计算 |
| --- | --- | --- | --- |
| **正式走廊** | **75 条** | `ls corridors/*.json` = 75；`chaiche.load_corridors()` 实测返回 75 个 key | **是**（`warm` / `analyze` / `verify_corridor --all` 全部按这 75 条） |
| 估算里程副本 | **3 份** | `corridors/_estimated/{jinghu,jingha,nanguang}.json` | **否**——`load_corridors()` 只扫 `corridors/` 顶层的 `*.json`，`_estimated` 是子目录，不会被加载 |

- 这 3 份副本是早期骨架：**缺 `chain` / `junctions` 等字段**，站名与里程与正式版一致（逐站比对 km 差异为 0）。
- 因此**任何文档数字都必须写「75 条」**；若同时提到 `_estimated`，必须注明「3 份历史副本，不参与计算」，
  避免被外部读成 78 条。
- P03 修改 `PROJECT.md` / `RUNBOOK` / `README` 时，凡出现走廊总数处，一律按此口径写。

### 2.2 本次分析车次：21 → 18（2026-10-28 批准的方案 A，执行前必读）

> **结论先行**：2026-10-27 这一天，原始清单里的 `D2701`、`D2703`、`D903` **在运行图中不存在**（不开行），
> 因此本轮**只分析当日开行的 18 趟**。这 3 趟**不是**建池失败、**不是**数据丢失、**不是** GTFS 包过期，
> 更**不是**程序缺陷——任何离线建池都不可能把当日不开行的车收进当日池。

**（a）原始 21 趟清单（历史基线，2026-10-26 的车次组合，原文保留、不得删除或改写）**

```
G10 G12 G805 G550 D2701 D2703 D35 Z180 K548 Z12 T122 G1043 G504 G3649 D903 G65 G1379 G1421 G1972 G2684 G2644
```

**（b）本次实际分析清单（18 趟，2026-10-27 当日开行；P02/P04 的 `LIST` 一律用这一行）**

```
G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644
```

逐趟核对（18 趟，缺一即错）：`G10`、`G12`、`G805`、`G550`、`D35`、`Z180`、`K548`、`Z12`、`T122`、
`G1043`、`G504`、`G3649`、`G65`、`G1379`、`G1421`、`G1972`、`G2684`、`G2644`。

**（c）被排除的 3 趟及证据（2026-10-28 只读实测，可复现）**

| 车次 | GTFS `trip_id` | `service_id` | 2026-10-27 开行 | 2026-10-26 开行（对照） | 2026-10-27 池内命中走廊数 |
| --- | --- | --- | --- | --- | --- |
| `D2701` | `4f000D27010K`（乌鲁木齐） | `S327` | **否**（`calendar_dates.txt` 无 `20261027` 记录） | 是（`exception_type=1`） | **0** |
| `D2703` | `8d000D270381`（乌鲁木齐） | `S395` | **否**（同上） | 是 | **0** |
| `D903` | `240000D90320`（深圳北） | `S159` | **否**（同上） | 是 | **0** |

补充事实：三趟车的 `service` 开行日期模式为「周五～周一」，**2026-10-27 是周二**，故当日不开行；
2026-10-26（周日）开行，所以它们出现在 10-26 的池里、也出现在原始 21 趟清单里。
本地 GTFS 包**包含**这三趟车的行程定义（`trips.txt` 有记录），只是 `service_id` 在 10-27 无开行记录；
包内没有 `calendar.txt`，只有 `calendar_dates.txt`（`exception_type` 全为 1），
所以「某天开行」只能靠 `service_id` 是否出现在该日期判断（见 `chaiche.py:538-539`、`566-569`）。

**（d）因此产生的口径调整（本文件已全部同步，勿再按旧数字执行）**

| 项 | 旧（21 趟口径） | 新（18 趟口径） |
| --- | --- | --- |
| P02 门禁 B | 21 趟全部命中 | **18 趟全部命中；且 3 趟排除车必须池内 0 命中 + GTFS 日历复核不开行** |
| P02 `analyze` | 21 趟 | **18 趟**（`analyze.exit` 有 18 个 `exit=0`） |
| `archive/20261027/` | 21 个 | **18 个** |
| P02 步骤 11 / P04 步骤 1 的 `verify_site` | 21 趟，`✅` 期望 84 | **18 趟，`✅` 期望 72**（18 × 4 项） |
| P04 提交路径 | 29（4 文档 + 4 任务文件 + 21 归档） | **27（4 文档 + 4 任务文件 + 18 归档 + `.gitignore`）** |
| `report.md` | 不提 3 趟 | **必须写明 21→18 的原因、具体排除车次、以及「非建池失败」的判定依据** |

> **硬约束**：不得为了「凑满 21 趟」而 ① 联网补齐、② 改车次运行日期、③ 改本地 GTFS 数据、
> ④ 改任何业务代码、⑤ 用同走廊的其它车次顶替。以上任一动作都属越权，必须停下等用户批准。

---

## 3. 批准范围与「批准规划 ≠ 批准执行」

- 用户已选定 **方案 A**，即 T0 + T1 + T4，对应本文 **P01 / P02 / P03**（P04 是收尾验证，强制包含）。
- **规划范围与批准范围现已一致：`approved_scope: P01-P04`（方案 A 全量）。**

  | 批准批次 | 时间 | 范围 | 状态 |
  | --- | --- | --- | --- |
  | 第一次 | 2026-10-27 18:53 | **P01**（Git 版本基线） | **已执行完成**，独立 Reviewer 只读验收 **PASS**（基线 `b0c4790…`） |
  | 第二次 | 2026-10-27 19:25 | **P02 / P03 / P04**（数据刷新 / 文档修正 / 收尾验证） | 已批准；**P02 已执行到门禁 B 并被拦截**（21 趟缺 3 趟，见 §2.2） |
  | 第三次 | 2026-10-28 12:2x | **方案 A：2026-10-27 只分析当日开行的 18 趟** + `.gitignore` 新增 `/workbuddy-tasks/*/logs/` | 已批准；本次仅做**定向修订**（`plan.md` / `scheduled_task_prompt.md` / `.gitignore`），**不新增、不删除任何阶段** |
  | 第四次 | 2026-10-28 12:33 | **`.gitignore` 随 P04 一并提交（方案 1）**：P04 提交路径 26 → **27** | 已批准；仅做**最小范围修订**，**未执行 P02–P04、未提交**。此后 `.gitignore` **不再需要 Executor 询问** |

- 执行约束：**P01 已完成，Executor 必须复验后跳过 P01**（不得重跑 `git init`、不得重复基线提交）；
  **P02 的 `warm` 也已实际完成**（75 个池，2026-10-28 12:17），必须**复验后复用**，不得重复构建（见 §7-P02 步骤 4b）。
- 执行顺序固定 `P02 → P03 → P04`，三阶段都做完才算完成本轮；中途失败按 §11 停止并写 `report.md`（`PARTIAL`）。
- **准确恢复位置**：`P02` 的**步骤 4b（warm 完成性复验）→ 步骤 5（修订版门禁 B，18 趟）**；
  **不要**从步骤 4（`warm`）重跑，**不要**从步骤 1 重来。

---

## 4. 已确认决策与后续约束（Q1，供未来 T2 引用）

> 本节由用户于 2026-10-27 明确确认。**本轮不实施**，仅记录，避免未来规划 T2 时重新讨论。

**Q1 决策：走廊末站的真实停车窗口**

> 如果某站是列车在当前走廊上的最后一站，但不是该列车真正的终到站，而且存在真实的到发时刻，
> 那么该站的停车窗口应纳入越行候选分析。

并且必须区分三个层次，不得混为一谈：

| 层次 | 含义 | 判据 |
| --- | --- | --- |
| **真实停车窗口** | 该站确有有效到达与发车时刻，构成一个待避窗口 | `arr` / `dep` 均有效，且 `dep - arr >= MIN_DWELL_FOR_WAIT`(5 分)，且该站不是该车数据中的终到站 |
| **越行候选** | 满足初步时空条件，尚待进一步判定 | 候选车经停该站、同方向、通过时刻落入候选范围 |
| **确认越行** | 达到项目既定证据等级 | 现有 `judge()` 的 A/B 级确认口径（含强制定位、Δ 翻转、嵌套不等式） |

**明确约束**：「存在长时间停车」本身**不构成**越行结论，不得由 dwell 直接推出越行。

**本轮约束（硬性）**：

- 不修改 `chaiche.py` / `site/engine.js` 的任何判定逻辑；
- 不调整 `build_rank.js` 的排名规则；
- 不因本决策而"顺手"把 Python 的终到站过滤或 JS 的末站过滤对齐。

**供 T2 引用的事实基线**（本次实测，2026-10-26 数据）：末站停站 ≥5 分共 2,228 条，
其中「该站 = 该车数据终到站」**7** 条、「车在该站之后继续」**2,221** 条。
（详细分析见 `requirements.md` §3.1，**该文件的结论以本次更正后的口径为准，见 §13**。）

---

## 5. 明确排除（本轮一律不做）

| 编号 | 任务 | 处置 |
| --- | --- | --- |
| T2 | 末站停车窗口判定算法修改 | 排除。仅记录 §4 决策 |
| T3 | `verify_site` 验收体系补强 | 排除。**本轮即使全绿，也不得宣称 Python/JS 差异已被完整验证** |
| T5 | 根目录文件清理、删除、移动 | 排除。不删不移任何待清理对象（`check_*.md`、重复评审、`gen_corridors.py`、`archive/20261028` + `archive/20261102` 全部原样保留） |
| T6 | Pipeline 总入口 + `buildId` | 排除 |
| T7 | 证据面板 | 排除 |
| T8 | 径路证据机制（`complete_stations`） | 排除 |
| T9 | 独立固定回归基线 | 排除 |
| T10 | 补充新线路 | 排除 |
| T11 / T12 | 统一事件模型 / 只保留一套判定 | 排除 |
| C6 / C7 | RUNBOOK §8 缺口榜、交接文档「剩余 5 条」清单 | 排除。需要缺口重算工具，本轮不具备，只标注基准日 |
| — | 修改 `data/gtfs/output_gtfs.zip` | 禁止 |
| — | 手工编辑 `archive/*.json` | 禁止（归档只能由 `analyze` 写入） |
| — | 为通过测试而放宽校验标准或改判定规则 | 禁止 |
| — | 改变双实现架构（Python + JS 镜像） | 禁止，保持现状 |

---

## 6. 依赖关系与执行顺序

```
P01 Git 基线
      │（必须最先：没有它，P02/P03 的改动无法回滚）
      ▼
P02 数据刷新 2026-10-27
      │（P03 的数字必须来自刷新后的实际数据）
      ▼
P03 文档口径修正
      │
      ▼
P04 收尾验证（全量复跑 + 一致性检查 + 写 report.md）
```

顺序不可调换的理由：
- P02 会覆盖 `site/data/*.js`（77 个文件）。没有 P01 的基线，覆盖后无法 diff，只能靠重跑旧日期恢复。
- P03 要写进文档的每个数字都必须来自 **2026-10-27 的实测输出**；若先改文档再刷数据，等于把过期数字换个日期继续留着。
- P04 必须在 P03 之后：文档改动本身也可能引入错误（如写错行号、写错数字来源）。

---

## 7. 执行阶段

### P01 建立 Git 版本基线

> **状态：已完成（2026-10-27 19:00）。**
> 基线 Commit：`b0c47905bc3056e71f8fcffc971d1de7206f4a0a`（subject `chore(baseline): 建立 2026-10-27 版本基线（方案 A / T0）`）。
> 独立 Reviewer 只读验收结论：**PASS**。
> 本节保留完整步骤与恢复方法，供「换会话续做 / 怀疑基线被破坏」时复核；**正常情况下不要再执行一遍**。

- **目标**：在项目根目录初始化本地 Git 仓库，用合理的 `.gitignore` 排除派生产物与 58 MB 二进制包，完成一次可回滚的**基线提交**，并把该提交的 hash 记进 `checkpoint.md` 供后续复核。

- **修改范围**
  - 新增：`C:\Users\nuansediao\chaiche\.git\`（由 `git init` 生成）
  - 新增：`C:\Users\nuansediao\chaiche\.gitignore`
  - 新增/更新：`workbuddy-tasks\20261027-review-integration\checkpoint.md`（里程碑进度文件）
  - **改动已有业务文件的字节数为零**。

- **提交模型（重要：不要用「提交总数」判断阶段；不要用「工作区完全干净」判断 P01）**

| 提交 | 何时产生 | 内容 | 如何**查询**（不依赖任何 hash 文本文件） |
| --- | --- | --- | --- |
| `BASELINE` | P01 步骤 5 | 2026-10-27 的只读基线 | `git log --format='%H %s' --grep='^chore(baseline):'` |
| `DOCS` | P04 步骤 7 | 四个 `.md` + `checkpoint.md` + `report.md` | `git log --format='%H %s' --grep='^docs:'` |
| `CHORE`（可选） | 不需要 | **本版已取消**：`docs_commit` 改为「按 subject 检索」，不再回填，因此不存在循环回填问题 | — |

**哈希记录的唯一方式**（废弃 `.baseline_commit` / `.docs_commit` 两个点文件）：

1. **baseline hash 写进 `checkpoint.md` 的 `baseline_commit:` 字段**——它在 P01 步骤 5 提交后即可获得，
   不存在「值还没生成就要写」的问题。
2. **docs 提交不在任何文件里写 hash**，只记录**选择器**：`docs_commit_selector: subject 以 "docs:" 开头的提交（HEAD 或 HEAD~0）`。
   需要 hash 时用 `git log --format=%H --grep='^docs:' -1` 现查。
3. **为什么不再用点文件**：`.baseline_commit` / `.docs_commit` 是未跟踪文件，会永久污染 `git status`，
   导致 P04「工作区干净」这条要求永远无法满足。取消它们后，唯一的进度产物是受版本管理的 `checkpoint.md`。
4. **断点恢复查询方式**（两个重要提交都可查、可验）：
   ```bash
   git log --format='%H %s' --grep='^chore(baseline):'   # 基线
   git log --format='%H %s' --grep='^docs:'              # 文档提交
   ```

**授权变更白名单 vs 意外修改（跨阶段通用，P01 之后尤其重要）**

> 背景：`plan.md` 与 `scheduled_task_prompt.md` **已在 2026-10-27 19:00 进入基线提交**。
> 因此后续任何批准的规划修订（例如用户扩大 `approved_scope`、修订计划文件本身）都会让工作区出现**合法改动**。
> 这类改动**不是**「意外修改」，不得用「工作区必须干净」或「自动撤销」来处理。

| 类别 | 具体路径 | 允许状态 | 处理方式 |
| --- | --- | --- | --- |
| **A. 授权规划文件** | `workbuddy-tasks/20261027-review-integration/plan.md`、`scheduled_task_prompt.md` | 允许「已修改未提交」（只要修改内容属于审批/规划修订） | 记录进 `checkpoint.md`；**P04 提交时显式纳入提交清单** |
| **A2. 当日归档（P02 产物）** | `archive/20261027/<18 趟当日开行车>.json`（恰好 **18** 个，名单见 §2.2(b) 与 §7-P02 的 `LIST`） | 允许「未跟踪新文件」 | **P04 显式 `git add -- archive/20261027`，并核对恰为 18 个**；**不得纳入其它日期归档**；`D2701`/`D2703`/`D903` 当日不开行，**不得**出现其归档 |
| **B. 进度文件** | `workbuddy-tasks/20261027-review-integration/checkpoint.md`（P04 另有 `report.md`） | 允许「已修改/新增未提交」 | P04 统一提交 |
| **C. WorkBuddy 运行记忆（已解除跟踪）** | `.workbuddy/memory/`（整个目录，见 `.gitignore` 第 26 行 `/.workbuddy/memory/`） | **自 2026-10-28 起不再被 Git 跟踪，`git status` 中不会出现** | **不构成工作区脏状态的判据，也不得纳入任何提交**。本地文件由 WorkBuddy 自行维护，**不得删除、不得重新 `git add`** |
| **E. `.gitignore`（2026-10-28 v7 授权修复，**已获用户批准纳入 P04 提交**）** | `C:/Users/nuansediao/chaiche/.gitignore`（新增 `/workbuddy-tasks/*/logs/`，现第 31–35 行） | 允许「已修改未提交」 | **不是意外修改，不得撤销**。**2026-10-28 12:33 用户明确授权：随 P04 一并提交**（白名单第 4 项，路径数 26 → **27**）。Executor **不得**因这一项再次暂停、**不得**先问、**不得**留到提交之后再补 |
| **D. 意外修改** | 其它任何路径（尤其 `*.py`、`site/*.js`、`corridors/`、`data/`、`archive/20261026` 与其它日期归档、四个待改文档在 P03 之前的变化） | 一律不允许 | **停止 + 完整清单 + 等人工确认**，禁止自动撤销（§10.2） |

> 说明：`archive/` 目录**不在 `.gitignore` 中**（`archive/20261026/` 本来就受版本管理）。
> 因此 P02 写出的 `archive/20261027/` 会成为**未跟踪文件**；若 P04 不显式提交，工作区永远不干净。
> 这也是 A2 类存在的唯一原因——**只允许当次生成、且通过验收的那 18 个**（21 趟原始基线中 3 趟当日不开行，见 §2.2）。

> **C 类变更说明（2026-10-28）**：`.workbuddy/memory/` 曾被纳入 P01 基线，但其内容是 WorkBuddy 每日
> 运行记录，会持续追加，使工作区长期处于「有未申报改动」状态。经用户显式授权，已用独立维护提交
> `ace9926…`（`chore(workflow):`）从跟踪中移除并整体写入 `.gitignore`。**本地文件一个都没删**。
> 因此：**该目录的任何变化都不再作为工作区脏状态或暂停依据**，也不得出现在任何提交里。

- **P01 的完成标准**：`git cat-file -e <baseline>^{commit}` 成功 + 该提交是 HEAD 的祖先 +
  工作区里**不出现 D 类改动**（A/B/A2 类允许存在；C 类自 2026-10-28 起已被 gitignore 排除，不再进入 `git status`）。
  **不是**「`git status` 完全为空」。
- **P04 提交完成之后**，才要求 `git status --porcelain` **完全为空**（此时 A/B 类都已入库；C 类不参与判定）。
- 提交数量只作为记录信息，**不作为任何阶段的判据**；当前 `git log --oneline | wc -l` = 2（baseline + workflow 维护）
  只说明「P02–P04 尚未产生 `docs:` 提交」，既不是失败证据，也不是完成证据。
- **禁止**为了让工作区变干净而执行 `git checkout --` / `git restore` / `git stash` / `git clean`。

- **详细步骤**

  **1）探测仓库现状（分三种情况，不要盲目 `git init`）**

  ```bash
  cd /c/Users/nuansediao/chaiche
  git rev-parse --is-inside-work-tree 2>&1    # 非仓库时输出 fatal: not a git repository
  test -d .git && echo "有 .git 目录" || echo "无 .git 目录"
  git --version                               # 期望 2.55.0.windows.3
  ```

  | 探测结果 | 含义 | 动作 |
  | --- | --- | --- |
  | 非仓库、无 `.git` | 全新开始（首次执行的正常情况） | 走步骤 2 |
  | 有 `.git` 但无任何提交（`git log` 报错） | 上次 init 了但没提交 | **跳过步骤 3 的 `git init`**，直接检查 `.gitignore`（步骤 2）后走步骤 4 |
  | 有 `.git` 且有提交 | 基线已存在 | **不得再 init**；核对 `checkpoint.md` 里的 `baseline_commit` 与该提交是否一致，一致则本阶段视为已完成，跳到 P02 |

  **2）写入 `.gitignore`（内容逐字如下；若文件已存在且内容一致则跳过）**

  ```gitignore
  # ── 派生的数据与产物（可由 GTFS 离线重建，勿入版本库）──────────────
  # 车次池：75 个 json / 18 MB，逐日累积；warm 可用 GTFS 重建（0 网络请求）
  /cache/
  # 网页数据包：build_site.py / build_rank.js 生成，77 个文件 / 4.3 MB
  /site/data/

  # ── 本地安全备份（P02 覆盖 site/data 前的快照，只在本机，不入库）────
  /.backup/

  # ── 大体积原始包（58.2 MB），按 data/gtfs/version.json 的 tag 可重新获取
  /data/gtfs/output_gtfs.zip
  # 与 lines.json 同尺寸的冗余备份
  /data/gtfs/lines.json.bak

  # ── 工具与系统 ─────────────────────────────────────────────
  __pycache__/
  *.pyc
  *.log
  Thumbs.db
  desktop.ini
  .DS_Store

  # ── WorkBuddy 运行记忆（本机运行状态，逐日追加，不属项目产物）──────
  # 2026-10-28 chore(workflow): 从 Git 跟踪中移除，改由本地维护，
  # 避免每日自动追加把工作区常态标脏、干扰计划边界检查。
  /.workbuddy/memory/

  # ── 任务目录内的临时中间产物（报告与计划本体要提交）────────────
  /workbuddy-tasks/*/tmp/
  ```

  > **2026-10-28 追加**：上面 `/.workbuddy/memory/` 三条注释 + 一条规则是 v6 修订后 `.gitignore` 的
  > **实际现状**（由 `ace9926…` 提交写入，位于文件第 23–26 行附近，紧接 `.DS_Store` 之后）。
  > 若因任何原因需要重建 `.gitignore`，**必须包含这一段**，否则记忆目录会重新变脏。

  > 设计说明（写进 `report.md`，供未来考古）：
  > `cache/` 与 `site/data/` 是派生数据，`warm` + `build_site` 可离线重建（实测 GTFS 覆盖 2026-10-27，0 请求）；
  > 若纳入版本库，每次刷新都会新增 ~22 MB，仓库会迅速失控。
  > **代价**：`cache/*.json` 内含 `built_at` 时间戳，重建后内容等价但非字节相同，因此**不能用 git 精确还原某一天的缓存**；
  > 这一限制由「`archive/` 入库（保留判定产物）+ `data/gtfs/version.json` 入库（可定位原始包）+ `.backup/` 本地快照」共同弥补。

  **3）初始化并设置仓库级配置（仅在步骤 1 判定「全新开始」时执行）**

  ```bash
  cd /c/Users/nuansediao/chaiche
  git init -b main
  # 仓库级（非全局）配置：只影响本仓库
  git config core.autocrlf false     # 全局是 true，会让二次 status 出现假改动
  git config user.name  "chaiche"
  git config user.email "chaiche@localhost"
  git config --get user.name; git config --get user.email; git config --get core.autocrlf
  ```

  > `user.name` / `user.email` 全局为空，不配置会导致 `commit` 失败。
  > 只写**仓库级**配置，不动全局设置；用户可随时改成自己的身份。

  **4）暂存并做提交前审查（关键步骤；必须看完整清单，不许只看前几条）**

  ```bash
  cd /c/Users/nuansediao/chaiche
  git add -A

  echo "=== 1. 暂存文件总数 ==="
  git ls-files | wc -l
  echo "=== 2. 误纳入派生产物的计数（三项必须为 0）==="
  echo "cache:      $(git ls-files -z -- cache | tr -cd '\0' | wc -c)"
  echo "site/data:  $(git ls-files -z -- site/data | tr -cd '\0' | wc -c)"
  echo "gtfs zip:   $(git ls-files -z -- data/gtfs/output_gtfs.zip | tr -cd '\0' | wc -c)"
  echo ".backup:    $(git ls-files -z -- .backup | tr -cd '\0' | wc -c)"
  echo "=== 3. 全部已暂存文件（按大小降序，完整输出，不截断）==="
  git ls-files -z | xargs -0 ls -l | awk '{printf "%8.1f KB  %s\n", $5/1024, $9}' | sort -rn > /tmp/staged_by_size.txt
  cat /tmp/staged_by_size.txt
  echo "=== 4. 体积分布（最大的 10 个）==="
  head -10 /tmp/staged_by_size.txt
  echo "=== 5. 敏感信息扫描（完整输出，不截断）==="
  git grep --cached -nEi "sharecode|api[_-]?key|secret|token|passw|BEGIN .*PRIVATE KEY|sk-[A-Za-z0-9]{10}|AKIA[0-9A-Z]{16}" > /tmp/sensitive_scan.txt || true
  wc -l < /tmp/sensitive_scan.txt
  cat /tmp/sensitive_scan.txt
  ```

  > **退出码提醒**：`git grep` 在**零匹配**时返回 1，这是「干净」的正常结果，**不是失败**。
  > 同理 `grep -c` 零匹配也返回 1。凡此类命令一律加 `|| true`，判据看**输出内容**而不是退出码。

  判定规则（逐条核对，任一不符即停）：
  - 暂存文件总数应在 **250 上下**（记录实际值）；为 0 或超过 400 → 停止排查；
  - 四个派生产物计数**必须全为 0**（`cache` / `site/data` / `output_gtfs.zip` / `.backup`）；
  - 步骤 3 的**完整清单**必须逐行看过：不允许出现 `.backup/`、`__pycache__`、`*.log`、`tmp/` 下的东西；
  - 最大文件必须 < 1 MB（当前最大应为 `corridors/` 或 `reports/` 内的文本）；
  - 敏感扫描**完整结果**必须逐行看过：本项目唯一已知项是发布分享码
    `chaiche.app.workbuddy.host/?sharecode=...`，出现在 `HANDOFF_session_2026-10-26.md`、`project-context.md`、
    `PROJECT.md`、`RUNBOOK_add_corridor.md`（5 处）。**这是公开分享链接，不是凭据**，本地仓库无远端，可接受。
    若出现任何 `PRIVATE KEY` / `sk-` / `AKIA` 形式的真实凭据 → **立即停止**，不提交，报告后等用户决定。

  **5）提交、登记基线 hash，然后写进度文件**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  git commit -m "chore(baseline): 建立 2026-10-27 版本基线（方案 A / T0）"
  echo "baseline_commit=$(git rev-parse HEAD)"
  git log --oneline | cat
  git count-objects -vH | grep size-pack || true
  ```

  接着把 hash 写进 `checkpoint.md`（该文件此时会变成「已修改未提交」，**这是预期的**）：

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  BASE=$(git log --format=%H --grep='^chore(baseline):' -1)
  echo "将写入 baseline_commit=$BASE"
  ```

  在 `checkpoint.md` 里填：`baseline_commit: $BASE`、`baseline_committed_at: <时间>`、`P01: DONE`。
  **不要创建 `.baseline_commit` 点文件**（会永久污染工作区）。

  然后看工作区：`git status --porcelain` 里**只允许**出现白名单 A/B/C/**E** 类路径（见上方「授权变更白名单」）。
  **E 类 = `.gitignore`**（2026-10-28 v7 日志忽略修复，已获授权随 P04 提交）——
  `M .gitignore` 属**正常**，**不是**意外修改，**不得**停止、**不得**撤销。

- **完成标准**（全部满足才算 PASS）
  1. `git rev-parse --is-inside-work-tree` 输出 `true`；
  2. `git log --format='%H %s' --grep='^chore(baseline):'` 有且只有 1 条结果，取到 hash；
  3. `checkpoint.md` 的 `baseline_commit` 与第 2 步查到的 hash **一致**，且 `git cat-file -e <hash>^{commit}` 成功；
  4. `git merge-base --is-ancestor <hash> HEAD` 退出码为 0（基线是当前 HEAD 的祖先或本身）；
  5. **工作区不存在 D 类（意外）改动**：`git status --porcelain` 的每一行路径必须落在
     白名单 A（`plan.md` / `scheduled_task_prompt.md`）、A2（`archive/20261027/` **18 个**）、
     B（`checkpoint.md`、P04 的 `report.md`）、**E（`.gitignore`，2026-10-28 授权修复，随 P04 提交）** 之内。
     **C 类（`.workbuddy/memory/`）自 2026-10-28 起已被 `.gitignore` 排除，本就不应出现在 `git status` 中**；
     若它反而出现，说明忽略规则失效，属异常，需报告。
     出现任何其它路径 → 按 §10.2 **停止、记录清单、等人工确认**，不得自行撤销；
  6. `git ls-files -- cache`、`-- site/data`、`-- .backup` 均为空；`git count-objects -vH` 的 `size-pack` < 6 MB；
  7. **基线提交的内容**（用 `git show --name-only <baseline>` 查，属不可变历史）包含：`chaiche.py`、
     `corridors/`（75 个正式走廊 + `_estimated/` 3 份副本）、`archive/`、`site/{app,engine,share}.js`、
     `site/index.html`、`site/style.css`、`data/stations.json`、`data/gtfs/lines.json`、`data/gtfs/version.json`、
     四个待改文档、任务目录 `*.md`。
     该提交当时还包含 `.workbuddy/memory/` 三个文件，但它们已于 2026-10-28 由维护提交 `ace9926…`
     解除跟踪，**当前索引中不应再有**（`git ls-files -- .workbuddy` 为空）。
     判据只针对基线提交内容 + 当前索引无 `.workbuddy`，**不得**因为「现在不跟踪了」去质疑基线历史；
  8. **不得**以「提交总数 = 1」或「工作区完全干净」作为判据。

- **失败处理**
  - 误把 `cache/` / `site/data/` / `.backup/` 纳入：`git reset`（仅取消暂存，**不动工作区文件**）→ 修 `.gitignore` → 重新 `git add -A`。
    `git reset` 不改工作区，属安全操作；但仍须在报告里说明。
  - 最大文件超 1 MB：查明是哪一个，补 `.gitignore`；不得硬提交。
  - `commit` 报身份缺失：补仓库级 `user.name/email` 后重试。
  - 已有 `.git` 且已有提交：**不要 init、不要重复提交**，按步骤 1 的第三种情况处理。
  - **工作区出现白名单以外的改动**：停止，输出 `git status --porcelain` 全量清单，等用户确认。
    **禁止**自行 `git checkout --` / `git restore` / `git stash` 处理这些改动。
  - **已知复发源 —— `data/gtfs/version.json` 三个元数据字段漂移**：`import_lines.py --sync` 在
    「`lines_sha1` 相同、仅版本号更新」分支会改写 `tag` / `published_at` / `fetched_at`（实测 2026-10-28 09:50 发生一次：
    `tag` → `gtfs-20261027-074248`、`fetched_at` → `2026-10-28 09:50`，而 `lines.json` 与 `output_gtfs.zip` 均未变）。
    该路径属 **D 类（`data/**`）**，**严格判据不变**：一旦出现即停止、完整报告，**不得自行还原、不得提交**。
    2026-10-28 曾由用户逐字段核对（仅上述 3 个字段不同、其余 5 个字段与 759 项 `line_names` 完全一致）后
    授权备份并 `git restore` 回基线；`git restore` 不在执行者自主权限内，**后续轮次遇到同类情况仍须先申请**。
  - 发现真实凭据：停止，报告，等用户决定。

- **恢复方法（用真实 hash + Git 对象检查，不读点文件、不看提交数量）**

  已知基线：`b0c47905bc3056e71f8fcffc971d1de7206f4a0a`。复核命令：

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  BASE=b0c47905bc3056e71f8fcffc971d1de7206f4a0a
  git rev-parse --is-inside-work-tree
  git cat-file -t "$BASE"                       # 期望 commit
  git show -s --format='%H %ci %s' "$BASE"      # 期望 subject 以 chore(baseline): 开头
  git merge-base --is-ancestor "$BASE" HEAD && echo "基线是 HEAD 的祖先，OK"
  git log --format='%H %s' --grep='^chore(baseline):' | cat
  git status --porcelain | cat
  grep -n "baseline_commit" workbuddy-tasks/20261027-review-integration/checkpoint.md 2>/dev/null || echo "checkpoint 无该字段"
  ```

  | 观察到的状态 | 结论 | 动作 |
  | --- | --- | --- |
  | 非仓库 / `git cat-file -t` 失败 | P01 未完成或基线对象丢失 | 从步骤 1 重新判断；**对象丢失属异常，停止报告** |
  | `git cat-file -t` = commit 且是 HEAD 祖先 | **P01 已完成** | 跳过 P01 |
  | 同上，且 `git status` 只有白名单 A/A2/B/**E** 类路径（`plan.md`、`scheduled_task_prompt.md`、`checkpoint.md`、`archive/20261027/*`、`.gitignore`） | **P01 已完成（含跨阶段授权的规划修订与 `.gitignore` 修复，属正常）** | 跳过 P01；把这些变更记进 `checkpoint.md`，由 P04 纳入提交 |
  | 同上，但 `git status` 出现白名单外路径 | P01 已完成，但存在 D 类意外改动 | **停止 + 完整清单 + 等人工确认**；不得自动撤销 |
  | `checkpoint.md` 缺 `baseline_commit` | 只差登记 | 用上面的 hash 补写，不必重做提交 |
  | 无任何提交 | 上次 init 未提交 | **不重新 init**，从步骤 4 继续 |
  | 只有 `docs:` 提交、`git cat-file -t $BASE` 失败 | 异常（历史被改写或基线被丢弃） | 停止，报告，**不得自行修复历史** |

- **风险**
  - 低。`git init` 不改变任何现有文件内容。
  - 唯一不可逆动作是「删除 `.git` 目录」——**本阶段不做**；确需重建属删除操作，须用户单独批准。
  - `core.autocrlf` 若沿用全局 `true`，会在二次 `git status` 时出现大量假改动，因此显式设为 `false`。
  - 若 `.gitignore` 写错导致 58 MB zip 入库，`git reset` 可完全撤销（不涉及工作区），但**必须在 commit 之前发现**，所以步骤 4 的审查不能省。

---

### P02 刷新 2026-10-27 数据（warm → analyze → build → rank → verify）

- **目标**：把全部 75 条走廊的车次池、**18 趟当日开行车的归档**、网页数据包与榜单统一到 **2026-10-27**，并用现有验收脚本证明「全部走廊 PASS、18 趟对账无 ❌」。
  （`warm` 阶段已于 2026-10-28 12:17 完成，本轮**复验后复用**，不重复构建；21→18 的口径见 §2.2。）

- **修改范围**
  - **复用（已存在，不得重建）**：`cache/2026-10-27/*.json`（**75 个，2026-10-28 12:17 已由 `warm` 建成**，全部 `source=gtfs`、`net_calls=0`）。只允许读取与校验，**不得重跑 `warm`、不得手工改池、不得删除**。
  - 新增：`archive/20261027/*.json`（预期 **18** 个，名单见 §2.2(b)；若已存在则同名覆盖）。
    **`archive/` 不在 `.gitignore` 中**，因此这 18 个文件此刻是「未跟踪新文件」，
    由 **P04 步骤 3 显式提交**；P02 阶段**不要**做任何 `git add`。
  - **新增本地安全备份**：`.backup/site-data-before-20261027/`（77 个 js 的字节级副本）+ `.sha256`（校验清单）+ `.meta`（创建时间/文件数/总字节/清单自身校验和）；该目录已被 `.gitignore` 的 `/.backup/` 排除。**一旦 `site/data` 被覆盖，有效性判定只依据备份侧证据，不再与当前 `site/data` 比对**
  - 覆盖：`site/data/*.js`（77 个：75 个 `pool_*.js` + `rail.js` + `rank.js`）
  - 新增（临时产物，不入库）：`workbuddy-tasks/20261027-review-integration/logs/*.log`、`.../tmp/r_<车次>.md`
  - **绝对不动**：`cache/2026-10-26/`、`archive/20261026/`、`corridors/`、`*.py`、`site/{app,engine,share}.js`、
    `site/index.html`、`site/style.css`、`data/gtfs/*`

- **网络策略（硬性）**

本阶段**必须全程离线**。仓库里唯一可能联网的入口只有三个，逐一把住：

| 入口 | 触发条件 | 把守方式 |
| --- | --- | --- |
| `build_pool_auto` → 12306 逐车抓取 | `gtfs_covers(day)` 为 False | 步骤 2 门禁：必须为 True，否则停止 |
| `analyze` 取目标车经停 | 该车不在当日池里（`cached_target` 为空） | 步骤 5 门禁：**18 趟必须全部命中**，缺失即停止 |
| `load_stations()` 下载站表 | `data/stations.json` 不存在 | 步骤 2 一并确认该文件存在 |

**离线自证**：`warm` 建的每个池里都有 `source` 与 `net_calls` 字段，必须全部为 `source='gtfs'` 且 `net_calls=0`（步骤 4 校验）。
若发现任何一条不是，说明发生了联网，**立即停止并报告**，不得继续。
**若离线检查发现数据缺失（GTFS 不覆盖、某车不在池里、某走廊建池失败）：暂停并向用户说明，不得未经授权改为联网批量抓取。**

- **详细步骤**

  **1）环境与目录（每个命令块都自带变量定义；不要假设 shell 状态在块之间保留）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  NODE=~/.workbuddy/binaries/node/versions/22.22.2-6/node
  LOG=workbuddy-tasks/20261027-review-integration/logs
  TMP=workbuddy-tasks/20261027-review-integration/tmp
  BK=.backup/site-data-before-20261027
  mkdir -p "$LOG" "$TMP" "$BK"
  LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
  test -x "$PY" && echo "PY ok" || echo "PY 缺失，停止"
  test -x "$NODE" && echo "NODE ok" || echo "NODE 缺失，停止"
  ```

  **2）门禁 A：离线条件必须成立**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  test -f data/stations.json && echo "stations.json 存在" || echo "stations.json 缺失 → 会触发联网下载站表，停止"
  test -f data/gtfs/output_gtfs.zip && echo "GTFS 包存在" || echo "GTFS 包缺失 → 停止"
  $PY -c "import sys;sys.path.insert(0,'.');import chaiche as C;print('gtfs_covers_20261027 =',C.gtfs_covers('2026-10-27'))"
  ```

  三者必须全部为「存在 / True」。任一不满足 → **立即停止整个 P02**，报告「离线条件不成立，继续会触发联网」，等用户决定。

  **3）记录基线，供事后比对「旧数据未被改动」**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  LOG=workbuddy-tasks/20261027-review-integration/logs
  {
    echo "cache-1026=$(ls cache/2026-10-26/*.json 2>/dev/null | wc -l)"
    echo "archive-1026=$(ls archive/20261026/*.json 2>/dev/null | wc -l)"
    find cache/2026-10-26 archive/20261026 -type f -printf "%T@ %p\n" 2>/dev/null | sort -rn | head -1
  } | tee "$LOG/_baseline.txt"
  ```

  期望 `cache-1026=75`、`archive-1026=66`，并记下最新 mtime（阶段结束时必须不变）。

  > **日志目录已整体忽略（2026-10-28 新增）**：`.gitignore` 现含 `/workbuddy-tasks/*/logs/`，
  > 因此 `_baseline.txt`、`_after.txt`、`analyze.exit` 等非 `*.log` 后缀**也不会污染工作区**
  > （此前只忽略 `*.log`，`_baseline.txt` 曾让 `git status` 变脏）。
  > **既有日志一个都不删、不移动、不改名**；`git check-ignore -v` 应命中 `.gitignore` 的该行。

  **4）warm：75 条走廊的 2026-10-27 车次池（已于 2026-10-28 12:17 完成 · 本轮只复验，禁止重跑）**

  > **重要**：`warm` 已实际执行完成（75/75 池、全部 `source=gtfs`、`net_calls=0`、`warm_exit=0`、耗时 22 秒），
  > **本轮不得重复构建**。下面的命令块**仅作历史记录**，只有当「步骤 4b 复验不通过且用户明确批准重建」时才能执行。
  > 直接重跑会覆盖已有池（`built_at` 变化），并使「已完成的产物」与验收证据脱节。

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  LOG=workbuddy-tasks/20261027-review-integration/logs
  $PY chaiche.py warm --date 2026-10-27 > "$LOG/warm.log" 2>&1
  echo "warm_exit=$?" | tee -a "$LOG/warm.log"
  ```

  检查（`grep -c` 零匹配时退出码为 1，**这是正常结果**，所以统一加 `|| true`，只看数字）。下面整段原样复制（heredoc 的 `EOF` 必须顶格）：

```bash
cd /c/Users/nuansediao/chaiche || exit 1
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
LOG=workbuddy-tasks/20261027-review-integration/logs
echo "缓存写入条数: $(grep -c '\[缓存\]' "$LOG/warm.log" || true)   # 期望 75"
echo "联网降级次数: $(grep -c 'GTFS 日历未覆盖' "$LOG/warm.log" || true)   # 期望 0"
echo "当日池文件数: $(ls cache/2026-10-27/*.json 2>/dev/null | wc -l)   # 期望 75"
# 离线自证：source 必须全为 gtfs，net_calls 必须全为 0
$PY - <<'EOF'
import json, glob
bad = []
for f in sorted(glob.glob('cache/2026-10-27/*.json')):
    j = json.load(open(f, encoding='utf-8'))
    if j.get('source') != 'gtfs' or j.get('net_calls') != 0:
        bad.append((f, j.get('source'), j.get('net_calls')))
print('池文件 %d 个；非离线来源 %d 个' % (len(glob.glob('cache/2026-10-27/*.json')), len(bad)))
for b in bad:
    print('  非离线:', b)
EOF
```

  - 「联网降级次数」> 0 → **立即停止**（说明走进了联网分支）。
  - 「非离线来源」> 0 → **立即停止**，报告是哪几条。
  - 当日池不足 75 → 列出缺失的走廊 key（对比 `corridors/*.json` 文件名），**停止并报告**，不得让后续步骤在缺池状态下继续。
  - 记录 `warm.log` 末尾输出与实际耗时（写入 `report.md`）。

  **4b）warm 完成性复验（本轮真正的起点；通过则直接进入步骤 5）**

  > **规则**：`checkpoint.md` 里 `P02` 的 `warm` 已记录为完成，但 **`DONE` 不能当作事实**。
  > 必须先按下面的脚本复验 75 个池的**文件完整性 / 日期 / `source` / `net_calls`** 与 `warm.log`，
  > **复验通过 → 直接进入步骤 5，不重跑 `warm`**；
  > **证据不足 → 暂停并报告**（列出缺哪几项），**不得自行重跑 `warm`**（重建须用户批准）；
  > **也不得因为「checkpoint 写着 DONE」就跳过本步骤**。

```bash
cd /c/Users/nuansediao/chaiche || exit 1
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
LOG=workbuddy-tasks/20261027-review-integration/logs
echo "池文件数:   $(ls cache/2026-10-27/*.json 2>/dev/null | wc -l)   # 期望 75"
echo "走廊配置数: $(ls corridors/*.json 2>/dev/null | wc -l)   # 期望 75"
echo "warm [缓存] 条数: $(grep -c '\[缓存\]' "$LOG/warm.log" || true)   # 期望 75"
echo "warm 未覆盖次数:  $(grep -c 'GTFS 日历未覆盖' "$LOG/warm.log" || true)   # 期望 0"
echo "warm_exit 行:"; grep -n 'warm_exit' "$LOG/warm.log" || echo "（缺 warm_exit 行 → 证据不足）"
$PY - <<'EOF' 2>&1 | tee "$LOG/recheck_warm.log"
import json, glob, os, re
day = '2026-10-27'
fs = sorted(glob.glob('cache/%s/*.json' % day))
cor_keys = {os.path.basename(p)[:-5] for p in glob.glob('corridors/*.json')}
pool_keys = {os.path.basename(p)[:-5] for p in fs}
bad_date, bad_src, bad_net, bad_json, empty_stops, bad_corr = [], [], [], [], [], []
for f in fs:
    try:
        j = json.load(open(f, encoding='utf-8'))
    except Exception as e:
        bad_json.append((f, str(e))); continue
    if str(j.get('date')) != day:                 bad_date.append((f, j.get('date')))
    if j.get('source') != 'gtfs':                 bad_src.append((f, j.get('source')))
    if j.get('net_calls') != 0:                   bad_net.append((f, j.get('net_calls')))
    if not (j.get('stops') or {}):                empty_stops.append(f)
    if j.get('corridor') != os.path.basename(f)[:-5]: bad_corr.append((f, j.get('corridor')))
print('=== 池复验（共 %d 个）===' % len(fs))
print('JSON 解析失败: %d %s' % (len(bad_json), bad_json[:3]))
print('date != %s :  %d %s' % (day, len(bad_date), bad_date[:3]))
print('source != gtfs: %d %s' % (len(bad_src), bad_src[:3]))
print('net_calls != 0: %d %s' % (len(bad_net), bad_net[:3]))
print('stops 为空:     %d %s' % (len(empty_stops), empty_stops[:3]))
print('corridor 字段与文件名不一致: %d %s' % (len(bad_corr), bad_corr[:3]))
print('缺池（走廊有配置但当日无池）:', sorted(cor_keys - pool_keys))
print('多余池（无对应走廊配置）:', sorted(pool_keys - cor_keys))
print('池条目合计（车次×走廊）: %d' % sum(len(json.load(open(f, encoding='utf-8')).get('stops') or {}) for f in fs))
print('总字节: %d' % sum(os.path.getsize(f) for f in fs))
EOF
```

  - **通过判据（全部满足）**：池文件 **75**、走廊配置 **75**、缺池/多余池均为**空**、`warm.log` 的 `[缓存]` **75** 条、
    无「GTFS 日历未覆盖」、有 `warm_exit=0`、且上面脚本六项异常计数**全为 0**、`stops` 合计与总字节均大于 0。
  - 通过 → 把复验结果（六项计数、池条目合计、总字节）写进 `checkpoint.md` 的 P02 记录，**直接进入步骤 5**。
    参考值（2026-10-28 规划期只读试跑，可作对照）：池文件 75、走廊配置 75、`[缓存]` 75、未覆盖 0、
    六项异常计数全 0、缺池/多余池均为空、**池条目合计 17,730**、**总字节 17,992,105**。
  - 不通过 → **暂停**：列出具体缺项与文件清单，写进 `checkpoint.md`，**等用户批准后才可重跑 `warm`**。
    **不得**手工补池、不得改池 JSON、不得删除现有池。

  **5）门禁 B（v7 修订）：18 趟当日开行车必须全部命中，且 3 趟排除车必须有「不开行」的 GTFS 证据**

  把下面整段**原样复制**到 Git Bash（heredoc 的 `EOF` 必须顶格）：

```bash
cd /c/Users/nuansediao/chaiche || exit 1
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
LOG=workbuddy-tasks/20261027-review-integration/logs
LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
$PY - "$LIST" <<'EOF' 2>&1 | tee "$LOG/precheck18.log"
import csv, io, sys, json, glob, os, zipfile
codes = sys.argv[1].split()
EXCL = ['D2701', 'D2703', 'D903']          # 2026-10-27 当日不开行，已排除（见 §2.2）
day = '2026-10-27'
ymd = day.replace('-', '')

# 1) 18 趟在当日池里的命中情况
present = {}
for f in glob.glob('cache/%s/*.json' % day):
    k = os.path.basename(f)[:-5]
    try:
        p = json.load(open(f, encoding='utf-8'))
    except Exception:
        continue
    for c in (p.get('stops') or {}):
        present.setdefault(c, []).append(k)
miss = [c for c in codes if c not in present]
print('目标车 %d 趟，命中 %d 趟，缺失 %d 趟' % (len(codes), len(codes) - len(miss), len(miss)))
print('缺失：', miss)
for c in codes:
    if c in present:
        print('  %-7s 出现在 %d 条走廊：%s' % (c, len(present[c]), ','.join(present[c][:6])))

# 2) 3 趟排除车：池内必须 0 命中，且 GTFS 日历确认当日不开行
zf = zipfile.ZipFile('data/gtfs/output_gtfs.zip')
def rows(fn):
    with zf.open(fn) as fp:
        yield from csv.DictReader(io.TextIOWrapper(fp, encoding='utf-8-sig', newline=''))
day_svc = {r['service_id'] for r in rows('calendar_dates.txt') if r['date'] == ymd}
trips = {}
for r in rows('trips.txt'):
    nm = (r.get('trip_short_name') or '').strip()
    if nm in EXCL:
        trips.setdefault(nm, []).append((r['trip_id'], r['service_id']))
print('=== 排除车核对（当日 service 数 %d）===' % len(day_svc))
bad = []
for c in EXCL:
    inpool = len(present.get(c, []))
    lst = trips.get(c, [])
    running = sum(1 for _, s in lst if s in day_svc)
    ok = (inpool == 0 and len(lst) > 0 and running == 0)
    if not ok:
        bad.append(c)
    print('%s 池内命中 %d 条走廊；GTFS trip %d 条，当日开行 %d 条 → %s'
          % (c, inpool, len(lst), running, '当日不开行 ✅' if ok else '异常 ✗'))
print('=== 门禁 B 结论：%s ===' % ('PASS' if (not miss and not bad) else 'FAIL'))
sys.exit(0 if (not miss and not bad) else 1)
EOF
echo "gate_B_exit=$?"
```

  - **通过判据（三条全满足，脚本退出码 0）**
    1. `目标车 18 趟，命中 18 趟，缺失 0 趟`、`缺失： []`；
    2. 排除车核对三行均为「池内命中 **0** 条走廊；GTFS trip **1** 条，当日开行 **0** 条 → 当日不开行 ✅」；
    3. 末行 `=== 门禁 B 结论：PASS ===`，`gate_B_exit=0`。
  - **判据 2 的作用（v7 新增）**：既证明「这 3 趟确实当日无车」（用 `calendar_dates.txt` 的原始数据自证），
    又证明「池里没有它们不是建池失败」——两者同时成立才排除「数据丢失/建池失败」的误判。
  - **18 趟任一缺失 → 立即停止 P02**，报告缺失车次。理由：`analyze` 对缺失车次会调 `net.train_stops` 联网取经停
    （`chaiche.py:2219-2226`，`cached_target` 为空即联网），违反本阶段的离线要求。
    **不得**用「就联网取一条」的方式绕过，也不得为了凑数去改池。
  - **排除车出现异常（池内有命中 / GTFS 里查不到 trip / 当日显示开行）→ 立即停止**：
    说明 21→18 的前提变了（数据或日历与你批准的口径不一致），必须停下来报告新证据，
    **不得**自行改回 21 趟、也不得自行剔除更多车次。
  - `precheck21.log`（上一轮 21 趟口径）**保留不删**，作为「21→18」的历史证据；本轮日志写入 `precheck18.log`。
  - 用户若事后授权联网，属于新的决定，需在会话中单独确认后再执行。

  **6）analyze：18 趟当日开行车，写归档到 `archive/20261027/`（只这 18 趟，不得多、不得少）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  LOG=workbuddy-tasks/20261027-review-integration/logs
  TMP=workbuddy-tasks/20261027-review-integration/tmp
  LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
  for t in $LIST; do
    $PY chaiche.py analyze "$t" --date 2026-10-27 --quiet --out "$TMP/r_$t.md" >> "$LOG/analyze.log" 2>&1
    echo "$t exit=$?" >> "$LOG/analyze.exit"
  done
  ```

  检查（整段原样复制，`EOF` 顶格）：

```bash
cd /c/Users/nuansediao/chaiche || exit 1
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
LOG=workbuddy-tasks/20261027-review-integration/logs
echo "成功趟数: $(grep -c 'exit=0' "$LOG/analyze.exit" || true)   # 期望 18"
echo "归档文件: $(ls archive/20261027/*.json 2>/dev/null | wc -l)   # 期望 18"
echo "降级次数: $(grep -c '\[降级\]' "$LOG/analyze.log" || true)   # 期望 0"
echo "限流次数: $(grep -c '\[限流\]' "$LOG/analyze.log" || true)   # 期望 0"
echo "--- 池方向告警（记录，不算失败）---"
grep -n '\[警告\]' "$LOG/analyze.log" || echo "（无告警）"
$PY - <<'EOF'
import json, glob
for f in sorted(glob.glob('archive/20261027/*.json')):
    j = json.load(open(f, encoding='utf-8'))
    miss = [k for k in ('taken', 'taken_weak', 'coverage', 'route') if k not in j]
    if miss:
        print(f, '缺字段', miss)
print('字段检查完成')
EOF
```

  - `[限流]` 或 `[降级]` 出现任意一次 → **停止**，保留日志报告（`[降级]` 说明用了旧快照，归档日期与数据不符）。
  - 任一趟 `exit` 非 0 → 该车标 `FAILED`；重试上限 2 次；仍失败则停止本阶段（不继续 build）。
  - **`archive/20261027/` 不得出现 `D2701.json` / `D2703.json` / `D903.json`**（这三趟当日不开行；
    一旦出现说明 `LIST` 被误改成 21 趟口径 → 立即停止并报告，不得保留其归档）。
  - 归档数量必须是 **18**（多一个少一个都停）；`analyze.exit` 正常为 18 行，若因重试多于 18 行，
    以「18 趟每趟至少一次 `exit=0`」为准，并在 `checkpoint.md` 写明重试过的车次。
  - 预计 3–8 分钟。

  **7）备份 `site/data/`（覆盖前的安全网；没有验证通过不许进入步骤 8）**

  **7a. 创建备份（仅当备份目录不存在时；已存在则绝不新建、绝不覆盖）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  BK=.backup/site-data-before-20261027
  MAN=.backup/site-data-before-20261027.sha256
  META=.backup/site-data-before-20261027.meta
  if [ -d "$BK" ] && [ -n "$(ls -A "$BK" 2>/dev/null)" ]; then
    echo "备份已存在（$(ls "$BK"/*.js 2>/dev/null | wc -l) 个 js）→ 不新建、不覆盖，转到 7b 校验"
  else
    mkdir -p "$BK"
    cp -a site/data/. "$BK"/
    ( cd site/data && sha256sum *.js | sort ) > "$MAN"
    {
      echo "created_at=$(date '+%Y-%m-%d %H:%M:%S')"
      echo "files=$(ls "$BK"/*.js | wc -l)"
      echo "total_bytes=$(cat "$BK"/*.js | wc -c)"
      echo "manifest_sha256=$(sha256sum "$MAN" | cut -d' ' -f1)"
    } > "$META"
    echo "已创建备份 + 校验清单 + 元数据"
  fi
  cat "$META" 2>/dev/null || echo "（无 meta，说明是旧备份目录）"
  ```

  > **创建时**才允许比较「备份 vs 当前 `site/data`」；一旦 `site/data` 被 build 覆盖，就**永久停止**这种比较。
  > 判定备份是否有效**只看三样东西**：备份目录本身、`$MAN` 校验清单、`sha256sum -c` 的结果。
  > **禁止**用「当前 `site/data` 的总字节 / 文件数」去判断旧备份是否有效——那时它们已经是新数据了。
  > **禁止**在 `site/data` 已被覆盖后重建或覆盖旧备份（那会毁掉唯一的原样副本）。

  **7b. 校验备份（任何时刻都可重复执行，不依赖当前 `site/data` 的内容）**

  ```bash
  cd /c/Users/nuansediao/chaiche/.backup/site-data-before-20261027 || exit 1
  sha256sum -c ../site-data-before-20261027.sha256 > /tmp/bk_check.txt 2>&1
  echo "校验失败条数: $(grep -c 'FAILED' /tmp/bk_check.txt || true)   # 期望 0"
  echo "OK 条数: $(grep -c ': OK$' /tmp/bk_check.txt || true)   # 期望 77"
  echo "备份目录文件数: $(ls *.js | wc -l)   # 期望 77"
  echo "备份总字节: $(cat *.js | wc -c)"
  echo "meta 记录的字节数: $(grep '^total_bytes=' ../site-data-before-20261027.meta 2>/dev/null | cut -d= -f2)"
  tail -3 /tmp/bk_check.txt
  ```

  判定（三项，全部只看备份侧证据）：
  1. `sha256sum -c` 的 `FAILED` 条数为 **0**，`OK` 条数为 **77**；
  2. 备份目录内 `*.js` 数量与 `$MAN` 的行数一致（**不与当前 `site/data` 比较**）；
  3. `备份总字节` 与 `meta` 里的 `total_bytes` 一致（**不与当前 `site/data` 比较**）。

  三项全过 → 备份有效，继续步骤 8。
  任一项不过 → **停止，不要覆盖 `site/data/`**：
  - 若 `site/data` **尚未被覆盖**（`builtAt` 仍是旧日期）→ 可按 7a 重新创建一次备份（此时属于「创建阶段」，允许）；
  - 若 `site/data` **已被覆盖** → **绝对禁止**重建备份，**只能**停止并报告「备份不可用，原样副本已无法恢复」，
    由用户决定是否接受「重跑旧日期 build」的降级方案。

  - **红线**：不得修改备份内容；**未经用户批准不得删除 `.backup/`**；备份目录已被 `.gitignore` 排除，不得提交。
  - **红线**：不得修改备份内容；**未经用户批准不得删除 `.backup/`**；备份目录已被 `.gitignore` 排除，不得提交。

  **8）build_site：编译网页数据包（日期必须显式传 2026-10-27；此时才真正覆盖 `site/data/`）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  LOG=workbuddy-tasks/20261027-review-integration/logs
  $PY build_site.py 2026-10-27 > "$LOG/build_site.log" 2>&1
  echo "build_site_exit=$?"
  tail -3 "$LOG/build_site.log"
  echo "池输出行数: $(grep -c 'pool ' "$LOG/build_site.log" || true)   # 期望 75"
  echo "跳过条数:   $(grep -c '跳过 ' "$LOG/build_site.log" || true)   # 期望 0"
  grep -n '跳过 ' "$LOG/build_site.log" || echo "（无跳过）"
  echo "js 文件数: $(ls site/data/*.js | wc -l)   # 期望 77"
  grep -o '"builtAt":"[0-9-]*"' site/data/rail.js | head -1   # 期望 "builtAt":"2026-10-27"
  ```

  - 出现「跳过 xxx：没有 2026-10-27 的快照」→ 说明 warm 漏了走廊；**回步骤 4 补建后重跑本步**，不得手工造池。

  **9）build_rank：重算待避榜（必须在上一步之后）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  NODE=~/.workbuddy/binaries/node/versions/22.22.2-6/node
  LOG=workbuddy-tasks/20261027-review-integration/logs
  $NODE build_rank.js > "$LOG/build_rank.log" 2>&1
  echo "build_rank_exit=$?"
  grep -E '跑完|原始被踩记录|站 .* →' "$LOG/build_rank.log" || echo "（无统计行，需排查）"
  grep -o '"builtAt":"[0-9-]*"' site/data/rank.js | head -1   # 期望 "builtAt":"2026-10-27"
  ```

  - 记录日志里的三项数字（`runs` / `pairs` / `raw`），**P03 会引用**。
  - 若 `rank.js` 的 `builtAt` 不是 2026-10-27 → 说明读到的 `rail.js` 是旧的，停止排查。

  **10）verify_corridor：75 条走廊全量验收（约 5 分钟）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  LOG=workbuddy-tasks/20261027-review-integration/logs
  $PY verify_corridor.py --all --date 2026-10-27 > "$LOG/verify_corridor.log" 2>&1
  echo "verify_corridor_exit=$?"
  tail -3 "$LOG/verify_corridor.log"
  echo "PASS: $(grep -c '→ PASS' "$LOG/verify_corridor.log" || true)   # 期望 75"
  echo "FAIL: $(grep -c '→ FAIL' "$LOG/verify_corridor.log" || true)   # 期望 0"
  ```

  期望末行：`全部 75 条走廊，0 条有失败项`，退出码 0。

  **11）verify_site：18 趟 Python ↔ 网页逐条对账（只传 18 趟，不含 3 趟排除车）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  NODE=~/.workbuddy/binaries/node/versions/22.22.2-6/node
  LOG=workbuddy-tasks/20261027-review-integration/logs
  LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
  $NODE verify_site.js $LIST > "$LOG/verify_site.log" 2>&1
  echo "verify_site_exit=$?"
  echo "✅: $(grep -c '✅' "$LOG/verify_site.log" || true)   # 期望 72（18 趟 × 4 项）"
  echo "❌: $(grep -c '❌' "$LOG/verify_site.log" || true)   # 期望 0"
  echo "⚠️: $(grep -c '⚠️' "$LOG/verify_site.log" || true)   # 期望 0"
  echo "跳过对账: $(grep -c '无同日期归档，跳过对账' "$LOG/verify_site.log" || true)   # 期望 0"
  tail -3 "$LOG/verify_site.log"
  ```

  - 末行应为 `全部通过`，退出码 0。
  - **`无同日期归档，跳过对账` > 0** = 该车归档没生成成功 → 回步骤 6 补齐后重跑。
  - `❌` 或 `⚠️` > 0 → **据实记录明细**（`仅JS` / `仅PY` 的具体 `站/车次`），**不得**改脚本或删车次来消除。

  **12）确认旧数据未被改动**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  LOG=workbuddy-tasks/20261027-review-integration/logs
  {
    echo "cache-1026=$(ls cache/2026-10-26/*.json 2>/dev/null | wc -l)"
    echo "archive-1026=$(ls archive/20261026/*.json 2>/dev/null | wc -l)"
    find cache/2026-10-26 archive/20261026 -type f -printf "%T@ %p\n" 2>/dev/null | sort -rn | head -1
  } | tee "$LOG/_after.txt"
  diff "$LOG/_baseline.txt" "$LOG/_after.txt" > /dev/null && echo "旧数据未变" || echo "旧数据有变化 → 停止排查"
  ```

  期望输出「旧数据未变」。

- **完成标准**（全部满足才算 PASS）
  1. 步骤 2 的三项离线条件全部成立；
  2. **`cache/2026-10-27` 的 75 个池经步骤 4b 复验通过**（文件数 75、缺池/多余池为空、`date` 全为 `2026-10-27`、
     `source='gtfs'`、`net_calls=0`、`stops` 非空、`warm.log` 有 75 条 `[缓存]` 且无「GTFS 日历未覆盖」）；
     **本轮未重跑 `warm`**；
  3. **18 趟全部命中**（`缺失 0 趟`），且 **`D2701`/`D2703`/`D903` 池内命中 0 条走廊 + GTFS 日历确认当日开行 0 条**
     （门禁 B 结论 `PASS`、退出码 0）；`analyze.exit` 有 **18** 个 `exit=0`；
  4. `archive/20261027/*.json` = **18**，每个都含 `taken`/`taken_weak`/`coverage`/`route`，
     **且不含 `D2701.json`/`D2703.json`/`D903.json`**；
  5. **备份有效**：`.backup/site-data-before-20261027/` 有 77 个 js，`sha256sum -c` 的 `OK`=77 / `FAILED`=0，
     且备份总字节与 `.meta` 的 `total_bytes` 一致（**不与覆盖后的 `site/data` 比较**）；
  6. `site/data/*.js` = 77，`rail.js` 与 `rank.js` 的 `builtAt` 均为 `2026-10-27`；
  7. `verify_corridor.log` 末行「全部 75 条走廊，0 条有失败项」，退出码 0；
  8. `verify_site.log`：`❌` 0、`✅` **72**（18 趟 × 4 项）、`跳过对账` 0，末行「全部通过」，退出码 0；
  9. `analyze.log` 无 `[限流]`、无 `[降级]`；
  10. `diff` 证明 `cache/2026-10-26` 与 `archive/20261026` 未被改动；
  11. **报告里必须写明**：verify_site 存在已知漏检（缺归档静默跳过、待定项仅警告、不比 `taken`/等级/通过时刻），
      因此「全绿」**不等于** Python/JS 判定差异已被完整验证。此句不得省略。

- **失败处理**
  - 门禁 A 不成立 → 停止，不改任何文件。
  - 步骤 4b 复验不通过（池缺失/损坏/日期不符/非离线/`warm.log` 不完整）→ **暂停并报告**，
    列出具体缺项；**不得自行重跑 `warm`**，重建须用户批准。
  - `warm` 出现联网降级 / 非离线来源 → 停止，保留日志。
  - 当日池不足 75 / **18 趟中有缺失** / 3 趟排除车出现异常 → **停止并报告，不得转为联网抓取**。
  - 备份校验失败 → 停止，**不要覆盖 `site/data/`**（此时原文件仍完好）。
  - `build_site` 有「跳过」→ 回步骤 4 补建缺失走廊，重跑 8/9。重跑前不必重做备份（原文件已被覆盖，备份仍是覆盖前那份）。
  - `verify_corridor` 有 FAIL → 记录走廊名与失败项，**不改脚本、不降门槛**，继续跑完步骤 11，把清单写进 report。
  - `verify_site` 有 ❌ → 抓出具体 `站/车次` 差异写进 report，**不得改脚本来消除**。
  - 任何步骤重试上限 **2 次**；两次仍失败即停止，保留现场。

- **恢复方法**（结合文件、日志、验证结果三者判断，不看单一指标）

  | 判断对象 | 证据组合（必须同时看） |
  | --- | --- |
  | warm 是否完成（**已完成为既定事实，只复验不重建**） | `cache/2026-10-27` 有 75 个 json **且** `warm.log` 有 75 条 `[缓存]` **且** 无「GTFS 日历未覆盖」 **且** 六项离线自证全 0（`date`/`source`/`net_calls`/`stops`/`corridor`/JSON 解析）**且** 池条目合计 > 0 |
  | 备份是否可用 | 只看备份侧三件证据：备份目录 77 个 js **且** `sha256sum -c` 为 77 OK / 0 FAILED **且** 备份总字节等于 `.meta` 的 `total_bytes`。**绝不用当前 `site/data` 判断**。不可用时：若 `site/data` 尚未覆盖 → 允许按 7a 重建一次；**若已覆盖 → 禁止重建，停止报告** |
  | analyze 是否完成 | `archive/20261027` **18** 个 json **且** `analyze.exit` 有 **18** 个 `exit=0` **且** 归档字段检查通过 **且** 无 `D2701/D2703/D903.json` **且** `analyze.log` 无 `[限流]`/`[降级]` |
  | build 是否完成 | `site/data/*.js` = 77 **且** `rail.js`/`rank.js` 的 `builtAt` 均为 2026-10-27 **且** `build_site.log` 无「跳过」 |
  | 验收是否完成 | 两份 log 的末行与计数（PASS/FAIL、✅/❌/⚠️、跳过对账）都要看，不能只看 `exit=0` |

  - 若 `site/data/` 已被覆盖但 `builtAt` 仍是旧日期 → 从步骤 8 重跑（备份已在，不用重做）。
  - 若备份目录不存在但 `site/data/` 已被覆盖 → **停止**：原文件已不可字节级还原，报告后由用户决定（可退回「重跑旧日期 build」的方案，但那不是真实备份）。

- **风险**
  - **`site/data/*.js` 被覆盖**（77 个文件）：本阶段唯一会破坏「昨天可用页面」的动作。
    **已由步骤 7 的字节级备份 + sha256 校验兜住**；回滚优先用真实备份（见 §9.2），而不是重新构建。
  - 备份目录 `.backup/` 约 4.3 MB，占用可接受；**未经用户批准不得删除**。
  - `build` / `rank` / `verify` 属计算密集，机器负载高；本轮 `warm` 已完成（实测 22 秒，不重跑），
    剩余步骤预计 15–30 分钟。
  - 若 `verify_corridor` 变红，可能是 10-27 的图定时刻本身有变化，**不代表代码坏了**；据实记录，不得改判。
  - 离线条件若在运行中失效（例如 GTFS 包被误删），相关命令可能转向联网 → 已用门禁 A/B 与离线自证三层拦截。

---

### P03 修正过期文档（数字必须有来源）

- **目标**：把四个文档里已被证伪的数字与说法改成 2026-10-27 的实测值，并明确区分「当前事实」与「已决定但未实施」。

- **修改范围（只这四个文件）**
  - `C:\Users\nuansediao\chaiche\PROJECT.md`
  - `C:\Users\nuansediao\chaiche\RUNBOOK_add_corridor.md`
  - `C:\Users\nuansediao\chaiche\HANDOFF_PROMPT.md`
  - `C:\Users\nuansediao\chaiche\README.md`
  - **不改**：`requirements.md`、`project-context.md`、`HANDOFF_session_2026-10-26.md`、任何 `.py` / `.js` / 走廊配置。

- **详细步骤**

  **1）先建「数字口径表」，再动文档**

  用只读命令把能给出来源的数字取全，写成一张表，**存进 `checkpoint.md` 的「P03 阶段记录」小节**。
  **唯一存放位置就是 `checkpoint.md`**：不要新建 `logs/facts-*.md` 或任何其它临时 Markdown 文件
  （`logs/*.md` 不在 `.gitignore` 的 `*.log` 规则内，会变成未跟踪文件，污染 P04 的工作区）。
  **此时 `report.md` 还不存在，不要把「report.md 里必须有这张表」当作 P03 的验收条件**——
  报告由 P04 步骤 4 统一汇总生成。
  下面整段**原样复制**到 Git Bash（`EOF` 顶格）：

```bash
cd /c/Users/nuansediao/chaiche
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
echo "走廊数: $(ls corridors/*.json | wc -l)"
echo "网页包: $(ls site/data/*.js | wc -l) 个；rail.js: $(du -k site/data/rail.js | cut -f1) KB"
grep -o '"corridors":[0-9]*\|"runs":[0-9]*\|"pairs":[0-9]*\|"raw":[0-9]*' site/data/rank.js
$PY - <<'EOF'
import json, glob, re
# 池条目合计：cache/<日期>/*.json 里 stops 的键数之和
tot = sum(len(json.load(open(f, encoding='utf-8')).get('stops') or {})
          for f in glob.glob('cache/2026-10-27/*.json'))
print('池条目合计:', tot)
# 站表条目/去重：rail.js 里各走廊 stations 的合计与去重
s = open('site/data/rail.js', encoding='utf-8').read()
d = json.loads(re.search(r'window\.RAIL_DATA = (\{.*\})', s, re.S).group(1))
cs = d['corridors']
print('站表条目 %d / 去重站名 %d'
      % (sum(len(v.get('stations') or []) for v in cs.values()),
         len({x['name'] for v in cs.values() for x in (v.get('stations') or [])})))
print('stLines 站名映射 %d / 官方线路 %d' % (len(d['stLines']), d['lines']['count']))
print('builtAt', d['builtAt'], 'buildId', d['buildId'])
EOF
```

  > 上述写法已在 2026-10-27 用 10-26 数据空跑验证通过（池条目合计 18,183；站表 1,399 / 1,229；
  > rank.js 抽取 `"corridors":75 "runs":18120 "pairs":5481 "raw":8047`）。执行时用同样命令取 10-27 的值。

  口径表格式（**每个数字三列必填**）：

  | 数字 | 旧值（出处） | 2026-10-27 实测值 | 来源（命令/日志/文件） | 本轮是否重算 |
  | --- | --- | --- | --- | --- |
  | 走廊数 | 38（`PROJECT.md:89`） | 待填 | `ls corridors/*.json \| wc -l` | 是 |
  | 池条目合计 | 7,175（`PROJECT.md:95`） | 待填 | `cache/2026-10-27` 求和 | 是 |
  | 网页包 / rail.js 体积 | 2793 KB（`README.md:646`） | 待填 | `du -k` | 是 |
  | 榜单扫描 / 车×站 | 18,120 / 5,481 | 待填 | `build_rank.log` 与 `rank.js` | 是 |
  | 缺口率 | 33.2%（7,175/2,384） | **不重算** | 见下方规则 | **否** |
  | 验收基线 | 38 条 / 0 失败 | 75 条 / 0 失败 | `verify_corridor.log` | 是 |

  **缺口率的处理规则（硬性，不得违反）**：
  仓库里没有「全网缺口率」的可复用命令（`plan_route` 逐车重读 75 个池，全量 8 千趟不可行）。
  因此**不得凭空写一个数字**。做法二选一，且必须显式标注：
  - 写法 A（推荐）：`缺口率 16.7%（8,103 趟去重 / 1,352 趟有缺口，**2026-10-26 口径**，来源 project-context §1；本轮数据刷新后未重算）`
  - 写法 B：删掉具体百分比，只写「补线后缺口率下降，重算方法见 `PROJECT.md` 附注」。
  **禁止**把 16.7% 直接搬到「2026-10-27」的语境下，也禁止用 10-27 的池条目数去除以 10-26 的缺口数。

  **2）`PROJECT.md`（改动最集中）**

  | 位置 | 现状 | 改成 |
  | --- | --- | --- |
  | `:89` | 已收录走廊 **38 条**（33 条高铁 + 5 条普速） | 75 条（按实测重填分类；分类口径保持原文写法） |
  | `:95` | 7,175 趟 / 2,384 趟（**33.2%**） | 池条目实测值 + 缺口率按上面规则 A/B 处理 |
  | `:109` | 「三重校验（**缺一不可**，代码里顺序执行）」 | 改成「三重校验为主，另有三种带标记的豁免分支」，并列出：①单长停站强制定位（`chaiche.py:1418-1424`，允许通过时刻偏离窗口 ≤ `FORCED_TOL=15` 分）；②无 Δ 翻转时仍走「通过时刻落在窗口内」分支（同函数 `1400-1407` 候选池不过滤区间）；③上述分支中停站 < 5 分的记 C 级但进入确认列表（`1453-1461`）。**只描述事实，不改代码** |
  | `:208-213` | 「终到站不算待避窗口」，举例「T56 到北京丰台 arr=623、dep=693，停 70 分被 10 趟踩」 | **举例前提是错的**：T56 经停为 `安阳 … 北京丰台 10:23→11:33 → 天津 12:58`，北京丰台是**本走廊末站**，不是 T56 的终到站。改为：规则本身保留（真终到站的 `dep` 可能是无意义值），但把例子换成真终到站的实例（如 `lanxin/D8809 乌鲁木齐 停 14 分`），并新增一段「走廊末站 ≠ 真终到站」的说明，注明 **Q1 决策已确认、代码尚未实施**，指向 `workbuddy-tasks/20261027-review-integration/requirements.md` §3.1 |
  | `:231` | 误差 ±2 分（个别走廊 9 分） | 保留，但补一句口径：「为 32 条走廊时期的抽样估计，样本范围与真值来源未系统化（见 T9/T3 未完成事项）」 |
  | `:238` | 「33.2%…补一条线约降 0.9%」 | 按新数字重算，或改为不写死斜率 |
  | `:241` | 假踩点 4.3%（208 个踩点里 9 个） | 标注「32 条走廊时期样本」；**不重算**（需 T3/T9 能力） |

  **3）`RUNBOOK_add_corridor.md`**

  - `:83` 基线「38 条走廊 / 7175 趟 / 2384 趟（33.2%）」→ 改成 2026-10-27 实测（走廊数、池条目、缺口率按规则 A/B）。
  - `:102` 「38 条现有走廊跑 --all 全部 PASS」→ 75 条。
  - `:653` 表格「verify_corridor.py --all | 38 条走廊，0 条有失败项」→ 75 条，并注明「以 `verify_corridor.log` 末行为准」。
  - `§8` 缺口榜：**不动数据**（无重算工具），只在表头加一行「本表为 2026-10-26 口径，所列线路多已补完；补线前请以实测缺口为准」。
  - 补一句工具说明：`verify_corridor.py --all` 的镜像抽样目前**只覆盖单方向**（`verify_corridor.py:376` 把反向车剔除），属已知缺陷（未来 T3）。

  **4）`HANDOFF_PROMPT.md`**

  - `:48`、`:79`、`:101` 的任务行「济郑高速线」→ 济郑已于 2026-10-26 建成（`corridors/jizheng_hs.json`，济南西→郑州东 13 站）。
    改为**不指定具体线路**的中性表述：`本次补线任务：先按 RUNBOOK §8 的实测缺口榜挑一条（至少 5 站、纯动车线优先），再动手`。
    这能彻底止住「交接词指向已完成任务」这个已出现三次的浪费。
  - `:79` 自检基线「38 条走廊全 PASS」→ 75 条。

  **5）`README.md`**

  - `:646` 「三十二条线全量打包是 2793 KB」→ 实测值（`du -k site/data/rail.js` + 75 个池合计），或删掉具体数字只写「按当前 75 条线实测」。
  - `:117` 「实测三十二条线（写作当时，2026-10-26 已增至 74 条：…）」+ 32 条时代的分布表 → 在表格标题上显式标注「表为 32 条走廊时期的统计，未按 75 条重算」，并修正「74 条」这个与 75 条冲突的数字。
  - `:68` 起的「三重校验」章节 → 与 `PROJECT.md:109` 同步，补上三种豁免分支的说明。
  - 与 `app.js` 口径对齐：页面说明（`site/app.js:72`）只写「三重校验」没写「缺一不可」，**本轮不改前端**；在 README 里注明「页面文案与判定分支的完全对齐属 T7 范畴」。

  **6）改完后的一致性自检**

  ```bash
  cd /c/Users/nuansediao/chaiche
  echo "--- 旧数字残留（应为空或仅历史段落）---"
  grep -n "38 条\|33\.2\|7175\|7,175\|2384\|2,384" PROJECT.md RUNBOOK_add_corridor.md HANDOFF_PROMPT.md README.md
  echo "--- 已完成任务残留（应为空）---"
  grep -n "本次补：济郑\|本次补「济郑" HANDOFF_PROMPT.md
  echo "--- 缺一不可 残留 ---"
  grep -n "缺一不可" PROJECT.md README.md
  echo "--- 是否误报「已修复」---"
  grep -n "已修复.*末站\|已统一.*终到站\|已对齐.*终到站" PROJECT.md README.md RUNBOOK_add_corridor.md
  ```

  判定：前两条必须无输出；第三条允许出现在「历史记录/已放弃」语境，但**不得**出现在判定口径描述里；
  第四条**必须无输出**——本轮没改代码，任何「已修复」的措辞都是虚假陈述。

- **完成标准**
  1. 四个文档全部完成上表改动，且每个新数字都记在**`checkpoint.md` 的「P03 阶段记录」小节**里，
     含「值 / 来源 / 是否重算」三列（这是唯一存放位置，**不得新建任何临时 Markdown**）；
  2. 一致性自检的前两条 grep 无输出，第四条 grep 无输出；
  3. `git diff --stat` 显示改动**仅限这四个 `.md`**（`git status` 里不得出现 `.py` / `.js` / `corridors/`）；
  4. 文档里凡涉及「Q1 决策」处，都写明「决策已确认、代码未实施」。

- **失败处理**
  - 某数字找不到可靠来源 → 按规则 A 标注基准日与出处，或改成不写数字；**不许猜**。
  - 改错文件（例如误改 `project-context.md`）→ **停止**，输出该文件的 `git diff -- <文件>` 摘要与文件清单，
    **等用户确认**后再决定是否还原。**禁止自行执行 `git checkout --` / `git restore`**（可能覆盖用户自己的改动）。
  - 发现文档与代码存在新的矛盾（超出本轮清单）→ **只记录进阶段记录，不改**。

- **恢复方法**（不要只看「文件被改过」就认为完成；按证据组合判断）
  - 用 `git diff --stat -- PROJECT.md RUNBOOK_add_corridor.md HANDOFF_PROMPT.md README.md` 看哪几个文件已改、改动量级是否符合预期；
  - 逐条对照上面的改动表，**每个文件的每个锚点**都要确认：
    `grep -n "75 条" PROJECT.md`、`grep -n "37\|74 条" README.md`、`grep -n "跳转\|济郑" HANDOFF_PROMPT.md` 等；
  - 跑第 6 步的四条自检，**必须看到「无输出 / 仅历史段落」的预期结果**才算完成；
  - 若某文件已改但自检不过（例如残留旧数字）→ 只补该文件，**不要 `git checkout` 全部重来**；
  - 若某文件根本没出现在 `git diff` 里 → 该文件未改，按表补；
  - 中断后**不要重新执行 P02**：P03 只依赖 P02 的数字与日志，若 `logs/` 里的 `build_rank.log`、`verify_*.log` 仍在，
    说明 P02 已做过，直接续 P03。

- **风险**
  - 中低。纯文本改动，可 `git checkout` 精确回滚。
  - 最大风险是「把已决定未实施的事写成已实施」→ 已用第 6 步第四条 grep 兜底。
  - 次要风险：数字改了但正文别处仍在引用旧值（如「补一条线降 0.9%」这类派生表述）→ 用第 6 步第一条 grep 全量扫。

---

### P04 收尾验证

- **目标**：确认 P01–P03 的产物自洽、无残留、无越界改动；**先验证、再写报告、再更新断点、再核对提交范围，最后才提交**，保证提交后工作区干净。

- **修改范围**
  - 新增：`workbuddy-tasks/20261027-review-integration/report.md`
  - 更新：`workbuddy-tasks/20261027-review-integration/checkpoint.md`
  - 允许：删除 `workbuddy-tasks/20261027-review-integration/tmp/` 下的 `r_*.md`（**仅此目录、仅此模式**）
  - **提交（共 27 个路径）**：
    1. P03 的四个文档：`PROJECT.md`、`RUNBOOK_add_corridor.md`、`HANDOFF_PROMPT.md`、`README.md`
    2. 本任务目录 4 个：`checkpoint.md`、`report.md`、`plan.md`、`scheduled_task_prompt.md`
    3. **P02 当日归档 18 个**：`archive/20261027/<18 趟当日开行车>.json`（`archive/` 不在 `.gitignore`，必须显式提交）
    4. **`.gitignore`（根目录 1 个）**：新增 `/workbuddy-tasks/*/logs/` 的 v7 修复，
       **已获用户授权随本次提交**（E 类白名单）
    > 路径数按公式 `4 + 4 + 18 + 1 = 27`。
    > **可变的只有第 1、2 项**：若 P03 实际只改了 3 个文档、或任务目录实际只有 3 个文件发生变化，
    > 按实际数量提交，并在 `report.md` 写明「为什么不是 27」。
    > **不可变的是第 3、4 项**：**18 个归档缺一即停**（也不得出现 `D2701/D2703/D903`），
    > **`.gitignore` 必须在暂存清单内**。**若归档或 `.gitignore` 缺失，一律不得以「实际数量较少」为由提交**，
    > 必须**立即停止**并报告缺失项。
  - **不提交**：`logs/`、`tmp/`（被 `.gitignore` 排除）、`.workbuddy/memory/`（C 类，自 2026-10-28 起
    已被 `.gitignore` 排除且不在跟踪中，**不得重新纳入**）、
    `archive/20261026/` 与任何其它日期归档、`cache/`、`.backup/`、`site/data/`
  - **不改**：任何业务代码、缓存、`site/data/`、已有归档（`archive/20261026` 等只读）

- **详细步骤（顺序不可调换）**

  **1）全量复跑（日志必须保留，不得丢到 `/dev/null`）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
  NODE=~/.workbuddy/binaries/node/versions/22.22.2-6/node
  LOG=workbuddy-tasks/20261027-review-integration/logs
  LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
  $PY verify_corridor.py --all --date 2026-10-27 > "$LOG/final_verify_corridor.log" 2>&1
  echo "corridor_exit=$?"
  tail -2 "$LOG/final_verify_corridor.log"
  $NODE verify_site.js $LIST > "$LOG/final_verify_site.log" 2>&1
  echo "site_exit=$?"
  tail -2 "$LOG/final_verify_site.log"
  echo "✅=$(grep -c '✅' "$LOG/final_verify_site.log" || true)  ❌=$(grep -c '❌' "$LOG/final_verify_site.log" || true)  ⚠️=$(grep -c '⚠️' "$LOG/final_verify_site.log" || true)"
  ```

  - 两个退出码都必须为 0（或如实记录失败项）；两份 `final_*.log` 必须留在 `logs/` 供验收复核。

  **2）产物完整性**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  echo "cache-1027=$(ls cache/2026-10-27/*.json 2>/dev/null | wc -l)   # 75"
  echo "archive-1027=$(ls archive/20261027/*.json 2>/dev/null | wc -l)   # 18"
  echo "sitejs=$(ls site/data/*.js 2>/dev/null | wc -l)   # 77"
  echo "备份js=$(ls .backup/site-data-before-20261027/*.js 2>/dev/null | wc -l)   # 77"
  grep -o '"builtAt":"[0-9-]*"' site/data/rail.js site/data/rank.js | cat
  ```

  **3）越界改动检查（完整列出，不截断）**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  echo "=== git status（完整）==="
  git status --porcelain | cat
  echo "=== git diff 文件清单（完整）==="
  git diff --name-status | cat
  echo "=== 统计 ==="
  git diff --stat | cat
  ```

  期望：改动只涉及 `PROJECT.md`、`RUNBOOK_add_corridor.md`、`HANDOFF_PROMPT.md`、`README.md`
  与任务目录内的 `*.md`；`cache/`、`site/data/`、`.backup/`、`logs/` 因被忽略不会出现。
  **不得出现**：`chaiche.py`、`site/engine.js`、`site/app.js`、`site/share.js`、`verify_corridor.py`、`verify_site.js`、
  `build_site.py`、`build_rank.js`、`corridors/*.json`、`data/**`、`archive/**`、`cache/**`。

  **一旦出现计划外路径：立即停止**，输出 `git status --porcelain` 与 `git diff --name-status` 的完整清单，
  记录到 `checkpoint.md`，**等人工确认**。
  **禁止自行执行 `git checkout -- <文件>`、`git restore`、`git stash` 或任何会覆盖工作区的命令**——
  那些改动可能是用户自己的修改，自动撤销会造成不可逆丢失。

  **4）写 `report.md`（在提交之前完成）**

  > ⚠️ **本目录已存在一份 `report.md`**（第 4 轮 BLOCKED 版，179 行，`status: BLOCKED`、`blocked_phase: P02`、
  > 按 **21 趟**口径写成）。**必须整体重写覆盖**，**不得**在其上追加而对旧数字听之任之：
  > 覆盖后 `status` 不得再是 `BLOCKED`（除非本轮仍失败）；`blocked_phase`/`blocked_reason` 两个字段要按本轮实况
  > 改或删；开头「一句话结论」必须是 **18 趟**口径。21 趟只允许出现在「21→18 的说明」这一节里。

  必填内容（缺一项视为未完成）：
  - 每阶段状态（`DONE` / `FAILED`）+ 实际耗时；
  - `warm` / `analyze` / `build_site` / `build_rank` / `verify_corridor` / `verify_site` 的实测耗时；
  - 完成标准逐条对照（含 `✅`/`❌`/`⚠️` 计数、`[降级]`/`[限流]` 计数、`source`/`net_calls` 离线自证结果）；
  - 备份结果（文件数、`sha256sum -c` 的 OK/FAILED 条数、备份总字节 vs `.meta` 的 `total_bytes`）；
  - **21 → 18 的说明（必写，不得省略）**：原始 21 趟清单、本次 18 趟清单、被排除的 `D2701`/`D2703`/`D903`
    及「2026-10-27 当日无开行记录」的 GTFS 证据（`trip_id` / `service_id` / `calendar_dates` 无该日期），
    并明确写「这不是数据池构建失败、不是数据丢失」，避免今后被误判；
  - 数字口径表（从 P03 阶段记录**汇总**过来：值 / 来源 / 是否重算）；
  - 四个文档的改动摘要（文件 → 改了哪几处 → 依据）；
  - 两个重要提交的**查询方式**（`baseline_commit: <hash>`；`docs_commit: 用 git log --grep='^docs:' -1 查得，不写死`）；
  - **本次提交范围说明**（必写）：暂存总数 **27** 的实际构成（4 文档 + 4 任务文件 + 18 归档 + `.gitignore`），
    并注明 `.gitignore` 系 **2026-10-28 用户授权的 E 类变更**，随本次 `docs:` 提交入库；
  - **必写声明**：「`verify_site.js` 现有三处漏检（缺归档静默跳过、待定项仅警告、不比对 `taken`/等级/通过时刻），
    因此本轮全绿**不构成** Python/JS 判定差异已完整验证的结论。」；
  - 遗留问题清单（至少包含：`verify_corridor.py:376` 反向抽样缺陷、`complete_stations` 全项目未启用、
    缺口率未重算、`archive/20261028`+`archive/20261102` 残留未清理、`.backup/` 备份保留未删）；
  - 是否建议验收。

  **5）更新 `checkpoint.md`**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  tail -20 workbuddy-tasks/20261027-review-integration/checkpoint.md | cat
  ```

  必须写入：`P01: DONE`、`P02: DONE`、`P03: DONE`、`P04: DONE`（或如实 `FAILED`）、
  `baseline_commit: <40 位 hash>`、`docs_commit: 待步骤 7 提交后产生，用 git log --grep='^docs:' -1 查询`、
  `status: COMPLETED`（或 `PARTIAL`）、最后更新时间、数字口径表（从 P03 阶段记录摘过来）。

  > **这里刻意不写 docs 提交的真实 hash**：提交前它还不存在，写「待回填」后又会引出循环回填的问题。
  > 统一采用「**hash 由 `git log` 选择器查询**」的约定：`baseline_commit` 有真实值（P01 就已确定），
  > `docs_commit` 只登记**查询方式**。这样：
  > - 不需要任何 `.baseline_commit` / `.docs_commit` 点文件 → 不会留下未跟踪文件；
  > - 不需要 amend、不需要第 3 次「回填」提交；
  > - 断点恢复随时可以查到两个提交：`git log --format='%H %s' --grep='^chore(baseline):'` 与 `--grep='^docs:'`。

  **6）核实应提交范围（提交前最后一道闸；**不用 `git add -A`**）**

  > P01 之后 `plan.md` / `scheduled_task_prompt.md` 已入库，用户扩大 `approved_scope` 或修订计划时会产生
  > **合法的**工作区改动。P04 必须把它们**显式列入提交清单**，而不是靠 `git add -A` 一把抓——
  > 后者会把计划外文件、日志、备份一起带进去。
  >
  > **`.workbuddy/memory/` 已于 2026-10-28 由 `ace9926…` 解除跟踪并整体 gitignore**，
  > 因此它**不会**再出现在 `git status` / `git add` 的候选里；第 1 步的检查保留为「忽略规则失效探测」，
  > 期望结果是**空输出**。执行者**不得**为了让它为空而去删除文件或改动索引。
  >
  > **注意 `archive/` 不在 `.gitignore` 里**（`archive/20261026/` 本来就受版本管理），
  > 所以 P02 生成的 `archive/20261027/` **18** 个 json 是**未跟踪新文件**，必须显式加入提交，
  > 否则 P04 之后工作区永远不干净。**只允许提交本次 18 趟当日开行车的归档**，其它日期一律不碰。

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  LIST="G10 G12 G805 G550 D35 Z180 K548 Z12 T122 G1043 G504 G3649 G65 G1379 G1421 G1972 G2684 G2644"
  DAY=2026-10-27
  ARCH=archive/20261027

  echo "=== 0. 提交前工作区全貌（完整）==="
  git status --porcelain | cat

  echo "=== 1. 记忆目录是否已被彻底忽略（期望空输出）==="
  git status --porcelain -- .workbuddy | cat
  echo "跟踪中的记忆文件数（期望 0）: $(git ls-files -- .workbuddy | wc -l)"

  echo "=== 2. 显式加入 9 个计划/文档/.gitignore 路径（逐个列名，不使用通配）==="
  git add -- PROJECT.md RUNBOOK_add_corridor.md HANDOFF_PROMPT.md README.md \
             .gitignore \
             workbuddy-tasks/20261027-review-integration/checkpoint.md \
             workbuddy-tasks/20261027-review-integration/report.md \
             workbuddy-tasks/20261027-review-integration/plan.md \
             workbuddy-tasks/20261027-review-integration/scheduled_task_prompt.md

  echo "=== 3. 显式加入当日 18 个归档（只加这个目录，不碰其它日期）==="
  ls "$ARCH"/*.json | wc -l                                  # 期望 18
  git add -- "$ARCH"
  echo "归档暂存数: $(git diff --cached --name-only -- "$ARCH" | wc -l)   # 必须 18"

  echo "=== 3a. 逐个核对：18 趟当日开行车是否都有归档被暂存 ==="
  for t in $LIST; do
    git diff --cached --name-only -- "$ARCH/$t.json" | grep -q . || echo "缺失归档: $t"
  done
  echo "（上面若无输出 = 18 趟齐全）"

  echo "=== 3a2. 反向核对：排除车不得出现归档（必须无输出）==="
  for t in D2701 D2703 D903; do
    test -e "$ARCH/$t.json" && echo "出现了错误归档: $t.json（当日不开行）"
  done
  echo "（上面若无输出 = 3 趟排除车均无归档）"

  echo "=== 3b. 反向核对：暂存里是否有非当日开行车的归档 ==="
  printf '%s\n' $LIST > /tmp/list18.txt
  git diff --cached --name-only -- "$ARCH" | sed 's#.*/##; s#\.json$##' > /tmp/staged_arch.txt
  grep -vxF -f /tmp/list18.txt /tmp/staged_arch.txt || echo "（无多余归档，符合预期）"

  echo "=== 3c. 其它日期的归档是否被误暂存（必须为 0）==="
  echo "其它日期归档: $(git diff --cached --name-only -- archive | grep -v "^$ARCH/" | wc -l)"

  echo "=== 4. 已暂存清单（完整，不截断）==="
  git diff --cached --name-status | cat

  echo "=== 5. 白名单外是否有被误暂存的文件（必须为空）==="
  printf '%s\n' \
    PROJECT.md \
    RUNBOOK_add_corridor.md \
    HANDOFF_PROMPT.md \
    README.md \
    workbuddy-tasks/20261027-review-integration/checkpoint.md \
    workbuddy-tasks/20261027-review-integration/report.md \
    workbuddy-tasks/20261027-review-integration/plan.md \
    workbuddy-tasks/20261027-review-integration/scheduled_task_prompt.md \
    .gitignore > /tmp/wl.txt
  for t in $LIST; do echo "$ARCH/$t.json"; done >> /tmp/wl.txt
  git diff --cached --name-only > /tmp/staged.txt
  echo "暂存文件数: $(wc -l < /tmp/staged.txt)   # 期望 27（9 + 18）；可变项仅第 1/2 类"
  echo "白名单外的文件:"
  grep -vxF -f /tmp/wl.txt /tmp/staged.txt || echo "（无，符合预期）"

  echo "=== 6. 不该出现的路径（五个计数都必须为 0）==="
  echo "cache:      $(git diff --cached --name-only -- cache | wc -l)"
  echo "backup:     $(git diff --cached --name-only -- .backup | wc -l)"
  echo "memory:     $(git diff --cached --name-only -- .workbuddy | wc -l)"
  echo "logs/tmp:   $(git diff --cached --name-only -- workbuddy-tasks/20261027-review-integration/logs workbuddy-tasks/20261027-review-integration/tmp | wc -l)"
  echo "旧归档日期: $(git diff --cached --name-only -- archive | grep -v "^$ARCH/" | wc -l)"

  echo "=== 7. 待提交内容的敏感信息扫描（完整输出）==="
  git grep --cached -nEi "sharecode|api[_-]?key|secret|token|passw|BEGIN .*PRIVATE KEY|sk-[A-Za-z0-9]{10}|AKIA[0-9A-Z]{16}" > /tmp/final_sensitive.txt || true
  echo "命中条数: $(wc -l < /tmp/final_sensitive.txt)"
  cat /tmp/final_sensitive.txt
  ```

  判定（逐条过关才可提交）：
  - 第 1 步 `.workbuddy` **必须为空输出**、`git ls-files -- .workbuddy` **必须为 0**。
    若 `.workbuddy` 反而出现在 `git status` 中 → 说明忽略规则失效（或有人重新 `git add` 了该目录），
    **停止、报告、等用户确认**；**不得**删除本地记忆文件，**不得**再次执行 `git rm --cached`，
    **不得**把记忆文件纳入本次提交；
  - 第 3 步归档暂存数**必须为 18**；第 3a 步「缺失归档」必须无输出；**第 3a2 步「排除车归档」必须无输出**；
    第 3b 步「多余归档」必须无输出；第 3c 步「其它日期归档」必须为 **0**；
  - 第 5 步暂存总数**应为 27**（9 个计划/文档/`.gitignore` + 18 个当日归档），白名单外必须为空；
    **可变项仅限第 1、2 类**（P03 四文档、任务目录 4 个文件）：若实际改动少于预期，按实际数量提交
    并在 `report.md` 说明「为什么不是 27」；
    **第 3、4 类不可变**：**18 个归档缺一即停**、**`.gitignore` 必须在暂存清单内**
    （单独核对：`git diff --cached --name-only -- .gitignore` 必须恰为 1 行）。
    **严禁**以「实际合规文件较少」为由略过归档或 `.gitignore` 的缺失；
  - 第 6 步五个计数**全为 0**；
  - 第 7 步只允许出现已知的 `sharecode`（公开分享链接）；出现 `PRIVATE KEY` / `sk-` / `AKIA` → **停止，不提交**；
  - **禁止**用 `git add -A` / `git add .` / `git add archive` （不带日期）代替上面的显式路径；
  - **禁止**自行 `git checkout --` / `git restore` 撤销任何文件。

  **7）提交本轮文档改动**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  git commit -m "docs: 数字与口径更新到 2026-10-27（方案 A / T4，含已批准的计划文件修订）"
  echo "docs 提交: $(git log --format='%h %s' --grep='^docs:' -1)"
  git log --oneline | cat
  ```

  > **不再写 `.docs_commit` 点文件，也不做任何「回填」提交。**
  > 提交后唯一要确认的是：`git log --format='%H %s' --grep='^docs:'` 能查到本次提交。
  > `checkpoint.md` 与 `report.md` 里对该提交只登记查询方式，不登记字面 hash，因此
  > **提交完成后不会再产生任何新的文件改动**，工作区自然保持干净。

  **8）确认工作区干净、关键提交齐全**

  ```bash
  cd /c/Users/nuansediao/chaiche || exit 1
  echo "=== 工作区（此处必须完全为空）==="
  git status --porcelain | cat
  echo "=== 记忆路径是否被本次提交误动（必须为空）==="
  git diff --name-only HEAD~1 HEAD -- .workbuddy | cat
  echo "当前跟踪的记忆文件数（必须为 0）: $(git ls-files -- .workbuddy | wc -l)"
  echo "=== 提交历史（完整）==="
  git log --oneline | cat
  echo "=== 基线提交（查询）==="
  git log --format='%H %s' --grep='^chore(baseline):' | cat
  echo "=== 文档提交（查询）==="
  git log --format='%H %s' --grep='^docs:' | cat
  echo "=== 基线是否仍为 HEAD 的祖先 ==="
  BASE=$(git log --format=%H --grep='^chore(baseline):' -1); echo "BASE=$BASE"
  git merge-base --is-ancestor "$BASE" HEAD && echo "baseline 是祖先，OK"
  echo "=== 仓库体积 ==="
  git count-objects -vH | grep -E "size-pack|count" || true
  ```

- **完成标准**
  1. `final_verify_corridor.log` 与 `final_verify_site.log` 均存在且末行符合预期；退出码 0（或如实记录失败项）；
  2. 产物计数符合预期（**75 / 18** / 77 / 备份 77 / `builtAt` 均为 2026-10-27）；
  3. `git diff` 的**完整清单**里没有业务代码、缓存、`site/data`、`.backup`、`logs`、`tmp`；
     归档方面**只允许** `archive/20261027/` 的 **18** 个新文件，不得出现 `archive/20261026/` 或其它日期，
     也不得出现 `D2701/D2703/D903.json`；
  4. `report.md` 要素齐全（含那句「全绿≠完整验证」声明、`baseline_commit` 真实值、`docs_commit` 查询方式、备份结果），
     **并且写明 21→18 的原因、排除车次与「非建池失败」的判定依据**；
  5. `checkpoint.md` 四阶段状态正确、`status` 为 `COMPLETED` 或 `PARTIAL`、
     `baseline_commit` 有真实 hash、`docs_commit` 登记为查询方式、**含 P03 阶段记录（数字口径表）**；
  6. **提交之后** `git status --porcelain` **完全为空**（P04 是本计划唯一要求「全干净」的时点）；
  7. `git log --format='%H %s' --grep='^chore(baseline):'` 与 `--grep='^docs:'` **各能查到 1 条**，
     且 `baseline` 仍是 HEAD 的祖先；提交数量只记录，**不作为判据**；
  8. 提交内容经第 6 步完整审查：暂存清单**全部落在白名单内**（四个文档 + 任务目录 4 个文件
     + **当日 18 个归档** + **`.gitignore`**），总数 **27**；**18 个归档与 `.gitignore` 缺一不可**，
     不允许以「实际数量较少」通过（可变项仅 P03 文档数与任务目录文件数）；
     无敏感信息、无计划外文件、无未跟踪的点文件残留；
  9. **本次 `docs:` 提交不含任何 `.workbuddy` 路径**（`git diff --name-only HEAD~1 HEAD -- .workbuddy` 为空），
     且 `git ls-files -- .workbuddy` 为 **0**（记忆目录保持未跟踪 + 被 gitignore 状态）；
     **不得**把「工作区干净」建立在「删除本地记忆文件」或「重新 `git add`」之上；
  10. `archive/20261027/` 下 **18** 个 json **全部已入库**（`git ls-files archive/20261027 | wc -l` = **18**），
      且 `D2701/D2703/D903.json` **不存在于该目录**；`archive/20261026/` 的文件数与内容未被改动；
  11. `cache/2026-10-27/` 的 75 个池**未被重建**（`built_at` 时间仍为 2026-10-28 12:17 前后，未出现新的构建时间）。

- **失败处理**
  - 复跑出现 FAIL/❌ → 如实写进 `report.md`，不阻断收尾（结论交用户），但**不得**先提交再补报告。
  - 提交后发现漏文件 → **追加一次提交**（`git add <具体文件> && git commit -m "chore: 补交 <文件>"`），
    **不得** `reset --hard`、不得 amend、不得用 `git add -A` 盲加。
  - 提交前发现计划外文件 → `git reset` 取消暂存 → 输出完整清单 → **停止，等用户确认**（不自行撤销）。

- **恢复方法**（区分「验证是否做过」「报告是否写过」「提交是否完成」三件事）
  - 验证：看 `logs/final_verify_*.log` 是否存在且时间戳晚于 P03 的文档修改时间；
  - 报告：`test -f report.md` 且含「全绿**不构成**」这句声明；
  - 提交：`git log --oneline` 里有 `docs:` 提交、`git status --porcelain` 为空、
    `git ls-files archive/20261027 | wc -l` = 18（当日归档已入库）。
  - **只要有一项不满足就补那一项，不要整段重跑**：例如验证已做但报告没写，就只写报告；
    报告已写但没提交，就只做步骤 6–8；**归档漏提交**则单独 `git add -- archive/20261027` 后追加一次提交。

- **风险**
  - 低。只读校验 + 文本提交 + 本任务目录内临时文件清理。
  - 唯一需要注意的是「提交顺序」：先提交再写报告会导致 `report.md` 留在工作区未提交，
    本阶段已通过「4 写报告 → 5 更新断点 → 6 核对范围 → 7 提交 → 8 复查干净」固定顺序消除该风险。
  - 次要风险：**漏提交当日归档**会让工作区永远不干净（`archive/` 不受 gitignore 保护）。
    已用第 3 步的「18 个数量 + 逐车比对 + 排除车比对 + 反向比对」四重核对堵住。

---

## 8. 数据影响面（哪些已有数据会被改动）

| 对象 | 操作 | 可逆性 | 说明 |
| --- | --- | --- | --- |
| `.git/`、`.gitignore` | **已存在（P01 完成）；`.gitignore` 于 2026-10-28 由维护提交 `ace9926…` 增补 `/.workbuddy/memory/`** | 可逆（删目录，须批准） | 基线 `b0c4790…` 已建且**未被改写**；维护提交独立于 P01–P04 |
| `cache/2026-10-27/` | 新增 75 个 | 可逆（删除目录，须批准） | 不影响 `cache/2026-10-26/` |
| `archive/20261027/` | 新增 **18** 个 | 可逆（删除目录，须批准） | **`archive/` 不在 gitignore**，属未跟踪新文件；**P04 显式提交这 18 个**；不影响 `archive/20261026/`；不含 `D2701/D2703/D903` |
| `.backup/site-data-before-20261027/` | **新增 77 个 js + 校验清单 + meta** | 可逆（删目录，**须批准**） | 覆盖前的字节级安全备份，已被 gitignore；**不得提交、不得擅自删除** |
| `site/data/*.js` | **覆盖 77 个** | **可逆（优先用 `.backup/` 真备份还原；其次重跑旧日期 build）** | 本计划唯一会破坏「昨天可用页面」的动作 |
| `plan.md`、`scheduled_task_prompt.md` | **已入库；后续授权的规划修订会修改** | 可逆（`git diff` 可查） | 属白名单 A 类；P04 必须**显式**纳入提交清单 |
| `PROJECT.md` 等 4 个文档 | P03 修改 | 可逆（`git diff` 可查） | 基线提交后已入库 |
| `.workbuddy/memory/` 整个目录 | **已解除跟踪 + 已 gitignore（2026-10-28 `ace9926…`）** | — | C 类：**不参与工作区脏状态判定**；**不得删除本地文件、不得重新 `git add`、不得纳入任何提交** |
| `cache/2026-10-26/`、`archive/20261026/` | **不触碰** | — | P02 步骤 3/12 用 mtime 自证 |
| `data/gtfs/output_gtfs.zip` | **不触碰** | — | 已 gitignore |
| 业务代码 `*.py` / `site/*.js` | **不触碰** | — | P04 用 `git diff` 自证 |

---

## 9. 风险与回滚

### 9.1 按阶段

| 阶段 | 主要风险 | 概率 | 影响 | 回滚方式 |
| --- | --- | --- | --- | --- |
| P01 | 误把 58 MB zip / 18 MB cache / `.backup` 纳入版本库 | 中（首次配 `.gitignore`） | 仓库臃肿 | `git reset` 取消暂存 → 修 `.gitignore` → 重 `add`。**不删任何工作区文件**；提交前发现才有效，所以步骤 4 的完整审查不能省 |
| P01 | 全局 `core.autocrlf=true` 导致二次 status 假改动 | 中 | 误判「有未提交改动」 | 已设仓库级 `false`；若仍异常，**先输出完整 `git status` 供人判断**，不得自行 `git checkout -- .` 清场 |
| P01 | 无 `user.name/email` 导致 commit 失败 | 高（已确认未配置） | 阻塞 | 配仓库级身份后重试 |
| P01 | 中断后重复 `git init` / 重复提交 | 中 | 历史混乱 | 步骤 1 的三分支探测 + 恢复表；已有提交时禁止 init |
| P02 | GTFS 未覆盖目标日 → 退化为 700+ 次联网抓取 | 低（实测 True） | 撞限流、耗时暴涨 | 门禁 A 拦截；已发生**立即停止**，保留日志 |
| P02 | **18 趟**中有车不在池里 → `analyze` 联网取经停 | 低 | 破坏离线要求 | 门禁 B 拦截：**缺一趟就停**，不擅自联网 |
| P02 | 误把「当日不开行」当成「建池失败」，进而联网补齐或替换车次 | 中（本轮已发生一次） | 越权 + 抓到的数据与 10-27 图定不符 | 门禁 B v7 用 `calendar_dates.txt` 自证 3 趟当日开行 0 条；**出现异常即停，不改 21 趟、不改数据** |
| P02 | 某走廊 warm 失败 → build 跳过该走廊 → 网页缺线 | 低 | 页面数据不全 | 补 warm 该走廊后重跑 build（**不手工造池**） |
| P02 | **备份无效就覆盖 `site/data/`** | 低（有 sha256 校验） | 昨日页面不可字节级还原 | 步骤 7 三项校验（数量/总字节/sha256）全过才允许覆盖；不过就停，此时原文件完好 |
| P02 | `verify_corridor` 变红（可能因 10-27 图定变化） | 中 | 无法宣称 75/75 | **记录 FAIL 清单，不改判定、不降门槛**；交用户决定 |
| P02 | `verify_site` 出现 ❌（既有差异，非本轮引入） | 中 | 无法宣称 72/0 | 记录具体 `站/车次`，写进 report；**不得改脚本消除** |
| P03 | 把「已决定未实施」写成「已修复」 | 中 | 文档再次误导后续 agent | 停止并列出该文件的 diff 摘要，**等用户确认后**再改；**执行者不得自行 `git checkout` 撤销**；P03 步骤 6 第四条 grep 兜底 |
| P03 | 数字无来源 / 张冠李戴（10-26 数字配 10-27 标题） | 中 | 同上 | 口径表逐项核对；缺口率强制标基准日 |
| P04 | 先提交后写报告 → 工作区留未提交文件 | 中 | 交付不干净 | 固定顺序：验证 → report → checkpoint → 核对范围 → 提交 → 复查干净 |
| P04 | 误删非临时文件 | 低 | 数据丢失 | 只允许 `rm` 任务目录 `tmp/r_*.md`；其它一律不动 |

### 9.2 整体回滚剧本

| 场景 | 动作（**按优先级，先试上一行**） |
| --- | --- |
| 想恢复覆盖前的 `site/data/` | **① 用真备份**：`cd /c/Users/nuansediao/chaiche && cp -a .backup/site-data-before-20261027/. site/data/ && ( cd site/data && sha256sum -c ../../.backup/site-data-before-20261027.sha256 )` → 全部 OK 即还原成功。<br>还原前后都**只依据备份目录 + 清单 + 校验和**判断有效性，不去对照"还原前的 site/data"（那时已是新数据）。 |
| 备份不可用（目录丢失/校验失败）时的降级方案 | ② 重跑旧日期构建：`$PY build_site.py 2026-10-26 && $NODE build_rank.js`。<br>**注意**：这只是「等价重建」，不是字节级还原（`builtAt`/`buildId` 都会变），**必须在 report 里注明用的是降级方案**。<br>**前提**：`site/data` 已被覆盖时，**不得**为了"再试一次"而重建或覆盖 `.backup/`。 |
| 想彻底抹掉 10-27 数据 | 删除 `cache/2026-10-27/` 与 `archive/20261027/`（**删除操作，须用户明确批准**），再按上一行恢复页面 |
| P03 文档改坏（**由用户决定后执行**） | `git checkout -- PROJECT.md RUNBOOK_add_corridor.md HANDOFF_PROMPT.md README.md`。<br>**执行者不得自行执行**，只能列出清单与 diff 摘要供用户判断 |
| 整体回到基线 | `git reset --hard <baseline_commit>`（**危险操作，须用户批准**；`cache/`、`site/data/`、`.backup/` 不受影响，需另行按上几行处理） |
| 想撤掉整个 Git 仓库 | 删除 `.git/`（**须用户明确批准**） |
| 想删掉 `.backup/` 备份 | **须用户明确批准**；执行者不得自行删除 |

---

## 10. 权限与边界

### 10.1 允许修改

- `C:\Users\nuansediao\chaiche\.gitignore`、`.git/`
- `C:\Users\nuansediao\chaiche\.backup\`（**只允许新增备份文件，不得修改备份内容、不得删除**）
- `C:\Users\nuansediao\chaiche\cache\2026-10-27\`、`archive\20261027\`、`site\data\`
  （`archive\20261027\` 由 `analyze` 写入，**18 个** json 由 P04 显式提交；**不改 `archive\20261026\` 等既有归档**）
- `PROJECT.md`、`RUNBOOK_add_corridor.md`、`HANDOFF_PROMPT.md`、`README.md`
- `workbuddy-tasks\20261027-review-integration\` 下的 `checkpoint.md` / `report.md` / `logs\` / `tmp\`
- **`plan.md` / `scheduled_task_prompt.md`（白名单 A 类）**：仅在「Planner 阶段、用户批准修订」这一前提下修改；
  执行阶段（Executor）**不得**改动这两个文件，除非同时满足：
  ① 属于用户当次明确授权的规划修订；② 改动内容写进 `checkpoint.md`；③ P04 显式纳入提交清单。

### 10.2 绝对禁止

- 修改 `chaiche.py`、`import_lines.py`、`build_site.py`、`build_rank.js`、`verify_corridor.py`、`verify_site.js`、`site/engine.js`、`site/app.js`、`site/share.js`
- 修改 `corridors/*.json`、`data/**`（含 `output_gtfs.zip`、`lines.json`、`stations.json`）
- 手工编辑 `archive/**`、`cache/**` 的任何既有文件
- 删除/移动根目录任何既有文件（`check_*.md`、重复评审、`gen_corridors.py`、`archive/20261028`、`archive/20261102`）
- **删除 `.backup/` 或其中任何文件**（须用户批准）
- **在 `site/data` 已被覆盖后重建/覆盖 `.backup/`**（会毁掉唯一的原样副本）
- **删除 `.workbuddy/memory/` 下任何本地文件**（那是 WorkBuddy 的运行记忆本体，删了就没了）
- **把 `.workbuddy/memory/` 重新 `git add` 回索引**，或再次执行 `git rm --cached`
  —— 该目录已于 2026-10-28 经用户授权、由独立维护提交 `ace9926…` 一次性解除跟踪并整体 gitignore，
  **状态已定，执行者不得再动它**（既不许恢复跟踪，也不许再"清理"一次）
- **自动撤销不明改动**：禁止执行 `git checkout -- <路径>`、`git restore`、`git stash`、`git clean`，
  也禁止用 `cp` 覆盖方式「修回去」。发现计划外改动只能「停止 + 记录清单 + 等人工确认」
- **用 `git add -A` / `git add .` 盲加**：P04 必须按白名单显式 `git add -- <路径>`
- **把 `.backup/`、`logs/`、`tmp/` 的内容提交进 Git**（`.workbuddy/memory/` 已被 gitignore，不应再出现在候选里）
- 创建 `.baseline_commit` / `.docs_commit` 之类的未跟踪点文件（本版已废弃，改用 `git log` 选择器）
- `git push`、改 Git 历史、`git rebase`、`git reset --hard`（除非用户在会话中单独批准）
- **未经授权改走联网**（12306 抓取 / 下载站表）
- 修改本文件的审批字段
- 修改 `requirements.md`、`project-context.md`、`HANDOFF_session_2026-10-26.md`

### 10.3 Executor 自主决策权限

| 情形 | 权限 |
| --- | --- |
| 读任何文件、跑只读检查命令 | 可自主 |
| 在任务目录建日志/临时文件 | 可自主 |
| 按六字段完成本计划的既定步骤 | 可自主 |
| 修自己刚引入的格式问题（`.gitignore` 语法、markdown 表格） | 可自主 |
| 某条命令首次失败后换手段重试 | 可自主，**同一失败操作累计最多 3 次尝试** |
| 删除任何既有文件/目录 | **必须先停，等用户批准** |
| 撤销工作区改动（`git checkout --`、`git restore`、`git stash`、`git clean`） | **禁止**，只能停止 + 列清单 + 等确认 |
| 发现计划外文件改动 | **停止并报告**，不得自行"修回去" |
| 修改任何业务代码 / 走廊配置 / `data/**` | **禁止**（不是"需批准"，是不在范围内） |
| 跳过失败的验收项、降低校验门槛 | **禁止** |
| 切换模型或改用用户自有付费 API | **禁止** |
| `git push` / 创建下一次定时任务 / 自动重启本任务 | **禁止** |
| 发现「文档清单」与「代码事实」新矛盾 | 只记录进 report，**不改代码、不扩大改动范围** |
| 出现无法判断的高风险操作 | **暂停，输出选项，等待用户决定** |

### 10.4 需要额外人工批准的操作（提前列明）

1. 删除 `cache/2026-10-27/` 或 `archive/20261027/`（回滚用）；
2. **删除 `.backup/` 或其中任何备份文件**（备份是覆盖前唯一的字节级还原手段）；
3. `git reset --hard` 或删除 `.git/`；
4. 为修 `.gitignore` 而需要删除任何已存在的项目文件（预期不会发生）；
5. **授权联网**（当门禁 A/B 失败时，是否改走 12306 抓取）——执行者不得自行决定；
6. ~~`.workbuddy/memory/` 三个文件出现变化时，是否允许保留/如何处理~~ ——**已于 2026-10-28 关闭**：
   用户授权以独立维护提交 `ace9926…` 解除跟踪 + 整体 gitignore，本地文件全部保留。此后该项不再是待批准事项，
   **执行者也不得再对 `.workbuddy/memory/` 做任何 Git 操作**；
7. `verify_corridor` / `verify_site` 出现 FAIL 后，是否接受现状继续（默认：接受，记录，继续）；
8. ~~**`.gitignore` 的提交归属**~~ ——**已于 2026-10-28 12:33 关闭（用户选择方案 1）**：
   用户明确授权 `.gitignore` **随 P04 一并提交**，路径数 26 → **27**。此后该项**不再是待批准事项**，
   Executor **不得**因它暂停、**不得**再问、**不得**改为单独 `chore:` 提交。

---

## 11. 异常处理、停止条件与恢复方案

> **退出码通则**：`grep` / `grep -c` / `git grep` 在**零匹配**时返回 1，这是「结果为空」而非「命令失败」。
> 本计划里凡用作「计数/探空」的 grep 均已加 `|| true`；判断一律**看输出内容**，不看退出码。
> 真正用作门禁的退出码只有：`python` 脚本、`node` 脚本、`git commit`、`git merge-base --is-ancestor`、`sha256sum -c`。

> **环境隔离通则**：每次工具调用都是独立 spawn，**shell 变量与 `cd` 不跨调用保留**。
> 因此每个命令块都必须自带 `cd` 与变量定义；不要写「承接上一步的 $PY」，也不要依赖上一次 `cd`。

| 触发条件 | 处理 | 是否停止 |
| --- | --- | --- |
| 门禁 A：`gtfs_covers('2026-10-27')` = False / GTFS 包或 `stations.json` 缺失 | 报告，不动任何文件；**不得改走联网** | **立即停止** |
| `warm.log` 出现「GTFS 日历未覆盖」 | 报告，保留日志 | **立即停止** |
| 池文件 `source != 'gtfs'` 或 `net_calls != 0`（离线自证失败） | 报告是哪几条 | **立即停止** |
| 门禁 B：**18 趟**有缺失 | 报告缺失车次；**不得让 analyze 联网补取** | **立即停止** |
| 门禁 B：3 趟排除车出现异常（池内有命中 / GTFS 查不到 trip / 当日显示开行） | 报告新证据（说明 21→18 前提已变）；**不得自行改回 21 趟或再剔除车次** | **立即停止** |
| 步骤 4b 复验不通过（池缺失/损坏/日期不符/非离线/`warm.log` 不完整） | 列出具体缺项写进 `checkpoint.md`；**不得自行重跑 `warm`** | **暂停，等用户批准** |
| `cache/2026-10-27` 不足 75 条 | 列出缺失走廊 key，报告 | **立即停止** |
| 备份校验不过（`FAILED`>0，或数量/字节与 `.meta` 不符） | 若 `site/data` **尚未覆盖** → 可按 7a 重建一次；**若已覆盖 → 禁止重建**，报告「备份不可用」等用户决定 | **立即停止** |
| `build_site.log` 出现「跳过 xxx」 | 补 warm 该走廊 → 重跑 build | 补建后继续 |
| `analyze.exit` 有非 0 | 单条重试（≤2 次），仍失败则该车标 `FAILED` | 停止本阶段，不继续 build |
| `analyze.log` 出现 `[限流]` / `[降级]` | 记录车次与快照日期 | **停止**（离线与日期一致性都被破坏） |
| `verify_corridor` 有 FAIL | 记录走廊名与失败项，继续跑完 | **不停止**（结论交用户） |
| `verify_site` 有 ❌ 或 ⚠️ | 记录 `站/车次` 差异明细 | **不停止** |
| `verify_site` 出现「无同日期归档，跳过对账」 | 回 P02 步骤 6 补该车归档 | 补建后继续 |
| 任何命令连续 3 次尝试失败 | 写清现象、已尝试手段 | **停止后续阶段** |
| 磁盘剩余不足 1 GB | 报告 | **立即停止** |
| 发现真实凭据（私钥/API Key） | 不提交，报告位置 | **立即停止** |
| `archive/20261027/` 数量≠**18** / 出现 `D2701`/`D2703`/`D903` 或其它非当日开行车归档 | 报告实际清单 | **立即停止**（不得提交） |
| P04 暂存清单缺 18 个归档中任一个，或缺 `.gitignore` | 指出具体缺失路径；**严禁**以「实际合规文件较少 / 数量为 26 也合理」为由放行 | **立即停止**（不得提交） |
| `git status` / `git diff` 出现白名单 **A/A2/B/C/E** 之外的路径 | 输出完整清单写入 `checkpoint.md`，**等人工确认**；**禁止**自行 `git checkout --` / `git restore` / `git stash`。
**注意**：`M .gitignore`（E 类）**不算**这一条，**不得**因此停止、**不得**撤销 | **立即停止**（E 类除外） |
| `.workbuddy` 反而出现在 `git status` 中（忽略规则失效或有人重新 `git add`） | 报告 `git status --porcelain -- .workbuddy` 与 `git check-ignore -v` 结果，**不得删除本地记忆文件、不得再次 `git rm --cached`、不得纳入提交** | 暂停提交，等用户决定 |
| P04 暂存清单里出现白名单外的文件 | `git reset` 取消暂存 → 输出清单 → 等确认（不自行撤销） | **停止提交** |
| P04 暂存清单里**没有** `.gitignore`（E 类漏提交） | 补 `git add -- .gitignore` 后重核；**不得**改为「单独 chore 提交」或「下次再说」 | 补齐后继续 |
| 中断后恢复：`.git` 已有提交但 `checkpoint.md` 无 baseline hash | 用 `git log --grep='^chore(baseline):'` 取 hash 补写，不重复 init/提交 | 按表处理 |

**通用恢复原则**：以「实际文件 + 相关日志 + 验证结果 + checkpoint」四者交叉判断阶段是否完成，
**不把 `checkpoint.md` 的 `DONE` 当作事实，也不靠单一指标（文件数、日期字段、提交数量）下结论**。
必须用 §7 各阶段「恢复方法」里的证据组合复验通过才算完成。

---

## 12. 验收方式

- **验收依据**：P01–P04 各阶段「完成标准」逐条 + P04 全量复跑 + `logs/` 里的原始日志。
- **建议验收人**：独立 Reviewer 模式（只读），或用户本人。
- **验收产出**：`review.md`，结论 `PASS` / `FIX_REQUIRED` / `BLOCKED`（**本轮不创建**）。
- **Reviewer 应重点检查的八点**
  1. `git diff --name-status` 里有没有任何业务代码被顺手改掉；
  2. 文档里有没有出现「已修复末站问题」之类的虚假陈述（本轮代码未改）；
  3. 每个新数字能否在 P03 阶段记录（或 `report.md` 汇总表）里追到来源；
  4. `report.md` 有没有写 §7-P04 步骤 4 要求的那句「全绿≠完整验证」声明；
  5. **提交模型是否正确**：基线 `b0c4790…` 仍是 HEAD 祖先、存在 `docs:` 提交、
     `git status --porcelain` 为空；提交数量只记录不评判；
  6. **备份是否可信**：`.backup/site-data-before-20261027/` 仍在、77 个文件、`sha256sum -c` 全 OK、
     字节数等于 `.meta`，且 `git ls-files -- .backup` 为空（未被提交）；
  7. **提交清单是否落在白名单内**：`git show --name-only <docs 提交>` 的结果必须只包含
     四个文档 + `checkpoint.md` + `report.md` + `plan.md` + `scheduled_task_prompt.md` + **`.gitignore`**
     + **`archive/20261027/` 下 18 个归档**（合计 **27** 个路径，不多不少）；
     **18 个归档与 `.gitignore` 必须逐一在列**，不得以「实际数量较少」为由判为通过；
  8. **记忆路径未被误动**：`git log --oneline -- .workbuddy` 应恰为 **2 条**（基线新增 + 维护提交 `ace9926…` 解除跟踪），
     `git ls-files -- .workbuddy` 为 **0**，且 `git show --name-only <docs 提交> -- .workbuddy` 为空；
     `git check-ignore -v .workbuddy/memory/2026-10-27.md` 命中 `.gitignore` 的 `/.workbuddy/memory/`。

---

## 13. 与 `requirements.md` 的差异更正（重要，执行前必读）

`requirements.md` §3.3 与 §2-第 4 条写过：「`archive/*.json` 根本不存 `taken / taken_weak`，所以补被踩对账得先扩归档结构」。
**该结论有误，本次复核更正如下**：

- 现有归档 `archive/20261026/` 中，**63/66 个文件已包含** `taken`、`taken_weak`、`coverage`、`route`；
- 只有 `D584.json`（10-26 09:17 写入，缺 3 项）、`K7708.json`、`Z501.json`（缺 `coverage`/`route`）是旧格式；
- **误判原因**：上一阶段取样时用 `sorted(glob('archive/*'))[-1]` 取「最新日期目录」，取到的是
  `archive/20261102/G10.json`（10-25 实验残留、只有 1 个文件、旧格式），被误当成当日归档；
  本次改为遍历 `archive/20261026/*.json` 全量比对后才看清是新旧格式混杂，而非 schema 缺失。
- 影响：**T3 的「扩归档 schema」并不存在**，`chaiche.py:2299-2308` 已在写 `taken/taken_weak/coverage/route`。
  T3 未来的工作只剩「让 `verify_site.js` 去读并比对这几个字段」——**成本比原估算低**。
- 本更正**不影响方案 A 的范围**（T3 本轮不做），但未来规划 T3 时必须用更正后的事实。

另更正一处：`requirements.md` §5 的 T5 行把归档目录写成带空格的形式，实际路径是
`archive/20261028`、`archive/20261102`（各含 1 个 `G10.json`，10-25 实验残留，本轮不动）。

---

## 14. 审批

- **当前状态：`APPROVED`**
- **批准范围：`P01-P04`（方案 A 全量；P01 已完成，本次批准的是 P02–P04）**

**批准记录（四次，均保留，不互相覆盖）**

| # | 批准时间 | 批准范围 | 结果 |
| --- | --- | --- | --- |
| 1 | **2026-10-27 18:53** | `P01`（建立 Git 版本基线） | 已执行完成；基线 `b0c47905bc3056e71f8fcffc971d1de7206f4a0a`；独立 Reviewer 只读验收 **PASS** |
| 2 | **2026-10-27 19:25** | `P02` / `P03` / `P04`（刷新 2026-10-27 数据 / 修正过期文档 / 收尾验证） | 已批准；P02 执行至门禁 B 被拦截（21 趟缺 3 趟） |
| 3 | **2026-10-28 12:2x** | **方案 A：2026-10-27 只分析当日开行的 18 趟**（排除 `D2701`/`D2703`/`D903`）+ `.gitignore` 新增 `/workbuddy-tasks/*/logs/` | 已批准；本轮只做**定向修订**（`plan.md` v7 / `scheduled_task_prompt.md` v6 / `.gitignore`），**未执行 analyze / build / 提交** |
| 4 | **2026-10-28 12:33** | **`.gitignore` 随 P04 一并提交（方案 1）**：P04 提交路径 26 → **27** | 已批准；本轮只做**最小范围修订**（`plan.md` v8 / `scheduled_task_prompt.md` v7 / 本断点文件），**未执行 P02–P04、未提交、未建定时任务** |

> 第 3、4 次批准**不改变** frontmatter 的 `approval_status: APPROVED`、`approved_scope: P01-P04`
> 与 `approved_at`（该字段仍记录前两次批准时间），只在 §3、§14 与 §15 留痕。
> **第 4 次批准后，`.gitignore` 不再是「待用户决定」事项**，Executor 直接按 27 个路径执行 P04。

- **执行约束**：
  - P01 已完成 → Executor 必须**先复验再跳过 P01**（`git cat-file -t b0c4790…` = commit、是 HEAD 祖先、
    `checkpoint.md` 的 `baseline_commit` 一致、工作区无白名单外改动），**从 P02 开始**；
  - **P02 的 `warm` 已完成**（75/75 池，2026-10-28 12:17）：**复验通过后从步骤 4b → 步骤 5 继续，不得重跑 `warm`**；
  - **车次口径固定为 18 趟**（排除 `D2701`/`D2703`/`D903`）；不得改回 21 趟、不得联网补齐、不得替换车次；
  - **不得**重新 `git init`、不得重复创建基线提交、不得重跑 P01 的任何步骤；
  - 已存在一次**计划外的独立维护提交** `ace9926706e27a89e6812cc3891e112ec83fe417`
    （`chore(workflow):`，2026-10-28，`.gitignore` + 解除 `.workbuddy/memory/` 跟踪）。
    **接受其存在，不重做、不撤销、不改写**；基线 hash 仍是 `b0c4790…` 且保持为 HEAD 祖先。
    该提交**不属于** P01–P04 的产出，判据仍只看 `--grep` 命中的 baseline / docs 两条；
  - 顺序固定 `P02 → P03 → P04`；P04 的两次提交（baseline 已存在 + docs 本次产生）与 **27** 个提交路径按 §7-P04 执行
    （v8 起 21→18 且 `.gitignore` 纳入提交，路径数按 `4 + 4 + 18 + 1 = 27`；
    可变项仅 P03 文档数与任务目录文件数，**18 个归档与 `.gitignore` 缺一即停**）；
  - 越过 `approved_scope`（即 P01–P04 之外）仍属越权：不补线、不改判定、不做 T3/T5/T6/T7/T8/T9/T10/T11/T12。
- **本文件在批准后仍可能因规划修订而变化**（属白名单 A 类），P04 时必须显式纳入提交清单。

---

## 15. 修订记录

| 时间 | 修订内容 | 触发原因 |
| --- | --- | --- |
| 2026-10-27 18:40 | 初版（P01–P04） | 用户确认方案 A 与 Q1 决策 |
| 2026-10-27 18:41 | **v2 修订**：① 引入「两次提交」模型，P01/P04 分别登记 `baseline_commit` / `docs_commit`，不再用提交总数判断；② P04 顺序改为「验证 → 写报告 → 更新断点 → 核对提交范围 → 提交 → 复查干净」；③ P02 新增 `site/data` 字节级备份步骤（`.backup/` + sha256，三项校验通过才允许覆盖），回滚优先用真备份；④ 各阶段恢复方法改为「文件+日志+验证结果+checkpoint」四者交叉判断，P01 增加三分支探测防止重复 init；⑤ P02 明确全程离线，加门禁 A/B 与 `source/net_calls` 离线自证，缺失数据一律停止而非转联网；⑥ 命令块自带变量、grep 零匹配加 `|| true`、P04 保留 final 日志、提交前完整审查不截断；⑦ 排期改为优先 12:05–14:00 闲时窗口 | 用户审核意见第 1–8 条 |
| 2026-10-27 18:49 | **v3 修订（执行一致性收口）**：① P01 完成标准由「工作区完全干净」改为「除进度文件（`checkpoint.md`）外干净」，并新增「进度文件 vs 意外修改」对照表；② 备份拆成 7a 创建 / 7b 校验，新增 `.meta`（文件数/总字节/清单校验和），**覆盖后有效性只依据备份侧证据，绝不再与当前 `site/data` 比对**，且禁止在覆盖后重建备份；③ 废弃 `.baseline_commit` / `.docs_commit` 点文件，`baseline_commit` 写入 checkpoint，`docs_commit` 只登记 `git log --grep='^docs:'` 查询方式，取消 amend 与「回填」提交，消除循环回填与未跟踪文件；④ 全面禁止自动撤销（`git checkout --` / `restore` / `stash` / `clean`），改为「停止 + 完整清单 + 等人工确认」；⑤ P03 数字口径表改存阶段记录，P04 再汇总进 `report.md` | 用户审核意见第 1–4 条 + 报告时序问题 |
| 2026-10-27 18:53 | **审批更新**：`approval_status` PENDING → `APPROVED`，`approved_at: 2026-10-27 18:53`，`approved_scope: P01`（仅 Git 基线）；§3 与 §14 同步改为「方案 A 全量规划 vs 仅 P01 已批准」的口径，明确 P01 完成后必须停止 | 用户正式批准执行 P01 |
| 2026-10-27 19:00 | **P01 执行完成**：基线提交 `b0c47905bc3056e71f8fcffc971d1de7206f4a0a`；独立 Reviewer 只读验收 **PASS**；`plan.md` / `scheduled_task_prompt.md` / `checkpoint.md` / `.workbuddy/memory/` 三个文件随基线入库 | 执行 + 验收结果回填 |
| 2026-10-27 19:12 | **v4 修订（P01 完成后的执行一致性）**：① 修正 `git grep` 参数顺序（`--cached` 前置），P01/P04 两处同改；② 新增「授权变更白名单 A/B/C/D」——`plan.md` / `scheduled_task_prompt.md` 已随基线入库，跨阶段审批与规划修订属合法改动，P01/P04 判据改为「无 D 类意外改动」，恢复检查改用真实基线 hash `b0c4790…` + `git cat-file` 对象检查；③ P04 提交改为**按白名单显式 `git add --`**（禁用 `git add -A`），并强制把计划文件变更纳入提交清单；④ 记录 Reviewer 发现：走廊计数按「75 正式 + 3 估算副本」分开陈述（新增 §2.1），`.workbuddy/memory/` 三文件已入库且不得删除/解除追踪，意外变化须先报告不得自动纳入提交 | 用户第三轮审核 + Reviewer PASS 结论 |
| 2026-10-27 19:21 | **v5 修订（文件一致性收尾）**：① 新增白名单 **A2（当日归档）**——`archive/` 不在 `.gitignore`，P02 写出的 `archive/20261027/` 21 个 json 属未跟踪文件，P04 改为显式 `git add -- archive/20261027` 并做三重核对（暂存数=21、逐车比对、反向比对、其它日期=0），提交总数改为 **29**；② P03 数字口径表**唯一存放位置**改为 `checkpoint.md` 的「P03 阶段记录」，删除 `logs/facts-2026-10-27.md` 选项（该文件不受 gitignore 排除，会造成未跟踪文件），禁止新建任何临时 Markdown | 用户第四轮审核：两处跨阶段文件管理遗漏 |
| 2026-10-27 19:25 | **审批更新（第二次）**：`approved_scope` P01 → **P01-P04**，新增批准时间 2026-10-27 19:25（P02–P04），**保留 18:53 的 P01 批准记录**；§3 与 §14 改为「两次批准」表格，明确 P01 已完成、Executor 复验后从 P02 开始；确认 v5 的两处文件管理修正（A2 当日归档纳入 P04、P03 口径表唯一存 `checkpoint.md`）已在位 | 用户正式批准执行 P02–P04 |
| 2026-10-28 12:00 | **第 2 轮执行 BLOCKED**：P01 复验通过、P02 门禁 A 通过，但工作区出现 D 类 `data/gtfs/version.json`（3 个元数据字段）与 C 类 `.workbuddy/memory/` 追加，按 §九 第 7、10 条立即暂停，未改任何业务文件、未提交 | 计划边界严格执行的必然结果 |
| 2026-10-28 12:10 | **v6 修订（环境修复，不改业务范围）**：① **C 类定性变更**——`.workbuddy/memory/` 经用户授权由维护提交 `ace9926…` 解除跟踪并整体写入 `.gitignore`，**不再作为工作区脏状态或暂停依据**，白名单 C 行、P01 判据 5/7、P04 步骤与判据、§10.2 禁忌、§11 停止表、§12 验收点 8、§8 影响表全部同步改写；② D 类 `data/gtfs/version.json` 经用户逐字段核对（仅 `tag`/`published_at`/`fetched_at` 变化，`lines_sha1`/`bytes`/`count`/`stops_count`/759 项 `line_names` 完全一致）后备份至 `.backup/` 并 `git restore` 回基线，**严格判据不变**，同类复发仍须先申请；③ P04 提交清单与 29 路径**不变**（不含 `.workbuddy`）；④ 接受独立维护提交，**不改写 P01 基线**、不 rebase / reset --hard / push | 用户对 BLOCKED 状态的显式受限授权 |
| 2026-10-28 12:2x | **v7 修订（定向，用户批准方案 A）**：① **分析车次 21 → 18**——`D2701`/`D2703`/`D903` 在 2026-10-27 的本地 GTFS `calendar_dates.txt` 中无开行记录（周五～周一开行，10-27 为周二），原 21 趟清单作**历史基线**保留（新增 §2.2 记录证据），本次只分析当日开行的 18 趟；② P02 新增**步骤 4b（warm 完成性复验）**：75 池已建、**禁止重复构建**，复验文件完整性/日期/`source`/`net_calls`/`warm.log` 通过后直接进入步骤 5，证据不足则暂停等批准；③ **门禁 B 改为 v7 口径**：18 趟必须全命中，且 3 趟排除车须「池内 0 命中 + GTFS 当日开行 0 条」双向自证（脚本带真实退出码）；④ `analyze`/归档/`verify_site`（`✅` 72）/P04 提交路径（**29 → 26** = 4 文档 + 4 任务文件 + 18 归档）全链路同步，并保留「以实际合规文件为准」的兜底；⑤ `.gitignore` 新增 `/workbuddy-tasks/*/logs/`（整目录忽略，`_baseline.txt`/`*.exit` 不再污染工作区；既有日志不删不移、`git ls-files` 确认为 0 跟踪）；⑥ `report.md` 强制写明 21→18 的原因与「非建池失败」判定 | 第 4 轮 Executor 门禁 B 拦截 + 用户明确批准方案 A |
| 2026-10-28 12:33 | **v8 修订（最后一次最小范围修订）**：用户选择**方案 1**，明确授权把本轮 `.gitignore` 改动纳入 P04 最终提交 —— ① 白名单 **E 类由「待用户二选一」改为「已授权，必须随 P04 提交」**，Executor **不得**因这一项暂停或再问；② P04 提交路径 **26 → 27**（4 文档 + 4 任务文件 + 18 归档 + `.gitignore`），公式改为 `4 + 4 + 18 + 1 = 27`，P04 步骤 2/5 的 `git add` 与白名单文件同步加入 `.gitignore`；③ **收紧「实际合规文件为准」的兜底**：可变项**仅** P03 四文档与任务目录 4 个文件，**18 个归档与 `.gitignore` 缺一即停**，严禁以「实际数量较少」通过；④ §11 停止表：`M .gitignore` **不再**触发「白名单外改动」停止，另增「暂存缺归档或缺 `.gitignore` → 立即停止」「漏提交 `.gitignore` → 补齐后继续」两行；⑤ §10.4 第 8 项标记**已关闭**，§12 Reviewer 第 7 点、§14 执行约束、`report.md` 要素（新增「提交范围说明」）全部同步；⑥ 21→18 的原因与三趟排除车证据（§2.2）**原样保留，未改动** | 用户选择方案 1（`.gitignore` 随 P04 提交） |
