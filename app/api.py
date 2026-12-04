"""Starlette ASGI application and REST/SSE API for gallery-dl-manager."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import ipaddress
import json
import logging
import mimetypes
import os
import re
import shlex
import socket
import sqlite3
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from app import alerts
from app import cron as cron_mod
from app import insights
from app import notifier
from app import twitter_likes
from app.auth import SESSION_COOKIE_NAME, AuthManager, cookie_secure_flag, is_auth_disabled
from app.config_manager import (
    DEFAULT_DATE_TEMPLATE,
    VALID_ICON_PROVIDERS,
    VALID_ICON_VARIANTS,
    build_postprocessor_spec,
    delete_input_file,
    delete_site_icon_file,
    describe_postprocess_preview,
    extract_secret_values,
    get_app_settings,
    get_inputs_dir,
    get_postprocess_site_configs,
    get_site_icon_configs,
    get_site_icons_dir,
    import_legacy_if_needed,
    list_input_files,
    load_global_config,
    mask_config_secrets,
    parse_cookies_input,
    redact_text,
    restore_masked_secrets,
    save_global_config,
    save_input_file,
    save_postprocess_site_configs,
    save_site_icon_configs,
    summarize_sites,
    synthesize_runtime_config,
    validate_archive_name,
    validate_input_filename,
    validate_safe_subdir,
    write_private_text,
)
from app.db import Database, get_data_dir, utc_now_iso
from app.runner import DEFAULT_LOG_TAIL_LINES, MAX_LOG_TAIL_LINES, TaskManager, tail_log_lines
from app.site_profiles import (
    create_site_profile,
    delete_site_profile,
    ensure_site_profiles_migrated,
    get_default_site_profile,
    get_site_profile,
    list_site_profiles,
    parse_dedup_profile_ids,
    parse_site_profiles_map,
    sync_all_legacy_sites_to_profiles,
    sync_legacy_site_to_default_profile,
    update_site_profile,
)
from app.site_schema import get_site_schema, list_site_schemas
from app.version import get_versions

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")

STATIC_DIR = Path(__file__).parent / "static"


def _count_archive_entries() -> int:
    arch_path = twitter_likes.get_archive_sqlite_path()
    if not arch_path.is_file():
        return 0
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{arch_path}?mode=ro", uri=True, timeout=3.0)
        row = conn.execute("SELECT COUNT(*) FROM archive").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        if conn is not None:
            conn.close()


_BLOCKED_OUTBOUND_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "host.docker.internal",
    "metadata.google.internal",
}


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def validate_outbound_url(url: str, *, allow_dns_failure: bool = False) -> str:
    """Validate that an outbound target URL uses HTTP(S) and resolves only to public IPs."""
    cleaned = str(url or "").strip()
    if not cleaned or cleaned.startswith("-"):
        raise ValueError("请先提供一条有效的 HTTP/HTTPS URL")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("仅支持 http:// 或 https:// 协议目标 URL")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("目标 URL 缺少有效主机名")
    if host in _BLOCKED_OUTBOUND_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("禁止直接探测本机或容器内部主机名")

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_blocked_ip(ip_literal):
            raise ValueError("禁止访问内网、回环或保留 IP 地址")
        return cleaned

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        if allow_dns_failure:
            return cleaned
        raise ValueError(f"目标域名无法解析: {exc}") from exc

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_blocked_ip(resolved_ip):
            raise ValueError("目标域名解析到了内网或受限 IP 地址")
    return cleaned


def _peer_is_trusted_proxy(peer_ip: str) -> bool:
    raw = os.environ.get("TRUSTED_PROXIES", "").strip()
    if not raw or not peer_ip:
        return False
    try:
        peer_addr = ipaddress.ip_address(peer_ip.split("%", 1)[0])
    except ValueError:
        return False
    for token in raw.split(","):
        item = token.strip()
        if not item:
            continue
        try:
            if "/" in item:
                if peer_addr in ipaddress.ip_network(item, strict=False):
                    return True
            elif peer_addr == ipaddress.ip_address(item):
                return True
        except ValueError:
            continue
    return False


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if _peer_is_trusted_proxy(peer):
        xff = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if xff:
            return xff
    return peer


def _require_csrf(request: Request) -> Response | None:
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        if request.headers.get("X-Requested-With") != "fetch":
            return JSONResponse({"error": "Missing X-Requested-With header"}, status_code=403)
    return None


class BadRequestError(ValueError):
    """Client error that maps to HTTP 400 (subclasses ValueError so existing handlers return 400)."""


def _content_length_guard(request: Request, limit: int, label: str) -> None:
    """Reject obviously oversized bodies before reading them into memory.

    Content-Length is client-supplied, so this is only a fast path; callers must
    still check the byte count after reading. Raising BadRequestError keeps the
    response shape consistent with the other body validators.
    """
    raw = request.headers.get("content-length", "").strip()
    if raw.isdigit() and int(raw) > limit:
        raise BadRequestError(f"{label}过大（上限 {limit // 1024} KB）")


async def _read_json_object(request: Request, max_bytes: int = 1024 * 1024) -> dict[str, Any]:
    """Parse the request body as a JSON object. An empty body is treated as {}."""
    _content_length_guard(request, max_bytes, "请求体")
    raw = await request.body()
    if len(raw) > max_bytes:
        raise BadRequestError(f"请求体过大（上限 {max_bytes // 1024} KB）")
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise BadRequestError("请求体不是合法的 JSON") from None
    if not isinstance(data, dict):
        raise BadRequestError("请求体必须是 JSON 对象")
    return data


_TRUE_STRINGS = {"1", "true", "yes", "on"}
_FALSE_STRINGS = {"0", "false", "no", "off", ""}


def _parse_bool(value: Any, field: str, default: bool = False) -> bool:
    """Strict boolean parsing: the string "false" must not become True."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _TRUE_STRINGS:
            return True
        if low in _FALSE_STRINGS:
            return False
    raise BadRequestError(f"{field} 必须是布尔值")


VALID_PROXY_MODES = ("inherit", "direct", "custom")
VALID_POSTPROCESS_MODES = ("inherit", "enabled", "disabled", "custom")
# gallery-dl `skip`: true/false, or abort/terminate/exit/enumerate with an optional ":N".
_SKIP_MODE_RE = re.compile(r"^(?:true|false|enumerate|(?:abort|terminate|exit)(?::[0-9]+)?)$", re.ASCII)


def _parse_choice(value: Any, field: str, choices: tuple[str, ...], default: str) -> str:
    val = default if value is None else str(value).strip()
    if val not in choices:
        raise BadRequestError(f"{field} 只能是 {' / '.join(choices)}，收到 {val!r}")
    return val


def _parse_skip_mode(value: Any) -> str:
    val = "" if value is None else str(value).strip()
    if val and not _SKIP_MODE_RE.match(val.lower()):
        raise BadRequestError(f"skip_mode 无效: {val!r}（可用 true、false、abort:N、terminate:N、exit:N、enumerate）")
    return val


def _parse_extra_args(value: Any) -> str:
    val = "" if value is None else str(value).strip()
    if val:
        try:
            shlex.split(val)
        except ValueError as exc:
            raise BadRequestError(f"额外参数无法解析（{exc}），请检查引号是否成对") from None
    return val


_URL_SPLIT_RE = re.compile(r",\s*(?=https?://)", re.IGNORECASE)


def _split_url_text(raw: str) -> list[str]:
    """Split pasted URLs by line; a comma splits only when another http(s) URL follows it.

    Commas inside a URL (e.g. `?tags=a,b`) are kept.
    """
    out: list[str] = []
    for line in raw.splitlines():
        for part in _URL_SPLIT_RE.split(line):
            item = part.strip()
            if item and not item.startswith("#"):
                out.append(item)
    return out


_LOCAL_HOST_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")


def _allowed_hosts_from_env() -> list[str] | None:
    raw = os.environ.get("ALLOWED_HOSTS", "").strip()
    if not raw:
        return None
    return [h.strip().lower() for h in raw.split(",") if h.strip()]


def _host_without_port(host_header: str) -> str:
    host = host_header.strip().lower()
    if host.startswith("["):  # [ipv6]:port
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def _is_local_hostname(host: str) -> bool:
    """IP literals, localhost, single-label names and common LAN suffixes.

    A DNS rebinding attack needs a public domain under the attacker's control, so these are safe.
    """
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    if host == "localhost" or host.endswith(".localhost"):
        return True
    if "." not in host:
        return True
    return host.endswith(_LOCAL_HOST_SUFFIXES)


def _host_is_allowed(host_header: str, allowed: list[str] | None, auth_disabled: bool) -> bool:
    host = _host_without_port(host_header)
    if not host:
        # Browsers always send Host, so a request without one is not a rebinding attempt.
        return True
    if allowed is not None:
        for pattern in allowed:
            if pattern == "*" or host == pattern:
                return True
            if pattern.startswith("*.") and (host == pattern[2:] or host.endswith(pattern[1:])):
                return True
        return False
    if not auth_disabled:
        return True
    return _is_local_hostname(host)


def _task_row_to_dict(row: Any) -> dict[str, Any]:
    urls = json.loads(row["urls_json"])
    next_times: list[str] = []
    cron_desc = ""
    try:
        cron_desc = cron_mod.describe_cron_zh(row["cron_expr"])
        if row["enabled"]:
            next_times = [dt.isoformat(timespec="seconds") for dt in cron_mod.next_runs(row["cron_expr"], count=3)]
    except Exception:
        cron_desc = f"Cron 无效: {row['cron_expr']}"
    pp_mode = row["postprocess_mode"]
    pp_date = row["postprocess_date_field"] if "postprocess_date_field" in row.keys() else ""
    pp_cmd = row["postprocess_command"] if "postprocess_command" in row.keys() else ""
    preview = (
        describe_postprocess_preview(mode="custom", custom_command=pp_cmd)
        if pp_mode == "custom"
        else describe_postprocess_preview(mode="builtin", date_template=pp_date)
        if pp_mode == "enabled"
        else describe_postprocess_preview(mode="disabled")
        if pp_mode == "disabled"
        else {"mode": "inherit", "exec_command": "按站点配置分别执行", "exiftool_image_cmd": "", "exiftool_video_cmd": ""}
    )
    tkeys = row.keys()
    return {
        "id": row["id"],
        "name": row["name"],
        "urls": urls,
        "enabled": bool(row["enabled"]),
        "cron_expr": row["cron_expr"],
        "cron_desc": cron_desc,
        "next_runs": next_times,
        "proxy_mode": row["proxy_mode"],
        "proxy_url": row["proxy_url"],
        "subdir": row["subdir"],
        "skip_mode": row["skip_mode"],
        "extra_args": row["extra_args"],
        "filename_format": row["filename_format"] if "filename_format" in tkeys else "",
        "input_file": row["input_file"] if "input_file" in tkeys else "",
        "site_profiles": parse_site_profiles_map(row["site_profiles_json"]) if "site_profiles_json" in tkeys else {},
        "archive_name": row["archive_name"] if "archive_name" in tkeys else "",
        "archive_dedup_profiles": parse_dedup_profile_ids(row["archive_dedup_profiles_json"]) if "archive_dedup_profiles_json" in tkeys else [],
        "use_archive": bool(row["use_archive"]),
        "archive_backfill": bool(row["archive_backfill"]) if "archive_backfill" in tkeys else False,
        "postprocess_mode": pp_mode,
        "postprocess_date_field": pp_date,
        "postprocess_command": pp_cmd,
        "postprocess_preview": preview,
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_run_id": row["last_run_id"],
        "last_status": row["last_status"],
        "last_run_at": row["last_run_at"],
        "consecutive_failures": row["consecutive_failures"],
    }


def _run_row_to_dict(row: Any) -> dict[str, Any]:
    raw_urls = json.loads(row["urls_json"])
    display_urls = raw_urls if len(raw_urls) <= 5 else raw_urls[:3] + [f"... (共 {len(raw_urls)} 条)"]
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "task_name": row["task_name"],
        "trigger_type": row["trigger_type"],
        "urls": display_urls,
        "url_count": len(raw_urls),
        "simulate": bool(row["simulate"]),
        "status": row["status"],
        "exit_code": row["exit_code"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration_sec": row["duration_sec"],
        "downloaded_count": row["downloaded_count"],
        "skipped_count": row["skipped_count"],
        "postprocess_ok": row["postprocess_ok"],
        "postprocess_warn": row["postprocess_warn"],
        "error_summary": row["error_summary"],
        "error_category": row["error_category"],
        "created_at": row["created_at"],
    }


def create_app(db: Database | None = None) -> Starlette:
    database = db if db is not None else Database()
    auth = AuthManager(database)
    manager = TaskManager(database)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        database.init_schema()
        get_inputs_dir()
        import_legacy_if_needed(database)
        ensure_site_profiles_migrated(database)
        twitter_likes.ensure_twitter_likes_migrated(database)
        setup_token = auth.ensure_initialized()
        if setup_token:
            auth.print_setup_banner(setup_token)
        await manager.start()
        try:
            yield
        finally:
            await manager.stop()

    def _run_with_live(row: Any) -> dict[str, Any]:
        d = _run_row_to_dict(row)
        if d["status"] == "running":
            if snap := manager.get_live_snapshot(int(d["id"])):
                d.update(
                    {
                        "downloaded_count": snap["downloaded_count"],
                        "skipped_count": snap["skipped_count"],
                        "postprocess_ok": snap["postprocess_ok"],
                        "postprocess_warn": snap["postprocess_warn"],
                        "duration_sec": snap["duration_sec"],
                    }
                )
        return d

    def _is_authenticated(request: Request) -> bool:
        if is_auth_disabled():
            return True
        return auth.verify_session_cookie(request.cookies.get(SESSION_COOKIE_NAME))

    def _guard_api(request: Request) -> Response | None:
        if not _is_authenticated(request):
            return JSONResponse({"error": "未登录或会话已过期"}, status_code=401)
        return _require_csrf(request)

    def _has_valid_sync_token(request: Request) -> bool:
        auth_header = request.headers.get("Authorization", "")
        token = ""
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        elif request.query_params.get("token"):
            token = request.query_params.get("token", "").strip()
        return twitter_likes.verify_sync_token(database, token)

    def _guard_sync_or_admin(request: Request) -> Response | None:
        if _has_valid_sync_token(request):
            return None
        return _guard_api(request)

    _health_cache: dict[str, Any] = {"data": None, "expires_at": 0.0}

    async def health(_request: Request) -> Response:
        now = time.time()
        if _health_cache["expires_at"] > now:
            return JSONResponse(_health_cache["data"])

        settings = get_app_settings(database)
        with database.session() as conn:
            running = conn.execute("SELECT COUNT(*) FROM runs WHERE status = 'running'").fetchone()[0]
            queued = conn.execute("SELECT COUNT(*) FROM runs WHERE status = 'queued'").fetchone()[0]
        result = {
            "status": "ok",
            "scheduler_paused": settings["scheduler_paused"],
            "running_count": running,
            "queued_count": queued,
            "versions": await asyncio.to_thread(get_versions),
        }
        _health_cache["data"] = result
        _health_cache["expires_at"] = now + 5.0
        return JSONResponse(result)

    async def page_index(request: Request) -> Response:
        if not is_auth_disabled():
            if not auth.is_configured():
                return RedirectResponse("/setup", status_code=302)
            if not _is_authenticated(request):
                return RedirectResponse("/login", status_code=302)
        return FileResponse(STATIC_DIR / "index.html")

    async def page_login(request: Request) -> Response:
        if is_auth_disabled():
            return RedirectResponse("/", status_code=302)
        if not auth.is_configured():
            return RedirectResponse("/setup", status_code=302)
        if _is_authenticated(request):
            return RedirectResponse("/", status_code=302)
        return FileResponse(STATIC_DIR / "login.html")

    async def page_setup(request: Request) -> Response:
        if is_auth_disabled():
            return RedirectResponse("/", status_code=302)
        if auth.is_configured():
            return RedirectResponse("/login" if not _is_authenticated(request) else "/", status_code=302)
        return FileResponse(STATIC_DIR / "login.html")

    async def api_auth_status(request: Request) -> Response:
        return JSONResponse(
            {
                "auth_disabled": is_auth_disabled(),
                "configured": auth.is_configured(),
                "authenticated": _is_authenticated(request),
            }
        )

    async def api_auth_setup(request: Request) -> Response:
        if csrf := _require_csrf(request):
            return csrf
        ip = _client_ip(request)
        if wait := auth.limiter.check_blocked(ip):
            return JSONResponse({"error": f"尝试次数过多，请在 {wait} 秒后重试"}, status_code=429)
        body = await _read_json_object(request)
        token = str(body.get("token", ""))
        password = str(body.get("password", ""))
        try:
            ok = auth.complete_setup(token, password)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not ok:
            auth.limiter.record_failure(ip)
            return JSONResponse({"error": "初始化口令不正确"}, status_code=403)
        auth.limiter.reset(ip)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            auth.create_session_cookie(),
            httponly=True,
            samesite="lax",
            secure=cookie_secure_flag(),
            max_age=30 * 24 * 3600,
        )
        return resp

    async def api_auth_login(request: Request) -> Response:
        if csrf := _require_csrf(request):
            return csrf
        if not auth.is_configured():
            return JSONResponse({"error": "站点尚未初始化"}, status_code=400)
        ip = _client_ip(request)
        if wait := auth.limiter.check_blocked(ip):
            return JSONResponse({"error": f"登录失败次数过多，请在 {wait} 秒后重试"}, status_code=429)
        body = await _read_json_object(request)
        password = str(body.get("password", ""))
        if not auth.verify_login(password):
            auth.limiter.record_failure(ip)
            return JSONResponse({"error": "密码错误"}, status_code=401)
        auth.limiter.reset(ip)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            auth.create_session_cookie(),
            httponly=True,
            samesite="lax",
            secure=cookie_secure_flag(),
            max_age=30 * 24 * 3600,
        )
        return resp

    async def api_auth_logout(request: Request) -> Response:
        if csrf := _require_csrf(request):
            return csrf
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE_NAME)
        return resp

    async def api_auth_password(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        cur_pw = str(body.get("current_password", ""))
        new_pw = str(body.get("new_password", ""))
        try:
            ok = auth.change_password(cur_pw, new_pw)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not ok:
            return JSONResponse({"error": "当前密码错误"}, status_code=400)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            auth.create_session_cookie(),
            httponly=True,
            samesite="lax",
            secure=cookie_secure_flag(),
            max_age=30 * 24 * 3600,
        )
        return resp

    async def api_dashboard(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        settings = get_app_settings(database)
        today_start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(timespec="seconds")
        week_start = (datetime.now().astimezone() - timedelta(days=7)).astimezone(timezone.utc).isoformat(timespec="seconds")
        with database.session() as conn:
            active_rows = conn.execute(
                "SELECT * FROM runs WHERE status IN ('running', 'queued') ORDER BY id ASC"
            ).fetchall()
            recent_rows = conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT 15"
            ).fetchall()
            alert_rows = conn.execute(
                "SELECT * FROM runs WHERE status IN ('failed', 'auth_error', 'partial') ORDER BY id DESC LIMIT 5"
            ).fetchall()
            today_dl = conn.execute(
                "SELECT COALESCE(SUM(downloaded_count), 0) FROM runs WHERE created_at >= ? AND simulate = 0",
                (today_start,),
            ).fetchone()[0]
            week_dl = conn.execute(
                "SELECT COALESCE(SUM(downloaded_count), 0) FROM runs WHERE created_at >= ? AND simulate = 0",
                (week_start,),
            ).fetchone()[0]
            task_stats = conn.execute("""
                SELECT
                    COUNT(*) as total,
                    COALESCE(SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END), 0) as enabled,
                    COALESCE(SUM(CASE WHEN consecutive_failures > 0 THEN 1 ELSE 0 END), 0) as failing
                FROM tasks
            """).fetchone()
            task_total = task_stats['total']
            task_enabled = task_stats['enabled']
            task_failing = task_stats['failing']
            enabled_rows = conn.execute(
                "SELECT id, name, cron_expr, last_status FROM tasks WHERE enabled = 1 ORDER BY id ASC"
            ).fetchall()
            tw_sync_ids = conn.execute("SELECT COUNT(*) FROM twitter_liked_ids").fetchone()[0]

        upcoming_tasks: list[dict[str, Any]] = []
        for tr in enabled_rows:
            try:
                nxt_list = cron_mod.next_runs(tr["cron_expr"], count=1)
                if not nxt_list:
                    continue
                nxt_dt = nxt_list[0]
                upcoming_tasks.append(
                    {
                        "id": int(tr["id"]),
                        "name": str(tr["name"]),
                        "cron_expr": str(tr["cron_expr"]),
                        "cron_desc": cron_mod.describe_cron_zh(tr["cron_expr"]),
                        "next_run_at": nxt_dt.isoformat(timespec="seconds"),
                        "last_status": tr["last_status"],
                    }
                )
            except Exception:
                continue
        upcoming_tasks.sort(key=lambda x: x["next_run_at"])
        upcoming_tasks = upcoming_tasks[:5]

        archive_entries = await asyncio.to_thread(_count_archive_entries)
        input_files_count = len(list_input_files())
        alert_summary = alerts.list_alerts(database, limit=50)

        return JSONResponse(
            {
                "scheduler_paused": settings["scheduler_paused"],
                "legacy_import_notice": database.get_setting("legacy_import_notice") == "1",
                "unread_alerts_count": alert_summary["unread_count"],
                "stats": {
                    "today_downloaded": int(today_dl),
                    "week_downloaded": int(week_dl),
                    "task_total": int(task_total),
                    "task_enabled": int(task_enabled),
                    "task_failing": int(task_failing),
                    "running_count": sum(1 for r in active_rows if r["status"] == "running"),
                    "queued_count": sum(1 for r in active_rows if r["status"] == "queued"),
                },
                "active_runs": [_run_with_live(r) for r in active_rows],
                "upcoming_tasks": upcoming_tasks,
                "storage_summary": {
                    "archive_entries": archive_entries,
                    "twitter_sync_ids": int(tw_sync_ids),
                    "input_files_count": input_files_count,
                },
                "recent_runs": [_run_with_live(r) for r in recent_rows],
                "recent_alerts": [_run_with_live(r) for r in alert_rows],
                "versions": await asyncio.to_thread(get_versions),
            }
        )

    async def api_alerts_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        data = alerts.list_alerts(database, limit=50)
        run_ids = sorted({int(it["run_id"]) for it in data["items"] if it.get("kind") == "run_error" and it.get("run_id")})
        if run_ids:
            conf = load_global_config(database)
            known_sites = list((conf.get("extractor") or {}).keys()) if isinstance(conf.get("extractor"), dict) else []
            placeholders = ",".join("?" for _ in run_ids)
            with database.session() as conn:
                rrows = conn.execute(
                    f"SELECT id, urls_json FROM runs WHERE id IN ({placeholders})",
                    run_ids,
                ).fetchall()
            run_sites = {
                int(r["id"]): insights.match_sites(json.loads(r["urls_json"] or "[]"), known_sites=known_sites)
                for r in rrows
            }
            for it in data["items"]:
                if it.get("kind") == "run_error" and it.get("run_id") in run_sites:
                    it["sites"] = run_sites[int(it["run_id"])]
        return JSONResponse(data)

    async def api_alerts_read(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        alerts.mark_alerts_read(
            database,
            alert_key=body.get("alert_key"),
            mark_all=bool(body.get("all")),
        )
        manager.emit_global({"type": "alerts_changed"})
        return await api_alerts_list(request)

    async def api_alerts_clear(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        alerts.clear_alerts(
            database,
            alert_key=body.get("alert_key"),
            clear_all=bool(body.get("all")),
        )
        manager.emit_global({"type": "alerts_changed"})
        return await api_alerts_list(request)

    async def api_scheduler_pause(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        database.set_setting("scheduler_paused", "1")
        manager.emit_global({"type": "scheduler", "paused": True})
        return JSONResponse({"scheduler_paused": True})

    async def api_scheduler_resume(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        database.set_setting("scheduler_paused", "0")
        manager.emit_global({"type": "scheduler", "paused": False})
        return JSONResponse({"scheduler_paused": False})

    async def api_download(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        raw_urls = body.get("file_content") or body.get("urls", "")
        if isinstance(raw_urls, str):
            urls = _split_url_text(raw_urls)
        elif isinstance(raw_urls, list):
            urls = [str(u).strip() for u in raw_urls if str(u).strip() and not str(u).strip().startswith("#")]
        else:
            urls = []
        input_file = str(body.get("input_file", "")).strip()
        try:
            validate_safe_subdir(str(body.get("subdir", "")))
            pp_mode = _parse_choice(body.get("postprocess_mode"), "postprocess_mode", VALID_POSTPROCESS_MODES, "inherit")
            pp_date = str(body.get("postprocess_date_field", "")).strip()
            pp_cmd = str(body.get("postprocess_command", "")).strip()
            if pp_mode == "custom":
                build_postprocessor_spec(mode="custom", custom_command=pp_cmd)
            run_id = manager.enqueue_adhoc(
                urls=urls,
                input_file=input_file,
                proxy_mode=_parse_choice(body.get("proxy_mode"), "proxy_mode", VALID_PROXY_MODES, "inherit"),
                proxy_url=str(body.get("proxy_url", "")),
                subdir=str(body.get("subdir", "")),
                skip_mode=_parse_skip_mode(body.get("skip_mode")),
                filename_format=str(body.get("filename_format", "")),
                extra_args=_parse_extra_args(body.get("extra_args")),
                use_archive=_parse_bool(body.get("use_archive"), "use_archive", False),
                archive_backfill=_parse_bool(body.get("archive_backfill"), "archive_backfill", False),
                archive_name=str(body.get("archive_name", "")).strip(),
                archive_dedup_profiles=parse_dedup_profile_ids(body.get("archive_dedup_profiles")),
                site_profiles=parse_site_profiles_map(body.get("site_profiles")),
                postprocess_mode=pp_mode,
                postprocess_date_field=pp_date,
                postprocess_command=pp_cmd,
                simulate=_parse_bool(body.get("simulate"), "simulate", False),
                name=str(body.get("name", "临时下载")).strip() or "临时下载",
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"run_id": run_id}, status_code=201)

    async def api_tasks_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        conf = load_global_config(database)
        profiles = list_site_profiles(database)
        known_sites = sorted(
            {k for k in ((conf.get("extractor") or {}).keys() if isinstance(conf.get("extractor"), dict) else [])}
            | {p["site"] for p in profiles}
        )
        recent_map = await asyncio.to_thread(insights.fetch_tasks_recent_statuses, database, limit_per_task=10)
        with database.session() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall()
        tasks_out = []
        for r in rows:
            td = _task_row_to_dict(r)
            td["recent_statuses"] = recent_map.get(int(td["id"]), [])
            td["sites"] = insights.match_sites(td["urls"], known_sites=known_sites, input_file=td.get("input_file", ""))
            tasks_out.append(td)
        return JSONResponse({"tasks": tasks_out})

    async def api_tasks_detail(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        task_id = int(request.path_params["task_id"])
        with database.session() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "任务不存在"}, status_code=404)
        conf = load_global_config(database)
        profiles = list_site_profiles(database)
        known_sites = sorted(
            {k for k in ((conf.get("extractor") or {}).keys() if isinstance(conf.get("extractor"), dict) else [])}
            | {p["site"] for p in profiles}
        )
        detail = insights.compute_task_detail(database, row, known_sites=known_sites)
        task_dict = _task_row_to_dict(row)
        task_dict["sites"] = detail["sites"]
        return JSONResponse(
            {
                "task": task_dict,
                "recent_runs": [_run_with_live(r) for r in detail["recent_rows"]],
                "health": detail["health"],
                "sites": detail["sites"],
            }
        )

    async def api_tasks_create(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        try:
            name = str(body.get("name", "")).strip()
            if not name:
                raise ValueError("任务名称不能为空")
            raw_urls = body.get("urls", [])
            if isinstance(raw_urls, str):
                urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]
            else:
                urls = [str(u).strip() for u in raw_urls if str(u).strip()]
            raw_input_file = str(body.get("input_file", "")).strip()
            input_file = validate_input_filename(raw_input_file) if raw_input_file else ""
            if not urls and not input_file:
                raise ValueError("请填写至少一个 URL 或选择一个输入文件")
            cron_expr = cron_mod.validate_cron(str(body.get("cron_expr", "0 */6 * * *")))
            subdir = validate_safe_subdir(str(body.get("subdir", "")))
            archive_name = validate_archive_name(str(body.get("archive_name", "")))
            archive_dedup_ids = parse_dedup_profile_ids(body.get("archive_dedup_profiles"))
            site_profiles_map = parse_site_profiles_map(body.get("site_profiles"))
            pp_mode = _parse_choice(body.get("postprocess_mode"), "postprocess_mode", VALID_POSTPROCESS_MODES, "inherit")
            pp_date = str(body.get("postprocess_date_field", "")).strip()
            pp_cmd = str(body.get("postprocess_command", "")).strip()
            if pp_mode == "custom":
                build_postprocessor_spec(mode="custom", custom_command=pp_cmd)
            proxy_mode = _parse_choice(body.get("proxy_mode"), "proxy_mode", VALID_PROXY_MODES, "inherit")
            skip_mode = _parse_skip_mode(body.get("skip_mode"))
            extra_args = _parse_extra_args(body.get("extra_args"))
            enabled = _parse_bool(body.get("enabled"), "enabled", True)
            use_archive = _parse_bool(body.get("use_archive"), "use_archive", False)
            archive_backfill = use_archive and _parse_bool(body.get("archive_backfill"), "archive_backfill", False)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        now = utc_now_iso()
        with database.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO tasks (
                    name, urls_json, enabled, cron_expr, proxy_mode, proxy_url,
                    subdir, skip_mode, extra_args, filename_format, input_file,
                    site_profiles_json, archive_name, archive_dedup_profiles_json, use_archive, archive_backfill,
                    postprocess_mode, postprocess_date_field, postprocess_command,
                    notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    json.dumps(urls, ensure_ascii=False),
                    1 if enabled else 0,
                    cron_expr,
                    proxy_mode,
                    str(body.get("proxy_url", "")).strip(),
                    subdir,
                    skip_mode,
                    extra_args,
                    str(body.get("filename_format", "")).strip(),
                    input_file,
                    json.dumps(site_profiles_map, ensure_ascii=False),
                    archive_name,
                    json.dumps(archive_dedup_ids),
                    1 if use_archive else 0,
                    1 if archive_backfill else 0,
                    pp_mode,
                    pp_date,
                    pp_cmd,
                    str(body.get("notes", "")).strip(),
                    now,
                    now,
                ),
            )
            task_id = int(cur.lastrowid)
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"task": _task_row_to_dict(row)}, status_code=201)

    async def api_tasks_update(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        task_id = int(request.path_params["task_id"])
        body = await _read_json_object(request)
        try:
            name = str(body.get("name", "")).strip()
            if not name:
                raise ValueError("任务名称不能为空")
            raw_urls = body.get("urls", [])
            if isinstance(raw_urls, str):
                urls = [u.strip() for u in raw_urls.splitlines() if u.strip()]
            else:
                urls = [str(u).strip() for u in raw_urls if str(u).strip()]
            raw_input_file = str(body.get("input_file", "")).strip()
            input_file = validate_input_filename(raw_input_file) if raw_input_file else ""
            if not urls and not input_file:
                raise ValueError("请填写至少一个 URL 或选择一个输入文件")
            cron_expr = cron_mod.validate_cron(str(body.get("cron_expr", "0 */6 * * *")))
            subdir = validate_safe_subdir(str(body.get("subdir", "")))
            archive_name = validate_archive_name(str(body.get("archive_name", "")))
            archive_dedup_ids = parse_dedup_profile_ids(body.get("archive_dedup_profiles"))
            site_profiles_map = parse_site_profiles_map(body.get("site_profiles"))
            pp_mode = _parse_choice(body.get("postprocess_mode"), "postprocess_mode", VALID_POSTPROCESS_MODES, "inherit")
            pp_date = str(body.get("postprocess_date_field", "")).strip()
            pp_cmd = str(body.get("postprocess_command", "")).strip()
            if pp_mode == "custom":
                build_postprocessor_spec(mode="custom", custom_command=pp_cmd)
            proxy_mode = _parse_choice(body.get("proxy_mode"), "proxy_mode", VALID_PROXY_MODES, "inherit")
            skip_mode = _parse_skip_mode(body.get("skip_mode"))
            extra_args = _parse_extra_args(body.get("extra_args"))
            enabled = _parse_bool(body.get("enabled"), "enabled", True)
            use_archive = _parse_bool(body.get("use_archive"), "use_archive", False)
            archive_backfill = use_archive and _parse_bool(body.get("archive_backfill"), "archive_backfill", False)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        with database.session() as conn:
            cur = conn.execute(
                """
                UPDATE tasks
                SET name = ?, urls_json = ?, enabled = ?, cron_expr = ?, proxy_mode = ?, proxy_url = ?,
                    subdir = ?, skip_mode = ?, extra_args = ?, filename_format = ?, input_file = ?,
                    site_profiles_json = ?, archive_name = ?, archive_dedup_profiles_json = ?, use_archive = ?, archive_backfill = ?,
                    postprocess_mode = ?, postprocess_date_field = ?, postprocess_command = ?,
                    notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    json.dumps(urls, ensure_ascii=False),
                    1 if enabled else 0,
                    cron_expr,
                    proxy_mode,
                    str(body.get("proxy_url", "")).strip(),
                    subdir,
                    skip_mode,
                    extra_args,
                    str(body.get("filename_format", "")).strip(),
                    input_file,
                    json.dumps(site_profiles_map, ensure_ascii=False),
                    archive_name,
                    json.dumps(archive_dedup_ids),
                    1 if use_archive else 0,
                    1 if archive_backfill else 0,
                    pp_mode,
                    pp_date,
                    pp_cmd,
                    str(body.get("notes", "")).strip(),
                    utc_now_iso(),
                    task_id,
                ),
            )
            if cur.rowcount == 0:
                return JSONResponse({"error": "任务不存在"}, status_code=404)
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"task": _task_row_to_dict(row)})

    async def api_tasks_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        task_id = int(request.path_params["task_id"])
        cancelled_run_ids: list[int] = []
        with database.session() as conn:
            task = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                return JSONResponse({"error": "任务不存在"}, status_code=404)
            cancelled_run_ids = [
                int(row["id"])
                for row in conn.execute(
                    "SELECT id FROM runs WHERE task_id = ? AND status = 'queued'",
                    (task_id,),
                ).fetchall()
            ]
            if cancelled_run_ids:
                placeholders = ",".join("?" for _ in cancelled_run_ids)
                conn.execute(
                    f"""
                    UPDATE runs
                    SET status = 'cancelled', finished_at = ?, error_category = 'cancelled',
                        error_summary = '所属任务已删除，排队运行已取消'
                    WHERE id IN ({placeholders}) AND status = 'queued'
                    """,
                    [utc_now_iso(), *cancelled_run_ids],
                )
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        for run_id in cancelled_run_ids:
            manager._emit_run_event(run_id, {"type": "done", "status": "cancelled"})
            manager.emit_global({"type": "run_finished", "run_id": run_id, "status": "cancelled"})
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"ok": True})

    async def api_tasks_run(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        task_id = int(request.path_params["task_id"])
        simulate = False
        try:
            body = await _read_json_object(request)
            simulate = bool(body.get("simulate", False))
        except Exception:
            pass
        try:
            run_id, already_active = manager.enqueue_task(task_id, trigger_type="manual", simulate=simulate)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)
        return JSONResponse({"run_id": run_id, "already_active": already_active})

    async def api_tasks_toggle(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        task_id = int(request.path_params["task_id"])
        with database.session() as conn:
            row = conn.execute("SELECT enabled FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return JSONResponse({"error": "任务不存在"}, status_code=404)
            new_val = 0 if row["enabled"] else 1
            conn.execute("UPDATE tasks SET enabled = ?, updated_at = ? WHERE id = ?", (new_val, utc_now_iso(), task_id))
            updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if new_val == 1:
            database.delete_setting("legacy_import_notice")
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"task": _task_row_to_dict(updated)})

    async def api_tasks_enable_all(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        with database.session() as conn:
            conn.execute("UPDATE tasks SET enabled = 1, updated_at = ?", (utc_now_iso(),))
        database.delete_setting("legacy_import_notice")
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"ok": True})

    async def api_tasks_batch(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        action = str(body.get("action", "")).strip()
        raw_ids = body.get("task_ids", [])
        if action not in ("enable", "disable", "delete"):
            return JSONResponse({"error": "不支持的批量操作"}, status_code=400)
        if not isinstance(raw_ids, list):
            return JSONResponse({"error": "task_ids 格式无效"}, status_code=400)
        task_ids = sorted({int(x) for x in raw_ids if str(x).isdigit()})
        if not task_ids:
            return JSONResponse({"error": "请至少选择一个任务"}, status_code=400)

        placeholders = ",".join("?" for _ in task_ids)
        now = utc_now_iso()
        cancelled_run_ids: list[int] = []
        with database.session() as conn:
            if action == "enable":
                cur = conn.execute(
                    f"UPDATE tasks SET enabled = 1, updated_at = ? WHERE id IN ({placeholders})",
                    [now, *task_ids],
                )
            elif action == "disable":
                cur = conn.execute(
                    f"UPDATE tasks SET enabled = 0, updated_at = ? WHERE id IN ({placeholders})",
                    [now, *task_ids],
                )
            else:
                cancelled_run_ids = [
                    int(row["id"])
                    for row in conn.execute(
                        f"SELECT id FROM runs WHERE task_id IN ({placeholders}) AND status = 'queued'",
                        task_ids,
                    ).fetchall()
                ]
                if cancelled_run_ids:
                    run_placeholders = ",".join("?" for _ in cancelled_run_ids)
                    conn.execute(
                        f"""
                        UPDATE runs
                        SET status = 'cancelled', finished_at = ?, error_category = 'cancelled',
                            error_summary = '所属任务已删除，排队运行已取消'
                        WHERE id IN ({run_placeholders}) AND status = 'queued'
                        """,
                        [now, *cancelled_run_ids],
                    )
                cur = conn.execute(
                    f"DELETE FROM tasks WHERE id IN ({placeholders})",
                    task_ids,
                )
        for run_id in cancelled_run_ids:
            manager._emit_run_event(run_id, {"type": "done", "status": "cancelled"})
            manager.emit_global({"type": "run_finished", "run_id": run_id, "status": "cancelled"})
        if action == "enable":
            database.delete_setting("legacy_import_notice")
        manager.emit_global({"type": "tasks_changed"})
        return JSONResponse({"ok": True, "affected": cur.rowcount})

    async def api_tasks_dismiss_notice(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        database.delete_setting("legacy_import_notice")
        return JSONResponse({"ok": True})

    async def api_cron_preview(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        expr = str(body.get("cron_expr", ""))
        try:
            norm = cron_mod.validate_cron(expr)
            desc = cron_mod.describe_cron_zh(norm)
            nxt = [dt.strftime("%Y-%m-%d %H:%M:%S %Z") for dt in cron_mod.next_runs(norm, count=3)]
            return JSONResponse({"valid": True, "normalized": norm, "description": desc, "next_runs": nxt})
        except ValueError as exc:
            return JSONResponse({"valid": False, "error": str(exc)}, status_code=400)

    async def api_runs_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        status_filter = request.query_params.get("status", "").strip()
        task_id_raw = request.query_params.get("task_id", "").strip()
        before_id_raw = request.query_params.get("before_id", "").strip()
        try:
            limit = max(1, min(200, int(request.query_params.get("limit", "50"))))
            offset = max(0, int(request.query_params.get("offset", "0")))
        except (TypeError, ValueError):
            return JSONResponse({"error": "limit 或 offset 参数格式无效"}, status_code=400)

        clauses = []
        params: list[Any] = []
        if status_filter:
            clauses.append("status = ?")
            params.append(status_filter)
        if task_id_raw.isdigit():
            clauses.append("task_id = ?")
            params.append(int(task_id_raw))
        if before_id_raw.isdigit():
            clauses.append("id < ?")
            params.append(int(before_id_raw))
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        with database.session() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM runs {where_sql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM runs {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
        return JSONResponse({"total": int(total), "runs": [_run_with_live(r) for r in rows]})

    async def api_runs_detail(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        run_id = int(request.path_params["run_id"])
        with database.session() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return JSONResponse({"error": "运行记录不存在"}, status_code=404)
            file_rows = conn.execute(
                "SELECT file_path, status, created_at FROM run_files WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        log_lines: list[str] = []
        log_truncated = False
        lp = Path(row["log_file"]) if row["log_file"] else None
        if row["status"] not in ("queued", "running"):
            log_lines, log_truncated = tail_log_lines(lp, max_lines=500)
        run_dict = _run_with_live(row)
        files_out = [dict(f) for f in file_rows]
        if row["status"] == "running":
            if snap := manager.get_live_snapshot(run_id):
                files_out = [{"file_path": p, "status": "downloaded", "created_at": ""} for p in snap["files"]]
        return JSONResponse(
            {
                "run": run_dict,
                "files": files_out,
                "log_lines": log_lines,
                "log_truncated": log_truncated,
            }
        )

    async def api_runs_log(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        run_id = int(request.path_params["run_id"])
        download = request.query_params.get("download") == "1"
        tail_raw = request.query_params.get("tail", "").strip()
        tail_count: int | None = None
        if tail_raw:
            try:
                tail_count = max(1, min(MAX_LOG_TAIL_LINES, int(tail_raw)))
            except (TypeError, ValueError):
                return JSONResponse({"error": "tail 参数格式无效"}, status_code=400)
        with database.session() as conn:
            row = conn.execute("SELECT log_file FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "运行记录不存在"}, status_code=404)
        lp = Path(row["log_file"]) if row["log_file"] else None
        if download:
            if lp and lp.is_file():
                return FileResponse(
                    lp,
                    media_type="text/plain; charset=utf-8",
                    filename=f"gallery-dl-run-{run_id}.log",
                )
            return PlainTextResponse(
                "",
                headers={"Content-Disposition": f'attachment; filename="gallery-dl-run-{run_id}.log"'},
            )
        if not lp or not lp.is_file():
            return PlainTextResponse("")
        if tail_count is not None:
            lines, _ = await asyncio.to_thread(tail_log_lines, lp, max_lines=tail_count)
            return PlainTextResponse("\n".join(lines) + ("\n" if lines else ""))

        max_preview_bytes = 4 * 1024 * 1024

        def _read_bounded() -> str:
            size = lp.stat().st_size
            with lp.open("rb") as f:
                if size > max_preview_bytes:
                    f.seek(size - max_preview_bytes)
                    raw = f.read()
                    nl = raw.find(b"\n")
                    if nl != -1:
                        raw = raw[nl + 1 :]
                    return (
                        f"[提示] 日志体积 {size} 字节，界面预览仅展示末尾约 4 MB；点击右上角「下载」获取完整日志。\n"
                        + raw.decode("utf-8", errors="replace")
                    )
                return f.read().decode("utf-8", errors="replace")

        return PlainTextResponse(await asyncio.to_thread(_read_bounded))

    async def api_runs_stream(request: Request) -> Response:
        if not _is_authenticated(request):
            return JSONResponse({"error": "未登录或会话已过期"}, status_code=401)
        run_id = int(request.path_params["run_id"])
        raw_tail = request.query_params.get("tail", str(DEFAULT_LOG_TAIL_LINES)).strip()
        try:
            tail_limit = max(50, min(MAX_LOG_TAIL_LINES, int(raw_tail)))
        except ValueError:
            tail_limit = DEFAULT_LOG_TAIL_LINES

        with database.session() as conn:
            row = conn.execute("SELECT status, log_file FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "运行记录不存在"}, status_code=404)

        q = manager.subscribe_run(run_id)

        async def event_gen():
            try:
                lp = Path(row["log_file"]) if row["log_file"] else None
                tail_lines, truncated = tail_log_lines(lp, max_lines=tail_limit)
                yield f"data: {json.dumps({'type': 'log_snapshot', 'lines': tail_lines, 'truncated': truncated, 'tail_limit': tail_limit}, ensure_ascii=False)}\n\n"

                if row["status"] not in ("queued", "running"):
                    yield f"data: {json.dumps({'type': 'done', 'status': row['status']}, ensure_ascii=False)}\n\n"
                    return

                if snap := manager.get_live_snapshot(run_id):
                    yield f"data: {json.dumps({'type': 'stats', 'downloaded_count': snap['downloaded_count'], 'skipped_count': snap['skipped_count'], 'postprocess_ok': snap['postprocess_ok'], 'postprocess_warn': snap['postprocess_warn'], 'duration_sec': snap['duration_sec']}, ensure_ascii=False)}\n\n"

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                        if ev.get("type") == "done":
                            break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        with database.session() as c2:
                            cur = c2.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
                            if cur and cur["status"] not in ("queued", "running"):
                                yield f"data: {json.dumps({'type': 'done', 'status': cur['status']}, ensure_ascii=False)}\n\n"
                                break
            finally:
                manager.unsubscribe_run(run_id, q)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def api_runs_cancel(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        run_id = int(request.path_params["run_id"])
        ok = await manager.cancel_run(run_id)
        return JSONResponse({"ok": ok})

    async def api_runs_retry(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        run_id = int(request.path_params["run_id"])
        with database.session() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "运行记录不存在"}, status_code=404)
        if row["task_id"] is not None:
            try:
                new_run_id, already = manager.enqueue_task(int(row["task_id"]), trigger_type="retry", simulate=bool(row["simulate"]))
            except ValueError:
                return JSONResponse({"error": "该运行所属的任务已被删除，无法重试"}, status_code=404)
            return JSONResponse({"run_id": new_run_id, "already_active": already})
        raw_urls = json.loads(row["urls_json"] or "[]")
        real_urls = [str(u).strip() for u in raw_urls if str(u).strip() and not str(u).strip().startswith("file:")]
        recovered_input_file = ""
        for u in raw_urls:
            su = str(u).strip()
            if su.startswith("file:"):
                recovered_input_file = su[5:].strip()
                break
        raw_opts = (
            row["adhoc_opts_json"]
            if "adhoc_opts_json" in row.keys() and row["adhoc_opts_json"]
            else database.get_setting(f"adhoc_opts:{run_id}")
        )
        opts: dict[str, Any] = {}
        if raw_opts:
            try:
                parsed_opts = json.loads(raw_opts)
                if isinstance(parsed_opts, dict):
                    opts = parsed_opts
            except json.JSONDecodeError:
                opts = {}
        input_file_val = str(opts.get("input_file") or recovered_input_file).strip()
        try:
            new_run_id = manager.enqueue_adhoc(
                urls=real_urls,
                input_file=input_file_val,
                proxy_mode=str(opts.get("proxy_mode", "inherit")),
                proxy_url=str(opts.get("proxy_url", "")),
                subdir=str(opts.get("subdir", "")),
                skip_mode=str(opts.get("skip_mode", "")),
                filename_format=str(opts.get("filename_format", "")),
                extra_args=str(opts.get("extra_args", "")),
                use_archive=bool(opts.get("use_archive", False)),
                archive_backfill=bool(opts.get("archive_backfill", False)),
                archive_name=str(opts.get("archive_name", "")),
                archive_dedup_profiles=parse_dedup_profile_ids(opts.get("archive_dedup_profiles")),
                site_profiles=parse_site_profiles_map(opts.get("site_profiles")),
                postprocess_mode=str(opts.get("postprocess_mode", "inherit")),
                postprocess_date_field=str(opts.get("postprocess_date_field", "")),
                postprocess_command=str(opts.get("postprocess_command", "")),
                simulate=bool(row["simulate"]),
                name=f"重试 #{run_id}",
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"run_id": new_run_id, "already_active": False})

    async def api_config_overview(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        ensure_site_profiles_migrated(database)
        settings = get_app_settings(database)
        conf = load_global_config(database)
        sites = summarize_sites(
            conf,
            settings["postprocess_default_sites"],
            settings.get("postprocess_site_configs"),
        )
        with database.session() as conn:
            snaps = conn.execute(
                "SELECT id, created_at, note FROM config_snapshots ORDER BY id DESC LIMIT 15"
            ).fetchall()
        downloader = conf.get("downloader", {}) if isinstance(conf.get("downloader"), dict) else {}
        extractor = conf.get("extractor", {}) if isinstance(conf.get("extractor"), dict) else {}
        raw_skip = extractor.get("skip")
        if raw_skip is True:
            default_skip = "true"
        elif raw_skip is False:
            default_skip = "false"
        elif raw_skip is None:
            default_skip = ""
        else:
            default_skip = str(raw_skip).strip()
        return JSONResponse(
            {
                "settings": settings,
                "downloader": {
                    "retries": downloader.get("retries", 4),
                    "timeout": downloader.get("timeout", 30.0),
                    "mtime": downloader.get("mtime", False),
                },
                "default_skip": default_skip,
                "default_filename": extractor.get("filename", ""),
                "sites": sites,
                "snapshots": [dict(s) for s in snaps],
            }
        )

    async def api_config_settings(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        global_proxy = str(body.get("global_proxy", "")).strip()
        try:
            max_concurrency = max(1, min(8, int(body.get("max_concurrency", 1))))
            log_retention_days = max(1, min(365, int(body.get("log_retention_days", 30))))
            retries_val = max(0, min(20, int(body["retries"]))) if "retries" in body else None
            timeout_val = max(5.0, min(300.0, float(body["timeout"]))) if "timeout" in body else None
        except (TypeError, ValueError):
            return JSONResponse({"error": "数值参数格式无效"}, status_code=400)
        pp_sites = body.get("postprocess_default_sites", ["twitter"])
        if not isinstance(pp_sites, list):
            pp_sites = ["twitter"]
        pp_sites = [str(s).strip() for s in pp_sites if str(s).strip()]

        database.set_setting("global_proxy", global_proxy)
        database.set_setting("max_concurrency", str(max_concurrency))
        database.set_setting("log_retention_days", str(log_retention_days))
        manager.reconfigure_concurrency(max_concurrency)

        site_cfgs = get_postprocess_site_configs(database, pp_sites)
        pp_set = set(pp_sites)
        for s_key in list(site_cfgs.keys()):
            site_cfgs[s_key]["enabled"] = s_key in pp_set
        for s_key in pp_sites:
            if s_key not in site_cfgs:
                site_cfgs[s_key] = {
                    "enabled": True,
                    "mode": "builtin",
                    "date_template": DEFAULT_DATE_TEMPLATE,
                    "extra_args": "",
                    "custom_command": "",
                }
        save_postprocess_site_configs(database, site_cfgs)

        conf = load_global_config(database)
        extractor = conf.setdefault("extractor", {})
        if "default_skip" in body:
            raw_skip = str(body.get("default_skip", "")).strip()
            if raw_skip:
                low = raw_skip.lower()
                if low == "true":
                    extractor["skip"] = True
                elif low == "false":
                    extractor["skip"] = False
                else:
                    extractor["skip"] = raw_skip
            else:
                extractor.pop("skip", None)
        if "default_filename" in body:
            raw_fn = str(body.get("default_filename", "")).strip()
            if raw_fn:
                extractor["filename"] = raw_fn
            else:
                extractor.pop("filename", None)
        downloader = conf.setdefault("downloader", {})
        if retries_val is not None:
            downloader["retries"] = retries_val
        if timeout_val is not None:
            downloader["timeout"] = timeout_val
        save_global_config(database, conf, note="更新全局下载与后处理设置")
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True})

    async def api_config_proxy_test(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        proxy_url = str(body.get("proxy_url", "")).strip()
        raw_test_url = str(body.get("test_url", "https://api.github.com/zen")).strip() or "https://api.github.com/zen"
        try:
            test_url = await asyncio.to_thread(validate_outbound_url, raw_test_url, allow_dns_failure=bool(proxy_url))
        except ValueError as exc:
            return JSONResponse({"ok": False, "detail": str(exc)}, status_code=400)
        handlers = []
        if proxy_url:
            handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        opener = urllib.request.build_opener(*handlers)
        try:
            def _do():
                req = urllib.request.Request(test_url, headers={"User-Agent": "gallery-dl-manager/1.0"})
                with opener.open(req, timeout=10) as resp:
                    return resp.status, resp.read(120).decode("utf-8", errors="replace")

            status_code, preview = await asyncio.to_thread(_do)
            return JSONResponse({"ok": 200 <= status_code < 400, "status": status_code, "detail": preview})
        except Exception as exc:
            return JSONResponse({"ok": False, "detail": redact_text(str(exc), [proxy_url])})

    def _build_site_profile_detail(prof: dict[str, Any] | None, site_key: str) -> dict[str, Any]:
        clean_site = site_key.strip().lower()
        schema = get_site_schema(clean_site)
        siblings = [
            {
                "id": p["id"],
                "name": p["name"],
                "is_default": p["is_default"],
                "has_credentials": p["has_credentials"],
            }
            for p in list_site_profiles(database, site=clean_site)
        ]
        if prof is None:
            settings = get_app_settings(database)
            pp_map = settings.get("postprocess_site_configs", {})
            pp_cfg = pp_map.get(
                clean_site,
                {
                    "enabled": clean_site in settings["postprocess_default_sites"],
                    "mode": "builtin",
                    "date_template": DEFAULT_DATE_TEMPLATE,
                    "extra_args": "",
                    "custom_command": "",
                },
            )
            pp_preview = (
                describe_postprocess_preview(
                    mode=pp_cfg["mode"],
                    date_template=pp_cfg["date_template"],
                    extra_args=pp_cfg["extra_args"],
                    custom_command=pp_cfg["custom_command"],
                )
                if pp_cfg.get("enabled")
                else describe_postprocess_preview(mode="disabled")
            )
            return {
                "id": None,
                "site": clean_site,
                "name": "默认档案",
                "is_default": True,
                "configured": False,
                "username": "",
                "has_password": False,
                "has_api_key": False,
                "has_refresh_token": False,
                "user_id": "",
                "browser": "",
                "user_agent": "",
                "filename": "",
                "skip": "",
                "archive_name": "",
                "effective_archive_name": "archive.sqlite3",
                "account_id": "",
                "account_handle": "",
                "notes": "",
                "cookie_keys": [],
                "site_options": {},
                "extra_config": {},
                "postprocess_enabled": bool(pp_cfg.get("enabled")),
                "postprocess_config": pp_cfg,
                "postprocess_preview": pp_preview,
                "icon_config": get_site_icon_configs(database).get(clean_site),
                "schema": schema,
                "sibling_profiles": siblings,
            }

        return {
            "id": prof["id"],
            "site": prof["site"],
            "name": prof["name"],
            "is_default": prof["is_default"],
            "configured": True,
            "username": prof["username"],
            "has_password": prof["has_password"],
            "has_api_key": prof["has_api_key"],
            "has_refresh_token": prof["has_refresh_token"],
            "user_id": prof["user_id"],
            "browser": prof["browser"],
            "user_agent": prof["user_agent"],
            "filename": prof["filename"],
            "skip": prof["skip"],
            "archive_name": prof["archive_name"],
            "effective_archive_name": prof["effective_archive_name"],
            "account_id": prof["account_id"],
            "account_handle": prof["account_handle"],
            "notes": prof["notes"],
            "cookie_keys": prof["cookie_keys"],
            "site_options": prof["site_options"],
            "extra_config": prof["extra_config"],
            "postprocess_enabled": prof["postprocess_enabled"],
            "postprocess_config": prof["postprocess_config"],
            "postprocess_preview": prof["postprocess_preview"],
            "icon_config": prof["icon_config"],
            "schema": prof["schema"],
            "sibling_profiles": siblings,
        }

    def _merge_profile_payload(
        site: str,
        base_cfg: dict[str, Any],
        cur_pp: dict[str, Any],
        cur_ic: Any,
        body: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], Any, str]:
        site_cfg = copy.deepcopy(base_cfg)
        schema = get_site_schema(site)

        for body_key, conf_key in (
            ("username", "username"),
            ("user_id", "user-id"),
            ("browser", "browser"),
            ("user_agent", "user-agent"),
            ("filename", "filename"),
            ("skip", "skip"),
        ):
            if body_key in body:
                val = str(body[body_key]).strip()
                if val:
                    site_cfg[conf_key] = val
                else:
                    site_cfg.pop(conf_key, None)

        for body_key, clear_key, conf_key in (
            ("password", "clear_password", "password"),
            ("api_key", "clear_api_key", "api-key"),
            ("refresh_token", "clear_refresh_token", "refresh-token"),
        ):
            if str(body.get(body_key, "")).strip():
                site_cfg[conf_key] = str(body[body_key]).strip()
            elif body.get(clear_key):
                site_cfg.pop(conf_key, None)

        cookies_raw = str(body.get("cookies_input", "")).strip()
        if body.get("clear_cookies"):
            site_cfg.pop("cookies", None)
        elif cookies_raw:
            parsed_cookies = parse_cookies_input(cookies_raw)
            site_cfg["cookies"] = parsed_cookies

        if "site_options" in body:
            raw_opts = body.get("site_options")
            if raw_opts is None:
                raw_opts = {}
            if not isinstance(raw_opts, dict):
                raise ValueError("site_options 必须是 JSON 对象")
            opt_meta = {o["key"]: o for o in schema["site_options"]}
            for ok_key, meta in opt_meta.items():
                if ok_key not in raw_opts:
                    continue
                val = raw_opts[ok_key]
                if val is None or (isinstance(val, str) and not val.strip()):
                    site_cfg.pop(ok_key, None)
                elif meta["type"] == "bool":
                    if isinstance(val, bool):
                        site_cfg[ok_key] = val
                    else:
                        sv = str(val).strip().lower()
                        if sv in ("true", "1", "yes"):
                            site_cfg[ok_key] = True
                        elif sv in ("false", "0", "no"):
                            site_cfg[ok_key] = False
                        else:
                            site_cfg.pop(ok_key, None)
                else:
                    site_cfg[ok_key] = val.strip() if isinstance(val, str) else val

        if "extra_config" in body:
            raw_extra = body.get("extra_config")
            if isinstance(raw_extra, str):
                stripped = raw_extra.strip()
                parsed_extra = json.loads(stripped) if stripped else {}
            elif raw_extra is None:
                parsed_extra = {}
            else:
                parsed_extra = raw_extra
            if not isinstance(parsed_extra, dict):
                raise ValueError("额外 Extractor JSON 参数必须是 JSON 对象")
            reserved = set(schema["known_keys"]) | {"cookies"}
            for k in list(site_cfg.keys()):
                if k not in reserved:
                    site_cfg.pop(k, None)
            for k, v in parsed_extra.items():
                sk = str(k).strip()
                if sk and sk not in reserved:
                    site_cfg[sk] = v

        next_pp = copy.deepcopy(cur_pp)
        if "postprocess_enabled" in body or "postprocess_type" in body:
            pp_enabled = bool(body.get("postprocess_enabled", False))
            pp_type = str(body.get("postprocess_type", "builtin"))
            if pp_type not in ("builtin", "custom"):
                pp_type = "builtin"
            pp_date = str(body.get("postprocess_date_field", DEFAULT_DATE_TEMPLATE)).strip() or DEFAULT_DATE_TEMPLATE
            pp_extra = str(body.get("postprocess_extra_args", "")).strip()
            pp_cmd = str(body.get("postprocess_command", "")).strip()
            if pp_enabled:
                build_postprocessor_spec(mode=pp_type, date_template=pp_date, extra_args=pp_extra, custom_command=pp_cmd)
            next_pp = {
                "enabled": pp_enabled,
                "mode": pp_type,
                "date_template": pp_date,
                "extra_args": pp_extra,
                "custom_command": pp_cmd,
            }

        next_ic = cur_ic
        if "icon_config" in body:
            raw_ic = body.get("icon_config")
            if raw_ic is None:
                next_ic = None
            else:
                if not isinstance(raw_ic, dict):
                    raise ValueError("icon_config 格式无效")
                ic_prov = str(raw_ic.get("provider", "auto") or "auto").strip().lower()
                ic_var = str(raw_ic.get("variant", "auto") or "auto").strip().lower()
                ic_slug = str(raw_ic.get("slug", "") or "").strip().lower()
                if ic_prov not in VALID_ICON_PROVIDERS:
                    raise ValueError(f"不支持的图标提供商: {ic_prov}")
                if ic_var not in VALID_ICON_VARIANTS:
                    raise ValueError(f"不支持的图标色调版本: {ic_var}")
                if ic_prov == "auto" and not ic_slug and ic_var in ("auto", "normal"):
                    next_ic = None
                elif ic_prov == "upload":
                    prev_file = cur_ic.get("file", "") if isinstance(cur_ic, dict) else ""
                    file_val = str(raw_ic.get("file") or prev_file or "").strip()
                    if not file_val:
                        raise ValueError("缺少已上传图标文件，请先上传图标")
                    next_ic = {"provider": "upload", "slug": "", "variant": "normal", "file": file_val}
                else:
                    next_ic = {"provider": ic_prov, "slug": ic_slug, "variant": ic_var, "file": ""}

        next_archive = validate_archive_name(str(body.get("archive_name", ""))) if "archive_name" in body else None
        return site_cfg, next_pp, next_ic, ("" if next_archive is None else next_archive)

    async def api_site_schemas_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        return JSONResponse({"schemas": list_site_schemas()})

    async def api_site_profiles_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site_filter = str(request.query_params.get("site", "")).strip().lower() or None
        settings = get_app_settings(database)
        conf = load_global_config(database)
        items = insights.compute_profiles_overview(database, conf, settings)
        if site_filter:
            items = [i for i in items if i["site"] == site_filter]
        return JSONResponse({"profiles": items})

    async def api_site_profiles_create(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        site = str(body.get("site", "")).strip().lower()
        if not site:
            return JSONResponse({"error": "请选择站点标识"}, status_code=400)
        name = str(body.get("name", "")).strip()
        is_default = body.get("is_default")
        notes = str(body.get("notes", "")).strip()
        try:
            site_cfg, next_pp, next_ic, archive_name = _merge_profile_payload(
                site,
                {},
                {"enabled": site == "twitter", "mode": "builtin", "date_template": DEFAULT_DATE_TEMPLATE, "extra_args": "", "custom_command": ""},
                None,
                body,
            )
            created = create_site_profile(
                database,
                site=site,
                name=name,
                is_default=None if is_default is None else bool(is_default),
                config=site_cfg,
                postprocess_config=next_pp,
                icon_config=next_ic,
                archive_name=archive_name,
                account_id=str(body.get("account_id", "")),
                account_handle=str(body.get("account_handle", "")),
                notes=notes,
            )
        except (ValueError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"profile": _build_site_profile_detail(created, site)}, status_code=201)

    async def api_site_profile_get(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        profile_id = int(request.path_params["profile_id"])
        prof = get_site_profile(database, profile_id)
        if prof is None:
            return JSONResponse({"error": "站点档案不存在"}, status_code=404)
        return JSONResponse(_build_site_profile_detail(prof, prof["site"]))

    async def api_site_profile_put(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        profile_id = int(request.path_params["profile_id"])
        prof = get_site_profile(database, profile_id)
        if prof is None:
            return JSONResponse({"error": "站点档案不存在"}, status_code=404)
        body = await _read_json_object(request)
        try:
            site_cfg, next_pp, next_ic, archive_name = _merge_profile_payload(
                prof["site"],
                prof["config"],
                prof["postprocess_config"],
                prof["icon_config"],
                body,
            )
            updated = update_site_profile(
                database,
                profile_id,
                name=str(body["name"]).strip() if "name" in body else None,
                is_default=bool(body["is_default"]) if "is_default" in body else None,
                config=site_cfg,
                postprocess_config=next_pp,
                icon_config=next_ic if "icon_config" in body else ...,
                archive_name=archive_name if "archive_name" in body else None,
                account_id=str(body["account_id"]) if "account_id" in body else None,
                account_handle=str(body["account_handle"]) if "account_handle" in body else None,
                notes=str(body["notes"]) if "notes" in body else None,
            )
        except (ValueError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        assert updated is not None
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True, "cookie_count": updated["cookie_count"], "profile": _build_site_profile_detail(updated, updated["site"])})

    async def api_site_profile_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        profile_id = int(request.path_params["profile_id"])
        if not delete_site_profile(database, profile_id):
            return JSONResponse({"error": "站点档案不存在"}, status_code=404)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True})

    async def api_config_site_get(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site = request.path_params["site"].strip().lower()
        prof = get_default_site_profile(database, site)
        return JSONResponse(_build_site_profile_detail(prof, site))

    async def api_config_site_put(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site = request.path_params["site"].strip().lower()
        if not site:
            return JSONResponse({"error": "站点名不能为空"}, status_code=400)
        body = await _read_json_object(request)
        prof = get_default_site_profile(database, site)
        try:
            if prof is None:
                settings = get_app_settings(database)
                default_pp = {
                    "enabled": site in settings["postprocess_default_sites"],
                    "mode": "builtin",
                    "date_template": DEFAULT_DATE_TEMPLATE,
                    "extra_args": "",
                    "custom_command": "",
                }
                site_cfg, next_pp, next_ic, archive_name = _merge_profile_payload(site, {}, default_pp, get_site_icon_configs(database).get(site), body)
                saved = create_site_profile(
                    database,
                    site=site,
                    name=str(body.get("name", "")).strip() or "默认档案",
                    is_default=True,
                    config=site_cfg,
                    postprocess_config=next_pp,
                    icon_config=next_ic,
                    archive_name=archive_name,
                    notes=str(body.get("notes", "")).strip(),
                )
            else:
                site_cfg, next_pp, next_ic, archive_name = _merge_profile_payload(
                    site,
                    prof["config"],
                    prof["postprocess_config"],
                    prof["icon_config"],
                    body,
                )
                saved = update_site_profile(
                    database,
                    prof["id"],
                    name=str(body["name"]).strip() if "name" in body else None,
                    is_default=True,
                    config=site_cfg,
                    postprocess_config=next_pp,
                    icon_config=next_ic if "icon_config" in body else ...,
                    archive_name=archive_name if "archive_name" in body else None,
                    notes=str(body["notes"]) if "notes" in body else None,
                )
                assert saved is not None
        except (ValueError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True, "cookie_count": saved["cookie_count"], "profile": _build_site_profile_detail(saved, site)})

    async def api_config_postprocess_preview(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        mode = str(body.get("mode", "builtin"))
        return JSONResponse(
            describe_postprocess_preview(
                mode=mode,
                date_template=str(body.get("date_template", "")),
                extra_args=str(body.get("extra_args", "")),
                custom_command=str(body.get("custom_command", "")),
            )
        )

    async def api_config_site_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site = request.path_params["site"].strip().lower()
        profiles = list_site_profiles(database, site=site)
        changed = False
        for p in profiles:
            if delete_site_profile(database, p["id"]):
                changed = True
        conf = load_global_config(database)
        extractor = conf.get("extractor", {})
        if isinstance(extractor, dict) and site in extractor:
            extractor.pop(site)
            save_global_config(database, conf, note=f"删除站点 {site} 配置")
            changed = True
        settings = get_app_settings(database)
        site_cfgs = get_postprocess_site_configs(database, settings["postprocess_default_sites"])
        if site in site_cfgs:
            site_cfgs.pop(site, None)
            save_postprocess_site_configs(database, site_cfgs)
            changed = True
        icon_cfgs = get_site_icon_configs(database)
        if site in icon_cfgs:
            old_ic = icon_cfgs.pop(site, None)
            if isinstance(old_ic, dict) and old_ic.get("file"):
                delete_site_icon_file(old_ic["file"])
            save_site_icon_configs(database, icon_cfgs)
            changed = True
        if changed:
            manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True})

    _ICON_MIME_MAP = {
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".webp": "image/webp",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".ico": "image/x-icon",
    }

    def _validate_icon_bytes(ext: str, raw: bytes) -> str | None:
        if not raw or len(raw) > 512 * 1024:
            return "图标文件大小必须在 1 字节至 512 KB 之间"
        if ext == ".svg":
            text = raw.decode("utf-8", errors="ignore").lower()
            if "<svg" not in text:
                return "SVG 文件缺少 <svg 根节点"
            return None
        if ext == ".png" and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "PNG 文件头校验失败"
        if ext in (".jpg", ".jpeg") and not raw.startswith(b"\xff\xd8\xff"):
            return "JPEG 文件头校验失败"
        if ext == ".webp" and not (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
            return "WebP 文件头校验失败"
        if ext == ".ico" and not (raw.startswith(b"\x00\x00\x01\x00") or raw.startswith(b"\x00\x00\x02\x00") or raw.startswith(b"\x89PNG")):
            return "ICO 文件头校验失败"
        return None

    async def _upload_icon_for_profile(request: Request, *, site: str, profile_id: int | None = None) -> Response:
        ct = request.headers.get("content-type", "")
        if "multipart/form-data" not in ct:
            return JSONResponse({"error": "请通过 multipart/form-data 上传图标文件"}, status_code=400)
        form = await request.form()
        upload = form.get("file")
        if upload is None:
            return JSONResponse({"error": "缺少上传文件字段 file"}, status_code=400)
        try:
            orig_name = str(getattr(upload, "filename", "") or "")
            ext = Path(orig_name).suffix.lower()
            if ext not in _ICON_MIME_MAP:
                return JSONResponse({"error": "仅支持 .svg、.png、.webp、.jpg、.jpeg、.ico 格式"}, status_code=400)
            _content_length_guard(request, 512 * 1024, "图标文件")
            raw = await upload.read()
        finally:
            await upload.close()
        err_msg = _validate_icon_bytes(ext, raw)
        if err_msg:
            return JSONResponse({"error": err_msg}, status_code=400)

        safe_site = re.sub(r"[^a-z0-9_-]", "_", site.lower())[:40] or "site"
        digest = hashlib.sha256(raw).hexdigest()[:10]
        fname = f"{safe_site}-{digest}{ext}"
        icons_dir = get_site_icons_dir()
        (icons_dir / fname).write_bytes(raw)
        new_cfg = {"provider": "upload", "slug": "", "variant": "normal", "file": fname}

        if profile_id is not None:
            updated = update_site_profile(database, profile_id, icon_config=new_cfg)
            if updated is None:
                return JSONResponse({"error": "站点档案不存在"}, status_code=404)
            manager.emit_global({"type": "config_changed"})
            return JSONResponse({"ok": True, "icon_config": updated["icon_config"], "url": f"/api/site-icons/file/{fname}"})

        def_prof = get_default_site_profile(database, site)
        if def_prof is not None:
            updated = update_site_profile(database, def_prof["id"], icon_config=new_cfg)
            assert updated is not None
            manager.emit_global({"type": "config_changed"})
            return JSONResponse({"ok": True, "icon_config": updated["icon_config"], "url": f"/api/site-icons/file/{fname}"})

        icon_cfgs = get_site_icon_configs(database)
        prev = icon_cfgs.get(site)
        if isinstance(prev, dict) and prev.get("file") and prev["file"] != fname:
            delete_site_icon_file(prev["file"])
        icon_cfgs[site] = new_cfg
        save_site_icon_configs(database, icon_cfgs)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True, "icon_config": new_cfg, "url": f"/api/site-icons/file/{fname}"})

    async def api_site_profile_icon_upload(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        profile_id = int(request.path_params["profile_id"])
        prof = get_site_profile(database, profile_id)
        if prof is None:
            return JSONResponse({"error": "站点档案不存在"}, status_code=404)
        return await _upload_icon_for_profile(request, site=prof["site"], profile_id=profile_id)

    async def api_site_profile_icon_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        profile_id = int(request.path_params["profile_id"])
        updated = update_site_profile(database, profile_id, icon_config=None)
        if updated is None:
            return JSONResponse({"error": "站点档案不存在"}, status_code=404)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True})

    async def api_config_site_icon_upload(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site = request.path_params["site"].strip().lower()
        if not site:
            return JSONResponse({"error": "站点名不能为空"}, status_code=400)
        return await _upload_icon_for_profile(request, site=site)

    async def api_config_site_icon_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        site = request.path_params["site"].strip().lower()
        def_prof = get_default_site_profile(database, site)
        if def_prof is not None:
            update_site_profile(database, def_prof["id"], icon_config=None)
            manager.emit_global({"type": "config_changed"})
            return JSONResponse({"ok": True})
        icon_cfgs = get_site_icon_configs(database)
        prev = icon_cfgs.pop(site, None)
        if prev is not None:
            if isinstance(prev, dict) and prev.get("file"):
                delete_site_icon_file(prev["file"])
            save_site_icon_configs(database, icon_cfgs)
            manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True})

    async def api_site_icon_file(request: Request) -> Response:
        if not _is_authenticated(request):
            return JSONResponse({"error": "未登录或会话已过期"}, status_code=401)
        fname = str(request.path_params.get("filename", "")).strip()
        if not fname or "/" in fname or "\\" in fname or ".." in fname or not re.fullmatch(r"[A-Za-z0-9._-]+", fname):
            return JSONResponse({"error": "非法图标文件名"}, status_code=400)
        icons_dir = get_site_icons_dir().resolve()
        target = (icons_dir / fname).resolve()
        if target.parent != icons_dir or not target.is_file():
            return JSONResponse({"error": "图标文件不存在"}, status_code=404)
        ext = target.suffix.lower()
        media_type = _ICON_MIME_MAP.get(ext, "application/octet-stream")
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if ext == ".svg":
            headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        return Response(content=target.read_bytes(), media_type=media_type, headers=headers)

    async def api_config_effective(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        try:
            res = insights.compute_effective_config(database, body if isinstance(body, dict) else {})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(res)

    async def api_sites_health(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        def compute_health() -> list[dict[str, Any]]:
            settings = get_app_settings(database)
            conf = load_global_config(database)
            return insights.compute_sites_health(database, conf, settings)

        return JSONResponse({"sites": await asyncio.to_thread(compute_health)})

    async def api_extractors_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        return JSONResponse({"extractors": insights.list_available_extractors()})

    async def api_events_stream(request: Request) -> Response:
        if not _is_authenticated(request):
            return JSONResponse({"error": "未登录或会话已过期"}, status_code=401)
        q = manager.subscribe_global()

        async def event_gen():
            try:
                settings = get_app_settings(database)
                with database.session() as conn:
                    running = conn.execute("SELECT COUNT(*) FROM runs WHERE status = 'running'").fetchone()[0]
                    queued = conn.execute("SELECT COUNT(*) FROM runs WHERE status = 'queued'").fetchone()[0]
                unread = alerts.list_alerts(database, limit=50)["unread_count"]
                hello = {
                    "type": "hello",
                    "scheduler_paused": settings["scheduler_paused"],
                    "running_count": int(running),
                    "queued_count": int(queued),
                    "unread_alerts_count": int(unread),
                }
                yield f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                manager.unsubscribe_global(q)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def api_probe_metadata(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        raw_url = str(body.get("url", "")).strip()
        proxy_mode = str(body.get("proxy_mode", "inherit")).strip() or "inherit"
        proxy_url = str(body.get("proxy_url", "")).strip()
        profile_id_raw = body.get("profile_id")
        probe_profiles: dict[str, dict[str, Any]] | None = None
        if profile_id_raw is not None and str(profile_id_raw).strip().isdigit():
            prof = get_site_profile(database, int(str(profile_id_raw).strip()))
            if prof is not None:
                probe_profiles = {prof["site"]: prof}

        settings = get_app_settings(database)
        eff_proxy = (
            ""
            if proxy_mode == "direct"
            else (proxy_url if proxy_mode == "custom" else settings["global_proxy"])
        )
        try:
            url = await asyncio.to_thread(validate_outbound_url, raw_url, allow_dns_failure=bool(eff_proxy))
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

        base_conf = load_global_config(database)
        runtime_conf = synthesize_runtime_config(
            base_conf,
            global_proxy=settings["global_proxy"],
            proxy_mode=proxy_mode,
            proxy_url=proxy_url,
            postprocess_mode="disabled",
            site_profiles=probe_profiles,
        )
        secret_values = extract_secret_values(runtime_conf, extra_secrets=[proxy_url, settings["global_proxy"]])
        tmp_conf_path = get_data_dir() / f".probe-conf-{uuid.uuid4().hex[:12]}.json"
        write_private_text(tmp_conf_path, json.dumps(runtime_conf, ensure_ascii=False, indent=2))

        try:
            proc = await asyncio.create_subprocess_exec(
                "gallery-dl",
                "-c",
                str(tmp_conf_path),
                "-K",
                "--range",
                "1",
                "--",
                url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                raw_out, _ = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return JSONResponse({"ok": False, "error": "探测超时（20s），请检查网络或代理设置"})
            text = redact_text(raw_out.decode("utf-8", errors="replace"), secret_values)
            keys = insights.parse_gallery_dl_k_output(text)
            if proc.returncode != 0 and not keys:
                err_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                msg = err_lines[-1] if err_lines else f"gallery-dl 退出码 {proc.returncode}"
                return JSONResponse({"ok": False, "error": msg, "raw_preview": text[:2000]})
            return JSONResponse({"ok": True, "keys": keys, "raw_preview": text[:4000]})
        except FileNotFoundError:
            return JSONResponse({"ok": False, "error": "当前运行环境未安装 gallery-dl 可执行文件"})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": redact_text(str(exc), secret_values)})
        finally:
            tmp_conf_path.unlink(missing_ok=True)

    async def api_config_raw_get(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        conf = load_global_config(database)
        if request.query_params.get("reveal") not in ("1", "true"):
            # Secrets stay write-only unless explicitly requested; PUT puts the placeholders back.
            conf = mask_config_secrets(conf)
        return JSONResponse({"config_json": json.dumps(conf, ensure_ascii=False, indent=2)})

    async def api_config_raw_put(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        raw_text = str(body.get("config_json", ""))
        note = str(body.get("note", "手动编辑 JSON 配置")).strip() or "手动编辑 JSON 配置"
        try:
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("根配置必须是 JSON 对象")
        except Exception as exc:
            return JSONResponse({"error": f"JSON 格式错误: {exc}"}, status_code=400)
        try:
            parsed = restore_masked_secrets(parsed, load_global_config(database))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        snap_id = save_global_config(database, parsed, note=note)
        sync_all_legacy_sites_to_profiles(database)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True, "snapshot_id": snap_id})

    async def api_config_snapshot_restore(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        snap_id = int(request.path_params["snap_id"])
        with database.session() as conn:
            row = conn.execute("SELECT config_json, note FROM config_snapshots WHERE id = ?", (snap_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "配置快照不存在"}, status_code=404)
        parsed = json.loads(row["config_json"])
        new_id = save_global_config(database, parsed, note=f"回滚至快照 #{snap_id}")
        sync_all_legacy_sites_to_profiles(database)
        manager.emit_global({"type": "config_changed"})
        return JSONResponse({"ok": True, "snapshot_id": new_id})

    async def api_inputs_list(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        return JSONResponse({"files": list_input_files(), "inputs_dir": "/data/inputs"})

    async def api_inputs_upload(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        ct = request.headers.get("content-type", "")
        try:
            if "multipart/form-data" in ct:
                form = await request.form()
                upload = form.get("file")
                if upload is None:
                    raise ValueError("缺少上传文件")
                filename = str(form.get("filename") or getattr(upload, "filename", "list.txt"))
                _content_length_guard(request, 2 * 1024 * 1024, "列表文件")
                raw_bytes = await upload.read()
                if len(raw_bytes) > 2 * 1024 * 1024:
                    raise ValueError("列表文件过大（上限 2 MB）")
                content = raw_bytes.decode("utf-8", errors="replace")
            else:
                body = await _read_json_object(request)
                filename = str(body.get("filename", ""))
                content = str(body.get("content", ""))
            meta = save_input_file(filename, content)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"file": meta}, status_code=201)

    async def api_inputs_delete(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        try:
            ok = delete_input_file(request.path_params["filename"])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not ok:
            return JSONResponse({"error": "文件不存在"}, status_code=404)
        return JSONResponse({"ok": True})

    async def api_notifications_get(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        cfg = notifier.load_notification_config(database)
        with database.session() as conn:
            logs = conn.execute(
                "SELECT * FROM notification_logs ORDER BY id DESC LIMIT 30"
            ).fetchall()
        return JSONResponse({"config": notifier.mask_notification_config(cfg), "logs": [dict(r) for r in logs]})

    async def api_notifications_put(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        try:
            saved = notifier.save_notification_config(database, body)
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"config": notifier.mask_notification_config(saved)})

    async def api_notifications_test(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        body = await _read_json_object(request)
        channel = body.get("channel")
        channel_id = body.get("channel_id")
        stored_cfg = notifier.load_notification_config(database)
        # The UI never sees stored secrets, so fill the blanks in an unsaved config from storage.
        cfg = notifier.merge_stored_secrets(body["config"], stored_cfg) if isinstance(body.get("config"), dict) else stored_cfg
        settings = get_app_settings(database)
        res = await asyncio.to_thread(
            notifier.send_test_notification,
            database,
            cfg,
            channel,
            settings["global_proxy"],
            channel_id=channel_id,
        )
        return JSONResponse(res)

    async def api_archive_twitter_profiles_get(request: Request) -> Response:
        if err := _guard_sync_or_admin(request):
            return err
        ov = await asyncio.to_thread(twitter_likes.get_twitter_sync_overview, database)
        return JSONResponse({"profiles": ov["profiles"], "count": ov["count"]})

    async def api_archive_twitter_ids_get(request: Request) -> Response:
        if err := _guard_sync_or_admin(request):
            return err
        profile_ids: list[int] | None = None
        if "profile_ids" in request.query_params:
            profile_ids = parse_dedup_profile_ids(request.query_params.get("profile_ids", ""))
        elif "profile_id" in request.query_params:
            raw_pid = request.query_params.get("profile_id", "").strip()
            profile_ids = [int(raw_pid)] if raw_pid.isdigit() and int(raw_pid) > 0 else []

        payload = await asyncio.to_thread(
            twitter_likes.get_twitter_ids_payload,
            database,
            None,
            True,
            profile_ids=profile_ids,
        )
        if_none_match = request.headers.get("If-None-Match", "").strip('"')
        if if_none_match and if_none_match == payload["etag"]:
            return Response(status_code=304, headers={"ETag": f'"{payload["etag"]}"', "Cache-Control": "no-cache"})
        return JSONResponse(payload, headers={"ETag": f'"{payload["etag"]}"', "Cache-Control": "no-cache"})

    async def api_archive_twitter_ids_post(request: Request) -> Response:
        if err := _guard_sync_or_admin(request):
            return err
        # Clients batch IDs; allow a larger body than the interactive endpoints.
        body = await _read_json_object(request, max_bytes=8 * 1024 * 1024)
        add_ids = body.get("add") if isinstance(body.get("add"), list) else []
        remove_ids = body.get("remove") if isinstance(body.get("remove"), list) else []
        source = str(body.get("source", "browser")).strip() or "browser"
        raw_pid = body.get("profile_id")
        req_pid = int(raw_pid) if raw_pid is not None and str(raw_pid).strip().isdigit() and int(str(raw_pid).strip()) > 0 else None
        account_id = str(body.get("account_id", "") or "").strip()
        account_handle = str(body.get("account_handle", "") or "").strip()

        need_account_verify = _has_valid_sync_token(request) or bool(account_id or account_handle) or (source == "browser" and req_pid is None)
        if need_account_verify:
            matched = await asyncio.to_thread(
                twitter_likes.match_twitter_profile_by_account,
                database,
                account_id=account_id,
                account_handle=account_handle,
                profile_id=req_pid,
            )
            if matched is None:
                return JSONResponse(
                    {
                        "ok": False,
                        "reason": "account_not_matched",
                        "error": "当前登录的 Twitter 账号未匹配服务器中的任何 Twitter 凭据，已拒绝回传",
                    },
                    status_code=403,
                )
            target_pid = int(matched["id"])
            target_name = matched["name"]
        else:
            if req_pid is not None:
                prof = get_site_profile(database, req_pid)
                if prof is None or prof["site"] != "twitter":
                    return JSONResponse({"error": f"Twitter 配置档案不存在: #{req_pid}"}, status_code=400)
            else:
                prof = get_default_site_profile(database, "twitter")
            target_pid = int(prof["id"]) if prof is not None else 0
            target_name = prof["name"] if prof is not None else ""

        try:
            res = await asyncio.to_thread(
                twitter_likes.update_browser_ids,
                database,
                add_ids,
                remove_ids,
                source,
                profile_id=target_pid,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "profile_id": target_pid, "profile_name": target_name, **res})

    async def api_twitter_sync_status(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        token = twitter_likes.get_or_create_sync_token(database)
        summary = await asyncio.to_thread(twitter_likes.get_twitter_sync_overview, database)
        return JSONResponse({"token": token, **summary})

    async def api_twitter_sync_rotate_token(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        token = twitter_likes.rotate_sync_token(database)
        return JSONResponse({"ok": True, "token": token})

    async def api_twitter_sync_scan_disk(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        req_pid: int | None = None
        subdir = ""
        try:
            body = await _read_json_object(request)
            if isinstance(body, dict):
                raw_pid = body.get("profile_id")
                if raw_pid is not None and str(raw_pid).strip().isdigit() and int(str(raw_pid).strip()) > 0:
                    req_pid = int(str(raw_pid).strip())
                subdir = str(body.get("subdir", "") or "").strip()
        except Exception:
            pass
        try:
            scan_res = await asyncio.to_thread(
                twitter_likes.scan_twitter_disk_dir,
                database,
                profile_id=req_pid,
                subdir=subdir,
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        summary = await asyncio.to_thread(twitter_likes.get_twitter_sync_overview, database)
        return JSONResponse({"ok": True, **scan_res, **summary})

    async def api_twitter_sync_import_like_js(request: Request) -> Response:
        if err := _guard_api(request):
            return err
        ct = request.headers.get("content-type", "")
        req_pid: int | None = None
        upload = None
        try:
            if "multipart/form-data" in ct:
                form = await request.form()
                upload = form.get("file")
                if upload is None:
                    raise ValueError("缺少上传文件")
                raw_pid = str(form.get("profile_id", "") or "").strip()
                if raw_pid.isdigit() and int(raw_pid) > 0:
                    req_pid = int(raw_pid)
                _content_length_guard(request, 16 * 1024 * 1024, "like.js 文件")
                raw_bytes = await upload.read()
                if len(raw_bytes) > 16 * 1024 * 1024:
                    raise ValueError("like.js 文件过大（上限 16 MB）")
                content = raw_bytes.decode("utf-8", errors="replace")
            else:
                body = await _read_json_object(request)
                raw_pid = str(body.get("profile_id", "") or "").strip()
                if raw_pid.isdigit() and int(raw_pid) > 0:
                    req_pid = int(raw_pid)
                content = str(body.get("content", ""))
            imp_res = await asyncio.to_thread(twitter_likes.import_like_js, database, content, profile_id=req_pid)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        finally:
            if upload is not None and hasattr(upload, "close"):
                await upload.close()
        summary = await asyncio.to_thread(twitter_likes.get_twitter_sync_overview, database)
        return JSONResponse({"ok": True, **imp_res, **summary})

    async def api_twitter_sync_userscript(request: Request) -> Response:
        if not _is_authenticated(request):
            return JSONResponse({"error": "未登录或会话已过期"}, status_code=401)
        token = twitter_likes.get_or_create_sync_token(database)
        server_url = str(request.base_url).rstrip("/")
        connect_host = request.url.hostname or ""
        script = twitter_likes.render_userscript(server_url=server_url, token=token, connect_host=connect_host)
        return Response(
            script,
            media_type="application/javascript; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="gallery-dl-x-permanent-likes.user.js"',
                "Cache-Control": "no-store",
            },
        )

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/", page_index, methods=["GET"]),
        Route("/login", page_login, methods=["GET"]),
        Route("/setup", page_setup, methods=["GET"]),
        Route("/api/auth/status", api_auth_status, methods=["GET"]),
        Route("/api/auth/setup", api_auth_setup, methods=["POST"]),
        Route("/api/auth/login", api_auth_login, methods=["POST"]),
        Route("/api/auth/logout", api_auth_logout, methods=["POST"]),
        Route("/api/auth/password", api_auth_password, methods=["POST"]),
        Route("/api/dashboard", api_dashboard, methods=["GET"]),
        Route("/api/alerts", api_alerts_list, methods=["GET"]),
        Route("/api/alerts/read", api_alerts_read, methods=["POST"]),
        Route("/api/alerts/clear", api_alerts_clear, methods=["POST"]),
        Route("/api/scheduler/pause", api_scheduler_pause, methods=["POST"]),
        Route("/api/scheduler/resume", api_scheduler_resume, methods=["POST"]),
        Route("/api/download", api_download, methods=["POST"]),
        Route("/api/tasks", api_tasks_list, methods=["GET"]),
        Route("/api/tasks", api_tasks_create, methods=["POST"]),
        Route("/api/tasks/enable-all", api_tasks_enable_all, methods=["POST"]),
        Route("/api/tasks/batch", api_tasks_batch, methods=["POST"]),
        Route("/api/tasks/dismiss-import-notice", api_tasks_dismiss_notice, methods=["POST"]),
        Route("/api/tasks/{task_id:int}", api_tasks_detail, methods=["GET"]),
        Route("/api/tasks/{task_id:int}", api_tasks_update, methods=["PUT"]),
        Route("/api/tasks/{task_id:int}", api_tasks_delete, methods=["DELETE"]),
        Route("/api/tasks/{task_id:int}/run", api_tasks_run, methods=["POST"]),
        Route("/api/tasks/{task_id:int}/toggle", api_tasks_toggle, methods=["POST"]),
        Route("/api/cron/preview", api_cron_preview, methods=["POST"]),
        Route("/api/runs", api_runs_list, methods=["GET"]),
        Route("/api/runs/{run_id:int}", api_runs_detail, methods=["GET"]),
        Route("/api/runs/{run_id:int}/log", api_runs_log, methods=["GET"]),
        Route("/api/runs/{run_id:int}/stream", api_runs_stream, methods=["GET"]),
        Route("/api/runs/{run_id:int}/cancel", api_runs_cancel, methods=["POST"]),
        Route("/api/runs/{run_id:int}/retry", api_runs_retry, methods=["POST"]),
        Route("/api/events", api_events_stream, methods=["GET"]),
        Route("/api/probe-metadata", api_probe_metadata, methods=["POST"]),
        Route("/api/config/overview", api_config_overview, methods=["GET"]),
        Route("/api/config/settings", api_config_settings, methods=["PUT"]),
        Route("/api/config/effective", api_config_effective, methods=["POST"]),
        Route("/api/config/proxy-test", api_config_proxy_test, methods=["POST"]),
        Route("/api/config/postprocess-preview", api_config_postprocess_preview, methods=["POST"]),
        Route("/api/sites/health", api_sites_health, methods=["GET"]),
        Route("/api/extractors", api_extractors_list, methods=["GET"]),
        Route("/api/site-schemas", api_site_schemas_list, methods=["GET"]),
        Route("/api/site-profiles", api_site_profiles_list, methods=["GET"]),
        Route("/api/site-profiles", api_site_profiles_create, methods=["POST"]),
        Route("/api/site-profiles/{profile_id:int}", api_site_profile_get, methods=["GET"]),
        Route("/api/site-profiles/{profile_id:int}", api_site_profile_put, methods=["PUT"]),
        Route("/api/site-profiles/{profile_id:int}", api_site_profile_delete, methods=["DELETE"]),
        Route("/api/site-profiles/{profile_id:int}/icon/upload", api_site_profile_icon_upload, methods=["POST"]),
        Route("/api/site-profiles/{profile_id:int}/icon", api_site_profile_icon_delete, methods=["DELETE"]),
        Route("/api/config/site/{site:str}", api_config_site_get, methods=["GET"]),
        Route("/api/config/site/{site:str}", api_config_site_put, methods=["PUT"]),
        Route("/api/config/site/{site:str}", api_config_site_delete, methods=["DELETE"]),
        Route("/api/config/site/{site:str}/icon/upload", api_config_site_icon_upload, methods=["POST"]),
        Route("/api/config/site/{site:str}/icon", api_config_site_icon_delete, methods=["DELETE"]),
        Route("/api/site-icons/file/{filename:str}", api_site_icon_file, methods=["GET"]),
        Route("/api/config/raw", api_config_raw_get, methods=["GET"]),
        Route("/api/config/raw", api_config_raw_put, methods=["PUT"]),
        Route("/api/config/snapshots/{snap_id:int}/restore", api_config_snapshot_restore, methods=["POST"]),
        Route("/api/inputs", api_inputs_list, methods=["GET"]),
        Route("/api/inputs/upload", api_inputs_upload, methods=["POST"]),
        Route("/api/inputs/{filename:str}", api_inputs_delete, methods=["DELETE"]),
        Route("/api/archive/twitter-profiles", api_archive_twitter_profiles_get, methods=["GET"]),
        Route("/api/archive/twitter-ids", api_archive_twitter_ids_get, methods=["GET"]),
        Route("/api/archive/twitter-ids", api_archive_twitter_ids_post, methods=["POST"]),
        Route("/api/twitter-sync/status", api_twitter_sync_status, methods=["GET"]),
        Route("/api/twitter-sync/token/rotate", api_twitter_sync_rotate_token, methods=["POST"]),
        Route("/api/twitter-sync/scan-disk", api_twitter_sync_scan_disk, methods=["POST"]),
        Route("/api/twitter-sync/import-like-js", api_twitter_sync_import_like_js, methods=["POST"]),
        Route("/api/twitter-sync/userscript.user.js", api_twitter_sync_userscript, methods=["GET"]),
        Route("/api/notifications", api_notifications_get, methods=["GET"]),
        Route("/api/notifications", api_notifications_put, methods=["PUT"]),
        Route("/api/notifications/test", api_notifications_test, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]

    async def _bad_request_handler(_request: Request, exc: Exception) -> Response:
        return JSONResponse({"error": str(exc)}, status_code=400)

    async def _server_error_handler(_request: Request, _exc: Exception) -> Response:
        # The exception is re-raised by Starlette afterwards, so uvicorn still logs the traceback.
        return JSONResponse({"error": "服务器内部错误，请查看容器日志"}, status_code=500)

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        exception_handlers={BadRequestError: _bad_request_handler, Exception: _server_error_handler},
    )

    if is_auth_disabled():
        startup_hosts = _allowed_hosts_from_env()
        logging.warning(
            "WEB_AUTH_DISABLED=true: the web UI has no login. Only expose it on a trusted network. %s",
            f"Allowed Host headers: {', '.join(startup_hosts)}" if startup_hosts is not None
            else "Requests whose Host is a public domain are rejected (set ALLOWED_HOSTS to allow one).",
        )

    @app.middleware("http")
    async def check_host(request: Request, call_next):
        # Blocks DNS rebinding: a hostile page that rebinds its own domain to this server
        # still sends that domain in Host.
        host_header = request.headers.get("host", "")
        if not _host_is_allowed(host_header, _allowed_hosts_from_env(), is_auth_disabled()):
            return PlainTextResponse(
                f"Host {host_header!r} is not allowed. Add it to the ALLOWED_HOSTS environment variable.",
                status_code=400,
            )
        return await call_next(request)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        start = time.time()
        response = await call_next(request)
        duration = time.time() - start
        if duration > 1.0:
            logging.warning(
                f"Slow request: {request.method} {request.url.path} took {duration:.2f}s"
            )
        return response

    return app
