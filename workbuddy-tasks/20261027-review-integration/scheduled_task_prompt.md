# scheduled_task_prompt.md

> **用法**：把 `=== 提示词开始 ===` 与 `=== 提示词结束 ===` 之间的内容**整段**复制到 WorkBuddy 表单的「提示词」里。
> 这段提示词在**没有本次规划会话上下文**的环境中执行，因此自带全部路径与规则。
> 只用于**单次任务**；本工作流 V1.0 不允许自动创建下一次定时任务。
>
> **版本**：v3（2026-10-27 18:52），随 `plan.md` v3 同步修订。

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
   `git rev-list --count HEAD` = 1 只说明「在 P01 之后、P04 之前」，不是任何阶段失败的证据。

   逐阶段复验（证据组合，缺一不可）：

   | 阶段 | 复验方法 |
   | --- | --- |
   | P01 | `git log --grep='^chore(baseline):'` 恰好 1 条 **且** `checkpoint.md` 的 `baseline_commit` 与之相同（hash 可 `git log` 现查）**且** `git cat-file -e <hash>^{commit}` 成功 **且** `git merge-base --is-ancestor <hash> HEAD` 为 0 **且** `git status --porcelain` 里**只允许**出现 `workbuddy-tasks/20261027-review-integration/checkpoint.md` |
   | P02 | `cache/2026-10-27` 75 个 **且** `warm.log` 有 75 条 `[缓存]`、无「GTFS 日历未覆盖」、`source/net_calls` 离线自证通过 **且** `archive/20261027` 21 个、`analyze.exit` 21 个 `exit=0` **且** 备份侧证据齐（77 个 js、`sha256sum -c` 77 OK/0 FAILED、字节数等于 `.meta`）**且** `site/data/*.js` 77 个、`builtAt` 均为 `2026-10-27` |
   | P03 | `git diff --name-status` 显示四个 `.md` 已改 **且** 计划 P03 步骤 6 的四条 grep 自检输出符合预期 **且** 数字口径表在**阶段记录**（`checkpoint.md` 的 P03 小节或 `logs/facts-2026-10-27.md`）里可追源（此时**不要求** `report.md` 存在） |
   | P04 | `logs/final_verify_*.log` 存在且末行符合预期 **且** `report.md` 含全部要素与「全绿≠完整验证」声明 **且** `git log --grep='^docs:'` 命中 **且** `git status --porcelain` **完全为空** |

3. 复验通过则标记 `DONE` 并跳过；不通过则重做该阶段。本次起点 = 最小的未完成阶段。

## 四、第三步：分阶段执行

严格按 **P01 → P02 → P03 → P04** 顺序。每个阶段：

1. **只修改计划中该阶段「修改范围」列出的文件/目录**，不碰其它任何文件。
2. 按计划里的完整命令执行。**注意：每次工具调用都是独立进程，`cd` 与 shell 变量不跨调用保留**，
   所以每个命令块都自带 `cd` 与 `PY` / `NODE` / `LOG` / `TMP` / `BK` / `LIST` 定义，照抄即可。
3. 执行该阶段「完成标准」检查，**保留真实日志**到 `logs/`（不要 `> /dev/null`）。
4. **立刻**更新 `checkpoint.md`：阶段状态、实际改动文件、命令、检查结果、下一阶段、更新时间、实测耗时。
5. 然后才进入下一阶段。

> **P03 不要创建 `report.md`**：那时的数字口径表先写进 `checkpoint.md` 的「P03 阶段记录」小节
> （或 `logs/facts-2026-10-27.md`），由 P04 步骤 4 统一汇总成正式 `report.md`。
> 否则会出现「报告还不存在，却要求 P03 用报告做验收依据」的死循环。

### 关键门禁（必须严格执行，不得跳过）

| 门禁 | 位置 | 判据 | 不通过时 |
| --- | --- | --- | --- |
| A 离线条件 | P02 步骤 2 | `data/stations.json` 存在、`data/gtfs/output_gtfs.zip` 存在、`gtfs_covers('2026-10-27')` 为 True | **立即停止 P02**，不得改走联网 |
| A' 离线自证 | P02 步骤 4 | 75 个池全部 `source='gtfs'` 且 `net_calls=0`，`warm.log` 无「GTFS 日历未覆盖」 | **立即停止** |
| B 目标车齐全 | P02 步骤 5 | 21 趟「缺失 0 趟」 | **立即停止**，不得让 analyze 联网补取 |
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
- 提交前必须**完整**审查待提交清单（`git diff --cached --name-status`，不截断），并确认：
  - `cache` / `.backup` / `logs` / `tmp` 的待提交计数均为 **0**；
  - 敏感信息扫描结果**完整看过**（只允许出现已知的 `sharecode` 公开分享链接；出现 `PRIVATE KEY` / `sk-` / `AKIA` 立即停止）；
  - 清单里没有计划外文件。
- 提交后必须复查：`git status --porcelain` **完全为空**、`git log --grep='^chore(baseline):'` 与 `--grep='^docs:'` 各命中 1 条、
  基线仍是 HEAD 的祖先。**提交数量只记录，不作判据**（正常就是 2 次）。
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
- **不删除、不移动**根目录任何既有文件（`check_*.md`、`gen_corridors.py`、`CODEX_PROJECT_REVIEW_2026-10-26.md`、
  `PROJECT_REVIEW_2026-10-26_codex.md`、`archive\20261028`、`archive\20261102`）。
  唯一允许的删除是 `workbuddy-tasks\20261027-review-integration\tmp\r_*.md`（本轮自己生成的中间报告）。
- **不删除 `.backup\` 或其中任何备份文件**（那是覆盖前唯一的字节级还原手段）。
- **不在 `site\data` 已被覆盖后重建或覆盖 `.backup\`**（会毁掉唯一的原样副本）。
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
9. 备份校验在 `site/data` 已被覆盖后失败（此时禁止重建备份，只能由用户决定接受降级方案与否）。

## 十、第九步：结束

- 四个阶段全部 `DONE` → 写 `report.md`（状态 `COMPLETE`），`checkpoint.md` 状态置 `COMPLETED`；
  按第五节的顺序完成提交，最后确认工作区干净。
- 中断或失败 → 写 `report.md`（状态 `PARTIAL` / `BLOCKED`），确保 `checkpoint.md` 是最新的；
  **未完成的阶段不要提交**（已完成的文档修改可以提交，需在 report 中说明）。
- `report.md` 必填：各阶段状态与实际耗时、各命令实测耗时、完成标准逐条对照
  （含 `✅`/`❌`/`⚠️`/`[降级]`/`[限流]` 计数与 `source`/`net_calls` 离线自证结果）、
  备份结果（文件数 / `sha256sum -c` 的 OK 与 FAILED 条数 / 总字节对比）、数字口径表（值/来源/是否重算）、
  四个文档的改动摘要、`baseline_commit`（真实值）与 `docs_commit` 的查询方式（`git log --grep='^docs:' -1`）、
  遗留问题清单、是否建议验收。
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
| 预计时长 | P01 5–10 分钟 + P02 20–35 分钟（含备份与校验）+ P03 20–40 分钟 + P04 10–15 分钟 ≈ **55–100 分钟** |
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
- [ ] 提交顺序段（第五节）完整保留：验证 → 报告 → 断点 → 核对 → 提交 → 复查
