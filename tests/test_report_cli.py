import _env  # noqa: F401
import json
import time
import unittest

from radar.cli import parser
from radar.common import config, db, merge
from radar.report import as_html, as_text, compute


class Report(unittest.TestCase):
    def test_per_query_yield(self):
        cfg, con, now = config(), db(":memory:"), time.time()
        q = cfg["search"]["fast_queries"][0]
        for sid, query in ((1, q), (2, "stage XVA")):
            con.execute("INSERT INTO searches(id, at, query, sort, n) VALUES(?,?,?,?,20)", (sid, now, query, "relevance"))
        con.execute("INSERT INTO posts(id, first_seen, posted_at, query, status, score, raw, data) "
                    "VALUES('7', ?, ?, ?, 'scored', 85, '{}', ?)",
                    (now, now - 3600, q, json.dumps({"company": "Example Bank", "team_or_role": "Desk intern"})))
        con.executemany("INSERT INTO search_hits VALUES(?, '7')", [(1,), (2,)])
        b = compute(7, con, cfg)
        row = next(p for p in b["per_query"] if p["query"] == q)
        self.assertEqual((row["leads"], row["unique"], row["lane"]), (1, 0, "fast"))
        self.assertEqual(b["global"]["delay_median_h"], 1.0)
        self.assertIn("Example Bank", as_text(b))
        self.assertIn("<table", as_html(b))


class Config(unittest.TestCase):
    def test_merge(self):
        self.assertEqual(merge({"a": {"x": 1, "y": [1]}, "b": 1}, {"a": {"y": [2]}}), {"a": {"x": 1, "y": [2]}, "b": 1})

    def test_example_profile_is_loaded(self):
        c = config()
        self.assertIn("stagiaire M&A", c["search"]["fast_queries"])
        self.assertEqual(c["browser"]["timezone"], "Europe/Paris")  # engine default kept

    def test_cli(self):
        a = parser().parse_args(["probe", "stagiaire M&A", "stage XVA", "--date", "24h", "--score", "5"])
        self.assertEqual((a.queries, a.date, a.score), (["stagiaire M&A", "stage XVA"], "24h", 5))


if __name__ == "__main__":
    unittest.main()
