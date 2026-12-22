"""Per-profile Twitter/X liked Tweet ID aggregation, account matching, and Tampermonkey v2.0 sync."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from app.config_manager import get_download_dir, resolve_archive_path, validate_safe_subdir
from app.db import Database, get_data_dir, utc_now_iso
from app.site_profiles import (
    extract_twitter_user_id_from_cookies,
    get_default_site_profile,
    get_site_profile,
    list_site_profiles,
    normalize_twitter_account_id,
    normalize_twitter_handle,
    resolve_profile_archive_name,
)

SYNC_TOKEN_SETTING_KEY = "twitter_sync_token"

# [0-9], not \d: \d also matches full-width and other Unicode digits, and such an ID breaks the
# ASCII-only ETag computation for the whole profile (B-M10).
TWEET_ID_RE = re.compile(r"^[0-9]{5,25}$")
ARCHIVE_TWITTER_RE = re.compile(r"^twitter[_-]?([0-9]{10,25})(?:_|$)")
# gallery-dl's default Twitter filename is `{tweet_id}_{num}.{extension}`.
# Also accept the project's established `[date] <tweet_id>_p<num>` format.
# Anchoring the ID at the start avoids treating arbitrary numeric filename fields as IDs.
DISK_TWEET_ID_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*)?([0-9]{15,20})_(?:p)?[0-9]{1,3}(?=\.|\s|$)"
)
LIKE_JS_PREFIX_RE = re.compile(r"^\s*window\.YTD\.[^=]*=\s*", re.IGNORECASE)
STATUS_URL_RE = re.compile(r"/status/([0-9]{5,25})")
JSON_TWEET_ID_RE = re.compile(r'"tweetId"\s*:\s*"([0-9]{5,25})"')


def get_archive_sqlite_path() -> Path:
    """Return path to default gallery-dl SQLite archive database."""
    return get_data_dir() / "archive.sqlite3"


def get_or_create_sync_token(db: Database) -> str:
    """Return existing Twitter sync token or generate and persist a new one."""
    token = (db.get_setting(SYNC_TOKEN_SETTING_KEY) or "").strip()
    if token:
        return token
    token = secrets.token_urlsafe(24)
    db.set_setting(SYNC_TOKEN_SETTING_KEY, token)
    return token


def rotate_sync_token(db: Database) -> str:
    """Generate and persist a new Twitter sync token."""
    token = secrets.token_urlsafe(24)
    db.set_setting(SYNC_TOKEN_SETTING_KEY, token)
    return token


def verify_sync_token(db: Database, token: str | None) -> bool:
    """Verify sync bearer token using constant-time comparison."""
    candidate = (token or "").strip()
    expected = (db.get_setting(SYNC_TOKEN_SETTING_KEY) or "").strip()
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate, expected)


def ensure_twitter_likes_migrated(db: Database) -> int:
    """Migrate legacy single-table twitter_liked_ids into per-profile storage."""
    def_tw = get_default_site_profile(db, "twitter")
    target_pid = int(def_tw["id"]) if def_tw is not None else 0
    if db.get_setting("twitter_likes_migrated") == "1" and target_pid > 0:
        return 0

    moved = 0
    with db.session() as conn:
        prof_cnt = int(conn.execute("SELECT COUNT(*) FROM twitter_profile_liked_ids").fetchone()[0])
        if prof_cnt == 0:
            legacy_rows = conn.execute("SELECT tweet_id, source, created_at FROM twitter_liked_ids").fetchall()
            if legacy_rows:
                before = conn.total_changes
                conn.executemany(
                    "INSERT OR IGNORE INTO twitter_profile_liked_ids (profile_id, tweet_id, source, created_at) VALUES (?, ?, ?, ?)",
                    [(target_pid, str(r["tweet_id"]), str(r["source"]), str(r["created_at"])) for r in legacy_rows],
                )
                moved += conn.total_changes - before

        if target_pid > 0:
            zero_rows = conn.execute(
                "SELECT tweet_id, source, created_at FROM twitter_profile_liked_ids WHERE profile_id = 0"
            ).fetchall()
            if zero_rows:
                before = conn.total_changes
                conn.executemany(
                    "INSERT OR IGNORE INTO twitter_profile_liked_ids (profile_id, tweet_id, source, created_at) VALUES (?, ?, ?, ?)",
                    [(target_pid, str(r["tweet_id"]), str(r["source"]), str(r["created_at"])) for r in zero_rows],
                )
                moved += conn.total_changes - before
                conn.execute("DELETE FROM twitter_profile_liked_ids WHERE profile_id = 0")

    if target_pid > 0:
        db.set_setting("twitter_likes_migrated", "1")
    return moved


def _resolve_target_twitter_profile_id(db: Database, profile_id: int | None = None) -> int:
    ensure_twitter_likes_migrated(db)
    if profile_id is not None:
        pid = int(profile_id)
        if pid > 0:
            prof = get_site_profile(db, pid)
            if prof is None or prof["site"] != "twitter":
                raise ValueError(f"Twitter 配置档案不存在: #{pid}")
        return pid
    def_tw = get_default_site_profile(db, "twitter")
    return int(def_tw["id"]) if def_tw is not None else 0


def match_twitter_profile_by_account(
    db: Database,
    *,
    account_id: str = "",
    account_handle: str = "",
    profile_id: int | None = None,
) -> dict[str, Any] | None:
    """Match a logged-in X/Twitter web account strictly against stored server Twitter profiles."""
    uid = normalize_twitter_account_id(account_id)
    handle = normalize_twitter_handle(account_handle)
    if not uid and not handle:
        return None

    profiles = list_site_profiles(db, site="twitter")
    matched: dict[str, Any] | None = None

    if uid:
        for p in profiles:
            p_uid = normalize_twitter_account_id(p.get("account_id")) or extract_twitter_user_id_from_cookies(
                (p.get("config") or {}).get("cookies")
            )
            if p_uid and p_uid == uid:
                matched = p
                break

    if matched is None and handle:
        for p in profiles:
            p_handle = normalize_twitter_handle(p.get("account_handle"))
            if p_handle and p_handle == handle:
                matched = p
                break

    if matched is None:
        return None
    if profile_id is not None and int(matched["id"]) != int(profile_id):
        return None
    return matched


def read_twitter_ids_from_archive(archive_path: Path | None = None) -> set[str]:
    """Read Twitter tweet IDs stored in a gallery-dl SQLite archive database."""
    path = archive_path if archive_path is not None else get_archive_sqlite_path()
    if not path.is_file():
        return set()
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        rows = conn.execute(
            "SELECT entry FROM archive WHERE entry >= 'twitter' AND entry < 'twittes'"
        ).fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError(f"无法读取 Twitter archive 数据库 {path}: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()

    ids: set[str] = set()
    for (entry,) in rows:
        m = ARCHIVE_TWITTER_RE.match(str(entry or ""))
        if m:
            ids.add(m.group(1))
    return ids


def scan_twitter_disk_dir(
    db: Database,
    download_dir: Path | None = None,
    *,
    profile_id: int | None = None,
    subdir: str = "",
) -> dict[str, int]:
    """Scan local Twitter download directory filenames and store tweet IDs for the target profile."""
    target_pid = _resolve_target_twitter_profile_id(db, profile_id)
    base = download_dir if download_dir is not None else get_download_dir()
    clean_sub = validate_safe_subdir(subdir) if subdir.strip() else ""
    tw_dir = (base / clean_sub) if clean_sub else (base / "twitter")
    if not tw_dir.is_dir():
        return {"profile_id": target_pid, "scanned_files": 0, "found_ids": 0, "inserted": 0}

    scanned_files = 0
    found_ids: set[str] = set()
    for root, _dirs, files in os.walk(tw_dir):
        _ = root
        for fname in files:
            scanned_files += 1
            match = DISK_TWEET_ID_RE.match(fname)
            if match:
                found_ids.add(match.group(1))

    if not found_ids:
        return {"profile_id": target_pid, "scanned_files": scanned_files, "found_ids": 0, "inserted": 0}

    now = utc_now_iso()
    with db.session() as conn:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO twitter_profile_liked_ids (profile_id, tweet_id, source, created_at) VALUES (?, ?, 'disk', ?)",
            [(target_pid, tid, now) for tid in sorted(found_ids)],
        )
        inserted = conn.total_changes - before

    return {"profile_id": target_pid, "scanned_files": scanned_files, "found_ids": len(found_ids), "inserted": inserted}


def parse_like_js_content(text: str) -> set[str]:
    """Extract tweet IDs from X official like.js, JSON, status URLs, or plain ID lists."""
    stripped = text.strip()
    if not stripped:
        return set()

    ids: set[str] = set()
    cleaned = LIKE_JS_PREFIX_RE.sub("", stripped, count=1).rstrip("; \t\r\n")
    if cleaned.startswith("[") or cleaned.startswith("{"):
        try:
            data = json.loads(cleaned)
            items = data if isinstance(data, list) else [data]
            for item in items:
                if not isinstance(item, dict):
                    continue
                candidate = None
                if isinstance(item.get("like"), dict):
                    candidate = item["like"].get("tweetId")
                elif "tweetId" in item:
                    candidate = item.get("tweetId")
                elif "id" in item:
                    candidate = item.get("id")
                if candidate is not None:
                    s = str(candidate).strip()
                    if TWEET_ID_RE.match(s):
                        ids.add(s)
            if ids:
                return ids
        except json.JSONDecodeError:
            pass

    for m in JSON_TWEET_ID_RE.finditer(text):
        ids.add(m.group(1))
    for m in STATUS_URL_RE.finditer(text):
        ids.add(m.group(1))
    for ln in text.splitlines():
        tok = ln.strip()
        if re.fullmatch(r"[0-9]{10,25}", tok):
            ids.add(tok)
    return ids


def import_like_js(db: Database, text: str, *, profile_id: int | None = None) -> dict[str, int]:
    """Parse X archive like.js (or URL/ID text) and insert tweet IDs for a profile."""
    target_pid = _resolve_target_twitter_profile_id(db, profile_id)
    ids = parse_like_js_content(text)
    if not ids:
        raise ValueError("未从文件中解析出任何有效的 Tweet ID")

    now = utc_now_iso()
    with db.session() as conn:
        before = conn.total_changes
        conn.executemany(
            "INSERT OR IGNORE INTO twitter_profile_liked_ids (profile_id, tweet_id, source, created_at) VALUES (?, ?, 'archive_js', ?)",
            [(target_pid, tid, now) for tid in sorted(ids)],
        )
        inserted = conn.total_changes - before

    return {"profile_id": target_pid, "parsed": len(ids), "inserted": inserted}


def update_browser_ids(
    db: Database,
    add_ids: list[str] | None = None,
    remove_ids: list[str] | None = None,
    source: str = "browser",
    *,
    profile_id: int | None = None,
) -> dict[str, int]:
    """Record or remove live browser-side liked tweet IDs for a specific profile."""
    target_pid = _resolve_target_twitter_profile_id(db, profile_id)
    clean_source = source if source in ("browser", "archive_js", "disk") else "browser"
    to_add = sorted({str(x).strip() for x in (add_ids or []) if TWEET_ID_RE.match(str(x).strip())})
    to_remove = sorted({str(x).strip() for x in (remove_ids or []) if TWEET_ID_RE.match(str(x).strip())})
    now = utc_now_iso()
    added = 0
    removed = 0
    with db.session() as conn:
        if to_add:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO twitter_profile_liked_ids (profile_id, tweet_id, source, created_at) VALUES (?, ?, ?, ?)",
                [(target_pid, tid, clean_source, now) for tid in to_add],
            )
            added = conn.total_changes - before
        if to_remove:
            before = conn.total_changes
            conn.executemany(
                "DELETE FROM twitter_profile_liked_ids WHERE profile_id = ? AND tweet_id = ? AND source = 'browser'",
                [(target_pid, tid) for tid in to_remove],
            )
            removed = conn.total_changes - before
    return {"profile_id": target_pid, "added": added, "removed": removed}


def _compute_etag(sorted_ids: list[str], scope_ids: list[int] | None = None) -> str:
    h = hashlib.sha256()
    if scope_ids is not None:
        h.update(("scope:" + ",".join(str(x) for x in scope_ids) + "\n").encode("ascii"))
    for tid in sorted_ids:
        # utf-8 gives the same bytes for ASCII IDs; it only stops a non-ASCII row stored before
        # the B-M10 fix from making the endpoint fail with 500.
        h.update(tid.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()[:16]


def get_twitter_profile_summary(
    db: Database,
    profile: dict[str, Any],
    *,
    archive_path: Path | None = None,
    include_ids: bool = False,
) -> dict[str, Any]:
    """Return isolated tweet ID statistics (and optional IDs) for a single Twitter profile."""
    ensure_twitter_likes_migrated(db)
    pid = int(profile["id"])
    arch_name = resolve_profile_archive_name(profile)
    eff_archive = archive_path if archive_path is not None else Path(resolve_archive_path(arch_name))
    archive_ids = read_twitter_ids_from_archive(eff_archive)

    source_counts = {
        "archive_sqlite": len(archive_ids),
        "disk": 0,
        "archive_js": 0,
        "browser": 0,
    }
    db_ids: set[str] = set()
    with db.session() as conn:
        rows = conn.execute(
            "SELECT tweet_id, source FROM twitter_profile_liked_ids WHERE profile_id = ?",
            (pid,),
        ).fetchall()
    for row in rows:
        tid = str(row["tweet_id"])
        src = str(row["source"])
        db_ids.add(tid)
        if src in source_counts:
            source_counts[src] += 1

    all_ids = sorted(archive_ids | db_ids)
    uid = normalize_twitter_account_id(profile.get("account_id")) or extract_twitter_user_id_from_cookies(
        (profile.get("config") or {}).get("cookies")
    )
    handle = normalize_twitter_handle(profile.get("account_handle"))
    out: dict[str, Any] = {
        "id": pid,
        "name": profile["name"],
        "is_default": bool(profile.get("is_default")),
        "archive_name": arch_name,
        "account_id": uid,
        "account_handle": handle,
        "identity_ready": bool(uid or handle),
        "count": len(all_ids),
        "etag": _compute_etag(all_ids, [pid]),
        "sources": source_counts,
    }
    if include_ids:
        out["ids"] = all_ids
    return out


def get_twitter_sync_overview(db: Database) -> dict[str, Any]:
    """Return secret-free per-profile stats plus aggregate totals for the sync settings page."""
    ensure_twitter_likes_migrated(db)
    tw_profiles = list_site_profiles(db, site="twitter")
    profile_summaries = [get_twitter_profile_summary(db, p, include_ids=False) for p in tw_profiles]
    agg = get_twitter_ids_payload(db, include_ids=False)
    return {
        "profiles": profile_summaries,
        "count": agg["count"],
        "etag": agg["etag"],
        "sources": agg["sources"],
    }


def get_twitter_ids_payload(
    db: Database,
    archive_path: Path | None = None,
    include_ids: bool = True,
    *,
    profile_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Collect Twitter tweet IDs scoped to requested profile IDs (or legacy default / union)."""
    ensure_twitter_likes_migrated(db)
    tw_profiles = list_site_profiles(db, site="twitter")

    # Legacy single-archive explicit override used in unit tests & callers with explicit Path
    if profile_ids is None and archive_path is not None:
        def_tw = get_default_site_profile(db, "twitter")
        target_pid = int(def_tw["id"]) if def_tw is not None else 0
        archive_ids = read_twitter_ids_from_archive(archive_path)
        source_counts = {
            "archive_sqlite": len(archive_ids),
            "disk": 0,
            "archive_js": 0,
            "browser": 0,
        }
        db_ids: set[str] = set()
        with db.session() as conn:
            rows = conn.execute(
                "SELECT tweet_id, source FROM twitter_profile_liked_ids WHERE profile_id = ?",
                (target_pid,),
            ).fetchall()
        for row in rows:
            tid = str(row["tweet_id"])
            src = str(row["source"])
            db_ids.add(tid)
            if src in source_counts:
                source_counts[src] += 1
        all_ids = sorted(archive_ids | db_ids)
        out: dict[str, Any] = {
            "count": len(all_ids),
            "etag": _compute_etag(all_ids),
            "sources": source_counts,
        }
        if include_ids:
            out["ids"] = all_ids
        return out

    # Profile-scoped aggregation
    by_id = {int(p["id"]): p for p in tw_profiles}
    if profile_ids is not None:
        clean_pids = sorted({int(pid) for pid in profile_ids if int(pid) in by_id})
        selected_profiles = [by_id[pid] for pid in clean_pids]
        scope_for_etag: list[int] | None = clean_pids
    else:
        selected_profiles = tw_profiles
        clean_pids = [int(p["id"]) for p in selected_profiles]
        scope_for_etag = None

    archive_ids: set[str] = set()
    seen_archive_files: set[Path] = set()
    if selected_profiles:
        for p in selected_profiles:
            ap = Path(resolve_archive_path(resolve_profile_archive_name(p)))
            if ap not in seen_archive_files:
                seen_archive_files.add(ap)
                archive_ids |= read_twitter_ids_from_archive(ap)
        target_pids = clean_pids
    elif profile_ids is None:
        # No Twitter profile configured yet: read legacy default archive + profile_id=0 rows
        archive_ids = read_twitter_ids_from_archive(get_archive_sqlite_path())
        target_pids = [0]
    else:
        target_pids = []

    source_counts = {
        "archive_sqlite": len(archive_ids),
        "disk": 0,
        "archive_js": 0,
        "browser": 0,
    }
    db_ids: set[str] = set()
    seen_db_pairs: set[tuple[str, str]] = set()
    if target_pids:
        placeholders = ",".join("?" for _ in target_pids)
        with db.session() as conn:
            rows = conn.execute(
                f"SELECT tweet_id, source FROM twitter_profile_liked_ids WHERE profile_id IN ({placeholders})",
                tuple(target_pids),
            ).fetchall()
        for row in rows:
            tid = str(row["tweet_id"])
            src = str(row["source"])
            db_ids.add(tid)
            if (tid, src) not in seen_db_pairs and src in source_counts:
                seen_db_pairs.add((tid, src))
                source_counts[src] += 1

    all_ids = sorted(archive_ids | db_ids)
    out = {
        "count": len(all_ids),
        "etag": _compute_etag(all_ids, scope_for_etag),
        "sources": source_counts,
        "profile_ids": clean_pids,
    }
    if include_ids:
        out["ids"] = all_ids
    return out


def render_userscript(server_url: str, token: str, connect_host: str = "") -> str:
    """Render Tampermonkey v2.0 userscript supporting per-profile selection & strict account check."""
    server_clean = server_url.strip().rstrip("/")
    connect_lines = ""
    if connect_host.strip():
        connect_lines += f"// @connect      {connect_host.strip()}\n"
    connect_lines += "// @connect      *"

    server_js = json.dumps(server_clean)
    token_js = json.dumps(token.strip())

    return f"""// ==UserScript==
// @name         gallery-dl-manager X 永久红心同步
// @namespace    gallery-dl-manager
// @version      2.1.0
// @description  支持多 Twitter 凭据隔离同步、勾选显示的凭据点赞记录，适配 X 新旧两版网页端 DOM，并严格校验当前登录 X 账号后才回传点赞
// @match        https://x.com/*
// @match        https://twitter.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @grant        GM_addStyle
{connect_lines}
// @run-at       document-idle
// ==/UserScript==

(function () {{
  "use strict";

  const DEFAULT_SERVER = {server_js};
  const DEFAULT_TOKEN = {token_js};
  const DB_NAME = "gdlm_x_permanent_likes";
  const STORE_NAME = "ids";
  const SYNC_INTERVAL_MS = 30 * 60 * 1000;
  const SOLID_HEART_PATH = "M20.884 13.19c-1.351 2.48-4.001 5.12-8.379 7.67l-.503.3-.504-.3c-4.379-2.55-7.029-5.19-8.382-7.67-1.36-2.5-1.41-4.86-.514-6.67.887-1.79 2.647-2.91 4.601-3.01 1.651-.09 3.368.56 4.798 2.01 1.429-1.45 3.146-2.1 4.796-2.01 1.954.1 3.714 1.22 4.601 3.01.896 1.81.846 4.17-.514 6.67z";
  const NEW_SOLID_HEART_PATH = "M21.33 13.14c-1.42 2.61-4.2 5.4-8.82 8.09l-.5.29-.51-.3c-4.62-2.68-7.4-5.47-8.83-8.08S1.2 8.05 2.13 6.16a5.7 5.7 0 0 1 4.81-3.15c1.74-.09 3.55.6 5.06 2.15A6.6 6.6 0 0 1 17.06 3a5.7 5.7 0 0 1 4.81 3.15c.94 1.9.89 4.36-.54 6.98";
  const SOLID_HEART_SYMBOL_ID = "gdlm-icon-heart-fill";
  const RESERVED_PATHS = new Set(["home", "explore", "notifications", "messages", "i", "settings", "search", "compose", "bookmarks", "lists", "communities"]);

  GM_addStyle(`
    .gdlm-archived-like,
    [data-testid="like"].gdlm-archived-like {{
      color: rgb(168, 85, 247) !important;
    }}
    .gdlm-archived-like svg,
    [data-testid="like"].gdlm-archived-like svg {{
      color: rgb(168, 85, 247) !important;
      fill: rgb(168, 85, 247) !important;
    }}
    #gdlm-sync-modal-backdrop {{
      position: fixed;
      inset: 0;
      z-index: 2147483647;
      background: rgba(0, 0, 0, 0.58);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    #gdlm-sync-modal {{
      width: min(460px, 100%);
      max-height: 88vh;
      overflow-y: auto;
      background: #16181c;
      color: #e7e9ea;
      border: 1px solid #2f3336;
      border-radius: 14px;
      padding: 18px;
      box-shadow: 0 18px 48px rgba(0, 0, 0, 0.5);
      display: flex;
      flex-direction: column;
      gap: 12px;
      font-size: 13px;
    }}
    #gdlm-sync-modal h2 {{
      margin: 0;
      font-size: 16px;
      font-weight: 700;
    }}
    #gdlm-sync-modal label {{
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 12px;
      color: #8b98a5;
    }}
    #gdlm-sync-modal input[type="text"],
    #gdlm-sync-modal input[type="password"] {{
      width: 100%;
      box-sizing: border-box;
      padding: 7px 10px;
      border-radius: 8px;
      border: 1px solid #38444d;
      background: #0f1419;
      color: #e7e9ea;
      font-size: 13px;
    }}
    .gdlm-box {{
      border: 1px solid #2f3336;
      border-radius: 10px;
      padding: 10px 12px;
      background: #1d2127;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .gdlm-radio-row,
    .gdlm-check-row {{
      display: flex !important;
      flex-direction: row !important;
      align-items: center;
      gap: 8px;
      color: #e7e9ea !important;
      cursor: pointer;
    }}
    .gdlm-actions {{
      display: flex;
      justify-content: flex-end;
      gap: 8px;
      flex-wrap: wrap;
    }}
    .gdlm-btn {{
      border: 1px solid #38444d;
      border-radius: 9999px;
      background: #272c30;
      color: #e7e9ea;
      padding: 6px 14px;
      font-size: 13px;
      cursor: pointer;
    }}
    .gdlm-btn.primary {{
      background: #1d9bf0;
      border-color: #1d9bf0;
      color: #fff;
      font-weight: 600;
    }}
    .gdlm-muted {{
      color: #8b98a5;
      font-size: 12px;
      line-height: 1.4;
    }}
    .gdlm-status-ok {{ color: #00ba7c; }}
    .gdlm-status-warn {{ color: #f4212e; }}
  `);

  const likedSet = new Set();
  let dbPromise = null;
  let rafScheduled = false;
  let serverProfiles = loadCachedProfiles();
  let lastObservedAccountKey = "";
  let syncInFlight = false;

  function loadCachedProfiles() {{
    try {{
      const raw = GM_getValue("server_profiles", "[]");
      const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
      return Array.isArray(parsed) ? parsed : [];
    }} catch {{
      return [];
    }}
  }}

  function saveCachedProfiles(list) {{
    serverProfiles = Array.isArray(list) ? list : [];
    GM_setValue("server_profiles", JSON.stringify(serverProfiles));
  }}

  function getServerUrl() {{
    return String(GM_getValue("server_url", DEFAULT_SERVER) || DEFAULT_SERVER).trim().replace(/\\/+$/, "");
  }}

  function getToken() {{
    return String(GM_getValue("sync_token", DEFAULT_TOKEN) || DEFAULT_TOKEN).trim();
  }}

  function getEnabledMode() {{
    const m = String(GM_getValue("enabled_mode", "current") || "current");
    return m === "custom" ? "custom" : "current";
  }}

  function getCustomProfileIds() {{
    try {{
      const raw = GM_getValue("enabled_profile_ids", "[]");
      const arr = typeof raw === "string" ? JSON.parse(raw) : raw;
      return Array.isArray(arr) ? arr.map((x) => Number(x)).filter((n) => Number.isFinite(n) && n > 0) : [];
    }} catch {{
      return [];
    }}
  }}

  function detectCurrentXAccount() {{
    let accountId = "";
    const m = String(document.cookie || "").match(/(?:^|;\\s*)twid=([^;]+)/);
    if (m && m[1]) {{
      try {{
        const decoded = decodeURIComponent(m[1]).replace(/["']/g, "").trim();
        const uidMatch = decoded.match(/^(?:u=)?(\\d{{1,25}})$/);
        if (uidMatch) accountId = uidMatch[1];
      }} catch {{}}
    }}

    let accountHandle = "";
    const profLink =
      document.querySelector('a[data-testid="AppTabBar_Profile_Link"]') ||
      document.querySelector('svg[data-icon="icon-person"], svg[data-icon="icon-person-fill"]')?.closest("a[href]");
    const href = profLink ? String(profLink.getAttribute("href") || "") : "";
    const hm = href.match(/^\\/([A-Za-z0-9_]{{1,32}})\\/?$/);
    if (hm && !RESERVED_PATHS.has(hm[1].toLowerCase())) {{
      accountHandle = hm[1].toLowerCase();
    }}
    return {{ accountId, accountHandle }};
  }}

  function findMatchedProfile(acc = detectCurrentXAccount()) {{
    if (!Array.isArray(serverProfiles) || !serverProfiles.length) return null;
    if (acc.accountId) {{
      const byUid = serverProfiles.find((p) => String(p.account_id || "") === acc.accountId);
      if (byUid) return byUid;
    }}
    if (acc.accountHandle) {{
      const byHandle = serverProfiles.find((p) => String(p.account_handle || "").toLowerCase() === acc.accountHandle);
      if (byHandle) return byHandle;
    }}
    return null;
  }}

  function getEffectiveProfileIds(acc = detectCurrentXAccount()) {{
    const validIds = new Set(serverProfiles.map((p) => Number(p.id)));
    if (getEnabledMode() === "custom") {{
      return getCustomProfileIds().filter((id) => validIds.has(id));
    }}
    const matched = findMatchedProfile(acc);
    return matched ? [Number(matched.id)] : [];
  }}

  function openDb() {{
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {{
      const req = indexedDB.open(DB_NAME, 1);
      req.onupgradeneeded = () => {{
        const db = req.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) {{
          db.createObjectStore(STORE_NAME);
        }}
      }};
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    }});
    return dbPromise;
  }}

  async function loadAllFromIdb() {{
    try {{
      const db = await openDb();
      return await new Promise((resolve, reject) => {{
        const tx = db.transaction(STORE_NAME, "readonly");
        const req = tx.objectStore(STORE_NAME).getAllKeys();
        req.onsuccess = () => {{
          likedSet.clear();
          for (const k of req.result || []) {{
            likedSet.add(String(k));
          }}
          resolve(likedSet.size);
        }};
        req.onerror = () => reject(req.error);
      }});
    }} catch (err) {{
      console.warn("[gdlm-likes] IndexedDB load failed:", err);
      return 0;
    }}
  }}

  async function putIdsToIdb(ids) {{
    if (!ids || !ids.length) return;
    for (const id of ids) likedSet.add(String(id));
    try {{
      const db = await openDb();
      await new Promise((resolve, reject) => {{
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        for (const id of ids) {{
          store.put(1, String(id));
        }}
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      }});
    }} catch (err) {{
      console.warn("[gdlm-likes] IndexedDB write failed:", err);
    }}
  }}

  async function replaceIdsInIdb(ids) {{
    likedSet.clear();
    const list = Array.isArray(ids) ? ids : [];
    for (const id of list) likedSet.add(String(id));
    try {{
      const db = await openDb();
      await new Promise((resolve, reject) => {{
        const tx = db.transaction(STORE_NAME, "readwrite");
        const store = tx.objectStore(STORE_NAME);
        store.clear();
        for (const id of list) {{
          store.put(1, String(id));
        }}
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
      }});
    }} catch (err) {{
      console.warn("[gdlm-likes] IndexedDB replace failed:", err);
    }}
  }}

  function gmRequest(method, url, headers = {{}}, data = null) {{
    return new Promise((resolve, reject) => {{
      GM_xmlhttpRequest({{
        method,
        url,
        headers,
        data,
        timeout: 25000,
        onload: (resp) => resolve(resp),
        onerror: (err) => reject(err),
        ontimeout: () => reject(new Error("Request timeout")),
      }});
    }});
  }}

  async function fetchServerProfiles() {{
    const server = getServerUrl();
    const token = getToken();
    if (!server || !token) return [];
    const resp = await gmRequest("GET", `${{server}}/api/archive/twitter-profiles`, {{
      Authorization: `Bearer ${{token}}`,
    }});
    if (resp.status < 200 || resp.status >= 300) {{
      throw new Error(`HTTP ${{resp.status}}`);
    }}
    const data = JSON.parse(resp.responseText || "{{}}");
    const list = Array.isArray(data.profiles) ? data.profiles : [];
    saveCachedProfiles(list);
    return list;
  }}

  async function syncFromNas(force = false) {{
    const server = getServerUrl();
    const token = getToken();
    if (!server || !token || syncInFlight) return;
    const acc = detectCurrentXAccount();
    const accKey = `${{acc.accountId}}|${{acc.accountHandle}}`;
    const accountChanged = Boolean(lastObservedAccountKey && lastObservedAccountKey !== accKey);
    lastObservedAccountKey = accKey;

    const lastSync = Number(GM_getValue("last_sync_ts", 0));
    if (!force && !accountChanged && serverProfiles.length > 0 && Date.now() - lastSync < SYNC_INTERVAL_MS) {{
      return;
    }}

    syncInFlight = true;
    try {{
      try {{
        await fetchServerProfiles();
      }} catch (err) {{
        if (force) {{
          alert(`拉取服务器 Twitter 凭据列表失败：${{err?.message || err}}`);
          return;
        }}
      }}

      const targetIds = getEffectiveProfileIds(acc);
      if (!targetIds.length) {{
        // Background sync before account identity is ready (e.g. cold DOM load): never wipe local cache.
        if (!force && getEnabledMode() === "current" && !acc.accountId && !acc.accountHandle) {{
          return;
        }}
        await replaceIdsInIdb([]);
        GM_setValue("last_etag", "");
        GM_setValue("last_sync_ts", Date.now());
        scheduleScan();
        if (force) {{
          const msg = getEnabledMode() === "current"
            ? "当前登录 X 账号未匹配服务器中的 Twitter 凭据，且未勾选其他凭据；当前页面已清空紫心标记。"
            : "当前未勾选任何 Twitter 凭据；已清空紫心标记。";
          alert(msg);
        }}
        return;
      }}

      const headers = {{ Authorization: `Bearer ${{token}}` }};
      const scopeKey = targetIds.join(",");
      const prevScope = String(GM_getValue("last_scope_key", "") || "");
      const etag = (!force && prevScope === scopeKey) ? String(GM_getValue("last_etag", "") || "") : "";
      if (etag) headers["If-None-Match"] = `"${{etag}}"`;

      const resp = await gmRequest(
        "GET",
        `${{server}}/api/archive/twitter-ids?profile_ids=${{encodeURIComponent(scopeKey)}}`,
        headers
      );
      if (resp.status === 304) {{
        GM_setValue("last_sync_ts", Date.now());
        if (force) alert(`与 NAS 数据已是最新（当前共缓存 ${{likedSet.size}} 条推文 ID）`);
        return;
      }}
      if (resp.status < 200 || resp.status >= 300) {{
        console.warn("[gdlm-likes] Sync HTTP", resp.status);
        if (force) alert(`同步失败: HTTP ${{resp.status}}`);
        return;
      }}
      const payload = JSON.parse(resp.responseText || "{{}}");
      const ids = Array.isArray(payload.ids) ? payload.ids : [];
      await replaceIdsInIdb(ids);
      GM_setValue("last_scope_key", scopeKey);
      if (payload.etag) GM_setValue("last_etag", String(payload.etag));
      GM_setValue("last_sync_ts", Date.now());
      scheduleScan();
      if (force) alert(`同步完成！已载入 ${{targetIds.length}} 个凭据共 ${{ids.length}} 条推文 ID`);
    }} catch (err) {{
      console.warn("[gdlm-likes] Sync error:", err);
      if (force) alert(`连接 NAS 失败：${{err?.message || err}}`);
    }} finally {{
      syncInFlight = false;
    }}
  }}

  async function ensureAccountMatched() {{
    const acc = detectCurrentXAccount();
    if (!acc.accountId && !acc.accountHandle) {{
      return {{ acc, matched: null }};
    }}
    let matched = findMatchedProfile(acc);
    if (!matched && !serverProfiles.length) {{
      try {{
        await fetchServerProfiles();
        matched = findMatchedProfile(acc);
      }} catch {{}}
    }}
    return {{ acc, matched }};
  }}

  async function pushBrowserLike(tweetId) {{
    const server = getServerUrl();
    const token = getToken();
    if (!server || !token || !tweetId) return {{ ok: false, reason: "not_configured" }};
    const {{ acc, matched }} = await ensureAccountMatched();
    if (!matched) {{
      console.info("[gdlm-likes] Skip push: logged-in X account does not match any server Twitter profile", acc);
      return {{ ok: false, reason: "account_not_matched" }};
    }}
    try {{
      const resp = await gmRequest(
        "POST",
        `${{server}}/api/archive/twitter-ids`,
        {{
          Authorization: `Bearer ${{token}}`,
          "Content-Type": "application/json",
        }},
        JSON.stringify({{
          add: [tweetId],
          source: "browser",
          profile_id: matched.id,
          account_id: acc.accountId,
          account_handle: acc.accountHandle,
        }})
      );
      if (resp.status >= 200 && resp.status < 300) {{
        const enabledIds = getEffectiveProfileIds(acc);
        if (enabledIds.includes(Number(matched.id))) {{
          await putIdsToIdb([tweetId]);
          scheduleScan();
        }}
        return {{ ok: true, profile: matched }};
      }}
      console.warn("[gdlm-likes] Push rejected HTTP", resp.status, resp.responseText);
      return {{ ok: false, reason: `http_${{resp.status}}` }};
    }} catch (err) {{
      console.warn("[gdlm-likes] Push browser like failed:", err);
      return {{ ok: false, reason: "network" }};
    }}
  }}

  function ensureHeartSymbolSprite() {{
    if (document.getElementById(SOLID_HEART_SYMBOL_ID)) return;
    const host = document.body || document.documentElement;
    if (!host) return;
    const ns = "http://www.w3.org/2000/svg";
    let svg = document.getElementById("gdlm-icon-sprite");
    if (!svg) {{
      svg = document.createElementNS(ns, "svg");
      svg.id = "gdlm-icon-sprite";
      svg.setAttribute("aria-hidden", "true");
      svg.style.cssText = "position:absolute;width:0;height:0;overflow:hidden;pointer-events:none;";
      host.appendChild(svg);
    }}
    const sym = document.createElementNS(ns, "symbol");
    sym.id = SOLID_HEART_SYMBOL_ID;
    sym.setAttribute("viewBox", "0 0 24 24");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("fill-rule", "evenodd");
    path.setAttribute("clip-rule", "evenodd");
    path.setAttribute("d", NEW_SOLID_HEART_PATH);
    sym.appendChild(path);
    svg.appendChild(sym);
  }}

  function getUseHref(useEl) {{
    if (!useEl) return "";
    return String(useEl.getAttribute("href") || useEl.getAttribute("xlink:href") || "");
  }}

  function setUseHref(useEl, val) {{
    if (!useEl) return;
    if (useEl.hasAttribute("href") || !useEl.hasAttribute("xlink:href")) {{
      useEl.setAttribute("href", val);
    }}
    if (useEl.hasAttribute("xlink:href")) {{
      useEl.setAttribute("xlink:href", val);
    }}
  }}

  function classifyHeartButton(btn) {{
    if (!btn) return null;
    const tid = btn.getAttribute("data-testid");
    if (tid === "unlike") return "liked";
    if (tid === "like") return "unliked";

    const useEl = btn.querySelector("svg use");
    const useHref = getUseHref(useEl);
    const svgIcon = btn.querySelector("svg[data-icon]")?.getAttribute("data-icon") || "";
    const isHeartSvg =
      svgIcon === "icon-heart" ||
      svgIcon === "icon-heart-fill" ||
      useHref === "#icon-heart" ||
      useHref === "#icon-heart-fill" ||
      useHref === `#${{SOLID_HEART_SYMBOL_ID}}`;
    if (!isHeartSvg) return null;

    if (
      btn.getAttribute("aria-pressed") === "true" ||
      svgIcon === "icon-heart-fill" ||
      useHref === "#icon-heart-fill"
    ) {{
      return "liked";
    }}
    return "unliked";
  }}

  function findArticleHeartButtons(article) {{
    let likeBtn = null;
    let unlikeBtn = null;

    const legacyUnlike = article.querySelector('[data-testid="unlike"]');
    if (legacyUnlike && legacyUnlike.closest("article") === article) {{
      unlikeBtn = legacyUnlike;
    }}
    const legacyLike = article.querySelector('[data-testid="like"]');
    if (legacyLike && legacyLike.closest("article") === article) {{
      likeBtn = legacyLike;
    }}
    if (unlikeBtn || likeBtn) {{
      return {{ likeBtn, unlikeBtn }};
    }}

    const candidates = article.querySelectorAll('button, [role="button"]');
    for (const btn of candidates) {{
      if (btn.closest("article") !== article) continue;
      const kind = classifyHeartButton(btn);
      if (kind === "liked") {{
        unlikeBtn = btn;
        break;
      }}
      if (kind === "unliked" && !likeBtn) {{
        likeBtn = btn;
      }}
    }}
    return {{ likeBtn, unlikeBtn }};
  }}

  function isInsideNestedQuote(el, article) {{
    if (el.closest("article") !== article) return true;
    const nestedQuote = el.closest('[role="link"], blockquote');
    return Boolean(nestedQuote && nestedQuote !== el && article.contains(nestedQuote));
  }}

  function extractTweetIdFromArticle(article) {{
    const timeLinks = article.querySelectorAll('a[href*="/status/"]');
    // 1. Legacy X web: status link wrapping <time>
    for (const a of timeLinks) {{
      if (a.querySelector("time")) {{
        if (isInsideNestedQuote(a, article)) continue;
        const m = (a.getAttribute("href") || "").match(/\\/status\\/(\\d{{5,25}})/);
        if (m) return m[1];
      }}
    }}
    // 2. New X web timelines (Home / Profile / Search): timestamp link with id="...-time"
    for (const a of timeLinks) {{
      if (String(a.id || "").endsWith("-time")) {{
        if (isInsideNestedQuote(a, article)) continue;
        const m = (a.getAttribute("href") || "").match(/\\/status\\/(\\d{{5,25}})/);
        if (m) return m[1];
      }}
    }}
    // 3. New X web detail page & general direct status links (/user/status/<id>)
    for (const a of timeLinks) {{
      if (isInsideNestedQuote(a, article)) continue;
      const m = (a.getAttribute("href") || "").match(/^\\/[^/]+\\/status\\/(\\d{{5,25}})\\/?$/);
      if (m) return m[1];
    }}
    // 4. Detail page URL fallback
    const locMatch = location.pathname.match(/\\/status\\/(\\d{{5,25}})/);
    if (locMatch && article.querySelector('a[href*="/analytics"], a[href*="/quotes"]')) {{
      return locMatch[1];
    }}
    // 5. General fallback (excluding nested articles)
    for (const a of timeLinks) {{
      if (a.closest("article") !== article) continue;
      const m = (a.getAttribute("href") || "").match(/\\/status\\/(\\d{{5,25}})/);
      if (m) return m[1];
    }}
    return null;
  }}

  function clearArchivedMark(btn, restoreIcon) {{
    if (!btn) return;
    if (!btn.classList.contains("gdlm-archived-like") && !btn.dataset.gdlmArchived) return;
    btn.classList.remove("gdlm-archived-like");
    delete btn.dataset.gdlmArchived;
    btn.removeAttribute("title");
    const useEl = btn.querySelector("svg use");
    if (useEl && "gdlmOrigHref" in useEl.dataset) {{
      if (restoreIcon && useEl.dataset.gdlmOrigHref) {{
        setUseHref(useEl, useEl.dataset.gdlmOrigHref);
      }}
      delete useEl.dataset.gdlmOrigHref;
    }}
    const svgPath = btn.querySelector("svg path");
    if (svgPath && "gdlmOrigD" in svgPath.dataset) {{
      if (restoreIcon && svgPath.dataset.gdlmOrigD) {{
        svgPath.setAttribute("d", svgPath.dataset.gdlmOrigD);
      }}
      delete svgPath.dataset.gdlmOrigD;
    }}
  }}

  function markArticle(article) {{
    const tweetId = extractTweetIdFromArticle(article);
    if (!tweetId) return;

    const {{ likeBtn, unlikeBtn }} = findArticleHeartButtons(article);
    if (unlikeBtn) {{
      clearArchivedMark(unlikeBtn, false);
      return;
    }}
    if (!likeBtn) return;

    if (!likedSet.has(tweetId)) {{
      clearArchivedMark(likeBtn, true);
      return;
    }}

    likeBtn.classList.add("gdlm-archived-like");
    likeBtn.dataset.gdlmArchived = "1";
    likeBtn.title = "已在 gallery-dl-manager 历史喜欢/存档中（X 未显示红心），无需重复点赞";

    const useEl = likeBtn.querySelector("svg use");
    if (useEl) {{
      ensureHeartSymbolSprite();
      const curHref = getUseHref(useEl);
      if (curHref !== `#${{SOLID_HEART_SYMBOL_ID}}`) {{
        if (!useEl.dataset.gdlmOrigHref) useEl.dataset.gdlmOrigHref = curHref;
        setUseHref(useEl, `#${{SOLID_HEART_SYMBOL_ID}}`);
      }}
      return;
    }}

    const svgPath = likeBtn.querySelector("svg path");
    if (svgPath) {{
      const isNewIcon = likeBtn.querySelector('svg[data-icon="icon-heart"]') !== null;
      const targetD = isNewIcon ? NEW_SOLID_HEART_PATH : SOLID_HEART_PATH;
      if (svgPath.getAttribute("d") !== targetD) {{
        if (!svgPath.dataset.gdlmOrigD) svgPath.dataset.gdlmOrigD = svgPath.getAttribute("d") || "";
        svgPath.setAttribute("d", targetD);
      }}
    }}
  }}

  function scanVisibleTweets() {{
    rafScheduled = false;
    document.querySelectorAll("article").forEach(markArticle);
  }}

  function scheduleScan() {{
    if (rafScheduled) return;
    rafScheduled = true;
    requestAnimationFrame(scanVisibleTweets);
  }}

  function parseLikeJsIds(text) {{
    const ids = new Set();
    const cleaned = text.trim().replace(/^\\s*window\\.YTD\\.[^=]*=\\s*/i, "").replace(/;\\s*$/, "");
    if (cleaned.startsWith("[") || cleaned.startsWith("{{")) {{
      try {{
        const data = JSON.parse(cleaned);
        const items = Array.isArray(data) ? data : [data];
        for (const item of items) {{
          const cand = item?.like?.tweetId || item?.tweetId || item?.id;
          if (cand && /^\\d{{5,25}}$/.test(String(cand).trim())) {{
            ids.add(String(cand).trim());
          }}
        }}
        if (ids.size) return [...ids];
      }} catch {{}}
    }}
    for (const m of text.matchAll(/"tweetId"\\s*:\\s*"(\\d{{5,25}})"/g)) ids.add(m[1]);
    for (const m of text.matchAll(/\\/status\\/(\\d{{5,25}})/g)) ids.add(m[1]);
    return [...ids];
  }}

  async function triggerLocalLikeJsImport() {{
    const server = getServerUrl();
    const token = getToken();
    const {{ acc, matched }} = await ensureAccountMatched();
    if (!matched) {{
      alert("当前登录的 X 账号未在服务器 Twitter 凭据库中匹配成功，无法导入回传！\\n请先在控制台「系统设置 -> Twitter 红心同步」绑定该账号的 UID 或 @handle。");
      return;
    }}
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".js,.json,.txt";
    input.style.display = "none";
    input.addEventListener("change", async () => {{
      const file = input.files?.[0];
      input.remove();
      if (!file) return;
      const text = await file.text();
      const ids = parseLikeJsIds(text);
      if (!ids.length) {{
        alert("未解析到任何 tweetId，请确认选择的是 X 官方存档中的 like.js");
        return;
      }}
      if (server && token) {{
        for (let i = 0; i < ids.length; i += 5000) {{
          await gmRequest(
            "POST",
            `${{server}}/api/archive/twitter-ids`,
            {{ Authorization: `Bearer ${{token}}`, "Content-Type": "application/json" }},
            JSON.stringify({{
              add: ids.slice(i, i + 5000),
              source: "archive_js",
              profile_id: matched.id,
              account_id: acc.accountId,
              account_handle: acc.accountHandle,
            }})
          ).catch(() => {{}});
        }}
      }}
      if (getEffectiveProfileIds(acc).includes(Number(matched.id))) {{
        await putIdsToIdb(ids);
        scheduleScan();
      }}
      alert(`已为凭据「${{matched.name}}」导入 ${{ids.length}} 条历史喜欢记录！`);
    }});
    document.body.appendChild(input);
    input.click();
  }}

  function openSettingsModal() {{
    document.getElementById("gdlm-sync-modal-backdrop")?.remove();
    const backdrop = document.createElement("div");
    backdrop.id = "gdlm-sync-modal-backdrop";

    const modal = document.createElement("div");
    modal.id = "gdlm-sync-modal";

    const titleEl = document.createElement("h2");
    titleEl.textContent = "gallery-dl-manager X 同步设置";

    const urlInput = document.createElement("input");
    urlInput.type = "text";
    urlInput.value = getServerUrl();
    urlInput.placeholder = "http://nas-ip:8766";

    const tokenInput = document.createElement("input");
    tokenInput.type = "password";
    tokenInput.value = getToken();
    tokenInput.placeholder = "粘贴 Twitter 同步 Token";

    const urlLabel = document.createElement("label");
    urlLabel.textContent = "控制台地址";
    urlLabel.appendChild(urlInput);

    const tokenLabel = document.createElement("label");
    tokenLabel.textContent = "同步 Token";
    tokenLabel.appendChild(tokenInput);

    const accStatusBox = document.createElement("div");
    accStatusBox.className = "gdlm-box";

    const modeBox = document.createElement("div");
    modeBox.className = "gdlm-box";
    const profilesListBox = document.createElement("div");
    profilesListBox.style.display = "flex";
    profilesListBox.style.flexDirection = "column";
    profilesListBox.style.gap = "6px";

    let draftMode = getEnabledMode();
    let draftSelected = new Set(getCustomProfileIds());

    const renderDynamicState = () => {{
      const acc = detectCurrentXAccount();
      const matched = findMatchedProfile(acc);
      accStatusBox.textContent = "";
      const l1 = document.createElement("div");
      l1.className = "gdlm-muted";
      l1.textContent = `当前网页登录账号: ${{acc.accountHandle ? "@" + acc.accountHandle : "未识别"}} (UID: ${{acc.accountId || "未识别"}})`;
      const l2 = document.createElement("div");
      l2.className = `gdlm-muted ${{matched ? "gdlm-status-ok" : "gdlm-status-warn"}}`;
      l2.textContent = matched
        ? `✓ 已匹配服务器凭据「${{matched.name}}」— 点击喜欢按钮时将安全回传至该凭据。`
        : "⚠ 未匹配服务器中的任何 Twitter 凭据 — 为防污染他人数据，本页点击喜欢不会回传服务器。";
      accStatusBox.append(l1, l2);

      profilesListBox.textContent = "";
      if (!serverProfiles.length) {{
        const empty = document.createElement("div");
        empty.className = "gdlm-muted";
        empty.textContent = "暂无服务器凭据缓存，请点击「拉取凭据列表」。";
        profilesListBox.appendChild(empty);
      }} else {{
        for (const p of serverProfiles) {{
          const row = document.createElement("label");
          row.className = "gdlm-check-row";
          const cb = document.createElement("input");
          cb.type = "checkbox";
          cb.checked = draftSelected.has(Number(p.id));
          cb.disabled = draftMode !== "custom";
          cb.addEventListener("change", () => {{
            if (cb.checked) draftSelected.add(Number(p.id));
            else draftSelected.delete(Number(p.id));
          }});
          const txt = document.createElement("span");
          const idTag = p.account_handle ? `@${{p.account_handle}}` : (p.account_id ? `UID ${{p.account_id}}` : "未绑定身份");
          txt.textContent = `${{p.name}}${{p.is_default ? "（默认）" : ""}} · ${{p.count ?? 0}} 条 · ${{idTag}}`;
          row.append(cb, txt);
          profilesListBox.appendChild(row);
        }}
      }}
    }};

    const radioCurRow = document.createElement("label");
    radioCurRow.className = "gdlm-radio-row";
    const radioCur = document.createElement("input");
    radioCur.type = "radio";
    radioCur.name = "gdlm_mode";
    radioCur.value = "current";
    radioCur.checked = draftMode === "current";
    radioCur.addEventListener("change", () => {{
      if (radioCur.checked) {{
        draftMode = "current";
        renderDynamicState();
      }}
    }});
    radioCurRow.append(radioCur, document.createTextNode("仅显示当前登录 X 账号对应的凭据记录"));

    const radioCusRow = document.createElement("label");
    radioCusRow.className = "gdlm-radio-row";
    const radioCus = document.createElement("input");
    radioCus.type = "radio";
    radioCus.name = "gdlm_mode";
    radioCus.value = "custom";
    radioCus.checked = draftMode === "custom";
    radioCus.addEventListener("change", () => {{
      if (radioCus.checked) {{
        draftMode = "custom";
        renderDynamicState();
      }}
    }});
    radioCusRow.append(radioCus, document.createTextNode("自定义勾选要在本浏览器中显示紫心的凭据："));

    modeBox.append(radioCurRow, radioCusRow, profilesListBox);

    const fetchBtn = document.createElement("button");
    fetchBtn.type = "button";
    fetchBtn.className = "gdlm-btn";
    fetchBtn.textContent = "拉取凭据列表";
    fetchBtn.addEventListener("click", async () => {{
      GM_setValue("server_url", urlInput.value.trim().replace(/\\/+$/, ""));
      if (tokenInput.value.trim()) GM_setValue("sync_token", tokenInput.value.trim());
      fetchBtn.disabled = true;
      fetchBtn.textContent = "连接中…";
      try {{
        await fetchServerProfiles();
        renderDynamicState();
      }} catch (err) {{
        alert(`连接失败：${{err?.message || err}}`);
      }} finally {{
        fetchBtn.disabled = false;
        fetchBtn.textContent = "拉取凭据列表";
      }}
    }});

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "gdlm-btn";
    closeBtn.textContent = "取消";
    closeBtn.addEventListener("click", () => backdrop.remove());

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "gdlm-btn primary";
    saveBtn.textContent = "保存并立即同步";
    saveBtn.addEventListener("click", async () => {{
      GM_setValue("server_url", urlInput.value.trim().replace(/\\/+$/, ""));
      if (tokenInput.value.trim()) GM_setValue("sync_token", tokenInput.value.trim());
      GM_setValue("enabled_mode", draftMode);
      GM_setValue("enabled_profile_ids", JSON.stringify([...draftSelected]));
      GM_setValue("last_etag", "");
      backdrop.remove();
      await syncFromNas(true);
    }});

    const actions = document.createElement("div");
    actions.className = "gdlm-actions";
    actions.append(fetchBtn, closeBtn, saveBtn);

    modal.append(titleEl, urlLabel, tokenLabel, accStatusBox, modeBox, actions);
    backdrop.appendChild(modal);
    backdrop.addEventListener("click", (e) => {{
      if (e.target === backdrop) backdrop.remove();
    }});
    document.body.appendChild(backdrop);
    renderDynamicState();
    fetchServerProfiles().then(renderDynamicState).catch(() => {{}});
  }}

  document.addEventListener(
    "click",
    (e) => {{
      const btn = e.target?.closest?.('[data-testid="like"], button, [role="button"]');
      if (!btn || classifyHeartButton(btn) !== "unliked") return;
      const article = btn.closest("article");
      if (!article) return;
      const tweetId = extractTweetIdFromArticle(article);
      if (tweetId) {{
        pushBrowserLike(tweetId);
      }}
    }},
    true
  );

  GM_registerMenuCommand("⚙️ 配置同步与凭据筛选", openSettingsModal);
  GM_registerMenuCommand("🔄 立即从 NAS 同步历史喜欢", () => syncFromNas(true));
  GM_registerMenuCommand("📂 本地导入 X 官方 like.js", triggerLocalLikeJsImport);
  GM_registerMenuCommand("📊 查看当前同步状态", () => {{
    const acc = detectCurrentXAccount();
    const matched = findMatchedProfile(acc);
    const activeIds = getEffectiveProfileIds(acc);
    alert(
      `当前登录 X: ${{acc.accountHandle ? "@" + acc.accountHandle : "未识别"}} (UID: ${{acc.accountId || "未识别"}})\\n` +
      `匹配凭据: ${{matched ? matched.name : "未匹配（点赞不会回传）"}}\\n` +
      `显示模式: ${{getEnabledMode()}} (启用 ${{activeIds.length}} 个凭据)\\n` +
      `本地已缓存: ${{likedSet.size}} 条推文 ID\\nNAS 地址: ${{getServerUrl()}}`
    );
  }});

  loadAllFromIdb().then(() => {{
    scheduleScan();
    syncFromNas(false);
    setInterval(() => syncFromNas(false), SYNC_INTERVAL_MS);
    setInterval(() => {{
      const acc = detectCurrentXAccount();
      const key = `${{acc.accountId}}|${{acc.accountHandle}}`;
      if (lastObservedAccountKey && key !== lastObservedAccountKey && getEnabledMode() === "current") {{
        syncFromNas(false);
      }}
    }}, 5000);
  }});

  const observer = new MutationObserver(() => scheduleScan());
  observer.observe(document.body, {{
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["aria-pressed", "data-testid"],
  }});
}})();
"""
