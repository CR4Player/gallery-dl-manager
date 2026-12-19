import { api } from "../api.js";
import { el, toast, confirmModal, fmtTimeShort, fmtBytes } from "../util.js";
import { pageHead, cardHead, field, infoBar, emptyState, helpTip } from "../ui.js";
import { icon } from "../icons.js";
import { renderTwitterSyncTab } from "./twitter-sync.js";

const TABS = [
  { id: "general", label: "全局与代理", icon: "settings" },
  { id: "dedup", label: "载荷去重", icon: "layers" },
  { id: "auth", label: "访问控制", icon: "lock" },
  { id: "notifications", label: "通知渠道", icon: "bell" },
  { id: "twitter-sync", label: "X / Twitter 同步", icon: "activity" },
  { id: "cookies", label: "输入文件", icon: "folder" },
];

const CHANNEL_PROVIDERS = {
  telegram: {
    label: "Telegram Bot",
    desc: "通过 Bot API 推送到私聊或群组",
    defaults: { bot_token: "", chat_id: "", api_base: "https://api.telegram.org" },
    fields: [
      { prop: "bot_token", label: "Bot Token", secret: true, writeOnly: true, placeholder: "123456:ABC-DEF..." },
      { prop: "chat_id", label: "Chat ID", placeholder: "-1001234567890" },
      { prop: "api_base", label: "API Base URL", placeholder: "https://api.telegram.org", tooltip: "自建反代地址时填写，默认使用官方 API" },
    ],
  },
  feishu: {
    label: "飞书 / Lark 群机器人",
    desc: "群自定义机器人 Webhook（支持签名校验）",
    defaults: { webhook_url: "", secret: "" },
    fields: [
      { prop: "webhook_url", label: "Webhook URL", writeOnly: true, placeholder: "https://open.feishu.cn/open-apis/bot/v2/hook/..." },
      { prop: "secret", label: "签名校验密钥（可选）", secret: true, writeOnly: true },
    ],
  },
  bark: {
    label: "Bark (iOS)",
    desc: "推送到 iPhone / iPad Bark App",
    defaults: { server_url: "https://api.day.app", device_key: "", group: "gallery-dl" },
    fields: [
      { prop: "server_url", label: "服务器地址", placeholder: "https://api.day.app" },
      { prop: "device_key", label: "Device Key", secret: true, writeOnly: true },
      { prop: "group", label: "分组标签", placeholder: "gallery-dl" },
    ],
  },
  webhook: {
    label: "自定义 Webhook",
    desc: "向任意 HTTP 端点 POST JSON 告警载荷",
    defaults: { url: "", headers_json: "{}" },
    fields: [
      { prop: "url", label: "目标 URL", writeOnly: true, placeholder: "https://your-webhook.example/hook" },
      { prop: "headers_json", label: "自定义 Headers (JSON)", writeOnly: true, placeholder: '{"Authorization": "Bearer ..."}' },
    ],
  },
};

function settingRow(title, description, control, { tooltip = "" } = {}) {
  return el(
    "div",
    { class: "setting-row" },
    el(
      "div",
      { class: "setting-text" },
      el("div", { class: "setting-text-title" }, el("strong", null, title), tooltip ? helpTip(tooltip) : null),
      description ? el("span", null, description) : null
    ),
    el("div", { class: "setting-control" }, control)
  );
}

export async function renderSettings(container, route, ctx) {
  let destroyed = false;
  // Gone once cleaned up, or once the router has moved on (cleanup only arrives after render returns).
  const isGone = () => destroyed || Boolean(ctx?.isStale?.());
  const activeTab = TABS.some((t) => t.id === route.tab) ? route.tab : "general";

  const navEl = el(
    "nav",
    { class: "settings-nav", "aria-label": "设置分类" },
    ...TABS.map((t) =>
      el(
        "a",
        {
          class: "settings-nav-link",
          href: `#settings/${t.id}`,
          "aria-current": t.id === activeTab ? "page" : undefined,
        },
        icon(t.icon, 16),
        el("span", null, t.label)
      )
    )
  );

  const bodyEl = el(
    "div",
    { class: "settings-content" },
    el(
      "div",
      { class: "fl-infobar" },
      el("span", { class: "infobar-icon" }, el("span", { class: "spinner" })),
      el("div", { class: "infobar-body" }, "正在载入设置项…")
    )
  );

  container.replaceChildren(
    el(
      "div",
      { class: "page-body" },
      pageHead({
        eyebrow: "Settings",
        title: "设置",
        subtitle: "全局下载策略、访问控制、通知渠道与同步配置",
      }),
      el("div", { class: "settings-layout" }, navEl, bodyEl)
    )
  );

  requestAnimationFrame(() => {
    if (!isGone() && window.matchMedia("(max-width: 900px)").matches) {
      navEl.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "center" });
    }
  });

  const isStale = isGone;
  if (activeTab === "general") {
    await renderGeneralTab(bodyEl, ctx, isStale);
  } else if (activeTab === "dedup") {
    await renderDedupTab(bodyEl, isStale);
  } else if (activeTab === "auth") {
    await renderAuthTab(bodyEl, isStale);
  } else if (activeTab === "notifications") {
    await renderNotificationsTab(bodyEl, isStale);
  } else if (activeTab === "twitter-sync") {
    await renderTwitterSyncTab(bodyEl, isStale);
  } else if (activeTab === "cookies") {
    await renderCookiesTab(bodyEl, isStale);
  }

  return () => {
    destroyed = true;
  };
}

async function renderGeneralTab(root, ctx, isStale = () => false) {
  const overview = await api.get("/api/config/overview");
  if (isStale()) return;
  const settings = overview?.settings || {};
  const downloader = overview?.downloader || {};

  const proxyIn = el("input", {
    type: "text",
    value: settings.global_proxy || "",
    placeholder: "http://host.docker.internal:7890",
  });
  const skipIn = el("input", {
    type: "text",
    value: overview?.default_skip ?? "",
    placeholder: "留空按内置默认 true 处理（推荐如 abort:7）",
  });
  const filenameIn = el("input", {
    type: "text",
    value: overview?.default_filename || "",
    placeholder: "留空沿用各站点内置默认模板，如 [{date:%Y-%m-%d}] {id}.{extension}",
  });
  const concIn = el("input", { type: "number", min: "1", max: "8", value: settings.max_concurrency ?? 1 });
  const retDaysIn = el("input", { type: "number", min: "1", max: "365", value: settings.log_retention_days ?? 30 });
  const retriesIn = el("input", { type: "number", min: "0", max: "20", value: downloader.retries ?? 4 });
  const timeoutIn = el("input", { type: "number", min: "5", max: "300", step: "1", value: downloader.timeout ?? 30 });
  const ppSitesIn = el("input", {
    type: "text",
    value: Array.isArray(settings.postprocess_default_sites) ? settings.postprocess_default_sites.join(", ") : "twitter",
    placeholder: "例如 twitter, bluesky",
  });
  const dedupToggle = el("input", {
    type: "checkbox",
    role: "switch",
    switch: true,
    checked: settings.payload_dedup_enabled !== false,
  });

  const proxyStatus = el("div", { class: "hint hidden" });

  const testProxyBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm",
      onClick: async () => {
        const p = proxyIn.value.trim();
        testProxyBtn.disabled = true;
        proxyStatus.classList.remove("hidden");
        proxyStatus.textContent = "正在测试连通性…";
        try {
          const res = await api.post("/api/config/proxy-test", { proxy_url: p });
          proxyStatus.textContent = res?.ok
            ? `连接成功（HTTP ${res.status}）${res.detail ? ` · ${res.detail}` : ""}`
            : `连接失败：${res?.detail || "不可达"}`;
          toast(res?.ok ? "代理连通性正常" : "代理连通性测试失败", res?.ok ? "info" : "danger");
        } catch (err) {
          proxyStatus.textContent = `测试失败：${err.message}`;
          toast(`代理测试失败：${err.message}`, "danger");
        } finally {
          testProxyBtn.disabled = false;
        }
      },
    },
    icon("zap", 14),
    "测试连通性"
  );

  const saveBtn = el("button", { type: "submit", class: "fl-btn accent" }, icon("save", 15), "保存全局配置");

  root.replaceChildren(
    el(
      "form",
      {
        class: "fl-card stack",
        onSubmit: async (e) => {
          e.preventDefault();
          saveBtn.disabled = true;
          try {
            const ppSites = ppSitesIn.value
              .split(/[,，\s]+/)
              .map((s) => s.trim())
              .filter(Boolean);
            await api.put("/api/config/settings", {
              global_proxy: proxyIn.value.trim(),
              default_skip: skipIn.value.trim(),
              default_filename: filenameIn.value.trim(),
              max_concurrency: Number(concIn.value || 1),
              log_retention_days: Number(retDaysIn.value || 30),
              retries: Number(retriesIn.value || 4),
              timeout: Number(timeoutIn.value || 30),
              postprocess_default_sites: ppSites,
              payload_dedup_enabled: Boolean(dedupToggle.checked),
            });
            toast("已保存全局设置并生成配置快照");
            await ctx?.refreshHeader?.();
          } catch (err) {
            toast(`保存失败：${err.message}`, "danger");
          } finally {
            saveBtn.disabled = false;
          }
        },
      },
      cardHead("全局下载策略与网络代理", {
        iconName: "settings",
        subtitle: "默认策略按 站点档案 → 任务覆盖 逐级继承",
      }),
      el(
        "div",
        { class: "stack xs-gap" },
        settingRow(
          "全局代理 URL",
          "支持 HTTP / HTTPS / SOCKS，留空直连",
          el("div", { class: "input-with-btn" }, proxyIn, testProxyBtn)
        ),
        proxyStatus
      ),
      settingRow("默认 Skip 策略", "留空按内置默认 true 处理", skipIn, {
        tooltip: "推荐如 abort:7（连续跳过 7 个已存在文件后中止增量扫描）；可被站点档案或单次任务覆盖。",
      }),
      settingRow("全局默认文件名模板", "留空回退至各站点内置模板", filenameIn, {
        tooltip: "当站点档案与任务均未设置文件名模板时生效；若全局也留空，则使用各 Extractor 的内置命名规则（如 Twitter 为 {tweet_id}_{num}.{extension}）。",
      }),
      settingRow("最大并发下载数", "同时运行的任务上限（1–8）", concIn, {
        tooltip: "保存后立即对新入队任务生效；过高的并发可能触发站点限流。",
      }),
      settingRow("运行日志保留天数", "超期运行日志将自动清理", retDaysIn),
      settingRow("网络重试次数", "单次请求失败后的重试上限", retriesIn),
      settingRow("请求超时（秒）", "网络请求超时时长", timeoutIn, {
        tooltip: "单位秒；数值过小可能导致大视频或慢速节点下载中断。",
      }),
      settingRow("默认开启 ExifTool 的站点", "逗号分隔，如 twitter, bluesky", ppSitesIn),
      settingRow(
        "同站点载荷精确去重",
        "忽略 EXIF / QuickTime 时间差异，下载时命中同站点重复直接删除并记录日志",
        dedupToggle,
        {
          tooltip: "仅在同站点内比对剥离元数据后的纯媒体载荷 SHA-256（JPEG/PNG/WebP/MP4），不影响跨站点文件，并保留 archive 记录防止重复下载。",
        }
      ),
      el("div", { class: "row-actions", style: { justifyContent: "flex-end" } }, saveBtn)
    )
  );
}

async function renderAuthTab(root, isStale = () => false) {
  let status;
  try {
    status = await api.get("/api/auth/status", { noAuthRedirect: true });
  } catch (err) {
    if (isStale()) return;
    root.replaceChildren(
      el(
        "div",
        { class: "fl-card stack" },
        cardHead("Web 登录认证状态", { iconName: "lock" }),
        infoBar({ tone: "danger", title: "读取认证状态失败", body: err.message })
      )
    );
    return;
  }
  if (isStale()) return;
  if (status?.auth_disabled) {
    root.replaceChildren(
      el(
        "div",
        { class: "fl-card stack" },
        cardHead("Web 登录认证状态", { iconName: "lock" }),
        infoBar({
          tone: "warn",
          title: "登录认证已禁用",
          body: "当前容器通过环境变量禁用了登录认证（WEB_AUTH_DISABLED=true）。若控制台暴露在局域网 / 公网中，请务必关闭该选项。",
        })
      )
    );
    return;
  }

  const curIn = el("input", { type: "password", required: true, autocomplete: "current-password", "aria-invalid": "false" });
  const newIn = el("input", {
    type: "password",
    required: true,
    minlength: 6,
    autocomplete: "new-password",
    "aria-invalid": "false",
    placeholder: "至少 6 位",
  });
  const new2In = el("input", {
    type: "password",
    required: true,
    minlength: 6,
    autocomplete: "new-password",
    "aria-invalid": "false",
    placeholder: "再次输入新密码",
  });
  const submitBtn = el("button", { type: "submit", class: "fl-btn accent" }, icon("save", 15), "更新管理员密码");

  root.replaceChildren(
    el(
      "div",
      { class: "stack" },
      el(
        "form",
        {
          class: "fl-card stack",
          onSubmit: async (e) => {
            e.preventDefault();
            if (!curIn.value || newIn.value.length < 6) {
              toast("请输入当前密码且新密码不少于 6 位", "danger");
              return;
            }
            if (newIn.value !== new2In.value) {
              toast("两次输入的新密码不一致", "danger");
              return;
            }
            submitBtn.disabled = true;
            try {
              await api.post("/api/auth/password", {
                current_password: curIn.value,
                new_password: newIn.value,
              });
              toast("管理员密码已修改");
              curIn.value = "";
              newIn.value = "";
              new2In.value = "";
            } catch (err) {
              toast(`修改失败：${err.message}`, "danger");
            } finally {
              submitBtn.disabled = false;
            }
          },
        },
        cardHead("修改管理员密码", {
          iconName: "lock",
          subtitle: "修改后请使用新密码重新登录",
        }),
        field("当前密码", curIn),
        el("div", { class: "form-grid-2" }, field("新密码", newIn), field("确认新密码", new2In)),
        el(
          "div",
          { class: "row-actions between" },
          el(
            "button",
            {
              type: "button",
              class: "fl-btn danger sm",
              onClick: async () => {
                try {
                  await api.post("/api/auth/logout", {});
                  location.replace("/login");
                } catch (err) {
                  toast(`退出会话失败：${err.message}`, "danger");
                }
              },
            },
            icon("logout", 14),
            "退出当前会话"
          ),
          submitBtn
        )
      ),
      el(
        "div",
        { class: "fl-card stack sm-gap" },
        cardHead("会话说明", { iconName: "info" }),
        el(
          "div",
          { class: "muted sm" },
          "会话通过 HttpOnly Cookie 在本地维护。若忘记密码，可在容器内执行 ",
          el("code", null, "python3 -m app.main --reset-web-auth"),
          " 重置并重新获取一次性初始化口令。"
        )
      )
    )
  );
}

async function renderNotificationsTab(root, isStale = () => false) {
  const data = await api.get("/api/notifications");
  if (isStale()) return;
  const cfg = data?.config || {};
  const logs = Array.isArray(data?.logs) ? data.logs : [];

  const notifyOnSet = new Set(Array.isArray(cfg.notify_on) ? cfg.notify_on : ["failed", "auth_error", "partial"]);
  const globalEnabled = el("input", { type: "checkbox", role: "switch", switch: true, checked: Boolean(cfg.enabled) });
  const cooldownIn = el("input", { type: "number", min: 0, value: cfg.cooldown_minutes ?? 60 });
  const recoverySwitch = el("input", { type: "checkbox", role: "switch", switch: true, checked: Boolean(cfg.notify_on_recovery) });
  const proxySwitch = el("input", { type: "checkbox", role: "switch", switch: true, checked: Boolean(cfg.use_proxy) });

  const cloneChannel = (c) => ({
    id: String(c?.id || `ch_${Math.random().toString(36).slice(2, 10)}`),
    type: String(c?.type || "webhook"),
    name: String(c?.name || CHANNEL_PROVIDERS[c?.type]?.label || "通知渠道"),
    enabled: Boolean(c?.enabled ?? true),
    config: { ...(CHANNEL_PROVIDERS[c?.type]?.defaults || {}), ...(c?.config || {}) },
    // The API never returns stored secrets (F-M1): it lists which ones are set, and an empty
    // field on save keeps the stored value. clearSecrets asks the server to really empty a field.
    secretsSet: new Set(Array.isArray(c?.secrets_set) ? c.secrets_set : []),
    secretHints: { ...(c?.secret_hints || {}) },
    clearSecrets: new Set(),
  });

  let channels = Array.isArray(cfg.channels) ? cfg.channels.map(cloneChannel) : [];

  function collectFullConfig() {
    return {
      enabled: globalEnabled.checked,
      notify_on: [...notifyOnSet],
      notify_on_recovery: recoverySwitch.checked,
      cooldown_minutes: Number(cooldownIn.value || 0),
      use_proxy: proxySwitch.checked,
      channels: channels.map((c) => ({
        id: c.id,
        type: c.type,
        name: String(c.name || "").trim() || CHANNEL_PROVIDERS[c.type]?.label || c.type,
        enabled: Boolean(c.enabled),
        config: { ...c.config },
        clear_secrets: [...c.clearSecrets],
      })),
    };
  }

  const channelCountBadge = el("span", { class: "fl-badge neutral" }, `${channels.length} 个`);
  const channelsWrap = el("div", { class: "stack sm-gap" });
  const pickerMenu = el("div", { class: "channel-picker-menu hidden", role: "menu" });
  const addChannelBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm",
      "aria-expanded": "false",
    },
    icon("plus", 14),
    "添加通知渠道"
  );
  const addWrap = el("div", { class: "channel-add-wrap" }, addChannelBtn, pickerMenu);

  const closePicker = () => {
    pickerMenu.classList.add("hidden");
    addChannelBtn.setAttribute("aria-expanded", "false");
  };

  addChannelBtn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const nextOpen = pickerMenu.classList.contains("hidden");
    pickerMenu.classList.toggle("hidden", !nextOpen);
    addChannelBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
  });

  const onDocClick = (e) => {
    if (!addWrap.isConnected) {
      document.removeEventListener("click", onDocClick);
      return;
    }
    if (!addWrap.contains(e.target)) closePicker();
  };
  document.addEventListener("click", onDocClick);

  for (const [typeKey, meta] of Object.entries(CHANNEL_PROVIDERS)) {
    pickerMenu.appendChild(
      el(
        "button",
        {
          type: "button",
          class: "channel-picker-item",
          role: "menuitem",
          onClick: () => {
            closePicker();
            const sameTypeCount = channels.filter((c) => c.type === typeKey).length;
            const newCh = cloneChannel({
              id: `ch_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
              type: typeKey,
              name: sameTypeCount > 0 ? `${meta.label} #${sameTypeCount + 1}` : meta.label,
              enabled: true,
              config: { ...meta.defaults },
            });
            channels.push(newCh);
            renderChannelsList(newCh.id);
          },
        },
        el("strong", null, meta.label),
        el("span", null, meta.desc)
      )
    );
  }

  function makeChannelCard(ch, autoFocus = false) {
    const provider = CHANNEL_PROVIDERS[ch.type];
    if (!provider) return null;

    const titleTextEl = el("strong", { class: "sm" }, ch.name);
    const sw = el("input", {
      type: "checkbox",
      role: "switch",
      switch: true,
      checked: ch.enabled,
      onChange: (e) => {
        ch.enabled = e.target.checked;
      },
    });
    const testBtn = el(
      "button",
      {
        type: "button",
        class: "fl-btn sm",
        onClick: async () => {
          testBtn.disabled = true;
          try {
            const res = await api.post("/api/notifications/test", {
              channel_id: ch.id,
              config: collectFullConfig(),
            });
            const detail = res?.results?.[0]?.detail || "";
            toast(
              res?.ok ? `${ch.name} 测试消息发送成功` : `${ch.name} 发送失败：${detail}`,
              res?.ok ? "info" : "danger"
            );
            await refreshNotificationLogs();
          } catch (err) {
            toast(`测试失败：${err.message}`, "danger");
          } finally {
            testBtn.disabled = false;
          }
        },
      },
      icon("zap", 14),
      "发送测试"
    );
    const delBtn = el(
      "button",
      {
        type: "button",
        class: "fl-btn danger subtle sm",
        "aria-label": `删除 ${ch.name}`,
        onClick: async (e) => {
          const ok = await confirmModal({
            title: "移除通知渠道",
            message: `确定移除通知渠道「${ch.name || provider.label}」吗？（点击保存后正式生效）`,
            okText: "移除",
            danger: true,
            anchor: e.currentTarget,
          });
          if (!ok) return;
          channels = channels.filter((item) => item.id !== ch.id);
          renderChannelsList();
          toast(`已移除通知渠道「${ch.name || provider.label}」，保存后生效`, "ok");
        },
      },
      icon("trash", 14),
      "删除"
    );

    const nameInput = el("input", {
      type: "text",
      value: ch.name || "",
      placeholder: provider.label,
      onInput: (e) => {
        ch.name = e.target.value;
        titleTextEl.textContent = ch.name.trim() || provider.label;
      },
    });

    const configInputs = provider.fields.map((f, idx) => {
      const stored = Boolean(f.writeOnly && ch.secretsSet.has(f.prop) && !ch.clearSecrets.has(f.prop));
      const hintText = ch.secretHints[f.prop] ? `（${ch.secretHints[f.prop]}）` : "";
      const inp = el("input", {
        type: f.secret ? "password" : "text",
        value: ch.config[f.prop] || "",
        placeholder: stored ? `已设置${hintText}，留空保持不变` : f.placeholder || "",
        autocomplete: f.writeOnly ? "off" : null,
        onInput: (e) => {
          ch.config[f.prop] = e.target.value;
        },
      });
      let clearBtn = null;
      if (stored) {
        clearBtn = el(
          "button",
          {
            type: "button",
            class: "fl-btn subtle sm",
            style: { alignSelf: "flex-start" },
            onClick: () => {
              ch.clearSecrets.add(f.prop);
              ch.config[f.prop] = "";
              inp.value = "";
              inp.placeholder = `保存后清除已存的值${f.placeholder ? `，或填写新值：${f.placeholder}` : ""}`;
              clearBtn.remove();
            },
          },
          "清除已存的值"
        );
      }
      return {
        node: field(f.label, inp, { ...(f.tooltip ? { tooltip: f.tooltip } : {}), extra: clearBtn }),
        inp,
        focusTarget: idx === 0,
      };
    });

    const card = el(
      "div",
      { class: "channel-card" },
      el(
        "div",
        { class: "channel-head" },
        el(
          "div",
          { class: "channel-head-meta" },
          el("label", { class: "switch-inline" }, sw, titleTextEl),
          el("span", { class: "fl-badge neutral" }, provider.label)
        ),
        el("div", { class: "row-actions xs-gap" }, testBtn, delBtn)
      ),
      el(
        "div",
        { class: "channel-body" },
        field("渠道名称", nameInput),
        ...configInputs.map((x) => x.node)
      )
    );

    if (autoFocus) {
      const target = configInputs.find((x) => x.focusTarget)?.inp || nameInput;
      requestAnimationFrame(() => target?.focus?.());
    }
    return card;
  }

  function renderChannelsList(focusId = "") {
    channelCountBadge.textContent = `${channels.length} 个`;
    if (!channels.length) {
      channelsWrap.replaceChildren(
        emptyState("点击右上角「添加通知渠道」配置 Telegram、飞书、Bark 或 Webhook", "bell", "尚未添加通知渠道")
      );
      return;
    }
    channelsWrap.replaceChildren(
      ...channels.map((ch) => makeChannelCard(ch, ch.id === focusId)).filter(Boolean)
    );
  }
  renderChannelsList();

  const saveBtn = el("button", { type: "submit", class: "fl-btn accent" }, icon("save", 15), "保存通知设置");

  const form = el(
    "form",
    {
      class: "fl-card stack",
      onSubmit: async (e) => {
        e.preventDefault();
        saveBtn.disabled = true;
        try {
          const res = await api.put("/api/notifications", collectFullConfig());
          if (Array.isArray(res?.config?.channels)) {
            channels = res.config.channels.map(cloneChannel);
            renderChannelsList();
          }
          toast("已保存告警推送配置");
        } catch (err) {
          toast(`保存失败：${err.message}`, "danger");
        } finally {
          saveBtn.disabled = false;
        }
      },
    },
    cardHead("告警策略与推送通道", {
      iconName: "bell",
      subtitle: "任务异常或恢复时按规则推送至已启用的通知渠道",
      actions: [el("label", { class: "switch-inline" }, globalEnabled, el("span", null, "启用告警推送"))],
    }),
    el(
      "div",
      { class: "subsection" },
      el(
        "div",
        { class: "subsection-head" },
        el("span", { class: "subsection-title" }, icon("sliders", 15), "告警规则")
      ),
      el(
        "div",
        { class: "alert-rules-list" },
        el(
          "div",
          { class: "alert-rule-row" },
          el(
            "div",
            { class: "alert-rule-meta" },
            el(
              "span",
              { class: "alert-rule-label" },
              "同类型告警冷却（分钟）",
              helpTip("同一任务发生同类错误时，在该时间窗口内不重复推送告警；填 0 表示每次都推送。")
            ),
            el("span", { class: "hint" }, "防止连续报错时消息轰炸")
          ),
          el("div", { class: "alert-rule-control alert-cooldown-input" }, cooldownIn)
        ),
        el(
          "div",
          { class: "alert-rule-row" },
          el(
            "div",
            { class: "alert-rule-meta" },
            el("span", { class: "alert-rule-label" }, "推送行为"),
            el("span", { class: "hint" }, "故障恢复通知与请求网络链路")
          ),
          el(
            "div",
            { class: "alert-rule-toggles" },
            el("label", { class: "switch-inline" }, recoverySwitch, el("span", null, "故障恢复时推送")),
            el("label", { class: "switch-inline" }, proxySwitch, el("span", null, "推送请求走全局代理"))
          )
        ),
        el(
          "div",
          { class: "alert-rule-row" },
          el(
            "div",
            { class: "alert-rule-meta" },
            el("span", { class: "alert-rule-label" }, "触发事件"),
            el("span", { class: "hint" }, "勾选需要触发告警推送的运行状态")
          ),
          el(
            "div",
            { class: "alert-rule-toggles" },
            ...["auth_error", "failed", "partial"].map((evKey) =>
              el(
                "label",
                { class: "switch-inline" },
                el("input", {
                  type: "checkbox",
                  role: "switch",
                  switch: true,
                  checked: notifyOnSet.has(evKey),
                  onChange: (e) => {
                    if (e.target.checked) notifyOnSet.add(evKey);
                    else notifyOnSet.delete(evKey);
                  },
                }),
                el("span", null, evKey === "auth_error" ? "认证 / Cookie 失效" : evKey === "failed" ? "任务失败" : "部分失败")
              )
            )
          )
        )
      )
    ),
    el(
      "div",
      { class: "subsection-head" },
      el("span", { class: "subsection-title" }, icon("bell", 15), "推送渠道", channelCountBadge),
      addWrap
    ),
    channelsWrap,
    el("div", { class: "row-actions", style: { justifyContent: "flex-end" } }, saveBtn)
  );

  const logsListWrap = el("div", { class: "stack xs-gap" });
  const renderNotificationLogs = (items) => {
    if (!items.length) {
      logsListWrap.replaceChildren(emptyState("暂无历史推送记录", "bell", "还没有推送记录"));
      return;
    }
    logsListWrap.replaceChildren(
      ...items.slice(0, 15).map((l) =>
        el(
          "div",
          { class: "fl-sub-card row-actions between" },
          el(
            "span",
            { class: "sm truncate", style: { flex: 1 } },
            `[${l.channel || "system"}] ${l.detail || ""}`
          ),
          l.run_id ? el("a", { class: "fl-badge info", href: `#runs/${l.run_id}` }, `Run #${l.run_id}`) : null,
          el("span", { class: `fl-badge ${l.status === "sent" ? "ok" : "err"}` }, l.status === "sent" ? "已发送" : "失败"),
          el("span", { class: "muted xs nowrap" }, fmtTimeShort(l.created_at))
        )
      )
    );
  };
  const refreshNotificationLogs = async () => {
    try {
      const next = await api.get("/api/notifications");
      if (isStale()) return;
      renderNotificationLogs(Array.isArray(next?.logs) ? next.logs : []);
    } catch {
      // Keep current logs if refresh fails transiently
    }
  };
  renderNotificationLogs(logs);

  const logsCard = el(
    "section",
    { class: "fl-card stack sm-gap" },
    cardHead("近期通知推送记录", { iconName: "activity" }),
    logsListWrap
  );

  root.replaceChildren(form, logsCard);
}

async function renderCookiesTab(root, isStale = () => false) {
  const inputsRes = await api.get("/api/inputs").catch(() => null);
  if (isStale()) return;

  const files = Array.isArray(inputsRes?.files) ? inputsRes.files : [];
  const filePicker = el("input", { type: "file", accept: ".txt,text/plain", class: "fl-file-input" });
  const listEl = el("div", { class: "stack xs-gap" });

  const renderFiles = (items) => {
    listEl.innerHTML = "";
    if (!items.length) {
      listEl.appendChild(
        emptyState("inputs/ 目录为空，可在此上传 .txt 链接文件", "folder", "暂无列表文件")
      );
      return;
    }
    for (const f of items) {
      const name = typeof f === "string" ? f : f.name || f.filename;
      listEl.appendChild(
        el(
          "div",
          { class: "fl-sub-card row-actions between" },
          el(
            "div",
            { class: "row-actions xs-gap", style: { minWidth: 0 } },
            icon("file-text", 15),
            el("strong", { class: "sm truncate" }, name),
            f.url_count !== undefined ? el("span", { class: "muted xs nowrap" }, `${f.url_count} 条链接`) : null,
            f.size ? el("span", { class: "muted xs nowrap" }, fmtBytes(f.size)) : null,
            f.updated_at ? el("span", { class: "muted xs nowrap" }, fmtTimeShort(f.updated_at)) : null
          ),
          el(
            "button",
            {
              type: "button",
              class: "fl-btn danger xs",
              onClick: async (e) => {
                const ok = await confirmModal({
                  title: "删除输入文件",
                  message: `确定删除 ${name} 吗？`,
                  okText: "删除",
                  danger: true,
                  anchor: e.currentTarget,
                });
                if (!ok) return;
                try {
                  await api.del(`/api/inputs/${encodeURIComponent(name)}`);
                  toast(`已删除 ${name}`, "ok");
                  await renderCookiesTab(root, isStale);
                } catch (err) {
                  toast(`删除失败：${err.message}`, "danger");
                }
              },
            },
            icon("trash", 13),
            "删除"
          )
        )
      );
    }
  };
  renderFiles(files);

  const refreshBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn sm",
      onClick: async () => {
        refreshBtn.disabled = true;
        try {
          const next = await api.get("/api/inputs");
          if (isStale()) return;
          renderFiles(Array.isArray(next?.files) ? next.files : []);
          toast("已刷新列表目录");
        } catch (err) {
          toast(`刷新失败：${err.message}`, "danger");
        } finally {
          refreshBtn.disabled = false;
        }
      },
    },
    icon("refresh", 14),
    "刷新列表"
  );

  const uploadBtn = el(
    "button",
    {
      type: "button",
      class: "fl-btn accent sm",
      onClick: async () => {
        const f = filePicker.files?.[0];
        if (!f) {
          toast("请先选择一个本地 .txt 文件", "danger");
          return;
        }
        try {
          const content = await f.text();
          await api.post("/api/inputs/upload", { filename: f.name, content });
          toast(`已上传 ${f.name} 到 /data/inputs/（./data/inputs/）`, "ok");
          await renderCookiesTab(root, isStale);
        } catch (err) {
          toast(`上传失败：${err.message}`, "danger");
        }
      },
    },
    icon("upload", 14),
    "上传到列表目录"
  );

  root.replaceChildren(
    el(
      "div",
      { class: "stack" },
      el(
        "section",
        { class: "fl-card stack sm-gap" },
        cardHead("NAS 输入文件", {
          iconName: "folder",
          subtitle: "存放 .txt 链接文件的目录（容器 /data/inputs/，对应宿主机 ./data/inputs/）",
          tooltip: "在 NAS ./data/inputs/ 放入或覆盖 .txt 文件后点击右侧刷新即可识别，并在定时任务或即时下载中以 -i 方式引用。",
          actions: [refreshBtn],
        }),
        el("div", { class: "file-picker-row" }, filePicker, uploadBtn),
        listEl
      )
    )
  );
}

async function renderDedupTab(root, isStale = () => false) {
  let siteFilter = "";
  let pollTimer = null;

  const stopPolling = () => {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  };

  async function loadAndRender() {
    if (isStale()) {
      stopPolling();
      return;
    }
    let status = null;
    let groupsRes = null;
    try {
      const qs = siteFilter ? `?site=${encodeURIComponent(siteFilter)}&limit=100` : "?limit=100";
      [status, groupsRes] = await Promise.all([
        api.get("/api/dedup/status"),
        api.get(`/api/dedup/groups${qs}`),
      ]);
    } catch (err) {
      if (isStale()) return;
      root.replaceChildren(
        infoBar({ tone: "danger", title: "载入载荷去重状态失败", body: err.message })
      );
      return;
    }
    if (isStale()) return;

    const bySite = status?.by_site || {};
    const siteKeys = Object.keys(bySite).sort();
    const groups = Array.isArray(groupsRes?.groups) ? groupsRes.groups : [];
    const totalDupFiles = Number(groupsRes?.total_duplicate_files ?? status?.duplicate_files ?? 0);
    const reclaimBytes = Number(groupsRes?.reclaimable_bytes ?? status?.reclaimable_bytes ?? 0);
    const isRunning = Boolean(status?.running);

    const statsCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("同站点载荷哈希索引", {
        iconName: "layers",
        subtitle: "剥离 EXIF / QuickTime 元数据后计算纯媒体载荷 SHA-256，仅同站点内比对",
      }),
      el(
        "div",
        { class: "mini-stats-grid cols-4" },
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "已索引文件数"), el("strong", null, String(status?.total_indexed ?? 0))),
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "覆盖站点数"), el("strong", null, String(siteKeys.length))),
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "同站点重复组"), el("strong", null, String(groupsRes?.total_groups ?? status?.duplicate_groups ?? 0))),
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "可释放空间"), el("strong", null, fmtBytes(reclaimBytes)))
      )
    );

    if (isRunning) {
      statsCard.appendChild(
        infoBar({
          tone: "info",
          title: `正在增量建立索引${status.site_filter ? ` (${status.site_filter})` : ""}…`,
          body: `已扫描 ${status.scanned ?? 0} 个文件 · 新建/更新 ${status.indexed ?? 0} · 未变动跳过 ${status.skipped_unchanged ?? 0} · 异常 ${status.errors ?? 0}`,
        })
      );
    } else if (status?.last_error) {
      statsCard.appendChild(
        infoBar({ tone: "warn", title: "上次索引存在异常", body: status.last_error })
      );
    } else if (status?.finished_at) {
      statsCard.appendChild(
        el(
          "div",
          { class: "hint" },
          `上次索引完成：${fmtTimeShort(status.finished_at)} · 扫描 ${status.scanned ?? 0}，新增/更新 ${status.indexed ?? 0}，跳过未变 ${status.skipped_unchanged ?? 0}，清理失效 ${status.pruned_missing ?? 0}`
        )
      );
    }

    const siteSelect = el(
      "select",
      {
        "aria-label": "按站点筛选重复组",
        onChange: async (e) => {
          siteFilter = e.target.value;
          await loadAndRender();
        },
      },
      el("option", { value: "", selected: siteFilter === "" }, "全部站点"),
      ...siteKeys.map((k) => el("option", { value: k, selected: siteFilter === k }, `${k} (${bySite[k]})`))
    );

    const indexBtn = el(
      "button",
      {
        type: "button",
        class: "fl-btn accent sm",
        disabled: isRunning,
        onClick: async () => {
          try {
            const res = await api.post("/api/dedup/index", { site: siteFilter });
            toast(res?.already_running ? "索引任务已在运行中" : "已启动后台增量索引");
            await loadAndRender();
          } catch (err) {
            toast(`启动索引失败：${err.message}`, "danger");
          }
        },
      },
      icon("refresh", 14),
      isRunning ? "索引进行中…" : "增量建立/刷新索引"
    );

    const refreshBtn = el(
      "button",
      {
        type: "button",
        class: "fl-btn sm",
        onClick: () => loadAndRender(),
      },
      icon("rotate-ccw", 14),
      "刷新"
    );

    const cleanAllBtn = el(
      "button",
      {
        type: "button",
        class: "fl-btn danger sm",
        disabled: isRunning || totalDupFiles === 0,
        onClick: async (e) => {
          const scopeText = siteFilter ? `站点 ${siteFilter}` : "所有站点（各自站点内）";
          const ok = await confirmModal({
            title: "清理同站点重复文件",
            message: `确定直接删除 ${scopeText} 的 ${totalDupFiles} 个重复文件（预计释放 ${fmtBytes(reclaimBytes)}）吗？每组会保留最早的主副本。`,
            okText: "确认删除",
            danger: true,
            anchor: e.currentTarget,
          });
          if (!ok) return;
          cleanAllBtn.disabled = true;
          try {
            const res = await api.post("/api/dedup/clean", { all_same_site: true, site: siteFilter });
            toast(`已删除 ${res?.deleted_count ?? 0} 个重复文件，释放 ${fmtBytes(res?.freed_bytes ?? 0)}`, "ok");
            await loadAndRender();
          } catch (err) {
            toast(`清理失败：${err.message}`, "danger");
            cleanAllBtn.disabled = false;
          }
        },
      },
      icon("trash", 14),
      `一键清理重复 (${totalDupFiles})`
    );

    const groupsCard = el(
      "section",
      { class: "fl-card stack sm-gap" },
      cardHead("同站点重复载荷分组", {
        iconName: "file-text",
        subtitle: "每组保留最小推文 ID（或最早记录）作为主副本，仅列出最多前 100 组",
        actions: [siteSelect, indexBtn, refreshBtn, cleanAllBtn],
      })
    );

    if (!groups.length) {
      groupsCard.appendChild(
        emptyState({
          iconName: "check-circle",
          title: status?.total_indexed ? "当前未发现同站点重复文件" : "尚未建立载荷哈希索引",
          desc: status?.total_indexed
            ? "所有已索引文件的纯媒体载荷在各自站点内均唯一。"
            : "点击上方「增量建立/刷新索引」扫描下载目录，之后新下载文件会自动实时去重。",
        })
      );
    } else {
      for (const grp of groups) {
        const dupPaths = (grp.duplicates || []).map((d) => d.file_path);
        const delGrpBtn = el(
          "button",
          {
            type: "button",
            class: "fl-btn subtle xs",
            onClick: async (e) => {
              const ok = await confirmModal({
                title: "删除该组重复项",
                message: `保留主副本，删除该组 ${dupPaths.length} 个重复文件？`,
                okText: "删除",
                danger: true,
                anchor: e.currentTarget,
              });
              if (!ok) return;
              try {
                const res = await api.post("/api/dedup/clean", { file_paths: dupPaths });
                toast(`已删除 ${res?.deleted_count ?? 0} 个文件`, "ok");
                await loadAndRender();
              } catch (err) {
                toast(`删除失败：${err.message}`, "danger");
              }
            },
          },
          icon("trash", 13),
          `删除重复 (${dupPaths.length})`
        );
        groupsCard.appendChild(
          el(
            "div",
            { class: "stack xs-gap", style: { padding: "10px 12px", border: "1px solid var(--border-subtle, #e2e8f0)", borderRadius: "8px" } },
            el(
              "div",
              { class: "row-actions", style: { justifyContent: "space-between", flexWrap: "wrap" } },
              el(
                "div",
                { class: "row-actions", style: { gap: "8px" } },
                el("span", { class: "fl-badge neutral" }, grp.site || "(root)"),
                el("span", { class: "muted xs mono" }, String(grp.payload_sha256 || "").slice(0, 12)),
                el("span", { class: "muted xs" }, `载荷 ${fmtBytes(grp.payload_size || 0)} · 可释放 ${fmtBytes(grp.reclaimable_bytes || 0)}`)
              ),
              delGrpBtn
            ),
            el("div", { class: "file-path-row" }, el("span", { class: "fl-badge ok" }, "保留"), el("span", null, grp.keep?.file_path || "")),
            ...(grp.duplicates || []).map((dup) =>
              el("div", { class: "file-path-row" }, el("span", { class: "fl-badge warn" }, "重复"), el("span", null, dup.file_path))
            )
          )
        );
      }
    }

    root.replaceChildren(el("div", { class: "stack" }, statsCard, groupsCard));

    stopPolling();
    if (isRunning && !isStale()) {
      pollTimer = setTimeout(() => {
        if (!isStale()) loadAndRender();
      }, 2000);
    }
  }

  await loadAndRender();
}
