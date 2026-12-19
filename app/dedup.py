"""Same-site metadata-stripped media payload SHA-256 hashing, indexing, and deduplication."""

from __future__ import annotations

import hashlib
import os
import re
import struct
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config_manager import get_download_dir
from app.db import Database, utc_now_iso
from app.site_catalog import canonical_site

_CHUNK_SIZE = 65536
_PNG_SKIP_CHUNKS = {b"eXIf", b"tEXt", b"iTXt", b"zTXt", b"tIME"}
_WEBP_KEEP_CHUNKS = {b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF"}
_MP4_EXTS = {".mp4", ".mov", ".m4v", ".3gp"}
_JPEG_EXTS = {".jpg", ".jpeg"}
_SKIP_FILENAMES = {"Thumbs.db", ".DS_Store"}
_SKIP_SUFFIXES = (".part", ".tmp")
_FNAME_SORT_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2})\]\s+(\d{15,20})_(p\d+)\s+")


def _hash_full(path: Path) -> tuple[str, int]:
    """Stream full-file SHA-256 in 64 KiB chunks."""
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def _hash_jpeg_payload(path: Path) -> tuple[str, int] | None:
    """Hash JPEG bytes skipping APP1 (0xE1 EXIF/XMP) and COM (0xFE) segments."""
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        soi = fh.read(2)
        if soi != b"\xff\xd8":
            return None
        h.update(soi)
        total += 2
        while True:
            b = fh.read(1)
            if not b:
                return None
            if b != b"\xff":
                return None
            # Consume optional 0xFF fill bytes
            while True:
                m_bytes = fh.read(1)
                if not m_bytes:
                    return None
                if m_bytes != b"\xff":
                    break
            marker = m_bytes[0]
            if marker == 0xDA:  # Start of Scan -> stream remaining entropy-coded data
                h.update(b"\xff\xda")
                total += 2
                while chunk := fh.read(_CHUNK_SIZE):
                    h.update(chunk)
                    total += len(chunk)
                return h.hexdigest(), total
            if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7) or marker == 0x01:
                h.update(bytes((0xFF, marker)))
                total += 2
                if marker == 0xD9:
                    return h.hexdigest(), total
                continue
            len_bytes = fh.read(2)
            if len(len_bytes) < 2:
                return None
            seg_len = struct.unpack(">H", len_bytes)[0]
            if seg_len < 2:
                return None
            payload_len = seg_len - 2
            if marker in (0xE1, 0xFE):
                fh.seek(payload_len, os.SEEK_CUR)
                continue
            h.update(bytes((0xFF, marker)))
            h.update(len_bytes)
            total += 4
            rem = payload_len
            while rem > 0:
                chunk = fh.read(min(_CHUNK_SIZE, rem))
                if not chunk:
                    return None
                h.update(chunk)
                total += len(chunk)
                rem -= len(chunk)


def _hash_png_payload(path: Path) -> tuple[str, int] | None:
    """Hash PNG chunks skipping metadata chunks (eXIf, tEXt, iTXt, zTXt, tIME)."""
    h = hashlib.sha256()
    total = 0
    seen_iend = False
    with path.open("rb") as fh:
        sig = fh.read(8)
        if sig != b"\x89PNG\r\n\x1a\n":
            return None
        h.update(sig)
        total += 8
        while True:
            hdr = fh.read(8)
            if not hdr:
                break
            if len(hdr) < 8:
                return None
            length, ctype = struct.unpack(">I4s", hdr)
            if ctype in _PNG_SKIP_CHUNKS:
                fh.seek(length + 4, os.SEEK_CUR)
                continue
            h.update(hdr)
            total += 8
            rem = length + 4  # chunk data + CRC
            while rem > 0:
                chunk = fh.read(min(_CHUNK_SIZE, rem))
                if not chunk:
                    return None
                h.update(chunk)
                total += len(chunk)
                rem -= len(chunk)
            if ctype == b"IEND":
                seen_iend = True
                break
    return (h.hexdigest(), total) if seen_iend else None


def _hash_webp_payload(path: Path) -> tuple[str, int] | None:
    """Hash WebP image bitstream chunks only (skipping VP8X, EXIF, XMP, ICCP)."""
    file_size = path.stat().st_size
    h = hashlib.sha256()
    h.update(b"WEBP_PAYLOAD")
    total = 0
    found_image = False
    with path.open("rb") as fh:
        riff = fh.read(12)
        if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WEBP":
            return None
        pos = 12
        while pos + 8 <= file_size:
            fh.seek(pos)
            hdr = fh.read(8)
            if len(hdr) < 8:
                return None
            fourcc, chunk_size = struct.unpack("<4sI", hdr)
            pad = chunk_size & 1
            if fourcc in _WEBP_KEEP_CHUNKS:
                found_image = True
                h.update(hdr)
                total += 8
                rem = chunk_size
                while rem > 0:
                    chunk = fh.read(min(_CHUNK_SIZE, rem))
                    if not chunk:
                        return None
                    h.update(chunk)
                    total += len(chunk)
                    rem -= len(chunk)
            pos += 8 + chunk_size + pad
    return (h.hexdigest(), total) if found_image else None


def _hash_mp4_payload(path: Path) -> tuple[str, int] | None:
    """Hash top-level ISO BMFF mdat box payloads only (ignoring moov/udta/meta)."""
    file_size = path.stat().st_size
    h = hashlib.sha256()
    h.update(b"MP4_MDAT")
    total = 0
    found_mdat = False
    with path.open("rb") as fh:
        pos = 0
        while pos + 8 <= file_size:
            fh.seek(pos)
            hdr = fh.read(8)
            if len(hdr) < 8:
                break
            box_size, box_type = struct.unpack(">I4s", hdr)
            hdr_len = 8
            if box_size == 1:
                ext = fh.read(8)
                if len(ext) < 8:
                    return None
                box_size = struct.unpack(">Q", ext)[0]
                hdr_len = 16
            elif box_size == 0:
                box_size = file_size - pos
            if box_size < hdr_len or pos + box_size > file_size:
                return None
            if box_type == b"mdat":
                found_mdat = True
                rem = box_size - hdr_len
                while rem > 0:
                    chunk = fh.read(min(_CHUNK_SIZE, rem))
                    if not chunk:
                        return None
                    h.update(chunk)
                    total += len(chunk)
                    rem -= len(chunk)
            pos += box_size
    return (h.hexdigest(), total) if found_mdat and total > 0 else None


def compute_payload_hash(path: Path) -> tuple[str, int]:
    """Return (sha256_hex, payload_size) stripping container metadata where supported."""
    ext = path.suffix.lower()
    result: tuple[str, int] | None = None
    try:
        if ext in _JPEG_EXTS:
            result = _hash_jpeg_payload(path)
        elif ext == ".png":
            result = _hash_png_payload(path)
        elif ext == ".webp":
            result = _hash_webp_payload(path)
        elif ext in _MP4_EXTS:
            result = _hash_mp4_payload(path)
    except OSError:
        raise
    except Exception:
        result = None
    if result is not None:
        return result
    return _hash_full(path)


def infer_site_from_path(path: Path, download_dir: Path) -> str:
    """Infer canonical site key from the first path segment under download_dir."""
    try:
        rel = path.resolve().relative_to(download_dir.resolve())
    except ValueError:
        return ""
    if len(rel.parts) < 2:
        return ""
    return canonical_site(rel.parts[0])


def _candidate_sort_key(file_path: str) -> tuple[int, int, str, str]:
    """Order duplicates so earliest original tweet and p1+ win over reposts and p0."""
    name = Path(file_path).name
    m = _FNAME_SORT_RE.match(name)
    if m:
        date_str, tid_str, pnum = m.groups()
        return (int(tid_str), int(pnum == "p0"), date_str, file_path)
    return (10**30, 1, "9999-99-99", file_path)


def _should_skip_file(name: str) -> bool:
    if name in _SKIP_FILENAMES or name.startswith("."):
        return True
    low = name.lower()
    return any(low.endswith(suf) for suf in _SKIP_SUFFIXES)


def _normalize_existing_paths(file_paths: list[str], download_dir: Path) -> list[Path]:
    root = download_dir.resolve()
    seen: set[str] = set()
    out: list[Path] = []
    for raw in file_paths:
        if not raw:
            continue
        p = Path(raw)
        try:
            rp = p.resolve()
            rp.relative_to(root)
        except (OSError, ValueError):
            continue
        key = str(rp)
        if key in seen or not rp.is_file():
            continue
        seen.add(key)
        out.append(rp)
    out.sort(key=lambda x: _candidate_sort_key(str(x)))
    return out


def dedup_downloaded_files(
    db: Database,
    file_paths: list[str],
    *,
    download_dir: Path,
    delete_duplicates: bool = True,
) -> dict[str, Any]:
    """Hash newly downloaded files and optionally delete same-site payload duplicates."""
    kept: list[str] = []
    deleted: list[dict[str, Any]] = []
    errors: list[str] = []
    now = utc_now_iso()

    ordered_paths = _normalize_existing_paths(file_paths, download_dir)
    for fp in ordered_paths:
        fp_str = str(fp)
        try:
            site = infer_site_from_path(fp, download_dir)
            st = fp.stat()
            sha, psz = compute_payload_hash(fp)
        except OSError as exc:
            errors.append(f"哈希计算失败 ({fp_str}): {exc}")
            continue

        with db.session() as conn:
            rows = conn.execute(
                "SELECT file_path FROM media_payload_hashes WHERE site = ? AND payload_sha256 = ? AND file_path != ?",
                (site, sha, fp_str),
            ).fetchall()
            live_matches: list[str] = []
            stale_paths: list[str] = []
            for row in rows:
                cand = str(row["file_path"])
                if Path(cand).is_file():
                    live_matches.append(cand)
                else:
                    stale_paths.append(cand)
            if stale_paths:
                conn.executemany(
                    "DELETE FROM media_payload_hashes WHERE file_path = ?",
                    [(sp,) for sp in stale_paths],
                )

            if live_matches and delete_duplicates:
                matched_path = sorted(live_matches, key=_candidate_sort_key)[0]
                try:
                    fp.unlink()
                except OSError as exc:
                    errors.append(f"删除重复文件失败 ({fp_str}): {exc}")
                    continue
                conn.execute("DELETE FROM media_payload_hashes WHERE file_path = ?", (fp_str,))
                deleted.append(
                    {
                        "file_path": fp_str,
                        "matched_path": matched_path,
                        "site": site,
                        "payload_sha256": sha,
                        "file_size": st.st_size,
                    }
                )
            else:
                conn.execute(
                    """
                    INSERT INTO media_payload_hashes
                        (file_path, site, payload_sha256, payload_size, file_size, mtime_ns, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(file_path) DO UPDATE SET
                        site = excluded.site,
                        payload_sha256 = excluded.payload_sha256,
                        payload_size = excluded.payload_size,
                        file_size = excluded.file_size,
                        mtime_ns = excluded.mtime_ns,
                        indexed_at = excluded.indexed_at
                    """,
                    (fp_str, site, sha, psz, st.st_size, st.st_mtime_ns, now),
                )
                kept.append(fp_str)

    return {"kept": kept, "deleted": deleted, "errors": errors}


def list_duplicate_groups(db: Database, *, site: str = "", limit: int = 200) -> dict[str, Any]:
    """Return same-site duplicate payload groups from the SQLite index, pruning missing files."""
    site_key = canonical_site(site) if site and site.strip() else ""
    safe_limit = max(1, min(10000, int(limit or 200)))

    with db.session() as conn:
        if site_key:
            group_rows = conn.execute(
                """
                SELECT site, payload_sha256, COUNT(*) AS cnt
                FROM media_payload_hashes
                WHERE site = ?
                GROUP BY site, payload_sha256
                HAVING COUNT(*) > 1
                ORDER BY cnt DESC, payload_sha256 ASC
                LIMIT ?
                """,
                (site_key, safe_limit),
            ).fetchall()
        else:
            group_rows = conn.execute(
                """
                SELECT site, payload_sha256, COUNT(*) AS cnt
                FROM media_payload_hashes
                GROUP BY site, payload_sha256
                HAVING COUNT(*) > 1
                ORDER BY cnt DESC, payload_sha256 ASC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()

        groups: list[dict[str, Any]] = []
        total_dup_files = 0
        reclaimable_bytes = 0
        stale_to_delete: list[tuple[str,]] = []

        for grow in group_rows:
            g_site = str(grow["site"])
            g_sha = str(grow["payload_sha256"])
            members = conn.execute(
                """
                SELECT file_path, site, payload_size, file_size, mtime_ns, indexed_at
                FROM media_payload_hashes
                WHERE site = ? AND payload_sha256 = ?
                """,
                (g_site, g_sha),
            ).fetchall()
            live: list[dict[str, Any]] = []
            for m in members:
                fp = str(m["file_path"])
                if Path(fp).is_file():
                    live.append(dict(m))
                else:
                    stale_to_delete.append((fp,))
            if len(live) <= 1:
                continue
            live.sort(key=lambda item: _candidate_sort_key(str(item["file_path"])))
            keep = live[0]
            dups = live[1:]
            grp_reclaim = sum(int(d.get("file_size") or 0) for d in dups)
            total_dup_files += len(dups)
            reclaimable_bytes += grp_reclaim
            groups.append(
                {
                    "site": g_site,
                    "payload_sha256": g_sha,
                    "payload_size": int(keep.get("payload_size") or 0),
                    "reclaimable_bytes": grp_reclaim,
                    "keep": keep,
                    "duplicates": dups,
                }
            )

        if stale_to_delete:
            conn.executemany("DELETE FROM media_payload_hashes WHERE file_path = ?", stale_to_delete)

    return {
        "groups": groups,
        "total_groups": len(groups),
        "total_duplicate_files": total_dup_files,
        "reclaimable_bytes": reclaimable_bytes,
    }


def clean_duplicate_files(
    db: Database,
    *,
    file_paths: list[str] | None = None,
    site: str = "",
    all_same_site: bool = False,
    download_dir: Path | None = None,
) -> dict[str, Any]:
    """Safely delete duplicate files after verifying at least one live same-site copy remains."""
    base_dir = (download_dir if download_dir is not None else get_download_dir()).resolve()
    targets: list[str] = []
    if all_same_site:
        scan = list_duplicate_groups(db, site=site, limit=10000)
        for grp in scan["groups"]:
            for dup in grp["duplicates"]:
                targets.append(str(dup["file_path"]))
    else:
        seen: set[str] = set()
        for raw in file_paths or []:
            s = str(raw or "").strip()
            if s and s not in seen:
                seen.add(s)
                targets.append(s)

    deleted_paths: list[str] = []
    skipped: list[dict[str, str]] = []
    errors: list[str] = []
    freed_bytes = 0

    for raw_path in targets:
        try:
            resolved = Path(raw_path).resolve()
            resolved.relative_to(base_dir)
        except (OSError, ValueError):
            skipped.append({"file_path": raw_path, "reason": "路径超出下载目录"})
            continue

        fp_str = str(resolved)
        with db.session() as conn:
            row = conn.execute(
                "SELECT site, payload_sha256, file_size FROM media_payload_hashes WHERE file_path = ?",
                (fp_str,),
            ).fetchone()
            if row is None:
                skipped.append({"file_path": fp_str, "reason": "未在载荷索引中"})
                continue
            row_site = str(row["site"])
            row_sha = str(row["payload_sha256"])
            row_size = int(row["file_size"] or 0)
            others = conn.execute(
                "SELECT file_path FROM media_payload_hashes WHERE site = ? AND payload_sha256 = ? AND file_path != ?",
                (row_site, row_sha, fp_str),
            ).fetchall()
            has_live_sibling = False
            stale_siblings: list[tuple[str,]] = []
            for o in others:
                op = str(o["file_path"])
                if Path(op).is_file():
                    has_live_sibling = True
                else:
                    stale_siblings.append((op,))
            if stale_siblings:
                conn.executemany("DELETE FROM media_payload_hashes WHERE file_path = ?", stale_siblings)
            if not has_live_sibling:
                skipped.append({"file_path": fp_str, "reason": "没有其他存活的同站点副本，已保护跳过"})
                continue
            if not resolved.is_file():
                conn.execute("DELETE FROM media_payload_hashes WHERE file_path = ?", (fp_str,))
                skipped.append({"file_path": fp_str, "reason": "文件已不存在，已清理失效索引"})
                continue
            try:
                actual_size = resolved.stat().st_size
                resolved.unlink()
            except OSError as exc:
                errors.append(f"删除失败 ({fp_str}): {exc}")
                continue
            conn.execute("DELETE FROM media_payload_hashes WHERE file_path = ?", (fp_str,))
            deleted_paths.append(fp_str)
            freed_bytes += actual_size or row_size

    return {
        "deleted_count": len(deleted_paths),
        "freed_bytes": freed_bytes,
        "deleted_paths": deleted_paths,
        "skipped": skipped,
        "errors": errors,
    }


def get_payload_index_summary(db: Database) -> dict[str, Any]:
    """Compute indexed file counts and same-site duplicate totals from SQLite."""
    with db.session() as conn:
        total_indexed = int(conn.execute("SELECT COUNT(*) FROM media_payload_hashes").fetchone()[0])
        by_site = {
            str(r["site"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT site, COUNT(*) AS cnt FROM media_payload_hashes GROUP BY site ORDER BY cnt DESC"
            ).fetchall()
        }
        dup_stats = conn.execute(
            """
            SELECT
                COUNT(*) AS grp_cnt,
                COALESCE(SUM(cnt - 1), 0) AS dup_cnt,
                COALESCE(SUM(total_sz - max_sz), 0) AS reclaim_sz
            FROM (
                SELECT site, payload_sha256, COUNT(*) AS cnt,
                       SUM(file_size) AS total_sz, MAX(file_size) AS max_sz
                FROM media_payload_hashes
                GROUP BY site, payload_sha256
                HAVING COUNT(*) > 1
            )
            """
        ).fetchone()
    return {
        "total_indexed": total_indexed,
        "by_site": by_site,
        "duplicate_groups": int(dup_stats["grp_cnt"]) if dup_stats else 0,
        "duplicate_files": int(dup_stats["dup_cnt"]) if dup_stats else 0,
        "reclaimable_bytes": int(dup_stats["reclaim_sz"]) if dup_stats else 0,
    }


class PayloadIndexManager:
    """Thread-safe background incremental indexer for media_payload_hashes."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "site_filter": "",
            "scanned": 0,
            "indexed": 0,
            "skipped_unchanged": 0,
            "pruned_missing": 0,
            "errors": 0,
            "started_at": "",
            "finished_at": "",
            "last_error": "",
        }

    def start_index(self, *, site_filter: str = "", download_dir: Path | None = None) -> dict[str, Any]:
        safe_site = canonical_site(site_filter) if site_filter and site_filter.strip() else ""
        if safe_site and ("/" in safe_site or "\\" in safe_site or ".." in safe_site):
            raise ValueError(f"非法站点名称: {site_filter}")
        base_dir = (download_dir if download_dir is not None else get_download_dir()).resolve()
        with self._lock:
            if self._state["running"] and self._thread is not None and self._thread.is_alive():
                return {"started": False, "already_running": True, "state": dict(self._state)}
            self._stop_event.clear()
            self._state = {
                "running": True,
                "site_filter": safe_site,
                "scanned": 0,
                "indexed": 0,
                "skipped_unchanged": 0,
                "pruned_missing": 0,
                "errors": 0,
                "started_at": utc_now_iso(),
                "finished_at": "",
                "last_error": "",
            }
            worker = threading.Thread(
                target=self._run_index,
                args=(base_dir, safe_site),
                name="payload-hash-indexer",
                daemon=True,
            )
            self._thread = worker
            worker.start()
            return {"started": True, "already_running": False, "state": dict(self._state)}

    def _run_index(self, base_dir: Path, site_filter: str) -> None:
        scan_root = (base_dir / site_filter) if site_filter else base_dir
        try:
            if not scan_root.is_dir():
                raise FileNotFoundError(f"扫描目录不存在: {scan_root}")

            with self.db.session() as conn:
                if site_filter:
                    existing_rows = conn.execute(
                        "SELECT file_path, file_size, mtime_ns FROM media_payload_hashes WHERE site = ?",
                        (site_filter,),
                    ).fetchall()
                else:
                    existing_rows = conn.execute(
                        "SELECT file_path, file_size, mtime_ns FROM media_payload_hashes"
                    ).fetchall()
            existing_map: dict[str, tuple[int, int]] = {
                str(r["file_path"]): (int(r["file_size"]), int(r["mtime_ns"])) for r in existing_rows
            }
            seen_paths: set[str] = set()
            pending: list[tuple[str, str, str, int, int, int, str]] = []

            def flush_batch() -> None:
                if not pending:
                    return
                batch = list(pending)
                pending.clear()
                with self.db.session() as conn:
                    conn.executemany(
                        """
                        INSERT INTO media_payload_hashes
                            (file_path, site, payload_sha256, payload_size, file_size, mtime_ns, indexed_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(file_path) DO UPDATE SET
                            site = excluded.site,
                            payload_sha256 = excluded.payload_sha256,
                            payload_size = excluded.payload_size,
                            file_size = excluded.file_size,
                            mtime_ns = excluded.mtime_ns,
                            indexed_at = excluded.indexed_at
                        """,
                        batch,
                    )

            for root, dirs, files in os.walk(scan_root):
                if self._stop_event.is_set():
                    break
                dirs[:] = sorted(d for d in dirs if d != "@eaDir" and not d.startswith("."))
                for fn in sorted(files):
                    if self._stop_event.is_set():
                        break
                    if _should_skip_file(fn):
                        continue
                    fp = Path(root, fn).resolve()
                    fp_str = str(fp)
                    seen_paths.add(fp_str)
                    with self._lock:
                        self._state["scanned"] += 1
                    try:
                        st = fp.stat()
                    except OSError as exc:
                        with self._lock:
                            self._state["errors"] += 1
                            self._state["last_error"] = str(exc)
                        continue
                    prev = existing_map.get(fp_str)
                    if prev is not None and prev == (st.st_size, st.st_mtime_ns):
                        with self._lock:
                            self._state["skipped_unchanged"] += 1
                        continue
                    try:
                        sha, psz = compute_payload_hash(fp)
                    except OSError as exc:
                        with self._lock:
                            self._state["errors"] += 1
                            self._state["last_error"] = str(exc)
                        continue
                    site = infer_site_from_path(fp, base_dir)
                    pending.append((fp_str, site, sha, psz, st.st_size, st.st_mtime_ns, utc_now_iso()))
                    with self._lock:
                        self._state["indexed"] += 1
                    if len(pending) >= 100:
                        flush_batch()

            flush_batch()

            pruned = 0
            if not self._stop_event.is_set():
                missing = [(p,) for p in existing_map if p not in seen_paths and not Path(p).is_file()]
                if missing:
                    with self.db.session() as conn:
                        conn.executemany("DELETE FROM media_payload_hashes WHERE file_path = ?", missing)
                    pruned = len(missing)
            with self._lock:
                self._state["pruned_missing"] = pruned
        except Exception as exc:
            with self._lock:
                self._state["errors"] += 1
                self._state["last_error"] = str(exc)
        finally:
            with self._lock:
                self._state["running"] = False
                self._state["finished_at"] = utc_now_iso()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            state = dict(self._state)
        summary = get_payload_index_summary(self.db)
        return {**state, **summary}

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
