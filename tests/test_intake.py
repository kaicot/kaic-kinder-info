import json
from pathlib import Path
import unittest

import kinderinfo as k
import kinderbulk as bulk
from kinder_extra.recruitment import reconcile


class Intake(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).parent / "examples" / "recruitment.json"
        self.row = json.loads(path.read_text(encoding="utf8"))["records"][0]

    def check(self, rows):
        return reconcile(rows, 2027, 3, "모집계획")

    def test_source_and_scope(self):
        self.assertEqual(self.check([self.row])["sums"]["derived"], 60)
        self.assertEqual(self.check([{**self.row, "table": "편성표"}])["unknown"], 1)
        self.assertEqual(self.check([{**self.row, "direct": 60}])["sums"]["derived"], None)
        self.assertRaises(ValueError, self.check, [self.row, self.row])
        self.assertRaises(ValueError, self.check, [{**self.row, "total": 65}])
        self.assertRaises(ValueError, self.check, [{**self.row, "scenario": 67}])
        revised = dict(self.row, source="수정 공고", replaces=self.row["source"])
        self.assertEqual(self.check([self.row, revised])["sums"]["derived"], 60)
        self.assertRaises(ValueError, reconcile, [self.row], 2027, 3, "일반공고")

    def test_legacy_capacity(self):
        def source(sido, timing, item):
            if item == "07":
                raise bulk.BulkError("no staff")
            return {"header": [*bulk.NEED_05, "3세모집정원수", "만3세학급수"],
                    "body": [["A", "시 구", 30, 10, 0, 0, 0, 0, 15, 1]]}
        rows = bulk.series("26", "A", "시 구", ["20242"], delay=0, fetcher=source)
        self.assertEqual(rows[0]["정원3"], 15)
        self.assertEqual(rows[0]["정원원문열"]["정원3"], "3세모집정원수")

    def test_periods(self):
        series = [{"timing": "20261", "학급3": 2, "정원3": 40, "원아3": 33},
                  {"timing": "20262", "학급3": 2, "정원3": 48, "원아3": 45,
                   "혼합학급": 8, "혼합정원": 192, "혼합원아": 171}]
        k.history_metrics(series, "test", 3)
        result = series[1]["전용"]
        self.assertEqual((result["정원증감"], result["재원증감"], result["차이"]), (8, 12, 3))
        self.assertEqual(series[1]["혼합전체"]["차이"], 21)
        self.assertIsNone(series[1]["혼합전체"]["재원증감"])
