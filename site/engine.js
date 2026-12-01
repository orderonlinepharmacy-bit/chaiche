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
    MAX_PLAUSIBLE_KPH: 400, // 区间均速兜底上限；走廊可用 vmaxSeg 覆盖（京广普速 200）
    CLOCK_TOL: 240,          // 同站到发异常抹平容差（防 GTFS 脏终到站捏造幽灵长停）
    LEG_TOL: 120,            // 站间跨零点推进容差（消除 20–24h 跨零点负历时）
    FORCED_TOL: 15,          // 强制定位时允许偏离窗口的最大分钟数
    // C-32（2026-11-24）：剖面残差 P90 超过这个值＝低置信走廊（仅页面提示）。
    LOW_CONF_P90: 5,
    // C-32b（2026-11-29 Step 2 升级）：全网 124 走廊标定新判据（与 chaiche.py 同名同值）。
    // ex_tot 仅判单侧正超额（严禁 abs），回退纯 prof_als_c（iqrMin=null）不触发一刀切降级。
    C32_EX_TOT: 10.0,
    C32_IQR_MIN: 3.0,
    // Step 2 新推算引擎（prof_als_c + med_ex12_c）在线速度因子裁剪界（与 chaiche.py 同名同值）
    ALS_ALPHA_MIN: 0.65,
    ALS_ALPHA_MAX: 1.55,
    // C-24 恢复通道（2026-11-24）：出站分岔但进站段能证明两车同线时不排除。
    // 两个门槛挡「站名交集假象」（短区间判不出速度、两车从没同过站）。
    C24_MIN_SPAN_KM: 50,     // 两车在本走廊的共同起跑段至少这么长
    C24_MIN_COMMON: 2,       // 或本站之前共同停靠过至少这么多站
    // 历史兼容常量（C-40 corridorCeiling 已于 Step 2 整体退役）
    PASS_W_FWD: 0.70,
    C37_MAX_OVER: 0.10,
    C37_OVER_MIN: 5.0,
    PASS_OVER_MIN: 11.0,
    PASS_OVER_PCT: 0.08,
    PASS_SINGLE_MIN: 6.0,
    PASS_SINGLE_PCT: 0.08,
    // C-20b/C-20c（2026-11-28 / 2026-12-01）：短途待避长停 / 密集停站巡航均速 / 离廊单线与唯一线子段恢复通道。
    // Python 侧叫 chaiche.C20_RUN_RATIO / C20_CRUISE_RATIO / C20_STOP_LOSS / C20_SLICE_UNIQ_RATIO，必须同值。
    C20_RUN_RATIO: 0.60,
    C20_CRUISE_RATIO: 0.65,
    C20_STOP_LOSS: 3.5,
    C20_SLICE_UNIQ_RATIO: 0.70
  };

  // 2026-11-06 用户裁决：把「区间均速物理上限」与 C-19 的旅行速度 vmax 解耦。
  // 与 chaiche.py 的 segment_speed_limit() 逐行同源，V6 对拍依赖这一点。
  //   cor.vmax     = C-19 线路归属判据（旅行速度，含停站），P95 校准值
  //   cor.vmaxSeg  = 剖面/锚点/站间时分筛样本（区间均速，不含停站），保留原值
  // 未打包 vmaxSeg 的旧数据包按历史行为回退，避免老页面直接崩。
  function segSpeedLimit(cor) {
    if (cor.vmaxSeg !== undefined && cor.vmaxSeg !== null) return Number(cor.vmaxSeg);
    if (cor.vmax !== undefined && cor.vmax !== null) return Number(cor.vmax);
    return CFG.MAX_PLAUSIBLE_KPH;
  }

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
    // 反向时重建走廊对象，**必须把 vmax / vmaxSeg 一起带过去**
    // （P04-IMPLEMENT-L2-VMAX-FIX；2026-11-06 解耦后 vmaxSeg 同样不能丢）。
    // Python 的 normalize_corridor 用 `dict(cor)` 浅拷贝，两者天然保留；
    // 这里原来是逐字段重建，只留了 name/stations/junctions/key，vmax 被丢掉，
    // 于是 buildMeas 与 anchorPoints 里的 `cor.vmax || 400` 一律落到 400。
    // 后果不是「差一点」：京广普速（vmax=200）的反向池里混着京广高铁的过路车，
    // 不筛就会把「广州→北京西 666 分」当成普速实测值（Python 是 1306 分），
    // 整段插值被压平，MEAS 表 401 对 vs Python 399 对、9 对数值不同。
    // 注意这只影响**反向**车次：未翻转时 normalize 原样返回 cor，vmax 本来就在。
    return {
      cor: {
        name: cor.name, stations: st, junctions: cor.junctions, key: cor.key,
        vmax: cor.vmax, vmaxSeg: cor.vmaxSeg,
        kinds: cor.kinds,
        // C-6：容差是走廊级常量，反向重建时必须带过去，否则退回 EDGE_TOL=3，
        // 同一事件在正向/反向两侧拿到不同容差（实测 G10/G12 待定项各差 4 条）。
        tol: cor.tol, tolFwd: cor.tolFwd, tolRev: cor.tolRev,
        refPace: cor.refPace,
        // C-23：反向重建时必须带过去，否则这条判据在反向车次上静默失效
        lineExtra: cor.lineExtra,
        // 2026-11-24：置信度与切换期标记也必须带过去。analyze() 的
        // profP90/lowConf/cutoverException 直接读这个对象，漏拷的直接后果是
        // **所有反向车次**都报告 lowConf=false、cutoverException=false：
        // 页面警示条永远不出现，切变期例外走廊的反向车照常显示「确认」。
        profP90: cor.profP90, lowConf: cor.lowConf,
        cutoverException: cor.cutoverException,
        // 枢纽联络段标记：判定层据此不出越行结论，反向重建时也必须带过去，
        // 否则同一段正走时不出结论、倒走时又出，等于没改。
        hubLink: cor.hubLink,
        // 补充走廊标记同理：reverse 后仍要能被识别，别在反向侧变成「主线」。
        supplement: cor.supplement,
        // 物理绕行规则（Y 型分岔端头/支线站）：reverse 后必须保留
        bypassRules: cor.bypassRules
      },
      reversed: true
    };
  }

  // ── 压缩成 [(走廊index, 到, 发, 停站分, 站名)] ──────────────
  // index 回退即视为径路分岔，就地跳过 —— 这正是「径路否决」的物理依据。
  // includeVirtual=false 用于实测锚点供体与 MEAS 表，避免虚拟衔接点污染基线。
  function stopSeries(cor, rows, reversed, includeVirtual) {
    var n = cor.stations.length, out = [], last = -1, refFull = null, lastIsV = false, i;
    var incV = (includeVirtual !== false);
    for (i = 0; i < rows.length; i++) {
      var isV = !!rows[i][3];
      if (!incV && isV) continue;
      var idx = rows[i][0], a = rows[i][1], d = rows[i][2];
      if (a === null && d === null) continue;
      if (a === null) a = d;
      if (d === null) d = a;
      // 2026-11-29 Step 1（与 chaiche.py stop_series 逐位同构）：
      // 先对全程完整经停（含走廊外 ext 站）做单调跨零点展开，解耦 LEG_TOL=120 / CLOCK_TOL=240
      if (refFull !== null) while (a < refFull - CFG.LEG_TOL) a += 1440;
      while (d < a - CFG.CLOCK_TOL) d += 1440;
      if (d < a) d = a;
      refFull = d;
      if (idx >= n) continue;              // 走廊外的站，不参与判定
      if (reversed) idx = n - 1 - idx;     // 走廊反向时换算索引
      // 若先经过同站虚拟衔接点、折返后又真实停靠该站（如青盐线 G3316 日照西(V)→日照→日照西），
      // 用真实停站覆写虚拟衔接点（与 chaiche.py stop_series 同源）。
      if (idx === last && lastIsV && !isV) {
        out.pop();
      } else if (idx <= last) {
        continue;                          // 往回走 → 已分岔
      }
      out.push([idx, a, d, d - a, cor.stations[idx].name]);
      last = idx;
      lastIsV = isV;
    }
    if (out.length) {
      var baseDay = Math.floor(out[0][1] / 1440) * 1440;
      if (baseDay) {
        for (i = 0; i < out.length; i++) {
          out[i][1] -= baseDay;
          out[i][2] -= baseDay;
        }
      }
    }
    return out;
  }

  // 返回该车在 cor 站序中被 stopSeries 选中的虚拟衔接站索引集合（与 chaiche._virtual_indices 同源）
  function virtualIndices(cor, rows, reversed) {
    var out = {}, n = cor.stations.length, last = -1, lastIsV = false, i;
    if (!rows) return out;
    for (i = 0; i < rows.length; i++) {
      var idx = rows[i][0], a = rows[i][1], d = rows[i][2];
      if (idx >= n) continue;
      if (reversed) idx = n - 1 - idx;
      var isV = !!rows[i][3];
      if (idx === last && lastIsV && !isV) {
        if (a === null && d === null) continue;
        delete out[idx];
        lastIsV = false;
        continue;
      }
      if (idx <= last) continue;
      if (a === null && d === null) continue;
      if (isV) out[idx] = 1;
      last = idx;
      lastIsV = isV;
    }
    return out;
  }

  // 返回该车在本走廊上「物理绕行、实际不经过」的站索引集合（与 chaiche._bypassed_indices 同源）
  function bypassedIndices(cor, rows, reversed) {
    var rules = cor && cor.bypassRules;
    var out = {};
    if (!rules || !rules.length || !rows || !rows.length) return out;
    var names = fullStopNames(cor, rows, reversed, true);
    var realSet = {}, i;
    for (i = 0; i < names.length; i++) if (names[i]) realSet[names[i]] = 1;
    var idxByName = {};
    for (i = 0; i < cor.stations.length; i++) idxByName[cor.stations[i].name] = i;
    for (i = 0; i < rules.length; i++) {
      var rule = rules[i], st = rule && rule.station;
      if (!st || realSet[st] || !(st in idxByName)) continue;
      var ws = rule.when_stop;
      if (ws && ws.length) {
        var hit = false;
        for (var j = 0; j < ws.length; j++) if (realSet[ws[j]]) { hit = true; break; }
        if (!hit) continue;
      }
      out[idxByName[st]] = 1;
    }
    return out;
  }

  // ── 该车**全程真终到站**站名（P03-FIX）──────────────────────
  // 用池里的**完整**经停（走廊外的站落在 ext 表），取最后一行的站名。
  // 不能用 stopSeries 的末站：那只是「走廊末站」，T56 到北京丰台
  // （arr 623 / dep 693）就是被它误判成终到站的——那趟车后面还要去天津，
  // 这 70 分钟是真实停站，必须继续参与被踩判定。
  // 拿不到站名（行缺失/ext 缺项）→ 返回 null，调用方**不得猜**，
  // 按旧口径不过滤，并记 no_terminal_data。
  function trueTerminalName(cor, rows, reversed) {
    if (!rows || !rows.length) return null;
    var n = cor.stations.length;
    for (var k = rows.length - 1; k >= 0; k--) {
      if (rows[k][3]) continue;            // 跳过虚拟衔接点
      var raw = rows[k][0];
      if (raw === null || raw === undefined) continue;
      if (raw >= n) {
        var ext = cor._ext || [];
        return ext[raw - n] || null;
      }
      var idx = reversed ? (n - 1 - raw) : raw;
      var st = cor.stations[idx];
      if (st && st.name) return st.name;
    }
    return null;
  }

  // ── 该车**全程**起讫（首站→末站），给「我踩了谁 / 谁踩了我」卡片用 ──
  // 不能用 stopSeries 的首末：那只是**本走廊内**的首末站。G5325 实际跑
  // 临沂北→济南东，在京沪走廊里只有曲阜东→济南西，卡片就会写成
  // 「曲阜东→济南西」——车次号与起讫对不上，用户没法核对（2026-11-02 反馈）。
  // Python 端 `chaiche.py` 一直用完整经停的 stops[0]/stops[-1]，
  // 网页这边也必须同口径，否则同一事件两端各写一个起讫。
  // rows 是**原走廊**索引（含走廊外的 ext），所以 corMeta 要传原走廊：
  // 反向车次的 cor 是镜像过的站表，拿它按 raw 索引查名会把站名对反。
  function fullEnds(corMeta, rows) {
    if (!corMeta || !rows || !rows.length) return null;
    var n = corMeta.stations.length;
    var ext = corMeta._ext || corMeta.ext || [];
    function nmAt(raw) {
      if (raw === null || raw === undefined) return null;
      if (raw >= n) return ext[raw - n] || null;
      var st = corMeta.stations[raw];
      return (st && st.name) || null;
    }
    var a = nmAt(rows[0][0]), b = nmAt(rows[rows.length - 1][0]);
    return (a && b) ? (a + '→' + b) : null;
  }

  // ── 实测锚点：任何同时停锚点 i0 与站 i 的车，给一个绝对走行时分 ──
  // C-37：两条腿必须来自**同一趟**标杆车。前向腿「i0→i」与后向腿「i→i1」
  // 若各自取不同的最快车，两腿相加会比任何一趟真实跑完 i0→i1 的车都短，
  // 估计系统性偏早（实测 75.8% 的中间站原本如此）。优先取「同时停 i0/i/i1
  // 且区间总时分最短」的车，没有这种车时才退回逐腿取最小（与改前逐位相同）。
  function anchorPoints(cor, trains, targetSer, reversed, bypassIdx) {
    var out = {}, k, code;
    var bset = bypassIdx || null;
    var vmax = segSpeedLimit(cor);
    var km = [];
    for (k = 0; k < cor.stations.length; k++) km.push(cor.stations[k].km);
    // 走廊声明了 vmax（例如京广普速 200）时，走别的线路的过路车不参与锚点测量。
    // 否则「北京西→石家庄 60 分钟」这种京广高铁的样本会被当成普速实测值，
    // 把整段插值压成一团。
    function plausible(ka, kb, t) {
      if (ka === null || ka === undefined || kb === null || kb === undefined || t <= 0) return true;
      return (kb - ka) / (t / 60) <= vmax;
    }

    // 每趟车的站序先摊平成 {站索引: 站记录}：下面按 (i0, i, i1) 三层遍历，
    // 逐次摊平会把同一条站序重算上千遍（这是本函数的热点）。
    var poss = [], pos, ser, s;
    for (code in trains) {
      if (!trains.hasOwnProperty(code)) continue;
      ser = stopSeries(cor, trains[code], reversed, false);
      if (!ser || ser.length < 2) continue;
      pos = {};
      for (s = 0; s < ser.length; s++) pos[ser[s][0]] = ser[s];
      poss.push(pos);
    }

    for (k = 0; k < targetSer.length - 1; k++) {
      var i0 = targetSer[k][0], i1 = targetSer[k + 1][0];
      if (i1 - i0 < 2) continue;
      // C-37 守卫：标杆车的区间总时分不得超过目标车自身本段时长 ×(1+CFG.C37_MAX_OVER)
      // + CFG.C37_OVER_MIN。大锚点上「同时停首尾和中间站」的车往往是最慢的慢车
      // （快车只停大站），照用会把直达车的通过时刻整体推晚（Z15@长春 实测差 50 分）。
      var spanT = targetSer[k + 1][1] - targetSer[k][2];
      var limit = spanT * (1 + CFG.C37_MAX_OVER) + CFG.C37_OVER_MIN;
      var pts = {}, any = false;
      for (var i = i0 + 1; i < i1; i++) {
        if (bset && bset[i]) continue;
        var best = null, fmin = null, bmin = null;
        var fminP = -1, bminP = -1, fminRej = false, bminRej = false;
        var fminC = null, bminC = null;
        for (var p = 0; p < poss.length; p++) {
          pos = poss[p];
          var s_i = pos[i];
          if (!s_i) continue;
          var s0 = pos[i0], s1 = pos[i1];
          if (!s0 && !s1) continue;
          var f = null, b = null, t;
          if (s0) {
            t = s_i[1] - s0[2];
            if (t > 0 && plausible(km[i0], km[i], t)) f = t;
          }
          if (s1) {
            t = s1[1] - s_i[2];
            if (t > 0 && plausible(km[i], km[i1], t)) b = t;
          }
          var isRej = false;
          if (f !== null && b !== null) {
            // 显式 tie-break（span → 前向腿 → 后向腿），与 Python 侧元组比较同序。
            var span = s1[1] - s0[2];
            if (span <= limit) {
              if (best === null || span < best[0] ||
                  (span === best[0] && (f < best[1] || (f === best[1] && b < best[2])))) {
                best = [span, f, b];
              }
            } else {
              isRej = true;
            }
          }
          if (f !== null) {
            if (fmin === null || f < fmin || (f === fmin && !isRej && fminRej)) {
              fmin = f; fminP = p; fminRej = isRej;
            }
            if (!isRej && (fminC === null || f < fminC)) fminC = f;
          }
          if (b !== null) {
            if (bmin === null || b < bmin || (b === bmin && !isRej && bminRej)) {
              bmin = b; bminP = p; bminRej = isRej;
            }
            if (!isRej && (bminC === null || b < bminC)) bminC = b;
          }
        }
        if (best !== null) { pts[i] = [best[1], best[2]]; any = true; }
        else if (fmin !== null && bmin !== null &&
                 (fmin + bmin) <= limit && !(fminP === bminP && fminRej)) {
          // 2026-11-29 Step 1 三层回退（与 chaiche.py 逐位同构）
          pts[i] = [fmin, bmin]; any = true;
        } else if (fminC !== null || bminC !== null) {
          pts[i] = [fminC, bminC]; any = true;
        }
      }
      if (any) out[i0 + ',' + i1] = pts;
    }
    return out;
  }

  // ── Step 2 辅助：有序数组分位数、PAVA 单调保序与 med_ex12_c 稀疏表查询 ──
  function quantileSorted(arr, p) {
    var m = arr.length;
    var pos = p * (m - 1);
    var lo = Math.floor(pos);
    var hi = Math.min(m - 1, lo + 1);
    return arr[lo] + (pos - lo) * (arr[hi] - arr[lo]);
  }

  function pava(vals) {
    var blocks = [], i;
    for (i = 0; i < vals.length; i++) {
      blocks.push([vals[i], 1]);
      while (blocks.length >= 2 &&
             (blocks[blocks.length - 2][0] / blocks[blocks.length - 2][1]) >
             (blocks[blocks.length - 1][0] / blocks[blocks.length - 1][1])) {
        var last = blocks.pop();
        blocks[blocks.length - 1][0] += last[0];
        blocks[blocks.length - 1][1] += last[1];
      }
    }
    var out = [], j, b;
    for (i = 0; i < blocks.length; i++) {
      b = blocks[i];
      var m = b[0] / b[1];
      for (j = 0; j < b[1]; j++) out.push(m);
    }
    return out;
  }

  // 自动从 corMeta 或全局 RAIL_POOLS 取得对应方向的 med_ex12_c 稀疏表，兼容未显式挂载 medF/medR 的周边脚本
  function medTableFor(corMeta, reversed) {
    if (corMeta && (corMeta.medF || corMeta.medR)) {
      return reversed ? (corMeta.medR || null) : (corMeta.medF || null);
    }
    if (typeof window !== 'undefined' && window.RAIL_POOLS && corMeta && corMeta.key) {
      var pl = window.RAIL_POOLS[corMeta.key];
      if (pl) return reversed ? (pl.medR || null) : (pl.medF || null);
    }
    return null;
  }

  // ── 目标车逐站时刻（Step 2：prof_als_c + med_ex12_c + 首尾 c/2 拆解 + PAVA 保序）──
  // 与 chaiche.py pass_times() 逐位同源；C-40（corridorCeiling）已随 Step 2 整体退役。
  function passTimes(cor, targetSer, prof, medTable, virtualIdx, bypassIdx) {
    var res = {}, k, i;
    var vset = virtualIdx || {};
    var bset = bypassIdx || {};
    for (k = 0; k < targetSer.length; k++) {
      var s = targetSer[k];
      if (vset[s[0]]) {
        res[s[0]] = { arr: s[1], dep: s[2], dwell: 0, stop: false, virtual: true,
                      name: s[4], exTot: null, iqrMin: null };
      } else {
        res[s[0]] = { arr: s[1], dep: s[2], dwell: s[3], stop: true,
                      name: s[4], exTot: null, iqrMin: null };
      }
    }
    var cum = prof ? prof.cum : null;
    var cAls = (prof && prof.c) || 0;
    var med = medTable || {};

    var nseg = Math.max(0, targetSer.length - 1);
    var segInfo = new Array(nseg);
    for (k = 0; k < nseg; k++) {
      var si0 = targetSer[k][0], sd0 = targetSer[k][2];
      var si1 = targetSer[k + 1][0], sa1 = targetSer[k + 1][1];
      var cAcc = vset[si0] ? 0 : (cAls * 0.5);
      var cDec = vset[si1] ? 0 : (cAls * 0.5);
      var cEnd = cAcc + cDec;
      var spanT = sa1 - sd0;
      var pureT = spanT - cEnd;
      var uSeg = cum ? (cum[si1] - cum[si0]) : 0;
      segInfo[k] = [si0, sd0, si1, sa1, cAcc, cDec, cEnd, spanT, pureT, uSeg];
    }

    for (k = 0; k < nseg; k++) {
      var sg = segInfo[k];
      var i0 = sg[0], d0 = sg[1], i1 = sg[2], a1 = sg[3];
      var cAccK = sg[4], cEndK = sg[6], spanTK = sg[7], pureTK = sg[8], uSegK = sg[9];
      if (i1 - i0 < 2) continue;
      var vleg = !!(vset[i0] || vset[i1]);
      var mids = [];
      for (i = i0 + 1; i < i1; i++) {
        if (!bset[i]) mids.push(i);
      }
      if (!mids.length) continue;

      // 仅用本车其余已知段在线估计速度因子 s_est，计算单侧超额 exTot（C-32b）
      var exTot = null;
      if (cum && uSegK > 0.5) {
        var otherR = [];
        for (var j = 0; j < nseg; j++) {
          if (j === k) continue;
          if (segInfo[j][9] > 0.5 && segInfo[j][8] > 0.5) {
            otherR.push(segInfo[j][8] / segInfo[j][9]);
          }
        }
        var sEst;
        if (otherR.length) {
          otherR.sort(function (x, y) { return x - y; });
          sEst = Math.max(CFG.ALS_ALPHA_MIN, Math.min(CFG.ALS_ALPHA_MAX, quantileSorted(otherR, 0.5)));
        } else {
          sEst = 1.0;
        }
        exTot = pureTK - sEst * uSegK;
      }

      var rRaw = new Array(mids.length);
      var iqrs = new Array(mids.length);
      var prefix = i0 + ',' + i1 + ',';
      for (var mi = 0; mi < mids.length; mi++) {
        var idx = mids[mi];
        var hit = med[prefix + idx];
        var r, iq;
        if (hit !== undefined && hit !== null) {
          r = hit[0]; iq = hit[1];
        } else {
          if (cum && uSegK > 0) r = (cum[idx] - cum[i0]) / uSegK;
          else r = (idx - i0) / Math.max(i1 - i0, 1);
          iq = null;
        }
        if (r < 1e-6) r = 1e-6;
        else if (r > 1 - 1e-6) r = 1 - 1e-6;
        rRaw[mi] = r;
        iqrs[mi] = iq;
      }

      var rIso = pava(rRaw);
      var useC = (spanTK > cEndK + 1.0);
      var effSpan = useC ? (spanTK - cEndK) : spanTK;
      var baseT = useC ? (d0 + cAccK) : d0;

      var prev = d0;
      for (mi = 0; mi < mids.length; mi++) {
        idx = mids[mi];
        var tt = baseT + rIso[mi] * effSpan;
        if (tt < prev + 0.1) tt = prev + 0.1;
        if (tt > a1 - 0.1) tt = a1 - 0.1;
        prev = tt;
        var iqVal = iqrs[mi];
        var rec = {
          arr: tt, dep: tt, dwell: 0, stop: false,
          name: cor.stations[idx].name,
          exTot: exTot,
          iqrMin: (iqVal !== null) ? (iqVal * effSpan) : null
        };
        if (iqVal !== null) rec.medHit = true;
        if (vleg) rec.virtualLeg = true;
        res[idx] = rec;
      }
    }
    return res;
  }

  // ── 三重校验判定 ────────────────────────────────────────────
  // ── 统一判定（CONTRACT v1，C-1 ~ C-12）──────────────────────────
  // 对每一对 (本车, 对方车) 只判定一次，同时产出两个方向的记录：
  //   本车是通过方 → hits / weak      本车是停站方 → taken / takenWeak
  // 两个方向共用同一次判定，因此「一端有一端没有」在结构上不可能发生。
  function pairVerdict(et, eo) {
    var aT = et.arr, dT = et.dep, aO = eo.arr, dO = eo.dep;
    if (Math.abs(aT - aO) < 1e-9 && Math.abs(dT - dO) < 1e-9) return null;
    var vT = Math.max(aO - aT, dT - dO);   // 本车越出对方窗口的量
    var vO = Math.max(aT - aO, dO - dT);   // 对方越出本车窗口的量
    if (vT <= 0 && vO > 0) return { role: 'T', margin: -vT, inside: vT < 0 };
    if (vO <= 0 && vT > 0) return { role: 'O', margin: -vO, inside: vO < 0 };
    if (vT <= 0 && vO <= 0) return null;   // 两边都嵌套（窗口相同）→ 无法判定
    if (Math.abs(vT - vO) < 1e-9) return null;   // 窗口刚接触/对称，无法判定谁越行
    if (vT < vO) return { role: 'T', margin: -vT, inside: false };
    return { role: 'O', margin: -vO, inside: false };
  }

  // C-22：越行必须发生在同一条走廊的同一段径路上。与 chaiche._pair_on_corridor 逐条对应。
  //   1. 停站方在本站的前后停靠站至少一个在本走廊内；都不在 → 它只是在本站端点接入，
  //      两车很可能分属不同车场（成都东的 G969、福州的 G1644）。
  //   2. 通过方在本站不能是始发站；始发车没有「到达」，不存在「后到先走」（成都东的 G8559）。
  // 注意：网页车次池是 [站索引, 到, 发] 的紧凑数组，不是对象，必须先还原站名。
  function fullStopNames(cor, rows, reversed, realOnly) {
    if (!rows) return null;
    var n = cor.stations.length, out = [];
    for (var i = 0; i < rows.length; i++) {
      if (realOnly && rows[i][3]) continue;
      var idx = rows[i][0];
      if (idx === null || idx === undefined) continue;
      var nm;
      if (idx >= n) nm = (cor._ext && cor._ext[idx - n]) || null;
      else {
        var k = reversed ? (n - 1 - idx) : idx;
        nm = (cor.stations[k] && cor.stations[k].name) || null;
      }
      out.push(nm);
    }
    return out;
  }

  function pairOnCorridor(nm, corNames, pNames, wNames) {
    if (wNames && wNames.length) {
      var k = wNames.indexOf(nm);
      if (k >= 0) {
        var prev = (k > 0) ? wNames[k - 1] : null;
        var nxt = (k + 1 < wNames.length) ? wNames[k + 1] : null;
        if (corNames.indexOf(prev) < 0 && corNames.indexOf(nxt) < 0) return false;
      }
    }
    if (pNames && pNames.length) {
      if (pNames.indexOf(nm) === 0) return false;
    }
    return true;
  }

  // C-23：通过时刻是插值时必须证明它中途没离开本线。与 chaiche._passer_left_line 对应。
  // 只对「通过方在本站不停车」生效；停车的情形有真实到发时刻，不是插值。
  function passerLeftLine(pNames, pSer, i, station, corNames, lineExtra) {
    if (pNames && pNames.length && pNames.indexOf(station) >= 0) return false;
    var prevn = null, nextn = null;
    for (var k = 0; k < (pSer || []).length; k++) {
      var idx = pSer[k][0], nm = pSer[k][4];
      if (idx < i) prevn = nm;
      else if (idx > i && nextn === null) nextn = nm;
    }
    if (!prevn || !nextn) return false;
    var a = pNames.indexOf(prevn), b = pNames.indexOf(nextn);
    if (a < 0 || b < 0) return false;
    for (var j = a + 1; j < b; j++) {
      var m = pNames[j];
      if (!m || corNames.indexOf(m) >= 0) continue;   // 走廊内已收录
      if (lineExtra.indexOf(m) >= 0) continue;        // 线上有、只是走廊没收录
      return true;
    }
    return false;
  }

  // C-24：官方线站表索引（data.lineSta 随 rail.js 下发，约 87 KB）。
  // 与 chaiche.lines_between 同义：返回同时包含 a、b 的线；判不出返回 null。
  var _STA_LINE = null, _PAIR_LINE = {};
  function lineIndex(data) {
    if (_STA_LINE) return;
    _STA_LINE = {};
    var src = (data && data.lineSta) || {};
    for (var ln in src) {
      if (!src.hasOwnProperty(ln)) continue;
      var arr = src[ln];
      for (var i = 0; i < arr.length; i++) {
        (_STA_LINE[arr[i]] = _STA_LINE[arr[i]] || []).push(ln);
      }
    }
  }
  // C-24 径路补全：与 chaiche._PATH_ONLY_PAIRS 逐字同源。官方线表是「线—站序列」
  // 粒度，跨线路所的多段径路查不出共同线，linesBetween 返回 null（保守放行）。
  // 这些站对只有一条径路，补在这里让 C-24b 能按「唯一且不同」正常判定。
  var _PATH_ONLY = {
    '曲阜东|泗水南': '大王庄联络线'    // 泗水南—日兰—大王庄所—大王庄联络线—南夏宋所—南夏宋联络线—曲阜东
  };
  function linesBetween(a, b) {
    if (!a || !b || a === b) return null;
    var k = a + '|' + b;
    if (_PAIR_LINE.hasOwnProperty(k)) return _PAIR_LINE[k];
    var la = _STA_LINE && _STA_LINE[a], lb = _STA_LINE && _STA_LINE[b], out = null;
    if (la && lb) {
      var set = {}, hit = [], i;
      for (i = 0; i < la.length; i++) set[la[i]] = 1;
      for (i = 0; i < lb.length; i++) if (set[lb[i]]) hit.push(lb[i]);
      if (hit.length) out = hit;
    }
    if (out === null) {                 // 跨线路所的径路：按补全表判
      var pk = (a < b) ? (a + '|' + b) : (b + '|' + a);
      if (_PATH_ONLY.hasOwnProperty(pk)) out = [_PATH_ONLY[pk]];
    }
    _PAIR_LINE[k] = out;
    return out;
  }
  // 该车在本站的进站段/出站段各属哪些线（C-24 取**出站段**判分叉）
  function linesSplit(names, station, ser, i) {
    if (!names || !names.length) return { lin: null, lout: null };
    var a = null, b = null, k = names.indexOf(station);
    if (k >= 0) {
      a = (k > 0) ? names[k - 1] : null;
      b = (k + 1 < names.length) ? names[k + 1] : null;
    } else {
      for (var j = 0; j < (ser || []).length; j++) {
        var idx = ser[j][0], nm = ser[j][4];
        if (idx < i) a = nm;
        else if (idx > i && b === null) b = nm;
      }
    }
    return { lin: linesBetween(a, station), lout: linesBetween(station, b) };
  }

  // C-24 恢复通道：本站之前（按各自经停顺序）两车共同停靠过的站数。方向无关。
  // 与 chaiche._prior_common_stops 同源：用经停序列自身顺序取「之前」，
  // 不借走廊下标（反向车次下标递减，会把「之后」当成「之前」）。
  function priorCommonStops(pNames, wNames, station) {
    if (!pNames || !wNames) return 0;
    var ip = pNames.indexOf(station), iw = wNames.indexOf(station);
    if (ip < 0 || iw < 0) return 0;
    var set = {}, j, n = 0;
    for (j = 0; j < ip; j++) if (pNames[j]) set[pNames[j]] = 1;
    var seen = {};
    for (j = 0; j < iw; j++) {
      var m = wNames[j];
      if (m && set[m] && !seen[m]) { seen[m] = 1; n++; }
    }
    return n;
  }

  // C-24 恢复通道：两车是否「确实在同一条线上跑到本站」。
  // 本站之前共同停靠 >= C24_MIN_COMMON 站，或走廊内共同起跑段 >= C24_MIN_SPAN_KM。
  function c24SameLineStrong(cor, i, pNames, wNames, pSer, wSer, station) {
    if (priorCommonStops(pNames, wNames, station) >= CFG.C24_MIN_COMMON) return true;
    if (!pSer || !wSer || !pSer.length || !wSer.length) return false;
    var st = cor.stations || [];
    if (!(i >= 0) || i >= st.length) return false;
    var s0 = Math.max(pSer[0][0], wSer[0][0]);
    if (!(s0 >= 0) || s0 >= st.length) return false;
    var k0 = st[s0].km, k1 = st[i].km;
    if (k0 === null || k0 === undefined || k1 === null || k1 === undefined) return false;
    return Math.abs(k1 - k0) >= CFG.C24_MIN_SPAN_KM;
  }

  function classify(margin, inside, pEntry, dwW, forced, tol) {
    var tags = [], pdw = (pEntry.dep - pEntry.arr) || 0;
    if (pEntry.stop) {
      if (pdw <= 0) tags.push('zero_dwell');
      else if (pdw < CFG.MIN_DWELL_FOR_WAIT) tags.push('dual_stop');
      else tags.push('dual_stop_long');
    }
    tags.push(dwW >= CFG.MIN_DWELL_FOR_WAIT ? 'wait_evidence' : 'wait_unknown');
    if (forced) tags.push('forced');
    var purePass = !pEntry.stop && dwW >= CFG.MIN_DWELL_FOR_WAIT;
    var grade, reason;
    if (margin > 0 && inside) {
      if (tags.indexOf('dual_stop_long') >= 0) {
        return { bucket: 'weak', grade: 'C', tags: tags, reason: '双长停（通过方也停 ≥5 分），可能不同车场' };
      }
      if (margin < 1) {
        if (purePass) {
          return { bucket: 'hits', grade: 'B', tags: tags.concat(['edge_inside']), reason: '通过式越行，余量不足 1 分但在估算误差内' };
        }
        return { bucket: 'weak', grade: 'C', tags: tags.concat(['edge_inside']), reason: '通过时刻贴窗口内边界，余量不足 1 分' };
      }
      if (purePass) {
        grade = (dwW >= CFG.STRONG_DWELL && margin >= 3) ? 'A' : 'B';
      } else if (dwW >= CFG.STRONG_DWELL && margin >= 3) grade = 'A';
      else if (dwW >= CFG.STRONG_DWELL || margin >= 2) grade = 'B';
      else grade = 'C';
      if (tags.indexOf('dual_stop') >= 0 && grade === 'A') grade = 'B';
      reason = tags.indexOf('dual_stop') >= 0
        ? '双停越行：通过方也停 ' + Math.round(pdw) + ' 分'
        : '本车停站期间该车进站又出站（后到先走）';
      return { bucket: (grade === 'A' || grade === 'B') ? 'hits' : 'weak', grade: grade, tags: tags, reason: reason };
    }
    if (margin >= 0) {
      if (purePass) {
        return { bucket: 'hits', grade: 'B', tags: tags.concat(['edge_touch']),
                 reason: '通过时刻与窗口边界同刻（估算误差内），按位置交换确认' };
      }
      return { bucket: 'weak', grade: 'C', tags: tags.concat(['edge_touch']), reason: '通过时刻与窗口边界同刻，无法判定' };
    }
    // C-29：forced 只证明「区间内位置交换成立」，不证明交换发生在**这一站**。
    // 推算通过时刻落在停站窗口外 ≤EDGE_TOL，还在估算误差内，按确认 B 保留；
    // 超出 EDGE_TOL 就说明「本站没发生待避」已有定量依据，降为待定、站点标存疑。
    if (forced) {
      var _out = -margin;
      if (_out <= CFG.EDGE_TOL) {
        return { bucket: 'hits', grade: 'B', tags: tags.concat(['edge_outside', 'anchor_uncertain']),
                 reason: '区间内位置交换成立（±' + CFG.FORCED_TOL + ' 分估算误差），具体站可能不在此处' };
      }
      return { bucket: 'weak', grade: 'C', tags: tags.concat(['edge_outside', 'anchor_uncertain']),
               reason: '区间内位置交换成立，但推算通过时刻在停站窗口外 ' + _out.toFixed(1) + ' 分，站点存疑' };
    }
    if (-margin <= CFG.EDGE_TOL && purePass) {
      return { bucket: 'hits', grade: 'B', tags: tags.concat(['edge_outside']),
               reason: '通过式越行，余量 ' + (-margin).toFixed(1) + ' 分在 3 分估算误差内' };
    }
    return { bucket: 'weak', grade: 'C', tags: tags.concat(['edge_outside']),
             reason: '通过时刻在窗口外 ' + (-margin).toFixed(1) + ' 分，容差内候补' };
  }

  // C-19 线路归属：实测旅行速度超过走廊声明的 vmax → 这趟车不跑这条线。
  // vmax 的语义是「这条线最快能跑多快」；此前它只约束剖面拟合、判定阶段仍放行，
  // 于是京广高铁的 G 车在普速线的高碑店/北京丰台被判成「踩了普速车」。
  // C-19（2026-11-06 裁决 A）：线路归属不得读取车次首字母。
  // 原 kindOk 按 cor.kinds 白/黑名单读首字母，字头重定义后会确定性失效；
  // 改由 linePaceOk 的 vmax 上限 / 参考速度下限承担线别隔离。
  // kinds 字段作为历史配置保留，判定代码不读取。与 chaiche.py kind_ok() 同源。
  function kindOk(cor, code) {
    return !!code;
  }

  function linePaceOk(cor, ser, fullRealNames, corNames, lineExtra) {
    var vmax = cor.vmax, ref = cor.refPace;
    if (!ser || ser.length < 2) return true;
    var st = cor.stations || [];
    var j, q, si, sj, sk;

    // 预先按完整真实经停识别各相邻段是否离廊绕行（detour）并切出连续非绕行本线切片
    var hasDetour = false;
    var segDetour = new Array(ser.length - 1);
    for (j = 0; j < ser.length - 1; j++) segDetour[j] = false;
    var slices = [];
    if (fullRealNames) {
      var cNames = corNames || st.map(function (x) { return x.name; });
      var lExtra = lineExtra || [];
      var cur = [ser[0]];
      for (j = 0; j < ser.length - 1; j++) {
        var nmA = ser[j][4], nmB = ser[j + 1][4], detour = false;
        var ia = fullRealNames.indexOf(nmA);
        if (ia >= 0) {
          var ib = fullRealNames.indexOf(nmB, ia + 1);
          if (ib > ia + 1) {
            for (q = ia + 1; q < ib; q++) {
              var mn = fullRealNames[q];
              if (mn && cNames.indexOf(mn) < 0 && lExtra.indexOf(mn) < 0) {
                detour = true; break;
              }
            }
          }
        }
        segDetour[j] = detour;
        if (detour) {
          hasDetour = true;
          if (cur.length >= 2) slices.push(cur);
          cur = [ser[j + 1]];
        } else {
          cur.push(ser[j + 1]);
        }
      }
      if (cur.length >= 2) slices.push(cur);
    }

    // 2026-11-29 Step 1 对称单段纯运速上限 + 2026-12-01 离廊绕行段切片豁免（与 chaiche.py 逐位同构）
    var vlim = segSpeedLimit(cor);
    var vlimDetourHit = false;
    if (vlim < CFG.MAX_PLAUSIBLE_KPH) {
      for (var _sj = 0; _sj < ser.length - 1; _sj++) {
        var _ia = ser[_sj][0], _ib = ser[_sj + 1][0];
        if (_ia >= 0 && _ia < st.length && _ib >= 0 && _ib < st.length) {
          var _ka = st[_ia].km, _kb = st[_ib].km;
          var _dtS = ser[_sj + 1][1] - ser[_sj][2];
          if (_ka !== null && _ka !== undefined && _kb !== null && _kb !== undefined && _dtS > 0) {
            var _dk = Math.abs(_kb - _ka);
            if (_dk >= 30 && (_dk / (_dtS / 60)) > vlim) {
              if (segDetour[_sj]) vlimDetourHit = true;
              else return false;
            }
          }
        }
      }
    }

    function hasValidNonDetourSlice() {
      if (!hasDetour || !slices.length) return false;
      for (var _i = 0; _i < slices.length; _i++) {
        var _sl = slices[_i];
        var _sk0 = st[_sl[0][0]].km, _sk1 = st[_sl[_sl.length - 1][0]].km;
        if (_sk0 === null || _sk0 === undefined || _sk1 === null || _sk1 === undefined) continue;
        var _sd = Math.abs(_sk1 - _sk0);
        var _sdt = _sl[_sl.length - 1][1] - _sl[0][2];
        if (_sd < 50 || _sdt <= 0) continue;
        var _sp = _sd / (_sdt / 60);
        if (vmax && _sp > vmax) continue;
        if (!ref || _sp >= ref * 0.5) return true;
        var _smdw = 0, _swait = false;
        for (var _k = 1; _k < _sl.length - 1; _k++) {
          _smdw += _sl[_k][3];
          if (_sl[_k][3] >= CFG.MIN_DWELL_FOR_WAIT) _swait = true;
        }
        var _srdt = _sdt - _smdw;
        if (_swait && _srdt > 0 && (_sd / (_srdt / 60)) >= ref * CFG.C20_RUN_RATIO) return true;
      }
      return false;
    }

    if (vlimDetourHit) return hasValidNonDetourSlice();

    var i0 = ser[0][0], i1 = ser[ser.length - 1][0];
    if (!(i0 >= 0 && i0 < st.length && i1 >= 0 && i1 < st.length)) return true;
    var k0 = st[i0].km, k1 = st[i1].km;
    if (k0 === null || k0 === undefined || k1 === null || k1 === undefined) return true;
    var dt = ser[ser.length - 1][1] - ser[0][2];
    if (dt <= 0) return true;
    var dist = Math.abs(k1 - k0);
    if (dist < 50) return true;   // 短区间受整分钟取整影响太大，不判定
    var pace = dist / (dt / 60);
    if (vmax && pace > vmax) {    // C-19 上限（含离廊绕行超速恢复通道）
      if (hasDetour) return hasValidNonDetourSlice();
      return false;
    }
    if (ref && pace < ref * 0.5) {                     // C-20 下限 + C-20b/C-20c 恢复通道
      var midDw = 0, hasWait = false;
      for (j = 1; j < ser.length - 1; j++) {
        midDw += ser[j][3];
        if (ser[j][3] >= CFG.MIN_DWELL_FOR_WAIT) hasWait = true;
      }
      var runDt = dt - midDw;
      if (hasWait && runDt > 0 && (dist / (runDt / 60)) >= ref * CFG.C20_RUN_RATIO) {
        return true;
      }
      // C-20c（2026-11-28 / 2026-12-01 扩展，与 chaiche.py _line_pace_ok 逐位同构）
      if (fullRealNames) {
        if (!hasDetour) {
          if (hasWait && ser.length >= 3) {
            var cruiseDt = runDt - (ser.length - 2) * CFG.C20_STOP_LOSS;
            if (cruiseDt > 0 && (dist / (cruiseDt / 60)) >= ref * CFG.C20_CRUISE_RATIO) {
              return true;
            }
          }
        } else {
          for (si = 0; si < slices.length; si++) {
            var sl = slices[si], hasUniq = false, hasUniqPair = false;
            for (sj = 0; sj < sl.length; sj++) {
              var sline = _STA_LINE && _STA_LINE[sl[sj][4]];
              if (sline && sline.length === 1) { hasUniq = true; break; }
            }
            if (!hasUniq) {
              for (q = 0; q < sl.length - 1; q++) {
                var lb = linesBetween(sl[q][4], sl[q + 1][4]);
                if (lb && lb.length === 1) { hasUniqPair = true; break; }
              }
            }
            if (!hasUniq && !hasUniqPair) continue;
            var sk0 = st[sl[0][0]].km, sk1 = st[sl[sl.length - 1][0]].km;
            if (sk0 === null || sk0 === undefined || sk1 === null || sk1 === undefined) continue;
            var sd = Math.abs(sk1 - sk0);
            var sdt = sl[sl.length - 1][1] - sl[0][2];
            if (sd < 50 || sdt <= 0) continue;
            var sp = sd / (sdt / 60);
            if (vmax && sp > vmax) continue;
            if (hasUniq) {
              if (sp >= ref * 0.5) return true;
              var smdw = 0, swait = false;
              for (sk = 1; sk < sl.length - 1; sk++) {
                smdw += sl[sk][3];
                if (sl[sk][3] >= CFG.MIN_DWELL_FOR_WAIT) swait = true;
              }
              var srdt = sdt - smdw;
              if (swait && srdt > 0 && (sd / (srdt / 60)) >= ref * CFG.C20_RUN_RATIO) {
                return true;
              }
            } else if (sp >= ref * CFG.C20_SLICE_UNIQ_RATIO) {
              return true;
            }
          }
        }
      }
      return false;
    }
    return true;
  }

  // 主导方向校验：与 chaiche._cor_dir_ok 同源，防 V 形折返车镜像破缺
  function corDirOk(cor, rows, reversed) {
    if (!rows) return true;
    var n = cor.stations.length, ii = [], i;
    for (i = 0; i < rows.length; i++) {
      var idx = rows[i][0];
      if (idx >= n) continue;
      ii.push(reversed ? (n - 1 - idx) : idx);
    }
    if (ii.length < 2) return false;
    var ups = 0, downs = 0;
    for (i = 0; i < ii.length - 1; i++) {
      if (ii[i + 1] > ii[i]) ups++;
      else if (ii[i + 1] < ii[i]) downs++;
    }
    return ups > downs;
  }

  // ── 走廊方向级预计算缓存（Step 2 S2-4：供 judgePair 与 analyzeStation 共享）──
  // 同一 (走廊, 方向, 数据日) 只扫描一次全池，预缓存 stopSeries / linePaceOk / fullStopNames /
  // trueTerminalName / sameSourcePt 及按站索引 bySta，避免大站查询对 800+ 车反复重算。
  var COR_DIR_CACHE = {};

  function buildDirGeo(cor, reversed) {
    if (!reversed) {
      cor._ext = cor.ext;
      return cor;
    }
    var st = cor.stations.slice().reverse();
    var known = [], i;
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
      name: cor.name, stations: st, junctions: cor.junctions, key: cor.key,
      vmax: cor.vmax, vmaxSeg: cor.vmaxSeg, kinds: cor.kinds,
      tol: cor.tol, tolFwd: cor.tolFwd, tolRev: cor.tolRev,
      refPace: cor.refPace, lineExtra: cor.lineExtra,
      profP90: cor.profP90, lowConf: cor.lowConf,
      cutoverException: cor.cutoverException, hubLink: cor.hubLink,
      bypassRules: cor.bypassRules, _ext: cor.ext
    };
  }

  function isReversedRows(cor, rows) {
    var n = cor.stations.length, idx = [], i;
    for (i = 0; i < rows.length; i++) {
      if (rows[i][0] < n) idx.push(rows[i][0]);
    }
    if (idx.length < 2) return false;
    var ups = 0, downs = 0;
    for (i = 0; i < idx.length - 1; i++) {
      if (idx[i + 1] > idx[i]) ups++;
      else if (idx[i + 1] < idx[i]) downs++;
    }
    return downs > ups;
  }

  function getDirCache(corMeta, corGeoHint, reversed) {
    var ck = (corMeta.key || '') + '|' + (reversed ? 'R' : 'F') + '|' + S4PT_DAY;
    var hit = COR_DIR_CACHE[ck];
    if (hit && hit.trainsRef === corMeta.trains) return hit;

    var corGeo = corGeoHint || buildDirGeo(corMeta, reversed);
    if (!corGeo._ext && corMeta.ext) corGeo._ext = corMeta.ext;
    var trains = corMeta.trains || {};
    var n = corGeo.stations.length;
    var corNames = new Array(n);
    for (var i = 0; i < n; i++) corNames[i] = corGeo.stations[i].name;
    var lineExtra = corGeo.lineExtra || corMeta.lineExtra || [];
    var entries = {};
    var onlineCodes = [];
    var bySta = new Array(n);
    for (i = 0; i < n; i++) bySta[i] = [];

    for (var code in trains) {
      if (!trains.hasOwnProperty(code)) continue;
      var rows = trains[code];
      var ser = stopSeries(corGeo, rows, reversed);
      if (ser.length < 2) continue;
      var dirOk = corDirOk(corGeo, rows, reversed);
      var allNames = fullStopNames(corGeo, rows, reversed, false);
      var realNames = fullStopNames(corGeo, rows, reversed, true);
      var paceOk = dirOk && linePaceOk(corGeo, ser, realNames, corNames, lineExtra);
      var term = trueTerminalName(corGeo, rows, reversed);
      var bidx = bypassedIndices(corGeo, rows, reversed);
      var vidx = virtualIndices(corGeo, rows, reversed);
      var route = fullEnds(corMeta, rows) || (ser[0][4] + '→' + ser[ser.length - 1][4]);
      var pt = null, ptKeys = null;
      if (paceOk && kindOk(corGeo, code)) {
        pt = sameSourcePt(corMeta, corGeo, trains, code, reversed, ser);
        if (pt) {
          ptKeys = Object.keys(pt);
          onlineCodes.push(code);
          for (var qi = 0; qi < ptKeys.length; qi++) {
            var si = parseInt(ptKeys[qi], 10);
            if (si >= 0 && si < n) {
              var pe = pt[si];
              bySta[si].push({
                code: code, arr: pe.arr, dep: pe.dep,
                dwell: (pe.dep - pe.arr) || 0, term: term
              });
            }
          }
        }
      }
      entries[code] = {
        ser: ser, bidx: bidx, vidx: vidx, dirOk: dirOk, paceOk: paceOk,
        term: term, route: route, allNames: allNames, realNames: realNames,
        pt: pt, ptKeys: ptKeys
      };
    }

    var dc = {
      corMeta: corMeta, corGeo: corGeo, reversed: reversed,
      trainsRef: corMeta.trains, corNames: corNames, lineExtra: lineExtra,
      entries: entries, onlineCodes: onlineCodes, bySta: bySta
    };
    COR_DIR_CACHE[ck] = dc;
    return dc;
  }

  // 单对车核心判定（judgePair 与 analyzeStation 共享唯一真源，保证 100% 语义等价）
  function judgeOnePair(dc, targetCode, targetSer, pt, tkeys, termT, tAllNames, tRealNames, other, tol, out) {
    var oEnt = dc.entries[other];
    if (!oEnt || !oEnt.pt) return;
    var cor = dc.corGeo;
    var corNames = dc.corNames;
    var lineExtra = dc.lineExtra;
    var serFull = oEnt.ser;
    var ptO = oEnt.pt;
    var termO = oEnt.term;
    if (termO === null) {
      out.notes.push({ code: other, reason: 'no_terminal_data（对方经停缺站名，未做终到站过滤）' });
    }
    var route = oEnt.route;
    var oAllNames = oEnt.allNames;
    var oRealNames = oEnt.realNames;

    // C-39（车对级最小模差统一定日，与 chaiche.py 逐位同构）
    var sharedIdx = [], q;
    for (q = 0; q < tkeys.length; q++) {
      var qi = tkeys[q];
      if (qi in ptO) sharedIdx.push(parseInt(qi, 10));
    }
    if (!sharedIdx.length) return;
    sharedIdx.sort(function (a, b) { return a - b; });
    var candKs = {}, kList = [];
    for (q = 0; q < sharedIdx.length; q++) {
      var _df = pt[sharedIdx[q]].arr - ptO[sharedIdx[q]].arr;
      var _k1 = Math.floor((_df + 720) / 1440);
      var _k2 = -Math.floor((-_df + 720) / 1440);
      if (!candKs[_k1]) { candKs[_k1] = 1; kList.push(_k1); }
      if (!candKs[_k2]) { candKs[_k2] = 1; kList.push(_k2); }
    }
    var bestK = 0, bestMg = Infinity, bestAbsK = Infinity, bestD0 = Infinity;
    var diff0 = pt[sharedIdx[0]].arr - ptO[sharedIdx[0]].arr;
    for (q = 0; q < kList.length; q++) {
      var _kk = kList[q], _sh = _kk * 1440, _mg = Infinity;
      for (var _qi = 0; _qi < sharedIdx.length; _qi++) {
        var _g = Math.abs(pt[sharedIdx[_qi]].arr - (ptO[sharedIdx[_qi]].arr + _sh));
        if (_g < _mg) _mg = _g;
      }
      var _mgR = Math.round(_mg * 1e6) / 1e6;
      var _ak = Math.abs(_kk);
      var _d0R = Math.round(Math.abs(diff0 - _sh) * 1e6) / 1e6;
      if (_mgR < bestMg ||
          (_mgR === bestMg && (_ak < bestAbsK || (_ak === bestAbsK && _d0R < bestD0)))) {
        bestMg = _mgR; bestAbsK = _ak; bestD0 = _d0R; bestK = _kk;
      }
    }
    var dayShift = bestK * 1440;

    // Δ 翻转（严格站 A dep → 站 B arr，记录全部翻转区间）
    var common = [];
    for (q = 0; q < sharedIdx.length; q++) {
      var ci0 = sharedIdx[q];
      if (pt[ci0].stop && ptO[ci0].stop) common.push(ci0);
    }
    var flipsT = [], flipsO = [];
    if (common.length >= 2) {
      for (var k = 0; k < common.length - 1; k++) {
        var c0 = common[k], c1 = common[k + 1];
        if ((ptO[c0].dep + dayShift) < pt[c0].dep && (ptO[c1].arr + dayShift) > pt[c1].arr) {
          flipsT.push([c0, c1]);
        }
        if (pt[c0].dep < (ptO[c0].dep + dayShift) && pt[c1].arr > (ptO[c1].arr + dayShift)) {
          flipsO.push([c0, c1]);
        }
      }
    }

    var cands = [];
    var maxReach = Math.max(tol, CFG.EDGE_TOL, CFG.FORCED_TOL);
    for (var j = 0; j < sharedIdx.length; j++) {
      var i = sharedIdx[j];
      var et = pt[i], rawEo = ptO[i];
      var eo = dayShift !== 0
        ? { arr: rawEo.arr + dayShift, dep: rawEo.dep + dayShift, dwell: rawEo.dwell,
            stop: rawEo.stop, virtual: rawEo.virtual, virtualLeg: rawEo.virtualLeg,
            name: rawEo.name, exTot: rawEo.exTot, iqrMin: rawEo.iqrMin }
        : rawEo;
      var nm = (i < cor.stations.length) ? cor.stations[i].name : et.name;
      if (nm === termT || nm === termO) continue;
      var vd = pairVerdict(et, eo);
      if (!vd) continue;
      var p = (vd.role === 'T') ? et : eo;
      var w = (vd.role === 'T') ? eo : et;
      var dwW = (w.dep - w.arr) || 0;
      // 提前执行 O(1) 数值剪枝（等价于原顺序，但省去 99% 无效字符串/线表查询）
      if (dwW < CFG.WEAK_DWELL) continue;
      if ((p.dep - p.arr) >= CFG.MIN_DWELL_FOR_WAIT) continue;
      if (vd.margin < -maxReach) continue;

      var pNames = (vd.role === 'T') ? tAllNames : oAllNames;
      var wNames = (vd.role === 'T') ? oAllNames : tAllNames;
      var pRealNames = (vd.role === 'T') ? tRealNames : oRealNames;
      var wRealNames = (vd.role === 'T') ? oRealNames : tRealNames;
      var pSer0 = (vd.role === 'T') ? targetSer : serFull;
      var wSer0 = (vd.role === 'T') ? serFull : targetSer;
      if (!pairOnCorridor(nm, corNames, pNames, wNames)) continue;
      if (passerLeftLine(pNames, pSer0, i, nm, corNames, lineExtra)) continue;

      var pSplit0 = linesSplit(pNames, nm, pSer0, i);
      var wSplit0 = linesSplit(wNames, nm, wSer0, i);
      var c24Demote = false;
      var _inDisj = false;
      if (pSplit0.lin && wSplit0.lin && pSplit0.lin.length && wSplit0.lin.length) {
        _inDisj = true;
        for (var _ii = 0; _ii < pSplit0.lin.length; _ii++) {
          if (wSplit0.lin.indexOf(pSplit0.lin[_ii]) >= 0) { _inDisj = false; break; }
        }
      }
      if (_inDisj) continue;
      var _outDisj = false;
      if (pSplit0.lout && wSplit0.lout && pSplit0.lout.length && wSplit0.lout.length) {
        _outDisj = true;
        for (var _oi = 0; _oi < pSplit0.lout.length; _oi++) {
          if (wSplit0.lout.indexOf(pSplit0.lout[_oi]) >= 0) { _outDisj = false; break; }
        }
      }
      if (_outDisj) {
        var sameIn = false;
        if (pSplit0.lin && wSplit0.lin) {
          for (var si = 0; si < pSplit0.lin.length; si++) {
            if (wSplit0.lin.indexOf(pSplit0.lin[si]) >= 0) { sameIn = true; break; }
          }
        }
        if (!sameIn || !c24SameLineStrong(cor, i, pRealNames, wRealNames, pSer0, wSer0, nm)) continue;
        if (pSplit0.lin.length > 1 || wSplit0.lin.length > 1) c24Demote = true;
      }
      if (vd.margin < 0 && pRealNames && pRealNames.indexOf(nm) >= 0) continue;

      var sameFlips = (vd.role === 'T') ? flipsT : flipsO;
      var oppFlips = (vd.role === 'T') ? flipsO : flipsT;
      var deltaFlip = null;
      for (var _fi = 0; _fi < sameFlips.length; _fi++) {
        if (sameFlips[_fi][0] < i && i < sameFlips[_fi][1]) { deltaFlip = sameFlips[_fi]; break; }
      }
      if (!deltaFlip) {
        var _oppIv = null;
        for (var _oi2 = 0; _oi2 < oppFlips.length; _oi2++) {
          if (oppFlips[_oi2][0] < i && i < oppFlips[_oi2][1]) { _oppIv = oppFlips[_oi2]; break; }
        }
        if (_oppIv) {
          var _pHasMidStop = false;
          for (var _ps = 0; _ps < pSer0.length; _ps++) {
            if (pSer0[_ps][0] > _oppIv[0] && pSer0[_ps][0] < _oppIv[1] &&
                pSer0[_ps][3] >= CFG.MIN_DWELL_FOR_WAIT) {
              _pHasMidStop = true; break;
            }
          }
          if (!_pHasMidStop) continue;
        }
      }
      var forced = false;
      if (vd.margin < 0 && !vd.inside && deltaFlip &&
          deltaFlip[0] < i && i < deltaFlip[1] && -vd.margin <= CFG.FORCED_TOL) {
        var wser = (vd.role === 'T') ? serFull : targetSer, cnt = 0;
        var pPt = (vd.role === 'T') ? pt : ptO;
        var wShift = (vd.role === 'T') ? dayShift : 0;
        var pShift = (vd.role === 'T') ? 0 : dayShift;
        for (var kk = 0; kk < wser.length; kk++) {
          var ws = wser[kk];
          if (ws[0] > deltaFlip[0] && ws[0] < deltaFlip[1] && ws[3] >= CFG.WEAK_DWELL) {
            var pe = pPt[ws[0]];
            if (!pe) continue;
            var mCand = Math.min((pe.arr + pShift) - (ws[1] + wShift),
                                 (ws[2] + wShift) - (pe.dep + pShift));
            if (mCand >= -CFG.FORCED_TOL) cnt++;
          }
        }
        forced = (cnt === 1);
      }
      var purePassNow = !p.stop && dwW >= CFG.MIN_DWELL_FOR_WAIT;
      var tolEff = purePassNow ? Math.max(tol, CFG.EDGE_TOL) : tol;
      if (vd.margin < -tolEff && !forced) continue;
      var cl = classify(vd.margin, vd.inside, p, dwW, forced, tol);
      if (c24Demote && cl.bucket === 'hits') {
        cl.bucket = 'weak'; cl.grade = 'C';
        cl.tags = cl.tags.concat(['c24_shared_in']);
        cl.reason = '出站分岔，但进站段为多线共用（枢纽分场嫌疑）：' + cl.reason;
      }
      if (cl.bucket === 'weak' && !c24Demote && !(forced && -vd.margin > CFG.EDGE_TOL) &&
          (p.dep - p.arr) < CFG.WEAK_DWELL && dwW >= CFG.MIN_DWELL_FOR_WAIT &&
          deltaFlip && deltaFlip[0] < i && i < deltaFlip[1]) {
        cl.bucket = 'hits'; cl.grade = 'B';
        cl.tags = cl.tags.concat(['flip_proof']);
        cl.reason = '两端区间内位置交换成立（通过时刻差 ' + Math.abs(vd.margin).toFixed(1) + ' 分，估算误差内）';
      }
      var exT = p.exTot, iqrM = p.iqrMin;
      var lowEx = (exT !== null && exT !== undefined && exT >= CFG.C32_EX_TOT);
      var lowIqr = (iqrM !== null && iqrM !== undefined && iqrM >= CFG.C32_IQR_MIN);
      if (cl.bucket === 'hits' && cl.tags.indexOf('flip_proof') < 0 &&
          purePassNow && vd.margin < 0 && !forced &&
          (lowEx || lowIqr)) {
        cl.bucket = 'weak'; cl.grade = 'C';
        cl.tags = cl.tags.concat(['lowconf_margin']);
        var why = [];
        if (lowEx) why.push('跨度超额 +' + exT.toFixed(1) + ' 分（≥ ' + CFG.C32_EX_TOT + '）');
        if (lowIqr) why.push('供体离散度 ' + iqrM.toFixed(1) + ' 分（≥ ' + CFG.C32_IQR_MIN + '）');
        cl.reason = '该站推算低置信（' + why.join('，') + '），负余量通过式：' + cl.reason;
      }
      var wLast = (vd.role === 'T') ? serFull[serFull.length - 1][4] : targetSer[targetSer.length - 1][4];
      var wTerm = (vd.role === 'T') ? termO : termT;
      if (nm === wLast && wTerm && nm !== wTerm) cl.tags.push('cross_line_long_stop');
      if (p.virtual || p.virtualLeg) cl.tags.push('virtual_anchor');
      cands.push({
        idx: i, station: nm, code: other, route: route,
        arr: w.arr, dep: w.dep, dwell: dwW, pass: p.arr,
        otherArr: p.arr, otherDep: p.dep, otherDwell: (p.dep - p.arr) || 0,
        margin: vd.margin, marginBefore: p.arr - w.arr, marginAfter: w.dep - p.dep,
        deltaFlip: deltaFlip, forced: forced,
        grade: cl.grade, tags: cl.tags, reason: cl.reason,
        bucket: cl.bucket, role: vd.role
      });
    }
    if (!cands.length) return;
    var byRole = { T: [], O: [] };
    for (var ci = 0; ci < cands.length; ci++) byRole[cands[ci].role].push(cands[ci]);
    var roles = ['T', 'O'];
    for (var ri = 0; ri < 2; ri++) {
      var rc = byRole[roles[ri]];
      if (!rc.length) continue;
      rc.sort(function (x, y) {
        var px = x.bucket === 'hits' ? 0 : (x.tags.indexOf('forced') >= 0 ? 1 : 2);
        var py = y.bucket === 'hits' ? 0 : (y.tags.indexOf('forced') >= 0 ? 1 : 2);
        return (px - py) || (y.margin - x.margin) || (y.dwell - x.dwell) || (x.idx - y.idx);
      });
      var anchor = rc[0];
      anchor.extraStations = rc.slice(1).map(function (z) { return z.station; });
      var list;
      if (anchor.role === 'O') list = (anchor.bucket === 'hits') ? out.taken : out.takenWeak;
      else list = (anchor.bucket === 'hits') ? out.hits : out.weak;
      list.push(anchor);
    }
  }

  function judgePair(cor, targetCode, targetSer, pt, trains, tol, reversed, corMeta) {
    var out = { hits: [], weak: [], taken: [], takenWeak: [], notes: [] };
    if (tol === undefined || tol === null) tol = CFG.EDGE_TOL;
    if (!pt) pt = {};
    var meta = corMeta || cor;
    var dc = getDirCache(meta, cor, reversed);
    var tEnt = dc.entries[targetCode];
    var termT = tEnt ? tEnt.term : trueTerminalName(cor, trains[targetCode], reversed);
    if (termT === null) {
      out.notes.push({ code: targetCode, reason: 'no_terminal_data（本车经停缺站名，未做终到站过滤）' });
    }
    var tAllNames = tEnt ? tEnt.allNames : fullStopNames(cor, trains[targetCode], reversed, false);
    var tRealNames = tEnt ? tEnt.realNames : fullStopNames(cor, trains[targetCode], reversed, true);
    var tOk = tEnt ? tEnt.paceOk
      : (linePaceOk(cor, targetSer, tRealNames, dc.corNames, dc.lineExtra) && corDirOk(cor, trains[targetCode], reversed));
    if (!tOk) return out;
    var tkeys = Object.keys(pt);
    var codes = dc.onlineCodes;
    for (var ci = 0; ci < codes.length; ci++) {
      var other = codes[ci];
      if (other === targetCode) continue;
      judgeOnePair(dc, targetCode, targetSer, pt, tkeys, termT, tAllNames, tRealNames, other, tol, out);
    }
    return out;
  }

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

      // 候选车（被越行、正在等待的那趟）的**全程真终到站**不进候选窗口：
      // 车到终点后不再发车，那段长停不是待避。取的是候选车自己的完整经停，
      // 不是被分析车的，也不是 stopSeries 的末站（那是「走廊末站」）。
      var cterm = trueTerminalName(cor, trains[code], reversed);
      if (cterm === null) {
        notes.push({ code: code, reason: 'no_terminal_data（经停缺终到站，未做终到站过滤）' });
      }

      // 候选停站：目标车不停、且落在 Δ 翻转区间内、停够 3 分
      var pool = [];
      for (k = 0; k < ser.length; k++) {
        i = ser[k][0];
        if (!(i in pt) || pt[i].stop) continue;
        if (deltaFlip !== null && !(deltaFlip[0] < i && i < deltaFlip[1])) continue;
        if (cterm && ser[k][4] === cterm) continue;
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

      // L3-严（B2′ 裁决口径）：0 <= margin < EDGE_TOL 一律待定（含 forced 命中）；
      // margin < 0 仍走原有 near / forced 独立规则。
      var l3weak = (margin >= 0 && margin < CFG.EDGE_TOL);
      var l3b = l3weak ? weak : hits;
      // C-29：forced 只证明区间内发生交换，不证明在**本站**发生。
      // 通过时刻落在窗口外超过 EDGE_TOL → 降为待定，站点标存疑（与 classify 同口径）。
      if (forced && !inside && -margin > CFG.EDGE_TOL) {
        rec.grade = 'C';
        rec.tags = ['edge_outside', 'anchor_uncertain'];
        rec.reason = '区间内唯一长停站，但推算通过时刻在停站窗口外 ' +
          (-margin).toFixed(1) + ' 分，站点存疑';
        weak.push(rec);
      } else if (forced && dwell >= CFG.MIN_DWELL_FOR_WAIT) {
        rec.grade = (dwell >= CFG.STRONG_DWELL && inside && margin >= 3)
          ? 'A' : (dwell >= CFG.STRONG_DWELL ? 'B' : 'C');
        rec.reason = '区间内唯一长停站，由「越行只能发生在车站」强制锁定';
        l3b.push(rec);
      } else if (forced) {
        rec.grade = 'C';
        rec.reason = '区间内唯一长停站但仅 ' + Math.round(dwell) + ' 分，勉强';
        l3b.push(rec);
      } else if (inside && dwell >= CFG.MIN_DWELL_FOR_WAIT) {
        if (dwell >= CFG.STRONG_DWELL && margin >= 3) rec.grade = 'A';
        else if (dwell >= CFG.STRONG_DWELL || margin >= 2) rec.grade = 'B';
        else rec.grade = 'C';
        if (margin < 1) {
          rec.reason = '通过时刻贴窗口边界，余量不足 1 分';
          rec.grade = 'C';
        }
        l3b.push(rec);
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

  // ── 同源通过时刻（P04-IMPLEMENT-L2）──────────────────────────
  // 问题：判「A 踩 B」时，A 视角用 A 的锚点估「B 通过该站」，B 视角用 B 的锚点
  // 估「A 通过该站」——同一个 (车, 站) 有两份估计，差 0–3.58 分，与 EDGE_TOL=3
  // 同量级，足以让记录在确认/待定之间翻转。
  // 解法：每走廊建一张「实测站间时分表」，与目标车无关；两端查同一张表。
  var MEAS_CACHE = {};

  // T[(a,b)] = min over 池内车 (到(b) − 发(a))，a < b。
  // 前向 fwd[i] = T[(i0,i)]、后向 bwd[i] = T[(i,i1)]，两者同构，一张表够用。
  function buildMeas(cor, trains, reversed) {
    var n = cor.stations.length, kms = [], i;
    for (i = 0; i < n; i++) kms.push(cor.stations[i].km);
    var vmax = segSpeedLimit(cor);
    var T = {};
    function ok(ka, kb, t) {
      if (ka === null || ka === undefined || kb === null || kb === undefined || t <= 0) return true;
      return (kb - ka) / (t / 60) <= vmax;
    }
    for (var code in trains) {
      if (!trains.hasOwnProperty(code)) continue;
      var rows = trains[code];
      if (!rows || rows.length < 2) continue;
      // 方向基准必须与调用方一致。cor 可能已被 normalize 按目标车翻转，
      // 此时 rows 的行索引仍是**原走廊**索引，必须用 stopSeries(cor, rows, reversed)
      // 换算回翻转后的索引空间。传 false 会让索引与站名错位，并且统计到与
      // 目标车**相反**方向的车。Python 的 build_meas 走 stop_series 按站名查表，
      // 天然只留与目标车同向的车，两端必须对齐。
      // 实测（P04-IMPLEMENT-L2-FIX）：传 false 时 G550@蚌埠南 的同源通过时刻
      // 是 562 分、margin −9；传 true 是 574 分、margin +3（Python 同为 574/+3）。
      var ser = stopSeries(cor, rows, !!reversed, false);
      if (ser.length < 2) continue;
      var pos = {};
      for (i = 0; i < ser.length; i++) pos[ser[i][0]] = ser[i];
      var ks = [];
      for (var kk in pos) if (pos.hasOwnProperty(kk)) ks.push(+kk);
      ks.sort(function (a, b) { return a - b; });
      for (var ai = 0; ai < ks.length; ai++) {
        var a = ks[ai], da = pos[a][2];
        for (var bi = ai + 1; bi < ks.length; bi++) {
          var b = ks[bi], t = pos[b][1] - da;
          if (t > 0 && ok(kms[a], kms[b], t)) {
            var key = a + ',' + b;
            if (!(key in T) || t < T[key]) T[key] = t;
          }
        }
      }
    }
    return T;
  }

  function measPoints(ser, T) {
    var out = {}, k;
    for (k = 0; k < ser.length - 1; k++) {
      var i0 = ser[k][0], i1 = ser[k + 1][0];
      if (i1 - i0 < 2) continue;
      var pts = {};
      for (var i = i0 + 1; i < i1; i++) {
        var f = T[i0 + ',' + i];
        var b = T[i + ',' + i1];
        // 必须显式归一成 null：passTimes 里判的是 `f !== null`，
        // 直接把 undefined 塞进去会被当成有效值，算出 NaN。
        if (f !== undefined || b !== undefined) {
          pts[i] = [f === undefined ? null : f, b === undefined ? null : b];
        }
      }
      var any = false;
      for (var q in pts) if (pts.hasOwnProperty(q)) { any = true; break; }
      if (any) out[i0 + ',' + i1] = pts;
    }
    return out;
  }

  function measTable(cor, trains, reversed) {
    // 缓存键必须带方向：同一个走廊 key 有正反两种站序、两张不同的表。
    // 首站名已能区分多数情况，仍显式带上方向标记，避免「首站名相同、
    // 方向基准不同」时共用一张错表。
    var k = (cor.key || cor._key || '') + '|' +
      (cor.stations.length ? cor.stations[0].name : '') + '|' + (reversed ? 'R' : 'F');
    if (MEAS_CACHE[k]) return MEAS_CACHE[k];
    var t = buildMeas(cor, trains, reversed);
    MEAS_CACHE[k] = t;
    return t;
  }

  // 该车**作为目标车**时的通过时刻：S4（B2′ 裁决口径）。
  // B 端不再借目标车的剖面、也不再用全池实测表，而是复用「该车作为目标车
  // 时」的那一份 pt —— 剖面取 profByKind[该车档]，锚点取同档子池。
  // A 端原有通过时刻（analyze 里按目标车算的那份 pt）不受本函数影响。
  // 缓存键隔离 走廊 / 方向 / 数据日期 / 车次：S4PT_DAY 由 analyze() 按
  // data.builtAt 设定，页面单次会话数据版本不变，数据包更新后键自然失效。
  // C-40（corridorCeiling）已于 2026-11-29 Step 2 随 med_ex12_c 整体退役。
  var S4PT_CACHE = {};
  var S4PT_DAY = '';
  function sameSourcePt(corMeta, corGeo, trains, code, reversed, ser) {
    var ck = (corMeta.key || '') + '|' + (reversed ? 'R' : 'F') + '|' +
      S4PT_DAY + '|' + code;
    if (S4PT_CACHE.hasOwnProperty(ck)) return S4PT_CACHE[ck];
    ser = ser || stopSeries(corGeo, trains[code], reversed);
    if (!ser || ser.length < 2) { S4PT_CACHE[ck] = null; return null; }
    var gk = pickGroup(corMeta, corGeo, ser);
    var pset = (corMeta.profByKind && (corMeta.profByKind[gk] || corMeta.profByKind['*'])) || {};
    var p2 = reversed ? pset.rev : pset.fwd;
    if (!p2) { S4PT_CACHE[ck] = null; return null; }
    var bidx = bypassedIndices(corGeo, trains[code], reversed);
    var medTbl = medTableFor(corMeta, reversed);
    var v = passTimes(corGeo, ser, p2, medTbl, virtualIndices(corGeo, trains[code], reversed), bidx);
    S4PT_CACHE[ck] = v;
    return v;
  }

  // ── 谁踩了我：本车长停期间，别的车从它眼前通过 ──────────────
  // judge() 回答「我踩了谁」。慢车（普速、被待避的车）永远是「被踩」那一方，
  // 那个方向恒为 0，报告就只剩一片踩空。这个函数补反方向。
  // 判据与 judge 的嵌套不等式同源，只是角色对调。
  // 方向不用单独判：stopSeries 遇到站序回退就截断，对向车自然只剩不到 2 站。
  function judgeOvertaken(cor, targetCode, targetSer, prof, points, trains, tol, reversed, corMeta) {
    tol = (tol === undefined || tol === null) ? CFG.EDGE_TOL : tol;
    var waits = [], i;
    // 判定范围 = 走廊内全部有长停的站，**只排除该车全程真终到站**（P03-FIX）。
    // 沿革：P03 之前这里写的是 `i < targetSer.length - 1`，跳掉的是**走廊末站**，
    // 于是 T56@北京丰台（车还要继续去天津）这 9 条真记录被误删；
    // P03 把跳站去掉（口径按「车还会不会继续开」判），P03-FIX 补上真正的终到站过滤——
    // 只有「车站 == 该车完整经停的最后一站」才排除，走廊末站但车继续开的窗口保留。
    // 始发站本来就在范围内：若没有到达时刻，dwell 恒为 0 会自然排除；
    // 有到达时刻的则是跨线车刚转入本走廊，那几分钟是实打实的停留，不能丢。
    // 判定必须放在判定层——只在前端过滤的话，从车次看「我被踩了」、
    // 从车站看却没有，两个视角会打架。
    // 终到站口径（P03-FIX）：目标车的**全程真终到站**不进 waits——
    // 车到终点后不再发车，那段长停不是待避窗口，谁从眼前通过都不算越行。
    // 用目标车的完整经停（trains[targetCode]，含走廊外站），
    // **不是** targetSer 的末站（那是「走廊末站」，T56 北京丰台 就是被它误判的）。
    var tterm = trueTerminalName(cor, trains[targetCode], reversed);
    for (i = 0; i < targetSer.length; i++) {
      if (tterm && targetSer[i][4] === tterm) continue;
      if (targetSer[i][3] >= CFG.MIN_DWELL_FOR_WAIT) waits.push(targetSer[i]);
    }
    if (!waits.length) return { hits: [], weak: [], noTerminalData: tterm === null };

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

      // 同源（S4，B2′）：求「对方车 other」的时刻，复用它**作为目标车时**
      // 的那份 pt（A 端同款 anchor_points + 本车剖面），不再借目标车的
      // points/prof。取不到时回退旧路径。corMeta 是原走廊（带 profByKind），
      // cor 是方向归一后的几何（可能被镜像），两者不能混用。
      var pt = sameSourcePt(corMeta || cor, cor, trains, other, reversed, ser);
      if (!pt) pt = passTimes(cor, ser, prof, points);
      var first = trains[other][0], lastRow = trains[other][trains[other].length - 1];
      // 同 fullEnds 的理由：原来 stationName 收到的是整行 [idx, arr, dep]，
      // 拿数组当索引比大小恒为 false，一路落到 ext 分支取回 undefined，
      // 起讫被写成「?→?」。这里统一走 fullEnds（按原走廊查名）。
      var route = fullEnds(corMeta || cor, trains[other]) ||
                  (stationName(cor, first[0]) + '→' + stationName(cor, lastRow[0]));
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
    return { hits: hits, weak: weak, noTerminalData: tterm === null };
  }

  // ── 速度分档：F/M/S（按实测 pace，不读车次首字母；2026-11-06 裁决 A）──
  // codeGroup 由 build_site.py 按 train_pace 生成并打包，Python 与 JS 查同一份表（V6 对拍）。
  // 原实现按首字母分 H/Z/T/K/P，字头重定义后会确定性失效。
  function kindOf(cor, code) {
    var m = cor && cor.codeGroup;
    return (m && m[code]) || 'M';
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
      var g = kindOf(cor, c);
      // PW = 全池宽档（与 chaiche.kind_buckets 的 wide=dict(pool) 同源）
      if (group === 'PW' ? true : (g === group)) out[c] = cor.trains[c];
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

  // 这趟车一共涉及哪几条走廊（含已加载的）。
  // 载入提示要用它判断「是不是跨线车」——只看 neededPools 会漏掉
  // 「另一条线刚好已经载过」的情况，于是把一条支线写成整趟车的归属。
  function corridorKeysFor(code, data) {
    return ((codeIndex(data) || {})[code] || []).slice();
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
      if (raw[i][3]) continue;             // 虚拟衔接点不计入真实停站覆盖度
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

  // ── C2-B-GEO / C2-B-GEO-STRONG 径路证据过滤（与 chaiche.py route_excluded 同构）──
  // 证据由 tools/build_route_evidence.py 离线生成，前端只查表不做几何计算。
  // 分层规则与 Python 端一致：数据日必须匹配；excl_strong 覆盖全等级（A/B/C/forced），
  // excl 仅作用于 grade=C 且非 forced；缺证据时一律不过滤（宁漏不错）。
  function routePairs(corKey, day, field) {
    var ev = (typeof window !== 'undefined') ? window.ROUTE_EVIDENCE : null;
    if (!ev || !ev.meta) return null;
    if (!day || ev.meta.data_day !== day) return null;
    var bucket = ev[field || 'excl'];
    return (bucket && bucket[corKey]) || null;
  }

  function routeHit(byTrain, passer, dweller, station) {
    var pairs = byTrain[passer];
    if (!pairs) return false;
    for (var i = 0; i < pairs.length; i++) {
      if (pairs[i][0] === station && pairs[i][1] === dweller) return true;
    }
    return false;
  }

  // isTaken=true 表示这批记录来自 judgeOvertaken（通过方是记录里的 code）
  function routeFilter(corKey, day, owner, list, isTaken) {
    var byTrainC = routePairs(corKey, day, 'excl');
    var byTrainS = routePairs(corKey, day, 'excl_strong');
    if ((!byTrainC && !byTrainS) || !list || !list.length) return list;
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var r = list[i];
      var passer = isTaken ? r.code : owner;
      var dweller = isTaken ? owner : r.code;
      if (byTrainS && routeHit(byTrainS, passer, dweller, r.station)) continue;
      if (byTrainC && r.grade === 'C' && !r.forced) {
        if (routeHit(byTrainC, passer, dweller, r.station)) continue;
      }
      out.push(r);
    }
    return out;
  }

  // forceKey：拼接时要求「就按这条走廊算」。不指定时按经停最多的走廊（单条线查询）。
  function analyze(code, data, forceKey) {
    lineIndex(data);
    code = String(code || '').trim().toUpperCase().replace(/\s+/g, '');
    if (!code) return { ok: false, reason: 'empty' };
    if (!data || !data.corridors) return { ok: false, reason: 'nodata' };
    // S4 缓存键的日期锚：数据包自身的版本日期（rail.js 头部「图定快照」日）。
    S4PT_DAY = data.builtAt || '';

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

    // Step 2（prof_als_c + med_ex12_c）：直接取全在线池 ALS 剖面与离线稀疏纯运比表，O(1) 查表。
    var gk = pickGroup(cor, c, targetSer);
    var pset = (cor.profByKind && (cor.profByKind[gk] || cor.profByKind['*'])) || {};
    var prof = nm.reversed ? pset.rev : pset.fwd;
    var bidx = bypassedIndices(c, raw, nm.reversed);
    var vidx = virtualIndices(c, raw, nm.reversed);
    var medTbl = medTableFor(cor, nm.reversed);
    var pt = passTimes(c, targetSer, prof, medTbl, vidx, bidx);
    var anchoredSegs = 0;
    for (var _ak = 0; _ak < targetSer.length - 1; _ak++) {
      var _ai0 = targetSer[_ak][0], _ai1 = targetSer[_ak + 1][0];
      for (var _am = _ai0 + 1; _am < _ai1; _am++) {
        if (pt[_am] && pt[_am].medHit) { anchoredSegs++; break; }
      }
    }
    var resid = (prof && prof.residMed) || 0;
    // C-6：容差是**走廊级**常量（全池 P90，clamp 1–9），由 build_site 写入数据包。
    // 不能按目标车的速度档现算——同一对车从两侧看档位不同，tol 就不同，
    // 同一事件会一端记一端不记（jinghu 实测 206/78 条）。
    var _ctol = (cor.tol !== undefined && cor.tol !== null) ? cor.tol : c.tol;
    var tol = (_ctol === undefined || _ctol === null) ? CFG.EDGE_TOL : _ctol;
    var pr = judgePair(c, code, targetSer, pt, cor.trains, tol, nm.reversed, cor);
    var jr = { hits: pr.hits, weak: pr.weak, notes: pr.notes };
    var tk = { hits: pr.taken, weak: pr.takenWeak };

    // C2-B-GEO：剔除「整趟车不经过该站」的插值虚构事件（站级，仅 C 且非 forced）
    jr.hits = routeFilter(cor.key, data.builtAt, code, jr.hits, false);
    jr.weak = routeFilter(cor.key, data.builtAt, code, jr.weak, false);
    tk.hits = routeFilter(cor.key, data.builtAt, code, tk.hits, true);
    tk.weak = routeFilter(cor.key, data.builtAt, code, tk.weak, true);

    // 枢纽联络段（hub_link）：验收口径写明「只给站归属、不产生任何越行结论」
    // （verify_corridor.py:81-85 的 PASS（覆盖型））。判定层此前零引用，
    // 这 8 条 2–4 站短联络线照样出事件（实测 19 条结论），与验收结论自相矛盾。
    // 在这里清零四容器：后面 hitIdx / carSet / nPend / stats 全都由这四个派生，
    // 一并归零就自动一致；站表、池、剖面保持原样，站归属照常可用。
    var hubLink = !!c.hubLink;
    if (hubLink) {
      jr = { hits: [], weak: [], notes: [] };
      tk = { hits: [], weak: [] };
    }

    // 逐站出表：从始发到终到之间「每一个走廊站」都要列，踩空的也不许缺
    var lo = targetSer[0][0], hi = targetSer[targetSer.length - 1][0];
    var tgtMap = {};
    targetSer.forEach(function (s) { tgtMap[s[0]] = s; });
    var hitIdx = {}, weakIdx = {};
    jr.hits.forEach(function (h) { (hitIdx[h.idx] = hitIdx[h.idx] || []).push(h); });
    jr.weak.forEach(function (h) { (weakIdx[h.idx] = weakIdx[h.idx] || []).push(h); });

    var rows = [];
    for (var i = lo; i <= hi; i++) {
      if (bidx[i]) continue;               // 物理绕行站（不经过）：不出表、不计踩空
      var s = tgtMap[i];
      var isVirt = !!vidx[i];
      var st = c.stations[i];
      rows.push({
        idx: i,
        name: st.name,
        km: st.km,
        isStop: !!s && !isVirt,
        isVirtual: isVirt,
        isStart: i === lo && !isVirt,
        isEnd: i === hi && !isVirt,
        arr: (s && !isVirt) ? s[1] : null,
        dep: (s && !isVirt) ? s[2] : null,
        dwell: (s && !isVirt) ? s[3] : null,
        pass: (i in pt) ? pt[i].arr : null,
        hit: hitIdx[i] || null,
        weak: weakIdx[i] || null
      });
    }

    var nMid = Math.max(0, rows.length - 2);
    var nEmpty = 0, nPend = 0;
    for (i = lo + 1; i < hi; i++) {
      if (bidx[i]) continue;
      if ((tgtMap[i] && !vidx[i]) || hitIdx[i]) continue;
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
      // 该车**全程真终到站**（P03-FIX 口径；与 Python `res['terminal']` 同义）。
      // `to` 只是本走廊末站，两者不同正是「走廊末站但车还继续开」的情形。
      terminal: trueTerminalName(c, raw, nm.reversed),
      noTerminalData: trueTerminalName(c, raw, nm.reversed) === null,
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
      profP90: (c.profP90 === undefined ? null : c.profP90),
      lowConf: !!c.lowConf,
      cutoverException: !!c.cutoverException,
      // 枢纽联络段：本段不出越行结论（见上方清零处）。页面据此说明，不要显示「0 趟」了事。
      hubLink: hubLink,
      sched: (data.sched && data.sched[code]) || null,
      anchored: anchoredSegs,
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
      return (data.corridors[b].trains[code].length - data.corridors[a].trains[code].length) ||
        (a < b ? -1 : a > b ? 1 : 0);
    });
    var cor0 = data.corridors[keys[0]];
    var raw0 = cor0.trains[code];
    var names = itinerary(cor0, code);
    var realMask = raw0.map(function (row) { return !row[3]; });
    var N = names.length;

    // ── 按「边」做 DP，不按「站」 ───────────────────────────
    // 一条边 = 相邻两站。相邻两段本来就可以在衔接站上共用一站：
    // G310 的 南宁东→柳州（柳南客专）和 柳州→桂林（衡柳线）在柳州接上。
    // 原来按站做 DP 时，前一段占掉柳州，后一段只能从桂林起，
    // 于是「柳南客专」整段消失、南宁东被降级成「枢纽衔接站」，
    // 用户看到的就是「这条线我们没收录」。改成按边记，两段各占 1 条边、
    // 共用柳州，两段都在。全量对比：967 趟车覆盖变多（多为 +1 站），0 趟变少。
    var E = Math.max(N - 1, 0);
    var cov = keys.map(function (k) {
      var set = {}, i;
      var sts = data.corridors[k].stations;
      for (i = 0; i < sts.length; i++) set[sts[i].name] = 1;
      var run = new Array(E + 1);
      run[E] = 0;
      for (i = E - 1; i >= 0; i--) {
        run[i] = (set[names[i]] && set[names[i + 1]]) ? run[i + 1] + 1 : 0;
      }
      return { key: k, run: run };
    });

    var best = new Array(E + 1);
    var pick = new Array(E + 1);
    best[E] = 0;
    pick[E] = null;
    for (var i = E - 1; i >= 0; i--) {
      // 默认：这条边当作缺口跳过去
      var bp = best[i + 1], bk = null;
      for (var c = 0; c < cov.length; c++) {
        var L = cov[c].run[i];
        if (L < 1) continue;              // 不足一条边（两站）算缺口
        var v = L + best[i + L];
        if (v > bp || (v === bp && bk && L > bk.L)) { bp = v; bk = { c: c, L: L }; }
      }
      best[i] = bp;
      pick[i] = bk;
    }

    var segs = [], gapStart = -1;
    i = 0;
    while (i < E) {
      var p = pick[i];
      if (p) {
        if (gapStart >= 0) {
          // 缺口覆盖边 gapStart..i-1，即车站 gapStart..i
          segs.push({ type: 'gap', start: gapStart, end: i });
          gapStart = -1;
        }
        // 边 i..i+L-1 → 车站 i..i+L，与上一段共用第 i 站
        segs.push({ type: 'corridor', key: cov[p.c].key, start: i, end: i + p.L });
        i += p.L;
      } else {
        if (gapStart < 0) gapStart = i;
        i++;
      }
    }
    if (gapStart >= 0) segs.push({ type: 'gap', start: gapStart, end: N - 1 });
    // 只有 1 站的行程没有边，按缺口处理，否则整趟车什么段都没有
    if (!segs.length) segs.push({ type: 'gap', start: 0, end: N - 1 });

    // 段与段之间合并相邻缺口；给缺口配「疑似哪条线」及同城枢纽联络标记
    var xfers = (data && data.hubTransfers) || null;
    for (var g = 0; g < segs.length; g++) {
      segs[g].names = names.slice(segs[g].start, segs[g].end + 1);
      segs[g].from = segs[g].names[0];
      segs[g].to = segs[g].names[segs[g].names.length - 1];
      if (segs[g].type === 'gap') {
        guessCorridor(segs[g], data, keys);
        if (xfers && segs[g].names.length === 2) {
          var a0 = segs[g].from, b0 = segs[g].to;
          var xk = (a0 < b0) ? (a0 + '|' + b0) : (b0 + '|' + a0);
          if (xfers.hasOwnProperty(xk)) {
            segs[g].transfer = true;
            segs[g].transferKm = xfers[xk];
          }
        }
      }
    }

    // 「衔接站」：只占 1 站的缺口，且该站已经在某条走廊的站表里。
    // 这不是「缺一条铁路」，而是这趟车在枢纽只停 1 站、两侧邻站又都不属于
    // 同一条走廊，DP 取不出 ≥2 站的段（G2236 的合肥南就是：它在合福高速线
    // 站表第 4 位，但前站芜湖、后站阜阳西都不在合福上）。
    // 归属**不唯一时不单选**——合肥南同时在合福高速线和宁蓉线里，硬选一条
    // 是拟合出来的假精确；列出全部候选，由人判断。
    // 它只补「这个站归哪条线」，不产生任何区间，所以不给越行结论。
    var corOf = {}, ck, ci;
    for (ck in data.corridors) {
      if (!data.corridors.hasOwnProperty(ck)) continue;
      var cst = data.corridors[ck].stations || [];
      for (ci = 0; ci < cst.length; ci++) {
        (corOf[cst[ci].name] = corOf[cst[ci].name] || []).push(ck);
      }
    }
    var hubs = 0;
    for (var hg = 0; hg < segs.length; hg++) {
      var hb = segs[hg];
      if (hb.type !== 'gap' || hb.names.length !== 1) continue;
      var cd = (corOf[hb.from] || []).slice().sort();
      if (!cd.length) continue;
      segs[hg] = { type: 'hub', start: hb.start, end: hb.end,
                   names: hb.names, from: hb.from, to: hb.to, count: 1,
                   cands: cd,
                   candNames: cd.map(function (k3) { return data.corridors[k3].name; }) };
      hubs++;
    }

    // covered = 落在走廊段里的**真实停站**数（不计虚拟衔接点）。相邻段共用衔接站，
    // 按站去重计一次；衔接站（hub）没有区间、不参与任何判定，仍不计入，
    // 单独计在 hubs 里，供报告写「缺口 N 段 + 衔接站 M 个」。
    var seen = {}, covered = 0, totalReal = 0;
    for (var rmi = 0; rmi < realMask.length; rmi++) if (realMask[rmi]) totalReal++;
    for (var sg2 = 0; sg2 < segs.length; sg2++) {
      if (segs[sg2].type !== 'corridor') continue;
      for (var si = segs[sg2].start; si <= segs[sg2].end; si++) {
        if (realMask[si] && !seen[si]) { seen[si] = 1; covered++; }
      }
    }
    return { names: names, realMask: realMask, totalReal: totalReal,
             segs: segs, covered: covered, hubs: hubs };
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
    // 2026-11-24：置信度 / 切换期标记要沿路径汇总。原来 analyzeRoute 只回
    // 段与统计，lowConf / cutoverException / profP90 / notes 全丢在段里，
    // 于是 app.js 的分享卡警示文案与「Δ 翻转折叠区」是永远不执行的死代码。
    var lowConf = false, cutoverExc = false, p90 = null, allNotes = [], warnLines = [];
    var cutoverLines = [];   // 真正在例外名单里的走廊（不含只是低置信的）
    var hubLink = false, hubLines = [];  // 枢纽联络段：走到的段不出越行结论
    for (var i = 0; i < plan.segs.length; i++) {
      var sg = plan.segs[i];
      if (sg.type === 'gap') {
        segs.push({ type: 'gap', from: sg.from, to: sg.to, count: sg.names.length,
                    guess: sg.guess, guessHit: sg.guessHit, guessTotal: sg.guessTotal,
                    transfer: !!sg.transfer, transferKm: sg.transferKm || null });
        continue;
      }
      // 衔接站：有归属、无区间。不跑 analyze（它会落到别的走廊上），
      // 也不计入踩/被踩统计——1 个站算不出间隔。
      if (sg.type === 'hub') {
        segs.push({ type: 'hub', from: sg.from, to: sg.to, count: 1,
                    cands: (sg.cands || []).slice(),
                    candNames: (sg.candNames || []).slice() });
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
      // 但相邻两段**共用衔接站**时（按边切分后的常态，G310 的柳州），前一段
      // 末站就是本段首站，再往前扩一站等于把上一段的最后一段腿重复画一遍，
      // 所以共用时不扩。
      var prevSeg = i > 0 ? plan.segs[i - 1] : null;
      var sharedStart = !!(prevSeg && prevSeg.type === 'corridor' && prevSeg.end === sg.start);
      var fromName = (!sharedStart && sg.start > 0) ? plan.names[sg.start - 1] : sg.from;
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
      if (dep === null) dep = (rows[0].dep != null ? rows[0].dep : rows[0].pass);
      var lastRow = rows[rows.length - 1];
      var lastArr = (lastRow.arr != null ? lastRow.arr : lastRow.pass);
      arr = (lastArr !== null && lastArr !== undefined) ? lastArr : arr;

      // 跨走廊的车，各段时刻取自**各自走廊**的坐标系（每段都从自己首站补零），
      // 拼出来的 arr 常比实际早一天：K1160 广州白云 08:12 → 烟台 12:24，
      // 实为次日，28 小时 12 分，却算成 4 小时 12 分（Z501 这种同走廊跨夜的车
      // 不会错，analyze 内部已经补过天）。段首比上段末早 3 小时以上就当跨夜。
      // 只用于时长，不动行里的时刻——那些时刻各自是对的，只是差一天。
      var segStart = rows[0].arr != null ? rows[0].arr
        : (rows[0].dep != null ? rows[0].dep : rows[0].pass);
      var segEnd = lastRow.arr != null ? lastRow.arr
        : (lastRow.dep != null ? lastRow.dep : lastRow.pass);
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
      // 置信度与切换期标记按「真正成段」的走廊汇总（任一段命中即整页提示）。
      // 必须放在所有降级判定之后：这段若被降成缺口，它的剖面就与该车无关了，
      // 提前累计会把「本段没算成」的走廊算进警示（G8133 京哈段实测多报 1.1 分）。
      if (r.cutoverException) {
        cutoverExc = true;
        if (!cutoverLines.some(function (x) { return x.key === r.corridor.key; })) {
          cutoverLines.push({ key: r.corridor.key, name: r.corridor.name });
        }
      }
      if (r.lowConf) {
        lowConf = true;
        if (!warnLines.some(function (x) { return x.key === r.corridor.key; })) {
          warnLines.push({ key: r.corridor.key, name: r.corridor.name, profP90: r.profP90 });
        }
      }
      if (r.hubLink) {
        hubLink = true;
        if (!hubLines.some(function (x) { return x.key === r.corridor.key; })) {
          hubLines.push({ key: r.corridor.key, name: r.corridor.name });
        }
      }
      if (r.profP90 !== null && r.profP90 !== undefined
          && (p90 === null || r.profP90 > p90)) p90 = r.profP90;
      if (r.notes && r.notes.length) {
        r.notes.forEach(function (n) { allNotes.push(n); });
      }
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
    var totalStops = plan.totalReal || plan.names.length;
    // 缺口也要能说出「缺的是哪条线」。用全程站名序列把每段的站名切出来，
    // 走和单走廊同一个投票（guessGapLine）。
    var gaps = segs.filter(function (sg) { return sg.type === 'gap'; })
      .map(function (sg) {
        var a = plan.names.indexOf(sg.from);
        var b = plan.names.lastIndexOf(sg.to);
        var sub = (a >= 0 && b >= a) ? plan.names.slice(a, b + 1) : [sg.from, sg.to];
        var o = { from: sg.from, to: sg.to, count: sg.count,
                  guess: sg.guess, guessHit: sg.guessHit, guessTotal: sg.guessTotal,
                  transfer: !!sg.transfer, transferKm: sg.transferKm || null };
        if (!o.guess && !o.transfer) {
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
      // 警示链路：名字与语义和 analyze() 完全一致，app.js 直接读这几个字段。
      // profP90 取沿途最差的一条（多段时只看某段会低估风险）。
      lowConf: lowConf,
      cutoverException: cutoverExc,
      profP90: p90,
      lowConfLines: warnLines,
      cutoverLines: cutoverLines,
      hubLink: hubLink,
      hubLinkLines: hubLines,
      sched: (data.sched && data.sched[code]) || null,
      notes: allNotes,
      builtAt: data.builtAt,
      hhmm: hhmm
    };
  }

  // ── 切换期例外走廊：展示层把「确认」降为「待定」（C-12 / RUNBOOK §6.1-2）──
  // 「这些走廊的相关事件按 C-12 待定处理：不进确认、不进榜单」是展示层要求，
  // 所以只降级**渲染用的结果**，engine.analyze / analyzeRoute 的判定输出不动。
  // 与 build_rank.js 的做法同源（那边直接清空 hits/taken），因此 V6 对拍、
  // 41 趟归档对账、基线数字都不受影响。
  //
  // 为什么必须在展示层做：确认与否是「怎么呈现」的问题，改判定会让 6 条走廊
  // 的事件从统计里整块消失，与 build_rank 各自维护的口径立刻分叉。
  function demoteCutover(r) {
    if (!r || !r.ok || !r.cutoverException) return r;
    var out = {}, k;
    for (k in r) if (r.hasOwnProperty(k)) out[k] = r[k];

    function demoteRes(res) {
      var o = {}, kk;
      for (kk in res) if (res.hasOwnProperty(kk)) o[kk] = res[kk];
      o.hits = [];
      o.weak = (res.hits || []).concat(res.weak || []);
      o.taken = [];
      o.takenWeak = (res.taken || []).concat(res.takenWeak || []);
      return o;
    }

    var segs = (r.segments || []).map(function (sg) {
      // 只有「这条例外走廊」的段降级；同一趟车在别的走廊上的确认项照旧
      if (sg.type !== 'corridor' || !sg.r || !sg.r.cutoverException) return sg;
      var n = {}, kk;
      for (kk in sg) if (sg.hasOwnProperty(kk)) n[kk] = sg[kk];
      n.r = demoteRes(sg.r);
      n.demoted = true;
      n.rows = (sg.rows || []).map(function (row) {
        if (!row.hit) return row;
        var w = {}, k3;
        for (k3 in row) if (row.hasOwnProperty(k3)) w[k3] = row[k3];
        w.weak = (row.hit || []).concat(row.weak || []);
        w.hit = null;
        return w;
      });
      return n;
    });
    out.segments = segs;

    // 统计按降级后的四容器重算（口径与 analyzeRoute 一致）
    var hitT = {}, hitS = {}, takenT = {}, takenS = {}, pendS = {}, stations = 0;
    segs.forEach(function (sg) {
      if (sg.type !== 'corridor' || !sg.r) return;
      stations += (sg.rows || []).length;
      (sg.r.hits || []).forEach(function (h) { hitT[h.code] = 1; hitS[h.station] = 1; });
      (sg.r.weak || []).forEach(function (h) { if (h.station) pendS[h.station] = 1; });
      (sg.r.taken || []).forEach(function (h) { takenT[h.code] = 1; takenS[h.station] = 1; });
      (sg.r.takenWeak || []).forEach(function (h) { takenT[h.code] = 1; takenS[h.station] = 1; });
    });
    out.stats = {
      hitTrains: Object.keys(hitT).length,
      hitStations: Object.keys(hitS).length,
      takenTrains: Object.keys(takenT).length,
      takenStations: Object.keys(takenS).length,
      pendStations: Object.keys(pendS).length,
      // 踩空数不变：降级只把 hit 挪成 weak，两者都不算空
      emptyStations: r.stats ? r.stats.emptyStations : 0,
      stations: r.stats ? r.stats.stations : stations,
      demoted: true
    };
    return out;
  }

  function hasCode(code, data) {
    var idx = codeIndex(data) || {};
    return !!(idx[code] && idx[code].length);
  }

  // ── 站名 → 走廊候选 / 默认走廊（唯一真源）──────────────
  // 同一个站名可能落在好几条走廊里（西安北 3 条、株洲 3 条）。
  // allKeys 是「这个站属于哪些线」，forceKey 只是「这次分析哪一条」，
  // 两件事必须分开——否则界面上就没有别的线可以切了。
  //
  // 2026-11-24：默认走廊的判定必须只在这里做一次。app.js 原来自己取
  // `keys[0]` 再当 forceKey 传进 analyzeStation，而 keys[0] 往往是字母序靠前
  // 的补充走廊（hebu_direct），把下面的「跳过 supplement」彻底架空——
  // 合肥南/蚌埠南/合肥西/水家湖/淮南东/蜀山东 6 站的默认视图被劫持。
  function stationKeys(name, data) {
    var out = [];
    if (!data || !data.corridors) return out;
    for (var k in data.corridors) {
      if (!data.corridors.hasOwnProperty(k)) continue;
      var sts = data.corridors[k].stations || [];
      for (var s = 0; s < sts.length; s++) {
        if (sts[s].name === name) { out.push(k); break; }
      }
    }
    return out;
  }

  // 默认线路：**跳过补充走廊**。补充走廊（合蚌直通这种）是为跨线盲区拼的，
  // 站少车少；让它当默认会把合肥南从 200 趟缩到 65 趟、蚌埠南从 188 缩到 56。
  // 切线的能力不受影响——候选原样下发，界面上照样能切过去。
  //
  // 2026-11-24：真正的默认值由 build_site 按「该站经停趟数最多」算好，
  // 随 rail.js 的 stationDefault 下发。运行时不再靠插入顺序猜——那个顺序
  // 一变（或新增一条走廊），默认线路就跟着漂，蚌埠南会被压到 5 站的支线上。
  function defaultStationKey(name, data) {
    var all = stationKeys(name, data);
    if (!all.length) return null;
    var pre = data.stationDefault && data.stationDefault[name];
    if (pre && all.indexOf(pre) >= 0) return pre;
    // 兜底：老数据文件没有 stationDefault 时，沿用「第一条非补充走廊」。
    for (var i = 0; i < all.length; i++) {
      if (!data.corridors[all[i]].supplement) return all[i];
    }
    return all[0];
  }

  // ── 车站视角：这个站今天谁在让谁（Step 2 S2-4 极速架构重构）──────────
  // 复用 COR_DIR_CACHE（预缓存方向表 + O(1) 通过时刻 + 站级索引 bySta）与 judgeOnePair：
  //   1. 短停（<5 分）与真终到车次仅生成 timetable 行，不跑任何越行判定（省 70% 车次）；
  //   2. 仅对停靠本站且非真终到、dwell >= 5 分的待避车次，在同向 bySta[myIdx] 中按
  //      ±(FORCED_TOL + 1) 分模日时间窗 + C-25 粗筛，再对少量候选对调 judgeOnePair +
  //      routeFilter，确保返回结构（含 C-10 跨站锚点去重）与逐趟 analyze() 100% 语义等价，
  //      南京南/徐州东/石家庄/郑州东等大站查询压至 < 20 ms。
  function analyzeStation(name, data, forceKey) {
    name = String(name == null ? '' : name).trim();
    if (!name) return { ok: false, reason: 'empty' };
    if (!data || !data.corridors) return { ok: false, reason: 'nodata' };
    lineIndex(data);
    S4PT_DAY = data.builtAt || '';

    var allKeys = stationKeys(name, data);
    if (!allKeys.length) return { ok: false, reason: 'nostation', name: name };

    var firstKey = defaultStationKey(name, data) || allKeys[0];
    var key = (forceKey && allKeys.indexOf(forceKey) >= 0) ? forceKey : firstKey;
    var cor = data.corridors[key];
    if (!cor.trains) return { ok: false, reason: 'nopool', name: name, key: key, corridors: allKeys };

    var corN = cor.stations.length;
    var at = -1, i;
    for (i = 0; i < corN; i++) {
      if (cor.stations[i].name === name) { at = i; break; }
    }
    if (at < 0) return { ok: false, reason: 'nostation', name: name };

    var cand = [];
    for (var code in cor.trains) {
      if (!cor.trains.hasOwnProperty(code)) continue;
      var raw = cor.trains[code];
      for (i = 0; i < raw.length; i++) {
        if (raw[i][0] === at && !raw[i][3]) { cand.push(code); break; }
      }
    }

    var tol = (cor.tol !== undefined && cor.tol !== null) ? cor.tol : CFG.EDGE_TOL;
    var hubLink = !!cor.hubLink;
    var dcF = null, dcR = null;
    var timetable = [], crossings = [];
    var longCount = 0;

    for (var ci = 0; ci < cand.length; ci++) {
      var cd = cand[ci];
      var rawCd = cor.trains[cd];
      var rev = isReversedRows(cor, rawCd);
      var dc = rev ? (dcR || (dcR = getDirCache(cor, null, true)))
                   : (dcF || (dcF = getDirCache(cor, null, false)));
      var ent = dc.entries[cd];
      if (!ent) continue;

      var myIdx = rev ? (corN - 1 - at) : at;
      var ser = ent.ser;
      var lo = ser[0][0], hi = ser[ser.length - 1][0];
      if (myIdx < lo || myIdx > hi || ent.bidx[myIdx]) continue;

      var sRow = null, si;
      for (si = 0; si < ser.length; si++) {
        if (ser[si][0] === myIdx) { sRow = ser[si]; break; }
      }
      var isVirt = !!ent.vidx[myIdx];
      var myArr = (sRow && !isVirt) ? sRow[1] : null;
      var myDep = (sRow && !isVirt) ? sRow[2] : null;
      var myDwell = (sRow && !isVirt) ? sRow[3] : null;
      var isStart = (myIdx === lo && !isVirt);
      var isEnd = (myIdx === hi && !isVirt);

      timetable.push({
        code: cd, arr: myArr, dep: myDep,
        dwell: myDwell, isStart: isStart, isEnd: isEnd
      });

      if (ent.term && name === ent.term) continue;
      if (myDwell == null || myDwell < CFG.MIN_DWELL_FOR_WAIT) continue;
      longCount++;

      if (hubLink || !ent.paceOk || !ent.pt || !ent.pt[myIdx]) continue;

      var wa = myArr, wd = myDep, midW = 0.5 * (wa + wd);
      var coarseReach = CFG.FORCED_TOL + 1;
      var staList = dc.bySta[myIdx];
      var pairOut = { hits: [], weak: [], taken: [], takenWeak: [], notes: [] };

      for (var oi = 0; oi < staList.length; oi++) {
        var o = staList[oi];
        if (o.code === cd) continue;
        if (o.term === name) continue;
        if (o.dwell >= CFG.MIN_DWELL_FOR_WAIT) continue;
        var sh = Math.round((midW - 0.5 * (o.arr + o.dep)) / 1440) * 1440;
        if ((o.dep + sh) < (wa - coarseReach) || (o.arr + sh) > (wd + coarseReach)) continue;
        judgeOnePair(dc, cd, ser, ent.pt, ent.ptKeys, ent.term, ent.allNames, ent.realNames, o.code, tol, pairOut);
      }

      var tkHits = routeFilter(cor.key, data.builtAt, cd, pairOut.taken, true);
      var tkWeak = routeFilter(cor.key, data.builtAt, cd, pairOut.takenWeak, true);
      var others = [], ti;
      var tk = tkHits.concat(tkWeak);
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
        code: cd, arr: myArr, dep: myDep, dwell: myDwell,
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
      hubLink: hubLink,
      builtAt: data.builtAt,
      hhmm: hhmm
    };
  }

  var api = { analyze: analyze, analyzeRoute: analyzeRoute, planRoute: planRoute,
              analyzeStation: analyzeStation,
              demoteCutover: demoteCutover,
              stationKeys: stationKeys, defaultStationKey: defaultStationKey,
              findTrain: findTrain, neededPools: neededPools,
              corridorKeysFor: corridorKeysFor,
              hasCode: hasCode,
              knownCodes: function (data) { return Object.keys(codeIndex(data) || {}); },
              CFG: CFG, hhmm: hhmm,
              _stopSeries: stopSeries, _anchorPoints: anchorPoints,
              _kindTrains: kindTrains, _pickGroup: pickGroup, _passTimes: passTimes };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.RailEngine = api;
})(typeof self !== 'undefined' ? self : this);
