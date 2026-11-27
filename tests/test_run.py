import _env  # noqa: F401
import json
import time
import unittest

from radar.common import config, db
from radar.run import drop_duplicate_offers, pick_queries, query_sort


class Queries(unittest.TestCase):
    def setUp(self):
        self.cfg = config()
        self.cfg["search"].update(fast_queries=["f1", "f2", "f3", "f4"], queries=["r1", "r2", "r3"], fast_per_run=2)

    def test_slots_and_rotation(self):
        st, seen_fast, seen_rot = {}, [], []
        for _ in range(6):
            picked = pick_queries(self.cfg, 3, st, weekend=False)
            self.assertEqual(len(set(picked)), 3)
            seen_fast += [q for q in picked if q.startswith("f")]
            seen_rot += [q for q in picked if q.startswith("r")]
        self.assertEqual(sorted(seen_fast), sorted(["f1", "f2", "f3", "f4"] * 3))  # each fast query every 2 runs
        self.assertEqual(sorted(seen_rot), sorted(["r1", "r2", "r3"] * 2))

    def test_weekend_uses_its_own_count(self):
        self.cfg["schedule"]["queries_per_run_weekend"] = 2
        self.assertEqual(len(pick_queries(self.cfg, None, {}, weekend=True)), 2)

    def test_at_least_one_rotation_slot(self):
        picked = pick_queries(self.cfg | {"search": {**self.cfg["search"], "fast_per_run": 9}}, 3, {}, weekend=False)
        self.assertEqual(sum(q.startswith("r") for q in picked), 1)

    def test_sort_per_lane(self):
        self.cfg["search"].update(sort="relevance", fast_sort="latest")
        self.assertEqual(query_sort(self.cfg, "f1"), "latest")
        self.assertEqual(query_sort(self.cfg, "r1"), "relevance")


class Dedupe(unittest.TestCase):
    def test_same_offer_sent_once(self):
        con = db(":memory:")
        sent = {"company": "Example Partners", "team_or_role": "Stagiaire Analyste M&A"}
        con.execute("INSERT INTO posts(id, first_seen, status, data, notified_at) VALUES('1', ?, 'scored', ?, ?)",
                    (time.time(), json.dumps(sent), time.time() - 86400))
        posts = [{"id": "2", "data": {**sent, "score": 90}},                                  # repost of a sent offer
                 {"id": "3", "data": {"company": "BBVA", "team_or_role": "Sales intern", "score": 80}},
                 {"id": "4", "data": {"company": "bbva", "team_or_role": "sales intern", "score": 70}}]  # same run
        keep, dups = drop_duplicate_offers(con, posts)
        self.assertEqual([p["id"] for p in keep], ["3"])
        self.assertEqual([p["id"] for p in dups], ["2", "4"])


if __name__ == "__main__":
    unittest.main()
