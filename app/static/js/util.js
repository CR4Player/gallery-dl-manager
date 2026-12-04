export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class" || k === "className") {
        node.className = v;
      } else if (k === "style" && typeof v === "object") {
        Object.assign(node.style, v);
      } else if (k === "dataset" && typeof v === "object") {
        Object.assign(node.dataset, v);
      } else if (k.startsWith("on") && typeof v === "function") {
        node.addEventListener(k.slice(2).toLowerCase(), v);
      } else if (v === true) {
        node.setAttribute(k, "");
      } else if (k in node && k !== "list" && k !== "form" && !k.startsWith("aria-") && !k.startsWith("data-")) {
        try {
          node[k] = v;
        } catch {
          node.setAttribute(k, String(v));
        }
      } else {
        node.setAttribute(k, String(v));
      }
    }
  }
  const append = (item) => {
    if (item === undefined || item === null || item === false) return;
    if (Array.isArray(item)) {
      item.forEach(append);
    } else if (item instanceof Node) {
      node.appendChild(item);
    } else {
      node.appendChild(document.createTextNode(String(item)));
    }
  };
  children.forEach(append);
  return node;
}

export function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function fmtTimeShort(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtDuration(sec) {
  if (sec === undefined || sec === null || Number.isNaN(Number(sec))) return "—";
  const s = Math.max(0, Math.round(Number(sec)));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  if (m < 60) return `${m}m ${rem}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

export function fmtBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(units.length - 1, Math.max(0, Math.floor(Math.log(n) / Math.log(1024))));
  const val = n / Math.pow(1024, idx);
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

export function relTime(iso) {
  if (!iso) return "—";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return String(iso);
  const diff = Math.round((t - Date.now()) / 1000);
  const abs = Math.abs(diff);
  if (abs < 60) return diff >= 0 ? `${abs} 秒后` : `${abs} 秒前`;
  const m = Math.round(abs / 60);
  if (m < 60) return diff >= 0 ? `${m} 分钟后` : `${m} 分钟前`;
  const h = Math.round(m / 60);
  if (h < 24) return diff >= 0 ? `${h} 小时后` : `${h} 小时前`;
  const d = Math.round(h / 24);
  return diff >= 0 ? `${d} 天后` : `${d} 天前`;
}

export const RUN_STATUS_META = {
  queued: { label: "排队中", cls: "info" },
  running: { label: "运行中", cls: "info" },
  success: { label: "成功", cls: "ok" },
  partial: { label: "部分失败", cls: "warn" },
  auth_error: { label: "认证失效", cls: "err" },
  failed: { label: "失败", cls: "err" },
  canceled: { label: "已中止", cls: "neutral" },
  cancelled: { label: "已中止", cls: "neutral" },
};

export function statusBadge(status) {
  const meta = RUN_STATUS_META[status] || { label: status || "未知", cls: "neutral" };
  return el("span", { class: `status-pill ${meta.cls}` }, meta.label);
}

export const HEALTH_META = {
  ok: { label: "有效", cls: "ok" },
  warn: { label: "需留意", cls: "warn" },
  error: { label: "已失效", cls: "err" },
  unknown: { label: "未配置", cls: "neutral" },
};

export function healthBadge(health, textOverride = "") {
  const meta = HEALTH_META[health] || HEALTH_META.unknown;
  return el("span", { class: `status-pill ${meta.cls}` }, textOverride || meta.label);
}

function syncToastPopover(root) {
  if (!root || typeof root.showPopover !== "function") return;
  const hasToasts = root.childElementCount > 0;
  try {
    if (hasToasts && !root.matches(":popover-open")) {
      root.showPopover();
    } else if (!hasToasts && root.matches(":popover-open")) {
      root.hidePopover();
    }
  } catch {
    // Fallback gracefully if Top Layer popover promotion is unavailable
  }
}

function announceToast(message) {
  if (typeof document.ariaNotify === "function") {
    try {
      document.ariaNotify(String(message || ""));
      return;
    } catch {
      // Fallback to live region below
    }
  }
  const live = document.getElementById("toast-sr-live");
  if (!live) return;
  live.textContent = "";
  requestAnimationFrame(() => {
    live.textContent = String(message || "");
  });
}

export function toast(message, variant = "info", duration = 3400) {
  const root = document.getElementById("toast-root") || document.getElementById("toast-region");
  if (!root) return;
  const isDanger = variant === "danger" || variant === "err";
  const isOk = variant === "ok" || variant === "success";
  const toneClass = isDanger ? " danger" : isOk ? " ok" : "";

  let timer = null;
  let remaining = duration;
  let startedAt = 0;

  const dismiss = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    if (node.dataset.closing === "1") return;
    node.dataset.closing = "1";
    node.style.opacity = "0";
    node.style.transform = "translateY(6px)";
    node.style.transition = "opacity 160ms ease, transform 160ms ease";
    setTimeout(() => {
      node.remove();
      syncToastPopover(root);
    }, 180);
  };

  const pauseTimer = () => {
    if (!timer) return;
    clearTimeout(timer);
    timer = null;
    remaining = Math.max(400, remaining - (Date.now() - startedAt));
  };

  const startTimer = () => {
    if (timer || remaining <= 0) return;
    startedAt = Date.now();
    timer = setTimeout(() => {
      timer = null;
      if (node.matches(":hover") || node.contains(document.activeElement)) return;
      dismiss();
    }, remaining);
  };

  const closeBtn = el(
    "button",
    {
      type: "button",
      class: "fl-toast-close",
      "aria-label": "关闭通知",
      onClick: dismiss,
    },
    "×"
  );

  const node = el(
    "div",
    {
      class: `fl-toast${toneClass}`,
      role: isDanger ? "alert" : "status",
      onMouseenter: pauseTimer,
      onMouseleave: startTimer,
      onFocusin: pauseTimer,
      onFocusout: () => {
        requestAnimationFrame(() => {
          if (!node.contains(document.activeElement)) startTimer();
        });
      },
    },
    el("span", { class: "fl-toast-text" }, message),
    closeBtn
  );

  root.appendChild(node);
  syncToastPopover(root);
  announceToast(message);
  startTimer();
}

let activeConfirmCleanup = null;
let pendingAnchorRestore = null;

function flushPendingAnchorRestore() {
  if (!pendingAnchorRestore) return;
  const fn = pendingAnchorRestore;
  pendingAnchorRestore = null;
  fn();
}

function positionConfirmPopoverFallback(popEl, triggerEl) {
  if (!popEl || !triggerEl) return;
  popEl.style.position = "";
  popEl.style.insetBlockStart = "";
  popEl.style.insetBlockEnd = "";
  popEl.style.insetInlineStart = "";
  popEl.style.insetInlineEnd = "";
  popEl.style.margin = "";

  const supportsAnchor =
    typeof CSS !== "undefined" &&
    typeof CSS.supports === "function" &&
    CSS.supports("position-area", "block-end") &&
    CSS.supports("anchor-name", "--a");

  requestAnimationFrame(() => {
    const pr = popEl.getBoundingClientRect();
    const tr = triggerEl.getBoundingClientRect();
    const clipped =
      pr.right > window.innerWidth - 8 ||
      pr.left < 8 ||
      pr.bottom > window.innerHeight - 8 ||
      pr.top < 8;
    const unanchoredTopLeft = pr.left <= 24 && tr.left > 160;
    if (!supportsAnchor || clipped || unanchoredTopLeft) {
      const gap = 8;
      const spaceBelow = window.innerHeight - tr.bottom - gap - 8;
      const spaceAbove = tr.top - gap - 8;
      const placeAbove = spaceBelow < pr.height && spaceAbove > spaceBelow;
      const top = placeAbove
        ? Math.max(8, tr.top - gap - pr.height)
        : Math.min(tr.bottom + gap, Math.max(8, window.innerHeight - pr.height - 8));
      const preferRightAlign = tr.right >= pr.width + 8;
      const left = preferRightAlign
        ? Math.max(8, Math.min(tr.right - pr.width, window.innerWidth - pr.width - 8))
        : Math.max(8, Math.min(tr.left, window.innerWidth - pr.width - 8));

      popEl.style.position = "fixed";
      popEl.style.margin = "0";
      popEl.style.insetBlockStart = `${Math.round(top)}px`;
      popEl.style.insetInlineStart = `${Math.round(left)}px`;
      popEl.style.insetInlineEnd = "auto";
      popEl.style.insetBlockEnd = "auto";
    }
  });
}

export function confirmModal({
  title = "确认操作",
  message = "确定继续吗？",
  okText = "确定",
  cancelText = "取消",
  danger = false,
  anchor = null,
} = {}) {
  const candidateAnchor =
    anchor instanceof HTMLElement && anchor.isConnected
      ? anchor
      : document.activeElement instanceof HTMLElement &&
          document.activeElement.matches("button, a, [role='button'], [role='switch']") &&
          document.activeElement.isConnected
        ? document.activeElement
        : null;

  const pop = document.getElementById("confirm-popover");
  if (candidateAnchor && pop && typeof pop.showPopover === "function") {
    if (activeConfirmCleanup) {
      activeConfirmCleanup(false);
    }
    flushPendingAnchorRestore();

    const titleEl = document.getElementById("confirm-popover-title");
    const msgEl = document.getElementById("confirm-popover-message");
    const okBtn = document.getElementById("confirm-popover-ok");
    const cancelBtn = document.getElementById("confirm-popover-cancel");

    titleEl.textContent = title;
    msgEl.textContent = message;
    okBtn.textContent = okText;
    okBtn.className = danger ? "fl-btn danger sm" : "fl-btn accent sm";
    cancelBtn.textContent = cancelText;
    pop.classList.toggle("is-danger", Boolean(danger));

    const prevAnchorName = candidateAnchor.style.anchorName || "";
    candidateAnchor.style.anchorName = "--gdl-confirm-anchor";

    return new Promise((resolve) => {
      let settled = false;
      const finish = (accepted) => {
        if (settled) return;
        settled = true;
        activeConfirmCleanup = null;
        pop.removeEventListener("toggle", onToggle);
        okBtn.removeEventListener("click", onOk);
        cancelBtn.removeEventListener("click", onCancel);
        try {
          if (pop.matches(":popover-open")) {
            pop.hidePopover();
          }
        } catch {
          // Ignore if already closed
        }
        // Delay clearing anchorName until the 140ms exit fade-out finishes so the popover stays tethered.
        let restored = false;
        const restoreAnchor = () => {
          if (restored) return;
          restored = true;
          clearTimeout(restoreTimer);
          if (candidateAnchor.isConnected && candidateAnchor.style.anchorName === "--gdl-confirm-anchor") {
            candidateAnchor.style.anchorName = prevAnchorName;
          }
        };
        const restoreTimer = setTimeout(() => {
          if (pendingAnchorRestore === restoreAnchor) pendingAnchorRestore = null;
          restoreAnchor();
        }, 200);
        pendingAnchorRestore = restoreAnchor;
        if (!accepted && candidateAnchor.isConnected) {
          try {
            candidateAnchor.focus({ preventScroll: true });
          } catch {
            // Ignore focus error
          }
        }
        resolve(accepted);
      };

      const onOk = () => finish(true);
      const onCancel = () => finish(false);
      const onToggle = (e) => {
        if (e.newState === "closed") {
          finish(false);
        }
      };

      activeConfirmCleanup = finish;
      okBtn.addEventListener("click", onOk);
      cancelBtn.addEventListener("click", onCancel);
      pop.addEventListener("toggle", onToggle);

      try {
        pop.showPopover();
        positionConfirmPopoverFallback(pop, candidateAnchor);
        requestAnimationFrame(() => cancelBtn.focus({ preventScroll: true }));
      } catch {
        finish(false);
      }
    });
  }

  const dlg = document.getElementById("confirm-dialog");
  const titleEl = document.getElementById("confirm-dialog-title");
  const msgEl = document.getElementById("confirm-dialog-message");
  const okBtn = document.getElementById("confirm-dialog-ok");
  if (!dlg || typeof dlg.showModal !== "function") {
    return Promise.resolve(window.confirm(message));
  }
  titleEl.textContent = title;
  msgEl.textContent = message;
  okBtn.textContent = okText;
  okBtn.className = danger ? "fl-btn danger" : "fl-btn accent";

  return new Promise((resolve) => {
    const onClose = () => {
      dlg.removeEventListener("close", onClose);
      resolve(dlg.returnValue === "confirm");
    };
    dlg.addEventListener("close", onClose);
    dlg.returnValue = "cancel";
    dlg.showModal();
  });
}

export async function copyText(text, successMsg = "已复制到剪贴板") {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      toast(successMsg);
      return true;
    }
    throw new Error("clipboard unavailable");
  } catch {
    const host = document.querySelector("dialog[open]") || document.body;
    const ta = el("textarea", {
      value: text,
      readonly: true,
      style: { position: "fixed", insetBlockStart: "0", insetInlineStart: "0", opacity: "0", pointerEvents: "none" },
    });
    host.appendChild(ta);
    ta.focus({ preventScroll: true });
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    if (ok) {
      toast(successMsg);
    } else {
      toast("复制失败：当前环境不允许自动写入剪贴板，请手动选择文本复制", "danger");
    }
    return ok;
  }
}

export function positionPopoverFallback(popEl, triggerEl) {
  if (!popEl || !triggerEl) return;
  popEl.style.position = "";
  popEl.style.insetBlockStart = "";
  popEl.style.insetInlineStart = "";
  popEl.style.insetInlineEnd = "";
  popEl.style.insetBlockEnd = "";
  popEl.style.margin = "";

  requestAnimationFrame(() => {
    const pr = popEl.getBoundingClientRect();
    const tr = triggerEl.getBoundingClientRect();
    const offscreen = pr.right > window.innerWidth - 6 || pr.bottom > window.innerHeight - 6;
    const pinnedTopLeft = pr.left <= 24 && tr.left > 160;
    if (offscreen || pinnedTopLeft || !CSS.supports("position-area", "block-end")) {
      const top = Math.min(tr.bottom + 8, Math.max(8, window.innerHeight - pr.height - 8));
      const right = Math.max(8, window.innerWidth - tr.right);
      popEl.style.position = "fixed";
      popEl.style.margin = "0";
      popEl.style.insetBlockStart = `${Math.round(top)}px`;
      popEl.style.insetInlineEnd = `${Math.round(right)}px`;
      popEl.style.insetInlineStart = "auto";
    }
  });
}

/**
 * Site catalog (labels + domains + aliases) lives on the backend only.
 * `GET /api/site-schemas` publishes it; we cache one copy per page load so
 * every label lookup and URL sniff uses the same source as the server.
 */
const SITE_CATALOG_ENDPOINT = "/api/site-schemas";
const SITE_CATALOG_TTL_MS = 10 * 60 * 1000;

let siteCatalog = null;
let siteCatalogLoadedAt = 0;
let siteCatalogInflight = null;

// Enough to render the very first paint before the catalog resolves; the
// authoritative list always replaces this once `ensureSiteCatalog()` settles.
const BOOTSTRAP_SITES = {
  twitter: { label: "Twitter / X", domains: ["twitter.com", "x.com"] },
  pixiv: { label: "Pixiv", domains: ["pixiv.net"] },
  bluesky: { label: "Bluesky", domains: ["bsky.app"] },
};

function normalizeCatalog(payload) {
  const raw = payload && typeof payload === "object" ? payload.catalog : null;
  if (!raw || typeof raw !== "object") return null;
  const out = {};
  for (const [key, entry] of Object.entries(raw)) {
    if (!entry || typeof entry !== "object") continue;
    const domains = Array.isArray(entry.domains) ? entry.domains.filter((d) => typeof d === "string" && d) : [];
    const aliases = Array.isArray(entry.aliases) ? entry.aliases.filter((a) => typeof a === "string" && a) : [];
    out[key] = {
      label: typeof entry.label === "string" && entry.label ? entry.label : key,
      domains,
      aliases,
    };
  }
  return Object.keys(out).length ? out : null;
}

/**
 * Load the site catalog once; concurrent callers share the same request.
 * Failures fall back to the bootstrap subset so the UI still renders offline.
 */
export async function ensureSiteCatalog() {
  if (siteCatalog && Date.now() - siteCatalogLoadedAt < SITE_CATALOG_TTL_MS) {
    return siteCatalog;
  }
  if (!siteCatalogInflight) {
    siteCatalogInflight = (async () => {
      try {
        const res = await fetch(SITE_CATALOG_ENDPOINT, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const parsed = normalizeCatalog(await res.json());
        if (parsed) {
          siteCatalog = parsed;
          siteCatalogLoadedAt = Date.now();
        }
      } catch {
        // Keep whatever we already have (possibly the bootstrap subset).
      } finally {
        siteCatalogInflight = null;
      }
      return siteCatalog;
    })();
  }
  const loaded = await siteCatalogInflight;
  return loaded || BOOTSTRAP_SITES;
}

function currentCatalog() {
  return siteCatalog || BOOTSTRAP_SITES;
}

/** site key -> display label. Unknown keys render as-is. */
export function siteLabel(site, fallback = "") {
  const key = String(site || "").trim().toLowerCase();
  if (!key) return fallback;
  return currentCatalog()[key]?.label || fallback || key;
}

/** site key -> domains (empty array when the site is unknown). */
export function siteDomains(site) {
  const key = String(site || "").trim().toLowerCase();
  if (!key) return [];
  return currentCatalog()[key]?.domains || [];
}

/** Canonical key for an extractor alias (`x` -> `twitter`, `e926` -> `e621`). */
export function canonicalSite(site) {
  const key = String(site || "").trim().toLowerCase();
  if (!key) return "";
  for (const [canonical, entry] of Object.entries(currentCatalog())) {
    if (canonical === key || entry.aliases.includes(key)) return canonical;
  }
  return key;
}

/** All canonical site keys currently known. */
export function siteCatalogKeys() {
  return Object.keys(currentCatalog());
}

/** True when the site has a catalog entry (i.e. a real label/domain set). */
export function isKnownSite(site) {
  const key = canonicalSite(site);
  return Boolean(key && Object.prototype.hasOwnProperty.call(currentCatalog(), key));
}

export function detectSiteFromUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") return "";
  let host = "";
  try {
    const normalized = /^https?:\/\//i.test(rawUrl.trim()) ? rawUrl.trim() : `https://${rawUrl.trim()}`;
    host = new URL(normalized).hostname.toLowerCase();
  } catch {
    return "";
  }
  if (!host) return "";
  for (const [site, entry] of Object.entries(currentCatalog())) {
    if (entry.domains.some((d) => host === d || host.endsWith(`.${d}`))) {
      return site;
    }
  }
  return "";
}

export function debounce(fn, wait = 250) {
  let t = null;
  const debounced = (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), wait);
  };
  debounced.cancel = () => {
    clearTimeout(t);
    t = null;
  };
  return debounced;
}
