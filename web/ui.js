/* 通用请求与交互：API 地址、沙盘缩放/平移、弹窗拖拽。 */
(() => {
  "use strict";

  // 后端地址解析顺序：window.YL_API_BASE > URL 参数 ?api= > localStorage > 站点默认 > 同源。
  // 前后端分离部署时用站点默认值；本地/隧道同源部署保持空字符串。
  const REMOTE_DEFAULT_API = "https://recognized-running-marker-pointing.trycloudflare.com";
  const REMOTE_HOSTS = ["37m1rwwlqy9hm8wngb9.traesite.cn", "xiaoxin.traesite.cn"];

  function resolveApiBase() {
    if (window.YL_API_BASE) return window.YL_API_BASE;
    const trim = (v) => String(v || "").trim().replace(/\/+$/, "");
    try {
      const fromQuery = trim(new URLSearchParams(location.search).get("api"));
      if (fromQuery) {
        // 记住一次，后续同站访问无需再带参数
        try { localStorage.setItem("YL_API_BASE", fromQuery); } catch (e) { /* 隐私模式忽略 */ }
        return fromQuery;
      }
      const saved = trim(localStorage.getItem("YL_API_BASE"));
      if (saved) return saved;
    } catch (e) { /* 无 location / 被禁用时退到默认值 */ }
    if (typeof location !== "undefined" && REMOTE_HOSTS.includes(location.hostname)) {
      return REMOTE_DEFAULT_API;
    }
    return "";
  }

  window.YL_API_BASE = resolveApiBase();

  function apiUrl(path) {
    if (/^https?:\/\//i.test(path)) return path;
    const base = String(window.YL_API_BASE || "").replace(/\/+$/, "");
    return base + path;
  }

  function apiFetch(path, options) {
    return fetch(apiUrl(path), { credentials: "include", ...(options || {}) });
  }

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function viewTransform(state) {
    return `translate(${state.panX.toFixed(2)} ${state.panY.toFixed(2)}) `
      + `scale(${state.zoom.toFixed(4)})`;
  }

  function applyViewport(svg, state) {
    const g = svg.querySelector(".viewport");
    if (g) g.setAttribute("transform", viewTransform(state));
  }

  function bindMapZoom(svg, state, onChange) {
    if (!svg || svg.dataset.zoomBound) return;
    svg.dataset.zoomBound = "1";
    svg.style.touchAction = "none";
    let drag = null;
    let moved = 0;

    function toViewBox(clientX, clientY) {
      const rect = svg.getBoundingClientRect();
      const vb = svg.viewBox.baseVal;
      const scale = Math.min(rect.width / vb.width, rect.height / vb.height) || 1;
      const ox = (rect.width - vb.width * scale) / 2;
      const oy = (rect.height - vb.height * scale) / 2;
      return {
        x: (clientX - rect.left - ox) / scale,
        y: (clientY - rect.top - oy) / scale,
        scale,
      };
    }

    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const at = toViewBox(e.clientX, e.clientY);
      const factor = Math.exp(-e.deltaY * 0.0016);
      const next = clamp(state.zoom * factor, 0.55, 3.2);
      if (Math.abs(next - state.zoom) < 1e-4) return;
      // 以光标所在点为中心缩放：平移量按比例回算
      state.panX = at.x - (at.x - state.panX) * (next / state.zoom);
      state.panY = at.y - (at.y - state.panY) * (next / state.zoom);
      state.zoom = next;
      applyViewport(svg, state);
      if (onChange) onChange(state);
    }, { passive: false });

    svg.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest && e.target.closest(".node")) return;
      const at = toViewBox(e.clientX, e.clientY);
      drag = { x: e.clientX, y: e.clientY, panX: state.panX, panY: state.panY, scale: at.scale };
      moved = 0;
      svg.setPointerCapture?.(e.pointerId);
      svg.classList.add("panning");
    });

    svg.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const dx = (e.clientX - drag.x) / drag.scale;
      const dy = (e.clientY - drag.y) / drag.scale;
      moved = Math.max(moved, Math.hypot(dx, dy));
      state.panX = drag.panX + dx;
      state.panY = drag.panY + dy;
      applyViewport(svg, state);
    });

    const end = () => {
      if (!drag) return;
      drag = null;
      svg.classList.remove("panning");
      if (onChange) onChange(state);
    };
    svg.addEventListener("pointerup", end);
    svg.addEventListener("pointercancel", end);
    svg.addEventListener("pointerleave", end);

    // 拖拽超过阈值时吞掉随后的 click，避免误触据点筛选
    svg.addEventListener("click", (e) => {
      if (moved > 5) {
        e.stopPropagation();
        e.preventDefault();
        moved = 0;
      }
    }, true);

    svg.addEventListener("dblclick", (e) => {
      e.preventDefault();
      state.zoom = 1;
      state.panX = 0;
      state.panY = 0;
      applyViewport(svg, state);
      if (onChange) onChange(state);
    });
  }

  function makeDraggableElement(card, handleSel) {
    if (!card) return;
    const handle = card.querySelector(handleSel) || card;
    let drag = null;
    let ox = 0;
    let oy = 0;

    const reset = () => {
      ox = 0;
      oy = 0;
      card.style.transform = "";
      card.classList.remove("dragging");
    };
    card._ylResetDrag = reset;

    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || (e.target.closest && e.target.closest("button, a"))) return;
      drag = { x: e.clientX, y: e.clientY, ox, oy };
      handle.setPointerCapture?.(e.pointerId);
      card.classList.add("dragging");
      e.preventDefault();
    });

    handle.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const maxX = Math.max(80, window.innerWidth / 2 - 70);
      const maxY = Math.max(60, window.innerHeight / 2 - 50);
      ox = clamp(drag.ox + e.clientX - drag.x, -maxX, maxX);
      oy = clamp(drag.oy + e.clientY - drag.y, -maxY, maxY);
      card.style.transform = `translate(${ox}px, ${oy}px)`;
    });

    const end = () => {
      if (!drag) return;
      drag = null;
      card.classList.remove("dragging");
    };
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    handle.addEventListener("pointerleave", end);
  }

  function makeDraggable(overlayId, cardSel, handleSel) {
    const overlay = document.getElementById(overlayId);
    if (!overlay) return;
    const card = overlay.querySelector(cardSel);
    if (!card) return;
    makeDraggableElement(card, handleSel);
    overlay._ylResetDrag = card._ylResetDrag;
  }

  window.YLUI = { apiUrl, apiFetch, bindMapZoom, applyViewport, viewTransform, makeDraggable, makeDraggableElement, clamp };
})();
