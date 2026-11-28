/* 分享卡片：把当前这张表画成一张干净的图。
   直接截屏会连页头、搜索框、页脚一起带进去，发到群里很难看；
   这里只画「结果本身」：车次/站名、规模、最要紧的几行、数据出处。

   零依赖，纯 canvas。用法（见 app.js）：
     ShareCard.open({
       file: '踩车表-G10.png', stamp: '图定 2026-10-26',
       title: 'G10', sub: '上海虹桥 → 北京南',
       meta: '07:00 — 11:36 · 全程 4 小时 36 分',
       tags: ['京沪高铁 上行'], stats: [{ v: '5', l: '踩 · 趟', c: 'hit' }],
       note: '…', cols: [0.3, 0.28, 0.42],
       head: ['车站', '时刻', '踩的车次'],
       rows: [{ cells: ['济南西', '08:31/08:33 · 停2分', 'G123 G456'], hit: true }],
       more: '另有 12 处踩点，见网页', footLeft: '…'
     }) */
(function () {
  'use strict';

  var W = 760;          // 逻辑宽度（2x 像素密度输出）
  var PAD = 44;
  var SCALE = 2;
  var CW = W - PAD * 2;

  // 兜底色表：只在页面 CSS 变量取不到时使用（与 style.css :root 同值）。
  var CL_BASE = {
    paper: '#f1f3f4',
    ink: '#202a32',
    ink2: '#55616a',
    mute: '#727b80',
    line: '#d8dee2',
    line2: '#e7ebee',
    hit: '#b03a2e',
    pend: '#96700f',
    gold: '#b79d63',
    zero: '#727b80'
  };
  var CL = Object.assign({}, CL_BASE);

  // 分享图跟着页面当前皮肤走：挂了独立皮肤层就读冷中性 token，
  // 摘掉皮肤层读 style.css 的原 token，两边始终同色。
  // 每次绘制都重读，避免「先开过分享卡、再摘皮肤」留下旧颜色。
  var CL_MAP = {
    paper: '--paper', ink: '--ink', ink2: '--ink-2', mute: '--mute',
    line: '--line', line2: '--line-2', hit: '--hit', pend: '--pend',
    gold: '--gold', zero: '--zero'
  };
  function syncPalette() {
    var cs = null, next = {};
    try { cs = getComputedStyle(document.documentElement); } catch (e) { cs = null; }
    Object.keys(CL_BASE).forEach(function (k) {
      var v = cs ? String(cs.getPropertyValue(CL_MAP[k] || '').trim() || '') : '';
      next[k] = /^(#|rgb)/i.test(v) ? v : CL_BASE[k];
    });
    CL = next;
  }

  var SANS = '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", ' +
             '-apple-system, "Segoe UI", sans-serif';
  var MONO = '"Cascadia Mono", Consolas, ui-monospace, SFMono-Regular, monospace';

  // 纵向节奏。measure 和 draw 共用同一组常量，改一处不会让两者错位。
  var G = {
    logo: 30, title: 56, sub: 30, meta: 24,
    chips: 24, chipsGap: 14,
    gap: 20, rule: 1, gap2: 22,
    stat: 64, note: 26,
    th: 26, tr: 34, more: 28,
    foot: 26
  };

  function font(size, weight, mono) {
    return (weight || 400) + ' ' + size + 'px ' + (mono ? MONO : SANS);
  }

  function roundRect(ctx, x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.lineTo(x + w - r, y);
    ctx.arcTo(x + w, y, x + w, y + r, r);
    ctx.lineTo(x + w, y + h - r);
    ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
    ctx.lineTo(x + r, y + h);
    ctx.arcTo(x, y + h, x, y + h - r, r);
    ctx.lineTo(x, y + r);
    ctx.arcTo(x, y, x + r, y, r);
    ctx.closePath();
  }

  // 单行截断：中文按码元切没问题，逐字二分比较快
  function ell(ctx, s, maxW) {
    s = String(s == null ? '' : s);
    if (ctx.measureText(s).width <= maxW) return s;
    var lo = 0, hi = s.length;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (ctx.measureText(s.slice(0, mid) + '…').width <= maxW) lo = mid;
      else hi = mid - 1;
    }
    return lo > 0 ? s.slice(0, lo) + '…' : '';
  }

  // 一个单元格里塞一串车次时，不能简单截断——截出来是「G100 1…」这种半截车次。
  // 逐项试，放不下就折成 +N。
  function fitList(ctx, items, maxW) {
    var out = [], i, rest, str;
    for (i = 0; i < items.length; i++) {
      rest = items.length - (out.length + 1);
      str = out.concat(items[i]).join(' · ') + (rest ? '  +' + rest : '');
      if (ctx.measureText(str).width > maxW) break;
      out.push(items[i]);
    }
    if (!out.length) return ell(ctx, items[0] || '', maxW);
    rest = items.length - out.length;
    return out.join(' · ') + (rest ? '  +' + rest : '');
  }

  function height(spec) {
    var y = PAD;
    y += G.logo + G.title + G.sub + G.meta;
    if (spec.tags && spec.tags.length) y += G.chips + G.chipsGap;
    y += G.gap + G.rule + G.gap2;
    if (spec.stats && spec.stats.length) y += G.stat + G.rule + G.gap2;
    if (spec.note) y += G.note;
    y += G.th + (spec.rows || []).length * G.tr;
    if (spec.more) y += G.more;
    y += G.gap + G.rule + G.gap2 + G.foot;
    y += PAD;
    return Math.round(y);
  }

  function draw(spec) {
    syncPalette();
    var h = height(spec);
    var cv = document.createElement('canvas');
    cv.width = W * SCALE;
    cv.height = h * SCALE;
    var ctx = cv.getContext('2d');
    ctx.scale(SCALE, SCALE);
    ctx.textBaseline = 'top';

    ctx.fillStyle = CL.paper;
    ctx.fillRect(0, 0, W, h);

    // 顶部那道金线，和页头同一个记号
    ctx.fillStyle = CL.gold;
    ctx.fillRect(0, 0, W, 3);

    var y = PAD;

    // ── 抬头 ──
    ctx.textAlign = 'left';
    ctx.font = font(13, 600);
    ctx.fillStyle = CL.mute;
    ctx.fillText('踩车表', PAD, y);
    if (spec.stamp) {
      ctx.textAlign = 'right';
      ctx.font = font(12);
      ctx.fillText(spec.stamp, W - PAD, y + 1);
      ctx.textAlign = 'left';
    }
    y += G.logo;

    // 车次/站名：等宽字，一眼认出来
    ctx.font = font(46, 700, true);
    ctx.fillStyle = CL.ink;
    ctx.fillText(ell(ctx, spec.title, CW), PAD, y + 2);
    y += G.title;

    ctx.font = font(19, 500);
    ctx.fillStyle = CL.ink2;
    ctx.fillText(ell(ctx, spec.sub || '', CW), PAD, y);
    y += G.sub;

    if (spec.meta) {
      ctx.font = font(14, 400, true);
      ctx.fillStyle = CL.mute;
      ctx.fillText(ell(ctx, spec.meta, CW), PAD, y + 2);
    }
    y += G.meta;

    if (spec.tags && spec.tags.length) {
      var cx = PAD;
      ctx.font = font(12);
      spec.tags.forEach(function (t) {
        var w = ctx.measureText(t).width + 16;
        if (cx + w > PAD + CW) return;
        roundRect(ctx, cx, y, w, 22, 4);
        ctx.strokeStyle = CL.line;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = CL.mute;
        ctx.fillText(t, cx + 8, y + 4);
        cx += w + 8;
      });
      y += G.chips + G.chipsGap;
    }

    // ── 分隔线 ──
    y += G.gap;
    ctx.fillStyle = CL.line;
    ctx.fillRect(PAD, y, CW, 1);
    y += G.rule + G.gap2;

    // ── 统计 ──
    if (spec.stats && spec.stats.length) {
      var n = spec.stats.length, cell = CW / n;
      spec.stats.forEach(function (s, i) {
        var x = PAD + i * cell;
        ctx.textAlign = 'left';
        ctx.font = font(27, 700, true);
        // 0 和 9 一样黑会让「这一栏其实没有」看不出来
        ctx.fillStyle = String(s.v) === '0'
          ? CL.zero
          : ((s.c && CL[s.c]) || CL.ink);
        ctx.fillText(String(s.v), x, y);
        ctx.font = font(11.5);
        ctx.fillStyle = CL.mute;
        ctx.fillText(s.l, x, y + 36);
        if (i) {
          ctx.fillStyle = CL.line2;
          ctx.fillRect(x - 14, y + 2, 1, 34);
        }
      });
      y += G.stat;
      ctx.fillStyle = CL.line;
      ctx.fillRect(PAD, y, CW, 1);
      y += G.rule + G.gap2;
    }

    if (spec.note) {
      ctx.textAlign = 'left';
      ctx.font = font(12.5);
      ctx.fillStyle = CL.mute;
      ctx.fillText(ell(ctx, spec.note, CW), PAD, y + 2);
      y += G.note;
    }

    // ── 表 ──
    var cols = spec.cols || [0.3, 0.28, 0.42];
    var xs = [], acc = 0;
    cols.forEach(function (f) {
      xs.push(PAD + acc * CW);
      acc += f;
    });
    function colW(i) {
      var next = (i + 1 < cols.length) ? xs[i + 1] : PAD + CW;
      return next - xs[i] - 12;
    }

    var head = spec.head || [];
    ctx.font = font(11.5);
    ctx.fillStyle = CL.mute;
    head.forEach(function (t, i) {
      ctx.textAlign = 'left';
      ctx.fillText(t, xs[i], y + 4);
    });
    y += G.th;
    ctx.fillStyle = CL.line;
    ctx.fillRect(PAD, y - 6, CW, 1);

    (spec.rows || []).forEach(function (row) {
      var cells = row.cells || [];
      var st = spec.kind === 'station';
      for (var i = 0; i < cells.length && i < xs.length; i++) {
        // 车次页：站名重、时刻轻；车站页反过来——到达时间是旁注，
        // 被越行车才是这一行的主角。
        if (i === 0) {
          ctx.font = st ? font(13.5, 500, true) : font(15, 600);
          ctx.fillStyle = st ? CL.ink2 : CL.ink;
        } else if (i === 1) {
          ctx.font = st ? font(15, 600) : font(13, 400, true);
          ctx.fillStyle = st ? CL.ink : CL.mute;
        } else {
          ctx.font = font(13.5, 500, true);
          ctx.fillStyle = row.hit ? CL.hit : (row.accent ? CL.ink2 : CL.mute);
        }
        ctx.textAlign = 'left';
        var txt = Array.isArray(cells[i])
          ? fitList(ctx, cells[i], colW(i))
          : ell(ctx, cells[i], colW(i));
        ctx.fillText(txt, xs[i], y + 8);
      }
      y += G.tr;
      ctx.fillStyle = CL.line2;
      ctx.fillRect(PAD, y - 1, CW, 1);
    });

    if (spec.more) {
      ctx.font = font(12);
      ctx.fillStyle = CL.mute;
      ctx.fillText(ell(ctx, spec.more, CW), PAD, y + 4);
      y += G.more;
    }

    // ── 页脚 ──
    y += G.gap;
    ctx.fillStyle = CL.line;
    ctx.fillRect(PAD, y, CW, 1);
    y += G.rule + G.gap2 - 4;

    ctx.font = font(11.5);
    ctx.fillStyle = CL.mute;
    ctx.fillText(ell(ctx, spec.footLeft || '数据为离线快照，调图后需重新抓取',
      CW - 190), PAD, y);
    ctx.textAlign = 'right';
    var hostLabel = (typeof location !== 'undefined' && location.host)
      ? location.host : '踩车表';
    ctx.fillText(hostLabel, PAD + CW, y);
    ctx.textAlign = 'left';

    return cv;
  }

  // ── 浮层 ────────────────────────────────────
  var ov = null, img = null, a = null, lastFocus = null;

  function build() {
    ov = document.createElement('div');
    ov.className = 'sh-ov';
    ov.hidden = true;
    ov.innerHTML =
      '<div class="sh-box" role="dialog" aria-modal="true" aria-label="分享卡片">' +
        '<div class="sh-hd">' +
          '<span class="sh-t">分享这张表</span>' +
          '<button type="button" class="sh-x" aria-label="关闭">×</button>' +
        '</div>' +
        '<div class="sh-view"><img alt="踩车表结果图"></div>' +
        '<div class="sh-ft">' +
          '<a class="sh-dl" download>下载图片</a>' +
          '<button type="button" class="sh-copy">复制链接</button>' +
          '<span class="sh-tip">手机上长按图片也能保存</span>' +
        '</div>' +
      '</div>';
    document.body.appendChild(ov);
    img = ov.querySelector('img');
    a = ov.querySelector('.sh-dl');

    ov.addEventListener('click', function (e) {
      if (e.target === ov && ov.classList.contains('is-open')) close();
    });
    ov.querySelector('.sh-x').addEventListener('click', close);
    ov.querySelector('.sh-copy').addEventListener('click', function () {
      var b = this;
      copyLink(function (ok) {
        b.textContent = ok ? '已复制' : '复制失败';
        setTimeout(function () { b.textContent = '复制链接'; }, 1600);
      });
    });
    document.addEventListener('keydown', function (e) {
      if (ov.hidden) return;
      if (e.key === 'Escape' || e.key === 'Esc') close();
    });
  }

  function copyLink(cb) {
    var url = location.origin + location.pathname + location.search + location.hash;
    function fallback() {
      var t = document.createElement('textarea');
      t.value = url;
      t.setAttribute('readonly', '');
      t.style.position = 'fixed';
      t.style.opacity = '0';
      document.body.appendChild(t);
      t.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
      document.body.removeChild(t);
      cb(ok);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(function () { cb(true); }, fallback);
    } else {
      fallback();
    }
  }

  function open(spec) {
    if (!ov) build();
    var cv = draw(spec);
    var url = cv.toDataURL('image/png');
    img.src = url;
    a.href = url;
    a.download = spec.file || '踩车表.png';
    lastFocus = document.activeElement;
    ov.hidden = false;
    // 下一帧再加 is-open，让过渡动画有起点
    requestAnimationFrame(function () { ov.classList.add('is-open'); });
    document.body.classList.add('sh-lock');
    ov.querySelector('.sh-x').focus();
  }

  function close() {
    if (!ov || ov.hidden) return;
    ov.classList.remove('is-open');
    ov.hidden = true;
    document.body.classList.remove('sh-lock');
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }

  window.ShareCard = { open: open, close: close, draw: draw };
})();
