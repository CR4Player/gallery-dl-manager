import unittest
from datetime import datetime, timedelta, timezone

from app import cron


class CronTests(unittest.TestCase):
    def test_parse_and_sunday_0_and_7(self):
        spec = cron.parse_cron("0 3 * * 7")
        tz = timezone(timedelta(hours=8))
        sun = datetime(2026, 11, 29, 3, 0, tzinfo=tz)  # Sunday
        mon = datetime(2026, 11, 30, 3, 0, tzinfo=tz)
        self.assertTrue(cron.matches(sun, spec))
        self.assertFalse(cron.matches(mon, spec))

    def test_dom_and_dow_or_semantics(self):
        spec = cron.parse_cron("15 10 1 * 1")  # 1st of month OR Monday
        tz = timezone(timedelta(hours=8))
        # 2026-11-30 is Monday (not 1st)
        self.assertTrue(cron.matches(datetime(2026, 11, 30, 10, 15, tzinfo=tz), spec))
        # 2026-12-01 is Tuesday 1st
        self.assertTrue(cron.matches(datetime(2026, 12, 1, 10, 15, tzinfo=tz), spec))
        # 2026-12-02 is Wednesday 2nd
        self.assertFalse(cron.matches(datetime(2026, 12, 2, 10, 15, tzinfo=tz), spec))

    def test_next_runs_and_description(self):
        tz = timezone(timedelta(hours=8))
        base = datetime(2026, 11, 27, 5, 50, tzinfo=tz)
        nxt = cron.next_runs("0 */6 * * *", count=3, now=base)
        self.assertEqual(
            [d.strftime("%Y-%m-%d %H:%M") for d in nxt],
            ["2026-11-27 06:00", "2026-11-27 12:00", "2026-11-27 18:00"],
        )
        self.assertIn("每 6 小时", cron.describe_cron_zh("0 */6 * * *"))

    def test_invalid_cron_raises(self):
        with self.assertRaises(ValueError):
            cron.validate_cron("0 3 * *")
        with self.assertRaises(ValueError):
            cron.validate_cron("99 3 * * *")
        with self.assertRaises(ValueError):
            cron.validate_cron("0 0 31 2 *")

    def test_single_value_step_runs_through_field_end(self):
        spec = cron.parse_cron("5/10 * * * *")
        self.assertEqual(spec[0], {5, 15, 25, 35, 45, 55})
        tz = timezone.utc
        base = datetime(2026, 12, 4, 10, 4, tzinfo=tz)
        self.assertEqual(
            [item.strftime("%H:%M") for item in cron.next_runs("5/10 * * * *", count=3, now=base)],
            ["10:05", "10:15", "10:25"],
        )

    def test_fast_next_runs_matches_bruteforce(self):
        tz = timezone(timedelta(hours=8))
        base = datetime(2026, 1, 31, 23, 50, tzinfo=tz)
        exprs = [
            "0 3 1 * *",
            "15 10 1 * 1",
            "*/20 8-10 * * 1-5",
        ]
        for expr in exprs:
            spec = cron.parse_cron(expr)
            expected = []
            cur = base.replace(second=0, microsecond=0) + timedelta(minutes=1)
            for _ in range(527040):
                if cron.matches(cur, spec):
                    expected.append(cur)
                    if len(expected) >= 3:
                        break
                cur += timedelta(minutes=1)
            self.assertEqual(cron.next_runs(expr, count=3, now=base), expected, msg=expr)

        self.assertEqual(cron.next_runs("0 0 31 2 *", count=3, now=base), [])

    def test_leap_day_schedule_searches_past_one_year(self):
        now = datetime(2025, 3, 1, 0, 0, tzinfo=timezone.utc)
        result = cron.next_runs("0 0 29 2 *", count=2, now=now)
        self.assertEqual(
            [item.strftime("%Y-%m-%d") for item in result],
            ["2028-02-29", "2032-02-29"],
        )


if __name__ == "__main__":
    unittest.main()
