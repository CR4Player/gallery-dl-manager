import { api } from "../api.js";
import { el, toast, confirmModal, copyText } from "../util.js";
import { pageHead, cardHead, field, infoBar, emptyState, helpTip } from "../ui.js";
import { icon } from "../icons.js";

/**
 * Sidebar standalone page (#twitter-sync):
 * Overview stats, per-profile breakdown, and sync token / userscript quick access.
 */
export async function renderTwitterSyncStats(container, _route, ctx) {
  let destroyed = false;
  // Gone once cleaned up, or once the router has moved on (cleanup only arrives after render returns).
  const isGone = () => destroyed || Boolean(ctx?.isStale?.());

  async function renderBody() {
    let statusRes = null;
    try {
      statusRes = await api.get("/api/twitter-sync/status");
    } catch (err) {
      if (!isGone()) {
        container.replaceChildren(
          el(
            "div",
            { class: "page-body" },
            pageHead({
              eyebrow: "Twitter likes sync",
              title: "X / Twitter 同步",
              subtitle: "多账号去重统计、同步令牌与用户脚本",
              actions: [el("a", { class: "fl-btn sm", href: "#settings/twitter-sync" }, icon("settings", 14), "身份校验与导入")],
            }),
            infoBar({ tone: "danger", title: "载入 Twitter 同步统计失败", body: err.message })
          )
        );
      }
      return;
    }
    if (isGone()) return;

    const data = statusRes || {};
    const profiles = Array.isArray(data.profiles) ? data.profiles : [];
    const readyCount = profiles.filter((p) => p.identity_ready).length;
    const aggSources = data.sources || {};
    const tokenDisplay = el("code", { class: "mono" }, data.token || "未生成");

    const statsCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("同步数据总览", {
        iconName: "activity",
        subtitle: "多凭据聚合统计",
      }),
      el(
        "div",
        { class: "mini-stats-grid cols-4" },
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "Twitter 凭据数"), el("strong", null, String(profiles.length))),
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "总计归档 ID（并集）"), el("strong", null, String(data.count ?? 0))),
        el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "已绑定账号校验"), el("strong", null, `${readyCount} / ${profiles.length}`)),
        el(
          "div",
          { class: "mini-stat" },
          el(
            "span",
            { class: "mini-stat-label muted xs" },
            "来源分布",
            helpTip("依次统计：Archive SQLite / 磁盘扫描 / like.js 导入 / 浏览器回传")
          ),
          el(
            "strong",
            { class: "sm" },
            `${aggSources.archive_sqlite ?? 0} / ${aggSources.disk ?? 0} / ${aggSources.archive_js ?? 0} / ${aggSources.browser ?? 0}`
          )
        )
      )
    );

    const profilesCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("各 Twitter 凭据统计明细", {
        iconName: "users",
        subtitle: "按凭据独立统计各来源归档数据",
        tooltip: "每个 Twitter 凭据维护独立的 Archive 与同步库，互不串扰。",
        actions: [
          el("a", { class: "fl-btn sm", href: "#settings/twitter-sync" }, icon("sliders", 14), "配置账号校验"),
        ],
      })
    );

    if (!profiles.length) {
      profilesCard.appendChild(
        emptyState("尚未创建任何 Twitter 凭据档案，请前往「账号与站点」添加。", "globe", "暂无 Twitter 凭据")
      );
    } else {
      for (const p of profiles) {
        const s = p.sources || {};
        const identityText = p.account_handle
          ? `@${p.account_handle}${p.account_id ? ` · UID ${p.account_id}` : ""}`
          : p.account_id
            ? `UID ${p.account_id}`
            : "未绑定校验身份";
        profilesCard.appendChild(
          el(
            "div",
            { class: "fl-sub-card tw-sync-stat-card stack sm-gap" },
            el(
              "div",
              { class: "row-actions between" },
              el(
                "div",
                { class: "row-actions sm-gap" },
                el("strong", null, p.name),
                p.is_default ? el("span", { class: "fl-badge ok" }, "默认") : null,
                el("span", { class: "fl-badge info" }, `${p.count ?? 0} 条记录`),
                el("span", { class: "fl-badge neutral" }, `Archive: ${p.archive_name}`),
                el("span", { class: `fl-badge ${p.identity_ready ? "ok" : "warn"}` }, identityText)
              ),
              el(
                "div",
                { class: "row-actions xs-gap" },
                el("a", { class: "fl-btn subtle xs", href: `#site/profile/${encodeURIComponent(p.id)}` }, "编辑凭据"),
                el("a", { class: "fl-btn subtle xs", href: "#settings/twitter-sync" }, "身份设置")
              )
            ),
            el(
              "div",
              { class: "mini-stats-grid cols-4" },
              el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "Archive SQLite"), el("strong", null, String(s.archive_sqlite ?? 0))),
              el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "磁盘文件扫描"), el("strong", null, String(s.disk ?? 0))),
              el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "like.js 导入"), el("strong", null, String(s.archive_js ?? 0))),
              el("div", { class: "mini-stat" }, el("span", { class: "muted xs" }, "浏览器实时回传"), el("strong", null, String(s.browser ?? 0)))
            )
          )
        );
      }
    }

    const tokenCard = el(
      "section",
      { class: "fl-card stack" },
      cardHead("同步令牌与油猴脚本 (v2.0)", {
        iconName: "key",
        subtitle: "凭据级紫心过滤与账号校验",
        tooltip: "油猴脚本支持按凭据勾选紫心展示范围，并在浏览器点赞前严格校验当前登录 X 账号是否属于服务器已有凭据。",
      }),
      el(
        "div",
        { class: "fl-sub-card row-actions between" },
        el(
          "div",
          { class: "stack xs-gap", style: { minWidth: 0 } },
          el("div", { class: "row-actions xs-gap" }, el("span", { class: "muted xs" }, "Sync Token:"), tokenDisplay),
          el(
            "span",
            { class: "muted xs" },
            "在油猴插件菜单「⚙️ 配置同步与凭据筛选」中粘贴此 Token，即可选择要显示记录的凭据并启用安全回传"
          )
        ),
        el(
          "div",
          { class: "row-actions" },
          el(
            "button",
            {
              type: "button",
              class: "fl-btn sm",
              onClick: () => copyText(tokenDisplay.textContent, "已复制 Sync Token"),
            },
            icon("copy", 14),
            "复制 Token"
          ),
          el(
            "button",
            {
              type: "button",
              class: "fl-btn sm danger",
              onClick: async (e) => {
                const ok = await confirmModal({
                  title: "重置 Twitter Sync Token",
                  message: "重置后，已在浏览器油猴脚本中填写的旧 Token 将立即失效，需要在脚本设置中重新粘贴新 Token。确认继续吗？",
                  okText: "确认重置",
                  danger: true,
                  anchor: e.currentTarget,
                });
                if (!ok) return;
                try {
                  const res = await api.post("/api/twitter-sync/token/rotate", {});
                  if (res?.token) {
                    tokenDisplay.textContent = res.token;
                    const copied = await copyText(res.token, "已重置并复制新 Sync Token");
                    if (!copied) toast("Sync Token 已重置", "ok");
                  } else {
                    toast("Sync Token 已重置", "ok");
                  }
                } catch (err) {
                  toast(`重置 Token 失败：${err.message}`, "danger");
                }
              },
            },
            icon("rotate-ccw", 14),
            "重置 Token"
          ),
          el(
            "a",
            {
              class: "fl-btn accent sm",
              href: "/api/twitter-sync/userscript.user.js",
              target: "_blank",
              rel: "noopener",
            },
            icon("download", 14),
            "安装 / 更新油猴脚本"
          )
        )
      ),
      infoBar({
        tone: "info",
        iconName: "shield",
        title: "跨账号防串扰保护已启用",
        body: "网页端点击喜欢时，油猴脚本与服务端会联合校验当前登录的 X 账号 (UID / @handle) 是否存在于服务器已配置凭据列表中；未匹配服务器凭据的 X 账号点赞不会回传。",
      })
    );

    container.replaceChildren(
      el(
        "div",
        { class: "page-body" },
        pageHead({
          eyebrow: "Twitter likes sync",
          title: "X / Twitter 同步",
          subtitle: "多账号去重统计、同步令牌与用户脚本",
          actions: [el("a", { class: "fl-btn sm", href: "#settings/twitter-sync" }, icon("settings", 14), "身份校验与导入")],
        }),
        statsCard,
        profilesCard,
        tokenCard
      )
    );
  }

  await renderBody();
  return () => {
    destroyed = true;
  };
}

/**
 * Settings sub-tab (#settings/twitter-sync):
 * Per-profile account identity verification bindings and per-profile like.js / disk import.
 */
export async function renderTwitterSyncTab(root, isStale = () => false) {
  let statusRes = null;
  try {
    statusRes = await api.get("/api/twitter-sync/status");
  } catch (err) {
    if (!isStale()) {
      root.replaceChildren(infoBar({ tone: "danger", title: "载入 Twitter 同步设置失败", body: err.message }));
    }
    return;
  }
  if (isStale()) return;

  const data = statusRes || {};
  const profiles = Array.isArray(data.profiles) ? data.profiles : [];

  const identityCard = el(
    "section",
    { class: "fl-card stack" },
    cardHead("各凭据账号校验身份配置", {
      iconName: "users",
      subtitle: "绑定 X 数字 UID 或 @handle 用于鉴权",
      tooltip: "为每个 Twitter 凭据绑定 X 数字 UID（可从 Cookie twid 自动提取）或 @handle；未绑定的账号无法通过脚本回传。",
      actions: [
        el("a", { class: "fl-btn sm", href: "#twitter-sync" }, icon("activity", 14), "查看数据统计"),
        el("a", { class: "fl-btn sm", href: "#sites" }, icon("globe", 14), "管理站点凭据"),
      ],
    })
  );

  if (!profiles.length) {
    identityCard.appendChild(emptyState("尚未创建任何 Twitter 凭据档案，请前往「账号与站点」添加。", "globe", "暂无 Twitter 凭据"));
  } else {
    for (const p of profiles) {
      const uidIn = el("input", {
        type: "text",
        value: p.account_id || "",
        placeholder: "例如 100001234567（留空可由 Cookie twid 自动提取）",
      });
      const handleIn = el("input", {
        type: "text",
        value: p.account_handle ? `@${p.account_handle}` : "",
        placeholder: "例如 @username",
      });
      const saveIdBtn = el(
        "button",
        {
          type: "button",
          class: "fl-btn sm accent",
          onClick: async () => {
            saveIdBtn.disabled = true;
            try {
              await api.put(`/api/site-profiles/${encodeURIComponent(p.id)}`, {
                account_id: uidIn.value.trim(),
                account_handle: handleIn.value.trim(),
              });
              toast(`已更新「${p.name}」的 X 账号校验绑定`);
              await renderTwitterSyncTab(root, isStale);
            } catch (err) {
              toast(`保存失败：${err.message}`, "danger");
            } finally {
              saveIdBtn.disabled = false;
            }
          },
        },
        icon("save", 14),
        "保存校验身份"
      );

      identityCard.appendChild(
        el(
          "div",
          { class: "fl-sub-card tw-sync-profile-card stack sm-gap" },
          el(
            "div",
            { class: "row-actions between" },
            el(
              "div",
              { class: "row-actions sm-gap" },
              el("strong", null, p.name),
              p.is_default ? el("span", { class: "fl-badge ok" }, "默认") : null,
              el("span", { class: "fl-badge neutral" }, `Archive: ${p.archive_name}`),
              el("span", { class: `fl-badge ${p.identity_ready ? "ok" : "warn"}` }, p.identity_ready ? "已配回传校验" : "未绑身份校验")
            ),
            el(
              "a",
              { class: "fl-btn subtle xs", href: `#site/profile/${encodeURIComponent(p.id)}` },
              "编辑凭据",
              icon("chevron-right", 13)
            )
          ),
          el(
            "div",
            { class: "tw-sync-identity-grid" },
            field("X 数字 UID (twid)", uidIn),
            field("X 用户名 (@handle)", handleIn),
            el("div", { class: "tw-sync-identity-act" }, saveIdBtn)
          )
        )
      );
    }
  }

  const targetSel = el(
    "select",
    { disabled: !profiles.length, "aria-label": "选择导入目标凭据" },
    ...(profiles.length
      ? profiles.map((p) =>
          el("option", { value: String(p.id), selected: Boolean(p.is_default) }, `${p.name}${p.is_default ? "（默认）" : ""} · ${p.count ?? 0} 条`)
        )
      : [el("option", { value: "" }, "暂无可选 Twitter 凭据")])
  );
  const subdirIn = el("input", {
    type: "text",
    placeholder: "扫描子目录（留空默认 /gallery-dl/twitter）",
  });
  const likeJsIn = el("textarea", {
    rows: 3,
    placeholder: "粘贴 X 存档中的 like.js 内容、推文 URL 或 Tweet ID 列表…",
  });
  const likeJsFileIn = el("input", {
    type: "file",
    accept: ".js,.json,.txt",
    class: "fl-file-input",
  });

  const importCard = el(
    "section",
    { class: "fl-card stack" },
    cardHead("按凭据导入 like.js 与扫描磁盘", {
      iconName: "upload",
      subtitle: "仅写入下方所选凭据记录库",
      tooltip: "导入与扫描结果仅写入目标 Twitter 凭据的记录表，不会混入其他账号。",
    }),
    el(
      "div",
      { class: "options-grid" },
      field("目标 Twitter 凭据", targetSel),
      field("磁盘扫描子目录（可选）", subdirIn, { tooltip: "例如 twitter-alt；留空扫描默认的 twitter 目录" })
    ),
    el(
      "div",
      { class: "row-actions" },
      el(
        "button",
        {
          type: "button",
          class: "fl-btn sm",
          disabled: !profiles.length,
          onClick: async () => {
            const pid = Number(targetSel.value || 0);
            try {
              const res = await api.post("/api/twitter-sync/scan-disk", {
                ...(pid ? { profile_id: pid } : {}),
                subdir: subdirIn.value.trim(),
              });
              toast(`扫描完成：共扫描 ${res?.scanned_files ?? 0} 个文件，新增回填 ${res?.inserted ?? 0} 条`);
              await renderTwitterSyncTab(root, isStale);
            } catch (err) {
              toast(`扫描失败：${err.message}`, "danger");
            }
          },
        },
        icon("folder", 14),
        "扫描磁盘回填所选凭据"
      )
    ),
    field("导入 X 官方存档 like.js（支持直接选择文件或粘贴文本）", likeJsIn),
    el(
      "div",
      { class: "file-picker-row" },
      likeJsFileIn,
      el(
        "button",
        {
          type: "button",
          class: "fl-btn sm",
          disabled: !profiles.length,
          onClick: async () => {
            const file = likeJsFileIn.files?.[0];
            if (!file) {
              toast("请先选择 like.js 文件", "danger");
              return;
            }
            const pid = Number(targetSel.value || 0);
            try {
              const fd = new FormData();
              fd.append("file", file);
              if (pid) fd.append("profile_id", String(pid));
              const res = await api.post("/api/twitter-sync/import-like-js", fd);
              toast(`文件导入成功：解析 ${res?.parsed ?? 0} 条，新增入库 ${res?.inserted ?? 0} 条`);
              likeJsFileIn.value = "";
              await renderTwitterSyncTab(root, isStale);
            } catch (err) {
              toast(`文件导入失败：${err.message}`, "danger");
            }
          },
        },
        icon("upload", 14),
        "上传并导入所选凭据"
      ),
      el(
        "button",
        {
          type: "button",
          class: "fl-btn sm",
          disabled: !profiles.length,
          onClick: async () => {
            const content = likeJsIn.value.trim();
            if (!content) {
              toast("请先粘贴 like.js 内容", "danger");
              return;
            }
            const pid = Number(targetSel.value || 0);
            try {
              const res = await api.post("/api/twitter-sync/import-like-js", {
                content,
                ...(pid ? { profile_id: pid } : {}),
              });
              toast(`解析 ${res?.parsed ?? 0} 条，新增入库 ${res?.inserted ?? 0} 条`);
              likeJsIn.value = "";
              await renderTwitterSyncTab(root, isStale);
            } catch (err) {
              toast(`导入失败：${err.message}`, "danger");
            }
          },
        },
        "导入粘贴内容"
      )
    )
  );

  root.replaceChildren(el("div", { class: "stack" }, identityCard, importCard));
}
