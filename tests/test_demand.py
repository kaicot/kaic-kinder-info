import json
from pathlib import Path
import unittest

from kinder_extra import demand


class LivingArea(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((Path(__file__).parent / "examples" / "demand.json").read_text("utf8"))

    def test_no_double_count_or_clipping(self):
        result = demand.analyze(self.data)
        self.assertEqual([s["children"] for s in result["scenarios"]], [150, 160, 170])
        self.assertEqual(result["transition"][0]["progression"], 1.125)
        self.assertEqual(result["transition"][0]["daycare3_share"], 0.1)
        self.data["moves"][0]["phase"] = "반영됨"
        self.assertEqual(demand.analyze(self.data)["scenarios"][2]["children"], 150)

    def test_conservation(self):
        scenario = demand.analyze(self.data)["scenarios"][0]
        for values in scenario["access"].values():
            self.assertAlmostEqual(90 * values["예시1동"] + 60 * values["예시2동"], 150)
        self.data["points"]["A"]["minutes"]["K2"] = None
        result = demand.analyze(self.data)
        self.assertEqual(result["missing_times"], 1)
        self.assertIsNone(result["scenarios"][0]["access"][5]["예시1동"])

    def test_bad_inputs(self):
        self.data["supply"].append(self.data["supply"][0])
        self.assertRaises(ValueError, demand.analyze, self.data)
        self.data["supply"].pop()
        self.data["population_basis"] = "2025-11-30"
        self.assertRaises(ValueError, demand.analyze, self.data)
        self.data["population_basis"] = "2025-12-31"
        self.data["supply"][0]["known"] = "2027-02-01"
        self.assertRaises(ValueError, demand.analyze, self.data)

    def test_holdout(self):
        history = self.data["history"]
        before = demand.forecast_tests(history)[-1]["models"]
        self.assertIn("3년 비율", before)
        self.assertNotIn("5년 비율", before)
        history[-1]["actual"] = 120
        after = demand.forecast_tests(history)[-1]["models"]
        self.assertEqual(before["3년 비율"]["value"], after["3년 비율"]["value"])
        history[-2]["known"] = "2026-04-01"
        self.assertNotIn(2026, [row["year"] for row in demand.forecast_tests(history)])

    def test_housing(self):
        event = self.data["moves"][0]
        event.pop("net_children")
        event.update(households=1000, occupancy=0.5, external_share=0.8, move_month="2027-04",
                     already_included=5, children_per_unit=0.1, assumption="가상 계수")
        report = demand.analyze(self.data)
        self.assertEqual(report["scenarios"][-1]["children"], 185)
        event["move_month"] = "2027-02"
        self.assertRaises(ValueError, demand.analyze, self.data)

    def test_naver(self):
        rows = [dict(code="B", km=0, status="확인", provider="NAVER", mode="car"),
                dict(code="C", km=0.1, status="확인", provider="OSRM", mode="car"),
                dict(code="A", km=None, status="미확인", provider="NAVER", mode="car")]
        result = demand.rank(rows)
        self.assertEqual(result["ranked"], [{"code": "B", "km": 0}])
        self.assertEqual(result["unknown"], ["C", "A"])
