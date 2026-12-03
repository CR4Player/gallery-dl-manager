"""Multi-profile site configuration storage, automatic migration, and per-run resolution."""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from typing import Any

from app.config_manager import (
    DEFAULT_DATE_TEMPLATE,
    _mask_value,
    _normalize_site_icon_cfg,
    _normalize_site_pp_cfg,
    delete_site_icon_file,
    describe_postprocess_preview,
    get_app_settings,
    get_postprocess_site_configs,
    get_site_icon_configs,
    load_global_config,
    save_global_config,
    save_postprocess_site_configs,
    save_site_icon_configs,
    validate_archive_name,
)
from app.db import Database, utc_now_iso
from app.site_schema import get_site_schema


def _loads_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


_TWITTER_UID_RE = re.compile(r"^(?:u=)?(\d{1,25})$")
_TWITTER_HANDLE_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def normalize_twitter_account_id(raw: Any) -> str:
    """Extract numeric X/Twitter account ID from a raw UID string or twid cookie value."""
    s = urllib.parse.unquote(str(raw or "")).strip().strip('"').strip("'").strip()
    if not s:
        return ""
    m = _TWITTER_UID_RE.match(s)
    return m.group(1) if m else ""


def extract_twitter_user_id_from_cookies(cookies: dict[str, Any] | None) -> str:
    """Extract numeric Twitter user ID from the `twid` cookie if present."""
    if not isinstance(cookies, dict):
        return ""
    for k, v in cookies.items():
        if str(k).strip().lower() == "twid":
            uid = normalize_twitter_account_id(v)
            if uid:
                return uid
    return ""


def normalize_twitter_handle(raw: Any) -> str:
    """Normalize an X/Twitter @handle to lowercase without leading `@`."""
    s = str(raw or "").strip().lstrip("@").lower()
    if not s:
        return ""
    return s if _TWITTER_HANDLE_RE.fullmatch(s) else ""


def resolve_profile_archive_name(profile: dict[str, Any]) -> str:
    """Resolve effective archive filename inside DATA_DIR for a site profile."""
    explicit = str(profile.get("archive_name") or "").strip()
    if explicit:
        return validate_archive_name(explicit)
    if profile.get("is_default"):
        return "archive.sqlite3"
    site = str(profile.get("site") or "site").strip().lower() or "site"
    pid = int(profile.get("id") or 0)
    return f"archive-{site}-{pid}.sqlite3" if pid > 0 else "archive.sqlite3"


def parse_dedup_profile_ids(raw: Any) -> list[int]:
    """Parse deduplicated list of positive profile IDs from JSON string or iterable."""
    items: Any = raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            items = json.loads(s)
        except json.JSONDecodeError:
            items = [x.strip() for x in s.split(",") if x.strip()]
    if isinstance(items, int) and not isinstance(items, bool):
        items = [items]
    if not isinstance(items, (list, tuple, set)):
        return []
    out: set[int] = set()
    for val in items:
        try:
            pid = int(val)
        except (TypeError, ValueError):
            continue
        if pid > 0:
            out.add(pid)
    return sorted(out)


def resolve_extra_dedup_profiles(
    db: Database,
    dedup_ids: list[int],
    *,
    matched_sites: list[str],
    primary_profiles: dict[str, dict[str, Any]],
    target_archive_name: str,
) -> list[dict[str, Any]]:
    """Filter extra profile IDs to same-site siblings using different archive files."""
    if not dedup_ids:
        return []
    by_id = {p["id"]: p for p in list_site_profiles(db)}
    primary_ids = {int(p["id"]) for p in primary_profiles.values() if p.get("id")}
    site_filter = {s.strip().lower() for s in matched_sites if s and s.strip()}
    resolved_target = validate_archive_name(target_archive_name) if target_archive_name else "archive.sqlite3"

    out: list[dict[str, Any]] = []
    seen_archives: set[str] = {resolved_target}
    for pid in dedup_ids:
        if pid in primary_ids:
            continue
        prof = by_id.get(pid)
        if prof is None:
            continue
        if site_filter and prof["site"] not in site_filter:
            continue
        eff_arch = resolve_profile_archive_name(prof)
        if eff_arch in seen_archives:
            continue
        seen_archives.add(eff_arch)
        out.append(prof)
    return out


def parse_site_profiles_map(raw: Any) -> dict[str, int]:
    """Parse and sanitize a {site: profile_id} mapping from JSON text or dict."""
    obj = _loads_dict(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
    out: dict[str, int] = {}
    for k, v in obj.items():
        site = str(k or "").strip().lower()
        if not site:
            continue
        try:
            pid = int(v)
        except (TypeError, ValueError):
            continue
        if pid > 0:
            out[site] = pid
    return out


def _profile_row_to_dict(row: Any) -> dict[str, Any]:
    site = str(row["site"]).strip().lower()
    cfg = _loads_dict(row["config_json"])
    pp_raw = _loads_dict(row["postprocess_json"])
    pp_cfg = _normalize_site_pp_cfg(pp_raw)
    ic_raw = _loads_dict(row["icon_json"])
    icon_cfg = _normalize_site_icon_cfg(ic_raw) if ic_raw else None
    if icon_cfg and icon_cfg["provider"] == "auto" and not icon_cfg["slug"] and icon_cfg["variant"] in ("auto", "normal"):
        icon_cfg = None

    cookies = cfg.get("cookies") if isinstance(cfg.get("cookies"), dict) else {}
    auth_fields = []
    for f in ("username", "password", "api-key", "user-id", "refresh-token", "browser", "user-agent"):
        if f in cfg and cfg[f] not in (None, ""):
            masked = _mask_value(str(cfg[f])) if f in ("password", "api-key", "refresh-token") else str(cfg[f])
            auth_fields.append({"key": f, "masked": masked})

    schema = get_site_schema(site)
    pp_preview = (
        describe_postprocess_preview(
            mode=pp_cfg["mode"],
            date_template=pp_cfg["date_template"],
            extra_args=pp_cfg["extra_args"],
            custom_command=pp_cfg["custom_command"],
        )
        if pp_cfg["enabled"]
        else describe_postprocess_preview(mode="disabled")
    )
    known_site_opt_keys = {opt["key"] for opt in schema["site_options"]}
    site_options = {k: cfg[k] for k in known_site_opt_keys if k in cfg}
    extra_keys = {k: v for k, v in cfg.items() if k not in set(schema["known_keys"])}

    rkeys = row.keys()
    stored_uid = normalize_twitter_account_id(row["account_id"]) if "account_id" in rkeys else ""
    if not stored_uid and site == "twitter":
        stored_uid = extract_twitter_user_id_from_cookies(cookies)
    elif not stored_uid and cfg.get("user-id"):
        stored_uid = normalize_twitter_account_id(cfg.get("user-id"))
    stored_handle = normalize_twitter_handle(row["account_handle"]) if "account_handle" in rkeys else ""

    pid = int(row["id"])
    is_def = bool(row["is_default"])
    raw_archive = str(row["archive_name"] or "")
    eff_archive = resolve_profile_archive_name(
        {"id": pid, "site": site, "is_default": is_def, "archive_name": raw_archive}
    )

    return {
        "id": pid,
        "site": site,
        "name": str(row["name"] or "默认档案"),
        "is_default": is_def,
        "config": cfg,
        "cookie_count": len(cookies),
        "cookie_keys": list(cookies.keys()),
        "has_password": bool(cfg.get("password")),
        "has_api_key": bool(cfg.get("api-key")),
        "has_refresh_token": bool(cfg.get("refresh-token")),
        "username": str(cfg.get("username", "") or ""),
        "user_id": str(cfg.get("user-id", "") or ""),
        "browser": str(cfg.get("browser", "") or ""),
        "user_agent": str(cfg.get("user-agent", "") or ""),
        "skip": str(cfg.get("skip", "") or ""),
        "filename": str(cfg.get("filename", "") or ""),
        "site_options": site_options,
        "extra_config": extra_keys,
        "auth_fields": auth_fields,
        "has_credentials": bool(len(cookies) > 0 or {a["key"] for a in auth_fields} & {"password", "api-key", "username", "refresh-token"}),
        "postprocess_enabled": pp_cfg["enabled"],
        "postprocess_config": pp_cfg,
        "postprocess_preview": pp_preview,
        "icon_config": icon_cfg,
        "archive_name": raw_archive,
        "effective_archive_name": eff_archive,
        "account_id": stored_uid,
        "account_handle": stored_handle,
        "notes": str(row["notes"] or ""),
        "schema": schema,
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def ensure_site_profiles_migrated(db: Database) -> int:
    """Idempotently seed site_profiles rows from legacy global_config_json if table is empty."""
    with db.session() as conn:
        existing_cnt = int(conn.execute("SELECT COUNT(*) FROM site_profiles").fetchone()[0])
    if existing_cnt > 0 and db.get_setting("site_profiles_migrated") == "1":
        return 0
    if existing_cnt > 0:
        db.set_setting("site_profiles_migrated", "1")
        return 0

    conf = load_global_config(db)
    extractor = conf.get("extractor", {}) if isinstance(conf.get("extractor"), dict) else {}
    settings = get_app_settings(db)
    pp_map = get_postprocess_site_configs(db, settings["postprocess_default_sites"])
    icon_map = get_site_icon_configs(db)
    now = utc_now_iso()
    created = 0

    with db.session() as conn:
        if int(conn.execute("SELECT COUNT(*) FROM site_profiles").fetchone()[0]) == 0:
            for raw_site, raw_cfg in extractor.items():
                if not isinstance(raw_cfg, dict):
                    continue
                site = str(raw_site).strip().lower()
                if not site:
                    continue
                pp_cfg = _normalize_site_pp_cfg(
                    pp_map.get(site),
                    enabled_default=(site in settings["postprocess_default_sites"]),
                )
                ic_cfg = icon_map.get(site) or {}
                uid = extract_twitter_user_id_from_cookies(raw_cfg.get("cookies")) if site == "twitter" else ""
                conn.execute(
                    """
                    INSERT INTO site_profiles (
                        site, name, is_default, config_json, postprocess_json,
                        icon_json, archive_name, account_id, account_handle, notes, created_at, updated_at
                    ) VALUES (?, '默认档案', 1, ?, ?, ?, '', ?, '', '', ?, ?)
                    """,
                    (
                        site,
                        json.dumps(raw_cfg, ensure_ascii=False),
                        json.dumps(pp_cfg, ensure_ascii=False),
                        json.dumps(ic_cfg, ensure_ascii=False),
                        uid,
                        now,
                        now,
                    ),
                )
                created += 1

    db.set_setting("site_profiles_migrated", "1")
    return created


def list_site_profiles(db: Database, *, site: str | None = None) -> list[dict[str, Any]]:
    ensure_site_profiles_migrated(db)
    with db.session() as conn:
        if site is not None:
            rows = conn.execute(
                "SELECT * FROM site_profiles WHERE site = ? ORDER BY is_default DESC, id ASC",
                (site.strip().lower(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM site_profiles ORDER BY site ASC, is_default DESC, id ASC"
            ).fetchall()
    return [_profile_row_to_dict(r) for r in rows]


def get_site_profile(db: Database, profile_id: int) -> dict[str, Any] | None:
    ensure_site_profiles_migrated(db)
    with db.session() as conn:
        row = conn.execute("SELECT * FROM site_profiles WHERE id = ?", (int(profile_id),)).fetchone()
    return _profile_row_to_dict(row) if row is not None else None


def get_default_site_profile(db: Database, site: str) -> dict[str, Any] | None:
    ensure_site_profiles_migrated(db)
    clean_site = site.strip().lower()
    with db.session() as conn:
        row = conn.execute(
            "SELECT * FROM site_profiles WHERE site = ? ORDER BY is_default DESC, id ASC LIMIT 1",
            (clean_site,),
        ).fetchone()
    return _profile_row_to_dict(row) if row is not None else None


def sync_site_profile_to_legacy(db: Database, site: str, *, note: str = "") -> None:
    """Keep global_config_json / postprocess_site_configs / site_icon_configs mirrored to default profile."""
    clean_site = site.strip().lower()
    if not clean_site:
        return
    default_prof = get_default_site_profile(db, clean_site)

    conf = load_global_config(db)
    extractor = conf.setdefault("extractor", {})
    settings = get_app_settings(db)
    pp_cfgs = get_postprocess_site_configs(db, settings["postprocess_default_sites"])
    icon_cfgs = get_site_icon_configs(db)

    if default_prof is None:
        extractor.pop(clean_site, None)
        pp_cfgs.pop(clean_site, None)
        icon_cfgs.pop(clean_site, None)
    else:
        extractor[clean_site] = copy.deepcopy(default_prof["config"])
        pp_cfgs[clean_site] = copy.deepcopy(default_prof["postprocess_config"])
        if default_prof["icon_config"]:
            icon_cfgs[clean_site] = copy.deepcopy(default_prof["icon_config"])
        else:
            icon_cfgs.pop(clean_site, None)

    save_global_config(db, conf, note=note or f"同步站点档案 {clean_site}")
    save_postprocess_site_configs(db, pp_cfgs)
    save_site_icon_configs(db, icon_cfgs)


def sync_legacy_site_to_default_profile(db: Database, site: str) -> dict[str, Any] | None:
    """Mirror legacy global_config_json changes for a single site into its default site_profiles row."""
    ensure_site_profiles_migrated(db)
    clean_site = site.strip().lower()
    conf = load_global_config(db)
    extractor = conf.get("extractor", {}) if isinstance(conf.get("extractor"), dict) else {}
    site_cfg = extractor.get(clean_site)
    settings = get_app_settings(db)
    pp_cfgs = get_postprocess_site_configs(db, settings["postprocess_default_sites"])
    icon_cfgs = get_site_icon_configs(db)
    existing = get_default_site_profile(db, clean_site)

    if not isinstance(site_cfg, dict):
        # B-M8: the site is gone from the raw JSON (edited out, or an older snapshot restored).
        # Keep the profile row so its liked-tweet history and icon survive; only empty its
        # extractor config so it matches the raw JSON. Re-adding the site fills it again.
        if existing is not None and existing.get("config"):
            with db.session() as conn:
                conn.execute(
                    "UPDATE site_profiles SET config_json = '{}', updated_at = ? WHERE id = ?",
                    (utc_now_iso(), existing["id"]),
                )
        return None

    pp_cfg = pp_cfgs.get(
        clean_site,
        _normalize_site_pp_cfg({}, enabled_default=(clean_site in settings["postprocess_default_sites"])),
    )
    ic_cfg = icon_cfgs.get(clean_site) or {}
    now = utc_now_iso()
    if existing is None:
        with db.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO site_profiles (
                    site, name, is_default, config_json, postprocess_json,
                    icon_json, archive_name, notes, created_at, updated_at
                ) VALUES (?, '默认档案', 1, ?, ?, ?, '', '', ?, ?)
                """,
                (
                    clean_site,
                    json.dumps(site_cfg, ensure_ascii=False),
                    json.dumps(pp_cfg, ensure_ascii=False),
                    json.dumps(ic_cfg, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            pid = int(cur.lastrowid)
        return get_site_profile(db, pid)

    with db.session() as conn:
        conn.execute(
            """
            UPDATE site_profiles
            SET config_json = ?, postprocess_json = ?, icon_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                json.dumps(site_cfg, ensure_ascii=False),
                json.dumps(pp_cfg, ensure_ascii=False),
                json.dumps(ic_cfg, ensure_ascii=False),
                now,
                existing["id"],
            ),
        )
    return get_site_profile(db, existing["id"])


def sync_all_legacy_sites_to_profiles(db: Database) -> None:
    """Reconcile all extractor[site] entries from raw global config into default site_profiles."""
    ensure_site_profiles_migrated(db)
    conf = load_global_config(db)
    extractor = conf.get("extractor", {}) if isinstance(conf.get("extractor"), dict) else {}
    legacy_sites = {str(k).strip().lower() for k, v in extractor.items() if isinstance(v, dict) and str(k).strip()}
    for s in sorted(legacy_sites):
        sync_legacy_site_to_default_profile(db, s)
    # Default profiles whose site disappeared from the raw JSON are kept with an empty config
    # instead of being deleted (B-M8): deleting also dropped twitter_profile_liked_ids.
    for prof in list_site_profiles(db):
        if prof["is_default"] and prof["site"] not in legacy_sites:
            sync_legacy_site_to_default_profile(db, prof["site"])


def create_site_profile(
    db: Database,
    *,
    site: str,
    name: str = "",
    is_default: bool | None = None,
    config: dict[str, Any] | None = None,
    postprocess_config: dict[str, Any] | None = None,
    icon_config: dict[str, Any] | None = None,
    archive_name: str = "",
    account_id: str = "",
    account_handle: str = "",
    notes: str = "",
    sync_legacy: bool = True,
) -> dict[str, Any]:
    ensure_site_profiles_migrated(db)
    clean_site = site.strip().lower()
    if not clean_site:
        raise ValueError("站点标识不能为空")
    safe_archive = validate_archive_name(archive_name)

    existing = list_site_profiles(db, site=clean_site)
    make_default = (len(existing) == 0) if is_default is None else bool(is_default)
    prof_name = name.strip() or ("默认档案" if len(existing) == 0 else f"档案 #{len(existing) + 1}")

    cfg_obj = copy.deepcopy(config) if isinstance(config, dict) else {}
    pp_obj = _normalize_site_pp_cfg(postprocess_config) if postprocess_config is not None else _normalize_site_pp_cfg({}, enabled_default=(clean_site == "twitter" and len(existing) == 0))
    ic_obj = _normalize_site_icon_cfg(icon_config) if isinstance(icon_config, dict) else {}
    clean_uid = normalize_twitter_account_id(account_id)
    if not clean_uid and clean_site == "twitter":
        clean_uid = extract_twitter_user_id_from_cookies(cfg_obj.get("cookies"))
    clean_handle = normalize_twitter_handle(account_handle)
    now = utc_now_iso()

    with db.session() as conn:
        if make_default:
            conn.execute("UPDATE site_profiles SET is_default = 0 WHERE site = ?", (clean_site,))
        cur = conn.execute(
            """
            INSERT INTO site_profiles (
                site, name, is_default, config_json, postprocess_json,
                icon_json, archive_name, account_id, account_handle, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_site,
                prof_name,
                1 if make_default else 0,
                json.dumps(cfg_obj, ensure_ascii=False),
                json.dumps(pp_obj, ensure_ascii=False),
                json.dumps(ic_obj, ensure_ascii=False),
                safe_archive,
                clean_uid,
                clean_handle,
                notes.strip(),
                now,
                now,
            ),
        )
        new_id = int(cur.lastrowid)
        if not safe_archive and len(existing) > 0:
            isolated_name = f"archive-{clean_site}-{new_id}.sqlite3"
            conn.execute("UPDATE site_profiles SET archive_name = ? WHERE id = ?", (isolated_name, new_id))

    if sync_legacy and make_default:
        sync_site_profile_to_legacy(db, clean_site, note=f"新增站点档案 {clean_site}:{prof_name}")
    prof = get_site_profile(db, new_id)
    assert prof is not None
    return prof


def update_site_profile(
    db: Database,
    profile_id: int,
    *,
    name: str | None = None,
    is_default: bool | None = None,
    config: dict[str, Any] | None = None,
    postprocess_config: dict[str, Any] | None = None,
    icon_config: Any = ...,
    archive_name: str | None = None,
    account_id: str | None = None,
    account_handle: str | None = None,
    notes: str | None = None,
    sync_legacy: bool = True,
) -> dict[str, Any] | None:
    cur_prof = get_site_profile(db, profile_id)
    if cur_prof is None:
        return None
    site = cur_prof["site"]
    next_name = name.strip() if name is not None and name.strip() else cur_prof["name"]
    next_cfg = copy.deepcopy(config) if config is not None else cur_prof["config"]
    next_pp = _normalize_site_pp_cfg(postprocess_config) if postprocess_config is not None else cur_prof["postprocess_config"]
    next_archive = validate_archive_name(archive_name) if archive_name is not None else cur_prof["archive_name"]
    next_notes = notes.strip() if notes is not None else cur_prof["notes"]

    cookies_twid = extract_twitter_user_id_from_cookies(next_cfg.get("cookies")) if site == "twitter" else ""
    cookies_changed = config is not None and next_cfg.get("cookies") != cur_prof["config"].get("cookies")
    if account_id is not None:
        if account_id.strip():
            next_uid = normalize_twitter_account_id(account_id)
        elif cookies_changed and cookies_twid:
            next_uid = cookies_twid
        else:
            next_uid = ""
    else:
        cur_uid = str(cur_prof.get("account_id") or "")
        next_uid = cookies_twid if (site == "twitter" and cookies_twid and (cookies_changed or not cur_uid)) else cur_uid

    next_handle = normalize_twitter_handle(account_handle) if account_handle is not None else str(cur_prof.get("account_handle") or "")

    prev_icon = cur_prof["icon_config"] or {}
    prev_file = prev_icon.get("file", "") if isinstance(prev_icon, dict) else ""
    if icon_config is ...:
        next_ic = copy.deepcopy(prev_icon)
    elif icon_config is None:
        next_ic = {}
        if prev_file:
            delete_site_icon_file(prev_file)
    else:
        next_ic = _normalize_site_icon_cfg(icon_config)
        if next_ic["provider"] == "auto" and not next_ic["slug"] and next_ic["variant"] in ("auto", "normal"):
            next_ic = {}
        if prev_file and next_ic.get("file") != prev_file:
            delete_site_icon_file(prev_file)

    siblings = list_site_profiles(db, site=site)
    next_default = cur_prof["is_default"] if is_default is None else bool(is_default)
    if not next_default and len(siblings) <= 1:
        next_default = True

    now = utc_now_iso()
    with db.session() as conn:
        if next_default:
            conn.execute("UPDATE site_profiles SET is_default = 0 WHERE site = ? AND id != ?", (site, int(profile_id)))
        conn.execute(
            """
            UPDATE site_profiles
            SET name = ?, is_default = ?, config_json = ?, postprocess_json = ?,
                icon_json = ?, archive_name = ?, account_id = ?, account_handle = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                next_name,
                1 if next_default else 0,
                json.dumps(next_cfg, ensure_ascii=False),
                json.dumps(next_pp, ensure_ascii=False),
                json.dumps(next_ic, ensure_ascii=False),
                next_archive,
                next_uid,
                next_handle,
                next_notes,
                now,
                int(profile_id),
            ),
        )
        # Ensure at least one default exists if caller unchecked is_default on a multi-profile site
        if not next_default:
            has_def = conn.execute(
                "SELECT id FROM site_profiles WHERE site = ? AND is_default = 1 LIMIT 1",
                (site,),
            ).fetchone()
            if has_def is None:
                fallback = conn.execute(
                    "SELECT id FROM site_profiles WHERE site = ? AND id != ? ORDER BY id ASC LIMIT 1",
                    (site, int(profile_id)),
                ).fetchone()
                if fallback is not None:
                    conn.execute("UPDATE site_profiles SET is_default = 1 WHERE id = ?", (int(fallback["id"]),))

    if sync_legacy:
        sync_site_profile_to_legacy(db, site, note=f"更新站点档案 {site}:{next_name}")
    return get_site_profile(db, profile_id)


def delete_site_profile(db: Database, profile_id: int, *, sync_legacy: bool = True) -> bool:
    cur_prof = get_site_profile(db, profile_id)
    if cur_prof is None:
        return False
    site = cur_prof["site"]
    prev_file = (cur_prof["icon_config"] or {}).get("file", "") if isinstance(cur_prof["icon_config"], dict) else ""
    if prev_file:
        delete_site_icon_file(prev_file)

    with db.session() as conn:
        conn.execute("DELETE FROM twitter_profile_liked_ids WHERE profile_id = ?", (int(profile_id),))
        conn.execute("DELETE FROM site_profiles WHERE id = ?", (int(profile_id),))
        if cur_prof["is_default"]:
            nxt = conn.execute(
                "SELECT id FROM site_profiles WHERE site = ? ORDER BY id ASC LIMIT 1",
                (site,),
            ).fetchone()
            if nxt is not None:
                conn.execute("UPDATE site_profiles SET is_default = 1 WHERE id = ?", (int(nxt["id"]),))

    if sync_legacy:
        sync_site_profile_to_legacy(db, site, note=f"删除站点档案 {site}:{cur_prof['name']}")
    return True


def resolve_profiles_for_run(
    db: Database,
    selected_map: dict[str, int] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build {site: resolved_profile_dict} using task-bound profile IDs or each site's default."""
    all_profiles = list_site_profiles(db)
    by_id = {p["id"]: p for p in all_profiles}
    defaults_by_site: dict[str, dict[str, Any]] = {}
    for p in all_profiles:
        if p["site"] not in defaults_by_site or p["is_default"]:
            defaults_by_site[p["site"]] = p

    resolved = dict(defaults_by_site)
    if isinstance(selected_map, dict):
        for raw_site, raw_pid in selected_map.items():
            site = str(raw_site or "").strip().lower()
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                continue
            prof = by_id.get(pid)
            if prof is not None and (not site or prof["site"] == site):
                resolved[prof["site"]] = prof
    return resolved
