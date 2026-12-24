import html
import json
import math
import os
import re
import sqlite3
from urllib.parse import quote

import folium
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components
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
TRADE_CODE_MAP = {"매매": "A1", "전세": "B1", "월세": "B2"}
AREA_GROUPS = [
    "59㎡ 미만",
    "59~73㎡",
    "74~83㎡",
    "84~99㎡",
    "100㎡ 이상",
]

SALE_STEPS = [
    0, 5000, 10000, 15000, 20000, 25000, 30000, 35000, 40000, 45000,
    50000, 55000, 60000, 70000, 80000, 90000, 100000, 120000, 150000,
    200000, 300000, -1,
]
DEPOSIT_STEPS = [
    0, 1000, 2000, 3000, 5000, 7000, 10000, 15000, 20000, 25000,
    30000, 35000, 40000, 50000, 60000, 70000, 80000, 100000, 120000,
    150000, 200000, -1,
]

RENTAL_KEYWORDS = (
    "임대", "행복주택", "국민임대", "영구임대", "공공임대",
    "뉴스테이", "장기전세", "lh", "주택공사", "도시공사", "sh공사",
)

INFRA_COLORS = {
    "subway": "#1D4ED8",
    "school": "#15803D",
    "elem": "#16A34A",
    "mid": "#0D9488",
    "high": "#047857",
    "school_etc": "#4B5563",
    "mart": "#DC2626",
    "academy": "#EA580C",
    "conv": "#0284C7",
    "hospital": "#DB2777",
    "pharmacy": "#7C3AED",
}

SCHOOL_EXCLUDE_WORDS = (
    "유치원", "어린이집", "행정실", "체육관", "강당", "급식실",
    "별관", "정문", "후문", "주차장", "기숙사", "운동장", "도서관",
    "동창회", "통학버스", "매점", "수영장", "보건실", "교육청",
    "방과후", "대학교", "전문대학", "대학원", "방송통신대",
)


def make_naver_search_url(apt_name: str) -> str:
    """네이버 부동산 단지/매물 검색 직행 링크"""
    q = str(apt_name or "").strip()
    return f"https://m.land.naver.com/search/result/{quote(q)}"


def make_naver_map_url(lat, lon, trade_type=None, apt_name: str = "") -> str:
    """위·경도 좌표 기반 네이버 부동산 지도 직행 링크 (거래 유형 자동 필터)"""
    try:
        if pd.isna(lat) or pd.isna(lon):
            return make_naver_search_url(apt_name)
        lat_f = float(lat)
        lon_f = float(lon)
    except (ValueError, TypeError):
        return make_naver_search_url(apt_name)
    b_code = TRADE_CODE_MAP.get(str(trade_type or "").strip(), "A1:B1:B2")
    return f"https://new.land.naver.com/complexes?ms={lat_f:.6f},{lon_f:.6f},17&a=APT&b={b_code}&e=RETAIL"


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
    s = re.sub(r"\s+", "", str(name or ""))
    s = s.replace("아파트", "")
    return s.lower()


def clean_search_keyword(name: str) -> str:
    s = re.sub(r"\s*아파트$", "", str(name or "").strip()).strip()
    return s or str(name or "").strip()


def shorten_map_label(name: str, max_len: int = 14) -> str:
    s = str(name or "").strip()
    s = s.replace("초등학교", "초").replace("중학교", "중").replace("고등학교", "고")
    if len(s) > max_len:
        return s[: max_len - 1] + "…"
    return s


def classify_area(area_m2: float) -> str:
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
    try:
        val = float(area_m2)
    except (ValueError, TypeError):
        return "-"
    pyeong = val / 3.305785
    return f"{val:.2f}㎡ ({pyeong:.1f}평)"


def format_krw_price(price_man) -> str:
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


def format_price_step(val: int) -> str:
    if val == 0:
        return "최소"
    if val == -1:
        return "최대"
    if val < 10000:
        return f"{val // 1000}천만"
    if val % 10000 == 0:
        return f"{val // 10000}억"
    return f"{val / 10000:.1f}억"


def normalize_range(rng, steps: list) -> tuple:
    default_rng = (steps[0], steps[-1])
    if isinstance(rng, (tuple, list)) and len(rng) == 2:
        lo, hi = rng
        if lo in steps and hi in steps:
            if steps.index(lo) > steps.index(hi):
                lo, hi = hi, lo
            return (lo, hi)
    return default_rng


def format_range_label(title: str, rng, steps: list) -> str:
    lo, hi = normalize_range(rng, steps)
    if lo == steps[0] and hi == steps[-1]:
        return f"{title} 전체"
    if lo == hi:
        return f"{title} {format_price_step(lo)}"
    if lo == steps[0]:
        return f"{title} ~ {format_price_step(hi)}"
    if hi == steps[-1]:
        return f"{title} {format_price_step(lo)} ~"
    return f"{title} {format_price_step(lo)} ~ {format_price_step(hi)}"


def apply_price_filter(df_in: pd.DataFrame, sale_range, dep_range) -> pd.DataFrame:
    if df_in.empty:
        return df_in
    s_min, s_max = normalize_range(sale_range, SALE_STEPS)
    d_min, d_max = normalize_range(dep_range, DEPOSIT_STEPS)
    is_sale = df_in["trade_type"] == "매매"
    sale_ok = is_sale & (df_in["price_man"] >= s_min)
    if s_max != -1:
        sale_ok = sale_ok & (df_in["price_man"] <= s_max)
    dep_ok = (~is_sale) & (df_in["price_man"] >= d_min)
    if d_max != -1:
        dep_ok = dep_ok & (df_in["price_man"] <= d_max)
    return df_in[sale_ok | dep_ok].copy()


def estimate_walk_min(dist_m: int) -> int:
    return max(1, int(round((dist_m * 1.25) / 67.0)))


def visual_len(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in str(text))


def calc_col_width(
    values,
    header: str,
    px_per_unit: float = 6.1,
    padding: int = 11,
    min_w: int = 40,
    max_w: int = 170,
) -> int:
    max_units = visual_len(header)
    for v in values:
        u = visual_len(v)
        if u > max_units:
            max_units = u
    return int(min(max(max_units * px_per_unit + padding, min_w), max_w))


@st.cache_data(ttl=300, show_spinner=False)
def get_db_overview_v2():
    if not os.path.exists(DB_PATH):
        return None
    try:
        conn = sqlite3.connect(DB_PATH)
        raw = pd.read_sql_query(
            "SELECT apt_name, trade_type, price_man, deal_date, lat, lon FROM trades",
            conn,
        )
        conn.close()
        if raw.empty:
            return None

        raw["apt_name"] = raw["apt_name"].fillna("").astype(str).str.strip()
        raw["trade_type"] = raw["trade_type"].fillna("").astype(str).str.strip()
        raw["price_man"] = pd.to_numeric(raw["price_man"], errors="coerce")
        raw["lat"] = pd.to_numeric(raw["lat"], errors="coerce")
        raw["lon"] = pd.to_numeric(raw["lon"], errors="coerce")

        valid_dates = raw["deal_date"].dropna().astype(str)
        valid_dates = valid_dates[valid_dates.str.strip() != ""]
        min_dt = str(valid_dates.min()) if not valid_dates.empty else "-"
        max_dt = str(valid_dates.max()) if not valid_dates.empty else "-"

        named = raw[raw["apt_name"] != ""]
        total_cnt = len(raw)
        apt_cnt = int(named["apt_name"].nunique())

        cand = named[
            (named["price_man"] > 0) & named["lat"].notna() & named["lon"].notna()
        ].copy()

        top_apts = []
        if not cand.empty:
            grp = cand.groupby("apt_name", as_index=False).agg(
                total_cnt=("price_man", "count"),
                sale_cnt=("trade_type", lambda s: int((s == "매매").sum())),
                jeonse_cnt=("trade_type", lambda s: int((s == "전세").sum())),
                wolse_cnt=("trade_type", lambda s: int((s == "월세").sum())),
            )
            ranked = []
            for _, r in grp.iterrows():
                nm = str(r["apt_name"])
                nm_low = nm.lower()
                s = int(r["sale_cnt"])
                j = int(r["jeonse_cnt"])
                w = int(r["wolse_cnt"])
                tot = int(r["total_cnt"])
                is_rental = any(k in nm_low for k in RENTAL_KEYWORDS)
                has_all_3 = s >= 1 and j >= 1 and w >= 1
                rich_all_3 = s >= 3 and j >= 3 and w >= 3

                if not is_rental and rich_all_3:
                    tier = 0
                elif not is_rental and has_all_3:
                    tier = 1
                elif rich_all_3:
                    tier = 2
                elif has_all_3:
                    tier = 3
                elif not is_rental and s >= 1 and j >= 1:
                    tier = 4
                elif s >= 1 and j >= 1:
                    tier = 5
                else:
                    tier = 6

                if has_all_3:
                    balance_score = (s * j * w) ** (1.0 / 3.0)
                    min_type_cnt = min(s, j, w)
                else:
                    balance_score = float(min(s, j))
                    min_type_cnt = min(s, j)

                ranked.append(
                    (
                        tier,
                        -round(balance_score, 4),
                        -min_type_cnt,
                        -tot,
                        {
                            "name": nm,
                            "total": tot,
                            "sale": s,
                            "jeonse": j,
                            "wolse": w,
                            "has_all_3": has_all_3,
                        },
                    )
                )
            ranked.sort(key=lambda x: x[:4])
            top_apts = [x[4] for x in ranked[:3]]

        all_have_3 = bool(top_apts) and all(x["has_all_3"] for x in top_apts)
        return {
            "total_cnt": total_cnt,
            "apt_cnt": apt_cnt,
            "min_dt": min_dt,
            "max_dt": max_dt,
            "top_apts": top_apts,
            "all_have_3": all_have_3,
        }
    except Exception:
        return None


def _apply_quick_search(apt_name: str):
    st.session_state["search_address_input"] = apt_name
    st.session_state["searched"] = True


def _reset_all_filters():
    st.session_state["filter_reset_ver"] = st.session_state.get("filter_reset_ver", 0) + 1


def geocode_address(query: str):
    if not KAKAO_REST_KEY:
        return None
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}

    addr_url = "https://dapi.kakao.com/v2/local/search/address.json"
    res = requests.get(addr_url, headers=headers, params={"query": query}, timeout=5)
    if res.status_code == 200:
        docs = res.json().get("documents", [])
        if docs:
            name = docs[0].get("address_name", query)
            return float(docs[0]["y"]), float(docs[0]["x"]), name, name, True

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
def _fetch_kakao_category_all_cached(code: str, lon: float, lat: float, radius: int, max_pages: int = 3):
    if not KAKAO_REST_KEY:
        raise RuntimeError("KAKAO_REST_KEY missing")
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}
    all_docs = []
    seen_ids = set()
    total_count = 0
    for page in range(1, max_pages + 1):
        params = {
            "category_group_code": code,
            "x": f"{lon:.6f}",
            "y": f"{lat:.6f}",
            "radius": int(radius),
            "sort": "distance",
            "size": 15,
            "page": page,
        }
        res = requests.get(
            "https://dapi.kakao.com/v2/local/search/category.json",
            headers=headers,
            params=params,
            timeout=5,
        )
        res.raise_for_status()
        data = res.json()
        meta = data.get("meta", {})
        if page == 1:
            total_count = int(meta.get("total_count", 0))
        docs = data.get("documents", [])
        for d in docs:
            did = d.get("id") or f"{d.get('place_name')}_{d.get('x')}_{d.get('y')}"
            if did not in seen_ids:
                seen_ids.add(did)
                all_docs.append(d)
        if meta.get("is_end", True) or not docs:
            break
    return {"meta": {"total_count": max(total_count, len(all_docs))}, "documents": all_docs}


@st.cache_data(ttl=86400, show_spinner=False)
def _fetch_kakao_keyword_all_cached(query: str, code: str, lon: float, lat: float, radius: int, max_pages: int = 3):
    if not KAKAO_REST_KEY:
        raise RuntimeError("KAKAO_REST_KEY missing")
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}
    all_docs = []
    seen_ids = set()
    total_count = 0
    for page in range(1, max_pages + 1):
        params = {
            "query": query,
            "category_group_code": code,
            "x": f"{lon:.6f}",
            "y": f"{lat:.6f}",
            "radius": int(radius),
            "sort": "distance",
            "size": 15,
            "page": page,
        }
        res = requests.get(
            "https://dapi.kakao.com/v2/local/search/keyword.json",
            headers=headers,
            params=params,
            timeout=5,
        )
        res.raise_for_status()
        data = res.json()
        meta = data.get("meta", {})
        if page == 1:
            total_count = int(meta.get("total_count", 0))
        docs = data.get("documents", [])
        for d in docs:
            did = d.get("id") or f"{d.get('place_name')}_{d.get('x')}_{d.get('y')}"
            if did not in seen_ids:
                seen_ids.add(did)
                all_docs.append(d)
        if meta.get("is_end", True) or not docs:
            break
    return {"meta": {"total_count": max(total_count, len(all_docs))}, "documents": all_docs}


def _parse_kakao_docs(data: dict, center_lat: float, center_lon: float, max_radius: int):
    if not data:
        return 0, []
    docs = data.get("documents", [])
    total = int(data.get("meta", {}).get("total_count", len(docs)))
    items = []
    for d in docs:
        try:
            lat = float(d["y"])
            lon = float(d["x"])
        except (KeyError, ValueError, TypeError):
            continue
        raw_dist = d.get("distance")
        try:
            dist_m = int(round(float(raw_dist))) if raw_dist not in (None, "") else 0
        except (ValueError, TypeError):
            dist_m = 0
        if dist_m <= 0:
            dist_m = int(round(haversine_km(center_lat, center_lon, lat, lon) * 1000))
        if dist_m > max_radius:
            continue
        items.append(
            {
                "id": str(d.get("id") or f"{d.get('place_name')}_{lon:.6f}_{lat:.6f}"),
                "name": str(d.get("place_name", "-")).strip(),
                "lat": lat,
                "lon": lon,
                "dist_m": dist_m,
                "walk_min": estimate_walk_min(dist_m),
                "addr": str(d.get("road_address_name") or d.get("address_name") or ""),
                "phone": str(d.get("phone") or ""),
                "cat_name": str(d.get("category_name", "")),
                "place_url": str(d.get("place_url") or ""),
            }
        )
    items.sort(key=lambda x: x["dist_m"])
    return max(total, len(items)), items


def _classify_k12_school(item: dict):
    name = item["name"]
    cat = item["cat_name"]
    combined = f"{name} {cat}"
    if any(w in combined for w in SCHOOL_EXCLUDE_WORDS):
        return None
    if "초등학교" in cat:
        return "초"
    if "중학교" in cat:
        return "중"
    if "고등학교" in cat:
        return "고"
    clean_nm = re.sub(r"\s+", "", name)
    if "초등학교" in clean_nm or re.search(r"(여초|초)$", clean_nm):
        return "초"
    if "중학교" in clean_nm or "여자중" in clean_nm or re.search(r"(여중|중)$", clean_nm):
        return "중"
    if (
        "고등학교" in clean_nm
        or "여자고" in clean_nm
        or "고교" in clean_nm
        or re.search(r"(비즈니스고|마이스터고|과학고|외국어고|예술고|체육고|공업고|상업고|정보고|여고|고)$", clean_nm)
    ):
        return "고"
    return "기타"


def get_living_infra(lat: float, lon: float) -> dict:
    infra = {
        "ok": True,
        "error": None,
        "subway": None,
        "subways": [],
        "subways_total": 0,
        "schools": [],
        "schools_total": 0,
        "elem_cnt": 0,
        "mid_cnt": 0,
        "high_cnt": 0,
        "nearest_elem": None,
        "nearest_mid": None,
        "nearest_high": None,
        "academies": [],
        "academy_cnt": 0,
        "marts": [],
        "mart_cnt": 0,
        "nearest_mart": None,
        "convs": [],
        "conv_cnt": 0,
        "hospitals": [],
        "hospital_cnt": 0,
        "pharmacies": [],
        "pharmacy_cnt": 0,
    }

    if not KAKAO_REST_KEY:
        infra["ok"] = False
        infra["error"] = "KAKAO_REST_KEY가 설정되어 있지 않아 입지 정보를 불러오지 못했습니다."
        return infra

    r_lon, r_lat = round(lon, 6), round(lat, 6)
    cat_specs = [
        ("SW8", 2000),
        ("MT1", 1500),
        ("AC5", 1000),
        ("CS2", 500),
        ("HP8", 1000),
        ("PM9", 500),
    ]

    results = {}
    errors = 0
    for code, radius in cat_specs:
        try:
            results[code] = _fetch_kakao_category_all_cached(code, r_lon, r_lat, radius, max_pages=3)
        except Exception:
            results[code] = None
            errors += 1

    school_radius = 1500
    school_raw_docs = []
    school_seen_ids = set()
    school_ok = False
    for fetcher, args in [
        (_fetch_kakao_category_all_cached, ("SC4", r_lon, r_lat, school_radius, 3)),
        (_fetch_kakao_keyword_all_cached, ("초등학교", "SC4", r_lon, r_lat, school_radius, 3)),
        (_fetch_kakao_keyword_all_cached, ("중학교", "SC4", r_lon, r_lat, school_radius, 3)),
        (_fetch_kakao_keyword_all_cached, ("고등학교", "SC4", r_lon, r_lat, school_radius, 3)),
    ]:
        try:
            data = fetcher(*args)
            school_ok = True
            for d in data.get("documents", []):
                did = d.get("id") or f"{d.get('place_name')}_{d.get('x')}_{d.get('y')}"
                if did not in school_seen_ids:
                    school_seen_ids.add(did)
                    school_raw_docs.append(d)
        except Exception:
            pass

    if not school_ok and errors == len(cat_specs):
        infra["ok"] = False
        infra["error"] = "카카오 로컬 API 응답을 받지 못했습니다. (네트워크·키·무료 쿼터 확인 필요)"
        return infra

    if results.get("SW8"):
        total, items = _parse_kakao_docs(results["SW8"], lat, lon, 2000)
        infra["subways_total"] = total
        infra["subways"] = items
        if items:
            infra["subway"] = items[0]

    if school_ok:
        _, parsed_schools = _parse_kakao_docs(
            {"meta": {"total_count": len(school_raw_docs)}, "documents": school_raw_docs},
            lat,
            lon,
            school_radius,
        )
        dedup_by_name = {}
        for item in parsed_schools:
            st_type = _classify_k12_school(item)
            if st_type is None:
                continue
            item["school_type"] = st_type
            name_key = (re.sub(r"\s+", "", item["name"]), st_type)
            prev = dedup_by_name.get(name_key)
            if prev is None or item["dist_m"] < prev["dist_m"]:
                dedup_by_name[name_key] = item

        schools_clean = sorted(dedup_by_name.values(), key=lambda x: x["dist_m"])
        for item in schools_clean:
            st_type = item["school_type"]
            if st_type == "초":
                infra["elem_cnt"] += 1
                if infra["nearest_elem"] is None:
                    infra["nearest_elem"] = item
            elif st_type == "중":
                infra["mid_cnt"] += 1
                if infra["nearest_mid"] is None:
                    infra["nearest_mid"] = item
            elif st_type == "고":
                infra["high_cnt"] += 1
                if infra["nearest_high"] is None:
                    infra["nearest_high"] = item
        infra["schools"] = schools_clean
        infra["schools_total"] = len(schools_clean)

    if results.get("AC5"):
        total, items = _parse_kakao_docs(results["AC5"], lat, lon, 1000)
        infra["academy_cnt"] = total
        infra["academies"] = items

    if results.get("MT1"):
        total, items = _parse_kakao_docs(results["MT1"], lat, lon, 1500)
        infra["mart_cnt"] = total
        infra["marts"] = items
        if items:
            infra["nearest_mart"] = items[0]

    if results.get("CS2"):
        total, items = _parse_kakao_docs(results["CS2"], lat, lon, 500)
        infra["conv_cnt"] = total
        infra["convs"] = items

    if results.get("HP8"):
        total, items = _parse_kakao_docs(results["HP8"], lat, lon, 1000)
        infra["hospital_cnt"] = total
        infra["hospitals"] = items

    if results.get("PM9"):
        total, items = _parse_kakao_docs(results["PM9"], lat, lon, 500)
        infra["pharmacy_cnt"] = total
        infra["pharmacies"] = items

    return infra


def _make_infra_popup_html(cat_label: str, item: dict, color: str) -> str:
    safe_cat = html.escape(cat_label)
    safe_name = html.escape(item["name"])
    safe_addr = html.escape(item["addr"]) if item["addr"] else ""
    safe_phone = html.escape(item["phone"]) if item["phone"] else ""
    url = item.get("place_url", "")

    lines = [
        '<div style="font-family:Noto Sans KR,sans-serif;min-width:190px;line-height:1.45;">',
        f'<span style="display:inline-block;background:{color};color:#fff;font-size:11px;'
        f'font-weight:700;padding:2px 7px;border-radius:999px;margin-bottom:4px;">{safe_cat}</span>',
        f'<div style="font-weight:700;font-size:13px;color:#3C1E1E;">{safe_name}</div>',
        f'<div style="font-size:12px;color:#374151;margin-top:2px;">직선 <b>{item["dist_m"]}m</b> · 도보 약 <b>{item["walk_min"]}분</b>(추정)</div>',
    ]
    if safe_addr:
        lines.append(f'<div style="font-size:11px;color:#6B7280;margin-top:2px;">📍 {safe_addr}</div>')
    if safe_phone:
        lines.append(f'<div style="font-size:11px;color:#6B7280;">☎ {safe_phone}</div>')
    if url.startswith(("http://", "https://")):
        safe_url = html.escape(url, quote=True)
        lines.append(
            f'<div style="margin-top:5px;"><a href="{safe_url}" target="_blank" rel="noopener noreferrer" '
            f'style="color:{color};font-size:11px;font-weight:700;text-decoration:none;">카카오맵 상세 보기 ↗</a></div>'
        )
    lines.append("</div>")
    return "".join(lines)


def _add_positioned_label(fg, item: dict, color: str, text: str, side: str, shift_y: int = 0):
    safe_text = html.escape(text)
    if side == "below":
        pos_css = f"left:0;top:{22 + shift_y}px;transform:translateX(-50%);"
    elif side == "right":
        pos_css = f"left:12px;top:{shift_y}px;transform:translateY(-50%);"
    else:
        pos_css = f"right:12px;top:{shift_y}px;transform:translateY(-50%);"

    label_html = (
        '<div style="position:relative;width:0;height:0;pointer-events:none;">'
        f'<div style="position:absolute;{pos_css}'
        f'background:{color};color:#FFFFFF;font-size:11px;font-weight:700;'
        'padding:3px 8px;border-radius:10px;border:1.5px solid #FFFFFF;'
        'white-space:nowrap;box-shadow:0 2px 6px rgba(0,0,0,0.28);'
        'font-family:Noto Sans KR,sans-serif;pointer-events:none;">'
        f"{safe_text}</div></div>"
    )
    folium.Marker(
        [item["lat"], item["lon"]],
        icon=folium.DivIcon(icon_size=(0, 0), icon_anchor=(0, 0), class_name="", html=label_html),
    ).add_to(fg)


def _place_smart_labels(fg, entries: list, center_lat: float, center_lon: float):
    placed = []
    for item, color, emoji, show_walk in entries:
        dist_m = item.get("dist_m", 999)
        if dist_m <= 180:
            side = "below"
            shift_y = 0
        else:
            side = "right" if item["lon"] >= center_lon else "left"
            shift_y = 0
            if -0.0005 <= (item["lat"] - center_lat) <= 0.0020 and abs(item["lon"] - center_lon) <= 0.0032:
                shift_y = 22

        for p_lat, p_lon, p_side, p_shift in placed:
            if side == "below" and p_side == "below":
                shift_y = max(shift_y, p_shift + 24)
            elif p_side == side and abs(item["lat"] - p_lat) < 0.0014 and abs(item["lon"] - p_lon) < 0.0040:
                shift_y = max(shift_y, p_shift + 24)

        placed.append((item["lat"], item["lon"], side, shift_y))
        short_nm = shorten_map_label(item["name"], max_len=13)
        if show_walk:
            lbl_text = f"{emoji} {short_nm} · {item['dist_m']}m (약{item['walk_min']}분)"
        else:
            lbl_text = f"{emoji} {short_nm} · {item['dist_m']}m"
        _add_positioned_label(fg, item, color, lbl_text, side, shift_y)


def _legend_count_text(label: str, shown: int, total: int) -> str:
    if total > shown:
        return f"{label} ({shown}/{total})"
    return f"{label} ({total})"


def build_interactive_infra_html(
    center_lat: float,
    center_lon: float,
    target_name: str,
    search_keyword: str,
    infra: dict,
    sub_brief: str,
    sc_brief: str,
    mart_brief: str,
) -> str:
    m = folium.Map(
        location=[center_lat, center_lon],
        zoom_start=14,
        tiles=None,
        scrollWheelZoom=False,
    )
    folium.TileLayer(
        tiles="OpenStreetMap",
        name="일반지도 (입지 확인용)",
        overlay=False,
        control=True,
        show=True,
    ).add_to(m)
    folium.TileLayer(
        tiles="https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
        attr="Google Satellite Hybrid",
        name="위성지도",
        overlay=False,
        control=True,
        show=False,
    ).add_to(m)

    elem_items = [x for x in infra["schools"] if x.get("school_type") == "초"]
    mid_items = [x for x in infra["schools"] if x.get("school_type") == "중"]
    high_items = [x for x in infra["schools"] if x.get("school_type") == "고"]
    etc_items = [x for x in infra["schools"] if x.get("school_type") not in ("초", "중", "고")]

    fg_rings = folium.FeatureGroup(name="📏 반경 동심원 (500m~2km)", show=True, control=True)
    for r_m, r_color, r_label, r_weight in [
        (500, "#0284C7", "500m (도보 ~9분)", 2),
        (1000, "#16A34A", "1km (도보 ~19분)", 2),
        (1500, "#EA580C", "1.5km", 2),
        (2000, "#1D4ED8", "2km", 1.6),
    ]:
        folium.Circle(
            location=[center_lat, center_lon],
            radius=r_m,
            color=r_color,
            weight=r_weight,
            dash_array="6, 6",
            fill=True,
            fill_color=r_color,
            fill_opacity=0.025 if r_m < 2000 else 0.01,
        ).add_to(fg_rings)
        ring_lat = center_lat + (r_m / 111320.0)
        folium.Marker(
            [ring_lat, center_lon],
            icon=folium.DivIcon(
                icon_size=(0, 0),
                icon_anchor=(0, 0),
                class_name="",
                html=(
                    '<div style="position:relative;width:0;height:0;pointer-events:none;">'
                    f'<div style="position:absolute;left:0;top:0;transform:translate(-50%,-50%);'
                    f'background:rgba(255,255,255,0.92);color:{r_color};border:1px solid {r_color};'
                    'font-size:10px;font-weight:700;padding:1px 6px;border-radius:999px;'
                    'white-space:nowrap;font-family:Noto Sans KR,sans-serif;">'
                    f"{html.escape(r_label)}</div></div>"
                ),
            ),
        ).add_to(fg_rings)

    fg_link_subway = folium.FeatureGroup(name="link_subway", show=True, control=False)
    fg_link_elem = folium.FeatureGroup(name="link_elem", show=True, control=False)
    fg_link_mid = folium.FeatureGroup(name="link_mid", show=False, control=False)
    fg_link_high = folium.FeatureGroup(name="link_high", show=False, control=False)
    fg_link_mart = folium.FeatureGroup(name="link_mart", show=True, control=False)

    for fg_ln, item, ln_color, ln_label in [
        (fg_link_subway, infra.get("subway"), INFRA_COLORS["subway"], "지하철"),
        (fg_link_elem, infra.get("nearest_elem"), INFRA_COLORS["elem"], "최단 초등학교"),
        (fg_link_mid, infra.get("nearest_mid"), INFRA_COLORS["mid"], "최단 중학교"),
        (fg_link_high, infra.get("nearest_high"), INFRA_COLORS["high"], "최단 고등학교"),
        (fg_link_mart, infra.get("nearest_mart"), INFRA_COLORS["mart"], "최단 대형마트"),
    ]:
        if item:
            folium.PolyLine(
                locations=[[center_lat, center_lon], [item["lat"], item["lon"]]],
                color=ln_color,
                weight=2.6,
                opacity=0.82,
                dash_array="6, 6",
                tooltip=f"{ln_label} 직선 {item['dist_m']}m (도보 약 {item['walk_min']}분 추정)",
            ).add_to(fg_ln)

    fg_subway = folium.FeatureGroup(name=f"🚇 지하철역 ({len(infra['subways'])}곳)", show=True, control=True)
    fg_elem = folium.FeatureGroup(name=f"🟢 초등학교 ({len(elem_items)}곳)", show=True, control=True)
    fg_mid = folium.FeatureGroup(name=f"🩵 중학교 ({len(mid_items)}곳)", show=True, control=True)
    fg_high = folium.FeatureGroup(name=f"🌲 고등학교 ({len(high_items)}곳)", show=True, control=True)
    fg_school_etc = folium.FeatureGroup(
        name=f"🏫 기타 학교 ({len(etc_items)}곳)", show=True, control=len(etc_items) > 0
    )
    fg_mart = folium.FeatureGroup(name=f"🛒 대형마트 ({len(infra['marts'])}곳)", show=True, control=True)
    fg_academy = folium.FeatureGroup(
        name=f"📚 학원 ({len(infra['academies'])}/{infra['academy_cnt']}곳)", show=True, control=True
    )
    fg_conv = folium.FeatureGroup(
        name=f"🏪 편의점 ({len(infra['convs'])}/{infra['conv_cnt']}곳)", show=True, control=True
    )
    fg_hospital = folium.FeatureGroup(
        name=f"🏥 병원 ({len(infra['hospitals'])}/{infra['hospital_cnt']}곳)", show=True, control=True
    )
    fg_pharmacy = folium.FeatureGroup(
        name=f"💊 약국 ({len(infra['pharmacies'])}/{infra['pharmacy_cnt']}곳)", show=True, control=True
    )

    for item in infra["academies"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=5.2, color="#FFFFFF", weight=1.3,
            fill=True, fill_color=INFRA_COLORS["academy"], fill_opacity=0.85,
            tooltip=f"📚 학원 · {item['name']} ({item['dist_m']}m)",
            popup=folium.Popup(_make_infra_popup_html("학원 (1km)", item, INFRA_COLORS["academy"]), max_width=260),
        ).add_to(fg_academy)

    for item in infra["convs"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=5, color="#FFFFFF", weight=1.3,
            fill=True, fill_color=INFRA_COLORS["conv"], fill_opacity=0.88,
            tooltip=f"🏪 편의점 · {item['name']} ({item['dist_m']}m)",
            popup=folium.Popup(_make_infra_popup_html("편의점 (500m)", item, INFRA_COLORS["conv"]), max_width=260),
        ).add_to(fg_conv)

    for item in infra["hospitals"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=5.2, color="#FFFFFF", weight=1.3,
            fill=True, fill_color=INFRA_COLORS["hospital"], fill_opacity=0.85,
            tooltip=f"🏥 병원 · {item['name']} ({item['dist_m']}m)",
            popup=folium.Popup(_make_infra_popup_html("병원 (1km)", item, INFRA_COLORS["hospital"]), max_width=260),
        ).add_to(fg_hospital)

    for item in infra["pharmacies"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=5, color="#FFFFFF", weight=1.3,
            fill=True, fill_color=INFRA_COLORS["pharmacy"], fill_opacity=0.88,
            tooltip=f"💊 약국 · {item['name']} ({item['dist_m']}m)",
            popup=folium.Popup(_make_infra_popup_html("약국 (500m)", item, INFRA_COLORS["pharmacy"]), max_width=260),
        ).add_to(fg_pharmacy)

    for item in infra["marts"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=7.5, color="#FFFFFF", weight=2,
            fill=True, fill_color=INFRA_COLORS["mart"], fill_opacity=0.95,
            tooltip=f"🛒 대형마트 · {item['name']} ({item['dist_m']}m)",
            popup=folium.Popup(_make_infra_popup_html("대형마트 (1.5km)", item, INFRA_COLORS["mart"]), max_width=260),
        ).add_to(fg_mart)

    for fg_sc, sc_list, sc_color, sc_label in [
        (fg_elem, elem_items, INFRA_COLORS["elem"], "초등학교"),
        (fg_mid, mid_items, INFRA_COLORS["mid"], "중학교"),
        (fg_high, high_items, INFRA_COLORS["high"], "고등학교"),
        (fg_school_etc, etc_items, INFRA_COLORS["school_etc"], "학교"),
    ]:
        for item in sc_list:
            folium.CircleMarker(
                [item["lat"], item["lon"]], radius=7.5, color="#FFFFFF", weight=2,
                fill=True, fill_color=sc_color, fill_opacity=0.95,
                tooltip=f"🏫 {sc_label} · {item['name']} ({item['dist_m']}m)",
                popup=folium.Popup(_make_infra_popup_html(sc_label, item, sc_color), max_width=260),
            ).add_to(fg_sc)

    for item in infra["subways"]:
        folium.CircleMarker(
            [item["lat"], item["lon"]], radius=8.5, color="#FFFFFF", weight=2.2,
            fill=True, fill_color=INFRA_COLORS["subway"], fill_opacity=0.98,
            tooltip=f"🚇 지하철역 · {item['name']} ({item['dist_m']}m · 약{item['walk_min']}분)",
            popup=folium.Popup(_make_infra_popup_html("지하철역 (2km)", item, INFRA_COLORS["subway"]), max_width=260),
        ).add_to(fg_subway)

    fg_core_labels = folium.FeatureGroup(name="lbl_core", show=True, control=False)
    core_entries = []
    if infra.get("subway"):
        core_entries.append((infra["subway"], INFRA_COLORS["subway"], "🚇", True))
    if infra.get("nearest_elem"):
        core_entries.append((infra["nearest_elem"], INFRA_COLORS["elem"], "🏫", True))
    if infra.get("nearest_mid"):
        core_entries.append((infra["nearest_mid"], INFRA_COLORS["mid"], "🏫", False))
    if infra.get("nearest_high"):
        core_entries.append((infra["nearest_high"], INFRA_COLORS["high"], "🏫", False))
    if infra.get("nearest_mart"):
        core_entries.append((infra["nearest_mart"], INFRA_COLORS["mart"], "🛒", True))
    _place_smart_labels(fg_core_labels, core_entries, center_lat, center_lon)

    fg_lbl_school_overview = folium.FeatureGroup(name="lbl_school_overview", show=False, control=False)
    ov_entries = (
        [(x, INFRA_COLORS["elem"], "🏫", False) for x in elem_items[:4]]
        + [(x, INFRA_COLORS["mid"], "🏫", False) for x in mid_items[:4]]
        + [(x, INFRA_COLORS["high"], "🏫", False) for x in high_items[:4]]
    )
    _place_smart_labels(fg_lbl_school_overview, ov_entries, center_lat, center_lon)

    fg_lbl_subway = folium.FeatureGroup(name="lbl_subway", show=False, control=False)
    _place_smart_labels(fg_lbl_subway, [(x, INFRA_COLORS["subway"], "🚇", True) for x in infra["subways"][:12]], center_lat, center_lon)

    fg_lbl_elem = folium.FeatureGroup(name="lbl_elem", show=False, control=False)
    _place_smart_labels(fg_lbl_elem, [(x, INFRA_COLORS["elem"], "🏫", True) for x in elem_items[:12]], center_lat, center_lon)

    fg_lbl_mid = folium.FeatureGroup(name="lbl_mid", show=False, control=False)
    _place_smart_labels(fg_lbl_mid, [(x, INFRA_COLORS["mid"], "🏫", True) for x in mid_items[:12]], center_lat, center_lon)

    fg_lbl_high = folium.FeatureGroup(name="lbl_high", show=False, control=False)
    _place_smart_labels(fg_lbl_high, [(x, INFRA_COLORS["high"], "🏫", True) for x in high_items[:12]], center_lat, center_lon)

    fg_lbl_mart = folium.FeatureGroup(name="lbl_mart", show=False, control=False)
    _place_smart_labels(fg_lbl_mart, [(x, INFRA_COLORS["mart"], "🛒", True) for x in infra["marts"][:12]], center_lat, center_lon)

    fg_lbl_academy = folium.FeatureGroup(name="lbl_academy", show=False, control=False)
    _place_smart_labels(fg_lbl_academy, [(x, INFRA_COLORS["academy"], "📚", False) for x in infra["academies"][:8]], center_lat, center_lon)

    fg_lbl_conv = folium.FeatureGroup(name="lbl_conv", show=False, control=False)
    _place_smart_labels(fg_lbl_conv, [(x, INFRA_COLORS["conv"], "🏪", True) for x in infra["convs"][:8]], center_lat, center_lon)

    fg_lbl_hospital = folium.FeatureGroup(name="lbl_hospital", show=False, control=False)
    _place_smart_labels(fg_lbl_hospital, [(x, INFRA_COLORS["hospital"], "🏥", False) for x in infra["hospitals"][:8]], center_lat, center_lon)

    fg_lbl_pharmacy = folium.FeatureGroup(name="lbl_pharmacy", show=False, control=False)
    _place_smart_labels(fg_lbl_pharmacy, [(x, INFRA_COLORS["pharmacy"], "💊", True) for x in infra["pharmacies"][:8]], center_lat, center_lon)

    ordered_fgs = [
        fg_rings,
        fg_link_subway, fg_link_elem, fg_link_mid, fg_link_high, fg_link_mart,
        fg_academy, fg_conv, fg_hospital, fg_pharmacy,
        fg_mart, fg_school_etc, fg_high, fg_mid, fg_elem, fg_subway,
        fg_core_labels, fg_lbl_school_overview,
        fg_lbl_academy, fg_lbl_conv, fg_lbl_hospital, fg_lbl_pharmacy,
        fg_lbl_mart, fg_lbl_high, fg_lbl_mid, fg_lbl_elem, fg_lbl_subway,
    ]
    for fg in ordered_fgs:
        fg.add_to(m)

    folium.Marker(
        [center_lat, center_lon],
        tooltip=f"[검색 단지] {target_name}",
        icon=folium.Icon(color="red", icon="star", prefix="fa"),
        z_index_offset=1000,
    ).add_to(m)
    clean_center_name = shorten_map_label(clean_search_keyword(target_name), max_len=16)
    safe_target = html.escape(clean_center_name)
    folium.Marker(
        [center_lat, center_lon],
        z_index_offset=1100,
        icon=folium.DivIcon(
            icon_size=(0, 0),
            icon_anchor=(0, 0),
            class_name="",
            html=(
                '<div style="position:relative;width:0;height:0;pointer-events:none;">'
                '<div style="position:absolute;left:0;bottom:42px;transform:translateX(-50%);'
                'background:#FEE500;color:#3C1E1E;font-size:12px;font-weight:700;'
                'padding:4px 10px;border-radius:12px;border:2.5px solid #E11D48;'
                'white-space:nowrap;box-shadow:0 3px 8px rgba(0,0,0,0.28);'
                'font-family:Noto Sans KR,sans-serif;pointer-events:none;">'
                f"★ {safe_target}</div></div>"
            ),
        ),
    ).add_to(m)

    folium.LayerControl(position="topright", collapsed=True).add_to(m)

    filter_map = {
        "all": [
            fg_rings.get_name(),
            fg_link_subway.get_name(), fg_link_elem.get_name(), fg_link_mart.get_name(),
            fg_academy.get_name(), fg_conv.get_name(), fg_hospital.get_name(), fg_pharmacy.get_name(),
            fg_mart.get_name(), fg_school_etc.get_name(), fg_high.get_name(), fg_mid.get_name(), fg_elem.get_name(), fg_subway.get_name(),
            fg_core_labels.get_name(),
        ],
        "subway": [fg_rings.get_name(), fg_link_subway.get_name(), fg_subway.get_name(), fg_lbl_subway.get_name()],
        "school": [
            fg_rings.get_name(),
            fg_link_elem.get_name(), fg_link_mid.get_name(), fg_link_high.get_name(),
            fg_school_etc.get_name(), fg_high.get_name(), fg_mid.get_name(), fg_elem.get_name(),
            fg_lbl_school_overview.get_name(),
        ],
        "elem": [fg_rings.get_name(), fg_link_elem.get_name(), fg_elem.get_name(), fg_lbl_elem.get_name()],
        "mid": [fg_rings.get_name(), fg_link_mid.get_name(), fg_mid.get_name(), fg_lbl_mid.get_name()],
        "high": [fg_rings.get_name(), fg_link_high.get_name(), fg_high.get_name(), fg_lbl_high.get_name()],
        "mart": [fg_rings.get_name(), fg_link_mart.get_name(), fg_mart.get_name(), fg_lbl_mart.get_name()],
        "academy": [fg_rings.get_name(), fg_academy.get_name(), fg_lbl_academy.get_name()],
        "conv": [fg_rings.get_name(), fg_conv.get_name(), fg_lbl_conv.get_name()],
        "hospital": [fg_rings.get_name(), fg_hospital.get_name(), fg_lbl_hospital.get_name()],
        "pharmacy": [fg_rings.get_name(), fg_pharmacy.get_name(), fg_lbl_pharmacy.get_name()],
    }
    all_layer_names = [fg.get_name() for fg in ordered_fgs]
    link_layer_names = [
        fg_link_subway.get_name(), fg_link_elem.get_name(), fg_link_mid.get_name(),
        fg_link_high.get_name(), fg_link_mart.get_name(),
    ]

    status_labels = {
        "all": "전체 핵심 요소 표시 중 · 항목 버튼을 누르면 해당 시설만 볼 수 있어요",
        "subway": f"지하철만 표시 중 ({len(infra['subways'])}/{infra['subways_total']}곳) · 다시 누르면 전체 보기",
        "school": f"학교 전체 표시 중 ({len(infra['schools'])}곳 · 초·중·고 각 상위 4곳 라벨) · 다시 누르면 전체 보기",
        "elem": f"초등학교만 표시 중 ({len(elem_items)}곳) · 다시 누르면 전체 보기",
        "mid": f"중학교만 표시 중 ({len(mid_items)}곳) · 다시 누르면 전체 보기",
        "high": f"고등학교만 표시 중 ({len(high_items)}곳) · 다시 누르면 전체 보기",
        "mart": f"대형마트만 표시 중 ({len(infra['marts'])}/{infra['mart_cnt']}곳) · 다시 누르면 전체 보기",
        "academy": f"학원만 표시 중 ({len(infra['academies'])}/{infra['academy_cnt']}곳 · 상위 8곳 라벨) · 다시 누르면 전체 보기",
        "conv": f"편의점만 표시 중 ({len(infra['convs'])}/{infra['conv_cnt']}곳 · 상위 8곳 라벨) · 다시 누르면 전체 보기",
        "hospital": f"병원만 표시 중 ({len(infra['hospitals'])}/{infra['hospital_cnt']}곳 · 상위 8곳 라벨) · 다시 누르면 전체 보기",
        "pharmacy": f"약국만 표시 중 ({len(infra['pharmacies'])}/{infra['pharmacy_cnt']}곳 · 상위 8곳 라벨) · 다시 누르면 전체 보기",
    }

    pill_defs = [
        ("all", "전체 보기", "#3C1E1E", True),
        ("subway", _legend_count_text("지하철", len(infra["subways"]), infra["subways_total"]), INFRA_COLORS["subway"], False),
        ("school", f"학교 전체 ({len(infra['schools'])})", INFRA_COLORS["school"], False),
        ("elem", f"초교 ({len(elem_items)})", INFRA_COLORS["elem"], False),
        ("mid", f"중학교 ({len(mid_items)})", INFRA_COLORS["mid"], False),
        ("high", f"고교 ({len(high_items)})", INFRA_COLORS["high"], False),
        ("mart", _legend_count_text("대형마트", len(infra["marts"]), infra["mart_cnt"]), INFRA_COLORS["mart"], False),
        ("academy", _legend_count_text("학원", len(infra["academies"]), infra["academy_cnt"]), INFRA_COLORS["academy"], False),
        ("conv", _legend_count_text("편의점", len(infra["convs"]), infra["conv_cnt"]), INFRA_COLORS["conv"], False),
        ("hospital", _legend_count_text("병원", len(infra["hospitals"]), infra["hospital_cnt"]), INFRA_COLORS["hospital"], False),
        ("pharmacy", _legend_count_text("약국", len(infra["pharmacies"]), infra["pharmacy_cnt"]), INFRA_COLORS["pharmacy"], False),
    ]

    pills_html_parts = []
    for key, text, color, is_all in pill_defs:
        cls = "infra-pill is-active is-all" if is_all else "infra-pill"
        dot_html = (
            '<span class="infra-dot" style="background:#FEE500;border:1px solid #FEE500;"></span>'
            if is_all
            else f'<span class="infra-dot" style="background:{color};"></span>'
        )
        pills_html_parts.append(
            f'<button type="button" class="{cls}" data-filter="{key}" data-color="{color}" '
            f'title="클릭하여 {html.escape(text)} 표시">'
            f'{dot_html}<span>{html.escape(text)}</span></button>'
        )
    pills_html = "".join(pills_html_parts)

    injected_css = """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Jua&family=Noto+Sans+KR:wght@400;500;700&display=swap');
    * { box-sizing: border-box; }
    html, body {
        width: 100% !important; height: 100% !important; margin: 0 !important; padding: 0 !important;
        overflow: hidden !important; background: transparent !important; font-family: 'Noto Sans KR', sans-serif;
    }
    body { display: flex !important; flex-direction: column !important; gap: 8px !important; padding: 2px !important; }
    #infra-toolbar-root {
        order: 1; flex: 0 0 auto; background: #FFFFFF; border: 2.5px solid #FEE500;
        border-radius: 18px; padding: 11px 15px 10px 15px; box-shadow: 0 4px 14px rgba(60, 30, 30, 0.08);
    }
    .infra-top-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 4px; }
    .infra-map-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.08rem; color: #3C1E1E; word-break: keep-all; }
    #infra-status-badge {
        display: inline-block; font-size: 0.75rem; font-weight: 700; color: #3C1E1E;
        background: #FFF6BF; border: 1px solid #F0D400; border-radius: 999px; padding: 3px 10px;
    }
    .infra-map-summary { font-size: 0.84rem; color: #3C1E1E; margin-bottom: 8px; line-height: 1.4; word-break: keep-all; }
    .infra-pill-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
    .infra-anchor-chip {
        display: inline-flex; align-items: center; gap: 4px; background: #FFE4E6; border: 1.5px solid #E11D48;
        border-radius: 999px; padding: 4px 9px; font-size: 0.74rem; font-weight: 700; color: #9F1239;
    }
    .infra-pill {
        display: inline-flex; align-items: center; gap: 5px; background: #FFFFFF; border: 1.5px solid #D8E2EC;
        border-radius: 999px; padding: 4px 10px; font-size: 0.77rem; font-weight: 700; color: #3C1E1E;
        font-family: 'Noto Sans KR', sans-serif; cursor: pointer; transition: all 0.14s ease;
    }
    .infra-pill:hover { border-color: #3C1E1E; background: #FFFBEA; transform: translateY(-1px); }
    .infra-pill.is-active { transform: translateY(-1px); box-shadow: 0 2px 8px rgba(60, 30, 30, 0.22); }
    .infra-pill.is-active.is-all { background: #3C1E1E; color: #FEE500; border-color: #3C1E1E; }
    .infra-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; border: 1px solid rgba(255,255,255,0.85); }
    .folium-map {
        order: 2; flex: 1 1 auto !important; width: 100% !important; height: auto !important; min-height: 360px !important;
        border-radius: 18px !important; border: 3px solid #FFFFFF !important; box-shadow: 0 6px 18px rgba(60, 30, 30, 0.12) !important; overflow: hidden !important;
    }
    @media (max-width: 640px) {
        #infra-toolbar-root { padding: 9px 11px; }
        .infra-map-title { font-size: 0.96rem; }
        .infra-pill { padding: 4px 8px; font-size: 0.72rem; }
    }
    </style>
    """

    toolbar_html = (
        '<div id="infra-toolbar-root">'
        '<div class="infra-top-row">'
        f'<div class="infra-map-title">🗺️ {html.escape(search_keyword)} 주변 생활 입지 한눈에 보기 (클릭 필터)</div>'
        '<span id="infra-status-badge">전체 핵심 요소 표시 중 · 항목 버튼을 누르면 해당 시설만 볼 수 있어요</span>'
        '</div>'
        f'<div class="infra-map-summary"><b>핵심 거리:</b> {html.escape(sub_brief)} · {html.escape(sc_brief)} · {html.escape(mart_brief)}</div>'
        '<div class="infra-pill-row">'
        '<span class="infra-anchor-chip" title="거리 비교를 위해 항상 지도에 고정됩니다">★ 검색단지 고정</span>'
        f'{pills_html}'
        '</div>'
        '</div>'
    )

    js_template = """
    <script>
    (function() {
        var MAP_NAME = __MAP_NAME__;
        var ALL_LAYERS = __ALL_LAYERS__;
        var LINK_LAYERS = __LINK_LAYERS__;
        var FILTER_MAP = __FILTER_MAP__;
        var STATUS_LABELS = __STATUS_LABELS__;
        var activeFilter = "all";
        var tries = 0;

        function setPillVisual(btn, active) {
            var color = btn.getAttribute("data-color") || "#3C1E1E";
            var isAll = btn.getAttribute("data-filter") === "all";
            var dot = btn.querySelector(".infra-dot");
            if (active) {
                btn.classList.add("is-active");
                if (isAll) {
                    btn.style.background = "#3C1E1E";
                    btn.style.borderColor = "#3C1E1E";
                    btn.style.color = "#FEE500";
                    if (dot) dot.style.background = "#FEE500";
                } else {
                    btn.style.background = color;
                    btn.style.borderColor = color;
                    btn.style.color = "#FFFFFF";
                    if (dot) dot.style.background = "#FFFFFF";
                }
            } else {
                btn.classList.remove("is-active");
                btn.style.background = "#FFFFFF";
                btn.style.borderColor = "#D8E2EC";
                btn.style.color = "#3C1E1E";
                if (dot) dot.style.background = isAll ? "#FEE500" : color;
            }
        }

        function applyFilter(mapObj, key) {
            if (!FILTER_MAP[key]) key = "all";
            activeFilter = key;
            var keep = {};
            FILTER_MAP[key].forEach(function(nm) { keep[nm] = true; });
            mapObj.closePopup();
            ALL_LAYERS.forEach(function(nm) {
                var layer = window[nm];
                if (!layer) return;
                if (keep[nm]) {
                    if (!mapObj.hasLayer(layer)) mapObj.addLayer(layer);
                } else {
                    if (mapObj.hasLayer(layer)) mapObj.removeLayer(layer);
                }
            });
            LINK_LAYERS.forEach(function(nm) {
                var layer = window[nm];
                if (layer && mapObj.hasLayer(layer) && typeof layer.bringToBack === "function") {
                    layer.bringToBack();
                }
            });
            document.querySelectorAll(".infra-pill").forEach(function(btn) {
                setPillVisual(btn, btn.getAttribute("data-filter") === key);
            });
            var badge = document.getElementById("infra-status-badge");
            if (badge && STATUS_LABELS[key]) badge.textContent = STATUS_LABELS[key];
        }

        function init() {
            var mapObj = window[MAP_NAME];
            var ready = !!mapObj && ALL_LAYERS.every(function(nm) { return !!window[nm]; });
            if (!ready && tries < 40) {
                tries += 1;
                setTimeout(init, 50);
                return;
            }
            if (!mapObj) return;
            var tb = document.getElementById("infra-toolbar-root");
            if (tb && document.body.firstChild !== tb) document.body.insertBefore(tb, document.body.firstChild);
            document.querySelectorAll(".infra-pill").forEach(function(btn) {
                setPillVisual(btn, btn.getAttribute("data-filter") === "all");
                btn.addEventListener("click", function() {
                    var targetKey = btn.getAttribute("data-filter");
                    applyFilter(mapObj, (targetKey !== "all" && targetKey === activeFilter) ? "all" : targetKey);
                });
            });
            applyFilter(mapObj, "all");
            setTimeout(function() { mapObj.invalidateSize(); }, 100);
            window.addEventListener("resize", function() { mapObj.invalidateSize(); });
        }

        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", init);
        } else {
            init();
        }
    })();
    </script>
    """
    injected_js = (
        js_template
        .replace("__MAP_NAME__", json.dumps(m.get_name()))
        .replace("__ALL_LAYERS__", json.dumps(all_layer_names))
        .replace("__LINK_LAYERS__", json.dumps(link_layer_names))
        .replace("__FILTER_MAP__", json.dumps(filter_map))
        .replace("__STATUS_LABELS__", json.dumps(status_labels, ensure_ascii=False))
    )

    raw_html = m.get_root().render()
    raw_html = raw_html.replace("</head>", injected_css + "\n</head>", 1)
    raw_html = raw_html.replace("</body>", toolbar_html + "\n</body>", 1)
    if "</html>" in raw_html:
        parts = raw_html.rsplit("</html>", 1)
        raw_html = parts[0] + injected_js + "\n</html>" + parts[1]
    else:
        raw_html = raw_html + injected_js
    return raw_html


def calc_target_insights(target_all_df: pd.DataFrame, nearby_all_df: pd.DataFrame) -> dict:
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
    out["sale_cnt"], out["jeonse_cnt"], out["wolse_cnt"] = len(t_sale), len(t_jeonse), len(t_wolse)

    base_df = t_sale if not t_sale.empty else (t_jeonse if not t_jeonse.empty else pd.DataFrame())
    if not base_df.empty:
        rep_type = "매매" if not t_sale.empty else "전세"
        rounded_areas = base_df["area_m2"].dropna().round(0)
        if not rounded_areas.empty:
            rep_area = float(rounded_areas.mode().iloc[0])
            t_rep = base_df[(base_df["area_m2"] - rep_area).abs() <= 5.0]
            if not t_rep.empty:
                target_rep_avg = float(t_rep["price_man"].mean())
                out["rep_type"], out["rep_area"] = rep_type, rep_area
                out["rep_target_avg"], out["rep_target_cnt"] = target_rep_avg, len(t_rep)
                n_rep = nearby_all_df[
                    (nearby_all_df["trade_type"] == rep_type)
                    & ((nearby_all_df["area_m2"] - rep_area).abs() <= 5.0)
                ].dropna(subset=["price_man"])
                if not n_rep.empty:
                    nearby_rep_avg = float(n_rep["price_man"].mean())
                    out["rep_nearby_avg"], out["rep_nearby_cnt"] = nearby_rep_avg, len(n_rep)
                    if nearby_rep_avg > 0:
                        out["diff_pct"] = ((target_rep_avg - nearby_rep_avg) / nearby_rep_avg) * 100.0

    if not t_sale.empty and not t_jeonse.empty:
        sale_avg_all = float(t_sale["price_man"].mean())
        jeonse_avg_all = float(t_jeonse["price_man"].mean())
        if out["rep_type"] == "매매" and out["rep_area"] is not None:
            s_same = t_sale[(t_sale["area_m2"] - out["rep_area"]).abs() <= 5.0]
            j_same = t_jeonse[(t_jeonse["area_m2"] - out["rep_area"]).abs() <= 5.0]
            if not s_same.empty and not j_same.empty and float(s_same["price_man"].mean()) > 0:
                out["jeonse_ratio"] = (float(j_same["price_man"].mean()) / float(s_same["price_man"].mean())) * 100.0
                out["jeonse_ratio_note"] = f"전용 {out['rep_area']:.0f}㎡대 기준 · 매매 {len(s_same)}건 / 전세 {len(j_same)}건"
        if out["jeonse_ratio"] is None and sale_avg_all > 0:
            out["jeonse_ratio"] = (jeonse_avg_all / sale_avg_all) * 100.0
            out["jeonse_ratio_note"] = f"단지 전체 평균 기준 (면적 차이 유의) · 매매 {len(t_sale)}건 / 전세 {len(t_jeonse)}건"

    rows = []
    area_order = {g: i for i, g in enumerate(AREA_GROUPS)}
    type_order = {t: i for i, t in enumerate(TRADE_TYPES)}
    valid_target = target_all_df.dropna(subset=["price_man"]).copy()
    if not valid_target.empty:
        for (a_grp, t_type), g_df in valid_target.groupby(["면적구간", "trade_type"]):
            rows.append({
                "_a_ord": area_order.get(a_grp, 99),
                "_t_ord": type_order.get(t_type, 99),
                "면적 구간": a_grp,
                "거래 구분": t_type,
                "건수": len(g_df),
                "평균가": format_krw_price(g_df["price_man"].mean()),
                "최저가": format_krw_price(g_df["price_man"].min()),
                "최고가": format_krw_price(g_df["price_man"].max()),
                "최근 거래일": str(g_df["deal_date"].max()),
            })
        out["area_summary_df"] = (
            pd.DataFrame(rows).sort_values(by=["_a_ord", "_t_ord"]).drop(columns=["_a_ord", "_t_ord"]).reset_index(drop=True)
        )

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
    pos_items, caution_items = [], []
    if infra.get("ok"):
        sub = infra.get("subway")
        if sub:
            if sub["dist_m"] <= 500:
                pos_items.append(f"역세권 입지 — {sub['name']} 직선 {sub['dist_m']}m (도보 약 {sub['walk_min']}분 추정)")
            elif sub["dist_m"] <= 800:
                pos_items.append(f"준역세권 입지 — {sub['name']} 직선 {sub['dist_m']}m (도보 약 {sub['walk_min']}분 추정)")
            elif sub["dist_m"] > 1000:
                caution_items.append(f"비역세권 — 최단 {sub['name']} 직선 {sub['dist_m']}m (버스 노선·실제 도보 경로 확인 권장)")
        else:
            caution_items.append("반경 2km 내 지하철역 미확인 — 자차·버스 대중교통 접근성 확인 권장")

        elem = infra.get("nearest_elem")
        if elem:
            pos_items.append(f"초등 통학권 확인 — 가장 가까운 {elem['name']} 직선 {elem['dist_m']}m (도보 약 {elem['walk_min']}분 추정)")
        else:
            caution_items.append("반경 1.5km 내 초등학교 미확인 — 배정 학구·통학로 안전 확인 권장")

        if infra.get("mid_cnt", 0) >= 2:
            pos_items.append(f"중학교 선택권 양호 — 반경 1.5km 내 중학교 {infra['mid_cnt']}곳 확인")

        if infra.get("academy_cnt", 0) >= 20:
            pos_items.append(f"학원가 접근 양호 — 반경 1km 내 학원 {infra['academy_cnt']}곳")

        mart = infra.get("nearest_mart")
        if mart:
            pos_items.append(f"대형마트 인접 — {mart['name']} 직선 {mart['dist_m']}m")

        if infra.get("conv_cnt", 0) >= 3:
            pos_items.append(f"생활 편의 양호 — 반경 500m 내 편의점 {infra['conv_cnt']}곳")

    if insights["total_cnt"] == 0:
        caution_items.append("최근 수집 기간 내 해당 단지 실거래 미확인 — 주변 단지 거래와 비교 필요")
    else:
        diff_pct = insights.get("diff_pct")
        if diff_pct is not None:
            label = f"전용 {insights['rep_area']:.0f}㎡대 {insights['rep_type']}"
            if diff_pct <= -3.0:
                pos_items.append(f"주변 유사 면적 대비 낮은 가격대 — {label} 평균이 주변 대비 {diff_pct:+.1f}%")
            elif diff_pct >= 10.0:
                caution_items.append(f"주변 유사 면적 대비 높은 가격대 — {label} 평균이 주변 대비 {diff_pct:+.1f}% (고가 매수 유의)")
        j_ratio = insights.get("jeonse_ratio")
        if j_ratio is not None and j_ratio >= 75.0:
            caution_items.append(f"전세가율 높음 ({j_ratio:.1f}%) — 하락기 역전세·보증금 반환 리스크 점검 권장")
        if insights["sale_cnt"] >= 5:
            pos_items.append(f"매매 거래 회전 양호 — 수집 데이터 내 매매 {insights['sale_cnt']}건 확인")
        elif insights["sale_cnt"] <= 2:
            caution_items.append(f"매매 표본 적음 ({insights['sale_cnt']}건) — 평균 가격 변동성이 커 인근 유사 단지와 교차 비교 권장")

    if not pos_items:
        pos_items.append("현재 조건에서 두드러진 수치상 강점 신호는 확인되지 않았습니다.")
    if not caution_items:
        caution_items.append("수치상 뚜렷한 유의 신호는 없으나, 실제 매수 전 현장 임장·등기부 확인이 필요합니다.")
    return pos_items, caution_items


def format_trade_df(df: pd.DataFrame, name_prefix: str = "") -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(
            columns=["No.", "아파트 이름", "거래 구분", "전용면적 (평)", "실거래가", "거래 날짜", "매물", "지도"]
        )
    out = df.sort_values(by="deal_date", ascending=False).reset_index(drop=True).copy()
    out["No."] = out.index + 1
    out["아파트명_표기"] = out["apt_name"].apply(lambda x: f"{name_prefix}{x}")
    out["전용면적_표기"] = out["area_m2"].apply(format_area_with_pyeong)
    out["실거래가_표기"] = out["price_man"].apply(format_krw_price)
    out["매물"] = out["apt_name"].apply(make_naver_search_url)
    out["지도"] = out.apply(
        lambda r: make_naver_map_url(r.get("lat"), r.get("lon"), r.get("trade_type"), r.get("apt_name")),
        axis=1,
    )
    return out[
        ["No.", "아파트명_표기", "trade_type", "전용면적_표기", "실거래가_표기", "deal_date", "매물", "지도"]
    ].rename(
        columns={
            "아파트명_표기": "아파트 이름",
            "trade_type": "거래 구분",
            "전용면적_표기": "전용면적 (평)",
            "실거래가_표기": "실거래가",
            "deal_date": "거래 날짜",
        }
    )


def style_trade_df(display_df: pd.DataFrame, role: str = "nearby"):
    if display_df.empty:
        return display_df
    try:
        def _apply_table(df_in):
            mat = []
            for i in range(len(df_in)):
                row_css = []
                if role == "target":
                    bg = "#FFF3C4" if i % 2 == 0 else "#FFE8A3"
                    for col in df_in.columns:
                        if col == "실거래가":
                            row_css.append("background-color: #FFE4E6; color: #BE123C;")
                        elif col == "아파트 이름":
                            row_css.append(f"background-color: {bg}; color: #9F1239;")
                        elif col in ("매물", "지도"):
                            row_css.append(f"background-color: {bg};")
                        else:
                            row_css.append(f"background-color: {bg}; color: #3C1E1E;")
                elif role == "selected":
                    bg = "#CCFBF1" if i % 2 == 0 else "#E6FFFA"
                    for col in df_in.columns:
                        if col == "실거래가":
                            row_css.append("background-color: #99F6E4; color: #0F766E;")
                        elif col in ("매물", "지도"):
                            row_css.append(f"background-color: {bg};")
                        else:
                            row_css.append(f"background-color: {bg}; color: #134E4A;")
                else:
                    bg = "#FFFFFF" if i % 2 == 0 else "#F5F3FF"
                    for col in df_in.columns:
                        if col == "실거래가":
                            row_css.append(f"background-color: {bg}; color: #6D28D9;")
                        elif col in ("매물", "지도"):
                            row_css.append(f"background-color: {bg};")
                        else:
                            row_css.append(f"background-color: {bg}; color: #475569;")
                mat.append(row_css)
            return pd.DataFrame(mat, index=df_in.index, columns=df_in.columns)

        return display_df.style.apply(_apply_table, axis=None)
    except Exception:
        return display_df


def render_trade_table(
    display_df: pd.DataFrame,
    height: int = 400,
    selectable: bool = False,
    key: str = None,
    role: str = "nearby",
):
    w_no = calc_col_width(display_df["No."], "No.", px_per_unit=5.9, padding=10, min_w=38, max_w=52)
    w_apt = calc_col_width(display_df["아파트 이름"], "아파트 이름", px_per_unit=6.0, padding=11, min_w=88, max_w=160)
    w_type = calc_col_width(display_df["거래 구분"], "거래 구분", px_per_unit=5.9, padding=10, min_w=58, max_w=74)
    w_area = calc_col_width(display_df["전용면적 (평)"], "전용면적 (평)", px_per_unit=6.4, padding=10, min_w=116, max_w=146)
    w_price = calc_col_width(display_df["실거래가"], "실거래가", px_per_unit=6.1, padding=10, min_w=78, max_w=110)
    w_date = calc_col_width(display_df["거래 날짜"], "거래 날짜", px_per_unit=6.0, padding=10, min_w=80, max_w=96)
    w_buy = 64
    w_map = 48

    styled_or_raw = style_trade_df(display_df, role=role)

    kwargs = dict(
        hide_index=True,
        column_config={
            "No.": st.column_config.NumberColumn("No.", width=w_no),
            "아파트 이름": st.column_config.TextColumn("아파트 이름", width=w_apt),
            "거래 구분": st.column_config.TextColumn("거래 구분", width=w_type),
            "전용면적 (평)": st.column_config.TextColumn("전용면적 (평)", width=w_area),
            "실거래가": st.column_config.TextColumn("실거래가", width=w_price),
            "거래 날짜": st.column_config.TextColumn("거래 날짜", width=w_date),
            "매물": st.column_config.LinkColumn("매물", display_text="보러가기", width=w_buy),
            "지도": st.column_config.LinkColumn("지도", display_text="지도", width=w_map),
        },
        width="stretch",
        height=height,
    )
    if selectable:
        kwargs["on_select"] = "rerun"
        kwargs["selection_mode"] = ["single-row", "single-cell"]
        kwargs["key"] = key
    return st.dataframe(styled_or_raw, **kwargs)


st.set_page_config(
    page_title="호가에 속지말자! 실거래가 시세 분석",
    page_icon="💬",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Jua&family=Noto+Sans+KR:wght@400;500;700&display=swap');

    /* 사이드바 및 >> 버튼 완전 숨김 (PC·모바일 공통) */
    section[data-testid="stSidebar"],
    [data-testid="stSidebarCollapseButton"],
    [data-testid="stExpandSidebarButton"],
    [data-testid="collapsedControl"] {
        display: none !important;
        visibility: hidden !important;
    }

    .stApp { background: linear-gradient(180deg, #D9E8F5 0%, #EAF2F9 100%) !important; color: #3C1E1E !important; font-family: 'Noto Sans KR', sans-serif; }
    header[data-testid="stHeader"] { background: transparent !important; }
    p, label, [data-testid="stCaptionContainer"], [data-testid="stMarkdownContainer"] { color: #3C1E1E !important; font-family: 'Noto Sans KR', sans-serif; }
    h2, h3 { font-family: 'Jua', 'Noto Sans KR', sans-serif !important; color: #3C1E1E !important; letter-spacing: 0.2px; font-size: 1.24rem !important; word-break: keep-all; }

    /* ================= [1] 상단 검색 바 (실거래 톡톡) ================= */
    div.st-key-panel_top_search {
        background: linear-gradient(180deg, #FEE500 0%, #FFF6BF 62%, #FFFBE0 100%) !important;
        border: 2px solid #F0D400 !important;
        border-radius: 20px !important;
        padding: 14px 18px 14px 18px !important;
        margin-bottom: 10px !important;
        box-shadow: 0 5px 14px rgba(60, 30, 30, 0.09) !important;
    }
    div.st-key-panel_top_search [data-testid="stVerticalBlock"] { gap: 0.65rem !important; }
    .top-search-hdr { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
    .top-search-sub { font-size: 0.85rem; font-weight: 700; color: #5C4444; word-break: keep-all; }
    .kakao-brand-badge {
        display: inline-block; background: #3C1E1E; color: #FEE500;
        font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.05rem;
        padding: 5px 14px; border-radius: 15px 15px 15px 4px;
        box-shadow: 0 2px 6px rgba(60, 30, 30, 0.16);
    }
    div.st-key-row_search_main div[data-testid="stTextInput"] label p {
        font-size: 0.86rem !important; font-weight: 800 !important; color: #3C1E1E !important;
    }
    div.st-key-row_search_main input {
        background-color: #FFFFFF !important; color: #3C1E1E !important;
        border: 2px solid #EED65A !important; border-radius: 12px !important;
        font-weight: 600 !important; font-size: 0.96rem !important;
        min-height: 2.7rem !important; height: 2.7rem !important;
    }
    div.st-key-row_search_main input:focus {
        border-color: #3C1E1E !important; box-shadow: 0 0 0 2px rgba(60, 30, 30, 0.12) !important;
    }
    div.st-key-row_search_main button[kind="primary"],
    div.st-key-row_search_main button[data-testid="stBaseButton-primary"] {
        background-color: #3C1E1E !important; color: #FEE500 !important; border: none !important;
        border-radius: 12px !important; min-height: 2.7rem !important; height: 2.7rem !important;
        padding: 0 1.1rem !important; width: 100% !important; white-space: nowrap !important;
        box-shadow: 0 3px 8px rgba(60, 30, 30, 0.22) !important;
    }
    div.st-key-row_search_main button[kind="primary"]:hover,
    div.st-key-row_search_main button[data-testid="stBaseButton-primary"]:hover {
        background-color: #552B2B !important;
    }
    div.st-key-row_search_main button[kind="primary"] p,
    div.st-key-row_search_main button[data-testid="stBaseButton-primary"] p {
        color: #FEE500 !important; font-weight: 800 !important; font-size: 0.96rem !important;
        white-space: nowrap !important; margin: 0 !important;
    }
    div.st-key-row_search_radius [data-testid="stSlider"] label p {
        font-size: 0.85rem !important; font-weight: 800 !important; color: #3C1E1E !important;
    }
    .radius-chip {
        display: inline-flex; align-items: center; justify-content: center; width: 100%;
        background: rgba(255, 255, 255, 0.88); border: 1.5px solid #EED65A;
        color: #3C1E1E; border-radius: 12px; padding: 8px 10px;
        font-size: 0.82rem; font-weight: 800; white-space: nowrap;
    }

    /* ================= [2] 상단 상시 노출 · 가독성 강화 필터 카드 ================= */
    div.st-key-panel_top_filters {
        background: #FFFFFF !important;
        border: 2px solid #EED65A !important;
        border-radius: 20px !important;
        padding: 15px 18px 16px 18px !important;
        margin-bottom: 12px !important;
        box-shadow: 0 4px 14px rgba(60, 30, 30, 0.06) !important;
    }
    div.st-key-panel_top_filters [data-testid="stVerticalBlock"] { gap: 0.65rem !important; }
    .flt-head-wrap { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .flt-head-title {
        font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.12rem; color: #3C1E1E;
    }
    .flt-head-status {
        display: inline-block; background: #FFF6BF; border: 1px solid #F0D400;
        color: #5C4444; font-size: 0.78rem; font-weight: 700;
        padding: 3px 10px; border-radius: 999px;
    }
    .flt-head-status.is-active {
        background: #FFE4E6; border-color: #FDA4AF; color: #9F1239;
    }
    hr.flt-div {
        margin: 2px 0 !important;
        border: none !important;
        border-top: 1px solid #EFECE2 !important;
    }
    .flt-row-label {
        display: inline-flex; align-items: center; gap: 5px;
        font-size: 0.9rem; font-weight: 800; color: #3C1E1E;
        line-height: 1.35; padding: 4px 0; white-space: nowrap;
    }

    /* 알약 버튼 크기·여백 확대 & 글씨 잘림 방지 & 선택/미선택 선명 대비 */
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] {
        display: flex !important;
        flex-wrap: wrap !important;
        gap: 8px !important;
        align-items: center !important;
        padding: 2px 0 !important;
    }
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button {
        min-height: 2.35rem !important;
        height: auto !important;
        padding: 0.38rem 1rem !important;
        border-radius: 999px !important;
        white-space: nowrap !important;
        overflow: visible !important;
        line-height: 1.35 !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        transition: all 0.14s ease !important;
    }
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button p,
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button span {
        font-size: 0.88rem !important;
        font-weight: 700 !important;
        line-height: 1.35 !important;
        white-space: nowrap !important;
        margin: 0 !important;
    }
    /* 선택됨 (진한 카카오 브라운 배경 + 노랑 글씨) */
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[data-testid="stBaseButton-pillsActive"],
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[kind="pillsActive"],
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[aria-pressed="true"] {
        background-color: #3C1E1E !important;
        border: 2px solid #3C1E1E !important;
        color: #FEE500 !important;
        box-shadow: 0 2px 6px rgba(60, 30, 30, 0.2) !important;
    }
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[data-testid="stBaseButton-pillsActive"] p,
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[kind="pillsActive"] p,
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[aria-pressed="true"] p {
        color: #FEE500 !important;
    }
    /* 미선택 (부드러운 흰색/연회색 배경 + 회색 글씨) */
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[data-testid="stBaseButton-pills"],
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[kind="pills"],
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[aria-pressed="false"] {
        background-color: #F8FAFC !important;
        border: 1.5px solid #CBD5E1 !important;
        color: #475569 !important;
    }
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[data-testid="stBaseButton-pills"] p,
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[kind="pills"] p,
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button[aria-pressed="false"] p {
        color: #475569 !important;
    }
    div.st-key-panel_top_filters [data-testid="stButtonGroup"] button:hover {
        border-color: #3C1E1E !important;
        transform: translateY(-1px);
    }

    /* 초기화 버튼 */
    div.st-key-btn_wrap_reset button {
        background: #FFF6BF !important; color: #3C1E1E !important;
        border: 1.5px solid #D9C455 !important; border-radius: 999px !important;
        min-height: 2.2rem !important; height: 2.2rem !important;
        padding: 0 0.9rem !important; width: 100% !important; white-space: nowrap !important;
    }
    div.st-key-btn_wrap_reset button:hover { background: #FEE500 !important; border-color: #3C1E1E !important; }
    div.st-key-btn_wrap_reset button p {
        color: #3C1E1E !important; font-size: 0.84rem !important; font-weight: 800 !important;
        white-space: nowrap !important; margin: 0 !important;
    }

    /* 체크박스 폴백 시 가로 정렬 유지 */
    div.st-key-row_trade_types [data-testid="stHorizontalBlock"],
    div.st-key-row_areas [data-testid="stHorizontalBlock"] {
        display: flex !important; flex-direction: row !important; flex-wrap: wrap !important; gap: 0.25rem 0.9rem !important;
    }
    div.st-key-row_trade_types [data-testid="stHorizontalBlock"] > div,
    div.st-key-row_areas [data-testid="stHorizontalBlock"] > div {
        width: auto !important; min-width: fit-content !important; flex: 0 0 auto !important;
    }

    /* 가격 슬라이더 독립 서브 카드 (마이너스 여백 완전 제거 + 손잡이 라벨 전용 공간 확보) */
    div.st-key-box_sale_filter,
    div.st-key-box_dep_filter {
        background: #FFFDF3 !important;
        border: 1.5px solid #F1DF82 !important;
        border-radius: 14px !important;
        padding: 12px 16px 12px 16px !important;
    }
    div.st-key-box_sale_filter [data-testid="stVerticalBlock"],
    div.st-key-box_dep_filter [data-testid="stVerticalBlock"] {
        gap: 0.2rem !important;
    }
    .flt-price-hdr {
        display: flex; justify-content: space-between; align-items: center; gap: 8px;
        margin: 0 0 24px 0 !important;
        padding: 0 0 8px 0 !important;
        border-bottom: 1px dashed #EBD98A;
        font-size: 0.92rem; font-weight: 800; color: #3C1E1E;
        line-height: 1.3;
    }
    .flt-price-badge {
        display: inline-block;
        background: #DCFCE7; border: 1px solid #86EFAC;
        color: #166534; font-weight: 800; font-size: 0.82rem;
        padding: 2px 10px; border-radius: 999px; white-space: nowrap;
    }
    .flt-price-badge.is-filtered {
        background: #3C1E1E; border-color: #3C1E1E; color: #FEE500;
    }
    div.st-key-box_sale_filter [data-testid="stSlider"],
    div.st-key-box_dep_filter [data-testid="stSlider"] {
        padding-top: 6px !important;
        padding-bottom: 2px !important;
    }
    .flt-ticks {
        display: flex; justify-content: space-between; font-size: 0.72rem;
        color: #6B5353; font-weight: 600; margin: 4px 2px 0 2px !important;
        line-height: 1.2;
    }

    .kakao-title-wrap { margin: 0.1rem 0 0.55rem 0; }
    .kakao-title-bubble {
        display: inline-block; background: #FEE500; color: #3C1E1E;
        font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: clamp(1.12rem, 2.2vw, 1.82rem);
        line-height: 1.32; padding: 10px 18px; border-radius: 22px 22px 22px 6px;
        border: 2px solid #F0D400; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.1);
        word-break: keep-all;
    }
    .kakao-caption-bubble {
        display: inline-block; background: #FFFFFF; color: #3C1E1E; font-size: 0.86rem;
        padding: 7px 14px; border-radius: 14px 14px 14px 4px;
        box-shadow: 0 2px 8px rgba(60, 30, 30, 0.07); margin-bottom: 0.65rem; word-break: keep-all;
    }

    .role-legend-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 2px 0 8px 0; }
    .role-chip-target {
        display: inline-flex; align-items: center; gap: 4px;
        background: #FFE4E6; color: #9F1239; border: 1.5px solid #E11D48;
        border-radius: 999px; padding: 3px 10px; font-size: 0.76rem; font-weight: 700;
    }
    .role-chip-nearby {
        display: inline-flex; align-items: center; gap: 4px;
        background: #EDE9FE; color: #5B21B6; border: 1.5px solid #8B5CF6;
        border-radius: 999px; padding: 3px 10px; font-size: 0.76rem; font-weight: 700;
    }
    .role-chip-selected {
        display: inline-flex; align-items: center; gap: 4px;
        background: #CCFBF1; color: #0F766E; border: 1.5px solid #0D9488;
        border-radius: 999px; padding: 3px 10px; font-size: 0.76rem; font-weight: 700;
    }

    .panel-quick-links { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 6px 0; }
    .pq-pill {
        display: inline-block; background: #FFFFFF; color: #3C1E1E !important;
        text-decoration: none !important; font-size: 0.75rem; font-weight: 800;
        padding: 3px 10px; border-radius: 999px; border: 1.5px solid #3C1E1E;
    }
    .pq-pill:hover { background: #FEE500; }

    div.st-key-panel_target {
        background: linear-gradient(180deg, #FFF7ED 0%, #FFFBEB 100%) !important;
        border: 3px solid #E11D48 !important; border-radius: 20px !important;
        padding: 12px 11px 10px 11px !important; box-shadow: 0 8px 22px rgba(225, 29, 72, 0.16) !important;
    }
    div.st-key-panel_target div[data-testid="stMetric"] {
        background: #FFFFFF !important; border: 2px solid #FB7185 !important;
        border-left: 7px solid #E11D48 !important; box-shadow: 0 4px 12px rgba(225, 29, 72, 0.12) !important;
    }
    div.st-key-panel_target div[data-testid="stMetricValue"] { color: #BE123C !important; }
    div.st-key-panel_target div[data-testid="stDataFrame"] { border: 2.5px solid #E11D48 !important; }

    div.st-key-panel_nearby {
        background: linear-gradient(180deg, #F8F7FC 0%, #F3F0FF 100%) !important;
        border: 2px solid #C4B5FD !important; border-radius: 20px !important;
        padding: 12px 11px 10px 11px !important; box-shadow: 0 5px 14px rgba(109, 40, 217, 0.08) !important;
    }
    div.st-key-panel_nearby div[data-testid="stMetric"] {
        background: #FFFFFF !important; border: 1.5px solid #DDD6FE !important;
        border-left: 6px solid #7C3AED !important; box-shadow: 0 3px 10px rgba(109, 40, 217, 0.07) !important;
    }
    div.st-key-panel_nearby div[data-testid="stMetricValue"] { color: #5B21B6 !important; }
    div.st-key-panel_nearby div[data-testid="stDataFrame"] { border: 2px solid #A78BFA !important; }

    div.st-key-panel_selected {
        background: linear-gradient(180deg, #F0FDFA 0%, #ECFDF5 100%) !important;
        border: 2.5px solid #0D9488 !important; border-radius: 20px !important;
        padding: 12px 11px 10px 11px !important; box-shadow: 0 6px 16px rgba(13, 148, 136, 0.12) !important;
    }
    div.st-key-panel_selected div[data-testid="stMetric"] {
        background: #FFFFFF !important; border: 2px solid #5EEAD4 !important; border-left: 7px solid #0D9488 !important;
    }
    div.st-key-panel_selected div[data-testid="stMetricValue"] { color: #0F766E !important; }
    div.st-key-panel_selected div[data-testid="stDataFrame"] { border: 2px solid #0D9488 !important; }

    .panel-hdr-target {
        display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
        background: #E11D48; color: #FFFFFF; padding: 9px 13px; border-radius: 13px; margin-bottom: 6px;
        box-shadow: 0 3px 10px rgba(225, 29, 72, 0.25);
    }
    .panel-pill-target { background: #FEE500; color: #3C1E1E; font-size: 0.72rem; font-weight: 800; padding: 2px 8px; border-radius: 999px; }
    .panel-hdr-nearby {
        display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
        background: #EDE9FE; color: #4C1D95; border: 1px solid #C4B5FD;
        padding: 9px 13px; border-radius: 13px; margin-bottom: 6px;
    }
    .panel-pill-nearby { background: #7C3AED; color: #FFFFFF; font-size: 0.72rem; font-weight: 800; padding: 2px 8px; border-radius: 999px; }
    .panel-hdr-selected {
        display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
        background: #0D9488; color: #FFFFFF; padding: 9px 13px; border-radius: 13px; margin-bottom: 6px;
    }
    .panel-pill-selected { background: #CCFBF1; color: #115E59; font-size: 0.72rem; font-weight: 800; padding: 2px 8px; border-radius: 999px; }
    .panel-hdr-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.05rem; letter-spacing: 0.2px; word-break: keep-all; }

    .target-section-badge {
        display: inline-block; background: #E11D48; color: #FFFFFF;
        font-size: 0.74rem; font-weight: 800; padding: 3px 10px; border-radius: 999px; margin-bottom: 2px;
    }

    .lp-quick-meta { display: flex; flex-wrap: wrap; justify-content: center; gap: 5px; margin: -6px 0 8px 0; }
    .qm-sale, .qm-jeonse, .qm-wolse { font-size: 0.72rem; font-weight: 700; padding: 2px 8px; border-radius: 999px; }
    .qm-sale { background: #FFE4E6; color: #BE123C; border: 1px solid #FDA4AF; }
    .qm-jeonse { background: #FEF9C3; color: #854D0E; border: 1px solid #FDE047; }
    .qm-wolse { background: #EDE9FE; color: #5B21B6; border: 1px solid #C4B5FD; }

    .lp-guide-banner {
        background: #FFF6BF; border: 2.5px solid #3C1E1E; border-radius: 22px 22px 22px 6px;
        padding: 16px 20px; margin: 4px 0 14px 0; box-shadow: 0 6px 18px rgba(60, 30, 30, 0.12);
    }
    .lp-guide-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.22rem; color: #3C1E1E; margin-bottom: 6px; word-break: keep-all; }
    .lp-guide-badges { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 10px 0; }
    .lp-guide-badge { display: inline-block; background: #3C1E1E; color: #FEE500; font-size: 0.8rem; font-weight: 700; padding: 4px 11px; border-radius: 999px; }
    .lp-guide-desc { font-size: 0.91rem; color: #3C1E1E; line-height: 1.5; margin-bottom: 10px; word-break: keep-all; }
    .lp-guide-steps { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; }
    .lp-guide-step { background: #FFFFFF; border: 1.5px solid #EAB308; border-radius: 14px; padding: 10px 13px; font-size: 0.86rem; color: #3C1E1E; line-height: 1.45; word-break: keep-all; }

    .lp-hero {
        background: linear-gradient(135deg, #FFFFFF 0%, #FFFBE0 100%);
        border: 2.5px solid #FEE500; border-radius: 22px; padding: 20px 22px;
        box-shadow: 0 8px 22px rgba(60, 30, 30, 0.09); margin: 4px 0 14px 0;
    }
    .lp-chip { display: inline-block; background: #3C1E1E; color: #FEE500; font-size: 0.76rem; font-weight: 700; padding: 4px 11px; border-radius: 999px; margin-bottom: 8px; }
    .lp-hero-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: clamp(1.32rem, 2.5vw, 2.1rem); color: #3C1E1E; line-height: 1.3; margin-bottom: 8px; word-break: keep-all; }
    .lp-hero-hl { background: linear-gradient(180deg, transparent 58%, #FEE500 58%); padding: 0 3px; }
    .lp-hero-sub { font-size: 0.93rem; color: #523939; line-height: 1.55; margin-bottom: 10px; word-break: keep-all; }
    .lp-cta-hint { display: inline-block; background: #FFF6BF; border: 1.5px solid #EAB308; color: #3C1E1E; font-weight: 700; font-size: 0.84rem; padding: 7px 13px; border-radius: 14px; word-break: keep-all; }
    .lp-stats-strip {
        display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
        background: #3C1E1E; color: #FEE500; border-radius: 16px;
        padding: 10px 15px; margin: 10px 0 14px 0;
        font-size: 0.85rem; font-weight: 700; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.14);
    }
    .lp-stats-pill { background: rgba(254, 229, 0, 0.16); border: 1px solid rgba(254, 229, 0, 0.45); color: #FFFDF0; padding: 3px 9px; border-radius: 999px; font-size: 0.8rem; }
    .lp-section-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.2rem; color: #3C1E1E; margin: 12px 0 8px 0; word-break: keep-all; }
    .lp-step-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 11px; margin-bottom: 12px; }
    .lp-step-card { background: #FFFFFF; border: 2px solid #E5EEF6; border-radius: 18px; padding: 14px 16px; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.06); }
    .lp-step-num { display: inline-block; background: #FEE500; color: #3C1E1E; font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 0.78rem; padding: 3px 10px; border-radius: 999px; margin-bottom: 6px; }
    .lp-step-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.05rem; color: #3C1E1E; margin-bottom: 4px; word-break: keep-all; }
    .lp-step-desc { font-size: 0.86rem; color: #5C4444; line-height: 1.48; word-break: keep-all; }
    .lp-benefit-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 11px; margin-bottom: 12px; }
    .lp-benefit-card { background: #FFFFFF; border-left: 6px solid #FEE500; border-radius: 18px; padding: 14px 16px; box-shadow: 0 4px 14px rgba(60, 30, 30, 0.07); }
    .lp-benefit-card.is-blue { border-left-color: #1D4ED8; }
    .lp-benefit-card.is-green { border-left-color: #03C75A; }
    .lp-benefit-card.is-purple { border-left-color: #9333EA; }
    .lp-benefit-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.05rem; color: #3C1E1E; margin-bottom: 4px; word-break: keep-all; }
    .lp-benefit-desc { font-size: 0.86rem; color: #523939; line-height: 1.5; word-break: keep-all; }
    .lp-target-box { background: #FFF6BF; border: 2px dashed #EAB308; border-radius: 18px; padding: 14px 16px; margin: 6px 0 12px 0; }
    .lp-target-tags { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 8px; }
    .lp-target-tag { background: #FFFFFF; color: #3C1E1E; border: 1.5px solid #3C1E1E; border-radius: 999px; padding: 5px 11px; font-size: 0.8rem; font-weight: 700; }

    div.st-key-panel_quick_try button[kind="secondary"],
    div.st-key-panel_quick_try button[data-testid="stBaseButton-secondary"] {
        background: #FFFFFF !important; border: 2px solid #3C1E1E !important;
        border-radius: 999px !important; box-shadow: 0 3px 8px rgba(60, 30, 30, 0.1) !important;
        width: 100% !important; transition: all 0.15s ease;
    }
    div.st-key-panel_quick_try button[kind="secondary"]:hover,
    div.st-key-panel_quick_try button[data-testid="stBaseButton-secondary"]:hover {
        background: #FEE500 !important; transform: translateY(-1px);
    }
    div.st-key-panel_quick_try button[kind="secondary"] p,
    div.st-key-panel_quick_try button[data-testid="stBaseButton-secondary"] p {
        color: #3C1E1E !important; font-weight: 700 !important; font-size: 0.86rem !important;
    }

    div[data-testid="stMetric"] {
        background: #FFFFFF !important; border: 2px solid #FFF099 !important; border-radius: 18px !important;
        padding: 12px 14px !important; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.07) !important; margin-bottom: 0.5rem !important;
    }
    div[data-testid="stMetricLabel"] p { color: #6B5353 !important; font-weight: 500 !important; font-size: 0.82rem !important; }
    div[data-testid="stMetricValue"] { color: #3C1E1E !important; font-family: 'Jua', 'Noto Sans KR', sans-serif !important; font-size: clamp(1.15rem, 1.65vw, 1.6rem) !important; }
    div[data-testid="stDataFrame"] {
        background: #FFFFFF !important; border-radius: 16px !important; border: 2px solid #FFFFFF !important;
        box-shadow: 0 4px 14px rgba(60, 30, 30, 0.08) !important; overflow: hidden !important;
    }
    iframe[title="streamlit_folium.st_folium"] {
        border-radius: 18px !important; border: 3px solid #FFFFFF !important; box-shadow: 0 6px 18px rgba(60, 30, 30, 0.12) !important;
    }
    div[data-testid="stAlert"] {
        background: #FFFFFF !important; color: #3C1E1E !important; border: 2px solid #FEE500 !important;
        border-radius: 14px !important; box-shadow: 0 2px 8px rgba(60, 30, 30, 0.06) !important;
    }

    .kakao-infra-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 9px; margin: 6px 0 12px 0; }
    .kakao-infra-card {
        background: rgba(255, 255, 255, 0.92); border: 1.5px solid #E5EEF6;
        border-radius: 14px; padding: 9px 12px; box-shadow: 0 2px 6px rgba(60, 30, 30, 0.04);
    }
    .kakao-infra-label { display: flex; align-items: center; gap: 5px; font-size: 0.77rem; color: #6B5353; font-weight: 700; margin-bottom: 2px; }
    .kakao-dot { display: inline-block; width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; }
    .kakao-infra-val { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 0.98rem; color: #3C1E1E; line-height: 1.25; }
    .kakao-infra-sub { font-size: 0.75rem; color: #6B5353; margin-top: 2px; line-height: 1.3; }

    .kakao-pos-bubble {
        background: #FFF6BF; border: 2px solid #FEE500; border-radius: 20px 20px 20px 6px;
        padding: 14px 18px; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.07); height: 100%;
    }
    .kakao-caution-bubble {
        background: #F4F6F9; border: 2px solid #CBD5E1; border-radius: 20px 20px 6px 20px;
        padding: 14px 18px; box-shadow: 0 4px 12px rgba(60, 30, 30, 0.05); height: 100%;
    }
    .kakao-bubble-title { font-family: 'Jua', 'Noto Sans KR', sans-serif; font-size: 1.05rem; color: #3C1E1E; margin-bottom: 8px; }
    .kakao-pos-bubble ul, .kakao-caution-bubble ul { margin: 0; padding-left: 18px; }
    .kakao-pos-bubble li, .kakao-caution-bubble li { font-size: 0.9rem; color: #3C1E1E; margin-bottom: 6px; line-height: 1.45; word-break: keep-all; }

    .kakao-link-row { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 12px 0; }
    .kakao-link-pill {
        display: inline-block; background: #FFFFFF; color: #3C1E1E !important; text-decoration: none !important;
        font-size: 0.86rem; font-weight: 700; padding: 8px 13px; border-radius: 999px;
        border: 2px solid #3C1E1E; box-shadow: 0 2px 6px rgba(60, 30, 30, 0.08);
    }
    .kakao-link-pill:hover { background: #FEE500; }

    .kakao-disclaimer {
        background: rgba(255, 255, 255, 0.72); border: 1px dashed rgba(60, 30, 30, 0.25);
        border-radius: 12px; padding: 10px 14px; font-size: 0.78rem; color: #5C4444; line-height: 1.5; margin-top: 8px; word-break: keep-all;
    }

    .block-container {
        padding-top: 1.1rem !important;
        padding-left: 1.2rem !important;
        padding-right: 1.2rem !important;
        max-width: 1480px !important;
    }

    /* 모바일에서도 입력칸 바로 옆 [시세 조회] 및 필터 헤더 [초기화] 위치 유지 */
    @media (max-width: 768px) {
        .block-container { padding-top: 0.85rem !important; padding-left: 0.65rem !important; padding-right: 0.65rem !important; }
        div.st-key-panel_top_search { padding: 11px 11px 11px 11px !important; }
        div.st-key-panel_top_filters { padding: 12px 12px 13px 12px !important; }

        div.st-key-row_search_main [data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: row !important;
            flex-wrap: nowrap !important;
            align-items: flex-end !important;
            gap: 8px !important;
        }
        div.st-key-row_search_main [data-testid="stHorizontalBlock"] > div:first-child {
            flex: 1 1 auto !important;
            min-width: 0 !important;
            width: auto !important;
        }
        div.st-key-row_search_main [data-testid="stHorizontalBlock"] > div:last-child {
            flex: 0 0 100px !important;
            min-width: 100px !important;
            width: 100px !important;
        }
        div.st-key-row_search_main button[kind="primary"] {
            padding: 0 0.55rem !important;
        }
        div.st-key-row_search_radius [data-testid="stHorizontalBlock"] > div:last-child {
            display: none !important;
        }

        div.st-key-row_flt_head [data-testid="stHorizontalBlock"] {
            display: flex !important;
            flex-direction: row !important;
            flex-wrap: nowrap !important;
            align-items: center !important;
            justify-content: space-between !important;
            gap: 8px !important;
        }
        div.st-key-row_flt_head [data-testid="stHorizontalBlock"] > div:first-child {
            flex: 1 1 auto !important;
            min-width: 0 !important;
            width: auto !important;
        }
        div.st-key-row_flt_head [data-testid="stHorizontalBlock"] > div:last-child {
            flex: 0 0 92px !important;
            min-width: 92px !important;
            width: 92px !important;
        }

        div.st-key-panel_top_filters [data-testid="stButtonGroup"] button {
            padding: 0.35rem 0.78rem !important;
            min-height: 2.2rem !important;
        }
        div.st-key-panel_top_filters [data-testid="stButtonGroup"] button p,
        div.st-key-panel_top_filters [data-testid="stButtonGroup"] button span {
            font-size: 0.84rem !important;
        }
        div.st-key-box_sale_filter,
        div.st-key-box_dep_filter {
            padding: 11px 13px 11px 13px !important;
        }

        .kakao-title-bubble { padding: 10px 14px; font-size: 1.08rem; }
        .lp-step-grid, .lp-benefit-grid, .lp-guide-steps { grid-template-columns: 1fr; }
        .kakao-infra-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# 이전 세션의 구버전 키 정리
st.session_state.pop("filter_sale_range", None)
st.session_state.pop("filter_dep_range", None)

st.session_state.setdefault("searched", False)
st.session_state.setdefault("search_address_input", "")
st.session_state.setdefault("filter_reset_ver", 0)

# [상단 메인 제목]
st.markdown(
    '<div class="kakao-title-wrap"><div class="kakao-title-bubble">'
    '💬 호가에 속지말자! 실거래가만 알면 시세가 보인다!'
    '</div></div>',
    unsafe_allow_html=True,
)

empty_search_clicked = False

# [1. 상단 검색 바] 아파트명 입력칸 바로 옆 [시세 조회] + 바로 밑 [검색 반경 (km)]
with st.container(key="panel_top_search"):
    st.markdown(
        '<div class="top-search-hdr">'
        '<span class="kakao-brand-badge">💛 실거래 톡톡</span>'
        '<span class="top-search-sub">모바일·PC 어디서나 한 화면에서 바로 검색하세요!</span>'
        '</div>',
        unsafe_allow_html=True,
    )
    with st.container(key="row_search_main"):
        s_c1, s_c2 = st.columns([4.2, 1.1], vertical_alignment="bottom")
        with s_c1:
            address = st.text_input(
                "기준 주소 또는 아파트명 입력",
                placeholder="예: 더샵인천스카이타워1단지, 도화동 1011",
                key="search_address_input",
            )
        with s_c2:
            if st.button("🔍 시세 조회", type="primary"):
                if address and address.strip():
                    st.session_state.searched = True
                else:
                    st.session_state.searched = False
                    empty_search_clicked = True

    with st.container(key="row_search_radius"):
        rad_c1, rad_c2 = st.columns([4.2, 1.1], vertical_alignment="center")
        with rad_c1:
            radius_km = st.slider(
                "📏 검색 반경 (km)",
                1.0,
                5.0,
                2.0,
                0.5,
                format="%.1f km",
            )
        with rad_c2:
            st.markdown(
                f'<div class="radius-chip">반경 {radius_km:g}km 조회</div>',
                unsafe_allow_html=True,
            )

# [2. 상단 상시 노출 · 가독성 강화 필터 카드] (라벨·도형 분리 + 가격 슬라이더 독립 카드)
ver = st.session_state["filter_reset_ver"]

with st.container(key="panel_top_filters"):
    with st.container(key="row_flt_head"):
        fh_c1, fh_c2 = st.columns([4.2, 1.1], vertical_alignment="center")
        with fh_c1:
            flt_hdr_slot = st.empty()
        with fh_c2:
            with st.container(key="btn_wrap_reset"):
                st.button("↺ 초기화", on_click=_reset_all_filters, key="btn_reset_all")

    st.markdown('<hr class="flt-div">', unsafe_allow_html=True)

    # Row 1: 거래 구분 (왼쪽 라벨 / 오른쪽 넉넉한 알약 버튼)
    ft_c1, ft_c2 = st.columns([0.95, 5.25], vertical_alignment="center")
    with ft_c1:
        st.markdown('<div class="flt-row-label">📌 거래 구분</div>', unsafe_allow_html=True)
    with ft_c2:
        if hasattr(st, "pills"):
            raw_types = st.pills(
                "거래 구분",
                TRADE_TYPES,
                default=TRADE_TYPES,
                selection_mode="multi",
                key=f"pills_type_{ver}",
                label_visibility="collapsed",
            )
            active_types = (
                list(raw_types)
                if isinstance(raw_types, (list, tuple))
                else ([raw_types] if raw_types else [])
            )
        else:
            with st.container(key="row_trade_types"):
                t_cols = st.columns(len(TRADE_TYPES))
                active_types = [
                    t for i, t in enumerate(TRADE_TYPES)
                    if t_cols[i].checkbox(t, value=True, key=f"chk_type_{t}_{ver}")
                ]

    st.markdown('<hr class="flt-div">', unsafe_allow_html=True)

    # Row 2: 전용 면적 (왼쪽 라벨 / 오른쪽 넉넉한 알약 버튼)
    fa_c1, fa_c2 = st.columns([0.95, 5.25], vertical_alignment="center")
    with fa_c1:
        st.markdown('<div class="flt-row-label">📐 전용 면적</div>', unsafe_allow_html=True)
    with fa_c2:
        if hasattr(st, "pills"):
            raw_areas = st.pills(
                "전용 면적",
                AREA_GROUPS,
                default=AREA_GROUPS,
                selection_mode="multi",
                key=f"pills_area_{ver}",
                label_visibility="collapsed",
            )
            active_areas = (
                list(raw_areas)
                if isinstance(raw_areas, (list, tuple))
                else ([raw_areas] if raw_areas else [])
            )
        else:
            with st.container(key="row_areas"):
                a_cols = st.columns(len(AREA_GROUPS))
                active_areas = [
                    a for i, a in enumerate(AREA_GROUPS)
                    if a_cols[i].checkbox(a, value=True, key=f"chk_area_{a}_{ver}")
                ]

    st.markdown('<hr class="flt-div">', unsafe_allow_html=True)

    # Row 3: 매매가 / 보증금 독립 서브 카드 (손잡이 최소·최대 라벨 겹침 방지 여백)
    p_c1, p_c2 = st.columns(2, gap="medium")
    with p_c1:
        with st.container(key="box_sale_filter"):
            sale_header_slot = st.empty()
            sale_raw = st.select_slider(
                "매매가 범위",
                options=SALE_STEPS,
                value=(SALE_STEPS[0], SALE_STEPS[-1]),
                format_func=format_price_step,
                key=f"sale_slider_{ver}",
                label_visibility="collapsed",
            )
            sale_range = normalize_range(sale_raw, SALE_STEPS)
            sale_is_filtered = sale_range != (SALE_STEPS[0], SALE_STEPS[-1])
            sale_cur_text = format_range_label("매매가", sale_range, SALE_STEPS).replace("매매가 ", "")
            sale_cls = "flt-price-badge is-filtered" if sale_is_filtered else "flt-price-badge"
            sale_header_slot.markdown(
                f'<div class="flt-price-hdr"><span>💰 매매가</span>'
                f'<span class="{sale_cls}">{html.escape(sale_cur_text)}</span></div>',
                unsafe_allow_html=True,
            )
            st.markdown(
                '<div class="flt-ticks"><span>최소</span><span>2.5억</span><span>5억</span><span>9억</span><span>최대</span></div>',
                unsafe_allow_html=True,
            )

    with p_c2:
        with st.container(key="box_dep_filter"):
            dep_header_slot = st.empty()
            dep_raw = st.select_slider(
                "보증금 범위",
                options=DEPOSIT_STEPS,
                value=(DEPOSIT_STEPS[0], DEPOSIT_STEPS[-1]),
                format_func=format_price_step,
                key=f"dep_slider_{ver}",
                label_visibility="collapsed",
            )
            dep_range = normalize_range(dep_raw, DEPOSIT_STEPS)
            dep_is_filtered = dep_range != (DEPOSIT_STEPS[0], DEPOSIT_STEPS[-1])
            dep_cur_text = format_range_label("보증금", dep_range, DEPOSIT_STEPS).replace("보증금 ", "")
            dep_cls = "flt-price-badge is-filtered" if dep_is_filtered else "flt-price-badge"
            dep_header_slot.markdown(
                f'<div class="flt-price-hdr"><span>🔑 보증금 (전·월세)</span>'
                f'<span class="{dep_cls}">{html.escape(dep_cur_text)}</span></div>',
                unsafe_allow_html=True,
            )
            st.markdown(
                '<div class="flt-ticks"><span>최소</span><span>7천만</span><span>3억</span><span>7억</span><span>최대</span></div>',
                unsafe_allow_html=True,
            )

sale_badge = format_range_label("매매가", sale_range, SALE_STEPS)
dep_badge = format_range_label("보증금", dep_range, DEPOSIT_STEPS)
price_filter_changed = sale_is_filtered or dep_is_filtered
type_changed = len(active_types) != len(TRADE_TYPES)
area_changed = len(active_areas) != len(AREA_GROUPS)
other_filter_changed = type_changed or area_changed

changed_cnt = sum([type_changed, area_changed, sale_is_filtered, dep_is_filtered])
if changed_cnt > 0:
    flt_hdr_slot.markdown(
        f'<div class="flt-head-wrap">'
        f'<span class="flt-head-title">🎛️ 조건 필터</span>'
        f'<span class="flt-head-status is-active">필터 {changed_cnt}개 적용 중</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
else:
    flt_hdr_slot.markdown(
        '<div class="flt-head-wrap">'
        '<span class="flt-head-title">🎛️ 조건 필터</span>'
        '<span class="flt-head-status">전체 조건 표시 중 · 버튼을 눌러 켜고 끌 수 있어요</span>'
        '</div>',
        unsafe_allow_html=True,
    )

if st.session_state.searched and address and address.strip():
    coord = geocode_address(address.strip())
    if not coord:
        st.warning(
            "입력하신 주소나 단지명을 찾지 못했어요. "
            "띄어쓰기·오타를 확인하거나 도로명·지번 주소(예: 도화동 1011)로 다시 입력한 뒤 [시세 조회]를 눌러주세요."
        )
        st.stop()

    center_lat, center_lon, matched_label, target_name, is_addr = coord
    filter_hint = ""
    if price_filter_changed:
        filter_hint = f' &nbsp;|&nbsp; 💰 <b>{html.escape(sale_badge)} · {html.escape(dep_badge)}</b>'

    st.markdown(
        f'<div class="kakao-caption-bubble">📍 검색 기준 위치: <b>{html.escape(matched_label)}</b>{filter_hint}</div>',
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

    base_filtered["is_target"] = get_target_mask(base_filtered, target_name, is_addr)
    target_all_df = base_filtered[base_filtered["is_target"]].copy()
    nearby_all_df = base_filtered[~base_filtered["is_target"]].copy()

    filtered = base_filtered.copy()
    filtered = filtered[filtered["trade_type"].isin(active_types)] if active_types else filtered.iloc[0:0]
    filtered = filtered[filtered["면적구간"].isin(active_areas)] if active_areas else filtered.iloc[0:0]
    filtered = apply_price_filter(filtered, sale_range, dep_range)

    target_df = filtered[filtered["is_target"]].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)
    nearby_df = filtered[~filtered["is_target"]].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)

    nearby_map_df = pd.DataFrame()
    if not nearby_df.empty:
        tmp_map = nearby_df.dropna(subset=["lat", "lon"]).copy()
        tmp_map["_lat_r"] = tmp_map["lat"].round(4)
        tmp_map["_lon_r"] = tmp_map["lon"].round(4)
        nearby_map_df = tmp_map.groupby(["apt_name", "_lat_r", "_lon_r"], as_index=False).agg(
            lat=("lat", "first"),
            lon=("lon", "first"),
            cnt=("price_man", "count"),
            avg_price=("price_man", "mean"),
            latest_date=("deal_date", "max"),
            dist_km=("거리(km)", "min"),
        )

    st.subheader(f"🗺️ 반경 {radius_km:g}km 지도 (총 {len(filtered)}건 · 주변 {len(nearby_map_df)}개 단지)")
    st.markdown(
        '<div class="role-legend-bar">'
        '<span class="role-chip-target">★ 빨강·노랑 = 내 검색 아파트 (핵심)</span>'
        '<span class="role-chip-nearby">● 보라색 = 주변 비교 단지</span>'
        '<span class="role-chip-selected">● 청록색 = 표에서 클릭한 선택 단지</span>'
        '</div>',
        unsafe_allow_html=True,
    )

    zoom_level = 14 if radius_km <= 2.5 else 13
    m = folium.Map(location=[center_lat, center_lon], zoom_start=zoom_level, tiles=None, scrollWheelZoom=False)
    folium.TileLayer(
        tiles="https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
        attr="Google Satellite Hybrid", name="위성지도", overlay=False, control=True, show=True,
    ).add_to(m)
    folium.TileLayer(
        tiles="OpenStreetMap", name="일반지도", overlay=False, control=True, show=False,
    ).add_to(m)

    folium.Circle(
        location=[center_lat, center_lon], radius=radius_km * 1000,
        color="#0066FF", weight=4, fill=True, fill_color="#0066FF", fill_opacity=0.05,
    ).add_to(m)

    for _, row in nearby_map_df.iterrows():
        avg_str = format_krw_price(row["avg_price"])
        s_url = html.escape(make_naver_search_url(row["apt_name"]), quote=True)
        m_url = html.escape(make_naver_map_url(row["lat"], row["lon"], None, row["apt_name"]), quote=True)
        popup_html = (
            '<div style="font-family:Noto Sans KR,sans-serif;min-width:175px;line-height:1.45;">'
            '<span style="display:inline-block;background:#7C3AED;color:#fff;font-size:10px;font-weight:700;padding:1px 6px;border-radius:999px;margin-bottom:3px;">주변 비교</span>'
            f'<div style="font-weight:700;color:#4C1D95;font-size:13px;">{html.escape(str(row["apt_name"]))}</div>'
            f'<div style="font-size:12px;">거래 <b>{int(row["cnt"])}건</b> · 평균 <b>{html.escape(avg_str)}</b></div>'
            f'<div style="font-size:11px;color:#6B7280;">최근 {html.escape(str(row["latest_date"]))} · 거리 {row["dist_km"]}km</div>'
            f'<div style="margin-top:4px;font-size:11px;">'
            f'<a href="{s_url}" target="_blank" rel="noopener noreferrer" style="color:#6D28D9;font-weight:700;text-decoration:none;margin-right:8px;">매물 보기 ↗</a>'
            f'<a href="{m_url}" target="_blank" rel="noopener noreferrer" style="color:#2563EB;font-weight:700;text-decoration:none;">지도 위치 ↗</a>'
            '</div></div>'
        )
        folium.CircleMarker(
            [row["lat"], row["lon"]],
            radius=5 if row["cnt"] < 5 else 6.5,
            tooltip=f"[주변] {row['apt_name']} ({int(row['cnt'])}건 · 평균 {avg_str})",
            popup=folium.Popup(popup_html, max_width=250),
            color="#FFFFFF",
            weight=1.2,
            fill=True,
            fill_color="#8B5CF6",
            fill_opacity=0.72,
        ).add_to(m)

    folium.Circle(
        location=[center_lat, center_lon], radius=165,
        color="#E11D48", weight=3, fill=True, fill_color="#E11D48", fill_opacity=0.18,
    ).add_to(m)
    folium.Circle(
        location=[center_lat, center_lon], radius=65,
        color="#FEE500", weight=2.5, fill=True, fill_color="#FEE500", fill_opacity=0.45,
    ).add_to(m)
    folium.Marker(
        [center_lat, center_lon],
        tooltip=f"[내 검색 단지] {matched_label}",
        icon=folium.Icon(color="red", icon="star", prefix="fa"),
        z_index_offset=1000,
    ).add_to(m)
    safe_target = html.escape(shorten_map_label(clean_search_keyword(target_name), max_len=14))
    folium.Marker(
        [center_lat, center_lon],
        z_index_offset=1100,
        icon=folium.DivIcon(
            icon_size=(0, 0),
            icon_anchor=(0, 0),
            class_name="",
            html=(
                '<div style="position:relative;width:0;height:0;pointer-events:none;">'
                '<div style="position:absolute;left:0;bottom:42px;transform:translateX(-50%);'
                'background:#FEE500;color:#3C1E1E;font-size:12px;'
                'font-weight:800;padding:4px 10px;border-radius:12px;'
                'border:2.5px solid #E11D48;white-space:nowrap;'
                'box-shadow:0 4px 10px rgba(225,29,72,0.4);">'
                f'★ {safe_target}</div></div>'
            ),
        ),
    ).add_to(m)

    folium.LayerControl(position="topright", collapsed=True).add_to(m)
    st_folium(m, use_container_width=True, height=390, returned_objects=[], key="trade_radius_map")

    st.markdown(
        '<div class="role-legend-bar" style="margin-top:6px;">'
        '<span class="role-chip-target">🔴 레드·연노랑 = 내 검색 핵심 단지 (실거래가 빨강 강조)</span>'
        '<span class="role-chip-nearby">🟣 보라·흰색 = 주변 비교 단지 (행 클릭 시 청록 상세 표시)</span>'
        '</div>',
        unsafe_allow_html=True,
    )

    col1, col2 = st.columns(2, gap="medium")
    selected_apt_name = None
    empty_filter_msg = (
        f"현재 조건({sale_badge} · {dep_badge})에 맞는 거래가 없어요. "
        "상단 조건 필터의 [↺ 초기화]를 누르거나 조건을 넓혀 보세요."
    )

    t_naver_search = make_naver_search_url(target_name)
    t_naver_map = make_naver_map_url(center_lat, center_lon, None, target_name)

    with col1:
        with st.container(key="panel_target"):
            st.markdown(
                f'<div class="panel-hdr-target">'
                f'<span class="panel-pill-target">🎯 내 검색 단지</span>'
                f'<span class="panel-hdr-title">★ 검색 아파트 실거래 ({len(target_df)}건)</span>'
                f'</div>'
                f'<div class="panel-quick-links">'
                f'<a class="pq-pill" href="{html.escape(t_naver_search, quote=True)}" target="_blank" rel="noopener noreferrer">🏢 네이버 매물 바로가기 ↗</a>'
                f'<a class="pq-pill" href="{html.escape(t_naver_map, quote=True)}" target="_blank" rel="noopener noreferrer">📍 좌표 지도 열기 ↗</a>'
                f'</div>',
                unsafe_allow_html=True,
            )
            if not target_df.empty:
                st.metric(f"★ {target_name} 평균 거래금액", format_krw_price(int(target_df["price_man"].mean())))
                st.caption("표 우측 [매물]=단지 검색 직행 · [지도]=정확한 좌표 지도(거래구분 반영)")
                render_trade_table(format_trade_df(target_df, name_prefix="★ "), height=400, role="target")
            else:
                st.metric(f"★ {target_name} 평균 거래금액", "-")
                st.caption("선택한 거래 구분·면적·가격 조건에 맞는 거래가 없어요.")
                st.info(empty_filter_msg)

    with col2:
        with st.container(key="panel_nearby"):
            st.markdown(
                f'<div class="panel-hdr-nearby">'
                f'<span class="panel-pill-nearby">비교 참고</span>'
                f'<span class="panel-hdr-title">🏘️ 주변 단지 실거래 ({len(nearby_df)}건)</span>'
                f'</div>',
                unsafe_allow_html=True,
            )
            if not nearby_df.empty:
                st.metric("주변 단지 평균 거래금액 (선택 조건 기준)", format_krw_price(int(nearby_df["price_man"].mean())))
                st.caption("체크박스·이름 클릭=청록 상세 표 · [매물]/[지도]=해당 단지 바로가기")
                nearby_display = format_trade_df(nearby_df)
                event = render_trade_table(
                    nearby_display,
                    height=400,
                    selectable=True,
                    key="nearby_select_table",
                    role="nearby",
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
                st.caption("선택한 거래 구분·면적·가격 조건에 맞는 거래가 없어요.")
                st.info(empty_filter_msg)

    if selected_apt_name:
        st.write("")
        with st.container(key="panel_selected"):
            sel_df = nearby_df[nearby_df["apt_name"] == selected_apt_name].copy()
            s_search_url = make_naver_search_url(selected_apt_name)
            s_lat = sel_df["lat"].iloc[0] if not sel_df.empty else None
            s_lon = sel_df["lon"].iloc[0] if not sel_df.empty else None
            s_map_url = make_naver_map_url(s_lat, s_lon, None, selected_apt_name)
            st.markdown(
                f'<div class="panel-hdr-selected">'
                f'<span class="panel-pill-selected">선택 비교</span>'
                f'<span class="panel-hdr-title">🔎 선택 단지 세부 실거래: {html.escape(str(selected_apt_name))} ({len(sel_df)}건)</span>'
                f'</div>'
                f'<div class="panel-quick-links">'
                f'<a class="pq-pill" href="{html.escape(s_search_url, quote=True)}" target="_blank" rel="noopener noreferrer">🏢 {html.escape(str(selected_apt_name))} 매물 ↗</a>'
                f'<a class="pq-pill" href="{html.escape(s_map_url, quote=True)}" target="_blank" rel="noopener noreferrer">📍 좌표 지도 열기 ↗</a>'
                f'</div>',
                unsafe_allow_html=True,
            )
            if not sel_df.empty:
                st.metric(f"{selected_apt_name} 평균 거래금액", format_krw_price(int(sel_df["price_man"].mean())))
                render_trade_table(format_trade_df(sel_df), height=320, role="selected")

    st.divider()
    search_keyword = clean_search_keyword(target_name)
    insights = calc_target_insights(target_all_df, nearby_all_df)
    infra = get_living_infra(center_lat, center_lon)

    st.markdown('<span class="target-section-badge">🎯 내 검색 단지 집중 분석</span>', unsafe_allow_html=True)
    st.subheader(f"📊 {search_keyword} 시세·수급 핵심 지표 (필터 무관 · 전체 DB 기준)")
    m1, m2, m3, m4 = st.columns(4)
    with m1:
        if insights["rep_target_avg"] is not None:
            st.metric(f"대표 {insights['rep_type']} 평균 (전용 {insights['rep_area']:.0f}㎡대)", format_krw_price(insights["rep_target_avg"]))
            st.caption(f"표본 {insights['rep_target_cnt']}건 기준")
        else:
            st.metric("대표 거래 평균", "-")
            st.caption("수집된 매매·전세 거래 없음")
    with m2:
        if insights["diff_pct"] is not None:
            st.metric("주변 유사 면적(±5㎡) 대비", f"{insights['diff_pct']:+.1f}%")
            st.caption(f"주변 {format_krw_price(insights['rep_nearby_avg'])} ({insights['rep_nearby_cnt']}건) 기준")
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
        st.caption(f"매매 {insights['sale_cnt']} · 전세 {insights['jeonse_cnt']} · 월세 {insights['wolse_cnt']}")

    if not insights["area_summary_df"].empty or not insights["monthly_trend_df"].empty:
        sc1, sc2 = st.columns([1.3, 1])
        with sc1:
            st.markdown("**📋 평형별·거래유형별 실거래 요약**")
            if not insights["area_summary_df"].empty:
                st.dataframe(insights["area_summary_df"], hide_index=True, width="stretch", height=240)
            else:
                st.info("요약할 거래 데이터가 없습니다.")
        with sc2:
            st.markdown("**📈 월별 거래 건수 추이**")
            trend_df = insights["monthly_trend_df"]
            if not trend_df.empty:
                c_map = {"매매": "#E11D48", "전세": "#EAB308", "월세": "#7C3AED"}
                st.bar_chart(trend_df, color=[c_map[c] for c in trend_df.columns], height=240)
            else:
                st.info("월별 추이를 그릴 거래 날짜 데이터가 없습니다.")

    st.subheader("📍 역세권·생활 입지 시각화 (누락 보정 · 24시간 캐시)")
    if infra["ok"]:
        sub = infra["subway"]
        if sub:
            sub_val = sub["name"]
            sub_sub = f"직선 {sub['dist_m']}m · 도보 약 {sub['walk_min']}분(추정)"
            sub_brief = f"🚇 {shorten_map_label(sub['name'], 12)} {sub['dist_m']}m(약{sub['walk_min']}분)"
        else:
            sub_val, sub_sub, sub_brief = "반경 2km 내 없음", "버스·자차 접근성 확인 필요", "🚇 반경 2km 내 지하철역 없음"

        elem = infra["nearest_elem"]
        if elem:
            sc_val = f"초 {infra['elem_cnt']} · 중 {infra['mid_cnt']} · 고 {infra['high_cnt']}"
            sc_sub = f"최단 {shorten_map_label(elem['name'], 12)} {elem['dist_m']}m (1.5km 통합·분리검색)"
            sc_brief = f"🏫 초{infra['elem_cnt']}·중{infra['mid_cnt']}·고{infra['high_cnt']} (최단 {shorten_map_label(elem['name'], 10)} {elem['dist_m']}m)"
        else:
            sc_val = f"초 {infra['elem_cnt']} · 중 {infra['mid_cnt']} · 고 {infra['high_cnt']}"
            sc_sub = "반경 1.5km 내 초등학교 미확인"
            sc_brief = f"🏫 초{infra['elem_cnt']}·중{infra['mid_cnt']}·고{infra['high_cnt']}"

        mart = infra["nearest_mart"]
        if mart:
            mart_val = f"{infra['mart_cnt']}곳"
            mart_sub = f"최단 {shorten_map_label(mart['name'], 14)} {mart['dist_m']}m"
            mart_brief = f"🛒 {shorten_map_label(mart['name'], 14)} {mart['dist_m']}m"
        else:
            mart_val, mart_sub, mart_brief = "0곳 (1.5km)", "대형마트 거리 별도 확인", "🛒 반경 1.5km 내 대형마트 없음"

        sub_cards = [
            ([INFRA_COLORS["subway"]], "최단 지하철역 (2km)", sub_val, sub_sub),
            ([INFRA_COLORS["elem"], INFRA_COLORS["mid"], INFRA_COLORS["high"]], "학교 현황 (1.5km)", sc_val, sc_sub),
            ([INFRA_COLORS["mart"]], "대형마트 (1.5km)", mart_val, mart_sub),
            ([INFRA_COLORS["academy"]], "학원가 (1km)", f"{infra['academy_cnt']}곳", f"지도에 가까운 {len(infra['academies'])}곳 표기"),
            ([INFRA_COLORS["conv"]], "편의점 (500m)", f"{infra['conv_cnt']}곳", f"지도에 가까운 {len(infra['convs'])}곳 표기"),
            ([INFRA_COLORS["hospital"], INFRA_COLORS["pharmacy"]], "병원(1km) · 약국(500m)", f"{infra['hospital_cnt']}곳 / {infra['pharmacy_cnt']}곳", f"지도 병원 {len(infra['hospitals'])} · 약국 {len(infra['pharmacies'])}곳 표기"),
        ]
        cards_html = []
        for dot_colors, lbl, val, sub_txt in sub_cards:
            dots_html = "".join(f'<span class="kakao-dot" style="background:{c};"></span>' for c in dot_colors)
            cards_html.append(
                f'<div class="kakao-infra-card"><div class="kakao-infra-label">{dots_html}<span>{html.escape(lbl)}</span></div>'
                f'<div class="kakao-infra-val">{html.escape(val)}</div><div class="kakao-infra-sub">{html.escape(sub_txt)}</div></div>'
            )
        st.markdown(f'<div class="kakao-infra-grid">{"".join(cards_html)}</div>', unsafe_allow_html=True)

        infra_panel_html = build_interactive_infra_html(
            center_lat=center_lat, center_lon=center_lon, target_name=target_name,
            search_keyword=search_keyword, infra=infra, sub_brief=sub_brief,
            sc_brief=sc_brief, mart_brief=mart_brief,
        )
        components.html(infra_panel_html, height=690, scrolling=False)
        st.caption(
            "※ 초·중·고교는 반경 1.5km 내 통합+분리 키워드 검색으로 중복을 제거해 수집합니다. "
            "학원·병원 등 밀집 시설은 카카오 REST API 단일 쿼리 한도(최대 45건)까지 수집하며, 직선거리 기준 추정치입니다."
        )
    else:
        st.info(infra["error"])

    st.subheader("💬 시세·입지 객관 체크 포인트")
    pos_items, caution_items = build_rule_badges(insights, infra)
    b1, b2 = st.columns(2)
    with b1:
        pos_lis = "".join(f"<li>{html.escape(item)}</li>" for item in pos_items)
        st.markdown(
            f'<div class="kakao-pos-bubble"><div class="kakao-bubble-title">💛 강점·긍정 지표 (객관 수치 기준)</div><ul>{pos_lis}</ul></div>',
            unsafe_allow_html=True,
        )
    with b2:
        cau_lis = "".join(f"<li>{html.escape(item)}</li>" for item in caution_items)
        st.markdown(
            f'<div class="kakao-caution-bubble"><div class="kakao-bubble-title">⚠️ 유의·체크 포인트</div><ul>{cau_lis}</ul></div>',
            unsafe_allow_html=True,
        )

    st.caption("※ 준공연도·세대수·주차대수·용적률/건폐율·인근 청약 공고는 공공데이터포털 3종(공동주택 기본·건축물대장·청약홈) 활용 승인 후 2단계로 연동할 수 있습니다.")

    st.subheader("🔎 최신 호재·민원·학군 원클릭 직접 확인")
    link_items = [
        ("🚆 교통·개발 뉴스", f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 교통 개발')}"),
        ("🏗️ 재개발·정비 뉴스", f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 재개발 재건축')}"),
        ("⚠️ 민원·하자·소음 뉴스", f"https://search.naver.com/search.naver?where=news&query={quote(search_keyword + ' 민원 하자 소음')}"),
        ("🏢 네이버 부동산 매물", make_naver_search_url(target_name)),
        ("📍 네이버 부동산 지도", make_naver_map_url(center_lat, center_lon, None, target_name)),
        ("🏫 학교알리미", "https://www.schoolinfo.go.kr/"),
        ("🌐 구글 최신 검색", f"https://www.google.com/search?q={quote(search_keyword + ' 입지 호재')}"),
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
    db_info = get_db_overview_v2()

    if empty_search_clicked or price_filter_changed or other_filter_changed:
        badges_html = ""
        if price_filter_changed:
            badges_html = (
                f'<div class="lp-guide-badges">'
                f'<span class="lp-guide-badge">현재 설정: {html.escape(sale_badge)}</span>'
                f'<span class="lp-guide-badge">{html.escape(dep_badge)}</span>'
                f'</div>'
            )
        if empty_search_clicked:
            g_title = "✍️ 아직 조회할 아파트명이 입력되지 않았어요!"
            g_desc = "에러가 아니라 검색어만 비어 있는 상태예요. 아래 두 가지 방법 중 하나로 바로 이어가 보세요!"
        elif price_filter_changed:
            g_title = "💰 설정하신 가격 조건을 잘 저장해 두었어요!"
            g_desc = "아직 조회할 아파트가 정해지지 않아 결과 표를 띄울 수 없어요. 아래 다음 단계를 따라 주시면 방금 맞추신 가격대로 바로 필터링해 보여드려요!"
        else:
            g_title = "🧩 선택하신 거래 구분·면적 조건을 저장해 두었어요!"
            g_desc = "아직 조회할 아파트가 입력되지 않았어요. 아래 다음 단계를 따라 주시면 선택하신 조건 그대로 바로 조회됩니다!"

        st.markdown(
            f'<div class="lp-guide-banner">'
            f'<div class="lp-guide-title">{g_title}</div>'
            f'{badges_html}'
            f'<div class="lp-guide-desc">{g_desc}</div>'
            f'<div class="lp-guide-steps">'
            f'<div class="lp-guide-step"><b>방법 1 · 직접 검색</b><br/>바로 위 <b>[기준 주소 또는 아파트명 입력]</b> 칸에 단지명(예: 더샵인천스카이타워1단지)을 적은 뒤 옆의 <b>[🔍 시세 조회]</b> 버튼을 눌러주세요.</div>'
            f'<div class="lp-guide-step"><b>방법 2 · 1초 체험 (더 빠른 방법)</b><br/>바로 아래 <b>[⚡ 매매·전세·월세 풍부 단지 버튼]</b>을 누르면 입력 없이 설정하신 조건으로 즉시 조회됩니다!</div>'
            f'</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown(
            '<div class="lp-hero">'
            '<div class="lp-chip">🔥 부동산 호가 거품 판독기 · 무료 공개</div>'
            '<div class="lp-hero-title">집 사기 전, <span class="lp-hero-hl">호가만 믿고 계약</span>하실 건가요?</div>'
            '<div class="lp-hero-sub">실제 찍힌 <b>국토부 실거래가</b>부터 옆 단지 비교, <b>역·초중고·마트 입지 지도</b>, 전세가율·객관 체크포인트까지!<br/>'
            '여러 사이트를 떠돌 필요 없이 <b>딱 3초 만에 한 화면</b>에서 비교해 보세요.</div>'
            '<div class="lp-cta-hint">☝️ 위 검색창에 궁금한 아파트명을 입력하고 옆 [시세 조회]를 누르거나, 아래 추천 단지를 눌러 바로 체험해 보세요!</div>'
            '</div>',
            unsafe_allow_html=True,
        )

    if db_info and db_info["top_apts"]:
        sec_label = (
            "⚡ 타이핑 없이 1초 체험! (매매·전세·월세 모두 풍부한 단지)"
            if db_info["all_have_3"]
            else "⚡ 타이핑 없이 1초 체험! (매매·전세 거래가 활발한 단지)"
        )
        st.markdown(f'<div class="lp-section-title">{sec_label}</div>', unsafe_allow_html=True)
        with st.container(key="panel_quick_try"):
            q_cols = st.columns(len(db_info["top_apts"]))
            for idx, item in enumerate(db_info["top_apts"]):
                with q_cols[idx]:
                    st.button(
                        f"🚀 {shorten_map_label(item['name'], 14)} ({item['total']}건)",
                        key=f"quick_try_{idx}",
                        on_click=_apply_quick_search,
                        args=(item["name"],),
                    )
                    st.markdown(
                        f'<div class="lp-quick-meta">'
                        f'<span class="qm-sale">매매 {item["sale"]}</span>'
                        f'<span class="qm-jeonse">전세 {item["jeonse"]}</span>'
                        f'<span class="qm-wolse">월세 {item["wolse"]}</span>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )

        st.markdown(
            f'<div class="lp-stats-strip">'
            f'<span>📦 현재 앱 수록 데이터</span>'
            f'<span class="lp-stats-pill">실거래 총 {db_info["total_cnt"]:,}건</span>'
            f'<span class="lp-stats-pill">등록 단지 {db_info["apt_cnt"]:,}곳</span>'
            f'<span class="lp-stats-pill">수집 기간 {html.escape(db_info["min_dt"])} ~ {html.escape(db_info["max_dt"])}</span>'
            f'</div>',
            unsafe_allow_html=True,
        )

    st.markdown('<div class="lp-section-title">🧭 사용법은 딱 3단계면 끝!</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="lp-step-grid">'
        '<div class="lp-step-card">'
        '<div class="lp-step-num">STEP 01</div>'
        '<div class="lp-step-title">🏠 단지명·주소 입력</div>'
        '<div class="lp-step-desc">상단 검색창에 아파트 이름이나 주소를 넣고 바로 옆 <b>[시세 조회]</b>를 누르세요. 반경(1~5km)은 입력칸 아래에서 조절합니다.</div>'
        '</div>'
        '<div class="lp-step-card">'
        '<div class="lp-step-num">STEP 02</div>'
        '<div class="lp-step-title">💰 예산·평형 딱 맞추기</div>'
        '<div class="lp-step-desc">바로 위 필터 바의 <b>알약 버튼(거래·면적)</b>과 <b>매매가·보증금 슬라이더</b>로 내 예산에 맞는 거래만 골라 보세요.</div>'
        '</div>'
        '<div class="lp-step-card">'
        '<div class="lp-step-num">STEP 03</div>'
        '<div class="lp-step-title">🗺️ 입지·체크포인트 판독</div>'
        '<div class="lp-step-desc"><b>빨강·노랑 내 단지</b>와 <b>보라 주변 단지</b>를 비교하고, 표 우측 <b>[매물]/[지도]</b>로 네이버 부동산에 바로 이동하세요.</div>'
        '</div>'
        '</div>',
        unsafe_allow_html=True,
    )

    st.markdown('<div class="lp-section-title">🎁 이 사이트를 쓰면 얻는 4가지 장점</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="lp-benefit-grid">'
        '<div class="lp-benefit-card">'
        '<div class="lp-benefit-title">💸 호가 말고 진짜 거래가로 판단</div>'
        '<div class="lp-benefit-desc"><b>내 검색 단지(빨강·노랑)</b>와 <b>주변 단지(보라)</b>를 나란히 띄워, 같은 평형 대비 몇 % 비싼지·싼지 한눈에 계산합니다.</div>'
        '</div>'
        '<div class="lp-benefit-card is-blue">'
        '<div class="lp-benefit-title">🚇 클릭 한 번에 끝나는 역·학군 지도</div>'
        '<div class="lp-benefit-desc"><b>지하철·초·중·고·마트·학원·편의점·병원·약국</b>을 1.5~2km까지 꼼꼼히 모아, 버튼 하나로 원하는 시설만 콕 집어 봅니다.</div>'
        '</div>'
        '<div class="lp-benefit-card is-green">'
        '<div class="lp-benefit-title">🎯 네이버 부동산식 직관적 가격 필터</div>'
        '<div class="lp-benefit-desc"><b>매매가와 전·월세 보증금</b>을 각각 슬라이더로 밀어 조절하고, 클릭 한 번으로 필터를 초기화해 시세 구간을 빠르게 탐색합니다.</div>'
        '</div>'
        '<div class="lp-benefit-card is-purple">'
        '<div class="lp-benefit-title">⚖️ 전세가율·객관 체크 + 원문 뉴스 연결</div>'
        '<div class="lp-benefit-desc"><b>전세가율·월별 거래 추이·강점/유의 지표</b>를 수치로 자동 점검하고, 교통·개발·민원 뉴스와 학교알리미로 바로 이동합니다.</div>'
        '</div>'
        '</div>',
        unsafe_allow_html=True,
    )

    st.markdown(
        '<div class="lp-target-box">'
        '<div class="lp-step-title">💡 이런 분들께 특히 강력 추천해요!</div>'
        '<div class="lp-target-tags">'
        '<span class="lp-target-tag">✅ 급매가 진짜 싼지 10초 검증하고 싶은 분</span>'
        '<span class="lp-target-tag">✅ 첫 내 집 마련·갈아타기 시세 비교 중인 분</span>'
        '<span class="lp-target-tag">✅ 역세권·초중고 학군을 지도로 보고 싶은 분</span>'
        '<span class="lp-target-tag">✅ 전세가율 높은 역전세 위험을 피하고 싶은 분</span>'
        '</div>'
        '</div>',
        unsafe_allow_html=True,
    )

    st.markdown(
        '<div class="kakao-disclaimer">'
        '※ 본 서비스는 국토교통부 실거래가 공개자료 및 카카오 로컬 API 등 공개 데이터를 바탕으로 참고용 정보를 제공합니다. '
        '특정 단지에 대한 매수·투자 권유가 아니며, 계약 전 등기부등본·건축물대장·현장 임장 및 최신 뉴스를 반드시 함께 확인하시기 바랍니다.'
        '</div>',
        unsafe_allow_html=True,
    )
