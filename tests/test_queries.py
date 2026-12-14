import contextlib
import io
import json
import sys
import unittest
from unittest.mock import patch

import kinderbulk as bulk
import kinderinfo as k
import kinderweb as web


class Queries(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(kindercode=x, kindername=x, clcnt3="1", ppcnt3="-",
                          ag3fpcnt="20", mixclcnt="0", pbnttmng="20262") for x in "AB"]
        self.calls = []
        self.mock(k.urllib.request, "urlopen", side_effect=AssertionError("network"))
        self.mock(k, "resolve_region", return_value=[("26", "26290", "가상구")])
        self.mock(k, "get_setting", return_value=None)
        self.mock(k, "notify_new_disclosure")
        self.mock(k, "gather_hours", return_value=None)
        self.mock(k, "fetch", side_effect=self.fetch)
        self.mock(k, "home_coords", return_value=(0, 0))
        self.route = self.mock(k, "road_from_home", return_value=(None, None, None))
        self.mock(k, "distance_from_home", return_value=0)

    def mock(self, obj, name, **kwargs):
        p = patch.object(obj, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def fetch(self, ep, *args, **kwargs):
        self.calls.append(ep)
        return [r.copy() for r in self.rows] if ep == "basicInfo2" else []

    def cli(self, *args):
        output, self.err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["kinderinfo.py", *args]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(self.err):
            k.main()
        return output.getvalue()

    def test_location_opt_in(self):
        self.cli("compare", "구", "A,B,C", "--fresh")
        self.assertEqual(len(self.calls), 7)
        self.assertEqual(len(set(self.calls)), 7)
        self.assertIn("후보 미확인", self.err.getvalue())
        self.cli("search", "구")
        self.cli("profile", "구", "A")
        self.cli("report", "구", "A", "--no-web", "--no-trend")
        self.route.assert_not_called()

    def test_route_ranking(self):
        self.route.side_effect = [(None, None, None), (0, 0, None)]
        result = self.cli("search", "구", "--road", "--sort", "dist", "--limit", "1", "--near", "1")
        self.assertIn("| B |", result)
        self.assertIn("0.00km", result)
        self.assertNotIn("| A |", result)
        self.assertIn("미확인", result)

    def test_json_and_no_network(self):
        self.route.side_effect = [(None, None, None), (0, 0, None)]
        results = json.loads(self.cli("search", "구", "--road", "--sort", "dist", "--json"))
        self.assertEqual(results[0]["_route"]["km"], 0)
        self.assertEqual(results[1]["_route"]["status"], "미확인")
        self.assertEqual(results[1]["_route"]["provider"], "OSRM")
        self.mock(bulk, "fetch_bulk", side_effect=bulk.BulkError("실패"))
        self.mock(bulk.time, "sleep")
        data = json.loads(self.cli("diff", "구", "A", "--year", "2025", "--json"))
        self.assertEqual(data[0]["series"][1]["basis"], "2025-10-01")
        self.assertEqual(data[0]["series"][0]["전용"]["상태"], "조회 실패")

    def test_mixed_and_period(self):
        self.rows.append(dict(kindercode="C", kindername="C", pbnttmng="20242"))
        self.rows[0]["mixclcnt"] = self.rows[1]["mixclcnt"] = "2"
        self.rows[1]["clcnt3"] = self.rows[1]["ag3fpcnt"] = "0"
        self.mock(web, "get_age_classes", return_value={
            "기준": "2026-10-01", "학급": {"3-4세": {"학급": 2, "정원": 44}}})
        text = self.cli("search", "구", "--age", "3", "--sort", "size", "--limit", "1")
        self.assertIn("조건 일치 2곳 · 표시 1곳", text)
        self.assertIn("다른 차수", text)
        self.assertIn("| A |", text)
        self.assertIn("전용 1학급/미확인", text)
        self.assertIn("혼합 3~4세", text)

    def test_missing(self):
        self.assertIsNone(k.total_pupils({"ppcnt4": "12"}))
        self.assertEqual(k.bus_note({"vhcl_oprn_yn": "-"}), "미확인")
        self.assertEqual(k.age_fee({"교육과정": {"합계": {"금액": {4: 300}}}}, 3), "미확인")
        self.assertIn("부분", k.age_fee({"교육과정": {"합계": {"금액": {3: 0}}}}, 3))
        self.mock(bulk, "fetch_bulk", side_effect=bulk.BulkError("실패"))
        self.mock(bulk.time, "sleep")
        self.assertIn("비교 불가", self.cli("diff", "구", "A"))

    def test_partial_profile(self):
        for field in ("age_classes", "costs", "violations"):
            self.mock(web, "get_" + field, return_value={"ok": True})
        self.mock(web, "get_evaluation", side_effect=web.WebError("error"))
        info = json.loads(self.cli("profile", "구", "A", "--web", "--json"))["web"]
        self.assertTrue(info["costs"]["ok"])
        self.assertEqual(info["failures"], ["evaluation"])

    def test_basis_and_match(self):
        html = "<!--자료기준일 과거--><dd>자료기준일 : 2026년 2학기 (2026. 10. 1.)</dd>"
        self.assertEqual(web._basis(html), "2026-10-01")
        self.assertIsNone(web._basis(html + "<p>자료기준일 2026.4.1.</p>"))
        data = {"header": ["유치원명", "주소"], "body": [["A", "시 나구 도로"]]}
        self.assertIsNone(bulk._find_row(data, "A", "시 가구"))
        self.assertEqual(k.next_admission_year(k.datetime(2027, 1, 5)), 2027)
