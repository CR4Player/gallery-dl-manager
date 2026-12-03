import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import notifier
from app.db import Database


class NotifierTests(unittest.TestCase):
    def test_feishu_sign_deterministic(self):
        sig = notifier.compute_feishu_sign("my-secret", 1700000000)
        self.assertEqual(sig, notifier.compute_feishu_sign("my-secret", 1700000000))
        self.assertEqual(len(sig), 44)

    def test_cooldown_and_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()
            notifier.save_notification_config(
                db,
                {
                    "enabled": True,
                    "notify_on": ["failed", "auth_error"],
                    "notify_on_recovery": True,
                    "cooldown_minutes": 60,
                    "bark": {"enabled": True, "device_key": "testkey"},
                },
            )

            sent_calls = []

            def fake_post(url, payload, **kwargs):
                sent_calls.append((url, payload))
                return True, "HTTP 200: ok"

            with patch("app.notifier._http_post_json", side_effect=fake_post):
                r1 = notifier.notify_run_finished(
                    db,
                    run_id=1,
                    task_id=10,
                    task_name="Twitter",
                    status="failed",
                    previous_status=None,
                    error_category="runtime_error",
                    error_summary="timeout",
                    downloaded_count=0,
                    duration_sec=5.0,
                )
                self.assertEqual(len(r1), 1)
                self.assertEqual(len(sent_calls), 1)

                # Same failure within cooldown is deduplicated
                r2 = notifier.notify_run_finished(
                    db,
                    run_id=2,
                    task_id=10,
                    task_name="Twitter",
                    status="failed",
                    previous_status="failed",
                    error_category="runtime_error",
                    error_summary="timeout",
                    downloaded_count=0,
                    duration_sec=4.0,
                )
                self.assertEqual(r2, [])
                self.assertEqual(len(sent_calls), 1)

                # Recovery sends notification
                r3 = notifier.notify_run_finished(
                    db,
                    run_id=3,
                    task_id=10,
                    task_name="Twitter",
                    status="success",
                    previous_status="failed",
                    error_category="",
                    error_summary="",
                    downloaded_count=3,
                    duration_sec=6.0,
                )
                self.assertEqual(len(r3), 1)
                self.assertEqual(len(sent_calls), 2)
                self.assertIn("恢复正常", sent_calls[1][1]["title"])

                r4 = notifier.notify_run_finished(
                    db,
                    run_id=4,
                    task_id=10,
                    task_name="Twitter",
                    status="failed",
                    previous_status="success",
                    error_category="runtime_error",
                    error_summary="connection lost again",
                    downloaded_count=0,
                    duration_sec=3.0,
                )
                self.assertEqual(len(r4), 1)
                self.assertEqual(len(sent_calls), 3)

    def test_dynamic_channels_migration_and_multi_dispatch(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()

            # Legacy flat config without `channels` migrates only populated providers
            db.set_setting(
                "notification_config_json",
                '{"enabled": true, "bark": {"enabled": false, "device_key": "k1"}, "telegram": {"enabled": false}}',
            )
            loaded = notifier.load_notification_config(db)
            self.assertEqual(len(loaded["channels"]), 1)
            self.assertEqual(loaded["channels"][0]["type"], "bark")
            self.assertEqual(loaded["channels"][0]["config"]["device_key"], "k1")

            # Explicit empty channels stays empty (does not resurrect legacy entries)
            saved_empty = notifier.save_notification_config(db, {"enabled": True, "channels": []})
            self.assertEqual(saved_empty["channels"], [])
            self.assertEqual(notifier.load_notification_config(db)["channels"], [])

            # Multiple instances of the same provider + per-id test & multi-dispatch
            saved_multi = notifier.save_notification_config(
                db,
                {
                    "enabled": True,
                    "notify_on": ["failed"],
                    "channels": [
                        {
                            "id": "bark_main",
                            "type": "bark",
                            "name": "主手机",
                            "enabled": False,
                            "config": {"device_key": "dev-main", "group": "g1"},
                        },
                        {
                            "id": "bark_ipad",
                            "type": "bark",
                            "name": "iPad",
                            "enabled": True,
                            "config": {"device_key": "dev-ipad", "group": "g2"},
                        },
                        {
                            "id": "wh_1",
                            "type": "webhook",
                            "name": "自建 Hook",
                            "enabled": True,
                            "config": {"url": "https://example.com/hook", "headers_json": "{}"},
                        },
                    ],
                },
            )
            self.assertEqual(len(saved_multi["channels"]), 3)

            sent_calls = []

            def fake_post(url, payload, **kwargs):
                sent_calls.append((url, payload))
                return True, "HTTP 200: ok"

            with patch("app.notifier._http_post_json", side_effect=fake_post):
                # Target disabled channel specifically by channel_id
                test_res = notifier.send_test_notification(
                    db, saved_multi, channel_id="bark_main"
                )
                self.assertTrue(test_res["ok"])
                self.assertEqual(len(test_res["results"]), 1)
                self.assertEqual(test_res["results"][0]["id"], "bark_main")
                self.assertEqual(sent_calls[-1][1]["device_key"], "dev-main")

                # Alert dispatches to both enabled channels (bark_ipad + wh_1)
                sent_calls.clear()
                alert_res = notifier.notify_run_finished(
                    db,
                    run_id=9,
                    task_id=2,
                    task_name="Pixiv",
                    status="failed",
                    previous_status=None,
                    error_category="runtime_error",
                    error_summary="boom",
                    downloaded_count=0,
                    duration_sec=2.0,
                )
                self.assertEqual([r["id"] for r in alert_res], ["bark_ipad", "wh_1"])
                self.assertEqual(len(sent_calls), 2)

    def test_malformed_url_fails_one_channel_without_leaking_token(self):
        """B-H4: a bad URL must not raise, must not leak the bot token, and must not block other channels."""
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()
            # Written directly: configs saved before URL validation existed can still hold bad URLs.
            db.set_setting(
                "notification_config_json",
                json.dumps({
                    "enabled": True,
                    "notify_on": ["failed"],
                    "channels": [
                        {"id": "tg", "type": "telegram", "enabled": True,
                         "config": {"bot_token": "123456:SECRET-TOKEN", "chat_id": "1", "api_base": "api.telegram.org"}},
                        {"id": "bk", "type": "bark", "enabled": True, "config": {"device_key": "dev-key"}},
                    ],
                }),
            )
            real_post = notifier._http_post_json
            sent = []

            def selective_post(url, payload, **kwargs):
                if "/bot" in url:
                    return real_post(url, payload, **kwargs)  # real code path, fails before any network I/O
                sent.append(url)
                return True, "HTTP 200: ok"

            with patch("app.notifier._http_post_json", side_effect=selective_post):
                res = notifier.notify_run_finished(
                    db, run_id=1, task_id=1, task_name="t", status="failed", previous_status=None,
                    error_category="runtime_error", error_summary="x", downloaded_count=0, duration_sec=1.0,
                )
            by_id = {r["id"]: r for r in res}
            self.assertFalse(by_id["tg"]["ok"])
            self.assertNotIn("SECRET-TOKEN", by_id["tg"]["detail"])
            self.assertTrue(by_id["bk"]["ok"])
            self.assertEqual(len(sent), 1)
            with db.session() as conn:
                details = [r["detail"] for r in conn.execute("SELECT detail FROM notification_logs").fetchall()]
            self.assertEqual(len(details), 2)
            self.assertFalse(any("SECRET-TOKEN" in d for d in details))

    def test_save_rejects_non_http_channel_urls(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / "app.db")
            db.init_schema()
            for bad in ("api.telegram.org", "file:///etc/passwd", "javascript:alert(1)"):
                with self.assertRaises(ValueError):
                    notifier.save_notification_config(db, {"channels": [
                        {"type": "telegram", "config": {"bot_token": "t", "chat_id": "1", "api_base": bad}},
                    ]})
            # Empty URL is allowed (the channel is simply reported as unconfigured at send time).
            saved = notifier.save_notification_config(db, {"channels": [{"type": "webhook", "config": {"url": ""}}]})
            self.assertEqual(saved["channels"][0]["config"]["url"], "")


if __name__ == "__main__":
    unittest.main()
