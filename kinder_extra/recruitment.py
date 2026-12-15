"""원문 검토자가 입력한 모집 행을 단계별로 검산한다."""
from datetime import date
import json
from pathlib import Path

STAGES = ("재학예정", "모집계획", "우선배정", "우선등록", "일반공고", "추가잔여")


def count(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("인원은 0 이상 정수 또는 null")
    return value


def derived_seats(row):
    """같은 모집표의 모든 연령별 인원과 학급 수를 검산한다."""
    total = count(row.get("total"))
    derived = None
    if row.get("per_class") is not None:
        n = count(row.get("classes"))
        target = count(row.get("per_class"))
        other = count(row.get("other_per_class"))
        if not n or other is None or (target + other) * n != total:
            raise ValueError("전체 모집 인원과 학급 구성 불일치")
        if (row.get("reviewed") is True and row.get("table") == "모집표"
                and row.get("stage") == "모집계획"):
            derived = n * target
    return derived


def validate(row):
    for key in ("code", "name", "group", "source", "location", "checked", "published"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError("기관·근거·날짜 필요")
    if date.fromisoformat(row["published"]) > date.fromisoformat(row["checked"]):
        raise ValueError("조회일 이전 공고만 허용")
    total, direct, assumption = (count(row.get(k)) for k in ("total", "direct", "scenario"))
    derived = derived_seats(row)
    if any(v is not None and total is not None and v > total for v in (direct, assumption)):
        raise ValueError("연령별 인원이 전체보다 큼")
    if direct is not None and derived is not None and direct != derived:
        raise ValueError("직접 기재와 원문 계산 불일치")
    if row.get("reviewed") is not True:
        direct = derived = None
    if direct is not None:
        derived = None
    if assumption is not None and not row.get("assumption"):
        raise ValueError("시나리오 근거 필요")
    return {**row, "total": total, "direct": direct, "derived": derived, "scenario": assumption,
            "status": "직접 기재" if direct is not None else "원문 계산" if derived is not None else "미확인"}


def reconcile(records, year, age, stage, cutoff=None):
    if stage not in STAGES or age not in (3, 4, 5) or not 2000 <= year <= 2100:
        raise ValueError("학년도·단계·연령 오류")
    selected = {}
    for record in records:
        if (record["year"], record["age"], record["stage"]) != (year, age, stage):
            continue
        if cutoff and date.fromisoformat(record["checked"]) > date.fromisoformat(cutoff):
            continue
        row = validate(record)
        key = row["code"], row["group"]
        if key in selected:
            prior = selected[key]
            if (row.get("replaces") != prior["source"] or row["published"] < prior["published"]
                    or not row.get("reviewed")):
                raise ValueError("중복 모집단위 또는 정정 근거 미확인")
        selected[key] = row
    rows = list(selected.values())
    if not rows:
        raise ValueError("일치하는 모집 자료 없음")
    sums = {}
    for field in ("direct", "derived", "scenario"):
        values = [r[field] for r in rows if r[field] is not None]
        sums[field] = sum(values) if values else None
    return dict(year=year, age=age, stage=stage, unit="명", rows=rows, sums=sums,
                unknown=sum(r["status"] == "미확인" for r in rows),
                institutions=len(set(r["code"] for r in rows)))


def from_file(file, **options):
    data = json.loads(Path(file).read_text(encoding="utf-8-sig"))
    args = {k: options.get(k) or data[k] for k in ("year", "age", "stage")}
    return reconcile(data["records"], **args, cutoff=options.get("cutoff"))


def display(report):
    print(f"{report['year']}학년도 만{report['age']}세 {report['stage']} · {report['institutions']}곳 · 명")
    print("|기관(코드)·모집단위|전체|직접|원문 계산|가정|상태|공고일·확인일·근거|\n|---|---:|---:|---:|---:|---|---|")
    for row in report["rows"]:
        cells = "|".join(str(row[key]) if row[key] is not None else "—"
                         for key in ("total", "direct", "derived", "scenario"))
        print(f"|{row['name']}({row['code']}) {row['group']}|{cells}|{row['status']}|"
              f"{row['published']} · {row['checked']} · {row['source']} {row['location']}|")
    print(f"직접 기재 {report['sums']['direct'] if report['sums']['direct'] is not None else '—'} · "
          f"원문 계산 {report['sums']['derived'] if report['sums']['derived'] is not None else '—'} · "
          f"미확인 {report['unknown']}행. 전체와 연령별 수치, 가정을 더하지 않습니다.")
