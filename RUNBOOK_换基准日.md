# 换基准日 SOP（可重复执行）

> 适用：车次包（`data/gtfs/output_gtfs.zip`）有新版，要把全库图定时刻切到新基准日。
> 首次写成 2026-11-02（为 11-05 切换准备）；11-02 补入「§3 定基准日」并改示例日为 11-08。
> **每一步都验过命令能原样粘贴。**
>
> 总耗时：下载 30–60 分钟（网络限速）＋ 重建 2–3 小时（可无人值守）。
> 唯一必须你在场的是下载那一步——机器休眠就得重来。

## 0. 先记住三条

1. **换包不能只换**。新包会漏掉仍在运行的车次（11-01 复盘的「同号不售票」那批），
   必须走并集：`--extra-gtfs <旧包>`，新包为主、旧包只补新包里完全没有的车次号。
2. **旧包必须先备份**。`feed_sync.py --download` 是 `os.replace` 直接覆盖，没有备份。
3. **别在旧日期缓存上做实验**。全部建到新日期的 `cache/<新日期>/`，旧缓存留着可回退。

## 1. 查有没有新包（1 次 API 请求，秒回）

```bash
cd C:/Users/nuansediao/chaiche
python chaiche.py sync --feed
```

看输出里的 `feed_version` 和本地 zip 的下载时间。与 `data/gtfs/feed.json` 里的
`feed_version` 相同就说明没新版，到此为止。

## 2. 备份旧包 → 下载新包

```bash
# 记下当前 feed_version（下面用 <old> 代指，如 20261025）
python -c "import json;print(json.load(open('data/gtfs/feed.json'))['feed_version'])"

# 备份（61 MB，几秒）
cp data/gtfs/output_gtfs.zip data/gtfs/output_gtfs_<old>.zip

# 下载（约 30–60 分钟，别让机器睡）
python chaiche.py sync --feed --download
```

下载完 `data/gtfs/feed.json` 的 `feed_version` 会变成新的。

## 3. 定基准日（自动挑车最多的一天，1 秒）

**不要用「今天」。** 今天可能是工作日，开行的车比周末少几百个号；页面是单日快照，
基准日选通勤日等于白白少查几百趟车。按判据挑：

```bash
python tools/pick_day.py --top 10
```

- **stdout 最后一行就是基准日**（`YYYY-MM-DD`），明细走 stderr：前 10 个候选日、
  各自的「走廊内可查车次号数」和「全网趟数」。
- 判据是 **走廊内停 ≥2 站的车次号去重计数**——页面只呈现走廊内的车，
  一趟车在走廊里只擦两站进了池也判不出越行，所以不比「全网趟数」。
- 只在 `feed_start ~ feed_end` 覆盖期内挑，默认从今天起算（`--from 2026-11-01` 可改）。
  扫 79 天 0.5 秒，单趟车的走廊命中数只算一次再按 `service_id` 聚合，不是逐日全表扫。
- 并列时依次比：走廊车次号多 → 全网趟数多 → 日期更早。
- 命令报错、或提示「今天已超出车次包覆盖期」→ 说明包该换了，**别硬定日期**。

2026-11-02 实测（包 `20261101`，覆盖 10-17 ~ 01-19）：最优 **11-08 周日 9,390 号**，
次优 11-06 周五 9,331、11-15 周日 9,274；周一 11-02 只有 8,994。周末普遍比工作日多 300–400 号。

### 3.1 切换期硬约束（2026-11-06 补）

**过渡期基准日不得跨越切换点，且切换前不主动换基准日。**

国铁 2026 版《列车车次编排规定》分两批改车次字头：11/25 00:00 第一批（普速/货运），
12 月下旬第二批（G/D/C 动车组）。`pick_day.py` 的判据是「走廊内车次号去重计数」，
恰恰是改号期最不稳的指标；而车次包日历窗口覆盖到次年 1 月，自动挑日很容易一次跨过两个切换点，
把全库从「纯旧号世界」直接切成混合/新号世界。

- 门禁已硬拦：每日 09:30 任务的第 3.5 步会跑
  `tools/check_cutover_guard.py --zip data/gtfs/output_gtfs.zip --date <D>`，
  `<D> ≥ 2026-11-25` 或 `≥ 2026-12-20` 即退出码 2、停止重建。
- 人工换日同样遵守：切换期内保持 11-08 旧号基准日，等 `2026-11-06_A方案裁决与落地路径_v01.md`
  与 `RUNBOOK_A方案落地.md` 的启用步骤走完再换。
- 需要跨切换点重建时，必须先按停站指纹做新旧车次消歧，再走并集（见 `RUNBOOK_A方案落地.md`）。

### 3.2 2026-12-28 第二批动车字头改革与 2027 Q1 调图切换清单（2026-12-10 补）

> **状态**：三处代码小雷（`build_rank.js`、`tools/audit_long_dwell.js`、`site/app.js` 兼容 `X/G/T/K/D/C/S`）已于 2026-12-10 提前修完。**切数据动作等到 12-28 之后再执行，切之前不要动当前 `2026-11-27` 干净快照。**

#### 必须避开的 2 条红线

1. **严禁基准日落在 12-28 窗口内（防 18 天活跃并集混入旧图）**：
   - `chaiche.py` 默认取 `[day - 3, day + 14]`（18 天）活跃图定并集；12306 提前 15 天放票，12 月 14 日起上游 GTFS 包就会同时混进 12-27 旧图与 12-28 新图。
   - **正确基准日**：等上游放出 12-28 后的稳定新包（约 12-29～01-03），基准日必须满足 **`day - 3 >= 2026-12-28`**，直接选 **`2027-01-01` 或 `2027-01-03`**（周末优先），确保 18 天窗口 100% 落在新图内。
2. **首次切 12-28 新图严禁挂旧包 `--extra-gtfs`**：
   - `chaiche.py` 中的 `_extra_code_blocked()` 仅拦截第一批普速旧号，**挡不住第二批改了号的旧 `G/D` 车次**；且 12-28 同步执行 2027 Q1 大调图，停站与时刻均有变化，挂 12-28 前的旧包并集会导致新旧车次同池互踩。
   - **正确建池方式**：首次切换**只用新包单包建池**（不传 `--extra-gtfs`），待 1 月中旬再次日常更新时，才用同属 12-28 新图体系的新旧包做并集。

#### 切完新图后的 3 件收尾核对

1. **抓第二批新旧车次对照表**：运行 `python tools/fetch_train_prefix_map.py`，更新 12306 新旧号映射，确保前端搜旧动车车次号能自动提示/跳转新号。
2. **检查年底新开通线路**：核对最新 `lines.json` 与上游站表，排查年底新开通高铁线是否需要按 `RUNBOOK_add_corridor.md` 新增走廊。
3. **复核固定回归与页面示例**：
   - 复核 `regress_c24.py`（49 条回归样本）与 `check_c30.py`（G54 实拍锚点）是否被 Q1 调图改号或改停站；
   - 复核首页快捷示例车次（`G12 / G10 / G8`）在新图中是否仍存在且有正常越行记录。
   - 发布上线时记得同步触发 GitHub Pages 部署。

## 4. 并集建池验证（三条走廊，5–10 分钟）

**这一步是换全库之前唯一的门禁**：证明「并集补 N 趟」是合理的量级，而不是把副包当主包读。

```bash
python tools/verify_union.py --date 2026-11-08 \
    --extra data/gtfs/output_gtfs_<old>.zip \
    --corridors jinghu jiaoji ningtong
```

输出形如：

```
走廊                   站数       单包       并集      并集补
jinghu               23      802      806        4   gtfs+extra
```

判读：

- **并集 ≥ 单包**：必须成立，否则说明副包读错或日期对不上。
- **并集补** 应远小于池规模（京沪实测 +4）。若并集补 ≈ 池规模，是副包被当主包读了；
  若并集补 = 0，可能新包确实没漏车，也可能副包路径写错，先用 `--dry-run` 看命令。
- 三条都过 → 可以全量重建。

## 5. 全量重建 109 条（2–3 小时，可无人值守）

```bash
PY=~/.workbuddy/binaries/python/versions/3.13.12/python.exe
for k in $(ls corridors/*.json | xargs -n1 basename | sed 's/\.json$//'); do
  $PY chaiche.py warm $k --from-gtfs --date 2026-11-08 \
      --extra-gtfs data/gtfs/output_gtfs_<old>.zip
done
```

先跑一条验一下命令通不通（`jinghu` 约 1 秒），再开整批。
缓存里会记 `source: "gtfs+extra"`，事后可分辨哪条池走过并集。

## 6. 验收（约 5 分钟）

```bash
$PY verify_corridor.py --all --date 2026-11-08 | tail -3
```

必须 `0 条有失败项`。有失败就按 `RUNBOOK_add_corridor.md` 的失败处置来，
**不要改判定层让它变绿**。

再跑一次**固定回归样本**（来源 `EVIDENCE.md` §六，外部实拍已核）：

```bash
$PY chaiche.py analyze G54 --date 2026-11-08 | grep "中间站"
```

期望：`中间站 2 个｜踩 5 趟（5 站）｜被踩 0 趟（0 站）｜待定 0 站`，且 5 条等级为
B/B/B/A/B（枣庄/曲阜东/泰安/德州东/沧州西）。换了基准日后条数可以变，**等级结构不该变**；
若某条从 B 掉到 C 或消失，先查是不是 C-28 的余量门槛被动过（`CONTRACT.md` C-30）。

## 7. 重算几何覆盖 → 重编数据包 → 重算榜单

**顺序不能换**：`build_site.py` 会读 `data/geo_stats.json`，所以先刷它。

```bash
$PY tools/geo_stats.py --date 2026-11-08      # 写 data/geo_stats.json
$PY tools/build_route_evidence.py --day 2026-11-08 --jobs 5   # 径路证据，见 7.1
$PY build_site.py 2026-11-08                  # 写 site/data/rail.js + pool_*.js
node build_rank.js                            # 写 site/data/rank.js
```

### 7.1 径路证据必须跟着池日期重建（C2-B-GEO）

`data/route_evidence.json` 的 `meta.data_day` **必须等于池日期**，否则
`chaiche.route_excluded()` 与 `engine.routePairs()` 双端都 `return`——
几何否决**静默失效**。这个条件 2026-11-24 才加上门禁：证据停在 2026-10-27、
池跑到 11-23，整块逻辑失效近四周而 110 走廊验收 / 41 趟对账 / 冒烟全绿。

- 生成：`$PY tools/build_route_evidence.py --day <池日期> --jobs 5`（110 走廊，约 10 分钟）
- 观测：`build_site.py` 把 `evidenceDay` / `evidenceFresh` 写进 `rail.js`；
  证据过期时构建会打印 `[警告] 径路证据过期`，但**不中止**
- 卡口：`node verify_site.js` 在证据日 ≠ `builtAt` 时直接退出 1
  （现场应急可加 `--allow-stale-evidence`，输出会写明口径已降级）

证据键数量会随判据演进大幅变化，不是回归：2026-10-30 那版 735 键是 11-06
A 方案 / C-21 之前的口径；2026-11-23 重算只有 14 键，因为 C-21 把大量
「通过式越行」从 C 升成了 B（A/B 永不被几何否决）。

该步已内置进「踩车数据自动跟进」每日任务（2026-11-24 加，排在其第 7 步，
与本文 §7 同序：`geo_stats` → `build_route_evidence` → `build_site`）。
任务里生成后做一次只读自查（打印 `data_day` / `feed_version`），不符即停、
不进 `build_site`；也不许用 `--allow-stale-evidence` 放过第 9 步的证据日核对。

## 8. 重跑归档 → 两端对账

```bash
for c in $(ls archive/20261027 | sed 's/\.json$//'); do
  $PY chaiche.py analyze $c --date 2026-11-08 --quiet --out tmp/r_$c.md
done

node verify_site.js      # 自动扫 archive/*/ 里 date == builtAt 的车次，不用手敲
```

`verify_site.js` 现在会自己找同日期归档，41 趟全覆盖。输出必须以「全部通过」结束。

## 9. 刷新三份基线数字（别拿旧快照对比）

```bash
node tools/scan_gaps.js  --out tmp/gaps_<new>.json  --top 6    # 缺口三分类
$PY  tools/low_conf.py                                        # 低置信走廊
node tools/scan_weak.js  --out tmp/weak_<new>.json  --per 6    # 确认/待定
node tools/smoke_render.js                                    # 页面渲染冒烟
```

变化是**因为换了一天**还是**因为代码改了**，必须能分清：
把新旧两组数字并排记进改动说明，不要只留一个。

## 10. 发布

回「发布」→ 走 `workbuddy_sites_deploy`，链接不变。
发布前确认 `site/data/rail.js` 的 `builtAt` 已是新日期。

## 附：回退

旧缓存和旧包都还在：

```bash
# 换回旧包
cp data/gtfs/output_gtfs_<old>.zip data/gtfs/output_gtfs.zip
# 用旧日期重编
$PY build_site.py 2026-10-27 && node build_rank.js
```

发布是按目录整体覆盖，重编后重新发布即回到旧版。
