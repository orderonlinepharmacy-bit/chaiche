// 用 Node 跑浏览器引擎，与 Python 版归档逐条对账。
// 用法: node verify_site.js [车次...]
// 网页改过判定逻辑后必须跑一次，确保没有偏离 chaiche.py。
'use strict';

global.window = {};
require('./site/data/rail.js');
// C2-B-GEO：径路证据必须与浏览器加载同一份（index.html 里也是这个文件），
// 否则 Node 侧会退化成「不过滤」，对账立刻整片不一致。
require('./site/data/route_evidence.js');
const DATA = global.window.RAIL_DATA;
const E = require('./site/engine.js');
const fs = require('fs');
const path = require('path');

// ── C2-B-GEO 新鲜度门禁（2026-11-24）────────────────────────────────
// 双端判定都是「证据日 ≠ 池日期就 return null」，即**静默不过滤**。
// 这个条件此前没有任何检查：证据停在 2026-10-27、池跑到 11-23，
// 几何否决整块失效近四周，而 110 走廊验收 / 41 趟对账 / 冒烟全是绿的。
// 所以把「过滤到底生效没有」变成一项硬断言，过期直接判失败。
// 现场应急（换图窗口证据来不及重建）可加 --allow-stale-evidence 放过，
// 但输出里会写明口径已降级，不允许静默。
(function gateRouteEvidence() {
  const allowStale = process.argv.indexOf('--allow-stale-evidence') >= 0;
  const ev = global.window.ROUTE_EVIDENCE;
  if (!ev || !ev.meta) {
    console.log('❌ 缺 site/data/route_evidence.js 或其 meta —— C2-B-GEO 径路核验不生效');
    if (!allowStale) process.exit(1);
    return;
  }
  const evDay = ev.meta.data_day;
  if (evDay !== DATA.builtAt) {
    const msg = `❌ 径路证据过期：data_day=${evDay}，池日期=${DATA.builtAt}`;
    if (!allowStale) {
      console.log(msg);
      console.log(`   先跑 python tools/build_route_evidence.py --day ${DATA.builtAt}`);
      process.exit(1);
    }
    console.log(msg + '（已按 --allow-stale-evidence 放过：本次对账不含几何否决）');
    return;
  }
  console.log(`径路证据：data_day=${evDay}，与池日期一致`);
  // 反向陈旧：证据是新的、rail.js 是旧构建（build_site 早于证据重建）。
  // 过滤本身仍生效（引擎直接读 window.ROUTE_EVIDENCE），但 rail.js 里的
  // evidenceFresh=false 会误导排查，提示重跑构建。
  if (DATA.evidenceFresh === false) {
    console.log('⚠ rail.js 的 evidenceFresh=false 与证据文件不一致：先重跑 build_site.py');
  }
})();

// 车次池已按走廊拆成 data/pool_<key>.js，浏览器里点是哪条载哪条；
// Node 侧没这个约束，一次全载进来再对账。
(function loadPools() {
  const dir = path.join(__dirname, 'site', 'data');
  for (const f of fs.readdirSync(dir)) {
    if (/^pool_.*\.js$/.test(f)) require(path.join(dir, f));
  }
  const pools = global.window.RAIL_POOLS || {};
  let n = 0;
  for (const k of Object.keys(DATA.corridors)) {
    if (pools[k]) {
      DATA.corridors[k].trains = pools[k].trains;
      DATA.corridors[k].ext = pools[k].ext;
      DATA.corridors[k].medF = pools[k].medF || null;
      DATA.corridors[k].medR = pools[k].medR || null;
      n++;
    }
  }
  if (!n) console.log('警告：没找到任何车次池，先跑 build_site.py');
})();

// 参数：车次… [--archive <dir>]
// --archive 只影响「去哪儿找归档」，默认值与改前完全一致（__dirname/archive）；
// 供 P02 判据自证在隔离副本上做失败注入，真实归档全程只读。
const argv = process.argv.slice(2);
let archiveRoot = path.join(__dirname, 'archive');
const codes = [];
for (let i = 0; i < argv.length; i++) {
  if (argv[i] === '--archive') {
    const v = argv[++i];
    if (!v) {
      console.error('--archive 需要一个目录参数');
      process.exit(2);
    }
    archiveRoot = path.resolve(v);
  } else if (argv[i] === '--allow-stale-evidence') {
    // 已在顶部 gateRouteEvidence 处理，这里只是不让它被当成车次号
  } else {
    codes.push(argv[i]);
  }
}
// 不给车次时默认覆盖「全部同日期归档」，不再手敲一小撮：
// 旧版默认只对 G10/G123 两趟，41 趟归档里其余 39 趟从来没进过对账范围，
// 「全部通过」实际只证明了 2 趟。现在自动扫 archive/*/<date>/ 里 date 等于
// 数据包 builtAt 的车次号；扫不到才退回两趟兜底。
if (!codes.length) {
  try {
    for (const d of fs.readdirSync(archiveRoot)) {
      const dir = path.join(archiveRoot, d);
      let files;
      try { files = fs.readdirSync(dir); } catch (e) { continue; }
      for (const f of files) {
        if (!/\.json$/.test(f)) continue;
        try {
          const j = JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'));
          if (j.date === DATA.builtAt) codes.push(f.replace(/\.json$/, ''));
        } catch (e) { /* 坏文件跳过 */ }
      }
    }
  } catch (e) { /* 归档目录不存在，走兜底 */ }
  if (codes.length) {
    console.log(`未指定车次，自动对账归档里的 ${codes.length} 趟：${codes.join(' ')}\n`);
  } else {
    codes.push('G10', 'G123');
  }
}

function keyset(list) {
  return list.map(h => h.station + '/' + h.code).sort();
}

let bad = 0;
for (const code of codes) {
  const r = E.analyze(code, DATA);
  if (!r.ok) {
    console.log(`${code}: 失败 ${r.reason}`);
    bad++;
    continue;
  }

  // 找不到「同日期」归档必须算失败，不能静默跳过：
  // 旧版本在这里 continue，导致缺归档的趟次直接消失在对账之外，
  // 「全部通过」因此证明不了任何事（P02 修的就是这个盲区）。
  let py = null;
  const seen = [];
  for (const d of fs.readdirSync(archiveRoot)) {
    const f = path.join(archiveRoot, d, code + '.json');
    if (fs.existsSync(f)) {
      const j = JSON.parse(fs.readFileSync(f, 'utf8'));
      seen.push(d + '@' + j.date);
      if (j.date === DATA.builtAt) py = j;
    }
  }

  const jsHits = keyset(r.hits);
  const jsWeak = keyset(r.weak);
  console.log(`\n=== ${code}  ${r.from} → ${r.to}  ${r.hhmm(r.dep)}–${r.hhmm(r.arr)}`);
  console.log(`    走廊 ${r.corridor.name}${r.reversed ? '（反向）' : ''}  池 ${r.stats.pool} 趟`);
  console.log(`    踩 ${r.stats.hitTrains} 趟 / ${r.stats.hitStations} 站，` +
              `踩空 ${r.stats.emptyStations} 站，待定 ${r.stats.pendStations} 站，` +
              `共 ${r.stats.stations} 站`);
  console.log(`    残差 ${r.residMed} 分，容差 ${r.tol} 分，实测锚点 ${r.anchored} 段`);
  console.log(`    JS : ${jsHits.join(', ') || '(无)'}`);

  if (!py) {
    bad++;
    console.log(seen.length
      ? `    ❌ 归档日期不符  找到 ${code}.json（${seen.join(', ')}），` +
        `但 date 都不等于网页数据版本 ${DATA.builtAt}`
      : `    ❌ 缺同日期归档  在 ${archiveRoot} 下找不到 ${code}.json`);
    continue;
  }
  const pyHits = keyset(py.hits);
  const pyWeak = keyset(py.weak);
  console.log(`    PY : ${pyHits.join(', ') || '(无)'}`);

  // 覆盖度也要对：截断提示是这一版新增的对外结论，
  // 两边算出的「全程几站 / 覆盖几站 / 缺口端点」必须一致。
  const covKey = c => {
    if (!c) return 'none';
    return c.total + '/' + c.covered + '|' +
      (c.gaps || []).map(g => g.from + '>' + g.to + '#' + g.count).join(';');
  };
  const jsCov = covKey(r.coverage), pyCov = covKey(py.coverage);
  if (jsCov !== pyCov) {
    bad++;
    console.log(`    ❌ 覆盖度不一致  JS ${jsCov}  PY ${pyCov}`);
  } else {
    console.log(`    ✅ 覆盖度一致（${r.coverage.total} 站 / 覆盖 ${r.coverage.covered}）`);
  }

  // 切分计划：命令行与网页必须把同一趟车切成同样的段、同样的边界。
  // 两边是不同的语言各写一遍 DP，不显式比对就会悄悄漂开。
  const plan = E.planRoute(code, DATA);
  // 类型名两边不同（JS 用 corridor，Python 用 cor），比对前统一
  const tnorm = t => (t === 'corridor' ? 'cor' : t);
  const jsSegs = plan ? plan.segs.map(x => tnorm(x.type) + '|' + (x.key || '') + '|' +
    x.from + '>' + x.to + '|' + x.names.length).join(' ; ') : 'none';
  const pySeg = Array.isArray(py.route)
    ? py.route.map(x => x.type + '|' + (x.key || '') + '|' + x.from + '>' + x.to +
        '|' + x.count).join(' ; ')
    : 'none';
  if (jsSegs !== pySeg) {
    bad++;
    console.log(`    ❌ 切分计划不一致\n       JS ${jsSegs}\n       PY ${pySeg}`);
  } else {
    console.log(`    ✅ 切分计划一致（${plan ? plan.segs.length : 0} 段）`);
  }

  const sameHits = JSON.stringify(pyHits) === JSON.stringify(jsHits);
  const sameWeak = JSON.stringify(pyWeak) === JSON.stringify(jsWeak);
  if (sameHits) {
    console.log('    ✅ 确认踩点完全一致');
  } else {
    bad++;
    const onlyJs = jsHits.filter(x => !pyHits.includes(x));
    const onlyPy = pyHits.filter(x => !jsHits.includes(x));
    console.log(`    ❌ 踩点不一致  仅JS: [${onlyJs}]  仅PY: [${onlyPy}]`);
  }
  if (!sameWeak) {
    bad++;
    console.log(`    ❌ 待定项不一致  仅JS: [${jsWeak.filter(x => !pyWeak.includes(x))}]  仅PY: [${pyWeak.filter(x => !jsWeak.includes(x))}]`);
  } else {
    console.log('    ✅ 待定项一致');
  }

  // ── 「谁踩了我」：两端必须给出一致的**状态档**（D6）──────────────
  // 状态档：确认 = taken（等级 A/B）、待定 = taken_weak（等级 C）。
  // 同一事件一处确认一处待定 → 状态不一致，计失败；
  // A 与 B 的细分不同**不算**失败（D6：等级允许差一档）；
  // pass 是估算通过时刻，双方锚点不同本就会差几分钟，不参与比对（§2.5）。
  if (!Array.isArray(py.taken) || !Array.isArray(py.taken_weak)) {
    bad++;
    console.log(`    ❌ 归档缺 taken/taken_weak 字段（taken=${py.taken === undefined ? 'undefined' : typeof py.taken}，` +
                `taken_weak=${py.taken_weak === undefined ? 'undefined' : typeof py.taken_weak}）`);
  } else {
    const kOf = h => h.station + '/' + h.code;
    const jsTk = new Set((r.taken || []).map(kOf));
    const jsTkW = new Set((r.takenWeak || []).map(kOf));
    const pyTk = new Set(py.taken.map(kOf));
    const pyTkW = new Set(py.taken_weak.map(kOf));

    // CONTRACT v1 V2：同一谓词两端共享，等级与标签必须逐项相同（不再允许差一档）
    const sig = h => h.grade + '|' + ((h.tags || []).slice().sort().join(','));
    const gradeBad = [];
    for (const list of [[r.taken, py.taken], [r.takenWeak, py.taken_weak],
                        [r.hits, py.hits], [r.weak, py.weak]]) {
      const [a, b] = list;
      const bMap = new Map(b.map(h => [kOf(h), h]));
      for (const h of a || []) {
        const o = bMap.get(kOf(h));
        if (!o) continue;
        if (sig(h) !== sig(o)) {
          gradeBad.push(`${kOf(h)} JS=${sig(h)} PY=${sig(o)}`);
        }
      }
    }

    const onlyJs = [...jsTk].filter(k => !pyTk.has(k) && !pyTkW.has(k));
    const onlyPy = [...pyTk].filter(k => !jsTk.has(k) && !jsTkW.has(k));
    const jsKpyP = [...jsTk].filter(k => pyTkW.has(k));   // JS 确认 / PY 待定
    const jsPpyK = [...jsTkW].filter(k => pyTk.has(k));   // JS 待定 / PY 确认

    // 起讫站必须同口径：Python 用完整经停的 stops[0]→stops[-1]（临沂北→济南东），
    // 网页曾经取「本走廊内首末站」（曲阜东→济南西）。只比 station/code/grade
    // 永远查不出这类差异，用户看到的就是「车次号跟起讫对不上」。
    // 任一端拿不到 route 时跳过，不把「缺字段」当成「不一致」。
    const routeBad = [];
    for (const list of [[r.taken, py.taken], [r.takenWeak, py.taken_weak],
                        [r.hits, py.hits], [r.weak, py.weak]]) {
      const [a, b] = list;
      const bMap = new Map(b.map(h => [kOf(h), h]));
      for (const h of a || []) {
        const o = bMap.get(kOf(h));
        if (!o) continue;
        const ra = h.route || '', rb = o.route || '';
        if (ra && rb && ra !== rb) routeBad.push(`${kOf(h)} JS=${ra} PY=${rb}`);
      }
    }

    if (onlyJs.length || onlyPy.length || jsKpyP.length || jsPpyK.length || gradeBad.length || routeBad.length) {
      bad++;
      const parts = [];
      if (onlyJs.length) parts.push(`仅JS有[${onlyJs}]`);
      if (onlyPy.length) parts.push(`仅PY有[${onlyPy}]`);
      if (jsKpyP.length) parts.push(`JS确认但PY待定[${jsKpyP}]`);
      if (jsPpyK.length) parts.push(`JS待定但PY确认[${jsPpyK}]`);
      if (gradeBad.length) parts.push(`等级档不同[${gradeBad}]`);
      if (routeBad.length) parts.push(`起讫不同[${routeBad}]`);
      console.log(`    ❌ 被踩状态不一致  ${parts.join('  ')}`);
    } else {
      console.log(`    ✅ 被踩状态一致（确认 ${jsTk.size} 条 / 待定 ${jsTkW.size} 条，起讫同口径）`);
    }
  }
}

console.log(bad ? `\n对账失败 ${bad} 项` : '\n全部通过');
process.exit(bad ? 1 : 0);
