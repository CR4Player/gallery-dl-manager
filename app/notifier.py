"""Failure and recovery notification dispatcher (Telegram, Feishu, Bark, Generic Webhook)."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.db import Database, utc_now_iso

SUPPORTED_CHANNEL_TYPES = ("telegram", "feishu", "bark", "webhook")

CHANNEL_TYPE_LABELS: dict[str, str] = {
    "telegram": "Telegram Bot",
    "feishu": "飞书 / Lark 群机器人",
    "bark": "Bark (iOS)",
    "webhook": "自定义 Webhook",
}

CHANNEL_TYPE_DEFAULTS: dict[str, dict[str, Any]] = {
    "telegram": {
        "bot_token": "",
        "chat_id": "",
        "api_base": "https://api.telegram.org",
    },
    "feishu": {
        "webhook_url": "",
        "secret": "",
    },
    "bark": {
        "server_url": "https://api.day.app",
        "device_key": "",
        "group": "gallery-dl",
    },
    "webhook": {
        "url": "",
        "headers_json": "{}",
    },
}

DEFAULT_NOTIFICATION_CONFIG: dict[str, Any] = {
    "enabled": False,
    "notify_on": ["failed", "auth_error", "partial"],
    "notify_on_recovery": True,
    "cooldown_minutes": 60,
    "use_proxy": False,
    "channels": [],
    "telegram": {"enabled": False, **CHANNEL_TYPE_DEFAULTS["telegram"]},
    "feishu": {"enabled": False, **CHANNEL_TYPE_DEFAULTS["feishu"]},
    "bark": {"enabled": False, **CHANNEL_TYPE_DEFAULTS["bark"]},
    "webhook": {"enabled": False, **CHANNEL_TYPE_DEFAULTS["webhook"]},
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _channel_has_data(ch_type: str, ch_cfg: dict[str, Any]) -> bool:
    if not isinstance(ch_cfg, dict):
        return False
    if ch_cfg.get("enabled"):
        return True
    if ch_type == "telegram":
        return bool(str(ch_cfg.get("bot_token", "")).strip() or str(ch_cfg.get("chat_id", "")).strip())
    if ch_type == "feishu":
        return bool(str(ch_cfg.get("webhook_url", "")).strip() or str(ch_cfg.get("secret", "")).strip())
    if ch_type == "bark":
        return bool(str(ch_cfg.get("device_key", "")).strip())
    if ch_type == "webhook":
        return bool(str(ch_cfg.get("url", "")).strip())
    return False


def _normalize_channel_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ch_type = str(raw.get("type") or "").strip().lower()
    if ch_type not in SUPPORTED_CHANNEL_TYPES:
        return None
    defaults = CHANNEL_TYPE_DEFAULTS[ch_type]
    raw_sub = raw.get("config") if isinstance(raw.get("config"), dict) else raw
    merged_sub = {k: (str(raw_sub.get(k)) if raw_sub.get(k) is not None else defaults[k]) for k in defaults}
    ch_id = str(raw.get("id") or "").strip() or f"ch_{uuid.uuid4().hex[:8]}"
    ch_name = str(raw.get("name") or "").strip() or CHANNEL_TYPE_LABELS[ch_type]
    return {
        "id": ch_id,
        "type": ch_type,
        "name": ch_name,
        "enabled": bool(raw.get("enabled", True)),
        "config": merged_sub,
    }


def normalize_notification_config(raw_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize notification config to canonical `channels` list while keeping legacy keys synced."""
    src = raw_cfg if isinstance(raw_cfg, dict) else {}
    out: dict[str, Any] = {
        "enabled": bool(src.get("enabled", DEFAULT_NOTIFICATION_CONFIG["enabled"])),
        "notify_on": [
            str(x) for x in (src.get("notify_on") if isinstance(src.get("notify_on"), list) else DEFAULT_NOTIFICATION_CONFIG["notify_on"])
            if str(x)
        ],
        "notify_on_recovery": bool(src.get("notify_on_recovery", DEFAULT_NOTIFICATION_CONFIG["notify_on_recovery"])),
        "cooldown_minutes": max(0, min(10080, int(src.get("cooldown_minutes", DEFAULT_NOTIFICATION_CONFIG["cooldown_minutes"]) or 0))),
        "use_proxy": bool(src.get("use_proxy", DEFAULT_NOTIFICATION_CONFIG["use_proxy"])),
        "channels": [],
    }

    channels: list[dict[str, Any]] = []
    if isinstance(src.get("channels"), list):
        seen_ids: set[str] = set()
        for entry in src["channels"]:
            item = _normalize_channel_item(entry)
            if not item:
                continue
            if item["id"] in seen_ids:
                item["id"] = f"ch_{uuid.uuid4().hex[:8]}"
            seen_ids.add(item["id"])
            channels.append(item)
    else:
        for ch_type in SUPPORTED_CHANNEL_TYPES:
            legacy_cfg = src.get(ch_type)
            if isinstance(legacy_cfg, dict) and _channel_has_data(ch_type, legacy_cfg):
                defaults = CHANNEL_TYPE_DEFAULTS[ch_type]
                channels.append({
                    "id": f"legacy_{ch_type}",
                    "type": ch_type,
                    "name": CHANNEL_TYPE_LABELS[ch_type],
                    "enabled": bool(legacy_cfg.get("enabled", False)),
                    "config": {
                        k: (str(legacy_cfg.get(k)) if legacy_cfg.get(k) is not None else defaults[k])
                        for k in defaults
                    },
                })

    out["channels"] = channels

    # Keep legacy top-level dicts synchronized for compatibility
    for ch_type in SUPPORTED_CHANNEL_TYPES:
        first = next((c for c in channels if c["type"] == ch_type), None)
        if first:
            out[ch_type] = {"enabled": bool(first["enabled"]), **copy.deepcopy(first["config"])}
        else:
            out[ch_type] = {"enabled": False, **copy.deepcopy(CHANNEL_TYPE_DEFAULTS[ch_type])}

    return out


def load_notification_config(db: Database) -> dict[str, Any]:
    raw = db.get_setting("notification_config_json")
    if not raw:
        return copy.deepcopy(DEFAULT_NOTIFICATION_CONFIG)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return normalize_notification_config(parsed)
    except json.JSONDecodeError:
        pass
    return copy.deepcopy(DEFAULT_NOTIFICATION_CONFIG)


CHANNEL_URL_FIELDS: dict[str, tuple[str, ...]] = {
    "telegram": ("api_base",),
    "feishu": ("webhook_url",),
    "bark": ("server_url",),
    "webhook": ("url",),
}


def validate_notification_config(cfg: dict[str, Any]) -> None:
    """Reject channel URLs that are not absolute http(s) URLs (empty values are allowed)."""
    for ch in cfg.get("channels") or []:
        sub = ch.get("config") or {}
        for field in CHANNEL_URL_FIELDS.get(ch.get("type", ""), ()):
            val = str(sub.get(field) or "").strip()
            if not val:
                continue
            parsed = urllib.parse.urlsplit(val)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"通知渠道「{ch.get('name')}」的 {field} 必须是 http:// 或 https:// 开头的完整地址")


# Fields the API never returns. Feishu and generic webhook URLs carry the access token in the URL.
CHANNEL_SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token",),
    "feishu": ("webhook_url", "secret"),
    "bark": ("device_key",),
    "webhook": ("url", "headers_json"),
}


def _secret_hint(field: str, value: str) -> str:
    """Non-secret hint so the UI can show which endpoint is configured."""
    if field in CHANNEL_URL_FIELDS.get("feishu", ()) + CHANNEL_URL_FIELDS.get("webhook", ()):
        parts = urllib.parse.urlsplit(value)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}/…"
    return ""


def mask_notification_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Copy of the config for API output: secret fields emptied, `secrets_set` lists what is stored."""
    out = copy.deepcopy(cfg)
    for ch in out.get("channels") or []:
        sub = ch.get("config") or {}
        secrets_set: list[str] = []
        hints: dict[str, str] = {}
        for field in CHANNEL_SECRET_FIELDS.get(ch.get("type", ""), ()):
            val = str(sub.get(field) or "")
            if field == "headers_json" and val.strip() in ("", "{}"):
                sub[field] = ""
                continue
            if val:
                secrets_set.append(field)
                if hint := _secret_hint(field, val):
                    hints[field] = hint
            sub[field] = ""
        ch["secrets_set"] = secrets_set
        ch["secret_hints"] = hints
    for ch_type in SUPPORTED_CHANNEL_TYPES:
        legacy = out.get(ch_type)
        if isinstance(legacy, dict):
            for field in CHANNEL_SECRET_FIELDS.get(ch_type, ()):
                if field in legacy:
                    legacy[field] = ""
    return out


def merge_stored_secrets(incoming: dict[str, Any] | None, stored: dict[str, Any]) -> dict[str, Any]:
    """Normalize `incoming` and fill empty secret fields from the stored channel with the same id and type.

    A channel can list fields in `clear_secrets` to really empty them.
    """
    raw = incoming if isinstance(incoming, dict) else {}
    clear_by_id: dict[str, set[str]] = {}
    for entry in raw.get("channels") or []:
        if isinstance(entry, dict) and entry.get("id") and isinstance(entry.get("clear_secrets"), list):
            clear_by_id[str(entry["id"]).strip()] = {str(x) for x in entry["clear_secrets"]}
    merged = normalize_notification_config(raw)
    stored_by_id = {c["id"]: c for c in (stored.get("channels") or [])}
    for ch in merged["channels"]:
        prev = stored_by_id.get(ch["id"])
        if prev is None or prev.get("type") != ch["type"]:
            continue
        clear = clear_by_id.get(ch["id"], set())
        for field in CHANNEL_SECRET_FIELDS.get(ch["type"], ()):
            value = str(ch["config"].get(field) or "").strip()
            if value and not (field == "headers_json" and value == "{}"):
                continue  # a new value was typed in
            if field in clear:
                ch["config"][field] = CHANNEL_TYPE_DEFAULTS[ch["type"]][field]
            else:
                ch["config"][field] = str((prev.get("config") or {}).get(field) or ch["config"].get(field) or "")
    # Re-run normalization so the legacy top-level dicts mirror the merged channels.
    return normalize_notification_config(merged)


def save_notification_config(db: Database, cfg: dict[str, Any]) -> dict[str, Any]:
    """Save the config; empty secret fields keep their stored values (see merge_stored_secrets)."""
    merged = merge_stored_secrets(cfg, load_notification_config(db))
    validate_notification_config(merged)
    db.set_setting("notification_config_json", json.dumps(merged, ensure_ascii=False))
    return merged


def compute_feishu_sign(secret: str, timestamp: int) -> str:
    """Compute Feishu custom bot HMAC-SHA256 signature."""
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def _redact_detail(detail: str, secrets: list[str]) -> str:
    # Longest first so a URL that contains a token is replaced as a whole.
    for s in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        detail = detail.replace(s, "[REDACTED]")
    return detail


def _http_post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    proxy_url: str = "",
    timeout: int = 12,
    secrets: list[str] | None = None,
    success_check: Callable[[Any], bool] | None = None,
) -> tuple[bool, str]:
    """POST JSON and return (ok, detail). Never raises; detail has URL and secrets redacted.

    `success_check` gets the parsed JSON body of a 2xx response (None if it is not JSON) and
    decides success, for APIs that report errors inside an HTTP 200 (B-M9).
    """
    redact = [url, *(secrets or [])]
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers = {"Content-Type": "application/json; charset=utf-8"}
        if headers:
            req_headers.update(headers)
        # Request() raises ValueError for malformed URLs and quotes the URL (which may
        # contain a bot token) in the message, so it must sit inside the try.
        req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
        handlers = []
        if proxy_url:
            handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(req, timeout=timeout) as resp:
            # Telegram echoes the whole message back, so read enough to parse it.
            body = resp.read(65536).decode("utf-8", errors="replace")
            ok = 200 <= resp.status < 300
            if ok and success_check is not None:
                try:
                    parsed = json.loads(body)
                except ValueError:
                    parsed = None
                ok = bool(success_check(parsed))
            return ok, _redact_detail(f"HTTP {resp.status}: {body[:160]}", redact)
    except urllib.error.HTTPError as exc:
        body = exc.read(256).decode("utf-8", errors="replace")
        return False, _redact_detail(f"HTTP {exc.code}: {body[:160]}", redact)
    except Exception as exc:
        return False, _redact_detail(f"{type(exc).__name__}: {exc}", redact)


def _telegram_ok(body: Any) -> bool:
    return isinstance(body, dict) and body.get("ok") is True


def _feishu_ok(body: Any) -> bool:
    # Current bots answer {"code": 0, "msg": "success"}; older ones {"StatusCode": 0, ...}.
    # Errors such as a bad signature or rate limiting come back as HTTP 200 with another code.
    if not isinstance(body, dict):
        return False
    code = body.get("code", body.get("StatusCode"))
    return code == 0 and not isinstance(code, bool)


def _format_log_channel(item: dict[str, Any]) -> str:
    ch_type = str(item.get("type") or "")
    ch_name = str(item.get("name") or "").strip()
    if ch_name and ch_name != CHANNEL_TYPE_LABELS.get(ch_type, ch_type):
        return f"{ch_type} ({ch_name})"
    return ch_type


def dispatch_channel(
    channel: str | dict[str, Any],
    cfg: dict[str, Any] | None = None,
    *,
    title: str,
    message: str,
    event_meta: dict[str, Any],
    proxy_url: str = "",
) -> tuple[bool, str]:
    if isinstance(channel, dict):
        ch_type = str(channel.get("type") or "").strip().lower()
        ch_cfg = channel.get("config") if isinstance(channel.get("config"), dict) else channel
    else:
        ch_type = str(channel or "").strip().lower()
        ch_cfg = (cfg or {}).get(ch_type, {})

    if ch_type == "telegram":
        token = str(ch_cfg.get("bot_token", "")).strip()
        chat_id = str(ch_cfg.get("chat_id", "")).strip()
        api_base = str(ch_cfg.get("api_base", "https://api.telegram.org")).strip().rstrip("/")
        if not token or not chat_id:
            return False, "Telegram bot_token 或 chat_id 为空"
        url = f"{api_base}/bot{token}/sendMessage"
        return _http_post_json(
            url,
            {"chat_id": chat_id, "text": f"{title}\n\n{message}", "disable_web_page_preview": True},
            proxy_url=proxy_url,
            secrets=[token],
            success_check=_telegram_ok,
        )

    if ch_type == "feishu":
        webhook_url = str(ch_cfg.get("webhook_url", "")).strip()
        secret = str(ch_cfg.get("secret", "")).strip()
        if not webhook_url:
            return False, "飞书 Webhook URL 为空"
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"{title}\n{message}"},
        }
        if secret:
            ts = int(time.time())
            payload["timestamp"] = str(ts)
            payload["sign"] = compute_feishu_sign(secret, ts)
        return _http_post_json(
            webhook_url, payload, proxy_url=proxy_url, secrets=[secret], success_check=_feishu_ok
        )

    if ch_type == "bark":
        server = str(ch_cfg.get("server_url", "https://api.day.app")).strip().rstrip("/")
        key = str(ch_cfg.get("device_key", "")).strip()
        group = str(ch_cfg.get("group", "gallery-dl")).strip()
        if not key:
            return False, "Bark device_key 为空"
        url = f"{server}/push"
        return _http_post_json(
            url,
            {"device_key": key, "title": title, "body": message, "group": group or "gallery-dl"},
            proxy_url=proxy_url,
            secrets=[key],
        )

    if ch_type == "webhook":
        url = str(ch_cfg.get("url", "")).strip()
        if not url:
            return False, "Webhook URL 为空"
        custom_headers: dict[str, str] = {}
        raw_h = str(ch_cfg.get("headers_json", "{}") or "{}").strip()
        try:
            parsed_h = json.loads(raw_h)
            if isinstance(parsed_h, dict):
                custom_headers = {str(k): str(v) for k, v in parsed_h.items()}
        except json.JSONDecodeError:
            return False, "Webhook 自定义 Headers JSON 格式错误"
        payload = {"title": title, "message": message, **event_meta}
        return _http_post_json(
            url, payload, headers=custom_headers, proxy_url=proxy_url, secrets=list(custom_headers.values())
        )

    return False, f"未知通道: {ch_type}"


def _cooldown_active(db: Database, dedup_key: str, cooldown_minutes: int) -> bool:
    if cooldown_minutes <= 0:
        return False
    raw = db.get_setting(f"notify_cooldown:{dedup_key}")
    if not raw:
        return False
    try:
        last_dt = datetime.fromisoformat(raw)
        return datetime.now(timezone.utc) - last_dt < timedelta(minutes=cooldown_minutes)
    except ValueError:
        return False


def _record_cooldown(db: Database, dedup_key: str) -> None:
    db.set_setting(f"notify_cooldown:{dedup_key}", utc_now_iso())


def send_test_notification(
    db: Database,
    cfg: dict[str, Any],
    channel: str | None = None,
    global_proxy: str = "",
    *,
    channel_id: str | None = None,
) -> dict[str, Any]:
    norm_cfg = normalize_notification_config(cfg)
    proxy = global_proxy if norm_cfg.get("use_proxy") else ""
    channels_list: list[dict[str, Any]] = norm_cfg.get("channels") or []

    targets: list[dict[str, Any]] = []
    if channel_id:
        found = next((c for c in channels_list if c["id"] == channel_id), None)
        if not found:
            return {"ok": False, "results": [{"id": channel_id, "channel": "unknown", "ok": False, "detail": "未找到对应的通知渠道"}]}
        targets = [found]
    elif channel:
        found = next((c for c in channels_list if c["id"] == channel), None)
        if not found:
            found = next((c for c in channels_list if c["type"] == channel), None)
        if found:
            targets = [found]
        elif channel in SUPPORTED_CHANNEL_TYPES:
            targets = [{
                "id": f"legacy_{channel}",
                "type": channel,
                "name": CHANNEL_TYPE_LABELS[channel],
                "enabled": True,
                "config": norm_cfg.get(channel, {}),
            }]
        else:
            return {"ok": False, "results": [{"channel": str(channel), "ok": False, "detail": f"未知通道: {channel}"}]}
    else:
        targets = [c for c in channels_list if c.get("enabled")]

    if not targets:
        return {"ok": False, "results": [{"channel": "none", "ok": False, "detail": "未启用任何通知通道"}]}

    results = []
    now = utc_now_iso()
    for ch in targets:
        ok, detail = dispatch_channel(
            ch,
            norm_cfg,
            title="[gallery-dl-manager] 测试通知",
            message=f"这是一条测试推送，说明 {ch['name']} 通道配置正常。\n时间：{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z}",
            event_meta={"event": "test", "timestamp": now},
            proxy_url=proxy,
        )
        results.append({
            "id": ch["id"],
            "channel": ch["type"],
            "name": ch["name"],
            "ok": ok,
            "detail": detail,
        })
        log_ch = _format_log_channel(ch)
        with db.session() as conn:
            conn.execute(
                "INSERT INTO notification_logs (run_id, channel, status, detail, created_at) VALUES (NULL, ?, ?, ?, ?)",
                (log_ch, "sent" if ok else "failed", detail, now),
            )
    return {"ok": all(r["ok"] for r in results), "results": results}


def notify_run_finished(
    db: Database,
    *,
    run_id: int,
    task_id: int | None,
    task_name: str,
    status: str,
    previous_status: str | None,
    error_category: str,
    error_summary: str,
    downloaded_count: int,
    duration_sec: float,
    global_proxy: str = "",
) -> list[dict[str, Any]]:
    """Evaluate notification rules (failure / auth_error / partial / recovery) and send."""
    cfg = load_notification_config(db)
    if status == "success" and previous_status in ("failed", "auth_error", "partial") and task_id is not None:
        with db.session() as conn:
            conn.execute(
                "DELETE FROM settings WHERE key LIKE ?",
                (f"notify_cooldown:task:{int(task_id)}:%",),
            )
    if not cfg.get("enabled"):
        return []

    notify_on = set(cfg.get("notify_on") or [])
    is_recovery = (
        status == "success"
        and bool(cfg.get("notify_on_recovery"))
        and previous_status in ("failed", "auth_error", "partial")
    )

    if not is_recovery and status not in notify_on:
        return []

    dedup_scope = f"task:{task_id}" if task_id is not None else "adhoc"
    if not is_recovery:
        dedup_key = f"{dedup_scope}:{error_category or status}"
        if _cooldown_active(db, dedup_key, int(cfg.get("cooldown_minutes", 60))):
            return []
    else:
        dedup_key = f"{dedup_scope}:recovery"

    enabled_channels = [ch for ch in (cfg.get("channels") or []) if ch.get("enabled")]
    if not enabled_channels:
        return []

    if is_recovery:
        title = f"[gallery-dl] 任务恢复正常：{task_name}"
        body = (
            f"Run #{run_id} 已恢复成功\n"
            f"新增文件：{downloaded_count} | 耗时：{duration_sec:.1f}s"
        )
    else:
        status_label = {
            "auth_error": "认证 / Cookie 失效",
            "failed": "执行失败",
            "partial": "部分失败 / 被拦截",
        }.get(status, status)
        title = f"[gallery-dl] {status_label}：{task_name}"
        body = (
            f"Run #{run_id} | 状态：{status}\n"
            f"新增：{downloaded_count} | 耗时：{duration_sec:.1f}s\n"
            f"原因：{error_summary or '未知错误'}"
        )

    proxy = global_proxy if cfg.get("use_proxy") else ""
    meta = {
        "event": "recovery" if is_recovery else "alert",
        "run_id": run_id,
        "task_id": task_id,
        "task_name": task_name,
        "status": status,
        "error_category": error_category,
        "error_summary": error_summary,
        "downloaded_count": downloaded_count,
        "duration_sec": duration_sec,
    }

    results = []
    any_ok = False
    now = utc_now_iso()
    for ch in enabled_channels:
        ok, detail = dispatch_channel(
            ch, cfg, title=title, message=body, event_meta=meta, proxy_url=proxy
        )
        any_ok = any_ok or ok
        results.append({
            "id": ch["id"],
            "channel": ch["type"],
            "name": ch["name"],
            "ok": ok,
            "detail": detail,
        })
        log_ch = _format_log_channel(ch)
        with db.session() as conn:
            conn.execute(
                "INSERT INTO notification_logs (run_id, channel, status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (run_id, log_ch, "sent" if ok else "failed", detail, now),
            )

    if any_ok and not is_recovery:
        _record_cooldown(db, dedup_key)
    return results
