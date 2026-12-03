import { api } from "../api.js";
import { events } from "../events.js";
import {
  el,
  toast,
  confirmModal,
  statusBadge,
  healthBadge,
  fmtTimeShort,
  fmtDuration,
  relTime,
  debounce,
  SITE_LABELS,
} from "../util.js";
import { navigate } from "../router.js";
import { pageHead, cardHead, statCard, infoBar, emptyState } from "../ui.js";
import { icon } from "../icons.js";

export async function renderActivity(container, _route, ctx) {
  let destroyed = false;
  // Gone once cleaned up, or once the router has moved on (cleanup only arrives after render returns).
  const isGone = () => destroyed || Boolean(ctx?.isStale?.());

  // Only the latest load may render; an older, slower response must not replace a newer page (F-M8).
  let loadSeq = 0;

  async function loadAndRender() {
    const myLoad = ++loadSeq;
    const [dash, healthRes, sitesRes] = await Promise.all([
      api.get("/api/dashboard"),
      api.get("/health", { noAuthRedirect: true }).catch(() => null),
      api.get("/api/sites/health").catch(() => null),
    ]);
    if (isGone() || myLoad !== loadSeq) return;

    const stats = dash?.stats || {};
    const activeRuns = Array.isArray(dash?.active_runs) ? dash.active_runs : [];
    const recentRuns = Array.isArray(dash?.recent_runs) ? dash.recent_runs : [];
    const upcoming = Array.isArray(dash?.upcoming_tasks) ? dash.upcoming_tasks : [];
    const storage = dash?.storage_summary || {};
    const siteHealth = Array.isArray(sitesRes?.sites) ? sitesRes.sites : [];

    const page = el("div", { class: "page-body" });

    page.appendChild(
      pageHead({
        eyebrow: "Control Center",
        title: "总览",
        subtitle: `Archive 去重条目 ${storage.archive_entries ?? 0} · X / Twitter 收藏 ${storage.twitter_sync_ids ?? 0} · NAS 列表 ${storage.input_files_count ?? 0}`,
        actions: [
          el("button", { type: "button", class: "fl-btn sm", onClick: async () => {
            try {
              await loadAndRender();
            } catch (err) {
              toast("刷新总览失败：" + err.message, "danger");
            }
          } }, icon("refresh", 14), el("span", null, "刷新状态")),
          el("button", { type: "button", class: "fl-btn accent sm", onClick: () => ctx?.openNewDownload?.() }, icon("plus", 14), el("span", null, "新建下载")),
        ],
      })
    );

    if (dash?.legacy_import_notice) {
      page.appendChild(
        infoBar({
          tone: "warn",
          title: "已导入初始定时任务（默认暂停）",
          body: "为避免与旧容器同时争抢 Cookie 或写入目录，导入的任务默认处于暂停状态；确认旧容器已停用后可一键启用。",
          actions: [
            el(
              "button",
              {
                type: "button",
                class: "fl-btn accent sm",
                onClick: async () => {
                  try {
                    await api.post("/api/tasks/enable-all", {});
                    toast("已启用全部定时任务");
                    await ctx?.refreshHeader?.();
                    loadAndRender();
                  } catch (err) {
                    toast(`启用失败：${err.message}`, "danger");
                  }
                },
              },
              "一键启用全部"
            ),
            el(
              "button",
              {
                type: "button",
                class: "fl-btn subtle sm",
                onClick: async () => {
                  try {
                    await api.post("/api/tasks/dismiss-import-notice", {});
                    loadAndRender();
                  } catch (err) {
                    toast(`操作失败：${err.message}`, "danger");
                  }
                },
              },
              "知道了"
            ),
          ],
        })
      );
    }

    const runningCount = stats.running_count ?? healthRes?.running_count ?? 0;
    const queuedCount = stats.queued_count ?? healthRes?.queued_count ?? 0;
    const todayFiles = stats.today_downloaded ?? 0;
    const weekFiles = stats.week_downloaded ?? 0;
    const enabledTasks = stats.task_enabled ?? 0;
    const totalTasks = stats.task_total ?? 0;

    page.appendChild(
      el(
        "div",
        { class: "stats-grid" },
        statCard({
          label: "运行中 / 排队",
          value: `${runningCount} / ${queuedCount}`,
          hint: dash?.scheduler_paused ? "全局调度已暂停" : "自动调度运行中",
          iconName: "activity",
        }),
        statCard({
          label: "今日新增文件",
          value: String(todayFiles),
          hint: "已自动去重并校验",
          tone: "ok",
          iconName: "download",
        }),
        statCard({
          label: "近 7 天累计入库",
          value: String(weekFiles),
          iconName: "database",
          extra: recentRuns.length
            ? el(
                "span",
                { class: "health-bars", title: "近期运行结果趋势" },
                ...recentRuns.slice(0, 12).reverse().map((r) =>
                  el("span", {
                    class: `health-bar ${r.status}`,
                    title: `#${r.id} ${r.task_name}: +${r.downloaded_count ?? 0}`,
                  })
                )
              )
            : null,
          hint: recentRuns.length ? "" : "持续累积媒体档案",
        }),
        statCard({
          label: "已启用定时任务",
          value: `${enabledTasks} / ${totalTasks}`,
          hint: stats.task_failing > 0 ? `${stats.task_failing} 个任务近期存在异常` : "全部任务状态正常",
          tone: stats.task_failing > 0 ? "warn" : "",
          iconName: "calendar",
        })
      )
    );

    // Live / queued card (shown only when runs are active or queued)
    if (activeRuns.length) {
      const queueCard = el(
        "section",
        { class: "fl-card stack" },
        cardHead("正在运行与等待队列", {
          iconName: "zap",
          subtitle: `${activeRuns.length} 个活动任务`,
          actions: [el("a", { class: "fl-btn subtle xs", href: "#runs" }, el("span", null, "全部记录"), icon("chevron-right", 13))],
        })
      );
      for (const r of activeRuns) {
        queueCard.appendChild(
          el(
            "div",
            { class: "upcoming-item" },
            el(
              "div",
              { class: "row-actions", style: { minWidth: 0, flex: 1 } },
              statusBadge(r.status),
              el(
                "div",
                { class: "stack xs-gap", style: { minWidth: 0 } },
                el("a", { href: `#runs/${r.id}`, class: "task-name" }, `#${r.id} ${r.task_name || "即时下载"}`),
                el(
                  "span",
                  { class: "muted xs" },
                  `已下载 +${r.downloaded_count ?? 0} · 跳过 ${r.skipped_count ?? 0} · ${fmtTimeShort(r.started_at || r.created_at)}`
                )
              )
            ),
            el(
              "button",
              {
                type: "button",
                class: "fl-btn danger xs",
                onClick: async (e) => {
                  const ok = await confirmModal({
                    title: "中止运行",
                    message: `确定中止 Run #${r.id} 吗？`,
                    okText: "中止",
                    danger: true,
                    anchor: e.currentTarget,
                  });
                  if (!ok) return;
                  try {
                    const cancelResult = await api.post(`/api/runs/${r.id}/cancel`, {});
                    if (!cancelResult?.ok) throw new Error("该运行可能已结束，无法取消");
                    toast(`已请求中止 Run #${r.id}`, "ok");
                    loadAndRender();
                  } catch (err) {
                    toast(`中止失败：${err.message}`, "danger");
                  }
                },
              },
              icon("pause", 13),
              el("span", null, "中止")
            )
          )
        );
      }
      page.appendChild(queueCard);
    }

    // Single column layout for dashboard content
    const dashboardContent = el("div", { class: "dashboard-stack" });

    // Upcoming scheduled tasks
    const upCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("即将执行的定时任务", {
        iconName: "clock",
        subtitle: "按 Cron 自动触发",
        actions: [el("a", { class: "fl-btn subtle xs", href: "#tasks" }, el("span", null, "管理任务"), icon("chevron-right", 13))],
      })
    );
    if (!upcoming.length) {
      upCard.appendChild(emptyState("还没有启用的计划任务", "calendar", "没有排程"));
    } else {
      for (const t of upcoming.slice(0, 6)) {
        upCard.appendChild(
          el(
            "div",
            { class: "upcoming-item" },
            el(
              "div",
              { class: "stack xs-gap", style: { minWidth: 0, flex: 1 } },
              el("a", { href: `#task/${t.id}`, class: "task-name" }, t.name || `任务 #${t.id}`),
              el("span", { class: "muted xs" }, `${t.cron_desc || t.cron_expr} · 下次执行 ${relTime(t.next_run_at)}`)
            ),
            el(
              "button",
              {
                type: "button",
                class: "fl-btn sm",
                onClick: async (e) => {
                  const ok = await confirmModal({
                    title: "确认立即运行",
                    message: `确定立即运行定时任务「${t.name || `任务 #${t.id}`}」吗？`,
                    okText: "立即运行",
                    anchor: e.currentTarget,
                  });
                  if (!ok) return;
                  try {
                    const res = await api.post(`/api/tasks/${t.id}/run`, { simulate: false });
                    if (res?.already_active) {
                      toast(`任务已在运行或排队中 (Run #${res.run_id})`, "ok");
                    } else {
                      toast(res?.run_id ? `已触发运行 Run #${res.run_id}` : "已加入运行队列", "ok");
                    }
                    if (res?.run_id) {
                      navigate(`#runs/${res.run_id}`);
                    } else {
                      loadAndRender();
                    }
                  } catch (err) {
                    toast(`触发失败：${err.message}`, "danger");
                  }
                },
              },
              icon("play", 13),
              el("span", null, "立即运行")
            )
          )
        );
      }
    }
    dashboardContent.appendChild(upCard);

    // Site health (below upcoming tasks; configured sites only)
    const configuredSites = siteHealth.filter((s) => s && s.configured);
    if (configuredSites.length) {
      const rank = { error: 0, warn: 1, ok: 2, unknown: 3 };
      const sortedSites = [...configuredSites].sort((a, b) => {
        const ra = rank[a.health || "unknown"] ?? 9;
        const rb = rank[b.health || "unknown"] ?? 9;
        if (ra !== rb) return ra - rb;
        return String(a.site || "").localeCompare(String(b.site || ""));
      });
      const visibleSites = sortedSites.slice(0, 8);

      dashboardContent.appendChild(
        el(
          "section",
          { class: "fl-card stack" },
          cardHead("站点凭据健康状态", {
            iconName: "shield",
            subtitle: "已配置站点与认证探测概况",
            actions: [el("a", { class: "fl-btn subtle xs", href: "#sites" }, el("span", null, "站点配置"), icon("chevron-right", 13))],
          }),
          el(
            "div",
            { class: "site-health-grid" },
            ...visibleSites.map((s) =>
              el(
                "a",
                { class: "site-health-chip", href: `#site/${encodeURIComponent(s.site)}` },
                el(
                  "span",
                  { class: "site-health-name" },
                  el("span", { class: `health-dot ${s.health || "unknown"}` }),
                  el("span", null, SITE_LABELS[s.site] || s.site)
                ),
                healthBadge(s.health, s.health === "unknown" ? "已配置" : undefined)
              )
            )
          )
        )
      );
    }

    // Recent runs (right column)
    const recentCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("最近运行结果", {
        iconName: "terminal",
        actions: [el("a", { class: "fl-btn subtle xs", href: "#runs" }, el("span", null, "完整记录"), icon("chevron-right", 13))],
      })
    );
    if (!recentRuns.length) {
      recentCard.appendChild(emptyState("还没有历史下载记录", "terminal", "还没有运行数据"));
    } else {
      for (const r of recentRuns.slice(0, 7)) {
        recentCard.appendChild(
          el(
            "a",
            { class: "run-item", href: `#runs/${r.id}` },
            el(
              "div",
              { class: "run-item-top" },
              el("span", { class: "run-item-title" }, `#${r.id} ${r.task_name || "下载任务"}`),
              statusBadge(r.status)
            ),
            el(
              "div",
              { class: "run-item-meta" },
              el("span", null, `+${r.downloaded_count ?? 0} 新增`),
              el("span", null, "·"),
              el("span", null, `${r.skipped_count ?? 0} 跳过`),
              el("span", null, "·"),
              el("span", null, fmtDuration(r.duration_sec)),
              el("span", null, "·"),
              el("span", null, fmtTimeShort(r.created_at))
            )
          )
        );
      }
    }
    dashboardContent.appendChild(recentCard);

    page.appendChild(dashboardContent);
    container.replaceChildren(page);
  }

  await loadAndRender();

  // A batch run fires many events at once; coalesce them into one reload (F-M8).
  const onEvt = debounce(() => {
    if (!isGone()) loadAndRender().catch(() => {});
  }, 500);
  const unsubs = [
    events.on("scheduler", onEvt),
    events.on("run_queued", onEvt),
    events.on("run_started", onEvt),
    events.on("run_finished", onEvt),
    events.on("tasks_changed", onEvt),
    events.on("alerts_changed", onEvt),
  ];

  return () => {
    destroyed = true;
    onEvt.cancel();
    unsubs.forEach((u) => u());
  };
}
