import { api } from "../api.js";
import { el, toast, confirmModal, healthBadge, copyText, SITE_LABELS, SITE_DOMAINS, debounce, fmtTimeShort } from "../util.js";
import { navigate } from "../router.js";
import { pageHead, cardHead, breadcrumb, field, metaList, infoBar, helpTip } from "../ui.js";
import { icon } from "../icons.js";
import {
  ICON_PROVIDERS,
  ICON_VARIANTS,
  defaultSlugForProvider,
  siteIconTile,
} from "../site-icons.js";

export async function renderSiteDetail(container, route, ctx) {
  let destroyed = false;
  const routeProfileId = route.profileId ? Number(route.profileId) : null;
  const routeSite = route.site || "";
  if (!routeProfileId && !routeSite) {
    navigate("#sites");
    return () => {
      destroyed = true;
    };
  }

  let siteInfo = null;
  let overviewRes = null;
  let profilesRes = null;
  try {
    [siteInfo, overviewRes, profilesRes] = await Promise.all([
      routeProfileId
        ? api.get(`/api/site-profiles/${encodeURIComponent(routeProfileId)}`)
        : api.get(`/api/config/site/${encodeURIComponent(routeSite)}`),
      api.get("/api/config/overview").catch(() => null),
      api.get("/api/site-profiles").catch(() => null),
    ]);
  } catch (err) {
    if (!destroyed) {
      toast(`加载站点档案失败：${err.message}`, "danger");
      navigate("#sites");
    }
    return () => {
      destroyed = true;
    };
  }
  if (destroyed) return;

  const info = siteInfo || { site: routeSite, postprocess_config: {}, cookie_keys: [] };
  const site = info.site || routeSite;
  if (!site) {
    navigate("#sites");
    return () => {
      destroyed = true;
    };
  }
  const profileId = info.id ?? routeProfileId ?? null;

  const allProfiles = Array.isArray(profilesRes?.profiles) ? profilesRes.profiles : [];
  const healthItem =
    (profileId ? allProfiles.find((x) => Number(x.id) === Number(profileId)) : null) ||
    allProfiles.find((x) => x.site === site && x.is_default) ||
    allProfiles.find((x) => x.site === site) ||
    {};
  const ppCfg = info.postprocess_config || {};
  const defaultSkip = overviewRes?.default_skip || "abort:7";
  const defaultFilename = overviewRes?.default_filename || "";
  const globalProxy = overviewRes?.settings?.global_proxy || "";

  const schema = info.schema || {};
  const builtin = schema.builtin_defaults || {};
  const authFields = Array.isArray(schema.auth_fields) ? schema.auth_fields : ["cookies", "username", "password"];
  const advancedAuthFields = Array.isArray(schema.advanced_auth_fields) ? schema.advanced_auth_fields : [];
  const fieldDefs = schema.field_defs || {};
  const siteOptionDefs = Array.isArray(schema.site_options) ? schema.site_options : [];
  const siblingProfiles = Array.isArray(info.sibling_profiles)
    ? info.sibling_profiles
    : allProfiles.filter((x) => x.site === site);

  // Profile metadata inputs
  const profileNameIn = el("input", {
    type: "text",
    required: true,
    value: info.name || "默认",
    placeholder: "例如 默认 / 小号 / 点赞专用",
  });
  const isDefaultChk = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    checked: Boolean(info.is_default || !profileId),
  });
  const profileNotesIn = el("input", {
    type: "text",
    value: info.notes || "",
    placeholder: "可选备注，例如账号用途、登录设备等",
  });
  const accountIdIn = el("input", {
    type: "text",
    value: info.account_id || "",
    placeholder: "例如 100001234567（留空可从 Cookie twid 自动提取）",
  });
  const accountHandleIn = el("input", {
    type: "text",
    value: info.account_handle ? `@${info.account_handle}` : "",
    placeholder: "例如 @username（用于脚本回传校验）",
  });

  // Credentials & Cookies inputs
  const defOf = (k) => fieldDefs[k] || {};
  const usernameIn = el("input", {
    type: "text",
    value: info.username || "",
    placeholder: defOf("username").placeholder || "账号 / Username（可选）",
  });
  const passwordIn = el("input", {
    type: "password",
    value: "",
    placeholder: info.has_password ? "已保存密码（留空保持不变）" : defOf("password").placeholder || "密码（可选）",
  });
  const clearPasswordChk = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    onChange: (e) => {
      passwordIn.disabled = e.target.checked;
    },
  });
  const apiKeyIn = el("input", {
    type: "password",
    value: "",
    placeholder: info.has_api_key ? "已保存 API Key（留空保持不变）" : defOf("api-key").placeholder || "API Key（可选）",
  });
  const clearApiKeyChk = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    onChange: (e) => {
      apiKeyIn.disabled = e.target.checked;
    },
  });
  const userIdIn = el("input", {
    type: "text",
    value: info.user_id || "",
    placeholder: defOf("user-id").placeholder || "User ID（可选）",
  });
  const refreshTokenIn = el("input", {
    type: "password",
    value: "",
    placeholder: info.has_refresh_token
      ? "已保存 Refresh Token（留空保持不变）"
      : defOf("refresh-token").placeholder || "OAuth refresh_token（留空保持不变）",
  });
  const clearRefreshTokenChk = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    onChange: (e) => {
      refreshTokenIn.disabled = e.target.checked;
    },
  });
  const browserIn = el("input", {
    type: "text",
    value: info.browser || "",
    placeholder: defOf("browser").placeholder || "例如 firefox 或 chrome（可选）",
  });
  const uaIn = el("input", {
    type: "text",
    value: info.user_agent || "",
    placeholder: defOf("user-agent").placeholder || "自定义 User-Agent（可选）",
  });

  const cookiesIn = el("textarea", {
    rows: 4,
    placeholder:
      defOf("cookies").placeholder ||
      "粘贴任意格式的 Cookie（JSON 对象、EditThisCookie JSON 数组、Netscape cookies.txt 或 key=value; ...），留空保持现有已存 Cookie 不变",
  });
  const clearCookiesChk = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    onChange: (e) => {
      cookiesIn.disabled = e.target.checked;
    },
  });

  const extraConfigObj = info.extra_config && typeof info.extra_config === "object" ? info.extra_config : {};
  const extraConfigIn = el("textarea", {
    rows: 3,
    class: "mono",
    placeholder: '{"key": "value"}',
  });
  extraConfigIn.value = Object.keys(extraConfigObj).length ? JSON.stringify(extraConfigObj, null, 2) : "";

  // Site-specific extractor options inputs
  const siteOptionInputs = {};
  for (const opt of siteOptionDefs) {
    const rawVal = info.site_options?.[opt.key];
    const hasDef = opt.default !== undefined && opt.default !== null && opt.default !== "";
    let ctrl;
    if (opt.type === "bool") {
      const defLabel =
        opt.default === true
          ? "默认（gallery-dl 内置: 开启 true）"
          : opt.default === false
            ? "默认（gallery-dl 内置: 关闭 false）"
            : "默认（gallery-dl 内置）";
      ctrl = el(
        "select",
        null,
        el("option", { value: "", selected: rawVal === undefined || rawVal === null }, defLabel),
        el("option", { value: "true", selected: rawVal === true }, "开启 (true)"),
        el("option", { value: "false", selected: rawVal === false }, "关闭 (false)")
      );
    } else if (opt.type === "select" && Array.isArray(opt.options)) {
      const strVal = rawVal === undefined || rawVal === null ? "" : String(rawVal);
      ctrl = el(
        "select",
        null,
        ...opt.options.map((o) => {
          const isEmptyOpt = String(o.value ?? "") === "";
          const optText = isEmptyOpt && hasDef ? `默认（gallery-dl 内置: ${opt.default}）` : o.label || String(o.value ?? "");
          return el("option", { value: String(o.value ?? ""), selected: String(o.value ?? "") === strVal }, optText);
        })
      );
    } else {
      ctrl = el("input", {
        type: "text",
        value: rawVal === undefined || rawVal === null ? "" : String(rawVal),
        placeholder: opt.placeholder || (hasDef ? `默认: ${opt.default}` : ""),
      });
    }
    siteOptionInputs[opt.key] = { opt, ctrl };
  }

  // Site extractor skip, filename & archive_name
  const builtinSkip = builtin.skip || "true";
  const builtinFilename = builtin.filename || "{filename}.{extension}";
  const skipIn = el("input", {
    type: "text",
    value: info.skip || "",
    placeholder: defaultSkip ? `留空继承全局 (${defaultSkip})` : `留空继承内置 (${builtinSkip})`,
  });
  const filenameIn = el("input", {
    type: "text",
    value: info.filename || "",
    placeholder: defaultFilename ? `留空继承全局 (${defaultFilename})` : `留空继承内置 (${builtinFilename})`,
  });
  const archiveNameIn = el("input", {
    type: "text",
    value: info.archive_name || "",
    placeholder: "留空共用 archive.sqlite3，如 twitter-alt.sqlite3",
  });

  // ExifTool site postprocess controls
  const ppEnabled = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    checked: Boolean(info.postprocess_enabled),
  });
  const ppModeSel = el(
    "select",
    null,
    el("option", { value: "builtin", selected: (ppCfg.mode || "builtin") === "builtin" }, "内置 ExifTool 时间与标签写入"),
    el("option", { value: "custom", selected: ppCfg.mode === "custom" }, "自定义 exec 后处理命令")
  );
  const ppDateIn = el("input", {
    type: "text",
    value: ppCfg.date_template || "{date:%Y-%m-%dT%H:%M:%S}",
    placeholder: "{date:%Y-%m-%dT%H:%M:%S}",
  });
  const ppExtraIn = el("input", {
    type: "text",
    value: ppCfg.extra_args || "",
    placeholder: "额外 ExifTool 参数，如 -TagsFromFile ...",
  });
  const ppCustomIn = el("input", {
    type: "text",
    value: ppCfg.custom_command || "",
    placeholder: 'python3 /path/script.py {_path} 或 JSON 数组 ["cmd", ...]',
  });

  const ppPreviewCmd = el("pre", { class: "cmd-preview" }, info.postprocess_preview?.exec_command || "(未启用)");
  const ppBuiltinBox = el(
    "div",
    { class: `form-grid-2${ppModeSel.value === "custom" ? " hidden" : ""}` },
    field("日期字段模板", ppDateIn),
    field("额外 ExifTool 参数", ppExtraIn)
  );
  const ppCustomBox = el(
    "div",
    { class: `field${ppModeSel.value === "custom" ? "" : " hidden"}` },
    el("label", null, "自定义指令"),
    ppCustomIn
  );

  const refreshPpPreview = debounce(async () => {
    if (!ppEnabled.checked) {
      ppPreviewCmd.textContent = "(已禁用)";
      return;
    }
    try {
      const res = await api.post("/api/config/postprocess-preview", {
        mode: ppModeSel.value,
        date_template: ppDateIn.value,
        extra_args: ppExtraIn.value,
        custom_command: ppCustomIn.value,
      });
      ppPreviewCmd.textContent = [
        res?.exec_command,
        res?.exiftool_image_cmd ? `\n# 图片命令:\n${res.exiftool_image_cmd}` : "",
        res?.exiftool_video_cmd ? `\n# 视频命令:\n${res.exiftool_video_cmd}` : "",
      ]
        .filter(Boolean)
        .join("\n");
    } catch (err) {
      ppPreviewCmd.textContent = `预览失败: ${err.message}`;
    }
  }, 200);

  ppModeSel.addEventListener("change", () => {
    ppBuiltinBox.classList.toggle("hidden", ppModeSel.value === "custom");
    ppCustomBox.classList.toggle("hidden", ppModeSel.value !== "custom");
    refreshPpPreview();
  });
  [ppEnabled, ppDateIn, ppExtraIn, ppCustomIn].forEach((n) => n.addEventListener("input", refreshPpPreview));
  ppEnabled.addEventListener("change", refreshPpPreview);

  // Probe (-K) card
  const sampleDomain = (SITE_DOMAINS[site] || [`${site}.com`])[0];
  const probeUrlIn = el("input", {
    type: "url",
    placeholder: `https://${sampleDomain}/...`,
  });
  const probeCustomProxyIn = el("input", {
    type: "text",
    placeholder: "http://127.0.0.1:7890 或 socks5://...",
    class: "hidden",
  });
  const probeProxySel = el(
    "select",
    {
      onChange: (e) => {
        probeCustomProxyIn.classList.toggle("hidden", e.target.value !== "custom");
      },
    },
    el("option", { value: "inherit" }, globalProxy ? `全局代理 (${globalProxy})` : "直连（无全局代理）"),
    el("option", { value: "direct" }, "强制直连"),
    el("option", { value: "custom" }, "自定义代理")
  );
  const probeResultWrap = el("div", { class: "stack sm-gap hidden" });
  const runProbe = async () => {
    const u = probeUrlIn.value.trim();
    if (!u) {
      toast("请输入一个该站点的测试 URL", "danger");
      return;
    }
    probeBtn.disabled = true;
    probeBtn.textContent = "解析中…";
    probeResultWrap.classList.remove("hidden");
    probeResultWrap.replaceChildren(
      el("div", { class: "fl-infobar sm" }, "正在调用 gallery-dl -K 探测元信息与登录态…")
    );
    try {
      const res = await api.post("/api/probe-metadata", {
        url: u,
        ...(profileId ? { profile_id: profileId } : {}),
        proxy_mode: probeProxySel.value,
        proxy_url: probeProxySel.value === "custom" ? probeCustomProxyIn.value.trim() : "",
      });
      if (destroyed) return;
      const nodes = [];
      if (res?.ok) {
        toast("元数据探测完成");
        const keys = Array.isArray(res.keys) ? res.keys : [];
        if (keys.length) {
          nodes.push(
            el(
              "div",
              { class: "fl-sub-card stack xs-gap" },
              el("div", { class: "muted xs" }, `解析到 ${keys.length} 个元数据字段（点击日期字段可直接填入 ExifTool 日期模板，点击普通字段可复制占位符）：`),
              el(
                "div",
                { class: "row-actions xs-gap", style: { flexWrap: "wrap" } },
                ...keys.slice(0, 60).map((k) =>
                  el(
                    "button",
                    {
                      type: "button",
                      class: "fl-btn subtle xs",
                      title: k.sample ? `示例: ${k.sample}` : k.key,
                      onClick: () => {
                        if (k.is_date) {
                          ppDateIn.value = `{${k.key}:%Y-%m-%dT%H:%M:%S}`;
                          refreshPpPreview();
                          toast(`已将 {${k.key}:%Y-%m-%dT%H:%M:%S} 填入日期模板`);
                        } else {
                          copyText(`{${k.key}}`, `已复制 {${k.key}}`);
                        }
                      },
                    },
                    el("span", { class: `fl-badge ${k.is_date ? "ok" : "neutral"}` }, k.is_date ? "日期" : "字段"),
                    el("code", null, k.key),
                    k.sample ? el("span", { class: "muted xs truncate", style: { maxInlineSize: "140px" } }, k.sample) : null
                  )
                )
              )
            )
          );
        }
      } else {
        toast(res?.error || "探测返回异常", "danger");
        nodes.push(infoBar({ tone: "danger", title: "探测异常", body: res?.error || "未解析到字段" }));
      }
      if (res?.raw_preview) {
        nodes.push(
          el(
            "details",
            { class: "fl-expander" },
            el("summary", { class: "fl-expander-head" }, "查看原始 -K 输出"),
            el("div", { class: "fl-expander-body" }, el("pre", { class: "cmd-preview" }, res.raw_preview))
          )
        );
      }
      probeResultWrap.replaceChildren(...nodes);
    } catch (err) {
      if (destroyed) return;
      probeResultWrap.replaceChildren(infoBar({ tone: "danger", title: "探测失败", body: err.message }));
      toast(`探测失败：${err.message}`, "danger");
    } finally {
      probeBtn.disabled = false;
      probeBtn.textContent = "执行 -K 探测";
    }
  };
  const probeBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm",
      onClick: runProbe,
    },
    icon("zap", 14),
    "执行 -K 探测"
  );
  probeUrlIn.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runProbe();
    }
  });

  // Compact link to dedicated Twitter likes sync page (only when site === "twitter")
  let twitterCard = null;
  if (site === "twitter") {
    twitterCard = infoBar({
      tone: "info",
      iconName: "activity",
      title: "Twitter / X 永久红心同步已拆分至侧栏与设置页",
      body: "可在侧栏「Twitter 同步」查看各凭据统计与导入记录，或在系统设置中管理同步令牌与账号校验。",
      actions: [
        el("a", { class: "fl-btn sm", href: "#twitter-sync" }, "查看统计"),
        el("a", { class: "fl-btn sm", href: "#settings/twitter-sync" }, "同步设置", icon("chevron-right", 13)),
      ],
    });
  }

  const siteDomainsList = healthItem.domains || SITE_DOMAINS[site] || [];
  let iconState = info.icon_config
    ? {
        provider: info.icon_config.provider || "auto",
        slug: info.icon_config.slug || "",
        variant: info.icon_config.variant || "auto",
        file: info.icon_config.file || "",
      }
    : { provider: "auto", slug: "", variant: "auto", file: "" };

  const headIconSlot = el("span", { style: { display: "inline-flex" } });
  const iconPreviewSlot = el("span", { style: { display: "inline-flex" } });
  const iconStatusEl = el("span", { class: "muted xs" }, "正在解析图标…");
  const iconResetBtn = el(
    "button",
    {
      type: "button",
      class: "fl-icon-btn site-icon-reset-btn",
      title: "恢复默认自动图标",
      "aria-label": "恢复默认自动图标",
    },
    icon("x", 13)
  );

  const iconProviderSel = el(
    "select",
    { "aria-label": "图标提供商" },
    ...ICON_PROVIDERS.map((p) =>
      el("option", { value: p.id, selected: (iconState.provider === "upload" ? "auto" : iconState.provider) === p.id }, p.label)
    )
  );
  const iconVariantSel = el(
    "select",
    { "aria-label": "图标色调版本" },
    ...ICON_VARIANTS.map((v) =>
      el("option", { value: v.id, selected: (iconState.variant || "auto") === v.id }, v.label)
    )
  );
  const iconSlugIn = el("input", {
    type: "text",
    value: iconState.slug || "",
    placeholder: defaultSlugForProvider(site, iconProviderSel.value, siteDomainsList) || "图标标识 / 域名",
    "aria-label": "图标标识或域名",
  });
  const iconSlugWrap = el(
    "div",
    { class: "field site-icon-slug-field" },
    el("label", null, "图标标识 (Slug / 域名)"),
    iconSlugIn
  );
  const iconFileInput = el("input", {
    type: "file",
    accept: ".svg,.png,.webp,.jpg,.jpeg,.ico",
    class: "visually-hidden",
  });
  const iconUploadBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm",
      onClick: () => iconFileInput.click(),
    },
    icon("upload", 14),
    el("span", null, "上传图标")
  );

  function refreshIconUI() {
    const isUpload = iconState.provider === "upload" && Boolean(iconState.file);
    const hasCustom =
      isUpload ||
      (iconState.provider && iconState.provider !== "auto") ||
      (iconState.variant && iconState.variant !== "auto") ||
      Boolean(iconState.slug);
    iconResetBtn.classList.toggle("hidden", !hasCustom);
    iconVariantSel.disabled = false;
    iconSlugWrap.classList.toggle("hidden", isUpload || iconProviderSel.value === "auto");

    const provMeta = ICON_PROVIDERS.find((p) => p.id === iconProviderSel.value);
    iconSlugIn.placeholder =
      defaultSlugForProvider(site, iconProviderSel.value, siteDomainsList) || provMeta?.placeholder || "图标标识";

    const previewTile = siteIconTile(site, {
      size: 22,
      className: "site-icon site-icon-preview-box",
      iconConfig: iconState,
      domains: siteDomainsList,
      onStatus: (st) => {
        if (destroyed) return;
        iconStatusEl.textContent = st?.message || "";
        iconStatusEl.className = st?.ok === false ? "xs text-warn" : "muted xs";
      },
    });
    const headTile = siteIconTile(site, {
      size: 18,
      className: "site-icon sm-head",
      iconConfig: iconState,
      domains: siteDomainsList,
    });
    iconPreviewSlot.replaceChildren(previewTile);
    headIconSlot.replaceChildren(headTile);
  }

  iconProviderSel.addEventListener("change", () => {
    const nextProv = iconProviderSel.value;
    const prevAutoDefault = defaultSlugForProvider(site, iconState.provider, siteDomainsList);
    iconState.provider = nextProv;
    iconState.file = "";
    if (nextProv === "auto") {
      if (!iconSlugIn.value.trim() || iconSlugIn.value.trim() === prevAutoDefault) {
        iconSlugIn.value = "";
        iconState.slug = "";
      }
    } else if (!iconSlugIn.value.trim() || iconSlugIn.value.trim() === prevAutoDefault) {
      const suggested = defaultSlugForProvider(site, nextProv, siteDomainsList);
      iconSlugIn.value = suggested;
      iconState.slug = suggested;
    } else {
      iconState.slug = iconSlugIn.value.trim().toLowerCase();
    }
    refreshIconUI();
  });

  iconVariantSel.addEventListener("change", () => {
    if (iconState.provider === "upload") {
      iconState.provider = iconProviderSel.value || "auto";
      iconState.file = "";
    }
    iconState.variant = iconVariantSel.value;
    refreshIconUI();
  });

  const debouncedSlugRefresh = debounce(() => {
    if (iconState.provider === "upload") {
      iconState.provider = iconProviderSel.value || "auto";
      iconState.file = "";
    }
    iconState.slug = iconSlugIn.value.trim().toLowerCase();
    refreshIconUI();
  }, 240);
  iconSlugIn.addEventListener("input", debouncedSlugRefresh);

  iconFileInput.addEventListener("change", async () => {
    const file = iconFileInput.files?.[0];
    iconFileInput.value = "";
    if (!file) return;
    iconUploadBtn.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const endpoint = profileId
        ? `/api/site-profiles/${encodeURIComponent(profileId)}/icon/upload`
        : `/api/config/site/${encodeURIComponent(site)}/icon/upload`;
      const res = await api.post(endpoint, fd);
      iconState = { ...(res?.icon_config || { provider: "upload", slug: "", variant: "normal", file: "" }) };
      iconProviderSel.value = "auto";
      iconVariantSel.value = "auto";
      iconSlugIn.value = "";
      refreshIconUI();
      await ctx?.refreshHeader?.();
      toast("已上传并应用自定义站点图标");
    } catch (err) {
      toast(`图标上传失败：${err.message}`, "danger");
    } finally {
      iconUploadBtn.disabled = false;
    }
  });

  iconResetBtn.addEventListener("click", async () => {
    iconResetBtn.disabled = true;
    try {
      const endpoint = profileId
        ? `/api/site-profiles/${encodeURIComponent(profileId)}/icon`
        : `/api/config/site/${encodeURIComponent(site)}/icon`;
      await api.del(endpoint);
      iconState = { provider: "auto", slug: "", variant: "auto", file: "" };
      iconProviderSel.value = "auto";
      iconVariantSel.value = "auto";
      iconSlugIn.value = "";
      refreshIconUI();
      await ctx?.refreshHeader?.();
      toast("已恢复默认自动图标");
    } catch (err) {
      toast(`重置图标失败：${err.message}`, "danger");
    } finally {
      iconResetBtn.disabled = false;
    }
  });

  const iconSection = el(
    "section",
    { class: "fl-card stack site-icon-editor" },
    cardHead("站点图标", {
      iconName: "image",
      subtitle: "选择品牌图标或上传自定义图片",
      tooltip: "支持 simple-icons、selfh.st、dashboardicons.com、2fa.directory 与自定义图片上传",
    }),
    el(
      "div",
      { class: "site-icon-preview-row" },
      el("div", { class: "site-icon-preview-chip" }, iconPreviewSlot, iconResetBtn),
      el(
        "div",
        { class: "stack xs-gap", style: { minWidth: 0, flex: 1 } },
        el("strong", { class: "sm" }, SITE_LABELS[site] || site),
        iconStatusEl
      ),
      iconUploadBtn,
      iconFileInput
    ),
    el(
      "div",
      { class: "site-icon-controls" },
      field("图标提供商", iconProviderSel),
      field("色调版本", iconVariantSel),
      iconSlugWrap
    )
  );
  refreshIconUI();

  const saveBtn = el("button", { type: "submit", class: "fl-btn accent" }, icon("save", 15), "保存配置档案");
  const cookieKeys = Array.isArray(info.cookie_keys) ? info.cookie_keys : [];

  const renderSingleAuthControl = (key) => {
    const def = defOf(key);
    const labelText = def.label || key;
    const hintText = def.hint || "";
    const wrapOpts = hintText ? { hint: hintText } : {};
    if (key === "cookies") {
      return el(
        "div",
        { class: "stack sm-gap" },
        cookieKeys.length
          ? el(
              "div",
              { class: "fl-sub-card stack xs-gap" },
              el("span", { class: "muted xs" }, `当前已存储 ${cookieKeys.length} 个 Cookie 字段：`),
              el("div", { class: "cookie-chips" }, ...cookieKeys.map((k) => el("span", { class: "fl-badge info" }, k)))
            )
          : infoBar({ tone: "", iconName: "info", title: "尚未保存站点 Cookie", body: "需要登录态的站点请在此粘贴 Cookie。" }),
        field(labelText, cookiesIn, {
          hint: hintText || "留空保持现有 Cookie 不变；会自动识别 JSON / Netscape / Header 格式",
        }),
        cookieKeys.length
          ? el(
              "label",
              { class: "switch-inline xs" },
              clearCookiesChk,
              el("span", null, "清空当前已保存的全部 Cookie")
            )
          : null
      );
    }
    if (key === "username") return field(labelText, usernameIn, wrapOpts);
    if (key === "user-id") return field(labelText, userIdIn, wrapOpts);
    if (key === "browser") return field(labelText, browserIn, wrapOpts);
    if (key === "user-agent") return field(labelText, uaIn, wrapOpts);
    if (key === "password") {
      return el(
        "div",
        { class: "field" },
        el("label", null, labelText),
        passwordIn,
        hintText ? el("span", { class: "hint" }, hintText) : null,
        info.has_password ? el("label", { class: "switch-inline xs" }, clearPasswordChk, el("span", null, "清空已保存密码")) : null
      );
    }
    if (key === "api-key") {
      return el(
        "div",
        { class: "field" },
        el("label", null, labelText),
        apiKeyIn,
        hintText ? el("span", { class: "hint" }, hintText) : null,
        info.has_api_key ? el("label", { class: "switch-inline xs" }, clearApiKeyChk, el("span", null, "清空已保存 API Key")) : null
      );
    }
    if (key === "refresh-token") {
      return el(
        "div",
        { class: "field" },
        el("label", null, labelText),
        refreshTokenIn,
        hintText ? el("span", { class: "hint" }, hintText) : null,
        info.has_refresh_token
          ? el("label", { class: "switch-inline xs" }, clearRefreshTokenChk, el("span", null, "清空已保存 Refresh Token"))
          : null
      );
    }
    return null;
  };

  const renderAuthGroup = (keys) => {
    const nodes = [];
    if (keys.includes("cookies")) {
      nodes.push(renderSingleAuthControl("cookies"));
    }
    const gridKeys = keys.filter((k) => k !== "cookies");
    if (gridKeys.length) {
      nodes.push(el("div", { class: "options-grid" }, ...gridKeys.map((k) => renderSingleAuthControl(k)).filter(Boolean)));
    }
    return nodes;
  };

  const profileMetaCard = el(
    "section",
    { class: "fl-card stack" },
    cardHead("档案信息", {
      iconName: "sliders",
      subtitle: "按账号或用途区分多套站点配置",
      tooltip: "同站点可建立多个账号或场景档案，并与定时任务或即时下载分别绑定。",
    }),
    el(
      "div",
      { class: "options-grid" },
      field("档案名称", profileNameIn, { hint: "例如 默认 / 主号 / 小号" }),
      field("档案备注", profileNotesIn)
    ),
    site === "twitter"
      ? el(
          "div",
          { class: "options-grid" },
          field("X 数字 UID (twid)", accountIdIn, {
            tooltip: "用于网页点赞脚本校验当前登录 X 账号是否匹配此凭据；保存完整 Cookie 时可自动提取。",
          }),
          field("X 用户名 (@handle)", accountHandleIn, {
            tooltip: "辅助身份校验字段；留空时仅通过数字 UID 校验。",
          })
        )
      : null,
    el("label", { class: "switch-inline" }, isDefaultChk, el("span", null, "设为该站点的默认配置档案"))
  );

  const credentialsCard = el(
    "section",
    { class: "fl-card stack" },
    cardHead(schema.is_curated ? "站点凭据与认证" : "凭据与认证（通用兼容模式）", {
      iconName: "key",
      subtitle: schema.is_curated
        ? `当前仅展示 ${SITE_LABELS[site] || site} 核心认证项`
        : "默认展示 Cookie 与账密",
      tooltip: schema.is_curated
        ? `已按 ${SITE_LABELS[site] || site} 特性精简展示所需字段，其余兼容认证项已收入下方折叠面板。`
        : "未收录站点默认展示 Cookie 与账密，其他认证字段与 JSON 覆盖见下方折叠面板。",
    }),
    ...renderAuthGroup(authFields),
    el(
      "details",
      { class: "fl-expander" },
      el("summary", { class: "fl-expander-head" }, "展开全部高级兼容字段"),
      el(
        "div",
        { class: "fl-expander-body stack" },
        ...(advancedAuthFields.length ? renderAuthGroup(advancedAuthFields) : []),
        field("高级 Extractor JSON 覆盖 (extra_config)", extraConfigIn, {
          tooltip: "可选 JSON 对象，用于设置未在上方列出的 gallery-dl extractor 参数。",
        })
      )
    )
  );

  const siteOptionsCard = siteOptionDefs.length
    ? el(
        "section",
        { class: "fl-card stack" },
        cardHead("站点专属抓取参数", {
          iconName: "zap",
          subtitle: `针对 ${SITE_LABELS[site] || site} 暴露的常用 gallery-dl 参数`,
        }),
        el(
          "div",
          { class: "site-options-grid" },
          ...siteOptionDefs.map((opt) =>
            field(opt.label || opt.key, siteOptionInputs[opt.key].ctrl, opt.hint ? { hint: opt.hint } : {})
          )
        )
      )
    : null;

  const form = el(
    "form",
    {
      class: "stack",
      onSubmit: async (e) => {
        e.preventDefault();
        const profileName = profileNameIn.value.trim();
        if (!profileName) {
          toast("档案名称不能为空", "danger");
          profileNameIn.focus();
          return;
        }
        let parsedExtra = {};
        const rawExtra = extraConfigIn.value.trim();
        if (rawExtra) {
          try {
            const tmp = JSON.parse(rawExtra);
            if (!tmp || typeof tmp !== "object" || Array.isArray(tmp)) {
              toast("extra_config 必须是 JSON 对象（例如 {\"key\": \"value\"}）", "danger");
              extraConfigIn.focus();
              return;
            }
            parsedExtra = tmp;
          } catch (err) {
            toast(`extra_config JSON 格式无效：${err.message}`, "danger");
            extraConfigIn.focus();
            return;
          }
        }
        const siteOptionsPayload = {};
        for (const [key, entry] of Object.entries(siteOptionInputs)) {
          const val = String(entry.ctrl.value ?? "").trim();
          if (!val) continue;
          if (entry.opt.type === "bool") {
            siteOptionsPayload[key] = val === "true";
          } else {
            siteOptionsPayload[key] = val;
          }
        }

        saveBtn.disabled = true;
        try {
          const iconPayload =
            iconState.provider === "upload" && iconState.file
              ? { provider: "upload", slug: "", variant: "normal", file: iconState.file }
              : {
                  provider: iconProviderSel.value,
                  slug: iconSlugIn.value.trim().toLowerCase(),
                  variant: iconVariantSel.value,
                };
          const payload = {
            name: profileName,
            is_default: isDefaultChk.checked,
            notes: profileNotesIn.value.trim(),
            archive_name: archiveNameIn.value.trim(),
            ...(site === "twitter"
              ? {
                  account_id: accountIdIn.value.trim(),
                  account_handle: accountHandleIn.value.trim(),
                }
              : {}),
            username: usernameIn.value,
            password: passwordIn.value,
            clear_password: clearPasswordChk.checked,
            api_key: apiKeyIn.value,
            clear_api_key: clearApiKeyChk.checked,
            user_id: userIdIn.value,
            refresh_token: refreshTokenIn.value,
            clear_refresh_token: clearRefreshTokenChk.checked,
            browser: browserIn.value,
            user_agent: uaIn.value,
            skip: skipIn.value,
            filename: filenameIn.value,
            cookies_input: cookiesIn.value,
            clear_cookies: clearCookiesChk.checked,
            site_options: siteOptionsPayload,
            extra_config: parsedExtra,
            postprocess_enabled: ppEnabled.checked,
            postprocess_type: ppModeSel.value,
            postprocess_date_field: ppDateIn.value,
            postprocess_extra_args: ppExtraIn.value,
            postprocess_command: ppCustomIn.value,
            icon_config: iconPayload,
          };
          const res = profileId
            ? await api.put(`/api/site-profiles/${encodeURIComponent(profileId)}`, payload)
            : await api.post("/api/site-profiles", { site, ...payload });
          toast(`已保存「${SITE_LABELS[site] || site} · ${profileName}」（当前 Cookie ${res?.cookie_count ?? 0} 项）`);
          await ctx?.refreshHeader?.();
          if (!destroyed) {
            if (!profileId && res?.profile?.id) {
              navigate(`#site/profile/${encodeURIComponent(res.profile.id)}`);
            } else {
              await renderSiteDetail(container, route, ctx);
            }
          }
        } catch (err) {
          toast(`保存失败：${err.message}`, "danger");
        } finally {
          saveBtn.disabled = false;
        }
      },
    },
    profileMetaCard,
    iconSection,
    credentialsCard,
    siteOptionsCard,
    el(
      "section",
      { class: "fl-card stack" },
      cardHead("抓取规则、Archive 与 ExifTool 后处理", {
        iconName: "settings",
        subtitle: "档案级抓取参数与默认后处理策略",
      }),
      el(
        "div",
        { class: "subsection" },
        el(
          "div",
          { class: "subsection-head" },
          el(
            "span",
            { class: "subsection-title" },
            icon("sliders", 15),
            "抓取与 Archive 覆盖",
            helpTip("留空项将按 全局设置 → gallery-dl 内置默认 继承；单任务可进一步覆盖")
          )
        ),
        el(
          "div",
          { class: "options-grid" },
          field("档案 Skip 覆盖", skipIn, {
            hint: defaultSkip
              ? `留空将沿用：全局设置 → ${defaultSkip}（gallery-dl 内置默认：${builtinSkip}）`
              : `留空将沿用：gallery-dl 内置默认 → ${builtinSkip}`,
          }),
          field("档案文件名模板 (filename)", filenameIn, {
            hint: defaultFilename
              ? `留空将沿用：全局设置 → ${defaultFilename}（gallery-dl 内置默认：${builtinFilename}）`
              : `留空将沿用：gallery-dl 内置默认 → ${builtinFilename}（全局未设置）`,
          })
        ),
        field("独立 Archive 数据库文件名", archiveNameIn, {
          hint: `留空默认：/data/${info.effective_archive_name || (info.is_default ? "archive.sqlite3" : `archive-${site}-${profileId || "new"}.sqlite3`)}`,
          tooltip: "仅填写单文件名（支持 .sqlite3 / .db）；任务级设置可再次覆盖此值。",
        })
      ),
      el(
        "div",
        { class: "subsection" },
        el(
          "div",
          { class: "subsection-head" },
          el("label", { class: "switch-inline" }, ppEnabled, el("strong", { class: "sm" }, "为该档案默认启用 ExifTool 后处理")),
          el("span", { class: "fl-badge neutral" }, "仅影响后处理模式为继承的任务")
        ),
        field("后处理方式", ppModeSel),
        ppBuiltinBox,
        ppCustomBox,
        ppPreviewCmd
      )
    ),
    el(
      "div",
      { class: "action-bar" },
      el(
        "button",
        {
          type: "button",
          class: "fl-btn danger sm",
          onClick: async () => {
            const label = info.name || site;
            const ok = await confirmModal({
              title: profileId ? "删除站点配置档案" : "删除站点自定义配置",
              message: profileId
                ? `确定删除「${SITE_LABELS[site] || site}」下的配置档案「${label}」吗？若当前为默认档案，将自动提升同站点另一个档案为默认。`
                : `确定清空并移除站点「${site}」在全局配置文件中的独立配置段吗？`,
              okText: "删除配置",
              danger: true,
            });
            if (!ok) return;
            try {
              if (profileId) {
                await api.del(`/api/site-profiles/${encodeURIComponent(profileId)}`);
              } else {
                await api.del(`/api/config/site/${encodeURIComponent(site)}`);
              }
              toast(`已删除「${SITE_LABELS[site] || site} · ${label}」`);
              await ctx?.refreshHeader?.();
              navigate("#sites");
            } catch (err) {
              toast(`删除失败：${err.message}`, "danger");
            }
          },
        },
        icon("trash", 14),
        "删除档案"
      ),
      saveBtn
    )
  );

  const probeSection = el(
    "section",
    { class: "fl-card stack" },
    cardHead("在线连通性与元数据探测 (-K)", {
      iconName: "link",
      subtitle: "验证目标 URL 解析与登录态",
      tooltip: "使用当前档案凭据调用 gallery-dl -K，在不下载媒体文件的情况下检查提取器输出。",
    }),
    el("div", { class: "input-with-btn" }, probeUrlIn, probeProxySel, probeBtn),
    probeCustomProxyIn,
    probeResultWrap
  );

  const domains = (healthItem.domains || SITE_DOMAINS[site] || []).join(", ");
  const taskIds = Array.isArray(healthItem.task_ids) ? healthItem.task_ids : [];
  const taskNames = Array.isArray(healthItem.task_names) ? healthItem.task_names : [];

  const siblingCreateBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm full",
      onClick: async () => {
        siblingCreateBtn.disabled = true;
        try {
          const nextName = `配置 ${siblingProfiles.length + 1}`;
          const res = await api.post("/api/site-profiles", { site, name: nextName });
          const newId = res?.profile?.id;
          toast(`已新增同站点档案「${nextName}」`);
          await ctx?.refreshHeader?.();
          if (newId) {
            navigate(`#site/profile/${encodeURIComponent(newId)}`);
          }
        } catch (err) {
          toast(`创建失败：${err.message}`, "danger");
        } finally {
          siblingCreateBtn.disabled = false;
        }
      },
    },
    icon("plus", 14),
    "新增同站点档案"
  );

  const siblingCard = el(
    "section",
    { class: "fl-card stack sm-gap" },
    cardHead("同站点配置档案", {
      iconName: "layers",
      subtitle: siblingProfiles.length > 1 ? `当前站点共有 ${siblingProfiles.length} 个档案` : "可为小号或不同场景新增独立档案",
    }),
    siblingProfiles.length
      ? el(
          "div",
          { class: "profile-siblings-list" },
          ...siblingProfiles.map((sp) => {
            const isCurrent = profileId && Number(sp.id) === Number(profileId);
            return el(
              "a",
              {
                class: `fl-btn xs profile-sibling-pill${isCurrent ? " active" : ""}`,
                href: `#site/profile/${encodeURIComponent(sp.id)}`,
              },
              el("span", null, sp.name),
              sp.is_default ? el("span", { class: "fl-badge ok" }, "默认") : null
            );
          })
        )
      : el("span", { class: "muted xs" }, "尚未建立档案记录"),
    siblingCreateBtn
  );

  const statusCard = el(
    "section",
    { class: "fl-card stack sm-gap" },
    cardHead("档案状态", { iconName: "shield" }),
    metaList([
      { label: "档案名称", value: info.name || "默认" },
      { label: "默认档案", value: info.is_default ? "是" : "否" },
      { label: "健康状态", node: healthBadge(healthItem.health || "unknown") },
      { label: "配置状态", node: info.configured || healthItem.configured ? el("span", { class: "status-pill ok" }, "已配置") : el("span", { class: "status-pill neutral" }, "未配置") },
      { label: "Cookie 数量", value: `${healthItem.cookie_count ?? cookieKeys.length} 项` },
      { label: "Archive 库", value: `/data/${info.effective_archive_name || info.archive_name || "archive.sqlite3"}` },
      { label: "关联任务", value: taskIds.length ? `${taskIds.length} 个` : "暂无" },
      { label: "最近运行", value: healthItem.last_run_at ? fmtTimeShort(healthItem.last_run_at) : "暂无记录" },
    ]),
    taskIds.length
      ? el(
          "div",
          { class: "row-actions xs-gap", style: { flexWrap: "wrap" } },
          ...taskIds.map((tid, idx) =>
            el("a", { class: "fl-badge info", href: `#task/${encodeURIComponent(tid)}` }, taskNames[idx] || `任务 #${tid}`)
          )
        )
      : null,
    healthItem.last_auth_error_summary
      ? infoBar({
          tone: "danger",
          title: "最近认证错误",
          body: healthItem.last_auth_error_summary,
          actions: healthItem.last_auth_error_run_id
            ? [el("a", { class: "fl-btn subtle xs", href: `#runs/${healthItem.last_auth_error_run_id}` }, `查看 Run #${healthItem.last_auth_error_run_id}`)]
            : [],
        })
      : null
  );

  const domainCard = el(
    "section",
    { class: "fl-card stack sm-gap" },
    cardHead("Extractor 信息", { iconName: "globe" }),
    metaList([
      { label: "Extractor", node: el("code", null, site) },
      { label: "能力 Schema", value: schema.is_curated ? "精简定制" : "通用兼容" },
      { label: "内置文件名", node: el("code", null, builtinFilename) },
      { label: "内置目录", node: el("code", null, builtin.directory_display || "{category}") },
      { label: "域名", value: domains || "—" },
      { label: "后处理", node: info.postprocess_enabled ? el("span", { class: "status-pill ok" }, "已启用") : el("span", { class: "status-pill neutral" }, "继承默认") },
    ]),
    el("a", { class: "fl-btn sm full", href: "#sites" }, icon("arrow-left", 14), "返回站点列表")
  );

  container.replaceChildren(
    el(
      "div",
      { class: "page-body" },
      breadcrumb([{ label: "站点与凭据", href: "#sites" }, { label: `${SITE_LABELS[site] || site}${info.name ? ` · ${info.name}` : ""}` }]),
      pageHead({
        eyebrow: "Site profile configuration",
        title: [
          headIconSlot,
          SITE_LABELS[site] || site,
          info.name ? el("span", { class: "fl-badge info" }, info.name) : null,
          info.is_default ? el("span", { class: "fl-badge ok" }, "默认") : null,
          healthBadge(healthItem.health || "unknown"),
        ].filter(Boolean),
        subtitle: `${site}${domains ? ` · ${domains}` : ""}`,
        actions: [el("a", { class: "fl-btn sm", href: "#sites" }, icon("arrow-left", 14), "返回列表")],
      }),
      el(
        "div",
        { class: "detail-layout" },
        el("div", { class: "detail-main" }, twitterCard, form, probeSection),
        el("aside", { class: "detail-aside" }, siblingCard, statusCard, domainCard)
      )
    )
  );

  return () => {
    destroyed = true;
  };
}
