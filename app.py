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


def visual_len(text: str) -> int:
    """한글·기호는 2, 영문·숫자·공백은 1로 시각적 글자 폭 계산"""
    return sum(2 if ord(ch) > 127 else 1 for ch in str(text))


def calc_col_width(
    values,
    header: str,
    px_per_unit: float = 6.6,
    padding: int = 16,
    min_w: int = 44,
    max_w: int = 200,
) -> int:
    """헤더와 데이터 중 가장 긴 시각적 글자 수에 맞춰 열 너비(px) 산출"""
    max_units = visual_len(header)
    for v in values:
        u = visual_len(v)
        if u > max_units:
            max_units = u
    return int(min(max(max_units * px_per_unit + padding, min_w), max_w))


def geocode_address(query: str):
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}

    # 1) 도로명·지번 주소 검색 시도
    addr_url = "https://dapi.kakao.com/v2/local/search/address.json"
    res = requests.get(addr_url, headers=headers, params={"query": query}, timeout=5)
    docs = res.json().get("documents", [])
    if docs:
        name = docs[0].get("address_name", query)
        return float(docs[0]["y"]), float(docs[0]["x"]), name, name

    # 2) 실패 시 아파트명·건물명 등 키워드 검색 시도
    kw_url = "https://dapi.kakao.com/v2/local/search/keyword.json"
    res = requests.get(kw_url, headers=headers, params={"query": query}, timeout=5)
    docs = res.json().get("documents", [])
    if docs:
        short_name = docs[0].get("place_name", query)
        label = f"{short_name} ({docs[0].get('address_name', '')})"
        return float(docs[0]["y"]), float(docs[0]["x"]), label, short_name

    return None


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
    w_no = calc_col_width(display_df["No."], "No.", px_per_unit=6.5, padding=16, min_w=44, max_w=64)
    w_apt = calc_col_width(display_df["아파트 이름"], "아파트 이름", px_per_unit=6.6, padding=18, min_w=95, max_w=190)
    w_type = calc_col_width(display_df["거래 구분"], "거래 구분", px_per_unit=6.6, padding=14, min_w=68, max_w=90)
    w_area = calc_col_width(display_df["전용면적 (평)"], "전용면적 (평)", px_per_unit=7.2, padding=20, min_w=128, max_w=165)
    w_price = calc_col_width(display_df["실거래가"], "실거래가", px_per_unit=6.6, padding=16, min_w=82, max_w=125)
    w_date = calc_col_width(display_df["거래 날짜"], "거래 날짜", px_per_unit=6.6, padding=16, min_w=88, max_w=105)
    w_link = calc_col_width(["보러가기"], "매물 및 호가 보러가기", px_per_unit=6.5, padding=14, min_w=90, max_w=148)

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

# 카카오톡 모티브 밝고 귀여운 라이트 UI + PC·Mac 사이드바 고정
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Jua&family=Noto+Sans+KR:wght@400;500;700&display=swap');

    /* 메인 채팅방 하늘색 배경 */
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
        font-size: 1.32rem !important;
    }

    /* 사이드바: 따뜻한 카카오 옐로우~소프트 크림 그라데이션 */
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

    /* 사이드바 상단 귀여운 로고 배지 */
    .kakao-brand-badge {
        display: inline-block;
        background: #3C1E1E;
        color: #FEE500;
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: 1.15rem;
        padding: 8px 16px;
        border-radius: 18px 18px 18px 4px;
        margin-bottom: 10px;
        box-shadow: 0 3px 8px rgba(60, 30, 30, 0.18);
    }

    /* 메인 제목: 카카오톡 노란 말풍선 */
    .kakao-title-wrap {
        margin: 0.2rem 0 0.7rem 0;
    }
    .kakao-title-bubble {
        display: inline-block;
        background: #FEE500;
        color: #3C1E1E;
        font-family: 'Jua', 'Noto Sans KR', sans-serif;
        font-size: clamp(1.25rem, 2.25vw, 1.95rem);
        line-height: 1.35;
        padding: 14px 24px;
        border-radius: 24px 24px 24px 6px;
        border: 2px solid #F0D400;
        box-shadow: 0 5px 14px rgba(60, 30, 30, 0.1);
    }

    /* 검색 위치: 카카오톡 흰색 수신 말풍선 */
    .kakao-caption-bubble {
        display: inline-block;
        background: #FFFFFF;
        color: #3C1E1E;
        font-size: 0.9rem;
        padding: 7px 15px;
        border-radius: 16px 16px 16px 4px;
        box-shadow: 0 2px 8px rgba(60, 30, 30, 0.07);
        margin-bottom: 0.9rem;
    }

    /* 평균 거래금액 카드 */
    div[data-testid="stMetric"] {
        background: #FFFFFF !important;
        border: 2px solid #FFF099 !important;
        border-radius: 18px !important;
        padding: 14px 18px !important;
        box-shadow: 0 4px 12px rgba(60, 30, 30, 0.07) !important;
        margin-bottom: 0.5rem !important;
    }
    div[data-testid="stMetricLabel"] p {
        color: #6B5353 !important;
        font-weight: 500 !important;
    }
    div[data-testid="stMetricValue"] {
        color: #3C1E1E !important;
        font-family: 'Jua', 'Noto Sans KR', sans-serif !important;
    }

    /* 표·지도 둥근 프레임 */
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

    /* 안내 박스 말풍선 스타일 */
    div[data-testid="stAlert"] {
        background: #FFFFFF !important;
        color: #3C1E1E !important;
        border: 2px solid #FEE500 !important;
        border-radius: 14px !important;
        box-shadow: 0 2px 8px rgba(60, 30, 30, 0.06) !important;
    }

    /* PC·Mac에서 사이드바 고정(자동 숨김/접기 버튼 제거) */
    @media (min-width: 769px) {
        section[data-testid="stSidebar"] {
            min-width: 245px !important;
            max-width: 260px !important;
            width: 250px !important;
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
        padding-top: 1.6rem !important;
        padding-left: 1.3rem !important;
        padding-right: 1.3rem !important;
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
    """
    <div class="kakao-title-wrap">
        <div class="kakao-title-bubble">
            💬 호가에 속지말자! 실거래가만 알면 시세가 보인다!
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

if st.session_state.searched and address:
    coord = geocode_address(address)
    if not coord:
        st.error("주소를 찾지 못했습니다. 아파트명, 도로명 또는 지번 주소를 다시 확인해 주세요.")
        st.stop()

    center_lat, center_lon, matched_label, target_name = coord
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

    df["거리(km)"] = df.apply(
        lambda row: round(haversine_km(center_lat, center_lon, row["lat"], row["lon"]), 2),
        axis=1,
    )
    df["면적구간"] = df["area_m2"].apply(classify_area)
    base_filtered = df[df["거리(km)"] <= radius_km].copy()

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

    # 검색 아파트 vs 주변 단지 분리
    norm_target = normalize_name(target_name)
    norm_query = normalize_name(address)

    def is_target_row(row):
        norm_apt = normalize_name(row["apt_name"])
        name_match = bool(norm_apt) and (
            (norm_target and (norm_apt in norm_target or norm_target in norm_apt))
            or (norm_query and (norm_apt in norm_query or norm_query in norm_apt))
        )
        close_match = row["거리(km)"] <= 0.08
        return name_match or close_match

    is_target = filtered.apply(is_target_row, axis=1) if not filtered.empty else pd.Series(dtype=bool)
    target_df = filtered[is_target].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)
    nearby_df = filtered[~is_target].copy() if not filtered.empty else pd.DataFrame(columns=filtered.columns)

    # [상단 전체 폭] 위성지도
    st.subheader(f"🗺️ 반경 {radius_km:g}km 지도 (총 {len(filtered)}건)")

    zoom_level = 14 if radius_km <= 2.5 else 13
    m = folium.Map(location=[center_lat, center_lon], zoom_start=zoom_level, tiles=None)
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

    folium.LayerControl(position="topright").add_to(m)
    st_folium(m, use_container_width=True, height=480, returned_objects=[])

    # [하단 2단] 왼쪽: 검색 아파트 / 오른쪽: 주변 단지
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

    # [하단 선택 단지 상세] 주변 단지 표에서 체크박스 또는 아파트 이름 클릭 시 표시
    if selected_apt_name:
        st.divider()
        sel_df = nearby_df[nearby_df["apt_name"] == selected_apt_name].copy()
        st.subheader(f"🔎 선택 단지 세부 실거래 정보: {selected_apt_name} ({len(sel_df)}건)")
        if not sel_df.empty:
            sel_avg = int(sel_df["price_man"].mean())
            st.metric(f"{selected_apt_name} 평균 거래금액", format_krw_price(sel_avg))
            render_trade_table(format_trade_df(sel_df), height=320)
else:
    st.info("👈 왼쪽 검색창에 아파트명이나 주소를 입력하고 '시세 조회'를 눌러주세요!")
