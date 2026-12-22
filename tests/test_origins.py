"""출발지 저장과 네이버 길찾기 계약. 실제 파일·네트워크를 쓰지 않는다."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import kinderinfo as k
from kinder_extra import origins

LINK = "https://map.naver.com/?lat={}&lng={}"


class Origins(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = Path(folder.name, ".env")
        self.env.write_text("KINDER_API_KEY=fake\nOTHER=keep\n", encoding="utf-8")
        self.file = Path(folder.name, "origins.json")
        for name, value in (("ENV_FILE", self.env), ("ORIGINS_FILE", self.file),
                            ("PLACES_FILE", Path(folder.name, "places.json")), ("_env_cache", None)):
            self.mock(k, name, value)
        self.mock(k.os, "environ", {})
        self.mock(k.urllib.request, "urlopen", side_effect=AssertionError("network"))
        self.api = self.mock(origins, "drive", side_effect=AssertionError("API"))
        self.mock(k, "resolve_region", return_value=[("26", "26290", "가상구")])
        self.mock(k, "gather_hours", return_value=None)
        self.mock(k, "notify_new_disclosure")
        rows = [dict(kindercode=c, kindername=c, clcnt3="1", ag3fpcnt="20", mixclcnt="0",
                     pbnttmng="20262", lttdcdnt=lat, lngtcdnt="127.0")
                for c, lat in (("A", "37.1"), ("B", "37.2"), ("C", None))]
        self.mock(k, "fetch", side_effect=lambda ep, *a, **kw:
                  [r.copy() for r in rows] if ep == "basicInfo2" else [])

    def mock(self, obj, name, *args, **kwargs):
        p = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def cli(self, *args):
        out = io.StringIO()
        with patch.object(sys, "argv", ["kinderinfo.py", *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            k.main()
        return out.getvalue()

    def save(self, name, lat=37.5, lng=127.0):
        return self.cli("origin", name, LINK.format(lat, lng))

    def register(self):
        for name, number in (("A", 11), ("B", 22)):
            self.cli("place", "구", name, LINK.format(37.3, 127.3) + f"&u=/place/{number}")

    def keys(self):
        with self.env.open("a", encoding="utf-8") as f:
            f.write("NAVER_MAP_CLIENT_ID=i\nNAVER_MAP_CLIENT_SECRET=s\n")
        k._env_cache = None

    def test_add_replace_limit_remove(self):
        self.assertIn("최대 3곳", self.cli("origin"))
        for name in ("집", "회사", "외가"):
            self.save(name)
        with self.assertRaisesRegex(SystemExit, "최대 3곳"):
            self.save("학원")
        result = self.save("집", 36.5, 128.5)
        self.assertIn("새 위치로 바꿨습니다", result)
        self.assertNotIn("36.5", result)
        self.assertEqual(k.home_coords(), (36.5, 128.5))
        self.save("회사", 36.6, 128.6)
        self.assertEqual([(o["name"], o["lat"]) for o in k.saved_origins()],
                         [("집", 36.5), ("회사", 36.6), ("외가", 37.5)])
        self.cli("origin", "집", "--remove")
        self.cli("origin", "외가", "--remove")
        self.assertEqual([o["name"] for o in k.saved_origins()], ["회사"])
        text = self.env.read_text(encoding="utf-8")
        self.assertIn("OTHER=keep", text)
        self.assertNotIn("HOME_LATLNG", text)

    def test_existing_home_and_failed_change(self):
        self.cli("home", LINK.format(37.5, 127))
        self.assertIn("1/3곳: 집", self.cli("origin"))
        k.urllib.request.urlopen.side_effect = urllib.error.URLError("x")
        with self.assertRaisesRegex(SystemExit, "그대로"):
            self.cli("origin", "집", "https://naver.me/none")
        self.assertEqual(k.home_coords(), (37.5, 127.0))
        with self.assertRaises(SystemExit):
            self.save("회|사")

    def test_broken_file_is_not_overwritten(self):
        self.file.write_text("{", encoding="utf-8")
        with self.assertRaises(SystemExit):
            self.save("회사")
        self.assertEqual(self.file.read_text(encoding="utf-8"), "{")

    def test_links_for_each_saved_origin_without_requests(self):
        result = self.cli("search", "구", "--naver")
        self.assertIn(k.ORIGIN_HINT, result)
        self.assertIn(k.ORIGIN_HINT, self.cli("search", "구"))
        self.assertNotIn("직선거리의 2배", self.cli("search", "구"))
        self.save("집")
        self.register()
        self.assertEqual(self.cli("search", "구", "--naver").count("에서 길찾기]"), 2)
        self.save("회사")
        result = self.cli("search", "구", "--naver")
        self.assertEqual(result.count("에서 길찾기]"), 4)
        self.assertIn("  - [회사에서 길찾기](https://map.naver.com/", result)
        self.assertFalse([x for x in result.splitlines() if x.startswith("|") and "map.naver" in x])
        self.assertIn("C · 장소 미확인", result)
        self.assertIn("[회사에서 길찾기]", self.cli("compare", "구", "A,B", "--naver"))
        plain = self.cli("search", "구")
        self.assertNotIn("map.naver.com", plain)
        self.assertNotIn(k.ORIGIN_HINT, plain)
        self.api.assert_not_called()

    def test_place_registration(self):
        self.save("집")
        before = self.cli("search", "구", "--naver", "--name", "A")
        self.assertIn("장소 미확인 → [네이버 지도에서 찾기](https://map.naver.com/p/search/A)", before)
        self.assertNotIn("/directions/", before)
        opened = k.urllib.request.urlopen
        opened.side_effect = None
        only_id = "https://map.naver.com/p/entry/place/12860370"
        opened.return_value.__enter__.return_value.geturl.return_value = only_id
        with self.assertRaisesRegex(SystemExit, "도착"):
            self.cli("place", "구", "A", only_id)
        self.cli("place", "구", "A", "https://map.naver.com/p/directions/-/3AJf0U,2z7GeS,A,12860370,PLACE_POI/-/car")
        after = self.cli("search", "구", "--naver", "--name", "A")
        self.assertRegex(after, r"/14372783\.\d+,4181127\.\d+,A,12860370,PLACE_POI/-/car")
        self.assertNotIn("장소 미확인", after)
        row = dict(kindercode="A", lttdcdnt="37.1", lngtcdnt="127")
        self.assertEqual(k.coords_of(row), (35.126809, 129.1129068))
        self.cli("place", "구", "A", LINK.format(37.102, 127.0))
        self.assertEqual(k.coords_of(row), (37.102, 127.0))
        self.assertIn("A", self.cli("place"))
        self.cli("place", "구", "A", "--remove")
        self.assertIn("없음", self.cli("place"))

    def test_place_id_uses_destination(self):
        import route
        url = "https://map.naver.com/p/directions/a,b,x,111,PLACE_POI/c,d,y,222,PLACE_POI/-/car"
        self.assertEqual(route.place_id_in(url), "222")
        self.assertEqual(route.place_id_in("https://map.naver.com/p/search/q/place/333?c=15.00,0,0,0,dh"), "333")
        k.urllib.request.urlopen.side_effect = None
        opened = k.urllib.request.urlopen.return_value.__enter__.return_value
        opened.geturl.return_value = "https://map.naver.com/p/entry/place/444?lng=127.1&lat=37.2"
        self.assertEqual(route.place_from_map_link("https://naver.me/x"), ((37.2, 127.1), "444"))

    def test_origin_from_address_search(self):
        address = "https://map.naver.com/p/directions/-/3AJf0U,2z7GeS,A,,ADDRESS_POI/-/car"
        self.cli("origin", "회사", address)
        self.assertEqual(k.saved_origins()[0]["lat"], 35.126809)
        k.urllib.request.urlopen.side_effect = urllib.error.URLError("x")
        with self.assertRaises(SystemExit):
            self.cli("place", "구", "A", address)

    def test_link_format(self):
        url = origins.car_link(dict(name="집/1", lat=35.1135, lng=129.1125),
                               (35.125344, 129.0763827), "가,나")
        self.assertRegex(url, r"^https://map\.naver\.com/p/directions/14372737\.75\d+,4179316\.05\d+,"
                              r"%EC%A7%91%2F1,,/14368717\.19\d+,4180927\.96\d+,"
                              r"%EA%B0%80%2C%EB%82%98,,/-/car$")

    def test_api_order_and_unknown(self):
        self.save("집")
        with self.assertRaisesRegex(SystemExit, "API 키"):
            self.cli("search", "구", "--naver", "--sort", "dist")
        self.keys()
        self.api.side_effect = [(5.2, 14.4), (1.9, 5.0)]
        data = json.loads(self.cli("search", "구", "--naver", "--sort", "dist", "--json"))
        self.assertEqual([r["kindercode"] for r in data], ["B", "A", "C"])
        self.assertEqual(data[0]["_naver_routes"][0]["status"], "확인")
        self.assertIsNone(data[2]["_naver_routes"][0]["km"])
        self.api.side_effect = [(5.2, 14.4), None]
        result = self.cli("search", "구", "--naver")
        self.assertIn("14분 · 5.2km*", result)
        self.assertIn("* 공시 좌표 기준", result)
        self.assertIn("| 집에서 |", result)
        self.assertIn("| B | 미확인 |", result)
        self.api.side_effect = [(5.2, 14.4), (1.9, 5.0)]
        self.assertIn("| 집에서 자동차 | 14분 · 5.2km* | 5분 · 1.9km* |",
                      self.cli("compare", "구", "A,B", "--naver"))

    def test_api_limits(self):
        self.save("집")
        self.keys()
        self.api.side_effect = origins.RouteDenied
        self.assertIn("조회를 멈췄습니다", self.cli("search", "구", "--naver"))
        self.assertEqual(self.api.call_count, 1)
        self.mock(origins, "MAX_CALLS", 2)
        self.assertIn("상한", self.cli("search", "구", "--naver"))
        with self.assertRaisesRegex(SystemExit, "상한"):
            self.cli("search", "구", "--naver", "--sort", "dist")
        self.assertEqual(self.api.call_count, 1)

    def test_providers_are_not_mixed(self):
        for option in (("--road",), ("--near", "1")):
            with self.assertRaisesRegex(SystemExit, "함께 쓰지 않습니다"):
                self.cli("search", "구", "--naver", *option)


class Drive(unittest.TestCase):
    def call(self, body=None, error=None):
        with patch.object(origins.urllib.request, "build_opener") as opener:
            opened = opener.return_value.open
            if error:
                opened.side_effect = error
            else:
                opened.return_value.__enter__.return_value.read.return_value = json.dumps(body).encode()
            result = origins.drive(dict(lat=35.1, lng=129.1), (35.2, 129.2), "id", "secret")
            return result, opened.call_args.args[0]

    def test_response_and_failures(self):
        body = {"code": 0, "route": {"traoptimal": [{"summary": {"distance": 5300, "duration": 840000}}]}}
        result, request = self.call(body)
        self.assertEqual(result, (5.3, 14.0))
        self.assertIn("start=129.1%2C35.1&goal=129.2%2C35.2", request.full_url)
        self.assertNotIn("secret", request.full_url)
        self.assertIsNone(self.call({"code": 3})[0])
        self.assertIsNone(self.call(error=TimeoutError())[0])
        with self.assertRaises(origins.RouteDenied):
            self.call(error=urllib.error.HTTPError("u", 429, "x", {}, None))


if __name__ == "__main__":
    unittest.main()
