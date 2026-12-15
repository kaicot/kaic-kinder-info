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
        self.data["moves"][0].update(phase="반영됨", move_month="2025-06")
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

    def test_supply_scopes_and_missing_route(self):
        other = self.data["supply"][1]
        other.update(status="가정", assumption="가상 모집")
        result = demand.analyze(self.data)
        self.assertEqual(result["confirmed_scenarios"][0]["seats"], 90)
        self.assertEqual(result["scenarios"][0]["seats"], 150)
        self.assertEqual(result["supply_totals"]["assumed"], 60)
        self.assertEqual(result["confirmed_scenarios"][0]["seats_per_child"], 0.6)
        other["seats"] = 30
        self.data["points"]["A"]["minutes"]["K2"] = None
        after = demand.analyze(self.data)
        self.assertEqual(after["confirmed_scenarios"], result["confirmed_scenarios"])
        self.assertIsNone(after["scenarios"][0]["access"][5]["예시1동"])
        self.assertEqual(after["confirmed_missing_times"], 0)
        self.assertEqual(after["scenarios"][0]["seats"], 120)
        other["total"] = 20
        self.assertRaises(ValueError, demand.analyze, self.data)

    def test_supply_zero_unknown_and_derived(self):
        row = self.data["supply"].pop()
        self.data["supply"] = [row]
        row.update(status="미확인", seats=None)
        self.assertIsNone(demand.analyze(self.data)["confirmed_scenarios"][0]["seats"])
        row.update(status="가정", assumption="예시", seats=60)
        report = demand.analyze(self.data)
        self.assertIsNone(report["confirmed_scenarios"][0]["seats_per_child"])
        row.update(status="직접 기재", seats=0)
        self.assertEqual(demand.analyze(self.data)["confirmed_scenarios"][0]["seats"], 0)
        row.update(status="원문 계산", seats=60, classes=3, per_class=20, other_per_class=2,
                   total=66, reviewed=True, table="편성표")
        self.assertIsNone(demand.analyze(self.data)["confirmed_scenarios"][0]["seats"])
        row.update(table="모집표")
        self.assertEqual(demand.analyze(self.data)["supply_totals"]["derived"], 60)
        row.update(seats=61)
        self.assertRaises(ValueError, demand.analyze, self.data)

    def test_move_cutoffs(self):
        event = self.data["moves"][0]
        event["net_children"] = 30
        for month, phase in (("2025-06", "입학전"), ("2027-04", "반영됨"),
                             ("2028-04", "입학후"), (None, "입학후")):
            event.update(move_month=month, phase=phase)
            with self.subTest(month=month), self.assertRaisesRegex(ValueError, "입주 1"):
                demand.analyze(self.data)
        event.update(move_month="2027-04", phase="입학후")
        self.assertEqual([r["children"] for r in demand.analyze(self.data)["scenarios"]], [150, 165, 180])
        event.update(move_month="2027-02", phase="입학전")
        self.assertEqual([r["children"] for r in demand.analyze(self.data)["scenarios"]], [180] * 3)

    def test_holdout_date_formats(self):
        history = self.data["history"]
        history[:0] = [dict(year=y, base=100, actual=70, base_known=f"{y-1}-10-31",
                            known=f"{y}-05-31", cutoff=f"{y-1}-12-31") for y in (2021, 2022)]
        history[-2]["known"] = "2025-12-15"
        history[-1]["cutoff"] = "20251031"
        self.assertNotIn(2026, [t["year"] for t in demand.forecast_tests(history)])
        history[-2]["known"] = "2025-10-31"
        compact = demand.forecast_tests(history)
        history[-1]["cutoff"] = "2025-10-31"
        self.assertEqual(demand.forecast_tests(history), compact)
        self.assertEqual(set(compact[-1]["models"]), {"전년 유지", "1년 비율", "3년 비율", "5년 비율"})

    def test_daycare_coverage_propagates(self):
        group = self.data["daycare_observations"][0]
        group.update(coverage={"capacity": {"count": 1, "target": 2, "status": "부분합"},
                               "enrolled": {"count": 2, "target": 2, "status": "전수"}})
        self.assertEqual(demand.analyze(self.data)["daycare_observations"][2]["coverage"],
                         group["coverage"])

    def test_exception_requires_documentation(self):
        event = self.data["moves"][0]
        event.update(move_month="2025-12", phase="입학전", basis_note="기준일 후 전입한 순인원")
        self.assertEqual(demand.analyze(self.data)["scenarios"][0]["children"], 170)
        event.update(already_included=5)
        self.assertRaises(ValueError, demand.analyze, self.data)

    def test_metric_counts_must_match(self):
        group = self.data["daycare_observations"][0]
        group.update(coverage={"capacity": {"count": 1, "target": 2, "status": "전수"}})
        self.assertRaises(ValueError, demand.analyze, self.data)
