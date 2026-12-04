"""Declarative capability & option schemas for gallery-dl site extractors."""

from __future__ import annotations

import copy
import functools
from typing import Any

from app.site_catalog import SITE_ALIASES, SITE_CATALOG

AUTH_FIELD_DEFS: dict[str, dict[str, Any]] = {
    "cookies": {
        "key": "cookies",
        "label": "Cookie",
        "secret": True,
        "placeholder": "支持 Netscape cookies.txt、JSON 对象/数组或 key=value 字符串",
        "hint": "留空保持已保存 Cookie 不变",
    },
    "username": {
        "key": "username",
        "label": "用户名 (username)",
        "secret": False,
        "placeholder": "账号 / 用户名",
        "hint": "",
    },
    "password": {
        "key": "password",
        "label": "密码 (password)",
        "secret": True,
        "placeholder": "密码（留空保持不变）",
        "hint": "",
    },
    "api-key": {
        "key": "api-key",
        "label": "API Key (api-key)",
        "secret": True,
        "placeholder": "站点 API Key / Token",
        "hint": "",
    },
    "user-id": {
        "key": "user-id",
        "label": "User ID (user-id)",
        "secret": False,
        "placeholder": "用户数字 ID",
        "hint": "",
    },
    "refresh-token": {
        "key": "refresh-token",
        "label": "Refresh Token (refresh-token)",
        "secret": True,
        "placeholder": "OAuth refresh_token（留空保持不变）",
        "hint": "由对应平台 OAuth 工具获取的长期刷新令牌",
    },
    "browser": {
        "key": "browser",
        "label": "浏览器 Cookie 提取 (browser)",
        "secret": False,
        "placeholder": "例如 firefox 或 chrome（容器环境下通常留空）",
        "hint": "仅在容器能读取浏览器配置文件时使用",
    },
    "user-agent": {
        "key": "user-agent",
        "label": "自定义 User-Agent",
        "secret": False,
        "placeholder": "留空使用 gallery-dl 默认 UA",
        "hint": "",
    },
}

DEFAULT_UNLISTED_AUTH_FIELDS = ["cookies", "username", "password"]
ALL_AUTH_KEYS = ["cookies", "username", "password", "api-key", "user-id", "refresh-token", "browser", "user-agent"]

CURATED_SITE_SCHEMAS: dict[str, dict[str, Any]] = {
    "twitter": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {
            "cookies": {
                "label": "Twitter / X Cookie (推荐 auth_token + ct0)",
                "hint": "浏览 likes / 关注列表必须提供有效登录 Cookie（含 auth_token 与 ct0）",
            },
        },
        "site_options": [
            {"key": "retweets", "label": "下载转推 (retweets)", "type": "bool", "hint": "是否抓取时间线里的转发推文"},
            {"key": "replies", "label": "包含回复 (replies)", "type": "bool", "hint": "抓取用户媒体/推文时是否包含回复"},
            {"key": "videos", "label": "下载视频与动图 (videos)", "type": "bool", "hint": "关闭后仅抓取静态图片"},
            {"key": "quoted", "label": "包含引用推文 (quoted)", "type": "bool", "hint": "是否抓取被引用推文附带的媒体"},
            {"key": "text-tweets", "label": "保存纯文字推文 (text-tweets)", "type": "bool", "hint": "无图片/视频的纯文本推文"},
            {"key": "cards", "label": "下载链接卡片预览 (cards)", "type": "bool", "hint": "推文中外链卡片附带的封面图"},
            {
                "key": "size",
                "label": "图片分辨率偏好 (size)",
                "type": "text",
                "placeholder": "默认 orig，可填 orig,4096x4096,large",
                "hint": "逗号分隔优先尝试的清晰度列表",
            },
        ],
    },
    "rule34": {
        "auth_fields": ["user-id", "api-key"],
        "field_hints": {
            "user-id": {"label": "Rule34 User ID (user-id)", "hint": "在 rule34.xxx Account -> Options 获取"},
            "api-key": {"label": "Rule34 API Key (api-key)", "hint": "与 user-id 配对使用的 API 密钥"},
        },
        "site_options": [
            {"key": "tags", "label": "写入标签元数据 (tags)", "type": "bool", "hint": "向输出元数据中记录 tag 列表"},
            {"key": "metadata", "label": "抓取附加元数据 (metadata)", "type": "bool", "hint": ""},
        ],
    },
    "gelbooru": {
        "auth_fields": ["user-id", "api-key"],
        "field_hints": {
            "user-id": {"label": "Gelbooru User ID (user-id)", "hint": "在 Gelbooru My Account -> Account Options 获取"},
            "api-key": {"label": "Gelbooru API Key (api-key)", "hint": "与 user-id 配对使用"},
        },
        "site_options": [
            {"key": "tags", "label": "写入标签元数据 (tags)", "type": "bool", "hint": ""},
            {"key": "metadata", "label": "抓取附加元数据 (metadata)", "type": "bool", "hint": ""},
        ],
    },
    "bluesky": {
        "auth_fields": ["username", "password"],
        "field_hints": {
            "username": {"label": "Bluesky 账号 / Handle", "placeholder": "例如 alice.bsky.social", "hint": "支持 Handle、DID 或绑定邮箱"},
            "password": {"label": "应用专用密码 (App Password)", "placeholder": "xxxx-xxxx-xxxx-xxxx", "hint": "建议在 Bluesky 设置中生成专用 App Password"},
        },
        "site_options": [
            {"key": "reposts", "label": "包含转发 (reposts)", "type": "bool", "hint": "是否下载用户转发帖子的媒体"},
            {"key": "replies", "label": "包含回复 (replies)", "type": "bool", "hint": "是否包含回复楼层中的媒体"},
            {"key": "videos", "label": "下载视频 (videos)", "type": "bool", "hint": ""},
            {"key": "quoted", "label": "包含引用帖 (quoted)", "type": "bool", "hint": ""},
        ],
    },
    "pixiv": {
        "auth_fields": ["refresh-token"],
        "field_hints": {
            "refresh-token": {
                "label": "Pixiv OAuth Refresh Token (refresh-token)",
                "hint": "Pixiv 认证必需，可通过 gallery-dl oauth:pixiv 或脚本获取",
            },
        },
        "site_options": [
            {"key": "ugoira", "label": "下载动图原始压缩包 (ugoira)", "type": "bool", "hint": ""},
            {
                "key": "include",
                "label": "抓取内容类型 (include)",
                "type": "text",
                "placeholder": "默认 artworks（可选 avatar,background,artworks）",
                "hint": "逗号分隔需包含的内容类别",
            },
            {"key": "metadata", "label": "读取完整元数据 (metadata)", "type": "bool", "hint": ""},
            {"key": "tags", "label": "包含英文翻译标签 (tags)", "type": "select", "options": [{"value": "", "label": "默认"}, {"value": "japanese", "label": "日文原标签 (japanese)"}, {"value": "translated", "label": "翻译标签 (translated)"}, {"value": "original", "label": "原始标签 (original)"}], "hint": ""},
        ],
    },
    "fanbox": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {
            "cookies": {"label": "FANBOX Cookie (需 FANBOXSESSID)", "hint": "用于访问赞助者专属投稿与附件"},
        },
        "site_options": [
            {"key": "embeds", "label": "抓取外链嵌入资源 (embeds)", "type": "bool", "hint": ""},
            {"key": "metadata", "label": "抓取投稿元数据 (metadata)", "type": "bool", "hint": ""},
            {"key": "comments", "label": "抓取评论文本 (comments)", "type": "bool", "hint": ""},
        ],
    },
    "patreon": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {
            "cookies": {"label": "Patreon Cookie (需 session_id)", "hint": "用于下载订阅创作者内容与附件"},
        },
        "site_options": [
            {"key": "files", "label": "下载帖子附件 (files)", "type": "text", "placeholder": "默认 all（可选 images,attachments,postfile,all）", "hint": ""},
            {"key": "format-images", "label": "按原图顺序格式化文件名 (format-images)", "type": "bool", "hint": ""},
        ],
    },
    "danbooru": {
        "auth_fields": ["username", "api-key"],
        "field_hints": {
            "username": {"label": "Danbooru 用户名 (username)"},
            "api-key": {"label": "Danbooru API Key (api-key)", "hint": "可在 Danbooru 个人设置生成"},
        },
        "site_options": [
            {"key": "metadata", "label": "抓取扩展元数据 (metadata)", "type": "bool", "hint": ""},
            {"key": "ugoira", "label": "转换/抓取 Ugoira (ugoira)", "type": "bool", "hint": ""},
            {"key": "external", "label": "抓取外链高画质源 (external)", "type": "bool", "hint": ""},
        ],
    },
    "e621": {
        "auth_fields": ["username", "api-key"],
        "field_hints": {},
        "site_options": [
            {"key": "metadata", "label": "抓取附加元数据 (metadata)", "type": "bool", "hint": ""},
        ],
    },
    "e926": {
        "auth_fields": ["username", "api-key"],
        "field_hints": {},
        "site_options": [
            {"key": "metadata", "label": "抓取附加元数据 (metadata)", "type": "bool", "hint": ""},
        ],
    },
    "kemonoparty": {
        "auth_fields": ["cookies", "username", "password"],
        "field_hints": {"cookies": {"label": "Kemono Cookie（查看收藏必需）"}},
        "site_options": [
            {"key": "comments", "label": "抓取评论 (comments)", "type": "bool", "hint": ""},
            {"key": "dms", "label": "抓取创作者私信 (dms)", "type": "bool", "hint": ""},
            {"key": "duplicates", "label": "保留重复附件 (duplicates)", "type": "bool", "hint": ""},
            {"key": "revisions", "label": "下载历史版本 (revisions)", "type": "bool", "hint": ""},
        ],
    },
    "instagram": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {"cookies": {"label": "Instagram Cookie (需 sessionid)"}},
        "site_options": [
            {"key": "include", "label": "抓取栏目 (include)", "type": "text", "placeholder": "如 posts,reels,stories,highlights", "hint": ""},
            {"key": "videos", "label": "下载视频 (videos)", "type": "bool", "hint": ""},
            {"key": "previews", "label": "下载视频封面预览 (previews)", "type": "bool", "hint": ""},
        ],
    },
    "reddit": {
        "auth_fields": ["refresh-token", "cookies"],
        "field_hints": {},
        "site_options": [
            {"key": "videos", "label": "下载视频 (videos)", "type": "bool", "hint": ""},
            {"key": "comments", "label": "抓取评论数量上限 (comments)", "type": "text", "placeholder": "例如 0", "hint": ""},
            {"key": "recursion", "label": "跨版块递归深度 (recursion)", "type": "text", "placeholder": "例如 0", "hint": ""},
        ],
    },
    "weibo": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {"cookies": {"label": "微博 Cookie (SUB / SUBP)"}},
        "site_options": [
            {"key": "retweets", "label": "包含转发微博 (retweets)", "type": "bool", "hint": ""},
            {"key": "videos", "label": "下载视频 (videos)", "type": "bool", "hint": ""},
            {"key": "livephoto", "label": "下载实况图视频 (livephoto)", "type": "bool", "hint": ""},
        ],
    },
    "bilibili": {
        "auth_fields": ["cookies", "browser"],
        "field_hints": {"cookies": {"label": "Bilibili Cookie (SESSDATA)"}},
        "site_options": [
            {"key": "videos", "label": "下载动态视频 (videos)", "type": "bool", "hint": ""},
        ],
    },
    "deviantart": {
        "auth_fields": ["refresh-token", "cookies"],
        "field_hints": {},
        "site_options": [
            {"key": "original", "label": "优先下载原图文件 (original)", "type": "bool", "hint": ""},
            {"key": "mature", "label": "包含成人分级作品 (mature)", "type": "bool", "hint": ""},
        ],
    },
    "tumblr": {
        "auth_fields": ["cookies", "api-key"],
        "field_hints": {},
        "site_options": [
            {"key": "reblogs", "label": "包含转贴 (reblogs)", "type": "bool", "hint": ""},
            {"key": "posts", "label": "允许的帖子类型 (posts)", "type": "text", "placeholder": "如 all 或 photo,video", "hint": ""},
        ],
    },
    "misskey": {
        "auth_fields": ["cookies", "api-key"],
        "field_hints": {"api-key": {"label": "Misskey API Token (api-key)"}},
        "site_options": [
            {"key": "reblogs", "label": "包含 Renote 转发 (reblogs)", "type": "bool", "hint": ""},
            {"key": "replies", "label": "包含回复 (replies)", "type": "bool", "hint": ""},
        ],
    },
    "mastodon": {
        "auth_fields": ["cookies", "api-key"],
        "field_hints": {"api-key": {"label": "Mastodon Access Token (access-token / api-key)"}},
        "site_options": [
            {"key": "reblogs", "label": "包含 Boost 转发 (reblogs)", "type": "bool", "hint": ""},
            {"key": "replies", "label": "包含回复 (replies)", "type": "bool", "hint": ""},
        ],
    },
}

# Share schema definitions for aliases
for _alias, _canonical in SITE_ALIASES.items():
    if _canonical in CURATED_SITE_SCHEMAS:
        CURATED_SITE_SCHEMAS[_alias] = CURATED_SITE_SCHEMAS[_canonical]
del _alias, _canonical

GENERAL_BUILTIN_DEFAULTS: dict[str, Any] = {
    "filename": "{filename}.{extension}",
    "directory": ["{category}"],
    "directory_display": "{category}",
    "skip": "true",
    "proxy": "直连（无代理）",
}

EXTRACTOR_BUILTIN_DEFAULTS: dict[str, dict[str, Any]] = {
    "twitter": {
        "filename": "{tweet_id}_{num}.{extension}",
        "directory": ["{category}", "{user[name]}"],
        "options": {
            "retweets": False,
            "replies": True,
            "videos": True,
            "quoted": False,
            "text-tweets": False,
            "cards": False,
            "size": "orig",
        },
    },
    "rule34": {
        "filename": "{id}_{md5}.{extension}",
        "directory": ["{category}", "{tags}"],
        "options": {"tags": False, "metadata": False},
    },
    "gelbooru": {
        "filename": "{id}_{md5}.{extension}",
        "directory": ["{category}", "{tags}"],
        "options": {"tags": False, "metadata": False},
    },
    "bluesky": {
        "filename": "{created_at}_{post_id}_{num}.{extension}",
        "directory": ["{category}", "{author[handle]}"],
        "options": {"reposts": False, "replies": True, "videos": True, "quoted": False},
    },
    "pixiv": {
        "filename": "{id}_p{num}.{extension}",
        "directory": ["{category}", "{user[id]} {user[name]}"],
        "options": {"ugoira": True, "include": "artworks", "metadata": False, "tags": "japanese"},
    },
    "fanbox": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{creatorId}"],
        "options": {"embeds": True, "metadata": False, "comments": False},
    },
    "patreon": {
        "filename": "{id}_{num}_{title}.{extension}",
        "directory": ["{category}", "{creator[full_name]}"],
        "options": {"files": "all", "format-images": False},
    },
    "danbooru": {
        "filename": "{id}_{md5}.{extension}",
        "directory": ["{category}", "{search_tags}"],
        "options": {"metadata": False, "ugoira": True, "external": False},
    },
    "e621": {
        "filename": "{id}_{md5}.{extension}",
        "directory": ["{category}", "{search_tags}"],
        "options": {"metadata": False},
    },
    "e926": {
        "filename": "{id}_{md5}.{extension}",
        "directory": ["{category}", "{search_tags}"],
        "options": {"metadata": False},
    },
    "kemonoparty": {
        "filename": "{id}_{title}_{num}_{filename}.{extension}",
        "directory": ["{category}", "{service}", "{user}"],
        "options": {"comments": False, "dms": False, "duplicates": False, "revisions": False},
    },
    "instagram": {
        "filename": "{post_shortcode}_{num}.{extension}",
        "directory": ["{category}", "{username}"],
        "options": {"include": "posts", "videos": True, "previews": False},
    },
    "reddit": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{subreddit}"],
        "options": {"videos": True, "comments": "0", "recursion": "0"},
    },
    "weibo": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{user[screen_name]}"],
        "options": {"retweets": True, "videos": True, "livephoto": True},
    },
    "bilibili": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{user[name]}"],
        "options": {"videos": True},
    },
    "deviantart": {
        "filename": "{title}_{index}.{extension}",
        "directory": ["{category}", "{author[username]}"],
        "options": {"original": True, "mature": True},
    },
    "tumblr": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{blog_name}"],
        "options": {"reblogs": True, "posts": "all"},
    },
    "misskey": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{user[username]}"],
        "options": {"reblogs": True, "replies": True},
    },
    "mastodon": {
        "filename": "{id}_{num}.{extension}",
        "directory": ["{category}", "{account[acct]}"],
        "options": {"reblogs": True, "replies": True},
    },
}

for _alias, _canonical in SITE_ALIASES.items():
    if _canonical in EXTRACTOR_BUILTIN_DEFAULTS:
        EXTRACTOR_BUILTIN_DEFAULTS[_alias] = EXTRACTOR_BUILTIN_DEFAULTS[_canonical]
del _alias, _canonical


@functools.lru_cache(maxsize=64)
def _introspect_gallery_dl_extractor(site: str) -> dict[str, Any]:
    """Best-effort live inspection of gallery_dl extractor built-in filename/directory formats."""
    key = str(site or "").strip().lower()
    if not key:
        return {}
    try:
        from gallery_dl import extractor as gdl_extractor  # type: ignore
    except Exception:
        return {}
    try:
        classes = gdl_extractor._list_classes() if hasattr(gdl_extractor, "_list_classes") else []
        for cls in classes:
            cat = str(getattr(cls, "category", "") or "").strip().lower()
            if cat != key:
                continue
            out: dict[str, Any] = {}
            fn_fmt = getattr(cls, "filename_fmt", None)
            dir_fmt = getattr(cls, "directory_fmt", None)
            if isinstance(fn_fmt, str) and fn_fmt:
                out["filename"] = fn_fmt
            if isinstance(dir_fmt, (list, tuple)) and dir_fmt:
                out["directory"] = [str(x) for x in dir_fmt]
            elif isinstance(dir_fmt, str) and dir_fmt:
                out["directory"] = [dir_fmt]
            if out:
                return out
    except Exception:
        return {}
    return {}


def get_extractor_builtin_defaults(site: str) -> dict[str, Any]:
    """Return authoritative gallery-dl built-in defaults for an extractor (curated + live introspection)."""
    key = str(site or "").strip().lower()
    curated = EXTRACTOR_BUILTIN_DEFAULTS.get(key, {})
    live = _introspect_gallery_dl_extractor(key) if key else {}

    filename = str(curated.get("filename") or live.get("filename") or GENERAL_BUILTIN_DEFAULTS["filename"])
    directory = list(curated.get("directory") or live.get("directory") or GENERAL_BUILTIN_DEFAULTS["directory"])
    directory_display = "/".join(directory)
    options = copy.deepcopy(curated.get("options", {})) if isinstance(curated.get("options"), dict) else {}

    return {
        "site": key,
        "filename": filename,
        "directory": directory,
        "directory_display": directory_display,
        "skip": GENERAL_BUILTIN_DEFAULTS["skip"],
        "proxy": GENERAL_BUILTIN_DEFAULTS["proxy"],
        "options": options,
    }


def get_site_schema(site: str) -> dict[str, Any]:
    """Return UI capability schema (tailored auth fields + site options + built-in defaults) for an extractor."""
    key = str(site or "").strip().lower()
    raw = CURATED_SITE_SCHEMAS.get(key)
    is_curated = raw is not None
    auth_fields = list(raw["auth_fields"]) if is_curated else list(DEFAULT_UNLISTED_AUTH_FIELDS)
    advanced_auth_fields = [k for k in ALL_AUTH_KEYS if k not in auth_fields]

    field_hints = (raw.get("field_hints") or {}) if is_curated else {}
    field_defs: dict[str, dict[str, Any]] = {}
    for ak in ALL_AUTH_KEYS:
        base_def = copy.deepcopy(AUTH_FIELD_DEFS[ak])
        override = field_hints.get(ak)
        if isinstance(override, dict):
            base_def.update(override)
        field_defs[ak] = base_def

    builtin_defaults = get_extractor_builtin_defaults(key)
    opt_defaults = builtin_defaults.get("options", {})
    site_options = copy.deepcopy(raw.get("site_options", [])) if is_curated else []
    for opt in site_options:
        if opt["key"] in opt_defaults:
            opt["default"] = opt_defaults[opt["key"]]

    known_keys = sorted(set(ALL_AUTH_KEYS) | {o["key"] for o in site_options} | {"skip", "filename", "postprocessors"})

    return {
        "site": key,
        "is_curated": is_curated,
        "auth_fields": auth_fields,
        "advanced_auth_fields": advanced_auth_fields,
        "field_defs": field_defs,
        "site_options": site_options,
        "builtin_defaults": builtin_defaults,
        "known_keys": known_keys,
    }


def list_site_schemas() -> dict[str, dict[str, Any]]:
    """Return schemas for all curated extractors."""
    return {k: get_site_schema(k) for k in CURATED_SITE_SCHEMAS}


def list_site_catalog() -> dict[str, dict[str, Any]]:
    """Return the canonical site catalog consumed by the frontend.

    Aliases are published with the catalog so the browser never needs its own
    copy of the domain/label tables (previously ``app/static/js/util.js``).
    """
    return {
        key: {
            "label": entry["label"],
            "domains": list(entry["domains"]),
            "aliases": list(entry["aliases"]),
            "curated": key in CURATED_SITE_SCHEMAS,
        }
        for key, entry in SITE_CATALOG.items()
    }
