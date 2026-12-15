"""시군구별 어린이집 반 자료. 시설 정원과 연령별 정원 소계를 구분한다."""
import csv
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

BASE = "https://api.childcare.go.kr/mediate/rest/cpmsapi030/cpmsapi030/request"
KST = timezone(timedelta(hours=9))
LIMIT = 8 * 1024 * 1024
AGES = {f"0{i}": f"만{i}세" for i in range(6)}
AGES.update(m2="영아혼합", m3="영유아혼합", m5="유아혼합", sp="특수/장애아")


class ChildcareError(ValueError):
    pass


def number(text):
    value = str(text or "").strip()
    return int(value) if re.fullmatch(r"[0-9]{1,9}", value) else None


def parse_xml(raw, retrieved):
    if len(raw) > LIMIT or b"\x00" in raw or b"<!" in raw.upper():
        raise ChildcareError("030 응답 형식·크기 오류")
    try:
        root = ET.fromstring(raw.decode("utf-8-sig"))
    except (ET.ParseError, UnicodeError, LookupError, ValueError):
        raise ChildcareError("030 XML 확인 불가") from None
    if root.findtext(".//errmsg") or not root.findall(".//item"):
        raise ChildcareError("030 인증·오류 응답 또는 빈 자료. 명부 확인 필요")
    result = []
    for item in root.iter("item"):
        def field(key):
            return (item.findtext(key) or "").strip()
        groups = [{"label": label, "classes": number(field("class_cnt_" + key)),
                   "enrolled": number(field("child_cnt_" + key)), "capacity": None}
                  for key, label in AGES.items()]
        result.append(dict(code=field("stcode"), name=field("crname"),
                           district=field("sigunguname"), type=field("crtypename"),
                           operation=field("crstatusname"), reference=field("datastdrdt"),
                           retrieved=retrieved, source=BASE, groups=groups,
                           facility_capacity=number(field("crcapat")),
                           enrolled_total=number(field("crchcnt")),
                           class_count=number(field("class_cnt_tot")),
                           class_enrolled=number(field("child_cnt_tot"))))
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(region, key):
    params = urllib.parse.urlencode({"key": key, "arcode": region})
    with urllib.request.build_opener(NoRedirect).open(BASE + "?" + params, timeout=15) as response:
        return response.read(LIMIT + 1)


def daily(region, key, cache):
    """KST 일별 1회. 실패·동시 요청도 같은 날 재전송하지 않는다."""
    now = datetime.now(KST)
    directory = Path(cache) / "daycare"
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / f"030-{region}-{now.date()}.json"
    if file.exists():
        return json.loads(file.read_text(encoding="utf-8")), 0
    if not key:
        raise ChildcareError("CHILDCARE_API_KEY 미설정. 포털 030 활용신청 또는 --snapshot 사용")
    try:
        file.with_suffix(".attempt").touch(exist_ok=False)
    except FileExistsError:
        raise ChildcareError("오늘 요청 진행 중 또는 실패. 중복 전송 보류") from None
    try:
        raw = download(region, key)
    except Exception:
        raise ChildcareError("030 HTTPS 요청 실패. 재시도 보류") from None
    rows = parse_xml(raw, now.isoformat())
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False) as tmp:
        json.dump(rows, tmp, ensure_ascii=False)
    os.replace(tmp.name, file)
    return rows, 1


def csv_rows(file):
    with Path(file).open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def snapshot_rows(region, directory):
    """공식 공개 상세 표를 두 CSV로 정리한 자료. 명부에 없는 기관을 조용히 버리지 않는다."""
    groups = defaultdict(list)
    folder = Path(directory)
    for item in csv_rows(folder / "childcare_classes_current.csv"):
        code = item["institution_code"]
        if not code.startswith(region):
            continue
        if not any(item[k] for k in ("classes", "class_max_capacity", "enrolled")):
            continue
        groups[code].append(dict(label=item["class_age_label"], classes=number(item["classes"]),
                                 capacity=number(item["class_max_capacity"]),
                                 enrolled=number(item["enrolled"]), source=item["source_url"],
                                 reference=item["reference_date"], retrieved=item["retrieved_at"]))
    rows = []
    for item in csv_rows(folder / "childcare_institutions_current.csv"):
        code = item["institution_code"]
        if code.startswith(region):
            rows.append(dict(code=code, name=item["name"], district=item["district"],
                             type=item["institution_type"], operation=item.get("operation") or "미확인",
                             source=item["source_url"], reference=item["reference_date"],
                             retrieved=item["retrieved_at"], groups=groups.pop(code, []),
                             facility_capacity=number(item["facility_capacity"]),
                             enrolled_total=number(item["enrolled_total"])))
    if groups:
        raise ChildcareError("기관 명부와 상세표의 코드 불일치")
    return rows


def validate(row):
    groups = row["groups"]
    if row["operation"] not in ("정상", "운영", "미확인"):
        return "운영상태 확인 필요"
    if not groups:
        return "상세 누락"
    if len(set(g["label"] for g in groups)) != len(groups):
        return "중복 반"
    if any(g.get("reference", row["reference"]) != row["reference"] for g in groups):
        return "시점 불일치"
    if any((g["enrolled"] is None and g["label"] != "기타")
           or g["classes"] is None for g in groups):
        return "반 자료 누락"
    if any(g["classes"] == 0 and g["enrolled"] for g in groups):
        return "반 수 불일치"
    known = [g["enrolled"] for g in groups if g["enrolled"] is not None]
    if not known:
        return "반 자료 누락"
    row["missing_enrollment"] = [g["label"] for g in groups if g["enrolled"] is None]
    total = sum(known)
    if total != row["enrolled_total"] or row.get("class_enrolled", total) != total:
        return "현원 불일치"
    if "class_count" in row and row["class_count"] != sum(g["classes"] for g in groups):
        return "반 합계 불일치"
    return "통과"


def summarize(region, rows, roster=None, source="030"):
    if not rows:
        raise ChildcareError("해당 지역의 자료 없음. 0명으로 해석 불가")
    counts = Counter(r["code"] for r in rows)
    if any(not re.fullmatch(region + r"\d{6}", code) for code in counts):
        raise ChildcareError("지역 또는 기관코드 불일치")
    duplicates = sorted(c for c in counts if counts[c] > 1)
    dates = {r["reference"] for r in rows}
    basis = next(iter(dates)) if len(dates) == 1 else ""
    expected = set()
    records = []
    if roster:
        records = [r for r in csv_rows(roster) if r["institution_code"].startswith(region)]
        expected = {r["institution_code"] for r in records}
    target = (len(expected) if basis and expected and len(expected) == len(records)
              and all(r["reference_date"] == basis for r in records) else None)
    matched = target is not None and expected == set(counts)
    for row in rows:
        row["check"] = "중복 코드" if counts[row["code"]] > 1 else validate(row)
    usable = [r for r in rows if r["check"] == "통과"]
    truncated = source == "030" and len(rows) == 50
    complete = (matched and not truncated and len(usable) == len(rows)
                and all(r["operation"] in ("정상", "운영") and not r["missing_enrollment"] for r in usable))
    details = {}
    for label in dict.fromkeys([*AGES.values(), *(g["label"] for r in rows for g in r["groups"])]):
        entries = [g for r in usable for g in r["groups"] if g["label"] == label]
        detail = {"coverage": {}}
        for field in ("classes", "capacity", "enrolled"):
            values = [g[field] for g in entries if g[field] is not None]
            status = ("전수" if complete and len(values) == target else
                      "부분합" if values else "미확인")
            detail[field] = sum(values) if values else None
            detail["coverage"][field] = dict(count=len(values), target=target, status=status)
        states = {m["status"] for m in detail["coverage"].values()}
        detail["status"] = next(iter(states)) if len(states) == 1 else "부분합"
        detail["observed"] = detail["coverage"]["enrolled"]["count"]
        detail["capacity_count"] = detail["coverage"]["capacity"]["count"]
        details[label] = detail
    return dict(schema="daycare-v1", region=region, source=source, reference=basis or None,
                status="전수" if complete else ("부분합" if usable else "미확인"),
                received=len(rows), usable=len(usable), duplicates=duplicates,
                incomplete_fields=sum(bool(r.get("missing_enrollment")) for r in usable),
                checks=dict(Counter(r["check"] for r in rows)), possible_truncation=truncated,
                roster_match=matched, missing=sorted(expected - set(counts)) if roster else None,
                unexpected=sorted(set(counts) - expected) if roster else None,
                groups=details, institutions=rows)


def collect(region, *, key, cache, snapshot=None, roster=None, fresh=False):
    if not re.fullmatch(r"[0-9]{5}", region):
        raise ChildcareError("시군구 코드 5자리 필요")
    if snapshot:
        rows, requests = snapshot_rows(region, snapshot), 0
    else:
        rows, requests = daily(region, key, cache)
    result = summarize(region, rows, roster, "snapshot" if snapshot else "030")
    result.update(requests=requests, cache_hit=not snapshot and requests == 0)
    return result


def metric_label(row, field):
    value = row[field] if row[field] is not None else "미확인"
    coverage = row.get("coverage", {}).get(field)
    if not coverage:
        return f"{value} (항목별 범위 미확인)" if row[field] is not None else value
    target = coverage["target"] if coverage["target"] is not None else "?"
    return f"{value} ({coverage['count']}/{target}곳 · {coverage['status']})"


def display(data):
    print(f"어린이집 {data['region']} · {data['source']} · 기관 검산 {data['status']} · "
          f"검산 {data['usable']}/{data['received']}곳 · 기준 {data['reference'] or '미확인'}")
    print(f"요청 {data['requests']}회 · 캐시 {data['cache_hit']} · 검산 {data['checks']}")
    if data["incomplete_fields"]:
        print(f"현원 합계 일치 중 기타 반 현원 미표시 {data['incomplete_fields']}곳")
    if data["possible_truncation"]:
        print("50행 잘림 의심")
    print("|반|학급|정원|현원|\n|---|---|---|---|")
    for label, row in data["groups"].items():
        cells = "|".join(metric_label(row, key) for key in ("classes", "capacity", "enrolled"))
        print(f"|{label}|{cells}|")
