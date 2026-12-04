# gallery-dl-manager

基于官方 `ghcr.io/mikf/gallery-dl:latest` + `exiftool` 的 Docker 化定时调度与网页管理控制台，面向 NAS 与 Immich 工作流设计（不内置媒体缩略图浏览，专注于抓取调度、尾部滚动实时日志、SQLite Archive 去重、Cookie/输入列表管理、ExifTool 时区修正与异常通知）。

## 定位与适用范围

**这是一个局域网内、单使用者、可能多设备登录的轻量自托管项目。** 它假定运行在自己的 NAS/家庭服务器上，只有一个管理员，通过网页控制台管理自己的抓取任务；同一账号的 Cookie 可以在手机、平板、桌面浏览器上同时登录。

这个前提决定了项目的安全模型，也决定了哪些东西**不在**设计范围内：

| 维度 | 本项目假定 |
| --- | --- |
| 部署位置 | 家庭局域网 / 内网 NAS，默认不暴露公网 |
| 使用者 | 单一管理员，自己管理自己的任务与凭据 |
| 登录设备 | 同一账号多设备并发登录，会话互相独立 |
| 信任边界 | 「能连上这个网页的人」默认就是使用者本人 |
| 资源规模 | 单实例、单容器、SQLite + 本地磁盘，几十个任务量级 |

**不适用场景（不要这样用）**：

- 多租户 / 多用户共享：没有账号体系，也没有按用户隔离的权限，所有登录者共享同一份配置、Cookie、代理与任务。
- 直接暴露到公网：没有第 2 因素、没有登录审计、没有 IP 白名单，只有单密码 + 会话 Cookie；公网暴露必须自行套一层反代 + TLS + 额外认证。
- 无信任局域网（宿舍/公司/公共 WiFi）：同样只有一个共享密码，能连上的人就是管理员。
- 大规模并发抓取：worker 上限 8，SQLite 单写入者，面向个人 NAS 的几十个站点级别，不适合成百上千任务或团队排队。

## 核心特性

- **预构建多架构镜像（GHCR）**：通过 GitHub Actions 自动测试并构建 `linux/amd64` + `linux/arm64` 镜像（每周自动重打一次以跟随上游最新 `gallery-dl`），NAS 端无需本地编译，直接 `docker compose pull` 更新。
- **开箱导入与统一配置**：支持按站点管理 Cookie（Netscape `cookies.txt` / JSON / Header）、用户名密码、User-Agent/Browser、`filename` 与 `skip` 策略；可选首次启动只读导入现有 `gallery-dl.conf`（自动剥离 Windows 版 `exiftool.exe`/`powershell` 钩子）。
- **灵活的定时调度与输入列表 (`-i`)**：按任务独立维护 Cron 表达式（带中文描述与下次执行倒计时）、代理覆盖、Skip 策略、`--range` 等额外 CLI 参数、`.txt` 链接列表上传/绑定（`/data/inputs/*.txt`），以及任务批量启停/删除。
- **高性能尾部实时日志 + 顶栏通知中心**：SSE 推送尾部 300–400 行滚动日志窗口、实时新增/跳过/后处理计数与「新增文件列表」，完整日志落盘可随时下载；顶栏铃铛集中展示异常与推送失败，支持跳转、已读与清除。
- **SQLite Archive 与 Twitter 永久红心同步**：支持单文件回填（`archive-event: ["file", "skip"]`）；内置 `/api/archive/twitter-ids` 与预配置 Tampermonkey 油猴脚本，汇总 `archive.sqlite3`、本地磁盘目录与 X 官方 `like.js`，在网页端永久标出已点赞推文。
- **智能 ExifTool 后处理**：内置 `app/postprocess.py` 自动区分图片（写入本地时区 EXIF + OffsetTime）与视频（QuickTime UTC + DateTimeOriginal），并精确同步文件 `mtime`；同时支持自定义日期模板与 `exec` 指令。
- **全站访问保护与多通道通知**：首次启动在日志打印一次性 `[SETUP]` 初始化口令，通过 `/setup` 设定管理员密码；支持 Telegram、飞书（含签名校验）、Bark 与通用 Webhook 失败及恢复推送。

## 安全边界（在单用户局域网假设下）

这些措施是**纵深防御**，不是多用户安全模型，别把它们当成可以把实例丢到公网的许可：

- **登录**：scrypt 密码哈希（`n=16384, r=8, p=1`），会话 Cookie 为 HMAC-SHA256 签名 + 30 天有效期 + `HttpOnly` + `SameSite=Lax`。
- **多设备登录**：会话 Cookie 里带 `session_version`，改密码会自增版本号，**所有设备上的旧会话立即失效**——这正是「多设备登录但只有一个使用者」想要的行为。要强制全端下线，改一次密码即可。
- **限流**：登录与初始化按客户端 IP 计失败次数（5 次 / 60 秒冷却），内存态，重启归零。
- **CSRF**：状态变更请求要求 `X-Requested-With: fetch` 头。浏览器跨站表单无法携带自定义头，因此挡住了「诱导点链接改配置」这一类攻击；这不是 token 级 CSRF 防护，在单用户局域网假设下够用。
- **Host 校验**：`WEB_AUTH_DISABLED=true` 时拒绝 Host 为公网域名的请求，只放行 IP 字面量、`localhost`、单标签主机名和 `.local/.lan/.home` 等内网域名，防 DNS rebinding；确有需要在 `ALLOWED_HOSTS` 里显式放行。
- **出站 SSRF**：站点探测接口会解析目标域名并逐个 IP 拒绝私有段、回环、链路本地、保留段与多播地址；通知渠道的推送地址只校验 scheme 与主机名，属于「自己填自己的推送服务」，在单用户假设下是可接受的取舍。
- **凭据落盘**：运行期临时 `gallery-dl` 配置（含 Cookie）以 `0600` 权限写入 `DATA_DIR`，退出即删，容器异常退出残留的 `.runtime-conf-*` / `.probe-conf-*` 在下次启动时清理；子进程日志与 SSE 输出经 `redact_text` 脱敏。
- **命令执行**：gallery-dl 与探测子进程一律走 `create_subprocess_exec`（参数数组，无 shell），不拼接命令字符串。

**已知的、有意接受的边界**：没有登录审计日志、没有 2 因素、没有按用户隔离、限流计数仅内存、`WEB_AUTH_DISABLED=true` 时完全无鉴权（只该配合 `WEB_BIND_IP=127.0.0.1` 使用）。

## 使用预构建镜像部署

```sh
mkdir -p ./gallery-dl-manager/data ./gallery-dl-manager/downloads
cd ./gallery-dl-manager
# 准备 docker-compose.yml 和 .env（按需设置 PUID/PGID/DOWNLOAD_HOST_DIR）
cp .env.example .env
chown -R 1026:100 ./data ./downloads
docker compose pull
docker compose up -d
```

查看首次初始化口令：

```sh
docker compose logs gallery-dl-manager
```

访问 `http://<NAS-IP>:8766/setup` 完成管理员密码设置。

## 可选环境变量

| 变量 | 默认值 | 作用 |
|---|---:|---|
| `ALLOWED_HOSTS` | 空 | 限制请求的 Host，多个主机名用逗号分隔，支持 `*.example.org` 和 `*`。登录关闭时，未设置该变量只允许本地主机名和常见局域网域名。 |
| `TRUSTED_PROXIES` | 空 | 可信反向代理的 IP 或 CIDR 列表，用逗号分隔。只有请求来自这些地址时，登录和初始化限流才使用代理转发的客户端 IP。 |
| `SUBPROCESS_IDLE_TIMEOUT` | `600` 秒 | gallery-dl 子进程无输出的最长时间。设置为 `0` 可关闭空闲超时。 |
| `SUBPROCESS_MAX_DURATION` | `21600` 秒 | 单次 gallery-dl 子进程允许运行的最长时间。 |
| `WEB_GRACEFUL_SHUTDOWN_TIMEOUT` | `3` 秒 | Web 服务等待长连接关闭后进入应用清理的时间。Compose 当前保留 20 秒容器停止宽限期。 |

通过反向代理访问时，将代理地址填入 `TRUSTED_PROXIES`，并在需要限制域名时设置 `ALLOWED_HOSTS`。设置 `WEB_AUTH_DISABLED=true` 会关闭网页登录，应将 `WEB_BIND_IP` 设为 `127.0.0.1` 并通过可信网络访问。

## 数据目录布局

`DATA_DIR`（容器内 `/data`，宿主机 `./data`）是唯一需要备份的目录：

```
/data
├── app.db                     # SQLite：任务、运行记录、设置、站点档案
├── inputs/*.txt               # 绑定的链接列表（-i）
├── site-icons/                # 自定义站点图标
├── archive.sqlite3            # gallery-dl 去重库（默认）
├── logs/run-<id>.log          # 完整运行日志，按 log_retention_days 修剪
└── .runtime-conf-*.json       # 运行中临时配置，正常退出即删
```

下载产物落在 `/gallery-dl`（宿主机由 `DOWNLOAD_HOST_DIR` 指定），不在备份范围内。

## 常用运维

- 更新到最新构建与最新上游 `gallery-dl`：
  ```sh
  docker compose pull && docker compose up -d
  ```
- 重置网页登录密码：
  ```sh
  docker compose exec gallery-dl-manager python3 -m app.main --reset-web-auth
  ```
- 健康检查地址：`http://<NAS-IP>:8766/health`
