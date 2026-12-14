#!/usr/bin/env node
// tools/audit_long_dwell.js — 全网「非枢纽长停 ≥8 分零踩雷达」审计工具
//
// 领域规律（铁路运行图常识）：
//   在非枢纽普通中间站，高铁正常办客停站一般为 2–3 分钟；
//   若中途停站达到 ≥8 分钟（尤其是 ≥10 分钟），极大概率是在待避后续快车。
//   若引擎对此类长停既未产出 A/B 确认（taken）也未产出 C 级待定（takenWeak），
//   便成为精准发现「慢车被速度门禁误踢 / 通过时刻偏移 / 规则误杀」的独立交叉雷达。
//
// 核心设计：
//   1. 枢纽站采用纯客观路网拓扑 + 全网始发终到频次判定，无手工硬编码站表：
//      isHub = (stLines >= 3) || (corCnt >= 3) || (origTerm >= 30)
//              || (inHubTransfers && (stLines >= 2 || origTerm >= 10))
//   2. 自动区分「高铁/客专/城际走廊」与「普速/混跑走廊」，避免普速技术长停淹没高信号告警。
//   3. 按 (code, station) 全网去重，只统计中途停站（排除全程真始发/真终到站）。
//   4. 对每一条非枢纽 0 踩长停，自动探查同向车池并归因：
//      - suspected_miss : 窗口内/附近存在同向快车（含倒挂/偏移/C-20 踢池/规则拦截疑点）
//      - rule_excluded  : 窗口内快车已被明确合法规则排除（C-25 双长停 / C-27 停站不交叉 / C-10 同对已记 / 分线绕行）
//      - no_passer      : 同向池在 [arr-15, dep+15] 范围内无任何跨站通过快车（多为图定缓冲或跨线池外车）
//
// 用法：
//   node tools/audit_long_dwell.js [--min-dwell 8] [--corridor jingguang_hs] [--out tmp/long_dwell_latest.json] [--top 15]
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
const minDwell = parseFloat(opt('--min-dwell', '8')) || 8;
const outPath = opt('--out', null);
const topN = parseInt(opt('--top', '15'), 10) || 15;

const t0 = Date.now();

function hhmm(m) {
  if (m == null || isNaN(m)) return '—';
  const x = ((Math.round(m) % 1440) + 1440) % 1440;
  return String(Math.floor(x / 60)).padStart(2, '0') + ':' + String(x % 60).padStart(2, '0');
}

// 1. 构建全网站点客观拓扑指标（用于区分枢纽大站与非枢纽普通中间站）
const hubTfSet = new Set();
for (const k of Object.keys(DATA.hubTransfers || {})) {
  for (const part of k.split('|')) hubTfSet.add(part);
}

const stCorCnt = {};
const trainOrig = {};
const trainTerm = {};
const corIsHsr = {};

for (const [ckey, cor] of Object.entries(DATA.corridors)) {
  if (!cor) continue;
  if (!cor.hubLink) {
    for (const s of cor.stations || []) {
      stCorCnt[s.name] = (stCorCnt[s.name] || 0) + 1;
    }
  }
  const trains = cor.trains || {};
  const codes = Object.keys(trains);
  let gCnt = 0;
  const n = (cor.stations || []).length;
  const ext = cor.ext || [];
  const nameOf = (idx) => idx < n ? cor.stations[idx].name : ext[idx - n];
  for (const code of codes) {
    if (/^G/.test(code)) gCnt++;
    const raw = trains[code];
    if (!raw || !raw.length) continue;
    let firstNm = null, lastNm = null;
    for (let i = 0; i < raw.length; i++) {
      if (raw[i][3]) continue; // skip virtual junction point
      const nm = nameOf(raw[i][0]);
      if (!nm) continue;
      if (firstNm === null) firstNm = nm;
      lastNm = nm;
    }
    if (firstNm && !trainOrig[code]) trainOrig[code] = firstNm;
    if (lastNm && !trainTerm[code]) trainTerm[code] = lastNm;
  }
  const gRatio = codes.length ? gCnt / codes.length : 0;
  const nm = cor.name || '';
  const isPuExplicit = /_pu$/.test(ckey) || /普速/.test(nm) || (cor.vmax != null && cor.vmax <= 185);
  const nameHsr = /高铁|高速|客专|城际/.test(nm) && !/普速/.test(nm);
  corIsHsr[ckey] = !isPuExplicit && (
    ((cor.vmax || 0) >= 200) || ((cor.refPace || 0) >= 150) || nameHsr || (gRatio >= 0.40)
  );
}

const stOrigTerm = {};
for (const fn of Object.values(trainOrig)) stOrigTerm[fn] = (stOrigTerm[fn] || 0) + 1;
for (const ln of Object.values(trainTerm)) stOrigTerm[ln] = (stOrigTerm[ln] || 0) + 1;

function stationMeta(name) {
  const sl = (DATA.stLines && DATA.stLines[name]) ? DATA.stLines[name].length : 0;
  const cc = stCorCnt[name] || 0;
  const ot = stOrigTerm[name] || 0;
  const ht = hubTfSet.has(name);
  const isHub = (sl >= 3) || (cc >= 3) || (ot >= 30) || (ht && (sl >= 2 || ot >= 10));
  return { stLines: sl, corCnt: cc, origTerm: ot, hubTf: ht, isHub };
}

// 提取单调真实停站序列（规范化到行进方向 idx = 0..n-1）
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
  const out = [];
  let last = -1, ref = null;
  for (let i = 0; i < raw.length; i++) {
    if (raw[i][3]) continue; // skip virtual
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
    const origIdx = rev ? (n - 1 - idx) : idx;
    out.push({
      idx, origIdx, arr: a, dep: d, dwell: d - a,
      name: cor.stations[origIdx].name,
      km: cor.stations[origIdx].km,
    });
    last = idx;
    ref = d;
  }
  return out.length >= 2 ? { rev, ser: out } : null;
}

// 官方线站表索引（与 engine.js linesBetween 同口径）
const STA_LINE_MAP = {};
for (const [ln, arr] of Object.entries(DATA.lineSta || {})) {
  for (const s of arr) (STA_LINE_MAP[s] = STA_LINE_MAP[s] || []).push(ln);
}
function linesBetweenLocal(a, b) {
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

// 与 engine.js linePaceOk（含 C-19 / C-20 / C-20b / C-20c / 单段限速离廊豁免）同口径
function checkLinePace(cor, info, code) {
  const ser = info.ser;
  if (!ser || ser.length < 2) return { ok: true, reason: null };
  const raw = code && cor.trains && cor.trains[code];
  const n = cor.stations.length, ext = cor.ext || [];
  const cSet = new Set(cor.stations.map(s => s.name));
  const eSet = new Set(cor.lineExtra || []);
  const segDetour = new Array(ser.length - 1).fill(false);
  const slices = [];
  let hasDetour = false;
  if (raw) {
    const fullReal = [];
    for (let q = 0; q < raw.length; q++) {
      if (raw[q][3]) continue;
      const ri = raw[q][0];
      fullReal.push(ri < n ? cor.stations[ri].name : ext[ri - n]);
    }
    let cur = [ser[0]];
    for (let j = 0; j < ser.length - 1; j++) {
      let detour = false;
      const ia = fullReal.indexOf(ser[j].name);
      const ib = ia >= 0 ? fullReal.indexOf(ser[j + 1].name, ia + 1) : -1;
      if (ia >= 0 && ib > ia + 1) {
        for (let q = ia + 1; q < ib; q++) {
          if (fullReal[q] && !cSet.has(fullReal[q]) && !eSet.has(fullReal[q])) { detour = true; break; }
        }
      }
      segDetour[j] = detour;
      if (detour) { hasDetour = true; if (cur.length >= 2) slices.push(cur); cur = [ser[j + 1]]; }
      else cur.push(ser[j + 1]);
    }
    if (cur.length >= 2) slices.push(cur);
  }

  const vlim = (cor.vmaxSeg != null) ? Number(cor.vmaxSeg) : ((cor.vmax != null) ? Number(cor.vmax) : E.CFG.MAX_PLAUSIBLE_KPH);
  let vlimDetourHit = false;
  if (vlim < E.CFG.MAX_PLAUSIBLE_KPH) {
    for (let j = 0; j < ser.length - 1; j++) {
      const ka = ser[j].km, kb = ser[j + 1].km;
      const dts = ser[j + 1].arr - ser[j].dep;
      if (ka != null && kb != null && dts > 0) {
        const dk = Math.abs(kb - ka);
        if (dk >= 30 && (dk / (dts / 60)) > vlim) {
          if (segDetour[j]) vlimDetourHit = true;
          else return { ok: false, reason: 'c19_vmax', pace: Math.round((dk / (dts / 60)) * 10) / 10, vmax: vlim };
        }
      }
    }
  }

  function hasValidNonDetourSlice() {
    if (!hasDetour || !slices.length) return false;
    for (const sl of slices) {
      const sk0 = sl[0].km, sk1 = sl[sl.length - 1].km;
      if (sk0 == null || sk1 == null) continue;
      const sd = Math.abs(sk1 - sk0), sdt = sl[sl.length - 1].arr - sl[0].dep;
      if (sd < 50 || sdt <= 0) continue;
      const sp = sd / (sdt / 60);
      if (cor.vmax && sp > cor.vmax) continue;
      if (!cor.refPace || sp >= cor.refPace * 0.5) return true;
      let smdw = 0, swait = false;
      for (let q = 1; q < sl.length - 1; q++) { smdw += sl[q].dwell; if (sl[q].dwell >= E.CFG.MIN_DWELL_FOR_WAIT) swait = true; }
      const srdt = sdt - smdw;
      if (swait && srdt > 0 && (sd / (srdt / 60)) >= cor.refPace * E.CFG.C20_RUN_RATIO) return true;
    }
    return false;
  }

  if (vlimDetourHit) {
    if (hasValidNonDetourSlice()) return { ok: true, reason: null };
    return { ok: false, reason: 'c19_vmax', vmax: vlim };
  }

  const k0 = ser[0].km, k1 = ser[ser.length - 1].km;
  if (k0 == null || k1 == null) return { ok: true, reason: null };
  const dt = ser[ser.length - 1].arr - ser[0].dep;
  if (dt <= 0) return { ok: true, reason: null };
  const dist = Math.abs(k1 - k0);
  if (dist < 50) return { ok: true, reason: null };
  const pace = dist / (dt / 60);
  if (cor.vmax && pace > cor.vmax) {
    if (hasDetour && hasValidNonDetourSlice()) return { ok: true, reason: null, pace: Math.round(pace * 10) / 10 };
    return { ok: false, reason: 'c19_vmax', pace: Math.round(pace * 10) / 10, vmax: cor.vmax };
  }
  if (cor.refPace && pace < cor.refPace * 0.5) {
    let midDw = 0, hasWait = false;
    for (let j = 1; j < ser.length - 1; j++) {
      midDw += ser[j].dwell;
      if (ser[j].dwell >= E.CFG.MIN_DWELL_FOR_WAIT) hasWait = true;
    }
    const runDt = dt - midDw;
    const runPace = runDt > 0 ? dist / (runDt / 60) : 0;
    if (hasWait && runDt > 0 && runPace >= cor.refPace * E.CFG.C20_RUN_RATIO) {
      return { ok: true, reason: null, pace: Math.round(pace * 10) / 10 };
    }
    if (raw) {
      if (!hasDetour) {
        if (hasWait && ser.length >= 3) {
          const cruiseDt = runDt - (ser.length - 2) * E.CFG.C20_STOP_LOSS;
          if (cruiseDt > 0 && (dist / (cruiseDt / 60)) >= cor.refPace * E.CFG.C20_CRUISE_RATIO) {
            return { ok: true, reason: null, pace: Math.round(pace * 10) / 10 };
          }
        }
      } else {
        for (const sl of slices) {
          const hasUniq = sl.some(s => DATA.stLines && DATA.stLines[s.name] && DATA.stLines[s.name].length === 1);
          let hasUniqPair = false;
          if (!hasUniq) {
            for (let q = 0; q < sl.length - 1; q++) {
              const lb = linesBetweenLocal(sl[q].name, sl[q + 1].name);
              if (lb && lb.length === 1) { hasUniqPair = true; break; }
            }
          }
          if (!hasUniq && !hasUniqPair) continue;
          const sk0 = sl[0].km, sk1 = sl[sl.length - 1].km;
          if (sk0 == null || sk1 == null) continue;
          const sd = Math.abs(sk1 - sk0), sdt = sl[sl.length - 1].arr - sl[0].dep;
          if (sd < 50 || sdt <= 0) continue;
          const sp = sd / (sdt / 60);
          if (cor.vmax && sp > cor.vmax) continue;
          if (hasUniq) {
            if (sp >= cor.refPace * 0.5) return { ok: true, reason: null, pace: Math.round(sp * 10) / 10 };
            let smdw = 0, swait = false;
            for (let q = 1; q < sl.length - 1; q++) { smdw += sl[q].dwell; if (sl[q].dwell >= E.CFG.MIN_DWELL_FOR_WAIT) swait = true; }
            const srdt = sdt - smdw;
            if (swait && srdt > 0 && (sd / (srdt / 60)) >= cor.refPace * E.CFG.C20_RUN_RATIO) {
              return { ok: true, reason: null, pace: Math.round(sp * 10) / 10 };
            }
          } else if (sp >= cor.refPace * E.CFG.C20_SLICE_UNIQ_RATIO) {
            return { ok: true, reason: null, pace: Math.round(sp * 10) / 10 };
          }
        }
      }
    }
    return {
      ok: false, reason: 'c20_pace',
      pace: Math.round(pace * 10) / 10,
      runPace: Math.round(runPace * 10) / 10,
      refPace: cor.refPace,
    };
  }
  return { ok: true, reason: null, pace: Math.round(pace * 10) / 10 };
}

// 全局缓存
const analyzeCache = new Map();
function getAnalyze(ckey, code) {
  const key = ckey + '|' + code;
  if (!analyzeCache.has(key)) {
    try {
      analyzeCache.set(key, E.analyze(code, DATA, ckey));
    } catch (e) {
      analyzeCache.set(key, null);
    }
  }
  return analyzeCache.get(key);
}

const planCache = new Map();
function getPlanCorridors(code) {
  if (!planCache.has(code)) {
    const s = new Set();
    try {
      const p = E.planRoute(code, DATA);
      if (p && p.segs) {
        for (const seg of p.segs) {
          if (seg.type === 'corridor' && seg.key) s.add(seg.key);
        }
      }
    } catch (e) {}
    planCache.set(code, s);
  }
  return planCache.get(code);
}

// 走廊同向池索引缓存（按需构建）
const corDirIndexCache = new Map();
function getCorDirIndex(ckey) {
  if (corDirIndexCache.has(ckey)) return corDirIndexCache.get(ckey);
  const cor = DATA.corridors[ckey];
  const dirs = [[], []]; // 0=fwd, 1=rev
  const trains = cor.trains || {};
  for (const code of Object.keys(trains)) {
    const info = realStopSeries(cor, trains[code]);
    if (!info) continue;
    const paceChk = checkLinePace(cor, info, code);
    const idxMap = new Map();
    for (const s of info.ser) idxMap.set(s.idx, s);
    dirs[info.rev ? 1 : 0].push({ code, rev: info.rev, ser: info.ser, idxMap, paceChk });
  }
  corDirIndexCache.set(ckey, dirs);
  return dirs;
}

// 对齐时刻 t 到基准窗口附近
function alignNear(t, ref) {
  let x = t;
  while (x < ref - 720) x += 1440;
  while (x > ref + 720) x -= 1440;
  return x;
}

// 动车组 / 市域动车字头（兼容 2026 第二批字头改革：X/G/T/K/D/C/S，排除货运动车 DH）；
// 第一批改革已将普速 T/K 迁出至 Z/N/V，其余（Z/N/V/Y/L/数字）为普速。
function isEmuCode(code) {
  const s = String(code || '').toUpperCase();
  if (!s || s.startsWith('DH')) return false;
  return /^[XGTKDCS]/.test(s);
}

// 2. 第一阶段：收集全网所有候选非枢纽中间长停事件，并按 (code, station) 合并主走廊
const corKeys = onlyCor ? [onlyCor] : Object.keys(DATA.corridors).sort();
const eventMap = new Map(); // key = code + '|' + station -> best candidate
let corridorsScanned = 0;
let corridorsSkippedHub = 0;

for (const ckey of corKeys) {
  const cor = DATA.corridors[ckey];
  if (!cor || !cor.trains) continue;
  if (cor.hubLink) {
    corridorsSkippedHub++;
    continue;
  }
  corridorsScanned++;
  const n = cor.stations.length;
  const trains = cor.trains;
  for (const code of Object.keys(trains)) {
    const raw = trains[code];
    // 快速初筛：是否存在任意本站真实停站 >= minDwell
    let hasLong = false;
    for (let i = 0; i < raw.length; i++) {
      const r = raw[i];
      if (r[3] || r[0] >= n || r[1] == null || r[2] == null) continue;
      let dw = r[2] - r[1];
      if (dw < 0 && r[1] - r[2] >= 30) dw += 1440;
      if (dw >= minDwell) { hasLong = true; break; }
    }
    if (!hasLong) continue;

    const info = realStopSeries(cor, raw);
    if (!info) continue;
    const orig = trainOrig[code];
    const term = trainTerm[code];

    for (let si = 0; si < info.ser.length; si++) {
      const st = info.ser[si];
      if (st.dwell < minDwell) continue;
      // 严格排除全程真始发/真终到站
      if (st.name === orig || st.name === term) continue;

      const evKey = code + '|' + st.name;
      const isInternal = (si > 0 && si < info.ser.length - 1);
      const isCorEnd = (st.origIdx === 0 || st.origIdx === n - 1);
      const planCors = getPlanCorridors(code);
      const onPlan = planCors.has(ckey);
      // 优先级：planRoute 主走廊 > 非 supplement 走廊 > 该站不是走廊端站 > 车次在走廊内非首末停站 > 站默认走廊
      const score = (onPlan ? 100 : 0)
        + (!cor.supplement ? 20 : 0)
        + (!isCorEnd ? 10 : 0)
        + (isInternal ? 5 : 0)
        + (DATA.stationDefault && DATA.stationDefault[st.name] === ckey ? 3 : 0);

      let ev = eventMap.get(evKey);
      if (!ev) {
        ev = {
          code, station: st.name, dwell: Math.round(st.dwell),
          arr: st.arr, dep: st.dep,
          isEmu: isEmuCode(code),
          meta: stationMeta(st.name),
          bestScore: score,
          primaryCor: ckey,
          primaryInfo: info,
          primarySt: st,
          primaryOnPlan: onPlan,
          primaryIsCorEnd: isCorEnd,
          allCors: [ckey],
        };
        eventMap.set(evKey, ev);
      } else {
        if (!ev.allCors.includes(ckey)) ev.allCors.push(ckey);
        if (score > ev.bestScore) {
          ev.bestScore = score;
          ev.primaryCor = ckey;
          ev.primaryInfo = info;
          ev.primarySt = st;
          ev.primaryOnPlan = onPlan;
          ev.primaryIsCorEnd = isCorEnd;
        }
      }
    }
  }
}

// 3. 第二阶段：逐事件核对引擎结果，并对非枢纽 0 踩事件做同向快车穿透归因
function makeBucketStats() {
  return {
    total: 0, total10: 0,
    hitAB: 0, hitAB10: 0,
    hitC: 0, hitC10: 0,
    zero: 0, zero10: 0,
    suspectedMiss: 0, suspectedMiss10: 0,
    ruleExcluded: 0, ruleExcluded10: 0,
    noPasser: 0, noPasser10: 0,
    bySubReason: {},
  };
}

const summary = {
  builtAt: DATA.builtAt,
  minDwell,
  corridorsScanned,
  corridorsSkippedHub,
  hsrNonHub: makeBucketStats(),
  puNonHub: makeBucketStats(),
  hsrHub: { total: 0, hitAB: 0, hitC: 0, zero: 0 },
  puHub: { total: 0, hitAB: 0, hitC: 0, zero: 0 },
  byCorridor: {},
};

const suspectedMisses = [];
const ruleExcludedSample = [];

function recordBucket(b, is10, status, subReason) {
  b.total++;
  if (is10) b.total10++;
  if (status === 'hit_ab') { b.hitAB++; if (is10) b.hitAB10++; }
  else if (status === 'hit_c') { b.hitC++; if (is10) b.hitC10++; }
  else {
    b.zero++; if (is10) b.zero10++;
    if (status === 'suspected_miss') { b.suspectedMiss++; if (is10) b.suspectedMiss10++; }
    else if (status === 'rule_excluded') { b.ruleExcluded++; if (is10) b.ruleExcluded10++; }
    else { b.noPasser++; if (is10) b.noPasser10++; }
    if (subReason) b.bySubReason[subReason] = (b.bySubReason[subReason] || 0) + 1;
  }
}

function diagnoseZeroHit(ev) {
  const ckey = ev.primaryCor;
  const cor = DATA.corridors[ckey];
  const st = ev.primarySt;
  const info = ev.primaryInfo;
  const res = getAnalyze(ckey, ev.code);

  // 检查目标车是否在线路速度门禁内
  const tPace = checkLinePace(cor, info, ev.code);
  const tBypassed = !!(res && res.ok && res.rows && !res.rows.some(r => r.name === ev.station));

  // 在主走廊同向池内搜索所有跨越或停靠该站的潜在快车
  const dirs = getCorDirIndex(ckey);
  const sameDir = dirs[info.rev ? 1 : 0];
  const candidates = [];

  for (const other of sameDir) {
    if (other.code === ev.code) continue;
    const oser = other.ser;
    const oFirst = oser[0].idx, oLast = oser[oser.length - 1].idx;
    if (st.idx < oFirst || st.idx > oLast) continue;

    // 快速几何/时刻预估 other 到达或通过 st.idx 的时刻
    const exactStop = other.idxMap.get(st.idx);
    let estPass = null;
    let isOtherStop = false;
    let otherDwell = 0;
    let hasInversion = false;

    if (exactStop) {
      isOtherStop = true;
      otherDwell = exactStop.dwell;
      estPass = alignNear(exactStop.arr, st.arr);
    } else {
      // 找紧邻跨越 st.idx 的前后两真实停站
      let prev = null, next = null;
      for (let i = 0; i < oser.length - 1; i++) {
        if (oser[i].idx < st.idx && oser[i + 1].idx > st.idx) {
          prev = oser[i]; next = oser[i + 1]; break;
        }
      }
      if (!prev || !next) continue;
      // 距离比例插值（仅用于快速筛选 ±20 分候选车）
      const k0 = prev.km, k1 = next.km, ks = st.km;
      let frac;
      if (k0 != null && k1 != null && ks != null && k1 !== k0) {
        frac = (ks - k0) / (k1 - k0);
      } else {
        frac = (st.idx - prev.idx) / (next.idx - prev.idx);
      }
      if (frac <= 0 || frac >= 1) continue;
      const rawEst = prev.dep + frac * (next.arr - prev.dep);
      estPass = alignNear(rawEst, st.arr);

      // 同时检查两车在 st.idx 两侧相邻共停站是否形成铁律倒挂（Δ 翻转）
      let prevCommon = null, nextCommon = null;
      for (const s of info.ser) {
        const os = other.idxMap.get(s.idx);
        if (!os) continue;
        if (s.idx < st.idx) prevCommon = [s, os];
        else if (s.idx > st.idx && !nextCommon) nextCommon = [s, os];
      }
      if (prevCommon && nextCommon) {
        const [ts0, os0] = prevCommon;
        const [ts1, os1] = nextCommon;
        let depDiff = ((os0.dep - ts0.dep) % 1440 + 1440) % 1440;
        if (depDiff > 720) depDiff -= 1440;
        if (depDiff > 0 && depDiff <= 360) {
          const shift = (ts0.dep + depDiff) - os0.dep;
          if (os1.arr + shift < ts1.arr) hasInversion = true;
        }
      }
    }

    // 检查 other 在跨越 st.idx 的相邻两真实站间是否离开了本走廊（C-23 passerLeftLine）
    let otherLeftLine = false;
    if (!exactStop) {
      const oRaw = cor.trains[other.code] || [];
      const nCor = cor.stations.length;
      const extCor = cor.ext || [];
      const oFullReal = [];
      for (let q = 0; q < oRaw.length; q++) {
        if (oRaw[q][3]) continue;
        const ri = oRaw[q][0];
        oFullReal.push(ri < nCor ? cor.stations[ri].name : extCor[ri - nCor]);
      }
      // 找跨越 st.idx 的前后两站名
      let pNm = null, nNm = null;
      for (let q = 0; q < oser.length - 1; q++) {
        if (oser[q].idx < st.idx && oser[q + 1].idx > st.idx) {
          pNm = oser[q].name; nNm = oser[q + 1].name; break;
        }
      }
      if (pNm && nNm) {
        const ia = oFullReal.indexOf(pNm);
        const ib = ia >= 0 ? oFullReal.indexOf(nNm, ia + 1) : -1;
        if (ia >= 0 && ib > ia + 1) {
          const cSet = new Set(cor.stations.map(s => s.name));
          const eSet = new Set(cor.lineExtra || []);
          for (let q = ia + 1; q < ib; q++) {
            if (oFullReal[q] && !cSet.has(oFullReal[q]) && !eSet.has(oFullReal[q])) {
              otherLeftLine = true; break;
            }
          }
        }
      }
    }

    // 粗筛：几何估算必须落在本站停站窗口 ±20 分内（跨小时/跨其他站的倒挂不归因到本站）
    const estMargin = Math.min(estPass - st.arr, st.dep - estPass);
    if (estMargin < -20) continue;
    if (otherLeftLine) {
      if (estMargin >= -3) {
        candidates.push({
          code: other.code, kind: 'rule_excluded', sub: 'c23_passer_left_line',
          estPass, enginePass: null, margin: Math.round(estMargin * 10) / 10,
          otherDwell: Math.round(otherDwell), hasInversion: false,
        });
      }
      continue;
    }
    // 检查在前一个最近共同停站，other 是否原本就早于目标车发车（前车在前不算越行）
    let otherWasAhead = false;
    if (!hasInversion) {
      let prevC = null;
      for (const s of info.ser) {
        const os = other.idxMap.get(s.idx);
        if (os && s.idx < st.idx) prevC = [s, os];
      }
      if (prevC) {
        let dd = ((prevC[1].dep - prevC[0].dep) % 1440 + 1440) % 1440;
        if (dd > 720) dd -= 1440;
        if (dd < -2) otherWasAhead = true;
      }
    }
    // 只有 estPass 落在本站窗口 ±15 分内，区间倒挂才具备本站相关性
    const localInversion = hasInversion && (estMargin >= -15);

    // 若通过方在本站也停 ≥5 分，直接按 C-25 记为合法排除
    if (isOtherStop && otherDwell >= E.CFG.MIN_DWELL_FOR_WAIT) {
      candidates.push({
        code: other.code, kind: 'rule_excluded', sub: 'c25_dual_long_stop',
        estPass, enginePass: estPass, margin: null, otherDwell: Math.round(otherDwell), hasInversion: localInversion,
      });
      continue;
    }

    // 查 other 自己有没有被 C-19 / C-20 挡掉
    if (!other.paceChk.ok) {
      // 只有真正落进窗口内 [arr - 3, dep + 3] 才关注（防慢普速路过干扰）
      if (estMargin >= -3) {
        // 普速走廊被 C-19 挡掉的高铁车、或高铁走廊被 C-20 挡掉的普速/跨线低速车，属合法并行线防串线
        const otherIsEmu = isEmuCode(other.code);
        const isParallelFilter =
          (other.paceChk.reason === 'c19_vmax' && !corIsHsr[ckey] && otherIsEmu) ||
          (other.paceChk.reason === 'c20_pace' && corIsHsr[ckey] && (!otherIsEmu || !localInversion));
        candidates.push({
          code: other.code,
          kind: isParallelFilter ? 'rule_excluded' : 'suspected_miss',
          sub: (isParallelFilter ? 'parallel_' : 'other_') + other.paceChk.reason,
          estPass, enginePass: null, margin: Math.round(estMargin * 10) / 10,
          otherDwell: Math.round(otherDwell), hasInversion: localInversion,
        });
      }
      continue;
    }

    // 目标车自己被 C-19 / C-20 踢出池了，但窗口内有合法同线快车通过！
    if (!tPace.ok) {
      if (localInversion || estMargin >= -3) {
        // 高铁走廊上把非动车组（Z/N/V/Y/L/数字等并行普速车）按 C-20 踢出，或普速走廊把动车组按 C-19 踢出，
        // 属于合法的并行线防串线，不应记为漏检！
        const isParallelTarget =
          (tPace.reason === 'c20_pace' && corIsHsr[ckey] && !ev.isEmu) ||
          (tPace.reason === 'c19_vmax' && !corIsHsr[ckey] && ev.isEmu);
        candidates.push({
          code: other.code,
          kind: isParallelTarget ? 'rule_excluded' : 'suspected_miss',
          sub: (isParallelTarget ? 'parallel_target_' : 'target_') + tPace.reason,
          estPass, enginePass: estPass,
          margin: Math.round(estMargin * 10) / 10,
          otherDwell: Math.round(otherDwell), hasInversion: localInversion,
        });
      }
      continue;
    }

    // 查径路几何否决（C2-B-GEO / C2-B-GEO-STRONG）：若 GTFS 实证 other 根本不经过本站，属合法排除
    const revEv = global.window.ROUTE_EVIDENCE;
    if (revEv && revEv.meta && revEv.meta.data_day === DATA.builtAt) {
      let geoExcl = false;
      for (const fld of ['excl_strong', 'excl']) {
        const byT = revEv[fld] && revEv[fld][ckey];
        const prs = byT && byT[other.code];
        if (prs && prs.some(p => p[0] === ev.station && p[1] === ev.code)) { geoExcl = true; break; }
      }
      if (geoExcl) {
        candidates.push({
          code: other.code, kind: 'rule_excluded', sub: 'route_evidence_excl',
          estPass, enginePass: null, margin: Math.round(estMargin * 10) / 10,
          otherDwell: Math.round(otherDwell), hasInversion: false,
        });
        continue;
      }
    }

    // 查引擎对 other 在本走廊的实际推算过站时刻
    const oRes = getAnalyze(ckey, other.code);
    const oRow = (oRes && oRes.ok && oRes.rows) ? oRes.rows.find(r => r.name === ev.station) : null;

    if (!oRow) {
      // other 被绕行规则跳过了该站（例如跑联络线绕行）
      if (estMargin >= -3) {
        candidates.push({
          code: other.code, kind: 'rule_excluded', sub: 'other_bypassed_station',
          estPass, enginePass: null, margin: null, otherDwell: Math.round(otherDwell), hasInversion: localInversion,
        });
      }
      continue;
    }

    const engArr = alignNear(oRow.isStop ? oRow.arr : oRow.pass, st.arr);
    const engDep = alignNear(oRow.isStop ? oRow.dep : oRow.pass, st.arr);
    const engMargin = Math.min(engArr - st.arr, st.dep - engDep);

    // 过滤既没在引擎窗口附近（±3分）也没在几何窗口附近（±3分）且无本站相关倒挂的车
    if (!localInversion && engMargin < -3 && estMargin < -3) continue;

    // C-27：对方在本站真实停靠且余量 < 0 → 没越行
    if (oRow.isStop && engMargin < 0) {
      candidates.push({
        code: other.code, kind: 'rule_excluded', sub: 'c27_stopped_no_cross',
        estPass, enginePass: engArr, margin: Math.round(engMargin * 10) / 10,
        otherDwell: Math.round(otherDwell), hasInversion: localInversion,
      });
      continue;
    }

    // 检查是否被 C-10 在走廊另一站已经记过了「other 踩 ev.code」
    const alreadyTakenOtherSt = !!(res && res.ok && (
      (res.taken || []).some(t => t.code === other.code) ||
      (res.takenWeak || []).some(t => t.code === other.code)
    ));
    if (alreadyTakenOtherSt) {
      candidates.push({
        code: other.code, kind: 'rule_excluded', sub: 'c10_same_pair_other_st',
        estPass, enginePass: engArr, margin: Math.round(engMargin * 10) / 10,
        otherDwell: Math.round(otherDwell), hasInversion: localInversion,
      });
      continue;
    }

    // 检查两车是否都在 planRoute 主走廊上
    const otherOnPlan = getPlanCorridors(other.code).has(ckey);
    if (!ev.primaryOnPlan || !otherOnPlan) {
      candidates.push({
        code: other.code, kind: 'rule_excluded', sub: 'off_planroute_corridor',
        estPass, enginePass: engArr, margin: Math.round(engMargin * 10) / 10,
        otherDwell: Math.round(otherDwell), hasInversion: localInversion,
      });
      continue;
    }

    // 现在剩下的都是「双车同在 planRoute 主走廊 + 非双长停 + 非 C-27 + 非 C-10 重复」！
    if (engMargin >= -3) {
      // 引擎算出来的过站时刻就在窗口 [-3, +∞) 内，却没报出 → C-22/C-23/C-24 分场分线或 C2-B-GEO 排除
      // 若同时存在本站相关铁律倒挂，列为高危 suspected_miss；否则无倒挂大概率是合法的同站不同线/出站分岔排除
      candidates.push({
        code: other.code,
        kind: localInversion ? 'suspected_miss' : 'rule_excluded',
        sub: localInversion ? 'c22_c24_or_geo_with_flip' : 'c22_c24_or_geo_no_flip',
        estPass, enginePass: engArr, margin: Math.round(engMargin * 10) / 10,
        otherDwell: Math.round(otherDwell), hasInversion: localInversion,
      });
    } else {
      // 引擎算出来的过站时刻落到窗口外 (< -3)，但几何估算落进窗口 [-3, +∞) 或存在本站相关倒挂！
      const shiftDiff = Math.abs(engArr - estPass);
      const isStrongShift = (localInversion && engMargin >= -25) || (!otherWasAhead && estMargin >= 0 && shiftDiff >= 6);
      if (isStrongShift) {
        candidates.push({
          code: other.code, kind: 'suspected_miss',
          sub: localInversion ? 'pass_time_shifted_flip' : 'pass_time_shifted_est',
          estPass, enginePass: engArr, margin: Math.round(engMargin * 10) / 10,
          estMargin: Math.round(estMargin * 10) / 10,
          otherDwell: Math.round(otherDwell), hasInversion: localInversion,
        });
      }
    }
  }

  if (tBypassed) {
    return { status: 'rule_excluded', subReason: 'target_bypassed_station', passers: [] };
  }

  const susp = candidates.filter(c => c.kind === 'suspected_miss');
  if (susp.length > 0) {
    // 按优先级排序：有倒挂 > 目标车被 C-20 踢出池 > 余量最接近/最大
    susp.sort((a, b) => (b.hasInversion - a.hasInversion) || ((b.margin ?? -999) - (a.margin ?? -999)));
    return { status: 'suspected_miss', subReason: susp[0].sub, passers: susp.slice(0, 4) };
  }

  const excl = candidates.filter(c => c.kind === 'rule_excluded');
  if (excl.length > 0) {
    // 优先报告 C-10 / C-25 / C-22-C-24 等最具说明力的排除原因
    return { status: 'rule_excluded', subReason: excl[0].sub, passers: excl.slice(0, 3) };
  }

  // 若目标车自己被 C-19/C-20 踢出池但也没查到任何同向快车，标出原因
  if (!tPace.ok) {
    return { status: 'no_passer', subReason: 'no_passer_and_target_' + tPace.reason, passers: [] };
  }
  return { status: 'no_passer', subReason: ev.primaryIsCorEnd ? 'no_passer_cor_end' : 'no_passer_in_window', passers: [] };
}

for (const ev of eventMap.values()) {
  const isHsr = corIsHsr[ev.primaryCor];
  const is10 = ev.dwell >= 10;

  // 在覆盖该站的所有走廊中，只要任意一条抓到了该车在该站的 taken / takenWeak，即算命中
  let abCnt = 0, cCnt = 0;
  for (const ck of ev.allCors) {
    const res = getAnalyze(ck, ev.code);
    if (!res || !res.ok) continue;
    for (const t of res.taken || []) {
      if (t.station === ev.station) abCnt++;
    }
    for (const t of res.takenWeak || []) {
      if (t.station === ev.station) cCnt++;
    }
  }

  // 枢纽站单独计数，不进非枢纽零踩告警
  if (ev.meta.isHub) {
    const hb = isHsr ? summary.hsrHub : summary.puHub;
    hb.total++;
    if (abCnt > 0) hb.hitAB++;
    else if (cCnt > 0) hb.hitC++;
    else hb.zero++;
    continue;
  }

  const bucket = isHsr ? summary.hsrNonHub : summary.puNonHub;
  const ck = ev.primaryCor;
  if (!summary.byCorridor[ck]) {
    summary.byCorridor[ck] = {
      name: DATA.corridors[ck].name,
      isHsr,
      total: 0, total10: 0, hitAB: 0, hitC: 0,
      zero: 0, suspectedMiss: 0, ruleExcluded: 0, noPasser: 0,
    };
  }
  const cs = summary.byCorridor[ck];
  cs.total++;
  if (is10) cs.total10++;

  if (abCnt > 0) {
    cs.hitAB++;
    recordBucket(bucket, is10, 'hit_ab', null);
  } else if (cCnt > 0) {
    cs.hitC++;
    recordBucket(bucket, is10, 'hit_c', null);
  } else {
    cs.zero++;
    const diag = diagnoseZeroHit(ev);
    recordBucket(bucket, is10, diag.status, diag.subReason);
    if (diag.status === 'suspected_miss') {
      cs.suspectedMiss++;
      suspectedMisses.push({
        corridor: ck,
        corName: DATA.corridors[ck].name,
        isHsr,
        code: ev.code,
        station: ev.station,
        dwell: ev.dwell,
        win: `${hhmm(ev.arr)}-${hhmm(ev.dep)}`,
        subReason: diag.subReason,
        passers: diag.passers.map(p => ({
          code: p.code,
          sub: p.sub,
          estPass: hhmm(p.estPass),
          enginePass: p.enginePass == null ? '—' : hhmm(p.enginePass),
          margin: p.margin,
          hasInversion: p.hasInversion,
        })),
      });
    } else if (diag.status === 'rule_excluded') {
      cs.ruleExcluded++;
      if (ruleExcludedSample.length < 30 && isHsr && is10) {
        ruleExcludedSample.push({
          corridor: ck, code: ev.code, station: ev.station, dwell: ev.dwell,
          win: `${hhmm(ev.arr)}-${hhmm(ev.dep)}`, subReason: diag.subReason,
          passers: diag.passers.map(p => p.code),
        });
      }
    } else {
      cs.noPasser++;
    }
  }
}

// 排序：高铁优先 > 存在倒挂优先 > 停站时长降序
suspectedMisses.sort((a, b) => {
  if (a.isHsr !== b.isHsr) return a.isHsr ? -1 : 1;
  const fa = a.passers.some(p => p.hasInversion) ? 1 : 0;
  const fb = b.passers.some(p => p.hasInversion) ? 1 : 0;
  if (fa !== fb) return fb - fa;
  return b.dwell - a.dwell;
});

const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
function pct(a, b) { return b ? (100 * a / b).toFixed(1) + '%' : '—'; }

const h = summary.hsrNonHub;
const p = summary.puNonHub;
const hEff = h.hitAB + h.hitC + h.suspectedMiss;
const hEff10 = h.hitAB10 + h.hitC10 + h.suspectedMiss10;

console.log(`=== 全网「非枢纽长停 ≥${minDwell} 分零踩雷达」体检报告（数据日 ${DATA.builtAt}，耗时 ${elapsed}s） ===`);
console.log(`扫描走廊：${summary.corridorsScanned} 条（跳过枢纽联络段 ${summary.corridorsSkippedHub} 条）`);
console.log(`\n【主指标：高铁/客专/城际 · 非枢纽普通中间站】`);
console.log(`  ≥${minDwell} 分长停总计：${h.total} 次 | ✅ A/B 命中 ${h.hitAB} (${pct(h.hitAB, h.total)}) | 🟡 C 待定 ${h.hitC} | 总命中 ${h.hitAB + h.hitC} (${pct(h.hitAB + h.hitC, h.total)}) | 0 踩 ${h.zero}`);
console.log(`    └ 0 踩拆解：🚨 疑似真漏检 ${h.suspectedMiss} | ⚪ 合法规则排除 ${h.ruleExcluded} | ⚪ 窗口无同向快车 ${h.noPasser}`);
console.log(`    └ 有快车可判定捕获率（含待定）：${pct(h.hitAB + h.hitC, hEff)}（${h.hitAB + h.hitC}/${hEff}）`);
console.log(`  ≥10 分重度长停：${h.total10} 次 | ✅ A/B 命中 ${h.hitAB10} (${pct(h.hitAB10, h.total10)}) | 🟡 C 待定 ${h.hitC10} | 总命中 ${h.hitAB10 + h.hitC10} (${pct(h.hitAB10 + h.hitC10, h.total10)}) | 🚨 疑似真漏检 ${h.suspectedMiss10}（有快车捕获率 ${pct(h.hitAB10 + h.hitC10, hEff10)}）`);
console.log(`  0 踩细分原因：`, h.bySubReason);

console.log(`\n【辅指标：普速/混跑 · 非枢纽普通中间站（含技术/上水/会让长停）】`);
console.log(`  ≥${minDwell} 分长停总计：${p.total} 次 | ✅ A/B 命中 ${p.hitAB} (${pct(p.hitAB, p.total)}) | 🟡 C 待定 ${p.hitC} | 🚨 疑似真漏检 ${p.suspectedMiss} | ⚪ 规则排除 ${p.ruleExcluded} | ⚪ 无快车 ${p.noPasser}`);

console.log(`\n【对照：枢纽大站自动隔离（不进零踩告警）】`);
console.log(`  高铁枢纽站 ≥${minDwell} 分：${summary.hsrHub.total} 次（命中 ${summary.hsrHub.hitAB + summary.hsrHub.hitC}，0 踩 ${summary.hsrHub.zero}）`);
console.log(`  普速枢纽站 ≥${minDwell} 分：${summary.puHub.total} 次（命中 ${summary.puHub.hitAB + summary.puHub.hitC}，0 踩 ${summary.puHub.zero}）`);

const topHsrCors = Object.entries(summary.byCorridor)
  .filter(([, v]) => v.isHsr && v.suspectedMiss > 0)
  .sort((a, b) => b[1].suspectedMiss - a[1].suspectedMiss);
console.log(`\n高铁非枢纽疑似漏检走廊排行（前 ${Math.min(12, topHsrCors.length)}）：`);
for (const [ck, v] of topHsrCors.slice(0, 12)) {
  console.log(`  ${ck.padEnd(20)} ${v.name.padEnd(10)} 疑似漏检=${String(v.suspectedMiss).padStart(3)} | 总长停=${String(v.total).padStart(3)} 命中=${String(v.hitAB + v.hitC).padStart(3)} 规则排=${String(v.ruleExcluded).padStart(2)} 无快车=${String(v.noPasser).padStart(2)}`);
}

const hsrMisses = suspectedMisses.filter(x => x.isHsr);
console.log(`\n高铁非枢纽疑似真漏检样例（共 ${hsrMisses.length} 条，展示前 ${Math.min(topN, hsrMisses.length)} 条）：`);
for (const m of hsrMisses.slice(0, topN)) {
  const pStr = m.passers.map(p2 => `${p2.code}(估${p2.estPass}/引${p2.enginePass}/余${p2.margin}${p2.hasInversion ? '/倒挂!' : ''})`).join(', ');
  console.log(`  [${m.corridor}] ${m.code} @${m.station} 停${m.dwell}分(${m.win}) | ${m.subReason} | 嫌疑快车：${pStr}`);
}

const puMisses = suspectedMisses.filter(x => !x.isHsr);
if (puMisses.length) {
  console.log(`\n普速非枢纽疑似真漏检样例（共 ${puMisses.length} 条，展示前 ${Math.min(5, puMisses.length)} 条）：`);
  for (const m of puMisses.slice(0, 5)) {
    const pStr = m.passers.map(p2 => `${p2.code}(估${p2.estPass}/引${p2.enginePass}/余${p2.margin}${p2.hasInversion ? '/倒挂!' : ''})`).join(', ');
    console.log(`  [${m.corridor}] ${m.code} @${m.station} 停${m.dwell}分(${m.win}) | ${m.subReason} | 嫌疑快车：${pStr}`);
  }
}

if (outPath) {
  fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
  fs.writeFileSync(outPath, JSON.stringify({
    summary,
    suspectedMisses,
    ruleExcludedSample,
  }, null, 2), 'utf8');
  console.log(`\n已写出完整明细到 ${outPath}`);
}
