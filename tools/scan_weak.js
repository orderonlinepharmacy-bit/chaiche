// 全库待定事件扫描：按原因分类，抽具体案例，供人工裁决。
// 用法: node tools/scan_weak.js [--out tmp/weak.json] [--per 8]
'use strict';
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');

global.window = {};
require(path.join(ROOT, 'site', 'data', 'rail.js'));
const DATA = global.window.RAIL_DATA;
const E = require(path.join(ROOT, 'site', 'engine.js'));
for (const f of fs.readdirSync(path.join(ROOT, 'site', 'data'))) {
  if (/^pool_.*\.js$/.test(f)) require(path.join(ROOT, 'site', 'data', f));
}
const pools = global.window.RAIL_POOLS || {};
for (const k of Object.keys(DATA.corridors)) {
  if (pools[k]) { DATA.corridors[k].trains = pools[k].trains; DATA.corridors[k].ext = pools[k].ext; }
}

const argv = process.argv.slice(2);
const per = (() => { const i = argv.indexOf('--per'); return i >= 0 ? parseInt(argv[i + 1], 10) : 8; })();
const outPath = (() => { const i = argv.indexOf('--out'); return i >= 0 ? argv[i + 1] : null; })();

// 原因归类（按优先级取第一个命中的标签）
// 按「导致待定的主因」分桶。cross_line_long_stop 只是信息标签（说明停站方在本线末端），
// 不构成待定理由，放到最后，避免把贴边/双停类误标成「跨线长停」。
const BUCKETS = [
  ['cross_line_yard', '同站不同线（已按 C-24 排除，正常应为 0）'],
  ['dual_stop_long', '双长停（已按 C-25 排除，正常应为 0）'],
  ['anchor_uncertain', '位置交换成立但具体站不确定（forced）'],
  ['zero_dwell', '0 分停站（无法区分技术停车与时刻缺失）'],
  ['dual_stop', '双停（通过方也停 1–4 分）'],
  ['edge_touch', '通过时刻与窗口边界同刻'],
  ['edge_inside', '贴窗口内边界'],
  ['edge_outside', '窗口外容差内候补'],
  ['cross_line_long_stop', '（信息）停站方在本线末端'],
];
function bucketOf(tags) {
  for (const [k, name] of BUCKETS) if (tags.indexOf(k) >= 0) return k;
  return 'other';
}

const counts = {}, byCor = {};
const confirmed = new Set();
const samples = {};
const seen = new Set();
let total = 0, weakTotal = 0;

for (const key of Object.keys(DATA.corridors)) {
  const cor = DATA.corridors[key];
  if (!cor.trains) continue;
  for (const code of Object.keys(cor.trains)) {
    let r;
    try { r = E.analyze(code, DATA, key); } catch (e) { continue; }
    if (!r || !r.ok) continue;
    total++;
    for (const h of (r.hits || [])) confirmed.add(key + '|' + h.station + '|' + code + '|' + h.code);
    for (const h of (r.taken || [])) confirmed.add(key + '|' + h.station + '|' + h.code + '|' + code);
    const lists = [
      { list: r.weak || [], passer: code },
      { list: r.takenWeak || [], passer: null },
    ];
    for (const { list, passer } of lists) {
      for (const x of list) {
        weakTotal++;
        const p = passer || x.code;          // 通过方
        const w = passer ? x.code : code;    // 停站方
        const k = key + '|' + x.station + '|' + p + '|' + w;
        if (seen.has(k)) continue;
        seen.add(k);
        const b = bucketOf(x.tags || []);
        counts[b] = (counts[b] || 0) + 1;
        byCor[key] = (byCor[key] || 0) + 1;
        if (!samples[b]) samples[b] = [];
        if (samples[b].length < per) {
          samples[b].push({
            corridor: cor.name, key: key,
            station: x.station, passer: p, waiter: w,
            pass: x.pass, arr: x.arr, dep: x.dep, dwell: Math.round(x.dwell),
            margin: Math.round(x.margin * 10) / 10,
            grade: x.grade, tags: x.tags, reason: x.reason,
          });
        }
      }
    }
  }
}

const totalEvents = weakTotal / 2;   // 每个事件两侧各出现一次
console.log('扫描车次 ' + total + '｜去重后事件 ' + (seen.size + confirmed.size) +
  '｜已确认 ' + confirmed.size + '｜待定 ' + seen.size + '（' +
  (100.0 * seen.size / Math.max(1, seen.size + confirmed.size)).toFixed(1) + '%）');
console.log('');
const topCor = Object.keys(byCor).sort(function (a, b) { return byCor[b] - byCor[a]; }).slice(0, 10);
console.log('待定最多的走廊：' + topCor.map(function (k) {
  var c = DATA.corridors[k]; return (c ? c.name : k) + ' ' + byCor[k];
}).join('｜'));
const ordered = BUCKETS.map(b => b[0]).concat(['other']);
for (const b of ordered) {
  if (!counts[b]) continue;
  const name = (BUCKETS.find(x => x[0] === b) || [b, b])[1];
  console.log(String(counts[b]).padStart(5) + '  ' + name + '  [' + b + ']');
}

if (outPath) {
  fs.writeFileSync(path.join(ROOT, outPath),
    JSON.stringify({ scanned: total, events: seen.size, counts: counts, byCor: byCor, samples: samples }, null, 1), 'utf-8');
  console.log('\n写入 ' + outPath);
}
