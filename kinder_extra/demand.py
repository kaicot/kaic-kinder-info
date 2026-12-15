"""만 3세 생활권 분석. 지역 집계 자료만 사용하고 경로를 요청하거나 저장하지 않는다."""
import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import mean

from . import recruitment
from .childcare import metric_label


def amount(n):
    if type(n) not in (int, float) or not math.isfinite(n) or n < 0:
        raise ValueError("인원·거리·시간은 음수가 아닌 유한수")
    return n


def ratio(a, b):
    return a / b if b else None


def calendar_day(value):
    # Python 3.9에서도 YYYYMMDD와 YYYY-MM-DD를 동일하게 처리한다.
    if isinstance(value, str) and len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return date.fromisoformat(value)


def check_date(value, cutoff):
    if calendar_day(value) > calendar_day(cutoff):
        raise ValueError("분석 시점 이후 자료")


def forecast_tests(history):
    """연도별 직전 자료로 다음 해 관측 인원을 한 번씩 추정한다."""
    by_year = {h["year"]: h for h in history}
    if len(by_year) != len(history):
        raise ValueError("중복 연도")
    results = []
    for y, target in sorted(by_year.items()):
        cutoff = calendar_day(target["cutoff"])
        if not isinstance(y, int):
            raise ValueError("학년도 확인")
        if cutoff.year >= y:
            raise ValueError("전년도 기준 전망만 허용")
        check_date(target["base_known"], target["cutoff"])
        base = amount(target["base"])
        actual = amount(target["actual"])
        if calendar_day(target["known"]) <= cutoff:
            raise ValueError("결과가 이미 알려진 연도")
        def available(h):
            return h and calendar_day(h["known"]) <= cutoff and calendar_day(h["base_known"]) <= cutoff
        prev = by_year.get(y - 1)
        if not available(prev):
            continue
        naive = amount(prev["actual"])
        predictions = {"전년 유지": naive}
        for n in (1, 3, 5):
            train = [by_year.get(t) for t in range(y - n, y)]
            if all(available(h) and h["base"] > 0 for h in train):
                predictions[f"{n}년 비율"] = base * mean(h["actual"] / h["base"] for h in train)
        models = {}
        for label, pred in predictions.items():
            models[label] = dict(value=pred, error=pred - actual, absolute_error=abs(pred - actual),
                                 direction=(pred > naive) - (pred < naive))
        low, high = min(predictions.values()), max(predictions.values())
        results.append(dict(year=y, actual=actual, actual_direction=(actual > naive) - (actual < naive),
                            models=models, range=[low, high], hit=low <= actual <= high))
    return results


def assessment(tests):
    if not tests:
        return {"evaluated": 0}
    common = set.intersection(*(set(t["models"]) for t in tests))
    return dict(evaluated=len(tests), hits=sum(int(t["hit"]) for t in tests),
                mae={m: mean(t["models"][m]["absolute_error"] for t in tests)
                     for m in sorted(common)})


def transition(rows):
    output = []
    seen = set()
    for row in rows:
        y = row["year"]
        if row["district"] in ("", None) or row["birth_year"] != y - 4:
            raise ValueError("출생집단·지역 확인 필요")
        key = row["district"], y
        if key in seen:
            raise ValueError("중복 진학 기록")
        seen.add(key)
        if (date.fromisoformat(row["daycare_basis"]).year != y - 1
                or row["kinder_basis"] != f"{y}-04-01"):
            raise ValueError("진학 기준일 불일치")
        enrolled = amount(row["kindergarten3"])
        daycare3 = row.get("daycare3")
        share = None
        if daycare3 is not None:
            if row.get("daycare3_basis") != row["kinder_basis"]:
                raise ValueError("만3세 관측일 불일치")
            share = ratio(amount(daycare3), daycare3 + enrolled)
        output.append(dict(year=y, district=row["district"], basis=row["daycare_basis"],
                           kindergarten_basis=row["kinder_basis"],
                           progression=ratio(enrolled, amount(row["daycare2"])),
                           daycare3_share=share))
    return output


def weight(minutes, limit):
    if minutes is None or amount(minutes) > limit:
        return 0
    return 1 if minutes <= limit / 3 else 0.68 if minutes <= 2 * limit / 3 else 0.22


def access(points, children, seats, limit):
    """E2SFCA. 1단계 분모와 2단계에 같은 통학시간 가중치를 사용한다."""
    ratios = {}
    for school, capacity in seats.items():
        denominator = sum(children[i] * weight(p["minutes"].get(school), limit)
                          for i, p in points.items())
        ratios[school] = ratio(capacity, denominator)
    pops, sums = defaultdict(float), defaultdict(float)
    for i, point in points.items():
        d = point["area"]
        pops[d] += children[i]
        value = sum(r * weight(point["minutes"].get(s), limit)
                    for s, r in ratios.items() if r is not None)
        sums[d] += children[i] * value
    return {d: ratio(sums[d], pop) for d, pop in pops.items()}


def incoming(event):
    if "net_children" in event:
        if "children_per_unit" in event or event.get("already_included") not in (None, 0):
            raise ValueError("유입 인원과 가구당 계수 중복")
        return amount(event["net_children"])
    households = amount(event["households"])
    rate = amount(event["children_per_unit"])
    occupied = amount(event["occupancy"])
    external = amount(event["external_share"])
    included = amount(event["already_included"])
    if event["from"] != "외부" or occupied > 1 or external > 1 or not event["assumption"]:
        raise ValueError("입주 계수·분모 확인")
    return amount(households * rate * occupied * external - included)


def moves(points, events, share, cutoff):
    children = {i: amount(p["children"]) for i, p in points.items()}
    seen = set()
    changes = defaultdict(float)
    for event in events:
        check_date(event["known"], cutoff)
        if event["id"] in seen:
            raise ValueError("중복 입주")
        seen.add(event["id"])
        if event["phase"] == "반영됨":
            continue
        if event["phase"] not in ("입학전", "입학후"):
            raise ValueError("입주 시점 필요")
        n = incoming(event) * (share if event["phase"] == "입학후" else 1)
        if event["from"] != "외부":
            changes[event["from"]] -= n
        changes[event["to"]] += n
    for i, change in changes.items():
        children[i] = amount(children[i] + change)
    return children


def rank(candidates):
    """같은 출발점에서 한 번에 입력한 네이버 자동차 결과만 정렬한다."""
    success, unknown = [], []
    if len({r["code"] for r in candidates}) != len(candidates):
        raise ValueError("중복 경로")
    if len({r.get("origin_id") for r in candidates}) > 1:
        raise ValueError("출발점 불일치")
    for item in candidates:
        if (item.get("provider") == "NAVER" and item.get("mode") == "car"
                and item.get("status") == "확인" and item.get("km") is not None):
            success.append(dict(code=item["code"], km=amount(item["km"])))
        else:
            unknown.append(item["code"])
    return dict(ranked=sorted(success, key=lambda r: (r["km"], r["code"])), unknown=unknown)


def fill_groups(rows, cutoff):
    """같은 차수·같은 연령 전용반의 설립 유형별 충원 관측."""
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        check_date(row["known"], cutoff)
        key = row["code"], row["period"]
        if key in seen:
            raise ValueError("중복 충원 기록")
        seen.add(key)
        cap, enrolled = amount(row["capacity"]), amount(row["enrolled"])
        if cap:
            groups[row["period"], row["type"]].append((cap, enrolled))
    return [dict(period=t, type=kind, schools=len(values), full=sum(c == n for c, n in values),
                 capacity=sum(c for c, n in values), enrolled=sum(n for c, n in values))
            for (t, kind), values in sorted(groups.items())]


class MoveError(ValueError):
    """입주 자료 행 번호와 미리 정한 사유만 CLI에 공개한다."""


def validate_move(event, index, basis, year):
    try:
        month = date.fromisoformat(event["move_month"] + "-01")
        if month.isoformat()[:7] != event["move_month"]:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise MoveError(f"입주 {index}행의 입주월 필요 (YYYY-MM)") from None
    if month >= date(year + 1, 3, 1):
        raise MoveError(f"입주 {index}행이 대상 학년도를 벗어남")
    phase = event.get("phase")
    if phase not in ("입학전", "입학후", "반영됨"):
        raise MoveError(f"입주 {index}행의 반영 단계 필요")
    if phase != "반영됨" and (month < date(year, 3, 1)) != (phase == "입학전"):
        raise MoveError(f"입주 {index}행의 입주월과 입학 단계 불일치")
    # 입주 예정월은 전입일을 보장하지 않는다. 같은 달의 부분 전입도 확인한다.
    if (month <= basis) != (phase == "반영됨"):
        note = event.get("basis_note")
        if not isinstance(note, str) or not note.strip():
            raise MoveError(f"입주 {index}행의 인구 기준일과 반영 단계 상충. basis_note에 전입 근거 필요")


def scenario_set(points, populations, seats, scope):
    gaps = sum(p["minutes"].get(s) is None for p in points.values() for s, n in seats.items() if n)
    capacity = sum(seats.values()) if seats else None
    scenarios = []
    for share, children in populations:
        total = sum(children.values())
        if gaps or capacity is None:
            by_time = {m: {p["area"]: None for p in points.values()} for m in (5, 10, 15)}
        else:
            by_time = {m: access(points, children, seats, m) for m in (5, 10, 15)}
        scenarios.append(dict(scope=scope, institutions=len(seats), preapply=share,
                              children=total, seats=capacity, access=by_time,
                              seats_per_child=ratio(capacity, total) if capacity is not None else None))
    return gaps, scenarios


def analyze(data):
    cutoff = data["cutoff"]
    calendar_day(cutoff)
    year = data["year"]
    if data["boundary"] not in ("행정동", "법정동", "시군구"):
        raise ValueError("인구 경계 확인")
    basis = calendar_day(data["population_basis"])
    check_date(data["population_basis"], cutoff)
    if data["birth_year"] != year - 4:
        raise ValueError("만3세 입학 출생연도 확인")
    if data["population_kind"] == "연말연령":
        if (basis.month, basis.day) != (12, 31) or basis.year - data["age"] != year - 4:
            raise ValueError("연말 연령과 출생연도 불일치")
    elif data["population_kind"] == "월별추정":
        if not data.get("assumption"):
            raise ValueError("월별 가정·오차 설명 필요")
    elif data["population_kind"] != "출생연도":
        raise ValueError("거주 인구 기준 필요")
    points, events = data["points"], data.get("moves", [])
    if not points or not data.get("time_source"):
        raise ValueError("거주지와 자동차 시간 출처 필요")
    for index, event in enumerate(events, 1):
        validate_move(event, index, basis, year)
    if data["stage"] not in ("모집계획", "일반공고", "추가잔여"):
        raise ValueError("공급 단계 오류")
    confirmed, combined = defaultdict(int), defaultdict(int)
    amounts = {"직접 기재": [], "원문 계산": [], "가정": []}
    seen = set()
    missing = 0
    for r in data["supply"]:
        check_date(r["known"], cutoff)
        key = r["code"], r["group"]
        if (key in seen or not all(key) or r["stage"] != data["stage"] or r["year"] != year
                or r["age"] != 3 or not r["source"]):
            raise ValueError("중복·모집 범위·근거 확인")
        seen.add(key)
        status = r["status"]
        derived = recruitment.derived_seats(r) if status == "원문 계산" else None
        if (status == "미확인" or (status == "원문 계산" and derived is None)
                or (status == "직접 기재" and r.get("reviewed") is False)):
            missing += 1
            continue
        if status not in amounts or (status == "가정" and not r.get("assumption")):
            raise ValueError("근거 상태 필요")
        value = amount(r["seats"])
        if derived is not None and value != derived:
            raise ValueError("원문 구성과 계산값 불일치")
        if r.get("total") is not None and value > amount(r["total"]):
            raise ValueError("전체 초과")
        amounts[status].append(value)
        combined[r["code"]] += value
        if status != "가정":
            confirmed[r["code"]] += value
    totals = {key: sum(amounts[label]) if amounts[label] else None
              for key, label in (("direct", "직접 기재"), ("derived", "원문 계산"), ("assumed", "가정"))}
    for h in data.get("history", []):
        check_date(h["known"], cutoff)
    populations = [(share, moves(points, events, share, cutoff)) for share in (0, 0.5, 1)]
    confirmed_gaps, observed = scenario_set(points, populations, confirmed, "확인분")
    gaps, scenarios = scenario_set(points, populations, combined, "가정 포함")
    for item in data.get("transitions", []):
        check_date(item["known"], cutoff)
        check_date(item["kinder_basis"], item["known"])
    if data["stage"] != "모집계획" and data.get("remaining_demand_confirmed") is not True:
        raise ValueError("일반·추가모집은 해당 단계의 남은 지원 대상만 사용")
    tests = forecast_tests(data.get("history", []))
    care = {}
    for group in data.get("daycare_observations", []):
        check_date(group["retrieved"], cutoff)
        age = group["age"]
        if age not in (2, 3) or age in care or not group["source"]:
            raise ValueError("어린이집 관측 범위 확인")
        if group.get("basis"):
            check_date(group["basis"], group["retrieved"])
        metrics = {name: amount(group[name]) if group.get(name) is not None else None
                   for name in ("classes", "enrolled", "capacity")}
        coverage = group.get("coverage", {})
        for key, item in coverage.items():
            n, target, state = item["count"], item["target"], item["status"]
            if (type(n) is not int or n < 0 or (target is not None and (type(target) is not int or target < 1))
                    or (metrics[key] is None) != (n == 0)
                    or state not in ("미확인", "부분합", "전수") or (state == "미확인") != (n == 0)
                    or (state == "전수" and (not group.get("basis") or n != target))):
                raise ValueError("항목별 관측 범위 확인")
        care[age] = dict(**metrics, coverage=coverage, status=group["status"],
                         basis=group.get("basis"), retrieved=group["retrieved"], source=group["source"])
    return dict(year=year, stage=data["stage"], daycare_observations=care, cutoff=cutoff, source=data["time_source"],
                population_basis=data["population_basis"], population_kind=data["population_kind"],
                assumption=data.get("assumption"), missing_groups=missing, assumed_groups=len(amounts["가정"]),
                supply_totals=totals, confirmed_scenarios=observed, confirmed_missing_times=confirmed_gaps,
                missing_times=gaps, scenarios=scenarios,
                transition=transition(data.get("transitions", [])),
                tests=tests, assessment=assessment(tests),
                fills=fill_groups(data.get("fills", []), cutoff))


def display(report):
    scope = "전원 희망" if report["stage"] == "모집계획" else "해당 단계 잔여 수요"
    print(f"{report['year']}학년도 만3세 {report['stage']} · {scope} 조건부 시나리오")
    print(f"인구 {report['population_basis']} {report['population_kind']} · {report['assumption'] or ''}")
    print(f"교통 {report['source']} · 확인 소계에서 제외한 공급 "
          f"{report['missing_groups'] + report['assumed_groups']}행 "
          f"(미확인 {report['missing_groups']}행 · 가정 {report['assumed_groups']}행)")
    totals = report["supply_totals"]
    print(" · ".join(f"{label} {totals[k]}명" if totals[k] is not None else f"{label} —"
                     for k, label in (("direct", "직접 기재"), ("derived", "원문 계산"), ("assumed", "가정 추가"))))
    print("아동당 자리 지표. 경로가 빠진 범위의 접근성은 보류합니다. 합격률로 해석할 수 없습니다.")
    sections = [(report["confirmed_scenarios"], report["confirmed_missing_times"])]
    if report["assumed_groups"]:
        sections.append((report["scenarios"], report["missing_times"]))
    for rows, gaps in sections:
        print(f"\n{rows[0]['scope']} · {rows[0]['institutions']}곳 · 경로 누락 {gaps}쌍")
        for row in rows:
            count = f"{row['seats']}자리" if row["seats"] is not None else "모집인원 미확인"
            print(f"\n사전지원 {row['preapply']:.0%} · 권역 {row['children']:.1f}명 · {count}")
            print("|지역|전체|5분|10분|15분|\n|---|---:|---:|---:|---:|")
            for area in row["access"][5]:
                values = [row["seats_per_child"]] + [row["access"][m][area] for m in (5, 10, 15)]
                print("|" + area + "|" + "|".join("—" if x is None else f"{x:.3f}" for x in values) + "|")
    for age, group in report["daycare_observations"].items():
        print(f"어린이집 만{age}세 전용반 · 기관 집계 {group['status']} · 기준일 {group['basis'] or '미확인'} · " +
              " · ".join(f"{label} {metric_label(group, key)}"
                         for key, label in (("classes", "학급"), ("enrolled", "현원"), ("capacity", "정원"))))
    for r in report["transition"]:
        print(f"시설 소재지 기준 {r['district']} {r['year']}년 진학 집계비 "
              + ("미확인" if r["progression"] is None else f"{r['progression']:.3f}"))
    for r in report["fills"]:
        print(f"{r['period']} {r['type']} · 재원 {r['enrolled']}/{r['capacity']}명 "
              f"· 만석 {r['full']}/{r['schools']}곳")
    score = report["assessment"]
    if score["evaluated"]:
        print("연도별 절대오차 평균(명) · " +
              " · ".join(f"{m} {v:.2f}" for m, v in score["mae"].items()))
        print(f"모형 간 범위 적중 {score['hits']}/{score['evaluated']}회")
    else:
        print("과거 검증 자료 부족")


def from_file(path):
    return analyze(json.loads(Path(path).read_text(encoding="utf-8-sig")))
