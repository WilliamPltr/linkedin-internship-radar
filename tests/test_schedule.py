import _env  # noqa: F401
import unittest
from datetime import datetime

from radar.common import config, tz
from radar.ops import in_window, next_run


class Schedule(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.z = tz(self.cfg)

    def test_inside_window(self):
        now = datetime(2026, 11, 24, 10, 0, tzinfo=self.z)  # Tuesday
        for _ in range(50):
            t = next_run(now, self.cfg)
            self.assertTrue(in_window(t, self.cfg))
            self.assertTrue(30 * 60 <= (t - now).total_seconds() <= 60 * 60)

    def test_after_hours_waits_for_the_morning(self):
        now = datetime(2026, 11, 24, 21, 50, tzinfo=self.z)
        t = next_run(now, self.cfg)
        self.assertEqual((t.day, t.hour), (25, 8))

    def test_friday_night_goes_to_saturday_window(self):
        t = next_run(datetime(2026, 11, 27, 23, 0, tzinfo=self.z), self.cfg)
        self.assertEqual((t.day, t.hour), (28, 9))
        self.assertGreaterEqual(t.minute, 30)


if __name__ == "__main__":
    unittest.main()
