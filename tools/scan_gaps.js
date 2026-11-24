// 全库覆盖缺口扫描（工单队列生成器）
// 用法: node tools/scan_gaps.js [--out gaps.json] [--top 60]
//
// 产出两类缺口：
//   single — 只差一个站（from === to 或 count <= 1），大概率是枢纽站没进相邻走廊站表
//   multi  — 整段没收录，需要新建走廊
// 每类附带「哪些现有走廊含该站」「样例车次」，供补线时定位目标走廊。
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
  if (pools[k]) {
    DATA.corridors[k].trains = pools[k].trains;
    DATA.corridors[k].ext = pools[k].ext;
  }
}

// 站名 → 含它的走廊 key 列表
const staToCor = {};
Object.keys(DATA.corridors).forEach(function (k) {
  (DATA.corridors[k].stations || []).forEach(function (s) {
    (staToCor[s.name] = staToCor[s.name] || []).push(k);
  });
});

const codes = new Set();
Object.keys(DATA.codes).forEach(function (k) {
  String(DATA.codes[k]).split(',').forEach(function (c) { if (c) codes.add(c); });
});

let total = 0, failed = 0, withMid = 0, midSta = 0, staTotal = 0;
const gaps = {};

for (const code of codes) {
  let r;
  try { r = E.analyzeRoute(code, DATA); } catch (e) { failed++; continue; }
  if (!r || !r.coverage || !r.segments) continue;
  total++;
  staTotal += r.coverage.total || 0;
  const segs = r.segments;
  for (let i = 1; i < segs.length - 1; i++) {   // 首尾的尾巴补不了，不计
    const g = segs[i];
    if (g.type !== 'gap') continue;
    const k = g.from + '\u0000' + g.to;
    if (!gaps[k]) {
      gaps[k] = {
        from: g.from, to: g.to,
        trains: 0, stations: g.count || 0,
        samples: [],
        fromCor: staToCor[g.from] || [],
        toCor: staToCor[g.to] || [],
        guess: g.guess || null, guessHit: g.guessHit, guessTotal: g.guessTotal
      };
    }
    gaps[k].trains++;
    if (gaps[k].samples.length < 5) gaps[k].samples.push(code);
  }
  if (segs.some(function (s, j) { return j > 0 && j < segs.length - 1 && s.type === 'gap'; })) {
    withMid++;
    segs.forEach(function (s, j) {
      if (j > 0 && j < segs.length - 1 && s.type === 'gap') midSta += s.count || 0;
    });
  }
}

const all = Object.keys(gaps).map(function (k) { return gaps[k]; });

// 缺口分三类，因为「补什么」完全不同：
//   hub    衔接站 —— 两端分属**不同**的已建走廊，缺的是两段走廊之间的连接段
//                    （补一条短连接线，或把衔接站补进相邻走廊站表）
//   single 单站   —— 同一条走廊内漏了一个站
//   multi  整段   —— 同一条走廊内漏了 ≥2 站的整段
// 旧版把 hub 和 single 混成「单站」，导致 204 类「单站缺口」看着像补站，
// 实际每条都要新建连接线（11-01 复盘：合蚌建完 PASS，51 趟「合肥」缺口没消失）。
all.forEach(function (g) {
  const fromCor = (g.fromCor || []).filter(function (v, j, a) { return a.indexOf(v) === j; });
  const toCor = (g.toCor || []).filter(function (v, j, a) { return a.indexOf(v) === j; });
  const shared = fromCor.filter(function (v) { return toCor.indexOf(v) >= 0; });
  if (fromCor.length && toCor.length && !shared.length) {
    g.kind = 'hub';
    g.hubFrom = fromCor;
    g.hubTo = toCor;
  } else if (g.from === g.to || g.stations <= 1) {
    g.kind = 'single';
  } else {
    g.kind = 'multi';
  }
});
all.sort(function (a, b) { return b.trains - a.trains || b.stations - a.stations; });

const argv = process.argv.slice(2);
const top = (function () {
  const i = argv.indexOf('--top');
  return i >= 0 ? parseInt(argv[i + 1], 10) : 60;
})();
const out = (function () {
  const i = argv.indexOf('--out');
  return i >= 0 ? argv[i + 1] : null;
})();

const single = all.filter(function (g) { return g.kind === 'single'; });
const multi = all.filter(function (g) { return g.kind === 'multi'; });
const hub = all.filter(function (g) { return g.kind === 'hub'; });

const payload = {
  generatedAt: new Date().toISOString(),
  dataDate: DATA.builtAt || DATA.buildId || null,
  summary: {
    trains: total, failed: failed, stationVisits: staTotal,
    withMidGap: withMid, midGapStations: midSta,
    gapKinds: all.length, singleKinds: single.length, multiKinds: multi.length,
    hubKinds: hub.length,
    hubTrains: hub.reduce(function (a, g) { return a + g.trains; }, 0),
    singleTrains: single.reduce(function (a, g) { return a + g.trains; }, 0),
    multiTrains: multi.reduce(function (a, g) { return a + g.trains; }, 0)
  },
  single: single.slice(0, top),
  multi: multi.slice(0, top),
  hub: hub.slice(0, top)
};

if (out) fs.writeFileSync(path.join(ROOT, out), JSON.stringify(payload, null, 1), 'utf-8');
console.log('车次 ' + total + '（失败 ' + failed + '）｜站次 ' + staTotal);
console.log('有中间缺口 ' + withMid + ' 趟（' + (withMid / total * 100).toFixed(1) + '%），涉及 ' +
  midSta + ' 个站次');
const sum = function (arr) { return arr.reduce(function (a, g) { return a + g.trains; }, 0); };
console.log('缺口种类 ' + all.length + '  分三类（补法完全不同，别混着数）：');
console.log('  衔接站  ' + String(hub.length).padStart(4) + ' 类 / ' + String(sum(hub)).padStart(5) +
  ' 趟  ← 两段走廊没接上，补连接线或补站表');
console.log('  单站    ' + String(single.length).padStart(4) + ' 类 / ' + String(sum(single)).padStart(5) +
  ' 趟  ← 同一条线内漏一个站');
console.log('  整段    ' + String(multi.length).padStart(4) + ' 类 / ' + String(sum(multi)).padStart(5) +
  ' 趟  ← 同一条线内漏 ≥2 站');
console.log('');
console.log('== 衔接站缺口（前 ' + Math.min(top, hub.length) + '）==');
hub.slice(0, top).forEach(function (g, i) {
  console.log(String(i + 1).padStart(2) + '. ' + g.from + ' → ' + g.to +
    '  ' + g.trains + ' 趟 / ' + g.stations + ' 站  [' +
    g.hubFrom.join(',') + '] ↔ [' + g.hubTo.join(',') + ']  ' + g.samples.join(' '));
});
console.log('');
console.log('== 单站缺口（前 ' + Math.min(top, single.length) + '）==');
single.slice(0, top).forEach(function (g, i) {
  console.log(String(i + 1).padStart(2) + '. ' + g.from + ' → ' + g.to +
    '  ' + g.trains + ' 趟 / ' + g.stations + ' 站  含站走廊[' +
    (g.fromCor.concat(g.toCor).filter(function (v, j, a) { return a.indexOf(v) === j; }).join(',') || '无') + ']  ' +
    g.samples.join(' '));
});
console.log('');
console.log('== 整段缺口（前 ' + Math.min(top, multi.length) + '）==');
multi.slice(0, top).forEach(function (g, i) {
  console.log(String(i + 1).padStart(2) + '. ' + g.from + ' → ' + g.to +
    '  ' + g.trains + ' 趟 / ' + g.stations + ' 站  含站走廊[' +
    (g.fromCor.concat(g.toCor).filter(function (v, j, a) { return a.indexOf(v) === j; }).join(',') || '无') + ']  ' +
    g.samples.join(' ') + (g.guess ? '  疑似 ' + g.guess : ''));
});
