"""Regression tests for the third audit batch: request validation, Host check, write-only secrets,
profile sync, notification success checks and ASCII-only tweet IDs."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import notifier
from app.config_manager import load_global_config, save_global_config
from app.db import Database, utc_now_iso
from app.runner import TaskManager
from app.site_profiles import get_default_site_profile, list_site_profiles, update_site_profile
from app.twitter_likes import _compute_etag, parse_like_js_content, update_browser_ids
from test_api_fixes import asgi_request

try:
    from app.api import _host_is_allowed, _split_url_text, create_app
except ImportError:  # starlette missing
    create_app = None


class _EnvTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        (self.root / "data").mkdir()
        (self.root / "downloads").mkdir()
        self.env = patch.dict(
            "os.environ",
            {
                "DATA_DIR": str(self.root / "data"),
                "DOWNLOAD_DIR": str(self.root / "downloads"),
                "WEB_AUTH_DISABLED": "true",
            },
        )
        self.env.start()
        os.environ.pop("ALLOWED_HOSTS", None)
        self.db = Database(self.root / "data" / "app.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.env.stop()
        self.td.cleanup()

    def call(self, app, method, path, **kwargs):
        st, _, raw = asyncio.run(asgi_request(app, method, path, **kwargs))
        try:
            return st, json.loads(raw) if raw else None
        except ValueError:
            return st, raw.decode("utf-8", "replace")


@unittest.skipUnless(create_app is not None, "starlette not installed")
class RequestValidationTests(_EnvTestCase):
    def _task_body(self, **over):
        body = {"name": "t", "urls": ["https://example.com/a"], "cron_expr": "0 */6 * * *"}
        body.update(over)
        return body

    def test_malformed_bodies_and_fields_get_400(self) -> None:
        """B-M1: bad JSON, non-object bodies and unknown enum values used to give 500 or be stored."""
        app = create_app(self.db)
        st, body = self.call(app, "POST", "/api/tasks", raw_body=b"{not json", headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400)
        self.assertIn("error", body)
        st, _ = self.call(app, "POST", "/api/tasks", raw_body=b"[1, 2]", headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400)
        for over in (
            {"proxy_mode": "socks"},
            {"postprocess_mode": "maybe"},
            {"skip_mode": "sometimes"},
            {"extra_args": '--option "unclosed'},
            {"enabled": "perhaps"},
            {"use_archive": [1]},
        ):
            with self.subTest(over):
                st, body = self.call(app, "POST", "/api/tasks", body=self._task_body(**over))
                self.assertEqual(st, 400, body)
        st, _ = self.call(app, "POST", "/api/download", body={"urls": "https://example.com/a", "proxy_mode": "bogus"})
        self.assertEqual(st, 400)
        with self.db.session() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 0)

    def test_string_false_is_false(self) -> None:
        app = create_app(self.db)
        st, body = self.call(
            app,
            "POST",
            "/api/tasks",
            body=self._task_body(enabled="false", use_archive="true", archive_backfill="0", skip_mode="abort:7"),
        )
        self.assertEqual(st, 201, body)
        with self.db.session() as conn:
            row = conn.execute("SELECT enabled, use_archive, archive_backfill, skip_mode FROM tasks").fetchone()
        self.assertEqual((row["enabled"], row["use_archive"], row["archive_backfill"], row["skip_mode"]), (0, 1, 0, "abort:7"))

    def test_retry_of_run_whose_task_was_deleted_is_404(self) -> None:
        """B-M2: enqueue_task raised ValueError and the endpoint answered 500."""
        app = create_app(self.db)
        with self.db.session() as conn:
            run_id = conn.execute(
                "INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, created_at) "
                "VALUES (424242, 'gone', 'manual', '[]', 0, 'failed', ?)",
                (utc_now_iso(),),
            ).lastrowid
        st, body = self.call(app, "POST", f"/api/runs/{run_id}/retry")
        self.assertEqual(st, 404)
        self.assertIn("已被删除", body["error"])

    def test_url_split_keeps_commas_inside_urls(self) -> None:
        """B-M3: `?tags=a,b` used to be cut into two broken URLs."""
        self.assertEqual(
            _split_url_text("https://e.com/?tags=a,b\n# note\nhttps://x.com/1, https://x.com/2,https://x.com/3"),
            ["https://e.com/?tags=a,b", "https://x.com/1", "https://x.com/2", "https://x.com/3"],
        )

    def test_host_check_when_auth_disabled(self) -> None:
        """B-M4: with auth off, a DNS-rebinding page could drive the API from any domain."""
        app = create_app(self.db)
        st, _ = self.call(app, "GET", "/api/tasks", headers={"Host": "evil.example.com"})
        self.assertEqual(st, 400)
        for host in ("127.0.0.1:8766", "localhost", "[::1]:8766", "nas", "nas.local", "192.168.1.20:8766", ""):
            with self.subTest(host):
                st, _ = self.call(app, "GET", "/api/tasks", headers={"Host": host} if host else None)
                self.assertEqual(st, 200)
        os.environ["ALLOWED_HOSTS"] = "gdl.example.com, *.lab.example.org"
        self.assertEqual(self.call(app, "GET", "/api/tasks", headers={"Host": "gdl.example.com"})[0], 200)
        self.assertEqual(self.call(app, "GET", "/api/tasks", headers={"Host": "a.lab.example.org"})[0], 200)
        self.assertEqual(self.call(app, "GET", "/api/tasks", headers={"Host": "evil.example.com"})[0], 400)
        # With auth on and no ALLOWED_HOSTS, nothing changes for existing reverse-proxy setups.
        self.assertTrue(_host_is_allowed("gdl.example.com", None, auth_disabled=False))
        self.assertFalse(_host_is_allowed("gdl.example.com", None, auth_disabled=True))

    def test_unparseable_extra_args_are_reported_in_run_log(self) -> None:
        """B-M1 (runner side): a stored value with broken quoting was dropped without a word."""
        mgr = TaskManager(self.db)
        opts = json.dumps({"extra_args": '--range "1-5'})
        with self.db.session() as conn:
            run_id = conn.execute(
                "INSERT INTO runs (task_id, task_name, trigger_type, urls_json, simulate, status, adhoc_opts_json, created_at) "
                "VALUES (NULL, 'adhoc', 'manual', '[\"https://x.com/a\"]', 0, 'queued', ?, ?)",
                (opts, utc_now_iso()),
            ).lastrowid
        seen_cmd: list[str] = []

        class Out:
            async def readline(self):
                return b""

            async def readuntil(self, _sep=b"\n"):
                return b""

        class Proc:
            pid = 99997
            returncode = 0
            stdout = Out()

            def terminate(self):
                pass

            def kill(self):
                pass

            async def wait(self):
                return 0

        async def fake_exec(*cmd, **_kwargs):
            seen_cmd.extend(cmd)
            return Proc()

        with patch("asyncio.create_subprocess_exec", side_effect=fake_exec):
            asyncio.run(mgr._execute_run(run_id))
        self.assertNotIn("--range", seen_cmd)
        log_text = (mgr.logs_dir / f"run-{run_id}.log").read_text(encoding="utf-8")
        self.assertIn("[manager][error] 额外参数无法解析", log_text)


@unittest.skipUnless(create_app is not None, "starlette not installed")
class WriteOnlySecretTests(_EnvTestCase):
    TOKEN = "123456:SECRET-BOT-TOKEN"

    def _notif_cfg(self, token: str, chat_id: str = "42", **channel_extra) -> dict:
        return {
            "enabled": True,
            "notify_on": ["failed"],
            "channels": [
                {
                    "id": "tg1",
                    "type": "telegram",
                    "name": "TG",
                    "enabled": True,
                    "config": {"bot_token": token, "chat_id": chat_id, "api_base": "https://api.telegram.org"},
                    **channel_extra,
                }
            ],
        }

    def test_notification_secrets_are_write_only(self) -> None:
        """F-M1: GET /api/notifications returned bot tokens, webhook URLs and keys in clear text."""
        app = create_app(self.db)
        st, body = self.call(app, "PUT", "/api/notifications", body=self._notif_cfg(self.TOKEN))
        self.assertEqual(st, 200, body)
        self.assertNotIn(self.TOKEN, json.dumps(body))

        st, body = self.call(app, "GET", "/api/notifications")
        ch = body["config"]["channels"][0]
        self.assertEqual(ch["config"]["bot_token"], "")
        self.assertEqual(ch["secrets_set"], ["bot_token"])
        self.assertNotIn(self.TOKEN, json.dumps(body))

        # Saving the masked form back (empty token) keeps the stored token.
        st, _ = self.call(app, "PUT", "/api/notifications", body=self._notif_cfg("", chat_id="43"))
        self.assertEqual(st, 200)
        stored = notifier.load_notification_config(self.db)["channels"][0]["config"]
        self.assertEqual((stored["bot_token"], stored["chat_id"]), (self.TOKEN, "43"))

        # A test send from the unsaved form uses the stored token.
        calls = []

        def fake_post(url, payload, **kwargs):
            calls.append(url)
            return True, "HTTP 200"

        with patch("app.notifier._http_post_json", side_effect=fake_post):
            st, body = self.call(
                app, "POST", "/api/notifications/test", body={"channel_id": "tg1", "config": self._notif_cfg("")}
            )
        self.assertTrue(body["ok"], body)
        self.assertIn(self.TOKEN, calls[0])

        # clear_secrets really empties the field; a typed value wins over clear_secrets.
        cleared = self._notif_cfg("", clear_secrets=["bot_token"])
        cleared["channels"][0]["enabled"] = False
        self.assertEqual(self.call(app, "PUT", "/api/notifications", body=cleared)[0], 200)
        self.assertEqual(notifier.load_notification_config(self.db)["channels"][0]["config"]["bot_token"], "")
        self.call(app, "PUT", "/api/notifications", body=self._notif_cfg("999:NEW", clear_secrets=["bot_token"]))
        self.assertEqual(notifier.load_notification_config(self.db)["channels"][0]["config"]["bot_token"], "999:NEW")

    def test_webhook_url_hint_and_headers(self) -> None:
        cfg = {
            "channels": [
                {
                    "id": "wh",
                    "type": "webhook",
                    "config": {"url": "https://hooks.example.com/abc/SECRETPATH", "headers_json": '{"Authorization": "Bearer x"}'},
                }
            ]
        }
        masked = notifier.mask_notification_config(notifier.normalize_notification_config(cfg))
        ch = masked["channels"][0]
        self.assertEqual(sorted(ch["secrets_set"]), ["headers_json", "url"])
        self.assertEqual(ch["config"]["url"], "")
        self.assertNotIn("SECRETPATH", json.dumps(masked))
        self.assertEqual(ch["secret_hints"]["url"], "https://hooks.example.com/…")

    def test_stored_secrets_never_reach_the_frontend(self) -> None:
        """B-L4: the config previews must not hand cookies and passwords back in clear text."""
        app = create_app(self.db)
        conf = {
            "extractor": {
                "twitter": {"cookies": {"auth_token": "AUTHTOKEN123", "ct0": "CT0VALUE"}, "retweets": False},
                "pixiv": {"refresh-token": "PIXIVREFRESH"},
            }
        }
        save_global_config(self.db, conf, note="seed")
        st, body = self.call(app, "GET", "/api/config/overview")
        text = json.dumps(body)
        for secret in ("AUTHTOKEN123", "CT0VALUE", "PIXIVREFRESH"):
            self.assertNotIn(secret, text)

        # Editing a non-secret field through the settings endpoint keeps every secret.
        st, _ = self.call(app, "PUT", "/api/config/settings", body={"default_skip": "false"})
        self.assertEqual(st, 200)
        now = load_global_config(self.db)
        self.assertEqual(now["extractor"]["twitter"]["cookies"]["auth_token"], "AUTHTOKEN123")
        self.assertEqual(now["extractor"]["pixiv"]["refresh-token"], "PIXIVREFRESH")


class DefaultProfileIsSourceOfTruthTests(_EnvTestCase):
    def test_profile_edits_do_not_write_back_to_legacy_extractor(self) -> None:
        """Site profiles are the single source of truth: editing one must not mutate global_config_json."""
        save_global_config(self.db, {"extractor": {"twitter": {"retweets": False}}}, note="seed")
        prof = get_default_site_profile(self.db, "twitter")
        self.assertIsNotNone(prof)

        update_site_profile(self.db, prof["id"], config={"retweets": True})

        legacy = load_global_config(self.db).get("extractor", {}).get("twitter", {})
        self.assertEqual(legacy, {"retweets": False})

    def test_profile_survives_legacy_extractor_edit_and_keeps_liked_ids(self) -> None:
        """Rewriting the legacy extractor must not touch existing profiles or their liked-tweet history."""
        save_global_config(self.db, {"extractor": {"twitter": {"retweets": False}}}, note="seed")
        prof = get_default_site_profile(self.db, "twitter")
        self.assertIsNotNone(prof)
        update_browser_ids(self.db, add_ids=["1234567890123456789"], profile_id=prof["id"])

        save_global_config(self.db, {"extractor": {}}, note="old snapshot")

        kept = get_default_site_profile(self.db, "twitter")
        self.assertEqual(kept["id"], prof["id"])
        self.assertEqual(kept["config"], {"retweets": False})
        with self.db.session() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM twitter_profile_liked_ids WHERE profile_id = ?", (prof["id"],)
            ).fetchone()[0]
        self.assertEqual(n, 1)

    def test_migration_seeds_profiles_once_from_legacy_extractor(self) -> None:
        """The one-time migration still bootstraps profiles from a legacy extractor blob."""
        save_global_config(self.db, {"extractor": {"twitter": {"retweets": False}}}, note="seed")
        sites = [p["site"] for p in list_site_profiles(self.db)]
        self.assertIn("twitter", sites)

        save_global_config(
            self.db,
            {"extractor": {"twitter": {"retweets": True}, "rule34": {"api-key": "k"}}},
            note="late addition",
        )
        sites_after = [p["site"] for p in list_site_profiles(self.db)]
        self.assertNotIn("rule34", sites_after)


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, n=-1):
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NotificationSuccessCheckTests(unittest.TestCase):
    def _dispatch(self, channel: dict, status: int, body: bytes):
        class Opener:
            def open(self, req, timeout=None):
                return _FakeResp(status, body)

        with patch("app.notifier.urllib.request.build_opener", return_value=Opener()):
            return notifier.dispatch_channel(channel, title="t", message="m", event_meta={})

    def test_feishu_and_telegram_errors_inside_http_200_are_failures(self) -> None:
        """B-M9: a Feishu signature error comes back as HTTP 200 and was logged as sent."""
        feishu = {"type": "feishu", "config": {"webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/x", "secret": "s"}}
        ok, detail = self._dispatch(feishu, 200, b'{"code":19021,"msg":"sign match fail or timestamp is not within one hour from current time"}')
        self.assertFalse(ok)
        self.assertIn("19021", detail)
        self.assertTrue(self._dispatch(feishu, 200, b'{"code":0,"data":{},"msg":"success"}')[0])
        self.assertTrue(self._dispatch(feishu, 200, b'{"Extra":null,"StatusCode":0,"StatusMessage":"success"}')[0])
        self.assertFalse(self._dispatch(feishu, 200, b"<html>gateway</html>")[0])

        tg = {"type": "telegram", "config": {"bot_token": "1:abc", "chat_id": "42"}}
        self.assertFalse(self._dispatch(tg, 200, b'{"ok":false,"error_code":400,"description":"chat not found"}')[0])
        long_ok = b'{"ok":true,"result":{"message_id":1,"text":"' + b"x" * 4000 + b'"}}'
        self.assertTrue(self._dispatch(tg, 200, long_ok)[0])

        # Other channels still go by the HTTP status alone.
        wh = {"type": "webhook", "config": {"url": "https://hooks.example.com/a", "headers_json": "{}"}}
        self.assertTrue(self._dispatch(wh, 204, b"")[0])


class AsciiTweetIdTests(_EnvTestCase):
    def test_full_width_digits_are_not_tweet_ids(self) -> None:
        r"""B-M10: \d matched full-width digits, and one such row made the profile's ETag raise."""
        fw = "１２３４５６７８９０１２３４５"
        self.assertEqual(parse_like_js_content(f"https://x.com/a/status/{fw}\n{fw}\n"), set())
        self.assertEqual(parse_like_js_content("https://x.com/a/status/1234567890123"), {"1234567890123"})
        self.assertEqual(update_browser_ids(self.db, add_ids=[fw])["added"], 0)
        # A row stored before the fix no longer makes the ETag computation raise.
        self.assertEqual(len(_compute_etag(["123", fw])), 16)


class RequestBodyLimitTests(_EnvTestCase):
    """Oversized bodies must be refused before they are buffered into memory."""

    def test_advertised_oversize_is_rejected_without_reading(self) -> None:
        app = create_app(self.db)
        st, body = self.call(
            app,
            "POST",
            "/api/tasks",
            raw_body=b"{}",
            headers={"Content-Type": "application/json", "Content-Length": str(2 * 1024 * 1024)},
        )
        self.assertEqual(st, 400, body)
        self.assertIn("过大", body["error"])

    def test_undeclared_oversize_body_is_still_capped(self) -> None:
        app = create_app(self.db)
        blob = b'{"pad":"' + b"x" * (1100 * 1024) + b'"}'
        st, body = self.call(app, "POST", "/api/tasks", raw_body=blob, headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400, body)
        self.assertIn("过大", body["error"])

    def test_client_batch_endpoint_keeps_a_larger_budget(self) -> None:
        app = create_app(self.db)
        ids = [str(1000000000000 + i) for i in range(20000)]
        st, body = self.call(app, "POST", "/api/archive/twitter-ids", body={"add": ids, "source": "manual"})
        self.assertEqual(st, 200, body)


if __name__ == "__main__":
    unittest.main()
