import math
import os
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


def geocode_address(address: str):
    url = "https://dapi.kakao.com/v2/local/search/address.json"
    headers = {"Authorization": f"KakaoAK {KAKAO_REST_KEY}"}
    res = requests.get(url, headers=headers, params={"query": address}, timeout=5)
    docs = res.json().get("documents", [])
    if not docs:
        return None
    return float(docs[0]["y"]), float(docs[0]["x"])


st.set_page_config(page_title="반경 5km 아파트 시세 분석", layout="wide")
st.title("주소 기반 반경 5km 아파트 시세 분석기 (MVP)")

# 버튼 클릭 상태 기억용 초기화
if "searched" not in st.session_state:
    st.session_state.searched = False

with st.sidebar:
    address = st.text_input("기준 주소 입력", placeholder="예: 인천 미추홀구 도화동 1011")
    radius_km = st.slider("검색 반경 (km)", 1.0, 5.0, 5.0, 0.5)
    trade_type = st.radio("거래 유형", ["전체", "매매", "전세", "월세"])
    if st.button("시세 조회", type="primary"):
        st.session_state.searched = True

if st.session_state.searched and address:
    coord = geocode_address(address)
    if not coord:
        st.error("주소를 찾지 못했습니다. 도로명 또는 지번 주소를 정확히 입력해 주세요.")
        st.stop()

    center_lat, center_lon = coord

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
    filtered = df[df["거리(km)"] <= radius_km].copy()

    if trade_type != "전체":
        filtered = filtered[filtered["trade_type"] == trade_type]

    filtered["매물보기"] = filtered["apt_name"].apply(
        lambda x: f"https://new.land.naver.com/search?query={quote(str(x) + ' 아파트')}"
    )

    col1, col2 = st.columns([1.1, 1.2])

    with col1:
        st.subheader(f"반경 {radius_km}km 지도 ({len(filtered)}건)")
        m = folium.Map(location=[center_lat, center_lon], zoom_start=13)
        folium.Circle(
            location=[center_lat, center_lon],
            radius=radius_km * 1000,
            color="#1E3A5F",
            fill=True,
            fill_opacity=0.08,
        ).add_to(m)
        folium.Marker([center_lat, center_lon], tooltip="기준 주소", icon=folium.Icon(color="red")).add_to(m)

        for _, row in filtered.head(200).iterrows():
            popup = f"{row['apt_name']} | {row['trade_type']} | {row['price_man']:,}만원 | {row['area_m2']}㎡"
            folium.CircleMarker(
                [row["lat"], row["lon"]],
                radius=5,
                popup=popup,
                color="#1E3A5F",
                fill=True,
            ).add_to(m)

        # 지도 조작 시 화면이 사라지거나 깜빡이지 않도록 설정
        st_folium(m, width=650, height=500, returned_objects=[])

    with col2:
        st.subheader("거래 내역 및 시세 요약")
        if not filtered.empty:
            avg_price = int(filtered["price_man"].mean())
            st.metric("평균 거래금액 (선택 조건 기준)", f"{avg_price:,}만원")
            st.dataframe(
                filtered[["apt_name", "trade_type", "area_m2", "price_man", "deal_date", "거리(km)", "매물보기"]],
                column_config={"매물보기": st.column_config.LinkColumn("매물/호가")},
                width="stretch",
                height=420,
            )
        else:
            st.info("조건에 맞는 거래 데이터가 없습니다.")