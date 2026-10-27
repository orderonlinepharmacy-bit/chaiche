/* 预计算「待避榜」：全网哪趟车等得最久、哪个站最堵。
 *
 * 全部 32 条池一共 12745 趟车条目，逐趟跑一次单走廊判定约 10 秒。
 * 结果只留 top N，写成 site/data/rank.js，前端不重算。
 *
 * 补线路之后重跑这个脚本就行——榜单永远只代表「当前收录范围」，
 * 所以页面上必须写清楚基于几条线路，别让人当成全国铁路的结论。
 *
 * 用法: node build_rank.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const ROOT = __dirname;

global.window = {};
require(path.join(ROOT, 'site', 'data', 'rail.js'));
const DATA = global.window.RAIL_DATA;
const E = require(path.join(ROOT, 'site', 'engine.js'));

const poolDir = path.join(ROOT, 'site', 'data');
for (const f of fs.readdirSync(poolDir)) {
  if (/^pool_.*\.js$/.test(f)) require(path.join(poolDir, f));
}
const pools = global.window.RAIL_POOLS || {};
let loaded = 0;
for (const k of Object.keys(DATA.corridors)) {
  if (pools[k]) {
    DATA.corridors[k].trains = pools[k].trains;
    DATA.corridors[k].ext = pools[k].ext;
    loaded++;
  }
}
if (!loaded) {
  console.error('没找到任何车次池，先跑 build_site.py');
  process.exit(1);
}

const t0 = Date.now();
const keys = Object.keys(DATA.corridors).filter(function (k) {
  return DATA.corridors[k].trains;
});

// station|meCode -> { key, station, code, arr, dep, dwell, others:{code->rec} }
const groups = {};
// station -> { key, name, codes:{meCode->1}, longStops, total }
const stations = {};

let runs = 0, okRuns = 0, rawRecs = 0;

for (const key of keys) {
  const cor = DATA.corridors[key];
  const codes = Object.keys(cor.trains);
  for (const code of codes) {
    runs++;
    let r;
    try { r = E.analyze(code, DATA, key); } catch (e) { continue; }
    if (!r || !r.ok) continue;
    okRuns++;

    // 该站经停数：用 rows 里 isStop 的行
    for (const row of (r.rows || [])) {
      if (!row.isStop) continue;
      const sk = key + '|' + row.name;
      const st = stations[sk] || (stations[sk] = {
        key: key, name: row.name, codes: {}, longStops: 0, total: 0
      });
      st.total++;
      // 只排除终到站，和 engine 的 judgeOvertaken 口径一致（始发站若没有
      // 到达时刻 dwell 恒为 0，自然进不来；有到达时刻的是跨线转入，算数）
      if (!row.isEnd && row.dwell != null && row.dwell >= E.CFG.MIN_DWELL_FOR_WAIT) {
        st.longStops++;
      }
    }

    const taken = (r.taken || []).concat(r.takenWeak || []);
    for (const t of taken) {
      rawRecs++;
      const gk = key + '|' + t.station + '|' + code;
      const g = groups[gk] || (groups[gk] = {
        key: key, station: t.station, code: code,
        arr: t.arr, dep: t.dep, dwell: t.dwell, others: {}
      });
      // 同一趟越行车只记一次（跨段重复时留余量更大的那条）
      const prev = g.others[t.code];
      if (!prev || t.margin > prev.margin) {
        g.others[t.code] = {
          code: t.code, pass: t.otherArr, dwell: t.otherDwell,
          grade: t.grade, margin: t.margin
        };
      }
      const st = stations[key + '|' + t.station];
      if (st) st.codes[code] = 1;
    }
  }
}

const list = Object.keys(groups).map(function (k) {
  const g = groups[k];
  const others = Object.keys(g.others).map(function (c) { return g.others[c]; });
  others.sort(function (a, b) { return a.pass - b.pass; });
  return {
    key: g.key, station: g.station, code: g.code,
    arr: g.arr, dep: g.dep, dwell: Math.round(g.dwell),
    count: others.length, others: others
  };
});

// 「最狠」按被踩趟数排：停 48 分被 12 趟挨个越过，比停 51 分只被 1 趟踩更惨。
// 停站时长作为次级排序，也是要展示的「代价」。
list.sort(function (a, b) {
  if (b.count !== a.count) return b.count - a.count;
  return b.dwell - a.dwell;
});

const stList = Object.keys(stations).map(function (k) {
  const s = stations[k];
  return {
    key: s.key, name: s.name,
    crossings: Object.keys(s.codes).length,
    longStops: s.longStops, total: s.total
  };
}).filter(function (s) { return s.crossings > 0; });

stList.sort(function (a, b) {
  if (b.crossings !== a.crossings) return b.crossings - a.crossings;
  return b.longStops - a.longStops;
});

const out = {
  builtAt: DATA.builtAt,
  corridors: keys.length,
  runs: okRuns,
  pairs: list.length,
  raw: rawRecs,
  worst: list.slice(0, 20),
  stations: stList.slice(0, 20)
};

const body = '// 自动生成，勿手改。node build_rank.js\n' +
  '// 待避榜：基于当前收录的 ' + out.corridors + ' 条线路，不是全国铁路全量。\n' +
  'window.RAIL_RANK = ' + JSON.stringify(out) + ';\n';

fs.writeFileSync(path.join(ROOT, 'site', 'data', 'rank.js'), body, 'utf8');

const kb = (Buffer.byteLength(body, 'utf8') / 1024).toFixed(1);
console.log('跑完 ' + okRuns + ' 趟（共 ' + runs + ' 条目），耗时 ' +
  ((Date.now() - t0) / 1000).toFixed(1) + ' 秒');
console.log('原始被踩记录 ' + rawRecs + ' 条，去重后 ' + out.pairs + ' 个「车×站」');
console.log('站 ' + stList.length + ' 个 → site/data/rank.js（' + kb + ' KB）');
console.log('\n等得最久：');
out.worst.slice(0, 8).forEach(function (w, i) {
  console.log('  ' + String(i + 1).padStart(2) + '. ' + w.station + '  ' + w.code +
    '  停 ' + w.dwell + ' 分  被 ' + w.count + ' 趟踩  [' + w.key + ']');
});
console.log('\n最堵的站：');
out.stations.slice(0, 6).forEach(function (s, i) {
  console.log('  ' + String(i + 1).padStart(2) + '. ' + s.name + '  ' +
    s.crossings + ' 趟发生越行 / 长停 ' + s.longStops + ' 趟  [' + s.key + ']');
});
