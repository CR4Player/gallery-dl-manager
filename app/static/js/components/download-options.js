import { api } from "../api.js";
import { el, debounce, copyText, detectSiteFromUrl, SITE_LABELS } from "../util.js";
import { field, helpTip } from "../ui.js";
import { icon } from "../icons.js";

const SOURCE_LABELS = {
  global: "全局设置",
  task: "任务覆盖",
  direct: "直连",
  default: "默认",
};

function formatSource(src) {
  if (!src) return "默认";
  if (SOURCE_LABELS[src]) return SOURCE_LABELS[src];
  if (src.startsWith("site:")) return `站点 ${src.slice(5)}`;
  if (src.startsWith("profile:")) return `档案 ${src.slice(8)}`;
  return src;
}

/**
 * Shared download/task options panel + live effective config preview.
 * Strictly aligned with app/api.py & app/insights.py (`compute_effective_config`).
 */
export function createDownloadOptions({
  initial = {},
  overview = null,
  siteProfiles = null,
  taskId = null,
  getContextUrls = () => "",
  getInputFile = () => "",
  getSimulate = () => false,
  onChange = () => {},
} = {}) {
  const settings = overview?.settings || {};
  const globalProxy = settings.global_proxy || "";
  const defaultSkip = overview?.default_skip || "";
  const defaultFilename = overview?.default_filename || "";

  const PRESET_SKIPS = new Set(["", "abort:5", "abort:7", "abort:10", "true", "false"]);
  const initSkip = String(initial.skip_mode || "");
  const isCustomInitSkip = initSkip && !PRESET_SKIPS.has(initSkip);

  const initProfiles = {};
  if (initial.site_profiles && typeof initial.site_profiles === "object") {
    for (const [k, v] of Object.entries(initial.site_profiles)) {
      const siteKey = String(k || "").trim().toLowerCase();
      const pid = Number(v);
      if (siteKey && Number.isFinite(pid) && pid > 0) {
        initProfiles[siteKey] = pid;
      }
    }
  }

  const state = {
    proxy_mode: initial.proxy_mode || "inherit",
    proxy_url: initial.proxy_url || "",
    skip_mode: initSkip,
    subdir: initial.subdir || "",
    filename_format: initial.filename_format || "",
    extra_args: initial.extra_args || "",
    use_archive: Boolean(initial.use_archive),
    archive_backfill: Boolean(initial.archive_backfill),
    archive_name: initial.archive_name || "",
    archive_dedup_profiles: Array.isArray(initial.archive_dedup_profiles)
      ? [...new Set(initial.archive_dedup_profiles.map((x) => Number(x)).filter((n) => Number.isFinite(n) && n > 0))]
      : [],
    site_profiles: initProfiles,
    postprocess_mode: initial.postprocess_mode || "inherit",
    postprocess_date_field: initial.postprocess_date_field || "",
    postprocess_command: initial.postprocess_command || "",
  };

  const root = el("div", { class: "stack" });

  // Site profile selector state & subsection
  const profilesBySite = {};
  let profilesLoaded = false;
  const ingestProfiles = (list) => {
    for (const key of Object.keys(profilesBySite)) delete profilesBySite[key];
    for (const p of Array.isArray(list) ? list : []) {
      const s = String(p?.site || "").trim().toLowerCase();
      if (!s) continue;
      if (!profilesBySite[s]) profilesBySite[s] = [];
      profilesBySite[s].push(p);
    }
    profilesLoaded = true;
  };
  if (Array.isArray(siteProfiles)) {
    ingestProfiles(siteProfiles);
  }

  const profileBindGrid = el("div", { class: "profile-bind-grid" });
  const profileBindCard = el(
    "div",
    { class: "subsection hidden" },
    el(
      "div",
      { class: "subsection-head" },
      el(
        "span",
        { class: "subsection-title" },
        icon("key", 15),
        "站点配置档案绑定",
        helpTip("为识别到的站点指定要使用的账号或配置档案，默认跟随各站点主档案")
      ),
      el("a", { class: "fl-btn subtle xs", href: "#sites" }, "管理站点档案")
    ),
    profileBindGrid
  );

  function getLocalMatchedSites() {
    const out = new Set(Object.keys(state.site_profiles));
    const lines = String(getContextUrls() || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
    for (const u of lines) {
      const s = detectSiteFromUrl(u);
      if (s) out.add(s);
    }
    return [...out];
  }

  const dedupSourcesList = el("div", { class: "dedup-sources-list" });
  const dedupSourcesWrap = el(
    "div",
    { class: "dedup-sources-box hidden" },
    el(
      "span",
      { class: "mini-stat-label muted xs" },
      "额外去重来源",
      helpTip("只读同站点其他凭据的 Archive 库，新增记录仍仅写入当前主凭据库")
    ),
    dedupSourcesList
  );

  let lastMatchedSitesHint = [];

  function renderDedupSources(sitesHint = lastMatchedSitesHint) {
    lastMatchedSitesHint = Array.isArray(sitesHint) ? sitesHint : [];
    const merged = new Set([
      ...getLocalMatchedSites(),
      ...lastMatchedSitesHint.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean),
    ]);

    const candidates = [];
    const primaryArchiveNames = new Set();
    const explicitArch = state.archive_name.trim();
    if (explicitArch) primaryArchiveNames.add(explicitArch);

    for (const site of merged) {
      const list = profilesBySite[site] || [];
      if (list.length < 2) continue;
      const defP = list.find((p) => p.is_default) || list[0];
      const activeId = state.site_profiles[site] ? Number(state.site_profiles[site]) : Number(defP?.id || 0);
      const activeProf = list.find((p) => Number(p.id) === activeId) || defP;
      const primaryArch = explicitArch || activeProf?.effective_archive_name || activeProf?.archive_name || "archive.sqlite3";
      primaryArchiveNames.add(primaryArch);

      for (const p of list) {
        const pid = Number(p.id);
        if (pid === activeId) continue;
        const pArch = p.effective_archive_name || p.archive_name || "archive.sqlite3";
        if (pArch === primaryArch) continue;
        candidates.push({ site, profile: p, archiveName: pArch });
      }
    }

    if (profilesLoaded && merged.size > 0) {
      const validIds = new Set(candidates.map((c) => Number(c.profile.id)));
      state.archive_dedup_profiles = state.archive_dedup_profiles.filter((id) => validIds.has(Number(id)));
    }

    if (!candidates.length) {
      dedupSourcesWrap.classList.add("hidden");
      dedupSourcesList.replaceChildren();
      return;
    }

    dedupSourcesWrap.classList.remove("hidden");
    const selectedSet = new Set(state.archive_dedup_profiles.map(Number));
    dedupSourcesList.replaceChildren(
      ...candidates.map(({ site, profile, archiveName }) => {
        const pid = Number(profile.id);
        const cb = el("input", {
          type: "checkbox",
          role: "switch",
          switch: true,
          checked: selectedSet.has(pid),
          disabled: !state.use_archive,
          onChange: (e) => {
            const next = new Set(state.archive_dedup_profiles.map(Number));
            if (e.target.checked) next.add(pid);
            else next.delete(pid);
            state.archive_dedup_profiles = [...next].sort((a, b) => a - b);
            emitChange();
          },
        });
        return el(
          "label",
          { class: "dedup-source-chip switch-inline", title: `/data/${archiveName}` },
          cb,
          el("span", null, `${SITE_LABELS[site] || site} · ${profile.name} (${archiveName})`)
        );
      })
    );
  }

  // Signature of the option sets last rendered; when unchanged only the values are synced, so a
  // preview refresh does not rebuild the <select>s under the user's keyboard focus (F-M7).
  let profileSelectorsSig = null;
  const profileSelects = new Map();

  function renderProfileSelectors(sitesHint = []) {
    const merged = new Set([
      ...getLocalMatchedSites(),
      ...(Array.isArray(sitesHint) ? sitesHint.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean) : []),
    ]);
    const showSites = [...merged].filter((s) => (profilesBySite[s] || []).length > 0 || state.site_profiles[s]);
    if (!showSites.length) {
      profileBindCard.classList.add("hidden");
      profileBindGrid.replaceChildren();
      profileSelectorsSig = null;
      profileSelects.clear();
      renderDedupSources(sitesHint);
      return;
    }
    profileBindCard.classList.remove("hidden");
    const sig = JSON.stringify(
      showSites.map((site) => [
        site,
        (profilesBySite[site] || []).map((p) => [p.id, p.name, Boolean(p.is_default), p.effective_archive_name || "", p.archive_name || ""]),
      ])
    );
    if (sig === profileSelectorsSig) {
      for (const [site, sel] of profileSelects) {
        const want = state.site_profiles[site] ? String(state.site_profiles[site]) : "";
        if (sel.value !== want) sel.value = want;
      }
      renderDedupSources(sitesHint);
      return;
    }
    profileSelectorsSig = sig;
    profileSelects.clear();
    profileBindGrid.replaceChildren(
      ...showSites.map((site) => {
        const list = profilesBySite[site] || [];
        const defP = list.find((p) => p.is_default) || list[0] || null;
        const selectedId = state.site_profiles[site] ? String(state.site_profiles[site]) : "";
        const sel = el(
          "select",
          {
            "aria-label": `${SITE_LABELS[site] || site} 配置档案`,
            onChange: (e) => {
              const v = e.target.value;
              if (v) {
                state.site_profiles[site] = Number(v);
              } else {
                delete state.site_profiles[site];
              }
              renderDedupSources(sitesHint);
              emitChange();
            },
          },
          el(
            "option",
            { value: "", selected: !selectedId },
            defP ? `跟随站点默认 (${defP.name})` : "跟随站点默认"
          ),
          ...list.map((p) => {
            const arch = p.effective_archive_name || p.archive_name || "";
            const extra = [p.is_default ? "默认" : "", arch && (!p.is_default || p.archive_name) ? arch : ""].filter(Boolean).join(" · ");
            return el(
              "option",
              { value: String(p.id), selected: selectedId === String(p.id) },
              extra ? `${p.name} (${extra})` : p.name
            );
          })
        );
        profileSelects.set(site, sel);
        return field(`${SITE_LABELS[site] || site} (${site})`, sel);
      })
    );
    renderDedupSources(sitesHint);
  }

  const ensureProfilesLoaded = async () => {
    if (profilesLoaded) return;
    try {
      const res = await api.get("/api/site-profiles");
      ingestProfiles(res?.profiles);
      renderProfileSelectors();
    } catch {
      profilesLoaded = true;
    }
  };

  // Proxy row
  const proxySelect = el(
    "select",
    {
      onChange: (e) => {
        state.proxy_mode = e.target.value;
        proxyUrlField.classList.toggle("hidden", state.proxy_mode !== "custom");
        emitChange();
      },
    },
    el("option", { value: "inherit", selected: state.proxy_mode === "inherit" }, globalProxy ? `跟随全局 (${globalProxy})` : "跟随全局（当前直连）"),
    el("option", { value: "direct", selected: state.proxy_mode === "direct" }, "强制直连（绕过代理）"),
    el("option", { value: "custom", selected: state.proxy_mode === "custom" }, "自定义代理 URL")
  );
  const proxyUrlInput = el("input", {
    type: "text",
    value: state.proxy_url,
    placeholder: "http://127.0.0.1:7890 或 socks5://...",
    onInput: (e) => {
      state.proxy_url = e.target.value;
      emitChange();
    },
  });
  const proxyUrlField = field("自定义代理 URL", proxyUrlInput);
  proxyUrlField.classList.toggle("hidden", state.proxy_mode !== "custom");

  // Skip row
  const skipSelect = el(
    "select",
    {
      onChange: (e) => {
        const val = e.target.value;
        if (val === "__custom__") {
          skipCustomField.classList.remove("hidden");
          state.skip_mode = skipCustomInput.value.trim();
        } else {
          skipCustomField.classList.add("hidden");
          state.skip_mode = val;
        }
        emitChange();
      },
    },
    el("option", { value: "", selected: state.skip_mode === "" }, defaultSkip ? `继承默认 (${defaultSkip})` : "继承默认 (内置 true)"),
    el("option", { value: "abort:5", selected: state.skip_mode === "abort:5" }, "连续 5 个已存在即中止 (abort:5)"),
    el("option", { value: "abort:7", selected: state.skip_mode === "abort:7" }, "连续 7 个已存在即中止 (abort:7)"),
    el("option", { value: "abort:10", selected: state.skip_mode === "abort:10" }, "连续 10 个已存在即中止 (abort:10)"),
    el("option", { value: "true", selected: state.skip_mode === "true" }, "遇到已存在跳过但不中止 (true)"),
    el("option", { value: "false", selected: state.skip_mode === "false" }, "全量覆盖检查 (false)"),
    el("option", { value: "__custom__", selected: isCustomInitSkip }, "自定义 Skip 规则…")
  );
  const skipCustomInput = el("input", {
    type: "text",
    value: isCustomInitSkip ? state.skip_mode : "",
    placeholder: "例如 abort:20 或 enumerate",
    onInput: (e) => {
      state.skip_mode = e.target.value.trim();
      emitChange();
    },
  });
  const skipCustomField = field("自定义 Skip 值", skipCustomInput);
  skipCustomField.classList.toggle("hidden", !isCustomInitSkip);
  const skipChainHint = el(
    "span",
    { class: "hint chain-inline-hint" },
    defaultSkip ? `留空将沿用：全局默认 (${defaultSkip})` : "留空将沿用：gallery-dl 内置默认 (true)"
  );

  // Subdir, Filename, Extra args
  const subdirInput = el("input", {
    type: "text",
    value: state.subdir,
    placeholder: "例如 twitter-likes（相对于 /gallery-dl）",
    onInput: (e) => {
      state.subdir = e.target.value;
      emitChange();
    },
  });
  const filenameInput = el("input", {
    type: "text",
    value: state.filename_format,
    placeholder: defaultFilename ? `留空沿用 (${defaultFilename})` : "留空沿用站点档案 / gallery-dl 内置模板",
    onInput: (e) => {
      state.filename_format = e.target.value;
      emitChange();
    },
  });
  const filenameChainHint = el(
    "span",
    { class: "hint chain-inline-hint" },
    defaultFilename ? `留空将沿用：全局设置 → ${defaultFilename}` : "留空将回退至各站点内置文件名模板"
  );
  const extraArgsInput = el("input", {
    type: "text",
    value: state.extra_args,
    placeholder: "例如 --range 1-100 --filesize-max 50M",
    onInput: (e) => {
      state.extra_args = e.target.value;
      emitChange();
    },
  });

  // Card 1: SQLite Archive 去重 (strictly separated)
  const backfillToggle = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    checked: state.archive_backfill,
    disabled: !state.use_archive,
    onChange: (e) => {
      state.archive_backfill = e.target.checked;
      emitChange();
    },
  });
  const archivePathBadge = el(
    "span",
    { class: "fl-badge neutral" },
    state.archive_name.trim() ? `/data/${state.archive_name.trim()}` : "/data/archive.sqlite3"
  );
  const archiveNameIn = el("input", {
    type: "text",
    class: "archive-name-input",
    value: state.archive_name,
    disabled: !state.use_archive,
    placeholder: "留空继承站点档案或默认 archive.sqlite3",
    onInput: (e) => {
      state.archive_name = e.target.value;
      renderDedupSources();
      emitChange();
    },
  });
  const archiveToggle = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    checked: state.use_archive,
    onChange: (e) => {
      state.use_archive = e.target.checked;
      backfillToggle.disabled = !state.use_archive;
      archiveNameIn.disabled = !state.use_archive;
      if (!state.use_archive) {
        state.archive_backfill = false;
        backfillToggle.checked = false;
      }
      renderDedupSources();
      emitChange();
    },
  });
  const archiveCard = el(
    "div",
    { class: "subsection" },
    el(
      "div",
      { class: "subsection-head" },
      el("span", { class: "subsection-title" }, icon("database", 15), "SQLite Archive 去重"),
      archivePathBadge
    ),
    el(
      "div",
      { class: "form-grid-2" },
      el("label", { class: "switch-inline" }, archiveToggle, el("span", null, "启用 Archive 记录去重")),
      el("label", { class: "switch-inline" }, backfillToggle, el("span", null, "跳过已存在时自动回填 (skip)"))
    ),
    el(
      "div",
      { class: "archive-name-field" },
      field("独立 Archive 文件名（可选）", archiveNameIn, {
        tooltip: "单文件名（支持 .sqlite3 / .db，如 twitter-alt.sqlite3）；留空优先沿用绑定档案设置，否则共用 archive.sqlite3",
      })
    ),
    dedupSourcesWrap
  );

  // Card 2: ExifTool 后处理 (strictly separated)
  const postDateField = field(
    "日期元数据模板",
    el("input", {
      type: "text",
      value: state.postprocess_date_field,
      placeholder: "{date:%Y-%m-%dT%H:%M:%S}",
      onInput: (e) => {
        state.postprocess_date_field = e.target.value;
        emitChange();
      },
    }),
    { tooltip: "留空则默认 {date:%Y-%m-%dT%H:%M:%S}" }
  );
  postDateField.classList.toggle("hidden", state.postprocess_mode !== "enabled");

  const postCustomField = field(
    "自定义 exec 后处理指令",
    el("input", {
      type: "text",
      value: state.postprocess_command,
      placeholder: "python3 /path/to/script.py {_path}",
      onInput: (e) => {
        state.postprocess_command = e.target.value;
        emitChange();
      },
    })
  );
  postCustomField.classList.toggle("hidden", state.postprocess_mode !== "custom");

  const postSelect = el(
    "select",
    {
      onChange: (e) => {
        state.postprocess_mode = e.target.value;
        postDateField.classList.toggle("hidden", state.postprocess_mode !== "enabled");
        postCustomField.classList.toggle("hidden", state.postprocess_mode !== "custom");
        emitChange();
      },
    },
    el("option", { value: "inherit", selected: state.postprocess_mode === "inherit" }, "按站点配置分别执行 (inherit)"),
    el("option", { value: "enabled", selected: state.postprocess_mode === "enabled" }, "强制启用内置 ExifTool 时间与元数据写入"),
    el("option", { value: "custom", selected: state.postprocess_mode === "custom" }, "自定义 exec 后处理指令"),
    el("option", { value: "disabled", selected: state.postprocess_mode === "disabled" }, "强制禁用后处理")
  );
  const postCard = el(
    "div",
    { class: "subsection" },
    el(
      "div",
      { class: "subsection-head" },
      el("span", { class: "subsection-title" }, icon("image", 15), "ExifTool 后处理"),
      el("span", { class: "fl-badge neutral" }, "元数据与拍摄时间")
    ),
    field("后处理模式", postSelect),
    postDateField,
    postCustomField
  );

  // Effective Config Live Preview
  const cmdCode = el("pre", { class: "cmd-preview" }, "gallery-dl -c /data/.runtime-conf.json <URL>");
  const sitesRow = el("div", { class: "row-actions xs-gap hidden" });
  const effGrid = el("div", { class: "eff-grid" });
  const confJsonCode = el("pre", { class: "cmd-preview" }, "{}");
  const confDetails = el(
    "details",
    { class: "fl-expander hidden" },
    el("summary", { class: "fl-expander-head" }, "查看脱敏后的完整运行时配置 JSON"),
    el(
      "div",
      { class: "fl-expander-body stack sm-gap" },
      el(
        "div",
        { class: "row-actions between" },
        el("span", { class: "muted xs" }, "已自动脱敏 Cookie、密码与代理凭据"),
        el(
          "button",
          {
            type: "button",
            class: "fl-btn subtle xs",
            onClick: () => copyText(confJsonCode.textContent, "已复制运行时配置 JSON"),
          },
          icon("copy", 13),
          "复制 JSON"
        )
      ),
      confJsonCode
    )
  );
  const chainListEl = el("div", { class: "chain-list hidden" });
  const siteOptsBody = el("div", { class: "fl-expander-body stack sm-gap" });
  const siteOptsDetails = el(
    "details",
    { class: "fl-expander hidden" },
    el("summary", { class: "fl-expander-head" }, "查看关联站点专属参数生效值"),
    siteOptsBody
  );
  const previewBox = el(
    "div",
    { class: "eff-preview-box" },
    el(
      "div",
      { class: "label-row" },
      el(
        "div",
        { class: "stack xs-gap" },
        el("strong", { class: "sm" }, "生效配置实时预览"),
        el("span", { class: "hint" }, "根据当前任务、站点档案、全局设置与 gallery-dl 内置默认值合成")
      ),
      el(
        "button",
        {
          type: "button",
          class: "fl-btn subtle xs",
          onClick: () => copyText(cmdCode.textContent, "已复制有效 CLI 命令"),
        },
        icon("copy", 13),
        "复制命令"
      )
    ),
    sitesRow,
    cmdCode,
    effGrid,
    chainListEl,
    siteOptsDetails,
    confDetails
  );

  function renderEffCard(title, source, value, titleAttr = "") {
    return el(
      "div",
      { class: "eff-item" },
      el(
        "div",
        { class: "eff-item-top" },
        el("span", { class: "muted xs" }, title),
        el("span", { class: "fl-badge neutral" }, source)
      ),
      el("code", { title: titleAttr || String(value || "") }, String(value || "—"))
    );
  }

  function updateInlineHintFromChain(hintEl, chain) {
    if (!chain || !Array.isArray(chain.tiers) || !chain.tiers.length) return;
    const tiers = chain.tiers;
    const taskTier = tiers[0];
    if (taskTier && taskTier.tier === "task" && taskTier.is_set) {
      const fb = tiers.slice(1).find((t) => t.is_set);
      hintEl.textContent = fb
        ? `当前由任务覆盖（若留空将回退至：[${fb.label}] ${fb.value}）`
        : "当前由任务覆盖";
      return;
    }
    const activeTier = tiers.find((t) => t.active) || tiers[tiers.length - 1];
    const unsetLabels = tiers
      .filter((t) => !t.is_set)
      .map((t) => `${t.label.replace(/\s*\(.*?\)/, "")}未设`);
    const suffix = unsetLabels.length ? `（${unsetLabels.join(" · ")}）` : "";
    hintEl.textContent = `留空生效：[${activeTier.label}] ${chain.effective}${suffix}`;
  }

  function formatOptionVal(v) {
    if (v === true) return "开启 (true)";
    if (v === false) return "关闭 (false)";
    if (v === undefined || v === null || v === "") return "默认";
    return String(v);
  }

  function renderChainsAndSiteOpts(res) {
    const chains = Array.isArray(res?.chains) ? res.chains : [];
    const byKey = {};
    for (const c of chains) {
      if (c && c.key) byKey[c.key] = c;
    }
    if (byKey.skip) updateInlineHintFromChain(skipChainHint, byKey.skip);
    if (byKey.filename) updateInlineHintFromChain(filenameChainHint, byKey.filename);

    if (!chains.length) {
      chainListEl.classList.add("hidden");
      chainListEl.replaceChildren();
    } else {
      chainListEl.classList.remove("hidden");
      chainListEl.replaceChildren(
        el(
          "div",
          { class: "chain-head" },
          el("strong", { class: "sm" }, "配置继承链透视"),
          el("span", { class: "muted xs" }, "优先级从左到右（任务 → 站点档案 → 全局 → gallery-dl 内置），高亮为当前生效层")
        ),
        ...chains.map((c) => {
          const srcTone =
            c.effective_source === "task" || c.effective_source === "profile"
              ? "ok"
              : c.effective_source === "global"
                ? "info"
                : "neutral";
          const tierNodes = [];
          (c.tiers || []).forEach((t, idx) => {
            if (idx > 0) tierNodes.push(el("span", { class: "chain-arrow", "aria-hidden": "true" }, "→"));
            const cls = `chain-tier-pill${t.active ? " is-active" : !t.is_set ? " is-unset" : ""}`;
            tierNodes.push(
              el(
                "span",
                { class: cls, title: `${t.label}: ${t.is_set ? t.value : "留空"}` },
                `${t.label}: ${t.is_set ? t.value : "留空"}`
              )
            );
          });
          return el(
            "div",
            { class: "chain-row" },
            el(
              "div",
              { class: "chain-row-head" },
              el(
                "div",
                { class: "chain-row-title" },
                el("strong", { class: "xs" }, c.label || c.key),
                el("span", { class: `fl-badge ${srcTone}` }, c.effective_source_label || c.effective_source || "默认")
              ),
              el("code", { class: "chain-row-eff" }, String(c.effective ?? "—"))
            ),
            el("div", { class: "chain-tiers" }, ...tierNodes)
          );
        })
      );
    }

    const siteOpts = Array.isArray(res?.site_options_resolved) ? res.site_options_resolved : [];
    if (!siteOpts.length) {
      siteOptsDetails.classList.add("hidden");
      siteOptsBody.replaceChildren();
    } else {
      siteOptsDetails.classList.remove("hidden");
      siteOptsBody.replaceChildren(
        ...siteOpts.map((group) =>
          el(
            "div",
            { class: "stack xs-gap" },
            el(
              "div",
              { class: "row-actions sm-gap" },
              el("strong", { class: "xs" }, `${SITE_LABELS[group.site] || group.site} (${group.site})`),
              el("span", { class: "fl-badge neutral" }, `档案: ${group.profile_name}`)
            ),
            el(
              "div",
              { class: "site-opt-pills" },
              ...(group.options || []).map((o) =>
                el(
                  "span",
                  {
                    class: `chain-tier-pill${o.source === "profile" ? " is-active" : ""}`,
                    title: `${o.label} = ${formatOptionVal(o.value)} (${o.source === "profile" ? "档案覆盖" : "gallery-dl 内置默认"})`,
                  },
                  `${o.key}: ${formatOptionVal(o.value)} [${o.source === "profile" ? "档案" : "内置"}]`
                )
              )
            )
          )
        )
      );
    }
  }

  function renderLocalFallback() {
    const outDir = state.subdir.trim() ? `/gallery-dl/${state.subdir.trim()}` : "/gallery-dl";
    const proxyVal =
      state.proxy_mode === "direct"
        ? "直连 (无代理)"
        : state.proxy_mode === "custom"
          ? state.proxy_url.trim() || "未填写（将直连）"
          : globalProxy || "直连 (未配全局代理)";
    const localArchiveName = state.archive_name.trim() || "archive.sqlite3";
    archivePathBadge.textContent = `/data/${localArchiveName}`;
    renderProfileSelectors();
    sitesRow.classList.add("hidden");
    chainListEl.classList.add("hidden");
    siteOptsDetails.classList.add("hidden");
    confDetails.classList.add("hidden");
    effGrid.replaceChildren(
      renderEffCard("输出目录", state.subdir.trim() ? "任务覆盖" : "默认", outDir),
      renderEffCard("代理", state.proxy_mode === "direct" ? "直连" : state.proxy_mode === "custom" ? "任务覆盖" : globalProxy ? "全局设置" : "直连", proxyVal),
      renderEffCard("Skip", state.skip_mode ? "任务覆盖" : "全局/默认", state.skip_mode || defaultSkip),
      renderEffCard(
        "文件名模板",
        state.filename_format.trim() ? "任务覆盖" : defaultFilename ? "全局设置" : "默认",
        state.filename_format.trim() || defaultFilename || "{filename}.{extension}"
      ),
      renderEffCard("Archive", state.use_archive ? (state.archive_backfill ? "启用+回填" : "已启用") : "未启用", state.use_archive ? `/data/${localArchiveName}` : "未启用")
    );
  }

  // Responses can arrive out of order; only the latest request may render (F-M7).
  let effectiveSeq = 0;
  const fetchEffective = debounce(async () => {
    const mySeq = ++effectiveSeq;
    const rawUrls = String(getContextUrls() || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
    try {
      const res = await api.post("/api/config/effective", {
        ...(taskId ? { task_id: Number(taskId) } : {}),
        urls: rawUrls,
        input_file: getInputFile() || "",
        simulate: Boolean(getSimulate()),
        ...getPayload(),
      });
      if (mySeq !== effectiveSeq) return;
      if (!res || !res.fields) {
        renderLocalFallback();
        return;
      }
      cmdCode.textContent = res.command || cmdCode.textContent;
      const sites = Array.isArray(res.sites) ? res.sites : [];
      const resolvedProfiles = res.resolved_profiles && typeof res.resolved_profiles === "object" ? res.resolved_profiles : {};
      renderProfileSelectors(sites);
      if (sites.length) {
        sitesRow.classList.remove("hidden");
        sitesRow.replaceChildren(
          el("span", { class: "muted xs" }, "识别站点："),
          ...sites.map((s) => {
            const rp = resolvedProfiles[s];
            return el("span", { class: "fl-badge info" }, rp?.name ? `${s} (${rp.name})` : s);
          })
        );
      } else {
        sitesRow.classList.add("hidden");
        sitesRow.replaceChildren();
      }

      const f = res.fields;
      const ppList = Array.isArray(f.postprocess) ? f.postprocess : [];
      const ppText = ppList.length
        ? ppList.map((p) => `${p.site === "*" ? "全部" : p.site}(${p.mode})`).join(", ")
        : "未启用";
      const ppTooltip = ppList
        .map((p) => `${p.site === "*" ? "全部" : p.site}: ${p.exec_command || p.mode}`)
        .join("\n");
      const proxyDisplay =
        f.proxy?.source === "task" && !f.proxy?.value
          ? "未填写（将直连）"
          : f.proxy?.value || "直连";
      const archiveFilename = f.archive?.archive_name || (state.use_archive ? state.archive_name.trim() || "archive.sqlite3" : "archive.sqlite3");
      const dedupList = Array.isArray(f.archive?.dedup_profiles) ? f.archive.dedup_profiles : [];
      const dedupSuffix = dedupList.length ? ` (+ 去重参考: ${dedupList.map((d) => d.name).join(", ")})` : "";
      archivePathBadge.textContent = `/data/${archiveFilename}`;

      effGrid.replaceChildren(
        renderEffCard("输出目录", formatSource(f.subdir?.source), res.base_directory || f.subdir?.value || "/gallery-dl"),
        renderEffCard("代理", formatSource(f.proxy?.source), proxyDisplay),
        renderEffCard("Skip", formatSource(f.skip?.source), String(f.skip?.value ?? defaultSkip)),
        renderEffCard("文件名模板", formatSource(f.filename?.source), String(f.filename?.value || defaultFilename || "{filename}.{extension}")),
        renderEffCard(
          "Archive / 后处理",
          f.archive?.value ? `${f.archive?.backfill ? "回填" : "去重"} (${formatSource(f.archive?.source)})` : "未启用",
          `${f.archive?.value ? `/data/${archiveFilename}${dedupSuffix}` : "Archive 关"} · ${ppText}`,
          ppTooltip
        )
      );
      renderChainsAndSiteOpts(res);

      if (res.config_json) {
        confJsonCode.textContent = res.config_json;
        confDetails.classList.remove("hidden");
      } else {
        confDetails.classList.add("hidden");
      }
    } catch {
      if (mySeq !== effectiveSeq) return;
      renderLocalFallback();
    }
  }, 220);

  function emitChange() {
    onChange(getPayload());
    fetchEffective();
  }

  function getPayload() {
    return {
      proxy_mode: state.proxy_mode,
      proxy_url: state.proxy_mode === "custom" ? state.proxy_url.trim() : "",
      skip_mode: state.skip_mode,
      subdir: state.subdir.trim(),
      filename_format: state.filename_format.trim(),
      extra_args: state.extra_args.trim(),
      use_archive: Boolean(state.use_archive),
      archive_backfill: Boolean(state.use_archive && state.archive_backfill),
      archive_name: state.use_archive ? state.archive_name.trim() : "",
      archive_dedup_profiles: state.use_archive ? [...state.archive_dedup_profiles] : [],
      site_profiles: { ...state.site_profiles },
      postprocess_mode: state.postprocess_mode,
      postprocess_date_field: state.postprocess_mode === "enabled" ? state.postprocess_date_field.trim() : "",
      postprocess_command: state.postprocess_mode === "custom" ? state.postprocess_command.trim() : "",
    };
  }

  const skipFieldNode = field("Skip 增量中止策略", skipSelect);
  skipFieldNode.appendChild(skipChainHint);
  const filenameFieldNode = field("文件名模板覆盖", filenameInput);
  filenameFieldNode.appendChild(filenameChainHint);

  const baseOptionsCard = el(
    "div",
    { class: "subsection" },
    el(
      "div",
      { class: "subsection-head" },
      el(
        "span",
        { class: "subsection-title" },
        icon("sliders", 15),
        "下载与命名参数",
        helpTip("任务级覆盖项；留空项将按 站点档案 → 全局设置 → gallery-dl 内置默认 逐级继承")
      )
    ),
    el(
      "div",
      { class: "options-grid" },
      field("代理策略", proxySelect),
      skipFieldNode
    ),
    proxyUrlField,
    skipCustomField,
    el(
      "div",
      { class: "options-grid" },
      field("输出子目录", subdirInput),
      filenameFieldNode
    ),
    field("额外 CLI 参数", extraArgsInput, {
      tooltip: "原样附加到 gallery-dl 命令行，例如 --range 1-100 --filesize-max 50M",
    })
  );

  root.append(
    profileBindCard,
    baseOptionsCard,
    archiveCard,
    postCard,
    previewBox
  );

  renderLocalFallback();
  ensureProfilesLoaded();
  fetchEffective();

  return {
    el: root,
    getPayload,
    refreshPreview: fetchEffective,
  };
}
