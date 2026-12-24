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


def format_krw_price(price_man) -> str:
    """만원 단위 정수를 '5억 7천 6백만원' 형식으로 변환"""
    try:
        val = int(round(float(price_man)))
    except (ValueError, TypeError):
        return "-"

    if val <= 0:
        return "0원"

    eok = val // 10000
    rest = val % 10000

    parts = []
    if eok > 0:
        parts.append(f"{eok}억")

    if rest > 0:
        cheon = rest // 1000
        baek = (rest % 1000) // 100
        sip = (rest % 100) // 10
        il = rest % 10

        sub_parts = []
        if cheon > 0:
            sub_parts.append(f"{cheon}천")
        if baek > 0:
            sub_parts.append(f"{baek}백")
        if sip > 0:
            sub_parts.append(f"{sip}십")
        if il > 0:
            sub_parts.append(f"{il}")

        parts.append(" ".join(sub_parts) + "만원")
        return " ".join(parts)
    else:
        return " ".join(parts) + "원"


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
    """지정한 7개 컬럼 순서와 한글 이름, 한글 금액 표기로 표 데이터 변환"""
    out = df.sort_values(by="deal_date", ascending=False).reset_index(drop=True).copy()
    out["No."] = out.index + 1
    out["실거래가_표기"] = out["price_man"].apply(format_krw_price)
    out["매물 및 호가 보러가기"] = out["apt_name"].apply(
        lambda x: f"https://new.land.naver.com/search?query={quote(str(x) + ' 아파트')}"
    )
    return out[
        [
            "No.",
            "apt_name",
            "trade_type",
            "area_m2",
            "실거래가_표기",
            "deal_date",
            "매물 및 호가 보러가기",
        ]
    ].rename(
        columns={
            "apt_name": "아파트 이름",
            "trade_type": "거래 구분",
            "area_m2": "전용 면적",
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
    kwargs = dict(
        hide_index=True,
        column_config={
            "No.": st.column_config.NumberColumn("No.", width="small"),
            "전용 면적": st.column_config.NumberColumn("전용 면적", format="%.2f ㎡"),
            "실거래가": st.column_config.TextColumn("실거래가"),
            "매물 및 호가 보러가기": st.column_config.LinkColumn(
                "매물 및 호가 보러가기",
                display_text="보러가기",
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


st.set_page_config(page_title="반경 2km 아파트 시세 분석", layout="wide")

if "searched" not in st.session_state:
    st.session_state.searched = False

# 필터 체크박스 기본값 초기화 (지도와 표 동기화용)
for t_name in TRADE_TYPES:
    st.session_state.setdefault(f"filter_type_{t_name}", True)
for a_label in AREA_GROUPS:
    st.session_state.setdefault(f"filter_area_{a_label}", True)

with st.sidebar:
    address = st.text_input(
        "기준 주소 또는 아파트명 입력",
        placeholder="예: 더샵인천스카이타워1단지, 도화동 1011",
    )
    radius_km = st.slider("검색 반경 (km)", 1.0, 5.0, 2.0, 0.5)
    if st.button("시세 조회", type="primary"):
        st.session_state.searched = True

st.title(f"주소 기반 반경 {radius_km:g}km 아파트 시세 분석기 (MVP)")

if st.session_state.searched and address:
    coord = geocode_address(address)
    if not coord:
        st.error("주소를 찾지 못했습니다. 아파트명, 도로명 또는 지번 주소를 다시 확인해 주세요.")
        st.stop()

    center_lat, center_lon, matched_label, target_name = coord
    st.caption(f"검색 기준 위치: {matched_label}")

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

    # 지도 그리기 전에 현재 체크박스 상태를 session_state에서 먼저 반영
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
    st.subheader(f"반경 {radius_km:g}km 지도 (총 {len(filtered)}건)")

    zoom_level = 14 if radius_km <= 2.5 else 13
    m = folium.Map(location=[center_lat, center_lon], zoom_start=zoom_level, tiles=None)
    folium.TileLayer(
        tiles="https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
        attr="Google Satellite Hybrid",
        name="위성지도",
        overlay=False,
        control=True,
    ).add_to(m)
    folium.TileLayer(
        tiles="OpenStreetMap",
        name="일반지도",
        overlay=False,
        control=True,
    ).add_to(m)

    folium.Circle(
        location=[center_lat, center_lon],
        radius=radius_km * 1000,
        color="#FFD700",
        weight=2,
        fill=True,
        fill_color="#FFD700",
        fill_opacity=0.06,
    ).add_to(m)

    for _, row in nearby_df.head(200).iterrows():
        price_str = format_krw_price(row["price_man"])
        popup = f"{row['apt_name']} | {row['trade_type']} | {price_str} | {row['area_m2']}㎡ | {row['거리(km)']}km"
        folium.CircleMarker(
            [row["lat"], row["lon"]],
            radius=5,
            popup=popup,
            color="#FFFFFF",
            weight=1,
            fill=True,
            fill_color="#00E5FF",
            fill_opacity=0.85,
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
    folium.Marker(
        [center_lat, center_lon],
        icon=folium.DivIcon(
            icon_size=(220, 30),
            icon_anchor=(-18, 22),
            html=(
                '<div style="background:#FF3B30;color:#FFFFFF;font-size:12px;'
                'font-weight:700;padding:3px 8px;border-radius:4px;'
                'border:1px solid #FFFFFF;white-space:nowrap;'
                'box-shadow:0 2px 6px rgba(0,0,0,0.45);display:inline-block;">'
                f'★ {target_name}</div>'
            ),
        ),
    ).add_to(m)

    folium.LayerControl(position="topright").add_to(m)
    st_folium(m, use_container_width=True, height=480, returned_objects=[])

    # [지도 아래 · 검색 아파트 표 바로 위] 거래 구분 / 전용 면적(항목별) 체크박스 필터
    filter_col1, filter_col2 = st.columns([1, 2])

    with filter_col1:
        st.markdown("**거래 구분 필터**")
        t_cols = st.columns(len(TRADE_TYPES))
        for idx, t_name in enumerate(TRADE_TYPES):
            t_cols[idx].checkbox(t_name, key=f"filter_type_{t_name}")

    with filter_col2:
        st.markdown("**전용 면적 필터 (항목별)**")
        a_cols = st.columns(len(AREA_GROUPS))
        for idx, a_label in enumerate(AREA_GROUPS):
            a_cols[idx].checkbox(a_label, key=f"filter_area_{a_label}")

    # [하단 2단] 왼쪽: 검색 아파트 / 오른쪽: 주변 단지 (높이 동일 정렬)
    col1, col2 = st.columns(2)
    selected_apt_name = None

    with col1:
        st.subheader(f"★ 검색 아파트 실거래 정보 ({len(target_df)}건)")
        if not target_df.empty:
            target_avg = int(target_df["price_man"].mean())
            st.metric(f"{target_name} 평균 거래금액", format_krw_price(target_avg))
            st.caption("최신 거래 날짜순으로 정렬된 실거래 내역입니다.")
            render_trade_table(format_trade_df(target_df), height=420)
        else:
            st.metric(f"{target_name} 평균 거래금액", "-")
            st.caption("선택한 필터 조건에 해당하는 실거래 내역이 없습니다.")
            st.info("조건에 맞는 실거래 내역이 없습니다.")

    with col2:
        st.subheader(f"주변 단지 실거래 내역 ({len(nearby_df)}건)")
        if not nearby_df.empty:
            nearby_avg = int(nearby_df["price_man"].mean())
            st.metric("주변 단지 평균 거래금액 (선택 조건 기준)", format_krw_price(nearby_avg))
            st.caption("체크박스 또는 아파트 이름을 누르면 아래에 세부 거래 내역이 표시됩니다.")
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
            st.caption("선택한 필터 조건에 해당하는 실거래 내역이 없습니다.")
            st.info("조건에 맞는 주변 단지 거래 데이터가 없습니다.")

    # [하단 선택 단지 상세] 주변 단지 표에서 체크박스 또는 아파트 이름 클릭 시 표시
    if selected_apt_name:
        st.divider()
        sel_df = nearby_df[nearby_df["apt_name"] == selected_apt_name].copy()
        st.subheader(f"선택 단지 세부 실거래 정보: {selected_apt_name} ({len(sel_df)}건)")
        if not sel_df.empty:
            sel_avg = int(sel_df["price_man"].mean())
            st.metric(f"{selected_apt_name} 평균 거래금액", format_krw_price(sel_avg))
            render_trade_table(format_trade_df(sel_df), height=320)