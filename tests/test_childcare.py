import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kinder_extra import childcare as cc


def sample_xml():
    values = "".join(f"<{item}_cnt_{age}>{1 if age in ('02', 'tot') else 0}</{item}_cnt_{age}>"
                     for item in ("class", "child") for age in [*cc.AGES, "tot"])
    return ("<response><item><stcode>11111000001</stcode><crchcnt>1</crchcnt>"
            "<crstatusname>정상</crstatusname><crcapat>100</crcapat>"
            "<datastdrdt>2026-11-01</datastdrdt>" + values + "</item></response>").encode()


class Daycare(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.roster = self.folder / "roster.csv"
        self.roster.write_text("institution_code,reference_date\n11111000001,2026-11-01\n",
                               encoding="utf8")

    def test_completed_only_with_roster(self):
        with patch.object(cc, "download", return_value=sample_xml()) as request:
            result = cc.collect("11111", cache=self.folder, key="test")
            self.assertEqual(result["status"], "부분합")
            result = cc.collect("11111", cache=self.folder, key="test", roster=self.roster, fresh=True)
            self.assertEqual(result["status"], "전수")
            self.assertEqual(result["groups"]["만2세"]["enrolled"], 1)
            self.assertIsNone(result["groups"]["만2세"]["capacity"])
            self.assertTrue(result["cache_hit"])
            self.assertEqual(request.call_count, 1)

    def test_limit_and_duplicate(self):
        rows = cc.parse_xml(sample_xml(), "today")
        result = cc.summarize("11111", rows * 50, self.roster)
        self.assertTrue(result["possible_truncation"])
        self.assertEqual(result["usable"], 0)
        self.assertIsNone(result["groups"]["만2세"]["enrolled"])
        rows[0]["enrolled_total"] = 3
        self.assertEqual(cc.summarize("11111", rows)["usable"], 0)

    def test_failure_budget(self):
        with patch.object(cc, "download", side_effect=OSError("sensitive")) as request:
            for fresh in [False, True]:
                with self.assertRaises(cc.ChildcareError) as error:
                    cc.collect("11111", cache=self.folder, key="test", fresh=fresh)
                self.assertNotIn("sensitive", str(error.exception))
            self.assertEqual(request.call_count, 1)

    def test_refuse_bad_input(self):
        for raw in (b"<response/>", b"<!DOCTYPE data>", b"<bad", b"<response><errmsg>x</errmsg></response>"):
            with self.assertRaises(cc.ChildcareError):
                cc.parse_xml(raw, "today")

    def test_metric_coverage(self):
        rows = cc.parse_xml(sample_xml(), "today")
        rows += cc.parse_xml(sample_xml().replace(b"11111000001", b"11111000002"), "today")
        next(g for g in rows[0]["groups"] if g["label"] == "만2세")["capacity"] = 7
        with self.roster.open("a", encoding="utf8") as f:
            f.write("11111000002,2026-11-01\n")
        def group():
            return cc.summarize("11111", rows, self.roster)["groups"]["만2세"]
        self.assertEqual(group()["coverage"]["enrolled"], dict(count=2, target=2, status="전수"))
        self.assertEqual(group()["coverage"]["capacity"], dict(count=1, target=2, status="부분합"))
        self.assertEqual(group()["status"], "부분합")
        self.assertEqual(group()["capacity"], 7)
        next(g for g in rows[1]["groups"] if g["label"] == "만2세")["capacity"] = 0
        self.assertEqual(group()["coverage"]["capacity"]["status"], "전수")
        rows[0]["reference"] = ""
        self.assertEqual(group()["coverage"]["classes"]["status"], "부분합")
