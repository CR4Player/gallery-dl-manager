"""Async task scheduler, subprocess runner, output parser, and SSE log broadcaster."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app import cron as cron_mod
from app import notifier
from app.config_manager import (
    commit_merged_archive_delta,
    count_valid_urls,
    extract_secret_values,
    get_app_settings,
    get_download_dir,
    get_inputs_dir,
    load_global_config,
    prepare_merged_archive,
    redact_text,
    recover_merged_archive_deltas,
    resolve_archive_path,
    synthesize_runtime_config,
    validate_archive_name,
    validate_input_filename,
    write_private_text,
)
from app.db import Database, get_data_dir, utc_now_iso
from app.dedup import dedup_downloaded_files
from app.insights import match_sites
from app.site_profiles import (
    parse_dedup_profile_ids,
    parse_site_profiles_map,
    resolve_extra_dedup_profiles,
    resolve_profile_archive_name,
    resolve_profiles_for_run,
)

DEFAULT_LOG_TAIL_LINES = 300
MAX_LOG_TAIL_LINES = 2000


def _subprocess_idle_timeout() -> float:
    raw = os.environ.get("SUBPROCESS_IDLE_TIMEOUT", "600")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 600.0


def _subprocess_max_duration() -> float:
    raw = os.environ.get("SUBPROCESS_MAX_DURATION", "21600")
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 21600.0


async def _terminate_subprocess(proc: asyncio.subprocess.Process) -> bool:
    """Terminate a running subprocess (and its POSIX process group) cleanly."""
    if proc.returncode is not None:
        return True
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except ProcessLookupError:
                return proc.returncode is not None
    else:
        try:
            proc.terminate()
        except ProcessLookupError:
            return proc.returncode is not None
    try:
        await asyncio.wait_for(proc.wait(), timeout=4.0)
        return proc.returncode is not None
    except asyncio.TimeoutError:
        pass
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except ProcessLookupError:
                return proc.returncode is not None
    else:
        try:
            proc.kill()
        except ProcessLookupError:
            return proc.returncode is not None
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except asyncio.TimeoutError:
        return proc.returncode is not None
    return proc.returncode is not None


# StreamReader buffer limit for gallery-dl output (asyncio default is 64 KiB per line).
_SUBPROCESS_LINE_LIMIT = 4 * 1024 * 1024


async def _read_output_line(stream: asyncio.StreamReader) -> bytes:
    """Read one output line; an over-long line is returned in chunks instead of raising.

    `StreamReader.readline()` raises ValueError for lines above the buffer limit, which used to
    abort the read loop and leave gallery-dl running with nobody draining its pipe.
    """
    try:
        return await stream.readuntil(b"\n")
    except asyncio.IncompleteReadError as exc:
        return exc.partial
    except asyncio.LimitOverrunError as exc:
        return await stream.read(exc.consumed or _SUBPROCESS_LINE_LIMIT)


def tail_log_lines(path: Path | None, max_lines: int = DEFAULT_LOG_TAIL_LINES) -> tuple[list[str], bool]:
    """Read the last `max_lines` lines from a UTF-8 log file in bounded O(tail) chunks."""
    if path is None or not path.is_file():
        return [], False
    limit = max(1, int(max_lines))
    chunk_size = 65536
    chunks: list[bytes] = []
    newline_count = 0
    truncated = False
    with path.open("rb") as f:
        f.seek(0, 2)
        pos = f.tell()
        if pos == 0:
            return [], False
        while pos > 0 and newline_count <= limit:
            step = min(chunk_size, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step)
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")
    raw = b"".join(reversed(chunks))
    if pos > 0:
        truncated = True
        idx = raw.find(b"\n")
        if idx != -1:
            raw = raw[idx + 1 :]
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if len(lines) > limit:
        lines = lines[-limit:]
        truncated = True
    return lines, truncated

_ERROR_LINE_RE = re.compile(r"\[[^\]]+\]\[error\]\s*(.+)", re.IGNORECASE)
_AUTH_HINT_RE = re.compile(
    r"(401\s*unauthorized|authorizationerror|authenticationerror|login\s*required|invalid\s*cookie|expired\s*cookie|not\s*logged\s*in)",
    re.IGNORECASE,
)
_CHALLENGE_HINT_RE = re.compile(
    r"(challengeerror|cloudflare|403\s*forbidden|http\s*error\s*403)",
    re.IGNORECASE,
)


def parse_gallery_dl_line(line: str, download_dir: str | Path = "/gallery-dl") -> dict[str, Any]:
    """Classify a single output line from gallery-dl / postprocess.py."""
    text = line.rstrip("\r\n")
    stripped = text.strip()
    dl_prefix = str(download_dir).rstrip("/") + "/"

    if stripped.startswith("[postprocess][ok]"):
        return {"kind": "postprocess_ok", "text": text}
    if stripped.startswith("[postprocess][warn]"):
        return {"kind": "postprocess_warn", "text": text}
    if stripped.startswith("[postprocess][skip]"):
        return {"kind": "postprocess_skip", "text": text}
    if stripped.startswith("[dedup][delete]"):
        return {"kind": "dedup_deleted", "text": text}
    if stripped.startswith("[dedup][warn]"):
        return {"kind": "dedup_warn", "text": text}

    if stripped.startswith("# "):
        candidate = stripped[2:].strip()
        if candidate.startswith(dl_prefix) or candidate.startswith("/"):
            return {"kind": "skipped_file", "path": candidate, "text": text}

    if stripped.startswith(dl_prefix):
        return {"kind": "downloaded_file", "path": stripped, "text": text}

    m = _ERROR_LINE_RE.search(stripped)
    if m:
        return {"kind": "error", "message": m.group(1).strip(), "text": text}

    if "[warning]" in stripped.lower():
        return {"kind": "warning", "message": stripped, "text": text}

    return {"kind": "info", "text": text}


def classify_run_result(
    exit_code: int | None,
    errors: list[str],
    downloaded_count: int,
    cancelled: bool,
) -> tuple[str, str, str]:
    """Map exit code + parsed error lines into (status, error_category, error_summary)."""
    if cancelled:
        return "cancelled", "cancelled", "任务已被手动中止"

    joined = "\n".join(errors)
    last_err = errors[-1] if errors else ""

    if (exit_code is not None and exit_code > 0 and (exit_code & 16)) or _AUTH_HINT_RE.search(joined):
        return "auth_error", "auth_error", last_err or "认证或 Cookie 可能已失效"

    if _CHALLENGE_HINT_RE.search(joined):
        return "partial" if downloaded_count > 0 else "failed", "cloudflare_403", last_err or "触发 Cloudflare / 403 访问拦截"

    if exit_code == 0 and not errors:
        return "success", "", ""

    if exit_code in (4, 8, 12) and downloaded_count > 0:
        return "partial", "partial_error", last_err or f"部分链接执行异常 (exit={exit_code})"

    if exit_code == 0 and errors:
        return "partial", "warning_error", last_err

    return "failed", "runtime_error", last_err or f"gallery-dl 异常退出 (exit={exit_code})"


def _minutes_to_check(previous_minute: datetime | None, current_minute: datetime) -> list[datetime]:
    """Return each newly elapsed minute, including the current minute."""
    minute = previous_minute or current_minute - timedelta(minutes=1)
    minutes = []
    while minute < current_minute:
        minute += timedelta(minutes=1)
        minutes.append(minute)
    return minutes


class TaskManager:
    """Coordinates cron scheduling, run queueing, subprocess execution, and SSE streaming."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.queue: asyncio.Queue[int] = asyncio.Queue()
        self.active_procs: dict[int, asyncio.subprocess.Process] = {}
        self.live_runs: dict[int, dict[str, Any]] = {}
        self.cancelled_runs: set[int] = set()
        self.subscribers: dict[int, set[asyncio.Queue[dict[str, Any]]]] = {}
        self.global_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._overflow_count: dict[int, int] = {}
        self._workers: list[asyncio.Task[Any]] = []
        self._target_concurrency: int = 1
        self._next_worker_id: int = 0
        self._scheduler_task: asyncio.Task[Any] | None = None
        self._stop_event = asyncio.Event()
        self._cleanup_done_today: bool = False

    @property
    def logs_dir(self) -> Path:
        p = get_data_dir() / "logs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def get_live_snapshot(self, run_id: int) -> dict[str, Any] | None:
        """Return live counters and downloaded files for an active run."""
        live = self.live_runs.get(run_id)
        if live is None:
            return None
        return {
            "downloaded_count": live["downloaded_count"],
            "skipped_count": live["skipped_count"],
            "postprocess_ok": live["postprocess_ok"],
            "postprocess_warn": live["postprocess_warn"],
            "duration_sec": round(time.monotonic() - live["started_mono"], 1),
            "files": list(live["files"]),
        }

    def subscribe_run(self, run_id: int) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self.subscribers.setdefault(run_id, set()).add(q)
        return q

    def unsubscribe_run(self, run_id: int, q: asyncio.Queue[dict[str, Any]]) -> None:
        subs = self.subscribers.get(run_id)
        if subs:
            subs.discard(q)
            if not subs:
                self.subscribers.pop(run_id, None)

    def _emit_run_event(self, run_id: int, event: dict[str, Any]) -> None:
        for q in list(self.subscribers.get(run_id, ())):
            if q.full():
                self._overflow_count[run_id] = self._overflow_count.get(run_id, 0) + 1
                if self._overflow_count[run_id] % 50 == 1:
                    logging.warning(
                        f"SSE queue overflow for run #{run_id}: "
                        f"{self._overflow_count[run_id]} events dropped"
                    )
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def subscribe_global(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self.global_subscribers.add(q)
        return q

    def unsubscribe_global(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self.global_subscribers.discard(q)

    def emit_global(self, event: dict[str, Any]) -> None:
        self._emit_global_event(event)

    def _emit_global_event(self, event: dict[str, Any]) -> None:
        for q in list(self.global_subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def start(self) -> None:
        self._stop_event.clear()
        recovered, preserved = await asyncio.to_thread(recover_merged_archive_deltas, get_data_dir())
        if recovered:
            logging.info("Recovered %s interrupted archive deltas", recovered)
        if preserved:
            logging.warning("Preserved %s archive deltas for manual recovery", preserved)
        self._cleanup_stale_runtime_files()
        settings = get_app_settings(self.db)
        worker_count = max(1, min(8, int(settings.get("max_concurrency", 1))))
        self._target_concurrency = worker_count
        for _ in range(worker_count):
            w_id = self._next_worker_id
            self._next_worker_id += 1
            self._workers.append(asyncio.create_task(self._worker_loop(w_id)))
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())

        # Cleanup old logs on startup
        try:
            await asyncio.to_thread(self._cleanup_old_history, int(settings["log_retention_days"]))
        except Exception as exc:
            logging.warning(f"Failed to cleanup old logs on startup: {exc}")

    def reconfigure_concurrency(self, count: int) -> int:
        """Dynamically adjust target worker concurrency (1..8) without restart."""
        target = max(1, min(8, int(count)))
        self._target_concurrency = target
        self._workers = [w for w in self._workers if not w.done()]
        while len(self._workers) < target and not self._stop_event.is_set():
            w_id = self._next_worker_id
            self._next_worker_id += 1
            self._workers.append(asyncio.create_task(self._worker_loop(w_id)))
        return target

    async def stop(self) -> None:
        self._stop_event.set()
        # Cancel concurrently so several active runs fit inside the container's stop grace period.
        active_ids = list(self.active_procs)
        if active_ids:
            await asyncio.gather(*(self.cancel_run(rid) for rid in active_ids), return_exceptions=True)
            # Let workers record the final status and write back archive deltas before cancelling them.
            deadline = time.monotonic() + 5.0
            while self.live_runs and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        if self._scheduler_task:
            self._scheduler_task.cancel()
        for w in self._workers:
            w.cancel()
        await asyncio.gather(*(self._workers + ([self._scheduler_task] if self._scheduler_task else [])), return_exceptions=True)
        self._workers.clear()
        self._scheduler_task = None

    def enqueue_task(self, task_id: int, *, trigger_type: str = "manual", simulate: bool = False) -> tuple[int, bool]:
        """Enqueue a saved task if not already queued/running. Returns (run_id, already_active)."""
        with self.db.session() as conn:
            active = conn.execute(
                "SELECT id FROM runs WHERE task_id = ? AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if active is not None:
                return int(active["id"]), True

            task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                raise ValueError(f"任务不存在: {task_id}")

            urls_val = json.loads(task["urls_json"])
            if not urls_val and "input_file" in task.keys() and task["input_file"]:
                urls_val = [f"file:{task['input_file']}"]
            now = utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, log_file, created_at)
                VALUES (?, ?, ?, ?, ?, 'queued', '', ?)
                """,
                (task_id, task["name"], trigger_type, json.dumps(urls_val, ensure_ascii=False), 1 if simulate else 0, now),
            )
            run_id = int(cur.lastrowid)
            log_file = str(self.logs_dir / f"run-{run_id}.log")
            conn.execute("UPDATE runs SET log_file = ? WHERE id = ?", (log_file, run_id))

        self.queue.put_nowait(run_id)
        self._emit_global_event({"type": "run_queued", "run_id": run_id, "task_id": task_id})
        return run_id, False

    def enqueue_adhoc(
        self,
        *,
        urls: list[str],
        input_file: str = "",
        proxy_mode: str = "inherit",
        proxy_url: str = "",
        subdir: str = "",
        skip_mode: str = "",
        filename_format: str = "",
        extra_args: str = "",
        use_archive: bool = False,
        archive_backfill: bool = False,
        archive_name: str = "",
        archive_dedup_profiles: list[int] | None = None,
        site_profiles: dict[str, int] | None = None,
        postprocess_mode: str = "inherit",
        postprocess_date_field: str = "",
        postprocess_command: str = "",
        simulate: bool = False,
        name: str = "临时下载",
    ) -> int:
        clean_urls = [u.strip() for u in urls if u.strip() and not u.strip().startswith("#")]
        safe_input_file = validate_input_filename(input_file) if input_file.strip() else ""
        if not clean_urls and not safe_input_file:
            raise ValueError("请至少提供一个有效的 URL 或选择输入文件")
        safe_archive_name = validate_archive_name(archive_name) if archive_name.strip() else ""
        clean_profiles = parse_site_profiles_map(site_profiles)
        clean_dedup_profiles = parse_dedup_profile_ids(archive_dedup_profiles)

        now = utc_now_iso()
        adhoc_opts = {
            "input_file": safe_input_file,
            "proxy_mode": proxy_mode,
            "proxy_url": proxy_url,
            "subdir": subdir,
            "skip_mode": skip_mode,
            "filename_format": filename_format,
            "extra_args": extra_args,
            "use_archive": use_archive,
            "archive_backfill": archive_backfill,
            "archive_name": safe_archive_name,
            "archive_dedup_profiles": clean_dedup_profiles,
            "site_profiles": clean_profiles,
            "postprocess_mode": postprocess_mode,
            "postprocess_date_field": postprocess_date_field,
            "postprocess_command": postprocess_command,
        }
        stored_urls = clean_urls + ([f"file:{safe_input_file}"] if safe_input_file else [])
        opts_json = json.dumps(adhoc_opts, ensure_ascii=False)
        with self.db.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, log_file, adhoc_opts_json, created_at)
                VALUES (NULL, ?, 'adhoc', ?, ?, 'queued', '', ?, ?)
                """,
                (name, json.dumps(stored_urls, ensure_ascii=False), 1 if simulate else 0, opts_json, now),
            )
            run_id = int(cur.lastrowid)
            log_file = str(self.logs_dir / f"run-{run_id}.log")
            conn.execute("UPDATE runs SET log_file = ? WHERE id = ?", (log_file, run_id))

        self.queue.put_nowait(run_id)
        self._emit_global_event({"type": "run_queued", "run_id": run_id, "task_id": None})
        return run_id

    async def cancel_run(self, run_id: int) -> bool:
        with self.db.session() as conn:
            row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return False
            if row["status"] == "queued":
                cur = conn.execute(
                    "UPDATE runs SET status = 'cancelled', finished_at = ?, error_category = 'cancelled', error_summary = '队列中被取消' WHERE id = ?",
                    (utc_now_iso(), run_id),
                )
                cancelled_while_queued = cur.rowcount == 1
            else:
                cancelled_while_queued = False

        if cancelled_while_queued:
            self._emit_run_event(run_id, {"type": "done", "status": "cancelled"})
            self._emit_global_event({"type": "run_finished", "run_id": run_id, "status": "cancelled"})
            return True

        proc = self.active_procs.get(run_id)
        if row["status"] != "running":
            if proc is None or proc.returncode is not None:
                return False
            stopped = await _terminate_subprocess(proc)
            if stopped:
                self.active_procs.pop(run_id, None)
            return stopped

        self.cancelled_runs.add(run_id)
        if proc is not None and proc.returncode is None:
            stopped = await _terminate_subprocess(proc)
            if not stopped:
                logging.error("Subprocess for run #%s remained active after termination", run_id)
                return False
        return True

    async def _worker_loop(self, _worker_idx: int) -> None:
        cur_task = asyncio.current_task()
        while not self._stop_event.is_set():
            self._workers = [w for w in self._workers if not w.done()]
            if len(self._workers) > self._target_concurrency and cur_task in self._workers:
                self._workers.remove(cur_task)
                return
            try:
                run_id = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                await self._execute_run(run_id)
            except Exception as exc:
                print(f"[runner] unexpected error for run #{run_id}: {exc}", flush=True)
            finally:
                self.queue.task_done()

    async def _execute_run(self, run_id: int) -> None:
        with self.db.session() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not run or run["status"] != "queued":
                self.cancelled_runs.discard(run_id)
                return
            task = (
                conn.execute("SELECT * FROM tasks WHERE id = ?", (run["task_id"],)).fetchone()
                if run["task_id"] is not None
                else None
            )

        if run["task_id"] is not None and task is None:
            finished_at = utc_now_iso()
            with self.db.session() as conn:
                conn.execute(
                    """
                    UPDATE runs
                    SET status = 'cancelled', finished_at = ?, error_category = 'cancelled',
                        error_summary = '任务已删除，排队运行已取消'
                    WHERE id = ? AND status = 'queued'
                    """,
                    (finished_at, run_id),
                )
            self._emit_run_event(run_id, {"type": "done", "status": "cancelled"})
            self._emit_global_event({"type": "run_finished", "run_id": run_id, "status": "cancelled"})
            return

        if run_id in self.cancelled_runs:
            self.cancelled_runs.discard(run_id)
            return

        log_path = Path(run["log_file"] or (self.logs_dir / f"run-{run_id}.log"))
        log_fh: Any = None
        tmp_archive_path: Path | None = None
        tmp_conf_path: Path | None = None
        tmp_input_path: Path | None = None
        proc: asyncio.subprocess.Process | None = None
        archive_commit_attempted = False
        archive_write_error = ""
        target_archive_path: str | None = None
        finalized = False
        secret_values: list[str] = []
        t0 = time.monotonic()

        def write_and_emit(line_text: str) -> None:
            safe_line = redact_text(line_text, secret_values)
            if log_fh is not None:
                log_fh.write(safe_line + "\n")
                log_fh.flush()
            else:
                with log_path.open("a", encoding="utf-8") as lf:
                    lf.write(safe_line + "\n")
            self._emit_run_event(run_id, {"type": "log", "line": safe_line})

        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = log_path.open("a", encoding="utf-8")

            urls: list[str] = json.loads(run["urls_json"])
            simulate = bool(run["simulate"])

            settings = get_app_settings(self.db)
            base_conf = load_global_config(self.db)

            if task is not None:
                tkeys = task.keys()
                opts = {
                    "proxy_mode": task["proxy_mode"],
                    "proxy_url": task["proxy_url"],
                    "subdir": task["subdir"],
                    "skip_mode": task["skip_mode"],
                    "filename_format": task["filename_format"] if "filename_format" in tkeys else "",
                    "input_file": task["input_file"] if "input_file" in tkeys else "",
                    "extra_args": task["extra_args"],
                    "use_archive": bool(task["use_archive"]),
                    "archive_backfill": bool(task["archive_backfill"]) if "archive_backfill" in tkeys else False,
                    "archive_name": task["archive_name"] if "archive_name" in tkeys else "",
                    "archive_dedup_profiles": parse_dedup_profile_ids(task["archive_dedup_profiles_json"])
                    if "archive_dedup_profiles_json" in tkeys
                    else [],
                    "site_profiles": parse_site_profiles_map(task["site_profiles_json"]) if "site_profiles_json" in tkeys else {},
                    "postprocess_mode": task["postprocess_mode"],
                    "postprocess_date_field": task["postprocess_date_field"] if "postprocess_date_field" in tkeys else "",
                    "postprocess_command": task["postprocess_command"] if "postprocess_command" in tkeys else "",
                }
                previous_status = task["last_status"]
            else:
                raw_opts = (
                    run["adhoc_opts_json"]
                    if "adhoc_opts_json" in run.keys() and run["adhoc_opts_json"]
                    else self.db.get_setting(f"adhoc_opts:{run_id}")
                )
                opts = json.loads(raw_opts) if raw_opts else {}
                if self.db.get_setting(f"adhoc_opts:{run_id}") is not None:
                    self.db.delete_setting(f"adhoc_opts:{run_id}")
                previous_status = None

            selected_profiles = parse_site_profiles_map(opts.get("site_profiles"))
            resolved_profiles = resolve_profiles_for_run(self.db, selected_profiles)
            matched_sites = match_sites(
                urls,
                known_sites=list(resolved_profiles.keys()),
                input_file=str(opts.get("input_file", "") or ""),
            )
            eff_archive_name = str(opts.get("archive_name", "") or "").strip()
            if not eff_archive_name:
                for s in matched_sites:
                    prof = resolved_profiles.get(s)
                    if prof:
                        eff_archive_name = resolve_profile_archive_name(prof)
                        break
            target_archive_path = resolve_archive_path(eff_archive_name, get_data_dir())
            dedup_ids = parse_dedup_profile_ids(opts.get("archive_dedup_profiles"))
            extra_dedup_profiles = resolve_extra_dedup_profiles(
                self.db,
                dedup_ids,
                matched_sites=matched_sites,
                primary_profiles=resolved_profiles,
                target_archive_name=eff_archive_name,
            )
            use_archive_flag = bool(opts.get("use_archive", False))
            merged_pre_entries: set[str] | None = None
            effective_archive_path = target_archive_path
            if use_archive_flag and not simulate and extra_dedup_profiles:
                tmp_archive_path = get_data_dir() / f".runtime-archive-{run_id}-{uuid.uuid4().hex[:8]}.sqlite3"
                extra_paths = [
                    Path(resolve_archive_path(resolve_profile_archive_name(p), get_data_dir()))
                    for p in extra_dedup_profiles
                ]
                merged_pre_entries = await asyncio.to_thread(
                    prepare_merged_archive, Path(target_archive_path), extra_paths, tmp_archive_path
                )
                effective_archive_path = str(tmp_archive_path)

            runtime_conf = synthesize_runtime_config(
                base_conf,
                global_proxy=settings["global_proxy"],
                proxy_mode=opts.get("proxy_mode", "inherit"),
                proxy_url=opts.get("proxy_url", ""),
                subdir=opts.get("subdir", ""),
                skip_mode=opts.get("skip_mode", ""),
                filename_format=opts.get("filename_format", ""),
                use_archive=use_archive_flag,
                archive_backfill=bool(opts.get("archive_backfill", False)),
                archive_path=effective_archive_path,
                postprocess_mode=opts.get("postprocess_mode", "inherit"),
                postprocess_date_field=opts.get("postprocess_date_field", ""),
                postprocess_command=opts.get("postprocess_command", ""),
                postprocess_default_sites=settings["postprocess_default_sites"],
                postprocess_site_configs=settings.get("postprocess_site_configs"),
                site_profiles=resolved_profiles,
                download_dir=get_download_dir(),
            )
            secret_values = extract_secret_values(
                runtime_conf,
                extra_secrets=[opts.get("proxy_url", ""), settings["global_proxy"]],
            )

            tmp_conf_path = get_data_dir() / f".runtime-conf-{run_id}-{uuid.uuid4().hex[:8]}.json"
            write_private_text(tmp_conf_path, json.dumps(runtime_conf, ensure_ascii=False, indent=2))

            cmd = ["gallery-dl", "-c", str(tmp_conf_path)]
            if simulate:
                cmd.append("--simulate")
            extra_raw = str(opts.get("extra_args", "") or "").strip()
            extra_args_error = ""
            if extra_raw:
                try:
                    cmd.extend(shlex.split(extra_raw))
                except ValueError as exc:
                    # The API validates this on save; older rows may still hold bad quoting.
                    extra_args_error = f"额外参数无法解析（{exc}），已忽略全部额外参数，请到任务设置里检查引号: {extra_raw}"

            real_urls = [u for u in urls if u and not u.startswith("file:")]
            input_file_name = str(opts.get("input_file", "") or "").strip()
            cmd_desc = ""
            input_error = ""
            if input_file_name:
                try:
                    safe_name = validate_input_filename(input_file_name)
                    inp_path = get_inputs_dir() / safe_name
                    if not inp_path.is_file():
                        input_error = f"输入文件不存在: {inp_path}"
                    else:
                        input_text = await asyncio.to_thread(
                            inp_path.read_text, encoding="utf-8", errors="replace"
                        )
                        file_lines = [
                            ln.strip() for ln in input_text.splitlines()
                            if ln.strip() and not ln.strip().startswith("#")
                        ]
                        url_cnt = len(file_lines)
                        if real_urls:
                            combined = file_lines + real_urls
                            tmp_input_path = get_data_dir() / f".runtime-input-{run_id}-{uuid.uuid4().hex[:8]}.txt"
                            write_private_text(tmp_input_path, "\n".join(combined) + "\n")
                            cmd.extend(["-i", str(tmp_input_path)])
                            cmd_desc = (
                                f"gallery-dl {' '.join(shlex.quote(x) for x in cmd[3:-2])} "
                                f"-i <合并列表: {safe_name}({url_cnt}) + {len(real_urls)} 条 URL>"
                            )
                        elif url_cnt == 0:
                            input_error = f"输入文件中没有有效 URL: {inp_path}"
                        else:
                            cmd.extend(["-i", str(inp_path)])
                            cmd_desc = f"gallery-dl {' '.join(shlex.quote(x) for x in cmd[3:])} (共 {url_cnt} 条 URL)"
                except ValueError as exc:
                    input_error = str(exc)
            elif len(real_urls) > 5:
                tmp_input_path = get_data_dir() / f".runtime-input-{run_id}-{uuid.uuid4().hex[:8]}.txt"
                write_private_text(tmp_input_path, "\n".join(real_urls) + "\n")
                cmd.extend(["-i", str(tmp_input_path)])
                cmd_desc = f"gallery-dl {' '.join(shlex.quote(x) for x in cmd[3:-2])} -i <临时列表> (共 {len(real_urls)} 条 URL)"
            else:
                if real_urls:
                    cmd.extend(["--", *real_urls])
                cmd_desc = f"gallery-dl {' '.join(shlex.quote(x) for x in cmd[3:])}"

            started_at = utc_now_iso()
            t0 = time.monotonic()
            with self.db.session() as conn:
                conn.execute("UPDATE runs SET status = 'running', started_at = ? WHERE id = ?", (started_at, run_id))
            self._emit_global_event({"type": "run_started", "run_id": run_id})

            downloaded_files: list[str] = []
            skipped_count = 0
            postprocess_ok = 0
            postprocess_warn = 0
            errors: list[str] = []
            dl_dir = get_download_dir()

            self.live_runs[run_id] = {
                "started_mono": t0,
                "downloaded_count": 0,
                "skipped_count": 0,
                "postprocess_ok": 0,
                "postprocess_warn": 0,
                "files": downloaded_files,
            }
            last_sse_stats_ts = 0.0
            last_db_flush_ts = 0.0

            def flush_progress(force_sse: bool = False) -> None:
                nonlocal last_sse_stats_ts, last_db_flush_ts
                now_m = time.monotonic()
                dur = round(now_m - t0, 1)
                live = self.live_runs.get(run_id)
                if live is not None:
                    live["downloaded_count"] = len(downloaded_files)
                    live["skipped_count"] = skipped_count
                    live["postprocess_ok"] = postprocess_ok
                    live["postprocess_warn"] = postprocess_warn

                if force_sse or (now_m - last_sse_stats_ts >= 0.4):
                    last_sse_stats_ts = now_m
                    self._emit_run_event(
                        run_id,
                        {
                            "type": "stats",
                            "downloaded_count": len(downloaded_files),
                            "skipped_count": skipped_count,
                            "postprocess_ok": postprocess_ok,
                            "postprocess_warn": postprocess_warn,
                            "duration_sec": dur,
                        },
                    )

                if now_m - last_db_flush_ts >= 2.0:
                    last_db_flush_ts = now_m
                    with self.db.session() as c_prog:
                        c_prog.execute(
                            """
                            UPDATE runs
                            SET downloaded_count = ?, skipped_count = ?, postprocess_ok = ?, postprocess_warn = ?, duration_sec = ?
                            WHERE id = ?
                            """,
                            (len(downloaded_files), skipped_count, postprocess_ok, postprocess_warn, dur, run_id),
                        )

            write_and_emit(f"[{datetime.now().astimezone():%F %T %Z}] ===== 开始执行 Run #{run_id}: {run['task_name']} =====")
            if extra_args_error:
                write_and_emit(f"[manager][error] {extra_args_error}")
            if tmp_archive_path is not None and extra_dedup_profiles:
                extra_names = ", ".join(f"{p['site']}:{p['name']}" for p in extra_dedup_profiles)
                write_and_emit(f"[archive] 已加载额外去重来源: {extra_names}（仅读取，新增记录写回 {Path(target_archive_path).name}）")
            if input_error:
                errors.append(input_error)
                write_and_emit(f"[manager][error] {input_error}")
                exit_code: int | None = 1
            else:
                write_and_emit(f"[cmd] {cmd_desc}")
                exit_code = None

            idle_timeout = _subprocess_idle_timeout()
            max_duration = _subprocess_max_duration()
            timed_out = False
            try:
                if not input_error:
                    if run_id not in self.cancelled_runs:
                        spawn_task = asyncio.create_task(
                            asyncio.create_subprocess_exec(
                                *cmd,
                                stdout=asyncio.subprocess.PIPE,
                                stderr=asyncio.subprocess.STDOUT,
                                start_new_session=True,
                                limit=_SUBPROCESS_LINE_LIMIT,
                            )
                        )
                        try:
                            proc = await asyncio.shield(spawn_task)
                        except asyncio.CancelledError:
                            proc = await spawn_task
                            self.active_procs[run_id] = proc
                            self.cancelled_runs.add(run_id)
                            await asyncio.shield(_terminate_subprocess(proc))
                            raise
                        self.active_procs[run_id] = proc

                    if proc is None:
                        exit_code = -1
                    elif run_id in self.cancelled_runs:
                        await _terminate_subprocess(proc)
                        exit_code = proc.returncode
                    else:
                        assert proc.stdout is not None
                        while True:
                            elapsed = time.monotonic() - t0
                            remaining_total = max_duration - elapsed
                            if remaining_total <= 0:
                                timed_out = True
                                timeout_msg = f"执行总时长超过上限 ({int(max_duration)}s)，已强制终止子进程"
                                errors.append(timeout_msg)
                                write_and_emit(f"[manager][error] {timeout_msg}")
                                await _terminate_subprocess(proc)
                                break
                            step_timeout = min(idle_timeout, remaining_total) if idle_timeout > 0 else remaining_total
                            try:
                                raw_bytes = await asyncio.wait_for(_read_output_line(proc.stdout), timeout=step_timeout)
                            except asyncio.TimeoutError:
                                timed_out = True
                                is_total = (max_duration - (time.monotonic() - t0)) <= 0.05
                                timeout_msg = (
                                    f"执行总时长超过上限 ({int(max_duration)}s)，已强制终止子进程"
                                    if is_total
                                    else f"子进程超过 {idle_timeout:g}s 无输出，已判定挂起并强制终止"
                                )
                                errors.append(timeout_msg)
                                write_and_emit(f"[manager][error] {timeout_msg}")
                                await _terminate_subprocess(proc)
                                break
                            if not raw_bytes:
                                break
                            raw_line = raw_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
                            parsed = parse_gallery_dl_line(raw_line, dl_dir)
                            kind = parsed["kind"]
                            if kind == "downloaded_file":
                                downloaded_files.append(parsed["path"])
                                self._emit_run_event(run_id, {"type": "file", "file_path": parsed["path"]})
                                flush_progress(force_sse=True)
                            elif kind == "skipped_file":
                                skipped_count += 1
                                flush_progress()
                            elif kind == "postprocess_ok":
                                postprocess_ok += 1
                                flush_progress()
                            elif kind == "postprocess_warn":
                                postprocess_warn += 1
                                flush_progress()
                            elif kind == "error":
                                errors.append(parsed["message"])
                            write_and_emit(raw_line)

                        try:
                            exit_code = await asyncio.wait_for(proc.wait(), timeout=15.0)
                        except asyncio.TimeoutError:
                            await _terminate_subprocess(proc)
                            exit_code = proc.returncode
                        if timed_out and (exit_code is None or exit_code == 0):
                            exit_code = -1
            except asyncio.CancelledError:
                self.cancelled_runs.add(run_id)
                if proc is not None and proc.returncode is None:
                    await asyncio.shield(_terminate_subprocess(proc))
                raise
            except Exception as exc:
                errors.append(str(exc))
                # Never leave gallery-dl running unattended: nobody would drain its pipe or be able to cancel it.
                if proc is not None and proc.returncode is None:
                    try:
                        await _terminate_subprocess(proc)
                    except Exception as term_exc:
                        errors.append(f"终止子进程失败: {term_exc}")
                    exit_code = proc.returncode
                try:
                    write_and_emit(f"[manager][error] 进程执行异常: {exc}")
                except Exception:
                    logging.exception("Unable to write subprocess error for run #%s", run_id)
            finally:
                if proc is not None and proc.returncode is None:
                    try:
                        await _terminate_subprocess(proc)
                    except Exception as term_exc:
                        errors.append(f"终止子进程失败: {term_exc}")
            if tmp_archive_path is not None and merged_pre_entries is not None:
                archive_commit_attempted = True
                try:
                    added_entries = await asyncio.to_thread(
                        commit_merged_archive_delta,
                        tmp_archive_path,
                        Path(target_archive_path),
                        merged_pre_entries,
                    )
                    archive_success_message = f"[archive] 已将 {added_entries} 条新增去重记录写回 {Path(target_archive_path).name}"
                except Exception as exc:
                    archive_write_error = f"合并去重库回写失败: {exc}"
                    archive_success_message = ""
            else:
                archive_success_message = ""
            if proc is None or proc.returncode is not None:
                self.active_procs.pop(run_id, None)

            if archive_write_error:
                errors.append(archive_write_error)
                write_and_emit(f"[archive][error] {archive_write_error}，增量文件已保留供恢复")
            elif archive_success_message:
                write_and_emit(archive_success_message)

            dedup_deleted_count = 0
            dedup_deleted_paths: set[str] = set()
            if not simulate and downloaded_files and settings.get("payload_dedup_enabled", True):
                try:
                    dedup_res = await asyncio.to_thread(
                        dedup_downloaded_files,
                        self.db,
                        downloaded_files,
                        download_dir=dl_dir,
                        delete_duplicates=True,
                    )
                    for item in dedup_res["deleted"]:
                        dedup_deleted_paths.add(item["file_path"])
                        dedup_deleted_count += 1
                        write_and_emit(
                            f"[dedup][delete] 同站点载荷重复，已删除 {item['file_path']}（与已有文件一致: {item['matched_path']}）"
                        )
                    for err_s in dedup_res["errors"]:
                        write_and_emit(f"[dedup][warn] {err_s}")
                    if dedup_deleted_count > 0:
                        write_and_emit(
                            f"[dedup] 同站点精确去重完成：保留 {len(dedup_res['kept'])} 个，自动删除重复 {dedup_deleted_count} 个"
                        )
                except Exception as exc:
                    write_and_emit(f"[dedup][warn] 载荷去重异常，已跳过: {exc}")

            cancelled = run_id in self.cancelled_runs
            self.cancelled_runs.discard(run_id)
            duration_sec = round(time.monotonic() - t0, 2)
            finished_at = utc_now_iso()

            status, error_category, error_summary = classify_run_result(
                exit_code, errors, len(downloaded_files), cancelled
            )
            dedup_part = f", 去重删除={dedup_deleted_count}" if dedup_deleted_count > 0 else ""
            write_and_emit(
                f"[{datetime.now().astimezone():%F %T %Z}] ===== 执行结束: status={status}, exit={exit_code}, 新增={len(downloaded_files)}, 跳过={skipped_count}{dedup_part}, 耗时={duration_sec:.1f}s ====="
            )

            with self.db.session() as conn:
                conn.execute(
                    """
                    UPDATE runs
                    SET status = ?, exit_code = ?, finished_at = ?, duration_sec = ?,
                        downloaded_count = ?, skipped_count = ?, postprocess_ok = ?, postprocess_warn = ?,
                        dedup_deleted_count = ?, error_summary = ?, error_category = ?
                    WHERE id = ?
                    """,
                    (
                        status,
                        exit_code,
                        finished_at,
                        duration_sec,
                        len(downloaded_files),
                        skipped_count,
                        postprocess_ok,
                        postprocess_warn,
                        dedup_deleted_count,
                        error_summary,
                        error_category,
                        run_id,
                    ),
                )
                conn.executemany(
                    "INSERT INTO run_files (run_id, file_path, status, created_at) VALUES (?, ?, ?, ?)",
                    [
                        (
                            run_id,
                            fpath,
                            "deduplicated" if str(Path(fpath).resolve()) in dedup_deleted_paths or fpath in dedup_deleted_paths else "downloaded",
                            finished_at,
                        )
                        for fpath in downloaded_files
                    ],
                )
                if run["task_id"] is not None:
                    if status == "success":
                        conn.execute(
                            "UPDATE tasks SET last_run_id = ?, last_status = ?, last_run_at = ?, consecutive_failures = 0 WHERE id = ?",
                            (run_id, status, finished_at, run["task_id"]),
                        )
                    elif status != "cancelled":
                        conn.execute(
                            "UPDATE tasks SET last_run_id = ?, last_status = ?, last_run_at = ?, consecutive_failures = consecutive_failures + 1 WHERE id = ?",
                            (run_id, status, finished_at, run["task_id"]),
                        )
            finalized = True

            if log_fh is not None:
                log_fh.close()
                log_fh = None

            self.live_runs.pop(run_id, None)
            self._emit_run_event(
                run_id,
                {
                    "type": "stats",
                    "downloaded_count": len(downloaded_files),
                    "skipped_count": skipped_count,
                    "postprocess_ok": postprocess_ok,
                    "postprocess_warn": postprocess_warn,
                    "dedup_deleted_count": dedup_deleted_count,
                    "duration_sec": duration_sec,
                },
            )
            self._emit_run_event(run_id, {"type": "done", "status": status, "exit_code": exit_code})
            self._emit_global_event({"type": "run_finished", "run_id": run_id, "status": status})

            try:
                await asyncio.to_thread(
                    notifier.notify_run_finished,
                    self.db,
                    run_id=run_id,
                    task_id=run["task_id"],
                    task_name=run["task_name"],
                    status=status,
                    previous_status=previous_status,
                    error_category=error_category,
                    error_summary=error_summary,
                    downloaded_count=len(downloaded_files),
                    duration_sec=duration_sec,
                    global_proxy=settings["global_proxy"],
                )
            except Exception as exc:
                print(f"[notifier] failed to dispatch notification for run #{run_id}: {exc}", flush=True)

        except asyncio.CancelledError:
            self.cancelled_runs.add(run_id)
            if proc is not None and proc.returncode is None:
                try:
                    await asyncio.shield(_terminate_subprocess(proc))
                except Exception as term_exc:
                    logging.error("Failed to terminate subprocess for cancelled run #%s: %s", run_id, term_exc)

            if not finalized:
                if (
                    not archive_commit_attempted
                    and tmp_archive_path is not None
                    and merged_pre_entries is not None
                    and target_archive_path is not None
                ):
                    archive_commit_attempted = True
                    try:
                        await asyncio.to_thread(
                            commit_merged_archive_delta,
                            tmp_archive_path,
                            Path(target_archive_path),
                            merged_pre_entries,
                        )
                    except Exception as archive_exc:
                        archive_write_error = f"合并去重库回写失败: {archive_exc}"

                finished_at = utc_now_iso()
                summary = archive_write_error or "任务运行协程已取消"
                try:
                    with self.db.session() as conn:
                        conn.execute(
                            """
                            UPDATE runs
                            SET status = 'cancelled', finished_at = ?, duration_sec = ?,
                                error_category = 'cancelled', error_summary = ?
                            WHERE id = ? AND status IN ('queued', 'running')
                            """,
                            (finished_at, round(time.monotonic() - t0, 2), summary, run_id),
                        )
                except Exception as db_exc:
                    logging.exception("Failed to persist cancelled state for run #%s: %s", run_id, db_exc)
                self._emit_run_event(run_id, {"type": "done", "status": "cancelled"})
                self._emit_global_event({"type": "run_finished", "run_id": run_id, "status": "cancelled"})
                finalized = True
        except Exception as exc:
            err_msg = redact_text(str(exc), secret_values)[:400] or type(exc).__name__
            finished_at = utc_now_iso()
            dur = round(time.monotonic() - t0, 2)
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                write_and_emit(f"[manager][error] 运行内部异常中断: {err_msg}")
            except Exception:
                pass
            if not finalized:
                try:
                    with self.db.session() as conn:
                        conn.execute(
                            """
                            UPDATE runs
                            SET status = 'failed', finished_at = ?, duration_sec = ?,
                                error_summary = ?, error_category = 'internal_error'
                            WHERE id = ? AND status IN ('queued', 'running')
                            """,
                            (finished_at, dur, err_msg, run_id),
                        )
                        if run["task_id"] is not None:
                            conn.execute(
                                "UPDATE tasks SET last_run_id = ?, last_status = 'failed', last_run_at = ?, consecutive_failures = consecutive_failures + 1 WHERE id = ?",
                                (run_id, finished_at, run["task_id"]),
                            )
                except Exception as db_exc:
                    print(f"[runner] failed to persist fallback error state for run #{run_id}: {db_exc}", flush=True)
                self._emit_run_event(run_id, {"type": "done", "status": "failed", "exit_code": None})
                self._emit_global_event({"type": "run_finished", "run_id": run_id, "status": "failed"})
        finally:
            if proc is None or proc.returncode is not None:
                self.active_procs.pop(run_id, None)
            self.live_runs.pop(run_id, None)
            self.cancelled_runs.discard(run_id)
            if log_fh is not None:
                try:
                    log_fh.close()
                except Exception:
                    pass
            for tmp_p in (tmp_conf_path, tmp_input_path):
                if tmp_p is not None:
                    try:
                        tmp_p.unlink(missing_ok=True)
                    except Exception:
                        pass

    _STALE_RUNTIME_PATTERNS = (
        ".runtime-conf-*.json",
        ".runtime-input-*.txt",
        ".probe-conf-*.json",
    )

    def _cleanup_stale_runtime_files(self) -> int:
        """Delete per-run temp files left behind by a killed container (they may contain cookies).

        Called before any worker starts, so no live run can own these files.
        """
        removed = 0
        data_dir = get_data_dir()
        if not data_dir.is_dir():
            return 0
        for pattern in self._STALE_RUNTIME_PATTERNS:
            for path in data_dir.glob(pattern):
                try:
                    if path.is_file():
                        path.unlink()
                        removed += 1
                except OSError as exc:
                    logging.warning(f"Failed to remove stale runtime file {path}: {exc}")
        if removed:
            print(f"[runner] 已清理 {removed} 个上次异常退出残留的临时运行文件", flush=True)
        return removed

    def _cleanup_old_logs(self, retention_days: int) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        for path in self.logs_dir.glob("run-*.log"):
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
                if mtime < cutoff:
                    path.unlink(missing_ok=True)
            except Exception:
                pass

    def _cleanup_old_history(self, retention_days: int) -> dict[str, int]:
        """Prune expired run history while preserving active runs and task pointers."""
        retention = max(1, min(365, int(retention_days)))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention)).isoformat(timespec="seconds")
        self._cleanup_old_logs(retention)
        with self.db.session() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET last_run_id = (
                    SELECT r.id FROM runs AS r
                    WHERE r.task_id = tasks.id AND r.created_at >= ?
                    ORDER BY r.id DESC LIMIT 1
                )
                WHERE last_run_id IN (
                    SELECT id FROM runs WHERE created_at < ? AND status NOT IN ('running', 'queued')
                )
                """,
                (cutoff, cutoff),
            )
            old_runs = conn.execute(
                "DELETE FROM runs WHERE created_at < ? AND status NOT IN ('running', 'queued')", (cutoff,)
            ).rowcount
            old_notifications = conn.execute(
                "DELETE FROM notification_logs WHERE created_at < ?", (cutoff,)
            ).rowcount
            conn.execute(
                """
                DELETE FROM alert_states
                WHERE (alert_key LIKE 'run:%' AND NOT EXISTS (
                    SELECT 1 FROM runs WHERE alert_states.alert_key = 'run:' || runs.id
                ))
                   OR (alert_key LIKE 'notif:%' AND NOT EXISTS (
                    SELECT 1 FROM notification_logs
                    WHERE alert_states.alert_key = 'notif:' || notification_logs.id
                ))
                """
            )
            old_alert_states = conn.execute("SELECT changes()").fetchone()[0]
        return {
            "runs": max(0, old_runs),
            "notification_logs": max(0, old_notifications),
            "alert_states": int(old_alert_states),
        }

    async def _scheduler_loop(self) -> None:
        last_minute: datetime | None = None
        while not self._stop_event.is_set():
            now_local = datetime.now().astimezone()
            cur_minute = now_local.replace(second=0, microsecond=0)
            if cur_minute != last_minute:
                previous_minute = last_minute
                settings = get_app_settings(self.db)
                if not settings["scheduler_paused"]:
                    with self.db.session() as conn:
                        rows = conn.execute("SELECT id, cron_expr FROM tasks WHERE enabled = 1").fetchall()
                    for minute in _minutes_to_check(previous_minute, cur_minute):
                        for row in rows:
                            try:
                                spec = cron_mod.parse_cron(row["cron_expr"])
                                if cron_mod.matches(minute, spec):
                                    self.enqueue_task(int(row["id"]), trigger_type="cron")
                            except Exception as exc:
                                print(f"[scheduler] invalid cron for task #{row['id']}: {exc}", flush=True)
                last_minute = cur_minute

                # Daily log cleanup at 03:00 local time
                if cur_minute.hour == 3 and cur_minute.minute == 0:
                    if not self._cleanup_done_today:
                        try:
                            cleanup = await asyncio.to_thread(
                                self._cleanup_old_history, int(settings["log_retention_days"])
                            )
                            logging.info("Pruned old history: %s", cleanup)
                            self._cleanup_done_today = True
                        except Exception as exc:
                            logging.warning(f"Failed to cleanup old logs: {exc}")
                else:
                    self._cleanup_done_today = False

            next_min = (datetime.now().astimezone().replace(second=0, microsecond=0) + timedelta(minutes=1))
            sleep_sec = max(0.5, min(5.0, (next_min - datetime.now().astimezone()).total_seconds()))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_sec)
            except asyncio.TimeoutError:
                pass
