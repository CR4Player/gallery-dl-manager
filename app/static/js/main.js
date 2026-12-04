import { api } from "./api.js";
import { events } from "./events.js";
import { el, toast, confirmModal, positionPopoverFallback, siteLabel, ensureSiteCatalog, debounce } from "./util.js";
import { icon } from "./icons.js";
import { emptyState } from "./ui.js";
import { startRouter, navigate, parseHash } from "./router.js";
import { openDownloadDrawer } from "./components/new-download.js";

import { renderActivity } from "./views/activity.js";
import { renderTasks } from "./views/tasks.js";
import { renderTaskDetail } from "./views/task-detail.js";
import { renderRuns } from "./views/runs.js";
import { renderSites } from "./views/sites.js";
import { renderSiteDetail } from "./views/site-detail.js";
import { renderTwitterSyncStats } from "./views/twitter-sync.js";
import { renderSettings } from "./views/settings.js";

const VIEWS = {
  activity: renderActivity,
  tasks: renderTasks,
  "task-detail": renderTaskDetail,
  runs: renderRuns,
  sites: renderSites,
  "site-detail": renderSiteDetail,
  "twitter-sync": renderTwitterSyncStats,
  settings: renderSettings,
};

let activeCleanup = null;
let alertsState = { items: [], unread_count: 0 };
let authDisabled = true;
let navSeq = 0;

function initThemeControls() {
  const group = document.getElementById("theme-switcher");
  if (!group) return;
  const buttons = [...group.querySelectorAll("button[data-theme]")];
  const meta = document.querySelector('meta[name="color-scheme"]');

  const applyTheme = (mode) => {
    const val = mode === "light" || mode === "dark" ? mode : "system";
    const resolved = val === "system" ? "light dark" : val;
    if (meta) meta.content = resolved;
    document.documentElement.style.colorScheme = resolved;
    for (const btn of buttons) {
      btn.setAttribute("aria-pressed", String(btn.dataset.theme === val));
    }
    window.dispatchEvent(new CustomEvent("gdl-theme-change", { detail: { mode: val } }));
  };

  const urlTheme = new URLSearchParams(location.search).get("theme");
  const validUrlTheme = urlTheme === "light" || urlTheme === "dark" || urlTheme === "system" ? urlTheme : null;
  const saved = validUrlTheme || localStorage.getItem("gdl-theme") || "system";
  applyTheme(saved);

  for (const btn of buttons) {
    btn.addEventListener("click", () => {
      const next = btn.dataset.theme || "system";
      localStorage.setItem("gdl-theme", next);
      applyTheme(next);
    });
  }
}

function initNavCollapse() {
  const shell = document.getElementById("fl-shell");
  const toggleBtn = document.getElementById("fl-pane-toggle");
  if (!shell || !toggleBtn) return;

  const saved = localStorage.getItem("gdl-nav-collapsed") === "1";
  if (saved) {
    shell.dataset.collapsed = "1";
    toggleBtn.setAttribute("aria-expanded", "false");
  }

  toggleBtn.addEventListener("click", () => {
    const next = shell.dataset.collapsed !== "1";
    if (next) {
      shell.dataset.collapsed = "1";
      localStorage.setItem("gdl-nav-collapsed", "1");
    } else {
      delete shell.dataset.collapsed;
      localStorage.removeItem("gdl-nav-collapsed");
    }
    toggleBtn.setAttribute("aria-expanded", String(!next));
  });
}

function updateNavActive(navName) {
  document.querySelectorAll("[data-nav]").forEach((node) => {
    const matched = node.dataset.nav === navName;
    if (matched) {
      node.setAttribute("aria-current", "page");
    } else {
      node.removeAttribute("aria-current");
    }
  });
}

function renderSchedulerPill(paused, runningCount = 0, queuedCount = 0) {
  const pill = document.getElementById("scheduler-pill");
  const text = document.getElementById("scheduler-pill-text");
  if (!pill || !text) return;
  pill.dataset.paused = paused ? "1" : "0";
  pill.classList.toggle("paused", Boolean(paused));
  pill.classList.toggle("running", !paused);
  if (paused) {
    text.textContent = "调度已暂停";
  } else if (runningCount > 0 || queuedCount > 0) {
    text.textContent = `运行中 ${runningCount} · 排队 ${queuedCount}`;
  } else {
    text.textContent = "调度运行中";
  }
}

async function refreshHealthAndTasksBadge() {
  try {
    const [health, tasksRes] = await Promise.all([
      api.get("/health", { noAuthRedirect: true }),
      api.get("/api/tasks").catch(() => null),
    ]);
    const verLine = document.getElementById("version-line");
    if (verLine && health?.versions) {
      const gdl = health.versions.gallery_dl || "unknown";
      const exif = health.versions.exiftool || "unknown";
      verLine.textContent = `gallery-dl ${gdl} · exiftool ${exif}`;
    }
    renderSchedulerPill(health?.scheduler_paused, health?.running_count, health?.queued_count);

    const badge = document.getElementById("nav-badge-tasks");
    if (badge && tasksRes) {
      const list = tasksRes.tasks || tasksRes.items || (Array.isArray(tasksRes) ? tasksRes : []);
      const enabledCount = list.filter((t) => t.enabled).length;
      if (list.length > 0) {
        badge.textContent = String(enabledCount);
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    }
  } catch {
    // Ignore transient health errors; views will report actionable failures.
  }
}

function resolveAlertAction(alert) {
  if (!alert) return null;
  if (alert.action?.route) return alert.action;
  const firstSite = alert.site || (Array.isArray(alert.sites) ? alert.sites[0] : "");
  if (alert.status === "auth_error" && firstSite) {
    return {
      label: `更新 ${siteLabel(firstSite)} 凭据`,
      route: `#site/${encodeURIComponent(firstSite)}`,
    };
  }
  if (alert.target_view === "notifications") {
    return { label: "检查通知配置", route: "#settings/notifications" };
  }
  if (alert.run_id) {
    return { label: "查看日志", route: `#runs/${alert.run_id}` };
  }
  if (firstSite) {
    return { label: "查看站点", route: `#site/${encodeURIComponent(firstSite)}` };
  }
  if (alert.task_id) {
    return { label: "查看任务", route: `#task/${alert.task_id}` };
  }
  return null;
}

function renderAlertsUI() {
  const badge = document.getElementById("alerts-unread-badge");
  const countText = document.getElementById("alerts-pop-count");
  const listEl = document.getElementById("alerts-pop-list");
  if (!listEl) return;

  const items = alertsState.items || [];
  const unread = alertsState.unread_count ?? items.filter((a) => !a.read_at && !a.read).length;

  if (badge) {
    badge.textContent = String(unread);
    badge.classList.toggle("hidden", unread <= 0);
  }
  if (countText) {
    countText.textContent = unread > 0 ? ` (${unread} 条未读)` : ` (${items.length} 条)`;
  }

  listEl.innerHTML = "";
  if (!items.length) {
    listEl.appendChild(emptyState("暂无异常与通知记录", "bell"));
    return;
  }

  for (const a of items) {
    const isUnread = !a.read_at && !a.read;
    const st = a.status || a.severity || a.level || "";
    const severityCls =
      st === "auth_error" || st === "failed" || st === "error"
        ? "err"
        : st === "partial" || st === "warn" || st === "warning"
          ? "warn"
          : "info";
    const severityLabel =
      st === "auth_error"
        ? "认证失效"
        : st === "partial"
          ? "部分失败"
          : severityCls === "err"
            ? "异常"
            : severityCls === "warn"
              ? "警告"
              : "提示";
    const act = resolveAlertAction(a);
    const siteName = a.site || (Array.isArray(a.sites) ? a.sites[0] : "");
    const siteLabelText = siteName ? siteLabel(siteName) : "";

    const row = el(
      "div",
      { class: `fl-alert-card${isUnread ? " unread" : ""}` },
      el(
        "div",
        { class: "alert-card-head" },
        el(
          "div",
          { class: "alert-main" },
          el("span", { class: `health-dot ${severityCls === "err" ? "error" : severityCls === "warn" ? "warn" : "ok"}`, style: { marginTop: "6px" } }),
          el(
            "div",
            { class: "alert-body" },
            el(
              "div",
              { class: "row-actions xs-gap" },
              el("span", { class: `fl-badge ${severityCls}` }, severityLabel),
              el("strong", { class: "alert-title" }, a.title || (siteLabelText ? `${siteLabelText} 异常` : "系统通知"))
            ),
            a.detail || a.message ? el("div", { class: "alert-detail" }, a.detail || a.message) : null
          )
        ),
        el("button", {
          type: "button",
          class: "fl-icon-btn alert-dismiss-btn",
          title: "删除此通知",
          "aria-label": "删除此通知",
          onClick: async (e) => {
            e.stopPropagation();
            try {
              await api.post("/api/alerts/clear", { alert_key: a.alert_key || a.key || a.id });
              await refreshAlerts();
            } catch (err) {
              toast(`删除通知失败：${err.message}`, "danger");
            }
          },
        }, icon("x", 13))
      ),
      act
        ? el(
            "div",
            { class: "alert-card-foot" },
            el("button", {
              type: "button",
              class: `fl-btn xs${severityCls === "err" ? " danger" : ""}`,
              onClick: async () => {
                if (isUnread) {
                  await api.post("/api/alerts/read", { alert_key: a.alert_key || a.key || a.id }).catch(() => {});
                }
                document.getElementById("alerts-popover")?.hidePopover?.();
                navigate(act.route);
              },
            }, el("span", null, act.label))
          )
        : null
    );
    listEl.appendChild(row);
  }
}

async function refreshAlerts() {
  try {
    const res = await api.get("/api/alerts");
    alertsState = {
      items: res?.items || res?.alerts || [],
      unread_count: res?.unread_count ?? 0,
    };
    renderAlertsUI();
  } catch {
    // Non-fatal
  }
}

function initHeaderActions() {
  const schedBtn = document.getElementById("scheduler-pill");
  schedBtn?.addEventListener("click", async () => {
    const isPaused = schedBtn.dataset.paused === "1";
    const ok = await confirmModal({
      title: isPaused ? "恢复全局自动调度" : "暂停全局自动调度",
      message: isPaused
        ? "恢复后，所有已启用的定时任务将按 Cron 表达式继续自动触发。"
        : "暂停后，新触发的定时任务将跳过执行（正在运行中的任务和手动即时下载不受影响）。",
      okText: isPaused ? "恢复调度" : "暂停调度",
      danger: !isPaused,
      anchor: schedBtn,
    });
    if (!ok) return;
    try {
      await api.post(isPaused ? "/api/scheduler/resume" : "/api/scheduler/pause", {});
      toast(isPaused ? "全局自动调度已恢复" : "全局自动调度已暂停", "ok");
      await refreshHealthAndTasksBadge();
    } catch (err) {
      toast(`操作失败：${err.message}`, "danger");
    }
  });

  const bellBtn = document.getElementById("alerts-bell-btn");
  const popEl = document.getElementById("alerts-popover");
  if (popEl && bellBtn) {
    popEl.addEventListener("toggle", (e) => {
      if (e.newState === "open") {
        refreshAlerts();
        positionPopoverFallback(popEl, bellBtn);
      }
    });
  }

  document.getElementById("alerts-read-all-btn")?.addEventListener("click", async () => {
    await api.post("/api/alerts/read", { all: true }).catch(() => {});
    await refreshAlerts();
  });

  document.getElementById("alerts-clear-all-btn")?.addEventListener("click", async () => {
    await api.post("/api/alerts/clear", { all: true }).catch(() => {});
    await refreshAlerts();
  });

  document.getElementById("logout-btn")?.addEventListener("click", async () => {
    try {
      await api.post("/api/auth/logout", {});
    } catch {
      // ignore
    }
    location.replace("/login");
  });
}

let activeAbort = null;

/**
 * Mount a route into a fresh per-navigation root (`.fl-route`, display: contents).
 *
 * Views write into the `container` they receive. Once the user navigates away, that root is
 * detached from #app-main, so a stale render finishing late only touches a detached node and can
 * no longer overwrite the page that replaced it (F-H1). Views also get `ctx.isStale()` and
 * `ctx.signal` to skip side effects and abort fetches, and `ctx.remount()` to re-render
 * themselves through this function so the old instance is always cleaned up (F-M3).
 */
async function mountRoute(route, { keepScroll = false } = {}) {
  const main = document.getElementById("app-main");
  if (!main) return;
  const seq = ++navSeq;
  updateNavActive(route.nav);

  const savedScroll = keepScroll ? { main: main.scrollTop, win: window.scrollY } : null;

  activeAbort?.abort();
  const abort = new AbortController();
  activeAbort = abort;

  if (typeof activeCleanup === "function") {
    try {
      activeCleanup();
    } catch {
      // ignore cleanup error
    }
    activeCleanup = null;
  }

  const renderer = VIEWS[route.view] || renderActivity;
  const root = el("div", { class: "fl-route" });
  root.appendChild(
    el(
      "div",
      { class: "fl-infobar" },
      el("span", { class: "infobar-icon" }, el("span", { class: "spinner" })),
      el("div", { class: "infobar-body" }, "正在载入页面内容…")
    )
  );
  if (keepScroll) {
    // Keep the old page's height while re-rendering so the scroll position can be restored.
    // (Set on <main>: the display: contents root has no box of its own.)
    main.style.minBlockSize = `${main.scrollHeight}px`;
  }
  if (!keepScroll) main.style.minBlockSize = "";
  main.replaceChildren(root);
  if (!keepScroll) {
    main.scrollTo?.(0, 0);
    window.scrollTo?.(0, 0);
  }

  const isStale = () => seq !== navSeq;
  try {
    const cleanup = await renderer(root, route, {
      refreshHeader: async () => {
        await Promise.all([refreshHealthAndTasksBadge(), refreshAlerts()]);
      },
      openNewDownload: openDownloadDrawer,
      authDisabled: () => authDisabled,
      isStale,
      signal: abort.signal,
      remount: () => {
        if (!isStale()) return mountRoute(parseHash(location.hash), { keepScroll: true });
        return Promise.resolve();
      },
    });
    if (isStale()) {
      if (typeof cleanup === "function") {
        try {
          cleanup();
        } catch {
          // ignore stale cleanup error
        }
      }
      return;
    }
    activeCleanup = typeof cleanup === "function" ? cleanup : null;
    if (savedScroll) {
      main.style.minBlockSize = "";
      main.scrollTop = savedScroll.main;
      window.scrollTo?.(0, savedScroll.win);
    } else {
      main.focus({ preventScroll: true });
    }
  } catch (err) {
    if (isStale()) return;
    main.style.minBlockSize = "";
    root.replaceChildren(
      el(
        "div",
        { class: "fl-infobar danger" },
        el("span", { class: "infobar-icon" }, icon("x-circle", 16)),
        el(
          "div",
          { class: "infobar-body" },
          el("strong", null, "页面加载失败"),
          el("span", null, err?.message || "未知错误")
        ),
        el("div", { class: "infobar-actions" },
          el("button", {
            type: "button",
            class: "fl-btn sm",
            onClick: () => mountRoute(parseHash(location.hash)),
          }, "重试")
        )
      )
    );
  }
}

async function bootstrap() {
  initThemeControls();
  initNavCollapse();
  initHeaderActions();

  try {
    const status = await api.get("/api/auth/status", { noAuthRedirect: true });
    authDisabled = Boolean(status?.auth_disabled);
    if (!authDisabled && !status?.authenticated) {
      location.replace(status?.configured ? "/login" : "/setup");
      return;
    }
    document.getElementById("logout-btn")?.classList.toggle("hidden", authDisabled);
  } catch {
    // Allow fallback views to surface backend connection issues if /api/auth/status fails.
  }

  events.start();
  const debouncedRefreshHeader = debounce(() => refreshHealthAndTasksBadge(), 400);
  events.on("scheduler", () => debouncedRefreshHeader());
  events.on("run_queued", () => debouncedRefreshHeader());
  events.on("run_started", () => debouncedRefreshHeader());
  events.on("run_finished", () => {
    debouncedRefreshHeader();
    refreshAlerts();
  });
  events.on("tasks_changed", () => debouncedRefreshHeader());
  events.on("alerts_changed", () => refreshAlerts());

  await Promise.all([ensureSiteCatalog(), refreshHealthAndTasksBadge(), refreshAlerts()]);
  startRouter(mountRoute);
}

bootstrap();
