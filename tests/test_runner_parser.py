import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db import Database
from app.runner import TaskManager, _minutes_to_check, classify_run_result, parse_gallery_dl_line, tail_log_lines


class RunnerParserTests(unittest.TestCase):
    def test_scheduler_minutes_include_current_and_catch_up(self):
        current = datetime(2026, 12, 4, 12, 5, tzinfo=timezone.utc)
        self.assertEqual(
            _minutes_to_check(datetime(2026, 12, 4, 12, 2, tzinfo=timezone.utc), current),
            [
                datetime(2026, 12, 4, 12, 3, tzinfo=timezone.utc),
                datetime(2026, 12, 4, 12, 4, tzinfo=timezone.utc),
                current,
            ],
        )
        self.assertEqual(_minutes_to_check(None, current), [current])
        self.assertEqual(_minutes_to_check(current, current), [])

    def test_parse_lines_distinguishes_downloaded_vs_skipped(self):
        dl = parse_gallery_dl_line("/gallery-dl/twitter/user/img.jpg", "/gallery-dl")
        self.assertEqual(dl["kind"], "downloaded_file")
        self.assertEqual(dl["path"], "/gallery-dl/twitter/user/img.jpg")

        sk = parse_gallery_dl_line("# /gallery-dl/twitter/user/old.jpg", "/gallery-dl")
        self.assertEqual(sk["kind"], "skipped_file")

        pp = parse_gallery_dl_line("[postprocess][ok] exiftool (image) /gallery-dl/twitter/user/img.jpg", "/gallery-dl")
        self.assertEqual(pp["kind"], "postprocess_ok")

        err = parse_gallery_dl_line("[rule34][error] ChallengeError: Cloudflare challenge (403 Forbidden)", "/gallery-dl")
        self.assertEqual(err["kind"], "error")

    def test_classify_run_result(self):
        self.assertEqual(classify_run_result(0, [], 2, False)[0], "success")
        self.assertEqual(classify_run_result(8, ["ChallengeError: Cloudflare challenge (403 Forbidden)"], 3, False)[0], "partial")
        self.assertEqual(classify_run_result(8, ["ChallengeError: Cloudflare challenge (403 Forbidden)"], 0, False)[0], "failed")
        self.assertEqual(classify_run_result(16, ["401 Unauthorized"], 0, False)[0], "auth_error")
        self.assertEqual(classify_run_result(143, [], 0, True)[0], "cancelled")

    def test_task_manager_live_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()
            mgr = TaskManager(db)
            self.assertIsNone(mgr.get_live_snapshot(99))
            mgr.live_runs[99] = {
                "started_mono": time.monotonic() - 2.0,
                "downloaded_count": 2,
                "skipped_count": 5,
                "postprocess_ok": 1,
                "postprocess_warn": 0,
                "files": ["/gallery-dl/a.jpg", "/gallery-dl/b.mp4"],
            }
            snap = mgr.get_live_snapshot(99)
            self.assertIsNotNone(snap)
            self.assertEqual(snap["downloaded_count"], 2)
            self.assertEqual(snap["skipped_count"], 5)
            self.assertGreaterEqual(snap["duration_sec"], 1.5)
            self.assertEqual(snap["files"], ["/gallery-dl/a.jpg", "/gallery-dl/b.mp4"])
            mgr.live_runs.pop(99, None)
            self.assertIsNone(mgr.get_live_snapshot(99))

    def test_tail_log_lines(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(tail_log_lines(None, max_lines=100), ([], False))
            self.assertEqual(tail_log_lines(root / "missing.log", max_lines=100), ([], False))

            empty = root / "empty.log"
            empty.write_bytes(b"")
            self.assertEqual(tail_log_lines(empty, max_lines=100), ([], False))

            short = root / "short.log"
            short.write_text("line 1\nline 2\nline 3\n", encoding="utf-8")
            self.assertEqual(tail_log_lines(short, max_lines=10), (["line 1", "line 2", "line 3"], False))

            # Multi-chunk UTF-8 file (>150 KB, 3000+ lines) to exercise backwards chunking & line boundary alignment
            big = root / "big.log"
            lines = [f"[{i:04d}] 测试中文日志路径 /gallery-dl/twitter/user/文件_{i:04d}.jpg" for i in range(3200)]
            big.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertGreater(big.stat().st_size, 150 * 1024)

            tail, truncated = tail_log_lines(big, max_lines=300)
            self.assertTrue(truncated)
            self.assertEqual(len(tail), 300)
            self.assertEqual(tail, lines[-300:])

    def test_cleanup_old_history_preserves_active_runs_and_repairs_task_pointer(self):
        # _cleanup_old_history also prunes get_data_dir()/logs, so DATA_DIR must point into the
        # temp dir: the default "/data" does not exist on a CI runner (B-CI1).
        old_data_dir = os.environ.get("DATA_DIR")

        def _restore_data_dir() -> None:
            if old_data_dir is None:
                os.environ.pop("DATA_DIR", None)
            else:
                os.environ["DATA_DIR"] = old_data_dir

        self.addCleanup(_restore_data_dir)
        with tempfile.TemporaryDirectory() as td:
            os.environ["DATA_DIR"] = td
            root = Path(td)
            db = Database(root / "app.db")
            db.init_schema()
            now = datetime.now(timezone.utc)
            old_time = (now - timedelta(days=3)).isoformat(timespec="seconds")
            recent_time = (now - timedelta(hours=1)).isoformat(timespec="seconds")
            task_created = now.isoformat(timespec="seconds")

            with db.session() as conn:
                conn.execute(
                    "INSERT INTO tasks (name, urls_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("retained task", "[]", task_created, task_created),
                )
                task_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                old_run_id = conn.execute(
                    "INSERT INTO runs (task_id, task_name, trigger_type, urls_json, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (task_id, "retained task", "manual", "[]", "success", old_time),
                ).lastrowid
                recent_run_id = conn.execute(
                    "INSERT INTO runs (task_id, task_name, trigger_type, urls_json, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (task_id, "retained task", "manual", "[]", "success", recent_time),
                ).lastrowid
                active_run_id = conn.execute(
                    "INSERT INTO runs (task_id, task_name, trigger_type, urls_json, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (task_id, "retained task", "manual", "[]", "running", old_time),
                ).lastrowid
                conn.execute("UPDATE tasks SET last_run_id = ? WHERE id = ?", (old_run_id, task_id))
                conn.execute(
                    "INSERT INTO run_files (run_id, file_path, status, created_at) VALUES (?, ?, ?, ?)",
                    (old_run_id, "old.jpg", "downloaded", old_time),
                )
                conn.execute(
                    "INSERT INTO notification_logs (run_id, channel, status, created_at) VALUES (?, ?, ?, ?)",
                    (old_run_id, "test", "failed", old_time),
                )
                notification_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.executemany(
                    "INSERT INTO alert_states (alert_key) VALUES (?)",
                    [(f"run:{old_run_id}",), (f"run:{active_run_id}",), (f"notif:{notification_id}",), ("run:999999",)],
                )

            result = TaskManager(db)._cleanup_old_history(1)

            with db.session() as conn:
                remaining_runs = {row[0] for row in conn.execute("SELECT id FROM runs")}
                task_pointer = conn.execute("SELECT last_run_id FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
                remaining_files = conn.execute("SELECT COUNT(*) FROM run_files").fetchone()[0]
                remaining_notifications = conn.execute("SELECT COUNT(*) FROM notification_logs").fetchone()[0]
                remaining_alerts = {row[0] for row in conn.execute("SELECT alert_key FROM alert_states")}

            self.assertEqual(result, {"runs": 1, "notification_logs": 1, "alert_states": 3})
            self.assertEqual(remaining_runs, {recent_run_id, active_run_id})
            self.assertEqual(task_pointer, recent_run_id)
            self.assertEqual(remaining_files, 0)
            self.assertEqual(remaining_notifications, 0)
            self.assertEqual(remaining_alerts, {f"run:{active_run_id}"})

    def test_run_history_indexes_are_migrated(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()
            with db.session() as conn:
                indexes = {str(row[1]) for row in conn.execute("PRAGMA index_list(runs)")}
                self.assertIn("idx_runs_task_id_desc", indexes)
                self.assertIn("idx_runs_status", indexes)
                self.assertNotIn("idx_runs_task_id", indexes)
                plan = conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM runs WHERE task_id = ? ORDER BY id DESC LIMIT 10",
                    (1,),
                ).fetchall()
            self.assertTrue(any("idx_runs_task_id_desc" in str(row[3]) for row in plan))


if __name__ == "__main__":
    unittest.main()
