import html
import math
import os
import re
import sqlite3
from urllib.parse import quote

import folium
import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv
from streamlit_folium import st_folium

load_dotenv()
KAKAO_REST_KEY = os.getenv("KAKAO_REST_KEY")
if not KAKAO_REST_KEY:
    try:
        KAKAO_REST_KEY = st.secrets.get("KAKAO_REST_KEY")
    except Exception:
        KAKAO_REST_KEY = None

DB_PATH = "apt_data.db"

TRADE_TYPES = ["매매", "전세", "월세"]
AREA_GROUPS = [
    "59㎡ 미만",
    "59~73㎡",
    "74~83㎡",
    "84~99㎡",
    "100㎡ 이상",
]


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (
        math.sin(dp / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(a))


def normalize_name(name: str) -> str:
    """공백과 '아파트' 문구를 제거해 카카오-국토부 단지명 매칭률을 높임"""
    s = re.sub(r"\s+", "", str(name or ""))
    s = s.replace("아파트", "")
    return s.lower()


def clean_search_keyword(name: str) -> str:
    """뉴스·외부 검색용 단지명에서 끝부분 '아파트' 문구만 가볍게 정리"""
    s = re.sub(r"\s*아파트$", "", str(name or "").strip()).strip()
    return s or str(name or "").strip()


def classify_area(area_m2: float) -> str:
    """전용 면적(㎡)을 보기 쉬운 구간으로 분류"""
    if area_m2 < 59:
        return "59㎡ 미만"
    if area_m2 < 74:
        return "59~73㎡"
    if area_m2 < 84:
        return "74~83㎡"
    if area_m2 < 100:
        return "84~99㎡"
    return "100㎡ 이상"


def format_area_with_pyeong(area_m2) -> str:
    """전용 면적(㎡)을 '84.84㎡ (25.7평)' 형식으로 변환"""
    try:
        val = float(area_m2)
    except (ValueError, TypeError):
        return "-"
    pyeong = val / 3.305785
    return f"{val:.2f}㎡ ({pyeong:.1f}평)"


def format_krw_price(price_man) -> str:
    """만원 단위 정수를 '3억 6510만원' 형식으로 변환"""
    try:
        val = int(round(float(price_man)))
    except (ValueError, TypeError):
        return "-"

    if val <= 0:
        return "0원"

    eok = val // 10000
    rest = val % 10000

    if eok > 0 and rest > 0:
        return f"{eok}억 {rest}만원"
    if eok > 0:
        return f"{eok}억원"
    return f"{rest}만원"


def estimate_walk_min(dist_m: int) -> int:
    """직선거리(m) 기준 도보 시간 추정 (우회계수 1.25 / 보행속도 67m/분)"""
    return max(1, int(round((dist_m * 1.25) / 67.0)))


def visual_len(text: str) -> int:
    """한글·기호는 2, 영문·숫자·공백은 1로 시각적 글자 폭 계산"""
    return sum(2 if ord(ch) > 127 else 1 for ch in str(text))


def calc_col_width(
    values,
    header: str,
    px_per_unit: float = 6.3,
    padding: int = 12,
    min_w: int = 42,
    max_w: int = 185,
) -> int:
    """헤더와 데이터 중 가장 긴 시각적 글자 수에 맞춰 열 너비(px) 산출"""
    max_units = visual_len(header)
    for v in values:
        u = visual_len(v)
        if u > max_units:
            max_units = u
    return int(min(max(max_units * px_per_unit + padding, min_w), max_w))


def geocode_address(query: str):
    if not KAKAO_REST_KEY:
        return None
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}

    # 1) 도로명·지번 주소 검색 시도
    addr_url = "https://dapi.kakao.com/v2/local/search/address.json"
    res = requests.get(addr_url, headers=headers, params={"query": query}, timeout=5)
    if res.status_code == 200:
        docs = res.json().get("documents", [])
        if docs:
            name = docs[0].get("address_name", query)
            return float(docs[0]["y"]), float(docs[0]["x"]), name, name, True

    # 2) 실패 시 아파트명·건물명 등 키워드 검색 시도
    kw_url = "https://dapi.kakao.com/v2/local/search/keyword.json"
    res = requests.get(kw_url, headers=headers, params={"query": query}, timeout=5)
    if res.status_code == 200:
        docs = res.json().get("documents", [])
        if docs:
            short_name = docs[0].get("place_name", query)
            label = f"{short_name} ({docs[0].get('address_name', '')})"
            return float(docs[0]["y"]), float(docs[0]["x"]), label, short_name, False

    return None


def get_target_mask(df_in: pd.DataFrame, target_name: str, is_addr: bool) -> pd.Series:
    """키워드 검색 시 단일 단지명 기준으로 매칭하여 1단지/2단지 혼입 방지"""
    if df_in.empty:
        return pd.Series(dtype=bool, index=df_in.index)

    norm_target = normalize_name(target_name)
    if not is_addr and len(norm_target) >= 2:
        name_mask = df_in["apt_name"].apply(
            lambda x: (
                len(normalize_name(x)) >= 2
                and (
                    normalize_name(x) in norm_target
                    or norm_target in normalize_name(x)
                )
            )
        )
        if name_mask.any():
            return name_mask

    return df_in["거리(km)"] <= 0.08


@st.cache_data(ttl=86400, show_spinner=False)
def _fetch_kakao_category_cached(code: str, lon: float, lat: float, radius: int, size: int = 15):
    """정상 응답만 24시간 캐싱 (실패 시 예외를 발생시켜 캐싱 방지)"""
    if not KAKAO_REST_KEY:
        raise RuntimeError("KAKAO_REST_KEY missing")
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}
    params = {
        "category_group_code": code,
        "x": f"{lon:.6f}",
        "y": f"{lat:.6f}",
        "radius": int(radius),
        "sort": "distance",
        "size": int(size),
    }
    res = requests.get(
        "https://dapi.kakao.com/v2/local/search/category.json",
        headers=headers,
        params=params,
        timeout=5,
    )
    res.raise_for_status()
    return res.json()


def _parse_nearest_place(data: dict):
    docs = data.get("documents", [])
    if not docs:
        return None
    d = docs[0]
    try:
        dist_m = int(round(float(d.get("distance") or 0)))
    except (ValueError, TypeError):
        dist_m = 0
    return {
        "name": d.get("place_name", "-"),
        "dist_m": dist_m,
        "walk_min": estimate_walk_min(dist_m),
    }


def get_living_infra(lat: float, lon: float) -> dict:
    """카카오 로컬 API로 역세권·학교·학원·마트·편의점·병원·약국 실측 정보 수집"""
    infra = {
        "ok": True,
        "error": None,
        "subway": None,
        "schools_total": 0,
        "schools_sampled": 0,
        "elem_cnt": 0,
        "mid_cnt": 0,
        "high_cnt": 0,
        "nearest_elem": None,
        "academy_cnt": 0,
        "mart_cnt": 0,
        "nearest_mart": None,
        "conv_cnt": 0,
        "hospital_cnt": 0,
        "pharmacy_cnt": 0,
    }

    if not KAKAO_REST_KEY:
        infra["ok"] = False
        infra["error"] = "KAKAO_REST_KEY가 설정되어 있지 않아 입지 정보를 불러오지 못했습니다."
        return infra

    specs = [
        ("SW8", 2000, 5),
        ("SC4", 1000, 15),
        ("AC5", 1000, 1),
        ("MT1", 1500, 5),
        ("CS2", 500, 1),
        ("HP8", 1000, 1),
        ("PM9", 500, 1),
    ]

    results = {}
    errors = 0
    for code, radius, size in specs:
        try:
            results[code] = _fetch_kakao_category_cached(
                code, round(lon, 6), round(lat, 6), radius, size
            )
        except Exception:
            results[code] = None
            errors += 1

    if errors == len(specs):
        infra["ok"] = False
        infra["error"] = "카카오 로컬 API 응답을 받지 못했습니다. (네트워크·키·무료 쿼터 확인 필요)"
        return infra

    if results.get("SW8"):
        infra["subway"] = _parse_nearest_place(results["SW8"])

    if results.get("SC4"):
        sc_data = results["SC4"]
        sc_docs = sc_data.get("documents", [])
        infra["schools_total"] = int(sc_data.get("meta", {}).get("total_count", len(sc_docs)))
        infra["schools_sampled"] = len(sc_docs)
        for doc in sc_docs:
            cat_name = str(doc.get("category_name", ""))
            place_name = str(doc.get("place_name", ""))
            if "초등학교" in cat_name or "초등학교" in place_name:
                infra["elem_cnt"] += 1
                if infra["nearest_elem"] is None:
                    try:
                        dm = int(round(float(doc.get("distance") or 0)))
                    except (ValueError, TypeError):
                        dm = 0
                    infra["nearest_elem"] = {
                        "name": place_name,
                        "dist_m": dm,
                        "walk_min": estimate_walk_min(dm),
                    }
            elif "중학교" in cat_name or "중학교" in place_name:
                infra["mid_cnt"] += 1
            elif "고등학교" in cat_name or "고등학교" in place_name:
                infra["high_cnt"] += 1

    if results.get("AC5"):
        infra["academy_cnt"] = int(results["AC5"].get("meta", {}).get("total_count", 0))

    if results.get("MT1"):
        infra["mart_cnt"] = int(results["MT1"].get("meta", {}).get("total_count", 0))
        infra["nearest_mart"] = _parse_nearest_place(results["MT1"])

    if results.get("CS2"):
        infra["conv_cnt"] = int(results["CS2"].get("meta", {}).get("total_count", 0))

    if results.get("HP8"):
        infra["hospital_cnt"] = int(results["HP8"].get("meta", {}).get("total_count", 0))

    if results.get("PM9"):
        infra["pharmacy_cnt"] = int(results["PM9"].get("meta", {}).get("total_count", 0))

    return infra


def calc_target_insights(target_all_df: pd.DataFrame, nearby_all_df: pd.DataFrame) -> dict:
    """보유 apt_data.db 기준 시세 위치·전세가율·평형별 요약·월별 거래량 계산"""
    out = {
        "total_cnt": len(target_all_df),
        "sale_cnt": 0,
        "jeonse_cnt": 0,
        "wolse_cnt": 0,
        "rep_type": None,
        "rep_area": None,
        "rep_target_avg": None,
        "rep_target_cnt": 0,
        "rep_nearby_avg": None,
        "rep_nearby_cnt": 0,
        "diff_pct": None,
        "jeonse_ratio": None,
        "jeonse_ratio_note": "-",
        "area_summary_df": pd.DataFrame(),
        "monthly_trend_df": pd.DataFrame(),
    }

    if target_all_df.empty:
        return out

    t_sale = target_all_df[target_all_df["trade_type"] == "매매"].dropna(subset=["price_man"])
    t_jeonse = target_all_df[target_all_df["trade_type"] == "전세"].dropna(subset=["price_man"])
    t_wolse = target_all_df[target_all_df["trade_type"] == "월세"]

    out["sale_cnt"] = len(t_sale)
    out["jeonse_cnt"] = len(t_jeonse)
    out["wolse_cnt"] = len(t_wolse)

    # 대표 거래유형 및 면적(가장 거래 많은 면적대 반올림)
    base_df = t_sale if not t_sale.empty else (t_jeonse if not t_jeonse.empty else pd.DataFrame())
    if not base_df.empty:
        rep_type = "매매" if not t_sale.empty else "전세"
        rounded_areas = base_df["area_m2"].dropna().round(0)
        if not rounded_areas.empty:
            rep_area = float(rounded_areas.mode().iloc[0])
            t_rep = base_df[(base_df["area_m2"] - rep_area).abs() <= 5.0]
            if not t_rep.empty:
                target_rep_avg = float(t_rep["price_man"].mean())
                out["rep_type"] = rep_type
                out["rep_area"] = rep_area
                out["rep_target_avg"] = target_rep_avg
                out["rep_target_cnt"] = len(t_rep)

                n_rep = nearby_all_df[
                    (nearby_all_df["trade_type"] == rep_type)
                    & ((nearby_all_df["area_m2"] - rep_area).abs() <= 5.0)
                ].dropna(subset=["price_man"])
                if not n_rep.empty:
                    nearby_rep_avg = float(n_rep["price_man"].mean())
                    out["rep_nearby_avg"] = nearby_rep_avg
                    out["rep_nearby_cnt"] = len(n_rep)
                    if nearby_rep_avg > 0:
                        out["diff_pct"] = ((target_rep_avg - nearby_rep_avg) / nearby_rep_avg) * 100.0

    # 전세가율 계산 (유사 면적 ±5㎡ 우선, 없을 경우 단지 전체 평균)
    if not t_sale.empty and not t_jeonse.empty:
        sale_avg_all = float(t_sale["price_man"].mean())
        jeonse_avg_all = float(t_jeonse["price_man"].mean())
        if out["rep_type"] == "매매" and out["rep_area"] is not None:
            s_same = t_sale[(t_sale["area_m2"] - out["rep_area"]).abs() <= 5.0]
            j_same = t_jeonse[(t_jeonse["area_m2"] - out["rep_area"]).abs() <= 5.0]
            if not s_same.empty and not j_same.empty and float(s_same["price_man"].mean()) > 0:
                s_avg = float(s_same["price_man"].mean())
                j_avg = float(j_same["price_man"].mean())
                out["jeonse_ratio"] = (j_avg / s_avg) * 100.0
                out["jeonse_ratio_note"] = (
                    f"전용 {out['rep_area']:.0f}㎡대 기준 · 매매 {len(s_same)}건 / 전세 {len(j_same)}건"
                )
        if out["jeonse_ratio"] is None and sale_avg_all > 0:
            out["jeonse_ratio"] = (jeonse_avg_all / sale_avg_all) * 100.0
            out["jeonse_ratio_note"] = (
                f"단지 전체 평균 기준 (면적 차이 유의) · 매매 {len(t_sale)}건 / 전세 {len(t_jeonse)}건"
            )

    # 평형별·거래유형별 실거래 요약표
    rows = []
    area_order = {g: i for i, g in enumerate(AREA_GROUPS)}
    type_order = {t: i for i, t in enumerate(TRADE_TYPES)}
    valid_target = target_all_df.dropna(subset=["price_man"]).copy()
    if not valid_target.empty:
        for (a_grp, t_type), g_df in valid_target.groupby(["면적구간", "trade_type"]):
            rows.append(
                {
                    "_a_ord": area_order.get(a_grp, 99),
                    "_t_ord": type_order.get(t_type, 99),
                    "면적 구간": a_grp,
                    "거래 구분": t_type,
                    "건수": len(g_df),
                    "평균가": format_krw_price(g_df["price_man"].mean()),
                    "최저가": format_krw_price(g_df["price_man"].min()),
                    "최고가": format_krw_price(g_df["price_man"].max()),
                    "최근 거래일": str(g_df["deal_date"].max()),
                }
            )
        summary_df = pd.DataFrame(rows).sort_values(by=["_a_ord", "_t_ord"]).drop(
            columns=["_a_ord", "_t_ord"]
        )
        out["area_summary_df"] = summary_df.reset_index(drop=True)

    # 월별 거래 건수 추이
    dt_df = target_all_df.copy()
    dt_df["_dt"] = pd.to_datetime(dt_df["deal_date"], errors="coerce")
    dt_df = dt_df.dropna(subset=["_dt"])
    if not dt_df.empty:
        dt_df["ym"] = dt_df["_dt"].dt.strftime("%Y-%m")
        pivot = pd.crosstab(dt_df["ym"], dt_df["trade_type"])
        ordered_cols = [t for t in TRADE_TYPES if t in pivot.columns]
        out["monthly_trend_df"] = pivot[ordered_cols].sort_index()

    return out


def build_rule_badges(insights: dict, infra: dict):
    """기계적·객관적 수치 기준으로 강점 지표와 유의 포인트를 분리 생성"""
    pos_items = []
    caution_items = []

    if infra.get("ok"):
        sub = infra.get("subway")
        if sub:
            if sub["dist_m"] <= 500:
                pos_items.append(
                    f"역세권 입지 — {sub['name']} 직선 {sub['dist_m']}m (도보 약 {sub['walk_min']}분 추정)"
                )
            elif sub["dist_m"] <= 800:
                pos_items.append(
                    f"준역세권 입지 — {sub['name']} 직선 {sub['dist_m']}m (도보 약 {sub['walk_min']}분 추정)"
                )
            elif sub["dist_m"] > 1000:
                caution_items.append(
                    f"비역세권 — 최단 {sub['name']} 직선 {sub['dist_m']}m (버스 노선·실제 도보 경로 확인 권장)"
                )
        else:
            caution_items.append(
                "반경 2km 내 지하철역 미확인 — 자차·버스 대중교통 접근성 확인 권장"
            )

        elem = infra.get("nearest_elem")
        if elem:
            pos_items.append(
                f"초등 통학권 확인 — 가장 가까운 {elem['name']} 직선 {elem['dist_m']}m (도보 약 {elem['walk_min']}분 추정)"
            )
        else:
            caution_items.append(
                "반경 1km 내 초등학교 미확인 — 배정 학구·통학로 안전 확인 권장"
            )

        if infra.get("academy_cnt", 0) >= 20:
            pos_items.append(
                f"학원가 접근 양호 — 반경 1km 내 학원 {infra['academy_cnt']}곳"
            )

        mart = infra.get("nearest_mart")
        if mart:
            pos_items.append(
                f"대형마트 인접 — {mart['name']} 직선 {mart['dist_m']}m"
            )

        if infra.get("conv_cnt", 0) >= 3:
            pos_items.append(
                f"생활 편의 양호 — 반경 500m 내 편의점 {infra['conv_cnt']}곳"
            )

    if insights["total_cnt"] == 0:
        caution_items.append(
            "최근 수집 기간 내 해당 단지 실거래 미확인 — 주변 단지 거래와 비교 필요"
        )
    else:
        diff_pct = insights.get("diff_pct")
        if diff_pct is not None:
            label = f"전용 {insights['rep_area']:.0f}㎡대 {insights['rep_type']}"
            if diff_pct <= -3.0:
                pos_items.append(
                    f"주변 유사 면적 대비 낮은 가격대 — {label} 평균이 주변 대비 {diff_pct:+.1f}%"
                )
            elif diff_pct >= 10.0:
                caution_items.append(
                    f"주변 유사 면적 대비 높은 가격대 — {label} 평균이 주변 대비 {diff_pct:+.1f}% (고가 매수 유의)"
                )

        j_ratio = insights.get("jeonse_ratio")
        if j_ratio is not None and j_ratio >= 75.0:
            caution_items.append(
                f"전세가율 높음 ({j_ratio:.1f}%) — 하락기 역전세·보증금 반환 리스크 점검 권장"
            )

        if insights["sale_cnt"] >= 5:
            pos_items.append(
                f"매매 거래 회전 양호 — 수집 데이터 내 매매 {insights['sale_cnt']}건 확인"
            )
        elif insights["sale_cnt"] <= 2:
            caution_items.append(
                f"매매 표본 적음 ({insights['sale_cnt']}건) — 평균 가격 변동성이 커 인근 유사 단지와 교차 비교 권장"
            )

    if not pos_items:
        pos_items.append("현재 조건에서 두드러진 수치상 강점 신호는 확인되지 않았습니다.")
    if not caution_items:
        caution_items.append("수치상 뚜렷한 유의 신호는 없으나, 실제 매수 전 현장 임장·등기부 확인이 필요합니다.")

    return pos_items, caution_items


def format_trade_df(df: pd.DataFrame) -> pd.DataFrame:
    """지정한 7개 컬럼 순서와 한글 이름, 면적(평), 숫자형 억/만원 금액 표기로 변환"""
    out = df.sort_values(by="deal_date", ascending=False).reset_index(drop=True).copy()
    out["No."] = out.index + 1
    out["전용면적_표기"] = out["area_m2"].apply(format_area_with_pyeong)
    out["실거래가_표기"] = out["price_man"].apply(format_krw_price)
    out["매물 및 호가 보러가기"] = out["apt_name"].apply(
        lambda x: f"https://new.land.naver.com/search?query={quote(str(x) + ' 아파트')}"
    )
    return out[
        [
            "No.",
            "apt_name",
            "trade_type",
            "전용면적_표기",
            "실거래가_표기",
            "deal_date",
            "매물 및 호가 보러가기",
        ]
    ].rename(
        columns={
            "apt_name": "아파트 이름",
            "trade_type": "거래 구분",
            "전용면적_표기": "전용면적 (평)",
            "실거래가_표기": "실거래가",
            "deal_date": "거래 날짜",
        }
    )


def render_trade_table(
    display_df: pd.DataFrame,
    height: int = 420,
    selectable: bool = False,
    key: str = None,
):
    w_no = calc_col_width(display_df["No."], "No.", px_per_unit=6.2, padding=12, min_w=42, max_w=58)
    w_apt = calc_col_width(display_df["아파트 이름"], "아파트 이름", px_per_unit=6.3, padding=14, min_w=90, max_w=175)
    w_type = calc_col_width(display_df["거래 구분"], "거래 구분", px_per_unit=6.3, padding=12, min_w=64, max_w=82)
    w_area = calc_col_width(display_df["전용면적 (평)"], "전용면적 (평)", px_per_unit=6.8, padding=14, min_w=124, max_w=156)
    w_price = calc_col_width(display_df["실거래가"], "실거래가", px_per_unit=6.4, padding=14, min_w=82, max_w=118)
    w_date = calc_col_width(display_df["거래 날짜"], "거래 날짜", px_per_unit=6.3, padding=12, min_w=84, max_w=100)
    w_link = calc_col_width(["보러가기"], "매물 및 호가 보러가기", px_per_unit=6.2, padding=12, min_w=86, max_w=138)

    kwargs = dict(
        hide_index=True,
        column_config={
            "No.": st.column_config.NumberColumn("No.", width=w_no),
            "아파트 이름": st.column_config.TextColumn("아파트 이름", width=w_apt),
            "거래 구분": st.column_config.TextColumn("거래 구분", width=w_type),
            "전용면적 (평)": st.column_config.TextColumn("전용면적 (평)", width=w_area),
            "실거래가": st.column_config.TextColumn("실거래가", width=w_price),
            "거래 날짜": st.column_config.TextColumn("거래 날짜", width=w_date),
            "매물 및 호가 보러가기": st.column_config.LinkColumn(
                "매물 및 호가 보러가기",
                display_text="보러가기",
                width=w_link,
            ),
        },
        width="stretch",
        height=height,
    )
    if selectable:
        kwargs["on_select"] = "rerun"
        kwargs["selection_mode"] = ["single-row", "single-cell"]
        kwargs["key"] = key
    return st.dataframe(display_df, **kwargs)


st.set_page_config(
    page_title="호가에 속지말자! 실거래가 시세 분석",
    page_icon="💬",
    layout="wide",
    initial_sidebar_state="expanded",
)

# 카카오톡 모티브 밝고 귀여운 라이트 UI + PC·Mac 사이드바 고정 + 신규 판단 카드 스타일
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Jua&family=Noto+Sans+KR:wght@400;500;700&display=swap');

    .stApp {
        background: linear-gradient(180deg, #D9E8F5 0%, #EAF2F9 100%) !important;
        color: #3C1E1E !important;
        font-family: 'Noto Sans KR', sans-serif;
    }
    header[data-testid="stHeader"] {
        background: transparent !important;
    }
    p, label, [data-testid="stCaptionContainer"], [data-testid="stMarkdownContainer"] {
        color: #3C1E1E !important;
        font-family: 'Noto Sans KR', sans-serif;
    }
    h2, h3 {
        font-family: 'Jua', 'Noto Sans KR', sans-serif !important;
        color: #3C1E1E !important;
        letter-spacing: 0.2px;
        font-size: 1.28rem !important;
    }

    section[data-testid="stSidebar"],
    section[data-testid="stSidebar"] > div:first-child {
        background: linear-gradient(180deg, #FEE500 0%, #FFF6BF 26%, #FFFBE0 100%) !important;
        border-right: 2px solid #F2D857 !important;
    }
    section[data-testid="stSidebar"] hr {
        border-color: rgba(60, 30, 30, 0.16) !important;
        margin: 0.9rem 0 !important;
    }
    section[data-testid="stSidebar"] input {
        background-color: #FFFFFF !important;
        color: #3C1E1E !important;
        border: 2px solid #EED65A !important;
        border-radius: 14px !important;
        font-weight: 500 !important;
    }
    section[data-testid="stSidebar"] input:focus {
        border-color: #3C1E1E !important;
        box-shadow: 0 0 0 2px rgba(60, 30, 30, 0.12) !important;
    }
    section[data-testid="stSidebar"] button[kind="primary"],
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"] {
        background-color: #3C1E1E !important;
        color: #FEE500 !important;
        border: none !important;
        border-radius: 14px !important;
        padding: 0.55rem 1.1rem !important;
        width: 100% !important;
        box-shadow: 0 4px 10px rgba(60, 30, 30, 0.2) !important;
        transition: all 0.15s ease;
    }
    section[data-testid="stSidebar"] button[kind="primary"]:hover,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"]:hover {
        background-color: #552B2B !important;
        transform: translateY(-1px);
    }
    section[data-testid="stSidebar"] button[kind="primary"] p,
    section[data-testid="stSidebar"] button[data-testid="stBaseButton-primary"] p {
        color: #FEE500 !important;
        font-weight: 700 !important;
        font-size: 1rem !important;
    }

    .kakao-brand-badge {
        display: inline-block;
        background: #3C1E1E;
        color: #FEE500;
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: 1.12rem;
        padding: 8px 16px;
        border-radius: 18px 18px 18px 4px;
        margin-bottom: 10px;
        box-shadow: 0 3px 8px rgba(60, 30, 30, 0.18);
    }
    .kakao-title-wrap {
        margin: 0.2rem 0 0.7rem 0;
    }
    .kakao-title-bubble {
        display: inline-block;
        background: #FEE500;
        color: #3C1E1E;
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: clamp(1.22rem, 2.2vw, 1.9rem);
        line-height: 1.35;
        padding: 13px 22px;
        border-radius: 24px 24px 24px 6px;
        border: 2px solid #F0D400;
        box-shadow: 0 5px 14px rgba(60, 30, 30, 0.1);
    }
    .kakao-caption-bubble {
        display: inline-block;
        background: #FFFFFF;
        color: #3C1E1E;
        font-size: 0.9rem;
        padding: 7px 15px;
        border-radius: 16px 16px 16px 4px;
        box-shadow: 0 2px 8px rgba(60, 30, 30, 0.07);
        margin-bottom: 0.85rem;
    }

    div[data-testid="stMetric"] {
        background: #FFFFFF !important;
        border: 2px solid #FFF099 !important;
        border-radius: 18px !important;
        padding: 12px 15px !important;
        box-shadow: 0 4px 12px rgba(60, 30, 30, 0.07) !important;
        margin-bottom: 0.5rem !important;
    }
    div[data-testid="stMetricLabel"] p {
        color: #6B5353 !important;
        font-weight: 500 !important;
        font-size: 0.84rem !important;
    }
    div[data-testid="stMetricValue"] {
        color: #3C1E1E !important;
        font-family: 'Jua', 'Noto Sans KR', sans-serif !important;
        font-size: clamp(1.15rem, 1.65vw, 1.6rem) !important;
    }

    div[data-testid="stDataFrame"] {
        background: #FFFFFF !important;
        border-radius: 16px !important;
        border: 2px solid #FFFFFF !important;
        box-shadow: 0 4px 14px rgba(60, 30, 30, 0.08) !important;
        overflow: hidden !important;
    }
    iframe[title="streamlit_folium.st_folium"] {
        border-radius: 18px !important;
        border: 3px solid #FFFFFF !important;
        box-shadow: 0 6px 18px rgba(60, 30, 30, 0.12) !important;
    }
    div[data-testid="stAlert"] {
        background: #FFFFFF !important;
        color: #3C1E1E !important;
        border: 2px solid #FEE500 !important;
        border-radius: 14px !important;
        box-shadow: 0 2px 8px rgba(60, 30, 30, 0.06) !important;
    }

    /* 신규: 생활 입지 실측 카드 그리드 */
    .kakao-infra-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
        gap: 10px;
        margin: 8px 0 12px 0;
    }
    .kakao-infra-card {
        background: #FFFFFF;
        border: 2px solid #FFF099;
        border-radius: 16px;
        padding: 12px 14px;
        box-shadow: 0 3px 10px rgba(60, 30, 30, 0.06);
    }
    .kakao-infra-label {
        font-size: 0.8rem;
        color: #7A5E5E;
        font-weight: 700;
        margin-bottom: 4px;
    }
    .kakao-infra-val {
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: 1.08rem;
        color: #3C1E1E;
        line-height: 1.3;
    }
    .kakao-infra-sub {
        font-size: 0.78rem;
        color: #6B5353;
        margin-top: 3px;
        line-height: 1.35;
    }

    /* 신규: 강점·유의 2단 말풍선 */
    .kakao-pos-bubble {
        background: #FFF6BF;
        border: 2px solid #FEE500;
        border-radius: 20px 20px 20px 6px;
        padding: 14px 18px;
        box-shadow: 0 4px 12px rgba(60, 30, 30, 0.07);
        height: 100%;
    }
    .kakao-caution-bubble {
        background: #F4F6F9;
        border: 2px solid #CBD5E1;
        border-radius: 20px 20px 6px 20px;
        padding: 14px 18px;
        box-shadow: 0 4px 12px rgba(60, 30, 30, 0.05);
        height: 100%;
    }
    .kakao-bubble-title {
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: 1.05rem;
        color: #3C1E1E;
        margin-bottom: 8px;
    }
    .kakao-pos-bubble ul,
    .kakao-caution-bubble ul {
        margin: 0;
        padding-left: 18px;
    }
    .kakao-pos-bubble li,
    .kakao-caution-bubble li {
        font-size: 0.9rem;
        color: #3C1E1E;
        margin-bottom: 6px;
        line-height: 1.45;
    }

    /* 신규: 원클릭 외부 링크 버튼 줄 */
    .kakao-link-row {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin: 8px 0 12px 0;
    }
    .kakao-link-pill {
        display: inline-block;
        background: #FFFFFF;
        color: #3C1E1E !important;
        text-decoration: none !important;
        font-size: 0.88rem;
        font-weight: 700;
        padding: 8px 14px;
        border-radius: 999px;
        border: 2px solid #3C1E1E;
        box-shadow: 0 2px 6px rgba(60, 30, 30, 0.08);
        transition: all 0.14s ease;
    }
    .kakao-link-pill:hover {
        background: #FEE500;
        transform: translateY(-1px);
    }

    .kakao-disclaimer {
        background: rgba(255, 255, 255, 0.72);
        border: 1px dashed rgba(60, 30, 30, 0.25);
        border-radius: 12px;
        padding: 10px 14px;
        font-size: 0.78rem;
        color: #5C4444;
        line-height: 1.5;
        margin-top: 8px;
    }

    /* PC·Mac에서 사이드바 고정 */
    @media (min-width: 769px) {
        section[data-testid="stSidebar"] {
            min-width: 228px !important;
            max-width: 242px !important;
            width: 236px !important;
            transform: none !important;
            position: relative !important;
            display: block !important;
            visibility: visible !important;
        }
        section[data-testid="stSidebar"][aria-expanded="false"] {
            margin-left: 0 !important;
            transform: none !important;
            visibility: visible !important;
        }
        [data-testid="stSidebarCollapseButton"],
        [data-testid="stExpandSidebarButton"],
        [data-testid="collapsedControl"],
        [data-testid="stSidebarHeader"] button {
            display: none !important;
        }
    }
    .block-container {
        padding-top: 1.5rem !important;
        padding-left: 1.1rem !important;
        padding-right: 1.1rem !important;
        max-width: 100% !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

if "searched" not in st.session_state:
    st.session_state.searched = False

for t_name in TRADE_TYPES:
    st.session_state.setdefault(f"filter_type_{t_name}", True)
for a_label in AREA_GROUPS:
    st.session_state.setdefault(f"filter_area_{a_label}", True)

with st.sidebar:
    st.markdown('<div class="kakao-brand-badge">💛 실거래 톡톡</div>', unsafe_allow_html=True)
    address = st.text_input(
        "기준 주소 또는 아파트명 입력",
        placeholder="예: 더샵인천스카이타워1단지, 도화동 1011",
    )
    radius_km = st.slider("검색 반경 (km)", 1.0, 5.0, 2.0, 0.5)
    if st.button("🔍 시세 조회", type="primary"):
        st.session_state.searched = True

    st.divider()
    st.markdown("**📌 거래 구분**")
    t_cols = st.columns(len(TRADE_TYPES))
    for idx, t_name in enumerate(TRADE_TYPES):
        t_cols[idx].checkbox(t_name, key=f"filter_type_{t_name}")

    st.markdown("**📐 전용 면적**")
    for a_label in AREA_GROUPS:
        st.checkbox(a_label, key=f"filter_area_{a_label}")

st.markdown(
    '<div class="kakao-title-wrap"><div class="kakao-title-bubble">'
    '💬 호가에 속지말자! 실거래가만 알면 시세가 보인다!'
    '</div></div>',
    unsafe_allow_html=True,
)

if st.session_state.searched and address:
    coord = geocode_address(address)
    if not coord:
        st.error("주소를 찾지 못했습니다. 아파트명, 도로명 또는 지번 주소를 다시 확인해 주세요.")
        st.stop()

    center_lat, center_lon, matched_label, target_name, is_addr = coord
    safe_label = html.escape(matched_label)
    st.markdown(
        f'<div class="kakao-caption-bubble">📍 검색 기준 위치: <b>{safe_label}</b></div>',
        unsafe_allow_html=True,
    )

    if not os.path.exists(DB_PATH):
        st.warning("apt_data.db 파일이 없습니다. 먼저 collect_data.py를 실행해 주세요.")
        st.stop()

    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM trades", conn)
    conn.close()

    for num_col in ["price_man", "area_m2", "lat", "lon"]:
        if num_col in df.columns:
            df[num_col] = pd.to_numeric(df[num_col], errors="coerce")
    df = df.dropna(subset=["lat", "lon", "area_m2"]).copy()

    df["거리(km)"] = df.apply(
        lambda row: round(haversine_km(center_lat, center_lon, row["lat"], row["lon"]), 2),
        axis=1,
    )
    df["면적구간"] = df["area_m2"].apply(classify_area)
    base_filtered = df[df["거리(km)"] <= radius_km].copy()

    # 단일 단지 매칭 결과를 반경 전체 DB 기준으로 먼저 확정 (1단지/2단지 혼입 방지)
    base_filtered["is_target"] = get_target_mask(base_filtered, target_name, is_addr)
    target_all_df = base_filtered[base_filtered["is_target"]].copy()
    nearby_all_df = base_filtered[~base_filtered["is_target"]].copy()

    active_types = [t for t in TRADE_TYPES if st.session_state[f"filter_type_{t}"]]
    active_areas = [a for a in AREA_GROUPS if st.session_state[f"filter_area_{a}"]]

    filtered = base_filtered.copy()
    if active_types:
        filtered = filtered[filtered["trade_type"].isin(active_types)]
    else:
        filtered = filtered.iloc[0:0]

    if active_areas:
        filtered = filtered[filtered["면적구간"].isin(active_areas)]
    else:
        filtered = filtered.iloc[0:0]

    target_df = filtered[filtered["is_target"]].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)
    nearby_df = filtered[~filtered["is_target"]].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)

    # [상단 전체 폭] 위성지도 (모바일 스크롤 방해 완화 + 레이어 컨트롤 접힘)
    st.subheader(f"🗺️ 반경 {radius_km:g}km 지도 (총 {len(filtered)}건)")

    zoom_level = 14 if radius_km <= 2.5 else 13
    m = folium.Map(
        location=[center_lat, center_lon],
        zoom_start=zoom_level,
        tiles=None,
        scrollWheelZoom=False,
    )
    folium.TileLayer(
        tiles="https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
        attr="Google Satellite Hybrid",
        name="위성지도",
        overlay=False,
        control=True,
        show=True,
    ).add_to(m)
    folium.TileLayer(
        tiles="OpenStreetMap",
        name="일반지도",
        overlay=False,
        control=True,
        show=False,
    ).add_to(m)

    # 반경 원: 굵기 2배(weight=4) + 파란색(#0066FF)
    folium.Circle(
        location=[center_lat, center_lon],
        radius=radius_km * 1000,
        color="#0066FF",
        weight=4,
        fill=True,
        fill_color="#0066FF",
        fill_opacity=0.06,
    ).add_to(m)

    # 주변 아파트 마커: 보라색(#9333EA)
    for _, row in nearby_df.head(200).iterrows():
        price_str = format_krw_price(row["price_man"])
        area_str = format_area_with_pyeong(row["area_m2"])
        popup = f"{row['apt_name']} | {row['trade_type']} | {price_str} | {area_str} | {row['거리(km)']}km"
        folium.CircleMarker(
            [row["lat"], row["lon"]],
            radius=5,
            popup=popup,
            color="#FFFFFF",
            weight=1,
            fill=True,
            fill_color="#9333EA",
            fill_opacity=0.9,
        ).add_to(m)

    folium.Circle(
        location=[center_lat, center_lon],
        radius=120,
        color="#FF3B30",
        weight=2,
        fill=True,
        fill_color="#FF3B30",
        fill_opacity=0.25,
    ).add_to(m)
    folium.Marker(
        [center_lat, center_lon],
        tooltip=f"[검색 대상] {matched_label}",
        icon=folium.Icon(color="red", icon="star", prefix="fa"),
    ).add_to(m)
    safe_target = html.escape(str(target_name))
    folium.Marker(
        [center_lat, center_lon],
        icon=folium.DivIcon(
            icon_size=(220, 30),
            icon_anchor=(-18, 22),
            html=(
                '<div style="background:#FEE500;color:#3C1E1E;font-size:12px;'
                'font-weight:700;padding:4px 10px;border-radius:12px 12px 12px 3px;'
                'border:2px solid #3C1E1E;white-space:nowrap;'
                'box-shadow:0 3px 8px rgba(0,0,0,0.3);display:inline-block;">'
                f'★ {safe_target}</div>'
            ),
        ),
    ).add_to(m)

    folium.LayerControl(position="topright", collapsed=True).add_to(m)
    st_folium(m, use_container_width=True, height=420, returned_objects=[])

    # [중단 2단] 왼쪽: 검색 아파트 / 오른쪽: 주변 단지
    col1, col2 = st.columns(2)
    selected_apt_name = None

    with col1:
        st.subheader(f"⭐ 검색 아파트 실거래 정보 ({len(target_df)}건)")
        if not target_df.empty:
            target_avg = int(target_df["price_man"].mean())
            st.metric(f"{target_name} 평균 거래금액", format_krw_price(target_avg))
            st.caption("최신 거래 날짜순으로 정렬된 실거래 내역이에요.")
            render_trade_table(format_trade_df(target_df), height=420)
        else:
            st.metric(f"{target_name} 평균 거래금액", "-")
            st.caption("선택한 필터 조건에 해당하는 실거래 내역이 없어요.")
            st.info("조건에 맞는 실거래 내역이 없습니다.")

    with col2:
        st.subheader(f"🏘️ 주변 단지 실거래 내역 ({len(nearby_df)}건)")
        if not nearby_df.empty:
            nearby_avg = int(nearby_df["price_man"].mean())
            st.metric("주변 단지 평균 거래금액 (선택 조건 기준)", format_krw_price(nearby_avg))
            st.caption("체크박스나 아파트 이름을 누르면 아래에 세부 내역이 떠요.")
            nearby_display = format_trade_df(nearby_df)
            event = render_trade_table(
                nearby_display,
                height=420,
                selectable=True,
                key="nearby_select_table",
            )
            if event and event.selection:
                sel_idx = None
                if event.selection.rows:
                    sel_idx = event.selection.rows[0]
                elif event.selection.cells:
                    cell = event.selection.cells[0]
                    if isinstance(cell, (list, tuple)) and len(cell) >= 1:
                        sel_idx = cell[0]
                    elif isinstance(cell, dict) and "row" in cell:
                        sel_idx = cell["row"]
                if sel_idx is not None and sel_idx < len(nearby_display):
                    selected_apt_name = nearby_display.iloc[sel_idx]["아파트 이름"]
        else:
            st.metric("주변 단지 평균 거래금액 (선택 조건 기준)", "-")
            st.caption("선택한 필터 조건에 해당하는 실거래 내역이 없어요.")
            st.info("조건에 맞는 주변 단지 거래 데이터가 없습니다.")

    # [선택 단지 상세] 주변 단지 표에서 체크박스 또는 아파트 이름 클릭 시 표시
    if selected_apt_name:
        st.divider()
        sel_df = nearby_df[nearby_df["apt_name"] == selected_apt_name].copy()
        st.subheader(f"🔎 선택 단지 세부 실거래 정보: {selected_apt_name} ({len(sel_df)}건)")
        if not sel_df.empty:
            sel_avg = int(sel_df["price_man"].mean())
            st.metric(f"{selected_apt_name} 평균 거래금액", format_krw_price(sel_avg))
            render_trade_table(format_trade_df(sel_df), height=320)

    # ==========================================================
    # [신규 1단계 분석 섹션] 검색 아파트 매수·시세 판단 보조 보드
    # ==========================================================
    st.divider()
    search_keyword = clean_search_keyword(target_name)
    insights = calc_target_insights(target_all_df, nearby_all_df)
    infra = get_living_infra(center_lat, center_lon)

    # ① 시세·수급 핵심 판단 지표 (apt_data.db 반경 전체 기준)
    st.subheader(f"📊 {search_keyword} 시세·수급 핵심 지표 (체크 필터 무관 · 전체 DB 기준)")
    m1, m2, m3, m4 = st.columns(4)

    with m1:
        if insights["rep_target_avg"] is not None:
            st.metric(
                f"대표 {insights['rep_type']} 평균 (전용 {insights['rep_area']:.0f}㎡대)",
                format_krw_price(insights["rep_target_avg"]),
            )
            st.caption(f"표본 {insights['rep_target_cnt']}건 기준")
        else:
            st.metric("대표 거래 평균", "-")
            st.caption("수집된 매매·전세 거래 없음")

    with m2:
        if insights["diff_pct"] is not None:
            st.metric(
                "주변 유사 면적(±5㎡) 대비",
                f"{insights['diff_pct']:+.1f}%",
            )
            st.caption(
                f"주변 {format_krw_price(insights['rep_nearby_avg'])} ({insights['rep_nearby_cnt']}건) 기준"
            )
        else:
            st.metric("주변 유사 면적(±5㎡) 대비", "-")
            st.caption("비교 가능한 주변 표본 없음")

    with m3:
        if insights["jeonse_ratio"] is not None:
            st.metric("전세가율 (전세÷매매)", f"{insights['jeonse_ratio']:.1f}%")
            st.caption(insights["jeonse_ratio_note"])
        else:
            st.metric("전세가율 (전세÷매매)", "-")
            st.caption("매매 또는 전세 거래 부족")

    with m4:
        st.metric("전체 수집 거래량", f"{insights['total_cnt']}건")
        st.caption(
            f"매매 {insights['sale_cnt']} · 전세 {insights['jeonse_cnt']} · 월세 {insights['wolse_cnt']}"
        )

    if not insights["area_summary_df"].empty or not insights["monthly_trend_df"].empty:
        sc1, sc2 = st.columns([1.3, 1])
        with sc1:
            st.markdown("**📋 평형별·거래유형별 실거래 요약**")
            if not insights["area_summary_df"].empty:
                st.dataframe(
                    insights["area_summary_df"],
                    hide_index=True,
                    width="stretch",
                    height=240,
                )
            else:
                st.info("요약할 거래 데이터가 없습니다.")
        with sc2:
            st.markdown("**📈 월별 거래 건수 추이**")
            trend_df = insights["monthly_trend_df"]
            if not trend_df.empty:
                c_map = {"매매": "#3C1E1E", "전세": "#EAB308", "월세": "#9333EA"}
                bar_colors = [c_map[c] for c in trend_df.columns]
                st.bar_chart(trend_df, color=bar_colors, height=240)
            else:
                st.info("월별 추이를 그릴 거래 날짜 데이터가 없습니다.")

    # ② 역세권·생활 입지 실측 (카카오 로컬 API, 24시간 캐싱)
    st.subheader("📍 역세권·생활 입지 실측 (카카오 로컬 API · 24시간 캐시)")
    if infra["ok"]:
        sub = infra["subway"]
        if sub:
            sub_val = sub["name"]
            sub_sub = f"직선 {sub['dist_m']}m · 도보 약 {sub['walk_min']}분(추정)"
        else:
            sub_val = "반경 2km 내 없음"
            sub_sub = "버스·자차 접근성 확인 필요"

        elem = infra["nearest_elem"]
        if elem:
            sc_val = f"초 {infra['elem_cnt']} · 중 {infra['mid_cnt']} · 고 {infra['high_cnt']}"
            sc_sub = f"최단 {elem['name']} 직선 {elem['dist_m']}m"
        else:
            sc_val = f"반경 1km 총 {infra['schools_total']}곳"
            sc_sub = "가까운 15곳 내 초등학교 미확인"
        if infra["schools_total"] > infra["schools_sampled"]:
            sc_sub += f" (전체 {infra['schools_total']}곳 중 {infra['schools_sampled']}곳 분류)"

        mart = infra["nearest_mart"]
        if mart:
            mart_val = f"{infra['mart_cnt']}곳"
            mart_sub = f"최단 {mart['name']} 직선 {mart['dist_m']}m"
        else:
            mart_val = "0곳 (반경 1.5km)"
            mart_sub = "대형마트 거리 별도 확인"

        infra_cards = [
            ("🚇 최단 지하철역 (2km)", sub_val, sub_sub),
            ("🏫 학교 현황 (1km)", sc_val, sc_sub),
            ("📚 학원가 (1km)", f"{infra['academy_cnt']}곳", "카카오 등록 학원 수"),
            ("🛒 대형마트 (1.5km)", mart_val, mart_sub),
            ("🏪 편의점 (500m)", f"{infra['conv_cnt']}곳", "도보 생활권 편의점"),
            ("🏥 병원(1km) · 약국(500m)", f"{infra['hospital_cnt']}곳 / {infra['pharmacy_cnt']}곳", "병·의원 및 약국 수"),
        ]
        cards_html = "".join(
            f'<div class="kakao-infra-card">'
            f'<div class="kakao-infra-label">{html.escape(lbl)}</div>'
            f'<div class="kakao-infra-val">{html.escape(val)}</div>'
            f'<div class="kakao-infra-sub">{html.escape(sub_txt)}</div>'
            f'</div>'
            for lbl, val, sub_txt in infra_cards
        )
        st.markdown(f'<div class="kakao-infra-grid">{cards_html}</div>', unsafe_allow_html=True)
        st.caption("※ 직선거리 기준이며, 실제 도보 시간·신호 대기·경사에 따라 차이가 있을 수 있습니다.")
    else:
        st.info(infra["error"])

    # ③ 객관 수치 기반 강점·유의 2단 말풍선
    st.subheader("💬 시세·입지 객관 체크 포인트")
    pos_items, caution_items = build_rule_badges(insights, infra)
    b1, b2 = st.columns(2)
    with b1:
        pos_lis = "".join(f"<li>{html.escape(item)}</li>" for item in pos_items)
        st.markdown(
            f'<div class="kakao-pos-bubble">'
            f'<div class="kakao-bubble-title">💛 강점·긍정 지표 (객관 수치 기준)</div>'
            f'<ul>{pos_lis}</ul></div>',
            unsafe_allow_html=True,
        )
    with b2:
        cau_lis = "".join(f"<li>{html.escape(item)}</li>" for item in caution_items)
        st.markdown(
            f'<div class="kakao-caution-bubble">'
            f'<div class="kakao-bubble-title"> gray-dot ⚠️ 유의·체크 포인트</div>'.replace("gray-dot ", "")
            + f'<ul>{cau_lis}</ul></div>',
            unsafe_allow_html=True,
        )

    st.caption(
        "※ 준공연도·세대수·주차대수·용적률/건폐율·인근 청약 공고는 공공데이터포털 3종(공동주택 기본·건축물대장·청약홈) 활용 승인 후 2단계로 추가 연동할 수 있습니다."
    )

    # ④ 최신 호재·민원·학군 원클릭 외부 확인 버튼
    st.subheader("🔎 최신 호재·민원·학군 원클릭 직접 확인")
    link_items = [
        (
            "🚆 교통·개발 뉴스",
            f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 교통 개발')}",
        ),
        (
            "🏗️ 재개발·정비 뉴스",
            f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 재개발 재건축')}",
        ),
        (
            "⚠️ 민원·하자·소음 뉴스",
            f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 민원 하자 소음')}",
        ),
        (
            "🏢 네이버 부동산",
            f"https://new.land.naver.com/search?query={quote(search_keyword)}",
        ),
        ("🏫 학교알리미", "https://www.schoolinfo.go.kr/"),
        (
            "🌐 구글 최신 검색",
            f"https://www.google.com/search?q={quote(search_keyword + ' 입지 호재')}",
        ),
    ]
    pills_html = "".join(
        f'<a class="kakao-link-pill" href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{html.escape(label)}</a>'
        for label, url in link_items
    )
    st.markdown(f'<div class="kakao-link-row">{pills_html}</div>', unsafe_allow_html=True)

    st.markdown(
        '<div class="kakao-disclaimer">'
        '※ 본 정보는 국토교통부 실거래가 공개자료 및 카카오 로컬 API 등 공개 데이터를 바탕으로 자동 계산한 참고용 자료입니다. '
        '특정 단지에 대한 매수·투자 권유나 단정적 평가가 아니며, 실제 계약·투자 판단 전에는 등기부등본, 건축물대장, 현장 임장 및 최신 뉴스 원문을 직접 확인하시기 바랍니다.'
        '</div>',
        unsafe_allow_html=True,
    )
else:
    st.info("👈 왼쪽 검색창에 아파트명이나 주소를 입력하고 '시세 조회'를 눌러주세요!")
