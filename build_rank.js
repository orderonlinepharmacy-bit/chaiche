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
// code -> { code, count, stas:{name:n}, perKey:{key:n}, best:{station,other,dwell} }
// 「全程踩人最多」：同一对车只记一次（跨走廊重复时按「站|对手车」去重）。
const passers = {};

let runs = 0, okRuns = 0, rawRecs = 0;

for (const key of keys) {
  const cor = DATA.corridors[key];
  const cutoverExc = !!cor.cutoverException;
  const codes = Object.keys(cor.trains);
  for (const code of codes) {
    runs++;
    let r;
    try { r = E.analyze(code, DATA, key); } catch (e) { continue; }
    if (!r || !r.ok) continue;
    okRuns++;

    // 2026-11-06 裁决：切换期例外走廊按 C-12 待定，确认项不进榜单。
    // 只改榜单统计输入，不改 engine.analyze 的判定结果（V6 对拍不受影响）；
    // 待定项（weak / takenWeak）仍保留，单独计数。
    if (cutoverExc) {
      r.hits = [];
      r.taken = [];
    }

    // 「全程踩人最多」按（站|对手车）去重——长途车会被多条走廊各判一遍，
    // 枢纽共站处同一对车可能从两条走廊各返回一条，不去重会凭空翻倍。
    for (const h of (r.hits || [])) {
      const p = passers[code] || (passers[code] = {
        code: code, count: 0, stas: {}, perKey: {}, seen: {},
        best: null
      });
      const pk = h.station + '|' + h.code;
      if (p.seen[pk]) continue;
      p.seen[pk] = 1;
      p.count++;
      p.stas[h.station] = (p.stas[h.station] || 0) + 1;
      p.perKey[key] = (p.perKey[key] || 0) + 1;
      if (!p.best || (h.margin > p.best.margin)) {
        p.best = {
          station: h.station, other: h.code, margin: h.margin,
          dwell: h.dwell, grade: h.grade
        };
      }
    }

    // 该站经停数：用 rows 里 isStop 的行
    for (const row of (r.rows || [])) {
      if (!row.isStop) continue;
      const sk = key + '|' + row.name;
      const st = stations[sk] || (stations[sk] = {
        key: key, name: row.name, codes: {}, pend: {}, longStops: 0, total: 0
      });
      st.total++;
      // 只排除终到站，和 engine 的 judgeOvertaken 口径一致（始发站若没有
      // 到达时刻 dwell 恒为 0，自然进不来；有到达时刻的是跨线转入，算数）
      if (!row.isEnd && row.dwell != null && row.dwell >= E.CFG.MIN_DWELL_FOR_WAIT) {
        st.longStops++;
      }
    }

    // 榜单只把「确认」算进被踩趟数；待定单独计数（pending），否则容差捞进来的
    // 候补会把数字撑大（实测 G646@杭州东：窗口内 5 趟、窗口外 5 趟，旧口径显示 10）。
    const taken = (r.taken || []).concat(r.takenWeak || []);
    const weakSet = new Set((r.takenWeak || []).map(function (t) { return t.station + '|' + t.code; }));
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
          grade: t.grade, margin: t.margin,
          weak: weakSet.has(t.station + '|' + t.code)
        };
      }
      // 站榜的「N 趟发生越行」只数确认项：待定（含例外走廊整段降级的）
      // 单独进 pend，不进 crossings。否则一个明确「不进榜单」的例外走廊
      // 会靠待定项霸榜（实测 jinghu_pu 的无锡/常州/苏州曾占满普速站榜前四）。
      const st = stations[key + '|' + t.station];
      if (st) {
        if (weakSet.has(t.station + '|' + t.code)) st.pend[code] = 1;
        else st.codes[code] = 1;
      }
    }
  }
}

// 车种归类：G/C 一定是动车组；D 要看它跑的是哪条线——D35 是动卧跑京广普速，
// D903 是动车跑京广高铁，只看前缀会分错。其余（Z/T/K/数字/L/S）按普速。
// 2026-11-06 解耦后 vmax 已成 C-19 判线值（29 条校准走廊都有值），
// 不能再拿「有没有 vmax」当普速线标记。区间均速上限 vmaxSeg < 400
// 等价于「原本声明过 vmax 的普速走廊」，与 verify_corridor.py 同口径。
function isPuCorridor(c) {
  if (!c) return false;
  var seg = (c.vmaxSeg !== undefined && c.vmaxSeg !== null) ? Number(c.vmaxSeg)
    : ((c.vmax !== undefined && c.vmax !== null) ? Number(c.vmax) : 400);
  return seg < 400;
}

// 车种归类：不再依赖车次首字母（2026 第二批改号将使 T/K/数字等字头与动车/普速解耦）。
// C-19/C-20 线路归属判据已保证本走廊分析结果内的车次速度与走廊一致，
// 因此直接按所属走廊的区间均速上限 isPuCorridor(c) 划分高铁/普速。
function trainClass(code, key) {
  const c = DATA.corridors && DATA.corridors[key];
  if (c) return isPuCorridor(c) ? 'pu' : 'hs';
  const ch = (code || '').charAt(0);
  return (ch === 'G' || ch === 'C' || ch === 'D') ? 'hs' : 'pu';
}

const list = Object.keys(groups).map(function (k) {
  const g = groups[k];
  const others = Object.keys(g.others).map(function (c) { return g.others[c]; });
  others.sort(function (a, b) { return a.pass - b.pass; });
  const confirmed = others.filter(function (o) { return !o.weak; });
  return {
    key: g.key, station: g.station, code: g.code,
    arr: g.arr, dep: g.dep, dwell: Math.round(g.dwell),
    count: confirmed.length, pending: others.length - confirmed.length,
    cls: trainClass(g.code, g.key),
    others: others
  };
});

// 同一趟车同时属于两条走廊时（太原同时挂在石太客专与大西高速、杭州东挂
// 沪昆高铁与沪昆普速），同一个「车×站」会从两条走廊各返回一条完全相同的记录。
// 榜单必须按「站|车」合并，否则同一条会连占两个名次（实测 G3386@太原 占 1、2 名）。
const merged = {};
for (const x of list) {
  const mk = x.station + '|' + x.code;
  const prev = merged[mk];
  if (!prev) {
    merged[mk] = x;
    continue;
  }
  // 合并：others 按对手车并集重建，再由并集重算 count / pending。
  // 只取 Math.max(count) 是不够的——others 还是先到那条走廊的数组，
  // 会出现 count=5 而 others.length=4 的自相矛盾（实测 G7498@杭州南）。
  // 同一对手车在两条走廊各有一条时，确认优先于待定，同级取余量大的。
  const ob = {};
  for (const o of prev.others.concat(x.others)) {
    const p = ob[o.code];
    if (!p || (p.weak && !o.weak) || (p.weak === o.weak && o.margin > p.margin)) {
      ob[o.code] = o;
    }
  }
  prev.others = Object.keys(ob).map(function (c) { return ob[c]; })
    .sort(function (a, b) { return a.pass - b.pass; });
  const cf = prev.others.filter(function (o) { return !o.weak; });
  prev.count = cf.length;
  prev.pending = prev.others.length - cf.length;
  prev.dwell = Math.max(prev.dwell, x.dwell);
}
const listU = Object.keys(merged).map(function (k) { return merged[k]; });

// 「最狠」按被踩趟数排：停 48 分被 12 趟挨个越过，比停 51 分只被 1 趟踩更惨。
// 停站时长作为次级排序，也是要展示的「代价」。
listU.sort(function (a, b) {
  if (b.count !== a.count) return b.count - a.count;
  return b.dwell - a.dwell;
});

// 「待避时长」：同样的车×站记录，换一个排序口径——按停站时长。
// 必须有 ≥1 趟确认越行才算待避（没人越过它，停再久也只是停得久）。
const waitList = listU.filter(function (x) { return x.count > 0; })
  .slice()
  .sort(function (a, b) {
    if (b.dwell !== a.dwell) return b.dwell - a.dwell;
    return b.count - a.count;
  });

// 「全程踩人最多」：每趟车在自己整条径路上确认越行的总次数。
const passerList = Object.keys(passers).map(function (code) {
  const p = passers[code];
  const keys2 = Object.keys(p.perKey);
  let dom = keys2[0] || '';
  for (const k of keys2) if (p.perKey[k] > (p.perKey[dom] || 0)) dom = k;
  const stas = Object.keys(p.stas);
  return {
    code: code,
    count: p.count,
    stations: stas.length,
    key: dom,
    topSta: p.best ? p.best.station : (stas[0] || ''),
    topOther: p.best ? p.best.other : '',
    topDwell: p.best ? Math.round(p.best.dwell || 0) : 0,
    cls: trainClass(code, dom)
  };
}).sort(function (a, b) {
  if (b.count !== a.count) return b.count - a.count;
  return b.stations - a.stations;
});

// 车站也分高铁/普速：按它所属走廊的区间均速上限 vmaxSeg 判断（2026-11-06 解耦，
// 不能再读 C-19 的 vmax）；高碑店（京广普速）与高碑店东（京广高铁）本来就是两个站。
const stList = Object.keys(stations).map(function (k) {
  const s = stations[k];
  const c = DATA.corridors && DATA.corridors[s.key];
  return {
    key: s.key, name: s.name,
    crossings: Object.keys(s.codes).length,
    pending: Object.keys(s.pend).length,
    longStops: s.longStops, total: s.total,
    cls: isPuCorridor(c) ? 'pu' : 'hs'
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
  pairs: listU.length,
  raw: rawRecs,
  worst: listU.slice(0, 20),
  worstHs: listU.filter(function (x) { return x.cls === 'hs'; }).slice(0, 10),
  worstPu: listU.filter(function (x) { return x.cls === 'pu'; }).slice(0, 10),
  wait: waitList.slice(0, 20),
  waitHs: waitList.filter(function (x) { return x.cls === 'hs'; }).slice(0, 10),
  waitPu: waitList.filter(function (x) { return x.cls === 'pu'; }).slice(0, 10),
  passer: passerList.slice(0, 20),
  passerHs: passerList.filter(function (x) { return x.cls === 'hs'; }).slice(0, 10),
  passerPu: passerList.filter(function (x) { return x.cls === 'pu'; }).slice(0, 10),
  stations: stList.slice(0, 20),
  stationsHs: stList.filter(function (x) { return x.cls === 'hs'; }).slice(0, 10),
  stationsPu: stList.filter(function (x) { return x.cls === 'pu'; }).slice(0, 10)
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
