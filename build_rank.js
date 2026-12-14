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
// 2026-11-29 Step 1 修复：补载 route_evidence.js，避免 18 个 C2-B-GEO 径路排除键在榜单中静默失效
const evPath = path.join(ROOT, 'site', 'data', 'route_evidence.js');
if (fs.existsSync(evPath)) {
  require(evPath);
} else {
  console.warn('[警告] 缺 site/data/route_evidence.js：榜单计算未启用 C2-B-GEO 径路排除');
}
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
    DATA.corridors[k].medF = pools[k].medF || null;
    DATA.corridors[k].medR = pools[k].medR || null;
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

// 动车组 / 市域动车字头（兼容 2026 第二批字头改革：X/G/T/K/D/C/S）；
// 2026-11-25 第一批改革已将全路普速 T/K 迁出至 Z/N/V，此处同时排除货运动车组 DH；
// 其余（Z/N/V/Y/L/数字）为普速列车。
function isEmuCode(code) {
  var s = String(code || '').toUpperCase();
  if (!s || s.indexOf('DH') === 0) return false;
  var ch = s.charAt(0);
  return ch === 'X' || ch === 'G' || ch === 'T' || ch === 'K' ||
    ch === 'D' || ch === 'C' || ch === 'S';
}

// 存在同名并行普速线的纯动车组高速客专：池内混入的普速车（如哈齐客专的滨洲线 V129、
// 沪宁高速的京沪普速 N238/Z164）属并行串线，不纳入待避榜与踩人榜。
const PURE_HSR_KEYS = {
  huning_hs: 1, haqi_kezhuan: 1, jinqin_hs: 1, jiaoji_kezhuan: 1,
  hukun_hs: 1, jinghu: 1, jingguang_hs: 1, jingha: 1, xulan_hs: 1
};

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
      if (PURE_HSR_KEYS[key] && (!isEmuCode(code) || !isEmuCode(h.code))) continue;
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
      // 只排除**全程真终到站**（r.terminal），与 engine 的 judgePair / analyzeStation 同口径，
      // 不再用 row.isEnd（走廊末站），避免跨线车走廊末站长停被漏计（2026-11-29 Step 1 修复）。
      if ((!r.terminal || row.name !== r.terminal) && row.dwell != null && row.dwell >= E.CFG.MIN_DWELL_FOR_WAIT) {
        st.longStops++;
      }
    }

    // 识别「枢纽跨线换向 / 转场长停」（2026-11-28 用户裁决）：
    // 若某站是本车在本走廊的「首站（且 ≠ 全程真始发站）」或「末站（且 ≠ 全程真终到站）」，
    // 说明本车在该枢纽从另一条线路切入或切出（如 G266@杭州南 杭深↔沪昆换向、G2185@上饶 合福↔沪昆转线），
    // 长停属于跨线折返/接续而非中间站待避，从「被踩最狠 / 待避时长」榜单排除。
    const corN = cor.stations.length;
    const rawStops = (cor.trains[code] || []).filter(function (s) { return !s[3]; });
    const nameOfRaw = function (idx) {
      if (idx === null || idx === undefined) return null;
      if (idx >= corN) return (cor.ext && cor.ext[idx - corN]) || null;
      return (cor.stations[idx] && cor.stations[idx].name) || null;
    };
    const trueOrigin = rawStops.length ? nameOfRaw(rawStops[0][0]) : null;
    const trueTerm = rawStops.length ? nameOfRaw(rawStops[rawStops.length - 1][0]) : null;
    const stopRows = (r.rows || []).filter(function (row) { return row.isStop; });
    const corFirst = stopRows.length ? stopRows[0].name : null;
    const corLast = stopRows.length ? stopRows[stopRows.length - 1].name : null;

    // 榜单只把「确认」算进被踩趟数；待定单独计数（pending），否则容差捞进来的
    // 候补会把数字撑大（实测 G646@杭州东：窗口内 5 趟、窗口外 5 趟，旧口径显示 10）。
    const taken = (r.taken || []).concat(r.takenWeak || []);
    const weakSet = new Set((r.takenWeak || []).map(function (t) { return t.station + '|' + t.code; }));
    for (const t of taken) {
      rawRecs++;
      const isCrossEndpoint =
        (t.station === corFirst && trueOrigin && t.station !== trueOrigin) ||
        (t.station === corLast && trueTerm && t.station !== trueTerm) ||
        ((t.tags || []).indexOf('cross_line_long_stop') >= 0);
      const gk = key + '|' + t.station + '|' + code;
      const g = groups[gk] || (groups[gk] = {
        key: key, station: t.station, code: code,
        arr: t.arr, dep: t.dep, dwell: t.dwell,
        crossLine: isCrossEndpoint,
        others: {}
      });
      if (isCrossEndpoint) g.crossLine = true;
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

// 车种归类：X/G/T/K/C/S 为动车组字头；D（含普速线动集/动卧，如 D35 跑京广普速、
// D903 跑京广高铁）必须结合所属走廊判定；其余（Z/N/V/Y/L/数字）为普速。
// 2026-11-06 解耦后 vmax 已成 C-19 判线值（29 条校准走廊都有值），
// 不能再拿「有没有 vmax」当普速线标记。区间均速上限 vmaxSeg < 400
// 等价于「原本声明过 vmax 的普速走廊」，与 verify_corridor.py 同口径。
function isPuCorridor(c) {
  if (!c) return false;
  var seg = (c.vmaxSeg !== undefined && c.vmaxSeg !== null) ? Number(c.vmaxSeg)
    : ((c.vmax !== undefined && c.vmax !== null) ? Number(c.vmax) : 400);
  return seg < 400;
}

// 车种分榜归类（2026-11-28 完善）：
//   · 所属走廊为普速线（vmaxSeg < 400）→ 普速榜（如跑京广普速线的动卧 D35）；
//   · 普速列车跑在真实动普混跑客专（兰新/衡柳/京包张包/渝贵等）→ 归普速榜，不混入高铁榜；
//   · 动车组跑在高铁/客专线 → 高铁榜。
function trainClass(code, key) {
  const c = DATA.corridors && DATA.corridors[key];
  if (c && isPuCorridor(c)) return 'pu';
  return isEmuCode(code) ? 'hs' : 'pu';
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
    crossLine: !!g.crossLine,
    others: others
  };
}).filter(function (x) {
  if (x.crossLine) return false;
  if (PURE_HSR_KEYS[x.key] && !isEmuCode(x.code)) return false;
  return true;
});

// 禁止跨不同物理线路/车场相加（2026-11-28 用户裁决）：
// 同一「站|车」落在多条交叉走廊时，绝不把两条不同线路的对手车合并求和
// （否则如杭州南杭深 4 + 沪昆 5 + 普速 1 会虚增到 21 分被 10 趟踩，突破单线物理间隔）。
// 仅保留确认被踩数最多的单条走廊记录（平手比 pending → dwell → key 字典序），
// 保证榜单的「被 N 趟踩」与所属线路严格一一对应。
const merged = {};
for (const x of list) {
  const mk = x.station + '|' + x.code;
  const prev = merged[mk];
  if (!prev ||
      x.count > prev.count ||
      (x.count === prev.count && x.pending > prev.pending) ||
      (x.count === prev.count && x.pending === prev.pending && x.dwell > prev.dwell) ||
      (x.count === prev.count && x.pending === prev.pending && x.dwell === prev.dwell && x.key < prev.key)) {
    merged[mk] = x;
  }
}
const listU = Object.keys(merged).map(function (k) {
  const x = merged[k];
  delete x.crossLine;
  return x;
});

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

const TOP_N = 20;
const out = {
  builtAt: DATA.builtAt,
  corridors: keys.length,
  runs: okRuns,
  pairs: listU.length,
  raw: rawRecs,
  worst: listU.slice(0, TOP_N * 2),
  worstHs: listU.filter(function (x) { return x.cls === 'hs'; }).slice(0, TOP_N),
  worstPu: listU.filter(function (x) { return x.cls === 'pu'; }).slice(0, TOP_N),
  wait: waitList.slice(0, TOP_N * 2),
  waitHs: waitList.filter(function (x) { return x.cls === 'hs'; }).slice(0, TOP_N),
  waitPu: waitList.filter(function (x) { return x.cls === 'pu'; }).slice(0, TOP_N),
  passer: passerList.slice(0, TOP_N * 2),
  passerHs: passerList.filter(function (x) { return x.cls === 'hs'; }).slice(0, TOP_N),
  passerPu: passerList.filter(function (x) { return x.cls === 'pu'; }).slice(0, TOP_N),
  stations: stList.slice(0, TOP_N * 2),
  stationsHs: stList.filter(function (x) { return x.cls === 'hs'; }).slice(0, TOP_N),
  stationsPu: stList.filter(function (x) { return x.cls === 'pu'; }).slice(0, TOP_N)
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
