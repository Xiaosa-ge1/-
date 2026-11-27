"""内置浏览器窗口：pywebview 第二窗口 + 注入式界面（2026-11-27）。

🔴 三条由批 0 实测得出的硬约束：
1. `text_select=True` 必须显式打开 —— pywebview 默认给整页注入 `user-select:none`，
   不打开的话 `getSelection()` 永远为空，选区浮条一辈子不出现。
2. 截屏必须用**客户区**坐标（`GetClientRect` + `ClientToScreen`），
   用窗口矩形会多出标题栏和边框。
3. 窗口必须 `show()` + `restore()`，隐藏主窗口不会把它自动带出来。

桥方法全部校验 nonce：网页自身的 JS 也能看到 `window.pywebview.api`，
没有 nonce 就能往用户笔记里写东西。
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
import uuid
from ctypes import wintypes

import httpx
import webview

from app.core.logger_handler import logger

BAR_HEIGHT = 38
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
    .bar{position:fixed;top:0;left:0;right:0;height:__BAR__px;display:flex;align-items:center;gap:4px;
      padding:0 8px;background:rgba(255,255,255,.97);border-bottom:1px solid #E8E8E4;
      box-shadow:0 1px 3px rgba(0,0,0,.06);pointer-events:auto}
    .bar button{border:0;background:transparent;height:26px;min-width:26px;padding:0 7px;border-radius:6px;
      font-size:12px;color:#3A3A38;cursor:pointer;line-height:26px}
    .bar button:hover{background:#F0F0EC}
    .bar .nav{font-size:15px;color:#5A5A56;width:26px;padding:0}
    .bar .addr{flex:1;height:26px;margin:0 4px;padding:0 10px;border:1px solid #E6E6E2;border-radius:13px;
      background:#F5F5F2;font-size:11.5px;color:#3C4043;outline:none;min-width:0}
    .bar .addr:focus{background:#fff;border-color:#1F6C9F}
    .bar .sep{width:1px;height:16px;background:#E8E8E4;margin:0 3px}
    .sel{position:fixed;display:flex;align-items:center;gap:1px;padding:3px;background:#fff;
      border:1px solid rgba(0,0,0,.08);border-radius:8px;box-shadow:0 10px 26px rgba(0,0,0,.18);
      pointer-events:auto;z-index:2147483646}
    .sel button{border:0;background:transparent;font-size:11.5px;color:#3A3A38;padding:5px 8px;
      border-radius:5px;cursor:pointer;white-space:nowrap}
    .sel button:hover{background:#F3F3EF}
    .sel .divider{width:1px;height:14px;background:#ECECE8;margin:0 2px}
    .panel{position:fixed;top:__TOPBAR__px;right:10px;width:326px;background:#fff;border:1px solid rgba(0,0,0,.08);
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

  // ── 顶栏 ──
  var bar = el('div', 'bar', '');
  bar.innerHTML = '<button class="nav" data-nav="back" title="后退">‹</button>'
    + '<button class="nav" data-nav="forward" title="前进">›</button>'
    + '<button class="nav" data-nav="reload" title="刷新">⟳</button>'
    + '<input class="addr" />'
    + '<span class="sep"></span>'
    + '<button data-act="note">笔记</button>'
    + '<button data-act="fragment">碎片</button>'
    + '<button data-act="kb">知识库</button>'
    + '<button data-act="shot">截屏</button>'
    + '<button data-act="panel">工具</button>';
  root.appendChild(bar);

  var addr = bar.querySelector('.addr');
  addr.value = location.href;
  addr.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      var value = addr.value.trim();
      if (!value) return;
      if (!/^https?:\/\//i.test(value)) value = 'https://' + value;
      location.href = value;
    }
  });
  bar.addEventListener('click', function (e) {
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
    if (name === 'shot') startShot();
    else if (name === 'panel') togglePanel();
    else savePage(name);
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

  panel.querySelector('[data-close]').addEventListener('click', function () { panel.classList.remove('show'); });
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
    """单例窗口。再次打开时复用，不叠一堆窗口。"""

    def __init__(self, port: int, token: str) -> None:
        self.port = port
        self.token = token
        self.nonce = uuid.uuid4().hex
        self.window = None
        self._lock = threading.Lock()

    def open(self, url: str) -> str:
        with self._lock:
            if self.window is not None:
                try:
                    self.window.load_url(url)
                    self.window.restore()
                    self.window.on_top = True
                    return "desktop"
                except Exception:  # noqa: BLE001 —— 旧窗口坏了就重建
                    self.window = None

            window = webview.create_window(
                "RAGNotebook 浏览器",
                url,
                js_api=BrowserBridge(self),
                width=1200,
                height=820,
                min_size=(900, 600),
                text_select=True,  # 🔴 不开这个整页不可选，选区浮条永远不出现
            )
            self.window = window
            window.events.loaded += self._on_loaded
            window.events.closed += self._on_closed
            window.show()
            window.restore()
            window.on_top = True
            try:
                window.native.Activate()
            except Exception:  # noqa: BLE001
                pass
            return "desktop"

    def _on_closed(self, *_args) -> None:
        self.window = None

    def _on_loaded(self, *_args) -> None:
        self.inject()

    def inject(self) -> None:
        if self.window is None:
            return
        script = (
            JS_TEMPLATE.replace("__NONCE__", self.nonce)
            .replace("__BAR__", str(BAR_HEIGHT))
            .replace("__TOPBAR__", str(BAR_HEIGHT + 6))
            .replace("__MAXTEXT__", str(MAX_TEXT))
        )
        try:
            self.window.evaluate_js(script)
        except Exception as exc:  # noqa: BLE001 —— 注入失败不崩窗口，用顶栏兜底
            logger.warning(f"【浏览器】注入失败：{exc}")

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


def open_browser_window(url: str, token: str, port: int) -> str:
    """启动器注册给后端的开门函数。"""
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    host = _HOSTS.get(port)
    if host is None or host.token != token:
        host = BrowserHost(port, token)
        _HOSTS[port] = host
    return host.open(url)


#: 进程内按端口缓存一个窗口实例
_HOSTS: dict[int, BrowserHost] = {}
