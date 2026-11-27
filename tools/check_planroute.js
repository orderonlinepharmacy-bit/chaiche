// 切分回归：改 planRoute 前后必须跑。
//   1) 全量逐车比较「按站 DP」（旧）与「按边 DP」（现）的覆盖站数，
//      按边必须**不差于**按站——这是 2026-11-27 改动的前提。
//   2) 对 G310 / G28 断言具体分段（用户报的两个案例）。
// 零依赖、只读：只 require site/data 与 site/engine.js，不写任何文件。
// 用法: node tools/check_planroute.js [--quiet]
'use strict';

const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
global.window = {};
require(path.join(ROOT, 'site/data/rail.js'));
require(path.join(ROOT, 'site/data/route_evidence.js'));
const DATA = global.window.RAIL_DATA;
const E = require(path.join(ROOT, 'site/engine.js'));

const dir = path.join(ROOT, 'site/data');
for (const f of fs.readdirSync(dir)) {
  if (!/^pool_.*\.js$/.test(f)) continue;
  require(path.join(dir, f));
}
const pools = global.window.RAIL_POOLS || {};
const keys = Object.keys(pools);
for (const k of keys) {
  if (!DATA.corridors[k]) continue;
  DATA.corridors[k].trains = pools[k].trains;
  DATA.corridors[k].ext = pools[k].ext;
}

// 每趟车的经停序列与所属走廊（各池里存的是同一份全程经停）
const itin = {}, where = {};
for (const k of keys) {
  const cor = DATA.corridors[k];
  if (!cor) continue;
  const all = cor.stations.map(s => s.name).concat(pools[k].ext || []);
  for (const code of Object.keys(pools[k].trains)) {
    if (!itin[code]) itin[code] = pools[k].trains[code].map(r => all[r[0]]);
    (where[code] = where[code] || []).push(k);
  }
}
const setsOf = {};
for (const k of keys) setsOf[k] = new Set(DATA.corridors[k].stations.map(s => s.name));

// 旧算法（按站）：段 = 连续 L 个「在走廊里」的站，相邻段不共享站
function coveredByStation(names, ks) {
  const N = names.length;
  if (N < 2) return 0;
  const cov = ks.map(k => {
    const st = setsOf[k], ln = new Array(N + 1).fill(0);
    for (let i = N - 1; i >= 0; i--) ln[i] = st.has(names[i]) ? ln[i + 1] + 1 : 0;
    return ln;
  });
  const best = new Array(N + 1).fill(0);
  for (let i = N - 1; i >= 0; i--) {
    let bp = best[i + 1];
    for (const ln of cov) {
      const L = ln[i];
      if (L < 2) continue;
      bp = Math.max(bp, L + best[i + L]);
    }
    best[i] = bp;
  }
  return best[0];
}

let bad = 0, better = 0, same = 0;
const regress = [];
for (const code of Object.keys(itin)) {
  const ks = where[code];
  if (ks.length < 2) continue;
  const names = itin[code];
  const oldC = coveredByStation(names, ks);
  const plan = E.planRoute(code, DATA);
  if (!plan) continue;
  const seen = new Set();
  for (const sg of plan.segs) {
    if (sg.type !== 'corridor') continue;
    for (let i = sg.start; i <= sg.end; i++) seen.add(i);
  }
  const newC = seen.size;
  if (newC < oldC) {
    bad++;
    if (regress.length < 8) regress.push(`${code} 旧 ${oldC} → 新 ${newC}  ${names.join('→')}`);
  } else if (newC > oldC) better++;
  else same++;
}

console.log(`跨 ≥2 走廊车次：${better + same + bad} 条`);
console.log(`  覆盖变多 ${better} 条 / 持平 ${same} 条 / 变少 ${bad} 条（变少必须为 0）`);
if (bad) {
  console.log('  退化样本：');
  regress.forEach(x => console.log('    ' + x));
}

// ── 具体案例 ──────────────────────────────────────────────
const CASES = [
  {
    code: 'G310',
    why: '用户报告：柳南客专/衡柳线「数据缺失」。柳州是两条线的衔接站，两段必须都在。',
    want: [
      ['corridor', 'liunan', '南宁东', '柳州'],
      ['corridor', 'hengliu', '柳州', '桂林'],
      ['gap', null, '桂林', '长沙南'],
      ['corridor', 'jingguang_hs', '长沙南', '北京西'],
    ],
    covered: 9, total: 9,
  },
  {
    code: 'G28',
    why: '用户报告：查询时提示「京沪线（普速）」，而它跑的是京沪高铁。',
    want: [
      ['gap', null, '上海', '无锡东'],
      ['corridor', 'jinghu', '无锡东', '北京南'],
      ['corridor', 'jinghu_pu', '北京南', '北京'],
    ],
    covered: 5, total: 6,
  },
];

let caseBad = 0;
for (const c of CASES) {
  const plan = E.planRoute(c.code, DATA);
  if (!plan) { console.log(`\n❌ ${c.code} 不在池里（换包后要按同结构重挑样本）`); caseBad++; continue; }
  const got = plan.segs.map(sg => [sg.type, sg.key || null, sg.from, sg.to]);
  const seen = new Set();
  for (const sg of plan.segs) {
    if (sg.type !== 'corridor') continue;
    for (let i = sg.start; i <= sg.end; i++) seen.add(i);
  }
  const ok = JSON.stringify(got) === JSON.stringify(c.want) &&
             seen.size === c.covered && plan.names.length === c.total;
  console.log(`\n${ok ? '✅' : '❌'} ${c.code} 覆盖 ${seen.size}/${plan.names.length} | ${c.why}`);
  if (!ok) {
    caseBad++;
    console.log('   期望：' + JSON.stringify(c.want));
    console.log('   实际：' + JSON.stringify(got));
  }
}

const rc = (bad || caseBad) ? 1 : 0;
console.log(`\n${rc ? '❌ 切分回归失败' : '✅ 切分回归通过'}（全量退化 ${bad} 条，案例失败 ${caseBad} 个）`);
process.exit(rc);
