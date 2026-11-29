/* 采集「对外基线」机器可读数字：全库逐趟跑 E.analyze()，口径与 PROJECT.md §3.3 对齐。
 *
 * 为什么单独做这个工具：§3.3 的旧数字是 2026-11-02 手工汇总的快照，采集过程不可复现。
 * 2026-11-06 A 方案改了判定、vmax 解耦后又写回 29 条候选，结论数字会变，
 * 需要「同一套方法」分别跑旧口径与新口径，才能做真正可比的双口径基线。
 *
 * 零依赖（只用 Node 内置 fs/path）；纯读，不写项目数据，只输出一份 JSON。
 *
 * 用法（工作目录为项目根）：
 *   node tools/collect_baseline.js --out data/baseline_new.json --label 新口径
 *   node tools/collect_baseline.js --data tmp/backup_20261106_1119/site_data \
 *        --engine tmp/backup_20261106_1119/engine.js \
 *        --out data/baseline_legacy.json --label 旧口径
 */
'use strict';

const fs = require('fs');
const path = require('path');
const ROOT = path.dirname(__dirname);

function arg(name, dflt) {
  const i = process.argv.indexOf('--' + name);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : dflt;
}
function abs(p) { return path.isAbsolute(p) ? p : path.join(ROOT, p); }

const dataDir = abs(arg('data', 'site/data'));
const enginePath = abs(arg('engine', 'site/engine.js'));
const outPath = abs(arg('out', 'data/baseline_snapshot.json'));
const label = arg('label', '未标注口径');

global.window = {};
require(path.join(dataDir, 'rail.js'));
// 2026-11-29 Step 1 修复：补载 route_evidence.js，与浏览器/verify_site.js 保持 C2-B-GEO 同口径
const evPath = path.join(dataDir, 'route_evidence.js');
if (fs.existsSync(evPath)) {
  require(evPath);
} else {
  console.warn('[警告] 缺 route_evidence.js：基线统计未启用 C2-B-GEO 径路排除');
}
const DATA = global.window.RAIL_DATA;
const E = require(enginePath);

// 车次池按走廊拆包，浏览器按需加载；Node 侧要一次全载。
for (const f of fs.readdirSync(dataDir)) {
  if (/^pool_.*\.js$/.test(f)) require(path.join(dataDir, f));
}
const pools = global.window.RAIL_POOLS || {};
let loaded = 0;
for (const k of Object.keys(DATA.corridors)) {
  if (pools[k]) {
    DATA.corridors[k].trains = pools[k].trains;
    DATA.corridors[k].ext = pools[k].ext;
    DATA.corridors[k].medF = pools[k].medF || null;
    DATA.corridors[k].medR = pools[k].medR || null;
    loaded++;
  }
}
if (!loaded) {
  console.error('没找到任何车次池：' + dataDir);
  process.exit(1);
}

const t0 = Date.now();
const keys = Object.keys(DATA.corridors).filter(k => DATA.corridors[k].trains);
const allCodes = new Set();
const stationNames = new Set();
let poolEntries = 0, stationRows = 0;
let runs = 0, okRuns = 0;
let nHits = 0, nWeak = 0, nTaken = 0, nTakenWeak = 0;
let lowConfProf = 0, lowConfMarked = 0, cutoverExc = 0;
const pairSet = new Set();          // 「站|被踩车」去重
const pairConfirmed = new Set();    // 其中至少一条确认越行
const takenStationSet = new Set();  // 发生越行的「走廊|站」

for (const key of keys) {
  const cor = DATA.corridors[key];
  const codes = Object.keys(cor.trains);
  poolEntries += codes.length;
  codes.forEach(c => allCodes.add(c));
  const sts = cor.stations || [];
  stationRows += sts.length;
  sts.forEach(s => stationNames.add(s.name));

  if (cor.profP90 !== null && cor.profP90 !== undefined && cor.profP90 > 5) lowConfProf++;
  if (cor.lowConf) lowConfMarked++;
  if (cor.cutoverException) cutoverExc++;

  for (const code of codes) {
    runs++;
    let r;
    try { r = E.analyze(code, DATA, key); } catch (e) { continue; }
    if (!r || !r.ok) continue;
    okRuns++;
    const hits = r.hits || [], weak = r.weak || [];
    const taken = r.taken || [], takenWeak = r.takenWeak || [];
    nHits += hits.length;
    nWeak += weak.length;
    nTaken += taken.length;
    nTakenWeak += takenWeak.length;

    // 「车×站」以被踩车为主键，跨走廊重复时按 站|车 去重（与 build_rank.js 同口径）
    for (const t of taken.concat(takenWeak)) {
      const mk = t.station + '|' + code;
      pairSet.add(mk);
      takenStationSet.add(key + '|' + t.station);
    }
    for (const t of taken) pairConfirmed.add(t.station + '|' + code);
  }
}

// 几何覆盖：build_site.py 把 geo_stats.json 打包进 rail.js 的 geo 字段。
const geo = DATA.geo || {};
const files = {};
let totalBytes = 0;
for (const f of fs.readdirSync(dataDir)) {
  const p = path.join(dataDir, f);
  if (!fs.statSync(p).isFile()) continue;
  const b = fs.statSync(p).size;
  totalBytes += b;
  if (f === 'rail.js' || f === 'rank.js') files[f] = b;
}

const out = {
  label: label,
  generated_at: new Date().toISOString(),
  data_dir: path.relative(ROOT, dataDir).replace(/\\/g, '/'),
  engine: path.relative(ROOT, enginePath).replace(/\\/g, '/'),
  builtAt: DATA.builtAt,
  corridors: keys.length,
  pools_loaded: loaded,
  pool_entries: poolEntries,
  unique_trains: allCodes.size,
  station_rows: stationRows,
  unique_station_names: stationNames.size,
  official_lines: Object.keys(DATA.lineSta || {}).length,
  runs_scanned: runs,
  runs_judged: okRuns,
  // 判定事件：两种视角都留，供报告按 §3.3 的「事件结论构成」口径挑选
  events: {
    hits_confirmed: nHits,
    weak_pending: nWeak,
    hits_plus_weak: nHits + nWeak,
    taken_confirmed: nTaken,
    taken_weak: nTakenWeak,
    taken_plus_takenWeak: nTaken + nTakenWeak
  },
  overtake_pairs_all: pairSet.size,
  overtake_pairs_with_confirmed: pairConfirmed.size,
  raw_overtaken_records: nTaken + nTakenWeak,
  stations_with_overtake: takenStationSet.size,
  low_conf_by_prof_residual: lowConfProf,
  low_conf_page_marked: lowConfMarked,
  cutover_exception_corridors: cutoverExc,
  geo: geo,
  data_size: { rail_js_bytes: files['rail.js'] || 0, rank_js_bytes: files['rank.js'] || 0,
               total_bytes: totalBytes },
  elapsed_sec: (Date.now() - t0) / 1000
};

fs.mkdirSync(path.dirname(outPath), { recursive: true });
fs.writeFileSync(outPath, JSON.stringify(out, null, 2) + '\n', 'utf8');
console.log('[' + label + '] 走廊 ' + out.corridors + ' / 池 ' + out.pool_entries +
  ' / 判定 ' + out.runs_judged + ' / 事件(hits+weak) ' + out.events.hits_plus_weak +
  ' / 确认 ' + out.events.hits_confirmed + ' / 待定 ' + out.events.weak_pending +
  ' / 车×站 ' + out.overtake_pairs_all + '，耗时 ' + out.elapsed_sec.toFixed(1) + 's');
console.log('→ ' + path.relative(ROOT, outPath).replace(/\\/g, '/'));
