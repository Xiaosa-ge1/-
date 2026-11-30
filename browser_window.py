"""内置浏览器：**嵌在主窗口里**的 WebView2 视图（2026-11-27 第二版）。

上一版是独立第二窗口，用户不接受「单独蹦出来一个窗口」，改为主窗体的子窗体。

🔴 四条实测得出的硬约束：
1. `text_select=True` 必须显式打开 —— pywebview 默认给整页注入 `user-select:none`，
   不打开的话 `getSelection()` 永远为空，选区浮条一辈子不出现。
2. 截屏必须用**客户区**坐标（`GetClientRect` + `ClientToScreen`），
   用窗口矩形会多出标题栏和边框。
3. 子窗体要在 UI 线程上改：`TopLevel=False` → `FormBorderStyle=None` →
   `Parent=主窗体` → `Bounds`，顺序错了 WinForms 直接抛。
4. 导航不能用 `load_url`（它会 clear `loaded` 事件，之后 `evaluate_js` 白等 20 秒），
   一律用 `location.href = ...`。

桥方法全部校验 nonce：网页自身的 JS 也能看到 `window.pywebview.api`，
没有 nonce 就能往用户笔记里写东西。
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import uuid
from ctypes import wintypes

import clr
import httpx
import webview

# pythonnet：把浏览器窗口挂进主窗体要用 WinForms 的类型
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

from System import Action  # noqa: E402
from System.Drawing import Rectangle  # noqa: E402
from System.Windows.Forms import FormBorderStyle  # noqa: E402

from app.core.logger_handler import logger  # noqa: E402

MAX_TEXT = 200_000
STUDY_LABELS = {"study_summary": "知识总结", "study_qa": "问答题", "study_cloze": "填空题"}


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


JS_TEMPLATE = r"""
(function () {
  if (window.__rnUiReady) return;
  window.__rnUiReady = true;

  var NONCE = "__NONCE__";
  var api = window.pywebview && window.pywebview.api;
  if (!api) { console.warn('pywebview api 不可用'); }

  var host = document.createElement('div');
  host.id = '__rn_host__';
  host.style.cssText = 'position:fixed;inset:0;z-index:2147483647;pointer-events:none';
  var root = host.attachShadow({ mode: 'open' });
  document.documentElement.appendChild(host);

  var style = document.createElement('style');
  style.textContent = `
    :host{all:initial}
    *{box-sizing:border-box;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
    /* 右边缘热区：只有 6px，别把站点自己的滚动条整条吃掉 */
    .hot{position:fixed;top:0;right:0;bottom:0;width:6px;pointer-events:auto;z-index:2147483644}
    .rail{position:fixed;top:50%;right:0;transform:translate(110%,-50%);display:flex;flex-direction:column;
      align-items:center;gap:2px;padding:7px 5px;border-radius:11px 0 0 11px;
      background:rgba(255,255,255,.94);border:1px solid rgba(0,0,0,.08);border-right:0;
      box-shadow:-8px 0 22px rgba(0,0,0,.10);backdrop-filter:blur(8px);
      pointer-events:auto;z-index:2147483646;transition:transform .16s ease}
    .rail.show{transform:translate(0,-50%)}
    .rail button{border:0;background:transparent;width:26px;height:26px;border-radius:6px;
      font-size:14px;line-height:1;color:#4A4A46;cursor:pointer;display:flex;align-items:center;
      justify-content:center;padding:0}
    .rail button:hover{background:#F0F0EC;color:#1F6C9F}
    .rail .sep{width:14px;height:1px;background:#E8E8E4;margin:3px 0}
    .addrbox{position:fixed;right:54px;top:50%;transform:translateY(-50%);display:none;
      width:300px;padding:8px;border-radius:9px;background:#fff;border:1px solid rgba(0,0,0,.08);
      box-shadow:0 14px 32px rgba(0,0,0,.16);pointer-events:auto;z-index:2147483646}
    .addrbox.show{display:block}
    .addrbox input{width:100%;height:28px;padding:0 10px;border:1px solid #E6E6E2;border-radius:14px;
      background:#F5F5F2;font-size:11.5px;color:#3C4043;outline:none}
    .addrbox input:focus{background:#fff;border-color:#1F6C9F}
    .sel{position:fixed;display:flex;align-items:center;gap:1px;padding:3px;background:#fff;
      border:1px solid rgba(0,0,0,.08);border-radius:8px;box-shadow:0 10px 26px rgba(0,0,0,.18);
      pointer-events:auto;z-index:2147483646}
    .sel button{border:0;background:transparent;font-size:11.5px;color:#3A3A38;padding:5px 8px;
      border-radius:5px;cursor:pointer;white-space:nowrap}
    .sel button:hover{background:#F3F3EF}
    .sel .divider{width:1px;height:14px;background:#ECECE8;margin:0 2px}
    .panel{position:fixed;right:54px;top:50%;transform:translateY(-50%);width:326px;max-height:74vh;
      overflow:auto;background:#fff;border:1px solid rgba(0,0,0,.08);
      border-radius:10px;box-shadow:0 16px 40px rgba(0,0,0,.18);pointer-events:auto;display:none;overflow:hidden}
    .panel.show{display:block}
    .panel .head{display:flex;align-items:center;justify-content:space-between;padding:10px 12px 6px;
      font-size:12px;font-weight:600;color:#2E2E2C}
    .panel .head button{border:0;background:transparent;font-size:15px;color:#A8A5A0;cursor:pointer}
    .panel .row{display:flex;gap:6px;padding:4px 12px 8px;flex-wrap:wrap}
    .panel .row button{flex:1;min-width:66px;border:1px solid #E8E8E4;background:#fff;border-radius:7px;
      padding:7px 4px;font-size:11.5px;color:#3A3A38;cursor:pointer}
    .panel .row button:hover{border-color:#1F6C9F;color:#1F6C9F}
    .panel .section{padding:8px 12px 4px;font-size:10px;color:#A8A5A0;letter-spacing:.05em}
    .panel .ask{margin:0 12px 4px;padding:6px 8px;border:1px solid #E8E8E4;border-radius:7px;background:#F7F7F4;
      width:calc(100% - 24px);font-size:11px;color:#3A3A38;outline:none;resize:none;line-height:1.6}
    .panel .ask:focus{background:#fff;border-color:#1F6C9F}
    .panel .presets{display:flex;gap:4px;padding:0 12px 8px;flex-wrap:wrap}
    .panel .presets button{border:1px solid #E8E8E4;background:#fff;border-radius:999px;padding:2px 7px;
      font-size:9.5px;color:#787774;cursor:pointer}
    .panel .presets button:hover{border-color:#1F6C9F;color:#1F6C9F}
    .panel .foot{padding:8px 12px;font-size:10px;color:#B0ADA7;border-top:1px solid #F0F0EC}
    .result{position:fixed;width:320px;max-height:240px;overflow:auto;background:#fff;border:1px solid rgba(0,0,0,.08);
      border-radius:9px;box-shadow:0 14px 32px rgba(0,0,0,.18);padding:11px 12px;pointer-events:auto;display:none}
    .result.show{display:block}
    .result .rhead{display:flex;justify-content:space-between;font-size:10px;color:#8A8781;margin-bottom:5px}
    .result .rhead button{border:0;background:transparent;color:#A8A5A0;cursor:pointer;font-size:13px}
    .result p{margin:0;font-size:12px;line-height:1.7;color:#2E2E2C;white-space:pre-wrap}
    .toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%);background:#111;color:#fff;
      font-size:12px;padding:8px 13px;border-radius:7px;opacity:0;transition:opacity .18s;pointer-events:none;
      max-width:70vw}
    .toast.show{opacity:1}
    .shot{position:fixed;inset:0;background:rgba(17,17,17,.32);cursor:crosshair;pointer-events:auto;z-index:2147483645}
    .shot .box{position:absolute;border:1.5px solid #fff;background:rgba(255,255,255,.04)}
    .shot .hint{position:absolute;top:14px;left:50%;transform:translateX(-50%);background:rgba(17,17,17,.82);
      color:#fff;font-size:11px;padding:5px 10px;border-radius:999px}
    .hidden{display:none!important}
  `;

  root.appendChild(style);

  function el(tag, cls, html) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html !== undefined) node.innerHTML = html;
    return node;
  }

  function toast(text) {
    var t = el('div', 'toast', '');
    t.textContent = text;
    root.appendChild(t);
    requestAnimationFrame(function () { t.classList.add('show'); });
    setTimeout(function () { t.classList.remove('show'); setTimeout(function () { t.remove(); }, 220); }, 2600);
  }

  // ── 新窗口一律就地打开 ──
  // 搜索结果页满屏 target=_blank，WebView2 会转成 NewWindowRequested，
  // pywebview 默认 webbrowser.open ⇒ 用户被甩到系统浏览器，还多一个窗口。
  // 这里从源头掐掉：凡是「想开新窗口」的，全部改成 location.href。
  // 返回 stub 而不是 null：有些站点会 window.open() 后接着写 document，
  // 返回 null 会直接抛 TypeError 把页面自己的脚本弄崩。
  var openStub = {
    closed: false, name: '', opener: null, document: null, location: null,
    focus: function () {}, blur: function () {}, close: function () {},
    moveTo: function () {}, resizeTo: function () {}, postMessage: function () {}
  };
  window.open = function (url) {
    if (url) { try { location.href = String(url); } catch (e) {} }
    return openStub;
  };

  function sameWindowNav(href) {
    if (!href) return;
    if (/^(javascript:|mailto:|tel:|blob:|data:|#)/i.test(href)) return;
    location.href = href;
  }

  function blankAnchor(node) {
    var a = node && node.closest ? node.closest('a[href]') : null;
    if (!a) return null;
    var t = (a.target || '').toLowerCase();
    return t === '_blank' || t === '_new' ? a : null;
  }

  // 左键：捕获阶段就拦，别等站点自己的处理器
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0) return;
    var a = blankAnchor(e.target);
    if (!a) return;
    e.preventDefault();
    e.stopPropagation();
    sameWindowNav(a.href);
  }, true);

  // 中键在 WebView2 里同样是「新窗口」
  document.addEventListener('auxclick', function (e) {
    if (e.button !== 1) return;
    var a = blankAnchor(e.target);
    if (!a) return;
    e.preventDefault();
    sameWindowNav(a.href);
  }, true);

  // <form target="_blank"> 提交走不了 click，单独改 target
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (form && (form.target || '').toLowerCase() === '_blank') form.target = '_self';
  }, true);

  // ── 右侧自动隐藏工具条 ──
  // 只在鼠标贴到右边缘时滑出，离开 420ms 收起。不常驻：站点自己的固定导航
  // 大多靠右，常驻会挡内容。
  var hot = el('div', 'hot', '');
  root.appendChild(hot);

  var rail = el('div', 'rail', '');
  rail.innerHTML = '<button data-nav="back" title="后退">\u2039</button>'
    + '<button data-nav="forward" title="前进">\u203a</button>'
    + '<button data-nav="reload" title="刷新">\u27f3</button>'
    + '<span class="sep"></span>'
    + '<button data-act="addr" title="地址栏">\u2315</button>'
    + '<span class="sep"></span>'
    + '<button data-act="note" title="存为笔记">\u270e</button>'
    + '<button data-act="fragment" title="存为碎片">\u25c8</button>'
    + '<button data-act="kb" title="存入知识库">\u25a4</button>'
    + '<button data-act="shot" title="截屏">\u2702</button>'
    + '<span class="sep"></span>'
    + '<button data-act="panel" title="AI 学习">\u2726</button>';
  root.appendChild(rail);

  var hideTimer = null;
  function showRail() {
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
    rail.classList.add('show');
  }
  function scheduleHide() {
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(function () {
      hideTimer = null;
      // 弹出层开着就不收，否则鼠标一动面板就没了
      if (panel.classList.contains('show') || addrBox.classList.contains('show')) return;
      rail.classList.remove('show');
    }, 420);
  }
  hot.addEventListener('mouseenter', showRail);
  rail.addEventListener('mouseenter', showRail);
  rail.addEventListener('mouseleave', scheduleHide);

  // ── 地址栏（点一下才展开）──
  var addrBox = el('div', 'addrbox', '<input class="addr" placeholder="输入网址或搜索词" />');
  root.appendChild(addrBox);
  addrBox.addEventListener('mouseenter', showRail);
  addrBox.addEventListener('mouseleave', scheduleHide);
  var addr = addrBox.querySelector('.addr');
  addr.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    var value = addr.value.trim();
    if (!value) return;
    // 和首页同一套判定：像域名才当网址，其余交给搜索
    var target;
    if (/^https?:\/\//i.test(value)) target = value;
    else if (!/\s/.test(value) && /^[\w-]+(\.[\w-]+)+(\/.*)?$/.test(value)) target = 'https://' + value;
    else target = 'https://cn.bing.com/search?q=' + encodeURIComponent(value);
    location.href = target;
    addrBox.classList.remove('show');
  });
  function toggleAddr() {
    addrBox.classList.toggle('show');
    if (addrBox.classList.contains('show')) {
      panel.classList.remove('show');
      addr.value = location.href;
      addr.focus();
      addr.select();
    } else {
      scheduleHide();
    }
  }

  rail.addEventListener('click', function (e) {
    var nav = e.target.closest('[data-nav]');
    if (nav) {
      var kind = nav.dataset.nav;
      if (kind === 'back') history.back();
      if (kind === 'forward') history.forward();
      if (kind === 'reload') location.reload();
      return;
    }
    var act = e.target.closest('[data-act]');
    if (!act) return;
    var name = act.dataset.act;
    if (name === 'addr') { toggleAddr(); return; }
    if (name === 'shot') { startShot(); return; }
    if (name === 'panel') { togglePanel(); return; }
    savePage(name);
  });

  // ── 选区浮条 ──
  var sel = el('div', 'sel hidden', '');
  sel.innerHTML = '<button data-sel="explain">解读</button>'
    + '<button data-sel="translate">翻译</button>'
    + '<span class="divider"></span>'
    + '<button data-sel="note">记笔记</button>'
    + '<button data-sel="copy">复制</button>';
  root.appendChild(sel);

  sel.addEventListener('mousedown', function (e) { e.preventDefault(); });
  sel.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-sel]');
    if (!btn) return;
    var kind = btn.dataset.sel;
    var text = (getSelection() || '').toString().trim();
    if (!text) return;
    if (kind === 'copy') {
      copyText(text);
      return;
    }
    if (kind === 'note') {
      api.save_page(NONCE, 'note', { title: document.title, url: location.href, text: text })
        .then(function (res) { toast(res && res.message ? res.message : '已处理'); })
        .catch(function (err) { toast('保存失败：' + err); });
      return;
    }
    quick(kind, text);
  });

  function updateSel() {
    var s = getSelection();
    var text = s ? s.toString().trim() : '';
    if (!text || !s.rangeCount) { sel.classList.add('hidden'); return; }
    var rect = s.getRangeAt(0).getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) { sel.classList.add('hidden'); return; }
    var top = rect.bottom + 8;
    if (top + 40 > window.innerHeight) top = Math.max(8, rect.top - 42);
    var left = Math.min(Math.max(8, rect.left), window.innerWidth - 250);
    sel.style.top = top + 'px';
    sel.style.left = left + 'px';
    sel.classList.remove('hidden');
    panel.classList.remove('show');
  }

  document.addEventListener('mouseup', function (e) {
    if (e.composedPath && e.composedPath().indexOf(host) >= 0) return;
    setTimeout(updateSel, 10);
  });
  document.addEventListener('selectionchange', function () {
    var text = (getSelection() || '').toString().trim();
    if (!text) sel.classList.add('hidden');
  });

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast('已复制'); })
        .catch(function () { fallbackCopy(text); });
    } else {
      fallbackCopy(text);
    }
  }
  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.cssText = 'position:fixed;opacity:0';
    document.documentElement.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('已复制'); } catch (e) { toast('复制失败'); }
    ta.remove();
  }

  // ── 结果卡 ──
  var result = el('div', 'result', '');
  result.innerHTML = '<div class="rhead"><span id="rt">解读</span><button data-close="1">×</button></div><p></p>';
  root.appendChild(result);
  result.querySelector('[data-close]').addEventListener('click', function () { result.classList.remove('show'); });

  function showResult(title, text) {
    result.querySelector('#rt').textContent = title;
    result.querySelector('p').textContent = text;
    var rect = sel.getBoundingClientRect();
    var top = (rect.top || 60) + 40;
    if (top + 220 > window.innerHeight) top = Math.max(50, (rect.top || 60) - 230);
    result.style.top = top + 'px';
    result.style.left = Math.min(Math.max(8, rect.left || 20), window.innerWidth - 340) + 'px';
    result.classList.add('show');
    sel.classList.add('hidden');
  }

  function quick(action, text) {
    showResult(action === 'translate' ? '翻译' : '解读', '正在处理…');
    api.quick(NONCE, action, text).then(function (res) {
      if (!res || !res.ok) { showResult('失败', (res && res.message) || '请求失败'); return; }
      showResult(action === 'translate' ? '翻译' : '解读', res.text || '');
    }).catch(function (err) { showResult('失败', String(err)); });
  }

  // ── 工具面板 ──
  var panel = el('div', 'panel', '');
  panel.innerHTML = '<div class="head"><span>页面工具</span><button data-close="1">×</button></div>'
    + '<div class="row"><button data-panel="note">整页存笔记</button>'
    + '<button data-panel="fragment">存为碎片</button>'
    + '<button data-panel="kb">存入知识库</button>'
    + '<button data-panel="shot">截屏</button></div>'
    + '<div class="section">AI 学习</div>'
    + '<div class="row"><button data-study="study_summary">知识总结</button>'
    + '<button data-study="study_qa">问答题</button>'
    + '<button data-study="study_cloze">填空题</button></div>'
    + '<div class="presets">'
    + '<button data-preset="按「概念 → 机制 → 误区」的顺序提问，共 5 道">按脉络</button>'
    + '<button data-preset="像面试官一样追问：先问概念，再问为什么，共 5 道">面试追问</button>'
    + '<button data-preset="只考页面里的数字、定义和对比，不出主观题，共 5 道">只考硬知识</button>'
    + '</div>'
    + '<textarea class="ask" rows="2" placeholder="出题要求（可选）"></textarea>'
    + '<div class="foot">生成结果会保存为笔记</div>';
  root.appendChild(panel);

  panel.querySelector('[data-close]').addEventListener('click', function () {
    panel.classList.remove('show');
    scheduleHide();
  });
  panel.addEventListener('mouseenter', showRail);
  panel.addEventListener('mouseleave', scheduleHide);
  panel.querySelector('.presets').addEventListener('click', function (e) {
    var btn = e.target.closest('[data-preset]');
    if (!btn) return;
    panel.querySelector('.ask').value = btn.dataset.preset;
  });
  panel.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-panel]');
    if (btn) { savePage(btn.dataset.panel); return; }
    var studyBtn = e.target.closest('[data-study]');
    if (studyBtn) { doStudy(studyBtn.dataset.study); return; }
  });

  function togglePanel() {
    panel.classList.toggle('show');
    if (panel.classList.contains('show')) { sel.classList.add('hidden'); result.classList.remove('show'); }
  }

  function pageText() {
    var clone = document.body.cloneNode(true);
    clone.querySelectorAll('script,style,nav,footer,aside,header,form,iframe,svg').forEach(function (n) { n.remove(); });
    var parts = [];
    clone.querySelectorAll('h1,h2,h3,h4,p,li,pre,blockquote,td').forEach(function (n) {
      var t = (n.textContent || '').replace(/\s+/g, ' ').trim();
      if (t && parts.indexOf(t) < 0) parts.push(t);
    });
    var text = parts.length ? parts.join('\n\n') : (document.body.innerText || '').trim();
    return text.slice(0, __MAXTEXT__);
  }

  function savePage(kind) {
    var text = (getSelection() || '').toString().trim() || pageText();
    if (!text) { toast('这个页面没有可保存的正文'); return; }
    var payload = { title: document.title, url: location.href, text: text };
    api.save_page(NONCE, kind, payload).then(function (res) {
      toast(res && res.message ? res.message : '已处理');
    }).catch(function (err) { toast('失败：' + err); });
  }

  function doStudy(kind) {
    var ask = panel.querySelector('.ask').value.trim();
    var text = pageText();
    if (!text) { toast('这个页面没有可读正文'); return; }
    toast('正在生成，完成后会存成笔记…');
    api.study(NONCE, kind, text, document.title, location.href, ask).then(function (res) {
      toast(res && res.message ? res.message : '已完成');
      if (!res || !res.ok) return;
      panel.classList.remove('show');
    }).catch(function (err) { toast('生成失败：' + err); });
  }

  // ── 截屏 ──
  var shotLayer = null;
  function startShot() {
    if (shotLayer) return;
    panel.classList.remove('show');
    sel.classList.add('hidden');
    result.classList.remove('show');

    shotLayer = el('div', 'shot', '<div class="hint">拖动框选区域 · Esc 取消</div><div class="box hidden"></div>');
    root.appendChild(shotLayer);
    var box = shotLayer.querySelector('.box');
    var start = null;

    shotLayer.addEventListener('mousedown', function (e) {
      start = { x: e.clientX, y: e.clientY };
      box.classList.remove('hidden');
      box.style.left = start.x + 'px';
      box.style.top = start.y + 'px';
      box.style.width = '0px';
      box.style.height = '0px';
    });
    shotLayer.addEventListener('mousemove', function (e) {
      if (!start) return;
      var x = Math.min(e.clientX, start.x);
      var y = Math.min(e.clientY, start.y);
      box.style.left = x + 'px';
      box.style.top = y + 'px';
      box.style.width = Math.abs(e.clientX - start.x) + 'px';
      box.style.height = Math.abs(e.clientY - start.y) + 'px';
    });
    shotLayer.addEventListener('mouseup', function (e) {
      if (!start) return;
      var rect = {
        x: Math.min(e.clientX, start.x),
        y: Math.min(e.clientY, start.y),
        w: Math.abs(e.clientX - start.x),
        h: Math.abs(e.clientY - start.y)
      };
      start = null;
      shotLayer.remove();
      shotLayer = null;
      if (rect.w < 12 || rect.h < 12) { toast('框太小了'); return; }
      setTimeout(function () {
        api.capture(NONCE, JSON.stringify(rect), window.innerWidth,
          document.title, location.href).then(function (res) {
          toast(res && res.message ? res.message : '已截屏');
        }).catch(function (err) { toast('截屏失败：' + err); });
      }, 100);
    });
  }
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && shotLayer) { shotLayer.remove(); shotLayer = null; }
  });

  // 页面自身导航后 DOM 被替换，但本脚本随文档重建，无需清理
  window.__rnToast = toast;
})();
"""


class BrowserBridge:
    """暴露给页面的 API。所有方法都要求 nonce。"""

    def __init__(self, host: "BrowserHost") -> None:
        # 🔴 必须下划线开头：pywebview 会递归遍历 js_api 的**所有公开属性**
        # 来找可暴露的方法，遇到 host.window.native（WinForms Form）会一路
        # 递归到 AccessibilityObject 直接爆栈。下划线属性会被跳过。
        self._host = host

    def _ok(self, nonce: str) -> bool:
        return bool(nonce) and nonce == self._host.nonce

    def _client(self, timeout: float = 120.0) -> httpx.Client:
        return httpx.Client(
            base_url=f"http://127.0.0.1:{self._host.port}",
            headers={"Authorization": f"Bearer {self._host.token}"},
            timeout=timeout,
        )

    def ping(self, nonce: str) -> dict:
        return {"ok": self._ok(nonce)}

    def save_page(self, nonce: str, kind: str, payload: dict) -> dict:
        if not self._ok(nonce):
            return {"ok": False, "message": "非法调用"}
        try:
            text = str(payload.get("text") or "").strip()[:MAX_TEXT]
            title = str(payload.get("title") or "网页").strip()[:200]
            url = str(payload.get("url") or "").strip()
            if not text:
                return {"ok": False, "message": "没有可保存的内容"}
            if kind == "fragment":
                message = self._save_fragment(text)
            elif kind == "kb":
                message = self._save_kb(url, title, text)
            else:
                message = self._save_note(title, url, text)
            return {"ok": True, "message": message}
        except Exception as exc:  # noqa: BLE001 —— 桥不能让异常冒到页面
            logger.error(f"【浏览器】保存失败：{exc}", exc_info=True)
            return {"ok": False, "message": f"保存失败：{exc}"}

    def _save_note(self, title: str, url: str, text: str) -> str:
        is_selection = len(text) < 3000
        note_title = f"网页摘录 · {title}" if is_selection else title
        source = f"\n\n来源：[{title}]({url})" if url else ""
        with self._client() as client:
            resp = client.post("/note/create", json={
                "title": note_title[:200],
                "content": text + source,
                "tags": ["网页"],
            })
            resp.raise_for_status()
        return f"已存为笔记《{note_title[:30]}》"

    def _save_fragment(self, text: str) -> str:
        with self._client() as client:
            resp = client.post("/note/fragments", json={"text": text[:2000]})
            resp.raise_for_status()
        return "已存为碎片"

    def _save_kb(self, url: str, title: str, text: str) -> str:
        with self._client(timeout=180.0) as client:
            resp = client.post("/knowledge/web", json={
                "url": url, "title": title, "text": text,
            })
            resp.raise_for_status()
            data = resp.json().get("data") or {}
        return f"已存入知识库：{data.get('filename', '')}"

    def quick(self, nonce: str, action: str, text: str) -> dict:
        if not self._ok(nonce):
            return {"ok": False, "message": "非法调用"}
        try:
            with self._client(timeout=60.0) as client:
                resp = client.post("/note/assist/quick", json={
                    "content": text[:4000], "action": action,
                })
                resp.raise_for_status()
                data = resp.json().get("data") or {}
            return {"ok": True, "text": data.get("text", "")}
        except Exception as exc:  # noqa: BLE001
            logger.error(f"【浏览器】{action} 失败：{exc}", exc_info=True)
            return {"ok": False, "message": str(exc)}

    def study(self, nonce: str, kind: str, text: str, title: str, url: str, instruction: str) -> dict:
        if not self._ok(nonce):
            return {"ok": False, "message": "非法调用"}
        label = STUDY_LABELS.get(kind, "知识总结")
        try:
            buffer: list[str] = []
            with self._client(timeout=300.0) as client:
                with client.stream("POST", "/note/assist/stream", json={
                    "content": text[:12000],
                    "action": kind,
                    "instruction": instruction[:200],
                }) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line.startswith("data: "):
                            continue
                        event = json.loads(line[6:])
                        if event.get("delta"):
                            buffer.append(event["delta"])
                        if event.get("error"):
                            return {"ok": False, "message": f"生成失败：{event['error']}"}
            body = "".join(buffer).strip()
            if not body:
                return {"ok": False, "message": "模型没有返回内容"}

            header = f"# {title} · {label}\n\n来源：[{title}]({url})\n\n"
            if instruction:
                header += f"出题要求：{instruction}\n\n"
            with self._client(timeout=60.0) as client:
                note = client.post("/note/create", json={
                    "title": f"{title[:60]} · {label}",
                    "content": header + body,
                    "tags": ["网页学习"],
                })
                note.raise_for_status()
            return {"ok": True, "message": f"已存为笔记《{label}》"}
        except Exception as exc:  # noqa: BLE001
            logger.error(f"【浏览器】{label} 失败：{exc}", exc_info=True)
            return {"ok": False, "message": f"生成失败：{exc}"}

    def capture(self, nonce: str, rect_json: str, css_width: int, title: str, url: str) -> dict:
        if not self._ok(nonce):
            return {"ok": False, "message": "非法调用"}
        try:
            rect = json.loads(rect_json)
            path = self._host.grab_region(rect, css_width)
            from PIL import Image

            with Image.open(path) as img:
                size = img.size
            with open(path, "rb") as fh:
                content = fh.read()
            with self._client(timeout=60.0) as client:
                up = client.post(
                    "/note/upload/image",
                    files={"file": ("screenshot.png", content, "image/png")},
                )
                up.raise_for_status()
                image = up.json().get("data") or {}
                note_title = f"网页截图 · {title[:80]}"
                note = client.post("/note/create", json={
                    "title": note_title,
                    "content": (
                        f"![{image.get('alt') or '网页截图'}]({image.get('url')})\n\n"
                        f"来源：[{title}]({url})"
                    ),
                    "tags": ["网页截图"],
                })
                note.raise_for_status()
            os.unlink(path)
            return {"ok": True, "message": "已保存为截图笔记", "size": list(size)}
        except Exception as exc:  # noqa: BLE001
            logger.error(f"【浏览器】截屏失败：{exc}", exc_info=True)
            return {"ok": False, "message": f"截屏失败：{exc}"}


class BrowserHost:
    """嵌在主窗口里的浏览器视图。

    🔴 2026-11-27 改：从「独立第二窗口」改成「主窗口的子窗体」。
       做法是 `TopLevel=False` + `Parent=主窗体`，位置由 React 上报
       （CSS px × devicePixelRatio）。`--browser` 模式没有窗体，走 unsupported。

    🔴 导航一律用 `location.href = ...`，不用 `load_url`：
       `load_url` 会 clear 掉 `loaded` 事件，而 `evaluate_js` 要等这个事件，
       清掉之后下一次取网页状态会白等 20 秒然后报「Main window failed to start」。
    """

    def __init__(self, port: int) -> None:
        self.port = port
        self.token = ""
        self.nonce = uuid.uuid4().hex
        self.main_window = None
        self.window = None
        # 设备像素（已经乘过 dpr）
        self._rect = (0, 0, 900, 640)
        self._visible = False
        # 只有按过「后退」才把「前进」点亮，省得去猜 WebView2 的历史索引
        self._forward_available = False
        self._embedded = False
        self._lock = threading.RLock()

    # ── 生命周期 ────────────────────────────────────────────────

    def attach(self, main_window) -> None:
        """启动器在窗口创建后调用。"""
        self.main_window = main_window

    def open(self, url: str, token: str) -> str:
        """确保视图存在并加载地址。首次调用会创建窗口并挂进主窗体。"""
        with self._lock:
            self.token = token
            if self.window is None:
                self._create(url)
            else:
                self._go(url)
            self._visible = True
            self._forward_available = False
            self._apply()
        return "desktop"

    def _create(self, url: str) -> None:
        if self.main_window is None:
            raise RuntimeError("主窗口未就绪")

        target = _normalize_url(url)
        # 🔴 守卫必须赶在 create_window 之前装：WebView2 初始化完成时会执行
        #    `NewWindowRequested += self.on_new_window_request`，那时绑定的是
        #    bound method，之后再改类方法对已绑定的 delegate 无效。
        _install_new_window_guard(None)
        window = webview.create_window(
            "RAGNotebook 浏览",
            target,
            js_api=BrowserBridge(self),
            frameless=True,
            # 🔴 easy_drag 默认 True：pywebview 往每个页面注入一个挂在 window 上的
            #    mousedown 监听（webview/js/customize.js），鼠标一拖就调
            #    pywebviewMoveWindow 改窗体的 Location。子窗体照样被移动，
            #    表现就是「浏览器页面能被拖走、没嵌住」。必须关掉。
            easy_drag=False,
            # 🔴 先放到屏幕外：创建到挂进主窗体之间会有一瞬是独立窗口，
            #    放屏幕外用户看不到闪烁。
            x=-12000,
            y=-12000,
            width=max(self._rect[2], 480),
            height=max(self._rect[3], 320),
            text_select=True,  # 不开这个整页不可选，选区浮条永远不出现
        )
        self.window = window
        window.events.loaded += self._on_loaded
        window.events.closed += self._on_closed
        _NEW_WINDOW_TARGET["window"] = window
        window.show()
        if not window.events.shown.wait(15):
            raise RuntimeError("浏览器视图创建超时")
        self._embed()

    def _embed(self) -> None:
        """把窗口变成主窗体的子控件。必须在 UI 线程做。"""
        if self._embedded or self.window is None or self.main_window is None:
            return
        form = self.main_window.native
        native = self.window.native
        rect = Rectangle(*self._rect)

        def do() -> None:
            native.TopLevel = False
            # None 是 Python 关键字，不能写 FormBorderStyle.None
            native.FormBorderStyle = getattr(FormBorderStyle, "None")
            native.Parent = form
            native.Bounds = rect
            native.Show()
            native.BringToFront()

        form.Invoke(Action(do))
        self._embedded = True
        logger.info("【浏览器】视图已挂进主窗口")

    def shutdown(self) -> None:
        """主窗口关闭前调用：先把自己的子窗体拆掉。

        🔴 不拆的话 `webview.start()` 不会返回 —— 实测：主窗体 destroy 之后
        循环仍在跑，进程挂住不退出（只剩主窗口时是正常退出的）。
        """
        with self._lock:
            window, self.window = self.window, None
            self._embedded = False
            self._visible = False
            # 别让守卫攥着一个已销毁的窗口引用
            _NEW_WINDOW_TARGET["window"] = None
            if window is not None:
                try:
                    window.destroy()
                except Exception as exc:  # noqa: BLE001 —— 已经在关，失败也无所谓
                    logger.debug(f"【浏览器】销毁视图失败：{exc}")

    def _on_closed(self, *_args) -> None:
        self.window = None
        self._embedded = False
        self._visible = False
        _NEW_WINDOW_TARGET["window"] = None

    # ── 位置与显隐 ──────────────────────────────────────────────

    def set_bounds(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        dpr: float,
        visible: bool,
    ) -> None:
        """React 上报视口矩形（CSS px）。乘 dpr 换成设备像素。"""
        scale = dpr if dpr and dpr > 0 else 1.0
        with self._lock:
            self._rect = (
                int(round(x * scale)),
                int(round(y * scale)),
                max(0, int(round(width * scale))),
                max(0, int(round(height * scale))),
            )
            self._visible = bool(visible) and self.window is not None
            self._apply()

    def _apply(self) -> None:
        if self.window is None or self.main_window is None:
            return
        native = self.window.native
        form = self.main_window.native
        if native is None or form is None:
            return
        rect = Rectangle(*self._rect)
        visible = self._visible and rect.Width > 8 and rect.Height > 8

        def do() -> None:
            native.Bounds = rect
            native.Visible = visible
            if visible:
                native.BringToFront()

        try:
            form.Invoke(Action(do))
        except Exception as exc:  # noqa: BLE001 —— 窗口正在销毁时 Invoke 会抛
            logger.debug(f"【浏览器】设置位置失败：{exc}")

    # ── 导航 ────────────────────────────────────────────────────

    def navigate(self, url: str) -> None:
        with self._lock:
            self._go(url)
            self._visible = True
            self._forward_available = False
            self._apply()

    def _go(self, url: str) -> None:
        if self.window is None:
            return
        target = _normalize_url(url)
        if not target:
            return
        # 首次加载还没完成时，硬等一会儿；等不到就让 load_url 重来一遍
        if not self.window.events.loaded.is_set() and not self.window.events.loaded.wait(8):
            self.window.load_url(target)
            return
        try:
            self.window.evaluate_js(f"location.href = {json.dumps(target)}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"【浏览器】跳转失败，改用 load_url：{exc}")
            self.window.load_url(target)

    def back(self) -> None:
        with self._lock:
            if self.window is not None:
                self.window.evaluate_js("history.back()")
                self._forward_available = True

    def forward(self) -> None:
        with self._lock:
            if self.window is not None and self._forward_available:
                self.window.evaluate_js("history.forward()")
                self._forward_available = False

    def reload(self) -> None:
        with self._lock:
            if self.window is not None:
                self.window.evaluate_js("location.reload()")

    def hide(self) -> None:
        with self._lock:
            self._visible = False
            self._apply()

    def state(self) -> dict:
        info: dict = {}
        if self.window is not None:
            try:
                info = self.window.evaluate_js(
                    "({url: location.href, title: document.title, len: history.length})"
                ) or {}
            except Exception as exc:  # noqa: BLE001 —— 页面正在跳转时取不到很正常
                logger.debug(f"【浏览器】读取状态失败：{exc}")
        length = int(info.get("len") or 0)
        return {
            "mode": "desktop",
            "url": info.get("url") or "",
            "title": info.get("title") or "",
            "can_back": length > 1,
            "can_forward": self._forward_available,
            "visible": self._visible,
        }

    # ── 页面加载后：记历史（注入在批 5 接回） ─────────────────────

    def _on_loaded(self, *_args) -> None:
        # 🔴 不能在 GUI 线程里直接 evaluate_js（它要等 JS 回调，而回调也在 GUI 线程）
        threading.Thread(target=self._after_load, daemon=True).start()

    def inject(self) -> None:
        """把右侧工具条与选区浮条挂进当前页面。每次加载完都要重挂一遍。"""
        if self.window is None:
            return
        script = (
            JS_TEMPLATE.replace("__NONCE__", self.nonce)
            .replace("__MAXTEXT__", str(MAX_TEXT))
        )
        try:
            self.window.evaluate_js(script)
        except Exception as exc:  # noqa: BLE001 —— 注入失败不能拖垮浏览
            logger.warning(f"【浏览器】注入失败：{exc}")

    def _after_load(self) -> None:
        # 顺序有讲究：先注入工具条（用户要能操作），再记历史（网络请求可能慢）
        self.inject()
        self._record_visit()

    def _record_visit(self) -> None:
        if self.window is None or not self.token:
            return
        try:
            info = self.window.evaluate_js(
                "({url: location.href, title: document.title})"
            ) or {}
        except Exception:  # noqa: BLE001 —— 记录失败不影响浏览
            return
        url = (info.get("url") or "").strip()
        if not url or url.startswith(("about:", "data:", "chrome://", "edge://")):
            return
        try:
            httpx.post(
                f"http://127.0.0.1:{self.port}/browser/history",
                json={"url": url, "title": (info.get("title") or "")[:200]},
                headers={"Authorization": f"Bearer {self.token}"},
                timeout=8,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"【浏览器】写历史失败：{exc}")

    # ── 截屏 ────────────────────────────────────────────────────

    def grab_region(self, rect: dict, css_width: int) -> str:
        """截客户区并按框选裁剪，返回临时 PNG 路径。"""
        from PIL import ImageGrab

        hwnd = int(self.window.native.Handle.ToInt64())
        client = wintypes.RECT()
        ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(client))
        origin = POINT(0, 0)
        ctypes.windll.user32.ClientToScreen(hwnd, ctypes.byref(origin))
        bbox = (origin.x, origin.y, origin.x + client.right, origin.y + client.bottom)
        image = ImageGrab.grab(bbox=bbox, all_screens=True)

        scale = image.width / max(1, css_width)
        x = int(rect.get("x", 0) * scale)
        y = int(rect.get("y", 0) * scale)
        w = int(rect.get("w", 0) * scale)
        h = int(rect.get("h", 0) * scale)
        left, top = max(0, x), max(0, y)
        right, bottom = min(image.width, x + w), min(image.height, y + h)
        if right - left < 4 or bottom - top < 4:
            raise ValueError("框选区域为空")

        path = os.path.join(os.environ.get("TEMP", "."), f"rn-shot-{uuid.uuid4().hex}.png")
        image.crop((left, top, right, bottom)).save(path, "PNG")
        return path


# 当前浏览器视图对象，供新窗口守卫判断「这个请求是不是我们子窗体发的」。
# 用可变容器持有，重建视图时只换内容，守卫函数只装一次。
_NEW_WINDOW_TARGET: dict = {"window": None}


def _install_new_window_guard(target) -> None:
    """接管浏览器子窗体的 `NewWindowRequested`，让新窗口就地打开。

    `target` 传 `None` 表示「先把守卫装上，窗口对象稍后登记」
    （必须在 `create_window` 之前装，见 `_create` 里的说明）。

    🔴 为什么不能直接改 `webview.settings['OPEN_EXTERNAL_LINKS_IN_BROWSER']`：
       pywebview 的 `EdgeChrome.on_new_window_request` 读的是这个**全局**设置，
       默认 True ⇒ 新窗口请求一律 `webbrowser.open`，点搜索结果就跳出系统浏览器。
       但全局改成 False 会连主窗口一起改：知识库的「网页」外链靠的正是这个行为，
       改完点一下就在主窗口里加载外部网页，应用界面直接没了。
       所以只接管浏览器子窗体这一路，主窗口走原逻辑。

    守卫装在类上（只装一次），窗口用 `_NEW_WINDOW_TARGET` 间接引用，
    视图重建时不需要重装。pywebview 升级导致方法名变动时静默跳过，
    最坏退回「弹系统浏览器」，不会影响浏览本身。
    """
    _NEW_WINDOW_TARGET["window"] = target
    try:
        from webview.platforms.edgechromium import EdgeChrome  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001 —— 换后端或改内部结构都会走到这
        logger.debug(f"【浏览器】新窗口守卫跳过：{exc}")
        return
    if getattr(EdgeChrome, "_rn_new_window_guard", False):
        return

    original = EdgeChrome.on_new_window_request

    def on_new_window_request(self, sender, args):  # noqa: ANN001 —— pywebview 回调
        if getattr(self, "pywebview_window", None) is not _NEW_WINDOW_TARGET["window"]:
            return original(self, sender, args)
        try:
            args.set_Handled(True)
            uri = str(args.get_Uri())
        except Exception:  # noqa: BLE001 —— pywebview 换 API 就退回原逻辑
            return original(self, sender, args)
        try:
            self.load_url(uri)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"【浏览器】原地打开新窗口失败：{exc}")
        return None

    EdgeChrome.on_new_window_request = on_new_window_request
    EdgeChrome._rn_new_window_guard = True  # type: ignore[attr-defined]
    logger.info("【浏览器】新窗口守卫已启用（子窗体原地打开）")


def _normalize_url(url: str) -> str:
    """补协议、去空白。只放行 http/https。"""
    text = (url or "").strip()
    if not text:
        return ""
    if not text.lower().startswith(("http://", "https://")):
        text = "https://" + text.lstrip("/")
    return text


def create_controller(port: int) -> BrowserHost:
    """启动器调用：创建一个绑定到当前进程的浏览器视图控制器。"""
    return BrowserHost(port)
