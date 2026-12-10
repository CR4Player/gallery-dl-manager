import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from app.api import create_app
except ImportError:
    create_app = None
from app.config_manager import (
    commit_merged_archive_delta,
    get_app_settings,
    get_postprocess_site_configs,
    get_site_icon_configs,
    get_site_icons_dir,
    load_global_config,
    prepare_merged_archive,
    recover_merged_archive_deltas,
    read_archive_entries,
    resolve_archive_path,
    save_global_config,
    save_input_file,
    save_postprocess_site_configs,
    synthesize_runtime_config,
)
from app.db import Database, utc_now_iso
from app.insights import compute_effective_config, list_available_extractors
from app.runner import TaskManager
from app.site_profiles import ensure_site_profiles_migrated, list_site_profiles, resolve_profiles_for_run
from app.site_schema import get_extractor_builtin_defaults, get_site_schema


async def asgi_request(
    app,
    method: str,
    path: str,
    *,
    body: dict | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    raw_headers: list[tuple[bytes, bytes]] = []
    hdrs = dict(headers or {})
    if method in ("POST", "PUT", "DELETE", "PATCH"):
        hdrs.setdefault("X-Requested-With", "fetch")
    payload = b""
    if raw_body is not None:
        payload = raw_body
        hdrs.setdefault("Content-Length", str(len(payload)))
    elif body is not None:
        payload = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Content-Length", str(len(payload)))
    for k, v in hdrs.items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path.split("?", 1)[0],
        "raw_path": path.split("?", 1)[0].encode("latin-1"),
        "query_string": (path.split("?", 1)[1] if "?" in path else "").encode("latin-1"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8766),
    }

    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        return {"type": "http.disconnect"}

    status_code = 500
    resp_headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def send(message):
        nonlocal status_code, resp_headers
        if message["type"] == "http.response.start":
            status_code = int(message["status"])
            resp_headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, b"".join(chunks)


class ApiAndRunnerFixesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.dl_dir = self.root / "downloads"
        self.data_dir.mkdir()
        self.dl_dir.mkdir()
        self.env_patch = patch.dict(
            "os.environ",
            {
                "DATA_DIR": str(self.data_dir),
                "DOWNLOAD_DIR": str(self.dl_dir),
                "WEB_AUTH_DISABLED": "true",
            },
        )
        self.env_patch.start()
        self.db = Database(self.data_dir / "app.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_read_output_line_survives_overlong_lines(self) -> None:
        """B-H1: a >limit line used to raise ValueError and leave gallery-dl running unsupervised."""
        import sys

        from app.runner import _read_output_line

        async def _scenario() -> bytes:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "import sys; sys.stdout.write('x' * 70000 + '\\nafter\\n')",
                stdout=asyncio.subprocess.PIPE, limit=1024,
            )
            chunks = []
            while chunk := await _read_output_line(proc.stdout):
                chunks.append(chunk)
            await proc.wait()
            return b"".join(chunks)

        out = asyncio.run(_scenario())
        self.assertEqual(out.replace(b"\r\n", b"\n"), b"x" * 70000 + b"\nafter\n")

    def test_stale_runtime_files_cleaned_on_start(self) -> None:
        """B-H2: temp configs (with cookies) left by a SIGKILLed container are removed at startup."""
        stale = [".runtime-conf-3-ab.json", ".runtime-input-3-ab.txt", ".probe-conf-cd.json"]
        archive_delta = [".runtime-archive-3-ab.sqlite3", ".runtime-archive-3-ab.sqlite3-wal"]
        keep = ["archive.sqlite3", "notes.runtime-conf.json"]
        for name in stale + archive_delta + keep:
            (self.data_dir / name).write_text("{}")
        mgr = TaskManager(self.db)
        self.assertEqual(mgr._cleanup_stale_runtime_files(), len(stale))
        for name in stale:
            self.assertFalse((self.data_dir / name).exists(), name)
        for name in archive_delta:
            self.assertTrue((self.data_dir / name).exists(), name)
        for name in keep:
            self.assertTrue((self.data_dir / name).exists(), name)

    def test_archive_delta_recovery_is_idempotent(self) -> None:
        target = self.data_dir / "archive.sqlite3"
        temporary = self.data_dir / ".runtime-archive-12-a1b2.sqlite3"
        conn = sqlite3.connect(target)
        try:
            conn.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
            conn.execute("INSERT INTO archive (entry) VALUES ('twitter_existing_1')")
            conn.commit()
        finally:
            conn.close()
        baseline = prepare_merged_archive(target, [], temporary)
        self.assertEqual(baseline, {"twitter_existing_1"})
        conn = sqlite3.connect(temporary)
        try:
            conn.execute("INSERT INTO archive (entry) VALUES ('twitter_added_2')")
            conn.commit()
        finally:
            conn.close()

        self.assertEqual(recover_merged_archive_deltas(self.data_dir), (1, 0))
        self.assertEqual(read_archive_entries(target), {"twitter_existing_1", "twitter_added_2"})
        self.assertFalse(temporary.exists())
        self.assertEqual(recover_merged_archive_deltas(self.data_dir), (0, 0))

    def test_archive_delta_is_preserved_when_target_write_fails(self) -> None:
        target = self.data_dir / "broken.sqlite3"
        temporary = self.data_dir / ".runtime-archive-13-a1b2.sqlite3"
        prepare_merged_archive(target, [], temporary)
        conn = sqlite3.connect(temporary)
        try:
            conn.execute("INSERT INTO archive (entry) VALUES ('twitter_added_3')")
            conn.commit()
        finally:
            conn.close()
        target.write_text("not a sqlite database", encoding="utf-8")

        original_connect = sqlite3.connect

        def fail_target_connection(database, *args, **kwargs):
            if str(database) == str(target):
                raise sqlite3.OperationalError("injected target write failure")
            return original_connect(database, *args, **kwargs)

        with patch("app.config_manager.sqlite3.connect", side_effect=fail_target_connection):
            with self.assertRaises(sqlite3.OperationalError):
                commit_merged_archive_delta(temporary, target)
        self.assertTrue(temporary.exists())

    def test_prepare_archive_refuses_to_replace_existing_delta(self) -> None:
        temporary = self.data_dir / ".runtime-archive-14-a1b2.sqlite3"
        temporary.write_bytes(b"keep for recovery")

        with self.assertRaises(FileExistsError):
            prepare_merged_archive(self.data_dir / "archive.sqlite3", [], temporary)
        self.assertEqual(temporary.read_bytes(), b"keep for recovery")

    def test_recovery_preserves_legacy_delta_without_metadata(self) -> None:
        temporary = self.data_dir / ".runtime-archive-15-a1b2.sqlite3"
        conn = sqlite3.connect(temporary)
        try:
            conn.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
            conn.execute("INSERT INTO archive (entry) VALUES ('twitter_added_4')")
            conn.commit()
        finally:
            conn.close()

        recovered, preserved = recover_merged_archive_deltas(self.data_dir)
        self.assertEqual((recovered, preserved), (0, 1))
        self.assertTrue(temporary.exists())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_deleting_task_cancels_its_queued_runs(self) -> None:
        app = create_app(self.db)
        now = utc_now_iso()
        with self.db.session() as conn:
            task_id = int(
                conn.execute(
                    "INSERT INTO tasks (name, urls_json, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    ("queued task", '["https://x.com/a"]', now, now),
                ).lastrowid
            )
            run_id = int(
                conn.execute(
                    """
                    INSERT INTO runs (task_id, task_name, trigger_type, urls_json, status, created_at)
                    VALUES (?, 'queued task', 'manual', '["https://x.com/a"]', 'queued', ?)
                    """,
                    (task_id, now),
                ).lastrowid
            )

        status, _, _ = asyncio.run(asgi_request(app, "DELETE", f"/api/tasks/{task_id}"))
        self.assertEqual(status, 200)
        asyncio.run(TaskManager(self.db)._execute_run(run_id))
        with self.db.session() as conn:
            run = conn.execute("SELECT status, error_summary FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(run["status"], "cancelled")
        self.assertIn("任务已删除", run["error_summary"])

    def test_cancel_during_subprocess_creation_terminates_child(self) -> None:
        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(urls=["https://x.com/a"])
        spawn_started = asyncio.Event()
        finish_spawn = asyncio.Event()

        class FakeProc:
            pid = 99996
            returncode = None

            def __init__(self):
                self.terminated = False

            def terminate(self):
                self.terminated = True
                self.returncode = -15

            def kill(self):
                self.terminated = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        proc = FakeProc()

        async def fake_exec(*_cmd, **_kwargs):
            spawn_started.set()
            await finish_spawn.wait()
            return proc

        async def scenario():
            with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
                run_task = asyncio.create_task(mgr._execute_run(run_id))
                await spawn_started.wait()
                self.assertTrue(await mgr.cancel_run(run_id))
                finish_spawn.set()
                await run_task

        asyncio.run(scenario())
        self.assertTrue(proc.terminated)
        self.assertNotIn(run_id, mgr.active_procs)
        self.assertNotIn(run_id, mgr.cancelled_runs)
        with self.db.session() as conn:
            row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(row["status"], "cancelled")

    def test_unterminated_child_remains_tracked_after_run_finishes(self) -> None:
        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(urls=["https://x.com/a"])
        spawn_started = asyncio.Event()
        finish_spawn = asyncio.Event()

        class FakeProc:
            pid = 99994
            returncode = None
            stdout = None

        proc = FakeProc()

        async def fake_exec(*_cmd, **_kwargs):
            spawn_started.set()
            await finish_spawn.wait()
            return proc

        async def termination_stalls(_proc):
            return False

        async def scenario():
            with (
                patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
                patch("app.runner._terminate_subprocess", side_effect=termination_stalls),
            ):
                run_task = asyncio.create_task(mgr._execute_run(run_id))
                await spawn_started.wait()
                self.assertTrue(await mgr.cancel_run(run_id))
                finish_spawn.set()
                await run_task

        asyncio.run(scenario())
        self.assertIs(mgr.active_procs.get(run_id), proc)
        with self.db.session() as conn:
            row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(row["status"], "cancelled")

    def test_worker_cancellation_terminates_child_and_records_cancelled(self) -> None:
        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(urls=["https://x.com/a"])
        output_reading = asyncio.Event()

        class HangingStdout:
            async def readuntil(self, _separator=b"\n"):
                output_reading.set()
                await asyncio.Future()

        class FakeProc:
            pid = 99995
            returncode = None

            def __init__(self):
                self.stdout = HangingStdout()
                self.terminated = False

            def terminate(self):
                self.terminated = True
                self.returncode = -15

            def kill(self):
                self.terminated = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        proc = FakeProc()

        async def fake_exec(*_cmd, **_kwargs):
            return proc

        async def scenario():
            with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
                run_task = asyncio.create_task(mgr._execute_run(run_id))
                await output_reading.wait()
                run_task.cancel()
                await run_task

        asyncio.run(scenario())
        self.assertTrue(proc.terminated)
        self.assertNotIn(run_id, mgr.active_procs)
        with self.db.session() as conn:
            row = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(row["status"], "cancelled")

    def test_combined_urls_and_input_file_effective_and_execution(self) -> None:
        save_input_file("batch.txt", "https://x.com/user1/likes\nhttps://x.com/user2/likes\n")
        eff = compute_effective_config(
            self.db,
            {"urls": "https://bsky.app/profile/alice", "input_file": "batch.txt"},
        )
        self.assertIn("-i /data/inputs/batch.txt", eff["command"])
        self.assertIn("2 + 1 条 URL", eff["command"])
        self.assertEqual(eff["sites"], ["bluesky", "twitter"])

        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(
            urls=["https://bsky.app/profile/alice"],
            input_file="batch.txt",
            subdir="mixed",
        )

        captured: dict[str, object] = {}

        class FakeProc:
            pid = 99999
            returncode = 0

            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_eof()

            async def wait(self):
                return 0

        async def fake_exec(*cmd, **kwargs):
            captured["cmd"] = list(cmd)
            if "-i" in cmd:
                idx = cmd.index("-i")
                captured["input_content"] = Path(cmd[idx + 1]).read_text(encoding="utf-8")
            return FakeProc()

        with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
            asyncio.run(mgr._execute_run(run_id))

        self.assertIn("-i", captured["cmd"])
        self.assertNotIn("--", captured["cmd"])
        content = str(captured.get("input_content", ""))
        self.assertIn("https://x.com/user1/likes", content)
        self.assertIn("https://x.com/user2/likes", content)
        self.assertIn("https://bsky.app/profile/alice", content)

    def test_execute_run_persists_downloaded_run_files(self) -> None:
        mgr = TaskManager(self.db)
        run_id = mgr.enqueue_adhoc(urls=["https://x.com/user/likes"])
        dl_prefix = str(self.dl_dir).rstrip("/") + "/"

        class FakeProc:
            pid = 99998
            returncode = 0

            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_data(f"{dl_prefix}twitter/user/img1.jpg\n".encode("utf-8"))
                self.stdout.feed_data(f"{dl_prefix}twitter/user/vid2.mp4\n".encode("utf-8"))
                self.stdout.feed_data(f"# {dl_prefix}twitter/user/old.jpg\n".encode("utf-8"))
                self.stdout.feed_eof()

            async def wait(self):
                return 0

        async def fake_exec(*_cmd, **_kwargs):
            return FakeProc()

        with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
            asyncio.run(mgr._execute_run(run_id))

        with self.db.session() as conn:
            run_row = conn.execute(
                "SELECT status, exit_code, downloaded_count, skipped_count, error_category, error_summary "
                "FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            file_rows = conn.execute(
                "SELECT file_path, status, created_at FROM run_files WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()

        self.assertIsNotNone(run_row)
        self.assertEqual(run_row["status"], "success")
        self.assertEqual(run_row["exit_code"], 0)
        self.assertEqual(run_row["downloaded_count"], 2)
        self.assertEqual(run_row["skipped_count"], 1)
        self.assertEqual(run_row["error_category"], "")
        self.assertEqual(run_row["error_summary"], "")
        self.assertEqual(
            [row["file_path"] for row in file_rows],
            [f"{dl_prefix}twitter/user/img1.jpg", f"{dl_prefix}twitter/user/vid2.mp4"],
        )
        self.assertTrue(all(row["status"] == "downloaded" and bool(row["created_at"]) for row in file_rows))

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_adhoc_retry_preserves_options_and_input_file(self) -> None:
        save_input_file("list1.txt", "https://x.com/u/likes\n")
        app = create_app(self.db)

        async def _scenario():
            st, _, body = await asgi_request(
                app,
                "POST",
                "/api/download",
                body={
                    "urls": [],
                    "input_file": "list1.txt",
                    "proxy_mode": "custom",
                    "proxy_url": "http://127.0.0.1:7890",
                    "subdir": "my-sub",
                    "skip_mode": "abort:5",
                    "filename_format": "{id}.{extension}",
                    "extra_args": "--range 1-10",
                    "use_archive": True,
                    "archive_backfill": True,
                    "postprocess_mode": "enabled",
                    "postprocess_date_field": "{date:%Y-%m-%d}",
                    "simulate": True,
                    "name": "测试临时",
                },
            )
            self.assertEqual(st, 201)
            run_id = json.loads(body)["run_id"]

            st2, _, body2 = await asgi_request(app, "POST", f"/api/runs/{run_id}/retry", body={})
            self.assertEqual(st2, 200)
            retry_id = json.loads(body2)["run_id"]
            self.assertNotEqual(retry_id, run_id)

            with self.db.session() as conn:
                row = conn.execute("SELECT * FROM runs WHERE id = ?", (retry_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["urls_json"], json.dumps(["file:list1.txt"]))
            self.assertEqual(row["simulate"], 1)
            opts = json.loads(row["adhoc_opts_json"])
            self.assertEqual(opts["input_file"], "list1.txt")
            self.assertEqual(opts["proxy_mode"], "custom")
            self.assertEqual(opts["proxy_url"], "http://127.0.0.1:7890")
            self.assertEqual(opts["subdir"], "my-sub")
            self.assertEqual(opts["skip_mode"], "abort:5")
            self.assertEqual(opts["filename_format"], "{id}.{extension}")
            self.assertEqual(opts["extra_args"], "--range 1-10")
            self.assertTrue(opts["use_archive"])
            self.assertTrue(opts["archive_backfill"])
            self.assertEqual(opts["postprocess_mode"], "enabled")
            self.assertEqual(opts["postprocess_date_field"], "{date:%Y-%m-%d}")

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_delete_site_cleans_postprocess_config(self) -> None:
        save_global_config(self.db, {"extractor": {"pixiv": {"username": "alice"}}})
        save_postprocess_site_configs(
            self.db,
            {
                "twitter": {"enabled": True, "mode": "builtin"},
                "pixiv": {"enabled": True, "mode": "builtin"},
            },
        )
        app = create_app(self.db)

        st, _, _ = asyncio.run(asgi_request(app, "DELETE", "/api/config/site/pixiv"))
        self.assertEqual(st, 200)
        settings = get_app_settings(self.db)
        pp_cfgs = get_postprocess_site_configs(self.db, settings["postprocess_default_sites"])
        self.assertNotIn("pixiv", pp_cfgs)
        self.assertIn("twitter", pp_cfgs)

    def test_reconfigure_concurrency_scales_up_and_down(self) -> None:
        mgr = TaskManager(self.db)

        async def _scenario():
            await mgr.start()
            try:
                self.assertEqual(len(mgr._workers), 1)
                mgr.reconfigure_concurrency(3)
                self.assertEqual(len(mgr._workers), 3)
                mgr.reconfigure_concurrency(1)
                # Excess idle workers exit after queue.get() 1s timeout
                await asyncio.sleep(1.3)
                alive = [w for w in mgr._workers if not w.done()]
                self.assertEqual(len(alive), 1)
            finally:
                await mgr.stop()

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_web_pages_and_static_assets_smoke(self) -> None:
        app = create_app(self.db)

        async def _scenario():
            for path, expected_ct in (
                ("/health", "application/json"),
                ("/", "text/html"),
                ("/static/app.css", "text/css"),
                ("/static/js/main.js", "javascript"),
                ("/static/js/icons.js", "javascript"),
                ("/static/js/ui.js", "javascript"),
                ("/api/dashboard", "application/json"),
                ("/api/sites/health", "application/json"),
                ("/api/extractors", "application/json"),
                ("/api/tasks", "application/json"),
                ("/api/runs", "application/json"),
                ("/api/config/overview", "application/json"),
                ("/api/notifications", "application/json"),
            ):
                st, hdrs, _ = await asgi_request(app, "GET", path)
                self.assertEqual(st, 200, f"GET {path} returned {st}")
                self.assertIn(expected_ct, hdrs.get("content-type", ""), f"{path} headers={hdrs}")

        asyncio.run(_scenario())

    def test_list_available_extractors_contains_presets(self) -> None:
        items = list_available_extractors()
        by_site = {item["site"]: item for item in items}
        for key in ("twitter", "pixiv", "bluesky", "mastodon"):
            self.assertIn(key, by_site)
            self.assertTrue(by_site[key]["label"])
            self.assertIsInstance(by_site[key]["domains"], list)

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_site_icon_config_upload_serve_and_cleanup(self) -> None:
        save_global_config(self.db, {"extractor": {"twitter": {"username": "alice"}}})
        app = create_app(self.db)

        def _multipart(filename: str, content: bytes, ctype: str = "image/png") -> tuple[dict[str, str], bytes]:
            boundary = "----TestBoundary7e12"
            body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
            return {"Content-Type": f"multipart/form-data; boundary={boundary}"}, body

        async def _scenario() -> None:
            st, _, _ = await asgi_request(
                app,
                "PUT",
                "/api/config/site/twitter",
                body={"icon_config": {"provider": "selfh.st", "slug": "x", "variant": "light"}},
            )
            self.assertEqual(st, 200)

            st_get, _, body_get = await asgi_request(app, "GET", "/api/config/site/twitter")
            self.assertEqual(st_get, 200)
            self.assertEqual(
                json.loads(body_get)["icon_config"],
                {"provider": "selfh.st", "slug": "x", "variant": "light", "file": ""},
            )

            st_health, _, body_health = await asgi_request(app, "GET", "/api/sites/health")
            self.assertEqual(st_health, 200)
            tw_item = next(s for s in json.loads(body_health)["sites"] if s["site"] == "twitter")
            self.assertEqual(tw_item["icon_config"]["provider"], "selfh.st")
            self.assertEqual(tw_item["icon_config"]["variant"], "light")

            # Invalid extension rejected
            hdrs_bad, raw_bad = _multipart("evil.exe", b"MZ\x90\x00", "application/octet-stream")
            st_bad, _, _ = await asgi_request(
                app, "POST", "/api/config/site/twitter/icon/upload", raw_body=raw_bad, headers=hdrs_bad
            )
            self.assertEqual(st_bad, 400)

            # Valid PNG upload + serve
            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
            hdrs_ok, raw_ok = _multipart("logo.png", png_bytes, "image/png")
            st_up, _, body_up = await asgi_request(
                app, "POST", "/api/config/site/twitter/icon/upload", raw_body=raw_ok, headers=hdrs_ok
            )
            self.assertEqual(st_up, 200)
            up_data = json.loads(body_up)
            fname = up_data["icon_config"]["file"]
            self.assertEqual(up_data["icon_config"]["provider"], "upload")
            self.assertTrue((get_site_icons_dir() / fname).is_file())

            st_srv, srv_hdrs, srv_body = await asgi_request(app, "GET", f"/api/site-icons/file/{fname}")
            self.assertEqual(st_srv, 200)
            self.assertIn("image/png", srv_hdrs.get("content-type", ""))
            self.assertEqual(srv_hdrs.get("x-content-type-options"), "nosniff")
            self.assertEqual(srv_body, png_bytes)

            # Traversal rejected
            st_trav, _, _ = await asgi_request(app, "GET", "/api/site-icons/file/..secret.png")
            self.assertEqual(st_trav, 400)

            # Reset icon removes config and deletes file
            st_rst, _, _ = await asgi_request(app, "DELETE", "/api/config/site/twitter/icon")
            self.assertEqual(st_rst, 200)
            self.assertFalse((get_site_icons_dir() / fname).exists())
            self.assertNotIn("twitter", get_site_icon_configs(self.db))

            # Upload again and delete whole site config -> deletes uploaded file cleanly
            st_up2, _, body_up2 = await asgi_request(
                app, "POST", "/api/config/site/twitter/icon/upload", raw_body=raw_ok, headers=hdrs_ok
            )
            self.assertEqual(st_up2, 200)
            fname2 = json.loads(body_up2)["icon_config"]["file"]
            st_del, _, _ = await asgi_request(app, "DELETE", "/api/config/site/twitter")
            self.assertEqual(st_del, 200)
            self.assertFalse((get_site_icons_dir() / fname2).exists())
            self.assertNotIn("twitter", get_site_icon_configs(self.db))

        asyncio.run(_scenario())


class Phase1SiteProfilesAndSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.dl_dir = self.root / "downloads"
        self.data_dir.mkdir()
        self.dl_dir.mkdir()
        self.env_patch = patch.dict(
            "os.environ",
            {
                "DATA_DIR": str(self.data_dir),
                "DOWNLOAD_DIR": str(self.dl_dir),
                "WEB_AUTH_DISABLED": "true",
            },
        )
        self.env_patch.start()
        self.db = Database(self.data_dir / "app.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_site_capability_schemas(self) -> None:
        r34 = get_site_schema("rule34")
        self.assertTrue(r34["is_curated"])
        self.assertEqual(r34["auth_fields"], ["user-id", "api-key"])
        self.assertIn("cookies", r34["advanced_auth_fields"])
        self.assertIn("username", r34["advanced_auth_fields"])

        tw = get_site_schema("twitter")
        self.assertTrue(tw["is_curated"])
        self.assertEqual(tw["auth_fields"], ["cookies", "browser"])
        tw_opt_keys = {o["key"] for o in tw["site_options"]}
        self.assertIn("retweets", tw_opt_keys)
        self.assertIn("videos", tw_opt_keys)

        px = get_site_schema("pixiv")
        self.assertTrue(px["is_curated"])
        self.assertEqual(px["auth_fields"], ["refresh-token"])

        unlisted = get_site_schema("unlisted_demo_site")
        self.assertFalse(unlisted["is_curated"])
        self.assertEqual(unlisted["auth_fields"], ["cookies", "username", "password"])
        self.assertEqual(unlisted["site_options"], [])

    def test_legacy_config_migrates_to_default_site_profile(self) -> None:
        save_global_config(
            self.db,
            {
                "extractor": {
                    "twitter": {"cookies": {"auth_token": "legacy_tok"}},
                    "rule34": {"user-id": "42", "api-key": "k42"},
                }
            },
        )
        migrated = ensure_site_profiles_migrated(self.db)
        self.assertGreaterEqual(migrated, 2)
        profiles = list_site_profiles(self.db)
        by_site = {p["site"]: p for p in profiles}
        self.assertIn("twitter", by_site)
        self.assertTrue(by_site["twitter"]["is_default"])
        self.assertIn("auth_token", by_site["twitter"]["config"].get("cookies", {}))
        self.assertIn("rule34", by_site)
        self.assertEqual(by_site["rule34"]["config"].get("user-id"), "42")
        self.assertEqual(by_site["rule34"]["config"].get("api-key"), "k42")

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_multi_profile_binding_effective_runtime_and_delete_promotion(self) -> None:
        app = create_app(self.db)

        async def _scenario() -> None:
            st1, _, b1 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={
                    "site": "twitter",
                    "name": "主号",
                    "is_default": True,
                    "cookies_input": "auth_token=main_tok; ct0=main_ct0",
                },
            )
            self.assertEqual(st1, 201)
            main_id = json.loads(b1)["profile"]["id"]

            st2, _, b2 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={
                    "site": "twitter",
                    "name": "小号",
                    "cookies_input": "auth_token=alt_tok; ct0=alt_ct0",
                    "archive_name": "twitter-alt.sqlite3",
                    "site_options": {"retweets": False, "videos": True},
                },
            )
            self.assertEqual(st2, 201)
            alt_id = json.loads(b2)["profile"]["id"]
            self.assertNotEqual(main_id, alt_id)

            st_task, _, b_task = await asgi_request(
                app,
                "POST",
                "/api/tasks",
                body={
                    "name": "小号红心",
                    "cron_expr": "0 */6 * * *",
                    "enabled": True,
                    "urls": ["https://x.com/example/likes"],
                    "use_archive": True,
                    "site_profiles": {"twitter": alt_id},
                },
            )
            self.assertEqual(st_task, 201)
            task_obj = json.loads(b_task)["task"]
            self.assertEqual(task_obj["site_profiles"], {"twitter": alt_id})

            st_eff, _, b_eff = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={
                    "task_id": task_obj["id"],
                    "urls": ["https://x.com/example/likes"],
                    "use_archive": True,
                    "site_profiles": {"twitter": alt_id},
                },
            )
            self.assertEqual(st_eff, 200)
            eff = json.loads(b_eff)
            self.assertEqual(eff["resolved_profiles"]["twitter"]["id"], alt_id)
            self.assertEqual(eff["fields"]["archive"]["archive_name"], "twitter-alt.sqlite3")
            self.assertEqual(eff["fields"]["archive"]["source"], "site:twitter")

            resolved = resolve_profiles_for_run(
                self.db,
                selected_map={"twitter": alt_id},
            )
            effective_archive = resolved["twitter"]["archive_name"]
            self.assertEqual(effective_archive, "twitter-alt.sqlite3")
            runtime = synthesize_runtime_config(
                load_global_config(self.db),
                use_archive=True,
                archive_path=resolve_archive_path(effective_archive, data_dir=self.data_dir),
                site_profiles=resolved,
                download_dir=self.dl_dir,
            )
            tw_cfg = runtime["extractor"]["twitter"]
            self.assertEqual(tw_cfg["cookies"]["auth_token"], "alt_tok")
            self.assertIs(tw_cfg["retweets"], False)
            self.assertIs(tw_cfg["videos"], True)
            self.assertEqual(runtime["extractor"]["archive"], str(self.data_dir / "twitter-alt.sqlite3"))

            # Main profile stays intact; deleting main promotes alt to default
            st_main, _, b_main = await asgi_request(app, "GET", f"/api/site-profiles/{main_id}")
            self.assertEqual(st_main, 200)
            self.assertEqual(json.loads(b_main)["archive_name"], "")

            st_del, _, _ = await asgi_request(app, "DELETE", f"/api/site-profiles/{main_id}")
            self.assertEqual(st_del, 200)
            st_alt, _, b_alt = await asgi_request(app, "GET", f"/api/site-profiles/{alt_id}")
            self.assertEqual(st_alt, 200)
            self.assertTrue(json.loads(b_alt)["is_default"])

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_global_default_filename_settings_and_inheritance(self) -> None:
        app = create_app(self.db)

        async def _scenario() -> None:
            tpl = "{date:%Y-%m-%d}_{id}.{extension}"
            st_put, _, _ = await asgi_request(
                app,
                "PUT",
                "/api/config/settings",
                body={"default_filename": tpl},
            )
            self.assertEqual(st_put, 200)

            st_ov, _, b_ov = await asgi_request(app, "GET", "/api/config/overview")
            self.assertEqual(st_ov, 200)
            self.assertEqual(json.loads(b_ov)["default_filename"], tpl)

            st_eff, _, b_eff = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={"urls": ["https://x.com/example/status/1"]},
            )
            self.assertEqual(st_eff, 200)
            eff = json.loads(b_eff)
            self.assertEqual(eff["fields"]["filename"]["value"], tpl)
            self.assertEqual(eff["fields"]["filename"]["source"], "global")

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_auto_isolated_archive_and_cross_profile_dedup_delta(self) -> None:
        app = create_app(self.db)

        async def _scenario() -> None:
            st1, _, b1 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={"site": "twitter", "name": "A主号", "cookies_input": "auth_token=a; ct0=a; twid=u%3D100001"},
            )
            self.assertEqual(st1, 201)
            prof_a = json.loads(b1)["profile"]
            self.assertEqual(prof_a["effective_archive_name"], "archive.sqlite3")
            self.assertEqual(prof_a["account_id"], "100001")

            st2, _, b2 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={"site": "twitter", "name": "B小号", "cookies_input": "auth_token=b; ct0=b; twid=u%3D200002"},
            )
            self.assertEqual(st2, 201)
            prof_b = json.loads(b2)["profile"]
            expected_b_arch = f"archive-twitter-{prof_b['id']}.sqlite3"
            self.assertEqual(prof_b["archive_name"], expected_b_arch)
            self.assertEqual(prof_b["effective_archive_name"], expected_b_arch)
            self.assertEqual(prof_b["account_id"], "200002")

            # Seed Profile A archive with existing entries; run on Profile B with Profile A in dedup sources
            arch_a = self.data_dir / "archive.sqlite3"
            arch_b = self.data_dir / expected_b_arch
            tmp_arch = self.data_dir / ".runtime-archive-test.sqlite3"
            with sqlite3.connect(str(arch_a)) as ca:
                ca.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
                ca.execute("INSERT INTO archive (entry) VALUES ('twitter_111_0')")
            ca.close()
            with sqlite3.connect(str(arch_b)) as cb:
                cb.execute("CREATE TABLE archive (entry TEXT PRIMARY KEY) WITHOUT ROWID")
                cb.execute("INSERT INTO archive (entry) VALUES ('twitter_222_0')")
            cb.close()

            pre = prepare_merged_archive(arch_b, [arch_a], tmp_arch)
            self.assertEqual(pre, {"twitter_111_0", "twitter_222_0"})
            # Simulate gallery-dl writing only new entry for tweet 333 into tmp_arch
            with sqlite3.connect(str(tmp_arch)) as ct:
                ct.execute("INSERT INTO archive (entry) VALUES ('twitter_333_0')")
            ct.close()
            delta = commit_merged_archive_delta(tmp_arch, arch_b, pre)
            self.assertEqual(delta, 1)
            self.assertFalse(tmp_arch.exists())
            self.assertEqual(read_archive_entries(arch_a), {"twitter_111_0"})
            self.assertEqual(read_archive_entries(arch_b), {"twitter_222_0", "twitter_333_0"})

            # Task effective preview reflects extra dedup_profiles cleanly
            st_eff, _, b_eff = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={
                    "urls": ["https://x.com/demo/likes"],
                    "use_archive": True,
                    "site_profiles": {"twitter": prof_b["id"]},
                    "archive_dedup_profiles": [prof_a["id"], prof_b["id"]],
                },
            )
            self.assertEqual(st_eff, 200)
            eff = json.loads(b_eff)
            self.assertEqual(eff["fields"]["archive"]["archive_name"], expected_b_arch)
            dedup_list = eff["fields"]["archive"]["dedup_profiles"]
            self.assertEqual(len(dedup_list), 1)
            self.assertEqual(dedup_list[0]["id"], prof_a["id"])

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_per_profile_twitter_likes_and_strict_account_verification(self) -> None:
        app = create_app(self.db)

        async def _scenario() -> None:
            _, _, b1 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={
                    "site": "twitter",
                    "name": "主号",
                    "cookies_input": "auth_token=m; ct0=m; twid=u%3D100001",
                    "account_handle": "@main_acc",
                },
            )
            pid_a = json.loads(b1)["profile"]["id"]
            _, _, b2 = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={
                    "site": "twitter",
                    "name": "小号",
                    "cookies_input": "auth_token=s; ct0=s; twid=u%3D200002",
                    "account_handle": "alt_acc",
                },
            )
            pid_b = json.loads(b2)["profile"]["id"]

            # Import separate like.js data per profile
            st_imp_a, _, _ = await asgi_request(
                app,
                "POST",
                "/api/twitter-sync/import-like-js",
                body={"profile_id": pid_a, "content": "https://x.com/a/status/111111111111111111"},
            )
            self.assertEqual(st_imp_a, 200)
            st_imp_b, _, _ = await asgi_request(
                app,
                "POST",
                "/api/twitter-sync/import-like-js",
                body={"profile_id": pid_b, "content": "https://x.com/b/status/222222222222222222"},
            )
            self.assertEqual(st_imp_b, 200)

            # Query scoped IDs per profile
            st_ga, _, body_ga = await asgi_request(app, "GET", f"/api/archive/twitter-ids?profile_ids={pid_a}")
            self.assertEqual(st_ga, 200)
            self.assertEqual(json.loads(body_ga)["ids"], ["111111111111111111"])

            st_gb, _, body_gb = await asgi_request(app, "GET", f"/api/archive/twitter-ids?profile_ids={pid_b}")
            self.assertEqual(st_gb, 200)
            self.assertEqual(json.loads(body_gb)["ids"], ["222222222222222222"])

            # Token-authenticated browser push MUST reject unmatched or empty account identity
            _, _, st_body = await asgi_request(app, "GET", "/api/twitter-sync/status")
            sync_token = json.loads(st_body)["token"]
            auth_hdr = {"Authorization": f"Bearer {sync_token}"}

            st_no_id, _, _ = await asgi_request(
                app,
                "POST",
                "/api/archive/twitter-ids",
                headers=auth_hdr,
                body={"add": ["999999999999999999"], "source": "browser"},
            )
            self.assertEqual(st_no_id, 403)

            st_unknown, _, _ = await asgi_request(
                app,
                "POST",
                "/api/archive/twitter-ids",
                headers=auth_hdr,
                body={"add": ["999999999999999999"], "source": "browser", "account_id": "333333", "account_handle": "stranger"},
            )
            self.assertEqual(st_unknown, 403)

            # Matched UID writes ONLY to matched profile (pid_b)
            st_ok, _, b_ok = await asgi_request(
                app,
                "POST",
                "/api/archive/twitter-ids",
                headers=auth_hdr,
                body={"add": ["888888888888888888"], "source": "browser", "account_id": "200002", "profile_id": pid_b},
            )
            self.assertEqual(st_ok, 200)
            self.assertEqual(json.loads(b_ok)["profile_id"], pid_b)

            # Mismatched profile_id vs account_id is rejected
            st_mismatch, _, _ = await asgi_request(
                app,
                "POST",
                "/api/archive/twitter-ids",
                headers=auth_hdr,
                body={"add": ["777777777777777777"], "source": "browser", "account_id": "200002", "profile_id": pid_a},
            )
            self.assertEqual(st_mismatch, 403)

            _, _, ga_after = await asgi_request(app, "GET", f"/api/archive/twitter-ids?profile_ids={pid_a}")
            _, _, gb_after = await asgi_request(app, "GET", f"/api/archive/twitter-ids?profile_ids={pid_b}")
            self.assertEqual(json.loads(ga_after)["ids"], ["111111111111111111"])
            self.assertEqual(json.loads(gb_after)["ids"], ["222222222222222222", "888888888888888888"])

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_builtin_defaults_and_four_tier_inheritance_chains(self) -> None:
        tw_def = get_extractor_builtin_defaults("twitter")
        self.assertEqual(tw_def["filename"], "{tweet_id}_{num}.{extension}")
        self.assertIs(tw_def["options"]["retweets"], False)
        self.assertIs(tw_def["options"]["replies"], True)

        r34_def = get_extractor_builtin_defaults("rule34")
        self.assertEqual(r34_def["filename"], "{id}_{md5}.{extension}")

        unlisted_def = get_extractor_builtin_defaults("unlisted_demo_site")
        self.assertEqual(unlisted_def["filename"], "{filename}.{extension}")

        tw_schema = get_site_schema("twitter")
        opts_by_key = {o["key"]: o for o in tw_schema["site_options"]}
        self.assertIs(opts_by_key["retweets"]["default"], False)
        self.assertIs(opts_by_key["replies"]["default"], True)

        app = create_app(self.db)

        async def _scenario() -> None:
            st_p, _, bp = await asgi_request(
                app,
                "POST",
                "/api/site-profiles",
                body={
                    "site": "twitter",
                    "name": "主号",
                    "site_options": {"retweets": False, "videos": True},
                },
            )
            self.assertEqual(st_p, 201)
            pid = json.loads(bp)["profile"]["id"]

            # 1. All 3 user tiers empty -> falls back to gallery-dl built-in default
            _, _, b1 = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={"urls": ["https://x.com/demo/likes"], "site_profiles": {"twitter": pid}},
            )
            eff1 = json.loads(b1)
            fn1 = next(c for c in eff1["chains"] if c["key"] == "filename")
            self.assertEqual(fn1["effective"], "{tweet_id}_{num}.{extension}")
            self.assertEqual(fn1["effective_source"], "builtin")
            self.assertEqual([t["tier"] for t in fn1["tiers"]], ["task", "profile", "global", "builtin"])
            self.assertTrue(fn1["tiers"][3]["active"])
            self.assertFalse(fn1["tiers"][2]["is_set"])

            # Verify site_options_resolved merges profile overrides & built-in defaults
            self.assertEqual(len(eff1["site_options_resolved"]), 1)
            ropts = {o["key"]: o for o in eff1["site_options_resolved"][0]["options"]}
            self.assertEqual((ropts["retweets"]["value"], ropts["retweets"]["source"]), (False, "profile"))
            self.assertEqual((ropts["replies"]["value"], ropts["replies"]["source"]), (True, "builtin"))

            # 2. Global default_filename set -> global tier wins
            await asgi_request(app, "PUT", "/api/config/settings", body={"default_filename": "{id}_global.{extension}"})
            _, _, b2 = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={"urls": ["https://x.com/demo/likes"], "site_profiles": {"twitter": pid}},
            )
            fn2 = next(c for c in json.loads(b2)["chains"] if c["key"] == "filename")
            self.assertEqual(fn2["effective"], "{id}_global.{extension}")
            self.assertEqual(fn2["effective_source"], "global")
            self.assertTrue(fn2["tiers"][2]["active"])

            # 3. Profile sets filename -> profile tier overrides global
            await asgi_request(app, "PUT", f"/api/site-profiles/{pid}", body={"filename": "{id}_profile.{extension}"})
            _, _, b3 = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={"urls": ["https://x.com/demo/likes"], "site_profiles": {"twitter": pid}},
            )
            fn3 = next(c for c in json.loads(b3)["chains"] if c["key"] == "filename")
            self.assertEqual(fn3["effective"], "{id}_profile.{extension}")
            self.assertEqual(fn3["effective_source"], "profile")
            self.assertTrue(fn3["tiers"][1]["active"])

            # 4. Task overrides filename_format -> task tier wins
            _, _, b4 = await asgi_request(
                app,
                "POST",
                "/api/config/effective",
                body={
                    "urls": ["https://x.com/demo/likes"],
                    "site_profiles": {"twitter": pid},
                    "filename_format": "{id}_task.{extension}",
                },
            )
            fn4 = next(c for c in json.loads(b4)["chains"] if c["key"] == "filename")
            self.assertEqual(fn4["effective"], "{id}_task.{extension}")
            self.assertEqual(fn4["effective_source"], "task")
            self.assertTrue(fn4["tiers"][0]["active"])

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_default_skip_can_be_cleared_and_preserved(self) -> None:
        save_global_config(self.db, {"extractor": {"skip": "abort:7"}})
        app = create_app(self.db)

        async def _scenario():
            _, _, b0 = await asgi_request(app, "GET", "/api/config/overview")
            self.assertEqual(json.loads(b0)["default_skip"], "abort:7")

            st, _, _ = await asgi_request(app, "PUT", "/api/config/settings", body={"default_skip": ""})
            self.assertEqual(st, 200)
            conf = load_global_config(self.db)
            self.assertNotIn("skip", conf.get("extractor", {}))

            _, _, b1 = await asgi_request(app, "GET", "/api/config/overview")
            self.assertEqual(json.loads(b1)["default_skip"], "")

            st2, _, _ = await asgi_request(app, "PUT", "/api/config/settings", body={"default_skip": "false"})
            self.assertEqual(st2, 200)
            conf2 = load_global_config(self.db)
            self.assertIs(conf2["extractor"]["skip"], False)

            _, _, b2 = await asgi_request(app, "GET", "/api/config/overview")
            self.assertEqual(json.loads(b2)["default_skip"], "false")

        asyncio.run(_scenario())

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_site_option_null_clears_override(self) -> None:
        """F-H3: the site editor now sends null for a cleared option; the stored override must go."""
        app = create_app(self.db)

        async def _scenario():
            st, _, b = await asgi_request(
                app, "POST", "/api/site-profiles",
                body={"site": "twitter", "name": "主号", "site_options": {"retweets": True, "videos": False}},
            )
            self.assertEqual(st, 201)
            pid = json.loads(b)["profile"]["id"]

            st2, _, _ = await asgi_request(
                app, "PUT", f"/api/site-profiles/{pid}",
                body={"site_options": {"retweets": None, "videos": False}},
            )
            self.assertEqual(st2, 200)
            _, _, b3 = await asgi_request(app, "GET", f"/api/site-profiles/{pid}")
            opts = json.loads(b3)["site_options"]
            self.assertNotIn("retweets", opts)
            self.assertIs(opts["videos"], False)

        asyncio.run(_scenario())


class ReviewHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.old_data = os.environ.get("DATA_DIR")
        self.old_dl = os.environ.get("DOWNLOAD_DIR")
        self.old_auth = os.environ.get("WEB_AUTH_DISABLED")
        os.environ["DATA_DIR"] = str(self.root / "data")
        os.environ["DOWNLOAD_DIR"] = str(self.root / "downloads")
        os.environ["WEB_AUTH_DISABLED"] = "true"
        (self.root / "data").mkdir(parents=True, exist_ok=True)
        (self.root / "downloads").mkdir(parents=True, exist_ok=True)
        self.db = Database(self.root / "data" / "app.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        for k, v in (
            ("DATA_DIR", self.old_data),
            ("DOWNLOAD_DIR", self.old_dl),
            ("WEB_AUTH_DISABLED", self.old_auth),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def test_runner_protects_corrupt_urls_and_discards_cancelled(self) -> None:
        mgr = TaskManager(self.db)
        now = utc_now_iso()
        with self.db.session() as conn:
            cur1 = conn.execute(
                """
                INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, created_at)
                VALUES (NULL, 'corrupt-urls', 'manual', '{bad-json', 0, 'queued', ?)
                """,
                (now,),
            )
            bad_run_id = int(cur1.lastrowid)
            cur2 = conn.execute(
                """
                INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, created_at)
                VALUES (NULL, 'already-cancelled', 'manual', '["https://x.com/a"]', 0, 'cancelled', ?)
                """,
                (now,),
            )
            stale_id = int(cur2.lastrowid)

        mgr.cancelled_runs.add(stale_id)
        asyncio.run(mgr._execute_run(stale_id))
        self.assertNotIn(stale_id, mgr.cancelled_runs)

        asyncio.run(mgr._execute_run(bad_run_id))
        with self.db.session() as conn:
            row = conn.execute("SELECT status, error_category, error_summary FROM runs WHERE id = ?", (bad_run_id,)).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error_category"], "internal_error")
        self.assertTrue(bool(row["error_summary"]))
        self.assertNotIn(bad_run_id, mgr.live_runs)

    def test_runner_idle_timeout_terminates_stalled_subprocess(self) -> None:
        mgr = TaskManager(self.db)
        now = utc_now_iso()
        with self.db.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, created_at)
                VALUES (NULL, 'hang-test', 'manual', '["https://x.com/a"]', 0, 'queued', ?)
                """,
                (now,),
            )
            run_id = int(cur.lastrowid)

        class HangingStdout:
            async def readline(self):
                await asyncio.sleep(5.0)
                return b""

            async def readuntil(self, _sep=b"\n"):
                return await self.readline()

        class HangingProc:
            pid = 99998
            returncode = None

            def __init__(self):
                self.stdout = HangingStdout()
                self.killed = False

            def terminate(self):
                self.killed = True
                self.returncode = -15

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                return self.returncode if self.returncode is not None else -9

        proc = HangingProc()

        async def fake_exec(*_cmd, **_kwargs):
            return proc

        old_idle = os.environ.get("SUBPROCESS_IDLE_TIMEOUT")
        os.environ["SUBPROCESS_IDLE_TIMEOUT"] = "0.15"
        try:
            with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
                asyncio.run(mgr._execute_run(run_id))
        finally:
            if old_idle is None:
                os.environ.pop("SUBPROCESS_IDLE_TIMEOUT", None)
            else:
                os.environ["SUBPROCESS_IDLE_TIMEOUT"] = old_idle

        self.assertTrue(proc.killed)
        with self.db.session() as conn:
            row = conn.execute("SELECT status, error_summary FROM runs WHERE id = ?", (run_id,)).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("无输出", row["error_summary"])

    @unittest.skipUnless(create_app is not None, "starlette not installed")
    def test_api_param_validation_ssrf_guard_and_client_ip(self) -> None:
        from app.api import _client_ip

        app = create_app(self.db)

        async def _scenario():
            st_runs, _, _ = await asgi_request(app, "GET", "/api/runs?limit=abc")
            self.assertEqual(st_runs, 400)

            st_cfg, _, _ = await asgi_request(app, "PUT", "/api/config/settings", body={"max_concurrency": "nan"})
            self.assertEqual(st_cfg, 400)

            st_ssrf1, _, body1 = await asgi_request(
                app,
                "POST",
                "/api/config/proxy-test",
                body={"test_url": "http://169.254.169.254/latest/meta-data/", "proxy_url": "http://192.168.0.10:7890"},
            )
            self.assertEqual(st_ssrf1, 400)
            self.assertFalse(json.loads(body1)["ok"])

            st_ssrf2, _, body2 = await asgi_request(
                app,
                "POST",
                "/api/probe-metadata",
                body={"url": "http://127.0.0.1:8766/health"},
            )
            self.assertEqual(st_ssrf2, 400)
            self.assertFalse(json.loads(body2)["ok"])

        asyncio.run(_scenario())

        class DummyClient:
            host = "198.51.100.7"

        class DummyReq:
            client = DummyClient()
            headers = {"X-Forwarded-For": "203.0.113.99"}

        old_tp = os.environ.get("TRUSTED_PROXIES")
        try:
            os.environ.pop("TRUSTED_PROXIES", None)
            self.assertEqual(_client_ip(DummyReq()), "198.51.100.7")
            os.environ["TRUSTED_PROXIES"] = "198.51.100.0/24"
            self.assertEqual(_client_ip(DummyReq()), "203.0.113.99")
        finally:
            if old_tp is None:
                os.environ.pop("TRUSTED_PROXIES", None)
            else:
                os.environ["TRUSTED_PROXIES"] = old_tp


if __name__ == "__main__":
    unittest.main()
