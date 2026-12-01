#!/usr/bin/env node
// tools/audit_inversions.js — 全网「区间车次倒挂」数学铁律校验工具（方法 2）
//
// 物理铁律：在同一条干线上，两趟同向、均归属本线的列车 (fast, slow)，
// 若相邻共同停靠站 (A, B) 之间满足：
//   1. fast 在 A 站发车晚于 slow（0 < dep_fast - dep_slow <= 360 分）
//   2. fast 在 B 站到达早于 slow（arr_fast < arr_slow）
// 则物理上 100% 必然在 A→B 区间内发生过一次越行（倒挂 / Δ 翻转）。
//
// 本脚本遍历全部走廊与全部同向在线车对，核对引擎是否准确抓住了每一次倒挂，
// 将全部倒挂精确归类为：
//   - confirmed      : 已命中 A/B 级确认（hits）
//   - pending        : 已捕获但落入 C 级待定（weak）
//   - no_mid_dwell   : 慢车区间内无 >=3 分停站（多为中途换线/并行线/技术停车未公开）
//   - diff_track     : 通过方中途离本线、物理绕行、C-24 分场或双长停（合理排除）
//   - route_ev_excl  : 被 C2-B-GEO 轨迹证据排除
//   - suspected_miss : 慢车有 >=5 分待避窗且未触发上述排除，却既未进 hits 也未进 weak（核心待查！）
//
// 用法：
//   node tools/audit_inversions.js [--corridor jinghu] [--out reports/inversions.json] [--top 20]
'use strict';

const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');

global.window = {};
require(path.join(ROOT, 'site', 'data', 'rail.js'));
if (fs.existsSync(path.join(ROOT, 'site', 'data', 'route_evidence.js'))) {
  require(path.join(ROOT, 'site', 'data', 'route_evidence.js'));
}
const DATA = global.window.RAIL_DATA;
const E = require(path.join(ROOT, 'site', 'engine.js'));

const poolDir = path.join(ROOT, 'site', 'data');
for (const f of fs.readdirSync(poolDir)) {
  if (/^pool_.*\.js$/.test(f)) require(path.join(poolDir, f));
}
const pools = global.window.RAIL_POOLS || {};
for (const k of Object.keys(DATA.corridors)) {
  if (pools[k]) {
    DATA.corridors[k].trains = pools[k].trains;
    DATA.corridors[k].ext = pools[k].ext;
    DATA.corridors[k].medF = pools[k].medF || null;
    DATA.corridors[k].medR = pools[k].medR || null;
  }
}

const argv = process.argv.slice(2);
function opt(flag, defVal) {
  const i = argv.indexOf(flag);
  return (i >= 0 && i + 1 < argv.length) ? argv[i + 1] : defVal;
}
const onlyCor = opt('--corridor', null);
const outPath = opt('--out', null);
const topN = parseInt(opt('--top', '20'), 10) || 20;

const MAX_INVERSION_GAP = 360; // 同区间快车比慢车晚发不超过 6 小时（跨日归一化边界）

// 官方线表索引（用于精准区分 C-24a 进站分场 / 廊外绕行 / 径路证据排除，避免伪倒挂淹没真漏检）
const STA_LINE_MAP = {};
for (const [ln, arr] of Object.entries(DATA.lineSta || {})) {
  for (const s of arr) (STA_LINE_MAP[s] = STA_LINE_MAP[s] || []).push(ln);
}
function linesBetween(a, b) {
  if (!a || !b || a === b) return null;
  const la = STA_LINE_MAP[a], lb = STA_LINE_MAP[b];
  if (la && lb) {
    const s = new Set(la);
    const hit = lb.filter(x => s.has(x));
    if (hit.length) return hit;
  }
  const pk = a < b ? `${a}|${b}` : `${b}|${a}`;
  if (pk === '曲阜东|泗水南') return ['大王庄联络线'];
  return null;
}

function getFullRealNames(cor, raw) {
  const n = cor.stations.length, ext = cor.ext || [];
  const out = [];
  for (let i = 0; i < raw.length; i++) {
    if (raw[i][3]) continue;
    const ri = raw[i][0];
    out.push(ri < n ? cor.stations[ri].name : (ext[ri - n] || null));
  }
  return out;
}

function hasOutsideStopBetween(fullReal, segA, segB, corSet, extraSet) {
  const ia = fullReal.indexOf(segA);
  if (ia < 0) return false;
  const ib = fullReal.indexOf(segB, ia + 1);
  if (ib <= ia + 1) return false;
  for (let q = ia + 1; q < ib; q++) {
    const mn = fullReal[q];
    if (mn && !corSet.has(mn) && !extraSet.has(mn)) return true;
  }
  return false;
}

function isRouteEvExcluded(ckey, passer, dweller, station) {
  const ev = global.window.ROUTE_EVIDENCE;
  if (!ev || !ev.meta || ev.meta.data_day !== DATA.builtAt) return false;
  for (const fld of ['excl_strong', 'excl']) {
    const byTrain = ev[fld] && ev[fld][ckey];
    const pairs = byTrain && byTrain[passer];
    if (pairs && pairs.some(p => p[0] === station && p[1] === dweller)) return true;
  }
  return false;
}

function isC22OrC24aExcluded(corSet, fFull, sFull, fSer, sSer, wIdx, stName) {
  const sk = sFull.indexOf(stName);
  if (sk >= 0) {
    const prev = sk > 0 ? sFull[sk - 1] : null;
    const nxt = sk + 1 < sFull.length ? sFull[sk + 1] : null;
    if (!corSet.has(prev) && !corSet.has(nxt)) return 'c22_dweller_endpoint';
  }
  if (fFull.indexOf(stName) === 0) return 'c22_passer_origin';
  function prevStop(full, ser) {
    const k = full.indexOf(stName);
    if (k >= 0) return k > 0 ? full[k - 1] : null;
    let a = null;
    for (const s of ser) if (s.idx < wIdx) a = s.name;
    return a;
  }
  const pIn = linesBetween(prevStop(fFull, fSer), stName);
  const wIn = linesBetween(prevStop(sFull, sSer), stName);
  if (pIn && wIn && !pIn.some(x => wIn.includes(x))) return 'c24a_in_disj';
  return null;
}

function linePaceOk(cor, ser) {
  if (!ser || ser.length < 2) return false;
  const k0 = cor.stations[ser[0][0]].km;
  const k1 = cor.stations[ser[ser.length - 1][0]].km;
  const dt = ser[ser.length - 1][1] - ser[0][2];
  if (k0 == null || k1 == null || dt <= 0) return false;
  const dist = Math.abs(k1 - k0);
  if (dist <= 0) return false;
  const v = dist / (dt / 60);
  if (cor.vmax != null && v > cor.vmax) return false;
  if (cor.refPace != null && v < cor.refPace * 0.45) return false;
  return true;
}

function corDirOk(cor, raw) {
  const n = cor.stations.length;
  const idx = [];
  for (let i = 0; i < raw.length; i++) {
    if (raw[i][0] < n) idx.push(raw[i][0]);
  }
  if (idx.length < 2) return false;
  let ups = 0, downs = 0;
  for (let i = 0; i < idx.length - 1; i++) {
    if (idx[i + 1] > idx[i]) ups++;
    else if (idx[i + 1] < idx[i]) downs++;
  }
  return ups !== downs;
}

// 仅取真实停站、按行进方向单调递增的站序（与引擎一致，且给出方向 rev）
function realStopSeries(cor, raw) {
  const n = cor.stations.length;
  const idxs = [];
  for (let i = 0; i < raw.length; i++) {
    if (raw[i][0] < n) idxs.push(raw[i][0]);
  }
  if (idxs.length < 2) return null;
  let ups = 0, downs = 0;
  for (let i = 0; i < idxs.length - 1; i++) {
    if (idxs[i + 1] > idxs[i]) ups++;
    else if (idxs[i + 1] < idxs[i]) downs++;
  }
  if (ups === downs) return null;
  const rev = downs > ups;
  // Reconstruct monotonic series on normalized coordinates (0..n-1)
  const out = [];
  let last = -1, ref = null;
  for (let i = 0; i < raw.length; i++) {
    if (raw[i][3]) continue; // skip virtual junction points
    let idx = raw[i][0];
    if (idx >= n) continue;
    if (rev) idx = n - 1 - idx;
    if (idx <= last) continue;
    let a = raw[i][1], d = raw[i][2];
    if (a == null && d == null) continue;
    if (a == null) a = d;
    if (d == null) d = a;
    if (ref !== null) {
      while (a < ref - 240) { a += 1440; d += 1440; }
    }
    if (d < a && (a - d) < 30) d = a;
    else if (d < a) d += 1440;
    const stName = cor.stations[rev ? (n - 1 - idx) : idx].name;
    out.push({ idx, arr: a, dep: d, dwell: d - a, name: stName });
    last = idx;
    ref = d;
  }
  return out.length >= 2 ? { rev, ser: out } : null;
}

function hhmm(m) {
  if (m == null) return '—';
  const x = Math.round(m) % 1440;
  const h = Math.floor((x + 1440) % 1440 / 60);
  const mm = ((x + 1440) % 1440) % 60;
  return String(h).padStart(2, '0') + ':' + String(mm).padStart(2, '0');
}

const t0 = Date.now();
const corKeys = onlyCor ? [onlyCor] : Object.keys(DATA.corridors).sort();

const summary = {
  builtAt: DATA.builtAt,
  corridorsScanned: 0,
  corridorsSkippedHub: 0,
  totalInversions: 0,
  confirmed: 0,
  pending: 0,
  noMidDwell: 0,
  weakDwellOnly: 0,
  diffTrackOrRule: 0,
  suspectedMiss: 0,
  bySubReason: {},
  byCorridor: {},
};

const suspectedList = [];
const pendingSample = [];

for (const ckey of corKeys) {
  const cor = DATA.corridors[ckey];
  if (!cor || !cor.trains) continue;
  if (cor.hubLink) {
    summary.corridorsSkippedHub++;
    continue;
  }
  summary.corridorsScanned++;
  const n = cor.stations.length;
  const codes = Object.keys(cor.trains);

  // Split trains into forward (rev=false) and reverse (rev=true), filtering to C-19 online trains
  const dirs = [[], []]; // 0=fwd, 1=rev
  const analyzeCache = {};

  function getRes(code) {
    if (!(code in analyzeCache)) {
      try {
        analyzeCache[code] = E.analyze(code, DATA, ckey);
      } catch (e) {
        analyzeCache[code] = null;
      }
    }
    return analyzeCache[code];
  }

  for (const code of codes) {
    const raw = cor.trains[code];
    if (!corDirOk(cor, raw)) continue;
    const info = realStopSeries(cor, raw);
    if (!info) continue;
    // Check C-19 online pace using original km
    const k0 = cor.stations[info.rev ? (n - 1 - info.ser[0].idx) : info.ser[0].idx].km;
    const k1 = cor.stations[info.rev ? (n - 1 - info.ser[info.ser.length - 1].idx) : info.ser[info.ser.length - 1].idx].km;
    const dt = info.ser[info.ser.length - 1].arr - info.ser[0].dep;
    if (k0 == null || k1 == null || dt <= 0) continue;
    const v = Math.abs(k1 - k0) / (dt / 60);
    if (cor.vmax != null && v > cor.vmax) continue;
    if (cor.refPace != null && v < cor.refPace * 0.45) continue;

    // Also check if planRoute actually uses this corridor for at least part of the train?
    // Keep track of whether planRoute uses ckey (diagnostic flag)
    const idxMap = new Map();
    for (const s of info.ser) idxMap.set(s.idx, s);
    dirs[info.rev ? 1 : 0].push({ code, rev: info.rev, ser: info.ser, idxMap });
  }

  const corStat = {
    name: cor.name,
    inversions: 0,
    confirmed: 0,
    pending: 0,
    noMidDwell: 0,
    weakDwellOnly: 0,
    diffTrackOrRule: 0,
    suspectedMiss: 0,
  };

  for (let d = 0; d < 2; d++) {
    const list = dirs[d];
    const m = list.length;
    for (let a = 0; a < m; a++) {
      const ta = list[a];
      for (let b = a + 1; b < m; b++) {
        const tb = list[b];
        // Find common stops in normalized index order
        const common = [];
        for (const sa of ta.ser) {
          const sb = tb.idxMap.get(sa.idx);
          if (sb) common.push([sa, sb]);
        }
        if (common.length < 2) continue;

        for (let k = 0; k < common.length - 1; k++) {
          const [sa0, sb0] = common[k];
          const [sa1, sb1] = common[k + 1];
          if (sa1.idx - sa0.idx < 2) continue; // adjacent stations, no intermediate station possible

          // Check both directions: ta overtakes tb, OR tb overtakes ta
          // Normalize departure diff at i0 into (-720, +720]
          let depDiff = ((sa0.dep - sb0.dep) % 1440 + 1440) % 1440;
          if (depDiff > 720) depDiff -= 1440;
          // depDiff > 0 means ta departed AFTER tb
          let fast, slow, sf0, sf1, ss0, ss1, gap;
          if (depDiff > 0 && depDiff <= MAX_INVERSION_GAP) {
            // Check arrival order on the same day-shifted reference:
            // shift ta so ta.dep(i0) = sb0.dep + depDiff
            const shiftA = (sb0.dep + depDiff) - sa0.dep;
            const arrA1 = sa1.arr + shiftA;
            if (arrA1 >= sb1.arr) continue; // no inversion
            fast = ta; slow = tb; sf0 = sa0; sf1 = sa1; ss0 = sb0; ss1 = sb1; gap = depDiff;
          } else if (depDiff < 0 && -depDiff <= MAX_INVERSION_GAP) {
            const gapB = -depDiff;
            const shiftB = (sa0.dep + gapB) - sb0.dep;
            const arrB1 = sb1.arr + shiftB;
            if (arrB1 >= sa1.arr) continue;
            fast = tb; slow = ta; sf0 = sb0; sf1 = sb1; ss0 = sa0; ss1 = sa1; gap = gapB;
          } else {
            continue;
          }

          summary.totalInversions++;
          corStat.inversions++;

          const res = getRes(fast.code);
          const lo = sf0.idx, hi = sf1.idx;

          // 1. Check hits in (lo, hi)
          const hitIn = (res && res.ok)
            ? res.hits.filter(h => h.code === slow.code && h.idx > lo && h.idx < hi)
            : [];
          if (hitIn.length) {
            summary.confirmed++;
            corStat.confirmed++;
            continue;
          }

          // 2. Check weak in (lo, hi)
          const weakIn = (res && res.ok)
            ? res.weak.filter(h => h.code === slow.code && h.idx > lo && h.idx < hi)
            : [];
          if (weakIn.length) {
            summary.pending++;
            corStat.pending++;
            if (pendingSample.length < 30) {
              pendingSample.push({
                corridor: ckey, name: cor.name, fast: fast.code, slow: slow.code,
                seg: `${sf0.name}→${sf1.name}`, station: weakIn[0].station,
                grade: weakIn[0].grade, margin: Math.round((weakIn[0].margin || 0) * 10) / 10,
                tags: weakIn[0].tags || [],
              });
            }
            continue;
          }

          // 3. Inspect slow's intermediate stops strictly inside (lo, hi)
          const slowMids = slow.ser.filter(s => s.idx > lo && s.idx < hi);
          const longWaits = slowMids.filter(s => s.dwell >= 5);
          const weakWaits = slowMids.filter(s => s.dwell >= 3 && s.dwell < 5);

          if (longWaits.length === 0 && weakWaits.length === 0) {
            summary.noMidDwell++;
            corStat.noMidDwell++;
            continue;
          }
          if (longWaits.length === 0 && weakWaits.length > 0) {
            summary.weakDwellOnly++;
            corStat.weakDwellOnly++;
            continue;
          }

          // 4. Slow HAS >=5 min wait(s) inside (lo, hi), yet engine produced NEITHER hit NOR weak!
          // Diagnose exact reason from res.rows / res.notes / bypass / fast dwell / margin!
          const rowByIdx = new Map();
          if (res && res.ok && res.rows) {
            for (const r of res.rows) rowByIdx.set(r.idx, r);
          }

          const waitDiag = longWaits.map(w => {
            const fr = rowByIdx.get(w.idx);
            if (!fr) {
              return { st: w.name, dwell: w.dwell, arr: w.arr, dep: w.dep, reason: 'bypassed_or_absent' };
            }
            if (fr.isStop && fr.dwell >= 5) {
              return { st: w.name, dwell: w.dwell, arr: w.arr, dep: w.dep, fastDwell: fr.dwell, reason: 'dual_long_stop' };
            }
            // Compute raw margin relative to slow's wait window (day-aligned)
            const fArr = fr.isStop ? fr.arr : fr.pass;
            const fDep = fr.isStop ? fr.dep : fr.pass;
            // Align fArr/fDep near w.arr
            let fa = fArr, fd = fDep;
            if (fa != null) {
              while (fa < w.arr - 720) { fa += 1440; fd += 1440; }
              while (fa > w.arr + 720) { fa -= 1440; fd -= 1440; }
            }
            const margin = (fa != null && fd != null)
              ? Math.min(fa - w.arr, w.dep - fd)
              : null;
            let sub = 'unknown';
            if (margin == null) sub = 'no_pass_time';
            else if (fr.isStop && margin < 0) sub = 'fast_stopped_neg_margin_c27';
            else if (margin >= -3) {
              // 进一步区分：是被 C-10 同对去重吞掉（已记了另一站的踩或被踩），还是 C-22/C-23/C-24 径路排除？
              const hasOtherHit = (res && res.ok) && (res.hits.some(h => h.code === slow.code) || res.weak.some(h => h.code === slow.code));
              const hasOppTaken = (res && res.ok) && (res.taken.some(h => h.code === slow.code) || res.takenWeak.some(h => h.code === slow.code));
              if (hasOppTaken) sub = 're_overtake_swallowed_by_c10';
              else if (hasOtherHit) sub = 'multi_overtake_same_pair_c10';
              else sub = 'c22_c23_c24_or_route_ev';
            }
            else if (margin >= -15 && longWaits.length > 1) sub = 'multi_wait_no_forced_c7';
            else if (margin < -15) sub = 'margin_over_15m';
            else sub = 'other_margin_neg';
            return {
              st: w.name, dwell: Math.round(w.dwell),
              wWin: `${hhmm(w.arr)}-${hhmm(w.dep)}`,
              fPass: hhmm(fa), fastStop: fr.isStop ? Math.round(fr.dwell) : 0,
              margin: margin == null ? null : Math.round(margin * 10) / 10,
              reason: sub,
            };
          });

          // Decide whether ALL waits are clearly structural/rule exclusions vs genuine suspected miss
          const allBypassOrDual = waitDiag.every(d2 =>
            d2.reason === 'bypassed_or_absent' || d2.reason === 'dual_long_stop'
          );
          // Also check if all waits are c22/c23/c24/route_ev (in-window margin >= -3, excluded by track/line rules)
          const bestDiag = waitDiag.slice().sort((x, y) => (y.margin ?? -999) - (x.margin ?? -999))[0];
          const primaryReason = allBypassOrDual ? bestDiag.reason : bestDiag.reason;

          if (allBypassOrDual) {
            summary.diffTrackOrRule++;
            corStat.diffTrackOrRule++;
            summary.bySubReason[primaryReason] = (summary.bySubReason[primaryReason] || 0) + 1;
            continue;
          }

          // Check if excluded by C-22/C-23/C-24/route_evidence vs true margin/multi-wait miss
          summary.bySubReason[primaryReason] = (summary.bySubReason[primaryReason] || 0) + 1;
          if (primaryReason === 'fast_stopped_neg_margin_c27') {
            summary.diffTrackOrRule++;
            corStat.diffTrackOrRule++;
            continue;
          }

          // Check whether BOTH trains actually route onto this corridor in planRoute (to separate true on-corridor misses from cross-corridor pool coincidences!)
          const pFast = E.planRoute(fast.code, DATA);
          const pSlow = E.planRoute(slow.code, DATA);
          const fastOnCor = !!(pFast && pFast.segs && pFast.segs.some(s => s.type === 'corridor' && s.key === ckey));
          const slowOnCor = !!(pSlow && pSlow.segs && pSlow.segs.some(s => s.type === 'corridor' && s.key === ckey));

          if (!fastOnCor || !slowOnCor) {
            summary.diffTrackOrRule++;
            corStat.diffTrackOrRule++;
            summary.bySubReason['off_planroute_corridor'] = (summary.bySubReason['off_planroute_corridor'] || 0) + 1;
            continue;
          }

          // P2 降噪（2026-12-01）：精准识别区间内物理分线与合法规则排除，归入 diffTrackOrRule（明细仍透明计入 bySubReason）
          const corSet = new Set(cor.stations.map(s => s.name));
          const extraSet = new Set(cor.lineExtra || []);
          const fFull = getFullRealNames(cor, cor.trains[fast.code]);
          const sFull = getFullRealNames(cor, cor.trains[slow.code]);
          if (hasOutsideStopBetween(fFull, sf0.name, sf1.name, corSet, extraSet) ||
              hasOutsideStopBetween(sFull, ss0.name, ss1.name, corSet, extraSet)) {
            summary.diffTrackOrRule++;
            corStat.diffTrackOrRule++;
            summary.bySubReason['detour_outside_corridor'] = (summary.bySubReason['detour_outside_corridor'] || 0) + 1;
            continue;
          }
          if (longWaits.every(w => isRouteEvExcluded(ckey, fast.code, slow.code, w.name))) {
            summary.diffTrackOrRule++;
            corStat.diffTrackOrRule++;
            summary.bySubReason['route_evidence_excl'] = (summary.bySubReason['route_evidence_excl'] || 0) + 1;
            continue;
          }
          if (primaryReason === 'c22_c23_c24_or_route_ev') {
            const ruleHits = longWaits.map(w => isC22OrC24aExcluded(corSet, fFull, sFull, fast.ser, slow.ser, w.idx, w.name));
            if (ruleHits.every(Boolean)) {
              summary.diffTrackOrRule++;
              corStat.diffTrackOrRule++;
              summary.bySubReason[ruleHits[0]] = (summary.bySubReason[ruleHits[0]] || 0) + 1;
              continue;
            }
          }

          summary.suspectedMiss++;
          corStat.suspectedMiss++;
          suspectedList.push({
            corridor: ckey,
            corName: cor.name,
            fast: fast.code,
            slow: slow.code,
            seg: `${sf0.name}→${sf1.name}`,
            fastTime: `${hhmm(sf0.dep)}-${hhmm(sf1.arr)}`,
            slowTime: `${hhmm(ss0.dep)}-${hhmm(ss1.arr)}`,
            nLongWaits: longWaits.length,
            primaryReason,
            waits: waitDiag,
          });
        }
      }
    }
  }

  if (corStat.inversions > 0) {
    summary.byCorridor[ckey] = corStat;
  }
}

const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
// Compute effective hit rate among inversions where slow actually has >=5m wait and isn't structurally excluded
const actionable = summary.confirmed + summary.pending + summary.suspectedMiss;
const hitRate = actionable ? (100 * (summary.confirmed + summary.pending) / actionable).toFixed(2) : '100.00';
const confRate = actionable ? (100 * summary.confirmed / actionable).toFixed(2) : '100.00';

console.log(`=== 全网「区间车次倒挂」数学铁律校验报告（数据日 ${DATA.builtAt}，耗时 ${elapsed}s） ===`);
console.log(`扫描走廊：${summary.corridorsScanned} 条（跳过枢纽联络段 ${summary.corridorsSkippedHub} 条）`);
console.log(`总计区间倒挂车对：${summary.totalInversions} 对`);
console.log(`  ✅ 已确认（A/B 级 hits）   : ${summary.confirmed}`);
console.log(`  🟡 已捕获（C 级待定 weak） : ${summary.pending}`);
console.log(`  ⚪ 慢车区间无 >=3分停站    : ${summary.noMidDwell}（并行线/技术停站未公开）`);
console.log(`  ⚪ 慢车仅 3-4分弱停站      : ${summary.weakDwellOnly}`);
console.log(`  ⚪ 规则/绕行/非主径路排除  : ${summary.diffTrackOrRule}`);
console.log(`  🚨 疑似真漏检（同线有>=5分窗未报）: ${summary.suspectedMiss}`);
console.log(`可判定同线倒挂（确认+待定+疑似漏检=${actionable} 对）：捕获率 ${hitRate}%（A/B 确认率 ${confRate}%）`);
console.log(`\n未进确认/待定的细分原因分布：`, summary.bySubReason);

// Sort corridors by suspectedMiss desc
const topCors = Object.entries(summary.byCorridor)
  .filter(([, v]) => v.suspectedMiss > 0)
  .sort((a, b) => b[1].suspectedMiss - a[1].suspectedMiss);
console.log(`\n疑似漏检按走廊排行（前 ${Math.min(15, topCors.length)}）：`);
for (const [k, v] of topCors.slice(0, 15)) {
  console.log(`  ${k.padEnd(20)} ${v.name.padEnd(10)} 疑似漏检=${String(v.suspectedMiss).padStart(3)} | 确认=${String(v.confirmed).padStart(4)} 待定=${String(v.pending).padStart(3)}`);
}

// Group suspected misses by primaryReason
const byReason = {};
for (const x of suspectedList) {
  (byReason[x.primaryReason] = byReason[x.primaryReason] || []).push(x);
}
console.log(`\n疑似漏检细分原因汇总：`);
for (const [r, arr] of Object.entries(byReason).sort((a, b) => b[1].length - a[1].length)) {
  console.log(`  - ${r}: ${arr.length} 对`);
  for (const ex of arr.slice(0, Math.min(5, topN))) {
    const wStr = ex.waits.map(w => `${w.st}(停${w.dwell}分 ${w.wWin}, 估过${w.fPass}, 余量${w.margin})`).join('；');
    console.log(`      [${ex.corridor}] ${ex.fast}(${ex.fastTime}) 超 ${ex.slow}(${ex.slowTime}) @${ex.seg} | ${wStr}`);
  }
}

if (outPath) {
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, JSON.stringify({ summary, suspectedMiss: suspectedList }, null, 2), 'utf8');
  console.log(`\n已写出完整明细到 ${outPath}`);
}
