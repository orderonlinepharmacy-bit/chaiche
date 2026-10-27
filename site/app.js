/* 界面层：只负责把引擎算出来的结构画成表。 */
(function () {
  'use strict';

  var DATA = window.RAIL_DATA;
  var E = window.RailEngine;

  var $q = document.getElementById('q');
  var $out = document.getElementById('out');
  var $form = document.getElementById('search');
  var $ex = document.getElementById('examples');
  var $meta = document.getElementById('meta');
  var $foot = document.getElementById('foot-note');

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;')
      .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // ── 行车方向 ──────────────────────────────────
  // 铁路按车次号定方向：奇数下行（背离北京），偶数上行（开往北京）。
  // 别拿剖面里的 reversed 代替——那只是「逆着站表顺序」，两条不是一回事：
  // 各线站表里程起算端不同，只停 2 站的跨线车也容易把方向判反（实测 18% 不一致）。
  function dirName(code) {
    var m = /(\d+)\s*$/.exec(String(code == null ? '' : code));
    if (!m) return '';
    return (+m[1]) % 2 === 1 ? '下行' : '上行';
  }

  function dirSuffix(r) {
    var d = r && dirName(r.code);
    return d ? ' ' + d : '';
  }

  // ── 顶栏与页脚：把数据规模和数据时点说清楚 ──────────
  // 这里有两个互不相同的日期，必须分开讲：
  //   builtAt  = 车次时刻快照（12306 图定），决定「踩了谁」
  //   lines    = 线路站表与里程（chinese-railway-gtfs），决定「有哪些站」
  function shortDate(s) {
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
    return m ? (+m[2]) + '/' + (+m[3]) : (s || '');
  }

  function initMeta() {
    if (!DATA || !DATA.corridors) return;
    var keys = Object.keys(DATA.corridors);

    var L = DATA.lines || null;
    // 两行讲两件事：收了多少条线、数据是哪天的。线路名进下面的横滚条，
    // 不在这里挤成三行小字。
    var rows = ['<b>' + keys.length + '</b> 条线路 · 图定 ' + esc(DATA.builtAt)];
    if (L && L.date) {
      rows.push('站表 ' + esc(shortDate(L.date)) +
        (L.stops ? ' · ' + esc((L.stops || 0).toLocaleString()) + ' 站次' : ''));
    }
    $meta.innerHTML = rows.join('<br>');
    if (L && L.count) {
      $meta.title = '线路站表共 ' + L.count + ' 条线、' +
        (L.stops || 0).toLocaleString() + ' 个站次';
    }

    var src = '车次时刻取自 12306 图定快照 <b>' + esc(DATA.builtAt) + '</b>';
    if (L && L.tag) {
      src += '；线路站表与里程取自 chinese-railway-gtfs <b>' + esc(L.tag) + '</b>';
      if (L.date) src += '（' + esc(L.date) + ' 发布';
      if (L.count) src += '，' + esc(L.count) + ' 条线路 / ' +
        esc((L.stops || 0).toLocaleString()) + ' 个站次';
      src += L.date ? '）' : '';
    }
    $foot.innerHTML = '数据：' + src + '。全部离线打包，不联网也能查。' +
      '判定方法为 Δ翻转 · 长停站签名 · 嵌套不等式三重校验，' +
      '通过时刻由实测锚点推算，存在分钟级误差。调图后需重新抓取。';
  }

  // ── 快捷示例：挑真的踩得多的，点开就有内容 ──────────
  // 末尾固定挂一个站名——不然没人知道搜索框也认中文站名。
  function initExamples() {
    var picks = ['G12', 'G10', 'G8'];
    var btn = function (c) {
      return '<button type="button" data-code="' + esc(c) + '">' + esc(c) + '</button>';
    };
    var seen = [];
    picks.forEach(function (c) {
      if (seen.length >= 3) return;
      if (!E.hasCode(c, DATA)) return;
      seen.push(c);
    });
    var html = seen.map(btn);
    if (findStationKeys('徐州东').length) html.push(btn('徐州东'));

    // 待避榜是第三个视角，之前只能靠「输入排行这两个字」进来，等于没有入口。
    // 放在示例行右端：不占页头，但每次查完都在视线里。
    var rank = window.RAIL_RANK
      ? '<a class="ex-rank" href="#' + encodeURIComponent('排行') +
        '">看全网待避榜 →</a>'
      : '';
    if (!html.length && !rank) return;
    $ex.innerHTML = (html.length ? '试试 ' + html.join('') : '') + rank;
    $ex.addEventListener('click', function (e) {
      var b = e.target.closest('button[data-code]');
      if (!b) return;
      $q.value = b.dataset.code;
      run(b.dataset.code);
    });
  }

  // ── 线路条：走廊名横排一行，滑得动，点得开 ────────────
  // 页头原先直接把 32 个名字用 · 串成三行小字，既挤又没有用。
  // 现在改成一条横滚的站牌：右端渐隐表示后面还有，点开能看到
  // 这条线收的车次——「这条线上有什么车可查」才是用户真正缺的。
  function shortName(n) {
    return String(n || '')
      .replace(/高速线/g, '高速')
      .replace(/客专线/g, '客专')
      .replace(/城际线/g, '城际')
      .replace(/高铁|铁路/g, '')
      .replace(/线(?=（|$)/g, '');
  }

  function initLines() {
    if (!DATA || !DATA.corridors) return;
    var keys = Object.keys(DATA.corridors);
    if (keys.length < 2) return;
    var host = document.getElementById('lines');
    if (!host) return;

    var strip = document.createElement('div');
    strip.className = 'lines-strip';
    strip.setAttribute('role', 'group');
    strip.setAttribute('aria-label', '已收录的线路，点击可看这条线上的车次');

    keys.forEach(function (k) {
      var c = DATA.corridors[k];
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'line-chip';
      b.dataset.key = k;
      b.textContent = shortName(c.name);
      b.setAttribute('aria-expanded', 'false');
      // 普速线和大站快铁混在同一条带子里，用颜色分开：
      // 这是全站最要紧的一个概念差别，不该藏在 title 里。
      if (/普速/.test(c.name) || c.vmax === 200) b.classList.add('is-pu');
      b.title = c.name + '（' + c.stations.length + ' 站，' +
        (c.vmax === 200 || /普速/.test(c.name) ? '普速' : '高速') + '）';
      strip.appendChild(b);
    });

    var drawer = document.createElement('div');
    drawer.className = 'lines-drawer';
    drawer.hidden = true;
    drawer.innerHTML =
      '<div class="ld-head">' +
        '<select class="ld-pick" aria-label="选择线路"></select>' +
        '<span class="ld-note"></span>' +
        '<button type="button" class="ld-close" aria-label="收起">×</button>' +
      '</div>' +
      '<div class="ld-filter" hidden>' +
        '<input class="ld-q" type="search" spellcheck="false" autocomplete="off" ' +
          'placeholder="筛车次，如 G1 · D · 7001">' +
      '</div>' +
      '<div class="ld-codes"></div>';

    var pick = drawer.querySelector('.ld-pick');
    pick.innerHTML = keys.map(function (k) {
      return '<option value="' + esc(k) + '">' +
        esc(DATA.corridors[k].name) + '</option>';
    }).join('');

    var $ldq = drawer.querySelector('.ld-q');
    var $ldf = drawer.querySelector('.ld-filter');
    var $ldc = drawer.querySelector('.ld-codes');
    var $ldn = drawer.querySelector('.ld-note');

    // 鼠标滚轮横滚不了，所以条尾常驻一个「全部」出口；
    // 打开后是同一个抽屉，里面用原生下拉换线。
    var allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = 'lines-all';
    allBtn.innerHTML = '全部 <span>' + keys.length + '</span>' +
      '<svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true">' +
      '<path d="M8.6 5.3 7.2 6.7 12.5 12l-5.3 5.3 1.4 1.4L15.3 12z" fill="currentColor"/></svg>';

    var row = document.createElement('div');
    row.className = 'lines-row';
    row.appendChild(strip);
    row.appendChild(allBtn);
    host.appendChild(row);
    host.appendChild(drawer);
    host.hidden = false;

    var active = null;

    function syncFade() {
      var right = strip.scrollWidth - strip.clientWidth - strip.scrollLeft > 2;
      var left = strip.scrollLeft > 2;
      strip.classList.toggle('fade-right', right);
      strip.classList.toggle('fade-left', left);
    }

    function markChip(key, on) {
      var chip = strip.querySelector('.line-chip[data-key="' + key + '"]');
      if (chip) chip.setAttribute('aria-expanded', on ? 'true' : 'false');
    }

    function close() {
      if (active == null) return;
      markChip(active, false);
      allBtn.classList.remove('is-open');
      drawer.hidden = true;
      active = null;
    }

    // 京沪一条线就 797 趟，全铺出来是数字墙。给个筛选框，
    // 车次少于此数就不必占位。
    var allCodes = [];

    // 车次默认按 G/D/C/Z/T/K 排，组内按数字自然序：
    // 字典序会把 G10 排到 G1000 后面，找车时很难受。
    var RANK = { G: 0, D: 1, C: 2, Z: 3, T: 4, K: 5, Y: 6, S: 7, L: 8 };

    function rankOf(code) {
      var m = /^([A-Z]*)/.exec(code);
      var p = m ? m[1] : '';
      return p in RANK ? RANK[p] : 9;
    }

    function natKey(code) {
      return code.replace(/\d+/g, function (d) {
        return ('000000' + d).slice(-6);
      });
    }

    function paint(q) {
      q = String(q || '').trim().toUpperCase();
      var list = q
        ? allCodes.filter(function (x) { return x.toUpperCase().indexOf(q) >= 0; })
        : allCodes;

      $ldc.innerHTML = list.length
        ? list.map(function (x) {
            return '<button type="button" data-code="' + esc(x) + '">' +
              esc(x) + '</button>';
          }).join('')
        : '<span class="ld-empty">' +
            (allCodes.length ? '没有匹配的车次。' : '这条线还没有收录车次。') +
          '</span>';
      $ldc.scrollTop = 0;

      var c = active && DATA.corridors[active];
      var count = q ? list.length + ' / ' + allCodes.length : String(allCodes.length);
      $ldn.textContent = (c ? c.stations.length + ' 站 · ' : '') +
        (allCodes.length ? count + ' 趟车经过' : '暂无可查车次');
    }

    // 只在 chip 跑出可视区时才滚（比如用下拉换线、或从「全部」进来），
    // 已经看得见就别摇动视线。
    function revealChip(key) {
      var chip = strip.querySelector('.line-chip[data-key="' + key + '"]');
      if (!chip) return;
      var cur = strip.scrollLeft;
      var w = strip.clientWidth;
      var lo = chip.offsetLeft, hi = lo + chip.offsetWidth;
      if (lo >= cur && hi <= cur + w) return;
      var left = lo - (w - chip.offsetWidth) / 2;
      var smooth = !(window.matchMedia &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches);
      if (strip.scrollTo) {
        strip.scrollTo({ left: left, behavior: smooth ? 'smooth' : 'auto' });
      } else {
        strip.scrollLeft = left;
      }
    }

    function fill(key) {
      var c = DATA.corridors[key];
      if (!c) return;
      if (active && active !== key) markChip(active, false);
      markChip(key, true);
      active = key;

      allCodes = String((DATA.codes || {})[key] || '').split(',')
        .filter(function (x) { return !!x; })
        .sort(function (a, b) {
          var ra = rankOf(a), rb = rankOf(b);
          if (ra !== rb) return ra - rb;
          var ka = natKey(a), kb = natKey(b);
          return ka < kb ? -1 : ka > kb ? 1 : 0;
        });
      pick.value = key;
      $ldq.value = '';
      $ldf.hidden = allCodes.length < 40;
      paint('');
      revealChip(key);
    }

    function open(key) {
      if (!DATA.corridors[key]) return;
      fill(key);
      drawer.hidden = false;
      allBtn.classList.add('is-open');
    }

    $ldq.addEventListener('input', function () { paint($ldq.value); });

    strip.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('.line-chip') : null;
      if (!b) return;
      if (active === b.dataset.key && !drawer.hidden) return close();
      open(b.dataset.key);
    });

    allBtn.addEventListener('click', function () {
      if (!drawer.hidden) return close();
      open(active || keys[0]);
    });

    pick.addEventListener('change', function () {
      fill(pick.value);
    });

    drawer.addEventListener('click', function (e) {
      if (e.target.closest && e.target.closest('.ld-close')) return close();
      var b = e.target.closest ? e.target.closest('button[data-code]') : null;
      if (!b) return;
      var code = b.dataset.code;
      close();
      $q.value = code;
      run(code);
    });

    document.addEventListener('click', function (e) {
      if (drawer.hidden) return;
      if (e.target && e.target.closest && e.target.closest('#lines')) return;
      close();
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' || e.key === 'Esc') close();
    });

    strip.addEventListener('scroll', syncFade, { passive: true });
    window.addEventListener('resize', syncFade);
    syncFade();
    setTimeout(syncFade, 120);
  }

  // ── 站名联想 ──────────────────────────────────────
  // 802 个站名里 107 个是「前缀」：上海 → 上海虹桥 / 上海西 / 上海松江。
  // 用户说「上海」而实际想去「上海虹桥」是常态，光靠精确匹配会静默查到
  // 另一个站，或者干脆报「没找到」。所以中文输入一律先出候选。
  var ST_INDEX = null;

  function stationIndex() {
    if (ST_INDEX) return ST_INDEX;
    ST_INDEX = {};
    if (!DATA || !DATA.corridors) return ST_INDEX;
    Object.keys(DATA.corridors).forEach(function (k) {
      (DATA.corridors[k].stations || []).forEach(function (s) {
        var e = ST_INDEX[s.name] || (ST_INDEX[s.name] = { name: s.name, keys: [] });
        if (e.keys.indexOf(k) < 0) e.keys.push(k);
      });
    });
    return ST_INDEX;
  }

  // 完全同名的那一站排第一（用户可能就是想查它），后面跟同前缀的
  function matchStations(q, limit) {
    q = String(q || '').trim();
    if (!q) return [];
    var idx = stationIndex(), pre = [], mid = [];
    Object.keys(idx).forEach(function (n) {
      if (n === q) return;                 // 完全相同，最后单独放最前
      var at = n.indexOf(q);
      if (at === 0) pre.push(idx[n]);
      else if (at > 0) mid.push(idx[n]);
    });
    function by(a, b) {
      if (b.keys.length !== a.keys.length) return b.keys.length - a.keys.length;
      if (a.name.length !== b.name.length) return a.name.length - b.name.length;
      return a.name < b.name ? -1 : 1;
    }
    pre.sort(by);
    mid.sort(by);
    var out = pre.concat(mid);
    if (idx[q]) out.unshift(idx[q]);
    return out.slice(0, limit || 8);
  }

  var $sg = document.getElementById('sg');
  var sgOn = -1, sgList = [];

  function hideSg() {
    if (!$sg || $sg.hidden) return;
    $sg.hidden = true;
    sgOn = -1;
    sgList = [];
    $q.setAttribute('aria-expanded', 'false');
  }

  function showSg(q) {
    if (!$sg) return;
    if (!/[\u4e00-\u9fa5]/.test(q)) return hideSg();
    var list = matchStations(q, 8);
    if (!list.length) return hideSg();
    sgList = list;
    sgOn = -1;
    $sg.innerHTML = list.map(function (e) {
      return '<button type="button" class="sg-item" role="option" data-name="' +
        esc(e.name) + '">' +
        '<span class="sg-n">' + esc(e.name) + '</span>' +
        '<span class="sg-l">' + esc(e.keys.map(function (k) {
          return DATA.corridors[k].name;
        }).join(' · ')) + '</span>' +
        '</button>';
    }).join('');
    $sg.hidden = false;
    $q.setAttribute('aria-expanded', 'true');
  }

  function pickStation(name) {
    hideSg();
    $q.value = name;
    runStation(name);
  }

  function initSuggest() {
    if (!$sg) return;

    $q.addEventListener('input', function () { showSg($q.value); });

    $q.addEventListener('keydown', function (e) {
      if ($sg.hidden) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        var d = e.key === 'ArrowDown' ? 1 : -1;
        sgOn = (sgOn + d + sgList.length) % sgList.length;
        [].forEach.call($sg.children, function (el, i) {
          el.classList.toggle('on', i === sgOn);
        });
        var cur = $sg.children[sgOn];
        if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
      } else if (e.key === 'Enter') {
        if (sgOn >= 0) {
          e.preventDefault();
          pickStation(sgList[sgOn].name);
        } else {
          hideSg();      // 没选中任何一项，交给表单正常提交
        }
      } else if (e.key === 'Escape' || e.key === 'Esc') {
        hideSg();
      }
    });

    $sg.addEventListener('click', function (e) {
      var b = e.target.closest ? e.target.closest('.sg-item') : null;
      if (b) pickStation(b.dataset.name);
    });

    document.addEventListener('click', function (e) {
      if (e.target && e.target.closest && e.target.closest('.search')) return;
      hideSg();
    });

    $q.addEventListener('blur', function () {
      // 点候选时会先触发 blur，延迟一下让 click 先落地
      setTimeout(hideSg, 160);
    });
  }

  // ── 渲染 ──────────────────────────────────────
  // ── 车次池按需加载 ────────────────────────────────
  // 站表、剖面、车次索引在 data/rail.js 里（几十 KB），各线车次经停在
  // data/pool_<key>.js 里（每线几十到两百 KB）。查到哪条线才载哪条，
  // 首屏不再拖着全部八条线的运行图。状态：0 未载 / 1 载入中 / 2 已载 / 3 失败
  var poolState = {};

  function loadPool(key, cb) {
    var st = poolState[key] || (poolState[key] = { state: 0, cbs: [] });
    if (st.state === 2) return cb(true);
    if (st.state === 3) return cb(false);
    st.cbs.push(cb);
    if (st.state === 1) return;
    st.state = 1;
    var el = document.createElement('script');
    el.src = 'data/pool_' + encodeURIComponent(key) + '.js' +
      (DATA.buildId ? '?v=' + encodeURIComponent(DATA.buildId) : '');
    el.onload = function () {
      var pool = (window.RAIL_POOLS || {})[key];
      if (pool && DATA.corridors[key]) {
        DATA.corridors[key].trains = pool.trains;
        DATA.corridors[key].ext = pool.ext;
        st.state = 2;
      } else {
        st.state = 3;
      }
      var cbs = st.cbs;
      st.cbs = [];
      cbs.forEach(function (f) { f(st.state === 2); });
    };
    el.onerror = function () {
      st.state = 3;
      var cbs = st.cbs;
      st.cbs = [];
      cbs.forEach(function (f) { f(false); });
    };
    document.head.appendChild(el);
  }

  function renderLoading(names) {
    $out.innerHTML = '<div class="msg"><strong>正在载入 ' + esc(names.join('、')) +
      ' 的运行图…</strong><div class="hint">车次池按线分文件存，查到哪条线才载哪条。</div></div>';
  }

  function renderEmpty(text, hint, cls) {
    $out.innerHTML = '<div class="msg' + (cls ? ' ' + cls : '') + '">' +
      '<strong>' + esc(text) + '</strong>' +
      (hint ? '<div class="hint">' + hint + '</div>' : '') +
      '</div>';
  }

  function renderError(r) {
    if (r.reason === 'notrain') {
      var n = Object.keys(DATA.corridors).length;
      // 这里原来把 32 条线的名字加站数一股脑塞进一段文字，排成四行密不透风
      // 的小字——用户撞墙时唯一的出口，却什么都没告诉他该怎么走。
      // 改成讲清楚「为什么查不到」，再给几个能点的车次。
      var tries = ['G1', 'G10', 'G123', 'Z501']
        .filter(function (c) { return E.hasCode(c, DATA); })
        .map(function (c) { return carLink(c); })
        .join('');
      renderEmpty('没找到「' + esc(r.code || '') + '」这趟车',
        '<p>这个页面收了 ' + n + ' 条线路的图定时刻，查不到通常是下面几种情况：</p>' +
        '<ul>' +
          '<li><b>只擦过一两站</b>——跨线车在某条线上经停不足 2 站，或只经过不办客</li>' +
          '<li><b>中途换了车次号</b>——同一列车前后半程号不同，用换号后那段的车次再试</li>' +
          '<li><b>这条线还没收录</b>——点页头右端的「全部 ' + n + '」，能看现有线路和各自的全部车次</li>' +
        '</ul>' +
        (tries ? '<p class="miss-try">换一趟试试：' + tries + '</p>' : ''),
        'msg-miss');
      return;
    }
    if (r.reason === 'empty') return renderEmpty('先输入一个车次', '比如 G10。');
    if (r.reason === 'tooshort') {
      var m = Object.keys(DATA.corridors).length;
      renderEmpty('「' + esc(r.code) + '」在' + esc(r.corridor || '这条线') + '上经停不足 2 站',
        '这是跨线车，只在本线边缘擦过一站，没有可判断的越行区间。<br>' +
        '想看看' + esc(r.corridor || '这条线') + '上都有什么车？点页头的「全部 ' + m + '」。');
      return;
    }
    renderEmpty('查不了这趟车', esc(r.reason));
  }

  // 车次号做成链接：页面本来就是 hash 路由，点一下就是一次新查询。
  // 查 G10 看到「天津南踩 G566」，直接点进去看 G566 又踩了谁——车迷看
  // 踩车表的真实动作就是一路追下去，不该每次回到搜索框重新敲。
  function carLink(code) {
    return '<a class="no" href="#' + esc(encodeURIComponent(code)) + '">' +
      esc(code) + '</a>';
  }

  // 站名也是链接，跳法跟车次一样走 hash。中文站名编码后虽长，但复制粘贴
  // 和「新标签打开」都能用，比 onclick 干净。
  function stationLink(name) {
    return '<a class="sname" href="#' + esc(encodeURIComponent(name)) + '">' +
      esc(name) + '</a>';
  }

  function carItem(h, R) {
    var hh = R.hhmm;
    return '<div class="car-item">' +
      carLink(h.code) +
      '<span class="rt">' + esc(h.route) + '</span>' +
      '<span class="win">' + hh(h.arr) + '–' + hh(h.dep) +
        ' · 停' + Math.round(h.dwell) + '分</span>' +
      '<span class="grade">' + esc(h.grade) + '</span>' +
      '</div>';
  }

  function rowTime(r, R) {
    var hh = R.hhmm;
    if (r.isStart) return hh(r.dep) + '<small>始发</small>';
    if (r.isEnd) return hh(r.arr) + '<small>终到</small>';
    if (r.isStop) {
      return hh(r.arr) + '/' + hh(r.dep) +
        '<small>停' + Math.round(r.dwell) + '分</small>';
    }
    if (r.pass != null) return '通过 ' + hh(r.pass);
    return '—';
  }

  // 覆盖提示：这趟车全程多少站、本页只覆盖多少。片段不等于全程，
  // 不写出来用户会把「踩空」当成真的没有踩车。
  function segNameList(r) {
    var names = (r.segments || [])
      .filter(function (x) { return x.type === 'corridor'; })
      .map(function (x) { return x.name; });
    if (!names.length) return r.corridor ? r.corridor.name : '';
    if (names.length === 1) return names[0] + ' 这一段';
    return names.slice(0, -1).join('、') + ' 和 ' + names[names.length - 1] + ' 两段';
  }

  function covBanner(r) {
    var cov = r.coverage;
    if (!cov || !cov.gaps || !cov.gaps.length) return '';
    var pct = Math.round(cov.ratio * 100);
    var rows = cov.gaps.map(function (g) {
      var seg = (g.from === g.to)
        ? esc(g.from)
        : esc(g.from) + '<span class="ar">→</span>' + esc(g.to);
      var tail = g.count + ' 站 · ';
      if (g.guess) {
        tail += '疑似' + g.guess + '段（' + g.guessHit + '/' + g.guessTotal +
          ' 站同名），走廊未预置';
      } else if (g.lineName) {
        tail += '疑似' + g.lineName + '（' + g.lineHit + '/' + g.count +
          ' 站同名），这条线还没收录';
      } else {
        tail += '这段所属线路尚未收录';
      }
      return '<div class="cov-row"><b>' + seg + '</b><span>' + esc(tail) + '</span></div>';
    }).join('');
    return '<div class="cov">' +
      '<div class="cov-h">全程 ' + cov.total + ' 个停站，本页只分析了 ' + cov.covered +
        ' 个<em>' + pct + '%</em></div>' +
      '<p class="cov-p">下面这张表覆盖 <b>' + esc(segNameList(r)) +
        '</b>（表内其余行是它通过、不停车的站）。' +
        '以下区段没有预置走廊，<b>不能当作「没有踩车」</b>。</p>' +
      '<div class="cov-list">' + rows + '</div>' +
    '</div>';
  }

  // ── 分享：把结果压成一张图 ───────────────────────
  // 直接截屏会把页头、搜索框、页脚一起带进去；发到群里别人还得自己找重点。
  // 图由 share.js 画，这里只把结果整理成它要的形状（纯文本，不含 HTML）。
  function shareBtn(kind) {
    return '<button type="button" class="sh" data-kind="' + kind + '" ' +
      'aria-label="把这张表存成图片">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true">' +
        '<path d="M12 3l4.2 4.2h-2.8v7.1h-2.8V7.2H7.8L12 3z' +
        'M5.2 12.6H8v6.2h8v-6.2h2.8V21H5.2v-8.4z" fill="currentColor"/>' +
      '</svg>分享</button>';
  }

  // rowTime 的纯文本版：同一套规则，只是能画进 canvas
  function rowTimeText(row, R) {
    var hh = R.hhmm;
    if (row.isStart) return hh(row.dep) + ' 始发';
    if (row.isEnd) return hh(row.arr) + ' 终到';
    if (row.isStop) {
      return hh(row.arr) + '/' + hh(row.dep) + ' 停' + Math.round(row.dwell) + '分';
    }
    // 时刻在前：「次日 09:11 通过」比「次日 通过 09:11」顺
    if (row.pass != null) return hh(row.pass) + ' 通过';
    return '—';
  }

  var CAP = 8;   // 一张图最多放 8 行，再多就没人看了

  function trainSpec(r, taken) {
    if (!r || !r.ok) return null;
    var hh = r.hhmm, s = r.stats;

    // 先走一遍全程，拿两样东西：站序、跨夜天数。
    // 表里只有时刻，第二天的 08:40 排在第一天 20:30 后面，不标一下就以为顺序乱了；
    // 站序则是给被踩清单排序用的（跨走廊时各段的 idx 会重新从 0 起算）。
    // 天数有两种来源，必须都算上：
    //   ① 同一条走廊里 analyze 已经把跨零点的时刻补过 1440（Z501 岳阳 = 1991），
    //      直接 floor(t/1440) 就是第几天；
    //   ② 跨走廊时每段时刻从自己首站重新起算（K1160 第二段又从 08:40 开始），
    //      靠「比上一行早三小时以上」判定换天，并把整段抬到前一天之上。
    var order = {}, day = {}, seq = 0;
    var prevT = null, prevDay = 0, baseDay = 0, firstDay = null;
    (r.segments || []).forEach(function (sg) {
      if (sg.type !== 'corridor') return;
      (sg.rows || []).forEach(function (row) {
        var t = row.arr != null ? row.arr : row.dep;
        if (t != null && prevT != null && t < prevT - 180) baseDay = prevDay + 1;
        var dd = (t == null) ? prevDay : baseDay + Math.floor(t / 1440);
        if (firstDay === null) firstDay = dd;
        if (t != null) { prevT = t; prevDay = dd; }
        if (!(row.name in order)) { order[row.name] = seq; day[row.name] = dd - firstDay; }
        seq++;
      });
    });
    function dayPrefix(name) {
      var d = day[name] || 0;
      if (!d) return '';
      return d === 1 ? '次日 ' : ('第 ' + (d + 1) + ' 天 ');
    }

    // 踩点优先。一趟车踩得少、被踩得多时（普速），才改用被踩的那一栏，
    // 否则纸上会是一张空表。
    var hits = [];
    (r.segments || []).forEach(function (sg) {
      if (sg.type !== 'corridor') return;
      (sg.rows || []).forEach(function (row) {
        if (row.hit && row.hit.length) {
          hits.push({
            cells: [row.name, dayPrefix(row.name) + rowTimeText(row, sg.r),
                    row.hit.map(function (h) { return h.code; })],
            hit: true
          });
        }
      });
    });

    var rows, head, more = '';
    if (hits.length) {
      head = ['车站', '时刻', '踩的车次'];
      rows = hits.slice(0, CAP);
      if (hits.length > CAP) more = '另有 ' + (hits.length - CAP) + ' 处踩点，见网页';
    } else if (taken && taken.length) {
      head = ['车站', '我 到/发', '踩我的车次'];
      // 同一个站被两趟车先后越过是常态（G2553 在徐州东被四趟踩），
      // 一个站一行、车次并列，才看得出「在这个站丢了多少时间」。
      var grouped = [], gidx = {};
      taken.forEach(function (t) {
        var k = t.station + '|' + t.arr + '|' + t.dep;
        var e = gidx[k];
        if (!e) {
          e = gidx[k] = {
            name: t.station,
            cells: [t.station,
                    dayPrefix(t.station) + hh(t.arr) + '/' + hh(t.dep) +
                      ' 停' + Math.round(t.dwell) + '分',
                    []],
            accent: true
          };
          grouped.push(e);
        }
        e.cells[2].push(t.code + ' ' + hh(t.otherArr) +
          (t.otherDwell < 1 ? ' 通过' : ' 停' + Math.round(t.otherDwell) + '分'));
      });
      // 同一趟车跨走廊时 idx 会重来，按全程站序排才和表里一致
      grouped.sort(function (a, b) {
        var x = order[a.name], y = order[b.name];
        return (x == null ? 1e9 : x) - (y == null ? 1e9 : y);
      });
      rows = grouped.slice(0, CAP);
      if (grouped.length > CAP) {
        more = '另有 ' + (grouped.length - CAP) + ' 个站被踩，见网页';
      }
    } else {
      head = ['车站', '时刻', '结算'];
      rows = [{ cells: ['全程没有可判定的越行', '', ''] }];
    }

    var tags = [];
    if (r.multi) {
      var seenName = {};
      var names = [];
      (r.segments || []).forEach(function (x) {
        if (x.type !== 'corridor' || seenName[x.name]) return;
        seenName[x.name] = 1;
        names.push(x.name);
      });
      tags.push(names.length > 2
        ? names.slice(0, 2).join(' · ') + ' 等 ' + names.length + ' 条'
        : names.join(' · '));
    } else if (r.corridor && r.corridor.name) {
      tags.push(r.corridor.name + dirSuffix(r));
    }
    tags.push(s.stations + ' 行');

    var note = '';
    var cov = r.coverage;
    if (cov && cov.total && cov.covered < cov.total) {
      note = '全程 ' + cov.total + ' 站，本页覆盖 ' + cov.covered + ' 站（' +
        Math.round(cov.covered / cov.total * 100) + '%），未收录区段不计入「踩空」';
    } else {
      note = '判定：站内长停 + Δ 翻转 + 嵌套不等式，三种条件同时成立才算';
    }

    return {
      kind: 'train',
      file: '踩车表-' + r.code + '.png',
      stamp: '图定 ' + r.builtAt,
      title: r.code,
      sub: r.from + ' → ' + r.to,
      meta: hh(r.dep) + ' — ' + hh(r.arr) + ' · 全程 ' + fmtDur(r.durationMin),
      tags: tags,
      stats: [
        { v: s.hitTrains, l: '踩 · 趟', c: 'hit' },
        { v: s.takenTrains, l: '被踩 · 趟' },
        { v: s.hitStations, l: '踩车 · 站', c: 'hit' },
        { v: s.takenStations, l: '被踩 · 站' }
      ],
      note: note,
      cols: [0.24, 0.34, 0.42],
      head: head,
      rows: rows,
      more: more,
      footLeft: '数据：12306 图定快照 ' + r.builtAt + '，判定方法与局限见网页说明'
    };
  }

  function stationSpec(r, list, filterLabel) {
    if (!r || !r.ok) return null;
    var hh = r.hhmm;
    var tags = [];
    if (r.corridor && r.corridor.name) tags.push(r.corridor.name);
    if (filterLabel) tags.push(filterLabel);
    tags.push('图定 ' + r.builtAt);

    return {
      kind: 'station',
      file: '踩车表-' + r.station + '.png',
      stamp: '图定 ' + r.builtAt,
      title: r.station,
      sub: (r.corridor ? r.corridor.name : '') +
        (r.corridors && r.corridors.length > 1 ? '（本站跨 ' + r.corridors.length + ' 条线）' : ''),
      meta: r.total + ' 趟经停 · ' + r.longStops + ' 趟停站 ≥5 分',
      tags: tags,
      stats: [
        { v: list.length, l: '次越行', c: 'hit' },
        { v: r.total, l: '经停 · 趟' },
        { v: r.longStops, l: '长停 · 趟' }
      ],
      note: '左边那趟停得久，右边这几趟从它眼前过去。停站 ≥5 分才可能是待避；' +
        '越行只发生在同向车之间。',
      cols: [0.14, 0.30, 0.56],
      head: ['到达', '被越行车', '从它眼前过去的（时刻）'],
      rows: list.slice(0, CAP).map(function (c) {
        return {
          // 第三列传数组而不是拼好的字符串：放几项由画布按列宽决定
          cells: [hh(c.arr), c.code + ' 停' + Math.round(c.dwell) + '分',
                  c.others.map(function (o) {
                    return o.code + ' ' + hh(o.otherArr);
                  })],
          hit: true
        };
      }),
      more: list.length > CAP ? '另有 ' + (list.length - CAP) + ' 行，见网页' : '',
      footLeft: '数据：12306 图定快照 ' + r.builtAt + '，共 ' +
        Object.keys(DATA.corridors || {}).length + ' 条线路'
    };
  }

  var carCtx = null;     // 最近一次车次结果（含已去重的被踩项），给分享用
  var stList = null;     // 车站视角当前筛过、排过的那一份，分享要跟屏幕上一致

  function render(r) {
    if (!r.ok) return renderError(r);

    var hh = r.hhmm;
    var s = r.stats;

    function rowHtml(row, R, num) {
      var cls = 'row';
      var res, car = '';
      if (row.hit) {
        cls += ' hit';
        res = '<span class="tag hit">踩</span>';
        car = row.hit.map(function (h) { return carItem(h, R); }).join('');
      } else if (row.isStop) {
        cls += ' stop';
        res = '<span class="tag stop">办客</span>';
      } else if (row.weak) {
        cls += ' pend';
        res = '<span class="tag pend">待定</span>';
        car = row.weak.map(function (h) { return carItem(h, R); }).join('');
      } else {
        res = '<span class="tag empty">踩空</span>';
      }
      var km = (row.km == null) ? '' : row.km + ' km';
      return '<div class="' + cls + '">' +
        '<div class="c-idx">' + num + '</div>' +
        '<div class="c-sta">' + stationLink(row.name) +
          (km ? '<small>' + esc(km) + '</small>' : '') + '</div>' +
        '<div class="c-time">' + rowTime(row, R) + '</div>' +
        '<div class="c-res">' + res + '</div>' +
        '<div class="c-car">' + car + '</div>' +
        '</div>';
    }

    // 分段拼表：每段一个小标题，段间缺口用虚线带标出来。
    // 相邻段在交界处会重叠一站（徐州东既是徐兰终点又是京沪起点），
    // 后一段的首行如果和上一段末行同名就跳过，避免重复。
    var rows = '', prevName = null, takenAll = [], seenTaken = {};
    (r.segments || []).forEach(function (sg) {
      if (sg.type === 'gap') {
        var hint = sg.guess
          ? '疑似' + esc(sg.guess) + '（' + sg.guessHit + '/' + sg.guessTotal + ' 站同名）'
          : '这条线还没预置';
        rows += '<div class="seg gap-seg">' +
          '<span class="sg-name">未预置</span>' +
          '<span class="sg-route">' + esc(sg.from) + ' → ' + esc(sg.to) + '</span>' +
          '<span class="sg-n">' + sg.count + ' 站</span>' +
          '<span class="sg-hint">' + hint + '</span>' +
        '</div>';
        prevName = null;
        return;
      }
      rows += '<div class="seg">' +
        '<span class="sg-name">' + esc(sg.name) + dirSuffix(sg.r) + '</span>' +
        '<span class="sg-route">' + esc(sg.from) + ' → ' + esc(sg.to) + '</span>' +
        '<span class="sg-n">' + sg.rows.length + ' 站</span>' +
      '</div>';
      var segRows = sg.rows;
      if (prevName && segRows.length && segRows[0].name === prevName) segRows = segRows.slice(1);
      rows += segRows.map(function (row, k2) { return rowHtml(row, sg.r, k2 + 1); }).join('');
      if (segRows.length) prevName = segRows[segRows.length - 1].name;
      // sg.r 是「这趟车在整条走廊」的分析结果，不是本段的切片。同一条走廊被
      // 切成两段时（K1162 的京广普速就断成长沙→衡阳、郴州→广州白云两截），
      // 两段各自返回整条线的被踩记录，直接拼会重复两遍。按「站/车次」去重。
      [sg.r && sg.r.taken, sg.r && sg.r.takenWeak].forEach(function (list) {
        (list || []).forEach(function (t) {
          var k2 = t.station + '\u0000' + t.code;
          if (seenTaken[k2]) return;
          seenTaken[k2] = 1;
          takenAll.push(t);
        });
      });
    });

    // 「谁踩了我」——与上面那张表方向相反：我在站里等着，别人从眼前通过。
    // 慢车（普速、被待避的车）只有这一栏才有内容。
    var takeRows = takenAll;
    var taken = '';
    if (takeRows.length) {
      takeRows.sort(function (a2, b2) { return a2.idx - b2.idx; });
      taken = '<div class="tk">' +
        '<div class="tk-h">谁踩了我<em>' + s.takenTrains + ' 趟 / ' +
          s.takenStations + ' 站</em></div>' +
        '<p class="tk-p">本车在这些站停得比正常办客久，期间有别的车进站又出站——' +
          '也就是本车在待避。置信 C 表示对方贴着我到发时刻通过，可能只是巧合。</p>' +
        '<div class="tk-list">' +
        takeRows.map(function (h) {
          return '<div class="tk-row">' +
            '<div class="tk-sta"><b>' + esc(h.station) + '</b>' +
              '<span class="tk-me">我 ' + hh(h.arr) + '–' + hh(h.dep) +
              '（' + Math.round(h.dwell) + '分）</span></div>' +
            '<div class="tk-car">' + carLink(h.code) +
              '<span class="rt">' + esc(h.route) + '</span>' +
              '<span class="win">' + hh(h.otherArr) + '–' + hh(h.otherDep) +
              (h.otherDwell < 1 ? ' 通过' : ' 停' + Math.round(h.otherDwell) + '分') +
              '</span>' +
              '<span class="tag ' + (h.grade === 'C' ? 'pend' : 'hit') + '">' +
              esc(h.grade) + '</span></div>' +
            '</div>';
        }).join('') +
        '</div></div>';
    }

    var notes = '';
    if (r.notes && r.notes.length) {
      notes = '<details class="pending">' +
        '<summary>另有 ' + r.notes.length + ' 项 Δ 翻转，但区间内没找到停够的车</summary>' +
        '<ul>' + r.notes.slice(0, 12).map(function (n) {
          return '<li>' + carLink(n.code) + '　' + esc(n.reason) + '</li>';
        }).join('') + '</ul>' +
        '<p class="dim">这类多半是被踩车在走廊外（其它径路）越行，或者停站时长还在正常办客范围内。' +
        '不计入上表。</p>' +
        '</details>';
    }

    // 分享用的上下文：被踩项已经去重，别让图里出现同一个车次两次
    carCtx = { r: r, took: takenAll };

    $out.innerHTML =
      '<div class="card">' +
        '<div class="head">' +
          '<div class="head-top">' +
            '<div class="code">' + esc(r.code) + '</div>' +
            '<div class="route-line">' +
              '<b>' + esc(r.from) + '</b><span class="arrow">→</span>' +
              '<b>' + esc(r.to) + '</b>' +
            '</div>' +
          '</div>' +
          '<div class="times">' +
            '<span class="big">' + hh(r.dep) + '</span>' +
            '<span class="arrow" style="color:#8d897f">—</span>' +
            '<span class="big">' + hh(r.arr) + '</span>' +
            '<span class="dur">全程 ' + fmtDur(r.durationMin) + '</span>' +
          '</div>' +
          '<div class="tags">' +
            (r.multi
              ? '<span class="chip">跨 ' + r.segments.filter(function (x) {
                  return x.type === 'corridor';
                }).length + ' 条线</span>'
              : '<span class="chip">' + esc(r.corridor.name) +
                dirSuffix(r) + '</span>') +
            '<span class="chip">' + s.stations + ' 行</span>' +
            '<span class="chip">图定 ' + esc(r.builtAt) + '</span>' +
            (DATA.lines && DATA.lines.date
              ? '<span class="chip">线路 ' + esc(shortDate(DATA.lines.date)) + '</span>'
              : '') +
            shareBtn('train') +
          '</div>' +
        '</div>' + covBanner(r) +
        // 踩 / 被踩 做成对照：左红是「我踩了谁」，右金是「谁踩了我」。
        // 慢车左边常为 0，全靠右边这半才有信息。
        '<ul class="stats">' +
          '<li class="k-dup"><b><i class="h">' + s.hitTrains +
            '</i><span class="sl">/</span><i class="t">' + s.takenTrains +
            '</i></b><span>趟 · 踩/被踩</span></li>' +
          '<li class="k-dup"><b><i class="h">' + s.hitStations +
            '</i><span class="sl">/</span><i class="t">' + s.takenStations +
            '</i></b><span>站 · 踩车/被踩</span></li>' +
          '<li class="k-pend' + (s.pendStations ? '' : ' zero') + '"><b>' +
            s.pendStations + '</b><span>站待定</span></li>' +
          '<li><b>' + s.emptyStations + '</b><span>站踩空</span></li>' +
        '</ul>' +
        '<div class="tbl">' +
          '<div class="tbl-head">' +
            '<div class="c-idx">#</div>' +
            '<div class="c-sta">车站</div>' +
            '<div class="c-time">时刻</div>' +
            '<div class="c-res">结算</div>' +
            '<div class="c-car">我踩的车次</div>' +
          '</div>' +
          rows +
        '</div>' + taken +
      '</div>' + notes;
  }

  // ── 车站视角：这个站今天谁在让谁 ────────────────────
  // 和车次视角是一体两面。查 G2553 只能看到「我被四趟踩」，
  // 查徐州东才能看到「这个站今天一共发生 61 次让行」。
  var stSort = 'time';   // time | dwell：切排序不重算，只重画
  var stDir = 'all';     // all | up | down：同上，只重画
  var stLast = null;

  function renderStation(r) {
    var nCor = Object.keys(DATA.corridors || {}).length;

    if (!r.ok) {
      if (r.reason === 'nostation') {
        // 有相近的站名就先推相近的——「上海虹」这种半截输入是最常见的
        var sim = matchStations(r.name || '', 5);
        var picks = sim.length
          ? sim.map(function (e) { return e.name; })
          : ['徐州东', '南京南', '郑州东', '长沙南']
              .filter(function (s) { return findStationKeys(s).length; });
        var lead = sim.length
          ? '<p>没有就叫这个名字的站。你可能是想找：</p>'
          : '<p>只收了 ' + nCor + ' 条线路上的办客站，查不到通常是这两种情况：</p>' +
            '<ul>' +
              '<li><b>站名不完整</b>——「徐州」和「徐州东」是两个不同的站</li>' +
              '<li><b>这条线还没收录</b>——点页头右端的「全部 ' + nCor +
                '」，能看现有线路和各自的站点</li>' +
            '</ul>';
        return renderEmpty('没找到「' + esc(r.name || '') + '」这个站',
          lead +
          (picks.length
            ? '<p class="miss-try">' + (sim.length ? '是不是：' : '换个站试试：') +
              picks.map(function (s) {
                return '<a href="#' + esc(encodeURIComponent(s)) + '">' + esc(s) + '</a>';
              }).join('') + '</p>'
            : ''),
          'msg-miss');
      }
      return renderEmpty('算不了这个站', esc(r.reason || ''));
    }

    var hh = r.hhmm;
    var cs = r.crossings;
    stLast = r;
    // 手机上 3 个就占满一行，桌面可以放 4 个
    var limit = (window.innerWidth || 1024) < 680 ? 3 : 4;

    // 「谁等得最久」只是把同一份记录竖过来排，不重算
    // 越行只发生在同向车之间（对向只会交会，judgeOvertaken 那边靠站序回退
    // 已经挡掉了），所以「这一行是上行还是下行」看被越行车就够了。
    // 方向仍按车次号奇偶判，跟车次视角同一套。
    function dirOf(c) { return dirName(c.code) === '上行' ? 'up' : 'down'; }
    var dirCount = { all: cs.length, up: 0, down: 0 };
    cs.forEach(function (c) { dirCount[dirOf(c)]++; });

    var list = cs.filter(function (c) {
      return stDir === 'all' || dirOf(c) === stDir;
    });
    if (stSort === 'dwell') list.sort(function (a, b) { return b.dwell - a.dwell; });
    // 分享图要和屏幕上看到的完全一致：筛过、排过之后的那一份
    stList = list;

    var rowsHtml = list.map(function (c, idx) {
      function item(o) {
        var how = o.otherDwell < 1 ? '通过' : '停 ' + Math.round(o.otherDwell) + ' 分';
        return '<span class="st-o">' + carLink(o.code) +
          '<em>' + hh(o.otherArr) + ' · ' + how + '</em></span>';
      }
      var shown = c.others.slice(0, limit);
      var rest = c.others.slice(limit);
      return '<div class="st-row' + (c.grade === 'C' ? ' weak' : '') + '">' +
        '<div class="st-time">' +
          (stSort === 'dwell' ? '<b class="st-rank">' + (idx + 1) + '</b>' : hh(c.arr)) +
        '</div>' +
        '<div class="st-who">' + carLink(c.code) +
          // 按停留排序时名次占了时刻列，把到站时间挪到车次旁边
          (stSort === 'dwell' ? '<em class="st-at">' + hh(c.arr) + '</em>' : '') +
          '<span class="grade">' + esc(c.grade) + '</span></div>' +
        '<div class="st-dw">' + Math.round(c.dwell) + ' 分</div>' +
        '<div class="st-cars">' + shown.map(item).join('') +
          (rest.length
            ? '<button type="button" class="st-more">+' + rest.length + '</button>' +
              '<span class="st-rest">' + rest.map(item).join('') + '</span>'
            : '') +
        '</div>' +
      '</div>';
    }).join('');

    var ttHtml = r.timetable.map(function (t) {
      return '<div class="tt-row">' +
        '<span class="tt-a">' + (t.arr == null ? '—' : hh(t.arr)) + '</span>' +
        '<span class="tt-d">' + (t.dep == null ? '' : hh(t.dep)) + '</span>' +
        '<span class="tt-w">' + (t.dwell == null ? '' : Math.round(t.dwell) + '′') + '</span>' +
        carLink(t.code) +
        '</div>';
    }).join('');

    $out.innerHTML =
      '<div class="card">' +
        '<div class="head">' +
          '<div class="head-top">' +
            '<div class="code st-code">' + esc(r.station) + '</div>' +
          '</div>' +
          '<div class="times st-times">' +
            '<span>' + r.total + ' 趟经停 · ' + r.longStops +
              ' 趟停站 ≥5 分</span>' +
          '</div>' +
          '<div class="tags">' +
            r.corridors.map(function (c) {
              return c.key === r.key
                ? '<span class="chip cur">' + esc(c.name) + '</span>'
                : '<button type="button" class="chip cor-sw" data-cor="' +
                    esc(c.key) + '">' + esc(c.name) + '</button>';
            }).join('') +
            (cs.length
              ? '<span class="chip">' + cs.length + ' 次越行</span>'
              : '<span class="chip">本站无越行</span>') +
            '<span class="chip">图定 ' + esc(r.builtAt) + '</span>' +
            (cs.length ? shareBtn('station') : '') +
          '</div>' +
        '</div>' +
      '</div>' +

      '<p class="st-lede">谁在这个站让了谁：左边那趟停得久，右边这几趟从它眼前过去。' +
        '停站 ≥5 分才可能是待避，2–3 分只是正常办客。</p>' +

      (cs.length
        ? '<div class="st-bar">' +
            '<div class="st-dirs">' +
              [['all', '全部'], ['up', '上行'], ['down', '下行']].map(function (d) {
                return '<button type="button" class="st-dir' +
                  (stDir === d[0] ? ' on' : '') + '" data-dir="' + d[0] + '">' +
                  d[1] + '<b>' + dirCount[d[0]] + '</b></button>';
              }).join('') +
            '</div>' +
            '<button type="button" class="st-sort" data-sort="' +
              (stSort === 'dwell' ? 'time' : 'dwell') + '">' +
              (stSort === 'dwell' ? '改按时间排' : '看谁等得最久') + '</button>' +
          '</div>' +
          (list.length
            ? '<div class="st-tbl">' +
                '<div class="st-hd">' +
                  '<div class="st-time">' + (stSort === 'dwell' ? '名次' : '到达') + '</div>' +
                  '<div class="st-who">被越行车</div>' +
                  '<div class="st-dw">停站</div>' +
                  '<div class="st-cars">越行车</div>' +
                '</div>' + rowsHtml +
              '</div>'
            : '<div class="msg"><strong>这个方向今天没有越行</strong>' +
                '<div class="hint">换回「全部」看另一个方向。</div></div>')
        : '<div class="msg"><strong>这个站没有可判定的越行</strong>' +
            '<div class="hint">这里的车要么停得都很短，要么停得久的没遇上通过的。</div></div>') +

      '<details class="st-tt">' +
        '<summary>本站全部 ' + r.total + ' 趟经停</summary>' +
        '<div class="tt-wrap">' + ttHtml + '</div>' +
      '</details>' +

      (window.RAIL_RANK
        ? '<p class="rk-link"><a href="#' + esc(encodeURIComponent('排行')) +
            '">看全网待避榜 →</a></p>'
        : '');
  }

  // ── 待避榜：全网概览 ──────────────────────────────
  // 数据由 build_rank.js 预计算（12745 趟跑一遍约 11 秒），前端只读不重算。
  // 榜单永远只代表「当前收录范围」，头部必须写清楚，别让人当成全国铁路的结论。
  function corName(key) {
    var c = DATA.corridors && DATA.corridors[key];
    return c ? c.name : key;
  }

  function renderRank(rk) {
    if (!rk) {
      return renderEmpty('榜单还没生成',
        '需要在本地跑一次 <code>node build_rank.js</code>，' +
        '它会扫一遍全部车次、生成 <code>data/rank.js</code>。', 'msg-miss');
    }

    var worst = (rk.worst || []).map(function (w, i) {
      return '<div class="rk-row">' +
        '<div class="rk-n">' + (i + 1) + '</div>' +
        '<div class="rk-car">' + carLink(w.code) + '</div>' +
        '<div class="rk-sta">' + stationLink(w.station) + '</div>' +
        '<div class="rk-dw">停 ' + w.dwell + ' 分</div>' +
        '<div class="rk-cnt">被 <b>' + w.count + '</b> 趟踩</div>' +
        '<div class="rk-line">' + esc(corName(w.key)) + '</div>' +
      '</div>';
    }).join('');

    var sts = (rk.stations || []).map(function (s, i) {
      return '<div class="rk-row rk-st">' +
        '<div class="rk-n">' + (i + 1) + '</div>' +
        '<div class="rk-sta">' + stationLink(s.name) + '</div>' +
        '<div class="rk-cnt"><b>' + s.crossings + '</b> 趟发生越行</div>' +
        '<div class="rk-dw">长停 ≥5 分 ' + s.longStops + ' 趟</div>' +
        '<div class="rk-line">' + esc(corName(s.key)) + '</div>' +
      '</div>';
    }).join('');

    $out.innerHTML =
      '<div class="card">' +
        '<div class="head">' +
          '<div class="head-top">' +
            '<div class="code st-code">待避榜</div>' +
          '</div>' +
          '<div class="times st-times"><span>' +
            (rk.runs || 0).toLocaleString() + ' 趟车 · ' +
            (rk.pairs || 0).toLocaleString() + ' 个「车×站」有越行</span>' +
          '</div>' +
          '<div class="tags">' +
            '<span class="chip">基于 ' + rk.corridors + ' 条线路</span>' +
            '<span class="chip">图定 ' + esc(rk.builtAt) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>' +

      '<p class="st-lede">只统计<b>当前收录的 ' + rk.corridors + ' 条线路</b>，' +
        '不是全国铁路全量——补一条线，榜就可能换人。' +
        '停站 ≥5 分才算待避，始发和终到站不计。</p>' +

      '<h3 class="rk-h">被踩最狠</h3>' +
      '<p class="rk-sub">按被多少趟车越过排；停站时长是代价。</p>' +
      '<div class="rk-tbl">' + worst + '</div>' +

      '<h3 class="rk-h">最堵的站</h3>' +
      '<p class="rk-sub">这个站今天有多少趟车发生越行。点站名进去看是谁让了谁。</p>' +
      '<div class="rk-tbl">' + sts + '</div>';
  }

  function runRank() {
    renderRank(window.RAIL_RANK);
    if (history.replaceState) {
      history.replaceState(null, '', '#' + encodeURIComponent('排行'));
    }
    document.title = '待避榜 · 踩车表';
    scrollToResult();
  }

  function findStationKeys(name) {
    var keys = [];
    if (!DATA || !DATA.corridors) return keys;
    Object.keys(DATA.corridors).forEach(function (k) {
      var sts = DATA.corridors[k].stations || [];
      for (var i = 0; i < sts.length; i++) {
        if (sts[i].name === name) { keys.push(k); break; }
      }
    });
    return keys;
  }

  function runStation(name, forceKey) {
    var keys = findStationKeys(name);
    if (!keys.length) return renderStation({ ok: false, reason: 'nostation', name: name });

    // 站名落在多条走廊时（西安北 3 条、株洲 3 条），用 forceKey 切
    var key = (forceKey && DATA.corridors[forceKey]) ? forceKey : keys[0];
    var cor = DATA.corridors[key];
    var compute = function () {
      // 先让 loading 画出来：一个 300 站的枢纽要 500 ms 左右
      $out.innerHTML = '<div class="msg"><strong>正在算 ' + esc(name) +
        ' 的越行…</strong><div class="hint">这个站所有车的通过时刻都要逐趟推一遍。</div></div>';
      setTimeout(function () {
        var r;
        try { r = E.analyzeStation(name, DATA, key); }
        catch (err) {
          return renderEmpty('算这个站时出错了', esc(err && err.message || err));
        }
        renderStation(r);
        if (history.replaceState) {
          history.replaceState(null, '', '#' + encodeURIComponent(name));
        }
        document.title = name + ' · ' + (r.ok ? r.corridor.name : '车站') + ' · 踩车表';
        scrollToResult();
      }, 24);
    };

    if (cor.trains) return compute();
    $out.innerHTML = '<div class="msg"><strong>正在载入 ' + esc(cor.name) +
      ' 的运行图…</strong></div>';
    loadPool(key, function (ok) {
      if (!ok) return renderEmpty('这条线的运行图没载下来', '网络异常。刷新页面再试一次。');
      compute();
    });
  }

  function fmtDur(min) {
    if (min == null) return '—';
    var h = Math.floor(min / 60), m = Math.round(min % 60);
    return (h ? h + ' 小时 ' : '') + (m ? m + ' 分' : (h ? '' : '0 分'));
  }

  // ── 交互 ──────────────────────────────────────
  function run(input) {
    var q = String(input == null ? '' : input).trim();
    if (!q) return;
    if (/^(排行|待避榜|榜单|rank)$/i.test(q)) return runRank();
    // 中文一律当站名，车次是字母+数字，两者天然不会撞。
    // 「徐州东站」这种多打一个字的也认。
    if (/[\u4e00-\u9fa5]/.test(q)) {
      return runStation(q.replace(/\s+/g, '').replace(/站$/, ''));
    }
    var code = q.toUpperCase().replace(/\s+/g, '');
    if (!E.hasCode(code, DATA)) {
      renderError({ reason: 'notrain', code: code });
      return;
    }
    var need = E.neededPools(code, DATA);
    if (!need.length) return analyzeNow(code);
    renderLoading(need.map(function (k) { return DATA.corridors[k].name; }));
    var left = need.length, failed = false;
    need.forEach(function (k) {
      loadPool(k, function (ok) {
        if (!ok) failed = true;
        if (--left === 0) {
          if (failed) {
            renderEmpty('这条线的运行图没载下来', '网络异常。刷新页面再试一次。');
          } else {
            analyzeNow(code);
          }
        }
      });
    });
  }

  function analyzeNow(code) {
    var r;
    try {
      r = E.analyzeRoute(code, DATA);
    } catch (err) {
      renderEmpty('算这趟车时出错了', esc(err && err.message || err));
      return;
    }
    render(r);
    if (history.replaceState) {
      history.replaceState(null, '', '#' + encodeURIComponent(code));
    }
    document.title = r.ok
      ? code + ' ' + r.from + '→' + r.to + ' · 踩车表'
      : code + ' · 踩车表';
    scrollToResult();
  }

  // 顺着车次点下去时，人往往停在表格中间。新结果已经渲染在头上，
  // 视口却还留在旧位置——看起来就像「点了没反应」。回到搜索框附近。
  function scrollToResult() {
    if (!window.scrollTo) return;
    var y = $form.getBoundingClientRect().top + window.pageYOffset - 14;
    if (window.pageYOffset <= y + 4) return;      // 本来就在上面，别动他
    var coarse = window.matchMedia &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    try {
      window.scrollTo({ top: y, behavior: coarse ? 'auto' : 'smooth' });
    } catch (e) {
      window.scrollTo(0, y);
    }
  }

  $form.addEventListener('submit', function (e) {
    e.preventDefault();
    hideSg();
    run($q.value);
  });

  // 「+N」展开本站的其余越行车 / 切换跨走廊的车站
  $out.addEventListener('click', function (e) {
    if (!e.target.closest) return;
    var b = e.target.closest('.st-more');
    if (b) {
      var row = b.closest('.st-row');
      if (row) row.classList.add('open');
      return;
    }
    var sw = e.target.closest('.cor-sw');
    if (sw) {
      var nm = $q.value.trim();
      if (nm) runStation(nm.replace(/\s+/g, '').replace(/站$/, ''), sw.dataset.cor);
      return;
    }
    var so = e.target.closest('.st-sort');
    if (so && stLast) {
      stSort = so.dataset.sort === 'dwell' ? 'dwell' : 'time';
      renderStation(stLast);       // 只重画，不重算
      return;
    }
    var sd = e.target.closest('.st-dir');
    if (sd && stLast) {
      stDir = sd.dataset.dir || 'all';
      renderStation(stLast);
      return;
    }
    var sb = e.target.closest('button.sh');
    if (sb) {
      if (!window.ShareCard) return;
      var spec = sb.dataset.kind === 'station'
        ? stationSpec(stLast, stList || [], (function () {
            var bits = [];
            if (stDir !== 'all') bits.push(stDir === 'up' ? '只看上行' : '只看下行');
            if (stSort === 'dwell') bits.push('按停留排序');
            return bits.join(' · ');
          })())
        : trainSpec(carCtx && carCtx.r, carCtx && carCtx.took);
      if (spec) window.ShareCard.open(spec);
      return;
    }
  });

  window.addEventListener('hashchange', function () {
    var c = decodeURIComponent((location.hash || '').replace(/^#/, ''));
    if (c && c !== $q.value) {
      $q.value = c;
      run(c);
    }
  });

  initMeta();
  initExamples();
  initLines();
  initSuggest();

  var first = decodeURIComponent((location.hash || '').replace(/^#/, '')) || 'G10';
  $q.value = first;
  run(first);

  // 诊断用：?debug=1 时把超宽元素写进 title，方便无头浏览器取出来
  if (location.search.indexOf('debug') >= 0) {
    setTimeout(function () {
      var w = document.documentElement.clientWidth, bad = [];
      document.querySelectorAll('*').forEach(function (el) {
        var r = el.getBoundingClientRect();
        if (r.right > w + 1 && r.width > 0) {
          bad.push(el.tagName.toLowerCase() +
            (el.className && typeof el.className === 'string'
              ? '.' + el.className.trim().split(/\s+/).join('.') : '') +
            '=' + Math.round(r.width) + '@' + Math.round(r.right));
        }
      });
      document.title = 'CW' + w + '|SW' + document.documentElement.scrollWidth +
        '|' + bad.slice(0, 8).join(' ');
    }, 400);
  }
})();
