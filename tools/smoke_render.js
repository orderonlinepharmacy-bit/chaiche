// 极简 DOM 桩：把 app.js 跑一遍，验证榜单四页签能正常渲染、不抛异常。
// 只用于冒烟检查（node tools/smoke_render.js），不进网页、不影响线上。
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'site', 'index.html'), 'utf8');
const ids = [];
const re = /id="([^"]+)"/g;
let m;
while ((m = re.exec(html))) ids.push(m[1]);

function mkEl(id) {
  const el = {
    id: id || '',
    innerHTML: '', textContent: '', value: '', title: '', className: '',
    style: {}, dataset: {}, scrollY: 0,
    classList: {
      _s: new Set(),
      add(c) { this._s.add(c); },
      remove(c) { this._s.delete(c); },
      contains(c) { return this._s.has(c); },
      toggle(c, on) { if (on === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); } else if (on) this._s.add(c); else this._s.delete(c); }
    },
    addEventListener() {}, removeEventListener() {},
    setAttribute(k, v) { this['_a_' + k] = v; },
    getAttribute(k) { return this['_a_' + k] === undefined ? null : this['_a_' + k]; },
    appendChild(c) { return c; }, removeChild() {}, remove() {},
    querySelector(sel) { return mkEl(sel); },
    querySelectorAll() { return []; },
    closest() { return null; }, focus() {}, select() {}, blur() {},
    scrollIntoView() {}, getBoundingClientRect() { return { right: 0, width: 0, top: 0, left: 0, bottom: 0 }; },
    insertAdjacentHTML() {}, replaceChildren() {}, cloneNode() { return mkEl(); },
    offsetWidth: 0, offsetHeight: 0, scrollHeight: 0, clientWidth: 1024, clientHeight: 768
  };
  return el;
}

const _selCache = {};
const store = {};
for (const id of ids) store[id] = mkEl(id);

const document = {
  getElementById(id) { return store[id] || null; },
  querySelector(sel) {
    if (!_selCache[sel]) _selCache[sel] = mkEl(sel);
    return _selCache[sel];
  },
  querySelectorAll() { return []; },
  createElement(tag) { return mkEl(tag); },
  createDocumentFragment() { return mkEl('frag'); },
  addEventListener() {},
  documentElement: { clientWidth: 1024, scrollWidth: 1024, style: {} },
  body: mkEl('body'),
  head: mkEl('head'),
  title: ''
};

const window = {
  addEventListener() {}, removeEventListener() {},
  scrollY: 0, scrollTo() {}, innerWidth: 1024, innerHeight: 768,
  matchMedia() { return { matches: false, addEventListener() {} }; },
  getComputedStyle() { return { getPropertyValue() { return ''; } }; },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  history: { replaceState() {}, pushState() {} },
  location: {
    hash: '#' + encodeURIComponent(process.argv[2] || '排行'),
    search: '', href: 'http://localhost/'
  },
  document
};
window.window = window;

const ctx = vm.createContext(Object.assign(window, {
  console, setTimeout, clearTimeout, setInterval, clearInterval,
  encodeURIComponent, decodeURIComponent, JSON, Math, Date, parseInt, parseFloat, isNaN,
  document, navigator: { userAgent: 'node' }, requestAnimationFrame(fn) { return 0; }
}));

// 数据包 + 引擎 + 界面脚本，顺序与 index.html 一致
for (const f of ['site/data/rail.js', 'site/data/rank.js', 'site/data/route_evidence.js', 'site/engine.js']) {
  const p = path.join(ROOT, f);
  if (fs.existsSync(p)) vm.runInContext(fs.readFileSync(p, 'utf8'), ctx, { filename: f });
}
for (const f of fs.readdirSync(path.join(ROOT, 'site', 'data'))) {
  if (/^pool_.*\.js$/.test(f)) {
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'site', 'data', f), 'utf8'), ctx, { filename: f });
  }
}
// 车次池平时是「查到哪条线才载哪条」，浏览器里靠动态 <script>。
// 桩里没法发请求，直接预挂到 corridors 上，让 analyze 走同步分支（app.js: cor.trains -> compute）。
const pools = ctx.window.RAIL_POOLS || {};
let attached = 0;
for (const k of Object.keys(ctx.window.RAIL_DATA.corridors)) {
  if (pools[k]) {
    ctx.window.RAIL_DATA.corridors[k].trains = pools[k].trains;
    ctx.window.RAIL_DATA.corridors[k].ext = pools[k].ext;
    ctx.window.RAIL_DATA.corridors[k].medF = pools[k].medF || null;
    ctx.window.RAIL_DATA.corridors[k].medR = pools[k].medR || null;
    attached++;
  }
}
if (!attached) console.log('⚠ 没有挂上任何车次池，车次页会停在「正在载入」');

vm.runInContext(fs.readFileSync(path.join(ROOT, 'site', 'app.js'), 'utf8'), ctx, { filename: 'app.js' });

const out = store['out'] ? store['out'].innerHTML : '';
const wantCode = process.argv[2];
function must(cond, msg) {
  if (!cond) { console.log('❌ ' + msg); process.exitCode = 1; }
  else console.log('✓ ' + msg);
}

const flag = process.argv[3];
// 车站页走 setTimeout(24) 异步渲染，直接读 innerHTML 只会读到「正在算…」。
// 传中文站名时等一拍再断言（2026-11-24 加，配合车站视角口径修复）。
const isStationQuery = wantCode && /[\u4e00-\u9fa5]/.test(wantCode) && wantCode !== '排行';

function checkOnePage(html) {
  must(html.length > 2000, 'out 容器有渲染内容（' + html.length + ' 字符）');
  must(html.indexOf(wantCode) >= 0,
    (isStationQuery ? '车站页' : '车次页') + '渲染了 ' + wantCode);
  if (flag === '--expect-nogeo') {
    must(html.indexOf('未做线形核验') >= 0, wantCode + ' 标了「未做线形核验」');
  }
  if (flag === '--expect-geo') {
    must(html.indexOf('未做线形核验') < 0, wantCode + ' 未标「未做线形核验」（应有线形）');
  }
  // 口径警示条（低置信 / 切换期例外）。默认不断言，避免影响既有调用。
  if (flag === '--expect-warn-cut') {
    must(html.indexOf('切换期例外走廊') >= 0, wantCode + ' 渲染了「切换期例外走廊」警示条');
    must(html.indexOf('不计入确认与榜单') >= 0, wantCode + ' 警示条写明不进确认与榜单');
  }
  if (flag === '--expect-warn-low') {
    must(html.indexOf('低置信走廊') >= 0, wantCode + ' 渲染了「低置信走廊」警示条');
  }
  if (flag === '--expect-no-warn') {
    must(html.indexOf('warn-banner') < 0, wantCode + ' 没有口径警示条（健康走廊）');
  }
  console.log('\n正文片段：' + html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').slice(0, 200));
}

if (wantCode && wantCode !== '排行') {
  if (isStationQuery) {
    setTimeout(function () {
      checkOnePage(store['out'] ? store['out'].innerHTML : '');
      process.exit();
    }, 400);
  } else {
    checkOnePage(out);
    process.exit();
  }
}
must(out.length > 2000, 'out 容器有渲染内容（' + out.length + ' 字符）');
must(out.indexOf('rk-tabs') >= 0, '出现页签容器 rk-tabs');
const tabs = (out.match(/class="rk-tab(?: on)?"/g) || []).length;
must(tabs === 4, '四个页签（实际 ' + tabs + '）');
const panes = (out.match(/data-pane="/g) || []).length;
must(panes === 4, '四个面板（实际 ' + panes + '）');
must(out.indexOf('待避时长') >= 0, '含「待避时长」页签');
must(out.indexOf('踩人最多') >= 0, '含「踩人最多」页签');
must(out.indexOf('几何核验') >= 0, '含几何核验覆盖率 chip');
must(out.indexOf('被踩最狠 · 高铁') >= 0, '默认页签仍是「被踩最狠」');
// 页脚
const foot = store['foot-note'] ? store['foot-note'].innerHTML : '';
must(foot.indexOf('无几何线形') >= 0, '页脚写明无线形车次数量');
console.log('\n页脚片段：' + foot.slice(0, 160).replace(/<[^>]+>/g, ''));
