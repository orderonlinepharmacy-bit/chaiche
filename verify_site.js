// 用 Node 跑浏览器引擎，与 Python 版归档逐条对账。
// 用法: node verify_site.js [车次...]
// 网页改过判定逻辑后必须跑一次，确保没有偏离 chaiche.py。
'use strict';

global.window = {};
require('./site/data/rail.js');
const DATA = global.window.RAIL_DATA;
const E = require('./site/engine.js');
const fs = require('fs');
const path = require('path');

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
      n++;
    }
  }
  if (!n) console.log('警告：没找到任何车次池，先跑 build_site.py');
})();

const codes = process.argv.slice(2).length
  ? process.argv.slice(2)
  : ['G10', 'G123'];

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

  const dirs = fs.readdirSync(path.join(__dirname, 'archive'));
  let py = null;
  for (const d of dirs) {
    const f = path.join(__dirname, 'archive', d, code + '.json');
    if (fs.existsSync(f)) {
      const j = JSON.parse(fs.readFileSync(f, 'utf8'));
      if (j.date === DATA.builtAt) py = j;
    }
  }

  const jsHits = keyset(r.hits);
  const jsWeak = r.weak.map(h => h.code).sort();
  console.log(`\n=== ${code}  ${r.from} → ${r.to}  ${r.hhmm(r.dep)}–${r.hhmm(r.arr)}`);
  console.log(`    走廊 ${r.corridor.name}${r.reversed ? '（反向）' : ''}  池 ${r.stats.pool} 趟`);
  console.log(`    踩 ${r.stats.hitTrains} 趟 / ${r.stats.hitStations} 站，` +
              `踩空 ${r.stats.emptyStations} 站，待定 ${r.stats.pendStations} 站，` +
              `共 ${r.stats.stations} 站`);
  console.log(`    残差 ${r.residMed} 分，容差 ${r.tol} 分，实测锚点 ${r.anchored} 段`);
  console.log(`    JS : ${jsHits.join(', ') || '(无)'}`);

  if (!py) {
    console.log('    PY : 无同日期归档，跳过对账');
    continue;
  }
  const pyHits = keyset(py.hits);
  const pyWeak = py.weak.map(h => h.code).sort();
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
    console.log(`    ⚠️ 待定项不同  仅JS: [${jsWeak.filter(x => !pyWeak.includes(x))}]  仅PY: [${pyWeak.filter(x => !jsWeak.includes(x))}]`);
  } else {
    console.log('    ✅ 待定项一致');
  }
}

console.log(bad ? `\n对账失败 ${bad} 项` : '\n全部通过');
process.exit(bad ? 1 : 0);
