"""Insights, inheritance resolution, site health aggregation, and metadata probe parsing."""

from __future__ import annotations

import copy
import functools
import json
import re
import shlex
import urllib.parse
from typing import Any

from app.config_manager import (
    DEFAULT_DATE_TEMPLATE,
    _normalize_site_pp_cfg,
    count_valid_urls,
    describe_postprocess_preview,
    extract_secret_values,
    get_app_settings,
    get_download_dir,
    get_inputs_dir,
    get_site_icon_configs,
    is_sensitive_config_key,
    load_global_config,
    redact_text,
    resolve_archive_path,
    summarize_sites,
    synthesize_runtime_config,
    validate_archive_name,
    validate_input_filename,
)
from app.db import Database, get_data_dir
from app.site_profiles import (
    ensure_site_profiles_migrated,
    list_site_profiles,
    parse_dedup_profile_ids,
    parse_site_profiles_map,
    resolve_extra_dedup_profiles,
    resolve_profile_archive_name,
    resolve_profiles_for_run,
)
from app.site_schema import get_extractor_builtin_defaults, get_site_schema

SITE_DOMAINS: dict[str, list[str]] = {
    "twitter": ["twitter.com", "x.com"],
    "bluesky": ["bsky.app"],
    "pixiv": ["pixiv.net"],
    "fanbox": ["fanbox.cc"],
    "patreon": ["patreon.com"],
    "rule34": ["rule34.xxx"],
    "instagram": ["instagram.com"],
    "deviantart": ["deviantart.com"],
    "danbooru": ["danbooru.donmai.us"],
    "kemonoparty": ["kemono.su", "kemono.party"],
    "reddit": ["reddit.com"],
    "tumblr": ["tumblr.com"],
    "weibo": ["weibo.com", "weibo.cn"],
    "gelbooru": ["gelbooru.com"],
    "e621": ["e621.net"],
    "misskey": ["misskey.io"],
    "bilibili": ["bilibili.com"],
}

_DATE_KEY_RE = re.compile(r"(date|time|created|posted|published|updated)", re.IGNORECASE)
_ISO_SAMPLE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2})?")
def get_site_domains(site: str) -> list[str]:
    """Return known domains for a gallery-dl extractor key."""
    key = site.strip().lower()
    if key in SITE_DOMAINS:
        return list(SITE_DOMAINS[key])
    return [f"{key}.com", key] if key else []


def expand_source_urls(
    urls: list[str],
    input_file: str = "",
    max_file_urls: int = 200,
) -> list[str]:
    """Expand URLs plus any `file:<name>` entries or `input_file` contents up to `max_file_urls`."""
    expanded: list[str] = []
    file_names: list[str] = []

    if input_file and input_file.strip():
        file_names.append(input_file.strip())

    for item in urls:
        u = str(item).strip()
        if not u or u.startswith("#"):
            continue
        if u.startswith("file:"):
            fname = u[5:].strip()
            if fname:
                file_names.append(fname)
        else:
            expanded.append(u)

    if file_names:
        inputs_dir = get_inputs_dir()
        remaining = max(0, max_file_urls)
        for fname in file_names:
            if remaining <= 0:
                break
            try:
                safe_name = validate_input_filename(fname)
            except ValueError:
                continue
            fpath = inputs_dir / safe_name
            if not fpath.is_file():
                continue
            try:
                lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for ln in lines:
                s = ln.strip()
                if not s or s.startswith("#"):
                    continue
                expanded.append(s)
                remaining -= 1
                if remaining <= 0:
                    break

    return expanded


def _extract_hostname(raw_url: str) -> str:
    s = raw_url.strip()
    if not s or s.startswith("#") or s.startswith("file:"):
        return ""
    if "://" not in s:
        if "." not in s or " " in s:
            return ""
        s = "https://" + s
    try:
        host = urllib.parse.urlparse(s).hostname or ""
    except ValueError:
        return ""
    host = host.lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _host_matches_site(host: str, site: str) -> bool:
    if not host or not site:
        return False
    s = site.lower()
    if s in SITE_DOMAINS:
        for dom in SITE_DOMAINS[s]:
            if host == dom or host.endswith("." + dom):
                return True
        return False
    labels = [p for p in host.split(".") if p]
    if s in labels:
        return True
    dom = f"{s}.com"
    return host == dom or host.endswith("." + dom)


def match_sites(
    urls: list[str],
    known_sites: list[str] | None = None,
    input_file: str = "",
) -> list[str]:
    """Identify matching gallery-dl extractor site keys from URLs and optional input file."""
    expanded = expand_source_urls(urls, input_file=input_file)
    candidates: list[str] = list(SITE_DOMAINS.keys())
    if known_sites:
        seen_cand = set(candidates)
        for ks in known_sites:
            k = str(ks).strip().lower()
            if k and k not in seen_cand:
                seen_cand.add(k)
                candidates.append(k)

    matched: list[str] = []
    seen: set[str] = set()
    for u in expanded:
        host = _extract_hostname(u)
        if not host:
            continue
        for site in candidates:
            if site not in seen and _host_matches_site(host, site):
                seen.add(site)
                matched.append(site)
    return matched


def parse_urls_json(raw: Any) -> list[str]:
    """Return a validated URL list from persisted JSON, tolerating damaged legacy rows."""
    if not raw:
        return []
    try:
        value = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def fetch_tasks_recent_statuses(db: Database, limit_per_task: int = 10) -> dict[int, list[dict[str, Any]]]:
    """Return up to `limit_per_task` recent runs per task in chronological order (oldest -> newest)."""
    lim = max(1, int(limit_per_task))
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT id, task_id, status, created_at, downloaded_count
            FROM (
                SELECT id, task_id, status, created_at, downloaded_count,
                       ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY id DESC) AS rn
                FROM runs
                WHERE task_id IS NOT NULL
            )
            WHERE rn <= ?
            ORDER BY task_id ASC, id ASC
            """,
            (lim,),
        ).fetchall()
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        tid = int(r["task_id"])
        out.setdefault(tid, []).append(
            {
                "id": int(r["id"]),
                "status": str(r["status"]),
                "created_at": str(r["created_at"]),
                "downloaded_count": int(r["downloaded_count"]),
            }
        )
    return out


def compute_task_detail(
    db: Database,
    task_row: Any,
    known_sites: list[str] | None = None,
) -> dict[str, Any]:
    """Compute recent runs, aggregate health metrics, and matched sites for one task."""
    task_id = int(task_row["id"])
    with db.session() as conn:
        recent_rows = conn.execute(
            "SELECT * FROM runs WHERE task_id = ? ORDER BY id DESC LIMIT 30",
            (task_id,),
        ).fetchall()

    total = len(recent_rows)
    success = sum(1 for r in recent_rows if r["status"] == "success")
    partial = sum(1 for r in recent_rows if r["status"] == "partial")
    failed = sum(1 for r in recent_rows if r["status"] == "failed")
    auth_error = sum(1 for r in recent_rows if r["status"] == "auth_error")
    cancelled = sum(1 for r in recent_rows if r["status"] == "cancelled")
    finished_cnt = sum(1 for r in recent_rows if r["status"] not in ("queued", "running"))
    durations = [float(r["duration_sec"]) for r in recent_rows if r["duration_sec"] is not None]
    total_downloaded = sum(int(r["downloaded_count"] or 0) for r in recent_rows)

    urls = parse_urls_json(task_row["urls_json"])
    input_file = task_row["input_file"] if "input_file" in task_row.keys() else ""
    sites = match_sites(urls, known_sites=known_sites, input_file=input_file or "")

    return {
        "recent_rows": recent_rows,
        "health": {
            "total": total,
            "success": success,
            "partial": partial,
            "failed": failed,
            "auth_error": auth_error,
            "cancelled": cancelled,
            "success_rate": round(success / finished_cnt, 4) if finished_cnt > 0 else None,
            "avg_duration_sec": round(sum(durations) / len(durations), 2) if durations else None,
            "total_downloaded": total_downloaded,
        },
        "sites": sites,
    }


def compute_sites_health(
    db: Database,
    conf: dict[str, Any],
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Aggregate site credential configuration, task usage, and run health across recent history."""
    summaries = summarize_sites(
        conf,
        settings["postprocess_default_sites"],
        settings.get("postprocess_site_configs"),
    )
    icon_cfgs = get_site_icon_configs(db)
    by_site: dict[str, dict[str, Any]] = {}
    for s in summaries:
        site_key = str(s["site"])
        auth_keys = {a["key"] for a in s.get("auth_fields", [])}
        has_creds = s.get("cookie_count", 0) > 0 or bool(
            auth_keys & {"password", "api-key", "username"}
        )
        by_site[site_key] = {
            **s,
            "configured": True,
            "domains": get_site_domains(site_key),
            "icon_config": icon_cfgs.get(site_key),
            "has_credentials": has_creds,
            "task_ids": [],
            "task_names": [],
            "last_run_at": None,
            "last_run_id": None,
            "last_status": None,
            "last_success_at": None,
            "last_auth_error_at": None,
            "last_auth_error_run_id": None,
            "last_auth_error_summary": "",
            "recent_runs_count": 0,
            "health": "unknown",
        }

    known_sites = list(by_site.keys())
    with db.session() as conn:
        task_rows = conn.execute(
            "SELECT id, name, urls_json, input_file FROM tasks ORDER BY id ASC"
        ).fetchall()
        run_rows = conn.execute(
            """
            SELECT id, urls_json, status, error_summary, started_at, finished_at, created_at
            FROM runs
            ORDER BY id DESC
            LIMIT 300
            """
        ).fetchall()

    def _ensure_discovered_site(site_key: str) -> dict[str, Any]:
        if site_key not in by_site:
            by_site[site_key] = {
                "site": site_key,
                "configured": False,
                "domains": get_site_domains(site_key),
                "cookie_count": 0,
                "cookie_keys": [],
                "auth_fields": [],
                "has_credentials": False,
                "skip": "",
                "filename": "",
                "postprocess_enabled": False,
                "postprocess_config": _normalize_site_pp_cfg({}, enabled_default=False),
                "postprocess_preview": describe_postprocess_preview(mode="disabled"),
                "task_ids": [],
                "task_names": [],
                "last_run_at": None,
                "last_run_id": None,
                "last_status": None,
                "last_success_at": None,
                "last_auth_error_at": None,
                "last_auth_error_run_id": None,
                "last_auth_error_summary": "",
                "recent_runs_count": 0,
                "health": "unknown",
            }
        return by_site[site_key]

    for tr in task_rows:
        urls = parse_urls_json(tr["urls_json"])
        inp = tr["input_file"] if "input_file" in tr.keys() else ""
        matched = match_sites(urls, known_sites=known_sites, input_file=inp or "")
        for s_key in matched:
            entry = _ensure_discovered_site(s_key)
            tid = int(tr["id"])
            if tid not in entry["task_ids"]:
                entry["task_ids"].append(tid)
                entry["task_names"].append(str(tr["name"]))

    latest_finished_status: dict[str, str] = {}
    for rr in run_rows:
        urls = parse_urls_json(rr["urls_json"])
        matched = match_sites(urls, known_sites=known_sites)
        ts = str(rr["finished_at"] or rr["started_at"] or rr["created_at"] or "")
        status = str(rr["status"])
        for s_key in matched:
            if s_key not in by_site and status != "auth_error":
                continue
            entry = _ensure_discovered_site(s_key)
            entry["recent_runs_count"] += 1
            if entry["last_run_id"] is None:
                entry["last_run_id"] = int(rr["id"])
                entry["last_run_at"] = ts
                entry["last_status"] = status
            if s_key not in latest_finished_status and status not in ("queued", "running"):
                latest_finished_status[s_key] = status
            if status == "success" and entry["last_success_at"] is None:
                entry["last_success_at"] = ts
            if status == "auth_error" and entry["last_auth_error_at"] is None:
                entry["last_auth_error_at"] = ts
                entry["last_auth_error_run_id"] = int(rr["id"])
                entry["last_auth_error_summary"] = str(rr["error_summary"] or "认证失效")

    for s_key, entry in by_site.items():
        fin = latest_finished_status.get(s_key)
        if fin == "auth_error":
            entry["health"] = "error"
        elif fin in ("failed", "partial"):
            entry["health"] = "warn"
        elif fin == "success":
            entry["health"] = "ok"
        else:
            entry["health"] = "unknown"

    order_rank = {"error": 0, "warn": 1, "ok": 2, "unknown": 3}
    items = list(by_site.values())
    items.sort(key=lambda x: (order_rank.get(x["health"], 9), not x["configured"], x["site"]))
    return items


def compute_profiles_overview(
    db: Database,
    conf: dict[str, Any],
    settings: dict[str, Any],
) -> list[dict[str, Any]]:
    """Aggregate all site_profiles with credential summary, schema, bound tasks, and site health."""
    profiles = list_site_profiles(db)
    health_items = compute_sites_health(db, conf, settings)
    health_by_site = {str(h["site"]): h for h in health_items}

    default_id_by_site: dict[str, int] = {}
    for p in profiles:
        if p["site"] not in default_id_by_site or p["is_default"]:
            default_id_by_site[p["site"]] = p["id"]

    with db.session() as conn:
        task_rows = conn.execute(
            "SELECT id, name, urls_json, input_file, site_profiles_json FROM tasks ORDER BY id ASC"
        ).fetchall()

    known_sites = list({p["site"] for p in profiles})
    tasks_by_pid: dict[int, list[tuple[int, str]]] = {}
    for tr in task_rows:
        urls = parse_urls_json(tr["urls_json"])
        tkeys = tr.keys()
        inp = tr["input_file"] if "input_file" in tkeys else ""
        sp_map = parse_site_profiles_map(tr["site_profiles_json"]) if "site_profiles_json" in tkeys else {}
        matched = match_sites(urls, known_sites=known_sites, input_file=inp or "")
        for s_key in matched:
            pid = sp_map.get(s_key) or default_id_by_site.get(s_key)
            if pid:
                tasks_by_pid.setdefault(pid, []).append((int(tr["id"]), str(tr["name"])))

    out: list[dict[str, Any]] = []
    for p in profiles:
        site_key = p["site"]
        sh = health_by_site.get(site_key, {})
        bound = tasks_by_pid.get(p["id"], [])
        seen_tids: set[int] = set()
        task_ids: list[int] = []
        task_names: list[str] = []
        for tid, tname in bound:
            if tid not in seen_tids:
                seen_tids.add(tid)
                task_ids.append(tid)
                task_names.append(tname)
        out.append(
            {
                "id": p["id"],
                "site": site_key,
                "name": p["name"],
                "is_default": p["is_default"],
                "domains": get_site_domains(site_key),
                "cookie_count": p["cookie_count"],
                "cookie_keys": p["cookie_keys"],
                "has_password": p["has_password"],
                "has_api_key": p["has_api_key"],
                "has_refresh_token": p["has_refresh_token"],
                "username": p["username"],
                "user_id": p["user_id"],
                "auth_fields": p["auth_fields"],
                "has_credentials": p["has_credentials"],
                "skip": p["skip"],
                "filename": p["filename"],
                "site_options": p["site_options"],
                "postprocess_enabled": p["postprocess_enabled"],
                "postprocess_config": p["postprocess_config"],
                "postprocess_preview": p["postprocess_preview"],
                "icon_config": p["icon_config"],
                "archive_name": p["archive_name"],
                "effective_archive_name": p["effective_archive_name"],
                "account_id": p["account_id"],
                "account_handle": p["account_handle"],
                "notes": p["notes"],
                "schema": p["schema"],
                "task_ids": task_ids,
                "task_names": task_names,
                "last_run_at": sh.get("last_run_at"),
                "last_run_id": sh.get("last_run_id"),
                "last_status": sh.get("last_status"),
                "last_success_at": sh.get("last_success_at"),
                "last_auth_error_at": sh.get("last_auth_error_at"),
                "last_auth_error_run_id": sh.get("last_auth_error_run_id"),
                "last_auth_error_summary": sh.get("last_auth_error_summary", ""),
                "health": sh.get("health", "unknown"),
                "created_at": p["created_at"],
                "updated_at": p["updated_at"],
            }
        )
    return out


def _mask_proxy_credentials(proxy_url: str) -> str:
    if "://" not in proxy_url or "@" not in proxy_url:
        return proxy_url
    try:
        parts = urllib.parse.urlsplit(proxy_url)
        if parts.username or parts.password:
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port else ""
            return f"{parts.scheme}://[REDACTED]@{host}{port}"
    except ValueError:
        pass
    return proxy_url


def redact_config_for_preview(conf: dict[str, Any], extra_secrets: list[str] | None = None) -> dict[str, Any]:
    """Deep-copy and redact all cookie values, credentials, and proxy passwords for safe UI preview."""
    cloned = copy.deepcopy(conf)

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in list(node.items()):
                lk = str(k).lower()
                if lk == "cookies" and isinstance(v, dict):
                    node[k] = {ck: "[REDACTED]" for ck in v.keys()}
                elif is_sensitive_config_key(lk) and isinstance(v, str) and v:
                    node[k] = "[REDACTED]"
                elif lk == "proxy" and isinstance(v, str) and v:
                    node[k] = _mask_proxy_credentials(v)
                else:
                    _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(cloned)
    return cloned


def _parse_urls_input(body: dict[str, Any]) -> list[str]:
    raw = body.get("file_content") if body.get("file_content") else body.get("urls", [])
    if isinstance(raw, str):
        return [u.strip() for u in raw.replace(",", "\n").splitlines() if u.strip() and not u.strip().startswith("#")]
    if isinstance(raw, list):
        return [str(u).strip() for u in raw if str(u).strip() and not str(u).strip().startswith("#")]
    return []


def compute_effective_config(db: Database, body: dict[str, Any]) -> dict[str, Any]:
    """Resolve effective config, CLI command preview, and inheritance sources for a task or adhoc run."""
    settings = get_app_settings(db)
    base_conf = load_global_config(db)

    opts: dict[str, Any] = {
        "urls": [],
        "input_file": "",
        "proxy_mode": "inherit",
        "proxy_url": "",
        "subdir": "",
        "skip_mode": "",
        "filename_format": "",
        "extra_args": "",
        "use_archive": False,
        "archive_backfill": False,
        "archive_name": "",
        "archive_dedup_profiles": [],
        "site_profiles": {},
        "postprocess_mode": "inherit",
        "postprocess_date_field": "",
        "postprocess_command": "",
        "simulate": False,
    }

    task_id_raw = body.get("task_id")
    if task_id_raw is not None and str(task_id_raw).strip().isdigit():
        with db.session() as conn:
            trow = conn.execute("SELECT * FROM tasks WHERE id = ?", (int(str(task_id_raw).strip()),)).fetchone()
        if trow is not None:
            tkeys = trow.keys()
            opts.update(
                {
                    "urls": parse_urls_json(trow["urls_json"]),
                    "input_file": trow["input_file"] if "input_file" in tkeys else "",
                    "proxy_mode": trow["proxy_mode"],
                    "proxy_url": trow["proxy_url"],
                    "subdir": trow["subdir"],
                    "skip_mode": trow["skip_mode"],
                    "filename_format": trow["filename_format"] if "filename_format" in tkeys else "",
                    "extra_args": trow["extra_args"],
                    "use_archive": bool(trow["use_archive"]),
                    "archive_backfill": bool(trow["archive_backfill"]) if "archive_backfill" in tkeys else False,
                    "archive_name": trow["archive_name"] if "archive_name" in tkeys else "",
                    "archive_dedup_profiles": parse_dedup_profile_ids(trow["archive_dedup_profiles_json"])
                    if "archive_dedup_profiles_json" in tkeys
                    else [],
                    "site_profiles": parse_site_profiles_map(trow["site_profiles_json"]) if "site_profiles_json" in tkeys else {},
                    "postprocess_mode": trow["postprocess_mode"],
                    "postprocess_date_field": trow["postprocess_date_field"] if "postprocess_date_field" in tkeys else "",
                    "postprocess_command": trow["postprocess_command"] if "postprocess_command" in tkeys else "",
                }
            )

    if "urls" in body or "file_content" in body:
        opts["urls"] = _parse_urls_input(body)
    for key in (
        "input_file",
        "proxy_mode",
        "proxy_url",
        "subdir",
        "skip_mode",
        "filename_format",
        "extra_args",
        "archive_name",
        "postprocess_mode",
        "postprocess_date_field",
        "postprocess_command",
    ):
        if key in body and body[key] is not None:
            opts[key] = str(body[key]).strip()
    for bkey in ("use_archive", "archive_backfill", "simulate"):
        if bkey in body:
            opts[bkey] = bool(body[bkey])
    if "site_profiles" in body:
        opts["site_profiles"] = parse_site_profiles_map(body.get("site_profiles"))
    if "archive_dedup_profiles" in body:
        opts["archive_dedup_profiles"] = parse_dedup_profile_ids(body.get("archive_dedup_profiles"))

    input_file = validate_input_filename(opts["input_file"]) if opts["input_file"] else ""
    selected_profiles = parse_site_profiles_map(opts["site_profiles"])
    resolved_profiles = resolve_profiles_for_run(db, selected_profiles)

    extractor_base = base_conf.get("extractor") if isinstance(base_conf.get("extractor"), dict) else {}
    known_sites = sorted(
        {k for k, v in extractor_base.items() if isinstance(v, dict)} | set(resolved_profiles.keys())
    )
    matched_sites = match_sites(
        opts["urls"],
        known_sites=known_sites,
        input_file=input_file,
    )

    eff_archive_name = opts["archive_name"]
    archive_source = "task" if eff_archive_name else "default"
    if not eff_archive_name:
        for s in matched_sites:
            prof = resolved_profiles.get(s)
            if prof:
                eff_archive_name = resolve_profile_archive_name(prof)
                if eff_archive_name != "archive.sqlite3" or prof.get("archive_name"):
                    archive_source = f"site:{s}"
                break
    eff_archive_name = eff_archive_name or "archive.sqlite3"
    archive_path = resolve_archive_path(eff_archive_name, get_data_dir())
    extra_dedup_profiles = resolve_extra_dedup_profiles(
        db,
        parse_dedup_profile_ids(opts.get("archive_dedup_profiles")),
        matched_sites=matched_sites,
        primary_profiles=resolved_profiles,
        target_archive_name=eff_archive_name,
    )

    runtime_conf = synthesize_runtime_config(
        base_conf,
        global_proxy=settings["global_proxy"],
        proxy_mode=opts["proxy_mode"] or "inherit",
        proxy_url=opts["proxy_url"],
        subdir=opts["subdir"],
        skip_mode=opts["skip_mode"],
        filename_format=opts["filename_format"],
        use_archive=bool(opts["use_archive"]),
        archive_backfill=bool(opts["archive_backfill"]),
        archive_path=archive_path,
        postprocess_mode=opts["postprocess_mode"] or "inherit",
        postprocess_date_field=opts["postprocess_date_field"],
        postprocess_command=opts["postprocess_command"],
        postprocess_default_sites=settings["postprocess_default_sites"],
        postprocess_site_configs=settings.get("postprocess_site_configs"),
        site_profiles=resolved_profiles,
        download_dir=get_download_dir(),
    )

    # Resolve inheritance metadata for each option
    proxy_mode = opts["proxy_mode"] or "inherit"
    if proxy_mode == "direct":
        proxy_field = {"value": "", "source": "direct"}
    elif proxy_mode == "custom":
        proxy_field = {"value": _mask_proxy_credentials(opts["proxy_url"]), "source": "task"}
    else:
        g_proxy = settings["global_proxy"].strip()
        proxy_field = {"value": _mask_proxy_credentials(g_proxy), "source": "global" if g_proxy else "direct"}

    def _site_cfg_for(site_key: str) -> dict[str, Any]:
        prof = resolved_profiles.get(site_key)
        if prof and isinstance(prof.get("config"), dict):
            return prof["config"]
        sc = extractor_base.get(site_key)
        return sc if isinstance(sc, dict) else {}

    primary_site = matched_sites[0] if len(matched_sites) == 1 else ""
    primary_builtin = get_extractor_builtin_defaults(primary_site)
    primary_prof = resolved_profiles.get(primary_site) if primary_site else (
        resolved_profiles.get(matched_sites[0]) if matched_sites else None
    )
    prof_label = (
        f"档案 ({primary_prof['site']}:{primary_prof['name']})"
        if primary_prof
        else (f"站点 ({matched_sites[0]})" if matched_sites else "站点档案")
    )

    # 1. Skip (4-tier: task -> profile -> global -> builtin)
    global_skip = extractor_base.get("skip")
    global_skip_str = str(global_skip) if global_skip not in ("", None) else ""
    prof_skip_str = ""
    prof_skip_site = ""
    for s in matched_sites:
        sc = _site_cfg_for(s)
        if "skip" in sc and sc["skip"] not in ("", None):
            prof_skip_str = str(sc["skip"])
            prof_skip_site = s
            break
    if opts["skip_mode"]:
        eff_skip_str = str(runtime_conf["extractor"].get("skip", opts["skip_mode"]))
        skip_field = {"value": runtime_conf["extractor"].get("skip", opts["skip_mode"]), "source": "task"}
        skip_eff_tier = "task"
        skip_src_label = "任务覆盖"
    elif prof_skip_str:
        eff_skip_str = prof_skip_str
        skip_field = {"value": prof_skip_str, "source": f"site:{prof_skip_site}"}
        skip_eff_tier = "profile"
        p_obj = resolved_profiles.get(prof_skip_site)
        skip_src_label = f"档案 ({prof_skip_site}:{p_obj['name']})" if p_obj else f"站点 ({prof_skip_site})"
    elif global_skip_str:
        eff_skip_str = global_skip_str
        skip_field = {"value": global_skip_str, "source": "global"}
        skip_eff_tier = "global"
        skip_src_label = "全局设置"
    else:
        eff_skip_str = primary_builtin["skip"]
        skip_field = {"value": "true (gallery-dl 默认)", "source": "default"}
        skip_eff_tier = "builtin"
        skip_src_label = "gallery-dl 内置"

    # 2. Filename (4-tier: task -> profile -> global -> builtin)
    global_fn = str(extractor_base.get("filename") or "")
    prof_fn_str = ""
    prof_fn_site = ""
    for s in matched_sites:
        sc = _site_cfg_for(s)
        if sc.get("filename"):
            prof_fn_str = str(sc["filename"])
            prof_fn_site = s
            break
    if len(matched_sites) == 1:
        builtin_fn_display = primary_builtin["filename"]
    elif len(matched_sites) > 1:
        first_fn = get_extractor_builtin_defaults(matched_sites[0])["filename"]
        builtin_fn_display = f"按各站点内置 (如 {matched_sites[0]}: {first_fn})"
    else:
        builtin_fn_display = primary_builtin["filename"]

    if opts["filename_format"]:
        eff_fn_str = opts["filename_format"]
        filename_field = {"value": eff_fn_str, "source": "task"}
        fn_eff_tier = "task"
        fn_src_label = "任务覆盖"
    elif prof_fn_str:
        eff_fn_str = prof_fn_str
        filename_field = {"value": eff_fn_str, "source": f"site:{prof_fn_site}"}
        fn_eff_tier = "profile"
        p_obj = resolved_profiles.get(prof_fn_site)
        fn_src_label = f"档案 ({prof_fn_site}:{p_obj['name']})" if p_obj else f"站点 ({prof_fn_site})"
    elif global_fn:
        eff_fn_str = global_fn
        filename_field = {"value": eff_fn_str, "source": "global"}
        fn_eff_tier = "global"
        fn_src_label = "全局设置"
    else:
        eff_fn_str = builtin_fn_display
        filename_field = {"value": eff_fn_str, "source": "default"}
        fn_eff_tier = "builtin"
        fn_src_label = f"gallery-dl 内置 ({primary_site})" if primary_site else "gallery-dl 内置"

    pp_mode = opts["postprocess_mode"] or "inherit"
    postprocess_items: list[dict[str, str]] = []
    if pp_mode == "enabled":
        prev = describe_postprocess_preview(mode="builtin", date_template=opts["postprocess_date_field"])
        postprocess_items.append({"site": "*", "mode": "builtin", "exec_command": prev["exec_command"], "source": "task"})
    elif pp_mode == "custom":
        prev = describe_postprocess_preview(mode="custom", custom_command=opts["postprocess_command"])
        postprocess_items.append({"site": "*", "mode": "custom", "exec_command": prev["exec_command"], "source": "task"})
    elif pp_mode == "inherit":
        site_cfgs = settings.get("postprocess_site_configs") or {}
        target_sites = matched_sites if matched_sites else list(resolved_profiles.keys() or site_cfgs.keys())
        for s in target_sites:
            prof = resolved_profiles.get(s)
            if prof is not None:
                ncfg = _normalize_site_pp_cfg(prof.get("postprocess_config"))
            else:
                ncfg = _normalize_site_pp_cfg(site_cfgs.get(s), enabled_default=(s in settings["postprocess_default_sites"]))
            if not ncfg["enabled"]:
                continue
            prev = describe_postprocess_preview(
                mode=ncfg["mode"],
                date_template=ncfg["date_template"],
                extra_args=ncfg["extra_args"],
                custom_command=ncfg["custom_command"],
            )
            postprocess_items.append({"site": s, "mode": ncfg["mode"], "exec_command": prev["exec_command"], "source": "site"})

    cmd_parts = ["gallery-dl", "-c", "/data/.runtime-conf.json"]
    if opts["simulate"]:
        cmd_parts.append("--simulate")
    if opts["extra_args"]:
        try:
            cmd_parts.extend(shlex.split(opts["extra_args"]))
        except ValueError:
            cmd_parts.append(opts["extra_args"])
    real_urls = [u for u in opts["urls"] if u and not str(u).startswith("file:")]
    if input_file:
        cnt = 0
        inp_path = get_inputs_dir() / input_file
        if inp_path.is_file():
            cnt = count_valid_urls(inp_path.read_text(encoding="utf-8", errors="replace"))
        cmd_parts.extend(["-i", f"/data/inputs/{input_file}"])
        if real_urls:
            cmd_str = " ".join(shlex.quote(p) for p in cmd_parts) + f"  # {cnt} + {len(real_urls)} 条 URL（合并执行）"
        else:
            cmd_str = " ".join(shlex.quote(p) for p in cmd_parts) + (f"  # {cnt} 条 URL" if cnt else "")
    elif len(real_urls) > 5:
        cmd_parts.extend(["-i", f"<临时列表 ({len(real_urls)} 条 URL)>"])
        cmd_str = " ".join(shlex.quote(p) for p in cmd_parts)
    elif real_urls:
        cmd_parts.extend(real_urls)
        cmd_str = " ".join(shlex.quote(p) for p in cmd_parts)
    else:
        cmd_str = " ".join(shlex.quote(p) for p in cmd_parts) + " <URL>"

    secrets = extract_secret_values(runtime_conf, extra_secrets=[opts["proxy_url"], settings["global_proxy"]])
    redacted_conf = redact_config_for_preview(runtime_conf, extra_secrets=secrets)
    conf_json = redact_text(json.dumps(redacted_conf, ensure_ascii=False, indent=2), secrets)
    cmd_str = redact_text(cmd_str, secrets)

    # Build 4-tier / N-tier inheritance chains for UI transparency
    g_proxy_masked = _mask_proxy_credentials(settings["global_proxy"].strip()) if settings["global_proxy"].strip() else ""
    if proxy_mode == "direct":
        proxy_eff = "直连（绕过代理）"
        proxy_eff_tier = "task"
        proxy_src_label = "任务强制直连"
        proxy_task_val = "直连（绕过代理）"
    elif proxy_mode == "custom":
        proxy_eff = _mask_proxy_credentials(opts["proxy_url"]) or "未填写（将直连）"
        proxy_eff_tier = "task"
        proxy_src_label = "任务覆盖"
        proxy_task_val = proxy_eff
    elif g_proxy_masked:
        proxy_eff = g_proxy_masked
        proxy_eff_tier = "global"
        proxy_src_label = "全局设置"
        proxy_task_val = ""
    else:
        proxy_eff = primary_builtin["proxy"]
        proxy_eff_tier = "builtin"
        proxy_src_label = "gallery-dl 内置"
        proxy_task_val = ""

    dir_builtin_str = (
        f"/gallery-dl/{primary_builtin['directory_display']}"
        if primary_site
        else f"/gallery-dl/{primary_builtin['directory_display']}"
    )
    if opts["subdir"]:
        subdir_eff = f"/gallery-dl/{opts['subdir']}/{primary_builtin['directory_display']}" if primary_site else f"/gallery-dl/{opts['subdir']}"
        subdir_eff_tier = "task"
        subdir_src_label = "任务覆盖"
    else:
        subdir_eff = dir_builtin_str
        subdir_eff_tier = "builtin"
        subdir_src_label = f"gallery-dl 内置 ({primary_site})" if primary_site else "gallery-dl 通用内置"

    prof_arch_val = ""
    if primary_prof and (primary_prof.get("archive_name") or not primary_prof.get("is_default")):
        prof_arch_val = resolve_profile_archive_name(primary_prof)
    if not opts["use_archive"]:
        arch_eff = "未启用"
        arch_eff_tier = "builtin"
        arch_src_label = "Archive 未开启"
    elif opts["archive_name"]:
        arch_eff = f"/data/{eff_archive_name}"
        arch_eff_tier = "task"
        arch_src_label = "任务覆盖"
    elif archive_source.startswith("site:"):
        arch_eff = f"/data/{eff_archive_name}"
        arch_eff_tier = "profile"
        p_arch_obj = resolved_profiles.get(archive_source.split(":", 1)[1])
        arch_src_label = f"档案 ({p_arch_obj['site']}:{p_arch_obj['name']})" if p_arch_obj else archive_source
    else:
        arch_eff = f"/data/{eff_archive_name}"
        arch_eff_tier = "builtin"
        arch_src_label = "默认共用库"

    prof_pp_summary = ""
    if primary_prof:
        pp_c = primary_prof.get("postprocess_config") or {}
        prof_pp_summary = f"{'启用' if pp_c.get('enabled') else '关闭'} ({pp_c.get('mode', 'builtin')})"
    if pp_mode == "disabled":
        pp_eff = "强制禁用"
        pp_eff_tier = "task"
        pp_src_label = "任务覆盖"
        pp_task_val = "强制禁用"
    elif pp_mode in ("enabled", "custom"):
        pp_eff = postprocess_items[0]["exec_command"] if postprocess_items else pp_mode
        pp_eff_tier = "task"
        pp_src_label = "任务覆盖"
        pp_task_val = pp_mode
    elif postprocess_items:
        pp_eff = ", ".join(f"{it['site']}({it['mode']})" for it in postprocess_items)
        pp_eff_tier = "profile"
        pp_src_label = prof_label if primary_prof else "站点默认"
        pp_task_val = ""
    else:
        pp_eff = "不执行后处理"
        pp_eff_tier = "builtin"
        pp_src_label = "gallery-dl 内置"
        pp_task_val = ""

    builtin_fn_tier_label = f"gallery-dl 内置 ({primary_site})" if primary_site else "gallery-dl 内置"
    chains: list[dict[str, Any]] = [
        {
            "key": "filename",
            "label": "文件名模板",
            "effective": eff_fn_str,
            "effective_source": fn_eff_tier,
            "effective_source_label": fn_src_label,
            "tiers": [
                {"tier": "task", "label": "任务覆盖", "value": opts["filename_format"], "is_set": bool(opts["filename_format"]), "active": fn_eff_tier == "task"},
                {"tier": "profile", "label": prof_label, "value": prof_fn_str, "is_set": bool(prof_fn_str), "active": fn_eff_tier == "profile"},
                {"tier": "global", "label": "全局设置", "value": global_fn, "is_set": bool(global_fn), "active": fn_eff_tier == "global"},
                {"tier": "builtin", "label": builtin_fn_tier_label, "value": builtin_fn_display, "is_set": True, "active": fn_eff_tier == "builtin"},
            ],
        },
        {
            "key": "skip",
            "label": "Skip 增量策略",
            "effective": eff_skip_str,
            "effective_source": skip_eff_tier,
            "effective_source_label": skip_src_label,
            "tiers": [
                {"tier": "task", "label": "任务覆盖", "value": opts["skip_mode"], "is_set": bool(opts["skip_mode"]), "active": skip_eff_tier == "task"},
                {"tier": "profile", "label": prof_label, "value": prof_skip_str, "is_set": bool(prof_skip_str), "active": skip_eff_tier == "profile"},
                {"tier": "global", "label": "全局设置", "value": global_skip_str, "is_set": bool(global_skip_str), "active": skip_eff_tier == "global"},
                {"tier": "builtin", "label": "gallery-dl 内置", "value": primary_builtin["skip"], "is_set": True, "active": skip_eff_tier == "builtin"},
            ],
        },
        {
            "key": "proxy",
            "label": "网络代理",
            "effective": proxy_eff,
            "effective_source": proxy_eff_tier,
            "effective_source_label": proxy_src_label,
            "tiers": [
                {"tier": "task", "label": "任务覆盖", "value": proxy_task_val, "is_set": bool(proxy_task_val), "active": proxy_eff_tier == "task"},
                {"tier": "global", "label": "全局设置", "value": g_proxy_masked, "is_set": bool(g_proxy_masked), "active": proxy_eff_tier == "global"},
                {"tier": "builtin", "label": "gallery-dl 内置", "value": primary_builtin["proxy"], "is_set": True, "active": proxy_eff_tier == "builtin"},
            ],
        },
        {
            "key": "subdir",
            "label": "下载目录结构",
            "effective": subdir_eff,
            "effective_source": subdir_eff_tier,
            "effective_source_label": subdir_src_label,
            "tiers": [
                {"tier": "task", "label": "任务子目录", "value": opts["subdir"], "is_set": bool(opts["subdir"]), "active": subdir_eff_tier == "task"},
                {"tier": "builtin", "label": "gallery-dl 内置路径", "value": dir_builtin_str, "is_set": True, "active": subdir_eff_tier == "builtin"},
            ],
        },
        {
            "key": "archive",
            "label": "Archive 去重库",
            "effective": arch_eff,
            "effective_source": arch_eff_tier,
            "effective_source_label": arch_src_label,
            "tiers": [
                {"tier": "task", "label": "任务覆盖", "value": opts["archive_name"], "is_set": bool(opts["archive_name"]), "active": arch_eff_tier == "task"},
                {"tier": "profile", "label": prof_label, "value": prof_arch_val, "is_set": bool(prof_arch_val), "active": arch_eff_tier == "profile"},
                {"tier": "builtin", "label": "默认共用库", "value": "archive.sqlite3", "is_set": True, "active": arch_eff_tier == "builtin"},
            ],
        },
        {
            "key": "postprocess",
            "label": "ExifTool 后处理",
            "effective": pp_eff,
            "effective_source": pp_eff_tier,
            "effective_source_label": pp_src_label,
            "tiers": [
                {"tier": "task", "label": "任务覆盖", "value": pp_task_val, "is_set": bool(pp_task_val), "active": pp_eff_tier == "task"},
                {"tier": "profile", "label": prof_label, "value": prof_pp_summary, "is_set": bool(prof_pp_summary and primary_prof and (primary_prof.get("postprocess_config") or {}).get("enabled")), "active": pp_eff_tier == "profile"},
                {"tier": "builtin", "label": "gallery-dl 内置", "value": "不执行后处理", "is_set": True, "active": pp_eff_tier == "builtin"},
            ],
        },
    ]

    site_options_resolved: list[dict[str, Any]] = []
    for s in matched_sites:
        s_schema = get_site_schema(s)
        s_opts = s_schema.get("site_options") or []
        if not s_opts:
            continue
        sc = _site_cfg_for(s)
        s_prof = resolved_profiles.get(s)
        resolved_opt_items: list[dict[str, Any]] = []
        for opt in s_opts:
            ok_key = opt["key"]
            has_override = ok_key in sc and sc[ok_key] not in ("", None)
            default_val = opt.get("default")
            resolved_opt_items.append(
                {
                    "key": ok_key,
                    "label": opt.get("label", ok_key),
                    "value": sc[ok_key] if has_override else default_val,
                    "default": default_val,
                    "source": "profile" if has_override else "builtin",
                }
            )
        site_options_resolved.append(
            {
                "site": s,
                "profile_name": s_prof["name"] if s_prof else "默认",
                "options": resolved_opt_items,
            }
        )

    return {
        "command": cmd_str,
        "base_directory": str(runtime_conf["extractor"].get("base-directory", "")),
        "fields": {
            "proxy": proxy_field,
            "skip": skip_field,
            "filename": filename_field,
            "subdir": {"value": opts["subdir"] or "默认根目录", "source": "task" if opts["subdir"] else "default"},
            "extra_args": {"value": opts["extra_args"] or "", "source": "task" if opts["extra_args"] else "default"},
            "archive": {
                "value": bool(opts["use_archive"]),
                "backfill": bool(opts["use_archive"] and opts["archive_backfill"]),
                "path": archive_path if opts["use_archive"] else "",
                "archive_name": eff_archive_name,
                "source": archive_source,
                "dedup_profiles": [
                    {
                        "id": p["id"],
                        "site": p["site"],
                        "name": p["name"],
                        "archive_name": resolve_profile_archive_name(p),
                    }
                    for p in extra_dedup_profiles
                ],
            },
            "postprocess": postprocess_items,
        },
        "chains": chains,
        "site_options_resolved": site_options_resolved,
        "builtin_defaults": primary_builtin,
        "sites": matched_sites,
        "resolved_profiles": {
            s: {
                "id": resolved_profiles[s]["id"],
                "name": resolved_profiles[s]["name"],
                "is_default": resolved_profiles[s]["is_default"],
                "archive_name": resolved_profiles[s]["archive_name"],
                "effective_archive_name": resolve_profile_archive_name(resolved_profiles[s]),
            }
            for s in matched_sites
            if s in resolved_profiles
        },
        "config_json": conf_json,
    }


def parse_gallery_dl_k_output(text: str) -> list[dict[str, Any]]:
    """Parse `gallery-dl -K` keyword listing into sorted metadata field descriptors."""
    fields: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue
        if not raw_line[0].isspace():
            # Top-level key (e.g. `date` or `author[name]`)
            key = raw_line.strip().rstrip(":")
            if re.fullmatch(r"[A-Za-z0-9_.\[\]-]+", key):
                current_key = key
                fields.setdefault(key, "")
            else:
                current_key = None
        elif current_key is not None and not fields[current_key]:
            fields[current_key] = raw_line.strip()[:120]

    items: list[dict[str, Any]] = []
    for k, sample in fields.items():
        is_date = bool(_DATE_KEY_RE.search(k) or _ISO_SAMPLE_RE.match(sample))
        items.append({"key": k, "sample": sample, "is_date": is_date})
    items.sort(key=lambda x: (not x["is_date"], x["key"]))
    return items


BUILTIN_EXTRACTORS: dict[str, tuple[str, list[str]]] = {
    "twitter": ("Twitter / X", ["twitter.com", "x.com"]),
    "bluesky": ("Bluesky", ["bsky.app", "bsky.social"]),
    "pixiv": ("Pixiv", ["pixiv.net", "pximg.net"]),
    "fanbox": ("Pixiv FANBOX", ["fanbox.cc"]),
    "patreon": ("Patreon", ["patreon.com"]),
    "rule34": ("Rule34", ["rule34.xxx"]),
    "instagram": ("Instagram", ["instagram.com"]),
    "deviantart": ("DeviantArt", ["deviantart.com"]),
    "danbooru": ("Danbooru", ["danbooru.donmai.us"]),
    "kemonoparty": ("Kemono", ["kemono.su", "kemono.party", "coomer.su"]),
    "reddit": ("Reddit", ["reddit.com", "redd.it"]),
    "tumblr": ("Tumblr", ["tumblr.com"]),
    "weibo": ("微博 Weibo", ["weibo.com", "weibo.cn"]),
    "gelbooru": ("Gelbooru", ["gelbooru.com"]),
    "e621": ("e621", ["e621.net"]),
    "misskey": ("Misskey", ["misskey.io"]),
    "bilibili": ("Bilibili", ["bilibili.com", "b23.tv"]),
    "artstation": ("ArtStation", ["artstation.com"]),
    "behance": ("Behance", ["behance.net"]),
    "bunkr": ("Bunkr", ["bunkr.si", "bunkr.cr"]),
    "catbox": ("Catbox", ["catbox.moe"]),
    "civitai": ("Civitai", ["civitai.com"]),
    "coomer": ("Coomer", ["coomer.su"]),
    "cyberdrop": ("Cyberdrop", ["cyberdrop.me"]),
    "derpibooru": ("Derpibooru", ["derpibooru.org"]),
    "ehentai": ("E-Hentai", ["e-hentai.org"]),
    "exhentai": ("ExHentai", ["exhentai.org"]),
    "fantia": ("Fantia", ["fantia.jp"]),
    "flickr": ("Flickr", ["flickr.com"]),
    "furaffinity": ("Fur Affinity", ["furaffinity.net"]),
    "hentaifoundry": ("Hentai Foundry", ["hentai-foundry.com"]),
    "hitomi": ("Hitomi.la", ["hitomi.la"]),
    "imgur": ("Imgur", ["imgur.com"]),
    "inkbunny": ("Inkbunny", ["inkbunny.net"]),
    "iwara": ("Iwara", ["iwara.tv"]),
    "kemono": ("Kemono", ["kemono.su", "kemono.party"]),
    "lofter": ("LOFTER", ["lofter.com"]),
    "mangadex": ("MangaDex", ["mangadex.org"]),
    "mastodon": ("Mastodon", ["mastodon.social"]),
    "nhentai": ("nhentai", ["nhentai.net"]),
    "nijie": ("Nijie", ["nijie.info"]),
    "paheal": ("Rule34 Paheal", ["rule34.paheal.net"]),
    "pinterest": ("Pinterest", ["pinterest.com"]),
    "plurk": ("Plurk", ["plurk.com"]),
    "poipiku": ("Poipiku", ["poipiku.com"]),
    "rule34us": ("Rule34.us", ["rule34.us"]),
    "rule34xyz": ("Rule34.xyz", ["rule34.xyz"]),
    "safebooru": ("Safebooru", ["safebooru.org"]),
    "sankaku": ("Sankaku Complex", ["chan.sankakucomplex.com", "sankaku.app"]),
    "skeb": ("Skeb", ["skeb.jp"]),
    "subscribestar": ("SubscribeStar", ["subscribestar.adult", "subscribestar.com"]),
    "threads": ("Threads", ["threads.net"]),
    "tiktok": ("TikTok", ["tiktok.com"]),
    "tsumino": ("Tsumino", ["tsumino.com"]),
    "unsplash": ("Unsplash", ["unsplash.com"]),
    "vk": ("VK", ["vk.com"]),
    "wallhaven": ("Wallhaven", ["wallhaven.cc"]),
    "weasyl": ("Weasyl", ["weasyl.com"]),
    "xfolio": ("Xfolio", ["xfolio.jp"]),
    "yandere": ("yande.re", ["yande.re"]),
    "zerochan": ("Zerochan", ["zerochan.net"]),
}


@functools.lru_cache(maxsize=1)
def list_available_extractors() -> list[dict[str, Any]]:
    """Return sorted gallery-dl preset extractors merged with curated metadata."""
    catalog: dict[str, dict[str, Any]] = {}
    for key, (label, domains) in BUILTIN_EXTRACTORS.items():
        catalog[key] = {
            "site": key,
            "label": label,
            "domains": list(domains),
        }

    try:
        import gallery_dl.extractor as gdl_extractor

        for cls in gdl_extractor.extractors():
            cat = str(getattr(cls, "category", "") or "").strip().lower()
            if not cat or cat in ("test", "generic", "noop"):
                continue
            entry = catalog.setdefault(
                cat,
                {
                    "site": cat,
                    "label": BUILTIN_EXTRACTORS.get(cat, (cat,))[0],
                    "domains": list(SITE_DOMAINS.get(cat, [])),
                },
            )
            seen_doms = set(entry["domains"])
            candidates: list[str] = []
            root = getattr(cls, "root", None)
            if isinstance(root, str) and root:
                candidates.append(root)
            example = getattr(cls, "example", None)
            if isinstance(example, str) and example:
                candidates.append(example)
            for raw in candidates:
                host = _extract_hostname(raw)
                if host and host not in seen_doms:
                    seen_doms.add(host)
                    entry["domains"].append(host)
    except Exception:
        pass

    items = list(catalog.values())
    items.sort(key=lambda x: x["site"])
    return items
