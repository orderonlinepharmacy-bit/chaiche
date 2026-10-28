# scheduled_task_prompt.md

> **用法**：把 `=== 提示词开始 ===` 与 `=== 提示词结束 ===` 之间的内容**整段**复制到 WorkBuddy 表单的「提示词」里。
> 这段提示词在**没有本次规划会话上下文**的环境中执行，因此自带全部路径与规则。
> 只用于**单次任务**；本工作流 V1.0 不允许自动创建下一次定时任务。
>
> **版本**：v7（2026-10-28 12:33），随 `plan.md` **v8** 同步修订（方案 A：2026-10-27 只分析当日开行的 18 趟；
> `.gitignore` 新增 `/workbuddy-tasks/*/logs/`，并**经用户授权随 P04 一并提交**，提交路径 26 → **27**）。
> **已知事实**：P01 已完成，基线提交 `b0c47905bc3056e71f8fcffc971d1de7206f4a0a`（Reviewer 验收 PASS，**未被改写**）。
> 另有一次计划外的独立维护提交 `ace9926706e27a89e6812cc3891e112ec83fe417`
> （`chore(workflow):`，2026-10-28，只改 `.gitignore` 并解除 `.workbuddy/memory/` 跟踪）——**接受其存在，不重做、不撤销**。
> **P02 的 `warm` 已实际完成**（2026-10-28 12:17，75/75 池、全部 `source=gtfs`、`net_calls=0`、耗时 22 秒）：
> **本次不得重跑 `warm`**，只复验后复用（见第三节 P02 行 + 第四节步骤 4b）。
> **车次口径**：原始 21 趟中 `D2701`/`D2703`/`D903` 在 2026-10-27 的本地 GTFS 日历里**无开行记录**（周五～周一开行），
> 本轮**只分析当日开行的 18 趟**；21 趟清单作历史基线保留，**不得联网补齐、不得替换车次、不得改数据**。
> **批准状态**：P01 于 2026-10-27 18:53 批准并已完成；**P02–P04 于 2026-10-27 19:25 批准**；
> 2026-10-28 又批准「方案 A（18 趟）」定向修订。`approved_scope: P01-P04` 不变。
> 执行时 P01 复验通过即跳过，**从 P02 步骤 4b 开始**。

---

=== 提示词开始 ===

你在一个独立会话（可能是无人值守的定时任务）中执行一份**已批准**的分阶段开发计划。
不要依赖任何聊天历史。所需信息全部在下列文件中，路径均为绝对路径，不要改写。

## 一、路径

- 项目根目录：`C:\Users\nuansediao\chaiche`
- 任务目录：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration`
- 计划文件：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration\plan.md`
- 断点文件：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration\checkpoint.md`
- 报告文件：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration\report.md`
- 日志目录：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration\logs`
- 安全备份：`C:\Users\nuansediao\chaiche\.backup\site-data-before-20261027`
- 需求背景（**只读，不得修改**）：`C:\Users\nuansediao\chaiche\workbuddy-tasks\20261027-review-integration\requirements.md`

## 二、第一步：加载技能并做审批校验（不通过就立刻结束）

1. 加载 `workbuddy-task-workflow` Skill，进入 **Executor** 模式。本任务只做执行，不做规划、不做验收。
2. 读取计划文件，检查 frontmatter 的 `approval_status`。
   - **若不等于 `APPROVED`**（包括 `PENDING`、空值、拼写变体）：**不做任何文件修改**，直接输出
     「计划未批准（approval_status=<实际值>），已停止，未执行任何操作」并结束。
     **绝不自行把该字段改成 `APPROVED`**，也不许「先做一小步试试」。
   - 若存在 `approved_scope`，只在范围内执行；超出范围立即停止并说明。
3. 确认 `approved_scope` 覆盖 **P01–P04**（或用户批准的子集），未覆盖的阶段不做。

## 三、第二步：状态确认（防止重复执行，也防止把旧 checkpoint 当成事实）

1. 检查 `checkpoint.md` 是否存在：
   - **不存在** → 本次从 P01 开始，立即创建 `checkpoint.md`（四阶段标 `PENDING`，
     并留出 `baseline_commit:` 待填；`docs_commit:` 只写查询方式，**不写待填占位**）。
   - **已存在** → 读取各阶段状态；存在 `IN_PROGRESS` / `FAILED` / `ROLLED_BACK`，或 `report.md` 显示上次未完成
     → 以**磁盘实际产物 + 日志 + 验证结果**三方复验，不满足的改回 `IN_PROGRESS` 后重做。
2. **不得把 `checkpoint.md` 里的 `DONE` 当作真实完成，也不得用「提交数量」判断阶段。**

   提交只有两类，**都用 `git log` 选择器查询，不读任何 hash 文本文件**：
   - `git log --format='%H %s' --grep='^chore(baseline):'` —— 基线提交
   - `git log --format='%H %s' --grep='^docs:'` —— 文档提交

   **不存在** `.baseline_commit` / `.docs_commit` 点文件，**也不做任何「回填 hash」提交**。
   仓库里现有 **2 次**提交（基线 `chore(baseline):` + 维护 `chore(workflow): ace9926…`），P04 会再产生 1 次 `docs:`
   → 最终 **3 次**。**提交数量不是任何阶段的判据**；唯一判据是 `--grep` 命中的 baseline / docs 两条是否各 1 条。

   逐阶段复验（证据组合，缺一不可）：

   | 阶段 | 复验方法 |
   | --- | --- |
   | P01 | `git cat-file -t b0c47905bc3056e71f8fcffc971d1de7206f4a0a` = `commit` **且** `git merge-base --is-ancestor` 该 hash HEAD 为 0 **且** `checkpoint.md` 的 `baseline_commit` 与之一致 **且** 工作区**没有白名单之外**的改动（白名单见下；`M .gitignore` 属 **E 类**，是**正常**的，不得据此判定 P01 未完成或停止） |
   | P02（warm 复验） | `cache/2026-10-27` **75** 个 **且** 走廊配置 75 个、缺池/多余池为空 **且** `warm.log` 有 **75** 条 `[缓存]`、无「GTFS 日历未覆盖」、有 `warm_exit=0` **且** 六项离线自证全 0（JSON 解析/`date`/`source`/`net_calls`/`stops` 非空/`corridor` 与文件名一致） |
   | P02（analyze 之后） | `archive/20261027` **18** 个、`analyze.exit` **18** 个 `exit=0` **且** 无 `D2701/D2703/D903.json` **且** 备份侧证据齐（77 个 js、`sha256sum -c` 77 OK/0 FAILED、字节数等于 `.meta`）**且** `site/data/*.js` 77 个、`builtAt` 均为 `2026-10-27` |
   | P03 | `git diff --name-status` 显示四个 `.md` 已改 **且** 计划 P03 步骤 6 的四条 grep 自检输出符合预期 **且** 数字口径表写在 **`checkpoint.md` 的「P03 阶段记录」小节**里（唯一存放位置；**不得新建任何临时 Markdown**，此时**不要求** `report.md` 存在） |
   | P04 | `logs/final_verify_*.log` 存在且末行符合预期 **且** `report.md` 含全部要素与「全绿≠完整验证」声明 **且** `git log --grep='^docs:'` 命中 **且** `git status --porcelain` **完全为空** |

   **授权变更白名单**（P01 之后，这些路径的改动是合法的，不要当成"意外修改"，更不要撤销）：

   - **A. 授权规划文件**：`workbuddy-tasks/20261027-review-integration/plan.md`、`scheduled_task_prompt.md`
     ——用户扩大 `approved_scope` 或修订计划时会产生改动，**P04 必须显式纳入提交清单**；
   - **A2. 当日归档（P02 产物）**：`archive/20261027/<18 趟当日开行车>.json`（恰好 **18** 个，名单见 `plan.md` §2.2(b)）
     ——`archive/` 不在 gitignore，属未跟踪新文件，**P04 必须显式提交这 18 个**；**不得带入其它日期归档**；
     **不得出现 `D2701.json`/`D2703.json`/`D903.json`**（这三趟当日不开行）；
   - **B. 进度文件**：同目录 `checkpoint.md`（P04 另有 `report.md`）；
   - **C. WorkBuddy 运行记忆（已解除跟踪，不参与判定）**：`.workbuddy/memory/` 整个目录
     ——自 2026-10-28 起已被 `.gitignore` 的 `/.workbuddy/memory/` 排除、且不在跟踪中，
     **不会出现在 `git status` 里，不构成工作区脏状态，也不得纳入任何提交**；
     **不得删除本地文件、不得重新 `git add`、不得再次 `git rm --cached`**（状态已定）；
   - **C2. 任务日志目录（已整体忽略）**：`workbuddy-tasks/20261027-review-integration/logs/`
     ——自 2026-10-28 起被 `.gitignore` 的 `/workbuddy-tasks/*/logs/` **整目录**排除（`*.log` / `*.txt` / `*.exit` 全覆盖），
     `git ls-files` 确认为 **0 个跟踪文件**；**不构成工作区脏状态、不得纳入任何提交**；
     **不得删除、移动或重命名任何既有日志**（`warm.log`、`precheck21.log`、`_baseline.txt` 是验收证据）；
   - **E. `.gitignore`（2026-10-28 v7 授权修复，**已获用户批准纳入 P04 提交**）**：`.gitignore` 新增
     `/workbuddy-tasks/*/logs/` ——**不是意外修改、不得撤销**。**用户已于 2026-10-28 12:33 明确授权随 P04 一并提交**
     （白名单第 4 项，路径数 26 → **27**）。**不得**因这一项暂停、**不得**再问、**不得**改为单独 `chore:` 提交、
     **不得**留到提交之后再补。
   - **D. 意外修改**：其它任何路径（尤其 `*.py`、`site/*.js`、`corridors/`、`data/`）——**停止 + 清单 + 等确认**，
     **禁止自动撤销**。特别注意 `data/gtfs/version.json`：`import_lines.py --sync` 会周期性改写
     `tag` / `published_at` / `fetched_at` 三个字段（2026-10-28 09:50 发生过一次），
     该路径仍属 **D 类硬边界**，出现即停止报告，**不得自行还原或提交**。

3. 复验通过则标记 `DONE` 并跳过；不通过则重做该阶段。本次起点 = 最小的未完成阶段。
   **P01 已完成**（基线 `b0c4790…`，Reviewer PASS）：复验通过就直接从 **P02** 开始，**不要重跑 P01**、不要重新 `git init`。
   **P02 的 `warm` 也已完成**：复验通过后从 **P02 步骤 4b → 步骤 5** 继续，**不要重跑 `warm`**。

## 四、第三步：分阶段执行

严格按 **P01 → P02 → P03 → P04** 顺序。每个阶段：

1. **只修改计划中该阶段「修改范围」列出的文件/目录**，不碰其它任何文件。
2. 按计划里的完整命令执行。**注意：每次工具调用都是独立进程，`cd` 与 shell 变量不跨调用保留**，
   所以每个命令块都自带 `cd` 与 `PY` / `NODE` / `LOG` / `TMP` / `BK` / `LIST` 定义，照抄即可。
3. 执行该阶段「完成标准」检查，**保留真实日志**到 `logs/`（不要 `> /dev/null`）。
4. **立刻**更新 `checkpoint.md`：阶段状态、实际改动文件、命令、检查结果、下一阶段、更新时间、实测耗时。
5. 然后才进入下一阶段。

> **P03 不要创建 `report.md`**：那时的数字口径表**只写进 `checkpoint.md` 的「P03 阶段记录」小节**，
> 由 P04 步骤 4 统一汇总成正式 `report.md`。
> **不要新建 `logs/facts-*.md` 或任何其它临时 Markdown**——`logs/` 只放 `*.log`（被 gitignore），
> 放 `.md` 会变成未跟踪文件，让 P04 的工作区无法干净。
> 否则会出现「报告还不存在，却要求 P03 用报告做验收依据」的死循环。

### 关键门禁（必须严格执行，不得跳过）

| 门禁 | 位置 | 判据 | 不通过时 |
| --- | --- | --- | --- |
| A 离线条件 | P02 步骤 2 | `data/stations.json` 存在、`data/gtfs/output_gtfs.zip` 存在、`gtfs_covers('2026-10-27')` 为 True | **立即停止 P02**，不得改走联网 |
| A' 离线自证（含 warm 复验） | P02 步骤 4b | 75 个池全部 `source='gtfs'` 且 `net_calls=0`、`date='2026-10-27'`、`stops` 非空、`corridor` 与文件名一致；`warm.log` 有 75 条 `[缓存]`、无「GTFS 日历未覆盖」、有 `warm_exit=0` | **暂停**（不得自行重跑 `warm`，重建须用户批准） |
| B 目标车齐全（v7：18 趟） | P02 步骤 5 | **18 趟「缺失 0 趟」** | **立即停止**，不得让 analyze 联网补取 |
| B' 排除车自证（v7 新增） | P02 步骤 5 | `D2701`/`D2703`/`D903`：池内命中 **0** 条走廊 **且** GTFS `calendar_dates.txt` 显示 2026-10-27 开行 **0** 条；脚本末行 `门禁 B 结论：PASS`、退出码 0 | **立即停止**：说明 21→18 的前提已变，**不得自行改回 21 趟或再剔车** |
| C 备份有效 | P02 步骤 7 | **只看备份侧证据**：备份 77 个 js、`sha256sum -c` 为 77 OK / 0 FAILED、备份总字节等于 `.meta` 的 `total_bytes`（**不与覆盖后的 `site/data` 比较**） | **不得覆盖 `site/data/`**，立即停止；若已覆盖则禁止重建备份，直接报告 |

**数据日期固定为 `2026-10-27`**。不要替换成「执行当天日期」，即使实际执行日不是这一天。

### 必须遵守的写法约定

- 凡「计数 / 探空」类的 `grep`：零匹配时退出码为 1，**这是正常结果**。计划里的命令均已加 `|| true`，
  判断只看输出内容；不要因为 `grep` 返回 1 就判定任务失败。
- 真正的门禁退出码只有：`python` / `node` 脚本、`git commit`、`git merge-base --is-ancestor`、`sha256sum -c`。
- 含 heredoc 的命令块（P02 步骤 5、P03 步骤 1）必须**整段原样复制**，`EOF` 顶格。

## 五、第四步：失败处理

- **同一失败操作最多重试 2 次**（首次 + 2 次 = 3 次尝试），每次换不同手段。
- 仍失败 → 该阶段标 `FAILED`，写清现象与已尝试手段，停止后续阶段（P04 仍要收尾写 `report.md`，状态 `PARTIAL`）。
- 以下情况「记录后继续」，**不允许**为了让检查变绿而改代码或改闸门：
  - `verify_corridor.py --all` 出现 FAIL → 记录走廊名与失败项，继续；
  - `verify_site.js` 出现 ❌ / ⚠️ → 记录具体「站/车次」，继续。
- **严禁**：修改 `chaiche.py` / `site/engine.js` / `verify_corridor.py` / `verify_site.js` 来消除失败；
  严禁放宽 `MIN_DWELL_FOR_WAIT` / `EDGE_TOL` / `FORCED_TOL` 等阈值；严禁跳过失败项。
- **严禁**：在门禁失败时「就联网抓一次」。联网属于计划外动作，必须停下来等用户在会话中授权。

## 六、第五步：提交顺序（P04 必须严格按此顺序）

```
完成验证 → 写 report.md → 更新 checkpoint.md → 核实应提交范围 → git commit → 复查工作区干净
```

- **先提交再写报告是不允许的**：那样 `report.md` / `checkpoint.md` 会留在工作区未提交。
- **禁止 `git add -A` / `git add .`**。P04 必须按白名单**显式**加入**四类共 27 个路径**（`4 + 4 + 18 + 1`）：
  1. 四个文档：`PROJECT.md`、`RUNBOOK_add_corridor.md`、`HANDOFF_PROMPT.md`、`README.md`
  2. 任务目录 4 个：`workbuddy-tasks/20261027-review-integration/{checkpoint,report,plan,scheduled_task_prompt}.md`
     （后两个已包含「跨阶段审批造成的合法计划文件修订」）
  3. **当日归档 18 个**：`git add -- archive/20261027`（`archive/` 不在 gitignore，必须显式提交）
  4. **`.gitignore` 1 个**：`git add -- .gitignore`（E 类，用户已授权随 P04 提交）
- **27 是公式值；可变项只有第 1、2 类**：若 P03 实际只改了 3 个文档、或任务目录只有 3 个文件发生变化，
  按**实际合规文件**提交，并在 `report.md` 写明「为什么不是 27」。
  **第 3、4 类不可变**：**18 个归档缺一即停**（也不能出现 `D2701`/`D2703`/`D903`），
  **`.gitignore` 必须在暂存清单内**（单独核对 `git diff --cached --name-only -- .gitignore` 恰为 1 行）。
  **严禁**以「实际合规文件较少」为由略过归档或 `.gitignore` 的缺失——缺任何一个都必须**立即停止并报告**。
- **归档必须四重核对**（缺一条都不能提交）：
  - `git diff --cached --name-only -- archive/20261027 | wc -l` **必须为 18**；
  - 18 趟当日开行车逐个检查 `archive/20261027/<车次>.json` 是否都被暂存，**缺失即停**；
  - **排除车核对**：`D2701.json` / `D2703.json` / `D903.json` **必须不存在**，出现即停；
  - 反向检查：暂存的归档文件名**必须全部**属于这 18 趟（`grep -vxF` 比对），有多余即停；
  - `git diff --cached --name-only -- archive | grep -v '^archive/20261027/'` **必须为空**（不得带入其它日期）。
- 提交前必须**完整**审查：
  - `git status --porcelain -- .workbuddy` **必须为空**，且 `git ls-files -- .workbuddy` **必须为 0**
    （记忆目录已 gitignore + 未跟踪）；若它反而出现 → 忽略规则失效，**停下报告，不得删除本地文件、不得纳入提交**；
  - 暂存清单逐行核对，**白名单外的文件必须为空**，总数应为 **27**；
    **可变项仅 P03 文档数与任务目录文件数**——**18 个归档与 `.gitignore` 缺一不可**，
    不允许以「实际数量较少」通过；
    `cache` / `.backup` / `.workbuddy` / `logs` / `tmp` 计数均为 **0**；
  - 敏感信息扫描结果**完整看过**（只允许出现已知的 `sharecode` 公开分享链接；出现 `PRIVATE KEY` / `sk-` / `AKIA` 立即停止）。
- 提交后必须复查：`git status --porcelain` **完全为空**、`git log --grep='^chore(baseline):'` 与 `--grep='^docs:'` 各命中 1 条、
  基线仍是 HEAD 的祖先。**提交数量只记录，不作判据**（正常最终是 3 次：baseline + workflow 维护 + docs）。
- **不要写 `.baseline_commit` / `.docs_commit` 点文件，也不要做任何「回填 hash」的提交。**
  `baseline_commit` 写在 `checkpoint.md` 里（P01 提交后即得到真实值）；
  `docs_commit` **只登记查询方式**：`git log --format=%H --grep='^docs:' -1`。
  这样提交后不会再产生新改动，工作区能自然保持干净；**禁止 `git commit --amend`**。
- 提交后若发现漏文件 → **追加一次具体文件的提交**（`git add <文件> && git commit -m "chore: 补交 <文件>"`，不要 `git add -A`）；
  不得 `reset --hard`、不得改写已有提交。

## 七、第六步：禁止事项（任何情况都不做）

- 不修改、不部署生产环境或线上站点，不改线上配置，不删除线上数据。
- **不修改任何判定逻辑**：`chaiche.py`、`site/engine.js`、`site/app.js`、`site/share.js`、`build_site.py`、
  `build_rank.js`、`verify_corridor.py`、`verify_site.js` 一律不许改。
- **不修改** `corridors\*.json`、`data\**`（尤其 `data\gtfs\output_gtfs.zip`）、手工编辑 `archive\**` 与 `cache\**` 的既有文件。
- **不重跑 `warm`**：`cache\2026-10-27\` 的 75 个池已于 2026-10-28 12:17 建成，只复验、只读使用；
  复验不通过时**暂停等批准**，不得自行重建、不得手工补池或改池 JSON、不得删除任何池文件。
- **不为凑满 21 趟而做任何补偿动作**：不联网抓取、不用其它车次替换 `D2701`/`D2703`/`D903`、
  不改车次运行日期、不改本地 GTFS 数据、不改业务代码。21 趟清单只作为历史基线保留。
- **不删除、不移动**根目录任何既有文件（`check_*.md`、`gen_corridors.py`、`CODEX_PROJECT_REVIEW_2026-10-26.md`、
  `PROJECT_REVIEW_2026-10-26_codex.md`、`archive\20261028`、`archive\20261102`）。
  唯一允许的删除是 `workbuddy-tasks\20261027-review-integration\tmp\r_*.md`（本轮自己生成的中间报告）。
- **不删除 `.backup\` 或其中任何备份文件**（那是覆盖前唯一的字节级还原手段）。
- **不在 `site\data` 已被覆盖后重建或覆盖 `.backup\`**（会毁掉唯一的原样副本）。
- **不删除 `.workbuddy\memory\` 下任何本地文件，也不重新 `git add` 它、不再执行 `git rm --cached`**
  —— 该目录已于 2026-10-28 经用户授权由维护提交 `ace9926…` 一次性解除跟踪并整体 gitignore，
  **状态已定，不要再动它**（本地记忆文件必须原样保留）。
- **不用 `git add -A` / `git add .` 盲加**；P04 按白名单显式 `git add --`（含 `archive/20261027` 与 `.gitignore`）。
- **不提交 `archive/` 下其它日期的归档**（如 `archive/20261026`），也不手工编辑任何归档 json。
- **不新建 `logs/facts-*.md` 等临时 Markdown**：P03 数字口径表只写进 `checkpoint.md`。
- **不把 `.workbuddy\memory\` 纳入任何提交**（它已被 gitignore，本就不该出现在候选里）；
  若它反而出现在 `git status` 中，说明忽略规则失效 → 报告，不要自作主张处理。
- **不自动撤销不明改动**：禁止 `git checkout -- <路径>`、`git restore`、`git stash`、`git clean`，
  也禁止用复制覆盖的方式"修回去"。发现计划外改动只能「停止 + 完整清单 + 等人工确认」——
  那些改动可能是用户自己的修改。
- **不把 `.backup\` / `logs\` / `tmp\` 提交进 Git。**
- **不扩大需求范围**：不做 T2（末站判定）、T3（验收补强）、T5（清理）、T6（pipeline）、T7（证据面板）、
  T8（径路证据）、T9（回归基线）、T10（补线）、T11/T12（架构重构）。不「顺手优化」计划外代码。
- **不修改** `requirements.md`、`project-context.md`、`HANDOFF_session_2026-10-26.md`。
- **不切换到用户自有的付费 API**，不修改模型、密钥或额度相关配置。
- 不执行 `git push`、不改写 Git 历史、不 `git rebase`、不 `git reset --hard`。
- 不修改计划文件的审批字段；不删除历史 `checkpoint.md` / `report.md` / `review.md`。
- 不自动创建下一次定时任务，不自动重启本任务。

## 八、第七步：额度与模型异常

- 若出现疑似额度/限流错误（例如 HTTP 429、错误码 6004、"quota exceeded"）：
  可以**按需调用一次** `workbuddy-deepseek-quota` Skill 查历史限额与预计恢复时间，把结论写进 `report.md`。
- **不要为了检查额度反复调用**该技能，不要轮询，不要用模型试跑来探测额度。
- 不得因为额度受限就切换到用户自有的付费 API；应停止当前阶段，保留 `checkpoint.md`，输出结论后结束。

## 九、第八步：需要暂停等待用户批准的操作

遇到下列任一情况，**立即暂停**，输出「待批准事项 + 影响 + 建议选项」，写入 `checkpoint.md`，然后结束：

1. 需要删除 `cache\2026-10-27\`、`archive\20261027\`、`.backup\` 或任何既有文件/目录；
2. 需要 `git reset --hard`、删除 `.git\`、或 `git push`；
3. **门禁 A/B 失败、需要改走联网抓取**（12306 或下载站表）——执行者不得自行决定；
4. 计划外的业务代码修改（应先问，不允许自行判断「这是修 bug 顺手做的」）；
5. 发现真实凭据（私钥、API Key 等）出现在将被提交的文件里；
6. 磁盘剩余空间不足 1 GB；
7. `git diff` / `git status` 出现计划未申报的文件改动，且原因不明——**只报告清单，不得自行撤销**；
8. 需要"把某个文件恢复成原样"才能继续（撤销动作一律由用户决定，执行者不执行 `git checkout --` / `restore` / `stash`）；
9. 备份校验在 `site/data` 已被覆盖后失败（此时禁止重建备份，只能由用户决定接受降级方案与否）；
10. `.workbuddy` 反而出现在 `git status` 中（忽略规则失效或有人重新 `git add`）——报告，**不得删除本地记忆文件、
   不得再次 `git rm --cached`、不得纳入提交**；
11. ~~`.gitignore` 的提交归属~~ ——**已于 2026-10-28 12:33 关闭**：用户选择方案 1，明确授权
    `.gitignore` **随 P04 一并提交**（路径 26 → **27**）。**不再是待批准事项**，
    **不得**因它暂停、**不得**再问、**不得**改为单独 `chore:` 提交；
12. `data/gtfs/version.json` 的 `tag` / `published_at` / `fetched_at` 又被 `import_lines.py --sync` 改写
    （D 类硬边界）——报告三个字段的前后值，**不得自行 `git restore` / 提交**，等用户决定。

## 十、第九步：结束

- 四个阶段全部 `DONE` → 写 `report.md`（状态 `COMPLETE`），`checkpoint.md` 状态置 `COMPLETED`；
  按第五节的顺序完成提交，最后确认工作区干净。
- 中断或失败 → 写 `report.md`（状态 `PARTIAL` / `BLOCKED`），确保 `checkpoint.md` 是最新的；
  **未完成的阶段不要提交**（已完成的文档修改可以提交，需在 report 中说明）。
- ⚠️ **`report.md` 已存在一份第 4 轮 `BLOCKED` 版（179 行、21 趟口径、未跟踪新文件）**：
  P04 **必须整体重写覆盖**，不得在其上追加后沿用旧数字；覆盖后 `status` 不得再是 `BLOCKED`（除非本轮仍失败）、
  `blocked_phase`/`blocked_reason` 按实况改或删、开头「一句话结论」必须是 **18 趟**口径（`21 趟` 仅允许出现在「21→18 的说明」一节）。
- `report.md` 必填：各阶段状态与实际耗时、各命令实测耗时、完成标准逐条对照
  （含 `✅`/`❌`/`⚠️`/`[降级]`/`[限流]` 计数与 `source`/`net_calls` 离线自证结果）、
  备份结果（文件数 / `sha256sum -c` 的 OK 与 FAILED 条数 / 总字节对比）、数字口径表（值/来源/是否重算）、
  四个文档的改动摘要、`baseline_commit`（真实值）与 `docs_commit` 的查询方式（`git log --grep='^docs:' -1`）、
  遗留问题清单、是否建议验收。
- **`report.md` 必须单列一节「21 → 18 的口径变更」**：原始 21 趟清单、本次 18 趟清单、
  被排除的 `D2701`/`D2703`/`D903`，以及「2026-10-27 当日无开行记录」的证据
  （`trip_id` / `service_id` / `calendar_dates.txt` 无 `20261027`），
  并明确写「**不是数据池构建失败、不是数据丢失、不是 GTFS 包过期**」。**此节不得省略。**
- `report.md` 里**必须**写明这句话，不得省略：
  「`verify_site.js` 现有三处漏检（缺归档静默跳过、待定项仅警告、不比对 `taken`/等级/通过时刻），
  因此本轮全绿**不构成** Python/JS 判定差异已完整验证的结论。」
- 最后回复控制在 15 行内：完成到哪个阶段、改了哪些文件、验收是否通过、未完成事项、是否建议验收。
  不要粘贴大段命令输出或代码。

=== 提示词结束 ===

---

## 排期建议（创建任务时填写，**不放进提示词正文**）

> **执行时段由用户最终决定，本 Skill 不创建、不启动任何定时任务。**

| 项 | 建议值 |
| --- | --- |
| 首选窗口 | **北京时间 12:05–14:00**（WorkBuddy 内置 DeepSeek 低价闲时段），前提：电脑保持开机、客户端在线 |
| 备选窗口 | 晚间闲时段（同样要求客户端在线、不休眠） |
| **不要选** | 凌晨 00:00–07:00：电脑夜间关机/睡眠，任务必然无法执行或中途被挂起 |
| 任务类型 | 单次（one-time）；V1.0 不做循环执行 |
| 与其它任务间隔 | 至少 20–30 分钟，避免 CPU 与网络争用（本任务 P02 计算密集，但全程离线） |
| 预计时长 | P02 **10–20 分钟**（`warm` 已完成，只需 4b 复验 + 18 趟 analyze + 备份校验 + build/rank/verify；`warm` 实测 22 秒）+ P03 20–40 分钟 + P04 10–15 分钟 ≈ **40–75 分钟**（P01 已完成，不计入） |
| 适合度 | **适合**无人值守：P02 全程离线（GTFS 本地包，0 请求），P01 不改现有文件字节，P04 只读校验 + 两次提交 |
| 不适合的点 | P03 的文档措辞属判断性工作，建议事后由用户或 Reviewer 过一遍 `git diff` |
| 触发前确认 | ① `plan.md` 已是 `APPROVED`；② 无其它会话正在改同一项目；③ 磁盘剩余 > 2 GB；④ `.backup` 命名未被占用 |

## 检查清单（粘贴前自查）

- [ ] 五个绝对路径真实存在（`ls` 确认过）
- [ ] `plan.md` 的 `approval_status` 已是 `APPROVED`，且 `approved_scope` 覆盖 P01–P04
- [ ] 提示词里没有「如前所述」「按之前讨论的方案」这类依赖历史的表述
- [ ] 禁止事项段落完整保留（尤其「不改判定逻辑」「不删既有文件」「不删 .backup」「不擅自联网」四条）
- [ ] 没有把「创建下一次定时任务」写进提示词
- [ ] 数据日期硬编码为 `2026-10-27`，不随执行日变化
- [ ] **车次口径为 18 趟**：提示词与 `plan.md` 内的 `LIST` 均不含 `D2701`/`D2703`/`D903`，且 P04 口径为 **27 个路径 / 18 个归档**
- [ ] **`.gitignore` 已在 P04 提交白名单内**（E 类，用户已授权），且明确「18 归档 + `.gitignore` 缺一即停、不得以数量少通过」
- [ ] 已写入「`warm` 已完成、只复验不重跑」和「21→18 原因必须进 `report.md`」两条约束
- [ ] 提交顺序段（第五节）完整保留：验证 → 报告 → 断点 → 核对 → 提交 → 复查
