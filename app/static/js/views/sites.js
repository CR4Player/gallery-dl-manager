import { api } from "../api.js";
import { el, healthBadge, toast, positionPopoverFallback, SITE_LABELS, SITE_DOMAINS, fmtTimeShort } from "../util.js";
import { navigate } from "../router.js";
import { pageHead, infoBar, emptyState } from "../ui.js";
import { icon } from "../icons.js";
import { siteBrandIcon, siteIconTile } from "../site-icons.js";

function buildFallbackExtractors() {
  const keys = new Set([...Object.keys(SITE_LABELS), ...Object.keys(SITE_DOMAINS)]);
  return [...keys].sort().map((site) => ({
    site,
    label: SITE_LABELS[site] || site,
    domains: SITE_DOMAINS[site] || [],
  }));
}

function extractQueryHost(raw) {
  const s = String(raw || "").trim().toLowerCase();
  if (!s) return "";
  if (s.includes("://") || s.includes("/")) {
    try {
      const normalized = /^https?:\/\//i.test(s) ? s : `https://${s}`;
      return new URL(normalized).hostname.toLowerCase().replace(/^www\./, "");
    } catch {
      return "";
    }
  }
  return s.replace(/^www\./, "");
}

export async function renderSites(container) {
  const [profilesRes, syncRes, extractorsRes] = await Promise.all([
    api.get("/api/site-profiles").catch(() => null),
    api.get("/api/twitter-sync/status").catch(() => null),
    api.get("/api/extractors").catch(() => null),
  ]);

  const profiles = Array.isArray(profilesRes?.profiles) ? profilesRes.profiles : [];
  const siteCounts = {};
  const configuredSet = new Set();
  for (const p of profiles) {
    if (!p || typeof p !== "object" || !p.site) continue;
    siteCounts[p.site] = (siteCounts[p.site] || 0) + 1;
    configuredSet.add(p.site);
  }
  const defaultTwitterProfile =
    profiles.find((p) => p.site === "twitter" && p.is_default) ||
    profiles.find((p) => p.site === "twitter") ||
    null;

  const catalogMap = new Map();
  for (const item of buildFallbackExtractors()) {
    catalogMap.set(item.site, item);
  }
  if (Array.isArray(extractorsRes?.extractors)) {
    for (const item of extractorsRes.extractors) {
      const site = String(item?.site || "").trim().toLowerCase();
      if (!site) continue;
      catalogMap.set(site, {
        site,
        label: item.label || SITE_LABELS[site] || site,
        domains: Array.isArray(item.domains) ? item.domains : SITE_DOMAINS[site] || [],
      });
    }
  }
  const extractorCatalog = [...catalogMap.values()].sort((a, b) => a.site.localeCompare(b.site));
  const validPresetKeys = new Set(extractorCatalog.map((e) => e.site));

  let searchQuery = "";
  const gridEl = el("div", { class: "sites-grid" });
  const countEl = el("span", { class: "muted xs", style: { marginInlineStart: "auto", whiteSpace: "nowrap" } });

  function renderGrid() {
    gridEl.innerHTML = "";
    const rank = { error: 0, warn: 1, ok: 2, unknown: 3 };
    const entries = profiles
      .filter((p) => {
        if (!searchQuery) return true;
        const domains = (p.domains || SITE_DOMAINS[p.site] || []).join(" ");
        const label = SITE_LABELS[p.site] || catalogMap.get(p.site)?.label || "";
        return `${p.site} ${p.name || ""} ${label} ${domains}`.toLowerCase().includes(searchQuery);
      })
      .sort((a, b) => {
        const ra = rank[a.health || "unknown"] ?? 9;
        const rb = rank[b.health || "unknown"] ?? 9;
        if (ra !== rb) return ra - rb;
        const siteCmp = String(a.site || "").localeCompare(String(b.site || ""));
        if (siteCmp !== 0) return siteCmp;
        const defCmp = Number(Boolean(b.is_default)) - Number(Boolean(a.is_default));
        if (defCmp !== 0) return defCmp;
        return Number(a.id || 0) - Number(b.id || 0);
      });

    countEl.textContent = searchQuery
      ? `${entries.length} / ${profiles.length} 个配置档案`
      : `${profiles.length} 个配置档案`;

    if (!entries.length) {
      gridEl.appendChild(
        el(
          "div",
          { class: "fl-card", style: { gridColumn: "1 / -1" } },
          emptyState(
            profiles.length
              ? "调整搜索关键字后重试"
              : "尚未配置任何站点档案或后处理规则，点击右上角「添加站点配置」开始。",
            "globe",
            profiles.length ? "没有匹配的站点配置档案" : "暂无站点配置档案"
          )
        )
      );
      return;
    }

    for (const info of entries) {
      const key = info.site;
      const health = info.health || "unknown";
      const domainList = info.domains || SITE_DOMAINS[key] || [];
      const domains = domainList.slice(0, 3).join(", ");
      const cookieCount = Number(info.cookie_count || 0);
      const authCount = Array.isArray(info.auth_fields) ? info.auth_fields.length : 0;
      const hasCreds = Boolean(info.has_credentials || cookieCount > 0 || authCount > 0);
      const taskCount = Array.isArray(info.task_ids) ? info.task_ids.length : 0;
      const label = SITE_LABELS[key] || catalogMap.get(key)?.label || key;
      const multiCount = siteCounts[key] || 0;
      const showProfileBadge = multiCount > 1 || (info.name && info.name !== "默认" && info.name !== "默认档案");

      gridEl.appendChild(
        el(
          "a",
          { class: "site-card", href: `#site/profile/${encodeURIComponent(info.id)}` },
          el(
            "div",
            { class: "site-card-top" },
            siteIconTile(key, {
              size: 20,
              iconConfig: info.icon_config || null,
              domains: domainList,
            }),
            el(
              "div",
              { class: "stack xs-gap", style: { minWidth: 0, flex: 1 } },
              el(
                "div",
                { class: "site-card-title" },
                el("span", { class: `health-dot ${health}` }),
                el("span", { class: "site-name" }, label)
              ),
              el("div", { class: "site-domain", title: domains || `extractor.${key}` }, domains || `extractor.${key}`)
            ),
            healthBadge(health, health === "unknown" ? "已配置" : undefined)
          ),
          el(
            "div",
            { class: "site-meta" },
            showProfileBadge ? el("span", { class: "fl-badge info" }, `档案: ${info.name}`) : null,
            multiCount > 1 && info.is_default ? el("span", { class: "fl-badge ok" }, "默认") : null,
            cookieCount > 0
              ? el("span", { class: "fl-badge info" }, `${cookieCount} 项 Cookie`)
              : hasCreds
                ? el("span", { class: "fl-badge info" }, "已配账密 / Key")
                : el("span", { class: "fl-badge neutral" }, "无独立凭据"),
            info.postprocess_enabled ? el("span", { class: "fl-badge ok" }, "ExifTool 开启") : null,
            taskCount > 0 ? el("span", { class: "fl-badge" }, `${taskCount} 个关联任务`) : null,
            (multiCount > 1 || info.archive_name)
              ? el(
                  "span",
                  { class: "fl-badge neutral", title: `/data/${info.effective_archive_name || info.archive_name || "archive.sqlite3"}` },
                  `Archive: ${info.effective_archive_name || info.archive_name || "archive.sqlite3"}`
                )
              : null,
            info.skip ? el("span", { class: "fl-badge neutral", title: `Skip: ${info.skip}` }, `Skip: ${info.skip}`) : null
          ),
          el(
            "div",
            { class: "site-card-foot" },
            info.last_auth_error_summary
              ? el("span", { class: "text-danger truncate", title: info.last_auth_error_summary }, info.last_auth_error_summary)
              : el(
                  "span",
                  { class: "truncate" },
                  info.last_run_at ? `最近运行：${fmtTimeShort(info.last_run_at)}` : "尚未产生运行记录"
                ),
            el("span", { class: "site-open" }, "编辑配置", icon("chevron-right", 13))
          )
        )
      );
    }
  }

  // --- Preset Extractor Picker Popover ---
  const addSiteBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn accent sm",
      popovertarget: "add-site-popover",
      style: { anchorName: "--gdl-add-site" },
    },
    icon("plus", 14),
    el("span", null, "添加站点配置")
  );

  let selectedSite = "";
  let currentMatches = [];
  let activeIndex = -1;

  const profileNameInput = el("input", {
    type: "text",
    placeholder: "档案名称（可选，如 小号 / 点赞专用，留空默认自动命名）",
    "aria-label": "配置档案名称",
    autocomplete: "off",
  });
  const pickerInput = el("input", {
    type: "search",
    role: "combobox",
    "aria-expanded": "true",
    "aria-controls": "site-picker-listbox",
    "aria-autocomplete": "list",
    placeholder: "搜索站点名或网址，如 twitter、x.com、pixiv…",
    "aria-label": "搜索 gallery-dl 预设站点",
    autocomplete: "off",
  });
  const pickerList = el("div", {
    id: "site-picker-listbox",
    role: "listbox",
    class: "site-picker-list",
    "aria-label": "可选 gallery-dl 预设站点",
  });
  const pickerCountEl = el("span", { class: "muted xs" });
  const openSiteBtn = el(
    "button",
    { type: "submit", class: "fl-btn accent sm", disabled: true },
    el("span", null, "创建配置档案")
  );

  function filterExtractors(rawQuery) {
    const q = String(rawQuery || "").trim().toLowerCase();
    const qHost = extractQueryHost(q);
    if (!q) {
      return [...extractorCatalog].sort((a, b) => {
        const ba = SITE_LABELS[a.site] ? 0 : 1;
        const bb = SITE_LABELS[b.site] ? 0 : 1;
        if (ba !== bb) return ba - bb;
        return a.site.localeCompare(b.site);
      });
    }
    const scored = [];
    for (const item of extractorCatalog) {
      const siteLc = item.site.toLowerCase();
      const labelLc = item.label.toLowerCase();
      const domains = item.domains || [];
      const exactSite = siteLc === q;
      const exactLabel = labelLc === q;
      const exactDomain = qHost && domains.some((d) => d === qHost || qHost.endsWith(`.${d}`));
      const prefixSite = siteLc.startsWith(q) || labelLc.startsWith(q);
      const containsAny =
        siteLc.includes(q) ||
        labelLc.includes(q) ||
        domains.some((d) => d.includes(q) || (qHost && d.includes(qHost)));

      if (exactSite || exactLabel || exactDomain || prefixSite || containsAny) {
        const score = exactSite || exactLabel ? 0 : exactDomain ? 1 : prefixSite ? 2 : 3;
        scored.push({ item, score });
      }
    }
    scored.sort((a, b) => a.score - b.score || a.item.site.localeCompare(b.item.site));
    return scored.map((s) => s.item);
  }

  function syncSelectionUI() {
    const isValid = Boolean(selectedSite && validPresetKeys.has(selectedSite));
    openSiteBtn.disabled = !isValid;
    const opts = pickerList.querySelectorAll(".site-picker-opt");
    opts.forEach((btn, idx) => {
      const isSel = btn.dataset.site === selectedSite;
      btn.setAttribute("aria-selected", isSel ? "true" : "false");
      if (isSel) {
        activeIndex = idx;
        btn.scrollIntoView({ block: "nearest" });
      }
    });
  }

  function renderPickerList({ autoPick = true } = {}) {
    currentMatches = filterExtractors(pickerInput.value);
    const visible = currentMatches.slice(0, 40);
    const q = pickerInput.value.trim().toLowerCase();
    const qHost = extractQueryHost(q);

    if (autoPick) {
      const exact = q
        ? visible.find(
            (m) =>
              m.site === q ||
              m.label.toLowerCase() === q ||
              (qHost && m.domains.some((d) => d === qHost || qHost.endsWith(`.${d}`)))
          )
        : null;
      if (exact) {
        selectedSite = exact.site;
      } else if (visible.length === 1) {
        selectedSite = visible[0].site;
      } else if (!visible.some((m) => m.site === selectedSite)) {
        selectedSite = "";
      }
    }

    pickerList.replaceChildren();
    if (!visible.length) {
      selectedSite = "";
      activeIndex = -1;
      pickerCountEl.textContent = `共 ${extractorCatalog.length} 个预设`;
      pickerList.appendChild(
        el("div", { class: "site-picker-empty" }, "未找到匹配的 gallery-dl 预设 Extractor，请尝试站点英文名或域名")
      );
      openSiteBtn.disabled = true;
      return;
    }

    pickerCountEl.textContent =
      currentMatches.length > visible.length
        ? `显示前 ${visible.length} / ${currentMatches.length} 项`
        : `${currentMatches.length} 个可选站点`;

    visible.forEach((item, idx) => {
      const existingCount = siteCounts[item.site] || 0;
      const isSelected = item.site === selectedSite;
      if (isSelected) activeIndex = idx;
      const opt = el(
        "button",
        {
          type: "button",
          role: "option",
          class: "site-picker-opt",
          "data-site": item.site,
          "aria-selected": isSelected ? "true" : "false",
          onClick: () => {
            selectedSite = item.site;
            activeIndex = idx;
            syncSelectionUI();
            pickerInput.focus();
          },
          onDblclick: () => {
            selectedSite = item.site;
            createProfileAndNavigate();
          },
        },
        el(
          "div",
          { class: "site-picker-opt-main" },
          el(
            "div",
            { class: "site-picker-opt-title" },
            siteBrandIcon(item.site, 16),
            el("span", null, item.label),
            el("code", null, item.site)
          ),
          item.domains.length
            ? el("div", { class: "site-picker-opt-domains" }, item.domains.slice(0, 4).join(", "))
            : null
        ),
        existingCount > 0 ? el("span", { class: "fl-badge ok" }, `已有 ${existingCount} 个档案`) : null
      );
      pickerList.appendChild(opt);
    });

    openSiteBtn.disabled = !(selectedSite && validPresetKeys.has(selectedSite));
  }

  async function createProfileAndNavigate() {
    if (!selectedSite || !validPresetKeys.has(selectedSite)) {
      toast("请从下方列表中选择一个预设站点", "danger");
      return;
    }
    const target = selectedSite;
    const existingCount = siteCounts[target] || 0;
    const rawName = profileNameInput.value.trim();
    const profileName = rawName || (existingCount === 0 ? "默认" : `配置 ${existingCount + 1}`);
    openSiteBtn.disabled = true;
    try {
      const res = await api.post("/api/site-profiles", {
        site: target,
        name: profileName,
      });
      const createdId = res?.profile?.id;
      addSitePopover.hidePopover?.();
      if (createdId) {
        navigate(`#site/profile/${encodeURIComponent(createdId)}`);
      } else {
        navigate(`#site/${encodeURIComponent(target)}`);
      }
    } catch (err) {
      toast(`创建配置档案失败：${err.message}`, "danger");
    } finally {
      openSiteBtn.disabled = !(selectedSite && validPresetKeys.has(selectedSite));
    }
  }

  const addSitePopover = el(
    "div",
    {
      id: "add-site-popover",
      popover: "auto",
      class: "fl-flyout site-add-popover",
    },
    el(
      "form",
      {
        class: "stack sm-gap",
        onSubmit: (e) => {
          e.preventDefault();
          createProfileAndNavigate();
        },
      },
      el(
        "div",
        { class: "stack xs-gap" },
        el("div", { class: "site-add-popover-title" }, "添加站点配置档案"),
        el("span", { class: "hint" }, "从 gallery-dl 预设 Extractor 搜索站点，同一站点可创建多套账号/档案")
      ),
      pickerInput,
      profileNameInput,
      pickerList,
      el(
        "div",
        { class: "site-add-popover-foot" },
        pickerCountEl,
        el(
          "div",
          { class: "row-actions" },
          el(
            "button",
            {
              type: "button",
              class: "fl-btn sm",
              onClick: () => addSitePopover.hidePopover?.(),
            },
            el("span", null, "取消")
          ),
          openSiteBtn
        )
      )
    )
  );

  pickerInput.addEventListener("input", () => renderPickerList({ autoPick: true }));
  pickerInput.addEventListener("keydown", (e) => {
    const visible = currentMatches.slice(0, 40);
    if (!visible.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      activeIndex = activeIndex < visible.length - 1 ? activeIndex + 1 : 0;
      selectedSite = visible[activeIndex].site;
      syncSelectionUI();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      activeIndex = activeIndex > 0 ? activeIndex - 1 : visible.length - 1;
      selectedSite = visible[activeIndex].site;
      syncSelectionUI();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (!selectedSite && visible.length) {
        selectedSite = visible[0].site;
        syncSelectionUI();
      }
      createProfileAndNavigate();
    }
  });

  addSitePopover.addEventListener("toggle", (e) => {
    if (e.newState === "open") {
      pickerInput.value = "";
      profileNameInput.value = "";
      selectedSite = "";
      activeIndex = -1;
      renderPickerList({ autoPick: false });
      positionPopoverFallback(addSitePopover, addSiteBtn);
      requestAnimationFrame(() => {
        pickerInput.focus();
      });
    }
  });

  const twitterCard = syncRes
    ? infoBar({
        tone: "info",
        iconName: "activity",
        title: "Twitter / X 永久红心历史同步服务",
        body: syncRes.token
          ? `共 ${(syncRes.profiles || []).length} 个 Twitter 凭据 · 累计归档 ${syncRes.count ?? 0} 条推文 ID（支持按凭据独立记录与账号校验）`
          : "前往同步设置页管理各 Twitter 凭据统计、Token 与油猴脚本",
        actions: [
          el(
            "a",
            {
              class: "fl-btn sm",
              href: "#twitter-sync",
            },
            el("span", null, "查看统计")
          ),
          el(
            "a",
            {
              class: "fl-btn sm",
              href: "#settings/twitter-sync",
            },
            el("span", null, "同步设置"),
            icon("chevron-right", 13)
          ),
        ],
      })
    : null;

  renderGrid();

  container.replaceChildren(
    el(
      "div",
      { class: "page-body" },
      pageHead({
        eyebrow: "Sites & profiles",
        title: "账号与站点",
        subtitle: "多账号配置档案管理，支持与定时任务独立绑定",
        actions: [addSiteBtn, addSitePopover],
      }),
      twitterCard,
      el(
        "div",
        { class: "fl-card row-actions", style: { padding: "10px 12px" } },
        el(
          "div",
          { class: "search-box" },
          icon("search", 15),
          el("input", {
            type: "search",
            placeholder: "搜索已配置站点名称或域名，如 x.com、pixiv…",
            "aria-label": "搜索已配置站点",
            onInput: (e) => {
              searchQuery = e.target.value.trim().toLowerCase();
              renderGrid();
            },
          })
        ),
        countEl
      ),
      gridEl
    )
  );
}
