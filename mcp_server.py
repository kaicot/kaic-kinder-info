#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""유치원알리미 MCP 서버 (kaic-kinder-info).

kinderinfo.py 의 CLI 를 같은 프로세스 안에서 호출해 MCP 도구로 노출한다.
(Windows 에서 MCP stdio 서버 내부의 subprocess 호출이 교착되는 문제가 있어
서브프로세스 대신 in-process 로 실행하고, stdout 캡처 + SystemExit 처리로 감쌌다.)

등록 — 반드시 파이썬 절대 경로 사용('python'은 스토어 스텁으로 잡혀 연결 실패):
  Claude Code:
    claude mcp add --scope user kaic-kinder-info -- "<파이썬 절대경로>" "<저장소 경로>/mcp_server.py"
  Codex:
    codex mcp add kaic-kinder-info -- "<파이썬 절대경로>" "<저장소 경로>/mcp_server.py"

파이썬 절대 경로는 `where python`(Windows) / `which python3`(Mac·Linux)로 확인한다.
자세한 내용은 README.md 와 AGENTS.md 참고.
"""
import contextlib
import io
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import kinderinfo  # noqa: E402  (프로젝트 로컬 모듈)
from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP(
    "kaic-kinder-info",
    instructions=(
        f"유치원알리미(교육부) 공시 데이터 조회 도구 v{kinderinfo.__version__}. "
        "지역별 유치원 검색, 1곳 종합 리포트, 여러 곳 비교표를 마크다운으로 돌려준다. "
        "원비·연령별 혼합반 구성·시정명령은 웹 공시로 확인할 수 있다. "
        "최신 자료를 요청하면 검색·상세 조회의 fresh=True를 사용하고 공시 기준 시점을 함께 설명할 것. "
        "모집요강·경쟁률은 데이터에 없으므로 지어내지 말 것."),
)
_lock = threading.Lock()  # redirect_stdout 이 전역이라 동시 호출 직렬화


def _run(*argv: str) -> str:
    with _lock:
        buf_out, buf_err = io.StringIO(), io.StringIO()
        old_argv = sys.argv
        sys.argv = ["kinderinfo.py", *argv]
        code = 0
        try:
            with contextlib.redirect_stdout(buf_out), \
                 contextlib.redirect_stderr(buf_err):
                kinderinfo.main()
        except SystemExit as e:  # sys.exit("...") 메시지 전달
            code = e.code
        except Exception as e:  # noqa: BLE001 — 서버는 죽지 않게
            code = f"내부 오류: {type(e).__name__}"
        finally:
            sys.argv = old_argv
    out = buf_out.getvalue().strip()
    err = buf_err.getvalue().strip()
    parts = [out]
    if code not in (0, None):
        parts.append(str(code))
    if out and err:
        parts.extend(line for line in err.splitlines() if line.startswith(("⚠ 후보", "⚠ 지역")))
    if not out and err:  # discover 진행 로그 등은 stderr 로 나옴
        parts.append(err[-1500:])
    result = "\n".join(p for p in parts if p).strip()
    return result or "(빈 결과)"


@mcp.tool()
def search_kindergartens(region: str, age: int = 0, target: bool = False,
                         estab: str = "", name: str = "", near_km: float = 0,
                         road: bool = False, sort: str = "name",
                         no_web: bool = False, fresh: bool = False,
                         naver: bool = False) -> str:
    """지역별 유치원 검색 — 학급/원아/정원/충원율/운영시간을 마크다운 표로 반환.

    Args:
        region: '서울'(시도 전체), '서울 강남구', 또는 시군구코드(예: 11680)
        age: 대상 연령반(3|4|5). 0이면 연령 필터 없음
        target: True면 .env 의 CHILD_BIRTH_YM 으로 입학 연령반을 자동 계산
        estab: 설립유형 필터 — '공립' | '사립' | '국립' (빈값=전체)
        name: 유치원명 부분일치 필터
        near_km: 집에서 N km 이내만. 0이면 전체. road=True면 도로 거리 기준
        road: True면 **자차 도로 거리·시간**을 조회해 함께 표시(키 불필요, 수 초 추가).
              OSRM을 사용하므로 네이버 지정 시 대체하지 않음. 좌표·경로 미확인은 순위 밖에 표시
        sort: 'name'(이름순) | 'size'(해당 연령 정원 많은순) | 'fill'(충원율순)
              | 'dist'(가까운 순 — road=True면 도로 거리 기준)
        no_web: True면 혼합반의 세부 연령 구성을 확인하지 않고 '미확인' 후보로 포함.
                기본 False가 정확하며, 빠른 임시 검색에만 True 사용
        fresh: True면 CLI의 --fresh로 조회 캐시를 건너뛰고 공시 자료를 다시 받음.
               최신 조회 요청 때 사용. 원본 공시의 기준 시점 자체가 바뀌는 것은 아님
        naver: True면 저장한 출발지(최대 3곳)마다 네이버 자동차 길찾기 표시.
               road·near_km과 함께 쓰지 않음
    """
    args = ["search", region, "--sort", sort]
    if target:
        args.append("--target")
    if age in (3, 4, 5):
        args += ["--age", str(age)]
    if near_km and near_km > 0:
        args += ["--near", str(near_km)]
    if road:
        args.append("--road")
    if naver:
        args.append("--naver")
    if no_web:
        args.append("--no-web")
    if estab:
        args += ["--estab", estab]
    if name:
        args += ["--name", name]
    if fresh:
        args.append("--fresh")
    return _run(*args)


@mcp.tool()
def kindergarten_profile(region: str, name: str, web: bool = False,
                         extended: bool = False, fresh: bool = False) -> str:
    """유치원 1곳의 전체 공시 항목 종합 리포트(기본현황·건물·수업일수·교사근속·
    통학차량·안전점검·CCTV·환경위생·보험·방과후 등 + 파생 지표).

    Args:
        region: '서울 강남구' 같은 지역 (검색 범위)
        name: 유치원명 부분일치(예: '햇살') 또는 kindercode
        web: True면 연령별 전용·혼합 학급 구성, 원비·시정명령 이력을
             유치원알리미 웹에서 함께 조회(수 초 추가). 혼합반, 원비,
             행정처분을 물으면 True로 호출할 것
        extended: True면 급식·보건·재정·통학버스와
                  병설 모초등학교 보조정보까지 조회
        fresh: True면 CLI의 --fresh로 조회 캐시를 건너뛰고 공시 자료를 다시 받음.
               web/extended와 함께 사용 가능. 공시 기준 시점은 결과에서 확인할 것
    """
    args = ["profile", region, name]
    if web:
        args.append("--web")
    if extended:
        args.append("--extended")
    if fresh:
        args.append("--fresh")
    return _run(*args)


@mcp.tool()
def compare_kindergartens(region: str, names: str, age: int = 0,
                          target: bool = False, naver: bool = False) -> str:
    """여러 유치원의 핵심 지표(연령별 학급당 원아, 충원율, 교사 근속, CCTV,
    통학차량, 방과후 포함 운영일수 등)를 마크다운 비교표로 반환.

    Args:
        region: '서울 강남구' 또는 '서울' 같은 지역
        names: 쉼표로 구분한 유치원명들 (예: '햇살,푸른숲,○○초등학교병설')
        age: 기준 연령반(3|4|5). 0이면 만3세 기준
        target: True면 .env 의 CHILD_BIRTH_YM 으로 기준 연령을 자동 계산
        naver: True면 저장한 출발지(최대 3곳)마다 네이버 자동차 길찾기 표시
    """
    args = ["compare", region, names]
    if naver:
        args.append("--naver")
    if target:
        args.append("--target")
    if age in (3, 4, 5):
        args += ["--age", str(age)]
    return _run(*args)


@mcp.tool()
def kindergarten_schedule(region: str, name: str, year: int = 0,
                          meals: bool = False) -> str:
    """초등학교 병설유치원의 방학·학사일정(모초등학교 기준, NEIS).
    "방학 언제야?" 류 질문에 사용. 사립·단설은 조회되지 않으며 그 사실과
    연락처를 안내한다. .env 에 NEIS_API_KEY 필요(없으면 발급 안내가 나온다).

    Args:
        region: '서울 강남구' 같은 지역
        name: 유치원명 부분일치 (병설유치원)
        year: 학년도(예: 2026). 0이면 현재 학년도
        meals: True면 모초등학교 급식 식단도 함께 표시
    """
    args = ["schedule", region, name]
    if year:
        args += ["--year", str(year)]
    if meals:
        args.append("--meals")
    return _run(*args)


@mcp.tool()
def kindergarten_report(region: str = "", names: str = "", age: int = 0,
                        target: bool = False, no_web: bool = False,
                        questions: bool = False, extended: bool = False) -> str:
    """최종 후보 브리핑 — 비교표 + 유치원별 상세 + 추이를 한 문서로 만든다.
    후보를 좁힌 뒤 "브리핑 만들어줘" 류 요청에 사용. 방문·전화 질문지는
    사용자가 명시적으로 요청했을 때만 questions=True로 추가한다.
    류 요청에 사용. 전용·혼합 학급 구성, 원비·시정명령·평가(웹 공시)와
    충원율·혼합반 원아 추이가 기본 포함.

    Args:
        region: '서울 강남구' 같은 지역. **비우면 save_shortlist 로 저장한 후보 사용**
        names: 쉼표로 구분한 유치원명 1~4곳. 비우면 저장 후보 사용
        age: 기준 연령반(3|4|5). 0이면 만3세
        target: True면 .env 의 CHILD_BIRTH_YM 으로 기준 연령 자동 계산
        no_web: True면 원비·시정명령 웹 조회 생략(빠르게)
        questions: True면 방문·전화 확인 질문 목록 추가. 기본은 False
        extended: True면 급식·보건·재정·교통안전·통학버스까지 포함
    """
    args = ["report"]
    if region and names:
        args += [region, names]
    if target:
        args.append("--target")
    if age in (3, 4, 5):
        args += ["--age", str(age)]
    if no_web:
        args.append("--no-web")
    if questions:
        args.append("--questions")
    if extended:
        args.append("--extended")
    return _run(*args)


@mcp.tool()
def kindergarten_bus(region: str, name: str, fresh: bool = False) -> str:
    """학교안전지원시스템 통학버스 등록현황을 유치원알리미와 교차확인한다.
    차량번호와 개인 이름은 표시하지 않는다."""
    args = ["bus", region, name]
    if fresh: args.append("--fresh")
    return _run(*args)


@mcp.tool()
def kindergarten_traffic_safety(region: str, name: str,
                                recent_years: int = 5, fresh: bool = False) -> str:
    """집→유치원 OSRM 자차 경로와 도로교통공단 공식 어린이 사고다발지
    폴리곤의 교차를 분석한다. 실시간 교통은 반영하지 않고 0건은 안전 판정이 아니다."""
    args = ["traffic", region, name, "--years", str(recent_years)]
    if fresh: args.append("--fresh")
    return _run(*args)


@mcp.tool()
def annex_school_context(region: str, name: str, year: int = 0,
                         fresh: bool = False) -> str:
    """초등학교 병설유치원의 모초등학교 학교알리미 보조정보. 유치원 자체
    공시가 아니라는 한계를 함께 표시한다."""
    args = ["mother-school", region, name]
    if year: args += ["--year", str(year)]
    if fresh: args.append("--fresh")
    return _run(*args)


@mcp.tool()
def kindergarten_extended_disclosure(region: str, name: str,
                                      section: str = "health") -> str:
    """유치원알리미 웹 공시 확장 조회.

    Args:
        section: health(급식·보건·환경) 또는 finance(예산·결산)
    """
    if section not in ("health", "finance"):
        return "[오류] section은 health 또는 finance여야 합니다."
    return _run(section, region, name)


@mcp.tool()
def kindergarten_source_status() -> str:
    """API 키 설정 여부, 도로교통공단 자동 CSV, 통학버스 자동·수동 자료 상태."""
    return _run("sources")


@mcp.tool()
def kindergarten_hours(region: str = "", names: str = "", year: int = 0,
                       target: bool = False) -> str:
    """후보 유치원의 실질 운영시간을 정규 교육과정·일반 방과후·조기돌봄·
    저녁돌봄·방학 운영으로 나눠 비교한다. 공시 전체 범위를 정규시간으로
    오해하지 않도록 출처와 학년도를 함께 표시한다.

    Args:
        region: 지역. 비우면 저장된 후보 사용
        names: 쉼표로 구분한 유치원명 1~6곳. 비우면 저장 후보 사용
        year: 확인할 학년도(예: 2027). 0이면 현재 학년도
        target: True면 CHILD_BIRTH_YM으로 첫 입학 학년도 자동 계산
    """
    args = ["hours"]
    if region and names:
        args += [region, names]
    if year:
        args += ["--year", str(year)]
    if target:
        args.append("--target")
    return _run(*args)


@mcp.tool()
def save_shortlist(region: str = "", names: str = "", show: bool = False,
                   clear: bool = False) -> str:
    """관심 후보 유치원을 저장한다. 저장해 두면 report/trend/diff 를 이름 없이
    쓸 수 있다("내 후보 브리핑 만들어줘"). show=True 는 현재 후보 확인,
    clear=True 는 비우기.

    Args:
        region: '서울 강남구' 같은 지역
        names: 쉼표로 구분한 유치원명들
        show: 저장된 후보 보기
        clear: 후보 비우기
    """
    if clear:
        return _run("pick", "--clear")
    if show or not (region and names):
        return _run("pick", "--show")
    return _run("pick", region, names)


@mcp.tool()
def kindergarten_trend(region: str = "", names: str = "",
                       periods: int = 5, age: int = 3, year: int = 0, round: int = 0) -> str:
    """후보 유치원들의 **추이** — 충원율·만3세 전용반 원아·혼합반 원아·전체 원아/정원·교사 근속
    1년 미만 비율을 최근 N개 공시 차수(기본 5개 ≈ 3년)로 보여준다.
    "추세/추이/변화 어때?", "좋아지고 있어?" 류 질문에 사용.

    Args:
        region: 지역. **비우면 저장된 후보 사용**
        names: 쉼표로 구분한 유치원명들. 비우면 저장 후보 사용
        periods: 차수 개수 (기본 5)
    """
    args = ["trend", "--age", str(age)]
    if year:
        args.extend(["--year", str(year)])
    if round:
        args.extend(["--round", str(round)])
    if region and names:
        args += [region, names]
    if periods and periods != 5:
        args += ["--periods", str(periods)]
    return _run(*args)


@mcp.tool()
def kindergarten_diff(region: str = "", names: str = "", age: int = 3,
                      year: int = 0, round: int = 0) -> str:
    """최신 두 공시 차수 사이의 후보 변화만 추려 보여준다. 새 공시가 게시된
    직후 "우리 후보 뭐 바뀌었어?" 류 질문에 사용.

    Args:
        region: 지역. **비우면 저장된 후보 사용**
        names: 쉼표로 구분한 유치원명들. 비우면 저장 후보 사용
    """
    args = ["diff", "--age", str(age)]
    if year:
        args.extend(["--year", str(year)])
    if round:
        args.extend(["--round", str(round)])
    if region and names:
        args += [region, names]
    return _run(*args)


@mcp.tool()
def raw_data(endpoint: str, region: str) -> str:
    """특정 공시 항목의 원본 JSON. endpoint: basicInfo2(기본현황), building(건물),
    classArea(교실면적), teachersInfo(교직원), lessonDay(수업일수), schoolMeal(급식),
    schoolBus(통학차량), yearOfWork(근속), environmentHygiene(환경위생),
    safetyEdu(안전점검), deductionSociety(공제회), insurance(보험),
    afterSchoolPresent(방과후).

    Args:
        endpoint: 위 엔드포인트명 중 하나
        region: '서울 강남구' 또는 시군구코드
    """
    return _run("raw", endpoint, region)


@mcp.tool()
def set_home_location(map_link: str = "", show: bool = False) -> str:
    """집 위치를 설정한다. **네이버지도 [공유] 링크**를 그대로 넘기면 좌표를 뽑아
    저장하고, 이후 거리 필터(near_km)와 자차 경로(road)를 쓸 수 있다.
    카카오맵 링크는 자체 좌표계라 쓸 수 없으니 네이버 링크를 요청할 것.

    Args:
        map_link: 네이버지도 공유 링크 (예: https://naver.me/XXXXXX)
        show: True면 현재 저장된 좌표만 확인
    """
    if show or not map_link:
        return _run("home", "--show")
    return _run("home", map_link)


@mcp.tool()
def set_origin(name: str = "", map_link: str = "", remove: bool = False) -> str:
    """집·회사 등 출발지를 최대 3곳까지 이 PC에 저장·교체·삭제한다.
    인자 없이 호출하면 저장된 이름만 보여준다. 사용자가 저장을 요청했을 때만 바꿀 것.

    Args:
        name: 출발지 이름 (예: 집, 회사). 이미 있는 이름이면 새 위치로 교체
        map_link: 네이버지도 공유 링크
        remove: True면 해당 이름의 출발지 삭제
    """
    args = ["origin"] + [v for v in (name, map_link) if v]
    if remove:
        args.append("--remove")
    return _run(*args)


@mcp.tool()
def list_regions() -> str:
    """저장된 시도·시군구 코드와 지역별 유치원 수 목록."""
    return _run("regions")


@mcp.tool()
def discover_region(sido: str, full: bool = False) -> str:
    """새 시도의 시군구 코드를 자동 탐색해 저장(최초 1회, 1~2분 소요).
    경기처럼 '일반시+구' 구조인 지역은 full=True 가 필요하다(5~10분).

    Args:
        sido: 시도명 또는 코드 (예: '경남', '서울', '48')
        full: 코드 전수 스캔 여부 (호출량 5배, 5~10분)
    """
    args = ["discover", sido]
    if full:
        args.append("--full")
    return _run(*args)


@mcp.tool()
def daycare_age_classes(region: str, fresh: bool = False, snapshot: str = "", roster: str = "") -> str:
    """시군구 보육반 현원·정원 소계와 검산 범위를 반환한다. 당일 재호출은 하지 않는다."""
    args = ["daycare", region]
    if snapshot:
        args.extend(["--snapshot", snapshot])
    if roster:
        args.extend(["--roster", roster])
    if fresh:
        args.append("--fresh")
    return _run(*args)


@mcp.tool()
def kindergarten_recruitment(file: str, year: int = 0, age: int = 0, stage: str = "") -> str:
    """사용자가 지정한 검토 자료에서 동일 단계의 연령별 모집인원을 검산한다."""
    args = ["recruitment", file]
    for option, value in [("--year", year), ("--age", age), ("--stage", stage)]:
        if value:
            args.extend([option, str(value)])
    return _run(*args)


@mcp.tool()
def kindergarten_demand(file: str) -> str:
    """지역 집계 파일의 확인 공급과 가정 포함 공급을 나눠 5·10·15분 접근성을 비교한다. 경로 요청 없음."""
    return _run("demand", file)


if __name__ == "__main__":
    mcp.run()
