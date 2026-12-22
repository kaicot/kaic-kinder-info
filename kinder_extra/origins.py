"""자주 쓰는 출발지와 네이버 자동차 길찾기.

링크는 외부로 아무것도 보내지 않고 만든다. 사용자가 열었을 때만 네이버에 좌표가 간다.
사용자가 자기 네이버 API 키를 설정한 경우에만 거리·시간을 조회하고 결과는 저장하지 않는다.
"""
import json
import math
import urllib.error
import urllib.parse
import urllib.request

HOME = "집"
MAX_ORIGINS = 3
MAX_CALLS = 60          # 명령 한 번의 네이버 API 호출 상한
API = "https://maps.apigw.ntruss.com/map-direction/v1/driving"


class OriginError(ValueError):
    pass


class RouteDenied(Exception):
    """인증 거부·한도 초과. 같은 명령에서 더 호출하지 않는다."""


def check_name(name):
    name = str(name or "").strip()
    if not name or len(name) > 10 or any(c in name for c in "|[]()\r\n"):
        raise OriginError("출발지 이름은 괄호 없이 1~10자로 적어 주세요. 예: 집, 회사")
    return name


def load(path):
    """집을 뺀 출발지 목록. 파일이 깨졌으면 덮어쓰지 않도록 오류로 알린다."""
    if not path.exists():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        return [dict(name=check_name(i["name"]), lat=float(i["lat"]), lng=float(i["lng"]))
                for i in items]
    except (ValueError, KeyError, TypeError) as exc:
        raise OriginError(f"{path.name} 형식을 읽지 못했습니다. 파일을 확인해 주세요.") from exc


def save(path, items):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _point(coords, name, place_id=None):
    lat, lng = coords
    half = 20037508.342789244
    x = lng * half / 180
    y = math.log(math.tan((90 + lat) * math.pi / 360)) / math.pi * half
    return f"{x:.4f},{y:.4f},{urllib.parse.quote(str(name), safe='')}," + (
        f"{place_id},PLACE_POI" if place_id else ",")


def car_link(origin, there, name, place_id=None):
    """네이버 지도의 자동차 길찾기 화면 주소. 출발지 좌표가 들어 있다.

    PC는 장소 번호로, 휴대폰은 좌표로 도착지를 잡는다. there에는 공시 좌표가 아니라
    네이버에서 확인한 좌표를 넘긴다(공시 좌표가 실제와 수백 m 다른 사례 확인).
    """
    start = _point((origin["lat"], origin["lng"]), origin["name"])
    return f"https://map.naver.com/p/directions/{start}/{_point(there, name, place_id)}/-/car"


def search_link(name, addr=""):
    """유치원 이름으로 찾는 네이버 지도 주소. 도착 위치가 맞는지 대조할 때 쓴다."""
    query = " ".join([*str(addr or "").split()[:2], str(name)])
    return "https://map.naver.com/p/search/" + urllib.parse.quote(query, safe="")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def drive(origin, there, key_id, secret):
    """(km, 분). 실패하면 None. 오류 원문은 좌표·키가 섞일 수 있어 버린다."""
    query = urllib.parse.urlencode(dict(start=f"{origin['lng']},{origin['lat']}",
                                        goal=f"{there[1]},{there[0]}", option="traoptimal"))
    request = urllib.request.Request(f"{API}?{query}", headers={
        "x-ncp-apigw-api-key-id": key_id, "x-ncp-apigw-api-key": secret})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
            data = json.loads(response.read(2_097_152).decode("utf-8"))
        summary = data["route"]["traoptimal"][0]["summary"]
        return summary["distance"] / 1000, summary["duration"] / 60000
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 429):
            raise RouteDenied from None
        return None
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None


def routes(origins, targets, key_id=None, secret=None):
    """targets: [(코드, 이름, 좌표|None, 확인한 장소|None)] → ({코드: [출발지별 결과]}, 안내문|None)

    장소를 확인하지 않은 유치원에는 길찾기 링크를 만들지 않는다. API 결과는 공시 좌표 기준으로 표시한다.
    """
    note = None
    calculate = bool(key_id and secret)
    if calculate and len(origins) * len(targets) > MAX_CALLS:
        calculate = False
        note = (f"조회 {len(origins) * len(targets)}건이 상한 {MAX_CALLS}건을 넘어 링크만 표시합니다. "
                "지역·연령·이름이나 --limit으로 후보를 줄여 주세요.")
    result = {}
    for code, name, there, place in targets:
        result[code] = cells = []
        for origin in origins:
            cell = dict(origin=origin["name"], provider="NAVER", mode="car", km=None,
                        minutes=None, status="좌표 미확인", url=None,
                        basis="네이버 장소" if place else "공시 좌표")
            cells.append(cell)
            if not there:
                continue
            cell["status"] = "장소 미확인"
            if place:
                cell.update(url=car_link(origin, there, name, place.get("id")), status="링크")
            if not calculate:
                continue
            try:
                found = drive(origin, there, key_id, secret)
            except RouteDenied:
                calculate, found = False, None
                note = ("네이버 API 인증이 거부됐거나 한도를 넘어 조회를 멈췄습니다. "
                        "나머지는 링크로 확인해 주세요.")
            if found:
                cell.update(km=round(found[0], 2), minutes=round(found[1], 1), status="확인")
            else:
                cell["status"] = "미확인"
    return result, note


def queried(found):
    """거리·시간을 실제로 조회한 결과가 있는지. 링크만 만든 경우는 False."""
    return any(c["status"] in ("확인", "미확인") for cells in found.values() for c in cells)


def cell_text(cell):
    if cell["status"] == "확인":
        return (f"{cell['minutes']:.0f}분 · {cell['km']:.1f}km"
                + ("*" if cell["basis"] == "공시 좌표" else ""))
    return "미조회" if cell["status"] == "링크" else cell["status"]


def link_lines(targets, found):
    """표 밖에 놓는 길찾기 링크. 표 안 링크를 누르기 어려운 모바일 앱이 있다."""
    lines = []
    for code, name, addr in targets:
        cells = found[code]
        if any(c["url"] for c in cells):
            lines.append(f"- {name}")
            lines += [f"  - [{c['origin']}에서 길찾기]({c['url']})" for c in cells]
        else:
            lines.append(f"- {name} · 장소 미확인 → [네이버 지도에서 찾기]({search_link(name, addr)})")
    return lines
