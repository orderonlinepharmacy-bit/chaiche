/* 踩车判定引擎 —— chaiche.py 的浏览器移植版。
 *
 * 纯计算，不碰 DOM，所以可以直接丢进 node 里跟 Python 版对账。
 * 数据来自 build_site.py 编译的 rail.js：车次经停已压成
 * [[站索引, 到(分), 发(分)], ...]，剖面也已经预拟合好。
 *
 * 与原版逐行对应，改动只有三处：
 *   · 时间已经是分钟整数，不再解析 "HH:MM"
 *   · 走廊反向时顺手把行索引重映射（原版靠站名查表，绕过了这一步）
 *   · 剖面从数据里取，不再现场拟合
 */
(function (root) {
  'use strict';

  var CFG = {
    MIN_DWELL_FOR_WAIT: 5,   // 停站 >= 5 分才可能是待避（2-3 分是正常办客）
    WEAK_DWELL: 3,           // 3-5 分：可疑但不硬
    STRONG_DWELL: 8,         // >= 8 分属强证据
    EDGE_TOL: 3,             // 通过时刻贴窗口边界 <= 3 分：列为边界候选
    TOL_CAP: 10,             // 容差上限：剖面残差再大也不超过，否则判定会糊成一片
    STOP_ANOMALY: 30,        // 发车早于到达且差值小于此 → 终点站数据异常，抹平
    MAX_PLAUSIBLE_KPH: 400, // 区间均速上限；走廊可用 vmax 覆盖（京广普速 200）
    CLOCK_TOL: 240,          // 跨零点归一化容差：下一站不可能比上一站早 4 小时以上
    FORCED_TOL: 15           // 强制定位时允许偏离窗口的最大分钟数
  };

  // ── 走廊方向归一：目标车若倒着走，就整条反过来 ──────────────
  // 反转后行索引统一用 n-1-i 换算（见 stopSeries），这样整池车次
  // 不必复制一份重映射过的数据。
  //
  // 注意：这里的 reversed 只是「是否逆着站表顺序」，**不是上下行**。
  // 上下行由车次号定（奇数下行、偶数上行，见 app.js 的 dirName /
  // chaiche.py 的 train_dir）。两者不能互相顶替：各线站表里程起算端
  // 不统一，只停 2 站的跨线车也容易把 ups/downs 投成平票而判反。
  function normalize(cor, rows) {
    var n = cor.stations.length, idx = [], i;
    for (i = 0; i < rows.length; i++) {
      if (rows[i][0] < n) idx.push(rows[i][0]);
    }
    if (idx.length < 2) return { cor: cor, reversed: false };

    var ups = 0, downs = 0;
    for (i = 0; i < idx.length - 1; i++) {
      if (idx[i + 1] > idx[i]) ups++;
      else if (idx[i + 1] < idx[i]) downs++;
    }
    if (downs <= ups) return { cor: cor, reversed: false };

    var st = cor.stations.slice().reverse();
    var known = [];
    for (i = 0; i < st.length; i++) {
      if (st[i].km !== null && st[i].km !== undefined) known.push(st[i].km);
    }
    if (known.length) {
      var total = Math.max.apply(null, known);
      st = st.map(function (s) {
        return {
          name: s.name, code: s.code,
          km: (s.km === null || s.km === undefined)
            ? null : Math.round((total - s.km) * 10) / 10
        };
      });
    }
    return {
      cor: { name: cor.name, stations: st, junctions: cor.junctions, key: cor.key },
      reversed: true
    };
  }

  // ── 压缩成 [(走廊index, 到, 发, 停站分, 站名)] ──────────────
  // index 回退即视为径路分岔，就地跳过 —— 这正是「径路否决」的物理依据。
  function stopSeries(cor, rows, reversed) {
    var n = cor.stations.length, out = [], last = -1, ref = null, i;
    for (i = 0; i < rows.length; i++) {
      var idx = rows[i][0], a = rows[i][1], d = rows[i][2];
      if (idx >= n) continue;              // 走廊外的站，不参与判定
      if (reversed) idx = n - 1 - idx;     // 走廊反向时换算索引
      if (idx <= last) continue;           // 往回走 → 已分岔
      if (a === null && d === null) continue;
      if (a === null) a = d;
      if (d === null) d = a;
      // 跨零点归一化：以**上一站发点**为基准逐站往前推，补到单调递增为止。
      // 旧版把基准钉在首站、且只补一次，运行超过 12 小时的车次后半程全成负数
      // （Z501 在 2290 km 上算出 -138 分），剖面会被彻底带偏。
      if (ref !== null) while (a < ref - CFG.CLOCK_TOL) a += 1440;
      while (d < a - CFG.CLOCK_TOL) d += 1440;
      // 归一化后仍早于到达，只剩几十分钟的抖动（K9856 终点站 20:14 到、20:09 发）。
      // 直接抹平，否则会算出「停站 1435 分钟」，凭空捏造踩点。
      if (d < a) d = a;
      out.push([idx, a, d, d - a, cor.stations[idx].name]);
      last = idx;
      ref = d;
    }
    return out;
  }

  // ── 实测锚点：任何同时停锚点 i0 与站 i 的车，给一个绝对走行时分 ──
  function anchorPoints(cor, trains, targetSer, reversed) {
    var cache = {}, out = {}, k, code;
    var vmax = cor.vmax || CFG.MAX_PLAUSIBLE_KPH;
    var km = [];
    for (k = 0; k < cor.stations.length; k++) km.push(cor.stations[k].km);
    // 走廊声明了 vmax（例如京广普速 200）时，走别的线路的过路车不参与锚点测量。
    // 否则「北京西→石家庄 60 分钟」这种京广高铁的样本会被当成普速实测值，
    // 把整段插值压成一团。
    function plausible(ka, kb, t) {
      if (ka === null || ka === undefined || kb === null || kb === undefined || t <= 0) return true;
      return (kb - ka) / (t / 60) <= vmax;
    }

    function serOf(code) {
      if (!(code in cache)) cache[code] = stopSeries(cor, trains[code], reversed);
      return cache[code];
    }

    for (k = 0; k < targetSer.length - 1; k++) {
      var i0 = targetSer[k][0], i1 = targetSer[k + 1][0];
      if (i1 - i0 < 2) continue;
      var fwd = {}, bwd = {}, pos;
      for (code in trains) {
        var ser = serOf(code);
        pos = {};
        var s;
        for (s = 0; s < ser.length; s++) pos[ser[s][0]] = ser[s];
        if (!(i0 in pos) && !(i1 in pos)) continue;
        for (var i = i0 + 1; i < i1; i++) {
          if (!(i in pos)) continue;
          if (i0 in pos) {
            var t = pos[i][1] - pos[i0][2];
            if (t > 0 && plausible(km[i0], km[i], t) && (!(i in fwd) || t < fwd[i])) fwd[i] = t;
          }
          if (i1 in pos) {
            var t2 = pos[i1][1] - pos[i][2];
            if (t2 > 0 && plausible(km[i], km[i1], t2) && (!(i in bwd) || t2 < bwd[i])) bwd[i] = t2;
          }
        }
      }
      var pts = {}, any = false;
      for (var j = i0 + 1; j < i1; j++) {
        if ((j in fwd) || (j in bwd)) {
          pts[j] = [fwd.hasOwnProperty(j) ? fwd[j] : null,
                    bwd.hasOwnProperty(j) ? bwd[j] : null];
          any = true;
        }
      }
      if (any) out[i0 + ',' + i1] = pts;
    }
    return out;
  }

  // ── 目标车逐站时刻：优先实测锚点，缺的按剖面形状插值 ──────────
  function passTimes(cor, targetSer, prof, points) {
    var res = {}, k, i;
    for (k = 0; k < targetSer.length; k++) {
      var s = targetSer[k];
      res[s[0]] = { arr: s[1], dep: s[2], dwell: s[3], stop: true, name: s[4] };
    }
    var cum = prof ? prof.cum : null;
    var half = ((prof && prof.c) || 0) / 2;

    for (k = 0; k < targetSer.length - 1; k++) {
      var i0 = targetSer[k][0], d0 = targetSer[k][2];
      var i1 = targetSer[k + 1][0], a1 = targetSer[k + 1][1];
      var pts = points[i0 + ',' + i1] || {};
      var known = {};

      for (i in pts) {
        if (!pts.hasOwnProperty(i)) continue;
        i = +i;
        var f = pts[i][0], b = pts[i][1], est = [];
        if (f !== null && b !== null) {
          // 双向平均只能抵消随机噪声，「通过 vs 停车」是系统偏差，
          // 两侧必须各自修正。原来这一支漏了修正，与下面单向的两支
          // 差半个停站惩罚，单调性夹一下就会把连续几个站挤成同一分钟。
          if (d0 + f <= a1) est.push(d0 + f - half);
          if (a1 - b >= d0) est.push(a1 - b + half);
          if (est.length) {
            known[i] = est.reduce(function (x, y) { return x + y; }, 0) / est.length;
          }
        } else if (f !== null) {
          // 测量车是「进站停车」，目标车是「通过」，那一下减速不用付
          var t = d0 + f - half;
          if (d0 < t && t < a1) known[i] = t;
        } else if (b !== null) {
          t = a1 - b + half;
          if (d0 < t && t < a1) known[i] = t;
        }
      }

      var anchors = [[i0, d0]];
      Object.keys(known).map(Number).sort(function (x, y) { return x - y; })
        .forEach(function (kk) { anchors.push([kk, known[kk]]); });
      anchors.push([i1, a1]);

      for (var j = 0; j < anchors.length - 1; j++) {
        var ia = anchors[j][0], ta = anchors[j][1];
        var ib = anchors[j + 1][0], tb = anchors[j + 1][1];
        for (i = ia + 1; i < ib; i++) {
          var frac;
          if (cum && (cum[ib] - cum[ia]) > 0) {
            frac = (cum[i] - cum[ia]) / (cum[ib] - cum[ia]);
          } else {
            frac = (i - ia) / Math.max(ib - ia, 1);
          }
          known[i] = ta + frac * (tb - ta);
        }
      }

      var prev = d0;
      for (i = i0 + 1; i < i1; i++) {
        var tt = known[i];
        if (tt === undefined) continue;
        tt = Math.max(tt, prev + 0.1);
        tt = Math.min(tt, a1 - 0.1);
        prev = tt;
        res[i] = { arr: tt, dep: tt, dwell: 0, stop: false, name: cor.stations[i].name };
      }
    }
    return res;
  }

  // ── 三重校验判定 ────────────────────────────────────────────
  function judge(cor, targetCode, targetSer, pt, trains, tol, reversed) {
    var tgt = {}, k, i;
    for (k = 0; k < targetSer.length; k++) tgt[targetSer[k][0]] = targetSer[k][1];
    var lo = targetSer[0][0], hi = targetSer[targetSer.length - 1][0];
    tol = (tol === undefined || tol === null) ? CFG.EDGE_TOL : tol;

    var hits = [], weak = [], notes = [];
    for (var code in trains) {
      if (!trains.hasOwnProperty(code) || code === targetCode) continue;
      var ser = stopSeries(cor, trains[code], reversed).filter(function (s) {
        return s[0] >= lo && s[0] <= hi;
      });
      if (ser.length < 2) continue;
      var route = ser[0][4] + '→' + ser[ser.length - 1][4];

      // Δ 样本只用「两车都停车办客」的站：待避站自身的到达时刻是
      // 「被让行」的瞬间，拿它算 Δ 会造出假翻转。
      var common = ser.filter(function (s) {
        return (s[0] in tgt) && (s[0] in pt);
      });
      var deltaFlip = null;
      if (common.length >= 2) {
        var ds = common.map(function (s) { return [s[0], s[1] - tgt[s[0]]]; });
        for (k = 0; k < ds.length - 1; k++) {
          if (ds[k][1] < 0 && ds[k + 1][1] >= 0) {
            deltaFlip = [ds[k][0], ds[k + 1][0]];
            break;
          }
        }
      }

      // 候选停站：目标车不停、且落在 Δ 翻转区间内、停够 3 分
      var pool = [];
      for (k = 0; k < ser.length; k++) {
        i = ser[k][0];
        if (!(i in pt) || pt[i].stop) continue;
        if (deltaFlip !== null && !(deltaFlip[0] < i && i < deltaFlip[1])) continue;
        if (ser[k][3] >= CFG.WEAK_DWELL) pool.push(ser[k]);
      }

      if (!pool.length) {
        if (deltaFlip) notes.push({ code: code, reason: 'Δ翻转但区间内无长停站（可能在走廊外越行）' });
        continue;
      }

      var forced = false, best = null;
      if (pool.length === 1 && deltaFlip !== null) {
        var p0 = pool[0], tp0 = pt[p0[0]].arr;
        if (p0[1] - CFG.FORCED_TOL <= tp0 && tp0 <= p0[2] + CFG.FORCED_TOL) {
          forced = true;
          best = [p0[0], p0[1], p0[2], p0[3], p0[4], tp0, p0[1] < tp0 && tp0 < p0[2]];
        }
      }
      if (best === null) {
        for (k = 0; k < pool.length; k++) {
          var p = pool[k], tp = pt[p[0]].arr;
          if (p[1] < tp && tp < p[2]) {
            best = [p[0], p[1], p[2], p[3], p[4], tp, true];
            break;
          }
        }
      }
      var inside;
      if (best === null) {
        var near = [];
        for (k = 0; k < pool.length; k++) {
          var q = pool[k], tq = pt[q[0]].arr;
          var gap = Math.min(Math.abs(tq - q[1]), Math.abs(tq - q[2]));
          if (gap <= tol) near.push([gap, q[0], q[1], q[2], q[3], q[4], tq]);
        }
        if (!near.length) continue;
        near.sort(function (x, y) { return x[0] - y[0]; });
        var bb = near[0];
        best = [bb[1], bb[2], bb[3], bb[4], bb[5], bb[6], false];
      }

      var idx2 = best[0], arr = best[1], dep = best[2], dwell = best[3], nm = best[4];
      var pass = best[5]; inside = best[6];
      var margin = inside
        ? Math.min(pass - arr, dep - pass)
        : -Math.min(Math.abs(pass - arr), Math.abs(pass - dep));
      var rec = {
        code: code, station: nm, idx: idx2, route: route,
        arr: arr, dep: dep, dwell: dwell, pass: pass, margin: margin,
        marginBefore: pass - arr, marginAfter: dep - pass,
        deltaFlip: deltaFlip, forced: forced
      };

      if (forced && dwell >= CFG.MIN_DWELL_FOR_WAIT) {
        rec.grade = (dwell >= CFG.STRONG_DWELL && inside && margin >= 3)
          ? 'A' : (dwell >= CFG.STRONG_DWELL ? 'B' : 'C');
        rec.reason = '区间内唯一长停站，由「越行只能发生在车站」强制锁定';
        hits.push(rec);
      } else if (forced) {
        rec.grade = 'C';
        rec.reason = '区间内唯一长停站但仅 ' + Math.round(dwell) + ' 分，勉强';
        hits.push(rec);
      } else if (inside && dwell >= CFG.MIN_DWELL_FOR_WAIT) {
        if (dwell >= CFG.STRONG_DWELL && margin >= 3) rec.grade = 'A';
        else if (dwell >= CFG.STRONG_DWELL || margin >= 2) rec.grade = 'B';
        else rec.grade = 'C';
        if (margin < 1) {
          rec.reason = '通过时刻贴窗口边界，余量不足 1 分';
          rec.grade = 'C';
        }
        hits.push(rec);
      } else if (inside) {
        rec.grade = 'C';
        rec.reason = '停站 ' + Math.round(dwell) + ' 分，落在正常办客与待避之间';
        weak.push(rec);
      } else {
        rec.grade = 'C';
        rec.reason = '通过时刻距停站窗口 ' +
          Math.min(Math.abs(pass - arr), Math.abs(pass - dep)).toFixed(0) +
          ' 分，可能越行但超出当前精度';
        weak.push(rec);
      }
    }

    // 同一车次只保留最优的一条
    var seen = {};
    [hits, weak].forEach(function (arr2) {
      var keep = arr2.slice().sort(function (x, y) {
        var g = { A: 0, B: 1, C: 2 };
        return (g[x.grade] - g[y.grade]) || (y.dwell - x.dwell);
      }).filter(function (r) {
        if (seen[r.code]) return false;
        seen[r.code] = 1;
        return true;
      });
      arr2.length = 0;
      keep.forEach(function (r) { arr2.push(r); });
    });
    return { hits: hits, weak: weak, notes: notes };
  }

  // ── 谁踩了我：本车长停期间，别的车从它眼前通过 ──────────────
  // judge() 回答「我踩了谁」。慢车（普速、被待避的车）永远是「被踩」那一方，
  // 那个方向恒为 0，报告就只剩一片踩空。这个函数补反方向。
  // 判据与 judge 的嵌套不等式同源，只是角色对调。
  // 方向不用单独判：stopSeries 遇到站序回退就截断，对向车自然只剩不到 2 站。
  function judgeOvertaken(cor, targetCode, targetSer, prof, points, trains, tol, reversed) {
    tol = (tol === undefined || tol === null) ? CFG.EDGE_TOL : tol;
    var waits = [], i;
    // 跳过终到站，但保留始发站：终到站的 dep 常带一个无意义的值
    // （T56 到北京丰台 arr=623、dep=693，算出「停 70 分被 10 趟踩」，
    // 直接把待避榜榜首占了）；始发站若没有到达时刻，dwell 恒为 0 会自然排除，
    // 有到达时刻的则是跨线车刚转入本走廊，那几分钟是实打实的停留，不能丢。
    // 这个判断必须放在判定层——只在前端过滤的话，从车次看「我被踩了」、
    // 从车站看却没有，两个视角会打架。
    for (i = 0; i < targetSer.length - 1; i++) {
      if (targetSer[i][3] >= CFG.MIN_DWELL_FOR_WAIT) waits.push(targetSer[i]);
    }
    if (!waits.length) return { hits: [], weak: [] };

    var hits = [], weak = [];
    for (var other in trains) {
      if (!trains.hasOwnProperty(other) || other === targetCode) continue;
      var ser = stopSeries(cor, trains[other], reversed);
      if (ser.length < 2) continue;
      var lo = ser[0][0], hi = ser[ser.length - 1][0], reach = false;
      for (i = 0; i < waits.length; i++) {
        if (waits[i][0] >= lo && waits[i][0] <= hi) { reach = true; break; }
      }
      if (!reach) continue;

      var pt = passTimes(cor, ser, prof, points);
      var first = trains[other][0], lastRow = trains[other][trains[other].length - 1];
      var route = stationName(cor, first) + '→' + stationName(cor, lastRow);
      for (i = 0; i < waits.length; i++) {
        var w = waits[i], e = pt[w[0]];
        if (!e) continue;
        if (!(w[1] < e.arr && e.dep < w[2])) continue;
        var margin = Math.min(e.arr - w[1], w[2] - e.dep);
        var rec = {
          idx: w[0], station: w[4], code: other, route: route,
          arr: w[1], dep: w[2], dwell: w[3], pass: e.arr,
          otherArr: e.arr, otherDep: e.dep, otherDwell: e.dep - e.arr,
          margin: margin
        };
        if (margin >= CFG.EDGE_TOL) {
          // 对方不停站（通过）是最典型的越行；对方也长停则可能是双待避。
          // 余量判据用固定的 EDGE_TOL，不用 tol——tol 会随剖面残差放大，
          // 那会让同一份数据里同类场景被分成 A 和 C 两档。
          if ((e.dep - e.arr) >= CFG.MIN_DWELL_FOR_WAIT) rec.grade = 'B';
          else rec.grade = margin >= 5 ? 'A' : 'B';
          hits.push(rec);
        } else {
          rec.grade = 'C';
          weak.push(rec);
        }
      }
    }
    return { hits: hits, weak: weak };
  }

  // ── 速度分档：H（动车）/ Z / T / K / P（其余普速），PW = 普速合并 ──
  function kindOf(code) {
    var c = code.charAt(0);
    if (c === 'D' || c === 'G' || c === 'C') return 'H';
    if (c === 'Z' || c === 'T' || c === 'K') return c;
    return 'P';
  }

  // 车在走廊内的旅行速度（km/h，含停站），用来定它属于哪个速度档次
  function seriesPace(cor, ser) {
    if (!ser || ser.length < 2) return null;
    var k0 = cor.stations[ser[0][0]].km;
    var k1 = cor.stations[ser[ser.length - 1][0]].km;
    var dt = ser[ser.length - 1][1] - ser[0][2];
    if (k0 === null || k0 === undefined || k1 === null || k1 === undefined) return null;
    if (dt <= 0) return null;
    var d = Math.abs(k1 - k0);
    if (!d) return null;
    return d / (dt / 60);
  }

  // 同档的车：剖面和实测锚点都用这一档，锚点跨档会整体偏移
  function kindTrains(cor, group) {
    if (!group || group === '*') return cor.trains;
    var out = {};
    for (var c in cor.trains) {
      if (!cor.trains.hasOwnProperty(c)) continue;
      var g = kindOf(c);
      if (group === 'PW' ? (g !== 'H') : (g === group)) out[c] = cor.trains[c];
    }
    return out;
  }

  // corMeta 带 profByKind（原走廊），corGeo 带本站序（反向时是镜像后的），
  // 两者不能混用：反向车用的是重建过的走廊对象，里面没有 profByKind / trains。
  function pickGroup(corMeta, corGeo, targetSer) {
    var byKind = corMeta.profByKind || {};
    // 细档优先，PW（普速合并）只做兜底：它的残差明显更差，不该跟细档按
    // 速度竞争，否则 K548 这种速度恰好贴近 PW 中位数的车会被它抢走。
    var keys = [];
    for (var k in byKind) {
      if (byKind.hasOwnProperty(k) && k !== 'PW' && k !== '*') keys.push(k);
    }
    if (!keys.length) {
      for (var k2 in byKind) {
        if (byKind.hasOwnProperty(k2) && k2 !== '*') keys.push(k2);
      }
    }
    if (!keys.length) return '*';
    var tp = seriesPace(corGeo, targetSer);
    var best = null, bestD = Infinity;
    for (var i = 0; i < keys.length; i++) {
      var pv = byKind[keys[i]].pace;
      if (!tp || !pv) continue;
      var d = Math.abs(pv / tp - 1);
      if (d < bestD) { bestD = d; best = keys[i]; }
    }
    return best || keys[0];
  }

  function stationName(cor, idx) {
    if (idx < cor.stations.length) return cor.stations[idx].name;
    return cor._ext && cor._ext[idx - cor.stations.length] || '?';
  }

  // ── 对外入口 ────────────────────────────────────────────────
  // 车次 → 走廊对照表。各走廊的车次池是分文件按需加载的，所以不能靠遍历
  // trains 来查车次——没加载的走廊里 trains 根本不存在。索引 data.codes 里
  // 存着每走廊的车次清单（逗号分隔），首次查询时展开成 map 缓存起来。
  function codeIndex(data) {
    if (data._codeIdx) return data._codeIdx;
    var m = {};
    var codes = data.codes || null;
    if (codes) {
      for (var k in codes) {
        if (!codes.hasOwnProperty(k)) continue;
        var arr = codes[k].split(',');
        for (var i = 0; i < arr.length; i++) {
          if (!arr[i]) continue;
          (m[arr[i]] = m[arr[i]] || []).push(k);
        }
      }
    } else {
      // 兼容旧包：走廊里直接带 trains
      for (var k2 in data.corridors) {
        if (!data.corridors.hasOwnProperty(k2)) continue;
        var t = data.corridors[k2].trains || {};
        for (var c2 in t) if (t.hasOwnProperty(c2)) (m[c2] = m[c2] || []).push(k2);
      }
    }
    data._codeIdx = m;
    return m;
  }

  // 查这个车次还缺哪些走廊的车次池
  function neededPools(code, data) {
    var idx = codeIndex(data) || {};
    var keys = idx[code] || [];
    var out = [];
    for (var i = 0; i < keys.length; i++) {
      var c = data.corridors[keys[i]];
      if (c && !c.trains) out.push(keys[i]);
    }
    return out;
  }

  function findTrain(code, data) {
    var idx = codeIndex(data) || {};
    var keys = idx[code] || [];
    var found = [];
    for (var i = 0; i < keys.length; i++) {
      var c = data.corridors[keys[i]];
      if (c && c.trains && c.trains.hasOwnProperty(code)) found.push(c);
    }
    if (!found.length) return null;
    // 跨线车可能同时出现在两条走廊，取经停更全的那份
    found.sort(function (a, b) {
      return (b.trains[code].length - a.trains[code].length);
    });
    return found[0];
  }

  // ── 覆盖度：这趟车全程多少站，本页只覆盖了其中多少 ────────────
  // 池里存的是车次的**完整**经停（走廊外的站落在 ext 里），所以能精确算出
  // 哪些段在看板上根本没出现。不提示的话，用户会以为看到的就是全程。
  // ── 猜一段缺口属于哪条官方线路 ──────────────────────
  // 用「站名 → 官方线名」投票：这段里有多少站是同一条线的。门槛 60%，
  // 且至少 2 站——一段跨两条线的缺口（周口东→合肥 8 站，郑阜 4 / 京港商合 4）
  // 猜哪条都是错的，宁可不猜。
  function guessGapLine(names, data) {
    var gl = data && data.stLines;
    if (!gl || !names || !names.length) return null;
    var cnt = {}, i, j, arr, best = null, hit = 0;
    for (i = 0; i < names.length; i++) {
      arr = gl[names[i]];
      if (!arr) continue;
      for (j = 0; j < arr.length; j++) cnt[arr[j]] = (cnt[arr[j]] || 0) + 1;
    }
    for (var ln in cnt) if (cnt[ln] > hit) { hit = cnt[ln]; best = ln; }
    if (!best || hit < 2 || hit < 0.6 * names.length) return null;
    return { line: best, hit: hit };
  }

  function coveredGapInfo(cor, raw, data) {
    var n = cor.stations.length;
    var ext = cor.ext || [];
    var nameOf = function (idx) {
      return idx < n ? cor.stations[idx].name : (ext[idx - n] || '?');
    };
    var total = 0, covered = 0, gaps = [], run = null;
    for (var i = 0; i < raw.length; i++) {
      var inside = raw[i][0] < n;
      total++;
      if (inside) {
        covered++;
        if (run) { gaps.push(run); run = null; }
      } else {
        if (!run) run = { from: nameOf(raw[i][0]), to: nameOf(raw[i][0]), count: 0, names: [] };
        run.to = nameOf(raw[i][0]);
        run.count++;
        run.names.push(nameOf(raw[i][0]));
      }
    }
    if (run) gaps.push(run);

    // 猜缺口属于哪条走廊。门槛：命中的站要占缺口的 60% 以上。
    // 只按「命中数最多」会被同名干线带偏——Z180 跑的是兰新**普**速线，
    // 站名和兰新高铁大量重名，猜成「兰新高铁」会误导。猜不准就不猜。
    for (var g = 0; g < gaps.length; g++) {
      var gnames = gaps[g].names, total2 = gnames.length;
      var best = null, bestHit = 0;
      for (var key in data.corridors) {
        if (!data.corridors.hasOwnProperty(key) || key === cor.key) continue;
        var set = {};
        var sts = data.corridors[key].stations;
        for (var j = 0; j < sts.length; j++) set[sts[j].name] = 1;
        var hit = 0;
        for (var q = 0; q < gnames.length; q++) if (set[gnames[q]]) hit++;
        if (hit > bestHit) { bestHit = hit; best = data.corridors[key].name; }
      }
      gaps[g].guess = (total2 && bestHit >= 2 && bestHit >= 0.6 * total2) ? best : null;
      gaps[g].guessHit = bestHit;
      gaps[g].guessTotal = total2;

      // 猜不到已收录的线，就退一步：用「站名 → 官方线路名」投票。
      // 覆盖不到的区段仍然判不了，但至少能说清缺的是哪条线。
      if (!gaps[g].guess) {
        var gl2 = guessGapLine(gnames, data);
        if (gl2) { gaps[g].lineName = gl2.line; gaps[g].lineHit = gl2.hit; }
      }
      delete gaps[g].names;
    }

    return {
      total: total,
      covered: covered,
      ratio: total ? covered / total : 1,
      gaps: gaps
    };
  }

  function hhmm(x) {
    if (x === null || x === undefined) return null;
    x = Math.round(x);
    return pad(Math.floor((x % 1440) / 60)) + ':' + pad(Math.round(x % 60));
  }
  function pad(n) { return (n < 10 ? '0' : '') + n; }

  // forceKey：拼接时要求「就按这条走廊算」。不指定时按经停最多的走廊（单条线查询）。
  function analyze(code, data, forceKey) {
    code = String(code || '').trim().toUpperCase().replace(/\s+/g, '');
    if (!code) return { ok: false, reason: 'empty' };
    if (!data || !data.corridors) return { ok: false, reason: 'nodata' };

    var cor = forceKey ? data.corridors[forceKey] : findTrain(code, data);
    if (!cor || !cor.trains || !cor.trains[code]) {
      return { ok: false, reason: 'notrain', code: code };
    }

    var raw = cor.trains[code];
    var nm = normalize(cor, raw);
    nm.cor._ext = cor.ext;
    var c = nm.cor;
    var targetSer = stopSeries(c, raw, nm.reversed);
    if (targetSer.length < 2) {
      return { ok: false, reason: 'tooshort', code: code, corridor: cor.name };
    }

    // 剖面按「速度档次」取，不按车次前缀：D35 是动卧但跑京广普速线（107 km/h），
    // 按前缀会落到 H 档跟一堆 280 km/h 的高铁车混在一起（残差 34 分），
    // 按速度会落到 Z 档（2.7 分）。锚点也必须同档，否则跨档整体偏移。
    var gk = pickGroup(cor, c, targetSer);
    var pset = (cor.profByKind && (cor.profByKind[gk] || cor.profByKind['*'])) || {};
    var prof = nm.reversed ? pset.rev : pset.fwd;
    var points = anchorPoints(c, kindTrains(cor, gk), targetSer, nm.reversed);
    var pt = passTimes(c, targetSer, prof, points);
    var resid = (prof && prof.residMed) || 0;
    var tol = Math.max(CFG.EDGE_TOL, Math.min(Math.round(resid), CFG.TOL_CAP));
    var jr = judge(c, code, targetSer, pt, cor.trains, tol, nm.reversed);
    var tk = judgeOvertaken(c, code, targetSer, prof, points, cor.trains,
                            tol, nm.reversed);

    // 逐站出表：从始发到终到之间「每一个走廊站」都要列，踩空的也不许缺
    var lo = targetSer[0][0], hi = targetSer[targetSer.length - 1][0];
    var tgtMap = {};
    targetSer.forEach(function (s) { tgtMap[s[0]] = s; });
    var hitIdx = {}, weakIdx = {};
    jr.hits.forEach(function (h) { (hitIdx[h.idx] = hitIdx[h.idx] || []).push(h); });
    jr.weak.forEach(function (h) { (weakIdx[h.idx] = weakIdx[h.idx] || []).push(h); });

    var rows = [];
    for (var i = lo; i <= hi; i++) {
      var s = tgtMap[i];
      var st = c.stations[i];
      rows.push({
        idx: i,
        name: st.name,
        km: st.km,
        isStop: !!s,
        isStart: i === lo,
        isEnd: i === hi,
        arr: s ? s[1] : null,
        dep: s ? s[2] : null,
        dwell: s ? s[3] : null,
        pass: (i in pt) ? pt[i].arr : null,
        hit: hitIdx[i] || null,
        weak: weakIdx[i] || null
      });
    }

    var nMid = hi - lo - 1;
    var nEmpty = 0, nPend = 0;
    for (i = lo + 1; i < hi; i++) {
      if (tgtMap[i] || hitIdx[i]) continue;
      if (weakIdx[i]) nPend++; else nEmpty++;
    }
    var carSet = {};
    jr.hits.forEach(function (h) { carSet[h.code] = 1; });

    return {
      ok: true,
      code: code,
      corridor: { key: cor.key, name: cor.name },
      reversed: nm.reversed,
      builtAt: data.builtAt,
      from: targetSer[0][4],
      to: targetSer[targetSer.length - 1][4],
      dep: targetSer[0][2],
      arr: targetSer[targetSer.length - 1][1],
      durationMin: (function (d) {
        // 跨零点的车（Z180 21:14 → 次日 14:09）直接相减会得到负数：
        // stop_series 只在「比基准早 12 小时以上」时补一天，而 16.9 小时的行程
        // 跨不过这个阈值。这里按整天补齐，直到为正。
        while (d < 0) d += 1440;
        return d;
      })(targetSer[targetSer.length - 1][1] - targetSer[0][2]),
      rows: rows,
      hits: jr.hits,
      weak: jr.weak,
      notes: jr.notes,
      kindGroup: gk,
      taken: tk.hits,
      takenWeak: tk.weak,
      coverage: coveredGapInfo(cor, raw, data),
      stats: {
        stations: rows.length,
        mid: nMid,
        hitTrains: Object.keys(carSet).length,
        hitStations: Object.keys(hitIdx).length,
        emptyStations: nEmpty,
        pendStations: nPend,
        takenTrains: (function () {
          var m = {};
          tk.hits.concat(tk.weak).forEach(function (h) { m[h.code] = 1; });
          return Object.keys(m).length;
        })(),
        takenStations: (function () {
          var m = {};
          tk.hits.concat(tk.weak).forEach(function (h) { m[h.idx] = 1; });
          return Object.keys(m).length;
        })(),
        pool: Object.keys(cor.trains).length
      },
      residMed: resid,
      tol: tol,
      anchored: Object.keys(points).length,
      hhmm: hhmm
    };
  }

  // ── 跨走廊拼接 ────────────────────────────────────────────
  // 一趟长途车会横跨好几条走廊。分析仍然按走廊各算各的（判定逻辑一个字没改），
  // 这里只负责：把全程停站切成若干段，决定每段交给哪条走廊，段与段之间留缺口。
  function itinerary(cor, code) {
    var n = cor.stations.length, ext = cor.ext || [];
    return cor.trains[code].map(function (row) {
      return row[0] < n ? cor.stations[row[0]].name : (ext[row[0] - n] || '?');
    });
  }

  // 在「最大化覆盖 + 最少段数」之间做最优切分（简单 DP）。
  // 贪心会出错：一个站同时属于两条走廊时（石家庄、广州北这种共用枢纽），
  // 贪心可能把长段切断，留下几站的碎段。
  function planRoute(code, data) {
    var idx = codeIndex(data) || {};
    var keys = (idx[code] || []).filter(function (k) {
      var c = data.corridors[k];
      return c && c.trains && c.trains[code];
    });
    if (!keys.length) return null;
    keys.sort(function (a, b) {
      return data.corridors[b].trains[code].length - data.corridors[a].trains[code].length;
    });
    var names = itinerary(data.corridors[keys[0]], code);
    var N = names.length;

    var cov = keys.map(function (k) {
      var set = {}, i;
      var sts = data.corridors[k].stations;
      for (i = 0; i < sts.length; i++) set[sts[i].name] = 1;
      var len = new Array(N + 1);
      len[N] = 0;
      for (i = N - 1; i >= 0; i--) len[i] = set[names[i]] ? len[i + 1] + 1 : 0;
      return { key: k, len: len };
    });

    var best = new Array(N + 1);
    var pick = new Array(N + 1);
    best[N] = 0;
    pick[N] = null;
    for (var i = N - 1; i >= 0; i--) {
      // 默认：这一站当作缺口跳过去
      var bp = best[i + 1], bk = null;
      for (var c = 0; c < cov.length; c++) {
        var L = cov[c].len[i];
        if (L < 2) continue;              // 只有一站的段没意义，算作缺口
        var v = L + best[i + L];
        if (v > bp || (v === bp && bk && L > bk.L)) { bp = v; bk = { c: c, L: L }; }
      }
      best[i] = bp;
      pick[i] = bk;
    }

    var segs = [], cur = null, gapStart = -1;
    i = 0;
    while (i < N) {
      var p = pick[i];
      if (p) {
        if (gapStart >= 0) {
          segs.push({ type: 'gap', start: gapStart, end: i - 1 });
          gapStart = -1;
        }
        segs.push({ type: 'corridor', key: cov[p.c].key, start: i, end: i + p.L - 1 });
        i += p.L;
      } else {
        if (gapStart < 0) gapStart = i;
        i++;
      }
    }
    if (gapStart >= 0) segs.push({ type: 'gap', start: gapStart, end: N - 1 });

    // 段与段之间合并相邻缺口；给缺口配「疑似哪条线」
    for (var g = 0; g < segs.length; g++) {
      segs[g].names = names.slice(segs[g].start, segs[g].end + 1);
      segs[g].from = segs[g].names[0];
      segs[g].to = segs[g].names[segs[g].names.length - 1];
      if (segs[g].type === 'gap') guessCorridor(segs[g], data, keys);
    }
    return { names: names, segs: segs, covered: best[0] };
  }

  // 缺口猜线：同名站要占 60% 以上（否则会被同名干线带偏，见 Z180 的教训）
  function guessCorridor(seg, data, used) {
    var best = null, bestHit = 0, n = seg.names.length;
    for (var key in data.corridors) {
      if (!data.corridors.hasOwnProperty(key)) continue;
      if (used.indexOf(key) >= 0) continue;
      var set = {}, sts = data.corridors[key].stations, i;
      for (i = 0; i < sts.length; i++) set[sts[i].name] = 1;
      var hit = 0;
      for (i = 0; i < seg.names.length; i++) if (set[seg.names[i]]) hit++;
      if (hit > bestHit) { bestHit = hit; best = data.corridors[key].name; }
    }
    seg.guess = (n && bestHit >= 2 && bestHit >= 0.6 * n) ? best : null;
    seg.guessHit = bestHit;
    seg.guessTotal = n;
  }

  // 拼接后的完整结果：每段各跑一次 analyze，行和统计按段合并
  function analyzeRoute(code, data) {
    code = String(code || '').trim().toUpperCase().replace(/\s+/g, '');
    if (!code) return { ok: false, reason: 'empty' };
    var plan = planRoute(code, data);
    if (!plan) return { ok: false, reason: 'notrain', code: code };

    var segs = [], hitT = {}, takenT = {}, pendS = {}, emptyS = {}, stations = 0;
    var hitS = {}, takenS = {}, dep = null, arr = null;
    var carry = 0, prevEnd = null;   // 跨走廊拼时长用的天数补偿
    for (var i = 0; i < plan.segs.length; i++) {
      var sg = plan.segs[i];
      if (sg.type === 'gap') {
        segs.push({ type: 'gap', from: sg.from, to: sg.to, count: sg.names.length,
                    guess: sg.guess, guessHit: sg.guessHit, guessTotal: sg.guessTotal });
        continue;
      }
      var cor = data.corridors[sg.key];
      var r = analyze(code, data, sg.key);
      // analyze 可能落到别的走廊（取经停更全的那份），这时本段跳过
      if (!r.ok || r.corridor.key !== sg.key) {
        segs.push({ type: 'gap', from: sg.from, to: sg.to, count: sg.names.length,
                    guess: cor ? cor.name : null, guessHit: 0, guessTotal: sg.names.length });
        continue;
      }
      // 不能按「段内停站名」过滤——那样会把段内通过不停的站全丢掉
      // （G10 会从 23 行缩成 4 行）。要按首末站的索引区间取。
      // 起点向前扩一站：枢纽站常被前一段「用掉」（G1972 的徐州东既是徐兰终点
      // 又是京沪的第一站），不扩就会出现「徐州东 → 蚌埠南」中间缺站。
      // 扩出来的那站和上一段末站重复，渲染时跳过首行即可。
      var fromName = sg.start > 0 ? plan.names[sg.start - 1] : sg.from;
      var loIdx = null, hiIdx = null;
      r.rows.forEach(function (row) {
        if (row.name === fromName && loIdx === null) loIdx = row.idx;
        if (row.name === sg.to) hiIdx = row.idx;
      });
      if (loIdx === null) {
        r.rows.forEach(function (row) {
          if (row.name === sg.from && loIdx === null) loIdx = row.idx;
        });
      }
      if (loIdx === null || hiIdx === null || hiIdx <= loIdx) {
        segs.push({ type: 'gap', from: sg.from, to: sg.to, count: sg.names.length,
                    guess: cor ? cor.name : null, guessHit: 0, guessTotal: sg.names.length });
        continue;
      }
      var rows = r.rows.filter(function (row) {
        return row.idx >= loIdx && row.idx <= hiIdx;
      });
      if (rows.length < 2) {
        segs.push({ type: 'gap', from: sg.from, to: sg.to, count: sg.names.length,
                    guess: cor.name, guessHit: 0, guessTotal: sg.names.length });
        continue;
      }
      if (dep === null) dep = rows[0].dep;
      var lastRow = rows[rows.length - 1];
      arr = lastRow.arr !== null && lastRow.arr !== undefined ? lastRow.arr : arr;

      // 跨走廊的车，各段时刻取自**各自走廊**的坐标系（每段都从自己首站补零），
      // 拼出来的 arr 常比实际早一天：K1160 广州白云 08:12 → 烟台 12:24，
      // 实为次日，28 小时 12 分，却算成 4 小时 12 分（Z501 这种同走廊跨夜的车
      // 不会错，analyze 内部已经补过天）。段首比上段末早 3 小时以上就当跨夜。
      // 只用于时长，不动行里的时刻——那些时刻各自是对的，只是差一天。
      var segStart = rows[0].arr !== null && rows[0].arr !== undefined
        ? rows[0].arr : rows[0].dep;
      var segEnd = lastRow.arr !== null && lastRow.arr !== undefined
        ? lastRow.arr : lastRow.dep;
      if (prevEnd !== null && segStart !== null && segStart < prevEnd - 180) {
        carry += 1440;
      }
      if (segEnd !== null && segEnd !== undefined) prevEnd = segEnd;

      segs.push({
        // 标题用实际取到的首末行：段起点会为衔接向前扩一站，
        // 用 DP 的 sg.from 会和表格第一行对不上（兰新段标题写「西宁」，
        // 表里却从「兰州西」开始）。
        type: 'corridor', key: sg.key, name: r.corridor.name, reversed: r.reversed,
        from: rows[0].name, to: rows[rows.length - 1].name, rows: rows, r: r,
        residMed: r.residMed, tol: r.tol, anchored: r.anchored
      });
      stations += rows.length;
      // 键必须是**站名**，不能是「站名/车次」——后者数出来是「站×车次」组合，
      // 一趟车在 3 个站踩了 5 趟就会被写成「5 站」。单走廊路径用 idx 去重，
      // 跨段时各段坐标系不同，用站名最稳（一个站只属于一条走廊）。
      r.hits.forEach(function (h) {
        hitT[h.code] = 1; hitS[h.station] = 1;
      });
      (r.weak || []).forEach(function (h) { if (h.station) pendS[h.station] = 1; });
      (r.taken || []).forEach(function (h) { takenT[h.code] = 1; takenS[h.station] = 1; });
      // 待定项也占一个站：chaiche.py 的 n_taken_st 是按 taken + taken_weak 数站的，
      // 只数 taken 会让同一份数据在网页和报告里差一两个站。
      (r.takenWeak || []).forEach(function (h) { takenT[h.code] = 1; takenS[h.station] = 1; });
      emptyS[r.code] = 0;   // 占位，实际计数在下面
    }

    // 踩空数按段内「非停站、无踩、无待定」的行重算
    var empty = 0;
    segs.forEach(function (sg) {
      if (sg.type !== 'corridor') return;
      sg.rows.forEach(function (row) {
        if (!row.isStop && !row.hit && !row.weak) empty++;
      });
    });

    // 相邻缺口合并：走廊段被降级成缺口后可能出现两段紧挨着
    var merged = [];
    segs.forEach(function (sg) {
      var prev = merged[merged.length - 1];
      if (prev && prev.type === 'gap' && sg.type === 'gap') {
        prev.to = sg.to;
        prev.count += sg.count;
        if (!prev.guess && sg.guess) { prev.guess = sg.guess; prev.guessHit = sg.guessHit; prev.guessTotal = sg.guessTotal; }
        return;
      }
      merged.push(sg);
    });
    segs = merged;

    if (dep === null) return { ok: false, reason: 'notrain', code: code };

    // 覆盖数直接用 DP 的最优值：段在交界处会重叠一站，
    // 按行数累加会把枢纽站算两次。
    var covered = plan.covered;
    var totalStops = plan.names.length;
    // 缺口也要能说出「缺的是哪条线」。用全程站名序列把每段的站名切出来，
    // 走和单走廊同一个投票（guessGapLine）。
    var gaps = segs.filter(function (sg) { return sg.type === 'gap'; })
      .map(function (sg) {
        var a = plan.names.indexOf(sg.from);
        var b = plan.names.lastIndexOf(sg.to);
        var sub = (a >= 0 && b >= a) ? plan.names.slice(a, b + 1) : [sg.from, sg.to];
        var o = { from: sg.from, to: sg.to, count: sg.count,
                  guess: sg.guess, guessHit: sg.guessHit, guessTotal: sg.guessTotal };
        if (!o.guess) {
          var ln = guessGapLine(sub, data);
          if (ln) { o.lineName = ln.line; o.lineHit = ln.hit; }
        }
        return o;
      });

    return {
      ok: true, code: code,
      from: plan.names[0], to: plan.names[plan.names.length - 1],
      dep: dep, arr: arr,
      multi: segs.filter(function (s) { return s.type === 'corridor'; }).length > 1,
      segments: segs,
      coverage: { total: totalStops, covered: covered,
                  ratio: totalStops ? covered / totalStops : 1, gaps: gaps },
      stats: {
        hitTrains: Object.keys(hitT).length,
        hitStations: Object.keys(hitS).length,
        takenTrains: Object.keys(takenT).length,
        takenStations: Object.keys(takenS).length,
        pendStations: Object.keys(pendS).length,
        emptyStations: empty,
        stations: stations
      },
      // 单段的场景保持和 analyze 一致，前端顶栏和时长逻辑不用分叉
      corridor: (function () {
        var c = segs.filter(function (x) { return x.type === 'corridor'; })[0];
        return c ? { key: c.key, name: c.name } : { key: '', name: '' };
      })(),
      reversed: (function () {
        var c = segs.filter(function (x) { return x.type === 'corridor'; })[0];
        return c ? !!c.reversed : false;
      })(),
      durationMin: (function () {
        var d = arr + carry - dep;
        while (d < 0) d += 1440;
        return d;
      })(),
      builtAt: data.builtAt,
      hhmm: hhmm
    };
  }

  function hasCode(code, data) {
    var idx = codeIndex(data) || {};
    return !!(idx[code] && idx[code].length);
  }

  // ── 车站视角：这个站今天谁在让谁 ──────────────────────
  // 不另写一套判定。judgeOvertaken 算的本来就是「我长停时谁从我眼前通过」，
  // 车站视角只是把它按站重新归拢：对该站每一趟长停车跑一次 analyze，收 taken。
  // 实测 3.5 ms/趟，徐州东 100 趟长停约 350 ms。
  function analyzeStation(name, data, forceKey) {
    name = String(name == null ? '' : name).trim();
    if (!name) return { ok: false, reason: 'empty' };
    if (!data || !data.corridors) return { ok: false, reason: 'nodata' };

    // 同一个站名可能落在好几条走廊里（西安北 3 条、株洲 3 条）。
    // allKeys 是「这个站属于哪些线」，forceKey 只是「这次分析哪一条」，
    // 两件事必须分开——否则界面上就没有别的线可以切了。
    var allKeys = [];
    for (var k in data.corridors) {
      if (!data.corridors.hasOwnProperty(k)) continue;
      var sts = data.corridors[k].stations;
      for (var s1 = 0; s1 < sts.length; s1++) {
        if (sts[s1].name === name) { allKeys.push(k); break; }
      }
    }
    if (!allKeys.length) return { ok: false, reason: 'nostation', name: name };

    var key = (forceKey && allKeys.indexOf(forceKey) >= 0) ? forceKey : allKeys[0];
    var cor = data.corridors[key];
    if (!cor.trains) return { ok: false, reason: 'nopool', name: name, key: key, corridors: allKeys };

    var at = -1, i;
    for (i = 0; i < cor.stations.length; i++) {
      if (cor.stations[i].name === name) { at = i; break; }
    }
    if (at < 0) return { ok: false, reason: 'nostation', name: name };

    // 粗筛：谁在这张站表里落了点。pool 里的 idx 恒为原站表索引，
    // 反向车由 stopSeries 内部换成 n-1-i，这里不必镜像。
    var cand = [];
    for (var code in cor.trains) {
      if (!cor.trains.hasOwnProperty(code)) continue;
      var raw = cor.trains[code];
      for (i = 0; i < raw.length; i++) {
        if (raw[i][0] === at) { cand.push(code); break; }
      }
    }

    var timetable = [], crossings = [];
    var longCount = 0;

    for (var ci = 0; ci < cand.length; ci++) {
      var cd = cand[ci], res;
      try { res = analyze(cd, data, key); } catch (e) { continue; }
      // 这里用单走廊的 analyze 而不是 analyzeRoute：后者是拼接层，会把结果
      // 包成 segments，同一条走廊切成两段时被踩记录会重复；单走廊分析天然没有
      // 这个问题，也更快。
      if (!res || !res.ok) continue;

      var rws = res.rows || [], myRow = null, ri;
      for (ri = 0; ri < rws.length; ri++) {
        if (rws[ri].name === name) { myRow = rws[ri]; break; }
      }
      if (!myRow) continue;

      timetable.push({
        code: cd, arr: myRow.arr, dep: myRow.dep,
        dwell: myRow.dwell, isStart: myRow.isStart, isEnd: myRow.isEnd
      });

      // 只排除终到站：终到站的 dep 常带无意义的值（T56 到北京丰台 arr=623、
      // dep=693，算出 70 分「停站」）。始发站留着——没有到达时刻时 stopSeries
      // 会把 arr 补成 dep、dwell 恒为 0 自动排除，有到达时刻的则是跨线车刚转入
      // 本走廊，那几分钟是实打实的停留。口径必须和 judgeOvertaken 一致。
      if (myRow.isEnd) continue;
      var dw = myRow.dwell;
      if (dw == null || dw < CFG.MIN_DWELL_FOR_WAIT) continue;
      longCount++;

      var others = [], ti;
      var tk = (res.taken || []).concat(res.takenWeak || []);
      for (ti = 0; ti < tk.length; ti++) {
        var t = tk[ti];
        if (t.station !== name) continue;
        others.push(t);
      }
      if (!others.length) continue;

      others.sort(function (a, b) { return a.otherArr - b.otherArr; });
      var best = 'C';
      for (i = 0; i < others.length; i++) {
        if (others[i].grade === 'A') { best = 'A'; break; }
        if (others[i].grade === 'B') best = 'B';
      }

      crossings.push({
        code: cd, arr: myRow.arr, dep: myRow.dep, dwell: dw,
        others: others, grade: best
      });
    }

    crossings.sort(function (a, b) { return a.arr - b.arr; });
    timetable.sort(function (a, b) {
      return (a.arr == null ? 1e9 : a.arr) - (b.arr == null ? 1e9 : b.arr);
    });

    return {
      ok: true, station: name, key: key,
      corridor: { key: key, name: cor.name },
      corridors: allKeys.map(function (x) {
        return { key: x, name: data.corridors[x].name };
      }),
      total: cand.length,
      longStops: longCount,
      crossings: crossings,
      timetable: timetable,
      builtAt: data.builtAt,
      hhmm: hhmm
    };
  }

  var api = { analyze: analyze, analyzeRoute: analyzeRoute, planRoute: planRoute,
              analyzeStation: analyzeStation,
              findTrain: findTrain, neededPools: neededPools,
              hasCode: hasCode,
              knownCodes: function (data) { return Object.keys(codeIndex(data) || {}); },
              CFG: CFG, hhmm: hhmm,
              _stopSeries: stopSeries, _anchorPoints: anchorPoints,
              _kindTrains: kindTrains, _pickGroup: pickGroup, _passTimes: passTimes };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.RailEngine = api;
})(typeof self !== 'undefined' ? self : this);
